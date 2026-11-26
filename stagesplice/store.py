from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from uuid import uuid4

from .model import Conflict, Missing, Scene, StudioError, document, label, token
from .pixels import load_rgba, open_source, pixel_bytes


MAX_SOURCE_BYTES = 300 * 1024 * 1024
MAX_SOURCES = 144
MAX_HISTORY = 28
CLIP_KINDS = ("backdrop", "cutout", "reference", "capture")
ORIGIN_KINDS = ("camera", "synthetic", "derived")


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def identifier(prefix):
    return prefix + "_" + uuid4().hex


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def asset_name(original):
    path = str(original).replace("\\", "/")
    return label(path.rsplit("/", 1)[-1], "file name", 160, "image.png")


@dataclass(frozen=True)
class Asset:
    key: str
    shot_id: str
    name: str
    width: int
    height: int
    origin: str
    kind: str
    sha256: str
    original_bytes: int
    profile: str
    source_format: str
    created: str
    parent: str | None

    @classmethod
    def from_row(cls, row):
        return cls(
            key=row["id"],
            shot_id=row["shot_id"],
            name=row["name"],
            width=row["width"],
            height=row["height"],
            origin=row["origin"],
            kind=row["kind"],
            sha256=row["sha256"],
            original_bytes=row["original_bytes"],
            profile=row["profile"],
            source_format=row["source_format"],
            created=row["created"],
            parent=row["parent"],
        )

    def as_dict(self):
        return dict(
            id=self.key, shot_id=self.shot_id, name=self.name, width=self.width,
            height=self.height, origin=self.origin, kind=self.kind, sha256=self.sha256,
            original_bytes=self.original_bytes, profile=self.profile, format=self.source_format,
            created=self.created, parent=self.parent,
        )


@dataclass(frozen=True)
class Shot:
    id: str
    revision: int
    created: str
    updated: str
    scene: Scene

    @classmethod
    def from_row(cls, row):
        return cls(row["id"], row["revision"], row["created"], row["updated"],
                   Scene.parse(json.loads(row["scene"])))

    def as_dict(self):
        return dict(id=self.id, revision=self.revision, created=self.created, updated=self.updated,
                    scene=self.scene.to_dict())


