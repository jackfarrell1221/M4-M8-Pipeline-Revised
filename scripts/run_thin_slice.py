"""End-to-end thin slice: M4 parametric CAD + DFM -> M8 Gmsh C3D10 + CalculiX decks."""

from __future__ import annotations

from pathlib import Path

from modules.m4_concepts.templates import default_rear_inboard_concepts, generate_concept
from modules.m8_cae_prep.deck_builder import build_calculix_deck
from modules.m8_cae_prep.mesher import mesh_step_for_calculix
from modules.m7_dvp.dvp_generator import generate_dvp_from_spec


def main() -> None:
    run_dir = Path("runs/thin_slice_01")
    cad_dir = run_dir / "m4_cad"
    cae_dir = run_dir / "m8_cae"

    print("=== M4: Generating rear-inboard concepts + DFM checks ===")
    passing_artifacts = []
    for params in default_rear_inboard_concepts():
        artifact, dfm = generate_concept(params, out_dir=cad_dir)
        status = "PASS" if dfm.passed else f"FAIL ({dfm.violations})"
        print(
            f"  [{params.concept_id}] mass={artifact.mass_g:.1f} g | "
            f"bbox={artifact.bbox_mm} mm | DFM={status}"
        )
        if dfm.warnings:
            print(f"    warnings: {dfm.warnings}")
        if dfm.passed:
            passing_artifacts.append(artifact)

    if not passing_artifacts:
        raise RuntimeError("No concepts passed DFM checks!")

    # Pick first passing concept for M8 thin slice
    target = passing_artifacts[0]
    cid = target.parameters.concept_id
    print(f"\n=== M8: Meshing {cid} with Gmsh (C3D10) ===")
    mesh_inp, sets_inp, mesh_report = mesh_step_for_calculix(
        concept_id=cid,
        step_path=Path(target.step_path),
        tagged_regions=target.tagged_regions,
        out_dir=cae_dir,
        coarse=False,  # detailed 2.0 mm SOP mesh
        sheet_thickness_mm=target.parameters.thickness_mm,
        inside_bend_radius_mm=target.parameters.inside_bend_radius_mm,
    )
    print(
        f"  nodes={mesh_report.node_count}, elems={mesh_report.element_count}, "
        f"min_jacobian={mesh_report.min_jacobian}, max_AR={mesh_report.max_aspect_ratio}, "
        f"SOP_compliant={mesh_report.sop_compliant}"
    )
    if mesh_report.sop_deviations:
        print(f"  SOP deviations: {mesh_report.sop_deviations}")

    dvp_cases = generate_dvp_from_spec().cae_load_cases
    selected_cases = [case for case in dvp_cases if case.load_case_id in {"LC4", "PER_MODAL"}]

    print("\n=== M8: Generating CalculiX .inp solver decks ===")
    for dvp in selected_cases:
        out_inp = cae_dir / f"{cid}_{dvp.load_case_id}.inp"
        deck = build_calculix_deck(
            dvp_case=dvp,
            concept_id=cid,
            mesh_inp_path=mesh_inp,
            sets_inp_path=sets_inp,
            tagged_regions=target.tagged_regions,
            mesh_report=mesh_report,
            out_inp_path=out_inp,
        )
        print(f"  wrote {deck.inp_path}")


if __name__ == "__main__":
    main()

