"""Synthetic IFCs only. No database, downloads or model inference in CI."""
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest

import ifcopenshell

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from inventory import Inventory, open_model
from verify_answer import verify


class Checks(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "building.ifc"
        self.write_model(2)

    def write_model(self, count):
        model = ifcopenshell.file(schema="IFC4")
        model.create_entity("IfcProject", GlobalId=ifcopenshell.guid.new())
        for _ in range(count):
            model.create_entity("IfcWall", GlobalId=ifcopenshell.guid.new())
        model.write(str(self.path))
        self.sha = hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.inventory = Inventory(open_model(self.path))

    def check(self, answer, question="How many walls?"):
        return verify(self.path, self.sha, question, {"answer": answer})

    def test_match(self):
        self.assertEqual(self.check("2 walls")["score"], 100)

    def test_difference(self):
        result = self.check("1 wall")
        self.assertEqual(result["score"], 50)
        self.assertEqual(result["difference"], "1")

    def test_ambiguous_answer(self):
        self.assertIsNone(self.check("2 walls or 3 walls")["score"])

    def test_unsupported_filter(self):
        question = "How many red walls?"
        self.assertIsNone(self.inventory.facts(question))
        self.assertIsNone(self.check("2 walls", question)["score"])

    def test_new_revision(self):
        old = self.sha
        self.write_model(4)
        self.assertIn("Result: 4", self.inventory.facts("How many walls?"))
        self.assertEqual(self.check("4 walls")["label"], "4")
        stale = verify(self.path, old, "How many walls?", {"answer": "4 walls"})
        self.assertIsNone(stale["score"])

    def test_zero_count(self):
        self.assertEqual(self.check("0 doors", "How many doors?")["score"], 100)

    def test_missing_quantity(self):
        self.assertIsNone(self.check("25 m³", "Total net wall volume?")["score"])
