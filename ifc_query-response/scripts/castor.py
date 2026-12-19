"""Install a verified CastorIQ snapshot and its sample without requiring Git history."""
from pathlib import Path
import hashlib
import shutil
import tempfile
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
VENDOR = ROOT / ".vendor" / "CastorIQ"
REVISION = "2a65f153576a895bb58f2abcadfd747ae0deba32"
EXPECTED = Path(__file__).with_suffix(".sha256").read_text().strip()
URL = f"https://codeload.github.com/CarloCogni/CastorIQ/zip/{REVISION}"
SAMPLE = "fixtures/benchmark/Ifc4_SampleHouse.ifc"


def files(archive):
    for member in archive.infolist():
        if member.is_dir():
            continue
        name = member.filename.split("/", 1)[1]
        if name in ("LICENSE", "README.md", "pyproject.toml", "uv.lock", SAMPLE) or (
            name.startswith("src/") and not name.startswith(("src/static/", "src/ifc_viewer/frontend/"))
        ):
            yield name, member


def unpack(path, destination):
    with zipfile.ZipFile(path) as archive:
        selected = sorted(files(archive))
        checksum = hashlib.sha256()
        for name, member in selected:
            checksum.update(name.encode() + b"\0" + hashlib.sha256(archive.read(member)).digest())
        if checksum.hexdigest() != EXPECTED:
            raise SystemExit("CastorIQ source verification failed. Retry with a clean download.")
        for name, member in selected:
            target = (destination / name).resolve()
            if not target.is_relative_to(destination.resolve()):
                raise ValueError("Invalid archive path")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.read(member))
    (destination / ".source-id").write_text(EXPECTED)


def install():
    stamp = VENDOR / ".source-id"
    if stamp.is_file() and stamp.read_text() == EXPECTED and (VENDOR / "uv.lock").is_file():
        return
    if VENDOR.exists():
        raise SystemExit("Move the older .vendor/CastorIQ folder aside, then start again.")
    VENDOR.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=VENDOR.parent) as temp:
        archive = Path(temp) / "source.zip"
        with urllib.request.urlopen(URL, timeout=180) as response, archive.open("wb") as output:
            shutil.copyfileobj(response, output)
        unpack(archive, Path(temp) / "verified")
        (Path(temp) / "verified").rename(VENDOR)
