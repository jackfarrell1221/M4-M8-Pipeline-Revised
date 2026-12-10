"""Gmsh Python API mesher producing C3D10 CalculiX meshes and tagged node sets."""

from __future__ import annotations

from pathlib import Path
import gmsh
import numpy as np
import yaml

from modules.m8_cae_prep.deck_builder import check_sop_compliance, explain_sop_deviations
from schemas.pipeline import MeshQualityReport, TaggedRegion


def _write_id_list(lines: list[str], ids: list[int], per_line: int = 12) -> None:
    for i in range(0, len(ids), per_line):
        chunk = ", ".join(str(x) for x in ids[i : i + per_line])
        lines.append(chunk)


def _curve_element_count(curve_tag: int) -> int:
    _, element_tags, _ = gmsh.model.mesh.getElements(1, curve_tag)
    return sum(len(tags) for tags in element_tags)


def _cylinder_radius(surface_tag: int) -> float | None:
    node_tags, coordinates, _ = gmsh.model.mesh.getNodes(2, surface_tag, includeBoundary=True)
    if not len(node_tags):
        return None
    params = gmsh.model.getParametrization(2, surface_tag, coordinates[:3])
    curvature_max, curvature_min, _, _ = gmsh.model.getPrincipalCurvatures(surface_tag, params[:2])
    values = [abs(float(value[0])) for value in (curvature_max, curvature_min) if abs(float(value[0])) > 1e-9]
    return 1.0 / max(values) if values else None


def _cylinder_arc_segments(surface_tag: int) -> int:
    node_tags, coordinates, _ = gmsh.model.mesh.getNodes(2, surface_tag, includeBoundary=True)
    if len(node_tags) < 3:
        return 0
    params = gmsh.model.getParametrization(2, surface_tag, coordinates)
    kmax, kmin, dmax, dmin = gmsh.model.getPrincipalCurvatures(surface_tag, params[:2])
    curvature, tangent = (
        (float(kmax[0]), np.asarray(dmax[:3], dtype=float))
        if abs(float(kmax[0])) >= abs(float(kmin[0]))
        else (float(kmin[0]), np.asarray(dmin[:3], dtype=float))
    )
    if abs(curvature) < 1e-9:
        return 0
    normal = np.asarray(gmsh.model.getNormal(surface_tag, params[:2]), dtype=float)
    axis = np.cross(tangent, normal)
    axis_norm = np.linalg.norm(axis)
    if axis_norm < 1e-9:
        return 0
    axis /= axis_norm

    points = np.asarray(coordinates, dtype=float).reshape(-1, 3)
    center = points[0] + normal / curvature
    radial = points - center
    radial -= np.outer(radial @ axis, axis)
    basis_u = radial[0] / max(np.linalg.norm(radial[0]), 1e-12)
    basis_v = np.cross(axis, basis_u)
    angles = np.arctan2(radial @ basis_v, radial @ basis_u) % (2.0 * np.pi)
    sorted_angles = np.sort(angles)
    gaps = np.diff(np.concatenate([sorted_angles, sorted_angles[:1] + 2.0 * np.pi]))
    arc_span = 2.0 * np.pi - float(np.max(gaps))

    index_by_tag = {int(tag): i for i, tag in enumerate(node_tags)}
    angle_steps: list[float] = []
    element_types, _, element_nodes = gmsh.model.mesh.getElements(2, surface_tag)
    for element_type, flat_nodes in zip(element_types, element_nodes):
        _, _, _, nodes_per_element, _, primary_nodes = gmsh.model.mesh.getElementProperties(element_type)
        if primary_nodes < 3:
            continue
        connectivity = np.asarray(flat_nodes, dtype=int).reshape(-1, nodes_per_element)[:, :primary_nodes]
        for tri in connectivity:
            for a, b in ((tri[0], tri[1]), (tri[1], tri[2]), (tri[2], tri[0])):
                ia, ib = index_by_tag.get(int(a)), index_by_tag.get(int(b))
                if ia is None or ib is None:
                    continue
                delta = (angles[ib] - angles[ia] + np.pi) % (2.0 * np.pi) - np.pi
                edge = points[ib] - points[ia]
                length = np.linalg.norm(edge)
                if abs(delta) > 1e-5 and length > 1e-12 and abs(float(edge @ axis)) / length < 0.65:
                    angle_steps.append(abs(float(delta)))
    if not angle_steps or arc_span <= 0:
        return 0
    return max(0, int(round(arc_span / float(np.median(angle_steps)))))


