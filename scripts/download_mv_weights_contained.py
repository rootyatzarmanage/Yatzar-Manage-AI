"""
Resource-Contained, Resumable Checkpoint Downloader for Pixal3D Multi-View Weights.

Strict Architectural & Safety Principles:
1. TARGET CONTAINMENT: All new downloads, chunks, and temp files are written
   EXCLUSIVELY to E:\\hf_cache.
2. C: DRIVE IMMUNITY: Environment variables (HF_HOME, TMP, TEMP, TMPDIR) are
   strictly redirected to E:\\hf_cache\\tmp. If Drive C: free space drops by more
   than 100 MB from baseline, the process triggers an immediate hard abort.
3. E: DRIVE SAFETY FLOOR: If Drive E: free space falls below 50.0 GB, execution
   immediately halts.
4. ATOMIC PROMOTION: Files are written to <filename>.part and only renamed to
   <filename> via os.replace() AFTER complete size and SHA-256 verification.
5. RESUMABILITY WITH CONTENT-RANGE VALIDATION: Existing .part files resume via
   HTTP Range headers ('Range: bytes={offset}-'). When HTTP 206 is returned,
   the Content-Range header is strictly validated to ensure the server starts
   at the exact requested offset and matches the expected total size.
6. HTTP 200 FALLBACK: If the server returns HTTP 200 (ignoring Range), the
   transfer safely restarts from byte 0 in overwrite mode without file corruption.
7. PRESERVATION OF EXISTING VERIFIED ASSETS: If a target file already exists and
   both its size and SHA-256 match, it is immediately preserved without network calls.
8. ZERO DUPLICATION: Shared single-view decoders and visual backbones on Drive C:
   are accessed in READ-ONLY mode. They are never copied or duplicated to Drive E:.
9. STANDALONE & SAFE: Uses direct HTTP streaming via requests; bypasses implicit
   Hugging Face hub cache writes to user profile.
10. DRY-RUN BY DEFAULT: Script operates in inspection mode unless --execute is passed.
"""

import os
import sys
from pathlib import Path

# ==============================================================================
# 1. EARLY ENVIRONMENT REDIRECTION (MUST EXECUTE BEFORE TEMPFILE/LIBS)
# ==============================================================================
TARGET_ROOT_DIR = Path("E:/hf_cache").resolve()
TARGET_TMP_DIR = (TARGET_ROOT_DIR / "tmp").resolve()
TARGET_HUB_DIR = (TARGET_ROOT_DIR / "hub").resolve()

# Establish isolated environment variables
os.environ["HF_HOME"] = str(TARGET_ROOT_DIR)
os.environ["HF_HUB_CACHE"] = str(TARGET_HUB_DIR)
os.environ["TMP"] = str(TARGET_TMP_DIR)
os.environ["TEMP"] = str(TARGET_TMP_DIR)
os.environ["TMPDIR"] = str(TARGET_TMP_DIR)

# Ensure target directories exist on Drive E:
TARGET_TMP_DIR.mkdir(parents=True, exist_ok=True)
TARGET_HUB_DIR.mkdir(parents=True, exist_ok=True)

# Standard library imports
import time
import json
import hashlib
import argparse
import tempfile
from typing import Optional, Tuple
import psutil
import requests

# ==============================================================================
# 2. PINNED MANIFEST & REMOTE REVISION SPECIFICATION
# ==============================================================================
REPO_ID = "TencentARC/Pixal3D"
REPO_COMMIT = "b0cb2e1b794cab9aa0ac38a95d794a4d9337437f"
BASE_RESOLVE_URL = f"https://huggingface.co/{REPO_ID}/resolve/{REPO_COMMIT}"

