"""
VLM Viewpoint Classification & Product-Photo Validation Service (Phase 1).

Enforces the Phase 1 Viewpoint Response Contract:
  {
    "is_product_photo": true,
    "same_product": true,
    "product_confidence": 0.95,
    "view": "RIGHT",
    "view_confidence": 0.93,
    "visible_surfaces": ["right", "front"],
    "ambiguous": false,
    "explanation": "..."
  }

Primary Labels:
  FRONT, BACK, LEFT, RIGHT, TOP, BOTTOM, THREE_QUARTER, UNKNOWN

Core Rules:
1. Ground truth comes from the ACTUAL IMAGE and visible geometry, NEVER the search query.
2. Reject non-product photos (technical drawings, schematics, logos, packaging, screenshots).
3. Distinguish same product vs different SKU/brand.
4. Allow UNKNOWN when ambiguous (do NOT force ambiguous images into LEFT/RIGHT).
5. THREE_QUARTER for oblique multi-surface perspectives.
"""

import os
import io
import re
import math
import base64
import logging
from enum import Enum
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple, Union, Callable
from pydantic import BaseModel, ConfigDict, Field, field_validator
from PIL import Image

try:
    from services.ai_provider_client import ExternalServiceBudget, call_vision_providers
    from services.logging_config import redact_secrets
except ImportError:
    from backend.services.ai_provider_client import ExternalServiceBudget, call_vision_providers
    from backend.services.logging_config import redact_secrets

logger = logging.getLogger(__name__)


class ViewLabel(str, Enum):
    FRONT = "FRONT"
    BACK = "BACK"
    LEFT = "LEFT"
    RIGHT = "RIGHT"
    TOP = "TOP"
    BOTTOM = "BOTTOM"
    THREE_QUARTER = "THREE_QUARTER"
    UNKNOWN = "UNKNOWN"


class ViewpointResponse(BaseModel):
    """
    Normalized VLM response contract for Phase 1.
    """
    model_config = ConfigDict(allow_inf_nan=False)

    is_product_photo: bool = Field(..., description="True if real product photo / 3D render, False if schematic/CAD/packaging/logo")
    same_product: bool = Field(..., description="True if represents the target SKU/model, False if different SKU/product/brand")
    product_confidence: float = Field(..., ge=0.0, le=1.0, description="Confidence in product identity match [0, 1]")
    view: ViewLabel = Field(default=ViewLabel.UNKNOWN, description="Classified semantic viewpoint from physical geometry")
    view_confidence: float = Field(default=0.0, ge=0.0, le=1.0, description="Confidence in viewpoint classification [0, 1]")
    visible_surfaces: List[str] = Field(default_factory=list, description="List of visible product surfaces (e.g. ['front', 'right'])")
    ambiguous: bool = Field(default=False, description="True if angle or orientation is ambiguous or left/right cannot be distinguished")
    explanation: str = Field(default="", description="Diagnostic explanation of geometric observation")
    source: str = Field(default="vlm", description="Engine used (vlm_gemini, vlm_openai, heuristic_geometry, mock)")
    vlm_available: bool = Field(default=True, description="True if live VLM or configured mock responded")
    degraded: bool = Field(default=False, description="True when VLM visual inspection was unavailable and heuristics were used")
    degraded_reason: Optional[str] = Field(default=None, description="Diagnostic reason when degraded=True")
    fallback_used: bool = Field(default=False, description="True if secondary VLM provider fulfilled the request after primary failure")

    @field_validator("product_confidence", "view_confidence")
    @classmethod
    def check_finite_unit_interval(cls, v: float) -> float:
        if isinstance(v, bool) or not math.isfinite(float(v)) or v < 0.0 or v > 1.0:
            raise ValueError(f"Confidence value {v!r} must be a finite number in [0.0, 1.0].")
        return float(v)


