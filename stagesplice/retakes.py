from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import csv
from io import StringIO

import numpy as np

from .composite import placement_at
from .joinplan import plan_entries, session_schedule
from .model import Box, RetakeNote, StudioError, choice, document, inclusive_span, label, number, switch, whole
from .pixels import projected_extent


@dataclass
class FrameReview:
    frame: int
    action: str
    reasons: list[str]
    open_notes: list[RetakeNote]
    visible_assets: list[str]
    missing_layers: list[str]
    offstage_layers: list[str]
    reference_layers: list[str]

    def as_dict(self):
        return {
            "frame": self.frame,
            "action": self.action,
            "reasons": self.reasons,
            "notes": [item.to_dict() for item in self.open_notes],
            "visible_assets": self.visible_assets,
            "missing_layers": self.missing_layers,
            "offstage_layers": self.offstage_layers,
            "reference_layers": self.reference_layers,
        }


def notes_by_frame(scene, start, end, layer_id=None):
    result = {frame: [] for frame in range(start, end + 1)}
    for note in scene.notes:
        if layer_id and note.layer not in (None, layer_id):
            continue
        if note.disposition == "cleared":
            continue
        for frame in range(max(note.start, start), min(note.end, end) + 1):
            result[frame].append(note)
    return result


def _role_layers(context, layer_id, include_props):
    if layer_id:
        return (context.scene.layer(layer_id),)
    roles = ("performer", "set", "prop") if include_props else ("performer", "set")
    return tuple(item for item in context.scene.layers if item.visible and item.role in roles)


def inspect_frame(context, frame, notes, layers, area, minimum_area):
    references = []
    missing = []
    offstage = []
    assets = []
    for layer in layers:
        placement = placement_at(layer, frame, context.available)
        if placement is None:
            missing.append(layer.id)
            continue
        source = placement.asset
        visible_bounds = projected_extent(placement.pose, source.width, source.height, area)
        if not visible_bounds.area:
            offstage.append(layer.id)
            continue
        if minimum_area > 0:
            _, opacity = context.layer_footprint(placement, visible_bounds)
            if np.count_nonzero(opacity >= .5) < minimum_area:
                offstage.append(layer.id)
                continue
        assets.append(source.key)
        if placement.evidence == "reference" or source.kind == "reference":
            references.append(layer.id)
    reasons = [item.reason for item in notes]
    if missing:
        reasons.append("A required layer has no placed image")
    if offstage:
        reasons.append("A required image does not meet the stage coverage threshold")
    if references:
        reasons.append("A reference image is present on a required layer")
    if not layers:
        reasons.append("The shot has no visible required layer")
    if missing or offstage or any(item.disposition == "reshoot" for item in notes):
        action = "shoot"
    elif notes or references or not layers:
        action = "review"
    else:
        action = "ready"
    return FrameReview(frame, action, reasons, notes, assets, missing, offstage, references)


def _compatible(previous, current):
    return (
        previous is not None
        and previous["end"] + 1 == current.frame
        and previous["action"] == current.action
        and previous["reasons"] == current.reasons
        and previous["required_layers"] == [current.missing_layers, current.offstage_layers, current.reference_layers]
    )


def group_work(frame_rows, fps):
    runs = []
    for row in frame_rows:
        previous = runs[-1] if runs else None
        if _compatible(previous, row):
            previous["end"] = row.frame
            previous["frames"] += 1
            previous["seconds"] = round(previous["frames"] / fps, 5)
            continue
        runs.append({
            "start": row.frame,
            "end": row.frame,
            "frames": 1,
            "seconds": round(1 / fps, 5),
            "action": row.action,
            "reasons": row.reasons,
            "required_layers": [row.missing_layers, row.offstage_layers, row.reference_layers],
        })
    return runs


