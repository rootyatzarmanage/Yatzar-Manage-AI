"""
Yatzar Q1: Reconstruction Input Quality Gate
=============================================
Separates research verification (`VERIFIED`) from 3D reconstruction eligibility
(`reconstruction_eligible`). A candidate may depict the exact target product
(e.g., catalog table, brochure, technical drawing, collage) while remaining
unsuitable as a neural 3D reconstruction input.

No fake probabilities are produced: every decision and score is backed by
measurable image layout, foreground occupancy, resolution, text/table density,
and validation metadata evidence.
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np
from PIL import Image

logger = logging.getLogger(__name__)

MIN_RECON_DIM_PX = 120
MAX_RECON_ASPECT_RATIO = 4.0

NON_RECON_CANDIDATE_TYPES = {
    "TECHNICAL_DRAWING",
    "SPARE_PART",
    "MANUAL_DOCUMENT",
    "TUTORIAL_SCREENSHOT",
    "INFOGRAPHIC",
    "LOGO_BANNER",
    "PACKAGING",
    "IRRELEVANT",
}

NON_RECON_DOC_METADATA_PATTERNS = [
    r"\bspec(?:ification)?\s*(?:table|sheet|chart)\b",
    r"\btechnical\s+data\b",
    r"\bdatasheet\b",
    r"\bdatasheets\b",
    r"\bcatalog(?:ue)?\s*(?:page|pdf)?\b",
    r"\bbrochure\b",
    r"\buser\s*manual\b",
    r"\bexploded\s+view\b",
    r"\bschematic\b",
    r"\bblueprint\b",
    r"\bteardown\b",
    r"\bcomparison\s*(?:chart|table|guide)?\b",
    r"\bcollage\b",
]


def _load_pil(candidate: Dict[str, Any], pil_image: Optional[Image.Image] = None) -> Optional[Image.Image]:
    if isinstance(pil_image, Image.Image):
        return pil_image
    raw_pil = candidate.get("pil_image")
    if isinstance(raw_pil, Image.Image):
        return raw_pil
    for key in ("prepared_path", "prepared_rgba_path", "local_path", "path"):
        p = candidate.get(key)
        if p and isinstance(p, str) and os.path.exists(p) and os.path.isfile(p):
            try:
                with Image.open(p) as im:
                    im.load()
                    return im.copy()
            except Exception:
                continue
    return None


def compute_layout_metrics(pil_image: Image.Image) -> Dict[str, Any]:
    """
    Computes objective image layout metrics using OpenCV:
    - original width/height
    - long horizontal ruled table/border line count
    - glyph-like text component count & distinct text row bands
    - foreground occupancy & border-touch ratio against clean/border background
    - separated major blob count (multi-product / cutaway+diagram collage detector)
    """
    w0, h0 = pil_image.size
    alpha_arr_full = np.asarray(pil_image.getchannel(3)) if pil_image.mode == "RGBA" else None
    if pil_image.mode == "RGBA":
        white_bg = Image.new("RGB", pil_image.size, (255, 255, 255))
        white_bg.paste(pil_image, mask=pil_image.getchannel(3))
        rgb_pil = white_bg
    else:
        rgb_pil = pil_image.convert("RGB")
    bgr = cv2.cvtColor(np.asarray(rgb_pil), cv2.COLOR_RGB2BGR)

    scale = min(1.0, 384.0 / max(w0, h0, 1))
    sw = max(1, int(round(w0 * scale)))
    sh = max(1, int(round(h0 * scale)))
    im = cv2.resize(bgr, (sw, sh), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(im, cv2.COLOR_BGR2GRAY)

    # 1. Ruled table/grid border lines
    edges = cv2.Canny(gray, 60, 160)
    hk = cv2.getStructuringElement(cv2.MORPH_RECT, (max(20, sw // 4), 1))
    hlines = cv2.morphologyEx(edges, cv2.MORPH_OPEN, hk)
    _, _, hstats, _ = cv2.connectedComponentsWithStats(hlines, connectivity=8)
    long_h_lines = int(sum(1 for s in hstats[1:] if s[cv2.CC_STAT_WIDTH] >= sw * 0.30))

    # 2. Small uniform glyph-like text blobs via blackhat + row clustering
    bh = cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT, cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9)))
    _, tb = cv2.threshold(bh, 35, 255, cv2.THRESH_BINARY)
    _, _, tstats, _ = cv2.connectedComponentsWithStats(tb, connectivity=8)
    glyph_blobs = [
        s for s in tstats[1:]
        if 2 <= s[cv2.CC_STAT_WIDTH] <= 24
        and 4 <= s[cv2.CC_STAT_HEIGHT] <= 22
        and 6 <= s[cv2.CC_STAT_AREA] <= 240
    ]
    text_glyph_count = len(glyph_blobs)
    text_row_count = len({int(s[cv2.CC_STAT_TOP] // 12) for s in glyph_blobs})

    # 3. Foreground estimate (uses alpha channel if RGBA cutout is isolated, plus uniform border check for partial-alpha studio PNGs)
    border_vals = np.concatenate([
        im[:3, :, :].reshape(-1, 3),
        im[-3:, :, :].reshape(-1, 3),
        im[:, :3, :].reshape(-1, 3),
        im[:, -3:, :].reshape(-1, 3),
    ], axis=0).astype(np.float32)
    bg_med = np.median(border_vals, axis=0)
    bg_dist = np.linalg.norm(im.astype(np.float32) - bg_med[None, None, :], axis=2)
    border_dist = np.concatenate([
        bg_dist[:3, :].ravel(), bg_dist[-3:, :].ravel(),
        bg_dist[:, :3].ravel(), bg_dist[:, -3:].ravel(),
    ])
    rgb_border_uniform = float(np.mean(border_dist < 22.0))
    rgb_fg_mask = (bg_dist >= 22.0).astype(np.uint8) * 255

    if alpha_arr_full is not None and not np.all(alpha_arr_full == 255):
        alpha_s = cv2.resize(alpha_arr_full, (sw, sh), interpolation=cv2.INTER_NEAREST)
        alpha_fg_mask = (alpha_s > 128).astype(np.uint8) * 255
        b_all = np.concatenate([alpha_fg_mask[0, :], alpha_fg_mask[-1, :], alpha_fg_mask[:, 0], alpha_fg_mask[:, -1]])
        alpha_border_uniform = float(np.mean(b_all == 0))
        alpha_occ = float(np.mean(alpha_fg_mask > 0))
        if alpha_occ > 0.88 and alpha_border_uniform < 0.55 and rgb_border_uniform >= 0.55:
            fg_mask = cv2.bitwise_and(alpha_fg_mask, rgb_fg_mask)
            b_comb = np.concatenate([fg_mask[0, :], fg_mask[-1, :], fg_mask[:, 0], fg_mask[:, -1]])
            border_uniform_ratio = float(np.mean(b_comb == 0))
        else:
            fg_mask = alpha_fg_mask
            border_uniform_ratio = alpha_border_uniform
    else:
        fg_mask = rgb_fg_mask
        border_uniform_ratio = rgb_border_uniform

    fg_pixels = int(np.sum(fg_mask > 0))
    fg_occupancy = float(fg_pixels / max(sw * sh, 1))

    # Border clipping ratio on foreground mask
    perim_fg = int(
        np.sum(fg_mask[0, :] > 0) + np.sum(fg_mask[-1, :] > 0)
        + np.sum(fg_mask[:, 0] > 0) + np.sum(fg_mask[:, -1] > 0)
    )
    border_clip_ratio = float(perim_fg / max(2 * (sw + sh), 1))

    # 4. Separated large blobs (detects side-by-side collages / multi-product catalog layouts)
    closed_fg = cv2.morphologyEx(fg_mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7)))
    num_lbl, _, mstats, _ = cv2.connectedComponentsWithStats(closed_fg, connectivity=8)

    # Separate external page/caption text from physical hardware details (vents, grilles, keys) on a solid product
    contours_ext, _ = cv2.findContours(closed_fg, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    filled_largest = np.zeros_like(closed_fg)
    largest_interior_solidity = 1.0
    if contours_ext:
        largest_cnt = max(contours_ext, key=cv2.contourArea)
        cv2.drawContours(filled_largest, [largest_cnt], -1, 255, -1)
        filled_pixels = filled_largest > 0
        if np.any(filled_pixels):
            largest_interior_solidity = float(np.mean(fg_mask[filled_pixels] > 0))
    interior_largest = cv2.erode(filled_largest, cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5)))
    ext_glyph_blobs = [
        s for s in glyph_blobs
        if interior_largest[
            min(sh - 1, max(0, int(s[cv2.CC_STAT_TOP] + s[cv2.CC_STAT_HEIGHT] // 2))),
            min(sw - 1, max(0, int(s[cv2.CC_STAT_LEFT] + s[cv2.CC_STAT_WIDTH] // 2))),
        ] == 0
    ]
    external_text_glyph_count = len(ext_glyph_blobs)
    external_text_row_count = len({int(s[cv2.CC_STAT_TOP] // 12) for s in ext_glyph_blobs})
    closed_fg_px = max(1, int(np.sum(closed_fg > 0)))
    major_boxes: List[Tuple[int, int, int, int, int]] = []
    for lbl in range(1, num_lbl):
        x, y, bw, bh_box, area = [int(v) for v in mstats[lbl]]
        if area >= max(150, int(closed_fg_px * 0.08)):
            major_boxes.append((x, y, bw, bh_box, area))
    major_boxes.sort(key=lambda b: b[4], reverse=True)

    separated_major_pairs = 0
    min_gap = max(8, int(round(max(sw, sh) * 0.04)))
    if len(major_boxes) >= 2:
        for idx_a in range(min(4, len(major_boxes))):
            ax, ay, aw, ah, _ = major_boxes[idx_a]
            for idx_b in range(idx_a + 1, min(4, len(major_boxes))):
                bx, by, bw, bh_box, _ = major_boxes[idx_b]
                horiz_gap = max(bx - (ax + aw), ax - (bx + bw))
                vert_gap = max(by - (ay + ah), ay - (by + bh_box))
                if horiz_gap >= min_gap or vert_gap >= min_gap:
                    separated_major_pairs += 1

    return {
        "width": int(w0),
        "height": int(h0),
        "long_horizontal_lines": long_h_lines,
        "text_glyph_count": text_glyph_count,
        "text_row_count": text_row_count,
        "external_text_glyph_count": external_text_glyph_count,
        "external_text_row_count": external_text_row_count,
        "largest_interior_solidity": round(largest_interior_solidity, 3),
        "fg_occupancy": round(fg_occupancy, 3),
        "border_uniform_ratio": round(border_uniform_ratio, 3),
        "border_clip_ratio": round(border_clip_ratio, 3),
        "major_blob_count": len(major_boxes),
        "separated_major_pairs": separated_major_pairs,
    }


def evaluate_reconstruction_eligibility(
    candidate: Dict[str, Any],
    pil_image: Optional[Image.Image] = None,
    mask_metrics: Optional[Dict[str, Any]] = None,
    vlm_available: Optional[bool] = None,
) -> Dict[str, Any]:
    """
    Deterministically determines whether a candidate image is eligible for 3D reconstruction.
    A candidate may be `VERIFIED` for research while being `reconstruction_eligible=False`
    (e.g. spec table, brochure, technical drawing, collage, unsplit composite, or poor crop).
    """
    c = candidate or {}
    flags: List[str] = []
    block_reasons: List[str] = []
    warn_notes: List[str] = []

    val_status = str(c.get("validation_status") or c.get("status") or "").upper()
    cand_type = str(c.get("candidate_type") or "").upper()
    vlm_ok = (not bool(c.get("validation_degraded", False))) if vlm_available is None else bool(vlm_available)
    is_manual_crop = bool(c.get("manual_adjustment", False))

    # 1. Duplicate & Rejected Research Status Gates
    if val_status == "DUPLICATE" or c.get("duplicate_of"):
        flags.append("duplicate_candidate")
        block_reasons.append("Duplicate visual candidate cannot be used as an independent 3D reference")
    if val_status == "REJECTED":
        flags.append("research_rejected")
        block_reasons.append(c.get("rejection_reason") or "Rejected during research semantic/product validation")

    # 2. Unsplit composite & technical usability
    is_unsplit_composite = (
        bool(c.get("is_composite", False))
        and not bool(c.get("derived_from_composite", False))
        and not is_manual_crop
    )
    if is_unsplit_composite or "COMPOSITE_IMAGE_UNSPLIT" in str(c.get("rejection_reason") or ""):
        flags.append("unsplit_composite")
        block_reasons.append("Unsplit composite image showing multiple depictions; split or manually crop before 3D use")

    if c.get("technical_usable") is False and not is_manual_crop:
        flags.append("technically_unusable")
        block_reasons.append(c.get("technical_unusable_reason") or "Failed minimum technical image usability checks")

    # 3. Non-photographic types (schematic, manual, infographic, table)
    if c.get("is_product_photo") is False:
        flags.append("non_product_photo")
        block_reasons.append("Non-photographic asset (diagram, drawing, screenshot, or text graphic)")
    if cand_type in NON_RECON_CANDIDATE_TYPES:
        flags.append(f"candidate_type_{cand_type.lower()}")
        block_reasons.append(f"Candidate type '{cand_type}' is a reference document/graphic rather than an isolated 3D photo")
    if c.get("target_evidence") == "TECHNICAL_DRAWING" or str(c.get("verified_viewpoint") or "").upper() == "TECHNICAL":
        flags.append("technical_drawing")
        block_reasons.append("Technical drawing provides dimensional reference only, not shaded 3D reconstruction input")

    # 4. Metadata cues for specification tables / brochures / teardowns (unless manually cropped)
    meta_blob = " ".join([
        str(c.get("title") or ""),
        str(c.get("snippet") or ""),
        str(c.get("url") or ""),
        str(c.get("source_page_url") or ""),
        str(c.get("original_image_url") or ""),
    ]).lower()
    if not is_manual_crop:
        for pat in NON_RECON_DOC_METADATA_PATTERNS:
            if re.search(pat, meta_blob, re.IGNORECASE):
                flags.append("document_or_table_metadata")
                block_reasons.append("Metadata indicates catalog page, specification table, teardown, or document asset")
                break

    # 5. Measurable Pixel & Layout Evidence
    loaded_pil = _load_pil(c, pil_image=pil_image)
    dims = c.get("image_dimensions") or {}
    w = int(dims.get("width") or c.get("width") or (loaded_pil.size[0] if loaded_pil else 0))
    h = int(dims.get("height") or c.get("height") or (loaded_pil.size[1] if loaded_pil else 0))

    if w > 0 and h > 0:
        if min(w, h) < MIN_RECON_DIM_PX:
            flags.append("low_resolution")
            block_reasons.append(f"Image resolution {w}x{h} px is below {MIN_RECON_DIM_PX}px minimum for 3D reconstruction")
        aspect = max(w, h) / max(1, min(w, h))
        if aspect >= MAX_RECON_ASPECT_RATIO:
            flags.append("extreme_aspect_ratio")
            block_reasons.append(f"Extreme aspect ratio ({w}x{h} px) unsuited for single-object 3D framing")

    evidence: Dict[str, Any] = {
        "width": w,
        "height": h,
        "vlm_available": vlm_ok,
        "manual_crop": is_manual_crop,
    }

    if loaded_pil is not None:
        layout = compute_layout_metrics(loaded_pil)
        evidence.update(layout)

        if not is_manual_crop:
            long_h = layout["long_horizontal_lines"]
            glyphs = layout["text_glyph_count"]
            rows = layout["text_row_count"]
            ext_glyphs = layout.get("external_text_glyph_count", glyphs)
            ext_rows = layout.get("external_text_row_count", rows)
            interior_solidity = layout.get("largest_interior_solidity", 1.0)
            major_blobs = layout.get("major_blob_count", 1)
            sep_pairs = layout["separated_major_pairs"]
            occ = layout["fg_occupancy"]
            clip = layout["border_clip_ratio"]
            border_u = layout["border_uniform_ratio"]

            if long_h >= 4 or (long_h >= 2 and (glyphs >= 40 or sep_pairs >= 1)):
                flags.append("spec_table_or_brochure_grid")
                block_reasons.append(
                    f"Detected ruled table/brochure layout ({long_h} horizontal rules, {glyphs} text elements)"
                )

            text_glyph_limit = 50 if vlm_ok else 35
            text_row_limit = 10 if vlm_ok else 9
            has_external_doc_text = ext_glyphs >= text_glyph_limit and ext_rows >= text_row_limit
            is_unisolated_dense_text = (
                glyphs >= text_glyph_limit
                and rows >= text_row_limit
                and (major_blobs != 1 or border_u < 0.70 or interior_solidity < 0.75)
            )
            if has_external_doc_text or is_unisolated_dense_text:
                rep_glyphs = ext_glyphs if has_external_doc_text else glyphs
                rep_rows = ext_rows if has_external_doc_text else rows
                flags.append("text_dominant_layout")
                block_reasons.append(
                    f"Text-dominant catalog/document layout detected ({rep_glyphs} glyph blobs across {rep_rows} rows)"
                )

            if sep_pairs >= 1 and border_u >= 0.55:
                flags.append("multi_product_or_collage_layout")
                block_reasons.append(
                    f"Multiple separated objects/panels detected ({layout['major_blob_count']} disjoint regions); split or crop to isolate one object"
                )

            if occ < 0.04 and border_u >= 0.60:
                flags.append("tiny_product_occupancy")
                block_reasons.append(f"Product occupies only {occ:.1%} of frame (insufficient pixel detail)")

            if occ > 0.94 and clip > 0.65:
                flags.append("heavily_clipped_or_fullbleed")
                block_reasons.append("Foreground fills frame with severe border clipping; object cannot be cleanly isolated")
            elif clip > 0.35:
                flags.append("border_clipping_warning")
                warn_notes.append(f"Moderate edge clipping detected ({clip:.2f})")

            if border_u < 0.45:
                flags.append("cluttered_background_warning")
                warn_notes.append("Non-uniform or cluttered background; inspect mask cutout before reconstruction")

    # 6. Incorporate actual Phase 2 mask_metrics when provided
    if mask_metrics and isinstance(mask_metrics, dict):
        mq = float(mask_metrics.get("mask_quality", 1.0))
        occ_m = float(mask_metrics.get("area_ratio", 0.5))
        evidence["mask_quality"] = round(mq, 3)
        evidence["mask_area_ratio"] = round(occ_m, 3)
        if mq < 0.35 or occ_m < 0.04:
            flags.append("poor_segmentation_mask")
            block_reasons.append(f"Foreground mask isolation failed quality check (quality={mq:.2f}, area={occ_m:.1%})")

    # 7. Conservative degraded-VLM gate on unverified split children
    if not vlm_ok and bool(c.get("derived_from_composite", False)) and not is_manual_crop:
        glyphs_v = int(evidence.get("text_glyph_count", 0))
        if glyphs_v >= 20 or int(evidence.get("long_horizontal_lines", 0)) >= 1:
            flags.append("conservative_degraded_vlm_split_guard")
            block_reasons.append(
                "Conservative Q1 gate under degraded VLM: composite-split child retains brochure/text structure"
            )

    eligible = len(block_reasons) == 0

    # Deterministic evidence-based ranking score in [0.0, 1.0] (strictly non-probabilistic)
    if not eligible:
        quality_score = 0.0
    else:
        res_score = min(1.0, (w * h) / 640000.0) if (w and h) else 0.4
        occ_val = float(evidence.get("mask_area_ratio") or evidence.get("fg_occupancy") or 0.5)
        occ_score = 1.0 if 0.15 <= occ_val <= 0.80 else max(0.2, min(occ_val / 0.15, (1.0 - occ_val) / 0.20))
        bg_score = float(evidence.get("border_uniform_ratio") or 0.7)
        text_penalty = min(0.5, int(evidence.get("text_glyph_count", 0)) / 80.0)
        id_bonus = 1.0 if c.get("product_match") == "EXACT_ID_MATCH" else 0.75
        quality_score = round(
            max(0.05, min(1.0, (0.30 * res_score + 0.25 * occ_score + 0.25 * bg_score + 0.20 * id_bonus) - text_penalty)),
            3,
        )

    if block_reasons:
        reason = "; ".join(block_reasons)
    elif warn_notes:
        reason = f"Eligible for 3D reconstruction with warning: {'; '.join(warn_notes)}"
    else:
        dims_label = f"{w}x{h}px" if (w and h) else "valid dimensions"
        reason = f"Eligible isolated object image ({dims_label}, evidence score {quality_score:.2f})"

    return {
        "reconstruction_eligible": eligible,
        "reconstruction_eligibility_reason": reason,
        "reconstruction_eligibility_flags": sorted(set(flags)),
        "reconstruction_quality_score": quality_score,
        "reconstruction_quality_evidence": evidence,
    }
