from __future__ import annotations

import math

import numpy as np
from scipy import ndimage

from .evidence import count_mask, rational
from .lightingplan import (build_lighting_plans, has_patch_table, lighting_table,
                           measure_pair_arrays, parse_crease, repair_crease_array,
                           resolve_asset)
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
    stops = number(settings.get("stops"), "exposure stops", -8, 8, 0)
    lift = number(settings.get("lift"), "shadow lift", -.25, .25, 0)
    pixels, alpha = rgba_linear(image)
    output = pixels * gains * (2 ** stops) + lift
    clip_high = (output > 1).any(axis=-1) & (alpha >= .82)
    clip_low = (output < 0).any(axis=-1) & (alpha >= .82)
    return merge_rgba(output, alpha), clip_high, clip_low


def exposure_preview(context, raw):
    if not raw.get("asset"):
        raise StudioError("Choose a source image to adjust")
    asset = context.asset(raw.get("asset"))
    full = context.source(asset)
    crease = crease_job(context, raw, asset, full)
    area = Box.parse(raw.get("area"), Box.extent(asset.width, asset.height), name="area")
    title = asset.name
    image = full[area.slices]
    crease_info = None
    if crease is not None:
        repaired_full, crease_info = crease
        corrected = repaired_full[area.slices]
        high, low = np.zeros(corrected.shape[:2], bool), np.zeros(corrected.shape[:2], bool)
    else:
        corrected, high, low = _multiply_preserving_alpha(image, raw)
    before, opacity = rgba_linear(image)
    after, _ = rgba_linear(corrected)
    support = _enough(opacity)
    first = _palette_summary(before, support)
    next_values = _palette_summary(after, support)
    rows = [{"measurement":key, "before":value, "after":next_values[key]} for key, value in first.items()]
    summary = {"source":title, "area":area.as_dict(), "reliable_pixels":count_mask(support),
               "clipped_high":count_mask(high), "clipped_low":count_mask(low)}
    result = {
        "summary":summary,
        "rows":rows,
        "columns":["measurement", "before", "after"],
        "image":corrected,
    }
    if crease_info is not None:
        safe_info = _json_safe_crease(crease_info)
        summary.update({k: safe_info[k] for k in (
            "filled_pixels", "gap_pixels", "filled_stations", "reversed_stations",
            "transparent_stations", "backup_clipped_stations",
            "missing_evidence_stations", "bright_side", "backup_asset") if k in safe_info})
        summary["crease"] = safe_info
        result["crease"] = safe_info
        result["crease_rows"] = safe_info.get("stations", [])
    return result


def color_copy(context, raw):
    asset = context.asset(raw.get("asset"))
    image = context.source(asset)
    crease = crease_job(context, raw, asset, image)
    if crease is not None:
        result, crease_info = crease
        corrected, high, low = _multiply_preserving_alpha(image, raw)
        # Re-run clipping counts on the repaired result for honest reporting.
        _, alpha = rgba_linear(result)
        lin_after, _ = rgba_linear(result)
        high = (lin_after > 1).any(axis=-1) & (alpha >= .82)
        return asset, result, {"clipped_high": count_mask(high), "clipped_low": count_mask(low),
                               "crease": _json_safe_crease(crease_info),
                               **{k: v for k, v in _json_safe_crease(crease_info).items()
                                  if k in ("filled_pixels", "gap_pixels", "filled_stations",
                                           "reversed_stations", "transparent_stations",
                                           "backup_clipped_stations", "missing_evidence_stations",
                                           "bright_side")}}
    corrected, high, low = _multiply_preserving_alpha(image, raw)
    return asset, corrected, {"clipped_high":count_mask(high), "clipped_low":count_mask(low)}


BACKUP_KEYS = ("other_asset", "backup_asset", "backup", "second_asset", "source_asset_b",
               "backup_source", "source_b", "other_image", "donor", "donor_asset", "fill_source",
               "other")
BACKUP_STOPS_KEYS = ("backup_stops", "other_stops", "second_stops", "backup_exposure",
                     "other_exposure", "backup_ev", "other_ev")
RELATIVE_STOPS_KEYS = ("relative_stops", "relative_ev", "gain_stops", "other_gain_stops")


def _json_safe_crease(info):
    return {key: value for key, value in info.items() if not key.endswith("mask")}


def _lookup_plan_stops(raw, asset_key):
    table = raw.get("stops_table") or raw.get("tiers") or raw.get("stops_by_asset") \
        or raw.get("adjustments")
    if isinstance(table, dict) and asset_key in table:
        value = table[asset_key]
        if isinstance(value, dict):
            return value.get("stops") or value.get("ev")
        return value
    plans = raw.get("plans")
    chosen = raw.get("plan") or raw.get("strategy") or raw.get("selected_plan")
    if isinstance(plans, list) and plans:
        for plan in plans:
            if isinstance(plan, dict) and (plan.get("key") == chosen or plan.get("id") == chosen):
                stops = plan.get("stops") or {}
                return stops.get(asset_key)
        stops = plans[0].get("stops") if isinstance(plans[0], dict) else None
        if isinstance(stops, dict):
            return stops.get(asset_key)
    if isinstance(raw.get("selected_plan"), dict):
        return raw["selected_plan"].get("stops", {}).get(asset_key)
    return None


