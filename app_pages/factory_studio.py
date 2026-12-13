"""6-step Task Factory Wizard: URL -> baseline -> analysis -> plan review -> gated generation -> results."""

from __future__ import annotations

from typing import Any

import pandas as pd
import streamlit as st

from task_factory.config import DEFAULT_MODEL_CHAIN
from task_factory.planner import PlannedTask
from task_factory.repo_analyzer import validate_github_https_url
from task_factory.web_helpers import (
    DEFAULT_REPO_REF,
    DEFAULT_REPO_URL,
    estimate_generation_cost_and_time,
    load_validation_report,
    prepare_and_check_repo,
    resolve_gemini_api_key,
    run_wizard_plan,
    run_wizard_verify_single,
)

st.caption(
    "Step-by-step benchmark factory wizard with early input validation, baseline suite verification, "
    "cost preview, editable task plans, per-gate progress, and per-task regeneration."
)

# Initialize session state cleanly
_DEFAULTS: dict[str, Any] = {
    "wizard_repo_url": DEFAULT_REPO_URL,
    "wizard_ref": DEFAULT_REPO_REF,
    "wizard_analysis": None,
    "wizard_baseline_summary": None,
    "wizard_planned_tasks": [],
    "wizard_results": [],
    "wizard_logs": {},
}
for k, v in _DEFAULTS.items():
    if k not in st.session_state:
        st.session_state[k] = v

# --- STEP 1 & 2: Repo URL, Ref, & Baseline Check ---
with st.container(border=True):
    st.subheader("Step 1 & 2 · Target GitHub repository & baseline suite gate")
    c_url, c_ref, c_allow = st.columns([2.2, 1.0, 1.0], vertical_alignment="bottom")
    with c_url:
        repo_url = st.text_input(
            "GitHub HTTPS repository URL",
            value=st.session_state.wizard_repo_url,
            placeholder="https://github.com/owner/repo",
            key="wiz_url_input",
        )
    with c_ref:
        repo_ref = st.text_input(
            "Tag, branch, or commit SHA",
            value=st.session_state.wizard_ref,
            placeholder="optional (blank = default branch)",
            key="wiz_ref_input",
        )
    with c_allow:
        allow_base_fail = st.toggle(
            "Allow baseline failures",
            value=False,
            help="When enabled, failing baseline tests are excluded from pass_to_pass instead of aborting.",
            key="wiz_allow_base_fail",
        )

    url_error = ""
    if repo_url.strip():
        try:
            validate_github_https_url(repo_url)
        except ValueError as exc:
            url_error = str(exc)

    if url_error:
        st.error(url_error, title="Invalid repository URL")

    run_step12 = st.button(
        "Prepare repo, run baseline gate & analyze AST",
        type="primary",
        icon=":material/play_arrow:",
        disabled=bool(url_error) or not repo_url.strip(),
        key="wiz_btn_prepare",
    )

    if run_step12:
        with st.status("Running Step 1 (Clone & Env Detect) -> Step 2 (Baseline Gate) -> Step 3 (AST Analysis)...", expanded=True) as status:
            try:
                st.write("Cloning / checking out repository and resolving exact 40-char SHA...")
                analysis, allowed, base_sum = prepare_and_check_repo(
                    repo_url,
                    repo_ref,
                    allow_baseline_failures=allow_base_fail,
                )
                st.session_state.wizard_repo_url = repo_url
                st.session_state.wizard_ref = repo_ref
                st.session_state.wizard_analysis = analysis
                st.session_state.wizard_baseline_summary = base_sum
                st.session_state.wizard_planned_tasks = []
                st.session_state.wizard_results = []
                status.update(
                    label=f"Baseline green at {analysis.base_commit[:12]} ({base_sum.passed} passed, {len(analysis.modules)} modules)",
                    state="complete",
                )
            except Exception as exc:
                status.update(label=f"Baseline or environment check failed: {exc}", state="error")
                st.error(str(exc), title="Step 1 / 2 aborted")

