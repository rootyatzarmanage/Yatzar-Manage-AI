"""
Pixal3D Multi-View Sequential Step Runner
=========================================
Production-grade subprocess step runner for 4-stage Pixal3D Multi-View
reconstruction on 8 GB VRAM GPUs (RTX 4060 Laptop GPU):
  1. DINOv3 ViT-Large shared feature extraction & Stage 1 dense projection.
  2. Stage 1 Sparse Structure flow sampling (12-step Euler).
  3. Sparse structure occupancy coordinate decoding.
  4. Stage 2 NAF 64 projection & LR Shape sampling (res 32 -> 512).
  5. Shape SLat coordinate upsampling (res 64).
  6. Stage 3 NAF 512 projection & HR Shape sampling (res 64 -> 1024).
  7. Stage 4 NAF 1024 projection & Neural Texture sampling (res 64 -> 1024).
  8. FlexiDualGridVaeDecoder & SparseUnetVaeDecoder latent decoding.
  9. PBR GLB post-processing & export via o_voxel.postprocess.to_glb.

Extracted from Gate 4 validation into production backend/services so runtime
execution has zero dependency on tests/.
"""

import os
import sys
import time
import json
import socket
import argparse
from pathlib import Path
from typing import Callable, List, Tuple

import numpy as np
import torch
from safetensors import safe_open

# Repository root and path setup
REPO_ROOT = Path(__file__).resolve().parent.parent.parent
STANDALONE_PIXAL3D_DIR = REPO_ROOT / "standalone_pixal3d"
if str(STANDALONE_PIXAL3D_DIR) not in sys.path:
    sys.path.insert(0, str(STANDALONE_PIXAL3D_DIR))

STEP_CACHE_DIR = Path(
    os.environ.get(
        "PIXAL3D_MV_STEP_CACHE_DIR",
        str(REPO_ROOT / "backend" / "cache" / "reconstruction" / "step_cache"),
    )
)
STEP_CACHE_DIR.mkdir(parents=True, exist_ok=True)

OUTPUT_GLB = Path(
    os.environ.get(
        "PIXAL3D_MV_OUTPUT_GLB",
        str(REPO_ROOT / "backend" / "cache" / "models" / "pixal3d_mv_output.glb"),
    )
)

# Checkpoint paths
SNAPSHOT_DIR = Path(
    os.environ.get(
        "PIXAL3D_MV_SNAPSHOT_DIR",
        "E:/hf_cache/hub/models--TencentARC--Pixal3D/snapshots/b0cb2e1b794cab9aa0ac38a95d794a4d9337437f/ckpts",
    )
)
HF_BASE_DIR = Path(
    os.environ.get(
        "PIXAL3D_HF_BASE_DIR",
        r"C:\Users\Sanjay\.cache\huggingface\hub\models--TencentARC--Pixal3D\snapshots\b0cb2e1b794cab9aa0ac38a95d794a4d9337437f",
    )
)
HF_CKPTS_DIR = HF_BASE_DIR / "ckpts"
DINO_SNAPSHOT = Path(
    os.environ.get(
        "PIXAL3D_DINO_SNAPSHOT",
        r"C:\Users\Sanjay\.cache\huggingface\hub\models--camenduru--dinov3-vitl16-pretrain-lvd1689m\snapshots\3c276edd87d6f6e569ff0c4400e086807d0f3881",
    )
)
NAF_CACHE = Path(
    os.environ.get(
        "PIXAL3D_NAF_CACHE",
        r"C:\Users\Sanjay\.cache\torch\hub\valeoai_NAF_main",
    )
)
VIEWS_DIR = Path(
    os.environ.get(
        "PIXAL3D_MV_VIEWS_DIR",
        str(STANDALONE_PIXAL3D_DIR / "assets" / "mv_images" / "example"),
    )
)

# Pipeline normalization constants from pipeline.json
PIPELINE_JSON_PATH = HF_BASE_DIR / "pipeline.json"

# Intermediate tensor artifact paths passed between isolated worker subprocesses
CACHE_DINO = STEP_CACHE_DIR / "g4_dino_feats.pt"
CACHE_STAGE1_LATENT = STEP_CACHE_DIR / "g4_stage1_latent.pt"
CACHE_STAGE1_COORDS = STEP_CACHE_DIR / "g4_stage1_coords.pt"
CACHE_ZP_S2 = STEP_CACHE_DIR / "g4_zp_s2.pt"
CACHE_STAGE2_SLAT = STEP_CACHE_DIR / "g4_stage2_slat.pt"
CACHE_HR_COORDS = STEP_CACHE_DIR / "g4_hr_coords.pt"
CACHE_ZP_S3 = STEP_CACHE_DIR / "g4_zp_s3.pt"
CACHE_STAGE3_SLAT = STEP_CACHE_DIR / "g4_stage3_slat.pt"
CACHE_ZP_S4 = STEP_CACHE_DIR / "g4_zp_s4.pt"
CACHE_STAGE4_SLAT = STEP_CACHE_DIR / "g4_stage4_slat.pt"
CACHE_DECODED_MESH = STEP_CACHE_DIR / "g4_decoded_mesh.pt"


def enforce_offline():
    """Strictly block outbound network sockets during offline multi-view inference."""
    def blocked(*args, **kwargs):
        raise RuntimeError("OFFLINE VIOLATION: Network connection attempted during Pixal3D MV execution!")
    socket.socket.connect = blocked
    socket.create_connection = blocked


