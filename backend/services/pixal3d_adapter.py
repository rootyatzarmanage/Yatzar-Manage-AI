"""
Official TencentARC Pixal3D Production Integration Adapter for Yatzar.

Executes pixel-aligned 3D reconstruction using the verified official TencentARC/Pixal3D pipeline:
- 1536 HR Shape DiT Cascade (Multi-Scale Latents with DinoV3 conditioning)
- 1024 Neural Texture Model (Flow-Matching DiT on 1024 subgrid)
- Flexible Dual Grid (FDG) with 2048px PBR UV Texture Baking
- Low-VRAM CPU offload mode (<6 GB peak VRAM on 8 GB GPU)
- NAF fast subgrid attention
- Sparse coordinate projection conditioning
- Implicit GEMM flex_gemm submanifold sparse convolution
- In-place LayerNorm token chunking
- Canonical glTF transformation
"""

import os
import sys
import gc
import math
import time
import uuid
import logging
from pathlib import Path
from typing import Dict, Any, Optional, Union, Tuple, Callable

import torch
import numpy as np
from PIL import Image

logger = logging.getLogger("yatzar.pixal3d_adapter")

# CR2-014: Versioned Pixal3D single-view reconstruction profiles preserving current baseline
DEFAULT_PIXAL3D_SV_PROFILE = "baseline_1536"
PIXAL3D_SV_PROFILES: Dict[str, Dict[str, Any]] = {
    "baseline_1536": {
        "profile_id": "baseline_1536",
        "version": "1.0.0",
        "pipeline_type": "1536_cascade",
        "resolution": 1536,
        "max_num_tokens": 49152,
        "ss_sampler": {"steps": 12, "guidance_strength": 7.5, "guidance_rescale": 0.7, "rescale_t": 5.0},
        "shape_sampler": {"steps": 12, "guidance_strength": 7.5, "guidance_rescale": 0.5, "rescale_t": 3.0},
        "tex_sampler": {"steps": 12, "guidance_strength": 1.0, "guidance_rescale": 0.0, "rescale_t": 3.0},
        "decimation_target": 300000,
        "texture_size": 2048,
        "remesh": False,
        "low_vram": True,
        "is_baseline": True,
    },
    "cascade_1024": {
        "profile_id": "cascade_1024",
        "version": "1.0.0",
        "pipeline_type": "1024_cascade",
        "resolution": 1024,
        "max_num_tokens": 32768,
        "ss_sampler": {"steps": 12, "guidance_strength": 7.5, "guidance_rescale": 0.7, "rescale_t": 5.0},
        "shape_sampler": {"steps": 12, "guidance_strength": 7.5, "guidance_rescale": 0.5, "rescale_t": 3.0},
        "tex_sampler": {"steps": 12, "guidance_strength": 1.0, "guidance_rescale": 0.0, "rescale_t": 3.0},
        "decimation_target": 200000,
        "texture_size": 2048,
        "remesh": False,
        "low_vram": True,
        "is_baseline": False,
    },
    "detail_mesh_400k": {
        "profile_id": "detail_mesh_400k",
        "version": "1.0.0",
        "pipeline_type": "1536_cascade",
        "resolution": 1536,
        "max_num_tokens": 49152,
        "ss_sampler": {"steps": 12, "guidance_strength": 7.5, "guidance_rescale": 0.7, "rescale_t": 5.0},
        "shape_sampler": {"steps": 12, "guidance_strength": 7.5, "guidance_rescale": 0.5, "rescale_t": 3.0},
        "tex_sampler": {"steps": 12, "guidance_strength": 1.0, "guidance_rescale": 0.0, "rescale_t": 3.0},
        "decimation_target": 400000,
        "texture_size": 2048,
        "remesh": False,
        "low_vram": True,
        "is_baseline": False,
    },
}


def resolve_pixal3d_sv_profile(profile_id: Optional[str] = None) -> Dict[str, Any]:
    """Resolves a versioned Pixal3D single-view inference profile (CR2-014)."""
    pid = (profile_id or DEFAULT_PIXAL3D_SV_PROFILE).strip()
    if pid not in PIXAL3D_SV_PROFILES:
        raise ValueError(f"Unknown Pixal3D profile '{pid}'. Available: {list(PIXAL3D_SV_PROFILES.keys())}")
    return dict(PIXAL3D_SV_PROFILES[pid])