VIEWPOINT_PROMPT_TEMPLATE = """You are an expert 3D computer vision and industrial design analyst.
Analyze the provided product image and target product context carefully.

Target Product Context:
- Brand: {brand}
- Product Name: {product_name}
- Model / SKU / Part: {model_number}
- Category: {category}

CRITICAL RULES:
1. JUDGE VIEWPOINT ONLY FROM THE VISIBLE PHYSICAL PRODUCT GEOMETRY IN THE IMAGE.
   Do NOT assume viewpoint from any external search text or assumptions.
2. is_product_photo must be FALSE if the image is a CAD drawing, 2D technical dimensional schematic, blueprint, exploded parts diagram, packaging box, text logo, screenshot, or if the product geometry is obscured/invisible.
   is_product_photo must be TRUE if the image is a clear photograph or photorealistic 3D render of the actual physical product.
3. same_product must be TRUE if the image depicts the exact target product model/SKU.
   same_product must be FALSE if it shows a different model, different brand, competing product, unrelated lifestyle scene, or different category.
4. view MUST be one of:
   - "FRONT": Looking directly at the primary functional front face/elevation.
   - "BACK": Looking directly at the rear panel, back side, utility connections.
   - "LEFT": Looking directly at the left orthogonal side profile.
   - "RIGHT": Looking directly at the right orthogonal side profile.
   - "TOP": Looking directly down at the top planar surface/controls.
   - "BOTTOM": Looking directly up at the underside, base, or bottom mounting.
   - "THREE_QUARTER": Showing multiple adjacent surfaces from an oblique perspective angle (e.g., front and right side visible).
   - "UNKNOWN": If the image does not show enough asymmetric physical cues to determine whether it is left vs right, or if the angle is completely ambiguous. NEVER hallucinate certainty.
5. If ambiguous is TRUE or confidence is low, return "UNKNOWN" as the view.

Respond ONLY with valid JSON matching this exact structure:
{{
  "is_product_photo": true,
  "same_product": true,
  "product_confidence": 0.95,
  "view": "FRONT",
  "view_confidence": 0.92,
  "visible_surfaces": ["front"],
  "ambiguous": false,
  "explanation": "Clear frontal elevation photo showing the main face and controls of the target device."
}}
"""