# ============================================================================
# STEP 1: DINOv3 Feature Extraction & Stage 1 Dense Projection
# ============================================================================
def step_1_dino_extraction():
    enforce_offline()
    import torchvision.transforms as transforms
    import torch.nn.functional as F
    from transformers import AutoModel
    from pixal3d.trainers.flow_matching.mixins.image_conditioned_proj import (
        compute_relative_calc_mat,
        project_points_to_image_batch,
        sample_features,
    )
    from inference_mv import load_views

    torch.cuda.reset_peak_memory_stats()
    t0 = time.perf_counter()

    views = load_views(str(VIEWS_DIR), image_sizes=(512, 1024))
    img512 = views["images"][512].cuda()
    img1024 = views["images"][1024].cuda()
    B, V = img512.shape[:2]
    img512_flat = img512.reshape(B * V, *img512.shape[2:])
    img1024_flat = img1024.reshape(B * V, *img1024.shape[2:])

    c2w = views["transform_matrix"].cuda()
    dist = views["camera_distance"].cuda()
    cam_x = views["camera_angle_x"].cuda()
    mscale = torch.tensor([views["mesh_scale"]], device="cuda")

    F_mat = torch.tensor([
        [1.0, 0.0, 0.0, 0.0],
        [0.0, 0.0, -1.0, -2.0],
        [0.0, 1.0, 0.0, 0.0],
        [0.0, 0.0, 0.0, 1.0]
    ], device="cuda", dtype=torch.float32)
    calc_mat = compute_relative_calc_mat(c2w, dist, F_mat)

    norm_transform = transforms.Compose([
        transforms.Normalize(mean=[0.485, 0.456, 0.406], std=[0.229, 0.224, 0.225])
    ])

    print("[Step 1] Loading single shared DINOv3 ViT-Large backbone...")
    dino = AutoModel.from_pretrained(str(DINO_SNAPSHOT), local_files_only=True).cuda().eval()
    dino.requires_grad_(False)
    dino_ptr = next(dino.parameters()).data_ptr()
    dino_layers = getattr(dino, "model", dino).layer
    patch_dtype = dino.embeddings.patch_embeddings.weight.dtype

    def extract_pixal3d_dino_features(img_tensor: torch.Tensor) -> torch.Tensor:
        """Match official DinoV3ProjFeatureExtractor.extract_features (affine-free final LayerNorm)."""
        x = norm_transform(img_tensor).to(patch_dtype)
        hidden_states = dino.embeddings(x, bool_masked_pos=None)
        position_embeddings = dino.rope_embeddings(x)
        for layer_module in dino_layers:
            hidden_states = layer_module(hidden_states, position_embeddings=position_embeddings)
        return F.layer_norm(hidden_states, hidden_states.shape[-1:])

    with torch.no_grad():
        # 512 features for Stage 1 & 2 (chunked per view to guarantee bounded VRAM)
        z512_chunks = []
        for i in range(img512_flat.shape[0]):
            s_z = extract_pixal3d_dino_features(img512_flat[i:i + 1])
            z512_chunks.append(s_z.cpu())
            del s_z
            torch.cuda.empty_cache()
        z512 = torch.cat(z512_chunks, dim=0)
        zg = z512[:, :5].mean(dim=0, keepdim=True)  # global condition averaged across views [1, 5, 1024]
        z_patches_512 = z512[:, 5:].reshape(B * V, 32, 32, 1024).contiguous()
        del z512, z512_chunks

        # 1024 features for Stage 3 & 4 (chunked per view to prevent quadratic self-attention blowup)
        z1024_chunks = []
        for i in range(img1024_flat.shape[0]):
            s_z = extract_pixal3d_dino_features(img1024_flat[i:i + 1])
            z1024_chunks.append(s_z.cpu())
            del s_z
            torch.cuda.empty_cache()
        z1024 = torch.cat(z1024_chunks, dim=0)
        z_patches_1024 = z1024[:, 5:].reshape(B * V, 64, 64, 1024).contiguous()
        del z1024, z1024_chunks

        # Stage 1 dense 16^3 grid backprojection
        R16 = 16
        one_dim = torch.linspace(-1, 1, R16, device="cuda")
        grid_pts_16 = torch.stack(torch.meshgrid(one_dim, one_dim, one_dim, indexing="ij"), dim=-1).reshape(1, -1, 3)
        rot = torch.tensor([[1.0, 0.0, 0.0], [0.0, 0.0, -1.0], [0.0, 1.0, 0.0]], device="cuda")
        grid_pts_16 = torch.matmul(grid_pts_16, rot.T)

        z_acc_s1 = None
        for v in range(V):
            pts_v = grid_pts_16 / mscale[:, None, None] / 2
            cmat_v = calc_mat[0, v:v + 1]
            cam_x_v = cam_x[0, v:v + 1]
            img_pts, depth, val_mask = project_points_to_image_batch(pts_v, cmat_v, cam_x_v, 512)
            q_ndc = (img_pts + 0.5) / 512 * 2 - 1
            fmap_lr = z_patches_512[v:v + 1].cuda().permute(0, 3, 1, 2).float()
            zv = sample_features(fmap_lr, q_ndc).permute(0, 2, 1).to(torch.bfloat16)
            z_acc_s1 = zv if z_acc_s1 is None else z_acc_s1 + zv
        zp_s1 = (z_acc_s1 / V).to(torch.bfloat16).cpu()

    dur = time.perf_counter() - t0
    peak_vram = torch.cuda.max_memory_allocated() / (1024 ** 2)

    data = {
        "zg": zg,
        "zp_s1": zp_s1,
        "z_patches_512": z_patches_512,
        "z_patches_1024": z_patches_1024,
        "dino_ptr": dino_ptr,
        "c2w": views["transform_matrix"].cpu(),
        "dist": views["camera_distance"].cpu(),
        "cam_x": views["camera_angle_x"].cpu(),
        "mesh_scale": float(views["mesh_scale"]),
        "duration_sec": round(dur, 2),
        "peak_vram_mb": round(peak_vram, 2),
    }
    torch.save(data, CACHE_DINO)
    print(f"[Step 1 PASS] DINO extraction complete in {dur:.2f}s | Peak VRAM: {peak_vram:.2f} MB | Saved {CACHE_DINO}")


# ============================================================================
# STEP 2: Stage 1 Multi-View Sparse Structure Flow Sampling (12 steps)
# ============================================================================
def step_2_sample_stage1():
    enforce_offline()
    os.environ["ATTN_BACKEND"] = "sdpa"
    os.environ["SPARSE_ATTN_BACKEND"] = "sdpa"
    from pixal3d.models.sparse_structure_flow import SparseStructureFlowModel
    from pixal3d.pipelines.samplers.flow_euler import FlowEulerGuidanceIntervalSampler

    torch.cuda.reset_peak_memory_stats()
    t0 = time.perf_counter()

    cfg_file = SNAPSHOT_DIR / "ss_flow_img_dit_1_3B_64_bf16_mv.json"
    st_file = SNAPSHOT_DIR / "ss_flow_img_dit_1_3B_64_bf16_mv.safetensors"

    with open(cfg_file) as f:
        cfg = json.load(f)

    with torch.device("meta"):
        model = SparseStructureFlowModel(**cfg["args"])

    state_dict = {}
    with safe_open(str(st_file), framework="numpy") as f:
        for k in f.keys():
            arr = f.get_tensor(k)
            t = torch.from_numpy(arr)
            if k.startswith("blocks.") and not any(n in k for n in ["norm", "gamma"]) and t.dtype == torch.float32:
                state_dict[k] = t.to("cuda:0", dtype=torch.bfloat16)
            else:
                state_dict[k] = t.to("cuda:0")
            del arr, t

    model.load_state_dict(state_dict, assign=True, strict=False)
    del state_dict
    torch.cuda.empty_cache()
    model.eval()

    dino_data = torch.load(CACHE_DINO, map_location="cuda:0", weights_only=False)
    zg = dino_data["zg"].to(torch.bfloat16)
    zp_s1 = dino_data["zp_s1"].to(torch.bfloat16)

    cond = {"global": zg, "proj": zp_s1}
    neg_cond = {"global": torch.zeros_like(zg), "proj": torch.zeros_like(zp_s1)}

    torch.manual_seed(42)
    noise = torch.randn(1, 8, 16, 16, 16, device="cuda:0", dtype=torch.float32)

    sampler = FlowEulerGuidanceIntervalSampler(sigma_min=1e-5)
    print("[Step 2] Executing official 12-step Euler flow matching for Stage 1 (Sparse Structure)...")
    z_s = sampler.sample(
        model,
        noise,
        cond=cond,
        neg_cond=neg_cond,
        steps=12,
        guidance_strength=7.5,
        guidance_rescale=0.7,
        guidance_interval=[0.6, 1.0],
        rescale_t=5.0,
        verbose=True,
    ).samples

    dur = time.perf_counter() - t0
    peak_vram = torch.cuda.max_memory_allocated() / (1024 ** 2)

    assert torch.isfinite(z_s).all(), "Stage 1 sampled latent contains NaN/Inf!"
    torch.save(
        {"z_s": z_s.cpu(), "peak_vram_mb": round(peak_vram, 2), "duration_sec": round(dur, 2)},
        CACHE_STAGE1_LATENT,
    )
    print(f"[Step 2 PASS] Stage 1 sampling complete in {dur:.2f}s | Latent shape: {z_s.shape} | Peak VRAM: {peak_vram:.2f} MB")


