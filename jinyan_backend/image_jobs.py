"""Persisted Seedream edits with owner-scoped results and safe restart behavior."""

import json
import logging
import time
from uuid import uuid4

from .media import IMAGE_LIMIT, MediaError, image_reference, inspect_image, reserve_space
from .seedance import ArkError
from .store import RequestConflict


LOG = logging.getLogger(__name__)
UNCERTAIN = "供应商是否已处理待核对。请先检查方舟用量，再决定是否重新提交。"


class ImageJobs:
    def __init__(self, store):
        self.store = store
        self.results = store.root / "image-results"

    def view(self, row):
        result = {key: row[key] for key in ("id", "operation", "state", "error", "created_at")}
        result["result_url"] = f"/api/images/jobs/{row['id']}/result" if row["state"] == "succeeded" else None
        result["profile"] = json.loads(row["spec"]).get("profile")
        return result

    def create(self, request_id, owner, operation, spec):
        text = json.dumps(spec, ensure_ascii=False, sort_keys=True)
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM image_jobs WHERE request_id=?", (request_id,)).fetchone()
            if row:
                if row["owner_id"] != owner or row["spec"] != text or row["operation"] != operation:
                    raise RequestConflict
                return self.view(row)
            pending = db.execute("""SELECT count(*) FROM image_jobs WHERE owner_id IS ?
                                    AND state IN ('queued','running')""", (owner,)).fetchone()[0]
            if pending >= 3:
                raise ValueError("已有 3 个素材任务在等待或处理中。")
            ident = uuid4().hex
            db.execute("""INSERT INTO image_jobs(id,request_id,owner_id,operation,spec,state,created_at)
                          VALUES (?,?,?,?,?,'queued',?)""", (ident, request_id, owner, operation, text, time.time()))
            return self.view(db.execute("SELECT * FROM image_jobs WHERE id=?", (ident,)).fetchone())

    def for_owner(self, owner, *, ident=None, operation=None):
        with self.store.connection() as db:
            row = db.execute("""SELECT * FROM image_jobs WHERE owner_id IS ? AND (? IS NULL OR id=?)
                              AND (? IS NULL OR operation=?) ORDER BY created_at DESC,id DESC LIMIT 1""",
                             (owner, ident, ident, operation, operation)).fetchone()
        return self.view(row) if row else None

    def history(self, owner, operation, state, offset, before=None):
        stamp, ident = before or (None, None)
        with self.store.connection() as db:
            rows = db.execute("""SELECT j.*, a.name AS source_name FROM image_jobs j LEFT JOIN assets a
                                  ON a.id=json_extract(j.spec,'$.assets[0]') AND a.owner_id IS j.owner_id
                                  WHERE j.owner_id IS ? AND (?='' OR j.operation=?) AND (?='' OR j.state=?)
                                  AND (? IS NULL OR (j.created_at,j.id)<(?,?))
                                  ORDER BY j.created_at DESC,j.id DESC LIMIT 25 OFFSET ?""",
                              (owner, operation, operation, state, state, stamp, stamp, ident, offset)).fetchall()
        page = rows[:24]
        last = page[-1] if len(rows) == 25 else None
        return {"items": [dict(self.view(row), source_name=row["source_name"]) for row in page],
                "next_offset": offset + 24 if last else None,
                "next_cursor": f"{last['created_at']}_{last['id']}" if last else None}

    def path(self, ident):
        return self.results / (ident + ".jpg")

    def set_state(self, ident, state, error=None):
        with self.store.connection() as db:
            db.execute("UPDATE image_jobs SET state=?,error=? WHERE id=? AND state='running'", (state, error, ident))

    def recover(self):
        with self.store.connection() as db:
            pending = db.execute("SELECT id FROM image_jobs WHERE state='running'").fetchall()
        for row in pending:
            ident = row["id"]
            try:
                inspect_image(self.path(ident))
            except MediaError:
                self.set_state(ident, "uncertain", UNCERTAIN)
            else:
                self.set_state(ident, "succeeded")

    def tick(self, edit):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM image_jobs WHERE state='queued' ORDER BY created_at,id LIMIT 1").fetchone()
            if not row:
                return False
            db.execute("UPDATE image_jobs SET state='running' WHERE id=?", (row["id"],))
        ident = row["id"]
        temporary = self.path(ident).with_suffix(".part")
        try:
            reserve_space(self.store.root, IMAGE_LIMIT)
            spec = json.loads(row["spec"])
            paths = []
            for key in spec["assets"]:
                asset = self.store.asset(key)
                if not asset:
                    raise MediaError("找不到原素材，请重新选择。")
                paths.append(image_reference(self.store.uploads / asset["filename"], asset["mime"]))
            result = edit(spec["model"], spec["prompt"], paths)
            self.results.mkdir(exist_ok=True)
            temporary.write_bytes(result.getvalue())
            inspect_image(temporary)
            temporary.replace(self.path(ident))
            self.set_state(ident, "succeeded")
        except ArkError as error:
            self.set_state(ident, "uncertain" if error.uncertain else "failed", UNCERTAIN if error.uncertain else str(error))
        except (OSError, MediaError) as error:
            self.set_state(ident, "failed", str(error) if isinstance(error, MediaError) else "素材或结果暂时无法读取。")
        except Exception as error:
            LOG.error("Image job %s raised %s", ident, type(error).__name__)
            self.set_state(ident, "uncertain", UNCERTAIN)
        finally:
            temporary.unlink(missing_ok=True)
        return True
