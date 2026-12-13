"""Repo-agnostic GitHub preparation, environment detection, and AST + pytest analysis."""

from __future__ import annotations

import ast
import configparser
import re
import shutil
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from task_factory.config import DEFAULT_MAX_REPO_MB, DEFAULT_PYTHON_VERSION

_GITHUB_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_PY_VER_RE = re.compile(r"(\d+)\.(\d+)")


class UnsupportedRepositoryError(ValueError):
    """Raised when a repository is missing Python/pytest support or violates URL/size limits."""


@dataclass(slots=True)
class PreparedRepo:
    """Cloned repository checked out at an exact resolved 40-character SHA."""

    repo_path: Path
    owner: str
    name: str
    repo_slug: str
    repo_url: str
    base_commit: str


@dataclass(slots=True)
class EnvironmentSpec:
    """Detected Python runtime, dependency installation, and pytest configuration."""

    python_version: str
    docker_base_image: str
    install_command: str
    test_runner: str
    test_paths: list[str] = field(default_factory=lambda: ["tests"])
    pythonpath_entries: list[str] = field(default_factory=list)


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
    """Repository metadata, environment spec, AST module map, and baseline test inventory."""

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
    environment: EnvironmentSpec = field(
        default_factory=lambda: EnvironmentSpec(
            python_version=DEFAULT_PYTHON_VERSION,
            docker_base_image=f"python:{DEFAULT_PYTHON_VERSION}-slim",
            install_command="pip install --no-cache-dir -e .",
            test_runner="pytest",
        )
    )
    allowed_failures: list[str] = field(default_factory=list)

    @property
    def repo_name(self) -> str:
        if self.repo_slug and "/" in self.repo_slug:
            return self.repo_slug.rsplit("/", 1)[-1]
        return self.repo_path.name

    def to_prompt_context(self) -> str:
        """Format a compact, information-dense repository overview for LLM planning."""
        lines = [
            f"Repository: {self.repo_slug} ({self.repo_url})",
            f"Package: {self.package_name} v{self.package_version} (requires-python {self.requires_python})",
            f"Base commit: {self.base_commit}",
            f"License: {self.license_name}",
            f"Source root: {self.source_root}",
            f"Python: {self.environment.python_version} | Install: {self.environment.install_command}",
            f"Baseline collected regression tests: {len(self.collected_tests)} across {len(self.test_files)} files",
            "",
            "Source Modules:",
        ]
        for mod in self.modules[:60]:
            doc_first = mod.docstring.splitlines()[0].strip() if mod.docstring else ""
            lines.append(f"- {mod.rel_path} ({mod.line_count} lines): {doc_first}")
            if mod.classes:
                lines.append(f"  Classes: {', '.join(mod.classes[:12])}")
            if mod.functions:
                lines.append(f"  Functions: {', '.join(mod.functions[:12])}")
        lines.append("")
        lines.append("Existing Test Files:")
        for tf in self.test_files[:80]:
            lines.append(f"- {tf}")
        return "\n".join(lines)


def validate_github_https_url(url: str) -> tuple[str, str, str]:
    """Validate a strict GitHub HTTPS URL and return ``(canonical_url, owner, name)``."""
    raw = url.strip()
    if not raw:
        raise ValueError("Repository URL cannot be empty.")
    parsed = urlparse(raw)
    if parsed.scheme != "https":
        raise ValueError(f"Only https:// GitHub repository URLs are supported (got {raw!r}).")
    if parsed.netloc.lower() != "github.com":
        raise ValueError(f"Only github.com URLs are supported (got {parsed.netloc!r}).")
    if parsed.params or parsed.query or parsed.fragment or parsed.username or parsed.password:
        raise ValueError(f"Repository URL must not contain credentials, query, or fragment: {raw!r}")

    parts = [p for p in parsed.path.strip("/").split("/") if p]
    if len(parts) != 2:
        raise ValueError(
            f"GitHub URL must have the form https://github.com/<owner>/<repo> (got {raw!r})."
        )
    owner, repo = parts
    if repo.endswith(".git"):
        repo = repo[:-4]
    if (
        not owner
        or not repo
        or owner in {".", ".."}
        or repo in {".", ".."}
        or not _GITHUB_SEGMENT_RE.match(owner)
        or not _GITHUB_SEGMENT_RE.match(repo)
    ):
        raise ValueError(f"Invalid GitHub owner or repository name in URL: {raw!r}")

    canonical = f"https://github.com/{owner}/{repo}"
    return canonical, owner, repo


