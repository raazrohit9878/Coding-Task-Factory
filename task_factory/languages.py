"""Polyglot language detection, structural summarization, test execution, and mutation."""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from task_factory.repo_analyzer import EnvironmentSpec, ModuleSummary


@dataclass(frozen=True, slots=True)
class LanguageProfile:
    """Metadata and toolchain defaults for a supported programming language."""

    key: str
    display_name: str
    docker_base_image: str
    source_extensions: tuple[str, ...]
    test_extensions: tuple[str, ...]
    feature_test_dir: str
    feature_test_ext: str
    default_install_command: str
    default_test_runner: str
    syntax_hint: str


LANGUAGE_PROFILES: dict[str, LanguageProfile] = {
    "python": LanguageProfile(
        key="python",
        display_name="Python",
        docker_base_image="python:3.12-slim",
        source_extensions=(".py",),
        test_extensions=(".py",),
        feature_test_dir="tests",
        feature_test_ext=".py",
        default_install_command="pip install --no-cache-dir -e . && pip install --no-cache-dir pytest",
        default_test_runner="pytest",
        syntax_hint="Write standalone pytest test functions (`def test_*(): assert ...`).",
    ),
    "javascript": LanguageProfile(
        key="javascript",
        display_name="JavaScript (Node.js)",
        docker_base_image="node:22-slim",
        source_extensions=(".js", ".jsx", ".mjs", ".cjs"),
        test_extensions=(".test.js", ".spec.js", ".test.mjs", ".spec.mjs"),
        feature_test_dir="tests",
        feature_test_ext=".mjs",
        default_install_command="npm ci || npm install",
        default_test_runner="node --test",
        syntax_hint=(
            "Write ESM Node built-in test runner code (`import test from 'node:test'; "
            "import assert from 'node:assert/strict';`) with 4-8 `test('...', () => { ... })` blocks."
        ),
    ),
    "typescript": LanguageProfile(
        key="typescript",
        display_name="TypeScript (Node.js)",
        docker_base_image="node:22-slim",
        source_extensions=(".ts", ".tsx", ".mts", ".cts"),
        test_extensions=(".test.ts", ".spec.ts", ".test.tsx", ".test.mjs"),
        feature_test_dir="tests",
        feature_test_ext=".mjs",
        default_install_command="npm ci || npm install",
        default_test_runner="node --test",
        syntax_hint=(
            "Write Node built-in test runner ESM code (`import test from 'node:test'; "
            "import assert from 'node:assert/strict';`) importing built or TS/JS modules cleanly."
        ),
    ),
    "java": LanguageProfile(
        key="java",
        display_name="Java",
        docker_base_image="eclipse-temurin:21-jdk",
        source_extensions=(".java",),
        test_extensions=("Test.java", "Tests.java"),
        feature_test_dir="tests",
        feature_test_ext=".java",
        default_install_command="javac -version",
        default_test_runner="javac",
        syntax_hint=(
            "Write a standalone Java test class matching the file name with a `public static void main(String[] args)` "
            "running 4-8 isolated test helper methods. Print `PASS: <test_name>` or `FAIL: <test_name> - <reason>` "
            "for each test case and exit non-zero (`System.exit(1)`) if any test fails."
        ),
    ),
    "c": LanguageProfile(
        key="c",
        display_name="C",
        docker_base_image="gcc:14-bookworm",
        source_extensions=(".c", ".h"),
        test_extensions=("_test.c", "test_.c"),
        feature_test_dir="tests",
        feature_test_ext=".c",
        default_install_command="gcc --version",
        default_test_runner="gcc",
        syntax_hint=(
            "Write a standalone C test harness with a `int main(void)` running 4-8 isolated test functions. "
            "Include target headers/files cleanly, print `PASS: <test_name>\\n` or `FAIL: <test_name>\\n` "
            "for each test, and return non-zero from `main()` if any test fails."
        ),
    ),
    "cpp": LanguageProfile(
        key="cpp",
        display_name="C++",
        docker_base_image="gcc:14-bookworm",
        source_extensions=(".cpp", ".cc", ".cxx", ".hpp", ".hh", ".hxx"),
        test_extensions=("_test.cpp", "test_.cpp", "Test.cpp"),
        feature_test_dir="tests",
        feature_test_ext=".cpp",
        default_install_command="g++ --version",
        default_test_runner="g++",
        syntax_hint=(
            "Write a standalone C++17 test harness with `int main()` running 4-8 isolated test functions. "
            "Print `PASS: <test_name>` or `FAIL: <test_name>` for each test case and return non-zero if any fails."
        ),
    ),
    "go": LanguageProfile(
        key="go",
        display_name="Go",
        docker_base_image="golang:1.23-bookworm",
        source_extensions=(".go",),
        test_extensions=("_test.go",),
        feature_test_dir=".",
        feature_test_ext="_test.go",
        default_install_command="go mod download",
        default_test_runner="go test",
        syntax_hint="Write standard Go `testing` tests (`func TestXxx(t *testing.T)` in package matching the repo).",
    ),
    "rust": LanguageProfile(
        key="rust",
        display_name="Rust",
        docker_base_image="rust:1.82-bookworm",
        source_extensions=(".rs",),
        test_extensions=(".rs",),
        feature_test_dir="tests",
        feature_test_ext=".rs",
        default_install_command="cargo fetch",
        default_test_runner="cargo test",
        syntax_hint="Write standard Rust integration tests (`#[test] fn test_...() { assert!(...); }`).",
    ),
    "csharp": LanguageProfile(
        key="csharp",
        display_name="C# / .NET",
        docker_base_image="mcr.microsoft.com/dotnet/sdk:8.0",
        source_extensions=(".cs",),
        test_extensions=("Tests.cs", "Test.cs"),
        feature_test_dir="tests",
        feature_test_ext=".cs",
        default_install_command="dotnet restore",
        default_test_runner="dotnet test",
        syntax_hint="Write standard xUnit/NUnit or executable C# assertions runnable via `dotnet test`.",
    ),
    "ruby": LanguageProfile(
        key="ruby",
        display_name="Ruby",
        docker_base_image="ruby:3.3-slim",
        source_extensions=(".rb",),
        test_extensions=("_spec.rb", "_test.rb"),
        feature_test_dir="test",
        feature_test_ext=".rb",
        default_install_command="bundle install",
        default_test_runner="ruby",
        syntax_hint="Write Minitest or standalone assertions outputting `PASS: <name>` / `FAIL: <name>`.",
    ),
    "php": LanguageProfile(
        key="php",
        display_name="PHP",
        docker_base_image="php:8.3-cli",
        source_extensions=(".php",),
        test_extensions=("Test.php",),
        feature_test_dir="tests",
        feature_test_ext=".php",
        default_install_command="composer install --no-interaction",
        default_test_runner="php",
        syntax_hint="Write standalone PHP assertions outputting `PASS: <name>` / `FAIL: <name>` and exiting 1 on failure.",
    ),
    "web": LanguageProfile(
        key="web",
        display_name="Web (HTML/CSS/JS)",
        docker_base_image="node:22-slim",
        source_extensions=(".html", ".htm", ".css", ".js", ".mjs"),
        test_extensions=(".test.mjs", ".test.js", ".spec.js"),
        feature_test_dir="tests",
        feature_test_ext=".mjs",
        default_install_command="node --version",
        default_test_runner="node --test",
        syntax_hint=(
            "Write Node built-in ESM tests (`import test from 'node:test'; import assert from 'node:assert/strict'; "
            "import fs from 'node:fs';`) verifying DOM structure, CSS/HTML attributes, and JS module/logic behavior."
        ),
    ),
}

