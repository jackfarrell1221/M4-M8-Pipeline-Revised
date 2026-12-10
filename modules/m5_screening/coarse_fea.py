"""Built-in coarse C3D10 finite-element solver for M5 screening."""

from __future__ import annotations

import math
from pathlib import Path
import gmsh
import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.linalg import eigsh, splu

from schemas.pipeline import ConceptArtifact

# 4-point Hammer Gauss quadrature on unit tetrahedron
_A = (5.0 + 3.0 * math.sqrt(5.0)) / 20.0
_B = (5.0 - math.sqrt(5.0)) / 20.0
_GP_RST = np.array([[_B, _B, _B], [_A, _B, _B], [_B, _A, _B], [_B, _B, _A]], dtype=float)
_GP_W = np.array([1.0 / 24.0] * 4, dtype=float)


def _dn_drst(r: float, s: float, t: float) -> np.ndarray:
    """Derivatives of Gmsh Tet10 shape functions wrt (r,s,t), shape (3, 10)."""
    l_coords = [1.0 - r - s - t, r, s, t]
    dl = np.array([
        [-1.0, -1.0, -1.0],
        [1.0, 0.0, 0.0],
        [0.0, 1.0, 0.0],
        [0.0, 0.0, 1.0],
    ])
    dn = np.zeros((3, 10), dtype=float)
    for i in range(4):
        dn[:, i] = (4.0 * l_coords[i] - 1.0) * dl[i]
    for k, (i, j) in enumerate([(0, 1), (1, 2), (2, 0), (0, 3), (2, 3), (1, 3)], start=4):
        dn[:, k] = 4.0 * (l_coords[i] * dl[j] + l_coords[j] * dl[i])
    return dn


_DN_GP = np.stack([_dn_drst(r, s, t) for r, s, t in _GP_RST], axis=0)


def _mesh_c3d10(artifact: ConceptArtifact, char_len: float = 4.0):
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add(artifact.parameters.concept_id)
        gmsh.model.occ.importShapes(str(artifact.step_path))
        gmsh.model.occ.synchronize()
        gmsh.option.setNumber("Mesh.CharacteristicLengthMin", char_len * 0.45)
        gmsh.option.setNumber("Mesh.CharacteristicLengthMax", char_len)
        gmsh.option.setNumber("Mesh.CharacteristicLengthFromCurvature", 1)
        gmsh.option.setNumber("Mesh.Optimize", 1)
        gmsh.option.setNumber("Mesh.OptimizeNetgen", 1)
        gmsh.option.setNumber("Mesh.ElementOrder", 2)
        gmsh.option.setNumber("Mesh.HighOrderOptimize", 0)
        gmsh.model.mesh.generate(3)

        ntags, ncoords, _ = gmsh.model.mesh.getNodes()
        tag_to_idx = {int(t): i for i, t in enumerate(ntags)}
        coords = np.asarray(ncoords, dtype=float).reshape(-1, 3)

        _, et_nodes = gmsh.model.mesh.getElementsByType(11)
        conn = np.vectorize(tag_to_idx.__getitem__)(np.asarray(et_nodes, dtype=int).reshape(-1, 10))

        nsets: dict[str, np.ndarray] = {}
        for r in artifact.tagged_regions:
            ents = gmsh.model.getEntitiesInBoundingBox(*r.bbox_min_mm, *r.bbox_max_mm, dim=2)
            s_nodes: set[int] = set()
            for _, stag in ents:
                sn, _, _ = gmsh.model.mesh.getNodes(2, stag, includeBoundary=True)
                for t in sn:
                    s_nodes.add(tag_to_idx[int(t)])
            nsets[r.tag] = np.array(sorted(s_nodes), dtype=int)
        return coords, conn, nsets
    finally:
        gmsh.finalize()


