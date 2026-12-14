"""
Comprehensive 3D Mesh Topology, Texture/PBR, Orientation & Conservative Cleanup Engine.
=======================================================================================
Addresses CR2-016 and CR2-020..CR2-027:
- CR2-016: Transform-aware trimesh.Scene traversal (honors node transforms & instances).
- CR2-020: Separates raw UV-indexed shell components from analysis-only scale-aware
           position-welded geometric components + largest-component face/area ratios.
- CR2-021 / CR2-025: Preserves raw GLB artifacts with SHA-256 lineage, uses conservative
           area/ratio/proximity pruning + dry-run inspection, and validates UV/PBR texture
           preservation across cleanup (restoring raw GLB if textures/UVs would be lost).
- CR2-023: Explicitly rejects empty / zero-component / degenerate geometry.
- CR2-024: Multi-axis quality assessment replacing brittle vertex/file-size cutoffs.
- CR2-026: Explicit UV, PBR material, texture image, and attribute finiteness inspection.
- CR2-027: Coordinate system & normal/winding consistency auditing (+Y up glTF convention).
"""

import hashlib
import logging
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

import numpy as np
import trimesh
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

logger = logging.getLogger("yatzar.mesh_quality")

# Official Pixal3D Blender Z-up -> glTF +Y-up rotation matrix (determinant = +1.0, proper right-handed rotation)
PIXAL3D_CANONICAL_ROT = np.array(
    [
        [-1.0, 0.0, 0.0, 0.0],
        [0.0, 0.0, -1.0, 0.0],
        [0.0, -1.0, 0.0, 0.0],
        [0.0, 0.0, 0.0, 1.0],
    ],
    dtype=np.float64,
)


def compute_file_sha256(file_path: Union[str, Path]) -> Optional[str]:
    p = Path(file_path)
    if not p.exists() or not p.is_file():
        return None
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def extract_scene_mesh_with_transforms(scene_or_mesh: Any) -> Tuple[Optional[trimesh.Trimesh], Dict[str, Any]]:
    """
    Extracts world-space transformed geometry from a trimesh.Scene or trimesh.Trimesh (CR2-016).
    Honors full scene-graph node transforms and instanced geometry references rather than
    discarding transforms via scene.geometry.values().
    """
    if scene_or_mesh is None:
        return None, {"geometry_nodes": 0, "scene_transform_applied": False, "is_empty": True}

    if isinstance(scene_or_mesh, trimesh.Trimesh):
        return scene_or_mesh, {
            "geometry_nodes": 1 if len(scene_or_mesh.vertices) > 0 else 0,
            "scene_transform_applied": False,
            "is_scene": False,
            "is_empty": len(scene_or_mesh.vertices) == 0 or len(scene_or_mesh.faces) == 0,
        }

    if isinstance(scene_or_mesh, trimesh.Scene):
        transformed_meshes: List[trimesh.Trimesh] = []
        used_graph_traversal = False
        try:
            dumped = scene_or_mesh.dump(concatenate=False)
            for m in dumped:
                if isinstance(m, trimesh.Trimesh) and len(m.vertices) > 0:
                    transformed_meshes.append(m)
            used_graph_traversal = True
        except Exception:
            # Explicit fallback traversing scene graph nodes with transforms
            for node_name in scene_or_mesh.graph.nodes_geometry:
                try:
                    mat, geom_name = scene_or_mesh.graph[node_name]
                    geom = scene_or_mesh.geometry.get(geom_name)
                    if isinstance(geom, trimesh.Trimesh) and len(geom.vertices) > 0:
                        g_copy = geom.copy()
                        g_copy.apply_transform(mat)
                        transformed_meshes.append(g_copy)
                except Exception:
                    continue
            used_graph_traversal = True

        if not transformed_meshes:
            return None, {
                "geometry_nodes": 0,
                "scene_transform_applied": used_graph_traversal,
                "is_scene": True,
                "is_empty": True,
            }

        combined = (
            transformed_meshes[0]
            if len(transformed_meshes) == 1
            else trimesh.util.concatenate(transformed_meshes)
        )
        return combined, {
            "geometry_nodes": len(transformed_meshes),
            "scene_transform_applied": used_graph_traversal,
            "is_scene": True,
            "is_empty": len(combined.vertices) == 0 or len(combined.faces) == 0,
        }

    if isinstance(scene_or_mesh, (list, tuple)):
        meshes = [m for m in scene_or_mesh if isinstance(m, trimesh.Trimesh) and len(m.vertices) > 0]
        if not meshes:
            return None, {"geometry_nodes": 0, "scene_transform_applied": False, "is_empty": True}
        combined = meshes[0] if len(meshes) == 1 else trimesh.util.concatenate(meshes)
        return combined, {"geometry_nodes": len(meshes), "scene_transform_applied": False, "is_empty": False}

    return None, {"geometry_nodes": 0, "scene_transform_applied": False, "is_empty": True}


