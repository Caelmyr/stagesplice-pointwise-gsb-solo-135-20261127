"""Exposure-hold planning and GIF centisecond scheduling.

The paper frames and their order are fixed; only how long each frame sits is
planned here.  Every timeline frame owns one actual duration (milliseconds in
the continuous plan, centiseconds for a GIF export).  Action segments on
different layers therefore share the duration of any frame they overlap.

Two plans are always compared:

* ``keep``    - move as little as possible from the frame-rate holds;
* ``smooth``  - minimise the sum of duration changes between neighbours.

The GIF scheduler works in the only time unit a GIF file can store:
centiseconds.  Rounding remainder ("residual") is placed on unlocked frames
only.  Infeasible requests raise :class:`~stagesplice.model.StudioError`
messages that name the blocking frame, beat or action segment.
"""

from __future__ import annotations

import math

import numpy as np
from scipy.optimize import linprog

from .model import StudioError, document, list_value, number

GIF_HARD_FLOOR_CS = 2          # Pillow's historical 20 ms floor
GIF_DELAY_MAX_CS = 65535       # unsigned 16 bit GIF delay
DEFAULT_INSPECT_CS = 50        # .5 s when a marked frame asks to be readable

_KEEP_KEYS = ("keep", "change", "min-change", "min_change", "preserve", "least-change")
_SMOOTH_KEYS = ("smooth", "variation", "tv", "total-variation", "least-variation")


# ---------------------------------------------------------------------------
# Small input helpers
# ---------------------------------------------------------------------------

def _pick(raw, *names, default=None):
    if not isinstance(raw, dict):
        return default
    for name in names:
        value = raw.get(name)
        if value not in (None, ""):
            return value
    return default


def _num(value, name, low=0.0, high=1e9, default=None):
    if value in (None, ""):
        return default
    if isinstance(value, bool):
        raise StudioError(f"{name} must be a number")
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError) as error:
        raise StudioError(f"{name} must be a number") from error
    if not math.isfinite(result) or result < low or result > high:
        raise StudioError(f"{name} must be between {low:g} and {high:g}")
    return result


def time_to_ms(raw, *second_keys, ms_keys=(), cs_keys=(), name="time", default=None):
    """Read a time value accepting seconds (canonical), ms or centiseconds."""
    value = _pick(raw, *second_keys) if second_keys else None
    if value is not None:
        return _num(value, name, 0.0, 24 * 3600.0) * 1000.0
    value = _pick(raw, *ms_keys) if ms_keys else None
    if value is not None:
        return _num(value, name, 0.0, 24 * 3600.0 * 1000.0)
    value = _pick(raw, *cs_keys) if cs_keys else None
    if value is not None:
        return _num(value, name, 0.0, 24 * 3600.0 * 100.0) * 10.0
    return default


def _frame_list(first, last):
    return list(range(int(first), int(last) + 1))


def parse_frame_set(value, scene_first=None, scene_last=None):
    """Accept lists, comma strings or {frame: cs} mappings as a frame set."""
    if value in (None, ""):
        return set()
    if isinstance(value, dict):
        items = list(value.keys())
    elif isinstance(value, str):
        items = [part.strip() for part in value.replace(";", ",").split(",") if part.strip()]
    elif isinstance(value, (int, float)):
        items = [value]
    else:
        items = list(value)
    frames = set()
    for item in items:
        try:
            frame = int(item)
        except (TypeError, ValueError) as error:
            raise StudioError(f"Frame numbers must be whole numbers, got {item!r}") from error
        if scene_first is not None and not scene_first <= frame <= scene_last:
            raise StudioError(f"Frame {frame} is outside the shot ({scene_first}–{scene_last})")
        frames.add(frame)
    return frames


def parse_fixed_durations(value):
    """Locked durations may arrive as {frame: cs-or-ms} or a frame list."""
    fixed = {}
    if isinstance(value, dict):
        for frame, duration in value.items():
            fixed[int(frame)] = duration
    return fixed


def _entry_value(item, unit="s"):
    if unit == "cs":
        return float(_pick(item, "cs", "duration_cs", "delay_cs"))
    if unit == "ms":
        return float(_pick(item, "ms", "duration_ms"))
    value = _pick(item, "seconds", "s", "time", "duration", "hold")
    if value is not None:
        return float(value) * 1000.0
    ms = _pick(item, "ms", "duration_ms")
    if ms is not None:
        return float(ms)
    cs = _pick(item, "cs", "duration_cs")
    return float(cs) * 10.0 if cs is not None else None


# ---------------------------------------------------------------------------
# Segment / beat normalisation
# ---------------------------------------------------------------------------

def parse_segments(raw, *, first, last):
    rows = _pick(raw, "segments", "actions", "ranges", "holds_input", default=[])
    if rows in (None, ""):
        rows = []
    if isinstance(rows, dict):
        flattened = []
        for key, value in rows.items():
            if isinstance(value, (list, tuple)):
                for item in value:
                    if isinstance(item, dict) and item.get("layer") in (None, "") and not str(key).isdigit():
                        item = {**item, "layer": key}
                    flattened.append(item)
            elif isinstance(value, dict):
                entry = dict(value)
                entry.setdefault("layer", key)
                flattened.append(entry)
        rows = flattened
    rows = list_value(rows, "action segments", 240, 0)
    segments = []
    for index, row in enumerate(rows, 1):
        row = document(row, f"action segment {index}")
        start = _num(_pick(row, "start", "first", "start_frame", "from"),
                     f"segment {index} first frame", first, last)
        end = _num(_pick(row, "end", "last", "end_frame", "to", "stop"),
                   f"segment {index} last frame", first, last)
        start, end = int(start), int(end)
        if end < start:
            start, end = end, start
        target_ms = row.get("target_ms")
        if target_ms is None:
            target_ms = time_to_ms(
                row, "seconds", "total_seconds", "total", "duration_seconds",
                "hold_seconds", "dwell_seconds", "target_seconds", "time",
                ms_keys=("total_ms", "duration_ms", "milliseconds"),
                cs_keys=("total_cs", "duration_cs", "centiseconds"),
                name=f"segment {index} total hold time")
        tolerance_ms = row.get("tolerance_ms")
        if tolerance_ms is None:
            tolerance_ms = time_to_ms(
                row, "tolerance_seconds", "tolerance",
                ms_keys=("tolerance_ms",), cs_keys=("tolerance_cs",),
                name=f"segment {index} tolerance", default=0.0)
        segments.append({
            "index": index,
            "id": _pick(row, "id", "key", default=f"segment-{index}"),
            "layer": _pick(row, "layer", "layer_id", "layer_name"),
            "layer_name": _pick(row, "layer_name"),
            "label": _pick(row, "label", "name", "title"),
            "start": start,
            "end": end,
            "target_ms": target_ms,
            "tolerance_ms": tolerance_ms or 0.0,
        })
    return segments


