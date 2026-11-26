from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
import math
from pathlib import PurePath

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage

from .evidence import count_mask, rational
from .model import Box, StudioError, channels, choice, document, number, whole
from .pixels import alpha_overlay, flattened, merge_rgba, paint_mask, rgba_linear


PAPER_SIZES = {"a4":(210,297),"a3":(297,420),"letter":(215.9,279.4),"tabloid":(279.4,431.8)}


@dataclass(frozen=True)
class Sheet:
    paper: str
    landscape: bool
    dpi: int
    margin: float
    spacing: float
    target_width: float
    target_height: float
    backing: tuple[int,int,int]

    @classmethod
    def parse(cls,raw, natural):
        dpi=whole(raw.get("dpi"),"printer resolution",72,360,144)
        mmwidth=number(raw.get("width_mm"),"physical image width",5,410,100)
        ratio=natural[1]/natural[0]
        fallback=min(430.,mmwidth*ratio)
        height=number(raw.get("height_mm"),"maximum physical image height",5,430,fallback)
        return cls(
            choice(raw.get("paper"),"paper size",tuple(PAPER_SIZES),"a4"),
            raw.get("landscape") is True,
            dpi,
            number(raw.get("margin_mm"),"paper margin",0,65,13),
            number(raw.get("gap_mm"),"sample spacing",0,30,6),
            mmwidth,
            height,
            channels(raw.get("backing","#f2ebd8"),"print backing"),
        )

    def pixels(self, mm):
        return max(0,round(mm*self.dpi/25.4))

    @property
    def extent(self):
        width,height=PAPER_SIZES[self.paper]
        if self.landscape:
            width,height=height,width
        return self.pixels(width),self.pixels(height)

    @property
    def margins(self):
        return self.pixels(self.margin)

    @property
    def gap(self):
        return self.pixels(self.spacing)


def _proof_image(context,raw):
    asset_id=raw.get("asset")
    if asset_id:
        asset=context.asset(asset_id)
        area=Box.parse(raw.get("area"),Box.extent(asset.width,asset.height))
        return context.source(asset)[area.slices],area,asset.name
    scene=context.scene
    area=Box.parse(raw.get("area"),scene.extent)
    frame=scene.frame(raw.get("frame"))
    return context.render(frame,area).image,area,f"Frame {frame}"


def _fit(sheet,image):
    natural_height,natural_width=image.shape[:2]
    width,height=sheet.pixels(sheet.target_width),sheet.pixels(sheet.target_height)
    ratio=min(width/natural_width,height/natural_height)
    size=max(1,round(ratio*natural_width)),max(1,round(ratio*natural_height))
    return Image.fromarray(image).resize(size,Image.Resampling.LANCZOS)


