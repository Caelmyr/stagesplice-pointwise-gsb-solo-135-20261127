from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import math
from collections.abc import Mapping
from typing import Any

import numpy as np

from .model import StudioError, document, list_value, number, whole


# ---------------------------------------------------------------------------
# Input normalisation
# ---------------------------------------------------------------------------

PHOTO_KEYS = ("photo_fits", "photos", "shots", "captures", "capture_fits",
              "frames", "records", "readings", "entries", "photo_markers",
              "marker_sets", "fit_entries", "shot_fits", "rail_fits")
FRONT_KEYS = ("front", "front_layer_data", "foreground")
BACK_KEYS = ("back", "back_layer_data", "rear", "background_layer")
FRONT_POINT_KEYS = ("front_points", "front_marks", "front_markers",
                    "foreground_points", "foreground_marks")
BACK_POINT_KEYS = ("back_points", "back_marks", "back_markers",
                   "rear_points", "rear_marks", "background_points",
                   "background_marks")
FRONT_CANDIDATE_KEYS = ("front_candidates", "front_matches", "front_pairs",
                        "foreground_candidates", "foreground_pairs")
BACK_CANDIDATE_KEYS = ("back_candidates", "back_matches", "back_pairs",
                       "rear_candidates", "rear_pairs", "background_candidates",
                       "background_pairs")


def _first(raw: dict[str, Any], keys: tuple[str, ...], default=None):
    for key in keys:
        value = raw.get(key)
        if value is not None:
            return value
    return default


def _finite(value, name: str) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise StudioError(f"{name} must be a number") from exc
    if not math.isfinite(result):
        raise StudioError(f"{name} must be finite")
    return result


@dataclass(frozen=True)
class Calibration:
    """Physical calibration in millimetres per effective pixel."""

    mm_per_pixel: float
    aspect: float = 1.0
    rail_x: float = 1.0
    rail_y: float = 0.0

    @classmethod
    def parse(cls, value: Any, *, aspect: float = 1.0, raw: dict | None = None,
              prefix: str = "") -> "Calibration | None":
        raw = raw or {}
        if value is None:
            value = _first(raw, (f"{prefix}_ruler", f"ruler_{prefix}",
                                 f"{prefix}_scale", f"{prefix}_calibration"))
        direct = _first(raw, (f"{prefix}_mm_per_pixel", f"{prefix}_scale_mm",
                              f"{prefix}_millimeters_per_pixel")) if prefix else None
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            direct = value
            value = None
        if direct is not None:
            scale = _finite(direct, f"{prefix or 'ruler'} scale")
            if scale <= 0:
                raise StudioError("A ruler scale must be positive")
            ruler = value if isinstance(value, dict) else {}
            return cls(scale, aspect, *_rail_axis(ruler.get("rail_direction")
                                                  or raw.get("rail_direction")))
        if not isinstance(value, dict):
            return None
        if value.get("millimeters_per_pixel") is not None:
            scale = _finite(value["millimeters_per_pixel"], "ruler scale")
            if scale <= 0:
                raise StudioError("A ruler scale must be positive")
            return cls(scale, aspect, *_rail_axis(value.get("rail_direction")
                                                  or raw.get("rail_direction")))
        start = value.get("start") or value.get("first") or value.get("a")
        end = value.get("end") or value.get("last") or value.get("b")
        mm = value.get("millimeters", value.get("mm", value.get("length_mm")))
        if start is None or end is None or mm is None:
            return None
        a = _point(start, "ruler start")
        b = _point(end, "ruler end")
        physical_mm = _finite(mm, "ruler length")
        if physical_mm <= 0:
            raise StudioError("The ruler length must be positive")
        length = math.hypot((b[0] - a[0]) * aspect, b[1] - a[1])
        if length < 1e-8:
            raise StudioError("The ruler anchors must be apart")
        return cls(physical_mm / length, aspect,
                   *_rail_axis(value.get("rail_direction") or raw.get("rail_direction")))

    def vector_mm(self, dx_px: float, dy_px: float) -> tuple[float, float]:
        return dx_px * self.aspect * self.mm_per_pixel, dy_px * self.mm_per_pixel

    def rail_offset(self, translation_px: tuple[float, float]) -> float:
        x, y = self.vector_mm(*translation_px)
        return x * self.rail_x + y * self.rail_y

    def length_mm(self, a: tuple[float, float], b: tuple[float, float]) -> float:
        return math.hypot(*self.vector_mm(b[0] - a[0], b[1] - a[1]))


def _rail_axis(value: Any) -> tuple[float, float]:
    if value is None:
        return 1.0, 0.0
    if isinstance(value, str):
        if value.lower() in ("x", "horizontal", "rail"):
            return 1.0, 0.0
        if value.lower() in ("y", "vertical"):
            return 0.0, 1.0
    if isinstance(value, (list, tuple)) and len(value) == 2:
        x, y = _finite(value[0], "rail direction x"), _finite(value[1], "rail direction y")
        length = math.hypot(x, y)
        if length < 1e-12:
            raise StudioError("The rail direction must not be zero")
        # Callers pass the already aspect-corrected direction when constructing
        # through Calibration.parse; raw axes are corrected by parse_rail_axis.
        return x / length, y / length
    raise StudioError("Rail direction must be x, y or a two-point vector")


def parse_rail_axis(value: Any, aspect: float = 1.0) -> tuple[float, float]:
    if isinstance(value, (list, tuple)) and len(value) == 2:
        x, y = value
        return _rail_axis((_finite(x, "rail direction x") * aspect,
                           _finite(y, "rail direction y")))
    return _rail_axis(value)