def retake_board(context, raw):
    raw = document(raw, "board filter")
    scene = context.scene
    start, end = inclusive_span(raw.get("span"), scene.first, scene.last)
    area = Box.parse(raw.get("area"), scene.extent)
    include_props = switch(raw.get("include_props"), "include props")
    layer_id = raw.get("layer")
    selector = choice(raw.get("show"), "board filter", ("all", "open", "shoot", "review", "ready"), "all")
    minimum_area = int(number(raw.get("minimum_area"), "minimum visible pixels", 0, area.area, 0))
    layers = _role_layers(context, layer_id, include_props)
    notes = notes_by_frame(scene, start, end, layer_id)
    if minimum_area and area.area * (end - start + 1) * max(1, len(layers)) > 42_000_000:
        raise StudioError("Shorten the frame span or select a smaller witness area for exact coverage")
    all_rows = [inspect_frame(context, frame, notes[frame], layers, area, minimum_area)
                for frame in range(start, end + 1)]
    if selector == "all":
        visible = all_rows
    elif selector == "open":
        visible = [row for row in all_rows if row.action != "ready"]
    else:
        visible = [row for row in all_rows if row.action == selector]
    counts = Counter(row.action for row in all_rows)
    grouped = group_work(visible, scene.fps)
    summary = {
        "start": start, "end": end,
        "ready": counts["ready"], "review": counts["review"], "shoot": counts["shoot"],
        "visible_groups": len(grouped),
        "covered_required_layers": [layer.name for layer in layers],
    }
    plan_name = label(raw.get("plan"), "join plan", 48)
    if plan_name:
        plan = plan_entries(context, plan_name)
        summary["plan"] = plan["name"]
        gaps = 0
        for gap_start, gap_end in plan["retake"]:
            gap_start, gap_end = max(gap_start, start), min(gap_end, end)
            if gap_start > gap_end:
                continue
            grouped.append({
                "start": gap_start, "end": gap_end, "frames": gap_end - gap_start + 1,
                "seconds": round((gap_end - gap_start + 1) / scene.fps, 5),
                "action": "film gap",
                "reasons": [f"No original selected in join plan {plan['name']}"],
                "required_layers": [[], [], []],
            })
            gaps += 1
        summary["plan_film_gaps"] = gaps
        if raw.get("session") is not None:
            session_first, session_last = inclusive_span(raw.get("session"), *plan["span"],
                                                         name="today's capture span")
            setup = label(raw.get("setup"), "camera setup", 80)
            if not setup:
                raise StudioError("Enter the camera setup used for today's capture")
            margin = whole(raw.get("margin"), "join margin frames", 0, 24, 2)
            session_rows, session_summary = session_schedule(plan, session_first, session_last,
                                                             setup, margin, scene)
            grouped.extend(session_rows)
            summary.update(session_summary)
    return {
        "summary": summary,
        "rows": grouped,
        "frames": [row.as_dict() for row in visible],
        "columns": ["start", "end", "frames", "action", "reasons", "seconds"],
    }


def write_board_csv(result):
    file = StringIO(newline="")
    writer = csv.writer(file)
    writer.writerow(["first frame", "last frame", "frame count", "action", "reasons", "seconds"])
    for row in result["rows"]:
        writer.writerow([row["start"], row["end"], row["frames"], row["action"],
                         " | ".join(row["reasons"]), row["seconds"]])
    return file.getvalue().encode("utf-8-sig")


def frame_markers(context, raw):
    scene = context.scene
    start, end = inclusive_span(raw.get("span"), scene.first, scene.last)
    layer_id = raw.get("layer")
    layer = scene.layer(layer_id) if layer_id else None
    entries = []
    for selected in scene.layers:
        if layer is not None and selected.id != layer.id:
            continue
        for key in selected.keys:
            if key.frame < start or key.frame > end:
                continue
            if not key.note and key.evidence == "original":
                continue
            asset = context.available.get(key.asset)
            entries.append({
                "frame": key.frame,
                "layer": selected.name,
                "source": asset.name if asset else None,
                "evidence": key.evidence,
                "note": key.note,
                "stage_position": [key.pose.x, key.pose.y],
            })
    entries.sort(key=lambda item: (item["frame"], item["layer"]))
    return {
        "summary":{"marker_count":len(entries), "start":start, "end":end},
        "rows":entries,
        "columns":["frame", "layer", "source", "evidence", "note", "stage_position"],
    }


def stage_availability(context, raw):
    scene = context.scene
    start, end = inclusive_span(raw.get("span"), scene.first, scene.last)
    entries = []
    for layer in _role_layers(context, raw.get("layer"), True):
        placed = [placement_at(layer, frame, context.available) for frame in range(start, end + 1)]
        active = [row for row in placed if row is not None]
        held = sum(row.held for row in active)
        key = sum(row.inbetween == "key" for row in active)
        linear = sum(row.inbetween == "linear" for row in active)
        reference = sum(row.evidence == "reference" or row.asset.kind == "reference" for row in active)
        entries.append(dict(layer=layer.name, placed=len(active), missing=len(placed)-len(active),
                            keyed=key, held=held, interpolated=linear, references=reference))
    return {
        "summary":{"start":start, "end":end, "required_layers":len(entries)},
        "rows":entries,
        "columns":["layer", "placed", "missing", "keyed", "held", "interpolated", "references"],
    }