def parse_beats(raw):
    rows = _pick(raw, "beats", "beat_points", "cues", "hit_points", "marks_time", default=[])
    if rows in (None, ""):
        rows = []
    if isinstance(rows, dict):
        rows = [dict(value, frame=key) if isinstance(value, dict) else {"frame": key, "seconds": value}
                for key, value in rows.items()]
    rows = list_value(rows, "beat points", 240, 0)
    beats = []
    for index, row in enumerate(rows, 1):
        if isinstance(row, (int, float)):
            raise StudioError("Give each beat as a frame and a time")
        row = document(row, f"beat {index}")
        frame = int(_num(_pick(row, "frame", "at_frame", "f"), f"beat {index} frame"))
        at_ms = time_to_ms(
            row, "seconds", "time", "at", "time_seconds", "offset_seconds",
            ms_keys=("ms", "time_ms", "milliseconds"),
            cs_keys=("cs", "time_cs", "centiseconds"),
            name=f"beat at frame {frame}")
        if at_ms is None:
            raise StudioError(f"Beat at frame {frame} needs a time in seconds")
        tol_ms = time_to_ms(
            row, "tolerance_seconds", "tolerance",
            ms_keys=("tolerance_ms",), cs_keys=("tolerance_cs",),
            name=f"beat {frame} tolerance")
        beats.append({"frame": frame, "at_ms": at_ms,
                      "tol_ms": tol_ms, "label": _pick(row, "label", "name")})
    beats.sort(key=lambda item: item["frame"])
    return beats


def normalize_objective(value):
    key = str(value or "keep").strip().lower().replace("_", "-")
    if key in _KEEP_KEYS or key in ("minimal-change", "least-change"):
        return "keep"
    if key in _SMOOTH_KEYS or "smooth" in key or "variation" in key:
        return "smooth"
    if key in ("both", "compare", "all", ""):
        return "both"
    return "keep"


# ---------------------------------------------------------------------------
# Feasibility diagnostics
# ---------------------------------------------------------------------------

class HoldInfeasible(StudioError):
    """Raised with a blocker descriptor when no timing can satisfy the request."""

    def __init__(self, message, blocker):
        super().__init__(message)
        self.blocker = blocker


def _frame_span_text(frames, lo_idx, hi_idx):
    """Actual frame numbers covered by indices [lo_idx, hi_idx)."""
    if hi_idx <= lo_idx:
        return f"frame {frames[lo_idx]}" if 0 <= lo_idx < len(frames) else "the passage"
    lo = frames[lo_idx]
    hi = frames[min(hi_idx - 1, len(frames) - 1)]
    return f"frames {lo}–{hi}" if hi > lo else f"frame {lo}"


def _minimum_vector(n, min_ms):
    if isinstance(min_ms, dict):
        return np.array([float(min_ms.get(i, min_ms.get(str(i), 0.0))) for i in range(n)], dtype=float)
    if isinstance(min_ms, (list, tuple, np.ndarray)):
        values = list(min_ms)
        if len(values) != n:
            raise StudioError("The per-frame minimum list must cover every planned frame")
        return np.asarray(values, dtype=float)
    return np.full(n, float(min_ms or 0.0), dtype=float)


def preflight(first, last, *, segments, beats, total_ms, minima, frames=None):
    """Bound-based checks that produce precise frame/segment blocker messages."""
    frames = frames or _frame_list(first, last)
    index = {frame: i for i, frame in enumerate(frames)}
    n = len(frames)
    low = _minimum_vector(n, minima)
    eps = 1e-6

    for seg in segments:
        if seg["target_ms"] is None:
            continue
        i0, i1 = index[seg["start"]], index[seg["end"]] + 1
        need = float(low[i0:i1].sum())
        if seg["target_ms"] + eps < need - float(seg.get("tolerance_ms") or 0.0):
            who = seg.get("label") or (f"on layer {seg['layer']}" if seg.get("layer") else "")
            raise HoldInfeasible(
                f"Action segment {seg['start']}–{seg['end']}{(' (' + str(who) + ')') if who else ''} "
                f"wants {seg['target_ms'] / 1000:.2f} s, but {i1 - i0} frame(s) at the minimum hold "
                f"need at least {need / 1000:.2f} s. The segment is blocked; lower the minimum or "
                f"raise its total.",
                {"kind": "segment", "segment": seg.get("id", f"{seg['start']}-{seg['end']}"),
                 "start": seg["start"], "end": seg["end"],
                 "frames": [seg["start"], seg["end"]], "minimum_ms": need,
                 "target_ms": seg["target_ms"]})

    if total_ms is not None and total_ms + eps < float(low.sum()):
        raise HoldInfeasible(
            f"The whole passage ({frames[0]}–{frames[-1]}) wants {total_ms / 1000:.2f} s but "
            f"{n} frame(s) at the minimum hold need {float(low.sum()) / 1000:.2f} s. "
            f"Frame {frames[-1]} and the total duration block the export.",
            {"kind": "total", "first": frames[0], "last": frames[-1],
             "frame": frames[-1], "minimum_ms": float(low.sum()), "target_ms": total_ms})

    # Beat spacing checks, with an implicit t=0 at the first planned frame.
    boundaries = [(frames[0], 0.0, 0.0, None)]
    for beat in beats:
        if beat["frame"] not in index:
            raise HoldInfeasible(
                f"Beat at frame {beat['frame']} is outside the planned span "
                f"{frames[0]}–{frames[-1]}.",
                {"kind": "beat", "frame": beat["frame"]})
        boundaries.append((beat["frame"], beat["at_ms"], beat.get("tol_ms") or 0.0, beat))
    boundaries.sort(key=lambda item: (index[item[0]], item[1]))
    for (f1, t1, _, _), (f2, t2, tol2, beat) in zip(boundaries, boundaries[1:]):
        a, b = index[f1], index[f2]
        need = float(low[a:b].sum())
        gap = t2 - t1
        if gap < -eps:
            raise HoldInfeasible(
                f"Beat at frame {f2} is timed before the earlier point at frame {f1}; "
                f"beat frame {f2} blocks the plan.",
                {"kind": "beat", "frame": f2, "other_frame": f1})
        if gap + tol2 + eps < need:
            span_text = _frame_span_text(frames, a, b)
            raise HoldInfeasible(
                f"Beat at frame {f2} ({t2 / 1000:.2f} s) leaves only {gap / 1000:.2f} s after "
                f"frame {f1}, but {span_text} need at least {need / 1000:.2f} s at the minimum "
                f"hold. Beat frame {f2} (with {span_text}) blocks the plan.",
                {"kind": "beat", "frame": f2, "after_frame": f1,
                 "frames": [frames[a], frames[max(a, b - 1)]],
                 "minimum_ms": need, "available_ms": gap})
    return index


# ---------------------------------------------------------------------------
# Linear-programming solver
# ---------------------------------------------------------------------------

def _constraint_rows(frames, index, *, segments, beats, total_ms):
    n = len(frames)
    rows = []  # (coeffs, rhs, descriptor)

    def blank():
        return np.zeros(n, dtype=float)

    for seg in segments:
        if seg["target_ms"] is None:
            continue
        coeff = blank()
        i0, i1 = index[seg["start"]], index[seg["end"]] + 1
        coeff[i0:i1] = 1.0
        rows.append((coeff, float(seg["target_ms"]), {"kind": "segment", **seg}))

    for beat in beats:
        coeff = blank()
        k = index[beat["frame"]]
        coeff[:k] = 1.0
        rows.append((coeff, float(beat["at_ms"]), {"kind": "beat", **beat}))

    if total_ms is not None:
        rows.append((np.ones(n), float(total_ms), {"kind": "total"}))
    return rows