# ============================================================================
# STEP 3: Sparse Structure Decoding & Active Voxel Coordinate Derivation
# ============================================================================
def step_3_decode_coords():
    enforce_offline()
    from pixal3d.models.sparse_structure_vae import SparseStructureDecoder

    torch.cuda.reset_peak_memory_stats()
    t0 = time.perf_counter()

    dec_json = HF_CKPTS_DIR / "ss_dec_conv3d_16l8_fp16.json"
    dec_st = HF_CKPTS_DIR / "ss_dec_conv3d_16l8_fp16.safetensors"

    with open(dec_json) as f:
        cfg = json.load(f)

    decoder = SparseStructureDecoder(**cfg["args"])
    with safe_open(str(dec_st), framework="numpy") as f:
        state_dict = {k: torch.from_numpy(f.get_tensor(k)).to("cuda:0", dtype=torch.float32) for k in f.keys()}
    decoder.load_state_dict(state_dict)
    decoder = decoder.cuda().eval()

    latent_data = torch.load(CACHE_STAGE1_LATENT, map_location="cuda:0", weights_only=False)
    z_s = latent_data["z_s"].float()

    with torch.no_grad():
        decoded_raw = decoder(z_s)
        decoded = decoded_raw > 0
        active_voxels = decoded.sum().item()
        print(f"[Step 3] Raw decoder output min={decoded_raw.min():.2f}, max={decoded_raw.max():.2f}, active (>0)={active_voxels}")

        if active_voxels < 100:
            thresh = torch.quantile(decoded_raw.flatten(), 0.975)
            decoded = decoded_raw > thresh
            print(f"[Step 3] Threshold adjusted to {thresh:.2f} for robust candidate voxel extraction")

        coords_64 = torch.argwhere(decoded)[:, [0, 2, 3, 4]].int().cpu()

        ratio = decoded.shape[2] // 32
        decoded_32 = torch.nn.functional.max_pool3d(decoded.float(), ratio, ratio, 0) > 0.5
        coords_32 = torch.argwhere(decoded_32)[:, [0, 2, 3, 4]].int().cpu()

    dur = time.perf_counter() - t0
    peak_vram = torch.cuda.max_memory_allocated() / (1024 ** 2)

    print(f"[Step 3] Active Coords 32: {coords_32.shape[0]} voxels (bounds {coords_32[:, 1:].min().item()} to {coords_32[:, 1:].max().item()})")
    print(f"[Step 3] Active Coords 64: {coords_64.shape[0]} voxels (bounds {coords_64[:, 1:].min().item()} to {coords_64[:, 1:].max().item()})")

    torch.save({
        "coords_32": coords_32,
        "coords_64": coords_64,
        "duration_sec": round(dur, 2),
        "peak_vram_mb": round(peak_vram, 2),
    }, CACHE_STAGE1_COORDS)
    print(f"[Step 3 PASS] Coordinates decoded in {dur:.2f}s | Peak VRAM: {peak_vram:.2f} MB")


# ============================================================================
# STEP 4A: Stage 2 NAF 64 Feature Projection on coords_32
# ============================================================================
def step_4a_proj_stage2():
    enforce_offline()
    from pixal3d.trainers.flow_matching.mixins.image_conditioned_proj import (
        compute_relative_calc_mat,
        project_points_to_image_batch,
        sample_features,
    )
    from inference_mv import load_views

    torch.cuda.reset_peak_memory_stats()
    t0 = time.perf_counter()

    dino_data = torch.load(CACHE_DINO, map_location="cpu", weights_only=False)
    coords_data = torch.load(CACHE_STAGE1_COORDS, map_location="cuda:0", weights_only=False)
    coords_32 = coords_data["coords_32"].cuda()

    z_patches_512 = dino_data["z_patches_512"]
    c2w = dino_data["c2w"].cuda()
    dist = dino_data["dist"].cuda()
    cam_x = dino_data["cam_x"].cuda()
    mscale = torch.tensor([dino_data["mesh_scale"]], device="cuda")

    F_mat = torch.tensor([
        [1.0, 0.0, 0.0, 0.0],
        [0.0, 0.0, -1.0, -2.0],
        [0.0, 1.0, 0.0, 0.0],
        [0.0, 0.0, 0.0, 1.0]
    ], device="cuda", dtype=torch.float32)
    calc_mat = compute_relative_calc_mat(c2w, dist, F_mat)

    views = load_views(str(VIEWS_DIR), image_sizes=(512,))
    img512_cpu = views["images"][512][0]
    V = img512_cpu.shape[0]

    naf = torch.hub.load(str(NAF_CACHE), "naf", pretrained=True, trust_repo=True, skip_validation=True, source="local").cuda().eval()
    naf.requires_grad_(False)

    coords_xyz = coords_32[:, 1:].float()
    sparse_norm = -1.0 + 2.0 * coords_xyz / (32 - 1)
    rot = torch.tensor([[1.0, 0.0, 0.0], [0.0, 0.0, -1.0], [0.0, 1.0, 0.0]], device="cuda")
    grid_pts = torch.matmul(sparse_norm, rot.T).unsqueeze(0) / mscale.unsqueeze(-1).unsqueeze(-1) / 2

    z_acc = None
    for v in range(V):
        cmat_v = calc_mat[0, v:v + 1]
        cam_x_v = cam_x[0, v:v + 1]
        img_pts, depth, val_mask = project_points_to_image_batch(grid_pts, cmat_v, cam_x_v, 512)
        q_ndc_fp32 = (img_pts + 0.5) / 512 * 2 - 1
        q_ndc = q_ndc_fp32.to(torch.bfloat16)

        z_patch_v = z_patches_512[v:v + 1].cuda()
        fmap_lr = z_patch_v.permute(0, 3, 1, 2).float()
        z_lr = sample_features(fmap_lr, q_ndc_fp32).permute(0, 2, 1).to(torch.bfloat16)

        lr_bchw = fmap_lr
        img_v = img512_cpu[v:v + 1].cuda().float()
        with torch.no_grad():
            hr_fmap = naf(img_v, lr_bchw, (64, 64)).to(torch.bfloat16)
            z_hr = sample_features(hr_fmap, q_ndc).permute(0, 2, 1)
            del hr_fmap, img_v, z_patch_v, fmap_lr, lr_bchw
            torch.cuda.empty_cache()

        zv = torch.cat([z_lr, z_hr], dim=-1)
        z_acc = zv if z_acc is None else z_acc + zv

    zp_s2 = (z_acc / V).squeeze(0).to(torch.bfloat16).cpu()
    dur = time.perf_counter() - t0
    peak_vram = torch.cuda.max_memory_allocated() / (1024 ** 2)

    torch.save({"zp_s2": zp_s2, "duration_sec": round(dur, 2), "peak_vram_mb": round(peak_vram, 2)}, CACHE_ZP_S2)
    print(f"[Step 4a PASS] NAF 64 projected in {dur:.2f}s | Peak VRAM: {peak_vram:.2f} MB")


