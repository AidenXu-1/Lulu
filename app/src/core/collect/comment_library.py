"""Local, immutable captures and compact summaries for the library."""
from contextlib import contextmanager
from datetime import datetime
import hashlib
import json
import os
import re
from pathlib import Path
import sqlite3
import stat
from time import time
from uuid import uuid4

from .. import library


def _publication(capture):
    value = capture.get("workPublishedAt")
    return value if type(value) is int and 0 < value <= 253402300799 else None


def _website_total(capture):
    value = capture.get("websiteTotal")
    return value if type(value) is int and 0 <= value <= 2**53 - 1 else None


class CommentLibrary:
    def __init__(self, root=None):
        self.root = Path(root) if root is not None else library.LIBRARY_DIR

    @contextmanager
    def connect(self):
        directory = self.root / ".comment-library"
        path = directory / "captures.sqlite3"
        if self.root.is_symlink() or directory.is_symlink() or any(
                Path(str(path) + suffix).is_symlink() for suffix in ("", "-journal", "-wal", "-shm")):
            raise ValueError("评论库路径异常，原资料已保留")
        directory.mkdir(mode=0o700, exist_ok=True, parents=True)
        db = sqlite3.connect(path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                db.execute("""CREATE TABLE IF NOT EXISTS captures (
                    number INTEGER PRIMARY KEY, work TEXT NOT NULL, title TEXT NOT NULL,
                    captured TEXT NOT NULL, instant REAL NOT NULL, roots INTEGER NOT NULL,
                    replies INTEGER NOT NULL, status TEXT NOT NULL, digest TEXT NOT NULL UNIQUE,
                    body BLOB NOT NULL)""")
                db.execute("CREATE INDEX IF NOT EXISTS by_work ON captures(work,instant DESC,number DESC)")
                db.execute("CREATE INDEX IF NOT EXISTS capture_time ON captures(instant DESC,number DESC)")
                db.execute("CREATE TABLE IF NOT EXISTS imports (origin TEXT PRIMARY KEY)")
                db.execute("CREATE TABLE IF NOT EXISTS capture_publications(digest TEXT PRIMARY KEY, published_at INTEGER)")
                db.execute("CREATE TABLE IF NOT EXISTS capture_comment_totals(digest TEXT PRIMARY KEY, website_total INTEGER)")
                db.execute("""CREATE TABLE IF NOT EXISTS deleted_captures (
                    number INTEGER PRIMARY KEY, deleted_at REAL NOT NULL)""")
                db.execute("""CREATE TABLE IF NOT EXISTS capture_trash_files (
                    name TEXT PRIMARY KEY, fingerprint TEXT NOT NULL UNIQUE)""")
                db.execute("""CREATE TABLE IF NOT EXISTS restored_capture_files (
                    name TEXT PRIMARY KEY, fingerprint TEXT NOT NULL)""")
                db.execute("""CREATE TABLE IF NOT EXISTS system_trashed_captures (
                    number INTEGER PRIMARY KEY, archive TEXT NOT NULL)""")
                db.execute("""CREATE VIEW IF NOT EXISTS active_captures AS SELECT c.* FROM captures c
                    WHERE NOT EXISTS (SELECT 1 FROM deleted_captures d WHERE d.number=c.number)""")
                yield db
        finally:
            db.close()

    def save(self, capture, origin=None):
        rows = capture["rows"]
        work = capture["id"]
        if not isinstance(work, str) or not work.isascii() or not work.isdecimal() or not capture["pageCount"]:
            raise ValueError("作品记录缺少编号或已读页数")
        status = "not_requested" if capture.get("repliesRequested") is False else (
            "complete" if capture["repliesComplete"] else "partial")
        replies = sum(len(row["thread"]) for row in rows)
        if replies != capture["replyTotal"] or (status == "complete" and any(
                row.get("thread_complete") is False or row["replies"] != len(row["thread"]) for row in rows)):
            raise ValueError("回复数量与采集记录不符")
        if origin:
            capture = dict(capture, taskId=origin)
        raw = json.dumps(capture, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
        digest = hashlib.sha256(raw).hexdigest()
        instant = datetime.fromisoformat(capture["captured"]).timestamp()
        with self.connect() as db:
            if origin and not db.execute("INSERT OR IGNORE INTO imports(origin) VALUES(?)", (origin,)).rowcount:
                return
            db.execute("""INSERT INTO captures
                (work,title,captured,instant,roots,replies,status,digest,body)
                VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(digest) DO NOTHING""",
                (work, capture["title"], capture["captured"], instant, len(rows),
                 replies, status, digest, raw))

            self._cache_card_metadata(db, digest, capture)

    def recent_tasks(self, *, after: int | None = None, ceiling: int | None = None) -> dict:
        """Read one page of cards using compact local summaries."""
        if any(value is not None and (type(value) is not int or value < 0) for value in (after, ceiling)):
            raise ValueError("采集记录位置无效")
        with self.connect() as db:
            if ceiling is None:
                ceiling = db.execute("SELECT coalesce(max(number),0) FROM captures").fetchone()[0]
            items = db.execute("""SELECT c.number,c.digest,c.title,c.captured,c.roots,c.replies,c.status,
                    publication.published_at AS workPublishedAt, publication.digest IS NOT NULL AS cached
                FROM active_captures c LEFT JOIN capture_publications publication ON publication.digest=c.digest
                WHERE c.number<=:ceiling AND (:after IS NULL OR
                    (c.instant,c.number)<(SELECT instant,number FROM captures WHERE number=:after))
                ORDER BY c.instant DESC,c.number DESC LIMIT 41""", dict(after=after, ceiling=ceiling)).fetchall()
            cards = [dict(row) for row in items[:40]]
            for card in cards:
                if not card.pop("cached"):
                    card["workPublishedAt"], _ = self.card_metadata(db, card["digest"])
        return dict(items=cards, more=len(items) > 40, ceiling=ceiling)

    @staticmethod
    def _cache_card_metadata(db, digest, capture):
        published, total = _publication(capture), _website_total(capture)
        db.execute("INSERT OR IGNORE INTO capture_publications VALUES(?,?)", (digest, published))
        db.execute("INSERT OR IGNORE INTO capture_comment_totals VALUES(?,?)", (digest, total))
        return published, total

    def card_metadata(self, db, digest):
        row = db.execute("SELECT body FROM captures WHERE digest=?", (digest,)).fetchone()
        if row and hashlib.sha256(row[0]).hexdigest() == digest:
            try:
                capture = json.loads(row[0])
            except ValueError:
                return None, None
            if isinstance(capture, dict):
                return self._cache_card_metadata(db, digest, capture)
        return None, None

    def entries(self, query="", work="", after=None):
        if (not isinstance(query, str) or not isinstance(work, str) or len(query) > 300 or
                (after is not None and (type(after) is not int or after <= 0))):
            raise ValueError("搜索条件无效")
        fields = "c.number,c.work,c.title,c.captured,c.roots,c.replies,c.status,c.digest"
        if work:
            sql = f"SELECT {fields}, 1 AS versions FROM active_captures c WHERE c.work=?"
            args = (work,)
        else:
            sql = f"""SELECT {fields}, (SELECT count(*) FROM active_captures v WHERE v.work=c.work) AS versions
                FROM active_captures c WHERE c.number=(SELECT v.number FROM active_captures v WHERE v.work=c.work
                    ORDER BY v.instant DESC,v.number DESC LIMIT 1)
                AND (instr(lower(c.title),lower(?)) OR instr(c.work,?))"""
            term = query.strip()
            args = (term, term)
        with self.connect() as db:
            if after is not None:
                sql += " AND (c.instant,c.number)<(SELECT instant,number FROM captures WHERE number=?)"
                args += (after,)
            rows = db.execute(sql + " ORDER BY c.instant DESC,c.number DESC LIMIT 41", args).fetchall()
        return {"items": [dict(row) for row in rows[:40]], "more": len(rows) > 40}

    def read(self, number, digest):
        if type(number) is not int or number <= 0:
            raise ValueError("请选择一份采集记录")
        with self.connect() as db:
            row = db.execute("SELECT digest,body FROM active_captures WHERE number=?", (number,)).fetchone()
        if not row or row["digest"] != digest or hashlib.sha256(row["body"]).hexdigest() != digest:
            raise ValueError("这份评论记录无法核对，原文件已保留")
        return json.loads(row["body"])

    def set_deleted(self, number: int, digest: str, deleted: bool) -> bool:
        if type(number) is not int or number <= 0 or not isinstance(digest, str) or type(deleted) is not bool:
            raise ValueError("请选择一份采集记录")
        with self.connect() as db:
            if deleted:
                changed = db.execute("""INSERT OR IGNORE INTO deleted_captures(number,deleted_at)
                    SELECT number,? FROM captures WHERE number=? AND digest=?""", (time(), number, digest))
            else:
                changed = db.execute("""DELETE FROM deleted_captures WHERE number=?
                    AND NOT EXISTS (SELECT 1 FROM system_trashed_captures WHERE number=deleted_captures.number)
                    AND EXISTS (SELECT 1 FROM captures WHERE number=? AND digest=?)""", (number,number,digest))
            return changed.rowcount == 1

    def deleted_tasks(self, after: int | None = None) -> dict:
        if after is not None and (type(after) is not int or after <= 0):
            raise ValueError("采集记录位置无效")
        with self.connect() as db:
            rows = db.execute("""SELECT c.number,c.digest,c.title,c.captured,c.roots,c.replies,c.status
                FROM deleted_captures d JOIN captures c ON c.number=d.number
                WHERE NOT EXISTS (SELECT 1 FROM system_trashed_captures s WHERE s.number=d.number)
                    AND (:after IS NULL OR (d.deleted_at,d.number) < (
                    SELECT deleted_at,number FROM deleted_captures WHERE number=:after))
                ORDER BY d.deleted_at DESC,d.number DESC LIMIT 41""", {"after": after}).fetchall()
        return dict(items=[dict(row) for row in rows[:40]], more=len(rows) > 40)

    def trash_captures(self, keys, *, move=None):
        from ..trash_cleanup import move_to_system_trash
        from .comment_materials import _schema

        if not isinstance(keys, list) or not keys:
            raise ValueError("请选择要删除的采集记录")
        targets = {}
        for key in keys:
            if (not isinstance(key, (list, tuple)) or len(key) != 2 or type(key[0]) is not int
                    or not 0 < key[0] < 2**63 or not isinstance(key[1], str)
                    or re.fullmatch(r"[a-f0-9]{64}", key[1]) is None or key[0] in targets):
                raise ValueError("采集记录范围已变化")
            targets[key[0]] = key[1]
        directory = self.root / ".comment-library" / "return"
        with self.connect() as db:
            _schema(db)
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TEMP TABLE trash_targets(number INTEGER PRIMARY KEY, digest TEXT)")
            db.executemany("INSERT INTO trash_targets VALUES(?,?)", targets.items())
            source = "FROM active_captures c JOIN trash_targets t ON (c.number,c.digest)=(t.number,t.digest)"
            if db.execute(f"SELECT count(*) {source}").fetchone()[0] != len(targets):
                raise ValueError("所选记录已有变化，请刷新后重试")
            title = db.execute(f"SELECT c.title {source} ORDER BY c.number DESC LIMIT 1").fetchone()[0]
            prefix = re.sub(r"[\\/:\x00-\x1f]", "_", title).strip(". ")[:36] or "采集记录"
            if len(targets) > 1:
                prefix = f"{len(targets)}次采集"
            name = f"Lulu-{prefix}-{uuid4().hex}.lulucomments"
            if directory.is_symlink():
                raise ValueError("评论恢复目录异常，原资料已保留")
            directory.mkdir(mode=0o700, exist_ok=True)
            archive = directory / name
            fingerprint = hashlib.sha256()
            written = False
            try:
                with archive.open("xb") as file:
                    written = True
                    os.fchmod(file.fileno(), 0o600)

                    def write(value):
                        file.write(value)
                        fingerprint.update(value)

                    write(b'{"format":"lulu-comment-trash/1","records":[')
                    for index, row in enumerate(db.execute(f"SELECT c.number,c.digest,c.body {source} ORDER BY c.number")):
                        raw = row["body"]
                        if hashlib.sha256(raw).hexdigest() != row["digest"]:
                            raise ValueError("所选记录中有一份资料无法核对，全部保留")
                        stars = [r[0] for r in db.execute("SELECT cid FROM material_stars WHERE number=?", (row["number"],))]
                        entry = dict(number=row["number"], digest=row["digest"], raw=raw.decode("utf-8"), stars=stars)
                        write((b"," if index else b"") + json.dumps(entry, ensure_ascii=False).encode("utf-8"))
                    write(b"]}")
                    file.flush()
                    os.fsync(file.fileno())
                db.execute("INSERT INTO capture_trash_files VALUES(?,?)", (name, fingerprint.hexdigest()))
                db.execute("INSERT INTO system_trashed_captures SELECT number,? FROM trash_targets", (name,))
                db.execute("INSERT INTO deleted_captures SELECT number,? FROM trash_targets", (time(),))
                for table in ("material_index", "material_lines", "material_stars"):
                    db.execute(f"DELETE FROM {table} WHERE number IN (SELECT number FROM trash_targets)")
                for table in ("capture_leads", "capture_publications", "capture_comment_totals"):
                    if db.execute("SELECT 1 FROM sqlite_schema WHERE name=? AND type='table'", (table,)).fetchone():
                        db.execute(f"DELETE FROM {table} WHERE digest IN (SELECT digest FROM trash_targets)")
                db.execute("UPDATE captures SET body=x'',title='' WHERE number IN (SELECT number FROM trash_targets)")
                (move or move_to_system_trash)(archive)
            except Exception:
                if written and archive.is_file() and not archive.is_symlink():
                    archive.unlink()
                raise
        return len(targets)

    def restore_archive(self, path: Path) -> int:
        from .comment_materials import _save_capture_index

        path = Path(path)
        if path.is_symlink() or not path.is_file() or path.suffix != ".lulucomments":
            raise ValueError("请选择从废纸篓取出的 Lulu 采集记录文件")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            content = path.read_bytes()
            fingerprint = hashlib.sha256(content).hexdigest()
            archive = db.execute("SELECT name FROM capture_trash_files WHERE fingerprint=?", (fingerprint,)).fetchone()
            if archive is None:
                raise ValueError("这份文件无法对应本机已删除的采集记录，或已经恢复")
            reservations = {row["number"]: row for row in db.execute(
                """SELECT c.number,c.digest,c.instant FROM captures c JOIN system_trashed_captures t ON t.number=c.number
                    WHERE t.archive=?""", (archive["name"],))}
            records = json.loads(content)["records"]
            if not records or {row["number"]: row["digest"] for row in records} != {
                    number: row["digest"] for number, row in reservations.items()}:
                raise ValueError("恢复文件的记录范围不完整")
            for row in records:
                number = row["number"]
                raw = row["raw"].encode("utf-8")
                if hashlib.sha256(raw).hexdigest() != row["digest"]:
                    raise ValueError("恢复文件的内容无法核对")
                capture = json.loads(raw)
                db.execute("UPDATE captures SET body=?,title=? WHERE number=?", (raw, capture["title"], number))
                self._cache_card_metadata(db, row["digest"], capture)
                db.execute("DELETE FROM deleted_captures WHERE number=?", (number,))
                _save_capture_index(db, number, capture, reservations[number]["instant"])
                db.executemany("INSERT OR IGNORE INTO material_stars(work,cid,number) VALUES(?,?,?)",
                               ((capture["id"], cid, number) for cid in row["stars"]))
            name = archive["name"]
            db.execute("DELETE FROM system_trashed_captures WHERE archive=?", (name,))
            db.execute("DELETE FROM capture_trash_files WHERE name=?", (name,))
            db.execute("INSERT INTO restored_capture_files VALUES(?,?)", (name, fingerprint))
        self._discard_restored_file(name, fingerprint)
        return len(records)

    def _discard_restored_file(self, name, fingerprint):
        directory = self.root / ".comment-library" / "return"
        if Path(name).name != name or not name.endswith(".lulucomments") or directory.is_symlink():
            return
        path = directory / name
        try:
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as file:
                identity = os.fstat(file.fileno())
                if not stat.S_ISREG(identity.st_mode) or hashlib.file_digest(file, "sha256").hexdigest() != fingerprint:
                    return
            current = path.lstat()
            if not os.path.samestat(identity, current) or identity.st_mtime_ns != current.st_mtime_ns:
                return
            path.unlink()
            with self.connect() as db:
                db.execute("DELETE FROM restored_capture_files WHERE name=? AND fingerprint=?", (name, fingerprint))
        except (OSError, sqlite3.Error):
            # A copy already in the system Trash may be put back after manual recovery.
            return

    def restore_returned(self) -> int:
        directory = self.root / ".comment-library" / "return"
        if directory.is_symlink() or not directory.is_dir():
            return 0
        with self.connect() as db:
            names = [row[0] for row in db.execute("SELECT name FROM capture_trash_files")]
            restored = db.execute("SELECT name,fingerprint FROM restored_capture_files").fetchall()
        for row in restored:
            self._discard_restored_file(row["name"], row["fingerprint"])
        count = 0
        for name in names:
            if Path(name).name != name or not name.endswith(".lulucomments"):
                continue
            path = directory / name
            if path.is_file() and not path.is_symlink():
                try:
                    count += self.restore_archive(path)
                except (OSError, ValueError, sqlite3.Error):
                    continue
        return count

    def sync_cli(self):
        """Discover verified CLI snapshots from before and after the library was added."""
        batch_dir = self.root / ".workspace" / "batches"
        if not batch_dir.exists():
            return 0
        if batch_dir.is_symlink() or batch_dir.parent.is_symlink() or self.root != library.LIBRARY_DIR:
            raise ValueError("资料目录已变化，请重新打开评论库")
        with self.connect() as db:
            imported = {row[0] for row in db.execute("SELECT origin FROM imports")}
        pending = [p for p in batch_dir.glob("batch-*.comments") if p.stem not in imported]
        if not pending:
            return 0
        from ..agent_workspace.batches import BatchService
        from ..agent_workspace.comments import saved_capture

        service = BatchService(None)
        skipped = 0
        for file in pending:
            try:
                source, meta, rows = saved_capture(service, file.stem)
                status = meta["reply_status"]
                if (not meta["roots_complete"] or len(rows) != meta["root_count"] or
                        status not in {"complete", "partial", "not_requested"}):
                    raise ValueError("一级评论记录不完整")
                capture = dict(id=meta["work_id"], shortUrl=source,
                    title=meta["title"], captured=meta["captured"], pageCount=meta["page_count"],
                    repliesCaptured=meta["captured"] if status != "not_requested" else "",
                    websiteTotal=meta.get("website_total"), replyTotal=meta["reply_count"],
                    repliesRequested=status != "not_requested", repliesComplete=status == "complete",
                    rows=rows)
                if "work_published_at" in meta:
                    capture["workPublishedAt"] = meta["work_published_at"]
                self.save(capture, origin=file.stem)
            except (KeyError, OSError, ValueError, TypeError):
                skipped += 1
        return skipped
