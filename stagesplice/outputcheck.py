from __future__ import annotations

from collections import defaultdict
import math

import numpy as np
from PIL import Image
from scipy import ndimage

from .evidence import count_mask, rational
from .model import Box, StudioError, channels, inclusive_span, number, whole
from .pixels import alpha_overlay, checker, flattened, paint_mask, rgb_luma, rgba_linear, safe_percentile


def _stage(context,raw):
    scene=context.scene
    frame=scene.frame(raw.get("frame"))
    area=Box.parse(raw.get("area"),scene.extent)
    return frame,area,context.render(frame,area)


def appearance_comparison(context,raw):
    frame,area,comp=_stage(context,raw)
    first=channels(raw.get("dark","#242928"))
    second=channels(raw.get("light","#ebecdd"))
    limits=number(raw.get("threshold"),"visibility tolerance",.001,1,.08)
    focus=number(raw.get("keep"),"solid alpha",.05,.999,.88)
    left=flattened(comp.image,first)
    right=flattened(comp.image,second)
    difference=np.linalg.norm((left.astype(np.float32)-right.astype(np.float32))/255,axis=-1)/math.sqrt(3)
    partly=(comp.final_alpha>0)&(comp.final_alpha<focus)
    affected=partly&(difference>=limits)
    height,width=area.shape
    paired=np.empty((height,width,3),np.uint8)
    split=width//2
    paired[:,:split],paired[:,split:]=left[:,:split],right[:,split:]
    preview=Image.fromarray(paired)
    values=comp.final_alpha
    count=count_mask(values>0)
    detailed={
        "fully_transparent":area.area-count,
        "edge_alpha":count_mask(partly),
        "sensitive_edge":count_mask(affected),
        "solid_or_above":count_mask(values>=focus),
    }
    return {
        "summary":{"frame":frame,"area":area.as_dict(),"backing_first":first,"backing_second":second,
                   "alpha_weighted_pixels":rational(values.sum()),
                   "edge_delta_percentiles":safe_percentile(difference[partly])},
        "rows":[{"type":key,"pixels":value} for key,value in detailed.items()],
        "columns":["type","pixels"],
        "image":np.asarray(preview),
    }


