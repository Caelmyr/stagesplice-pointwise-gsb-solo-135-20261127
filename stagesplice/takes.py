from __future__ import annotations

from collections import defaultdict
from datetime import datetime
import math

import numpy as np

from .evidence import count_mask, rational
from .model import Box, StudioError, document, label, list_value, number, switch, token, whole
from .pixels import (alpha_overlay, connected_regions, difference_image, encoded_luma,
                     paint_mask, safe_percentile, solid_mask)


PREFIX = "Take • "


def _shoot_stamp(value):
    text = label(value, "capture time", 40)
    if not text:
        return None
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError as error:
        raise StudioError("Enter capture time in ISO format") from error
    if stamp.tzinfo is None:
        raise StudioError("Capture time must include its UTC offset")
    return stamp.isoformat(timespec="seconds")


def parse_take(context, raw):
    raw = document(raw, "capture slate")
    name = label(raw.get("name"), "take name", 48)
    if not name:
        raise StudioError("Enter a take name")
    setup = label(raw.get("setup"), "camera setup", 80, "Unmarked camera")
    captured = list_value(raw.get("frames", []), "captured images", 120, 1)
    entries = []
    seen_frames = set()
    ids = set()
    for value in captured:
        value = document(value, "capture entry")
        order = whole(value.get("original_frame"), "original frame number", 1, 100_000)
        if order in seen_frames:
            raise StudioError("Each take frame number must be unique")
        source = context.asset(value.get("asset"))
        if source.key in ids:
            raise StudioError("A capture cannot occupy two original frame numbers in the same take")
        if source.origin == "derived":
            raise StudioError("A cutout working copy cannot be entered as the original capture")
        seen_frames.add(order)
        ids.add(source.key)
        entries.append({
            "original_frame":order,
            "asset":source.key,
            "note":label(value.get("note"), "original capture note", 140),
            "proof":switch(value.get("proof"), "verified on set"),
            "time":_shoot_stamp(value.get("time")),
        })
    return {"name":name, "setup":setup, "frames":sorted(entries,key=lambda entry:entry["original_frame"])}


def saved_take_markers(context):
    records = []
    for marker in context.studio.saved_markers(context.shot.id):
        if not marker["name"].startswith(PREFIX):
            continue
        values = marker["values"]
        if "frames" not in values or "name" not in values or "setup" not in values:
            continue
        records.append({**values, "modified":marker["modified"]})
    return records


def save_take(context, raw):
    take = parse_take(context,raw)
    existing_names = {item["name"] for item in saved_take_markers(context)}
    if len(existing_names)>=12 and take["name"] not in existing_names:
        raise StudioError("A shot can retain at most twelve capture slates")
    context.studio.save_marker(context.shot.id,PREFIX+take["name"],take)
    return take


def take_entries(context, name):
    for take in saved_take_markers(context):
        if take["name"] == name:
            return take
    raise StudioError("Choose a saved capture slate")


def take_contact(context, raw):
    slate = take_entries(context,raw.get("take"))
    start = whole(raw.get("first"), "first original frame", 1,100_000,1)
    end = whole(raw.get("last"),"last original frame",start,100_000,100_000)
    rows = []
    previous = None
    gaps = []
    equal = defaultdict(list)
    for entry in slate["frames"]:
        frame = entry["original_frame"]
        if frame<start or frame>end:
            continue
        if previous is not None and frame>previous+1:
            gaps.append([previous+1,frame-1])
        previous=frame
        asset = context.available.get(entry["asset"])
        if asset is None:
            rows.append({"original_frame":frame,"proof":"source missing","note":entry.get("note","")})
            continue
        equal[asset.sha256].append(frame)
        rows.append({
            "original_frame":frame,
            "proof":"set verified" if entry["proof"] else "slate only",
            "image":asset.name,
            "size":[asset.width,asset.height],
            "source":asset.origin,
            "note":entry.get("note",""),
            "capture_time":entry.get("time"),
            "first_use":equal[asset.sha256][0],
        })
    return {
        "summary":{"take":slate["name"],"setup":slate["setup"],"shown":len(rows),"gap_spans":gaps,
                   "repeated_bytes":[frames for frames in equal.values() if len(frames)>1]},
        "rows":rows,
        "columns":["original_frame","image","proof","size","capture_time","first_use","note"],
    }


def take_point(context, raw):
    slate = take_entries(context,raw.get("take"))
    frame = whole(raw.get("original_frame"),"original frame",1,100_000)
    row = next((entry for entry in slate["frames"] if entry["original_frame"]==frame),None)
    if row is None:
        raise StudioError("The slate has no recorded image at that original frame")
    asset = context.asset(row["asset"])
    rect = Box.parse(raw.get("area"),Box.extent(asset.width,asset.height))
    source = context.source(asset)[rect.slices]
    pixels = solid_mask(source,.5)
    values = encoded_luma(source)[pixels]
    return {
        "summary":{"take":slate["name"],"stage_setup":slate["setup"],"original_frame":frame,"proof":row["proof"],
                   "asset":asset.name,"area":rect.as_dict(),"source_pixels":count_mask(pixels),
                   "luma_percentiles":safe_percentile(values)},
        "rows":[{"name":"Marker recorded at capture","value":row.get("note","")},
                {"name":"Captured at","value":row.get("time")},
                {"name":"Working dimensions","value":[asset.width,asset.height]}],
        "columns":["name","value"],
        "image":source,
    }


