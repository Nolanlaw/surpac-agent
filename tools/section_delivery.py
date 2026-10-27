"""Surpac Companion v2.2 Section Delivery Package.

Prepares and verifies section deliverables (world/section STR files, model change
tables, Chinese delivery report, raw-to-delivery dependency manifest, and native
autoplot Tcl script) without native Surpac execution.
"""

import argparse
import csv
import hashlib
import json
import math
import re
import zipfile
import xml.etree.ElementTree as ET
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

import numpy as np

SECTION_DEFINITIONS = {
    "H-H": {
        "canonical_name": "H-H'",
        "start": [422423.0, 7010665.0, 0.0],
        "end": [422129.0, 7010212.0, 0.0],
        "band": 15.0,
        "xlim": (180.0, 440.0),
        "ylim": (830.0, 1160.0),
    },
    "H-H'": {
        "canonical_name": "H-H'",
        "start": [422423.0, 7010665.0, 0.0],
        "end": [422129.0, 7010212.0, 0.0],
        "band": 15.0,
        "xlim": (180.0, 440.0),
        "ylim": (830.0, 1160.0),
    },
    "A-A": {
        "canonical_name": "A-A'",
        "start": [422493.0, 7010661.0, 0.0],
        "end": [422166.0, 7010159.0, 0.0],
        "band": 15.0,
        "xlim": (180.0, 440.0),
        "ylim": (830.0, 1160.0),
    },
    "A-A'": {
        "canonical_name": "A-A'",
        "start": [422493.0, 7010661.0, 0.0],
        "end": [422166.0, 7010159.0, 0.0],
        "band": 15.0,
        "xlim": (180.0, 440.0),
        "ylim": (830.0, 1160.0),
    },
}



def scoped_path(root: Path, raw: Union[str, Path]) -> Path:
    root = root.resolve()
    candidate = Path(raw)
    path = (candidate if candidate.is_absolute() else root / candidate).resolve()
    if not path.is_relative_to(root):
        raise ValueError("Artifact escapes the declared project/delivery directory")
    return path


def fmt(value, style=""):
    return "缺失" if value is None else format(value, style)


def validate_dwf(path: Path) -> dict:
    """Validate the actual DWF6 ZIP/XML/vector structure, not a file header."""
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            if sum(i.file_size for i in infos) > 256 * 1024 * 1024:
                raise ValueError("DWF decompressed size exceeds the declared pilot limit")
            if archive.testzip() is not None:
                raise ValueError("DWF ZIP CRC failed")
            names = {n.replace("\\", "/"): n for n in archive.namelist()}
            if "manifest.xml" not in names:
                raise ValueError("Missing DWF manifest.xml")
            document = ET.fromstring(archive.read(names["manifest.xml"]))
            properties = {e.attrib.get("name"): e.attrib.get("value")
                          for e in document.iter() if e.tag.rsplit("}", 1)[-1] == "Property"}
            if properties.get("SourceProductName") != "Surpac" or properties.get("Units") != "M":
                raise ValueError("DWF source product or units differ from the prepared Surpac/metre contract")
            xscale, yscale = float(properties["XScale"]), float(properties["YScale"])
            if not all(math.isfinite(v) and v > 0 for v in (xscale, yscale)) or not math.isclose(xscale, yscale, rel_tol=1e-8):
                raise ValueError("DWF plot scales are invalid or distorted")
            graphics = [n for n in names if n.lower().endswith(".w2d")]
            descriptors = [n for n in names if n.lower().endswith("descriptor.xml")]
            if not graphics or not descriptors or any(not archive.read(names[n]) for n in graphics):
                raise ValueError("DWF contains no usable vector page")
            for name in descriptors:
                ET.fromstring(archive.read(names[name]))
            return {"source_product": properties["SourceProductName"],
                    "source_version": properties.get("SourceProductVersion"), "units": "M",
                    "x_scale": xscale, "y_scale": yscale,
                    "vector_pages": len(graphics), "zip_crc": "PASS",
                    "native_reopen_verified": False}
    except (zipfile.BadZipFile, ET.ParseError, KeyError, TypeError, ValueError) as error:
        raise ValueError(f"Invalid DWF container/metadata: {error}") from error


def compute_sha256(path: Union[str, Path]) -> str:
    """Compute sha256 digest of a file."""
    hasher = hashlib.sha256()
    with Path(path).open("rb") as f:
        while chunk := f.read(65536):
            hasher.update(chunk)
    return hasher.hexdigest()


def slice_segments(
    triangles: np.ndarray, origin: np.ndarray, u: np.ndarray, n: np.ndarray
) -> Tuple[List[List[List[float]]], List[List[List[float]]]]:
    """Slice 3D triangles by vertical section plane (origin, n).

    Returns (2d_segments, 3d_segments) where 2d coords are [s, z] and 3d are [x, y, z].
    """
    output_2d = []
    output_3d = []
    for triangle in triangles:
        d = (triangle - origin) @ n
        pts_2d = []
        pts_3d = []
        for a, b in ((0, 1), (1, 2), (2, 0)):
            if d[a] * d[b] < 0:
                p = triangle[a] + d[a] / (d[a] - d[b]) * (triangle[b] - triangle[a])
                pts_2d.append([float((p - origin) @ u), float(p[2])])
                pts_3d.append([float(p[0]), float(p[1]), float(p[2])])
        if len(pts_2d) == 2:
            output_2d.append(pts_2d)
            output_3d.append(pts_3d)
    return output_2d, output_3d


def interpolate_trajectory(
    trajectory: List[Tuple[float, float, float, float]], depth: float
) -> np.ndarray:
    """Interpolate (x, y, z) at a given depth along a drillhole trajectory."""
    if not trajectory:
        raise ValueError("Trajectory cannot be empty")
    if depth <= trajectory[0][0]:
        return np.array([trajectory[0][1], trajectory[0][2], trajectory[0][3]], dtype=float)
    if depth >= trajectory[-1][0]:
        return np.array([trajectory[-1][1], trajectory[-1][2], trajectory[-1][3]], dtype=float)
    for i in range(len(trajectory) - 1):
        d0, x0, y0, z0 = trajectory[i]
        d1, x1, y1, z1 = trajectory[i + 1]
        if d0 <= depth <= d1:
            f = (depth - d0) / (d1 - d0) if d1 != d0 else 0.0
            return np.array([
                x0 + f * (x1 - x0),
                y0 + f * (y1 - y0),
                z0 + f * (z1 - z0),
            ], dtype=float)
    return np.array([trajectory[-1][1], trajectory[-1][2], trajectory[-1][3]], dtype=float)


