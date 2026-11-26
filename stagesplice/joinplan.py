from __future__ import annotations

import numpy as np

from .evidence import count_mask, rational
from .model import (Box, StudioError, choice, document, inclusive_span, label,
                    list_value, number, whole)
from .pixels import difference_image, solid_mask
from .takes import take_entries


PLAN_PREFIX = "Plan • "
MAX_SEGMENTS = 8
MAX_PLANS = 12
MAX_WITNESS_AREA = 1_500_000


def saved_plan_markers(context):
    records = []
    for marker in context.studio.saved_markers(context.shot.id):
        if not marker["name"].startswith(PLAN_PREFIX):
            continue
        values = marker["values"]
        if "sections" not in values or "span" not in values or "name" not in values:
            continue
        records.append({**values, "modified": marker["modified"]})
    return records


def plan_entries(context, name):
    for plan in saved_plan_markers(context):
        if plan["name"] == name:
            return plan
    raise StudioError("Choose a saved join plan")


def save_plan(context, name, content):
    existing = {item["name"] for item in saved_plan_markers(context)}
    if len(existing) >= MAX_PLANS and name not in existing:
        raise StudioError("A shot can retain at most twelve join plans")
    context.studio.save_marker(context.shot.id, PLAN_PREFIX + name, content)
    return content


def _frame_list(frames):
    return ", ".join(str(frame) for frame in frames)


def _parse_segments(context, raw, first, last):
    items = list_value(raw.get("segments"), "join segments", MAX_SEGMENTS, 1)
    segments = []
    for item in items:
        item = document(item, "join segment")
        slate = take_entries(context, item.get("take"))
        low = whole(item.get("first"), "first original frame", 1, 100_000)
        high = whole(item.get("last"), "last original frame", low, 100_000)
        length = high - low + 1
        if length < 2:
            raise StudioError("Each segment needs at least two consecutive original frames")
        start_first = whole(item.get("start_first"), "earliest start frame", first, last)
        start_last = whole(item.get("start_last"), "latest start frame", start_first, last)
        if start_last + length - 1 > last:
            raise StudioError("The latest start leaves no room for the whole segment inside the span")
        recorded = {row["original_frame"]: row for row in slate["frames"]}
        missing, unverified, lost, frames = [], [], [], []
        for order in range(low, high + 1):
            row = recorded.get(order)
            asset = context.available.get(row["asset"]) if row else None
            if row is None:
                missing.append(order)
            elif not row["proof"]:
                unverified.append(order)
            elif asset is None:
                lost.append(order)
            else:
                frames.append((order, asset))
        problems = []
        if missing:
            problems.append("not on slate: " + _frame_list(missing))
        if unverified:
            problems.append("unverified: " + _frame_list(unverified))
        if lost:
            problems.append("source missing: " + _frame_list(lost))
        segments.append({
            "take": slate["name"], "setup": slate["setup"],
            "first": low, "last": high, "length": length,
            "start_first": start_first, "start_last": start_last,
            "frames": frames, "assets": {asset.key for _, asset in frames},
            "eligible": not problems, "status": " · ".join(problems) or "eligible",
        })
    return segments


def _crop(context, cache, key, area):
    cached = cache.get(key)
    if cached is not None:
        return cached
    asset = context.asset(key)
    source = context.source(asset)
    cropped = np.zeros((*area.shape, 4), np.uint8)
    bounds = area.intersect(Box.extent(asset.width, asset.height))
    if bounds.area:
        target = Box(bounds.x0 - area.x0, bounds.y0 - area.y0,
                     bounds.x1 - area.x0, bounds.y1 - area.y0)
        cropped[target.slices] = source[bounds.slices]
    cache[key] = cropped
    return cropped


def _join_metrics(context, cache, key_a, key_b, area, threshold):
    a = _crop(context, cache, key_a, area)
    b = _crop(context, cache, key_b, area)
    shared = solid_mask(a, threshold) & solid_mask(b, threshold)
    common = count_mask(shared)
    if not common:
        return {"common": 0, "median_delta": None}
    _, delta = difference_image(a, b, shared)
    return {"common": common, "median_delta": rational(float(np.median(delta[shared])))}


