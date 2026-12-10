"""M5: Concept screening (coarse FEA / proxy, DFM, weighted decision matrix)."""

from __future__ import annotations

import json
import math
from pathlib import Path

from modules.m4_concepts.dfm_check import DfmCheckResult
from modules.m5_screening.coarse_fea import run_coarse_c3d10_fea
from modules.m8_cae_prep.deck_builder import build_calculix_deck
from modules.m8_cae_prep.mesher import mesh_step_for_calculix
from schemas.pipeline import (
    ConceptArtifact,
    ConceptScore,
    DvpLoadCase,
    ScreeningCheck,
    ScreeningMeshSensitivity,
    ScreeningResult,
)


def _analytical_structural_proxy(artifact: ConceptArtifact) -> tuple[float, float, float, str]:
    """Conservative closed-form stiffness/stress/frequency estimate when ccx binary is unavailable."""
    p = artifact.parameters
    t = p.thickness_mm
    h = p.height_mm
    w = p.base_width_mm
    e_mpa = 210000.0

    # Effective load-bearing web count & section modulus proxy
    is_dual_web = p.template_name in ("hat_with_rib", "u_channel")
    n_webs = 2.0 if is_dual_web else 1.0
    rib_factor = 1.25 if (p.template_name == "hat_with_rib" and p.rib_depth_mm > 0) else 1.0

    # Bending/axial stiffness proxy (kN/mm) at track face
    if is_dual_web:
        stiff_z_kn_mm = max(2.0, (n_webs * e_mpa * t * w * 0.04 / max(h, 1.0)) / 1000.0 * rib_factor)
        stiff_x_kn_mm = max(1.5, (n_webs * e_mpa * t * (w * 0.25) / max(h, 1.0)) / 1000.0 * rib_factor)
        # Dual webs carry 13 kN largely in membrane tension/shear + local pad bending
        area_eff = n_webs * t * w * 0.45 * rib_factor
        local_moment_nmm = 13000.0 * 6.0 / n_webs
        z_sec = (w * t ** 2) / 6.0
        max_vm_mpa = (13000.0 / max(area_eff, 1.0)) + (local_moment_nmm / max(z_sec, 1.0)) * 0.35
    elif p.template_name == "gusseted_L":
        # Two vertical +/-Y side gussets bridge the bend corner, carrying bending in-plane
        gh = max(15.0, p.side_flange_height_mm or h * 0.6)
        i_gusset = 2.0 * (t * gh ** 3) / 12.0
        stiff_z_kn_mm = max(1.5, (3.0 * e_mpa * i_gusset / (22.0 ** 3)) / 1000.0 * 0.25)
        stiff_x_kn_mm = max(1.2, (3.0 * e_mpa * i_gusset / (h ** 3)) / 1000.0 * 0.35)
        z_gusset = 2.0 * (t * gh ** 2) / 6.0
        max_vm_mpa = (13000.0 * 0.707 * 18.0) / max(z_gusset, 1.0)
    else:
        # Single-web L/Z bracket sees severe cantilever bending at the 90-deg bend (22 mm arm)
        l_arm = 22.0
        i_sheet = (w * t ** 3) / 12.0
        stiff_z_kn_mm = max(0.3, (3.0 * e_mpa * i_sheet / (l_arm ** 3)) / 1000.0)
        stiff_x_kn_mm = max(0.3, (3.0 * e_mpa * i_sheet / (h ** 3)) / 1000.0)
        z_sec = (w * t ** 2) / 6.0
        max_vm_mpa = (13000.0 * 0.707 * l_arm) / max(z_sec, 1.0)

    # First seat-on-brackets mode (m_quarter = 3.75 kg = 0.00375 tonne)
    k_governing_n_m = min(stiff_z_kn_mm, stiff_x_kn_mm) * 1e6
    first_mode_hz = (1.0 / (2.0 * math.pi)) * math.sqrt(k_governing_n_m / 3.75)

    return round(max_vm_mpa, 1), round(first_mode_hz, 1), round(stiff_z_kn_mm, 2), "analytical_proxy_no_ccx"