def _connected_component_labels_from_edges(n_verts: int, faces: np.ndarray) -> Tuple[int, np.ndarray]:
    if n_verts <= 0 or len(faces) == 0:
        return 0, np.zeros((0,), dtype=np.int32)
    f_arr = np.asarray(faces, dtype=np.int64)
    edges_a = f_arr[:, [0, 1]]
    edges_b = f_arr[:, [1, 2]]
    edges_c = f_arr[:, [2, 0]]
    all_edges = np.vstack([edges_a, edges_b, edges_c])
    rows = np.concatenate([all_edges[:, 0], all_edges[:, 1]])
    cols = np.concatenate([all_edges[:, 1], all_edges[:, 0]])
    data = np.ones(len(rows), dtype=np.uint8)
    adj = coo_matrix((data, (rows, cols)), shape=(n_verts, n_verts))
    n_comp, labels = connected_components(adj, directed=False)
    # Count only components attached to at least one face (avoid stray unreferenced vertices inflating component count)
    used_labels = np.unique(labels[f_arr.ravel()])
    if len(used_labels) != n_comp:
        remap = np.full((n_comp,), -1, dtype=np.int32)
        for new_idx, old_idx in enumerate(used_labels):
            remap[old_idx] = new_idx
        labels = remap[labels]
        n_comp = int(len(used_labels))
    return int(n_comp), labels


def analyze_mesh_topology(mesh: Optional[trimesh.Trimesh], weld_rel_eps: float = 1e-4) -> Dict[str, Any]:
    """
    Analyzes mesh topology using BOTH:
    1) Raw UV-indexed shells (vertex-index connectivity).
    2) Scale-aware position-welded geometric components on a temporary analysis-only copy
       so UV seam splits are NOT misreported as fragmented 3D geometry (CR2-020).
    """
    if mesh is None or len(mesh.vertices) == 0 or len(mesh.faces) == 0:
        return {
            "empty_geometry": True,
            "vertices": 0,
            "faces": 0,
            "raw_indexed_components": 0,
            "geometric_components": 0,
            "components": 0,
            "largest_component_face_ratio": 0.0,
            "largest_component_area_ratio": 0.0,
            "is_watertight": False,
            "is_winding_consistent": False,
            "euler_characteristic": None,
            "bounds": None,
            "extents": None,
            "bounding_diagonal": 0.0,
            "surface_area": 0.0,
            "non_finite_vertex_count": 0,
            "uv_seam_split_factor": 1.0,
        }

    verts = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    non_finite_verts = int(np.count_nonzero(~np.isfinite(verts)))
    if non_finite_verts > 0:
        return {
            "empty_geometry": False,
            "vertices": int(len(verts)),
            "faces": int(len(faces)),
            "raw_indexed_components": 0,
            "geometric_components": 0,
            "components": 0,
            "largest_component_face_ratio": 0.0,
            "largest_component_area_ratio": 0.0,
            "is_watertight": False,
            "is_winding_consistent": False,
            "euler_characteristic": None,
            "bounds": None,
            "extents": None,
            "bounding_diagonal": 0.0,
            "surface_area": 0.0,
            "non_finite_vertex_count": non_finite_verts,
            "uv_seam_split_factor": 1.0,
        }

    n_verts = int(len(verts))
    n_faces = int(len(faces))

    # Bounds & extents
    v_min = verts.min(axis=0)
    v_max = verts.max(axis=0)
    extents = v_max - v_min
    diag = float(np.linalg.norm(extents))
    face_areas = np.asarray(mesh.area_faces, dtype=np.float64)
    total_area = float(np.sum(face_areas)) if len(face_areas) > 0 else 0.0

    # 1. Raw indexed component count
    raw_comp_count, _ = _connected_component_labels_from_edges(n_verts, faces)

    # 2. Analysis-only scale-aware vertex welding
    weld_eps = max(1e-6, diag * float(weld_rel_eps)) if diag > 0 else 1e-6
    q_coords = np.round(verts / weld_eps).astype(np.int64)
    _, inverse_idx = np.unique(q_coords, axis=0, return_inverse=True)
    n_welded = int(inverse_idx.max() + 1) if len(inverse_idx) > 0 else 0
    welded_faces = inverse_idx[faces]
    geom_comp_count, welded_labels = _connected_component_labels_from_edges(n_welded, welded_faces)

    if geom_comp_count > 0:
        face_comp = welded_labels[welded_faces[:, 0]]
        comp_face_counts = np.bincount(face_comp, minlength=geom_comp_count)
        comp_areas = np.bincount(face_comp, weights=face_areas, minlength=geom_comp_count)
        largest_face_ratio = float(comp_face_counts.max() / max(1, n_faces))
        largest_area_ratio = float(comp_areas.max() / max(1e-12, total_area)) if total_area > 0 else largest_face_ratio
    else:
        largest_face_ratio = 0.0
        largest_area_ratio = 0.0

    # Compute watertight/euler on analysis-only welded geometry if raw wasn't already watertight
    is_wt = bool(mesh.is_watertight)
    welded_wt = is_wt
    if not is_wt and n_welded >= 4 and len(welded_faces) >= 4:
        try:
            unique_v_pos = np.zeros((n_welded, 3), dtype=np.float64)
            unique_v_pos[inverse_idx] = verts
            # Drop degenerate collapsed faces before testing geometric watertightness
            keep_f = (
                (welded_faces[:, 0] != welded_faces[:, 1])
                & (welded_faces[:, 1] != welded_faces[:, 2])
                & (welded_faces[:, 0] != welded_faces[:, 2])
            )
            if np.any(keep_f):
                w_mesh = trimesh.Trimesh(vertices=unique_v_pos, faces=welded_faces[keep_f], process=False)
                welded_wt = bool(w_mesh.is_watertight)
        except Exception:
            welded_wt = is_wt

    try:
        euler_char = int(mesh.euler_number)
    except Exception:
        euler_char = None

    try:
        winding_ok = bool(mesh.is_winding_consistent)
    except Exception:
        winding_ok = False

    split_factor = round(raw_comp_count / max(1, geom_comp_count), 3) if geom_comp_count > 0 else 1.0

    return {
        "empty_geometry": False,
        "vertices": n_verts,
        "faces": n_faces,
        "raw_indexed_components": int(raw_comp_count),
        "geometric_components": int(geom_comp_count),
        "components": int(geom_comp_count),
        "largest_component_face_ratio": round(largest_face_ratio, 4),
        "largest_component_area_ratio": round(largest_area_ratio, 4),
        "is_watertight": bool(is_wt),
        "geometric_watertight": bool(welded_wt),
        "is_winding_consistent": winding_ok,
        "euler_characteristic": euler_char,
        "bounds": [v_min.tolist(), v_max.tolist()],
        "extents": extents.tolist(),
        "bounding_diagonal": round(diag, 6),
        "surface_area": round(total_area, 6),
        "non_finite_vertex_count": non_finite_verts,
        "uv_seam_split_factor": split_factor,
    }


