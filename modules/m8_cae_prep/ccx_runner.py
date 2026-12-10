"""CalculiX (ccx) runner and .dat/.frd output parser for M5/M8."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from threading import Event
from pydantic import BaseModel, Field
from schemas.pipeline import AcceptanceCheck


class CcxRunResult(BaseModel):
    job_name: str
    ccx_available: bool
    return_code: int | None = None
    completed: bool = False
    execution_status: str = ""
    material_status: str = "UNKNOWN"
    engineering_validity: str = "NOT_ASSESSED"
    eigenvalues_hz: list[float] = Field(default_factory=list)
    max_displacement_mm: float | None = None
    displacement_vector_mm: tuple[float, float, float] | None = None
    residual_displacement_mm: float | None = None
    max_von_mises_MPa: float | None = None
    max_plastic_strain: float | None = None
    acceptance_status: str = "NOT_EVALUATED"
    acceptance_results: list[dict] = Field(default_factory=list)
    message: str = ""


def find_ccx_binary() -> str | None:
    """Locate CalculiX ccx binary via CCX_BIN env var or system PATH."""
    return os.environ.get("CCX_BIN") or shutil.which("ccx")


def parse_ccx_dat(dat_path: Path) -> tuple[list[float], tuple[float, float, float] | None, float | None, float | None]:
    """Extract modal frequencies, reference displacement, stress, and PEEQ from .dat output."""
    if not dat_path.exists():
        return [], None, None, None
    return _parse_ccx_text(dat_path.read_text(encoding="utf-8", errors="ignore"))


def _reference_displacements(text: str, set_name: str):
    number = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[EeDd][+-]?\d+)?"
    row = re.compile(rf"^\s*\d+[ \t]+({number})[ \t]+({number})[ \t]+({number})[ \t]*$", re.MULTILINE)
    heading = rf"(?im)^[ \t]*displacements[^\n]*\bfor set {re.escape(set_name)}\b[^\n]*(?:\n|\Z)"
    for match in re.finditer(heading, text):
        first_row = row.match(text, match.end())
        if first_row:
            x, y, z = (float(value.replace("D", "E").replace("d", "e")) for value in first_row.groups())
            yield (x, y, z)


def _parse_ccx_text(text: str) -> tuple[list[float], tuple[float, float, float] | None, float | None, float | None]:
    freqs: list[float] = []
    number = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[EeDd][+-]?\d+)?"
    # The third real-valued column of the eigenvalue table is cycles/time.
    # Numeric rows outside that table can contain displacements or stresses.
    heading = re.compile(r"^[ \t]*" + r"[ \t]*".join("EIGENVALUEOUTPUT") + r"[ \t]*$",
                         re.IGNORECASE | re.MULTILINE)
    modal_row = re.compile(rf"[ \t]*\d+[ \t]+{number}[ \t]+{number}[ \t]+({number})(?:[ \t]+{number})?[ \t]*")
    for table in heading.finditer(text):
        saw_columns = False
        first_mode = len(freqs)
        for line in text[table.end():].splitlines():
            if not line.strip():
                if len(freqs) > first_mode:
                    break
                continue
            if re.match(r"\s*MODE\s+NO\b", line, re.IGNORECASE):
                saw_columns = True
                continue
            if not saw_columns:
                break
            row = modal_row.fullmatch(line)
            if row:
                freqs.append(round(float(row[1].replace("D", "E").replace("d", "e")), 3))
            elif len(freqs) > first_mode or not re.match(r"\s*(?:REAL PART|[\s(]*RAD/TIME)", line, re.IGNORECASE):
                break
    # Decks request a printed displacement table for the loaded reference
    # node. Parse only the displacement section so frequency and other tables
    # cannot be mistaken for displacement values.
    displacement = max(_reference_displacements(text, "NSET_TRACK_REF"),
                       key=lambda vector: sum(value * value for value in vector), default=None)

    # *EL PRINT writes integration-point rows as element, point, followed by
    # six stress components. Use those components to calculate von Mises.
    stress_pattern = re.compile(
        rf"^\s*\d+\s+\d+\s+({number})\s+({number})\s+({number})\s+"
        rf"({number})\s+({number})\s+({number})\s*$", re.MULTILINE
    )
    von_mises: float | None = None
    for row in stress_pattern.finditer(text):
        s1, s2, s3, t12, t13, t23 = (
            float(row.group(i).replace("D", "E").replace("d", "e")) for i in range(1, 7)
        )
        vm = (((s1 - s2) ** 2 + (s2 - s3) ** 2 + (s3 - s1) ** 2
               + 6.0 * (t12**2 + t13**2 + t23**2)) / 2.0) ** 0.5
        von_mises = vm if von_mises is None else max(von_mises, vm)

    peeq_pattern = re.compile(rf"^\s*\d+\s+\d+\s+({number})\s*$", re.MULTILINE)
    peeq: float | None = None
    for section in re.split(r"(?i)equivalent plastic strain", text)[1:]:
        section = re.split(r"\n\s*\n", section, maxsplit=1)[0]
        for row in peeq_pattern.finditer(section):
            value = float(row.group(1).replace("D", "E").replace("d", "e"))
            peeq = value if peeq is None else max(peeq, value)

    return freqs, displacement, von_mises, peeq


def evaluate_acceptance(
    checks: list[AcceptanceCheck],
    *,
    completed: bool,
    frequencies_hz: list[float],
    displacement_mm: tuple[float, float, float] | None,
    max_von_mises_MPa: float | None,
    force_vector_N: tuple[float, float, float] | None,
    residual_displacement_mm: float | None = None,
) -> tuple[str, list[dict]]:
    """Evaluate only explicitly configured criteria whose output was captured."""
    if not checks:
        return "NOT_CONFIGURED", []
    if not completed:
        return "NOT_EVALUATED", []

    results: list[dict] = []
    metric_values: dict[str, float | None] = {
        "max_von_mises_MPa": max_von_mises_MPa,
        "max_displacement_mm": (
            sum(value * value for value in displacement_mm) ** 0.5 if displacement_mm else None
        ),
        "first_frequency_Hz": frequencies_hz[0] if frequencies_hz else None,
        "residual_displacement_mm": residual_displacement_mm,
        "vertical_stiffness_kN_mm": None,
        "fore_aft_stiffness_kN_mm": None,
    }
    if displacement_mm and force_vector_N:
        for force, displacement, metric in (
            (force_vector_N[2], displacement_mm[2], "vertical_stiffness_kN_mm"),
            (force_vector_N[0], displacement_mm[0], "fore_aft_stiffness_kN_mm"),
        ):
            if abs(displacement) > 1e-12:
                metric_values[metric] = abs(force / displacement) / 1000.0

    failed = False
    incomplete = False
    for check in checks:
        value = metric_values.get(check.metric)
        if value is None:
            outcome = "NOT_AVAILABLE"
            incomplete = True
        else:
            passed = {
                "<": value < check.limit,
                "<=": value <= check.limit,
                ">": value > check.limit,
                ">=": value >= check.limit,
            }[check.operator]
            outcome = "PASS" if passed else "FAIL"
            failed |= not passed
        results.append({
            "metric": check.metric,
            "value": value,
            "operator": check.operator,
            "limit": check.limit,
            "unit": check.unit,
            "status": outcome,
        })
    status = "FAIL" if failed else "INCOMPLETE" if incomplete else "PASS"
    return status, results


def _run_logged(command: list[str], cwd: Path, timeout_s: int, cancel: Event, log_path: Path) -> int:
    """Stream solver output to disk and reap the child on cancel or timeout."""
    if cancel.is_set():
        raise InterruptedError("CalculiX cancelled by request.")
    with log_path.open("ab", buffering=0) as output:
        with subprocess.Popen(command, cwd=cwd, stdout=output, stderr=subprocess.STDOUT,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
            deadline = time.monotonic() + timeout_s
            while process.poll() is None:
                if cancel.wait(0.25) or time.monotonic() >= deadline:
                    if process.poll() is not None:
                        break
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                    if cancel.is_set():
                        raise InterruptedError("CalculiX cancelled by request.")
                    raise subprocess.TimeoutExpired(command, timeout_s)
            return process.returncode


def run_calculix_deck(
    inp_path: Path,
    timeout_s: int | None = None,
    *,
    acceptance_checks: list[AcceptanceCheck] | None = None,
    force_vector_N: tuple[float, float, float] | None = None,
    allow_unvalidated_material: bool = False,
    cancel: Event | None = None,
    log_path: Path | None = None,
    reviewed_working_load: bool = False,
) -> CcxRunResult:
    """Execute ccx on a solver deck if installed; returns structured status otherwise."""
    job_name = inp_path.stem
    ccx = find_ccx_binary()
    deck_text = inp_path.read_text(encoding="utf-8", errors="replace")
    has_unload = reviewed_working_load or "*NODE PRINT, NSET=NSET_TRACK_UNLOAD_REF" in deck_text.upper()
    if timeout_s is None:
        timeout_s = 1000 if has_unload else 120
    fixture_is_idealized = "FIXTURE_MODEL_STATUS: IDEALIZED_RIGID_COUPLINGS" in deck_text
    if reviewed_working_load or "MATERIAL_MODEL_STATUS: VALIDATED" in deck_text:
        material_status = "VALIDATED"
    elif "MATERIAL_MODEL_STATUS: UNVALIDATED" in deck_text:
        material_status = "UNVALIDATED"
    else:
        material_status = "UNKNOWN"
    engineering_validity = (
        "REVIEWED_WORKING_LOAD_ASSEMBLY" if reviewed_working_load
        else "EXPLORATORY_UNVALIDATED_MATERIAL" if material_status != "VALIDATED"
        else "IDEALIZED_FIXTURE_MODEL" if fixture_is_idealized
        else "REQUIRES_ENGINEERING_VALIDATION"
    )
    if material_status != "VALIDATED" and not allow_unvalidated_material:
        return CcxRunResult(
            job_name=job_name,
            ccx_available=bool(ccx),
            material_status=material_status,
            engineering_validity=engineering_validity,
            message=f"Solve blocked: material status is {material_status}. Enable the demo override only for exploratory runs.",
        )

    if not ccx:
        return CcxRunResult(
            job_name=job_name,
            ccx_available=False,
            material_status=material_status,
            engineering_validity=engineering_validity,
            message="CalculiX (ccx) binary not found on PATH or CCX_BIN.",
        )

    started_at = time.time()
    command = [ccx, "-i", job_name]
    try:
        if cancel is not None and log_path is not None:
            if cancel.is_set():
                raise InterruptedError("CalculiX cancelled before solver launch.")
            return_code = _run_logged(command, inp_path.parent, timeout_s, cancel, log_path)
            with log_path.open("rb") as log:
                log.seek(max(0, log_path.stat().st_size - 1000))
                output_tail = log.read().decode("utf-8", errors="replace")
        else:
            proc = subprocess.run(command, cwd=inp_path.parent, capture_output=True,
                                  text=True, timeout=timeout_s, check=False)
            return_code = proc.returncode
            output_tail = "\n".join(filter(None, [proc.stdout, proc.stderr]))[-1000:]
    except InterruptedError as exc:
        return CcxRunResult(job_name=job_name, ccx_available=True, material_status=material_status,
                           engineering_validity=engineering_validity, execution_status="CANCELLED", message=str(exc))
    except subprocess.TimeoutExpired:
        return CcxRunResult(
            job_name=job_name,
            ccx_available=True,
            material_status=material_status,
            engineering_validity=engineering_validity,
            execution_status="TIMED_OUT",
            message=f"CalculiX timed out after {timeout_s} seconds; outputs may be incomplete.",
        )
    frd_path = inp_path.parent / f"{job_name}.frd"
    completed = return_code == 0 and frd_path.is_file() and frd_path.stat().st_mtime >= started_at
    dat_path = inp_path.parent / f"{job_name}.dat"
    data = (dat_path.read_text(encoding="utf-8", errors="ignore")
            if dat_path.exists() and dat_path.stat().st_mtime >= started_at else "")
    steps = list(re.finditer(r"(?im)^[ \t]*S[ \t]*T[ \t]*E[ \t]*P[ \t]+(\d+)[ \t]*$", data))
    step_two = next((step for step in steps if step[1] == "2"), None)
    step_three = next((step for step in steps if step[1] == "3"), None)
    if reviewed_working_load:
        loaded_data = data[step_two.end():step_three.start()] if step_two and step_three else ""
    else:
        loaded_data = data[:step_two.start()] if has_unload and step_two else data
    freqs, displacement, max_vm, max_peeq = _parse_ccx_text(loaded_data)
    residual = None
    if completed and reviewed_working_load and step_two and step_three:
        seated = list(_reference_displacements(data[:step_two.start()], "NSET_TRACK_SEATED_REF"))
        loaded = list(_reference_displacements(loaded_data, "NSET_TRACK_REF"))
        unloaded = list(_reference_displacements(data[step_three.end():], "NSET_TRACK_UNLOAD_REF"))
        displacement = tuple(a - b for a, b in zip(loaded[-1], seated[-1])) if seated and loaded else None
        if seated and unloaded:
            residual = sum((a - b) ** 2 for a, b in zip(unloaded[-1], seated[-1])) ** 0.5
    elif completed and not reviewed_working_load and has_unload and step_two:
        for vector in _reference_displacements(data[step_two.end():], "NSET_TRACK_UNLOAD_REF"):
            residual = sum(value * value for value in vector) ** 0.5
    acceptance_status, acceptance_results = evaluate_acceptance(
        acceptance_checks or [],
        completed=completed,
        frequencies_hz=freqs,
        displacement_mm=displacement,
        max_von_mises_MPa=max_vm,
        force_vector_N=force_vector_N,
        residual_displacement_mm=residual,
    )
    if completed and acceptance_status in {"PASS", "FAIL"} and engineering_validity != "RELEASE_VALIDATED":
        acceptance_status = (
            "EXPLORATORY_ONLY" if material_status != "VALIDATED"
            else "ENGINEERING_REVIEW_REQUIRED"
        )
    return CcxRunResult(
        job_name=job_name,
        ccx_available=True,
        return_code=return_code,
        material_status=material_status,
        engineering_validity=engineering_validity,
        completed=completed,
        eigenvalues_hz=freqs,
        max_displacement_mm=(
            round(sum(v * v for v in displacement) ** 0.5, 6) if displacement else None
        ),
        displacement_vector_mm=displacement,
        residual_displacement_mm=residual,
        max_von_mises_MPa=round(max_vm, 3) if max_vm is not None else None,
        max_plastic_strain=max_peeq,
        acceptance_status=acceptance_status,
        acceptance_results=acceptance_results,
        message=output_tail,
    )

