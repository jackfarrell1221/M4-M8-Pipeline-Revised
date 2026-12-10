"""Parametric build123d sheet-metal bracket templates for M4."""

from __future__ import annotations

import json
import math
from pathlib import Path

from build123d import (
    Align,
    Axis,
    BuildLine,
    BuildPart,
    BuildSketch,
    Cylinder,
    Kind,
    Locations,
    Mode,
    Plane,
    Polyline,
    SlotOverall,
    export_step,
    extrude,
    fillet,
    make_face,
    offset,
)

from modules.m4_concepts.dfm_check import DfmCheckResult, check_concept_dfm
from schemas.pipeline import ConceptArtifact, ConceptParameters, TaggedRegion


def default_rear_inboard_concepts() -> list[ConceptParameters]:
    """Return 5 parametric concepts across 4 sheet-metal templates for the rear-inboard foot."""
    return [
        ConceptParameters(
            concept_id="C1_hat_rib_2p5",
            template_name="hat_with_rib",
            foot_position="rear_inboard",
            thickness_mm=2.5,
            height_mm=55.0,
            base_length_mm=132.0,
            base_width_mm=50.0,
            top_flange_length_mm=48.0,
            side_flange_height_mm=0.0,
            inside_bend_radius_mm=3.0,
            rib_depth_mm=5.0,
            rib_width_mm=6.0,
        ),
        ConceptParameters(
            concept_id="C2_hat_heavy_3p0",
            template_name="hat_with_rib",
            foot_position="rear_inboard",
            thickness_mm=3.0,
            height_mm=55.0,
            base_length_mm=136.0,
            base_width_mm=52.0,
            top_flange_length_mm=50.0,
            side_flange_height_mm=0.0,
            inside_bend_radius_mm=3.5,
            rib_depth_mm=4.0,
            rib_width_mm=8.0,
        ),
        ConceptParameters(
            concept_id="C3_flanged_L_2p5",
            template_name="flanged_L",
            foot_position="rear_inboard",
            thickness_mm=2.5,
            height_mm=55.0,
            base_length_mm=84.0,
            base_width_mm=56.0,
            top_flange_length_mm=42.0,
            side_flange_height_mm=18.0,
            inside_bend_radius_mm=3.0,
            rib_depth_mm=0.0,
            rib_width_mm=0.0,
        ),
        ConceptParameters(
            concept_id="C4_u_channel_2p6",
            template_name="u_channel",
            foot_position="rear_inboard",
            thickness_mm=2.6,
            height_mm=55.0,
            base_length_mm=84.0,
            base_width_mm=58.0,
            top_flange_length_mm=24.0,
            side_flange_height_mm=55.0,
            inside_bend_radius_mm=3.0,
            rib_depth_mm=0.0,
            rib_width_mm=0.0,
        ),
        ConceptParameters(
            concept_id="C5_gusseted_L_2p8",
            template_name="gusseted_L",
            foot_position="rear_inboard",
            thickness_mm=2.8,
            height_mm=55.0,
            base_length_mm=76.0,
            base_width_mm=55.0,
            top_flange_length_mm=38.0,
            side_flange_height_mm=50.0,
            inside_bend_radius_mm=3.0,
            rib_depth_mm=0.0,
            rib_width_mm=0.0,
        ),
    ]


def _make_sheet_profile_2d(pts_xz: list[tuple[float, float]], t: float, r_in: float):
    """Create a constant-thickness 2D sheet-metal face from a centerline polyline (call outside BuildPart)."""
    r_cl = r_in + t / 2.0
    cl_wire = Polyline(*pts_xz)
    filleted = cl_wire.fillet_2d(r_cl, cl_wire.vertices()[1:-1])
    band = offset(filleted, amount=t / 2.0, kind=Kind.ARC)
    return make_face(band)


