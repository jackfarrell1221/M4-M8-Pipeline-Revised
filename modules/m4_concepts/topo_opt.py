"""M4: Fast 2D SIMP topology optimization in the rear-inboard design space (load-path image)."""

from __future__ import annotations

from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw
from scipy.sparse import coo_matrix
from scipy.sparse.linalg import spsolve


def _lk_quad(e: float = 210000.0, nu: float = 0.3) -> np.ndarray:
    """4-node bilinear plane-stress element stiffness matrix."""
    k = np.array([
        1/2 - nu/6, 1/8 + nu/8, -1/4 - nu/12, -1/8 + 3*nu/8,
        -1/4 + nu/12, -1/8 - nu/8, nu/6, 1/8 - 3*nu/8
    ])
    ke = e / (1 - nu**2) * np.array([
        [k[0], k[1], k[2], k[3], k[4], k[5], k[6], k[7]],
        [k[1], k[0], k[7], k[6], k[5], k[4], k[3], k[2]],
        [k[2], k[7], k[0], k[5], k[6], k[3], k[4], k[1]],
        [k[3], k[6], k[5], k[0], k[7], k[2], k[1], k[4]],
        [k[4], k[5], k[6], k[7], k[0], k[1], k[2], k[3]],
        [k[5], k[4], k[3], k[2], k[1], k[0], k[7], k[6]],
        [k[6], k[3], k[4], k[1], k[2], k[7], k[0], k[5]],
        [k[7], k[2], k[1], k[4], k[3], k[6], k[5], k[0]],
    ])
    return ke


def run_topology_load_path(
    out_image_path: Path,
    nelx: int = 42,
    nely: int = 24,
    volfrac: float = 0.38,
    penal: float = 3.0,
    n_iters: int = 22,
    *,
    width_mm: float = 140.0,
    height_mm: float = 80.0,
    force_x_N: float = 9192.39,
    force_z_N: float = 9192.39,
) -> Path:
    """Run 2D SIMP topology optimization using supplied X/Z domain and LC4 load."""
    ke = _lk_quad()
    x = np.full((nely, nelx), volfrac, dtype=float)
    n_dof = 2 * (nelx + 1) * (nely + 1)

    # Precompute element DOF indices (column-major node numbering)
    el_dofs = np.zeros((nelx * nely, 8), dtype=int)
    for elx in range(nelx):
        for ely in range(nely):
            n1 = (nely + 1) * elx + ely
            n2 = (nely + 1) * (elx + 1) + ely
            idx = elx * nely + ely
            el_dofs[idx, :] = [
                2 * n1 + 2, 2 * n1 + 3,
                2 * n2 + 2, 2 * n2 + 3,
                2 * n2,     2 * n2 + 1,
                2 * n1,     2 * n1 + 1,
            ]

    rows = np.repeat(el_dofs, 8, axis=1).ravel()
    cols = np.tile(el_dofs, (1, 8)).ravel()

    # BCs: fix floor mounting pad regions at bottom-left & bottom-right (ely = nely)
    fixed_nodes: list[int] = []
    for elx in list(range(2, 9)) + list(range(nelx - 8, nelx - 1)):
        fixed_nodes.append((nely + 1) * elx + nely)
    fixed_dofs = np.array([2 * n for n in fixed_nodes] + [2 * n + 1 for n in fixed_nodes], dtype=int)
    free_dofs = np.setdiff1d(np.arange(n_dof), fixed_dofs)

    # Load: top-center track mount (elx = nelx // 2, ely = 0), using the specified X/Z vector
    load_node = (nely + 1) * (nelx // 2) + 0
    f = np.zeros(n_dof, dtype=float)
    f[2 * load_node] = force_x_N
    f[2 * load_node + 1] = -force_z_N  # image Y points down; positive Z is upward

    # Sensitivity filter neighbor weights (rmin = 1.6)
    rmin = 1.6
    u = np.zeros(n_dof, dtype=float)

    for _ in range(n_iters):
        x_col = x.T.ravel()
        e_vals = 1e-4 + (1.0 - 1e-4) * (x_col ** penal)
        k_vals = (e_vals[:, None, None] * ke[None, :, :]).ravel()
        k_mat = coo_matrix((k_vals, (rows, cols)), shape=(n_dof, n_dof)).tocsc()

        u[free_dofs] = spsolve(k_mat[free_dofs, :][:, free_dofs], f[free_dofs])

        ue = u[el_dofs]
        ce = np.einsum("ij,jk,ik->i", ue, ke, ue).reshape((nelx, nely)).T
        dc = -penal * (1.0 - 1e-4) * (x ** (penal - 1.0)) * ce

        # Simple 3x3 spatial sensitivity filter
        dc_filt = np.copy(dc)
        for i in range(nely):
            for j in range(nelx):
                i0, i1 = max(0, i - 1), min(nely, i + 2)
                j0, j1 = max(0, j - 1), min(nelx, j + 2)
                w_sub = x[i0:i1, j0:j1]
                dc_filt[i, j] = np.sum(w_sub * dc[i0:i1, j0:j1]) / max(np.sum(w_sub) + 1e-9, 1e-9)

        # OC update
        l1, l2, move = 0.0, 1e6, 0.2
        while (l2 - l1) / (l1 + l2 + 1e-12) > 1e-3:
            lmid = 0.5 * (l1 + l2)
            x_new = np.maximum(
                0.001,
                np.maximum(x - move, np.minimum(1.0, np.minimum(x + move, x * np.sqrt(np.maximum(-dc_filt / lmid, 1e-9))))),
            )
            if x_new.mean() > volfrac:
                l1 = lmid
            else:
                l2 = lmid
        x = x_new

    # Render crisp PNG image (scaled up with boundary/load annotations)
    scale = 12
    img_arr = ((1.0 - np.clip(x, 0.0, 1.0)) * 255.0).astype(np.uint8)
    img = Image.fromarray(img_arr, mode="L").resize((nelx * scale, nely * scale), resample=Image.Resampling.BILINEAR)
    rgb = Image.new("RGB", (nelx * scale, nely * scale + 44), (250, 250, 250))
    rgb.paste(img.convert("RGB"), (0, 32))

    draw = ImageDraw.Draw(rgb)
    resultant = (force_x_N**2 + force_z_N**2) ** 0.5
    draw.text((8, 8), f"M4 Topology Load Path ({width_mm:g}x{height_mm:g} mm XZ | LC4 {resultant / 1000:g} kN)", fill=(20, 30, 50))
    # Mark load arrow & floor supports
    lx, ly = (nelx // 2) * scale, 32 + 4
    draw.line([(lx, ly), (lx + 26, ly - 18)], fill=(220, 40, 40), width=3)
    draw.text((lx + 30, ly - 18), f"{resultant / 1000:g} kN (LC4)", fill=(200, 30, 30))
    draw.text((8, nely * scale + 16), "Fixed: Rear Floor Pad", fill=(30, 110, 40))
    draw.text((nelx * scale - 140, nely * scale + 16), "Fixed: Front Floor Pad", fill=(30, 110, 40))

    out_image_path.parent.mkdir(parents=True, exist_ok=True)
    rgb.save(out_image_path)
    return out_image_path