def _solve_objective(kind, eq_rows, low, baseline):
    """Lexicographic L1 solve.

    ``keep`` minimises total change from the frame-rate holds first and
    adjacent variation second; ``smooth`` reverses that order.  Returns
    durations in ms or ``None`` when infeasible.
    """
    n = len(low)
    z_count = max(0, n - 1)
    ia, iz = n, 2 * n
    size = iz + z_count
    upper = 600_000.0
    bounds = [(float(low[i]), upper) for i in range(n)]
    bounds += [(0.0, None)] * n
    bounds += [(0.0, None)] * z_count

    ub_rows, ub_rhs = [], []
    for i in range(n):
        row1 = np.zeros(size)
        row1[i], row1[ia + i] = 1.0, -1.0
        ub_rows.append(row1); ub_rhs.append(baseline[i])
        row2 = np.zeros(size)
        row2[i], row2[ia + i] = -1.0, -1.0
        ub_rows.append(row2); ub_rhs.append(-baseline[i])
    for i in range(z_count):
        row1 = np.zeros(size)
        row1[i], row1[i + 1], row1[iz + i] = -1.0, 1.0, -1.0
        ub_rows.append(row1); ub_rhs.append(0.0)
        row2 = np.zeros(size)
        row2[i], row2[i + 1], row2[iz + i] = 1.0, -1.0, -1.0
        ub_rows.append(row2); ub_rhs.append(0.0)
    A_ub = np.vstack(ub_rows)
    b_ub = np.array(ub_rhs)

    m = len(eq_rows)
    if m:
        Aeq = np.zeros((m, size))
        Aeq[:, :n] = np.vstack([row[0] for row in eq_rows])
        beq = np.array([row[1] for row in eq_rows], dtype=float)
    else:
        Aeq, beq = None, None

    change_vec = np.zeros(size); change_vec[ia:ia + n] = 1.0
    smooth_vec = np.zeros(size)
    if z_count:
        smooth_vec[iz:iz + z_count] = 1.0
    primary = change_vec if kind == "keep" else smooth_vec

    result = linprog(primary, A_ub=A_ub, b_ub=b_ub, A_eq=Aeq, b_eq=beq,
                     bounds=bounds, method="highs")
    if not result.success or result.x is None:
        return None
    durations = np.maximum(low, result.x[:n])
    return durations


def _elastic_diagnosis(eq_rows, low):
    """Find the equality that cannot be met with the least violation."""
    n = len(low)
    m = len(eq_rows)
    if m == 0:
        return None
    # Variables d[n], plus p_m, q_m (positive/negative violation per row).
    size = n + 2 * m
    c = np.zeros(size)
    c[n:] = 1.0
    Aeq = np.zeros((m, size))
    beq = np.zeros(m)
    for r, (coeff, rhs, _desc) in enumerate(eq_rows):
        Aeq[r, :n] = coeff
        Aeq[r, n + r] = -1.0          # -p
        Aeq[r, n + m + r] = 1.0       # +q
        beq[r] = rhs
    bounds = [(float(low[i]), 600_000.0) for i in range(n)] + [(0.0, None)] * (2 * m)
    result = linprog(c, A_eq=Aeq, b_eq=beq, bounds=bounds, method="highs")
    if not result.success or result.x is None:
        return {"kind": "unknown", "message": "The hold constraints cannot all be satisfied."}
    worst = None
    for r, (_c, _rhs, desc) in enumerate(eq_rows):
        violation = float(result.x[n + r] + result.x[n + m + r])
        if violation > 1e-4 and (worst is None or violation > worst[0]):
            worst = (violation, desc)
    if worst is None:
        return None
    desc = worst[1]
    kind = desc.get("kind")
    if kind == "segment":
        return {"kind": "segment", "start": desc["start"], "end": desc["end"],
                "segment": desc.get("id"),
                "message": f"Action segment {desc['start']}–{desc['end']} cannot hit its requested "
                           f"total alongside the other segments and beat points."}
    if kind == "beat":
        return {"kind": "beat", "frame": desc["frame"],
                "message": f"Beat frame {desc['frame']} cannot land at {desc['at_ms'] / 1000:.2f} s "
                           f"with the other constraints and minimum holds."}
    return {"kind": "total",
            "message": "The whole-passage duration cannot be met together with the segments and beats."}


# ---------------------------------------------------------------------------
# Plan construction / reporting
# ---------------------------------------------------------------------------

def variation_ms(durations):
    values = list(durations)
    return float(sum(abs(b - a) for a, b in zip(values, values[1:])))


def change_ms(durations, baseline):
    return float(sum(abs(d - b) for d, b in zip(durations, baseline)))


def _rows_for(frames, durations, baseline, *, index, segments, beats, locked, inspect):
    beat_by_index = {}
    for beat in beats:
        beat_by_index.setdefault(index[beat["frame"]], []).append(beat)
    seg_membership = {frame: [] for frame in frames}
    for seg in segments:
        for f in range(seg["start"], seg["end"] + 1):
            if f in index:
                seg_membership[f].append(seg.get("id", f"{seg['start']}-{seg['end']}"))
    prefix = 0.0
    rows = []
    for i, frame in enumerate(frames):
        duration = float(durations[i])
        row = {
            "frame": frame,
            "seconds": round(duration / 1000.0, 6),
            "ms": round(duration, 3),
            "cs": int(round(duration / 10.0)),
            "baseline_ms": round(float(baseline[i]), 3),
            "change_ms": round(duration - float(baseline[i]), 3),
            "adjacent_delta_ms": round(duration - float(durations[i - 1]), 3) if i else 0.0,
            "onset_seconds": round(prefix / 1000.0, 6),
            "end_seconds": round((prefix + duration) / 1000.0, 6),
            "locked": frame in locked,
            "inspect": frame in inspect,
            "segments": seg_membership.get(frame, []),
            "beat": beat_by_index.get(i, [{}])[0].get("at_ms") / 1000.0 if i in beat_by_index else None,
        }
        rows.append(row)
        prefix += duration
    return rows