def _solve(segments, first, last, join_ok):
    count = len(segments)
    conflict = [0] * count
    order_block = [0] * count
    for i in range(count):
        for j in range(count):
            if i == j:
                continue
            if segments[i]["assets"] & segments[j]["assets"]:
                conflict[j] |= 1 << i
            if segments[i]["take"] == segments[j]["take"] and segments[i]["last"] >= segments[j]["first"]:
                order_block[j] |= 1 << i
    lengths = [item["length"] for item in segments]
    covered = [0] * (1 << count)
    for mask in range(1, 1 << count):
        bit = mask & -mask
        covered[mask] = covered[mask ^ bit] + lengths[bit.bit_length() - 1]
    fronts = {first: {(0, -2): 0}}
    parents = {}
    for frame in range(first, last + 2):
        states = fronts.get(frame)
        if not states:
            continue
        for (mask, previous), runs in states.items():
            if frame <= last:
                nxt = (mask, -1)
                cost = runs + (0 if previous == -1 else 1)
                slot = fronts.setdefault(frame + 1, {})
                if cost < slot.get(nxt, 1 << 30):
                    slot[nxt] = cost
                    parents[(frame + 1, *nxt)] = ((frame, mask, previous), None)
            for index, segment in enumerate(segments):
                if mask >> index & 1 or mask & (conflict[index] | order_block[index]):
                    continue
                if not segment["start_first"] <= frame <= segment["start_last"]:
                    continue
                if previous >= 0 and not join_ok[previous][index]:
                    continue
                target = frame + segment["length"]
                nxt = (mask | (1 << index), index)
                slot = fronts.setdefault(target, {})
                if runs < slot.get(nxt, 1 << 30):
                    slot[nxt] = runs
                    parents[(target, *nxt)] = ((frame, mask, previous), index)

    def placements(mask, previous):
        found = []
        state = (last + 1, mask, previous)
        while state in parents:
            (prior_frame, prior_mask, prior_previous), index = parents[state]
            if index is not None:
                found.append((index, prior_frame))
            state = (prior_frame, prior_mask, prior_previous)
        found.reverse()
        return found

    def plan_for(mask, previous):
        sections = []
        cursor = first
        for index, start in placements(mask, previous):
            segment = segments[index]
            if start > cursor:
                sections.append({"kind": "retake", "start": cursor, "end": start - 1})
            sections.append({"kind": "segment", "index": index, "take": segment["take"],
                             "setup": segment["setup"], "first": segment["first"],
                             "last": segment["last"], "start": start,
                             "end": start + segment["length"] - 1})
            cursor = start + segment["length"]
        if cursor <= last:
            sections.append({"kind": "retake", "start": cursor, "end": last})
        return {"sections": sections, "covered": covered[mask],
                "retake_frames": (last - first + 1) - covered[mask],
                "sessions": sum(section["kind"] == "retake" for section in sections)}

    finals = [(covered[mask], runs, mask, previous)
              for (mask, previous), runs in fronts.get(last + 1, {}).items()]
    keep = min(finals, key=lambda item: (-item[0], item[1]))
    compact = min(finals, key=lambda item: (item[1], -item[0]))
    return {"keep": plan_for(keep[2], keep[3]), "compact": plan_for(compact[2], compact[3])}


def take_join_plan(context, raw):
    scene = context.scene
    first, last = inclusive_span(raw.get("span"), scene.first, scene.last)
    segments = _parse_segments(context, raw, first, last)
    eligible = [item for item in segments if item["eligible"]]
    threshold = number(raw.get("threshold"), "evidence opacity", .01, 1, .8)
    metrics = {}
    area = None
    minimum_common = jump_limit = None
    join_ok = []
    if eligible:
        width = min(asset.width for item in eligible for _, asset in item["frames"])
        height = min(asset.height for item in eligible for _, asset in item["frames"])
        area = Box.parse(raw.get("area"), Box.extent(width, height))
        if area.area > MAX_WITNESS_AREA:
            raise StudioError("Choose a smaller seam witness")
        minimum_common = whole(raw.get("minimum_common"), "minimum common pixels", 1, area.area,
                               min(250, area.area))
        jump_limit = number(raw.get("jump_limit"), "picture jump limit", .001, 2, .12)
        join_ok = [[False] * len(eligible) for _ in eligible]
        cache = {}
        for left, a in enumerate(eligible):
            for right, b in enumerate(eligible):
                if left == right or a["assets"] & b["assets"]:
                    continue
                if a["take"] == b["take"] and a["last"] >= b["first"]:
                    continue
                if (a["start_first"] + a["length"] > b["start_last"]
                        or b["start_first"] > a["start_last"] + a["length"]):
                    continue
                metrics[(left, right)] = _join_metrics(context, cache, a["frames"][-1][1].key,
                                                       b["frames"][0][1].key, area, threshold)
        for (left, right), metric in metrics.items():
            join_ok[left][right] = (metric["common"] >= minimum_common
                                    and metric["median_delta"] is not None
                                    and metric["median_delta"] <= jump_limit)
    plans = _solve(eligible, first, last, join_ok)
    rows = []
    for order, segment in enumerate(segments, 1):
        rows.append({
            "plan": "candidates", "section": f"segment {order}",
            "start": segment["start_first"], "end": segment["start_last"],
            "frames": segment["length"], "take": segment["take"],
            "originals": f'{segment["first"]}–{segment["last"]}', "detail": segment["status"],
        })
    titles = {"keep": "keep originals", "compact": "compact retakes"}
    for key in ("keep", "compact"):
        sections = plans[key]["sections"]
        for position, section in enumerate(sections):
            if section["kind"] == "retake":
                rows.append({"plan": titles[key], "section": "retake",
                             "start": section["start"], "end": section["end"],
                             "frames": section["end"] - section["start"] + 1,
                             "take": "", "originals": "", "detail": "left for retake"})
                continue
            detail = ""
            following = sections[position + 1] if position + 1 < len(sections) else None
            if following is not None and following["kind"] == "segment":
                metric = metrics.get((section["index"], following["index"]))
                if metric is not None:
                    detail = (f'join → {following["take"]} {following["first"]}: '
                              f'{metric["common"]} px, Δ {metric["median_delta"]}')
            rows.append({"plan": titles[key], "section": "originals",
                         "start": section["start"], "end": section["end"],
                         "frames": section["end"] - section["start"] + 1,
                         "take": section["take"],
                         "originals": f'{section["first"]}–{section["last"]}',
                         "detail": detail})
    summary = {
        "span": [first, last],
        "eligible_segments": len(eligible),
        "skipped_segments": len(segments) - len(eligible),
        "keep_covered": plans["keep"]["covered"],
        "keep_retake_frames": plans["keep"]["retake_frames"],
        "keep_sessions": plans["keep"]["sessions"],
        "compact_covered": plans["compact"]["covered"],
        "compact_retake_frames": plans["compact"]["retake_frames"],
        "compact_sessions": plans["compact"]["sessions"],
    }
    keep = choice(raw.get("keep"), "plan to keep", ("keep", "compact"), "keep")
    name = label(raw.get("plan_name"), "plan name", 48)
    if name:
        chosen = plans[keep]
        save_plan(context, name, {
            "name": name, "keep": keep, "span": [first, last],
            "sections": [{key: section[key] for key in ("take", "setup", "first", "last", "start")}
                         for section in chosen["sections"] if section["kind"] == "segment"],
            "retake": [[section["start"], section["end"]]
                       for section in chosen["sections"] if section["kind"] == "retake"],
            "covered": chosen["covered"], "sessions": chosen["sessions"],
            "witness": {"area": area.as_dict() if area else None, "threshold": threshold,
                        "minimum_common": minimum_common, "jump_limit": jump_limit},
        })
        summary["saved_plan"] = name
    return {
        "summary": summary,
        "rows": rows,
        "columns": ["plan", "section", "start", "end", "frames", "take", "originals", "detail"],
    }


