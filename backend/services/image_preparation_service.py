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
from typing import Dict, Any, Optional, Tuple, Union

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
        if annot_status == ExternalAnnotationStatus.MARGINAL_REMOVED:
            metrics = self._compute_mask_metrics(cleaned_alpha, w, h)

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
        Distinguishes external non-product visual contamination (watermarks, site logos, CAD dimension lines)
        from genuine physical product markings (logos printed on product, serial labels).
        
        Zero generative inpainting:
        - If a tiny detached island exists strictly in outer margin corners, it is masked out.
        - If text/line contamination intersects physical product geometry, it is FLAGGED FOR REVIEW.
        """
        h, w = alpha_arr.shape
        binary_mask = (alpha_arr > 128).astype(np.uint8)
        num_labels, labels, stats, centroids = cv2.connectedComponentsWithStats(binary_mask, connectivity=8)

        if num_labels <= 2:
            # Single component or empty -> Clean
            return alpha_arr, ExternalAnnotationStatus.CLEAN, "Product foreground clean."

        cleaned_alpha = alpha_arr.copy()
        marginal_removed_count = 0
        flagged_for_review = False
        largest_idx = 1 + np.argmax(stats[1:, cv2.CC_STAT_AREA])

        margin_x = int(w * 0.08)
        margin_y = int(h * 0.08)

        for i in range(1, num_labels):
            if i == largest_idx:
                continue

            comp_area = stats[i, cv2.CC_STAT_AREA]
            cx, cy = centroids[i]

            # Check if this component is a detached corner/margin island (e.g. watermark, site watermark, external text)
            is_in_margin = (cx < margin_x or cx > w - margin_x or cy < margin_y or cy > h - margin_y)
            is_small = comp_area < (w * h * 0.015)  # Less than 1.5% of image

            if is_in_margin and is_small:
                # Safely prune detached external margin annotation
                cleaned_alpha[labels == i] = 0
                marginal_removed_count += 1
            elif comp_area > (w * h * 0.03):
                # Substantial secondary object or attached annotation
                flagged_for_review = True

        if flagged_for_review:
            return (
                cleaned_alpha,
                ExternalAnnotationStatus.FLAGGED_FOR_REVIEW,
                "Potential external annotation or secondary object detected; preserved without inpainting for human review."
            )
        elif marginal_removed_count > 0:
            return (
                cleaned_alpha,
                ExternalAnnotationStatus.MARGINAL_REMOVED,
                f"Isolated and removed {marginal_removed_count} detached margin watermark/annotation artifacts."
            )

        return cleaned_alpha, ExternalAnnotationStatus.CLEAN, "Product foreground clean."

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