def _point(value: Any, name: str = "point") -> tuple[float, float]:
    if isinstance(value, dict):
        if "point" in value:
            return _point(value["point"], name)
        if "position" in value:
            return _point(value["position"], name)
        if "reference" in value and "moving" not in value:
            return _point(value["reference"], name)
        try:
            return _finite(value["x"], name + " x"), _finite(value["y"], name + " y")
        except KeyError as exc:
            raise StudioError(f"{name} needs x and y") from exc
    if isinstance(value, (list, tuple)) and len(value) == 2:
        return _finite(value[0], name + " x"), _finite(value[1], name + " y")
    raise StudioError(f"{name} must be an x/y point")


@dataclass(frozen=True)
class Mark:
    identity: str
    x: float
    y: float

    @property
    def xy(self) -> tuple[float, float]:
        return self.x, self.y


def normalize_marks(value: Any, name: str, limit: int = 80) -> list[Mark]:
    if value is None:
        return []
    rows = list_value(value, name, limit, 0)
    marks: list[Mark] = []
    seen: dict[str, tuple[float, float]] = {}
    for index, row in enumerate(rows):
        identity = None
        if isinstance(row, dict):
            identity = row.get("id") or row.get("marker") or row.get("label") or row.get("name")
        x, y = _point(row, f"{name} {index + 1}")
        key = str(identity) if identity not in (None, "") else f"@{x:.6f},{y:.6f}"
        coordinate = (x, y)
        if key in seen and seen[key] != coordinate:
            raise StudioError(f"{name} marker {key} was recorded at two positions")
        seen[key] = coordinate
        marks.append(Mark(key, x, y))
    return marks


def _explicit_edges(value: Any, name: str) -> list[dict]:
    if value is None:
        return []
    rows = list_value(value, name, 120, 0)
    edges = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise StudioError(f"{name} {index + 1} must be an object")
        a = row.get("reference", row.get("a", row.get("from", row.get("first"))))
        b = row.get("moving", row.get("b", row.get("to", row.get("second"))))
        if a is None or b is None:
            aid = row.get("reference_id", row.get("from_id", row.get("a_id")))
            bid = row.get("moving_id", row.get("to_id", row.get("b_id")))
            if aid is None or bid is None:
                raise StudioError(f"{name} {index + 1} needs reference and moving points")
            a, b = {"id": aid}, {"id": bid}
        offset_mm = row.get("offset_mm", row.get("distance_mm"))
        offset_px = row.get("offset_px", row.get("distance_px", row.get("offset", row.get("distance"))))
        edges.append({"a": a, "b": b,
                      "offset_mm": None if offset_mm is None else _finite(offset_mm, "offset"),
                      "offset_px": None if offset_px is None else _finite(offset_px, "offset")})
    return edges


def _layer_bundle(photo: dict, side: str) -> dict:
    keys = FRONT_KEYS if side == "front" else BACK_KEYS
    point_keys = FRONT_POINT_KEYS if side == "front" else BACK_POINT_KEYS
    candidate_keys = FRONT_CANDIDATE_KEYS if side == "front" else BACK_CANDIDATE_KEYS
    bundle: dict[str, Any] = {"points": _first(photo, point_keys),
                              "candidates": _first(photo, candidate_keys)}
    spec = _first(photo, keys)
    if isinstance(spec, list):
        bundle["points"] = bundle["points"] if bundle["points"] is not None else spec
    elif isinstance(spec, dict):
        bundle["points"] = bundle["points"] if bundle["points"] is not None else _first(
            spec, ("points", "marks", "markers", "coordinates"))
        bundle["candidates"] = bundle["candidates"] if bundle["candidates"] is not None else _first(
            spec, ("candidates", "matches", "pairs"))
        bundle["ruler"] = spec.get("ruler") or spec.get("calibration") or spec.get("scale")
    by_layer = photo.get("layers") or photo.get("points_by_layer") or photo.get("marks_by_layer")
    if by_layer is not None:
        wanted = {side, "foreground" if side == "front" else "rear",
                  "front_layer" if side == "front" else "back_layer"}
        if isinstance(by_layer, dict):
            for key, value in by_layer.items():
                if key in wanted or (side == "back" and key in ("background", "backdrop")):
                    if isinstance(value, list):
                        bundle["points"] = value
                    elif isinstance(value, dict):
                        bundle["points"] = value.get("points", value.get("marks", bundle["points"]))
                        bundle["candidates"] = value.get("candidates", value.get("pairs", bundle["candidates"]))
                        bundle["ruler"] = value.get("ruler", bundle.get("ruler"))
        elif isinstance(by_layer, list):
            for value in by_layer:
                if isinstance(value, dict) and value.get("side", value.get("role", value.get("layer"))) in wanted:
                    bundle["points"] = value.get("points", value.get("marks", bundle["points"]))
                    bundle["candidates"] = value.get("candidates", value.get("pairs", bundle["candidates"]))
                    bundle["ruler"] = value.get("ruler", bundle.get("ruler"))
    return bundle


def _long_observation_photos(raw: dict) -> list[dict]:
    rows = raw.get("observations", raw.get("point_observations", raw.get("marks")))
    if not isinstance(rows, list) or not rows:
        return []
    front_id = raw.get("front_layer") or raw.get("front_layer_id")
    back_id = raw.get("back_layer") or raw.get("back_layer_id")
    photos: dict[str, dict] = {}
    order: list[str] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        pid = row.get("photo", row.get("photo_id", row.get("shot", row.get("frame", row.get("id")))))
        pid = str(pid if pid is not None else len(order))
        layer = row.get("layer", row.get("side", row.get("layer_id", "")))
        side = None
        if layer in ("front", "foreground", front_id):
            side = "front"
        elif layer in ("back", "rear", "background", "backdrop", back_id):
            side = "back"
        if side is None:
            text = str(layer).lower()
            side = "front" if "front" in text or "fore" in text else "back" if any(
                token in text for token in ("back", "rear", "background")) else None
        if side is None:
            continue
        point = row.get("point", row.get("position", row.get("xy", row)))
        x, y = _point(point, "observed point")
        if pid not in photos:
            photos[pid] = {"id": pid, "take": row.get("take"), "order": row.get("order", row.get("original_frame")),
                           "time": row.get("time", row.get("timestamp")),
                           "front_points": [], "back_points": []}
            order.append(pid)
        photos[pid][f"{side}_points"].append({"id": row.get("marker", row.get("marker_id", row.get("label"))),
                                              "x": x, "y": y})
    return [photos[key] for key in order]


