from __future__ import annotations

import math
from typing import Any

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage

from .evidence import rational
from .model import Box, StudioError, list_value, number, point
from .railfit import Calibration


def _rod_point(raw: dict, keys: tuple[str, ...], name: str) -> tuple[float, float]:
    value = None
    for key in keys:
        if raw.get(key) is not None:
            value = raw[key]
            break
    if value is None:
        raise StudioError(f"Choose the {name}")
    return point(value, name)


def _float_box(value: Any, name: str = "hole") -> dict:
    if isinstance(value, dict):
        if "box" in value:
            return _float_box(value["box"], name)
        if "start" in value and "end" in value:
            a = point(value["start"], name + " start")
            b = point(value["end"], name + " end")
            x0, x1 = sorted((a[0], b[0]))
            y0, y1 = sorted((a[1], b[1]))
            return {"kind": "rect", "x0": x0, "y0": y0, "x1": x1, "y1": y1}
        if "points" in value:
            pts = [point(p, name + " point") for p in list_value(value["points"], name + " points", 64, 3)]
            return {"kind": "polygon", "points": pts}
        try:
            x0 = float(value["x"])
            y0 = float(value["y"])
            x1 = x0 + float(value["width"])
            y1 = y0 + float(value["height"])
        except (KeyError, TypeError, ValueError) as exc:
            raise StudioError(f"{name} needs x, y, width and height") from exc
        return {"kind": "rect", "x0": x0, "y0": y0, "x1": x1, "y1": y1}
    if isinstance(value, (list, tuple)) and len(value) == 4:
        x, y, w, h = (float(v) for v in value)
        return {"kind": "rect", "x0": x, "y0": y, "x1": x + w, "y1": y + h}
    raise StudioError(f"{name} must be a framed rectangle or polygon")


def parse_holes(raw: dict) -> list[dict]:
    value = raw.get("holes", raw.get("hole_boxes", raw.get("openings")))
    if value is None and raw.get("hole") is not None:
        value = [raw["hole"]]
    if value is None:
        return []
    rows = list_value(value, "framed holes", 40, 0)
    holes = []
    for i, row in enumerate(rows):
        hole = _float_box(row, f"hole {i + 1}")
        hole["index"] = i + 1
        holes.append(hole)
    return holes


def parse_rod(raw: dict, *, aspect: float = 1.0,
              calibration: Calibration | None = None) -> dict:
    p = _rod_point(raw, ("handle_projection", "handle_point", "projection",
                         "handle_xy", "handle"), "handle projection")
    q = _rod_point(raw, ("target_point", "target", "back_point", "reach_point",
                         "reach", "destination"), "back target")
    h = number(raw.get("handle_height", raw.get("height_outside",
                 raw.get("handle_height_mm", raw.get("height_mm")))),
               "handle height in front of paper", 0, 100_000)
    depth_between = number(raw.get("layer_distance", raw.get("front_back_distance",
                           raw.get("layer_gap", raw.get("depth_mm")))),
                           "front-to-back layer distance", 0, 100_000)
    diameter = raw.get("diameter", raw.get("rod_diameter", raw.get("diameter_mm")))
    if diameter is None:
        radius = number(raw.get("radius", raw.get("rod_radius")), "rod radius", 1e-6, 100_000)
        diameter = 2 * radius
    else:
        diameter = number(diameter, "rod diameter", 1e-6, 100_000)
    if calibration is None:
        ruler_value = raw.get("ruler") or {"start": raw.get("start"), "end": raw.get("end"),
                       "millimeters": raw.get("millimeters", raw.get("ruler_millimeters"))}
        calibration = Calibration.parse(ruler_value, aspect=aspect, raw=raw)
    if calibration is None and raw.get("mm_per_pixel") is not None:
        calibration = Calibration(number(raw["mm_per_pixel"], "millimeters per pixel", 1e-8, 1e4), aspect)
    if calibration is None and raw.get("millimeters_per_pixel") is not None:
        calibration = Calibration(number(raw["millimeters_per_pixel"], "millimeters per pixel", 1e-8, 1e4), aspect)
    if calibration is None and raw.get("pixels_per_mm") is not None:
        pixels_per_mm = number(raw.get("pixels_per_mm"), "pixels per millimeter", 1e-6, 1e6)
        calibration = Calibration(1.0 / pixels_per_mm, aspect)
    if calibration is None and isinstance(raw.get("calibration"), dict):
        calibration = Calibration.parse(raw["calibration"], aspect=aspect, raw=raw)
    if calibration is None:
        raise StudioError("Calibrate Physical ruler with start, end and millimeters")

    dx_mm, dy_mm = calibration.vector_mm(q[0] - p[0], q[1] - p[1])
    horizontal = math.hypot(dx_mm, dy_mm)
    depth = h + depth_between
    if depth <= 1e-12:
        raise StudioError("The handle height plus layer distance must be positive")
    length = math.hypot(horizontal, depth)
    fraction = h / depth
    center = (p[0] + fraction * (q[0] - p[0]), p[1] + fraction * (q[1] - p[1]))

    radius_mm = diameter / 2
    major_mm = radius_mm * length / depth
    minor_mm = radius_mm
    if horizontal > 1e-12:
        ux, uy = dx_mm / horizontal, dy_mm / horizontal
    else:
        ux, uy = 1.0, 0.0
    k = calibration.mm_per_pixel
    # Semi-axis displacement vectors in raw image/stage coordinates.
    major = (ux * major_mm / k / aspect, uy * major_mm / k)
    minor = (-uy * minor_mm / k / aspect, ux * minor_mm / k)
    bbox = {
        "left": center[0] - math.hypot(major[0], minor[0]),
        "right": center[0] + math.hypot(major[0], minor[0]),
        "top": center[1] - math.hypot(major[1], minor[1]),
        "bottom": center[1] + math.hypot(major[1], minor[1]),
    }
    bbox["width"] = bbox["right"] - bbox["left"]
    bbox["height"] = bbox["bottom"] - bbox["top"]
    return {
        "handle_projection": p, "target": q, "crossing": center,
        "handle_height_mm": h, "layer_distance_mm": depth_between,
        "depth_mm": depth, "diameter_mm": diameter,
        "horizontal_reach_mm": horizontal,
        "true_slant_length_mm": length,
        "handle_to_front_mm": fraction * length,
        "front_to_target_mm": (1 - fraction) * length,
        "angle_from_front_deg": math.degrees(math.asin(min(1, depth / length))),
        "angle_from_normal_deg": math.degrees(math.acos(min(1, depth / length))),
        "center": center, "major_axis": major, "minor_axis": minor,
        "semi_major_px": math.hypot(*major), "semi_minor_px": math.hypot(*minor),
        "radius_px": minor_mm / k, "required_box": bbox, "bbox": bbox, "calibration": calibration,
    }