def _build_hat_with_rib(params: ConceptParameters) -> tuple[BuildPart, dict[str, float], list[TaggedRegion]]:
    """Build a hat-section riser foot with floor bolt, track bolt, locating features, and web ribs."""
    t = params.thickness_mm
    h = params.height_mm
    l_base = params.base_length_mm
    w = params.base_width_mm
    l_top = params.top_flange_length_mm
    r_in = params.inside_bend_radius_mm

    # Mild web draft (5 mm) for progressive-die formability (SRB-MFG-004)
    dx_web = 5.0
    x_top = l_top / 2.0
    x_bot = x_top + dx_web
    # Subtract t/2 so arc end-caps of offset(t/2) stay exactly within base_length_mm
    x_end = l_base / 2.0 - t / 2.0

    # Key hole coordinates (verified against DFM & KOZ-07)
    x_floor_bolt = -(x_bot + x_end) / 2.0 + 1.0 if l_base < 125.0 else -(x_bot + x_end) / 2.0 - 1.0
    x_loc_front = (x_bot + x_end) / 2.0
    y_loc_offset = min(12.0, w / 2.0 - 12.0)

    profile_face = _make_sheet_profile_2d(
        [
            (-x_end, t / 2.0),
            (-x_bot, t / 2.0),
            (-x_top, h - t / 2.0),
            (x_top, h - t / 2.0),
            (x_bot, t / 2.0),
            (x_end, t / 2.0),
        ],
        t=t,
        r_in=r_in,
    )

    with BuildPart() as bp:
        # 1. Hat cross-section in XZ, extruded symmetrically in Y
        with BuildSketch(Plane.XZ):
            from build123d import insert
            insert(profile_face)
        extrude(amount=w / 2.0, both=True)

        # 2. Optional web stiffening flanges along +/-Y edges bridging floor pad -> webs -> top
        if params.rib_depth_mm > 0 and params.rib_width_mm > 0:
            from build123d import Box
            gusset_t = min(t, params.rib_width_mm)
            gusset_y = w / 2.0 - gusset_t / 2.0
            gusset_h = h * 0.55
            gusset_z = gusset_h / 2.0 + t / 2.0
            gusset_span = dx_web + params.rib_depth_mm * 2.0
            gusset_x = (x_top + x_bot) / 2.0
            for sx in (-1.0, 1.0):
                for sy in (-1.0, 1.0):
                    with Locations((sx * gusset_x, sy * gusset_y, gusset_z)):
                        Box(gusset_span, gusset_t, gusset_h)

        # 3. Top track-mounting hole (M10 track bolt)
        with Locations((0.0, 0.0, h)):
            Cylinder(
                radius=params.track_hole_dia_mm / 2.0,
                height=t * 4.0,
                mode=Mode.SUBTRACT,
            )

        # 4. Rear floor bolt clearance hole (Ø11 mm, SRB-INT-007)
        with Locations((x_floor_bolt, 0.0, 0.0)):
            Cylinder(
                radius=params.floor_hole_dia_mm / 2.0,
                height=t * 4.0,
                mode=Mode.SUBTRACT,
            )

        # 5. Front floor 4-way locating hole (Datum B, Ø8 mm) & 2-way slot (Datum C, 8x10 mm)
        with Locations((x_loc_front, -y_loc_offset, 0.0)):
            Cylinder(
                radius=params.locating_hole_dia_mm / 2.0,
                height=t * 4.0,
                mode=Mode.SUBTRACT,
            )
        with Locations((x_loc_front, y_loc_offset, 0.0)):
            with BuildSketch(Plane.XY):
                SlotOverall(10.0, params.locating_hole_dia_mm)
            extrude(amount=t * 2.0, both=True, mode=Mode.SUBTRACT)

    # Geometric DFM metrics
    hole_to_edge = min(
        x_end - abs(x_floor_bolt) - params.floor_hole_dia_mm / 2.0,
        w / 2.0 - y_loc_offset - params.locating_hole_dia_mm / 2.0,
    )
    hole_to_bend = min(
        abs(x_floor_bolt) - x_bot - r_in - params.floor_hole_dia_mm / 2.0,
        x_top - r_in - params.track_hole_dia_mm / 2.0,
    )
    min_flange_flat = x_end - x_bot - r_in
    tool_clearance_radial = min(
        abs(x_floor_bolt) - x_bot,
        x_top,
    )

    dfm_metrics = {
        "hole_to_edge_mm": hole_to_edge,
        "hole_to_bend_mm": hole_to_bend,
        "min_flange_flat_mm": min_flange_flat,
        "tool_clearance_radial_mm": tool_clearance_radial,
    }

    r_fb = params.floor_hole_dia_mm / 2.0 + 0.5
    r_tb = params.track_hole_dia_mm / 2.0 + 0.5
    r_loc = params.locating_hole_dia_mm / 2.0 + 0.5

    regions = [
        TaggedRegion(
            tag="floor_pad_bottom",
            entity_type="face",
            centroid_mm=(0.0, 0.0, 0.0),
            normal=(0.0, 0.0, -1.0),
            bbox_min_mm=(-x_end - 0.5, -w / 2.0 - 0.5, -0.2),
            bbox_max_mm=(x_end + 0.5, w / 2.0 + 0.5, 0.2),
        ),
        TaggedRegion(
            tag="floor_mount_hole",
            entity_type="face",
            centroid_mm=(x_floor_bolt, 0.0, t / 2.0),
            bbox_min_mm=(x_floor_bolt - r_fb, -r_fb, -0.2),
            bbox_max_mm=(x_floor_bolt + r_fb, r_fb, t + 0.2),
        ),
        TaggedRegion(
            tag="track_face_datum_A",
            entity_type="face",
            centroid_mm=(0.0, 0.0, h),
            normal=(0.0, 0.0, 1.0),
            bbox_min_mm=(-x_top + r_in, -w / 2.0 - 0.5, h - 0.2),
            bbox_max_mm=(x_top - r_in, w / 2.0 + 0.5, h + 0.2),
        ),
        TaggedRegion(
            tag="track_mount_hole",
            entity_type="face",
            centroid_mm=(0.0, 0.0, h - t / 2.0),
            bbox_min_mm=(-r_tb, -r_tb, h - t - 0.2),
            bbox_max_mm=(r_tb, r_tb, h + 0.2),
        ),
        TaggedRegion(
            tag="locating_hole_B",
            entity_type="face",
            centroid_mm=(x_loc_front, -y_loc_offset, t / 2.0),
            bbox_min_mm=(x_loc_front - r_loc, -y_loc_offset - r_loc, -0.2),
            bbox_max_mm=(x_loc_front + r_loc, -y_loc_offset + r_loc, t + 0.2),
        ),
        TaggedRegion(
            tag="locating_slot_C",
            entity_type="face",
            centroid_mm=(x_loc_front, y_loc_offset, t / 2.0),
            bbox_min_mm=(x_loc_front - 5.5, y_loc_offset - r_loc, -0.2),
            bbox_max_mm=(x_loc_front + 5.5, y_loc_offset + r_loc, t + 0.2),
        ),
    ]

    return bp, dfm_metrics, regions