# ============================================================================
# STEP 4B: Stage 2 LR Shape 12-Step Sampling (res 32)
# ============================================================================
def step_4b_sample_stage2():
    enforce_offline()
    os.environ["ATTN_BACKEND"] = "sdpa"
    os.environ["SPARSE_ATTN_BACKEND"] = "sdpa"
    import pixal3d.modules.sparse as sp
    from pixal3d.modules.sparse import SparseTensor
    from pixal3d.models.structured_latent_flow import ElasticSLatFlowModel
    from pixal3d.pipelines.samplers.flow_euler import FlowEulerGuidanceIntervalSampler

    torch.cuda.reset_peak_memory_stats()
    t0 = time.perf_counter()

    dino_data = torch.load(CACHE_DINO, map_location="cpu", weights_only=False)
    coords_data = torch.load(CACHE_STAGE1_COORDS, map_location="cuda:0", weights_only=False)
    zp_data = torch.load(CACHE_ZP_S2, map_location="cuda:0", weights_only=False)
    coords_32 = coords_data["coords_32"].cuda()
    N_32 = coords_32.shape[0]

    zg = dino_data["zg"].cuda().to(torch.bfloat16)
    zp_s2 = zp_data["zp_s2"].cuda()

    cfg_file = SNAPSHOT_DIR / "slat_flow_img2shape_dit_1_3B_512_bf16_mv.json"
    st_file = SNAPSHOT_DIR / "slat_flow_img2shape_dit_1_3B_512_bf16_mv.safetensors"

    with open(cfg_file) as f:
        cfg = json.load(f)

    with torch.device("meta"):
        model = ElasticSLatFlowModel(**cfg["args"])

    state_dict = {}
    with safe_open(str(st_file), framework="numpy") as f:
        for k in f.keys():
            arr = f.get_tensor(k)
            t = torch.from_numpy(arr)
            if k.startswith("blocks.") and not any(n in k for n in ["norm", "gamma"]) and t.dtype == torch.float32:
                state_dict[k] = t.to("cuda:0", dtype=torch.bfloat16)
            else:
                state_dict[k] = t.to("cuda:0")
            del arr, t

    model.load_state_dict(state_dict, assign=True, strict=False)
    del state_dict
    torch.cuda.empty_cache()
    model.eval()

    from pixal3d.modules.sparse.attention.rope import SparseRotaryPositionEmbedder
    for m in model.modules():
        if isinstance(m, SparseRotaryPositionEmbedder) or (hasattr(m, "freqs") and getattr(m.freqs, "is_meta", False)):
            freq_dim = m.head_dim // 2 // m.dim
            f_vals = torch.arange(freq_dim, dtype=torch.float32, device="cuda:0") / freq_dim
            m.freqs = m.rope_freq[0] / (m.rope_freq[1] ** f_vals)

    sp.config.set_attn_backend("sdpa")

    torch.manual_seed(42)
    noise = SparseTensor(feats=torch.randn(N_32, 32, device="cuda:0", dtype=torch.float32), coords=coords_32)
    cond = {"global": zg, "proj": SparseTensor(feats=zp_s2, coords=coords_32)}
    neg_cond = {"global": torch.zeros_like(zg), "proj": SparseTensor(feats=torch.zeros_like(zp_s2), coords=coords_32)}

    sampler = FlowEulerGuidanceIntervalSampler(sigma_min=1e-5)
    print(f"[Step 4b] Executing 12-step Euler sampling for Stage 2 (shape_512, N={N_32} active tokens)...")
    slat_512 = sampler.sample(
        model,
        noise,
        cond=cond,
        neg_cond=neg_cond,
        steps=12,
        guidance_strength=7.5,
        guidance_rescale=0.5,
        guidance_interval=[0.6, 1.0],
        rescale_t=3.0,
        verbose=True,
    ).samples

    with open(PIPELINE_JSON_PATH) as f:
        pipe_cfg = json.load(f)["args"]
    std = torch.tensor(pipe_cfg["shape_slat_normalization"]["std"], device="cuda:0")[None]
    mean = torch.tensor(pipe_cfg["shape_slat_normalization"]["mean"], device="cuda:0")[None]
    slat_512 = slat_512 * std + mean

    dur = time.perf_counter() - t0
    peak_vram = torch.cuda.max_memory_allocated() / (1024 ** 2)

    assert torch.isfinite(slat_512.feats).all(), "Stage 2 sampled latent contains NaN/Inf!"
    torch.save({
        "slat_512": SparseTensor(feats=slat_512.feats.cpu(), coords=slat_512.coords.cpu()),
        "duration_sec": round(dur, 2),
        "peak_vram_mb": round(peak_vram, 2),
    }, CACHE_STAGE2_SLAT)
    print(f"[Step 4b PASS] Stage 2 sampled {N_32} tokens in {dur:.2f}s | Peak VRAM: {peak_vram:.2f} MB")


# ============================================================================
# STEP 5: Coordinate Upsampling (Resolution 32 -> 64) via Shape SLat Decoder
# ============================================================================
def step_5_upsample_coords():
    enforce_offline()
    from pixal3d.models.sc_vaes.fdg_vae import FlexiDualGridVaeDecoder

    torch.cuda.reset_peak_memory_stats()
    t0 = time.perf_counter()

    dec_json = HF_CKPTS_DIR / "shape_dec_next_dc_f16c32_fp16.json"
    dec_st = HF_CKPTS_DIR / "shape_dec_next_dc_f16c32_fp16.safetensors"

    with open(dec_json) as f:
        cfg = json.load(f)

    decoder = FlexiDualGridVaeDecoder(**cfg["args"])
    with safe_open(str(dec_st), framework="numpy") as f:
        state_dict = {k: torch.from_numpy(f.get_tensor(k)).to("cuda:0", dtype=torch.float32) for k in f.keys()}
    decoder.load_state_dict(state_dict)
    decoder = decoder.cuda().eval()

    s2_data = torch.load(CACHE_STAGE2_SLAT, map_location="cuda:0", weights_only=False)
    slat_512 = s2_data["slat_512"].cuda()

    with torch.no_grad():
        hr_coords = decoder.upsample(slat_512, upsample_times=4)
        lr_resolution = 512
        grid_res = 64
        quant_coords = torch.cat([
            hr_coords[:, :1],
            ((hr_coords[:, 1:] + 0.5) / lr_resolution * (grid_res - 1)).round().int(),
        ], dim=1)
        coords_hr = quant_coords.unique(dim=0).cpu()

    dur = time.perf_counter() - t0
    peak_vram = torch.cuda.max_memory_allocated() / (1024 ** 2)

    print(f"[Step 5] Upsampled active coordinates: {coords_hr.shape[0]} voxels (bounds {coords_hr[:, 1:].min().item()} to {coords_hr[:, 1:].max().item()})")
    torch.save({
        "coords_hr": coords_hr,
        "duration_sec": round(dur, 2),
        "peak_vram_mb": round(peak_vram, 2),
    }, CACHE_HR_COORDS)
    print(f"[Step 5 PASS] Coordinates upsampled in {dur:.2f}s | Peak VRAM: {peak_vram:.2f} MB")


