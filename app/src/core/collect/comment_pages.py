"""Validate the pages the browser received for one Douyin work."""
from __future__ import annotations

import json
import re
from urllib.parse import parse_qs, urlsplit

from .router import detect_link

_WORK = re.compile(r"[0-9]{12,24}")
_LINK = re.compile(r"https?://[^\s'\"，。！？、）)】<>]+", re.I)
_HOSTS = {"www.douyin.com", "douyin.com", "www.iesdouyin.com", "iesdouyin.com"}


def comment_rank_key(row):
    return -row["likes"], len(row["id"]), row["id"]


class CommentReadError(ValueError):
    pass


class RankingError(CommentReadError):
    """Contradictory root pages must invalidate the ranking even during reply loading."""


def work_id(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc.lower() not in _HOSTS:
        return ""
    match = re.fullmatch(r"/(?:share/)?(?:video|note)/([0-9]{12,24})/?", parts.path)
    if match:
        return match[1]
    modal = parse_qs(parts.query).get("modal_id", [])
    return modal[0] if len(modal) == 1 and _WORK.fullmatch(modal[0]) else ""


def single_work_url(text: str) -> str:
    if not isinstance(text, str) or len(text) > 8192:
        raise CommentReadError("请粘贴一条抖音作品链接或分享文案")
    text = re.sub(r"\\([:_/])", r"\1", text)
    links = _LINK.findall(text)
    if len(links) == 1 and detect_link(text).platform == "douyin":
        url = links[0].rstrip(",.;:!?；：】》」』")
        parts = urlsplit(url)
        if work_id(url):
            kind = "note" if "/note/" in parts.path else "video"
            return f"https://www.douyin.com/{kind}/{work_id(url)}"
        if (parts.scheme == "https" and parts.netloc.lower() == "v.douyin.com"
                and re.fullmatch(r"/[a-zA-Z0-9_-]+/?", parts.path)):
            return "https://v.douyin.com" + parts.path.rstrip("/") + "/"
    raise CommentReadError("请粘贴一条抖音作品链接或分享文案")


def _count(value):
    return value if type(value) is int and value >= 0 else None


def _digits(value):
    return re.fullmatch(r"[0-9]{1,25}", str(value)) is not None


def _kind(row):
    if row.get("text"):
        return "文字"
    if row.get("image_list"):
        return "图片"
    return "表情" if row.get("sticker") else "无文字"


class CommentPages:
    """Only commit roots reachable from cursor zero, including an explicit last page."""

    def __init__(self, work):
        self.work = work
        self.rows = {}
        self._observed = {}
        self.waiting = {}
        self.visited = set()
        self.page_signatures = {}
        self.order = None
        self.cursor = "0"
        self.website_total = None
        self.work_published_at = None
        self._reported_comments = False
        self.reply_owner = {}
        self._reply_pages = {}
        self._reply_page_count = 0
        self.reply_target = 0
        self.reply_mismatch = False
        self._conflicted_threads = set()

    @property
    def ended(self):
        return self.cursor is None

    @property
    def reply_progress(self):
        return len(self.reply_owner), self._reply_page_count

    def ingest(self, url, response):
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if (parts.scheme != "https" or parts.netloc.lower() != host
                or not (host == "douyin.com" or host.endswith(".douyin.com"))):
            return
        route = parts.path.rstrip("/")
        args = parse_qs(parts.query)
        item = args.get("aweme_id") or args.get("item_id")
        parent = (args.get("comment_id") or [""])[0]
        root = route == "/aweme/v1/web/comment/list"
        detail = route == "/aweme/v1/web/aweme/detail"
        if detail:
            if args.get("aweme_id") != [self.work] or self.work_published_at is not None:
                return
        elif root:
            if item != [self.work]:
                return
        elif (route != "/aweme/v1/web/comment/list/reply" or parent not in self._observed
              or (item and item != [self.work])):
            return
        body = response.body
        if isinstance(body, (bytes, str)):
            try:
                body = json.loads(body)
            except ValueError:
                body = None
        if (response.status != 200 or not isinstance(body, dict)
                or type(body.get("status_code")) is not int or body["status_code"] != 0):
            if root:
                raise RankingError("抖音没有返回完整评论页，请检查登录后重试")
            return
        if detail:
            work = body.get("aweme_detail")
            if isinstance(work, dict) and str(work.get("aweme_id")) == self.work:
                published_at = _count(work.get("create_time"))
                if published_at and published_at <= 253402300799:
                    self.work_published_at = published_at
            return
        rows = body.get("comments")
        more = body.get("has_more")
        if rows is None and more == 0 and body.get("total") == 0:
            rows = []
        if not root:
            self._reply_page(parent, args, body, rows, more)
            return
        self._root_page(args, body, rows, more)

    def _root_page(self, args, body, rows, more):
        start = args.get("cursor", [])
        if (len(start) != 1 or not _digits(start[0]) or not isinstance(rows, list)
                or type(more) not in (int, bool) or more not in (0, 1)
                or (more and not _digits(body.get("cursor")))):
            raise RankingError("这一页缺少分页信息，无法确认完整排名")
        order = tuple(tuple(args.get(key, ["0"])) for key in ("sort_type", "sort", "order", "order_type"))
        if self.order is not None and self.order != order:
            raise RankingError("评论排序在读取期间改变，请重新读取作品")
        self.order = order
        following = str(body["cursor"]) if more else None
        if any(not isinstance(row, dict) or not _digits(row.get("cid")) for row in rows):
            raise RankingError("这一页的评论编号不完整，请重新读取作品")
        signature = (following, tuple(str(row["cid"]) for row in rows))
        total = _count(body.get("total"))
        if total is not None:
            self.website_total = total
            self._reported_comments |= total > 0
        previous = self.page_signatures.get(start[0])
        if previous is not None and signature != previous:
            raise RankingError("两次返回的同一页内容不同，请重新读取作品")
        if previous is None and self.ended:
            raise RankingError("评论分页在读取期间改变，请重新读取作品")
        # Values follow observation time, even if an earlier cursor is still missing.
        # Membership and page order are committed only through the chain from zero.
        for row in rows:
            self._root(row)
        if previous is not None:
            self._check_empty_result()
            return
        self.page_signatures[start[0]] = signature
        self.waiting[start[0]] = signature
        while self.cursor in self.waiting:
            self.visited.add(self.cursor)
            following, ids = self.waiting.pop(self.cursor)
            for cid in ids:
                self.rows[cid] = self._observed[cid]
            if following in self.visited:
                raise RankingError("抖音重复返回同一页，无法确认完整排名")
            self.cursor = following
        if self.ended and self.waiting:
            raise RankingError("评论分页未能连成一组，请重新读取作品")
        self._check_empty_result()

    def _check_empty_result(self):
        if self.ended and self._reported_comments and not self.rows:
            raise RankingError("抖音标有评论，但未返回可核对的内容，请检查作品后重试")

    def _expect_replies(self, record, declared):
        if declared is not None and (record["replies"] is None or declared > record["replies"]):
            self.reply_target += declared - (record["replies"] or 0)
            record["replies"] = declared

    def _root(self, row):
        if (not isinstance(row, dict) or not _digits(row.get("cid"))
                or str(row.get("aweme_id", self.work)) != self.work
                or str(row.get("reply_id") or "0") != "0" or _count(row.get("digg_count")) is None):
            raise RankingError("评论编号或点赞数不完整，无法确认完整排名")
        cid = str(row["cid"])
        if cid in self.reply_owner:
            raise RankingError("评论层级不一致，请重新读取作品")
        record = self._observed.setdefault(cid, {"id": cid, "thread": {}, "replies": None})
        declared = _count(row.get("reply_comment_total"))
        if declared is not None and record["replies"] is not None and declared < record["replies"]:
            self._conflicted_threads.add(cid)
        self._expect_replies(record, declared)
        posted = _count(row.get("create_time"))
        if posted and posted <= 253402300799:
            record["postedAt"] = posted
        record.update(text=str(row.get("text") or ""), likes=row["digg_count"], kind=_kind(row))
        for reply in row.get("reply_comment") or ():
            self._reply(cid, reply)

    def _reply_page(self, parent, args, body, rows, more):
        self._expect_replies(self._observed[parent], _count(body.get("total")))
        cursor = args.get("cursor", [])
        if (len(cursor) != 1 or not _digits(cursor[0]) or not isinstance(rows, list)
                or type(more) not in (int, bool) or more not in (0, 1)
                or (more and not _digits(body.get("cursor")))):
            self._conflicted_threads.add(parent)
        else:
            following = str(body["cursor"]) if more else None
            ids = frozenset(str(r.get("cid")) for r in rows if isinstance(r, dict))
            pages = self._reply_pages.setdefault(parent, {})
            signature = following, ids
            previous = pages.get(cursor[0])
            if previous is None:
                pages[cursor[0]] = signature
                self._reply_page_count += 1
            elif previous != signature:
                self._conflicted_threads.add(parent)
        for row in rows if isinstance(rows, list) else ():
            self._reply(parent, row)

    def _reply(self, parent, row):
        if (not isinstance(row, dict) or not _digits(row.get("cid"))
                or str(row.get("aweme_id", self.work)) != self.work
                or str(row.get("reply_id") or "0") not in ("0", parent)):
            self._conflicted_threads.add(parent)
            return
        cid = str(row["cid"])
        if cid in self._observed or self.reply_owner.get(cid, parent) != parent:
            self._conflicted_threads.update((parent, self.reply_owner.get(cid, parent)))
            return
        self.reply_owner[cid] = parent
        direct = str(row.get("reply_to_reply_id") or "0")
        self._observed[parent]["thread"][cid] = dict(id=cid, text=str(row.get("text") or ""),
            likes=_count(row.get("digg_count")), kind=_kind(row),
            to=direct if direct != "0" and _digits(direct) else "")

    def _thread_complete(self, row):
        parent = row["id"]
        if (parent in self._conflicted_threads
                or row["replies"] != len(row["thread"])):
            return False
        pages = self._reply_pages.get(parent, {})
        if not pages:
            # A complete inline preview needs no reply details request.
            return True
        visited = set()
        cursor = "0"
        while cursor is not None:
            if cursor in visited or cursor not in pages:
                return False
            visited.add(cursor)
            cursor = pages[cursor][0]
        return len(visited) == len(pages)

    def replies_complete(self):
        return (not self.reply_mismatch and self.reply_target == len(self.reply_owner)
                and all(self._thread_complete(row) for row in self.rows.values()))

    def snapshot(self, title, url, time):
        if not self.ended:
            raise RankingError("一级评论尚未连续读到末页，无法确认完整排名")
        self._check_empty_result()
        result = dict(id=self.work, shortUrl=url, title=title, captured=time, repliesCaptured=time,
                      websiteTotal=self.website_total, pageCount=len(self.visited),
                      replyTotal=len(self.reply_owner), repliesComplete=self.replies_complete(),
                      rows=[dict(row, thread_complete=self._thread_complete(row), thread=list(row["thread"].values())) for row in self.rows.values()])
        if self.work_published_at is not None:
            result["workPublishedAt"] = self.work_published_at
        return result
