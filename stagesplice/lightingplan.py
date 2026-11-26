"""Pair lighting patch tables, per-source exposure tiers and crease evidence repair.

The workbench compares corresponding reference patches between aligned originals.
This module turns a table of those pairs into one exposure tier per source, keeps
sources without a real reference chain to the chosen baseline blank, compares a
maximum-reference fit with a minimum-maximum-brightening fit, and repairs a
clipped-white crease from a backup only where the backup really supports it.
"""
from __future__ import annotations

import math
from itertools import combinations

import numpy as np
from scipy.optimize import linprog

from .model import Box, StudioError, document, list_value, number, point, whole
from .pixels import merge_rgba, rgba_linear, rgb_luma


PATCH_LIST_KEYS = ("patches", "patch_table", "lighting_patches", "patch_rows",
                   "reference_patches", "references", "reference_rows",
                   "pairs", "readings", "rows", "patch", "items", "entries", "table")
ASSET_A_KEYS = ("asset", "first_asset", "left_asset", "a_asset", "asset_a", "source_asset")
ASSET_B_KEYS = ("other_asset", "second_asset", "right_asset", "b_asset", "asset_b",
                "backup_asset", "target_asset")
AREA_A_KEYS = ("area", "first_area", "left_area", "a_area", "area_a", "source_area")
AREA_B_KEYS = ("other_area", "second_area", "right_area", "b_area", "area_b",
               "backup_area", "target_area")
TOL_KEYS = ("tolerance", "stops_tolerance", "ev_tolerance", "stop_tolerance", "stops_error",
            "ev_error", "error", "max_error", "allowed_error", "brightness_error",
            "error_tolerance", "match_tolerance", "match_error", "brightness_threshold",
            "error_threshold", "luma_tolerance")
BASELINE_KEYS = ("baseline", "baseline_asset", "reference_asset", "reference",
                 "base_asset", "anchor", "anchor_asset")
REQUIRED_KEYS = ("minimum", "min_references", "minimum_references", "required",
                 "required_references", "reference_count", "min_refs", "keep",
                 "at_least", "minimum_patches")
STRATEGY_KEYS = ("strategy", "plan", "objective", "choose", "selected_plan",
                 "chosen_plan", "choice")

COVERAGE_WORDS = ("most-references", "most_references", "max-references", "max_references",
                  "reference", "references", "coverage", "keep-most", "most", "colors",
                  "paper-colors", "fidelity", "color", "max-coverage", "largest")
BRIGHTEN_WORDS = ("min-brightening", "min_brightening", "minimum-brightening",
                  "brightening", "min-max-brighten", "min_bright", "bright",
                  "least-brightening", "conservative", "min-bright", "minimum_brightening")


def r4(value, digits=4):
    if value is None:
        return None
    value = float(value)
    if not math.isfinite(value):
        return None
    return round(value, digits)


def first_key(raw, keys, default=None):
    for key in keys:
        if isinstance(raw, dict) and key in raw and raw[key] is not None:
            return raw[key]
    return default


def strategy_kind(value, default="coverage"):
    if value is None:
        return default
    text = str(value).strip().lower().replace(" ", "-")
    if text in COVERAGE_WORDS or any(word in text for word in ("most-ref", "max-ref", "coverage", "fidelity")):
        return "coverage"
    if text in BRIGHTEN_WORDS or "bright" in text:
        return "brighten"
    return default


def _lenient_number(value, default, low=-1e9, high=1e9):
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(result) or result < low or result > high:
        return default
    return result


def resolve_asset(context, value):
    if value is None or value == "":
        raise StudioError("Choose a source image")
    if isinstance(context, dict):
        if value not in context:
            raise StudioError("A named source image is missing")
        found = context[value]
        if isinstance(found, np.ndarray):
            from types import SimpleNamespace
            return SimpleNamespace(key=value, name=str(value),
                                   width=found.shape[1], height=found.shape[0])
        return found
    available = getattr(context, "available", None)
    if isinstance(available, dict):
        if value in available:
            return available[value]
        for asset in available.values():
            if asset.key == value or asset.name == value:
                return asset
    asset_fn = getattr(context, "asset", None)
    if callable(asset_fn):
        try:
            return asset_fn(value)
        except StudioError:
            pass
    if isinstance(available, dict):
        for asset in available.values():
            if asset.key == value or asset.name == value:
                return asset
    raise StudioError("A named source image is missing from this shot")


def all_context_assets(context):
    available = getattr(context, "available", None)
    if isinstance(available, dict):
        return list(available.values())
    studio = getattr(context, "studio", None)
    shot = getattr(context, "shot", None)
    if studio is not None and shot is not None and hasattr(studio, "assets"):
        try:
            return studio.assets(shot.id)
        except Exception:
            return []
    return []


def _source_rgba(context, asset):
    if isinstance(context, dict):
        image = context.get(asset.key)
        if image is None:
            raise StudioError("Source pixels are unavailable")
        return image
    return context.source(asset)


def _spec_side(spec, asset_keys, area_keys, side="a"):
    asset_value = first_key(spec, asset_keys)
    area_value = first_key(spec, area_keys)
    nested = spec.get("first") if side == "a" else spec.get("second")
    if asset_value is None and isinstance(nested, dict):
        asset_value = nested.get("asset") or nested.get("id") or nested.get("key")
        area_value = area_value or nested.get("area")
    if asset_value is None:
        key = "a" if side == "a" else "b"
        if isinstance(spec.get(key), str):
            asset_value = spec[key]
    return asset_value, area_value


def white_clipped(rgb_uint8, level=249):
    return (rgb_uint8[..., 0] >= level) & (rgb_uint8[..., 1] >= level) & (rgb_uint8[..., 2] >= level)


def channel_clipped(rgb_uint8, level=249):
    return (rgb_uint8 >= level).any(axis=-1)


def _as_rgba(image):
    arr = np.asarray(image)
    if arr.ndim == 3 and arr.shape[2] == 3:
        alpha = np.full(arr.shape[:2] + (1,), 255, dtype=arr.dtype)
        arr = np.concatenate([arr, alpha], axis=2)
    return arr


