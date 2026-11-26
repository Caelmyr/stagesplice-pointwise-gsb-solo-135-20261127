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


@dataclass(frozen=True)
class Layer:
    id: str
    name: str
    visible: bool
    locked: bool
    keys: tuple[Keyframe, ...]
    role: str

    @classmethod
    def parse(cls, raw, first, last):
        raw = document(raw, "layer")
        keys = list_value(raw.get("keys", []), "layer keyframes", MAX_FRAMES)
        keys = tuple(sorted((Keyframe.parse(row, first, last) for row in keys), key=lambda row: row.frame))
        if len({key.frame for key in keys}) != len(keys):
            raise StudioError("A layer can only have one keyframe at each shot frame")
        return cls(
            id=token(raw.get("id"), "layer ID"),
            name=label(raw.get("name"), "layer name", 64, "Untitled layer"),
            visible=switch(raw.get("visible"), "visible", True),
            locked=switch(raw.get("locked"), "protected"),
            keys=keys,
            role=choice(raw.get("role"), "layer role", ("set", "performer", "prop", "overlay"), "prop"),
        )

    def to_dict(self):
        return dict(id=self.id, name=self.name, visible=self.visible, locked=self.locked,
                    keys=[key.to_dict() for key in self.keys], role=self.role)

    def active(self, frame):
        prior = None
        for key in self.keys:
            if key.frame == frame:
                return key
            if key.frame > frame:
                break
            prior = key
        return prior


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

    @classmethod
    def parse(cls, raw):
        raw = document(raw, "scene")
        width = whole(raw.get("width"), "canvas width", 32, FRAME_LIMIT, 720)
        height = whole(raw.get("height"), "canvas height", 32, FRAME_LIMIT, 480)
        if width * height > 8_388_608:
            raise StudioError("The canvas is limited to 8,388,608 pixels")
        first = whole(raw.get("first"), "first frame", 1, 100_000, 1)
        last = whole(raw.get("last"), "last frame", first, first + MAX_FRAMES - 1, first + 11)
        layers = tuple(Layer.parse(row, first, last)
                       for row in list_value(raw.get("layers", []), "layers", MAX_LAYERS))
        ids = {layer.id for layer in layers}
        if len(ids) != len(layers):
            raise StudioError("Layer IDs must be unique")
        notes = tuple(RetakeNote.parse(row, first, last)
                      for row in list_value(raw.get("notes", []), "retake notes", 240))
        if any(row.layer is not None and row.layer not in ids for row in notes):
            raise StudioError("A retake note refers to a missing layer")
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

    def asset_ids(self):
        return {key.asset for layer in self.layers for key in layer.keys if key.asset}

    def to_dict(self):
        return dict(name=self.name, width=self.width, height=self.height, first=self.first,
                    last=self.last, fps=self.fps, layers=[row.to_dict() for row in self.layers],
                    notes=[row.to_dict() for row in self.notes], backdrop=self.backdrop,
                    pixel_aspect=self.pixel_aspect)
