from __future__ import annotations

from dataclasses import dataclass
import math
import re
from collections.abc import Mapping, Sequence


MAX_FRAMES = 240
MAX_LAYERS = 12
FRAME_LIMIT = 4096
TOKEN_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}\Z")


class StudioError(ValueError):
    """A field or operation the user can correct."""


class Conflict(StudioError):
    """The saved scene changed since it was opened."""


class Missing(StudioError):
    """An image or project is no longer present."""


def document(value, name="input"):
    if not isinstance(value, Mapping):
        raise StudioError(f"{name} must be an object")
    return dict(value)


def list_value(value, name, maximum, minimum=0):
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise StudioError(f"{name} must be a list")
    if not minimum <= len(value) <= maximum:
        raise StudioError(f"{name} requires {minimum} to {maximum} entries")
    return list(value)


def label(value, name, limit=100, default=""):
    if value is None:
        return default
    if not isinstance(value, str):
        raise StudioError(f"{name} must be text")
    value = value.strip()
    if len(value) > limit:
        raise StudioError(f"{name} must be at most {limit} characters")
    return value or default


def token(value, name):
    if not isinstance(value, str) or not TOKEN_RE.fullmatch(value):
        raise StudioError(f"{name} must contain letters, numbers, hyphens or underscores")
    return value


def number(value, name, minimum, maximum, default=None):
    if value in (None, "") and default is not None:
        value = default
    if isinstance(value, bool):
        raise StudioError(f"{name} must be a number")
    try:
        result = float(value)
    except (ValueError, TypeError, OverflowError) as error:
        raise StudioError(f"{name} must be a number") from error
    if not math.isfinite(result) or not minimum <= result <= maximum:
        raise StudioError(f"{name} must be between {minimum} and {maximum}")
    return result


def whole(value, name, minimum, maximum, default=None):
    result = number(value, name, minimum, maximum, default)
    if not result.is_integer():
        raise StudioError(f"{name} must be a whole number")
    return int(result)


