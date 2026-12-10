import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from threading import Event, RLock, Thread
from unittest.mock import Mock

from modules.m7_dvp.dvp_generator import generate_dvp_from_spec
from modules.m7_dvp.evidence import read_plan
from modules.m8_cae_prep.ccx_runner import _run_logged
from workbench.server import refresh_manifest_artifact, write_json
from workbench.solve_queue import QUEUE_TIMEOUT_S, SolveQueue, read_queue


class TestSolveQueue(unittest.TestCase):
    def test_cancel_and_resume_skips_finished_case(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            generate_dvp_from_spec(out_dir=run / "m7_dvp")
            plan, _ = read_plan(run)
            selected = [case["dvp_id"] for case in plan["cae_load_cases"][:3]]
            cae = run / "m8_cae"
            cae.mkdir()
            write_json(cae / "mesh_report.json", {"concept_id": "C5"})
            write_json(run / "run_manifest.json", {"artifacts": []})
            for case in plan["cae_load_cases"][:3]:
                (cae / f"C5_{case['load_case_id']}.inp").write_text("test deck", encoding="utf-8")
            entered = Event()
            calls = []

            def fake_solve(folder, activity, *, cancel, log_path, **kwargs):
                calls.append(activity)
                item = next(case for case in plan["cae_load_cases"] if case["dvp_id"] == activity)
                log_path.write_text("CalculiX fixture output", encoding="utf-8")
                cancelled = False
                if activity == selected[1] and calls.count(activity) == 1:
                    entered.set()
                    cancelled = cancel.wait(5)
                record_id = str(len(calls))
                record = {
                    "id": record_id, "file": f"{record_id}.json",
                    "output_files": [f"{record_id}.dat"],
                    "solver_result": {
                        "completed": not cancelled, "execution_status": "CANCELLED" if cancelled else "",
                        "max_von_mises_MPa": 72.67, "eigenvalues_hz": [39.0],
                        "acceptance_results": [{"metric": check["metric"], "value": 1.0}
                                               for check in item["acceptance_checks"]],
                    },
                }
                write_json(folder / record["file"], record)
                (folder / record["output_files"][0]).write_text("test solver data", encoding="utf-8")
                return record

            queue = SolveQueue(RLock(), write_json, refresh_manifest_artifact, fake_solve)
            self.addCleanup(lambda: queue.thread and (queue.cancel.set(), queue.thread.join(5)))
            queue.start(run, selected, True)
            self.assertTrue(entered.wait(5))
            running = read_queue(run)
            self.assertEqual([item["status"] for item in running["decks"]], ["CONVERGED", "RUNNING", "QUEUED"])
            self.assertEqual(queue.request_cancel(run)["status"], "CANCELLING")
            queue.thread.join(5)
            paused = read_queue(run)
            self.assertEqual(paused["status"], "CANCELLED")
            self.assertEqual([item["status"] for item in paused["decks"]], ["CONVERGED", "CANCELLED", "CANCELLED"])
            self.assertIn("fixture output", (run / paused["decks"][1]["log_file"]).read_text())

            deck_path = run / next(iter(paused["decks"][1]["model_inputs"]))
            original = deck_path.read_bytes()
            deck_path.write_text("changed after pause", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "model inputs changed"):
                queue.start(run, None, False, resume=True)
            deck_path.write_bytes(original)
            queue.start(run, None, False, resume=True)
            queue.thread.join(5)
            completed = read_queue(run)
            self.assertEqual(completed["status"], "COMPLETED")
            self.assertEqual(calls, [selected[0], selected[1], selected[1], selected[2]])
            self.assertEqual(completed["decks"][0], paused["decks"][0])
            self.assertEqual([item["status"] for item in completed["decks"]], ["CONVERGED"] * 3)
            self.assertEqual([item["status"] for item in completed["decks"][1]["attempts"]], ["CANCELLED", "CONVERGED"])
            manifest = json.loads((run / "run_manifest.json").read_bytes())
            files = {item["path"] for item in manifest["artifacts"]}
            self.assertIn(paused["decks"][1]["log_file"], files)
            self.assertIn("1.dat", files)

    def test_all_saved_cases_skips_missing_decks_and_classifies_missing_output(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            generate_dvp_from_spec(out_dir=run / "m7_dvp")
            plan, _ = read_plan(run)
            saved, missing = plan["cae_load_cases"][:2]
            cae = run / "m8_cae"
            cae.mkdir()
            write_json(cae / "mesh_report.json", {"concept_id": "C5"})
            (cae / f"C5_{saved['load_case_id']}.inp").write_text("test deck", encoding="utf-8")
            solve = Mock(return_value={"id": "missing-frd", "file": "missing-frd.json",
                                       "solver_result": {"completed": False, "return_code": 0}})
            queue = SolveQueue(RLock(), write_json, refresh_manifest_artifact, solve)
            with self.assertRaisesRegex(ValueError, "No saved CalculiX deck"):
                queue.start(run, [missing["dvp_id"]], True)
            queue.start(run, None, True)
            queue.thread.join(5)
            report = read_queue(run)
            self.assertEqual(report["status"], "COMPLETED")
            self.assertEqual([(row["activity_id"], row["status"]) for row in report["decks"]],
                             [(saved["dvp_id"], "OUTPUT_INCOMPLETE")])
            solve.assert_called_once()
            self.assertEqual(solve.call_args.kwargs["timeout_s"], QUEUE_TIMEOUT_S)

    def test_cancel_terminates_a_live_subprocess_and_preserves_its_log(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            log = folder / "solver.log"
            cancel = Event()
            outcome = Mock()

            def run_child():
                try:
                    _run_logged([sys.executable, "-u", "-c", "import time; print('solver started'); time.sleep(30)"],
                                folder, 10, cancel, log)
                except InterruptedError:
                    outcome()

            worker = Thread(target=run_child)
            worker.start()
            deadline = time.monotonic() + 5
            try:
                while time.monotonic() < deadline:
                    if log.is_file() and b"solver started" in log.read_bytes():
                        break
                    time.sleep(0.05)
                self.assertIn(b"solver started", log.read_bytes())
            finally:
                cancel.set()
                worker.join(5)
            self.assertFalse(worker.is_alive())
            outcome.assert_called_once()