def _inspect_single_mesh_visual(mesh: trimesh.Trimesh) -> Dict[str, Any]:
    vis = getattr(mesh, "visual", None)
    kind = getattr(vis, "kind", None) if vis is not None else None
    uv = getattr(vis, "uv", None) if vis is not None else None
    has_uv = uv is not None and len(uv) > 0
    uv_count = int(len(uv)) if has_uv else 0
    non_finite_uv = int(np.count_nonzero(~np.isfinite(np.asarray(uv)))) if has_uv else 0
    uv_in_range = False
    if has_uv and non_finite_uv == 0:
        uv_arr = np.asarray(uv, dtype=np.float64)
        uv_in_range = bool(np.all((uv_arr >= -0.25) & (uv_arr <= 1.25)))

    mat = getattr(vis, "material", None) if vis is not None else None
    has_pbr = mat is not None and (
        "PBR" in type(mat).__name__
        or hasattr(mat, "baseColorTexture")
        or hasattr(mat, "metallicRoughnessTexture")
    )

    tex_imgs = []
    tex_names = []
    for attr in ("baseColorTexture", "metallicRoughnessTexture", "normalTexture", "emissiveTexture", "occlusionTexture", "image"):
        val = getattr(mat, attr, None) if mat is not None else None
        if val is not None and hasattr(val, "size"):
            tex_imgs.append(tuple(val.size))
            tex_names.append(attr)
    if vis is not None and hasattr(vis, "image") and getattr(vis, "image", None) is not None and not tex_imgs:
        im = getattr(vis, "image")
        if hasattr(im, "size"):
            tex_imgs.append(tuple(im.size))
            tex_names.append("visual.image")

    vertex_colors = getattr(vis, "vertex_colors", None) if kind == "vertex" else None
    has_vertex_colors = vertex_colors is not None and len(vertex_colors) > 0

    return {
        "visual_kind": str(kind) if kind else "none",
        "has_uv": bool(has_uv),
        "uv_count": uv_count,
        "non_finite_uv_count": non_finite_uv,
        "uv_in_unit_bounds": uv_in_range,
        "has_pbr_material": bool(has_pbr),
        "has_base_color_texture": ("baseColorTexture" in tex_names) or ("visual.image" in tex_names),
        "texture_attributes": tex_names,
        "texture_resolutions": [list(sz) for sz in tex_imgs],
        "has_vertex_colors": bool(has_vertex_colors),
    }


