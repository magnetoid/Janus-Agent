"""Each file in examples/ holds cells to set and what show() must give."""
import json
import unittest
from pathlib import Path

from sheet import Sheet


class TestExamples(unittest.TestCase):
    def test_examples(self):
        for path in sorted(Path(__file__).with_name("examples").glob("*.json")):
            example = json.loads(path.read_text(encoding="utf-8"))
            sheet = Sheet()
            for name, typed in example["cells"].items():
                sheet.set(name, typed)
            for name, shown in example["shows"].items():
                with self.subTest(example=path.stem, cell=name):
                    self.assertEqual(sheet.show(name), shown)

    def test_rows(self):
        sheet = Sheet()
        sheet.set("A1", "1")
        sheet.set("B1", "=A1 + 1")
        sheet.insert_row(1)
        self.assertEqual(sheet.raw("B2"), "=A2 + 1")
        sheet.delete_row(1)
        self.assertEqual(sheet.raw("B1"), "=A1 + 1")


if __name__ == "__main__":
    unittest.main()