def _runs(frames):
    frames = sorted(frames)
    if not frames:
        return []
    runs = []
    start = previous = frames[0]
    for frame in frames[1:]:
        if frame != previous + 1:
            runs.append((start, previous))
            start = frame
        previous = frame
    runs.append((start, previous))
    return runs


def session_schedule(plan, first, last, setup, margin, scene):
    cover = {}
    for section in plan["sections"]:
        length = section["last"] - section["first"] + 1
        for offset in range(length):
            cover[section["start"] + offset] = {
                "take": section["take"], "setup": section["setup"],
                "original": section["first"] + offset,
            }
    rows = []

    def add(start, stop, action, reason):
        rows.append({"start": start, "end": stop, "frames": stop - start + 1,
                     "seconds": round((stop - start + 1) / scene.fps, 5),
                     "action": action, "reasons": [reason]})

    for start, stop in _runs(frame for frame in range(first, last + 1) if frame not in cover):
        add(start, stop, "today · film gap", "Film gap in the join plan — capture today")

    def margin_chain(frames, inward):
        kept = []
        for frame in frames:
            current = cover.get(frame)
            if current is None or current["setup"] != setup:
                break
            if kept:
                inner = cover.get(frame + inward)
                if (inner is None or inner["take"] != current["take"]
                        or inner["original"] != current["original"] + inward):
                    break
            kept.append(frame)
        return kept

    kept = {"lead": [], "trail": []}
    short = {"lead": [], "trail": []}
    if margin:
        frames = list(range(first - 1, max(scene.first, first - margin) - 1, -1))
        kept["lead"] = margin_chain(frames, 1)
        short["lead"] = [frame for frame in frames if frame not in kept["lead"]]
        frames = list(range(last + 1, min(scene.last, last + margin) + 1))
        kept["trail"] = margin_chain(frames, -1)
        short["trail"] = [frame for frame in frames if frame not in kept["trail"]]
    for side, heading in (("lead", "Lead"), ("trail", "Trail")):
        if kept[side]:
            originals = [cover[frame]["original"] for frame in kept[side]]
            add(min(kept[side]), max(kept[side]), f"{side} margin kept",
                f"{heading} join margin held by {cover[kept[side][0]]['take']} originals "
                f"{min(originals)}–{max(originals)} at {setup}")
        if short[side]:
            add(min(short[side]), max(short[side]), f"today · {side} margin",
                f"{heading} join margin is short — capture these as retake today")
    summary = {
        "session": [first, last], "setup": setup, "margin": margin,
        "session_kept_originals": sum(1 for frame in range(first, last + 1) if frame in cover),
        "today_frames": sum(row["frames"] for row in rows if row["action"].startswith("today")),
        "lead_margin_kept": len(kept["lead"]), "lead_margin_short": len(short["lead"]),
        "trail_margin_kept": len(kept["trail"]), "trail_margin_short": len(short["trail"]),
    }
    return rows, summary
