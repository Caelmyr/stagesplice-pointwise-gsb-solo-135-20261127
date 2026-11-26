from __future__ import annotations

import math

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage

from .evidence import count_mask, rational, region_records
from .model import Box, StudioError, channels, choice, document, list_value, number, point, whole
from .pixels import (alpha_overlay, confine, encoded_luma, flattened, merge_rgba,
                     paint_mask, rgba_linear, solid_mask, support_bounds)


def _input(context, raw):
    asset=context.asset(raw.get("asset"))
    extent=Box.extent(asset.width,asset.height)
    rect=Box.parse(raw.get("area"),extent)
    return asset,rect,context.source(asset)[rect.slices]


def reshape_cutout(context,raw,*,export=False):
    asset,rect,image=_input(context,raw)
    turns=whole(raw.get("turns"),"clockwise quarter turns",0,3,0)
    mirror=raw.get("mirror") is True
    pad=whole(raw.get("padding"),"transparent padding",0,320,0)
    filter_key=choice(raw.get("kernel"),"resize filter",("nearest","lanczos"),"lanczos")
    order=Image.Resampling.NEAREST if filter_key=="nearest" else Image.Resampling.LANCZOS
    working=Image.fromarray(image)
    if turns:
        methods=(None,Image.Transpose.ROTATE_270,Image.Transpose.ROTATE_180,Image.Transpose.ROTATE_90)
        working=working.transpose(methods[turns])
    if mirror:
        working=working.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    target_width=whole(raw.get("target_width"),"target width",1,2800,min(2800,working.width))
    new_height=max(1,round(working.height*target_width/working.width))
    if new_height>2800 or (target_width+pad*2)*(new_height+pad*2)>8_000_000:
        raise StudioError("Choose a smaller output preserving the existing aspect")
    if target_width!=working.width:
        working=working.resize((target_width,new_height),order)
    if pad:
        expanded=Image.new("RGBA",(working.width+2*pad,working.height+2*pad),(0,0,0,0))
        expanded.paste(working,(pad,pad))
        working=expanded
    pixels=np.asarray(working)
    supported=solid_mask(pixels,.5)
    bounds=support_bounds(supported)
    result={
        "asset":asset.name,"area":rect.as_dict(),"old_dimensions":[rect.width,rect.height],
        "output_dimensions":[working.width,working.height],"quarter_turns":turns,"padding":pad,
        "solid_bounds":bounds.as_dict() if bounds else None,
    }
    if export:
        return asset,pixels,result
    return {
        "summary":result,
        "rows":[{"state":"Solid at 50% alpha","pixels":count_mask(supported)},
                {"state":"Mid alpha","pixels":count_mask((pixels[...,3]>0)&~supported)},
                {"state":"Transparent","pixels":count_mask(pixels[...,3]==0)}],
        "columns":["state","pixels"],"image":pixels,
    }


def _disk_ink(extent, origin, radius, interpolate):
    yy,xx=np.indices(extent.shape,dtype=np.float32)
    offset=np.hypot(xx+extent.x0-origin[0],yy+extent.y0-origin[1])
    if interpolate:
        return np.clip(radius+.5-offset,0,1)
    return (offset<=radius).astype(np.float32)


def mask_circles(context, raw, *, export=False):
    asset,area,source=_input(context,raw)
    original=context.source(asset)
    entries=list_value(raw.get("circles",[]),"mask circles",15,1)
    blend=np.zeros(area.shape,dtype=np.float32)
    circles=[]
    for entry in entries:
        raw_circle=document(entry,"circle")
        center=point(raw_circle.get("point"),"mask center",extent=area)
        radius=number(raw_circle.get("radius"),"mask radius",.2,3000)
        circles.append((center,radius))
        local=_disk_ink(area,center,radius,raw.get("smooth",True) is True)
        blend=np.maximum(blend,local)
    mode=choice(raw.get("coverage"),"selection",("keep","erase"),"erase")
    color,alpha=rgba_linear(source)
    coverage=blend if mode=="keep" else 1-blend
    pixels=merge_rgba(color,alpha*coverage)
    removed=alpha*(1-coverage)
    stats={"source":asset.name,"coverage":mode,"circle_count":len(circles),
           "changed_support":count_mask(removed>.005),"alpha_removed":rational(removed.sum()),
           "area":area.as_dict()}
    if export:
        if area==Box.extent(asset.width,asset.height):
            return asset,pixels,stats
        complete=original.copy()
        complete[area.slices]=pixels
        return asset,complete,stats
    rows=[{"center":[rational(x) for x in center],"radius":rational(radius)} for center,radius in circles]
    return {"summary":stats,"rows":rows,"columns":["center","radius"],"image":pixels}


