from __future__ import annotations

from collections import Counter
import math

import numpy as np
from scipy import ndimage

from .composite import frame_delta
from .model import Box, StudioError, inclusive_span, number, point, whole
from .pixels import (alpha_overlay, connected_regions, paint_mask, safe_percentile,
                     solid_mask, support_bounds)


PALETTE = (
    (244, 172, 67), (90, 222, 184), (232, 100, 132), (100, 150, 252),
    (190, 150, 244), (217, 227, 99), (78, 198, 240), (244, 135, 110),
)


def cropped(context, raw, name="area"):
    return Box.parse(raw.get(name), context.scene.extent)


def rational(value, decimals=4):
    if not math.isfinite(float(value)):
        return None
    return round(float(value), decimals)


def count_mask(value):
    return int(np.count_nonzero(value))


def measure_pick(context, raw):
    frame = context.scene.frame(raw.get("frame"))
    x, y = point(raw.get("point"), "stage point", extent=context.scene.extent)
    root = Box(round(x), round(y), round(x) + 1, round(y) + 1)
    composite = context.render(frame, root, inspect=True)
    reading = composite.measured_pixel(x, y)
    return {
        "summary":{key:reading[key] for key in ("point", "rgba", "visible_owner")},
        "rows":reading["evidence"],
        "columns":["name", "source", "source_frame", "source_pixel", "layer_alpha", "visible_alpha",
                   "within_original", "inbetween"],
    }


def area_ownership(context, raw):
    area = cropped(context, raw)
    frame = context.scene.frame(raw.get("frame"))
    threshold = number(raw.get("threshold"), "visible alpha threshold", .002, 1, .4)
    composite = context.render(frame, area, inspect=True)
    opaque = composite.final_alpha >= threshold
    owner = composite.owner.copy()
    owner[~opaque] = -1
    hist = np.bincount(owner.ravel() + 1, minlength=len(composite.placements) + 1)
    overlay = np.zeros((*area.shape, 4), dtype=np.uint8)
    rows = []
    for i, section in enumerate(composite.projections):
        shade = PALETTE[i % len(PALETTE)]
        raw_count = count_mask(section.alpha >= threshold)
        visible_count = count_mask(section.visible >= threshold)
        outright = owner == i
        overlay[outright] = (*shade, 166)
        rows.append({
            "layer": section.placement.layer.name,
            "asset": section.placement.asset.name,
            "raw_pixels": raw_count,
            "visible_pixels": visible_count,
            "foremost_pixels": int(hist[i + 1]),
            "alpha_weighted_pixels": rational(np.sum(section.visible)),
            "hidden_pixels": count_mask((section.alpha >= threshold) & ~(section.visible >= threshold)),
        })
    return {
        "summary":{"frame":frame, "area":area.as_dict(), "covered_pixels":int(hist[1:].sum()),
                   "uncovered_pixels":int(hist[0]), "threshold":threshold},
        "rows":rows,
        "columns":["layer", "asset", "raw_pixels", "hidden_pixels", "visible_pixels", "foremost_pixels",
                   "alpha_weighted_pixels"],
        "image":alpha_overlay(composite.image, overlay),
    }


def region_records(mask, area, minimum, *, connectivity=8, largest=60):
    labels, found, full_count = connected_regions(mask, connectivity=connectivity, limit=largest)
    selected = []
    for key, pixels, extent in found:
        if pixels < minimum:
            break
        iy, ix = extent
        bounds = Box(ix.start + area.x0, iy.start + area.y0,
                     ix.stop + area.x0, iy.stop + area.y0)
        selected.append((key, pixels, bounds))
    return labels, selected, full_count


