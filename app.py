"""Streamlit Engineer Workbench for VAIPER Project 1 (Modules M4 through M8)."""

from __future__ import annotations

import json
import hashlib
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import streamlit as st

from modules.m4_concepts.nl_editor import apply_nl_parameter_edit
from modules.m4_concepts.templates import generate_concept
from modules.m6_dfmea.dfmea_generator import calculate_action_priority
from modules.m7_dvp.evidence import evidence_view, read_plan, solve_and_record
from modules.m8_cae_prep.ccx_runner import find_ccx_binary, run_calculix_deck
from modules.m8_cae_prep.preflight import inspect_calculix_deck
from orchestrator import run_m4_to_m8_pipeline
from schemas.pipeline import AcceptanceCheck, ConceptParameters, DfmeaRow, GateApproval

RUN_DIR = Path("runs/full_m4_m8_demo")


def _refresh_manifest_artifact(path: Path) -> None:
    manifest_path = RUN_DIR / "run_manifest.json"
    if not manifest_path.is_file() or not path.is_file():
        return
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    relative = path.relative_to(RUN_DIR).as_posix()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    artifact = next((item for item in manifest.get("artifacts", []) if item.get("path") == relative), None)
    if artifact is None:
        manifest.setdefault("artifacts", []).append({"path": relative, "sha256": digest})
    else:
        artifact["sha256"] = digest
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

st.set_page_config(page_title="VAIPER M4-M8 Workbench", layout="wide")
st.title("VAIPER Project 1: Seat Riser Bracket (M4–M8)")
st.caption("Spec: SRB-REQ-001 Rev B | Rear-Inboard Governing Foot (HSLA 355, <= 300 g)")


def _save_gate(module_id: str, approver: str, notes: str) -> None:
    gate_path = RUN_DIR / "gate_approvals.json"
    gates = json.loads(gate_path.read_text(encoding="utf-8")) if gate_path.exists() else []
    gates = [g for g in gates if g.get("module_id") != module_id]
    gates.append(
        GateApproval(
            module_id=module_id,  # type: ignore[arg-type]
            approved=True,
            approver=approver,
            timestamp=datetime.now(timezone.utc),
            notes=notes,
        ).model_dump(mode="json")
    )
    gate_path.write_text(json.dumps(gates, indent=2), encoding="utf-8")
    manifest_path = RUN_DIR / "run_manifest.json"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["gates"] = gates
        digest = hashlib.sha256(gate_path.read_bytes()).hexdigest()
        for artifact in manifest.get("artifacts", []):
            if artifact.get("path") == str(gate_path.relative_to(RUN_DIR)):
                artifact["sha256"] = digest
                break
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    st.success(f"Gate {module_id} approved by {approver}")


with st.sidebar:
    st.header("Pipeline Controls")
    approver_name = st.text_input("Engineer Name", value="Lead Engineer")
    if st.button("Run Full M4-M8 Pipeline", type="primary"):
        with st.spinner("Running M4 CAD + TopoOpt -> M5 -> M6 -> M7 -> M8 Gmsh/CalculiX..."):
            run_m4_to_m8_pipeline(run_dir=RUN_DIR, approver=approver_name)
        st.success("Pipeline run complete!")

    ccx_path = find_ccx_binary()
    st.info(f"CalculiX (ccx): `{ccx_path or 'Not found on PATH (using M5 proxy)'}`")

    gate_file = RUN_DIR / "gate_approvals.json"
    if gate_file.exists():
        st.subheader("Engineer Gates")
        for g in json.loads(gate_file.read_text(encoding="utf-8")):
            st.write(f"- **{g['module_id']}**: {'APPROVED' if g['approved'] else 'PENDING'} ({g['approver']})")

if not (RUN_DIR / "m4_concepts" / "m4_summary.json").exists():
    st.warning("No run artifacts found yet. Click **Run Full M4-M8 Pipeline** in the sidebar.")
    st.stop()

tabs = st.tabs([
    "M4: Concepts & NL Edit",
    "M5: Screening Matrix",
    "M6: AIAG-VDA DFMEA",
    "M7: DVP & RTM v1",
    "M8: CAE Mesh & Decks",
    "Audit Log",
])

