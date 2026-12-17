"""Linear elasticity on quadratic tetrahedra (Tet10, isoparametric: curved faces follow the geometry).

Units: mm, N, MPa (N/mm2), N*mm; displacement in mm.
Assembly is vectorised numpy over element chunks (bounded memory), the global matrix scipy sparse CSR; the element
quadrature rules come from scikit-fem (`skfem.quadrature`); tests/sim_test.py checks this kernel against scikit-fem's own
`linear_elasticity` form on a small mesh. The material enters only as a 6x6 Voigt matrix C (xx, yy, zz, yz, xz, xy,
engineering shears), one per mesh or one per element (`C` shaped (6, 6) or (ne, 6, 6)), so the 7B transversely isotropic
/ infill model needs no change here.

Node / DOF numbering: dof = 3 * node + component. Element node order (netgen): vertices 0-3 (barycentric l0..l3 with
l0 = 1 - x - y - z, l1 = x, l2 = y, l3 = z in reference coordinates), mid-edge nodes 01 02 03 12 13 23.
Boundary triangles (Tri6): vertices 0-2, mid-edge nodes 12 02 01.
"""
from __future__ import annotations

import numpy as np
import scipy.sparse as sp

from . import SimError

EDGES10 = ((0, 1), (0, 2), (0, 3), (1, 2), (1, 3), (2, 3))
EDGES6 = ((1, 2), (0, 2), (0, 1))
DLAM = np.array([[-1.0, -1.0, -1.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]])


def _quad_tet(order=2):
    from skfem.quadrature import get_quadrature
    from skfem.refdom import RefTet
    X, W = get_quadrature(RefTet, order)
    return np.asarray(X, float).T, np.asarray(W, float)   # (nq, 3), (nq,)


def _quad_tri(order=4):
    from skfem.quadrature import get_quadrature
    from skfem.refdom import RefTri
    X, W = get_quadrature(RefTri, order)
    return np.asarray(X, float).T, np.asarray(W, float)


def _lam_tet(xi):
    x, y, z = xi
    return np.array([1.0 - x - y - z, x, y, z])


def shape10(xi):
    """N (10,), dN/dxi (10, 3) at a reference point."""
    L = _lam_tet(xi)
    N = np.empty(10)
    dN = np.empty((10, 3))
    for a in range(4):
        N[a] = L[a] * (2 * L[a] - 1)
        dN[a] = (4 * L[a] - 1) * DLAM[a]
    for k, (a, b) in enumerate(EDGES10):
        N[4 + k] = 4 * L[a] * L[b]
        dN[4 + k] = 4 * (L[b] * DLAM[a] + L[a] * DLAM[b])
    return N, dN


def shape6(xi):
    """Tri6 N (6,), dN/dxi (6, 2) at a reference point (l0 = 1 - x - y, l1 = x, l2 = y)."""
    x, y = xi
    L = np.array([1.0 - x - y, x, y])
    D = np.array([[-1.0, -1.0], [1.0, 0.0], [0.0, 1.0]])
    N = np.empty(6)
    dN = np.empty((6, 2))
    for a in range(3):
        N[a] = L[a] * (2 * L[a] - 1)
        dN[a] = (4 * L[a] - 1) * D[a]
    for k, (a, b) in enumerate(EDGES6):
        N[3 + k] = 4 * L[a] * L[b]
        dN[3 + k] = 4 * (L[b] * D[a] + L[a] * D[b])
    return N, dN


NODES10 = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1],
                    [.5, 0, 0], [0, .5, 0], [0, 0, .5], [.5, .5, 0], [.5, 0, .5], [0, .5, .5]], float)


def grads(Xe, dN):
    """Physical gradients (ne, 10, 3) and det J (ne,) for elements Xe (ne, 10, 3) at a point with reference
    gradients dN (10, 3)."""
    J = np.einsum("eai,aj->eij", Xe, dN)            # dx_i / dxi_j
    det = np.linalg.det(J)
    if np.any(np.abs(det) < 1e-14):
        raise SimError("The mesh has a degenerate element (zero volume)")
    Jinv = np.linalg.inv(J)                         # dxi_j / dx_i
    G = np.einsum("aj,eji->eai", dN, Jinv)
    return G, det


