from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
import hashlib
from io import BytesIO
import json
from pathlib import PurePosixPath
import re
from zipfile import BadZipFile, ZipFile

from .model import Scene, StudioError, choice, document, label, list_value, token, whole
from .pixels import MAX_UPLOAD, open_source, pixel_bytes
from .takes import _shoot_stamp
from .store import CLIP_KINDS, MAX_SOURCES, ORIGIN_KINDS, Shot, asset_name, compact, identifier, stamp


MAX_ARCHIVE_BYTES = 145 * 1024 * 1024
MANIFEST_BYTES = 450_000
DIGEST = re.compile("[a-f0-9]{64}\\Z")
FORMAT = "stagesplice-source-bundle/v1"


@dataclass(frozen=True)
class Candidate:
    id: str
    path: str
    filename: str
    parent: str | None
    kind: str
    origin: str
    sha: str
    bytes: int
    profile: str
    width: int
    height: int
    format: str

    @classmethod
    def parse(cls, row):
        row = document(row,"source index")
        source_id=token(row.get("id"),"packed image ID")
        route=label(row.get("path"),"packed image path",300)
        path=PurePosixPath(route)
        if (route != path.as_posix() or len(path.parts)!=3 or path.parts[:2]!=("sources",source_id)
                or "\\" in route or path.name in ("", ".", "..")):
            raise StudioError("The bundle contains an unexpected source path")
        parent=token(row.get("parent"),"parent image ID") if row.get("parent") is not None else None
        kind=row.get("kind")
        origin=row.get("origin")
        if kind not in CLIP_KINDS or origin not in ORIGIN_KINDS:
            raise StudioError("The bundle contains an unknown source type")
        if (origin=="derived") != (parent is not None):
            raise StudioError("A working image must have its original source in the bundle")
        sha=row.get("sha256")
        if not isinstance(sha,str) or not DIGEST.fullmatch(sha):
            raise StudioError("Invalid source digest in the bundle")
        limit=whole(row.get("original_bytes"),"packed original bytes",1,MAX_UPLOAD)
        width=whole(row.get("width"),"packed image width",1,8192)
        height=whole(row.get("height"),"packed image height",1,8192)
        fmt=row.get("format")
        if fmt not in ("JPEG","PNG","TIFF","WEBP"):
            raise StudioError("The bundle contains an unsupported image format")
        profile=row.get("profile")
        if profile not in ("assumed-srgb","converted-to-srgb"):
            raise StudioError("The source profile is not recognized")
        return cls(source_id,route,asset_name(row.get("name") or path.name),
                   parent,kind,origin,sha,limit,profile,width,height,fmt)


@dataclass(frozen=True)
class ValidatedBundle:
    scene: Scene
    items: tuple[Candidate, ...]
    originals: dict[str, bytes]
    notes: tuple[dict,...]
    plans: tuple[dict,...] = ()


def _manifest(archive, paths):
    article=paths.get("stagesplice.json")
    if article is None or article.file_size > MANIFEST_BYTES:
        raise StudioError("A source bundle needs a small stagesplice.json index")
    try:
        index=document(json.loads(archive.read(article)), "source bundle index")
    except (UnicodeError,ValueError) as error:
        raise StudioError("The source bundle index is damaged") from error
    if index.get("format") != FORMAT:
        raise StudioError("This file is not a StageSplice source bundle")
    return index


def _order(entries):
    source_ids={item.id:item for item in entries}
    if len(source_ids)!=len(entries):
        raise StudioError("The bundle contains duplicate image IDs")
    children=defaultdict(list)
    roots=deque()
    for item in entries:
        if item.parent is None:
            roots.append(item)
            continue
        if item.parent not in source_ids:
            raise StudioError("A source parent is missing from the bundle")
        children[item.parent].append(item)
    pending=[]
    while roots:
        current=roots.popleft()
        pending.append(current)
        roots.extend(children[current.id])
    if len(pending)!=len(entries):
        raise StudioError("The bundle has a circular working-copy chain")
    return pending


