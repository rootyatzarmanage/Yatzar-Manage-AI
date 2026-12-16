"""
Yatzar Phase 2: Reconstruction-Ready Image Preparation Service.

Performs automated image preparation for selected reference views:
1. Product foreground segmentation via rembg (preserving physical geometry, thin elements, logos).
2. Background isolation and handling (clean RGBA and white-background RGB).
3. External annotation detection and safe quarantine (distinguishes external watermarks/diagram text
   from physical printed product labels; strictly zero generative inpainting).
4. Mask-Quality Gate (validates area coverage, fragmentation, boundary clipping).
5. Immutable source reference preservation (original remains untouched, derived prepared asset generated).
6. Manual human-in-the-loop crop execution (creates derived cropped reference for active selection).
"""

import os
import uuid
import hashlib
import logging
from enum import Enum
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple, Union

import numpy as np
import cv2
from PIL import Image
from pydantic import BaseModel, Field

import rembg

logger = logging.getLogger(__name__)

# Cache directory for derived prepared and cropped references
PREPARED_CACHE_DIR = Path(__file__).resolve().parent.parent / "cache" / "prepared"
PREPARED_CACHE_DIR.mkdir(parents=True, exist_ok=True)


class PreparationStatus(str, Enum):
    PASSED = "PASSED"
    WARNING = "WARNING"
    FAILED = "FAILED"


class ExternalAnnotationStatus(str, Enum):
    CLEAN = "CLEAN"
    MARGINAL_REMOVED = "MARGINAL_REMOVED"
    FLAGGED_FOR_REVIEW = "FLAGGED_FOR_REVIEW"
    CONTAMINATED = "CONTAMINATED"


class PreparationResult(BaseModel):
    """
    Normalized Phase 2 Output Contract for Prepared References.
    """
    original_path: str = Field(..., description="Unmodified original reference image file path")
    prepared_path: str = Field(..., description="Derived prepared reference image file path (white/clean background)")
    prepared_rgba_path: Optional[str] = Field(None, description="Derived transparent RGBA image file path")
    mask_path: Optional[str] = Field(None, description="Derived binary mask image file path")
    
    view: str = Field("UNKNOWN", description="Viewpoint classification from Phase 1")
    view_confidence: float = Field(0.0, description="Confidence of the viewpoint classification")
    
    segmentation_status: PreparationStatus = Field(PreparationStatus.PASSED, description="Mask quality gate status")
    mask_quality: float = Field(1.0, description="Quality score of the foreground mask (0.0 to 1.0)")
    background_removed: bool = Field(True, description="Whether background was successfully isolated")
    
    external_annotation_status: ExternalAnnotationStatus = Field(
        ExternalAnnotationStatus.CLEAN,
        description="Annotation detection and isolation status"
    )
    
    manual_adjustment: bool = Field(False, description="Whether this reference underwent human-in-the-loop adjustment")
    manual_adjustment_type: Optional[str] = Field(None, description="Type of manual adjustment (e.g. 'CROP')")
    
    width: int = Field(0, description="Prepared image width in pixels")
    height: int = Field(0, description="Prepared image height in pixels")
    
    explanation: str = Field("", description="Diagnostic details on preparation and mask quality")
    metrics: Dict[str, Any] = Field(default_factory=dict, description="Detailed geometric and mask metrics")


def _cluster_horizontal_text_rows(
    small_comps: List[Dict[str, Any]],
    img_h: int,
) -> set:
    """Identifies component labels that align along horizontal word/caption bands."""
    if len(small_comps) < 2:
        return set()

    y_tol = max(10.0, img_h * 0.032)
    sorted_comps = sorted(small_comps, key=lambda c: c["cy"])
    rows: List[List[Dict[str, Any]]] = []
    for comp in sorted_comps:
        placed = False
        for row in rows:
            mean_cy = sum(item["cy"] for item in row) / len(row)
            if abs(comp["cy"] - mean_cy) <= y_tol:
                row.append(comp)
                placed = True
                break
        if not placed:
            rows.append([comp])

    text_row_labels = set()
    for row in rows:
        if len(row) < 2:
            continue
        row_x0 = min(item["x"] for item in row)
        row_x1 = max(item["x"] + item["w"] for item in row)
        row_h = max(1, max(item["h"] for item in row))
        span_w = row_x1 - row_x0
        heights = [item["h"] for item in row]
        uniform_height = max(heights) <= max(16, min(heights) * 3.2)
        avg_glyph_aspect = sum(item["w"] / max(1, item["h"]) for item in row) / len(row)
        if (len(row) >= 3 and span_w >= row_h * 2.0 and uniform_height) or (
            len(row) >= 2 and avg_glyph_aspect <= 2.4 and span_w >= row_h * 1.6 and uniform_height
        ):
            for item in row:
                text_row_labels.add(item["label"])
    return text_row_labels


