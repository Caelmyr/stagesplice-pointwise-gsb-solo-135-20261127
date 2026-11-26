from __future__ import annotations

from functools import lru_cache
from io import BytesIO
import math
import warnings

import numpy as np
from PIL import Image, ImageCms, ImageOps, UnidentifiedImageError
from scipy import ndimage

from .model import Box, Pose, StudioError


MAX_PIXELS = 12_582_912
MAX_UPLOAD = 18 * 1024 * 1024
MAX_SIDE = 8192
CHANNEL = 255.
LUMA = np.array([.2126, .7152, .0722], dtype=np.float32)
SRGB_ICC = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB"))


def open_source(raw, *, limit=MAX_UPLOAD):
    if not raw or len(raw) > limit:
        raise StudioError("Choose a nonempty image under 18 MiB")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(raw)) as original:
                width, height = original.size
                if min(width, height) < 1 or max(width, height) > MAX_SIDE or width * height > MAX_PIXELS:
                    raise StudioError("Source image exceeds the 8,192-side or 12,582,912-pixel limit")
                if original.format not in ("PNG", "JPEG", "WEBP", "TIFF"):
                    raise StudioError("Choose PNG, JPEG, WebP or a single-page TIFF")
                if getattr(original, "n_frames", 1) != 1:
                    raise StudioError("Choose one still image per upload")
                image = ImageOps.exif_transpose(original)
                has_profile = bool(image.info.get("icc_profile"))
                accepted_format = original.format
                flag = "assumed-srgb"
                alpha = image.convert("RGBA").getchannel("A")
                if has_profile:
                    try:
                        source_profile = ImageCms.getOpenProfile(BytesIO(image.info["icc_profile"]))
                        source_colors = image if image.mode in ("RGB", "CMYK", "LAB", "L") else image.convert("RGB")
                        image = ImageCms.profileToProfile(source_colors, source_profile, SRGB_ICC, outputMode="RGB")
                        flag = "converted-to-srgb"
                    except (OSError, ValueError, ImageCms.PyCMSError) as error:
                        raise StudioError("The embedded color profile cannot be converted to sRGB") from error
                else:
                    image = image.convert("RGB")
                image.putalpha(alpha)
                image.load()
                image.info.clear()
                return image, {"profile":flag, "format":accepted_format,
                               "width":image.width, "height":image.height}
    except StudioError:
        raise
    except (UnidentifiedImageError, SyntaxError, OSError, Image.DecompressionBombError,
            Image.DecompressionBombWarning) as error:
        raise StudioError("The selected image is damaged or unsupported") from error


def load_rgba(path):
    with Image.open(path) as source:
        return np.asarray(source.convert("RGBA"), dtype=np.uint8).copy()


def pixel_bytes(image, *, profile=True):
    if isinstance(image, np.ndarray):
        image = Image.fromarray(image)
    result = BytesIO()
    info = {"icc_profile": SRGB_ICC.tobytes()} if profile and image.mode in ("RGB", "RGBA") else {}
    image.save(result, "PNG", compress_level=4, **info)
    return result.getvalue()


def confine(array):
    return np.rint(np.clip(array, 0, 1) * CHANNEL).astype(np.uint8)


def normalized(array):
    return array.astype(np.float32) / CHANNEL


def to_linear(array):
    array = np.clip(array, 0, 1)
    return np.where(array <= .04045, array / 12.92, ((array + .055) / 1.055) ** 2.4)


def to_perceptual(array):
    array = np.clip(array, 0, 1)
    return np.where(array <= .0031308, 12.92 * array, 1.055 * array ** (1 / 2.4) - .055)


def rgba_linear(array):
    rgb = to_linear(normalized(array[..., :3]))
    return rgb, normalized(array[..., 3])


def rgb_luma(array):
    return np.sum(array * LUMA, axis=-1)


def encoded_luma(array):
    return to_perceptual(rgb_luma(to_linear(normalized(array[..., :3]))))


def merge_rgba(rgb, alpha, *, linear=True):
    out = np.empty((*alpha.shape, 4), dtype=np.uint8)
    palette = to_perceptual(rgb) if linear else rgb
    out[..., :3] = confine(palette)
    out[..., 3] = confine(alpha)
    out[alpha <= 0] = 0
    return out


def paint_mask(mask, rgb, intensity=180):
    out = np.zeros((*mask.shape, 4), dtype=np.uint8)
    out[mask, :3] = rgb
    out[mask, 3] = intensity
    return out


def checker(box, scale=12, lights=(192, 226)):
    yy, xx = np.indices(box.shape, dtype=np.int32)
    shade = (yy + box.y0) // scale + (xx + box.x0) // scale
    indices = shade & 1
    return np.repeat(np.take(lights, indices).astype(np.uint8)[..., None], 3, axis=2)


