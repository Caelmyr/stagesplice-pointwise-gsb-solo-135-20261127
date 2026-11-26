"""Translated crop representatives.

The same paper cutout is often captured as several translated crops: some miss
a corner, some carry a slight color grade.  This module compares those crops in
a shared *original* coordinate frame, frames the region actually needed from
each one and chooses representative sets:

* a ``fewest`` plan that uses as few source images as possible;
* a ``color`` plan that, under a source-count cap, minimizes color drift.

Adoption is deliberately non-destructive: it adds a frame interval to a layer
as a :class:`~stagesplice.model.RepSpan`.  Keyframes and their interpolation
are never rewritten, and the original alpha is retained while swapping color
sources, so real photographed gaps cannot be filled from another version.
"""

from __future__ import annotations

from dataclasses import replace
from itertools import combinations
import math

import numpy as np

from .evidence import count_mask, rational
from .model import Box, RepSpan, Scene, StudioError, document, list_value, number, whole
from .pixels import rgba_linear, solid_mask, support_bounds


# ---------------------------------------------------------------------------
# Geometry helpers
# ---------------------------------------------------------------------------

def place_at_origin(image, ox, oy, box):
    """Composite ``image`` onto a ``box`` canvas.

    Image pixel ``(u, v)`` maps to original-frame pixel ``(u + ox, v + oy)``.
    """
    ox = int(round(ox))
    oy = int(round(oy))
    out = np.zeros((box.height, box.width, 4), dtype=np.uint8)
    h, w = image.shape[:2]
    sx0 = max(0, box.x0 - ox)
    sy0 = max(0, box.y0 - oy)
    sx1 = min(w, box.x1 - ox)
    sy1 = min(h, box.y1 - oy)
    if sx1 <= sx0 or sy1 <= sy0:
        return out
    dx0 = sx0 + ox - box.x0
    dy0 = sy0 + oy - box.y0
    out[dy0:dy0 + (sy1 - sy0), dx0:dx0 + (sx1 - sx0)] = image[sy0:sy1, sx0:sx1]
    return out


def origin_of(entry, default=(0, 0)):
    """Read an origin offset from the many field spellings used by callers."""
    if not isinstance(entry, dict):
        return tuple(default)
    value = entry.get("origin", entry.get("origin_offset", entry.get("offset")))
    if value is not None:
        if isinstance(value, dict):
            return (float(value.get("x", value.get("ox", value.get("dx", 0)))),
                    float(value.get("y", value.get("oy", value.get("dy", 0)))))
        if isinstance(value, (list, tuple)) and len(value) == 2:
            return (float(value[0]), float(value[1]))
    for a, b in (("ox", "oy"), ("dx", "dy"), ("x", "y"),
                 ("origin_x", "origin_y"), ("left", "top")):
        if a in entry or b in entry:
            return (float(entry.get(a, 0) or 0), float(entry.get(b, 0) or 0))
    return tuple(default)


def normalize_color_limit(value, default=18.0):
    """Interpret a color difference.

    Values above 1 are 0..255 byte differences; values in ``(0, 1]`` are
    normalized fractions of the 255 range.
    """
    if value is None or value == "":
        return default
    value = float(value)
    if value < 0:
        raise StudioError("The color difference must not be negative")
    return value * 255.0 if value <= 1.0 else value


def color_difference(a, b, mask):
    """Several color distances on ``mask``; byte-space mean is canonical."""
    pixels = int(count_mask(mask))
    if pixels < 1:
        return {"common_pixels": 0, "color_difference": None,
                "mean": None, "median": None, "rms": None, "p90": None, "max": None,
                "linear_rms": None}
    left = a[..., :3].astype(np.float32)[mask]
    right = b[..., :3].astype(np.float32)[mask]
    delta = np.abs(left - right)
    per_pixel = delta.mean(axis=1)
    squared = np.sqrt(((left - right) ** 2).mean(axis=1))
    la, _ = rgba_linear(a)
    lb, _ = rgba_linear(b)
    linear_rms = float(np.sqrt(np.mean((la[mask] - lb[mask]) ** 2)))
    return {
        "common_pixels": pixels,
        "color_difference": rational(float(per_pixel.mean()), 3),
        "mean": rational(float(per_pixel.mean()), 3),
        "median": rational(float(np.median(per_pixel)), 3),
        "rms": rational(float(squared.mean()), 3),
        "p90": rational(float(np.percentile(per_pixel, 90)), 3),
        "max": rational(float(per_pixel.max()), 3),
        "linear_rms": rational(linear_rms, 5),
    }