def sanitize_foreground_rgba_artifacts(
    pil_rgba: Image.Image,
) -> Tuple[Image.Image, Dict[str, Any]]:
    """
    Detects and removes detached overlay words, glyph rows, corner watermarks,
    thin rule/dimension lines, and stray disconnected fragments from an RGBA
    foreground cutout while preserving the primary product body and any printed
    physical labels attached to it.
    """
    rgba = pil_rgba.convert("RGBA") if pil_rgba.mode != "RGBA" else pil_rgba.copy()
    arr = np.array(rgba, dtype=np.uint8)
    alpha = arr[:, :, 3]
    h, w = alpha.shape
    total_pixels = max(1, h * w)

    # Use alpha > 96 to prevent faint background shadows from bridging text to the object.
    binary_mask = (alpha > 96).astype(np.uint8)
    num_labels, labels, stats, centroids = cv2.connectedComponentsWithStats(binary_mask, connectivity=8)

    if num_labels <= 2:
        return rgba, {
            "status": ExternalAnnotationStatus.CLEAN.value,
            "removed_count": 0,
            "removed_fragments": 0,
            "removed_word_components": 0,
            "removed_area_ratio": 0.0,
            "flagged_for_review": False,
            "notes": "Product foreground clean.",
        }

    areas = stats[1:, cv2.CC_STAT_AREA]
    largest_rel_idx = int(np.argmax(areas))
    largest_label = 1 + largest_rel_idx
    main_area = int(stats[largest_label, cv2.CC_STAT_AREA])

    main_mask = (labels == largest_label).astype(np.uint8)
    prox_k = max(5, int(round(min(h, w) * 0.025)) | 1)
    prox_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (prox_k, prox_k))
    main_proximity_mask = cv2.dilate(main_mask, prox_kernel, iterations=1) > 0

    gray_arr = np.asarray(rgba.convert("L"), dtype=np.uint8)
    margin_x = w * 0.10
    margin_y = h * 0.10

    candidates: List[Dict[str, Any]] = []
    small_glyph_candidates: List[Dict[str, Any]] = []
    for lbl in range(1, num_labels):
        if lbl == largest_label:
            continue
        comp_area = int(stats[lbl, cv2.CC_STAT_AREA])
        comp_ratio = comp_area / float(total_pixels)
        rel_main_ratio = comp_area / float(max(1, main_area))
        bx = int(stats[lbl, cv2.CC_STAT_LEFT])
        by = int(stats[lbl, cv2.CC_STAT_TOP])
        bw = int(stats[lbl, cv2.CC_STAT_WIDTH])
        bh = int(stats[lbl, cv2.CC_STAT_HEIGHT])
        cx, cy = float(centroids[lbl][0]), float(centroids[lbl][1])
        bbox_area = max(1, bw * bh)
        solidity_proxy = comp_area / float(bbox_area)
        aspect = bw / float(max(1, bh))
        touches_proximity = bool(np.any(main_proximity_mask & (labels == lbl)))

        info = {
            "label": lbl,
            "area": comp_area,
            "area_ratio": comp_ratio,
            "rel_main_ratio": rel_main_ratio,
            "x": bx,
            "y": by,
            "w": bw,
            "h": bh,
            "cx": cx,
            "cy": cy,
            "solidity_proxy": solidity_proxy,
            "aspect": aspect,
            "touches_proximity": touches_proximity,
        }
        candidates.append(info)
        if comp_ratio < 0.015 and bh <= h * 0.14 and bw <= w * 0.45:
            small_glyph_candidates.append(info)

    text_row_labels = _cluster_horizontal_text_rows(small_glyph_candidates, h)

    remove_mask = np.zeros((h, w), dtype=bool)
    removed_fragments = 0
    removed_word_components = 0
    flagged_for_review = False

    for comp in candidates:
        lbl = comp["label"]
        comp_mask = labels == lbl
        comp_ratio = comp["area_ratio"]
        rel_main = comp["rel_main_ratio"]
        cx, cy = comp["cx"], comp["cy"]
        bx, by, bw, bh = comp["x"], comp["y"], comp["w"], comp["h"]
        aspect = comp["aspect"]
        solidity = comp["solidity_proxy"]

        is_in_margin = (cx < margin_x or cx > w - margin_x or cy < margin_y or cy > h - margin_y)
        is_tiny_speck = comp_ratio < 0.0012 or comp["area"] < 48
        is_detached_fragment = (not comp["touches_proximity"]) and (comp_ratio < 0.008 and rel_main < 0.03)
        is_text_row_glyph = lbl in text_row_labels
        is_thin_ruler_or_line = (
            (aspect >= 5.5 or aspect <= 0.18)
            and comp_ratio < 0.025
            and (not comp["touches_proximity"] or bh <= max(8, int(h * 0.025)) or bw <= max(8, int(w * 0.025)))
        )

        is_isolated_word_block = False
        if (
            not comp["touches_proximity"]
            and comp_ratio < 0.025
            and rel_main < 0.08
            and bh <= h * 0.18
        ):
            patch_gray = gray_arr[by : by + bh, bx : bx + bw]
            patch_mask = comp_mask[by : by + bh, bx : bx + bw]
            if patch_gray.size > 0 and bw >= 12 and bh >= 8:
                edges = cv2.Canny(patch_gray, 80, 180)
                edge_density = float(np.mean(edges[patch_mask] > 0)) if np.any(patch_mask) else 0.0
                if (aspect >= 2.2 and solidity < 0.72 and edge_density > 0.12) or (edge_density > 0.22 and comp_ratio < 0.012):
                    is_isolated_word_block = True

        should_remove = False
        if is_tiny_speck or is_text_row_glyph or is_thin_ruler_or_line or is_isolated_word_block or is_detached_fragment:
            should_remove = True
        elif is_in_margin and comp_ratio < 0.020 and rel_main < 0.08:
            should_remove = True

        if should_remove:
            remove_mask |= comp_mask
            if is_text_row_glyph or is_isolated_word_block or is_thin_ruler_or_line:
                removed_word_components += 1
            else:
                removed_fragments += 1
        elif comp_ratio >= 0.03:
            flagged_for_review = True

    total_removed = removed_fragments + removed_word_components
    removed_area_ratio = 0.0

    if total_removed > 0:
        keep_core = (alpha > 24) & (~remove_mask)
        dilated_rm = cv2.dilate(remove_mask.astype(np.uint8), np.ones((3, 3), np.uint8), iterations=2) > 0
        final_clear = remove_mask | (dilated_rm & (~keep_core))
        removed_area_ratio = float(np.count_nonzero(final_clear & (alpha > 24))) / float(total_pixels)
        arr[final_clear, 0] = 255
        arr[final_clear, 1] = 255
        arr[final_clear, 2] = 255
        arr[final_clear, 3] = 0

    cleaned_rgba = Image.fromarray(arr, mode="RGBA")

    if flagged_for_review and total_removed == 0:
        status = ExternalAnnotationStatus.FLAGGED_FOR_REVIEW
        notes = "Potential external annotation or secondary object detected; preserved without inpainting for human review."
    elif total_removed > 0:
        status = ExternalAnnotationStatus.MARGINAL_REMOVED
        parts = []
        if removed_word_components > 0:
            parts.append(f"{removed_word_components} detached word/line overlay(s)")
        if removed_fragments > 0:
            parts.append(f"{removed_fragments} stray disconnected fragment(s)")
        detail = " and ".join(parts)
        notes = (
            f"Detected and removed {detail} outside primary product body "
            f"(cleaned area {removed_area_ratio:.2%})."
        )
        if flagged_for_review:
            status = ExternalAnnotationStatus.FLAGGED_FOR_REVIEW
            notes += " Larger secondary object(s) retained for human review."
    else:
        status = ExternalAnnotationStatus.CLEAN
        notes = "Product foreground clean."

    return cleaned_rgba, {
        "status": status.value,
        "removed_count": total_removed,
        "removed_fragments": removed_fragments,
        "removed_word_components": removed_word_components,
        "removed_area_ratio": round(removed_area_ratio, 5),
        "flagged_for_review": flagged_for_review,
        "notes": notes,
    }


