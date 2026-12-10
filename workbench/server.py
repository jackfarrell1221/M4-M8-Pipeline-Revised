from __future__ import annotations

import argparse
import hashlib
import json
import mimetypes
import os
import re
import subprocess
import sys
import time
import traceback
import uuid
from datetime import datetime, timezone
from functools import lru_cache
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock, RLock
from urllib.parse import unquote, urlsplit

from modules.m6_dfmea.review import DfmeaReviewSubmission, linked_evidence, make_review, propose_review_ratings
from modules.m7_dvp.evidence import EvidenceSubmission, evidence_view, read_plan, record_report, solve_and_record
from modules.m7_dvp.working_load_test_sheet import working_load_test_sheet
from modules.m8_cae_prep.preflight import current_preflight, run_m8_preflight
from modules.m8_cae_prep.working_load import (
    ASSEMBLY_DIR, ASSEMBLY_REVIEW, review_assembly, reviewed_assembly, working_load_readiness,
)
from workbench.assistant import answer, bracket_context, dimensions_for, proposed_dimensions, provider_info
from workbench.solve_queue import QUEUE_FILE, SolveQueue

ROOT = Path(__file__).resolve().parents[1]
STATIC = Path(__file__).with_name("static")
RUNS = ROOT / "runs"
STAGES = ("M4", "M5", "M6", "M7", "M8")
STAGE_DIRS = ("m4_concepts", "m5_screening", "m6_dfmea", "m7_dvp", "m8_cae", "verification_evidence")
SAFE_NAME = re.compile(r"[A-Za-z0-9_.-]+")
EDITABLE = {
    "thickness_mm", "height_mm", "base_length_mm", "base_width_mm",
    "top_flange_length_mm", "side_flange_height_mm", "inside_bend_radius_mm",
    "rib_depth_mm", "rib_width_mm",
}


def read_json(path: Path, fallback=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return fallback


def write_json(path: Path, value) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, indent=2, allow_nan=False), encoding="utf-8")
    tmp.replace(path)


def refresh_manifest_artifact(run_dir: Path, artifact_path: Path) -> None:
    """Update one artifact and reconcile legacy entries that used mixed separators."""
    manifest_path = run_dir / "run_manifest.json"
    if not manifest_path.is_file() or not artifact_path.is_file():
        return
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    relative = artifact_path.relative_to(run_dir).as_posix()
    with artifact_path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    by_path: dict[str, list[dict]] = {}
    for item in manifest.get("artifacts", []):
        path = item["path"].replace("\\", "/")
        by_path.setdefault(path, []).append({**item, "path": path})
    by_path.setdefault(relative, [{"path": relative}])
    artifacts = []
    for path, entries in by_path.items():
        entry = entries[0]
        if path == relative:
            entry["sha256"] = digest
        elif len({item["sha256"] for item in entries}) > 1:
            target = (run_dir / path).resolve()
            if target.is_relative_to(run_dir.resolve()) and target.is_file():
                actual = hashlib.sha256(target.read_bytes()).hexdigest()
                # Keep a recorded hash so untracked changes remain detectable.
                entry = next((item for item in entries if item["sha256"] == actual), entry)
        artifacts.append(entry)
    manifest["artifacts"] = artifacts
    write_json(manifest_path, manifest)


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def run_path(run_id: str) -> Path:
    if not SAFE_NAME.fullmatch(run_id) or run_id in {".", ".."}:
        raise ValueError("Invalid run ID.")
    path = RUNS / run_id
    if path.is_symlink() or not path.is_dir():
        raise FileNotFoundError("Run not found.")
    return path


def entries(path: Path) -> list[dict]:
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.endswith("}")]


def mesh_sensitivity_reports(run: Path) -> list[dict]:
    return [{**report, "file": file.relative_to(run).as_posix()}
            for file in sorted((run / "m5_screening").glob("*_mesh_sensitivity.json"))
            if not file.is_symlink() and (report := read_json(file))]


def workbench_artifacts(path: Path) -> list[str]:
    exports = [
        name for name in ("ai_log.jsonl", "gate_approvals.json", "engineer_reviews.json", "pipeline.log", "run_manifest.json")
        if (path / name).is_file()
    ]
    exports += [
        file.relative_to(path).as_posix()
        for folder in STAGE_DIRS
        for file in sorted((path / folder).glob("*")) if file.is_file() and not file.is_symlink()
    ]
    assembly_folder = path / ASSEMBLY_DIR
    if not assembly_folder.is_symlink():
        exports += [
            file.relative_to(path).as_posix() for file in sorted(assembly_folder.glob("*"))
            if file.is_file() and not file.is_symlink()
        ]
    return exports