# --- M4 TAB ---
with tabs[0]:
    st.subheader("M4: Topology Load Path & Parametric Concepts")
    m4_dir = RUN_DIR / "m4_concepts"
    m4_summary = json.loads((m4_dir / "m4_summary.json").read_text(encoding="utf-8"))

    col_img, col_tbl = st.columns([1, 2])
    load_img = m4_dir / "load_path.png"
    if load_img.exists():
        col_img.image(str(load_img), caption="2D SIMP Topology Optimization (140x80 mm XZ, LC4 13 kN)")

    rows = []
    for item in m4_summary:
        art = item["artifact"]
        dfm = item["dfm"]
        p = art["parameters"]
        rows.append({
            "Concept": p["concept_id"],
            "Template": p["template_name"],
            "t (mm)": p["thickness_mm"],
            "Mass (g)": art["mass_g"],
            "BBox (mm)": str(art["bbox_mm"]),
            "DFM": "PASS" if dfm["passed"] else "FAIL",
            "Violations": "; ".join(dfm["violations"]),
            "Unevaluated checks": "; ".join(dfm.get("unevaluated_checks", [])),
        })
    col_tbl.dataframe(pd.DataFrame(rows), use_container_width=True)

    st.markdown("#### Natural-Language Parameter Edit")
    c_ids = [item["artifact"]["parameters"]["concept_id"] for item in m4_summary]
    target_cid = st.selectbox("Select concept to edit", c_ids)
    nl_prompt = st.text_input("Instruction (e.g. 'raise height to 62 mm' or 'set thickness to 2.8 mm')", "")
    if st.button("Apply Edit & Rebuild CAD + DFM") and nl_prompt.strip():
        cur_item = next(x for x in m4_summary if x["artifact"]["parameters"]["concept_id"] == target_cid)
        cur_params = ConceptParameters.model_validate(cur_item["artifact"]["parameters"])
        try:
            new_params, note, used_llm = apply_nl_parameter_edit(cur_params, nl_prompt)
            new_art, new_dfm = generate_concept(new_params, out_dir=m4_dir, load_path_image_path=str(load_img))
            cur_item["artifact"] = new_art.model_dump()
            cur_item["dfm"] = new_dfm.model_dump()
            (m4_dir / "m4_summary.json").write_text(json.dumps(m4_summary, indent=2), encoding="utf-8")
            _refresh_manifest_artifact(m4_dir / "m4_summary.json")
            st.success(f"{note} (LLM={used_llm}) -> mass={new_art.mass_g} g, DFM={'PASS' if new_dfm.passed else 'FAIL'}")
            st.rerun()
        except Exception as exc:
            st.error(str(exc))

    if st.button("Approve M4 Gate"):
        _save_gate("M4", approver_name, "Approved parametric concepts")

# --- M5 TAB ---
with tabs[1]:
    st.subheader("M5: Concept Screening & Weighted Matrix")
    scr = json.loads((RUN_DIR / "m5_screening" / "screening_result.json").read_text(encoding="utf-8"))
    score_columns = (
        "concept_id", "mass_g", "dfm_pass", "dfm_violations", "coarse_max_von_mises_MPa",
        "coarse_first_mode_Hz", "coarse_vertical_stiffness_kN_mm", "coarse_analysis_method",
        "coarse_stress_statistic", "weighted_score", "ai_rationale",
    )
    visible_scores = [{key: score.get(key) for key in (*score_columns, "gate_status", "coarse_fore_aft_stiffness_kN_mm")}
                      for score in scr.get("scores", [])]
    score_fields = set(score_columns)
    screening_is_current = all(score_fields.issubset(score) for score in scr.get("scores", []))
    if scr.get("scores") and not screening_is_current:
        st.info("Saved screening predates the current model. Rerun the pipeline to refresh the ranking.")
    else:
        st.dataframe(pd.DataFrame(visible_scores), use_container_width=True)
        st.info(f"**Recommended:** `{scr['recommended_concept_id']}` — {scr['selection_rationale']}")
    selected = next((score for score in scr.get("scores", []) if score["concept_id"] == scr.get("selected_concept_id")), {})
    if st.button("Approve M5 Gate", disabled=selected.get("gate_status") != "ELIGIBLE"):
        _save_gate("M5", approver_name, f"Confirmed {scr['selected_concept_id']}")

