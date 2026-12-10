"""Turn a Parasolid neutral-binary body into a FreeCAD solid and a STEP file.

Runs inside FreeCAD (it needs Part):
  XT_IN=part.bin XT_OUT=part.step /path/to/FreeCAD -c "exec(open('tools/xt_to_step.py').read())"
where /path/to/FreeCAD is the FreeCAD executable (or AppImage) of your FreeCAD install.

Geometry and topology come from xt_read.py; the rules are the XT Format Reference's:
  * an edge runs from edge->fin->other->vertex to edge->fin->vertex (edge->fin is the
    positive fin; a fin's vertex is its FORWARD vertex);
  * a curve's sense says whether the edge runs with the curve's natural direction;
  * a circle is C + rX cos t + rY sin t, Y = normal x x_axis (counter-clockwise about normal);
  * a vertex-less edge on a circle is the whole circle (a hole edge).
Every edge is built ONCE and shared by its faces, so the result is sewn by construction;
it is still run through sewing and fixing, and the report says what changed.
Units: the file is in metres, FreeCAD works in mm.
"""

import json
import math
import os
import sys

import FreeCAD as App
import Part

HERE = os.path.dirname(os.path.abspath(os.environ.get("XT_TOOLS", "tools/xt_read.py")))
sys.path.insert(0, HERE)
from xt_read import parse  # noqa: E402

MM = 1000.0


def seam_axis(n):
    """A direction perpendicular to n that depends only on the LINE of n (not its sign)."""
    n = App.Vector(n)
    n.normalize()
    ref = App.Vector(0, 0, 1) if abs(n.z) < 0.9 else App.Vector(1, 0, 0)
    x = ref.cross(n)
    if (x.x, x.y, x.z) < (0, 0, 0):
        x = x * -1
    x.normalize()
    return x


def group_rails(edges, axis, origin):
    """Arcs of one bend side share an axial position; join each side into one wire."""
    groups = {}
    for e in edges:
        c = e.Curve.Center if hasattr(e.Curve, "Center") else e.CenterOfMass
        key = round((c - origin).dot(axis), 2)
        groups.setdefault(key, []).append(e)
    rails = []
    for es in groups.values():
        rails.append(es[0] if len(es) == 1 else Part.Wire(Part.__sortEdges__(es)))
    return rails


def ruled(e1, e2):
    """A ruled face between two curved edges, with the second turned to run the same way."""
    a0 = e1.Vertexes[0].Point
    v2 = e2.OrderedVertexes if hasattr(e2, "OrderedVertexes") else e2.Vertexes
    if len(v2) > 1 and (v2[0].Point - a0).Length > (v2[-1].Point - a0).Length:
        e2 = e2.reversed()
    f = Part.makeRuledSurface(e1, e2)
    return f.Faces[0] if f.Faces else None


def xy(p):
    return p.x, p.y


def V(v):
    return App.Vector(v[0] * MM, v[1] * MM, v[2] * MM)


