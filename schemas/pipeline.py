"""Pydantic data contracts for VAIPER Project 1 modules M4 through M8."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from pydantic import BaseModel, Field


# --- M4: Requirements to Concepts ---

class ConceptParameters(BaseModel):
    """Named parametric dimensions for a sheet-metal seat riser foot."""
    concept_id: str
    template_name: Literal["flanged_L", "u_channel", "hat_with_rib", "gusseted_L"]
    foot_position: Literal["rear_inboard", "rear_outboard", "front_inboard", "front_outboard"] = "rear_inboard"
    thickness_mm: float = Field(ge=2.0, le=3.2)
    height_mm: float = Field(gt=0.0, le=100.0)
    base_length_mm: float = Field(gt=0.0, le=140.0)
    base_width_mm: float = Field(gt=0.0, le=90.0)
    top_flange_length_mm: float = Field(gt=0.0)
    side_flange_height_mm: float = Field(ge=0.0)
    inside_bend_radius_mm: float = Field(gt=0.0)
    rib_depth_mm: float = Field(ge=0.0, default=0.0)
    rib_width_mm: float = Field(ge=0.0, default=0.0)
    floor_hole_dia_mm: float = 11.0
    track_hole_dia_mm: float = 10.5
    locating_hole_dia_mm: float = 8.0


class TaggedRegion(BaseModel):
    """Geometric selector so Gmsh/CalculiX find faces/edges reliably after parameter edits."""
    tag: str
    entity_type: Literal["face", "edge", "point"]
    centroid_mm: tuple[float, float, float]
    normal: tuple[float, float, float] | None = None
    bbox_min_mm: tuple[float, float, float]
    bbox_max_mm: tuple[float, float, float]


class ConceptArtifact(BaseModel):
    """Output bundle per concept from M4."""
    parameters: ConceptParameters
    step_path: str
    script_path: str
    mass_g: float
    bbox_mm: tuple[float, float, float]
    tagged_regions: list[TaggedRegion]
    load_path_image_path: str | None = None


# --- M5: Concept Screening & Selection ---

class ScreeningCheck(BaseModel):
    name: str
    status: Literal["PASS", "FAIL", "NOT_EVALUATED"]
    value: float | None = None
    operator: str | None = None
    limit: float | None = None
    unit: str = ""
    margin: float | None = None


class ScreeningMeshSensitivity(BaseModel):
    comparison_mesh_size_mm: float
    status: Literal["UNCHANGED", "OUTCOME_CHANGED", "NOT_EVALUATED"]
    analysis_method: str | None = None
    checks: list[ScreeningCheck] = Field(default_factory=list)
    changed_checks: list[str] = Field(default_factory=list)


class ConceptScore(BaseModel):
    """Coarse FEA and DFM metrics for one concept."""
    concept_id: str
    mass_g: float
    dfm_pass: bool
    dfm_violations: list[str] = Field(default_factory=list)
    coarse_max_von_mises_MPa: float | None
    coarse_first_mode_Hz: float | None
    coarse_vertical_stiffness_kN_mm: float | None
    coarse_fore_aft_stiffness_kN_mm: float | None = None
    coarse_analysis_method: str = "unspecified"
    coarse_stress_statistic: str = "99.5th percentile"
    weighted_score: float | None
    gate_status: Literal["ELIGIBLE", "FLAGGED", "NOT_EVALUATED"] = "NOT_EVALUATED"
    gate_checks: list[ScreeningCheck] = Field(default_factory=list)
    gate_notes: list[str] = Field(default_factory=list)
    mesh_sensitivity: ScreeningMeshSensitivity | None = None
    ai_rationale: str


class ScreeningResult(BaseModel):
    """M5 output: comparison matrix and engineer-selected concept."""
    scores: list[ConceptScore]
    recommended_concept_id: str | None
    selected_concept_id: str | None = None
    selection_rationale: str = ""
    methodology_notes: list[str] = Field(default_factory=list)


# --- M6: Design Risk Analysis (DFMEA) ---

class DfmeaRow(BaseModel):
    """AIAG-VDA 7-step DFMEA item linked to prevention rules and detection tests."""
    item_id: str
    function_and_req_ids: list[str]
    failure_mode: str
    failure_effect: str
    severity: int | None = Field(default=None, ge=1, le=10)
    failure_cause: str
    prevention_control: str
    occurrence: int | None = Field(default=None, ge=1, le=10)
    detection_control: str
    detection: int | None = Field(default=None, ge=1, le=10)
    action_priority: Literal["H", "M", "L", "PENDING_REVIEW"] = "PENDING_REVIEW"
    special_characteristic: Literal["Safety", "Fit_Function", "None"] = "None"
    linked_dvp_id: str | None = None


# --- M7: Requirements to Test Cases (DVP) ---

class AcceptanceCheck(BaseModel):
    metric: Literal[
        "max_von_mises_MPa", "max_displacement_mm", "residual_displacement_mm", "first_frequency_Hz",
        "vertical_stiffness_kN_mm", "fore_aft_stiffness_kN_mm",
    ]
    operator: Literal["<", "<=", ">", ">="]
    limit: float
    unit: str


class ReportCriterion(BaseModel):
    id: str
    requirement_id: str
    text: str


class DvpLoadCase(BaseModel):
    """Machine-readable CAE load case or physical test procedure linked to RTM."""
    dvp_id: str
    load_case_id: str
    name: str
    verification_type: Literal["CAE", "PHYSICAL_TEST"]
    analysis_type: Literal["linear_static", "nonlinear_static", "modal", "fatigue_post", "rig_test"]
    req_ids: list[str]
    fixture_tags: list[str]
    load_target_tag: str
    force_vector_N: tuple[float, float, float] = (0.0, 0.0, 0.0)
    moment_vector_Nm: tuple[float, float, float] = (0.0, 0.0, 0.0)
    unload_after_load: bool = False
    acceptance_criterion: str
    acceptance_checks: list[AcceptanceCheck] = Field(default_factory=list)
    report_criteria: list[ReportCriterion] = Field(default_factory=list)
    acceptance_status: Literal["DEFINED", "PARTIAL", "INCOMPLETE"] = "INCOMPLETE"
    modeling_limitations: list[str] = Field(default_factory=list)
    sample_size: int = 0
    instrumentation: list[str] = Field(default_factory=list)


# --- M8: CAD to CAE Model ---

class MeshQualityReport(BaseModel):
    """Mesh diagnostics and SOP compliance output from M8."""
    concept_id: str
    mesh_file: str
    element_type: str
    node_count: int
    element_count: int
    min_jacobian: float
    max_aspect_ratio: float
    sop_compliant: bool
    sop_deviations: list[str] = Field(default_factory=list)
    local_refinement_evidence: dict[str, float | str] = Field(default_factory=dict)
    ai_deviation_explanation: str = ""


class SolverDeckArtifact(BaseModel):
    """Generated CalculiX input deck for a single DVP load case."""
    dvp_id: str
    concept_id: str
    inp_path: str
    mesh_report: MeshQualityReport


# --- Shared Gate & AI Audit Backbone ---

class GateApproval(BaseModel):
    """Human-in-the-loop sign-off record at each module gate."""
    module_id: Literal["M4", "M5", "M6", "M7", "M8"]
    approved: bool
    checks_passed: bool | None = None
    approver: str
    timestamp: datetime
    notes: str = ""


class AiLogEntry(BaseModel):
    """Traceable AI action log for M19 dossier and M20 change impact."""
    module_id: str
    step_name: str
    sources_used: list[str]
    inputs_summary: str
    output_path: str
    deterministic_checks_passed: bool
    timestamp: datetime
