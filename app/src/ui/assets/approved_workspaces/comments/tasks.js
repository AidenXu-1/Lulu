"use strict";

const taskClock = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});

function collectionCard(item, href = null) {
  const card = document.createElement(href ? "a" : "button");
  if (href) card.href = href;
  else card.type = "button";
  card.className = "collection-card";
  card.dataset.number = item.number;
  card.append(document.getElementById("collection-task").content.cloneNode(true));
  const get = selector => card.querySelector(selector);
  const when = get(".task-date"), heading = get(".task-title"), action = get(".open-task");
  const published = get(".work-publication"), measures = get(".capture-measures");
  const instant = new Date(item.captured);
  const parts = Object.fromEntries(taskClock.formatToParts(instant).map(part => [part.type, part.value]));
  when.dateTime = item.captured;
  when.setAttribute("aria-label", taskClock.format(instant) + " 采集");
  get(".task-month").textContent = parts.year + "." + parts.month;
  get(".task-day").textContent = parts.day;
  get(".task-hour").textContent = "采集 " + parts.hour + ":" + parts.minute;
  heading.textContent = item.title || "未命名作品";
  heading.title = heading.textContent;
  for (const [node, name] of [[heading,"title"],[when,"date"],[action,"action"],[published,"publication"],[measures,"counts"]]) {
    node.id = "task-" + name + "-" + item.number;
  }
  card.setAttribute("aria-labelledby", [heading.id, when.id, action.id].join(" "));
  card.setAttribute("aria-describedby", published.id + " " + measures.id);
  const publication = workPublication(item);
  const date = get(".work-publication time");
  if (publication) {
    date.dateTime = publication.toISOString();
    date.textContent = taskClock.format(publication);
    date.hidden = false;
  } else {
    published.textContent = "发布时间未记录";
  }
  get(".root-count").textContent = item.roots;
  get(".reply-count-label").textContent = item.replies;
  if (item.status === "not_requested") {
    get(".replies-read").textContent = "未采回复";
  } else if (item.status === "partial") {
    const limit = get(".reply-limit");
    limit.textContent = " · 未读全";
    limit.hidden = false;
  }
  return card;
}