def ellipse_points(geometry: dict, count: int = 160) -> list[tuple[float, float]]:
    cx, cy = geometry["center"]
    ax, ay = geometry["major_axis"]
    bx, by = geometry["minor_axis"]
    points = []
    for i in range(count):
        theta = 2 * math.pi * i / count
        c, s = math.cos(theta), math.sin(theta)
        points.append((cx + ax * c + bx * s, cy + ay * c + by * s))
    return points


def ellipse_contains(geometry: dict, x: float, y: float) -> bool:
    cx, cy = geometry["center"]
    ax, ay = geometry["major_axis"]
    bx, by = geometry["minor_axis"]
    det = ax * by - ay * bx
    if abs(det) < 1e-12:
        return False
    dx, dy = x - cx, y - cy
    u = (dx * by - dy * bx) / det
    v = (ax * dy - ay * dx) / det
    return u * u + v * v <= 1 + 1e-9


def _point_in_polygon(x: float, y: float, points: list[tuple[float, float]]) -> bool:
    inside = False
    j = len(points) - 1
    for i in range(len(points)):
        xi, yi = points[i]
        xj, yj = points[j]
        if ((yi > y) != (yj > y)) and x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi:
            inside = not inside
        j = i
    return inside


def point_in_hole(x: float, y: float, hole: dict, tolerance: float = 1e-7) -> bool:
    if hole["kind"] == "rect":
        return (hole["x0"] - tolerance <= x <= hole["x1"] + tolerance and
                hole["y0"] - tolerance <= y <= hole["y1"] + tolerance)
    return _point_in_polygon(x, y, hole["points"])


def ellipse_fits_hole(geometry: dict, hole: dict) -> bool:
    if hole["kind"] == "rect":
        cx, cy = geometry["center"]
        ax, ay = geometry["major_axis"]
        bx, by = geometry["minor_axis"]
        rx = math.hypot(ax, bx)
        ry = math.hypot(ay, by)
        eps = 1e-6
        return (cx - rx >= hole["x0"] - eps and cx + rx <= hole["x1"] + eps and
                cy - ry >= hole["y0"] - eps and cy + ry <= hole["y1"] + eps)
    # Polygon frames are usually detailed; use a dense conservative boundary
    # plus interior grid and reject if any sample is outside.
    boundary = ellipse_points(geometry, 256)
    if not all(point_in_hole(x, y, hole) for x, y in boundary):
        return False
    bbox = geometry["bbox"]
    for y in np.linspace(bbox["top"], bbox["bottom"], 80):
        for x in np.linspace(bbox["left"], bbox["right"], 80):
            if ellipse_contains(geometry, float(x), float(y)) and not point_in_hole(float(x), float(y), hole):
                return False
    return True


