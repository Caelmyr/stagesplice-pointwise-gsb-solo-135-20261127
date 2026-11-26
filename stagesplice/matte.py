from __future__ import annotations

import math

import numpy as np
from scipy import ndimage

from .evidence import count_mask, rational
from .model import Box, StudioError, channels, choice, number, point, whole
from .pixels import (alpha_overlay, confine, connected_regions, merge_rgba,
                     normalized, paint_mask, rgba_linear, safe_percentile,
                     support_bounds, to_linear)


def _area(context, raw):
    asset = context.asset(raw.get("asset"))
    extent = Box.extent(asset.width, asset.height)
    box = Box.parse(raw.get("area"), extent)
    return asset, extent, box, context.source(asset)


def signed_distance(mask):
    padded = np.pad(mask, 1)
    distance_in = ndimage.distance_transform_edt(padded)
    distance_out = ndimage.distance_transform_edt(~padded)
    return (distance_in-distance_out)[1:-1,1:-1]


def _with_crop(image, extent, box, result):
    if box == extent:
        return result
    whole_image = image.copy()
    whole_image[box.slices] = result
    return whole_image


def matte_grow(context, raw, *, export=False):
    asset, extent, box, source = _area(context, raw)
    image = source[box.slices]
    rgb, alpha = rgba_linear(image)
    operation = choice(raw.get("operation"), "edge operation", ("choke", "soften"), "choke")
    radius = number(raw.get("radius"), "edge radius", .25, 24, 1.5)
    threshold = number(raw.get("threshold"), "alpha threshold", .02, .97, .5)
    if box.area > 4_000_000:
        raise StudioError("Select a smaller section for edge treatment")
    active = alpha >= threshold
    if not active.any():
        raise StudioError("The area contains no visible edge")
    distance = signed_distance(active)
    if operation == "choke":
        shifted = np.clip(distance-radius+.5, 0, 1)
    else:
        shifted = np.clip((distance+radius)/(2*radius), 0,1)
    modified = np.minimum(alpha, shifted)
    crop = merge_rgba(rgb, modified)
    changed = (alpha - modified) > 1/255.
    summary = {"asset":asset.name, "area":box.as_dict(), "edge_pixels_changed":count_mask(changed),
               "before_area":rational(alpha.sum()), "after_area":rational(modified.sum()),
               "operation":operation}
    if export:
        return asset, _with_crop(source, extent, box, crop), summary
    return {
        "summary":summary,
        "rows":[{"area":"Solid before", "pixels":count_mask(active)},
                {"area":"Solid after", "pixels":count_mask(modified>=threshold)}],
        "columns":["area", "pixels"],
        "image":crop,
    }


def _reference_color(raw, image, box):
    reference = raw.get("sample")
    if reference is None:
        return np.array(channels(raw.get("background", "#47a055")), dtype=np.float32) / 255.
    radius = whole(raw.get("sample_radius"), "sample radius", 1, 16, 4)
    x,y = (round(k) for k in point(reference,"backdrop sample",extent=box))
    region = Box(x-radius,y-radius,x+radius+1,y+radius+1).intersect(box)
    yi = slice(region.y0-box.y0,region.y1-box.y0)
    xi = slice(region.x0-box.x0,region.x1-box.x0)
    measured = image[yi,xi]
    supported = measured[...,3] >= 210
    if count_mask(supported) < 5:
        raise StudioError("Sample a solid area of the old backdrop")
    return np.median(normalized(measured[...,:3])[supported],axis=0)


def _color_distance(image, base, luma_weight):
    rgb = normalized(image[...,:3])
    color = rgb - rgb.mean(axis=-1, keepdims=True)
    key = base - base.mean()
    chroma_delta = np.sum((color - key) ** 2, axis=-1)
    brightness = (rgb.mean(axis=-1) - base.mean()) ** 2
    return np.sqrt(chroma_delta + brightness * luma_weight)


def key_preview(context, raw, *, export=False):
    asset, extent, box, source = _area(context, raw)
    image = source[box.slices]
    tolerance = number(raw.get("tolerance"), "color distance", .005, 1, .22)
    feather = number(raw.get("feather"), "mixed-pixel feather", .001, .5, .06)
    darkness = number(raw.get("brightness_weight"), "brightness influence", 0, 2, .32)
    base = _reference_color(raw, image, box)
    distance = _color_distance(image, base, darkness)
    remaining = np.clip((distance - tolerance) / feather, 0, 1)
    color, alpha = rgba_linear(image)
    modified = alpha*remaining
    crop = merge_rgba(color, modified)
    cut = alpha>0
    changed = (alpha-modified) > 1/255
    summary = {"asset":asset.name, "area":box.as_dict(), "sample_rgb":confine(base).tolist(),
               "affected_pixels":count_mask(changed & cut),
               "removed_pixels":count_mask((modified<.001)&cut),
               "weighted_removed":rational(np.sum(alpha-modified))}
    if export:
        return asset,_with_crop(source,extent,box,crop),summary
    return {
        "summary":summary,
        "rows":[{"classification":"Removed", "pixels":count_mask((remaining == 0)&cut)},
                {"classification":"Feathered", "pixels":count_mask((remaining>0)&(remaining<1)&cut)},
                {"classification":"Unaffected", "pixels":count_mask((remaining==1)&cut)}],
        "columns":["classification","pixels"],
        "image":crop,
    }


