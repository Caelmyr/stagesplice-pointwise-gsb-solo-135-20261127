from __future__ import annotations

import math

import numpy as np
from scipy import ndimage

from .evidence import count_mask, rational, region_records
from .model import Box, StudioError, choice, inclusive_span, number, point, whole
from .pixels import (alpha_overlay, encoded_luma, normalized, paint_mask,
                     safe_percentile, solid_mask)


def _source(context, raw):
    asset_id=raw.get("asset")
    if asset_id:
        item=context.asset(asset_id)
        extent=Box.extent(item.width,item.height)
        area=Box.parse(raw.get("area"),extent)
        return item.name,area,context.source(item)[area.slices]
    frame=context.scene.frame(raw.get("frame"))
    area=Box.parse(raw.get("area"),context.scene.extent)
    rendering=context.render(frame,area)
    return f"Frame {frame}",area,rendering.image


def _receivable(array, threshold, radius):
    support=solid_mask(array,threshold)
    if radius > 0:
        return ndimage.binary_erosion(support,iterations=radius,border_value=0)
    return support


def _field(image, floor, radius):
    luma=encoded_luma(image)
    evidence=_receivable(image,floor,max(1,math.ceil(radius*2)))
    edge1=ndimage.gaussian_filter(luma,radius,order=(0,1))
    edge2=ndimage.gaussian_filter(luma,radius,order=(1,0))
    laplace=ndimage.gaussian_laplace(luma,radius)
    clarity=np.hypot(edge1,edge2)
    return evidence,clarity,laplace


def detail_energy(context, raw):
    source,area,image=_source(context,raw)
    floor=number(raw.get("threshold"),"minimum opacity",.05,1,.9)
    radius=number(raw.get("radius"),"detail radius",.65,8,1.2)
    evidence,detail,response=_field(image,floor,radius)
    span=whole(raw.get("tile"),"inspection tile width",12,260,52)
    if area.area>4_000_000:
        raise StudioError("Select a smaller area to inspect fine detail")
    minimum=number(raw.get("minimum_common"),"minimum usable proportion",.04,1,.55)
    values=[]
    marks=np.zeros_like(image)
    samples=detail[evidence]
    active=np.percentile(samples,95) if samples.size else 1.
    for y in range(0,area.height,span):
        for x in range(0,area.width,span):
            y1,x1=min(area.height,y+span),min(area.width,x+span)
            mask=evidence[y:y1,x:x1]
            if mask.mean()<minimum:
                continue
            sample=detail[y:y1,x:x1][mask]
            strength=response[y:y1,x:x1][mask]
            stable=safe_percentile(sample,(50,90,97))
            values.append({"x":x+area.x0,"y":y+area.y0,"pixels":count_mask(mask),
                        "detail_gradient":stable,"edge_response":rational(np.sqrt(np.mean(strength**2)))})
            interesting=mask & (detail[y:y1,x:x1]>=active)
            out=marks[y:y1,x:x1]
            out[interesting]=(237,174,81,195)
    values.sort(key=lambda row:-row["edge_response"])
    return {
        "summary":{"source":source,"area":area.as_dict(),"valid_pixels":count_mask(evidence),
                   "supported_tiles":len(values),"detail_percentiles":safe_percentile(samples),
                   "radius":radius},
        "rows":values[:120],
        "columns":["x","y","pixels","detail_gradient","edge_response"],
        "image":alpha_overlay(image,marks),
    }


