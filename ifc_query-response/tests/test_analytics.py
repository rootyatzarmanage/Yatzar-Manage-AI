"""Check the independent executor on synthetic entities without invoking Ollama."""
import sys
import unittest
from pathlib import Path
import ifcopenshell

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from analytics import LocalIndex


class Analytics(unittest.TestCase):
    def setUp(self):
        model = ifcopenshell.file(schema="IFC4")
        for kind in ("IfcProject", "IfcWall", "IfcWallStandardCase", "IfcDoor"):
            model.create_entity(kind, GlobalId=ifcopenshell.guid.new())
        self.idx = LocalIndex(model)
        self.addCleanup(self.idx.db.close)

    def count(self, *names):
        return self.idx.execute(dict(operation="count", classes=list(names), storey=""))

    def test_subtypes(self):
        self.assertEqual(self.count("IfcWall"), "2")

    def test_union(self):
        self.assertEqual(self.count("IfcWall", "IfcDoor"), "3")

    def test_invalid_class(self):
        with self.assertRaises(ValueError):
            self.count("not_a_class")

    def test_unknown_storey(self):
        with self.assertRaises(ValueError):
            self.idx.execute(dict(operation="count", classes=["IfcWall"], storey="ZZ"))

    def test_unsupported(self):
        with self.assertRaises(ValueError):
            self.idx.execute(dict(operation="unsupported", classes=[], storey=""))