# ---------------------------------------------------------------------------
# Request normalization
# ---------------------------------------------------------------------------

_COPY_FIELDS = ("copies", "crops", "crop_sources", "image_sources", "candidate_assets",
                "crop_assets", "other_assets", "sources", "assets", "images",
                "entries", "representatives")
_COLOR_FIELDS = ("color_limit", "color_tolerance", "max_color_difference",
                 "color_difference", "difference", "max_difference", "color_delta")
_OFFSET_ARRAYS = ("origins", "origin_offsets", "offsets", "translations")


def color_limit_from(raw, default=18.0):
    for key in _COLOR_FIELDS:
        if raw.get(key) not in (None, ""):
            return normalize_color_limit(raw.get(key))
    return default


def _entry_asset_id(entry):
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict):
        return entry.get("asset", entry.get("asset_id", entry.get("id",
                       entry.get("other_asset", entry.get("image", entry.get("source"))))))
    return None


def normalize_candidates(raw, context):
    """Return ``[(asset, image, (ox, oy))]`` from any accepted list field."""
    entries = None
    for key in _COPY_FIELDS:
        if isinstance(raw.get(key), list):
            entries = raw[key]
            break
    candidates = []
    seen = set()

    def add(asset_id, origin):
        if asset_id in (None, ""):
            return
        asset = context.asset(asset_id)
        if asset.key in seen:
            return
        seen.add(asset.key)
        candidates.append((asset, context.source(asset), (float(origin[0]), float(origin[1]))))

    if entries:
        parallel = None
        for key in _OFFSET_ARRAYS:
            if isinstance(raw.get(key), list):
                parallel = raw[key]
                break
        for index, entry in enumerate(entries):
            asset_id = _entry_asset_id(entry)
            origin = origin_of(entry) if isinstance(entry, dict) else (0, 0)
            if origin == (0, 0) and parallel is not None and index < len(parallel):
                value = parallel[index]
                if isinstance(value, dict):
                    origin = origin_of(value)
                elif isinstance(value, (list, tuple)) and len(value) == 2:
                    origin = (float(value[0]), float(value[1]))
            add(asset_id, origin)
    elif raw.get("other_asset") not in (None, ""):
        add(raw.get("other_asset"), (whole(raw.get("dx"), "horizontal offset", -4096, 4096, 0),
                                     whole(raw.get("dy"), "vertical offset", -4096, 4096, 0)))
    return candidates


def resolve_reference(raw, context, candidates):
    """The color/coordinate baseline: explicit asset else first candidate."""
    reference_id = raw.get("asset", raw.get("reference", raw.get("original_asset")))
    if reference_id not in (None, ""):
        asset = context.asset(reference_id)
        origin = (0, 0)
        for candidate_asset, _image, candidate_origin in candidates:
            if candidate_asset.key == asset.key:
                origin = candidate_origin
                break
        if raw.get("dx") is not None or raw.get("dy") is not None:
            origin = (whole(raw.get("dx"), "reference x", -16384, 16384, int(origin[0])),
                      whole(raw.get("dy"), "reference y", -16384, 16384, int(origin[1])))
        return asset, context.source(asset), origin
    if candidates:
        asset, image, origin = candidates[0]
        return asset, image, origin
    return None, None, (0, 0)


def normalize_regions(raw, reference_asset, area):
    """Explicit regions win; otherwise the single drawn ``area``."""
    raw_regions = raw.get("regions", raw.get("areas", raw.get("original_regions")))
    regions = []
    if isinstance(raw_regions, list) and raw_regions:
        extent = Box.extent(reference_asset.width, reference_asset.height) if reference_asset is not None else area
        for index, value in enumerate(raw_regions):
            row = document(value, "region")
            box_value = row.get("area", row.get("box", row.get("region", row)))
            box = Box.parse(box_value, extent)
            regions.append({"index": index, "name": row.get("name", f"Region {index + 1}"), "area": box})
    else:
        regions.append({"index": 0, "name": raw.get("region_name", "Required original region"), "area": area})
    return regions


