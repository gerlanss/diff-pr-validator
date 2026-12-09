#!/usr/bin/env python3
"""diff-pr-validator — validador local de diff/PR gerado por agente de código.

Uso básico:
    python3 validator.py --repo ./repo-teste
    python3 validator.py --diff exemplo.patch --repo ./repo-teste
    python3 validator.py --diff exemplo.patch --repo ./repo-teste --output relatorio.json

O que ele faz:
  1. Copia o repositório para um diretório temporário (nunca altera o original).
  2. Se um diff for informado, aplica-o na cópia (``git apply`` ou ``patch``).
  3. Inspeciona o diff: lista arquivos alterados e linhas adicionadas/removidas.
  4. Roda lint básico nos arquivos Python alterados (``python -m py_compile``;
     usa ``ruff`` ou ``flake8`` quando disponíveis).
  5. Roda os testes do repositório (``pytest`` se disponível, senão ``unittest``).
  6. Gera um relatório em texto (stdout) e/ou JSON (``--output``).

Código de saída: 0 = tudo passou; 1 = alguma verificação falhou;
2 = erro de uso/ambiente (repo ou diff inexistente, falha interna).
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
    """Resultado de uma verificação individual (lint, testes, aplicação do diff)."""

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
            "Relatório diff-pr-validator",
            f"Repositório: {self.repo}",
            f"Diff: {self.diff or '(nenhum — validando o repositório como está)'}",
            f"Resultado geral: {'PASSOU' if self.overall == 'passed' else 'FALHOU'}",
            f"Duração: {self.duration_seconds:.1f}s",
            "",
            "Arquivos alterados:",
        ]
        if self.changed_files:
            for f in self.changed_files:
                lines.append(
                    f"  - {f['path']} (+{f['added']} -{f['removed']})"
                )
        else:
            lines.append("  (nenhum arquivo alterado pelo diff)")
        lines.append("")
        lines.append("Verificações:")
        for c in self.checks:
            icon = {"passed": "OK  ", "failed": "FALHOU", "skipped": "PULOU", "error": "ERRO "}.get(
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
    """Extrai, de um diff unificado, os arquivos alterados e nº de linhas.

    Retorna uma lista de dicts: {"path": str, "added": int, "removed": int}.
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
    """Roda um comando capturando saída; nunca levanta exceção por exit code."""
    return subprocess.run(
        cmd,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=timeout,
        stdin=subprocess.DEVNULL,  # nunca esperar entrada interativa
    )


# ---------------------------------------------------------------------------
# Verificações
# ---------------------------------------------------------------------------

def apply_diff(workdir: Path, diff_path: Path, timeout: int) -> CheckResult:
    """Aplica o diff na cópia de trabalho. Tenta `git apply`, cai para `patch`."""
    if shutil.which("git"):
        proc = run(["git", "apply", "--whitespace=nowarn", str(diff_path)], workdir, timeout)
        if proc.returncode == 0:
            return CheckResult("diff_apply", "passed", "diff aplicado com git apply")
        git_error = (proc.stderr or proc.stdout).strip()
    else:
        git_error = "git não encontrado"

    if shutil.which("patch"):
        proc = run(["patch", "-p1", "--input", str(diff_path)], workdir, timeout)
        if proc.returncode == 0:
            return CheckResult("diff_apply", "passed", "diff aplicado com patch -p1")
        patch_error = (proc.stderr or proc.stdout).strip()
        return CheckResult(
            "diff_apply",
            "failed",
            "diff não pôde ser aplicado (git apply e patch falharam)",
            f"git: {git_error}\npatch: {patch_error}",
        )

    return CheckResult("diff_apply", "error", "nem git nem patch disponíveis", git_error)


