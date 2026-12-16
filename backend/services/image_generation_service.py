"""
Yatzar Image Generation & Novel View Synthesis Service (NVS).
=============================================================
Manages generative multi-view expansion:
- Validates model availability (Hunyuan vs Zero123++).
- Generates 6 consistent orbital product viewpoints from a single reference.
- Distinguishes AI-generated views from real scraped photographs.
- Prepares transparent RGBA pngs for downstream Pixal3D multi-view reconstruction.
"""

import os
import gc
import time
import json
import logging
from pathlib import Path
from typing import Dict, Any, List, Optional, Union
import numpy as np
import torch
from PIL import Image

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
GENERATED_CACHE_DIR = REPO_ROOT / "backend" / "cache" / "generated_views"
GENERATED_CACHE_DIR.mkdir(parents=True, exist_ok=True)


ZERO123_MODEL_ID = "sudo-ai/zero123plus-v1.1"
ZERO123_MODEL_REVISION = os.environ.get("YATZAR_ZERO123_REVISION", "36df7de980afd15f80b2e1a4e9a920d7020e2654")
ZERO123_CUSTOM_PIPELINE = "sudo-ai/zero123plus-pipeline"
ZERO123_PIPELINE_REVISION = os.environ.get("YATZAR_ZERO123_PIPELINE_REVISION", "983e66d28a3637ddd8e3e2fd8165cdff32230872")

DEFAULT_ZERO123_SEED: int = 42
DEFAULT_ZERO123_PROFILE: str = "balanced_baseline_v1"
MIN_ZERO123_GRID_COLS: int = 2
MIN_ZERO123_GRID_ROWS: int = 3
MIN_ZERO123_CELL_SIZE: int = 128

# CR2-011: Versioned Zero123++ parameter profiles for reproducible RTX 4060 8GB evaluation
ZERO123_PROFILES: Dict[str, Dict[str, Any]] = {
    "balanced_baseline_v1": {
        "profile_id": "balanced_baseline_v1",
        "version": "1.0.0",
        "num_inference_steps": 30,
        "guidance_scale": 4.0,
        "scheduler": "EulerAncestralDiscreteScheduler",
        "timestep_spacing": "trailing",
        "dtype": "float16",
        "target_input_size": 512,
        "is_baseline": True,
        "notes": "Preserved production baseline profile for 8GB VRAM (RTX 4060).",
    },
    "fast_draft_20": {
        "profile_id": "fast_draft_20",
        "version": "1.0.0",
        "num_inference_steps": 20,
        "guidance_scale": 3.5,
        "scheduler": "EulerAncestralDiscreteScheduler",
        "timestep_spacing": "trailing",
        "dtype": "float16",
        "target_input_size": 512,
        "is_baseline": False,
        "notes": "Faster screening configuration for multi-seed triage.",
    },
    "high_detail_50": {
        "profile_id": "high_detail_50",
        "version": "1.0.0",
        "num_inference_steps": 50,
        "guidance_scale": 4.0,
        "scheduler": "EulerAncestralDiscreteScheduler",
        "timestep_spacing": "trailing",
        "dtype": "float16",
        "target_input_size": 512,
        "is_baseline": False,
        "notes": "Higher step budget for fine silhouette/texture evaluation (no extra VRAM).",
    },
    "sharper_cfg_5": {
        "profile_id": "sharper_cfg_5",
        "version": "1.0.0",
        "num_inference_steps": 30,
        "guidance_scale": 5.0,
        "scheduler": "EulerAncestralDiscreteScheduler",
        "timestep_spacing": "trailing",
        "dtype": "float16",
        "target_input_size": 512,
        "is_baseline": False,
        "notes": "Moderately stronger classifier-free guidance (risk of over-saturation above 5.5).",
    },
}


def validate_zero123_seed(seed: Optional[int]) -> int:
    """Validates generation seed as a 32-bit unsigned integer (CR2-007)."""
    if seed is None:
        return DEFAULT_ZERO123_SEED
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError(f"Zero123++ seed must be an integer, got {type(seed).__name__}")
    if seed < 0 or seed > (2 ** 32 - 1):
        raise ValueError(f"Zero123++ seed {seed} out of valid range [0, 4294967295]")
    return int(seed)