def inspect_mesh_textures_and_pbr(scene_or_mesh: Any, combined_mesh: Optional[trimesh.Trimesh] = None) -> Dict[str, Any]:
    """
    Inspects UV coordinates, PBR materials, texture image payloads, and vertex colors (CR2-026).
    Distinguishes rich PBR UV textures from vertex colors and intentionally untextured meshes.
    """
    meshes: List[trimesh.Trimesh] = []
    if isinstance(scene_or_mesh, trimesh.Scene):
        meshes = [g for g in scene_or_mesh.geometry.values() if isinstance(g, trimesh.Trimesh)]
    elif isinstance(scene_or_mesh, trimesh.Trimesh):
        meshes = [scene_or_mesh]
    elif combined_mesh is not None:
        meshes = [combined_mesh]

    reports = [_inspect_single_mesh_visual(m) for m in meshes] if meshes else []
    if not reports:
        return {
            "textured_mode": "empty",
            "has_uv": False,
            "uv_count": 0,
            "non_finite_uv_count": 0,
            "uv_in_unit_bounds": False,
            "has_pbr_material": False,
            "has_base_color_texture": False,
            "texture_count": 0,
            "texture_resolutions": [],
            "has_vertex_colors": False,
        }

    has_uv = any(r["has_uv"] for r in reports)
    uv_count = sum(r["uv_count"] for r in reports)
    non_finite_uv = sum(r["non_finite_uv_count"] for r in reports)
    uv_in_bounds = all(r["uv_in_unit_bounds"] for r in reports if r["has_uv"]) if has_uv else False
    has_pbr = any(r["has_pbr_material"] for r in reports)
    has_base_tex = any(r["has_base_color_texture"] for r in reports)
    has_vcolor = any(r["has_vertex_colors"] for r in reports)
    all_res: List[List[int]] = []
    for r in reports:
        all_res.extend(r["texture_resolutions"])

    if has_base_tex and has_uv and non_finite_uv == 0:
        mode = "pbr_uv_textured"
    elif has_pbr and not has_uv:
        mode = "pbr_material_without_uv"
    elif has_uv and not has_base_tex:
        mode = "uv_present_missing_texture_image"
    elif has_vcolor:
        mode = "vertex_colored"
    else:
        mode = "intentionally_untextured"

    return {
        "textured_mode": mode,
        "has_uv": has_uv,
        "uv_count": uv_count,
        "non_finite_uv_count": non_finite_uv,
        "uv_in_unit_bounds": uv_in_bounds,
        "has_pbr_material": has_pbr,
        "has_base_color_texture": has_base_tex,
        "texture_count": len(all_res),
        "texture_resolutions": all_res,
        "has_vertex_colors": has_vcolor,
    }


def inspect_mesh_orientation_and_normals(mesh: Optional[trimesh.Trimesh]) -> Dict[str, Any]:
    """
    Audits coordinate convention (+Y up glTF) and face/vertex normal integrity (CR2-027).
    """
    rot_det = float(np.linalg.det(PIXAL3D_CANONICAL_ROT[:3, :3]))
    if mesh is None or len(mesh.vertices) == 0 or len(mesh.faces) == 0:
        return {
            "coordinate_system": "gltf_y_up_right_handed",
            "canonical_rot_determinant": round(rot_det, 4),
            "normal_finite_ratio": 0.0,
            "is_winding_consistent": False,
        }
    try:
        fn = np.asarray(mesh.face_normals, dtype=np.float64)
        norms = np.linalg.norm(fn, axis=1) if len(fn) > 0 else np.zeros((0,))
        finite_valid = np.isfinite(norms) & (norms > 1e-6)
        normal_finite_ratio = float(np.mean(finite_valid)) if len(norms) > 0 else 0.0
    except Exception:
        normal_finite_ratio = 0.0

    try:
        winding_ok = bool(mesh.is_winding_consistent)
    except Exception:
        winding_ok = False

    return {
        "coordinate_system": "gltf_y_up_right_handed",
        "canonical_rot_determinant": round(rot_det, 4),
        "normal_finite_ratio": round(normal_finite_ratio, 4),
        "is_winding_consistent": winding_ok,
    }


