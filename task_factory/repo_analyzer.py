"""Repo-agnostic GitHub preparation, environment detection, and AST + pytest analysis."""

from __future__ import annotations

import ast
import configparser
import json
import re
import shutil
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from task_factory.config import DEFAULT_MAX_REPO_MB, DEFAULT_PYTHON_VERSION
from task_factory.languages import (
    ALL_CODE_EXTENSIONS,
    IGNORED_REPO_DIRS,
    detect_primary_language,
    find_existing_test_files,
    get_language_profile,
    summarize_source_file,
)

_GITHUB_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_PY_VER_RE = re.compile(r"(\d+)\.(\d+)")


class UnsupportedRepositoryError(ValueError):
    """Raised when a repository contains no recognized code/build files or violates URL/size limits."""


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
    """Detected language runtime, dependency installation, and test configuration."""

    python_version: str
    docker_base_image: str
    install_command: str
    test_runner: str
    test_paths: list[str] = field(default_factory=lambda: ["tests"])
    pythonpath_entries: list[str] = field(default_factory=list)
    language: str = "python"
    feature_test_ext: str = ".py"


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
            f"Package: {self.package_name} v{self.package_version} (language={self.environment.language})",
            f"Base commit: {self.base_commit}",
            f"License: {self.license_name}",
            f"Source root: {self.source_root}",
            f"Runtime/Docker: {self.environment.docker_base_image} | Install: {self.environment.install_command} | Test runner: {self.environment.test_runner}",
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
        ["git", "-c", "safe.directory=*", "-C", str(repo_path), *args],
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

    try:
        if (clone_dir / ".git").exists():
            subprocess.run(
                ["git", "-c", "safe.directory=*", "-C", str(clone_dir), "fetch", "--tags", "origin"],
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
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or str(exc)).strip()
        raise ValueError(
            f"Git clone/fetch failed for {canonical_url}: {detail}. "
            "Check that the repository exists, is public, and GitHub is reachable."
        ) from exc

    size_mb = _directory_size_mb(clone_dir)
    if size_mb > max_repo_mb:
        raise UnsupportedRepositoryError(
            f"Repository {owner}/{name} is {size_mb:.1f} MB, exceeding max_repo_mb={max_repo_mb} MB."
        )

    clean_ref = ref.strip() if ref else ""
    if clean_ref:
        proc = subprocess.run(
            ["git", "-c", "safe.directory=*", "-C", str(clone_dir), "checkout", "--force", clean_ref],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            try:
                subprocess.run(
                    ["git", "-c", "safe.directory=*", "-C", str(clone_dir), "fetch", "origin", clean_ref],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                subprocess.run(
                    ["git", "-c", "safe.directory=*", "-C", str(clone_dir), "checkout", "--force", "FETCH_HEAD"],
                    check=True,
                    capture_output=True,
                    text=True,
                )
            except subprocess.CalledProcessError as exc:
                detail = (exc.stderr or exc.stdout or str(exc)).strip()
                raise ValueError(
                    f"Could not find branch, tag, or commit {clean_ref!r} in {canonical_url} ({detail}). "
                    "Clear the Tag/branch/SHA field to use the repository's default branch."
                ) from exc
    else:
        # Reset to remote default branch HEAD when no explicit ref is specified
        head_ref = subprocess.run(
            ["git", "-c", "safe.directory=*", "-C", str(clone_dir), "rev-parse", "--verify", "origin/HEAD"],
            capture_output=True,
            text=True,
        )
        if head_ref.returncode == 0:
            subprocess.run(
                ["git", "-c", "safe.directory=*", "-C", str(clone_dir), "checkout", "--force", "origin/HEAD"],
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


def _detect_polyglot_environment(repo_path: Path, language: str) -> EnvironmentSpec:
    """Build EnvironmentSpec for non-Python repositories (Java, C, C++, JS/TS, Go, Rust, C#, Web, etc.)."""
    profile = get_language_profile(language)
    docker_image = profile.docker_base_image
    install_cmd = profile.default_install_command
    test_runner = profile.default_test_runner
    test_paths = [tp for tp in ("tests", "test", "__tests__", "src/test") if (repo_path / tp).is_dir()] or [
        profile.feature_test_dir
    ]

    if language in {"javascript", "typescript"}:
        pkg_path = repo_path / "package.json"
        if pkg_path.is_file():
            try:
                pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
                scripts = pkg.get("scripts") or {}
                if isinstance(scripts, dict) and scripts.get("test") and "no test specified" not in str(scripts.get("test", "")).lower():
                    test_runner = "npm test"
            except json.JSONDecodeError:
                pass
    elif language == "java":
        if (repo_path / "pom.xml").is_file():
            docker_image = "maven:3.9-eclipse-temurin-21"
            install_cmd = "mvn -B dependency:resolve"
            test_runner = "mvn -B test"
        elif (repo_path / "build.gradle").is_file() or (repo_path / "build.gradle.kts").is_file():
            docker_image = "gradle:8-jdk21"
            install_cmd = "./gradlew classes" if (repo_path / "gradlew").is_file() else "gradle classes"
            test_runner = "./gradlew test" if (repo_path / "gradlew").is_file() else "gradle test"
    elif language in {"c", "cpp"}:
        if (repo_path / "CMakeLists.txt").is_file():
            install_cmd = "apt-get update && apt-get install -y --no-install-recommends cmake && rm -rf /var/lib/apt/lists/*"
            test_runner = "cmake -B build && cmake --build build && ctest --test-dir build --output-on-failure"
        elif (repo_path / "Makefile").is_file():
            makefile_text = (repo_path / "Makefile").read_text(encoding="utf-8", errors="ignore")
            install_cmd = "make"
            test_runner = "make test" if re.search(r"^test\s*:", makefile_text, flags=re.MULTILINE) else profile.default_test_runner
    elif language == "ruby" and (repo_path / "spec").is_dir():
        test_runner = "bundle exec rspec"
        test_paths = ["spec"]

    return EnvironmentSpec(
        python_version=DEFAULT_PYTHON_VERSION,
        docker_base_image=docker_image,
        install_command=install_cmd,
        test_runner=test_runner,
        test_paths=test_paths,
        pythonpath_entries=[],
        language=language,
        feature_test_ext=profile.feature_test_ext,
    )


def detect_environment(repo_path: Path) -> EnvironmentSpec:
    """Detect language runtime, build/install command, and test runner; fail early if no code is present."""
    repo_path = repo_path.resolve()
    language = detect_primary_language(repo_path)
    if not language:
        raise UnsupportedRepositoryError(
            f"Repository {repo_path.name} contains no recognized source files across supported languages."
        )

    if language != "python":
        return _detect_polyglot_environment(repo_path, language)

    pyproject_path = repo_path / "pyproject.toml"
    pyproject = (
        tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        if pyproject_path.is_file()
        else {}
    )
    setup_cfg = _read_setup_cfg(repo_path)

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
            if candidate in opt_deps or "options.extras_require" in cfg_extras:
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
    test_paths_py: list[str]
    if isinstance(raw_testpaths, list) and raw_testpaths:
        test_paths_py = [str(x) for x in raw_testpaths if (repo_path / str(x)).exists()] or ["tests"]
    elif (repo_path / "tests").is_dir():
        test_paths_py = ["tests"]
    elif (repo_path / "test").is_dir():
        test_paths_py = ["test"]
    else:
        test_paths_py = ["."]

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
        test_paths=test_paths_py,
        pythonpath_entries=pythonpath_entries,
        language="python",
        feature_test_ext=".py",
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

    if env_spec.language == "python":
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

        ignored_parts = IGNORED_REPO_DIRS | {"tests", "test"}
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
        collected_tests = _collect_pytest_nodeids(repo_path, py_bin, env_spec) if test_files else []
    else:
        package_name = inferred_name
        package_version = "0.0.0"
        requires_python = env_spec.language
        license_name = default_license
        pkg_json = repo_path / "package.json"
        if pkg_json.is_file():
            try:
                pj = json.loads(pkg_json.read_text(encoding="utf-8"))
                package_name = str(pj.get("name", package_name))
                package_version = str(pj.get("version", package_version))
                if pj.get("license"):
                    license_name = str(pj["license"])
            except json.JSONDecodeError:
                pass
        source_root = "src" if (repo_path / "src").is_dir() else "."
        test_files = find_existing_test_files(repo_path, env_spec.language, env_spec.test_paths)
        test_set = set(test_files)
        ignored_non_test = IGNORED_REPO_DIRS | {"tests", "test", "__tests__"}
        profile = get_language_profile(env_spec.language)
        allowed_exts = set(profile.source_extensions) | ALL_CODE_EXTENSIONS
        modules = []
        for fpath in sorted(repo_path.rglob("*")):
            if not fpath.is_file() or fpath.suffix.lower() not in allowed_exts:
                continue
            rel_parts = set(fpath.relative_to(repo_path).parts)
            if rel_parts & ignored_non_test:
                continue
            rel_posix = fpath.relative_to(repo_path).as_posix()
            if rel_posix in test_set:
                continue
            modules.append(summarize_source_file(fpath, repo_path, env_spec.language))
            if len(modules) >= 120:
                break
        collected_tests = list(test_files)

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