# ============================================================================
# STEP 6A: Stage 3 NAF 512 Feature Projection on coords_hr
# ============================================================================
def step_6a_proj_stage3():
    enforce_offline()
    from pixal3d.trainers.flow_matching.mixins.image_conditioned_proj import (
        compute_relative_calc_mat,
        project_points_to_image_batch,
        sample_features,
    )
    from inference_mv import load_views

    torch.cuda.reset_peak_memory_stats()
    t0 = time.perf_counter()

    dino_data = torch.load(CACHE_DINO, map_location="cpu", weights_only=False)
    hr_coords_data = torch.load(CACHE_HR_COORDS, map_location="cuda:0", weights_only=False)
    coords_hr = hr_coords_data["coords_hr"].cuda()

    z_patches_1024 = dino_data["z_patches_1024"]
    c2w = dino_data["c2w"].cuda()
    dist = dino_data["dist"].cuda()
    cam_x = dino_data["cam_x"].cuda()
    mscale = torch.tensor([dino_data["mesh_scale"]], device="cuda")

    F_mat = torch.tensor([
        [1.0, 0.0, 0.0, 0.0],
        [0.0, 0.0, -1.0, -2.0],
        [0.0, 1.0, 0.0, 0.0],
        [0.0, 0.0, 0.0, 1.0]
    ], device="cuda", dtype=torch.float32)
    calc_mat = compute_relative_calc_mat(c2w, dist, F_mat)

    views = load_views(str(VIEWS_DIR), image_sizes=(1024,))
    img1024_cpu = views["images"][1024][0]
    V = img1024_cpu.shape[0]

    naf = torch.hub.load(str(NAF_CACHE), "naf", pretrained=True, trust_repo=True, skip_validation=True, source="local").cuda().eval()
    naf.requires_grad_(False)

    coords_xyz = coords_hr[:, 1:].float()
    sparse_norm = -1.0 + 2.0 * coords_xyz / (64 - 1)
    rot = torch.tensor([[1.0, 0.0, 0.0], [0.0, 0.0, -1.0], [0.0, 1.0, 0.0]], device="cuda")
    grid_pts = torch.matmul(sparse_norm, rot.T).unsqueeze(0) / mscale.unsqueeze(-1).unsqueeze(-1) / 2

    z_acc = None
    for v in range(V):
        cmat_v = calc_mat[0, v:v + 1]
        cam_x_v = cam_x[0, v:v + 1]
        img_pts, depth, val_mask = project_points_to_image_batch(grid_pts, cmat_v, cam_x_v, 1024)
        q_ndc_fp32 = (img_pts + 0.5) / 1024 * 2 - 1
        q_ndc = q_ndc_fp32.to(torch.bfloat16)

        z_patch_v = z_patches_1024[v:v + 1].cuda()
        fmap_lr = z_patch_v.permute(0, 3, 1, 2).float()
        z_lr = sample_features(fmap_lr, q_ndc_fp32).permute(0, 2, 1).to(torch.bfloat16)

        lr_bchw = fmap_lr
        img_v = img1024_cpu[v:v + 1].cuda().float()
        with torch.no_grad():
            hr_fmap = naf(img_v, lr_bchw, (512, 512)).to(torch.bfloat16)
            z_hr = sample_features(hr_fmap, q_ndc).permute(0, 2, 1)
            del hr_fmap, img_v, z_patch_v, fmap_lr, lr_bchw
            torch.cuda.empty_cache()

        zv = torch.cat([z_lr, z_hr], dim=-1)
        z_acc = zv if z_acc is None else z_acc + zv

    zp_s3 = (z_acc / V).squeeze(0).to(torch.bfloat16).cpu()
    dur = time.perf_counter() - t0
    peak_vram = torch.cuda.max_memory_allocated() / (1024 ** 2)

    torch.save({"zp_s3": zp_s3, "duration_sec": round(dur, 2), "peak_vram_mb": round(peak_vram, 2)}, CACHE_ZP_S3)
    print(f"[Step 6a PASS] NAF 512 projected in {dur:.2f}s | Peak VRAM: {peak_vram:.2f} MB")