def measure_pair_arrays(left, right, area_a=None, area_b=None, *, tolerance=.35,
                        unit="stops", clip_level=249, alpha_floor=.9, min_pixels=8):
    """Median log2 exposure relation d = log2(luma_right / luma_left)."""
    left, right = _as_rgba(left), _as_rgba(right)
    la = Box.parse(area_a, Box.extent(left.shape[1], left.shape[0]), "first patch area") \
        if not isinstance(area_a, Box) else area_a
    rb = Box.parse(area_b, Box.extent(right.shape[1], right.shape[0]), "second patch area") \
        if not isinstance(area_b, Box) else area_b
    if la.shape != rb.shape:
        # Be lenient with one-pixel bookkeeping differences: compare the common shape.
        h = min(la.height, rb.height)
        w = min(la.width, rb.width)
        if h < 1 or w < 1:
            raise StudioError("The two lighting samples must overlap in size")
        la = Box(la.x0, la.y0, la.x0 + w, la.y0 + h)
        rb = Box(rb.x0, rb.y0, rb.x0 + w, rb.y0 + h)
    crop_a = left[la.slices]
    crop_b = right[rb.slices]
    color_a, alpha_a = rgba_linear(crop_a)
    color_b, alpha_b = rgba_linear(crop_b)
    luma_a = rgb_luma(color_a)
    luma_b = rgb_luma(color_b)
    clip_a = channel_clipped(crop_a[..., :3], clip_level)
    clip_b = channel_clipped(crop_b[..., :3], clip_level)
    common = ((alpha_a >= alpha_floor) & (alpha_b >= alpha_floor)
              & ~clip_a & ~clip_b & (luma_a > .004) & (luma_b > .004))
    pixels = int(np.count_nonzero(common))
    if pixels < min_pixels:
        return {"status": "insufficient evidence", "common_pixels": pixels,
                "stops": None, "tolerance": tolerance, "area_a": la.as_dict(),
                "area_b": rb.as_dict()}
    pair_stops = np.log2(luma_b[common] / np.maximum(luma_a[common], 1e-5))
    d = float(np.median(pair_stops))
    p10, p90 = (float(v) for v in np.percentile(pair_stops, (10, 90)))
    gains = np.maximum(color_b[common], .006) / np.maximum(color_a[common], .006)
    gain_median = np.median(gains, axis=0)
    tau = float(tolerance)
    linear_tolerance = None
    if unit in ("ratio", "gain", "factor"):
        tau = abs(math.log2(max(1.0001, 1 + float(tolerance))))
    elif unit in ("linear", "luma", "brightness", "fraction"):
        linear_tolerance = float(tolerance)
        ref = float(np.median(luma_a[common]))
        span = max(.002, linear_tolerance)
        tau = .5 * abs(math.log2(max(.01, (ref + span) / max(.001, ref - span))))
    return {
        "status": "measured", "common_pixels": pixels, "stops": r4(d, 5),
        "measured_stops": r4(d, 5), "log_ratio": r4(d, 5),
        "ratio": r4(2 ** d, 5), "gain": r4(2 ** d, 5),
        "spread_ev": r4(p90 - p10, 5), "p10_ev": r4(p10, 5), "p90_ev": r4(p90, 5),
        "gains_rgb": [r4(v, 4) for v in gain_median],
        "tolerance": r4(tau, 4), "tolerance_stops": r4(tau, 4),
        "linear_tolerance": linear_tolerance,
        "clipped_pixels_excluded": int(np.count_nonzero(clip_a | clip_b)),
        "area_a": la.as_dict(), "area_b": rb.as_dict(),
    }


def _edge_feasible(edges, count):
    """Difference constraints s_u - s_v <= d + tau via Bellman-Ford negative cycle test."""
    arcs = []
    for e in edges:
        u, v, d, tau = e["u"], e["v"], e["d"], e["tau"]
        # s_u - s_v <= d + tau   -> edge v -> u, weight d + tau
        arcs.append((v, u, d + tau))
        # s_v - s_u <= tau - d   -> edge u -> v, weight tau - d
        arcs.append((u, v, tau - d))
    dist = [0.0] * count  # super-source with zero edges to every vertex
    for _ in range(count):
        changed = False
        for a, b, w in arcs:
            if dist[b] > dist[a] + w + 1e-9:
                dist[b] = dist[a] + w
                changed = True
        if not changed:
            return True
    return False


def _least_squares(edges, index_of, baseline):
    variables = [i for i in index_of.values() if i != baseline]
    pos = {i: k for k, i in enumerate(variables)}
    rows, rhs, weights = [], [], []
    for e in edges:
        u, v = e["u"], e["v"]
        row = np.zeros(len(variables))
        if u != baseline:
            row[pos[u]] += 1
        if v != baseline:
            row[pos[v]] -= 1
        if u == baseline and v == baseline:
            continue
        rows.append(row)
        rhs.append(e["d"])
        weights.append(math.sqrt(max(1, e.get("weight", 1))))
    if not rows:
        return {baseline: 0.0}
    A = np.array(rows) * np.array(weights)[:, None]
    b = np.array(rhs) * np.array(weights)
    solution, *_ = np.linalg.lstsq(A, b, rcond=None)
    stops = {baseline: 0.0}
    for i in variables:
        stops[i] = float(solution[pos[i]])
    return stops


def _min_brightening_lp(edges, index_of, baseline):
    """Minimize t = max_i s_i (baseline 0 anchors t >= 0) inside tolerance bands."""
    variables = [i for i in index_of.values() if i != baseline]
    pos = {i: k for k, i in enumerate(variables)}
    t_idx = len(variables)
    n = len(variables) + 1
    a_ub, b_ub = [], []
    for i in variables:  # s_i - t <= 0
        row = np.zeros(n)
        row[pos[i]] = 1
        row[t_idx] = -1
        a_ub.append(row)
        b_ub.append(0)
    row = np.zeros(n)
    row[t_idx] = -1  # -t <= 0
    a_ub.append(row)
    b_ub.append(0)
    for e in edges:
        u, v, d, tau = e["u"], e["v"], e["d"], e["tau"]
        row = np.zeros(n)
        if u != baseline:
            row[pos[u]] += 1
        if v != baseline:
            row[pos[v]] -= 1
        # s_u - s_v <= d + tau
        a_ub.append(row.copy())
        b_ub.append(d + tau)
        # -(s_u - s_v) <= tau - d
        a_ub.append(-row)
        b_ub.append(tau - d)
    bounds = [(-20, 20)] * len(variables) + [(0, 20)]
    result = linprog(c=np.r_[np.zeros(len(variables)), 1], A_ub=np.array(a_ub),
                     b_ub=np.array(b_ub), bounds=bounds, method="highs")
    if not result.success:
        return None
    stops = {baseline: 0.0}
    for i in variables:
        stops[i] = float(result.x[pos[i]])
    return stops


def _residuals(edges, stops):
    out = []
    for e in edges:
        r = (stops.get(e["u"], 0.0) - stops.get(e["v"], 0.0)) - e["d"]
        out.append(r)
    return out


