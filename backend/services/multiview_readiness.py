"""
Yatzar Q2: Viewpoint Pose Mapping & Multi-View Set Readiness Validator
=======================================================================
Enforces Pixal3D Multi-View's actual camera model:
  - Camera convention: Blender/NeRF Z-up, camera looks -Z, +Y up.
  - Anchor guarantee: Frame 0 MUST be canonical FRONT (0 deg, at (0, -d, 0)).
  - Intrinsics: Fixed horizontal FOV (camera_angle_x ~ 20 deg) & normalized rig.
  - Arbitrary uncalibrated web-photo poses are NOT supported without distortion.
  - Dynamic view count: V >= 2 (up to 4) supported natively without padding/duplication.
  - Strictly NEVER maps UNKNOWN -> canonical angle, NEVER pads 1 image as 2 poses.
"""

from __future__ import annotations

import hashlib
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    from services.reconstruction_eligibility import evaluate_reconstruction_eligibility
except ImportError:
    from backend.services.reconstruction_eligibility import evaluate_reconstruction_eligibility


class ReadinessStatus(str, Enum):
    READY = "READY"
    READY_WITH_WARNING = "READY_WITH_WARNING"
    NOT_READY = "NOT_READY"


# Exact canonical rig slots matching Pixal3D MV transforms.json convention
CANONICAL_SLOT_MAP: Dict[str, Tuple[str, float, float]] = {
    "FRONT": ("FRONT_0", 0.0, 0.0),
    "CANONICAL": ("FRONT_0", 0.0, 0.0),
    "FRONT_30": ("GEN_AZIM_30", 30.0, 20.0),
    "RIGHT": ("RIGHT_90", 90.0, 0.0),
    "RIGHT_SIDE": ("RIGHT_90", 90.0, 0.0),
    "RIGHT_90": ("RIGHT_90", 90.0, -10.0),
    "REAR_150": ("GEN_AZIM_150", 150.0, 20.0),
    "BACK": ("BACK_180", 180.0, 0.0),
    "REAR": ("BACK_180", 180.0, 0.0),
    "BACK_210": ("GEN_AZIM_210", 210.0, -10.0),
    "LEFT": ("LEFT_270", 270.0, 0.0),
    "LEFT_SIDE": ("LEFT_270", 270.0, 0.0),
    "LEFT_270": ("LEFT_270", 270.0, 20.0),
    "FRONT_330": ("GEN_AZIM_330", 330.0, -10.0),
    "THREE_QUARTER": ("OBLIQUE_45", 45.0, 0.0),
    "ISOMETRIC": ("OBLIQUE_45", 45.0, 0.0),
    "TOP_RIGHT_CORNER": ("OBLIQUE_45", 45.0, 30.0),
    "TOP_LEFT_CORNER": ("OBLIQUE_315", 315.0, 30.0),
    "TOP": ("TOP_ELEV_75", 0.0, 75.0),
    "BOTTOM": ("BOTTOM_ELEV_-75", 0.0, -75.0),
}

ZERO123_LABEL_ALIASES: Dict[str, str] = {
    "FRONT_/_30°_RIGHT": "FRONT_30",
    "RIGHT_PROFILE_(90°)": "RIGHT_90",
    "REAR_/_150°_RIGHT": "REAR_150",
    "BACK_/_210°_LEFT": "BACK_210",
    "LEFT_PROFILE_(270°)": "LEFT_270",
    "FRONT_/_330°_LEFT": "FRONT_330",
}

ORTHOGONAL_COMPLEMENT_SLOTS = {"RIGHT_90", "BACK_180", "LEFT_270"}


def normalize_viewpoint_label(raw_val: Any) -> str:
    txt = str(raw_val or "").strip().upper().replace("-", "_").replace(" ", "_")
    if txt in ZERO123_LABEL_ALIASES:
        return ZERO123_LABEL_ALIASES[txt]
    for suffix in ("_VIEW", "_PROFILE", "_ELEVATION"):
        if txt.endswith(suffix):
            txt = txt[: -len(suffix)]
    if txt in ("FRONT_0", "CANONICAL_0"):
        return "FRONT"
    if txt in ("BACK_180", "REAR_180"):
        return "BACK"
    if txt in ("FRONT_30", "RIGHT_90", "REAR_150", "BACK_210", "LEFT_270", "FRONT_330", "TOP_RIGHT_CORNER", "TOP_LEFT_CORNER"):
        return txt
    if txt in ("REAR", "BACKSIDE"):
        return "BACK"
    if txt in ("THREE_QUARTER", "3/4", "THREEQUARTER"):
        return "THREE_QUARTER"
    if txt in ("ISOMETRIC",):
        return "ISOMETRIC"
    if txt in ("LEFT", "LEFT_SIDE"):
        return "LEFT_SIDE" if txt == "LEFT_SIDE" else "LEFT"
    if txt in ("RIGHT", "RIGHT_SIDE"):
        return "RIGHT_SIDE" if txt == "RIGHT_SIDE" else "RIGHT"
    if txt in ("FRONT", "TOP", "BOTTOM", "BACK", "SIDE", "DETAIL", "TECHNICAL", "INSTALLATION", "INTERNAL", "UNKNOWN"):
        return txt
    return "UNKNOWN"