def lint_python_files(workdir: Path, py_files: list[Path], timeout: int) -> CheckResult:
    """Lint básico: py_compile em cada arquivo .py + ruff/flake8 se disponíveis."""
    if not py_files:
        return CheckResult("lint", "skipped", "nenhum arquivo Python alterado")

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

    # Linters externos, quando instalados, rodam como complemento (não substituem
    # o py_compile, que é o mínimo garantido).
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
            f"lint falhou em: {', '.join(failures)}",
            "\n".join(outputs),
        )
    detail = f"py_compile OK em {len(py_files)} arquivo(s) Python"
    if shutil.which("ruff"):
        detail += " (+ ruff)"
    elif shutil.which("flake8"):
        detail += " (+ flake8)"
    return CheckResult("lint", "passed", detail)


def find_test_files(workdir: Path) -> list[Path]:
    """Encontra arquivos de teste Python (test_*.py ou *_test.py)."""
    found = []
    for pattern in ("test_*.py", "*_test.py"):
        found.extend(p for p in workdir.rglob(pattern) if "__pycache__" not in p.parts)
    return sorted(set(found))


def run_tests(workdir: Path, timeout: int) -> CheckResult:
    """Roda a suíte de testes: pytest se disponível, senão unittest."""
    test_files = find_test_files(workdir)
    if not test_files:
        return CheckResult("tests", "skipped", "nenhum arquivo de teste encontrado")

    if shutil.which("pytest"):
        proc = run([sys.executable, "-m", "pytest", "-q"], workdir, timeout)
        output = (proc.stdout or "") + (proc.stderr or "")
        if proc.returncode == 0:
            m = re.search(r"(\d+) passed", output)
            return CheckResult(
                "tests",
                "passed",
                f"pytest: {m.group(0) if m else 'todos os testes passaram'}",
                output.strip(),
            )
        return CheckResult("tests", "failed", "pytest encontrou falhas", output.strip())

    # Fallback: unittest (biblioteca padrão, sempre disponível).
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
            f"unittest: {ran.group(0).lower() if ran else 'testes passaram'}",
            output.strip(),
        )
    failed = re.findall(r"^(FAIL|ERROR): (.+)$", output, re.M)
    detail = "unittest encontrou falhas"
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
        # Copia o repo sem o .git (a validação não precisa do histórico).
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
                # Sem o diff aplicado não dá para confiar em lint/testes.
                report.checks.append(
                    CheckResult("lint", "skipped", "diff não aplicado")
                )
                report.checks.append(
                    CheckResult("tests", "skipped", "diff não aplicado")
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
            # Sem diff: valida o repositório como está (todos os .py).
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
        description="Validador local de diff/PR gerado por agente de código."
    )
    parser.add_argument("--repo", required=True, help="Diretório do repositório a validar.")
    parser.add_argument("--diff", help="Arquivo .patch/.diff a aplicar antes de validar.")
    parser.add_argument(
        "--output",
        help="Arquivo de saída do relatório (.json grava JSON, outra extensão grava texto).",
    )
    parser.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="Formato do relatório no stdout (padrão: text).",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=120,
        help="Tempo máximo (s) por comando executado (padrão: 120).",
    )
    args = parser.parse_args(argv)

    # Caminhos absolutos: os comandos rodam dentro de um diretório temporário,
    # então caminhos relativos ao cwd original deixariam de existir lá.
    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        print(f"Erro: repositório não encontrado: {repo}", file=sys.stderr)
        return 2

    diff = Path(args.diff).resolve() if args.diff else None
    if diff is not None and not diff.is_file():
        print(f"Erro: diff não encontrado: {diff}", file=sys.stderr)
        return 2

    try:
        report = validate(repo, diff, args.timeout)
    except subprocess.TimeoutExpired as e:
        print(f"Erro: tempo esgotado executando: {' '.join(e.cmd)}", file=sys.stderr)
        return 2
    except Exception as e:  # noqa: BLE001 - erro inesperado vira saída 2 com mensagem
        print(f"Erro interno: {e}", file=sys.stderr)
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
        print(f"Relatório salvo em: {out}")

    if args.format == "json":
        print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    else:
        print(report.to_text(), end="")

    return 0 if report.overall == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
