from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from threading import RLock

import numpy as np
from PIL import Image

from .model import Box, StudioError
from .pixels import (CHANNEL, confine, flattened, inverse_point, merge_rgba, project,
                     project_replacement, projected_extent, rgba_linear, support_bounds)


class TileCache:
    def __init__(self, maximum_bytes=72 * 1024 * 1024):
        self.maximum = maximum_bytes
        self.used = 0
        self.lock = RLock()
        self.entries = OrderedDict()

    def get(self, key, loader):
        with self.lock:
            array = self.entries.get(key)
            if array is not None:
                self.entries.move_to_end(key)
                return array
        loaded = loader()
        loaded.flags.writeable = False
        if loaded.nbytes > self.maximum:
            return loaded
        with self.lock:
            existing = self.entries.get(key)
            if existing is not None:
                self.entries.move_to_end(key)
                return existing
            while self.entries and self.used + loaded.nbytes > self.maximum:
                _, removed = self.entries.popitem(last=False)
                self.used -= removed.nbytes
            self.entries[key] = loaded
            self.used += loaded.nbytes
        return loaded


@dataclass(frozen=True)
class Placement:
    layer: object
    asset: object
    pose: object
    origin_frame: int
    inbetween: str
    evidence: str
    held: bool
    rep_asset: object = None
    rep_origin: tuple = (0, 0)
    rep_keep_gaps: bool = True
    rep_span: object = None

    def describe(self):
        result = {
            "layer": self.layer.id,
            "name": self.layer.name,
            "asset": self.asset.key,
            "source": self.asset.name,
            "asset_origin": self.asset.origin,
            "source_frame": self.origin_frame,
            "inbetween": self.inbetween,
            "evidence": self.evidence,
            "held": self.held,
            "pose": self.pose.to_dict(),
        }
        if self.rep_asset is not None:
            result["representative"] = self.rep_asset.key
            result["representative_source"] = self.rep_asset.name
            result["representative_origin"] = [self.rep_origin[0], self.rep_origin[1]]
            result["representative_span"] = [self.rep_span.start, self.rep_span.end]
        return result


@dataclass(frozen=True)
class Projection:
    placement: Placement
    pixels: np.ndarray
    alpha: np.ndarray
    visible: np.ndarray
    coverage: np.ndarray


@dataclass(frozen=True)
class Composite:
    area: Box
    image: np.ndarray
    final_alpha: np.ndarray
    owner: np.ndarray | None
    projections: tuple[Projection, ...]
    placements: tuple[Placement, ...]

    def projected(self, layer_id):
        for item in self.projections:
            if item.placement.layer.id == layer_id:
                return item
        return None

    def measured_pixel(self, x, y):
        if self.owner is None:
            raise StudioError("This render does not carry per-layer readback")
        lx, ly = round(x) - self.area.x0, round(y) - self.area.y0
        owner = int(self.owner[ly, lx])
        evidence = []
        for item in reversed(self.projections):
            alpha = float(item.alpha[ly, lx])
            contribution = float(item.visible[ly, lx])
            if alpha < 1 / CHANNEL:
                continue
            placement = item.placement
            sx, sy = inverse_point(placement.pose, (placement.asset.width, placement.asset.height), x, y)
            evidence.append({
                **placement.describe(),
                "layer_alpha": round(alpha, 5),
                "visible_alpha": round(contribution, 5),
                "source_pixel": [round(sx, 3), round(sy, 3)],
                "within_original": (-.5 <= sx < placement.asset.width - .5 and
                                    -.5 <= sy < placement.asset.height - .5),
            })
        return {
            "point": [x, y],
            "rgba": [int(c) for c in self.image[ly, lx]],
            "visible_owner": self.placements[owner].layer.id if owner >= 0 else None,
            "evidence": evidence,
        }


def active_rep_span(spans, frame, asset_id):
    for span in spans:
        if span.covers(frame, asset_id):
            return span
    return None


def placement_at(layer, frame, available, spans=()):
    keys = layer.keys
    previous = None
    for current in keys:
        if current.frame == frame:
            previous = current
            break
        if current.frame > frame:
            break
        previous = current
    if previous is None or previous.asset is None:
        return None
    asset = available.get(previous.asset)
    if asset is None:
        return None
    pose = previous.pose
    inbetween = "key" if previous.frame == frame else "hold"
    if previous.inbetween == "linear" and frame > previous.frame:
        next_key = next((row for row in keys if row.frame > previous.frame), None)
        if next_key is not None and next_key.asset == previous.asset:
            fraction = (frame - previous.frame) / (next_key.frame - previous.frame)
            pose = pose.blend(next_key.pose, fraction)
            inbetween = "linear"
    held = frame != previous.frame and inbetween == "hold"
    rep_asset = None
    rep_origin = (0, 0)
    keep_gaps = True
    active_span = active_rep_span(spans, frame, previous.asset)
    if active_span is not None:
        replacement = available.get(active_span.asset)
        if replacement is not None:
            rep_asset = replacement
            rep_origin = active_span.origin
            keep_gaps = active_span.preserve_gaps
    return Placement(layer, asset, pose, previous.frame, inbetween, previous.evidence, held,
                     rep_asset, rep_origin, keep_gaps, active_span if rep_asset is not None else None)