def _color_tile(image, alpha_floor):
    valid=solid_mask(image,alpha_floor)
    available=image[valid,:3]
    if not len(available):
        return valid,np.zeros(3),np.zeros(3)
    balance=np.median(available,axis=0)
    return valid,balance,np.std(available,axis=0)


def material_cards(context, raw):
    asset,area,image=_input(context,raw)
    tile=whole(raw.get("tile"),"sampling patch size",12,200,37)
    limit=number(raw.get("threshold"),"minimum source opacity",.01,.99,.84)
    required=number(raw.get("minimum_common"),"minimum supported share",.05,1,.55)
    total=area.area
    guides=np.zeros_like(image)
    cards=[]
    for y in range(0,area.height,tile):
        for x in range(0,area.width,tile):
            local=image[y:y+tile,x:x+tile]
            if not local.size:
                continue
            visible,center,deviation=_color_tile(local,limit)
            if visible.mean() < required:
                continue
            paint=guides[y:y+tile,x:x+tile]
            paint[visible,:3]=np.rint(center).astype(np.uint8)
            paint[visible,3]=227
            cards.append({"position":[x+area.x0,y+area.y0],
                          "pixels":count_mask(visible),
                          "color":"#"+"".join(f"{int(round(val)):02x}" for val in center),
                          "rgb_spread":np.round(deviation,3).tolist()})
    cards.sort(key=lambda item:-item["pixels"])
    return {
        "summary":{"asset":asset.name,"area":area.as_dict(),"usable_cards":len(cards),
                   "analyzed_pixels":total,"sample_tile_size":tile},
        "rows":cards[:160],
        "columns":["position","pixels","color","rgb_spread"],
        "image":alpha_overlay(image,guides),
    }


def _edge_confirm(support, neighborhood):
    if neighborhood==1:
        return support & ~ndimage.binary_erosion(support)
    dilated=ndimage.binary_dilation(support,iterations=neighborhood)
    eroded=ndimage.binary_erosion(support,iterations=neighborhood)
    return dilated&~eroded


def _matte_alignment(a,b,dx,dy,width,height):
    raw=np.zeros((height,width,4),dtype=np.uint8)
    src_h,src_w=b.shape[:2]
    target=Box(dx,dy,dx+src_w,dy+src_h).intersect(Box.extent(width,height))
    sx0,sy0=target.x0-dx,target.y0-dy
    sx1,sy1=sx0+target.width,sy0+target.height
    if target.area:
        raw[target.slices]=b[sy0:sy1,sx0:sx1]
    return raw


def _is_representative_plan(raw):
    """The multi-crop representative workflow opts in explicitly."""
    for key in ("copies", "crops", "sources", "assets", "images", "crop_sources",
                "image_sources", "other_assets", "candidate_assets", "entries",
                "regions", "original_regions"):
        value = raw.get(key)
        if isinstance(value, list) and value:
            return True
    if raw.get("plan") in ("fewest", "color", "minimum", "best_color", "sets"):
        return True
    if raw.get("representatives") not in (None, "", []):
        return True
    return bool(raw.get("multi") is True or raw.get("select_representatives") is True)