def _build_flanged_l(
    params: ConceptParameters,
    add_gussets: bool = False,
    draft_locators: bool = False,
) -> tuple[BuildPart, dict[str, float], list[TaggedRegion]]:
    """Build a Z/L-channel riser foot, optionally with +/-Y side stiffening gussets."""
    t = params.thickness_mm
    h = params.height_mm
    l_base = params.base_length_mm
    w = params.base_width_mm
    l_top = params.top_flange_length_mm
    r_in = params.inside_bend_radius_mm
    r_cl = r_in + t / 2.0

    # Z-profile from x_left (top) down web at x=0 to x_right (floor), accounting for t/2 end caps
    x_left = -(l_top - t / 2.0)
    x_web = 0.0
    x_right = (l_base - l_top) - t / 2.0

    x_floor_bolt = 19.0
    x_track_bolt = -19.0
    locator_x, locator_y = 24.0, 14.0  # Review layout only. Vehicle datum coordinates are still needed.
    if draft_locators and (x_right < locator_x + 8.0 or w / 2.0 < locator_y + 4.0 + t + 3.0):
        raise ValueError("The draft locating features do not fit within this floor pad.")

    profile_face = _make_sheet_profile_2d(
        [
            (x_left, h - t / 2.0),
            (x_web, h - t / 2.0),
            (x_web, t / 2.0),
            (x_right, t / 2.0),
        ],
        t=t,
        r_in=r_in,
    )

    with BuildPart() as bp:
        from build123d import Box, insert
        with BuildSketch(Plane.XZ):
            insert(profile_face)
        extrude(amount=w / 2.0, both=True)

        if add_gussets:
            # Dual side stiffening flanges along +/-Y edges (leaving >= 16 mm tool clearance around center)
            gusset_h = max(10.0, min(h - t * 2.0, params.side_flange_height_mm or h * 0.65))
            gusset_len_floor = max(10.0, x_right - 4.0)
            gusset_len_top = max(10.0, abs(x_left) - 4.0)
            for sy in (-1.0, 1.0):
                y_pos = sy * (w / 2.0 - t / 2.0)
                with Locations((gusset_len_floor / 2.0, y_pos, gusset_h / 2.0 + t / 2.0)):
                    Box(gusset_len_floor, t, gusset_h)
                with Locations((-gusset_len_top / 2.0, y_pos, h - gusset_h / 2.0 - t / 2.0)):
                    Box(gusset_len_top, t, gusset_h)

        # Track hole
        with Locations((x_track_bolt, 0.0, h)):
            Cylinder(radius=params.track_hole_dia_mm / 2.0, height=t * 4.0, mode=Mode.SUBTRACT)

        # Floor hole
        with Locations((x_floor_bolt, 0.0, 0.0)):
            Cylinder(radius=params.floor_hole_dia_mm / 2.0, height=t * 4.0, mode=Mode.SUBTRACT)
        if draft_locators:
            with Locations((locator_x, -locator_y, 0)):
                Cylinder(radius=4.0, height=t * 4.0, mode=Mode.SUBTRACT)
            with BuildSketch(Plane.XY.offset(-t)):
                with Locations((locator_x, locator_y)):
                    SlotOverall(10.0, 8.0)
            extrude(amount=3 * t, mode=Mode.SUBTRACT)

    tool_rad = min(x_floor_bolt, abs(x_track_bolt))
    if add_gussets:
        tool_rad = min(tool_rad, w / 2.0 - t)

    dfm_metrics = {
        "hole_to_edge_mm": min(x_right - x_floor_bolt - params.floor_hole_dia_mm / 2.0, w / 2.0 - 6.0),
        "hole_to_bend_mm": min(x_floor_bolt - r_in - params.floor_hole_dia_mm / 2.0, abs(x_track_bolt) - r_in - params.track_hole_dia_mm / 2.0),
        "min_flange_flat_mm": min(x_right - r_in, abs(x_left) - r_in),
        "tool_clearance_radial_mm": tool_rad,
    }

    r_fb = params.floor_hole_dia_mm / 2.0 + 0.5
    r_tb = params.track_hole_dia_mm / 2.0 + 0.5

    regions = [
        TaggedRegion(
            tag="floor_pad_bottom",
            entity_type="face",
            centroid_mm=(x_right / 2.0, 0.0, 0.0),
            normal=(0.0, 0.0, -1.0),
            bbox_min_mm=(-t, -w / 2.0 - 0.5, -0.2),
            bbox_max_mm=(x_right + 0.5, w / 2.0 + 0.5, 0.2),
        ),
        TaggedRegion(
            tag="floor_mount_hole",
            entity_type="face",
            centroid_mm=(x_floor_bolt, 0.0, t / 2.0),
            bbox_min_mm=(x_floor_bolt - r_fb, -r_fb, -0.2),
            bbox_max_mm=(x_floor_bolt + r_fb, r_fb, t + 0.2),
        ),
        TaggedRegion(
            tag="track_face_datum_A",
            entity_type="face",
            centroid_mm=(x_left / 2.0, 0.0, h),
            normal=(0.0, 0.0, 1.0),
            bbox_min_mm=(x_left - 0.5, -w / 2.0 - 0.5, h - 0.2),
            bbox_max_mm=(-r_in, w / 2.0 + 0.5, h + 0.2),
        ),
        TaggedRegion(
            tag="track_mount_hole",
            entity_type="face",
            centroid_mm=(x_track_bolt, 0.0, h - t / 2.0),
            bbox_min_mm=(x_track_bolt - r_tb, -r_tb, h - t - 0.2),
            bbox_max_mm=(x_track_bolt + r_tb, r_tb, h + 0.2),
        ),
    ]
    if draft_locators:
        for tag, y, half_x in (("locating_hole_B", -locator_y, 4.5), ("locating_slot_C", locator_y, 5.5)):
            regions.append(TaggedRegion(tag=tag, entity_type="face", centroid_mm=(locator_x, y, t / 2),
                                        bbox_min_mm=(locator_x - half_x, y - 4.5, -0.2),
                                        bbox_max_mm=(locator_x + half_x, y + 4.5, t + 0.2)))
    return bp, dfm_metrics, regions