def collect_photos(raw: dict) -> list[dict]:
    value = _first(raw, PHOTO_KEYS)
    if value is None and isinstance(raw.get("batch"), (list, dict)):
        value = raw["batch"]
    if isinstance(value, dict):
        value = value.get("photos") or value.get("records") or value.get("entries") or list(value.values())
    if isinstance(value, Mapping):
        value = [dict(row, id=key) if isinstance(row, dict) else {"id": key, "value": row}
                 for key, row in value.items()]
    if value is None:
        return []
    return list_value(value, "photo fits", 240, 0)


def has_photo_data(raw: dict) -> bool:
    return bool(collect_photos(raw) or _long_observation_photos(raw))


# ---------------------------------------------------------------------------
# One-to-one translation matching
# ---------------------------------------------------------------------------

def _maximum_matching(distances: np.ndarray, limit: float) -> list[tuple[int, int, float]]:
    n, m = distances.shape
    match_column = [-1] * m

    def augment(row: int, seen: list[bool]) -> bool:
        for col in range(m):
            if seen[col] or not np.isfinite(distances[row, col]) or distances[row, col] > limit + 1e-9:
                continue
            seen[col] = True
            if match_column[col] < 0 or augment(match_column[col], seen):
                match_column[col] = row
                return True
        return False

    for row in range(n):
        augment(row, [False] * m)
    pairs = []
    for col, row in enumerate(match_column):
        if row >= 0 and distances[row, col] <= limit + 1e-9:
            pairs.append((row, col, float(distances[row, col])))
    return sorted(pairs)


def _best_translation_for_edges(ref: list[Mark], obs: list[Mark],
                                edges: list[tuple[Any, Any, float | None]] | None,
                                tolerance: float, min_points: int,
                                calibration: Calibration,
                                name: str) -> list[dict]:
    """Return unique translation hypotheses and their one-to-one matches."""
    given_mm: dict[tuple[int, int], float] = {}
    if edges:
        by_id_ref = {m.identity: (i, m) for i, m in enumerate(ref)}
        by_id_obs = {m.identity: (i, m) for i, m in enumerate(obs)}
        explicit: list[tuple[int, int, dict]] = []
        translations = []
        for edge in edges:
            a, b = edge["a"], edge["b"]
            ai = bi = None
            if isinstance(a, dict) and a.get("id") in by_id_ref:
                ai = by_id_ref[a["id"]][0]
            elif isinstance(a, (str, int)) and str(a) in by_id_ref:
                ai = by_id_ref[str(a)][0]
            elif not isinstance(a, (str, int)):
                p = _point(a)
                ai = min(range(len(ref)), key=lambda i: math.dist(ref[i].xy, p), default=None)
                if ai is not None and math.dist(ref[ai].xy, p) > 1e-6:
                    ai = None
            if isinstance(b, dict) and b.get("id") in by_id_obs:
                bi = by_id_obs[b["id"]][0]
            elif isinstance(b, (str, int)) and str(b) in by_id_obs:
                bi = by_id_obs[str(b)][0]
            elif not isinstance(b, (str, int)):
                p = _point(b)
                bi = min(range(len(obs)), key=lambda i: math.dist(obs[i].xy, p), default=None)
                if bi is not None and math.dist(obs[bi].xy, p) > 1e-6:
                    bi = None
            if ai is None or bi is None:
                continue
            explicit.append((ai, bi, edge))
            translations.append((ref[ai].x - obs[bi].x, ref[ai].y - obs[bi].y))
        if not explicit:
            return []
        n, m = len(ref), len(obs)
        distance = np.full((n, m), np.inf)
        given_mm: dict[tuple[int, int], float] = {}
        for ai, bi, edge in explicit:
            distance[ai, bi] = math.hypot(ref[ai].x - obs[bi].x, ref[ai].y - obs[bi].y)
            if edge["offset_mm"] is not None:
                given_mm[(ai, bi)] = edge["offset_mm"]
            elif edge["offset_px"] is not None:
                given_mm[(ai, bi)] = edge["offset_px"] * calibration.mm_per_pixel
    else:
        if not ref or not obs:
            return []
        coords_ref = np.array([m.xy for m in ref], dtype=float)
        coords_obs = np.array([m.xy for m in obs], dtype=float)
        delta = coords_ref[:, None, :] - coords_obs[None, :, :]
        translations = [tuple(v) for v in delta.reshape(-1, 2)]
        distance = np.linalg.norm(delta, axis=2) if False else None  # residual depends on t

    options: dict[tuple[float, float], dict] = {}
    for tx, ty in translations:
        if edges:
            residual = distance
        else:
            predicted = np.array([ref[i].xy for i in range(len(ref))])[:, None, :] - (tx, ty)
            actual = np.array([obs[j].xy for j in range(len(obs))])[None, :, :]
            residual = np.linalg.norm(predicted - actual, axis=2)
        matched = _maximum_matching(residual, tolerance)
        if len(matched) < min_points:
            continue
        # Keep the maximum-cardinality fit and the tightest fit that still has
        # enough unique points.  The global minimax plan can therefore drop an
        # outlier without enumerating every intermediate cardinality.
        edge_distances = sorted({0.0, tolerance, *(float(v) for row in residual
                                                  for v in row if np.isfinite(v))})

        def variant_for_count(target_count):
            low, high = 0, len(edge_distances) - 1
            while low < high:
                mid = (low + high) // 2
                if len(_maximum_matching(residual, edge_distances[mid])) >= target_count:
                    high = mid
                else:
                    low = mid + 1
            at_threshold = _maximum_matching(residual, edge_distances[low])
            if len(at_threshold) < min_points:
                return None
            actual_bottleneck = max(d for _, _, d in at_threshold)
            count = len(at_threshold)
            pair_rows = []
            for i, j, d in at_threshold:
                residual_mm = calibration.length_mm((0, 0), (d, 0))
                offset_mm = given_mm.get((i, j), residual_mm)
                pair_rows.append({
                    "reference": ref[i].xy,
                    "moving": obs[j].xy,
                    "reference_id": ref[i].identity,
                    "moving_id": obs[j].identity,
                    "residual_px": round(d, 6),
                    "residual_mm": round(residual_mm, 6),
                    "offset_mm": round(offset_mm, 6),
                })
            max_residual_mm = max(row["residual_mm"] for row in pair_rows)
            max_offset_mm = max(row["offset_mm"] for row in pair_rows)
            key = (round(tx, 5), round(ty, 5), count, round(actual_bottleneck, 5))
            candidate = {
                "_score": (-count, actual_bottleneck, tx, ty),
                "layer": name,
                "translation_px": [round(tx, 6), round(ty, 6)],
                "rail_offset_mm": calibration.rail_offset((tx, ty)),
                "points": count,
                "max_residual_px": actual_bottleneck,
                "max_residual_mm": max_residual_mm,
                "max_offset_mm": max_offset_mm,
                "pairs": pair_rows,
            }
            old = options.get(key)
            if old is None or candidate["_score"] < old["_score"]:
                options[key] = candidate
            return candidate

        variant_for_count(len(matched))
        if len(matched) > min_points:
            variant_for_count(min_points)
    result = list(options.values())
    for item in result:
        item.pop("_score", None)
    result.sort(key=lambda item: (-item["points"], item["max_residual_px"]))
    return result[:64]


