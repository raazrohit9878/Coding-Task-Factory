# Track 1: Coding Task Factory (`pallets/click` + Harbor `v0.25.x`)

An automated, self-verifying **Coding Task Factory** pipeline built for **Track 1** of the Innodata AI Hackathon. Given a local Git repository at a verified baseline commit, it analyzes the AST and test suite, plans 5 substantively different feature-development tasks across distinct subsystems, synthesizes specifications + reference patches + pytest suites using the Google Gemini API, enforces `nop`/`oracle`/regression/AST-mutation gates in isolated checkouts, and packages Harbor `v0.25.x` task directories.

---

## Project Structure

```text
task_factory/
  __init__.py
  __main__.py          # Entry point: python -m task_factory
  cli.py               # Subcommands: analyze, generate, validate
  config.py            # FactoryConfig & Gemini model fallback chain
  llm.py               # Structured-output Gemini client with cooldown & retries
  repo_analyzer.py     # AST + Git + pytest baseline analyzer
  planner.py           # Cross-subsystem feature planner & diversity validator
  synthesizer.py       # Generates instruction.md, FileEdits, and pytest feature suite
  verifier.py          # Isolated checkout verifier: nop, git apply, oracle, regression, AST mutation
  packager.py          # Emits Harbor v0.25.x task directories + runs Harbor lint
  reporter.py          # Generates validation_report.json & VALIDATION_REPORT.md
tests/
  test_task_factory.py # Unit tests for planner, edits, AST mutator, reward math, Harbor packager
pyproject.toml
TECHNICAL_EXPLANATION.md
```

---

## Setup

1. **Create and activate virtual environment (Python 3.11+):**

   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install --upgrade pip
   .\.venv\Scripts\python.exe -m pip install "harbor==0.25.*" google-genai pytest python-dotenv pydantic rich
   ```

2. **Configure API Key:**
   Create a `.env` file in the repository root:

   ```env
   GEMINI_API_KEY=your_gemini_api_key_here
   ```

3. **Clone and verify starter repository (`pallets/click` at tag `8.5.1`):**

   ```powershell
   git clone https://github.com/pallets/click.git repos/click
   git -C repos/click checkout 8.5.1
   .\.venv\Scripts\python.exe -m pip install --no-deps -e repos/click
   Push-Location repos/click; ..\..\.venv\Scripts\pytest.exe -q; Pop-Location
   ```

---

## Running the Pipeline

You can either double-click [run_pipeline.bat](run_pipeline.bat) for an interactive menu (or pass `test`, `analyze`, `generate`, `clean-generate`, `validate`, `docker` on the command line), or run the Python commands directly:

### 1. Run Factory Unit Tests
```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_task_factory.py -v
```

### 2. Analyze Target Repository
```powershell
.\.venv\Scripts\python.exe -m task_factory analyze --repo repos/click
```

### 3. Generate & Verify 5 Harbor Task Packages
```powershell
.\.venv\Scripts\python.exe -m task_factory generate --repo repos/click --output-dir generated_tasks --num-tasks 5 --resume
```
Use `--clean` instead of `--resume` to regenerate from scratch.

### 4. Independently Validate Generated Tasks (Local Isolated Checkouts)
```powershell
.\.venv\Scripts\python.exe -m task_factory validate --tasks-dir generated_tasks --repo repos/click
```

### 5. Official Harbor Docker Validation (Requires Docker Desktop Running)
Add `--docker` to validate with Harbor inside Docker containers, or run directly:
```powershell
.\.venv\Scripts\harbor.exe run -p generated_tasks\<task_id> -a nop -k 1 -o runs\nop --no-delete -y
.\.venv\Scripts\harbor.exe run -p generated_tasks\<task_id> -a oracle -k 1 -o runs\oracle --no-delete -y
```

---

## Generated Task Package Layout (Harbor `v0.25.x`)

Each generated folder `generated_tasks/click__<slug>/` conforms to Harbor `schema_version = "1.4"`:

* `instruction.md` — Self-contained feature specification (only file shown to the evaluated agent)
* `task.toml` — Harbor config & `[metadata]` (`repo`, `repo_url`, `base_commit`, `license`, `subsystem`, `difficulty`)
* `environment/Dockerfile` — Builds `python:3.13-slim`, clones `pallets/click` at `base_commit`, installs editable + pinned `pytest`
* `solution/solution.patch` & `solution/solve.sh` — Canonical `git diff` patch and Harbor oracle apply script
* `tests/test_feature_<slug>.py` — New feature tests (`fail_to_pass`)
* `tests/fail_to_pass.json` & `tests/pass_to_pass.json` — SWE-bench-style test nodeid inventories
* `tests/run_eval.py` & `tests/test.sh` — Computes reward (`0.0` if any regression test fails; else `passed_feature / total_feature`) into `/logs/verifier/reward.txt` and `rewards.json`
