"""M7: Design Verification Plan (DVP) and RTM v1 generator from SRB-REQ-001 and DFMEA."""

from __future__ import annotations

import json
from pathlib import Path
from pydantic import BaseModel, Field

from schemas.pipeline import AcceptanceCheck, DfmeaRow, DvpLoadCase, ReportCriterion


class PlannedVerification(BaseModel):
    dvp_id: str
    name: str
    scope: str
    acceptance_criterion: str
    req_ids: list[str]
    load_case_ids: list[str] = Field(default_factory=list)
    sample_plan: str = "To be confirmed if applicable"
    evidence_status: str = "PLANNED"


class DvpPackage(BaseModel):
    document_id: str
    source_revision: str = ""
    cae_load_cases: list[DvpLoadCase]
    physical_tests: list[DvpLoadCase]
    planned_verification: list[PlannedVerification]
    requirements: dict[str, dict]
    dfmea_links: dict[str, list[str]]
    rtm_links: dict[str, list[str]]  # req_id -> list of dvp_ids


def generate_dvp_from_spec(
    spec_path: Path = Path("inputs/srb_req_001.json"),
    dfmea_rows: list[DfmeaRow] | None = None,
    out_dir: Path | None = None,
) -> DvpPackage:
    """Generate machine-readable CAE load cases, physical test plans, and RTM v1 links."""
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    cases = {case["id"]: case for case in spec["load_cases"]}

    def required_case(case_id: str) -> dict:
        try:
            return cases[case_id]
        except KeyError as exc:
            raise ValueError(f"Requirements file is missing load case {case_id}") from exc

    lc1 = required_case("LC1")
    lc2 = required_case("LC2")
    lc4 = required_case("LC4")
    lc7 = required_case("LC7")
    work = required_case("PER_WORK")
    misuse = required_case("PER_MISUSE")
    stiffness = required_case("PER_STIFF")
    modal = required_case("PER_MODAL")
    fatigue = required_case("PER_FATIGUE")
    def force(case: dict, key: str) -> tuple[float, float, float]:
        vector = case.get(key)
        if not isinstance(vector, list) or len(vector) != 3:
            raise ValueError(f"Load case {case['id']} must define {key} as a 3-axis [X, Y, Z] vector in newtons")
        return tuple(float(value) for value in vector)

    def rear_foot_reaction(accel_g: float, direction: float) -> tuple[float, float, float]:
        seat = spec["assumptions"]["A5"]
        inertia = direction * accel_g * 9.81 * seat["seat_mass_kg"]
        return (
            inertia / 4,
            0.0,
            inertia * seat["cg_height_mm"] / (2 * seat["foot_spacing_fore_aft_mm"]),
        )

    f_belt = force(lc4, "force_vector_N")

    cae_cases = [
        DvpLoadCase(
            dvp_id="DVP-04-WORK",
            load_case_id="PER_WORK",
            name="Working load and unloading (SRB-PER-001)",
            verification_type="CAE",
            analysis_type="linear_static",
            req_ids=work["req_ids"],
            fixture_tags=["floor_mount_hole", "floor_pad_bottom"],
            load_target_tag="track_mount_hole",
            force_vector_N=force(work, "force_vector_N"),
            unload_after_load=True,
            acceptance_criterion=f"Max von Mises < {float(spec['material']['min_yield_MPa']):g} MPa (no yield); residual set <= {work['residual_set_max_mm']} mm",
            acceptance_status="DEFINED",
            modeling_limitations=["Residual set is measured at the track reference after removing the working load. "
                                  "An elastic-only material model cannot predict permanent set."],
            acceptance_checks=[
                AcceptanceCheck(metric="max_von_mises_MPa", operator="<",
                                limit=float(spec["material"]["min_yield_MPa"]), unit="MPa"),
                AcceptanceCheck(metric="residual_displacement_mm", operator="<=",
                                limit=float(work["residual_set_max_mm"]), unit="mm"),
            ],
        ),
        DvpLoadCase(
            dvp_id="DVP-04-STIFF-Z",
            load_case_id="PER_STIFF_Z",
            name="Vertical stiffness check (SRB-PER-005)",
            verification_type="CAE",
            analysis_type="linear_static",
            req_ids=stiffness["req_ids"],
            fixture_tags=["floor_mount_hole", "floor_pad_bottom"],
            load_target_tag="track_mount_hole",
            force_vector_N=force(stiffness, "vertical_force_vector_N"),
            acceptance_criterion=f"Vertical stiffness Fz / dz >= {stiffness['min_vertical_kN_mm']} kN/mm",
            acceptance_status="DEFINED",
            acceptance_checks=[AcceptanceCheck(
                metric="vertical_stiffness_kN_mm", operator=">=", limit=float(stiffness["min_vertical_kN_mm"]), unit="kN/mm"
            )],
        ),
        DvpLoadCase(
            dvp_id="DVP-04-STIFF-X",
            load_case_id="PER_STIFF_X",
            name="Fore-aft stiffness check (SRB-PER-005)",
            verification_type="CAE",
            analysis_type="linear_static",
            req_ids=stiffness["req_ids"],
            fixture_tags=["floor_mount_hole", "floor_pad_bottom"],
            load_target_tag="track_mount_hole",
            force_vector_N=force(stiffness, "fore_aft_force_vector_N"),
            acceptance_criterion=f"Fore-aft stiffness Fx / dx >= {stiffness['min_fore_aft_kN_mm']} kN/mm",
            acceptance_status="DEFINED",
            acceptance_checks=[AcceptanceCheck(
                metric="fore_aft_stiffness_kN_mm", operator=">=", limit=float(stiffness["min_fore_aft_kN_mm"]), unit="kN/mm"
            )],
        ),
        DvpLoadCase(
            dvp_id="DVP-05-LC1",
            load_case_id="LC1",
            name="LC1 frontal pulse equivalent — single-foot static sizing",
            verification_type="CAE",
            analysis_type="nonlinear_static",
            req_ids=lc1["req_ids"],
            fixture_tags=["floor_mount_hole", "floor_pad_bottom"],
            load_target_tag="track_mount_hole",
            force_vector_N=rear_foot_reaction(lc1["accel_g"], 1.0),
            acceptance_criterion=f"No fracture; permanent track-face displacement <= {lc1['perm_disp_limit_mm']} mm",
            acceptance_status="INCOMPLETE",
            modeling_limitations=["Rev B section 5 / A5 rigid-body foot reaction. No pulse, seat travel, track lock, unloading or fracture in this model."],
        ),
        DvpLoadCase(
            dvp_id="DVP-05-LC2",
            load_case_id="LC2",
            name="LC2 rear pulse equivalent — single-foot static sizing",
            verification_type="CAE",
            analysis_type="nonlinear_static",
            req_ids=lc2["req_ids"],
            fixture_tags=["floor_mount_hole", "floor_pad_bottom"],
            load_target_tag="track_mount_hole",
            force_vector_N=rear_foot_reaction(lc2["accel_g"], -1.0),
            acceptance_criterion="No fracture; no anchorage separation",
            acceptance_status="INCOMPLETE",
            modeling_limitations=["Reverse of the A5 rear-foot reaction. No pulse, front-foot response, seat travel, track lock or fracture in this model."],
        ),
        DvpLoadCase(
            dvp_id="DVP-05-LC4",
            load_case_id="LC4",
            name="LC4 belt share — single-foot static sizing",
            verification_type="CAE",
            analysis_type="nonlinear_static",
            req_ids=lc4["req_ids"],
            fixture_tags=["floor_mount_hole", "floor_pad_bottom"],
            load_target_tag="track_mount_hole",
            force_vector_N=f_belt,
            acceptance_criterion="Bracket capacity >= 1.2x specified load; no fracture or joint failure (requires validated nonlinear material and joint model).",
            acceptance_status="INCOMPLETE",
            modeling_limitations=["Rev B section 5 / A4 estimates 13 kN. Equal X/Z split is a demo assumption. Seat inertia and belt-line angle still need seat-system data.",
                                  "Rigid coupling idealization does not assess bolt preload, weld failure, contact, or separation."],
        ),
        DvpLoadCase(
            dvp_id="DVP-05-LC7",
            load_case_id="LC7",
            name="RFQ 30 g dynamic envelope (1.5x LC1 proxy)",
            verification_type="CAE",
            analysis_type="nonlinear_static",
            req_ids=lc7["req_ids"],
            fixture_tags=["floor_mount_hole", "floor_pad_bottom"],
            load_target_tag="track_mount_hole",
            force_vector_N=rear_foot_reaction(max(lc7["accel_g_range"]), 1.0),
            acceptance_criterion="Zero structural fracture",
            acceptance_status="INCOMPLETE",
            modeling_limitations=["Dynamic pulse and fracture response are outside the current static deck checks."],
        ),
        DvpLoadCase(
            dvp_id="DVP-06-MODAL",
            load_case_id="PER_MODAL",
            name="Single-foot lumped-mass modal screen (SRB-PER-006)",
            verification_type="CAE",
            analysis_type="modal",
            req_ids=modal["req_ids"],
            fixture_tags=["floor_mount_hole", "floor_pad_bottom"],
            load_target_tag="track_mount_hole",
            acceptance_criterion=f"Screen the first single-foot mode against {modal['min_first_mode_Hz']} Hz. "
                                 "Verify both installed seat-system directional modes separately in DVP-06-SEAT.",
            acceptance_status="PARTIAL",
            modeling_limitations=["Single-foot model with one-quarter of A5 seat mass. Both directional modes require the complete installed seat."],
            acceptance_checks=[AcceptanceCheck(
                metric="first_frequency_Hz", operator=">=", limit=float(modal["min_first_mode_Hz"]), unit="Hz"
            )],
        ),
    ]

    physical_tests = [
        DvpLoadCase(
            dvp_id="DVP-05-LC3",
            load_case_id="LC3",
            name=f"{required_case('LC3')['name']} (physical/system-level verification)",
            verification_type="PHYSICAL_TEST",
            analysis_type="rig_test",
            req_ids=required_case("LC3")["req_ids"],
            fixture_tags=["floor_mount_hole"],
            load_target_tag="seat_back_R_point",
            acceptance_criterion=(
                f"Apply {required_case('LC3')['moment_Nm']} N·m {required_case('LC3')['direction']} "
                "at the seat R-point with no failure. Confirm fixture, positions and procedure with the test agency."
            ),
            instrumentation=["Calibrated moment actuator", "Load cell", "Displacement measurement"],
        ),
        DvpLoadCase(
            dvp_id="DVP-09-WELDNUT",
            load_case_id="PHYS_WELDNUT",
            name="Weld-nut push-out and torque-out destructive test",
            verification_type="PHYSICAL_TEST",
            analysis_type="rig_test",
            req_ids=["SRB-INT-004", "SRB-INT-005", "SRB-MFG-006"],
            fixture_tags=["track_face_datum_A"],
            load_target_tag="track_mount_hole",
            acceptance_criterion="Nut proof load >= bolt minimum ultimate tensile load or bolt breaks before nut thread strip. All projections fused and push-out/torque-out meet OEM limits, pending OEM specification.",
            sample_size=5,
            instrumentation=["UTM push-out fixture", "Digital torque wrench"],
        ),
        DvpLoadCase(
            dvp_id="DVP-10-CMM",
            load_case_id="PHYS_DIM",
            name="First-article dimensional inspection (CMM / 3D scan)",
            verification_type="PHYSICAL_TEST",
            analysis_type="rig_test",
            req_ids=["SRB-INT-008", "SRB-INT-009", "SRB-INT-010", "SRB-INT-011", "SRB-QUA-009"],
            fixture_tags=["track_face_datum_A", "locating_hole_B", "locating_slot_C"],
            load_target_tag="floor_mount_hole",
            acceptance_criterion="Datum A flatness <= 0.3 mm, weld-nut axis within 1 degree, hole position within diameter 0.5 mm, and coplanarity <= 1.0 mm on four mounted feet. Verify locator sizes and drawing tolerances.",
            sample_size=5,
            instrumentation=["CMM or structured-light 3D scanner"],
        ),
        DvpLoadCase(
            dvp_id="DVP-11-UTM-RIG",
            load_case_id="PHYS_STATIC_RIG",
            name="Static working-load, misuse and stiffness rig test",
            verification_type="PHYSICAL_TEST",
            analysis_type="rig_test",
            req_ids=work["req_ids"] + misuse["req_ids"] + stiffness["req_ids"],
            fixture_tags=["floor_mount_hole", "floor_pad_bottom"],
            load_target_tag="track_mount_hole",
            report_criteria=[
                ReportCriterion(id="working_residual", requirement_id=work["req_ids"][0],
                                text=f"Physical residual set <= {work['residual_set_max_mm']:g} mm after unloading {work['vertical_N_per_foot']:g} N."),
                ReportCriterion(id="misuse_residual", requirement_id=misuse["req_ids"][0],
                                text=f"Physical residual set <= {misuse['residual_set_max_mm']:g} mm after the specified misuse loads."),
                ReportCriterion(id="rig_vertical_stiffness", requirement_id=stiffness["req_ids"][0],
                                text=f"Physical vertical stiffness >= {stiffness['min_vertical_kN_mm']:g} kN/mm."),
                ReportCriterion(id="rig_fore_aft_stiffness", requirement_id=stiffness["req_ids"][0],
                                text=f"Physical fore-aft stiffness >= {stiffness['min_fore_aft_kN_mm']:g} kN/mm."),
            ],
            acceptance_criterion=(
                f"Apply {work['vertical_N_per_foot']:g} N down per foot and verify residual set <= {work['residual_set_max_mm']:g} mm after unloading. "
                f"Apply {misuse['cushion_front_down_N']:g} N down at cushion front and {misuse['seat_back_top_rearward_N']:g} N rearward at seat-back top "
                f"with a representative seat setup and verify residual set <= {misuse['residual_set_max_mm']:g} mm. "
                f"Verify vertical/fore-aft stiffness >= {stiffness['min_vertical_kN_mm']:g}/{stiffness['min_fore_aft_kN_mm']:g} kN/mm."
            ),
            sample_size=3,
            instrumentation=["UTM load cell", "LVDT / DIC", "Strain gauges at bend hot spots"],
        ),
        DvpLoadCase(
            dvp_id="DVP-12-FATIGUE",
            load_case_id="PHYS_FATIGUE",
            name="100,000-cycle fatigue rig test + NDT crack check",
            verification_type="PHYSICAL_TEST",
            analysis_type="rig_test",
            req_ids=fatigue["req_ids"],
            fixture_tags=["floor_mount_hole", "floor_pad_bottom"],
            load_target_tag="track_mount_hole",
            report_criteria=[
                ReportCriterion(id="fatigue_crack_inspection", requirement_id="SRB-PER-002",
                                text=f"No crack detected after {fatigue['cycles']:,} specified cycles with 0.5 mm inspection sensitivity."),
                ReportCriterion(id="fatigue_retained_torque", requirement_id="SRB-PER-003",
                                text="Retain at least 80% of installation torque after cycling."),
            ],
            acceptance_criterion=(
                f"Apply vertical {fatigue['vertical_N']} N and fore-aft {fatigue['fore_aft_N']} N in phase for {fatigue['cycles']} cycles. "
                "No detected crack with NDT capable of detecting a 0.5 mm surface crack. Retain >= 80% installation torque."
            ),
            sample_size=3,
            instrumentation=["Servo-hydraulic actuator", "Dye penetrant / MPI", "Torque audit"],
        ),
        DvpLoadCase(
            dvp_id="DVP-M18-CORRELATION",
            load_case_id="PHYS_LC4_CORRELATION",
            name="Prototype bracket static strength and CAE correlation",
            verification_type="PHYSICAL_TEST",
            analysis_type="rig_test",
            req_ids=["SRB-SAF-003", "SRB-SAF-007"],
            fixture_tags=["floor_mount_hole", "floor_pad_bottom"],
            load_target_tag="track_mount_hole",
            acceptance_criterion=(
                "Agree rig load vector, sample count and correlation tolerances with the lab before testing. "
                "Record load–displacement, strain and observed failure mode against the matching fixture CAE model."
            ),
            instrumentation=["Calibrated UTM", "Displacement measurement", "Strain gauges or DIC"],
        ),
    ]

    requirements = spec["requirements"]
    planned = [PlannedVerification.model_validate(row) for row in spec["planned_verification"]]
    activities = {case.dvp_id: case for case in [*cae_cases, *physical_tests, *planned]}
    if len(activities) != len(cae_cases) + len(physical_tests) + len(planned):
        raise ValueError("Duplicate DVP activity ID")
    rtm_links: dict[str, list[str]] = {}
    for case in activities.values():
        for req_id in case.req_ids:
            if req_id not in requirements:
                raise ValueError(f"{case.dvp_id} refers to unknown requirement {req_id}")
            rtm_links.setdefault(req_id, [])
            if case.dvp_id not in rtm_links[req_id]:
                rtm_links[req_id].append(case.dvp_id)
    if missing := sorted(requirements.keys() - rtm_links.keys()):
        raise ValueError(f"Requirements without planned evidence: {missing}")
    for case in cases.values():
        if unknown := sorted(set(case["req_ids"]) - requirements.keys()):
            raise ValueError(f"{case['id']} refers to unknown requirements: {unknown}")
    represented_cases = {case.load_case_id for case in [*cae_cases, *physical_tests]}
    for activity in planned:
        if unknown := sorted(set(activity.load_case_ids) - cases.keys()):
            raise ValueError(f"{activity.dvp_id} refers to unknown load cases: {unknown}")
        represented_cases.update(activity.load_case_ids)
    if missing := sorted({f"LC{i}" for i in range(1, 8)} - represented_cases):
        raise ValueError(f"Crash cases without planned evidence: {missing}")

    dfmea_links = {}
    for row in dfmea_rows or []:
        reqs = set(row.function_and_req_ids)
        if unknown := sorted(reqs - requirements.keys()):
            raise ValueError(f"{row.item_id} refers to unknown requirements: {unknown}")
        detection = activities.get(row.linked_dvp_id)
        if detection is None or not reqs.intersection(detection.req_ids):
            raise ValueError(f"{row.item_id} has an invalid detection link: {row.linked_dvp_id}")
        dfmea_links[row.item_id] = [detection.dvp_id]

    pkg = DvpPackage(
        document_id=spec["document_id"],
        source_revision=spec.get("revision", ""),
        cae_load_cases=cae_cases,
        physical_tests=physical_tests,
        planned_verification=planned,
        requirements=requirements,
        dfmea_links=dfmea_links,
        rtm_links=dict(sorted(rtm_links.items())),
    )

    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "dvp_package.json").write_text(pkg.model_dump_json(indent=2), encoding="utf-8")
        export_strictdoc_rtm(pkg, out_dir / "rtm_v1.sdoc")

    return pkg