# ---------------------------------------------------------------------------
# Photo and global planning
# ---------------------------------------------------------------------------

def _photo_id(photo: dict, index: int) -> str:
    value = _first(photo, (("id", "photo_id", "key", "name", "label")))
    if value is None:
        value = _first(photo, (("frame", "original_frame", "order", "index")))
    return str(value if value is not None else index + 1)


def _order_value(photo: dict, index: int) -> float:
    value = _first(photo, ("order", "original_frame", "capture_frame", "frame", "index"))
    if value is None:
        return float(index)
    return _finite(value, "photo order")


def _time_seconds(photo: dict, index: int, fps: float | None) -> float | None:
    value = photo.get("time_seconds", photo.get("seconds", photo.get("capture_seconds")))
    if value is not None:
        return _finite(value, "photo time")
    value = photo.get("timestamp", photo.get("time"))
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str):
        try:
            text = value.replace("Z", "+00:00")
            return datetime.fromisoformat(text).timestamp()
        except ValueError:
            try:
                return float(value)
            except ValueError:
                value = None
    order = _order_value(photo, index)
    try:
        fps_number = float(fps) if fps not in (None, "") else None
    except (TypeError, ValueError):
        fps_number = None
    if fps_number and fps_number > 0:
        return order / fps_number
    return None


