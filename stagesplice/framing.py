from __future__ import annotations

from dataclasses import dataclass
import math

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage

from .evidence import count_mask, rational
from .model import Box, StudioError, choice, inclusive_span, list_value, number, point, whole
from .pixels import alpha_overlay, paint_mask, rgb_luma, rgba_linear, support_bounds
from .rodcheck import (ellipse_contains, evaluate_holes, parse_holes, parse_rod,
                       rod_check)

# Descriptive aliases for callers and tests.
rod_geometry = parse_rod
evaluate_rod_holes = evaluate_holes
rod_section_contains = ellipse_contains


@dataclass(frozen=True)
class PhysicalScale:
    start: tuple[float,float]
    end: tuple[float,float]
    millimeters: float
    x_compensation: float

    @classmethod
    def parse(cls, context, raw):
        extent=context.scene.extent
        start=point(raw.get("start"),"first ruler point",extent=extent)
        end=point(raw.get("end"),"last ruler point",extent=extent)
        mm=number(raw.get("millimeters"),"ruler length in millimeters",.01,20_000)
        return cls(start,end,mm,context.scene.pixel_aspect)

    @property
    def length(self):
        return self.measure(self.start,self.end)

    def measure(self, a,b):
        return math.hypot((b[0]-a[0])*self.x_compensation,b[1]-a[1])

    def convert(self, a,b):
        if self.length < 2:
            raise StudioError("The ruler anchors must be at least two effective pixels apart")
        return self.measure(a,b) * self.millimeters/self.length


def _canvas(context, raw):
    scene=context.scene
    frame=scene.frame(raw.get("frame"))
    area=Box.parse(raw.get("area"),scene.extent)
    return frame,area,context.render(frame,area)


def _guide_image(image, area, guides, color=(253,207,133,231)):
    result=Image.fromarray(image)
    layer=Image.new("RGBA", result.size,(0,0,0,0))
    draw=ImageDraw.Draw(layer)
    for kind, coords, custom in guides:
        if kind=="line":
            pts=[(x-area.x0,y-area.y0) for x,y in coords]
            draw.line(pts, fill=custom or color, width=2)
        elif kind=="point":
            x,y=coords[0][0]-area.x0,coords[0][1]-area.y0
            draw.ellipse((x-4,y-4,x+4,y+4),fill=custom or color)
        elif kind=="box":
            start,end=coords
            left,top=start[0]-area.x0,start[1]-area.y0
            right,bottom=end[0]-area.x0,end[1]-area.y0
            draw.rectangle((left,top,right,bottom),outline=custom or color,width=2)
    result.alpha_composite(layer)
    return np.asarray(result)


def _line_support(alpha, area, start, end, threshold):
    samples=math.ceil(math.dist(start,end))+1
    xy=np.linspace(start,end,samples)
    points=np.rint(xy).astype(np.int32)
    valid=(points[:,0]>=area.x0)&(points[:,1]>=area.y0)&(points[:,0]<area.x1)&(points[:,1]<area.y1)
    seen=np.zeros(len(xy),dtype=bool)
    coords=points[valid]
    seen[valid]=alpha[coords[:,1]-area.y0,coords[:,0]-area.x0]>=threshold
    return seen,xy


def ruler_check(context, raw=None):
    if raw is None:
        raw = context
        context = None
    if any(raw.get(key) is not None for key in
           ("handle", "handle_projection", "handle_point", "projection")) and any(
               raw.get(key) is not None for key in
               ("target", "target_point", "back_point", "reach_point")):
        return rod_check(context, raw)
    if context is None:
        raise StudioError("Same-layer ruler rendering needs a render context; use parse_rod for geometry")
    frame,area,rendering=_canvas(context,raw)
    scale=PhysicalScale.parse(context,raw)
    minimum=number(raw.get("threshold"),"evidence alpha floor",.01,.99,.5)
    line_start=point(raw.get("measure_start"),"first measurement point",extent=area)
    line_end=point(raw.get("measure_end"),"last measurement point",extent=area)
    supported, samples=_line_support(rendering.final_alpha,area,line_start,line_end,minimum)
    full=scale.convert(line_start,line_end)
    guides=[("line",[scale.start,scale.end],(118,226,175,240))]
    runs=np.where(np.diff(supported,prepend=np.False_,append=np.False_))[0]
    rows=[]
    for start,end in zip(runs[::2],runs[1::2]):
        a,b=samples[start],samples[end-1]
        guides.append(("line",[a,b],None))
        rows.append({"first":a.round(3).tolist(),"last":b.round(3).tolist(),
                     "samples":int(end-start),"length_mm":rational(scale.convert(a,b),5)})
    return {
        "summary":{"frame":frame,"area":area.as_dict(),"ruler_fraction_mm_per_px":rational(scale.millimeters/scale.length,6),
                   "length_mm":rational(full,5),"known_fraction":rational(supported.mean()),"segments":len(rows)},
        "rows":rows,
        "columns":["first","last","samples","length_mm"],
        "image":_guide_image(rendering.image,area,guides),
    }