def write_str_file(
    path: Path,
    title: str,
    segments: List[List[Dict[str, Any]]],
    default_string_num: int = 1,
) -> None:
    """Write Surpac ASCII string (.str) file preserving D fields."""
    with path.open("w", encoding="ascii", newline="\n") as f:
        f.write(f"{title},,Companion v2.2 Delivery,\n")
        f.write("0,           0.000,           0.000,           0.000,           0.000,           0.000,           0.000\n")
        for seg in segments:
            for pt in seg:
                st = pt.get("string", default_string_num)
                y = pt["y"]
                x = pt["x"]
                z = pt["z"]
                # Surpac trims a leading empty description field on ASCII import.
                # Explicit NA retains D2-D6 positions and is not a measured zero.
                d1 = f"{pt['d1']:.10f}" if pt.get("d1") is not None else "NA"
                d2 = str(pt.get("d2", ""))
                d3 = f"{pt['d3']:.9f}" if pt.get("d3") is not None else ""
                d4 = f"{pt['d4']:.9f}" if pt.get("d4") is not None else ""
                d5 = f"{pt['d5']:.10f}" if pt.get("d5") is not None else ""
                d6 = f"{pt['d6']:.9f}" if pt.get("d6") is not None else ""
                f.write(f"{st},{y:.9f},{x:.9f},{z:.9f},{d1},{d2},{d3},{d4},{d5},{d6}\n")
            f.write("0, 0.000, 0.000, 0.000,\n")
        f.write("0, 0.000, 0.000, 0.000, END\n")


def parse_str_file(path: Path) -> List[Dict[str, Any]]:
    """Parse points and D fields from a Surpac ASCII string (.str) file."""
    points = []
    with path.open("r", encoding="ascii", errors="replace") as f:
        lines = [line.strip() for line in f if line.strip()]
    if len(lines) < 2:
        return points
    for line in lines[2:]:
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 4:
            try:
                str_num = int(parts[0])
            except ValueError:
                continue
            if str_num == 0:
                continue
            try:
                y = float(parts[1])
                x = float(parts[2])
                z = float(parts[3])
            except ValueError:
                continue
            d1 = float(parts[4]) if len(parts) > 4 and parts[4] not in ("", "NA") else None
            d2 = parts[5] if len(parts) > 5 else ""
            d3 = float(parts[6]) if len(parts) > 6 and parts[6] else None
            d4 = float(parts[7]) if len(parts) > 7 and parts[7] else None
            d5 = float(parts[8]) if len(parts) > 8 and parts[8] else None
            d6 = float(parts[9]) if len(parts) > 9 and parts[9] else None
            points.append({
                "string": str_num,
                "y": y,
                "x": x,
                "z": z,
                "d1": d1,
                "d2": d2,
                "d3": d3,
                "d4": d4,
                "d5": d5,
                "d6": d6,
            })
    return points


