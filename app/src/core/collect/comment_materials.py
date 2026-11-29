"""Searchable comment lines derived from immutable local captures."""
import hashlib
import json
import re
import sqlite3

from .. import library
from .comment_pages import CommentReadError, single_work_url
from .comment_library import CommentLibrary


def _schema(db):
    db.execute("CREATE TABLE IF NOT EXISTS material_index(number INTEGER PRIMARY KEY, valid INTEGER NOT NULL, url TEXT)")
    db.execute("""CREATE TABLE IF NOT EXISTS material_lines(
        number INTEGER NOT NULL, work TEXT NOT NULL, instant REAL NOT NULL,
        cid TEXT NOT NULL, parent TEXT NOT NULL, target TEXT NOT NULL, text TEXT NOT NULL,
        likes INTEGER, declared INTEGER, fetched INTEGER NOT NULL, complete INTEGER NOT NULL,
        PRIMARY KEY(number,cid))""")
    db.execute("CREATE INDEX IF NOT EXISTS material_identity ON material_lines(work,cid,instant DESC,number DESC)")
    db.execute("CREATE INDEX IF NOT EXISTS material_thread ON material_lines(number,parent,likes DESC)")
    db.execute("CREATE INDEX IF NOT EXISTS material_saved_replies ON material_lines(work,parent,cid)")
    db.execute("CREATE TABLE IF NOT EXISTS material_stars(work TEXT, cid TEXT, number INTEGER, PRIMARY KEY(work,cid))")
    if not db.execute("SELECT 1 FROM pragma_table_info('material_stars') WHERE name='number'").fetchone():
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM pragma_table_info('material_stars') WHERE name='number'").fetchone():
            db.execute("ALTER TABLE material_stars ADD COLUMN number INTEGER")
        db.commit()
    db.execute("""CREATE VIEW IF NOT EXISTS active_comment_lines AS SELECT l.* FROM material_lines l
        JOIN active_captures c ON c.number=l.number""")
    db.execute("""CREATE VIEW IF NOT EXISTS active_comment_stars AS
        SELECT s.rowid AS bookmark,s.work,s.cid,s.number FROM material_stars s
        WHERE EXISTS (SELECT 1 FROM active_comment_lines l WHERE l.work=s.work AND l.cid=s.cid
            AND (s.number IS NULL OR l.number=s.number))""")


def _lines(capture):
    def fields(row, parent):
        text = row.get("text") or "〔" + (row.get("kind") or "无文字") + "〕"
        return (str(row["id"]), str(parent), row.get("to") or "", text, row.get("likes"),
                row.get("replies"), len(row.get("thread", [])), row.get("thread_complete") is not False)

    for root in capture["rows"]:
        yield fields(root, "")
        for reply in root["thread"]:
            yield fields(reply, root["id"])


