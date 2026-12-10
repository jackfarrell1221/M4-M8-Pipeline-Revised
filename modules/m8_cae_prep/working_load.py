"""Check engineering inputs and prepare minimum-thickness CAD for DVP-04-WORK."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from datetime import datetime, timezone
from pathlib import Path

import yaml

from schemas.pipeline import ConceptParameters

ASSEMBLY_DIR = "m8_cae/working_load_assembly"
ASSEMBLY_DECK = "working_load.inp"
ASSEMBLY_REVIEW = f"{ASSEMBLY_DIR}/review.json"
DEFAULT_SOP = Path("inputs/cae_sop.yaml")


def _file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def reviewed_assembly(run: Path, sop_path: Path = DEFAULT_SOP) -> dict | None:
    folder = run / ASSEMBLY_DIR
    review_path = run / ASSEMBLY_REVIEW
    if folder.is_symlink() or review_path.is_symlink():
        return None
    try:
        review = json.loads(review_path.read_bytes())
        if (review["sop_sha256"] != _file_sha256(sop_path)
                or review["plan_sha256"] != _file_sha256(run / "m7_dvp/dvp_package.json")):
            return None
        if ASSEMBLY_DECK not in review["files"]:
            return None
        for name, digest in review["files"].items():
            if Path(name).name != name or any(char in name for char in "/\\:") or name in {".", "..", "review.json"}:
                return None
            path = folder / name
            if path.is_symlink() or _file_sha256(path) != digest:
                return None
        return review
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def review_assembly(run: Path, *, reviewer: str, reference: str, force_z: float,
                    sop_path: Path = DEFAULT_SOP) -> dict:
    from modules.m8_cae_prep.preflight import inspect_calculix_deck

    sop_digest = _file_sha256(sop_path)
    plan_digest = _file_sha256(run / "m7_dvp/dvp_package.json")
    readiness = working_load_readiness(run, sop_path)
    if readiness["missing"]:
        raise ValueError("Complete the material, thickness, joint and fixture checklist before registering an assembly.")
    folder = run / ASSEMBLY_DIR
    if folder.is_symlink():
        raise ValueError("Use a real assembly folder inside this run.")
    deck = folder / ASSEMBLY_DECK
    if not deck.is_file() or deck.is_symlink():
        raise ValueError(f"Save the reviewed deck as {ASSEMBLY_DIR}/{ASSEMBLY_DECK}.")
    if "FIXTURE_MODEL_STATUS: IDEALIZED_RIGID_COUPLINGS" in deck.read_text(encoding="utf-8").upper():
        raise ValueError("The nominal deck uses idealized fixtures. Supply the reviewed assembly deck.")
    sop = yaml.safe_load(sop_path.read_text(encoding="utf-8"))
    preflight = inspect_calculix_deck(deck, working_load=force_z,
        plastic_curve=sop["material_model"]["plastic_curve_true_stress_MPa_plastic_strain"])
    if preflight["status"] != "PASS":
        raise ValueError("Assembly preflight: " + " ".join(preflight["issues"]))
    if (sop_digest != _file_sha256(sop_path) or plan_digest != _file_sha256(run / "m7_dvp/dvp_package.json")):
        raise ValueError("The CAE SOP or DVP changed during review. Review the current inputs again.")
    return {
        "reviewed_by": reviewer, "review_reference": reference,
        "reviewed_at": datetime.now(timezone.utc).isoformat(),
        "concept_id": _selected_parameters(run).concept_id,
        "minimum_thickness_mm": readiness["minimum_mm"],
        "sop_sha256": sop_digest, "plan_sha256": plan_digest, "files": preflight["inputs"],
    }


def _positive_number(value: object) -> bool:
    return type(value) in (float, int) and math.isfinite(value) and value > 0


def _curve_issue(rows: object) -> str | None:
    if not isinstance(rows, list) or len(rows) < 2:
        return "Supply the approved coupon curve as at least two true stress (MPa) and plastic strain pairs."
    previous_stress, previous_strain = 0.0, -1.0
    for row in rows:
        if not isinstance(row, list) or len(row) != 2:
            return "Each coupon curve entry must contain true stress (MPa) and equivalent plastic strain."
        stress, strain = row
        if (not _positive_number(stress) or type(strain) not in (float, int) or not math.isfinite(strain)
                or strain < 0 or strain <= previous_strain or stress < previous_stress):
            return "Use positive, nondecreasing true stress and strictly increasing nonnegative plastic strain."
        if previous_strain < 0 and strain != 0:
            return "The first coupon curve point must be the initial yield stress at zero plastic strain."
        previous_stress, previous_strain = stress, strain
    return None


def _selected_parameters(run: Path) -> ConceptParameters | None:
    report_path = run / "m8_cae" / "mesh_report.json"
    if not report_path.is_file():
        return None
    concept = json.loads(report_path.read_bytes()).get("concept_id")
    if not isinstance(concept, str) or Path(concept).name != concept:
        return None
    metadata = run / "m4_concepts" / f"{concept}_metadata.json"
    return ConceptParameters.model_validate(json.loads(metadata.read_bytes())["parameters"]) if metadata.is_file() else None


def working_load_readiness(run: Path, sop_path: Path = Path("inputs/cae_sop.yaml")) -> dict:
    """Report missing inputs separately from the still-unassembled verification deck."""
    sop = yaml.safe_load(sop_path.read_text(encoding="utf-8"))
    verification = sop.get("working_load_verification", {})
    problems: dict[str, list[str]] = {group: [] for group in ("thickness", "material", "floor_joint", "track_joint", "fixture")}
    references = {
        "thickness": {"tolerance_reference": "Applicable steel standard or purchase tolerance, including revision and table."},
        "material": {
            "coupon_report": "Approved coupon report and curve revision for the chosen material.",
            "material_lot_and_orientation": "Steel grade, heat or lot, and coupon rolling orientation.",
            "reviewed_by": "Engineer who approved the coupon curve for this use.",
        },
        "floor_joint": {
            "drawing_reference": "Installed floor bolt, washer or head, grip and floor stack drawing.",
            "preload_reference": "Floor bolt clamp force basis from joint calculation or measurement.",
        },
        "track_joint": {
            "drawing_reference": "Track bolt, washer or head, grip, projection weld-nut and engagement drawing.",
            "preload_reference": "Track bolt clamp force basis from joint calculation or measurement.",
            "weld_attachment_reference": "Weld projection pattern and approved joint attachment model or calibrated stiffness.",
        },
        "fixture": {
            "assembly_reference": "Test fixture and track/floor surrogate geometry with mounting datums.",
            "contact_and_support_reference": "Reviewed contact pairs, friction and restraint definitions.",
            "measurement_reference": "Load and displacement locations, directions and preload-seated measurement datum.",
        },
    }
    for group, fields in references.items():
        values = verification.get(group) or {}
        for field, description in fields.items():
            if not isinstance(values.get(field), str) or not values[field].strip():
                problems[group].append(description)

    parameters = _selected_parameters(run)
    thickness = verification.get("thickness") or {}
    minimum = thickness.get("minimum_mm")
    nominal = thickness.get("nominal_mm")
    if parameters is None:
        problems["thickness"].append("Saved CAD parameters for the concept selected by M8.")
    if parameters and (not _positive_number(nominal) or not math.isclose(nominal, parameters.thickness_mm)):
        problems["thickness"].append(f"A tolerance statement for the selected {parameters.thickness_mm:g} mm nominal gauge.")
    if not _positive_number(minimum) or (_positive_number(nominal) and minimum > nominal):
        problems["thickness"].append("Verified minimum thickness in mm at or below the selected nominal gauge.")

    material = sop.get("material_model", {})
    if material.get("plastic_curve_validated") is not True:
        problems["material"].append("Approval of the elastic–plastic curve for DVP-04-WORK.")
    if issue := _curve_issue(material.get("plastic_curve_true_stress_MPa_plastic_strain")):
        problems["material"].append(issue)
    for joint in ("floor_joint", "track_joint"):
        if not _positive_number((verification.get(joint) or {}).get("preload_N")):
            problems[joint].append("Approved bolt preload in newtons for the installed joint.")

    missing = {group: issues for group, issues in problems.items() if issues}
    return {
        "activity_id": "DVP-04-WORK",
        "status": "INPUTS_MISSING" if missing else "ASSEMBLY_REQUIRED",
        "selected_nominal_mm": parameters.thickness_mm if parameters else None,
        "minimum_mm": minimum if not problems["thickness"] else None,
        "missing": missing,
        "assembly_required": "Prepare and review the minimum-thickness bracket with the bolted and welded fixture assembly. "
                             "Retain clamp load during load removal and measure residual set from the seated baseline.",
    }


def prepare_minimum_bracket(run: Path, out_dir: Path, sop_path: Path) -> Path:
    """Export candidate CAD at the approved lower gauge for fixture assembly."""
    readiness = working_load_readiness(run, sop_path)
    if issues := readiness["missing"].get("thickness"):
        raise ValueError(" ".join(issues))
    # Nominal thickness remains on the saved concept. The tolerance geometry
    # can be below the lower bound applied to nominal design parameters.
    from modules.m4_concepts.templates import generate_concept

    nominal = _selected_parameters(run)
    minimum_params = nominal.model_copy(update={
        "thickness_mm": readiness["minimum_mm"],
        "concept_id": nominal.concept_id + "_min_thickness",
    })
    artifact, _ = generate_concept(minimum_params, out_dir=out_dir)
    return Path(artifact.step_path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--sop", type=Path, default=Path("inputs/cae_sop.yaml"))
    parser.add_argument("--export-cad", type=Path, metavar="OUTPUT_DIRECTORY")
    options = parser.parse_args()
    print(json.dumps(working_load_readiness(options.run, options.sop), indent=2))
    if options.export_cad:
        try:
            print(prepare_minimum_bracket(options.run, options.export_cad, options.sop))
        except ValueError as error:
            parser.error(str(error))
