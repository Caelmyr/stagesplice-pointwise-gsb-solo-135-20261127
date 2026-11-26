from __future__ import annotations

import math

import numpy as np
from PIL import Image, ImageDraw

from .evidence import rational
from .model import MAX_FRAMES, Box, StudioError, document, list_value, number, point, whole
from .pixels import nearest_sample, normalized


PREFIX = "Pins • "
MAX_CANDIDATES = 8
BODY_SNAP = 4.


def _parse_candidates(value, first, last, extent):
    mapping = document(value, "pin candidates")
    if not mapping:
        raise StudioError("Click at least one candidate pin point")
    if len(mapping) > last - first + 1:
        raise StudioError("Candidate frames exceed the measured span")
    frames = {}
    for key, entries in mapping.items():
        frame = whole(key, "candidate frame", first, last)
        points = []
        for entry in list_value(entries, "frame candidates", MAX_CANDIDATES, 1):
            p = point(entry, "candidate point", extent=extent)
            if p not in points:
                points.append(p)
        frames[frame] = points
    return frames


def _visible(context, layer, frames, threshold):
    """Keep only clicked points that land on paper actually visible in the shot."""
    kept, dropped = {}, 0
    extent = context.scene.extent
    for frame, points in sorted(frames.items()):
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        area = Box(int(min(xs)) - 2, int(min(ys)) - 2,
                   int(max(xs)) + 3, int(max(ys)) + 3).intersect(extent)
        projection = context.render(frame, area, inspect=True).projected(layer.id)
        good = []
        for x, y in points:
            lx, ly = round(x) - area.x0, round(y) - area.y0
            if (projection is not None and 0 <= lx < area.width and 0 <= ly < area.height
                    and float(projection.visible[ly, lx]) >= threshold):
                good.append((x, y))
            else:
                dropped += 1
        if good:
            kept[frame] = good
    return kept, dropped


def _pairs(points, low, high, body=None):
    states = []
    for a in points:
        if body is not None and a != body:
            continue
        for b in points:
            if b == a:
                continue
            if low <= math.dist(a, b) <= high:
                states.append((a, b))
    return states


def _heading(a, b):
    return math.atan2(b[1] - a[1], b[0] - a[0])


def _turn(before, after):
    return abs(math.degrees((after - before + math.pi) % (2 * math.pi) - math.pi))


def _prune(frontier):
    best = math.inf
    for covered in sorted(frontier, reverse=True):
        cost, _ = frontier[covered]
        if cost < best - 1e-9:
            best = cost
        else:
            del frontier[covered]


def _search(states, first, last, max_step, max_turn):
    """Dynamic program over ordered pin pairs; a move may skip exactly one frame."""
    frontiers = {}
    for index in range(len(states.get(first, []))):
        frontiers[(first, index)] = {1: (0., None)}
    for frame in range(first, last + 1):
        for index, (a0, b0) in enumerate(states.get(frame, [])):
            frontier = frontiers.get((frame, index))
            if not frontier:
                continue
            _prune(frontier)
            heading = _heading(a0, b0)
            for nxt in (frame + 1, frame + 2):
                if nxt > last:
                    continue
                elapsed = nxt - frame
                for other, (a1, b1) in enumerate(states.get(nxt, [])):
                    step = max(math.dist(a0, a1), math.dist(b0, b1))
                    if step > max_step * elapsed + 1e-9:
                        continue
                    turn = _turn(heading, _heading(a1, b1))
                    if turn > max_turn * elapsed + 1e-9:
                        continue
                    target = frontiers.setdefault((nxt, other), {})
                    for covered, (cost, _) in frontier.items():
                        candidate = cost + turn
                        old = target.get(covered + 1)
                        if old is None or candidate < old[0] - 1e-12:
                            target[covered + 1] = (candidate, ((frame, index), covered))
    return frontiers


def _most_frames(frontiers):
    winner = None
    for key in sorted(frontiers):
        for covered, (cost, _) in sorted(frontiers[key].items()):
            score = (covered, -cost, -key[0], -key[1])
            if winner is None or score > winner[0]:
                winner = (score, key, covered)
    return winner


