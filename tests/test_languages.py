"""Polyglot support tests across C, C++, Java, JavaScript/TypeScript, Go, Rust, C#, and Web."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from task_factory import cli
from task_factory.config import FactoryConfig
from task_factory.languages import (
    _parse_marker_or_tap_output,
    _resolve_host_exe,
    generate_text_mutants,
)
from task_factory.packager import package_harbor_task
from task_factory.planner import PlannedTask
from task_factory.repo_analyzer import (
    UnsupportedRepositoryError,
    analyze_repository,
    detect_environment,
)
from task_factory.synthesizer import FileEdit, SynthesizedTask
from task_factory.verifier import synthesize_and_verify_task


def _git_commit_all(repo: Path) -> str:
    subprocess.run(["git", "init"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=str(repo), check=True, capture_output=True, text=True
    ).stdout.strip()


class _FakeSynthesizeLLM:
    def __init__(self, payload: SynthesizedTask) -> None:
        self._payload = payload

    def generate_structured(self, **_: Any) -> tuple[SynthesizedTask, str]:
        return self._payload, "gemini-mock"


def test_detect_environment_all_major_languages(tmp_path: Path) -> None:
    """Detects Python, Java, C, C++, JS, TS, Go, Rust, C#, and HTML/Web repositories cleanly."""
    cases = [
        ("c_proj", {"Makefile": "all:\n\tgcc main.c\n", "calc.c": "int add(int a, int b) { return a + b; }\n"}, "c", "gcc:14-bookworm"),
        ("cpp_proj", {"CMakeLists.txt": "project(demo)\n", "math.cpp": "int mul(int a, int b) { return a * b; }\n"}, "cpp", "gcc:14-bookworm"),
        ("java_proj", {"pom.xml": "<project></project>\n", "src/App.java": "public class App { public static int ok() { return 1; } }\n"}, "java", "maven:3.9-eclipse-temurin-21"),
        ("js_proj", {"package.json": '{"name":"x","scripts":{"test":"node --test"}}', "index.js": "export function hi() { return 1; }\n"}, "javascript", "node:22-slim"),
        ("ts_proj", {"package.json": '{"name":"ts"}', "src/index.ts": "export const x: number = 1;\n"}, "typescript", "node:22-slim"),
        ("go_proj", {"go.mod": "module example.com/demo\n", "main.go": "package main\nfunc Add(a int) int { return a }\n"}, "go", "golang:1.23-bookworm"),
        ("rs_proj", {"Cargo.toml": '[package]\nname = "demo"\n', "src/lib.rs": "pub fn add(a: i32) -> i32 { a }\n"}, "rust", "rust:1.82-bookworm"),
        ("cs_proj", {"Demo.csproj": "<Project></Project>\n", "Program.cs": "class Program { static int ok() => 1; }\n"}, "csharp", "mcr.microsoft.com/dotnet/sdk:8.0"),
        ("web_proj", {"index.html": "<html><h1 id='title'>Hi</h1></html>\n", "app.js": "function show() { return 1; }\n", "style.css": "body{}\n"}, "web", "node:22-slim"),
    ]
    for folder, files, expected_lang, expected_img in cases:
        root = tmp_path / folder
        for rel, content in files.items():
            fpath = root / rel
            fpath.parent.mkdir(parents=True, exist_ok=True)
            fpath.write_text(content, encoding="utf-8")
        spec = detect_environment(root)
        assert spec.language == expected_lang
        assert spec.docker_base_image == expected_img

    empty = tmp_path / "no_code"
    empty.mkdir()
    (empty / "NOTES.txt").write_text("just notes", encoding="utf-8")
    with pytest.raises(UnsupportedRepositoryError):
        detect_environment(empty)


