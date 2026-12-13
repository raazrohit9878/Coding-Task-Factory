PYTHON ?= $(shell if [ -x .venv/bin/python ]; then echo .venv/bin/python; elif [ -x .venv/Scripts/python.exe ]; then echo .venv/Scripts/python.exe; else echo python3; fi)
REPO_URL ?= https://github.com/pallets/click
REF ?= 8.5.1

.PHONY: setup doctor test analyze generate validate lint typecheck ui

setup:
	$(PYTHON) run.py setup

doctor:
	$(PYTHON) run.py doctor

test:
	$(PYTHON) -m pytest tests/ -v

analyze:
	$(PYTHON) -m task_factory analyze --repo-url $(REPO_URL) --ref $(REF)

generate:
	$(PYTHON) -m task_factory generate --repo-url $(REPO_URL) --ref $(REF)

validate:
	$(PYTHON) -m task_factory validate --tasks-dir generated_tasks

lint:
	$(PYTHON) -m ruff check .

typecheck:
	$(PYTHON) -m mypy task_factory tests app_pages streamlit_app.py run.py

ui:
	$(PYTHON) -m streamlit run streamlit_app.py