def bmatrix(G):
    """Strain-displacement matrices (ne, 6, 30) from gradients (ne, 10, 3)."""
    ne = G.shape[0]
    B = np.zeros((ne, 6, 30))
    gx, gy, gz = G[:, :, 0], G[:, :, 1], G[:, :, 2]
    B[:, 0, 0::3] = gx
    B[:, 1, 1::3] = gy
    B[:, 2, 2::3] = gz
    B[:, 3, 1::3] = gz
    B[:, 3, 2::3] = gy
    B[:, 4, 0::3] = gz
    B[:, 4, 2::3] = gx
    B[:, 5, 0::3] = gy
    B[:, 5, 1::3] = gx
    return B


def element_dofs(T):
    return (3 * T[:, :, None] + np.arange(3)[None, None, :]).reshape(len(T), 30)


def assemble_stiffness(X, T, C, chunk=8000, progress=None):
    """Global stiffness (CSR, 3n x 3n)."""
    n = len(X)
    qx, qw = _quad_tet(2)
    shp = [shape10(x) for x in qx]
    K = None
    Cs = np.asarray(C, float)
    ne = len(T)
    for c0 in range(0, ne, chunk):
        Tc = T[c0:c0 + chunk]
        Xe = X[Tc]
        Cc = Cs if Cs.ndim == 2 else Cs[c0:c0 + chunk]
        Ke = np.zeros((len(Tc), 30, 30))
        for (N, dN), w in zip(shp, qw):
            G, det = grads(Xe, dN)
            B = bmatrix(G)
            CB = (Cc @ B) if Cc.ndim == 3 else np.einsum("ij,ejk->eik", Cc, B)
            Ke += (np.abs(det) * w)[:, None, None] * (B.transpose(0, 2, 1) @ CB)
        D = element_dofs(Tc)
        rows = np.repeat(D, 30, axis=1).ravel()
        cols = np.tile(D, (1, 30)).ravel()
        Kc = sp.csr_matrix((Ke.ravel(), (rows, cols)), shape=(3 * n, 3 * n))
        K = Kc if K is None else K + Kc
        if progress:
            progress(min(1.0, (c0 + chunk) / ne))
    return K


def body_force(X, T, b):
    """Consistent nodal forces (3n,) of a uniform body force b (N/mm3, vector)."""
    n = len(X)
    qx, qw = _quad_tet(2)
    F = np.zeros(3 * n)
    Xe = X[T]
    acc = np.zeros((len(T), 10))
    for x, w in zip(qx, qw):
        N, dN = shape10(x)
        J = np.einsum("eai,aj->eij", Xe, dN)
        acc += np.abs(np.linalg.det(J))[:, None] * w * N[None, :]
    for c in range(3):
        np.add.at(F, 3 * T.ravel() + c, (acc * b[c]).ravel())
    return F


def volume(X, T):
    qx, qw = _quad_tet(2)
    Xe = X[T]
    v = 0.0
    for x, w in zip(qx, qw):
        _N, dN = shape10(x)
        v += float(np.sum(np.abs(np.linalg.det(np.einsum("eai,aj->eij", Xe, dN)))) * w)
    return v