IGNORED_REPO_DIRS: set[str] = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "target",
    "build",
    "dist",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "bin",
    "obj",
    "vendor",
}

ALL_CODE_EXTENSIONS: set[str] = {
    ext for prof in LANGUAGE_PROFILES.values() for ext in prof.source_extensions
}


@dataclass(slots=True)
class TestSummary:
    """Unified execution outcome across pytest, TAP/node, Go JSON, JUnit, and C/C++/Java runners."""

    total: int
    passed: int
    failed: int
    errors: int
    skipped: int
    returncode: int
    output: str
    failing_nodeids: list[str] = field(default_factory=list)
    passing_nodeids: list[str] = field(default_factory=list)


def get_language_profile(language: str) -> LanguageProfile:
    """Return profile for ``language``, falling back to web/generic cleanly."""
    return LANGUAGE_PROFILES.get((language or "python").lower(), LANGUAGE_PROFILES["web"])


def to_pascal_case(slug: str) -> str:
    """Convert snake_case task slug to PascalCase class identifier."""
    parts = [p for p in re.split(r"[^A-Za-z0-9]+", slug) if p]
    return "".join(p[:1].upper() + p[1:] for p in parts) or "Feature"


def feature_test_relpath(env_spec: EnvironmentSpec | None, slug: str) -> str:
    """Compute relative feature test path matched to the repository's language and test layout."""
    lang = env_spec.language if env_spec else "python"
    profile = get_language_profile(lang)
    test_root = env_spec.test_paths[0] if (env_spec and env_spec.test_paths) else profile.feature_test_dir

    if lang == "java":
        fname = f"TestFeature{to_pascal_case(slug)}.java"
    elif lang == "csharp":
        fname = f"Feature{to_pascal_case(slug)}Tests.cs"
    elif lang == "php":
        fname = f"Feature{to_pascal_case(slug)}Test.php"
    elif lang == "go":
        fname = f"feature_{slug}_test.go"
    else:
        fname = f"test_feature_{slug}{profile.feature_test_ext}"

    if test_root == ".":
        return fname
    return f"{test_root.rstrip('/')}/{fname}"