def _certainty_tier(conf: float, manual_corrected: bool) -> str:
    if manual_corrected:
        return "HIGH"
    if conf >= 0.85:
        return "HIGH"
    if conf >= 0.65:
        return "MEDIUM"
    if conf > 0.0:
        return "LOW"
    return "NONE"


def resolve_viewpoint_pose_record(candidate: Dict[str, Any]) -> Dict[str, Any]:
    """
    Extracts structured viewpoint provenance and canonical slot mapping WITHOUT
    ever fabricating canonical angles for UNKNOWN or ambiguous labels.
    """
    c = candidate or {}
    is_generated = bool(c.get("is_generated", False))
    orig_vp = normalize_viewpoint_label(
        c.get("original_viewpoint")
        or c.get("view")
        or c.get("verified_viewpoint")
        or (c.get("intended_viewpoint") if is_generated else None)
        or "UNKNOWN"
    )
    corrected_raw = c.get("user_corrected_viewpoint") or (
        c.get("verified_viewpoint") if c.get("manual_viewpoint_corrected") else None
    )
    user_corrected_vp = normalize_viewpoint_label(corrected_raw) if corrected_raw else None
    manual_corrected = bool(c.get("manual_viewpoint_corrected") and user_corrected_vp and user_corrected_vp != "UNKNOWN")

    # CR2-009: Real images require verified_viewpoint/view/angle; only explicitly synthetic
    # Zero123++ views resolve their pose from intended_viewpoint/generated_viewpoint.
    raw_vp_label = (
        c.get("verified_viewpoint")
        or (c.get("intended_viewpoint") or c.get("generated_viewpoint") if is_generated else None)
        or c.get("view")
        or c.get("angle")
        or "UNKNOWN"
    )
    effective_vp = user_corrected_vp if manual_corrected else normalize_viewpoint_label(raw_vp_label)
    conf = float(c.get("viewpoint_confidence") or c.get("view_confidence") or (0.95 if manual_corrected else (0.85 if is_generated else 0.0)))

    if manual_corrected:
        pose_source = "user_manual_correction"
    elif is_generated:
        pose_source = "zero123pp_canonical"
    else:
        pose_source = str(c.get("pose_source") or c.get("verified_viewpoint_source") or ("metadata_or_vlm" if effective_vp != "UNKNOWN" else "none"))

    # Explicit degree override (e.g. calibrated turntable or Zero123++ synthetic azimuth)
    explicit_azim: Optional[float] = None
    raw_azim_val = c.get("azimuth_deg") if c.get("azimuth_deg") is not None else (c.get("azimuth") if is_generated else None)
    if raw_azim_val is not None:
        try:
            explicit_azim = round(float(raw_azim_val) % 360.0, 2)
        except (ValueError, TypeError):
            explicit_azim = None

    canonical_slot: Optional[str] = None
    azimuth_deg: Optional[float] = explicit_azim
    elevation_deg: Optional[float] = None
    pose_issue: Optional[str] = None

    if effective_vp in CANONICAL_SLOT_MAP:
        slot_name, default_azim, default_elev = CANONICAL_SLOT_MAP[effective_vp]
        canonical_slot = slot_name
        if azimuth_deg is None:
            azimuth_deg = default_azim
        raw_elev_val = c.get("elevation_deg") if c.get("elevation_deg") is not None else (c.get("elevation") if is_generated else None)
        elevation_deg = float(raw_elev_val) if raw_elev_val is not None else default_elev
    elif is_generated and explicit_azim is not None:
        canonical_slot = f"GEN_AZIM_{int(round(explicit_azim)) % 360}"
        raw_elev_val = c.get("elevation_deg") if c.get("elevation_deg") is not None else c.get("elevation")
        elevation_deg = float(raw_elev_val) if raw_elev_val is not None else 0.0
    elif effective_vp == "SIDE":
        if explicit_azim is not None and abs(explicit_azim - 90.0) < 1e-2:
            canonical_slot, azimuth_deg, elevation_deg = "RIGHT_90", 90.0, 0.0
        elif explicit_azim is not None and abs(explicit_azim - 270.0) < 1e-2:
            canonical_slot, azimuth_deg, elevation_deg = "LEFT_270", 270.0, 0.0
        else:
            pose_issue = "AMBIGUOUS_SIDE_POLARITY"
    else:
        pose_issue = "UNKNOWN_VIEWPOINT_PRESENT"

    return {
        "original_viewpoint": orig_vp,
        "user_corrected_viewpoint": user_corrected_vp if manual_corrected else None,
        "effective_viewpoint": effective_vp,
        "pose_source": pose_source,
        "pose_certainty": _certainty_tier(conf, manual_corrected),
        "viewpoint_confidence": round(conf, 3),
        "canonical_slot": canonical_slot,
        "azimuth_deg": azimuth_deg,
        "elevation_deg": elevation_deg,
        "is_generated": is_generated,
        "pose_issue": pose_issue,
    }


