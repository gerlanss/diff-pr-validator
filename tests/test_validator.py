"""Automated diff-pr-validator tests.

Runs validator.py as a subprocess over the fixtures in fixtures/ and
checks the exit code and overall result of each scenario.

To run:  python3 -m unittest discover -s tests -v
         (from the project root)
"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VALIDATOR = ROOT / "validator.py"
REPO = ROOT / "fixtures" / "repo-teste"
DIFFS = ROOT / "fixtures" / "diffs"


def run_validator(*args):
    """Runs the validator and returns (exit_code, stdout)."""
    proc = subprocess.run(
        [sys.executable, str(VALIDATOR), *args],
        capture_output=True,
        text=True,
        timeout=120,
    )
    return proc.returncode, proc.stdout


class TestValidator(unittest.TestCase):
    def test_repo_sem_diff_passa(self):
        code, out = run_validator("--repo", str(REPO))
        self.assertEqual(code, 0, out)
        self.assertIn("Overall result: PASSED", out)
        self.assertIn("ran 2 test", out)

    def test_diff_bom_passa(self):
        code, out = run_validator(
            "--diff", str(DIFFS / "good.patch"), "--repo", str(REPO)
        )
        self.assertEqual(code, 0, out)
        self.assertIn("Overall result: PASSED", out)
        self.assertIn("calc.py (+5 -0)", out)
        self.assertIn("test_calc.py (+7 -1)", out)
        self.assertIn("ran 3 test", out)

    def test_diff_quebrado_teste_falha(self):
        code, out = run_validator(
            "--diff", str(DIFFS / "broken-test.patch"), "--repo", str(REPO)
        )
        self.assertEqual(code, 1, out)
        self.assertIn("Overall result: FAILED", out)
        self.assertIn("FAIL test_add", out)
        self.assertIn("AssertionError: -1 != 5", out)

    def test_diff_quebrado_sintaxe_falha(self):
        code, out = run_validator(
            "--diff", str(DIFFS / "broken-syntax.patch"), "--repo", str(REPO)
        )
        self.assertEqual(code, 1, out)
        self.assertIn("Overall result: FAILED", out)
        self.assertIn("SyntaxError", out)

    def test_diff_que_nao_aplica_falha(self):
        with tempfile.NamedTemporaryFile(
            "w", suffix=".patch", delete=False
        ) as f:
            f.write(
                "diff --git a/inexistente.py b/inexistente.py\n"
                "--- a/inexistente.py\n"
                "+++ b/inexistente.py\n"
                "@@ -1 +1 @@\n-x = 1\n+x = 2\n"
            )
            bad = f.name
        code, out = run_validator("--diff", bad, "--repo", str(REPO))
        self.assertEqual(code, 1, out)
        self.assertIn("diff could not be applied", out)

    def test_saida_json(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            out_path = f.name
        code, _ = run_validator(
            "--diff",
            str(DIFFS / "good.patch"),
            "--repo",
            str(REPO),
            "--output",
            out_path,
        )
        self.assertEqual(code, 0)
        data = json.loads(Path(out_path).read_text(encoding="utf-8"))
        self.assertEqual(data["overall"], "passed")
        self.assertEqual(
            [c["name"] for c in data["checks"]],
            ["diff_apply", "lint", "tests"],
        )
        self.assertTrue(all(c["status"] == "passed" for c in data["checks"]))
        self.assertEqual(
            data["changed_files"],
            [
                {"path": "calc.py", "added": 5, "removed": 0},
                {"path": "test_calc.py", "added": 7, "removed": 1},
            ],
        )

    def test_repo_inexistente_erro_uso(self):
        code, _ = run_validator("--repo", str(ROOT / "nao-existe"))
        self.assertEqual(code, 2)

    def test_repo_original_nao_e_alterado(self):
        before = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(REPO),
            capture_output=True,
            text=True,
        ).stdout
        run_validator("--diff", str(DIFFS / "good.patch"), "--repo", str(REPO))
        after = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(REPO),
            capture_output=True,
            text=True,
        ).stdout
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
