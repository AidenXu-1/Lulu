"""Exercise the native sidebar, local view, worker bridge, and saved CSV together."""
import csv
from threading import Event
import json
import time
import unittest
from unittest.mock import Mock, patch

from tests import test_extraction_main_window as shell_fixture
from tests.test_comment_collection import CommentPages, WORK, URL, page, root
from src.core.collect.comment_library import CommentLibrary


def snapshot():
    records = [root(n, likes=n // 2) for n in range(1, 206)]
    records[204].update(reply_comment_total=1, reply_comment=[dict(root(501), text="=1+1", reply_id="205")])
    source = CommentPages(WORK)
    page(source, 0, 70, records[:70])
    page(source, 70, 140, records[70:140])
    page(source, 140, None, records[140:])
    return source.snapshot("隔离作品", URL, "2026-11-26T12:00:00+08:00")


class CommentWorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        shell_fixture.ExtractionMainWindowTests.setUpClass()

    def setUp(self):
        self.fixture = shell_fixture.ExtractionMainWindowTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.main = self.fixture.main
        self.until = self.fixture.until
        self.addCleanup(self._wait_for_local_reads)

    def _wait_for_local_reads(self):
        self.until(lambda: all(not owner._disk_workers for owner in
            (self.main.comment_page, self.main.comment_library_page) if owner is not None))

    def js(self, code):
        values = []
        self.main.comment_page.view.page().runJavaScript(code, values.append)
        self.until(lambda: bool(values))
        return values[0]

    def test_stuck_expand_does_not_starve_the_next_thread(self):
        from src.core.collect.douyin_comments import _read_replies
        from types import SimpleNamespace

        self.main._switch_page(10)
        self.until(lambda: self.main.comment_page.view.bridge.is_ready)
        self.js("""document.body.innerHTML = '<section data-e2e="comment-list">' +
            '<div data-e2e="comment-item"><button>展开2条回复</button></div>' +
            '<div data-e2e="comment-item"><button>展开1条回复</button></div></section>';
            window.clicks = [0,0];
            document.querySelectorAll('button').forEach((e,i) => e.onclick = () => {
                window.clicks[i]++;
                if (i === 0) { const copy = e.cloneNode(true); copy.onclick = e.onclick; e.replaceWith(copy); }
            });""")
        source = CommentPages(WORK)
        page(source, 0, None, [root(1, replies=2), root(2, replies=1)])
        def run_js(script, *args, timeout):
            return self.js("(function(){" + script + "}).apply(null," + json.dumps(args) + ")")
        def drain(browser, pages, seconds, cancelled):
            if self.js("window.clicks[1]") and not pages.reply_owner:
                page(pages, 0, None, [dict(cid="21", reply_id="2")], parent=2, total=1)
        browser = SimpleNamespace(url=URL, run_js=run_js)
        class Clock:
            value = 0
            def monotonic(self):
                self.value += 0.25
                if self.value > 100:
                    raise AssertionError("回复读取未能结束")
                return self.value
        with patch("src.core.collect.douyin_comments._drain", side_effect=drain), \
                patch("src.core.collect.douyin_comments.time", Clock()):
            _read_replies(browser, source, lambda message: None, lambda: False, lambda: False)
        self.assertEqual(set(source.reply_owner), {"21"})
        self.assertFalse(source.replies_complete())
        self.assertLessEqual(self.js("window.clicks[0]"), 2)

    def open_recent(self, index=0):
        self.until(lambda: self.js(f"document.querySelectorAll('.collection-card').length > {index}"))
        self.js(f"document.querySelectorAll('.collection-card')[{index}].click()")
        self.until(lambda: self.main.stack.currentIndex() == 11 and self.main.comment_library_page.view.bridge.is_ready)
        self.until(lambda: self.library_js("!document.querySelector('.results').hidden"))

    def test_recent_card_waits_on_source_and_navigation_can_cancel_open(self):
        item = dict(snapshot(), title="应该直接打开的记录")
        CommentLibrary().save(item)
        self.main._switch_page(10)
        self.until(lambda: self.js("!!document.querySelector('.collection-card')"))
        real_read = CommentLibrary.read
        entered, release = Event(), Event()

        def slow_read(store, number, digest):
            entered.set()
            if not release.wait(10):
                raise TimeoutError("测试未释放读取")
            return real_read(store, number, digest)

        with patch.object(CommentLibrary, "read", slow_read):
            try:
                self.js("document.querySelector('.collection-card').click()")
                self.until(entered.is_set)
                self.assertEqual(self.main.stack.currentIndex(), 10)
                self.assertTrue(self.js("!document.getElementById('collection-tasks').hidden"))
                self.main._switch_page(0)
            finally:
                release.set()
            self.until(lambda: not self.main.comment_library_page._disk_workers)
            self.until(lambda: self.library_js("!document.getElementById('catalog').hidden"))
            self.assertEqual(self.main.stack.currentIndex(), 0)

        self.main._switch_page(10)
        self.open_recent()
        js = self.library_js
        self.assertEqual(js("document.getElementById('record-title').textContent"), item["title"])
        self.assertTrue(js("document.getElementById('catalog').hidden"))
        self.assertEqual(js("document.getElementById('record-summary').textContent"), "")
        self.until(lambda: not getattr(self.main, "_comment_record_cover", None))

    def test_delete_only_this_task_then_restore_from_library(self):
        from tests.test_comment_library import capture
        store = CommentLibrary()
        for item in (capture(), capture(day=4)):
            store.save(item)
        latest, older = store.recent_tasks()["items"]
        self.main._switch_page(10)
        self.open_recent()
        js = self.library_js
        js("document.getElementById('record-delete').click()")
        self.assertTrue(js("document.getElementById('delete-capture-dialog').open"))
        self.assertIn("2026-11-04", js("document.querySelector('#delete-capture-subject time').textContent"))
        self.main._switch_page(10)
        self.open_recent(1)
        self.assertFalse(js("document.getElementById('delete-capture-dialog').open"))
        self.assertIn("2026-11-02", js("document.getElementById('record-time').textContent"))
        js("document.getElementById('record-delete').click(); document.getElementById('delete-capture-cancel').click()")
        self.assertEqual(len(store.recent_tasks()["items"]), 2)
        self.main._switch_page(10)
        self.open_recent()
        trash = self.fixture.root / "system-trash"
        trash.mkdir()
        with patch("src.core.trash_cleanup.move_to_system_trash", side_effect=lambda path: path.rename(trash/path.name)):
            js("document.getElementById('record-delete').click(); document.getElementById('delete-capture-confirm').click()")
            self.until(lambda: js("!document.getElementById('feed-recover').hidden"))
        self.assertEqual(store.recent_tasks()["items"], [older])
        self.assertTrue(js("document.getElementById('feed-deleted').hidden"))
        self.until(lambda: js("document.querySelectorAll('.record-open').length === 1"))
        self.main._switch_page(10)
        self.until(lambda: self.js("document.querySelectorAll('.collection-card').length === 1"))
        self.main._switch_page(11)
        bundle, = trash.glob("*.lulucomments")
        self.until(lambda: js("!document.getElementById('feed-recover').hidden"))
        with patch("src.ui.comment_collection.QFileDialog.getOpenFileName", return_value=(str(bundle), "")):
            js("document.getElementById('feed-recover').click()")
            self.until(lambda: js("document.querySelectorAll('.record-open').length === 2"))
        self.assertTrue(js("document.getElementById('feed-recover').hidden"))
        self.assertEqual(store.recent_tasks()["items"], [latest, older])

    def test_delete_recent_card_keeps_other_capture_and_updates_library(self):
        from tests.test_comment_library import capture
        store = CommentLibrary()
        for item in (capture(), capture(day=4)):
            store.save(item)
        latest, older = store.recent_tasks()["items"]
        self.main._switch_page(10)
        self.open_recent()
        self.assertIn("2026-11-04", self.library_js("document.querySelector('#record-time').textContent"))
        self.main._switch_page(10)
        js = self.js
        self.until(lambda: js("document.querySelectorAll('.delete-recent-task').length === 2"))
        js("""const remove = document.querySelector('.delete-recent-task');
            const card = remove.previousElementSibling;
            card.dispatchEvent(new PointerEvent('pointerenter'));""")
        self.until(lambda: bool(getattr(self.main, "_ready_comment_record", None)))
        self.assertTrue(js("""(() => {
          const rect = remove.getBoundingClientRect();
          return remove.parentNode === card.parentNode && !card.contains(remove) &&
            document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2) === remove;
        })()"""))
        js("remove.click()")
        self.assertEqual(self.main.stack.currentIndex(), 10)
        self.assertTrue(js("document.querySelector('#delete-capture-dialog').open"))
        self.assertIn("2026/11/04", js("document.querySelector('#delete-capture-subject time').textContent"))
        js("document.querySelector('#delete-capture-cancel').click()")
        self.assertEqual(store.recent_tasks()["items"], [latest, older])

        trash = self.fixture.root / "system-trash"
        trash.mkdir()
        def move_to_test_trash(path):
            path.rename(trash / path.name)
        with patch("src.core.trash_cleanup.move_to_system_trash",
                   side_effect=OSError("废纸篓暂不可用")) as move:
            js("remove.click(); document.querySelector('#delete-capture-confirm').click()")
            self.until(lambda: js("document.querySelector('#delete-capture-status').textContent") == "废纸篓暂不可用")
            self.assertTrue(js("document.querySelector('#delete-capture-dialog').open"))
            self.assertFalse(js("document.querySelector('#delete-capture-confirm').disabled"))
            self.assertEqual(store.recent_tasks()["items"], [latest, older])

            move.side_effect = move_to_test_trash
            js("document.querySelector('#delete-capture-confirm').click()")
            self.until(lambda: js("""!document.querySelector('#delete-capture-dialog').open &&
                !document.querySelector('.collection-cards').hasAttribute('aria-busy') &&
                document.querySelectorAll('.collection-card').length === 1"""))
            self.assertEqual(move.call_count, 2)
        self.assertEqual(self.main.stack.currentIndex(), 10)
        self.assertFalse(getattr(self.main, "_prepared_comment_record", None))
        self.assertEqual(store.recent_tasks()["items"], [older])
        bundle, = trash.glob("*.lulucomments")
        saved, = json.loads(bundle.read_text())["records"]
        self.assertEqual((saved["number"], saved["digest"]), (latest["number"], latest["digest"]))
        self.main._switch_page(11)
        self.until(lambda: self.library_js("document.querySelectorAll('.record-open').length === 1"))
        self.assertTrue(self.library_js("document.querySelector('#record').hidden"))
        self.assertEqual(self.library_js("document.querySelector('.record-open').dataset.number"), str(older["number"]))
        self.assertFalse(self.library_js("document.querySelector('#feed-recover').hidden"))

    def test_recent_delete_preserves_loaded_pages_and_scroll_position(self):
        from datetime import datetime, timedelta, timezone
        from tests.test_comment_library import capture

        store = CommentLibrary()
        start = datetime(2026, 9, 1, tzinfo=timezone.utc)
        for index in range(46):
            store.save(dict(capture(), captured=(start + timedelta(hours=index)).isoformat()))
        self.main.resize(880, 720)
        self.main._switch_page(10)
        js = self.js
        self.until(lambda: js("document.querySelectorAll('.collection-card').length === 40"))
        js("document.querySelector('#recent-more').click()")
        self.until(lambda: js("document.querySelectorAll('.collection-card').length === 46"))
        js("""const scroller = document.querySelector('.collection-scroll');
            const buttons = document.querySelectorAll('.delete-recent-task');
            scroller.scrollTop = scroller.scrollHeight;
            const oldTop = scroller.scrollTop;
            const neighbor = buttons[43].closest('.collection-card-entry');
            const neighborTop = neighbor.getBoundingClientRect().top;
            buttons[44].click();""")
        trash = self.fixture.root / "system-trash"
        trash.mkdir()
        with patch("src.core.trash_cleanup.move_to_system_trash", side_effect=lambda path: path.rename(trash / path.name)):
            js("document.querySelector('#delete-capture-confirm').click()")
            self.until(lambda: js("""!document.querySelector('#delete-capture-dialog').open &&
                !document.querySelector('.collection-cards').hasAttribute('aria-busy')"""))
        self.assertEqual(js("document.querySelectorAll('.collection-card').length"), 45)
        self.assertTrue(js("neighbor.isConnected && document.querySelector('#recent-more').hidden"))
        self.assertTrue(js("oldTop > 0 && Math.abs(neighbor.getBoundingClientRect().top - neighborTop) < 190"))
        self.main._switch_page(11)
        self.main._switch_page(10)
        self.until(lambda: js("!document.querySelector('.collection-cards').hasAttribute('aria-busy')"))
        self.assertEqual(js("document.querySelectorAll('.collection-card').length"), 45)

    def test_recent_delete_does_not_cancel_opening_another_library_record(self):
        from tests.test_comment_library import capture

        store = CommentLibrary()
        store.save(dict(capture(), title="要打开的记录"))
        store.save(dict(capture(day=4), title="要删除的记录"))
        removed, kept = store.recent_tasks()["items"]
        self.main._switch_page(11)
        js = self.library_js
        self.until(lambda: js("document.querySelectorAll('.task-card').length === 2"))
        self.main._switch_page(10)
        self.until(lambda: self.js("document.querySelectorAll('.collection-card').length === 2"))
        moving, release_move, reading, release_read = (Event() for _ in range(4))
        trash = self.fixture.root / "system-trash"
        trash.mkdir()
        real_read = CommentLibrary.read

        def move(path):
            moving.set()
            if not release_move.wait(8):
                raise TimeoutError("测试未释放废纸篓操作")
            path.rename(trash / path.name)

        def read(owner, number, digest):
            result = real_read(owner, number, digest)
            if number == kept["number"]:
                reading.set()
                if not release_read.wait(8):
                    raise TimeoutError("测试未释放记录读取")
            return result

        with patch("src.core.trash_cleanup.move_to_system_trash", side_effect=move), patch.object(CommentLibrary, "read", read):
            try:
                self.js("""document.querySelector('.delete-recent-task').click();
                    document.querySelector('#delete-capture-confirm').click()""")
                self.until(moving.is_set)
                self.main._switch_page(11)
                self.until(lambda: js("!document.querySelector('#catalog-items').inert"))
                js("""const card = document.querySelectorAll('.task-card')[1];
                    card.dispatchEvent(new MouseEvent('click',{bubbles:true,detail:1}));
                    card.dispatchEvent(new MouseEvent('click',{bubbles:true,detail:2}));
                    card.dispatchEvent(new MouseEvent('dblclick',{bubbles:true,detail:2}));""")
                self.until(reading.is_set)
                release_move.set()
                self.until(lambda: js(f"!document.querySelector('.task-card[data-number=\"{removed['number']}\"]')"))
                release_read.set()
                self.until(lambda: js("!document.querySelector('.results').hidden"))
                self.assertEqual(js("document.querySelector('#record-title').textContent"), kept["title"])
            finally:
                release_read.set()
                release_move.set()
                self._wait_for_local_reads()

    def test_deleted_record_closes_pending_confirmation_on_other_page(self):
        from tests.test_comment_library import capture

        store = CommentLibrary()
        for item in (capture(), capture(day=4)):
            store.save(item)
        self.main._switch_page(10)
        self.until(lambda: self.js("document.querySelectorAll('.collection-card').length === 2"))
        self.js("document.querySelector('.delete-recent-task').click()")
        self.assertTrue(self.js("document.querySelector('#delete-capture-dialog').open"))
        self.main._switch_page(11)
        js = self.library_js
        self.until(lambda: js("document.querySelectorAll('.task-card').length === 2"))
        js("document.querySelector('.task-card').click()")
        self.until(lambda: js("!document.querySelector('.results').hidden"))
        trash = self.fixture.root / "system-trash"
        trash.mkdir()
        with patch("src.core.trash_cleanup.move_to_system_trash", side_effect=lambda path: path.rename(trash / path.name)) as move:
            js("""document.querySelector('#record-delete').click();
                document.querySelector('#delete-capture-confirm').click()""")
            self.until(lambda: js("!document.querySelector('#feed-recover').hidden"))
            self.main._switch_page(10)
            self.until(lambda: self.js("document.querySelectorAll('.collection-card').length === 1"))
            self.assertFalse(self.js("document.querySelector('#delete-capture-dialog').open"))
            move.assert_called_once()

    def test_library_reentry_keeps_loaded_cards_and_scroll(self):
        from datetime import datetime, timedelta, timezone
        from tests.test_comment_library import capture

        store = CommentLibrary()
        start = datetime(2026, 9, 1, tzinfo=timezone.utc)
        for index in range(46):
            store.save(dict(capture(), captured=(start + timedelta(hours=index)).isoformat()))
        self.main.resize(880, 720)
        self.main._switch_page(11)
        js = self.library_js
        self.until(lambda: js("document.querySelectorAll('.task-card').length === 40"))
        js("document.querySelector('#catalog-action').click()")
        self.until(lambda: js("document.querySelectorAll('.task-card').length === 46"))
        js("""const journal = document.querySelector('.catalog-scroll');
            journal.scrollTop = journal.scrollHeight;
            const positionBefore = journal.scrollTop;
            const lastCard = document.querySelectorAll('.task-card')[45];""")
        self.assertTrue(js("positionBefore > 0"))
        self.main._switch_page(10)
        self.main._switch_page(11)
        self.until(lambda: js("!document.querySelector('#catalog-items').inert"))
        self.assertEqual(js("document.querySelectorAll('.task-card').length"), 46)
        self.assertTrue(js("lastCard.isConnected && Math.abs(journal.scrollTop - positionBefore) <= 1"))
        self.assertTrue(js("document.querySelector('#catalog-action').hidden"))
        js("lastCard.click()")
        self.until(lambda: js("!document.querySelector('.results').hidden"))
        self.main._switch_page(10)
        self.main._switch_page(11)
        js("document.querySelector('#library-back').click()")
        self.until(lambda: js("!document.querySelector('#catalog-items').inert"))
        self.assertTrue(js("lastCard.isConnected && Math.abs(journal.scrollTop - positionBefore) <= 1"))

    def test_quote_disables_submission_when_its_source_is_deleted(self):
        from tests.test_comment_library import capture

        CommentLibrary().save(capture())
        self.main._switch_page(11)
        js = self.library_js
        self.until(lambda: js("!!document.querySelector('.task-card')"))
        js("document.querySelector('.task-card').click()")
        self.until(lambda: js("!document.querySelector('.results').hidden"))
        js("document.querySelector('#select-all').click(); document.querySelector('#record-cite').click()")
        self.until(lambda: js("document.querySelector('#quote-dialog').open && !document.querySelector('#quote-save').disabled"))
        self.main._switch_page(10)
        self.until(lambda: self.js("!!document.querySelector('.delete-recent-task')"))
        trash = self.fixture.root / "system-trash"
        trash.mkdir()
        with patch("src.core.trash_cleanup.move_to_system_trash", side_effect=lambda path: path.rename(trash / path.name)):
            self.js("""document.querySelector('.delete-recent-task').click();
                document.querySelector('#delete-capture-confirm').click()""")
            self.until(lambda: self.js("!document.querySelector('.delete-recent-task')"))
        self.main._switch_page(11)
        self.until(lambda: js("document.querySelector('#record').hidden"))
        self.assertTrue(js("document.querySelector('#quote-dialog').open"))
        self.assertTrue(js("document.querySelector('#quote-save').disabled"))
        self.assertIn("来源已被删除", js("document.querySelector('#quote-note').textContent"))
        js("document.querySelector('#quote-dialog [value=cancel]').click()")
        self.assertFalse(js("document.querySelector('#quote-dialog').open"))

    def test_selects_tasks_directly_and_trashes_all_matching_pages(self):
        from datetime import datetime, timedelta, timezone
        from tests.test_comment_library import capture
        store = CommentLibrary()
        start = datetime(2026, 9, 1, tzinfo=timezone.utc)
        for index in range(43):
            label = "采集目标" if index else "其他作品"
            store.save(dict(capture(), title=label, captured=(start+timedelta(days=index)).isoformat()))
        self.main._switch_page(11)
        self.until(lambda: self.main.comment_library_page.view.bridge.is_ready)
        js = self.library_js
        self.until(lambda: js("document.querySelectorAll('.record-open').length === 40"))
        js("""const search = document.getElementById('catalog-search');
          search.value = '采集目标'; search.dispatchEvent(new Event('input'));""")
        self.until(lambda: js("document.querySelectorAll('.record-open').length === 40 && !document.getElementById('catalog-items').inert"))
        self.assertTrue(js("""(() => {
          const search = document.querySelector(".catalog-search").getBoundingClientRect();
          const actions = document.querySelector("#task-actions").getBoundingClientRect();
          return actions.left >= search.right && Math.abs(actions.top - search.top) < 4 &&
            !document.querySelector("#feed-manage, #task-manager");
        })()"""))
        self.assertEqual(js("document.querySelectorAll('.task-pick input[type=checkbox]').length"), 40)
        js("document.querySelectorAll('.task-pick input')[1].click(); document.querySelectorAll('.task-pick input')[3].click()")
        self.assertEqual(js("document.querySelectorAll('.task-pick input:checked').length"), 2)
        self.assertEqual(js("document.getElementById('task-selected').textContent"), "已选 2 项")
        js("document.querySelectorAll('.record-open')[1].click()")
        self.until(lambda: js("!document.querySelector('.results').hidden"))
        self.assertTrue(js("document.getElementById('task-actions').hidden"))
        js("document.getElementById('library-back').click()")
        self.assertEqual(js("document.querySelectorAll('.task-pick input:checked').length"), 2)
        trash = self.fixture.root / "system-trash"
        trash.mkdir()
        with patch("src.core.trash_cleanup.move_to_system_trash", side_effect=lambda path: path.rename(trash/path.name)) as move:
            js("document.getElementById('task-delete-selected').click(); document.getElementById('delete-capture-cancel').click()")
            move.assert_not_called()
            js("document.getElementById('task-select-all').click()")
            self.until(lambda: js("document.getElementById('task-selected').textContent") == "已选 42 项")
            js("document.getElementById('task-select-all').click()")
            self.assertTrue(js("document.getElementById('task-delete-selected').disabled"))
            js("document.getElementById('task-select-all').click()")
            self.until(lambda: js("document.getElementById('task-selected').textContent") == "已选 42 项")
            js("document.getElementById('task-delete-selected').click()")
            self.assertEqual(js("document.querySelector('#delete-capture-subject strong').textContent"), "42 项采集记录")
            js("document.getElementById('delete-capture-confirm').click()")
            self.until(lambda: js("!document.getElementById('feed-recover').hidden"))
        move.assert_called_once()
        one, = store.recent_tasks()["items"]
        self.assertEqual(one["title"], "其他作品")
        bundle, = trash.glob("*.lulucomments")
        self.assertEqual(len(json.loads(bundle.read_text())["records"]), 42)

    def test_hover_prepares_exact_record_and_click_reuses_it(self):
        from tests.test_comment_library import capture
        store = CommentLibrary()
        store.save(capture())
        store.save(dict(capture(day=4), title="较新的作品"))
        self.main._switch_page(10)
        self.until(lambda: self.js("document.querySelectorAll('.collection-card').length === 2"))
        read = CommentLibrary.read
        with (patch.object(CommentLibrary, "read", autospec=True, side_effect=read) as tracked,
              patch.object(self.main.center_wrap, "grab", wraps=self.main.center_wrap.grab) as frames):
            self.js("document.querySelectorAll('.collection-card')[1].dispatchEvent(new PointerEvent('pointerenter'))")
            self.until(lambda: bool(getattr(self.main, "_ready_comment_record", None)))
            self.assertEqual(self.main.stack.currentIndex(), 10)
            frames.assert_called_once()
            self.open_recent(1)
            self.assertEqual(tracked.call_count, 1)
            frames.assert_called_once()
            self.assertIn("2026-11-02", self.library_js("document.getElementById('record-time').textContent"))

    def test_export_dialog_distinguishes_unread_replies_and_login(self):
        source = CommentPages(WORK)
        page(source, 0, None, [root(1, replies=4)])
        result = source.snapshot("作品", URL, "2026-11-27T12:00:00+08:00")
        result["replyNotice"] = "抖音提示需要登录或验证，请检查抖音登录后重试"
        with patch("src.ui.comment_collection.collect_comments", return_value=result):
            self.main._switch_page(10)
            self.until(lambda: self.main.comment_page.view.bridge.is_ready)
            self.js(f"document.querySelector('#work-url').value='{URL}'; document.querySelector('.read').click()")
            self.until(lambda: self.js("document.querySelector('#link-status').textContent") == result["replyNotice"])
            self.open_recent()
            js = self.library_js
            js("document.querySelector('#select-all').click(); document.querySelector('#export').click()")
            label = js("document.querySelector('#include-label').textContent")
            self.assertIn("4 条", label)
            self.assertIn("0 条", label)
            self.assertTrue(js("document.querySelector('#include-replies').disabled"))

    def test_live_login_uses_browser_selected_in_homepage(self):
        controller = self.main.live_controller
        choices = [("Chrome", "/fixture/Chrome"), ("Edge", "/fixture/Edge")]
        with patch.object(controller, "call"), \
                patch("src.ui.approved_collection._detect_browsers", return_value=choices):
            self.main._switch_page(5)
            home = self.main.collection_page
            home._browser(lambda *args, **kwargs: None, name="Edge")
            controller.connected = True
            self.main._switch_page(9)
            live = self.main.live_recording_page
            try:
                with patch.object(live, "_start_browser_login") as start:
                    live._settings("login")
                    live.browser_login.click()
                    start.assert_called_once_with(browser_path="/fixture/Edge")
            finally:
                live.credentials.reject()

    def test_login_is_shared_with_homepage_and_keeps_the_work(self):
        controller = self.main.live_controller
        with patch.object(controller, "call"), patch("src.ui.comment_collection.collect_comments", return_value=snapshot()) as read:
            self.main._switch_page(10)
            page = self.main.comment_page
            service = self.main.live_recording_page
            controller.connected = True
            controller.login_presence = {}
            controller.activity_changed.emit()
            self.until(lambda: page.view.bridge.is_ready and self.js("!document.querySelector('#account-login').disabled"))
            self.js(f"document.querySelector('#work-url').value='{URL}';document.querySelector('.read').click()")
            self.until(lambda: self.js("document.querySelector('.collection-card .root-count')?.textContent") == "205")
            def start(*, browser_path, feedback):
                service._collection_login = True
                controller.login_worker = Mock()
                controller.activity_changed.emit()
                feedback("正在打开专用浏览器…")
            with patch.object(service, "_start_browser_login", side_effect=start) as worker:
                self.js("document.querySelector('#account-login').click();document.querySelector('#account-login').click()")
                self.until(lambda: self.js("document.querySelector('#account-login').textContent") == "取消登录")
                self.assertEqual(worker.call_count, 1)
                self.assertTrue(self.js("document.querySelector('.read').disabled"))
                self.main._switch_page(5)
                home = self.main.collection_page
                self.until(lambda: home.approved.bridge.is_ready)
                self.assertTrue(home._payload()["loginActive"])
                def home_js(code):
                    values = []
                    home.approved.page().runJavaScript(code, values.append)
                    self.until(lambda: bool(values))
                    return values[0]

                self.until(lambda: home_js("document.getElementById('loginButton').textContent") == "取消登录")
                home_js("document.getElementById('loginButton').click()")
                self.until(lambda: controller.login_worker.requestInterruption.called)
                controller.login_worker.requestInterruption.assert_called_once()
                service._login_cancelled = False
                controller.login_worker = None
                service._collection_login = False
                controller.activity_changed.emit()
                home._publish(force=True)
                self.until(lambda: home_js("document.getElementById('loginButton').textContent") == "登录")
                home_js("document.getElementById('loginButton').click()")
                self.until(lambda: worker.call_count == 2)
                self.assertEqual(worker.call_args_list[0].kwargs["browser_path"], worker.call_args_list[1].kwargs["browser_path"])
                controller.login_worker = None
                service._collection_login = False
                controller.login_presence = {"source": "browser", "browser": True, "cookie": True}
                controller.activity_changed.emit()
                self.assertTrue(home._payload()["loggedIn"])
                self.main._switch_page(10)
                self.until(lambda: self.js("document.querySelector('#account-login').textContent") == "检查登录")
                self.assertEqual(self.js("document.querySelector('#account-status span').textContent"), "已登录")
                self.assertEqual(self.js("document.querySelector('.collection-card .root-count').textContent"), "205")
                self.assertTrue(self.js("document.querySelector('.results').hidden"))
                self.assertEqual(self.js("document.querySelector('#work-url').value"), URL)
                read.assert_called_once()
                self.assertIs(page, self.main.comment_page)

    def test_account_layout_and_native_paper(self):
        self.main._switch_page(10)
        self.main._warm_comment_library()
        self.until(lambda: self.main.comment_page.view.bridge.is_ready)
        self.assertTrue(self.main.center_wrap.property("paperTextureActive"))
        self.assertEqual(self.main.comment_page.view.page().backgroundColor().alpha(), 0)
        self.assertTrue(self.js("""[document.documentElement,document.body,document.querySelector('main')].every(el => {
            const s=getComputedStyle(el);return s.backgroundColor==='rgba(0, 0, 0, 0)' && s.backgroundImage==='none';
        })"""))
        for width in (1480, 840, 620, 375):
            self.main.comment_page.resize(width, 800)
            self.until(lambda: self.js("innerWidth") == width)
            with self.subTest(width=width):
                self.assertTrue(self.js("""(() => {
                    const get = s => document.querySelector(s);
                    const box = s => get(s).getBoundingClientRect();
                    const top = box('#collection-tasks').top;
                    const label = get('#account-status span');
                    label.textContent = '等待浏览器登录';
                    const account = box('.account'), form = box('#load-form'), link = box('.form-line');
                    get('#link-status').textContent = '抖音提示需要验证，请检查登录后重试。';
                    return box('.link-heading label').right <= account.left &&
                        account.right <= form.right && account.bottom < link.top &&
                        link.right <= innerWidth && top === box('#collection-tasks').top;
                })()"""))

    def test_sidebar_icon_and_pointer_focus_on_work_url(self):
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtTest import QTest

        entry = self.main.workbench_navigation.rows[10]

        def visible_icon_pixels():
            icon = entry.layout().itemAt(0).widget().pixmap().toImage()
            return sum(icon.pixelColor(x, y).alpha() > 0 for x in range(icon.width())
                       for y in range(icon.height()))

        self.assertGreater(visible_icon_pixels(), 20)
        QTest.mouseClick(entry, Qt.MouseButton.LeftButton)
        self.until(lambda: self.main.comment_page and self.main.comment_page.view.bridge.is_ready)
        self.assertGreater(visible_icon_pixels(), 20)
        view = self.main.comment_page.view
        position = json.loads(self.js("""JSON.stringify((() => {
            const r = document.querySelector('#work-url').getBoundingClientRect();
            return [r.left + r.width / 2, r.top + r.height / 2];
        })())"""))
        style = """JSON.stringify(['.url-wrap','#work-url'].map(selector => {
            const s = getComputedStyle(document.querySelector(selector));
            return [s.borderColor,s.borderWidth,s.outlineStyle,s.boxShadow];
        }))"""
        resting = self.js(style)
        point = QPoint(*(round(value * view.zoomFactor()) for value in position))
        QTest.mouseClick(view.focusProxy(), Qt.MouseButton.LeftButton, pos=point)
        self.until(lambda: self.js("document.activeElement.id") == "work-url")
        self.assertEqual(self.js(style), resting)

    def library_js(self, code):
        values = []
        self.main.comment_library_page.view.page().runJavaScript(code, values.append)
        self.until(lambda: bool(values))
        return values[0]

    def test_material_search_favorite_and_quote_into_existing_document(self):
        from tests.test_comment_library import capture
        from src.core import library
        draft = library.save_document("已有的正文", "这周的创作稿")
        store = CommentLibrary()
        first, second = capture(), capture("7721000000000000001", day=3)
        first["rows"][0]["text"] = "最担心爸妈生病"
        second["rows"][0]["thread"][0]["text"] = "我也担心爸妈生病"
        store.save(first)
        store.save(second)
        self.main._switch_page(11)
        self.until(lambda: self.main.comment_library_page.view.bridge.is_ready)
        js = self.library_js
        self.until(lambda: js("document.querySelectorAll('.task-card').length") == 2)
        self.assertEqual(js("document.querySelectorAll('#catalog-items .material').length"), 0)
        self.assertTrue(js("document.querySelector('#feed-stars').hidden"))
        js("document.dispatchEvent(new KeyboardEvent('keydown',{key:'f',metaKey:true}))")
        self.assertEqual(js("document.activeElement.id"), "catalog-search")
        js("const search=document.querySelector('#catalog-search');search.value='爸妈生病';search.dispatchEvent(new Event('input'))")
        self.until(lambda: js("!document.querySelector('#catalog-items').inert && document.querySelectorAll('.task-card').length === 2"))
        js("document.querySelector('.task-card').click()")
        self.until(lambda: js("document.querySelector('#material-items mark')?.textContent") == "爸妈生病")
        self.assertIn("一级", js("document.querySelector('#material-items .reply-context').textContent"))
        js("document.querySelector('#material-items input').click();document.querySelector('#material-items .star').click()")
        self.until(lambda: js("document.querySelector('#material-items .star').getAttribute('aria-pressed')") == "true")
        js("document.querySelector('#library-back').click(); document.querySelectorAll('.task-card')[1].click()")
        self.until(lambda: js("document.querySelector('#material-items .material-text')?.textContent") == "最担心爸妈生病")
        js("document.querySelector('#material-items input').click();document.querySelector('#library-back').click();document.querySelector('#feed-stars').click()")
        self.until(lambda: js("document.querySelector('#material-items .material-text')?.textContent") == "我也担心爸妈生病")
        self.assertTrue(js("document.querySelector('#catalog-items').hidden"))
        self.assertEqual(js("document.querySelector('#catalog-search').value"), "")
        self.assertIn(second["title"], js("document.querySelector('.favorite-source').textContent"))
        self.assertEqual(js("document.querySelector('#feed-picked').textContent"), "已选 2 条")
        self.main.resize(800,760)
        self.assertTrue(js("document.documentElement.scrollWidth <= innerWidth"))
        js("document.querySelector('#feed-cite').click()")
        self.until(lambda: js("document.querySelector('#quote-target').options.length") == 2)
        js(f"document.querySelector('#quote-target').value='{draft}';document.querySelector('#quote-save').click()")
        self.until(lambda: self.main.stack.currentIndex() == 2)
        editor = self.main.library_page
        self.until(lambda: editor.ready)
        def current_draft():
            values = []
            editor.view.page().runJavaScript("window.lulu?.state.doc?.id || ''", values.append)
            self.until(lambda: bool(values))
            return values[0]
        self.until(lambda: current_draft() == draft)
        body = library.load_markdown(draft)
        for expected in ("已有的正文", "我也担心爸妈生病", "最担心爸妈生病", "回应原话：一级", first["shortUrl"], second["shortUrl"]):
            self.assertIn(expected, body)
        self.main.library_page.shutdown()

    def test_bookmarks_open_pinned_text_and_return_to_the_filtered_journal(self):
        from tests.test_comment_library import capture
        older, newer = capture(), capture(day=4)
        older["rows"][0]["text"], newer["rows"][0]["text"] = "最初说法", "更改说法"
        store = CommentLibrary()
        for item in (older, newer):
            store.save(item)
        self.main._switch_page(11)
        js = self.library_js
        self.until(lambda: js("document.querySelectorAll('.task-card').length") == 2)
        js("const q=document.querySelector('#catalog-search');q.value='最初';q.dispatchEvent(new Event('input'))")
        self.until(lambda: js("document.querySelectorAll('.task-card').length") == 1)
        js("document.querySelector('.task-card').click()")
        self.until(lambda: js("!!document.querySelector('#material-items .material .star')"))
        js("document.querySelector('#material-items .star').click()")
        self.until(lambda: js("document.querySelector('#material-items .star').getAttribute('aria-pressed')") == "true")
        js("document.querySelector('#library-back').click();document.querySelector('#feed-stars').click()")
        self.until(lambda: js("document.querySelector('#material-items .material-text')?.textContent") == "最初说法")
        self.assertEqual(js("document.querySelectorAll('#material-items .material').length"),1)
        js("q.value='更改';q.dispatchEvent(new Event('input'))")
        self.until(lambda: "没有找到匹配的收藏" in js("document.querySelector('#catalog-feedback').textContent"))
        js("q.value='';q.dispatchEvent(new Event('input'))")
        self.until(lambda: js("!!document.querySelector('#material-items .star')"))
        js("document.querySelector('#material-items .star').click()")
        self.until(lambda: "还没有收藏" in js("document.querySelector('#catalog-feedback').textContent"))
        js("document.querySelector('#library-back').click()")
        self.assertTrue(js("document.querySelector('#feed-stars').hidden"))
        self.assertEqual(js("q.value"), "最初")
        self.assertEqual(js("document.activeElement.id"), "catalog-search")

    def test_star_and_quote_the_open_task_even_after_the_same_work_changes(self):
        from src.core import library
        from tests.test_comment_library import capture
        store = CommentLibrary()
        older, latest = capture(), capture(day=3)
        older["rows"][0]["text"] = "当时收藏的原话"
        latest["rows"][0]["text"] = "后来改过的原话"
        store.save(older)
        store.save(latest)
        self.main._switch_page(11)
        js = self.library_js
        self.until(lambda: js("document.querySelectorAll('.task-card').length") == 2)
        js("document.querySelectorAll('.task-card')[1].click()")
        self.until(lambda: js("!!document.querySelector('#rows td.text .star')"))
        js("document.querySelector('#rows td.text .star').click()")
        self.until(lambda: js("document.querySelector('#rows td.text .star').getAttribute('aria-pressed')") == "true")
        self.assertFalse(js("document.querySelector('#select-all').checked"))
        js("document.querySelector('#select-all').click();document.querySelector('#record-cite').click()")
        self.until(lambda: js("document.querySelector('#quote-dialog').open && !document.querySelector('#quote-save').disabled"))
        js("document.querySelector('#quote-save').click()")
        self.until(lambda: self.main.stack.currentIndex() == 2)
        entry, = library.query_entries(kind="documents")["entries"]
        body = library.load_markdown(entry["id"])
        self.assertIn("当时收藏的原话", body)
        self.assertNotIn("后来改过的原话", body)
        self.main.library_page.shutdown()

    def test_material_row_gestures_copy_export_and_new_manuscript(self):
        from tests.test_comment_library import capture
        from src.core import library
        item = capture()
        item["rows"][0]["thread"][0]["text"] = "=1+1"
        CommentLibrary().save(item)
        self.main._switch_page(11)
        js = self.library_js
        self.until(lambda: self.main.comment_library_page.view.bridge.is_ready)
        self.until(lambda: js("!!document.querySelector('.task-card')"))
        js("const query=document.querySelector('#catalog-search');query.value='一级';query.dispatchEvent(new Event('input'))")
        self.until(lambda: js("!document.querySelector('#catalog-items').inert && !!document.querySelector('.task-card')"))
        js("document.querySelector('.task-card').click()")
        self.until(lambda: js("!!document.querySelector('.material .thread-toggle:enabled')"))
        js("""const line=document.querySelector('.material-text');
              line.dispatchEvent(new MouseEvent('click',{bubbles:true,detail:1}));
              line.dispatchEvent(new MouseEvent('click',{bubbles:true,detail:2}));
              line.dispatchEvent(new MouseEvent('dblclick',{bubbles:true,detail:2}));""")
        self.until(lambda: js("document.querySelectorAll('.material.nested').length") == 1)
        self.assertEqual(js("document.querySelector('#feed-picked').textContent"), "已选 0 条")
        js("document.querySelector('.material.nested .material-text').click()")
        self.assertEqual(js("document.querySelector('#feed-picked').textContent"), "已选 1 条")
        with patch("src.ui.comment_collection.QApplication.clipboard") as clipboard:
            js("document.querySelector('#feed-copy').click()")
            self.until(lambda: clipboard.return_value.setText.called)
            clipboard.return_value.setText.assert_called_once_with("=1+1")
        saved = self.fixture.root / "所选原话.csv"
        with patch("src.ui.comment_collection.QFileDialog.getSaveFileName", return_value=(str(saved), "")):
            js("document.querySelector('#feed-export').click()")
            self.until(saved.exists)
        with saved.open(encoding="utf-8-sig", newline="") as file:
            quoted, = csv.DictReader(file)
        self.assertEqual((quoted["正文"], quoted["层级"], quoted["所属一级评论"]), ("'=1+1", "回复", "一级"))
        js("document.querySelector('#feed-cite').click()")
        self.until(lambda: js("!document.querySelector('#quote-save').disabled"))
        js("document.querySelector('#quote-context').checked=false;document.querySelector('#quote-save').click()")
        self.until(lambda: self.main.stack.currentIndex() == 2)
        entry, = library.query_entries(kind="documents")["entries"]
        body = library.load_markdown(entry["id"])
        self.assertIn(item["shortUrl"], body)
        self.assertNotIn("回应原话", body)
        self.main.library_page.shutdown()

    def test_library_offline_navigation_history_and_selective_export(self):
        from tests.test_comment_library import capture
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        with patch("src.ui.comment_collection.collect_comments", side_effect=AssertionError("network access")):
            QTest.mouseClick(self.main.workbench_navigation.rows[11], Qt.MouseButton.LeftButton)
            self.until(lambda: self.main.comment_library_page and self.main.comment_library_page.view.bridge.is_ready)
            self.until(lambda: "自动保存" in self.library_js("document.querySelector('#catalog-feedback').textContent"))
            self.assertIsNone(self.main.comment_page)
            self.assertIsNone(self.main.live_recording_page)
            older, newer = capture(), capture(day=3)
            newer["rows"][0].update(thread=[], thread_complete=False)
            newer.update(repliesComplete=False, replyTotal=0, websiteTotal=None)
            store = CommentLibrary()
            store.save(older)
            store.save(newer)
            self.main._switch_page(0)
            self.main._switch_page(11)
            self.until(lambda: self.library_js("!!document.querySelector('.record-open')"))
            js = self.library_js
            js("document.querySelector('#catalog-search').value='找不到'; document.querySelector('#catalog-search').dispatchEvent(new Event('input'))")
            self.until(lambda: "没有找到" in js("document.querySelector('#catalog-feedback').textContent"))
            js("document.querySelector('#catalog-search').value='亲情'; document.querySelector('#catalog-search').dispatchEvent(new Event('input'))")
            self.until(lambda: js("!!document.querySelector('.record-open')"))
            js("document.querySelector('.record-open').click()")
            self.until(lambda: js("!document.querySelector('.results').hidden"))
            self.assertTrue(js("document.querySelector('#record-published').hidden"))
            self.assertIn("已读 0 条回复，平台标注 1 条", js("document.querySelector('#range-note').textContent"))
            self.main.comment_library_page.resize(960, 800)
            self.until(lambda: js("innerWidth") == 960)
            self.assertTrue(js("""(() => {
                const box = selector => document.querySelector(selector).getBoundingClientRect();
                const top = box('#scroll-area').top;
                document.querySelector('[data-mode=top]').click();
                const controls = ['#list-heading', '.sort-picker', '.range-picker', '#top-options', '.complete'].map(box);
                const center = rect => (rect.top + rect.bottom) / 2;
                const aligned = controls.every(rect => Math.abs(center(rect) - center(controls[0])) < 1);
                const ordered = controls.slice(1).every((rect, index) => rect.left >= controls[index].right);
                const stayed = top === box('#scroll-area').top;
                document.querySelector('[data-mode=all]').click();
                return aligned && ordered && stayed && top === box('#scroll-area').top;
            })()"""))
            self.assertFalse(js("!!document.querySelector('#rows .reply-toggle')"))
            js("document.querySelector('#library-back').click()")
            self.assertEqual(js("document.querySelectorAll('.task-card').length"), 2)
            js("document.querySelectorAll('.task-card')[1].click()")
            self.until(lambda: js("!document.querySelector('.results').hidden && !!document.querySelector('.reply-toggle')"))
            self.assertFalse(js("document.querySelector('#select-all').checked"))
            js("document.querySelector('.reply-toggle').click(); document.querySelector('#select-all-replies').click(); document.querySelector('#export').click()")
            saved = self.fixture.root / "library-reply.csv"
            with patch("src.ui.comment_collection.QFileDialog.getSaveFileName", return_value=(str(saved), "")):
                js("document.querySelector('#confirm-export').click()")
                self.until(saved.exists)
            with saved.open(encoding="utf-8-sig", newline="") as file:
                row, = csv.DictReader(file)
            self.assertEqual((row["正文"],row["点赞数"],row["作品编号"]), ("回复","3","'" + older["id"]))
            js("document.querySelector('#library-back').click()")
            self.assertEqual(js("document.querySelector('#catalog-search').value"), "亲情")
            self.assertEqual(js("document.querySelectorAll('.record-open').length"), 2)

    def test_recaptures_open_their_own_dates_and_keep_platform_totals_in_details(self):
        from tests.test_comment_library import capture
        one, two = capture(), capture(day=4)
        one.pop("websiteTotal")
        two["websiteTotal"] = 19
        two["workPublishedAt"] = 1788508800
        two["rows"][0]["thread"].append(dict(id="103", likes=3, text="第二次的回复", kind="文字", to="101"))
        two["rows"][0]["replies"] = two["replyTotal"] = 2
        store = CommentLibrary()
        store.save(one)
        store.save(two)
        self.main._switch_page(11)
        js = self.library_js
        self.until(lambda: self.main.comment_library_page.view.bridge.is_ready)
        self.until(lambda: js("document.querySelectorAll('.record-open').length === 2"))
        for index, known, count in [(0, True, 2), (1, False, 1)]:
            js(f"document.querySelectorAll('.record-open')[{index}].click()")
            self.until(lambda: js("!document.querySelector('.results').hidden"))
            self.assertEqual(js("document.querySelector('#record-summary').textContent"), "")
            self.assertFalse(js("!!document.querySelector('#record-new')"))
            self.assertEqual(js("document.querySelector('#record-published').hidden"), not known)
            if known:
                self.assertEqual(js("document.querySelector('#record-published').dateTime"), "2026-09-04T08:00:00.000Z")
                self.assertIn("作品发布于 2026-09-04 16:00", js("document.querySelector('#record-published').textContent"))
            self.assertNotIn("平台", js("document.querySelector('.record-info').innerText"))
            js("document.querySelector('#record-details').click()")
            self.assertTrue(js("document.querySelector('#details').open"))
            self.assertIn("19 条" if known else "未标注", js("document.querySelector('#facts').textContent"))
            self.assertIn("作品发布时间", js("document.querySelector('#facts').textContent"))
            js("document.querySelector('#details .close').click()")
            js("document.querySelector('[data-mode=top]').click()")
            self.assertEqual(js("document.querySelector('#range-note').textContent"), f"已读 {count} 条回复")
            js("document.querySelector('.reply-toggle').click()")
            self.assertEqual(js("document.querySelectorAll('li[data-reply]').length"), count)
            js("document.querySelector('#library-back').click()")
            self.assertTrue(js("document.activeElement.matches('.task-card')"))

    def test_task_card_ellipsis_selection_and_bidirectional_slide(self):
        from tests.test_comment_library import capture
        earlier, later = capture(), capture(day=4)
        earlier.pop("websiteTotal")
        later.update(title="每张卡保留一行标题" * 40, workPublishedAt=1788508800, websiteTotal=145)
        store = CommentLibrary()
        store.save(earlier)
        store.save(later)
        self.main._switch_page(11)
        js = self.library_js
        self.until(lambda: js("document.querySelectorAll('.task-card').length") == 2)
        js("""const cards = [...document.querySelectorAll('.task-card')];
            const title = cards[0].querySelector('strong');
            const style = getComputedStyle(title);
            const check = cards[0].parentElement.querySelector('.task-pick input');
            const cardHeight = cards[1].offsetHeight;
            const titleMetrics = [style.whiteSpace, style.textOverflow, title.scrollWidth > title.clientWidth,
             cards[0].offsetHeight === cardHeight, title.title === title.textContent,
             title.getBoundingClientRect().right < check.getBoundingClientRect().left];""")
        self.assertEqual(json.loads(js("JSON.stringify(titleMetrics)")),
            ["nowrap", "ellipsis", True, True, True, True])
        self.assertEqual(json.loads(js("JSON.stringify([...cards[0].querySelector('.task-counts').children].map(n => n.textContent))")),
                         ["发布于 2026-09-04 16:00", "总评论 145", "已采回复 1"])
        self.assertEqual(json.loads(js("JSON.stringify([...cards[1].querySelector('.task-counts').children].map(n => n.textContent))")),
                         ["发布时间未记录", "已采评论 1", "已采回复 1"])
        js("""const mouse = (node, type='click', detail=1) =>
            node.dispatchEvent(new MouseEvent(type,{bubbles:true,detail}));
            const picks = () => [...document.querySelectorAll('.task-pick input')].map(n => n.checked);
            const transitions = [];
            const startSlide = document.startViewTransition.bind(document);
            document.startViewTransition = callback => {
              const transition = startSlide(callback);
              transition.ready.then(() => {
                const styles = ["old", "new"].map(side =>
                    getComputedStyle(document.documentElement, "::view-transition-" + side + "(root)"));
                transitions.push(styles.map(s => [s.animationName, s.animationTimingFunction]));
              });
              return transition;
            };
            mouse(cards[1]);""")
        self.assertEqual(json.loads(js("JSON.stringify(picks())")), [False, True])
        self.assertTrue(js("cards[1].offsetHeight === cardHeight"))
        self.assertTrue(js("document.querySelector('#record').hidden"))
        js("mouse(cards[0]);mouse(cards[0],'click',2);mouse(cards[0],'dblclick',2)")
        self.until(lambda: js("!document.querySelector('.results').hidden && transitions.length === 1"))
        self.assertEqual(js("document.querySelector('#record-title').textContent"), later["title"])
        self.assertEqual(json.loads(js("JSON.stringify(picks())")), [False, True])
        self.until(lambda: js("!document.documentElement.dataset.librarySlide"))
        js("mouse(document.querySelector('#library-back'))")
        self.until(lambda: js("!document.querySelector('#catalog-items').hidden && transitions.length === 2"))
        ease = "cubic-bezier(0.32, 0.72, 0, 1)"
        self.assertEqual(json.loads(js("JSON.stringify(transitions)")), [
            [["library-exit-left", ease], ["library-enter-right", ease]],
            [["library-exit-right", ease], ["library-enter-left", ease]],
        ])
        self.assertEqual(json.loads(js("JSON.stringify(picks())")), [False, True])
        self.assertTrue(js("document.activeElement === cards[0]"))
        self.until(lambda: js("!document.documentElement.dataset.librarySlide"))
        js("""document.documentElement.classList.add('reduce-motion');
            mouse(cards[1]);mouse(cards[1],'click',2);mouse(cards[1],'dblclick',2)""")
        self.until(lambda: js("!document.querySelector('.results').hidden"))
        self.assertEqual(js("transitions.length"), 2)
        self.assertEqual(json.loads(js("JSON.stringify(picks())")), [False, True])

    def test_task_cards_page_and_open_oldest_snapshot_directly(self):
        from datetime import datetime, timedelta, timezone
        from tests.test_comment_library import capture
        store = CommentLibrary()
        origin = datetime(2026, 9, 10, tzinfo=timezone.utc)
        for day in range(44):
            item = capture()
            item.update(captured=(origin + timedelta(days=day)).isoformat())
            item["rows"][0]["text"] = "记录 " + str(day)
            store.save(item)
        self.main._switch_page(11)
        js = self.library_js
        self.until(lambda: js("!!document.querySelector('.record-open') && !document.querySelector('#catalog-items').inert"))
        self.assertEqual(js("document.querySelectorAll('.task-card').length"), 40)
        js("document.querySelector('#catalog-action').click()")
        self.until(lambda: js("document.querySelectorAll('.task-card').length") == 44)
        self.assertEqual(js("Array.from(document.querySelectorAll('.journal-month'),s=>s.dataset.month).join(',')"),
                         "2026-10,2026-09")
        js("document.querySelectorAll('.task-card')[43].click()")
        self.until(lambda: js("document.querySelector('#rows .text')?.textContent") == "记录 0")
        self.assertEqual(js("getComputedStyle(document.querySelector('#rows tr[data-comment]')).display"), "grid")
        self.assertEqual(js("document.querySelector('#rows .numeric').textContent"), "12 赞")
        self.assertTrue(js("document.querySelector('.journal-pick-label').getBoundingClientRect().height <= document.querySelector('thead .check-hit').clientHeight"))
        js("document.querySelector('#library-back').click()")
        self.assertTrue(js("!document.querySelector('#catalog-items').hidden"))

    def test_large_reply_thread_selects_and_exports_unrendered_items(self):
        from tests.test_comment_library import capture
        result = capture()
        result["rows"][0]["thread"] = [dict(id=str(3000+i), text=f"回复{i}", likes=i, to="", kind="文字")
                                       for i in range(188)]
        result["replyTotal"] = result["rows"][0]["replies"] = 188
        CommentLibrary().save(result)
        self.main._switch_page(11)
        js = self.library_js
        self.until(lambda: self.main.comment_library_page.view.bridge.is_ready)
        self.until(lambda: js("!!document.querySelector('.record-open')"))
        js("document.querySelector('.record-open').click()")
        self.until(lambda: js("!!document.querySelector('.reply-toggle')"))
        js("document.querySelector('.reply-toggle').click();document.querySelector('#select-all-replies').click()")
        self.assertEqual(js("document.querySelectorAll('li[data-reply]').length"), 80)
        js("document.querySelector('.more-replies').click()")
        self.assertEqual(js("document.querySelectorAll('li[data-reply] input:checked').length"), 160)
        js("document.querySelector('#export').click()")
        output = self.fixture.root / 'all-replies.csv'
        with patch("src.ui.comment_collection.QFileDialog.getSaveFileName", return_value=(str(output), "")):
            js("document.querySelector('#confirm-export').click()")
            self.until(output.exists)
        with output.open(encoding="utf-8-sig", newline="") as f:
            records = list(csv.DictReader(f))
        self.assertEqual([r["正文"] for r in records], [f"回复{i}" for i in range(188)])

    def test_failed_auto_save_keeps_result_and_retry_never_recollects(self):
        self.main._switch_page(10)
        self.until(lambda: self.main.comment_page.view.bridge.is_ready)
        js = self.js
        with patch("src.ui.comment_collection.collect_comments", return_value=snapshot()) as read:
            with patch.object(CommentLibrary, "save", side_effect=OSError("disk full")):
                js(f"document.querySelector('#work-url').value='{URL}';document.querySelector('.read').click()")
                self.until(lambda: js("!document.querySelector('#retry-archive').hidden"))
                self.assertEqual(js("document.querySelector('#total').textContent"), "205")
                self.assertEqual(CommentLibrary().entries()["items"], [])
                js("document.querySelector('.read').click()")
                self.until(lambda: js("document.querySelector('#unsaved-dialog').open"))
                js("document.querySelector('#unsaved-dialog [value=cancel]').click()")
                read.assert_called_once()
            self.assertEqual(js("document.querySelectorAll('.collection-card').length"), 0)
            self.assertFalse(js("document.querySelector('.results').hidden"))
            self.assertFalse(js("document.querySelector('#export').disabled"))
            js("document.querySelector('#retry-archive').click()")
            self.until(lambda: js("document.querySelector('#retry-archive').hidden"))
            self.assertEqual(len(CommentLibrary().entries()["items"]), 1)
            self.assertTrue(js("document.querySelector('.results').hidden"))
            self.open_recent()
            self.assertEqual(self.library_js("document.querySelector('#total').textContent"), "205")
            self.assertTrue(self.library_js("document.querySelector('[data-mode=all]').checked"))
            read.assert_called_once()

    def test_publication_order_precedes_range_and_export_includes_the_displayed_order(self):
        capture = snapshot()
        capture["rows"] = [dict(capture["rows"][i], likes=10-i) for i in range(4)]
        capture["replyTotal"] = 0
        capture["rows"][1]["postedAt"] = 1795600000
        capture["rows"][2]["postedAt"] = 1795700000
        capture["rows"][3]["postedAt"] = 1795700000
        self.main._switch_page(10)
        self.until(lambda: self.main.comment_page.view.bridge.is_ready)
        with patch("src.ui.comment_collection.collect_comments", return_value=capture):
            self.js(f"document.querySelector('#work-url').value='{URL}';document.querySelector('.read').click()")
            self.open_recent()
        js = self.library_js
        self.assertEqual(js("document.querySelector('#total').textContent"), "4")
        js("document.querySelector('#select-all').click()")
        shown = "[...document.querySelectorAll('tr[data-comment]')].map(row=>row.dataset.comment).join(',')"
        def order(value):
            js("document.querySelector('.sort-picker [role=combobox]').click()")
            self.assertTrue(js("document.querySelector('.select-menu').matches(':popover-open')"))
            label = js(f"document.querySelector('#comment-order option[value={value}]').textContent")
            js(f"document.querySelector('.select-menu [aria-label={label}]').click()")
            self.assertEqual(js("document.querySelector('.sort-picker .select-value').textContent"), label)
        self.assertEqual(js("[...document.querySelector('#comment-order').options].map(o=>o.text).join(',')"),
                         "点赞最多,最早发布")
        self.assertEqual(js(shown), "1,2,3,4")
        order("oldest")
        self.assertEqual(js(shown), "2,3,4,1")
        self.assertIn("时间未知", js("document.querySelector('#range-note').textContent"))
        self.assertEqual(js("[...document.querySelectorAll('[data-mode]')].map(o=>o.value).join(',')"),
                         "all,top")
        def limit(value):
            js(f"document.querySelector('#top').value='{value}';"
                    "document.querySelector('#top').dispatchEvent(new Event('input'))")
        js("document.querySelector('[data-mode=top]').click()")
        limit(2)
        self.assertEqual(js(shown), "2,3")
        self.assertEqual(js("document.querySelector('#rows .rank').textContent"), "01")
        order("most")
        self.assertEqual(js(shown), "1,2")
        limit(0)
        self.assertEqual(js(shown), "")
        self.assertTrue(js("document.querySelector('#export').disabled"))
        self.assertEqual(js("document.querySelector('#top').getAttribute('aria-invalid')"), "true")
        js("document.querySelector('[data-mode=all]').click()")
        self.assertEqual(js(shown), "1,2,3,4")
        self.assertTrue(js("document.querySelector('#top-options').inert"))
        self.assertFalse(js("document.querySelector('#top').hasAttribute('aria-invalid')"))
        js("document.querySelector('[data-mode=top]').click()")
        limit(1)
        order("oldest")
        self.assertEqual(js(shown), "2")
        js("document.querySelector('#export').click()")
        output = self.fixture.root / "date-order.csv"
        with patch("src.ui.comment_collection.QFileDialog.getSaveFileName", return_value=(str(output), "")):
            js("document.querySelector('#confirm-export').click()")
            self.until(output.exists)
        with output.open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["最早发布序号"], "1")
        self.assertEqual(rows[0]["一级评论内容"], capture["rows"][1]["text"])
        self.assertEqual(rows[0]["一级评论发表时间（北京时间）"], js("document.querySelector('.comment-date').textContent"))
        store = CommentLibrary()
        record = store.entries()["items"][0]
        archived = store.read(record["number"], record["digest"])
        self.assertEqual([r.get("postedAt") for r in archived["rows"]], [None, 1795600000, 1795700000, 1795700000])

    def test_real_entry_selection_rank_and_csv(self):
        output = self.fixture.root / "selected.csv"
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        first, latest = snapshot(), snapshot()
        first["workPublishedAt"] = latest["workPublishedAt"] = 1788508800
        latest.update(title="同一作品的第二份记录", captured="2026-11-27T12:00:00+08:00")
        with patch("src.ui.comment_collection.collect_comments", side_effect=[first, latest]) as read:
            names = [label.text() for _, _, _, _, label, _ in self.main._page_navs]
            self.assertEqual(names.index("主页采集") - names.index("内容提取"), 2)
            entry = self.main.workbench_navigation.rows[10]
            QTest.mouseClick(entry, Qt.MouseButton.LeftButton)
            self.until(lambda: self.main.comment_page and self.main.comment_page.view.bridge.is_ready)
            self.assertEqual(self.main.stack.currentIndex(), 10)
            self.assertEqual(self.js("document.querySelector('#total').textContent"), "0")
            self.js("document.querySelector('#work-url').value='主页';document.querySelector('.read').click()")
            self.until(lambda: "请粘贴" in self.js("document.querySelector('#link-status').textContent"))
            read.assert_not_called()
            self.js(f"document.querySelector('#work-url').value='{URL}'; document.querySelector('.read').click()")
            self.until(lambda: self.js("!!document.querySelector('.collection-card')"))
            self.assertIn("2026/09/04 16:00", self.js("document.querySelector('.work-publication').innerText"))
            self.assertTrue(self.js("document.querySelector('.results').hidden"))
            self.open_recent()
            js = self.library_js
            self.assertEqual(js("document.querySelector('#total').textContent"), "205")
            self.assertEqual(read.call_count, 1)
            self.assertTrue(js("document.querySelector('#oldest-order').disabled"))
            self.assertEqual(js("document.querySelector('#comment-order').value"), "most")
            self.assertEqual(js("document.querySelectorAll('tr[data-comment]').length"), 150)
            js("document.querySelector('[data-mode=top]').click()")
            ids = json.loads(js("JSON.stringify([...document.querySelectorAll('tr[data-comment]')].map(e=>e.dataset.comment))"))
            expected = sorted(range(1, 206), key=lambda n: (-(n // 2), n))
            self.assertEqual(ids, list(map(str, expected[:100])))
            js("document.querySelector('[data-mode=all]').click();document.querySelector('#select-all-replies').click()")
            self.assertIn("1 条回复", js("document.querySelector('#picked').innerText"))
            self.assertEqual(js("document.querySelectorAll('.reply-drawer').length"), 0)
            self.main._switch_page(0)
            self.main._switch_page(11)
            js("document.querySelector('#export').click()")
            with patch("src.ui.comment_collection.QFileDialog.getSaveFileName", return_value=("", "")):
                js("document.querySelector('#confirm-export').click()")
                self.until(lambda: not js("document.querySelector('#confirm-export').disabled"))
                self.assertTrue(js("document.querySelector('#export-dialog').open"))
            with patch("src.ui.comment_collection.QFileDialog.getSaveFileName", return_value=(str(output), "")):
                js("document.querySelector('#confirm-export').click()")
                self.until(output.exists)
            with output.open(encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(len(rows), 1)
            self.assertEqual((rows[0]["一级评论编号"], rows[0]["本条编号"], rows[0]["正文"]), ("'205", "'501", "'=1+1"))
            self.assertEqual(rows[0]["回复读取情况"], "已核齐")
            self.main._switch_page(10)
            self.js("document.querySelector('.read').click()")
            self.until(lambda: self.js("document.querySelectorAll('.collection-card').length") == 2)
            self.assertEqual(read.call_count, 2)
            self.assertEqual(self.js("document.querySelector('.collection-card .task-title').textContent"), latest["title"])
            self.open_recent(1)
            self.until(lambda: js("document.querySelector('#record-time').dateTime") == first["captured"])
            self.assertEqual(js("document.querySelector('#record-title').textContent"), first["title"])
            self.main._switch_page(10)
            self.open_recent()
            self.until(lambda: js("document.querySelector('#record-time').dateTime") == latest["captured"])
            self.assertEqual(js("document.querySelector('#record-title').textContent"), latest["title"])

    def test_can_finish_reply_loading_and_keep_complete_ranks(self):
        def read(url, *, roots_ready, finish_replies, **_):
            roots_ready()
            deadline = time.monotonic() + 8
            while not finish_replies() and time.monotonic() < deadline:
                time.sleep(.02)
            data = snapshot()
            data.update(repliesComplete=False, replyTotal=0)
            data["rows"][-1]["thread"] = []
            return data

        with patch("src.ui.comment_collection.collect_comments", side_effect=read):
            self.main._switch_page(10)
            self.until(lambda: self.main.comment_page.view.bridge.is_ready)
            self.js(f"document.querySelector('#work-url').value='{URL}'; document.querySelector('.read').click()")
            self.until(lambda: self.js("document.querySelector('.read').textContent") == "结束并保存")
            self.js("document.querySelector('.read').click()")
            self.until(lambda: self.js("document.querySelector('.collection-card .reply-limit')?.textContent.trim()") == "· 未读全")
            self.open_recent()
            self.assertEqual(self.library_js("document.querySelector('#total').textContent"), "205")
            self.assertEqual(self.library_js("document.querySelector('#range-note').textContent"), "已读 0 条回复，平台标注 1 条")
            self.assertTrue(self.library_js("document.querySelector('#select-all-replies').disabled"))
            self.assertEqual(CommentLibrary().entries()["items"][0]["status"], "partial")

    def test_cancel_is_registered_and_survives_switch(self):
        def wait_for_cancel(url, *, cancelled, **_):
            end = time.monotonic() + 8
            while not cancelled() and time.monotonic() < end:
                time.sleep(.02)
            raise InterruptedError("已取消读取")

        with patch("src.ui.comment_collection.collect_comments", side_effect=wait_for_cancel):
            self.main._switch_page(10)
            self.until(lambda: self.main.comment_page.view.bridge.is_ready)
            self.js(f"document.querySelector('#work-url').value='{URL}'; document.querySelector('.read').click()")
            self.until(lambda: self.main.comment_page._worker is not None)
            self.main._switch_page(0)
            self.assertIn(self.main.comment_page._worker, self.main._registered_qthreads())
            self.main._switch_page(10)
            self.js("document.querySelector('.read').click()")
            self.until(lambda: self.js("document.querySelector('#link-status').textContent") == "已取消读取")
            self.assertEqual(self.js("document.querySelector('#total').textContent"), "0")
            self.assertEqual(CommentLibrary().entries()["items"], [])