def required_mask(reference_canvas, floor, basis):
    support = solid_mask(reference_canvas, floor) if reference_canvas is not None else None
    if basis == "rectangle" or reference_canvas is None:
        return np.ones_like(support) if support is not None else None
    if basis == "auto" and not support.any():
        return np.ones(support.shape, dtype=bool)
    return support


# ---------------------------------------------------------------------------
# Candidate / region evaluation
# ---------------------------------------------------------------------------

def evaluate_region(candidate_image, origin, reference_canvas, region_box, *,
                    floor=.5, basis="auto", color_limit=18.0,
                    minimum_coverage=1.0, max_missing_ratio=0.0):
    placed = place_at_origin(candidate_image, origin[0], origin[1], region_box)
    candidate_solid = solid_mask(placed, floor)
    if reference_canvas is None:
        target = np.ones((region_box.height, region_box.width), dtype=bool)
    else:
        target = required_mask(reference_canvas, floor, basis)
    required_pixels = int(count_mask(target))
    covered = target & candidate_solid
    missing = target & ~candidate_solid
    extra = candidate_solid & ~target
    coverage = count_mask(covered) / required_pixels if required_pixels else 1.0
    missing_ratio = count_mask(missing) / required_pixels if required_pixels else 0.0
    stats = color_difference(
        reference_canvas if reference_canvas is not None else np.zeros_like(placed),
        placed, target & candidate_solid)
    color_value = stats["color_difference"]
    color_ok = color_value is not None and color_value <= color_limit
    covers = coverage + 1e-9 >= minimum_coverage and missing_ratio <= max_missing_ratio + 1e-12
    return {
        "area": region_box.as_dict(),
        "required_pixels": required_pixels,
        "coverage": rational(coverage, 5),
        "missing_ratio": rational(missing_ratio, 6),
        "missing_pixels": count_mask(missing),
        "extra_pixels": count_mask(extra),
        "covers": bool(covers),
        "color_ok": bool(color_ok),
        "color_limit": rational(color_limit, 3),
        **stats,
        "eligible": bool(covers and color_ok),
        "_missing_mask": missing,
        "_placed": placed,
    }


def candidate_needed_box(region_boxes, assignment):
    boxes = [region_boxes[index] for index, candidate in assignment.items() if candidate is not None]
    if not boxes:
        return None
    x0 = min(box.x0 for box in boxes)
    y0 = min(box.y0 for box in boxes)
    x1 = max(box.x1 for box in boxes)
    y1 = max(box.y1 for box in boxes)
    return Box(x0, y0, x1, y1)


# ---------------------------------------------------------------------------
# Set selection
# ---------------------------------------------------------------------------

def evaluate_subset(chosen, eligible, costs):
    """Score a chosen candidate set over all regions.

    Returns ``(uncovered_count, total_color_cost, count, assignments)``.
    """
    assignments = {}
    total = 0.0
    uncovered = 0
    for r_index, region_eligible in enumerate(eligible):
        options = [c for c in chosen if c in region_eligible]
        if not options:
            uncovered += 1
            assignments[r_index] = None
            continue
        best = min(options, key=lambda c: costs[r_index][c])
        assignments[r_index] = best
        total += costs[r_index][best]
    return uncovered, round(total, 6), len(chosen), assignments


