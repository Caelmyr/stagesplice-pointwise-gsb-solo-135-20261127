from __future__ import annotations

from collections import Counter
from datetime import datetime
from io import BytesIO
import math

import numpy as np
from PIL import Image, ImageDraw

from .evidence import count_mask, rational
from .model import Box, StudioError, choice, whole
from .pixels import checker, flattened, safe_percentile, solid_mask
from .takes import take_entries


def _crop(context, asset, area):
    source=context.source(asset)
    cropped=np.zeros((*area.shape,4),np.uint8)
    bounds=area.intersect(Box.extent(asset.width,asset.height))
    if bounds.area:
        target=Box(bounds.x0-area.x0,bounds.y0-area.y0,bounds.x1-area.x0,bounds.y1-area.y0)
        cropped[target.slices]=source[bounds.slices]
    return cropped


def archive_crop(context, raw):
    slate=take_entries(context,raw.get("take"))
    at=whole(raw.get("original_frame"),"original frame",1,100_000)
    row=next((entry for entry in slate["frames"] if entry["original_frame"]==at),None)
    if row is None:
        raise StudioError("This slate has no original at that frame number")
    original=context.asset(row["asset"])
    box=Box.parse(raw.get("area"),Box.extent(original.width,original.height))
    keep=whole(raw.get("clip_level"),"white level",170,255,248)
    image=_crop(context,original,box)
    mask=solid_mask(image,.85)
    support=image[mask,:3]
    shade=safe_percentile(support.mean(axis=1)) if support.size else [None,None,None]
    counts=(support>=keep).sum(axis=0).tolist()
    return {
        "summary":{"original_frame":at,"source":original.name,"verified":row.get("proof"),"take":slate["name"],
                   "area":box.as_dict(),"known_pixels":len(support),"sRGB_tone_percentiles":shade},
        "rows":[{"channel":key,"highlight_pixels":count} for key,count in zip(("red","green","blue"),counts)],
        "columns":["channel","highlight_pixels"],
        "image":image,
    }


def _capture_selection(context,raw,budget=28):
    slate=take_entries(context,raw.get("take"))
    if not slate["frames"]:
        raise StudioError("The capture slate has no entries")
    smallest=slate["frames"][0]["original_frame"]
    largest=slate["frames"][-1]["original_frame"]
    first=whole(raw.get("first"),"first slate frame",smallest,largest,smallest)
    last=whole(raw.get("last"),"last slate frame",first,largest,largest)
    if last-first+1>budget:
        raise StudioError(f"Select no more than {budget} original frame numbers")
    first_asset=next((context.available.get(row["asset"]) for row in slate["frames"]
                      if row["asset"] in context.available),None)
    if first_asset is None:
        raise StudioError("No source file in this slate is available")
    maximum=Box.extent(first_asset.width,first_asset.height)
    region=Box.parse(raw.get("area"),maximum)
    if region.area*(last-first+1)>16_000_000:
        raise StudioError("Select a smaller frame range or a smaller witness region")
    saved={entry["original_frame"]:entry for entry in slate["frames"]}
    return slate,region,[(key,saved.get(key)) for key in range(first,last+1)]


def _contact_tile(w,h,pixels,area):
    backing=checker(area,scale=14,lights=(55,77))
    resolved=flattened(pixels,backing)
    tile=Image.fromarray(resolved)
    tile.thumbnail((w,h),Image.Resampling.LANCZOS)
    return tile


