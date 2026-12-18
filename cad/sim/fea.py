"""Linear elasticity on quadratic tetrahedra (Tet10, isoparametric: curved faces follow the geometry).

Units: mm, N, MPa (N/mm2), N*mm; displacement in mm.
Assembly is vectorised numpy over element chunks (bounded memory, a few chunks at a time on a thread pool) summed into
3x3 node blocks through the mesh's sparsity `Pattern`, the global matrix scipy sparse CSR; `System` keeps a factorised /
multigrid-preconditioned system for many right-hand sides (8B); the element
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
    J = np.matmul(Xe.transpose(0, 2, 1), dN)        # dx_i / dxi_j (matmul: several times faster than einsum here)
    det, Jinv = _det_inv3(J)                        # Jinv = dxi_j / dx_i
    if np.any(np.abs(det) < 1e-14):
        raise SimError("The mesh has a degenerate element (zero volume)")
    G = np.matmul(dN, Jinv)                         # (ne, 10, 3)
    return G, det


def _det_inv3(J):
    """Determinants (n,) and inverses (n, 3, 3) of 3x3 matrices by cofactors (much faster than LAPACK per matrix)."""
    a0, a1, a2 = J[:, 0], J[:, 1], J[:, 2]
    c0 = np.cross(a1, a2)
    c1 = np.cross(a2, a0)
    c2 = np.cross(a0, a1)
    det = np.einsum("ei,ei->e", a0, c0)
    with np.errstate(divide="ignore", invalid="ignore"):
        inv = np.stack([c0, c1, c2], 2) / det[:, None, None]
    return det, inv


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


def _ke_chunk(Xe, C, shp, qw, escale=None):
    """Element stiffness matrices (m, 30, 30) of elements Xe (m, 10, 3): sum over the quadrature points of
    B^T C B |det J| w, done as one batched product (B of all points stacked: (m, 6 nq, 30))."""
    m = len(Xe)
    nq = len(qw)
    Bt = np.empty((m, 6 * nq, 30))
    CBt = np.empty((m, 6 * nq, 30))
    for q, ((_N, dN), w) in enumerate(zip(shp, qw)):
        G, det = grads(Xe, dN)
        B = bmatrix(G)
        B *= np.sqrt(np.abs(det) * w)[:, None, None]
        Bt[:, 6 * q:6 * q + 6] = B
        CBt[:, 6 * q:6 * q + 6] = np.matmul(C, B)
    Ke = np.matmul(Bt.transpose(0, 2, 1), CBt)
    if escale is not None:
        Ke *= escale[:, None, None]
    return Ke


class Pattern:
    """Sparsity of the global matrix of a Tet10 mesh as 3x3 node blocks: `inv` (ne * 100,) = block index of every
    (element, node a, node b) pair, `indptr` / `bcol` = the block rows (BSR, sorted). Kept with a cached mesh."""

    def __init__(self, T, n):
        key = (T[:, :, None].astype(np.int64) * n + T[:, None, :]).ravel()
        order = np.argsort(key, kind="stable")
        ks = key[order]
        new = np.empty(len(ks), bool)
        new[0] = True
        np.not_equal(ks[1:], ks[:-1], out=new[1:])
        uk = ks[new]
        self.inv = np.empty(len(key), np.int64 if len(uk) >= 2 ** 31 else np.int32)
        self.inv[order] = np.cumsum(new) - 1
        self.n = n
        self.nb = len(uk)
        self.bcol = (uk % n).astype(np.int32)
        self.indptr = np.searchsorted(uk // n, np.arange(n + 1)).astype(np.int32)

    def nbytes(self):
        return self.inv.nbytes + self.bcol.nbytes + self.indptr.nbytes


def assemble_stiffness(X, T, C, chunk=6000, progress=None, escale=None, pattern=None):
    """Global stiffness (CSR, 3n x 3n). C = one Voigt matrix (6, 6) (optionally times a per-element factor `escale`
    (ne,)) or one per element (ne, 6, 6). Element matrices are computed in chunks on a few threads (numpy releases the
    GIL) and summed into 3x3 node blocks through the mesh's `Pattern` (made here when not given)."""
    n = len(X)
    qx, qw = _quad_tet(2)
    shp = [shape10(x) for x in qx]
    Cs = np.asarray(C, float)
    ne = len(T)
    if pattern is None:
        pattern = Pattern(T, n)
    blocks = np.zeros((pattern.nb, 9))
    starts = list(range(0, ne, chunk))

    def work(c0):
        Xe = X[T[c0:c0 + chunk]]
        Cc = Cs if Cs.ndim == 2 else Cs[c0:c0 + chunk]
        es = None if escale is None else np.asarray(escale, float)[c0:c0 + chunk]
        Ke = _ke_chunk(Xe, Cc, shp, qw, es)
        m = len(Ke)
        return c0, Ke.reshape(m, 10, 3, 10, 3).transpose(0, 1, 3, 2, 4).reshape(m * 100, 9)

    done = 0
    for c0, Kb in _map(work, starts, ahead=2):
        np.add.at(blocks, pattern.inv[c0 * 100:c0 * 100 + len(Kb)], Kb)
        done += len(Kb) // 100
        if progress:
            progress(min(1.0, done / max(ne, 1)))
    K = sp.bsr_matrix((blocks.reshape(-1, 3, 3), pattern.bcol, pattern.indptr), shape=(3 * n, 3 * n)).tocsr()
    return K