def run_summary(path: Path, *, active: bool = False) -> dict:
    request = read_json(path / "workbench_request.json", {})
    result = read_json(path / "workbench_result.json", {})
    exit_code = result.get("exit_code")
    demo_complete = (path / "gate_approvals.json").is_file()
    gate = read_json(path / "workbench_gate.json", {}).get("stage") if active else None
    if exit_code is not None:
        status = {0: "complete", 2: "stopped"}.get(exit_code, "failed")
    elif gate:
        status = "awaiting_review"
    elif active:
        status = "running"
    elif demo_complete:
        status = "complete"
    else:
        status = "interrupted"
    return {"id": path.name, "status": status, "gate": gate, "error": result.get("error"), **request}


def run_detail(path: Path, *, active: bool) -> dict:
    summary = run_summary(path, active=active)
    dvp, plan_digest = read_plan(path)
    screening = read_json(path / "m5_screening" / "screening_result.json", {})
    score_fields = {
        "concept_id", "mass_g", "dfm_pass", "dfm_violations", "coarse_max_von_mises_MPa",
        "coarse_first_mode_Hz", "coarse_vertical_stiffness_kN_mm", "coarse_analysis_method",
        "coarse_stress_statistic", "weighted_score", "ai_rationale",
    }
    scores = screening.get("scores", [])
    screening_is_current = all(score_fields.issubset(score) for score in scores)
    if scores and not screening_is_current:
        screening = {**screening, "scores": [], "selection_rationale": ""}
    selected = screening.get("selected_concept_id")
    dfmea = read_json(path / "m6_dfmea" / f"{selected}_dfmea.json", []) if selected else []
    review_history = read_json(path / "m6_dfmea" / f"{selected}_reviews.json", {}) if dfmea else {}
    evidence = evidence_view(path, dvp, plan_digest)
    log = path / "pipeline.log"
    files = workbench_artifacts(path)
    mesh_dir = path / "m8_cae"
    mesh = read_json(mesh_dir / "mesh_report.json", {})
    return {
        **summary,
        "concepts": read_json(path / "m4_concepts" / "m4_summary.json", []),
        "screening": screening,
        "m5_mesh_comparisons": mesh_sensitivity_reports(path),
        "screening_notice": "Saved screening predates the current model. Rerun the pipeline to refresh the ranking." if scores and not screening_is_current else "",
        "dfmea": dfmea,
        "dfmea_suggestions": {
            item["item_id"]: suggestion for item in dfmea
            if (suggestion := propose_review_ratings(item)) is not None
        },
        "dfmea_reviews": review_history,
        "dfmea_evidence_options": {
            item["item_id"]: [{"id": record["id"], "requirements": req_ids}
                              for record, req_ids in linked_evidence(item, evidence)]
            for item in dfmea
        },
        "dvp": dvp,
        "evidence": evidence,
        "mesh": mesh,
        "preflight": current_preflight(mesh_dir, mesh.get("concept_id"), dvp.get("cae_load_cases", []),
                                        read_json(mesh_dir / "preflight_report.json", {})),
        "working_load_readiness": working_load_readiness(path, ROOT / "inputs" / "cae_sop.yaml")
        if any(item["load_case_id"] == "PER_WORK" for item in dvp.get("cae_load_cases", [])) else None,
        "working_load_assembly": reviewed_assembly(path, ROOT / "inputs" / "cae_sop.yaml"),
        "solve_batch": read_json(path / "m8_cae" / "solve_batch.json", {}),
        "solve_queue": read_json(path / QUEUE_FILE, {}),
        "audit": entries(path / "ai_log.jsonl"),
        "reviews": read_json(path / "engineer_reviews.json", {}),
        "manifest": read_json(path / "run_manifest.json", {}),
        "result": read_json(path / "workbench_result.json", {}),
        "files": files,
        "log": log.read_text(encoding="utf-8", errors="replace")[-7000:] if log.is_file() else "",
    }


def concept_from(items: list[dict], cid: str) -> dict:
    match = next((item for item in items if item["artifact"]["parameters"]["concept_id"] == cid), None)
    if not match:
        raise ValueError("Select a concept in the current run.")
    return match


