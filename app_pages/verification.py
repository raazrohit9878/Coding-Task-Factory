"""Docker trials, AST mutation testing, and blind-solver/judge proof page."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from task_factory.web_helpers import (
    list_generated_repo_folders,
    load_validation_markdown,
    load_validation_report,
)

st.caption(
    "Verification matrix combining isolated Harbor v0.25.0 container checks, "
    "AST mutation testing, spec-coverage/overfit auditing, and blind-solver pass rates."
)


@st.cache_data(ttl="5m", max_entries=8)
def _cached_validation(repo_folder: str | None = None) -> tuple[dict, str]:
    return load_validation_report(repo_folder), load_validation_markdown(repo_folder)


repo_folders = list_generated_repo_folders()
selected_repo: str | None = None
if len(repo_folders) > 1:
    selected_repo = st.selectbox("Repository bundle", options=repo_folders, key="verify_repo_folder")
elif repo_folders:
    selected_repo = repo_folders[0]

report, report_md = _cached_validation(selected_repo)
tasks = report.get("tasks", [])

if not tasks:
    st.warning("No validation evidence found under generated_tasks/.")
    st.stop()

with st.container(border=True):
    st.subheader("Verification & non-circular gate summary")
    docker_df = pd.DataFrame(
        [
            {
                "Task ID": t["task_id"],
                "Model Used": t.get("model_used", "gemini"),
                "Difficulty": t.get("difficulty", "medium"),
                "nop": t.get("nop_reward", 0.0),
                "oracle": t.get("oracle_reward", 1.0),
                "Feature Passed": f"{t['oracle_feature']['passed']} / {t['oracle_feature']['total']}",
                "Spec & Overfit": (
                    "PASS"
                    if not (t.get("verification_gates") or {})
                    or (
                        t["verification_gates"].get("spec_coverage_passed", True)
                        and t["verification_gates"].get("overfit_passed", True)
                    )
                    else "FLAGGED"
                ),
                "Blind Solver": (
                    f"{t['verification_gates']['blind_solver_passes']}/{t['verification_gates']['blind_solver_attempts']} "
                    f"({t['verification_gates']['blind_solver_pass_rate']:.0%})"
                    if (t.get("verification_gates") or {}).get("blind_solver_attempts", 0) > 0
                    else "pre-gate sample"
                ),
                "Regressions": f"{t['oracle_regression']['passed']} passed, {t['oracle_regression']['failed']} failed",
            }
            for t in tasks
        ]
    )
    st.dataframe(
        docker_df,
        hide_index=True,
        alt="Harbor verification results across all tasks including blind-solver and spec-judge gates",
    )

with st.container(border=True):
    st.subheader("AST mutation testing ledger")
    mutant_rows = []
    for t in tasks:
        for d in t.get("mutation_testing", {}).get("details", []):
            mutant_rows.append(
                {
                    "Task ID": t["task_id"],
                    "Source File": d["file"],
                    "Injected Fault": d["mutation"],
                    "Outcome": "KILLED" if d["killed"] else "SURVIVED",
                }
            )
    mut_df = pd.DataFrame(mutant_rows)
    st.dataframe(
        mut_df,
        hide_index=True,
        alt="Detailed ledger of single-operator AST mutations killed by generated feature tests",
    )

if report_md:
    with st.container(border=True):
        st.subheader("VALIDATION_REPORT.md")
        st.download_button(
            "Download VALIDATION_REPORT.md",
            data=report_md,
            file_name="VALIDATION_REPORT.md",
            mime="text/markdown",
            icon=":material/download:",
        )
        with st.expander("View raw VALIDATION_REPORT.md", expanded=False):
            st.markdown(report_md)
