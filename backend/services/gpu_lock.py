"""
Authoritative Process-Wide GPU Exclusion Lock (CR1-015)
=======================================================
Backed by GPUResourceManager's single mutex so Pixal3D Single-View, Pixal3D Multi-View,
Zero123++ view synthesis, and DINOv2 never compete unsafely for CUDA memory.
"""

try:
    from services.gpu_resource_manager import _CORE_GPU_MUTEX, get_gpu_resource_manager
except ImportError:
    from backend.services.gpu_resource_manager import _CORE_GPU_MUTEX, get_gpu_resource_manager

GLOBAL_GPU_LOCK = _CORE_GPU_MUTEX

__all__ = ["GLOBAL_GPU_LOCK", "get_gpu_resource_manager"]
