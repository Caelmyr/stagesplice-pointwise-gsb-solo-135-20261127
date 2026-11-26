from __future__ import annotations

from base64 import b64encode
from collections import Counter
from io import BytesIO
from pathlib import Path
import os

from flask import Flask, Response, abort, jsonify, request, send_file, send_from_directory
from werkzeug.exceptions import RequestEntityTooLarge

from . import archive, demo, representatives, takes
from .composite import RenderContext, TileCache
from .exports import DOWNLOADS, usable_name
from .model import Box, Conflict, Missing, RepSpan, StudioError, choice, document, label, whole
from .pixels import MAX_UPLOAD, down_fitted, pixel_bytes
from .store import CLIP_KINDS, Studio
from .toolset import asset_transform, descriptors, run_tool


ROOT = Path(__file__).resolve().parents[1]


def _rounded(result):
    if "image" not in result:
        return result
    image = result.pop("image")
    preview = down_fitted(image,1000,850)
    result["original_dimensions"]=[image.shape[1],image.shape[0]]
    result["preview"]="data:image/png;base64,"+b64encode(pixel_bytes(preview)).decode("ascii")
    return result


def _input(required=True):
    value=request.get_json(silent=True)
    if value is None and not required and not request.data:
        return {}
    return document(value,"request body")


def _serial_shot(studio,shot):
    rows=studio.assets(shot.id)
    return {
        "shot":shot.as_dict(),
        "assets":[asset.as_dict() for asset in rows],
        "counts":dict(Counter(asset.kind for asset in rows)),
    }


def _frame_asset(context,asset_id,max_width):
    asset=context.asset(asset_id)
    image=context.source(asset)
    output=down_fitted(image,max_width,max_width)
    return Response(pixel_bytes(output),mimetype="image/png",headers={
        "Cache-Control":"private, max-age=3600",
        "X-Source-Width":str(asset.width),
        "X-Source-Height":str(asset.height),
    })


