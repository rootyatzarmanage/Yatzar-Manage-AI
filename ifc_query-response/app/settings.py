import os, sys, logging, time, secrets
from pathlib import Path
BASE = Path(__file__).resolve().parents[1]
ROOT = BASE / ".runtime"
ROOT.mkdir(mode=0o700, exist_ok=True)
SRC = BASE / ".vendor" / "CastorIQ" / "src"
sys.path.insert(0,str(SRC))
def loopback(event,args):
    if event=="socket.connect" and isinstance(args[1],tuple) and args[1][0] not in ("127.0.0.1","::1"):
        raise PermissionError("IFC Desk allows only loopback connections")
sys.addaudithook(loopback)
os.environ.update(OLLAMA_HOST="http://127.0.0.1:11479", OLLAMA_MODEL="qwen3:4b-instruct", ASK_PROVIDER="ollama", ASK_MODEL="qwen3:4b-instruct",
    OLLAMA_EMBED_MODEL="mxbai-embed-large", PROVISION_SAMPLE_PROJECT_ON_USER_CREATE="False", OLLAMA_REQUEST_TIMEOUT="180",
    ANTHROPIC_API_KEY="", GROQ_API_KEY="", LANGCHAIN_TRACING_V2="false", LANGSMITH_TRACING="false", NO_PROXY="*",no_proxy="*",
    DJANGO_SECRET_KEY=secrets.token_hex(40), DJANGO_SETTINGS_MODULE="settings", DJANGO_DEBUG="False", PYTHON_DOTENV_DISABLED="1", RAG_DETERMINISTIC_BYPASS_LLM="false")
from config.settings.base import *
DATABASES = {"default": {"ENGINE":"django.db.backends.postgresql","NAME":"ifcdesk","USER":"ifcdesk","HOST":"127.0.0.1","PORT":55743,"TIME_ZONE":"GMT","PASSWORD":(ROOT/"pgpass").read_text().strip()}}
MEDIA_ROOT = ROOT / "private-media"
