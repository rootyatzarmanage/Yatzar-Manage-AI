"""Independent local Qwen query planner and read-only in-memory DuckDB executor."""
import json
import math
import time
import urllib.request

import duckdb
import ifcopenshell

OPS = ["count", "NetVolume", "GrossVolume", "NetSideArea", "NetArea", "schema",
       "duplicates", "unsupported"]
PLAN = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "operation": {"type": "string", "enum": OPS},
        "classes": {"type": "array", "items": {"type": "string"}, "maxItems": 4},
        "storey": {"type": "string"},
    },
    "required": ["operation", "classes", "storey"],
}
PROMPT = """Translate the question into a single IFC query. Never answer it or write SQL.
classes is an array of singular IFC entity names like IfcWall, IfcBeam, IfcColumn,
IfcBuildingStorey, IfcTask, IfcFooting, IfcSpace. For one combined count include both classes.
storey is the requested storey name or prefix (preserve leading zeros), otherwise "".
Use schema for IFC schema family, duplicates for duplicate GlobalIds. Both take classes=[].
For totals use the requested quantity name. Net wall area is NetSideArea. Net slab area is NetArea.
If asked for a quantity AND the number missing that quantity, choose the quantity operation, never count. The executor automatically reports missing values. Do not invent filters. Use unsupported for other
properties, arbitrary filters, explanations, separate answers, or unclear requests.
Examples:
How many doors are on level 03? -> {"operation":"count","classes":["IfcDoor"],"storey":"03"}
Sum of all beam net volumes -> {"operation":"NetVolume","classes":["IfcBeam"],"storey":""}"""


def plan(question):
    body = dict(model="qwen3:4b-instruct", stream=False, format=PLAN, keep_alive="30m",
                options=dict(temperature=0.2, num_ctx=8192, num_predict=384),
                messages=[dict(role="system", content=PROMPT), dict(role="user", content=question)])
    request = urllib.request.Request("http://127.0.0.1:11479/api/chat", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=180) as res:
        result = json.load(res)
    if result.get("done_reason") == "length":
        raise ValueError("Incomplete query plan.")
    return json.loads(result["message"]["content"]), result.get("eval_count")


class LocalIndex:
    def __init__(self, model):
        self.db = duckdb.connect(":memory:", config={"enable_external_access": "false", "threads": "2"})
        self.schema = model.schema
        self.floors = {x.id(): x.Name or "" for x in model.by_type("IfcBuildingStorey")}
        units = model.by_type("IfcProject")[0].UnitsInContext
        self.units = {u.Name for u in (units.Units if units else [])
                      if u.is_a("IfcSIUnit") and not u.Prefix}
        schema = ifcopenshell.schema_by_name(model.schema_identifier)
        self.ancestors = {}
        for entity in schema.entities():
            name = entity.name()
            lineage = set()
            while entity:
                lineage.add(entity.name())
                entity = entity.supertype()
            self.ancestors[name] = lineage
        self.names = {k.lower(): k for k in self.ancestors}
        self._table("objects", "id bigint, kind varchar, guid varchar",
                    ((e.id(), e.is_a(), e.GlobalId if e.is_a("IfcRoot") else None) for e in model))
        self._table("members", "id bigint, floor_id bigint",
                    ((e.id(), r.RelatingStructure.id())
                     for r in model.by_type("IfcRelContainedInSpatialStructure") for e in r.RelatedElements))
        self._table("quantities", "id bigint, prop varchar, amount double", self._quantities(model))

    def _table(self, name, definition, rows):
        # All table names and SQL fragments below are internal constants.
        self.db.execute(f"CREATE TABLE {name} ({definition})")
        batch = []
        def insert():
            fields = ", ".join(f"json_extract_string(value, '$[{i}]')" for i in range(len(batch[0])))
            self.db.execute(f"INSERT INTO {name} SELECT {fields} FROM json_each(?)",
                            [json.dumps(batch, allow_nan=False)])
            batch.clear()
        for row in rows:
            batch.append(row)
            if len(batch) == 10000:
                insert()
        if batch:
            insert()

    @staticmethod
    def _quantities(model):
        for rel in model.by_type("IfcRelDefinesByProperties"):
            qset = rel.RelatingPropertyDefinition
            if not hasattr(qset, "is_a") or not qset.is_a("IfcElementQuantity"):
                continue
            for item in qset.Quantities:
                if item.Name not in OPS[1:5]:
                    continue
                value = None
                if not item.Unit:
                    if item.Name.endswith("Volume") and item.is_a("IfcQuantityVolume"):
                        value = item.VolumeValue
                    elif item.Name.endswith("Area") and item.is_a("IfcQuantityArea"):
                        value = item.AreaValue
                for obj in rel.RelatedObjects:
                    yield obj.id(), item.Name, value

    def execute(self, spec):
        op = spec.get("operation")
        names = spec.get("classes")
        floor = spec.get("storey")
        if op not in OPS[:-1] or not isinstance(floor, str) or not isinstance(names, list):
            raise ValueError("Outside the supported query set.")
        if op in ("schema", "duplicates"):
            if names or floor:
                raise ValueError("Metadata query has an unexpected filter.")
            if op == "schema":
                return self.schema
            repeated = self.db.execute("SELECT count(guid) - count(DISTINCT guid) FROM objects").fetchone()[0]
            return "Yes" if repeated else "No"
        if not 1 <= len(names) <= 4 or not all(isinstance(n, str) for n in names):
            raise ValueError("Expected one to four IFC classes.")
        requested = {self.names.get(n.lower()) for n in names}
        if None in requested or len(requested) != len(names):
            raise ValueError("Unknown or repeated IFC class.")
        kinds = [name for name, parents in self.ancestors.items() if requested & parents]
        args = [json.dumps(kinds)]
        clause = " FROM objects o WHERE kind IN (SELECT json_extract_string(value, '$') FROM json_each(?))"
        if floor:
            matches = [i for i, label in self.floors.items() if label.casefold().startswith(floor.casefold())]
            if len(matches) != 1:
                raise ValueError("The storey prefix must identify exactly one storey.")
            clause += " AND o.id IN (SELECT id FROM members WHERE floor_id=?)"
            args.append(matches[0])
        if op == "count":
            return str(self.db.execute("SELECT count(*)" + clause, args).fetchone()[0])
        volume = op.endswith("Volume")
        if ("CUBIC_METRE" if volume else "SQUARE_METRE") not in self.units:
            raise ValueError("Review the project quantity units.")
        sql = ("WITH selected AS (SELECT id" + clause + ") "
               "SELECT count(*), count(q.amount), sum(q.amount), count(q.id), count(DISTINCT s.id) "
               "FROM selected s LEFT JOIN quantities q ON s.id=q.id AND q.prop=?")
        rows, covered, total, supplied, elements = self.db.execute(sql, args + [op]).fetchone()
        if rows != elements or supplied != covered:
            raise ValueError("Repeated quantities or explicit units require review.")
        if not covered or not math.isfinite(total):
            raise ValueError("No usable recorded quantities.")
        return f"{total:.6f} {'m³' if volume else 'm²'}, {elements-covered} missing out of {elements}"

    def ask(self, q):
        start = time.perf_counter()
        spec, tokens = plan(q)
        generated = time.perf_counter()
        reply = dict(route="Structured query", plan=spec, eval_count=tokens,
                     model_s=generated-start, model="qwen3:4b-instruct")
        try:
            reply["answer"] = self.execute(spec)
        except ValueError as exc:
            reply.update(answer=str(exc), unavailable=True)
        reply["query_s"] = time.perf_counter()-generated
        return reply