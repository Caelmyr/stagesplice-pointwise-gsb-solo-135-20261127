from __future__ import annotations

from itertools import combinations
import math

import numpy as np
from scipy import ndimage, signal

from .evidence import count_mask, rational
from .model import Box, StudioError, choice, list_value, number, point, whole
from .pixels import (alpha_overlay, encoded_luma, paint_mask, safe_percentile,
                     shift_and_copy, solid_mask)
from .railfit import has_photo_data, plan_rail_fit

# Semantic aliases used by callers describing the same planner.
plan_camera_rail = plan_rail_fit
plan_manual_camera_fit = plan_rail_fit
multi_pair_registration = plan_rail_fit


def _sample(context, raw):
    first = context.scene.frame(raw.get("frame"))
    second = context.scene.frame(raw.get("other"))
    if first == second:
        raise StudioError("Choose a different reference frame")
    roi = Box.parse(raw.get("area"), context.scene.extent)
    only = (raw["layer"],) if raw.get("layer") else ()
    if only:
        context.scene.layer(only[0])
    a = context.render(first, roi, only=only)
    b = context.render(second, roi, only=only)
    return a, b, first, second


def _pairs(raw, first_extent, second_extent):
    pairs = list_value(raw.get("pairs", []), "corresponding points", 30, 2)
    ref, moving = [], []
    for entry in pairs:
        if not isinstance(entry, dict):
            raise StudioError("Each correspondence needs a reference point and a moving point")
        pa = point(entry.get("reference"), "reference point", extent=first_extent)
        pb = point(entry.get("moving"), "moving point", extent=second_extent)
        ref.append(pa)
        moving.append(pb)
    if len({tuple(i) for i in ref}) != len(ref) or len({tuple(i) for i in moving}) != len(moving):
        raise StudioError("Each point can appear only once")
    return np.array(ref), np.array(moving)


def _translation(a, b):
    identity = np.eye(2, dtype=np.float64)
    return identity, np.mean(a - b, axis=0)


def _rotation(a, b):
    left, right = a.mean(axis=0), b.mean(axis=0)
    aa, bb = a-left, b-right
    if np.linalg.norm(bb) < 1.:
        raise StudioError("Separate the moving rotation anchors")
    u, _, vt = np.linalg.svd(bb.T @ aa)
    rot = vt.T @ u.T
    if np.linalg.det(rot) < 0:
        vt[-1, :] *= -1
        rot = vt.T @ u.T
    return rot, left - rot @ right


def _similarity(a, b):
    direction, _ = _rotation(a, b)
    left, right = a.mean(axis=0), b.mean(axis=0)
    aa, bb = a-left, b-right
    length = float(np.sum(bb ** 2))
    if length < 1.:
        raise StudioError("Separate the moving scale anchors")
    magnitude = float(np.sum(aa * (bb @ direction.T)) / length)
    if not .2 <= magnitude <= 5:
        raise StudioError("The inferred scale needs to be between .2 and 5")
    transform = direction * magnitude
    return transform, left - transform @ right


def _transform(a, b, mode):
    if mode == "shift":
        return _translation(a, b)
    if mode == "rigid":
        return _rotation(a, b)
    return _similarity(a, b)


def _residual(a, b, matrix, offset):
    fitted = b @ matrix.T + offset
    return fitted, np.linalg.norm(a-fitted, axis=1)


def _markfit(a, b, mode, trim, threshold):
    if not trim or len(a) == 2:
        return _transform(a,b,mode), np.ones(len(a), dtype=bool)
    winner = None
    validity = None
    for i, j in combinations(range(len(a)), 2):
        try:
            matrix, offset = _transform(a[[i,j]], b[[i,j]], mode)
        except StudioError:
            continue
        _, distance = _residual(a,b,matrix,offset)
        accepts = distance <= threshold
        if count_mask(accepts) < 2:
            continue
        score = -count_mask(accepts), float((distance[accepts]**2).mean()), i, j
        if winner is None or score < winner:
            winner, validity = score, accepts
    if validity is None:
        raise StudioError("No pair agrees with the selected fitting tolerance")
    matrix, offset = _transform(a[validity], b[validity], mode)
    _, recomputed = _residual(a,b,matrix,offset)
    validity &= recomputed <= threshold
    if count_mask(validity) < 2:
        raise StudioError("No amount of trimming retains two anchors")
    return (matrix, offset), validity


