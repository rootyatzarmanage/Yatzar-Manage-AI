"""Full-file numerical tools for CastorIQ. The separate checker reads raw relationships."""
from pathlib import Path
import math,collections,time
import ifcopenshell as ios
import ifcopenshell.geom as geom
from ifcopenshell.util.element import get_psets
from ifcopenshell.util.unit import calculate_unit_scale
from verify_answer import parse

def open_model(path):
    m=ios.open(str(path))
    if len(m.by_type('IfcProject'))!=1:raise ValueError('Expected one IfcProject')
    return m

def mesh(m):
    settings=geom.settings()
    settings.set(settings.USE_WORLD_COORDS,True)
    parts=[];budget=180000
    objs=[x for x in m.by_type('IfcElement') if not x.is_a('IfcFeatureElement')]
    counts=collections.Counter(x.is_a()[3:] for x in objs)
    for x in objs:
        if budget<=0 or len(parts)>=4000:break
        if not x.Representation:continue
        try:
            shape=geom.create_shape(settings,x)
            g=shape.geometry
            faces=list(g.faces)
            if not faces or len(faces)>budget*3:continue
            vertices=[round(n,6) for n in g.verts]
            if not all(map(math.isfinite,vertices)):continue
            parts.append([x.is_a()[3:],x.id(),vertices,faces,list(g.edges)])
            budget-=len(faces)//3
        except Exception:continue
    return parts,counts

class Inventory:
    def __init__(self,m):
        self.model=m
        self.byfloor={}
        for r in m.by_type("IfcRelContainedInSpatialStructure"):
            self.byfloor.setdefault(r.RelatingStructure.id(),set()).update(x.id() for x in r.RelatedElements)
        self.floors={x.id():x.Name or '' for x in m.by_type('IfcBuildingStorey')}
        self.ids=[x.GlobalId for x in m.by_type('IfcRoot')]
    def facts(self,q):
        try:
            op,types,prefix=parse(q)
            m=self.model
            if op=='schema': result=m.schema
            elif op=='duplicates':
                n=sum(count>1 for count in collections.Counter(self.ids).values())
                result=f'{n} duplicate GlobalIds among {len(self.ids)} IfcRoot records'
            else:
                objs=[x for t in types for x in m.by_type("Ifc"+t)]
                if prefix:
                    floor,=[i for i,name in self.floors.items() if name.casefold().startswith(prefix)]
                    objs=[x for x in objs if x.id() in self.byfloor.get(floor,set())]
                if op=='count':
                    result=str(len(objs))
                else:
                    vol=op.endswith('Volume')
                    unit='m³' if vol else 'm²'
                    factor=calculate_unit_scale(m,'VOLUMEUNIT' if vol else 'AREAUNIT')
                    values=[]
                    for x in objs:
                        found=[p[op] for p in get_psets(x,qtos_only=True,should_inherit=False).values() if op in p]
                        if len(found)>1:raise ValueError()
                        if found:
                            if any(item.Unit for r in getattr(x,'IsDefinedBy',()) if r.is_a('IfcRelDefinesByProperties') and r.RelatingPropertyDefinition.is_a('IfcElementQuantity') for item in r.RelatingPropertyDefinition.Quantities if item.Name==op):
                                return 'Unsupported explicit quantity unit. State that the total requires manual review.'
                            values.append(found[0])
                    result=(f'{math.fsum(values)*factor:.6f} {unit}' if values else 'No recorded values')
                    result+=f', {len(objs)-len(values)} missing out of {len(objs)} elements'
                    if len(values)<len(objs):result+=' (partial coverage)'
            return ('Source: full local IFC inventory, including classes outside the search index. '
                'Method: '+op+' over '+(', '.join('Ifc'+t for t in types) or 'model metadata')+
                (' with direct storey prefix '+prefix if prefix else '')+
                '. Result: '+result+'.')
        except (TypeError,ValueError,AttributeError,RuntimeError,IndexError):return None

def evaluate(engine,inv,path,sha,q):
    from engine import ask
    from verify_answer import verify
    start=time.perf_counter()
    reply=ask(engine,q,inv.facts(q))
    reply['seconds']=round(time.perf_counter()-start,6)
    reply['check']=verify(path,sha,q,reply)
    return reply
