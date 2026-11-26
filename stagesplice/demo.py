from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from .composite import RenderContext, placement_at
from .pixels import pose_point
from .takes import save_take


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
TITLE = "The Lantern Bird"
SOURCES = {
    "backdrop.png":"backdrop",
    "bird-relaxed.png":"cutout",
    "bird-raised.png":"cutout",
    "bird-turned.png":"cutout",
    "reeds.png":"cutout",
    "screen-capture.png":"reference",
}
SEQUENCES = {
    "Dusk A":("Rail 1",30,31,32,34),
    "Dusk B":("Rail 2",54,55,56,57),
}


def _cue(asset, frame, x, y, angle=0, *, mode="hold", note="", evidence="original"):
    return {"frame":frame,"asset":asset,"pose":{"x":x,"y":y,"angle":angle,"scale":1.,"opacity":1.},
            "inbetween":mode,"note":note,"evidence":evidence}


def _layer(key,name,role,cues,*,locked=False):
    return dict(id=key,name=name,role=role,visible=True,locked=locked,keys=cues)


def _build_scene(sources):
    background=sources["backdrop.png"]
    a=sources["bird-relaxed.png"]
    b=sources["bird-raised.png"]
    c=sources["bird-turned.png"]
    reeds=sources["reeds.png"]
    keys=[
        _cue(a,1,62,173,note="Entry on the low trail"),
        _cue(a,2,79,159,-5,mode="linear"),
        _cue(a,4,130,144,-10),
        _cue(b,5,161,139,8,note="Check upper wing at the reed"),
        _cue(b,7,230,124,6,mode="linear"),
        _cue(b,9,325,110,0),
        _cue(c,10,353,118,-2,evidence="reference",note="Third wing is the rehearsal paper"),
        _cue(a,11,422,117,-3,mode="linear"),
        _cue(a,14,532,128,4),
        _cue(b,16,610,162,8,note="Exit towards the reeds"),
    ]
    layers=[
        _layer("sky","Painted backdrop","set",[_cue(background,1,0,0)],locked=True),
        _layer("bird","Lantern bird","performer",keys),
        _layer("reeds","Foreground reeds","prop",[_cue(reeds,1,0,269)],locked=True),
    ]
    notes=[
        {"start":5,"end":6,"layer":"bird","reason":"Check shoulder when the wing opens","disposition":"review"},
        {"start":10,"end":10,"layer":"bird","reason":"Reshoot with the final wing","disposition":"reshoot"},
        {"start":16,"end":17,"layer":None,"reason":"Review edge as the puppet exits","disposition":"review"},
    ]
    return {"name":TITLE,"width":760,"height":440,"first":1,"last":18,"fps":12.0,
            "backdrop":"#202e2e","layers":layers,"notes":notes}


def install(studio,cache):
    shot = studio.create({"name":TITLE,"width":760,"height":440,"last":18})
    resources={}
    for filename,kind in SOURCES.items():
        record=studio.import_asset(shot.id,filename,(EXAMPLES/filename).read_bytes(),
                                   origin="synthetic",kind=kind)
        resources[filename]=record.key
    for take, (setup,*numbers) in SEQUENCES.items():
        takekey=take.lower().replace(" ","-")
        for frame in numbers:
            filename=f"{takekey}-{frame}.png"
            record=studio.import_asset(shot.id,filename,(EXAMPLES/filename).read_bytes(),
                                       origin="synthetic",kind="capture")
            resources[filename]=record.key
    saved=studio.save(shot.id,shot.revision,_build_scene(resources))
    context=RenderContext(studio,saved,cache)
    start=datetime(2026,1,15,18,14,tzinfo=timezone.utc)
    for take,(setup,*numbers) in SEQUENCES.items():
        marker=take.lower().replace(" ","-")
        entries=[]
        for i,frame in enumerate(numbers):
            when=start+timedelta(seconds=75+i*8+(0 if marker=="dusk-a" else 80))
            note="Visible outline on the main puppet" if i<3 else "Check the upper silhouette"
            entries.append({"original_frame":frame,"asset":resources[f"{marker}-{frame}.png"],
                            "proof":i!=2 or marker=="dusk-b","time":when.isoformat(),"note":note})
        save_take(context,{"name":take,"setup":setup,"frames":entries})
    return saved