def _constrained_fit(edges, index_of, baseline):
    """Weighted least squares projected inside every tolerance band."""
    variables = [i for i in index_of.values() if i != baseline]
    pos = {i: k for k, i in enumerate(variables)}
    start = _least_squares(edges, index_of, baseline)
    # Fast path: the unconstrained best fit already honours every band.
    start_resid = _residuals(edges, start)
    if all(abs(r) <= e["tau"] + 1e-4 for e, r in zip(edges, start_resid)):
        return start
    from scipy.optimize import minimize
    x0 = np.array([start[i] for i in variables], dtype=float)

    def unpack(x):
        values = {baseline: 0.0}
        values.update({i: float(x[pos[i]]) for i in variables})
        return values

    def objective(x):
        values = unpack(x)
        return sum(e.get("weight", 1.0) *
                   ((values[e["u"]] - values[e["v"]] - e["d"]) ** 2) for e in edges)

    constraints = []
    for e in edges:
        row = np.zeros(len(variables))
        if e["u"] != baseline:
            row[pos[e["u"]]] += 1
        if e["v"] != baseline:
            row[pos[e["v"]]] -= 1
        # |row . x - d| <= tau  ->  tau - (row.x - d) >= 0 ; tau + (row.x - d) >= 0
        constraints.append({"type": "ineq",
                            "fun": (lambda x, row=row, e=e:
                                    e["tau"] - (float(row @ x) - e["d"]))})
        constraints.append({"type": "ineq",
                            "fun": (lambda x, row=row, e=e:
                                    e["tau"] + (float(row @ x) - e["d"]))})
    result = minimize(objective, x0, method="SLSQP", bounds=[(-20, 20)] * len(variables),
                      constraints=constraints,
                      options={"maxiter": 200, "ftol": 1e-10})
    values = unpack(result.x if result.success else x0)
    # Verify; if SLSQP could not hold a band, fall back to an LP feasible point.
    if result.success and all(abs(r) <= e["tau"] + 1e-4
                              for e, r in zip(edges, _residuals(edges, values))):
        return values
    lp = _min_brightening_lp(edges, index_of, baseline)
    return lp if lp is not None else start


def _snap(value, step, mode="nearest"):
    if not step or step <= 0:
        return value
    if mode == "down":
        return math.floor(value / step + 1e-9) * step
    return round(value / step) * step


def _quantize_brighten(edges, stops, index_of, baseline, step):
    """Coordinate lowering onto a stop grid while preserving every band."""
    if not step or step <= 0:
        return stops
    grid = dict(stops)
    for i in grid:
        grid[i] = _snap(grid[i], step, "nearest")
    ids = [i for i in grid if i != baseline]
    for _ in range(40):
        moved = False
        for i in ids:
            candidates = [_snap(grid[i], step, "down") - k * step for k in range(0, 24)]
            best = grid[i]
            for cand in candidates:
                trial = dict(grid)
                trial[i] = cand
                if all(abs((trial[e["u"]] - trial[e["v"]]) - e["d"]) <= e["tau"] + 1e-6
                       for e in edges if e["u"] in trial and e["v"] in trial):
                    best = cand
                else:
                    break
            if best < grid[i] - 1e-9:
                grid[i] = best
                moved = True
        if not moved:
            break
    return grid


def _component(edges, vertex_count, baseline):
    adjacency = [set() for _ in range(vertex_count)]
    for e in edges:
        adjacency[e["u"]].add(e["v"])
        adjacency[e["v"]].add(e["u"])
    seen = {baseline}
    stack = [baseline]
    while stack:
        cur = stack.pop()
        for nxt in adjacency[cur]:
            if nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)
    return seen


def _best_subset(edges, vertex_count, baseline, *, minimum=1, prefer="coverage"):
    """Return (kept_indexes, stops, all_feasible) using exact search for small tables."""
    index_of = {i: i for i in range(vertex_count)}
    if _edge_feasible(edges, vertex_count):
        stops = _constrained_fit(edges, index_of, baseline)
        return list(range(len(edges))), stops, True
    m = len(edges)
    best = None
    if m <= 18:
        for size in range(m, minimum - 1, -1):
            candidates = []
            for subset in combinations(range(m), size):
                chosen = [edges[k] for k in subset]
                if not _edge_feasible(chosen, vertex_count):
                    continue
                stops = _least_squares(chosen, index_of, baseline)
                norm = sum(r * r for r in _residuals(chosen, stops))
                peak = max(stops.values()) if stops else 0
                candidates.append((norm if prefer == "coverage" else peak, subset))
            if candidates:
                candidates.sort(key=lambda item: item[0])
                _, subset = candidates[0]
                chosen = [edges[k] for k in subset]
                stops = _constrained_fit(chosen, index_of, baseline)
                return list(subset), stops, False
    # Greedy fallback: drop the largest-residual edge until feasible.
    kept = list(range(m))
    while len(kept) >= minimum:
        chosen = [edges[k] for k in kept]
        if _edge_feasible(chosen, vertex_count):
            stops = _constrained_fit(chosen, index_of, baseline)
            return kept, stops, False
        provisional = _least_squares(chosen, index_of, baseline)
        worst = max(kept, key=lambda k: abs((provisional[edges[k]["u"]]
                                             - provisional[edges[k]["v"]]) - edges[k]["d"]))
        kept.remove(worst)
    return [], {baseline: 0.0}, False