# Exact remote metadata queried directly from Hugging Face Git LFS tree
CHECKPOINTS_MANIFEST = [
    {
        "rel_path": "pipeline_mv.json",
        "expected_size": 6036,
        "is_lfs": False,
        "expected_sha256": None,
        "description": "Multi-view pipeline configuration map",
    },
    {
        "rel_path": "ckpts/ss_flow_img_dit_1_3B_64_bf16_mv.json",
        "expected_size": 503,
        "is_lfs": False,
        "expected_sha256": None,
        "description": "Sparse structure MV DiT config",
    },
    {
        "rel_path": "ckpts/ss_flow_img_dit_1_3B_64_bf16_mv.safetensors",
        "expected_size": 5359822584,
        "is_lfs": True,
        "expected_sha256": "e7ce63050e317cff70ed2c6dfcc549e668cd948c47347f31985fd4996b4ce5a6",
        "description": "Sparse structure flow MV DiT (1.34B parameters)",
    },
    {
        "rel_path": "ckpts/slat_flow_img2shape_dit_1_3B_512_bf16_mv.json",
        "expected_size": 535,
        "is_lfs": False,
        "expected_sha256": None,
        "description": "Coarse shape 512 MV DiT config",
    },
    {
        "rel_path": "ckpts/slat_flow_img2shape_dit_1_3B_512_bf16_mv.safetensors",
        "expected_size": 5546764048,
        "is_lfs": True,
        "expected_sha256": "043a0d7fc7ee81792fcb22f836c91f5aaf69f4fda15e25c38488db13dd7b77ec",
        "description": "Coarse shape flow MV DiT 512 (1.34B parameters)",
    },
    {
        "rel_path": "ckpts/slat_flow_img2shape_dit_1_3B_1024_bf16_mv.json",
        "expected_size": 535,
        "is_lfs": False,
        "expected_sha256": None,
        "description": "Fine shape 1024 MV DiT config",
    },
    {
        "rel_path": "ckpts/slat_flow_img2shape_dit_1_3B_1024_bf16_mv.safetensors",
        "expected_size": 5546764048,
        "is_lfs": True,
        "expected_sha256": "37b75c8f0f089a7e3e825dec035ac83b9c989efd14d0c8ada6a620d2be561c71",
        "description": "Fine shape flow MV DiT 1024 (1.34B parameters)",
    },
    {
        "rel_path": "ckpts/slat_flow_imgshape2tex_dit_1_3B_1024_bf16_mv.json",
        "expected_size": 535,
        "is_lfs": False,
        "expected_sha256": None,
        "description": "Neural texture 1024 MV DiT config",
    },
    {
        "rel_path": "ckpts/slat_flow_imgshape2tex_dit_1_3B_1024_bf16_mv.safetensors",
        "expected_size": 5546960656,
        "is_lfs": True,
        "expected_sha256": "887fed6155fea44afbdab7130858984765d04a5b809b0993db0d3f0195060d86",
        "description": "Neural texture flow MV DiT 1024 (1.34B parameters)",
    },
]

TOTAL_EXPECTED_BYTES = sum(item["expected_size"] for item in CHECKPOINTS_MANIFEST)
MANIFEST_OUTPUT_PATH = TARGET_ROOT_DIR / "pixal3d_mv_download_manifest.json"

# ==============================================================================
# 3. SAFETY INTERLOCKS & DISK GUARD
# ==============================================================================
class DiskGuard:
    """
    Continuous hardware monitor enforcing Drive C: immunity and Drive E: floor.
    """
    def __init__(self, max_c_loss_bytes: int = 104_857_600, min_e_free_bytes: int = 53_687_091_200):
        self.c_baseline = self.get_free_space("C")
        self.e_baseline = self.get_free_space("E")
        self.max_c_loss = max_c_loss_bytes  # 100 MB maximum permitted drop on C:
        self.min_e_free = min_e_free_bytes  # 50.0 GB minimum safety floor on E:

    @staticmethod
    def get_free_space(drive_letter: str) -> int:
        return psutil.disk_usage(f"{drive_letter}:\\").free

    def check(self, context: str = ""):
        current_c = self.get_free_space("C")
        current_e = self.get_free_space("E")
        c_loss = self.c_baseline - current_c

        if c_loss > self.max_c_loss:
            raise RuntimeError(
                f"\n[HARD ABORT - C: DRIVE VIOLATION]\n"
                f"Context: {context}\n"
                f"Drive C: free space decreased by {c_loss / (1024 * 1024):.2f} MB!\n"
                f"Baseline C: Free: {self.c_baseline / (1024**3):.3f} GB\n"
                f"Current C: Free:  {current_c / (1024**3):.3f} GB\n"
                f"Allowed Delta:    {self.max_c_loss / (1024 * 1024):.1f} MB\n"
                f"Execution halted immediately to protect host OS integrity."
            )

        if current_e < self.min_e_free:
            raise RuntimeError(
                f"\n[HARD ABORT - E: DRIVE SAFETY FLOOR REACHED]\n"
                f"Context: {context}\n"
                f"Drive E: free space fell to {current_e / (1024**3):.2f} GB!\n"
                f"Minimum Permitted Floor: {self.min_e_free / (1024**3):.2f} GB\n"
                f"Execution halted immediately to prevent disk exhaustion."
            )

    def summary(self) -> dict:
        cur_c = self.get_free_space("C")
        cur_e = self.get_free_space("E")
        return {
            "c_baseline_bytes": self.c_baseline,
            "c_current_bytes": cur_c,
            "c_delta_mb": round((self.c_baseline - cur_c) / (1024 * 1024), 2),
            "e_baseline_bytes": self.e_baseline,
            "e_current_bytes": cur_e,
            "e_delta_gb": round((self.e_baseline - cur_e) / (1024**3), 3),
            "e_free_gb": round(cur_e / (1024**3), 2),
        }


