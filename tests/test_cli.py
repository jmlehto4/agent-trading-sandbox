import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from sandbox import DISCLAIMER

ROOT = Path(__file__).resolve().parent.parent


class CliTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)

    def cli(self, *args):
        return subprocess.run([sys.executable, "-m", "sandbox", *args], cwd=ROOT, capture_output=True, text=True,
                              timeout=300)

    def test_demo_runs_end_to_end(self):
        done = self.cli("demo", "--out", str(self.tmp / "demo"))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(DISCLAIMER, done.stdout)
        summary = json.loads((self.tmp / "demo" / "summary.json").read_text())
        self.assertEqual(summary["days"], 5)
        self.assertGreater(summary["fills"], 0)
        self.assertFalse(any(t["disabled"] for t in summary["traders"].values()))

    def test_compare_shows_the_toggle_changing_behaviour(self):
        done = self.cli("compare", "--out", str(self.tmp / "cmp"))
        self.assertEqual(done.returncode, 0, done.stderr)
        runs = json.loads((self.tmp / "cmp" / "compare.json").read_text())["runs"]
        self.assertEqual(runs["off"][0]["traders"]["listener"]["fills"], 0)
        self.assertGreater(runs["on"][0]["traders"]["listener"]["fills"], 0)

    def test_config_mistakes_give_one_line(self):
        demo = json.loads((ROOT / "examples" / "demo.json").read_text())
        broken = [{}, [], {**demo, "funds": {}}, {**demo, "traders": ["x"]}, {**demo, "session": 5},
                  {**demo, "session": {"timezone": 7}}, {**demo, "data": {"synthetic": {"seed": [], "days": 1}}},
                  {**demo, "data": {"path": "no.csv", "bar_label": "open", "symbol": "ES"}}]
        for n, config in enumerate(broken):
            with self.subTest(n):
                path = self.tmp / f"{n}.json"
                path.write_text(json.dumps(config))
                done = self.cli("run", str(path), "--out", str(self.tmp / f"o{n}"))
                self.assertEqual(done.returncode, 2, done.stderr)
                self.assertEqual(len(done.stderr.strip().splitlines()), 1, done.stderr)
                self.assertTrue(done.stderr.startswith("error: "))