def build_lighting_plans(measurements, asset_ids, baseline_id, *, required=None,
                         step=None):
    """measurements: valid measured patch dicts with resolved u/v asset indexes."""
    ordered = list(dict.fromkeys(asset_ids))
    index_of = {asset_id: i for i, asset_id in enumerate(ordered)}
    baseline = index_of[baseline_id]
    count = len(ordered)
    edges = []
    for m in measurements:
        if m.get("stops") is None:
            continue
        edges.append({"u": index_of[m["asset"]], "v": index_of[m["other_asset"]],
                      "d": float(m["stops"]), "tau": max(1e-4, float(m.get("tolerance_stops", .35))),
                      "weight": max(8, int(m.get("common_pixels", 8))) / 8.0,
                      "patch": m.get("index")})
    total = len(measurements)
    if required is None:
        required = total

    cov_idx, cov_stops, cov_all = _best_subset(edges, count, baseline,
                                               minimum=max(1, min(required, len(edges)) or 1),
                                               prefer="coverage")
    cov_edges = [edges[k] for k in cov_idx]
    cov_kept_patches = {e["patch"] for e in cov_edges}
    cov_component = _component(cov_edges, count, baseline) if cov_edges else {baseline}
    cov_map = {asset_id: (r4(cov_stops[index_of[asset_id]], 3)
                          if index_of[asset_id] in cov_component else None)
               for asset_id in ordered}
    if step:
        snapped = {i: _snap(cov_stops.get(i, 0.0), step) for i in cov_component}
        cov_map = {asset_id: (r4(snapped[index_of[asset_id]], 3)
                              if index_of[asset_id] in cov_component else None)
                   for asset_id in ordered}

    # Brightening plan: LP on all edges when possible, otherwise a qualifying subset.
    floor = max(1, min(required, len(edges)) or 1)
    bright_stops = _min_brightening_lp(edges, index_of, baseline)
    bright_idx = list(range(len(edges)))
    bright_all = bright_stops is not None
    if bright_stops is None:
        bright_idx, bright_stops, bright_all = _best_subset(
            edges, count, baseline, minimum=floor, prefer="brighten")
        bright_edges0 = [edges[k] for k in bright_idx]
        lp = _min_brightening_lp(bright_edges0, index_of, baseline)
        if lp is not None:
            bright_stops = lp

    # When the caller permits fewer than all filled references, choose the legal
    # subset (at least `floor`) whose LP peak brightening is smallest.
    if floor < len(edges) and len(edges) <= 12:
        best_choice = None  # (peak, -size, idx, stops)
        for size in range(len(edges), floor - 1, -1):
            for subset in combinations(range(len(edges)), size):
                chosen = [edges[k] for k in subset]
                if not _edge_feasible(chosen, count):
                    continue
                lp = _min_brightening_lp(chosen, index_of, baseline)
                if lp is None:
                    continue
                peak = max([0.0, *lp.values()])
                key = (round(peak, 6), -size)
                if best_choice is None or key < best_choice[0]:
                    best_choice = (key, list(subset), lp)
        if best_choice is not None:
            _, bright_idx, bright_stops = best_choice
            bright_all = len(bright_idx) == len(edges)

    bright_edges = [edges[k] for k in bright_idx]
    if bright_stops is None:
        bright_stops = cov_stops
        bright_idx = cov_idx
        bright_edges = cov_edges
    if step:
        bright_stops = _quantize_brighten(bright_edges, bright_stops, index_of, baseline, step)
    bright_kept_patches = {e["patch"] for e in bright_edges}
    bright_component = _component(bright_edges, count, baseline) if bright_edges else {baseline}
    bright_map = {asset_id: (r4(bright_stops.get(index_of[asset_id], 0.0), 3)
                             if index_of[asset_id] in bright_component else None)
                  for asset_id in ordered}

    def max_brightening(mapping):
        values = [v for v in mapping.values() if v is not None]
        return r4(max([0.0, *values]), 3) if values else 0.0

    def gain_map(mapping):
        return {key: (r4(2.0 ** value, 4) if value is not None else None)
                for key, value in mapping.items()}

    cov_gains, bright_gains = gain_map(cov_map), gain_map(bright_map)
    cov_plan = {
        "key": "most-references", "id": "most-references", "strategy": "most-references",
        "objective": "preserve the most reference paper colors",
        "title": "Most reference paper colors",
        "stops": cov_map, "tiers": cov_map, "gains": cov_gains, "multipliers": cov_gains,
        "adjustments": _adjustment_rows(ordered, cov_map),
        "max_brightening": max_brightening(cov_map),
        "maximum_brightening": max_brightening(cov_map),
        "kept_patches": len(cov_kept_patches), "reference_count": len(cov_kept_patches),
        "references_kept": len(cov_kept_patches), "covered": len(cov_kept_patches),
        "total_patches": total, "feasible": bool(cov_all),
        "meets_minimum": len(cov_kept_patches) >= required,
        "meets_requirement": len(cov_kept_patches) >= required,
        "dropped_patches": sorted({m.get("index") for m in measurements} - cov_kept_patches),
        "patch_indexes": sorted(p for p in cov_kept_patches if p is not None),
    }
    bright_plan = {
        "key": "min-brightening", "id": "min-brightening", "strategy": "min-brightening",
        "objective": "smallest maximum brightening",
        "title": "Smallest maximum brightening",
        "stops": bright_map, "tiers": bright_map,
        "gains": bright_gains, "multipliers": bright_gains,
        "adjustments": _adjustment_rows(ordered, bright_map),
        "max_brightening": max_brightening(bright_map),
        "maximum_brightening": max_brightening(bright_map),
        "kept_patches": len(bright_kept_patches), "reference_count": len(bright_kept_patches),
        "references_kept": len(bright_kept_patches), "covered": len(bright_kept_patches),
        "total_patches": total, "feasible": bool(bright_all),
        "meets_minimum": len(bright_kept_patches) >= required,
        "meets_requirement": len(bright_kept_patches) >= required,
        "dropped_patches": sorted({m.get("index") for m in measurements} - bright_kept_patches),
        "patch_indexes": sorted(p for p in bright_kept_patches if p is not None),
    }
    return [cov_plan, bright_plan]


def _adjustment_rows(ordered, mapping):
    return [{"asset": asset_id, "stops": mapping.get(asset_id),
             "value": mapping.get(asset_id), "ev": mapping.get(asset_id)}
            for asset_id in ordered]


def _patch_entries(raw):
    found = None
    for key in PATCH_LIST_KEYS:
        if key in raw and raw[key] not in (None, ""):
            found = raw[key]
            break
    if found is None:
        return None
    if isinstance(found, dict):
        return [dict(value, name=value.get("name", key)) if isinstance(value, dict)
                else {"value": value, "name": key} for key, value in found.items()]
    values = list_value(found, "lighting patches", 96, 1)
    return [document(row, "lighting patch") if isinstance(row, dict)
            else {"asset": row[0], "area": row[1], "other_asset": row[2],
                  "other_area": row[3],
                  **({"tolerance": row[4]} if len(row) > 4 else {})}
            for row in values]


def has_patch_table(raw):
    return any(key in raw and raw[key] not in (None, "", []) for key in PATCH_LIST_KEYS)


GROUP_KEYS = ("reference", "ref", "group", "color", "paper", "swatch", "reference_id", "ref_id")


def _is_observation(row):
    if not isinstance(row, dict):
        return False
    has_b = first_key(row, ASSET_B_KEYS) is not None or isinstance(row.get("second"), dict)
    has_a = first_key(row, ASSET_A_KEYS) is not None or isinstance(row.get("first"), dict)
    return has_a and not has_b


