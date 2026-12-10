"""Orchestrator running the full M4 -> M5 -> M6 -> M7 -> M8 pipeline with Engineer Gates and AI audit log."""

from __future__ import annotations

import json
import hashlib
import platform
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from modules.m4_concepts.templates import default_rear_inboard_concepts, generate_concept
from modules.m4_concepts.topo_opt import run_topology_load_path
from modules.m5_screening.screener import screen_concepts
from modules.m6_dfmea.dfmea_generator import generate_dfmea
from modules.m7_dvp.dvp_generator import generate_dvp_from_spec
from modules.m8_cae_prep.deck_builder import build_calculix_deck
from modules.m8_cae_prep.ccx_runner import find_ccx_binary
from modules.m8_cae_prep.mesher import mesh_step_for_calculix
from modules.m8_cae_prep.preflight import run_m8_preflight
from schemas.pipeline import AiLogEntry, ConceptParameters, GateApproval


def _append_log(log_path: Path, entry: AiLogEntry) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as f:
        f.write(entry.model_dump_json() + "\n")


def review_is_approved(review: dict | None) -> bool:
    """Normalize the workbench decision contract and legacy approval booleans."""
    return bool(review and (review.get("approved") is True or review.get("decision") == "reviewed"))


def _run_m4_to_m8_pipeline(
    run_dir: Path | None = None,
    approver: str = "Engineer review (identity not recorded)",
    *,
    concept_parameters: list[ConceptParameters] | None = None,
    review_stage: Callable[[str], dict | None] | None = None,
) -> None:
    now = lambda: datetime.now(timezone.utc)
    run_started = now()
    run_id = f"{run_started.strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}"
    if run_dir is None:
        run_dir = Path("runs") / f"run-{run_id}"
    elif run_dir.name.startswith("run-"):
        run_id = run_dir.name.removeprefix("run-")
    log_path = run_dir / "ai_log.jsonl"
    manifest_path = run_dir / "run_manifest.json"
    source_paths = [Path("inputs/srb_req_001.json"), Path("inputs/cae_sop.yaml")]
    code_paths = [
        Path("orchestrator.py"), Path("schemas/pipeline.py"),
        Path("app.py"), Path("workbench/server.py"), Path("modules/m4_concepts/dfm_check.py"),
        Path("modules/m4_concepts/topo_opt.py"), Path("pyproject.toml"),
        Path("modules/m4_concepts/templates.py"), Path("modules/m5_screening/screener.py"),
        Path("modules/m5_screening/coarse_fea.py"), Path("modules/m6_dfmea/dfmea_generator.py"),
        Path("modules/m7_dvp/dvp_generator.py"), Path("modules/m8_cae_prep/deck_builder.py"),
        Path("modules/m8_cae_prep/mesher.py"), Path("modules/m8_cae_prep/ccx_runner.py"),
        Path("modules/m8_cae_prep/preflight.py"),
    ]

    def sha256_file(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    run_dir.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps({
        "run_id": run_id,
        "status": "RUNNING",
        "started_at": run_started.isoformat(),
        "python_version": platform.python_version(),
        "calculix_binary": find_ccx_binary(),
        "source_inputs": [
            {"path": str(path), "sha256": sha256_file(path)}
            for path in source_paths if path.is_file()
        ],
        "source_code": [
            {"path": str(path), "sha256": sha256_file(path)}
            for path in code_paths if path.is_file()
        ],
    }, indent=2), encoding="utf-8")
    if log_path.exists():
        log_path.unlink()
    gates: list[GateApproval] = []
    generated_paths: list[Path] = []

    def record_gate(module_id: str, notes: str, passed: bool = True) -> dict:
        review = review_stage(module_id) if review_stage else None
        # Workbench reviews store a decision string; accept the legacy boolean
        # shape too so callers can migrate without losing existing integrations.
        human_approved = review_is_approved(review)
        gates.append(GateApproval(
            module_id=module_id,
            approved=passed and human_approved,
            checks_passed=passed,
            approver=(review or {}).get("engineer") or (approver if human_approved else "Pending engineer review"),
            timestamp=now(),
            notes=(review or {}).get("notes") or f"{notes}; automated checks {'PASS' if passed else 'FAIL'}; "
            f"human approval {'RECORDED' if human_approved and passed else 'PENDING'}",
        ))
        return review or {}

    # --- M4: Requirements -> Parametric CAD Concepts + Topology Opt + DFM ---
    print("=== [M4] Running topology load-path opt & generating 5 parametric concepts + DFM ===")
    m4_dir = run_dir / "m4_concepts"
    spec_for_topology = json.loads(Path("inputs/srb_req_001.json").read_text(encoding="utf-8"))
    topology_case = next(case for case in spec_for_topology["load_cases"] if case["id"] == "LC4")
    topology_force = topology_case["force_vector_N"]
    rear_envelope = spec_for_topology["assumptions"]["A17"]["rear_xyz_mm"]
    load_path_png = run_topology_load_path(
        m4_dir / "load_path.png", width_mm=float(rear_envelope[0]),
        height_mm=float(rear_envelope[2]), force_x_N=float(topology_force[0]),
        force_z_N=float(topology_force[2]),
    )
    generated_paths.append(load_path_png)
    print(f"  Topology load-path image saved -> {load_path_png}")
    concepts_with_dfm = []
    m4_summary = []
    candidates = default_rear_inboard_concepts() if concept_parameters is None else concept_parameters
    for params in candidates:
        artifact, dfm = generate_concept(
            params, out_dir=m4_dir, load_path_image_path=str(load_path_png)
        )
        concepts_with_dfm.append((artifact, dfm))
        generated_paths.extend([Path(artifact.step_path), Path(artifact.script_path)])
        m4_summary.append({"artifact": artifact.model_dump(), "dfm": dfm.model_dump()})
        print(
            f"  {params.concept_id:20s} | mass={artifact.mass_g:5.1f} g | "
            f"bbox={artifact.bbox_mm} | DFM={'PASS' if dfm.passed else 'FAIL'}"
        )
        if dfm.violations:
            print(f"    violations: {dfm.violations}")
    m4_summary_path = m4_dir / "m4_summary.json"
    m4_summary_path.write_text(json.dumps(m4_summary, indent=2), encoding="utf-8")
    generated_paths.append(m4_summary_path)

    _append_log(
        log_path,
        AiLogEntry(
            module_id="M4",
            step_name="parametric_concept_generation_and_dfm",
            sources_used=["inputs/srb_req_001.json", "modules/m4_concepts/templates.py"],
            inputs_summary=f"{len(candidates)} rear-inboard concepts",
            output_path=str(m4_dir),
            deterministic_checks_passed=any(d.passed for _, d in concepts_with_dfm),
            timestamp=now(),
        ),
    )
    record_gate("M4", f"{len(candidates)} candidate concepts generated")

    # --- M5: Concept Screening & Selection ---
    print("\n=== [M5] Screening concepts (DFM + mass + structural proxy) ===")
    m5_dir = run_dir / "m5_screening"
    screening = screen_concepts(concepts_with_dfm, out_dir=m5_dir)
    generated_paths.append(m5_dir / "screening_result.json")
    for sc in screening.scores:
        print(
            f"  {sc.concept_id:20s} | {sc.gate_status} | "
            f"score={sc.weighted_score if sc.weighted_score is not None else 'not evaluated'}"
        )
    selected_id = screening.selected_concept_id

    _append_log(
        log_path,
        AiLogEntry(
            module_id="M5",
            step_name="concept_screening_matrix",
            sources_used=["inputs/srb_req_001.json", str(m4_dir)],
            inputs_summary=f"Ranked {len(screening.scores)} concepts",
            output_path=str(m5_dir / "screening_result.json"),
            deterministic_checks_passed=selected_id is not None,
            timestamp=now(),
        ),
    )
    review = record_gate("M5", f"Recommended {selected_id}" if selected_id else "No eligible concept",
                         passed=selected_id is not None)
    if review.get("selected_concept"):
        selected_id = review["selected_concept"]
        selected_score = next((score for score in screening.scores if score.concept_id == selected_id), None)
        if selected_score is None or not review_is_approved(review):
            raise ValueError("M5 requires an approved review of a known concept.")
        reason = str(review.get("notes") or "").strip()
        sensitivity = selected_score.mesh_sensitivity
        if sensitivity and sensitivity.status != "UNCHANGED" and not reason:
            raise ValueError("Record the disposition of the mesh-sensitivity finding before approving M5.")
        if (selected_score.gate_status != "ELIGIBLE" or selected_id != screening.recommended_concept_id) and not reason:
            raise ValueError("M5 requires a recorded rationale for overriding the recommendation.")
        screening.selected_concept_id = selected_id
        (m5_dir / "screening_result.json").write_text(screening.model_dump_json(indent=2), encoding="utf-8")
        gates[-1].checks_passed = selected_score.gate_status == "ELIGIBLE"
        gates[-1].approved = True
        gates[-1].notes = reason or f"Selected {selected_id}"
    if selected_id is None:
        raise ValueError("M5 found no eligible concept. A gated run with an engineer rationale is required to override.")
    selected_artifact = next(a for a, _ in concepts_with_dfm if a.parameters.concept_id == selected_id)
    print(f"  -> Selected concept: {selected_id}")

    # --- M6: Design Risk Analysis (DFMEA) ---
    print(f"\n=== [M6] Drafting AIAG-VDA 7-step DFMEA for {selected_id} ===")
    m6_dir = run_dir / "m6_dfmea"
    dfmea_rows = generate_dfmea(selected_artifact, out_dir=m6_dir)
    generated_paths.extend([
        m6_dir / f"{selected_id}_dfmea.json",
        m6_dir / f"{selected_id}_dfmea.csv",
        m6_dir / f"{selected_id}_dfmea_method.json",
    ])
    sc_count = sum(1 for r in dfmea_rows if r.special_characteristic != "None")
    print(f"  Generated {len(dfmea_rows)} DFMEA items ({sc_count} Special Characteristics flagged); CSV/JSON saved.")

    _append_log(
        log_path,
        AiLogEntry(
            module_id="M6",
            step_name="aiag_vda_dfmea_draft",
            sources_used=["inputs/srb_req_001.json", f"{m4_dir}/{selected_id}_metadata.json"],
            inputs_summary=f"Selected concept {selected_id}",
            output_path=str(m6_dir / f"{selected_id}_dfmea.csv"),
            deterministic_checks_passed=True,
            timestamp=now(),
        ),
    )
    record_gate("M6", "DFMEA drafted; S/O/D pending workshop")

    # --- M7: Requirements to Test Cases (DVP & RTM v1) ---
    print("\n=== [M7] Generating DVP & RTM v1 ===")
    m7_dir = run_dir / "m7_dvp"
    dvp_pkg = generate_dvp_from_spec(dfmea_rows=dfmea_rows, out_dir=m7_dir)
    generated_paths.extend([m7_dir / "dvp_package.json", m7_dir / "rtm_v1.sdoc"])
    print(
        f"  CAE cases={len(dvp_pkg.cae_load_cases)} | Physical tests={len(dvp_pkg.physical_tests)} | "
        f"Other planned activities={len(dvp_pkg.planned_verification)} | Requirements linked={len(dvp_pkg.rtm_links)}"
    )

    _append_log(
        log_path,
        AiLogEntry(
            module_id="M7",
            step_name="dvp_and_rtm_v1_generation",
            sources_used=["inputs/srb_req_001.json", str(m6_dir / f"{selected_id}_dfmea.json")],
            inputs_summary="Merged SRB-REQ-001 load cases + DFMEA detections",
            output_path=str(m7_dir / "dvp_package.json"),
            deterministic_checks_passed=True,
            timestamp=now(),
        ),
    )
    record_gate(
        "M7",
        "DVP links checked for M8 preparation. Verification evidence remains pending.",
    )

    # --- M8: CAD to CAE Model (Full DVP Solver Decks) ---
    print(f"\n=== [M8] Meshing {selected_id} & building all {len(dvp_pkg.cae_load_cases)} CalculiX decks ===")
    m8_dir = run_dir / "m8_cae"
    mesh_inp, sets_inp, mesh_rep = mesh_step_for_calculix(
        concept_id=selected_id,
        step_path=Path(selected_artifact.step_path),
        tagged_regions=selected_artifact.tagged_regions,
        out_dir=m8_dir,
        coarse=False,
        sheet_thickness_mm=selected_artifact.parameters.thickness_mm,
        inside_bend_radius_mm=selected_artifact.parameters.inside_bend_radius_mm,
    )
    print(
        f"  Mesh: {mesh_rep.node_count} nodes, {mesh_rep.element_count} C3D10 elems | "
        f"min_J={mesh_rep.min_jacobian}, max_AR={mesh_rep.max_aspect_ratio} | SOP={mesh_rep.sop_compliant}"
    )

    deck_paths: list[str] = []
    generated_paths.extend([mesh_inp, sets_inp])
    for case in dvp_pkg.cae_load_cases:
        out_inp = m8_dir / f"{selected_id}_{case.load_case_id}.inp"
        deck = build_calculix_deck(
            dvp_case=case,
            concept_id=selected_id,
            mesh_inp_path=mesh_inp,
            sets_inp_path=sets_inp,
            tagged_regions=selected_artifact.tagged_regions,
            mesh_report=mesh_rep,
            out_inp_path=out_inp,
        )
        deck_paths.append(deck.inp_path)
    (m8_dir / "mesh_report.json").write_text(mesh_rep.model_dump_json(indent=2), encoding="utf-8")
    generated_paths.extend([Path(p) for p in deck_paths])
    generated_paths.append(m8_dir / "mesh_report.json")
    print(f"  Generated {len(deck_paths)} CalculiX .inp solver decks in {m8_dir}")
    preflight = run_m8_preflight(m8_dir, selected_id, [case.model_dump() for case in dvp_pkg.cae_load_cases])
    generated_paths.append(m8_dir / "preflight_report.json")
    print(f"  Constraint preflight: {preflight['passed']} passed, {preflight['failed']} failed")
    m8_checks_passed = mesh_rep.sop_compliant and preflight["failed"] == 0

    _append_log(
        log_path,
        AiLogEntry(
            module_id="M8",
            step_name="gmsh_mesh_and_calculix_decks",
            sources_used=["inputs/cae_sop.yaml", str(m7_dir / "dvp_package.json")],
            inputs_summary=f"Meshed {selected_id}, generated {len(deck_paths)} decks",
            output_path=str(m8_dir),
            deterministic_checks_passed=m8_checks_passed,
            timestamp=now(),
        ),
    )
    record_gate(
        "M8", f"Mesh SOP {'pass' if mesh_rep.sop_compliant else 'flagged'}; "
        f"{preflight['passed']}/{len(deck_paths)} decks passed constraint preflight",
        passed=m8_checks_passed,
    )

    gate_path = run_dir / "gate_approvals.json"
    gate_path.write_text(
        json.dumps([g.model_dump(mode="json") for g in gates], indent=2),
        encoding="utf-8",
    )
    generated_paths.extend([log_path, gate_path])
    review_path = run_dir / "engineer_reviews.json"
    if review_path.is_file():
        generated_paths.append(review_path)
    dfmea_review_path = m6_dir / f"{selected_id}_reviews.json"
    if dfmea_review_path.is_file():
        generated_paths.append(dfmea_review_path)

    manifest = {
        "run_id": run_id,
        "status": "COMPLETED",
        "started_at": run_started.isoformat(),
        "completed_at": now().isoformat(),
        "python_version": platform.python_version(),
        "calculix_binary": find_ccx_binary(),
        "source_inputs": [
            {"path": str(path), "sha256": sha256_file(path)}
            for path in source_paths if path.is_file()
        ],
        "source_code": [
            {"path": str(path), "sha256": sha256_file(path)}
            for path in code_paths if path.is_file()
        ],
        "selected_concept_id": selected_id,
        "checks": {
            "mesh_sop_compliant": mesh_rep.sop_compliant,
            "mesh_sop_deviations": mesh_rep.sop_deviations,
        },
        "gates": [gate.model_dump(mode="json") for gate in gates],
        "artifacts": [
            {
                "path": (path.relative_to(run_dir) if path.is_relative_to(run_dir) else path).as_posix(),
                "sha256": sha256_file(path),
            }
            for path in dict.fromkeys(generated_paths) if path.is_file()
        ],
    }
    (run_dir / "run_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"\n=== Pipeline M4-M8 complete -> {run_dir} ===")


def run_m4_to_m8_pipeline(
    run_dir: Path | None = None,
    approver: str = "Engineer review (identity not recorded)",
    *,
    concept_parameters: list[ConceptParameters] | None = None,
    review_stage: Callable[[str], dict | None] | None = None,
) -> None:
    """Run the pipeline and ensure failed/stopped runs are finalized in the manifest."""
    target = run_dir or Path("runs") / f"run-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}"
    manifest_path = target / "run_manifest.json"
    try:
        _run_m4_to_m8_pipeline(
            run_dir=target,
            approver=approver,
            concept_parameters=concept_parameters,
            review_stage=review_stage,
        )
    except Exception as exc:
        if manifest_path.exists():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                manifest.update({
                    "status": "STOPPED" if type(exc).__name__ == "RunStopped" else "FAILED",
                    "completed_at": datetime.now(timezone.utc).isoformat(),
                    "error": {"type": type(exc).__name__, "message": str(exc)},
                })
                manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            except (OSError, json.JSONDecodeError):
                pass
        raise


if __name__ == "__main__":
    run_m4_to_m8_pipeline()