def tighten_rgba_square_frame(
    pil_rgba: Image.Image,
    target_size: Optional[int] = None,
    margin_ratio: float = 0.08,
) -> Tuple[Image.Image, List[int]]:
    """
    Re-crops an RGBA cutout tightly around surviving foreground pixels after overlay text or
    fragment stripping and centers it inside a clean square RGBA frame with proportional margin.
    """
    rgba = pil_rgba.convert("RGBA") if pil_rgba.mode != "RGBA" else pil_rgba
    size = int(target_size or max(rgba.width, rgba.height, 1))
    alpha = np.asarray(rgba, dtype=np.uint8)[:, :, 3]
    coords = np.argwhere(alpha > 24)
    if len(coords) < 16:
        coords = np.argwhere(alpha > 4)
    if len(coords) == 0:
        return rgba, [0, 0, int(rgba.width), int(rgba.height)]

    y0, x0 = coords.min(axis=0)
    y1, x1 = coords.max(axis=0)
    crop_bbox = [int(x0), int(y0), int(x1) + 1, int(y1) + 1]
    cropped = rgba.crop(tuple(crop_bbox))
    cw, ch = cropped.size

    margin = int(round(size * float(margin_ratio)))
    avail = max(16, size - 2 * margin)
    scale = min(avail / max(1, cw), avail / max(1, ch))
    new_w = max(1, int(round(cw * scale)))
    new_h = max(1, int(round(ch * scale)))
    resized = cropped.resize((new_w, new_h), Image.Resampling.LANCZOS)

    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    paste_x = (size - new_w) // 2
    paste_y = (size - new_h) // 2
    canvas.paste(resized, (paste_x, paste_y), mask=resized.getchannel(3))
    return canvas, crop_bbox