def mesh_step_for_calculix(
    concept_id: str,
    step_path: Path,
    tagged_regions: list[TaggedRegion],
    out_dir: Path,
    sop_path: Path = Path("inputs/cae_sop.yaml"),
    coarse: bool = False,
    sheet_thickness_mm: float | None = None,
    inside_bend_radius_mm: float | None = None,
) -> tuple[Path, Path, MeshQualityReport]:
    """Mesh a STEP solid into C3D10 elements and extract NSETs from TaggedRegions."""
    sop = yaml.safe_load(sop_path.read_text(encoding="utf-8"))
    global_size = float(sop["mesh"]["global_size_mm"]["coarse_m5" if coarse else "detailed_m8"])
    min_through = int(sop["mesh"]["local_refinement"]["min_elements_through_thickness"])
    if not coarse and sheet_thickness_mm is not None and sheet_thickness_mm > 0:
        global_size = min(global_size, sheet_thickness_mm / min_through)

    out_dir.mkdir(parents=True, exist_ok=True)
    mesh_inp_path = out_dir / f"{concept_id}_mesh.inp"
    sets_inp_path = out_dir / f"{concept_id}_sets.inp"

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add(concept_id)
        gmsh.model.occ.importShapes(str(step_path))
        gmsh.model.occ.synchronize()

        gmsh.option.setNumber("Mesh.CharacteristicLengthMin", global_size * 0.35)
        gmsh.option.setNumber("Mesh.CharacteristicLengthMax", global_size)
        gmsh.option.setNumber("Mesh.CharacteristicLengthFromCurvature", 1)
        gmsh.option.setNumber("Mesh.MinimumElementsPerTwoPi", 16)
        gmsh.option.setNumber("Mesh.Optimize", 1)
        gmsh.option.setNumber("Mesh.OptimizeNetgen", 1)
        gmsh.option.setNumber("Mesh.ElementOrder", 2)
        gmsh.option.setNumber("Mesh.HighOrderOptimize", 2)

        # Refine locally around holes/slots
        hole_surf_tags: list[int] = []
        for reg in tagged_regions:
            if "hole" in reg.tag or "slot" in reg.tag:
                ents = gmsh.model.getEntitiesInBoundingBox(
                    *reg.bbox_min_mm, *reg.bbox_max_mm, dim=2
                )
                hole_surf_tags.extend(tag for _, tag in ents)

        if hole_surf_tags:
            f_dist = gmsh.model.mesh.field.add("Distance")
            gmsh.model.mesh.field.setNumbers(f_dist, "SurfacesList", list(set(hole_surf_tags)))
            f_thresh = gmsh.model.mesh.field.add("Threshold")
            gmsh.model.mesh.field.setNumber(f_thresh, "InField", f_dist)
            gmsh.model.mesh.field.setNumber(f_thresh, "SizeMin", global_size * 0.45)
            gmsh.model.mesh.field.setNumber(f_thresh, "SizeMax", global_size)
            gmsh.model.mesh.field.setNumber(f_thresh, "DistMin", 1.0)
            gmsh.model.mesh.field.setNumber(f_thresh, "DistMax", 8.0)
            gmsh.model.mesh.field.setAsBackgroundMesh(f_thresh)

        gmsh.model.mesh.generate(3)

        local_evidence: dict[str, float | str] = {}
        hole_curve_counts: list[int] = []
        for reg in tagged_regions:
            if "hole" not in reg.tag:
                continue
            surfaces = gmsh.model.getEntitiesInBoundingBox(*reg.bbox_min_mm, *reg.bbox_max_mm, dim=2)
            for _, surface in surfaces:
                if gmsh.model.getType(2, surface).lower() != "cylinder":
                    continue
                for dim, curve in gmsh.model.getBoundary([(2, surface)], combined=False, oriented=False):
                    if dim == 1 and gmsh.model.getType(1, curve).lower() == "circle":
                        count = _curve_element_count(curve)
                        if count:
                            hole_curve_counts.append(count)
        if hole_curve_counts:
            local_evidence["hole_perimeter_min_elements"] = float(min(hole_curve_counts))

        if inside_bend_radius_mm is not None and inside_bend_radius_mm > 0:
            radius_tolerance = max(0.2, (sheet_thickness_mm or 0.0) * 0.1)
            target_radii = [inside_bend_radius_mm]
            if sheet_thickness_mm is not None:
                target_radii.append(inside_bend_radius_mm + sheet_thickness_mm)
            hole_surfaces = {
                surface
                for reg in tagged_regions if "hole" in reg.tag
                for _, surface in gmsh.model.getEntitiesInBoundingBox(*reg.bbox_min_mm, *reg.bbox_max_mm, dim=2)
                if gmsh.model.getType(2, surface).lower() == "cylinder"
            }
            arc_counts = []
            for _, surface in gmsh.model.getEntities(2):
                if surface in hole_surfaces or gmsh.model.getType(2, surface).lower() != "cylinder":
                    continue
                radius = _cylinder_radius(surface)
                if radius is not None and any(abs(radius - target) <= radius_tolerance for target in target_radii):
                    arc_counts.append(_cylinder_arc_segments(surface))
            arc_counts = [count for count in arc_counts if count]
            if arc_counts:
                local_evidence["fillet_min_elements_across_arc"] = float(min(arc_counts))
        if sheet_thickness_mm is not None and sheet_thickness_mm > 0:
            # The sizing cap guarantees at least the configured number of
            # target-size intervals; this is an estimate, not a cut-plane count.
            local_evidence["estimated_elements_through_thickness"] = float(sheet_thickness_mm / global_size)

        # Extract all nodes
        node_tags, node_coords, _ = gmsh.model.mesh.getNodes()
        node_tags_int = [int(t) for t in node_tags]
        coords_3d = np.asarray(node_coords, dtype=float).reshape(-1, 3)

        # Extract 10-node second-order tets (Gmsh element type 11 -> CalculiX C3D10)
        elem_tags, elem_node_tags = gmsh.model.mesh.getElementsByType(11)
        elem_tags_int = [int(t) for t in elem_tags]
        conn = np.asarray(elem_node_tags, dtype=int).reshape(-1, 10)

        # Compute element quality metrics
        sicn = gmsh.model.mesh.getElementQualities(elem_tags_int, "minSICN")
        gamma = gmsh.model.mesh.getElementQualities(elem_tags_int, "gamma")
        min_jac = float(np.min(sicn)) if len(sicn) else 0.0
        min_gamma = float(np.min(gamma)) if len(gamma) else 1e-6
        max_ar = float(1.0 / max(min_gamma, 1e-6))

        # Write CalculiX mesh.inp
        mesh_lines: list[str] = [
            f"** C3D10 Mesh generated by Gmsh for {concept_id}",
            "*NODE, NSET=NALL",
        ]
        for ntag, (x, y, z) in zip(node_tags_int, coords_3d):
            mesh_lines.append(f"{ntag}, {x:.6f}, {y:.6f}, {z:.6f}")

        mesh_lines.append("*ELEMENT, TYPE=C3D10, ELSET=EALL")
        for etag, nlist in zip(elem_tags_int, conn):
            # Gmsh type 11 node ordering matches CalculiX C3D10 for 0..9 except verify 9/10 swap
            # Gmsh Tet10: 0,1,2,3, 4(0-1), 5(1-2), 6(2-0), 7(0-3), 8(2-3), 9(1-3)
            # CalculiX C3D10: 0,1,2,3, 4(0-1), 5(1-2), 6(2-0), 7(0-3), 8(1-3), 9(2-3)
            n = [int(v) for v in nlist]
            ccx_nodes = [n[0], n[1], n[2], n[3], n[4], n[5], n[6], n[7], n[9], n[8]]
            mesh_lines.append(f"{etag}, " + ", ".join(str(v) for v in ccx_nodes))

        mesh_inp_path.write_text("\n".join(mesh_lines) + "\n", encoding="utf-8")

        # Extract NSETs for each TaggedRegion and washer-clamping zones (r <= 12 mm)
        coord_by_tag = {int(t): c for t, c in zip(node_tags_int, coords_3d)}
        region_nodes: dict[str, set[int]] = {}
        sets_lines: list[str] = [f"** Tagged NSETs for {concept_id}"]
        available_nsets: set[str] = set()
        for reg in tagged_regions:
            ents = gmsh.model.getEntitiesInBoundingBox(
                *reg.bbox_min_mm, *reg.bbox_max_mm, dim=2
            )
            nset_nodes: set[int] = set()
            for _, surf_tag in ents:
                surf_nodes, _, _ = gmsh.model.mesh.getNodes(2, surf_tag, includeBoundary=True)
                nset_nodes.update(int(x) for x in surf_nodes)
            if nset_nodes:
                region_nodes[reg.tag] = nset_nodes
                nset_name = f"NSET_{reg.tag.upper()}"
                available_nsets.add(nset_name)
                sets_lines.append(f"*NSET, NSET={nset_name}")
                _write_id_list(sets_lines, sorted(nset_nodes))

        reg_map = {r.tag: r for r in tagged_regions}
        for coupled_name, hole_tag, face_tag in [
            ("NSET_TRACK_COUPLED", "track_mount_hole", "track_face_datum_A"),
            ("NSET_FLOOR_COUPLED", "floor_mount_hole", "floor_pad_bottom"),
        ]:
            coupled = set(region_nodes.get(hole_tag, set()))
            if hole_tag in reg_map and face_tag in region_nodes:
                hx, hy, _ = reg_map[hole_tag].centroid_mm
                for nid in region_nodes[face_tag]:
                    nx, ny, _ = coord_by_tag[nid]
                    if (nx - hx) ** 2 + (ny - hy) ** 2 <= 12.0 ** 2:
                        coupled.add(nid)
            if coupled:
                available_nsets.add(coupled_name)
                sets_lines.append(f"*NSET, NSET={coupled_name}")
                _write_id_list(sets_lines, sorted(coupled))

        sets_inp_path.write_text("\n".join(sets_lines) + "\n", encoding="utf-8")

    finally:
        gmsh.finalize()

    prelim_report = MeshQualityReport(
        concept_id=concept_id,
        mesh_file=str(mesh_inp_path),
        element_type="C3D10",
        node_count=len(node_tags_int),
        element_count=len(elem_tags_int),
        min_jacobian=round(min_jac, 4),
        max_aspect_ratio=round(max_ar, 2),
        sop_compliant=True,
        local_refinement_evidence=local_evidence,
    )
    sop_ok, deviations = check_sop_compliance(
        prelim_report, sop_path=sop_path, available_nsets=available_nsets
    )
    prelim_with_flags = prelim_report.model_copy(
        update={"sop_compliant": sop_ok, "sop_deviations": deviations}
    )
    report = prelim_with_flags.model_copy(
        update={"ai_deviation_explanation": explain_sop_deviations(prelim_with_flags)}
    )
    return mesh_inp_path, sets_inp_path, report