def flattened(array, backing):
    current, alpha = rgba_linear(array)
    base = to_linear(normalized(np.asarray(backing, dtype=np.uint8)))
    result = current * alpha[..., None] + base * (1 - alpha[..., None])
    return confine(to_perceptual(result))


def difference_image(a, b, mask, scale=5):
    ac = to_linear(normalized(a[..., :3]))
    bc = to_linear(normalized(b[..., :3]))
    distances = np.sqrt(np.mean((ac - bc) ** 2, axis=-1))
    v = np.clip(distances * scale, 0, 1)
    rgba = np.zeros((*mask.shape, 4), np.uint8)
    rgba[..., 0] = confine(v)
    rgba[..., 1] = confine(np.sqrt(v) * (1 - v) * 1.5)
    rgba[..., 2] = confine((1 - v) * v)
    rgba[..., 3] = mask.astype(np.uint8) * 255
    return rgba, distances


def alpha_overlay(a, marks):
    base = Image.fromarray(a, "RGBA")
    base.alpha_composite(Image.fromarray(marks, "RGBA"))
    return np.asarray(base, dtype=np.uint8)


def down_fitted(array, limit_width, limit_height):
    image = Image.fromarray(array)
    ratio = min(1, limit_width / image.width, limit_height / image.height)
    size = max(1, round(image.width * ratio)), max(1, round(image.height * ratio))
    if size != image.size:
        image = image.resize(size, Image.Resampling.LANCZOS)
    return np.asarray(image)


def solid_mask(array, threshold=.5):
    return normalized(array[..., 3]) >= threshold


def support_bounds(mask, origin=(0, 0)):
    yy, xx = np.nonzero(mask)
    if not len(xx):
        return None
    x0, y0 = origin
    return Box(int(xx.min()) + x0, int(yy.min()) + y0,
               int(xx.max()) + x0 + 1, int(yy.max()) + y0 + 1)


def safe_percentile(sample, values=(10, 50, 90)):
    if not sample.size:
        return [None] * len(values)
    return np.round(np.percentile(sample, values), 5).tolist()


def band_structure(connectivity=8):
    return ndimage.generate_binary_structure(2, 2 if connectivity == 8 else 1)


def connected_regions(mask, *, connectivity=8, limit=80):
    labels, count = ndimage.label(mask, structure=band_structure(connectivity))
    areas = np.bincount(labels.ravel(), minlength=count + 1)
    ranking = np.argsort(-areas[1:], kind="stable")[:limit] + 1
    objects = ndimage.find_objects(labels)
    return labels, [(int(key), int(areas[key]), objects[key - 1]) for key in ranking], count


def nearest_sample(field, xs, ys, *, fill=0):
    height, width = field.shape[:2]
    ix = np.rint(xs).astype(np.int64)
    iy = np.rint(ys).astype(np.int64)
    ok = (ix >= 0) & (ix < width) & (iy >= 0) & (iy < height)
    result = np.full((*xs.shape, *field.shape[2:]), fill, dtype=field.dtype)
    result[ok] = field[iy[ok], ix[ok]]
    return result


def bilinear_sample(field, xs, ys, *, mode="grid-constant"):
    coords = np.stack((ys, xs))
    if field.ndim == 2:
        return ndimage.map_coordinates(field, coords, order=1, mode=mode, cval=0.)
    return np.stack([ndimage.map_coordinates(field[..., i], coords, order=1, mode=mode, cval=0.)
                     for i in range(field.shape[-1])], axis=-1)


def sample_rgba(array, xs, ys):
    rgb, alpha = rgba_linear(array)
    premultiplied = rgb * alpha[..., None]
    picked = bilinear_sample(premultiplied, xs, ys)
    coverage = bilinear_sample(alpha, xs, ys)
    out = np.divide(picked, coverage[..., None], out=np.zeros_like(picked),
                    where=(coverage > 1e-7)[..., None])
    return out, np.clip(coverage, 0, 1)


def project_affine(pose: Pose, width, height):
    rad = math.radians(pose.angle)
    c, s = math.cos(rad), math.sin(rad)
    k = pose.scale
    fx = -1 if pose.flip else 1
    linear = k * np.array([[fx * c, -s], [fx * s, c]], dtype=np.float64)
    center = np.array([(width - 1) / 2, (height - 1) / 2], dtype=np.float64)
    origin = np.array([pose.x, pose.y], dtype=np.float64)
    trans = origin + center - linear @ center
    return linear, trans


