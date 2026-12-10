"""Owner-scoped search and maintenance for the scene library."""

import sqlite3

from .store import RequestConflict


def page(store, owner, *, folder, all_folders, owned, query, sort, offset):
    conditions = ["(assets.owner_id IS ? OR (scenes.shared=1 AND ?=0))"]
    args = [owner, owned]
    if not all_folders:
        conditions.append("(CASE WHEN assets.owner_id IS ? THEN d.folder_id ELSE NULL END) IS ?")
        args.extend((owner, folder))
    if query:
        conditions.append("instr(lower(COALESCE(d.name,assets.name)), lower(?)) > 0 OR instr(lower(d.description), lower(?)) > 0")
        args.extend((query, query))
    where = " AND ".join(f"({condition})" for condition in conditions)
    order = {"recent": "scenes.created_at DESC, assets.id DESC",
             "name": "COALESCE(d.name,assets.name) COLLATE NOCASE, assets.id"}[sort]
    with store.connection() as db:
        rows = db.execute(f"""SELECT assets.id, assets.name, assets.metadata, assets.owner_id, scenes.created_at,
                                   d.name AS display_name, d.folder_id, COALESCE(d.description,'') AS description,
                                   COALESCE(d.revision,0) AS revision
                            FROM scenes JOIN assets ON assets.id=scenes.asset_id
                            LEFT JOIN scene_details AS d ON d.asset_id=assets.id
                            WHERE {where} ORDER BY {order} LIMIT 41 OFFSET ?""", (*args, offset)).fetchall()
        return [dict(row) for row in rows[:40]], offset + 40 if len(rows) > 40 else None


def update_folder(store, owner, ident, *, name, parent, revision, archived):
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        folder = db.execute("SELECT * FROM scene_folders WHERE id=? AND owner_id IS ?", (ident, owner)).fetchone()
        if folder is None:
            return None
        if folder["revision"] != revision:
            raise RequestConflict("文件夹刚被修改，请刷新后重试。")
        if parent is not None:
            row = db.execute("SELECT archived FROM scene_folders WHERE id=? AND owner_id IS ?", (parent, owner)).fetchone()
            if row is None or row["archived"]:
                raise ValueError("目标目录不存在或已归档。")
            cycle = db.execute("""WITH RECURSIVE ancestors(id,parent_id) AS (
                                     SELECT id,parent_id FROM scene_folders WHERE id=?
                                     UNION SELECT f.id,f.parent_id FROM scene_folders f JOIN ancestors a ON f.id=a.parent_id
                                   ) SELECT 1 FROM ancestors WHERE id=?""", (parent, ident)).fetchone()
            if cycle:
                raise ValueError("文件夹不能移动到自身或下级目录。")
        if archived and not folder["archived"]:
            used = db.execute("""SELECT 1 FROM scene_details WHERE folder_id=?
                                 UNION ALL SELECT 1 FROM scene_folders WHERE parent_id=? AND archived=0 LIMIT 1""",
                              (ident, ident)).fetchone()
            if used:
                raise ValueError("请先移出场景和下级文件夹，再归档此目录。")
        try:
            db.execute("""UPDATE scene_folders SET name=?,parent_id=?,archived=?,revision=revision+1
                          WHERE id=?""", (name, parent, archived, ident))
        except sqlite3.IntegrityError:
            raise RequestConflict("目标目录已有同名文件夹。") from None
        return {"id": ident, "name": name, "parent_id": parent, "revision": revision + 1, "archived": archived}