def stencil_difference(context,raw):
    if _is_representative_plan(raw):
        from .representatives import plan_representatives
        return plan_representatives(context, raw)
    first,area,image=_input(context,raw)
    second=context.asset(raw.get("other_asset"))
    shape=context.source(second)
    horizontal=whole(raw.get("dx"),"horizontal offset",-4096,4096,0)
    vertical=whole(raw.get("dy"),"vertical offset",-4096,4096,0)
    shifted=_matte_alignment(image,shape,horizontal-area.x0,vertical-area.y0,area.width,area.height)
    limit=number(raw.get("threshold"),"source opacity floor",.01,.99,.5)
    a=solid_mask(image,limit)
    b=solid_mask(shifted,limit)
    union=a|b
    overlap=a&b
    unique_a=a&~b
    unique_b=b&~a
    spread=whole(raw.get("radius"),"edge confirmation radius",1,8,2)
    near=_edge_confirm(a,spread)|_edge_confirm(b,spread)
    diffs=(a^b)&near
    paint=paint_mask(overlap,(95,197,169),130)
    paint[unique_a]=(235,104,144,210)
    paint[unique_b]=(106,151,240,210)
    groups=[("shared",overlap),("original only",unique_a),("comparison only",unique_b),("near-edge difference",diffs)]
    distances=(np.quantile(ndimage.distance_transform_edt(~b)[unique_a],[.5,.9]).tolist()
               if unique_a.any() and b.any() else [None,None])
    return {
        "summary":{"first":first.name,"second":second.name,"area":area.as_dict(),
                   "alignment":[horizontal,vertical],"agreement":rational(count_mask(overlap)/count_mask(union)) if union.any() else None,
                   "distance_to_comparison":[rational(value) if value is not None else None for value in distances]},
        "rows":[{"coverage":key,"pixels":count_mask(mask)} for key,mask in groups],
        "columns":["coverage","pixels"],"image":alpha_overlay(image,paint),
    }


def _add_panel(canvas, sheet, image, slot, width, height, padding):
    frame=Image.fromarray(image)
    frame.thumbnail((width,height),Image.Resampling.LANCZOS)
    col,row=slot
    x=padding+col*(width+padding)
    y=padding+row*(height+padding)
    left=x+(width-frame.width)//2
    top=y+(height-frame.height)//2
    canvas.paste((47,67,58),(x-1,y-1,x+width+1,y+height+1))
    canvas.paste(frame,(left,top),frame.getchannel("A"))
    sheet.rectangle((x-1,y-1,x+width,y+height),outline=(101,124,109))
    return (x,y)


def palette_contact(context,raw):
    primary=context.asset(raw.get("asset"))
    secondary=context.asset(raw.get("other_asset"))
    opaque=number(raw.get("threshold"),"opacity floor",.05,1,.8)
    images=[context.source(primary),context.source(secondary)]
    colors=[(31,45,35),(223,214,184)]
    width=whole(raw.get("target_width"),"panel size",96,460,260)
    height=round(width*.77)
    padding=13
    sheet=Image.new("RGB",(width*2+padding*3,height*2+padding*3),(26,43,38))
    stamps=ImageDraw.Draw(sheet)
    rows=[]
    for i,current in enumerate(images):
        active=solid_mask(current,opaque)
        for j,base in enumerate(colors):
            output=flattened(current,base)
            rgba=np.empty((*output.shape[:2],4),np.uint8)
            rgba[...,:3]=output
            rgba[...,3]=255
            _add_panel(sheet,stamps,rgba,(j,i),width,height,padding)
            row={"source":[primary.name,secondary.name][i],"backing":"dark" if not j else "paper",
                 "solid_pixels":count_mask(active)}
            if active.any():
                row["visible_rgb"]=np.median(output[active],axis=0).round(1).tolist()
            rows.append(row)
    return {"summary":{"sources":[primary.name,secondary.name],"columns":["dark","paper"]},
            "rows":rows,"columns":["source","backing","solid_pixels","visible_rgb"],"image":np.asarray(sheet)}
