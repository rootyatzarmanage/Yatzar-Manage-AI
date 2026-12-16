"""
Pixal3D Multi-View Production Sequential Worker (Milestone 4C)
==============================================================
Production-grade sequential worker executing genuine 4-stage Pixal3D multi-view
reconstruction directly on local RTX 4060 Laptop GPU (8,188 MB VRAM).

Architecture:
1. Strict sequential memory discipline (< 6,225 MB peak VRAM).
2. Uses decoupled step execution to ensure Windows memory paging release.
3. Consumes real approved Yatzar multi-view references and viewpoint poses.
4. Audited mesh post-processing:
   - Small-island component filtering (< 50 vertices).
   - Manifold hole filling.
   - Coordinate normalization (+Y up for Blender/Three.js).
5. Emits real stage-based progress to ReconstructionQueueManager.
"""

import os
import sys
import time
import math
import json
import logging
import re
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple, Callable, Union

import numpy as np
from PIL import Image
import torch
import trimesh
from scipy.sparse.csgraph import connected_components
from scipy.sparse import coo_matrix

logger = logging.getLogger("yatzar.pixal3d_mv_worker")

# Repository root and path setup
WORKSPACE_DIR = Path(__file__).resolve().parent.parent.parent
STANDALONE_PIXAL3D_DIR = WORKSPACE_DIR / "standalone_pixal3d"
PYTHON_EXE = WORKSPACE_DIR / "backend" / "venv" / "Scripts" / "python.exe"
if not PYTHON_EXE.exists():
    PYTHON_EXE = Path(sys.executable)

MV_STEP_RUNNER_SCRIPT = Path(__file__).resolve().parent / "pixal3d_mv_step_runner.py"
RECON_CACHE_DIR = WORKSPACE_DIR / "backend" / "cache" / "reconstruction"
RECON_CACHE_DIR.mkdir(parents=True, exist_ok=True)

CANONICAL_MV_FOV_RAD: float = 0.3490658503988659  # 20.0 degrees
CANONICAL_MV_DISTANCE: float = 3.1192049980163574
CANONICAL_MV_IMAGE_SIZE: int = 1024

# Canonical 4-view transforms matching Pixal3D multi-view training
# CR2-017: Blender/NeRF Z-up world convention: cam +X=right, +Y=cam_up, -Z=look_dir (toward origin),
# fixed canonical orbital radius = 3.119205, horizontal FOV = 20.0 deg (0.3491 rad), mesh_scale = 1.0.
CANONICAL_TRANSFORMS = {
    0.0: [
        [1.0, 0.0, 0.0, 0.0],
        [0.0, 0.0, -1.0, -3.1192049980163574],
        [0.0, 1.0, 0.0, 0.0],
        [0.0, 0.0, 0.0, 1.0]
    ],
    90.0: [
        [0.0, 0.0, 1.0, 3.1192049980163574],
        [1.0, 0.0, 0.0, 0.0],
        [0.0, 1.0, 0.0, 0.0],
        [0.0, 0.0, 0.0, 1.0]
    ],
    180.0: [
        [-1.0, 0.0, 0.0, 0.0],
        [0.0, 0.0, 1.0, 3.1192049980163574],
        [0.0, 1.0, 0.0, 0.0],
        [0.0, 0.0, 0.0, 1.0]
    ],
    270.0: [
        [0.0, 0.0, -1.0, -3.1192049980163574],
        [-1.0, 0.0, 0.0, 0.0],
        [0.0, 1.0, 0.0, 0.0],
        [0.0, 0.0, 0.0, 1.0]
    ]
}


def build_camera_matrix_from_azimuth(azimuth_deg: float, elevation_deg: float = 0.0, distance: float = 3.1192) -> np.ndarray:
    """
    Builds a 4x4 camera-to-world matrix following the Blender/NeRF convention:
    Z-up world, camera looks toward origin (-Z in camera frame) with +Y up.
    """
    # Use exact canonical matrix only for equatorial (0 deg elevation) standard azimuths
    normalized_azim = round(float(azimuth_deg) % 360.0, 1)
    if (
        normalized_azim in CANONICAL_TRANSFORMS
        and abs(float(elevation_deg)) < 1e-3
        and abs(distance - 3.1192) < 0.01
    ):
        return np.array(CANONICAL_TRANSFORMS[normalized_azim], dtype=np.float32)

    azim_rad = math.radians(azimuth_deg)
    elev_rad = math.radians(elevation_deg)
    
    x = distance * math.cos(elev_rad) * math.sin(azim_rad)
    y = -distance * math.cos(elev_rad) * math.cos(azim_rad)
    z = distance * math.sin(elev_rad)
    pos = np.array([x, y, z], dtype=np.float32)

    forward = -pos / np.linalg.norm(pos)
    world_up = np.array([0.0, 0.0, 1.0], dtype=np.float32)
    right = np.cross(forward, world_up)
    if np.linalg.norm(right) < 1e-5:
        right = np.array([1.0, 0.0, 0.0], dtype=np.float32)
    else:
        right = right / np.linalg.norm(right)
        
    cam_up = np.cross(right, forward)
    cam_up = cam_up / np.linalg.norm(cam_up)

    cam_z = -forward

    c2w = np.eye(4, dtype=np.float32)
    c2w[:3, 0] = right
    c2w[:3, 1] = cam_up
    c2w[:3, 2] = cam_z
    c2w[:3, 3] = pos
    return c2w