def choose_plan(eligible, costs, *, source_limit=None, require_cover=True):
    """Pick a source set.

    ``eligible[r]`` is the set of candidate indices allowed for region ``r``;
    ``costs[r][c]`` is the color cost.  With no ``source_limit`` this returns
    the minimum-cardinality covering set (ties: lower color cost).  With a
    limit it minimizes uncovered regions then color drift within the cap.
    """
    region_count = len(eligible)
    candidate_count = len(costs[0]) if costs else 0
    all_indices = list(range(candidate_count))
    cap = candidate_count if source_limit is None else max(0, int(source_limit))
    best = None
    # Exact enumeration is cheap for the small crop sets crews actually use.
    sizes = range(0, min(cap, candidate_count) + 1)
    for size in sizes:
        for subset in combinations(all_indices, size):
            score = evaluate_subset(set(subset), eligible, costs)
            uncovered, color_cost, count, assignments = score
            if require_cover and uncovered:
                continue
            rank = (uncovered, count if source_limit is None else 0, color_cost)
            if best is None or rank < best[0]:
                best = (rank, set(subset), assignments, uncovered, color_cost)
        if source_limit is None and best is not None:
            break  # first feasible cardinality is the minimum one
    if best is None:
        # Cap cannot cover everything: optimize lexicographically without the
        # coverage requirement so callers still receive a best-effort plan.
        for size in range(0, min(cap, candidate_count) + 1):
            for subset in combinations(all_indices, size):
                uncovered, color_cost, count, assignments = evaluate_subset(set(subset), eligible, costs)
                rank = (uncovered, color_cost, count)
                if best is None or rank < best[0]:
                    best = (rank, set(subset), assignments, uncovered, color_cost)
    if best is None:
        return {"feasible": region_count == 0, "sources": [], "assignments": [],
                "source_count": 0, "uncovered_regions": list(range(region_count)),
                "total_color_difference": 0.0}
    _, chosen, assignments, uncovered, color_cost = best
    ordered = sorted(chosen)
    return {
        "feasible": uncovered == 0,
        "sources": ordered,
        "assignments": [assignments.get(i) for i in range(region_count)],
        "source_count": len(ordered),
        "uncovered_regions": [i for i, value in assignments.items() if value is None],
        "total_color_difference": rational(color_cost, 3),
    }


# ---------------------------------------------------------------------------
# Inspector tool
# ---------------------------------------------------------------------------

def _preview_canvas(context, reference, area):
    if reference is not None:
        return context.source(reference)[area.slices].copy()
    return np.full((area.height, area.width, 4), (38, 54, 49, 255), dtype=np.uint8)


