from __future__ import annotations

from collections import Counter
import math

import numpy as np
from PIL import Image, ImageDraw

from .evidence import count_mask, rational
from .model import Box, StudioError, inclusive_span, number, point, whole
from .pixels import pose_point, support_bounds

# Re-exported so callers can find the hold planner next to exposure_runs.
from .holds import (  # noqa: F401
    HoldInfeasible,
    build_hold_plan as plan_holds,
    hold_plan_tool,
    schedule_gif,
    schedule_from_raw,
)

# Domain-language aliases.
hold_plan = hold_plan_tool
plan_exposure_holds = plan_holds


def _layer(context, raw):
    layer_id = raw.get("layer")
    if not layer_id:
        raise StudioError("Choose a layer to measure")
    return context.scene.layer(layer_id)


def _span(context, raw):
    scene = context.scene
    return inclusive_span(raw.get("span"),scene.first,scene.last)


def _relative_pivot(placement, p):
    return (placement.asset.width-1)*p[0], (placement.asset.height-1)*p[1]


def _pivot_track(context, layer, begin, end, pivot):
    for frame in range(begin,end+1):
        placed = context.layer_at(frame,layer.id)
        if placed is None or placed.pose.opacity == 0:
            yield frame,None,None
            continue
        px,py = _relative_pivot(placed,pivot)
        source = context.source(placed.asset)
        support = float(source[round(py),round(px),3])/255
        if support < .4:
            yield frame,placed,None
            continue
        x,y = pose_point(placed.pose,(placed.asset.width,placed.asset.height),px,py)
        yield frame, placed, (x,y)


def _stage_mark(canvas, points, area):
    result = Image.fromarray(canvas,"RGBA")
    marker = Image.new("RGBA",result.size,(0,0,0,0))
    draw = ImageDraw.Draw(marker)
    previous = None
    for frame, p in points:
        if p is None:
            previous = None
            continue
        coordinate = p[0]-area.x0,p[1]-area.y0
        if previous is not None:
            draw.line([previous,coordinate],fill=(239,188,77,220),width=2)
        x,y = coordinate
        draw.ellipse([x-3,y-3,x+3,y+3],fill=(96,218,174,245),outline=(42,89,88,255))
        if previous is None:
            draw.text((x+6,y-11),str(frame),fill=(255,231,162,255))
        previous = coordinate
    result.alpha_composite(marker)
    return np.asarray(result)


def pivot_path(context, raw):
    layer = _layer(context,raw)
    begin,end = _span(context,raw)
    pivot_raw = raw.get("pivot", [.5,.5])
    if not isinstance(pivot_raw,list) or len(pivot_raw)!=2:
        raise StudioError("Specify the horizontal and vertical fractions of the source pivot")
    px = number(pivot_raw[0],"source pivot x",0,1)
    py = number(pivot_raw[1],"source pivot y",0,1)
    previous = None
    rest = []
    points = []
    travel = 0.
    for frame, placement, where in _pivot_track(context,layer,begin,end,(px,py)):
        points.append((frame,where))
        if where is None:
            rest.append({"frame":frame,"state":"no source evidence","position":None,"step":None})
            previous = None
            continue
        stride = math.dist(previous,where) if previous is not None else None
        if stride is not None:
            travel += stride
        rest.append({
            "frame":frame,"state":placement.inbetween,"source":placement.asset.name,
            "position":[rational(i) for i in where],"step":rational(stride) if stride is not None else None,
            "speed_px_per_second":rational(stride*context.scene.fps) if stride is not None else None,
            "angle":placement.pose.angle,
        })
        previous = where
    roi = Box.parse(raw.get("area"),context.scene.extent)
    selected = context.scene.frame(raw.get("frame",begin))
    rendering = context.render(selected,roi)
    paint = _stage_mark(rendering.image,points,roi)
    return {
        "summary":{"layer":layer.name,"begin":begin,"end":end,"path_length_px":rational(travel),
                   "evidence_count":sum(point is not None for _,point in points)},
        "rows":rest,
        "columns":["frame","state","position","step","speed_px_per_second","angle","source"],
        "image":paint,
    }


def rotation_steps(context, raw):
    layer = _layer(context,raw)
    start,end = _span(context,raw)
    limit = number(raw.get("angle_limit"),"maximum angle step",.1,180,15)
    jump = number(raw.get("position_limit"),"maximum translation step",.1,500,18)
    rows = []
    previous = None
    for frame in range(start,end+1):
        placement=context.layer_at(frame,layer.id)
        if placement is None:
            rows.append({"frame":frame,"state":"missing","rotation":None,"translation":None})
            previous=None
            continue
        pose=placement.pose
        if previous is None:
            rows.append({"frame":frame,"state":"initial","rotation":None,"translation":None})
        else:
            prior=previous.pose
            angle=(pose.angle-prior.angle+180)%360-180
            travel=math.hypot(pose.x-prior.x,pose.y-prior.y)
            scale=math.log2(pose.scale/prior.scale)
            flags=[]
            if placement.asset.key != previous.asset.key:
                flags.append("source switch")
            if pose.flip != prior.flip:
                flags.append("mirror switch")
            if abs(angle)>limit:
                flags.append("rotation")
            if travel>jump:
                flags.append("translation")
            rows.append({"frame":frame,"state":" | ".join(flags) if flags else "continuous",
                         "rotation":rational(angle),"translation":rational(travel),
                         "log_scale_step":rational(scale)})
        previous=placement
    return {
        "summary":{"layer":layer.name,"checked":len(rows),"flagged":sum(
            row["state"] not in ("continuous","initial","missing") for row in rows)},
        "rows":rows,
        "columns":["frame","state","rotation","translation","log_scale_step"],
    }