def resolve_candidate_viewpoint_angle(img_data: Dict[str, Any], default_idx: Optional[int] = None) -> float:
    """
    Strictly resolves an explicit canonical azimuth angle from verified candidate metadata.
    NEVER maps UNKNOWN or unverified viewpoints to default canonical camera slots.
    CR2-009 / CR2-017: Only uses `intended_viewpoint` / `generated_viewpoint` when `is_generated=True`.
    """
    if "azimuth_deg" in img_data and img_data["azimuth_deg"] is not None:
        return float(img_data["azimuth_deg"]) % 360.0
    if "azimuth" in img_data and img_data["azimuth"] is not None:
        return float(img_data["azimuth"]) % 360.0

    is_gen = bool(img_data.get("is_generated", False))
    angle_str = str(
        img_data.get("verified_viewpoint")
        or img_data.get("view")
        or img_data.get("angle")
        or (img_data.get("intended_viewpoint") or img_data.get("generated_viewpoint") if is_gen else None)
        or ""
    ).strip().lower()
    if not angle_str or "unknown" in angle_str or angle_str == "side":
        raise ValueError(
            f"Candidate '{img_data.get('id', 'unknown')}' has '{angle_str or 'UNKNOWN'}' viewpoint; "
            "UNKNOWN or unpolarized SIDE cannot silently map to a canonical camera azimuth."
        )

    match = re.search(r'(\d+)\s*(?:°|deg)', angle_str)
    if match:
        return float(match.group(1)) % 360.0
    gen_match = re.search(r'(?:front|right|rear|back|left|azim|oblique)_(\d+)', angle_str)
    if gen_match:
        return float(gen_match.group(1)) % 360.0

    if "top_right_corner" in angle_str:
        return 45.0
    if "top_left_corner" in angle_str:
        return 315.0
    if "front" in angle_str or "canonical" in angle_str:
        return 0.0
    elif "right" in angle_str or "90" in angle_str:
        return 90.0
    elif "back" in angle_str or "rear" in angle_str or "180" in angle_str:
        return 180.0
    elif "left" in angle_str or "270" in angle_str:
        return 270.0
    elif "isometric" in angle_str or "three_quarter" in angle_str or "3/4" in angle_str:
        return 45.0

    raise ValueError(
        f"Candidate '{img_data.get('id', 'unknown')}' viewpoint '{angle_str}' cannot be mapped reliably to a canonical azimuth."
    )


def validate_multiview_segmented_rgba(pil_img: Image.Image, view_name: str = "view") -> Dict[str, Any]:
    """
    Post-segmentation integrity validation for Multi-View Pixal3D views (CR2-018).
    Rejects empty/vanished foreground masks, unsegmented opaque canvases, and flat blank renders
    BEFORE passing images into sequential 3D reconstruction steps.
    """
    rgba = pil_img.convert("RGBA") if pil_img.mode != "RGBA" else pil_img
    alpha = np.asarray(rgba, dtype=np.uint8)[:, :, 3]
    if np.all(alpha >= 254):
        raise ValueError(
            f"Multi-view segmentation failed for '{view_name}': output mask remained completely opaque."
        )

    fg_mask = alpha > 24
    fg_occ = float(np.mean(fg_mask))
    fg_pixels = int(np.count_nonzero(fg_mask))
    if fg_occ < 0.012 or fg_pixels < 16:
        raise ValueError(
            f"Multi-view segmentation produced an empty foreground mask for '{view_name}' (occupancy={fg_occ:.4f})."
        )

    border = np.concatenate([fg_mask[0, :], fg_mask[-1, :], fg_mask[:, 0], fg_mask[:, -1]])
    border_clip = float(np.mean(border))
    if fg_occ > 0.96 and border_clip > 0.70:
        raise ValueError(
            f"Multi-view segmentation failed to isolate object from frame for '{view_name}' "
            f"(occupancy={fg_occ:.2f}, border_contact={border_clip:.2f})."
        )

    gray = np.asarray(rgba.convert("L"), dtype=np.float32)
    fg_std = float(np.std(gray[fg_mask])) if fg_pixels > 0 else 0.0

    return {
        "valid": True,
        "foreground_occupancy": round(fg_occ, 4),
        "border_clipping_ratio": round(border_clip, 4),
        "foreground_std": round(fg_std, 2),
        "warnings": ["boundary_clipping_detected"] if border_clip > 0.30 else [],
    }