# --------------------------------------------------------------------------- boundary triangles
class Surface:
    """Quadrature data of a set of boundary Tri6 (outward unit normals, positions, area weights per point)."""

    def __init__(self, X, S, outward, order=4):
        qx, qw = _quad_tri(order)
        self.S = S
        self.N = []
        P, Nrm, W = [], [], []
        Xs = X[S]                                      # (ns, 6, 3)
        for x, w in zip(qx, qw):
            N, dN = shape6(x)
            p = np.einsum("a,eai->ei", N, Xs)
            t1 = np.einsum("a,eai->ei", dN[:, 0], Xs)
            t2 = np.einsum("a,eai->ei", dN[:, 1], Xs)
            cr = np.cross(t1, t2) * outward[:, None]
            dA = np.linalg.norm(cr, axis=1)
            P.append(p)
            Nrm.append(cr / np.maximum(dA, 1e-300)[:, None])
            W.append(dA * w)
            self.N.append(N)
        self.P = np.stack(P, 1)          # (ns, nq, 3)
        self.n = np.stack(Nrm, 1)        # (ns, nq, 3) outward
        self.w = np.stack(W, 1)          # (ns, nq) area weights
        self.Nq = np.array(self.N)       # (nq, 6)

    def area(self):
        return float(self.w.sum())

    def load(self, ndof, traction):
        """Consistent nodal forces (ndof,) of a traction field t (ns, nq, 3) N/mm2."""
        F = np.zeros(ndof)
        fa = np.einsum("qa,eq,eqi->eai", self.Nq, self.w, traction)    # (ns, 6, 3)
        for c in range(3):
            np.add.at(F, 3 * self.S.ravel() + c, fa[:, :, c].ravel())
        return F

    def penalty(self, ndof, Pq, k):
        """Sparse k * int N_a N_b P dA for projectors P (ns, nq, 3, 3)."""
        M = np.einsum("qa,qb,eq,eqij->eaibj", self.Nq, self.Nq, self.w * k, Pq).reshape(len(self.S), 18, 18)
        D = (3 * self.S[:, :, None] + np.arange(3)[None, None, :]).reshape(len(self.S), 18)
        rows = np.repeat(D, 18, axis=1).ravel()
        cols = np.tile(D, (1, 18)).ravel()
        return sp.csr_matrix((M.ravel(), (rows, cols)), shape=(ndof, ndof))

    def rhs_penalty(self, ndof, vec_q):
        """int N_a v dA for a vector field v (ns, nq, 3)."""
        return self.load(ndof, vec_q)


def outward_signs(X, T, S):
    """+1 / -1 per boundary triangle so that (t1 x t2) points out of the solid."""
    key = lambda a, b, c: _key3(a, b, c)  # noqa: E731
    faces = [(0, 1, 2, 3), (0, 1, 3, 2), (0, 2, 3, 1), (1, 2, 3, 0)]
    keys, opp, tet = [], [], []
    for a, b, c, d in faces:
        keys.append(key(T[:, a], T[:, b], T[:, c]))
        opp.append(T[:, d])
    keys = np.concatenate(keys)
    opp = np.concatenate(opp)
    order = np.argsort(keys)
    ks = keys[order]
    sk = key(S[:, 0], S[:, 1], S[:, 2])
    pos = np.searchsorted(ks, sk)
    pos = np.clip(pos, 0, len(ks) - 1)
    if not np.all(ks[pos] == sk):
        raise SimError("Boundary triangles do not match the volume mesh")
    o = opp[order[pos]]
    v0, v1, v2 = X[S[:, 0]], X[S[:, 1]], X[S[:, 2]]
    nrm = np.cross(v1 - v0, v2 - v0)
    inward = np.einsum("ei,ei->e", nrm, X[o] - v0)
    return np.where(inward > 0, -1.0, 1.0)


def _key3(a, b, c):
    s = np.sort(np.stack([a, b, c], 1), axis=1).astype(np.int64)
    return (s[:, 0] << 42) | (s[:, 1] << 21) | s[:, 2]


# --------------------------------------------------------------------------- solve
DIRECT_MAX = 6000   # unknowns: below this a sparse direct solve, above it CG with the multigrid preconditioner


def _not_held():
    return SimError("The part is not held enough (it can move or turn freely): add a fixed support or more supports")