def _least_turn(frontiers, minimum):
    winner = None
    for key in sorted(frontiers):
        for covered, (cost, _) in sorted(frontiers[key].items()):
            if covered < minimum:
                continue
            score = (cost, -covered, key[0], key[1])
            if winner is None or score < winner[0]:
                winner = (score, key, covered)
    return winner


def _chain(frontiers, key, covered):
    out = []
    while True:
        _, parent = frontiers[key][covered]
        out.append(key)
        if parent is None:
            break
        key, covered = parent
    return list(reversed(out))


def _track(chain, states):
    pins = {}
    for frame, index in chain:
        pins[frame] = states[frame][index]
    return {"pins": pins, "covered": len(pins)}


def _total_turn(pins):
    ordered = sorted(pins)
    return sum(_turn(_heading(*pins[before]), _heading(*pins[after]))
               for before, after in zip(ordered, ordered[1:]))


def _side(track, frame):
    pins = track["pins"]
    hit = pins.get(frame)
    if hit is None:
        state = "gap" if pins and min(pins) < frame < max(pins) else None
        return state, None, None, None, None
    a, b = hit
    earlier = [other for other in pins if other < frame]
    step = turn = None
    if earlier:
        pa, pb = pins[max(earlier)]
        step = max(math.dist(a, pa), math.dist(b, pb))
        turn = _turn(_heading(pa, pb), _heading(a, b))
    return "tracked", [rational(v, 2) for v in a], [rational(v, 2) for v in b], \
        rational(step, 2) if step is not None else None, \
        rational(turn, 2) if turn is not None else None


def _preview(context, selected, area, clicked, kept, tracks):
    rendering = context.render(selected, area)
    base = Image.fromarray(rendering.image, "RGBA")
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    def at(p):
        return p[0] - area.x0, p[1] - area.y0

    good = kept.get(selected, [])
    for p in clicked.get(selected, []):
        x, y = at(p)
        color = (103, 216, 171, 235) if p in good else (233, 77, 136, 235)
        draw.ellipse([x - 3, y - 3, x + 3, y + 3], fill=color)
    for pins, color in zip(tracks, ((239, 188, 77, 255), (112, 200, 241, 255))):
        hit = pins.get(selected) if pins else None
        if not hit:
            continue
        a, b = at(hit[0]), at(hit[1])
        draw.line([a, b], fill=color, width=2)
        draw.ellipse([a[0] - 7, a[1] - 7, a[0] + 7, a[1] + 7], outline=color, width=1)
        for p in (a, b):
            draw.ellipse([p[0] - 4, p[1] - 4, p[0] + 4, p[1] + 4], outline=color, width=2)
    base.alpha_composite(overlay)
    return np.asarray(base)


def _adoption(layer, first, last, limits, style, track):
    low, high, step, turn = limits
    return {
        "label": f'{style} · {track["covered"]} frames · {rational(_total_turn(track["pins"]))}° turn',
        "name": PREFIX + layer.id,
        "values": {
            "layer": layer.id, "span": [first, last],
            "separation": [rational(low, 2), rational(high, 2)],
            "move_per_frame": rational(step, 2), "turn_per_frame": rational(turn, 2),
            "style": style, "covered": track["covered"],
            "total_turn": rational(_total_turn(track["pins"])),
            "frames": {str(frame): {"a": [rational(v, 2) for v in ab[0]],
                                    "b": [rational(v, 2) for v in ab[1]]}
                       for frame, ab in sorted(track["pins"].items())},
        },
    }