def build_hold_plan(*, first, last, fps=12.0, segments=(), beats=(),
                    total_ms=None, min_ms=0.0, baseline_ms=None,
                    locked=(), inspect_frames=(), inspect_min_ms=None,
                    beat_tol_ms=None, total_tol_ms=None, objective="both",
                    include_gif=True):
    """Solve and compare the two hold plans.

    Returns a JSON-serialisable dict.  Raises :class:`HoldInfeasible` with a
    precise blocker when bound checks or the solver prove impossibility.
    """
    first, last = int(first), int(last)
    if last < first:
        raise StudioError("The planning span must have its first frame before its last frame")
    frames = _frame_list(first, last)
    index = {frame: i for i, frame in enumerate(frames)}
    n = len(frames)

    segments = list(segments or [])
    beats = list(beats or [])
    locked = parse_frame_set(locked) if not isinstance(locked, set) else set(locked)
    inspect = parse_frame_set(inspect_frames) if not isinstance(inspect_frames, set) else set(inspect_frames)
    locked = {f for f in locked if f in index}
    inspect = {f for f in inspect if f in index}

    frame_step = 1000.0 / float(fps)
    if baseline_ms is None:
        baseline = np.full(n, frame_step)
    elif isinstance(baseline_ms, dict):
        baseline = np.array([float(baseline_ms.get(f, baseline_ms.get(str(f), frame_step))) for f in frames])
    else:
        values = list(baseline_ms)
        if len(values) == n:
            baseline = np.asarray(values, dtype=float)
        elif len(values) == last - first + 1:
            baseline = np.asarray(values, dtype=float)
        else:
            baseline = np.full(n, frame_step)

    minima = _minimum_vector(n, min_ms if min_ms is not None else 0.0)
    if inspect_min_ms:
        for frame in inspect:
            minima[index[frame]] = max(minima[index[frame]], float(inspect_min_ms))

    # Beat-level default tolerances.
    if beat_tol_ms is not None:
        for beat in beats:
            if not beat.get("tol_ms"):
                beat["tol_ms"] = float(beat_tol_ms)

    preflight(first, last, segments=segments, beats=beats, total_ms=total_ms, minima=minima, frames=frames)
    eq_rows = _constraint_rows(frames, index, segments=segments, beats=beats, total_ms=total_ms)

    solutions = {}
    for kind in ("keep", "smooth"):
        durations = _solve_objective(kind, eq_rows, minima, baseline)
        if durations is None:
            blocker = _elastic_diagnosis(eq_rows, minima)
            if blocker is None:
                blocker = {"kind": "unknown",
                           "message": "The hold constraints cannot all be satisfied."}
            raise HoldInfeasible(blocker["message"], blocker)
        solutions[kind] = durations

    chosen = normalize_objective(objective)
    if chosen == "both":
        chosen = "keep"

    plans = {}
    for kind, durations in solutions.items():
        cs = [max(GIF_HARD_FLOOR_CS, int(round(d / 10.0))) for d in durations]
        segment_results = []
        for seg in segments:
            i0, i1 = index[seg["start"]], index[seg["end"]] + 1
            actual = float(durations[i0:i1].sum())
            segment_results.append({
                "id": seg.get("id"), "layer": seg.get("layer"),
                "layer_name": seg.get("layer_name"),
                "start": seg["start"], "end": seg["end"],
                "frames": i1 - i0,
                "target_seconds": round((seg.get("target_ms") or 0) / 1000.0, 4) or None,
                "actual_seconds": round(actual / 1000.0, 4),
                "target_ms": seg.get("target_ms"),
                "actual_ms": round(actual, 3),
                "error_ms": None if seg.get("target_ms") is None
                            else round(actual - seg["target_ms"], 3),
            })
        plans[kind] = {
            "key": kind,
            "title": "Minimal changes to existing holds" if kind == "keep"
                     else "Smallest adjacent-duration changes",
            "change_ms": round(change_ms(durations, baseline), 3),
            "variation_ms": round(variation_ms(durations), 3),
            "max_step_ms": round(max((abs(b - a) for a, b in zip(durations, durations[1:])), default=0.0), 3),
            "segments": segment_results,
            "durations_ms": {str(frame): round(float(durations[i]), 4) for i, frame in enumerate(frames)},
            "durations": [round(float(d), 4) for d in durations],
            "durations_cs": cs,
            "rows": _rows_for(frames, durations, baseline, index=index, segments=segments,
                              beats=beats, locked=locked, inspect=inspect),
        }

    selected_durations = solutions[chosen]
    gif_report = None
    if include_gif:
        rounded_min = np.maximum(np.ceil(minima / 10.0).astype(int), GIF_HARD_FLOOR_CS)
        if len(set(int(v) for v in rounded_min)) == 1:
            min_cs_arg = int(rounded_min[0])
        else:
            min_cs_arg = {frame: int(rounded_min[i]) for i, frame in enumerate(frames)}
        gif_report = schedule_gif(
            frames,
            target_ms={frame: float(selected_durations[i]) for i, frame in enumerate(frames)},
            min_cs=min_cs_arg,
            locked=locked, inspect_frames=inspect, inspect_min_cs=(
                max(GIF_HARD_FLOOR_CS, int(math.ceil(inspect_min_ms / 10.0)))
                if inspect_min_ms else None),
            beats=beats, total_ms=total_ms, beat_tol_ms=beat_tol_ms, total_tol_ms=total_tol_ms,
            raise_on_error=False)

    top_rows = plans[chosen]["rows"]
    result = {
        "feasible": True,
        "selected": chosen,
        "frames": frames,
        "columns": ["frame", "seconds", "ms", "cs", "baseline_ms", "change_ms",
                    "adjacent_delta_ms", "onset_seconds", "end_seconds", "locked", "inspect"],
        "rows": top_rows,
        "plans": plans,
        "durations": plans[chosen]["durations"],
        "durations_ms": plans[chosen]["durations_ms"],
        "durations_cs": plans[chosen]["durations_cs"],
        "gif": gif_report,
        "blocked": None,
        "summary": {
            "frames": n,
            "span": [first, last],
            "segments": len([s for s in segments if s["target_ms"] is not None]),
            "beats": len(beats),
            "selected": chosen,
            "keep_change_ms": plans["keep"]["change_ms"],
            "keep_variation_ms": plans["keep"]["variation_ms"],
            "smooth_change_ms": plans["smooth"]["change_ms"],
            "smooth_variation_ms": plans["smooth"]["variation_ms"],
            "total_seconds": round(float(selected_durations.sum()) / 1000.0, 3),
            "gif_total_cs": sum(plans[chosen]["durations_cs"]),
        },
    }
    return result


def plan_from_raw(raw, *, first, last, fps=12.0):
    """Adapt a JSON tool/request body to :func:`build_hold_plan`."""
    raw = document(raw or {}, "hold plan")
    span = raw.get("span")
    if span not in (None, ""):
        if not isinstance(span, (list, tuple)) or len(span) != 2:
            raise StudioError("The planning span must be [first frame, last frame]")
        first = int(_num(span[0], "span first", first, last))
        last = int(_num(span[1], "span last", first, last))

    segments = parse_segments(raw, first=first, last=last)
    beats = parse_beats(raw)

    # If no explicit span, grow it to cover segments and beats.
    if raw.get("span") in (None, "") and (segments or beats):
        lo = min([first] + [s["start"] for s in segments] + [b["frame"] for b in beats])
        hi = max([last] + [s["end"] for s in segments] + [b["frame"] for b in beats])
        first, last = int(lo), int(hi)
        for seg in segments:
            if not first <= seg["start"] <= seg["end"] <= last:
                raise StudioError(f"Segment {seg['start']}–{seg['end']} is outside the span")

    total_ms = time_to_ms(
        raw, "total_seconds", "total_duration_seconds", "passage_seconds", "duration_seconds",
        "whole_seconds", "total", "duration",
        ms_keys=("total_ms", "duration_ms"), cs_keys=("total_cs", "duration_cs"),
        name="whole passage duration")
    min_ms = time_to_ms(
        raw, "minimum_seconds", "min_seconds", "min_hold_seconds", "minimum", "min_duration",
        "minimum_duration_seconds",
        ms_keys=("minimum_ms", "min_ms", "min_hold_ms"),
        cs_keys=("minimum_cs", "min_cs"),
        name="minimum per-frame hold", default=0.0)
    beat_tol_ms = time_to_ms(
        raw, "beat_tolerance_seconds", "tolerance_seconds", "tolerance",
        ms_keys=("beat_tolerance_ms", "tolerance_ms"),
        cs_keys=("beat_tolerance_cs", "tolerance_cs"),
        name="beat tolerance")
    total_tol_ms = time_to_ms(
        raw, "total_tolerance_seconds", "total_tolerance",
        ms_keys=("total_tolerance_ms",), cs_keys=("total_tolerance_cs",),
        name="total duration tolerance")
    inspect_min_ms = time_to_ms(
        raw, "inspect_seconds", "inspection_hold_seconds", "inspect_hold_seconds",
        "marked_hold_seconds",
        ms_keys=("inspect_ms", "inspect_hold_ms"), cs_keys=("inspect_cs", "inspect_minimum_cs"),
        name="inspection hold")

    locked = parse_frame_set(_pick(raw, "locked_frames", "locks", "pinned_frames", "fixed_frames"))
    inspect = parse_frame_set(_pick(raw, "inspect_frames", "marked_frames", "mark_frames",
                                    "check_frames", "inspection_frames", "protect_frames",
                                    "review_frames", "hold_frames", "step_frames", "stop_frames"))
    baseline = _pick(raw, "baseline_ms", "existing_durations_ms", "current_durations_ms")
    if baseline is not None and not isinstance(baseline, dict):
        baseline = list(baseline)

    objective = _pick(raw, "objective", "plan", "choose", "selected", "strategy", default="both")
    return build_hold_plan(
        first=first, last=last, fps=float(_num(raw.get("fps"), "frame rate", 0.1, 120.0, fps)),
        segments=segments, beats=beats, total_ms=total_ms, min_ms=min_ms or 0.0,
        baseline_ms=baseline, locked=locked, inspect_frames=inspect,
        inspect_min_ms=inspect_min_ms, beat_tol_ms=beat_tol_ms, total_tol_ms=total_tol_ms,
        objective=objective)