def _build_u_channel(params: ConceptParameters) -> tuple[BuildPart, dict[str, float], list[TaggedRegion]]:
    """Build a U-channel riser foot: wide floor U-base + vertical side walls + top track saddle."""
    t = params.thickness_mm
    h = params.height_mm
    l_base = params.base_length_mm
    w = params.base_width_mm
    l_top = params.top_flange_length_mm
    r_in = params.inside_bend_radius_mm

    # Floor baseplate spans [-l_base/2, +l_base/2] in X and [-w/2, +w/2] in Y
    # Two vertical side webs rise along +/-Y over x in [-l_top/2, +l_top/2], bridged by top track pad
    y_wall = w / 2.0 - t / 2.0
    u_profile = _make_sheet_profile_2d(
        [
            (-y_wall, h - t / 2.0),
            (-y_wall, t / 2.0),
            (y_wall, t / 2.0),
            (y_wall, h - t / 2.0),
        ],
        t=t,
        r_in=r_in,
    )

    x_floor_bolt = -(l_base / 2.0 - 13.0)
    x_loc_front = l_base / 2.0 - 13.0
    y_loc_offset = min(11.0, w / 2.0 - t - 10.0)
    wall_len = l_base - 6.0  # Extend +/-Y side walls across both bolts so floor pad cannot cantilever

    with BuildPart() as bp:
        from build123d import Box, insert
        # 1. Floor baseplate along full base_length_mm
        with Locations((0.0, 0.0, t / 2.0)):
            Box(l_base, w, t)

        # 2. Full-length U-channel side walls spanning across the floor bolt & top saddle
        with BuildSketch(Plane.YZ):
            insert(u_profile)
        extrude(amount=wall_len / 2.0, both=True)

        # 3. Top track saddle bridging the two U-walls at z=h (leaving >= 16 mm socket access to floor bolt)
        with Locations((0.0, 0.0, h - t / 2.0)):
            Box(l_top, w, t)

        # 4. Track bolt hole
        with Locations((0.0, 0.0, h)):
            Cylinder(radius=params.track_hole_dia_mm / 2.0, height=t * 4.0, mode=Mode.SUBTRACT)

        # 5. Floor bolt clearance hole
        with Locations((x_floor_bolt, 0.0, 0.0)):
            Cylinder(radius=params.floor_hole_dia_mm / 2.0, height=t * 4.0, mode=Mode.SUBTRACT)

        # 6. Locating hole (Datum B) & slot (Datum C)
        with Locations((x_loc_front, -y_loc_offset, 0.0)):
            Cylinder(radius=params.locating_hole_dia_mm / 2.0, height=t * 4.0, mode=Mode.SUBTRACT)
        with Locations((x_loc_front, y_loc_offset, 0.0)):
            with BuildSketch(Plane.XY):
                SlotOverall(10.0, params.locating_hole_dia_mm)
            extrude(amount=t * 2.0, both=True, mode=Mode.SUBTRACT)

    dfm_metrics = {
        "hole_to_edge_mm": min(
            l_base / 2.0 - abs(x_floor_bolt) - params.floor_hole_dia_mm / 2.0,
            l_top / 2.0 - params.track_hole_dia_mm / 2.0,
        ),
        "hole_to_bend_mm": min(
            w / 2.0 - t - r_in - params.floor_hole_dia_mm / 2.0,
            w / 2.0 - t - r_in - params.track_hole_dia_mm / 2.0,
        ),
        "min_flange_flat_mm": min(l_base / 2.0 - l_top / 2.0, l_top),
        "tool_clearance_radial_mm": min(
            abs(x_floor_bolt) - l_top / 2.0,
            w / 2.0 - t,
        ),
    }

    r_fb = params.floor_hole_dia_mm / 2.0 + 0.5
    r_tb = params.track_hole_dia_mm / 2.0 + 0.5
    r_loc = params.locating_hole_dia_mm / 2.0 + 0.5

    regions = [
        TaggedRegion(
            tag="floor_pad_bottom",
            entity_type="face",
            centroid_mm=(0.0, 0.0, 0.0),
            normal=(0.0, 0.0, -1.0),
            bbox_min_mm=(-l_base / 2.0 - 0.5, -w / 2.0 - 0.5, -0.2),
            bbox_max_mm=(l_base / 2.0 + 0.5, w / 2.0 + 0.5, 0.2),
        ),
        TaggedRegion(
            tag="floor_mount_hole",
            entity_type="face",
            centroid_mm=(x_floor_bolt, 0.0, t / 2.0),
            bbox_min_mm=(x_floor_bolt - r_fb, -r_fb, -0.2),
            bbox_max_mm=(x_floor_bolt + r_fb, r_fb, t + 0.2),
        ),
        TaggedRegion(
            tag="track_face_datum_A",
            entity_type="face",
            centroid_mm=(0.0, 0.0, h),
            normal=(0.0, 0.0, 1.0),
            bbox_min_mm=(-l_top / 2.0 - 0.5, -w / 2.0 - 0.5, h - 0.2),
            bbox_max_mm=(l_top / 2.0 + 0.5, w / 2.0 + 0.5, h + 0.2),
        ),
        TaggedRegion(
            tag="track_mount_hole",
            entity_type="face",
            centroid_mm=(0.0, 0.0, h - t / 2.0),
            bbox_min_mm=(-r_tb, -r_tb, h - t - 0.2),
            bbox_max_mm=(r_tb, r_tb, h + 0.2),
        ),
        TaggedRegion(
            tag="locating_hole_B",
            entity_type="face",
            centroid_mm=(x_loc_front, -y_loc_offset, t / 2.0),
            bbox_min_mm=(x_loc_front - r_loc, -y_loc_offset - r_loc, -0.2),
            bbox_max_mm=(x_loc_front + r_loc, -y_loc_offset + r_loc, t + 0.2),
        ),
        TaggedRegion(
            tag="locating_slot_C",
            entity_type="face",
            centroid_mm=(x_loc_front, y_loc_offset, t / 2.0),
            bbox_min_mm=(x_loc_front - 5.5, y_loc_offset - r_loc, -0.2),
            bbox_max_mm=(x_loc_front + 5.5, y_loc_offset + r_loc, t + 0.2),
        ),
    ]
    return bp, dfm_metrics, regions