# --------------------------------------------------------------------------- threads
_POOL = None


def _threads():
    import os
    try:
        k = int(os.environ.get("FORGE_SIM_THREADS", "0"))
    except ValueError:
        k = 0
    return max(1, k or min(8, (os.cpu_count() or 2)))


def _pool():
    global _POOL
    if _POOL is None:
        from concurrent.futures import ThreadPoolExecutor
        _POOL = ThreadPoolExecutor(_threads(), thread_name_prefix="sim")
    return _POOL


def _map(fn, items, ahead=2):
    """Ordered map of fn over items on the thread pool, at most `ahead` + threads items in flight (bounded memory)."""
    items = list(items)
    if _threads() == 1 or len(items) < 2:
        for it in items:
            yield fn(it)
        return
    pool = _pool()
    win = _threads() + ahead
    futs = [pool.submit(fn, it) for it in items[:win]]
    nxt = len(futs)
    i = 0
    while i < len(futs):
        r = futs[i].result()
        futs[i] = None
        if nxt < len(items):
            futs.append(pool.submit(fn, items[nxt]))
            nxt += 1
        i += 1
        yield r


class ParCSR:
    """A CSR matrix whose products with a vector run on the thread pool in row blocks (scipy's sparse kernels release
    the GIL; every row is summed in the same order, so the result is identical to `A @ x`)."""

    MIN_NNZ = 400000

    def __init__(self, A):
        A = A.tocsr()
        self.shape = A.shape
        self.dtype = A.dtype
        k = _threads()
        self.A, self.blocks = A, None
        if k > 1 and A.nnz >= self.MIN_NNZ:     # row blocks of about equal nnz (the whole matrix is not kept twice)
            ip = A.indptr
            cuts = np.searchsorted(ip, np.linspace(0, ip[-1], k + 1)[1:-1])
            b = [0] + sorted(set(int(c) for c in cuts)) + [A.shape[0]]
            self.blocks = [A[b[i]:b[i + 1]] for i in range(len(b) - 1) if b[i + 1] > b[i]]
            self.A = None

    def __matmul__(self, x):
        if self.blocks is None:
            return self.A @ x
        return np.concatenate(list(_pool().map(lambda B: B @ x, self.blocks)))

    def nbytes(self):
        return _nbytes(self.A) + sum(_nbytes(B) for B in (self.blocks or ()))


def _nbytes(M):
    if M is None:
        return 0
    if hasattr(M, "data") and hasattr(M, "indices"):
        return M.data.nbytes + M.indices.nbytes + M.indptr.nbytes
    return 0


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
    """Solve K u = F with u[fixed_dofs] = fixed_vals. Returns (u, reactions (ndof,), info). One-off use of `System`."""
    return System(K, fixed_dofs, X, T, method, rtol).solve(F, fixed_vals, progress)


