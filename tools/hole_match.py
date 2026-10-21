"""Find where part group B mounts on part group A by lining up their holes (run inside FreeCAD).

  run_python: HM = {"document": "...", "a": [labels or group labels], "b": [...],
                    "tol": 0.25, "min_matches": 3}
              exec(open(".../tools/hole_match.py").read())   -> result

A bolted joint shows up as several holes sharing an axis — a CLEARANCE hole in one part on a
smaller TAPPED hole in the other, so radii are compared loosely (within RADIUS_SLACK mm). For every
circular edge on a cylindrical face (a hole), take its centre, axis and radius. Then for
each of the 24 axis-aligned rotations of B, and each pairing of one B hole with one A hole
of equal radius, translate B so that pair coincides and count how many OTHER B holes then
land on an A hole of equal radius with a parallel axis. The best transform is returned with
its match count and the matched holes; nothing is moved. A count below min_matches means
"no evidence", not "no joint".
"""

import itertools

import FreeCAD as App
import Part

cfg = HM  # noqa: F821
doc = App.getDocument(cfg["document"])
tol = cfg.get("tol", 0.25)
SLACK = cfg.get("radius_slack", 2.0)  # mm: clearance vs tapped radii differ by design


def solids(labels):
    out = []
    for o in doc.Objects:
        if o.Label in labels or any(g.Label in labels for g in o.InListRecursive):
            if o.TypeId.startswith("Part::") and hasattr(o, "Shape") and not o.Shape.isNull():
                out.append(o)
    return out


def holes(objs):
    """A hole = a full circular edge (its rim). Plain holes are built as RULED faces (B-spline
    surfaces, not cylinders), so holes are found by their rims, not their surface type."""
    hs = []
    for o in objs:
        for e in o.Shape.Edges:
            try:
                c = e.Curve  # a degenerate edge (a cone's apex) has no curve type
            except Exception:
                continue
            if isinstance(c, Part.Circle) and e.isClosed() and c.Radius < 25:
                hs.append((e.Curve.Center, App.Vector(e.Curve.Axis).normalize(), round(e.Curve.Radius, 2), o.Label))
    uniq = []
    for h in hs:
        if not any((h[0] - u[0]).Length < 0.01 and h[2] == u[2] for u in uniq):
            uniq.append(h)
    return uniq


def rotations():
    rs = []
    for perm in itertools.permutations(range(3)):
        for signs in itertools.product((1, -1), repeat=3):
            m = [[0] * 3 for _ in range(3)]
            for i in range(3):
                m[i][perm[i]] = signs[i]
            det = (m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1]) - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
                   + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0]))
            if det == 1:
                rs.append(App.Matrix(m[0][0], m[0][1], m[0][2], 0, m[1][0], m[1][1], m[1][2], 0,
                                     m[2][0], m[2][1], m[2][2], 0, 0, 0, 0, 1))
    return rs


A, B = holes(solids(cfg["a"])), holes(solids(cfg["b"]))
best = None
for R in rotations():
    Bt = [(R.multVec(c), R.multVec(ax), r, lab) for c, ax, r, lab in B]
    for (ca, axa, ra, _), (cb, axb, rb, _) in itertools.product(A, Bt):
        if abs(ra - rb) > SLACK or abs(abs(axa.dot(axb)) - 1) > 1e-3:
            continue
        t = ca - cb
        matched = []
        for c, ax, r, lab in Bt:
            q = c + t
            for c2, ax2, r2, lab2 in A:
                if abs(r2 - r) <= SLACK and abs(abs(ax.dot(ax2)) - 1) < 1e-3:
                    d = q - c2
                    # same axis: the offset along the axis is free (plate thickness), across it must vanish
                    across = (d - ax2 * d.dot(ax2)).Length
                    if across < tol:
                        matched.append((lab, lab2, r, [round(v, 2) for v in c2]))
                        break
        n = len({m[3].__str__() for m in matched})
        if best is None or n > best[0]:
            best = (n, R, t, matched)
if best is None:
    result = {"holes_a": len(A), "holes_b": len(B), "matches": 0, "credible": False}
    raise SystemExit
n, R, t, matched = best
result = {"holes_a": len(A), "holes_b": len(B), "matches": n,
          "rotation_rows": [[R.A11, R.A12, R.A13], [R.A21, R.A22, R.A23], [R.A31, R.A32, R.A33]],
          "translation": [round(t.x, 3), round(t.y, 3), round(t.z, 3)],
          "matched": matched[:12], "credible": n >= cfg.get("min_matches", 3)}