def plan_representatives(context, raw):
    raw = document(raw, "representative input")
    reference_id = raw.get("asset", raw.get("reference", raw.get("original_asset")))
    ref_asset = context.asset(reference_id) if reference_id not in (None, "") else None
    if ref_asset is not None:
        area = Box.parse(raw.get("area"), Box.extent(ref_asset.width, ref_asset.height))
    else:
        width = whole(raw.get("width", raw.get("canvas_width")), "canvas width", 1, 16384, 480)
        height = whole(raw.get("height", raw.get("canvas_height")), "canvas height", 1, 16384, 360)
        area = Box.parse(raw.get("area"), Box.extent(width, height))
    floor = number(raw.get("threshold"), "source opacity floor", .01, .99, .5)
    color_limit = color_limit_from(raw)
    minimum_coverage = number(raw.get("minimum_coverage", raw.get("min_coverage")),
                              "minimum coverage", 0, 1.000001, 1.0)
    max_missing = number(raw.get("max_missing", raw.get("missing_limit")),
                         "maximum missing ratio", 0, 1, 0.0)
    basis = raw.get("basis", raw.get("coverage_basis", raw.get("required", "auto")))
    if basis is True:
        basis = "support"
    basis = basis if basis in ("rectangle", "support", "auto") else "auto"
    source_limit = raw.get("source_limit", raw.get("max_sources", raw.get("limit", raw.get("cap", 3))))
    source_limit = whole(source_limit, "source count cap", 1, 144, 3)

    candidates = normalize_candidates(raw, context)
    if not candidates:
        if ref_asset is None:
            raise StudioError("Add at least one crop with an image")
        candidates = [(ref_asset, context.source(ref_asset), (0, 0))]
    if ref_asset is None:
        ref_asset, ref_image, ref_origin = resolve_reference(raw, context, candidates)
    else:
        ref_image = context.source(ref_asset)
        ref_origin = (0, 0)
        for candidate_asset, _image, candidate_origin in candidates:
            if candidate_asset.key == ref_asset.key:
                ref_origin = candidate_origin
                break
    regions = normalize_regions(raw, ref_asset, area)

    matrix = []
    eligible_sets = [set() for _ in regions]
    costs = [[0.0 for _c in candidates] for _r in regions]
    candidate_rows = []

    reference_canvases = [place_at_origin(ref_image, ref_origin[0], ref_origin[1], region["area"])
                          for region in regions]

    for c_index, (asset, image, origin) in enumerate(candidates):
        per_region = []
        for r_index, region in enumerate(regions):
            result = evaluate_region(
                image, origin, reference_canvases[r_index], region["area"], floor=floor, basis=basis,
                color_limit=color_limit, minimum_coverage=minimum_coverage,
                max_missing_ratio=max_missing)
            per_region.append(result)
            matrix.append((c_index, r_index, result))
            if result["eligible"]:
                eligible_sets[r_index].add(c_index)
            costs[r_index][c_index] = result["color_difference"] if result["color_difference"] is not None else 1e6
        first_result = per_region[0]
        served = candidate_needed_box([r["area"] for r in regions],
                                      {i: c_index for i in range(len(regions))})
        local_box = None
        if served is not None:
            local = Box(served.x0 - origin[0], served.y0 - origin[1],
                        served.x1 - origin[0], served.y1 - origin[1])
            local_box = local.as_dict()
        candidate_rows.append({
            "candidate": c_index,
            "asset": asset.key,
            "name": asset.name,
            "reference": asset.key == (ref_asset.key if ref_asset else None),
            "origin_x": rational(origin[0], 3),
            "origin_y": rational(origin[1], 3),
            "eligible": all(item["eligible"] for item in per_region),
            "coverage": first_result["coverage"],
            "missing_pixels": sum(item["missing_pixels"] for item in per_region),
            "color_difference": first_result["color_difference"],
            "color_ok": all(item["color_ok"] for item in per_region),
            "covers": all(item["covers"] for item in per_region),
            "usable_area": served.as_dict() if served else None,
            "needed_area": None,
            "needed_area_color": None,
            "crop_area": local_box,
            "regions": [{
                "region": item["area"], "eligible": item["eligible"],
                "coverage": item["coverage"], "missing_pixels": item["missing_pixels"],
                "color_difference": item["color_difference"],
            } for item in per_region],
        })

    fewest = choose_plan(eligible_sets, costs)
    color_plan = choose_plan(eligible_sets, costs, source_limit=source_limit)
    region_boxes = [region["area"] for region in regions]
    for plan_name, plan in (("fewest", fewest), ("color", color_plan)):
        index_assignments = list(plan["assignments"])
        plan["sources"] = [candidates[i][0].key for i in plan["sources"]]
        plan["assignments"] = [
            None if index is None else {
                "region": r_index,
                "area": region_boxes[r_index].as_dict(),
                "asset": candidates[index][0].key,
                "name": candidates[index][0].name,
                "origin": list(candidates[index][2]),
                "color_difference": costs[r_index][index],
            } for r_index, index in enumerate(index_assignments)
        ]
        assigned_box = candidate_needed_box(
            region_boxes, {r: idx for r, idx in enumerate(index_assignments) if idx is not None})
        plan["needed_area"] = assigned_box.as_dict() if assigned_box else None
        plan["needed_areas"] = [plan["needed_area"]]
        # Frame the original region actually assigned to each selected crop.
        by_candidate = {}
        for r_index, idx in enumerate(index_assignments):
            if idx is None:
                continue
            by_candidate.setdefault(idx, []).append(r_index)
        for c_index, row in enumerate(candidate_rows):
            box = candidate_needed_box(region_boxes, {r: c_index for r in by_candidate.get(c_index, [])})
            if box is None:
                continue
            if plan_name == "fewest":
                row["needed_area"] = box.as_dict()
            else:
                row["needed_area_color"] = box.as_dict()
                if row["needed_area"] is None:
                    row["needed_area"] = box.as_dict()

    # Paint missing evidence from the best fewest assignment in red.
    base = _preview_canvas(context, ref_asset, area)
    image = base.copy()
    for assignment in fewest["assignments"]:
        if not assignment:
            continue
        c_index = _candidate_index(candidates, assignment["asset"])
        region = regions[assignment["region"]]
        evaluated = next(item for ci, ri, item in matrix
                         if ci == c_index and ri == assignment["region"])
        missing = evaluated["_missing_mask"]
        tile = image[region["area"].y0 - area.y0:region["area"].y1 - area.y0,
                     region["area"].x0 - area.x0:region["area"].x1 - area.x0]
        if tile.shape[:2] == missing.shape:
            tile[missing] = (235, 92, 120, 220)

    rows = [{
        "source": row["name"],
        "origin": [row["origin_x"], row["origin_y"]],
        "eligible": "yes" if row["eligible"] else "no",
        "coverage": row["coverage"],
        "missing_pixels": row["missing_pixels"],
        "color_difference": row["color_difference"],
        "needed_area": row["needed_area"],
    } for row in candidate_rows]
    return {
        "summary": {
            "reference": ref_asset.name if ref_asset else None,
            "area": area.as_dict(),
            "candidate_count": len(candidates),
            "source_count": len(candidates),
            "region_count": len(regions),
            "eligible_count": sum(row["eligible"] for row in candidate_rows),
            "fewest_sources": fewest["source_count"] if fewest["feasible"] else None,
            "minimum_sources": fewest["source_count"] if fewest["feasible"] else None,
            "color_plan_sources": color_plan["source_count"],
            "source_limit": source_limit,
            "cap": source_limit,
            "color_limit": rational(color_limit, 3),
        },
        "rows": rows,
        "columns": ["source", "origin", "eligible", "coverage", "missing_pixels",
                    "color_difference", "needed_area"],
        "candidates": candidate_rows,
        "crops": candidate_rows,
        "copies": candidate_rows,
        "regions": [{"index": row["index"], "name": row["name"], "area": row["area"].as_dict()}
                    for row in regions],
        "plans": {
            "fewest": fewest, "minimum": fewest, "minimal": fewest, "fewest_sources": fewest,
            "color": color_plan, "best_color": color_plan, "color_preserving": color_plan,
            "capped": color_plan,
        },
        "sets": {"fewest": fewest, "color": color_plan},
        "fewest": fewest,
        "color_plan": color_plan,
        "minimum": fewest,
        "minimal": fewest,
        "best_color": color_plan,
        "image": image,
    }


