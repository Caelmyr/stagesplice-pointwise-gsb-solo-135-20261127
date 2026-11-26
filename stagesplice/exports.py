from __future__ import annotations

import csv
import json
import math
from io import BytesIO, StringIO
import posixpath
import re
from zipfile import ZIP_DEFLATED, ZipFile

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .archive import select_slates
from .gifwrite import write_gif
from .holds import HoldInfeasible, schedule_from_raw
from .printproof import print_download
from .slateproof import slate_contact_pdf
from .model import Box, StudioError, choice, inclusive_span, label, whole
from .pixels import flattened, pixel_bytes
from .retakes import retake_board, write_board_csv


def usable_name(name):
    safe = re.sub(r"[^a-zA-Z0-9_-]+", "-", name).strip("-_")[:64]
    return safe or "stage-shot"


def _render_span(context, raw, *, max_frames, max_units):
    scene = context.scene
    first,last = inclusive_span(raw.get("span"),scene.first,scene.last)
    area = Box.parse(raw.get("area"),scene.extent)
    count = last-first+1
    if count>max_frames or area.area*count>max_units:
        raise StudioError(f"Shorten the frame span or crop the export area. The frame limit is {max_frames}.")
    return first,last,area


def frame_png(context, raw):
    frame = context.scene.frame(raw.get("frame"))
    area = Box.parse(raw.get("area"),context.scene.extent)
    style = choice(raw.get("style"),"background",("alpha","studio"),"alpha")
    result = context.render(frame,area)
    pixels = result.image if style=="alpha" else flattened(result.image,context.backing())
    name = f"{usable_name(context.scene.name)}-{frame:04}.png"
    return pixel_bytes(pixels), "image/png", name


def _frame_payload(context, frame, area, style):
    result = context.render(frame,area)
    image = result.image if style == "alpha" else flattened(result.image,context.backing())
    payload = {"frame":frame,"content_area":area.as_dict(),
               "time_seconds":round((frame-context.scene.first)/context.scene.fps,6),
               "placements":[item.describe() for item in result.placements]}
    return image,payload


def zip_frames(context, raw):
    start, stop, area = _render_span(context,raw,max_frames=64,max_units=30_000_000)
    name = usable_name(context.scene.name)
    background = choice(raw.get("style"),"background",("alpha","studio"),"alpha")
    base_name = f"{name}-{start:04}-{stop:04}"
    folder = BytesIO()
    details = {
        "name":context.scene.name,
        "shot_id":context.shot.id,
        "source_revision":context.shot.revision,
        "frame_rate":context.scene.fps,
        "canvas":[context.scene.width,context.scene.height],
        "export_area":area.as_dict(),
        "working_profile":"sRGB",
        "alpha_mode":background,
        "frames":[],
    }
    with ZipFile(folder,"w",compression=ZIP_DEFLATED,compresslevel=5) as output:
        for frame in range(start,stop+1):
            image,info = _frame_payload(context,frame,area,background)
            file = f"frames/{name}-{frame:05}.png"
            output.writestr(file,pixel_bytes(image))
            details["frames"].append({**info,"file":file})
        output.writestr("frame-index.json",json.dumps(details,indent=2,ensure_ascii=False).encode("utf-8"))
    return folder.getvalue(),"application/zip",base_name+".zip"


def _frame_duration(fps, count):
    parts = [round((i+1)*1000/fps)-round(i*1000/fps) for i in range(count)]
    return [max(20,10*round(value/10)) for value in parts]


_TIMING_KEYS = (
    "timing", "hold_plan", "plan", "durations", "durations_ms", "durations_cs",
    "frame_durations", "frame_durations_ms", "cs_durations", "holds_timing",
    "inspect_frames", "marked_frames", "mark_frames", "check_frames",
    "inspection_frames", "protect_frames", "review_frames", "stop_frames",
    "hold_frames", "frame_holds", "step_frames", "freeze_frames", "keep_frames",
    "preserve_frames", "stops", "marks",
    "locked_frames", "locks", "pinned_frames", "fixed_frames", "fixed_durations",
    "beats", "beat_points", "cues", "total_seconds", "total_cs", "total_ms",
    "total_duration_seconds", "minimum_seconds", "minimum_cs", "min_hold_seconds",
    "inspect_seconds", "inspection_hold_seconds", "use_hold_plan", "timed",
    "keep_duplicates", "preserve_duplicates", "retain_duplicates", "no_merge",
    "all_frames", "separate_identical", "frame_by_frame",
)