# --- STEP 3: Analysis & Estimated Cost/Time ---
analysis = st.session_state.wizard_analysis
base_sum = st.session_state.wizard_baseline_summary
if analysis is not None:
    with st.container(border=True):
        st.subheader("Step 3 · Environment detection, AST summary & cost estimate")
        with st.container(horizontal=True):
            st.badge(f"Repo: {analysis.repo_slug}", color="blue")
            st.badge(f"SHA: {analysis.base_commit[:12]}", color="green")
            st.badge(f"Lang: {analysis.environment.language}", color="blue")
            st.badge(f"Runner: {analysis.environment.test_runner}", color="blue")
            st.badge(f"Modules: {len(analysis.modules)}", color="blue")
            st.badge(f"Baseline tests: {base_sum.passed}/{base_sum.total}", color="green")

        st.code(f"Detected install: {analysis.environment.install_command}", language="bash")
        with st.expander("View AST module summary", expanded=False):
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
            st.dataframe(mod_df, hide_index=True, alt="AST module inventory for the analyzed repository")

        st.markdown("**Pre-generation configuration & cost estimate**")
        o1, o2, o3, o4 = st.columns(4, gap="medium")
        with o1:
            num_tasks = st.number_input("Number of tasks", min_value=1, max_value=8, value=5, key="wiz_num_tasks")
        with o2:
            solver_attempts = st.number_input("Blind solver tries (N)", min_value=1, max_value=5, value=3, key="wiz_solver_n")
        with o3:
            model_choice = st.selectbox("Primary model", options=list(DEFAULT_MODEL_CHAIN), index=0, key="wiz_model")
        with o4:
            resume_mode = st.toggle("Resume existing tasks", value=True, key="wiz_resume")

        g1, g2, g3 = st.columns(3)
        with g1:
            enable_judge = st.checkbox("Spec-coverage & overfit judge", value=True, key="wiz_judge")
        with g2:
            enable_solver = st.checkbox("Blind solver gate", value=True, key="wiz_solver")
        with g3:
            secrets_obj = getattr(st, "secrets", None)
            api_key_in = st.text_input("Gemini API key (optional if in secrets)", type="password", key="wiz_key")

        est = estimate_generation_cost_and_time(
            int(num_tasks),
            solver_attempts=int(solver_attempts),
            enable_spec_judge=enable_judge,
            enable_blind_solver=enable_solver,
        )
        st.info(
            f"Estimated Gemini calls: **{est['total_llm_calls']}** | "
            f"Estimated cost: **{est['estimated_cost_usd']}** | "
            f"Estimated runtime: **{est['estimated_minutes']}**",
            title="Estimate before spending API calls",
        )

        # --- STEP 4: Plan & Review / Edit / Reject Tasks ---
        plan_btn = st.button(
            "Step 4 · Plan feature tasks for review",
            icon=":material/edit:",
            key="wiz_btn_plan",
        )
        if plan_btn:
            resolved_key = resolve_gemini_api_key(api_key_in, secrets_obj)
            if not resolved_key:
                st.error("Please enter a Gemini API key or set GEMINI_API_KEY in secrets.")
            else:
                with st.spinner("Planning cross-subsystem feature tasks..."):
                    try:
                        planned_list, plan_model = run_wizard_plan(
                            analysis,
                            api_key=resolved_key,
                            num_tasks=int(num_tasks),
                            primary_model=model_choice,
                        )
                        st.session_state.wizard_planned_tasks = [
                            {"plan": pt, "approved": True} for pt in planned_list
                        ]
                    except Exception as exc:
                        st.error(f"Planner failed: {exc}")

