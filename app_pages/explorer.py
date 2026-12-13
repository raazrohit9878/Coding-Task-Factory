"""Task package explorer page: inspect generated_tasks/click__* artifacts."""

from __future__ import annotations

import json

import streamlit as st

from task_factory.web_helpers import (
    list_generated_task_ids,
    load_task_package,
    load_validation_report,
)

st.caption("Browse the five self-contained Harbor v0.25.x packages generated from pallets/click @ 8.5.1.")


@st.cache_data(ttl="5m", max_entries=10)
def _cached_task_ids() -> list[str]:
    return list_generated_task_ids()


@st.cache_data(ttl="5m", max_entries=20)
def _cached_task_package(task_id: str) -> dict:
    return load_task_package(task_id)


@st.cache_data(ttl="5m", max_entries=4)
def _cached_metrics_by_id() -> dict[str, dict]:
    report = load_validation_report()
    return {t["task_id"]: t for t in report.get("tasks", [])}


task_ids = _cached_task_ids()
if not task_ids:
    st.error("No generated task directories found under generated_tasks/.")
    st.stop()

selected_id = st.selectbox(
    "Select a generated Harbor task package",
    options=task_ids,
    key="explorer_task_id",
)

pkg = _cached_task_package(selected_id)
metrics = _cached_metrics_by_id().get(selected_id, {})
meta = pkg.get("task_toml", {}).get("metadata", {})
mut = metrics.get("mutation_testing", {})

with st.container(horizontal=True):
    st.badge(f"Subsystem: {meta.get('subsystem', metrics.get('subsystem', 'n/a'))}", color="blue")
    st.badge(f"Difficulty: {meta.get('difficulty', metrics.get('difficulty', 'medium'))}", color="orange")
    st.badge(f"nop: {metrics.get('nop_reward', 0.0)}", color="green")
    st.badge(f"oracle: {metrics.get('oracle_reward', 1.0)}", color="green")
    st.badge(
        f"Mutants: {mut.get('killed_mutants', 0)}/{mut.get('total_mutants', 0)} killed",
        icon=":material/check:",
        color="green",
    )

view = st.segmented_control(
    "Package artifact view",
    options=["Specification", "Oracle patch", "Test suite", "Docker & evaluator"],
    default="Specification",
    key="explorer_view",
)

if view == "Specification":
    col_spec, col_meta = st.columns([1.4, 1.0], gap="medium")
    with col_spec:
        with st.container(border=True):
            st.subheader("instruction.md (agent-facing prompt)")
            st.markdown(pkg["instruction_md"])
            st.download_button(
                "Download instruction.md",
                data=pkg["instruction_md"],
                file_name=f"{selected_id}__instruction.md",
                mime="text/markdown",
                icon=":material/download:",
            )
    with col_meta:
        with st.container(border=True):
            st.subheader("task.toml metadata")
            st.code(pkg["task_toml_raw"], language="toml")

elif view == "Oracle patch":
    with st.container(border=True):
        st.subheader("solution/solution.patch")
        st.code(pkg["solution_patch"], language="diff")
        st.download_button(
            "Download solution.patch",
            data=pkg["solution_patch"],
            file_name=f"{selected_id}.patch",
            mime="text/x-diff",
            icon=":material/download:",
        )
    with st.container(border=True):
        st.subheader("solution/solve.sh")
        st.code(pkg["solve_sh"], language="bash")

elif view == "Test suite":
    with st.container(border=True):
        st.subheader(f"tests/{pkg['feature_test_name']}")
        st.code(pkg["feature_test_code"], language="python")
    col_f2p, col_p2p = st.columns(2, gap="medium")
    with col_f2p:
        with st.container(border=True):
            st.subheader(f"fail_to_pass.json ({len(pkg['fail_to_pass'])} tests)")
            st.code(json.dumps(pkg["fail_to_pass"], indent=2), language="json")
    with col_p2p:
        with st.container(border=True):
            st.subheader(f"pass_to_pass.json ({len(pkg['pass_to_pass'])} tests)")
            st.caption("Showing first 25 regression nodeids:")
            st.code(json.dumps(pkg["pass_to_pass"][:25], indent=2), language="json")

elif view == "Docker & evaluator":
    col_dock, col_eval = st.columns(2, gap="medium")
    with col_dock:
        with st.container(border=True):
            st.subheader("environment/Dockerfile")
            st.code(pkg["dockerfile"], language="dockerfile")
        with st.container(border=True):
            st.subheader("tests/test.sh")
            st.code(pkg["test_sh"], language="bash")
    with col_eval:
        with st.container(border=True):
            st.subheader("tests/run_eval.py")
            st.code(pkg["run_eval_py"], language="python")
