"""Independent checks on the same IFC revision. No model or CastorIQ data used as truth."""
import collections
import hashlib
import math
import re
import time
from pathlib import Path
import ifcopenshell

TYPES = {
    "wall":"Wall", "door":"Door", "window":"Window", "footing":"Footing",
    "beam":"Beam", "column":"Column", "slab":"Slab", "space":"Space",
    "building storey":"BuildingStorey", "storey":"BuildingStorey",
    "task":"Task", "construction task":"Task", "stair flight":"StairFlight",
    "opening":"OpeningElement", "building":"Building", "site":"Site",
    "material":"Material", "work schedule":"WorkSchedule", "pipe segment":"PipeSegment"
}
for kind in "Roof Stair Railing Ramp RampFlight Member Plate CurtainWall Covering Pile Furniture FurnishingElement BuildingElementProxy Space Zone Project DuctSegment PipeFitting DuctFitting PipeSegment Valve Pump AirTerminal DistributionElement Element Product Group System LightFixture ReinforcingBar Chimney ShadingDevice WallStandardCase".split():
    TYPES[re.sub(r"(?<!^)([A-Z])",r" \1",kind).lower()]=kind
TYPES.update({"ifc"+x.lower():x for x in list(TYPES.values())})
for schema in ('IFC2X3','IFC4','IFC4X3'):
    for entity in ifcopenshell.schema_by_name(schema).entities():
        kind=entity.name()[3:]
        TYPES.setdefault(entity.name().lower(),kind)
        TYPES.setdefault(re.sub(r"(?<!^)([A-Z])",r" \1",kind).lower(),kind)
