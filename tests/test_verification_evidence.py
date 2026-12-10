import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from modules.m7_dvp.evidence import EvidenceSubmission, evidence_view, read_plan, record_report, solve_and_record
from modules.m7_dvp.dvp_generator import generate_dvp_from_spec
from modules.m8_cae_prep.ccx_runner import CcxRunResult
from workbench.server import run_detail, workbench_artifacts
from tests.test_m8_preflight import write_preflight_deck


class TestVerificationEvidence(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.run = Path(workspace.name)
        generate_dvp_from_spec(out_dir=self.run / "m7_dvp")

    def status(self, req_id):
        plan, digest = read_plan(self.run)
        return evidence_view(self.run, plan, digest)["requirements"][req_id]["status"]

    def test_single_foot_screening_does_not_replace_or_block_system_signoff(self):
        req = "SRB-PER-006"
        base = {"requirement_id": req, "recorded_by": "Test fixture", "observed_result": "Synthetic result",
                "report_reference": "QA-TEST-01"}
        with self.assertRaisesRegex(ValueError, "deck is for screening"):
            record_report(self.run, EvidenceSubmission(activity_id="DVP-06-MODAL",
                          criterion_id="first_frequency_Hz", outcome="PASSED", **base))
        record_report(self.run, EvidenceSubmission(activity_id="DVP-06-MODAL", outcome="FAILED", **base))
        plan, digest = read_plan(self.run)
        entry = evidence_view(self.run, plan, digest)["requirements"][req]
        self.assertFalse(entry["criteria"][0]["required"])
        self.assertNotEqual(entry["status"], "FAILED")
        self.assertFalse(entry["can_sign_off"])
        proof = record_report(self.run, EvidenceSubmission(activity_id="DVP-06-SEAT", criterion_id="procedure",
                              outcome="PASSED", **base))
        approval = record_report(self.run, EvidenceSubmission(activity_id="DVP-06-SEAT", outcome="PASSED",
                                  closes_requirement=True, **base))
        self.assertEqual(approval["sign_off_evidence_ids"], [proof["id"]])
        self.assertEqual(self.status(req), "PASSED")

    def record_fatigue_criteria(self, fields):
        return [
            record_report(self.run, EvidenceSubmission(**fields, criterion_id="fatigue_crack_inspection")),
            record_report(self.run, EvidenceSubmission(**{
                **fields, "activity_id": "DVP-07-FATIGUE-ANALYSIS", "criterion_id": "procedure",
                "outcome": "NOT_APPLICABLE", "observed_result": "Approved test-only route for this fixture.",
            })),
        ]

    def test_report_scope_closure_failure_and_changed_plan(self):
        req = "SRB-PER-002"
        fields = dict(
            activity_id="DVP-12-FATIGUE", requirement_id=req, outcome="PASSED",
            recorded_by="Test engineer", report_reference="RPT-01",
            observed_result="100,000 cycles with no crack detected at 0.5 mm sensitivity.",
        )
        self.assertEqual(self.status(req), "PLANNED")
        with self.assertRaisesRegex(ValueError, "not linked"):
            record_report(self.run, EvidenceSubmission(**{**fields, "requirement_id": "SRB-REG-001"}))
        summary = record_report(self.run, EvidenceSubmission(**fields))
        with self.assertRaisesRegex(ValueError, "every linked criterion"):
            record_report(self.run, EvidenceSubmission(**fields, closes_requirement=True))
        # Loading a record written before criterion-level sign-off must also fail closed.
        (self.run / summary["file"]).write_text(json.dumps({**summary, "closes_requirement": True}), encoding="utf-8")
        self.assertEqual(self.status(req), "EVALUATED")
        criteria = self.record_fatigue_criteria(fields)
        self.assertEqual(self.status(req), "EVALUATED")
        passed = record_report(self.run, EvidenceSubmission(**fields, closes_requirement=True))
        self.assertEqual(self.status(req), "PASSED")
        self.assertCountEqual(passed["sign_off_evidence_ids"], [item["id"] for item in criteria])
        self.assertEqual(self.status("SRB-PER-003"), "PLANNED")
        self.assertIn(passed["file"], workbench_artifacts(self.run))
        record_report(self.run, EvidenceSubmission(**{**fields, "outcome": "FAILED"}))
        record_report(self.run, EvidenceSubmission(**{**fields, "outcome": "BLOCKED"}))
        self.assertEqual(self.status(req), "FAILED")
        plan_path = self.run / "m7_dvp" / "dvp_package.json"
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        plan["source_revision"] = "C"
        plan_path.write_text(json.dumps(plan), encoding="utf-8")
        self.assertEqual(self.status(req), "PLANNED")
        self.assertTrue(run_detail(self.run, active=False)["evidence"]["records"][passed["id"]]["stale"])

    def test_calculix_attempt_links_actual_case_without_closing_requirement(self):
        mesh = self.run / "m8_cae"
        mesh.mkdir()
        (mesh / "mesh_report.json").write_text('{"concept_id":"C5"}', encoding="utf-8")
        write_preflight_deck(mesh)
        with patch("modules.m7_dvp.evidence.run_calculix_deck") as solver:
            solver.return_value = CcxRunResult(job_name="C5_PER_WORK", ccx_available=False, message="No solver")
            blocked = solve_and_record(self.run, "DVP-04-WORK", allow_exploratory=True)
            self.assertEqual(self.status("SRB-PER-001"), "BLOCKED")
            self.assertEqual(blocked["requirement_ids"], ["SRB-PER-001"])
            self.assertEqual(solver.call_args.kwargs["acceptance_checks"][0].limit, 355.0)

            def solved(deck, **kwargs):
                deck.with_suffix(".dat").write_text("Solver output", encoding="utf-8")
                return CcxRunResult(job_name=deck.stem, ccx_available=True, completed=True, acceptance_status="EXPLORATORY_ONLY")

            solver.side_effect = solved
            evidence = solve_and_record(self.run, "DVP-04-WORK", allow_exploratory=True)
        self.assertEqual(self.status("SRB-PER-001"), "EVALUATED")
        self.assertEqual(len(evidence["inputs"]), 3)
        self.assertIn(evidence["output_files"][0], workbench_artifacts(self.run))
        self.assertFalse((mesh / "C5_PER_WORK.dat").exists())

    def test_working_load_verification_requires_approved_inputs_and_assembly(self):
        mesh = self.run / "m8_cae"
        mesh.mkdir()
        (mesh / "mesh_report.json").write_text('{"concept_id":"C5"}', encoding="utf-8")
        write_preflight_deck(mesh)
        with patch("modules.m7_dvp.evidence.run_calculix_deck") as solver:
            record = solve_and_record(self.run, "DVP-04-WORK")
        solver.assert_not_called()
        self.assertEqual(record["preflight"]["status"], "PASS")
        self.assertEqual(record["outcome"], "BLOCKED")
        self.assertIn("track_joint", record["working_load_readiness"]["missing"])

    def test_changed_deck_mesh_or_node_sets_stale_saved_solver_evidence(self):
        mesh = self.run / "m8_cae"
        mesh.mkdir()
        (mesh / "mesh_report.json").write_text('{"concept_id":"C5"}', encoding="utf-8")
        write_preflight_deck(mesh)
        result = CcxRunResult(job_name="C5_PER_WORK", ccx_available=True, completed=True,
                              max_von_mises_MPa=72.67, acceptance_status="EXPLORATORY_ONLY",
                              acceptance_results=[{"metric": "max_von_mises_MPa", "value": 72.67, "status": "PASS"}])
        with patch("modules.m7_dvp.evidence.run_calculix_deck", return_value=result):
            saved = solve_and_record(self.run, "DVP-04-WORK", allow_exploratory=True)
            for name in ("C5_PER_WORK.inp", "C5_mesh.inp", "C5_sets.inp"):
                with self.subTest(input=name):
                    self.assertEqual(self.status("SRB-PER-001"), "EVALUATED")
                    path = mesh / name
                    original = path.read_bytes()
                    path.write_bytes(original + b"\n** input edited\n")
                    view = run_detail(self.run, active=False)["evidence"]
                    old = view["records"][saved["id"]]
                    self.assertEqual(old["stale_reason"], "Earlier model")
                    self.assertEqual(old["solver_result"]["max_von_mises_MPa"], 72.67)
                    requirement = view["requirements"]["SRB-PER-001"]
                    self.assertEqual(requirement["status"], "RERUN_NEEDED")
                    stress = next(item for item in requirement["criteria"] if item["id"] == "max_von_mises_MPa")
                    self.assertEqual(stress["status"], "RERUN_NEEDED")
                    self.assertIsNone(stress["result"])
                    path.write_bytes(original)
            unused_lines = mesh / "C5_PER_WORK.inp"
            with unused_lines.open("a", encoding="utf-8") as stream:
                stream.write("\n** revised deck for the rerun\n")
            fresh = solve_and_record(self.run, "DVP-04-WORK", allow_exploratory=True)
        self.assertNotEqual(saved["inputs"], fresh["inputs"])
        self.assertEqual(self.status("SRB-PER-001"), "EVALUATED")

    def test_elastic_working_load_keeps_zero_measurement_without_a_residual_pass(self):
        mesh = self.run / "m8_cae"
        mesh.mkdir()
        (mesh / "mesh_report.json").write_text('{"concept_id":"C5"}', encoding="utf-8")
        deck = write_preflight_deck(mesh)
        deck.write_text(deck.read_text(encoding="utf-8") + "\n*ELASTIC\n210000,0.3\n", encoding="utf-8")
        result = CcxRunResult(
            job_name="C5_PER_WORK", ccx_available=True, completed=True,
            material_status="UNVALIDATED", acceptance_status="EXPLORATORY_ONLY",
            residual_displacement_mm=0.0,
            acceptance_results=[
                {"metric": "max_von_mises_MPa", "value": 72.67, "status": "PASS"},
                {"metric": "residual_displacement_mm", "value": 0.0, "status": "PASS"},
            ],
        )
        with patch("modules.m7_dvp.evidence.run_calculix_deck", return_value=result):
            record = solve_and_record(self.run, "DVP-04-WORK", allow_exploratory=True)
        self.assertTrue(record["solver_result"]["elastic_only"])
        self.assertEqual(record["solver_result"]["acceptance_results"][1]["status"], "NOT_EVALUATED")

        # Simulate a saved record from before M7 checked the material response.
        record["solver_result"] = result.model_dump(mode="json")
        path = self.run / record["file"]
        path.write_text(json.dumps(record), encoding="utf-8")
        saved = path.read_bytes()
        plan, digest = read_plan(self.run)
        view = evidence_view(self.run, plan, digest)
        state = view["requirements"]["SRB-PER-001"]
        criteria = {item["id"]: item for item in state["criteria"]}
        residual = criteria["residual_displacement_mm"]
        self.assertEqual(residual["status"], "NOT_EVALUATED")
        self.assertEqual(residual["result"]["value"], 0.0)
        self.assertIn("elastic material", residual["result"]["reason"])
        self.assertEqual(criteria["max_von_mises_MPa"]["result"]["status"], "PASS")
        self.assertEqual(criteria["working_residual"]["status"], "PLANNED")
        self.assertEqual(state["status"], "EVALUATED")
        self.assertFalse(state["can_sign_off"])
        self.assertEqual(path.read_bytes(), saved)

    def test_constraint_preflight_blocks_calculix_before_launch(self):
        mesh = self.run / "m8_cae"
        mesh.mkdir()
        (mesh / "mesh_report.json").write_text('{"concept_id":"C5"}', encoding="utf-8")
        deck = write_preflight_deck(mesh)
        deck.write_text(deck.read_text(encoding="utf-8").replace("PAD,3,3,0", "1,3,3,0"), encoding="utf-8")
        with patch("modules.m7_dvp.evidence.run_calculix_deck") as solver:
            record = solve_and_record(self.run, "DVP-04-WORK")
        solver.assert_not_called()
        self.assertEqual(record["outcome"], "BLOCKED")
        self.assertEqual(record["preflight"]["status"], "FAIL")
        self.assertIn("dependent DOFs", record["observed_result"])

    def test_archived_plan_keeps_evidence_for_unchanged_activities(self):
        fields = dict(
            activity_id="DVP-12-FATIGUE", requirement_id="SRB-PER-002", outcome="PASSED",
            recorded_by="Test engineer", report_reference="RPT-02",
            observed_result="100,000 cycles with no crack detected.",
        )
        self.record_fatigue_criteria(fields)
        record = record_report(self.run, EvidenceSubmission(**fields, closes_requirement=True))
        plan_path = self.run / "m7_dvp" / "dvp_package.json"
        archive = plan_path.parent / "plan_history" / f"{record['plan_sha256']}.json"
        archive.parent.mkdir()
        archive.write_bytes(plan_path.read_bytes())
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        plan["cae_load_cases"][0]["name"] = "Working load and unloading"
        plan_path.write_text(json.dumps(plan), encoding="utf-8")
        self.assertEqual(self.status("SRB-PER-002"), "PASSED")
        physical = next(case for case in plan["physical_tests"] if case["dvp_id"] == "DVP-12-FATIGUE")
        physical["acceptance_criterion"] += " Revised criterion."
        plan_path.write_text(json.dumps(plan), encoding="utf-8")
        self.assertEqual(self.status("SRB-PER-002"), "EVALUATED")

    def test_changed_criterion_disposition_requires_new_sign_off(self):
        fields = dict(activity_id="DVP-12-FATIGUE", requirement_id="SRB-PER-002", outcome="PASSED",
                      recorded_by="Test engineer", report_reference="RPT-03", observed_result="No cracks.")
        with self.assertRaisesRegex(ValueError, "individual criterion"):
            EvidenceSubmission(**{**fields, "outcome": "NOT_APPLICABLE"})
        self.record_fatigue_criteria(fields)
        record_report(self.run, EvidenceSubmission(**fields, closes_requirement=True))
        record_report(self.run, EvidenceSubmission(**fields, criterion_id="fatigue_crack_inspection"))
        self.assertEqual(self.status("SRB-PER-002"), "EVALUATED")
        record_report(self.run, EvidenceSubmission(**fields, closes_requirement=True))
        self.assertEqual(self.status("SRB-PER-002"), "PASSED")

    def test_individual_physical_criterion_does_not_close_requirement(self):
        fields = dict(activity_id="DVP-11-UTM-RIG", requirement_id="SRB-PER-001",
                      criterion_id="working_residual", outcome="PASSED", recorded_by="Test engineer",
                      report_reference="RIG-001", observed_result="Residual set 0.06 mm after unloading.")
        record_report(self.run, EvidenceSubmission(**fields))
        plan, digest = read_plan(self.run)
        state = evidence_view(self.run, plan, digest)["requirements"]["SRB-PER-001"]
        self.assertEqual(state["status"], "EVALUATED")
        criteria = {criterion["id"]: criterion for criterion in state["criteria"]}
        self.assertEqual(criteria["working_residual"]["status"], "PASSED")
        self.assertEqual(criteria["residual_displacement_mm"]["status"], "PLANNED")
        with self.assertRaisesRegex(ValueError, "cannot close"):
            EvidenceSubmission(**fields, closes_requirement=True)
        with self.assertRaisesRegex(ValueError, "Choose a criterion"):
            record_report(self.run, EvidenceSubmission(**{**fields, "criterion_id": "misuse_residual"}))
