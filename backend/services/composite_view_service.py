"""
Yatzar Composite Multi-View Detection & Splitting Service.

Detects, validates, and splits retrieved candidates that contain multiple
product views/depictions in a single source image (e.g. side-by-side or stacked views).

Core Architecture & Safety Principles:
1. Distinguishes ONE IMAGE = ONE PRODUCT VIEW from ONE IMAGE = MULTIPLE PRODUCT VIEWS.
2. Distinguishes a single product with multiple disconnected components (e.g. chair legs, attached cable)
   from multiple separate depictions/instances of the product.
3. Splits confirmed composites into individual derived candidates stored in backend/cache/candidates/split/.
4. Preserves source image immutability (cryptographic hash verified before and after).
5. Does NOT copy parent viewpoint: each derived candidate is independently classified by VLM.
6. HARD SAFETY BOUNDARY: A confirmed composite image (is_composite=True) MUST NEVER be sent
   directly to 3D reconstruction without being split or manually cropped.
7. Ambiguous composites are safely routed to the existing MANUAL • OPTIONAL crop workflow.
"""

import os
import re
import json
import uuid
import base64
import hashlib
import logging
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple, Union, Callable

import numpy as np
from PIL import Image

try:
    from services.url_utils import build_asset_url
except ImportError:
    from backend.services.url_utils import build_asset_url
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

SPLIT_CACHE_DIR = Path(__file__).resolve().parent.parent / "cache" / "candidates" / "split"
SPLIT_CACHE_DIR.mkdir(parents=True, exist_ok=True)


class CompositeRegion(BaseModel):
    """
    Bounding box for a detected single-view region within a composite image.
    Coordinates are normalized floats between 0.0 and 1.0.
    """
    x: float = Field(..., description="Normalized left coordinate (0.0 to 1.0)")
    y: float = Field(..., description="Normalized top coordinate (0.0 to 1.0)")
    width: float = Field(..., description="Normalized width (0.0 to 1.0)")
    height: float = Field(..., description="Normalized height (0.0 to 1.0)")
    view_hint: Optional[str] = Field(None, description="Optional viewpoint hint detected by VLM")
    confidence: float = Field(1.0, description="Region confidence score")


class CompositeDetectionResult(BaseModel):
    """
    Normalized result of composite detection.
    """
    is_composite: bool = Field(False, description="True if image contains multiple product views/depictions")
    num_views: int = Field(1, description="Number of distinct product views detected")
    regions: List[CompositeRegion] = Field(default_factory=list, description="Validated bounding box regions")
    confidence: float = Field(0.0, ge=0.0, le=1.0, description="Detection confidence score")
    is_ambiguous: bool = Field(False, description="True if layout is ambiguous or views cannot be cleanly separated")
    explanation: str = Field("", description="Diagnostic explanation of detection rationale")
    source: str = Field("heuristic", description="Detection engine (vlm_gemini, vlm_openai, geometric_contour, heuristic, mock)")


COMPOSITE_PROMPT_TEMPLATE = """You are an expert 3D computer vision and product layout analyst.
Analyze the provided product image and determine whether it depicts a SINGLE product view or MULTIPLE product views/depictions in a single image (e.g. side-by-side front + side view, multi-angle catalog collage, stacked views).

Target Product Context:
- Brand: {brand}
- Product: {product_name}
- Model: {model_number}

CRITICAL RULES:
1. DISTINGUISH A SINGLE PHYSICAL PRODUCT WITH MULTIPLE COMPONENTS from MULTIPLE SEPARATE DEPICTIONS of the product.
   - For example: A chair with 4 legs and armrests is ONE physical product (is_composite: false).
   - A product with an attached cable, hose, or sensor probe is ONE physical product (is_composite: false).
   - An exploded technical diagram or assembly is a schematic (is_composite: false).
   - BUT: An image showing two or more distinct angles/views of the same product side-by-side or stacked in one catalog frame IS a composite (is_composite: true).
2. If is_composite is true, identify the bounding boxes for each separate product depiction/view.
   Coordinates must be normalized floats between 0.0 and 1.0:
   - x: left edge (0.0 to 1.0)
   - y: top edge (0.0 to 1.0)
   - width: width (0.0 to 1.0)
   - height: height (0.0 to 1.0)
3. If the image is ambiguous or you cannot confidently separate the views, set ambiguous: true and confidence < 0.6.
4. Respond ONLY with valid JSON matching this exact structure:
{{
  "is_composite": true,
  "num_views": 2,
  "regions": [
    {{"x": 0.05, "y": 0.10, "width": 0.42, "height": 0.80, "view_hint": "FRONT"}},
    {{"x": 0.53, "y": 0.10, "width": 0.42, "height": 0.80, "view_hint": "RIGHT"}}
  ],
  "confidence": 0.92,
  "ambiguous": false,
  "explanation": "Image contains two distinct views of the device side-by-side."
}}
"""