WORDS=dict(zip("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split(),range(21)))
NUMBER=r"(?:\d+|"+'|'.join(WORDS)+r")"

def parse(question):
    q=re.sub(r"\s+"," ",question.lower().strip().rstrip("?.!")).replace("stories","storeys").replace("story","storey")
    q=q.replace("netvolume","net volume").replace("grossvolume","gross volume")
    if q in ("which ifc schema family does this file use","what is the ifc schema","which ifc schema is used"):
        return "schema",[],None
    if q in ("are there any duplicate globalids","are there duplicate global ids","are there duplicate globalids"):
        return "duplicates",[],None
    if re.fullmatch(r"how many (?:doors and windows|windows and doors) are there combined(?:\? give one total)?",q):
        return "count",["Door","Window"],None
    prefix=None
    f=re.search(r" (?:are directly assigned to the storey whose name starts with|on (?:storey|level)) ([\w .-]{1,60})$",q)
    if f:
        prefix=f[1]
        q=q[:f.start()]
    q=re.sub(r"^(?:please |can you |tell me )","",q)
    q=re.sub(r"^(?:what is |what's |give me |show me )?(?:the )?","",q)
    q=re.sub(r" (?:in (?:the |this )?(?:building|file|model|project|ifc file)|in total)$","",q)
    q=re.sub(r" (?:are there|are defined|does the building have|are present|are|do we have)$","",q)
    q=re.sub(r"^(?:total )?(.+?) count$",r"count \1",q)
    c=re.fullmatch(r"(?:how many|count(?: all| of)?|(?:total )?number of|total) (.+?)(?: records)?",q)
    if c:
        name=c[1] if c[1] in TYPES else c[1].removesuffix("s")
        if name in TYPES:return "count",[TYPES[name]],prefix
    q=re.sub(r"(?:,)? in (?:square|cubic) met(?:res|ers)$","",q)
    for kind,prop in [("wall","NetSideArea"),("slab","NetArea")]:
        if q in (f"total {kind} area using {prop.lower()}",f"total net {kind} area",f"net area of all {kind}s"):
            return prop,[TYPES[kind]],prefix
    m=re.fullmatch(r"(?:(?:sum of the|total|combined) )?(?:recorded )?(net|gross) volume(?: values)? (?:of|for) (?:all )?(\w+)s(?:,? and how many \2s are missing that value)?",q)
    if not m:m=re.fullmatch(r"(?:total )?(net|gross) (\w+)s? volume",q)
    if m and m[2].removesuffix("s") in TYPES:
        return m[1].title()+"Volume",[TYPES[m[2].removesuffix("s")]],prefix
    raise ValueError("No reliable file check for this wording. Try a class count or a total net volume.")

def reference(model,op,types,prefix):
    if op=="schema":
        return [model.schema],model.schema,"Header · "+model.schema_identifier,""
    if op=="duplicates":
        ids=collections.Counter(e.GlobalId for e in model.by_type("IfcRoot"))
        n=sum(v>1 for v in ids.values())
        return [bool(n)],"Yes" if n else "No",f"{n} repeated GlobalIds across IfcRoot records",""
    source=" + ".join("Ifc"+t for t in types)
    els=[el for t in types for el in model.by_type("Ifc"+t)]
    if prefix:
        floor,=[x for x in model.by_type("IfcBuildingStorey") if (x.Name or '').casefold().startswith(prefix)]
        members={e.id() for r in floor.ContainsElements for e in r.RelatedElements}
        els=[e for e in els if e.id() in members]
        source+=f" · direct containment on {floor.Name}"
    if op=="count":return [len(els)],str(len(els)),source,""
    isvol=op.endswith("Volume")
    unit="m³" if isvol else "m²"
    target="CUBIC_METRE" if isvol else "SQUARE_METRE"
    if not any(u.is_a("IfcSIUnit") and not u.Prefix and u.Name==target for u in model.by_type("IfcProject")[0].UnitsInContext.Units):
        raise ValueError("Unsupported IFC units.")
    vals=[]
    for el in els:
        qs=[q for rel in getattr(el,"IsDefinedBy",[]) if rel.is_a("IfcRelDefinesByProperties")
            and rel.RelatingPropertyDefinition.is_a("IfcElementQuantity")
            for q in rel.RelatingPropertyDefinition.Quantities if q.Name==op]
        if not qs:continue
        if len(qs)!=1 or qs[0].Unit or not qs[0].is_a("IfcQuantityVolume" if isvol else "IfcQuantityArea"):
            raise ValueError("Quantity definitions or units need manual review.")
        vals.append(qs[0].VolumeValue if isvol else qs[0].AreaValue)
    if not vals:raise ValueError("No usable recorded values in the IFC.")
    n=math.fsum(vals)
    missing=len(els)-len(vals)
    label=f"{n:.6f}".rstrip("0").rstrip(".")+" "+unit
    source+=f" · {op} on {len(vals)}/{len(els)} elements"
    if missing:label+=f" · {missing} missing"
    return [n],label,source,unit

def number(s):
    return WORDS[s] if s in WORDS else int(s)

def extract(answer,op,types,unit,need_missing):
    a=re.sub(r"[*_#]","",answer.lower()).replace("\\boxed{","").replace("\\text{","").replace("}","").replace("^{","^")
    if re.search(r"could not find|cannot determine|not enough|unable to|insufficient|approximately|at least|not available",a):return None
    if op=="schema":
        m=re.search(r"\bifc(?:2x3|4x3|4)\b",a)
        return ([m[0].upper()],m[0].upper()) if m else None
    if op=="duplicates":
        m=re.match(r"\s*(yes|no)\b",a)
        if not m:m=re.search(r"\b(no) duplicate",a)
        return ([m[1]=="yes"],m[1].title()) if m else None
    last=re.split(r"(?:final )?answer\s*:",a)[-1].strip()
    if op=="count":
        if re.fullmatch(NUMBER+r"[.!]?",last):
            n=number(last.rstrip(".!"))
        elif len(types)>1:
            m=re.search(r"\b(\d+)\s+(?:doors and windows|windows and doors) combined\b",a)
            if not m:m=re.search(r"combined total[^=\n]*=[^=\n]*=\s*(\d+)\b",a)
            if not m:return None
            n=int(m[1])
        else:
            nouns="|".join(re.escape(k) for k,v in TYPES.items() if v==types[0])
            hits=set(number(s) for s in re.findall(r"(?<![\w.,-])("+NUMBER+r")\s+(?:"+nouns+r")s?\b",last))
            if not hits:
                hits=set(map(int,re.findall(r"(?:number of|count of|total)\s+(?:"+nouns+r")s?(?: in the model)?\s*(?:is|:|=)\s*(\d+)\b",last)))
            if len(hits)!=1:return None
            n=hits.pop()
        return [n],str(n)
    u=r"(?:m(?:³|\^?3)|cubic met(?:res|ers))" if unit=="m³" else r"(?:m(?:²|\^?2)|square met(?:res|ers))"
    pattern=r"(?<![\d.,-])(\d+(?:\.\d+)?)\s*"+u+r"\b"
    matches=set(map(float,re.findall(pattern,last)))
    if len(matches)!=1:
        matches=set(map(float,re.findall(r"(?:total|sum|combined|recorded)[^\n=]{0,105}?\bis\s+"+pattern,last)))
    if len(matches)!=1:return None
    n=matches.pop()
    result=[n];text=f"{n} {unit}"
    if need_missing:
        m=re.search(r"\b("+NUMBER+r")\s+(?:beams?\s+)?(?:(?:are|is) )?missing\b",last)
        if m:
            result.append(number(m[1]));text+=f" · {result[1]} missing"
    return result,text

def verify(path,sha,q,reply,shared=None):
    started=time.perf_counter()
    out=dict(label=None,observed=None,score=None,status="Not scored",source="",note="")
    try:
        op,types,prefix=parse(q)
        key=(sha,q)
        if shared is None:shared={}
        if key not in shared:
            raw=Path(path).read_bytes()
            if hashlib.sha256(raw).hexdigest()!=sha:raise ValueError("File revision mismatch.")
            model=ifcopenshell.open(str(path))
            shared[key]=reference(model,op,types,prefix)
        original,label,source,unit=shared[key]
        truth=list(original)
        out.update(label=label,source=source)
        need="missing" in q.lower() or "missing" in label
        if need:
            m=re.search(r"(\d+) missing",label)
            truth.append(int(m[1]) if m else 0)
        if reply.get("unavailable"):
            out["note"]="No supported answer returned."
            return out
        if "plan" in reply:
            spec=reply["plan"]
            actual=sorted(n.lower() for n in spec["classes"])
            expected=sorted("ifc"+n.lower() for n in types)
            if spec["operation"]!=op or actual!=expected or spec["storey"].casefold()!=(prefix or "").casefold():
                out.update(status="Mismatch",score=0,note="The operation, class or storey differs from the file check.")
                return out
        got=extract(reply["answer"],op,types,unit,need)
        if reply.get("done_reason")=="length" or got is None:
            out['note']="No single complete answer could be read reliably. Compare the text with the IFC."
            return out
        vals,out['observed']=got
        if len(vals)!=len(truth):
            out['note']="Missing quantity coverage was not stated. The IFC sum may be partial."
            return out
        out["values"]=vals
        out["unit"]=unit
        scores=[]
        for i,(x,y) in enumerate(zip(vals,truth)):
            if x==y or (i==0 and unit and abs(x-y)<=.01000001):scores.append(1)
            elif op in ("schema","duplicates"):scores.append(0)
            else:scores.append(min(x,y)/max(x,y))
        match=all(s==1 for s in scores)
        if op in ("schema","duplicates"):
            out["difference"]="None" if match else "Different values"
        else:
            out["difference"]=" · ".join(f"{round(abs(x-y),6):.8g}"+((" "+unit).rstrip() if i==0 else " missing") for i,(x,y) in enumerate(zip(vals,truth)))
        out.update(score=100 if match else min(99.9,round(100*sum(scores)/len(scores),1)),
                   status="Match" if match else "Mismatch",
                   note="Only the requested facts are compared. Check the extracted answer against the full reply.")
        return out
    except Exception as exc:
        out["note"]=str(exc) if type(exc)==ValueError and str(exc).startswith(("No reliable","No usable","Unsupported","Quantity","File revision")) else "This request needs manual IFC review."
        return out
    finally:
        out["ms"]=round((time.perf_counter()-started)*1000)
