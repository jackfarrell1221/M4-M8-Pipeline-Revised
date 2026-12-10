import json
import tempfile
import unittest
from threading import RLock
from pathlib import Path
from unittest.mock import patch

import yaml

from modules.m4_concepts.templates import default_rear_inboard_concepts
from modules.m7_dvp.dvp_generator import generate_dvp_from_spec
from modules.m7_dvp.evidence import EvidenceSubmission, evidence_view, read_plan, record_report, solve_and_record
from modules.m7_dvp.working_load_test_sheet import working_load_test_sheet
from modules.m8_cae_prep.working_load import (
    ASSEMBLY_DECK, ASSEMBLY_DIR, ASSEMBLY_REVIEW, prepare_minimum_bracket,
    review_assembly, reviewed_assembly, working_load_readiness,
)
from workbench.server import refresh_manifest_artifact, write_json
from workbench.solve_queue import SolveQueue, read_queue


class TestWorkingLoadInputs(unittest.TestCase):
    def test_reviewed_assembly_queue_residual_and_signoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            folder = run / ASSEMBLY_DIR
            folder.mkdir(parents=True)
            (run / "m4_concepts").mkdir()
            concept = next(item for item in default_rear_inboard_concepts() if item.concept_id.startswith("C5"))
            write_json(run / "m8_cae/mesh_report.json", {"concept_id": concept.concept_id})
            write_json(run / f"m4_concepts/{concept.concept_id}_metadata.json", {"parameters": concept.model_dump()})
            generate_dvp_from_spec(out_dir=run / "m7_dvp")
            plan, digest = read_plan(run)
            sheet = working_load_test_sheet(run.name, plan)
            self.assertIn("Use 3 specimens", sheet)
            self.assertIn("250 N vertically downward", sheet)
            self.assertIn("0.1 mm", sheet)
            sop = yaml.safe_load(Path("inputs/cae_sop.yaml").read_text(encoding="utf-8"))
            input_groups = sop["working_load_verification"]
            for group in input_groups.values():
                for name, value in group.items():
                    if value is None:
                        group[name] = "Fixture test reference"
            input_groups["thickness"]["minimum_mm"] = 2.7
            for joint in ("floor_joint", "track_joint"):
                input_groups[joint]["preload_N"] = 10000.0
            sop["material_model"].update(plastic_curve_validated=True,
                plastic_curve_true_stress_MPa_plastic_strain=[[355.0, 0.0], [420.0, 0.02]])
            sop_path = run / "sop.yaml"
            sop_path.write_text(yaml.safe_dump(sop), encoding="utf-8")
            nodes = folder / "reference.inp"
            nodes.write_text("*NODE\n1,0,0,0\n2,0,0,1\n3,0,0,2\n"
                             "*NSET,NSET=NSET_TRACK_SEATED_REF\n2\n*NSET,NSET=NSET_TRACK_REF\n2\n"
                             "*NSET,NSET=NSET_TRACK_UNLOAD_REF\n2\n", encoding="utf-8")
            deck = folder / ASSEMBLY_DECK
            source = ("*INCLUDE,INPUT=reference.inp\n*PLASTIC\n355,0\n420,.02\n*BOUNDARY\n1,1,3\n"
                      "*STEP\n*STATIC\n*CLOAD\n3,3,10000\n*NODE PRINT,NSET=NSET_TRACK_SEATED_REF\nU\n*END STEP\n"
                      "*STEP\n*STATIC\n*CLOAD\n2,3,-250\n*NODE PRINT,NSET=NSET_TRACK_REF\nU\n*END STEP\n"
                      "*STEP\n*STATIC\n*CLOAD,OP=NEW\n3,3,10000\n*NODE PRINT,NSET=NSET_TRACK_UNLOAD_REF\nU\n*END STEP\n")
            deck.write_text(source.replace("3,3,10000\n*NODE PRINT,NSET=NSET_TRACK_UNLOAD_REF",
                                           "3,3,0\n*NODE PRINT,NSET=NSET_TRACK_UNLOAD_REF"), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "changes a seated concentrated load"):
                review_assembly(run, reviewer="QA", reference="Synthetic fixture", force_z=-250, sop_path=sop_path)
            deck.write_text(source, encoding="utf-8")
            review = review_assembly(run, reviewer="QA", reference="Synthetic fixture", force_z=-250, sop_path=sop_path)
            write_json(run / ASSEMBLY_REVIEW, review)

            def reviewed(folder):
                return reviewed_assembly(folder, sop_path)

            def fake_ccx(command, cwd, timeout_s, cancel, log_path):
                model = cwd / ASSEMBLY_DECK
                model.with_suffix(".frd").write_text("Test output", encoding="utf-8")
                model.with_suffix(".dat").write_text(
                    "S T E P 1\n displacements for set NSET_TRACK_SEATED_REF\n2 0 0 -0.2\n"
                    "S T E P 2\n displacements for set NSET_TRACK_REF\n2 0 0 -0.25\n1 1 100 0 0 0 0 0\n"
                    "S T E P 3\n displacements for set NSET_TRACK_UNLOAD_REF\n2 0 0 -0.23\n", encoding="utf-8")
                return 0

            requirement = "SRB-PER-001"
            fields = dict(requirement_id=requirement, outcome="PASSED", recorded_by="QA",
                          report_reference="Synthetic fixture", observed_result="Test fixture result.")
            with patch("modules.m7_dvp.evidence.reviewed_assembly", side_effect=reviewed), patch(
                "workbench.solve_queue.reviewed_assembly", side_effect=reviewed
            ), patch("modules.m8_cae_prep.ccx_runner.find_ccx_binary", return_value="fixture-ccx"), patch(
                "modules.m8_cae_prep.ccx_runner._run_logged", side_effect=fake_ccx
            ):
                with self.assertRaisesRegex(ValueError, "current passing result"):
                    record_report(run, EvidenceSubmission(activity_id="DVP-04-WORK",
                                  criterion_id="residual_displacement_mm", **fields))
                queue = SolveQueue(RLock(), write_json, refresh_manifest_artifact, solve_and_record)
                queue.start(run, ["DVP-04-WORK"], False)
                queue.thread.join(10)
                self.assertFalse(queue.active())
                row = read_queue(run)["decks"][0]
                self.assertEqual(row["status"], "CONVERGED", row.get("detail"))
                view = evidence_view(run, plan, digest)
                result = view["records"][row["record_id"]]["solver_result"]
                self.assertAlmostEqual(result["residual_displacement_mm"], 0.03)
                self.assertFalse(view["requirements"][requirement]["can_sign_off"])
                for criterion in ("residual_displacement_mm", "max_von_mises_MPa"):
                    evaluated = record_report(run, EvidenceSubmission(activity_id="DVP-04-WORK",
                                              criterion_id=criterion, **fields))
                    self.assertEqual(evaluated["source_solver_id"], row["record_id"])
                record_report(run, EvidenceSubmission(activity_id="DVP-11-UTM-RIG",
                              criterion_id="working_residual", **fields))
                record_report(run, EvidenceSubmission(activity_id="DVP-11-UTM-RIG", closes_requirement=True, **fields))
                self.assertEqual(evidence_view(run, plan, digest)["requirements"][requirement]["status"], "PASSED")
                nodes.write_text(nodes.read_text(encoding="utf-8") + "** changed after approval\n", encoding="utf-8")
                self.assertIsNone(reviewed(run))
                view = evidence_view(run, plan, digest)
                self.assertEqual(view["records"][row["record_id"]]["stale_reason"], "Earlier model")
                self.assertEqual(view["requirements"][requirement]["status"], "RERUN_NEEDED")

    def test_thickness_and_coupon_validation_hold_for_assembly_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            concept = next(item for item in default_rear_inboard_concepts() if item.concept_id.startswith("C5"))
            (run / "m8_cae").mkdir()
            (run / "m8_cae" / "mesh_report.json").write_text(json.dumps({"concept_id": concept.concept_id}))
            (run / "m4_concepts").mkdir()
            metadata = run / "m4_concepts" / f"{concept.concept_id}_metadata.json"
            metadata.write_text(json.dumps({"parameters": concept.model_dump(mode="json")}))
            spec = yaml.safe_load(Path("inputs/cae_sop.yaml").read_text(encoding="utf-8"))
            inputs_path = run / "sop.yaml"

            inputs = spec["working_load_verification"]
            for group in inputs.values():
                for name, value in group.items():
                    if value is None:
                        group[name] = "Synthetic engineering reference for input validation"
            inputs["thickness"].update(nominal_mm=concept.thickness_mm, minimum_mm=2.9)
            for joint in ("floor_joint", "track_joint"):
                inputs[joint]["preload_N"] = 1.0
            material = spec["material_model"]
            material.update(plastic_curve_validated=True, plastic_curve_true_stress_MPa_plastic_strain=[
                [355.0, 0.005], [420.0, 0.02],
            ])
            inputs_path.write_text(yaml.safe_dump(spec), encoding="utf-8")
            state = working_load_readiness(run, inputs_path)
            self.assertEqual(state["status"], "INPUTS_MISSING")
            self.assertIsNone(state["minimum_mm"])
            self.assertIn("zero plastic strain", " ".join(state["missing"]["material"]))

            inputs["thickness"]["minimum_mm"] = 2.7
            material["plastic_curve_true_stress_MPa_plastic_strain"][0][1] = 0.0
            inputs_path.write_text(yaml.safe_dump(spec), encoding="utf-8")
            state = working_load_readiness(run, inputs_path)
            self.assertEqual(state["status"], "ASSEMBLY_REQUIRED")
            self.assertEqual(state["missing"], {})
            with patch("modules.m4_concepts.templates.generate_concept") as generate:
                generate.return_value = (type("Artifact", (), {"step_path": run / "minimum.step"})(), None)
                self.assertEqual(prepare_minimum_bracket(run, run, inputs_path), run / "minimum.step")
            self.assertEqual(generate.call_args.args[0].thickness_mm, 2.7)
            self.assertEqual(json.loads(metadata.read_bytes())["parameters"]["thickness_mm"], concept.thickness_mm)