def _build_photo_candidates(index: int, photo: dict, raw: dict,
                            front_cal: Calibration, back_cal: Calibration,
                            reference_id: str | None, reference_photo: dict | None,
                            ref_index: int, min_layer_points: int,
                            tolerance: float) -> dict:
    pid = _photo_id(photo, index)
    result = {"photo": pid, "index": index,
              "take": photo.get("take", photo.get("sequence", photo.get("roll"))),
              "order": _order_value(photo, index),
              "matched": False, "candidates": [], "statuses": {}}
    bundles = {"front": _layer_bundle(photo, "front"),
               "back": _layer_bundle(photo, "back")}
    all_marks = {}
    layer_options = {}
    for side, cal in (("front", front_cal), ("back", back_cal)):
        bundle = bundles[side]
        marks = normalize_marks(bundle["points"], f"{pid} {side} points")
        all_marks[side] = marks
        if len(marks) < min_layer_points:
            result["statuses"][side] = f"needs {min_layer_points} unique real points, found {len(marks)}"
            layer_options[side] = []
            continue
        if reference_photo is not None and index == ref_index:
            # The reference is its own zero-shift fit.
            ids = [m.identity for m in marks]
            if len(set(ids)) != len(ids):
                result["statuses"][side] = "a marker identity was reused"
                layer_options[side] = []
                continue
            options = [{
                "layer": side, "translation_px": [0.0, 0.0], "rail_offset_mm": 0.0,
                "points": len(marks), "max_residual_px": 0.0,
                "max_residual_mm": 0.0, "max_offset_mm": 0.0,
                "pairs": [{"reference": m.xy, "moving": m.xy, "reference_id": m.identity,
                           "moving_id": m.identity, "residual_px": 0.0,
                           "residual_mm": 0.0} for m in marks],
            }]
        else:
            ref_bundle = _layer_bundle(reference_photo, side) if reference_photo is not None else bundle
            ref_marks = normalize_marks(ref_bundle["points"], f"reference {side} points")
            if len(ref_marks) < min_layer_points:
                result["statuses"][side] = f"reference needs {min_layer_points} points"
                layer_options[side] = []
                continue
            options = _best_translation_for_edges(
                ref_marks, marks, ref_bundle.get("candidates") or bundle.get("candidates"),
                tolerance, min_layer_points, cal, side)
        layer_options[side] = options
        if not options:
            result["statuses"][side] = "no unique one-to-one fit agrees within tolerance"
    agreement_limit = number(raw.get("rail_tolerance", raw.get("agreement_mm", raw.get("offset_tolerance_mm", 1.0))),
                             "rail agreement tolerance", 1e-6, 10_000, 1.0)
    combined = []
    for f in layer_options.get("front", []):
        for b in layer_options.get("back", []):
            agreement = abs(f["rail_offset_mm"] - b["rail_offset_mm"])
            if agreement > agreement_limit + 1e-9:
                continue
            rail = (f["rail_offset_mm"] + b["rail_offset_mm"]) / 2
            cand = {
                "front": f, "back": b,
                "rail_offset_mm": rail,
                "front_rail_offset_mm": f["rail_offset_mm"],
                "back_rail_offset_mm": b["rail_offset_mm"],
                "rail_agreement_mm": agreement,
                "points": f["points"] + b["points"],
                "max_residual_mm": max(f["max_residual_mm"], b["max_residual_mm"]),
                "maximum_offset_mm": max(f["max_offset_mm"], b["max_offset_mm"]),
                "maximum_agreement_mm": agreement,
                "worst_constraint_mm": max(f["max_offset_mm"], b["max_offset_mm"], agreement),
            }
            combined.append(cand)
    by_points = sorted(combined, key=lambda c: (-c["points"], c["maximum_offset_mm"]))[:32]
    by_offset = sorted(combined, key=lambda c: (c["maximum_offset_mm"], -c["points"]))[:32]
    kept = {id(c): c for c in [*by_points, *by_offset]}
    # Keep a few alternatives at distinct rail positions because the speed
    # constraint can reject the otherwise best hypothesis.
    for c in sorted(combined, key=lambda c: c["maximum_offset_mm"]):
        bucket = round(c["rail_offset_mm"] / max(agreement_limit, 1e-6))
        same_bucket = [x for x in kept.values()
                       if round(x["rail_offset_mm"] / max(agreement_limit, 1e-6)) == bucket]
        if len(same_bucket) < 3:
            kept[id(c)] = c
    result["candidates"] = list(kept.values())[:64]
    result["front_point_count"] = len(all_marks["front"])
    result["back_point_count"] = len(all_marks["back"])
    if combined:
        result["matched"] = True
        result["statuses"]["fit"] = "candidate fit available"
    else:
        result["statuses"]["fit"] = "left without evidence"
    return result


def _speed_allowed(a: dict, b: dict, ca: dict, cb: dict, raw: dict) -> tuple[bool, float, float]:
    delta = abs(cb["rail_offset_mm"] - ca["rail_offset_mm"])
    hard_limit = raw.get("max_step_mm", raw.get("maximum_adjacent_offset_mm"))
    if hard_limit is not None:
        limit = _finite(hard_limit, "maximum adjacent offset")
        if delta > limit + 1e-9:
            return False, delta, limit
    speed = raw.get("speed_limit", raw.get("max_speed", raw.get("movement_speed", raw.get("speed_mm_s"))))
    if speed is None:
        frame_speed = raw.get("speed_mm_per_frame", raw.get("frame_speed_limit"))
        if frame_speed is not None:
            gap = abs(b["order"] - a["order"])
            limit = _finite(frame_speed, "frame speed") * max(1.0, gap)
            if delta > limit + 1e-9:
                return False, delta, limit
        return True, delta, math.inf
    rate = _finite(speed, "movement speed")
    tolerance = number(raw.get("speed_tolerance_mm", raw.get("speed_tolerance", 0.01)),
                       "speed tolerance", 0, 10_000, 0.01)
    dt = b.get("time") - a.get("time") if a.get("time") is not None and b.get("time") is not None else None
    if dt is not None and dt > 0:
        limit = rate * abs(dt) + tolerance
    else:
        # Without timestamps callers commonly fill the maximum movement per
        # adjacent evidenced capture directly.
        limit = rate + tolerance
    return delta <= limit + 1e-9, delta, limit


