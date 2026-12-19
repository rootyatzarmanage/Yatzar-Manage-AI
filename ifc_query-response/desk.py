"""One-step local setup and launch for IFC Desk."""
import argparse
import hashlib
import os
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

from scripts.castor import ROOT, VENDOR, install

RUNTIME = ROOT / ".runtime"
PYTHON = VENDOR / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
MODELS = ("qwen3:4b-instruct", "mxbai-embed-large")
READY = RUNTIME / "setup-id"


def run(*args, cwd=ROOT, capture=False):
    result = subprocess.run(list(map(str, args)), cwd=cwd, check=True,
                            stdout=subprocess.PIPE if capture else None, text=True)
    return result.stdout


def compose(*args, **opts):
    return run("docker", "compose", *args, **opts)


def version():
    digest = hashlib.sha256()
    for name in ("desk.py", "compose.yaml", "scripts/castor.sha256", "scripts/castor.py"):
        digest.update((ROOT / name).read_bytes())
    return digest.hexdigest()


def dependencies():
    RUNTIME.mkdir(mode=0o700, exist_ok=True)
    password = RUNTIME / "pgpass"
    if not password.exists():
        with password.open("x", encoding="ascii") as stream:
            stream.write(secrets.token_urlsafe(40))
        password.chmod(0o600)
    print("1/4  Preparing the verified CastorIQ source...", flush=True)
    install()
    print("2/4  Installing Python dependencies...", flush=True)
    run("uv", "sync", "--frozen", "--no-dev", "--python", "3.12", cwd=VENDOR)
    run("uv", "pip", "install", "--python", PYTHON, "duckdb==1.4.4")


def prepare(force=False):
    if not shutil.which("docker"):
        raise SystemExit("Install Docker Desktop with Linux containers and start it first.")
    if run("docker", "info", "--format", "{{.OSType}}", capture=True).strip() != "linux":
        raise SystemExit("Switch Docker to Linux containers.")
    compose("version")
    ready = (READY.is_file() and READY.read_text().strip() == version()
             and PYTHON.is_file() and (RUNTIME / "pgpass").is_file()
             and (VENDOR / "src").is_dir())
    if force or not ready:
        if not shutil.which("uv"):
            raise SystemExit("Use Start IFC Desk.cmd on Windows or install uv and retry.")
        dependencies()
    print("3/4  Starting PostgreSQL and Ollama...", flush=True)
    compose("up", "-d", "--wait", "--wait-timeout", "180")
    for model in MODELS:
        probe = subprocess.run(["docker", "compose", "exec", "-T", "ollama", "ollama",
                                "show", model], cwd=ROOT, capture_output=True)
        if probe.returncode:
            print(f"Downloading {model}. This can take several minutes.", flush=True)
            compose("exec", "-T", "ollama", "ollama", "pull", model)
    print("4/4  Checking the database and local engines...", flush=True)
    run(PYTHON, "-B", "app/migrate.py")
    run(PYTHON, "-B", "-c", "import duckdb, ifcopenshell")
    READY.write_text(version())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", nargs="?", default="start",
                        choices=["setup", "start", "stop", "test"])
    command = parser.parse_args().command
    os.environ["GIT_PYTHON_REFRESH"] = "quiet"
    os.environ.pop("UV_PROJECT_ENVIRONMENT", None)
    os.environ.pop("VIRTUAL_ENV", None)
    if command == "stop":
        compose("stop")
    elif command == "test":
        if not PYTHON.exists():
            raise SystemExit("Run setup or start IFC Desk first.")
        run(PYTHON, "-B", "-m", "unittest", "discover", "-s", "tests", "-v")
    else:
        prepare(force=command == "setup")
        if command == "start":
            print("Opening IFC Desk. Keep this window open until you select End session.", flush=True)
            try:
                run(PYTHON, "-B", "-u", "app/server.py")
            finally:
                compose("stop")


if __name__ == "__main__":
    try:
        main()
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"Startup failed. {exc}", file=sys.stderr)
        sys.exit(1)
