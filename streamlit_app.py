"""Streamlit entry point for Coding Task Factory."""

from __future__ import annotations

import streamlit as st

st.set_page_config(
    page_title="Coding task factory · Harbor v0.25.x",
    page_icon=":material/build:",
    layout="wide",
)

page = st.navigation(
    [
        st.Page(
            "app_pages/overview.py",
            title="Pipeline overview",
            icon=":material/analytics:",
            help=(
                "Validation summary metrics, Harbor task matrix, architecture overview, "
                "and walkthrough demo."
            ),
        ),
        st.Page(
            "app_pages/factory_studio.py",
            title="Task factory wizard",
            icon=":material/build:",
            help=(
                "Guided 6-step pipeline wizard: repo URL, baseline gate, AST analysis, "
                "plan review/editing, gated generation, and results inspector."
            ),
        ),
        st.Page(
            "app_pages/explorer.py",
            title="Task package explorer",
            icon=":material/folder:",
            help=(
                "Inspect generated Harbor v0.25.x tasks under generated_tasks/: "
                "instruction.md, solution.patch, Dockerfile, and pytest suites."
            ),
        ),
        st.Page(
            "app_pages/submit_solution.py",
            title="Submit your solution",
            icon=":material/upload:",
            help=(
                "View instruction.md only, download the Harbor task zip, upload a patch or "
                "GitHub branch, and score fail_to_pass + pass_to_pass tests cleanly."
            ),
        ),
        st.Page(
            "app_pages/verification.py",
            title="Gates & mutation proof",
            icon=":material/check_circle:",
            help=(
                "Review isolated nop/oracle Harbor trials, regression counts, AST mutants, "
                "spec-coverage judge verdicts, and blind-solver pass rates."
            ),
        ),
    ],
    position="top",
)

with st.sidebar:
    st.markdown("**Coding Task Factory**")
    st.caption("Repo-agnostic Harbor v0.25.x benchmark factory")
    st.badge("Harbor v0.25.0", icon=":material/check:", color="green")
    st.caption("Bundled sample works without an API key")
    st.link_button(
        "GitHub repository",
        "https://github.com/raazrohit9878/Coding-Task-Factory",
        icon=":material/code:",
        width="stretch",
    )

st.title(page.title)
page.run()