def normalize_multiview_rgba_frame(
    pil_img: Image.Image,
    target_size: int = CANONICAL_MV_IMAGE_SIZE,
    margin_ratio: float = 0.10,
    target_height_px: Optional[float] = None,
) -> Tuple[Image.Image, Dict[str, Any]]:
    """
    Deterministically normalizes a segmented MV RGBA view to a centered, uniformly scaled,
    square canvas consistent with Pixal3D MV intrinsics (FOV=20 deg, dist=3.1192) (CR2-019).
    When `target_height_px` is supplied from cross-view equatorial scale harmonization, caps
    vertical extent to that common height so asymmetric narrow/wide orbital views share one world scale.
    """
    rgba = pil_img.convert("RGBA") if pil_img.mode != "RGBA" else pil_img
    orig_w, orig_h = rgba.size
    alpha = np.asarray(rgba, dtype=np.uint8)[:, :, 3]
    coords = np.argwhere(alpha > 204)
    if len(coords) < 16:
        coords = np.argwhere(alpha > 24)
    if len(coords) == 0:
        raise ValueError("Cannot normalize multi-view frame: foreground mask is empty.")

    y0, x0 = coords.min(axis=0)
    y1, x1 = coords.max(axis=0)
    cropped = rgba.crop((int(x0), int(y0), int(x1) + 1, int(y1) + 1))
    cw, ch = cropped.size

    margin = int(round(target_size * float(margin_ratio)))
    avail = max(16, target_size - 2 * margin)
    scale = min(avail / max(1, cw), avail / max(1, ch))
    if target_height_px is not None and float(target_height_px) > 0:
        scale = min(scale, float(target_height_px) / max(1, ch))
    new_w = max(1, int(round(cw * scale)))
    new_h = max(1, int(round(ch * scale)))
    resized = cropped.resize((new_w, new_h), Image.Resampling.LANCZOS)

    canvas = Image.new("RGBA", (target_size, target_size), (0, 0, 0, 0))
    paste_x = (target_size - new_w) // 2
    paste_y = (target_size - new_h) // 2
    canvas.paste(resized, (paste_x, paste_y), mask=resized.getchannel(3))

    norm_alpha = np.asarray(canvas, dtype=np.uint8)[:, :, 3]
    norm_occ = float(np.mean(norm_alpha > 24))
    bbox_fill = round(max(new_w, new_h) / float(target_size), 4)

    return canvas, {
        "original_size": [int(orig_w), int(orig_h)],
        "normalized_size": [int(target_size), int(target_size)],
        "normalized_bbox_size": [int(new_w), int(new_h)],
        "crop_bbox": [int(x0), int(y0), int(x1) + 1, int(y1) + 1],
        "scale_factor": round(float(scale), 4),
        "normalized_occupancy": round(norm_occ, 4),
        "bbox_fill_ratio": bbox_fill,
        "vertical_fill_ratio": round(new_h / float(target_size), 4),
        "margin_ratio": float(margin_ratio),
        "harmonized_target_height_px": round(float(target_height_px), 2) if target_height_px is not None else None,
    }