class CompositeViewService:
    """
    Service responsible for detecting multi-view composite images,
    validating proposed crop regions, and safely splitting them into derived candidates.
    """

    _mock_detector: Optional[Callable[..., CompositeDetectionResult]] = None

    @classmethod
    def set_mock_detector(cls, mock_fn: Optional[Callable[..., CompositeDetectionResult]]):
        """Allows injecting a mock detector for deterministic unit testing."""
        cls._mock_detector = mock_fn

    @classmethod
    def reset_mock_detector(cls):
        cls._mock_detector = None

    @classmethod
    def detect_composite(
        cls,
        image: Union[str, Path, Image.Image, bytes],
        candidate_metadata: Optional[Dict[str, Any]] = None,
        product_context: Optional[Dict[str, Any]] = None
    ) -> CompositeDetectionResult:
        """
        Detects whether an image contains multiple product views/depictions.
        Uses injected mock if set, then VLM vision API, then deterministic geometric & metadata fallback.
        """
        if cls._mock_detector is not None:
            return cls._mock_detector(image, candidate_metadata, product_context)

        candidate_metadata = candidate_metadata or {}
        product_context = product_context or {}

        # 1. Attempt VLM detection if API keys are configured
        vlm_res = cls._call_vlm_composite_api(image, candidate_metadata, product_context)
        if vlm_res is not None:
            # Validate proposed regions from VLM before returning
            validated_regions = cls.validate_regions(vlm_res.regions, cls._get_image_size(image))
            if vlm_res.is_composite and len(validated_regions) >= 2:
                vlm_res.regions = validated_regions
                vlm_res.num_views = len(validated_regions)
                return vlm_res
            elif vlm_res.is_composite and len(validated_regions) < 2:
                # VLM claimed composite but regions were invalid/degenerate -> treat as ambiguous
                return CompositeDetectionResult(
                    is_composite=True,
                    num_views=1,
                    regions=[],
                    confidence=0.50,
                    is_ambiguous=True,
                    explanation="VLM detected composite but proposed regions failed geometric validation",
                    source=f"{vlm_res.source}_fallback_ambiguous"
                )
            else:
                return vlm_res

        # 2. Deterministic Geometric & Metadata Heuristic Fallback
        return cls._detect_geometric_heuristic(image, candidate_metadata, product_context)

    @classmethod
    def validate_regions(
        cls,
        regions: List[CompositeRegion],
        image_size: Tuple[int, int]
    ) -> List[CompositeRegion]:
        """
        Validates proposed crop regions against strict safety rules:
        - Coordinates within [0.0, 1.0] image bounds
        - Non-zero area and sensible dimensions (min 12% width/height, min 60px)
        - Non-degenerate aspect ratio (0.15 <= aspect <= 6.5)
        - Area within reasonable limits (3% <= area <= 95% of image)
        - No pathological overlap (IoU between any pair < 0.35)
        - Discards any invalid/malformed/heavily truncated proposed crop
        """
        w_px, h_px = image_size
        valid: List[CompositeRegion] = []

        for r in regions:
            if isinstance(r, dict):
                r = CompositeRegion(**r)
            # 1. Bounds check
            if r.x < 0.0 or r.y < 0.0 or r.width <= 0.0 or r.height <= 0.0:
                logger.debug(f"[COMPOSITE VALIDATION] Discarded out-of-bounds region: {r}")
                continue

            # Clamp normalized coordinates safely with small float tolerance
            x = max(0.0, min(r.x, 0.99))
            y = max(0.0, min(r.y, 0.99))
            width = min(r.width, 1.0 - x)
            height = min(r.height, 1.0 - y)

            # 2. Minimum dimension & pixel checks
            if width < 0.12 or height < 0.12:
                logger.debug(f"[COMPOSITE VALIDATION] Discarded undersized region (normalized < 0.12): w={width}, h={height}")
                continue

            pixel_w = width * w_px
            pixel_h = height * h_px
            if pixel_w < 50 or pixel_h < 50:
                logger.debug(f"[COMPOSITE VALIDATION] Discarded tiny pixel region: {pixel_w}x{pixel_h}px")
                continue

            # 3. Aspect ratio check
            aspect = pixel_w / max(1.0, pixel_h)
            if aspect < 0.15 or aspect > 6.5:
                logger.debug(f"[COMPOSITE VALIDATION] Discarded extreme aspect ratio region: aspect={aspect:.2f}")
                continue

            # 4. Area check
            area_norm = width * height
            if area_norm < 0.03 or area_norm > 0.95:
                logger.debug(f"[COMPOSITE VALIDATION] Discarded invalid area ratio: area={area_norm:.3f}")
                continue

            # 5. Overlap check with already accepted regions
            overlap = False
            for accepted in valid:
                iou = cls._compute_iou(
                    (x, y, width, height),
                    (accepted.x, accepted.y, accepted.width, accepted.height)
                )
                if iou > 0.35:
                    logger.debug(f"[COMPOSITE VALIDATION] Discarded overlapping region (IoU={iou:.2f})")
                    overlap = True
                    break

            if not overlap:
                valid.append(CompositeRegion(
                    x=round(x, 4),
                    y=round(y, 4),
                    width=round(width, 4),
                    height=round(height, 4),
                    view_hint=r.view_hint,
                    confidence=r.confidence
                ))

        return valid

    @classmethod
    def split_composite_image(
        cls,
        image_input: Union[str, Path, Image.Image, bytes],
        regions: List[CompositeRegion],
        candidate: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """
        Splits a confirmed composite image into derived candidate dictionaries.
        - Preserves source image immutability (original is never modified).
        - Saves derived crops into backend/cache/candidates/split/.
        - Attaches complete provenance metadata to each derived candidate.
        """
        pil_img, orig_path, orig_sha256 = cls._load_pil_with_hash(image_input)
        w_px, h_px = pil_img.size
        cand_id = str(candidate.get("id") or candidate.get("candidate_id") or uuid.uuid4().hex[:8])
        file_hash = orig_sha256[:12]

        derived_candidates: List[Dict[str, Any]] = []

        for i, reg in enumerate(regions):
            # Compute pixel bounding box with small 2% padding
            pixel_x = int(round(reg.x * w_px))
            pixel_y = int(round(reg.y * h_px))
            pixel_w = int(round(reg.width * w_px))
            pixel_h = int(round(reg.height * h_px))

            pad_x = int(pixel_w * 0.02)
            pad_y = int(pixel_h * 0.02)

            left = max(0, pixel_x - pad_x)
            top = max(0, pixel_y - pad_y)
            right = min(w_px, pixel_x + pixel_w + pad_x)
            bottom = min(h_px, pixel_y + pixel_h + pad_y)

            crop_w = right - left
            crop_h = bottom - top

            if crop_w <= 0 or crop_h <= 0:
                continue

            # Non-destructive crop
            cropped_pil = pil_img.crop((left, top, right, bottom))

            # Save derived asset to split cache
            split_filename = f"split_{file_hash}_view_{i}_{cand_id}.jpg"
            split_path = SPLIT_CACHE_DIR / split_filename
            cropped_pil.save(str(split_path), format="JPEG", quality=95)

            # Read raw bytes for embedding extraction
            with open(split_path, "rb") as f:
                crop_bytes = f.read()

            derived_id = f"{cand_id}_split_{i}"
            view_hint = reg.view_hint or "UNKNOWN"

            derived_cand: Dict[str, Any] = {
                "id": derived_id,
                "parent_id": cand_id,
                "parent_candidate_id": cand_id,
                "local_path": str(split_path),
                "path": str(split_path),
                "url": build_asset_url(f"/cache/candidates/split/{split_filename}"),
                "canonical_url": f"/cache/candidates/split/{split_filename}",
                "source_url": candidate.get("source_url") or candidate.get("url"),
                "source_page_url": candidate.get("source_page_url") or "",
                "source_domain": candidate.get("source_domain") or "",
                "title": f"{candidate.get('title', 'Product')} (View {i+1})",
                "alt": f"{candidate.get('alt', '')} (View {i+1})",
                "snippet": candidate.get("snippet", ""),
                "query": candidate.get("query", ""),
                "retrieval_query": candidate.get("retrieval_query", candidate.get("query", "")),
                "source": candidate.get("source") or candidate.get("source_tier", "Composite Split View"),
                "source_tier": candidate.get("source_tier", "Verified Source"),
                "source_type": candidate.get("source_type", "IMAGE_SEARCH"),
                "source_engine": candidate.get("source_engine", "web"),
                "thumbnail_url": candidate.get("thumbnail_url", ""),
                "branch_angle": candidate.get("branch_angle", "Isometric Angle"),
                "rank": candidate.get("rank", 1),
                "query_family": candidate.get("query_family", "EXACT_PRODUCT"),
                "original_query": candidate.get("original_query", candidate.get("query", "")),
                "retry_query": candidate.get("retry_query"),
                "is_unquoted_retry": candidate.get("is_unquoted_retry", False),
                "raw_bytes": crop_bytes,
                "pil_image": cropped_pil,
                "cls_vector": candidate.get("cls_vector"),
                "image_dimensions": (crop_w, crop_h),
                "width": crop_w,
                "height": crop_h,
                "score": candidate.get("score", 0.85),
                "priority": candidate.get("priority", 0.85),
                "target_evidence": candidate.get("target_evidence", "EXACT_MATCH"),
                # Provenance & Metadata
                "derived_from_composite": True,
                "composite_parent_id": cand_id,
                "split_index": i,
                "crop_box": {"x": left, "y": top, "width": crop_w, "height": crop_h},
                "split_region": {
                    "x": reg.x,
                    "y": reg.y,
                    "width": reg.width,
                    "height": reg.height
                },
                "split_confidence": reg.confidence,
                "creation_method": "automated_composite_split",
                "is_composite": False,  # The derived crop represents a single view
                "original_source_path": orig_path,
                "original_source_hash": orig_sha256,
                "view_hint": view_hint
            }
            derived_candidates.append(derived_cand)

        # Verify original source immutability
        if orig_path and os.path.exists(orig_path):
            with open(orig_path, "rb") as f:
                after_hash = hashlib.sha256(f.read()).hexdigest()
            assert orig_sha256 == after_hash, f"Immutability violation! Original file changed: {orig_path}"

        logger.info(
            f"[COMPOSITE SPLIT] Successfully split parent {cand_id} into {len(derived_candidates)} derived views. "
            f"Original preserved at {orig_path or 'in-memory'} (hash: {orig_sha256[:12]})"
        )
        return derived_candidates

    @classmethod
    def process_candidate_composites(
        cls,
        candidates: List[Dict[str, Any]],
        identity: Optional[Any] = None,
        dinov2_engine: Optional[Any] = None
    ) -> List[Dict[str, Any]]:
        """
        Processes a list of raw candidates:
        - Inspects each candidate for multi-view composite layout.
        - Single-view images pass through untouched.
        - Confirmed composites are split into derived individual candidates.
        - Parent composites are marked is_composite=True and flagged to ensure they NEVER reach Pixal3D.
        - Derived candidates are injected into the list for independent viewpoint classification and DINO deduplication.
        """
        output_candidates: List[Dict[str, Any]] = []

        prod_ctx = {}
        if identity:
            raw_id = getattr(identity, "raw_identity", identity)
            prod_ctx = {
                "brand": getattr(raw_id, "brand", "") or "",
                "product_name": getattr(raw_id, "product_name", "") or getattr(raw_id, "name", "") or "",
                "model_number": getattr(raw_id, "model_number", "") or getattr(raw_id, "sku", "") or ""
            }

        for cand in candidates:
            # Skip if already a derived crop
            if cand.get("derived_from_composite"):
                output_candidates.append(cand)
                continue

            img_input = cand.get("local_path") or cand.get("raw_bytes") or cand.get("pil_image") or cand.get("url")
            if not img_input:
                output_candidates.append(cand)
                continue

            detection = cls.detect_composite(
                image=img_input,
                candidate_metadata=cand,
                product_context=prod_ctx
            )

            if detection.is_composite and not detection.is_ambiguous and len(detection.regions) >= 2:
                # Confidently detected composite -> Execute non-destructive automated splitting
                derived_views = cls.split_composite_image(img_input, detection.regions, cand)

                # Extract DINO embeddings for derived crops if engine available
                if dinov2_engine is not None and derived_views:
                    for d in derived_views:
                        try:
                            d["cls_vector"] = dinov2_engine.extract_cls_token(d["pil_image"])
                        except Exception as e:
                            logger.debug(f"[COMPOSITE] DINO extraction failed for derived crop: {e}")

                # Mark parent candidate: HARD SAFETY BOUNDARY
                cand_copy = dict(cand)
                cand_copy["is_composite"] = True
                cand_copy["composite_split"] = True
                cand_copy["reconstruction_evidence"] = False
                cand_copy["rejection_reason"] = "COMPOSITE_SPLIT_INTO_DERIVED_VIEWS"
                cand_copy["explanation"] = f"Composite image containing {len(derived_views)} views successfully split into individual candidates."
                cand_copy["derived_view_ids"] = [d["id"] for d in derived_views]

                # Do NOT append parent composite as eligible reference; append derived crops
                output_candidates.extend(derived_views)

            elif detection.is_composite and detection.is_ambiguous:
                # Ambiguous composite: preserve candidate for MANUAL • OPTIONAL crop
                # HARD SAFETY BOUNDARY: Must NOT be automatically sent to reconstruction
                cand_copy = dict(cand)
                cand_copy["is_composite"] = True
                cand_copy["is_ambiguous_composite"] = True
                cand_copy["reconstruction_evidence"] = False
                cand_copy["rejection_reason"] = "AMBIGUOUS_COMPOSITE_REQUIRES_MANUAL_CROP"
                cand_copy["explanation"] = "Ambiguous composite image layout detected. Automated split not confident; manual crop required."
                output_candidates.append(cand_copy)

            else:
                # Single view image: existing behavior unchanged
                cand["is_composite"] = False
                output_candidates.append(cand)

        return output_candidates

    # =========================================================================
    # INTERNAL IMPLEMENTATION: VLM & GEOMETRIC DETECTORS
    # =========================================================================

    @classmethod
    def _call_vlm_composite_api(
        cls,
        image: Union[str, Path, Image.Image, bytes],
        candidate_metadata: Dict[str, Any],
        product_context: Dict[str, Any]
    ) -> Optional[CompositeDetectionResult]:
        """Calls Gemini or OpenAI Vision API for structured composite detection."""
        gemini_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        openai_key = os.getenv("OPENAI_API_KEY")
        if not (gemini_key or openai_key):
            return None

        b64_img = cls._to_base64_jpeg(image)
        if not b64_img:
            return None

        prompt = COMPOSITE_PROMPT_TEMPLATE.format(
            brand=product_context.get("brand") or "",
            product_name=product_context.get("product_name") or product_context.get("name") or "",
            model_number=product_context.get("model_number") or ""
        )

        # 1. Try Gemini
        if gemini_key:
            try:
                import requests
                url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-1.5-flash:generateContent?key={gemini_key}"
                payload = {
                    "contents": [{
                        "parts": [
                            {"text": prompt},
                            {"inline_data": {"mime_type": "image/jpeg", "data": b64_img}}
                        ]
                    }],
                    "generationConfig": {"response_mime_type": "application/json", "temperature": 0.1}
                }
                resp = requests.post(url, json=payload, timeout=20)
                if resp.status_code == 200:
                    data = resp.json()
                    raw_text = data["candidates"][0]["content"]["parts"][0]["text"]
                    parsed = json.loads(raw_text)
                    return cls._parse_vlm_composite_dict(parsed, source="vlm_gemini")
            except Exception as e:
                logger.warning(f"[COMPOSITE VLM] Gemini call failed: {e}")

        # 2. Try OpenAI
        if openai_key:
            try:
                import requests
                headers = {"Authorization": f"Bearer {openai_key}", "Content-Type": "application/json"}
                payload = {
                    "model": "gpt-4o-mini",
                    "response_format": {"type": "json_object"},
                    "messages": [{
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_img}"}}
                        ]
                    }],
                    "temperature": 0.1
                }
                resp = requests.post("https://api.openai.com/v1/chat/completions", headers=headers, json=payload, timeout=20)
                if resp.status_code == 200:
                    data = resp.json()
                    raw_text = data["choices"][0]["message"]["content"]
                    parsed = json.loads(raw_text)
                    return cls._parse_vlm_composite_dict(parsed, source="vlm_openai")
            except Exception as e:
                logger.warning(f"[COMPOSITE VLM] OpenAI call failed: {e}")

        return None

    @classmethod
    def _parse_vlm_composite_dict(cls, data: Dict[str, Any], source: str) -> CompositeDetectionResult:
        """Strictly parses and normalizes VLM composite response dictionary."""
        is_comp = bool(data.get("is_composite", False))
        ambiguous = bool(data.get("ambiguous", False))
        conf = float(data.get("confidence", 0.85))
        explanation = str(data.get("explanation", ""))
        raw_regions = data.get("regions", [])

        parsed_regions: List[CompositeRegion] = []
        if is_comp and isinstance(raw_regions, list):
            for r in raw_regions:
                try:
                    parsed_regions.append(CompositeRegion(
                        x=float(r["x"]),
                        y=float(r["y"]),
                        width=float(r["width"]),
                        height=float(r["height"]),
                        view_hint=r.get("view_hint"),
                        confidence=float(r.get("confidence", conf))
                    ))
                except Exception:
                    continue

        return CompositeDetectionResult(
            is_composite=is_comp,
            num_views=len(parsed_regions) if is_comp else 1,
            regions=parsed_regions,
            confidence=conf,
            is_ambiguous=ambiguous,
            explanation=explanation,
            source=source
        )

    @classmethod
    def _detect_geometric_heuristic(
        cls,
        image: Union[str, Path, Image.Image, bytes],
        candidate_metadata: Dict[str, Any],
        product_context: Dict[str, Any]
    ) -> CompositeDetectionResult:
        """
        Deterministic geometric and metadata analyzer.
        1. Checks candidate-owned metadata for explicit composite keywords (e.g. 'front and side view', 'multi-view').
        2. Analyzes spatial image pixel layout (horizontal and vertical separation valleys).
        3. Protects against false positives (chair legs, attached cables, probes).
        """
        raw_parts = [
            str(candidate_metadata.get("title") or ""),
            str(candidate_metadata.get("snippet") or ""),
            str(candidate_metadata.get("alt") or ""),
            str(candidate_metadata.get("alt_text") or ""),
            str(candidate_metadata.get("dom_metadata") or ""),
            str(candidate_metadata.get("source_page_url") or ""),
            str(candidate_metadata.get("url") or "")
        ]
        cand_text = re.sub(r"[\W_]+", " ", " ".join(raw_parts)).lower()

        # Check explicit text signals
        multi_kws = [
            "front and side view", "front and side", "front and rear view", "front and back view",
            "side by side", "multi view", "multiview", "multiple views", "2 views", "two views",
            "3 views", "three views", "all views", "different angles", "front side top", "front side back",
            "collage", "split view"
        ]
        has_multi_text = any(re.search(r'\b' + re.escape(kw) + r'\b', cand_text) for kw in multi_kws)

        # Single product false positive signals in metadata
        single_comp_kws = ["with cable", "with cord", "with probe", "4 legs", "four legs", "armrests", "wheel castor", "with stand"]
        has_single_comp_text = any(re.search(r'\b' + re.escape(kw) + r'\b', cand_text) for kw in single_comp_kws)

        pil_img, _, _ = cls._load_pil_with_hash(image)
        w, h = pil_img.size

        # Analyze image pixel layout
        arr = np.array(pil_img.convert("L"))
        # Foreground mask: pixels significantly darker than white bg (< 240) or brighter than dark bg (> 25)
        # Assuming predominantly white/neutral catalog backgrounds
        fg_mask = (arr < 240) & (arr > 15)
        fg_total = np.sum(fg_mask)

        # If image is almost empty or completely solid, not a composite
        if fg_total < (w * h * 0.02):
            return CompositeDetectionResult(
                is_composite=False,
                num_views=1,
                regions=[],
                confidence=0.90,
                is_ambiguous=False,
                explanation="Uniform background without distinct foreground objects",
                source="geometric_heuristic"
            )

        # Horizontal projection: sum foreground pixels column-wise
        h_proj = np.sum(fg_mask, axis=0) / float(h)
        # Vertical projection: sum foreground pixels row-wise
        v_proj = np.sum(fg_mask, axis=1) / float(w)

        # Look for horizontal split (side-by-side layout):
        # A deep valley in the middle region [0.35 * w, 0.65 * w]
        mid_x_start = int(0.32 * w)
        mid_x_end = int(0.68 * w)
        mid_x_valley = np.min(h_proj[mid_x_start:mid_x_end]) if mid_x_end > mid_x_start else 1.0
        left_peak = np.max(h_proj[:mid_x_start]) if mid_x_start > 0 else 0.0
        right_peak = np.max(h_proj[mid_x_end:]) if mid_x_end < w else 0.0

        is_side_by_side = (
            (mid_x_valley < 0.04 or mid_x_valley < 0.15 * min(left_peak, right_peak))
            and left_peak > 0.15
            and right_peak > 0.15
        )

        # Look for vertical split (stacked layout):
        mid_y_start = int(0.32 * h)
        mid_y_end = int(0.68 * h)
        mid_y_valley = np.min(v_proj[mid_y_start:mid_y_end]) if mid_y_end > mid_y_start else 1.0
        top_peak = np.max(v_proj[:mid_y_start]) if mid_y_start > 0 else 0.0
        bottom_peak = np.max(v_proj[mid_y_end:]) if mid_y_end < h else 0.0

        is_stacked = (
            (mid_y_valley < 0.04 or mid_y_valley < 0.15 * min(top_peak, bottom_peak))
            and top_peak > 0.15
            and bottom_peak > 0.15
        )

        # Check 3-view horizontal split (left, center, right):
        # E.g. valleys near 0.33 and 0.66
        v1_slice = h_proj[int(0.25 * w):int(0.42 * w)]
        v2_slice = h_proj[int(0.58 * w):int(0.75 * w)]
        is_three_view = (
            len(v1_slice) > 0 and len(v2_slice) > 0 and
            np.min(v1_slice) < 0.05 and np.min(v2_slice) < 0.05 and
            np.max(h_proj[:int(0.25 * w)]) > 0.15 and
            np.max(h_proj[int(0.42 * w):int(0.58 * w)]) > 0.15 and
            np.max(h_proj[int(0.75 * w):]) > 0.15
        )

        # =====================================================================
        # FALSE POSITIVE PROTECTION: Single Product with Multiple Components
        # =====================================================================
        # If the components have high vertical/horizontal overlap or if one is tiny (cable/probe/armrest)
        # Example: chair with legs (legs are thin, area ratio < 0.20, or connected to body)
        if is_side_by_side:
            left_fg = np.sum(fg_mask[:, :mid_x_start])
            right_fg = np.sum(fg_mask[:, mid_x_end:])
            area_ratio = min(left_fg, right_fg) / max(1.0, max(left_fg, right_fg))

            # If one side is tiny (< 25% of the other), it's an accessory/cable/probe, not a separate view
            if area_ratio < 0.25 and not has_multi_text:
                is_side_by_side = False
            # If candidate text specifically notes single product components
            if has_single_comp_text and not has_multi_text:
                is_side_by_side = False

        if is_stacked:
            top_fg = np.sum(fg_mask[:mid_y_start, :])
            bottom_fg = np.sum(fg_mask[mid_y_end:, :])
            area_ratio = min(top_fg, bottom_fg) / max(1.0, max(top_fg, bottom_fg))

            if area_ratio < 0.25 and not has_multi_text:
                is_stacked = False
            if has_single_comp_text and not has_multi_text:
                is_stacked = False

        # Build composite regions based on geometric findings
        if is_three_view:
            regions = [
                CompositeRegion(x=0.02, y=0.05, width=0.30, height=0.90, confidence=0.92),
                CompositeRegion(x=0.35, y=0.05, width=0.30, height=0.90, confidence=0.92),
                CompositeRegion(x=0.68, y=0.05, width=0.30, height=0.90, confidence=0.92)
            ]
            valid_regions = cls.validate_regions(regions, (w, h))
            return CompositeDetectionResult(
                is_composite=True,
                num_views=len(valid_regions),
                regions=valid_regions,
                confidence=0.92,
                is_ambiguous=False,
                explanation="Geometric layout analysis identified 3 horizontally separated product views",
                source="geometric_contour"
            )

        if is_side_by_side:
            # Find exact bounding box of left foreground and right foreground
            y_indices_left, x_indices_left = np.where(fg_mask[:, :mid_x_start])
            y_indices_right, x_indices_right = np.where(fg_mask[:, mid_x_end:])

            if len(x_indices_left) > 0 and len(x_indices_right) > 0:
                left_x0 = max(0, np.min(x_indices_left) - 5) / float(w)
                left_x1 = min(w, np.max(x_indices_left) + 5) / float(w)
                left_y0 = max(0, np.min(y_indices_left) - 5) / float(h)
                left_y1 = min(h, np.max(y_indices_left) + 5) / float(h)

                right_x0 = (mid_x_end + max(0, np.min(x_indices_right) - 5)) / float(w)
                right_x1 = min(w, mid_x_end + np.max(x_indices_right) + 5) / float(w)
                right_y0 = max(0, np.min(y_indices_right) - 5) / float(h)
                right_y1 = min(h, np.max(y_indices_right) + 5) / float(h)

                regions = [
                    CompositeRegion(
                        x=round(left_x0, 3),
                        y=round(left_y0, 3),
                        width=round(left_x1 - left_x0, 3),
                        height=round(left_y1 - left_y0, 3),
                        confidence=0.94
                    ),
                    CompositeRegion(
                        x=round(right_x0, 3),
                        y=round(right_y0, 3),
                        width=round(right_x1 - right_x0, 3),
                        height=round(right_y1 - right_y0, 3),
                        confidence=0.94
                    )
                ]
            else:
                # Fallback standard half-split
                regions = [
                    CompositeRegion(x=0.03, y=0.05, width=0.44, height=0.90, confidence=0.88),
                    CompositeRegion(x=0.53, y=0.05, width=0.44, height=0.90, confidence=0.88)
                ]

            valid_regions = cls.validate_regions(regions, (w, h))
            if len(valid_regions) >= 2:
                return CompositeDetectionResult(
                    is_composite=True,
                    num_views=len(valid_regions),
                    regions=valid_regions,
                    confidence=0.94 if has_multi_text else 0.88,
                    is_ambiguous=False,
                    explanation="Geometric layout identified 2 horizontally separated product views (side-by-side)",
                    source="geometric_contour"
                )

        if is_stacked:
            regions = [
                CompositeRegion(x=0.05, y=0.03, width=0.90, height=0.44, confidence=0.88),
                CompositeRegion(x=0.05, y=0.53, width=0.90, height=0.44, confidence=0.88)
            ]
            valid_regions = cls.validate_regions(regions, (w, h))
            if len(valid_regions) >= 2:
                return CompositeDetectionResult(
                    is_composite=True,
                    num_views=len(valid_regions),
                    regions=valid_regions,
                    confidence=0.92 if has_multi_text else 0.86,
                    is_ambiguous=False,
                    explanation="Geometric layout identified 2 vertically separated product views (stacked)",
                    source="geometric_contour"
                )

        # If metadata strongly claims composite ("front and side view") but geometric valley wasn't deep enough
        # Flag as ambiguous composite requiring human crop review
        if has_multi_text:
            return CompositeDetectionResult(
                is_composite=True,
                num_views=2,
                regions=[],
                confidence=0.55,
                is_ambiguous=True,
                explanation="Candidate metadata indicates multi-view composite, but visual boundaries are ambiguous",
                source="metadata_heuristic_ambiguous"
            )

        # Single view product image (default safe)
        return CompositeDetectionResult(
            is_composite=False,
            num_views=1,
            regions=[],
            confidence=0.95,
            is_ambiguous=False,
            explanation="Single cohesive product view verified",
            source="geometric_heuristic"
        )

    # =========================================================================
    # HELPER UTILITIES
    # =========================================================================

    @classmethod
    def _compute_iou(cls, boxA: Tuple[float, float, float, float], boxB: Tuple[float, float, float, float]) -> float:
        """Computes intersection-over-union for two (x, y, w, h) boxes."""
        xA = max(boxA[0], boxB[0])
        yA = max(boxA[1], boxB[1])
        xB = min(boxA[0] + boxA[2], boxB[0] + boxB[2])
        yB = min(boxA[1] + boxA[3], boxB[1] + boxB[3])

        interArea = max(0.0, xB - xA) * max(0.0, yB - yA)
        boxAArea = boxA[2] * boxA[3]
        boxBArea = boxB[2] * boxB[3]
        denom = float(boxAArea + boxBArea - interArea)
        return interArea / denom if denom > 0 else 0.0

    @classmethod
    def _load_pil_with_hash(
        cls,
        image_input: Union[str, Path, Image.Image, bytes]
    ) -> Tuple[Image.Image, str, str]:
        """Loads a PIL image and computes its SHA-256 hash without modifying source."""
        if isinstance(image_input, (str, Path)):
            path_str = str(image_input)
            with open(path_str, "rb") as f:
                raw = f.read()
            h = hashlib.sha256(raw).hexdigest()
            return Image.open(path_str).convert("RGB"), path_str, h
        elif isinstance(image_input, bytes):
            h = hashlib.sha256(image_input).hexdigest()
            import io
            return Image.open(io.BytesIO(image_input)).convert("RGB"), "", h
        elif isinstance(image_input, Image.Image):
            raw = image_input.tobytes()
            h = hashlib.sha256(raw).hexdigest()
            return image_input.convert("RGB"), "", h
        else:
            raise ValueError(f"Unsupported image input type: {type(image_input)}")

    @classmethod
    def _get_image_size(cls, image_input: Union[str, Path, Image.Image, bytes]) -> Tuple[int, int]:
        """Gets (width, height) of image."""
        if isinstance(image_input, Image.Image):
            return image_input.size
        pil_img, _, _ = cls._load_pil_with_hash(image_input)
        return pil_img.size

    @classmethod
    def _to_base64_jpeg(cls, image_input: Union[str, Path, Image.Image, bytes]) -> Optional[str]:
        """Converts image to base64 JPEG string."""
        try:
            pil_img, _, _ = cls._load_pil_with_hash(image_input)
            import io
            buf = io.BytesIO()
            pil_img.save(buf, format="JPEG", quality=85)
            return base64.b64encode(buf.getvalue()).decode("utf-8")
        except Exception:
            return None
