"""Record verification results against the DVP saved with a run."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator

from modules.m8_cae_prep.ccx_runner import run_calculix_deck
from modules.m8_cae_prep.preflight import inspect_calculix_deck
from modules.m8_cae_prep.working_load import (
    ASSEMBLY_DECK, ASSEMBLY_DIR, ASSEMBLY_REVIEW, reviewed_assembly, working_load_readiness,
)
from schemas.pipeline import AcceptanceCheck


ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
ResultText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


def case_model_inputs(run: Path, concept: str, load_case_id: str,
                      *, file_hashes: dict[str, str | None] | None = None,
                      assembly: dict | None = None) -> dict[str, str | None]:
    """Fingerprint the three files consumed by the current generated deck."""
    names = [f"{concept}_{load_case_id}.inp", f"{concept}_mesh.inp", f"{concept}_sets.inp"]
    if any("/" in name or "\\" in name for name in names):
        raise ValueError("Invalid deck filename in the saved verification plan.")
    if file_hashes is None:
        file_hashes = {}
    paths = ([f"{ASSEMBLY_DIR}/{name}" for name in assembly["files"]] + [ASSEMBLY_REVIEW]
             if assembly else [f"m8_cae/{name}" for name in names])
    result = {}
    for relative in paths:
        if relative not in file_hashes:
            try:
                with (run / relative).open("rb") as stream:
                    file_hashes[relative] = hashlib.file_digest(stream, "sha256").hexdigest()
            except OSError:
                file_hashes[relative] = None
        result[relative] = file_hashes[relative]
    return result


class EvidenceSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid")

    activity_id: ShortText
    requirement_id: ShortText
    criterion_id: ShortText | None = None
    outcome: Literal["PASSED", "FAILED", "EVALUATED", "BLOCKED", "NOT_APPLICABLE"]
    recorded_by: ShortText
    report_reference: ShortText
    report_url: str = ""
    observed_result: ResultText
    closes_requirement: bool = False

    @model_validator(mode="after")
    def check_report_and_disposition(self):
        if self.report_url:
            url = urlsplit(self.report_url)
            if len(self.report_url) > 2000 or url.scheme not in {"http", "https"} or not url.hostname:
                raise ValueError("Report link must be an HTTP or HTTPS URL.")
        if self.closes_requirement and self.outcome != "PASSED":
            raise ValueError("Closing a requirement needs a passing result.")
        if self.closes_requirement and self.criterion_id is not None:
            raise ValueError("An individual criterion cannot close the entire requirement.")
        if self.outcome == "NOT_APPLICABLE" and self.criterion_id is None:
            raise ValueError("A not-applicable disposition requires an individual criterion and a reason.")
        return self


def read_plan(run: Path) -> tuple[dict, str]:
    path = run / "m7_dvp" / "dvp_package.json"
    if not path.is_file():
        return {}, ""
    raw = path.read_bytes()
    return json.loads(raw), hashlib.sha256(raw).hexdigest()


def _activity(plan: dict, activity_id: str, *groups: str) -> dict:
    if not plan.get("requirements"):
        raise ValueError("This run needs a requirements traceability plan before recording evidence.")
    for group in groups:
        for item in plan.get(group, []):
            if item["dvp_id"] == activity_id:
                return item
    raise ValueError("Choose an eligible verification activity from this run.")


def _new_record(run: Path, activity: dict, digest: str, requirements: list[str], source: str) -> dict:
    record_id = uuid4().hex
    return {
        "id": record_id,
        "run_id": run.name,
        "activity_id": activity["dvp_id"],
        "requirement_ids": requirements,
        "source": source,
        "plan_sha256": digest,
        "criterion": activity["acceptance_criterion"],
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "closes_requirement": False,
        "file": f"verification_evidence/{record_id}.json",
    }


def is_screening_activity(activity: dict) -> bool:
    return activity.get("verification_type") == "CAE" and activity.get("acceptance_status") in {"PARTIAL", "INCOMPLETE"}


def _criteria(activity: dict, req_id: str) -> list[dict]:
    """Return the applicable criteria with stable IDs within this activity."""
    if activity.get("verification_type") == "CAE":
        required = not is_screening_activity(activity)
        checks = activity.get("acceptance_checks", [])
        if checks:
            # Automated checks currently address a single requirement. Keep a
            # multi-requirement activity grouped until the plan maps its checks.
            if activity["req_ids"] == [req_id]:
                return [{"id": check["metric"], "text": check["metric"], "source": "CALCULIX", "required": required,
                         **{key: check[key] for key in ("operator", "limit", "unit")}} for check in checks]
        return [{"id": "procedure", "text": activity["acceptance_criterion"], "source": "CALCULIX", "required": required}]
    explicit = [item for item in activity.get("report_criteria", []) if item["requirement_id"] == req_id]
    return [{"id": item["id"], "text": item["text"], "source": "REPORT"} for item in explicit] or [
        {"id": "procedure", "text": activity["acceptance_criterion"], "source": "REPORT"}
    ]


def _save(run: Path, record: dict) -> dict:
    path = run / record["file"]
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(record, indent=2, allow_nan=False), encoding="utf-8")
    temporary.replace(path)
    return record


def _apply_working_load_acceptance(record: dict) -> None:
    solver = record.get("solver_result")
    if record["activity_id"] != "DVP-04-WORK" or not solver or not solver.get("completed"):
        return
    # The older generated working-load decks omitted plasticity when the
    # material curve was unvalidated. New records identify the executed deck.
    elastic_only = solver.get("elastic_only", solver.get("material_status") == "UNVALIDATED")
    if elastic_only:
        for check in solver.get("acceptance_results", []):
            if check["metric"] == "residual_displacement_mm":
                check.update(status="NOT_EVALUATED",
                             reason="The elastic material model cannot predict permanent deformation.")


def record_report(run: Path, submission: EvidenceSubmission) -> dict:
    plan, digest = read_plan(run)
    activity = _activity(plan, submission.activity_id, "physical_tests", "planned_verification", "cae_load_cases")
    req_id = submission.requirement_id
    if req_id not in plan["requirements"] or submission.activity_id not in plan["rtm_links"].get(req_id, []):
        raise ValueError("That requirement is not linked to this verification activity.")
    if is_screening_activity(activity) and (submission.closes_requirement or submission.outcome in {"PASSED", "NOT_APPLICABLE"}):
        raise ValueError("This deck is for screening. Record sign-off evidence against the linked verification activities.")
    record = _new_record(run, activity, digest, [req_id], "REPORT")
    if submission.criterion_id:
        criterion = next((item for item in _criteria(activity, req_id) if item["id"] == submission.criterion_id), None)
        if criterion is None:
            raise ValueError("Choose a criterion linked to this requirement and activity.")
        record["criterion"] = criterion["text"]
        if req_id == "SRB-PER-001" and submission.outcome == "NOT_APPLICABLE":
            raise ValueError("The working-load acceptance criteria require evidence under this DVP.")
        if req_id == "SRB-PER-001" and activity["dvp_id"] == "DVP-04-WORK" and submission.outcome == "PASSED":
            current = evidence_view(run, plan, digest)["records"]
            solver = max((item for item in current.values()
                          if item["activity_id"] == "DVP-04-WORK" and item.get("working_load_assembly")
                          and not item["stale"] and (item.get("solver_result") or {}).get("completed")),
                         key=lambda item: (item["recorded_at"], item["id"]), default=None)
            checks = (solver or {}).get("solver_result", {}).get("acceptance_results", [])
            if not any(check["metric"] == submission.criterion_id and check["status"] == "PASS" for check in checks):
                raise ValueError("Use a current passing result from a reviewed working-load assembly for this CAE criterion.")
            record["source_solver_id"] = solver["id"]
    record.update(submission.model_dump(exclude={"activity_id", "requirement_id"}))
    if submission.closes_requirement:
        state = evidence_view(run, plan, digest)["requirements"][req_id]
        if not state["can_sign_off"]:
            raise ValueError("Sign-off requires passing evidence or a documented not-applicable disposition for every "
                             "linked criterion and resolution of any failed activity reports.")
        record["sign_off_evidence_ids"] = sorted(item["record_id"] for item in state["criteria"] if item.get("required", True))
    return _save(run, record)


def solve_and_record(run: Path, activity_id: str, *, allow_exploratory: bool = False,
                     timeout_s: int | None = None, static_solver: Literal["ITERATIVE CHOLESKY"] | None = None,
                     cancel: Event | None = None, log_path: Path | None = None,
                     expected_inputs: dict[str, str | None] | None = None) -> dict:
    plan, digest = read_plan(run)
    activity = _activity(plan, activity_id, "cae_load_cases")
    mesh_dir = run / "m8_cae"
    mesh_report = json.loads((mesh_dir / "mesh_report.json").read_text(encoding="utf-8"))
    cid = mesh_report["concept_id"]
    names = [f"{cid}_{activity['load_case_id']}.inp", f"{cid}_mesh.inp", f"{cid}_sets.inp"]
    if any(Path(name).name != name for name in names):
        raise ValueError("Invalid deck filename in the saved verification plan.")
    record = _new_record(run, activity, digest, activity["req_ids"], "CALCULIX")
    assembly = None
    if activity["load_case_id"] == "PER_WORK" and not allow_exploratory:
        assembly = reviewed_assembly(run)
        if not assembly:
            readiness = working_load_readiness(run)
            missing = ", ".join(group.replace("_", " ") for group in readiness["missing"])
            detail = f"Missing inputs: {missing}. " if missing else "Register or renew the reviewed assembly. "
            record.update(outcome="BLOCKED", working_load_readiness=readiness,
                          observed_result="Working-load verification is blocked. " + detail + readiness["assembly_required"])
            # Preserve the nominal constraint report for diagnosing runs lacking engineering inputs.
            record["preflight"] = inspect_calculix_deck(mesh_dir / names[0])
            if record["preflight"]["status"] == "FAIL":
                record["observed_result"] += " M8 preflight: " + " ".join(record["preflight"]["issues"])
            return _save(run, record)
        mesh_dir = run / ASSEMBLY_DIR
        names = [ASSEMBLY_DECK, *(name for name in assembly["files"] if name != ASSEMBLY_DECK)]
        record["working_load_assembly"] = assembly
        preflight = {"deck": ASSEMBLY_DECK, "status": "PASS", "issues": [], "inputs": assembly["files"]}
    else:
        preflight = inspect_calculix_deck(mesh_dir / names[0])
    record["preflight"] = preflight
    if preflight["status"] == "FAIL":
        record.update(outcome="BLOCKED", observed_result="M8 preflight: " + " ".join(preflight["issues"]))
        return _save(run, record)
    if set(preflight["inputs"]) != set(names):
        record.update(outcome="BLOCKED", observed_result="M8 preflight: the deck must reference its generated mesh and node-set includes.")
        return _save(run, record)
    evidence_dir = run / "verification_evidence"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="solve-", dir=evidence_dir) as temp:
        work = Path(temp)
        inputs = []
        for name in names:
            target = work / name
            shutil.copyfile(mesh_dir / name, target)
            with target.open("rb") as stream:
                inputs.append({"file": (mesh_dir / name).relative_to(run).as_posix(),
                               "sha256": hashlib.file_digest(stream, "sha256").hexdigest()})
        if {Path(item["file"]).name: item["sha256"] for item in inputs} != preflight["inputs"]:
            record.update(outcome="BLOCKED", observed_result="Deck inputs changed after preflight. Run the case again.",
                          inputs=inputs)
            return _save(run, record)
        if assembly:
            review_bytes = (run / ASSEMBLY_REVIEW).read_bytes()
            if json.loads(review_bytes) != assembly:
                record.update(outcome="BLOCKED", observed_result="Assembly review changed while preparing the solve.")
                return _save(run, record)
            inputs.append({"file": ASSEMBLY_REVIEW, "sha256": hashlib.sha256(review_bytes).hexdigest()})
        if expected_inputs is not None and {item["file"]: item["sha256"] for item in inputs} != expected_inputs:
            record.update(outcome="BLOCKED", observed_result="Deck inputs changed after the case was queued.",
                          inputs=inputs)
            return _save(run, record)
        execution_deck = work / names[0]
        raw_files = []
        if static_solver is not None:
            if assembly:
                raise ValueError("The reviewed assembly must run without deck overrides.")
            if static_solver != "ITERATIVE CHOLESKY":
                raise ValueError("Unsupported static solver override.")
            source = execution_deck.read_text(encoding="utf-8")
            configured, replacements = re.subn(r"(?im)^\*STATIC[ \t]*$", "*STATIC, SOLVER=ITERATIVE CHOLESKY", source)
            if not replacements:
                raise ValueError("Static solver override requires default *STATIC cards.")
            execution_deck.write_text(configured, encoding="utf-8")
            snapshot = evidence_dir / (record["id"] + ".inp")
            shutil.copyfile(execution_deck, snapshot)
            record["execution"] = {"static_solver": static_solver, "deck_file": snapshot.relative_to(run).as_posix(),
                                   "deck_sha256": hashlib.sha256(snapshot.read_bytes()).hexdigest()}
            raw_files.append(snapshot.relative_to(run).as_posix())
        try:
            result = run_calculix_deck(
                execution_deck, timeout_s=timeout_s,
                acceptance_checks=[AcceptanceCheck.model_validate(check) for check in activity["acceptance_checks"]],
                force_vector_N=tuple(activity["force_vector_N"]),
                allow_unvalidated_material=allow_exploratory,
                cancel=cancel, log_path=log_path,
                reviewed_working_load=bool(assembly),
            )
            record.update(
                outcome="CANCELLED" if result.execution_status == "CANCELLED" else
                "EVALUATED" if result.completed else "BLOCKED",
                observed_result=result.message or result.acceptance_status,
                solver_result=result.model_dump(mode="json"),
            )
            if activity["load_case_id"] == "PER_WORK":
                cards = {line.partition(",")[0].strip().upper()
                         for line in execution_deck.read_text(encoding="utf-8").splitlines()
                         if line.lstrip().startswith("*")}
                record["solver_result"]["elastic_only"] = not assembly and "*ELASTIC" in cards and "*PLASTIC" not in cards
                _apply_working_load_acceptance(record)
        except OSError as exc:
            record.update(outcome="BLOCKED", observed_result=f"CalculiX could not start: {exc}")
        for suffix in (".dat", ".sta", ".frd"):
            output = (work / names[0]).with_suffix(suffix)
            if output.is_file() and not output.is_symlink():
                saved = evidence_dir / (record["id"] + suffix)
                output.replace(saved)
                raw_files.append(saved.relative_to(run).as_posix())
    record.update(inputs=inputs, output_files=raw_files, allow_exploratory=allow_exploratory)
    return _save(run, record)


def evidence_view(run: Path, plan: dict, digest: str) -> dict:
    records = {}
    archived_plans: dict[str, dict | None] = {}
    groups = ("cae_load_cases", "physical_tests", "planned_verification")
    current_activities = {item["dvp_id"]: item for group in groups for item in plan.get(group, [])}
    mesh_report = run / "m8_cae" / "mesh_report.json"
    concept = json.loads(mesh_report.read_bytes()).get("concept_id") if mesh_report.is_file() else None
    earlier_models: set[tuple[str, str]] = set()
    earlier_reviewed_models: set[tuple[str, str]] = set()

    def is_stale(record: dict) -> bool:
        previous_hash = record["plan_sha256"]
        if previous_hash == digest:
            return False
        if len(previous_hash) != 64 or any(char not in "0123456789abcdef" for char in previous_hash):
            return True
        if previous_hash not in archived_plans:
            archived = run / "m7_dvp" / "plan_history" / f"{previous_hash}.json"
            previous = archived.read_bytes() if archived.is_file() else b""
            archived_plans[previous_hash] = (
                json.loads(previous) if previous and hashlib.sha256(previous).hexdigest() == previous_hash else None
            )
        old = archived_plans[previous_hash]
        if old is None or any(old.get(key) != plan.get(key) for key in ("document_id", "source_revision")):
            return True
        aid = record["activity_id"]
        former = next((item for group in groups for item in old.get(group, []) if item["dvp_id"] == aid), None)
        return former is None or former != current_activities.get(aid) or any(
            old["requirements"].get(req_id) != plan["requirements"].get(req_id)
            or aid not in plan["rtm_links"].get(req_id, [])
            for req_id in record["requirement_ids"]
        )

    latest = {req_id: {} for req_id in plan.get("requirements", {})}
    history = {req_id: [] for req_id in latest}
    model_file_hashes: dict[str, str | None] = {}
    assembly = reviewed_assembly(run) if (run / ASSEMBLY_REVIEW).is_file() else None
    for path in (run / "verification_evidence").glob("*.json"):
        if not path.is_symlink():
            record = json.loads(path.read_text(encoding="utf-8"))
            if record["run_id"] == run.name:
                _apply_working_load_acceptance(record)
                reason = "Earlier plan" if is_stale(record) else ""
                if not reason and record["source"] == "CALCULIX" and (record.get("solver_result") or {}).get("completed"):
                    activity = current_activities.get(record["activity_id"])
                    inputs = {item["file"].replace("\\", "/"): item["sha256"] for item in record.get("inputs", [])}
                    reviewed = bool(record.get("working_load_assembly"))
                    current_inputs = case_model_inputs(run, concept, activity["load_case_id"],
                                                       file_hashes=model_file_hashes,
                                                       assembly=assembly if reviewed else None) if concept and activity else {}
                    if reviewed and not assembly:
                        current_inputs = {}
                    if not current_inputs or inputs != current_inputs or None in current_inputs.values():
                        reason = "Earlier model"
                        for req_id in record["requirement_ids"]:
                            earlier_models.add((req_id, record["activity_id"]))
                            if reviewed:
                                earlier_reviewed_models.add((req_id, record["activity_id"]))
                records[record["id"]] = {**record, "stale": bool(reason), "stale_reason": reason}
    active_solver = max((item for item in records.values()
                         if item["activity_id"] == "DVP-04-WORK" and item.get("working_load_assembly")
                         and not item["stale"] and (item.get("solver_result") or {}).get("completed")),
                        key=lambda item: (item["recorded_at"], item["id"]), default=None)
    for record in records.values():
        source = record.get("source_solver_id")
        if source and source != (active_solver or {}).get("id"):
            record.update(stale=True, stale_reason="Earlier model" if not active_solver else "Earlier solve")
    dispositions = {"PASSED", "FAILED", "NOT_APPLICABLE"}
    for record in sorted(records.values(), key=lambda item: (item["recorded_at"], item["id"])):
        aid = record["activity_id"]
        for req_id in record["requirement_ids"]:
            if req_id not in history:
                continue
            history[req_id].append(record["id"])
            if record["stale"] or record["outcome"] == "CANCELLED" or aid not in plan["rtm_links"].get(req_id, []):
                continue
            # An inconclusive rerun cannot erase a reported pass or failure.
            key = (aid, record.get("criterion_id"))
            existing = latest[req_id].get(key, {})
            if (existing.get("working_load_assembly") and (existing.get("solver_result") or {}).get("completed")
                    and record["source"] == "CALCULIX" and not record.get("working_load_assembly")):
                continue
            if (existing.get("solver_result") or {}).get("completed") and not (
                record.get("solver_result") or {}
            ).get("completed") and record["source"] == "CALCULIX":
                continue
            if existing.get("outcome") not in dispositions or record["outcome"] in dispositions:
                latest[req_id][key] = record
    requirements = {}
    for req_id, activities in latest.items():
        current = list(activities.values())
        outcomes = {item["outcome"] for item in current}
        verification_failed = any(item["outcome"] == "FAILED"
                                  and not is_screening_activity(current_activities.get(item["activity_id"], {}))
                                  for item in current)
        criteria = []
        linked_ids = plan["rtm_links"].get(req_id, [])
        for aid in linked_ids:
            activity = current_activities.get(aid)
            if activity is None:
                continue
            solver_record = activities.get((aid, None), {})
            solver_checks = {
                item["metric"]: item for item in (solver_record.get("solver_result") or {}).get("acceptance_results", [])
            }
            for criterion in _criteria(activity, req_id):
                cid = criterion["id"]
                report = activities.get((aid, cid))
                if report is not None:
                    result = None
                    source_record = report
                    outcome = report["outcome"]
                elif criterion["source"] == "CALCULIX":
                    result = solver_checks.get(cid)
                    source_record = solver_record
                    check_status = result["status"] if result else None
                    outcome = "NOT_EVALUATED" if check_status == "NOT_EVALUATED" else (
                        "EVALUATED" if check_status in {"PASS", "FAIL"} or (
                            criterion.get("required") is False and (solver_record.get("solver_result") or {}).get("completed")
                        ) else
                        "BLOCKED" if solver_record.get("outcome") == "BLOCKED" else "PLANNED"
                    )
                    if ((req_id, aid) in earlier_models and not (solver_record.get("solver_result") or {}).get("completed")
                            or (req_id, aid) in earlier_reviewed_models and not solver_record.get("working_load_assembly")):
                        outcome = "RERUN_NEEDED"
                else:
                    result = None
                    source_record = {}
                    outcome = "PLANNED"
                criteria.append({**criterion, "activity_id": aid, "status": outcome,
                                 "result": result, "record_id": source_record.get("id")})
        required = [item for item in criteria if item.get("required", True)]
        can_sign_off = (bool(required) and all(aid in current_activities for aid in linked_ids)
                        and not verification_failed
                        and all(item["status"] in {"PASSED", "NOT_APPLICABLE"} for item in required))
        basis = sorted(item["record_id"] for item in required) if can_sign_off else None
        if verification_failed:
            status = "FAILED"
        elif basis and any(
            record.get("sign_off_evidence_ids") == basis and not is_screening_activity(current_activities[record["activity_id"]])
            for record in current if record["closes_requirement"]
        ):
            status = "PASSED"
        elif any(item["status"] == "RERUN_NEEDED" for item in required):
            status = "RERUN_NEEDED"
        elif outcomes & {"PASSED", "FAILED", "EVALUATED", "NOT_APPLICABLE"}:
            status = "EVALUATED"
        elif "BLOCKED" in outcomes:
            status = "BLOCKED"
        else:
            status = "PLANNED"
        requirements[req_id] = {"status": status, "record_ids": list(reversed(history[req_id])),
                               "criteria": criteria, "can_sign_off": can_sign_off}
    return {"requirements": requirements, "records": records}
