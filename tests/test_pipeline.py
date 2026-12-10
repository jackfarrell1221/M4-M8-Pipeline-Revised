"""Automated unit and integration checks for VAIPER M4-M8."""

from __future__ import annotations

import tempfile
import unittest
import hashlib
import json
from pathlib import Path
from unittest.mock import patch

from modules.m4_concepts.nl_editor import apply_nl_parameter_edit
from modules.m4_concepts.templates import default_rear_inboard_concepts, generate_concept
from modules.m4_concepts.topo_opt import run_topology_load_path
from modules.m4_concepts.dfm_check import check_concept_dfm
from modules.m5_screening.screener import screen_concepts
from modules.m6_dfmea.dfmea_generator import calculate_action_priority, generate_dfmea
from modules.m7_dvp.dvp_generator import generate_dvp_from_spec
from modules.m8_cae_prep.deck_builder import build_calculix_deck
from modules.m8_cae_prep.ccx_runner import parse_ccx_dat, evaluate_acceptance, run_calculix_deck
from schemas.pipeline import AcceptanceCheck, MeshQualityReport
from workbench.assistant import answer
from orchestrator import review_is_approved, run_m4_to_m8_pipeline
from workbench.server import refresh_manifest_artifact


class TestM4ToM8Pipeline(unittest.TestCase):
    def test_gate_decision_contract_and_dfm_missing_measurements_fail_closed(self) -> None:
        self.assertTrue(review_is_approved({"decision": "reviewed", "engineer": "Reviewer"}))
        self.assertFalse(review_is_approved({"decision": "needs_changes"}))
        self.assertTrue(review_is_approved({"approved": True}))
        result = check_concept_dfm(
            params=default_rear_inboard_concepts()[0], mass_g=100.0, bbox_mm=(100.0, 50.0, 60.0),
        )
        self.assertFalse(result.passed)
        self.assertIn("Tool access clearance", result.unevaluated_checks)
        self.assertEqual(len(result.unevaluated_checks), 4)

    def test_failed_pipeline_finalizes_manifest_and_edited_artifact_hash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run"
            run_dir.mkdir()
            manifest = {"status": "RUNNING", "artifacts": []}
            (run_dir / "run_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            with patch("orchestrator._run_m4_to_m8_pipeline", side_effect=RuntimeError("fixture failure")):
                with self.assertRaisesRegex(RuntimeError, "fixture failure"):
                    run_m4_to_m8_pipeline(run_dir=run_dir)
            failed = json.loads((run_dir / "run_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(failed["status"], "FAILED")

            edited = run_dir / "edited.json"
            edited.write_text("{}", encoding="utf-8")
            refresh_manifest_artifact(run_dir, edited)
            refreshed = json.loads((run_dir / "run_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(refreshed["artifacts"][0]["path"], "edited.json")
            self.assertEqual(len(refreshed["artifacts"][0]["sha256"]), 64)

    def test_manifest_reconciles_mixed_separators_and_keeps_archived_hash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            edited = run / "m7_dvp" / "dvp_package.json"
            edited.parent.mkdir()
            edited.write_bytes(b"updated DVP")
            deck = run / "m8_cae" / "work.inp"
            deck.parent.mkdir()
            deck.write_bytes(b"current deck")
            old_hash = hashlib.sha256(b"old deck").hexdigest()
            deck_hash = hashlib.sha256(deck.read_bytes()).hexdigest()
            archive = "m8_cae/prior_decks/old.inp"
            manifest_path = run / "run_manifest.json"
            manifest_path.write_text(json.dumps({"artifacts": [
                {"path": r"m7_dvp\dvp_package.json", "sha256": "previous"},
                {"path": "m7_dvp/dvp_package.json", "sha256": "also previous"},
                {"path": "m8_cae/work.inp", "sha256": deck_hash},
                {"path": r"m8_cae\work.inp", "sha256": old_hash},
                {"path": archive, "sha256": old_hash},
            ]}), encoding="utf-8")
            refresh_manifest_artifact(run, edited)
            expected = [
                {"path": "m7_dvp/dvp_package.json", "sha256": hashlib.sha256(edited.read_bytes()).hexdigest()},
                {"path": "m8_cae/work.inp", "sha256": deck_hash},
                {"path": archive, "sha256": old_hash},
            ]
            self.assertEqual(json.loads(manifest_path.read_text(encoding="utf-8"))["artifacts"], expected)
            refresh_manifest_artifact(run, edited)
            self.assertEqual(json.loads(manifest_path.read_text(encoding="utf-8"))["artifacts"], expected)

    def test_all_concepts_and_dfm_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            results = [generate_concept(p, out_dir=tmp_dir) for p in default_rear_inboard_concepts()]
            by_id = {a.parameters.concept_id: (a, d) for a, d in results}

            self.assertTrue(by_id["C1_hat_rib_2p5"][1].passed)
            self.assertFalse(by_id["C2_hat_heavy_3p0"][1].passed)
            self.assertTrue(by_id["C3_flanged_L_2p5"][1].passed)
            self.assertTrue(by_id["C4_u_channel_2p6"][1].passed)
            self.assertTrue(by_id["C5_gusseted_L_2p8"][1].passed)

            # Verify M5 recommends a passing concept that meets stiffness/modal gates over plain flanged_L
            scr = screen_concepts(results, out_dir=tmp_dir / "m5")
            self.assertIn(scr.recommended_concept_id, {"C1_hat_rib_2p5", "C4_u_channel_2p6", "C5_gusseted_L_2p8"})

    def test_nl_parameter_editor(self) -> None:
        base = default_rear_inboard_concepts()[0]
        updated, _, _ = apply_nl_parameter_edit(base, "raise height to 64 mm")
        self.assertEqual(updated.height_mm, 64.0)
        with self.assertRaises(Exception):
            apply_nl_parameter_edit(base, "raise height to 250 mm")  # exceeds 100 mm Pydantic bound

    def test_workbench_chat_applies_explicit_edits_and_keeps_questions_read_only(self) -> None:
        context = {"active_concept": {"draft_dimensions_mm": {"height_mm": 55.0, "thickness_mm": 2.5}}}
        # A model can emit a partial edit or propose an update while answering a question.
        with patch("workbench.assistant.call_model", return_value='{"reply":"Draft ready","updates":{"thickness_mm":2.7}}'):
            edit = answer([{"role": "user", "content": "Raise the riser height to 58 mm and the sheet thickness to 2.7 mm."}], context)
            question = answer([{"role": "user", "content": "What is the current sheet thickness?"}], context)
        self.assertEqual(edit["updates"], {"height_mm": 58.0, "thickness_mm": 2.7})
        self.assertEqual(question["updates"], {})

    def test_topology_opt_png(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            img = run_topology_load_path(Path(tmp) / "load_path.png", nelx=24, nely=14, n_iters=8)
            self.assertTrue(img.exists())
            self.assertGreater(img.stat().st_size, 1000)

    def test_workbench_fallback_answers_a_verification_question(self) -> None:
        with patch("workbench.assistant.call_model", side_effect=RuntimeError("Model unavailable")):
            result = answer([{"role": "user", "content": "What stage builds the verification plan?"}], {})
            status = answer([{"role": "user", "content": "What is the status of srb-per-001?"}],
                            {"RTM_statuses": {"SRB-PER-001": "EVALUATED"}})
        self.assertEqual(result["mode"], "fallback")
        self.assertTrue(result["reply"].startswith("M7 builds the verification plan"))
        self.assertEqual(result["updates"], {})
        self.assertEqual(status["reply"], "SRB-PER-001 is Evaluated in the saved M7 RTM.")
        self.assertEqual(status["updates"], {})

    def test_dfmea_dvp_and_deck_builder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            c1, _ = generate_concept(default_rear_inboard_concepts()[0], out_dir=tmp_dir)
            dfmea = generate_dfmea(c1, out_dir=tmp_dir / "m6")
            self.assertGreaterEqual(len(dfmea), 8)
            self.assertEqual(calculate_action_priority(10, 5, 5), "H")
            self.assertEqual(calculate_action_priority(3, 2, 2), "L")

            dvp = generate_dvp_from_spec(dfmea_rows=dfmea, out_dir=tmp_dir / "m7")
            self.assertTrue((tmp_dir / "m7" / "rtm_v1.sdoc").exists())
            self.assertEqual(len(dvp.cae_load_cases), 8)
            self.assertEqual(dvp.requirements.keys(), dvp.rtm_links.keys())
            self.assertEqual(len(dvp.rtm_links), 94)
            self.assertEqual(dvp.dfmea_links["DFMEA-03"], ["DVP-13-SLED"])
            external_cases = {case_id for plan in dvp.planned_verification for case_id in plan.load_case_ids}
            self.assertTrue({"LC5", "LC6"}.issubset(external_cases))
            self.assertNotIn("PER_MISUSE", {case.load_case_id for case in dvp.cae_load_cases})
            self.assertEqual(dvp.source_revision, "B")
            self.assertIn("LC3", {case.load_case_id for case in dvp.physical_tests})
            self.assertIn("SRB-SAF-001", dvp.rtm_links)

            lc4 = next(c for c in dvp.cae_load_cases if c.load_case_id == "LC4")
            self.assertEqual(lc4.force_vector_N, (9192.39, 0.0, 9192.39))
            self.assertEqual(lc4.acceptance_status, "INCOMPLETE")
            dummy_rep = MeshQualityReport(
                concept_id=c1.parameters.concept_id,
                mesh_file="mesh.inp",
                element_type="C3D10",
                node_count=100,
                element_count=50,
                min_jacobian=0.3,
                max_aspect_ratio=3.0,
                sop_compliant=True,
            )
            deck = build_calculix_deck(
                dvp_case=lc4,
                concept_id=c1.parameters.concept_id,
                mesh_inp_path=tmp_dir / "mesh.inp",
                sets_inp_path=tmp_dir / "sets.inp",
                tagged_regions=c1.tagged_regions,
                mesh_report=dummy_rep,
                out_inp_path=tmp_dir / "lc4.inp",
            )
            text = Path(deck.inp_path).read_text(encoding="utf-8")
            self.assertIn("ROT NODE=900003", text)
            self.assertIn("MATERIAL_MODEL_STATUS: UNVALIDATED", text)
            self.assertNotIn("*PLASTIC", text)
            blocked = run_calculix_deck(Path(deck.inp_path))
            self.assertEqual(blocked.engineering_validity, "EXPLORATORY_UNVALIDATED_MATERIAL")
            self.assertEqual(blocked.acceptance_status, "NOT_EVALUATED")

            modal = next(c for c in dvp.cae_load_cases if c.analysis_type == "modal")
            sets = tmp_dir / "sets.inp"
            sets.write_text(
                "*NSET, NSET=NSET_FLOOR_PAD_BOTTOM\n70, 71, 72\n"
                "*NSET, NSET=NSET_FLOOR_COUPLED\n70\n"
                "*NSET, NSET=NSET_TRACK_COUPLED\n72\n",
                encoding="utf-8",
            )
            modal_deck = build_calculix_deck(
                dvp_case=modal,
                concept_id=c1.parameters.concept_id,
                mesh_inp_path=tmp_dir / "mesh.inp",
                sets_inp_path=tmp_dir / "sets.inp",
                tagged_regions=c1.tagged_regions,
                mesh_report=dummy_rep,
                out_inp_path=tmp_dir / "modal.inp",
            )
            modal_text = Path(modal_deck.inp_path).read_text(encoding="utf-8")
            self.assertIn("900005,", modal_text)
            self.assertIn("*EQUATION", modal_text)
            self.assertIn("FIXTURE_MODEL_STATUS: IDEALIZED_RIGID_COUPLINGS", modal_text)
            self.assertIn("*NSET, NSET=NSET_FLOOR_PAD_SUPPORT\n71\n", modal_text)
            self.assertIn("NSET_FLOOR_PAD_SUPPORT, 3, 3, 0.0", modal_text)
            self.assertNotIn("NSET_FLOOR_PAD_BOTTOM, 3, 3", modal_text)
            work = next(case for case in dvp.cae_load_cases if case.load_case_id == "PER_WORK")
            work_deck = build_calculix_deck(work, c1.parameters.concept_id, tmp_dir / "mesh.inp", sets,
                                           c1.tagged_regions, dummy_rep, tmp_dir / "working.inp")
            loaded, unloaded, end = Path(work_deck.inp_path).read_text(encoding="utf-8").split("*END STEP")
            self.assertIn("900002, 3, -250.00", loaded)
            self.assertIn("*CLOAD, OP=NEW\n900002, 3, 0.0", unloaded)
            self.assertIn("*NODE PRINT, NSET=NSET_TRACK_UNLOAD_REF", unloaded)
            self.assertFalse(end.strip())

    def test_calculix_dat_result_parser_and_acceptance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dat = Path(tmp) / "sample.dat"
            dat.write_text(
                " displacements (vx,vy,vz) for set NSET_TRACK_REF\n"
                " 900002 1.0E-2 0.0E+0 2.0E-2\n\n"
                " stresses (elem, integ.pnt.,sxx,syy,szz,sxy,sxz,syz)\n"
                " 1 1 1.0E+2 0.0 0.0 0.0 0.0 0.0\n\n"
                " equivalent plastic strain (elem, integ.pnt.,peeq)\n"
                " 1 1 2.5E-3\n\n",
                encoding="utf-8",
            )
            freqs, displacement, vm, peeq = parse_ccx_dat(dat)
            self.assertEqual(freqs, [])
            self.assertEqual(displacement, (0.01, 0.0, 0.02))
            self.assertEqual(vm, 100.0)
            self.assertEqual(peeq, 0.0025)
            check = {
                "metric": "max_von_mises_MPa", "operator": "<", "limit": 355.0, "unit": "MPa"
            }
            status, result = evaluate_acceptance(
                [AcceptanceCheck.model_validate(check)], completed=True, frequencies_hz=freqs,
                displacement_mm=displacement, max_von_mises_MPa=vm, force_vector_N=None,
            )
            self.assertEqual(status, "PASS")
            self.assertEqual(result[0]["status"], "PASS")

    def test_calculix_reads_modal_frequencies_only_from_eigenvalue_table(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dat = Path(tmp) / "modal.dat"
            dat.write_text(
                "  E I G E N V A L U E   O U T P U T\n\n"
                " MODE NO    EIGENVALUE                     FREQUENCY\n"
                "                              REAL PART            IMAGINARY PART\n"
                "                         (RAD/TIME) (CYCLES/TIME)     (RAD/TIME)\n\n"
                "   1   1.579D+04   1.257D+02   2.000D+01   0.000D+00\n"
                "   2   9.870D+04   3.142D+02   5.000D+01   0.000D+00\n\n"
                " displacements (vx,vy,vz) for set NSET_TRACK_REF\n"
                " 900002 0.1E-2 0.0E+0 0.2E-2\n",
                encoding="utf-8",
            )
            self.assertEqual(parse_ccx_dat(dat)[0], [20.0, 50.0])

    def test_working_load_checks_actual_unloaded_displacement(self) -> None:
        import os
        from subprocess import CompletedProcess
        from time import time

        with tempfile.TemporaryDirectory() as directory:
            deck = Path(directory) / "working.inp"
            deck.write_text("*NODE PRINT, NSET=NSET_TRACK_UNLOAD_REF\n", encoding="utf-8")
            work = next(case for case in generate_dvp_from_spec().cae_load_cases if case.load_case_id == "PER_WORK")
            loaded = (
                " S T E P 1\n displacements (vx,vy,vz) for set NSET_TRACK_REF and time 1.0\n\n"
                " 900002 0.0 0.0 -0.25\n"
                " stresses (elem, integ.pnt.,sxx,syy,szz,sxy,sxz,syz)\n"
                " 1 1 1.0E+2 0.0 0.0 0.0 0.0 0.0\n"
            )
            unloading = (
                " S T E P 2\n displacements (vx,vy,vz) for set NSET_TRACK_UNLOAD_REF and time 2.0\n\n"
                " 900002 0.03 0.04 0.0\n"
            )
            for after_load, expected in ((unloading, "PASS"), ("", "NOT_AVAILABLE")):
                def solve(*args, **kwargs):
                    deck.with_suffix(".dat").write_text(loaded + after_load, encoding="utf-8")
                    deck.with_suffix(".frd").touch()
                    timestamp = time() + 1
                    for suffix in (".dat", ".frd"):
                        os.utime(deck.with_suffix(suffix), (timestamp, timestamp))
                    return CompletedProcess(args, 0, stdout="", stderr="")
                with patch("modules.m8_cae_prep.ccx_runner.find_ccx_binary", return_value="ccx"), \
                     patch("modules.m8_cae_prep.ccx_runner.subprocess.run", side_effect=solve):
                    result = run_calculix_deck(deck, acceptance_checks=work.acceptance_checks,
                                               allow_unvalidated_material=True)
                self.assertEqual(result.max_displacement_mm, 0.25)
                self.assertEqual(result.residual_displacement_mm, 0.05 if after_load else None)
                self.assertEqual(result.acceptance_results[-1]["status"], expected)

    def test_m5_screening_contract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            artifact, dfm = generate_concept(default_rear_inboard_concepts()[0], out_dir=Path(tmp))
            with patch(
                "modules.m5_screening.screener.run_coarse_c3d10_fea",
                return_value=(200.0, 25.0, 6.0, 3.0, "test_fixture"),
            ):
                result = screen_concepts([(artifact, dfm)], out_dir=Path(tmp) / "screen")
            self.assertEqual(result.selected_concept_id, artifact.parameters.concept_id)
            self.assertEqual(result.scores[0].gate_status, "ELIGIBLE")
            self.assertEqual(result.scores[0].gate_checks[2].margin, 155.0)
            self.assertTrue(any("Screening weights are loaded" in note for note in result.methodology_notes))
            self.assertGreater(result.scores[0].weighted_score, 0.0)
            self.assertEqual(result.scores[0].coarse_stress_statistic, "99.5th percentile von Mises")
            self.assertTrue(result.scores[0].coarse_analysis_method)
            self.assertIsNone(result.scores[0].mesh_sensitivity)

            with patch("modules.m5_screening.screener.run_coarse_c3d10_fea", side_effect=[
                (200.0, 20.04, 6.0, 3.0, "baseline"),
                (200.0, 19.9997, 6.0, 3.0, "comparison"),
            ]) as solver:
                sensitive = screen_concepts([(artifact, dfm)], out_dir=Path(tmp) / "sensitive")
            self.assertEqual(solver.call_args.kwargs, {"mesh_size_mm": 3.6})
            score = sensitive.scores[0]
            self.assertEqual(score.gate_status, "ELIGIBLE")
            self.assertEqual(score.mesh_sensitivity.status, "OUTCOME_CHANGED")
            self.assertEqual(score.mesh_sensitivity.changed_checks, ["Single-foot first mode"])
            self.assertEqual(score.mesh_sensitivity.checks[-1].value, 19.9997)
            self.assertIn("Review the comparison mesh", sensitive.selection_rationale)

            with patch("modules.m5_screening.screener.run_coarse_c3d10_fea",
                       return_value=(355.0, 25.0, 6.0, 3.0, "test_fixture")):
                failed = screen_concepts([(artifact, dfm)], out_dir=Path(tmp) / "failed")
            self.assertEqual(failed.scores[0].gate_status, "FLAGGED")
            self.assertIsNone(failed.recommended_concept_id)
            self.assertIsNone(failed.selected_concept_id)

            skipped_dfm = dfm.model_copy(update={"passed": False, "violations": [], "unevaluated_checks": ["Missing geometry"]})
            with patch("modules.m5_screening.screener.run_coarse_c3d10_fea") as solver:
                skipped = screen_concepts([(artifact, skipped_dfm)], out_dir=Path(tmp) / "skipped")
            solver.assert_not_called()
            self.assertEqual(skipped.scores[0].gate_status, "NOT_EVALUATED")
            self.assertIsNone(skipped.scores[0].weighted_score)
            self.assertIsNone(skipped.scores[0].coarse_max_von_mises_MPa)


if __name__ == "__main__":
    unittest.main()