def verify_containment_preflight():
    r"""
    Verifies that system tempfile and target paths strictly resolve under E:\hf_cache.
    """
    resolved_tmp = Path(tempfile.gettempdir()).resolve()
    resolved_target_root = TARGET_ROOT_DIR.resolve()

    # Verify temp directory is on Drive E:
    try:
        resolved_tmp.relative_to(resolved_target_root)
    except ValueError:
        raise RuntimeError(
            f"FATAL PREFLIGHT ERROR: tempfile.gettempdir() resolved to '{resolved_tmp}', "
            f"which is outside '{resolved_target_root}'! Refusing to proceed."
        )

    # Verify target root is on Drive E:
    drive_root = resolved_target_root.drive.upper()
    if drive_root != "E:":
        raise RuntimeError(
            f"FATAL PREFLIGHT ERROR: TARGET_ROOT_DIR drive is '{drive_root}', expected 'E:'. "
            f"Refusing to proceed."
        )


def get_target_file_path(rel_path: str, target_root: Optional[Path] = None) -> Path:
    r"""
    Resolves the canonical local path under target root (default E:\hf_cache), asserting strict containment.
    """
    base_root = (target_root or TARGET_ROOT_DIR).resolve()
    base_hub = base_root / "hub"
    repo_folder = f"models--{REPO_ID.replace('/', '--')}"
    snapshot_dir = base_hub / repo_folder / "snapshots" / REPO_COMMIT
    target_path = (snapshot_dir / rel_path).resolve()

    try:
        target_path.relative_to(base_root)
    except ValueError:
        raise RuntimeError(
            f"FATAL PATH ESCAPE: Target path '{target_path}' escapes root '{base_root}'!"
        )

    return target_path


# ==============================================================================
# 4. HASHING, RANGE PARSING & DUAL-CACHE RESOLUTION HELPERS
# ==============================================================================
def parse_content_range(content_range_header: Optional[str]) -> Tuple[Optional[int], Optional[int], Optional[int]]:
    """
    Parses an HTTP 'Content-Range' response header: 'bytes <start>-<end>/<total>'.
    Returns (start_byte, end_byte, total_bytes).
    Returns (None, None, None) if missing, malformed, or invalid.
    """
    if not content_range_header or not isinstance(content_range_header, str):
        return None, None, None

    header = content_range_header.strip()
    if not header.lower().startswith("bytes "):
        return None, None, None

    range_spec = header[6:].strip()
    try:
        bytes_part, total_part = range_spec.split("/", 1)
        start_str, end_str = bytes_part.split("-", 1)
        start_byte = int(start_str.strip())
        end_byte = int(end_str.strip())
        total_part_clean = total_part.strip()
        total_bytes = int(total_part_clean) if total_part_clean != "*" else None
        return start_byte, end_byte, total_bytes
    except Exception:
        return None, None, None


def compute_sha256(file_path: Path, chunk_size: int = 8 * 1024 * 1024) -> str:
    """
    Computes SHA-256 digest in 8 MB chunks with minimal RAM overhead.
    """
    hasher = hashlib.sha256()
    with open(file_path, "rb") as f:
        while chunk := f.read(chunk_size):
            hasher.update(chunk)
    return hasher.hexdigest()


def resolve_asset_dual_cache(rel_path: str) -> Path:
    """
    Read-only dual-cache asset resolution helper.
    Checks Drive E: target cache first; falls back to existing Drive C: cache.
    NEVER copies files between drives; preserves Drive C: in read-only state.
    """
    repo_folder = f"models--{REPO_ID.replace('/', '--')}"
    search_roots = [
        TARGET_HUB_DIR / repo_folder / "snapshots" / REPO_COMMIT,
        Path(os.environ.get("USERPROFILE", "C:/Users/Sanjay")) / ".cache" / "huggingface" / "hub" / repo_folder / "snapshots" / REPO_COMMIT,
    ]
    for root in search_roots:
        cand = (root / rel_path).resolve()
        if cand.exists():
            return cand

    raise FileNotFoundError(f"Asset '{rel_path}' not found across any local cache roots.")


