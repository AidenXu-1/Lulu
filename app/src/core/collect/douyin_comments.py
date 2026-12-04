"""Read a single work through the site's comment panel in Lulu's managed browser."""
from __future__ import annotations

from datetime import datetime
import time
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .comment_pages import CommentPages, CommentReadError, RankingError, single_work_url, work_id
from .douyin_browser import open_douyin_session

_PAGE_ONLY_PROGRESS_SECONDS = 30

# The only page actions are opening the comment panel, scrolling it, and expanding replies.
_PANEL = r"""
const action = arguments[0];
const visible = e => e && e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden';
const gate = document.querySelectorAll('[data-e2e="login-modal"],[data-e2e="login-panel"],[id*="captcha"],iframe[src*="verify"],[role="dialog"]');
if ([...gate].some(e => visible(e) && (/登录|验证|扫码/.test(e.innerText || '') ||
    /captcha|verify/i.test(e.id + (e.getAttribute('src') || ''))))) return 'gate';
const item = [...document.querySelectorAll('[data-e2e="comment-item"]')].find(visible);
const list = item?.closest('[data-e2e="comment-list"]') ||
    [...document.querySelectorAll('[data-e2e="comment-list"]')].find(visible);
if (!list && !item) {
    if (action === 'open') {
        for (const key of ['video-player-comment', 'detail-comment-icon', 'feed-comment-icon']) {
            const candidates = [...document.querySelectorAll('[data-e2e="' + key + '"]')].filter(e => {
                const r = e.getBoundingClientRect();
                return visible(e) && r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth;
            });
            if (candidates.length === 1) { candidates[0].click(); return 'opened'; }
        }
    }
    return 'waiting';
}
let sc = item || list;
while (sc && sc !== document.body && sc !== document.documentElement &&
       (!/auto|scroll/.test(getComputedStyle(sc).overflowY) || sc.scrollHeight <= sc.clientHeight + 3))
    sc = sc.parentElement;
if (sc === document.body || sc === document.documentElement) sc = null;
const passKey = Symbol.for('lulu.commentReplyPass');
if (action === 'rewind') {
    document[passKey] = {nodes: new WeakSet(), ids: new Set()};
    if (sc) sc.scrollTop = 0;
    return 'ready';
}
if (action === 'expand') {
    const scope = list || sc || item.parentElement;
    const expand = /^(?:展开(?:更多)?(?:\d+条?)?回复|展开\d+条(?:回复)?|查看(?:全部|更多|其他|另外)?(?:\d+条?)?回复|更多回复|展开更多)$/;
    const clip = sc?.getBoundingClientRect();
    const top = Math.max(0, clip?.top ?? 0), bottom = Math.min(innerHeight, clip?.bottom ?? innerHeight);
    const pass = document[passKey] ||= {nodes: new WeakSet(), ids: new Set()};
    const match = e => {
        const label = (e.innerText || '').replace(/\s/g, '');
        return label.length < 32 && expand.test(label);
    };
    for (const e of scope.querySelectorAll('button,span,div,a:not([href]),a[href="#"],[role="button"]')) {
        if (!visible(e) || !match(e) || [...e.children].some(match) ||
            e.closest('a[href]:not([href="#"]),[contenteditable="true"],.FduGc_lz,[data-e2e="comment-content"]')) continue;
        const r = e.getBoundingClientRect();
        const y = (Math.max(r.top, top) + Math.min(r.bottom, bottom)) / 2;
        if (r.bottom <= top || r.top >= bottom || r.right <= 0 || r.left >= innerWidth) continue;
        const hit = document.elementFromPoint((Math.max(0, r.left) + Math.min(innerWidth, r.right))/2, y);
        if (!hit || !e.contains(hit)) continue;
        const owner = e.closest('[data-e2e="comment-item"]') || e;
        const id = owner.getAttribute('data-comment-id') || owner.getAttribute('data-id') || owner.id;
        if (pass.nodes.has(owner) || (id && pass.ids.has(id))) continue;
        pass.nodes.add(owner);
        if (id) pass.ids.add(id);
        e.click();
        return 'expanded';
    }
}
if (!sc) return 'end';
const before = sc.scrollTop;
sc.scrollBy(0, Math.max(320, sc.clientHeight * .85));
return sc.scrollTop > before + 1 ? 'scrolled' : 'end';
"""


def _check_cancel(cancelled):
    if cancelled():
        raise InterruptedError("已取消读取")


def _drain(browser, pages, seconds, cancelled):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        _check_cancel(cancelled)
        packet = browser.listen.wait(timeout=.15, raise_err=False)
        if packet:
            pages.ingest(packet.url, packet.response)