class RenderContext:
    def __init__(self, studio, shot, cache):
        self.studio = studio
        self.shot = shot
        self.scene = shot.scene
        self.cache = cache
        self.available = {item.key:item for item in studio.assets(shot.id)}

    def asset(self, key):
        try:
            return self.available[key]
        except (KeyError, TypeError) as error:
            raise StudioError("Choose a source image from this shot") from error

    def source(self, asset):
        return self.cache.get(asset.sha256, lambda: self.studio.normalized(asset))

    def placements(self, frame, *, only=(), without=(), include_hidden=False):
        placements = []
        for layer in self.scene.layers:
            if (not layer.visible and not include_hidden) or layer.id in without:
                continue
            if only and layer.id not in only:
                continue
            picked = placement_at(layer, frame, self.available, self.scene.spans_for(layer.id))
            if picked is not None:
                placements.append(picked)
        return tuple(placements)

    def layer_at(self, frame, layer_id, *, show_hidden=True):
        layer = self.scene.layer(layer_id)
        if not show_hidden and not layer.visible:
            return None
        return placement_at(layer, frame, self.available, self.scene.spans_for(layer.id))

    def layer_footprint(self, placement, area):
        source = self.source(placement.asset)
        if placement.rep_asset is not None:
            replacement = self.source(placement.rep_asset)
            return project_replacement(placement.pose, source, replacement,
                                       placement.rep_origin, area,
                                       keep_gaps=placement.rep_keep_gaps)
        return project(placement.pose, source, area)

    def render(self, frame, area=None, *, inspect=False, only=(), without=()):
        area = area or self.scene.extent
        placements = self.placements(frame, only=only, without=without)
        remaining = np.ones(area.shape, dtype=np.float32)
        combined = np.zeros((*area.shape, 3), dtype=np.float32)
        owner = largest = None
        if inspect:
            # Each retained layer carries an area-sized plane and source coverage.
            if area.area * max(1, len(placements)) > 6_000_000:
                raise StudioError("Narrow the inspection area or hide layers to fit the evidence budget")
            owner = np.full(area.shape, -1, dtype=np.int16)
            largest = np.zeros(area.shape, dtype=np.float32)
        projections = []
        for index in reversed(range(len(placements))):
            placement = placements[index]
            rgb, opacity = self.layer_footprint(placement, area)
            effective = opacity * remaining
            combined += rgb * effective[..., None]
            remaining *= 1 - opacity
            if inspect:
                better = effective > largest
                owner[better] = index
                largest[better] = effective[better]
                projections.append(Projection(placement, rgb, opacity, effective, 1 - remaining.copy()))
        alpha = 1 - remaining
        straight = np.divide(combined, alpha[..., None], out=np.zeros_like(combined),
                             where=(alpha > 1e-7)[..., None])
        return Composite(area, merge_rgba(straight, alpha), alpha, owner,
                         tuple(reversed(projections)), placements)

    def backing(self):
        value = self.scene.backdrop
        return [int(value[i:i + 2], 16) for i in (1, 3, 5)]

    def frame_metadata(self, frame):
        visible = [item.describe() for item in self.placements(frame)]
        return {"frame":frame, "time_seconds":round((frame - self.scene.first) / self.scene.fps, 6),
                "visible":visible, "direct_image_count":sum(item["inbetween"] == "key" for item in visible)}

    def placement_bounds(self, frame, layer_id, *, threshold=.5):
        placement = self.layer_at(frame, layer_id)
        if placement is None:
            return None
        window = projected_extent(placement.pose, placement.asset.width, placement.asset.height,
                                  self.scene.extent)
        if window.area == 0:
            return None
        _, alpha = self.layer_footprint(placement, window)
        return support_bounds(alpha >= threshold, (window.x0, window.y0))

    def contact_preview(self, frame, max_width, max_height, area=None):
        result = self.render(frame, area)
        pixels = flattened(result.image, self.backing())
        image = Image.fromarray(pixels, "RGB")
        image.thumbnail((max_width, max_height), Image.Resampling.LANCZOS)
        return image


def frame_delta(left, right, threshold=.08):
    rgb_a, alpha_a = rgba_linear(left.image)
    rgb_b, alpha_b = rgba_linear(right.image)
    supports = (alpha_a >= .5) & (alpha_b >= .5)
    only_a, only_b = (alpha_a >= .5) & ~supports, (alpha_b >= .5) & ~supports
    delta = np.sqrt(np.mean((rgb_a - rgb_b) ** 2, axis=-1))
    diff = supports & (delta > threshold)
    return {
        "shared": supports,
        "only_a": only_a,
        "only_b": only_b,
        "pixel_delta": delta,
        "stressed": diff,
    }
