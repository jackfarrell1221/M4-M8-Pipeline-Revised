import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from modules.m4_concepts.templates import default_rear_inboard_concepts, generate_concept
from workbench.server import WorkbenchServer, write_json


class TestC5Review(unittest.TestCase):
    def test_locator_draft_cuts_both_features_without_editing_saved_cad(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            concept = next(item for item in default_rear_inboard_concepts() if item.concept_id.startswith("C5"))
            nominal, saved_dfm = generate_concept(concept, folder)
            step = Path(nominal.step_path)
            before = step.read_bytes()
            draft_parameters = concept.model_copy(update={"concept_id": concept.concept_id + "_locator_draft"})
            draft, draft_dfm = generate_concept(draft_parameters, folder, draft_locators=True)
            self.assertEqual(step.read_bytes(), before)
            self.assertAlmostEqual(nominal.mass_g - draft.mass_g, 2.56, places=2)
            self.assertEqual(nominal.bbox_mm, draft.bbox_mm)
            self.assertTrue({"locating_hole_B", "locating_slot_C"} <= {item.tag for item in draft.tagged_regions})
            self.assertTrue(any("no modeled B/C" in warning for warning in saved_dfm.warnings))
            self.assertTrue(any("mating drawing" in warning for warning in draft_dfm.warnings))

    def test_review_requires_sensitivity_disposition_and_completed_dfmea_workshop(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            for folder in ("m5_screening", "m6_dfmea"):
                (run / folder).mkdir()
            write_json(run / "workbench_result.json", {"exit_code": 0})
            (run / "ai_log.jsonl").write_text('{"module_id":"M5"}\n{"module_id":"M6"}\n', encoding="utf-8")
            write_json(run / "m5_screening/screening_result.json", {
                "selected_concept_id": "C5", "recommended_concept_id": "C5",
                "scores": [{"concept_id": "C5", "gate_status": "ELIGIBLE"}],
            })
            write_json(run / "m5_screening/c5_mesh_sensitivity.json", {
                "concept_id": "C5", "comparison": {"status": "OUTCOME_CHANGED"},
            })
            write_json(run / "m6_dfmea/C5_dfmea.json", [{"item_id": "DFMEA-01"}])
            server = SimpleNamespace(active_run=lambda: None)
            form = {"engineer": "QA fixture", "decision": "reviewed"}
            with self.assertRaisesRegex(ValueError, "mesh-sensitivity finding"):
                WorkbenchServer.save_review(server, run, {**form, "stage": "M5"})
            m5 = WorkbenchServer.save_review(server, run, {**form, "stage": "M5", "notes": "Test disposition"})
            self.assertEqual(m5["M5"][0]["selected_concept"], "C5")
            with self.assertRaisesRegex(ValueError, "ratings and Action Priority"):
                WorkbenchServer.save_review(server, run, {**form, "stage": "M6"})
            write_json(run / "m6_dfmea/C5_reviews.json", {
                "DFMEA-01": [{"review_status": "ENGINEER_REVIEWED", "action_priority": "H"}],
            })
            result = WorkbenchServer.save_review(server, run, {**form, "stage": "M6"})
            self.assertEqual(result["M6"][0]["decision"], "reviewed")