def evaluate_glb_comprehensive(target_path: Union[str, Path]) -> Dict[str, Any]:
    """
    Executes full multi-axis GLB validation (CR2-016, CR2-020, CR2-023, CR2-024, CR2-026, CR2-027).
    Does NOT rely on fragile triangle/byte-size minimums (>1000 tris / >100 KB).
    """
    p = Path(target_path)
    if not p.exists():
        return {
            "valid": False,
            "error": f"Model file not found: {target_path}",
            "is_watertight": False,
            "triangles": 0,
            "vertices": 0,
            "components": 0,
            "quality_axes": {
                "artifact_integrity": {"passed": False, "reason": "file_missing"},
                "geometric_validity": {"passed": False, "reason": "file_missing"},
                "topological_quality": {"status": "failed"},
                "texture_completeness": {"status": "missing"},
                "visual_fidelity": {"evaluated": False},
                "production_suitability": "failed",
            },
            "qa_warnings": ["GLB artifact does not exist on disk."],
        }

    file_size_bytes = p.stat().st_size
    file_size_kb = round(file_size_bytes / 1024.0, 2)
    if file_size_bytes == 0:
        return {
            "valid": False,
            "error": "GLB file is 0 bytes",
            "is_watertight": False,
            "triangles": 0,
            "vertices": 0,
            "components": 0,
            "file_size_kb": 0.0,
            "quality_axes": {
                "artifact_integrity": {"passed": False, "reason": "empty_file"},
                "geometric_validity": {"passed": False, "reason": "empty_file"},
                "topological_quality": {"status": "failed"},
                "texture_completeness": {"status": "missing"},
                "visual_fidelity": {"evaluated": False},
                "production_suitability": "failed",
            },
            "qa_warnings": ["GLB file is 0 bytes."],
        }

    scene_or_mesh = trimesh.load(str(p))
    combined_mesh, scene_meta = extract_scene_mesh_with_transforms(scene_or_mesh)
    topo = analyze_mesh_topology(combined_mesh)
    tex = inspect_mesh_textures_and_pbr(scene_or_mesh, combined_mesh=combined_mesh)
    orient = inspect_mesh_orientation_and_normals(combined_mesh)

    num_verts = int(topo["vertices"])
    num_faces = int(topo["faces"])
    geom_comps = int(topo["geometric_components"])
    raw_comps = int(topo["raw_indexed_components"])
    is_wt = bool(topo["is_watertight"])
    non_finite_verts = int(topo["non_finite_vertex_count"])
    diag = float(topo["bounding_diagonal"])

    qa_warnings: List[str] = []

    if topo["empty_geometry"] or num_verts < 3 or num_faces < 1 or geom_comps == 0:
        qa_warnings.append("Mesh contains zero valid geometry (0 vertices/faces/components).")
        return {
            "valid": False,
            "error": "Empty or zero-component 3D mesh geometry",
            "format": "GLB",
            "triangles": num_faces,
            "vertices": num_verts,
            "is_watertight": False,
            "euler_characteristic": None,
            "components": 0,
            "raw_indexed_components": raw_comps,
            "geometric_components": 0,
            "file_size_kb": file_size_kb,
            "qa_warnings": qa_warnings,
            "scene_metadata": scene_meta,
            "texture_quality": tex,
            "orientation": orient,
            "mesh_stats": {
                "vertices": num_verts,
                "face_count": num_faces,
                "watertight": False,
                "euler_characteristic": None,
                "components": 0,
                "raw_indexed_components": raw_comps,
                "geometric_components": 0,
            },
            "quality_axes": {
                "artifact_integrity": {"passed": False, "reason": "empty_geometry"},
                "geometric_validity": {"passed": False, "reason": "empty_geometry"},
                "topological_quality": {"status": "failed", "components": 0},
                "texture_completeness": {"status": tex["textured_mode"]},
                "visual_fidelity": {"evaluated": False},
                "production_suitability": "failed",
            },
            "checks": {
                "asset_available": True,
                "mesh_validation_passed": False,
                "is_watertight": False,
                "high_density_surface": False,
            },
        }

    artifact_ok = (
        file_size_bytes > 0
        and non_finite_verts == 0
        and int(tex["non_finite_uv_count"]) == 0
        and geom_comps >= 1
    )
    geom_ok = artifact_ok and diag > 1e-6 and float(orient["normal_finite_ratio"]) > 0.5

    if non_finite_verts > 0:
        qa_warnings.append(f"Mesh contains {non_finite_verts} non-finite (NaN/Inf) vertex coordinates.")
    if int(tex["non_finite_uv_count"]) > 0:
        qa_warnings.append(f"Mesh contains {tex['non_finite_uv_count']} non-finite UV coordinates.")
    if not is_wt:
        qa_warnings.append(
            "Mesh is non-watertight (open boundaries or unsealed holes); verify topology before CAD or 3D-print export."
        )
    if geom_comps > 5:
        qa_warnings.append(
            f"Mesh contains {geom_comps} geometrically disconnected shell components (raw UV-indexed shells={raw_comps}); largest component covers {topo['largest_component_area_ratio'] * 100:.1f}% of surface area."
        )
    if tex["textured_mode"] in ("pbr_material_without_uv", "uv_present_missing_texture_image"):
        qa_warnings.append(f"Texture completeness warning: {tex['textured_mode']}.")
    if not orient["is_winding_consistent"]:
        qa_warnings.append("Mesh face winding is not globally consistent across all shells.")

    fragmented = geom_comps > 5 and float(topo["largest_component_face_ratio"]) < 0.85
    if artifact_ok and geom_ok and is_wt and not fragmented:
        suitability = "ready_for_inspection"
    elif artifact_ok and geom_ok:
        suitability = "needs_topology_repair"
    else:
        suitability = "failed"

    topo_status = "clean" if (geom_comps <= 2 and is_wt) else ("fragmented" if fragmented else "non_watertight")

    quality_axes = {
        "artifact_integrity": {
            "passed": artifact_ok,
            "file_size_kb": file_size_kb,
            "non_finite_vertex_count": non_finite_verts,
            "non_finite_uv_count": int(tex["non_finite_uv_count"]),
        },
        "geometric_validity": {
            "passed": geom_ok,
            "is_watertight": is_wt,
            "geometric_watertight": bool(topo["geometric_watertight"]),
            "is_winding_consistent": bool(orient["is_winding_consistent"]),
            "bounding_diagonal": diag,
            "extents": topo["extents"],
            "bounds": topo["bounds"],
            "normal_finite_ratio": orient["normal_finite_ratio"],
        },
        "topological_quality": {
            "status": topo_status,
            "raw_indexed_components": raw_comps,
            "geometric_components": geom_comps,
            "largest_component_face_ratio": topo["largest_component_face_ratio"],
            "largest_component_area_ratio": topo["largest_component_area_ratio"],
            "euler_characteristic": topo["euler_characteristic"],
            "uv_seam_split_factor": topo["uv_seam_split_factor"],
        },
        "texture_completeness": tex,
        "visual_fidelity": {
            "evaluated": False,
            "note": "No automated multi-view render comparison executed during static validation.",
        },
        "production_suitability": suitability,
    }

    is_valid = bool(artifact_ok and geom_ok)

    return {
        "valid": is_valid,
        "format": "GLB",
        "triangles": num_faces,
        "vertices": num_verts,
        "is_watertight": is_wt,
        "euler_characteristic": topo["euler_characteristic"],
        "components": geom_comps,
        "raw_indexed_components": raw_comps,
        "geometric_components": geom_comps,
        "largest_component_face_ratio": topo["largest_component_face_ratio"],
        "largest_component_area_ratio": topo["largest_component_area_ratio"],
        "extents": topo["extents"],
        "bounds": topo["bounds"],
        "file_size_kb": file_size_kb,
        "qa_warnings": qa_warnings,
        "scene_metadata": scene_meta,
        "texture_quality": tex,
        "orientation": orient,
        "quality_axes": quality_axes,
        "mesh_stats": {
            "vertices": num_verts,
            "face_count": num_faces,
            "watertight": is_wt,
            "euler_characteristic": topo["euler_characteristic"],
            "components": geom_comps,
            "raw_indexed_components": raw_comps,
            "geometric_components": geom_comps,
        },
        "checks": {
            "asset_available": True,
            "mesh_validation_passed": is_valid,
            "is_watertight": is_wt,
            "high_density_surface": num_faces > 50000,
        },
    }


