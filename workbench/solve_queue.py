"""Persistent serial CalculiX jobs for the local Workbench."""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from threading import Event, Thread
from uuid import uuid4

from modules.m7_dvp.evidence import case_model_inputs, read_plan
from modules.m8_cae_prep.working_load import ASSEMBLY_DECK, ASSEMBLY_DIR, reviewed_assembly


QUEUE_FILE = "m8_cae/solve_queue.json"
ACTIVE = {"RUNNING", "CANCELLING"}
RESUMABLE = {"QUEUED", "CANCELLED", "INTERRUPTED"}
ATTEMPT_FIELDS = ("status", "started_at", "completed_at", "elapsed_s", "detail", "record_id", "log_file")
QUEUE_TIMEOUT_S = 1000


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def read_queue(run: Path) -> dict:
    path = run / QUEUE_FILE
    return json.loads(path.read_bytes()) if path.is_file() else {}


class SolveQueue:
    def __init__(self, lock, write_json, refresh_manifest, solve):
        self.lock = lock
        self.write_json = write_json
        self.refresh_manifest = refresh_manifest
        self.solve = solve
        self.thread: Thread | None = None
        self.run: Path | None = None
        self.cancel = Event()

    def active(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def _save(self, run: Path, report: dict) -> None:
        path = run / QUEUE_FILE
        self.write_json(path, report)
        self.refresh_manifest(run, path)

    def _interrupt(self, run: Path, row: dict) -> None:
        row.update(status="INTERRUPTED", completed_at=_now(), elapsed_s=None, record_id=None,
                   detail="The Workbench stopped before this case finished.")
        row["attempts"].append({key: row.get(key) for key in ATTEMPT_FIELDS})
        if row.get("log_file"):
            self.refresh_manifest(run, run / row["log_file"])

    def recover(self, runs: Path) -> None:
        for path in runs.glob("*/" + QUEUE_FILE):
            run = path.parents[1]
            report = read_queue(run)
            if report.get("status") in ACTIVE:
                report.update(status="INTERRUPTED", completed_at=_now())
                for row in report["decks"]:
                    if row["status"] == "RUNNING":
                        self._interrupt(run, row)
                self._save(run, report)

    def start(self, run: Path, activity_ids: list[str] | None, exploratory: bool, *, resume: bool = False) -> dict:
        with self.lock:
            if self.active():
                raise ValueError("A CalculiX queue is already active.")
            previous = read_queue(run)
            plan, digest = read_plan(run)
            cases = {case["dvp_id"]: case for case in plan.get("cae_load_cases", [])}
            mesh_path = run / "m8_cae" / "mesh_report.json"
            if not cases or not mesh_path.is_file():
                raise ValueError("This run has no saved CAE cases and mesh.")
            concept = json.loads(mesh_path.read_bytes())["concept_id"]
            file_hashes: dict[str, str | None] = {}
            assembly = None if (previous["allow_exploratory"] if resume and previous else exploratory) else reviewed_assembly(run)
            if resume:
                report = previous
                if report.get("status") not in {"CANCELLED", "INTERRUPTED"}:
                    raise ValueError("There is no paused or interrupted queue to resume.")
                if report["plan_sha256"] != digest or any(
                    row["model_inputs"] != case_model_inputs(run, concept, cases[row["activity_id"]]["load_case_id"],
                        file_hashes=file_hashes, assembly=assembly if row["load_case_id"] == "PER_WORK" else None)
                    for row in report["decks"]
                ):
                    raise ValueError("The plan or model inputs changed. Start a new queue for this model.")
                pending = [row for row in report["decks"] if row["status"] in RESUMABLE]
                if not pending:
                    raise ValueError("Every case in this queue has finished.")
                for row in pending:
                    row.update(status="QUEUED", started_at=None, completed_at=None, elapsed_s=None,
                               record_id=None, detail="", log_file=None)
                report.update(status="RUNNING", resumed_at=_now(), completed_at=None)
            else:
                if activity_ids is not None and (len(set(activity_ids)) != len(activity_ids) or set(activity_ids) - cases.keys()):
                    raise ValueError("Select one or more distinct saved CAE cases.")
                saved_inputs = {}
                for aid in list(cases) if activity_ids is None else activity_ids:
                    load_case = cases[aid]["load_case_id"]
                    working_assembly = assembly if load_case == "PER_WORK" else None
                    inputs = case_model_inputs(run, concept, load_case, file_hashes=file_hashes, assembly=working_assembly)
                    deck = f"{ASSEMBLY_DIR}/{ASSEMBLY_DECK}" if working_assembly else f"m8_cae/{concept}_{load_case}.inp"
                    if inputs[deck] is not None:
                        saved_inputs[aid] = inputs
                    elif activity_ids is not None:
                        raise ValueError(f"No saved CalculiX deck for {aid}.")
                if not saved_inputs:
                    raise ValueError("Select one or more saved CalculiX decks.")
                report = {
                    "id": uuid4().hex, "status": "RUNNING", "started_at": _now(), "plan_sha256": digest,
                    "allow_exploratory": exploratory,
                    "decks": [{"activity_id": aid, "load_case_id": cases[aid]["load_case_id"], "status": "QUEUED",
                               "model_inputs": inputs, "attempts": []} for aid, inputs in saved_inputs.items()],
                }
                if previous:
                    archive = run / "m8_cae" / ("solve_queue_" + previous["id"] + ".json")
                    self.write_json(archive, previous)
                    self.refresh_manifest(run, archive)
            self._save(run, report)
            self.run = run
            self.cancel = Event()
            self.thread = Thread(target=self._work, args=(run, report, cases, concept), name="calculix-queue")
            self.thread.start()
            return report

    def request_cancel(self, run: Path) -> dict:
        with self.lock:
            report = read_queue(run)
            if run != self.run or not self.active() or report.get("status") not in ACTIVE:
                raise ValueError("There is no active CalculiX queue for this run.")
            report["status"] = "CANCELLING"
            self.cancel.set()
            self._save(run, report)
            return report

    def _work(self, run: Path, report: dict, cases: dict, concept: str) -> None:
        try:
            for row in report["decks"]:
                if self.cancel.is_set():
                    break
                if row["status"] != "QUEUED":
                    continue
                started = time.monotonic()
                attempt = uuid4().hex
                log = f"m8_cae/solve_{attempt}.log"
                log_path = run / log
                with self.lock:
                    row.update(status="RUNNING", started_at=_now(), log_file=log)
                    log_path.write_text(f"Starting {row['activity_id']}\n", encoding="utf-8")
                    report["status"] = "CANCELLING" if self.cancel.is_set() else "RUNNING"
                    self._save(run, report)
                record = None
                detail = ""
                try:
                    assembly = (reviewed_assembly(run) if row["load_case_id"] == "PER_WORK"
                                and not report["allow_exploratory"] else None)
                    if read_plan(run)[1] != report["plan_sha256"] or row["model_inputs"] != case_model_inputs(
                        run, concept, row["load_case_id"], assembly=assembly
                    ):
                        raise ValueError("The plan or model inputs changed after queuing this case.")
                    record = self.solve(run, row["activity_id"], allow_exploratory=report["allow_exploratory"],
                                        timeout_s=QUEUE_TIMEOUT_S, cancel=self.cancel, log_path=log_path,
                                        expected_inputs=row["model_inputs"])
                    status = _case_status(record, cases[row["activity_id"]])
                    detail = "" if status == "CONVERGED" else record.get("observed_result", "")
                    if status == "OUTPUT_INCOMPLETE":
                        detail = "CalculiX exited without all expected result files or values."
                except Exception as error:
                    status, detail = "ERROR", str(error)
                with self.lock:
                    row.update(status=status, completed_at=_now(), elapsed_s=round(time.monotonic() - started, 2),
                               detail=detail, record_id=record["id"] if record else None)
                    row["attempts"].append({key: row[key] for key in ATTEMPT_FIELDS})
                    with log_path.open("a", encoding="utf-8") as output:
                        output.write(f"\n{status}\n{detail}\n")
                    if record:
                        for file in [record["file"], *record.get("output_files", [])]:
                            self.refresh_manifest(run, run / file)
                    self.refresh_manifest(run, log_path)
                    report["status"] = "CANCELLING" if self.cancel.is_set() else "RUNNING"
                    self._save(run, report)
        finally:
            with self.lock:
                for row in report["decks"]:
                    if row["status"] == "RUNNING":
                        self._interrupt(run, row)
                if self.cancel.is_set():
                    for row in report["decks"]:
                        if row["status"] == "QUEUED":
                            row.update(status="CANCELLED", detail="Cancelled before starting.")
                unfinished = any(row["status"] in RESUMABLE for row in report["decks"])
                report.update(status=("CANCELLED" if self.cancel.is_set() else "INTERRUPTED") if unfinished else
                              "COMPLETED", completed_at=_now())
                self._save(run, report)


def _case_status(record: dict, activity: dict) -> str:
    solver = record.get("solver_result") or {}
    execution = solver.get("execution_status")
    if execution in {"CANCELLED", "TIMED_OUT"}:
        return execution
    if not solver.get("completed"):
        if solver.get("return_code") is None:
            return "BLOCKED"
        return "OUTPUT_INCOMPLETE" if solver["return_code"] == 0 else "SOLVER_ERROR"
    if activity["analysis_type"] == "modal":
        return "CONVERGED" if solver.get("eigenvalues_hz") else "OUTPUT_INCOMPLETE"
    checks = {check["metric"]: check["value"] for check in solver.get("acceptance_results", [])}
    if any(checks.get(check["metric"]) is None for check in activity["acceptance_checks"]):
        return "OUTPUT_INCOMPLETE"
    return "CONVERGED" if solver.get("max_von_mises_MPa") is not None or checks else "OUTPUT_INCOMPLETE"