def _act(browser, work, action):
    if work_id(browser.url) != work:
        raise CommentReadError("浏览器已离开这条作品，请检查链接或重新登录")
    state = browser.run_js(_PANEL, action, timeout=5)
    if state == "gate":
        raise CommentReadError("抖音提示需要登录或验证，请检查抖音登录后重试")
    return state


def _read_roots(browser, pages, progress, cancelled):
    opened = False
    last_count = -1
    deadline = time.monotonic() + 18
    while not pages.ended:
        _drain(browser, pages, .7, cancelled)
        if pages.ended:
            break
        if last_count != len(pages.visited):
            last_count = len(pages.visited)
            progress(f"正在读取一级评论 · {len(pages.rows)} 条")
            deadline = time.monotonic() + 18
        if time.monotonic() >= deadline:
            raise CommentReadError("一级评论未读到末页，请检查作品和登录状态后重试")
        state = _act(browser, pages.work, "scroll" if opened else "open")
        opened = opened or state == "opened"
        if state == "scrolled":
            deadline = time.monotonic() + 18


def _read_replies(browser, pages, progress, cancelled, finish_replies):
    observed = pages.reply_progress
    page_only_until = None
    while not finish_replies() and not pages.replies_complete():
        _check_cancel(cancelled)
        _act(browser, pages.work, "rewind")
        pass_start = observed
        attempts_left = len(pages.rows) + pages.reply_target
        while not finish_replies() and not pages.replies_complete():
            _check_cancel(cancelled)
            state = _act(browser, pages.work, "expand")
            reached_end = state not in ("expanded", "scrolled")
            if state == "expanded":
                attempts_left -= 1
            if reached_end:
                # Replies may arrive after a button disappears. Keep cancel and
                # early finish responsive while allowing a late page to settle.
                until = time.monotonic() + 10
                while (not finish_replies() and not pages.replies_complete()
                       and pages.reply_progress == observed and time.monotonic() < until):
                    _drain(browser, pages, .3, cancelled)
            else:
                _drain(browser, pages, 1 if state == "expanded" else .45, cancelled)
            current = pages.reply_progress
            if current[0] > observed[0]:
                progress(f"正在读取回复 · {current[0]} 条")
            observed = current
            if reached_end or attempts_left <= 0:
                break
        # A new detail page can expose the continuation without adding reply IDs.
        if observed == pass_start:
            break
        # A first pass may take time to reach the relevant thread. Bound only
        # repeated passes with new cursors that never produce any more replies.
        if observed[0] > pass_start[0]:
            page_only_until = None
        elif page_only_until is None:
            page_only_until = time.monotonic() + _PAGE_ONLY_PROGRESS_SECONDS
        elif time.monotonic() >= page_only_until:
            break


def collect_comments(text, *, browser_path=None, progress=lambda _: None, cancelled=lambda: False,
                     roots_ready=lambda: None, finish_replies=lambda: False):
    url = single_work_url(text)
    _check_cancel(cancelled)
    progress("正在打开作品")
    with open_douyin_session(browser_path, is_cancelled=cancelled) as browser:
        browser.listen.start(targets=("/aweme/v1/web/comment/", "/aweme/v1/web/aweme/detail"), method="GET")
        browser.get(url, timeout=18, retry=0)
        work = work_id(browser.url)
        if not work or (work_id(url) and work != work_id(url)):
            raise CommentReadError("未能打开这条作品，请检查作品链接或登录状态")
        if urlsplit(browser.url).hostname != "www.douyin.com":
            _check_cancel(cancelled)
            browser.get("https://www.douyin.com/video/" + work, timeout=18, retry=0)
        if work_id(browser.url) != work:
            raise CommentReadError("打开的作品与链接不一致，请重新粘贴链接")
        pages = CommentPages(work)
        _read_roots(browser, pages, progress, cancelled)
        if work_id(browser.url) != work:
            raise CommentReadError("浏览器已离开这条作品，请重新读取")
        title = (browser.title or "").removesuffix(" - 抖音").strip() or "抖音作品 " + work
        notice = ""
        try:
            if not pages.replies_complete() and not finish_replies():
                roots_ready()
                _read_replies(browser, pages, progress, cancelled, finish_replies)
        except (InterruptedError, RankingError):
            raise
        except CommentReadError as exc:
            notice = str(exc)
            pages.reply_mismatch = True
        except Exception:
            notice = "回复面板读取中断，可重新读取作品"
            # Root pagination is already complete. Preserve it when the reply panel closes.
            pages.reply_mismatch = True
        _check_cancel(cancelled)
        stamp = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")
        return {**pages.snapshot(title, url, stamp), "replyNotice": notice}
