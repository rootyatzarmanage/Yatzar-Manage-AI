"""
3D Reconstruction Service for Yatzar.
Primary Production Architecture:
- Official TencentARC Pixal3D (1536 HR Shape Cascade + 1024 Texture Model + 2048px PBR Texture Baking)
- Pixel-aligned back-projection conditioning with DinoV3
- Flow-Matching DiT sparse structure and multi-scale shape latents
- Flexible Dual Grid (FDG) 2048px PBR UV texture baking
- Low-VRAM CPU/GPU memory streaming architecture for 8 GB GPUs

Produces high-fidelity, CAD-grade 3D product meshes exported to binary GLTF (.glb).
"""

import os
import io
import time
import uuid
import hashlib
import logging
from pathlib import Path
from typing import Dict, Any, List, Optional, Union, Callable

from PIL import Image
import torch

try:
    from services.pixal3d_adapter import Pixal3DProductionAdapter
    from services.pixal3d_mv_worker import Pixal3DMVSequentialWorker
    from services.multiview_readiness import validate_multiview_set
    from services.url_utils import build_asset_url, sanitize_product_id, resolve_approved_image_path
    from services.network_security import safe_http_get_bytes
except ImportError:
    from backend.services.pixal3d_adapter import Pixal3DProductionAdapter
    from backend.services.pixal3d_mv_worker import Pixal3DMVSequentialWorker
    from backend.services.multiview_readiness import validate_multiview_set
    from backend.services.url_utils import build_asset_url, sanitize_product_id, resolve_approved_image_path
    from backend.services.network_security import safe_http_get_bytes

logger = logging.getLogger(__name__)

# Runtime output directory for generated 3D assets (ephemeral runtime outputs, NOT a cache)
MODELS_OUTPUT_DIR = Path(__file__).resolve().parent.parent / "cache" / "models"
MODELS_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
MODELS_CACHE_DIR = MODELS_OUTPUT_DIR  # Backward-compatible alias for existing imports


def compute_image_md5(image_input: Union[str, Path, bytes, Image.Image]) -> str:
    """Computes MD5 hash for image input to provide diagnostic verification fingerprint."""
    try:
        if isinstance(image_input, bytes):
            return hashlib.md5(image_input).hexdigest()
        elif isinstance(image_input, Image.Image):
            buf = io.BytesIO()
            image_input.save(buf, format="PNG")
            return hashlib.md5(buf.getvalue()).hexdigest()
        elif isinstance(image_input, (str, Path)):
            s = str(image_input)
            if os.path.exists(s):
                with open(s, "rb") as f:
                    return hashlib.md5(f.read()).hexdigest()
            return hashlib.md5(s.encode("utf-8")).hexdigest()
        return hashlib.md5(str(image_input).encode("utf-8")).hexdigest()
    except Exception:
        return hashlib.md5(str(time.time()).encode("utf-8")).hexdigest()


class Pixal3DEngine:
    """
    Production Pixal3D Reconstruction Engine (TencentARC/Pixal3D).
    Direct wrapper around Pixal3DProductionAdapter for official 1536 cascade inference.
    """

    def __init__(self, device: Optional[str] = None):
        if device is None:
            self.device = "cuda:0" if torch.cuda.is_available() else "cpu"
        else:
            self.device = device

        self.model_name = "TencentARC/Pixal3D"
        self.adapter = Pixal3DProductionAdapter(device=self.device)
        self.call_count = 0
        self.is_resident = True
        logger.info(f"[PIXAL3D ENGINE] Initialized official TencentARC Pixal3D engine on {self.device}")

    def reconstruct_from_image(
        self,
        image_input: Union[str, Path, bytes, Image.Image],
        output_glb_path: Union[str, Path],
        product_name: str = "Asset",
        progress_callback: Optional[Callable[[str, float], None]] = None
    ) -> Dict[str, Any]:
        """
        Executes official TencentARC Pixal3D 1536 cascade reconstruction.
        """
        self.call_count += 1
        output_path = Path(output_glb_path)

        # Resolve image input WITHOUT destroying existing RGBA foreground alpha masks (CR2-012)
        if isinstance(image_input, bytes):
            pil_img = Image.open(io.BytesIO(image_input))
        elif isinstance(image_input, str) and image_input.startswith("data:image"):
            import base64
            _, b64_data = image_input.split(",", 1)
            raw = base64.b64decode(b64_data)
            pil_img = Image.open(io.BytesIO(raw))
        elif isinstance(image_input, str) and (image_input.startswith("http://") or image_input.startswith("https://")):
            local_mapped = resolve_approved_image_path(image_input)
            if local_mapped is not None:
                pil_img = Image.open(str(local_mapped))
            else:
                raw, _, _ = safe_http_get_bytes(
                    image_input,
                    headers={"User-Agent": "YatzarManageAI/1.0 (Pixal3D)"},
                    timeout=(3.0, 15.0),
                    allow_localhost=True,
                )
                pil_img = Image.open(io.BytesIO(raw))
        elif isinstance(image_input, (str, Path)):
            pil_img = Image.open(str(image_input))
        elif isinstance(image_input, Image.Image):
            pil_img = image_input
        else:
            raise ValueError(f"Unsupported image input type: {type(image_input)}")

        return self.adapter.reconstruct(
            image_input=pil_img,
            output_glb_path=output_path,
            product_name=product_name,
            progress_callback=progress_callback
        )