def _read_source(archive, member, candidate):
    if member.file_size!=candidate.bytes or member.flag_bits & 1:
        raise StudioError("A source file's size or encoding does not match its index")
    if member.file_size>MAX_UPLOAD:
        raise StudioError("An original exceeds 18 MiB in the bundle")
    data=archive.read(member)
    if len(data)!=candidate.bytes or candidate.sha!=hashlib.sha256(data).hexdigest():
        raise StudioError("An original in the bundle failed its content hash")
    image, meta=open_source(data)
    actual=(image.width,image.height,meta["format"],meta["profile"])
    expected=(candidate.width,candidate.height,candidate.format,candidate.profile)
    if actual!=expected:
        raise StudioError("A decoded original's size or profile differs from its index")
    return data


def _safe_slates(raw, entries):
    known = {candidate.id:candidate for candidate in entries}
    slates = list_value(raw or [],"bundled slates",12)
    names=set()
    result=[]
    for slate in slates:
        take=document(slate,"bundled slate")
        name=label(take.get("name"),"bundled slate name",48)
        if not name or name in names:
            raise StudioError("Each capture slate must carry a distinct name")
        names.add(name)
        frame_index=set()
        capture_ids=set()
        entries=[]
        for value in list_value(take.get("frames",[]),"bundled captures",120,1):
            record=document(value,"bundled capture")
            original=whole(record.get("original_frame"),"bundled frame number",1,100_000)
            item=known.get(record.get("asset"))
            if (original in frame_index or item is None or item.id in capture_ids or item.origin=="derived"):
                raise StudioError("The capture slate refers to a missing or repeated original")
            capture_ids.add(item.id)
            frame_index.add(original)
            proof=record.get("proof",False)
            if not isinstance(proof,bool):
                raise StudioError("A slate verification state must be true or false")
            entries.append({
                "asset":item.id, "original_frame":original, "proof":proof,
                "note":label(record.get("note"),"bundled capture note",140),
                "time":_shoot_stamp(record.get("time")),
            })
        entries.sort(key=lambda element:element["original_frame"])
        result.append({"name":name,"setup":label(take.get("setup"),"bundled setup",80,"Unmarked camera"),
                       "frames":entries})
    return tuple(result)


def _safe_plans(raw):
    plans = list_value(raw or [],"bundled plans",12)
    names = set()
    result = []
    for plan in plans:
        plan = document(plan,"bundled plan")
        name = label(plan.get("name"),"bundled plan name",48)
        if not name or name in names:
            raise StudioError("Each join plan must carry a distinct name")
        names.add(name)
        keep = choice(plan.get("keep"),"bundled plan style",("keep","compact"),"keep")
        span = list_value(plan.get("span"),"bundled plan span",2,2)
        first = whole(span[0],"plan span start",1,100_000)
        last = whole(span[1],"plan span end",first,100_000)
        sections = []
        for row in list_value(plan.get("sections",[]),"plan sections",64):
            row = document(row,"plan section")
            take = label(row.get("take"),"plan section take",48)
            if not take:
                raise StudioError("A plan section needs its take name")
            low = whole(row.get("first"),"plan first original",1,100_000)
            high = whole(row.get("last"),"plan last original",low,100_000)
            start = whole(row.get("start"),"plan section start",first,last)
            if start + (high-low) > last:
                raise StudioError("A plan section reaches past the plan span")
            sections.append({"take":take,"setup":label(row.get("setup"),"plan section setup",80,"Unmarked camera"),
                             "first":low,"last":high,"start":start})
        retake = []
        for row in list_value(plan.get("retake",[]),"plan retake runs",240):
            pair = list_value(row,"plan retake run",2,2)
            start = whole(pair[0],"retake run start",first,last)
            retake.append([start,whole(pair[1],"retake run end",start,last)])
        result.append({"name":name,"keep":keep,"span":[first,last],"sections":sections,
                       "retake":retake,
                       "covered":whole(plan.get("covered",0),"plan covered",0,100_000),
                       "sessions":whole(plan.get("sessions",0),"plan sessions",0,100_000),
                       "witness":document(plan.get("witness") or {},"plan witness")})
    return tuple(result)