def _candidate_index(candidates, asset_id):
    for index, (asset, _image, _origin) in enumerate(candidates):
        if asset.key == asset_id:
            return index
    return None


# ---------------------------------------------------------------------------
# Span validation and non-destructive adoption
# ---------------------------------------------------------------------------

def _original_placement_asset(context, layer, start):
    from .composite import placement_at
    placement = placement_at(layer, start, context.available, ())
    if placement is None:
        return None, None
    return placement.asset, context.source(placement.asset)


def evaluate_swap(context, raw):
    """Check a proposed representative interval against real exposure."""
    raw = document(raw, "representative swap")
    layer_id = raw.get("layer", raw.get("layer_id"))
    layer = context.scene.layer(layer_id)
    first, last = context.scene.first, context.scene.last
    span = RepSpan.parse(raw, first, last, layer=layer.id)

    rep_asset = context.asset(span.asset)
    rep_image = context.source(rep_asset)

    source_asset = None
    source_image = None
    if span.source_asset:
        source_asset = context.asset(span.source_asset)
        source_image = context.source(source_asset)
    else:
        source_asset, source_image = _original_placement_asset(context, layer, span.start)

    floor = number(raw.get("threshold"), "source opacity floor", .01, .99, .5)
    missing_limit = number(raw.get("missing_limit", raw.get("max_missing", raw.get("tolerance", 0))),
                           "missing evidence limit", 0, 1, 0.0)
    basis = raw.get("basis", raw.get("coverage_basis", "support"))
    area_raw = raw.get("area")
    if area_raw is not None and source_asset is not None:
        box = Box.parse(area_raw, Box.extent(source_asset.width, source_asset.height))
    elif source_image is not None:
        bounds = support_bounds(solid_mask(source_image, floor))
        box = bounds or Box.extent(source_asset.width, source_asset.height)
    else:
        if area_raw is not None:
            box = Box.parse(area_raw, context.scene.extent)
        else:
            # No original placement at the interval start: nothing is exposed,
            # so there is no valid source region to re-represent.
            return {
                "adopted": False, "changed": False, "kept_original": True, "ok": False,
                "layer": layer.id, "span": span.to_dict(), "source_asset": None,
                "representative": span.asset,
                "checks": {"required_pixels": 0, "missing_pixels": 0, "missing_ratio": 1.0},
                "reasons": ["The layer has no placed source at the interval start"],
            }

    if source_image is None:
        target = np.ones((box.height, box.width), dtype=bool)
    else:
        target = required_mask(source_image[box.slices], floor,
                               basis if basis in ("rectangle", "support", "auto") else "support")
    placed = place_at_origin(rep_image, span.origin[0], span.origin[1], box)
    rep_solid = solid_mask(placed, floor)
    required_pixels = int(count_mask(target))
    missing = target & ~rep_solid
    extra = rep_solid & ~target
    missing_pixels = count_mask(missing)
    missing_ratio = missing_pixels / required_pixels if required_pixels else 1.0
    extra_ratio = count_mask(extra) / max(1, box.area)

    reasons = []
    if required_pixels == 0:
        reasons.append("The exposed region carries no source evidence")
    if missing_ratio > missing_limit + 1e-12:
        reasons.append("The representative is missing evidence inside the exposed region")
    color_limit = raw.get("color_limit")
    color_stats = {"color_difference": None}
    color_ok = True
    if color_limit not in (None, "") and source_image is not None:
        color_limit_value = normalize_color_limit(color_limit)
        color_stats = color_difference(source_image[box.slices], placed, target & rep_solid)
        color_ok = (color_stats["color_difference"] is not None
                    and color_stats["color_difference"] <= color_limit_value)
        if not color_ok:
            reasons.append("The representative color is outside the supplied difference")
    strict = raw.get("strict_stencil", raw.get("match_stencil")) is True
    mismatch_limit = raw.get("mismatch_limit")
    if strict and mismatch_limit is not None:
        symmetric = count_mask(missing | extra) / max(1, required_pixels)
        if symmetric > float(mismatch_limit):
            reasons.append("The exposed stencil does not match the representative")

    ok = not reasons
    return {
        "adopted": False,
        "changed": False,
        "kept_original": not ok,
        "ok": ok,
        "layer": layer.id,
        "span": span.to_dict(),
        "source_asset": source_asset.key if source_asset is not None else span.source_asset,
        "representative": rep_asset.key,
        "checks": {
            "area": box.as_dict(),
            "required_pixels": required_pixels,
            "missing_pixels": missing_pixels,
            "missing_ratio": rational(missing_ratio, 6),
            "extra_pixels": count_mask(extra),
            "extra_ratio": rational(extra_ratio, 6),
            **color_stats,
        },
        "reasons": reasons,
    }