def export_strictdoc_rtm(pkg: DvpPackage, out_path: Path) -> Path:
    """Export DVP and requirement links in StrictDoc (.sdoc) format for RTM v1 traceability."""
    def parent_links(req_ids: list[str]) -> list[str]:
        lines = ["RELATIONS:"]
        for req_id in req_ids:
            lines.extend(["- TYPE: Parent", f"  VALUE: {req_id}"])
        return lines

    lines = [
        "[DOCUMENT]",
        f"TITLE: {pkg.document_id} - Design Verification Plan & RTM v1",
        "",
        "[SECTION]",
        "TITLE: Verification Activities & Requirement Links",
        "",
    ]
    for case in pkg.cae_load_cases + pkg.physical_tests:
        lines.extend([
            "[REQUIREMENT]",
            f"UID: {case.dvp_id}",
            f"TITLE: {case.name}",
            "STATEMENT: >>>",
            f"Type: {case.verification_type} ({case.analysis_type}) | Covers: {', '.join(case.req_ids)}",
            f"Acceptance: {case.acceptance_criterion}",
            "<<<",
            *parent_links(case.req_ids),
            "",
        ])
    for activity in pkg.planned_verification:
        lines.extend([
            "[REQUIREMENT]", f"UID: {activity.dvp_id}", f"TITLE: {activity.name}", "STATEMENT: >>>",
            f"Type: {activity.scope} | Evidence: {activity.evidence_status} | Samples: {activity.sample_plan}",
            f"Covers: {', '.join(activity.req_ids)}", f"Acceptance: {activity.acceptance_criterion}", "<<<",
            *parent_links(activity.req_ids), "",
        ])
    lines.extend(["[/SECTION]", "", "[SECTION]", "TITLE: Source requirements and planned evidence", ""])
    for req_id, evidence in pkg.rtm_links.items():
        source = pkg.requirements[req_id]
        lines.extend([
            "[REQUIREMENT]", f"UID: {req_id}", "STATEMENT: >>>",
            f"Source: {pkg.document_id} Rev {pkg.source_revision}, section {source['section']}. Priority: {source['priority']}.",
            f"Planned verification: {', '.join(evidence)}", "<<<", "",
        ])
    lines.append("[/SECTION]")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path