def save_cleanup_preview_pair(
    *,
    prefix: str,
    before_img: Image.Image,
    after_img: Image.Image,
    sanitization: Optional[Dict[str, Any]] = None,
    crop_bbox: Optional[List[int]] = None,
    stage: str = "Reconstruction Input Cleanup",
    segmented_by_rembg: Optional[bool] = None,
    label: Optional[str] = None,
    view_name: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Persists before/after cleanup PNGs into PREPARED_CACHE_DIR and returns canonical + web URLs
    along with crop and overlay-sanitization metadata for frontend inspection.
    """
    PREPARED_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    safe_prefix = "".join(c if c.isalnum() or c in "-_" else "_" for c in str(prefix or "cleanup"))[:80]
    before_name = f"{safe_prefix}_before.png"
    after_name = f"{safe_prefix}_after.png"
    before_img.save(PREPARED_CACHE_DIR / before_name, format="PNG")
    after_img.save(PREPARED_CACHE_DIR / after_name, format="PNG")

    try:
        from services.url_utils import build_asset_url
    except ImportError:
        try:
            from backend.services.url_utils import build_asset_url
        except ImportError:
            build_asset_url = lambda u: u  # noqa: E731

    before_canon = f"/cache/prepared/{before_name}"
    after_canon = f"/cache/prepared/{after_name}"
    payload: Dict[str, Any] = {
        "stage": stage,
        "before_canonical_url": before_canon,
        "before_url": build_asset_url(before_canon),
        "after_canonical_url": after_canon,
        "after_url": build_asset_url(after_canon),
        "original_size": [int(before_img.width), int(before_img.height)],
        "cleaned_size": [int(after_img.width), int(after_img.height)],
        "crop_bbox": crop_bbox,
        "sanitization": sanitization or {},
    }
    if segmented_by_rembg is not None:
        payload["segmented_by_rembg"] = bool(segmented_by_rembg)
    if label is not None:
        payload["label"] = label
    if view_name is not None:
        payload["view_name"] = view_name
    return payload


class ImagePreparationService:
    """
    Automated and Human-in-the-Loop reference image preparation engine.
    """
    _instance: Optional["ImagePreparationService"] = None

    def __init__(self):
        logger.info("[IMAGE PREPARATION] Initializing rembg session (CPUExecutionProvider for stability)...")
        try:
            self.session = rembg.new_session("u2net", providers=["CPUExecutionProvider"])
        except Exception as e:
            logger.warning(f"[IMAGE PREPARATION] Fallback session initialization: {e}")
            self.session = rembg.new_session("u2net")
        logger.info("[IMAGE PREPARATION] Engine initialized successfully.")

    @classmethod
    def get_instance(cls) -> "ImagePreparationService":
        if cls._instance is None:
            cls._instance = ImagePreparationService()
        return cls._instance

    def prepare_reference(
        self,
        image_input: Union[str, Path, Image.Image],
        view: str = "UNKNOWN",
        view_confidence: float = 0.0,
        candidate_id: Optional[str] = None
    ) -> PreparationResult:
        """
        Executes automated image preparation for a selected reference view:
        - Segments foreground product
        - Isolates background
        - Flags/handles external annotations
        - Applies Mask-Quality Gate
        - Generates derived output assets preserving original immutability
        """
        # 1. Load original image without modifying the source (CR2-028: preserve pre-existing alpha masks)
        orig_path = ""
        if isinstance(image_input, (str, Path)):
            orig_path = str(image_input)
            raw_pil = Image.open(orig_path)
        elif isinstance(image_input, Image.Image):
            raw_pil = image_input
        else:
            raise ValueError(f"Unsupported image input type: {type(image_input)}")

        has_transparency = raw_pil.mode in ("RGBA", "LA") or (
            raw_pil.mode == "P" and "transparency" in getattr(raw_pil, "info", {})
        )
        rgba_src = raw_pil.convert("RGBA") if has_transparency else None
        pil_orig = raw_pil.convert("RGB")
        w, h = pil_orig.size
        file_hash = hashlib.md5(pil_orig.tobytes()).hexdigest()[:12]
        cid = candidate_id or f"cand_{file_hash}"

        if not orig_path:
            orig_path = str(PREPARED_CACHE_DIR / f"orig_source_{file_hash}.jpg")
            if not os.path.exists(orig_path):
                pil_orig.save(orig_path, format="JPEG", quality=95)

        # 2. Foreground segmentation: preserve valid existing alpha mask or run rembg
        existing_mask_used = False
        if rgba_src is not None:
            src_alpha = np.asarray(rgba_src, dtype=np.uint8)[:, :, 3]
            if np.all(src_alpha >= 254):
                rgba_src = None
            elif float(np.mean(src_alpha > 24)) < 0.005:
                return self._build_failed_result(
                    orig_path=orig_path,
                    view=view,
                    view_confidence=view_confidence,
                    width=w,
                    height=h,
                    reason="Pre-segmented RGBA input has an empty or near-empty alpha mask.",
                )
            else:
                alpha_arr = src_alpha
                existing_mask_used = True

        if not existing_mask_used:
            try:
                rgba_out = rembg.remove(pil_orig, session=self.session)
            except Exception as e:
                logger.error(f"[IMAGE PREPARATION] Segmentation failed for {orig_path}: {e}")
                return self._build_failed_result(
                    orig_path=orig_path,
                    view=view,
                    view_confidence=view_confidence,
                    width=w,
                    height=h,
                    reason=f"Segmentation inference error: {str(e)}"
                )
            alpha_arr = np.array(rgba_out)[:, :, 3]

        # 3. Analyze Mask Quality & Geometry
        metrics = self._compute_mask_metrics(alpha_arr, w, h)
        metrics["precomputed_alpha_preserved"] = existing_mask_used

        # 4. Handle External Annotations (Watermarks / Border Lines)
        # Note: Strictly distinguishing external margin annotations from physical product details
        cleaned_alpha, annot_status, annot_notes = self._sanitize_external_annotations(
            pil_orig, alpha_arr, metrics
        )

        # Re-evaluate metrics on cleaned alpha
        if annot_status != ExternalAnnotationStatus.CLEAN and metrics.get("sanitization", {}).get("removed_count", 0) > 0:
            prev_san = metrics.get("sanitization")
            prev_precomp = metrics.get("precomputed_alpha_preserved", existing_mask_used)
            metrics = self._compute_mask_metrics(cleaned_alpha, w, h)
            metrics["sanitization"] = prev_san
            metrics["precomputed_alpha_preserved"] = prev_precomp

        # 5. Mask-Quality Gate Evaluation
        gate_status, gate_reason = self._evaluate_quality_gate(metrics)

        # 6. Synthesize Clean White-Background Image for 3D Reconstruction
        # Downstream Pixal3D neural networks expect a solid white (or black) background without alpha artifacts
        rgb_arr = np.array(pil_orig)
        mask_norm = (cleaned_alpha.astype(np.float32) / 255.0)[:, :, np.newaxis]
        white_bg = np.ones_like(rgb_arr, dtype=np.float32) * 255.0
        composited_arr = (rgb_arr * mask_norm + white_bg * (1.0 - mask_norm)).astype(np.uint8)
        prepared_rgb = Image.fromarray(composited_arr)

        # Reconstruct updated clean RGBA
        cleaned_rgba_arr = np.dstack((rgb_arr, cleaned_alpha))
        prepared_rgba = Image.fromarray(cleaned_rgba_arr)

        # 7. Persist Derived Assets (Ensuring Original is Unmodified)
        prepared_rgb_path = PREPARED_CACHE_DIR / f"prepared_{file_hash}_{cid}.png"
        prepared_rgba_path = PREPARED_CACHE_DIR / f"prepared_{file_hash}_{cid}_rgba.png"
        mask_path = PREPARED_CACHE_DIR / f"mask_{file_hash}_{cid}.png"

        prepared_rgb.save(str(prepared_rgb_path), format="PNG")
        prepared_rgba.save(str(prepared_rgba_path), format="PNG")
        Image.fromarray(cleaned_alpha).save(str(mask_path), format="PNG")

        explanation_parts = [
            f"Segmentation {gate_status.value} (Coverage: {metrics['area_ratio']:.1%}, Quality: {metrics['mask_quality']:.2f}).",
            annot_notes
        ]
        if gate_reason:
            explanation_parts.append(f"Gate Flag: {gate_reason}")

        return PreparationResult(
            original_path=orig_path,
            prepared_path=str(prepared_rgb_path),
            prepared_rgba_path=str(prepared_rgba_path),
            mask_path=str(mask_path),
            view=view,
            view_confidence=view_confidence,
            segmentation_status=gate_status,
            mask_quality=round(metrics["mask_quality"], 3),
            background_removed=True,
            external_annotation_status=annot_status,
            manual_adjustment=False,
            manual_adjustment_type=None,
            width=w,
            height=h,
            explanation=" ".join(p for p in explanation_parts if p),
            metrics=metrics
        )

    def apply_manual_crop(
        self,
        image_input: Union[str, Path, Image.Image],
        crop_box: Dict[str, Union[int, float]],
        view: str = "UNKNOWN",
        view_confidence: float = 0.0,
        candidate_id: Optional[str] = None
    ) -> PreparationResult:
        """
        HUMAN-IN-THE-LOOP INTERVENTION:
        Applies a user-specified crop box to derive a new active reference image.
        Original reference remains strictly immutable and recoverable.
        Does NOT distort product aspect ratio.
        """
        orig_path = ""
        if isinstance(image_input, (str, Path)):
            orig_path = str(image_input)
            pil_orig = Image.open(orig_path).convert("RGB")
        elif isinstance(image_input, Image.Image):
            pil_orig = image_input.convert("RGB")
            h = hashlib.md5(pil_orig.tobytes()).hexdigest()[:12]
            orig_path = str(PREPARED_CACHE_DIR / f"orig_source_{h}.jpg")
            if not os.path.exists(orig_path):
                pil_orig.save(orig_path, format="JPEG", quality=95)
        else:
            raise ValueError(f"Unsupported image input type: {type(image_input)}")

        orig_w, orig_h = pil_orig.size

        # Parse crop coordinates (supports {x, y, width, height} or {left, top, right, bottom})
        if "width" in crop_box and "x" in crop_box:
            left = int(crop_box["x"])
            top = int(crop_box["y"])
            right = int(crop_box["x"] + crop_box["width"])
            bottom = int(crop_box["y"] + crop_box["height"])
        elif "left" in crop_box:
            left = int(crop_box["left"])
            top = int(crop_box["top"])
            right = int(crop_box["right"])
            bottom = int(crop_box["bottom"])
        else:
            raise ValueError(f"Invalid crop_box specification: {crop_box}")

        # Clamp boundaries safely within image frame
        left = max(0, min(left, orig_w - 1))
        top = max(0, min(top, orig_h - 1))
        right = max(left + 1, min(right, orig_w))
        bottom = max(top + 1, min(bottom, orig_h))

        # Crop image without stretching/distortion
        cropped_pil = pil_orig.crop((left, top, right, bottom))
        crop_w, crop_h = cropped_pil.size

        crop_id = uuid.uuid4().hex[:8]
        cid = candidate_id or f"cand_{crop_id}"
        derived_crop_path = PREPARED_CACHE_DIR / f"manual_crop_{crop_id}_{cid}.png"
        cropped_pil.save(str(derived_crop_path), format="PNG")

        logger.info(
            f"[IMAGE PREPARATION] Manual crop applied: ({left},{top}) to ({right},{bottom}). "
            f"Derived: {derived_crop_path} (Original preserved at {orig_path})"
        )

        return PreparationResult(
            original_path=orig_path,
            prepared_path=str(derived_crop_path),
            prepared_rgba_path=None,
            mask_path=None,
            view=view,
            view_confidence=view_confidence,
            segmentation_status=PreparationStatus.PASSED,
            mask_quality=1.0,
            background_removed=False,
            external_annotation_status=ExternalAnnotationStatus.CLEAN,
            manual_adjustment=True,
            manual_adjustment_type="CROP",
            width=crop_w,
            height=crop_h,
            explanation=f"Manual user-guided crop applied: [{left}, {top}, {right}, {bottom}]. Original preserved.",
            metrics={
                "crop_box": {"left": left, "top": top, "right": right, "bottom": bottom},
                "original_dimensions": [orig_w, orig_h],
                "cropped_dimensions": [crop_w, crop_h]
            }
        )

    def _compute_mask_metrics(self, alpha_arr: np.ndarray, width: int, height: int) -> Dict[str, Any]:
        """
        Calculates objective geometric and contour metrics on the alpha channel.
        """
        total_pixels = width * height
        binary_mask = (alpha_arr > 128).astype(np.uint8)
        fg_pixels = int(np.sum(binary_mask))
        area_ratio = float(fg_pixels / max(total_pixels, 1))

        # Connected component analysis
        num_labels, labels, stats, centroids = cv2.connectedComponentsWithStats(binary_mask, connectivity=8)
        
        # Exclude background label 0
        if num_labels > 1:
            component_areas = stats[1:, cv2.CC_STAT_AREA]
            largest_comp_area = int(np.max(component_areas))
            largest_comp_ratio = float(largest_comp_area / max(fg_pixels, 1))
            num_components = num_labels - 1
        else:
            largest_comp_area = 0
            largest_comp_ratio = 0.0
            num_components = 0

        # Boundary clipping check: measure pixels touching outer 1px perimeter
        top_touch = int(np.sum(binary_mask[0, :]))
        bottom_touch = int(np.sum(binary_mask[height - 1, :]))
        left_touch = int(np.sum(binary_mask[:, 0]))
        right_touch = int(np.sum(binary_mask[:, width - 1]))
        total_border_touch = top_touch + bottom_touch + left_touch + right_touch
        perimeter_length = 2 * (width + height)
        border_clip_ratio = float(total_border_touch / perimeter_length)

        # Composite mask quality score (0.0 to 1.0)
        # Optimal area coverage: 15% to 85%
        if 0.15 <= area_ratio <= 0.85:
            coverage_score = 1.0
        elif area_ratio < 0.15:
            coverage_score = max(0.0, area_ratio / 0.15)
        else:
            coverage_score = max(0.0, (1.0 - area_ratio) / 0.15)

        cohesion_score = largest_comp_ratio  # 1.0 if single contiguous body
        clipping_penalty = min(1.0, border_clip_ratio * 3.0)
        fragmentation_penalty = min(0.5, (num_components - 1) * 0.02) if num_components > 1 else 0.0

        mask_quality = max(0.0, min(1.0, (coverage_score * 0.4 + cohesion_score * 0.6) - (clipping_penalty * 0.2 + fragmentation_penalty)))

        return {
            "area_ratio": area_ratio,
            "fg_pixels": fg_pixels,
            "total_pixels": total_pixels,
            "num_components": num_components,
            "largest_comp_area": largest_comp_area,
            "largest_comp_ratio": largest_comp_ratio,
            "border_clip_ratio": border_clip_ratio,
            "mask_quality": mask_quality
        }

    def _sanitize_external_annotations(
        self,
        pil_orig: Image.Image,
        alpha_arr: np.ndarray,
        metrics: Dict[str, Any]
    ) -> Tuple[np.ndarray, ExternalAnnotationStatus, str]:
        """
        Distinguishes external non-product visual contamination (detached words, glyph bands,
        watermarks, site logos, CAD dimension lines, stray fragments) from genuine physical
        product markings (logos printed on the main contiguous product body).
        """
        rgb_arr = np.array(pil_orig.convert("RGB"), dtype=np.uint8)
        rgba_in = Image.fromarray(np.dstack((rgb_arr, alpha_arr)), mode="RGBA")
        cleaned_rgba, sanitize_stats = sanitize_foreground_rgba_artifacts(rgba_in)
        cleaned_alpha = np.asarray(cleaned_rgba, dtype=np.uint8)[:, :, 3]
        metrics["sanitization"] = sanitize_stats
        return (
            cleaned_alpha,
            ExternalAnnotationStatus(sanitize_stats["status"]),
            sanitize_stats["notes"],
        )

    def _evaluate_quality_gate(self, metrics: Dict[str, Any]) -> Tuple[PreparationStatus, str]:
        """
        Mask-Quality Gate:
        Rejects or flags preparations where segmentation failed, product is severely clipped,
        or mask is heavily fragmented.
        """
        area_ratio = metrics["area_ratio"]
        clip_ratio = metrics["border_clip_ratio"]
        num_comp = metrics["num_components"]
        cohesion = metrics["largest_comp_ratio"]
        quality = metrics["mask_quality"]

        # Failure Condition 1: Substantially lost product (< 2.5% image area)
        if area_ratio < 0.025:
            return PreparationStatus.FAILED, f"Product mask area too small ({area_ratio:.1%}). Product lost in segmentation."

        # Failure Condition 2: Background removal failure (> 98% coverage remains)
        if area_ratio > 0.98:
            return PreparationStatus.FAILED, f"Background removal failed ({area_ratio:.1%} coverage). Unsegmented backdrop."

        # Failure Condition 3: Severe fragmentation (> 40 components and primary body < 60% of mask)
        if num_comp > 40 and cohesion < 0.60:
            return PreparationStatus.FAILED, f"Severe segmentation fragmentation ({num_comp} disconnected components)."

        # Warning Condition 1: Severe border clipping (> 30% border perimeter touches mask)
        if clip_ratio > 0.30:
            return PreparationStatus.WARNING, f"Product geometry significantly truncated at image borders ({clip_ratio:.1%})."

        # Warning Condition 2: Moderate fragmentation or borderline quality
        if quality < 0.60:
            return PreparationStatus.WARNING, f"Suboptimal mask quality ({quality:.2f})."

        return PreparationStatus.PASSED, ""

    def _build_failed_result(
        self,
        orig_path: str,
        view: str,
        view_confidence: float,
        width: int,
        height: int,
        reason: str
    ) -> PreparationResult:
        return PreparationResult(
            original_path=orig_path,
            prepared_path=orig_path,
            prepared_rgba_path=None,
            mask_path=None,
            view=view,
            view_confidence=view_confidence,
            segmentation_status=PreparationStatus.FAILED,
            mask_quality=0.0,
            background_removed=False,
            external_annotation_status=ExternalAnnotationStatus.CLEAN,
            manual_adjustment=False,
            manual_adjustment_type=None,
            width=width,
            height=height,
            explanation=f"Mask-Quality Gate REJECTED: {reason}",
            metrics={"failure_reason": reason}
        )