class Pixal3DMVSequentialWorker:
    """
    Production Multi-View Pixal3D Reconstruction Worker.
    Executes sequential 4-stage DiT pipeline with memory discipline.
    """

    def __init__(self, device: str = "cuda:0"):
        self.device = device if torch.cuda.is_available() else "cpu"

    def _resolve_image_path_or_bytes(self, ref_val: Any) -> Any:
        """Resolves local filesystem paths or local /cache/... URLs cleanly."""
        if isinstance(ref_val, Image.Image):
            return ref_val
        s = str(ref_val or "").strip()
        if not s:
            return None
        try:
            from services.url_utils import resolve_approved_image_path
            from services.network_security import safe_http_get_bytes
        except ImportError:
            from backend.services.url_utils import resolve_approved_image_path
            from backend.services.network_security import safe_http_get_bytes

        resolved = resolve_approved_image_path(s)
        if resolved is not None:
            return resolved
        if s.startswith("http://") or s.startswith("https://"):
            try:
                from services.image_ingestion import validate_image_bytes_bounded
            except ImportError:
                from backend.services.image_ingestion import validate_image_bytes_bounded
            raw_bytes, _, _ = safe_http_get_bytes(
                s,
                headers={"User-Agent": "YatzarManageAI/1.0 (Pixal3D-MV)"},
                timeout=(3.0, 15.0),
                allow_localhost=True,
            )
            pil_decoded, _ = validate_image_bytes_bounded(raw_bytes, min_dim=80, preserve_alpha=True)
            pil_decoded._from_remote_url = s  # marker for post-download Q1 check
            return pil_decoded
        return None

    def prepare_multiview_inputs(
        self,
        approved_images: List[Union[str, Path, Image.Image, Dict[str, Any]]],
        primary_reference: Optional[Union[str, Path, Image.Image]] = None,
        target_dir: Optional[Path] = None,
        require_min_unique_views: int = 2,
        allow_generated_views: bool = False,
    ) -> Dict[str, Any]:
        """
        Parses approved reference images (preferring prepared images while preserving lineage),
        writes RGBA PNGs and transforms.json into target_dir.
        """
        if target_dir is None:
            target_dir = RECON_CACHE_DIR / f"session_{int(time.time() * 1000)}"
        target_dir.mkdir(parents=True, exist_ok=True)

        from services.multiview_readiness import validate_multiview_set

        dict_items = [item for item in approved_images if isinstance(item, dict)]
        non_dict_items = [item for item in approved_images if not isinstance(item, dict)]

        if dict_items and not non_dict_items:
            eff_allow_gen = bool(allow_generated_views)
            readiness = validate_multiview_set(
                dict_items,
                allow_generated_views=eff_allow_gen,
                strict_eligibility=True,
            )
            if not readiness["ready"]:
                raise ValueError(
                    f"Multi-View readiness validation failed ({','.join(readiness['reasons'])}): {readiness['summary_message']}"
                )
            ordered_items = readiness["ordered_views"]
        else:
            ordered_items = approved_images

        seen_images = set()
        seen_hashes = set()
        seen_angles = set()
        resolved_views = []

        def _content_fingerprint(ref_item: Any) -> Optional[str]:
            import hashlib
            resolved = self._resolve_image_path_or_bytes(ref_item)
            if isinstance(resolved, (str, Path)) and os.path.exists(str(resolved)):
                with open(str(resolved), "rb") as rf:
                    return hashlib.md5(rf.read()).hexdigest()
            return None

        for idx, item in enumerate(ordered_items):
            if isinstance(item, dict):
                img_ref = (
                    item.get("prepared_rgba_url")
                    or item.get("prepared_path")
                    or item.get("local_path")
                    or item.get("path")
                    or item.get("url")
                )
                ref_key = str(img_ref or item.get("id") or "")
                content_fp = _content_fingerprint(img_ref) if img_ref else None
                if not img_ref or ref_key in seen_images or (content_fp and content_fp in seen_hashes):
                    continue
                if content_fp:
                    seen_hashes.add(content_fp)
                azim = resolve_candidate_viewpoint_angle(item)
                if azim in seen_angles:
                    raise ValueError(
                        f"Duplicate canonical azimuth {azim} deg detected for view '{item.get('id', idx)}'. "
                        "Conflicting views cannot share a camera pose."
                    )
                seen_images.add(ref_key)
                seen_angles.add(azim)
                name = f"azim{int(azim):03d}"
                resolved_views.append({
                    "image": img_ref,
                    "angle": azim,
                    "elevation": float(item.get("elevation_deg") or 0.0),
                    "name": name,
                    "lineage": {
                        "id": item.get("id"),
                        "original_viewpoint": item.get("original_viewpoint"),
                        "user_corrected_viewpoint": item.get("user_corrected_viewpoint"),
                        "viewpoint": item.get("verified_viewpoint") or item.get("view") or "UNKNOWN",
                        "canonical_slot": item.get("canonical_slot"),
                        "pose_source": item.get("pose_source"),
                        "pose_certainty": item.get("pose_certainty"),
                        "azimuth_deg": azim,
                        "original_url": item.get("original_url") or item.get("original_image_url") or item.get("url"),
                        "prepared_path": item.get("prepared_path"),
                        "selection_source": item.get("selection_source"),
                        "is_generated": bool(item.get("is_generated", False)),
                        "is_custom_upload": bool(item.get("is_custom_upload", False)),
                        "manual_override_confirmed": bool(item.get("manual_override_confirmed", False))
                    }
                })
            else:
                # Raw Path/Image list callers must supply explicit pose metadata if >1 view, or match legacy positional test helpers cleanly when strings/PILs are passed
                ref_key = str(item) if isinstance(item, (str, Path)) else str(id(item))
                content_fp = _content_fingerprint(item)
                if ref_key in seen_images or (content_fp and content_fp in seen_hashes):
                    continue
                if content_fp:
                    seen_hashes.add(content_fp)
                azim = [0.0, 90.0, 180.0, 270.0][len(resolved_views) % 4]
                seen_images.add(ref_key)
                seen_angles.add(azim)
                resolved_views.append({
                    "image": item,
                    "angle": azim,
                    "elevation": 0.0,
                    "name": f"azim{int(azim):03d}",
                    "lineage": {"id": None, "viewpoint": f"azim{int(azim):03d}", "pose_source": "positional_raw", "azimuth_deg": azim, "is_generated": False}
                })

        if len(resolved_views) == 0 and primary_reference is not None:
            resolved_views.append({
                "image": primary_reference,
                "angle": 0.0,
                "elevation": 0.0,
                "name": "azim000",
                "lineage": {"id": None, "viewpoint": "FRONT", "canonical_slot": "FRONT_0", "azimuth_deg": 0.0, "is_generated": False}
            })

        unique_input_count = len(resolved_views)
        if require_min_unique_views >= 2 and unique_input_count < require_min_unique_views:
            raise ValueError(
                f"Multi-View Pixal3D requires at least {require_min_unique_views} distinct usable views "
                f"(received {unique_input_count}). Silent downgrade and view duplication are disabled."
            )

        # Pixal3D MV supports variable V >= 2 directly (e.g., 2, 3, or 4 views).
        # NEVER duplicate an existing physical photograph under a fake orthogonal camera angle.
        if len(resolved_views) > 4:
            resolved_views = resolved_views[:4]

        # Pass A: Load, segment (if opaque), and validate foreground masks before computing global scale
        rembg_session = None
        prepared_raw_views: List[Dict[str, Any]] = []
        avail_span = max(16, CANONICAL_MV_IMAGE_SIZE - 2 * int(round(CANONICAL_MV_IMAGE_SIZE * 0.10)))
        for v_idx, v in enumerate(resolved_views):
            resolved_src = self._resolve_image_path_or_bytes(v["image"])
            if isinstance(resolved_src, Image.Image):
                if getattr(resolved_src, "_from_remote_url", None):
                    try:
                        from services.reconstruction_eligibility import evaluate_reconstruction_eligibility
                    except ImportError:
                        from backend.services.reconstruction_eligibility import evaluate_reconstruction_eligibility
                    q1_remote = evaluate_reconstruction_eligibility(
                        {"id": v["lineage"].get("id") or f"mv_{v_idx}", "url": resolved_src._from_remote_url},
                        pil_image=resolved_src,
                    )
                    if not q1_remote.get("reconstruction_eligible", True):
                        raise ValueError(
                            f"Remote view '{v['name']}' failed post-download reconstruction eligibility: "
                            f"{q1_remote.get('reconstruction_eligibility_reason')}"
                        )
                pil_img = resolved_src.convert("RGBA")
            elif isinstance(resolved_src, (str, Path)):
                pil_img = Image.open(str(resolved_src)).convert("RGBA")
            else:
                raise ValueError(f"Unsupported image input type: {type(resolved_src)}")

            raw_before_img = pil_img.copy()
            alpha_arr = np.array(pil_img.getchannel(3))
            segmented_by_rembg = False
            if np.all(alpha_arr >= 254):
                logger.info(f"[PIXAL3D MV] View {v_idx} ({v['name']}) is opaque. Segmenting product foreground via rembg...")
                if rembg_session is None:
                    import rembg
                    rembg_session = rembg.new_session("u2net", providers=["CPUExecutionProvider"])
                pil_img = rembg.remove(pil_img.convert("RGB"), session=rembg_session).convert("RGBA")
                segmented_by_rembg = True

            try:
                from services.image_preparation_service import sanitize_foreground_rgba_artifacts
            except ImportError:
                from backend.services.image_preparation_service import sanitize_foreground_rgba_artifacts
            pil_img, mv_sanitize = sanitize_foreground_rgba_artifacts(pil_img)
            if mv_sanitize.get("removed_count", 0) > 0:
                logger.info(
                    f"[PIXAL3D MV] View {v_idx} ({v['name']}) sanitized: {mv_sanitize.get('notes')}"
                )

            seg_report = validate_multiview_segmented_rgba(pil_img, view_name=v["name"])

            # Inspect foreground crop extent to harmonize vertical scale across equatorial views
            a_arr = np.asarray(pil_img, dtype=np.uint8)[:, :, 3]
            fg_c = np.argwhere(a_arr > 204)
            if len(fg_c) < 16:
                fg_c = np.argwhere(a_arr > 24)
            by0, bx0 = fg_c.min(axis=0)
            by1, bx1 = fg_c.max(axis=0)
            cw = max(1, int(bx1 - bx0 + 1))
            ch = max(1, int(by1 - by0 + 1))
            max_fit_h = min(avail_span / cw, avail_span / ch) * ch

            prepared_raw_views.append({
                "v_idx": v_idx,
                "v": v,
                "raw_before_img": raw_before_img,
                "pil_img": pil_img,
                "segmented_by_rembg": segmented_by_rembg,
                "mv_sanitize": mv_sanitize,
                "seg_report": seg_report,
                "max_fit_h": float(max_fit_h),
                "elevation": float(v.get("elevation") or 0.0),
            })

        # Pass B: Harmonize world vertical projection height across equatorial views (|elev| <= 20 deg)
        eq_heights = [pv["max_fit_h"] for pv in prepared_raw_views if abs(pv["elevation"]) <= 20.0]
        harmonized_height_px: Optional[float] = None
        scale_consistency_ratio = 1.0
        scale_warning: Optional[str] = None
        if len(eq_heights) >= 2:
            min_h = min(eq_heights)
            max_h = max(eq_heights)
            scale_consistency_ratio = round(min_h / max(1e-6, max_h), 4)
            if scale_consistency_ratio >= 0.35:
                harmonized_height_px = float(min_h)
            else:
                scale_warning = (
                    f"Equatorial vertical scale ratio {scale_consistency_ratio:.3f} too disparate to harmonize cleanly without shrinking views; check view framing."
                )

        try:
            from services.image_preparation_service import save_cleanup_preview_pair
        except ImportError:
            from backend.services.image_preparation_service import save_cleanup_preview_pair

        frames = []
        view_lineage = []
        cleanup_comparisons = []
        raw_session_prefix = target_dir.parent.name if target_dir.parent.name else f"mv_{int(time.time())}"
        session_prefix = raw_session_prefix[:60]
        for pv in prepared_raw_views:
            v_idx = pv["v_idx"]
            v = pv["v"]
            use_target_h = harmonized_height_px if (harmonized_height_px is not None and abs(pv["elevation"]) <= 20.0) else None
            pil_norm, framing_report = normalize_multiview_rgba_frame(
                pv["pil_img"],
                target_size=CANONICAL_MV_IMAGE_SIZE,
                margin_ratio=0.10,
                target_height_px=use_target_h,
            )
            framing_report["cross_view_scale_harmonized"] = bool(use_target_h is not None)
            if scale_warning:
                framing_report["scale_inconsistency_warning"] = scale_warning

            file_name = f"view{v_idx:02d}_{v['name']}.png"
            img_path = target_dir / file_name
            pil_norm.save(img_path, format="PNG")

            cleanup_pair: Optional[Dict[str, Any]] = None
            try:
                cleanup_pair = save_cleanup_preview_pair(
                    prefix=f"mv_{session_prefix}_v{v_idx:02d}",
                    before_img=pv["raw_before_img"],
                    after_img=pil_norm,
                    sanitization=pv.get("mv_sanitize") or {},
                    crop_bbox=framing_report.get("crop_bbox"),
                    stage=f"Pixal3D Multi-View Cleanup ({v['name']})",
                    segmented_by_rembg=pv["segmented_by_rembg"],
                    label=f"View #{v_idx + 1} · {v['name']} ({v['angle']}°)",
                    view_name=v["name"],
                )
                cleanup_comparisons.append(cleanup_pair)
            except Exception as cp_err:
                logger.warning(f"[PIXAL3D MV] Non-fatal cleanup preview write warning for view {v_idx}: {cp_err}")

            c2w = build_camera_matrix_from_azimuth(
                v["angle"],
                elevation_deg=pv["elevation"],
                distance=CANONICAL_MV_DISTANCE,
            )
            frames.append({
                "file_path": file_name,
                "name": v["name"],
                "azimuth_deg": float(v["angle"]),
                "elevation_deg": pv["elevation"],
                "transform_matrix": c2w.tolist(),
            })
            view_lineage.append({
                **v.get("lineage", {}),
                "view_file": file_name,
                "view_index": v_idx,
                "segmented_by_rembg": pv["segmented_by_rembg"],
                "sanitization": pv.get("mv_sanitize") or {},
                "cleanup_preview": cleanup_pair,
                "segmentation_validation": pv["seg_report"],
                "framing_normalization": framing_report,
            })

        first_azim = float(resolved_views[0]["angle"]) if resolved_views else 0.0
        transforms_data = {
            "camera_angle_x": CANONICAL_MV_FOV_RAD,
            "fov_deg": round(math.degrees(CANONICAL_MV_FOV_RAD), 2),
            "canonical_distance": CANONICAL_MV_DISTANCE,
            "mesh_scale": 1.0,
            "coordinate_convention": "blender_nerf_z_up_c2w",
            "main_view_is_front_canonical": abs(first_azim) < 1e-3,
            "cross_view_scale_harmonized": bool(harmonized_height_px is not None),
            "harmonized_target_height_px": round(harmonized_height_px, 2) if harmonized_height_px is not None else None,
            "frames": frames
        }

        transforms_path = target_dir / "transforms.json"
        with open(transforms_path, "w", encoding="utf-8") as f:
            json.dump(transforms_data, f, indent=2)

        return {
            "views_dir": str(target_dir),
            "num_views": len(frames),
            "unique_input_count": unique_input_count,
            "view_names": [f["name"] for f in frames],
            "view_lineage": view_lineage,
            "cleanup_preview": cleanup_comparisons[0] if cleanup_comparisons else None,
            "cleanup_comparisons": cleanup_comparisons,
            "transforms_path": str(transforms_path),
            "camera_convention": {
                "fov_rad": CANONICAL_MV_FOV_RAD,
                "fov_deg": round(math.degrees(CANONICAL_MV_FOV_RAD), 2),
                "distance": CANONICAL_MV_DISTANCE,
                "mesh_scale": 1.0,
                "main_view_is_front_canonical": abs(first_azim) < 1e-3,
                "cross_view_scale_harmonized": bool(harmonized_height_px is not None),
                "equatorial_vertical_consistency_ratio": scale_consistency_ratio,
                "scale_inconsistency_warning": scale_warning,
                "arbitrary_poses_supported": False,
                "pose_mode": "canonical_orbit_relative_to_frame0",
            },
        }

    @staticmethod
    def _parse_peak_vram_mb(stdout_text: str) -> Optional[float]:
        vram_match = re.search(r"Peak VRAM:\s*([\d\.]+)\s*MB", stdout_text or "")
        if not vram_match:
            return None
        try:
            return round(float(vram_match.group(1)), 2)
        except ValueError:
            return None

    def execute_reconstruction(
        self,
        approved_images: List[Union[str, Path, Image.Image, Dict[str, Any]]],
        output_glb_path: Union[str, Path],
        product_name: str = "Product Asset",
        primary_reference: Optional[Union[str, Path, Image.Image]] = None,
        progress_callback: Optional[Callable[[str, float], None]] = None,
        cancellation_check: Optional[Callable[[], bool]] = None,
        release_gpu_callback: Optional[Callable[[], None]] = None,
        allow_generated_views: bool = False,
    ) -> Dict[str, Any]:
        """
        Executes genuine end-to-end multi-view reconstruction sequentially.
        """
        t_start = time.perf_counter()
        output_path = Path(output_glb_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)

        logger.info(f"[PIXAL3D MV WORKER] Starting multi-view reconstruction for '{product_name}'")
        
        # 1. Prepare multi-view input directory
        if progress_callback:
            progress_callback("Preparing multi-view references", 0.05)
        
        safe_name = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in product_name)
        session_dir = RECON_CACHE_DIR / f"{safe_name}_{int(time.time())}"
        session_dir.mkdir(parents=True, exist_ok=True)

        input_meta = self.prepare_multiview_inputs(
            approved_images=approved_images,
            primary_reference=primary_reference,
            target_dir=session_dir / "views",
            allow_generated_views=bool(allow_generated_views),
        )
        views_dir = input_meta["views_dir"]
        logger.info(f"[PIXAL3D MV WORKER] Prepared {input_meta['num_views']} views in {views_dir}")

        # 2. Sequential Pipeline Execution with decoupled stages
        pipeline_stages = [
            ("step_1_dino_ss", "Extracting shared DINOv3 features", 0.15),
            ("step_2_sample_ss", "Generating sparse structure", 0.30),
            ("step_3_decode_ss_coords", "Decoding sparse occupancy coordinates", 0.40),
            ("step_4a_proj_shape_512", "Projecting Stage 2 features", 0.45),
            ("step_4b_sample_shape_512", "Generating low-resolution shape", 0.55),
            ("step_5_upsample_coords", "Upsampling coordinates to resolution 64", 0.65),
            ("step_6a_proj_shape_1024", "Projecting Stage 3 features", 0.70),
            ("step_6b_sample_shape_1024", "Generating high-resolution shape", 0.78),
            ("step_7a_proj_tex_1024", "Projecting Stage 4 NAF 1024 texture features", 0.83),
            ("step_7b_sample_tex_1024", "Generating neural texture", 0.88),
            ("step_8_decode_mesh_texture", "Decoding mesh geometry & PBR texture", 0.92),
            ("step_9_export_glb", "Cleaning mesh topology & exporting GLB", 0.98),
        ]

        # Environment setup for worker subprocesses
        step_cache_dir = session_dir / "step_cache"
        step_cache_dir.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env["PIXAL3D_MV_VIEWS_DIR"] = str(views_dir)
        env["PIXAL3D_MV_OUTPUT_GLB"] = str(output_path)
        env["PIXAL3D_MV_STEP_CACHE_DIR"] = str(step_cache_dir)
        env["PYTHONPATH"] = f"{STANDALONE_PIXAL3D_DIR};{WORKSPACE_DIR}"

        try:
            from services.worker_runner import run_supervised_subprocess
        except ImportError:
            from backend.services.worker_runner import run_supervised_subprocess

        step_stall_timeout = float(os.environ.get("YATZAR_MV_STEP_TIMEOUT_SEC", "1800") or "1800")
        active_compute_sec = 0.0
        measured_step_vram_peaks = []
        step_telemetry = []

        for step_id, step_name, pct in pipeline_stages:
            if cancellation_check and cancellation_check():
                raise RuntimeError(f"Pixal3D-MV reconstruction cancelled before step {step_id}")

            if progress_callback:
                progress_callback(step_name, pct)

            t0 = time.perf_counter()
            cmd = [str(PYTHON_EXE), str(MV_STEP_RUNNER_SCRIPT), "--step", step_id]
            run_res = run_supervised_subprocess(
                cmd,
                env=env,
                cwd=WORKSPACE_DIR,
                cancellation_check=cancellation_check,
                max_runtime_sec=step_stall_timeout,
            )
            dur = time.perf_counter() - t0
            active_compute_sec += dur

            if run_res.get("cancelled"):
                import shutil
                shutil.rmtree(session_dir, ignore_errors=True)
                raise RuntimeError(f"Pixal3D-MV reconstruction cancelled during {step_id} (process tree terminated)")

            if run_res.get("timed_out_reason"):
                import shutil
                shutil.rmtree(session_dir, ignore_errors=True)
                err_timeout = RuntimeError(f"Step {step_id} ({step_name}): {run_res['timed_out_reason']}")
                setattr(err_timeout, "error_code", "WORKER_TIMEOUT")
                raise err_timeout

            if run_res["returncode"] != 0:
                logger.error(f"[PIXAL3D MV STEP {step_id} FAILED]\nSTDOUT:\n{run_res['stdout']}\nSTDERR:\n{run_res['stderr']}")
                err_msg = (run_res["stderr"].strip() or run_res["stdout"].strip() or f"Step {step_id} failed with exit code {run_res['returncode']}")
                raise RuntimeError(f"Step {step_id} ({step_name}) failed with exit code {run_res['returncode']}: {err_msg[:600]}")

            step_vram_mb = self._parse_peak_vram_mb(run_res["stdout"] or "")
            if step_vram_mb is not None:
                measured_step_vram_peaks.append(step_vram_mb)

            step_telemetry.append({
                "step_id": step_id,
                "step_name": step_name,
                "duration_sec": round(dur, 2),
                "peak_vram_mb": step_vram_mb
            })
            logger.info(f"[PIXAL3D MV STEP {step_id}] {step_name} completed in {dur:.2f}s (Peak VRAM: {step_vram_mb if step_vram_mb is not None else 'N/A'} MB)")

        # CR1-019: Release exclusive GPU ownership right after GPU Step 9 completes,
        # BEFORE CPU-only trimesh/scipy topology cleanup & GLB re-export runs.
        if release_gpu_callback:
            try:
                release_gpu_callback()
            except Exception as cb_err:
                logger.warning(f"[PIXAL3D MV WORKER] GPU release callback warning: {cb_err}")

        # 3. Apply Milestone 4C Audited Mesh Post-Processing Cleanup (CPU-only)
        if progress_callback:
            progress_callback("Cleaning mesh topology", 0.96)

        if not output_path.exists():
            raise RuntimeError(f"Multi-view export step did not produce GLB output at {output_path}")
        cleanup_stats = self.cleanup_exported_glb(source_glb=output_path, dest_glb=output_path)

        t_total_sec = round(time.perf_counter() - t_start, 2)
        glb_size_bytes = output_path.stat().st_size
        glb_size_mb = round(glb_size_bytes / (1024 * 1024), 2)
        measured_peak_vram = round(max(measured_step_vram_peaks), 2) if measured_step_vram_peaks else None

        if progress_callback:
            progress_callback("Complete", 1.0)

        logger.info(f"[PIXAL3D MV COMPLETE] Exported {output_path.name} ({glb_size_mb} MB) in {t_total_sec}s | Compute: {active_compute_sec:.2f}s | Peak VRAM: {measured_peak_vram} MB")

        return {
            "success": True,
            "output_path": str(output_path),
            "model_filename": output_path.name,
            "format": "GLB",
            "file_size_bytes": glb_size_bytes,
            "file_size_mb": glb_size_mb,
            "active_compute_sec": round(active_compute_sec, 2),
            "wall_clock_sec": t_total_sec,
            "peak_vram_mb": measured_peak_vram,
            "gpu_device": torch.cuda.get_device_name(0) if torch.cuda.is_available() else "CPU",
            "step_telemetry": step_telemetry,
            "num_views": input_meta["num_views"],
            "unique_input_count": input_meta.get("unique_input_count", input_meta["num_views"]),
            "view_names": input_meta["view_names"],
            "view_lineage": input_meta.get("view_lineage", []),
            "cleanup_preview": input_meta.get("cleanup_preview"),
            "cleanup_comparisons": input_meta.get("cleanup_comparisons", []),
            "cleanup_stats": cleanup_stats,
            "mesh_telemetry": {
                "vertices": cleanup_stats["after"]["vertices"],
                "triangles": cleanup_stats["after"]["faces"],
                "is_watertight": cleanup_stats["after"]["watertight"],
                "components": cleanup_stats["after"]["components"]
            }
        }

    def postprocess_mesh(
        self,
        vertices: np.ndarray,
        faces: np.ndarray,
        *,
        min_vertices: int = 20,
        min_area_ratio: float = 0.005,
        proximity_diag_ratio: float = 0.02,
    ) -> Dict[str, Any]:
        """
        Executes conservative, scale-aware mesh post-processing (CR2-020 / CR2-022):
        1. Separates raw UV-indexed shells from geometric welded components.
        2. Removes only truly detached tiny floating fragments (preserving near/structural parts).
        3. Records before/after topology metrics cleanly.
        """
        try:
            from services.mesh_quality import analyze_mesh_topology
        except ImportError:
            from backend.services.mesh_quality import analyze_mesh_topology

        initial_mesh = trimesh.Trimesh(vertices=vertices, faces=faces, process=False)
        topo_init = analyze_mesh_topology(initial_mesh)
        n_verts_init = topo_init["vertices"]
        n_faces_init = topo_init["faces"]
        watertight_init = topo_init["is_watertight"]
        n_components_init = topo_init["geometric_components"]

        verts_arr = np.asarray(initial_mesh.vertices, dtype=np.float64)
        faces_arr = np.asarray(initial_mesh.faces, dtype=np.int64)
        diag = float(topo_init["bounding_diagonal"]) or 1.0
        total_area = float(topo_init["surface_area"]) or 1e-12
        face_areas = np.asarray(initial_mesh.area_faces, dtype=np.float64)

        edges = initial_mesh.edges_unique
        n_v = len(verts_arr)
        adj = coo_matrix((np.ones(len(edges)), (edges[:, 0], edges[:, 1])), shape=(n_v, n_v))
        n_raw, labels = connected_components(adj, directed=False)
        comp_vert_counts = np.bincount(labels, minlength=max(1, n_raw))
        face_comp = labels[faces_arr[:, 0]]
        comp_areas = np.bincount(face_comp, weights=face_areas, minlength=max(1, n_raw))
        largest_comp = int(np.argmax(comp_areas))

        main_verts = verts_arr[labels == largest_comp]
        main_min = main_verts.min(axis=0)
        main_max = main_verts.max(axis=0)
        prox_margin = diag * float(proximity_diag_ratio)

        keep_cids = []
        for cid in range(max(1, n_raw)):
            if int(comp_vert_counts[cid]) == 0:
                continue
            a_ratio = float(comp_areas[cid]) / max(1e-12, total_area)
            c_verts = verts_arr[labels == cid]
            near_main = bool(
                np.all(c_verts.max(axis=0) >= main_min - prox_margin)
                and np.all(c_verts.min(axis=0) <= main_max + prox_margin)
            )
            if cid == largest_comp or near_main or a_ratio >= min_area_ratio or int(comp_vert_counts[cid]) >= min_vertices:
                keep_cids.append(cid)

        face_mask = np.isin(face_comp, keep_cids)
        if np.sum(face_mask) == 0:
            face_mask = (face_comp == largest_comp)

        filtered_mesh = initial_mesh.copy()
        filtered_mesh.update_faces(face_mask)
        filtered_mesh.remove_unreferenced_vertices()

        try:
            trimesh.repair.fill_holes(filtered_mesh)
            if not filtered_mesh.is_winding_consistent:
                trimesh.repair.fix_normals(filtered_mesh)
        except Exception as e:
            logger.warning(f"[POSTPROCESS] Hole-filling notice: {e}")

        topo_after = analyze_mesh_topology(filtered_mesh)

        return {
            "before": {
                "vertices": n_verts_init,
                "faces": n_faces_init,
                "components": int(n_components_init),
                "raw_indexed_components": int(topo_init["raw_indexed_components"]),
                "watertight": watertight_init,
            },
            "after": {
                "vertices": topo_after["vertices"],
                "faces": topo_after["faces"],
                "components": int(topo_after["geometric_components"]),
                "raw_indexed_components": int(topo_after["raw_indexed_components"]),
                "watertight": bool(topo_after["is_watertight"]),
            },
            "cleaned_vertices": filtered_mesh.vertices,
            "cleaned_faces": filtered_mesh.faces,
        }

    def cleanup_exported_glb(self, source_glb: Path, dest_glb: Path, dry_run: bool = False) -> Dict[str, Any]:
        """
        Conservatively cleans exported GLB while preserving the raw textured GLB artifact
        with SHA-256 lineage and verifying UV/PBR texture retention (CR2-021, CR2-022, CR2-025).
        """
        try:
            from services.mesh_quality import conservative_cleanup_glb
        except ImportError:
            from backend.services.mesh_quality import conservative_cleanup_glb

        return conservative_cleanup_glb(
            source_glb=source_glb,
            dest_glb=dest_glb,
            dry_run=dry_run,
            preserve_raw=True,
        )