def resolve_zero123_profile(
    profile_id: Optional[str] = None,
    num_inference_steps: Optional[int] = None,
    guidance_scale: Optional[float] = None,
) -> Dict[str, Any]:
    """Resolves a versioned Zero123++ profile without altering caller-specified overrides."""
    pid = (profile_id or DEFAULT_ZERO123_PROFILE).strip()
    if pid not in ZERO123_PROFILES:
        raise ValueError(f"Unknown Zero123++ profile '{pid}'. Available: {list(ZERO123_PROFILES.keys())}")
    prof = dict(ZERO123_PROFILES[pid])
    eff_steps = int(num_inference_steps) if num_inference_steps is not None else int(prof["num_inference_steps"])
    eff_cfg = float(guidance_scale) if guidance_scale is not None else float(prof["guidance_scale"])
    return {
        **prof,
        "effective_num_inference_steps": eff_steps,
        "effective_guidance_scale": eff_cfg,
    }


def validate_zero123_composite_grid(
    composite: Image.Image,
    expected_cols: int = MIN_ZERO123_GRID_COLS,
    expected_rows: int = MIN_ZERO123_GRID_ROWS,
    min_cell_size: int = MIN_ZERO123_CELL_SIZE,
) -> Dict[str, int]:
    """
    Strictly validates the 3x2 Zero123++ composite grid geometry before cell extraction (CR2-008).
    Prevents silent cropping of truncated, unevenly sized, or non-grid diffusion outputs.
    """
    if composite is None or not hasattr(composite, "size"):
        raise ValueError("Zero123++ returned empty or invalid composite image")
    grid_w, grid_h = composite.size
    if grid_w <= 0 or grid_h <= 0:
        raise ValueError(f"Invalid Zero123++ composite dimensions: {grid_w}x{grid_h}")
    if (grid_w % expected_cols) != 0 or (grid_h % expected_rows) != 0:
        raise ValueError(
            f"Zero123++ composite dimensions {grid_w}x{grid_h} are not evenly divisible by {expected_cols}x{expected_rows} grid"
        )
    w_step = grid_w // expected_cols
    h_step = grid_h // expected_rows
    if w_step < min_cell_size or h_step < min_cell_size:
        raise ValueError(
            f"Zero123++ cell dimensions {w_step}x{h_step} below minimum {min_cell_size}x{min_cell_size}"
        )
    if abs(w_step - h_step) > max(2, int(0.05 * max(w_step, h_step))):
        raise ValueError(
            f"Zero123++ cell aspect mismatch: {w_step}x{h_step} is not square"
        )
    return {
        "grid_width": int(grid_w),
        "grid_height": int(grid_h),
        "cell_width": int(w_step),
        "cell_height": int(h_step),
        "cols": int(expected_cols),
        "rows": int(expected_rows),
        "expected_views": int(expected_cols * expected_rows),
    }