def _iter_repo_files(repo_path: Path) -> list[Path]:
    files: list[Path] = []
    for p in repo_path.rglob("*"):
        if not p.is_file():
            continue
        rel_parts = set(p.relative_to(repo_path).parts)
        if IGNORED_REPO_DIRS & rel_parts:
            continue
        files.append(p)
    return files


def detect_primary_language(repo_path: Path) -> str:
    """Detect dominant language from project build manifests and source extensions."""
    files = _iter_repo_files(repo_path)
    ext_counts: dict[str, int] = {}
    for p in files:
        suf = p.suffix.lower()
        if suf in ALL_CODE_EXTENSIONS:
            ext_counts[suf] = ext_counts.get(suf, 0) + 1

    has_pyproject = any((repo_path / f).is_file() for f in ("pyproject.toml", "setup.py", "setup.cfg"))
    has_pkg_json = (repo_path / "package.json").is_file()
    has_go_mod = (repo_path / "go.mod").is_file()
    has_cargo = (repo_path / "Cargo.toml").is_file()
    has_java_build = (repo_path / "pom.xml").is_file() or (repo_path / "build.gradle").is_file() or (repo_path / "build.gradle.kts").is_file()
    has_dotnet = any(repo_path.glob("*.csproj")) or any(repo_path.glob("*.sln"))
    has_cmake_or_make = (repo_path / "CMakeLists.txt").is_file() or (repo_path / "Makefile").is_file()

    # Manifest-first checks when corresponding source files exist
    if has_pyproject and ext_counts.get(".py", 0) > 0:
        return "python"
    if has_go_mod and ext_counts.get(".go", 0) > 0:
        return "go"
    if has_cargo and ext_counts.get(".rs", 0) > 0:
        return "rust"
    if has_java_build and ext_counts.get(".java", 0) > 0:
        return "java"
    if has_dotnet and ext_counts.get(".cs", 0) > 0:
        return "csharp"
    if has_pkg_json:
        ts_count = ext_counts.get(".ts", 0) + ext_counts.get(".tsx", 0)
        js_count = ext_counts.get(".js", 0) + ext_counts.get(".jsx", 0) + ext_counts.get(".mjs", 0)
        if ts_count > 0:
            return "typescript"
        if js_count > 0:
            return "javascript"
    if has_cmake_or_make:
        cpp_n = sum(ext_counts.get(e, 0) for e in (".cpp", ".cc", ".cxx", ".hpp"))
        c_n = ext_counts.get(".c", 0) + ext_counts.get(".h", 0)
        if cpp_n > 0:
            return "cpp"
        if c_n > 0:
            return "c"

    # Score purely by source extensions
    lang_scores: dict[str, int] = {}
    for key, prof in LANGUAGE_PROFILES.items():
        if key == "web":
            continue
        score = sum(ext_counts.get(e, 0) for e in prof.source_extensions)
        if score > 0:
            lang_scores[key] = score

    # Treat repos dominated by HTML/CSS (e.g. static frontend web apps) as "web"
    html_css = ext_counts.get(".html", 0) + ext_counts.get(".htm", 0) + ext_counts.get(".css", 0)
    if html_css > 0 and not lang_scores:
        return "web"
    if html_css > 0 and set(lang_scores.keys()) <= {"javascript"}:
        return "web"

    if lang_scores:
        return max(lang_scores.items(), key=lambda kv: kv[1])[0]
    return ""