def _pose_key(placement):
    if placement is None:
        return None
    p = placement.pose
    return (placement.asset.key,round(p.x,5),round(p.y,5),round(p.angle%360,5),
            round(p.opacity,5),round(p.scale,5),p.flip)


def exposure_runs(context, raw):
    layer = _layer(context,raw)
    start,end = _span(context,raw)
    rows = []
    prev = object()
    for frame in range(start,end+1):
        placement = context.layer_at(frame,layer.id)
        current = _pose_key(placement)
        if current == prev:
            row = rows[-1]
            row["end"] = frame
            row["frames"] += 1
            row["seconds"] = rational(row["frames"]/context.scene.fps)
            continue
        rows.append({
            "start":frame,"end":frame,"frames":1,"seconds":rational(1/context.scene.fps),
            "source":placement.asset.name if placement else None,
            "keyframe":placement.origin_frame if placement else None,
            "state":placement.evidence if placement else "missing",
            "held":placement.held if placement else False,
        })
        prev = current
    counts = Counter(row["frames"] for row in rows if row["source"] is not None)
    performed = sum(row["frames"] for row in rows if row["source"] is not None)
    return {
        "summary":{"layer":layer.name,"runs":len(rows),"placed_frames":performed,
                   "uncovered_frames":end-start+1-performed,
                   "run_lengths":{str(x):n for x,n in sorted(counts.items())}},
        "rows":rows,
        "columns":["start","end","frames","seconds","source","keyframe","state"],
    }


def track_containment(context, raw):
    layer = _layer(context,raw)
    first,last = _span(context,raw)
    canvas = context.scene.extent
    bbox = Box.parse(raw.get("area"),canvas)
    threshold = number(raw.get("threshold"),"alpha floor",.05,.99,.5)
    border = whole(raw.get("margin"),"margin",0,max(bbox.width,bbox.height),10)
    if canvas.area*(last-first+1) > 16_000_000:
        raise StudioError("Shorten the frame range for exact containment")
    rows = []
    for frame in range(first,last+1):
        render = context.render(frame, canvas, inspect=True)
        projection = render.projected(layer.id)
        if projection is None:
            rows.append({"frame":frame,"covered":None,"outside":None,"near_edge":None,"state":"missing"})
            continue
        actual = projection.visible >= threshold
        selected = actual[bbox.slices]
        count = count_mask(actual)
        here = count_mask(selected)
        safe = count_mask(selected[border:-border,border:-border]) if border>0 else here
        status = "hidden" if not count else ("partly out" if count>here else "inside")
        hull = support_bounds(actual)
        rows.append({"frame":frame,"covered":here,"outside":count-here,
                     "near_edge":here-safe,"visible_bounds":hull.as_dict() if hull else None,"state":status})
    return {
        "summary":{"layer":layer.name,"begin":first,"end":last,"area":bbox.as_dict(),"margin":border,
                   "fully_inside":sum(row["state"]=="inside" for row in rows)},
        "rows":rows,
        "columns":["frame","state","covered","outside","near_edge","visible_bounds"],
    }


def _paired_motion(first, second):
    return {
        "separation_px":math.dist(first,second),
        "angle":math.degrees(math.atan2(second[1]-first[1],second[0]-first[0])),
        "midpoint":[(first[0]+second[0])/2,(first[1]+second[1])/2],
    }


def paired_anchors(context, raw):
    layer = _layer(context,raw)
    first,last = _span(context,raw)
    extent = Box.extent(10000,10000)
    a = point(raw.get("first_anchor",[2500,5000]),"first normalized anchor",extent=extent)
    b = point(raw.get("second_anchor",[7500,5000]),"second normalized anchor",extent=extent)
    if math.dist(a,b)<10:
        raise StudioError("Choose two separate anchor points")
    a = a[0]/9999,a[1]/9999
    b = b[0]/9999,b[1]/9999
    one = _pivot_track(context,layer,first,last,a)
    two = _pivot_track(context,layer,first,last,b)
    drawings = []
    rows = []
    for (frame,p1,x),(same,p2,y) in zip(one,two):
        if x is None or y is None:
            rows.append({"frame":frame,"state":"anchor absent","separation_px":None})
            drawings.append((frame,None))
            continue
        motion = _paired_motion(x,y)
        if motion["separation_px"] < .5:
            rows.append({"frame":frame,"state":"anchors merge","separation_px":None})
            drawings.append((frame,None))
            continue
        rows.append({"frame":frame,"state":"measured","first_stage":[rational(i) for i in x],
                     "second_stage":[rational(i) for i in y],"midpoint":[rational(i) for i in motion["midpoint"]],
                     "heading":rational(motion["angle"]),"separation_px":rational(motion["separation_px"])})
        drawings.append((frame,motion["midpoint"]))
    area=Box.parse(raw.get("area"),context.scene.extent)
    selected=context.scene.frame(raw.get("frame",first))
    rendering=context.render(selected,area)
    return {
        "summary":{"layer":layer.name,"start":first,"end":last,"anchor_a":list(a),"anchor_b":list(b),
                   "measured_frames":sum(row["state"]=="measured" for row in rows)},
        "rows":rows,
        "columns":["frame","state","first_stage","second_stage","midpoint","heading","separation_px"],
        "image":_stage_mark(rendering.image,drawings,area),
    }