def _solve(photo_results: list[dict], minimum: int, raw: dict,
           cost_limit: float | None = None) -> dict | None:
    eligible = []
    for p in photo_results:
        cands = p["candidates"]
        if cost_limit is not None:
            cands = [c for c in cands if c["maximum_offset_mm"] <= cost_limit + 1e-9]
        if cands:
            q = dict(p)
            q["eligible"] = cands
            q["time"] = p.get("time")
            eligible.append(q)
    k_target = max(1, min(minimum, len(photo_results)))
    # state key: (capped count, photo index, candidate index in q["eligible"])
    states: dict[tuple[int, int, int], dict] = {}
    by_index = {p["index"]: p for p in eligible}
    ordered = sorted(eligible, key=lambda p: (p.get("take") or "", p["order"], p["index"]))
    for pos, photo in enumerate(ordered):
        i = photo["index"]
        for ci, cand in enumerate(photo["eligible"]):
            key = (1, i, ci)
            states[key] = {"points": cand["points"], "actual_count": 1,
                           "max_offset": cand["maximum_offset_mm"], "pred": None}
            for prev in ordered[:pos]:
                j = prev["index"]
                if (photo.get("take") or None) != (prev.get("take") or None):
                    continue
                for cj, prev_cand in enumerate(prev["eligible"]):
                    ok, _, _ = _speed_allowed(prev, photo, prev_cand, cand, raw)
                    if not ok:
                        continue
                    for k in range(1, k_target + 1):
                        old_key = (k, j, cj)
                        old = states.get(old_key)
                        if old is None:
                            continue
                        new_count_actual = old["actual_count"] + 1
                        nk = min(k_target, k + 1)
                        new_key = (nk, i, ci)
                        value = {
                            "points": old["points"] + cand["points"],
                            "actual_count": new_count_actual,
                            "max_offset": max(old["max_offset"], cand["maximum_offset_mm"]),
                            "pred": old_key,
                        }
                        current = states.get(new_key)
                        if current is None or (value["points"], -value["max_offset"], value["actual_count"]) > (
                                current["points"], -current["max_offset"], current["actual_count"]):
                            states[new_key] = value
    terminals = [(key, value) for key, value in states.items()
                 if key[0] == k_target and value["actual_count"] >= minimum]
    if not terminals:
        return None
    # Max-point plan: points first. Bottleneck plan is recovered with a cost
    # ceiling and then uses the same points-first tie break.
    key, best = max(terminals, key=lambda item: (item[1]["points"], -item[1]["max_offset"],
                                                 item[1]["actual_count"]))
    chain = []
    while key is not None:
        _, i, ci = key
        photo = by_index[i]
        chain.append((photo, ci))
        key = states[key]["pred"]
    chain.reverse()
    selected = []
    for photo, ci in chain:
        q = {k: v for k, v in photo.items() if k != "eligible"}
        q["selected_candidate"] = photo["eligible"][ci]
        selected.append(q)
    selected_indexes = {p["index"] for p in selected}
    photos = []
    for p in photo_results:
        row = {k: v for k, v in p.items() if k != "candidates"}
        if p["index"] in selected_indexes:
            chosen = next(x for x in selected if x["index"] == p["index"])
            row["selected"] = True
            row["fit"] = chosen["selected_candidate"]
        else:
            row["selected"] = False
            row["fit"] = None
        photos.append(row)
    fits = [p["fit"] for p in photos if p["selected"]]
    return {
        "feasible": True,
        "matched_photos": len(fits),
        "total_points": sum(f["points"] for f in fits),
        "maximum_offset_mm": max((f["maximum_offset_mm"] for f in fits), default=None),
        "maximum_residual_mm": max((f["max_residual_mm"] for f in fits), default=None),
        "maximum_agreement_mm": max((f["rail_agreement_mm"] for f in fits), default=None),
        "maximum_rail_shift_mm": max((abs(f["rail_offset_mm"]) for f in fits), default=None),
        "photos": photos,
    }


def _build_chain_incoming(photo_results, photos_raw, raw, front_cal, back_cal,
                          min_layer_points, tolerance):
    """Match adjacent/skipped captures directly, allowing marker turnover."""
    n = len(photos_raw)
    incoming: list[list[dict]] = []
    for j, photo in enumerate(photos_raw):
        info = _build_photo_candidates(
            j, photo, raw, front_cal, back_cal, None, photo, j,
            min_layer_points, tolerance)
        info["time"] = _time_seconds(photo, j, raw.get("fps"))
        edges = [{"from": None, "candidate": c} for c in info["candidates"]]
        incoming.append(edges)

    order = sorted(range(n), key=lambda i: (photo_results[i].get("take") or "",
                                            photo_results[i]["order"], i))
    for pos_j, j in enumerate(order):
        for i in order[:pos_j]:
            if (photo_results[j].get("take") or None) != (photo_results[i].get("take") or None):
                continue
            fit = _build_photo_candidates(
                j, photos_raw[j], raw, front_cal, back_cal, None, photos_raw[i], i,
                min_layer_points, tolerance)
            for cand in fit["candidates"]:
                incoming[j].append({"from": i, "candidate": cand})
    return incoming


def _solve_chain_data(incoming, photo_results, minimum, raw, cost_limit=None):
    n = len(photo_results)
    order = sorted(range(n), key=lambda i: (photo_results[i].get("take") or "",
                                            photo_results[i]["order"], i))
    k_target = max(1, min(minimum, n))
    states: dict[tuple[int, int, int], dict] = {}
    for j in order:
        for eidx, edge in enumerate(incoming[j]):
            cand = edge["candidate"]
            if cost_limit is not None and cand["maximum_offset_mm"] > cost_limit + 1e-9:
                continue
            if edge["from"] is None:
                key = (1, j, eidx)
                states[key] = {"points": cand["points"], "actual_count": 1,
                               "max_offset": cand["maximum_offset_mm"], "position": 0.0,
                               "max_rail_shift": 0.0, "pred": None}
                continue
            i = edge["from"]
            speed_ok, _, _ = _speed_allowed(
                photo_results[i], photo_results[j],
                {"rail_offset_mm": 0.0},
                {"rail_offset_mm": cand["rail_offset_mm"]}, raw)
            if not speed_ok:
                continue
            for peidx in range(len(incoming[i])):
                for k in range(1, k_target + 1):
                    old = states.get((k, i, peidx))
                    if old is None:
                        continue
                    count = old["actual_count"] + 1
                    nk = min(k_target, k + 1)
                    position = old["position"] + cand["rail_offset_mm"]
                    new_key = (nk, j, eidx)
                    value = {
                        "points": old["points"] + cand["points"],
                        "actual_count": count,
                        "max_offset": max(old["max_offset"], cand["maximum_offset_mm"]),
                        "position": position,
                        "max_rail_shift": max(old["max_rail_shift"], abs(position)),
                        "pred": (k, i, peidx),
                    }
                    current = states.get(new_key)
                    score = (value["points"], -value["max_offset"],
                             -value["max_rail_shift"], value["actual_count"])
                    old_score = None if current is None else (
                        current["points"], -current["max_offset"],
                        -current["max_rail_shift"], current["actual_count"])
                    if current is None or score > old_score:
                        states[new_key] = value

    terminals = [(key, value) for key, value in states.items()
                 if key[0] == k_target and value["actual_count"] >= minimum]
    if not terminals:
        return None
    key, best = max(terminals, key=lambda item: (
        item[1]["points"], -item[1]["max_offset"], -item[1]["max_rail_shift"],
        item[1]["actual_count"]))
    chain = []
    while key is not None:
        k, j, eidx = key
        state = states[key]
        chain.append((j, eidx, state))
        key = state["pred"]
    chain.reverse()
    chosen = {j: (eidx, state) for j, eidx, state in chain}
    photos = []
    for p in photo_results:
        row = {k: v for k, v in p.items() if k != "candidates"}
        if p["index"] not in chosen:
            row.update(selected=False, matched=False, fit=None)
        else:
            eidx, state = chosen[p["index"]]
            edge = incoming[p["index"]][eidx]
            fit = dict(edge["candidate"])
            fit["rail_delta_mm"] = fit["rail_offset_mm"]
            fit["rail_offset_mm"] = state["position"]
            row["statuses"] = {"fit": "selected adjacent-chain fit"}
            row.update(selected=True, matched=True, fit=fit)
        photos.append(row)
    fits = [p["fit"] for p in photos if p["selected"]]
    return {
        "feasible": True,
        "mode": "adjacent_chain",
        "matched_photos": len(fits),
        "total_points": sum(f["points"] for f in fits),
        "maximum_offset_mm": max((f["maximum_offset_mm"] for f in fits), default=None),
        "maximum_residual_mm": max((f["max_residual_mm"] for f in fits), default=None),
        "maximum_agreement_mm": max((f["rail_agreement_mm"] for f in fits), default=None),
        "maximum_rail_shift_mm": max((abs(f["rail_offset_mm"]) for f in fits), default=None),
        "photos": photos,
    }