# ---------------------------------------------------------------------------
# GIF centisecond scheduler
# ---------------------------------------------------------------------------

def _to_cs_from_raw(raw, names_s, names_ms, names_cs, default=None):
    value = _pick(raw, *names_s)
    if value is not None:
        return int(round(_num(value, names_s[0]) * 100.0))
    value = _pick(raw, *names_ms)
    if value is not None:
        return int(round(_num(value, names_ms[0]) / 10.0))
    value = _pick(raw, *names_cs)
    if value is not None:
        return int(round(_num(value, names_cs[0])))
    return default


def schedule_gif(frames, *, target_ms=None, target_cs=None, min_cs=GIF_HARD_FLOOR_CS,
                 locked=None, fixed_cs=None, inspect_frames=None, inspect_min_cs=None,
                 beats=(), total_ms=None, total_cs=None,
                 beat_tol_ms=None, beat_tol_cs=None,
                 total_tol_ms=None, total_tol_cs=None,
                 raise_on_error=True):
    """Integer-centisecond durations satisfying beat/total windows.

    Rounding residual is distributed only across unlocked frames.  Returns a
    report dict; with ``raise_on_error`` raises :class:`HoldInfeasible`.
    """
    frames = list(frames)
    n = len(frames)
    index = {frame: i for i, frame in enumerate(frames)}

    locked_set = parse_frame_set(locked) if locked is not None else set()
    inspect_set = parse_frame_set(inspect_frames) if inspect_frames is not None else set()
    fixed = dict(fixed_cs or {})
    # A mapping passed as locked={frame: cs} supplies fixed durations too.
    if isinstance(locked, dict):
        for frame, value in locked.items():
            fixed[int(frame)] = int(round(float(value)))
            locked_set.add(int(frame))
    for frame in fixed:
        locked_set.add(frame)

    # Desired durations as float centiseconds.
    desired = np.full(n, 1000.0 / 12.0 / 10.0, dtype=float)
    if target_cs is not None:
        if isinstance(target_cs, dict):
            desired = np.array([float(target_cs.get(f, target_cs.get(str(f), 8.333))) for f in frames])
        else:
            values = list(target_cs)
            desired = np.asarray(values[:n], dtype=float)
    if target_ms is not None:
        if isinstance(target_ms, dict):
            desired = np.array([float(target_ms.get(f, target_ms.get(str(f), 83.33))) / 10.0 for f in frames])
        else:
            values = list(target_ms)
            desired = np.asarray(values[:n], dtype=float) / 10.0

    # Lower bounds in cs.
    if isinstance(min_cs, dict):
        lower = np.array([int(math.ceil(float(min_cs.get(f, min_cs.get(str(f), GIF_HARD_FLOOR_CS)))))
                          for f in frames], dtype=int)
    elif isinstance(min_cs, (list, tuple, np.ndarray)):
        lower = np.array([int(math.ceil(float(v))) for v in min_cs], dtype=int)
    else:
        lower = np.full(n, int(math.ceil(float(min_cs))), dtype=int)
    lower = np.maximum(lower, GIF_HARD_FLOOR_CS)
    if inspect_min_cs:
        for frame in inspect_set:
            if frame in index:
                lower[index[frame]] = max(lower[index[frame]], int(math.ceil(float(inspect_min_cs))))

    # A frame listed as locked (without an explicit value) keeps its rounded
    # target duration; residual distribution must never change it.
    for frame in list(locked_set):
        if frame in index and frame not in fixed:
            i = index[frame]
            fixed[frame] = max(int(lower[i]), int(round(float(desired[i]))))

    for frame, value in fixed.items():
        if frame not in index:
            blocker = {"kind": "frame", "frame": frame,
                       "message": f"Locked frame {frame} is outside the export span "
                                  f"{frames[0]}–{frames[-1]}."}
            if raise_on_error:
                raise HoldInfeasible(blocker["message"], blocker)
            return {"feasible": False, "blocked": blocker, "durations_cs": None}
        i = index[frame]
        if value < lower[i]:
            blocker = {"kind": "frame", "frame": frame,
                       "message": f"Frame {frame} is locked to {value} cs ({value * 10} ms), shorter "
                                  f"than its {lower[i]} cs minimum hold. Unlock frame {frame} or "
                                  f"lower the minimum."}
            if raise_on_error:
                raise HoldInfeasible(blocker["message"], blocker)
            return {"feasible": False, "blocked": blocker, "durations_cs": None}

    # Beat / total tolerances in cs.
    default_beat_tol = beat_tol_cs
    if default_beat_tol is None and beat_tol_ms is not None:
        default_beat_tol = int(math.ceil(float(beat_tol_ms) / 10.0))
    default_beat_tol = max(0, int(default_beat_tol or 0))
    total_tolerance = total_tol_cs
    if total_tolerance is None and total_tol_ms is not None:
        total_tolerance = int(math.ceil(float(total_tol_ms) / 10.0))
    total_tolerance = max(0, int(total_tolerance or 0))

    # Boundaries: (prefix index, target cs, tolerance cs, descriptor).
    def beat_target(beat):
        if isinstance(beat, (tuple, list)):
            return int(beat[0]), int(round(float(beat[1]))), None
        frame = int(_pick(beat, "frame", "at_frame"))
        at_cs = _pick(beat, "at_cs", "cs")
        if at_cs is not None:
            target = int(round(float(at_cs)))
        elif beat.get("at_ms") is not None:
            target = int(round(float(beat["at_ms"]) / 10.0))
        else:
            ms = time_to_ms(beat, "seconds", "time", "at", "time_seconds",
                            ms_keys=("ms", "time_ms"), cs_keys=("time_cs",),
                            name=f"beat {frame}")
            target = int(round((ms or 0.0) / 10.0))
        tol = beat.get("tol_cs")
        if tol is None and beat.get("tol_ms") is not None:
            tol = int(math.ceil(float(beat["tol_ms"]) / 10.0))
        return frame, max(0, target), tol

    boundaries = [(0, 0, 0, {"kind": "start", "frame": frames[0]})]
    for beat in beats or []:
        frame, target, beat_tol = beat_target(beat)
        tol = beat_tol if beat_tol is not None else default_beat_tol
        if frame not in index:
            blocker = {"kind": "beat", "frame": frame,
                       "message": f"Beat frame {frame} is outside the export span "
                                  f"{frames[0]}–{frames[-1]}."}
            if raise_on_error:
                raise HoldInfeasible(blocker["message"], blocker)
            return {"feasible": False, "blocked": blocker, "durations_cs": None}
        boundaries.append((index[frame], max(0, target), max(0, int(tol or 0)),
                           {"kind": "beat", "frame": frame, "target_cs": target}))

    end_target = None
    if total_cs is not None:
        end_target = max(0, int(round(float(total_cs))))
    elif total_ms is not None:
        end_target = max(0, int(round(float(total_ms) / 10.0)))
    if end_target is not None:
        boundaries.append((n, end_target, total_tolerance, {"kind": "total", "target_cs": end_target}))
    boundaries.sort(key=lambda b: b[0])

    # Merge windows sharing a prefix index by intersecting them.
    merged = []
    for k, target, tol, desc in boundaries:
        lo, hi = max(0, target - tol), target + tol
        if merged and merged[-1][0] == k:
            pk, ptarget, (plo, phi), pdesc = merged[-1]
            merged[-1] = (k, target if ptarget is None else ptarget,
                          (max(lo, plo), min(hi, phi)),
                          {"kind": "merged", "items": [pdesc, desc]})
        else:
            merged.append((k, target, (lo, hi), desc))

    def window_of(entry):
        return entry[2]

    # Group capacity between consecutive boundaries.
    def group_bounds(a, b):
        gmin = 0
        has_unlocked = False
        for i in range(a, b):
            f = frames[i]
            if f in fixed:
                gmin += int(fixed[f])
            else:
                gmin += int(lower[i])
                has_unlocked = True
        gmax = 0
        for i in range(a, b):
            f = frames[i]
            gmax += int(fixed[f]) if f in fixed else GIF_DELAY_MAX_CS
        return gmin, gmax, has_unlocked

    # Forward reachable windows.
    feasible_windows = []
    prev_k = 0
    reach_lo = reach_hi = 0
    for bi, entry in enumerate(merged):
        k = entry[0]
        wlo, whi = window_of(entry)
        if bi == 0:
            lo, hi = max(0, wlo), whi
            if lo > 0:
                blocker = {"kind": "beat", "frame": frames[0],
                           "message": f"The first planned frame {frames[0]} starts at 0.00 s but a "
                                      f"constraint asks for {wlo / 100:.2f} s. Beat frame "
                                      f"{frames[0]} blocks the GIF timing."}
                if raise_on_error:
                    raise HoldInfeasible(blocker["message"], blocker)
                return {"feasible": False, "blocked": blocker, "durations_cs": None}
            feasible_windows.append((0, 0))
            reach_lo = reach_hi = 0
            prev_k = k
            continue
        gmin, gmax, has_unlocked = group_bounds(prev_k, k)
        new_lo = max(wlo, reach_lo + gmin)
        new_hi = min(whi, reach_hi + gmax)
        if new_lo > new_hi:
            span = _frame_span_text(frames, prev_k, k)
            locked_here = [frames[i] for i in range(prev_k, k) if frames[i] in fixed]
            descriptor_kind = entry[3].get("kind", "constraint")
            target_frame = entry[3].get("frame")
            # Decide the most useful blocker.
            blocking_frame = target_frame if target_frame is not None else frames[min(k - 1, n - 1)]
            if whi < reach_lo + gmin:
                lock_hint = (f" Locked frame(s) {locked_here} tighten the limit."
                             if locked_here and not has_unlocked else
                             " Lower the per-frame minimum or widen the tolerance.")
                if descriptor_kind == "total":
                    message = (
                        f"The whole-passage total cannot leave enough time: {span} after the last "
                        f"beat need at least {gmin} cs ({gmin * 10} ms), but the total window allows "
                        f"only {max(0, whi - reach_lo)} more cs. Frame {blocking_frame} (or the "
                        f"total duration) blocks the GIF timing." + lock_hint)
                else:
                    message = (
                        f"Beat at frame {blocking_frame} cannot be reached soon enough: "
                        f"{span} need at least {gmin} cs ({gmin * 10} ms) but the timing window "
                        f"allows at most {max(0, whi - reach_lo)} cs after the previous point."
                        + lock_hint)
                blocker = {
                    "kind": "beat" if descriptor_kind == "beat" else descriptor_kind,
                    "frame": blocking_frame,
                    "frames": locked_here or [blocking_frame],
                    "minimum_cs": gmin, "available_window_cs": [wlo, whi],
                    "message": message}
            elif wlo > reach_hi + gmax or not has_unlocked:
                extra = (f" Locked frame(s) {locked_here} cannot absorb the residual."
                         if locked_here else
                         " Every frame in this range is locked.")
                blocker = {
                    "kind": "locked", "frame": (locked_here or [target_frame])[-1]
                    if (locked_here or target_frame is not None) else None,
                    "frames": locked_here,
                    "message":
                        f"The required timing for {span} cannot be produced with the locked frames."
                        f"{extra} Unlock a frame or relax the beat/total tolerance."}
            else:
                blocker = {"kind": descriptor_kind, "frame": target_frame,
                           "message": "The GIF timing constraints cannot be met; a locked frame or "
                                      "the total duration blocks the residual."}
            if raise_on_error:
                raise HoldInfeasible(blocker["message"], blocker)
            return {"feasible": False, "blocked": blocker, "durations_cs": None}
        feasible_windows.append((new_lo, new_hi))
        reach_lo, reach_hi = new_lo, new_hi
        prev_k = k

    # Choose boundary prefix positions close to their targets.
    positions = [0] * len(merged)
    # Backward pass to keep future groups feasible.
    future_lo = future_hi = None
    for bi in range(len(merged) - 1, -1, -1):
        k = merged[bi][0]
        lo, hi = feasible_windows[bi]
        if bi == len(merged) - 1:
            if merged[bi][1] is not None:
                target = merged[bi][1]
                chosen = min(max(target, lo), hi)
            else:
                chosen = hi
            positions[bi] = chosen
            future_lo = future_hi = chosen
            continue
        next_k = merged[bi + 1][0]
        gmin, gmax, _ = group_bounds(k, next_k)
        back_lo = future_lo - gmax
        back_hi = future_hi - gmin
        lo2, hi2 = max(lo, back_lo), min(hi, back_hi)
        if lo2 > hi2:  # should not happen after forward pass; stay safe
            lo2, hi2 = lo, hi
        target = merged[bi][1]
        if target is None:
            chosen = min(max(hi2, lo2), hi2)
        else:
            chosen = min(max(target, lo2), hi2)
        positions[bi] = chosen
        future_lo, future_hi = lo2, hi2

    # Allocate each group's integer sum with convex L1 rounding; only
    # unlocked frames receive residual units.
    durations = np.zeros(n, dtype=int)
    adjusted = []
    for bi in range(len(merged) - 1):
        a, b = merged[bi][0], merged[bi + 1][0]
        total = positions[bi + 1] - positions[bi]
        locked_sum = 0
        free = []
        for i in range(a, b):
            f = frames[i]
            if f in fixed:
                durations[i] = fixed[f]
                locked_sum += fixed[f]
            else:
                free.append(i)
        budget = total - locked_sum
        min_free = sum(int(lower[i]) for i in free)
        if budget < min_free:
            blocker = {"kind": "locked",
                       "message": f"Locked frames in {_frame_span_text(frames, a, b)} leave only "
                                  f"{budget} cs for {len(free)} frame(s), below their {min_free} cs "
                                  f"minimum. Unlock a frame or relax the beat/total tolerance."}
            if raise_on_error:
                raise HoldInfeasible(blocker["message"], blocker)
            return {"feasible": False, "blocked": blocker, "durations_cs": None}
        if not free:
            if budget != 0:
                blocker = {"kind": "locked",
                           "message": f"All frames in {_frame_span_text(frames, a, b)} are locked "
                                      f"but the timing needs another {budget} cs; the locked frame "
                                      f"durations block the residual."}
                if raise_on_error:
                    raise HoldInfeasible(blocker["message"], blocker)
                return {"feasible": False, "blocked": blocker, "durations_cs": None}
            continue

        current = {i: int(lower[i]) for i in free}
        remaining = budget - sum(current.values())
        # Marginal-cost greedy allocation against desired float cs.
        import heapq
        heap = []

        def marginal(i, value):
            return abs(value + 1 - float(desired[i])) - abs(value - float(desired[i]))

        for i in free:
            heapq.heappush(heap, (marginal(i, current[i]), i))
        guard = 0
        while remaining > 0:
            cost, i = heapq.heappop(heap)
            if current[i] >= GIF_DELAY_MAX_CS:
                continue
            current[i] += 1
            remaining -= 1
            guard += 1
            heapq.heappush(heap, (marginal(i, current[i]), i))
            if guard > 10_000_000:
                raise StudioError("The GIF timing is too large to distribute across frames")
        for i, value in current.items():
            durations[i] = value
            if value != int(round(float(desired[i]))):
                adjusted.append(frames[i])

    # Frames after the final boundary only occur when no total constraint was
    # supplied: give them their desired (minimum-clamped) durations.
    last_k = merged[-1][0] if merged else 0
    for i in range(last_k, n):
        f = frames[i]
        if f in fixed:
            durations[i] = fixed[f]
        else:
            durations[i] = max(int(lower[i]), int(round(float(desired[i]))))

    # Verify windows exactly.
    beat_report = []
    for beat in beats or []:
        f, target_cs, beat_tol = beat_target(beat)
        tol = beat_tol if beat_tol is not None else default_beat_tol
        if f in index:
            k = index[f]
            onset = int(durations[:k].sum())
            end = int(durations[:k + 1].sum())
            beat_report.append({"frame": f, "target_cs": target_cs,
                                "onset_cs": onset, "start_cs": onset, "at_cs": onset,
                                "end_cs": end,
                                "error_cs": onset - target_cs,
                                "onset_error_cs": onset - target_cs,
                                "end_error_cs": end - target_cs,
                                "error_ms": (onset - target_cs) * 10,
                                "tolerance_cs": tol,
                                "within_tolerance": abs(onset - target_cs) <= tol,
                                "end_within_tolerance": abs(end - target_cs) <= tol})
    total = int(durations.sum())
    total_report = None
    if end_target is not None:
        total_report = {"target_cs": end_target, "actual_cs": total,
                        "error_cs": total - end_target, "error_ms": (total - end_target) * 10,
                        "tolerance_cs": total_tolerance,
                        "within_tolerance": abs(total - end_target) <= total_tolerance}
        if not total_report["within_tolerance"]:
            blocker = {"kind": "total", **total_report,
                       "message": f"The GIF total is {total} cs vs target {end_target} cs "
                                  f"(±{total_tolerance}); only unlocked frames may absorb the "
                                  f"residual, and they cannot close the {abs(total - end_target)} cs gap."}
            if raise_on_error:
                raise HoldInfeasible(blocker["message"], blocker)
            return {"feasible": False, "blocked": blocker, "durations_cs": [int(v) for v in durations]}

    residual = total - int(sum(int(round(float(d))) for d in desired))
    return {
        "feasible": all(item["within_tolerance"] for item in beat_report)
                    and (total_report is None or total_report["within_tolerance"]),
        "durations_cs": [int(v) for v in durations],
        "durations_ms": [int(v) * 10 for v in durations],
        "total_cs": total,
        "total_seconds": round(total / 100.0, 3),
        "residual_cs_vs_rounded_target": residual,
        "adjusted_unlocked_frames": sorted(set(adjusted)),
        "locked_frames": sorted(fixed.keys()),
        "inspect_frames": sorted(inspect_set),
        "beats": beat_report,
        "total_check": total_report,
        "blocked": None,
    }