def anchor_tracks(context, raw, layer, first, last):
    extent = context.scene.extent
    clicked = _parse_candidates(raw.get("candidates"), first, last, extent)
    threshold = number(raw.get("threshold"), "evidence alpha", .05, 1, .4)
    low = number(raw.get("min_separation"), "minimum pin separation", .5, 4000, 8)
    high = number(raw.get("max_separation"), "maximum pin separation", low, 8000, 400)
    step = number(raw.get("max_step"), "maximum move per frame", .1, 2000, 45)
    turn = number(raw.get("max_turn"), "maximum turn per frame", .1, 180, 30)
    minimum = whole(raw.get("minimum_frames"), "minimum visible frames", 1, MAX_FRAMES, 3)
    kept, dropped = _visible(context, layer, clicked, threshold)
    body_click = point(raw.get("body_pin"), "body-side pin", extent=extent)
    first_points = kept.get(first)
    if not first_points:
        raise StudioError("No clicked candidate is visible on the first frame")
    body = min(first_points, key=lambda p: math.dist(p, body_click))
    if math.dist(body, body_click) > BODY_SNAP:
        raise StudioError("Mark the body-side pin on a visible first-frame candidate")
    states = {frame: _pairs(points, low, high) for frame, points in kept.items()}
    states[first] = _pairs(first_points, low, high, body=body)
    if not states[first]:
        raise StudioError("The first frame needs a second visible candidate inside the separation range")
    frontiers = _search(states, first, last, step, turn)
    best = _most_frames(frontiers)
    if best is None or best[2] < 2:
        raise StudioError("No pair of visible candidates can be followed within the limits")
    track_a = _track(_chain(frontiers, best[1], best[2]), states)
    smoothest = _least_turn(frontiers, minimum)
    track_b = _track(_chain(frontiers, smoothest[1], smoothest[2]), states) if smoothest else None
    rows = []
    for frame in range(first, last + 1):
        a_state, a_body, a_other, a_step, a_turn = _side(track_a, frame)
        b_state, b_body, b_other, b_step, b_turn = _side(track_b, frame) if track_b \
            else (None, None, None, None, None)
        rows.append({
            "frame": frame,
            "first_state": a_state, "first_body": a_body, "first_other": a_other,
            "first_step": a_step, "first_turn": a_turn,
            "second_state": b_state, "second_body": b_body, "second_other": b_other,
            "second_step": b_step, "second_turn": b_turn,
        })
    limits = (low, high, step, turn)
    adoptions, seen = [], set()
    for style, track in (("most frames", track_a), ("least turn", track_b)):
        if track is None or track["covered"] < minimum:
            continue
        signature = tuple(sorted(track["pins"]))
        if signature in seen:
            continue
        seen.add(signature)
        adoptions.append(_adoption(layer, first, last, limits, style, track))
    area = Box.parse(raw.get("area"), extent)
    selected = context.scene.frame(raw.get("frame", first))
    tracks = [track_a["pins"], track_b["pins"] if track_b else None]
    return {
        "summary": {
            "layer": layer.name, "begin": first, "end": last,
            "clicked": sum(len(points) for points in clicked.values()),
            "visible": sum(len(points) for points in kept.values()),
            "discarded": dropped, "minimum_frames": minimum,
            "first_track_frames": track_a["covered"],
            "first_track_turn": rational(_total_turn(track_a["pins"])),
            "second_track_frames": track_b["covered"] if track_b else None,
            "second_track_turn": rational(_total_turn(track_b["pins"])) if track_b else None,
            "adoptable": len(adoptions),
        },
        "rows": rows,
        "columns": ["frame", "first_state", "first_body", "first_other", "first_step", "first_turn",
                    "second_state", "second_body", "second_other", "second_step", "second_turn"],
        "image": _preview(context, selected, area, clicked, kept, tracks),
        "adoptions": adoptions,
    }


def adopted_track(context, layer_id):
    for marker in context.studio.saved_markers(context.shot.id):
        if marker["name"] == PREFIX + layer_id:
            values = marker["values"]
            return values if isinstance(values, dict) else None
    return None


def _slot_crossings(start, end, center, radius):
    dx, dy = end[0] - start[0], end[1] - start[1]
    fx, fy = start[0] - center[0], start[1] - center[1]
    a = dx * dx + dy * dy
    b = 2 * (fx * dx + fy * dy)
    c = fx * fx + fy * fy - radius * radius
    disc = b * b - 4 * a * c
    if a <= 0 or disc < 0:
        return []
    root = math.sqrt(disc)
    crossings = []
    for t in ((-b - root) / (2 * a), (-b + root) / (2 * a)):
        if -1e-9 <= t <= 1 + 1e-9:
            crossings.append(round(min(1., max(0., t)), 9))
    return sorted(set(crossings))