def read_archive(raw):
    if not raw or len(raw)>MAX_ARCHIVE_BYTES:
        raise StudioError("Choose a source bundle under 145 MiB")
    try:
        with ZipFile(BytesIO(raw),"r") as archive:
            records=archive.infolist()
            if not 1<=len(records)<=MAX_SOURCES+1:
                raise StudioError("The bundle contains too many indexed files")
            paths={item.filename:item for item in records}
            if len(paths)!=len(records) or any(member.is_dir() for member in records):
                raise StudioError("The bundle contains duplicate names or extra folder items")
            index=_manifest(archive,paths)
            scene=Scene.parse(index.get("scene"))
            entries=_order([Candidate.parse(row) for row in list_value(index.get("sources"),"bundle sources",MAX_SOURCES)])
            slates=_safe_slates(index.get("takes"),entries)
            plans=_safe_plans(index.get("plans"))
            entry_paths={item.path for item in entries}
            if len(entry_paths)!=len(entries) or set(paths)-{"stagesplice.json"}!=entry_paths:
                raise StudioError("The files in the archive do not match the source index")
            if sum(member.file_size for member in records)>MAX_ARCHIVE_BYTES:
                raise StudioError("The decoded archive exceeds 145 MiB")
            if not scene.asset_ids().issubset({item.id for item in entries}):
                raise StudioError("A stage layer uses an unlisted source")
            payload={item.id:_read_source(archive,paths[item.path],item) for item in entries}
            return ValidatedBundle(scene,tuple(entries),payload,slates,plans)
    except StudioError:
        raise
    except (BadZipFile,RuntimeError,OSError,TypeError,KeyError,NotImplementedError) as error:
        raise StudioError("The selected source bundle cannot be read") from error


def _remap_scene(scene, images, requested_name):
    raw=scene.to_dict()
    raw["name"]=requested_name
    for layer in raw["layers"]:
        for row in layer["keys"]:
            if row["asset"] is not None:
                row["asset"]=images[row["asset"]]
    return Scene.parse(raw)


def _write_source(studio, candidate, bytes_read):
    normal_path=studio.image_path(candidate.sha,"normal")
    if not normal_path.exists():
        image,_=open_source(bytes_read)
        studio._write_bytes(normal_path,pixel_bytes(image))
    studio._write_bytes(studio.image_path(candidate.sha,"original"),bytes_read)


def import_archive(studio, payload, requested_name=None):
    archive=read_archive(payload)
    source_ids={item.id:identifier("image") for item in archive.items}
    shot_id=identifier("shot")
    clock=stamp()
    name=label(requested_name,"restored shot name",100,("Imported "+archive.scene.name)[:100])
    scene=_remap_scene(archive.scene,source_ids,name)
    serialized=compact(scene.to_dict())
    with studio.connection(write=True) as conn:
        conn.execute("INSERT INTO shots VALUES (?, 1, ?, ?, ?)",(shot_id,clock,clock,serialized))
        conn.execute("INSERT INTO history VALUES (?, 1, ?, ?)",(shot_id,clock,serialized))
        for item in archive.items:
            parent=source_ids[item.parent] if item.parent else None
            new_id=source_ids[item.id]
            data=archive.originals[item.id]
            _write_source(studio,item,data)
            conn.execute(
                """
                INSERT INTO assets (id,shot_id,name,width,height,origin,kind,sha256,original_bytes,
                    profile,source_format,created,parent) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (new_id,shot_id,item.filename,item.width,item.height,item.origin,item.kind,item.sha,
                 item.bytes,item.profile,item.format,clock,parent),
            )
        for slate in archive.notes:
            frames=[{**entry,"asset":source_ids[entry["asset"]]} for entry in slate["frames"]]
            conn.execute("INSERT INTO markers VALUES (?, ?, ?, ?)",
                         (shot_id,"Take • "+slate["name"],compact({**slate,"frames":frames}),clock))
        for plan in archive.plans:
            conn.execute("INSERT INTO markers VALUES (?, ?, ?, ?)",
                         (shot_id,"Plan • "+plan["name"],compact(plan),clock))
    return Shot(shot_id,1,clock,clock,scene)


def select_slates(context, selected_ids):
    from .takes import saved_take_markers
    selected=[]
    dropped=[]
    for slate in saved_take_markers(context):
        retained=[entry for entry in slate["frames"] if entry["asset"] in selected_ids]
        if retained:
            stored={key:slate[key] for key in ("name","setup")}
            selected.append({**stored,"frames":retained})
        if len(retained)!=len(slate["frames"]):
            dropped.append({"name":slate["name"],"sources_not_exported":len(slate["frames"])-len(retained)})
    return selected,dropped