def _box(x,y,w,h):
    return {"x":x,"y":y,"width":w,"height":h}


def _pin_candidates(shot,assets):
    scene=shot.scene
    layer=next((row for row in scene.layers if row.id=="bird"),None)
    if layer is None:
        return {}
    available={item.key:item for item in assets}
    ends=((0.445,0.6),(0.693,0.502))
    middle=(0.569,0.551)
    frames={}
    body=None
    for frame in range(scene.first,scene.last+1):
        placed=placement_at(layer,frame,available)
        if placed is None:
            continue
        w,h=placed.asset.width,placed.asset.height
        def project(p):
            x,y=pose_point(placed.pose,(w,h),(w-1)*p[0],(h-1)*p[1])
            return [round(x,1),round(y,1)]
        def onstage(p):
            return 0<=p[0]<scene.width and 0<=p[1]<scene.height
        pair=[project(ends[0]),project(ends[1])]
        # The second pin is hidden behind the reeds on frame 9; the dot between
        # the pins sits too close to either end to make a valid pair.
        points=[pair[0],project(middle)] if frame==9 else pair+[project(middle)]
        points=[p for p in points if onstage(p)]
        if not points:
            continue
        frames[str(frame)]=points
        if body is None:
            body=pair[0]
    return {"candidates":frames,"body_pin":body,"min_separation":45,"max_separation":90,
            "max_step":75,"max_turn":20,"minimum_frames":12,"threshold":.4}


