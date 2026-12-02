# Technical Explanation — Track 1: Coding Task Factory

## 1. Architecture & Pipeline Design

The pipeline is engineered as a closed-loop, multi-stage automated factory (`task_factory/`) that converts a clean Git repository at a verified baseline commit into self-contained **Harbor v0.25.x** benchmark packages:

```text
Repo (pallets/click @ 8.5.1)
   │
   ▼
[1. RepoAnalyzer] ──► AST module map, __init__.py exports, 2459 pytest nodeids
   │
   ▼
[2. Planner (Gemini)] ──► 5 distinct cross-subsystem feature specs (no bug fixes)
   │
   ▼
[3. Synthesizer (Gemini)] ──► instruction.md + exact FileEdits + pytest feature suite
   │
   ▼
[4. Isolated Verifier & Auto-Repair Loop]
   ├─► Syntax & test collection check (>= 3 pytest functions)
   ├─► NOP check on unmodified base_commit (0 feature passes required -> reward = 0.0)
   ├─► Apply FileEdits -> export canonical git diff -> git apply --check
   ├─► Oracle check (100% feature tests pass + full 2,350+ click regression suite passes -> reward = 1.0)
   ├─► Auto-Repair (up to N attempts feeding exact tracebacks / unexpected-pass nodeids to Gemini)
   ├─► Replacement Planner (if a candidate exhausts repairs, plans a fresh non-overlapping task)
   └─► AST Mutation Testing (single-operator AST mutants on changed lines to verify test strength)
   │
   ▼
[5. Harbor v0.25.x Packager & Reporter] ──► Task.is_valid_dir + harbor lint + validation_report.{json,md}
```

---

## 2. Key Design Decisions & Assumptions

1. **Search-and-Replace `FileEdit` + Canonical `git diff` Export (`synthesizer.py` / `verifier.py`):**
   LLMs frequently miscalculate line offsets and hunk lengths when asked to emit raw unified diffs directly. Instead, our synthesizer emits structured `FileEdit(path, search, replace)` objects verified against exact verbatim target file contents, applies them inside an isolated `git` checkout at `base_commit`, and exports the patch via `git diff` (followed by `git apply --check`). This guarantees syntactically valid patches.

2. **Top-Level Export Grounding (`__init__.py`):**
   During initial pipeline runs, generated tests occasionally referenced internal classes via top-level package imports (e.g., `click.IntParamType` instead of `click.types.IntParamType`). Including `src/click/__init__.py` in every synthesis prompt prevents import hallucinations and lowers repair cycles.

3. **Strict `nop == 0.0` Gate with Exact Unexpected-Pass Nodeid Feedback:**
   Under the Harbor reward formula, any feature test that already passes on the unmodified baseline causes a non-zero `nop` reward (`> 0.0`). The verifier executes `nop` feature tests with JUnit XML parsing and reports the exact `passing_nodeids` back to the repair prompt when `nop_feature.passed > 0`.

4. **AST Mutation Testing (`verifier.py`):**
   To validate that generated feature tests genuinely detect broken implementations, `run_mutation_testing()` parses the modified Python files, locates AST nodes overlapping the diff's added lines (`If`, `IfExp`, `Compare`, boolean `Constant`, `Return`), injects single-operator faults, and measures the mutant kill rate against the feature test suite.

5. **Harbor `v0.25.x` Shared-Container Verification for Coding Tasks:**
   Harbor's `OracleAgent` runs `/solution/solve.sh` inside the main task container (`/app`), while `Evaluator` runs `/tests/test.sh`. Using Harbor's shared verifier mode ensures `/tests/run_eval.py` evaluates the exact code modified by `nop`, `oracle`, or an evaluated AI agent, while preserving `solution/solution.patch`, `tests/fail_to_pass.json`, and `tests/pass_to_pass.json`.

6. **Quota & Outage Resilience (`llm.py` / `cli.py`):**
   `GeminiClient` enforces strict Pydantic JSON schemas via `response_schema`, maintains per-model cooldowns on `400`/`404`/`429` and transient `503`/`504` responses, and supports `--resume` in `task_factory generate` so previously verified Harbor packages are retained and re-verified rather than regenerated.

---

## 3. Task Variation Strategy

`planner.py` enforces **cross-subsystem diversity** both in prompts and programmatically:
* **Subsystem Isolation:** Each planned task must target a distinct subsystem (`formatting`, `types`, `testing`, `termui`, `shell_completion`, `core`, `parser`, `decorators`) with no duplicate slugs or subsystems.
* **Anti-Bugfix Filter:** Rejects proposals containing bug-fix framing and requires a `novelty_rationale` explaining how the capability extends the API without duplicating upstream functionality.
* **Dynamic Replacement:** If any planned candidate fails verification after repair attempts (for example, breaking a strict `click` regression invariant like `test_info_dict.py`), the CLI excludes its slug and subsystem and plans a fresh replacement task.

---

## 4. Reused Components, Models, and Declared Tools

* **Target Repository:** `pallets/click` tag `8.5.1` (commit `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`, `BSD-3-Clause`, `2459` collected tests, `2350` active non-stress passing tests on baseline).
* **Frameworks & Libraries:** `harbor==0.25.0`, `google-genai==3.6.1`, `pytest==9.2.0`, `pydantic==2.14.4`, `python-dotenv==1.2.4`, `rich==15.0.0`.
* **LLM Models (Google Gemini API):** Configured fallback chain `gemini-3.5-flash-lite`, `gemini-3.1-flash-lite`, `gemini-3.7-flash`, `gemini-3.8-flash`, `gemini-3.5-flash`.
* **Development Tools:** Antigravity coding assistant used to scaffold, test, and refine the `task_factory` modules.