def _aspect_extent(available, aspect, anchor):
    width,height=available.width,available.height
    if width/height>aspect:
        chosen=max(1,round(height*aspect))
        remainder=width-chosen
        offset=0 if anchor=="start" else remainder if anchor=="end" else remainder//2
        return Box(available.x0+offset,available.y0,available.x0+chosen+offset,available.y1)
    chosen=max(1,round(width/aspect))
    remainder=height-chosen
    offset=0 if anchor=="start" else remainder if anchor=="end" else remainder//2
    return Box(available.x0,available.y0+offset,available.x1,available.y0+chosen+offset)


def _coords(box):
    return [(box.x0,box.y0),(box.x1-1,box.y1-1)]


def aspect_witness(context, raw):
    frame,area,rendering=_canvas(context,raw)
    floor=number(raw.get("threshold"),"minimum opacity",.01,.99,.5)
    aspect=number(raw.get("aspect"),"crop width divided by height",.08,14,16/9)/context.scene.pixel_aspect
    fits=[(role,_aspect_extent(area,aspect,role)) for role in ("start","center","end")]
    rows=[]
    support=rendering.final_alpha>=floor
    guides=[]
    for (position,fit),color in zip(fits,[(97,219,165,225),(246,175,94,225),(143,157,248,215)]):
        offsets=Box(fit.x0-area.x0,fit.y0-area.y0,fit.x1-area.x0,fit.y1-area.y0)
        inside=support[offsets.slices]
        rows.append({"anchor":position,"fit":fit.as_dict(),"covered":count_mask(inside),
                     "missing":fit.area-count_mask(inside),"lost_from_frame":count_mask(support)-count_mask(inside)})
        guides.append(("box",_coords(fit),color))
    return {
        "summary":{"frame":frame,"effective_aspect":rational(aspect),"source_area":area.as_dict()},
        "rows":rows,
        "columns":["anchor","fit","covered","missing","lost_from_frame"],
        "image":_guide_image(rendering.image,area,guides),
    }


def _line_angle(left,right):
    angle=math.degrees(math.atan2(right[1]-left[1],right[0]-left[0]))
    return ((angle+90)%180)-90


def _line_centroid(tile, x1,y1,x2,y2):
    height,width=tile.shape
    y,x=np.indices(tile.shape,dtype=np.float32)
    extent=math.hypot(x2-x1,y2-y1)
    if extent<1e-5:
        raise StudioError("Choose two different guide points")
    along=((x-x1)*(x2-x1)+(y-y1)*(y2-y1))/extent
    crossing=((x-x1)*(y2-y1)-(y-y1)*(x2-x1))/extent
    return along,crossing,extent


def horizon_sample(context,raw):
    frame,area,render=_canvas(context,raw)
    a=point(raw.get("start"),"guide start",extent=area)
    b=point(raw.get("end"),"guide end",extent=area)
    tolerance=whole(raw.get("radius"),"search half-width",2,50,10)
    resolution=whole(raw.get("bins"),"guide segments",4,48,12)
    color,alpha=rgba_linear(render.image)
    luma=rgb_luma(color)
    ang=_line_angle(a,b)
    along,side,length=_line_centroid(luma,a[0]-area.x0,a[1]-area.y0,b[0]-area.x0,b[1]-area.y0)
    threshold=number(raw.get("threshold"),"evidence opacity",.05,1,.84)
    good=(alpha>=threshold)&(along>=0)&(along<=length)&(np.abs(side)<=tolerance)
    score=np.hypot(ndimage.sobel(luma,axis=0),ndimage.sobel(luma,axis=1))
    band=good & (score>np.quantile(score[good],.65)) if good.any() else good
    points=[]
    rows=[]
    py,px=np.indices(luma.shape)
    edges=np.linspace(0,length,resolution+1)
    for i,(start,end) in enumerate(zip(edges[:-1],edges[1:])):
        region=band & (along>=start)&(along<end)
        if not region.any():
            rows.append({"segment":i+1,"edge":None,"pixels":0,"side_offset":None})
            continue
        y,x=np.average(py[region],weights=score[region]),np.average(px[region],weights=score[region])
        sx,sy=x+area.x0,y+area.y0
        points.append((sx,sy))
        rows.append({"segment":i+1,"edge":[rational(sx),rational(sy)],"pixels":count_mask(region),
                     "side_offset":rational(np.average(side[region],weights=score[region]))})
    steps=[("line",[a,b],None)]+[("point",[p],(103,222,172,250)) for p in points]
    detected=None
    if len(points)>=3:
        coords=np.asarray(points)
        _,_,vectors=np.linalg.svd(coords-coords.mean(axis=0),full_matrices=False)
        vec=vectors[0]
        detected=_line_angle((0,0),vec)
    return {
        "summary":{"frame":frame,"guide_angle":rational(ang),"detected_angle":rational(detected) if detected is not None else None,
                   "segments_supported":len(points),"guide_length_px":rational(length)},
        "rows":rows,
        "columns":["segment","edge","pixels","side_offset"],
        "image":_guide_image(render.image,area,steps),
    }