def remove_specks(context, raw, *, export=False):
    asset, extent, box, source = _area(context, raw)
    image = source[box.slices]
    rgba, opacity = rgba_linear(image)
    floor = number(raw.get("threshold"), "minimum solid alpha", .02, .98, .5)
    maximum = whole(raw.get("maximum_island"), "largest speck area", 1, 10000, 13)
    protect_edge = raw.get("protect_edge", True) is True
    support = opacity >= floor
    labelmap, n = ndimage.label(support, structure=ndimage.generate_binary_structure(2,2))
    sizes = np.bincount(labelmap.ravel(), minlength=n+1)
    included = (sizes <= maximum)
    included[0] = False
    if protect_edge:
        edges = np.concatenate([labelmap[0],labelmap[-1],labelmap[:,0],labelmap[:,-1]])
        included[np.unique(edges)] = False
    keep = ~np.take(included,labelmap)
    core = support & keep
    candidates = support & ~keep
    remove = candidates
    if candidates.any() and core.any():
        near_small = ndimage.distance_transform_edt(~candidates)
        near_large = ndimage.distance_transform_edt(~core)
        remove = (near_small < near_large) & (near_small < 2.5) & (opacity>0)
    changed = opacity.copy()
    changed[remove] = 0
    cropped = merge_rgba(rgba,changed)
    summary = {"asset":asset.name, "area":box.as_dict(), "components":n,
               "cleared_islands":count_mask(included),"cleared_pixels":count_mask(remove)}
    if export:
        return asset,_with_crop(source,extent,box,cropped),summary
    sizes_found = sorted(sizes[included],reverse=True)
    return {
        "summary":summary,
        "rows":[{"removed_island":i+1,"pixels":int(k)} for i,k in enumerate(sizes_found[:75])],
        "columns":["removed_island","pixels"],
        "image":cropped,
    }


def fringe_spill(context, raw):
    asset, _, box, source = _area(context,raw)
    image = source[box.slices]
    rgba, opacity = rgba_linear(image)
    base = to_linear(_reference_color(raw,image,box))
    low = number(raw.get("low"), "outer alpha", .005,.8,.15)
    high = number(raw.get("high"), "inner alpha", low+.01,.995,.92)
    band = (opacity>=low)&(opacity<=high)
    if not band.any():
        raise StudioError("The region needs a partially transparent edge")
    color = rgba - rgba.mean(axis=-1,keepdims=True)
    axis = base - base.mean()
    size = np.linalg.norm(axis)
    if size < .01:
        raise StudioError("Sample a more colorful backdrop to measure directed spill")
    score = color @ (axis/size)
    tolerance = number(raw.get("tolerance"),"spill threshold",0,1,.09)
    high_spill = band & (score>=tolerance)
    overlay = paint_mask(high_spill,(236,94,141))
    overlay[band&~high_spill] = (95,209,171,128)
    return {
        "summary":{"asset":asset.name,"area":box.as_dict(),"edge_pixels":count_mask(band),
                   "spill_pixels":count_mask(high_spill),"spill_strength_percentiles":safe_percentile(score[band])},
        "rows":[{"class":"Measured spill","pixels":count_mask(high_spill)},
                {"class":"Other measured edge","pixels":count_mask(band&~high_spill)}],
        "columns":["class","pixels"],
        "image":alpha_overlay(image,overlay),
    }


def cutout_quality(context, raw):
    asset, _, box, source = _area(context,raw)
    image = source[box.slices]
    alpha = normalized(image[...,3])
    threshold = number(raw.get("threshold"),"solid alpha floor",.1,.98,.5)
    extent = support_bounds(alpha>=threshold,(box.x0,box.y0))
    if extent is None:
        return {"summary":{"asset":asset.name,"state":"transparent","area":box.as_dict()},
                "rows":[],"columns":["edge","solid_edge_pixels","fraction"]}
    top, bottom, left, right = alpha[0], alpha[-1], alpha[:,0], alpha[:,-1]
    edges = []
    for label, values in (("top",top),("bottom",bottom),("left",left),("right",right)):
        dense = values>=threshold
        edges.append({"edge":label,"solid_edge_pixels":count_mask(dense),"fraction":rational(dense.mean())})
    medium = (alpha>0)&(alpha<threshold)
    filled = ndimage.binary_fill_holes(alpha>=threshold)
    enclosed = filled & (alpha==0)
    return {
        "summary":{"asset":asset.name,"area":box.as_dict(),"solid_bounds":extent.as_dict(),
                   "contact_edges":[row["edge"] for row in edges if row["solid_edge_pixels"]],
                   "solid_percent":rational(100*(alpha>=threshold).mean()),
                   "feather_percent":rational(100*medium.mean()),
                   "transparent_inside":count_mask(enclosed)},
        "rows":edges,
        "columns":["edge","solid_edge_pixels","fraction"],
        "image":alpha_overlay(image,paint_mask(enclosed,(224,98,142))),
    }