def _crosses(draw,x,y,w,h,bounds,gap):
    radius=max(3,gap)
    cross=(156,153,142)
    outside=max(1,radius//3)
    corners=((x,y,-1,-1),(x+w-1,y,1,-1),(x,y+h-1,-1,1),(x+w-1,y+h-1,1,1))
    for cx,cy,ax,ay in corners:
        x0,y0=cx+ax*outside,cy+ay*outside
        x1,y1=cx+ax*radius,cy+ay*radius
        if 0<=x0<bounds[0] and 0<=x1<bounds[0] and 0<=y0<bounds[1] and 0<=y1<bounds[1]:
            draw.line((x0,cy,x1,cy),fill=cross,width=1)
            draw.line((cx,y0,cx,y1),fill=cross,width=1)


def _grid_limit(sheet,piece):
    w,h=sheet.extent
    usable=Box(sheet.margins,sheet.margins,w-sheet.margins,h-sheet.margins)
    width,height=piece.size
    if not usable.area or width>usable.width or height>usable.height:
        raise StudioError("The image at its requested physical size exceeds the paper inside the margins")
    columns=(usable.width+sheet.gap)//(width+sheet.gap)
    rows=(usable.height+sheet.gap)//(height+sheet.gap)
    if w*h > 30_000_000:
        raise StudioError("Lower the resolution or choose a smaller paper size")
    return usable,columns,rows


def print_layout(context,raw):
    image,area,source=_proof_image(context,raw)
    sheet=Sheet.parse(raw,(area.width,area.height))
    tile=_fit(sheet,image)
    inside,nx,ny=_grid_limit(sheet,tile)
    count=whole(raw.get("copies"),"copies per page",1,64,1)
    if count>nx*ny:
        raise StudioError(f"At the requested dimensions this sheet fits {nx*ny} copies")
    pc=np.asarray(tile)
    flatten=Image.fromarray(flattened(pc,sheet.backing))
    paper=Image.new("RGB",sheet.extent,sheet.backing)
    draw=ImageDraw.Draw(paper)
    guides=raw.get("trim") is True
    width,height=tile.size
    rows=[]
    factor=25.4/sheet.dpi
    for no in range(count):
        col,row=no%nx,no//nx
        x=inside.x0+col*(width+sheet.gap)
        y=inside.y0+row*(height+sheet.gap)
        paper.paste(flatten,(x,y))
        if guides:
            _crosses(draw,x,y,width,height,sheet.extent,sheet.pixels(2.))
        rows.append({"copy":no+1,"left_mm":rational(x*factor,3),
                     "top_mm":rational(y*factor,3),"image_mm":[rational(width*factor,3),rational(height*factor,3)]})
    return paper,{
        "source":source,"paper":sheet.paper,"landscape":sheet.landscape,
        "dpi":sheet.dpi,"sheet_pixels":list(sheet.extent),"columns_fit":nx,"rows_fit":ny,
        "area":area.as_dict(),
    },rows


def print_preview(context,raw):
    paper,details,rows=print_layout(context,raw)
    paper.thumbnail((1120,1240),Image.Resampling.LANCZOS)
    return {"summary":details,"rows":rows,"columns":["copy","left_mm","top_mm","image_mm"],
            "image":np.asarray(paper)}


def print_download(context,raw):
    im,info,_=print_layout(context,raw)
    file=BytesIO()
    im.save(file,"PDF",resolution=info["dpi"],title=context.scene.name+" · Print proof",creator="StageSplice")
    return file.getvalue(),"application/pdf","stage-proof.pdf"


def _ordered_screen(shape, pitch, rotation):
    yy,xx=np.indices(shape,dtype=np.float32)
    angle=math.radians(rotation)
    xn=xx*math.cos(angle)+yy*math.sin(angle)
    yn=-xx*math.sin(angle)+yy*math.cos(angle)
    position=((xn/pitch)-np.floor(xn/pitch)-.5)**2 + ((yn/pitch)-np.floor(yn/pitch)-.5)**2
    return np.clip(position*2,0,1)


def halftone(context,raw):
    source,area,name=_proof_image(context,raw)
    color,alpha=rgba_linear(source)
    ink=np.array(channels(raw.get("ink","#34332c")),dtype=np.uint8)
    paper=np.array(channels(raw.get("paper_tone","#e9dcbb")),dtype=np.uint8)
    strength=number(raw.get("contrast"),"screen contrast",.2,3,1.2)
    pitch=number(raw.get("pitch"),"dot pitch in pixels",2,24,8)
    angle=number(raw.get("angle"),"screen rotation",-180,180,29)
    luma=np.sum(color*np.asarray([.2126,.7152,.0722]),axis=-1)
    density=np.clip((1-luma)*strength,0,1)
    screen=_ordered_screen(area.shape,pitch,angle)
    printed=(density>screen)&(alpha>=.5)
    result=np.broadcast_to(paper,(*printed.shape,3)).copy()
    result[printed]=ink
    ranges=[]
    for name0,edge,limit in (("Highlight",0,.25),("Midtone",.25,.65),("Shadow",.65,1.01)):
        region=(density>=edge)&(density<limit)&(alpha>=.5)
        count=count_mask(region)
        ranges.append({"range":name0,"supported_pixels":count,"ink_pixels":count_mask(printed&region),
                       "coverage":rational(count_mask(printed&region)/count) if count else None})
    return {
        "summary":{"source":name,"area":area.as_dict(),"dot_pitch":pitch,"screen_rotation":angle,
                   "support_pixels":count_mask(alpha>=.5),"ink_pixels":count_mask(printed)},
        "rows":ranges,"columns":["range","supported_pixels","ink_pixels","coverage"],"image":result,
    }


def strip_tones(context,raw):
    source,area,name=_proof_image(context,raw)
    colors,alpha=rgba_linear(source)
    divisions=whole(raw.get("bins"),"number of tone steps",3,min(64,area.width),10)
    floor=number(raw.get("threshold"),"opacity floor",.02,.99,.85)
    luminance=np.sum(colors*np.asarray([.2126,.7152,.0722]),axis=-1)
    parts=np.linspace(0,area.width,divisions+1).astype(int)
    over=np.zeros_like(source)
    records=[]
    prior=None
    for i,(start,end) in enumerate(zip(parts[:-1],parts[1:])):
        valid=alpha[:,start:end]>=floor
        content=luminance[:,start:end][valid]
        median=float(np.median(content)) if content.size else None
        most=None if prior is None or median is None else rational(median-prior)
        records.append({"strip":i+1,"start":int(start)+area.x0,"end":int(end)+area.x0-1,
                        "known_pixels":len(content),"luma":rational(median) if median is not None else None,
                        "step_from_previous":most})
        over[:,start]=(231,164,74,203)
        if content.size==0:
            tile=over[:,start+1:end]
            tile[:]=(231,102,139,155)
        prior=median
    supported=[row for row in records if row["luma"] is not None]
    monotone=all(b["luma"]>=a["luma"] for a,b in zip(supported,supported[1:]))
    return {"summary":{"source":name,"area":area.as_dict(),"strips":divisions,
                       "known_steps":len(supported),"non_decreasing":monotone if len(supported)>1 else None},
            "rows":records,"columns":["strip","start","end","known_pixels","luma","step_from_previous"],
            "image":alpha_overlay(source,over)}