def solve(K, F, fixed_dofs, fixed_vals, progress=None, X=None, T=None, method=None, rtol=1e-8):
    """Solve K u = F with u[fixed_dofs] = fixed_vals. Returns (u, reactions (ndof,), info).

    Small systems: SuperLU on the free unknowns. Big ones (or method="cg"): conjugate gradients on the whole system
    (fixed rows / columns replaced by identity) preconditioned by a multigrid V-cycle: Tet10 -> its vertex (P1) space
    (geometric, mid-edge nodes = mean of the edge ends), then smoothed aggregation with the six rigid-body modes
    until the coarsest system is small enough for SuperLU. Damped Jacobi smoothing. Needs the mesh (X, T)."""
    import scipy.sparse.linalg as spla
    import warnings as _w
    ndof = K.shape[0]
    fixed = np.zeros(ndof, bool)
    fixed[fixed_dofs] = True
    ud = np.zeros(ndof)
    ud[fixed_dofs] = fixed_vals
    K = K.tocsr()
    nfree = int((~fixed).sum())
    info = {"dofs": nfree}
    method = method or ("direct" if nfree <= DIRECT_MAX or X is None else "cg")
    if method == "direct":
        free = np.flatnonzero(~fixed)
        Kff = K[free][:, free].tocsc()
        rhs = F[free] - K[free] @ ud
        with _w.catch_warnings():
            _w.simplefilter("error", spla.MatrixRankWarning)
            try:
                uf = spla.spsolve(Kff, rhs, permc_spec="MMD_AT_PLUS_A")
            except (spla.MatrixRankWarning, RuntimeError) as exc:
                raise _not_held() from exc
        if not np.all(np.isfinite(uf)):
            raise _not_held()
        u = ud.copy()
        u[free] = uf
        info["solver"] = "direct"
    else:
        keep = sp.diags((~fixed).astype(float))
        A = (keep @ K @ keep + sp.diags(fixed.astype(float))).tocsr()
        rhs = F - K @ ud
        rhs[fixed] = ud[fixed]
        pre = Multigrid(A, X, T, fixed)
        it = [0]
        nb = float(np.linalg.norm(rhs)) or 1.0

        def cb(_xk):
            it[0] += 1
            if progress and it[0] % 5 == 0:
                progress(min(0.99, it[0] / 300.0))
        u, ok = spla.cg(A, rhs, x0=ud.copy(), M=pre.operator(), rtol=rtol, maxiter=2500, callback=cb)
        res = float(np.linalg.norm(A @ u - rhs)) / nb
        if not np.all(np.isfinite(u)) or res > max(1e-5, 10 * rtol):
            raise SimError("The solver did not converge: the part may not be held enough (add supports), or the mesh is "
                           "badly shaped; try another mesh size")
        info.update(solver="cg+multigrid", iterations=it[0], residual=res, levels=pre.sizes)
    R = K @ u - F
    return u, R, info


class Multigrid:
    """V-cycle preconditioner (see solve)."""

    COARSE = 3000
    SWEEPS = 1

    def __init__(self, A, X, T, fixed, sweeps=None):
        self.sweeps = sweeps or self.SWEEPS
        import scipy.sparse.linalg as spla
        import warnings as _w
        self.levels = []          # (A, Dinv, omega, P to the next level)
        n = len(X)
        P0 = _p2_to_p1(T, n)
        verts = np.unique(T[:, :4])
        # rigid body modes of the vertex space, zero on fixed dofs
        Xv = X[verts]
        B = _rigid_modes(Xv)
        fixv = fixed.reshape(-1, 3)[verts].ravel()
        P0 = P0.tocsr()
        P0 = sp.diags((~fixed).astype(float)) @ P0 @ sp.diags((~fixv).astype(float))   # fixed dofs take no part
        B[fixv] = 0.0
        self._add(A, P0)
        A1 = (P0.T @ A @ P0).tocsr()
        # fixed vertex dofs: identity rows (decoupled) so the coarse levels stay non-singular
        z = np.flatnonzero(fixv)
        if len(z):
            m = np.ones(A1.shape[0])
            m[z] = 0
            D = sp.diags(m)
            A1 = (D @ A1 @ D + sp.diags(1.0 - m)).tocsr()
        node = np.repeat(np.arange(len(verts)), 3)
        Ak = A1
        while Ak.shape[0] > self.COARSE and len(self.levels) < 8:
            P, B, node = _sa_prolongator(Ak, B, node)
            if P.shape[1] >= 0.8 * Ak.shape[0] or P.shape[1] == 0:
                break
            self._add(Ak, P)
            Ak = (P.T @ Ak @ P).tocsr()
        with _w.catch_warnings():
            _w.simplefilter("error", spla.MatrixRankWarning)
            try:
                self.lu = spla.splu(Ak.tocsc(), permc_spec="MMD_AT_PLUS_A")
            except (spla.MatrixRankWarning, RuntimeError) as exc:
                raise _not_held() from exc
        d = self.lu.U.diagonal()
        if np.any(~np.isfinite(d)) or np.min(np.abs(d)) < 1e-12 * np.max(np.abs(d)):
            raise _not_held()
        self.sizes = [lv[0].shape[0] for lv in self.levels] + [Ak.shape[0]]

    def _add(self, A, P):
        d = A.diagonal().copy()
        d[np.abs(d) < 1e-300] = 1.0
        Dinv = 1.0 / d
        rho = _spectral_radius(A, Dinv)
        self.levels.append((A, Dinv, 1.0 / rho, P.tocsr()))

    def vcycle(self, r, k=0):
        if k == len(self.levels):
            return self.lu.solve(r)
        A, Dinv, om, P = self.levels[k]
        x = om * Dinv * r
        for _ in range(self.sweeps - 1):
            x = x + om * Dinv * (r - A @ x)
        x = x + P @ self.vcycle(P.T @ (r - A @ x), k + 1)
        for _ in range(self.sweeps):
            x = x + om * Dinv * (r - A @ x)
        return x

    def operator(self):
        import scipy.sparse.linalg as spla
        n = self.levels[0][0].shape[0]
        return spla.LinearOperator((n, n), matvec=self.vcycle, dtype=float)


