"""Per-mode engineering review of a saved DFMEA draft."""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from modules.m6_dfmea.dfmea_generator import calculate_action_priority


Label = Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)]
Rating = Annotated[int, Field(strict=True, ge=1, le=10)]


# These starting ratings express uncertainty in the listed design controls.
# They are engineering judgment prompts without measured failure rates or detection capability.
_RATING_BASIS = {
    "DFMEA-01": (4, 7, "Material and geometry rules reduce the tear risk. Installed load sharing and strength still need confirmation.",
                 "The belt pull test checks the failure directly. The current single-foot model provides sizing evidence."),
    "DFMEA-02": (4, 6, "The specified nut and weld schedule address the cause. Projection fusion can vary as the weld process changes.",
                 "Push-out and torque-out tests directly challenge the joint. Destructive sampling checks a subset of the welds."),
    "DFMEA-03": (4, 7, "Stiffening features address twist. Eccentric loading and the critical seat positions still need verification.",
                 "A representative sled test checks track deformation and lock retention. The static sizing case covers limited behavior."),
    "DFMEA-04": (5, 6, "Installed track, floor and joint compliance can shift the frequency given by the single-foot screen.",
                 "The planned impact-hammer test checks seat-system modes. The coarse single-foot model only screens the bracket concept."),
    "DFMEA-05": (5, 6, "Bend radius and torque rules reduce risk. Edge condition and bolt settling can still vary in production.",
                 "The fatigue rig and crack inspection check the failure after cycling. Sample coverage still needs review."),
    "DFMEA-06": (4, 4, "The specified thread mask or chase addresses coating buildup. Its effectiveness depends on process consistency.",
                 "The planned thread gauge directly detects interference. Confirm the inspection coverage and gauge results."),
    "DFMEA-07": (5, 5, "Springback depends on sheet and forming variation. Die compensation still needs first-article measurements.",
                 "CMM or scan measurements can find dimensional errors in inspected parts. Check how the sampling covers variation."),
    "DFMEA-08": (4, 5, "Clearance and edge rules address known interference points. Final harness and tool envelopes still need confirmation.",
                 "Fit-up can expose tool interference and nearby contact. Coverage depends on the installed configuration."),
    "DFMEA-09": (5, 6, "The torque window addresses clamp load. Grip, engagement, and surface variation still affect slip.",
                 "A representative joint test measures slip directly. The current rigid-coupling simulation gives no slip measurement."),
    "DFMEA-10": (4, 6, "Coating and drainage rules reduce corrosion risk. Coverage at edges and formed returns can vary.",
                 "Environmental testing and coating inspections check selected parts. Long-term and batch variation still need review."),
}


def propose_review_ratings(item: dict) -> dict | None:
    """Provide a provisional starting point for one of the generated failure modes."""
    basis = _RATING_BASIS.get(item["item_id"])
    severity = item.get("severity")
    if basis is None or severity is None:
        return None
    occurrence, detection, occurrence_reason, detection_reason = basis
    return {
        "severity": severity,
        "occurrence": occurrence,
        "detection": detection,
        "action_priority": calculate_action_priority(severity, occurrence, detection),
        "severity_reason": item.get("failure_effect", ""),
        "occurrence_reason": occurrence_reason,
        "detection_reason": detection_reason,
    }


class DfmeaReviewSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    item_id: Label
    revision: int = Field(ge=0, strict=True)
    reviewer: Label = Field(min_length=1)
    review_status: Literal["DRAFT", "ENGINEER_REVIEWED"] = "DRAFT"
    severity: Rating | None = None
    occurrence: Rating | None = None
    detection: Rating | None = None
    action_priority: Literal["H", "M", "L"] | None = None
    priority_reference: Label = ""
    action: str = Field(default="", max_length=1000)
    owner: Label = ""
    due_date: date | None = None
    notes: str = Field(default="", max_length=1600)
    evidence_ids: list[Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]] = Field(
        default_factory=list, max_length=30
    )

    @model_validator(mode="after")
    def validate_review(self):
        complete = None not in (self.severity, self.occurrence, self.detection)
        if self.review_status == "ENGINEER_REVIEWED" and not complete:
            raise ValueError("Enter all three ratings before marking the review as engineer reviewed.")
        if self.action_priority and (not complete or not self.priority_reference):
            raise ValueError("An engineer-entered Action Priority needs all three ratings and a lookup reference.")
        if len(set(self.evidence_ids)) != len(self.evidence_ids):
            raise ValueError("Choose each evidence record once.")
        return self


def linked_evidence(item: dict, evidence: dict) -> list[tuple[dict, list[str]]]:
    """Find current records linked to a requirement referenced by this failure mode."""
    related = set(item["function_and_req_ids"])
    result = []
    for record in evidence["records"].values():
        requirements = sorted(related.intersection(record["requirement_ids"]))
        if requirements and not record["stale"] and record["outcome"] != "CANCELLED":
            result.append((record, requirements))
    return sorted(result, key=lambda pair: pair[0]["recorded_at"], reverse=True)


def make_review(item: dict, history: list[dict], evidence: dict, submission: DfmeaReviewSubmission) -> dict:
    if submission.revision != len(history):
        raise ValueError("This failure mode changed since you opened it. Reopen the review before saving.")
    allowed = {record["id"] for record, _ in linked_evidence(item, evidence)}
    if set(submission.evidence_ids) - allowed:
        raise ValueError("Choose current M7 evidence linked to the failure mode’s requirements.")
    return {
        **submission.model_dump(mode="json"),
        "revision": len(history) + 1,
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "suggested_action_priority": calculate_action_priority(
            submission.severity, submission.occurrence, submission.detection
        ),
    }
