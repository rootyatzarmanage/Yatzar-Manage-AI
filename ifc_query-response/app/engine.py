"""Measure the self-hosted CastorIQ Ask service. Run via the local launcher."""
import hashlib, json, logging, urllib.request
from pathlib import Path
import settings as cfg
import django
django.setup()
from django.contrib.auth import get_user_model
from django.core.files import File
from environments.services.access_service import ProjectAccessService
from chat.models import ChatSession
from chat.services.rag_service import RAGService
from ifc_processor.models import IFCFile
from ifc_processor.services.processor import IFCProcessingService

from environments.models import Project
from time import perf_counter as timer
logging.disable(logging.WARNING)
ROOT=cfg.ROOT
MODEL=cfg.OLLAMA_MODEL
def api(route):
    with urllib.request.urlopen("http://127.0.0.1:11479/api/"+route,timeout=8) as resp:
        return json.load(resp)

def elapsed(start):
    return round(timer()-start,6)

class ReadOnlyProcessor(IFCProcessingService):
    def _register_in_git(self):
        """This service never writes model revisions into Git."""
        return None


def connect(source,sha):
    models={m['name'] for m in api('tags')['models']}
    if not {MODEL,'mxbai-embed-large:latest'} <= models:
        raise RuntimeError('Local chat and embedding models required.')
    user,created=get_user_model().objects.get_or_create(username='ifc-reader')
    if created:
        user.set_unusable_password()
        user.save()
    rag=RAGService(user=user)
    if (rag.llm.provider,rag.llm.model,rag.llm.base_url)!=( "ollama",MODEL,"http://127.0.0.1:11479"):
        raise RuntimeError("Unexpected inference service")
    llm=rag.llm._llm
    llm.reasoning=None
    llm.num_predict=384
    llm.num_ctx=8192
    llm.temperature=0.2
    tag="local-"+sha
    project=Project.objects.filter(name=tag,owner=user).first()
    if project is None or not project.ifc_files.filter(status=IFCFile.Status.COMPLETED).exists():
        if source is None or hashlib.sha256(source.read_bytes()).hexdigest()!=sha:
            raise ValueError("Missing or changed IFC revision")
        if project is None:
            project=Project.objects.create(name=tag,owner=user)
            ProjectAccessService.bootstrap_owner_membership(project)
        with source.open("rb") as stream:
            record=IFCFile.objects.create(project=project,name=source.name,
                file=File(stream,name=source.name),status=IFCFile.Status.PENDING)
        if not ReadOnlyProcessor(record).run_pipeline():
            raise RuntimeError("IFC indexing failed")
    file=project.ifc_files.get(status=IFCFile.Status.COMPLETED)
    if hashlib.sha256(Path(file.file.path).read_bytes()).hexdigest()!=sha:
        raise ValueError("Unexpected cached IFC.")
    embedded=file.entities.filter(embedding__isnull=False).count()
    if not embedded and file.entities.exists():
        print("Rebuilding empty embedding index",flush=True)
        if not IFCProcessingService(file)._generate_embeddings():
            raise RuntimeError("Embedding failed")
        embedded=file.entities.filter(embedding__isnull=False).count()
    print(f"CastorIQ | {file.entities.count()} entities | {embedded} embeddings | {MODEL}",flush=True)
    session=ChatSession.objects.create(project=project,user=user,mode=ChatSession.Mode.ASK,title="Independent local queries")
    return rag,project,session

class Events:
    def __init__(self):
        self.route='Retrieval'
        self.stats={}
    def emit(self,phase,status,message,detail=None):
        if 'Verified Computation' in message:self.route='Computed'
    def is_cancelled(self):return False

def ask(engine,q,facts=None):
    rag,project,session=engine
    obs=Events()
    old=rag.llm.invoke
    def invoke(*args,**kwargs):
        start=timer()
        resp=old(*args,**kwargs)
        obs.stats['model_s']=elapsed(start)
        info=resp.response_metadata
        obs.stats.update({k:info.get(k) for k in ['model','load_duration','eval_count','prompt_eval_count','done_reason']})
        return resp
    object.__setattr__(rag.llm,"invoke",invoke)
    start=timer()
    try:
        if facts:
            obs.route="Full file"
            hits=[]
            text,_=rag._generate_response(q+"\nGive one concise sentence with the computed answer, units and missing count where applicable. Begin yes/no answers with Yes or No.",[],rag._get_project_metadata(project),
                "Verified Computation — full IFC index",session,aggregate_context_str=facts)
        else:
            text,hits,_=rag.generate_answer(project,session,q,scope="ifc",emitter=obs)
        secs=elapsed(start)
        return dict(answer=text,seconds=secs,route=obs.route,items=len(hits),**obs.stats)
    finally:
        object.__setattr__(rag.llm,"invoke",old)