def _spectral_radius(A, Dinv, its=12):
    rng = np.random.default_rng(1)
    x = rng.standard_normal(A.shape[0])
    lam = 1.0
    for _ in range(its):
        y = Dinv * (A @ x)
        lam = float(np.linalg.norm(y) / (np.linalg.norm(x) or 1.0))
        x = y / (np.linalg.norm(y) or 1.0)
    return max(lam * 1.05, 1e-12)


def _p2_to_p1(T, n):
    """Prolongation (3n x 3nv) from the vertex space to the Tet10 nodes (mid-edge node = mean of its edge ends)."""
    verts = np.unique(T[:, :4])
    cid = -np.ones(n, np.int64)
    cid[verts] = np.arange(len(verts))
    rows, cols, vals = [verts], [cid[verts]], [np.ones(len(verts))]
    for k, (a, b) in enumerate(EDGES10):
        m = T[:, 4 + k]
        rows += [m, m]
        cols += [cid[T[:, a]], cid[T[:, b]]]
        vals += [np.full(len(m), 0.5)] * 2
    r = np.concatenate(rows)
    c = np.concatenate(cols)
    # each mid-edge node appears once per element around the edge: keep one entry per (row, col)
    key = np.unique(np.stack([r, c], 1), axis=0)
    v = np.where(np.isin(key[:, 0], verts), 1.0, 0.5)
    Pn = sp.csr_matrix((v, (key[:, 0], key[:, 1])), shape=(n, len(verts)))
    return sp.kron(Pn, sp.identity(3), format="csr")


def _rigid_modes(Xv):
    nv = len(Xv)
    c = Xv - Xv.mean(0)
    B = np.zeros((3 * nv, 6))
    for k in range(3):
        B[k::3, k] = 1.0
    x, y, z = c.T
    B[0::3, 3], B[1::3, 3] = -y, x          # about z
    B[1::3, 4], B[2::3, 4] = -z, y          # about x
    B[0::3, 5], B[2::3, 5] = z, -x          # about y
    return B


def _sa_prolongator(A, B, node, theta=0.08):
    """Smoothed-aggregation prolongator: (P, coarse null space, coarse dof -> node)."""
    nn = int(node.max()) + 1
    ndof = A.shape[0]
    R = sp.csr_matrix((np.ones(ndof), (np.arange(ndof), node)), shape=(ndof, nn))
    S = (R.T @ abs(A) @ R).tocsr()
    d = S.diagonal()
    d[d <= 0] = 1.0
    S = sp.diags(1 / np.sqrt(d)) @ S @ sp.diags(1 / np.sqrt(d))
    S = S.tocsr()
    S.data[S.data < theta] = 0.0
    S.eliminate_zeros()
    ip, ix = S.indptr, S.indices
    agg = -np.ones(nn, np.int64)
    na = 0
    for i in range(nn):                       # pass 1: a node and all its free neighbours
        if agg[i] >= 0:
            continue
        nb = ix[ip[i]:ip[i + 1]]
        if np.all(agg[nb] < 0):
            agg[nb] = na
            agg[i] = na
            na += 1
    for i in range(nn):                       # pass 2: join a neighbouring aggregate
        if agg[i] >= 0:
            continue
        nb = ix[ip[i]:ip[i + 1]]
        nb = nb[agg[nb] >= 0]
        if len(nb):
            agg[i] = agg[nb[0]]
    for i in range(nn):                       # pass 3: what is left gets its own
        if agg[i] < 0:
            agg[i] = na
            na += 1
    dagg = agg[node]
    order = np.argsort(dagg, kind="stable")
    bounds = np.searchsorted(dagg[order], np.arange(na + 1))
    rows, cols, vals, Bc, cnode = [], [], [], [], []
    col = 0
    for a in range(na):
        dofs = order[bounds[a]:bounds[a + 1]]
        Ba = B[dofs]
        if not np.any(Ba):
            continue
        Q, Rr = np.linalg.qr(Ba)
        keepc = np.abs(np.diag(Rr)) > 1e-10 * max(1.0, np.abs(Rr).max())
        Q, Rr = Q[:, keepc], Rr[keepc]
        k = Q.shape[1]
        if k == 0:
            continue
        rows.append(np.repeat(dofs, k))
        cols.append(np.tile(np.arange(col, col + k), len(dofs)))
        vals.append(Q.ravel())
        Bc.append(Rr)
        cnode.append(np.full(k, len(cnode)))
        col += k
    if col == 0:
        return sp.csr_matrix((ndof, 0)), B, node
    Tt = sp.csr_matrix((np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))), shape=(ndof, col))
    dA = A.diagonal().copy()
    dA[np.abs(dA) < 1e-300] = 1.0
    Dinv = 1.0 / dA
    om = 4.0 / 3.0 / _spectral_radius(A, Dinv)
    P = Tt - om * (sp.diags(Dinv) @ (A @ Tt))
    return P.tocsr(), np.vstack(Bc), np.concatenate(cnode)