def _save_capture_index(db, number, capture, instant):
    try:
        url = single_work_url(capture.get("shortUrl", ""))
    except CommentReadError:
        url = "https://www.douyin.com/video/" + capture["id"]
    inserted = db.execute("""INSERT OR IGNORE INTO material_index
        SELECT number,1,? FROM active_captures WHERE number=?""", (url, number))
    if inserted.rowcount:
        db.executemany("INSERT INTO material_lines VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                       ((number, capture["id"], instant, *line) for line in _lines(capture)))


def prepare(store, *, number=None):
    """Index old and new snapshots off the GUI thread. Each capture is committed separately."""
    with store.connect() as db:
        _schema(db)
        scope = "number=? AND " if number is not None else ""
        pending = db.execute(f"""SELECT number FROM active_captures WHERE {scope}number NOT IN
            (SELECT number FROM material_index) ORDER BY number""", (number,) if number is not None else ()).fetchall()
        for (number,) in pending:
            row = db.execute("SELECT instant,digest,body FROM active_captures WHERE number=?", (number,)).fetchone()
            if row is None:
                continue
            raw = row["body"]
            try:
                if hashlib.sha256(raw).hexdigest() != row["digest"]:
                    raise ValueError()
                capture = json.loads(raw)
                with db:
                    _save_capture_index(db, number, capture, row["instant"])
            except (ValueError, KeyError, TypeError, AttributeError, sqlite3.IntegrityError):
                with db:
                    db.execute("""INSERT OR IGNORE INTO material_index
                        SELECT number,0,NULL FROM active_captures WHERE number=?""", (number,))
        return db.execute("SELECT count(*) FROM material_index WHERE valid=0").fetchone()[0]


_COLUMNS = """l.number,l.work,l.cid,l.parent,l.target,l.text,l.likes,l.declared,l.fetched,l.complete,
    c.captured,c.title,c.status,i.url, p.text AS root_text,d.text AS direct_text,
    s.cid IS NOT NULL AS starred"""
_LINE_CONTEXT = """JOIN active_captures c ON c.number=l.number
    JOIN material_index i ON i.number=l.number AND i.valid=1
    LEFT JOIN material_lines p ON p.number=l.number AND p.cid=l.parent
    LEFT JOIN material_lines d ON d.number=l.number AND d.cid=l.target AND d.parent=l.parent
"""
_JOINS = "FROM material_lines l " + _LINE_CONTEXT + " LEFT JOIN active_comment_stars s ON s.work=l.work AND s.cid=l.cid"


def task_cards(store, query="", stars=False, after=None, ceiling=None, *, keys_only=False):
    if (not isinstance(query, str) or len(query) > 300 or type(stars) is not bool or
            any(n is not None and (type(n) is not int or n < 0) for n in (after, ceiling))):
        raise ValueError("任务筛选条件无效")
    term = query.strip()
    with store.connect() as db:
        _schema(db)
        if ceiling is None:
            ceiling = db.execute("SELECT coalesce(max(number),0) FROM captures").fetchone()[0]
        params = dict(term=term, cap=ceiling, after=after)
        where = ["c.number<=:cap", "coalesce(i.valid,1)=1"]
        if after is not None:
            where.append("(c.instant,c.number)<(SELECT instant,number FROM captures WHERE number=:after)")
        matches = "0"
        if term or stars:
            filters = ["l.number=c.number"]
            if term:
                filters.append("instr(lower(l.text),lower(:term))>0")
            if stars:
                filters.append("EXISTS(SELECT 1 FROM active_comment_stars s WHERE s.work=l.work AND s.cid=l.cid)")
            matches = "(SELECT count(*) FROM material_lines l WHERE " + " AND ".join(filters) + ")"
        # Bound the ordinary task list before reading any comment text.
        sql = f"""SELECT c.instant,c.number,c.digest,c.work,c.title,c.captured,c.roots,c.replies,c.status,
                publication.published_at AS workPublishedAt, totals.website_total AS websiteTotal,
                publication.digest IS NOT NULL AND totals.digest IS NOT NULL AS cached,
                {matches} AS hits FROM active_captures c LEFT JOIN material_index i ON i.number=c.number
                LEFT JOIN capture_publications publication ON publication.digest=c.digest
                LEFT JOIN capture_comment_totals totals ON totals.digest=c.digest
                WHERE {' AND '.join(where)}"""
        sql = f"SELECT * FROM ({sql})"
        if term or stars:
            condition = "hits>0" if stars else "hits>0 OR instr(lower(title),lower(:term)) OR instr(work,:term)"
            sql += " WHERE " + condition
        if keys_only:
            return [[row["number"], row["digest"]] for row in db.execute(
                "SELECT number,digest FROM (" + sql + ")", params)]
        rows = db.execute(sql + " ORDER BY instant DESC,number DESC LIMIT 41", params).fetchall()
        items = [dict(row) for row in rows[:40]]
        for item in items:
            if not item.pop("cached"):
                item["workPublishedAt"], item["websiteTotal"] = store.card_metadata(db, item["digest"])
        return dict(items=items, more=len(rows)>40, ceiling=ceiling,
                    starCount=db.execute("SELECT count(*) FROM active_comment_stars").fetchone()[0],
                    deletedCount=db.execute("""SELECT count(*) FROM deleted_captures d WHERE NOT EXISTS
                        (SELECT 1 FROM system_trashed_captures t WHERE t.number=d.number)""").fetchone()[0],
                    hasTrashFiles=db.execute("SELECT 1 FROM capture_trash_files LIMIT 1").fetchone() is not None)


def task_lines(store, number, *, query="", stars=False, parent=None, offset=0):
    if (type(number) is not int or number <= 0 or not isinstance(query, str) or len(query) > 300
            or type(stars) is not bool or type(offset) is not int or offset < 0
            or (parent is not None and not isinstance(parent, str))):
        raise ValueError("请选择采集任务")
    filters = ["l.number=:number"]
    if parent is not None:
        filters.append("l.parent=:parent")
    else:
        if stars:
            filters.append("s.cid IS NOT NULL")
        if query.strip():
            filters.append("instr(lower(l.text),lower(:term))")
    with store.connect() as db:
        _schema(db)
        rows = db.execute(f"""SELECT {_COLUMNS}, l.number AS latest,l.fetched AS saved_replies {_JOINS}
            WHERE {' AND '.join(filters)} ORDER BY coalesce(p.likes,l.likes) DESC,
            length(coalesce(p.cid,l.cid)),coalesce(p.cid,l.cid),(l.parent!=''),l.likes DESC,length(l.cid),l.cid
            LIMIT 61 OFFSET :offset""", dict(number=number,term=query.strip(),parent=parent,offset=offset)).fetchall()
        return dict(items=[dict(r) for r in rows[:60]], more=len(rows)>60)


def browse(store, *, query="", work="", stars=False, offset=0, ceiling=None, thread=None):
    if (not isinstance(query, str) or len(query) > 300 or not isinstance(work, str)
            or type(stars) is not bool or type(offset) is not int or offset < 0
            or (ceiling is not None and (type(ceiling) is not int or ceiling < 0))):
        raise ValueError("筛选条件无效")
    with store.connect() as db:
        _schema(db)
        if ceiling is None:
            ceiling = db.execute("SELECT coalesce(max(number),0) FROM material_index WHERE valid=1").fetchone()[0]
        params = dict(cap=ceiling, term=query.strip(), work=work, offset=offset)
        # A search may match an earlier version of a comment. Keep the latest matching wording.
        match_text = "AND instr(lower(v.text),lower(:term))" if params["term"] and thread is None else ""
        latest_line = f"""l.number=(SELECT v.number FROM active_comment_lines v
            WHERE v.work=l.work AND v.cid=l.cid AND v.number<=:cap {match_text}
            ORDER BY v.instant DESC,v.number DESC LIMIT 1)"""
        if thread is not None:
            number, parent = thread
            sql = f"""SELECT {_COLUMNS} {_JOINS} WHERE l.work=(SELECT work FROM active_captures WHERE number=:number)
                AND l.parent=:parent AND l.number<=:cap AND {latest_line}
                ORDER BY l.likes DESC,length(l.cid),l.cid"""
            params.update(number=number, parent=parent)
        else:
            filters = ["l.number<=:cap", latest_line]
            if work:
                filters.append("l.work=:work")
            if stars:
                filters.append("s.cid IS NOT NULL")
            if query.strip():
                filters.append("instr(lower(l.text),lower(:term))")
            elif not stars:
                filters.append("l.parent=''")
            sql = f"""SELECT {_COLUMNS}, w.number AS latest,w.digest AS work_digest,w.title AS work_title,
                CASE WHEN l.parent='' THEN (SELECT count(DISTINCT r.cid) FROM active_comment_lines r
                    WHERE r.work=l.work AND r.parent=l.cid AND r.number<=:cap) END AS saved_replies
                {_JOINS} JOIN active_captures w ON w.number=(SELECT v.number FROM active_captures v
                  JOIN material_index i ON i.number=v.number AND i.valid=1
                  WHERE v.work=l.work AND v.number<=:cap ORDER BY v.instant DESC,v.number DESC LIMIT 1)
                WHERE {' AND '.join(filters)}
                ORDER BY w.instant DESC,w.number DESC,coalesce(p.likes,l.likes) DESC,
                length(coalesce(p.cid,l.cid)),coalesce(p.cid,l.cid), (l.parent!=''),l.likes DESC,length(l.cid),l.cid"""
        rows = db.execute(sql + " LIMIT 61 OFFSET :offset", params).fetchall()
        return dict(items=[dict(row) for row in rows[:60]], more=len(rows) > 60, ceiling=ceiling)


def favorite_lines(store, query="", before=None):
    if not isinstance(query, str) or len(query) > 300 or (before is not None and type(before) is not int):
        raise ValueError("收藏筛选条件无效")
    with store.connect() as db:
        _schema(db)
        # Older stars only stored the comment identity. Resolve those from the verified index.
        rows = db.execute(f"""SELECT {_COLUMNS},s.bookmark AS bookmark FROM active_comment_stars s
            JOIN material_lines l ON l.work=s.work AND l.cid=s.cid AND l.number=coalesce(s.number,(
                SELECT v.number FROM active_comment_lines v WHERE v.work=s.work AND v.cid=s.cid
                ORDER BY v.instant DESC,v.number DESC LIMIT 1))
            {_LINE_CONTEXT}
            WHERE (:before IS NULL OR s.bookmark<:before)
              AND (:term='' OR instr(lower(l.text),lower(:term)) OR instr(lower(c.title),lower(:term)))
            ORDER BY s.bookmark DESC LIMIT 61""", dict(before=before, term=query.strip())).fetchall()
        return dict(items=[dict(row) for row in rows[:60]], more=len(rows)>60)


def favorite(store, work, cid, enabled, number=None):
    if type(enabled) is not bool or (number is not None and type(number) is not int):
        raise ValueError("收藏状态无效")
    with store.connect() as db:
        _schema(db)
        if enabled:
            row = db.execute("""SELECT number FROM active_comment_lines WHERE work=? AND cid=?
                AND (? IS NULL OR number=?) ORDER BY instant DESC,number DESC LIMIT 1""",
                (work, cid, number, number)).fetchone()
            if not row:
                raise ValueError("找不到这条评论")
            db.execute("""INSERT INTO material_stars(work,cid,number) VALUES(?,?,?)
                ON CONFLICT(work,cid) DO UPDATE SET number=excluded.number
                WHERE EXISTS(SELECT 1 FROM deleted_captures d WHERE d.number=material_stars.number)""",
                (work, cid, row[0]))
        else:
            db.execute("DELETE FROM material_stars WHERE work=? AND cid=?", (work, cid))
    return enabled


def documents():
    items, offset = [], 0
    while offset is not None:
        page = library.query_entries(kind="documents", offset=offset, limit=500, refresh=offset == 0)
        items.extend({"id": r["id"], "title": r["title"]} for r in page["entries"])
        offset = page["next_offset"]
    return items


def _plain_markdown(value):
    # Treat captured text literally inside Markdown, including links and HTML.
    return re.sub(r"([\\\x21-\x2f\x3a-\x40\x5b-\x60\x7b-\x7e])", r"\\\1", value)


class QuoteSourceUnavailable(ValueError):
    pass


def cite(store, keys, document, context):
    if not isinstance(keys, list) or not keys or type(context) is not bool or not isinstance(document, str):
        raise ValueError("请选择评论与目标文稿")
    quotes = []
    with store.connect() as db:
        _schema(db)
        for number, cid in keys:
            row = db.execute(f"SELECT {_COLUMNS} {_JOINS} WHERE l.number=? AND l.cid=?", (number,cid)).fetchone()
            if not row:
                raise QuoteSourceUnavailable("有一条所选评论已无法读取，请返回评论库重新选择。")
            parts = []
            if context and row["parent"]:
                label = "所属一级评论" if row["target"] and not row["direct_text"] else "回应原话"
                parts.append(label + "：" + (row["direct_text"] or row["root_text"] or "原文未读到"))
            parts.append(row["text"])
            lines = ("> " + _plain_markdown(line) for part in parts for line in part.splitlines())
            source = "[" + _plain_markdown(row["title"] or "抖音作品") + "](" + row["url"] + ")"
            quotes.append("\n".join(lines) + "\n\n出处：" + source + " · " + row["captured"][:10])
    body = "\n\n".join(quotes)
    if not document:
        return library.save_document(body, "评论摘录 · " + (row["title"] if len(keys) == 1 else f"{len(keys)} 条素材"), source="评论库")
    library.append_markdown_section(document, "评论摘录", body)
    return document