def _relative_anchor(mask, relative, box, title):
    py,px = round(relative[1] * (box.height-1)),round(relative[0]*(box.width-1))
    if not mask[py,px]:
        return {"anchor":title,"x":px+box.x0,"y":py+box.y0,"covered":False,"distance":None}
    outside=ndimage.distance_transform_edt(np.pad(mask,1))[1:-1,1:-1]
    return {"anchor":title,"x":px+box.x0,"y":py+box.y0,"covered":True,"distance":rational(outside[py,px])}


def safe_areas(context, raw):
    start,end=inclusive_span(raw.get("span"),context.scene.first,context.scene.last)
    area=Box.parse(raw.get("area"),context.scene.extent)
    if area.area*(end-start+1)>17_000_000:
        raise StudioError("Choose a shorter shot interval or a smaller safe area")
    margin=number(raw.get("margin_ratio"),"edge margin fraction",0,.3,.12)
    x,y=round(margin*area.width),round(margin*area.height)
    inset=Box(area.x0+x,area.y0+y,area.x1-x,area.y1-y)
    if not inset.area:
        raise StudioError("A safe aspect needs positive width and height")
    threshold=number(raw.get("threshold"),"evidence alpha floor",.05,1,.75)
    rows=[]
    intersection=np.ones(area.shape,dtype=bool)
    for frame in range(start,end+1):
        projection=context.render(frame,area)
        valid=projection.final_alpha>=threshold
        inside=valid[y:area.height-y,x:area.width-x]
        intersection &= valid
        rows.append({"frame":frame,"interior_pixels":count_mask(inside),
                     "missing_interiors":inset.area-count_mask(inside),
                     "stage_pixels":count_mask(valid)})
    outline=(~intersection) | (~ndimage.binary_erosion(intersection))
    mask=paint_mask(outline,(227,111,143),180)
    chosen=np.zeros(area.shape,dtype=bool)
    chosen[y:area.height-y,x:area.width-x]=True
    mask[(~intersection)&chosen]=(238,170,76,214)
    covered_rows=_reference_anchors(intersection,area,margin)
    return {
        "summary":{"first":start,"last":end,"outer":area.as_dict(),"safe_area":inset.as_dict(),
                   "continuous_support":count_mask(intersection),"landmarks":covered_rows},
        "rows":rows,
        "columns":["frame","interior_pixels","missing_interiors","stage_pixels"],
        "image":_guide_image(mask,area,[("box",_coords(inset),None)]),
    }


def _reference_anchors(mask, area, fraction):
    results=[]
    for anchor,title in (
        ((fraction,fraction),"top-left title"),((1-fraction,fraction),"top-right title"),
        ((fraction,1-fraction),"bottom-left title"),((1-fraction,1-fraction),"bottom-right title"),
        ((.5,.5),"center action"),
    ):
        results.append(_relative_anchor(mask,anchor,area,title))
    return results


def _centers(image, threshold):
    dark=np.asarray(image,dtype=np.float64)
    support=dark>=threshold
    if not support.any():
        return None,0
    yy,xx=np.indices(image.shape,dtype=np.float64)
    count=np.count_nonzero(support)
    return (xx[support].mean(),yy[support].mean()),int(count)


def hold_centering(context, raw):
    layer=raw.get("layer")
    if not layer:
        raise StudioError("Choose the visible performer or prop")
    scene=context.scene
    scene.layer(layer)
    start,end=inclusive_span(raw.get("span"),scene.first,scene.last)
    area=Box.parse(raw.get("area"),scene.extent)
    if area.area*(end-start+1)>14_000_000:
        raise StudioError("Choose a smaller area or time range")
    threshold=number(raw.get("threshold"),"center opacity floor",.05,1,.5)
    rows=[]
    drift=[]
    origin=None
    drawing=[]
    for frame in range(start,end+1):
        comp=context.render(frame,area,inspect=True)
        projection=comp.projected(layer)
        center,count=_centers(projection.visible,threshold) if projection else (None,0)
        if center is None:
            rows.append({"frame":frame,"pixels":count,"center":None,"drift_from_start":None})
            continue
        center=center[0]+area.x0,center[1]+area.y0
        if origin is None:
            origin=center
        distance=math.dist(center,origin)
        drift.append(distance)
        drawing.append(("point",[center],(244,174,72,245)))
        rows.append({"frame":frame,"pixels":count,"center":[rational(n) for n in center],
                     "drift_from_start":rational(distance)})
    return {
        "summary":{"layer":layer,"frame_count":len(rows),"measured":len(drift),
                   "max_drift":rational(max(drift)) if drift else None},
        "rows":rows,
        "columns":["frame","pixels","center","drift_from_start"],
        "image":_guide_image(context.render(start,area).image,area,drawing),
    }


physical_rod_check = rod_check
rod_geometry_check = rod_check
measure_physical_rod = parse_rod
physical_rod_length = parse_rod
check_rod_path = rod_check
rod_path_check = rod_check
