import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))


class TestLedger(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.env = dict(os.environ, LEDGER_FILE=os.path.join(self.dir.name, "ledger.json"))

    def tearDown(self):
        self.dir.cleanup()

    def run_ledger(self, *args):
        return subprocess.run([sys.executable, os.path.join(HERE, "ledger.py"), *args],
                              capture_output=True, text=True, env=self.env)

    def test_add_and_list(self):
        self.run_ledger("add", "2026-01-02", "12.5", "food", "lunch")
        self.run_ledger("add", "2026-01-01", "3", "transport")
        self.assertEqual(self.run_ledger("list").stdout,
                         "2026-01-01        3.00  transport\n"
                         "2026-01-02       12.50  food  lunch\n")

    def test_report(self):
        for amount, category in (("10", "food"), ("2.25", "food"), ("-1", "transport")):
            self.run_ledger("add", "2026-01-01", amount, category)
        self.assertEqual(self.run_ledger("report").stdout,
                         "food                 12.25\n"
                         "transport            -1.00\n"
                         "total                11.25\n")


if __name__ == "__main__":
    unittest.main()
