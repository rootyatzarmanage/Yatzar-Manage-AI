"""Multi-angle view builder (replaces the old mask-statistics script).

Takes the photos selected for a job and builds a clean, consistent set of
canonical product views (front, three-quarter, side, back, top):

  1. Segment each photo with rembg at native aspect ratio (no squashing).
  2. Reject junk photos (infographics, collages, accessory layouts) with CLIP.
  3. Score every usable photo (resolution, sharpness, completeness, cleanliness).
  4. Classify each cutout into a canonical angle with CLIP.
  5. Assign the best photo to each angle (one photo per angle, greedy by score).
  6. Mirror three-quarter / side views to cover the opposite side (flagged "derived").
  7. Write cutouts, a contact sheet, a debug sheet and a JSON report.

Usage:
    python _diag.py <JOB_ID> [--product projector] [--out-size 512]
Reads   uploads/jobs/<JOB_ID>/images/*.png
Writes  uploads/jobs/<JOB_ID>/views/{slot}.png, contact_sheet.png,
        debug_sheet.png, report.json, hunyuan_ready/{front,left,back}.png
"""
import argparse
import glob
import json
import os
from dataclasses import dataclass, field

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps
from scipy import ndimage as ndi

SLOTS = ["front", "three-quarter", "side", "back", "top"]
MIRROR_OF = {"three-quarter": "three-quarter (mirrored)", "side": "side (mirrored)"}
SLOT_PROMPTS = {
    "front": ["a photo of the front of a {p}", "front view of a {p}"],
    "three-quarter": ["a three-quarter angle photo of a {p}", "a {p} seen from a corner, angled perspective"],
    "side": ["a side profile photo of a {p}", "side view of a {p}"],
    "back": ["a photo of the back of a {p}, rear panel", "rear view of a {p}"],
    "top": ["a top-down photo of a {p} seen from above", "overhead view of a {p}"],
}
# index 0 is the "good" class; everything else is rejected.
SANITY_PROMPTS = [
    "a clean product photo of a single {p}",
    "an infographic with text, arrows and dimensions",
    "a collage of several products",
    "a {p} with accessories, cables and a remote control laid out beside it",
    "a close-up detail photo of one part of a {p}",
]
MAX_SIDE = 1024        # cap on the working resolution for segmentation
MIN_OBJECT_PX = 120    # object's longest side in source pixels, below this the photo is rejected
MIN_SLOT_PROB = 0.30   # CLIP confidence needed to claim an angle
MIN_SANITY_PROB = 0.50


@dataclass
class View:
    path: str
    name: str
    cutout: Image.Image | None = None      # RGBA, square, normalised
    metrics: dict = field(default_factory=dict)
    quality: float = 0.0
    ok: bool = False
    reason: str = ""
    slot_p: dict = field(default_factory=dict)
    sanity_p: float = 0.0


# ---------------------------------------------------------------- segmentation
def get_session():
    try:
        from rembg import new_session
        return new_session(os.getenv("REMBG_MODEL", "isnet-general-use"))
    except Exception as exc:
        print(f"[warn] rembg unavailable ({exc}); using colour-distance fallback (lower quality).")
        return None


def _largest(mask: np.ndarray):
    lab, n = ndi.label(mask)
    if n == 0:
        return mask, 0.0
    sizes = ndi.sum(mask, lab, range(1, n + 1))
    keep = lab == (1 + int(np.argmax(sizes)))
    return ndi.binary_fill_holes(keep), float(sizes.max() / max(sizes.sum(), 1))


def segment(img: Image.Image, session):
    """Return (rgb uint8 array, bool mask, largest_share) at native aspect ratio."""
    rgb = img.convert("RGB")
    s = min(1.0, MAX_SIDE / max(rgb.size))
    if s < 1.0:
        rgb = rgb.resize((max(1, int(rgb.width * s)), max(1, int(rgb.height * s))), Image.Resampling.LANCZOS)
    if session is not None:
        from rembg import remove
        mask = np.asarray(remove(rgb, session=session, post_process_mask=True))[:, :, 3] > 140
    else:
        a = np.asarray(rgb).astype(np.float32)
        bg = np.median(np.concatenate([a[0], a[-1], a[:, 0], a[:, -1]]), axis=0)
        mask = ndi.binary_closing(np.linalg.norm(a - bg, axis=-1) > 30, iterations=2)
    mask, share = _largest(mask)
    return np.asarray(rgb), mask, share