@lru_cache(maxsize=20)
def tessellate(path: Path, mtime: int) -> bytes:
    # STEP import and tessellation are expensive. Persist the result so the
    # browser does not need to wait through that work on every server restart.
    cache_key = hashlib.sha256(f"{path.resolve()}:{mtime}".encode()).hexdigest()
    cache_path = RUNS / ".viewer-cache" / f"{cache_key}.json"
    if cache_path.is_file():
        return cache_path.read_bytes()

    from build123d import import_step

    solid = import_step(path)
    vertices, triangles = solid.tessellate(0.12, 0.18)
    if not triangles:
        raise ValueError("The STEP file contains no tessellated faces.")
    content = json.dumps({
        "vertices": [round(float(x), 5) for vertex in vertices for x in tuple(vertex)],
        "triangles": [int(x) for triangle in triangles for x in triangle],
    }, separators=(",", ":")).encode()
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = cache_path.with_suffix(".tmp")
    temporary_path.write_bytes(content)
    temporary_path.replace(cache_path)
    return content


def warm_default_geometry() -> None:
    """Build the initial saved model preview before the browser requests it."""
    paths = sorted(
        (path for path in RUNS.iterdir() if path.is_dir() and not path.name.startswith(".")),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    paths = [path for path in paths if path.name == "full_m4_m8_demo" or
             (path / "workbench_request.json").is_file()]
    if not paths:
        return

    selected_run = next(
        (path for path in paths if run_summary(path)["status"] == "complete"),
        paths[0],
    )
    screening = read_json(selected_run / "m5_screening" / "screening_result.json", {})
    concept_id = screening.get("selected_concept_id") or screening.get("recommended_concept_id")
    if not concept_id:
        return
    step_path = selected_run / "m4_concepts" / f"{concept_id}.step"
    if not step_path.is_file():
        return

    print("Preparing the saved bracket preview…", flush=True)
    tessellate(step_path, step_path.stat().st_mtime_ns)


class RunStopped(Exception):
    pass


def wait_for_review(path: Path, stage: str) -> dict:
    gate = path / "workbench_gate.json"
    write_json(gate, {"stage": stage})
    print(f"Awaiting engineer review of {stage}.")
    try:
        while True:
            if (path / "workbench_stop.json").exists():
                raise RunStopped
            reviews = read_json(path / "engineer_reviews.json", {}).get(stage, [])
            if reviews and reviews[-1]["decision"] == "reviewed":
                return reviews[-1]
            time.sleep(0.35)
    finally:
        gate.unlink()


def pipeline_worker(run_id: str) -> int:
    from modules.m4_concepts.nl_editor import apply_nl_parameter_edit
    from orchestrator import run_m4_to_m8_pipeline
    from schemas.pipeline import ConceptParameters

    path = run_path(run_id)
    body = read_json(path / "workbench_request.json")
    params = None
    if "parent" in body:
        parent = run_path(body["parent"])
        saved = read_json(parent / "m4_concepts" / "m4_summary.json", [])
        params = [ConceptParameters.model_validate(item["artifact"]["parameters"]) for item in saved]
        index = next(i for i, candidate in enumerate(params) if candidate.concept_id == body["concept"])
        original = params[index]
        if body.get("instruction"):
            updated, note, _ = apply_nl_parameter_edit(original, body["instruction"])
            changes = {
                key: getattr(updated, key) for key in EDITABLE
                if getattr(updated, key) != getattr(original, key)
            }
        else:
            changes = body["parameters"]
            note = "Updated bracket dimensions."
        params[index] = ConceptParameters.model_validate({**original.model_dump(), **changes})
        if params[index] == original:
            raise ValueError("The edit did not change any supported dimension.")
        print(note)
    run_m4_to_m8_pipeline(
        run_dir=path.relative_to(ROOT),
        concept_parameters=params,
        review_stage=(lambda stage: wait_for_review(path, stage)) if body.get("gated") else None,
    )
    return 0


class WorkbenchServer(ThreadingHTTPServer):
    allow_reuse_address = False
    lock = RLock()
    geometry_lock = Lock()
    job: tuple[str, subprocess.Popen] | None = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.solves = SolveQueue(self.lock, write_json, refresh_manifest_artifact, solve_and_record)
        self.legacy_solving = False

    def active_run(self) -> str | None:
        return self.job[0] if self.job and self.job[1].poll() is None else None

    def save_dfmea_review(self, path: Path, submission: DfmeaReviewSubmission) -> dict:
        current = run_summary(path, active=path.name == self.active_run())
        if current["status"] not in {"complete", "stopped"} and current["gate"] not in {"M6", "M7", "M8"}:
            raise ValueError("Review the DFMEA once M6 has finished drafting it or is waiting at its engineer gate.")
        concept = read_json(path / "m5_screening" / "screening_result.json", {}).get("selected_concept_id")
        if not isinstance(concept, str) or not SAFE_NAME.fullmatch(concept):
            raise ValueError("This run has no selected DFMEA concept.")
        folder = path / "m6_dfmea"
        rows = read_json(folder / f"{concept}_dfmea.json", [])
        item = next((row for row in rows if row["item_id"] == submission.item_id), None)
        if item is None:
            raise ValueError("Choose a failure mode from the saved DFMEA.")
        review_file = folder / f"{concept}_reviews.json"
        history = read_json(review_file, {})
        revisions = history.setdefault(item["item_id"], [])
        plan, digest = read_plan(path)
        review = make_review(item, revisions, evidence_view(path, plan, digest), submission)
        revisions.append(review)
        write_json(review_file, history)
        refresh_manifest_artifact(path, review_file)
        return review

    def preview(self, body: dict) -> dict:
        from modules.m4_concepts.templates import generate_concept

        path = run_path(str(body.get("run", "")))
        items = read_json(path / "m4_concepts" / "m4_summary.json", [])
        item = concept_from(items, body.get("concept"))
        params, changes = proposed_dimensions(item["artifact"]["parameters"], body.get("parameters", {}))
        with self.geometry_lock:
            if changes:
                try:
                    artifact, dfm = generate_concept(params, out_dir=RUNS / "previews")
                except Exception as exc:
                    raise ValueError("CAD could not rebuild with these dimensions.") from exc
                file = Path(artifact.step_path)
                item = {"artifact": artifact.model_dump(mode="json"), "dfm": dfm.model_dump(mode="json")}
            else:
                file = path / "m4_concepts" / (params.concept_id + ".step")
            geometry = json.loads(tessellate(file, file.stat().st_mtime_ns))
        return {**item, "geometry": geometry}

    def chat(self, body: dict) -> dict:
        messages = body.get("messages")
        if not isinstance(messages, list) or not 1 <= len(messages) <= 7:
            raise ValueError("Send up to seven recent chat messages.")
        if any(not isinstance(m, dict) or m.get("role") not in {"user", "assistant"}
               or not isinstance(m.get("content"), str) or not m["content"].strip()
               or len(m["content"]) > 2000 for m in messages) or messages[-1]["role"] != "user":
            raise ValueError("Enter a chat question or dimension change.")
        run = {}
        item = None
        draft = {}
        if body.get("run"):
            path = run_path(str(body["run"]))
            run = run_detail(path, active=path.name == self.active_run())
            if body.get("concept"):
                item = concept_from(run["concepts"], body["concept"])
                original = item["artifact"]["parameters"]
                params, _ = proposed_dimensions(original, body.get("parameters", {}))
                draft = {k: getattr(params, k) for k in dimensions_for(params.template_name)}
        context = bracket_context(run, item, draft, read_json(ROOT / "inputs" / "srb_req_001.json"))
        if item and body.get("parameters"):
            try:
                preview = self.preview(body)
                context["draft_CAD"] = {
                    "mass_g": preview["artifact"]["mass_g"], "bbox_mm": preview["artifact"]["bbox_mm"],
                    "DFM": preview["dfm"],
                }
            except ValueError:
                context["draft_CAD"] = "The draft dimensions failed CAD regeneration."
        clean_messages = [{"role": m["role"], "content": m["content"].strip()} for m in messages]
        result = answer(clean_messages, context)
        updates = result["updates"]
        result["updates"] = {}
        if item and updates:
            try:
                _, result["updates"] = proposed_dimensions({**original, **draft}, updates)
            except ValueError:
                result["reply"] += " The proposed values fell outside the supported bracket dimensions."
        return result

    def launch_pipeline(self, body: dict) -> dict:
        if self.active_run():
            raise ValueError("A pipeline run is already in progress.")
        request = {"created_at": now(), "gated": body.get("gated") is True}
        if "parent" in body:
            parent = run_path(str(body["parent"]))
            concepts = read_json(parent / "m4_concepts" / "m4_summary.json", [])
            concept = body.get("concept")
            if not any(item["artifact"]["parameters"]["concept_id"] == concept for item in concepts):
                raise ValueError("Select a concept in the source run.")
            instruction = str(body.get("instruction", "")).strip()
            parameters = body.get("parameters", {})
            if not isinstance(parameters, dict) or parameters.keys() - EDITABLE:
                raise ValueError("Only the displayed numeric dimensions can be changed.")
            if len(instruction) > 400 or bool(instruction) == bool(parameters):
                raise ValueError("Provide either one instruction or one set of dimensions.")
            if parameters:
                current = next(item["artifact"]["parameters"] for item in concepts
                               if item["artifact"]["parameters"]["concept_id"] == concept)
                _, parameters = proposed_dimensions(current, parameters)
                if not parameters:
                    raise ValueError("Change a dimension before rebuilding.")
            request.update(parent=parent.name, concept=concept, instruction=instruction, parameters=parameters)
        run_id = "run-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
        path = RUNS / run_id
        path.mkdir(parents=True)
        write_json(path / "workbench_request.json", request)
        env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
        try:
            with (path / "pipeline.log").open("wb") as log:
                process = subprocess.Popen(
                    [sys.executable, "-m", "workbench.server", "--worker", run_id],
                    cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
        except OSError:
            write_json(path / "workbench_result.json", {"exit_code": 1})
            raise
        self.job = (run_id, process)
        return run_summary(path, active=True)

    def save_review(self, path: Path, body: dict) -> dict:
        stage = body.get("stage")
        engineer = str(body.get("engineer", "")).strip()
        notes = str(body.get("notes", "")).strip()
        decision = body.get("decision")
        if stage not in STAGES or decision not in {"reviewed", "needs_changes"}:
            raise ValueError("Choose a valid stage and review decision.")
        if not engineer or len(engineer) > 100 or len(notes) > 1000:
            raise ValueError("Enter an engineer name and keep notes under 1,000 characters.")
        if decision == "needs_changes" and not notes:
            raise ValueError("Describe the requested changes.")
        if stage not in {item["module_id"] for item in entries(path / "ai_log.jsonl")}:
            raise ValueError("This stage has no output to review yet.")
        current = run_summary(path, active=path.name == self.active_run())
        if current["status"] in {"running", "awaiting_review"} and current["gate"] != stage:
            raise ValueError("Review the stage currently awaiting a decision.")
        selection = {}
        if stage == "M5" and decision == "reviewed":
            screening = read_json(path / "m5_screening" / "screening_result.json", {})
            concept = (body.get("selected_concept") if current["gate"] == "M5"
                       else screening.get("selected_concept_id"))
            score = next((item for item in screening.get("scores", []) if item["concept_id"] == concept), None)
            if score is None:
                raise ValueError("Choose a concept to carry into M6 and M8.")
            selection["selected_concept"] = concept
            comparisons = [(score.get("mesh_sensitivity") or {}).get("status")]
            comparisons.extend(report.get("comparison", {}).get("status")
                               for report in mesh_sensitivity_reports(path) if report["concept_id"] == concept)
            if any(status in {"OUTCOME_CHANGED", "NOT_EVALUATED"} for status in comparisons) and not notes:
                raise ValueError("Record the disposition of the mesh-sensitivity finding before approving M5.")
            if (concept != screening.get("recommended_concept_id") or score.get("gate_status", "ELIGIBLE") != "ELIGIBLE") and not notes:
                raise ValueError("Enter the rationale for selecting a different concept.")
        if stage == "M6" and decision == "reviewed":
            screening = read_json(path / "m5_screening/screening_result.json", {})
            concept = screening.get("selected_concept_id")
            rows = read_json(path / "m6_dfmea" / f"{concept}_dfmea.json", [])
            history = read_json(path / "m6_dfmea" / f"{concept}_reviews.json", {})
            latest = [(history.get(item["item_id"]) or [{}])[-1] for item in rows]
            if not latest or any(item.get("review_status") != "ENGINEER_REVIEWED" or not item.get("action_priority")
                                 for item in latest):
                raise ValueError("Record engineer ratings and Action Priority for each DFMEA failure mode before approving M6.")
        reviews = read_json(path / "engineer_reviews.json", {})
        reviews.setdefault(stage, []).append({
            "decision": decision, "engineer": engineer, "notes": notes, "timestamp": now(), **selection,
        })
        write_json(path / "engineer_reviews.json", reviews)
        refresh_manifest_artifact(path, path / "engineer_reviews.json")
        return reviews


class Handler(BaseHTTPRequestHandler):
    server: WorkbenchServer

    def send_bytes(self, content: bytes, content_type: str, *, download: str | None = None,
                   status: HTTPStatus = HTTPStatus.OK) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        if download:
            self.send_header("Content-Disposition", f'attachment; filename="{download}"')
        self.end_headers()
        self.wfile.write(content)

    def send_json(self, value, status: HTTPStatus = HTTPStatus.OK) -> None:
        self.send_bytes(json.dumps(value, allow_nan=False).encode(), "application/json", status=status)

    def send_file(self, path: Path, *, download: bool = False) -> None:
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if path.suffix in {".js", ".mjs"}:
            mime = "text/javascript"
        self.send_bytes(path.read_bytes(), mime, download=path.name if download else None)

    def do_GET(self) -> None:
        self.dispatch("GET")

    def do_POST(self) -> None:
        self.dispatch("POST")

    def dispatch(self, method: str) -> None:
        route = unquote(urlsplit(self.path).path)
        parts = route.strip("/").split("/")
        try:
            host = self.headers.get("Host", "").lower()
            allowed = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
            if host not in allowed:
                self.send_json({"error": "Open the workbench on localhost."}, HTTPStatus.FORBIDDEN)
                return
            if method == "POST":
                origin = self.headers.get("Origin")
                if origin and origin not in {"http://" + address for address in allowed}:
                    self.send_json({"error": "Use the workbench page to make changes."}, HTTPStatus.FORBIDDEN)
                    return
                if self.headers.get_content_type() != "application/json":
                    raise ValueError("Send an application/json request.")
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 65536:
                    raise ValueError("Invalid request size.")
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict):
                    raise ValueError("Expected a JSON object.")
                if parts == ["api", "chat"]:
                    self.send_json(self.server.chat(body))
                    return
                if parts == ["api", "preview"]:
                    self.send_json(self.server.preview(body))
                    return
                if len(parts) == 4 and parts[:2] == ["api", "runs"] and parts[3] in {"evidence", "solve-case"}:
                    path = run_path(parts[2])
                    if run_summary(path, active=path.name == self.server.active_run())["status"] != "complete":
                        raise ValueError("Wait for this pipeline run to complete before adding verification evidence.")
                    if parts[3] == "evidence":
                        with self.server.lock:
                            record = record_report(path, EvidenceSubmission.model_validate(body))
                            refresh_manifest_artifact(path, path / record["file"])
                    else:
                        with self.server.lock:
                            if self.server.solves.active() or self.server.legacy_solving or (
                                read_json(path / "m8_cae" / "solve_batch.json", {}).get("status") == "RUNNING"
                            ):
                                raise ValueError("CalculiX is already running.")
                            self.server.legacy_solving = True
                        try:
                            record = solve_and_record(
                                path, str(body.get("activity_id", "")), allow_exploratory=body.get("allow_exploratory") is True
                            )
                            with self.server.lock:
                                for file in [record["file"], *record.get("output_files", [])]:
                                    refresh_manifest_artifact(path, path / file)
                        finally:
                            with self.server.lock:
                                self.server.legacy_solving = False
                    self.send_json(record, HTTPStatus.CREATED)
                    return
                with self.server.lock:
                    if parts == ["api", "runs"]:
                        self.send_json(self.server.launch_pipeline(body), HTTPStatus.ACCEPTED)
                    elif len(parts) == 4 and parts[:2] == ["api", "runs"] and parts[3] == "solve-queue":
                        path = run_path(parts[2])
                        if run_summary(path, active=path.name == self.server.active_run())["status"] != "complete":
                            raise ValueError("Wait for the pipeline run to complete before solving.")
                        action = body.get("action")
                        if action == "cancel":
                            report = self.server.solves.request_cancel(path)
                        elif action in ("start", "resume"):
                            if self.server.legacy_solving or (
                                read_json(path / "m8_cae" / "solve_batch.json", {}).get("status") == "RUNNING"
                            ):
                                raise ValueError("CalculiX is already running.")
                            activities = body.get("activity_ids")
                            if activities is not None and (
                                not isinstance(activities, list) or any(not isinstance(item, str) for item in activities)
                            ):
                                raise ValueError("Choose saved CAE activity IDs.")
                            report = self.server.solves.start(path, activities, body.get("allow_exploratory") is True,
                                                               resume=action == "resume")
                        else:
                            raise ValueError("Choose start, cancel, or resume.")
                        self.send_json({"status": report["status"], "id": report["id"]}, HTTPStatus.ACCEPTED)
                    elif len(parts) == 4 and parts[:2] == ["api", "runs"] and parts[3] == "preflight":
                        path = run_path(parts[2])
                        if path.name == self.server.active_run():
                            raise ValueError("Wait for the pipeline to finish preparing this run.")
                        mesh_dir = path / "m8_cae"
                        mesh = read_json(mesh_dir / "mesh_report.json", {})
                        plan, _ = read_plan(path)
                        if not mesh.get("concept_id") or not plan.get("cae_load_cases"):
                            raise ValueError("This run has no saved CAE deck plan and mesh report.")
                        report = run_m8_preflight(mesh_dir, mesh["concept_id"], plan["cae_load_cases"])
                        refresh_manifest_artifact(path, mesh_dir / "preflight_report.json")
                        self.send_json(report)
                    elif len(parts) == 4 and parts[:2] == ["api", "runs"] and parts[3] == "working-load-assembly":
                        path = run_path(parts[2])
                        if run_summary(path, active=path.name == self.server.active_run())["status"] != "complete":
                            raise ValueError("Finish the pipeline before registering a working-load assembly.")
                        if self.server.solves.active() or self.server.legacy_solving:
                            raise ValueError("Wait for the active CalculiX solve before registering an assembly.")
                        reviewer, reference = body.get("reviewer"), body.get("reference")
                        if (not isinstance(reviewer, str) or not 1 <= len(reviewer.strip()) <= 100
                            or not isinstance(reference, str) or not 1 <= len(reference.strip()) <= 300
                            or body.get("confirmed") is not True):
                            raise ValueError("Enter the reviewing engineer and review reference and confirm the assembly checks.")
                        plan, _ = read_plan(path)
                        work = next((item for item in plan.get("cae_load_cases", [])
                                     if item["load_case_id"] == "PER_WORK"), None)
                        if not work:
                            raise ValueError("This run has no C5 working-load activity.")
                        review = review_assembly(path, reviewer=reviewer.strip(), reference=reference.strip(),
                            force_z=work["force_vector_N"][2], sop_path=ROOT / "inputs" / "cae_sop.yaml")
                        write_json(path / ASSEMBLY_REVIEW, review)
                        for name in review["files"]:
                            refresh_manifest_artifact(path, path / ASSEMBLY_DIR / name)
                        refresh_manifest_artifact(path, path / ASSEMBLY_REVIEW)
                        self.send_json(review, HTTPStatus.CREATED)
                    elif len(parts) == 4 and parts[:2] == ["api", "runs"] and parts[3] == "locator-draft":
                        from modules.m4_concepts.templates import generate_concept
                        from schemas.pipeline import ConceptParameters

                        path = run_path(parts[2])
                        if run_summary(path, active=path.name == self.server.active_run())["status"] != "complete":
                            raise ValueError("Finish the pipeline before exporting a separate locating-feature draft.")
                        item = concept_from(read_json(path / "m4_concepts/m4_summary.json", []), str(body.get("concept", "")))
                        params = ConceptParameters.model_validate(item["artifact"]["parameters"])
                        if params.template_name != "gusseted_L" or not SAFE_NAME.fullmatch(params.concept_id):
                            raise ValueError("The draft layout is defined for the gusseted L only.")
                        params = params.model_copy(update={"concept_id": params.concept_id + "_locator_draft"})
                        with self.server.geometry_lock:
                            artifact, _ = generate_concept(params, path / "m4_concepts", draft_locators=True)
                        step = Path(artifact.step_path)
                        refresh_manifest_artifact(path, step)
                        refresh_manifest_artifact(path, step.with_name(params.concept_id + "_metadata.json"))
                        self.send_json({"file": step.relative_to(path).as_posix()}, HTTPStatus.CREATED)
                    elif len(parts) == 4 and parts[:2] == ["api", "runs"] and parts[3] == "review":
                        self.send_json(self.server.save_review(run_path(parts[2]), body))
                    elif len(parts) == 4 and parts[:2] == ["api", "runs"] and parts[3] == "dfmea-review":
                        submission = DfmeaReviewSubmission.model_validate(body)
                        self.send_json(self.server.save_dfmea_review(run_path(parts[2]), submission), HTTPStatus.CREATED)
                    elif len(parts) == 4 and parts[:2] == ["api", "runs"] and parts[3] == "stop":
                        path = run_path(parts[2])
                        current = run_summary(path, active=path.name == self.server.active_run())
                        if current["status"] != "awaiting_review":
                            raise ValueError("A run can be stopped while it is waiting at a review gate.")
                        write_json(path / "workbench_stop.json", {"timestamp": now()})
                        self.send_json({"stopping": True})
                    else:
                        raise FileNotFoundError("Route not found.")
            elif route == "/":
                self.send_file(STATIC / "index.html")
            elif parts[0] == "static":
                file = STATIC.joinpath(*parts[1:]).resolve()
                if not file.is_relative_to(STATIC):
                    raise FileNotFoundError("File not found.")
                self.send_file(file)
            elif parts == ["api", "runs"]:
                active = self.server.active_run()
                self.send_json([
                    run_summary(path, active=path.name == active)
                    for path in sorted(RUNS.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)
                    if path.is_dir() and (path.name == "full_m4_m8_demo" or
                                          (path / "workbench_request.json").is_file())
                ])
            elif parts == ["api", "project"]:
                from modules.m8_cae_prep.ccx_runner import find_ccx_binary

                self.send_json({
                    "spec": read_json(ROOT / "inputs" / "srb_req_001.json"),
                    "ccx_available": bool(find_ccx_binary()),
                    "assistant": provider_info(),
                })
            elif len(parts) >= 3 and parts[:2] == ["api", "runs"]:
                path = run_path(parts[2])
                if len(parts) == 3:
                    with self.server.lock:
                        detail = run_detail(path, active=path.name == self.server.active_run())
                    self.send_json(detail)
                elif len(parts) == 4 and parts[3] == "working-load-test-sheet":
                    plan, _ = read_plan(path)
                    self.send_bytes(working_load_test_sheet(path.name, plan).encode(), "text/markdown; charset=utf-8",
                                    download="DVP-11-working-load-draft.md")
                elif len(parts) == 5 and parts[3] == "geometry" and SAFE_NAME.fullmatch(parts[4]):
                    file = path / "m4_concepts" / (parts[4] + ".step")
                    with self.server.geometry_lock:
                        result = tessellate(file, file.stat().st_mtime_ns)
                    self.send_bytes(result, "application/json")
                elif parts[3] == "files":
                    relative = "/".join(parts[4:])
                    if relative not in workbench_artifacts(path):
                        raise FileNotFoundError("Artifact not found.")
                    file = path / relative
                    if not file.resolve().is_relative_to(path):
                        raise FileNotFoundError("Artifact not found.")
                    self.send_file(file, download=file.suffix != ".png")
                else:
                    raise FileNotFoundError("Route not found.")
            else:
                raise FileNotFoundError("Route not found.")
        except (BrokenPipeError, ConnectionResetError):
            return
        except FileNotFoundError as exc:
            self.send_json({"error": str(exc)}, HTTPStatus.NOT_FOUND)
        except ValueError as exc:
            self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self.log_error("%s", exc)
            self.send_json({"error": "The workbench could not complete this request."},
                           HTTPStatus.INTERNAL_SERVER_ERROR)

    def log_request(self, code="-", size="-") -> None:
        if str(code) not in {"200", "202"}:
            super().log_request(code, size)


def main() -> int:
    parser = argparse.ArgumentParser(description="VAIPER CAD workbench")
    parser.add_argument("--port", type=int, default=8876)
    parser.add_argument("--worker", help=argparse.SUPPRESS)
    args = parser.parse_args()
    os.chdir(ROOT)
    if args.worker:
        exit_code = 1
        failure = None
        try:
            exit_code = pipeline_worker(args.worker)
        except RunStopped:
            print("Run stopped at the engineer review gate.")
            exit_code = 2
        except Exception as exc:
            failure = {"type": type(exc).__name__, "message": str(exc)}
            traceback.print_exc()
            exit_code = 1
        finally:
            write_json(run_path(args.worker) / "workbench_result.json", {
                "exit_code": exit_code,
                "error": failure,
                "finished_at": now(),
            })
        return exit_code
    RUNS.mkdir(exist_ok=True)
    warm_default_geometry()
    with WorkbenchServer(("127.0.0.1", args.port), Handler) as server:
        server.solves.recover(RUNS)
        print(f"VAIPER workbench at http://127.0.0.1:{args.port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            if server.solves.active():
                server.solves.cancel.set()
                server.solves.thread.join()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