def _solve_chain(photo_results, photos_raw, raw, front_cal, back_cal,
                 min_layer_points, tolerance, minimum, cost_limit=None):
    incoming = _build_chain_incoming(photo_results, photos_raw, raw, front_cal, back_cal,
                                    min_layer_points, tolerance)
    return _solve_chain_data(incoming, photo_results, minimum, raw, cost_limit)


def _prefix_ruler(raw: dict, prefix: str):
    value = raw.get(f"{prefix}_ruler") or raw.get(f"ruler_{prefix}")
    if isinstance(value, dict):
        return value
    start = _first(raw, (f"{prefix}_ruler_start", f"ruler_{prefix}_start", f"{prefix}_scale_start"))
    end = _first(raw, (f"{prefix}_ruler_end", f"ruler_{prefix}_end", f"{prefix}_scale_end"))
    mm = _first(raw, (f"{prefix}_ruler_millimeters", f"{prefix}_ruler_mm",
                      f"ruler_{prefix}_millimeters", f"{prefix}_millimeters"))
    if start is not None and end is not None and mm is not None:
        return {"start": start, "end": end, "millimeters": mm}
    return value


def plan_rail_fit(raw: dict, *, aspect: float = 1.0) -> dict:
    if isinstance(raw, list):
        raw = {"photos": raw}
    raw = document(raw, "rail fit input") if not isinstance(raw, dict) else raw
    photos_raw = collect_photos(raw)
    if not photos_raw:
        photos_raw = _long_observation_photos(raw)
    if not photos_raw:
        raise StudioError("Add photo fits with front_points and back_points")
    fps = raw.get("fps")
    fps_value = number(fps, "frames per second", 0.01, 240, None) if fps not in (None, "") else None
    axis = parse_rail_axis(raw.get("rail_direction", "x"), aspect)
    front_cal = Calibration.parse(_prefix_ruler(raw, "front"), aspect=aspect, raw=raw, prefix="front")
    back_cal = Calibration.parse(_prefix_ruler(raw, "back"), aspect=aspect, raw=raw, prefix="back")
    common = Calibration.parse(raw.get("ruler"), aspect=aspect, raw=raw)
    rulers = raw.get("rulers")
    if isinstance(rulers, dict):
        front_cal = front_cal or Calibration.parse(rulers.get("front"), aspect=aspect, raw=raw)
        back_cal = back_cal or Calibration.parse(rulers.get("back") or rulers.get("rear"), aspect=aspect, raw=raw)
    if front_cal is None:
        front_cal = common
    if back_cal is None:
        back_cal = common
    for side, current in (("front", front_cal), ("back", back_cal)):
        if current is not None:
            continue
        for photo in photos_raw:
            ruler_value = _layer_bundle(photo, side).get("ruler")
            if ruler_value:
                parsed = Calibration.parse(ruler_value, aspect=aspect, raw=raw)
                if parsed is not None:
                    if side == "front":
                        front_cal = parsed
                    else:
                        back_cal = parsed
                    break
    if front_cal is None or back_cal is None:
        raise StudioError("Provide physical rulers for both layers")
    # Apply corrected rail axis after construction.
    object.__setattr__(front_cal, "rail_x", axis[0])
    object.__setattr__(front_cal, "rail_y", axis[1])
    object.__setattr__(back_cal, "rail_x", axis[0])
    object.__setattr__(back_cal, "rail_y", axis[1])

    min_layer_points = whole(raw.get("minimum_points_per_layer",
                                     raw.get("min_points_per_layer", raw.get("minimum_points", 2))),
                             "minimum points per layer", 2, 30, 2)
    tolerance = number(raw.get("point_tolerance_px", raw.get("tolerance", 3.0)),
                       "point tolerance", 0.001, 500, 3.0)
    minimum_photos = whole(raw.get("minimum_photos", raw.get("min_photos",
                            raw.get("minimum_matches", raw.get("minimum_shots", 1)))),
                           "minimum matched photos", 0, 100_000, 1)
    reference = raw.get("reference", raw.get("baseline", raw.get("base", raw.get("reference_frame"))))
    explicit_reference = reference is not None
    ref_index = 0
    if reference is not None:
        match = [i for i, p in enumerate(photos_raw) if _photo_id(p, i) == str(reference)]
        if match:
            ref_index = match[0]
        else:
            try:
                candidate = int(reference)
                match = [i for i, p in enumerate(photos_raw)
                         if _order_value(p, i) == candidate or p.get("frame") == candidate]
                if match:
                    ref_index = match[0]
            except (TypeError, ValueError):
                pass
    reference_photo = photos_raw[ref_index]
    photo_results = []
    for i, photo in enumerate(photos_raw):
        row = _build_photo_candidates(i, photo, raw, front_cal, back_cal,
                                       str(reference), reference_photo, ref_index,
                                       min_layer_points, tolerance)
        row["time"] = _time_seconds(photo, i, fps_value)
        photo_results.append(row)

    use_chain = (not explicit_reference or raw.get("match_adjacent") is True or
                 raw.get("chain") == "adjacent" or raw.get("matching") == "adjacent")
    chain_incoming = None
    if use_chain:
        chain_incoming = _build_chain_incoming(
            photo_results, photos_raw, raw, front_cal, back_cal,
            min_layer_points, tolerance)

        def solve(cost=None):
            return _solve_chain_data(chain_incoming, photo_results, minimum_photos, raw, cost)
    else:
        def solve(cost=None):
            return _solve(photo_results, minimum_photos, raw, cost)

    points_plan = solve()
    if points_plan is None:
        points_plan = {"feasible": False, "matched_photos": 0, "total_points": 0,
                       "maximum_offset_mm": None, "photos": [
                           {k: v for k, v in p.items() if k != "candidates"} for p in photo_results],
                       "reason": "No route satisfies the minimum photo count and speed limit"}
    points_plan.update(key="max_points",
                       label="Keep the most photographed marks",
                       objective="maximize retained real points")

    # Bottleneck search over all candidate offsets.
    if use_chain:
        offsets = sorted({c["candidate"]["maximum_offset_mm"]
                          for edges in chain_incoming for c in edges})
    else:
        offsets = sorted({c["maximum_offset_mm"] for p in photo_results for c in p["candidates"]})
    offset_plan = None
    if offsets and solve(offsets[-1]) is not None:
        low, high = 0, len(offsets) - 1
        while low < high:
            mid = (low + high) // 2
            if solve(offsets[mid]) is not None:
                high = mid
            else:
                low = mid + 1
        offset_plan = solve(offsets[low])
    if offset_plan is None:
        offset_plan = {"feasible": False, "matched_photos": 0, "total_points": 0,
                       "maximum_offset_mm": None, "photos": points_plan["photos"],
                       "reason": "No offset-limited route satisfies the minimum photo count"}
    offset_plan.update(key="min_offset",
                       label="Make the maximum fit offset smallest",
                       objective="minimize maximum correspondence offset")

    selected_key = raw.get("strategy", raw.get("objective", raw.get("adopt")))
    adopted = None
    if selected_key in ("points", "max_points", "preserve_points", "cardinality"):
        adopted = points_plan
    elif selected_key in ("offset", "min_offset", "minimum_offset", "bottleneck"):
        adopted = offset_plan
    comparison = {
        "minimum_photos": minimum_photos,
        "photo_count": len(photos_raw),
        "matching": "baseline" if explicit_reference else "adjacent chain",
        "reference": _photo_id(reference_photo, ref_index) if explicit_reference else None,
        "front_mm_per_pixel": front_cal.mm_per_pixel,
        "back_mm_per_pixel": back_cal.mm_per_pixel,
        "max_points_feasible": points_plan["feasible"],
        "min_offset_feasible": offset_plan["feasible"],
        "adopted": adopted["key"] if adopted else None,
    }
    rows = []
    for plan in (points_plan, offset_plan):
        for photo in plan["photos"]:
            fit = photo.get("fit") or {}
            rows.append({
                "strategy": plan["key"], "photo": photo["photo"], "take": photo.get("take"),
                "selected": photo.get("selected", False), "matched": photo["matched"],
                "front_points": photo.get("front_point_count"),
                "back_points": photo.get("back_point_count"),
                "rail_mm": None if not fit else round(fit["rail_offset_mm"], 4),
                "points_used": fit.get("points"),
                "offset_mm": None if not fit else round(fit["maximum_offset_mm"], 4),
                "status": "; ".join(photo.get("statuses", {}).values()) or "ok",
            })
    plans = {"max_points": points_plan, "min_offset": offset_plan,
             # Descriptive aliases used by different callers/tests.
             "preserve_points": points_plan, "minimum_offset": offset_plan,
             "points": points_plan, "offset": offset_plan}
    return {"summary": comparison, "rows": rows,
            "columns": ["strategy", "photo", "take", "selected", "front_points",
                        "back_points", "points_used", "rail_mm", "offset_mm", "status"],
            "plans": plans,
            "strategies": [points_plan, offset_plan],
            "point_plan": points_plan,
            "offset_plan": offset_plan,
            "best_points": points_plan,
            "best_offset": offset_plan,
            "comparison": [
                {"strategy": "max_points", "matched_photos": points_plan["matched_photos"],
                 "total_points": points_plan["total_points"],
                 "maximum_offset_mm": points_plan["maximum_offset_mm"],
                 "feasible": points_plan["feasible"]},
                {"strategy": "min_offset", "matched_photos": offset_plan["matched_photos"],
                 "total_points": offset_plan["total_points"],
                 "maximum_offset_mm": offset_plan["maximum_offset_mm"],
                 "feasible": offset_plan["feasible"]},
            ],
            "adopted": adopted}


# Descriptive entry-point aliases.
compare_plans = plan_rail_fit
plan_camera_fit = plan_rail_fit
plan_multi_photo_fit = plan_rail_fit
rail_fit_plan = plan_rail_fit