def crease_job(context, raw, asset=None, image=None):
    """Return (repaired_image, info) when a crease line and backup are supplied."""
    backup_value = next((raw[k] for k in BACKUP_KEYS if raw.get(k) not in (None, "")), None)
    line_raw = raw.get("crease") if isinstance(raw.get("crease"), dict) else raw
    has_line = (raw.get("start") is not None and raw.get("end") is not None) or \
        raw.get("line") is not None or (isinstance(raw.get("crease"), dict)
                                        and raw["crease"].get("start") is not None)
    if backup_value is None or not has_line or raw.get("crease_repair") is False:
        return None
    if asset is None:
        asset = context.asset(raw.get("asset"))
    if image is None:
        image = context.source(asset)
    backup_asset = resolve_asset(context, backup_value)
    backup_image = context.source(backup_asset)
    line = parse_crease(line_raw if isinstance(line_raw, dict) else raw,
                        asset.width, asset.height)
    if line is None:
        return None
    current_stops = number(raw.get("stops"), "exposure stops", -8, 8, 0)
    stops_absent = raw.get("stops") in (None, "")
    relative = next((raw[k] for k in RELATIVE_STOPS_KEYS if raw.get(k) is not None), None)
    table_stops = None
    if relative is None and has_patch_table(raw):
        try:
            table_stops = lighting_table(context, raw)["stops"]
        except StudioError:
            table_stops = None
    if stops_absent and isinstance(table_stops, dict) and asset.key in table_stops:
        current_stops = _safe_float(table_stops[asset.key], 0.0)
    if relative is not None:
        backup_stops = _safe_float(relative, 0.0)
    else:
        explicit = next((raw[k] for k in BACKUP_STOPS_KEYS if raw.get(k) is not None), None)
        if explicit is not None:
            backup_stops = _safe_float(explicit, 0.0)
        else:
            backup_stops = _lookup_plan_stops(raw, backup_asset.key)
            if backup_stops is None and isinstance(table_stops, dict):
                backup_stops = table_stops.get(backup_asset.key)
            if backup_stops is None:
                backup_stops = 0.0
            backup_stops = _safe_float(backup_stops, 0.0)
    current_gains = tuple(number(raw.get(ch), ch + " gain", .125, 8, 1)
                          for ch in ("red", "green", "blue"))
    backup_gains = current_gains if raw.get("apply_gains_to_backup", True) else (1, 1, 1)
    if isinstance(raw.get("backup_gains"), (list, tuple)) and len(raw["backup_gains"]) == 3:
        backup_gains = tuple(_safe_float(v, 1.0) for v in raw["backup_gains"])
    lift = number(raw.get("lift"), "shadow lift", -.25, .25, 0)
    clip_level = whole(raw.get("clip_level"), "clip level", 1, 255, 249)
    alpha_floor = number(raw.get("threshold"), "alpha floor", .03, .999, .9)
    radius = whole(raw.get("radius"), "side sample radius", 1, 40, 2)
    offset = raw.get("offset") or raw.get("distance") or raw.get("side_distance")
    offset = _safe_float(offset, None) if offset is not None else None
    tube = raw.get("tube_radius") or raw.get("half_width") or raw.get("fill_radius")
    tube_radius = _safe_float(tube, None) if tube is not None else None
    if tube_radius is None and raw.get("width") is not None:
        width_value = _safe_float(raw.get("width"), None)
        if width_value is not None:
            tube_radius = max(1.0, width_value / 2.0)
    contrast = number(raw.get("contrast"), "side contrast", 0, 1, .012)
    repaired, info = repair_crease_array(
        image, backup_image, line[0], line[1],
        current_stops=current_stops, backup_stops=backup_stops,
        current_gains=current_gains, backup_gains=backup_gains, lift=lift,
        clip_level=clip_level, alpha_floor=alpha_floor, radius=radius,
        offset=offset, tube_radius=tube_radius, contrast=contrast)
    info["backup_asset"] = backup_asset.key
    info["current_stops"] = current_stops
    info["backup_stops"] = backup_stops
    return repaired, info


def _safe_float(value, default):
    try:
        result = float(value)
        return result if math.isfinite(result) else default
    except (TypeError, ValueError):
        return default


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
    if has_patch_table(raw):
        return lighting_table(context, raw)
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


# Vocabulary aliases for the patch-table and crease-repair workflow.
pair_lighting_patches = lighting_table
lighting_patch_table = lighting_table
patch_plan = lighting_table
lighting_plan = lighting_table
crease_repair = repair_crease_array
repair_crease = repair_crease_array
measure_lighting_patch = measure_pair_arrays
fit_lighting_tiers = build_lighting_plans