function bindRecentCommentTasks(call, toast) {
  const list = document.querySelector(".collection-cards");
  const status = document.getElementById("recent-status");
  const more = document.getElementById("recent-more");
  const confirmDeletion = bindCaptureDeletion(call, toast);
  let after = null, ceiling = null, hasMore = false;
  let revision = 0, warming, pendingLoad = null;
  let activeCard = null, inputRevision = 0;
  document.getElementById("work-url").addEventListener("input", () => ++inputRevision);
  const frameKey = () => [revision, inputRevision, list.parentElement.scrollTop, innerWidth, innerHeight, devicePixelRatio,
    document.querySelector(".read").textContent, document.getElementById("account-status").textContent].join(",").slice(0,160);
  function clearOpening() {
    activeCard?.classList.remove("opening");
    activeCard?.removeAttribute("aria-busy");
    activeCard = null;
  }

  function append(items) {
    for (const item of items) {
      const card = collectionCard(item);
      const key = {number:item.number, digest:item.digest};
      const warm = () => {
        clearTimeout(warming);
        if (!activeCard && !document.hidden) {
          warming = setTimeout(() => {
            if (card.isConnected && !document.hidden && !activeCard) call("warmRecord", {...key, frame:frameKey()}).catch(() => {});
          }, 45);
        }
      };
      card.addEventListener("pointerenter", warm);
      card.addEventListener("focus", warm);
      card.addEventListener("pointerleave", () => clearTimeout(warming));
      card.addEventListener("blur", () => clearTimeout(warming));
      card.onclick = async () => {
        clearTimeout(warming);
        clearOpening();
        activeCard = card;
        card.classList.add("opening");
        card.setAttribute("aria-busy", "true");
        try { await call("openRecord", {...key, frame:frameKey()}); }
        catch (error) { if (activeCard === card) clearOpening(); toast(error.message); }
      };
      const entry = document.createElement("div");
      entry.className = "collection-card-entry";
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "btn quiet delete-recent-task";
      remove.textContent = "删除";
      remove.title = "移到废纸篓";
      const when = "采于 " + taskClock.format(new Date(item.captured));
      const title = card.querySelector(".task-title").textContent;
      remove.setAttribute("aria-label", "删除「" + title + "」" + when + "的采集记录");
      remove.onclick = () => {
        clearTimeout(warming);
        const keys = [[item.number, item.digest]];
        confirmDeletion.ask({keys, title, when, onDeleted:() => forgetDeleted(keys)});
      };
      entry.append(card, remove);
      list.append(entry);
    }
  }

  function forgetDeleted(keys) {
    const removed = new Set(keys.map(([number]) => number));
    const exists = entry => !removed.has(Number(entry.firstElementChild.dataset.number));
    confirmDeletion.forgetDeleted(removed);
    for (const number of removed) pendingLoad?.add(number);

    const entries = [...list.children];
    const remaining = entries.filter(exists);
    if (remaining.length === entries.length) return;
    ++revision;
    const scroller = list.parentElement;
    const viewportTop = scroller.getBoundingClientRect().top;
    const anchor = remaining.find(entry => entry.getBoundingClientRect().bottom > viewportTop);
    const anchorTop = anchor?.getBoundingClientRect().top;
    const focusIndex = entries.findIndex(entry => !exists(entry) && entry.contains(document.activeElement));
    for (const entry of entries) if (!exists(entry)) {
      if (entry.contains(activeCard)) clearOpening();
      entry.remove();
    }
    if (anchor) scroller.scrollTop += anchor.getBoundingClientRect().top - anchorTop;
    if (!list.childElementCount && !hasMore) status.textContent = "还没有采集记录";
    if (focusIndex >= 0 && !document.hidden) {
      const neighbor = entries.slice(focusIndex + 1).find(exists) || remaining.at(-1);
      const focus = neighbor?.querySelector(".delete-recent-task") ||
        (more.hidden ? document.getElementById("work-url") : more);
      focus.focus({preventScroll:true});
    }
  }

  async function load({appendPage = false, sync = false, reset = false, resume = false} = {}) {
    if (reset || resume) {
      clearTimeout(warming);
      clearOpening();
    }
    const request = new Set();
    pendingLoad = request;
    ++revision;
    const previous = appendPage ? after : null;
    const cap = appendPage ? ceiling : null;
    if (ceiling === null) status.textContent = "正在读取采集记录…";
    more.disabled = true;
    list.setAttribute("aria-busy", "true");
    try {
      const page = await call("recentCaptures", {after:previous, ceiling:cap, sync});
      if (request !== pendingLoad) return;
      const items = page.items.filter(item => !request.has(item.number));
      if (!appendPage) {
        const samePrefix = items.every((item, index) => {
          const card = list.children[index]?.firstElementChild;
          return !card || Number(card.dataset.number) === item.number;
        });
        if (reset || ceiling !== page.ceiling || !samePrefix || (!page.more && list.childElementCount > items.length)) {
          list.replaceChildren();
          list.parentElement.scrollTop = 0;
        }
      }
      if (appendPage || list.childElementCount <= items.length) {
        append(appendPage ? items : items.slice(list.childElementCount));
        after = page.items.at(-1)?.number ?? (appendPage ? after : null);
        hasMore = page.more;
      }
      ceiling = page.ceiling;
      const skipped = page.skipped ? page.skipped + " 份旧记录无法核对。" : "";
      status.textContent = skipped || (!list.childElementCount && !hasMore ? "还没有采集记录" : "");
      if (appendPage && !hasMore && document.activeElement === more) list.lastElementChild?.querySelector(".collection-card").focus();
      more.hidden = !hasMore;
      more.textContent = "更多记录";
      more.onclick = () => load({appendPage:true});
    } catch (error) {
      if (request !== pendingLoad) return;
      status.textContent = error.message;
      more.textContent = "重试";
      more.hidden = false;
      more.onclick = () => load({appendPage, sync});
    } finally {
      if (request === pendingLoad) {
        pendingLoad = null;
        more.disabled = false;
        list.removeAttribute("aria-busy");
      }
    }
  }
  return {load, forgetDeleted};
}
