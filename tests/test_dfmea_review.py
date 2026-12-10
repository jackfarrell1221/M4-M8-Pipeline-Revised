import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from modules.m6_dfmea.review import DfmeaReviewSubmission, propose_review_ratings
from modules.m7_dvp.dvp_generator import generate_dvp_from_spec
from modules.m7_dvp.evidence import EvidenceSubmission, record_report
from workbench.server import WorkbenchServer, run_detail


class TestDfmeaReview(unittest.TestCase):
    def test_joint_slip_suggestion_has_rationale_and_demo_priority(self):
        item = {"item_id": "DFMEA-09", "severity": 8, "failure_effect": "Seat movement"}
        suggestion = propose_review_ratings(item)
        self.assertEqual(
            (suggestion["severity"], suggestion["occurrence"], suggestion["detection"], suggestion["action_priority"]),
            (8, 5, 6, "M"),
        )
        self.assertEqual(suggestion["severity_reason"], "Seat movement")
        self.assertIn("clamp load", suggestion["occurrence_reason"])
        self.assertIn("joint test", suggestion["detection_reason"])
        self.assertIsNone(propose_review_ratings({**item, "item_id": "CUSTOM"}))

    def test_save_revision_links_related_evidence_and_retains_draft(self):
        with tempfile.TemporaryDirectory() as folder:
            run = Path(folder)
            for name in ("m5_screening", "m6_dfmea"):
                (run / name).mkdir()
            (run / "gate_approvals.json").write_text("[]", encoding="utf-8")
            (run / "run_manifest.json").write_text('{"artifacts":[]}', encoding="utf-8")
            (run / "m5_screening" / "screening_result.json").write_text(
                '{"selected_concept_id":"C5"}', encoding="utf-8")
            draft_path = run / "m6_dfmea" / "C5_dfmea.json"
            draft = [{"item_id": "DFMEA-09", "function_and_req_ids": ["SRB-PER-001"], "severity": 8}]
            draft_path.write_text(json.dumps(draft), encoding="utf-8")
            generate_dvp_from_spec(out_dir=run / "m7_dvp")
            fixture = dict(outcome="EVALUATED", recorded_by="QA", report_reference="DEMO",
                           observed_result="Synthetic procedure record.")
            related = record_report(run, EvidenceSubmission(activity_id="DVP-11-UTM-RIG",
                                    requirement_id="SRB-PER-001", **fixture))
            unrelated = record_report(run, EvidenceSubmission(activity_id="DVP-12-FATIGUE",
                                      requirement_id="SRB-PER-002", **fixture))
            server = SimpleNamespace(active_run=lambda: None)
            fields = dict(item_id="DFMEA-09", reviewer="QA", revision=0, severity=8,
                          action="Check for slip on the rig", owner="Fixture team", due_date="2027-01-12")
            with self.assertRaisesRegex(ValueError, "linked to the failure"):
                WorkbenchServer.save_dfmea_review(server, run, DfmeaReviewSubmission(
                    **fields, evidence_ids=[unrelated["id"]]))
            first = WorkbenchServer.save_dfmea_review(server, run, DfmeaReviewSubmission(
                **fields, evidence_ids=[related["id"]]))
            self.assertEqual(first["suggested_action_priority"], "PENDING_REVIEW")
            self.assertIsNone(first["action_priority"])
            with self.assertRaisesRegex(ValueError, "changed since"):
                WorkbenchServer.save_dfmea_review(server, run, DfmeaReviewSubmission(**fields))
            with self.assertRaisesRegex(ValueError, "all three ratings"):
                DfmeaReviewSubmission(**fields, review_status="ENGINEER_REVIEWED")
            second = WorkbenchServer.save_dfmea_review(server, run, DfmeaReviewSubmission(
                **{**fields, "revision": 1}, occurrence=3, detection=4, review_status="ENGINEER_REVIEWED",
                action_priority="M", priority_reference="QA test lookup", evidence_ids=[related["id"]]))
            self.assertEqual(second["suggested_action_priority"], "L")
            self.assertEqual(second["action_priority"], "M")
            detail = run_detail(run, active=False)
            self.assertEqual(detail["dfmea"], draft)
            self.assertEqual(detail["dfmea_suggestions"]["DFMEA-09"]["occurrence"], 5)
            self.assertEqual(detail["dfmea_suggestions"]["DFMEA-09"]["detection"], 6)
            self.assertEqual(detail["dfmea_reviews"]["DFMEA-09"][-1]["occurrence"], 3)
            self.assertEqual(detail["dfmea_reviews"]["DFMEA-09"][-1]["detection"], 4)
            self.assertEqual(detail["dfmea_reviews"]["DFMEA-09"], [first, second])
            self.assertEqual(detail["dfmea_evidence_options"]["DFMEA-09"],
                             [{"id": related["id"], "requirements": ["SRB-PER-001"]}])
            path = "m6_dfmea/C5_reviews.json"
            manifest_entry = next(item for item in detail["manifest"]["artifacts"] if item["path"] == path)
            self.assertEqual(manifest_entry["sha256"], hashlib.sha256((run / path).read_bytes()).hexdigest())