def _assemble_c3d10(coords: np.ndarray, conn: np.ndarray, e: float = 210000.0, nu: float = 0.3, rho: float = 7.85e-9):
    n_nodes = len(coords)
    n_elems = len(conn)
    pts = coords[conn]

    lam = e * nu / ((1.0 + nu) * (1.0 - 2.0 * nu))
    mu = e / (2.0 * (1.0 + nu))
    d_mat = np.array([
        [lam + 2*mu, lam, lam, 0, 0, 0],
        [lam, lam + 2*mu, lam, 0, 0, 0],
        [lam, lam, lam + 2*mu, 0, 0, 0],
        [0, 0, 0, mu, 0, 0],
        [0, 0, 0, 0, mu, 0],
        [0, 0, 0, 0, 0, mu],
    ], dtype=float)

    ke = np.zeros((n_elems, 30, 30), dtype=float)
    vols = np.zeros(n_elems, dtype=float)
    b_centroid = np.zeros((n_elems, 6, 30), dtype=float)
    dn_cent = _dn_drst(0.25, 0.25, 0.25)

    for gp in range(4):
        dn = _DN_GP[gp]
        jac = np.einsum("ai,eib->eab", dn, pts)
        detj = np.linalg.det(jac)
        invj = np.linalg.inv(jac)
        d_xyz = np.einsum("eab,bc->eac", invj, dn)
        wt = np.abs(detj) * _GP_W[gp]
        vols += wt

        b = np.zeros((n_elems, 6, 30), dtype=float)
        for i in range(10):
            gx, gy, gz = d_xyz[:, 0, i], d_xyz[:, 1, i], d_xyz[:, 2, i]
            c0 = 3 * i
            b[:, 0, c0] = gx; b[:, 1, c0 + 1] = gy; b[:, 2, c0 + 2] = gz
            b[:, 3, c0] = gy; b[:, 3, c0 + 1] = gx
            b[:, 4, c0 + 1] = gz; b[:, 4, c0 + 2] = gy
            b[:, 5, c0] = gz; b[:, 5, c0 + 2] = gx
        db = np.einsum("ij,ejk->eik", d_mat, b)
        ke += np.einsum("e,eji,ejk->eik", wt, b, db)

    # Centroid B matrix for von Mises post-processing
    jac_c = np.einsum("ai,eib->eab", dn_cent, pts)
    invj_c = np.linalg.inv(jac_c)
    d_xyz_c = np.einsum("eab,bc->eac", invj_c, dn_cent)
    for i in range(10):
        gx, gy, gz = d_xyz_c[:, 0, i], d_xyz_c[:, 1, i], d_xyz_c[:, 2, i]
        c0 = 3 * i
        b_centroid[:, 0, c0] = gx; b_centroid[:, 1, c0 + 1] = gy; b_centroid[:, 2, c0 + 2] = gz
        b_centroid[:, 3, c0] = gy; b_centroid[:, 3, c0 + 1] = gx
        b_centroid[:, 4, c0 + 1] = gz; b_centroid[:, 4, c0 + 2] = gy
        b_centroid[:, 5, c0] = gz; b_centroid[:, 5, c0 + 2] = gx

    edofs = np.zeros((n_elems, 30), dtype=int)
    for i in range(10):
        edofs[:, 3*i] = 3 * conn[:, i]
        edofs[:, 3*i + 1] = 3 * conn[:, i] + 1
        edofs[:, 3*i + 2] = 3 * conn[:, i] + 2

    rows = np.repeat(edofs, 30, axis=1).ravel()
    cols = np.tile(edofs, (1, 30)).ravel()
    k_mat = coo_matrix((ke.ravel(), (rows, cols)), shape=(3*n_nodes, 3*n_nodes)).tocsc()

    m_node = np.zeros(n_nodes, dtype=float)
    np.add.at(m_node, conn.ravel(), np.repeat(rho * vols / 10.0, 10))
    m_diag = np.zeros(3 * n_nodes, dtype=float)
    m_diag[0::3] = m_node; m_diag[1::3] = m_node; m_diag[2::3] = m_node
    return k_mat, m_diag, b_centroid, d_mat, edofs