def prepare_pixal3d_input_image(pil_img: Image.Image) -> Tuple[Image.Image, Dict[str, Any]]:
    """
    Preserves valid pre-segmented RGBA foreground alpha masks without re-running rembg (CR2-012).
    Rejects corrupt/empty RGBA alpha channels explicitly instead of silently falling back or crashing.
    Converts fully opaque RGBA/RGB inputs to RGB so Pixal3D runs clean foreground segmentation.
    """
    has_transparency = pil_img.mode in ("RGBA", "LA") or (
        pil_img.mode == "P" and "transparency" in getattr(pil_img, "info", {})
    )
    if not has_transparency:
        return pil_img.convert("RGB"), {
            "alpha_preserved": False,
            "segmentation_mode": "rembg_required",
            "alpha_coverage": None,
        }

    rgba = pil_img.convert("RGBA")
    alpha = np.asarray(rgba, dtype=np.uint8)[:, :, 3]
    fg_strong = alpha > 204
    coverage = float(np.mean(fg_strong))

    # Fully opaque alpha channel (no segmentation mask embedded yet) -> segment via rembg
    if np.all(alpha >= 254):
        return rgba.convert("RGB"), {
            "alpha_preserved": False,
            "segmentation_mode": "rembg_opaque_rgba_input",
            "alpha_coverage": 1.0,
        }

    # Degenerate or empty alpha mask -> explicit failure instead of crashing np.min(bbox)
    if coverage < 0.005 or int(np.count_nonzero(fg_strong)) < 16:
        raise ValueError(
            f"Input RGBA image has an empty or insufficient foreground alpha mask (coverage={coverage:.4f})."
        )

    try:
        from services.image_preparation_service import sanitize_foreground_rgba_artifacts
    except ImportError:
        from backend.services.image_preparation_service import sanitize_foreground_rgba_artifacts

    rgba, sanitize_stats = sanitize_foreground_rgba_artifacts(rgba)
    if sanitize_stats.get("removed_count", 0) > 0:
        alpha = np.asarray(rgba, dtype=np.uint8)[:, :, 3]
        coverage = float(np.mean(alpha > 204))

    return rgba, {
        "alpha_preserved": True,
        "segmentation_mode": "precomputed_alpha_mask",
        "alpha_coverage": round(coverage, 4),
        "sanitization": sanitize_stats,
    }


def validate_moge_camera_params(camera_params: Any) -> Dict[str, float]:
    """
    Validates MoGe-2 camera estimation output for finiteness and plausible physical bounds (CR2-013).
    """
    if not isinstance(camera_params, dict):
        raise ValueError(f"MoGe-2 camera estimation returned invalid payload type: {type(camera_params).__name__}")

    for req_key in ("camera_angle_x", "distance"):
        if req_key not in camera_params or camera_params[req_key] is None:
            raise ValueError(f"MoGe-2 camera estimation missing required parameter '{req_key}'")

    angle_x = float(camera_params["camera_angle_x"])
    dist = float(camera_params["distance"])
    m_scale = float(camera_params.get("mesh_scale", 1.0))

    if not math.isfinite(angle_x) or angle_x < 0.08 or angle_x > 2.85:
        raise ValueError(
            f"MoGe-2 estimated invalid camera_angle_x={angle_x:.4f} rad (expected finite in [0.08, 2.85])."
        )
    if not math.isfinite(dist) or dist < 0.2 or dist > 25.0:
        raise ValueError(
            f"MoGe-2 estimated invalid camera distance={dist:.4f} (expected finite in [0.2, 25.0])."
        )
    if not math.isfinite(m_scale) or m_scale <= 0.01 or m_scale > 25.0:
        raise ValueError(
            f"MoGe-2 camera mesh_scale={m_scale} out of valid positive bounds."
        )

    return {
        "camera_angle_x": angle_x,
        "distance": dist,
        "mesh_scale": m_scale,
    }