def by_focus(context, raw):
    scene=context.scene
    start,end=inclusive_span(raw.get("span"),scene.first,scene.last)
    extent=scene.extent
    roi=Box.parse(raw.get("area"),extent)
    floor=number(raw.get("threshold"),"opacity floor",.05,1,.9)
    radius=number(raw.get("radius"),"focus inspection scale",.65,6,1.)
    if roi.area*(end-start+1)>16_000_000:
        raise StudioError("Shorten the focus range or crop the test area")
    evidence=np.ones(roi.shape,dtype=bool)
    fields=[]
    for frame in range(start,end+1):
        product=context.render(frame,roi)
        supported, detail, response=_field(product.image,floor,radius)
        evidence &= supported
        fields.append((frame,supported,response))
    minimum=whole(raw.get("minimum_size"),"minimum common pixels",4,roi.area,30)
    if count_mask(evidence)<minimum:
        raise StudioError("There is no sufficiently large common reference patch across the range")
    results=[]
    for frame,supported,response in fields:
        values=response[evidence]
        strength=rational(np.sqrt(np.mean(values**2)),7)
        results.append({"frame":frame,"valid_common":len(values),"valid_this_frame":count_mask(supported),
                        "focus_response":strength,"p95_detail":rational(np.percentile(np.abs(values),95),7)})
    ranked=sorted(results,key=lambda row:(-row["focus_response"],row["frame"]))
    for rank,item in enumerate(ranked,1):
        item["rank"]=rank
    return {
        "summary":{"first":start,"last":end,"selected":ranked[0]["frame"],
                   "common_pixels":count_mask(evidence),"area":roi.as_dict()},
        "rows":results,
        "columns":["frame","rank","valid_common","valid_this_frame","focus_response","p95_detail"],
        "image":alpha_overlay(context.render(ranked[0]["frame"],roi).image,
                              paint_mask(evidence,(90,212,157),63)),
    }


def _step_width(pixels, support, start, end, alpha_floor):
    distance=math.dist(start,end)
    count=math.ceil(distance)*2+1
    if count<13:
        raise StudioError("Draw at least a six-pixel line through the edge")
    xs,ys=np.linspace(start,end,count).T
    coords=np.stack((ys,xs))
    alpha=ndimage.map_coordinates(support,coords,order=1,mode="constant",cval=0)
    luma=ndimage.map_coordinates(pixels,coords,order=1,mode="constant",cval=0)
    evidence=alpha>=alpha_floor
    values=luma[evidence]
    if len(values)<8:
        raise StudioError("The profile line needs more valid support")
    low,high=np.percentile(values,[12,88])
    contrast=rational(high-low,6)
    norm=(luma-low)/max(1e-5,contrast)
    if contrast < .025:
        return [(i,d,read) for i,(d,read) in enumerate(zip(evidence,luma))],None,contrast
    changes=np.diff(norm)
    supported=evidence[:-1]&evidence[1:]
    changes[~supported]=0
    focus=int(np.argmax(np.abs(changes)))
    x=max(0,focus)
    y=min(count-1,focus+1)
    up=changes[focus]>=0
    profile=norm if up else 1-norm
    while x>0 and evidence[x-1] and profile[x]>.1:
        x-=1
    while y<count-1 and evidence[y+1] and profile[y]<.9:
        y+=1
    calculated=rational((y-x)*distance/(count-1)) if profile[x]<=.1 and profile[y]>=.9 else None
    return [(i,d,read) for i,(d,read) in enumerate(zip(evidence,luma))],calculated,contrast


def edge_focus(context, raw):
    source,area,image=_source(context,raw)
    a=point(raw.get("start"),"ruler start",extent=area)
    b=point(raw.get("end"),"ruler end",extent=area)
    floor=number(raw.get("threshold"),"minimum alpha",.05,1,.8)
    projection=lambda p:(p[0]-area.x0,p[1]-area.y0)
    luma=encoded_luma(image)
    alpha=normalized(image[...,3])
    samples,width,contrast=_step_width(luma,alpha,projection(a),projection(b),floor)
    rows=[]
    stride=max(1,math.ceil(len(samples)/140))
    d=math.dist(a,b)
    for i,support,value in samples[::stride]:
        position=i/(len(samples)-1)
        px=a[0]+position*(b[0]-a[0])
        py=a[1]+position*(b[1]-a[1])
        rows.append({"length":rational(d*position),"point":[rational(px),rational(py)],
                     "supported":bool(support),"encoded_luma":rational(value) if support else None})
    sample_count=sum(bool(support) for _,support,_ in samples)
    return {
        "summary":{"source":source,"edge_transition_px":width,"contrast":contrast,
                   "usable_samples":sample_count,"all_samples":len(samples),"start":list(a),"end":list(b)},
        "rows":rows,
        "columns":["length","point","supported","encoded_luma"],
    }