def screen_concepts(
    concepts_with_dfm: list[tuple[ConceptArtifact, DfmCheckResult]],
    out_dir: Path,
    run_coarse_mesher: bool = False,
    spec_path: Path = Path("inputs/srb_req_001.json"),
) -> ScreeningResult:
    """Evaluate concepts across DFM, mass, and coarse structural metrics."""
    out_dir.mkdir(parents=True, exist_ok=True)
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    scoring = spec["screening_model"]
    if not math.isclose(sum(float(value) for value in scoring["weights"].values()), 1.0, abs_tol=1e-6):
        raise ValueError("M5 decision weights must sum to 1.0")
    if not math.isclose(sum(float(value) for value in scoring["structural_subweights"].values()), 1.0, abs_tol=1e-6):
        raise ValueError("M5 structural subweights must sum to 1.0")
    assumptions = spec["assumptions"]
    max_mass_g = float(assumptions["A23"]["max_mass_g_per_foot"])
    material_yield_mpa = float(spec["material"]["min_yield_MPa"])

    limits = {case["id"]: case for case in spec["load_cases"]}
    min_kz = float(limits["PER_STIFF"]["min_vertical_kN_mm"])
    min_kx = float(limits["PER_STIFF"]["min_fore_aft_kN_mm"])
    min_mode = float(limits["PER_MODAL"]["min_first_mode_Hz"])
    sensitivity_config = scoring.get("mesh_sensitivity")
    if sensitivity_config:
        near_limit = float(sensitivity_config["near_limit_fraction"])
        comparison_size = float(sensitivity_config["comparison_mesh_size_mm"])
        if not (0 < near_limit < 1 and 0 < comparison_size < 4.0):
            raise ValueError("M5 mesh sensitivity needs a positive near-limit fraction below one and a finer mesh than 4 mm.")

    def limit_check(name: str, value: float | None, operator: str, limit: float, unit: str) -> ScreeningCheck:
        if value is None or not math.isfinite(value) or value < 0:
            return ScreeningCheck(name=name, status="NOT_EVALUATED", operator=operator, limit=limit, unit=unit)
        margin = value - limit if operator == ">=" else limit - value
        status = "PASS" if (margin > 0 if operator == "<" else margin >= 0) else "FAIL"
        return ScreeningCheck(name=name, status=status, value=value, operator=operator, limit=limit, unit=unit, margin=margin)

    def structural_checks(stress, frequency, vertical, fore_aft):
        metrics = (
            ("Working stress", stress, "<", material_yield_mpa, "MPa"),
            ("Vertical stiffness", vertical, ">=", min_kz, "kN/mm"),
            ("Fore-aft stiffness", fore_aft, ">=", min_kx, "kN/mm"),
            ("Single-foot first mode", frequency, ">=", min_mode, "Hz"),
        )
        return [limit_check(*metric) for metric in metrics]

    scores: list[ConceptScore] = []
    for artifact, dfm in concepts_with_dfm:
        cid = artifact.parameters.concept_id
        # Optional mesh/deck preparation is for inspection only; M5 scoring
        # always uses the documented fast C3D10 proxy below.
        if run_coarse_mesher:
            cae_tmp = out_dir / "coarse_cae" / cid
            mesh_inp, sets_inp, mesh_rep = mesh_step_for_calculix(
                concept_id=cid,
                step_path=Path(artifact.step_path),
                tagged_regions=artifact.tagged_regions,
                out_dir=cae_tmp,
                coarse=True,
                sheet_thickness_mm=artifact.parameters.thickness_mm,
                inside_bend_radius_mm=artifact.parameters.inside_bend_radius_mm,
            )
            lc4 = next(case for case in spec["load_cases"] if case["id"] == "LC4")
            if len(lc4.get("force_vector_N", [])) != 3:
                raise ValueError("LC4 requires force_vector_N in the requirements file for coarse deck preparation")
            dvp_lc4 = DvpLoadCase(
                dvp_id=f"M5-COARSE-{cid}",
                load_case_id="LC4_COARSE",
                name="Coarse LC4 screen",
                verification_type="CAE",
                analysis_type="linear_static",
                req_ids=["SRB-SAF-003"],
                fixture_tags=["floor_mount_hole", "floor_pad_bottom"],
                load_target_tag="track_mount_hole",
                force_vector_N=tuple(float(value) for value in lc4["force_vector_N"]),
                acceptance_criterion="Screening only",
            )
            deck = build_calculix_deck(
                dvp_case=dvp_lc4,
                concept_id=cid,
                mesh_inp_path=mesh_inp,
                sets_inp_path=sets_inp,
                tagged_regions=artifact.tagged_regions,
                mesh_report=mesh_rep,
                out_inp_path=cae_tmp / f"{cid}_LC4_COARSE.inp",
                spec_path=spec_path,
            )

        dfm_status = "PASS" if dfm.passed else "FAIL" if dfm.violations else "NOT_EVALUATED"
        checks = [
            ScreeningCheck(name="DFM", status=dfm_status),
            limit_check("CAD mass", artifact.mass_g, "<=", max_mass_g, "g"),
        ]
        notes = list(dfm.violations) + [f"DFM not checked: {item}" for item in dfm.unevaluated_checks]
        vm_mpa = mode_hz = stiff_z = stiff_x = None
        solver_mode = "skipped_preliminary_gate"
        if all(check.status == "PASS" for check in checks):
            vm_mpa, mode_hz, stiff_z, stiff_x, solver_mode = run_coarse_c3d10_fea(artifact, spec)
        else:
            notes.append("Structural screening skipped because a preliminary gate did not clear.")
        structural = structural_checks(vm_mpa, mode_hz, stiff_z, stiff_x)
        checks.extend(structural)
        vm_mpa, stiff_z, stiff_x, mode_hz = (check.value for check in structural)
        sensitivity = None
        if sensitivity_config and all(check.margin is not None for check in structural):
            near_checks = {
                check.name for check in structural if abs(check.margin) <= near_limit * abs(check.limit)
            }
            if near_checks and all(check.status == "PASS" or check.name in near_checks for check in structural):
                try:
                    stress, mode, vertical, fore_aft, method = run_coarse_c3d10_fea(
                        artifact, spec, mesh_size_mm=comparison_size,
                    )
                except RuntimeError as error:
                    notes.append(f"Comparison mesh analysis could not be completed: {error}")
                    sensitivity = ScreeningMeshSensitivity(comparison_mesh_size_mm=comparison_size, status="NOT_EVALUATED")
                else:
                    comparison = structural_checks(stress, mode, vertical, fore_aft)
                    changed = [nominal.name for nominal, finer in zip(structural, comparison)
                               if finer.status in {"PASS", "FAIL"} and nominal.status != finer.status]
                    complete = all(check.status != "NOT_EVALUATED" for check in comparison)
                    sensitivity = ScreeningMeshSensitivity(
                        comparison_mesh_size_mm=comparison_size,
                        status="OUTCOME_CHANGED" if changed else "UNCHANGED" if complete else "NOT_EVALUATED",
                        analysis_method=method, checks=comparison, changed_checks=changed,
                    )
                    if changed:
                        notes.append("Mesh sensitivity changed the screening outcome for " + ", ".join(changed) + ".")
        statuses = {check.status for check in checks}
        gate_status = "FLAGGED" if "FAIL" in statuses else "NOT_EVALUATED" if "NOT_EVALUATED" in statuses else "ELIGIBLE"
        weighted = None
        if None not in (vm_mpa, mode_hz, stiff_z, stiff_x):
            def points(ratio: float) -> float:
                return max(0.0, min(100.0, ratio * 100.0))

            mass_pts = points((max_mass_g - artifact.mass_g) / float(scoring["mass_score_headroom_g"]))
            stress_pts = min(100.0, material_yield_mpa / max(vm_mpa, 1.0) * float(scoring["stress_score_full_points"]))
            stiff_pts = points(min(stiff_z / min_kz, stiff_x / min_kx))
            modal_pts = points(mode_hz / min_mode)
            subweights = scoring["structural_subweights"]
            struct_pts = (subweights["stress"] * stress_pts + subweights["stiffness"] * stiff_pts
                          + subweights["modal"] * modal_pts)
            weights = scoring["weights"]
            weighted = round(weights["dfm"] * 100 + weights["mass"] * mass_pts + weights["structure"] * struct_pts, 2)
        scores.append(ConceptScore(
            concept_id=cid, mass_g=artifact.mass_g, dfm_pass=dfm.passed, dfm_violations=dfm.violations,
            coarse_max_von_mises_MPa=vm_mpa, coarse_first_mode_Hz=mode_hz,
            coarse_vertical_stiffness_kN_mm=stiff_z, coarse_fore_aft_stiffness_kN_mm=stiff_x,
            coarse_analysis_method=solver_mode, coarse_stress_statistic="99.5th percentile von Mises",
            weighted_score=weighted, gate_status=gate_status, gate_checks=checks, gate_notes=notes,
            mesh_sensitivity=sensitivity,
            ai_rationale="; ".join(f"{check.name}: {check.status.replace('_', ' ').lower()}" for check in checks),
        ))

    tier = {"ELIGIBLE": 0, "FLAGGED": 1, "NOT_EVALUATED": 2}
    ranked = sorted(scores, key=lambda score: (
        tier[score.gate_status], -(score.weighted_score if score.weighted_score is not None else -1), score.concept_id
    ))
    recommended = next((score for score in ranked if score.gate_status == "ELIGIBLE"), None)
    recommendation = recommended.concept_id if recommended else None
    review_note = ""
    if recommended and recommended.mesh_sensitivity and recommended.mesh_sensitivity.status != "UNCHANGED":
        review_note = " Review the comparison mesh before relying on this screening recommendation."
    result = ScreeningResult(
        scores=ranked,
        recommended_concept_id=recommendation,
        selected_concept_id=recommendation,
        selection_rationale=(
            f"Recommended {recommendation} because it cleared the configured screening gates "
            "and had the highest weighted score among eligible concepts." + review_note
            if recommendation else "No concept cleared every screening gate. Revise the designs or record an engineer override."
        ),
        methodology_notes=[
            f"Screening weights are loaded from {spec_path}.",
            "Mandatory screening checks determine eligibility before weighted ranking. A missing analysis has no score.",
            "Stress is a working-load estimate (PER_WORK). Stiffness and first mode are single-foot screens.",
            "The comparison mesh reports sensitivity of near-limit structural checks. Baseline results determine the ranking.",
        ],
    )
    (out_dir / "screening_result.json").write_text(result.model_dump_json(indent=2), encoding="utf-8")
    return result