# --- M6 TAB ---
with tabs[2]:
    st.subheader("M6: AIAG-VDA 7-Step DFMEA (Cross-Functional Rating Review)")
    dfmea_files = list((RUN_DIR / "m6_dfmea").glob("*_dfmea.json"))
    if dfmea_files:
        dfmea_path = dfmea_files[0]
        raw_rows = json.loads(dfmea_path.read_text(encoding="utf-8"))
        df_dfmea = pd.DataFrame(raw_rows)
        edited = st.data_editor(
            df_dfmea,
            column_config={
                "severity": st.column_config.NumberColumn(min_value=1, max_value=10, step=1),
                "occurrence": st.column_config.NumberColumn(min_value=1, max_value=10, step=1),
                "detection": st.column_config.NumberColumn(min_value=1, max_value=10, step=1),
            },
            use_container_width=True,
        )
        if st.button("Recompute Action Priority & Save DFMEA"):
            updated_rows = []
            for rec in edited.to_dict(orient="records"):
                row = DfmeaRow.model_validate(rec)
                ap = calculate_action_priority(row.severity, row.occurrence, row.detection)
                updated_rows.append(row.model_copy(update={"action_priority": ap}).model_dump())
            dfmea_path.write_text(json.dumps(updated_rows, indent=2), encoding="utf-8")
            _refresh_manifest_artifact(dfmea_path)
            st.success("Action Priorities updated and saved!")
            st.rerun()
        if st.button("Approve M6 Gate"):
            _save_gate("M6", approver_name, "DFMEA reviewed")

# --- M7 TAB ---
with tabs[3]:
    st.subheader("M7: Design Verification Plan (DVP) & RTM v1")
    dvp, plan_digest = read_plan(RUN_DIR)
    st.markdown("**CAE Load Cases**")
    st.dataframe(pd.DataFrame(dvp["cae_load_cases"]), use_container_width=True)
    st.markdown("**Physical Rig & Validation Tests**")
    st.dataframe(pd.DataFrame(dvp["physical_tests"]), use_container_width=True)
    if dvp.get("planned_verification"):
        st.subheader("Additional planned verification")
        st.dataframe(pd.DataFrame(dvp["planned_verification"]), use_container_width=True)
    if dvp.get("requirements"):
        evidence = evidence_view(RUN_DIR, dvp, plan_digest)
        with st.expander("Requirements traceability and evidence"):
            st.dataframe(pd.DataFrame([
                {"requirement": req_id, **source, "planned activities": dvp["rtm_links"][req_id],
                 "status": evidence["requirements"][req_id]["status"],
                 "evidence": evidence["requirements"][req_id]["record_ids"]}
                for req_id, source in dvp["requirements"].items()
            ]), use_container_width=True)
            criterion_req = st.selectbox("Acceptance criteria for", list(dvp["requirements"]), key="rtm_criterion_req")
            st.dataframe(pd.DataFrame(evidence["requirements"][criterion_req]["criteria"]), use_container_width=True)
            for record in evidence["records"].values():
                st.download_button(
                    f"{record['activity_id']} · {record['outcome']} · {record['id'][:8]}",
                    (RUN_DIR / record["file"]).read_bytes(), f"{record['id']}.json",
                )
    if (RUN_DIR / "m7_dvp" / "rtm_v1.sdoc").exists():
        with st.expander("StrictDoc Export (rtm_v1.sdoc)"):
            st.download_button("Download RTM", (RUN_DIR / "m7_dvp" / "rtm_v1.sdoc").read_bytes(), "rtm_v1.sdoc")
    if st.button("Approve M7 Gate"):
        _save_gate("M7", approver_name, "DVP & RTM v1 approved")