def _has_timing_request(raw):
    if not isinstance(raw, dict):
        return False
    if raw.get("timing") or raw.get("hold_plan") or raw.get("plan"):
        return True
    return any(raw.get(key) not in (None, "", [], {}) for key in _TIMING_KEYS)


def _plan_payload(raw):
    """A selected planner result may be nested under plan/hold_plan/timing."""
    for key in ("hold_plan", "plan"):
        payload = raw.get(key)
        if isinstance(payload, dict):
            return payload
    return None


def _timed_durations(context, raw, frames, default_ms):
    """Resolve the centisecond schedule for a timing-aware GIF export."""
    payload = _plan_payload(raw)
    merged = dict(raw)
    if payload is not None:
        # A planner result carries selected durations_ms / gif report.
        if payload.get("durations_ms") is not None and merged.get("durations_ms") is None \
                and merged.get("durations") is None:
            merged["durations_ms"] = payload["durations_ms"]
        gif = payload.get("gif") if isinstance(payload.get("gif"), dict) else None
        if gif and gif.get("durations_cs") and merged.get("durations_cs") is None \
                and merged.get("durations_ms") is None and merged.get("durations") is None:
            merged["durations_cs"] = gif["durations_cs"]
        for key in ("beats", "total_seconds", "total_ms", "total_cs",
                    "total_tolerance_seconds", "total_tolerance_cs",
                    "beat_tolerance_seconds", "beat_tolerance_cs",
                    "minimum_seconds", "minimum_cs", "locked_frames",
                    "inspect_frames", "inspect_seconds"):
            if payload.get(key) is not None and merged.get(key) is None:
                merged[key] = payload[key]
        # Planner responses nest the request under "request" sometimes.
        if isinstance(payload.get("request"), dict):
            for key, value in payload["request"].items():
                merged.setdefault(key, value)
    if isinstance(raw.get("timing"), dict):
        for key, value in raw["timing"].items():
            merged.setdefault(key, value)

    # use_hold_plan with a selected plan stored server-side is not needed:
    # the client echoes the durations.  Default to fps durations otherwise.
    report = schedule_from_raw(
        merged, frames, fps=context.scene.fps, default_durations_ms=list(default_ms))
    if not report.get("feasible"):
        blocked = report.get("blocked") or {}
        raise StudioError(blocked.get("message") or "The GIF timing constraints cannot be satisfied.")
    return report


def motion_gif(context, raw):
    start,stop,area = _render_span(context,raw,max_frames=48,max_units=17_000_000)
    maximum = whole(raw.get("width"),"animation preview width",96,900,640)
    loop = whole(raw.get("loop"),"repeat count",0,20,0)
    frame_numbers = list(range(start, stop+1))
    thumbnails = []
    for frame in frame_numbers:
        image = context.contact_preview(frame, maximum, maximum, area)
        thumbnails.append(image.quantize(colors=224,method=Image.Quantize.MEDIANCUT,dither=Image.Dither.FLOYDSTEINBERG))

    default_ms = _frame_duration(context.scene.fps, len(thumbnails))
    name=f"{usable_name(context.scene.name)}-{start:04}-{stop:04}.gif"

    if not _has_timing_request(raw):
        # Original frame-rate behaviour, including Pillow's merge of fully
        # identical consecutive frames, stays untouched.
        stream = BytesIO()
        cursor = thumbnails[0]
        cursor.save(stream,"GIF",save_all=True,append_images=thumbnails[1:],
                    duration=default_ms,loop=loop,disposal=2)
        return stream.getvalue(),"image/gif",name

    report = _timed_durations(context, raw, frame_numbers, default_ms)
    data = write_gif(thumbnails, report["durations_cs"], loop=loop, disposal=2)
    return data,"image/gif",name


