"""Throwaway: mask width statistics for a job folder (delete after use)."""
import glob
import os
import sys

import numpy as np
from PIL import Image

import main

JOB = sys.argv[1] if len(sys.argv) > 1 else "c9ace7b4b58b"
files = sorted(glob.glob(os.path.join("uploads", "jobs", JOB, "images", "*.png")))
print("views:", len(files))
rows = []
for i, p in enumerate(files):
    im = Image.open(p).convert("RGB")
    mask, rgb = main.segment_object(im, 0.0, print)
    ys, xs = np.where(mask)
    w = int(xs.max() - xs.min() + 1) if len(xs) else 0
    h = int(ys.max() - ys.min() + 1) if len(ys) else 0
    fill = mask.sum() / max(w * h, 1)
    print(f"view{i} cover={100 * mask.mean():5.1f}% w={w:3d} h={h:3d} aspect={w / max(h, 1):.2f} fill={fill:.2f}")
    over = rgb.copy()
    over[mask] = over[mask] * 0.45 + np.array([255, 0, 0]) * 0.55
    rows.append(np.concatenate([np.asarray(im.resize((300, 300))), over.astype(np.uint8)], 1))
Image.fromarray(np.concatenate(rows, 0)).save("_diag_masks.png")
print("wrote _diag_masks.png")