def _summarize_c_cpp_java_js_go_rust(path: Path, repo_path: Path, language: str) -> ModuleSummary:
    """Lightweight regex-based structural extractor for non-Python source files."""
    from task_factory.repo_analyzer import ModuleSummary

    text = path.read_text(encoding="utf-8", errors="replace")
    rel = path.relative_to(repo_path).as_posix()
    lines = text.splitlines()

    classes: list[str] = []
    functions: list[str] = []
    imports: list[str] = []

    if language in {"java", "csharp"}:
        classes = re.findall(r"\b(?:class|interface|enum|record)\s+([A-Za-z_]\w*)", text)
        functions = re.findall(
            r"(?:public|private|protected|static|final|async|override|\s)+[\w<>\[\]]+\s+([A-Za-z_]\w*)\s*\([^;{}]*\)\s*\{",
            text,
        )
        imports = re.findall(r"^\s*(?:import|using)\s+([^;\s]+)", text, flags=re.MULTILINE)
    elif language in {"c", "cpp"}:
        classes = re.findall(r"\b(?:class|struct|enum)\s+([A-Za-z_]\w*)", text)
        functions = re.findall(
            r"^[A-Za-z_][\w\s\*:&<>]*?\b([A-Za-z_]\w*)\s*\([^;{}]*\)\s*(?:const\s*)?\{",
            text,
            flags=re.MULTILINE,
        )
        imports = re.findall(r'^\s*#include\s+[<"]([^>"]+)[>"]', text, flags=re.MULTILINE)
    elif language in {"javascript", "typescript", "web"}:
        classes = re.findall(r"\bclass\s+([A-Za-z_$][\w$]*)", text)
        fn_a = re.findall(r"\bfunction\s+([A-Za-z_$][\w$]*)\s*\(", text)
        fn_b = re.findall(r"\b(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?\(", text)
        functions = fn_a + fn_b
        imports = re.findall(r"""(?:from|require\()\s*['"]([^'"]+)['"]""", text)
        if path.suffix.lower() in {".html", ".htm"}:
            ids = re.findall(r'\bid=["\']([^"\']+)["\']', text)
            classes.extend([f"#{i}" for i in ids[:12]])
            imports.extend(re.findall(r'(?:src|href)=["\']([^"\']+)["\']', text))
    elif language == "go":
        classes = re.findall(r"\btype\s+([A-Za-z_]\w*)\s+(?:struct|interface)", text)
        functions = re.findall(r"^func\s+(?:\([^)]+\)\s+)?([A-Za-z_]\w*)\s*\(", text, flags=re.MULTILINE)
        imports = re.findall(r'^\s*"([^"]+)"', text, flags=re.MULTILINE)
    elif language == "rust":
        classes = re.findall(r"\b(?:struct|enum|trait)\s+([A-Za-z_]\w*)", text)
        functions = re.findall(r"\bfn\s+([A-Za-z_]\w*)\s*[<(]", text)
        imports = re.findall(r"^\s*use\s+([^;]+);", text, flags=re.MULTILINE)
    elif language in {"ruby", "php"}:
        classes = re.findall(r"\bclass\s+([A-Za-z_]\w*)", text)
        functions = re.findall(r"\b(?:def|function)\s+([A-Za-z_]\w*)", text)
        imports = re.findall(r"""\b(?:require|require_relative|use|include)\s+['"]?([^\s;'"]+)""", text)

    keywords = {"if", "for", "while", "switch", "catch", "sizeof", "return"}
    clean_funcs = sorted({f for f in functions if f not in keywords})[:25]
    return ModuleSummary(
        rel_path=rel,
        line_count=len(lines),
        docstring="",
        classes=sorted(set(classes))[:20],
        functions=clean_funcs,
        imports=sorted(set(imports))[:20],
    )


def summarize_source_file(path: Path, repo_path: Path, language: str) -> ModuleSummary:
    """Summarize source file using Python AST for ``.py`` or structural extractor otherwise."""
    from task_factory.repo_analyzer import ModuleSummary

    if path.suffix.lower() == ".py":
        text = path.read_text(encoding="utf-8", errors="replace")
        try:
            tree = ast.parse(text, filename=str(path))
        except SyntaxError:
            return ModuleSummary(rel_path=path.relative_to(repo_path).as_posix(), line_count=len(text.splitlines()), docstring="")
        doc = ast.get_docstring(tree) or ""
        classes: list[str] = []
        functions: list[str] = []
        imports: list[str] = []
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                methods = [
                    n.name
                    for n in node.body
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and not n.name.startswith("__")
                ]
                suffix = f"({', '.join(methods[:6])})" if methods else ""
                classes.append(f"{node.name}{suffix}")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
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
    return _summarize_c_cpp_java_js_go_rust(path, repo_path, language)


