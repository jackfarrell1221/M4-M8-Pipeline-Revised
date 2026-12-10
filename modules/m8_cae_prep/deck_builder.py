"""CalculiX solver deck (.inp) generator and SOP checker for M8."""

from __future__ import annotations

import json
import math
from pathlib import Path
import re
import yaml

from modules.llm_client import query_ollama
from schemas.pipeline import DvpLoadCase, MeshQualityReport, SolverDeckArtifact, TaggedRegion


def _pad_support_nodes(sets_path: Path) -> list[int]:
    """Return pad nodes that are independent of the two rigid couplings."""
    names = {"NSET_FLOOR_PAD_BOTTOM", "NSET_FLOOR_COUPLED", "NSET_TRACK_COUPLED"}
    node_sets = {}
    current = None
    for line in sets_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("**"):
            continue
        if line.startswith("*"):
            header = re.match(r"^\*NSET\s*,\s*NSET\s*=\s*([^,\s]+)\s*$", line, re.IGNORECASE)
            current = header[1].upper() if header and header[1].upper() in names else None
            if current:
                node_sets.setdefault(current, set())
        elif current:
            node_sets[current].update(int(node) for node in line.split(",") if node.strip())
    if missing := sorted(name for name in names if not node_sets.get(name)):
        raise ValueError(f"Pad support requires populated mesh node sets: {', '.join(missing)}")
    floor_coupled = node_sets["NSET_FLOOR_COUPLED"]
    track_coupled = node_sets["NSET_TRACK_COUPLED"]
    if floor_coupled & track_coupled:
        raise ValueError("A mesh node cannot belong to both floor and track rigid couplings.")
    return sorted(node_sets["NSET_FLOOR_PAD_BOTTOM"] - floor_coupled - track_coupled)


def check_sop_compliance(
    mesh_report: MeshQualityReport,
    sop_path: Path = Path("inputs/cae_sop.yaml"),
    available_nsets: set[str] | None = None,
) -> tuple[bool, list[str]]:
    """Verify generated mesh and sets against cae_sop.yaml."""
    sop = yaml.safe_load(sop_path.read_text(encoding="utf-8"))
    deviations: list[str] = []

    expected_elem = sop["mesh"]["calculix_element_type"]
    if mesh_report.element_type != expected_elem:
        deviations.append(f"Element type {mesh_report.element_type} != SOP {expected_elem}")

    min_jac = sop["mesh"]["quality_limits"]["min_jacobian_ratio"]
    if mesh_report.min_jacobian < min_jac:
        deviations.append(f"Min Jacobian {mesh_report.min_jacobian:.3f} < SOP {min_jac:.3f}")

    max_ar = sop["mesh"]["quality_limits"]["max_aspect_ratio"]
    if mesh_report.max_aspect_ratio > max_ar:
        deviations.append(f"Max aspect ratio {mesh_report.max_aspect_ratio:.2f} > SOP {max_ar:.2f}")

    if available_nsets is not None:
        required_sets = {
            "NSET_FLOOR_MOUNT_HOLE", "NSET_TRACK_MOUNT_HOLE",
            "NSET_FLOOR_COUPLED", "NSET_TRACK_COUPLED", "NSET_FLOOR_PAD_BOTTOM",
        }
        missing = sorted(required_sets - available_nsets)
        if missing:
            deviations.append(f"Missing required connection node sets: {missing}")

    local = sop["mesh"]["local_refinement"]
    evidence = mesh_report.local_refinement_evidence
    for key, threshold, label in (
        ("hole_perimeter_min_elements", local["hole_perimeter_min_elements"], "hole perimeter elements"),
        ("fillet_min_elements_across_arc", local["fillet_min_elements_across_arc"], "fillet arc elements"),
        ("estimated_elements_through_thickness", local["min_elements_through_thickness"], "estimated elements through thickness"),
    ):
        value = evidence.get(key)
        if not isinstance(value, (int, float)):
            deviations.append(f"Unverified SOP local refinement: {label} measurement unavailable")
        elif value < threshold:
            deviations.append(f"SOP {label} {value:g} < required {threshold}")

    return len(deviations) == 0, deviations