# --------------------------------------------------------------------------- stresses
def nodal_stress(X, T, C, u):
    """Voigt stress (n, 6) averaged at the nodes from each element's own value at its 10 nodes."""
    n = len(X)
    Xe = X[T]
    ue = u.reshape(-1, 3)[T].reshape(len(T), 30)
    acc = np.zeros((n, 6))
    cnt = np.zeros(n)
    Cs = np.asarray(C, float)
    for j in range(10):
        _N, dN = shape10(NODES10[j])
        G, _det = grads(Xe, dN)
        B = bmatrix(G)
        eps = np.einsum("eij,ej->ei", B, ue)
        sig = np.einsum("eij,ej->ei", Cs, eps) if Cs.ndim == 3 else eps @ Cs.T
        np.add.at(acc, T[:, j], sig)
        np.add.at(cnt, T[:, j], 1.0)
    return acc / np.maximum(cnt, 1)[:, None]


def nodal_strain(X, T, u):
    """Voigt strain (n, 6; engineering shear) averaged at the nodes like `nodal_stress` (snap-fit check)."""
    n = len(X)
    Xe = X[T]
    ue = u.reshape(-1, 3)[T].reshape(len(T), 30)
    acc = np.zeros((n, 6))
    cnt = np.zeros(n)
    for j in range(10):
        _N, dN = shape10(NODES10[j])
        G, _det = grads(Xe, dN)
        eps = np.einsum("eij,ej->ei", bmatrix(G), ue)
        np.add.at(acc, T[:, j], eps)
        np.add.at(cnt, T[:, j], 1.0)
    return acc / np.maximum(cnt, 1)[:, None]


def principal_strain(e):
    """Principal strains (n, 3), descending, from Voigt strain with engineering shear."""
    h = np.asarray(e, float).copy()
    h[:, 3:] *= 0.5
    return principal(h)


def von_mises(s):
    sx, sy, sz, tyz, txz, txy = s.T
    return np.sqrt(0.5 * ((sx - sy) ** 2 + (sy - sz) ** 2 + (sz - sx) ** 2) + 3 * (tyz ** 2 + txz ** 2 + txy ** 2))


def tensor(s):
    sx, sy, sz, tyz, txz, txy = s.T
    return np.stack([np.stack([sx, txy, txz], -1), np.stack([txy, sy, tyz], -1), np.stack([txz, tyz, sz], -1)], -2)


def principal(s):
    """Principal stresses (n, 3), descending."""
    return np.linalg.eigvalsh(tensor(s))[:, ::-1]


def normal_stress(s, d):
    """Normal stress across planes with unit normal d (e.g. the layer direction): d . sigma . d."""
    d = np.asarray(d, float)
    d = d / np.linalg.norm(d)
    return np.einsum("i,nij,j->n", d, tensor(s), d)