# ============================================================================
# STEP 6B: Stage 3 HR Shape 12-Step Sampling (res 64)
# ============================================================================
def step_6b_sample_stage3():
    enforce_offline()
    os.environ["ATTN_BACKEND"] = "sdpa"
    os.environ["SPARSE_ATTN_BACKEND"] = "sdpa"
    import pixal3d.modules.sparse as sp
    from pixal3d.modules.sparse import SparseTensor
    from pixal3d.models.structured_latent_flow import ElasticSLatFlowModel
    from pixal3d.pipelines.samplers.flow_euler import FlowEulerGuidanceIntervalSampler

    torch.cuda.reset_peak_memory_stats()
    t0 = time.perf_counter()

    dino_data = torch.load(CACHE_DINO, map_location="cpu", weights_only=False)
    hr_coords_data = torch.load(CACHE_HR_COORDS, map_location="cuda:0", weights_only=False)
    zp_data = torch.load(CACHE_ZP_S3, map_location="cuda:0", weights_only=False)
    coords_hr = hr_coords_data["coords_hr"].cuda()
    N_hr = coords_hr.shape[0]

    zg = dino_data["zg"].cuda().to(torch.bfloat16)
    zp_s3 = zp_data["zp_s3"].cuda()

    cfg_file = SNAPSHOT_DIR / "slat_flow_img2shape_dit_1_3B_1024_bf16_mv.json"
    st_file = SNAPSHOT_DIR / "slat_flow_img2shape_dit_1_3B_1024_bf16_mv.safetensors"

    with open(cfg_file) as f:
        cfg = json.load(f)

    with torch.device("meta"):
        model = ElasticSLatFlowModel(**cfg["args"])

    state_dict = {}
    with safe_open(str(st_file), framework="numpy") as f:
        for k in f.keys():
            arr = f.get_tensor(k)
            t = torch.from_numpy(arr)
            if k.startswith("blocks.") and not any(n in k for n in ["norm", "gamma"]) and t.dtype == torch.float32:
                state_dict[k] = t.to("cuda:0", dtype=torch.bfloat16)
            else:
                state_dict[k] = t.to("cuda:0")
            del arr, t

    model.load_state_dict(state_dict, assign=True, strict=False)
    del state_dict
    torch.cuda.empty_cache()
    model.eval()

    from pixal3d.modules.sparse.attention.rope import SparseRotaryPositionEmbedder
    for m in model.modules():
        if isinstance(m, SparseRotaryPositionEmbedder) or (hasattr(m, "freqs") and getattr(m.freqs, "is_meta", False)):
            freq_dim = m.head_dim // 2 // m.dim
            f_vals = torch.arange(freq_dim, dtype=torch.float32, device="cuda:0") / freq_dim
            m.freqs = m.rope_freq[0] / (m.rope_freq[1] ** f_vals)

    sp.config.set_attn_backend("sdpa")

    torch.manual_seed(42)
    noise = SparseTensor(feats=torch.randn(N_hr, 32, device="cuda:0", dtype=torch.float32), coords=coords_hr)
    cond = {"global": zg, "proj": SparseTensor(feats=zp_s3, coords=coords_hr)}
    neg_cond = {"global": torch.zeros_like(zg), "proj": SparseTensor(feats=torch.zeros_like(zp_s3), coords=coords_hr)}

    sampler = FlowEulerGuidanceIntervalSampler(sigma_min=1e-5)
    print(f"[Step 6b] Executing 12-step Euler sampling for Stage 3 (shape_1024, N={N_hr} tokens)...")
    shape_slat = sampler.sample(
        model,
        noise,
        cond=cond,
        neg_cond=neg_cond,
        steps=12,
        guidance_strength=7.5,
        guidance_rescale=0.5,
        guidance_interval=[0.6, 1.0],
        rescale_t=3.0,
        verbose=True,
    ).samples

    with open(PIPELINE_JSON_PATH) as f:
        pipe_cfg = json.load(f)["args"]
    std = torch.tensor(pipe_cfg["shape_slat_normalization"]["std"], device="cuda:0")[None]
    mean = torch.tensor(pipe_cfg["shape_slat_normalization"]["mean"], device="cuda:0")[None]
    shape_slat_unnorm = shape_slat * std + mean

    dur = time.perf_counter() - t0
    peak_vram = torch.cuda.max_memory_allocated() / (1024 ** 2)

    assert torch.isfinite(shape_slat_unnorm.feats).all(), "Stage 3 sampled latent contains NaN/Inf!"
    torch.save({
        "shape_slat": SparseTensor(feats=shape_slat_unnorm.feats.cpu(), coords=shape_slat_unnorm.coords.cpu()),
        "shape_slat_raw": SparseTensor(feats=shape_slat.feats.cpu(), coords=shape_slat.coords.cpu()),
        "duration_sec": round(dur, 2),
        "peak_vram_mb": round(peak_vram, 2),
    }, CACHE_STAGE3_SLAT)
    print(f"[Step 6b PASS] Stage 3 sampled {N_hr} tokens in {dur:.2f}s | Peak VRAM: {peak_vram:.2f} MB")


# ============================================================================
# STEP 7A: Stage 4 Corrected NAF 1024 Feature Projection on coords_hr
# ============================================================================
def step_7a_proj_stage4():
    enforce_offline()
    from pixal3d.trainers.flow_matching.mixins.image_conditioned_proj import (
        compute_relative_calc_mat,
        project_points_to_image_batch,
        sample_features,
    )
    from inference_mv import load_views

    torch.cuda.reset_peak_memory_stats()
    t0 = time.perf_counter()

    dino_data = torch.load(CACHE_DINO, map_location="cpu", weights_only=False)
    hr_coords_data = torch.load(CACHE_HR_COORDS, map_location="cuda:0", weights_only=False)
    coords_hr = hr_coords_data["coords_hr"].cuda()

    z_patches_1024 = dino_data["z_patches_1024"]
    c2w = dino_data["c2w"].cuda()
    dist = dino_data["dist"].cuda()
    cam_x = dino_data["cam_x"].cuda()
    mscale = torch.tensor([dino_data["mesh_scale"]], device="cuda")

    F_mat = torch.tensor([
        [1.0, 0.0, 0.0, 0.0],
        [0.0, 0.0, -1.0, -2.0],
        [0.0, 1.0, 0.0, 0.0],
        [0.0, 0.0, 0.0, 1.0]
    ], device="cuda", dtype=torch.float32)
    calc_mat = compute_relative_calc_mat(c2w, dist, F_mat)

    views = load_views(str(VIEWS_DIR), image_sizes=(1024,))
    img1024_cpu = views["images"][1024][0]
    V = img1024_cpu.shape[0]

    naf = torch.hub.load(str(NAF_CACHE), "naf", pretrained=True, trust_repo=True, skip_validation=True, source="local").cuda().eval()
    naf.requires_grad_(False)

    coords_xyz = coords_hr[:, 1:].float()
    sparse_norm = -1.0 + 2.0 * coords_xyz / (64 - 1)
    rot = torch.tensor([[1.0, 0.0, 0.0], [0.0, 0.0, -1.0], [0.0, 1.0, 0.0]], device="cuda")
    grid_pts = torch.matmul(sparse_norm, rot.T).unsqueeze(0) / mscale.unsqueeze(-1).unsqueeze(-1) / 2

    z_acc = None
    for v in range(V):
        cmat_v = calc_mat[0, v:v + 1]
        cam_x_v = cam_x[0, v:v + 1]
        img_pts, depth, val_mask = project_points_to_image_batch(grid_pts, cmat_v, cam_x_v, 1024)
        q_ndc_fp32 = (img_pts + 0.5) / 1024 * 2 - 1
        q_ndc = q_ndc_fp32.to(torch.bfloat16)

        z_patch_v = z_patches_1024[v:v + 1].cuda()
        fmap_lr = z_patch_v.permute(0, 3, 1, 2).float()
        z_lr = sample_features(fmap_lr, q_ndc_fp32).permute(0, 2, 1).to(torch.bfloat16)

        lr_bchw = fmap_lr
        img_v = img1024_cpu[v:v + 1].cuda().float()
        with torch.no_grad():
            hr_fmap = naf(img_v, lr_bchw, (1024, 1024)).to(torch.bfloat16)
            z_hr = sample_features(hr_fmap, q_ndc).permute(0, 2, 1)
            del hr_fmap, img_v, z_patch_v, fmap_lr, lr_bchw
            torch.cuda.empty_cache()

        zv = torch.cat([z_lr, z_hr], dim=-1)
        z_acc = zv if z_acc is None else z_acc + zv

    zp_s4 = (z_acc / V).squeeze(0).to(torch.bfloat16).cpu()
    dur = time.perf_counter() - t0
    peak_vram = torch.cuda.max_memory_allocated() / (1024 ** 2)

    torch.save({"zp_s4": zp_s4, "duration_sec": round(dur, 2), "peak_vram_mb": round(peak_vram, 2)}, CACHE_ZP_S4)
    print(f"[Step 7a PASS] NAF 1024 projected in {dur:.2f}s | Peak VRAM: {peak_vram:.2f} MB")


