#!/usr/bin/env python3
"""Recover a photo's camera from points on one plane of a model — for overlaying the model.

  python3 tools/photo_match.py match.json > camera.json

match.json: {"image": path, "size": [w, h], "plane_z": mm,
             "points": [[u_px, v_px, x_mm, y_mm], ...]}   (>= 4, all on the plane z = plane_z)

Method (no EXIF needed):
  1. Homography H from model plane (x, y) to image (u, v), normalised DLT.
  2. Focal length from H, assuming square pixels and the principal point at the image
     centre: the columns h1, h2 of K^-1 H must be orthogonal and of equal length — two
     equations, solved for 1/f^2 in least squares.
  3. Pose: r1, r2, t from K^-1 H, r3 = r1 x r2, R re-orthogonalised by SVD.
Output: f in pixels, R and t (OpenCV camera: x right, y down, z forward), the camera
position in model coordinates, Blender camera settings (sensor fit along the image's long
side, 36 mm), and every point's reprojection error so a bad pick is visible.
"""

import json
import sys

import numpy as np


def dlt(src, dst):
    def norm(p):
        c = p.mean(0)
        s = np.sqrt(2) / np.mean(np.linalg.norm(p - c, axis=1))
        T = np.array([[s, 0, -s * c[0]], [0, s, -s * c[1]], [0, 0, 1]])
        return (T @ np.c_[p, np.ones(len(p))].T).T, T
    a, Ta = norm(src)
    b, Tb = norm(dst)
    A = []
    for (x, y, _), (u, v, _) in zip(a, b):
        A.append([-x, -y, -1, 0, 0, 0, u * x, u * y, u])
        A.append([0, 0, 0, -x, -y, -1, v * x, v * y, v])
    H = np.linalg.svd(np.array(A))[2][-1].reshape(3, 3)
    H = np.linalg.inv(Tb) @ H @ Ta
    return H / H[2, 2]


def main():
    m = json.load(open(sys.argv[1]))
    w, h = m["size"]
    cx, cy = w / 2, h / 2
    P = np.array(m["points"], float)
    uv, xy = P[:, :2], P[:, 2:4]
    H = dlt(xy, uv)
    # principal point to the origin, then solve for f from the orthogonality constraints
    C = np.array([[1, 0, -cx], [0, 1, -cy], [0, 0, 1]])
    G = C @ H
    g1, g2 = G[:, 0], G[:, 1]
    # with K = diag(f, f, 1): (g1x g2x + g1y g2y)/f^2 + g1z g2z = 0
    #                         (g1x^2 + g1y^2 - g2x^2 - g2y^2)/f^2 + g1z^2 - g2z^2 = 0
    A = np.array([[g1[0] * g2[0] + g1[1] * g2[1]], [g1[0] ** 2 + g1[1] ** 2 - g2[0] ** 2 - g2[1] ** 2]])
    b = -np.array([g1[2] * g2[2], g1[2] ** 2 - g2[2] ** 2])
    inv_f2 = float(np.linalg.lstsq(A, b, rcond=None)[0][0])
    f_solved = 1 / np.sqrt(inv_f2) if inv_f2 > 0 else None

    def pose(f):
        K = np.array([[f, 0, cx], [0, f, cy], [0, 0, 1]])
        M = np.linalg.inv(K) @ H
        lam = 1 / np.linalg.norm(M[:, 0])
        r1, r2, t = M[:, 0] * lam, M[:, 1] * lam, M[:, 2] * lam
        if t[2] < 0:
            r1, r2, t = -r1, -r2, -t
        R = np.c_[r1, r2, np.cross(r1, r2)]
        U, _, Vt = np.linalg.svd(R)
        R = U @ Vt
        e = [np.hypot(*((K @ (R @ [x, y, 0] + t))[:2] / (K @ (R @ [x, y, 0] + t))[2] - [u, v])) for u, v, x, y in P]
        return float(np.sqrt(np.mean(np.square(e)))), K, R, t

    # one plane barely constrains f (the solve can go negative): scan f and keep the pose that
    # reprojects the points best; report the closed-form value too when it exists
    best = min((pose(f) + (f,) for f in np.linspace(0.4 * max(w, h), 3.0 * max(w, h), 261)), key=lambda r: r[0])
    _, K, R, t, f = best
    M = None
    # the plane sits at z = plane_z in the model: fold that into t
    z0 = m.get("plane_z", 0.0)
    t = t - R @ np.array([0, 0, z0])
    errs = []
    for (u, v, x, y) in P:
        q = K @ (R @ np.array([x, y, z0]) + t)
        errs.append(round(float(np.hypot(q[0] / q[2] - u, q[1] / q[2] - v)), 1))
    cam = -R.T @ t
    long_px = max(w, h)
    out = {"f_px": round(float(f), 1), "f_px_closed_form": None if f_solved is None else round(f_solved, 1), "R_cv": R.round(6).tolist(), "t_cv": t.round(4).tolist(),
           "camera_position_mm": cam.round(2).tolist(),
           "blender": {"sensor_fit": "VERTICAL" if h >= w else "HORIZONTAL", "sensor_mm": 36.0,
                       "focal_mm": round(float(f) / long_px * 36.0, 3), "resolution": [w, h],
                       # camera-to-world rotation for a Blender camera (looks down -Z, Y up)
                       "matrix_world_rot": (R.T @ np.diag([1, -1, -1])).round(6).tolist(),
                       "location_mm": cam.round(3).tolist()},
           "reprojection_px": errs, "rms_px": round(float(np.sqrt(np.mean(np.square(errs)))), 2)}
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