def evaluate_holes(geometry: dict, holes: list[dict]) -> list[dict]:
    rows = []
    for hole in holes:
        fits = ellipse_fits_hole(geometry, hole)
        rows.append({"hole": hole["index"], "fits_entire_section": bool(fits),
                     "kind": hole["kind"],
                     "bounds": {k: round(hole[k], 3) for k in ("x0", "y0", "x1", "y1")}
                     if hole["kind"] == "rect" else None})
    return rows


def ellipse_mask_array(geometry: dict, area: Box) -> np.ndarray:
    height, width = area.shape
    local_y, local_x = np.indices((height, width), dtype=np.float32)
    x = local_x + area.x0 + .5
    y = local_y + area.y0 + .5
    cx, cy = geometry["center"]
    ax, ay = geometry["major_axis"]
    bx, by = geometry["minor_axis"]
    det = ax * by - ay * bx
    dx, dy = x - cx, y - cy
    u = (dx * by - dy * bx) / det
    v = (ax * dy - ay * dx) / det
    return (u * u + v * v) <= 1 + 1e-9


def _evidence_grid(geometry: dict, area: Box, max_samples: int = 3600):
    bbox = geometry["bbox"]
    x0 = max(area.x0, math.floor(bbox["left"]))
    x1 = min(area.x1 - 1, math.ceil(bbox["right"]))
    y0 = max(area.y0, math.floor(bbox["top"]))
    y1 = min(area.y1 - 1, math.ceil(bbox["bottom"]))
    if x1 < x0 or y1 < y0:
        return []
    width, height = x1 - x0 + 1, y1 - y0 + 1
    step = max(1, math.ceil(math.sqrt(width * height / max_samples)))
    coords = []
    for y in range(y0, y1 + 1, step):
        for x in range(x0, x1 + 1, step):
            if ellipse_contains(geometry, x + 0.5, y + 0.5):
                coords.append((x, y))
    return coords


def classify_rod_evidence(context, raw: dict, geometry: dict, holes: list[dict],
                          area: Box) -> tuple[dict, np.ndarray, Box]:
    frame = context.scene.frame(raw.get("frame"))
    front_id = raw.get("front", raw.get("layer"))
    if front_id:
        context.scene.layer(front_id)
        rendering = context.render(frame, area, inspect=True, only=(front_id,))
    else:
        front_id = None
        rendering = context.render(frame, area, inspect=True)
    floor = number(raw.get("threshold"), "minimum paper alpha", .01, .999, .5)
    coords = _evidence_grid(geometry, area)
    counts = {"section_samples": 0, "paper_samples": 0,
              "clear_captured_samples": 0, "unphotographed_samples": 0,
              "certified_samples": 0}
    paper_mask = rendering.final_alpha >= floor
    for x, y in coords:
        counts["section_samples"] += 1
        readout = rendering.measured_pixel(x, y)
        entries = readout.get("evidence", [])
        if front_id:
            entries = [e for e in entries if e.get("layer") == front_id]
        certified = any(point_in_hole(x + .5, y + .5, hole) for hole in holes)
        if certified:
            counts["certified_samples"] += 1
        if not entries:
            counts["unphotographed_samples"] += 1
            continue
        entry = entries[0]
        if not entry.get("within_original", True):
            counts["unphotographed_samples"] += 1
        elif float(entry.get("layer_alpha", 0)) >= floor:
            counts["paper_samples"] += 1
        else:
            counts["clear_captured_samples"] += 1
    # Boundary catches a thin paper lip between grid samples.
    edge_paper = edge_unknown = 0
    for x, y in ellipse_points(geometry, 180):
        ix, iy = round(x), round(y)
        if not area.contains(ix, iy):
            edge_unknown += 1
            continue
        readout = rendering.measured_pixel(ix, iy)
        entries = readout.get("evidence", [])
        if front_id:
            entries = [e for e in entries if e.get("layer") == front_id]
        if not entries or not entries[0].get("within_original", True):
            edge_unknown += 1
        elif float(entries[0].get("layer_alpha", 0)) >= floor:
            edge_paper += 1
    counts["edge_paper_samples"] = edge_paper
    counts["edge_unphotographed_samples"] = edge_unknown
    paper_contact = counts["paper_samples"] > 0 or edge_paper > 0
    unphotographed = counts["unphotographed_samples"] > 0 or edge_unknown > 0

    ellipse_mask = ellipse_mask_array(geometry, area)
    if ellipse_mask.any() and paper_mask.any():
        distance = ndimage.distance_transform_edt(~paper_mask)
        clearance_px = float(distance[ellipse_mask].min())
    elif paper_mask.any():
        clearance_px = math.inf
    else:
        clearance_px = math.inf
    k = geometry["calibration"].mm_per_pixel
    counts["paper_contact"] = paper_contact
    counts["unphotographed_contact"] = unphotographed
    counts["paper_clearance_mm"] = rational(clearance_px * k, 4) if math.isfinite(clearance_px) else None
    return counts, rendering.image, area