def find_existing_test_files(repo_path: Path, language: str, test_paths: list[str]) -> list[str]:
    """Locate existing test files in a repository for ``language``."""
    profile = get_language_profile(language)
    found: list[str] = []
    search_roots = [repo_path / tp for tp in test_paths if (repo_path / tp).exists()] or [repo_path]
    for root in search_roots:
        for p in sorted(root.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(repo_path)
            if IGNORED_REPO_DIRS & set(rel.parts):
                continue
            name = p.name
            if language == "python":
                if name.startswith("test_") and p.suffix == ".py":
                    found.append(rel.as_posix())
            elif any(name.endswith(sfx) or name.startswith("test_") for sfx in profile.test_extensions):
                if p.suffix.lower() in profile.source_extensions or p.suffix.lower() in {".mjs", ".js", ".py"}:
                    found.append(rel.as_posix())
    return sorted(set(found))


def validate_feature_test_syntax(language: str, test_code: str) -> str | None:
    """Return syntax error string if pre-check fails, or None if valid/skipped."""
    if not test_code.strip():
        return "Generated test_code is empty."
    if language == "python":
        try:
            ast.parse(test_code)
            return None
        except SyntaxError as exc:
            return f"SyntaxError in generated test_code: {exc}"
    if language in {"javascript", "web"} and shutil.which("node"):
        with tempfile.NamedTemporaryFile("w", suffix=".mjs", delete=False, encoding="utf-8") as tf:
            tf.write(test_code)
            tmp_name = tf.name
        try:
            proc = subprocess.run(["node", "--check", tmp_name], capture_output=True, text=True, timeout=15)
            if proc.returncode != 0:
                return f"Node syntax error: {proc.stderr.strip()}"
        finally:
            Path(tmp_name).unlink(missing_ok=True)
    return None


def _parse_marker_or_tap_output(output: str, returncode: int, fallback_label: str) -> TestSummary:
    """Parse TAP (`ok`/`not ok`), `PASS:`/`FAIL:` markers, Go JSON, or process exit status."""
    passing: list[str] = []
    failing: list[str] = []
    skipped = 0

    for line in output.splitlines():
        stripped = line.strip()
        # Go test -json
        if stripped.startswith("{") and '"Action"' in stripped:
            try:
                ev = json.loads(stripped)
                tname = ev.get("Test")
                act = ev.get("Action")
                if tname and act == "pass":
                    passing.append(str(tname))
                elif tname and act == "fail":
                    failing.append(str(tname))
                elif tname and act == "skip":
                    skipped += 1
                continue
            except json.JSONDecodeError:
                pass

        # Explicit PASS: / FAIL: protocol used by C / C++ / Java / Ruby / PHP feature harnesses
        m_pass = re.match(r"^PASS:\s*(.+)$", stripped)
        if m_pass:
            passing.append(m_pass.group(1).strip())
            continue
        m_fail = re.match(r"^FAIL:\s*([^\-]+?)(?:\s+-.*)?$", stripped)
        if m_fail:
            failing.append(m_fail.group(1).strip())
            continue

        # Node --test TAP output: "ok 1 - my test" / "not ok 2 - failing test"
        m_tap_ok = re.match(r"^ok\s+\d+\s+-\s+(.+)$", stripped)
        if m_tap_ok and stripped.startswith("ok ") is not False:
            name = m_tap_ok.group(1).strip()
            if "# SKIP" in name or "# TODO" in name:
                skipped += 1
            else:
                passing.append(name)
            continue
        m_tap_fail = re.match(r"^not ok\s+\d+\s+-\s+(.+)$", stripped)
        if m_tap_fail:
            failing.append(m_tap_fail.group(1).strip())
            continue

        # Node --test spec output: "✔ test name (1.2ms)" / "✖ test name (2.3ms)"
        m_spec_ok = re.match(r"^[✔✓]\s+(.+?)(?:\s+\([0-9.]+m?s\))?$", stripped)
        if m_spec_ok:
            passing.append(m_spec_ok.group(1).strip())
            continue
        m_spec_fail = re.match(r"^[✖✕]\s+(.+?)(?:\s+\([0-9.]+m?s\))?$", stripped)
        if m_spec_fail:
            failing.append(m_spec_fail.group(1).strip())
            continue

    # Deduplicate preserving order
    passing = list(dict.fromkeys(passing))
    failing = list(dict.fromkeys(failing))

    if passing or failing:
        # If process crashed or exited non-zero despite some passing lines without FAIL marker, record error
        errors = 1 if (returncode != 0 and not failing) else 0
        total = len(passing) + len(failing) + skipped
        return TestSummary(
            total=total,
            passed=len(passing),
            failed=len(failing),
            errors=errors,
            skipped=skipped,
            returncode=returncode,
            output=output,
            failing_nodeids=failing,
            passing_nodeids=passing,
        )

    # Fallback when no structured per-test lines matched
    if returncode == 0:
        return TestSummary(
            total=1,
            passed=1,
            failed=0,
            errors=0,
            skipped=0,
            returncode=0,
            output=output,
            passing_nodeids=[fallback_label],
        )
    return TestSummary(
        total=1,
        passed=0,
        failed=1,
        errors=0,
        skipped=0,
        returncode=returncode,
        output=output,
        failing_nodeids=[fallback_label],
    )


def _find_source_files_without_main(worktree: Path, extensions: tuple[str, ...], exclude_rel: str) -> list[str]:
    """Return relative C/C++ source files excluding test dirs and files defining ``main(``."""
    srcs: list[str] = []
    for p in sorted(worktree.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in extensions:
            continue
        rel = p.relative_to(worktree).as_posix()
        if rel == exclude_rel:
            continue
        parts = set(p.relative_to(worktree).parts[:-1])
        if parts & (IGNORED_REPO_DIRS | {"tests", "test"}):
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        if re.search(r"\b(?:int|void)\s+main\s*\(", text):
            continue
        srcs.append(rel)
    return srcs


def _docker_fallback_run(
    worktree: Path,
    image: str,
    shell_cmd: str,
    *,
    timeout_sec: int,
    network_disabled: bool = False,
) -> subprocess.CompletedProcess[str]:
    docker_bin = shutil.which("docker")
    if not docker_bin and os.name == "nt":
        win_docker = Path(r"C:\Program Files\Docker\Docker\resources\bin\docker.exe")
        if win_docker.is_file():
            docker_bin = str(win_docker)
    if not docker_bin:
        raise RuntimeError(f"Required runtime not found locally and Docker is unavailable to run {image}.")
    cmd = [docker_bin, "run", "--rm"]
    if network_disabled:
        cmd.extend(["--network", "none"])
    cmd.extend(["-v", f"{worktree.resolve()}:/app", "-w", "/app", image, "sh", "-lc", shell_cmd])
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_sec,
    )


def _resolve_host_exe(cmd_name: str) -> str | None:
    """Resolve executable on PATH, preferring .cmd/.exe over .ps1 on Windows."""
    if os.name == "nt":
        for suffix in (".exe", ".cmd", ".bat"):
            cand = shutil.which(f"{cmd_name}{suffix}") if not cmd_name.lower().endswith(suffix) else shutil.which(cmd_name)
            if cand and not cand.lower().endswith(".ps1"):
                return cand
    found = shutil.which(cmd_name)
    if found and found.lower().endswith(".ps1"):
        return None
    return found


def prepare_repo_dependencies(repo_path: Path, env_spec: EnvironmentSpec) -> None:
    """Pre-install cached repo dependencies (e.g. node_modules) once before isolated verification."""
    pkg_json = repo_path / "package.json"
    if pkg_json.is_file() and not (repo_path / "node_modules").exists():
        try:
            pkg = json.loads(pkg_json.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pkg = {}
        has_npm_deps = bool(pkg.get("dependencies") or pkg.get("devDependencies"))
        if has_npm_deps:
            npm_bin = _resolve_host_exe("npm")
            if npm_bin:
                print(f"    [Deps] Installing npm packages in {repo_path.name}...", flush=True)
                subprocess.run(
                    [npm_bin, "install", "--no-audit", "--no-fund"],
                    cwd=str(repo_path),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=300,
                )
    if env_spec.language == "go" and (repo_path / "go.mod").is_file():
        go_bin = _resolve_host_exe("go")
        if go_bin:
            subprocess.run([go_bin, "mod", "download"], cwd=str(repo_path), capture_output=True, timeout=180)
    if env_spec.language == "rust" and (repo_path / "Cargo.toml").is_file():
        cargo_bin = _resolve_host_exe("cargo")
        if cargo_bin:
            subprocess.run([cargo_bin, "fetch"], cwd=str(repo_path), capture_output=True, timeout=180)


def _run_shell_or_docker(
    worktree: Path,
    cmd_args: list[str],
    *,
    docker_image: str,
    timeout_sec: int,
    shell_fallback: str | None = None,
) -> subprocess.CompletedProcess[str]:
    exe = _resolve_host_exe(cmd_args[0])
    if exe:
        actual = [exe, *cmd_args[1:]]
        return subprocess.run(
            actual,
            cwd=str(worktree),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
        )
    fallback_cmd = shell_fallback or " ".join(cmd_args)
    return _docker_fallback_run(worktree, docker_image, fallback_cmd, timeout_sec=timeout_sec, network_disabled=False)


def run_polyglot_feature_tests(
    worktree: Path,
    feature_test_rel: str,
    env_spec: EnvironmentSpec,
    *,
    timeout_sec: int = 300,
) -> TestSummary:
    """Compile (if compiled language) and run the generated feature test file cleanly."""
    lang = env_spec.language
    profile = get_language_profile(lang)

    if lang in {"javascript", "typescript", "web"}:
        proc = _run_shell_or_docker(
            worktree,
            ["node", "--test", "--test-reporter=tap", feature_test_rel],
            docker_image=env_spec.docker_base_image or profile.docker_base_image,
            timeout_sec=timeout_sec,
        )
        out = (proc.stdout + "\n" + proc.stderr).strip()
        return _parse_marker_or_tap_output(out, proc.returncode, feature_test_rel)

    if lang == "c":
        srcs = _find_source_files_without_main(worktree, (".c",), feature_test_rel)
        out_bin = "_feature_test.exe" if os.name == "nt" and shutil.which("gcc") else "./_feature_test_bin"
        bin_path = worktree / "_feature_test_bin"
        comp_args = ["gcc", "-I.", "-Isrc", "-Iinclude", feature_test_rel, *srcs, "-lm", "-o", str(bin_path.name)]
        comp = _run_shell_or_docker(
            worktree,
            comp_args,
            docker_image=env_spec.docker_base_image or profile.docker_base_image,
            timeout_sec=timeout_sec,
        )
        if comp.returncode != 0:
            return TestSummary(0, 0, 1, 1, 0, comp.returncode, (comp.stdout + "\n" + comp.stderr).strip())
        if shutil.which("gcc"):
            run_p = subprocess.run([str(worktree / bin_path.name)], cwd=str(worktree), capture_output=True, text=True, timeout=timeout_sec)
        else:
            run_p = _docker_fallback_run(worktree, env_spec.docker_base_image, "./_feature_test_bin", timeout_sec=timeout_sec, network_disabled=True)
        (worktree / "_feature_test_bin").unlink(missing_ok=True)
        (worktree / out_bin).unlink(missing_ok=True)
        return _parse_marker_or_tap_output((run_p.stdout + "\n" + run_p.stderr).strip(), run_p.returncode, feature_test_rel)

    if lang == "cpp":
        srcs = _find_source_files_without_main(worktree, (".cpp", ".cc", ".cxx"), feature_test_rel)
        comp_args = ["g++", "-std=c++17", "-I.", "-Isrc", "-Iinclude", feature_test_rel, *srcs, "-o", "_feature_test_bin"]
        comp = _run_shell_or_docker(
            worktree,
            comp_args,
            docker_image=env_spec.docker_base_image or profile.docker_base_image,
            timeout_sec=timeout_sec,
        )
        if comp.returncode != 0:
            return TestSummary(0, 0, 1, 1, 0, comp.returncode, (comp.stdout + "\n" + comp.stderr).strip())
        if shutil.which("g++"):
            run_p = subprocess.run([str(worktree / "_feature_test_bin")], cwd=str(worktree), capture_output=True, text=True, timeout=timeout_sec)
        else:
            run_p = _docker_fallback_run(worktree, env_spec.docker_base_image, "./_feature_test_bin", timeout_sec=timeout_sec, network_disabled=True)
        (worktree / "_feature_test_bin").unlink(missing_ok=True)
        (worktree / "_feature_test_bin.exe").unlink(missing_ok=True)
        return _parse_marker_or_tap_output((run_p.stdout + "\n" + run_p.stderr).strip(), run_p.returncode, feature_test_rel)

    if lang == "java":
        cls_dir = worktree / "_feature_classes"
        cls_dir.mkdir(exist_ok=True)
        java_files = sorted(
            p.relative_to(worktree).as_posix()
            for p in worktree.rglob("*.java")
            if p.relative_to(worktree).as_posix() != feature_test_rel
            and not (set(p.relative_to(worktree).parts) & (IGNORED_REPO_DIRS | {"tests", "test"}))
        )
        comp = _run_shell_or_docker(
            worktree,
            ["javac", "-d", "_feature_classes", *java_files, feature_test_rel],
            docker_image=env_spec.docker_base_image or profile.docker_base_image,
            timeout_sec=timeout_sec,
        )
        if comp.returncode != 0:
            return TestSummary(0, 0, 1, 1, 0, comp.returncode, (comp.stdout + "\n" + comp.stderr).strip())
        cls_name = Path(feature_test_rel).stem
        # Detect optional package declaration in generated feature test
        pkg_match = re.search(r"^\s*package\s+([A-Za-z0-9_.]+)\s*;", (worktree / feature_test_rel).read_text(encoding="utf-8", errors="ignore"), flags=re.MULTILINE)
        fqcn = f"{pkg_match.group(1)}.{cls_name}" if pkg_match else cls_name
        run_p = _run_shell_or_docker(
            worktree,
            ["java", "-cp", "_feature_classes", fqcn],
            docker_image=env_spec.docker_base_image or profile.docker_base_image,
            timeout_sec=timeout_sec,
        )
        shutil.rmtree(cls_dir, ignore_errors=True)
        return _parse_marker_or_tap_output((run_p.stdout + "\n" + run_p.stderr).strip(), run_p.returncode, feature_test_rel)

    if lang == "go":
        proc = _run_shell_or_docker(
            worktree,
            ["go", "test", "-json", "-run", "Test", "./..."],
            docker_image=env_spec.docker_base_image or profile.docker_base_image,
            timeout_sec=timeout_sec,
        )
        return _parse_marker_or_tap_output((proc.stdout + "\n" + proc.stderr).strip(), proc.returncode, feature_test_rel)

    if lang == "rust":
        stem = Path(feature_test_rel).stem
        proc = _run_shell_or_docker(
            worktree,
            ["cargo", "test", "--test", stem],
            docker_image=env_spec.docker_base_image or profile.docker_base_image,
            timeout_sec=timeout_sec,
        )
        return _parse_marker_or_tap_output((proc.stdout + "\n" + proc.stderr).strip(), proc.returncode, feature_test_rel)

    # Generic fallback for Ruby / PHP / C#
    cmd_map = {
        "ruby": ["ruby", feature_test_rel],
        "php": ["php", feature_test_rel],
        "csharp": ["dotnet", "test"],
    }
    proc = _run_shell_or_docker(
        worktree,
        cmd_map.get(lang, ["sh", "-c", env_spec.test_runner]),
        docker_image=env_spec.docker_base_image or profile.docker_base_image,
        timeout_sec=timeout_sec,
    )
    return _parse_marker_or_tap_output((proc.stdout + "\n" + proc.stderr).strip(), proc.returncode, feature_test_rel)


def run_polyglot_regression_tests(
    worktree: Path,
    env_spec: EnvironmentSpec,
    *,
    ignore_rel: str | None = None,
    timeout_sec: int = 300,
) -> TestSummary:
    """Run existing baseline/regression test suite for a non-Python repository."""
    lang = env_spec.language
    runner = env_spec.test_runner.strip()

    # If the repository has no pre-existing automated test files (e.g., pure static web project), treat regression as 0-test pass.
    existing = find_existing_test_files(worktree, lang, env_spec.test_paths)
    existing = [f for f in existing if f != ignore_rel]
    if not existing and runner in {"none", "node --test", "gcc", "g++", "javac"}:
        return TestSummary(total=0, passed=0, failed=0, errors=0, skipped=0, returncode=0, output="No pre-existing regression suite found.")

    if lang in {"javascript", "typescript", "web"} and runner.startswith("node --test") and existing:
        proc = _run_shell_or_docker(
            worktree,
            ["node", "--test", "--test-reporter=tap", *existing],
            docker_image=env_spec.docker_base_image,
            timeout_sec=timeout_sec,
        )
        return _parse_marker_or_tap_output((proc.stdout + "\n" + proc.stderr).strip(), proc.returncode, "regression")

    if lang == "go":
        proc = _run_shell_or_docker(
            worktree,
            ["go", "test", "-json", "./..."],
            docker_image=env_spec.docker_base_image,
            timeout_sec=timeout_sec,
        )
        return _parse_marker_or_tap_output((proc.stdout + "\n" + proc.stderr).strip(), proc.returncode, "go test ./...")

    parts = runner.split()
    proc = _run_shell_or_docker(
        worktree,
        parts,
        docker_image=env_spec.docker_base_image,
        timeout_sec=timeout_sec,
    )
    # Check if Maven/Gradle produced JUnit surefire XML
    for xml_cand in sorted(worktree.rglob("TEST-*.xml"))[:20]:
        try:
            root = ET.parse(xml_cand).getroot()
            total = int(root.attrib.get("tests", 0))
            failures = int(root.attrib.get("failures", 0))
            errors = int(root.attrib.get("errors", 0))
            skipped = int(root.attrib.get("skipped", 0))
            if total > 0:
                return TestSummary(
                    total=total,
                    passed=max(0, total - failures - errors - skipped),
                    failed=failures,
                    errors=errors,
                    skipped=skipped,
                    returncode=proc.returncode,
                    output=(proc.stdout + "\n" + proc.stderr).strip(),
                )
        except Exception:
            pass
    return _parse_marker_or_tap_output((proc.stdout + "\n" + proc.stderr).strip(), proc.returncode, runner)


def generate_text_mutants(
    source_text: str,
    target_lines: set[int],
    max_mutants: int,
) -> list[tuple[str, str]]:
    """Create up to ``max_mutants`` single-operator source mutants on changed lines for any language."""
    lines = source_text.splitlines(keepends=True)
    mutants: list[tuple[str, str]] = []
    replacements: list[tuple[str, str, str]] = [
        ("===", "!==", "Invert strict equality `===` -> `!==`"),
        ("!==", "===", "Invert strict inequality `!==` -> `===`"),
        ("==", "!=", "Invert equality `==` -> `!=`"),
        ("!=", "==", "Invert inequality `!=` -> `==`"),
        (">=", "<", "Flip boundary `>=` -> `<`"),
        ("<=", ">", "Flip boundary `<=` -> `>`"),
        ("&&", "||", "Flip logical `&&` -> `||`"),
        ("||", "&&", "Flip logical `||` -> `&&`"),
        ("true", "false", "Flip boolean `true` -> `false`"),
        ("false", "true", "Flip boolean `false` -> `true`"),
        ("return 1", "return 0", "Flip `return 1` -> `return 0`"),
    ]
    for lineno in sorted(target_lines):
        if lineno < 1 or lineno > len(lines):
            continue
        orig_line = lines[lineno - 1]
        for old, new, desc in replacements:
            if old in orig_line:
                mutated_lines = list(lines)
                mutated_lines[lineno - 1] = orig_line.replace(old, new, 1)
                mutants.append((f"{desc} at line {lineno}", "".join(mutated_lines)))
                break
        if len(mutants) >= max_mutants:
            break
    return mutants
