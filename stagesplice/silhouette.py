from __future__ import annotations

from collections import defaultdict
import math

import numpy as np
from scipy import ndimage

from .evidence import PALETTE, count_mask, rational, region_records
from .model import Box, StudioError, choice, inclusive_span, number, point, whole
from .pixels import (alpha_overlay, connected_regions, paint_mask, rgb_luma, safe_percentile,
                     support_bounds, rgba_linear)


def _asset_crop(context, raw):
    asset = context.asset(raw.get("asset"))
    area = Box.parse(raw.get("area"), Box.extent(asset.width, asset.height))
    return asset, area, context.source(asset)[area.slices]


def _edge(mask):
    return mask & ~ndimage.binary_erosion(mask, border_value=0)


def _slice_bounds(ind, area):
    iy, ix = ind
    return Box(ix.start + area.x0, iy.start + area.y0,
               ix.stop + area.x0, iy.stop + area.y0).as_dict()


def alpha_islands(context, raw):
    asset, area, image = _asset_crop(context, raw)
    threshold = number(raw.get("threshold"), "alpha threshold", .01, 1, .5)
    min_size = whole(raw.get("minimum_size"), "minimum island size", 1, area.area, 4)
    adjacency = whole(raw.get("connectivity"), "connectivity", 4, 8, 8)
    if adjacency not in (4, 8):
        raise StudioError("Choose four or eight neighbors")
    rgba, alpha = rgba_linear(image)
    opaque = alpha >= threshold
    measured, top, all_count = connected_regions(opaque, connectivity=adjacency, limit=78)
    rows = []
    paint = np.zeros_like(image)
    for label, count, slices in top:
        if count < min_size:
            break
        region = measured[slices] == label
        steps = _edge(region)
        coverage = alpha[slices][region]
        mean = rgb_luma(rgba[slices][region]).mean()
        yy, xx = np.nonzero(region)
        bounds = _slice_bounds(slices, area)
        rows.append({
            "island": len(rows) + 1,
            "pixels": count,
            "bounds": bounds,
            "centroid": [rational(xx.mean()+bounds["x"]), rational(yy.mean()+bounds["y"])],
            "alpha_weight": rational(coverage.sum()),
            "mean_linear_luma": rational(mean),
            "edge_pixels": count_mask(steps),
        })
        color = PALETTE[(len(rows)-1) % len(PALETTE)]
        current = paint[slices]
        current[region] = (*color, 76)
        current[steps] = (*color, 225)
    return {
        "summary":{"asset":asset.name, "area":area.as_dict(), "threshold":threshold,
                   "pixels":count_mask(opaque), "raw_components":all_count, "retained_components":len(rows)},
        "rows":rows,
        "columns":["island", "pixels", "bounds", "centroid", "alpha_weight", "mean_linear_luma", "edge_pixels"],
        "image":alpha_overlay(image, paint),
    }


def feather_width(context, raw):
    asset, area, image = _asset_crop(context, raw)
    rgba, alpha = rgba_linear(image)
    low = number(raw.get("low"), "low alpha", .001, .94, .12)
    high = number(raw.get("high"), "high alpha", low + .01, .999, .88)
    support, core = alpha >= low, alpha >= high
    if not support.any() or not core.any():
        raise StudioError("The selected region needs both an alpha edge and a solid core")
    band = support & ~core
    distance = ndimage.distance_transform_edt(~core)
    labels, components, _ = connected_regions(band, limit=60)
    rows = []
    for key, pixels, slices in components:
        local = labels[slices] == key
        values = distance[slices][local]
        rows.append({
            "region":len(rows)+1,
            "pixels":pixels,
            "bounds":_slice_bounds(slices, area),
            "width_percentiles":safe_percentile(values),
            "max_width_px":rational(values.max()),
            "band_linear_luma":rational(rgb_luma(rgba[slices][local]).mean()),
        })
    out = paint_mask(band, (105, 197, 241))
    out[band & (distance > 3)] = (238, 142, 73, 220)
    return {
        "summary":{"asset":asset.name, "band_pixels":count_mask(band), "core_pixels":count_mask(core),
                   "low":low, "high":high, "sample_width_percentiles":safe_percentile(distance[band]),
                   "area":area.as_dict()},
        "rows":rows,
        "columns":["region", "pixels", "bounds", "width_percentiles", "max_width_px", "band_linear_luma"],
        "image":alpha_overlay(image, out),
    }


def counter_openings(context, raw):
    asset, area, image = _asset_crop(context, raw)
    threshold = number(raw.get("threshold"), "alpha threshold", .05, .99, .5)
    minimum = whole(raw.get("minimum_size"), "minimum opening area", 1, area.area, 8)
    mask = image[..., 3] >= 255 * threshold
    filled = ndimage.binary_fill_holes(mask)
    holes = filled & ~mask
    labels, regions, full_count = region_records(holes, area, minimum, connectivity=4)
    ink = np.zeros_like(image)
    rows = []
    for key, pixels, bounds in regions:
        roi = labels == key
        dist = ndimage.distance_transform_edt(roi)
        y, x = np.unravel_index(np.argmax(dist), dist.shape)
        rows.append({
            "hole":len(rows)+1,
            "pixels":pixels,
            "bounds":bounds.as_dict(),
            "largest_disk_px":rational(dist[y, x]),
            "center":[int(x)+area.x0, int(y)+area.y0],
        })
        ink[roi] = (*PALETTE[(len(rows)-1) % len(PALETTE)], 200)
    return {
        "summary":{"asset":asset.name, "openings":full_count, "marked":len(rows),
                   "opening_pixels":count_mask(holes), "area":area.as_dict()},
        "rows":rows,
        "columns":["hole", "pixels", "bounds", "largest_disk_px", "center"],
        "image":alpha_overlay(image, ink),
    }