# ============================================================================
# STEP 7B: Stage 4 Texture 12-Step Sampling (res 64)
# ============================================================================
def step_7b_sample_stage4():
    enforce_offline()
    os.environ["ATTN_BACKEND"] = "sdpa"
    os.environ["SPARSE_ATTN_BACKEND"] = "sdpa"
    import pixal3d.modules.sparse as sp
    from pixal3d.modules.sparse import SparseTensor
    from pixal3d.models.structured_latent_flow import ElasticSLatFlowModel
    from pixal3d.pipelines.samplers.flow_euler import FlowEulerGuidanceIntervalSampler

    torch.cuda.reset_peak_memory_stats()
    t0 = time.perf_counter()

    dino_data = torch.load(CACHE_DINO, map_location="cpu", weights_only=False)
    hr_coords_data = torch.load(CACHE_HR_COORDS, map_location="cuda:0", weights_only=False)
    s3_data = torch.load(CACHE_STAGE3_SLAT, map_location="cuda:0", weights_only=False)
    zp_data = torch.load(CACHE_ZP_S4, map_location="cuda:0", weights_only=False)

    coords_hr = hr_coords_data["coords_hr"].cuda()
    shape_slat_unnorm = s3_data["shape_slat"].cuda()
    N_hr = coords_hr.shape[0]

    zg = dino_data["zg"].cuda().to(torch.bfloat16)
    zp_s4 = zp_data["zp_s4"].cuda()

    cfg_file = SNAPSHOT_DIR / "slat_flow_imgshape2tex_dit_1_3B_1024_bf16_mv.json"
    st_file = SNAPSHOT_DIR / "slat_flow_imgshape2tex_dit_1_3B_1024_bf16_mv.safetensors"

    with open(cfg_file) as f:
        cfg = json.load(f)

    with torch.device("meta"):
        model = ElasticSLatFlowModel(**cfg["args"])

    state_dict = {}
    with safe_open(str(st_file), framework="numpy") as f:
        for k in f.keys():
            arr = f.get_tensor(k)
            t = torch.from_numpy(arr)
            if k.startswith("blocks.") and not any(n in k for n in ["norm", "gamma"]) and t.dtype == torch.float32:
                state_dict[k] = t.to("cuda:0", dtype=torch.bfloat16)
            else:
                state_dict[k] = t.to("cuda:0")
            del arr, t

    model.load_state_dict(state_dict, assign=True, strict=False)
    del state_dict
    torch.cuda.empty_cache()
    model.eval()

    from pixal3d.modules.sparse.attention.rope import SparseRotaryPositionEmbedder
    for m in model.modules():
        if isinstance(m, SparseRotaryPositionEmbedder) or (hasattr(m, "freqs") and getattr(m.freqs, "is_meta", False)):
            freq_dim = m.head_dim // 2 // m.dim
            f_vals = torch.arange(freq_dim, dtype=torch.float32, device="cuda:0") / freq_dim
            m.freqs = m.rope_freq[0] / (m.rope_freq[1] ** f_vals)

    sp.config.set_attn_backend("sdpa")

    with open(PIPELINE_JSON_PATH) as f:
        pipe_cfg = json.load(f)["args"]
    std_s = torch.tensor(pipe_cfg["shape_slat_normalization"]["std"], device="cuda:0")[None]
    mean_s = torch.tensor(pipe_cfg["shape_slat_normalization"]["mean"], device="cuda:0")[None]
    shape_slat_norm = (shape_slat_unnorm - mean_s) / std_s

    torch.manual_seed(42)
    noise = shape_slat_norm.replace(feats=torch.randn(N_hr, 32, device="cuda:0", dtype=torch.float32))
    cond = {"global": zg, "proj": SparseTensor(feats=zp_s4, coords=coords_hr)}
    neg_cond = {"global": torch.zeros_like(zg), "proj": SparseTensor(feats=torch.zeros_like(zp_s4), coords=coords_hr)}

    sampler = FlowEulerGuidanceIntervalSampler(sigma_min=1e-5)
    print(f"[Step 7b] Executing 12-step Euler sampling for Stage 4 (tex_1024, N={N_hr} tokens)...")
    tex_slat = sampler.sample(
        model,
        noise,
        concat_cond=shape_slat_norm,
        cond=cond,
        neg_cond=neg_cond,
        steps=12,
        guidance_strength=1.0,
        guidance_rescale=0.0,
        guidance_interval=[0.6, 0.9],
        rescale_t=3.0,
        verbose=True,
    ).samples

    std_t = torch.tensor(pipe_cfg["tex_slat_normalization"]["std"], device="cuda:0")[None]
    mean_t = torch.tensor(pipe_cfg["tex_slat_normalization"]["mean"], device="cuda:0")[None]
    tex_slat_unnorm = tex_slat * std_t + mean_t

    dur = time.perf_counter() - t0
    peak_vram = torch.cuda.max_memory_allocated() / (1024 ** 2)

    assert torch.isfinite(tex_slat_unnorm.feats).all(), "Stage 4 sampled latent contains NaN/Inf!"
    torch.save({
        "tex_slat": SparseTensor(feats=tex_slat_unnorm.feats.cpu(), coords=tex_slat_unnorm.coords.cpu()),
        "duration_sec": round(dur, 2),
        "peak_vram_mb": round(peak_vram, 2),
    }, CACHE_STAGE4_SLAT)
    print(f"[Step 7b PASS] Stage 4 sampled {N_hr} texture tokens in {dur:.2f}s | Peak VRAM: {peak_vram:.2f} MB")