def _grouping(context, start, stop, *, only_selected):
    selected=set()
    if only_selected:
        for layer in context.scene.layers:
            if layer.visible:
                selected.update(row.frame for row in layer.keys)
    return [frame for frame in range(start,stop+1) if frame in selected or not only_selected]


def _font(size):
    try:
        return ImageFont.truetype("DejaVuSans.ttf",size)
    except OSError:
        return ImageFont.load_default(size=size)


def _label(draw, where, value, font, *, color, width):
    if draw.textlength(value,font=font) <= width:
        draw.text(where,value,font=font,fill=color)
        return
    end = "…"
    last = len(value)
    while last>0 and draw.textlength(value[:last]+end,font=font)>width:
        last -= 1
    draw.text(where,value[:last]+end,font=font,fill=color)


def _grid_texture(width,height):
    image=Image.new("RGB",(width,height),(19,34,36))
    draw=ImageDraw.Draw(image)
    for x in range(8,width,20):
        for y in range(8,height,20):
            draw.point((x,y),fill=(31,48,49))
    return image


def _contact_page(context, frame_indices, area, cols, tile_width, *, captions, index, total, board):
    gap=16
    border=22
    header=88
    rows=math.ceil(len(frame_indices)/cols)
    img_height=round(tile_width*area.height/area.width)
    img_height=max(45,min(img_height,tile_width*2))
    caption_height=50 if captions else 24
    tile_height=img_height+caption_height
    width=cols*tile_width+(cols-1)*gap+border*2
    height=rows*tile_height+max(0,rows-1)*gap+header+border+27
    if width*height>19_000_000:
        raise StudioError("Reduce the panel width or number of rows")
    page=_grid_texture(width,height)
    draw=ImageDraw.Draw(page)
    medium = _font(17)
    small = _font(12)
    tiny = _font(10)
    title_font = _font(25)
    draw.rectangle((border,header-11,width-border,header-10),fill=(143,175,157))
    _label(draw,(border,17),context.scene.name,title_font,color=(239,231,204),width=max(32,width-2*border))
    particulars=f"Frames {frame_indices[0]}–{frame_indices[-1]}   ·   {context.scene.fps:g} fps   ·   Stage review"
    _label(draw,(border,54),particulars,small,color=(192,215,194),width=width-2*border)
    color = {"ready":(117,223,169),"shoot":(247,152,141),"review":(239,196,116)}
    for i,frame in enumerate(frame_indices):
        y = header+(i//cols)*(tile_height+gap)
        x = border+(i%cols)*(tile_width+gap)
        draw.rectangle((x,y,x+tile_width-1,y+tile_height-1),fill=(27,47,49))
        cell=context.contact_preview(frame,tile_width,img_height,area)
        page.paste(cell,(x+(tile_width-cell.width)//2,y+(img_height-cell.height)//2))
        draw.text((x+6,y+img_height+3),f"{frame:04}",font=medium,fill=(243,231,208))
        action=board.get(frame,"ready")
        if captions:
            checkpoint=f"{(frame-context.scene.first)/context.scene.fps:.2f}s   ·   {action}"
            _label(draw,(x+6,y+img_height+27),checkpoint,small,color=color[action],width=tile_width-10)
        draw.line([(x,y+tile_height-1),(x+tile_width-1,y+tile_height-1)],fill=(62,88,84))
    _label(draw,(border,height-27),f"Page {index} of {total}   ·   Revision {context.shot.revision}",
           tiny,color=(145,184,171),width=width-2*border)
    return page


def contact_sheet(context, raw):
    start,stop,area=_render_span(context,raw,max_frames=90,max_units=35_000_000)
    columns=whole(raw.get("columns"),"columns",1,8,4)
    tile_width=whole(raw.get("width"),"panel width",90,460,270)
    group=whole(raw.get("rows_per_page"),"rows per page",1,8,4)
    key_only=raw.get("key_only") is True
    if area.width/area.height<.2 or area.width/area.height>8:
        raise StudioError("Use a less extreme image window for the contact sheet")
    frames=_grouping(context,start,stop,only_selected=key_only)
    if not frames:
        raise StudioError("There are no visible keyframes in that range")
    kind=choice(raw.get("style"),"contact sheet format",("png","pdf"),"pdf")
    limit=columns*group
    if kind=="png" and len(frames)>limit:
        raise StudioError("Choose PDF for several pages or use fewer frames for one PNG")
    board_rows=retake_board(context,{"span":[start,stop]})["frames"]
    statuses={row["frame"]:row["action"] for row in board_rows}
    count=math.ceil(len(frames)/limit)
    pages=[]
    for at in range(0,len(frames),limit):
        page=_contact_page(context,frames[at:at+limit],area,columns,tile_width,
                           captions=raw.get("captions",True) is True,
                           index=at//limit+1,total=count,board=statuses)
        pages.append(page)
    out=BytesIO()
    if kind=="png":
        pages[0].save(out,"PNG")
    else:
        pages[0].save(out,"PDF",save_all=True,append_images=pages[1:],resolution=110.,
                      title=context.scene.name,creator="StageSplice")
    return out.getvalue(),f"{'image' if kind=='png' else 'application'}/{kind}",usable_name(context.scene.name)+f"-contact.{kind}"


def source_bundle(context, raw):
    version=int(raw.get("format_version",1))
    if version != 1:
        raise StudioError("The source package format version is 1")
    scene=context.scene
    files=BytesIO()
    record={
        "format":"stagesplice-source-bundle/v1",
        "shot_id":context.shot.id,
        "source_revision":context.shot.revision,
        "scene":scene.to_dict(),
        "sources":[],
    }
    suffixes={"JPEG":".jpg","TIFF":".tif","PNG":".png","WEBP":".webp"}
    total=0
    used=scene.asset_ids()
    if raw.get("all_sources") is True:
        used=set(context.available)
    # Include parent captures of selected working copies.
    active=set(used)
    for current in list(used):
        asset=context.available.get(current)
        while asset is not None and asset.parent is not None:
            active.add(asset.parent)
            asset=context.available.get(asset.parent)
    slates,missing=select_slates(context,active)
    record.update(takes=slates,omitted_slate_ranges=missing)
    for key in active:
        total+=context.available[key].original_bytes
    if total>140*1024*1024:
        raise StudioError("Select a smaller project to keep the source bundle within 140 MiB")
    with ZipFile(files,"w",compression=ZIP_DEFLATED,compresslevel=4) as out:
        for key in sorted(active):
            asset=context.available[key]
            original=context.studio.original(asset)
            stem=usable_name(posixpath.splitext(asset.name)[0])
            relative=f"sources/{asset.key}/{stem}{suffixes[asset.source_format]}"
            out.write(original,relative)
            record["sources"].append({**asset.as_dict(),"path":relative})
        out.writestr("stagesplice.json",json.dumps(record,indent=2,ensure_ascii=False))
    return files.getvalue(),"application/zip",usable_name(scene.name)+"-source.zip"


def retake_csv(context, raw):
    result=retake_board(context,raw)
    return write_board_csv(result),"text/csv",usable_name(context.scene.name)+"-retakes.csv"


def cue_csv(context, raw):
    scene=context.scene
    start,stop=inclusive_span(raw.get("span"),scene.first,scene.last)
    buffer=StringIO(newline="")
    writer=csv.writer(buffer)
    writer.writerow(["Frame","Offset seconds","Layer","Asset","Origin frame","Type","X","Y","Angle","Scale","Alpha","Mirror"])
    for frame in range(start,stop+1):
        row=context.frame_metadata(frame)
        if not row["visible"]:
            writer.writerow([frame,row["time_seconds"]])
        for layer in row["visible"]:
            pose=layer["pose"]
            writer.writerow([frame,row["time_seconds"],layer["name"],layer["source"],layer["source_frame"],
                             layer["inbetween"],pose["x"],pose["y"],pose["angle"],
                             pose["scale"],pose["opacity"],pose["flip"]])
    return buffer.getvalue().encode("utf-8-sig"),"text/csv",usable_name(scene.name)+"-layers.csv"


DOWNLOADS = {
    "frame":frame_png,
    "frames":zip_frames,
    "animation":motion_gif,
    "contact":contact_sheet,
    "source":source_bundle,
    "retake-csv":retake_csv,
    "cue-csv":cue_csv,
    "print-proof":print_download,
    "slate-proof":slate_contact_pdf,
}