def pin_fit(context, raw):
    layer = context.scene.layer(raw.get("layer"))
    frame = context.scene.frame(raw.get("frame"))
    asset = context.asset(raw.get("asset"))
    extent = Box.extent(asset.width, asset.height)
    hole = point(raw.get("pin_hole"), "pin hole", extent=extent)
    slot = list_value(raw.get("slot"), "pin slot", 2, 2)
    start = point(slot[0], "slot start", extent=extent)
    end = point(slot[1], "slot end", extent=extent)
    if math.dist(start, end) < 1:
        raise StudioError("Draw a longer slot for the second pin")
    threshold = number(raw.get("threshold"), "slot evidence alpha", .05, 1, .4)
    track = adopted_track(context, layer.id)
    if track is None:
        return {"status": "kept", "frame": frame,
                "reason": "No adopted anchor track for this layer yet"}
    entry = track.get("frames", {}).get(str(frame))
    if not isinstance(entry, dict):
        return {"status": "kept", "frame": frame,
                "reason": "The adopted track has no pins at this frame"}
    body = point(entry.get("a"), "adopted body pin")
    other = point(entry.get("b"), "adopted second pin")
    spacing = math.dist(body, other)
    if spacing < .5:
        return {"status": "kept", "frame": frame, "reason": "The adopted pins coincide at this frame"}
    placement = context.layer_at(frame, layer.id)
    old_angle = placement.pose.angle if placement is not None else 0.
    crossings = _slot_crossings(start, end, hole, spacing)
    if not crossings:
        return {"status": "kept", "frame": frame,
                "reason": "The slot never reaches the body-pin circle at the adopted spacing"}
    alpha = normalized(context.source(asset)[..., 3])
    solutions = []
    for t in crossings:
        sx, sy = start[0] + t * (end[0] - start[0]), start[1] + t * (end[1] - start[1])
        angle = math.degrees(_heading(body, other) - _heading(hole, (sx, sy)))
        angle += 360 * round((old_angle - angle) / 360)
        support = float(nearest_sample(alpha, np.array([sx]), np.array([sy]))[0])
        solutions.append({"slot_point": [sx, sy], "angle": angle,
                          "turn": abs(angle - old_angle), "slot_alpha": support})
    usable = [entry for entry in solutions if entry["slot_alpha"] >= threshold]
    if not usable:
        return {"status": "kept", "frame": frame,
                "reason": "The slot crossings fall outside photographed paper",
                "solutions": [{"slot_point": [rational(v, 2) for v in s["slot_point"]],
                               "slot_alpha": rational(s["slot_alpha"])} for s in solutions]}
    chosen = min(usable, key=lambda entry: (entry["turn"], entry["slot_point"]))
    center = (asset.width - 1) / 2, (asset.height - 1) / 2
    rad = math.radians(chosen["angle"])
    c, s = math.cos(rad), math.sin(rad)
    hx, hy = hole[0] - center[0], hole[1] - center[1]
    origin = (body[0] - center[0] - (c * hx - s * hy),
              body[1] - center[1] - (s * hx + c * hy))
    hole_alpha = float(nearest_sample(alpha, np.array([hole[0]]), np.array([hole[1]]))[0])
    return {
        "status": "fitted", "frame": frame, "layer": layer.id,
        "pose": {"x": rational(origin[0], 3), "y": rational(origin[1], 3),
                 "angle": rational(chosen["angle"], 3), "scale": 1, "flip": False},
        "chosen": {"slot_point": [rational(v, 2) for v in chosen["slot_point"]],
                   "turn": rational(chosen["turn"]), "slot_alpha": rational(chosen["slot_alpha"])},
        "solutions": [{"slot_point": [rational(v, 2) for v in entry["slot_point"]],
                       "angle": rational(entry["angle"]), "turn": rational(entry["turn"]),
                       "slot_alpha": rational(entry["slot_alpha"]),
                       "used": entry is chosen} for entry in solutions],
        "pins": {"body": [rational(v, 2) for v in body], "other": [rational(v, 2) for v in other]},
        "hole_alpha": rational(hole_alpha),
        "previous_angle": rational(old_angle),
    }
