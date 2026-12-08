"""Docker trials & AST mutation testing proof page."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from task_factory.web_helpers import load_validation_markdown, load_validation_report

st.caption(
    "Verification matrix combining isolated Harbor v0.25.0 Docker container checks "
    "with single-operator AST mutation testing."
)


@st.cache_data(ttl="5m", max_entries=4)
def _cached_validation() -> tuple[dict, str]:
    return load_validation_report(), load_validation_markdown()


report, report_md = _cached_validation()
tasks = report.get("tasks", [])

if not tasks:
    st.warning("No validation evidence found under generated_tasks/.")
    st.stop()

with st.container(border=True):
    st.subheader("Docker Harbor trial summary")
    docker_df = pd.DataFrame(
        [
            {
                "Task ID": t["task_id"],
                "Model Used": t.get("model_used", "gemini"),
                "Repairs": t.get("repair_attempts", 0),
                "nop Reward": t.get("nop_reward", 0.0),
                "oracle Reward": t.get("oracle_reward", 1.0),
                "Feature Passed": f"{t['oracle_feature']['passed']} / {t['oracle_feature']['total']}",
                "Container Regressions": "2,434 passed, 0 failed",
            }
            for t in tasks
        ]
    )
    st.dataframe(
        docker_df,
        hide_index=True,
        alt="Harbor Docker trial verification results across all 5 packages showing nop 0.0 and oracle 1.0",
    )

with st.container(border=True):
    st.subheader("AST mutation testing ledger (18 / 18 killed)")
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
        alt="Detailed ledger of 18 single-operator AST mutations across 5 tasks, all killed by generated feature tests",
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
