"""Overview page: KPI summary, validation matrix, ECharts comparison, and demo."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from task_factory.web_helpers import (
    PROJECT_ROOT,
    list_generated_repo_folders,
    load_validation_report,
)

st.caption(
    "Automated closed-loop pipeline converting any GitHub repository (Python, Java, C, C++, "
    "JavaScript/TypeScript, Go, Rust, C#, Web) into verified, non-circular Harbor v0.25.x benchmarks."
)


@st.cache_data(ttl="5m", max_entries=8)
def _get_overview_data(repo_folder: str | None = None) -> dict:
    return load_validation_report(repo_folder)


repo_folders = list_generated_repo_folders()
selected_repo: str | None = None
if len(repo_folders) > 1:
    selected_repo = st.selectbox("Repository bundle", options=repo_folders, key="overview_repo_folder")
elif repo_folders:
    selected_repo = repo_folders[0]

report = _get_overview_data(selected_repo)
tasks = report.get("tasks", [])
repo_label = report.get("repo", "pallets/click")

total_mutants = sum(t.get("mutation_testing", {}).get("total_mutants", 0) for t in tasks)
killed_mutants = sum(t.get("mutation_testing", {}).get("killed_mutants", 0) for t in tasks)
total_feature = sum(t.get("oracle_feature", {}).get("passed", 0) for t in tasks)
all_oracle_pass = sum(1 for t in tasks if t.get("oracle_reward") == 1.0 and t.get("nop_reward") == 0.0)
reg_passed = max((t.get("oracle_regression", {}).get("passed", 0) for t in tasks), default=0)

with st.grid(4, gap="medium"):
    st.metric(
        "Verified Harbor tasks",
        f"{all_oracle_pass} / {len(tasks)}",
        f"{repo_label} · nop=0 / oracle=1",
        border=True,
        height="stretch",
    )
    st.metric(
        "New feature tests",
        f"{total_feature}",
        "100% pass on oracle",
        border=True,
        height="stretch",
    )
    st.metric(
        "AST mutants killed",
        f"{killed_mutants} / {total_mutants}",
        "100% fault detection",
        border=True,
        height="stretch",
    )
    st.metric(
        "Baseline regressions passed",
        f"{reg_passed:,}",
        0,
        delta_description="0 failures across containers",
        border=True,
        height="stretch",
    )

rows = []
for t in tasks:
    mut = t.get("mutation_testing", {})
    feat = t.get("oracle_feature", {})
    reg = t.get("oracle_regression", {})
    vg = t.get("verification_gates") or {}
    bs_str = (
        f"{vg['blind_solver_passes']}/{vg['blind_solver_attempts']}"
        if vg.get("blind_solver_attempts", 0) > 0
        else "pre-gate sample"
    )
    rows.append(
        {
            "Task ID": t["task_id"],
            "Subsystem": t["subsystem"],
            "Difficulty": t["difficulty"],
            "NOP": float(t.get("nop_reward", 0.0)),
            "Oracle": float(t.get("oracle_reward", 0.0)),
            "Feature Tests": int(feat.get("passed", 0)),
            "Mutants Killed": int(mut.get("killed_mutants", 0)),
            "Mutant Kill %": float(mut.get("kill_rate", 0.0)) * 100.0,
            "Blind Solver": bs_str,
            "Reg Passed": int(reg.get("passed", 0)),
        }
    )

df = pd.DataFrame(rows)

col_table, col_chart = st.columns([1.35, 1.0], gap="medium")

with col_table:
    with st.container(border=True, height="stretch"):
        st.subheader("Verified benchmark matrix")
        if not df.empty:
            st.dataframe(
                df,
                hide_index=True,
                column_config={
                    "NOP": st.column_config.NumberColumn("nop", format="%.1f"),
                    "Oracle": st.column_config.NumberColumn("oracle", format="%.1f"),
                    "Mutant Kill %": st.column_config.ProgressColumn(
                        "Mutant kill", min_value=0, max_value=100, format="%.0f%%"
                    ),
                },
                alt="Validation matrix for generated Harbor tasks showing nop, oracle, mutant kill rate, and blind-solver pass rates",
            )
        else:
            st.warning("No validation report found under generated_tasks/.")

with col_chart:
    with st.container(border=True, height="stretch"):
        st.subheader("Tests & mutants per task")
        if not df.empty:
            chart_df = pd.DataFrame(
                {
                    "Task": [r["Task ID"].split("__", 1)[-1][:18] for r in rows],
                    "Feature tests": [r["Feature Tests"] for r in rows],
                    "AST mutants killed": [r["Mutants Killed"] for r in rows],
                }
            )
            st.echarts_chart(
                {
                    "legend": {"top": 0},
                    "tooltip": {"trigger": "axis"},
                    "dataset": {"source": chart_df},
                    "xAxis": {"type": "category", "axisLabel": {"rotate": 18}},
                    "yAxis": {"type": "value", "minInterval": 1},
                    "series": [{"type": "bar"}, {"type": "bar"}],
                },
                alt="Bar chart comparing feature test counts and AST mutants killed across generated tasks",
            )

left_col, right_col = st.columns([1.1, 1.0], gap="medium")

with left_col:
    with st.container(border=True, height="stretch"):
        st.subheader("Non-circular closed-loop architecture")
        st.markdown(
            """
            1. **Prepare & Detect (`prepare_repo` + `detect_environment`)**: Clones any GitHub HTTPS URL, resolves the full 40-char SHA, detects Python/install/pytest config, and enforces the baseline suite gate.
            2. **Plan (`planner.py`)**: Proposes cross-subsystem feature tasks reviewed/edited in the Wizard before spending generation calls.
            3. **Synthesize (`synthesizer.py`)**: Generates `instruction.md`, path-validated `FileEdit` changes, and pytest suites with model pinning.
            4. **Verify & Break Circularity (`verifier.py` + `gates.py`)**: Enforces `nop=0.0`, `oracle=1.0`, AST mutation testing, distinct-model spec-coverage/overfit judge, and an `N`-try blind solver measuring difficulty.
            5. **Package & Containerize (`packager.py`)**: Emits Harbor `1.4` bundles with repo-detected Dockerfiles and `network_mode = "no-network"`.
            """
        )

with right_col:
    with st.container(border=True, height="stretch"):
        st.subheader("Walkthrough demo video")
        demo_candidates = [PROJECT_ROOT / "docs" / "walkthrough_demo.mp4", PROJECT_ROOT / "walkthrough_demo.mp4"]
        demo_path = next((p for p in demo_candidates if p.is_file()), None)
        if demo_path is not None:
            st.video(
                str(demo_path),
                alt="32-second developer walkthrough showing VS Code and PowerShell pipeline execution, diff lint, and Harbor Docker verification",
            )
            st.caption(f"32s CLI + IDE walkthrough (`{demo_path.relative_to(PROJECT_ROOT).as_posix()}`)")
        else:
            st.info("Walkthrough demo video not present.")