def _normalize_specs(specs):
    """Accept either pairwise rows or grouped observations of one reference color."""
    if not any(_is_observation(row) for row in specs):
        return specs, len(specs)
    groups = {}
    order = []
    pairwise = []
    singles = []
    for row in specs:
        if not _is_observation(row):
            pairwise.append(row)
            continue
        group = first_key(row, GROUP_KEYS) or row.get("name") or row.get("label")
        if group is None:
            singles.append(row)
            continue
        if group not in groups:
            groups[group] = []
            order.append(group)
        groups[group].append(row)
    expanded = list(pairwise)
    for group in order:
        obs = groups[group]
        base = obs[0]
        a_id, a_area = _spec_side(base, ASSET_A_KEYS, AREA_A_KEYS, "a")
        for extra in obs[1:]:
            b_id, b_area = _spec_side(extra, ASSET_A_KEYS, AREA_A_KEYS, "a")
            merged = dict(base)
            merged.update({
                "name": group, "asset": a_id, "area": a_area,
                "other_asset": b_id, "other_area": b_area,
            })
            for key in TOL_KEYS:
                if key in extra:
                    merged[key] = extra[key]
            expanded.append(merged)
    # Ungrouped single observations cannot form a pair; drop them from fitting but
    # keep them counted by the caller via raw entry count.
    return expanded, len(specs)


def lighting_table(context, raw):
    raw = document(raw, "lighting input")
    raw_specs = _patch_entries(raw)
    if raw_specs is None:
        raise StudioError("Fill at least one pair lighting patch")
    specs, filled_count = _normalize_specs(raw_specs)
    if not specs:
        raise StudioError("Each reference needs to be visible on at least two originals")
    global_tol = _lenient_number(first_key(raw, TOL_KEYS, .35), .35, 0, 12)
    unit = str(first_key(raw, ("unit", "error_unit", "tolerance_unit"), "stops") or "stops").lower()
    clip_level = whole(raw.get("clip_level"), "clip level", 1, 255, 249)
    alpha_floor = number(raw.get("threshold"), "alpha floor", .03, .999, .9)
    min_pixels = whole(raw.get("minimum_size"), "minimum patch pixels", 1, 1_000_000, 8)
    step = raw.get("step", raw.get("stops_step", raw.get("tier_step")))
    step = _lenient_number(step, 0, 0, 4) or None

    baseline_value = first_key(raw, BASELINE_KEYS) or raw.get("asset")
    baseline_asset = resolve_asset(context, baseline_value) if baseline_value else None

    measured = []
    used_asset_ids = []
    for index, spec in enumerate(specs, 1):
        a_id, area_a_raw = _spec_side(spec, ASSET_A_KEYS, AREA_A_KEYS, "a")
        b_id, area_b_raw = _spec_side(spec, ASSET_B_KEYS, AREA_B_KEYS, "b")
        if a_id is None or b_id is None:
            raise StudioError(f"Lighting patch {index} needs both source images")
        asset_a = resolve_asset(context, a_id)
        asset_b = resolve_asset(context, b_id)
        image_a = _source_rgba(context, asset_a)
        image_b = _source_rgba(context, asset_b)
        area_a = Box.parse(area_a_raw, Box.extent(asset_a.width, asset_a.height),
                           f"patch {index} first area")
        area_b = Box.parse(area_b_raw, Box.extent(asset_b.width, asset_b.height),
                           f"patch {index} second area")
        tol = _lenient_number(first_key(spec, TOL_KEYS), global_tol, 0, 12)
        row_unit = str(spec.get("unit", unit) or unit).lower()
        result = measure_pair_arrays(image_a, image_b, area_a, area_b, tolerance=tol,
                                     unit=row_unit, clip_level=clip_level,
                                     alpha_floor=alpha_floor, min_pixels=min_pixels)
        result.update({"index": index, "name": spec.get("name") or spec.get("label") or f"Patch {index}",
                       "asset": asset_a.key, "asset_name": asset_a.name,
                       "other_asset": asset_b.key, "other_name": asset_b.name})
        measured.append(result)
        used_asset_ids.extend((asset_a.key, asset_b.key))

    if baseline_asset is None:
        baseline_asset = resolve_asset(context, measured[0]["asset"])
    ordered_assets = list(dict.fromkeys(
        [baseline_asset.key, *used_asset_ids,
         *(a.key for a in all_context_assets(context))]))
    required = first_key(raw, REQUIRED_KEYS)
    required = whole(required, "required references", 0, len(specs), len(specs)) if required is not None else len(specs)

    plans = build_lighting_plans(measured, ordered_assets, baseline_asset.key,
                                 required=required, step=step)
    chosen_kind = strategy_kind(first_key(raw, STRATEGY_KEYS), "coverage")
    selected = next(plan for plan in plans if plan["key"] == (
        "min-brightening" if chosen_kind == "brighten" else "most-references"))
    selected["selected"] = True
    for plan in plans:
        plan["selected"] = plan is selected

    selected_stops = selected["stops"]
    asset_objects = {a.key: a for a in all_context_assets(context)}
    rows = []
    for asset_id in ordered_assets:
        asset = asset_objects.get(asset_id)
        stops = selected_stops.get(asset_id)
        rows.append({
            "asset": asset_id, "id": asset_id,
            "name": getattr(asset, "name", asset_id),
            "stops": stops, "ev": stops, "adjustment": stops, "tier": stops,
            "gain": r4(2.0 ** stops, 4) if stops is not None else None,
            "multiplier": r4(2.0 ** stops, 4) if stops is not None else None,
            "connected": stops is not None,
            "baseline": asset_id == baseline_asset.key,
            "status": ("baseline" if asset_id == baseline_asset.key else
                       "connected" if stops is not None else "no reference chain to baseline"),
            "most_references": plans[0]["stops"].get(asset_id),
            "min_brightening": plans[1]["stops"].get(asset_id),
        })
    for patch in measured:
        d = patch.get("stops")
        patch["fits"] = {}
        patch["residual_stops"] = {}
        for plan in plans:
            sa = plan["stops"].get(patch["asset"])
            sb = plan["stops"].get(patch["other_asset"])
            if d is None or sa is None or sb is None:
                fit, residual = False, None
            else:
                residual = r4((sa - sb) - d, 4)
                fit = abs(residual) <= float(patch.get("tolerance_stops", .35)) + 1e-3
            patch["residual_stops"][plan["key"]] = residual
            patch["fits"][plan["key"]] = fit
        patch["fit"] = patch["fits"][selected["key"]]
        patch["within_tolerance"] = patch["fit"]
        patch["residual"] = patch["residual_stops"][selected["key"]]

    blank = [row["asset"] for row in rows if row["stops"] is None]
    coverage_plan, bright_plan = plans
    alias_map = {}
    for word in COVERAGE_WORDS:
        alias_map[word] = coverage_plan
    for word in BRIGHTEN_WORDS:
        alias_map[word] = bright_plan
    stops_by_asset = selected_stops
    summary = {
        "baseline": baseline_asset.key, "baseline_name": baseline_asset.name,
        "patch_count": len(specs), "references": len(specs),
        "reference_count": len(specs), "filled_entries": filled_count,
        "measured_patches": sum(p["stops"] is not None for p in measured),
        "required_references": required, "minimum": required,
        "selected": selected["key"], "strategy": selected["key"],
        "chosen_plan": selected["key"],
        "max_brightening": selected["max_brightening"],
        "stops": stops_by_asset,
        "most_references_kept": plans[0]["kept_patches"],
        "min_brightening_kept": plans[1]["kept_patches"],
        "coverage_max_brightening": plans[0]["max_brightening"],
        "brighten_max_brightening": plans[1]["max_brightening"],
        "blank_sources": blank, "unconnected": blank, "blank": blank,
        "all_plans_meet_requirement": all(p["meets_minimum"] for p in plans),
        "both_meet_count": all(p["meets_minimum"] for p in plans),
    }
    return {
        "summary": summary,
        "rows": rows,
        "columns": ["asset", "name", "stops", "status", "most_references", "min_brightening"],
        "plans": plans, "options": plans, "tables": plans,
        "plans_by_key": {coverage_plan["key"]: coverage_plan, bright_plan["key"]: bright_plan,
                         **{k: v for k, v in alias_map.items()}},
        "plan_map": alias_map,
        "most_references": coverage_plan, "max_refs": coverage_plan,
        "coverage": coverage_plan,
        "min_brightening": bright_plan, "min_max_brightening": bright_plan,
        "brighten": bright_plan,
        "selected_plan": selected, "chosen": selected["key"],
        "stops": stops_by_asset, "tiers": stops_by_asset,
        "stop_by_asset": stops_by_asset, "stops_by_asset": stops_by_asset,
        "tier_by_asset": stops_by_asset,
        "adjustment_map": stops_by_asset, "adjustments_by_asset": stops_by_asset,
        "adjustments": rows, "asset_rows": rows,
        "patches": measured, "patch_rows": measured, "readings": measured,
    }