def _slate_contact_image(context,area,rows,args):
    width=whole(args.get("tile"),"slate tile width",100,320,192)
    columns=whole(args.get("columns"),"tile columns",2,7,4)
    height=max(60,min(240,round(width*area.height/area.width)))
    occupied=height+23
    padding=11
    ylines=math.ceil(len(rows)/columns)
    sheet=Image.new("RGB",(columns*(width+padding)+padding,ylines*(occupied+padding)+padding),(25,37,36))
    pen=ImageDraw.Draw(sheet)
    fields=[]
    for i,(frame,row) in enumerate(rows):
        x=padding+i%columns*(width+padding)
        y=padding+i//columns*(occupied+padding)
        box=(x,y,x+width,y+occupied)
        pen.rectangle(box,fill=(40,54,49),outline=(69,94,81),width=1)
        kind="missing"
        total=0
        sha=None
        if row is not None:
            asset=context.available.get(row["asset"])
            if asset is not None:
                cropped=_crop(context,asset,area)
                tile=_contact_tile(width,height,cropped,area)
                sheet.paste(tile,(x+(width-tile.width)//2,y+(height-tile.height)//2))
                kind="verified" if row.get("proof") else "unverified"
                total=count_mask(solid_mask(cropped,.85))
                sha=asset.sha256
            else:
                kind="lost source"
        text=f"{frame:04}  /  "+kind
        pen.text((x+9,y+height+4),text,fill=(229,220,188) if kind=="verified" else (234,153,145))
        fields.append({"original_frame":frame,"state":kind,"evidence_pixels":total,
                       "verified":bool(row and row.get("proof") and sha),"source_digest":sha})
    return sheet,fields


def slate_contact_crop(context,raw):
    slate,area,rows=_capture_selection(context,raw)
    sheet,checked=_slate_contact_image(context,area,rows,raw)
    tally=Counter(record["state"] for record in checked)
    return {
        "summary":{"slate":slate["name"],"setup":slate["setup"],"checked":len(rows),
                   "counts":dict(tally),"area":area.as_dict()},
        "rows":checked,
        "columns":["original_frame","state","evidence_pixels","verified","source_digest"],
        "image":np.asarray(sheet),
    }


def slate_contact_pdf(context,raw):
    slate,area,rows=_capture_selection(context,raw)
    sheet,checked=_slate_contact_image(context,area,rows,raw)
    out=BytesIO()
    sheet.save(out,"PDF",resolution=112.,title=slate["name"]+" · capture witnesses",creator="StageSplice")
    return out.getvalue(),"application/pdf","slate-witnesses.pdf"


def _content_clock(raw):
    try:
        value=datetime.fromisoformat(raw) if raw is not None else None
    except (TypeError,ValueError):
        return None
    if value is not None and value.tzinfo is None:
        return None
    return value


def slate_summary(context,raw):
    slate,area,observed=_capture_selection(context,raw,50)
    if not observed:
        raise StudioError("Select at least one slate frame")
    visible=[]
    first_stamp=None
    minimum=whole(raw.get("minimum_size"),"minimum covered pixels",1,area.area,10)
    style=choice(raw.get("evidence"),"show evidence",("everything","verified"),"everything")
    pass_count=0
    for frame,current in observed:
        if current is None or (style=="verified" and not current.get("proof")):
            visible.append({"original_frame":frame,"available":False,"moment":None,"support":None,
                            "source":None,"verified":False})
            continue
        asset=context.available.get(current["asset"])
        moment=_content_clock(current.get("time"))
        if first_stamp is None:
            first_stamp=moment
        if asset is None:
            visible.append({"original_frame":frame,"available":False,"moment":None,"support":None,
                            "source":"missing original","verified":False})
            continue
        cut=_crop(context,asset,area)
        coverage=count_mask(solid_mask(cut,.85))
        usable=coverage>=minimum
        pass_count+=int(usable)
        visible.append({"original_frame":frame,"available":usable,
                        "moment":rational((moment-first_stamp).total_seconds()) if moment is not None and first_stamp is not None else None,
                        "support":coverage,"source":asset.name,"verified":current.get("proof") is True})
    return {
        "summary":{"slate":slate["name"],"witness":area.as_dict(),"required_coverage":minimum,
                   "range":[observed[0][0],observed[-1][0]],"above_cutoff":pass_count},
        "rows":visible,
        "columns":["original_frame","available","support","moment","source","verified"],
    }