# --- M8 TAB ---
with tabs[4]:
    st.subheader("M8: Mesh Quality, SOP Compliance & CalculiX Decks")
    m8_dir = RUN_DIR / "m8_cae"
    mesh_rep = json.loads((m8_dir / "mesh_report.json").read_text(encoding="utf-8"))
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Nodes", mesh_rep["node_count"])
    c2.metric("C3D10 Elements", mesh_rep["element_count"])
    c3.metric("Min Jacobian", mesh_rep["min_jacobian"])
    c4.metric("Max Aspect Ratio", mesh_rep["max_aspect_ratio"])
    st.write(f"**SOP Compliant:** `{mesh_rep['sop_compliant']}` — {mesh_rep.get('ai_deviation_explanation', '')}")
    preflight_path = m8_dir / "preflight_report.json"
    if preflight_path.exists():
        preflight = json.loads(preflight_path.read_text(encoding="utf-8"))
        st.subheader("CalculiX constraint preflight")
        st.dataframe(pd.DataFrame(preflight["decks"])[["activity_id", "deck", "status", "issues"]],
                     use_container_width=True)

    inp_files = sorted(p for p in m8_dir.glob("*.inp") if not p.name.endswith(("_mesh.inp", "_sets.inp")))
    chosen_inp = st.selectbox("Inspect Solver Deck", [p.name for p in inp_files])
    if chosen_inp:
        st.code((m8_dir / chosen_inp).read_text(encoding="utf-8"), language="text")
        allow_unvalidated = st.checkbox(
            "Allow exploratory solve with unvalidated material data",
            value=False,
            help="This override does not make the material model suitable for design release.",
            key=f"allow_unvalidated_{chosen_inp}",
        )
        if st.button(f"Run CalculiX on {chosen_inp}"):
            package = json.loads((RUN_DIR / "m7_dvp" / "dvp_package.json").read_text(encoding="utf-8"))
            selected_id = json.loads((RUN_DIR / "m5_screening" / "screening_result.json").read_text(encoding="utf-8")).get("selected_concept_id", "")
            load_case_id = Path(chosen_inp).stem.removeprefix(f"{selected_id}_")
            case = next((item for item in package.get("cae_load_cases", [])
                         if item.get("load_case_id") == load_case_id), {})
            if package.get("requirements") and case:
                record = solve_and_record(RUN_DIR, case["dvp_id"], allow_exploratory=allow_unvalidated)
                _refresh_manifest_artifact(RUN_DIR / record["file"])
                st.json(record)
            else:
                deck_check = inspect_calculix_deck(m8_dir / chosen_inp)
                if deck_check["status"] == "FAIL":
                    st.error("CalculiX blocked by preflight: " + " ".join(deck_check["issues"]))
                else:
                    checks = [AcceptanceCheck.model_validate(item) for item in case.get("acceptance_checks", [])]
                    res = run_calculix_deck(
                        m8_dir / chosen_inp,
                        acceptance_checks=checks,
                        force_vector_N=tuple(case["force_vector_N"]) if case.get("force_vector_N") else None,
                        allow_unvalidated_material=allow_unvalidated,
                    )
                    st.json(res.model_dump())

    if mesh_rep["sop_compliant"]:
        if st.button("Approve M8 Gate"):
            _save_gate("M8", approver_name, "Mesh checks passed; solver decks reviewed")
    else:
        st.warning("Mesh has unverified or failed SOP checks. Any approval needs an explicit engineering override and rationale.")
        override = st.checkbox("I reviewed the reported mesh deviations and am overriding this gate")
        override_reason = st.text_area("M8 override rationale", key="m8_override_reason")
        if st.button("Approve M8 with override", disabled=not override or not override_reason.strip()):
            _save_gate("M8", approver_name, f"Engineering override: {override_reason.strip()}")

# --- AUDIT TAB ---
with tabs[5]:
    st.subheader("AI Step & Traceability Log (ai_log.jsonl)")
    log_file = RUN_DIR / "ai_log.jsonl"
    if log_file.exists():
        entries = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines() if line.strip()]
        st.dataframe(pd.DataFrame(entries), use_container_width=True)