class System:
    """K u = F with the displacements of `fixed_dofs` prescribed, prepared once for many right-hand sides (8B: a changed
    load value / direction re-uses the factorisation or the multigrid hierarchy).

    Small systems: SuperLU factor of the free unknowns. Big ones (or method="cg"): conjugate gradients on the whole system
    (fixed rows / columns replaced by identity) preconditioned by a multigrid V-cycle: Tet10 -> its vertex (P1) space
    (geometric, mid-edge nodes = mean of the edge ends), then smoothed aggregation with the six rigid-body modes
    until the coarsest system is small enough for SuperLU. Damped Jacobi smoothing. Needs the mesh (X, T).
    Only the rows of the fixed dofs of K are kept (reactions, and the right-hand side of non-zero prescribed values)."""

    def __init__(self, K, fixed_dofs, X=None, T=None, method=None, rtol=1e-8, progress=None):
        import scipy.sparse.linalg as spla
        import warnings as _w
        K = K.tocsr()
        ndof = K.shape[0]
        self.ndof = ndof
        self.rtol = rtol
        fixed = np.zeros(ndof, bool)
        self.fd = np.asarray(fixed_dofs, dtype=np.int64)     # order of the prescribed values given to solve()
        fixed[self.fd] = True
        self.fixed = fixed
        self.fidx = np.flatnonzero(fixed)
        self.Kfix = K[self.fidx]                     # rows of the fixed dofs (= columns: K is symmetric)
        nfree = int((~fixed).sum())
        self.info = {"dofs": nfree}
        method = method or ("direct" if nfree <= DIRECT_MAX or X is None else "cg")
        self.method = method
        if method == "direct":
            free = np.flatnonzero(~fixed)
            self.free = free
            Kf = K[free]
            self.Kfc = Kf[:, self.fidx]             # free rows, fixed columns (prescribed values -> right-hand side)
            Kff = Kf[:, free].tocsc()
            with _w.catch_warnings():
                _w.simplefilter("error", spla.MatrixRankWarning)
                try:
                    self.lu = spla.splu(Kff, permc_spec="MMD_AT_PLUS_A")
                except (spla.MatrixRankWarning, RuntimeError) as exc:
                    raise _not_held() from exc
            d = self.lu.U.diagonal()
            if not np.all(np.isfinite(d)) or np.any(d == 0):
                raise _not_held()
            self.info["solver"] = "direct"
        else:
            A = _identity_rows(K, fixed)
            self.pre = Multigrid(A, X, T, fixed)
            self.A = self.pre.levels[0][0]           # the same row blocks as the finest multigrid level
            self.info.update(solver="cg+multigrid", levels=self.pre.sizes)

    def nbytes(self):
        if self.method == "direct":
            return _nbytes(self.Kfix) + _nbytes(self.Kfc) + 12 * int(self.lu.L.nnz + self.lu.U.nnz)
        return _nbytes(self.Kfix) + self.pre.nbytes()        # self.A = the finest level's matrix

    def solve(self, F, fixed_vals, progress=None):
        import scipy.sparse.linalg as spla
        ndof = self.ndof
        F = np.asarray(F, float)
        info = dict(self.info)
        ud = np.zeros(ndof)
        if fixed_vals is not None and len(self.fd):
            ud[self.fd] = np.asarray(fixed_vals, float)
        ud_f = ud[self.fidx]
        nz = bool(np.any(ud_f != 0))
        if self.method == "direct":
            rhs = F[self.free] - (self.Kfc @ ud_f if nz else 0.0)
            uf = self.lu.solve(rhs)
            if not np.all(np.isfinite(uf)):
                raise _not_held()
            u = ud.copy()
            u[self.free] = uf
        else:
            rhs = F - (self.Kfix.T @ ud_f if nz else 0.0)
            rhs[self.fixed] = ud[self.fixed]
            it = [0]
            nb = float(np.linalg.norm(rhs)) or 1.0
            A = spla.LinearOperator(self.A.shape, matvec=self.A.__matmul__, dtype=float)

            def cb(_xk):
                it[0] += 1
                if progress and it[0] % 5 == 0:
                    progress(min(0.99, it[0] / 300.0))
            u, _ok = spla.cg(A, rhs, x0=ud.copy(), M=self.pre.operator(), rtol=self.rtol, maxiter=2500, callback=cb)
            res = float(np.linalg.norm(self.A @ u - rhs)) / nb
            if not np.all(np.isfinite(u)) or res > max(1e-5, 10 * self.rtol):
                raise SimError("The solver did not converge: the part may not be held enough (add supports), or the mesh is "
                               "badly shaped; try another mesh size")
            info.update(iterations=it[0], residual=res)
        R = np.zeros(ndof)                     # reactions on the fixed dofs (the only ones used)
        if len(self.fidx):
            R[self.fidx] = self.Kfix @ u - F[self.fidx]
        return u, R, info