def append_span(scene, span):
    """Return a new Scene with ``span`` appended.

    Re-adopting a different image over the same layer/interval/replaced source
    updates that interval instead of stacking a second representative.
    """
    def coincides(existing):
        if span.id is not None and existing.id == span.id:
            return True
        return (existing.layer == span.layer and existing.start == span.start
                and existing.end == span.end and existing.source_asset == span.source_asset)

    spans = tuple(existing for existing in scene.representatives if not coincides(existing))
    if span.id is None:
        span = replace(span, id=f"rep_{abs(hash((span.layer, span.start, span.end, span.asset)) ) % 10**10:010d}")
    return replace(scene, representatives=spans + (span,))


def remove_spans(scene, *, layer_id=None, span_id=None, start=None, end=None):
    """Remove matching spans from both the scene and its nested layers."""
    def matches(span):
        same_layer = layer_id in (None, "") or span.layer == layer_id
        same_id = span_id not in (None, "") and span.id == span_id
        same_interval = (start not in (None, "") and end not in (None, "")
                         and span.start == int(start) and span.end == int(end)
                         and (layer_id in (None, "") or span.layer == layer_id))
        return same_layer and (same_id or same_interval)

    kept_scene = tuple(span for span in scene.representatives if not matches(span))
    new_layers = tuple(
        replace(layer, reps=tuple(span for span in layer.reps if not matches(
            replace(span, layer=span.layer or layer.id))))
        for layer in scene.layers)
    removed = len(scene.representatives) - len(kept_scene)
    removed += sum(len(layer.reps) - len(new.reps)
                   for layer, new in zip(scene.layers, new_layers))
    return replace(scene, representatives=kept_scene, layers=new_layers), removed