def evaluate_generated_view_cell(
    cell_rgba: Image.Image,
    cell_rgb: Image.Image,
    view_spec: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Deterministic, non-GPU quality gate for a single Zero123++ segmented view tile (CR2-010).
    Measures foreground mask occupancy, boundary clipping, pixel contrast/variance,
    and segmentation integrity without mutating pixels.
    """
    rgba = cell_rgba.convert("RGBA") if cell_rgba.mode != "RGBA" else cell_rgba
    rgb = cell_rgb.convert("RGB") if cell_rgb.mode != "RGB" else cell_rgb
    if rgb.size != rgba.size:
        rgb = rgb.resize(rgba.size, Image.Resampling.BILINEAR)
    alpha = np.asarray(rgba, dtype=np.uint8)[:, :, 3]
    fg_mask = alpha > 24
    fg_occ = float(np.mean(fg_mask))

    # Boundary clipping ratio along the 1px outer frame
    border = np.concatenate([fg_mask[0, :], fg_mask[-1, :], fg_mask[:, 0], fg_mask[:, -1]])
    border_clip = float(np.mean(border))

    # Foreground pixel intensity variance to detect flat blank/hallucinated whiteout tiles
    gray = np.asarray(rgb.convert("L"), dtype=np.float32)
    fg_std = float(np.std(gray[fg_mask])) if np.any(fg_mask) else 0.0
    full_std = float(np.std(gray))

    ys, xs = np.where(fg_mask)
    if len(xs) > 0 and len(ys) > 0:
        bbox_area_ratio = float(((xs.max() - xs.min() + 1) * (ys.max() - ys.min() + 1)) / float(max(1, alpha.size)))
    else:
        bbox_area_ratio = 0.0

    flags: List[str] = []
    status = "ACCEPTED"
    reason = "Foreground segmentation, occupancy, and contrast passed deterministic checks."

    if fg_occ < 0.025 or len(xs) < 16:
        status = "REJECTED"
        flags.append("empty_or_vanished_foreground")
        reason = f"Generated view contains insufficient foreground subject ({fg_occ:.3f} coverage)."
    elif full_std < 4.0 or fg_std < 3.5:
        status = "REJECTED"
        flags.append("blank_or_low_contrast_generation")
        reason = f"Generated view lacks surface detail/contrast (std={fg_std:.2f})."
    elif fg_occ > 0.92 and border_clip > 0.70:
        status = "REJECTED"
        flags.append("segmentation_failed_opaque_canvas")
        reason = f"Foreground mask failed to isolate object from background ({fg_occ:.2f} occupancy, {border_clip:.2f} edge contact)."
    elif border_clip > 0.30 or fg_occ > 0.85 or fg_occ < 0.05:
        status = "UNCERTAIN"
        if border_clip > 0.30:
            flags.append("boundary_clipping_detected")
        if fg_occ < 0.05:
            flags.append("small_foreground_footprint")
        if fg_occ > 0.85:
            flags.append("tight_or_overfilled_mask")
        reason = f"Generated view quality requires review (occupancy={fg_occ:.2f}, border_clip={border_clip:.2f})."

    return {
        "quality_gate_status": status,
        "quality_gate_reason": reason,
        "artifact_flags": flags,
        "quality_metrics": {
            "foreground_occupancy": round(fg_occ, 4),
            "border_clipping_ratio": round(border_clip, 4),
            "foreground_std": round(fg_std, 2),
            "full_frame_std": round(full_std, 2),
            "bbox_area_ratio": round(bbox_area_ratio, 4),
        },
        "view_label": (view_spec or {}).get("name"),
    }


def _import_lifecycle_helpers():
    try:
        from services.gpu_resource_manager import get_gpu_resource_manager
        from services.pixal3d_adapter import unload_pixal3d_pipeline, is_pixal3d_pipeline_resident
        from services.dinov2_service import offload_dinov2_to_cpu
        from services.memory_diagnostics import (
            InsufficientMemoryError,
            assert_memory_preflight,
            log_memory_snapshot,
            collect_emergency_memory_snapshot,
        )
    except ImportError:
        from backend.services.gpu_resource_manager import get_gpu_resource_manager
        from backend.services.pixal3d_adapter import unload_pixal3d_pipeline, is_pixal3d_pipeline_resident
        from backend.services.dinov2_service import offload_dinov2_to_cpu
        from backend.services.memory_diagnostics import (
            InsufficientMemoryError,
            assert_memory_preflight,
            log_memory_snapshot,
            collect_emergency_memory_snapshot,
        )
    return (
        get_gpu_resource_manager(),
        unload_pixal3d_pipeline,
        is_pixal3d_pipeline_resident,
        offload_dinov2_to_cpu,
        InsufficientMemoryError,
        assert_memory_preflight,
        log_memory_snapshot,
        collect_emergency_memory_snapshot,
    )


def _import_url_and_net_helpers():
    try:
        from services.url_utils import build_asset_url, resolve_approved_image_path
        from services.network_security import safe_http_get_bytes
    except ImportError:
        from backend.services.url_utils import build_asset_url, resolve_approved_image_path
        from backend.services.network_security import safe_http_get_bytes
    return build_asset_url, resolve_approved_image_path, safe_http_get_bytes


def _release_pipeline_references(pipe: Any) -> None:
    """
    Releases references inside a partially or fully initialized DiffusionPipeline
    WITHOUT calling .to('cpu'), avoiding extra host commit allocations during OOM recovery.
    """
    if pipe is None:
        return
    try:
        for attr in ("unet", "vae", "text_encoder", "vision_encoder", "tokenizer", "scheduler", "feature_extractor_clip", "feature_extractor_vae"):
            if hasattr(pipe, attr):
                try:
                    setattr(pipe, attr, None)
                except Exception:
                    pass
        if hasattr(pipe, "_internal_dict") and isinstance(pipe._internal_dict, dict):
            pipe._internal_dict.clear()
    except Exception:
        pass


class ImageGenerationService:
    _instance = None

    @classmethod
    def get_instance(cls):
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def __init__(self):
        self.device = "cuda" if torch.cuda.is_available() else "cpu"
        self._rembg_session = None

    def _get_rembg(self):
        if self._rembg_session is None:
            import rembg
            self._rembg_session = rembg.new_session("u2net", providers=["CPUExecutionProvider"])
        return self._rembg_session

    def check_availability(self) -> Dict[str, Any]:
        """
        Audits installed novel view synthesis & generative model backends dynamically.
        """
        hf_cache_dir = (
            os.environ.get("HF_HUB_CACHE")
            or (str(Path(os.environ["HF_HOME"]) / "hub") if os.environ.get("HF_HOME") else "")
            or str(Path.home() / ".cache" / "huggingface" / "hub")
        )
        cached_z123 = Path(hf_cache_dir) / "models--sudo-ai--zero123plus-v1.1"
        status = {
            "hunyuan": {
                "installed": False,
                "available": False,
                "model_id": "Tencent/HunyuanImage",
                "reason": "Model weights not installed in configured Hugging Face cache."
            },
            "zero123plus": {
                "installed": True,
                "available": torch.cuda.is_available(),
                "model_id": ZERO123_MODEL_ID,
                "revision": ZERO123_MODEL_REVISION,
                "custom_pipeline": ZERO123_CUSTOM_PIPELINE,
                "custom_revision": ZERO123_PIPELINE_REVISION,
                "cached_locally": cached_z123.exists(),
                "device": self.device
            }
        }
        return status

    def _preprocess_reference_with_audit(
        self,
        input_image: Union[str, Path, Image.Image],
        target_size: int = 512,
        save_dir: Optional[Path] = None,
        session_id: Optional[str] = None,
    ) -> tuple[Image.Image, Dict[str, Any]]:
        """
        Extracts foreground product, strips detached overlay words/watermarks/fragments,
        tight-crops & centers on white canvas with 10% safety margin, and optionally saves
        Before/After cleanup comparison images for UI verification.
        """
        build_asset_url, resolve_approved_image_path, safe_http_get_bytes = _import_url_and_net_helpers()

        if isinstance(input_image, str) and input_image.startswith("data:"):
            from services.image_ingestion import decode_base64_image_data_url, validate_image_bytes_bounded
            raw, _ = decode_base64_image_data_url(input_image)
            pil_img, _ = validate_image_bytes_bounded(raw, min_dim=32, preserve_alpha=True)
        elif isinstance(input_image, str) and (input_image.startswith("http://") or input_image.startswith("https://")):
            local_mapped = resolve_approved_image_path(input_image)
            if local_mapped is not None:
                pil_img = Image.open(str(local_mapped)).convert("RGBA")
            else:
                from services.image_ingestion import validate_image_bytes_bounded
                raw_bytes, _, _ = safe_http_get_bytes(
                    input_image,
                    headers={"User-Agent": "YatzarManageAI/1.0 (Zero123++ Preprocess)"},
                    timeout=(3.0, 15.0),
                    allow_localhost=True,
                )
                pil_img, _ = validate_image_bytes_bounded(raw_bytes, min_dim=32, preserve_alpha=True)
        elif isinstance(input_image, (str, Path)):
            pil_img = Image.open(str(input_image)).convert("RGBA")
        elif isinstance(input_image, Image.Image):
            pil_img = input_image.convert("RGBA")
        else:
            raise ValueError(f"Unsupported image input type: {type(input_image)}")

        original_size = [int(pil_img.width), int(pil_img.height)]
        if save_dir is not None:
            save_dir.mkdir(parents=True, exist_ok=True)
            pil_img.save(save_dir / "input_before_cleanup.png", format="PNG")

        # Background removal if opaque
        alpha_arr = np.array(pil_img.getchannel(3))
        segmented_by_rembg = False
        if np.all(alpha_arr >= 254):
            import rembg
            pil_img = rembg.remove(pil_img.convert("RGB"), session=self._get_rembg()).convert("RGBA")
            segmented_by_rembg = True

        # Strip detached description text rows, watermarks, and stray fragments
        try:
            from services.image_preparation_service import sanitize_foreground_rgba_artifacts
        except ImportError:
            from backend.services.image_preparation_service import sanitize_foreground_rgba_artifacts
        pil_img, sanitize_stats = sanitize_foreground_rgba_artifacts(pil_img)
        if sanitize_stats.get("removed_count", 0) > 0:
            logger.info(
                f"[NVS SANITIZER] Stripped overlay text/fragments for Zero123++: {sanitize_stats.get('notes')}"
            )

        # Fine tight bounding box of cleaned product foreground
        alpha_np = np.array(pil_img.getchannel(3))
        coords = np.argwhere(alpha_np > 10)
        crop_bbox = [0, 0, int(pil_img.width), int(pil_img.height)]
        if len(coords) > 0:
            y0, x0 = coords.min(axis=0)
            y1, x1 = coords.max(axis=0)
            crop_bbox = [int(x0), int(y0), int(x1) + 1, int(y1) + 1]
            cropped = pil_img.crop(tuple(crop_bbox))
        else:
            cropped = pil_img

        # Scale with 10% padding
        margin = int(target_size * 0.1)
        avail = target_size - 2 * margin
        w, h = cropped.size
        scale = min(avail / max(1, w), avail / max(1, h))
        new_w, new_h = max(1, int(w * scale)), max(1, int(h * scale))
        resized = cropped.resize((new_w, new_h), Image.Resampling.LANCZOS)

        paste_x = (target_size - new_w) // 2
        paste_y = (target_size - new_h) // 2

        rgba_canvas = Image.new("RGBA", (target_size, target_size), (0, 0, 0, 0))
        rgba_canvas.paste(resized, (paste_x, paste_y), mask=resized.getchannel(3))

        canvas = Image.new("RGBA", (target_size, target_size), (255, 255, 255, 255))
        canvas.paste(resized, (paste_x, paste_y), mask=resized.getchannel(3))
        cond_rgb = canvas.convert("RGB")

        cleanup_preview: Dict[str, Any] = {
            "stage": "Zero123++ Input Cleanup",
            "original_size": original_size,
            "cleaned_size": [int(target_size), int(target_size)],
            "crop_bbox": crop_bbox,
            "segmented_by_rembg": segmented_by_rembg,
            "sanitization": sanitize_stats,
        }
        if save_dir is not None and session_id:
            cond_rgb.save(save_dir / "input_after_cleanup.png", format="PNG")
            rgba_canvas.save(save_dir / "input_after_cleanup_rgba.png", format="PNG")
            before_canon = f"/cache/generated_views/{session_id}/input_before_cleanup.png"
            after_canon = f"/cache/generated_views/{session_id}/input_after_cleanup.png"
            after_rgba_canon = f"/cache/generated_views/{session_id}/input_after_cleanup_rgba.png"
            cleanup_preview.update({
                "before_canonical_url": before_canon,
                "before_url": build_asset_url(before_canon),
                "after_canonical_url": after_canon,
                "after_url": build_asset_url(after_canon),
                "after_rgba_canonical_url": after_rgba_canon,
                "after_rgba_url": build_asset_url(after_rgba_canon),
            })

        return cond_rgb, cleanup_preview

    def preprocess_reference_image(self, input_image: Union[str, Path, Image.Image], target_size: int = 512) -> Image.Image:
        """
        Extracts foreground product, sanitizes text/fragments, and centers on white canvas with 10% safety margin.
        """
        cond_rgb, _ = self._preprocess_reference_with_audit(input_image, target_size=target_size)
        return cond_rgb

    def _load_zero123_pipeline(self, local_only: Optional[bool] = None):
        """
        Loads sudo-ai/zero123plus-v1.1 FP16 pipeline using local cache first
        with controlled online fallback if local snapshot is absent.
        Updates `torch_dtype` -> `dtype` when supported by installed Diffusers.
        """
        from diffusers import DiffusionPipeline

        def _call_from_pretrained(is_local_only: bool):
            kwargs = {
                "custom_pipeline": ZERO123_CUSTOM_PIPELINE,
                "custom_revision": ZERO123_PIPELINE_REVISION,
                "revision": ZERO123_MODEL_REVISION,
                "trust_remote_code": True,
                "local_files_only": is_local_only,
            }
            try:
                return DiffusionPipeline.from_pretrained(
                    ZERO123_MODEL_ID,
                    dtype=torch.float16,
                    **kwargs,
                )
            except TypeError:
                return DiffusionPipeline.from_pretrained(
                    ZERO123_MODEL_ID,
                    torch_dtype=torch.float16,
                    **kwargs,
                )

        if local_only is True:
            return _call_from_pretrained(True)
        if local_only is False:
            return _call_from_pretrained(False)

        try:
            logger.info("[NVS GENERATION] Attempting local-cache-first load for Zero123++...")
            return _call_from_pretrained(True)
        except (OSError, FileNotFoundError, ValueError) as cache_err:
            logger.warning(
                f"[NVS GENERATION] Local Zero123++ cache miss/incomplete ({cache_err}); falling back to HuggingFace online fetch..."
            )
            return _call_from_pretrained(False)

    def _release_cuda_and_gc(self) -> None:
        try:
            gc.collect()
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
                if hasattr(torch.cuda, "ipc_collect"):
                    torch.cuda.ipc_collect()
        except Exception:
            pass

    def _ensure_no_active_pixal3d(self) -> None:
        try:
            try:
                from services.job_manager import ReconstructionQueueManager
            except ImportError:
                from backend.services.job_manager import ReconstructionQueueManager
            qm = getattr(ReconstructionQueueManager, "_instance", None)
            if qm is not None and getattr(qm, "_active_job", None) is not None:
                active = qm._active_job
                raise RuntimeError(
                    f"Cannot unload Pixal3D while reconstruction job {getattr(active, 'job_id', '')} is active."
                )
        except RuntimeError:
            raise
        except Exception:
            pass

    def synthesize_views(
        self,
        image_input: Union[str, Path, Image.Image],
        product_id: str = "PROD-GEN",
        num_inference_steps: Optional[int] = None,
        guidance_scale: Optional[float] = None,
        seed: Optional[int] = None,
        profile_id: Optional[str] = None,
        progress_callback: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """
        Executes Zero123++ to generate 6 canonical multi-view product angles.
        CR2-007..011: Supports explicit seed + versioned profile metadata, validates
        3x2 composite geometry before slicing, preserves intended vs verified viewpoint
        provenance, and applies deterministic non-GPU cell quality gating.
        """
        eff_seed = validate_zero123_seed(seed)
        profile = resolve_zero123_profile(
            profile_id=profile_id,
            num_inference_steps=num_inference_steps,
            guidance_scale=guidance_scale,
        )
        eff_steps = int(profile["effective_num_inference_steps"])
        eff_cfg = float(profile["effective_guidance_scale"])

        (
            gpu_mgr,
            unload_pixal3d_pipeline,
            is_pixal3d_pipeline_resident,
            offload_dinov2_to_cpu,
            InsufficientMemoryError,
            assert_memory_preflight,
            log_memory_snapshot,
            collect_emergency_memory_snapshot,
        ) = _import_lifecycle_helpers()
        build_asset_url, _, _ = _import_url_and_net_helpers()

        # Phase 4B: Enforce preprocessing admission BEFORE expensive rembg/decode work
        pre_snap = log_memory_snapshot("zero123plus.before_preprocess", logger)
        assert_memory_preflight("preprocessing", snapshot=pre_snap, require_gpu=False)

        t0 = time.perf_counter()
        session_id = f"{product_id}_{int(time.time() * 1000)}"
        out_dir = GENERATED_CACHE_DIR / session_id
        out_dir.mkdir(parents=True, exist_ok=True)

        logger.info(f"[NVS GENERATION] Preprocessing reference image for {product_id}...")
        cond_rgb, cleanup_preview = self._preprocess_reference_with_audit(
            image_input, save_dir=out_dir, session_id=session_id
        )
        cond_path = out_dir / "input_reference.png"
        cond_rgb.save(cond_path)

        from diffusers import EulerAncestralDiscreteScheduler

        memory_trace: Dict[str, Any] = {"before_preprocess": pre_snap}
        composite = None

        lease_owner = f"zero123plus.{session_id}"
        with gpu_mgr.lease(owner_id=lease_owner, workload="zero123plus"):
            pipeline = None
            gen = None
            try:
                # 1. Safe model lifecycle handoff: unload Pixal3D & offload DINOv2 off CUDA
                memory_trace["before_unload"] = log_memory_snapshot("zero123plus.before_unload", logger)
                self._ensure_no_active_pixal3d()

                if is_pixal3d_pipeline_resident():
                    logger.info("[NVS LIFECYCLE] Unloading resident Pixal3D pipeline before Zero123++...")
                unload_pixal3d_pipeline()
                offload_dinov2_to_cpu()
                self._release_cuda_and_gc()

                memory_trace["after_unload"] = log_memory_snapshot("zero123plus.after_unload", logger)

                # CR1-060: Reset PyTorch peak counter at the start of Zero123++ execution window
                if torch.cuda.is_available():
                    try:
                        torch.cuda.reset_peak_memory_stats()
                    except Exception:
                        pass

                # 2. Memory Preflight Check BEFORE loading ~3.58 GiB Zero123++ weights
                memory_trace["before_load"] = memory_trace["after_unload"]
                assert_memory_preflight(
                    "zero123plus",
                    snapshot=memory_trace["after_unload"],
                    require_gpu=("cuda" in str(self.device)),
                )

                # 3. Local-cache-first FP16 load + CUDA transfer + VAE slicing
                # Note: attention_slicing is intentionally NOT enabled because
                # Zero123PlusPipeline.prepare() wraps attn1 with ReferenceOnlyAttnProc,
                # which SlicedAttnProcessor overwrites if called after prepare().
                logger.info("[NVS GENERATION] Loading Zero123++ diffusion pipeline (FP16)...")
                if progress_callback:
                    progress_callback("Loading Zero123++ Weights (FP16)", 0.22)
                pipeline = self._load_zero123_pipeline()
                pipeline.scheduler = EulerAncestralDiscreteScheduler.from_config(
                    pipeline.scheduler.config, timestep_spacing="trailing"
                )
                pipeline.to(self.device)
                if hasattr(pipeline, "vae") and pipeline.vae is not None and hasattr(pipeline.vae, "enable_slicing"):
                    pipeline.vae.enable_slicing()

                memory_trace["after_load"] = log_memory_snapshot("zero123plus.after_load", logger)
                memory_trace["before_inference"] = memory_trace["after_load"]

                logger.info(
                    f"[NVS GENERATION] Running multi-view diffusion (profile={profile['profile_id']}, "
                    f"steps={eff_steps}, cfg={eff_cfg}, seed={eff_seed})..."
                )
                if progress_callback:
                    progress_callback(f"Running Zero123++ Multi-View Diffusion ({eff_steps} steps)", 0.45)
                gen = torch.Generator(device=self.device).manual_seed(eff_seed)
                composite = pipeline(
                    cond_rgb,
                    num_inference_steps=eff_steps,
                    guidance_scale=eff_cfg,
                    generator=gen
                ).images[0]

                composite_path = out_dir / "zero123plus_composite.png"
                composite.save(composite_path)
            except Exception as exc:
                try:
                    memory_trace["at_failure"] = collect_emergency_memory_snapshot("zero123plus.at_failure")
                    logger.error(f"[NVS FAILURE][{type(exc).__name__}] Error={exc}")
                except Exception:
                    pass
                if isinstance(exc, InsufficientMemoryError):
                    raise
                if isinstance(exc, (torch.OutOfMemoryError, MemoryError)) or "out of memory" in str(exc).lower():
                    setattr(exc, "memory_telemetry", memory_trace)
                raise
            finally:
                # Exception-safe cleanup: drop references without .to('cpu') under commit exhaustion
                # Best-effort: cleanup errors MUST NEVER mask the original failure.
                try:
                    _release_pipeline_references(pipeline)
                except Exception as cleanup_err:
                    logger.warning(f"[NVS CLEANUP] Non-fatal pipeline reference release warning: {cleanup_err}")
                pipeline = None
                gen = None
                try:
                    self._release_cuda_and_gc()
                except Exception as gc_err:
                    logger.warning(f"[NVS CLEANUP] Non-fatal GC/CUDA cleanup warning: {gc_err}")
                try:
                    memory_trace["after_cleanup"] = collect_emergency_memory_snapshot("zero123plus.after_cleanup")
                except Exception:
                    pass

        # CR2-008: Validate 3x2 composite grid geometry cleanly before slicing while preserving composite image
        grid_info = validate_zero123_composite_grid(composite)
        w_step = grid_info["cell_width"]
        h_step = grid_info["cell_height"]

        view_specs = [
            {"row": 0, "col": 0, "azim": 30.0, "elev": 20.0, "name": "front_30", "label": "Front / 30° Right"},
            {"row": 0, "col": 1, "azim": 90.0, "elev": -10.0, "name": "right_90", "label": "Right Profile (90°)"},
            {"row": 1, "col": 0, "azim": 150.0, "elev": 20.0, "name": "rear_150", "label": "Rear / 150° Right"},
            {"row": 1, "col": 1, "azim": 210.0, "elev": -10.0, "name": "back_210", "label": "Back / 210° Left"},
            {"row": 2, "col": 0, "azim": 270.0, "elev": 20.0, "name": "left_270", "label": "Left Profile (270°)"},
            {"row": 2, "col": 1, "azim": 330.0, "elev": -10.0, "name": "front_330", "label": "Front / 330° Left"},
        ]
        if len(view_specs) != grid_info["expected_views"]:
            raise ValueError(
                f"Expected {grid_info['expected_views']} views in Zero123++ schedule, got {len(view_specs)}"
            )

        generated_views = []
        import rembg
        rembg_session = self._get_rembg()
        gate_counts = {"ACCEPTED": 0, "UNCERTAIN": 0, "REJECTED": 0}

        for idx, spec in enumerate(view_specs):
            x0 = spec["col"] * w_step
            y0 = spec["row"] * h_step
            x1 = x0 + w_step
            y1 = y0 + h_step
            cell = composite.crop((x0, y0, x1, y1))

            # Segment foreground with rembg
            cell_rgba = rembg.remove(cell, session=rembg_session)
            gate = evaluate_generated_view_cell(cell_rgba, cell, view_spec=spec)
            q_status = gate["quality_gate_status"]
            gate_counts[q_status] = gate_counts.get(q_status, 0) + 1

            filename = f"view{idx:02d}_{spec['name']}.png"
            filepath = out_dir / filename
            cell_rgba.save(filepath, format="PNG")

            url = build_asset_url(f"/cache/generated_views/{session_id}/{filename}")
            intended_vp = spec["name"].upper()
            # CR2-009: Preserve synthetic schedule semantics; NEVER stamp verified_viewpoint on AI-generated views
            # or allow them to bypass Q1 real-photo reconstruction eligibility checks.
            generated_views.append({
                "id": f"gen-{session_id}-{idx}",
                "url": url,
                "canonical_url": f"/cache/generated_views/{session_id}/{filename}",
                "local_path": str(filepath),
                "angle": spec["label"],
                "viewpoint": spec["name"],
                "intended_viewpoint": intended_vp,
                "generated_viewpoint": intended_vp,
                "verified_viewpoint": None,
                "viewpoint_verified": False,
                "viewpoint_source": "zero123plus_synthetic_schedule",
                "pose_source": "zero123pp_canonical",
                "intended_azimuth": spec["azim"],
                "intended_elevation": spec["elev"],
                "azimuth": spec["azim"],
                "elevation": spec["elev"],
                "azimuth_deg": spec["azim"],
                "elevation_deg": spec["elev"],
                "is_generated": True,
                "requires_synthetic_opt_in": True,
                "reconstruction_eligible": False,
                "reconstruction_eligibility_reason": "AI-generated Zero123++ view requires explicit synthetic multi-view opt-in (allow_generated_views=True) and is excluded from real-photo Q1 promotion.",
                "source": "AI_GENERATED_NVS",
                "model": ZERO123_MODEL_ID,
                "seed": eff_seed,
                "profile_id": profile["profile_id"],
                "status": "GENERATED",
                "selected": q_status == "ACCEPTED",
                "quality_gate_status": q_status,
                "quality_gate_reason": gate["quality_gate_reason"],
                "quality_metrics": gate["quality_metrics"],
                "artifact_flags": gate["artifact_flags"],
            })

        dur = round(time.perf_counter() - t0, 2)
        quality_summary = {
            "accepted_count": gate_counts["ACCEPTED"],
            "uncertain_count": gate_counts["UNCERTAIN"],
            "rejected_count": gate_counts["REJECTED"],
            "usable_for_multiview": (gate_counts["ACCEPTED"] + gate_counts["UNCERTAIN"]) >= 2,
        }
        manifest_path = out_dir / "generation_manifest.json"
        try:
            manifest_path.write_text(
                json.dumps(
                    {
                        "product_id": product_id,
                        "session_id": session_id,
                        "seed": eff_seed,
                        "profile": profile,
                        "grid_validation": grid_info,
                        "quality_summary": quality_summary,
                        "cleanup_preview": cleanup_preview,
                        "composite_canonical_url": f"/cache/generated_views/{session_id}/zero123plus_composite.png",
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
        except Exception as man_err:
            logger.warning(f"[NVS MANIFEST] Non-fatal manifest write warning: {man_err}")

        logger.info(
            f"[NVS COMPLETE] Generated {len(generated_views)} viewpoints in {dur}s "
            f"(seed={eff_seed}, accepted={gate_counts['ACCEPTED']}, uncertain={gate_counts['UNCERTAIN']}, rejected={gate_counts['REJECTED']})"
        )

        return {
            "success": True,
            "product_id": product_id,
            "session_id": session_id,
            "seed": eff_seed,
            "profile_id": profile["profile_id"],
            "num_inference_steps": eff_steps,
            "guidance_scale": eff_cfg,
            "num_views": len(generated_views),
            "generation_time_sec": dur,
            "grid_validation": grid_info,
            "quality_summary": quality_summary,
            "cleanup_preview": cleanup_preview,
            "composite_url": build_asset_url(f"/cache/generated_views/{session_id}/zero123plus_composite.png"),
            "composite_canonical_url": f"/cache/generated_views/{session_id}/zero123plus_composite.png",
            "views": generated_views,
            "memory_telemetry": memory_trace,
        }
