"""
DINOv2 Feature Extraction, Cross-View Intra-Pool Deduplication, and PCA Projection Engine.
Provides CLS semantic vector extraction, intra-pool duplicate suppression,
and 2D PCA coordinate projection for multi-view product reconstruction.
"""

import io
import math
import os
import gc
import threading
import logging
from contextlib import contextmanager
from pathlib import Path
from typing import Union, List, Dict, Tuple, Any, Optional
import numpy as np
from PIL import Image

import torch
import torch.nn.functional as F
import torchvision.transforms as transforms
from torchvision.transforms import InterpolationMode
from sklearn.decomposition import PCA

try:
    from services.gpu_resource_manager import get_gpu_resource_manager
    from services.network_security import safe_http_get_bytes
except ImportError:
    from backend.services.gpu_resource_manager import get_gpu_resource_manager
    from backend.services.network_security import safe_http_get_bytes

logger = logging.getLogger(__name__)
_DINOV2_INTERNAL_LOCK = threading.RLock()


class DinoV2Engine:
    """
    High-performance feature extraction and metric comparison engine powered by Meta's DINOv2.
    Repurposed for downstream intra-candidate deduplication (filtering duplicate camera angles)
    and 2D scatter coordinates projection.
    """

    def __init__(
        self,
        model_name: str = "dinov2_vits14",
        device: Optional[str] = None
    ):
        """
        Initializes the DINOv2 model and caches it on GPU or CPU.
        """
        policy = str(os.environ.get("YATZAR_DINOV2_DEVICE", "") or "").strip().lower()
        if device is not None:
            self.device = torch.device(device)
        elif policy == "cpu":
            self.device = torch.device("cpu")
        else:
            self.device = torch.device("cuda" if torch.cuda.is_available() else "cpu")

        logger.info(f"Initializing DINOv2 ({model_name}) target device: {self.device}")
        
        # Load pre-trained DINOv2 model from torch.hub (uses local torch cache with skip_validation)
        try:
            self.model = torch.hub.load("facebookresearch/dinov2", model_name, skip_validation=True)
        except Exception as hub_err:
            hub_dir = torch.hub.get_dir()
            repo_dir = Path(hub_dir) / "facebookresearch_dinov2_main"
            if repo_dir.exists():
                self.model = torch.hub.load(str(repo_dir), model_name, source="local")
            else:
                raise hub_err
        # Safe atomic initialization (no check-then-act race on lock state):
        # Always stage weights on CPU first, moving to CUDA only while holding an authoritative GPU lease.
        self.model.to(torch.device("cpu"))
        self.device = torch.device("cpu")
        if target_want_cuda := (
            str(os.environ.get("YATZAR_DINOV2_DEVICE", "") or "").strip().lower() != "cpu"
            and (device is None or str(device).startswith("cuda"))
            and torch.cuda.is_available()
        ):
            gpu_mgr = get_gpu_resource_manager()
            lease_id = f"dinov2.init.{threading.get_ident()}"
            if gpu_mgr.try_acquire(owner_id=lease_id, workload="dinov2"):
                try:
                    self.model.to(torch.device("cuda"))
                    self.device = torch.device("cuda")
                finally:
                    gpu_mgr.release(expected_owner_id=lease_id)
            else:
                logger.info("[DINOv2] GPU busy during initialization; keeping ViT-S/14 staged on CPU cleanly.")
        self.model.eval()

        # Standard ImageNet normalization and 224x224 bicubic interpolation
        self.transform = transforms.Compose([
            transforms.Resize((224, 224), interpolation=InterpolationMode.BICUBIC, antialias=True),
            transforms.ToTensor(),
            transforms.Normalize(
                mean=[0.485, 0.456, 0.406],
                std=[0.229, 0.224, 0.225]
            )
        ])

    @staticmethod
    def _to_rgb_white_bg(pil_img: Image.Image) -> Image.Image:
        """Composites transparent RGBA/LA images over white rather than turning transparency black (CR2-029)."""
        if pil_img.mode in ("RGBA", "LA") or (
            pil_img.mode == "P" and "transparency" in getattr(pil_img, "info", {})
        ):
            rgba = pil_img.convert("RGBA")
            alpha = np.asarray(rgba, dtype=np.uint8)[:, :, 3]
            if int(alpha.min()) < 254:
                bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                return Image.alpha_composite(bg, rgba).convert("RGB")
        return pil_img.convert("RGB")

    def _load_image(self, image_input: Union[str, bytes, Image.Image, np.ndarray, torch.Tensor]) -> Image.Image:
        """
        Loads and converts various image input formats into an RGB PIL Image.
        """
        if isinstance(image_input, Image.Image):
            return self._to_rgb_white_bg(image_input)

        if isinstance(image_input, bytes):
            return self._to_rgb_white_bg(Image.open(io.BytesIO(image_input)))

        if isinstance(image_input, np.ndarray):
            if image_input.dtype != np.uint8:
                if image_input.max() <= 1.0:
                    image_input = (image_input * 255).astype(np.uint8)
                else:
                    image_input = image_input.astype(np.uint8)
            return self._to_rgb_white_bg(Image.fromarray(image_input))

        if isinstance(image_input, str):
            # Check if Data URL (base64)
            if image_input.startswith("data:"):
                import base64
                header, data_part = image_input.split(",", 1)
                img_bytes = base64.b64decode(data_part)
                return self._to_rgb_white_bg(Image.open(io.BytesIO(img_bytes)))
            # Check if URL (SSRF/size/Content-Type guarded)
            if image_input.startswith("http://") or image_input.startswith("https://"):
                raw_bytes, _, _ = safe_http_get_bytes(
                    image_input,
                    headers={"User-Agent": "YatzarManageAI/1.0 (DINOv2 Pipeline)"},
                    timeout=(3.0, 12.0),
                    allow_localhost=True,
                )
                return self._to_rgb_white_bg(Image.open(io.BytesIO(raw_bytes)))
            # Local filesystem path
            return self._to_rgb_white_bg(Image.open(image_input))

        raise ValueError(f"Unsupported image input type: {type(image_input)}")

    def preprocess(self, image_input: Union[str, bytes, Image.Image, np.ndarray, torch.Tensor]) -> torch.Tensor:
        """
        Preprocesses an image to a (1, 3, 224, 224) normalized tensor on the engine device.
        """
        if isinstance(image_input, torch.Tensor):
            tensor = image_input
            if tensor.dim() == 3:
                tensor = tensor.unsqueeze(0)
            if tensor.shape[-2:] != (224, 224):
                tensor = F.interpolate(tensor, size=(224, 224), mode="bicubic", align_corners=False)
            return tensor.to(self.device).float()

        pil_img = self._load_image(image_input)
        tensor = self.transform(pil_img)  # Shape: (3, 224, 224)
        tensor = tensor.unsqueeze(0).to(self.device)  # Shape: (1, 3, 224, 224)
        return tensor

    @contextmanager
    def _execution_device_guard(self):
        """
        Concurrency-safe GPU/CPU policy preventing CUDA contention and nested lock deadlocks:
        - If YATZAR_DINOV2_DEVICE=cpu or CUDA unavailable: runs purely on CPU.
        - Otherwise attempts non-blocking authoritative GPUResourceManager acquisition:
          * Acquired -> moves to CUDA, runs cleanly under lease, releases lease in finally.
          * Busy (Pixal3D or Zero123++ owns GPU) -> runs seamlessly on CPU without waiting or VRAM contention!
        """
        policy = str(os.environ.get("YATZAR_DINOV2_DEVICE", "") or "").strip().lower()
        want_cuda = policy != "cpu" and torch.cuda.is_available()
        gpu_mgr = get_gpu_resource_manager()
        lease_id = f"dinov2.{threading.get_ident()}.{id(self)}"
        acquired_gpu_lock = gpu_mgr.try_acquire(owner_id=lease_id, workload="dinov2") if want_cuda else False

        try:
            with _DINOV2_INTERNAL_LOCK:
                exec_dev = torch.device("cuda") if acquired_gpu_lock else torch.device("cpu")
                if not acquired_gpu_lock and want_cuda:
                    logger.info("[DINOv2] GPU resource leased by active AI job; executing ViT-S/14 on CPU without contention.")
                if self.device != exec_dev:
                    self.model.to(exec_dev)
                    self.device = exec_dev
                yield exec_dev
        finally:
            if acquired_gpu_lock:
                gpu_mgr.release(expected_owner_id=lease_id)

    def offload_to_cpu(self) -> bool:
        """Moves DINOv2 off CUDA to CPU and flushes CUDA cache cleanly."""
        with _DINOV2_INTERNAL_LOCK:
            was_cuda = getattr(self.device, "type", "cpu") == "cuda"
            if was_cuda:
                try:
                    self.model.to("cpu")
                except Exception:
                    pass
                self.device = torch.device("cpu")
                gc.collect()
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
                logger.info("[DINOv2] Offloaded model from CUDA to CPU.")
            return was_cuda

    def extract_cls_token(
        self,
        image_input: Union[str, bytes, Image.Image, np.ndarray, torch.Tensor]
    ) -> np.ndarray:
        """
        Extracts an L2-normalized 1D CLS token vector (384-dim) as a float32 numpy array.
        """
        with self._execution_device_guard():
            tensor = self.preprocess(image_input)
            with torch.no_grad():
                features_dict = self.model.forward_features(tensor)
                cls_token = features_dict["x_norm_clstoken"][0]
                cls_token = F.normalize(cls_token, p=2, dim=-1)
            return cls_token.detach().cpu().numpy().flatten().astype(np.float32)

    def extract_cls_tokens_batch(
        self,
        images: List[Union[str, bytes, Image.Image, np.ndarray, torch.Tensor]],
        batch_size: int = 32
    ) -> List[np.ndarray]:
        """
        Extracts L2-normalized 1D CLS token vectors for a batch of images cleanly
        under GPU-lock / CPU fallback policy.
        """
        if not images:
            return []

        tensors = []
        for img in images:
            if isinstance(img, torch.Tensor):
                t = img
                if t.dim() == 3:
                    t = t.unsqueeze(0)
                if t.shape[-2:] != (224, 224):
                    t = F.interpolate(t, size=(224, 224), mode="bicubic", align_corners=False)
                tensors.append(t.squeeze(0))
            else:
                pil_img = self._load_image(img)
                t = self.transform(pil_img)
                tensors.append(t)

        results: List[np.ndarray] = []
        with self._execution_device_guard() as exec_dev:
            for i in range(0, len(tensors), batch_size):
                chunk = tensors[i:i + batch_size]
                batch_tensor = torch.stack(chunk, dim=0).to(exec_dev).float()
                with torch.no_grad():
                    features_dict = self.model.forward_features(batch_tensor)
                    cls_tokens = features_dict["x_norm_clstoken"]  # Shape: (B, 384)
                    cls_tokens = F.normalize(cls_tokens, p=2, dim=-1)
                    np_tokens = cls_tokens.detach().cpu().numpy().astype(np.float32)
                    for row in np_tokens:
                        results.append(row)

        return results

    def extract_features(
        self,
        image_input: Union[str, bytes, Image.Image, np.ndarray, torch.Tensor],
        return_numpy: bool = False
    ) -> Dict[str, Any]:
        """
        Extracts both global normalized [CLS] token and dense spatial patch tokens.
        """
        with self._execution_device_guard():
            tensor = self.preprocess(image_input)

            with torch.no_grad():
                features_dict = self.model.forward_features(tensor)

                # x_norm_clstoken shape: (1, 384)
                cls_token = features_dict["x_norm_clstoken"][0]
                cls_token = F.normalize(cls_token, p=2, dim=-1)

                # x_norm_patchtokens shape: (1, 256, 384)
                patch_tokens = features_dict["x_norm_patchtokens"][0]
                patch_tokens = F.normalize(patch_tokens, p=2, dim=-1)

            if return_numpy:
                return {
                    "cls_token": cls_token.cpu().numpy(),
                    "patch_tokens": patch_tokens.cpu().numpy()
                }

            return {
                "cls_token": cls_token,
                "patch_tokens": patch_tokens
            }

    @staticmethod
    def cosine_similarity(
        vec1: Union[np.ndarray, torch.Tensor, List[float]],
        vec2: Union[np.ndarray, torch.Tensor, List[float]]
    ) -> float:
        """
        Computes cosine similarity between two 1D vectors.
        """
        if isinstance(vec1, torch.Tensor):
            vec1 = vec1.detach().cpu().numpy().flatten()
        elif isinstance(vec1, list):
            vec1 = np.array(vec1, dtype=np.float32)

        if isinstance(vec2, torch.Tensor):
            vec2 = vec2.detach().cpu().numpy().flatten()
        elif isinstance(vec2, list):
            vec2 = np.array(vec2, dtype=np.float32)

        v1 = np.asarray(vec1, dtype=np.float64).ravel()
        v2 = np.asarray(vec2, dtype=np.float64).ravel()
        if v1.size == 0 or v2.size == 0 or v1.size != v2.size:
            return 0.0
        if not np.all(np.isfinite(v1)) or not np.all(np.isfinite(v2)):
            return 0.0

        n1 = float(np.linalg.norm(v1))
        n2 = float(np.linalg.norm(v2))
        if not math.isfinite(n1) or not math.isfinite(n2) or n1 <= 0.0 or n2 <= 0.0:
            return 0.0
        val = float(np.dot(v1, v2) / (n1 * n2))
        if not math.isfinite(val):
            return 0.0
        return max(-1.0, min(1.0, val))

    def compute_similarity(
        self,
        seed_features: Union[Dict[str, Any], Tuple[Any, Any]],
        candidate_features: Union[Dict[str, Any], Tuple[Any, Any]],
        top_k_percent: float = 0.20
    ) -> Dict[str, float]:
        """
        Calculates composite similarity between seed and candidate features.
        """
        if isinstance(seed_features, dict):
            seed_cls = seed_features["cls_token"]
            seed_patches = seed_features["patch_tokens"]
        else:
            seed_cls, seed_patches = seed_features

        if isinstance(candidate_features, dict):
            cand_cls = candidate_features["cls_token"]
            cand_patches = candidate_features["patch_tokens"]
        else:
            cand_cls, cand_patches = candidate_features

        if isinstance(seed_cls, np.ndarray):
            seed_cls = torch.from_numpy(seed_cls)
        if isinstance(cand_cls, np.ndarray):
            cand_cls = torch.from_numpy(cand_cls)
        if isinstance(seed_patches, np.ndarray):
            seed_patches = torch.from_numpy(seed_patches)
        if isinstance(cand_patches, np.ndarray):
            cand_patches = torch.from_numpy(cand_patches)

        with self._execution_device_guard() as exec_dev:
            seed_cls = seed_cls.to(exec_dev).view(-1)
            cand_cls = cand_cls.to(exec_dev).view(-1)
            seed_patches = seed_patches.to(exec_dev)
            cand_patches = cand_patches.to(exec_dev)

            seed_cls_norm = F.normalize(seed_cls, p=2, dim=-1)
            cand_cls_norm = F.normalize(cand_cls, p=2, dim=-1)
            global_sim = float(torch.dot(seed_cls_norm, cand_cls_norm).clamp(-1.0, 1.0).item())

            seed_patches_norm = F.normalize(seed_patches, p=2, dim=-1)
            cand_patches_norm = F.normalize(cand_patches, p=2, dim=-1)

            sim_matrix = torch.matmul(seed_patches_norm, cand_patches_norm.transpose(0, 1))

            max_per_seed, _ = torch.max(sim_matrix, dim=1)
            k_seed = max(1, int(math.ceil(len(max_per_seed) * top_k_percent)))
            topk_seed, _ = torch.topk(max_per_seed, k=k_seed)
            seed_patch_mean = topk_seed.mean().item()

            max_per_cand, _ = torch.max(sim_matrix, dim=0)
            k_cand = max(1, int(math.ceil(len(max_per_cand) * top_k_percent)))
            topk_cand, _ = torch.topk(max_per_cand, k=k_cand)
            cand_patch_mean = topk_cand.mean().item()

        patch_score = float(0.5 * (seed_patch_mean + cand_patch_mean))
        composite_score = float((0.4 * global_sim) + (0.6 * patch_score))

        return {
            "composite_score": round(max(0.0, min(1.0, composite_score)), 4),
            "global_similarity": round(max(-1.0, min(1.0, global_sim)), 4),
            "patch_score": round(max(0.0, min(1.0, patch_score)), 4)
        }

    @staticmethod
    def compute_2d_scatter_coordinates(
        vector_list: List[Union[np.ndarray, torch.Tensor, List[float]]]
    ) -> List[Dict[str, float]]:
        """
        Projects high-dimensional CLS vectors (384-dim) into 2D scatter coordinates
        using Principal Component Analysis (PCA).
        The seed vector at index 0 is anchored to (0.0, 0.0), and all other candidate
        points are positioned relative to the seed.
        """
        if not vector_list:
            return []

        np_vectors = []
        for v in vector_list:
            if isinstance(v, torch.Tensor):
                np_vectors.append(v.detach().cpu().float().numpy().reshape(-1))
            elif isinstance(v, np.ndarray):
                np_vectors.append(v.astype(np.float32).reshape(-1))
            elif isinstance(v, list):
                np_vectors.append(np.array(v, dtype=np.float32).reshape(-1))
            else:
                raise ValueError(f"Unsupported vector format in vector_list: {type(v)}")

        matrix = np.vstack(np_vectors)
        n_samples, n_features = matrix.shape

        if n_samples == 1:
            return [{"x": 0.0, "y": 0.0}]

        if n_samples == 2:
            diff = matrix[1] - matrix[0]
            dist = float(np.linalg.norm(diff))
            return [
                {"x": 0.0, "y": 0.0},
                {"x": round(dist, 4), "y": 0.0}
            ]

        # Use PCA for n_samples >= 3
        pca = PCA(n_components=2, random_state=42)
        projected = pca.fit_transform(matrix)

        # Shift coordinate system so the seed at index 0 is exactly (0.0, 0.0)
        seed_coord = projected[0]
        centered_coords = projected - seed_coord

        result = []
        for pt in centered_coords:
            result.append({
                "x": round(float(pt[0]), 4),
                "y": round(float(pt[1]), 4)
            })

        return result


# Singleton instance cache for backend services
_GLOBAL_ENGINE: Optional[DinoV2Engine] = None


def get_dinov2_engine(model_name: str = "dinov2_vits14") -> DinoV2Engine:
    """
    Thread-safe double-checked singleton accessor preventing concurrent initialization races.
    """
    global _GLOBAL_ENGINE
    if _GLOBAL_ENGINE is None:
        with _DINOV2_INTERNAL_LOCK:
            if _GLOBAL_ENGINE is None:
                _GLOBAL_ENGINE = DinoV2Engine(model_name=model_name)
    return _GLOBAL_ENGINE


def offload_dinov2_to_cpu() -> bool:
    """Best-effort offload of the singleton DinoV2Engine from CUDA to CPU without locking deadlock."""
    if _GLOBAL_ENGINE is not None:
        return _GLOBAL_ENGINE.offload_to_cpu()
    return False
