from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from modules.m8_cae_prep.preflight import current_preflight, inspect_calculix_deck, run_m8_preflight


def write_preflight_deck(folder: Path) -> Path:
    deck = folder / "C5_PER_WORK.inp"
    (folder / "C5_mesh.inp").write_text("*NODE\n1,0,0,0\n2,0,0,1\n3,0,1,0\n", encoding="utf-8")
    (folder / "C5_sets.inp").write_text("*NSET,NSET=NSET_FLOOR_COUPLED\n1\n"
        "*NSET,NSET=NSET_TRACK_COUPLED\n2\n*NSET,NSET=PAD\n3\n", encoding="utf-8")
    deck.write_text(
        "*INCLUDE,INPUT=C5_mesh.inp\n*INCLUDE,INPUT=C5_sets.inp\n*NODE\n"
        "101,0,0,0\n102,0,0,0\n201,0,0,1\n202,0,0,0\n"
        "*RIGID BODY,NSET=NSET_FLOOR_COUPLED,REF NODE=101,ROT NODE=102\n"
        "*RIGID BODY,NSET=NSET_TRACK_COUPLED,REF NODE=201,ROT NODE=202\n"
        "*BOUNDARY\n101,1,3,0\n102,1,3,0\nPAD,3,3,0\n"
        "*STEP\n*STATIC\n*CLOAD\n201,3,-250\n*END STEP\n"
        "*STEP\n*STATIC\n*CLOAD,OP=NEW\n201,3,0\n*END STEP\n",
        encoding="utf-8",
    )
    return deck


class TestM8Preflight(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.deck = write_preflight_deck(self.folder)

    def test_checks_all_planned_cases_including_missing_deck(self):
        report = run_m8_preflight(self.folder, "C5", [
            {"load_case_id": "PER_WORK", "dvp_id": "WORK"},
            {"load_case_id": "MISSING", "dvp_id": "MISSING"},
        ])
        self.assertEqual((report["passed"], report["failed"]), (1, 1))
        self.assertIn("C5_MISSING.inp", report["decks"][1]["issues"][0])
        self.assertEqual(len(report["decks"][0]["inputs"]), 3)
        self.assertTrue((self.folder / "preflight_report.json").is_file())

    def test_saved_preflight_requires_recheck_after_model_edits(self):
        cases = [{"load_case_id": "PER_WORK", "dvp_id": "WORK"},
                 {"load_case_id": "SECOND", "dvp_id": "SECOND"}]
        second = self.folder / "C5_SECOND.inp"
        second.write_bytes(self.deck.read_bytes())
        report = run_m8_preflight(self.folder, "C5", cases)
        self.assertEqual(current_preflight(self.folder, "C5", cases, report)["passed"], 2)
        second.write_bytes(second.read_bytes() + b"\n** change in one deck\n")
        view = current_preflight(self.folder, "C5", cases, report)
        self.assertEqual((view["passed"], view["failed"], view["stale"]), (1, 0, 1))
        self.assertEqual(view["decks"][1]["status"], "STALE")
        sets = self.folder / "C5_sets.inp"
        sets.write_bytes(sets.read_bytes() + b"\n** change in shared sets\n")
        cases.append({"load_case_id": "NEW", "dvp_id": "NEW"})
        view = current_preflight(self.folder, "C5", cases, report)
        self.assertEqual((view["passed"], view["failed"], view["stale"], view["unchecked"]), (0, 0, 2, 1))
        self.assertEqual(report["passed"], 2)

    def test_detects_previous_floor_pad_overlap(self):
        sets = self.folder / "C5_sets.inp"
        source = sets.read_text(encoding="utf-8")
        sets.write_text(source.replace("NSET=PAD\n3", "NSET=PAD\n1,3"), encoding="utf-8")
        result = inspect_calculix_deck(self.deck)
        self.assertEqual(result["status"], "FAIL")
        self.assertTrue(any("dependent DOFs" in issue and "node 1, DOF 3" in issue for issue in result["issues"]))

    def test_detects_missing_grounding_and_load_on_fixed_track(self):
        source = self.deck.read_text(encoding="utf-8")
        self.deck.write_text(source.replace("102,1,3,0", "102,1,2,0\n201,3,3,0"), encoding="utf-8")
        issues = "\n".join(inspect_calculix_deck(self.deck)["issues"])
        self.assertIn("not grounded", issues)
        self.assertIn("Nonzero load on a constrained DOF", issues)

    def test_detects_modal_equation_cycle(self):
        source = self.deck.read_text(encoding="utf-8")
        self.deck.write_text(source.replace("*BOUNDARY", "*EQUATION\n2\n3,1,1,3,2,-1\n2\n3,2,1,3,1,-1\n*BOUNDARY"),
                             encoding="utf-8")
        self.assertTrue(any("Cyclic equation dependency" in issue for issue in inspect_calculix_deck(self.deck)["issues"]))