def run_coarse_c3d10_fea(
    artifact: ConceptArtifact, spec: dict, *, mesh_size_mm: float = 4.0,
) -> tuple[float, float, float, float, str]:
    """Screen stiffness, working-load stress and the single-foot modal proxy."""
    material = spec["material"]
    seat = spec["assumptions"]["A5"]
    cases = {case["id"]: case for case in spec["load_cases"]}
    coords, conn, nsets = _mesh_c3d10(artifact, char_len=mesh_size_mm)
    n_nodes = len(coords)
    ndof_solid = 3 * n_nodes
    total_dof = ndof_solid + 6

    k_solid, m_diag_solid, b_cent, d_mat, edofs = _assemble_c3d10(
        coords, conn, e=material["E_MPa"], nu=material["nu"], rho=material["density_kg_m3"] * 1e-12
    )
    k_coo = k_solid.tocoo()
    k_solid_full = coo_matrix((k_coo.data, (k_coo.row, k_coo.col)), shape=(total_dof, total_dof)).tocsc()

    reg_map = {r.tag: r for r in artifact.tagged_regions}
    tr = reg_map["track_mount_hole"]
    fr = reg_map["floor_mount_hole"]
    tcx, tcy, tcz = tr.centroid_mm
    fcx, fcy, _ = fr.centroid_mm

    # Realistic M10 flanged bolt / seat-track clamping zones (Ø24 mm washer footprint)
    t_face = nsets.get("track_face_datum_A", np.array([], dtype=int))
    t_wash = np.array([ni for ni in t_face if np.hypot(coords[ni, 0] - tcx, coords[ni, 1] - tcy) <= 12.0], dtype=int)
    track_nodes = np.unique(np.concatenate([nsets["track_mount_hole"], t_wash]))

    f_face = nsets.get("floor_pad_bottom", np.array([], dtype=int))
    f_wash = np.array([ni for ni in f_face if np.hypot(coords[ni, 0] - fcx, coords[ni, 1] - fcy) <= 12.0], dtype=int)
    floor_nodes = np.unique(np.concatenate([nsets["floor_mount_hole"], f_wash]))

    def build_sys(ref_pt: np.ndarray):
        pen = 1e8
        rr, rc, rv = [], [], []
        for ni in track_nodes:
            rx, ry, rz = coords[ni] - ref_pt
            for terms in [
                ([(3*ni, 1.0), (ndof_solid, -1.0), (ndof_solid+4, -rz), (ndof_solid+5, ry)]),
                ([(3*ni+1, 1.0), (ndof_solid+1, -1.0), (ndof_solid+3, rz), (ndof_solid+5, -rx)]),
                ([(3*ni+2, 1.0), (ndof_solid+2, -1.0), (ndof_solid+3, -ry), (ndof_solid+4, rx)]),
            ]:
                for i1, v1 in terms:
                    for i2, v2 in terms:
                        rr.append(i1); rc.append(i2); rv.append(pen * v1 * v2)
        return (k_solid_full + coo_matrix((rv, (rr, rc)), shape=(total_dof, total_dof))).tocsc()

    # Bolt-washer clamped BC (conservative: no artificial floor-pad uplift glue)
    fixed = set()
    for ni in floor_nodes:
        fixed.update((3*ni, 3*ni+1, 3*ni+2))
    free = np.array([i for i in range(total_dof) if i not in fixed], dtype=int)

    k_stat = build_sys(np.array([tcx, tcy, tcz]))[free, :][:, free]
    lu_stat = splu(k_stat)
    idx_x = np.searchsorted(free, ndof_solid)
    idx_z = np.searchsorted(free, ndof_solid + 2)

    # 1. Vertical stiffness Kz (1000 N Z)
    fz = np.zeros(len(free)); fz[idx_z] = 1000.0
    uz = lu_stat.solve(fz)
    kz = 1.0 / max(abs(float(uz[idx_z])), 1e-9)

    # 2. Fore-aft stiffness Kx (1000 N X)
    fx = np.zeros(len(free)); fx[idx_x] = 1000.0
    ux = lu_stat.solve(fx)
    kx = 1.0 / max(abs(float(ux[idx_x])), 1e-9)

    # PER_WORK: linear-elastic 99.5th-percentile von Mises stress.
    fw = np.zeros(len(free))
    fw[np.searchsorted(free, ndof_solid + np.arange(3))] = cases["PER_WORK"]["force_vector_N"]
    uw_free = lu_stat.solve(fw)
    uw_full = np.zeros(total_dof, dtype=float)
    uw_full[free] = uw_free
    sig_w = np.einsum("ij,ejk,ek->ei", d_mat, b_cent, uw_full[edofs])
    vm_w = np.sqrt(
        0.5 * ((sig_w[:, 0] - sig_w[:, 1])**2 + (sig_w[:, 1] - sig_w[:, 2])**2 + (sig_w[:, 2] - sig_w[:, 0])**2)
        + 3.0 * (sig_w[:, 3]**2 + sig_w[:, 4]**2 + sig_w[:, 5]**2)
    )
    vm_work_p99 = float(np.percentile(vm_w, 99.5))

    # Single-foot natural frequency with one quarter of the A5 seat mass.
    k_mod = build_sys(np.array([tcx, tcy, seat["cg_height_mm"]]))[free, :][:, free]
    m_full = np.zeros(total_dof, dtype=float)
    m_full[:ndof_solid] = np.maximum(m_diag_solid, 1e-15)
    m_full[ndof_solid:ndof_solid+3] = seat["seat_mass_kg"] / 4000.0
    m_full[ndof_solid+3:ndof_solid+6] = 1e-6
    m_ff = coo_matrix((m_full[free], (np.arange(len(free)), np.arange(len(free)))), shape=(len(free), len(free))).tocsc()
    vals, _ = eigsh(k_mod, k=2, M=m_ff, sigma=0.0, which="LM")
    f1 = float(np.sqrt(max(float(vals.min()), 0.0)) / (2.0 * math.pi))

    return vm_work_p99, f1, kz, kx, f"coarse_c3d10_fea_{len(conn)}elems"