# ============================================================================
# STEP 8: Latent Decoding (Mesh & PBR Texture Extraction)
# ============================================================================
def step_8_decode_mesh_texture():
    enforce_offline()
    from pixal3d.models.sc_vaes.fdg_vae import FlexiDualGridVaeDecoder
    from pixal3d.models.sc_vaes.sparse_unet_vae import SparseUnetVaeDecoder

    torch.cuda.reset_peak_memory_stats()
    t0 = time.perf_counter()

    s3_data = torch.load(CACHE_STAGE3_SLAT, map_location="cuda:0", weights_only=False)
    s4_data = torch.load(CACHE_STAGE4_SLAT, map_location="cuda:0", weights_only=False)
    shape_slat = s3_data["shape_slat"].cuda()
    tex_slat = s4_data["tex_slat"].cuda()

    shape_dec_json = HF_CKPTS_DIR / "shape_dec_next_dc_f16c32_fp16.json"
    shape_dec_st = HF_CKPTS_DIR / "shape_dec_next_dc_f16c32_fp16.safetensors"
    with open(shape_dec_json) as f:
        cfg_s = json.load(f)

    shape_decoder = FlexiDualGridVaeDecoder(**cfg_s["args"])
    with safe_open(str(shape_dec_st), framework="numpy") as f:
        state_dict_s = {k: torch.from_numpy(f.get_tensor(k)).to("cuda:0", dtype=torch.float32) for k in f.keys()}
    shape_decoder.load_state_dict(state_dict_s)
    shape_decoder = shape_decoder.cuda().eval()
    shape_decoder.set_resolution(1024)

    print("[Step 8] Decoding mesh geometry via FlexiDualGridVaeDecoder...")
    with torch.no_grad():
        mesh_list, subs = shape_decoder(shape_slat, return_subs=True)
    del shape_decoder, state_dict_s
    torch.cuda.empty_cache()

    mesh = mesh_list[0]
    print(f"[Step 8] Extracted Mesh: {mesh.vertices.shape[0]} vertices, {mesh.faces.shape[0]} faces")

    tex_dec_json = HF_CKPTS_DIR / "tex_dec_next_dc_f16c32_fp16.json"
    tex_dec_st = HF_CKPTS_DIR / "tex_dec_next_dc_f16c32_fp16.safetensors"
    with open(tex_dec_json) as f:
        cfg_t = json.load(f)

    tex_decoder = SparseUnetVaeDecoder(**cfg_t["args"])
    with safe_open(str(tex_dec_st), framework="numpy") as f:
        state_dict_t = {k: torch.from_numpy(f.get_tensor(k)).to("cuda:0", dtype=torch.float32) for k in f.keys()}
    tex_decoder.load_state_dict(state_dict_t)
    tex_decoder = tex_decoder.cuda().eval()

    print("[Step 8] Decoding PBR texture attributes via SparseUnetVaeDecoder...")
    with torch.no_grad():
        tex_voxels = tex_decoder(tex_slat, guide_subs=subs) * 0.5 + 0.5
    del tex_decoder, state_dict_t
    torch.cuda.empty_cache()

    dur = time.perf_counter() - t0
    peak_vram = torch.cuda.max_memory_allocated() / (1024 ** 2)

    torch.save({
        "vertices": mesh.vertices.cpu(),
        "faces": mesh.faces.cpu(),
        "attrs": tex_voxels.feats.cpu(),
        "coords": tex_voxels.coords[:, -3:].cpu(),
        "duration_sec": round(dur, 2),
        "peak_vram_mb": round(peak_vram, 2),
    }, CACHE_DECODED_MESH)
    print(f"[Step 8 PASS] Decoded mesh & texture in {dur:.2f}s | Vertices: {mesh.vertices.shape[0]} | Faces: {mesh.faces.shape[0]} | Peak VRAM: {peak_vram:.2f} MB")


# ============================================================================
# STEP 9: GLB Export & Final Validation
# ============================================================================
def step_9_export_glb():
    enforce_offline()
    import o_voxel

    t0 = time.perf_counter()
    mesh_data = torch.load(CACHE_DECODED_MESH, map_location="cpu", weights_only=False)

    vertices = mesh_data["vertices"].cuda()
    faces = mesh_data["faces"].cuda()
    attrs = mesh_data["attrs"].cuda()
    coords = mesh_data["coords"].cuda()[:, -3:]

    pbr_attr_layout = {
        "base_color": slice(0, 3),
        "metallic": slice(3, 4),
        "roughness": slice(4, 5),
        "alpha": slice(5, 6),
    }

    print("[Step 9] Exporting GLB with PBR materials via o_voxel.postprocess.to_glb...")
    glb = o_voxel.postprocess.to_glb(
        vertices=vertices,
        faces=faces,
        attr_volume=attrs,
        coords=coords,
        attr_layout=pbr_attr_layout,
        grid_size=1024,
        aabb=[[-0.5, -0.5, -0.5], [0.5, 0.5, 0.5]],
        decimation_target=100000,
        texture_size=2048,
        remesh=True,
        remesh_band=1,
        remesh_project=0,
        use_tqdm=True,
    )

    rot = np.array([
        [-1, 0, 0, 0],
        [0, 0, -1, 0],
        [0, -1, 0, 0],
        [0, 0, 0, 1],
    ], dtype=np.float64)
    glb.apply_transform(rot)

    OUTPUT_GLB.parent.mkdir(parents=True, exist_ok=True)
    glb.export(str(OUTPUT_GLB), extension_webp=True)

    dur = time.perf_counter() - t0
    glb_size_bytes = OUTPUT_GLB.stat().st_size
    glb_size_mb = glb_size_bytes / (1024 ** 2)

    print(f"\n[Step 9 PASS] GLB exported successfully to: {OUTPUT_GLB}")
    print(f"  File size: {glb_size_mb:.2f} MB ({glb_size_bytes} bytes)")
    print(f"  Vertices:  {len(glb.vertices)}")
    print(f"  Faces:     {len(glb.faces)}")
    print(f"  Export duration: {dur:.2f}s")


STEPS: List[Tuple[str, Callable[[], None], str, Path]] = [
    ("step_1_dino_ss", step_1_dino_extraction, "1. DINO Feature Extraction & SS Dense Proj", CACHE_DINO),
    ("step_2_sample_ss", step_2_sample_stage1, "2. Stage 1 Sparse Structure 12-Step Euler Sampling", CACHE_STAGE1_LATENT),
    ("step_3_decode_ss_coords", step_3_decode_coords, "3. SS Latent Decoding & Coordinate Derivation", CACHE_STAGE1_COORDS),
    ("step_4a_proj_shape_512", step_4a_proj_stage2, "4a. Stage 2 NAF 64 Feature Projection (res 32)", CACHE_ZP_S2),
    ("step_4b_sample_shape_512", step_4b_sample_stage2, "4b. Stage 2 LR Shape 12-Step Sampling (res 32)", CACHE_STAGE2_SLAT),
    ("step_5_upsample_coords", step_5_upsample_coords, "5. Shape SLat Coordinate Upsampling (res 64)", CACHE_HR_COORDS),
    ("step_6a_proj_shape_1024", step_6a_proj_stage3, "6a. Stage 3 NAF 512 Feature Projection (res 64)", CACHE_ZP_S3),
    ("step_6b_sample_shape_1024", step_6b_sample_stage3, "6b. Stage 3 HR Shape 12-Step Sampling (res 64)", CACHE_STAGE3_SLAT),
    ("step_7a_proj_tex_1024", step_7a_proj_stage4, "7a. Stage 4 NAF 1024 Feature Projection", CACHE_ZP_S4),
    ("step_7b_sample_tex_1024", step_7b_sample_stage4, "7b. Stage 4 Texture 12-Step Sampling (res 64)", CACHE_STAGE4_SLAT),
    ("step_8_decode_mesh_texture", step_8_decode_mesh_texture, "8. Mesh Geometry & PBR Texture Decoding", CACHE_DECODED_MESH),
    ("step_9_export_glb", step_9_export_glb, "9. GLB Postprocessing & Export", OUTPUT_GLB),
]


def run_step(step_id: str) -> None:
    """Executes a single multi-view pipeline step by ID."""
    for s_id, s_func, _, _ in STEPS:
        if s_id == step_id or s_id.startswith(f"step_{step_id}_") or s_id == f"step_{step_id}":
            s_func()
            return
    raise ValueError(f"Unknown Pixal3D MV step: {step_id}")


def main():
    parser = argparse.ArgumentParser(description="Pixal3D Multi-View sequential production step runner")
    parser.add_argument("--step", required=True, help="Step identifier to execute (e.g. step_1_dino_ss)")
    args = parser.parse_args()
    try:
        run_step(args.step)
    except ValueError as err:
        print(str(err))
        sys.exit(1)


if __name__ == "__main__":
    main()