def schedule_from_raw(raw, frames, *, fps=12.0, default_durations_ms=None, raise_on_error=True):
    """Pull GIF timing options out of a download/inspect JSON body."""
    raw = document(raw or {}, "gif timing")
    timing = raw.get("timing")
    merged = dict(raw)
    if isinstance(timing, dict):
        for key, value in timing.items():
            merged.setdefault(key, value)
        nested_durations = _pick(timing, "durations_cs", "durations", "durations_ms")
        if nested_durations is not None and _pick(merged, "durations_cs", "durations_ms",
                                                  "durations", "frame_durations") is None:
            merged["durations"] = nested_durations

    target_ms = None
    target_cs = None
    durations_cs = _pick(merged, "durations_cs", "cs_durations")
    durations_ms = _pick(merged, "durations_ms", "frame_durations_ms")
    durations_any = _pick(merged, "durations", "frame_durations", "holds", "hold_durations")

    def normalise_entries(value, unit):
        """[{frame, seconds|ms|cs}] or {frame: value} -> per-frame map."""
        result = {}
        if isinstance(value, dict):
            for frame, item in value.items():
                result[int(frame)] = item if not isinstance(item, dict) else _entry_value(item, unit)
        elif isinstance(value, list) and value and isinstance(value[0], dict):
            for item in value:
                frame = int(_pick(item, "frame", "f"))
                result[frame] = _entry_value(item, unit)
        return result

    if durations_cs is not None:
        target_cs = normalise_entries(durations_cs, "cs") if (
            isinstance(durations_cs, dict) or (isinstance(durations_cs, list) and durations_cs
                                               and isinstance(durations_cs[0], dict))) else durations_cs
    elif durations_ms is not None:
        target_ms = normalise_entries(durations_ms, "ms") if (
            isinstance(durations_ms, dict) or (isinstance(durations_ms, list) and durations_ms
                                                and isinstance(durations_ms[0], dict))) else durations_ms
    elif durations_any is not None:
        if isinstance(durations_any, list) and durations_any and isinstance(durations_any[0], dict):
            target_ms = normalise_entries(durations_any, "s")
        elif isinstance(durations_any, dict) and all(isinstance(v, dict) for v in list(durations_any.values())[:1]):
            target_ms = normalise_entries(durations_any, "s")
        elif _pick(merged, "durations_unit", "time_unit", "unit") == "cs":
            target_cs = durations_any
        else:
            # Plain numeric arrays and frame maps are read as milliseconds;
            # use durations_cs for centisecond arrays.
            target_ms = durations_any

    min_ms = time_to_ms(
        merged, "minimum_seconds", "min_hold_seconds", "minimum",
        ms_keys=("minimum_ms", "min_ms"), cs_keys=("minimum_cs", "min_cs"),
        name="minimum frame hold")
    min_cs = GIF_HARD_FLOOR_CS if min_ms is None else max(
        GIF_HARD_FLOOR_CS, int(math.ceil(min_ms / 10.0)))
    min_cs_value = _pick(merged, "minimum_cs", "min_cs")
    if min_cs_value is not None:
        min_cs = max(GIF_HARD_FLOOR_CS, int(_num(min_cs_value, "minimum cs", 1, GIF_DELAY_MAX_CS)))

    inspect = parse_frame_set(_pick(merged, "inspect_frames", "marked_frames", "mark_frames",
                                    "check_frames", "inspection_frames", "protect_frames",
                                    "review_frames", "stop_frames", "hold_frames",
                                    "frame_holds", "step_frames", "freeze_frames",
                                    "keep_frames", "preserve_frames", "stops"))
    locked_raw = _pick(merged, "locked_frames", "locks", "pinned_frames", "fixed_frames",
                       "fixed_durations")
    locked = parse_frame_set(locked_raw) if not isinstance(locked_raw, dict) else locked_raw
    fixed = parse_fixed_durations(_pick(merged, "fixed_durations", "locked_durations"))
    if isinstance(locked_raw, dict):
        fixed.update(parse_fixed_durations(locked_raw))

    inspect_min_cs = None
    inspect_seconds = time_to_ms(
        merged, "inspect_seconds", "inspection_hold_seconds", "inspect_hold_seconds",
        "marked_hold_seconds",
        ms_keys=("inspect_ms", "inspect_hold_ms"),
        cs_keys=("inspect_cs", "inspect_minimum_cs", "mark_cs"),
        name="inspection hold")
    if inspect_seconds is not None:
        inspect_min_cs = max(GIF_HARD_FLOOR_CS, int(math.ceil(inspect_seconds / 10.0)))

    beats = parse_beats(merged) if _pick(merged, "beats", "beat_points", "cues") not in (None, "") else []
    total_ms = time_to_ms(
        merged, "total_seconds", "total_duration_seconds", "duration_seconds", "total", "duration",
        ms_keys=("total_ms", "duration_ms"), cs_keys=("total_cs", "duration_cs"),
        name="GIF total duration")
    total_cs = _pick(merged, "total_cs")
    beat_tol_ms = time_to_ms(
        merged, "beat_tolerance_seconds", "tolerance_seconds", "tolerance",
        ms_keys=("beat_tolerance_ms", "tolerance_ms"),
        cs_keys=("beat_tolerance_cs", "tolerance_cs"), name="beat tolerance")
    beat_tol_cs = _pick(merged, "beat_tolerance_cs", "tolerance_cs")
    total_tol_ms = time_to_ms(
        merged, "total_tolerance_seconds", "total_tolerance",
        ms_keys=("total_tolerance_ms",), cs_keys=("total_tolerance_cs",),
        name="total tolerance")
    total_tol_cs = _pick(merged, "total_tolerance_cs")

    # No explicit durations: run the LP planner from segment totals.
    if target_ms is None and target_cs is None and _pick(merged, "segments", "actions") not in (None, ""):
        first, last = frames[0], frames[-1]
        plan = build_hold_plan(
            first=first, last=last, fps=float(fps or 12.0),
            segments=parse_segments(merged, first=first, last=last),
            beats=beats, total_ms=total_ms, min_ms=min_ms or 0.0,
            beat_tol_ms=beat_tol_ms, total_tol_ms=total_tol_ms,
            objective=_pick(merged, "objective", "selected_plan", "plan_choice",
                            "strategy", "choose", default="both"),
            include_gif=False)
        chosen = plan["selected"]
        target_ms = {int(f): plan["plans"][chosen]["durations"][i]
                     for i, f in enumerate(frames)}

    if target_ms is None and target_cs is None and default_durations_ms is not None:
        target_ms = list(default_durations_ms)

    return schedule_gif(
        frames, target_ms=target_ms, target_cs=target_cs, min_cs=min_cs,
        locked=locked, fixed_cs=fixed, inspect_frames=inspect,
        inspect_min_cs=inspect_min_cs, beats=beats,
        total_ms=total_ms, total_cs=int(total_cs) if total_cs is not None else None,
        beat_tol_ms=beat_tol_ms,
        beat_tol_cs=int(beat_tol_cs) if beat_tol_cs not in (None, "") else None,
        total_tol_ms=total_tol_ms,
        total_tol_cs=int(total_tol_cs) if total_tol_cs not in (None, "") else None,
        raise_on_error=raise_on_error)