# --- STEP 4 REVIEW UI ---
planned_items = st.session_state.wizard_planned_tasks
if analysis is not None and planned_items:
    with st.container(border=True):
        st.subheader("Step 4 · Review, edit, or reject planned tasks before generation")
        for idx, entry in enumerate(planned_items):
            pt: PlannedTask = entry["plan"]
            with st.expander(f"#{idx + 1} · {pt.task_slug} [{pt.subsystem}] — {pt.title}", expanded=(idx == 0)):
                col_a, col_b = st.columns([3.0, 1.0], vertical_alignment="center")
                with col_a:
                    new_title = st.text_input("Title", value=pt.title, key=f"plan_title_{idx}")
                with col_b:
                    entry["approved"] = st.checkbox("Approve", value=entry["approved"], key=f"plan_ok_{idx}")
                new_summary = st.text_area("Feature summary", value=pt.feature_summary, height=70, key=f"plan_sum_{idx}")
                rules_raw = st.text_area(
                    "Behavior rules (one per line)",
                    value="\n".join(pt.behavior_rules),
                    height=90,
                    key=f"plan_rules_{idx}",
                )
                entry["plan"] = pt.model_copy(
                    update={
                        "title": new_title,
                        "feature_summary": new_summary,
                        "behavior_rules": [ln.strip() for ln in rules_raw.splitlines() if ln.strip()],
                    }
                )

        # --- STEP 5: Generation with Per-Task, Per-Gate Progress ---
        approved_entries = [e for e in planned_items if e["approved"]]
        st.caption(f"{len(approved_entries)} / {len(planned_items)} tasks approved for generation (resume={'ON' if st.session_state.get('wiz_resume', True) else 'OFF'}).")
        run_gen_btn = st.button(
            f"Step 5 · Generate & verify {len(approved_entries)} approved task(s)",
            type="primary",
            icon=":material/play_arrow:",
            disabled=not approved_entries,
            key="wiz_btn_generate",
        )
        if run_gen_btn:
            resolved_key = resolve_gemini_api_key(st.session_state.get("wiz_key", ""), getattr(st, "secrets", None))
            if not resolved_key:
                st.error("Please provide a Gemini API key first.")
            else:
                results: list[dict[str, Any]] = []
                with st.status("Running gated generation pipeline...", expanded=True) as gen_status:
                    for idx, entry in enumerate(approved_entries, 1):
                        pt = entry["plan"]
                        log_lines: list[str] = []

                        def _log_cb(msg: str, lines: list[str] = log_lines) -> None:
                            lines.append(msg)
                            st.write(f"[{idx}/{len(approved_entries)}] {msg}")

                        try:
                            vt, tdir = run_wizard_verify_single(
                                analysis,
                                pt,
                                api_key=resolved_key,
                                primary_model=st.session_state.get("wiz_model", DEFAULT_MODEL_CHAIN[0]),
                                solver_attempts=int(st.session_state.get("wiz_solver_n", 3)),
                                enable_spec_judge=bool(st.session_state.get("wiz_judge", True)),
                                enable_blind_solver=bool(st.session_state.get("wiz_solver", True)),
                                progress_cb=_log_cb,
                            )
                            ge = vt.gate_eval
                            results.append(
                                {
                                    "plan": pt,
                                    "task_id": tdir.name,
                                    "status": "PASS",
                                    "nop": vt.nop_reward,
                                    "oracle": vt.oracle_reward,
                                    "regression": f"{vt.oracle_regression.passed} passed / {vt.oracle_regression.failed} failed",
                                    "mutation": f"{vt.mutation.killed_mutants}/{vt.mutation.total_mutants}",
                                    "blind_solver": (
                                        f"{ge.blind_solver_passes}/{ge.blind_solver_attempts} ({ge.blind_solver_pass_rate:.0%})"
                                        if ge and ge.blind_solver_attempts > 0
                                        else "disabled"
                                    ),
                                    "difficulty": vt.measured_difficulty or pt.difficulty,
                                    "failure_reason": "",
                                    "raw_log": "\n".join(log_lines) + "\n\n" + vt.oracle_feature.output,
                                }
                            )
                        except Exception as exc:
                            results.append(
                                {
                                    "plan": pt,
                                    "task_id": f"{analysis.repo_name}__{pt.task_slug}",
                                    "status": "FAIL",
                                    "nop": None,
                                    "oracle": 0.0,
                                    "regression": "n/a",
                                    "mutation": "0/0",
                                    "blind_solver": "n/a",
                                    "difficulty": pt.difficulty,
                                    "failure_reason": str(exc).splitlines()[0][:240],
                                    "raw_log": "\n".join(log_lines) + "\n\n" + str(exc),
                                }
                            )
                    gen_status.update(label="Generation batch completed.", state="complete")
                st.cache_data.clear()
                st.session_state.wizard_results = results