def _render_rod_image(base_image: np.ndarray, area: Box, geometry: dict,
                      holes: list[dict], fit_hole: dict | None,
                      paper: bool, unknown: bool) -> np.ndarray:
    image = Image.fromarray(base_image).convert("RGBA")
    overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    def xy(x, y):
        return x - area.x0, y - area.y0

    for hole in holes:
        color = (103, 216, 171, 220) if fit_hole and hole["index"] == fit_hole["hole"] else (112, 161, 241, 210)
        if hole["kind"] == "rect":
            draw.rectangle((xy(hole["x0"], hole["y0"]), xy(hole["x1"], hole["y1"])),
                           outline=color, width=3)
        else:
            pts = [xy(x, y) for x, y in hole["points"]]
            draw.line(pts + [pts[0]], fill=color, width=3)
    p = geometry["handle_projection"]
    q = geometry["target"]
    c = geometry["center"]
    draw.line([xy(*p), xy(*q)], fill=(253, 207, 133, 235), width=2)
    for point, color, radius in ((p, (112, 161, 241, 255), 6),
                                 (q, (244, 174, 72, 255), 6),
                                 (c, (237, 111, 147, 255), 4)):
        x, y = xy(*point)
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=color)
    outline = (237, 111, 147, 255) if paper else (244, 174, 72, 255) if unknown else (103, 216, 171, 255)
    pts = [xy(x, y) for x, y in ellipse_points(geometry, 180)]
    fill = outline[:3] + (48,)
    draw.polygon(pts, fill=fill, outline=outline)
    draw.line(pts + [pts[0]], fill=outline, width=3)
    image.alpha_composite(overlay)
    return np.asarray(image)


