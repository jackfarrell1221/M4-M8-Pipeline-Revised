"""Draft working-load test sheet derived from the run's verification plan."""

from __future__ import annotations


def working_load_test_sheet(run_id: str, plan: dict) -> str:
    work = next((item for item in plan.get("cae_load_cases", []) if item["dvp_id"] == "DVP-04-WORK"), None)
    rig = next((item for item in plan.get("physical_tests", []) if item["dvp_id"] == "DVP-11-UTM-RIG"), None)
    if work is None or rig is None:
        raise ValueError("This saved DVP has no working-load rig test.")
    limit = next((item["limit"] for item in work["acceptance_checks"]
                  if item["metric"] == "residual_displacement_mm"), None)
    if limit is None or not rig.get("sample_size"):
        raise ValueError("This saved DVP has no residual limit or sample count.")
    force = abs(work["force_vector_N"][2])
    samples = "\n".join(f"| {i} | | | | | | |" for i in range(1, rig["sample_size"] + 1))
    return f"""# Draft working-load rig test sheet

Run {run_id} • {plan['document_id']} Rev {plan['source_revision']} • SRB-PER-001 • DVP-11-UTM-RIG

Use {rig['sample_size']} specimens per the saved DVP. This sheet starts blank and records physical evidence only.

## Setup

- Record the specimen IDs, drawing and fixture revisions, material grade, lot and measured thickness.
- Record the floor and track fasteners, weld-nut details and approved installation and clamp procedure.
- Install each specimen on the representative fixture. Use the approved mounting datums and support geometry.
- Record load-cell and displacement instrument IDs, calibration and measurement resolution. Confirm the method can resolve the {limit:g} mm limit.

## Test

1. After the installed joints seat under clamp load, record the track displacement datum in the approved measurement direction.
2. Apply {force:g} N vertically downward per foot at the approved track loading point. Record the force and displacement trace.
3. Remove the external working force while retaining the installed clamp condition. Record the unloaded displacement from the same datum.
4. Calculate residual set from the seated baseline. Compare each specimen with the limit of {limit:g} mm and record any slip, damage or setup deviation.

| Specimen | ID | Seated reading (mm) | Peak force (N) | Unloaded reading (mm) | Residual set (mm) | Pass/fail and notes |
|---|---|---|---|---|---|---|
{samples}

Attach the instrument trace, setup record, photos and any deviation disposition. Record the reviewed result in M7 against DVP-11-UTM-RIG, criterion `working_residual`.
"""
