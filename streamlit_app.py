"""Streamlit entry point for Track 1: Coding Task Factory."""

from __future__ import annotations

import streamlit as st

st.set_page_config(
    page_title="Coding task factory · Track 1",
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
                "Validation summary metrics, 5-task Harbor matrix, architecture flow, "
                "and end-to-end walkthrough demo video."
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
            "app_pages/factory_studio.py",
            title="Live factory studio",
            icon=":material/build:",
            help=(
                "Run live AST and pytest baseline analysis on pallets/click 8.5.1 "
                "and synthesize new feature tasks with Google Gemini."
            ),
        ),
        st.Page(
            "app_pages/verification.py",
            title="Docker & mutation proof",
            icon=":material/check_circle:",
            help=(
                "Review isolated nop/oracle Harbor container proofs, regression counts, "
                "and single-operator AST mutant kill details."
            ),
        ),
    ],
    position="top",
)

with st.sidebar:
    st.markdown("**Innodata AI Hackathon · Track 1**")
    st.caption("Automated Coding Task Factory by Rohit Raj")
    st.badge("Harbor v0.25.0", icon=":material/check:", color="green")
    st.caption("Target: pallets/click @ 8.5.1 (cf19179e)")
    st.link_button(
        "GitHub repository",
        "https://github.com/raazrohit9878/Coding-Task-Factory",
        icon=":material/code:",
        width="stretch",
    )

st.title(page.title)
page.run()
