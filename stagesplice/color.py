from __future__ import annotations

import math

import numpy as np
from scipy import ndimage

from .evidence import count_mask, rational
from .model import Box, StudioError, document, inclusive_span, list_value, number, point, whole
from .pixels import (alpha_overlay, confine, difference_image, merge_rgba, paint_mask,
                     rgb_luma, rgba_linear, safe_percentile, to_perceptual)


def _plane(context, raw, area_key="area"):
    key = raw.get("asset")
    if key:
        asset = context.asset(key)
        area = Box.parse(raw.get(area_key), Box.extent(asset.width, asset.height), name=area_key)
        image = context.source(asset)[area.slices]
        title = asset.name
    else:
        frame = context.scene.frame(raw.get("frame"))
        area = Box.parse(raw.get(area_key), context.scene.extent, name=area_key)
        image = context.render(frame, area).image
        title = f"Frame {frame}"
    return image, area, title


def _enough(alpha, floor=.82):
    support = alpha >= floor
    if count_mask(support) < 8:
        raise StudioError("Choose a region with at least eight reliable source pixels")
    return support


def _ro(rgb):
    return np.round(rgb, 5).tolist()


def _histogram(samples, bins):
    values, edges = np.histogram(samples, bins=bins, range=(0, 1))
    return [dict(start=rational(edges[i]), end=rational(edges[i+1]), pixels=int(count))
            for i, count in enumerate(values)]


def _palette_summary(color, sample):
    values = color[sample]
    luma = rgb_luma(values)
    maximum = values.max(axis=-1)
    minimum = values.min(axis=-1)
    return {
        "linear_luma_percentiles": safe_percentile(luma, (1, 10, 50, 90, 99)),
        "srgb_median": confine(np.median(to_perceptual(values), axis=0)).tolist(),
        "saturation_median": rational(np.median(np.divide(maximum-minimum, maximum,
                                                         where=maximum>0, out=np.zeros_like(maximum)))),
        "dark_pixels": count_mask(luma < .02),
        "bright_pixels": count_mask(luma > .94),
    }


def histogram(context, raw):
    image, area, title = _plane(context, raw)
    color, alpha = rgba_linear(image)
    floor = number(raw.get("threshold"), "alpha floor", .03, .99, .82)
    sample = _enough(alpha, floor)
    values = rgb_luma(color)[sample]
    bins = whole(raw.get("bins"), "histogram bins", 6, 64, 20)
    return {
        "summary":{"source":title, "area":area.as_dict(), "known_pixels":count_mask(sample),
                   "low_alpha_pixels":area.area-count_mask(sample), **_palette_summary(color, sample)},
        "rows":_histogram(values, bins),
        "columns":["start", "end", "pixels"],
    }


def neutral_readings(context, raw):
    image, area, title = _plane(context, raw)
    colors, opacity = rgba_linear(image)
    raw_spots = list_value(raw.get("spots", []), "neutral spots", 12, 1)
    radius = whole(raw.get("radius"), "spot radius", 2, 40, 6)
    tolerance = number(raw.get("tolerance"), "neutral spread", 0, 1, .08)
    rows = []
    for raw_point in raw_spots:
        x, y = (round(n) for n in point(raw_point, "neutral point", extent=area))
        box = Box(x-radius, y-radius, x+radius+1, y+radius+1).intersect(area)
        ys = slice(box.y0-area.y0, box.y1-area.y0)
        xs = slice(box.x0-area.x0, box.x1-area.x0)
        sy, sx = np.ogrid[box.y0:box.y1, box.x0:box.x1]
        in_disk = (sx-x)**2 + (sy-y)**2 <= radius**2
        sample = in_disk & (opacity[ys, xs] >= .93)
        if count_mask(sample) < 8:
            rows.append(dict(point=[x, y], status="insufficient alpha", source_pixels=count_mask(sample)))
            continue
        values = colors[ys, xs][sample]
        picks = np.median(values, axis=0)
        spread = float(picks.max() - picks.min())
        median_light = float(rgb_luma(picks))
        clipped = count_mask((values >= .995).any(axis=-1))
        if median_light < .015 or clipped >= len(values)/2:
            status = "outside usable exposure"
        elif spread > tolerance:
            status = "color cast"
        else:
            status = "neutral"
        safe = np.maximum(picks, .006)
        gains = median_light / safe
        rows.append({
            "point":[x,y], "status":status, "source_pixels":len(values),
            "median_linear":_ro(picks), "spread":rational(spread),
            "clipped_pixels":clipped, "neutral_gains":_ro(gains),
        })
    return {
        "summary":{"source":title, "radius":radius, "spots":len(raw_spots),
                   "usable":sum(row["status"] in ("neutral", "color cast") for row in rows)},
        "rows":rows,
        "columns":["point", "status", "source_pixels", "median_linear", "spread", "clipped_pixels", "neutral_gains"],
    }


