"""Deterministic sheet-metal DFM and packaging checker for SRB-REQ-001."""

from __future__ import annotations

import json
from pathlib import Path
from pydantic import BaseModel, Field

from schemas.pipeline import ConceptParameters


class DfmCheckResult(BaseModel):
    concept_id: str
    passed: bool
    violations: list[str]
    warnings: list[str]
    unevaluated_checks: list[str] = Field(default_factory=list)
    metrics: dict[str, float]


def check_concept_dfm(
    params: ConceptParameters,
    mass_g: float,
    bbox_mm: tuple[float, float, float],
    spec_path: Path = Path("inputs/srb_req_001.json"),
    hole_to_edge_mm: float | None = None,
    hole_to_bend_mm: float | None = None,
    min_flange_flat_mm: float | None = None,
    tool_clearance_radial_mm: float | None = None,
) -> DfmCheckResult:
    """Validate concept geometry and parameters against SRB-REQ-001 DFM, envelope, and mass rules."""
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    rules = spec["dfm_rules"]
    t = params.thickness_mm
    r = params.inside_bend_radius_mm

    violations: list[str] = []
    warnings: list[str] = []
    unevaluated: list[str] = []
    t_min, t_max = spec["material"]["thickness_range_mm"]
    if not t_min <= t <= t_max:
        violations.append(f"SRB-MAT-008: Sheet thickness {t:g} mm outside {t_min:g} to {t_max:g} mm")

    # 1. Envelope (A17 / SRB-PKG-001)
    is_front = params.foot_position.startswith("front")
    env_limit = spec["assumptions"]["A17"]["front_xyz_mm" if is_front else "rear_xyz_mm"]
    for axis, val, lim in zip(("X", "Y", "Z"), bbox_mm, env_limit):
        if val > lim + 1e-6:
            violations.append(f"SRB-PKG-001: {axis}={val:.2f} mm exceeds {params.foot_position} limit {lim} mm")

    # 2. Bare CAD mass is a lower bound for the complete foot mass (A23).
    max_mass = spec["assumptions"]["A23"]["max_mass_g_per_foot"]
    if mass_g > max_mass:
        violations.append(f"SRB-CST-001: CAD mass {mass_g:.1f} g exceeds {max_mass:.1f} g per foot")

    # 3. Inside bend radius >= 1*t (SRB-MFG-003)
    min_r = rules["min_inside_bend_radius_factor_t"] * t
    if r < min_r - 1e-6:
        violations.append(f"SRB-MFG-003: Inside bend radius {r:.2f} mm < 1*t ({min_r:.2f} mm)")

    # 4. Minimum hole diameter >= t
    min_hole_req = rules["min_hole_diameter_factor_t"] * t
    smallest_hole = min(params.floor_hole_dia_mm, params.track_hole_dia_mm, params.locating_hole_dia_mm)
    if smallest_hole < min_hole_req - 1e-6:
        violations.append(f"SRB-MFG-003: Smallest hole {smallest_hole:.2f} mm < t ({min_hole_req:.2f} mm)")

    # 5. Minimum flange flat >= 4*t
    min_flange_req = rules["min_flange_length_factor_t"] * t
    if min_flange_flat_mm is None:
        unevaluated.append("Minimum flange flat length")
    elif min_flange_flat_mm < min_flange_req - 1e-6:
        violations.append(
            f"SRB-MFG-003: Flat flange {min_flange_flat_mm:.2f} mm < 4*t ({min_flange_req:.2f} mm)"
        )

    # 6. Hole-to-edge >= 2*t
    min_edge_req = rules["min_hole_to_edge_factor_t"] * t
    if hole_to_edge_mm is None:
        unevaluated.append("Hole-to-edge distance")
    elif hole_to_edge_mm < min_edge_req - 1e-6:
        violations.append(
            f"SRB-MFG-003: Hole-to-edge {hole_to_edge_mm:.2f} mm < 2*t ({min_edge_req:.2f} mm)"
        )

    # 7. Hole-to-bend line >= 2.5*t + R
    min_bend_dist_req = 2.5 * t + r
    if hole_to_bend_mm is None:
        unevaluated.append("Hole-to-bend distance")
    elif hole_to_bend_mm < min_bend_dist_req - 1e-6:
        violations.append(
            f"SRB-MFG-003: Hole-to-bend {hole_to_bend_mm:.2f} mm < 2.5*t+R ({min_bend_dist_req:.2f} mm)"
        )

    # 8. Tool access KOZ-07: >= 16 mm radial clearance for Ø32 mm nutrunner socket
    req_tool_radius = spec["assumptions"]["A22"]["tool_access_cyl_dia_mm"] / 2.0
    if tool_clearance_radial_mm is None:
        unevaluated.append("Tool access clearance")
    elif tool_clearance_radial_mm < req_tool_radius - 1e-6:
        violations.append(
            f"KOZ-07 / SRB-ASM-003: Bolt tool radial clearance {tool_clearance_radial_mm:.2f} mm < {req_tool_radius:.1f} mm"
        )

    # Warning for tight margin on mass
    if not violations and not unevaluated and mass_g > 0.9 * max_mass:
        warnings.append(f"Mass {mass_g:.1f} g is within 10% of {max_mass:.1f} g ceiling")

    return DfmCheckResult(
        concept_id=params.concept_id,
        passed=len(violations) == 0 and not unevaluated,
        violations=violations,
        warnings=warnings,
        unevaluated_checks=unevaluated,
        metrics={
            "mass_g": round(mass_g, 2),
            "min_bend_radius_req_mm": round(min_r, 2),
            "min_flange_req_mm": round(min_flange_req, 2),
            "min_hole_to_edge_req_mm": round(min_edge_req, 2),
            "min_hole_to_bend_req_mm": round(min_bend_dist_req, 2),
        },
    )