def _line_points(start, end):
    count = math.ceil(math.dist(start, end)) + 1
    if count <= 1:
        raise StudioError("Choose a line with different endpoints")
    return np.linspace(start, end, count)


def line_crossings(context, raw):
    asset, area, image = _asset_crop(context, raw)
    start = point(raw.get("start"), "first line point", extent=area)
    end = point(raw.get("end"), "last line point", extent=area)
    threshold = number(raw.get("threshold"), "alpha threshold", .05, .99, .5)
    samples = _line_points(start, end)
    coordinates = np.stack((samples[:, 1] - area.y0, samples[:, 0] - area.x0))
    alpha = ndimage.map_coordinates(image[..., 3].astype(np.float32) / 255, coordinates, order=1)
    selected = alpha >= threshold
    runs = np.flatnonzero(np.diff(selected, prepend=False, append=False))
    rows = []
    step = math.dist(start, end) / (len(samples)-1)
    for a, b in zip(runs[::2], runs[1::2]):
        head = samples[a]
        tail = samples[b - 1]
        on = alpha[a:b]
        rows.append({"start_px":rational(a*step), "stop_px":rational((b-1)*step),
                     "length_px":rational(max(0,b-a-1)*step),
                     "first_source":[rational(v) for v in head], "last_source":[rational(v) for v in tail],
                     "median_alpha":rational(np.median(on))})
    result = image.copy()
    rounded = np.rint(samples).astype(int)
    result[rounded[:, 1] - area.y0, rounded[:, 0] - area.x0] = (247, 195, 96, 255)
    return {
        "summary":{"asset":asset.name, "crossings":len(rows), "line_length":rational(math.dist(start, end)),
                   "support_samples":count_mask(selected), "sample_count":len(selected)},
        "rows":rows,
        "columns":["start_px", "stop_px", "length_px", "first_source", "last_source", "median_alpha"],
        "image":result,
    }


def overlap_trace(context, raw):
    scene = context.scene
    area = Box.parse(raw.get("area"), scene.extent)
    layer_id = raw.get("layer")
    other_id = raw.get("other_layer")
    if not layer_id or not other_id or layer_id == other_id:
        raise StudioError("Choose two different layers")
    scene.layer(layer_id)
    scene.layer(other_id)
    start, end = inclusive_span(raw.get("span"), scene.first, scene.last)
    if area.area * (end - start + 1) > 14_000_000:
        raise StudioError("Choose a smaller area or a shorter frame span")
    threshold = number(raw.get("threshold"), "alpha threshold", .05, .99, .5)
    minimum = whole(raw.get("minimum_size"), "minimum overlap area", 1, area.area, 4)
    rows = []
    status = defaultdict(list)
    for frame in range(start, end + 1):
        comp = context.render(frame, area, inspect=True, only=(layer_id, other_id))
        left = comp.projected(layer_id)
        right = comp.projected(other_id)
        if left is None or right is None:
            rows.append({"frame":frame, "phase":"missing", "overlap":None, "visible_first":None})
            status["missing"].append(frame)
            continue
        shared = (left.alpha >= threshold) & (right.alpha >= threshold)
        count = count_mask(shared)
        visible = count_mask(shared & (left.visible >= threshold))
        phase = "overlap" if count >= minimum else "separate"
        status[phase].append(frame)
        rows.append({"frame":frame, "phase":phase, "overlap":count, "visible_first":visible})
    return {
        "summary":{"start":start, "end":end, "overlap_frames":status["overlap"],
                   "separate_frames":status["separate"], "undetermined_frames":status["missing"]},
        "rows":rows,
        "columns":["frame", "phase", "overlap", "visible_first"],
    }


def grain_coherence(context, raw):
    asset, area, image = _asset_crop(context, raw)
    radius = number(raw.get("radius"), "detail radius", .5, 12, 2)
    axis = choice(raw.get("axis"), "grain axis", ("x", "y", "both"), "both")
    color, anchor = rgba_linear(image)
    enough = anchor >= .9
    if count_mask(enough) < 8:
        raise StudioError("Choose a region with several nearly opaque source pixels")
    luma = rgb_luma(color)
    # Weighted smoothing keeps unknown pixels from forming artificial dark grains.
    weights = ndimage.gaussian_filter(anchor, radius)
    weighted = ndimage.gaussian_filter(luma * anchor, radius)
    smoothed = np.divide(weighted, weights, out=np.zeros_like(weighted), where=weights > .001)
    gx = ndimage.sobel(smoothed, axis=1)
    gy = ndimage.sobel(smoothed, axis=0)
    gradient = np.hypot(gx, gy) if axis == "both" else np.abs(gx if axis == "x" else gy)
    gradients = gradient[enough]
    base = safe_percentile(gradients, (25, 50, 90, 95))
    visible = enough & (gradient > base[-1])
    return {
        "summary":{"asset":asset.name, "known_pixels":count_mask(enough), "area":area.as_dict(),
                   "detail_percentiles":base},
        "rows":[{"band":"Fine ridge", "pixels":count_mask(visible)},
                {"band":"Sufficient alpha", "pixels":count_mask(enough)},
                {"band":"Low alpha", "pixels":area.area-count_mask(enough)}],
        "columns":["band", "pixels"],
        "image":alpha_overlay(image, paint_mask(visible, (240, 167, 71), 165)),
    }