def _multiply_preserving_alpha(image, settings):
    settings = document(settings, "gain settings")
    gains = np.array([number(settings.get(channel), channel+" gain", .125, 8, 1)
                      for channel in ("red", "green", "blue")], dtype=np.float32)
    stops = number(settings.get("stops"), "exposure stops", -4, 4, 0)
    lift = number(settings.get("lift"), "shadow lift", -.25, .25, 0)
    pixels, alpha = rgba_linear(image)
    output = pixels * gains * (2 ** stops) + lift
    clip_high = (output > 1).any(axis=-1) & (alpha >= .82)
    clip_low = (output < 0).any(axis=-1) & (alpha >= .82)
    return merge_rgba(output, alpha), clip_high, clip_low


def exposure_preview(context, raw):
    image, area, title = _plane(context, raw)
    if not raw.get("asset"):
        raise StudioError("Choose a source image to adjust")
    corrected, high, low = _multiply_preserving_alpha(image, raw)
    before, opacity = rgba_linear(image)
    after, _ = rgba_linear(corrected)
    support = _enough(opacity)
    first = _palette_summary(before, support)
    next_values = _palette_summary(after, support)
    rows = [{"measurement":key, "before":value, "after":next_values[key]} for key, value in first.items()]
    return {
        "summary":{"source":title, "area":area.as_dict(), "reliable_pixels":count_mask(support),
                   "clipped_high":count_mask(high), "clipped_low":count_mask(low)},
        "rows":rows,
        "columns":["measurement", "before", "after"],
        "image":corrected,
    }


def color_copy(context, raw):
    asset = context.asset(raw.get("asset"))
    image = context.source(asset)
    corrected, high, low = _multiply_preserving_alpha(image, raw)
    return asset, corrected, {"clipped_high":count_mask(high), "clipped_low":count_mask(low)}


def exposure_drift(context, raw):
    scene = context.scene
    area = Box.parse(raw.get("area"), scene.extent)
    start, end = inclusive_span(raw.get("span"), scene.first, scene.last)
    reference = scene.frame(raw.get("reference", start))
    floor = number(raw.get("threshold"), "minimum source alpha", .03, .99, .85)
    if area.area * (end - start + 1) > 22_000_000:
        raise StudioError("Shorten the measured area or time span")
    origin = context.render(reference, area).image
    color0, alpha0 = rgba_linear(origin)
    raw0 = rgb_luma(color0)
    rows = []
    for frame in range(start, end + 1):
        image = context.render(frame, area).image
        rgb, alpha = rgba_linear(image)
        luma = rgb_luma(rgb)
        common = (alpha0 >= floor) & (alpha >= floor) & (raw0 > .005) & (luma > .005)
        count = count_mask(common)
        if count < 8:
            rows.append({"frame":frame, "common_pixels":count, "stops":None, "status":"insufficient evidence"})
            continue
        stops = np.log2(luma[common] / raw0[common])
        spread = np.percentile(stops, [10, 50, 90])
        rows.append({"frame":frame, "common_pixels":count, "stops":rational(spread[1]),
                     "spread_ev":rational(spread[2]-spread[0]), "status":"measured"})
    max_ev = max((abs(row["stops"]) for row in rows if row["stops"] is not None), default=None)
    return {
        "summary":{"reference":reference, "area":area.as_dict(), "measured":sum(row["stops"] is not None for row in rows),
                   "max_abs_ev":max_ev},
        "rows":rows,
        "columns":["frame", "common_pixels", "stops", "spread_ev", "status"],
    }