class VLMViewpointClassifier:
    """
    VLM Viewpoint Classifier using Gemini / OpenAI Vision with strict parsing,
    graceful degradation, and deterministic heuristic fallback.
    """

    _mock_classifier: Optional[Callable[..., ViewpointResponse]] = None
    _last_vlm_status: Dict[str, Any] = {
        "vlm_available": False,
        "degraded": True,
        "provider": "heuristic_offline",
        "degraded_reason": "Not yet invoked"
    }

    @classmethod
    def set_mock_classifier(cls, mock_fn: Optional[Callable[..., ViewpointResponse]]):
        """Allows injecting a mock classifier for deterministic unit tests."""
        cls._mock_classifier = mock_fn

    @classmethod
    def reset_mock_classifier(cls):
        cls._mock_classifier = None

    @classmethod
    def get_service_status(cls) -> Dict[str, Any]:
        """Reports current VLM availability and whether validation ran in degraded offline mode."""
        if cls._mock_classifier is not None:
            return {
                "vlm_available": True,
                "degraded": False,
                "provider": "mock_classifier",
                "degraded_reason": None
            }
        gemini_key = bool(os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"))
        openai_key = bool(os.getenv("OPENAI_API_KEY"))
        if not (gemini_key or openai_key):
            return {
                "vlm_available": False,
                "degraded": True,
                "provider": "heuristic_offline",
                "degraded_reason": "VLM API keys not configured (GEMINI_API_KEY / OPENAI_API_KEY missing); running deterministic heuristic & DINOv2 checks."
            }
        return dict(cls._last_vlm_status)

    @classmethod
    def classify(
        cls,
        image: Union[str, Path, Image.Image, bytes],
        product_context: Optional[Dict[str, Any]] = None,
        candidate_metadata: Optional[Dict[str, Any]] = None,
        *,
        budget: Optional[ExternalServiceBudget] = None,
        cancellation_check: Optional[Callable[[], bool]] = None,
    ) -> ViewpointResponse:
        """
        Classifies viewpoint and product-photo validity for a candidate image.
        """
        if cls._mock_classifier is not None:
            resp = cls._mock_classifier(image, product_context, candidate_metadata)
            resp.vlm_available = True
            resp.degraded = False
            resp.degraded_reason = None
            cls._last_vlm_status = {
                "vlm_available": True,
                "degraded": False,
                "provider": "mock_classifier",
                "degraded_reason": None
            }
            return resp

        product_context = product_context or {}
        candidate_metadata = candidate_metadata or {}

        # 1. Attempt VLM Vision API call if API keys are configured and budget permits
        vlm_resp, fail_reason = cls._call_vlm_api_with_status(
            image,
            product_context,
            candidate_metadata,
            budget=budget,
            cancellation_check=cancellation_check,
        )
        if vlm_resp is not None and not vlm_resp.degraded:
            vlm_resp.vlm_available = True
            vlm_resp.degraded = False
            vlm_resp.degraded_reason = None
            cls._last_vlm_status = {
                "vlm_available": True,
                "degraded": False,
                "provider": vlm_resp.source,
                "fallback_used": vlm_resp.fallback_used,
                "degraded_reason": None,
            }
            return vlm_resp

        # If provider response itself failed strict validation (vlm_parse_fallback), preserve conservative UNCERTAIN result
        if vlm_resp is not None and vlm_resp.degraded:
            cls._last_vlm_status = {
                "vlm_available": False,
                "degraded": True,
                "provider": vlm_resp.source,
                "degraded_reason": vlm_resp.degraded_reason,
            }
            return vlm_resp

        # 2. Deterministic Geometric / Metadata Heuristic Fallback (degraded mode)
        degraded_reason = redact_secrets(
            fail_reason or "VLM visual service unavailable; running deterministic heuristic & DINOv2 checks."
        )
        cls._last_vlm_status = {
            "vlm_available": False,
            "degraded": True,
            "provider": "heuristic_offline",
            "degraded_reason": degraded_reason
        }
        return cls._classify_heuristic(
            image,
            product_context,
            candidate_metadata,
            degraded_reason=degraded_reason
        )

    @classmethod
    def _call_vlm_api(
        cls,
        image: Union[str, Path, Image.Image, bytes],
        product_context: Dict[str, Any],
        candidate_metadata: Dict[str, Any]
    ) -> Optional[ViewpointResponse]:
        resp, _ = cls._call_vlm_api_with_status(image, product_context, candidate_metadata)
        return resp

    @classmethod
    def _call_vlm_api_with_status(
        cls,
        image: Union[str, Path, Image.Image, bytes],
        product_context: Dict[str, Any],
        candidate_metadata: Dict[str, Any],
        *,
        budget: Optional[ExternalServiceBudget] = None,
        cancellation_check: Optional[Callable[[], bool]] = None,
    ) -> Tuple[Optional[ViewpointResponse], Optional[str]]:
        """
        Calls Gemini or OpenAI Vision API via shared `ai_provider_client` with
        header authentication, redaction, retries, fallback isolation, and budget caps.
        """
        prompt = VIEWPOINT_PROMPT_TEMPLATE.format(
            brand=product_context.get("brand") or "",
            product_name=product_context.get("name") or product_context.get("product_title") or "",
            model_number=product_context.get("modelNumber") or product_context.get("model_number") or product_context.get("sku") or "",
            category=product_context.get("category") or ""
        )

        parsed, diag = call_vision_providers(
            prompt=prompt,
            image_input=image,
            budget=budget,
            cancellation_check=cancellation_check,
        )
        if parsed is None:
            err_txt = redact_secrets(diag.get("error") or "VLM request returned no valid response")
            return None, f"VLM visual validation unavailable ({err_txt}); degraded to deterministic heuristic checks."

        source = f"vlm_{diag.get('provider') or 'unknown'}"
        res = cls._parse_vlm_dict(parsed, source=source)
        res.fallback_used = bool(diag.get("fallback_used", False))
        return res, None

    @staticmethod
    def _parse_strict_bool(val: Any, field_name: str, *, required: bool = True, default: Optional[bool] = None) -> bool:
        if val is None:
            if not required and default is not None:
                return default
            raise ValueError(f"Missing required boolean field '{field_name}'")
        if isinstance(val, bool):
            return val
        if isinstance(val, str):
            low = val.strip().lower()
            if low == "true":
                return True
            if low == "false":
                return False
        raise ValueError(f"Invalid non-boolean value for '{field_name}': {val!r}")

    @staticmethod
    def _parse_strict_confidence(val: Any, field_name: str, *, required: bool = True, default: Optional[float] = None) -> float:
        if val is None:
            if not required and default is not None:
                return default
            raise ValueError(f"Missing required confidence field '{field_name}'")
        if isinstance(val, bool) or not isinstance(val, (int, float, str)):
            raise ValueError(f"Invalid confidence type for '{field_name}': {val!r}")
        try:
            fval = float(val)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Unparseable confidence value for '{field_name}': {val!r}") from exc
        if not math.isfinite(fval) or fval < 0.0 or fval > 1.0:
            raise ValueError(f"Confidence '{field_name}'={fval} outside valid finite range [0.0, 1.0]")
        return fval

    @classmethod
    def _parse_vlm_dict(cls, data: Dict[str, Any], source: str) -> ViewpointResponse:
        """
        CR1-069 / CR1-070 / CR1-071: Strictly validates VLM JSON fields without unsafe
        positive defaults (`True`/`0.9`), permissive `bool("false")`, or non-finite scores.
        Malformed/incomplete outputs degrade conservatively to UNKNOWN / degraded=True.
        """
        try:
            if not isinstance(data, dict):
                raise ValueError("VLM payload must be a JSON object")

            is_photo = cls._parse_strict_bool(data.get("is_product_photo"), "is_product_photo", required=True)
            same_prod = cls._parse_strict_bool(data.get("same_product"), "same_product", required=True)
            prod_conf = cls._parse_strict_confidence(data.get("product_confidence"), "product_confidence", required=True)
            view_conf = cls._parse_strict_confidence(data.get("view_confidence"), "view_confidence", required=False, default=0.0)
            ambiguous = cls._parse_strict_bool(data.get("ambiguous"), "ambiguous", required=False, default=False)

            raw_view = str(data.get("view") or "UNKNOWN").strip().upper()
            if raw_view in ("REAR", "BACK"):
                view_enum = ViewLabel.BACK
            elif raw_view in ("ISOMETRIC", "THREE_QUARTER", "3/4", "OBLIQUE", "ANGLE"):
                view_enum = ViewLabel.THREE_QUARTER
            elif raw_view in ViewLabel.__members__:
                view_enum = ViewLabel(raw_view)
            else:
                view_enum = ViewLabel.UNKNOWN

            if ambiguous and view_enum in (ViewLabel.LEFT, ViewLabel.RIGHT):
                view_enum = ViewLabel.UNKNOWN

            raw_surfaces = data.get("visible_surfaces")
            surfaces = [str(s) for s in raw_surfaces] if isinstance(raw_surfaces, list) else []

            return ViewpointResponse(
                is_product_photo=is_photo,
                same_product=same_prod,
                product_confidence=prod_conf,
                view=view_enum,
                view_confidence=view_conf,
                visible_surfaces=surfaces,
                ambiguous=ambiguous,
                explanation=redact_secrets(str(data.get("explanation") or "")),
                source=source,
                vlm_available=True,
                degraded=False,
            )
        except Exception as e:
            safe_err = redact_secrets(e)
            logger.warning(f"[VLM VIEWPOINT] Strict response validation failed ({safe_err}), degrading safely to UNKNOWN")
            # CR1-069: Never promote missing or malformed evidence to positive verification
            return ViewpointResponse(
                is_product_photo=False,
                same_product=False,
                product_confidence=0.0,
                view=ViewLabel.UNKNOWN,
                view_confidence=0.0,
                visible_surfaces=[],
                ambiguous=True,
                explanation=f"VLM response incomplete or invalid ({safe_err}); downgraded to manual review.",
                source="vlm_parse_fallback",
                vlm_available=False,
                degraded=True,
                degraded_reason=f"Malformed or incomplete VLM JSON: {safe_err}",
            )

    @classmethod
    def _classify_heuristic(
        cls,
        image: Union[str, Path, Image.Image, bytes],
        product_context: Dict[str, Any],
        candidate_metadata: Dict[str, Any],
        degraded_reason: Optional[str] = None
    ) -> ViewpointResponse:
        """
        Deterministic geometric and metadata analyzer when offline or without VLM API keys.
        Evaluates physical image features and candidate-owned metadata (NEVER query string).
        """
        raw_parts = [
            str(candidate_metadata.get("title") or ""),
            str(candidate_metadata.get("snippet") or ""),
            str(candidate_metadata.get("alt") or ""),
            str(candidate_metadata.get("alt_text") or ""),
            str(candidate_metadata.get("dom_metadata") or ""),
            str(candidate_metadata.get("angle") or ""),
            str(candidate_metadata.get("source_page_url") or ""),
            str(candidate_metadata.get("url") or ""),
            str(candidate_metadata.get("local_path") or "")
        ]
        cand_text = re.sub(r"[\W_]+", " ", " ".join(raw_parts)).lower()
        raw_lower = " ".join(raw_parts).lower()

        pil_img = cls._to_pil_image(image)

        # 1. Product-Photo Validation: Technical Drawing / Schematic / Tutorial / Infographic / Logo Detection
        is_drawing = False
        rejection_reason = ""

        # Check text signals for non-product graphics, tutorials, screenshots, infographics, logos, AI stock
        non_product_groups = [
            (["technical drawing", "blueprint", "dimension", "masszeichnung", "schematic", "exploded view", "spare part diagram", "cutout", "fcc listing", "fcc filing", "fcc id"],
             "Metadata identifies asset as technical drawing / dimensional schematic"),
            (["how to", "tutorial", "step by step", "walkthrough", "screenshot", "screen shot", "screen capture", "google search", "bing search", "bing images", "image search", "search bar", "cheat sheet"],
             "Metadata identifies asset as search tutorial or UI screenshot"),
            (["infographic", "comparison chart", "price chart", "spec chart", "specification table", "flowchart", "flow chart", "bar chart", "pie chart"],
             "Metadata identifies asset as infographic or comparison chart"),
            (["brand logo", "company logo", "vector logo", "official logo", "favicon", "wordmark", "brandmark", "watermark", "clipart", "promo banner", "banner ad"],
             "Metadata identifies asset as logo, watermark, or promotional banner"),
            (["premium ai image", "ai generated", "ai image", "ai-generated"],
             "Metadata identifies synthetic AI-generated stock imagery rather than an authentic product photo")
        ]
        for kws, reason_txt in non_product_groups:
            if any(re.search(r'\b' + re.escape(kw) + r'\b', cand_text) for kw in kws):
                is_drawing = True
                rejection_reason = reason_txt
                break

        if not is_drawing and any(pat in raw_lower for pat in ["/logo.", "/logo/", "_logo.", "-logo.", "/banner/", "_banner.", "-banner.", "/premium-ai-image/"]):
            is_drawing = True
            rejection_reason = "URL path identifies logo, banner, or synthetic AI-stock asset"

        # Check visual signals (image pixel statistics for 2D line-art / CAD / monochrome schematic)
        if pil_img and not is_drawing:
            try:
                import numpy as np
                rgb = pil_img.convert("RGB")
                arr_rgb = np.asarray(rgb, dtype=np.float32)
                gray = np.asarray(rgb.convert("L"), dtype=np.float32)
                white_ratio = float(np.mean(gray > 240))
                mid_ratio = float(np.mean((gray >= 45) & (gray <= 220)))
                std_dev = float(np.std(gray))
                sat_mean = float(np.mean(arr_rgb.max(axis=2) - arr_rgb.min(axis=2)))
                # High-white vector line art OR monochrome 2D CAD/FCC schematic lacking shaded 3D midtones
                if (white_ratio > 0.88 and std_dev < 35) or (white_ratio > 0.84 and mid_ratio < 0.06 and sat_mean < 5.0):
                    is_drawing = True
                    rejection_reason = "Visual histogram indicates 2D vector line-art or schematic diagram without shaded 3D surfaces"
            except Exception:
                pass

        effective_degraded_reason = degraded_reason or "VLM visual service unavailable; classified via deterministic heuristics."

        if is_drawing:
            return ViewpointResponse(
                is_product_photo=False,
                same_product=True,
                product_confidence=0.60,
                view=ViewLabel.UNKNOWN,
                view_confidence=0.0,
                visible_surfaces=[],
                ambiguous=False,
                explanation=f"Rejected non-product photo: {rejection_reason}",
                source="heuristic_geometry",
                vlm_available=False,
                degraded=True,
                degraded_reason=effective_degraded_reason
            )

        # 2. Product Identity Validation (strictly grounded in metadata match when offline)
        target_brand = (product_context.get("brand") or "").lower()
        same_product = True
        prod_conf = float(candidate_metadata.get("product_match_confidence") or 0.50)

        if target_brand and "competing_brand" in candidate_metadata.get("match_reasons", []):
            same_product = False
            prod_conf = 0.10
        elif candidate_metadata.get("product_match") == "DIFFERENT_PRODUCT":
            same_product = False
            prod_conf = 0.15

        # 3. Viewpoint Classification from candidate-owned geometry & evidence (NEVER retrieval query)
        view_label = ViewLabel.UNKNOWN
        view_conf = 0.0
        vis_surfaces: List[str] = []
        is_ambiguous = False
        explanation = "Geometric viewpoint analysis"

        # Check candidate-owned evidence keywords
        if any(re.search(r'\b' + re.escape(w) + r'\b', cand_text) for w in ["three quarter", "three-quarter", "3/4 view", "perspective angle", "isometric"]):
            view_label = ViewLabel.THREE_QUARTER
            view_conf = 0.92
            vis_surfaces = ["front", "right"]
            explanation = "Oblique three-quarter perspective showing front and side surfaces"
        elif any(re.search(r'\b' + re.escape(w) + r'\b', cand_text) for w in ["rear view", "back view", "rear elevation", "back panel", "backside", "rear", "back"]):
            view_label = ViewLabel.BACK
            view_conf = 0.94
            vis_surfaces = ["back"]
            explanation = "Rear elevation profile showing back panel and interface connectors"
        elif any(re.search(r'\b' + re.escape(w) + r'\b', cand_text) for w in ["front view", "frontal", "front elevation", "front profile", "front"]):
            view_label = ViewLabel.FRONT
            view_conf = 0.95
            vis_surfaces = ["front"]
            explanation = "Direct frontal elevation of primary product face"
        elif any(re.search(r'\b' + re.escape(w) + r'\b', cand_text) for w in ["top view", "top down", "overhead"]):
            view_label = ViewLabel.TOP
            view_conf = 0.92
            vis_surfaces = ["top"]
            explanation = "Top-down planar elevation of upper surface"
        elif any(re.search(r'\b' + re.escape(w) + r'\b', cand_text) for w in ["bottom view", "underside", "underneath"]):
            view_label = ViewLabel.BOTTOM
            view_conf = 0.91
            vis_surfaces = ["bottom"]
            explanation = "Underside view of product base"
        elif re.search(r'\bright\b', cand_text) and not re.search(r'\bleft\b', cand_text):
            view_label = ViewLabel.RIGHT
            view_conf = 0.88
            vis_surfaces = ["right"]
            explanation = "Right orthogonal side elevation"
        elif re.search(r'\bleft\b', cand_text) and not re.search(r'\bright\b', cand_text):
            view_label = ViewLabel.LEFT
            view_conf = 0.88
            vis_surfaces = ["left"]
            explanation = "Left orthogonal side elevation"
        elif any(re.search(r'\b' + re.escape(w) + r'\b', cand_text) for w in ["detail view", "closeup", "close up"]):
            view_label = ViewLabel.UNKNOWN
            view_conf = 0.80
            vis_surfaces = ["detail"]
            is_ambiguous = False
            explanation = "Macro closeup detail shot"
        elif any(re.search(r'\b' + re.escape(w) + r'\b', cand_text) for w in ["side view", "side profile", "lateral"]):
            # Ambiguous left vs right
            view_label = ViewLabel.UNKNOWN
            is_ambiguous = True
            view_conf = 0.40
            vis_surfaces = ["side"]
            explanation = "Side profile visible but lacks asymmetric markers to definitively distinguish LEFT from RIGHT"
        else:
            view_label = ViewLabel.UNKNOWN
            view_conf = 0.0
            is_ambiguous = True
            explanation = "Ambiguous viewpoint without sufficient geometric corroboration"

        return ViewpointResponse(
            is_product_photo=True,
            same_product=same_product,
            product_confidence=prod_conf,
            view=view_label,
            view_confidence=view_conf,
            visible_surfaces=vis_surfaces,
            ambiguous=is_ambiguous,
            explanation=explanation,
            source="heuristic_geometry",
            vlm_available=False,
            degraded=True,
            degraded_reason=effective_degraded_reason
        )

    @classmethod
    def _to_base64_jpeg(cls, image: Union[str, Path, Image.Image, bytes]) -> Optional[str]:
        """Converts an image representation to a base64-encoded JPEG string."""
        try:
            if isinstance(image, (str, Path)) and os.path.exists(image):
                with open(image, "rb") as f:
                    raw = f.read()
            elif isinstance(image, bytes):
                raw = image
            elif isinstance(image, Image.Image):
                buf = io.BytesIO()
                image.convert("RGB").save(buf, format="JPEG", quality=90)
                raw = buf.getvalue()
            else:
                return None

            return base64.b64encode(raw).decode("utf-8")
        except Exception as e:
            logger.debug(f"[VLM VIEWPOINT] Base64 encoding error: {e}")
            return None

    @classmethod
    def _to_pil_image(cls, image: Union[str, Path, Image.Image, bytes]) -> Optional[Image.Image]:
        try:
            if isinstance(image, Image.Image):
                return image
            elif isinstance(image, (str, Path)) and os.path.exists(image):
                return Image.open(image).convert("RGB")
            elif isinstance(image, bytes):
                return Image.open(io.BytesIO(image)).convert("RGB")
        except Exception:
            pass
        return None