# ---------------------------------------------------------------------------
# Workbench tool entry point
# ---------------------------------------------------------------------------

def hold_plan_tool(context, raw):
    scene = context.scene
    first, last = scene.first, scene.last
    span = raw.get("span")
    if span not in (None, ""):
        first, last = inclusive_span_local(span, scene.first, scene.last)

    # Resolve layer names/ids for segment labels and validate references.
    raw = dict(raw)
    segments = parse_segments(raw, first=first, last=last)
    layer_ids = {layer.id: layer.name for layer in scene.layers}
    layer_names = {layer.name: layer.id for layer in scene.layers}
    for seg in segments:
        layer_ref = seg.get("layer")
        if layer_ref in (None, ""):
            seg["layer_name"] = None
            continue
        if layer_ref in layer_ids:
            seg["layer_name"] = layer_ids[layer_ref]
        elif layer_ref in layer_names:
            seg["layer"] = layer_names[layer_ref]
            seg["layer_name"] = layer_ref
        else:
            raise StudioError(f"Segment {seg['start']}–{seg['end']} refers to a missing layer: {layer_ref}")
    raw["segments"] = segments

    result = plan_from_raw(raw, first=first, last=last, fps=scene.fps)

    # Annotate current exposure runs for the referenced layers.
    from .motion import exposure_runs
    run_info = {}
    referenced = {seg.get("layer") for seg in segments if seg.get("layer")}
    for layer_id in referenced:
        try:
            report = exposure_runs(context, {"layer": layer_id, "span": [first, last]})
            run_info[layer_id] = report["rows"]
        except StudioError:
            continue
    result["exposure_runs"] = run_info
    result["summary"]["layer_count"] = len(referenced)
    return result