def _identity_rows(K, fixed):
    """K with the rows / columns of the fixed dofs replaced by identity (same as diag(keep) K diag(keep) + diag(fixed))."""
    A = K.tocsr(copy=True)
    rows = np.repeat(np.arange(A.shape[0]), np.diff(A.indptr))
    A.data[fixed[rows] | fixed[A.indices]] = 0.0
    A.eliminate_zeros()
    if fixed.any():
        A = (A + sp.diags(fixed.astype(float))).tocsr()
    A.sort_indices()
    return A


class Multigrid:
    """V-cycle preconditioner (see System)."""

    COARSE = 3000
    SWEEPS = 1

    def __init__(self, A, X, T, fixed, sweeps=None):
        self.sweeps = sweeps or self.SWEEPS
        import scipy.sparse.linalg as spla
        import warnings as _w
        self.levels = []          # (A, omega * Dinv, omega, P to the next level, P^T)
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
        Ap = ParCSR(A)
        rho = _spectral_radius(Ap, Dinv)
        P = P.tocsr()
        om = 1.0 / rho
        self.levels.append((Ap, om * Dinv, om, ParCSR(P), ParCSR(P.T.tocsr())))   # om * Dinv kept (same numbers as om * Dinv * r)

    def nbytes(self):
        tot = 12 * int(self.lu.L.nnz + self.lu.U.nnz)
        for A, W, _om, P, PT in self.levels:
            tot += A.nbytes() + W.nbytes + P.nbytes() + PT.nbytes()
        return tot

    def vcycle(self, r, k=0):
        if k == len(self.levels):
            return self.lu.solve(r)
        A, W, _om, P, PT = self.levels[k]
        x = W * r
        for _ in range(self.sweeps - 1):
            x += W * (r - A @ x)
        x += P @ self.vcycle(PT @ (r - A @ x), k + 1)
        for _ in range(self.sweeps):
            x += W * (r - A @ x)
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
    nv = len(verts)
    key = np.unique(r.astype(np.int64) * nv + c)
    kr, kc = key // nv, key % nv
    isv = np.zeros(n, bool)
    isv[verts] = True
    v = np.where(isv[kr], 1.0, 0.5)
    Pn = sp.csr_matrix((v, (kr, kc)), shape=(n, nv))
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
def _strain_at(Xe, ue3, j):
    """Voigt strain (ne, 6; engineering shear) of every element at its own node j."""
    _N, dN = shape10(NODES10[j])
    G, _det = grads(Xe, dN)
    Gu = np.matmul(ue3.transpose(0, 2, 1), G)       # du_i / dx_k
    return np.stack([Gu[:, 0, 0], Gu[:, 1, 1], Gu[:, 2, 2], Gu[:, 1, 2] + Gu[:, 2, 1], Gu[:, 0, 2] + Gu[:, 2, 0],
                     Gu[:, 0, 1] + Gu[:, 1, 0]], 1)


def _nodal_average(X, T, u, fn):
    n = len(X)
    Xe = X[T]
    ue3 = u.reshape(-1, 3)[T]
    acc = np.zeros((n, 6))
    cnt = np.bincount(T.ravel(), minlength=n).astype(float)
    for j in range(10):     # serial: small numpy ops do not gain from threads here
        np.add.at(acc, T[:, j], fn(_strain_at(Xe, ue3, j)))
    return acc / np.maximum(cnt, 1)[:, None]


def nodal_stress(X, T, C, u, escale=None):
    """Voigt stress (n, 6) averaged at the nodes from each element's own value at its 10 nodes. C (6, 6) (times the
    per-element factor `escale`) or (ne, 6, 6)."""
    Cs = np.asarray(C, float)

    def sig(eps):
        if Cs.ndim == 3:
            return np.einsum("eij,ej->ei", Cs, eps)
        out = eps @ Cs.T
        return out if escale is None else out * np.asarray(escale, float)[:, None]
    return _nodal_average(X, T, u, sig)


def nodal_strain(X, T, u):
    """Voigt strain (n, 6; engineering shear) averaged at the nodes like `nodal_stress` (snap-fit check)."""
    return _nodal_average(X, T, u, lambda eps: eps)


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
