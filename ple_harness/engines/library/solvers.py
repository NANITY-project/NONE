"""Small structural solvers and critical-path scheduling. Standard library only."""
from __future__ import annotations

import math

from ..core import I, R, calc, g6, need, positive


def _solve(a: list[list[float]], b: list[float], what: str) -> list[float]:
    """Gaussian elimination with partial pivoting."""
    n = len(b)
    m = [row[:] + [v] for row, v in zip(a, b)]
    big = max((abs(x) for row in a for x in row), default=1.0) or 1.0
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(m[r][c]))
        need(abs(m[p][c]) > 1e-10 * big, what)
        m[c], m[p] = m[p], m[c]
        for r in range(c + 1, n):
            f = m[r][c] / m[c][c]
            for k in range(c, n + 1):
                m[r][k] -= f * m[c][k]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        x[r] = (m[r][n] - sum(m[r][k] * x[k] for k in range(r + 1, n))) / m[r][r]
    return x


@calc("truss_2d", "structural", "Plane truss member forces and reactions",
      "Member axial forces (tension positive) and support reactions of a pin-jointed plane truss.",
      "direct stiffness: K u = F; member force = EA/L x elongation",
      [I("nodes", "list", "length", "[[x, y], ...]; node numbers start at 0"),
       I("members", "list", "-", "[[i, j], ...] or [[i, j, EA], ...]; EA only matters if statically indeterminate"),
       I("supports", "list", "-", "[[node, fix_x, fix_y], ...] with 1 = restrained"),
       I("loads", "list", "force", "[[node, Fx, Fy], ...]; x right and y up positive")],
      "force (largest member force magnitude)", "Matrix structural analysis", "roof, bridge and support-frame trusses",
      "linear, pinned joints, loads at nodes only, no self-weight or member buckling",
      ("truss", "member force", "reactions", "frame"))