def presets(shot,assets):
    if not any(item.origin=="synthetic" and item.name=="backdrop.png" for item in assets):
        return {}
    by_name={item.name:item.key for item in assets}
    matte=by_name.get("bird-relaxed.png")
    raise_asset=by_name.get("bird-raised.png")
    screen=by_name.get("screen-capture.png")
    stage=_box(55,80,649,243)
    source=_box(0,0,250,171)
    zoom=_box(73,84,410,250)
    strip=_box(278,49,194,87)
    retake={"span":[1,18],"area":_box(0,0,760,440),"show":"all","minimum_area":10}
    return {
        "slate-join":{"first_take":"Dusk A","a":32,"second_take":"Dusk B","b":55,
                      "area":zoom,"threshold":.8,"change_floor":.11},
        "slate-contact":{"take":"Dusk A"},
        "slate-point":{"take":"Dusk B","original_frame":55,"area":zoom},
        "slate-cadence":{"take":"Dusk B"},
        "slate-links":{"take":"Dusk A"},
        "archive-crop":{"take":"Dusk B","original_frame":55,"area":zoom,"clip_level":233},
        "slate-gallery":{"take":"Dusk A","first":30,"last":34,"area":zoom,"columns":3},
        "slate-witness":{"take":"Dusk A","first":30,"last":34,"area":zoom,"minimum_size":220},
        "retake-board":retake,
        "availability":{"span":[1,18]},
        "markers":{"span":[1,18]},
        "point":{"frame":5,"point":[285,209]},
        "ownership":{"frame":5,"area":stage},
        "overlap":{"frame":5,"area":_box(100,117,390,240),"front":"reeds","back":"bird"},
        "holes":{"frame":8,"area":stage},
        "frame-change":{"frame":3,"other":10,"area":stage,"mode":"overlay"},
        "backdrop-safety":{"span":[4,8],"layer":"sky","area":stage},
        "safe-margin":{"frame":8,"layer":"bird","area":zoom,"margin":25},
        "overlap-frames":{"span":[4,12],"layer":"bird","other_layer":"reeds","area":_box(145,180,410,180)},
        "pivot":{"span":[1,18],"frame":5,"pivot":[.5,.5],"layer":"bird"},
        "rotation":{"span":[1,18],"layer":"bird"},
        "holds":{"span":[1,18],"layer":"bird"},
        "containment":{"span":[2,12],"area":stage,"layer":"bird","margin":36},
        "anchors":{"span":[1,18],"frame":5,"layer":"bird","first_anchor":[4450,6000],
                   "second_anchor":[6930,5020],**_pin_candidates(shot,assets)},
        "pair-match":{"frame":3,"other":8,"layer":"sky","area":stage,
                      "pairs":[{"reference":[140,110],"moving":[141,109]},
                               {"reference":[305,194],"moving":[303,193]},
                               {"reference":[475,207],"moving":[473,208]}],"mode":"rigid"},
        "camera-nudge":{"frame":3,"other":8,"layer":"sky","area":stage,"max_x":16,"max_y":15},
        "border-witness":{"frame":3,"other":8,"layer":"sky","area":stage,"dx":9,"dy":-4},
        "alpha-islands":{"asset":matte,"area":source},
        "feather":{"asset":matte,"area":source,"low":.04,"high":.94},
        "counter":{"asset":matte,"area":source},
        "crossing":{"asset":matte,"area":source,"start":[10,91],"end":[246,91]},
        "grain":{"asset":matte,"area":source,"axis":"both"},
        "choke":{"asset":matte,"area":source,"operation":"choke","radius":1.1},
        "chroma":{"asset":screen,"sample":[11,17],"tolerance":.18,"feather":.04},
        "specks":{"asset":matte,"area":source,"maximum_island":12},
        "spill":{"asset":matte,"area":source},
        "cutout-quality":{"asset":matte,"area":source},
        "hist":{"frame":8,"area":strip},
        "neutral":{"frame":8,"area":strip,"spots":[[332,91],[361,113],[421,86]]},
        "color-copy":{"asset":matte,"area":source,"stops":.13,"red":1.03,"blue":1.02},
        "drift":{"span":[1,18],"reference":3,"area":strip},
        "saturation":{"frame":8,"area":stage,"high":.65},
        "light-match":{"asset":matte,"other_asset":raise_asset,"area":_box(145,76,24,36),
                       "other_area":_box(145,76,24,36),"display":"difference"},
        "ruler":{"frame":8,"area":stage,"start":[151,97],"end":[350,97],
                 "measure_start":[215,180],"measure_end":[420,246],"millimeters":72},
        "aspect":{"frame":8,"area":stage,"aspect":1.25},
        "horizon":{"frame":7,"area":stage,"start":[77,222],"end":[481,258],"radius":12},
        "safe-areas":{"span":[3,9],"area":stage,"margin_ratio":.12},
        "hold-center":{"span":[4,13],"area":stage,"layer":"bird"},
        "focus-detail":{"frame":8,"area":strip},
        "focus-rank":{"span":[4,10],"area":strip},
        "focus-line":{"frame":8,"area":stage,"start":[110,105],"end":[240,284]},
        "highlights":{"frame":8,"area":stage,"clip_level":228},
        "grain-noise":{"frame":8,"area":stage},
        "appearance":{"frame":8,"area":stage,"dark":"#1c2330","light":"#d6cdad"},
        "resample":{"frame":8,"area":stage,"limit":225},
        "stability":{"span":[4,10],"area":zoom},
        "profile":{"frame":8,"area":zoom,"axis":"y"},
        "border-safe":{"frame":8,"area":zoom,"radius":4},
        "reshape":{"asset":matte,"area":source,"turns":1,"padding":11,"target_width":250},
        "disk-mask":{"asset":matte,"area":source,"circles":[{"point":[46,106],"radius":10}]},
        "material":{"asset":matte,"area":source,"tile":21},
        "stencils":{"asset":matte,"other_asset":raise_asset,"area":source,"dx":7,"dy":-1},
        "palette-contact":{"asset":matte,"other_asset":raise_asset,"target_width":180},
        "print-layout":{"frame":8,"area":stage,"dpi":110,"width_mm":72,"copies":3},
        "halftone":{"asset":matte,"area":source,"pitch":5},
        "print-tones":{"frame":8,"area":strip},
    }