def required_overlap(context, raw):
    area = cropped(context, raw)
    frame = context.scene.frame(raw.get("frame"))
    threshold = number(raw.get("threshold"), "alpha threshold", .05, .95, .5)
    minimum = whole(raw.get("minimum_size"), "minimum visible area", 1, area.area, 8)
    front_id = raw.get("front")
    back_id = raw.get("back")
    if not front_id or not back_id or front_id == back_id:
        raise StudioError("Choose two different layers")
    comp = context.render(frame, area, inspect=True)
    front, back = comp.projected(front_id), comp.projected(back_id)
    if front is None or back is None:
        raise StudioError("Both layers need a visible image at this frame")
    fronts = front.alpha >= threshold
    backs = back.alpha >= threshold
    covers = fronts & backs
    visible = (back.visible >= threshold) & covers
    labels, regions, total = region_records(covers, area, minimum)
    rows = []
    for key, n, bounds in regions:
        mask = labels == key
        visible_here = count_mask(visible & mask)
        rows.append({"overlap":len(rows) + 1, "pixels":n, "back_visible":visible_here,
                     "back_hidden":n - visible_here, "bounds":bounds.as_dict()})
    over = paint_mask(covers & ~visible, (232, 92, 123))
    over[visible] = (94, 218, 171, 180)
    stack = [item.layer.id for item in comp.placements]
    return {
        "summary":{"area":area.as_dict(), "frame":frame, "front":front.placement.layer.name,
                   "back":back.placement.layer.name, "front_above_back":stack.index(front_id)>stack.index(back_id),
                   "overlap_pixels":count_mask(covers), "regions_seen":total,
                   "visible_back_pixels":count_mask(visible)},
        "rows":rows,
        "columns":["overlap", "pixels", "back_visible", "back_hidden", "bounds"],
        "image":alpha_overlay(comp.image, over),
    }


def evidence_gaps(context, raw):
    frame = context.scene.frame(raw.get("frame"))
    area = cropped(context, raw)
    threshold = number(raw.get("threshold"), "alpha floor", .05, .99, .5)
    minimum = whole(raw.get("minimum_size"), "smallest gap", 1, area.area, 16)
    composite = context.render(frame, area)
    gaps = composite.final_alpha < threshold
    labels, regions, all_regions = region_records(gaps, area, minimum, connectivity=4)
    paint = np.zeros((*area.shape, 4), dtype=np.uint8)
    rows = []
    for key, pixels, bounds in regions:
        selected = labels == key
        touches = bounds.x0 == area.x0 or bounds.x1 == area.x1 or bounds.y0 == area.y0 or bounds.y1 == area.y1
        rows.append(dict(gap=len(rows)+1, pixels=pixels, bounds=bounds.as_dict(), touches_border=touches))
        paint[selected] = (230, 141, 52, 205) if touches else (236, 92, 129, 205)
    return {
        "summary":{"frame":frame, "area":area.as_dict(), "gaps_found":all_regions,
                   "gaps_listed":len(rows), "missing_pixels":count_mask(gaps)},
        "rows":rows,
        "columns":["gap", "pixels", "bounds", "touches_border"],
        "image":alpha_overlay(composite.image, paint),
    }


def compare_frames(context, raw):
    scene = context.scene
    first = scene.frame(raw.get("frame"))
    second = scene.frame(raw.get("other"))
    if first == second:
        raise StudioError("Choose two different frames")
    area = cropped(context, raw)
    threshold = number(raw.get("threshold"), "change threshold", .001, 1, .1)
    mode = raw.get("mode", "overlay")
    if mode not in ("overlay", "difference", "wipe"):
        raise StudioError("Choose overlay, difference or wipe")
    left = context.render(first, area)
    right = context.render(second, area)
    fields = frame_delta(left, right, threshold)
    shared, a, b = (fields[key] for key in ("shared", "only_a", "only_b"))
    stressed = fields["stressed"]
    pixels = fields["pixel_delta"]
    delta = np.zeros((*area.shape, 4), dtype=np.uint8)
    delta[stressed] = (246, 171, 70, 180)
    delta[a] = (232, 98, 143, 218)
    delta[b] = (78, 211, 172, 218)
    if mode == "difference":
        result = delta
    elif mode == "wipe":
        split = int(area.width * number(raw.get("split"), "wipe fraction", 0, 1, .5))
        result = right.image.copy()
        result[:, :split] = left.image[:, :split]
    else:
        result = alpha_overlay(left.image, delta)
    return {
        "summary": {"first":first, "second":second, "area":area.as_dict(),
                    "shared_pixels":count_mask(shared), "changed_shared_pixels":count_mask(stressed),
                    "only_first_pixels":count_mask(a), "only_second_pixels":count_mask(b),
                    "shared_delta_percentiles":safe_percentile(pixels[shared])},
        "rows":[{"section":"Shared color change", "pixels":count_mask(stressed)},
                {"section":f"Only in {first}", "pixels":count_mask(a)},
                {"section":f"Only in {second}", "pixels":count_mask(b)}],
        "columns":["section", "pixels"],
        "image":result,
    }


