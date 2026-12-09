#!/usr/bin/env python3
"""diff-pr-validator — local validator for agent-generated diffs/PRs.

Basic usage:
    python3 validator.py --repo ./repo-teste
    python3 validator.py --diff example.patch --repo ./repo-teste
    python3 validator.py --diff example.patch --repo ./repo-teste --output report.json

What it does:
  1. Copies the repository to a temporary directory (never changes the original).
  2. If a diff is given, applies it to the copy (``git apply`` or ``patch``).
  3. Inspects the diff: lists changed files and added/removed lines.
  4. Runs basic lint on the changed Python files (``python -m py_compile``;
     uses ``ruff`` or ``flake8`` when available).
  5. Runs the repository's tests (``pytest`` if available, otherwise ``unittest``).
  6. Produces a text report (stdout) and/or JSON (``--output``).

Exit code: 0 = everything passed; 1 = some check failed;
2 = usage/environment error (missing repo or diff, internal failure).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path


# ---------------------------------------------------------------------------
# Estruturas de dados
# ---------------------------------------------------------------------------

@dataclass
class CheckResult:
    """Result of a single check (lint, tests, diff application)."""

    name: str
    status: str  # "passed" | "failed" | "skipped" | "error"
    detail: str = ""
    output: str = ""


@dataclass
class Report:
    repo: str
    diff: str | None
    changed_files: list[dict] = field(default_factory=list)
    checks: list[CheckResult] = field(default_factory=list)
    overall: str = "passed"
    duration_seconds: float = 0.0

    def to_dict(self) -> dict:
        return {
            "tool": "diff-pr-validator",
            "version": "0.1.0",
            "repo": self.repo,
            "diff": self.diff,
            "overall": self.overall,
            "duration_seconds": round(self.duration_seconds, 2),
            "changed_files": self.changed_files,
            "checks": [
                {
                    "name": c.name,
                    "status": c.status,
                    "detail": c.detail,
                    "output": c.output,
                }
                for c in self.checks
            ],
        }

    def to_text(self) -> str:
        lines = [
            "diff-pr-validator report",
            f"Repository: {self.repo}",
            f"Diff: {self.diff or '(none — validating the repository as-is)'}",
            f"Overall result: {'PASSED' if self.overall == 'passed' else 'FAILED'}",
            f"Duration: {self.duration_seconds:.1f}s",
            "",
            "Changed files:",
        ]
        if self.changed_files:
            for f in self.changed_files:
                lines.append(
                    f"  - {f['path']} (+{f['added']} -{f['removed']})"
                )
        else:
            lines.append("  (no files changed by the diff)")
        lines.append("")
        lines.append("Checks:")
        for c in self.checks:
            icon = {"passed": "OK  ", "failed": "FAILED", "skipped": "SKIPPED", "error": "ERROR "}.get(
                c.status, "????"
            )
            lines.append(f"  [{icon}] {c.name}: {c.detail}")
            if c.output:
                for out_line in c.output.strip().splitlines():
                    lines.append(f"         {out_line}")
        return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Inspeção do diff
# ---------------------------------------------------------------------------

DIFF_FILE_RE = re.compile(r"^diff --git a/(.+?) b/(.+)$")
DIFF_HEADER_RE = re.compile(r"^\+\+\+ b/(.+)$")


def parse_diff(diff_path: Path) -> list[dict]:
    """Extracts, from a unified diff, the changed files and line counts.

    Returns a list of dicts: {"path": str, "added": int, "removed": int}.
    """
    files: dict[str, dict] = {}
    current: str | None = None
    for raw in diff_path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = DIFF_FILE_RE.match(raw)
        if m:
            current = m.group(2)
            files.setdefault(current, {"path": current, "added": 0, "removed": 0})
            continue
        m = DIFF_HEADER_RE.match(raw)
        if m and m.group(1) != "/dev/null":
            current = m.group(1)
            files.setdefault(current, {"path": current, "added": 0, "removed": 0})
            continue
        if current is None:
            continue
        if raw.startswith("+++ ") or raw.startswith("--- "):
            continue
        if raw.startswith("+"):
            files[current]["added"] += 1
        elif raw.startswith("-"):
            files[current]["removed"] += 1
    return list(files.values())


# ---------------------------------------------------------------------------
# Execução de comandos
# ---------------------------------------------------------------------------

def run(cmd: list[str], cwd: Path, timeout: int) -> subprocess.CompletedProcess:
    """Runs a command capturing output; never raises on exit code."""
    return subprocess.run(
        cmd,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=timeout,
        stdin=subprocess.DEVNULL,  # nunca esperar entrada interativa
    )


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------

def apply_diff(workdir: Path, diff_path: Path, timeout: int) -> CheckResult:
    """Applies the diff to the working copy. Tries `git apply`, falls back to `patch`."""
    if shutil.which("git"):
        proc = run(["git", "apply", "--whitespace=nowarn", str(diff_path)], workdir, timeout)
        if proc.returncode == 0:
            return CheckResult("diff_apply", "passed", "diff applied with git apply")
        git_error = (proc.stderr or proc.stdout).strip()
    else:
        git_error = "git not found"

    if shutil.which("patch"):
        proc = run(["patch", "-p1", "--input", str(diff_path)], workdir, timeout)
        if proc.returncode == 0:
            return CheckResult("diff_apply", "passed", "diff applied with patch -p1")
        patch_error = (proc.stderr or proc.stdout).strip()
        return CheckResult(
            "diff_apply",
            "failed",
            "diff could not be applied (git apply and patch both failed)",
            f"git: {git_error}\npatch: {patch_error}",
        )

    return CheckResult("diff_apply", "error", "neither git nor patch available", git_error)


def lint_python_files(workdir: Path, py_files: list[Path], timeout: int) -> CheckResult:
    """Basic lint: py_compile on each .py file + ruff/flake8 when available."""
    if not py_files:
        return CheckResult("lint", "skipped", "no Python files changed")

    failures: list[str] = []
    outputs: list[str] = []

    for f in py_files:
        proc = run(
            [sys.executable, "-m", "py_compile", str(f)],
            workdir,
            timeout,
        )
        if proc.returncode != 0:
            failures.append(str(f))
            outputs.append((proc.stderr or proc.stdout).strip())

    # External linters, when installed, run as a complement (they do not
    # replace py_compile, which is the guaranteed minimum).
    for tool, args in (("ruff", ["check"]), ("flake8", [])):
        if shutil.which(tool):
            proc = run([tool, *args, *[str(f) for f in py_files]], workdir, timeout)
            if proc.returncode != 0:
                failures.append(f"{tool}")
                outputs.append((proc.stdout or proc.stderr).strip())

    if failures:
        return CheckResult(
            "lint",
            "failed",
            f"lint failed in: {', '.join(failures)}",
            "\n".join(outputs),
        )
    detail = f"py_compile OK in {len(py_files)} Python file(s)"
    if shutil.which("ruff"):
        detail += " (+ ruff)"
    elif shutil.which("flake8"):
        detail += " (+ flake8)"
    return CheckResult("lint", "passed", detail)


def find_test_files(workdir: Path) -> list[Path]:
    """Finds Python test files (test_*.py or *_test.py)."""
    found = []
    for pattern in ("test_*.py", "*_test.py"):
        found.extend(p for p in workdir.rglob(pattern) if "__pycache__" not in p.parts)
    return sorted(set(found))


def run_tests(workdir: Path, timeout: int) -> CheckResult:
    """Runs the test suite: pytest if available, otherwise unittest."""
    test_files = find_test_files(workdir)
    if not test_files:
        return CheckResult("tests", "skipped", "no test files found")

    if shutil.which("pytest"):
        proc = run([sys.executable, "-m", "pytest", "-q"], workdir, timeout)
        output = (proc.stdout or "") + (proc.stderr or "")
        if proc.returncode == 0:
            m = re.search(r"(\d+) passed", output)
            return CheckResult(
                "tests",
                "passed",
                f"pytest: {m.group(0) if m else 'all tests passed'}",
                output.strip(),
            )
        return CheckResult("tests", "failed", "pytest found failures", output.strip())

    # Fallback: unittest (standard library, always available).
    proc = run(
        [sys.executable, "-m", "unittest", "discover", "-s", ".", "-p", "test_*.py", "-v"],
        workdir,
        timeout,
    )
    output = (proc.stdout or "") + (proc.stderr or "")
    ran = re.search(r"Ran (\d+) test", output)
    ok = "OK" in output.splitlines()[-3:] if output.strip() else False
    if proc.returncode == 0 and ok:
        return CheckResult(
            "tests",
            "passed",
            f"unittest: {ran.group(0).lower() if ran else 'tests passed'}",
            output.strip(),
        )
    failed = re.findall(r"^(FAIL|ERROR): (.+)$", output, re.M)
    detail = "unittest found failures"
    if failed:
        detail += ": " + ", ".join(f"{kind} {name}" for kind, name in failed)
    return CheckResult("tests", "failed", detail, output.strip())


# ---------------------------------------------------------------------------
# Fluxo principal
# ---------------------------------------------------------------------------

def validate(repo: Path, diff: Path | None, timeout: int) -> Report:
    start = time.monotonic()
    report = Report(repo=str(repo), diff=str(diff) if diff else None)

    with tempfile.TemporaryDirectory(prefix="diff-pr-validator-") as tmp:
        workdir = Path(tmp) / "repo"
        # Copies the repo without .git (validation does not need the history).
        shutil.copytree(
            repo,
            workdir,
            ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache"),
        )

        if diff is not None:
            report.changed_files = parse_diff(diff)
            apply_result = apply_diff(workdir, diff, timeout)
            report.checks.append(apply_result)
            if apply_result.status != "passed":
                # Without the diff applied, lint/tests cannot be trusted.
                report.checks.append(
                    CheckResult("lint", "skipped", "diff not applied")
                )
                report.checks.append(
                    CheckResult("tests", "skipped", "diff not applied")
                )
                report.overall = "failed"
                report.duration_seconds = time.monotonic() - start
                return report
            py_files = [
                workdir / f["path"]
                for f in report.changed_files
                if f["path"].endswith(".py") and (workdir / f["path"]).exists()
            ]
        else:
            # No diff: validates the repository as-is (all .py files).
            py_files = sorted(
                p for p in workdir.rglob("*.py") if "__pycache__" not in p.parts
            )

        report.checks.append(lint_python_files(workdir, py_files, timeout))
        report.checks.append(run_tests(workdir, timeout))

    report.overall = (
        "passed"
        if all(c.status in ("passed", "skipped") for c in report.checks)
        else "failed"
    )
    report.duration_seconds = time.monotonic() - start
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Local validator for agent-generated diffs/PRs."
    )
    parser.add_argument("--repo", required=True, help="Repository directory to validate.")
    parser.add_argument("--diff", help=".patch/.diff file to apply before validating.")
    parser.add_argument(
        "--output",
        help="Report output file (.json writes JSON, any other extension writes text).",
    )
    parser.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="Report format on stdout (default: text).",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=120,
        help="Maximum time (s) per executed command (default: 120).",
    )
    args = parser.parse_args(argv)

    # Absolute paths: commands run inside a temporary directory,
    # so paths relative to the original cwd would stop existing there.
    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        print(f"Error: repository not found: {repo}", file=sys.stderr)
        return 2

    diff = Path(args.diff).resolve() if args.diff else None
    if diff is not None and not diff.is_file():
        print(f"Error: diff not found: {diff}", file=sys.stderr)
        return 2

    try:
        report = validate(repo, diff, args.timeout)
    except subprocess.TimeoutExpired as e:
        print(f"Error: timed out running: {' '.join(e.cmd)}", file=sys.stderr)
        return 2
    except Exception as e:  # noqa: BLE001 - an unexpected error becomes exit 2 with a message
        print(f"Internal error: {e}", file=sys.stderr)
        return 2

    if args.output:
        out = Path(args.output)
        if out.suffix == ".json":
            out.write_text(
                json.dumps(report.to_dict(), indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
        else:
            out.write_text(report.to_text(), encoding="utf-8")
        print(f"Report saved to: {out}")

    if args.format == "json":
        print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    else:
        print(report.to_text(), end="")

    return 0 if report.overall == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
