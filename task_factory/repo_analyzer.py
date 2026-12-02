"""Static AST + Git repository analyzer for automated task planning."""

from __future__ import annotations

import ast
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(slots=True)
class ModuleSummary:
    """Structural summary of a single Python source module."""

    rel_path: str
    line_count: int
    docstring: str
    classes: list[str] = field(default_factory=list)
    functions: list[str] = field(default_factory=list)
    imports: list[str] = field(default_factory=list)


@dataclass(slots=True)
class RepoAnalysis:
    """Repository metadata, AST module map, and baseline test inventory."""

    repo_path: Path
    base_commit: str
    repo_slug: str
    repo_url: str
    license_name: str
    package_name: str
    package_version: str
    requires_python: str
    source_root: str
    modules: list[ModuleSummary]
    test_files: list[str]
    collected_tests: list[str]

    def to_prompt_context(self) -> str:
        """Format a compact, information-dense repository overview for LLM planning."""
        lines = [
            f"Repository: {self.repo_slug} ({self.repo_url})",
            f"Package: {self.package_name} v{self.package_version} (requires-python {self.requires_python})",
            f"Base commit: {self.base_commit}",
            f"License: {self.license_name}",
            f"Source root: {self.source_root}",
            f"Baseline collected regression tests: {len(self.collected_tests)} across {len(self.test_files)} files",
            "",
            "Source Modules:",
        ]
        for mod in self.modules:
            doc_first = mod.docstring.splitlines()[0].strip() if mod.docstring else ""
            lines.append(f"- {mod.rel_path} ({mod.line_count} lines): {doc_first}")
            if mod.classes:
                lines.append(f"  Classes: {', '.join(mod.classes[:12])}")
            if mod.functions:
                lines.append(f"  Functions: {', '.join(mod.functions[:12])}")
        lines.append("")
        lines.append("Existing Test Files:")
        for tf in self.test_files:
            lines.append(f"- {tf}")
        return "\n".join(lines)


def _git_output(repo_path: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo_path), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return result.stdout.strip()


def _summarize_python_file(path: Path, repo_path: Path) -> ModuleSummary:
    text = path.read_text(encoding="utf-8")
    tree = ast.parse(text, filename=str(path))
    doc = ast.get_docstring(tree) or ""
    classes: list[str] = []
    functions: list[str] = []
    imports: list[str] = []

    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            methods = [
                n.name
                for n in node.body
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                and not n.name.startswith("__")
            ]
            suffix = f"({', '.join(methods[:6])})" if methods else ""
            classes.append(f"{node.name}{suffix}")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not node.name.startswith("_"):
                functions.append(node.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.append(node.module)

    return ModuleSummary(
        rel_path=path.relative_to(repo_path).as_posix(),
        line_count=len(text.splitlines()),
        docstring=doc,
        classes=classes,
        functions=functions,
        imports=sorted(set(imports)),
    )


def _collect_pytest_nodeids(repo_path: Path, python_exe: Path) -> list[str]:
    result = subprocess.run(
        [str(python_exe), "-m", "pytest", "--collect-only", "-q"],
        cwd=str(repo_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    nodeids: list[str] = []
    for line in result.stdout.splitlines():
        stripped = line.strip()
        if "::" in stripped and not stripped.startswith(("=", "-")):
            nodeids.append(stripped)
    return nodeids


def analyze_repository(
    repo_path: Path,
    *,
    base_commit: str | None = None,
    repo_slug: str = "pallets/click",
    repo_url: str = "https://github.com/pallets/click",
    default_license: str = "BSD-3-Clause",
    python_exe: Path | None = None,
) -> RepoAnalysis:
    """Analyze a clean local git repository and collect its AST & test inventory."""
    repo_path = repo_path.resolve()
    if not (repo_path / ".git").exists():
        raise FileNotFoundError(f"Not a git repository: {repo_path}")

    resolved_commit = base_commit or _git_output(repo_path, "rev-parse", "HEAD")
    if len(resolved_commit) != 40:
        resolved_commit = _git_output(repo_path, "rev-parse", resolved_commit)

    pyproject_path = repo_path / "pyproject.toml"
    pyproject = (
        tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        if pyproject_path.exists()
        else {}
    )
    project_meta = pyproject.get("project", {})
    package_name = str(project_meta.get("name", repo_path.name))
    package_version = str(project_meta.get("version", "0.0.0"))
    requires_python = str(project_meta.get("requires-python", ">=3.10"))
    license_field = project_meta.get("license", default_license)
    license_name = (
        license_field.get("text", default_license)
        if isinstance(license_field, dict)
        else str(license_field)
    )

    src_candidate = repo_path / "src"
    source_root = "src" if src_candidate.is_dir() else "."
    py_root = src_candidate if src_candidate.is_dir() else repo_path

    modules = [
        _summarize_python_file(py_file, repo_path)
        for py_file in sorted(py_root.rglob("*.py"))
        if "tests" not in py_file.parts and ".git" not in py_file.parts
    ]

    tests_dir = repo_path / "tests"
    test_files = (
        sorted(p.relative_to(repo_path).as_posix() for p in tests_dir.rglob("test_*.py"))
        if tests_dir.is_dir()
        else []
    )

    py_bin = python_exe or Path(sys.executable)
    collected_tests = _collect_pytest_nodeids(repo_path, py_bin)

    return RepoAnalysis(
        repo_path=repo_path,
        base_commit=resolved_commit,
        repo_slug=repo_slug,
        repo_url=repo_url,
        license_name=license_name,
        package_name=package_name,
        package_version=package_version,
        requires_python=requires_python,
        source_root=source_root,
        modules=modules,
        test_files=test_files,
        collected_tests=collected_tests,
    )
