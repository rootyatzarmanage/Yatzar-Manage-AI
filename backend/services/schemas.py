"""
Yatzar Pydantic v2 API Request / Response Schemas & Validation Helpers (CR1-005)
==============================================================================
Provides strict, consistent API request validation returning uniform HTTP 400
structured error payloads when required fields or types are invalid.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple, Type, TypeVar
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

TModel = TypeVar("TModel", bound=BaseModel)


class CreateProductRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: Optional[str] = None
    name: str = ""
    slug: str = ""
    category: str = "General"
    modelNumber: str = ""
    articleNumber: str = ""
    brand: str = ""
    prompt: str = ""
    width: Any = ""
    height: Any = ""
    depth: Any = ""

    @field_validator("id")
    @classmethod
    def check_id(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        s = str(v).strip()
        if not s:
            return None
        if ".." in s or "/" in s or "\\" in s or "\x00" in s:
            raise ValueError("Invalid characters in product id")
        if len(s) > 80:
            raise ValueError("Product id exceeds 80 character limit")
        return s


class UpdateProductRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: Optional[str] = Field(default=None, max_length=300)
    slug: Optional[str] = Field(default=None, max_length=200)
    category: Optional[str] = Field(default=None, max_length=150)
    modelNumber: Optional[str] = Field(default=None, max_length=120)
    articleNumber: Optional[str] = Field(default=None, max_length=120)
    brand: Optional[str] = Field(default=None, max_length=150)
    prompt: Optional[str] = Field(default=None, max_length=4000)
    status: Optional[str] = Field(default=None, max_length=80)


class SynthesizeViewsRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    product_id: Optional[str] = None
    id: Optional[str] = None
    selected_reference: Any = None
    reference_image: Any = None
    image_path: Any = None
    image_url: Any = None
    thumbnail: Any = None
    prompt: str = ""
    num_inference_steps: Optional[int] = Field(default=None, ge=1, le=75)
    guidance_scale: Optional[float] = Field(default=None, ge=0.5, le=20.0)
    seed: Optional[int] = Field(default=42, ge=0, le=2**32 - 1)
    profile_id: Optional[str] = None


class PrepareReferenceRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    image_path: Optional[str] = None
    image_url: Optional[str] = None
    url: Optional[str] = None
    path: Optional[str] = None
    reference_image: Optional[str] = None
    view: str = "UNKNOWN"
    view_confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    candidate_id: Optional[str] = None
    id: Optional[str] = None


class CropReferenceRequest(PrepareReferenceRequest):
    crop_box: Dict[str, Any]


class ReconstructQueueRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    product_id: Optional[str] = None
    id: Optional[str] = None
    name: Optional[str] = None
    product_title: Optional[str] = None
    engine: Optional[str] = None
    reconstruction_engine: Optional[str] = None
    workflow_mode: str = ""
    single_view_only: bool = False
    force_multiview: bool = False
    allow_generated_views: bool = False
    manual_adjustment: bool = False
    is_composite: bool = False
    derived_from_composite: bool = False
    approved_views: Optional[List[Any]] = None
    multi_view_images: Optional[List[Any]] = None


class Validate3DRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    model_url: Optional[str] = None
    local_path: Optional[str] = None
    model_path: Optional[str] = None
    model_filename: Optional[str] = None


class MultiViewValidateRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    approved_views: Optional[List[Any]] = None
    views: Optional[List[Any]] = None
    candidates: Optional[List[Any]] = None
    allow_generated_views: bool = False


class StartResearchRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    product_id: Optional[str] = Field(default=None, max_length=80)
    id: Optional[str] = Field(default=None, max_length=80)
    product_title: Optional[str] = Field(default=None, max_length=300)
    name: Optional[str] = Field(default=None, max_length=300)
    product_sku: Optional[str] = Field(default=None, max_length=120)
    sku: Optional[str] = Field(default=None, max_length=120)
    model_number: Optional[str] = Field(default=None, max_length=120)
    modelNumber: Optional[str] = Field(default=None, max_length=120)
    article_number: Optional[str] = Field(default=None, max_length=120)
    articleNumber: Optional[str] = Field(default=None, max_length=120)
    part_number: Optional[str] = Field(default=None, max_length=120)
    partNumber: Optional[str] = Field(default=None, max_length=120)
    brand: Optional[str] = Field(default=None, max_length=150)
    manufacturer: Optional[str] = Field(default=None, max_length=150)
    category: Optional[str] = Field(default=None, max_length=150)
    prompt: Optional[str] = Field(default=None, max_length=2000)
    user_prompt: Optional[str] = Field(default=None, max_length=2000)
    description: Optional[str] = Field(default=None, max_length=2000)
    seed_image: Optional[str] = None
    thumbnail: Optional[str] = None
    image: Optional[str] = None
    target_queries: Optional[List[str]] = Field(default=None, max_length=25)
    dynamic_urls: Optional[List[str]] = Field(default=None, max_length=15)
    sourceUrls: Optional[List[str]] = Field(default=None, max_length=15)
    force_restart: bool = False
    max_candidates: int = Field(default=15, ge=1, le=50)
    similarity_threshold: float = Field(default=0.60, ge=0.0, le=1.0)

    @field_validator("target_queries")
    @classmethod
    def check_target_queries(cls, vals: Optional[List[str]]) -> Optional[List[str]]:
        if vals is None:
            return None
        cleaned: List[str] = []
        for q in vals:
            s = str(q or "").strip()
            if not s:
                continue
            if len(s) > 200:
                raise ValueError("Each target_queries entry must be <= 200 characters.")
            cleaned.append(s)
        return cleaned

    @field_validator("dynamic_urls", "sourceUrls")
    @classmethod
    def check_source_urls(cls, vals: Optional[List[str]]) -> Optional[List[str]]:
        if vals is None:
            return None
        cleaned: List[str] = []
        for u in vals:
            s = str(u or "").strip()
            if not s:
                continue
            if len(s) > 2048 or not s.lower().startswith(("http://", "https://")):
                raise ValueError(f"Invalid source URL '{s[:80]}'; only http/https URLs <= 2048 chars allowed.")
            cleaned.append(s)
        return cleaned


class CascadeRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    product_id: Optional[str] = Field(default=None, max_length=80)
    id: Optional[str] = Field(default=None, max_length=80)
    product_title: Optional[str] = Field(default=None, max_length=300)
    name: Optional[str] = Field(default=None, max_length=300)
    product_sku: Optional[str] = Field(default=None, max_length=120)
    modelNumber: Optional[str] = Field(default=None, max_length=120)
    category: Optional[str] = Field(default=None, max_length=150)
    brand: Optional[str] = Field(default=None, max_length=150)
    manufacturer: Optional[str] = Field(default=None, max_length=150)
    cascade_query: Optional[str] = Field(default=None, max_length=250)
    query: Optional[str] = Field(default=None, max_length=250)
    seed_image: Optional[str] = None
    thumbnail: Optional[str] = None
    cycle_number: int = Field(default=2, ge=1, le=20)


def parse_json_request(model_cls: Type[TModel], raw_data: Any) -> Tuple[Optional[TModel], Optional[Dict[str, Any]]]:
    """
    Validates raw JSON payload against a Pydantic v2 schema.
    Returns `(parsed_model, None)` on success or `(None, error_payload)` on ValidationError.
    """
    if raw_data is None:
        raw_data = {}
    if not isinstance(raw_data, dict):
        return None, {
            "success": False,
            "error_code": "VALIDATION_ERROR",
            "recoverable": False,
            "error": "Request body must be a JSON object.",
            "details": [],
        }
    try:
        return model_cls.model_validate(raw_data), None
    except ValidationError as ve:
        details = [
            {
                "field": ".".join(str(x) for x in err.get("loc", [])),
                "message": err.get("msg", "Invalid field"),
                "type": err.get("type", "value_error"),
            }
            for err in ve.errors()
        ]
        summary = "; ".join(f"{d['field']}: {d['message']}" if d["field"] else d["message"] for d in details)
        return None, {
            "success": False,
            "error_code": "VALIDATION_ERROR",
            "recoverable": False,
            "error": f"Invalid request payload: {summary}",
            "details": details,
        }