# Configure workspace import paths without mutating process-wide CUDA/OpenCV env vars at import time (CR1-083)
WORKSPACE_DIR = Path(__file__).resolve().parent.parent.parent
STANDALONE_PIXAL3D_DIR = WORKSPACE_DIR / "standalone_pixal3d"
if str(WORKSPACE_DIR) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_DIR))
if str(STANDALONE_PIXAL3D_DIR) not in sys.path:
    sys.path.insert(0, str(STANDALONE_PIXAL3D_DIR))


def configure_pixal3d_runtime_env() -> Dict[str, Any]:
    """
    CR1-082 & CR1-083: Explicitly configures Pixal3D runtime environment variables
    during worker/pipeline initialization instead of mutating process globals on import.
    Never forces unsupported `expandable_segments:True` on Windows PyTorch builds.
    """
    os.environ.setdefault("OPENCV_IO_ENABLE_OPENEXR", "1")
    os.environ.setdefault("ATTN_BACKEND", "sdpa")
    os.environ.setdefault("FLEX_GEMM_AUTOTUNE_CACHE_PATH", str(STANDALONE_PIXAL3D_DIR / "autotune_cache.json"))
    os.environ.setdefault("FLEX_GEMM_AUTOTUNER_VERBOSE", "0")

    if os.name == "nt":
        for var_name in ("PYTORCH_CUDA_ALLOC_CONF", "PYTORCH_ALLOC_CONF"):
            cur_conf = os.environ.get(var_name, "")
            if cur_conf and "expandable_segments" in cur_conf:
                kept = [
                    tok.strip()
                    for tok in cur_conf.split(",")
                    if tok.strip() and not tok.strip().lower().startswith("expandable_segments")
                ]
                if kept:
                    os.environ[var_name] = ",".join(kept)
                else:
                    os.environ.pop(var_name, None)
    else:
        os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")

    return {
        "os_name": os.name,
        "pytorch_cuda_alloc_conf": os.environ.get("PYTORCH_CUDA_ALLOC_CONF"),
        "pytorch_alloc_conf": os.environ.get("PYTORCH_ALLOC_CONF"),
    }


# Lazy-imported dependencies
_pipeline_instance = None
_moge_model_instance = None


def get_pixal3d_pipeline(device: str = "cuda"):
    """
    Returns the resident Pixal3DImageTo3DPipeline configured in low-VRAM mode.
    Models reside in host memory and are streamed to GPU on-demand per stage.
    """
    global _pipeline_instance
    if _pipeline_instance is not None:
        return _pipeline_instance

    configure_pixal3d_runtime_env()
    logger.info("[PIXAL3D ADAPTER] Initializing official TencentARC/Pixal3D pipeline (Low-VRAM, 1536 HR Shape Cascade + 1024 Texture Model)...")
    from standalone_pixal3d.inference import init_pipeline, MODEL_PATH
    
    t0 = time.perf_counter()
    _pipeline_instance = init_pipeline(model_path=MODEL_PATH, device=device, low_vram=True)
    load_sec = round(time.perf_counter() - t0, 2)
    logger.info(f"[PIXAL3D ADAPTER] Pipeline loaded and resident in {load_sec}s")
    return _pipeline_instance


def is_pixal3d_pipeline_resident() -> bool:
    """Returns True when either Pixal3D pipeline or MoGe model singleton is loaded."""
    return (_pipeline_instance is not None) or (_moge_model_instance is not None)