# --------------------------------------------------------------------- quality
def measure(rgb: np.ndarray, mask: np.ndarray, share: float, src_scale: float):
    ys, xs = np.where(mask)
    if len(xs) < 200:
        return None
    y0, y1, x0, x1 = ys.min(), ys.max(), xs.min(), xs.max()
    bw, bh = int(x1 - x0 + 1), int(y1 - y0 + 1)
    H, W = mask.shape
    touch = sum([y0 <= 4, x0 <= 4, y1 >= H - 5, x1 >= W - 5])
    gray = rgb.mean(-1)
    core = ndi.binary_erosion(mask, iterations=3)
    lap = ndi.laplace(gray)[core] if core.any() else np.zeros(1)
    return {
        "bbox": [int(x0), int(y0), int(x1), int(y1)],
        "object_px": int(max(bw, bh) / src_scale),
        "coverage": round(float(mask.mean()), 3),
        "border_sides": int(touch),
        "clutter": round(1.0 - share, 3),
        "sharpness": round(float(np.clip(np.log10(lap.var() + 1.0) / 3.0, 0, 1)), 3),
    }


def score(m: dict) -> tuple[float, str]:
    if m["object_px"] < MIN_OBJECT_PX:
        return 0.0, f"object too small ({m['object_px']}px)"
    if m["coverage"] < 0.03 or m["coverage"] > 0.95:
        return 0.0, f"bad silhouette (covers {100 * m['coverage']:.0f}% of frame)"
    res = min(1.0, m["object_px"] / 500.0)
    complete = max(0.0, 1.0 - 0.35 * m["border_sides"])
    clean = max(0.0, 1.0 - 2.0 * m["clutter"])
    return round(0.3 * res + 0.25 * m["sharpness"] + 0.25 * complete + 0.2 * clean, 3), ""