def _hsl(rgb):
    high = rgb.max(axis=-1)
    low = rgb.min(axis=-1)
    value = (high + low) / 2
    chroma = high - low
    denom = 1 - np.abs(2 * value - 1)
    return value, np.divide(chroma, denom, out=np.zeros_like(chroma), where=denom > .001)


def saturation_map(context, raw):
    image, area, title = _plane(context, raw)
    linear, alpha = rgba_linear(image)
    sample = _enough(alpha)
    lightness, saturation = _hsl(to_perceptual(linear))
    high = number(raw.get("high"), "high saturation", .05, 1, .72)
    low = number(raw.get("low"), "low saturation", 0, high, .12)
    peak = sample & (saturation >= high)
    neutral = sample & (saturation <= low)
    heavy_dark = peak & (lightness < .18)
    heavy_bright = peak & (lightness > .82)
    heat = paint_mask(peak, (235, 94, 143), 166)
    heat[heavy_dark] = (154, 122, 246, 214)
    heat[heavy_bright] = (244, 183, 62, 210)
    return {
        "summary":{"source":title, "area":area.as_dict(), "known_pixels":count_mask(sample),
                   "peak_pixels":count_mask(peak), "neutral_pixels":count_mask(neutral),
                   "percentiles":safe_percentile(saturation[sample])},
        "rows":[{"class":"Peak saturation", "pixels":count_mask(peak)},
                {"class":"Dark saturated", "pixels":count_mask(heavy_dark)},
                {"class":"Bright saturated", "pixels":count_mask(heavy_bright)},
                {"class":"Low saturation", "pixels":count_mask(neutral)}],
        "columns":["class", "pixels"],
        "image":alpha_overlay(image, heat),
    }


def light_patch_match(context, raw):
    left = context.asset(raw.get("asset"))
    right = context.asset(raw.get("other_asset"))
    a = Box.parse(raw.get("area"), Box.extent(left.width,left.height))
    b_raw = document(raw.get("other_area", a.as_dict()), "comparison area")
    b = Box.parse(b_raw, Box.extent(right.width,right.height))
    if a.shape != b.shape:
        raise StudioError("The two lighting samples must be the same size")
    left_source = context.source(left)[a.slices]
    right_source = context.source(right)[b.slices]
    left_color, left_alpha = rgba_linear(left_source)
    right_color, right_alpha = rgba_linear(right_source)
    common = (left_alpha>.9) & (right_alpha>.9)
    if count_mask(common) < 8:
        raise StudioError("The samples need common visible pixels")
    true_left = np.maximum(left_color[common], .006)
    quotient = right_color[common] / true_left
    gains = np.percentile(quotient, [10,50,90], axis=0)
    corrected = merge_rgba(left_color * gains[1], left_alpha)
    diff, unused = difference_image(corrected, right_source, common, scale=4)
    show = choice_display(raw.get("display", "difference"))
    return {
        "summary":{"first":left.name,"second":right.name,"common_pixels":count_mask(common),
                   "left_area":a.as_dict(),"right_area":b.as_dict(),"ratio_spread":_ro(gains[2]-gains[0])},
        "rows":[{"channel":label,"p10":rational(gains[0][i]),"median":rational(gains[1][i]),
                 "p90":rational(gains[2][i])} for i,label in enumerate(("red","green","blue"))],
        "columns":["channel","p10","median","p90"],
        "image":diff if show == "difference" else corrected,
    }


def choice_display(value):
    if value not in ("difference", "corrected"):
        raise StudioError("Choose difference or corrected")
    return value