# --- STEP 6: Results Table + Failure Explanations + Logs + Regenerate Button ---
wiz_results = st.session_state.wizard_results
if wiz_results:
    with st.container(border=True):
        st.subheader("Step 6 · Verification results & per-task actions")
        res_df = pd.DataFrame(
            [
                {
                    "Task ID": r["task_id"],
                    "Status": r["status"],
                    "Difficulty": r["difficulty"],
                    "nop": r["nop"],
                    "oracle": r["oracle"],
                    "Regression": r["regression"],
                    "AST Mutants": r["mutation"],
                    "Blind Solver": r["blind_solver"],
                    "Failure Reason": r["failure_reason"] or "-",
                }
                for r in wiz_results
            ]
        )
        st.dataframe(res_df, hide_index=True, alt="Wizard per-task verification matrix across all gates")

        for idx, r in enumerate(wiz_results):
            with st.expander(f"Details & logs · {r['task_id']} ({r['status']})", expanded=False):
                if r["failure_reason"]:
                    st.error(r["failure_reason"], title="Plain-English failure reason")
                st.code(r["raw_log"], language="text")
                if analysis is not None and st.button(
                    f"Regenerate {r['task_id']}",
                    icon=":material/refresh:",
                    key=f"regen_{idx}_{r['task_id']}",
                ):
                    resolved_key = resolve_gemini_api_key(st.session_state.get("wiz_key", ""), getattr(st, "secrets", None))
                    if not resolved_key:
                        st.error("Provide a Gemini API key above to regenerate.")
                    else:
                        with st.spinner(f"Regenerating {r['task_id']}..."):
                            try:
                                vt, tdir = run_wizard_verify_single(
                                    analysis,
                                    r["plan"],
                                    api_key=resolved_key,
                                    primary_model=st.session_state.get("wiz_model", DEFAULT_MODEL_CHAIN[0]),
                                    solver_attempts=int(st.session_state.get("wiz_solver_n", 3)),
                                    enable_spec_judge=bool(st.session_state.get("wiz_judge", True)),
                                    enable_blind_solver=bool(st.session_state.get("wiz_solver", True)),
                                )
                                ge = vt.gate_eval
                                wiz_results[idx] = {
                                    "plan": r["plan"],
                                    "task_id": tdir.name,
                                    "status": "PASS",
                                    "nop": vt.nop_reward,
                                    "oracle": vt.oracle_reward,
                                    "regression": f"{vt.oracle_regression.passed} passed / {vt.oracle_regression.failed} failed",
                                    "mutation": f"{vt.mutation.killed_mutants}/{vt.mutation.total_mutants}",
                                    "blind_solver": (
                                        f"{ge.blind_solver_passes}/{ge.blind_solver_attempts} ({ge.blind_solver_pass_rate:.0%})"
                                        if ge and ge.blind_solver_attempts > 0
                                        else "disabled"
                                    ),
                                    "difficulty": vt.measured_difficulty or r["plan"].difficulty,
                                    "failure_reason": "",
                                    "raw_log": vt.oracle_feature.output,
                                }
                                st.cache_data.clear()
                                st.rerun()
                            except Exception as exc:
                                st.error(f"Regeneration failed: {exc}")
else:
    # Show bundled baseline sample status if user has not started a fresh wizard run yet
    sample = load_validation_report()
    if sample.get("tasks"):
        st.caption(
            f"Bundled sample ready (`{sample.get('repo', 'pallets/click')}` · {len(sample['tasks'])} tasks) — "
            "explore it on the other tabs without an API key, or run Step 1 above on any GitHub repository."
        )