def render_diagnostic_plot(
    section_id: str,
    start: np.ndarray,
    u: np.ndarray,
    n: np.ndarray,
    band: float,
    trajectories: Dict[str, List[Tuple[float, float, float, float]]],
    intervals: Dict[str, List[Dict[str, Any]]],
    v0_triangles: np.ndarray,
    v1_triangles: np.ndarray,
    output_svg: Path,
    output_png: Path,
    xlim: Tuple[float, float] = (180.0, 440.0),
    ylim: Tuple[float, float] = (830.0, 1160.0),
) -> None:
    """Render 1:1 equal-aspect diagnostic plot of section geometry."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.collections import LineCollection

    v1_seg2d, _ = slice_segments(v1_triangles, start, u, n)
    v0_seg2d, _ = slice_segments(v0_triangles, start, u, n) if len(v0_triangles) > 0 else ([], [])

    settings = {
        "font.family": "DejaVu Sans",
        "font.size": 9,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "pdf.fonttype": 42,
        "svg.fonttype": "none",
    }
    with plt.rc_context(settings):
        fig, ax = plt.subplots(figsize=(10, 6.5), layout="constrained")
        fig.suptitle(
            f"Macpass Boundary {section_id} | Diagnostic Section Overview (Companion v2.2)",
            fontsize=13,
            weight="bold",
        )

        # Plot candidate wireframe slices
        if v0_seg2d:
            ax.add_collection(
                LineCollection(
                    v0_seg2d,
                    colors="#A14F00",
                    linewidths=1.2,
                    linestyles="dashed",
                    zorder=2,
                    label="V0 Baseline envelope (historical 8-hole)",
                )
            )
        if v1_seg2d:
            ax.add_collection(
                LineCollection(
                    v1_seg2d,
                    colors="#0072B2",
                    linewidths=1.6,
                    linestyles="solid",
                    zorder=3,
                    label="V1 Updated envelope (17-hole retrospective)",
                )
            )

        # Plot drillhole traces and intervals
        holes_in_band = []
        for hole_id, pts in sorted(trajectories.items()):
            # Evaluate lateral distances
            coords = np.array([[p[1], p[2], p[3]] for p in pts])
            lats = (coords - start) @ n
            vis = np.abs(lats) <= band
            if not np.any(vis):
                continue

            # Plot continuous visible trace segments
            for i in range(len(pts) - 1):
                if vis[i] and vis[i + 1]:
                    s_pair = [(coords[i] - start) @ u, (coords[i + 1] - start) @ u]
                    z_pair = [coords[i, 2], coords[i + 1, 2]]
                    ax.plot(s_pair, z_pair, color="#888888", lw=0.6, zorder=1)

            # Plot intervals
            hole_invs = intervals.get(hole_id, [])
            for inv in hole_invs:
                mid = interpolate_trajectory(pts, (inv["from_m"] + inv["to_m"]) / 2.0)
                if abs((mid - start) @ n) <= band:
                    p_from = interpolate_trajectory(pts, inv["from_m"])
                    p_to = interpolate_trajectory(pts, inv["to_m"])
                    s_inv = [(p_from - start) @ u, (p_to - start) @ u]
                    z_inv = [p_from[2], p_to[2]]
                    ax.plot(s_inv, z_inv, color="#111111", lw=2.8, zorder=4)
                    holes_in_band.append(hole_id)

            # Label collar if in view
            c_vis = coords[vis]
            if len(c_vis) > 0 and hole_id in holes_in_band:
                top_idx = np.argmax(c_vis[:, 2])
                p_top = c_vis[top_idx]
                s_top = float((p_top - start) @ u)
                z_top = float(p_top[2])
                if xlim[0] <= s_top <= xlim[1] and ylim[0] <= z_top <= ylim[1]:
                    ax.annotate(
                        hole_id,
                        (s_top, z_top),
                        xytext=(3, 2),
                        textcoords="offset points",
                        fontsize=6.5,
                        color="#222222",
                        weight="bold",
                    )

        ax.plot([], [], color="#111111", lw=2.8, label=f"Interpreted BZPZ interval (in ±{band:.0f}m band)")
        ax.plot([], [], color="#888888", lw=0.6, label=f"Drillhole trace (in ±{band:.0f}m band)")

        ax.set(
            title=f"Section {section_id} | 1:1 Equal Aspect Vertical Projection",
            xlabel="Distance along section SW (m)",
            ylabel="Elevation (m)",
            xlim=xlim,
            ylim=ylim,
            aspect="equal",
        )
        ax.grid(alpha=0.2, lw=0.5, linestyle="--")
        ax.legend(loc="lower right", fontsize=7.5, framealpha=0.95)

        fig.supxlabel(
            "Diagnostic Independent Plot - Not Surpac-native output. Units: meters. Equal 1:1 scale.\n"
            "Solid intersections are exact vertical slices; drillhole intervals within ±15 m are projected.\n"
            "Historical availability engineering replay; not a JORC/CIM resource classification.",
            fontsize=8,
            color="#444444",
        )

        fig.savefig(output_png, dpi=160, facecolor="white")
        fig.savefig(output_svg, facecolor="white")
        plt.close(fig)


def prepare_delivery(
    project_root: Union[str, Path],
    run_id: str,
    source_run: str = "chat-native-update-01",
    section_id: str = "H-H",
) -> Dict[str, Any]:
    """Prepare section delivery package in runs/section-delivery/<run_id>.

    Creates verified source hashes, native working directory, section STR files
    preserving real hole IDs and depth support in D fields, model change tables,
    Chinese technical report, dependency manifest, and native_plot.tcl script.
    """
    root = Path(project_root).resolve()
    for name in (run_id, source_run):
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", name):
            raise ValueError("Invalid delivery/source run ID")
    delivery_dir = scoped_path(root, f"runs/section-delivery/{run_id}")
    if delivery_dir.exists():
        raise FileExistsError(f"Delivery directory already exists: {delivery_dir}")

    sec_def = SECTION_DEFINITIONS.get(section_id)
    if not sec_def:
        raise ValueError(f"Unknown section_id '{section_id}'. Allowed: {list(SECTION_DEFINITIONS.keys())}")

    sec_canonical = sec_def["canonical_name"]
    start = np.array(sec_def["start"], dtype=float)
    end = np.array(sec_def["end"], dtype=float)
    band = float(sec_def["band"])
    u = end - start
    u_norm = np.linalg.norm(u)
    if u_norm == 0:
        raise ValueError("Section line start and end points cannot be identical")
    u = u / u_norm
    n = np.array([-u[1], u[0], 0.0], dtype=float)

    source_dir = scoped_path(root, f"runs/{source_run}")
    if not source_dir.exists():
        raise FileNotFoundError(f"Source run directory not found: {source_dir}")

    # Required input source files
    v1_dir = source_dir / "v1"
    v0_dir = source_dir / "v0"
    req_files = [
        source_dir / "independent_verification.json",
        source_dir / "plan.json",
        v1_dir / "native_collar.csv",
        v1_dir / "native_survey.csv",
        v1_dir / "native_interpretation.csv",
        v1_dir / "native_samples.csv",
        v1_dir / "trajectory.csv",
        v1_dir / "triangles.csv",
        v0_dir / "triangles.csv",
        root / "templates/section-delivery/native_plot.tcl.template",
        root / "templates/section-delivery/report_template_zh_v2.md",
    ]
    req_files += [p for p in (v1_dir / "database").glob("*.*") if p.is_file()]
    req_files += [v1_dir / n for n in ("ore.dtm", "ore.str", "model.mdl") if (v1_dir / n).is_file()]
    for rf in req_files:
        scoped_path(root, rf)
        if not rf.is_file():
            raise FileNotFoundError(f"Required source file missing: {rf}")

    # Create exclusive directory
    delivery_dir.mkdir(parents=True, exist_ok=False)
    native_dir = delivery_dir / "native"
    native_dir.mkdir(parents=True, exist_ok=False)

    # Compute and record source hashes
    input_manifest_records = []
    for rf in req_files:
        rel_p = str(rf.relative_to(root)).replace("\\", "/")
        digest = compute_sha256(rf)
        input_manifest_records.append({
            "path": rel_p,
            "size_bytes": rf.stat().st_size,
            "sha256": digest,
        })

    # Load Trajectories
    trajectories: Dict[str, List[Tuple[float, float, float, float]]] = {}
    with (v1_dir / "trajectory.csv").open("r", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            h = r["hole_id"]
            if h not in trajectories:
                trajectories[h] = []
            trajectories[h].append((float(r["depth"]), float(r["x"]), float(r["y"]), float(r["z"])))

    # Load Interpretations
    interps: Dict[str, List[Dict[str, Any]]] = {}
    with (v1_dir / "native_interpretation.csv").open("r", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            h = r["hole_id"]
            if h not in interps:
                interps[h] = []
            interps[h].append({
                "from_m": float(r["depth_from"]),
                "to_m": float(r["depth_to"]),
                "geo_code": r["geo_code"],
            })

    # Load Samples (assayed Zn and bulk density)
    samples: Dict[str, List[Dict[str, Any]]] = {}
    with (v1_dir / "native_samples.csv").open("r", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            h = r["hole_id"]
            if h not in samples:
                samples[h] = []
            zn_val = float(r["zn_pct"]) if r.get("zn_pct") and float(r["zn_pct"]) >= 0 else None
            bd_val = float(r["bd"]) if r.get("bd") and float(r["bd"]) >= 0 else None
            samples[h].append({
                "from_m": float(r["depth_from"]),
                "to_m": float(r["depth_to"]),
                "zn_pct": zn_val,
                "bd": bd_val,
            })

    # Load Triangles
    def load_triangles(csv_path: Path) -> np.ndarray:
        tris = []
        if not csv_path.exists():
            return np.empty((0, 3, 3), dtype=float)
        with csv_path.open("r", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                tris.append([
                    [float(r["x0"]), float(r["y0"]), float(r["z0"])],
                    [float(r["x1"]), float(r["y1"]), float(r["z1"])],
                    [float(r["x2"]), float(r["y2"]), float(r["z2"])],
                ])
        return np.array(tris, dtype=float)

    v1_triangles = load_triangles(v1_dir / "triangles.csv")
    v0_triangles = load_triangles(v0_dir / "triangles.csv") if (v0_dir / "triangles.csv").exists() else np.empty((0, 3, 3))

    # Build section projected and world segments
    world_segments = []
    projected_segments = []
    projected_holes_set = set()

    # Process drillholes in band
    for hole_id, pts in sorted(trajectories.items()):
        hole_invs = interps.get(hole_id, [])
        hole_samples = samples.get(hole_id, [])
        for inv in hole_invs:
            f_m, t_m = inv["from_m"], inv["to_m"]
            mid_pt = interpolate_trajectory(pts, (f_m + t_m) / 2.0)
            lat_dist = float((mid_pt - start) @ n)
            if abs(lat_dist) <= band:
                projected_holes_set.add(hole_id)
                p_from = interpolate_trajectory(pts, f_m)
                p_to = interpolate_trajectory(pts, t_m)

                # Find matching sample data if available
                sample_zn = None
                sample_bd = None
                for s in hole_samples:
                    if abs(s["from_m"] - f_m) < 0.05 and abs(s["to_m"] - t_m) < 0.05:
                        sample_zn = s["zn_pct"]
                        sample_bd = s["bd"]
                        break

                len_m = t_m - f_m
                # 3D world points
                world_seg = [
                    {
                        "string": 1,
                        "y": p_from[1],
                        "x": p_from[0],
                        "z": p_from[2],
                        "d1": sample_zn,
                        "d2": hole_id,
                        "d3": f_m,
                        "d4": t_m,
                        "d5": sample_bd,
                        "d6": len_m,
                    },
                    {
                        "string": 1,
                        "y": p_to[1],
                        "x": p_to[0],
                        "z": p_to[2],
                        "d1": sample_zn,
                        "d2": hole_id,
                        "d3": f_m,
                        "d4": t_m,
                        "d5": sample_bd,
                        "d6": len_m,
                    },
                ]
                world_segments.append(world_seg)

                # 2D projected section plane points (Y=Elev, X=s, Z=0)
                s_from = float((p_from - start) @ u)
                s_to = float((p_to - start) @ u)
                proj_seg = [
                    {
                        "string": 1,
                        "y": p_from[2],
                        "x": s_from,
                        "z": 0.0,
                        "d1": sample_zn,
                        "d2": hole_id,
                        "d3": f_m,
                        "d4": t_m,
                        "d5": sample_bd,
                        "d6": len_m,
                    },
                    {
                        "string": 1,
                        "y": p_to[2],
                        "x": s_to,
                        "z": 0.0,
                        "d1": sample_zn,
                        "d2": hole_id,
                        "d3": f_m,
                        "d4": t_m,
                        "d5": sample_bd,
                        "d6": len_m,
                    },
                ]
                projected_segments.append(proj_seg)

    # Slice V1 envelope
    v1_seg2d, v1_seg3d = slice_segments(v1_triangles, start, u, n)
    envelope_segments = []
    for s2 in v1_seg2d:
        pt1, pt2 = s2
        envelope_segments.append([
            {"string": 2, "y": pt1[1], "x": pt1[0], "z": 0.0, "d1": None, "d2": "V1_ENVELOPE", "d3": None, "d4": None, "d5": None, "d6": None},
            {"string": 2, "y": pt2[1], "x": pt2[0], "z": 0.0, "d1": None, "d2": "V1_ENVELOPE", "d3": None, "d4": None, "d5": None, "d6": None},
        ])

    # Write String files
    file_world_str = delivery_dir / "section_world_points.str"
    write_str_file(file_world_str, f"section_world_points_{run_id}", world_segments, default_string_num=1)

    file_proj_str = delivery_dir / "section_projected_intervals.str"
    write_str_file(file_proj_str, f"section_projected_intervals_{run_id}", projected_segments, default_string_num=1)

    file_env_str = delivery_dir / "section_envelope_slices.str"
    write_str_file(file_env_str, f"section_envelope_slices_{run_id}", envelope_segments, default_string_num=2)

    # Copies for native Surpac working directory
    for str_f in (file_world_str, file_proj_str, file_env_str):
        shutil.copy2(str_f, native_dir / str_f.name)

    # Copy database and models if available
    db_files = list((v1_dir / "database").glob("*.*")) if (v1_dir / "database").exists() else []
    for db_f in db_files:
        shutil.copy2(db_f, native_dir / db_f.name)
    for optional_f in ("ore.dtm", "ore.str", "model.mdl"):
        if (v1_dir / optional_f).exists():
            shutil.copy2(v1_dir / optional_f, native_dir / optional_f)

    # Load independent verification to build model change table
    iv_data = json.loads((source_dir / "independent_verification.json").read_text(encoding="utf-8"))
    scenarios = iv_data.get("scenarios", {})
    comparisons = iv_data.get("comparisons", {})

    v0_s = scenarios.get("v0", {})
    do_s = scenarios.get("data_only", {})
    v1_s = scenarios.get("v1", {})
    reb_s = scenarios.get("v1_rebuild", {})

    # Model Change Table (JSON and CSV)
    change_table_data = [
        {
            "scenario": "v0",
            "description": "Historical Baseline (8 holes, V0 envelope)",
            "positive_fraction_blocks": v0_s.get("positive_fraction_blocks"),
            "source_grade_composites": v0_s.get("source_grade_composites"),
            "source_density_composites": v0_s.get("source_density_composites"),
            "partial_volume_m3": v0_s.get("partial_volume_m3"),
            "conditional_mass_t": v0_s.get("conditional_mass_t"),
            "conditional_contained_zn_t": v0_s.get("conditional_contained_zn_t"),
            "mass_weighted_zn_pct": v0_s.get("mass_weighted_zn_pct"),
        },
        {
            "scenario": "data_only",
            "description": "Data Update Only (17 holes, fixed V0 envelope)",
            "positive_fraction_blocks": do_s.get("positive_fraction_blocks"),
            "source_grade_composites": do_s.get("source_grade_composites"),
            "source_density_composites": do_s.get("source_density_composites"),
            "partial_volume_m3": do_s.get("partial_volume_m3"),
            "conditional_mass_t": do_s.get("conditional_mass_t"),
            "conditional_contained_zn_t": do_s.get("conditional_contained_zn_t"),
            "mass_weighted_zn_pct": do_s.get("mass_weighted_zn_pct"),
        },
        {
            "scenario": "v1",
            "description": "Incremental Update Delivery (17 holes, V1 envelope)",
            "positive_fraction_blocks": v1_s.get("positive_fraction_blocks"),
            "source_grade_composites": v1_s.get("source_grade_composites"),
            "source_density_composites": v1_s.get("source_density_composites"),
            "partial_volume_m3": v1_s.get("partial_volume_m3"),
            "conditional_mass_t": v1_s.get("conditional_mass_t"),
            "conditional_contained_zn_t": v1_s.get("conditional_contained_zn_t"),
            "mass_weighted_zn_pct": v1_s.get("mass_weighted_zn_pct"),
        },
        {
            "scenario": "v1_rebuild",
            "description": "Independent Full Rebuild (17 holes, fresh database & model)",
            "positive_fraction_blocks": reb_s.get("positive_fraction_blocks"),
            "source_grade_composites": reb_s.get("source_grade_composites"),
            "source_density_composites": reb_s.get("source_density_composites"),
            "partial_volume_m3": reb_s.get("partial_volume_m3"),
            "conditional_mass_t": reb_s.get("conditional_mass_t"),
            "conditional_contained_zn_t": reb_s.get("conditional_contained_zn_t"),
            "mass_weighted_zn_pct": reb_s.get("mass_weighted_zn_pct"),
        },
    ]

    file_change_json = delivery_dir / "model_change_table.json"
    file_change_json.write_text(
        json.dumps({
            "delivery_id": run_id,
            "section_id": sec_canonical,
            "scenarios": change_table_data,
            "comparisons": comparisons,
        }, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    file_change_csv = delivery_dir / "model_change_table.csv"
    with file_change_csv.open("w", encoding="utf-8", newline="\n") as f:
        writer = csv.DictWriter(f, fieldnames=[
            "scenario",
            "description",
            "positive_fraction_blocks",
            "source_grade_composites",
            "source_density_composites",
            "partial_volume_m3",
            "conditional_mass_t",
            "conditional_contained_zn_t",
            "mass_weighted_zn_pct",
        ])
        writer.writeheader()
        writer.writerows(change_table_data)

    # Autoplot Tcl script from template
    tcl_template_path = root / "templates" / "section-delivery" / "native_plot.tcl.template"
    if not tcl_template_path.exists():
        raise FileNotFoundError(f"Tcl template missing: {tcl_template_path}")
    tcl_template = tcl_template_path.read_text(encoding="utf-8")

    canonical_clean = sec_def["canonical_name"].replace("-", "_").replace("'", "")
    output_prefix = f"section_{canonical_clean}"
    tcl_rendered = (
        tcl_template
        .replace("{{delivery_id}}", run_id)
        .replace("{{section_id}}", sec_canonical)
        .replace("{{timestamp}}", datetime.now(timezone.utc).isoformat())
        .replace("{{output_prefix}}", output_prefix)
        .replace("{{ddb_file}}", "macpass.ddb")
        .replace("{{database_name}}", "macpass")
        .replace("{{ore_str_file}}", "ore.str")
        .replace("{{section_envelope_str_file}}", "section_envelope_slices.str")
        .replace("{{section_points_str_file}}", "section_world_points.str")
        .replace("{{minscale}}", "1000.0")
        .replace("{{sheet}}", "A3")
        .replace("{{orient}}", "Landscape")
        .replace("{{grid}}", "OBA3")
        .replace("{{border_id}}", "BORD")
        .replace("{{title}}", "NMA3")
        .replace("{{title_line1}}", f"Macpass Boundary Section {sec_canonical}")
        .replace("{{title_line2}}", "Companion v2.2 Delivery")
        .replace("{{title_line3}}", "Historical Availability Replay")
        .replace("{{ygli}}", "50")
        .replace("{{xgli}}", "50")
    )
    file_native_plot = delivery_dir / "native_plot.tcl"
    file_native_plot.write_text(tcl_rendered, encoding="utf-8")
    (native_dir / "native_plot.tcl").write_text(tcl_rendered, encoding="utf-8")

    # Chinese Delivery Report from template
    report_template_path = root / "templates" / "section-delivery" / "report_template_zh_v2.md"
    if not report_template_path.exists():
        raise FileNotFoundError(f"Report template missing: {report_template_path}")
    report_template = report_template_path.read_text(encoding="utf-8")

    v0_vol = v0_s.get("partial_volume_m3")
    v1_vol = v1_s.get("partial_volume_m3")
    do_vol = do_s.get("partial_volume_m3")
    reb_vol = reb_s.get("partial_volume_m3")

    c_v0_do = comparisons.get("v0_to_data_only", {})
    c_do_v1 = comparisons.get("data_only_to_v1", {})

    projected_holes_list_str = ", ".join(sorted(projected_holes_set)) if projected_holes_set else "None"

    report_rendered = (
        report_template
        .replace("{{delivery_id}}", run_id)
        .replace("{{section_canonical}}", sec_canonical)
        .replace("{{source_run}}", source_run)
        .replace("{{timestamp}}", datetime.now(timezone.utc).isoformat())
        .replace("{{start_x:.3f}}", f"{start[0]:.3f}")
        .replace("{{start_y:.3f}}", f"{start[1]:.3f}")
        .replace("{{start_z:.3f}}", f"{start[2]:.3f}")
        .replace("{{end_x:.3f}}", f"{end[0]:.3f}")
        .replace("{{end_y:.3f}}", f"{end[1]:.3f}")
        .replace("{{end_z:.3f}}", f"{end[2]:.3f}")
        .replace("{{u_x:.10f}}", f"{u[0]:.10f}")
        .replace("{{u_y:.10f}}", f"{u[1]:.10f}")
        .replace("{{u_z:.10f}}", f"{u[2]:.10f}")
        .replace("{{n_x:.10f}}", f"{n[0]:.10f}")
        .replace("{{n_y:.10f}}", f"{n[1]:.10f}")
        .replace("{{n_z:.10f}}", f"{n[2]:.10f}")
        .replace("{{band_m}}", f"{band:.1f}")
        .replace("{{projected_holes_count}}", str(len(projected_holes_set)))
        .replace("{{projected_holes_list}}", projected_holes_list_str)
        .replace("{{v0_volume:.2f}}", fmt(v0_vol, ".2f"))
        .replace("{{v1_volume:.2f}}", fmt(v1_vol, ".2f"))
        .replace("{{v0_blocks}}", fmt(v0_s.get("positive_fraction_blocks")))
        .replace("{{v0_vol_fmt}}", fmt(v0_vol, ",.2f"))
        .replace("{{v0_mass_fmt}}", fmt(v0_s.get("conditional_mass_t"), ",.2f"))
        .replace("{{v0_zn_fmt}}", fmt(v0_s.get("conditional_contained_zn_t"), ",.2f"))
        .replace("{{v0_grade_fmt}}", fmt(v0_s.get("mass_weighted_zn_pct"), ".2f"))
        .replace("{{do_blocks}}", fmt(do_s.get("positive_fraction_blocks")))
        .replace("{{do_vol_fmt}}", fmt(do_vol, ",.2f"))
        .replace("{{do_mass_fmt}}", fmt(do_s.get("conditional_mass_t"), ",.2f"))
        .replace("{{do_zn_fmt}}", fmt(do_s.get("conditional_contained_zn_t"), ",.2f"))
        .replace("{{do_grade_fmt}}", fmt(do_s.get("mass_weighted_zn_pct"), ".2f"))
        .replace("{{v1_blocks}}", fmt(v1_s.get("positive_fraction_blocks")))
        .replace("{{v1_vol_fmt}}", fmt(v1_vol, ",.2f"))
        .replace("{{v1_mass_fmt}}", fmt(v1_s.get("conditional_mass_t"), ",.2f"))
        .replace("{{v1_zn_fmt}}", fmt(v1_s.get("conditional_contained_zn_t"), ",.2f"))
        .replace("{{v1_grade_fmt}}", fmt(v1_s.get("mass_weighted_zn_pct"), ".2f"))
        .replace("{{reb_blocks}}", fmt(reb_s.get("positive_fraction_blocks")))
        .replace("{{reb_vol_fmt}}", fmt(reb_vol, ",.2f"))
        .replace("{{reb_mass_fmt}}", fmt(reb_s.get("conditional_mass_t"), ",.2f"))
        .replace("{{reb_zn_fmt}}", fmt(reb_s.get("conditional_contained_zn_t"), ",.2f"))
        .replace("{{reb_grade_fmt}}", fmt(reb_s.get("mass_weighted_zn_pct"), ".2f"))
        .replace("{{v0_to_do_mass}}", fmt(c_v0_do.get("conditional_mass_change_t"), "+,.2f"))
        .replace("{{v0_to_do_zn}}", fmt(c_v0_do.get("conditional_zn_change_t"), "+,.2f"))
        .replace("{{v0_to_do_grade}}", fmt(c_v0_do.get("mean_common_grade_change_pct"), "+.2f"))
        .replace("{{do_to_v1_vol}}", fmt(c_do_v1.get("volume_change_m3"), "+,.2f"))
        .replace("{{do_to_v1_mass}}", fmt(c_do_v1.get("conditional_mass_change_t"), "+,.2f"))
        .replace("{{do_to_v1_zn}}", fmt(c_do_v1.get("conditional_zn_change_t"), "+,.2f"))
        .replace("{{output_prefix}}", output_prefix)
    )
    file_report = delivery_dir / "section_delivery_report_zh.md"
    file_report.write_text(report_rendered, encoding="utf-8")

    # Diagnostic Plots (SVG & PNG)
    file_plot_svg = delivery_dir / "section_diagnostic_plot.svg"
    file_plot_png = delivery_dir / "section_diagnostic_plot.png"
    render_diagnostic_plot(
        section_id=sec_canonical,
        start=start,
        u=u,
        n=n,
        band=band,
        trajectories=trajectories,
        intervals=interps,
        v0_triangles=v0_triangles,
        v1_triangles=v1_triangles,
        output_svg=file_plot_svg,
        output_png=file_plot_png,
        xlim=sec_def["xlim"],
        ylim=sec_def["ylim"],
    )

    # Build Output Manifest
    delivery_outputs = [
        file_world_str,
        file_proj_str,
        file_env_str,
        file_change_json,
        file_change_csv,
        file_native_plot,
        file_report,
        file_plot_svg,
        file_plot_png,
    ]
    delivery_outputs += [p for p in native_dir.iterdir() if p.is_file()]
    output_manifest_records = []
    for out_f in delivery_outputs:
        rel_p = str(out_f.relative_to(delivery_dir)).replace("\\", "/")
        digest = compute_sha256(out_f)
        output_manifest_records.append({
            "relative_path": rel_p,
            "size_bytes": out_f.stat().st_size,
            "sha256": digest,
        })

    # Raw-to-Delivery Dependency Manifest
    manifest_data = {
        "schema": "raw-to-delivery-manifest/v1",
        "delivery_id": run_id,
        "source_run": source_run,
        "section_id": sec_canonical,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "geometry": {
            "origin": start.tolist(),
            "end": end.tolist(),
            "horizontal_unit_u": u.tolist(),
            "normal_n": n.tolist(),
            "projection_band_m": band,
            "projected_holes_count": len(projected_holes_set),
            "projected_holes": sorted(projected_holes_set),
        },
        "inputs": input_manifest_records,
        "outputs": output_manifest_records,
        "plot_style": {"scale_method": "Fit to Screen", "scale": None, "units": "M", "grid": "OBA3",
                       "sheet": "A3", "orientation": "Landscape"},
        "native_attribute_readback_required": True,
        "missing_values": {"native_D1": "NA is explicitly missing; never a measured zero", "native_D5": "blank is missing"},
        "hash_linkage": {
            out["relative_path"]: {
                "output_sha256": out["sha256"],
                "derived_from_input_count": len(input_manifest_records),
            }
            for out in output_manifest_records
        },
    }
    file_manifest = delivery_dir / "raw_to_delivery_manifest.json"
    file_manifest.write_text(json.dumps(manifest_data, indent=2, ensure_ascii=False), encoding="utf-8")

    # Preparation Receipt
    receipt = {
        "schema": "section-delivery-receipt/v1",
        "status": "PREPARED_AWAITING_NATIVE_EXECUTION",
        "delivery_id": run_id,
        "section_id": sec_canonical,
        "source_run": source_run,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "delivery_directory": str(delivery_dir),
        "manifest_file": "raw_to_delivery_manifest.json",
        "manifest_sha256": compute_sha256(file_manifest),
        "native_script": "native_plot.tcl",
        "native_script_sha256": compute_sha256(file_native_plot),
        "projected_holes_count": len(projected_holes_set),
        "projected_holes": sorted(projected_holes_set),
        "remaining_native_step": (
            "Main executes native_plot.tcl inside the native Surpac session via trusted native client. "
            "Surpac generates section_*.dwf and native_plot_receipt.tsv. "
            "Upon native completion, invoke finalize_delivery() to verify the DWF header and finalize delivery."
        ),
    }
    file_receipt = delivery_dir / "delivery_receipt.json"
    file_receipt.write_text(json.dumps(receipt, indent=2, ensure_ascii=False), encoding="utf-8")

    return receipt


def finalize_delivery(
    delivery_dir_or_receipt: Union[str, Path],
    project_root: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """Verify delivered package, checking manifest, STR coordinates, and native DWF results.

    Returns status 'PARTIAL_AWAITING_NATIVE_EXECUTION' if native DWF/receipt is pending,
    or 'VERIFIED_PACKAGE_FILES' once the native output container is verified.
    """
    p = Path(delivery_dir_or_receipt).resolve()
    if p.is_file() and p.name.endswith(".json"):
        delivery_dir = p.parent
    else:
        delivery_dir = p

    root = Path(project_root).resolve() if project_root else delivery_dir.parents[2]
    scoped_path(root, delivery_dir)
    if delivery_dir.parent != (root / "runs/section-delivery").resolve():
        raise ValueError("Delivery directory is outside runs/section-delivery")
    if not delivery_dir.exists():
        raise FileNotFoundError(f"Delivery directory not found: {delivery_dir}")

    manifest_file = delivery_dir / "raw_to_delivery_manifest.json"
    if not manifest_file.exists():
        raise FileNotFoundError(f"Manifest file missing: {manifest_file}")
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))

    prepared = json.loads((delivery_dir / "delivery_receipt.json").read_text(encoding="utf8"))
    if prepared.get("manifest_sha256") != compute_sha256(manifest_file):
        raise ValueError("Prepared manifest changed")
    for source in manifest["inputs"]:
        file = scoped_path(root, source["path"])
        if not file.is_file() or compute_sha256(file) != source["sha256"]:
            raise ValueError(f"Source artifact changed: {source['path']}")

    # 1. Verify manifest static outputs integrity
    verified_outputs = []
    for out in manifest.get("outputs", []):
        rel_p = out["relative_path"]
        target_f = scoped_path(delivery_dir, rel_p)
        if not target_f.exists():
            raise FileNotFoundError(f"Declared delivery artifact missing: {target_f}")
        actual_hash = compute_sha256(target_f)
        if actual_hash != out["sha256"]:
            raise ValueError(
                f"Digest mismatch for {rel_p}: expected {out['sha256']}, got {actual_hash}"
            )
        verified_outputs.append({
            "relative_path": rel_p,
            "sha256": actual_hash,
            "size_bytes": target_f.stat().st_size,
        })

    # 2. Verify STR file coordinates and D fields
    str_files_to_check = [
        delivery_dir / "section_world_points.str",
        delivery_dir / "section_projected_intervals.str",
        delivery_dir / "section_envelope_slices.str",
    ]
    str_readbacks = {}
    for str_f in str_files_to_check:
        pts = parse_str_file(str_f)
        if not pts:
            raise ValueError(f"String file contains no valid points: {str_f.name}")
        y_vals = [pt["y"] for pt in pts]
        x_vals = [pt["x"] for pt in pts]
        z_vals = [pt["z"] for pt in pts]
        str_readbacks[str_f.name] = {
            "point_count": len(pts),
            "y_range": (min(y_vals), max(y_vals)),
            "x_range": (min(x_vals), max(x_vals)),
            "z_range": (min(z_vals), max(z_vals)),
        }
        # For projected intervals, verify D fields preserve real hole IDs
        if "projected_intervals" in str_f.name or "world_points" in str_f.name:
            hole_ids_found = {pt["d2"] for pt in pts if pt.get("d2")}
            if not hole_ids_found:
                raise ValueError(f"No hole IDs found in D2 field of {str_f.name}")
            # Check no fabricated density
            for pt in pts:
                if pt.get("d5") is not None and pt["d5"] <= 0:
                    raise ValueError(f"Invalid non-positive or corrupted density value: {pt['d5']}")

    # 3. Check for native plot receipt and DWF output
    # Surpac may write receipt to delivery_dir or delivery_dir/native
    receipt_tsv = delivery_dir / "native_plot_receipt.tsv"
    if not receipt_tsv.exists():
        receipt_tsv = delivery_dir / "native" / "native_plot_receipt.tsv"

    # Find DWF file
    dwf_candidates = list(delivery_dir.glob("*.dwf")) + list((delivery_dir / "native").glob("*.dwf"))

    receipt_dict = {}
    if receipt_tsv.exists():
        receipt_dict = dict(line.split("\t", 1) for line in
                            receipt_tsv.read_text(encoding="utf8").splitlines() if "\t" in line)
        if receipt_dict.get("state") != "completed":
            raise ValueError(f"Native receipt indicates non-completed state: {receipt_dict}")

    # If native artifacts not yet present: return PARTIAL
    if not receipt_tsv.exists() or not dwf_candidates:
        missing = []
        if not receipt_tsv.exists():
            missing.append("native_plot_receipt.tsv")
        if not dwf_candidates:
            missing.append("section_*.dwf")
        return {
            "status": "PARTIAL_AWAITING_NATIVE_EXECUTION",
            "delivery_id": manifest.get("delivery_id"),
            "section_id": manifest.get("section_id"),
            "delivery_directory": str(delivery_dir),
            "verified_static_outputs": verified_outputs,
            "missing_native_outputs": missing,
            "str_readbacks": str_readbacks,
            "remaining_native_step": (
                "Main executes native_plot.tcl in the single native Surpac session via trusted native client. "
                "Then run finalize_delivery() to verify the returned native DWF."
            ),
            "manifest_status": "PASS_STATIC_VERIFIED",
        }


    for field in ("delivery_id", "section_id"):
        if receipt_dict.get(field) != manifest.get(field):
            raise ValueError(f"Native receipt identity mismatch: {field}")
    dwf_file = scoped_path(receipt_tsv.parent, receipt_dict.get("dwf_file", ""))
    if dwf_file.parent != receipt_tsv.parent or not dwf_file.is_file():
        raise ValueError("Invalid DWF path in native receipt")
    # Validate content before trusting metadata-only receipts.
    dwf_metadata = validate_dwf(dwf_file)
    style = manifest.get("plot_style", {})
    if style.get("scale") is not None and not math.isclose(dwf_metadata["x_scale"], style["scale"], rel_tol=1e-8):
        raise ValueError("DWF actual scale differs from the prepared plot style")
    dwf_metadata.update(scale_method=style.get("scale_method", "legacy fit"), requested_scale=style.get("scale"))
    native_readbacks = {}
    if manifest.get("native_attribute_readback_required"):
        for source in str_files_to_check:
            readback = receipt_tsv.parent / (source.stem + "_readback.str")
            expected, actual = parse_str_file(source), parse_str_file(readback)
            if len(expected) != len(actual):
                raise ValueError(f"Native STR point count differs: {source.name}")
            max_error = 0.0
            for left, right in zip(expected, actual):
                if any(left[k] != right[k] for k in ("string", "d2")):
                    raise ValueError(f"Native STR identity/order differs: {source.name}")
                for key in ("x", "y", "z", "d1", "d3", "d4", "d5", "d6"):
                    x, y = left[key], right[key]
                    if x is None and y is None:
                        continue
                    if x is None or y is None or not math.isfinite(y) or abs(x-y) > .001:
                        raise ValueError(f"Native STR coordinate/attribute differs: {source.name} {key}")
                    if key in ("x", "y", "z"):
                        max_error = max(max_error, abs(x-y))
            native_readbacks[source.name] = {"points": len(actual), "max_xyz_error_m": max_error,
                "D1_D6_and_order_verified": True, "sha256": compute_sha256(readback)}
    if receipt_dict.get("dwf_bytes") != str(dwf_file.stat().st_size):
        raise ValueError("Native receipt DWF size differs")
    if receipt_dict.get("restore_errors") or not receipt_dict.get("plot_editor_before") or receipt_dict.get("plot_editor_before") != receipt_dict.get("plot_editor_after"):
        raise ValueError("Native session option restoration is not confirmed")
    if receipt_dict.get("execution_scope") != "dedicated_plot_process" or receipt_dict.get("work_session_changed") != "no":
        raise ValueError("Only the verified dedicated-process plotting route is supported")
    job_path = receipt_tsv.parent / "plot_job.json"
    job = json.loads(job_path.read_text(encoding="utf8"))
    if str(job.get("pid")) != receipt_dict.get("pid") or job.get("delivery_id") != manifest["delivery_id"] or job.get("process_exit_observed") is not True:
        raise ValueError("Native plot process identity/exit has not been reconciled")
    if job["script_sha256"] != compute_sha256(receipt_tsv.parent / "native_plot.tcl") or job["defaults_sha256"] != compute_sha256(receipt_tsv.parent / "defaults-display.ssi"):
        raise ValueError("Launched native plot inputs changed")
    result = {
        "status": "VERIFIED_PACKAGE_FILES",
        "delivery_id": manifest["delivery_id"], "section_id": manifest["section_id"],
        "delivery_directory": str(delivery_dir), "dwf_file": str(dwf_file),
        "dwf_sha256": compute_sha256(dwf_file), "native_receipt": receipt_dict,
        "dwf_metadata": dwf_metadata, "native_reopen_verified": False,
        "native_str_readbacks": native_readbacks,
        "verified_static_outputs": verified_outputs, "str_readbacks": str_readbacks,
        "manifest_status": "PASS_INPUTS_OUTPUTS_CONTAINER",
        "limits": ["Container and native execution receipts do not prove human review or geological validity",
                   "Fresh native DWF reopening is a separate acceptance"],
    }
    prepared.update(status=result["status"], dwf_file=str(dwf_file.relative_to(delivery_dir)),
                    dwf_sha256=result["dwf_sha256"], dwf_metadata=dwf_metadata,
                    native_receipt_sha256=compute_sha256(receipt_tsv))
    (delivery_dir / "delivery_receipt.json").write_text(json.dumps(prepared, indent=2, ensure_ascii=False), encoding="utf8")
    (delivery_dir / "native_plot_validation.json").write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf8")
    return result


def main():
    parser = argparse.ArgumentParser(description="Surpac Companion v2.2 Section Delivery Tool")
    subparsers = parser.add_subparsers(dest="action", required=True)

    prep_parser = subparsers.add_parser("prepare", help="Prepare a section delivery package")
    prep_parser.add_argument("--project-root", default=".", help="Project root directory")
    prep_parser.add_argument("--run-id", required=True, help="Unique delivery run ID")
    prep_parser.add_argument("--source-run", default="chat-native-update-01", help="Source historical update run")
    prep_parser.add_argument("--section-id", default="H-H", help="Section identifier (H-H or A-A)")

    fin_parser = subparsers.add_parser("finalize", help="Finalize and verify section delivery")
    fin_parser.add_argument("delivery_path", help="Path to delivery directory or receipt JSON")

    args = parser.parse_args()
    if args.action == "prepare":
        receipt = prepare_delivery(
            project_root=args.project_root,
            run_id=args.run_id,
            source_run=args.source_run,
            section_id=args.section_id,
        )
        print(json.dumps(receipt, indent=2))
    elif args.action == "finalize":
        result = finalize_delivery(args.delivery_path)
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