class ReconstructionService:
    """
    Singleton service managing 3D reconstruction.
    Official TencentARC/Pixal3D 1536 cascade is the SOLE active production engine.
    """
    _instance: Optional["ReconstructionService"] = None

    def __init__(self):
        if ReconstructionService._instance is None:
            ReconstructionService._instance = self
        self.pixal3d_engine: Optional[Pixal3DEngine] = None
        self.call_count = 0

        if torch.cuda.is_available():
            torch.cuda.empty_cache()

        # Lazy load on demand to preserve 8 GB VRAM for worker processes
        self.pixal3d_engine = None

    @classmethod
    def get_instance(cls) -> "ReconstructionService":
        if cls._instance is None:
            cls._instance = ReconstructionService()
        return cls._instance

    def _cleanup_superseded_models(self, asset_id: str, keep_latest_n: int = 1):
        """
        Cleans up old temporary GLB model artifacts for this asset so that stale
        files do not linger or act as an unintended persistent model cache.
        """
        try:
            pattern = f"{asset_id}_*.glb"
            existing_files = [p for p in MODELS_OUTPUT_DIR.glob(pattern)]
            existing_files.sort(key=lambda p: p.stat().st_mtime)
            if len(existing_files) > keep_latest_n:
                for old_f in existing_files[:-keep_latest_n]:
                    try:
                        old_f.unlink(missing_ok=True)
                        logger.debug(f"[OUTPUT CLEANUP] Removed old model artifact {old_f.name}")
                    except Exception as e:
                        logger.debug(f"Could not remove old model file {old_f}: {e}")
        except Exception as e:
            logger.debug(f"Error during model cleanup for {asset_id}: {e}")

    def generate_3d_asset(
        self,
        reference_image: Union[str, Path, Image.Image],
        product_metadata: Optional[Dict[str, Any]] = None,
        engine: str = "Pixal3D",
        progress_callback: Optional[Callable[[str, float], None]] = None
    ) -> Dict[str, Any]:
        """
        Main entrypoint for 3D generation.
        Strict no-cache guarantee: Always executes fresh Pixal3D neural inference.
        No previous reconstruction result can satisfy a new request.
        """
        t_req_start = time.perf_counter()
        self.call_count += 1
        meta = product_metadata or {}
        p_name = meta.get("name") or meta.get("product_title") or "Target Asset"
        p_id = meta.get("id") or meta.get("product_id") or f"prod_{int(time.time())}"

        # Validate reference image presence
        if not reference_image or (isinstance(reference_image, str) and not reference_image.strip()):
            logger.error(f"[RECONSTRUCTION] Missing approved reference image for asset '{p_id}'. Aborting.")
            return {
                "success": False,
                "error": "Missing approved reference image for 3D reconstruction",
                "reconstruction_engine": "TencentARC/Pixal3D",
                "status": "FAILED"
            }

        # Production engine supports TencentARC/Pixal3D (Single-View & Multi-View)
        engine_target = (engine or "Pixal3D").strip()
        valid_engines = ("pixal3d", "tencentarc/pixal3d", "pixal3d-mv", "pixal3d_mv", "multiview", "multi-view")
        if engine_target.lower() not in valid_engines:
            logger.error(f"[RECONSTRUCTION] Unsupported engine '{engine_target}'. Sole production engine is TencentARC/Pixal3D.")
            return {
                "success": False,
                "error": f"Unsupported reconstruction engine: '{engine_target}'. Sole production engine is TencentARC/Pixal3D.",
                "reconstruction_engine": "TencentARC/Pixal3D",
                "status": "FAILED"
            }
        
        is_mv_engine = engine_target.lower() in ("pixal3d-mv", "pixal3d_mv", "multiview", "multi-view")
        engine_tag = "pixal3d_mv" if is_mv_engine else "pixal3d"
        effective_ref = reference_image
        prepared_ref = meta.get("prepared_path") or meta.get("prepared_rgba_url")
        if isinstance(prepared_ref, str) and prepared_ref.strip() and os.path.exists(prepared_ref):
            effective_ref = prepared_ref

        # CR1-054: Remote HTTP/HTTPS image references arriving directly at ReconstructionService
        # must pass bounded download, decompression check, and Q1 eligibility BEFORE GPU inference.
        if (
            isinstance(effective_ref, str)
            and effective_ref.startswith(("http://", "https://"))
            and resolve_approved_image_path(effective_ref) is None
        ):
            from services.network_security import safe_http_get_bytes
            from services.image_ingestion import validate_image_bytes_bounded
            from services.reconstruction_eligibility import evaluate_reconstruction_eligibility

            raw_bytes, _, final_url = safe_http_get_bytes(
                effective_ref,
                headers={"User-Agent": "YatzarManageAI/1.0 (Pixal3D-RemoteCheck)"},
                timeout=(3.0, 15.0),
                allow_localhost=True,
            )
            remote_pil, _ = validate_image_bytes_bounded(raw_bytes, min_dim=80, preserve_alpha=True)
            if not bool(meta.get("manual_adjustment", False)):
                q1_remote = evaluate_reconstruction_eligibility(
                    {"id": meta.get("selected_image_id") or p_id, "url": final_url},
                    pil_image=remote_pil,
                )
                if not q1_remote.get("reconstruction_eligible", True):
                    return {
                        "success": False,
                        "error": f"Remote reference failed post-download Q1 eligibility: {q1_remote.get('reconstruction_eligibility_reason')}",
                        "error_code": "INELIGIBLE_RECONSTRUCTION_INPUT",
                        "reconstruction_engine": "TencentARC/Pixal3D",
                        "status": "FAILED",
                    }
            effective_ref = remote_pil

        input_lineage = {
            "workflow_mode": meta.get("workflow_mode") or ("multiview_explicit" if is_mv_engine else "single_view"),
            "engine_requested": engine_target,
            "primary_reference": str(effective_ref) if not isinstance(effective_ref, Image.Image) else "<PIL.Image>",
            "original_reference": str(reference_image) if not isinstance(reference_image, Image.Image) else "<PIL.Image>",
            "prepared_reference": str(prepared_ref) if prepared_ref else None,
            "selected_image_id": meta.get("selected_image_id"),
            "selected_image_ids": meta.get("selected_image_ids") or [],
            "selection_source": meta.get("selection_source"),
            "reference_viewpoint": meta.get("reference_viewpoint"),
            "manual_overrides": meta.get("manual_overrides") or [],
            "is_generated": bool(meta.get("is_generated", False)),
        }

        img_fingerprint = compute_image_md5(effective_ref)

        safe_id = sanitize_product_id(p_id, fallback_prefix="prod")
        timestamp_ms = int(time.time() * 1000)
        req_token = uuid.uuid4().hex[:8]
        output_glb_filename = f"{safe_id}_{engine_tag}_{req_token}_{timestamp_ms}.glb"
        output_glb_path = MODELS_OUTPUT_DIR / output_glb_filename

        logger.info(f"[RECONSTRUCTION] Fresh Pixal3D inference request #{self.call_count} for {p_id} (output: {output_glb_filename})")

        # Multi-view sequential worker is ONLY executed when explicitly requested.
        # Arbitrary scraped images should NEVER hijack a single-view reconstruction,
        # and multi-view MUST NEVER silently downgrade to single-view when <2 usable views exist.
        is_single_view_forced = bool(meta.get("single_view_only", False))
        is_explicit_mv = (is_mv_engine or meta.get("workflow_mode") == "multiview_explicit" or meta.get("force_multiview", False)) and not is_single_view_forced

        if is_explicit_mv:
            approved_mv_views = meta.get("approved_views") or meta.get("multi_view_images") or []
            if len(approved_mv_views) < 2:
                logger.warning(
                    f"[RECONSTRUCTION] Multi-View Pixal3D aborted for {p_id}: received {len(approved_mv_views)} view(s); "
                    "silent downgrade to Single-View is disabled."
                )
                return {
                    "success": False,
                    "error": f"Multi-View Pixal3D requires at least 2 distinct usable views (received {len(approved_mv_views)}). Add/select additional views or explicitly switch to Single-View Pixal3D.",
                    "error_code": "INSUFFICIENT_MULTIVIEW_VIEWS",
                    "reconstruction_engine": "Multi-View Pixal3D",
                    "status": "FAILED",
                    "view_count": len(approved_mv_views),
                    "input_lineage": input_lineage,
                }
            dict_views = [v for v in approved_mv_views if isinstance(v, dict)]
            if dict_views and len(dict_views) == len(approved_mv_views):
                readiness = validate_multiview_set(
                    dict_views,
                    allow_generated_views=bool(meta.get("allow_generated_views", False)),
                    strict_eligibility=True,
                    target_product_id=p_id,
                )
                if not readiness["ready"]:
                    logger.warning(f"[RECONSTRUCTION] Multi-View set NOT_READY for {p_id}: {readiness['reasons']}")
                    return {
                        "success": False,
                        "error": readiness["summary_message"],
                        "error_code": readiness["reasons"][0],
                        "readiness": readiness,
                        "reconstruction_engine": "Multi-View Pixal3D",
                        "status": "FAILED",
                        "view_count": len(approved_mv_views),
                        "input_lineage": input_lineage,
                    }
                approved_mv_views = readiness["ordered_views"]
            logger.info(f"[RECONSTRUCTION] Explicit multi-view requested ({len(approved_mv_views)} views) for {p_id}")
            return self.reconstruct_multiview(
                approved_views=approved_mv_views,
                output_glb_path=output_glb_path,
                product_name=p_name,
                product_id=p_id,
                primary_reference=effective_ref,
                progress_callback=progress_callback,
                meta=meta,
                input_lineage=input_lineage,
            )

        if self.pixal3d_engine is None:
            try:
                self.pixal3d_engine = Pixal3DEngine()
            except Exception as e:
                logger.error(f"[RECONSTRUCTION] Pixal3DEngine initialization failed: {e}", exc_info=True)
                return {
                    "success": False,
                    "error": f"Pixal3D initialization failed: {str(e)}",
                    "reconstruction_engine": "Pixal3D",
                    "status": "FAILED"
                }

        try:
            result = self.pixal3d_engine.reconstruct_from_image(
                image_input=effective_ref,
                output_glb_path=output_glb_path,
                product_name=p_name,
                progress_callback=progress_callback
            )

            t_total_sec = round(time.perf_counter() - t_req_start, 2)
            val = self.validate_mesh_asset(str(output_glb_path)) if os.path.exists(output_glb_path) else {}
            result["asset_id"] = p_id
            result["model_filename"] = output_glb_filename
            result["canonical_url"] = f"/cache/models/{output_glb_filename}"
            result["model_url"] = build_asset_url(f"/cache/models/{output_glb_filename}")
            result["local_path"] = str(output_glb_path)
            result["format"] = "GLB"
            result["call_count"] = self.call_count
            result["inference_call_count"] = self.call_count
            result["request_token"] = req_token
            result["generation_time_sec"] = t_total_sec
            result["generation_time_ms"] = int(t_total_sec * 1000)
            result["reconstruction_engine"] = "Pixal3D"
            result["is_multiview"] = False
            result["selected_image_id"] = input_lineage.get("selected_image_id")
            result["selected_image_ids"] = input_lineage.get("selected_image_ids")
            result["selection_source"] = input_lineage.get("selection_source")
            result["reference_viewpoint"] = input_lineage.get("reference_viewpoint")
            result["manual_overrides"] = input_lineage.get("manual_overrides")
            result["input_lineage"] = input_lineage
            if val:
                result["validation"] = val
                result["qa_warnings"] = val.get("qa_warnings", [])

            logger.info("=" * 70)
            logger.info(f"[PIXAL3D TELEMETRY] Completed in {t_total_sec}s | Vertices: {result.get('mesh_telemetry', {}).get('vertices')} | Faces: {result.get('mesh_telemetry', {}).get('triangles')}")
            logger.info(f"OUTPUT GLB: {output_glb_filename} ({result.get('file_size_mb')} MB)")
            logger.info("=" * 70)

            return result

        except Exception as e:
            logger.error(f"[PIXAL3D RECONSTRUCTION FAILED] Error: {e}", exc_info=True)
            return {
                "success": False,
                "error": f"Pixal3D execution error: {str(e)}",
                "reconstruction_engine": "Pixal3D",
                "status": "FAILED"
            }
        finally:
            import gc
            gc.collect()
            if torch.cuda.is_available():
                torch.cuda.empty_cache()

    def reconstruct_multiview(
        self,
        approved_views: List[Any],
        output_glb_path: Union[str, Path],
        product_name: str = "Asset",
        product_id: str = "prod_01",
        primary_reference: Optional[Union[str, Path, Image.Image]] = None,
        progress_callback: Optional[Callable[[str, float], None]] = None,
        meta: Optional[Dict[str, Any]] = None,
        input_lineage: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Executes genuine production Multi-View Pixal3D reconstruction.
        Uses Pixal3DMVSequentialWorker with memory discipline and mesh post-processing.
        """
        t_req_start = time.perf_counter()
        req_token = uuid.uuid4().hex[:8]
        output_path = Path(output_glb_path)
        meta = meta or {}
        lineage = dict(input_lineage or {})

        logger.info(f"[RECONSTRUCTION SERVICE] Dispatching Multi-View Pixal3D for '{product_name}' ({len(approved_views)} views)")

        try:
            worker = Pixal3DMVSequentialWorker(device="cuda:0" if torch.cuda.is_available() else "cpu")
            res = worker.execute_reconstruction(
                approved_images=approved_views,
                output_glb_path=output_path,
                product_name=product_name,
                primary_reference=primary_reference,
                progress_callback=progress_callback,
                allow_generated_views=bool(meta.get("allow_generated_views", False)),
            )

            t_total_sec = round(time.perf_counter() - t_req_start, 2)
            val = self.validate_mesh_asset(str(output_path))
            file_size_bytes = output_path.stat().st_size

            mesh_stats = {
                "vertices": res["mesh_telemetry"]["vertices"],
                "faces": res["mesh_telemetry"]["triangles"],
                "triangles": res["mesh_telemetry"]["triangles"],
                "vertex_count": res["mesh_telemetry"]["vertices"],
                "face_count": res["mesh_telemetry"]["triangles"],
                "watertight": res["mesh_telemetry"]["is_watertight"],
                "components": val.get("components", res["mesh_telemetry"]["components"]),
                "raw_indexed_components": val.get("raw_indexed_components"),
                "geometric_components": val.get("geometric_components", res["mesh_telemetry"]["components"]),
                "euler_characteristic": val.get("euler_characteristic"),
                "file_size_kb": round(file_size_bytes / 1024, 2)
            }
            lineage["view_lineage"] = res.get("view_lineage", [])
            lineage["num_views"] = res.get("num_views")
            raw_lin = (res.get("cleanup_stats") or {}).get("raw_lineage")
            if raw_lin:
                lineage["raw_artifact"] = raw_lin

            result = {
                "success": True,
                "asset_id": product_id,
                "model_filename": output_path.name,
                "canonical_url": f"/cache/models/{output_path.name}",
                "model_url": build_asset_url(f"/cache/models/{output_path.name}"),
                "local_path": str(output_path),
                "format": "GLB",
                "call_count": self.call_count,
                "inference_call_count": self.call_count,
                "request_token": req_token,
                "generation_time_sec": t_total_sec,
                "generation_time_ms": int(t_total_sec * 1000),
                "reconstruction_engine": "Multi-View Pixal3D",
                "is_multiview": True,
                "file_size_bytes": file_size_bytes,
                "file_size_mb": round(file_size_bytes / (1024 * 1024), 2),
                "mesh_stats": mesh_stats,
                "mesh_telemetry": res["mesh_telemetry"],
                "selected_image_id": lineage.get("selected_image_id") or meta.get("selected_image_id"),
                "selected_image_ids": lineage.get("selected_image_ids") or meta.get("selected_image_ids") or [],
                "selection_source": lineage.get("selection_source") or meta.get("selection_source"),
                "reference_viewpoint": lineage.get("reference_viewpoint") or meta.get("reference_viewpoint"),
                "manual_overrides": lineage.get("manual_overrides") or meta.get("manual_overrides") or [],
                "input_lineage": lineage,
                "telemetry": {
                    "engine": "TencentARC/Pixal3D Multi-View",
                    "pipeline_architecture": "Sequential 4-Stage DiT + NAF 1024 + FDG 2048px PBR UVs",
                    "num_views": res["num_views"],
                    "view_names": res["view_names"],
                    "view_lineage": res.get("view_lineage", []),
                    "peak_vram_mb": res.get("peak_vram_mb"),
                    "gpu_device": res.get("gpu_device"),
                    "step_telemetry": res.get("step_telemetry", []),
                    "cleanup_stats": res["cleanup_stats"],
                    "resolution": 1024,
                    "low_vram": True,
                    "pbr_material_enabled": True,
                    "t9_total_backend_sec": t_total_sec
                },
                "validation": val,
                "qa_warnings": val.get("qa_warnings", [])
            }

            logger.info("=" * 70)
            logger.info(f"[PIXAL3D MV TELEMETRY] Completed in {t_total_sec}s | Vertices: {mesh_stats['vertices']} | Faces: {mesh_stats['faces']}")
            logger.info(f"OUTPUT GLB: {output_path.name} ({result.get('file_size_mb')} MB)")
            logger.info("=" * 70)

            return result

        except Exception as e:
            err_msg = str(e)
            err_code = "INSUFFICIENT_MULTIVIEW_VIEWS" if "at least 2 distinct usable views" in err_msg else None
            logger.error(f"[PIXAL3D MV RECONSTRUCTION FAILED] Error: {e}", exc_info=True)
            out = {
                "success": False,
                "error": f"Pixal3D Multi-View execution error: {err_msg}",
                "reconstruction_engine": "Multi-View Pixal3D",
                "is_multiview": True,
                "input_lineage": lineage,
                "status": "FAILED"
            }
            if err_code:
                out["error_code"] = err_code
            return out
        finally:
            import gc
            gc.collect()
            if torch.cuda.is_available():
                torch.cuda.empty_cache()

    def validate_mesh_asset(self, glb_path_or_url: Union[str, Path]) -> Dict[str, Any]:
        """Validates a generated .glb asset across integrity, geometry, topology, texture/PBR, and orientation axes."""
        t0 = time.perf_counter()
        glb_path_str = str(glb_path_or_url)
        target_path = glb_path_str
        if glb_path_str.startswith("http://") or glb_path_str.startswith("https://"):
            filename = os.path.basename(glb_path_str)
            target_path = str(MODELS_CACHE_DIR / filename)

        try:
            try:
                from services.mesh_quality import evaluate_glb_comprehensive
            except ImportError:
                from backend.services.mesh_quality import evaluate_glb_comprehensive

            report = evaluate_glb_comprehensive(target_path)
            report["validation_time_sec"] = round(time.perf_counter() - t0, 4)
            return report
        except Exception as e:
            return {
                "valid": False,
                "error": f"Mesh validation error: {str(e)}",
                "is_watertight": False,
                "triangles": 0,
                "vertices": 0,
                "components": 0,
                "checks": {
                    "asset_available": os.path.exists(target_path),
                    "mesh_validation_passed": False,
                    "is_watertight": False,
                },
            }
