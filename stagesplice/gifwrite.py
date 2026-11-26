"""Minimal GIF muxer that never merges identical frames.

Pillow's GIF writer collapses two consecutive pixel-identical frames into one
and adds their durations together.  For inspection previews the crew still
needs to step through every planned frame, including neighbouring cells with
the same drawing.  We therefore quantise with Pillow, extract each frame's
LZW image block from a single-frame GIF and re-mux the blocks ourselves with
explicit Graphic Control Extensions.  Delays are written directly in the
GIF unit: centiseconds.
"""

from __future__ import annotations

import struct
from io import BytesIO

from PIL import Image

from .model import StudioError

GIF_TRAILER = 0x3B
IMAGE_DESCRIPTOR = 0x2C
EXTENSION = 0x21


def _read_subblocks(blob, pos):
    """Return (data_end_position_including_terminator, payload)."""
    chunks = []
    while True:
        size = blob[pos]
        pos += 1
        if size == 0:
            return pos, b"".join(chunks)
        chunks.append(blob[pos:pos + size])
        pos += size


def extract_image_block(image):
    """Save one P-mode image as GIF and return a self-contained image block.

    The returned bytes start at 0x2C and include the raster data terminator.
    Any global colour table is promoted to a local colour table so the block
    can be re-used inside a muxed GIF with an empty logical-screen table.
    """
    if image.mode != "P":
        image = image.convert("P", palette=Image.Palette.ADAPTIVE, colors=224)
    buffer = BytesIO()
    image.save(buffer, format="GIF")
    blob = buffer.getvalue()

    if blob[:6] not in (b"GIF87a", b"GIF89a"):
        raise StudioError("Could not encode a preview frame as GIF")
    packed = blob[10]
    pos = 13  # after the 7-byte logical screen descriptor
    gct_bytes = None
    gct_size_bits = packed & 0x07
    if packed & 0x80:
        table_len = 3 * (2 ** (gct_size_bits + 1))
        gct_bytes = blob[pos:pos + table_len]
        pos += table_len

    descriptor_pos = None
    while pos < len(blob):
        marker = blob[pos]
        if marker == IMAGE_DESCRIPTOR:
            descriptor_pos = pos
            break
        if marker == GIF_TRAILER:
            break
        if marker == EXTENSION:
            pos += 2  # introducer + label
            pos, _ = _read_subblocks(blob, pos)
            continue
        # Unexpected byte; advance one rather than fail the whole export.
        pos += 1

    if descriptor_pos is None:
        raise StudioError("Could not read an encoded GIF frame")

    d = descriptor_pos
    desc_packed = blob[d + 9]
    cursor = d + 10
    local_table = None
    if desc_packed & 0x80:
        bits = desc_packed & 0x07
        table_len = 3 * (2 ** (bits + 1))
        local_table = blob[cursor:cursor + table_len]
        cursor += table_len

    # LZW minimum code size byte + data sub-blocks.
    if cursor >= len(blob):
        raise StudioError("GIF frame data is incomplete")
    raster_start = cursor
    cursor += 1  # LZW minimum code size
    end_pos, _ = _read_subblocks(blob, cursor)
    raster_tail = blob[raster_start:end_pos]  # min code size + sub-blocks + terminator

    descriptor = bytearray(blob[d:d + 10])
    if local_table is not None:
        table = local_table
    elif gct_bytes is not None:
        # Promote the global table to a local one with matching size bits,
        # preserving the interlace flag.
        table = gct_bytes
        descriptor[9] = 0x80 | (desc_packed & 0x40) | gct_size_bits
    else:
        table = b""
        descriptor[9] = desc_packed & 0x7F

    return bytes(descriptor) + table + raster_tail


def write_gif(frames, durations_cs, loop=0, disposal=2):
    """Mux P-mode ``frames`` with one centisecond delay per frame.

    Every input frame becomes exactly one GIF frame, even when identical.
    Returns the encoded GIF bytes.
    """
    if not frames:
        raise StudioError("There are no frames to write into the GIF")
    if len(durations_cs) != len(frames):
        raise StudioError("Give every GIF frame one duration")
    blocks = [extract_image_block(frame) for frame in frames]
    first = frames[0]
    width, height = first.size
    width = max(1, min(int(width), 65535))
    height = max(1, min(int(height), 65535))

    out = bytearray()
    out += b"GIF89a"
    # Logical screen: no global colour table; each image carries a local one.
    out += struct.pack("<HHBBB", width, height, 0x00, 0, 0)
    loop = max(0, min(int(loop), 65535))
    out += b"\x21\xFF\x0BNETSCAPE2.0\x03\x01" + struct.pack("<H", loop) + b"\x00"

    disposal_bits = (int(disposal) & 0x07) << 2
    for cs, block in zip(durations_cs, blocks):
        delay = max(0, min(int(cs), 65535))
        packed = disposal_bits  # no transparency, user input = 0
        out += b"\x21\xF9\x04" + bytes((packed,)) + struct.pack("<H", delay) + b"\x00\x00"
        out += block
    out += b"\x3B"
    return bytes(out)
