# Environment Setup & Reproducibility Guide (Windows 11 / RTX 4060 8 GB)

## Verified Target Environment

- **OS:** Windows 11 (x64)
- **GPU:** NVIDIA GeForce RTX 4060 Laptop GPU (8,188 MiB VRAM, NVIDIA Driver `>= 560+`, verified on `610.91`)
- **System Memory:** 15.29 GiB physical RAM (+ sufficient Windows commit headroom for Pixal3D / Zero123++)
- **Python:** `3.13.0` (64-bit) inside `backend/venv`
- **Node.js / npm:** Node `v24.12.0` (`>=20 <25`), npm `11.6.2` (`>=10`)

## 1. Backend Virtual Environment & CUDA 12.6 PyTorch

Do not blindly run `pip install --upgrade`; preserve the verified compatible versions below:

```powershell
# From repository root:
py -3.13 -m venv backend\venv
backend\venv\Scripts\python.exe -m pip install --upgrade pip==25.*

# Step 1: Install exact CUDA 12.6 PyTorch + TorchVision build
backend\venv\Scripts\python.exe -m pip install torch==2.10.0+cu126 torchvision==0.25.0+cu126 --index-url https://download.pytorch.org/whl/cu126

# Step 2: Install local Pixal3D / TRELLIS.2 CUDA wheels (matching cp313 + win_amd64)
backend\venv\Scripts\python.exe -m pip install `
  .\standalone_pixal3d\wheels\cumesh-0.0.1-cp313-cp313-win_amd64.whl `
  .\standalone_pixal3d\wheels\flex_gemm-1.0.0-cp313-cp313-win_amd64.whl `
  .\standalone_pixal3d\wheels\natten-0.21.6-cp313-cp313-win_amd64.whl `
  .\standalone_pixal3d\wheels\nvdiffrast-0.4.0-cp313-cp313-win_amd64.whl `
  .\standalone_pixal3d\wheels\o_voxel-0.0.1-cp313-cp313-win_amd64.whl

# Step 3: Install exact pinned backend dependencies & Playwright Chromium
cd backend
.\venv\Scripts\python.exe -m pip install -r requirements-lock.txt
.\venv\Scripts\python.exe -m playwright install chromium
```

Verify CUDA availability without launching inference:

```powershell
backend\venv\Scripts\python.exe -c "import torch; print(torch.__version__, torch.version.cuda, torch.cuda.is_available(), torch.cuda.get_device_name(0))"
```

Expected output: `2.10.0+cu126 12.6 True NVIDIA GeForce RTX 4060 Laptop GPU`

## 2. External Model Revisions (Pinned)

- `TencentARC/Pixal3D`: `b0cb2e1b794cab9aa0ac38a95d794a4d9337437f`
- `sudo-ai/zero123plus-v1.1`: `36df7de980afd15f80b2e1a4e9a920d7020e2654` (`YATZAR_ZERO123_REVISION`)
- `sudo-ai/zero123plus-pipeline`: `983e66d28a3637ddd8e3e2fd8165cdff32230872` (`YATZAR_ZERO123_PIPELINE_REVISION`)
- `Ruicheng/moge-2-vitl`: `ada3ac186c52eb78737e0f0053bdbe702e58e8cb`
- `camenduru/dinov3-vitl16-pretrain-lvd1689m`: `3c276edd87d6f6e569ff0c4400e086807d0f3881` (`PIXAL3D_DINO_SNAPSHOT`)
- `facebookresearch/dinov2`: `dinov2_vits14`

## 3. Reproducible Frontend Installation

Use `npm ci` (honoring exact versions in `frontend/package-lock.json`):

```powershell
cd frontend
npm ci
npm run lint
npm run build
```

## 4. Starting Servers Safely

```powershell
# Backend (defaults cleanly to host=127.0.0.1, port=5000, debug=false)
backend\venv\Scripts\python.exe backend\app.py

# Frontend (runs on http://localhost:5173, permitted by default YATZAR_CORS_ORIGINS)
npm --prefix frontend run dev
```