def _selection_pair(context, raw):
    first = take_entries(context,raw.get("first_take"))
    second = take_entries(context,raw.get("second_take"))
    a = whole(raw.get("a"),"first slate frame",1,100_000)
    b = whole(raw.get("b"),"second slate frame",1,100_000)
    if first["name"]==second["name"] and a==b:
        raise StudioError("Choose two distinct captures")
    row_a=next((row for row in first["frames"] if row["original_frame"]==a),None)
    row_b=next((row for row in second["frames"] if row["original_frame"]==b),None)
    if row_a is None or row_b is None:
        raise StudioError("Both slates need the specified original frame")
    return first,second,row_a,row_b


def stage_join_preview(context, raw):
    first,second,row_a,row_b = _selection_pair(context,raw)
    asset_a = context.asset(row_a["asset"])
    asset_b = context.asset(row_b["asset"])
    width,height = min(asset_a.width,asset_b.width),min(asset_a.height,asset_b.height)
    extent = Box.extent(width,height)
    roi = Box.parse(raw.get("area"),extent)
    if roi.area>3_000_000:
        raise StudioError("Choose a smaller seam witness")
    a = context.source(asset_a)[roi.slices]
    b = context.source(asset_b)[roi.slices]
    floor = number(raw.get("threshold"),"evidence opacity",.01,1,.8)
    shared_a = solid_mask(a,floor)
    shared_b = solid_mask(b,floor)
    common = shared_a & shared_b
    floor_gap = number(raw.get("change_floor"),"linear color change",.005,1,.12)
    diff, delta = difference_image(a,b,common)
    change = common & (delta>floor_gap)
    isolated = (shared_a ^ shared_b)
    marks = paint_mask(isolated,(232,94,139),200)
    blended = alpha_overlay(a,diff)
    outlined = alpha_overlay(blended,marks)
    indicator,found,_ = connected_regions(change,limit=10)
    rows = []
    for key,pixels,sub in found:
        if pixels<3:
            continue
        yy,xx = sub
        median = np.median(delta[sub][indicator[sub]==key])
        rows.append({
            "patch":len(rows)+1,
            "pixels":pixels,
            "mid_delta":rational(median),
            "area":Box(xx.start+roi.x0,yy.start+roi.y0,xx.stop+roi.x0,yy.stop+roi.y0).as_dict(),
        })
    return {
        "summary":{"first":first["name"],"second":second["name"],"first_frame":row_a["original_frame"],
                   "second_frame":row_b["original_frame"],"setup_match":first["setup"]==second["setup"],
                   "verified_pair":row_a["proof"] and row_b["proof"],"common":count_mask(common),
                   "isolated":count_mask(isolated),"marked":count_mask(change),"area":roi.as_dict()},
        "rows":rows,
        "columns":["patch","pixels","mid_delta","area"],
        "image":outlined,
    }


def _parse_time(value):
    return datetime.fromisoformat(value).timestamp() if value else None


def camera_cadence(context, raw):
    slate = take_entries(context,raw.get("take"))
    rows = []
    prior = None
    previous_frame = None
    for row in slate["frames"]:
        at = _parse_time(row.get("time"))
        if at is None:
            rows.append({"original_frame":row["original_frame"],"status":"no timestamp","elapsed":None})
            continue
        elapsed = None if prior is None else at-prior
        stride = None if previous_frame is None else row["original_frame"]-previous_frame
        status = "start"
        if elapsed is not None:
            status = "later" if elapsed > 0 else ("same timestamp" if elapsed == 0 else "out of time order")
        rows.append({
            "original_frame":row["original_frame"],"status":status,"elapsed":elapsed,
            "frame_stride":stride,"seconds_per_frame":rational(elapsed/stride) if stride else None,
        })
        previous_frame,prior=row["original_frame"],at
    positive = [item["seconds_per_frame"] for item in rows if item.get("elapsed") and item["elapsed"]>0]
    moments = np.asarray(positive)
    return {
        "summary":{"take":slate["name"],"setup":slate["setup"],"cadence_percentiles":safe_percentile(moments),
                   "missing_timestamps":sum(row["status"]=="no timestamp" for row in rows)},
        "rows":rows,
        "columns":["original_frame","status","frame_stride","elapsed","seconds_per_frame"],
    }


def slate_stage_links(context, raw):
    slate = take_entries(context,raw.get("take"))
    by_asset = defaultdict(list)
    for layer in context.scene.layers:
        for key in layer.keys:
            if key.asset is not None:
                by_asset[key.asset].append({"layer":layer.name,"keyframe":key.frame,
                                            "reference":key.evidence=="reference"})
    rows = []
    for row in slate["frames"]:
        key = row["asset"]
        asset = context.available.get(key)
        uses = by_asset[key]
        rows.append({
            "original_frame":row["original_frame"],"asset":asset.name if asset else None,
            "direct_stage_keys":[f'{placement["layer"]} #{placement["keyframe"]}' for placement in uses
                                 if not placement["reference"]],
            "reference_stage_keys":[f'{placement["layer"]} #{placement["keyframe"]}' for placement in uses
                                    if placement["reference"]],
            "verified":row.get("proof",False),
        })
    return {
        "summary":{"take":slate["name"],"linked_images":sum(bool(row["direct_stage_keys"]) for row in rows),
                   "reference_images":sum(bool(row["reference_stage_keys"]) for row in rows),
                   "unlinked_images":sum(not row["direct_stage_keys"] and not row["reference_stage_keys"]
                                         for row in rows)},
        "rows":rows,
        "columns":["original_frame","asset","direct_stage_keys","reference_stage_keys","verified"],
    }