def test_cli_prints_clean_error_without_traceback_on_empty_repo(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """CLI exits with code 1 cleanly when repository has no supported source files."""
    repo = tmp_path / "empty_git"
    repo.mkdir()
    (repo / "README.md").write_text("empty\n", encoding="utf-8")
    _git_commit_all(repo)
    rc = cli.main(["analyze", "--repo", str(repo)])
    assert rc == 1
    out = capsys.readouterr().out
    assert "[ERROR]" in out
    assert "Traceback" not in out


@pytest.mark.skipif(shutil.which("gcc") is None, reason="gcc not available")
def test_end_to_end_c_repo_verify_mutate_and_package(tmp_path: Path) -> None:
    """C repository runs nop, oracle, mutation testing, and Harbor packaging cleanly."""
    repo = tmp_path / "c_math"
    repo.mkdir()
    (repo / "math_ops.h").write_text("int add(int a, int b);\nint clamp_nonneg(int v);\n", encoding="utf-8")
    (repo / "math_ops.c").write_text('#include "math_ops.h"\nint add(int a, int b) { return a + b; }\n', encoding="utf-8")
    sha = _git_commit_all(repo)

    analysis = analyze_repository(repo, base_commit=sha, repo_slug="acme/c_math")
    assert analysis.environment.language == "c"
    assert any(m.rel_path == "math_ops.c" for m in analysis.modules)

    planned = PlannedTask(
        task_slug="clamp_nonneg",
        title="Add clamp_nonneg helper",
        subsystem="math",
        difficulty="easy",
        feature_summary="Clamp negative values to zero.",
        behavior_rules=["Returns 0 when v < 0 else v"],
        target_files=["math_ops.c"],
        reference_test_files=[],
        novelty_rationale="New utility function.",
    )
    synth = SynthesizedTask(
        instruction_md="Implement `int clamp_nonneg(int v)` returning 0 if `v < 0`, else `v`.",
        edits=[
            FileEdit(
                path="math_ops.c",
                search='int add(int a, int b) { return a + b; }',
                replace='int add(int a, int b) { return a + b; }\nint clamp_nonneg(int v) { return v < 0 ? 0 : v; }',
            )
        ],
        test_code=(
            '#include <stdio.h>\n#include "math_ops.h"\n'
            'int main(void) {\n'
            '  int fail = 0;\n'
            '  if (clamp_nonneg(-5) == 0) printf("PASS: neg\\n"); else { printf("FAIL: neg\\n"); fail=1; }\n'
            '  if (clamp_nonneg(0) == 0) printf("PASS: zero\\n"); else { printf("FAIL: zero\\n"); fail=1; }\n'
            '  if (clamp_nonneg(7) == 7) printf("PASS: pos\\n"); else { printf("FAIL: pos\\n"); fail=1; }\n'
            '  return fail;\n'
            '}\n'
        ),
    )

    vt = synthesize_and_verify_task(
        _FakeSynthesizeLLM(synth),  # type: ignore[arg-type]
        repo_path=repo,
        base_commit=sha,
        planned=planned,
        baseline_tests=[],
        python_exe=Path("python"),
        env_spec=analysis.environment,
        enable_spec_judge=False,
        enable_blind_solver=False,
    )
    assert vt.nop_reward == 0.0
    assert vt.oracle_reward == 1.0
    assert len(vt.fail_to_pass) == 3

    cfg = FactoryConfig(
        repo_path=repo,
        output_dir=tmp_path / "out",
        base_commit=sha,
        repo_slug="acme/c_math",
        repo_url="https://github.com/acme/c_math",
        language="c",
        docker_base_image="gcc:14-bookworm",
        install_command="gcc --version",
        test_runner="gcc",
        test_paths=["tests"],
    )
    tdir, findings = package_harbor_task(cfg, vt, sha)
    assert findings == []
    assert (tdir / "tests" / "test_feature_clamp_nonneg.c").is_file()
    tcfg = json.loads((tdir / "tests" / "test_config.json").read_text(encoding="utf-8"))
    assert tcfg["language"] == "c"
    assert "FROM gcc:14-bookworm" in (tdir / "environment" / "Dockerfile").read_text(encoding="utf-8")


@pytest.mark.skipif(shutil.which("g++") is None, reason="g++ not available")
def test_end_to_end_cpp_repo_verification(tmp_path: Path) -> None:
    """C++ repository compiles and passes nop/oracle verification cleanly."""
    repo = tmp_path / "cpp_lib"
    repo.mkdir()
    (repo / "calc.hpp").write_text("#pragma once\nint square_val(int x);\nbool is_even(int x);\n", encoding="utf-8")
    (repo / "calc.cpp").write_text('#include "calc.hpp"\nint square_val(int x) { return x * x; }\n', encoding="utf-8")
    sha = _git_commit_all(repo)

    analysis = analyze_repository(repo, base_commit=sha, repo_slug="acme/cpp_lib")
    assert analysis.environment.language == "cpp"

    planned = PlannedTask(
        task_slug="is_even",
        title="Add is_even",
        subsystem="math",
        difficulty="easy",
        feature_summary="Add is_even check.",
        behavior_rules=["Returns true iff x % 2 == 0"],
        target_files=["calc.cpp"],
        reference_test_files=[],
        novelty_rationale="New helper.",
    )
    synth = SynthesizedTask(
        instruction_md="Implement `bool is_even(int x)` returning `x % 2 == 0`.",
        edits=[
            FileEdit(
                path="calc.cpp",
                search='int square_val(int x) { return x * x; }',
                replace='int square_val(int x) { return x * x; }\nbool is_even(int x) { return x % 2 == 0; }',
            )
        ],
        test_code=(
            '#include <iostream>\n#include "calc.hpp"\n'
            'int main() {\n'
            '  int f = 0;\n'
            '  if (is_even(4)) std::cout << "PASS: four\\n"; else { std::cout << "FAIL: four\\n"; f=1; }\n'
            '  if (!is_even(5)) std::cout << "PASS: five\\n"; else { std::cout << "FAIL: five\\n"; f=1; }\n'
            '  if (is_even(0)) std::cout << "PASS: zero\\n"; else { std::cout << "FAIL: zero\\n"; f=1; }\n'
            '  return f;\n'
            '}\n'
        ),
    )
    vt = synthesize_and_verify_task(
        _FakeSynthesizeLLM(synth),  # type: ignore[arg-type]
        repo_path=repo,
        base_commit=sha,
        planned=planned,
        baseline_tests=[],
        python_exe=Path("python"),
        env_spec=analysis.environment,
        enable_spec_judge=False,
        enable_blind_solver=False,
    )
    assert vt.nop_reward == 0.0
    assert vt.oracle_reward == 1.0
    assert vt.mutation.killed_mutants >= 1


@pytest.mark.skipif(shutil.which("javac") is None or shutil.which("java") is None, reason="JDK not available")
def test_end_to_end_java_repo_verification(tmp_path: Path) -> None:
    """Java repository compiles and passes nop/oracle verification cleanly."""
    repo = tmp_path / "java_lib"
    repo.mkdir()
    (repo / "MathUtil.java").write_text("public class MathUtil {\n    public static int dbl(int n) { return n * 2; }\n}\n", encoding="utf-8")
    sha = _git_commit_all(repo)

    analysis = analyze_repository(repo, base_commit=sha, repo_slug="acme/java_lib")
    assert analysis.environment.language == "java"

    planned = PlannedTask(
        task_slug="triple_val",
        title="Add triple static helper",
        subsystem="math",
        difficulty="easy",
        feature_summary="Add triple method.",
        behavior_rules=["MathUtil.triple(n) returns n * 3"],
        target_files=["MathUtil.java"],
        reference_test_files=[],
        novelty_rationale="New helper.",
    )
    synth = SynthesizedTask(
        instruction_md="Add `public static int triple(int n)` returning `n * 3`.",
        edits=[
            FileEdit(
                path="MathUtil.java",
                search="    public static int dbl(int n) { return n * 2; }",
                replace="    public static int dbl(int n) { return n * 2; }\n    public static int triple(int n) { return n * 3; }",
            )
        ],
        test_code=(
            "public class TestFeatureTripleVal {\n"
            "  public static void main(String[] args) {\n"
            "    int fail = 0;\n"
            '    if (MathUtil.triple(3) == 9) System.out.println("PASS: pos"); else { System.out.println("FAIL: pos"); fail = 1; }\n'
            '    if (MathUtil.triple(0) == 0) System.out.println("PASS: zero"); else { System.out.println("FAIL: zero"); fail = 1; }\n'
            '    if (MathUtil.triple(-2) == -6) System.out.println("PASS: neg"); else { System.out.println("FAIL: neg"); fail = 1; }\n'
            "    if (fail != 0) System.exit(1);\n"
            "  }\n"
            "}\n"
        ),
    )
    vt = synthesize_and_verify_task(
        _FakeSynthesizeLLM(synth),  # type: ignore[arg-type]
        repo_path=repo,
        base_commit=sha,
        planned=planned,
        baseline_tests=[],
        python_exe=Path("python"),
        env_spec=analysis.environment,
        enable_spec_judge=False,
        enable_blind_solver=False,
    )
    assert vt.nop_reward == 0.0
    assert vt.oracle_reward == 1.0


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_end_to_end_web_js_repo_verification(tmp_path: Path) -> None:
    """Static HTML/JS/CSS web repository runs node:test verification cleanly."""
    repo = tmp_path / "Air-Aware-AI"
    repo.mkdir()
    (repo / "index.html").write_text("<html><body><div id='aqi-card'>AQI</div></body></html>\n", encoding="utf-8")
    (repo / "air.mjs").write_text("export function category(aqi) { return aqi <= 50 ? 'Good' : 'Moderate'; }\n", encoding="utf-8")
    sha = _git_commit_all(repo)

    analysis = analyze_repository(repo, base_commit=sha, repo_slug="acme/Air-Aware-AI")
    assert analysis.environment.language == "web"

    planned = PlannedTask(
        task_slug="advice_label",
        title="Add health advice helper",
        subsystem="ui",
        difficulty="easy",
        feature_summary="Export advice(aqi) returning guidance string.",
        behavior_rules=["Returns 'Safe' for aqi <= 50 else 'Limit outdoor activity'"],
        target_files=["air.mjs"],
        reference_test_files=[],
        novelty_rationale="New advisory helper.",
    )
    synth = SynthesizedTask(
        instruction_md="Export `advice(aqi)` in `air.mjs`.",
        edits=[
            FileEdit(
                path="air.mjs",
                search="export function category(aqi) { return aqi <= 50 ? 'Good' : 'Moderate'; }",
                replace=(
                    "export function category(aqi) { return aqi <= 50 ? 'Good' : 'Moderate'; }\n"
                    "export function advice(aqi) { return aqi <= 50 ? 'Safe' : 'Limit outdoor activity'; }"
                ),
            )
        ],
        test_code=(
            "import test from 'node:test';\nimport assert from 'node:assert/strict';\n"
            "import { advice } from '../air.mjs';\n"
            "test('safe aqi', () => assert.equal(advice(25), 'Safe'));\n"
            "test('boundary aqi', () => assert.equal(advice(50), 'Safe'));\n"
            "test('high aqi', () => assert.equal(advice(120), 'Limit outdoor activity'));\n"
        ),
    )
    vt = synthesize_and_verify_task(
        _FakeSynthesizeLLM(synth),  # type: ignore[arg-type]
        repo_path=repo,
        base_commit=sha,
        planned=planned,
        baseline_tests=[],
        python_exe=Path("python"),
        env_spec=analysis.environment,
        enable_spec_judge=False,
        enable_blind_solver=False,
    )
    assert vt.nop_reward == 0.0
    assert vt.oracle_reward == 1.0
    assert vt.mutation.killed_mutants >= 1


def test_generate_text_mutants_operators() -> None:
    """Generic operator mutator injects targeted comparison/boolean faults on changed lines."""
    src = "int f(int x) {\n  if (x == 5 && true) {\n    return 1;\n  }\n  return 0;\n}\n"
    muts = generate_text_mutants(src, {2, 3}, max_mutants=2)
    assert len(muts) == 2
    assert "!=" in muts[0][1]


def test_parse_node_spec_output_and_npm_exe() -> None:
    """Node spec reporter check/cross markers yield exact pass/fail counts and names."""
    sample = (
        "✔ first check (1.2ms)\n"
        "✔ second check (0.5ms)\n"
        "✖ broken case (3.1ms)\n"
    )
    summary = _parse_marker_or_tap_output(sample, 1, "npm test")
    assert summary.total == 3
    assert summary.passed == 2
    assert summary.failed == 1
    assert summary.passing_nodeids == ["first check", "second check"]
    assert summary.failing_nodeids == ["broken case"]

    npm_exe = _resolve_host_exe("npm")
    if npm_exe is not None:
        assert not npm_exe.lower().endswith(".ps1")