def _is_supported(rendered, x, y, floor):
    col, row = round(x)-rendered.area.x0, round(y)-rendered.area.y0
    return rendered.final_alpha[row,col] >= floor


def pair_registration(context, raw=None):
    if raw is None:
        raw = context
        context = None
    if has_photo_data(raw):
        aspect = getattr(getattr(context, "scene", None), "pixel_aspect", 1.0)
        return plan_rail_fit(raw, aspect=aspect)
    if context is None:
        raise StudioError("Ordinary pair fitting needs a render context; use plan_rail_fit for ledger data")
    left, right, a, b = _sample(context, raw)
    reference, moving = _pairs(raw, left.area, right.area)
    floor = number(raw.get("threshold"), "minimum anchor alpha", .05, 1, .6)
    visible = np.array([_is_supported(left, *p, floor) and _is_supported(right, *q, floor)
                        for p,q in zip(reference,moving)])
    if count_mask(visible) < 2:
        raise StudioError("At least two pairs must fall on pixels visible in both frames")
    mode = choice(raw.get("mode"), "transform", ("shift", "rigid", "similarity"), "shift")
    tolerance = number(raw.get("tolerance"), "anchor tolerance", .2, 120, 3)
    fitted, accepted = _markfit(reference[visible],moving[visible],mode,raw.get("trim") is True,tolerance)
    use = visible.copy()
    use[visible] = accepted
    matrix, offset = fitted
    positions, residuals = _residual(reference,moving,matrix,offset)
    rows = []
    for i, (p, q, fit, distance) in enumerate(zip(reference,moving,positions,residuals)):
        status = "used" if use[i] else ("outside fit" if visible[i] else "insufficient alpha")
        rows.append({"pair":i+1,"reference":p.tolist(),"moving":q.tolist(),"fitted":fit.round(4).tolist(),
                     "residual":rational(distance) if visible[i] else None,"status":status})
    θ = math.degrees(math.atan2(matrix[1,0],matrix[0,0]))
    return {
        "summary":{"first":a,"second":b,"mode":mode,"used":count_mask(use),
                   "shift":offset.round(4).tolist(),"rotation":rational(θ),
                   "scale":rational(np.linalg.norm(matrix[:,0])),
                   "residual_rmse":rational(np.sqrt((residuals[use]**2).mean()))},
        "rows":rows,
        "columns":["pair","reference","moving","fitted","status","residual"],
    }


def _overlap_search(left, right, max_x, max_y, alpha, minimum_pixels):
    la, lb = solid_mask(left, alpha), solid_mask(right, alpha)
    if count_mask(la) < minimum_pixels or count_mask(lb) < minimum_pixels:
        raise StudioError("The frame area lacks adequate visible support")
    l = encoded_luma(left)
    r = encoded_luma(right)
    weight_l = la.astype(np.float32)
    weight_r = lb.astype(np.float32)
    l, r = l*weight_l, r*weight_r
    def correlate(a, b):
        return signal.fftconvolve(a,b[::-1,::-1],mode="full")
    center_y, center_x = np.array(left.shape[:2])-1
    box = np.s_[center_y-max_y:center_y+max_y+1, center_x-max_x:center_x+max_x+1]
    n = np.rint(correlate(weight_l,weight_r)[box])
    sum_l = correlate(l, weight_r)[box]
    sum_r = correlate(weight_l, r)[box]
    sum_ll = correlate(l*l, weight_r)[box]
    sum_rr = correlate(weight_l, r*r)[box]
    sum_lr = correlate(l, r)[box]
    size = np.maximum(n,1)
    d = np.sqrt(np.maximum(sum_ll-sum_l**2/size,0) * np.maximum(sum_rr-sum_r**2/size,0))
    score = np.divide(sum_lr - sum_l*sum_r/size, d, where=(d>1e-7)&(n>=minimum_pixels),
                      out=np.full_like(d, np.nan))
    return score, n