def _even_size(width,height,limit):
    ratio=min(1, limit/max(width,height))
    return max(2,int(width*ratio)//2*2),max(2,int(height*ratio)//2*2)


def print_resample(context,raw):
    frame,area,comp=_stage(context,raw)
    cap=whole(raw.get("limit"),"maximum output side",32,1600,380)
    threshold=number(raw.get("threshold"),"alpha opacity cutoff",.05,.99,.55)
    width,height=_even_size(area.width,area.height,cap)
    first=Image.fromarray(comp.image)
    selected=(
        ("nearest",Image.Resampling.NEAREST),
        ("box",Image.Resampling.BOX),
        ("lanczos",Image.Resampling.LANCZOS),
    )
    rows=[]
    collection={}
    sample=comp.final_alpha>=threshold
    for mode,kernel in selected:
        revision=first.resize((width,height),kernel)
        alpha=np.asarray(revision.getchannel("A"),dtype=np.float32)/255
        reread=np.asarray(revision.getchannel("A").resize(first.size,Image.Resampling.NEAREST),dtype=np.float32)/255
        rerender=reread>=threshold
        target=alpha>=threshold
        diff=sample^rerender
        old_count=count_mask(sample)
        extra=count_mask(rerender&~sample)
        lost=count_mask(sample&~rerender)
        rows.append({"resample":mode,"solid_output":count_mask(target),
                     "expected_input_solid":old_count,"lost":lost,"gained":extra,"changed":count_mask(diff)})
        checked=flattened(np.asarray(revision),checker(Box.extent(width,height),scale=max(4,width//32)))
        collection[mode]=Image.fromarray(checked)
    strip=Image.new("RGB",(width*3+16,height),(32,43,39))
    for i,selected in enumerate(collection.values()):
        strip.paste(selected,(i*(width+8),0))
    return {
        "summary":{"frame":frame,"old_width":area.width,"old_height":area.height,
                   "output_width":width,"output_height":height,
                   "panel_order":["nearest","box","lanczos"]},
        "rows":rows,
        "columns":["resample","solid_output","expected_input_solid","lost","gained","changed"],
        "image":np.asarray(strip),
    }


def _variance(values, mode):
    if mode=="max_rgb":
        return np.sqrt(np.max(np.var(values,axis=0),axis=2))
    return np.std(rgb_luma(values),axis=0)


def film_stability(context,raw):
    scene=context.scene
    first,last=inclusive_span(raw.get("span"),scene.first,scene.last)
    area=Box.parse(raw.get("area"),scene.extent)
    mode=raw.get("mode","luma")
    if mode not in ("luma","max_rgb"):
        raise StudioError("Choose luma or maximum RGB")
    frames=last-first+1
    if frames<3 or area.area*frames>11_000_000:
        raise StudioError("Choose at least three staged frames in a shorter area or range")
    limit=number(raw.get("threshold"),"minimum observed alpha",.05,1,.83)
    deviation=number(raw.get("deviation"),"change tolerance",.001,.9,.07)
    known=np.ones(area.shape,dtype=bool)
    values=[]
    for frame in range(first,last+1):
        current=context.render(frame,area)
        rgb,alpha=rgba_linear(current.image)
        known &= alpha>=limit
        values.append(rgb)
    stack=np.stack(values,axis=0)
    spread=_variance(stack,mode)
    unstable=known&(spread>deviation)
    mask=paint_mask(unstable,(244,111,141),180)
    mask[~known]=(162,144,236,165)
    baseline=stack[0]
    audits=[]
    for step,current in enumerate(stack):
        delta=np.max(np.abs(current-baseline),axis=-1)
        observed=delta[known]
        audits.append({"frame":first+step,"common":int(observed.size),
                       "change_pct":rational((observed>deviation).mean()*100) if observed.size else None,
                       "p50":rational(np.median(observed)) if observed.size else None,
                       "p95":rational(np.percentile(observed,95)) if observed.size else None})
    first_frame=context.render(first,area)
    return {
        "summary":{"first":first,"last":last,"area":area.as_dict(),"shared_pixels":count_mask(known),
                   "unstable_pixels":count_mask(unstable),"spread":safe_percentile(spread[known])},
        "rows":audits,
        "columns":["frame","common","change_pct","p50","p95"],
        "image":alpha_overlay(first_frame.image,mask),
    }


def visible_profile(context,raw):
    frame,area,comp=_stage(context,raw)
    color,alpha=rgba_linear(comp.image)
    floor=number(raw.get("threshold"),"opacity floor",.05,1,.83)
    orientation=raw.get("axis","x")
    if orientation not in ("x","y"):
        raise StudioError("Choose horizontal or vertical")
    count=whole(raw.get("bins"),"profile strips",4,100,24)
    height,width=alpha.shape
    size=width if orientation=="x" else height
    edges=np.unique(np.rint(np.linspace(0,size,min(count,size)+1)).astype(np.int32))
    shade=paint_mask(alpha<floor,(222,101,140),155)
    values=[]
    for start,end in zip(edges[:-1],edges[1:]):
        if orientation=="x":
            region=np.s_[:,start:end]
            endpoint=start+area.x0
        else:
            region=np.s_[start:end,:]
            endpoint=start+area.y0
        known=alpha[region]>=floor
        n=count_mask(known)
        stripe=color[region][known]
        med=np.median(stripe,axis=0) if n else None
        values.append({"source_coordinate":int(endpoint),"span_pixels":int(end-start),"valid_samples":n,
                    "evidence_ratio":rational(known.mean()),
                    "linear_median":None if med is None else np.round(med,5).tolist()})
        if orientation=="x":
            shade[:,start]=(246,180,87,140)
        else:
            shade[start]=(246,180,87,140)
    return {
        "summary":{"frame":frame,"area":area.as_dict(),"stripe_count":len(values),"axis":orientation},
        "rows":values,
        "columns":["source_coordinate","span_pixels","valid_samples","evidence_ratio","linear_median"],
        "image":alpha_overlay(comp.image,shade),
    }


def edge_safety(context,raw):
    frame,area,comp=_stage(context,raw)
    floor=number(raw.get("threshold"),"alpha floor",.03,.97,.45)
    nearby=whole(raw.get("radius"),"protected border width",1,max(1,min(area.width,area.height)//2),7)
    alpha=comp.final_alpha
    content=alpha>=floor
    border=np.zeros_like(content)
    border[:nearby]=True
    border[-nearby:]=True
    border[:,:nearby]=True
    border[:,-nearby:]=True
    soft=(alpha>0)&~content
    why={"opaque content":content,"partly supported edge":soft,"transparent":alpha==0}
    rows=[]
    for name,mask in why.items():
        part=mask&border
        rows.append({"evidence":name,"all":count_mask(mask),"in_border":count_mask(part),
                     "left":count_mask(part[:,:nearby]),"right":count_mask(part[:,-nearby:]),
                     "top":count_mask(part[:nearby]),"bottom":count_mask(part[-nearby:])})
    over=paint_mask(border&content,(239,118,141),165)
    over[border&soft]=(241,186,105,180)
    return {
        "summary":{"frame":frame,"area":area.as_dict(),"border_px":nearby,
                   "border_supported":count_mask(content&border)},
        "rows":rows,
        "columns":["evidence","all","in_border","left","right","top","bottom"],
        "image":alpha_overlay(comp.image,over),
    }