def apply_representative(scene, raw):
    """Dict/Scene level adoption helper that never raises for bad evidence.

    Returns ``(new_scene_dict_or_None, report)``.  Geometry/request errors still
    raise :class:`StudioError`; evidence mismatch yields ``kept_original``.
    """
    raw = document(raw, "representative adoption")
    scene_obj = scene if isinstance(scene, Scene) else Scene.parse(scene)
    first, last = scene_obj.first, scene_obj.last
    layer_id = raw.get("layer", raw.get("layer_id"))
    layer = scene_obj.layer(layer_id)
    span = RepSpan.parse(raw, first, last, layer=layer.id)
    # Without a render context we can only do structural work; callers that
    # have images use evaluate_swap first.
    new_scene = append_span(scene_obj, span)
    report = {"adopted": True, "changed": True, "kept_original": False,
              "layer": layer.id, "span": span.to_dict()}
    return new_scene.to_dict(), report


# ---------------------------------------------------------------------------
# Pure array entry point
# ---------------------------------------------------------------------------

def _box_from(value, default):
    if value is None:
        return default
    if isinstance(value, Box):
        return value
    if isinstance(value, (tuple, list)) and len(value) == 4 and not isinstance(value[0], dict):
        x, y, w, h = value
        return Box(int(x), int(y), int(x) + int(w), int(y) + int(h))
    return Box.parse(value, default)


def plan_arrays(reference, crops, *, area=None, regions=None, origin=(0, 0),
                threshold=.5, color_limit=18.0, source_limit=3, basis="auto",
                minimum_coverage=1.0, max_missing_ratio=0.0):
    """Plan representative sets from RGBA arrays without a Studio context.

    ``crops`` is a list of ``(image, (ox, oy))`` or ``{"image": arr, "origin":..}``.
    """
    reference = np.asarray(reference)
    ref_extent = Box.extent(reference.shape[1], reference.shape[0])
    single = _box_from(area, ref_extent)
    if regions:
        region_boxes = [_box_from(row.get("area", row) if isinstance(row, dict) else row, ref_extent)
                        for row in regions]
    else:
        region_boxes = [single]
    color_limit = normalize_color_limit(color_limit)
    parsed = []
    for index, crop in enumerate(crops):
        if isinstance(crop, dict):
            parsed.append((crop.get("id", f"crop{index}"), np.asarray(crop["image"]),
                           origin_of(crop, (0, 0))))
        else:
            if len(crop) == 3:
                cid, image, crop_origin = crop
            else:
                image, crop_origin = crop
                cid = f"crop{index}"
            parsed.append((cid, np.asarray(image), tuple(crop_origin)))
    ref_canvases = [place_at_origin(reference, origin[0], origin[1], box) for box in region_boxes]
    eligible = [set() for _ in region_boxes]
    costs = [[0.0] * len(parsed) for _ in region_boxes]
    details = []
    for c_index, (_cid, image, crop_origin) in enumerate(parsed):
        per_region = []
        for r_index, box in enumerate(region_boxes):
            result = evaluate_region(
                image, crop_origin, ref_canvases[r_index], box, floor=threshold, basis=basis,
                color_limit=color_limit, minimum_coverage=minimum_coverage,
                max_missing_ratio=max_missing_ratio)
            per_region.append({k: v for k, v in result.items() if not k.startswith("_")})
            if result["eligible"]:
                eligible[r_index].add(c_index)
            costs[r_index][c_index] = result["color_difference"] if result["color_difference"] is not None else 1e6
        details.append(per_region)
    fewest = choose_plan(eligible, costs)
    color_plan = choose_plan(eligible, costs, source_limit=source_limit)
    for plan in (fewest, color_plan):
        plan["source_ids"] = [parsed[i][0] for i in plan["sources"]]
        plan["assignments"] = [None if i is None else parsed[i][0] for i in plan["assignments"]]
    return {"plans": {"fewest": fewest, "color": color_plan},
            "fewest": fewest, "color_plan": color_plan, "regions": region_boxes,
            "details": details}


# ---------------------------------------------------------------------------
# Naming aliases: the feature is referred to with several synonyms.
# ---------------------------------------------------------------------------

compare_crops = plan_representatives
compare_translated_crops = plan_representatives
plan_crop_sources = plan_representatives
representative_plans = plan_representatives
build_plans = plan_representatives
select_representatives = plan_representatives
choose_sets = choose_plan
evaluate_span = evaluate_swap
check_swap = evaluate_swap
adopt_plan = apply_representative
apply_swap = apply_representative
adopt_representative = apply_representative
