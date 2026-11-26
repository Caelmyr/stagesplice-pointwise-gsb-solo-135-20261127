"""Regenerate the synthetic paper scenes shipped with StageSplice."""
from pathlib import Path
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFilter


OUTPUT = Path(__file__).resolve().parents[1] / "examples"
COLORS = {
    "sand": (211,149,88),
    "gold": (246,191,108),
    "ink": (32,63,68),
    "teal": (58,101,96),
    "rose": (178,87,86),
    "umber": (91,52,42),
}
WIDTH, HEIGHT = 760, 440


def film_array(width,height,seed):
    random = np.random.default_rng(seed)
    high = random.normal(0,1.8,(height,width))
    compressed = random.normal(0,1.,(max(2,height//12),max(2,width//12)))
    amplified=Image.fromarray(np.uint8(np.clip(compressed*21+125,0,255))).resize(
        (width,height),Image.Resampling.BICUBIC)
    tone=(np.asarray(amplified,dtype=np.float32)-125)*.18
    rows,columns=np.indices((height,width))
    fibres=.9*np.sin(columns*.64+rows*.19)+.8*np.cos(rows*1.15+np.sin(columns*.08))
    return high+tone+fibres


def photo_grade(image,seed,shift=0):
    src=np.asarray(image,dtype=np.float32).copy()
    width,height=image.size
    diffuse=film_array(width,height,seed)
    y,x=np.indices((height,width))
    lighting=1.03-.10*((x/width-.3)**2+(y/height-.3)**2)
    rgb=src[...,:3]*lighting[...,None]+diffuse[...,None]
    rgb[...,0]+=shift
    rgb[...,2]-=shift*.6
    src[...,:3]=rgb
    return Image.fromarray(np.uint8(np.clip(src,0,255)),"RGBA")


def oversample(size, paint, ratio=3):
    frame=Image.new("RGBA",(size[0]*ratio,size[1]*ratio),(0,0,0,0))
    draw=ImageDraw.Draw(frame)
    class Scaled:
        def polygon(self,points, fill):
            draw.polygon([(int(x*ratio),int(y*ratio)) for x,y in points],fill=fill)
        def ellipse(self,rect,fill):
            draw.ellipse(tuple(round(x*ratio) for x in rect),fill=fill)
        def line(self,points,fill,width=1):
            draw.line([(int(x*ratio),int(y*ratio)) for x,y in points],fill=fill,
                      width=round(width*ratio),joint="curve")
    paint(Scaled())
    return frame.resize(size,Image.Resampling.LANCZOS)


def landscape():
    base=Image.new("RGBA",(WIDTH,HEIGHT),(0,0,0,0))
    raw=np.asarray(base).copy()
    for y in range(HEIGHT):
        first=np.asarray([50,81,86],dtype=np.float32)
        last=np.asarray([227,165,102],dtype=np.float32)
        amount=min(1,(y/HEIGHT)*1.5)
        tint=first+(last-first)*amount
        raw[y,:,:3]=tint.astype(np.uint8)
        raw[y,:,3]=255
    base=Image.fromarray(raw,"RGBA")
    def decorate(draw):
        draw.ellipse((281,56,474,245),(231,172,110))
        draw.ellipse((289,65,463,238),(235,187,123))
        draw.ellipse((298,77,449,224),(237,189,132))
        draw.polygon([(0,250),(62,210),(102,224),(144,172),(178,192),(217,179),
                      (260,212),(297,224),(335,252),(420,242),(488,220),(540,185),
                      (572,203),(628,169),(665,216),(724,174),(759,200),(759,439),(0,439)],(89,116,110))
        draw.polygon([(0,289),(76,266),(126,280),(175,244),(222,270),(270,250),
                      (315,278),(398,261),(457,288),(534,244),(603,265),(675,229),
                      (759,262),(759,438),(0,438)],(56,90,87))
        draw.polygon([(0,343),(136,299),(230,321),(296,302),(366,327),(479,292),(556,325),
                      (629,296),(705,312),(759,303),(759,439),(0,439)],(42,77,77))
        draw.polygon([(0,394),(63,359),(125,365),(175,353),(255,388),(349,347),
                      (420,367),(504,336),(578,367),(656,340),(759,370),(759,440),(0,440)],(35,65,72))
        for x,y,scale in [(73,90,1),(257,128,.5),(536,116,.9),(641,66,1.2)]:
            draw.line([(x-7*scale,y),(x+7*scale,y)],(246,218,166),width=.8)
            draw.line([(x,y-5*scale),(x,y+5*scale)],(246,218,166),width=.8)
        for a,b,c,d in ((58,343,134,346),(384,380,502,382),(568,302,625,302),(276,315,330,317)):
            draw.line([(a,b),(c,d)],(99,129,112),width=.7)
    base.alpha_composite(oversample(base.size,decorate))
    return photo_grade(base,228)


def bird(wing_up=False, variation=0):
    def decorate(draw):
        draw.polygon([(43,94),(20,73),(26,106),(4,96),(52,135),(113,144),(119,110)], (181,95,75))
        draw.polygon([(30,108),(12,111),(70,144),(104,158),(140,149),(113,117)],(211,110,78))
        draw.polygon([(49,102),(67,77),(115,76),(150,68),(176,52),(196,60),(208,81),
                      (203,108),(174,140),(141,156),(107,160),(78,145),(53,131)],(233,142,85))
        draw.polygon([(104,111),(158,96),(189,92),(201,97),(177,133),(141,153),(116,154)],(241,171,104))
        draw.polygon([(175,54),(190,37),(209,45),(214,68),(205,88),(172,87),(159,75)],(217,119,79))
        draw.polygon([(209,62),(245,72),(215,83),(204,81)],(237,188,94))
        draw.polygon([(172,55),(190,45),(206,50),(204,65),(179,70)],(235,150,91))
        if wing_up:
            draw.polygon([(82,114),(54,87),(59,59),(94,13),(140,6),(142,28),(167,44),(151,83),
                          (141,109),(116,129)],(192,91,68))
            draw.polygon([(89,109),(66,84),(77,45),(107,21),(139,14),(135,31),(151,50),
                          (125,91),(107,115)],(230,126,79))
            draw.line([(75,75),(101,48),(129,33)],(237,161,111),width=1.4)
        else:
            draw.polygon([(73,94),(107,74),(146,78),(155,97),(123,123),(91,131),
                          (54,143),(72,118),(43,133)],(190,82,66))
            draw.polygon([(76,93),(110,81),(141,82),(145,96),(116,120),(85,125),
                          (66,132),(77,112),(56,123)],(216,111,78))
            draw.line([(75,119),(110,105),(130,89)],(236,153,98),width=1.2)
        draw.ellipse((187,59,197,68),(62,42,44))
        draw.ellipse((189,59,192,62),(255,224,168))
        draw.line([(161,129),(171,120),(184,115)],(157,82,62),width=1.2)
        for x,y in [(76,139),(101,134),(133,144),(149,136),(201,51)]:
            draw.line([(x,y),(x+8,y-3)],(240,174,113),width=.8)
        if variation%2:
            draw.ellipse((162,103,180,113),(249,191,121))
        draw.ellipse((10,157,12,160),(197,128,84))
    return photo_grade(oversample((254,180),decorate),23+variation,shift=variation*2)


def reeds():
    def decorate(draw):
        draw.polygon([(0,117),(91,92),(126,95),(151,111),(290,94),(348,121),(430,102),
                      (460,84),(538,103),(564,72),(628,91),(669,65),(733,87),(759,82),(759,171),(0,171)],
                     (26,57,61))
        for x,bend,height in ((17,11,127),(42,-30,100),(61,26,123),(93,19,120),(124,-19,75),
                               (538,-24,59),(580,19,94),(623,-27,121),(679,21,142),(726,-15,168),
                               (744,12,134)):
            base=131
            top=base-height
            draw.line([(x,base),(x+bend*.38,(base+top)/2),(x+bend,top)],
                      (27,60,64),width=3.4)
            for shift, side in ((.65,-1),(.47,1),(.8,1)):
                y=base+shift*(top-base)
                center=x+bend*shift
                end=center+side*(18+height/7)
                draw.polygon([(center,y+3),(end,y-25),(end-side*4,y-7)],(25,57,63))
        draw.line([(130,139),(213,126),(321,141),(454,136),(516,121)],(53,88,82),width=1.1)
    base=oversample((WIDTH,171),decorate)
    return photo_grade(base,57)


def screen(bird_source):
    paper=Image.new("RGBA",bird_source.size,(64,147,96,255))
    scaled=bird_source.rotate(5,resample=Image.Resampling.BICUBIC,center=(125,86))
    paper.alpha_composite(scaled)
    return photo_grade(paper,699)


def take_frame(backdrop,prop,source,x,y,angle,seed):
    frame=backdrop.copy()
    shadow=Image.new("RGBA",source.size,(37,39,39,0))
    shape=source.getchannel("A").filter(ImageFilter.GaussianBlur(4)).point(lambda a:a*38//255)
    shadow.putalpha(shape)
    frame.alpha_composite(shadow,(x+3,y+7))
    frame.alpha_composite(source.rotate(angle,Image.Resampling.BICUBIC),(x,y))
    frame.alpha_composite(prop,(0,HEIGHT-prop.height))
    graded=photo_grade(frame,seed,(seed%3-1)*1.2)
    return graded


def main():
    OUTPUT.mkdir(parents=True,exist_ok=True)
    base=landscape()
    foreground=reeds()
    open_a=bird(False,0)
    folded=bird(True,0)
    shifted=bird(True,3)
    tracker=screen(folded)
    images={"backdrop.png":base,"bird-relaxed.png":open_a,"bird-raised.png":folded,
            "bird-turned.png":shifted,"reeds.png":foreground,"screen-capture.png":tracker}
    clips=(
        ("dusk-a",open_a,70,144,1,30),
        ("dusk-a",folded,131,129,8,31),
        ("dusk-a",shifted,209,113,3,32),
        ("dusk-a",open_a,278,101,-3,34),
        ("dusk-b",folded,113,135,5,54),
        ("dusk-b",shifted,190,120,2,55),
        ("dusk-b",open_a,258,112,-2,56),
        ("dusk-b",folded,340,108,-6,57),
    )
    for take,source,x,y,angle,frame in clips:
        images[f"{take}-{frame}.png"]=take_frame(base,foreground,source,x,y,angle,frame)
    for name,image in images.items():
        image.save(OUTPUT/name,compress_level=7)


if __name__=="__main__":
    main()