def _file_content_md5(candidate: Dict[str, Any]) -> Optional[str]:
    for key in ("prepared_rgba_url", "prepared_path", "local_path", "path", "url"):
        val = candidate.get(key)
        if not val or not isinstance(val, str):
            continue
        p = Path(val)
        if p.exists() and p.is_file():
            try:
                return hashlib.md5(p.read_bytes()).hexdigest()
            except Exception:
                continue
    return None


def _base_product_id(pid: Any) -> str:
    txt = str(pid or "").strip()
    for suffix in ("_svmv", "_direct3d", "_mv", "_i2i"):
        if txt.endswith(suffix):
            return txt[: -len(suffix)]
    return txt


def validate_multiview_set(
    candidates: List[Dict[str, Any]],
    allow_generated_views: bool = False,
    strict_eligibility: bool = True,
    target_product_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Validates a selected multi-view candidate set for Pixal3DMVSequentialWorker compatibility.
    Returns READY, READY_WITH_WARNING, or NOT_READY with explicit reasons and missing canonical slots.
    """
    items = [c for c in (candidates or []) if isinstance(c, dict)]
    reasons: List[str] = []
    warnings: List[str] = []
    human_messages: List[str] = []

    if len(items) < 2:
        msg = (
            f"Multi-view reconstruction requires at least 2 distinct compatible views "
            f"(received {len(items)}). Add complementary views or explicitly choose Single-View Pixal3D."
        )
        return {
            "readiness_status": ReadinessStatus.NOT_READY.value,
            "ready": False,
            "reasons": ["INSUFFICIENT_DISTINCT_VIEWS"],
            "warnings": [],
            "summary_message": msg,
            "missing_slots": ["FRONT_0", "RIGHT_90 / LEFT_270 / BACK_180"],
            "current_viewpoints": [resolve_viewpoint_pose_record(i)["effective_viewpoint"] for i in items],
            "ordered_views": [],
            "view_count": len(items),
        }

    # 1. Inspect every candidate: deduplication, provenance, Q1 eligibility, pose record
    seen_ids = set()
    seen_urls = set()
    seen_hashes = set()
    analyzed_views: List[Dict[str, Any]] = []
    dup_detected = False
    ineligible_labels: List[str] = []
    unknown_labels: List[str] = []
    ambiguous_side_labels: List[str] = []
    generated_rejected = False
    identity_mismatch = False

    for idx, c in enumerate(items):
        cid = str(c.get("id") or f"view_{idx}")
        ref_url = str(c.get("prepared_path") or c.get("local_path") or c.get("url") or c.get("path") or "").strip()
        content_md5 = _file_content_md5(c)

        if (cid in seen_ids and cid != f"view_{idx}") or (ref_url and ref_url in seen_urls) or (content_md5 and content_md5 in seen_hashes):
            dup_detected = True
            continue
        seen_ids.add(cid)
        if ref_url:
            seen_urls.add(ref_url)
        if content_md5:
            seen_hashes.add(content_md5)

        if target_product_id and c.get("product_id") and _base_product_id(c.get("product_id")) != _base_product_id(target_product_id):
            identity_mismatch = True
        if str(c.get("product_match") or "").upper() == "DIFFERENT_PRODUCT":
            identity_mismatch = True

        pose_rec = resolve_viewpoint_pose_record(c)
        if pose_rec["is_generated"]:
            if not allow_generated_views:
                generated_rejected = True
            elif str(c.get("quality_gate_status") or "").upper() == "REJECTED":
                ineligible_labels.append(f"{cid} ({c.get('quality_gate_reason') or 'Zero123++ quality gate rejected'})")

        if strict_eligibility:
            # CR2-009: When synthetic views are explicitly opted into (allow_generated_views=True),
            # quality gate checks above govern admission cleanly rather than the real-photo Q1 flag.
            if pose_rec["is_generated"] and allow_generated_views:
                pass
            else:
                q1 = (
                    {"reconstruction_eligible": c["reconstruction_eligible"], "reconstruction_eligibility_reason": c.get("reconstruction_eligibility_reason", "")}
                    if "reconstruction_eligible" in c
                    else evaluate_reconstruction_eligibility(c)
                )
                if not q1.get("reconstruction_eligible", True):
                    ineligible_labels.append(f"{cid} ({q1.get('reconstruction_eligibility_reason') or 'ineligible'})")

        if pose_rec["pose_issue"] == "UNKNOWN_VIEWPOINT_PRESENT":
            unknown_labels.append(f"{cid} ({pose_rec['effective_viewpoint']})")
        elif pose_rec["pose_issue"] == "AMBIGUOUS_SIDE_POLARITY":
            ambiguous_side_labels.append(cid)

        analyzed_views.append({**c, "_pose_record": pose_rec})

    if dup_detected:
        reasons.append("DUPLICATE_VIEWS_DETECTED")
        human_messages.append("Duplicate or identical images cannot occupy multiple camera poses.")

    if identity_mismatch:
        reasons.append("OBJECT_IDENTITY_MISMATCH")
        human_messages.append("One or more selected views belong to a conflicting product identity.")

    if generated_rejected:
        reasons.append("AI_GENERATED_VIEW_DISALLOWED")
        human_messages.append("AI-generated Zero123++ views cannot enter the genuine multi-view photo pipeline.")

    if ineligible_labels:
        reasons.append("INELIGIBLE_RECONSTRUCTION_INPUT")
        human_messages.append(f"Selected set contains image(s) ineligible for 3D reconstruction: {'; '.join(ineligible_labels[:2])}.")

    if unknown_labels:
        reasons.append("UNKNOWN_VIEWPOINT_PRESENT")
        human_messages.append(
            f"Viewpoint could not be reliably determined for {', '.join(unknown_labels)}; assign a valid viewpoint before multi-view alignment."
        )

    if ambiguous_side_labels:
        reasons.append("AMBIGUOUS_SIDE_POLARITY")
        human_messages.append(
            f"Generic SIDE viewpoint on {', '.join(ambiguous_side_labels)} is ambiguous between LEFT (270°) and RIGHT (90°); label LEFT or RIGHT explicitly."
        )

    if len(analyzed_views) < 2 and "INSUFFICIENT_DISTINCT_VIEWS" not in reasons:
        reasons.append("INSUFFICIENT_DISTINCT_VIEWS")
        human_messages.append(
            f"After removing duplicates, only {len(analyzed_views)} distinct image remains; at least 2 distinct views are required."
        )

    # 2. Check canonical slot uniqueness & FRONT anchor requirement
    slot_groups: Dict[str, List[Dict[str, Any]]] = {}
    for v in analyzed_views:
        slot = v["_pose_record"]["canonical_slot"]
        if slot:
            slot_groups.setdefault(slot, []).append(v)

    any_generated = any(v["_pose_record"]["is_generated"] for v in analyzed_views)
    front_views = slot_groups.get("FRONT_0", [])
    has_synth_anchor = bool(allow_generated_views and any_generated and len(slot_groups) >= 2)
    if not front_views and not has_synth_anchor:
        reasons.append("MISSING_FRONT_ANCHOR")
        human_messages.append(
            "Pixal3D Multi-View requires Frame 0 to be a canonical FRONT (0°) anchor view. Add or designate a FRONT view."
        )

    duplicate_slots = [slot for slot, lst in slot_groups.items() if len(lst) > 1]
    if duplicate_slots:
        reasons.append("DUPLICATE_CANONICAL_SLOT")
        human_messages.append(
            f"Multiple images assigned to the same canonical camera slot ({', '.join(duplicate_slots)}); select distinct angles."
        )

    # 3. Check orthogonal complementary viewpoint coverage
    present_complements = [s for s in slot_groups if s in ORTHOGONAL_COMPLEMENT_SLOTS]
    if front_views and not present_complements and not (allow_generated_views and any_generated and len(slot_groups) >= 2):
        current_vps = [v["_pose_record"]["effective_viewpoint"] for v in analyzed_views]
        reasons.append("MISSING_ORTHOGONAL_COMPLEMENT")
        human_messages.append(
            f"Multi-view reconstruction requires at least one compatible orthogonal view (RIGHT 90°, LEFT 270°, or BACK 180°). "
            f"Current set contains {' + '.join(current_vps)}."
        )

    # Order canonical views with FRONT_0 (or lowest Zero123++ synthetic azimuth) guaranteed as Frame 0!
    slot_priority = {
        "FRONT_0": 0,
        "GEN_AZIM_30": 1,
        "RIGHT_90": 2,
        "GEN_AZIM_150": 3,
        "BACK_180": 4,
        "GEN_AZIM_210": 5,
        "LEFT_270": 6,
        "GEN_AZIM_330": 7,
        "OBLIQUE_45": 8,
        "OBLIQUE_315": 9,
        "TOP_ELEV_75": 10,
        "BOTTOM_ELEV_-75": 11,
    }
    ordered_views = sorted(
        analyzed_views,
        key=lambda v: (
            slot_priority.get(v["_pose_record"]["canonical_slot"] or "", 50),
            float(v["_pose_record"]["azimuth_deg"] if v["_pose_record"]["azimuth_deg"] is not None else 999.0),
        ),
    )

    missing_slots = []
    if not (allow_generated_views and any_generated):
        for req_s in ("FRONT_0", "RIGHT_90", "BACK_180", "LEFT_270"):
            if req_s not in slot_groups:
                missing_slots.append(req_s)

    if reasons:
        status = ReadinessStatus.NOT_READY.value
        summary = " ".join(human_messages)
    else:
        # Check for legitimate warnings (e.g. uncalibrated web photographs using canonical rig poses, or oblique/top views)
        all_calibrated = all(
            v.get("calibrated_extrinsics") or v["_pose_record"]["pose_source"] == "zero123pp_canonical"
            for v in ordered_views
        )
        if any_generated and allow_generated_views:
            warnings.append(
                "Using opted-in Zero123++ AI-generated orbital viewpoints; 3D quality depends on multi-view diffusion consistency."
            )
        elif not all_calibrated:
            warnings.append(
                "Web photographs lack exact camera intrinsics/extrinsics; Pixal3D-MV projects using canonical equatorial poses (FOV=20°, dist=3.12). Expect possible shape erosion if framing/scale varies."
            )
        if any(v["_pose_record"]["canonical_slot"] in ("OBLIQUE_45", "OBLIQUE_315", "TOP_ELEV_75", "BOTTOM_ELEV_-75") for v in ordered_views):
            warnings.append("Includes non-orthogonal oblique or top/bottom angle alongside canonical equatorial rig.")

        status = ReadinessStatus.READY_WITH_WARNING.value if warnings else ReadinessStatus.READY.value
        summary = (
            f"Multi-view set ready ({len(ordered_views)} views: "
            + " + ".join(v["_pose_record"]["canonical_slot"] for v in ordered_views)
            + ")."
            + (f" Warning: {warnings[0]}" if warnings else "")
        )

    # Clean internal temporary helper key before returning serializable objects
    clean_ordered = []
    for v in ordered_views:
        pose = v.pop("_pose_record")
        clean_ordered.append({
            **v,
            "original_viewpoint": pose["original_viewpoint"],
            "user_corrected_viewpoint": pose["user_corrected_viewpoint"],
            "verified_viewpoint": pose["effective_viewpoint"],
            "pose_source": pose["pose_source"],
            "pose_certainty": pose["pose_certainty"],
            "canonical_slot": pose["canonical_slot"],
            "azimuth_deg": pose["azimuth_deg"],
            "elevation_deg": pose["elevation_deg"],
        })

    return {
        "readiness_status": status,
        "ready": status != ReadinessStatus.NOT_READY.value,
        "reasons": reasons,
        "warnings": warnings,
        "summary_message": summary,
        "missing_slots": missing_slots,
        "current_viewpoints": [resolve_viewpoint_pose_record(i)["effective_viewpoint"] for i in items],
        "ordered_views": clean_ordered,
        "view_count": len(clean_ordered),
    }