def unload_pixal3d_pipeline():
    """
    Explicitly unloads the resident global Pixal3DImageTo3DPipeline,
    releasing all sub-model weights, feature extractors, and CUDA tensors
    to free maximum memory for downstream processing (e.g., CuMesh BVH decimation or Zero123++).
    """
    global _pipeline_instance, _moge_model_instance
    unloaded = False
    if _pipeline_instance is not None:
        unloaded = True
        logger.info("[PIXAL3D ADAPTER] Unloading resident global Pixal3D pipeline...")
        try:
            if hasattr(_pipeline_instance, 'models') and isinstance(_pipeline_instance.models, dict):
                for m_name, model in list(_pipeline_instance.models.items()):
                    try:
                        if hasattr(model, 'cpu'):
                            model.cpu()
                    except Exception:
                        pass
                _pipeline_instance.models.clear()
            for attr in ['image_cond_model_ss', 'image_cond_model_shape_512',
                         'image_cond_model_shape_1024', 'image_cond_model_tex_1024',
                         'sparse_structure_sampler', 'shape_slat_sampler', 'tex_slat_sampler']:
                cond_model = getattr(_pipeline_instance, attr, None)
                if cond_model is not None:
                    try:
                        if hasattr(cond_model, 'cpu'):
                            cond_model.cpu()
                    except Exception:
                        pass
                    try:
                        setattr(_pipeline_instance, attr, None)
                    except Exception:
                        pass
        except Exception as e:
            logger.warning(f"[PIXAL3D ADAPTER] Non-fatal error while detaching pipeline models: {e}")

        _pipeline_instance = None

    if _moge_model_instance is not None:
        unloaded = True
        try:
            if hasattr(_moge_model_instance, 'cpu'):
                _moge_model_instance.cpu()
        except Exception:
            pass
        _moge_model_instance = None

    if unloaded:
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
            if hasattr(torch.cuda, 'ipc_collect'):
                torch.cuda.ipc_collect()
        logger.info("[PIXAL3D ADAPTER] Global _pipeline_instance successfully released and CUDA cache cleared.")
    return unloaded