class Studio:
    def __init__(self, directory):
        self.root = Path(directory).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.images = self.root / "images"
        self.images.mkdir(exist_ok=True)
        self.db = self.root / "studio.sqlite3"
        with self.connection(write=True) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS shots (
                    id TEXT PRIMARY KEY,
                    revision INTEGER NOT NULL,
                    created TEXT NOT NULL,
                    updated TEXT NOT NULL,
                    scene TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS assets (
                    id TEXT PRIMARY KEY,
                    shot_id TEXT NOT NULL REFERENCES shots(id) ON DELETE CASCADE,
                    name TEXT NOT NULL,
                    width INTEGER NOT NULL,
                    height INTEGER NOT NULL,
                    origin TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    original_bytes INTEGER NOT NULL,
                    profile TEXT NOT NULL,
                    source_format TEXT NOT NULL,
                    created TEXT NOT NULL,
                    parent TEXT REFERENCES assets(id) ON DELETE RESTRICT
                );
                CREATE INDEX IF NOT EXISTS assets_by_shot ON assets(shot_id, created);
                CREATE TABLE IF NOT EXISTS history (
                    shot_id TEXT NOT NULL REFERENCES shots(id) ON DELETE CASCADE,
                    revision INTEGER NOT NULL,
                    recorded TEXT NOT NULL,
                    scene TEXT NOT NULL,
                    PRIMARY KEY (shot_id, revision)
                );
                CREATE TABLE IF NOT EXISTS markers (
                    shot_id TEXT NOT NULL REFERENCES shots(id) ON DELETE CASCADE,
                    name TEXT NOT NULL,
                    content TEXT NOT NULL,
                    modified TEXT NOT NULL,
                    PRIMARY KEY (shot_id, name)
                );
                """
            )

    @contextmanager
    def connection(self, *, write=False):
        conn = sqlite3.connect(self.db, timeout=12)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA journal_mode=WAL")
        try:
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def image_path(self, sha, mode):
        if mode not in ("original", "normal"):
            raise StudioError("Unknown image representation")
        return self.images / sha[:2] / f"{sha}.{mode}"

    def _write_bytes(self, name, raw):
        name.parent.mkdir(exist_ok=True)
        if name.exists():
            return
        fd, temp = tempfile.mkstemp(prefix="stage-", dir=name.parent)
        try:
            with os.fdopen(fd, "wb") as output:
                output.write(raw)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temp, name)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)

    def _shot(self, conn, shot_id):
        key = token(shot_id, "shot ID")
        row = conn.execute("SELECT * FROM shots WHERE id=?", (key,)).fetchone()
        if row is None:
            raise Missing("That shot is missing")
        return Shot.from_row(row)

    def shot(self, shot_id):
        with self.connection() as conn:
            return self._shot(conn, shot_id)

    def list_shots(self):
        with self.connection() as conn:
            rows = conn.execute(
                """
                SELECT s.*, COUNT(a.id) AS asset_count
                FROM shots s LEFT JOIN assets a ON s.id=a.shot_id
                GROUP BY s.id ORDER BY s.updated DESC, s.id DESC
                """
            ).fetchall()
        return [{"id":row["id"], "name":json.loads(row["scene"])["name"],
                 "revision":row["revision"], "updated":row["updated"],
                 "asset_count":row["asset_count"]} for row in rows]

    def create(self, raw):
        scene = Scene.parse(raw)
        if scene.asset_ids():
            raise StudioError("Add source images after creating the shot")
        key = identifier("shot")
        clock = stamp()
        value = compact(scene.to_dict())
        with self.connection(write=True) as conn:
            conn.execute("INSERT INTO shots VALUES (?, 1, ?, ?, ?)", (key, clock, clock, value))
            conn.execute("INSERT INTO history VALUES (?, 1, ?, ?)", (key, clock, value))
        return Shot(key, 1, clock, clock, scene)

    def _validate_assets(self, conn, shot_id, scene):
        requested = scene.asset_ids()
        owned = {row[0] for row in conn.execute("SELECT id FROM assets WHERE shot_id=?", (shot_id,))}
        if requested - owned:
            raise StudioError("The scene refers to an image outside the current shot")

    def save(self, shot_id, expected_revision, raw):
        scene = Scene.parse(raw)
        with self.connection(write=True) as conn:
            shot = self._shot(conn, shot_id)
            if shot.revision != expected_revision:
                raise Conflict("The shot changed. Reopen it before saving.")
            self._validate_assets(conn, shot_id, scene)
            old_layers = {layer.id:layer for layer in shot.scene.layers}
            new_layers = {layer.id:layer for layer in scene.layers}
            for layer_id, layer in old_layers.items():
                other = new_layers.get(layer_id)
                if layer.locked and (other is None or other.keys != layer.keys):
                    raise Conflict(f"Unlock {layer.name} before changing its keys")
            return self._commit(conn, shot, scene)

    def _commit(self, conn, shot, scene):
        clock = stamp()
        next_revision = shot.revision + 1
        serialized = compact(scene.to_dict())
        conn.execute("UPDATE shots SET revision=?, updated=?, scene=? WHERE id=?",
                     (next_revision, clock, serialized, shot.id))
        conn.execute("INSERT INTO history VALUES (?, ?, ?, ?)",
                     (shot.id, next_revision, clock, serialized))
        conn.execute("DELETE FROM history WHERE shot_id=? AND revision<=?",
                     (shot.id, next_revision - MAX_HISTORY))
        # Saved inspector results are tied to their source revision.
        return Shot(shot.id, next_revision, shot.created, clock, scene)

    def history(self, shot_id):
        with self.connection() as conn:
            self._shot(conn, shot_id)
            rows = conn.execute(
                "SELECT revision, recorded, scene FROM history WHERE shot_id=? ORDER BY revision DESC",
                (shot_id,),
            ).fetchall()
        return [{"revision":row["revision"], "recorded":row["recorded"],
                 "name":json.loads(row["scene"])["name"]} for row in rows]

    def restore(self, shot_id, revision, expected_revision):
        with self.connection(write=True) as conn:
            shot = self._shot(conn, shot_id)
            if shot.revision != expected_revision:
                raise Conflict("The shot changed. Reopen it before restoring.")
            row = conn.execute("SELECT scene FROM history WHERE shot_id=? AND revision=?",
                               (shot_id, revision)).fetchone()
            if row is None:
                raise Missing("That saved revision is missing")
            scene = Scene.parse(json.loads(row[0]))
            self._validate_assets(conn, shot_id, scene)
            return self._commit(conn, shot, scene)

    def _asset(self, conn, shot_id, asset_id):
        row = conn.execute("SELECT * FROM assets WHERE shot_id=? AND id=?",
                           (shot_id, token(asset_id, "asset ID"))).fetchone()
        if row is None:
            raise Missing("That source image is missing from this shot")
        return Asset.from_row(row)

    def asset(self, shot_id, asset_id):
        with self.connection() as conn:
            return self._asset(conn, shot_id, asset_id)

    def assets(self, shot_id):
        with self.connection() as conn:
            self._shot(conn, shot_id)
            rows = conn.execute("SELECT * FROM assets WHERE shot_id=? ORDER BY created, rowid",
                                (shot_id,)).fetchall()
        return [Asset.from_row(row) for row in rows]

    def import_asset(self, shot_id, filename, raw, *, origin="camera", kind="cutout", parent=None):
        if kind not in CLIP_KINDS or origin not in ORIGIN_KINDS:
            raise StudioError("Unknown source role")
        if (origin == "derived") != (parent is not None):
            raise StudioError("A derived image requires a parent source")
        name = asset_name(filename)
        image, meta = open_source(raw)
        sha = hashlib.sha256(raw).hexdigest()
        key = identifier("image")
        with self.connection(write=True) as conn:
            self._shot(conn, shot_id)
            if parent is not None:
                self._asset(conn, shot_id, parent)
            count, size = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(original_bytes), 0) FROM assets WHERE shot_id=?",
                (shot_id,),
            ).fetchone()
            if count >= MAX_SOURCES or size + len(raw) > MAX_SOURCE_BYTES:
                raise StudioError("This shot exceeds its 144-image or 300 MiB source limit")
            self._write_bytes(self.image_path(sha, "original"), raw)
            self._write_bytes(self.image_path(sha, "normal"), pixel_bytes(image))
            conn.execute(
                """
                INSERT INTO assets (id,shot_id,name,width,height,origin,kind,sha256,original_bytes,
                    profile,source_format,created,parent)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (key, shot_id, name, meta["width"], meta["height"], origin, kind, sha, len(raw),
                 meta["profile"], meta["format"], stamp(), parent),
            )
            return self._asset(conn, shot_id, key)

    def normalized(self, asset):
        try:
            return load_rgba(self.image_path(asset.sha256, "normal"))
        except FileNotFoundError as error:
            raise Missing("The saved working image is missing") from error

    def original(self, asset):
        path = self.image_path(asset.sha256, "original")
        if not path.is_file():
            raise Missing("The source file is missing")
        return path

    def rename_source(self, shot_id, asset_id, value):
        name = asset_name(value)
        with self.connection(write=True) as conn:
            asset = self._asset(conn, shot_id, asset_id)
            conn.execute("UPDATE assets SET name=? WHERE id=?", (name, asset.key))
            return self._asset(conn, shot_id, asset.key)

    def remove_source(self, shot_id, asset_id):
        with self.connection(write=True) as conn:
            shot = self._shot(conn, shot_id)
            asset = self._asset(conn, shot_id, asset_id)
            if asset_id in shot.scene.asset_ids():
                raise Conflict("Remove this source from the active shot before removing it from the library")
            used_as_parent = conn.execute("SELECT 1 FROM assets WHERE parent=?", (asset_id,)).fetchone()
            if used_as_parent:
                raise Conflict("This source is the parent of a working copy")
            for row in conn.execute("SELECT scene FROM history WHERE shot_id=?", (shot_id,)):
                if asset_id in Scene.parse(json.loads(row[0])).asset_ids():
                    raise Conflict("A recent shot revision still uses this source")
            conn.execute("DELETE FROM assets WHERE id=?", (asset_id,))
        # Content is retained on disk because other shots may refer to these exact bytes.
        return asset

    def saved_markers(self, shot_id):
        with self.connection() as conn:
            self._shot(conn, shot_id)
            rows = conn.execute("SELECT * FROM markers WHERE shot_id=? ORDER BY name", (shot_id,))
            return [{"name":row["name"], "values":json.loads(row["content"]), "modified":row["modified"]}
                    for row in rows]

    def save_marker(self, shot_id, key, value):
        key = label(key, "marker name", 64)
        if not key:
            raise StudioError("Enter a marker name")
        data = compact(document(value, "marker input"))
        if len(data.encode("utf-8")) > 40_000:
            raise StudioError("The marker exceeds 40 KiB")
        with self.connection(write=True) as conn:
            shot = self._shot(conn, shot_id)
            existing = conn.execute("SELECT 1 FROM markers WHERE shot_id=? AND name=?", (shot_id, key))
            if not existing.fetchone():
                count, = conn.execute("SELECT COUNT(*) FROM markers WHERE shot_id=?", (shot_id,)).fetchone()
                if count >= 90:
                    raise StudioError("A shot can retain up to 90 markers")
            conn.execute(
                """
                INSERT INTO markers VALUES (?, ?, ?, ?)
                ON CONFLICT(shot_id,name) DO UPDATE SET content=excluded.content, modified=excluded.modified
                """,
                (shot_id, key, data, stamp()),
            )
        return {"name":key, "values":value, "source_revision":shot.revision}

    def remove_marker(self, shot_id, key):
        with self.connection(write=True) as conn:
            self._shot(conn, shot_id)
            deleted = conn.execute("DELETE FROM markers WHERE shot_id=? AND name=?",
                                   (shot_id, key)).rowcount
            if not deleted:
                raise Missing("That saved marker is missing")