def generate_concept(
    params: ConceptParameters,
    out_dir: Path,
    spec_path: Path = Path("inputs/srb_req_001.json"),
    load_path_image_path: str | None = None,
    *,
    draft_locators: bool = False,
) -> tuple[ConceptArtifact, DfmCheckResult]:
    """Build parametric CAD, export STEP + metadata JSON, and run deterministic DFM check."""
    out_dir.mkdir(parents=True, exist_ok=True)
    if params.template_name == "hat_with_rib":
        bp, dfm_metrics, regions = _build_hat_with_rib(params)
    elif params.template_name == "flanged_L":
        bp, dfm_metrics, regions = _build_flanged_l(params, add_gussets=False)
    elif params.template_name == "gusseted_L":
        bp, dfm_metrics, regions = _build_flanged_l(params, add_gussets=True, draft_locators=draft_locators)
    elif params.template_name == "u_channel":
        bp, dfm_metrics, regions = _build_u_channel(params)
    else:
        raise ValueError(f"Unsupported template: {params.template_name}")

    solid = bp.part
    bb = solid.bounding_box()
    bbox_mm = (
        round(bb.max.X - bb.min.X, 3),
        round(bb.max.Y - bb.min.Y, 3),
        round(bb.max.Z - bb.min.Z, 3),
    )
    material = json.loads(spec_path.read_text(encoding="utf-8"))["material"]
    mass_g = round(solid.volume * material["density_kg_m3"] * 1e-6, 2)

    step_path = out_dir / f"{params.concept_id}.step"
    export_step(solid, str(step_path))

    meta_path = out_dir / f"{params.concept_id}_metadata.json"
    artifact = ConceptArtifact(
        parameters=params,
        step_path=str(step_path),
        script_path=str(Path(__file__)),
        mass_g=mass_g,
        bbox_mm=bbox_mm,
        tagged_regions=regions,
        load_path_image_path=load_path_image_path,
    )
    meta_path.write_text(artifact.model_dump_json(indent=2), encoding="utf-8")

    dfm_res = check_concept_dfm(
        params=params,
        mass_g=mass_g,
        bbox_mm=bbox_mm,
        spec_path=spec_path,
        **dfm_metrics,
    )
    if not {"locating_hole_B", "locating_slot_C"}.issubset({region.tag for region in regions}):
        dfm_res.warnings.append("SRB-INT-008: Concept has no modeled B/C locating features.")
    elif draft_locators:
        dfm_res.warnings.append("SRB-INT-008: Draft locator centers and slot orientation need the vehicle mating drawing.")
    dfm_res.warnings.extend([
        "SRB-CST-001: CAD mass covers the bracket solid. Verify the assembled foot and four-foot set.",
        "SRB-PKG-004 / SRB-ASM-003: Full vehicle keep-outs and axial tool access need an assembly check.",
        "SRB-MFG-003: Bend relief and prototype bend tolerance need separate verification.",
    ])
    return artifact, dfm_res