# ==============================================================================
# 5. SERIAL RESUMABLE DOWNLOAD ENGINE
# ==============================================================================
def download_single_file(
    item: dict,
    disk_guard: DiskGuard,
    chunk_size: int = 8 * 1024 * 1024,
    target_root: Optional[Path] = None,
) -> dict:
    """
    Downloads a single checkpoint file strictly serially with validated HTTP Range resume
    and atomic promotion via .part file staging.
    """
    rel_path = item["rel_path"]
    expected_size = item["expected_size"]
    expected_sha256 = item["expected_sha256"]
    is_lfs = item.get("is_lfs", False)
    url = f"{BASE_RESOLVE_URL}/{rel_path}"

    target_path = get_target_file_path(rel_path, target_root=target_root)
    part_path = target_path.with_suffix(target_path.suffix + ".part")

    target_path.parent.mkdir(parents=True, exist_ok=True)
    part_path.parent.mkdir(parents=True, exist_ok=True)

    print("-" * 70)
    print(f"[File] {rel_path} ({expected_size / (1024**2):.2f} MB)")
    print(f"       Target: {target_path}")

    # Check if final file is already present and fully verified
    if target_path.exists():
        actual_size = target_path.stat().st_size
        if actual_size == expected_size:
            print(f"       File already present with matching size ({actual_size} bytes). Verifying SHA-256...")
            if expected_sha256:
                actual_sha = compute_sha256(target_path)
                if actual_sha == expected_sha256:
                    print(f"       [VERIFIED] SHA-256 match: {actual_sha[:16]}... Skipping download.")
                    return {
                        "rel_path": rel_path,
                        "local_path": str(target_path),
                        "status": "ALREADY_VERIFIED",
                        "size_bytes": actual_size,
                        "sha256": actual_sha,
                    }
                else:
                    print(f"       [CORRUPT] Existing file SHA-256 mismatch! Re-downloading...")
                    target_path.unlink()
            else:
                print("       [VERIFIED] Size match (non-LFS file). Skipping download.")
                return {
                    "rel_path": rel_path,
                    "local_path": str(target_path),
                    "status": "ALREADY_VERIFIED",
                    "size_bytes": actual_size,
                    "sha256": None,
                }
        else:
            print(f"       Existing file size mismatch ({actual_size} != {expected_size}). Re-downloading...")
            target_path.unlink()

    # Inspect partial download state
    resume_offset = 0
    if part_path.exists():
        part_size = part_path.stat().st_size
        if part_size == expected_size:
            print(f"       Found complete .part file ({part_size} bytes). Validating...")
            if expected_sha256:
                actual_sha = compute_sha256(part_path)
                if actual_sha == expected_sha256:
                    print("       [VERIFIED] Promoting valid .part file to final destination...")
                    os.replace(part_path, target_path)
                    return {
                        "rel_path": rel_path,
                        "local_path": str(target_path),
                        "status": "PROMOTED_FROM_PART",
                        "size_bytes": part_size,
                        "sha256": actual_sha,
                    }
                else:
                    print("       .part file SHA-256 mismatch. Truncating and restarting from byte 0...")
                    part_path.unlink()
            else:
                os.replace(part_path, target_path)
                return {
                    "rel_path": rel_path,
                    "local_path": str(target_path),
                    "status": "PROMOTED_FROM_PART",
                    "size_bytes": part_size,
                    "sha256": None,
                }
        elif 0 < part_size < expected_size:
            resume_offset = part_size
            print(f"       Resuming from byte {resume_offset} ({resume_offset / (1024**2):.2f} MB already downloaded)...")
        elif part_size == 0:
            resume_offset = 0
            print("       Found empty (0-byte) .part file. Starting download from byte 0...")
        else:
            print(f"       Oversized .part file ({part_size} > {expected_size}). Deleting and restarting...")
            part_path.unlink()

    # Setup HTTP request with Range support
    headers = {"User-Agent": "Yatzar-Contained-Downloader/1.0"}
    if resume_offset > 0:
        headers["Range"] = f"bytes={resume_offset}-"

    disk_guard.check(context=f"Pre-download check for {rel_path}")

    # Stream download with requests
    t_start = time.perf_counter()
    bytes_downloaded_session = 0
    bytes_since_last_disk_check = 0

    with requests.get(url, headers=headers, stream=True, timeout=(15, 60)) as resp:
        if resume_offset > 0 and resp.status_code == 206:
            # Validate Content-Range header
            content_range = resp.headers.get("Content-Range", "")
            start_b, end_b, total_b = parse_content_range(content_range)

            if start_b is None or start_b != resume_offset:
                raise RuntimeError(
                    f"\n[DOWNLOAD INTEGRITY ERROR - INVALID CONTENT-RANGE]\n"
                    f"File:                 {rel_path}\n"
                    f"Requested Start Byte: {resume_offset}\n"
                    f"Content-Range Header: '{content_range}'\n"
                    f"Parsed Start Byte:    {start_b}\n"
                    f"Action: Aborting download immediately without appending corrupt bytes to .part file."
                )

            if total_b is not None and total_b != expected_size:
                raise RuntimeError(
                    f"\n[DOWNLOAD INTEGRITY ERROR - CONTENT-RANGE TOTAL MISMATCH]\n"
                    f"File:                 {rel_path}\n"
                    f"Expected Total Size:  {expected_size}\n"
                    f"Content-Range Header: '{content_range}'\n"
                    f"Parsed Total Size:    {total_b}\n"
                    f"Action: Aborting download immediately without appending corrupt bytes to .part file."
                )

            open_mode = "ab"
            print(f"       HTTP 206 Partial Content verified (Content-Range: {content_range}). Appending to {part_path.name}...")
        elif resp.status_code == 200:
            open_mode = "wb"
            if resume_offset > 0:
                print("       HTTP 200 OK received (server ignored Range header). Overwriting from byte 0...")
                resume_offset = 0
            else:
                print(f"       HTTP 200 OK confirmed. Streaming to {part_path.name}...")
        else:
            resp.raise_for_status()

        with open(part_path, open_mode) as f:
            for chunk in resp.iter_content(chunk_size=chunk_size):
                if not chunk:
                    continue
                f.write(chunk)
                chunk_len = len(chunk)
                bytes_downloaded_session += chunk_len
                bytes_since_last_disk_check += chunk_len

                # Check disk interlocks every ~100 MB written
                if bytes_since_last_disk_check >= 100 * 1024 * 1024:
                    disk_guard.check(context=f"Streaming {rel_path} (+{bytes_downloaded_session / (1024**2):.1f} MB)")
                    bytes_since_last_disk_check = 0
            f.flush()

    # Final disk safety check after stream completion
    disk_guard.check(context=f"Post-stream check for {rel_path}")

    # Validate final received size
    final_part_size = part_path.stat().st_size
    if final_part_size != expected_size:
        c_cur = disk_guard.get_free_space("C") / (1024**3)
        e_cur = disk_guard.get_free_space("E") / (1024**3)
        raise RuntimeError(
            f"\n[DOWNLOAD INTEGRITY ERROR - SIZE MISMATCH]\n"
            f"File:          {rel_path}\n"
            f"Expected Size: {expected_size} bytes\n"
            f"Actual Size:   {final_part_size} bytes\n"
            f"Current C: Free: {c_cur:.3f} GB\n"
            f"Current E: Free: {e_cur:.3f} GB\n"
            f"Action: Refusing promotion. Invalid .part file retained for resumable continuation."
        )

    # Validate SHA-256 for LFS files (mandatory for large checkpoints)
    actual_sha = None
    if expected_sha256:
        print("       Computing full SHA-256 checksum...")
        actual_sha = compute_sha256(part_path)
        if actual_sha != expected_sha256:
            c_cur = disk_guard.get_free_space("C") / (1024**3)
            e_cur = disk_guard.get_free_space("E") / (1024**3)
            raise RuntimeError(
                f"\n[DOWNLOAD INTEGRITY ERROR - SHA-256 CHECKSUM MISMATCH]\n"
                f"File:            {rel_path}\n"
                f"Expected SHA256: {expected_sha256}\n"
                f"Actual SHA256:   {actual_sha}\n"
                f"File Size:       {final_part_size} bytes\n"
                f"Current C: Free: {c_cur:.3f} GB\n"
                f"Current E: Free: {e_cur:.3f} GB\n"
                f"Action: Refusing promotion. Checksum failed."
            )
        print(f"       [SHA-256 VERIFIED]: {actual_sha}")
    elif is_lfs:
        raise RuntimeError(f"FATAL: Checkpoint {rel_path} is an LFS asset but missing expected SHA-256 hash!")

    # Atomic promotion from .part to final file
    os.replace(part_path, target_path)
    elapsed = time.perf_counter() - t_start
    print(f"       [PROMOTED] -> {target_path.name} in {elapsed:.1f}s")

    return {
        "rel_path": rel_path,
        "local_path": str(target_path),
        "status": "DOWNLOADED_AND_VERIFIED",
        "size_bytes": final_part_size,
        "sha256": actual_sha,
        "elapsed_sec": round(elapsed, 2),
    }