# ---------------------------------------------------------------------------
# Crease repair
# ---------------------------------------------------------------------------

def _point_value(value, width, height, name):
    if value is None:
        return None
    x, y = point(value, name)
    return float(x), float(y)


def parse_crease(raw, width, height):
    start = raw.get("start") or raw.get("start_point") or raw.get("first_point") \
        or raw.get("point_a") or raw.get("p1") or raw.get("from") \
        or raw.get("crease_start") or raw.get("start_xy") or raw.get("point1")
    end = raw.get("end") or raw.get("end_point") or raw.get("second_point") \
        or raw.get("point_b") or raw.get("p2") or raw.get("to") \
        or raw.get("crease_end") or raw.get("end_xy") or raw.get("point2")
    line = raw.get("line") or raw.get("crease_line")
    if isinstance(line, dict):
        start = start or line.get("start") or line.get("start_point") or line.get("point_a")
        end = end or line.get("end") or line.get("end_point") or line.get("point_b")
    crease = raw.get("crease")
    if isinstance(crease, dict):
        start = start or crease.get("start") or crease.get("start_point") or crease.get("point_a")
        end = end or crease.get("end") or crease.get("end_point") or crease.get("point_b")
        line = line or crease
    if (start is None or end is None) and isinstance(line, (list, tuple)) and len(line) == 2:
        start, end = line[0], line[1]
    if start is None or end is None:
        points = raw.get("points")
        if isinstance(points, (list, tuple)) and len(points) >= 2:
            start, end = points[0], points[-1]
    if start is None or end is None:
        area_like = raw.get("crease_area") or raw.get("line_area") or raw.get("strip")
        if area_like is None and isinstance(raw.get("crease"), dict) \
                and ("width" in raw["crease"] or "x" in raw["crease"]):
            area_like = raw["crease"]
        if isinstance(area_like, dict) and ("width" in area_like or "x" in area_like):
            rect = Box.parse(area_like, Box.extent(width, height), "crease area")
            if rect.width >= rect.height:
                start = (rect.x0, rect.y0 + rect.height / 2)
                end = (rect.x1 - 1, rect.y0 + rect.height / 2)
            else:
                start = (rect.x0 + rect.width / 2, rect.y0)
                end = (rect.x0 + rect.width / 2, rect.y1 - 1)
    if start is None or end is None:
        return None
    extent = Box.extent(width, height)
    a = _point_value(start, width, height, "crease start")
    b = _point_value(end, width, height, "crease end")
    a = (min(max(a[0], 0), width - 1), min(max(a[1], 0), height - 1))
    b = (min(max(b[0], 0), width - 1), min(max(b[1], 0), height - 1))
    if math.hypot(b[0] - a[0], b[1] - a[1]) < 2:
        raise StudioError("Draw a longer line along the clipped crease")
    return a, b


def _window_stats(luma, alpha, clip, cx, cy, radius):
    h, w = luma.shape
    x0 = max(0, int(round(cx)) - radius)
    x1 = min(w, int(round(cx)) + radius + 1)
    y0 = max(0, int(round(cy)) - radius)
    y1 = min(h, int(round(cy)) + radius + 1)
    if x1 <= x0 or y1 <= y0:
        return None
    lm = luma[y0:y1, x0:x1]
    am = alpha[y0:y1, x0:x1]
    cm = clip[y0:y1, x0:x1]
    reliable = (am >= .9) & ~cm
    count = int(np.count_nonzero(reliable))
    if count < 3:
        return {"count": count, "luma": None, "alpha_mean": float(np.mean(am)),
                "clip_fraction": float(np.mean(cm & (am >= .5)))}
    return {"count": count, "luma": float(np.median(lm[reliable])),
            "alpha_mean": float(np.mean(am)),
            "clip_fraction": float(np.count_nonzero(cm & (am >= .5)) / max(1, (x1 - x0) * (y1 - y0)))}


