"""UI behavior tests for the Track 1 Streamlit web prototype."""

from __future__ import annotations

from pathlib import Path

from streamlit.testing.v1 import AppTest

APP_PATH = str(Path(__file__).resolve().parent.parent / "streamlit_app.py")


def test_overview_page_renders_metrics_and_matrix() -> None:
    """Overview page loads cleanly with KPI metrics and 5-task dataframe."""
    at = AppTest.from_file(APP_PATH, default_timeout=15).run()
    assert not at.exception
    assert len(at.metric) == 4
    assert len(at.dataframe) == 1


def test_explorer_page_switches_packages_and_views() -> None:
    """Task Package Explorer renders specifications, diffs, tests, and Docker files."""
    at = AppTest.from_file(APP_PATH, default_timeout=15).run()
    at.switch_page("app_pages/explorer.py").run()
    assert not at.exception
    assert len(at.selectbox) >= 1

    at.segmented_control(key="explorer_view").set_value("Oracle patch").run()
    assert not at.exception
    assert any("src/click/" in c.value for c in at.code)

    at.segmented_control(key="explorer_view").set_value("Docker & evaluator").run()
    assert not at.exception
    assert any("python:3.13-slim" in c.value for c in at.code)


def test_verification_page_renders_mutants_and_docker_table() -> None:
    """Verification page loads Docker trial proofs and 18-mutant AST ledger."""
    at = AppTest.from_file(APP_PATH, default_timeout=15).run()
    at.switch_page("app_pages/verification.py").run()
    assert not at.exception
    assert len(at.dataframe) == 2


def test_factory_studio_wizard_validates_url_early() -> None:
    """Factory wizard renders without API key and rejects invalid repo URLs immediately."""
    at = AppTest.from_file(APP_PATH, default_timeout=15).run()
    at.switch_page("app_pages/factory_studio.py").run()
    assert not at.exception
    assert any("Step 1 & 2" in s.value for s in at.subheader)
    assert at.text_input(key="wiz_ref_input").value == ""

    at.text_input(key="wiz_url_input").set_value("http://gitlab.com/not/github").run()
    assert not at.exception
    assert any("https://" in e.value.lower() or "github" in e.value.lower() for e in at.error)


def test_submit_solution_page_shows_only_instruction_and_download() -> None:
    """Submit page displays instruction.md + zip download, never leaking solution.patch."""
    at = AppTest.from_file(APP_PATH, default_timeout=15).run()
    at.switch_page("app_pages/submit_solution.py").run()
    assert not at.exception
    assert any("instruction.md" in s.value for s in at.subheader)
    assert len(at.code) == 0