def clipping_hotspots(context, raw):
    source,area,image=_source(context,raw)
    floor=number(raw.get("threshold"),"minimum opacity",.05,1,.9)
    level=whole(raw.get("clip_level"),"channel highlight cutoff",210,255,249)
    minimum=whole(raw.get("minimum_size"),"minimum patch pixels",1,area.area,8)
    source_mask=solid_mask(image,floor)
    rgb=image[...,:3]
    hot=source_mask & (rgb>=level).any(axis=-1)
    count=(rgb>=level).sum(axis=-1)
    labelmap,regions,seen=region_records(hot,area,minimum)
    overlay=paint_mask(hot,(244,170,68),208)
    overlay[(count>=2)&hot]=(243,104,139,225)
    rows=[]
    for label,pixels,box in regions:
        region=labelmap==label
        each=(rgb[region]>=level).sum(axis=0)
        rows.append({"area":box.as_dict(),"pixels":pixels,"red":int(each[0]),
                     "green":int(each[1]),"blue":int(each[2]),"multiple":count_mask(region&(count>=2))})
    return {
        "summary":{"source":source,"level":level,"measured_pixels":count_mask(source_mask),
                   "affected_pixels":count_mask(hot),"patches_seen":seen,"listed_patches":len(regions)},
        "rows":rows,
        "columns":["area","pixels","red","green","blue","multiple"],
        "image":alpha_overlay(image,overlay),
    }


def _qualified_patch(luma, alpha, box, minimum):
    sample=(alpha[box.slices]>=.92)
    if count_mask(sample)<minimum:
        return None
    source=luma[box.slices]
    smooth=ndimage.median_filter(source,size=3)
    residual=(source-smooth)[sample]
    strand=np.abs(ndimage.sobel(smooth,axis=0)) + np.abs(ndimage.sobel(smooth,axis=1))
    values=source[sample]
    return {
        "pixel_count":count_mask(sample),
        "median_luma":rational(np.median(values)),
        "absolute_luma_noise":rational(np.median(np.abs(residual-np.median(residual)))*1.4826,6),
        "patch_detail":rational(np.percentile(strand[sample],90),6),
        "range":safe_percentile(values,(10,90)),
    }


def grain_noise(context, raw):
    source,area,image=_source(context,raw)
    side=whole(raw.get("tile"),"grain tile size",12,160,42)
    minimum=whole(raw.get("minimum_size"),"minimum valid pixels",4,min(area.area,side**2),80)
    luma=encoded_luma(image)
    alpha=normalized(image[...,3])
    rows=[]
    boxes=[]
    for y in range(0,area.height,side):
        for x in range(0,area.width,side):
            tile=Box(x,y,min(x+side,area.width),min(y+side,area.height))
            estimates=_qualified_patch(luma,alpha,tile,minimum)
            if estimates is not None:
                rect=Box(tile.x0+area.x0,tile.y0+area.y0,tile.x1+area.x0,tile.y1+area.y0)
                rows.append({"patch":rect.as_dict(),**estimates})
                boxes.append(tile)
    if not rows:
        raise StudioError("A noise sample needs enough nearly opaque pixels")
    colors=np.zeros_like(image)
    detail_limit=number(raw.get("detail_limit"),"maximum patch edge detail",.005,2,.14)
    considered=[]
    for row,box in zip(rows,boxes):
        use=row["patch_detail"]<=detail_limit
        row["state"]="flat enough" if use else "strong texture"
        if use:
            considered.append(row["absolute_luma_noise"])
        t=colors[box.slices]
        t[(alpha[box.slices]>=.92)]=(80,195,158,74) if use else (230,156,78,95)
    return {
        "summary":{"source":source,"area":area.as_dict(),"actual_patches":len(rows),
                   "flat_patches":len(considered),"med_noise":rational(np.median(considered),6) if considered else None},
        "rows":rows[:120],
        "columns":["patch","state","pixel_count","median_luma","absolute_luma_noise","patch_detail"],
        "image":alpha_overlay(image,colors),
    }