def rod_check(context=None, raw: dict | None = None):
    # Also support direct pure calls as rod_check(input), without a render context.
    if raw is None:
        raw = context
        context = None
    aspect = context.scene.pixel_aspect if context is not None else float(raw.get("pixel_aspect", 1.0))
    geometry = parse_rod(raw, aspect=aspect)
    holes = parse_holes(raw)
    hole_rows = evaluate_holes(geometry, holes)
    fit_hole = next((row for row in hole_rows if row["fits_entire_section"]), None)

    if context is None:
        paper = bool(raw.get("paper_contact", False))
        unknown = bool(raw.get("unphotographed_contact", raw.get("outside_original", False)))
        sample_count = len(ellipse_points(geometry, 96))
        evidence = {"section_samples": sample_count,
                    "paper_samples": 1 if paper else 0,
                    "unphotographed_samples": 1 if unknown else 0,
                    "certified_samples": sample_count if fit_hole is not None else 0,
                    "paper_contact": paper,
                    "unphotographed_contact": unknown,
                    "paper_clearance_mm": raw.get("paper_clearance_mm")}
        status = ("paper_contact" if paper else
                  "clear_in_evidenced_hole" if fit_hole and not unknown else
                  "certified_hole_but_unphotographed_edge" if fit_hole else
                  "unphotographed" if unknown else "outside_evidenced_hole")
        summary = {
            "status": status,
            "true_slant_length_mm": rational(geometry["true_slant_length_mm"], 4),
            "slant_length_mm": rational(geometry["true_slant_length_mm"], 4),
            "length_mm": rational(geometry["true_slant_length_mm"], 4),
            "fits_evidenced_hole": fit_hole is not None,
            "fits_hole": fit_hole is not None,
            "inside_hole": fit_hole is not None,
            "paper_contact": paper,
            "unphotographed_contact": unknown,
        }
        return {"summary": summary, "rows": hole_rows,
                "columns": ["hole", "fits_entire_section", "kind", "bounds"],
                "geometry": {k: v for k, v in geometry.items() if k != "calibration"},
                "holes": hole_rows, "evidence": evidence,
                "true_slant_length_mm": summary["true_slant_length_mm"],
                "slant_length_mm": summary["slant_length_mm"],
                "length_mm": summary["length_mm"],
                "fits_hole": summary["fits_hole"],
                "paper_contact": paper,
                "unphotographed_contact": unknown}

    scene = context.scene
    frame = scene.frame(raw.get("frame"))
    requested_area = Box.parse(raw.get("area"), scene.extent) if raw.get("area") is not None else scene.extent
    b = geometry["bbox"]
    margin = 24
    needed = Box(math.floor(b["left"]) - margin, math.floor(b["top"]) - margin,
                 math.ceil(b["right"]) + margin + 1, math.ceil(b["bottom"]) + margin + 1)
    evidence_area = needed.intersect(scene.extent)
    if evidence_area.width < 2 or evidence_area.height < 2:
        evidence_area = requested_area.intersect(scene.extent)

    evidence, _, evidence_area = classify_rod_evidence(
        context, raw, geometry, holes, evidence_area)
    base_image = context.render(frame, evidence_area).image
    paper = evidence["paper_contact"]
    unknown = evidence["unphotographed_contact"]
    if paper:
        status = "paper_contact"
        message = "The full rod section intersects paper; the direction is blocked."
    elif fit_hole is not None and not unknown:
        status = "clear_in_evidenced_hole"
        message = "The complete oblique section is inside a framed hole with captured clear support."
    elif fit_hole is not None:
        status = "certified_hole_but_unphotographed_edge"
        message = "The framed hole certifies clearance, but some section pixels were not captured in the original."
    elif unknown:
        status = "unphotographed"
        message = "Some section positions are outside the original capture; paper clearance is not evidenced there."
    else:
        status = "outside_evidenced_hole"
        message = "The complete section is not contained by one framed hole."

    image = _render_rod_image(base_image, evidence_area, geometry, holes, fit_hole, paper, unknown)
    length_mm = rational(geometry["true_slant_length_mm"], 4)
    hole_fit = fit_hole is not None and not paper
    summary = {
        "status": status, "message": message,
        "true_slant_length_mm": length_mm,
        "slant_length_mm": length_mm,
        "length_mm": length_mm,
        "horizontal_reach_mm": rational(geometry["horizontal_reach_mm"], 4),
        "handle_to_front_mm": rational(geometry["handle_to_front_mm"], 4),
        "front_to_target_mm": rational(geometry["front_to_target_mm"], 4),
        "crossing": [round(geometry["center"][0], 3), round(geometry["center"][1], 3)],
        "section_major_axis_px": rational(geometry["semi_major_px"], 3),
        "section_minor_axis_px": rational(geometry["semi_minor_px"], 3),
        "fits_evidenced_hole": hole_fit,
        "fits_hole": hole_fit,
        "inside_hole": hole_fit,
        "section_in_hole": fit_hole is not None,
        "fit_hole": fit_hole["hole"] if fit_hole else None,
        "paper_contact": paper,
        "collides_paper": paper,
        "can_touch_paper": paper,
        "unphotographed_contact": unknown,
        "outside_original": unknown,
        "not_captured": unknown,
        "paper_clearance_mm": evidence["paper_clearance_mm"],
        "section_samples": evidence["section_samples"],
        "paper_samples": evidence["paper_samples"],
        "unphotographed_samples": evidence["unphotographed_samples"],
        "certified_samples": evidence["certified_samples"],
        "area": evidence_area.as_dict(),
    }
    rows = list(hole_rows)
    rows.append({"check": "true slant length", "status": status,
                 "value_mm": summary["true_slant_length_mm"], "samples": evidence["section_samples"]})
    rows.append({"check": "paper contact", "status": "touch_possible" if paper else "no_paper_sample",
                 "value_mm": evidence["paper_clearance_mm"], "samples": evidence["paper_samples"]})
    rows.append({"check": "original coverage",
                 "status": "unphotographed" if unknown else "captured",
                 "value_mm": None, "samples": evidence["unphotographed_samples"]})
    geometry_json = {k: v for k, v in geometry.items() if k != "calibration"}
    return {"summary": summary, "rows": rows,
            "columns": ["hole", "fits_entire_section", "kind", "bounds",
                        "check", "status", "value_mm", "samples"],
            "image": image,
            "geometry": geometry_json,
            "rod": {**geometry_json, **summary},
            "true_slant_length_mm": summary["true_slant_length_mm"],
            "slant_length_mm": summary["slant_length_mm"],
            "length_mm": summary["length_mm"],
            "fits_hole": summary["fits_hole"],
            "paper_contact": paper,
            "unphotographed_contact": unknown,
            "evidence": evidence}


measure_rod = parse_rod
check_rod = rod_check
rod_hole_clearance = evaluate_holes