def camera_nudge(context, raw):
    left, right, a, b = _sample(context, raw)
    roi = left.area
    if roi.area > 1_500_000:
        raise StudioError("Select a smaller window for alignment")
    max_x = whole(raw.get("max_x"), "horizontal search", 1, min(80,roi.width-1), 15)
    max_y = whole(raw.get("max_y"), "vertical search", 1, min(80,roi.height-1), 15)
    amount = number(raw.get("minimum_common"), "minimum common fraction", .02, 1, .45)
    alpha = number(raw.get("threshold"), "minimum alpha", .05, 1, .75)
    minimum = max(9, math.ceil(amount*roi.area))
    scores, overlap = _overlap_search(left.image, right.image, max_x, max_y, alpha, minimum)
    order = sorted(zip(*np.where(np.isfinite(scores))),
                   key=lambda p:(-float(scores[p]),abs(p[0]-max_y)+abs(p[1]-max_x),p))
    rows = []
    for i, j in order:
        dx, dy = int(j-max_x), int(i-max_y)
        if any(abs(dx-row["dx"]) <= 2 and abs(dy-row["dy"]) <= 2 for row in rows):
            continue
        rows.append({"dx":dx,"dy":dy,"correlation":rational(scores[i,j]),"common_pixels":int(overlap[i,j])})
        if len(rows) == 5:
            break
    if not rows:
        raise StudioError("No tested shift has shared texture and sufficient evidence")
    good = rows[0]
    shifted = shift_and_copy(right.image, good["dx"], good["dy"])
    mask = solid_mask(left.image,alpha) & solid_mask(shifted,alpha)
    mismatch = np.abs(encoded_luma(left.image)-encoded_luma(shifted))
    active = mask & (mismatch > .15)
    painted = alpha_overlay(left.image, paint_mask(active,(237,111,147),180))
    return {
        "summary":{"first":a,"second":b,"area":roi.as_dict(),
                   "selected_shift":[good["dx"],good["dy"]],"common_pixels":count_mask(mask),
                   "luma_difference_percentiles":safe_percentile(mismatch[mask])},
        "rows":rows,
        "columns":["dx","dy","correlation","common_pixels"],
        "image":painted,
    }


def border_witness(context, raw):
    left, right, a, b = _sample(context, raw)
    dx = number(raw.get("dx"), "alignment x", -512, 512, 0)
    dy = number(raw.get("dy"), "alignment y", -512, 512, 0)
    threshold = number(raw.get("threshold"), "alpha floor", .05, 1, .75)
    shifted = shift_and_copy(right.image, dx, dy)
    old = solid_mask(left.image, threshold)
    new = solid_mask(shifted, threshold)
    groups = {
        "both": old & new,
        "reference only": old & ~new,
        "aligned frame only": new & ~old,
        "neither": ~old & ~new,
    }
    out = np.zeros_like(left.image)
    groups_and_colors = [
        ("both", (103,216,171,182)),
        ("reference only",(247,173,75,198)),
        ("aligned frame only",(112,161,241,199)),
        ("neither",(233,77,136,208)),
    ]
    rows = []
    for label, color in groups_and_colors:
        mask = groups[label]
        out[mask] = color
        rows.append({"support":label,"pixels":count_mask(mask),"ratio":rational(mask.mean())})
    return {
        "summary":{"first":a,"second":b,"shift":[dx,dy],"area":left.area.as_dict()},
        "rows":rows,
        "columns":["support","pixels","ratio"],
        "image":out,
    }


# Additional descriptive entry-point names.
rail_registration = plan_rail_fit
camera_rail_fit = plan_rail_fit
two_layer_marker_plan = plan_rail_fit
compare_marker_strategies = plan_rail_fit
manual_camera_fit = plan_rail_fit
compare_rail_plans = plan_rail_fit
