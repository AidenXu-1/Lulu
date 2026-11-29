"""Local capture history, verified reopening, parallel writers and paging."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import subprocess
import sys
from unittest.mock import patch

from src.core.collect import comment_materials as materials
from src.core.collect.comment_library import CommentLibrary

def capture(work="7708618636868453349", day=2):
    return dict(id=work, title="家与亲情 " + work, shortUrl="https://www.douyin.com/video/" + work,
                captured=f"2026-11-{day:02d}T10:00:00+08:00", repliesCaptured="2026-11-02T10:00:00+08:00",
                pageCount=1, websiteTotal=2, repliesComplete=True, replyTotal=1,
                rows=[dict(id="100", text="一级", likes=12, replies=1, thread_complete=True,
                    thread=[dict(id="101", likes=3, text="回复", kind="文字", to="")])])

class CommentLibraryTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = CommentLibrary(Path(self.temp.name))

    def test_retry_concurrent_save_and_partial_recapture_preserve_full_original(self):
        older = capture()
        newer = capture(day=3)
        newer.update(repliesComplete=False, replyTotal=0)
        newer["rows"][0].update(thread=[], thread_complete=False)
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(self.store.save, [newer, older, older, newer, older]))
        reopened = CommentLibrary(self.store.root)
        cards = reopened.entries(query="亲情")["items"]
        self.assertEqual([(r["versions"], r["captured"], r["status"]) for r in cards],
                         [(2, newer["captured"], "partial")])
        versions = reopened.entries(work=older["id"])["items"]
        self.assertEqual([reopened.read(v["number"], v["digest"]) for v in versions], [newer, older])
        self.assertEqual(reopened.entries(query="没有匹配")["items"], [])

    def test_task_cards_keep_recaptures_empty_runs_matches_and_threads_separate(self):
        old, recent, empty = capture(), capture(day=3), capture(day=4)
        recent.update(replyTotal=0, repliesComplete=False)
        recent["rows"][0].update(text="后来的原话", likes=33, thread=[], thread_complete=False)
        empty.update(rows=[], replyTotal=0)
        for item in (old, recent, old, empty):
            self.store.save(item)
        self.assertEqual(len(materials.task_cards(self.store)["items"]), 3)
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM material_lines").fetchone()[0], 0)
        materials.prepare(self.store)
        cards = materials.task_cards(self.store)["items"]
        self.assertEqual([(r["roots"],r["replies"]) for r in cards], [(0,0),(1,0),(1,1)])
        self.assertEqual([r["captured"] for r in cards], [empty["captured"],recent["captured"],old["captured"]])
        self.assertEqual(len(materials.task_cards(self.store, query="亲情")["items"]), 3)
        for term, index in (("后来的原话",1),("回复",2)):
            hit, = materials.task_cards(self.store, query=term)["items"]
            self.assertEqual((hit["hits"],hit["number"]), (1,cards[index]["number"]))
        materials.favorite(self.store, old["id"], "101", True)
        hit, = materials.task_cards(self.store, stars=True)["items"]
        self.assertEqual(hit["number"], cards[2]["number"])
        self.assertEqual(materials.task_lines(self.store,cards[1]["number"],parent="100")["items"], [])
        line, = materials.task_lines(self.store,cards[2]["number"],parent="100")["items"]
        self.assertEqual(line["text"],"回复")

    def test_deleted_capture_stays_hidden_after_import_and_restores_its_original_favorite(self):
        older, newer = capture(), capture(day=4)
        older["rows"][0]["text"] = "这次独有的原话"
        self.store.save(older, origin="batch-first")
        self.store.save(newer)
        latest, old = self.store.recent_tasks()["items"]
        materials.prepare(self.store)
        materials.favorite(self.store, older["id"], "101", True, old["number"])

        args = old["number"], old["digest"]
        self.assertFalse(self.store.set_deleted(old["number"], latest["digest"], True))
        self.assertTrue(self.store.set_deleted(*args, True))
        self.assertFalse(self.store.set_deleted(*args, True))
        self.store.save(older, origin="batch-first")
        reopened = CommentLibrary(self.store.root)
        self.assertEqual(reopened.recent_tasks()["items"], [latest])
        self.assertEqual(len(reopened.entries(work=older["id"])["items"]), 1)
        self.assertEqual(materials.task_cards(reopened, query="独有")["items"], [])
        self.assertEqual(materials.task_cards(reopened)["deletedCount"], 1)
        self.assertEqual(materials.task_lines(reopened, old["number"])["items"], [])
        self.assertEqual(materials.favorite_lines(reopened)["items"], [])
        with self.assertRaises(ValueError):
            reopened.read(*args)
        with self.assertRaisesRegex(ValueError, "无法读取"):
            materials.cite(reopened, [[old["number"], "100"]], "", False)
        deleted, = reopened.deleted_tasks()["items"]
        self.assertEqual((deleted["number"], deleted["digest"]), args)

        self.assertTrue(reopened.set_deleted(*args, False))
        self.assertEqual(reopened.read(*args), dict(older, taskId="batch-first"))
        self.assertEqual(reopened.recent_tasks()["items"], [latest, old])
        saved, = materials.favorite_lines(reopened)["items"]
        self.assertEqual((saved["number"], saved["root_text"]), (old["number"], "这次独有的原话"))
        self.assertEqual(reopened.deleted_tasks()["items"], [])

    def test_system_trash_preserves_batch_on_failure_and_restores_exact_snapshots(self):
        older, newer, untouched = capture(), capture(day=4), capture(day=5)
        older["rows"][0]["text"] = "被选择的原话"
        self.store.save(older, origin="batch-first")
        self.store.save(newer)
        self.store.save(untouched)
        kept, recent, first = self.store.recent_tasks()["items"]
        materials.prepare(self.store)
        materials.favorite(self.store, older["id"], "101", True, first["number"])
        keys = [[row["number"], row["digest"]] for row in (recent, first)]
        trash = self.store.root / "fake-trash"
        trash.mkdir()
        def move(path):
            path.rename(trash/path.name)
        def fail(path):
            raise OSError("volume not writable")

        with self.assertRaises(ValueError):
            self.store.trash_captures(keys + [[kept["number"], recent["digest"]]], move=move)
        with self.assertRaises(OSError):
            self.store.trash_captures(keys, move=fail)
        self.assertEqual(self.store.recent_tasks()["items"], [kept, recent, first])
        self.assertEqual(list(trash.iterdir()), [])
        self.assertEqual(self.store.trash_captures(keys, move=move), 2)
        self.store.save(older, origin="batch-first")
        self.assertEqual(self.store.recent_tasks()["items"], [kept])
        self.assertEqual(self.store.deleted_tasks()["items"], [])
        self.assertEqual(materials.favorite_lines(self.store)["items"], [])
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT length(body) FROM captures WHERE number=?", (first["number"],)).fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM material_lines WHERE number=?", (first["number"],)).fetchone()[0], 0)
        archive, = trash.iterdir()
        original = archive.read_bytes()
        archive.write_bytes(original + b" ")
        with self.assertRaises(ValueError):
            self.store.restore_archive(archive)
        restored = self.store.root / ".comment-library" / "return" / archive.name
        archive.write_bytes(original)
        archive.rename(restored)
        self.assertEqual(self.store.restore_returned(), 2)
        self.assertFalse(restored.exists())
        self.assertEqual(self.store.restore_returned(), 0)
        self.assertEqual(self.store.recent_tasks()["items"], [kept, recent, first])
        pinned, = materials.favorite_lines(self.store)["items"]
        self.assertEqual((pinned["number"], pinned["root_text"]), (first["number"], "被选择的原话"))

    def test_returned_archive_cleanup_retries_and_preserves_external_copy(self):
        original = capture()
        self.store.save(original)
        item, = self.store.recent_tasks()["items"]
        keys = [[item["number"], item["digest"]]]
        trash = self.store.root / "fake-trash"
        trash.mkdir()

        def move(path):
            path.rename(trash / path.name)

        self.store.trash_captures(keys, move=move)
        archived, = trash.glob("*.lulucomments")
        returned = self.store.root / ".comment-library" / "return" / archived.name
        archived.rename(returned)
        external = self.store.root / archived.name
        external.write_bytes(returned.read_bytes())
        unlink = Path.unlink

        def temporarily_unavailable(path, *args, **kwargs):
            if path == returned:
                raise PermissionError("temporary cleanup outage")
            unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", temporarily_unavailable):
            self.assertEqual(self.store.restore_archive(external), 1)
        self.assertTrue(returned.is_file())
        self.assertEqual(self.store.read(*keys[0]), original)
        self.assertFalse(materials.task_cards(self.store)["hasTrashFiles"])
        self.assertEqual(self.store.restore_returned(), 0)
        self.assertFalse(returned.exists())
        self.assertTrue(external.is_file())
        self.store.trash_captures(keys, move=move)
        archived_again, = trash.glob("*.lulucomments")
        archived_again.unlink()
        self.assertEqual(list(returned.parent.glob("*.lulucomments")), [])
        self.assertEqual(self.store.recent_tasks()["items"], [])

    def test_old_bookmarks_survive_and_new_bookmarks_pin_the_selected_capture(self):
        older, newer = capture(), capture(day=4)
        older["rows"][0]["text"], newer["rows"][0]["text"] = "旧原话", "新原话"
        self.store.save(older)
        self.store.save(newer)
        with self.store.connect() as db:
            db.execute("CREATE TABLE material_stars(work TEXT, cid TEXT, PRIMARY KEY(work,cid))")
            db.execute("INSERT INTO material_stars VALUES(?,?)", (older["id"], "101"))
        materials.prepare(self.store)
        cards = materials.task_cards(self.store)
        self.assertEqual(cards["starCount"],1)
        latest, old = cards["items"]
        materials.favorite(self.store, older["id"], "100", True, old["number"])
        materials.favorite(self.store, older["id"], "100", True, latest["number"])
        page = materials.favorite_lines(self.store)
        self.assertEqual([(r["text"], r["number"]) for r in page["items"]],
                         [("旧原话",old["number"]),("回复",latest["number"])])
        mark = page["items"][0]["bookmark"]
        self.assertEqual(materials.favorite_lines(self.store, "新原话")["items"],[])
        self.assertEqual(len(materials.favorite_lines(self.store, older["title"])["items"]),2)
        materials.favorite(self.store, older["id"], "100", False)
        rest, = materials.favorite_lines(self.store, before=mark)["items"]
        self.assertEqual((rest["text"],rest["root_text"]), ("回复","新原话"))

    def test_task_card_metadata_backfills_verified_old_captures_once(self):
        earlier, later, empty = capture(), capture(day=3), capture(day=4)
        earlier.update(workPublishedAt=1788508800, websiteTotal=145)
        later.update(workPublishedAt=1788595200, websiteTotal=True)
        empty.update(rows=[], replyTotal=0, websiteTotal=0)
        for item in (earlier, later, empty):
            self.store.save(item)
        with self.store.connect() as db:
            db.execute("DROP TABLE capture_publications")
            db.execute("DROP TABLE capture_comment_totals")
        items = materials.task_cards(self.store)["items"]
        self.assertEqual([(item["workPublishedAt"], item["websiteTotal"]) for item in items],
                         [(None, 0), (1788595200, None), (1788508800, 145)])
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM capture_comment_totals").fetchone()[0], 3)
            self.assertEqual(db.execute("SELECT count(*) FROM capture_publications").fetchone()[0], 3)
            self.assertEqual(db.execute("SELECT count(*) FROM material_lines").fetchone()[0], 0)
            db.execute("DELETE FROM capture_comment_totals WHERE digest=?", (items[-1]["digest"],))
            db.execute("UPDATE captures SET body=? WHERE number=?", (b"broken", items[-1]["number"]))
        self.assertIsNone(materials.task_cards(self.store)["items"][-1]["websiteTotal"])

    def test_identical_separate_tasks_survive_retry_and_reimport(self):
        item = capture()
        for task in ("batch-one", "batch-two", "batch-one"):
            self.store.save(item, origin=task)
        for task in ("desktop-one", "desktop-two", "desktop-two"):
            self.store.save(dict(item, taskId=task))
        cards = materials.task_cards(self.store)["items"]
        self.assertEqual([self.store.read(c["number"],c["digest"])["taskId"] for c in cards],
                         ["desktop-two", "desktop-one", "batch-two", "batch-one"])

    def test_recent_tasks_keep_collection_order_and_their_saved_publication(self):
        from datetime import datetime, timedelta, timezone

        start = datetime(2026, 11, 1, tzinfo=timezone.utc)
        for offset in range(41):
            result = capture()
            result["captured"] = (start + timedelta(minutes=offset)).isoformat()
            if offset == 40:
                result["workPublishedAt"] = 1788508800
            self.store.save(result)
        with self.store.connect() as db:
            db.execute("DROP TABLE capture_publications")
        page = self.store.recent_tasks()
        self.assertEqual(len(page["items"]), 40)
        self.assertEqual(page["items"][0]["workPublishedAt"], 1788508800)
        self.assertTrue(page["more"])
        self.store.save(dict(result, taskId="later", captured=(start + timedelta(days=1)).isoformat()))
        last = self.store.recent_tasks(after=page["items"][-1]["number"], ceiling=page["ceiling"])
        self.assertEqual([item["captured"] for item in last["items"]], [start.isoformat()])
        self.assertFalse(last["more"])
        self.assertIsNone(last["items"][0]["workPublishedAt"])

    def test_paged_list_is_stable_and_damaged_snapshot_does_not_hide_others(self):
        for i in range(44):
            self.store.save(capture(str(7708618636868453349+i)))
        first = self.store.entries()
        self.store.save(capture("9999999999999999999", day=4))
        last = self.store.entries(after=first["items"][-1]["number"])
        self.assertTrue(first["more"])
        self.assertFalse(last["more"])
        rows = first["items"] + last["items"]
        self.assertEqual(len({r["number"] for r in rows}), 44)
        self.assertEqual(self.store.entries(query=rows[4]["work"])["items"], [rows[4]])
        with self.store.connect() as db:
            db.execute("UPDATE captures SET body=? WHERE number=?", (b"changed", rows[0]["number"]))
        with self.assertRaisesRegex(ValueError, "无法核对"):
            self.store.read(rows[0]["number"], rows[0]["digest"])
        self.assertEqual(self.store.read(rows[1]["number"], rows[1]["digest"])["id"], rows[1]["work"])
        with self.assertRaises(ValueError):
            self.store.read(rows[1]["number"], rows[2]["digest"])

    def test_interrupted_transaction_and_unsafe_path_preserve_records(self):
        self.store.save(capture())
        with self.assertRaises(RuntimeError), self.store.connect() as db:
            db.execute("UPDATE captures SET title='损坏'")
            raise RuntimeError("interrupted")
        self.assertEqual(self.store.entries()["items"][0]["title"], capture()["title"])
        crash = subprocess.run([sys.executable, "-B", "-c",
            "import os,sqlite3,sys; db=sqlite3.connect(sys.argv[1]); "
            "db.execute(\"UPDATE captures SET title='中断写入'\"); os._exit(27)",
            str(self.store.root / ".comment-library/captures.sqlite3")], check=False)
        self.assertEqual(crash.returncode, 27)
        self.assertEqual(CommentLibrary(self.store.root).entries()["items"][0]["title"], capture()["title"])
        other_store = CommentLibrary(self.store.root / "second-library")
        other_store.save(capture())
        external = self.store.root / "outside"
        path = other_store.root / ".comment-library/captures.sqlite3-journal"
        path.symlink_to(external)
        with self.assertRaises(ValueError):
            other_store.save(capture(day=4))
        self.assertFalse(external.exists())

    def test_saved_replies_and_favorites_survive_partial_recapture_and_search_old_wording(self):
        original = capture()
        original["rows"][0]["text"] = "最早的说法"
        original["rows"][0]["thread"].append(dict(id="102", text="回应对方", likes=1, to="101"))
        original["replyTotal"] = original["rows"][0]["replies"] = 2
        self.store.save(original)
        self.assertEqual(materials.prepare(self.store), 0)
        work = original["id"]
        materials.favorite(self.store, work, "102", True)
        self.store.save(capture("7710000000000000001", day=4))
        newer = capture(day=3)
        newer["rows"][0].update(text="修改后的说法", thread_complete=False, thread=[], replies=2)
        newer.update(replyTotal=0, repliesComplete=False)
        self.store.save(newer)
        self.assertEqual(materials.prepare(self.store), 0)

        roots = materials.browse(self.store)["items"]
        self.assertEqual([r["work"] for r in roots], ["7710000000000000001", work])
        row = roots[1]
        self.assertEqual((row["text"], row["saved_replies"], row["fetched"]), ("修改后的说法", 2, 0))
        replies = materials.browse(self.store, thread=[row["number"], row["cid"]])["items"]
        self.assertEqual([r["text"] for r in replies], ["回复", "回应对方"])
        self.assertEqual(replies[1]["direct_text"], replies[0]["text"])
        self.assertEqual(replies[1]["root_text"], "最早的说法")
        starred, = materials.browse(CommentLibrary(self.store.root), stars=True)["items"]
        self.assertEqual((starred["work"], starred["cid"]), (work, "102"))
        old, = materials.browse(self.store, work=work, query="最早")["items"]
        self.assertEqual(old["captured"], original["captured"])
        self.assertNotEqual(old["number"], old["latest"])
        self.assertEqual(len(materials.browse(self.store, work=work, query="说法")["items"]), 1)
        materials.favorite(self.store, work, "102", False)
        self.assertEqual(materials.browse(self.store, stars=True)["items"], [])

    def test_material_paging_keeps_order_when_a_work_arrives_and_skips_damaged_captures(self):
        one = capture()
        one["rows"] = [dict(id=str(n), text=str(n), likes=n // 2, replies=0, thread=[]) for n in range(1, 72)]
        one["replyTotal"] = 0
        self.store.save(one)
        self.store.save(capture("7710000000000000001"))
        with self.store.connect() as db:
            db.execute("UPDATE captures SET body=? WHERE work=?", (b"damaged", "7710000000000000001"))
        self.assertEqual(materials.prepare(self.store), 1)
        page = materials.browse(self.store)
        self.assertTrue(page["more"])
        self.store.save(capture("7710000000000000002", day=4))
        self.assertEqual(materials.prepare(self.store), 1)
        last = materials.browse(self.store, ceiling=page["ceiling"], offset=len(page["items"]))
        rows = page["items"] + last["items"]
        self.assertFalse(last["more"])
        self.assertEqual([int(r["cid"]) for r in rows], sorted(range(1, 72), key=lambda n: (-(n // 2), n)))
        self.assertEqual(materials.browse(self.store)["items"][0]["work"], "7710000000000000002")

    def test_inconsistent_reply_status_cannot_enter_history(self):
        record = capture()
        record["rows"][0]["replies"] = 12
        with self.assertRaises(ValueError):
            self.store.save(record)
        record["repliesComplete"] = False
        self.store.save(record)
        self.assertEqual(self.store.entries()["items"][0]["status"], "partial")