def explain_sop_deviations(mesh_report: MeshQualityReport) -> str:
    """Use local LLM (or deterministic fallback) to explain any CAE SOP deviations."""
    if mesh_report.sop_compliant:
        return "All mesh quality and node-set checks comply with cae_sop.yaml."
    prompt = (
        "Explain these CalculiX/Gmsh SOP deviations concisely and suggest one fix per item:\n"
        + "\n".join(mesh_report.sop_deviations)
    )
    llm_text, used_llm = query_ollama(prompt, timeout_s=5.0)
    if used_llm and llm_text:
        return llm_text
    return "SOP deviations detected: " + "; ".join(mesh_report.sop_deviations) + ". Refine local mesh size or check TaggedRegion bounding boxes."


def build_calculix_deck(
    dvp_case: DvpLoadCase,
    concept_id: str,
    mesh_inp_path: Path,
    sets_inp_path: Path,
    tagged_regions: list[TaggedRegion],
    mesh_report: MeshQualityReport,
    out_inp_path: Path,
    sop_path: Path = Path("inputs/cae_sop.yaml"),
    spec_path: Path = Path("inputs/srb_req_001.json"),
) -> SolverDeckArtifact:
    """Generate a complete CalculiX .inp solver deck for one DVP load case."""
    sop = yaml.safe_load(sop_path.read_text(encoding="utf-8"))
    mat = dict(sop["material_model"])
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    required_material = spec["material"]
    material_values = {
        "E_MPa": float(required_material["E_MPa"]),
        "nu": float(required_material["nu"]),
        "density_tonne_mm3": float(required_material["density_kg_m3"]) * 1e-12,
        "yield_MPa": float(required_material["min_yield_MPa"]),
    }
    for key, value in material_values.items():
        if not math.isclose(float(mat[key]), value, rel_tol=1e-6, abs_tol=1e-12):
            raise ValueError(
                f"Material mismatch for {key}: SOP has {mat[key]}, requirements have {value}; reconcile inputs first"
            )
        mat[key] = value
    plastic_curve = mat.get("plastic_curve_true_stress_MPa_plastic_strain", [])
    if mat.get("plastic_curve_validated", False):
        if len(plastic_curve) < 2:
            raise ValueError("A validated plastic material curve requires at least two data points")
        parsed_curve = [(float(stress), float(strain)) for stress, strain in plastic_curve]
        if any(stress <= 0 or strain < 0 for stress, strain in parsed_curve):
            raise ValueError("Plastic curve stresses must be positive and strains nonnegative")
        if any(parsed_curve[i][1] <= parsed_curve[i - 1][1] for i in range(1, len(parsed_curve))):
            raise ValueError("Plastic curve strains must be strictly increasing")
        if any(parsed_curve[i][0] < parsed_curve[i - 1][0] for i in range(1, len(parsed_curve))):
            raise ValueError("Plastic curve stress must not decrease")
    region_map = {r.tag: r for r in tagged_regions}

    # This deck template currently models the floor as the fixture and the
    # track interface as the load application point. Refuse to silently
    # reinterpret other DVP tags as those interfaces.
    supported_fixtures = {"floor_mount_hole", "floor_pad_bottom"}
    unsupported_fixtures = set(dvp_case.fixture_tags) - supported_fixtures
    if unsupported_fixtures:
        raise ValueError(f"Unsupported fixture tags for this deck template: {sorted(unsupported_fixtures)}")
    if "floor_mount_hole" not in dvp_case.fixture_tags:
        raise ValueError("Deck template requires floor_mount_hole as a fixture")
    if dvp_case.load_target_tag != "track_mount_hole":
        raise ValueError(f"Unsupported load target for this deck template: {dvp_case.load_target_tag}")
    if dvp_case.analysis_type in {"fatigue_post", "rig_test"}:
        raise ValueError(f"{dvp_case.analysis_type} is not a supported CalculiX deck analysis")
    if dvp_case.unload_after_load and dvp_case.analysis_type not in {"linear_static", "nonlinear_static"}:
        raise ValueError("Only static cases can include a load-removal step.")

    floor_ref_id = 900001
    track_ref_id = 900002
    floor_rot_id = 900003
    track_rot_id = 900004

    floor_pt = region_map.get("floor_mount_hole")
    track_pt = region_map.get("track_mount_hole")
    missing_regions = (set(dvp_case.fixture_tags) | {dvp_case.load_target_tag}) - region_map.keys()
    if missing_regions:
        raise ValueError(f"Missing CAD regions for {dvp_case.dvp_id}: {sorted(missing_regions)}")
    fx, fy, fz = dvp_case.force_vector_N
    mx, my, mz = (value * 1000.0 for value in dvp_case.moment_vector_Nm)
    pad_support_nodes = (
        _pad_support_nodes(sets_inp_path)
        if "floor_pad_bottom" in dvp_case.fixture_tags and fz <= 0.0 else []
    )

    lines: list[str] = [
        f"** VAIPER M8 CalculiX Deck | Concept: {concept_id} | DVP: {dvp_case.dvp_id} ({dvp_case.load_case_id})",
        f"** Analysis type: {dvp_case.analysis_type} | Reqs: {', '.join(dvp_case.req_ids)}",
        f"** Material source: {spec['document_id']} Rev {spec.get('revision', 'unspecified')} / {mat.get('plastic_curve_source', 'not specified')}",
        "** MATERIAL_MODEL_STATUS: VALIDATED" if mat.get("plastic_curve_validated", False)
        else "** MATERIAL_MODEL_STATUS: UNVALIDATED",
        "** FIXTURE_MODEL_STATUS: IDEALIZED_RIGID_COUPLINGS; validate against bolt, weld, contact and test-fixture behavior",
        "** THICKNESS_MODEL_STATUS: CAD thickness; minimum manufacturing tolerance still requires evidence (SRB-MAT-008)",
        f"** DVP_ACCEPTANCE_STATUS: {dvp_case.acceptance_status}",
        *[f"** MODELING_LIMITATION: {item}" for item in dvp_case.modeling_limitations],
        f"*INCLUDE, INPUT={mesh_inp_path.name}",
        f"*INCLUDE, INPUT={sets_inp_path.name}",
        "**",
        "** Reference and rotational nodes for bolt/fixture rigid-body couplings",
        "*NODE, NSET=NREF_NODES",
    ]
    for ref_id, region in ((floor_ref_id, floor_pt), (track_ref_id, track_pt)):
        cx, cy, cz = region.centroid_mm
        lines.append(f"{ref_id}, {cx:.4f}, {cy:.4f}, {cz:.4f}")

    lines.append(f"{floor_rot_id}, 0.0, 0.0, 0.0")
    lines.append(f"{track_rot_id}, 0.0, 0.0, 0.0")
    lines.extend([
        f"*NSET, NSET=NSET_TRACK_REF",
        str(track_ref_id),
    ])
    if dvp_case.unload_after_load:
        lines.extend(["*NSET, NSET=NSET_TRACK_UNLOAD_REF", str(track_ref_id)])
    if pad_support_nodes:
        lines.extend(["** Pad support excludes rigid-body dependent nodes", "*NSET, NSET=NSET_FLOOR_PAD_SUPPORT"])
        for start in range(0, len(pad_support_nodes), 16):
            lines.append(", ".join(str(node) for node in pad_support_nodes[start:start + 16]))

    lines.extend([
        "**",
        "** Floor bolt rigid-body coupling & track coupling (washer-clamped hole + pad, REF NODE + ROT NODE)",
        f"*RIGID BODY, NSET=NSET_FLOOR_COUPLED, REF NODE={floor_ref_id}, ROT NODE={floor_rot_id}",
        f"*RIGID BODY, NSET=NSET_TRACK_COUPLED, REF NODE={track_ref_id}, ROT NODE={track_rot_id}",
        "**",
        "** Material (SRB-MAT-002 / SRB-MAT-003)",
        "*MATERIAL, NAME=HSLA355",
        "*ELASTIC",
        f"{mat['E_MPa']:.1f}, {mat['nu']:.3f}",
        "*DENSITY",
        f"{mat['density_tonne_mm3']:.4e}",
    ])

    if dvp_case.analysis_type == "nonlinear_static" or dvp_case.unload_after_load:
        if mat.get("plastic_curve_validated", False) and len(plastic_curve) >= 2:
            lines.extend(["*PLASTIC"])
            lines.extend(f"{float(stress):.3f}, {float(strain):.6f}" for stress, strain in plastic_curve)
        else:
            lines.append("** Plasticity omitted: validated coupon curve not supplied")

    lines.extend([
        "*SOLID SECTION, ELSET=EALL, MATERIAL=HSLA355",
    ])

    if dvp_case.analysis_type == "modal":
        seat = spec["assumptions"]["A5"]
        cg_z = float(seat["cg_height_mm"])
        seat_mass_tonne = float(seat["seat_mass_kg"]) / 4000.0
        cg_x, cg_y, track_z = track_pt.centroid_mm
        lever_z = cg_z - track_z
        lines.extend([
            "*NODE, NSET=NSET_SEAT_CG",
            f"900005, {cg_x:.4f}, {cg_y:.4f}, {cg_z:.4f}",
            "** Seat CG mass is attached at the specified CG while track interface remains at its datum",
            "*EQUATION",
            "3",
            f"900005, 1, 1.0, {track_ref_id}, 1, -1.0, {track_rot_id}, 2, {-lever_z:.4f}",
            "3",
            f"900005, 2, 1.0, {track_ref_id}, 2, -1.0, {track_rot_id}, 1, {lever_z:.4f}",
            "2",
            f"900005, 3, 1.0, {track_ref_id}, 3, -1.0",
        ])
        lines.extend([
            "** Lumped 1/4 seat mass (A5) at seat CG; single-foot modal proxy",
            "*ELEMENT, TYPE=MASS, ELSET=EMASS_SEAT",
            "990001, 900005",
            "*MASS, ELSET=EMASS_SEAT",
            f"{seat_mass_tonne:g}",
        ])

    lines.extend([
        "**",
        "** Boundary conditions selected by DVP fixture_tags",
        "*BOUNDARY",
        f"{floor_ref_id}, 1, 3, 0.0",
        f"{floor_rot_id}, 1, 3, 0.0",
    ])
    if pad_support_nodes:
        lines.append("NSET_FLOOR_PAD_SUPPORT, 3, 3, 0.0")
    lines.append("**")

    if dvp_case.analysis_type == "modal":
        lines.extend([
            "*STEP",
            "*FREQUENCY",
            "10",
            "*NODE FILE",
            "U",
            "*END STEP",
        ])
    elif dvp_case.analysis_type == "nonlinear_static":
        lines.extend([
            "*STEP, NLGEOM, INC=100",
            "*STATIC",
            "0.1, 1.0, 1e-4, 0.2",
            "*CLOAD",
            f"{track_ref_id}, 1, {fx:.2f}",
            f"{track_ref_id}, 2, {fy:.2f}",
            f"{track_ref_id}, 3, {fz:.2f}",
            f"{track_rot_id}, 1, {mx:.2f}",
            f"{track_rot_id}, 2, {my:.2f}",
            f"{track_rot_id}, 3, {mz:.2f}",
            "*NODE PRINT, NSET=NSET_TRACK_REF",
            "U",
            "*EL PRINT, ELSET=EALL",
            "S, PEEQ",
            "*NODE FILE",
            "U",
            "*EL FILE",
            "S, PEEQ",
            "*END STEP",
        ])
    else:
        lines.extend([
            "*STEP",
            "*STATIC",
            "*CLOAD",
            f"{track_ref_id}, 1, {fx:.2f}",
            f"{track_ref_id}, 2, {fy:.2f}",
            f"{track_ref_id}, 3, {fz:.2f}",
            f"{track_rot_id}, 1, {mx:.2f}",
            f"{track_rot_id}, 2, {my:.2f}",
            f"{track_rot_id}, 3, {mz:.2f}",
            "*NODE PRINT, NSET=NSET_TRACK_REF",
            "U",
            "*EL PRINT, ELSET=EALL",
            "S",
            "*NODE FILE",
            "U",
            "*EL FILE",
            "S",
            "*END STEP",
        ])

    if dvp_case.unload_after_load:
        lines.extend([
            "** Remove all applied point loads and keep the existing fixtures.",
            "*STEP",
            "*STATIC",
            "*CLOAD, OP=NEW",
            f"{track_ref_id}, 3, 0.0",
            "*NODE PRINT, NSET=NSET_TRACK_UNLOAD_REF, FREQUENCY=99999",
            "U",
            "*NODE FILE",
            "U",
            "*END STEP",
        ])

    out_inp_path.parent.mkdir(parents=True, exist_ok=True)
    out_inp_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    return SolverDeckArtifact(
        dvp_id=dvp_case.dvp_id,
        concept_id=concept_id,
        inp_path=str(out_inp_path),
        mesh_report=mesh_report,
    )

