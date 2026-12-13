"""Submit your solution page: instruction-only view, task download, and isolated grading."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from task_factory.web_helpers import (
    build_task_zip_bytes,
    evaluate_user_submission,
    list_generated_task_ids,
    load_task_package,
)

st.caption(
    "Solve a generated benchmark task from instruction.md alone, download the Harbor bundle, "
    "and evaluate your patch or branch in a clean isolated Git checkout."
)

task_ids = list_generated_task_ids()
if not task_ids:
    st.error("No generated tasks found under generated_tasks/.")
    st.stop()

col_sel, col_dl = st.columns([2.2, 1.0], vertical_alignment="bottom")
with col_sel:
    selected_id = st.selectbox(
        "Choose benchmark task",
        options=task_ids,
        key="submit_task_id",
    )

pkg = load_task_package(selected_id)
meta = pkg.get("task_toml", {}).get("metadata", {})

with col_dl:
    st.download_button(
        "Download task (.zip)",
        data=build_task_zip_bytes(selected_id),
        file_name=f"{selected_id}.zip",
        mime="application/zip",
        icon=":material/download:",
        width="stretch",
        key="submit_download_zip",
    )

with st.container(horizontal=True):
    st.badge(f"Repo: {meta.get('repo', 'unknown')}", color="blue")
    st.badge(f"Subsystem: {meta.get('subsystem', 'unknown')}", color="blue")
    st.badge(f"Measured difficulty: {meta.get('difficulty', 'medium')}", color="orange")

# Show ONLY instruction.md to the solver (reference patch & hidden tests stay concealed).
with st.container(border=True):
    st.subheader("instruction.md")
    st.markdown(pkg["instruction_md"])

with st.container(border=True):
    st.subheader("Submit candidate patch or branch")
    mode = st.segmented_control(
        "Submission source",
        options=["Upload .patch file", "Paste unified diff", "GitHub branch"],
        default="Upload .patch file",
        key="submit_mode",
    )

    patch_text = ""
    branch_url = ""
    branch_ref = ""
    with st.form("submit_eval_form"):
        if mode == "Upload .patch file":
            uploaded = st.file_uploader("Upload unified diff (.patch / .diff)", type=["patch", "diff", "txt"])
            if uploaded is not None:
                patch_text = uploaded.getvalue().decode("utf-8", errors="replace")
        elif mode == "Paste unified diff":
            patch_text = st.text_area(
                "Unified git diff patch",
                height=180,
                placeholder="diff --git a/... b/...",
            )
        else:
            c1, c2 = st.columns(2)
            with c1:
                branch_url = st.text_input(
                    "Fork or GitHub repo HTTPS URL",
                    placeholder="https://github.com/owner/repo",
                )
            with c2:
                branch_ref = st.text_input("Branch, tag, or commit SHA", placeholder="feature-branch")

        run_eval_btn = st.form_submit_button(
            "Run isolated evaluation",
            type="primary",
            icon=":material/play_arrow:",
        )

    if run_eval_btn:
        with st.spinner("Cloning clean checkout, applying submission, and running pytest gates..."):
            try:
                result = evaluate_user_submission(
                    selected_id,
                    patch_text=patch_text,
                    branch_repo_url=branch_url,
                    branch_ref=branch_ref,
                )
                st.session_state["submit_result"] = result
                st.session_state["submit_result_task_id"] = selected_id
            except Exception as exc:
                st.error(f"Evaluation error: {exc}", title="Submission rejected")

    res = (
        st.session_state.get("submit_result")
        if st.session_state.get("submit_result_task_id") == selected_id
        else None
    )
    if res is not None:
        feat = res["feature_summary"]
        reg = res["regression_summary"]
        with st.grid(3, gap="medium"):
            st.metric("Harbor reward", f"{res['reward']}", border=True, height="stretch")
            st.metric("Feature tests (fail_to_pass)", f"{feat.passed} / {feat.total}", border=True, height="stretch")
            st.metric("Regression suite (pass_to_pass)", f"{reg.passed} passed · {reg.failed} failed", border=True, height="stretch")

        if res["per_test"]:
            st.dataframe(
                pd.DataFrame(res["per_test"]),
                hide_index=True,
                alt="Per-test pass and fail outcomes for the submitted solution",
            )
        with st.expander("Applied diff", expanded=False):
            st.code(res["applied_diff"], language="diff")