class Pixal3DProductionAdapter:
    """
    Production adapter executing official TencentARC Pixal3D 1536 cascade
    behind Yatzar's JobManager and ReconstructionService.
    """

    def __init__(self, device: str = "cuda:0"):
        self.device = device if torch.cuda.is_available() else "cpu"
        self.resolution = 1536
        self.pipeline_type = "1536_cascade"
        self.low_vram = True
        self.call_count = 0

    def reconstruct(
        self,
        image_input: Union[str, Path, Image.Image],
        output_glb_path: Union[str, Path],
        product_name: str = "Asset",
        seed: int = 42,
        profile_id: Optional[str] = None,
        progress_callback: Optional[Callable[[str, float], None]] = None
    ) -> Dict[str, Any]:
        """
        Executes end-to-end official Pixal3D 1536 cascade inference.
        """
        configure_pixal3d_runtime_env()
        profile = resolve_pixal3d_sv_profile(profile_id)
        # CR1-060: Reset PyTorch peak memory counter at the start of this job window
        if torch.cuda.is_available():
            try:
                torch.cuda.reset_peak_memory_stats()
            except Exception:
                pass

        import o_voxel
        import trimesh
        from standalone_pixal3d.inference import (
            load_moge_model,
            get_camera_params_wild_moge,
        )
        try:
            from services.mesh_quality import (
                extract_scene_mesh_with_transforms,
                analyze_mesh_topology,
                inspect_mesh_textures_and_pbr,
                inspect_mesh_orientation_and_normals,
            )
        except ImportError:
            from backend.services.mesh_quality import (
                extract_scene_mesh_with_transforms,
                analyze_mesh_topology,
                inspect_mesh_textures_and_pbr,
                inspect_mesh_orientation_and_normals,
            )

        t_start = time.perf_counter()
        self.call_count += 1
        output_glb_path = Path(output_glb_path).resolve()
        output_glb_path.parent.mkdir(parents=True, exist_ok=True)

        logger.info(
            f"[PIXAL3D ADAPTER] Starting {profile['profile_id']} ({profile['pipeline_type']}) "
            f"for '{product_name}' -> {output_glb_path.name}"
        )
        if progress_callback:
            progress_callback("Initializing Pixal3D Pipeline", 0.05)

        # 1. Load input image preserving valid precomputed RGBA masks (CR2-012)
        if isinstance(image_input, Image.Image):
            raw_pil_img = image_input
        elif isinstance(image_input, (str, Path)):
            raw_pil_img = Image.open(str(image_input))
        else:
            raise ValueError(f"Unsupported image_input type: {type(image_input)}")

        prepared_input_img, prep_meta = prepare_pixal3d_input_image(raw_pil_img)
        pipeline = get_pixal3d_pipeline(device="cuda" if "cuda" in self.device else "cpu")

        # 2. Foreground Segmentation / Image Preprocessing
        if progress_callback:
            progress_callback(
                "Using Precomputed Alpha Mask" if prep_meta["alpha_preserved"] else "Preprocessing Image & Segmenting Foreground",
                0.10,
            )
        logger.info(
            f"[PIXAL3D ADAPTER] Input preprocessing mode={prep_meta['segmentation_mode']} "
            f"(alpha_preserved={prep_meta['alpha_preserved']})"
        )
        image_preprocessed = pipeline.preprocess_image(prepared_input_img)
        try:
            from services.image_preparation_service import (
                sanitize_foreground_rgba_artifacts,
                tighten_rgba_square_frame,
                save_cleanup_preview_pair,
            )
        except ImportError:
            from backend.services.image_preparation_service import (
                sanitize_foreground_rgba_artifacts,
                tighten_rgba_square_frame,
                save_cleanup_preview_pair,
            )
        image_preprocessed, post_prep_sanitize = sanitize_foreground_rgba_artifacts(image_preprocessed)
        crop_bbox = [0, 0, int(image_preprocessed.width), int(image_preprocessed.height)]
        if post_prep_sanitize.get("removed_count", 0) > 0:
            logger.info(
                f"[PIXAL3D ADAPTER] Post-preprocess sanitizer removed overlay words/fragments: "
                f"{post_prep_sanitize.get('notes')}"
            )
            image_preprocessed, crop_bbox = tighten_rgba_square_frame(image_preprocessed, margin_ratio=0.08)

        pre_sanitize = prep_meta.get("sanitization") if isinstance(prep_meta.get("sanitization"), dict) else None
        effective_sanitize = post_prep_sanitize
        if pre_sanitize and pre_sanitize.get("removed_count", 0) > 0:
            effective_sanitize = {
                **post_prep_sanitize,
                "removed_count": int(post_prep_sanitize.get("removed_count", 0)) + int(pre_sanitize.get("removed_count", 0)),
                "removed_fragments": int(post_prep_sanitize.get("removed_fragments", 0)) + int(pre_sanitize.get("removed_fragments", 0)),
                "removed_word_components": int(post_prep_sanitize.get("removed_word_components", 0)) + int(pre_sanitize.get("removed_word_components", 0)),
                "notes": (
                    f"{pre_sanitize.get('notes', '')} {post_prep_sanitize.get('notes', '')}".strip()
                    if post_prep_sanitize.get("removed_count", 0) > 0
                    else pre_sanitize.get("notes", post_prep_sanitize.get("notes", ""))
                ),
            }

        cleanup_preview: Optional[Dict[str, Any]] = None
        try:
            cleanup_preview = save_cleanup_preview_pair(
                prefix=f"sv_{output_glb_path.stem}_{uuid.uuid4().hex[:6]}",
                before_img=raw_pil_img.convert("RGBA"),
                after_img=image_preprocessed,
                sanitization=effective_sanitize,
                crop_bbox=crop_bbox,
                stage="Pixal3D Single-View Input Cleanup",
                segmented_by_rembg=not bool(prep_meta.get("alpha_preserved", False)),
            )
        except Exception as cp_err:
            logger.warning(f"[PIXAL3D ADAPTER] Non-fatal cleanup preview write warning: {cp_err}")

        # Save temporary preprocessed image for MoGe camera estimation (CR2-013: deterministic finally cleanup)
        tmp_prep_path = output_glb_path.parent / f"_tmp_prep_{uuid.uuid4().hex[:8]}.png"
        moge_model = None
        try:
            image_preprocessed.save(tmp_prep_path)

            # 3. MoGe-2 Camera Estimation
            if progress_callback:
                progress_callback("Estimating Camera Intrinsics (MoGe-2)", 0.15)
            logger.info("[PIXAL3D ADAPTER] Estimating camera parameters with MoGe-2...")
            moge_device = "cuda" if torch.cuda.is_available() else "cpu"
            moge_model = load_moge_model(device=moge_device)
            raw_camera_params = get_camera_params_wild_moge(
                str(tmp_prep_path),
                moge_model,
                device=moge_device,
                mesh_scale=1.0,
                extend_pixel=0,
                image_resolution=512,
            )
            camera_params = validate_moge_camera_params(raw_camera_params)
        finally:
            try:
                if moge_model is not None and hasattr(moge_model, "cpu"):
                    moge_model.cpu()
            except Exception:
                pass
            moge_model = None
            if torch.cuda.is_available():
                try:
                    torch.cuda.empty_cache()
                except Exception:
                    pass
            try:
                if tmp_prep_path.exists():
                    tmp_prep_path.unlink()
            except Exception as tmp_err:
                logger.warning(f"[PIXAL3D ADAPTER] Non-fatal temp file cleanup warning: {tmp_err}")

        logger.info(
            f"[PIXAL3D ADAPTER] Camera validated (MoGe-2): angle_x={camera_params['camera_angle_x']:.4f}, "
            f"dist={camera_params['distance']:.4f}"
        )

        # 4. DiT Flow Matching Sampling (Stages 2, 3a, 3b, 4)
        if progress_callback:
            progress_callback(f"Executing Sparse Structure & Shape DiT Cascade ({profile['resolution']})", 0.30)
        logger.info(f"[PIXAL3D ADAPTER] Running DiT flow matching cascades ({profile['pipeline_type']})...")

        ss_sampler_override = dict(profile["ss_sampler"])
        shape_sampler_override = dict(profile["shape_sampler"])
        tex_sampler_override = dict(profile["tex_sampler"])

        torch.manual_seed(seed)
        mesh_list, (shape_slat, tex_slat, res) = pipeline.run(
            image_preprocessed,
            camera_params=camera_params,
            seed=seed,
            sparse_structure_sampler_params=ss_sampler_override,
            shape_slat_sampler_params=shape_sampler_override,
            tex_slat_sampler_params=tex_sampler_override,
            preprocess_image=False,
            return_latent=True,
            pipeline_type=profile["pipeline_type"],
            max_num_tokens=int(profile["max_num_tokens"]),
        )

        mesh = mesh_list[0]
        pbr_layout = pipeline.pbr_attr_layout
        vertices = mesh.vertices.float()
        faces = mesh.faces
        attrs_volume = mesh.attrs.float() if hasattr(mesh.attrs, 'float') else mesh.attrs
        coords = mesh.coords

        # CRITICAL VRAM RECLAMATION BEFORE CuMesh / to_glb:
        # CuMesh builds a BVH and simplifies triangles using native cudaMalloc allocations.
        # In low_vram mode, all models reside in host CPU memory, so we only need to delete
        # intermediate latent references and flush PyTorch's CUDA cache to make 100% of GPU VRAM
        # available for CuMesh. The global pipeline remains resident in host memory for subsequent queue jobs.
        del mesh_list, mesh, shape_slat, tex_slat
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
            if hasattr(torch.cuda, 'ipc_collect'):
                torch.cuda.ipc_collect()
        logger.info(f"[PIXAL3D ADAPTER] Memory reclaimed for CuMesh: allocated={torch.cuda.memory_allocated() / (1024**2):.1f}MB, reserved={torch.cuda.memory_reserved() / (1024**2):.1f}MB, resident_pipeline={_pipeline_instance is not None}")

        # 5. Mesh Postprocessing & GLB Export
        if progress_callback:
            progress_callback("Extracting Flexible Dual Grid Mesh & Baking 2048px PBR UVs", 0.85)
        logger.info(f"[PIXAL3D ADAPTER] Extracting GLB with Flexible Dual Grid (res={res}, target=300k faces)...")

        glb = o_voxel.postprocess.to_glb(
            vertices=vertices,
            faces=faces,
            attr_volume=attrs_volume,
            coords=coords,
            attr_layout=pbr_layout,
            grid_size=res,
            aabb=[[-0.5, -0.5, -0.5], [0.5, 0.5, 0.5]],
            decimation_target=int(profile["decimation_target"]),
            texture_size=int(profile["texture_size"]),
            remesh=bool(profile["remesh"]),
            verbose=True,
            use_tqdm=False,
        )

        # 6. Apply Official Pixal3D Canonical Orientation (+Y up glTF convention)
        rot = np.array([
            [-1,  0,  0,  0],
            [ 0,  0, -1,  0],
            [ 0, -1,  0,  0],
            [ 0,  0,  0,  1],
        ], dtype=np.float64)
        glb.apply_transform(rot)

        # 7. Serialize GLB
        glb.export(str(output_glb_path), extension_webp=True)

        if not output_glb_path.exists() or output_glb_path.stat().st_size == 0:
            raise RuntimeError(f"GLB export failed: output file {output_glb_path} does not exist or is 0 bytes")

        file_size_bytes = output_glb_path.stat().st_size
        elapsed_sec = round(time.perf_counter() - t_start, 2)
        logger.info(f"[PIXAL3D ADAPTER] GLB generated successfully: {file_size_bytes:,} bytes in {elapsed_sec}s")

        if progress_callback:
            progress_callback("Finalizing 3D Asset Telemetry", 0.98)

        # 8. Transform-Aware Scene Graph & Multi-Axis Mesh Audit (CR2-016, CR2-020, CR2-026, CR2-027)
        scene_or_mesh = trimesh.load(str(output_glb_path))
        loaded_mesh, scene_meta = extract_scene_mesh_with_transforms(scene_or_mesh)
        topo = analyze_mesh_topology(loaded_mesh)
        tex = inspect_mesh_textures_and_pbr(scene_or_mesh, combined_mesh=loaded_mesh)
        orient = inspect_mesh_orientation_and_normals(loaded_mesh)

        num_verts = int(topo["vertices"])
        num_faces = int(topo["faces"])
        is_watertight = bool(topo["is_watertight"])
        body_count = int(topo["geometric_components"])
        bounds = topo["bounds"] or [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]
        extents = topo["extents"] or [0.0, 0.0, 0.0]

        peak_vram_mb = round(torch.cuda.max_memory_allocated() / (1024 * 1024), 1) if torch.cuda.is_available() else 0.0

        return {
            "success": True,
            "local_path": str(output_glb_path),
            "model_filename": output_glb_path.name,
            "format": "glb",
            "file_size_bytes": file_size_bytes,
            "file_size_mb": round(file_size_bytes / (1024 * 1024), 2),
            "reconstruction_engine": "Pixal3D",
            "generation_time_sec": elapsed_sec,
            "generation_time_ms": int(elapsed_sec * 1000),
            "call_count": self.call_count,
            "preprocessing": prep_meta,
            "cleanup_preview": cleanup_preview,
            "cleanup_comparisons": [cleanup_preview] if cleanup_preview else [],
            "camera_estimation": {"source": "MoGe-2", "validated": True, **camera_params},
            "mesh_telemetry": {
                "vertices": num_verts,
                "triangles": num_faces,
                "is_watertight": is_watertight,
                "components": body_count,
                "raw_indexed_components": topo["raw_indexed_components"],
                "geometric_components": topo["geometric_components"],
                "largest_component_face_ratio": topo["largest_component_face_ratio"],
                "largest_component_area_ratio": topo["largest_component_area_ratio"],
                "extents": extents,
                "bounds": bounds,
                "scene_metadata": scene_meta,
                "texture_quality": tex,
                "orientation": orient,
            },
            "mesh_stats": {
                "vertices": num_verts,
                "faces": num_faces,
                "watertight": is_watertight,
                "components": body_count,
                "raw_indexed_components": topo["raw_indexed_components"],
                "geometric_components": topo["geometric_components"],
            },
            "telemetry": {
                "engine": "TencentARC/Pixal3D",
                "profile_id": profile["profile_id"],
                "profile_version": profile["version"],
                "seed": seed,
                "pipeline_architecture": "1536 HR Shape Cascade + 1024 Texture Model + 2048px PBR Texture Baking",
                "hr_shape_resolution": profile["resolution"],
                "texture_model_resolution": 1024,
                "pbr_texture_baking_resolution": profile["texture_size"],
                "resolution": profile["resolution"],
                "pipeline_type": profile["pipeline_type"],
                "low_vram": profile["low_vram"],
                "peak_vram_mb": peak_vram_mb,
                "peak_attribution_scope": "process_job_window" if torch.cuda.is_available() else "none",
                "device": self.device,
                "gpu_device": torch.cuda.get_device_name(0) if torch.cuda.is_available() else "CPU",
            }
        }