def background_safety(context, raw):
    scene = context.scene
    area = cropped(context, raw)
    start, end = inclusive_span(raw.get("span"), scene.first, scene.last)
    if area.area * (end - start + 1) > 18_000_000:
        raise StudioError("Narrow the time span or select a smaller inspection area")
    check_id = raw.get("layer")
    if not check_id:
        raise StudioError("Choose a background layer")
    scene.layer(check_id)
    threshold = number(raw.get("threshold"), "alpha floor", .05, .99, .5)
    evidence = np.ones(area.shape, dtype=bool)
    counts = np.zeros(area.shape, dtype=np.uint16)
    rows = []
    for frame in range(start, end + 1):
        rendering = context.render(frame, area, only=(check_id,))
        support = solid_mask(rendering.image, threshold)
        evidence &= support
        counts += support
        bounds = support_bounds(support, (area.x0, area.y0))
        rows.append({"frame":frame, "known_pixels":count_mask(support),
                     "missing_pixels":area.area-count_mask(support),
                     "visible_bounds":bounds.as_dict() if bounds else None})
    never = counts == 0
    mixed = ~never & ~evidence
    view = paint_mask(mixed, (245, 159, 62))
    view[never] = (238, 77, 129, 200)
    return {
        "summary":{"start":start, "end":end, "always_covered":count_mask(evidence),
                   "uncovered_all_frames":count_mask(never), "intermittent":count_mask(mixed),
                   "area":area.as_dict()},
        "rows":rows,
        "columns":["frame", "known_pixels", "missing_pixels", "visible_bounds"],
        "image":view,
    }


def selective_margin(context, raw):
    area = cropped(context, raw)
    frame = context.scene.frame(raw.get("frame"))
    selection = raw.get("layer")
    rendering = context.render(frame, area, inspect=True)
    target = rendering.projected(selection)
    if target is None:
        raise StudioError("Choose a visible layer")
    alpha = number(raw.get("threshold"), "alpha threshold", .05, .95, .5)
    mask = target.visible >= alpha
    visible_bounds = support_bounds(mask, (area.x0, area.y0))
    if visible_bounds is None:
        return {"summary":{"frame":frame, "visible_pixels":0, "area":area.as_dict()},
                "rows":[], "columns":["side", "clearance", "clipped_pixels"]}
    edges = {
        "left": (visible_bounds.x0 - area.x0, mask[:, 0]),
        "right": (area.x1 - visible_bounds.x1, mask[:, -1]),
        "top": (visible_bounds.y0 - area.y0, mask[0]),
        "bottom": (area.y1 - visible_bounds.y1, mask[-1]),
    }
    rows = [dict(side=side, clearance=clearance, clipped_pixels=count_mask(bits))
            for side, (clearance, bits) in edges.items()]
    outline = mask & ~ndimage.binary_erosion(mask)
    margin = whole(raw.get("margin"), "safe margin", 0, max(area.width, area.height), 12)
    yy, xx = np.ogrid[:area.height, :area.width]
    close = (xx < margin) | (xx >= area.width - margin) | (yy < margin) | (yy >= area.height - margin)
    overlay = paint_mask(outline, (70, 222, 184))
    overlay[outline & close] = (238, 100, 130, 235)
    return {
        "summary":{"frame":frame, "bounds":visible_bounds.as_dict(), "area":area.as_dict(),
                   "visible_pixels":count_mask(mask), "inside_safe_margin":count_mask(mask & ~close),
                   "edge_margin_pixels":count_mask(mask & close)},
        "rows":rows,
        "columns":["side", "clearance", "clipped_pixels"],
        "image":alpha_overlay(rendering.image, overlay),
    }
