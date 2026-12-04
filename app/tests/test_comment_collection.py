"""Pagination, work identity, and reply ownership for single-work collection."""
import unittest
from types import SimpleNamespace

from src.core.collect.comment_pages import CommentPages, CommentReadError, single_work_url
from src.core.collect.douyin_comments import collect_comments
from unittest.mock import MagicMock, patch


WORK = "7000000000000000001"
URL = f"https://www.douyin.com/video/{WORK}"


def root(cid, likes=2, replies=0):
    return dict(cid=str(cid), text=f"评论{cid}", aweme_id=WORK, digg_count=likes,
                reply_comment_total=replies)


def page(pages, start, following, rows, *, work=WORK, parent=None, host="www-hj.douyin.com", total=None):
    route = "list" if parent is None else "list/reply"
    url = f"https://{host}/aweme/v1/web/comment/{route}/?aweme_id={work}&cursor={start}"
    if parent is not None:
        url += "&comment_id=" + str(parent)
    body = dict(status_code=0, has_more=int(following is not None), cursor=following,
                comments=rows, total=len(rows) if total is None else total)
    pages.ingest(url, SimpleNamespace(status=200, body=body))


class CommentPageTests(unittest.TestCase):
    def test_root_publication_time_survives_refresh_and_invalid_dates_stay_unknown(self):
        pages = CommentPages(WORK)
        rows = [dict(root(1), create_time=1795400000), root(2)]
        rows.extend(dict(root(i), create_time=value)
                    for i, value in enumerate([True, -5, 0, "invalid", 1795400000000], start=3))
        page(pages, 0, None, rows)
        page(pages, 0, None, [root(1), *rows[1:]])
        capture = pages.snapshot("作品", URL, "2026-11-28T10:00:00+08:00")
        self.assertEqual(capture["rows"][0]["postedAt"], 1795400000)
        self.assertTrue(all("postedAt" not in row for row in capture["rows"][1:]))

    def test_work_publication_uses_only_the_matching_detail_already_loaded(self):
        from itertools import count

        session = MagicMock()
        browser = session.__enter__.return_value
        browser.url = URL
        browser.title = "作品"
        detail_url = f"https://www.douyin.com/aweme/v1/web/aweme/detail/?aweme_id={WORK}"
        root_url = f"https://www.douyin.com/aweme/v1/web/comment/list/?aweme_id={WORK}&cursor=0"

        def packet(url, body):
            return SimpleNamespace(url=url, response=SimpleNamespace(status=200, body=body))

        wrong_work = dict(status_code=0, aweme_detail=dict(aweme_id="7000000000000000002", create_time=1))
        invalid_time = dict(status_code=0, aweme_detail=dict(aweme_id=WORK, create_time=True))
        publication = 1788508800
        detail = dict(status_code=0, aweme_detail=dict(aweme_id=WORK, create_time=publication))
        comments = dict(status_code=0, has_more=0, total=1, comments=[dict(root(1), create_time=1795400000)])
        for received, expected in [(detail, publication), (None, None)]:
            browser.reset_mock()
            responses = [
                packet(detail_url.replace(WORK, "7000000000000000002"), detail),
                packet(detail_url.replace("www.douyin.com", "fake-douyin.com"), detail),
                packet(detail_url, wrong_work),
                packet(detail_url, invalid_time),
                packet(detail_url, received),
                packet(root_url, comments),
            ]
            browser.listen.wait.side_effect = [*responses, *([None] * 20)]
            with self.subTest(received=received), \
                    patch("src.core.collect.douyin_comments.open_douyin_session", return_value=session), \
                    patch("src.core.collect.douyin_comments.time.monotonic", side_effect=count(0, .08)):
                result = collect_comments(URL)
                self.assertEqual(result.get("workPublishedAt"), expected)
                self.assertEqual(result["rows"][0]["postedAt"], 1795400000)
                browser.get.assert_called_once_with(URL, timeout=18, retry=0)
                self.assertIn("/aweme/v1/web/aweme/detail", browser.listen.start.call_args.kwargs["targets"])

    def test_reply_pages_must_be_reachable_from_the_first_page(self):
        pages = CommentPages(WORK)
        page(pages, 0, None, [root(1, replies=2)])
        page(pages, 20, None, [dict(cid="12", reply_id="1")], parent=1, total=2)
        page(pages, 0, None, [dict(cid="11", reply_id="1")], parent=1, total=2)
        result = pages.snapshot("作品", URL, "now")
        self.assertEqual(result["replyTotal"], 2)
        self.assertFalse(result["rows"][0]["thread_complete"])
        self.assertFalse(result["repliesComplete"])

    def test_replies_continue_after_an_empty_or_preview_only_page(self):
        from collections import deque
        from itertools import count

        preview = dict(cid="11", reply_id="1", text="预览回复")
        final = dict(cid="12", reply_id="1", text="下一页回复")

        def packet(rows, *, cursor=0, next_cursor=None, is_reply=False):
            route = "list/reply" if is_reply else "list"
            url = f"https://www.douyin.com/aweme/v1/web/comment/{route}/?aweme_id={WORK}&cursor={cursor}"
            if is_reply:
                url += "&comment_id=1"
            return SimpleNamespace(url=url, response=SimpleNamespace(status=200, body=dict(
                status_code=0, has_more=int(next_cursor is not None), cursor=next_cursor,
                comments=rows, total=2 if is_reply else 1,
            )))

        scenarios = (("preview", [preview], False, True, 0), ("late", [], True, True, 0),
                     ("replayed", [preview], False, False, 0), ("long first pass", [preview], False, True, 90),
                     ("endless cursors", [preview], False, False, 0))
        for case, initial, delayed, next_page, leading_scrolls in scenarios:
            with self.subTest(case=case):
                session = MagicMock()
                browser = session.__enter__.return_value
                browser.url, browser.title = URL, "作品"
                first = packet(initial, next_cursor=1, is_reply=True)
                last = packet([preview, final], cursor=1, is_reply=True) if next_page else first
                packets = deque([packet([dict(root(1, replies=2), reply_comment=[preview])])])
                responses = iter((first, last))
                clicked_in_pass = False
                passes = 0

                def act(script, action, **kwargs):
                    nonlocal clicked_in_pass, passes, leading_scrolls
                    if action == "rewind":
                        passes += 1
                        clicked_in_pass = False
                        return "ready"
                    if leading_scrolls:
                        leading_scrolls -= 1
                        return "scrolled"
                    if clicked_in_pass:
                        return "end"
                    clicked_in_pass = True
                    if case == "endless cursors":
                        response = packet([preview], cursor=passes - 1, next_cursor=passes, is_reply=True)
                    else:
                        response = next(responses, None)
                    if response is not None:
                        if delayed and passes == 1:
                            packets.extend([None] * 20)
                        packets.append(response)
                    return "expanded"

                browser.run_js.side_effect = act
                browser.listen.wait.side_effect = lambda **kw: packets.popleft() if packets else None
                with patch("src.core.collect.douyin_comments.open_douyin_session", return_value=session), \
                        patch("src.core.collect.douyin_comments.time.monotonic", side_effect=count(0, .08)):
                    result = collect_comments(URL)
                self.assertEqual(result["repliesComplete"], next_page)
                self.assertEqual([item["id"] for item in result["rows"][0]["thread"]],
                                 ["11", "12"] if next_page else ["11"])
                if case == "endless cursors":
                    self.assertLessEqual(passes, 5)
                else:
                    self.assertEqual(passes, 2)

    def test_login_during_replies_preserves_reason_and_verified_threads(self):
        session = MagicMock()
        browser = session.__enter__.return_value
        browser.url = URL
        browser.title = "作品"
        browser.run_js.return_value = "gate"

        def read_roots(browser, pages, progress, cancelled):
            page(pages, 0, None, [root(1, replies=2), root(2, replies=0)])

        with patch("src.core.collect.douyin_comments.open_douyin_session", return_value=session), \
                patch("src.core.collect.douyin_comments._read_roots", side_effect=read_roots):
            result = collect_comments(URL)
        self.assertIn("请检查抖音登录", result["replyNotice"])
        self.assertFalse(result["repliesComplete"])
        self.assertEqual([row["thread_complete"] for row in result["rows"]], [False, True])

    def test_mutating_reply_page_cannot_make_a_false_complete_thread(self):
        pages = CommentPages(WORK)
        page(pages, 0, None, [root(1,replies=2), root(2,replies=0)])
        for cid in ('71','72'):
            page(pages, 0, 1, [dict(cid=cid,reply_id='1',text='回复')],parent=1,total=2)
        page(pages, 1, None, [],parent=1,total=2)
        result = pages.snapshot('作品', URL, 'now')
        self.assertFalse(result['repliesComplete'])
        self.assertEqual([r['thread_complete'] for r in result['rows']], [False, True])

    def test_only_single_work_can_open_browser(self):
        short = "https://v.douyin.com/_abc123/"
        self.assertEqual(single_work_url(r"文案 https\://v.douyin.com/\_abc123/ 复制"), short)
        self.assertEqual(single_work_url("https://www.douyin.com/?modal_id=" + WORK), URL)
        with patch("src.core.collect.douyin_comments.open_douyin_session") as launch:
            for bad in [URL + " " + short, "https://www.douyin.com/user/MS4w123", "http://v.douyin.com/a/",
                        URL.replace("www.", "member@www."), URL.replace(".com/", ".com.fake/")]:
                with self.assertRaises(CommentReadError):
                    collect_comments(bad)
            with self.assertRaises(InterruptedError):
                collect_comments(short, cancelled=lambda: True)
            launch.assert_not_called()

    def test_only_contiguous_unique_pages_and_valid_likes_can_rank(self):
        pages = CommentPages(WORK)
        page(pages, 4, None, [root(10, 10000)])
        page(pages, 0, None, [root(8)], host="fake-douyin.com")
        page(pages, 0, None, [root(8)], work="7000000000000000002")
        page(pages, 0, 2, [root(1), root(5)])
        with self.assertRaises(CommentReadError):
            pages.snapshot("作品", URL, "now")
        page(pages, 2, 4, [root(5), root(8)])
        page(pages, 0, 2, [root(1), root(5)])
        data = pages.snapshot("作品", URL, "now")
        self.assertEqual(data["pageCount"], 3)
        self.assertEqual([r["id"] for r in data["rows"]], ["1", "5", "8", "10"])
        for invalid in [dict(root(4), digg_count=None), dict(root(4), reply_id="77")]:
            with self.assertRaises(CommentReadError):
                page(CommentPages(WORK), 0, None, [invalid])
        with self.assertRaises(CommentReadError):
            page(CommentPages(WORK), 0, 0, [])
        empty = CommentPages(WORK)
        page(empty, 0, None, [])
        self.assertTrue(empty.ended)
        self.assertEqual(empty.snapshot("作品", URL, "now")["rows"], [])

    def test_refresh_updates_likes_and_new_replies_even_for_buffered_pages(self):
        reply = dict(root(71), reply_id='1')
        for buffered in (False, True):
            with self.subTest(buffered=buffered):
                pages = CommentPages(WORK)
                start, following = (2, None) if buffered else (0, 2)
                page(pages, start, following, [root(1, 1)])
                page(pages, start, following, [dict(root(1, 12, 2), reply_comment=[reply])])
                if buffered:
                    page(pages, 0, 2, [root(2, 5)])
                else:
                    page(pages, 2, None, [root(2, 5)])
                data = pages.snapshot('作品', URL, 'now')
                self.assertEqual(max(data['rows'], key=lambda r:r['likes'])['id'], '1')
                self.assertFalse(data['repliesComplete'])
                self.assertEqual(data['replyTotal'], 1)
                page(pages, 0, None, [reply, dict(root(72), reply_id='1')], parent=1)
                self.assertTrue(pages.replies_complete())
                page(pages, start, following, [root(1, 3, 2)])
                self.assertEqual(pages.rows['1']['likes'], 3)
                with self.assertRaises(CommentReadError):
                    page(pages, start, following, [dict(root(1), digg_count=None)])

    def test_refreshed_last_page_changes_membership_at_the_top_100_cutoff(self):
        pages = CommentPages(WORK)
        page(pages, 100, None, [root(101, 0), root(102, 1)])
        page(pages, 100, None, [root(101, 500), root(102, 1)])
        page(pages, 0, 100, [root(i, 201 - i) for i in range(1, 101)])
        rows = pages.snapshot('作品', URL, 'now')['rows']
        ranked = sorted(rows, key=lambda row: -row['likes'])[:100]
        self.assertEqual([r['id'] for r in ranked], ['101', *map(str, range(1, 100))])

    def test_reply_to_a_buffered_parent_is_included_when_the_root_chain_connects(self):
        pages = CommentPages(WORK)
        page(pages, 2, None, [root(41, replies=0)])
        page(pages, 0, None, [dict(root(51), reply_id='41')], parent=41, total=1)
        page(pages, 0, 2, [root(40)])
        data = pages.snapshot('作品', URL, 'now')
        self.assertTrue(data['repliesComplete'])
        self.assertEqual(data['replyTotal'], 1)
        self.assertEqual(pages.rows['41']['thread']['51']['text'], '评论51')

    def test_conflicting_reloads_and_unconfirmed_empty_results(self):
        pages = CommentPages(WORK)
        page(pages, 0, 20, [root(1)])
        with self.assertRaisesRegex(CommentReadError, "同一页"):
            page(pages, 0, 20, [root(2)])
        url = f"https://www.douyin.com/aweme/v1/web/comment/list/?aweme_id={WORK}&cursor=20"
        last = SimpleNamespace(status=200, body=dict(status_code=0, has_more=0, total=3, comments=[]))
        with self.assertRaisesRegex(CommentReadError, "排序"):
            pages.ingest(url + "&sort_type=1", last)
        with self.assertRaisesRegex(CommentReadError, "未返回"):
            CommentPages(WORK).ingest(url.replace("cursor=20", "cursor=0"), last)

    def test_replies_are_deduplicated_and_verified_per_parent(self):
        pages = CommentPages(WORK)
        preview = dict(root(1001), reply_id="10")
        page(pages, 0, None, [dict(root(10, replies=2), reply_comment=[preview]), root(11)])
        for _ in range(2):
            page(pages, 0, 1, [preview], parent="10", total=2)
        self.assertFalse(pages.replies_complete())
        page(pages, 1, None, [dict(root(1002), reply_to_reply_id=1001)], parent="10", total=2)
        self.assertTrue(pages.replies_complete())
        page(pages, 0, None, [preview], parent="11")
        data = pages.snapshot("作品", URL, "now")
        self.assertFalse(data["repliesComplete"])
        self.assertEqual(data["rows"][0]["thread"][1]["to"], "1001")
        self.assertEqual(data["replyTotal"], 2)
        self.assertEqual(data["rows"][1]["thread"], [])

    def test_empty_chain_cannot_erase_a_positive_comment_count(self):
        for first, last in ((5, 5), (5, 0), (0, 5)):
            for reverse in (False, True):
                with self.subTest(first=first, last=last, reverse=reverse):
                    pages = CommentPages(WORK)
                    chain = [(0, 20, first), (20, None, last)]
                    with self.assertRaisesRegex(CommentReadError, "未返回"):
                        for start, following, total in (reversed(chain) if reverse else chain):
                            page(pages, start, following, [], total=total)
                        pages.snapshot("作品", URL, "now")
        pages = CommentPages(WORK)
        page(pages, 0, 20, [], total=5)
        page(pages, 20, None, [root(10)], total=5)
        self.assertEqual(len(pages.snapshot("作品", URL, "now")["rows"]), 1)
        empty = CommentPages(WORK)
        page(empty, 0, 20, [])
        page(empty, 20, None, [])
        self.assertEqual(empty.snapshot("作品", URL, "now")["rows"], [])

    def test_reply_details_override_stale_count_and_require_the_next_page(self):
        for detail_total in (2, 3):
            with self.subTest(detail_total=detail_total):
                pages = CommentPages(WORK)
                page(pages, 0, None, [root(10, replies=2), root(11, replies=1)])
                page(pages, 0, 2, [root(31), root(32)], parent=10, total=detail_total)
                page(pages, 0, None, [root(41)], parent=11, total=1)
                partial = pages.snapshot("作品", URL, "now")
                self.assertFalse(partial["repliesComplete"])
                page(pages, 2, None, [root(33)], parent=10, total=3)
                page(pages, 0, 2, [root(31), root(32)], parent=10, total=detail_total)
                full = pages.snapshot("作品", URL, "now")
                self.assertTrue(full["repliesComplete"])
                self.assertEqual(full["rows"][0]["replies"], 3)
                self.assertEqual(full["replyTotal"], 4)

    def test_reply_page_gap_cycle_and_short_last_page_stay_partial(self):
        pages = CommentPages(WORK)
        page(pages, 0, None, [root(10, replies=2)])
        page(pages, 4, None, [root(32)], parent=10, total=2)
        page(pages, 0, 2, [root(31)], parent=10, total=2)
        self.assertFalse(pages.replies_complete())
        page(pages, 2, 4, [], parent=10, total=2)
        self.assertTrue(pages.replies_complete())
        for following, total in ((0, 2), (None, 3)):
            pages = CommentPages(WORK)
            page(pages, 0, None, [root(10, replies=2)])
            page(pages, 0, following, [root(31), root(32)], parent=10, total=total)
            self.assertFalse(pages.replies_complete())