def truss_2d(nodes: list, members: list, supports: list, loads: list) -> dict:
    n = len(nodes)
    need(n >= 2 and members, "need at least two nodes and one member")
    k = [[0.0] * (2 * n) for _ in range(2 * n)]
    f = [0.0] * (2 * n)
    geo = []
    for mem in members:
        i, j = int(mem[0]), int(mem[1])
        need(0 <= i < n and 0 <= j < n and i != j, f"bad member {mem}")
        ea = float(mem[2]) if len(mem) > 2 else 1.0
        positive(EA=ea)
        dx, dy = nodes[j][0] - nodes[i][0], nodes[j][1] - nodes[i][1]
        ln = math.hypot(dx, dy)
        positive(member_length=ln)
        c, s = dx / ln, dy / ln
        dof, vec = (2 * i, 2 * i + 1, 2 * j, 2 * j + 1), (-c, -s, c, s)
        for p in range(4):
            for q in range(4):
                k[dof[p]][dof[q]] += ea / ln * vec[p] * vec[q]
        geo.append((i, j, ea / ln, dof, vec))
    for node, fx, fy in loads:
        need(0 <= int(node) < n, f"load on unknown node {node}")
        f[2 * int(node)] += float(fx)
        f[2 * int(node) + 1] += float(fy)
    fixed = set()
    for node, rx, ry in supports:
        need(0 <= int(node) < n, f"support on unknown node {node}")
        if rx:
            fixed.add(2 * int(node))
        if ry:
            fixed.add(2 * int(node) + 1)
    free = [d for d in range(2 * n) if d not in fixed]
    u = [0.0] * (2 * n)
    if free:
        sol = _solve([[k[r][c] for c in free] for r in free], [f[r] for r in free],
                     "the truss is a mechanism: add members or supports")
        for d, v in zip(free, sol):
            u[d] = v
    tidy = lambda x: 0.0 if abs(x) < 1e-9 else x
    forces = [tidy(st * sum(v * u[d] for d, v in zip(dof, vec))) for _, _, st, dof, vec in geo]
    reac = {str(d // 2) + ("x" if d % 2 == 0 else "y"): tidy(sum(k[d][c] * u[c] for c in range(2 * n)) - f[d])
            for d in sorted(fixed)}
    tr = [f"member {i}-{j}: {g6(v)} ({'tension' if v > 0 else 'compression' if v < 0 else 'zero'})"
          for (i, j, *_), v in zip(geo, forces)]
    return R(max(abs(v) for v in forces), "force", tr, member_forces=forces, reactions=reac)


@calc("continuous_beam", "structural", "Continuous beam moments and reactions",
      "Support moments, span moments and reactions for a beam on unyielding supports under UDL and point loads.",
      "slope-deflection: M_ij = FEM_ij + 2EI/L (2 th_i + th_j); joint moments balance",
      [I("spans", "list", "length", "[L1, L2, ...] with a support at every joint"),
       I("udl", "list", "force/length", "downward UDL per span, [w1, w2, ...]"),
       I("points", "list", "[span, a, P]", "point loads: span number from 0, distance a from its left support, P down", []),
       I("left", "str", "pin|fixed", "left end", "pin"), I("right", "str", "pin|fixed", "right end", "pin"),
       I("ei", "list", "-", "relative EI per span, [] for constant", [])],
      "force x length (largest absolute moment)", "Slope-deflection method",
      "floor beams, purlins and girts over several supports",
      "linear elastic, no support settlement or overhangs; loads on all given spans at once (run pattern loading separately)",
      ("continuous beam", "support moment", "multi span", "reactions", "slope deflection"))
def continuous_beam(spans: list, udl: list, points: list, left: str, right: str, ei: list) -> dict:
    n = len(spans)
    need(n >= 1 and len(udl) == n, "udl needs one value per span")
    ei = ei or [1.0] * n
    need(len(ei) == n, "ei needs one value per span")
    need(left in ("pin", "fixed") and right in ("pin", "fixed"), "left/right must be pin or fixed")
    spans = [float(x) for x in spans]
    for ln, e in zip(spans, ei):
        positive(span=ln, ei=float(e))
    loads = [[] for _ in range(n)]
    for s, a, p in points:
        need(0 <= int(s) < n and 0 <= a <= spans[int(s)], f"point load {[s, a, p]} is off the beam")
        loads[int(s)].append((float(a), float(p)))
    fem = []
    for ln, w, pl in zip(spans, udl, loads):
        mi = w * ln * ln / 12 + sum(p * a * (ln - a) ** 2 / ln ** 2 for a, p in pl)
        mj = -w * ln * ln / 12 - sum(p * a * a * (ln - a) / ln ** 2 for a, p in pl)
        fem.append((mi, mj))
    k = [[0.0] * (n + 1) for _ in range(n + 1)]
    rhs = [0.0] * (n + 1)
    for s in range(n):
        c = 2 * float(ei[s]) / spans[s]
        k[s][s] += 2 * c
        k[s][s + 1] += c
        k[s + 1][s] += c
        k[s + 1][s + 1] += 2 * c
        rhs[s] -= fem[s][0]
        rhs[s + 1] -= fem[s][1]
    free = [i for i in range(n + 1) if not (i == 0 and left == "fixed") and not (i == n and right == "fixed")]
    th = [0.0] * (n + 1)
    if free:
        for i, v in zip(free, _solve([[k[r][c] for c in free] for r in free], [rhs[r] for r in free], "singular beam")):
            th[i] = v
    reac = [0.0] * (n + 1)
    support_m = [0.0] * (n + 1)
    span_max, tr = [], []
    for s, ln in enumerate(spans):
        c, w, pl = 2 * float(ei[s]) / ln, udl[s], sorted(loads[s])
        mi = fem[s][0] + c * (2 * th[s] + th[s + 1])
        mj = fem[s][1] + c * (th[s] + 2 * th[s + 1])
        vl = w * ln / 2 + sum(p * (ln - a) / ln for a, p in pl) + (mi + mj) / ln
        vr = w * ln + sum(p for _, p in pl) - vl
        reac[s] += vl
        reac[s + 1] += vr
        support_m[s], support_m[s + 1] = -mi, mj

        def moment(x, mi=mi, vl=vl, w=w, pl=pl):
            return -mi + vl * x - w * x * x / 2 - sum(p * (x - a) for a, p in pl if x > a)

        xs = {0.0, ln} | {a for a, _ in pl}
        edges = sorted(xs)
        for a, b in zip(edges, edges[1:]):
            if w:
                x0 = (vl - sum(p for pa, p in pl if pa <= a)) / w
                if a < x0 < b:
                    xs.add(x0)
        best = max(xs, key=moment)
        span_max.append(moment(best))
        tr.append(f"span {s}: end shears {g6(vl)}, {g6(vr)}; max sagging {g6(moment(best))} at x = {g6(best)}")
    governing = max(abs(v) for v in span_max + support_m)
    tr.append(f"support moments (sagging +): {[float(g6(v)) for v in support_m]}")
    return R(governing, "force x length", tr, reactions=reac, support_moments=support_m, span_max_moments=span_max)


@calc("critical_path", "civil", "Critical path method (finish-to-start)",
      "Project duration, critical activities and total float of an activity network.",
      "ES = max(EF of predecessors); LF = min(LS of successors); float = LS - ES",
      [I("activities", "list", "-", '[[id, duration, [predecessor ids]], ...]; optional 4th item: lag before start')],
      "time units of the durations", "Critical path method", "construction sequencing and schedule review",
      "finish-to-start logic only, no calendars or resource limits",
      ("schedule", "critical path", "cpm", "float", "sequencing", "construction"))
def critical_path(activities: list) -> dict:
    acts = {}
    for row in activities:
        need(len(row) >= 3, "each activity is [id, duration, [predecessors]]")
        key = str(row[0])
        need(key not in acts, f"duplicate activity {key}")
        dur, lag = float(row[1]), float(row[3]) if len(row) > 3 else 0.0
        need(dur >= 0 and lag >= 0, f"{key}: duration and lag must be >= 0")
        acts[key] = (dur, [str(p) for p in row[2]], lag)
    need(bool(acts), "no activities")
    for key, (_, preds, _) in acts.items():
        for p in preds:
            need(p in acts, f"{key} depends on unknown activity {p}")
    order, done = [], set()
    while len(order) < len(acts):
        ready = [k for k, (_, preds, _) in acts.items() if k not in done and all(p in done for p in preds)]
        need(bool(ready), f"the network has a cycle among {sorted(set(acts) - done)}")
        order += ready
        done.update(ready)
    es, ef = {}, {}
    for k in order:
        dur, preds, lag = acts[k]
        es[k] = max((ef[p] for p in preds), default=0.0) + lag
        ef[k] = es[k] + dur
    total = max(ef.values())
    lf, ls = {}, {}
    for k in reversed(order):
        lf[k] = min((ls[s] - acts[s][2] for s, v in acts.items() if k in v[1]), default=total)
        ls[k] = lf[k] - acts[k][0]
    flt = {k: round(ls[k] - es[k], 9) for k in order}
    crit = [k for k in order if flt[k] == 0]
    tr = [f"{k}: ES {g6(es[k])} EF {g6(ef[k])} LS {g6(ls[k])} LF {g6(lf[k])} float {g6(flt[k])}" for k in order]
    return R(total, "time units", tr, critical=crit, total_float=flt, early_start=es, early_finish=ef)