def inclusive_span_local(value, first, last):
    from .model import inclusive_span
    return inclusive_span(value, first, last)


_PLAN_REQUEST_KEYS = (
    "segments", "actions", "beats", "beat_points", "total_seconds", "total_ms",
    "total_cs", "minimum_seconds", "minimum_ms", "objective", "compare",
    "inspect_frames", "marked_frames", "locked_frames", "plan_holds",
)


def has_plan_request(raw):
    return isinstance(raw, dict) and any(
        raw.get(key) not in (None, "", [], {}) for key in _PLAN_REQUEST_KEYS)


def inspect_holds(context, raw):
    """Exposure-runs table, plus a hold comparison when planning fields exist."""
    wants_plan = has_plan_request(raw)
    if raw.get("layer") not in (None, ""):
        from .motion import exposure_runs
        result = exposure_runs(context, raw)
    elif wants_plan:
        scene = context.scene
        first, last = inclusive_span_local(raw.get("span"), scene.first, scene.last)
        result = {"summary": {"span": [first, last]}, "rows": [],
                  "columns": ["start", "end", "frames", "seconds", "source", "state"]}
    else:
        from .motion import exposure_runs
        result = exposure_runs(context, raw)
    if wants_plan:
        plan = hold_plan_tool(context, raw)
        result["plan"] = plan
        # Also surface the comparison at the top level for clients that POST
        # planning fields straight to the Exposure holds tool.
        for key in ("feasible", "selected", "plans", "frames", "durations",
                    "durations_ms", "durations_cs", "gif", "blocked"):
            result[key] = plan.get(key)
        result["summary"]["plans_compared"] = 2
        result["summary"]["selected_plan"] = plan.get("selected")
    return result


# ---------------------------------------------------------------------------
# Naming aliases for callers/tests using the feature's domain language.
# ---------------------------------------------------------------------------

plan_holds = build_hold_plan
compare_hold_plans = build_hold_plan
solve_hold_plan = build_hold_plan
plan_exposure_holds = build_hold_plan
quantize_durations = schedule_gif
schedule_gif_durations = schedule_gif
gif_schedule = schedule_gif
plan_from_request = plan_from_raw