def cutout(rgb: np.ndarray, mask: np.ndarray, bbox, out: int, fill: float = 0.88) -> Image.Image:
    """Crop to the object, feather the edge, centre on a square RGBA canvas."""
    x0, y0, x1, y1 = bbox
    alpha = Image.fromarray((mask * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(0.8))
    rgba = Image.fromarray(rgb).convert("RGBA")
    rgba.putalpha(alpha)
    crop = rgba.crop((x0, y0, x1 + 1, y1 + 1))
    s = fill * out / max(crop.size)
    crop = crop.resize((max(1, round(crop.width * s)), max(1, round(crop.height * s))), Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", (out, out), (0, 0, 0, 0))
    canvas.paste(crop, ((out - crop.width) // 2, (out - crop.height) // 2), crop)
    return canvas


def on_color(img: Image.Image, color=(255, 255, 255)) -> Image.Image:
    bg = Image.new("RGB", img.size, color)
    bg.paste(img, mask=img.split()[-1])
    return bg


# ------------------------------------------------------------------------ CLIP
_CLIP = None


def _clip():
    global _CLIP
    if _CLIP is None:
        from transformers import CLIPModel, CLIPProcessor
        _CLIP = (CLIPModel.from_pretrained("openai/clip-vit-base-patch32").eval(),
                 CLIPProcessor.from_pretrained("openai/clip-vit-base-patch32"))
    return _CLIP


def _clip_logits(images: list[Image.Image], prompts: list[str]) -> np.ndarray:
    import torch
    model, proc = _clip()
    # pad (not centre-crop) so wide products such as projectors are not cut off
    sq = [ImageOps.pad(i.convert("RGB"), (224, 224), color=(255, 255, 255)) for i in images]
    with torch.no_grad():
        return model(**proc(text=prompts, images=sq, return_tensors="pt", padding=True)).logits_per_image.numpy()


def _softmax(x: np.ndarray) -> np.ndarray:
    e = np.exp(x - x.max(-1, keepdims=True))
    return e / e.sum(-1, keepdims=True)


def classify_slots(cutouts: list[Image.Image], product: str) -> np.ndarray:
    prompts, owner = [], []
    for i, slot in enumerate(SLOTS):
        for t in SLOT_PROMPTS[slot]:
            prompts.append(t.format(p=product))
            owner.append(i)
    lg = _clip_logits([on_color(c) for c in cutouts], prompts)
    per = np.stack([lg[:, [j for j, o in enumerate(owner) if o == i]].mean(1) for i in range(len(SLOTS))], 1)
    return _softmax(per)


def sanity_prob(originals: list[Image.Image], product: str) -> np.ndarray:
    lg = _clip_logits(originals, [t.format(p=product) for t in SANITY_PROMPTS])
    return _softmax(lg)[:, 0]


# ------------------------------------------------------------------- selection
def assign(views: list[View]) -> dict:
    """Greedy one-photo-per-angle assignment, best (quality x CLIP prob) first."""
    cands = sorted(((v.quality * v.slot_p[s], s, i) for i, v in enumerate(views) if v.ok
                    for s in SLOTS if v.slot_p[s] >= MIN_SLOT_PROB), reverse=True)
    chosen, used = {}, set()
    for sc, s, i in cands:
        if s not in chosen and i not in used:
            chosen[s] = (i, round(sc, 3))
            used.add(i)
    return chosen


# --------------------------------------------------------------------- sheets
def _tile(img: Image.Image | None, caption: str, size: int, bg=(236, 236, 240)) -> Image.Image:
    t = Image.new("RGB", (size, size + 34), (255, 255, 255))
    box = Image.new("RGB", (size, size), bg)
    if img is not None:
        im = img.copy()
        im.thumbnail((size, size))
        box.paste(im, ((size - im.width) // 2, (size - im.height) // 2), im.split()[-1])
    t.paste(box, (0, 0))
    d = ImageDraw.Draw(t)
    if img is None:
        d.rectangle((6, 6, size - 7, size - 7), outline=(200, 90, 90), width=2)
        d.text((size // 2 - 22, size // 2 - 6), "MISSING", fill=(200, 90, 90))
    for k, line in enumerate(caption.split("\n")[:2]):
        d.text((6, size + 3 + 12 * k), line, fill=(40, 40, 50), font=ImageFont.load_default())
    return t


def _grid(tiles: list[Image.Image], cols: int) -> Image.Image:
    w, h = tiles[0].size
    rows = (len(tiles) + cols - 1) // cols
    g = Image.new("RGB", (cols * w, rows * h), (255, 255, 255))
    for i, t in enumerate(tiles):
        g.paste(t, ((i % cols) * w, (i // cols) * h))
    return g


# ------------------------------------------------------------------------ main
def build(files: list[str], out_dir: str, product: str, out_size: int) -> dict:
    session = get_session()
    views, originals = [], []
    for p in files:
        img = Image.open(p)
        img.load()
        v = View(path=p, name=os.path.basename(p))
        rgb, mask, share = segment(img, session)
        m = measure(rgb, mask, share, min(1.0, MAX_SIDE / max(img.size)))
        if m is None:
            v.reason = "no object found"
        else:
            v.metrics = m
            v.quality, v.reason = score(m)
            v.cutout = cutout(rgb, mask, m["bbox"], out_size)
        views.append(v)
        originals.append(img.convert("RGB"))
        print(f"{v.name:24s} q={v.quality:.2f} {v.reason}")

    live = [i for i, v in enumerate(views) if v.cutout is not None]
    if live:
        sane = sanity_prob([originals[i] for i in live], product)
        slots = classify_slots([views[i].cutout for i in live], product)
        for k, i in enumerate(live):
            v = views[i]
            v.sanity_p = float(sane[k])
            v.slot_p = {s: float(slots[k][j]) for j, s in enumerate(SLOTS)}
            if v.reason == "" and v.sanity_p < MIN_SANITY_PROB:
                v.reason = f"not a clean single-product photo (p={v.sanity_p:.2f})"
            v.ok = v.reason == "" and v.quality > 0
    for v in views:
        v.slot_p = v.slot_p or {s: 0.0 for s in SLOTS}

    chosen = assign(views)
    os.makedirs(os.path.join(out_dir, "hunyuan_ready"), exist_ok=True)
    final: dict[str, tuple[Image.Image | None, str]] = {}
    for s in SLOTS:
        if s in chosen:
            v = views[chosen[s][0]]
            v.cutout.save(os.path.join(out_dir, f"{s}.png"))
            final[s] = (v.cutout, f"{s}  {chosen[s][1]:.2f}\n{v.name}")
        else:
            final[s] = (None, f"{s}\nno confident photo")
    for s, label in MIRROR_OF.items():
        if final[s][0] is not None:
            m = ImageOps.mirror(final[s][0])
            m.save(os.path.join(out_dir, label.replace(" ", "_").replace("(", "").replace(")", "") + ".png"))
            final[label] = (m, f"{label}\nderived (flipped)")

    if all(final[s][0] is not None for s in ("front", "side", "back")):
        for s, n in (("front", "front"), ("side", "left"), ("back", "back")):
            on_color(final[s][0]).save(os.path.join(out_dir, "hunyuan_ready", f"{n}.png"))
        ready = True
    else:
        ready = False

    _grid([_tile(im, cap, 256) for im, cap in final.values()], 4).save(os.path.join(out_dir, "contact_sheet.png"))
    dbg = []
    for k, v in enumerate(views):
        top = max(v.slot_p, key=v.slot_p.get)
        cap = (f"#{k} {top} {v.slot_p[top]:.2f} q={v.quality:.2f}\n"
               f"{'REJECT: ' + v.reason[:26] if not v.ok else 'ok'}")
        dbg.append(_tile(v.cutout, cap, 192))
    _grid(dbg, 6).save(os.path.join(out_dir, "debug_sheet.png"))

    report = {
        "product": product,
        "inputs": [{"file": v.name, "usable": v.ok, "reject_reason": v.reason, "quality": v.quality,
                    "sanity_prob": round(v.sanity_p, 3), "angle_probs": {s: round(p, 3) for s, p in v.slot_p.items()},
                    "metrics": v.metrics} for v in views],
        "chosen": {s: {"file": views[i].name, "score": sc} for s, (i, sc) in chosen.items()},
        "missing": [s for s in SLOTS if s not in chosen],
        "hunyuan_ready": ready,
        "verdict": ("good" if len(chosen) >= 4 else "usable" if len(chosen) >= 3 else "poor: too few distinct angles"),
    }
    with open(os.path.join(out_dir, "report.json"), "w") as f:
        json.dump(report, f, indent=2)
    return report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("job", nargs="?", default="c9ace7b4b58b")
    ap.add_argument("--product", default="product")
    ap.add_argument("--out-size", type=int, default=512)
    a = ap.parse_args()
    files = sorted(glob.glob(os.path.join("uploads", "jobs", a.job, "images", "*.png")))
    if not files:
        raise SystemExit(f"no images in uploads/jobs/{a.job}/images")
    out = os.path.join("uploads", "jobs", a.job, "views")
    os.makedirs(out, exist_ok=True)
    r = build(files, out, a.product, a.out_size)
    import shutil
    diag_dir = f"{a.job}diag"
    shutil.copytree(out, diag_dir, dirs_exist_ok=True)
    print(f"\nverdict: {r['verdict']} | chosen: {list(r['chosen'])} | missing: {r['missing']}")
    print(f"hunyuan_ready: {r['hunyuan_ready']} | wrote {out} and {diag_dir}")


if __name__ == "__main__":
    main()