def create_app(directory=None):
    app=Flask(__name__,static_folder=None)
    app.config.update(MAX_CONTENT_LENGTH=MAX_UPLOAD+128*1024,JSON_SORT_KEYS=False)
    studio=Studio(directory or os.environ.get("STAGESPLICE_DATA") or ROOT/".local")
    cache=TileCache()
    app.extensions["studio"]=studio
    app.extensions["render_cache"]=cache

    def context(shot_id):
        shot=studio.shot(shot_id)
        return RenderContext(studio,shot,cache)

    @app.after_request
    def headers(response):
        response.headers["X-Content-Type-Options"]="nosniff"
        return response

    @app.errorhandler(StudioError)
    def studio_error(error):
        status=404 if isinstance(error,Missing) else 409 if isinstance(error,Conflict) else 400
        return jsonify(error=str(error)),status

    @app.errorhandler(RequestEntityTooLarge)
    def upload_size(error):
        return jsonify(error="This file exceeds the upload limit for the selected operation"),413

    @app.get("/")
    def home():
        return send_from_directory(ROOT/"web","index.html")

    @app.get("/ui/<path:filename>")
    def site_assets(filename):
        return send_from_directory(ROOT/"web",filename,max_age=120)

    @app.get("/api/health")
    def health():
        with studio.connection() as conn:
            conn.execute("SELECT id FROM shots LIMIT 1").fetchall()
        return jsonify(status="ok",product="StageSplice",studio_schema=1)

    @app.get("/api/tools")
    def available_tools():
        return jsonify(tools=descriptors())

    @app.get("/api/shots")
    def shots():
        return jsonify(shots=studio.list_shots())

    @app.post("/api/shots")
    def create():
        return jsonify(_serial_shot(studio,studio.create(_input()))),201

    @app.post("/api/archive")
    def restore_archive():
        request.max_content_length=archive.MAX_ARCHIVE_BYTES+128*1024
        source=request.files.get("file")
        if source is None:
            raise StudioError("Choose a StageSplice source bundle")
        shot=archive.import_archive(studio,source.stream.read(archive.MAX_ARCHIVE_BYTES+1),request.form.get("name"))
        return jsonify(_serial_shot(studio,shot)),201

    @app.post("/api/demo")
    def opening_demo():
        shot=demo.install(studio,cache)
        result=_serial_shot(studio,shot)
        result["presets"]=demo.presets(shot,studio.assets(shot.id))
        return jsonify(result),201

    @app.get("/api/shots/<shot_id>")
    def open_shot(shot_id):
        shot=studio.shot(shot_id)
        result=_serial_shot(studio,shot)
        result["presets"]=demo.presets(shot,studio.assets(shot.id))
        return jsonify(result)

    @app.put("/api/shots/<shot_id>")
    def save(shot_id):
        results=_input()
        current=whole(results.get("revision"),"opened revision",1,1_000_000)
        shot=studio.save(shot_id,current,results.get("scene"))
        return jsonify(_serial_shot(studio,shot))

    @app.get("/api/shots/<shot_id>/history")
    def revisions(shot_id):
        return jsonify(revisions=studio.history(shot_id))

    @app.post("/api/shots/<shot_id>/history/<int:revision>")
    def reopen_revision(shot_id,revision):
        results=_input()
        current=whole(results.get("revision"),"opened revision",1,1_000_000)
        shot=studio.restore(shot_id,revision,current)
        return jsonify(_serial_shot(studio,shot))

    @app.get("/api/shots/<shot_id>/image/<asset_id>")
    def source_cube(shot_id,asset_id):
        width=whole(request.args.get("width"),"preview width",32,2048,1000)
        return _frame_asset(context(shot_id),asset_id,width)

    @app.get("/api/shots/<shot_id>/source/<asset_id>")
    def source_copy(shot_id,asset_id):
        asset=studio.asset(shot_id,asset_id)
        mime={"PNG":"image/png","JPEG":"image/jpeg","TIFF":"image/tiff","WEBP":"image/webp"}[asset.source_format]
        return send_file(studio.original(asset),mimetype=mime,as_attachment=True,
                         download_name=asset.name,conditional=True)

    @app.post("/api/shots/<shot_id>/assets")
    def add_source(shot_id):
        source=request.files.get("file")
        if source is None:
            raise StudioError("Choose an original image")
        kind=choice(request.form.get("kind"),"source role",CLIP_KINDS,"cutout")
        asset=studio.import_asset(shot_id,source.filename,source.stream.read(MAX_UPLOAD+1),kind=kind)
        return jsonify(asset=asset.as_dict()),201

    @app.patch("/api/shots/<shot_id>/assets/<asset_id>")
    def name_source(shot_id,asset_id):
        result=studio.rename_source(shot_id,asset_id,_input().get("name"))
        return jsonify(asset=result.as_dict())

    @app.delete("/api/shots/<shot_id>/assets/<asset_id>")
    def forget_source(shot_id,asset_id):
        studio.remove_source(shot_id,asset_id)
        return "",204

    @app.get("/api/shots/<shot_id>/frame/<int:frame>/image")
    def frame_image(shot_id,frame):
        state=context(shot_id)
        frame=state.scene.frame(frame)
        requested_rect=request.args.get("area")
        area=None
        if requested_rect is not None:
            parts=requested_rect.split(",")
            if len(parts)!=4:
                raise StudioError("Send left, top, width and height")
            area=Box.parse(dict(zip(("x","y","width","height"),parts)),state.scene.extent)
        max_side=whole(request.args.get("width"),"preview size",32,2048,1500)
        layer=request.args.get("layer")
        only=()
        if layer:
            state.scene.layer(layer)
            only=(layer,)
        pixels=state.render(frame,area,only=only).image
        result=down_fitted(pixels,max_side,max_side)
        return Response(pixel_bytes(result),mimetype="image/png",
                        headers={"Cache-Control":"no-store","X-Shot-Revision":str(state.shot.revision)})

    @app.get("/api/shots/<shot_id>/frame/<int:frame>/metadata")
    def frame_info(shot_id,frame):
        state=context(shot_id)
        frame=state.scene.frame(frame)
        return jsonify(state.frame_metadata(frame))

    @app.post("/api/shots/<shot_id>/inspect/<key>")
    def inspect(shot_id,key):
        state=context(shot_id)
        return jsonify(_rounded(run_tool(state,key,_input())))

    def _plan_representatives(shot_id):
        state=context(shot_id)
        return jsonify(_rounded(representatives.plan_representatives(state,_input())))

    app.add_url_rule("/api/shots/<shot_id>/representatives/plan","rep_plan",
                     _plan_representatives,methods=["POST"])
    app.add_url_rule("/api/shots/<shot_id>/representative-plans","rep_plan_plural",
                     _plan_representatives,methods=["POST"])
    app.add_url_rule("/api/shots/<shot_id>/crop-plans","crop_plan_alias",
                     _plan_representatives,methods=["POST"])
    app.add_url_rule("/api/shots/<shot_id>/rep-plans","rep_plan_alias",
                     _plan_representatives,methods=["POST"])
    app.add_url_rule("/api/shots/<shot_id>/stencils/plan","stencil_plan_alias",
                     _plan_representatives,methods=["POST"])

    @app.post("/api/shots/<shot_id>/representatives/evaluate")
    def evaluate_representative(shot_id):
        state=context(shot_id)
        return jsonify(representatives.evaluate_swap(state,_input()))

    def _apply_representative(shot_id):
        raw=_input()
        state=context(shot_id)
        report=representatives.evaluate_swap(state,raw)
        if not report.get("ok"):
            # Evidence / coverage failure: the original film is retained.
            payload=_serial_shot(studio,state.shot)
            payload.update(report)
            return jsonify(payload),200
        scene=state.shot.scene
        layer=scene.layer(raw.get("layer",raw.get("layer_id")))
        span=RepSpan.parse(raw,scene.first,scene.last,layer=layer.id)
        new_scene=representatives.append_span(scene,span)
        expected=raw.get("revision",state.shot.revision)
        saved=studio.save(shot_id,whole(expected,"opened revision",1,1_000_000),
                         new_scene.to_dict())
        payload=_serial_shot(studio,saved)
        report.update(adopted=True,changed=True,kept_original=False,revision=saved.revision)
        payload.update(report)
        return jsonify(payload),200

    app.add_url_rule("/api/shots/<shot_id>/representatives/apply","rep_apply",
                     _apply_representative,methods=["POST"])
    app.add_url_rule("/api/shots/<shot_id>/representative-spans","rep_spans_alias",
                     _apply_representative,methods=["POST"])
    app.add_url_rule("/api/shots/<shot_id>/rep-spans","rep_span_short_alias",
                     _apply_representative,methods=["POST"])
    app.add_url_rule("/api/shots/<shot_id>/representatives","rep_apply_collection",
                     _apply_representative,methods=["POST"])
    app.add_url_rule("/api/shots/<shot_id>/swaps","swap_apply_alias",
                     _apply_representative,methods=["POST"])
    app.add_url_rule("/api/shots/<shot_id>/source-swaps","source_swap_alias",
                     _apply_representative,methods=["POST"])
    app.add_url_rule("/api/shots/<shot_id>/adopt-representative","adopt_rep_alias",
                     _apply_representative,methods=["POST"])

    @app.post("/api/shots/<shot_id>/representatives/remove")
    def remove_representative(shot_id):
        raw=_input()
        shot=studio.shot(shot_id)
        new_scene,removed=representatives.remove_spans(
            shot.scene, layer_id=raw.get("layer",raw.get("layer_id")),
            span_id=raw.get("id",raw.get("span_id")),
            start=raw.get("start",raw.get("first")), end=raw.get("end",raw.get("last")))
        expected=raw.get("revision",shot.revision)
        saved=studio.save(shot_id,whole(expected,"opened revision",1,1_000_000),new_scene.to_dict())
        return jsonify({**_serial_shot(studio,saved),"removed":removed}),200

    @app.post("/api/shots/<shot_id>/working-copy/<key>")
    def work_copy(shot_id,key):
        state=context(shot_id)
        raw=_input()
        asset,result,summary=asset_transform(state,key,raw)
        fallback=f"{usable_name(asset.name.rsplit('.',1)[0])}-{key}.png"
        name=label(raw.get("name"),"working copy name",160,fallback)
        derived=studio.import_asset(shot_id,name,pixel_bytes(result),
                                    origin="derived",kind=asset.kind,parent=asset.key)
        return jsonify(asset=derived.as_dict(),summary=summary),201

    @app.get("/api/shots/<shot_id>/takes")
    def get_slates(shot_id):
        return jsonify(takes=takes.saved_take_markers(context(shot_id)))

    @app.post("/api/shots/<shot_id>/takes")
    def add_slate(shot_id):
        return jsonify(take=takes.save_take(context(shot_id),_input())),201

    @app.delete("/api/shots/<shot_id>/takes/<name>")
    def discard_slate(shot_id,name):
        studio.remove_marker(shot_id,takes.PREFIX+name)
        return "",204

    @app.get("/api/shots/<shot_id>/markers")
    def marker_list(shot_id):
        values=studio.saved_markers(shot_id)
        return jsonify(markers=[value for value in values if not value["name"].startswith(takes.PREFIX)])

    @app.post("/api/shots/<shot_id>/markers")
    def marker_save(shot_id):
        raw=_input()
        if str(raw.get("name","")).startswith(takes.PREFIX):
            raise StudioError("Use the capture slate to save a take")
        return jsonify(marker=studio.save_marker(shot_id,raw.get("name"),raw.get("values"))),201

    @app.delete("/api/shots/<shot_id>/markers/<name>")
    def marker_forget(shot_id,name):
        if name.startswith(takes.PREFIX):
            raise Missing("Marker not found")
        studio.remove_marker(shot_id,name)
        return "",204

    @app.post("/api/shots/<shot_id>/download/<kind>")
    def download(shot_id,kind):
        handler=DOWNLOADS.get(kind)
        if handler is None:
            abort(404)
        data,mime,name=handler(context(shot_id),_input(required=False))
        return send_file(BytesIO(data),mimetype=mime,as_attachment=True,download_name=name,max_age=0)

    return app
