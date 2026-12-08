"""Live Task Factory Studio: run AST analysis and Gemini task synthesis interactively."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from task_factory.config import DEFAULT_MODEL_CHAIN
from task_factory.web_helpers import (
    resolve_gemini_api_key,
    run_live_plan_and_synthesize,
    run_live_repo_analysis,
)

st.caption(
    "Execute the live Track 1 pipeline stages directly from the web interface: "
    "run AST + pytest discovery on pallets/click @ 8.5.1 and synthesize a new feature task via Google Gemini."
)

if "live_analysis" not in st.session_state:
    st.session_state.live_analysis = None
if "live_synth_result" not in st.session_state:
    st.session_state.live_synth_result = None

with st.container(border=True):
    col_btn, col_info = st.columns([1.0, 2.2], vertical_alignment="center")
    with col_btn:
        run_analyze = st.button(
            "Run live repository analysis",
            type="primary",
            icon=":material/play_arrow:",
            width="stretch",
            key="studio_run_analyze",
        )
    with col_info:
        st.markdown(
            "**Step 1 (`RepoAnalyzer`):** Uses the local `repos/click` checkout "
            "(or clones `pallets/click` tag `8.5.1` cleanly when running on Cloud), "
            "extracts AST module summaries, and collects baseline pytest nodeids."
        )

    if run_analyze:
        with st.spinner("Analyzing pallets/click @ 8.5.1 with AST & pytest..."):
            try:
                st.session_state.live_analysis = run_live_repo_analysis()
            except Exception as exc:
                st.error(f"Repository analysis failed: {exc}", title="Analysis error")

    analysis = st.session_state.live_analysis
    if analysis is not None:
        with st.container(horizontal=True):
            st.badge(f"Package: {analysis.package_name} v{analysis.package_version}", color="blue")
            st.badge(f"Commit: {analysis.base_commit[:12]}", color="green")
            st.badge(f"Modules: {len(analysis.modules)}", color="blue")
            st.badge(f"Collected tests: {len(analysis.collected_tests)}", color="green")

        mod_df = pd.DataFrame(
            [
                {
                    "Module": m.rel_path,
                    "Lines": m.line_count,
                    "Classes": len(m.classes),
                    "Functions": len(m.functions),
                }
                for m in analysis.modules
            ]
        )
        st.dataframe(
            mod_df,
            hide_index=True,
            alt="AST module inventory extracted live from pallets/click version 8.5.1",
        )

with st.container(border=True):
    st.subheader("Step 2 & 3: Plan and synthesize a new feature task (Google Gemini)")
    secrets_obj = getattr(st, "secrets", None)
    detected_key = resolve_gemini_api_key("", secrets_obj)
    if detected_key:
        st.success(
            "A Gemini API key is configured in environment secrets; "
            "leave the key field blank to use it or override below.",
            title="API key ready",
        )
    else:
        st.info(
            "Enter a Gemini API key below (never stored or echoed) to run live Gemini "
            "planning and synthesis on demand.",
            title="API key required for live synthesis",
        )

    with st.form("live_synth_form"):
        c1, c2, c3 = st.columns(3, gap="medium")
        with c1:
            subsystem = st.selectbox(
                "Target subsystem",
                options=["auto", "termui", "decorators", "shell_completion", "types", "formatting", "parser", "testing"],
                index=1,
            )
        with c2:
            model_choice = st.selectbox(
                "Primary Gemini model",
                options=list(DEFAULT_MODEL_CHAIN),
                index=0,
            )
        with c3:
            user_key = st.text_input(
                "Gemini API key (optional if set in secrets)",
                type="password",
                placeholder="AIza...",
            )
        submitted = st.form_submit_button(
            "Plan & synthesize live feature task",
            type="primary",
            icon=":material/play_arrow:",
        )

    if submitted:
        final_key = resolve_gemini_api_key(user_key, secrets_obj)
        if not final_key:
            st.error("Please provide a Gemini API key to invoke live planning and synthesis.")
        else:
            try:
                if st.session_state.live_analysis is None:
                    with st.spinner("Preparing pallets/click @ 8.5.1 repository context..."):
                        st.session_state.live_analysis = run_live_repo_analysis()
                with st.spinner(f"Planning & synthesizing via {model_choice}..."):
                    res = run_live_plan_and_synthesize(
                        st.session_state.live_analysis,
                        api_key=final_key,
                        subsystem_hint=subsystem,
                        model_name=model_choice,
                    )
                st.session_state.live_synth_result = res
            except Exception as exc:
                st.error(f"Live synthesis failed: {exc}", title="Generation error")

    synth_res = st.session_state.live_synth_result
    if synth_res is not None:
        planned, synthesized, plan_model, synth_model, diff_text = synth_res
        with st.container(horizontal=True):
            st.badge(f"Slug: click__{planned.task_slug}", color="green")
            st.badge(f"Subsystem: {planned.subsystem}", color="blue")
            st.badge(f"Difficulty: {planned.difficulty}", color="orange")
            st.badge(f"Planner: {plan_model}", color="blue")
            st.badge(f"Synthesizer: {synth_model}", color="blue")

        st.markdown(f"**{planned.title}** — {planned.feature_summary}")
        live_view = st.segmented_control(
            "Inspect live generated output",
            options=["Specification", "Diff preview", "Generated pytest suite"],
            default="Specification",
            key="live_synth_view",
        )
        if live_view == "Specification":
            st.markdown(synthesized.instruction_md)
        elif live_view == "Diff preview":
            st.code(diff_text or "# No diff preview available", language="diff")
        elif live_view == "Generated pytest suite":
            st.code(synthesized.test_code, language="python")