def switch(value, name, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    raise StudioError(f"{name} must be a checkbox")


def choice(value, name, options, default=None):
    if value in (None, "") and default is not None:
        value = default
    if value not in options:
        raise StudioError(f"{name} must be one of {', '.join(options)}")
    return value


def channels(value, name="color"):
    if isinstance(value, str) and re.fullmatch(r"#[a-fA-F0-9]{6}", value):
        return tuple(int(value[i:i + 2], 16) for i in (1, 3, 5))
    raw = list_value(value, name, 3, 3)
    return tuple(whole(i, name + " channel", 0, 255) for i in raw)


def rect_color(value):
    return "#" + "".join(f"{i:02x}" for i in channels(value))


@dataclass(frozen=True)
class Box:
    x0: int
    y0: int
    x1: int
    y1: int

    @property
    def width(self):
        return self.x1 - self.x0

    @property
    def height(self):
        return self.y1 - self.y0

    @property
    def area(self):
        return self.width * self.height

    @property
    def shape(self):
        return self.height, self.width

    @property
    def slices(self):
        return slice(self.y0, self.y1), slice(self.x0, self.x1)

    def as_dict(self):
        return dict(x=self.x0, y=self.y0, width=self.width, height=self.height)

    def expanded(self, radius, limit):
        bounds = Box(self.x0 - radius, self.y0 - radius, self.x1 + radius, self.y1 + radius)
        return bounds.intersect(limit)

    def intersect(self, other):
        x0 = max(self.x0, other.x0)
        x1 = max(x0, min(self.x1, other.x1))
        y0 = max(self.y0, other.y0)
        y1 = max(y0, min(self.y1, other.y1))
        return Box(x0, y0, x1, y1)

    def contains(self, x, y):
        return self.x0 <= x < self.x1 and self.y0 <= y < self.y1

    @classmethod
    def extent(cls, width, height):
        return cls(0, 0, width, height)

    @classmethod
    def parse(cls, value, extent, name="area"):
        if value is None:
            return extent
        value = document(value, name)
        x = whole(value.get("x"), f"{name} left", extent.x0, extent.x1 - 1)
        y = whole(value.get("y"), f"{name} top", extent.y0, extent.y1 - 1)
        width = whole(value.get("width"), f"{name} width", 1, extent.x1 - x)
        height = whole(value.get("height"), f"{name} height", 1, extent.y1 - y)
        return cls(x, y, x + width, y + height)


def point(value, name, *, extent=None):
    if isinstance(value, Mapping):
        raw = value.get("x"), value.get("y")
    else:
        raw = list_value(value, name, 2, 2)
    if extent is None:
        return number(raw[0], name + " x", -8192, 8192), number(raw[1], name + " y", -8192, 8192)
    return (
        number(raw[0], name + " x", extent.x0, extent.x1 - 1),
        number(raw[1], name + " y", extent.y0, extent.y1 - 1),
    )


def inclusive_span(value, first, last, name="frame span"):
    if value is None:
        return first, last
    raw = list_value(value, name, 2, 2)
    start = whole(raw[0], f"{name} start", first, last)
    return start, whole(raw[1], f"{name} end", start, last)


@dataclass(frozen=True)
class Pose:
    x: float = 0
    y: float = 0
    angle: float = 0
    scale: float = 1
    opacity: float = 1
    flip: bool = False

    @classmethod
    def parse(cls, value):
        raw = document(value or {}, "pose")
        return cls(
            x=number(raw.get("x"), "horizontal position", -8192, 8192, 0),
            y=number(raw.get("y"), "vertical position", -8192, 8192, 0),
            angle=number(raw.get("angle"), "rotation", -1440, 1440, 0),
            scale=number(raw.get("scale"), "scale", .01, 10, 1),
            opacity=number(raw.get("opacity"), "opacity", 0, 1, 1),
            flip=switch(raw.get("flip"), "mirror"),
        )

    def to_dict(self):
        return {
            "x": self.x,
            "y": self.y,
            "angle": self.angle,
            "scale": self.scale,
            "opacity": self.opacity,
            "flip": self.flip,
        }

    def blend(self, other, fraction):
        if fraction <= 0:
            return self
        if fraction >= 1:
            return other
        difference = (other.angle - self.angle + 180) % 360 - 180
        return Pose(
            self.x + (other.x - self.x) * fraction,
            self.y + (other.y - self.y) * fraction,
            self.angle + difference * fraction,
            self.scale + (other.scale - self.scale) * fraction,
            self.opacity + (other.opacity - self.opacity) * fraction,
            self.flip,
        )


@dataclass(frozen=True)
class Keyframe:
    frame: int
    asset: str | None
    pose: Pose
    inbetween: str
    note: str
    evidence: str

    @classmethod
    def parse(cls, value, first, last):
        raw = document(value, "keyframe")
        asset = raw.get("asset")
        return cls(
            frame=whole(raw.get("frame"), "keyframe frame", first, last),
            asset=token(asset, "asset ID") if asset not in (None, "") else None,
            pose=Pose.parse(raw.get("pose")),
            inbetween=choice(raw.get("inbetween"), "interpolation", ("hold", "linear"), "hold"),
            note=label(raw.get("note"), "keyframe note", 240),
            evidence=choice(raw.get("evidence"), "keyframe evidence", ("original", "reference"), "original"),
        )

    def to_dict(self):
        return dict(
            frame=self.frame,
            asset=self.asset,
            pose=self.pose.to_dict(),
            inbetween=self.inbetween,
            note=self.note,
            evidence=self.evidence,
        )


REP_SPAN_KEYS = (
    "representatives", "representative_spans", "rep_spans", "rep_ranges",
    "source_representatives", "image_representatives",
    "source_swaps", "image_swaps", "frame_swaps", "swaps",
    "replacements", "replacement_spans", "overrides", "source_overrides",
    "standins", "stand_ins", "source_spans", "source_ranges", "asset_ranges",
    "image_ranges", "interval_sources",
)


@dataclass(frozen=True)
class RepSpan:
    """A non-destructive interval that re-sources a layer's imagery.

    Keyframes and their interpolation are never rewritten: the span only asks
    the compositor to sample a translated representative crop for frames
    inside ``start..end`` while keeping the original pose path and alpha.
    """

    start: int
    end: int
    asset: str
    origin: tuple[float, float] = (0, 0)
    source_asset: str | None = None
    layer: str | None = None
    id: str | None = None
    note: str = ""
    preserve_gaps: bool = True

    @classmethod
    def parse(cls, value, first, last, *, layer=None):
        raw = document(value, "representative span")
        span = raw.get("span")
        if span is None:
            span = raw.get("frames", raw.get("range", raw.get("interval")))
        start = raw.get("start", raw.get("first", raw.get("frame_start", raw.get("from"))))
        end = raw.get("end", raw.get("last", raw.get("stop", raw.get("frame_end", raw.get("to")))))
        if span is not None and start is None and end is None:
            pair = list_value(span, "representative span", 2, 2)
            start, end = pair[0], pair[1]
        start = whole(start, "representative first frame", first, last)
        end = whole(end, "representative last frame", start, last, start)
        asset_value = raw.get("asset")
        if asset_value in (None, ""):
            for alias in ("asset_id", "representative", "representative_asset", "rep_asset",
                          "rep", "replacement_asset", "replacement", "image", "source_id"):
                if raw.get(alias) not in (None, ""):
                    asset_value = raw[alias]
                    break
        asset = token(asset_value, "representative asset ID") if asset_value not in (None, "") else None
        if asset is None:
            raise StudioError("A representative span needs an image")
        origin_value = raw.get("origin", raw.get("offset", raw.get("origin_offset")))
        if origin_value is None:
            ox = number(raw.get("ox", raw.get("dx", 0)), "representative origin x", -16384, 16384, 0)
            oy = number(raw.get("oy", raw.get("dy", 0)), "representative origin y", -16384, 16384, 0)
            origin = (ox, oy)
        elif isinstance(origin_value, Mapping):
            origin = (
                number(origin_value.get("x", origin_value.get("ox", origin_value.get("dx", 0))),
                       "representative origin x", -16384, 16384, 0),
                number(origin_value.get("y", origin_value.get("oy", origin_value.get("dy", 0))),
                       "representative origin y", -16384, 16384, 0),
            )
        else:
            pair = list_value(origin_value, "representative origin", 2, 2)
            origin = (
                number(pair[0], "representative origin x", -16384, 16384),
                number(pair[1], "representative origin y", -16384, 16384),
            )
        source_value = raw.get("source_asset", raw.get("original_asset", raw.get("target_asset")))
        source_asset = token(source_value, "replaced source ID") if source_value not in (None, "") else None
        layer_value = raw.get("layer", raw.get("layer_id", layer))
        layer_id = token(layer_value, "representative layer ID") if layer_value not in (None, "") else layer
        span_id = raw.get("id", raw.get("span_id"))
        return cls(
            start=start, end=end, asset=asset, origin=(float(origin[0]), float(origin[1])),
            source_asset=source_asset, layer=layer_id,
            id=token(span_id, "representative span ID") if span_id not in (None, "") else None,
            note=label(raw.get("note"), "representative note", 240),
            preserve_gaps=switch(raw.get("preserve_gaps", raw.get("keep_gaps")), "preserve gaps", True),
        )

    def key(self):
        return (self.layer, self.start, self.end, self.asset,
                self.source_asset, self.origin[0], self.origin[1])

    def covers(self, frame, source_asset=None):
        if not self.start <= frame <= self.end:
            return False
        if self.source_asset is None or source_asset is None:
            return True
        return self.source_asset == source_asset

    def to_dict(self, *, with_layer=True):
        result = dict(start=self.start, end=self.end, asset=self.asset,
                      origin=[self.origin[0], self.origin[1]], preserve_gaps=self.preserve_gaps)
        if self.id is not None:
            result["id"] = self.id
        if with_layer and self.layer is not None:
            result["layer"] = self.layer
        if self.source_asset is not None:
            result["source_asset"] = self.source_asset
        if self.note:
            result["note"] = self.note
        return result


@dataclass(frozen=True)
class Layer:
    id: str
    name: str
    visible: bool
    locked: bool
    keys: tuple[Keyframe, ...]
    role: str
    reps: tuple[RepSpan, ...] = ()

    @classmethod
    def parse(cls, raw, first, last):
        raw = document(raw, "layer")
        keys = list_value(raw.get("keys", []), "layer keyframes", MAX_FRAMES)
        keys = tuple(sorted((Keyframe.parse(row, first, last) for row in keys), key=lambda row: row.frame))
        if len({key.frame for key in keys}) != len(keys):
            raise StudioError("A layer can only have one keyframe at each shot frame")
        reps = _parse_rep_containers(raw, first, last, layer=raw.get("id"))
        return cls(
            id=token(raw.get("id"), "layer ID"),
            name=label(raw.get("name"), "layer name", 64, "Untitled layer"),
            visible=switch(raw.get("visible"), "visible", True),
            locked=switch(raw.get("locked"), "protected"),
            keys=keys,
            role=choice(raw.get("role"), "layer role", ("set", "performer", "prop", "overlay"), "prop"),
            reps=reps,
        )

    def to_dict(self):
        result = dict(id=self.id, name=self.name, visible=self.visible, locked=self.locked,
                      keys=[key.to_dict() for key in self.keys], role=self.role)
        if self.reps:
            result["representatives"] = [span.to_dict(with_layer=False) for span in self.reps]
        return result

    def active(self, frame):
        prior = None
        for key in self.keys:
            if key.frame == frame:
                return key
            if key.frame > frame:
                break
            prior = key
        return prior


def _as_entries(value):
    if isinstance(value, Mapping):
        return [value]
    return value


def _parse_rep_containers(raw, first, last, *, layer):
    """Read representative spans from any of the accepted field aliases."""
    spans = []
    seen = set()
    for field in REP_SPAN_KEYS:
        value = raw.get(field) if isinstance(raw, Mapping) else None
        if value is None:
            continue
        for entry in list_value(_as_entries(value), field, MAX_FRAMES):
            span = RepSpan.parse(entry, first, last, layer=layer)
            if span.key() not in seen:
                seen.add(span.key())
                spans.append(span)
    return tuple(spans)


@dataclass(frozen=True)
class RetakeNote:
    start: int
    end: int
    layer: str | None
    reason: str
    disposition: str

    @classmethod
    def parse(cls, raw, first, last):
        raw = document(raw, "retake note")
        start = whole(raw.get("start"), "retake start", first, last)
        target = raw.get("layer")
        return cls(
            start=start,
            end=whole(raw.get("end"), "retake end", start, last, start),
            layer=token(target, "retake layer") if target not in ("", None) else None,
            reason=label(raw.get("reason"), "retake reason", 240, "Review on stage"),
            disposition=choice(raw.get("disposition"), "retake disposition", ("reshoot", "review", "cleared"), "review"),
        )

    def to_dict(self):
        return dict(start=self.start, end=self.end, layer=self.layer,
                    reason=self.reason, disposition=self.disposition)


@dataclass(frozen=True)
class Scene:
    name: str
    width: int
    height: int
    first: int
    last: int
    fps: float
    layers: tuple[Layer, ...]
    notes: tuple[RetakeNote, ...]
    backdrop: str
    pixel_aspect: float
    representatives: tuple[RepSpan, ...] = ()

    @classmethod
    def parse(cls, raw):
        raw = document(raw, "scene")
        width = whole(raw.get("width"), "canvas width", 32, FRAME_LIMIT, 720)
        height = whole(raw.get("height"), "canvas height", 32, FRAME_LIMIT, 480)
        if width * height > 8_388_608:
            raise StudioError("The canvas is limited to 8,388,608 pixels")
        first = whole(raw.get("first"), "first frame", 1, 100_000, 1)
        last = whole(raw.get("last"), "last frame", first, first + MAX_FRAMES - 1, first + 11)
        layer_rows = list_value(raw.get("layers", []), "layers", MAX_LAYERS)
        layers = tuple(Layer.parse(row, first, last) for row in layer_rows)
        ids = {layer.id for layer in layers}
        if len(ids) != len(layers):
            raise StudioError("Layer IDs must be unique")
        notes = tuple(RetakeNote.parse(row, first, last)
                      for row in list_value(raw.get("notes", []), "retake notes", 240))
        if any(row.layer is not None and row.layer not in ids for row in notes):
            raise StudioError("A retake note refers to a missing layer")
        representatives = _scene_reps(raw, layer_rows, layers, first, last, ids)
        return cls(
            name=label(raw.get("name"), "scene name", 100, "Untitled shot"),
            width=width,
            height=height,
            first=first,
            last=last,
            fps=number(raw.get("fps"), "frame rate", 1, 60, 12),
            layers=layers,
            notes=notes,
            backdrop=rect_color(raw.get("backdrop", "#202632")),
            pixel_aspect=number(raw.get("pixel_aspect"), "pixel aspect", .5, 2, 1),
            representatives=representatives,
        )

    @property
    def extent(self):
        return Box.extent(self.width, self.height)

    @property
    def frame_count(self):
        return self.last - self.first + 1

    def frame(self, value):
        return whole(value, "shot frame", self.first, self.last, self.first)

    def layer(self, layer_id):
        for layer in self.layers:
            if layer.id == layer_id:
                return layer
        raise Missing("That layer is missing")

    def spans_for(self, layer_id):
        return tuple(span for span in self.representatives if span.layer == layer_id)

    def asset_ids(self):
        used = {key.asset for layer in self.layers for key in layer.keys if key.asset}
        used.update(span.asset for span in self.representatives if span.asset)
        used.update(span.source_asset for span in self.representatives if span.source_asset)
        return used

    def to_dict(self):
        result = dict(name=self.name, width=self.width, height=self.height, first=self.first,
                      last=self.last, fps=self.fps,
                      layers=[_layer_dict_with_spans(layer, self.representatives)
                              for layer in self.layers],
                      notes=[row.to_dict() for row in self.notes], backdrop=self.backdrop,
                      pixel_aspect=self.pixel_aspect)
        if self.representatives:
            result["representatives"] = [span.to_dict() for span in self.representatives]
        return result


def _layer_dict_with_spans(layer, scene_spans):
    """Serialize a layer, merging scene-level spans that target it."""
    own_keys = {span.key() for span in layer.reps}
    extra = [span for span in scene_spans
             if span.layer == layer.id and span.key() not in own_keys]
    data = layer.to_dict()
    if not extra:
        return data
    merged = list(data.get("representatives", []))
    for span in extra:
        merged.append(span.to_dict(with_layer=False))
    data["representatives"] = merged
    return data


def _scene_reps(raw, layer_rows, layers, first, last, layer_ids):
    spans = []
    seen = set()

    def add(span):
        if span.layer is None:
            raise StudioError("A representative span must name a layer")
        if span.layer not in layer_ids:
            raise StudioError("A representative span refers to a missing layer")
        if span.key() not in seen:
            seen.add(span.key())
            spans.append(span)

    # Canonical / aliased scene-level containers. Entries without a layer id
    # belong to a layer-scoped container and are recovered from Layer.reps.
    for field in REP_SPAN_KEYS:
        value = raw.get(field)
        if value is None:
            continue
        for entry in list_value(_as_entries(value), field, MAX_FRAMES):
            row = document(entry, field)
            if row.get("layer", row.get("layer_id")) is None:
                continue
            add(RepSpan.parse(row, first, last))

    # Layer-scoped aliases already parsed on each Layer; recover and tag them.
    for layer in layers:
        for span in layer.reps:
            tagged = RepSpan(**{**span.__dict__, "layer": layer.id}) if span.layer is None else span
            add(tagged)
    return tuple(spans)