def derive_repo_identity_from_path(repo_path: Path) -> tuple[str, str, str]:
    """Infer ``(repo_slug, repo_url, name)`` from origin remote or directory name."""
    try:
        remote_url = _git_output(repo_path, "config", "--get", "remote.origin.url")
    except subprocess.CalledProcessError:
        remote_url = ""
    if remote_url.startswith("https://github.com/"):
        try:
            canonical, owner, name = validate_github_https_url(remote_url)
            return f"{owner}/{name}", canonical, name
        except ValueError:
            pass
    name = repo_path.resolve().name
    return f"local/{name}", "", name


def _directory_size_mb(path: Path) -> float:
    total_bytes = 0
    for item in path.rglob("*"):
        if item.is_file():
            try:
                total_bytes += item.stat().st_size
            except OSError:
                continue
    return total_bytes / (1024 * 1024)


def _git_output(repo_path: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo_path), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return result.stdout.strip()


def prepare_repo(
    url: str,
    ref: str | None = None,
    *,
    workdir: Path = Path("workdir"),
    max_repo_mb: int = DEFAULT_MAX_REPO_MB,
) -> PreparedRepo:
    """Clone a GitHub HTTPS repo into ``workdir/<owner>__<name>`` and resolve full SHA."""
    canonical_url, owner, name = validate_github_https_url(url)
    workdir_resolved = workdir.resolve()
    workdir_resolved.mkdir(parents=True, exist_ok=True)
    clone_dir = workdir_resolved / f"{owner}__{name}"

    if (clone_dir / ".git").exists():
        subprocess.run(
            ["git", "-C", str(clone_dir), "fetch", "--tags", "origin"],
            check=True,
            capture_output=True,
            text=True,
        )
    else:
        if clone_dir.exists():
            shutil.rmtree(clone_dir)
        subprocess.run(
            ["git", "clone", f"{canonical_url}.git", str(clone_dir)],
            check=True,
            capture_output=True,
            text=True,
        )

    size_mb = _directory_size_mb(clone_dir)
    if size_mb > max_repo_mb:
        raise UnsupportedRepositoryError(
            f"Repository {owner}/{name} is {size_mb:.1f} MB, exceeding max_repo_mb={max_repo_mb} MB."
        )

    if ref:
        clean_ref = ref.strip()
        proc = subprocess.run(
            ["git", "-C", str(clone_dir), "checkout", "--force", clean_ref],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            subprocess.run(
                ["git", "-C", str(clone_dir), "fetch", "origin", clean_ref],
                check=True,
                capture_output=True,
                text=True,
            )
            subprocess.run(
                ["git", "-C", str(clone_dir), "checkout", "--force", "FETCH_HEAD"],
                check=True,
                capture_output=True,
                text=True,
            )

    sha = _git_output(clone_dir, "rev-parse", "HEAD")
    if len(sha) != 40:
        raise ValueError(f"Expected 40-character SHA from git rev-parse HEAD, got {sha!r}")

    return PreparedRepo(
        repo_path=clone_dir,
        owner=owner,
        name=name,
        repo_slug=f"{owner}/{name}",
        repo_url=canonical_url,
        base_commit=sha,
    )


def _pick_python_version(requires_python: str) -> str:
    """Derive a clean major.minor Python Docker version from ``requires-python``."""
    spec = (requires_python or "").strip()
    if not spec:
        return DEFAULT_PYTHON_VERSION
    matches = [(int(maj), int(min_v)) for maj, min_v in _PY_VER_RE.findall(spec)]
    if not matches:
        return DEFAULT_PYTHON_VERSION

    upper_bounds = re.findall(r"<\s*=?\s*(\d+)\.(\d+)", spec)
    upper_pairs = [(int(a), int(b)) for a, b in upper_bounds]
    lower_bounds = re.findall(r">=\s*(\d+)\.(\d+)|~=\s*(\d+)\.(\d+)|==\s*(\d+)\.(\d+)", spec)
    lower_pairs: list[tuple[int, int]] = []
    for grp in lower_bounds:
        nums = [int(x) for x in grp if x]
        if len(nums) == 2:
            lower_pairs.append((nums[0], nums[1]))

    candidate_maj, candidate_min = (3, 12)
    if lower_pairs:
        candidate_maj, candidate_min = max(lower_pairs)
        if (candidate_maj, candidate_min) < (3, 11):
            candidate_maj, candidate_min = (3, 12)
    if upper_pairs:
        cap_maj, cap_min = min(upper_pairs)
        if (candidate_maj, candidate_min) >= (cap_maj, cap_min):
            candidate_maj, candidate_min = cap_maj, max(8, cap_min - 1)
    return f"{candidate_maj}.{candidate_min}"


def _read_setup_cfg(repo_path: Path) -> configparser.ConfigParser:
    cfg = configparser.ConfigParser()
    path = repo_path / "setup.cfg"
    if path.is_file():
        try:
            cfg.read(path, encoding="utf-8")
        except configparser.Error:
            pass
    return cfg


def _has_pytest_signals(repo_path: Path, pyproject: dict, setup_cfg: configparser.ConfigParser) -> bool:
    if "pytest" in pyproject.get("tool", {}):
        return True
    if (repo_path / "pytest.ini").is_file():
        return True
    if setup_cfg.has_section("tool:pytest") or setup_cfg.has_section("pytest"):
        return True
    tox_ini = repo_path / "tox.ini"
    if tox_ini.is_file() and "pytest" in tox_ini.read_text(encoding="utf-8", errors="ignore"):
        return True
    tests_dir = repo_path / "tests"
    if tests_dir.is_dir() and any(tests_dir.rglob("test_*.py")):
        return True
    if any(repo_path.glob("test_*.py")):
        return True
    return False


def detect_environment(repo_path: Path) -> EnvironmentSpec:
    """Detect Python version, install command, and pytest runner; fail early if unsupported."""
    repo_path = repo_path.resolve()
    py_files = [
        p for p in repo_path.rglob("*.py")
        if ".git" not in p.parts and ".venv" not in p.parts
    ]
    if not py_files:
        raise UnsupportedRepositoryError(
            f"Repository {repo_path.name} has no Python source files; only Python/pytest repos are supported."
        )

    pyproject_path = repo_path / "pyproject.toml"
    pyproject = (
        tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        if pyproject_path.is_file()
        else {}
    )
    setup_cfg = _read_setup_cfg(repo_path)

    if not _has_pytest_signals(repo_path, pyproject, setup_cfg):
        raise UnsupportedRepositoryError(
            f"Repository {repo_path.name} does not appear to use pytest (no pytest config or test_*.py suite found)."
        )

    project_meta = pyproject.get("project", {})
    requires_python = str(project_meta.get("requires-python", ""))
    if not requires_python and setup_cfg.has_option("options", "python_requires"):
        requires_python = setup_cfg.get("options", "python_requires")
    python_version = _pick_python_version(requires_python)

    # Determine install command cleanly from project metadata/files
    install_parts: list[str] = []
    opt_deps = project_meta.get("optional-dependencies", {})
    cfg_extras = setup_cfg.sections() if setup_cfg else []
    has_package_build = (
        pyproject_path.is_file()
        or (repo_path / "setup.py").is_file()
        or (repo_path / "setup.cfg").is_file()
    )
    if has_package_build:
        test_extra = None
        for candidate in ("test", "tests", "testing", "dev"):
            if candidate in opt_deps or f"options.extras_require" in cfg_extras:
                if candidate in opt_deps:
                    test_extra = candidate
                    break
        if test_extra:
            install_parts.append(f'pip install --no-cache-dir -e ".[{test_extra}]"')
        else:
            install_parts.append("pip install --no-cache-dir -e .")

    req_files = [
        name
        for name in ("requirements.txt", "requirements-dev.txt", "requirements-test.txt")
        if (repo_path / name).is_file()
    ]
    for rf in req_files[:2]:
        install_parts.append(f"pip install --no-cache-dir -r {rf}")

    if not install_parts:
        install_cmd = "pip install --no-cache-dir pytest"
    else:
        install_cmd = " && ".join(install_parts) + " && pip install --no-cache-dir pytest"

    # Extract pytest testpaths / pythonpath if configured
    pytest_cfg = pyproject.get("tool", {}).get("pytest", {}).get("ini_options", {})
    raw_testpaths = pytest_cfg.get("testpaths")
    test_paths: list[str]
    if isinstance(raw_testpaths, list) and raw_testpaths:
        test_paths = [str(x) for x in raw_testpaths if (repo_path / str(x)).exists()] or ["tests"]
    elif (repo_path / "tests").is_dir():
        test_paths = ["tests"]
    elif (repo_path / "test").is_dir():
        test_paths = ["test"]
    else:
        test_paths = ["."]

    raw_pythonpath = pytest_cfg.get("pythonpath")
    pythonpath_entries: list[str] = []
    if isinstance(raw_pythonpath, list):
        pythonpath_entries = [str(x) for x in raw_pythonpath]
    elif (repo_path / "src").is_dir():
        pythonpath_entries = ["src"]

    return EnvironmentSpec(
        python_version=python_version,
        docker_base_image=f"python:{python_version}-slim",
        install_command=install_cmd,
        test_runner="pytest",
        test_paths=test_paths,
        pythonpath_entries=pythonpath_entries,
    )


def _summarize_python_file(path: Path, repo_path: Path) -> ModuleSummary:
    text = path.read_text(encoding="utf-8", errors="replace")
    try:
        tree = ast.parse(text, filename=str(path))
    except SyntaxError:
        return ModuleSummary(
            rel_path=path.relative_to(repo_path).as_posix(),
            line_count=len(text.splitlines()),
            docstring="",
        )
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


def _collect_pytest_nodeids(
    repo_path: Path,
    python_exe: Path,
    env_spec: EnvironmentSpec,
) -> list[str]:
    import os

    env = os.environ.copy()
    py_paths = [str((repo_path / p).resolve()) for p in env_spec.pythonpath_entries] or [
        str((repo_path / "src").resolve()) if (repo_path / "src").is_dir() else str(repo_path.resolve())
    ]
    env["PYTHONPATH"] = os.pathsep.join(py_paths)
    cmd = [str(python_exe), "-m", "pytest", "--collect-only", "-q", *env_spec.test_paths]
    result = subprocess.run(
        cmd,
        cwd=str(repo_path),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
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
    repo_slug: str | None = None,
    repo_url: str | None = None,
    default_license: str = "UNKNOWN",
    python_exe: Path | None = None,
    max_repo_mb: int = DEFAULT_MAX_REPO_MB,
) -> RepoAnalysis:
    """Analyze a clean local git repository and collect its environment, AST, & test inventory."""
    repo_path = repo_path.resolve()
    if not (repo_path / ".git").exists():
        raise FileNotFoundError(f"Not a git repository: {repo_path}")

    size_mb = _directory_size_mb(repo_path)
    if size_mb > max_repo_mb:
        raise UnsupportedRepositoryError(
            f"Repository {repo_path.name} is {size_mb:.1f} MB, exceeding max_repo_mb={max_repo_mb} MB."
        )

    env_spec = detect_environment(repo_path)

    resolved_commit = base_commit or _git_output(repo_path, "rev-parse", "HEAD")
    if len(resolved_commit) != 40:
        resolved_commit = _git_output(repo_path, "rev-parse", resolved_commit)

    inferred_slug, inferred_url, inferred_name = derive_repo_identity_from_path(repo_path)
    final_slug = repo_slug or inferred_slug
    final_url = repo_url if repo_url is not None else inferred_url

    pyproject_path = repo_path / "pyproject.toml"
    pyproject = (
        tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        if pyproject_path.is_file()
        else {}
    )
    project_meta = pyproject.get("project", {})
    package_name = str(project_meta.get("name", inferred_name))
    package_version = str(project_meta.get("version", "0.0.0"))
    requires_python = str(project_meta.get("requires-python", f">={env_spec.python_version}"))
    license_field = project_meta.get("license", default_license)
    license_name = (
        license_field.get("text", default_license)
        if isinstance(license_field, dict)
        else str(license_field)
    )

    src_candidate = repo_path / "src"
    source_root = "src" if src_candidate.is_dir() else "."
    py_root = src_candidate if src_candidate.is_dir() else repo_path

    ignored_parts = {"tests", "test", ".git", ".venv", "venv", "build", "dist", "__pycache__"}
    modules = [
        _summarize_python_file(py_file, repo_path)
        for py_file in sorted(py_root.rglob("*.py"))
        if not (ignored_parts & set(py_file.relative_to(repo_path).parts))
    ]

    test_files: list[str] = []
    for tp in env_spec.test_paths:
        tdir = repo_path / tp
        if tdir.is_dir():
            test_files.extend(
                p.relative_to(repo_path).as_posix()
                for p in sorted(tdir.rglob("test_*.py"))
            )
    test_files = sorted(set(test_files))

    py_bin = python_exe or Path(sys.executable)
    collected_tests = _collect_pytest_nodeids(repo_path, py_bin, env_spec)

    return RepoAnalysis(
        repo_path=repo_path,
        base_commit=resolved_commit,
        repo_slug=final_slug,
        repo_url=final_url,
        license_name=license_name,
        package_name=package_name,
        package_version=package_version,
        requires_python=requires_python,
        source_root=source_root,
        modules=modules,
        test_files=test_files,
        collected_tests=collected_tests,
        environment=env_spec,
    )