def repair_crease_array(current, backup, start, end, *,
                        current_stops=0.0, backup_stops=0.0,
                        current_gains=(1, 1, 1), backup_gains=(1, 1, 1),
                        lift=0.0, backup_lift=None,
                        clip_level=249, alpha_floor=.9, radius=2, offset=None,
                        tube_radius=None, contrast=.012, end_fraction=.22,
                        clip_fraction=.34, spacing=1.0):
    """Fill clipped-white crease pixels of `current` from aligned `backup`.

    Returns (output_uint8, info).  Unclipped current pixels are byte-identical to
    the globally corrected base; rejected sites stay as the base (actual gap).
    """
    current, backup = _as_rgba(current), _as_rgba(backup)
    if current.shape[:2] != backup.shape[:2]:
        h = min(current.shape[0], backup.shape[0])
        w = min(current.shape[1], backup.shape[1])
        current = current[:h, :w]
        backup = backup[:h, :w]
    h, w = current.shape[:2]
    (sx, sy), (ex, ey) = start, end
    vx, vy = ex - sx, ey - sy
    length = math.hypot(vx, vy)
    ux, uy = vx / length, vy / length
    nx, ny = -uy, ux  # left-hand normal

    cur_lin, cur_alpha = rgba_linear(current)
    bak_lin, bak_alpha = rgba_linear(backup)
    cur_luma = rgb_luma(cur_lin)
    bak_luma = rgb_luma(bak_lin)
    cur_white = white_clipped(current[..., :3], clip_level) & (current[..., 3] >= alpha_floor * 255 - 1)
    bak_white = white_clipped(backup[..., :3], clip_level)

    # Estimate the clipped crease thickness perpendicular to the line midpoint.
    mx, my = (sx + ex) / 2, (sy + ey) / 2
    thickness = 1
    for dist in range(0, 24):
        x = int(round(mx + nx * dist))
        y = int(round(my + ny * dist))
        if 0 <= x < w and 0 <= y < h and cur_white[y, x]:
            thickness = max(thickness, 2 * dist + 1)
        x = int(round(mx - nx * dist))
        y = int(round(my - ny * dist))
        if 0 <= x < w and 0 <= y < h and cur_white[y, x]:
            thickness = max(thickness, 2 * dist + 1)
    core_r = max(1, int(math.ceil(min(thickness, 9) / 2)))
    if tube_radius is None:
        tube_radius = core_r + 2
    if offset is None:
        offset = core_r + radius + 2

    n_stations = max(3, int(math.ceil(length / max(.5, spacing))) + 1)
    us = np.linspace(0, 1, n_stations)

    def side_band(cx, cy, sign):
        """Median luma over a short normal/tangent band on one crease side."""
        values = []
        inner = max(1, core_r)
        outer = max(int(round(offset)), core_r + 4)
        tangent_half = max(2, int(radius) + 1)
        for dn in range(inner, outer + 1):
            for dt in range(-tangent_half, tangent_half + 1):
                px = int(round(cx + nx * dn * sign + ux * dt))
                py = int(round(cy + ny * dn * sign + uy * dt))
                if 0 <= px < w and 0 <= py < h:
                    values.append((py, px))
        return values

    def band_luma(points, luma, alpha, clip):
        vals = []
        for py, px in points:
            if alpha[py, px] >= .9 and not clip[py, px]:
                vals.append(float(luma[py, px]))
        if len(vals) < 4:
            return None, len(vals)
        return float(np.median(vals)), len(vals)

    us = np.linspace(0, 1, n_stations)
    stations = []
    for idx, u in enumerate(us):
        cx, cy = sx + vx * u, sy + vy * u
        plus_pts = side_band(cx, cy, 1)
        minus_pts = side_band(cx, cy, -1)
        p_l, p_n = band_luma(plus_pts, cur_luma, cur_alpha, cur_white)
        m_l, m_n = band_luma(minus_pts, cur_luma, cur_alpha, cur_white)
        bp_l, bp_n = band_luma(plus_pts, bak_luma, bak_alpha, bak_white)
        bm_l, bm_n = band_luma(minus_pts, bak_luma, bak_alpha, bak_white)
        core = _window_stats(cur_luma, cur_alpha, cur_white, cx, cy, core_r)
        clip_frac = core["clip_fraction"] if core else 0
        # Judge backup evidence on the exact current-clipped core pixels.
        cr = max(1, core_r - 1)
        x0 = max(0, int(round(cx)) - cr)
        x1 = min(w, int(round(cx)) + cr + 1)
        y0 = max(0, int(round(cy)) - cr)
        y1 = min(h, int(round(cy)) + cr + 1)
        core_cur_clip = cur_white[y0:y1, x0:x1]
        core_count = int(np.count_nonzero(core_cur_clip))
        if core_count:
            ba = bak_alpha[y0:y1, x0:x1][core_cur_clip]
            bw = bak_white[y0:y1, x0:x1][core_cur_clip]
            valid_fraction = float(np.count_nonzero(ba >= alpha_floor) / core_count)
            opaque = ba >= alpha_floor
            backup_clip_fraction = (float(np.count_nonzero(bw[opaque])) /
                                    max(1, int(np.count_nonzero(opaque))))
        else:
            valid_fraction, backup_clip_fraction = 1.0, 0.0
        plus = {"luma": p_l, "count": p_n}
        minus = {"luma": m_l, "count": m_n}
        bplus = {"luma": bp_l, "count": bp_n}
        bminus = {"luma": bm_l, "count": bm_n}
        stations.append({"index": idx, "u": float(u), "x": int(round(cx)), "y": int(round(cy)),
                         "cur_clip_fraction": round(clip_frac, 3),
                         "clipped_core": clip_frac >= clip_fraction or core_count > 0,
                         "plus": plus, "minus": minus,
                         "backup_plus": bplus, "backup_minus": bminus,
                         "backup_valid_fraction": round(valid_fraction, 3),
                         "backup_clip_fraction": round(backup_clip_fraction, 3),
                         "status": "pending"})

    clipped_idx = [s["index"] for s in stations if s["clipped_core"]]
    first_clip = min(clipped_idx) if clipped_idx else None
    last_clip = max(clipped_idx) if clipped_idx else None
    head = [s for s in stations if first_clip is not None and s["index"] < first_clip]
    tail = [s for s in stations if last_clip is not None and s["index"] > last_clip]
    if first_clip is None:  # no detected core run: fall back to end bands
        cut = max(1, int(n_stations * end_fraction))
        head, tail = stations[:cut], stations[-cut:]

    def aggregate_side(group, prefix):
        plus, minus = [], []
        for s in group:
            p, m = s[prefix + "plus"], s[prefix + "minus"]
            if p and p["luma"] is not None:
                plus.append(p["luma"])
            if m and m["luma"] is not None:
                minus.append(m["luma"])
        if not plus or not minus:
            return None, None, 0
        lp, lm = float(np.median(plus)), float(np.median(minus))
        rel = abs(lp - lm) / max(1e-4, (lp + lm) / 2)
        return lp, lm, rel

    head_p, head_m, head_c = aggregate_side(head, "")
    tail_p, tail_m, tail_c = aggregate_side(tail, "")
    signs = []
    for lp, lm, c in ((head_p, head_m, head_c), (tail_p, tail_m, tail_c)):
        if lp is not None and c >= contrast:
            signs.append(1 if lp > lm else -1)
    if not signs:
        # pooled end bands without the clipped-run split
        end_group = head + tail
        lp, lm, c = aggregate_side(end_group, "")
        if lp is None or c < contrast:
            end_sign = 0
        else:
            end_sign = 1 if lp > lm else -1
    else:
        if len(signs) == 2 and signs[0] != signs[1]:
            end_sign = 0
        else:
            end_sign = signs[0]

    # Base image: current with its own selected tier/gains (identity stays byte-exact).
    gains = np.array(current_gains, dtype=np.float32)
    identity_current = (abs(current_stops) < 1e-6 and float(np.abs(gains - 1).max()) < 1e-6
                        and abs(float(lift)) < 1e-9)
    if identity_current:
        base = current.copy()
    else:
        base_lin = cur_lin * gains * (2.0 ** current_stops) + lift
        base = merge_rgba(base_lin, cur_alpha)

    bgains = np.array(backup_gains, dtype=np.float32)
    blift = lift if backup_lift is None else backup_lift
    corrected_backup_lin = bak_lin * bgains * (2.0 ** backup_stops) + blift
    backup_encoded = merge_rgba(corrected_backup_lin, bak_alpha)

    counts = {"filled": 0, "reversed": 0, "transparent": 0, "backup_clipped": 0,
              "unsupported": 0, "current_unclipped": 0}
    fill_pixels = 0
    gap_pixels = 0
    accepted_stations = set()

    for s in stations:
        if not s["clipped_core"]:
            s["status"] = "current_unclipped"
            counts["current_unclipped"] += 1
            continue
        if end_sign == 0:
            s["status"] = "no_direction"
            counts["unsupported"] += 1
            continue
        if s["backup_valid_fraction"] < .5:
            s["status"] = "transparent"
            counts["transparent"] += 1
            continue
        if s["backup_clip_fraction"] >= .5:
            s["status"] = "backup_clipped"
            counts["backup_clipped"] += 1
            continue
        bp, bm = s["backup_plus"], s["backup_minus"]
        if not bp or not bm or bp["luma"] is None or bm["luma"] is None:
            s["status"] = "unsupported"
            counts["unsupported"] += 1
            continue
        rel = abs(bp["luma"] - bm["luma"]) / max(1e-4, (bp["luma"] + bm["luma"]) / 2)
        backup_sign = 1 if bp["luma"] > bm["luma"] else -1
        s["backup_bright_side"] = backup_sign
        s["backup_contrast"] = r4(rel, 4)
        if rel < contrast * .5 or backup_sign != end_sign:
            s["status"] = "reversed"
            counts["reversed"] += 1
            continue
        s["status"] = "filled"
        counts["filled"] += 1
        accepted_stations.add(s["index"])

    # Pixel-level fill restricted to actual current clipped-white pixels in the tube.
    ys, xs = np.indices((h, w))
    tnum = ((xs - sx) * vx + (ys - sy) * vy)
    t = np.clip(tnum / (length * length), 0, 1)
    dist = np.abs(vx * (ys - sy) - vy * (xs - sx)) / length
    in_segment = (t > 0) & (t < 1) | ((np.hypot(xs - sx, ys - sy) <= tube_radius)
                                      | (np.hypot(xs - ex, ys - ey) <= tube_radius))
    candidate = cur_white & (dist <= tube_radius) & in_segment
    station_index = np.clip(np.rint(t * (n_stations - 1)).astype(int), 0, n_stations - 1)
    accept_mask = np.zeros(n_stations, dtype=bool)
    for idx in accepted_stations:
        accept_mask[idx] = True
    candidate &= accept_mask[station_index]
    # Per-pixel backup evidence: opaque and not clipped white at the same site.
    pixel_backup_ok = (bak_alpha >= alpha_floor) & ~bak_white
    fill_mask = candidate & pixel_backup_ok
    rejected_mask = candidate & ~pixel_backup_ok
    out = base.copy()
    identity_backup = (abs(backup_stops) < 1e-6 and float(np.abs(bgains - 1).max()) < 1e-6
                       and abs(float(blift)) < 1e-9)
    if identity_backup:
        out[fill_mask, :3] = backup[fill_mask, :3]
    else:
        out[fill_mask, :3] = backup_encoded[fill_mask, :3]
    # alpha stays the current paper alpha.
    fill_pixels = int(np.count_nonzero(fill_mask))
    gap_pixels = int(np.count_nonzero(candidate & ~fill_mask))
    # Candidates sitting at rejected stations are evidence gaps too.
    rejected_station_mask = cur_white & (dist <= tube_radius) & ~accept_mask[station_index] & in_segment
    gap_pixels += int(np.count_nonzero(rejected_station_mask))

    compact_rows = [{
        "index": s["index"], "position": r4(s["u"] * length, 2),
        "point": [s["x"], s["y"]], "status": s["status"],
        "current_clip_fraction": s["cur_clip_fraction"],
        "backup_bright_side": s.get("backup_bright_side"),
        "backup_contrast": s.get("backup_contrast"),
    } for s in stations if s["status"] != "current_unclipped" or s["clipped_core"]]

    info = {
        "start": [sx, sy], "end": [ex, ey], "length": r4(length, 2),
        "bright_side": end_sign if end_sign != 0 else None,
        "direction": end_sign if end_sign != 0 else None,
        "direction_sign": end_sign,
        "direction_determined": end_sign != 0,
        "status": "direction known" if end_sign != 0 else "no readable direction at the unclipped ends",
        "bright_side_name": {1: "positive", -1: "negative", 0: "undetermined"}[end_sign],
        "end_contrast": r4(max(head_c, tail_c), 4),
        "offset": offset, "tube_radius": tube_radius, "estimated_thickness": thickness,
        "stations": compact_rows, "rows": compact_rows,
        "station_counts": counts,
        "filled_stations": counts["filled"], "reversed_stations": counts["reversed"],
        "transparent_stations": counts["transparent"],
        "clipped_stations": counts["backup_clipped"],
        "backup_clipped_stations": counts["backup_clipped"],
        "missing_evidence_stations": counts["reversed"] + counts["transparent"] + counts["backup_clipped"] + counts["unsupported"],
        "filled_pixels": fill_pixels, "gap_pixels": gap_pixels,
        "missing_pixels": gap_pixels,
        "fill_mask": fill_mask, "gap_mask": rejected_mask | rejected_station_mask,
    }
    return out, info