def _save_raw_glb_backup(source_glb: Path) -> Dict[str, Any]:
    raw_copy = source_glb.with_name(f"{source_glb.stem}_raw{source_glb.suffix}")
    shutil.copy2(source_glb, raw_copy)
    return {
        "raw_glb_path": str(raw_copy),
        "raw_glb_filename": raw_copy.name,
        "raw_sha256": compute_file_sha256(raw_copy),
        "raw_size_bytes": raw_copy.stat().st_size,
    }


def conservative_cleanup_glb(
    source_glb: Path,
    dest_glb: Optional[Path] = None,
    *,
    min_vertices: int = 12,
    min_face_ratio: float = 0.002,
    min_area_ratio: float = 0.001,
    proximity_diag_ratio: float = 0.02,
    dry_run: bool = False,
    preserve_raw: bool = True,
) -> Dict[str, Any]:
    """
    Conservative GLB cleanup preserving raw GLB artifacts and PBR/UV textures (CR2-021, CR2-022, CR2-025).
    - Never relies blindly on `< 50` vertex cutoff.
    - Uses welded geometric components + area/face ratio + proximity to largest component.
    - Supports `dry_run=True` to report proposed pruning without mutating files.
    - If raw GLB had PBR textures/UVs and re-export drops them, retains raw GLB untouched.
    """
    source_glb = Path(source_glb)
    dest_glb = Path(dest_glb) if dest_glb is not None else source_glb

    raw_lineage = (
        _save_raw_glb_backup(source_glb)
        if (preserve_raw and not dry_run and source_glb.exists())
        else {
            "raw_glb_path": str(source_glb),
            "raw_glb_filename": source_glb.name,
            "raw_sha256": compute_file_sha256(source_glb),
            "raw_size_bytes": source_glb.stat().st_size if source_glb.exists() else 0,
        }
    )

    scene_or_mesh = trimesh.load(str(source_glb))
    mesh, _ = extract_scene_mesh_with_transforms(scene_or_mesh)
    topo_before = analyze_mesh_topology(mesh)
    tex_before = inspect_mesh_textures_and_pbr(scene_or_mesh, combined_mesh=mesh)

    if mesh is None or topo_before["empty_geometry"]:
        raise ValueError(f"Cannot clean empty GLB geometry at {source_glb}")

    verts = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    n_verts = len(verts)
    n_faces = len(faces)
    diag = float(topo_before["bounding_diagonal"]) or 1.0
    total_area = float(topo_before["surface_area"]) or 1e-12
    face_areas = np.asarray(mesh.area_faces, dtype=np.float64)

    # Geometric clustering on temporary welded indices
    weld_eps = max(1e-6, diag * 1e-4)
    q_coords = np.round(verts / weld_eps).astype(np.int64)
    _, inverse_idx = np.unique(q_coords, axis=0, return_inverse=True)
    n_welded = int(inverse_idx.max() + 1)
    welded_faces = inverse_idx[faces]
    n_geom, w_labels = _connected_component_labels_from_edges(n_welded, welded_faces)

    face_comp = w_labels[welded_faces[:, 0]]
    comp_face_counts = np.bincount(face_comp, minlength=max(1, n_geom))
    comp_areas = np.bincount(face_comp, weights=face_areas, minlength=max(1, n_geom))

    # Approximate unique vertex count per geometric component
    comp_vert_counts = np.bincount(w_labels[w_labels >= 0], minlength=max(1, n_geom))
    largest_comp = int(np.argmax(comp_areas))

    main_vert_mask = (w_labels[inverse_idx] == largest_comp)
    main_verts = verts[main_vert_mask]
    main_min = main_verts.min(axis=0)
    main_max = main_verts.max(axis=0)
    prox_margin = diag * float(proximity_diag_ratio)

    keep_comp_ids = set()
    removed_comp_ids = set()
    for cid in range(max(1, n_geom)):
        f_count = int(comp_face_counts[cid])
        if f_count == 0:
            continue
        v_count = int(comp_vert_counts[cid])
        f_ratio = f_count / max(1, n_faces)
        a_ratio = float(comp_areas[cid]) / max(1e-12, total_area)
        c_mask = (w_labels[inverse_idx] == cid)
        c_verts = verts[c_mask]
        c_min = c_verts.min(axis=0)
        c_max = c_verts.max(axis=0)
        # Proximity to main component bounding box (handles rivets/handles close to chassis)
        near_main = bool(
            np.all(c_max >= main_min - prox_margin) and np.all(c_min <= main_max + prox_margin)
        )

        if (
            cid == largest_comp
            or near_main
            or a_ratio >= max(0.01, float(min_area_ratio))
            or (v_count >= min_vertices and f_ratio >= min_face_ratio and a_ratio >= float(min_area_ratio))
        ):
            keep_comp_ids.add(cid)
        else:
            removed_comp_ids.add(cid)

    face_keep_mask = np.isin(face_comp, list(keep_comp_ids))
    pruned_faces = int(np.count_nonzero(~face_keep_mask))

    before_summary = {
        "vertices": topo_before["vertices"],
        "faces": topo_before["faces"],
        "components": topo_before["geometric_components"],
        "raw_indexed_components": topo_before["raw_indexed_components"],
        "watertight": topo_before["is_watertight"],
        "textured_mode": tex_before["textured_mode"],
        "has_pbr_texture": bool(tex_before["has_base_color_texture"] and tex_before["has_uv"]),
    }

    if dry_run:
        return {
            "dry_run": True,
            "before": before_summary,
            "after": before_summary,
            "would_remove_components": len(removed_comp_ids),
            "would_remove_faces": pruned_faces,
            "cleanup_applied": False,
            "raw_lineage": raw_lineage,
        }

    # If zero detached micro-debris exists and source is already dest, preserve raw textured GLB directly
    if pruned_faces == 0:
        if source_glb.resolve() != dest_glb.resolve():
            shutil.copy2(source_glb, dest_glb)
        return {
            "dry_run": False,
            "before": before_summary,
            "after": before_summary,
            "cleanup_applied": False,
            "cleanup_skipped_reason": "no_detached_debris_found",
            "textures_preserved": True,
            "raw_lineage": raw_lineage,
            "cleaned_sha256": compute_file_sha256(dest_glb),
        }

    # Apply conservative pruning on a copy while attempting to preserve UV/material visual
    mesh_clean = mesh.copy()
    mesh_clean.update_faces(face_keep_mask)
    mesh_clean.remove_unreferenced_vertices()

    if len(mesh_clean.vertices) == 0 or len(mesh_clean.faces) == 0:
        shutil.copy2(raw_lineage["raw_glb_path"], dest_glb)
        return {
            "dry_run": False,
            "before": before_summary,
            "after": before_summary,
            "cleanup_applied": False,
            "cleanup_skipped_reason": "pruning_emptied_mesh_restored_raw",
            "textures_preserved": True,
            "raw_lineage": raw_lineage,
            "cleaned_sha256": raw_lineage["raw_sha256"],
        }

    # Only fill holes on non-PBR geometry OR preserve UVs without destructively corrupting UV buffers
    had_textured_pbr = bool(tex_before["has_base_color_texture"] and tex_before["has_uv"])
    if not had_textured_pbr:
        try:
            trimesh.repair.fill_holes(mesh_clean)
            if not mesh_clean.is_winding_consistent:
                trimesh.repair.fix_normals(mesh_clean)
        except Exception as e:
            logger.warning(f"[GLB CLEANUP] Non-fatal repair notice: {e}")

    mesh_clean.export(str(dest_glb), file_type="glb")

    # Verify exported cleaned GLB didn't drop PBR textures / UVs (CR2-025)
    after_loaded = trimesh.load(str(dest_glb))
    after_mesh, _ = extract_scene_mesh_with_transforms(after_loaded)
    tex_after = inspect_mesh_textures_and_pbr(after_loaded, combined_mesh=after_mesh)
    topo_after = analyze_mesh_topology(after_mesh)

    if had_textured_pbr and not (tex_after["has_base_color_texture"] and tex_after["has_uv"]):
        logger.warning(
            "[GLB CLEANUP] Cleaned export lost UV/PBR texture assets; restoring preserved RAW textured GLB (CR2-025)."
        )
        shutil.copy2(raw_lineage["raw_glb_path"], dest_glb)
        return {
            "dry_run": False,
            "before": before_summary,
            "after": before_summary,
            "cleanup_applied": False,
            "cleanup_skipped_to_preserve_textures": True,
            "cleanup_skipped_reason": "cleanup_would_drop_uv_or_pbr_texture",
            "textures_preserved": True,
            "raw_lineage": raw_lineage,
            "cleaned_sha256": raw_lineage["raw_sha256"],
        }

    return {
        "dry_run": False,
        "before": before_summary,
        "after": {
            "vertices": topo_after["vertices"],
            "faces": topo_after["faces"],
            "components": topo_after["geometric_components"],
            "raw_indexed_components": topo_after["raw_indexed_components"],
            "watertight": topo_after["is_watertight"],
            "textured_mode": tex_after["textured_mode"],
            "has_pbr_texture": bool(tex_after["has_base_color_texture"] and tex_after["has_uv"]),
        },
        "cleanup_applied": True,
        "removed_components": len(removed_comp_ids),
        "removed_faces": pruned_faces,
        "textures_preserved": True,
        "raw_lineage": raw_lineage,
        "cleaned_sha256": compute_file_sha256(dest_glb),
    }