# ==============================================================================
# 6. MAIN ORCHESTRATOR
# ==============================================================================
def run_downloader(dry_run: bool = True):
    print("=" * 75)
    print("YATZAR 3D: PIXAL3D MULTI-VIEW CHECKPOINT DOWNLOADER (CONTAINED ON E:)")
    print(f"Mode: {'INSPECTION / DRY-RUN (ZERO NETWORK / ZERO WRITES)' if dry_run else 'ACTIVE SERIAL EXECUTION'}")
    print(f"Target Repository: {REPO_ID} (Commit: {REPO_COMMIT[:12]})")
    print(f"Target Cache Root: {TARGET_ROOT_DIR}")
    print("=" * 75)

    # Pre-flight environment containment check
    verify_containment_preflight()

    # Initialize disk guard
    guard = DiskGuard(max_c_loss_bytes=104_857_600, min_e_free_bytes=53_687_091_200)
    b = guard.summary()

    print(f"Drive C: Baseline Free: {b['c_baseline_bytes'] / (1024**3):.3f} GB (Hard abort if drops > 100 MB)")
    print(f"Drive E: Baseline Free: {b['e_baseline_bytes'] / (1024**3):.2f} GB (Hard abort if falls < 50.0 GB)")
    print(f"Total Download Volume:  {TOTAL_EXPECTED_BYTES / (1024**3):.3f} GB across {len(CHECKPOINTS_MANIFEST)} files\n")

    # If dry-run, display manifest and stop without network or file modifications
    if dry_run:
        print("[DRY-RUN / INSPECTION MODE]")
        print("Listing planned target destinations and current disk status:")
        for idx, item in enumerate(CHECKPOINTS_MANIFEST, 1):
            target = get_target_file_path(item["rel_path"])
            status = "PRESENT" if target.exists() else "MISSING"
            print(f"  {idx}. [{status:7s}] {item['rel_path']} ({item['expected_size'] / (1024**2):.2f} MB)")
            print(f"       -> {target}")

        print("\n[DRY-RUN AUDIT COMPLETED]")
        print("Zero network requests were initiated.")
        print("Zero files were created or modified.")
        print("To execute downloads, re-run with explicit --execute authorization.")
        return

    # Active execution mode
    guard.check(context="Pre-download initialization")
    manifest_results = []

    t_total_start = time.perf_counter()
    for idx, item in enumerate(CHECKPOINTS_MANIFEST, 1):
        print(f"\n[{idx}/{len(CHECKPOINTS_MANIFEST)}] Processing {item['rel_path']}...")
        result = download_single_file(item, disk_guard=guard)
        manifest_results.append(result)

    t_total_elapsed = time.perf_counter() - t_total_start
    final_stats = guard.summary()

    # Emit formal JSON manifest upon successful completion of all files
    manifest_data = {
        "repository": REPO_ID,
        "commit": REPO_COMMIT,
        "timestamp": time.time(),
        "date": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
        "total_files": len(manifest_results),
        "total_expected_bytes": TOTAL_EXPECTED_BYTES,
        "elapsed_total_sec": round(t_total_elapsed, 2),
        "disk_telemetry": final_stats,
        "files": manifest_results,
    }

    with open(MANIFEST_OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(manifest_data, f, indent=2)

    print("\n" + "=" * 75)
    print("ALL MULTI-VIEW CHECKPOINTS SUCCESSFULLY DOWNLOADED AND VERIFIED!")
    print(f"Total Execution Time: {t_total_elapsed:.1f}s")
    print(f"Drive C: Delta:       {final_stats['c_delta_mb']} MB (Immunity Preserved)")
    print(f"Drive E: Free Space:  {final_stats['e_free_gb']} GB")
    print(f"Manifest Emitted:     {MANIFEST_OUTPUT_PATH}")
    print("=" * 75)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Contained, resumable downloader for Pixal3D multi-view weights."
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Explicitly authorize active serial download execution. Defaults to safe inspection.",
    )
    args = parser.parse_args()

    # Default to dry-run unless --execute is explicitly supplied
    is_dry = not args.execute
    run_downloader(dry_run=is_dry)