def pose_point(pose, size, x, y):
    linear, trans = project_affine(pose, *size)
    result = linear @ np.array([x, y]) + trans
    return float(result[0]), float(result[1])


def inverse_point(pose, size, x, y):
    linear, trans = project_affine(pose, *size)
    result = np.linalg.solve(linear, np.array([x, y]) - trans)
    return float(result[0]), float(result[1])


def projected_extent(pose, width, height, extent):
    linear, trans = project_affine(pose, width, height)
    corners = np.array([[-1, -1], [-1, height], [width, -1], [width, height]])
    points = corners @ linear.T + trans
    lower = np.floor(points.min(axis=0)).astype(int)
    upper = np.ceil(points.max(axis=0)).astype(int) + 1
    return Box(int(lower[0]), int(lower[1]), int(upper[0]), int(upper[1])).intersect(extent)


def project(pose, array, area):
    height, width = array.shape[:2]
    limit = projected_extent(pose, width, height, area)
    rgb = np.zeros((*area.shape, 3), dtype=np.float32)
    coverage = np.zeros(area.shape, dtype=np.float32)
    if limit.area == 0 or pose.opacity == 0:
        return rgb, coverage
    linear, trans = project_affine(pose, width, height)
    inv = np.linalg.inv(linear)
    ys, xs = np.indices(limit.shape, dtype=np.float64)
    points = np.stack((xs + limit.x0 - trans[0], ys + limit.y0 - trans[1]), axis=-1)
    source = points @ inv.T
    r, a = sample_rgba(array, source[..., 0], source[..., 1])
    yy = slice(limit.y0 - area.y0, limit.y1 - area.y0)
    xx = slice(limit.x0 - area.x0, limit.x1 - area.x0)
    rgb[yy, xx] = r
    coverage[yy, xx] = a * pose.opacity
    return rgb, coverage


@lru_cache(maxsize=12)
def cached_grid(width, height):
    y, x = np.indices((height, width), dtype=np.float32)
    x.flags.writeable = False
    y.flags.writeable = False
    return x, y


def aligned_replacement_pose(pose, original_size, replacement_size, origin):
    """Pose for a translated crop that lands exactly on the original path.

    ``origin=(ox, oy)`` maps crop pixel ``r`` to original pixel ``r+origin``.
    The stage affine of the original pose is preserved exactly.
    """
    width, height = original_size
    rw, rh = replacement_size
    linear, trans = project_affine(pose, width, height)
    ox, oy = origin
    target_trans = trans + linear @ np.array([ox, oy], dtype=np.float64)
    center_r = np.array([(rw - 1) / 2, (rh - 1) / 2], dtype=np.float64)
    replacement_origin = target_trans - center_r + linear @ center_r
    return Pose(x=float(replacement_origin[0]), y=float(replacement_origin[1]),
                angle=pose.angle, scale=pose.scale, opacity=pose.opacity, flip=pose.flip)


def project_replacement(pose, original, replacement, origin, area, *, keep_gaps=True):
    """Project a translated representative crop over the original footprint.

    The pose path comes from the original placement. Coverage is the original
    alpha when ``keep_gaps`` is set, so a replacement can never fill a real
    photographed gap with pixels from another version. Color is sampled from
    the representative crop; original color survives where the crop has no
    evidence.
    """
    rgb_original, coverage_original = project(pose, original, area)
    if replacement is None:
        return rgb_original, coverage_original
    rep_pose = aligned_replacement_pose(pose, (original.shape[1], original.shape[0]),
                                        (replacement.shape[1], replacement.shape[0]), origin)
    rgb_rep, coverage_rep = project(rep_pose, replacement, area)
    if keep_gaps:
        weight = np.clip(np.divide(coverage_rep, np.maximum(coverage_original, 1e-6),
                                   out=np.zeros_like(coverage_rep),
                                   where=coverage_original > 1e-6), 0, 1)[..., None]
        rgb = rgb_rep * weight + rgb_original * (1 - weight)
        return rgb, coverage_original
    # Without gap preservation, take the representative footprint but never
    # exceed the original coverage envelope.
    coverage = np.minimum(coverage_original, coverage_rep)
    return rgb_rep, coverage


def shift_and_copy(array, dx, dy, *, order=1):
    if dx == dy == 0:
        return array.copy()
    yy, xx = cached_grid(array.shape[1], array.shape[0])[::-1]
    if order == 0:
        return nearest_sample(array, xx - dx, yy - dy)
    if array.shape[-1] == 4:
        rgb, coverage = sample_rgba(array, xx - dx, yy - dy)
        return merge_rgba(rgb, coverage)
    return confine(bilinear_sample(normalized(array), xx - dx, yy - dy))
