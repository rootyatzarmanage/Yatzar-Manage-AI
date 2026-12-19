"""Run after setup in a disposable environment with local Docker services."""
import hashlib
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
from server import ask, compare, load_file


def main():
    path = ROOT / ".vendor/CastorIQ/fixtures/benchmark/Ifc4_SampleHouse.ifc"
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    engine, inventory, source, state = load_file(path, sha, path.name)
    try:
        assert state["indexed"] and state["local_ready"]
        result = compare(engine, inventory, source, sha, "How many walls are there?", ask)
        for route in ("castor", "local"):
            check = result[route]["check"]
            assert check["label"] == "5" and check["status"] == "Match", route
        print("Both pipelines matched the sample house wall count.")
    finally:
        engine[2].delete()
        if inventory.local:
            inventory.local.db.close()


if __name__ == "__main__":
    main()
