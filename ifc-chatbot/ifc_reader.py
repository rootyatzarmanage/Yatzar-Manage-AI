import os, re
from collections import Counter, defaultdict
import numpy as np
import ifcopenshell
import ifcopenshell.geom
import ifcopenshell.util.element as ue
import ifcopenshell.util.shape as us
import ifcopenshell.util.unit as uu

SKIP = ("IfcOpeningElement", "IfcSpace")


def load_ifc(path):
    model = ifcopenshell.open(path)
    scale = uu.calculate_unit_scale(model)  # file length unit -> metres
    settings = ifcopenshell.geom.settings()
    bboxes = {}
    lo, hi = None, None
    try:
        it = ifcopenshell.geom.iterator(
            settings, model,
            num_threads=min(4, os.cpu_count() or 2),
            exclude=["IfcOpeningElement"],
        )
        if it.initialize():
            while True:
                shape = it.get()
                v = us.get_vertices(shape.geometry)
                if len(v):
                    size = v.max(axis=0) - v.min(axis=0)
                    bboxes[shape.id] = size
                    if shape.type not in SKIP:
                        m = us.get_shape_matrix(shape)
                        w = v @ m[:3, :3].T + m[:3, 3]
                        lo = w.min(axis=0) if lo is None else np.minimum(lo, w.min(axis=0))
                        hi = w.max(axis=0) if hi is None else np.maximum(hi, w.max(axis=0))
                if not it.next():
                    break
    except Exception:
        pass

    elements = []
    for e in model.by_type("IfcElement") + model.by_type("IfcSpace"):
        if e.is_a("IfcOpeningElement"):
            continue
        item = {"type": e.is_a(), "name": e.Name or "unnamed", "dims": {}}
        parent = ue.get_container(e) or ue.get_aggregate(e)
        item["level"] = parent.Name if parent else None
        d = item["dims"]

        for attr in ("OverallHeight", "OverallWidth"):
            if getattr(e, attr, None):
                d[attr] = f"{getattr(e, attr) * scale:.3f} m"

        for rel in getattr(e, "IsDefinedBy", []):
            if not rel.is_a("IfcRelDefinesByProperties"):
                continue
            qset = rel.RelatingPropertyDefinition
            if not qset.is_a("IfcElementQuantity"):
                continue
            for q in qset.Quantities:
                if q.is_a("IfcQuantityLength"):
                    d[q.Name] = f"{q.LengthValue * scale:.3f} m"
                elif q.is_a("IfcQuantityArea"):
                    d[q.Name] = f"{q.AreaValue * (scale ** 2):.2f} m²"
                elif q.is_a("IfcQuantityVolume"):
                    d[q.Name] = f"{q.VolumeValue * (scale ** 3):.2f} m³"

        size = bboxes.get(e.id())
        if size is not None:
            d["box X x Y x Z"] = " x ".join(f"{s:.3f}" for s in size) + " m"
        elements.append(item)

    projects = model.by_type("IfcProject")
    summary = [f"Schema: {model.schema}", f"Project: {projects[0].Name if projects else 'unknown'}"]
    if lo is not None:
        x, y, z = hi - lo
        summary.append(f"Overall model extents (X x Y x Z): {x:.2f} x {y:.2f} x {z:.2f} m")
    levels = model.by_type("IfcBuildingStorey")
    summary.append(f"Storeys ({len(levels)}): " + "; ".join(
        f"{s.Name} at {(s.Elevation or 0) * scale:.2f} m" for s in levels))
    counts = Counter(i["type"] for i in elements)
    summary.append("Element counts: " + ", ".join(f"{k}: {n}" for k, n in counts.most_common()))
    return {"summary": "\n".join(summary), "elements": elements}


def relevant_facts(data, question, limit=2000):
    """Pick only the elements the question is about, so a small model can cope."""
    words = {w.rstrip("s") for w in re.findall(r"[a-z]+", question.lower())}
    groups = defaultdict(list)
    for i in data["elements"]:
        kind = i["type"][3:].lower().replace("standardcase", "")
        named = i["name"] != "unnamed" and i["name"].lower() in question.lower()
        if named or kind in words or any(len(w) > 3 and w in kind for w in words):
            groups[i["type"]].append(i)

    lines = [data["summary"]]
    for kind, items in groups.items():
        lines.append(f"\n{kind}: {len(items)} found")
        for i in items:
            dims = ", ".join(f"{k}={v}" for k, v in i["dims"].items())
            lines.append(f"- {i['name']} (level: {i['level']}): {dims}")
    text = "\n".join(lines)
    if len(text) > limit:
        text = text[:limit] + "\n[list cut off: only some elements are shown]"
    return text