class Builder:
    def __init__(self, data):
        self.x = parse(data)
        self.N = self.x["nodes"]
        self.edges = {}
        self.notes = []
        self.bs_order = {}   # B_SURFACE index -> pole order that fits its SP-curves
        self.bs_cache = {}

    def node(self, i, want=None):
        n = self.N.get(i)
        if n is None or (want and n["name"] not in want):
            return None
        return n

    # ---- vertices -------------------------------------------------------------
    def vpoint(self, vertex_index):
        v = self.node(vertex_index, ("VERTEX",))
        return V(self.N[v["point"]]["pvec"]) if v else None

    def edge_ends(self, e):
        fin = self.N[e["fin"]]
        other = self.N[fin["other"]]
        return self.vpoint(other["vertex"]), self.vpoint(fin["vertex"])  # start, end

    # ---- curves ---------------------------------------------------------------
    def circle_edge(self, c, S, E, forward):
        circ = Part.Circle(V(c["centre"]), App.Vector(*c["normal"]), c["radius"] * MM)
        if S is None or E is None:
            # a whole circle: give every circle on the same axis the same seam angle, so a
            # ruled face between two of them (a hole, a countersink) is not twisted
            circ.XAxis = seam_axis(App.Vector(*c["normal"]))
            return circ.toShape()
        circ.XAxis = App.Vector(*c["x_axis"])
        a, b = circ.parameter(S), circ.parameter(E)
        if not forward:  # the edge runs clockwise: the arc is E -> S counter-clockwise
            a, b = b, a
        while b <= a + 1e-12:
            b += 2 * math.pi
        return Part.ArcOfCircle(circ, a, b).toShape()

    def curve_edge(self, cidx, S, E, sense):
        c = self.N[cidx]
        if c["name"] == "LINE":
            return Part.LineSegment(S, E).toShape()
        if c["name"] == "CIRCLE":
            return self.circle_edge(c, S, E, sense == "+")
        if c["name"] == "INTERSECTION":
            return self.intersection_edge(c, S, E, sense)
        if c["name"] == "B_CURVE":
            g = self.bcurve(cidx)
            if S is None or E is None:
                return g.toShape()
            a, b = g.parameter(S), g.parameter(E)
            if sense != "+":
                a, b = b, a
            if b <= a and g.isPeriodic():
                b += g.LastParameter - g.FirstParameter
            if b <= a:
                a, b = b, a
            return g.toShape(a, b)
        if c["name"] == "ELLIPSE":
            el = Part.Ellipse(V(c["centre"]), c["major_radius"] * MM, c["minor_radius"] * MM)
            el.Axis = App.Vector(*c["normal"])
            el.XAxis = App.Vector(*c["x_axis"])
            if S is None or E is None:
                return el.toShape()
            a, b = el.parameter(S), el.parameter(E)
            if sense != "+":
                a, b = b, a
            while b <= a + 1e-12:
                b += 2 * math.pi
            return Part.ArcOfEllipse(el, a, b).toShape()
        if c["name"] == "TRIMMED_CURVE":
            basis = self.N[c["basis_curve"]]
            if basis["name"] == "CIRCLE" and c["parm_1"] is not None and c["parm_2"] is not None:
                # exactly the basis circle's natural parameters parm_1..parm_2 (angle from its
                # x_axis, counter-clockwise about its normal) — no sense flags involved
                circ = Part.Circle(V(basis["centre"]), App.Vector(*basis["normal"]), basis["radius"] * MM)
                circ.XAxis = App.Vector(*basis["x_axis"])
                # the span is the interval BETWEEN the parameters: parm_2 < parm_1 means the
                # trimmed curve runs against its basis, not that it wraps (part D edge 861:
                # 0 -> -0.293 rad is a 0.335 mm arc whose chord is 0.334 mm)
                a, b = sorted((c["parm_1"], c["parm_2"]))
                return Part.ArcOfCircle(circ, a, b).toShape()
            return self.curve_edge(c["basis_curve"], S, E, c["sense"])
        raise NotImplementedError(f"edge curve type {c['name']}")

    def intersection_edge(self, c, S, E, sense):
        """An intersection curve's chart is an ordered run of points along it (reference
        p.42-44); the edge is the stretch between its vertices, in the curve's direction
        for sense '+', against it for '-', wrapping if the curve is closed."""
        pts = [V(h) for h in self.N[c["chart"]]["Hvec"] if h]
        if S is None or E is None:
            return Part.BSplineCurve(pts + [pts[0]]).toShape() if len(pts) > 2 else None
        near = lambda q: min(range(len(pts)), key=lambda k: (pts[k] - q).Length)
        i, j = near(S), near(E)
        if sense == "+":
            run = pts[i:j + 1] if i <= j else pts[i:] + pts[:j + 1]
        else:
            run = pts[j:i + 1][::-1] if j <= i else (pts[:i + 1][::-1] + pts[j:][::-1])
        run = [q for q in run if (q - S).Length > 1e-6 and (q - E).Length > 1e-6]
        run = [S] + run + [E]
        if len(run) == 2:
            return Part.LineSegment(S, E).toShape()
        bs = Part.BSplineCurve()
        bs.interpolate(run)
        return bs.toShape()

    def tolerant_edge(self, e, S, E):
        """No edge curve: the fins carry trimmed SP-curves. Use the 3D chord through the
        fin curve's own end points when it is a straight trim, else sample the SP-curve."""
        fin = self.N[e["fin"]]
        for f in (fin, self.N[fin["other"]]):
            tc = self.node(f["curve"], ("TRIMMED_CURVE",))
            if tc and tc["point_1"] and tc["point_2"]:
                return self.sp_edge(tc, S, E)
        raise NotImplementedError(f"tolerant edge {e} with no usable fin curve")

    def sp_edge(self, tc, S, E):
        basis = self.N[tc["basis_curve"]]
        if basis["name"] == "SP_CURVE":
            pts = self.sample_sp(basis, tc["parm_1"], tc["parm_2"], S, E)
            if pts:
                if (pts[0] - S).Length > (pts[0] - E).Length:
                    pts.reverse()
                pts[0], pts[-1] = S, E
                bs = Part.BSplineCurve()
                bs.interpolate(pts)
                return bs.toShape()
        # fall back to the straight chord between the trim points, snapped to the vertices
        self.notes.append(f"tolerant edge on {basis['name']} drawn as a chord")
        return Part.LineSegment(S, E).toShape()

    def xt_eval(self, sidx, u, v, order=None):
        """A point on a surface at (u, v) in Parasolid's OWN parametrisation (reference
        pp.52-55): plane P+uX+vY; cylinder P+rXcos u+rYsin u+vA; cone
        P-vA+(Xcos u+Ysin u)(r+v tan a). Y = normal/axis x X. Metres in, mm out."""
        s = self.N[sidx]
        t = s["name"]
        if t == "B_SURFACE":
            return self.bsurface(sidx, order).value(u, v)
        P = App.Vector(*s["pvec"])
        X = App.Vector(*s["x_axis"])
        A = App.Vector(*(s["normal"] if t == "PLANE" else s["axis"]))
        Y = A.cross(X)
        if t == "PLANE":
            q = P + X * u + Y * v
        elif t == "CYLINDER":
            r = s["radius"]
            q = P + X * (r * math.cos(u)) + Y * (r * math.sin(u)) + A * v
        elif t == "CONE":
            rr = s["radius"] + v * s["sin_half_angle"] / s["cos_half_angle"]
            q = P - A * v + (X * math.cos(u) + Y * math.sin(u)) * rr
        else:
            raise NotImplementedError(f"SP-curve on {t}")
        return q * MM

    def sample_sp(self, sp, t0, t1, S, E, n=24):
        bc = self.bcurve(sp["b_curve"], dim2=True)
        if bc is None:
            return None
        sidx = sp["surface"]
        orders = (False, True) if self.N[sidx]["name"] == "B_SURFACE" else (None,)
        best = None
        for order in orders:
            ends = [self.xt_eval(sidx, *xy(bc.value(t)), order) for t in (t0, t1)]
            err = min((ends[0] - S).Length + (ends[1] - E).Length, (ends[0] - E).Length + (ends[1] - S).Length)
            if best is None or err < best[0]:
                best = (err, order)
        err, order = best
        if self.N[sidx]["name"] == "B_SURFACE":
            self.bs_order[sidx] = order
        if err > 0.05:  # mm: the curve's ends must land on the edge's vertices
            self.notes.append(f"SP-curve on {self.N[sidx]['name']} misses its vertices by {err:.3f} mm")
            return None
        return [self.xt_eval(sidx, *xy(bc.value(t0 + (t1 - t0) * k / n)), order) for k in range(n + 1)]

    def edge(self, eidx):
        if eidx in self.edges:
            return self.edges[eidx]
        e = self.N[eidx]
        S, E = self.edge_ends(e)
        if e["curve"]:
            sh = self.curve_edge(e["curve"], S, E, self.N[e["curve"]]["sense"])
        else:
            sh = self.tolerant_edge(e, S, E)
        self.edges[eidx] = sh
        if os.environ.get("XT_DIAG") and sh.Length > float(os.environ.get("XT_LONG", "1e9")):
            c = self.N.get(e["curve"])
            print(f"XT_LONGEDGE {eidx} len={sh.Length:.1f} curve={c['name'] if c else 'none(tolerant)'} "
                  f"sense={c['sense'] if c else '-'} start={S} end={E}")
        return sh

    def curve_geom(self, cidx):
        """The full curve as FreeCAD geometry (no trimming) — a swept surface's section."""
        c = self.N[cidx]
        t = c["name"]
        if t == "LINE":
            return Part.Line(V(c["pvec"]), V(c["pvec"]) + App.Vector(*c["direction"]))
        if t == "CIRCLE":
            g = Part.Circle(V(c["centre"]), App.Vector(*c["normal"]), c["radius"] * MM)
            g.XAxis = App.Vector(*c["x_axis"])
            return g
        if t == "ELLIPSE":
            g = Part.Ellipse(V(c["centre"]), c["major_radius"] * MM, c["minor_radius"] * MM)
            g.Axis = App.Vector(*c["normal"])
            g.XAxis = App.Vector(*c["x_axis"])
            return g
        if t == "B_CURVE":
            return self.bcurve(cidx)
        if t == "TRIMMED_CURVE":
            return self.curve_geom(c["basis_curve"])
        raise NotImplementedError(f"section curve {t}")

    # ---- NURBS ----------------------------------------------------------------
    def knots(self, mult_idx, knot_idx):
        return list(self.N[knot_idx]["knots"]), [int(m) for m in self.N[mult_idx]["mult"]]

    def bcurve(self, bidx, dim2=False):
        b = self.node(bidx, ("B_CURVE",))
        if not b:
            return None
        nb = self.N[b["nurbs"]]
        verts = self.N[nb["bspline_vertices"]]["vertices"]
        dim = nb["vertex_dim"]
        rational = nb["rational"]
        poles, weights = [], []
        for k in range(nb["n_vertices"]):
            p = verts[k * dim:(k + 1) * dim]
            w = p[-1] if rational else 1.0
            xyz = [c / w for c in (p[:-1] if rational else p)]
            while len(xyz) < 3:
                xyz.append(0.0)
            scale = 1.0 if dim2 else MM
            poles.append(App.Vector(xyz[0] * scale, xyz[1] * scale, xyz[2] * scale))
            weights.append(w)
        kn, mu = self.knots(nb["knot_mult"], nb["knots"])
        c = Part.BSplineCurve()
        c.buildFromPolesMultsKnots(poles, mu, kn, bool(nb["periodic"]), nb["degree"], weights)
        return c

    # ---- surfaces -------------------------------------------------------------
    def surface(self, sidx):
        s = self.N[sidx]
        t = s["name"]
        if t == "PLANE":
            p = Part.Plane(V(s["pvec"]), App.Vector(*s["normal"]))
            return p
        if t == "CYLINDER":
            c = Part.Cylinder()
            c.Radius = s["radius"] * MM
            c.Center = V(s["pvec"])
            c.Axis = App.Vector(*s["axis"])
            return c
        if t == "CONE":
            c = Part.Cone()
            c.Center = V(s["pvec"])
            c.Axis = App.Vector(*s["axis"]) * -1  # Parasolid's cone opens against its axis
            c.Radius = s["radius"] * MM
            c.SemiAngle = math.atan2(s["sin_half_angle"], s["cos_half_angle"])
            return c
        if t == "B_SURFACE":
            return self.bsurface(sidx, self.bs_order.get(sidx, False))
        if t == "SWEPT_SURF":
            # R(u, v) = C(u) + vD: the section curve pushed along a straight direction
            return Part.SurfaceOfExtrusion(self.curve_geom(s["section"]), App.Vector(*s["sweep"]))
        if t == "TORUS":
            g = Part.Toroid()
            g.Center = V(s["centre"])
            g.Axis = App.Vector(*s["axis"])
            g.MajorRadius = s["major_radius"] * MM
            g.MinorRadius = s["minor_radius"] * MM
            return g
        raise NotImplementedError(f"surface {t}")

    def bsurface(self, sidx, v_major):
        key = (sidx, bool(v_major))
        if key in self.bs_cache:
            return self.bs_cache[key]
        s = self.N[sidx]
        if True:
            ns = self.N[s["nurbs"]]
            nu, nv, dim = ns["n_u_vertices"], ns["n_v_vertices"], ns["vertex_dim"]
            verts = self.N[ns["bspline_vertices"]]["vertices"]
            rat = ns["rational"]
            grid, wgrid = [], []
            for i in range(nu):
                row, wrow = [], []
                for j in range(nv):
                    k = (j * nu + i) if v_major else (i * nv + j)
                    p = verts[k * dim:(k + 1) * dim]
                    w = p[-1] if rat else 1.0
                    row.append(App.Vector(*[c / w * MM for c in p[:3]]))
                    wrow.append(w)
                grid.append(row); wgrid.append(wrow)
            uk, um = self.knots(ns["u_knot_mult"], ns["u_knots"])
            vk, vm = self.knots(ns["v_knot_mult"], ns["v_knots"])
            b = Part.BSplineSurface()
            b.buildFromPolesMultsKnots(grid, um, vm, uk, vk, bool(ns["u_periodic"]), bool(ns["v_periodic"]),
                                       ns["u_degree"], ns["v_degree"], wgrid)
            self.bs_cache[key] = b
            return b

    # ---- faces ----------------------------------------------------------------
    def loops(self, f):
        out, li, seen = [], f["loop"], set()
        while li and li not in seen:
            seen.add(li)
            lp = self.N[li]
            fins, fi, fseen = [], lp["fin"], set()
            while fi and fi not in fseen:
                fseen.add(fi)
                fins.append(self.N[fi])
                fi = self.N[fi]["forward"]
            # a fin with no edge marks a lone vertex in the loop (a cone's apex): no boundary
            es = [self.edge(fn["edge"]) for fn in fins if fn["edge"]]
            if es:
                out.append(es)
            li = lp["next"]
        return out

    def face(self, fidx):
        try:
            return self.face_exact(fidx)
        except Exception as err:
            # last resort: a surface fitted to the face's exact boundary — approximate inside
            # the boundary, so every use is reported
            es = [e for es in self.loops(self.N[fidx]) for e in es]
            w = Part.Wire(Part.__sortEdges__(es))
            ff = Part.makeFilledFace(w.Edges)
            if ff.isNull() or ff.Area <= 0:
                raise
            self.notes.append(f"face {fidx} ({self.N[self.N[fidx]['surface']]['name']}) FILLED, not exact: "
                              f"{str(err)[:60]}")
            return ff.Faces[0]

    def face_exact(self, fidx):
        f = self.N[fidx]
        surf = self.surface(f["surface"])
        wires = [Part.Wire(Part.__sortEdges__(es)) for es in self.loops(f)]
        if isinstance(surf, Part.Plane):
            face = Part.makeFace(wires, "Part::FaceMakerBullseye") if len(wires) > 1 else Part.Face(wires[0])
            if face.isNull() or face.Area <= 0:
                raise RuntimeError("planar face failed")
            return face
        if isinstance(surf, (Part.Cylinder, Part.Cone)):
            # bends, holes and countersinks: bounded by exactly two arcs/circles on the axis
            curved = [e for w in wires for e in w.Edges if not isinstance(e.Curve, Part.Line)]
            rails = group_rails(curved, surf.Axis, surf.Center)
            # ruled only between two WHOLE circles (a plain hole or countersink), where the
            # shared seam angle makes it exact; partial arcs are cut from the true surface,
            # because a ruled face between arcs can join the wrong ends and twist
            if len(rails) == 2 and all(r.isClosed() for r in rails):
                face = ruled(*rails)
                if face is not None and face.isValid() and face.Area > 0:
                    return face
            # not a plain strip between two rails (a bend with a relief notch): cut from the surface
        # cut the face from its TRUE surface by its boundary; validate() computes the edges'
        # curves on the surface (pcurves), without which the face is the untrimmed surface
        face = Part.Face(surf, wires[0])
        face.validate()
        if len(wires) > 1:
            face = face.cutHoles(wires[1:]) or face
            face.validate()
        if not face.isValid() or face.Area <= 0 or face.BoundBox.DiagonalLength > 1e5:
            raise RuntimeError(f"{type(surf).__name__} face could not be cut from its surface")
        return face

    def build(self):
        faces, failed = [], []
        for i, n in self.N.items():
            if n["name"] == "FACE":
                try:
                    fc = self.face(i)
                    # a face maker can hand back several faces in a compound: keep them all
                    faces.extend(fc.Faces if fc.ShapeType != "Face" else [fc])
                    if os.environ.get("XT_DIAG"):
                        bb = fc.BoundBox
                        print(f"XT_FACE {i} {self.N[n['surface']]['name']} loops={len(fc.Wires)} "
                              f"area={fc.Area:.2f} bbox=({bb.XLength:.2f},{bb.YLength:.2f},{bb.ZLength:.2f}) "
                              f"valid={fc.isValid()}")
                except Exception as e:
                    failed.append((i, self.N[n["surface"]]["name"], str(e)[:120]))
        # sew the loose faces (a pre-built Shell does not re-sew: measured on part F, whose
        # 303 faces close from a compound and stay open from a shell)
        sewn = Part.Compound(faces).copy()
        sewn.sewShape(1e-3)  # mm: far below any real feature, above float noise between faces
        solid = None
        shells = sewn.Shells
        if shells:
            try:
                solid = Part.Solid(shells[0])
                if solid.Volume < 0:
                    solid.reverse()
                if not solid.isValid():
                    solid.fix(1e-7, 1e-7, 1e-4)
                    self.notes.append(f"solid needed a shape fix; valid after: {solid.isValid()}")
            except Exception as e:
                self.notes.append(f"solid failed: {e}")
        return faces, failed, sewn, solid


def main():
    src, out = os.environ["XT_IN"], os.environ.get("XT_OUT")
    b = Builder(open(src, "rb").read())
    faces, failed, sewn, solid = b.build()
    rep = {"faces_in_file": sum(1 for n in b.N.values() if n["name"] == "FACE"), "faces_built": len(faces),
           "faces_failed": failed[:20], "n_failed": len(failed), "shells_after_sew": len(sewn.Shells),
           "free_edges_after_sew": len(sewn.Shells[0].Edges) and None, "notes": b.notes[:20]}
    shape = solid if solid is not None else sewn
    if solid is not None:
        rep.update(valid=solid.isValid(), closed=solid.Shells[0].isClosed(), volume_mm3=round(solid.Volume, 1))
    bb = shape.BoundBox
    rep["bbox_mm"] = [round(bb.XLength, 3), round(bb.YLength, 3), round(bb.ZLength, 3)]
    rep["bbox_in"] = [round(bb.XLength / 25.4, 4), round(bb.YLength / 25.4, 4), round(bb.ZLength / 25.4, 4)]
    if out:
        shape.exportStep(out)
        rep["step"] = out
        shape.exportBrep(os.path.splitext(out)[0] + ".brep")
    print("XT_REPORT " + json.dumps(rep))


main()
