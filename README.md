# Coding Task Factory

Turn any public GitHub repository (**Python, Java, C, C++, JavaScript/TypeScript, Go, Rust, C#, Ruby, PHP, or Web**) into verified, self-contained **Harbor v0.25.x** benchmark tasks using Gemini and multi-stage non-circular verification.  
Each task isolates exact commit dependencies in Docker, blocks path escapes, audits spec coverage with a separate judge model, and calibrates difficulty via a blind solver gate.

> ![Coding Task Factory Streamlit UI](docs/walkthrough_demo.mp4)
> *Pre-generated Harbor benchmark tasks work immediately in the Streamlit UI without an API key (see `docs/walkthrough_demo.mp4`).*

---

## 3-Step Quickstart

```bash
# 1. Create virtualenv and install dependencies (Linux / macOS / Windows)
python run.py setup

# 2. Verify Python, git, Docker, network, disk, and optional GEMINI_API_KEY
python run.py doctor

# 3. Launch the interactive Streamlit studio + solution runner (works offline with bundled sample)
python run.py ui
```

Or using `make`:

```bash
make setup && make doctor && make test
make ui
```

Or with Docker Compose:

```bash
docker compose up --build
```

---

## CLI Usage

### Generate tasks for any GitHub repository (Python, Java, C, C++, JS/TS, Go, Rust, Web)

```bash
python -m task_factory generate \
  --repo-url https://github.com/<owner>/<repo> \
  --ref <tag-or-sha> \
  --num-tasks 5 \
  --resume
```

Key CLI options:

| Flag / Command | Purpose |
| :--- | :--- |
| `generate --repo-url URL [--ref REF]` | Clone HTTPS GitHub repo, resolve 40-char `base_commit` SHA, run baseline gate, generate & verify Harbor tasks into `generated_tasks/<owner>__<name>/`. |
| `--resume` / `--clean` | Skip existing tasks when resuming (default) or clean output before generating. |
| `--allow-baseline-failures` | Record pre-existing failing baseline tests into `allowed_failures.json` instead of aborting. |
| `--solver-attempts N` / `--no-blind-solver` / `--no-spec-judge` | Configure non-circular verification gates (`blind_solver` + separate-model `spec_coverage` judge). |
| `analyze --repo-url URL [--ref REF]` | Inspect detected Python version, install command, pytest paths, and AST module map without LLM calls. |
| `validate --tasks-dir PATH [--docker]` | Re-run structural and optional Harbor Docker (`nop` + `oracle`) validation. |
| `doctor [--strict]` | Check Python `>= 3.11`, `GEMINI_API_KEY`, `git`, Docker daemon, GitHub HTTPS connectivity, and disk space. |

> **Migration note (`--repo` deprecation):** Older scripts using `python -m task_factory generate --repo <local-path>` still work with a deprecation warning, but new workflows should pass `--repo-url https://github.com/<owner>/<name> [--ref <tag|sha>]`.

---

## Architecture

1. **`repo_analyzer.py` & `languages.py`** — Validates GitHub HTTPS URLs, clones into `workdir/<owner>__<name>`, pins exact 40-char commit SHA via `git rev-parse`, detects primary language (`python`, `java`, `c`, `cpp`, `javascript`, `typescript`, `go`, `rust`, `csharp`, `ruby`, `php`, `web`), base Docker image, build/install command, and test runner, enforces repo size & suite runtime limits, and runs the baseline gate in an isolated checkout (falling back to Docker containers when a host compiler/runtime isn't installed locally).
2. **`planner.py` & `synthesizer.py`** — Plans distinct feature additions from AST summaries and synthesizes `instruction.md`, verbatim `FileEdit` hunks, and feature tests. Path traversal (`..`, absolute paths, symlink/root escapes) is rejected in both edits and unified diffs.
3. **`verifier.py` & `gates.py`** — Runs isolated worktree verification across 6 quality gates:
   - `nop` (`reward == 0.0` unpatched baseline check)
   - `oracle` (`reward == 1.0` with synthesized patch)
   - `regression` (`pass_to_pass` full test suite minus `allowed_failures`)
   - `ast_mutation` (AST operator/constant/return mutations must kill tests)
   - `spec_coverage & overfit` (separate Gemini judge model traces assertions to `instruction.md` + deterministic overfit heuristics)
   - `blind_solver` (separate solver model attempts `N` patches from `instruction.md` alone; trivial `100%` or unsolvable `0%` tasks are rejected and `difficulty` is measured from pass rate)
4. **`packager.py` & `reporter.py`** — Emits Harbor `v0.25.x` bundles (`task.toml` with `network_mode = "no-network"`, parameterized `environment/Dockerfile`, `solution/solve.sh`, `tests/run_eval.py`) plus per-run `run_manifest.json` and `validation_report.{json,md}`.
5. **Streamlit Studio (`streamlit_app.py`, `app_pages/`)** — Includes a 6-step benchmark factory wizard, a package explorer, a verification proof viewer, and a **Submit your solution** runner where users inspect `instruction.md` alone, download `.zip` bundles, and score patches/branches in clean temporary checkouts.

---

## Project Layout

```text
├── task_factory/         # Core pipeline (analyzer, planner, synthesizer, gates, verifier, packager, doctor)
├── app_pages/            # Streamlit multipage UI (overview, explorer, factory_studio, submit_solution, verification)
├── generated_tasks/      # Sample Harbor v0.25.x outputs (namespaced by <owner>__<repo>)
├── docs/                 # Hackathon pitch decks, submission guide, walkthrough demo video
├── tests/                # Pytest suite (pipeline, non-circular gates, UI AppTests, mocked LLM tests)
├── run.py                # Cross-platform task runner (setup, doctor, test, analyze, generate, validate, ui)
├── Makefile              # Unix convenience targets wrapping run.py
├── run_pipeline.bat      # Thin Windows wrapper forwarding to run.py
└── docker-compose.yml    # Containerized Streamlit UI + dependencies
```

---

## Troubleshooting

- **Missing `GEMINI_API_KEY`:** Run `python run.py doctor`. Add `GEMINI_API_KEY=...` to `.env` in the repository root, or launch `python run.py ui` to explore bundled sample tasks without an API key.
- **Docker daemon unavailable:** `python run.py generate` validates all gates in isolated local `git worktree` / temporary checkouts even without Docker. Start Docker Desktop / `dockerd` only when running `--docker` container checks.
- **Baseline suite fails on upstream repo:** Re-run with `--allow-baseline-failures` to automatically record upstream failures in `allowed_failures.json` and exclude them from `pass_to_pass`.
- **Lint & type checks fail locally:** Run `ruff check .`, `mypy task_factory tests`, and `pytest tests/ -v`.
