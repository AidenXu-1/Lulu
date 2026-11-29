"use strict";

function workPublication(capture) {
  const seconds = capture.workPublishedAt;
  return Number.isSafeInteger(seconds) && seconds > 0 && seconds <= 253402300799 ? new Date(seconds * 1000) : null;
}

function bindCaptureDeletion(call, toast) {
  const dialog = document.getElementById("delete-capture-dialog");
  const heading = document.getElementById("delete-capture-heading");
  const subject = document.getElementById("delete-capture-subject");
  const confirm = document.getElementById("delete-capture-confirm");
  const cancel = document.getElementById("delete-capture-cancel");
  const status = document.getElementById("delete-capture-status");
  let request = null;
  dialog.addEventListener("cancel", event => { if (confirm.disabled) event.preventDefault(); });
  dialog.addEventListener("close", () => { if (!dialog.open) request = null; });
  confirm.onclick = async () => {
    if (confirm.disabled || !dialog.open || !request) return;
    const {keys, onDeleted} = request;
    confirm.disabled = cancel.disabled = true;
    status.textContent = "";
    try {
      await call("trashCaptures", {keys});
    } catch (error) {
      status.textContent = error.message;
      return;
    } finally {
      confirm.disabled = cancel.disabled = false;
    }
    dialog.close();
    onDeleted();
    toast(keys.length === 1 ? "已将这次采集移到废纸篓" : "已将 " + keys.length + " 项采集记录移到废纸篓");
  };
  function ask({keys, title, when, onDeleted}) {
    if (confirm.disabled || dialog.open || !keys.length) return;
    request = {keys, onDeleted};
    heading.textContent = title ? "删除这次采集？" : "删除所选采集记录？";
    subject.title = title || keys.length + " 项采集记录";
    subject.querySelector("strong").textContent = subject.title;
    const time = subject.querySelector("time");
    time.hidden = !when;
    time.textContent = when || "";
    status.textContent = "";
    dialog.showModal();
  }
  function forgetDeleted(removed) {
    if (dialog.open && !confirm.disabled && request?.keys.some(([number]) => removed.has(number))) {
      request = null;
      dialog.close();
    }
  }
  return {ask, forgetDeleted};
}

function setupCommentLibrary(call, showCapture, {copyText, csvField, toast, bindRowGestures, selectedQuotes, preview = false}) {
  const el = id => document.getElementById(id);
  const main = el("library"), catalog = el("catalog"), list = el("catalog-items");
  const scroll = catalog.querySelector(".catalog-scroll"), tools = catalog.querySelector(".catalog-tools");
  const back = el("library-back"), search = el("catalog-search");
  const feedback = el("catalog-feedback"), action = el("catalog-action"), footer = el("feed-actions");
  const source = main.querySelector(".source"), results = main.querySelector(".results");
  const materials = el("material-items");
  const filterButton = el("record-filter");
  const selected = new Map(), pendingStars = new Set();
  const bookmarks = el("feed-stars"), deletedLink = el("feed-deleted"), deleteButton = el("record-delete");
  const confirmDeletion = preview ? null : bindCaptureDeletion(call, toast);
  const taskActions = el("task-actions"), taskCount = el("task-selected"), selectAll = el("task-select-all");
  const deleteSelected = el("task-delete-selected"), recover = el("feed-recover");
  const tasksSelected = new Map();
  let allSelected = false, selectionRevision = 0, hasTrashFiles = false;
  let deletedCount = 0, deletedCursor = null;
  let starCount = 0, favoriteCursor = null, journalQuery = "";
  let screen = "off", feedToken = 0, route = 0, timer;
  let offset = 0, ceiling = null, more = false, notice = "", dirty = false;
  let after = null, feedQuery = null, feedFocus = null, feedTop = 0;
  let current = null, lineCount = 0, currentStars = new Set();
  let lastCapture = null, pageTransition = null, openingRecord = null;
  const toggles = new WeakMap();
  const finishGesture = bindRowGestures(scroll, ".material-line", ".thread-toggle:enabled:not([hidden])", node => toggles.get(node)?.());
  const key = row => row.number + ":" + row.cid;
  const journalClock = new Intl.DateTimeFormat("sv-SE", {timeZone:"Asia/Shanghai", year:"numeric",month:"2-digit",
    day:"2-digit",hour:"2-digit",minute:"2-digit",second:"2-digit",hourCycle:"h23"});
  const stamp = item => journalClock.format(item.instant == null ? new Date(item.captured) : item.instant * 1000);

  function button(text, handler, style = "btn quiet") {
    const node = document.createElement("button");
    node.type = "button";
    node.className = style;
    node.textContent = text;
    node.onclick = handler;
    return node;
  }
  function command(label, fn) {
    action.hidden = !label;
    action.disabled = false;
    action.textContent = label;
    action.onclick = fn;
  }
  function message(text) { feedback.textContent = text; }
  function paintScreen() {
    const home = screen === "feed", matches = screen === "matches";
    const record = screen === "detail" || matches;
    const favorites = screen === "favorites", deleted = screen === "deleted";
    footer.hidden = !(home || matches || favorites);
    catalog.hidden = footer.hidden && !deleted;
    tools.hidden = !(home || favorites);
    list.hidden = !home;
    materials.hidden = !(matches || favorites || deleted);
    bookmarks.hidden = !home || !starCount;
    deletedLink.hidden = preview || !home || !deletedCount;
    paintTaskSelection();
    main.querySelector("h1").textContent = deleted ? "已删除" : favorites ? "我的收藏" : "评论库";
    search.placeholder = favorites ? "搜索收藏原话或作品" : "搜索作品、评论或回复";
    search.setAttribute("aria-label", search.placeholder);
    el("record").hidden = !record;
    source.hidden = true;
    results.hidden = screen !== "detail" || lastCapture !== current?.number;
    back.hidden = !(record || favorites || deleted);
    deleteButton.hidden = preview || !record || lastCapture !== current?.number || lastCapture === null;
    el("record-cite").hidden = screen !== "detail";
  }
  function slidePage(direction, commit) {
    pageTransition?.skipTransition();
    if (!direction || !document.startViewTransition || document.hidden ||
        document.documentElement.classList.contains("reduce-motion") ||
        matchMedia("(prefers-reduced-motion: reduce)").matches) {
      commit();
      return;
    }
    const root = document.documentElement;
    root.dataset.librarySlide = direction;
    const transition = document.startViewTransition(commit);
    pageTransition = transition;
    function finished() {
      if (pageTransition !== transition) return;
      pageTransition = null;
      delete root.dataset.librarySlide;
    }
    transition.finished.then(finished, finished);
    return transition.updateCallbackDone;
  }

  function syncSelection() {
    el("feed-picked").textContent = "已选 " + selected.size + " 条";
    el("feed-clear").hidden = !selected.size;
    footer.classList.toggle("without-selection", !selected.size);
    for (const id of ["feed-copy","feed-export","feed-cite"]) el(id).disabled = !selected.size;
  }
  function paintTaskSelection() {
    const show = screen === "feed";
    recover.hidden = preview || !show || !hasTrashFiles;
    taskActions.hidden = preview || !show || !offset;
    taskCount.textContent = tasksSelected.size ? "已选 " + tasksSelected.size + " 项" : "";
    selectAll.textContent = allSelected ? "取消全选" : "全选";
    selectAll.disabled = !offset || list.inert;
    deleteSelected.disabled = !tasksSelected.size || list.inert;
    for (const checkbox of list.querySelectorAll(".task-pick input")) {
      checkbox.checked = tasksSelected.has(Number(checkbox.value));
    }
  }
  function clearTaskSelection() {
    ++selectionRevision;
    allSelected = false;
    tasksSelected.clear();
    paintTaskSelection();
  }
  selectAll.onclick = async () => {
    if (allSelected) { clearTaskSelection(); return; }
    const token = ++selectionRevision;
    selectAll.disabled = true;
    try {
      const keys = await call("captureKeys", {query:search.value.trim(), ceiling});
      if (token !== selectionRevision || screen !== "feed") return;
      tasksSelected.clear();
      for (const [number, digest] of keys) tasksSelected.set(number, digest);
      allSelected = Boolean(tasksSelected.size);
    } catch (error) {
      if (token === selectionRevision) toast(error.message);
    } finally { if (token === selectionRevision) paintTaskSelection(); }
  };
  recover.onclick = async () => {
    recover.disabled = true;
    try {
      const count = await call("restoreCaptureFile",{});
      if (count) {
        toast("已恢复 " + count + " 项采集记录");
        if (screen === "feed") loadFeed(false);
        else dirty = true;
      }
    } catch (error) { toast(error.message); }
    finally { recover.disabled = false; }
  };
  function homeFooter() {
    command(more ? "更多手记" : "", () => loadFeed(true));
    const empty = search.value.trim() ? "没有找到相关作品、评论或回复。" :
      "采集完成后，这次采集会自动保存为一篇手记。";
    message([!offset && empty, notice].filter(Boolean).join(" "));
    if (!offset && !search.value.trim() && !notice)
      command("去采集评论", () => call("collect", {}).catch(error => toast(error.message)));
  }
  function highlight(node, text) {
    node.replaceChildren();
    const query = search.value.trim();
    const at = query ? text.toLowerCase().indexOf(query.toLowerCase()) : -1;
    if (at < 0) { node.textContent = text; return; }
    const mark = document.createElement("mark");
    mark.textContent = text.slice(at, at + query.length);
    node.append(text.slice(0, at), mark, text.slice(at + query.length));
  }
  function contextOf(row) {
    return row.direct_text || row.root_text || "";
  }
  function contextLabel(row) {
    return row.target && !row.direct_text ? "所属一级评论" : "回应";
  }
  function paintStar(node, on, reply) {
    node.setAttribute("aria-pressed", String(Boolean(on)));
    node.title = on ? "取消收藏" : (reply ? "收藏这条回复" : "收藏这条评论");
    node.setAttribute("aria-label", node.title);
  }

  function wireStar(node, work, cid, number, on, reply) {
    const identity = work + ":" + cid;
    node.dataset.favorite = identity;
    paintStar(node, on, reply);
    node.onclick = async () => {
      if (pendingStars.has(identity)) return;
      pendingStars.add(identity);
      try {
        const saved = await call("favorite", {work,cid,number,enabled:node.getAttribute("aria-pressed") !== "true"});
        if (current?.work === work) {
          if (saved) currentStars.add(cid); else currentStars.delete(cid);
        }
        main.querySelectorAll('[data-favorite="' + CSS.escape(identity) + '"]').forEach(n => paintStar(n,saved,reply));
        starCount = Math.max(0, starCount + (saved ? 1 : -1));
        bookmarks.hidden = screen !== "feed" || !starCount;
        if (screen === "favorites" && !saved) {
          const row = node.closest(".material");
          if (row?.isConnected) {
            const next = row.nextElementSibling || row.previousElementSibling;
            const hadFocus = row.contains(document.activeElement);
            selected.delete(row.dataset.key);
            row.remove();
            syncSelection();
            if (hadFocus) (next?.querySelector(".star") || back).focus({preventScroll:true});
            if (!materials.childElementCount && !action.hidden) loadFavorites(false);
            else if (!materials.childElementCount) favoriteEmpty();
          }
        }
      } catch (error) { toast(error.message); }
      finally { pendingStars.delete(identity); }
    };
  }

  function material(row, nested = false) {
    const node = el("material-row").content.firstElementChild.cloneNode(true);
    const identity = key(row);
    node.dataset.key = identity;
    node.classList.toggle("nested", nested);
    const checkbox = node.querySelector("input"), star = node.querySelector(".star");
    const body = node.querySelector(".material-text");
    highlight(body, row.text);
    if (row.parent && (!nested || row.target)) {
      const context = node.querySelector(".reply-context");
      context.hidden = false;
      context.textContent = contextLabel(row) + " · " + contextOf(row);
    }
    node.querySelector(".material-likes").textContent = row.likes == null ? "点赞未标注" : row.likes + " 赞";
    checkbox.setAttribute("aria-label", "选择" + (row.parent ? "回复" : "评论") + "：" + row.text);
    checkbox.checked = selected.has(identity);
    checkbox.onchange = () => {
      if (checkbox.checked) selected.set(identity, row);
      else selected.delete(identity);
      catalog.querySelectorAll('[data-key="' + CSS.escape(identity) + '"] > .material-line .material-pick input').forEach(input => {
        if (input.closest(".material").dataset.key === identity) input.checked = checkbox.checked;
      });
      syncSelection();
    };
    wireStar(star, row.work, row.cid, row.number, row.starred, Boolean(row.parent));
    if (screen === "favorites") {
      const sourceLabel = document.createElement("small");
      sourceLabel.className = "favorite-source";
      sourceLabel.textContent = (row.title || "未命名作品") + " · " + stamp(row).slice(0,16);
      node.querySelector(".material-body").append(sourceLabel);
    }
    if (!row.parent && screen !== "favorites") {
      const toggle = node.querySelector(".thread-toggle");
      const partial = row.declared == null || row.fetched !== row.declared || !row.complete;
      const saved = row.saved_replies;
      if (saved) {
        toggle.hidden = false;
        toggle.textContent = saved + " 条回复";
        if (partial || saved !== row.fetched || row.status === "not_requested") {
          const status = row.status === "not_requested" ? "该次未采回复" :
            "该次读到 " + row.fetched + " 条，平台标注" + (row.declared == null ? "数未知" : " " + row.declared + " 条");
          toggle.title = status;
        }
        attachThread(node, toggle, row);
      }
    }
    return node;
  }
  function attachThread(node, toggle, row) {
    const drawer = document.createElement("div"), inner = document.createElement("div");
    drawer.className = "material-thread";
    drawer.inert = true;
    drawer.append(inner);
    node.append(drawer);
    let loaded = 0, loading = false;
    async function loadReplies() {
      if (loading) return;
      loading = true;
      drawer.setAttribute("aria-busy", "true");
      const next = inner.querySelector("button.thread-more");
      if (next) next.disabled = true;
      try {
        const page = await call("materials", {number:row.number,parent:row.cid,offset:loaded});
        next?.remove();
        page.items.forEach(reply => inner.append(material(reply, true)));
        loaded += page.items.length;
        if (page.more) inner.append(button("更多回复", loadReplies, "btn quiet thread-more"));
      } catch (error) {
        next?.remove();
        inner.append(button("重试读取回复", loadReplies, "btn quiet thread-more"));
        toast(error.message);
      } finally {
        loading = false;
        drawer.removeAttribute("aria-busy");
        drawer.classList.toggle("expanded", toggle.getAttribute("aria-expanded") === "true");
      }
    }
    toggle.title = [toggle.title, "单击回复数或双击评论行展开、收起"].filter(Boolean).join("。");
    toggles.set(toggle, () => {
      const open = toggle.getAttribute("aria-expanded") !== "true";
      toggle.setAttribute("aria-expanded", String(open));
      drawer.inert = !open;
      if (open && !inner.childElementCount) loadReplies();
      else drawer.classList.toggle("expanded", open);
    });
  }
  function taskCard(item, when) {
    let firstClick = null;
    const open = slide => {
      ++selectionRevision;
      feedFocus = card;
      feedTop = scroll.scrollTop;
      showRecord(item, {slide});
      if (!slide) back.focus({preventScroll:true});
    };
    const select = (on, all = false) => {
      ++selectionRevision;
      if (on) tasksSelected.set(item.number, item.digest);
      else tasksSelected.delete(item.number);
      allSelected = all;
      paintTaskSelection();
    };
    const card = button("", event => {
      if (preview || !event.detail) { open(event.isTrusted); return; }
      if (event.detail !== 1) return;
      const wasSelected = tasksSelected.has(item.number), wasAllSelected = allSelected;
      select(!wasSelected);
      firstClick = {wasSelected, wasAllSelected, revision:selectionRevision};
    }, "task-card record-open");
    card.dataset.number = item.number;
    if (!preview) {
      card.ondblclick = () => {
        if (firstClick?.revision === selectionRevision) {
          select(firstClick.wasSelected, firstClick.wasAllSelected);
        }
        firstClick = null;
        open(true);
      };
      card.onkeydown = event => {
        if (event.key !== " ") return;
        event.preventDefault();
        if (!event.repeat) select(!tasksSelected.has(item.number));
      };
      card.setAttribute("aria-description", "按空格选择，按回车查看评论");
    }
    const time = document.createElement("time"), title = document.createElement("strong");
    time.dateTime = item.captured;
    time.title = "采集于 " + when;
    time.setAttribute("aria-label", time.title);
    const hour = document.createElement("small");
    hour.textContent = when.slice(11,16);
    time.append(when.slice(8,10), hour);
    const sheet = document.createElement("span"), cue = document.createElement("span");
    sheet.className = "journal-sheet";
    cue.className = "journal-open";
    cue.textContent = "›";
    cue.title = preview ? "查看评论" : "双击查看评论";
    cue.setAttribute("aria-hidden","true");
    highlight(title, item.title || "未命名作品");
    title.title = title.textContent;
    const stats = document.createElement("span");
    stats.className = "task-counts";
    const publication = workPublication(item);
    const published = document.createElement(publication ? "time" : "span");
    published.className = "task-published";
    if (publication) {
      published.dateTime = publication.toISOString();
      published.textContent = "发布于 " + journalClock.format(publication).slice(0,16);
    } else published.textContent = "发布时间未记录";
    const comments = document.createElement("span"), replies = document.createElement("span");
    comments.textContent = item.websiteTotal == null ? "已采评论 " + item.roots : "总评论 " + item.websiteTotal;
    if (item.websiteTotal != null) comments.title = "采集时作品页标注的评论总数";
    replies.textContent = "已采回复 " + item.replies;
    stats.append(published, comments, replies);
    sheet.append(title, cue, stats);
    card.append(time, sheet);
    const entry = document.createElement("div");
    entry.className = "task-entry";
    entry.append(card);
    if (!preview) {
      const pick = document.createElement("label");
      const checkbox = document.createElement("input");
      pick.className = "task-pick";
      checkbox.type = "checkbox";
      checkbox.value = item.number;
      checkbox.setAttribute("aria-label", "选择「" + title.textContent + "」 " + when + " 的采集记录");
      checkbox.onchange = () => select(checkbox.checked);
      pick.append(checkbox);
      entry.append(pick);
    }
    return entry;
  }

  function appendTasks(items) {
    let section = list.lastElementChild;
    for (const item of items) {
      const when = stamp(item), month = when.slice(0,7);
      if (section?.dataset.month !== month) {
        section = document.createElement("section");
        section.className = "journal-month"; section.dataset.month = month;
        const heading = document.createElement("h2");
        heading.textContent = month.slice(0,4) + " 年 " + Number(month.slice(5)) + " 月";
        section.append(heading); list.append(section);
      }
      section.append(taskCard(item, when));
    }
  }

  async function loadFeed(append = false, sync = false, preservePosition = false) {
    finishGesture();
    const token = ++feedToken;
    const query = search.value.trim();
    const canPreserve = preservePosition && !append && feedQuery === query;
    clearTimeout(timer); command("");
    list.inert = true; list.setAttribute("aria-busy","true");
    paintTaskSelection();
    if (!append && !list.childElementCount) message("正在读取采集任务…");
    try {
      const page = await call("listCaptures",{query, after:append ? after : null,
        ceiling:append ? ceiling : null, sync});
      if (token !== feedToken || screen !== "feed") return;
      const cards = canPreserve ? list.querySelectorAll(".task-card") : [];
      const keepCards = canPreserve && ceiling === page.ceiling &&
        (page.more ? cards.length >= page.items.length : cards.length === page.items.length) &&
        page.items.every((item, index) => Number(cards[index].dataset.number) === item.number);
      if (!keepCards) {
        if (!append) {
          list.replaceChildren(); offset = 0; scroll.scrollTop = 0;
          if (ceiling !== page.ceiling) { ++selectionRevision; allSelected = false; }
        }
        appendTasks(page.items);
        offset += page.items.length;
        after = page.items.at(-1)?.number;
        more = page.more;
      }
      ceiling = page.ceiling;
      feedQuery = query;
      starCount = page.starCount;
      deletedCount = page.deletedCount || 0;
      hasTrashFiles = Boolean(page.hasTrashFiles);
      bookmarks.hidden = !starCount;
      deletedLink.hidden = preview || !deletedCount;
      if (sync) notice = page.skipped ? page.skipped + " 份旧记录暂时无法核对。" : "";
      homeFooter();
    } catch (error) {
      if (token !== feedToken || screen !== "feed") return;
      if (!append && !canPreserve) { list.replaceChildren(); offset = 0; }
      message(error.message); command("重试", () => loadFeed(append, sync, preservePosition));
    } finally {
      if (token === feedToken) {
        list.inert = false; list.removeAttribute("aria-busy"); paintTaskSelection();
      }
    }
  }

  async function showRecord(item, {prepare = false, slide = false} = {}) {
    const token = ++route;
    openingRecord = {number:item.number, token};
    const captured = el("record-time"), published = el("record-published"), details = el("record-details");
    function showHeader() {
      main.parentElement.querySelectorAll("dialog[open]").forEach(dialog => dialog.close());
      current = item;
      screen = "detail";
      el("record-title").textContent = item.title || "采集记录";
      captured.hidden = !item.captured;
      if (item.captured) {
        captured.dateTime = item.captured;
        captured.textContent = "采于 " + stamp(item);
      }
      published.hidden = details.hidden = filterButton.hidden = el("record-retry").hidden = true;
      lastCapture = null;
    }
    if (!slide) {
      showHeader();
      el("record-summary").textContent = prepare ? "" : "正在读取…";
      if (!prepare) paintScreen();
    }
    try {
      const result = await call("openCapture", {number:item.number, digest:item.digest});
      if (token !== route) return;
      let matches;
      if (slide && item.hits) {
        try { matches = await call("materials", {number:item.number,query:search.value.trim(),offset:0}); }
        catch { /* The matching view handles retries. */ }
      }
      if (token !== route) return;
      await slidePage(slide ? "open" : "", () => {
        if (token !== route) return;
        if (slide) showHeader();
        current = {...item, work:result.id};
        currentStars = new Set(result.starred);
        showCapture(result, true);
        captured.dateTime = result.captured;
        captured.textContent = "采于 " + stamp(result);
        captured.hidden = false;
        lastCapture = item.number;
        el("record-title").textContent = result.title || "未命名作品";
        el("record-summary").textContent = "";
        const publication = workPublication(result);
        if (publication) {
          published.dateTime = publication.toISOString();
          published.textContent = "作品发布于 " + journalClock.format(publication).slice(0,16);
          published.hidden = false;
        }
        details.hidden = false;
        filterButton.hidden = !item.hits;
        setView(item.hits ? "matches" : "detail", matches);
        if (slide) back.focus({preventScroll:true});
      });
    } catch (error) {
      if (token !== route) return;
      if (slide) { toast(error.message); return; }
      el("record-summary").textContent = error.message;
      paintScreen();
      el("record-retry").hidden = false;
      el("record-retry").onclick = () => showRecord(item);
    } finally {
      if (openingRecord?.token === token) openingRecord = null;
    }
  }
  function showLinePage(page) {
    page.items.forEach(row => materials.append(material(row)));
    lineCount += page.items.length;
    message(lineCount ? "" : "暂无符合条件的内容。");
    command(page.more ? "显示更多" : "", () => loadLines(true));
  }
  function resetLines() {
    materials.replaceChildren();
    lineCount = 0;
    scroll.scrollTop = 0;
  }
  async function loadLines(append) {
    const token = ++route;
    if (!append) resetLines();
    message(append ? "" : "正在读取…"); command("");
    try {
      const page = await call("materials", {number:current.number,query:search.value.trim(),offset:lineCount});
      if (token !== route) return;
      showLinePage(page);
    } catch (error) {
      if (token !== route) return;
      message(error.message); command("重试", () => loadLines(append));
    }
  }

  function setView(next, page) {
    ++route; finishGesture(); screen = next;
    filterButton.textContent = next === "matches" ? "查看当次全部" : "查看匹配原话";
    filterButton.setAttribute("aria-pressed",String(next === "matches"));
    paintScreen();
    if (page) { resetLines(); showLinePage(page); }
    else if (next === "matches") loadLines(false);
  }
  filterButton.onclick = () => setView(screen === "matches" ? "detail" : "matches");
  function favoriteEmpty() {
    message(search.value.trim() ? "没有找到匹配的收藏。" : "还没有收藏的评论或回复。");
  }
  async function loadFavorites(append) {
    const token = ++route;
    if (!append) {
      materials.replaceChildren(); favoriteCursor = null; scroll.scrollTop = 0;
    }
    command(""); message(append ? "" : "正在读取收藏…");
    try {
      const page = await call("favorites", {query:search.value.trim(),before:favoriteCursor});
      if (token !== route || screen !== "favorites") return;
      for (const row of page.items) materials.append(material(row));
      if (page.items.length) favoriteCursor = page.items.at(-1).bookmark;
      message("");
      if (!materials.childElementCount) favoriteEmpty();
      command(page.more ? "更多收藏" : "", () => loadFavorites(true));
    } catch (error) {
      if (token !== route || screen !== "favorites") return;
      message(error.message); command("重试", () => loadFavorites(append));
    }
  }
  bookmarks.onclick = () => {
    ++feedToken; clearTimeout(timer); finishGesture();
    journalQuery = search.value; feedTop = scroll.scrollTop; feedFocus = bookmarks;
    screen = "favorites"; search.value = "";
    clearTaskSelection(); paintScreen(); back.focus(); loadFavorites(false);
  };
  async function loadDeleted(append = false) {
    const token = ++route;
    if (!append) {
      materials.replaceChildren(); deletedCursor = null; scroll.scrollTop = 0;
    }
    command(""); message(append ? "" : "正在读取已删除的记录…");
    try {
      const page = await call("deletedCaptures", {after:deletedCursor});
      if (token !== route) return;
      for (const item of page.items) {
        const row = document.createElement("article");
        const text = document.createElement("div"), title = document.createElement("strong");
        const time = document.createElement("time");
        row.className = "deleted-record";
        title.textContent = item.title || "未命名作品"; title.title = title.textContent;
        time.dateTime = item.captured; time.textContent = "采于 " + stamp(item);
        const restore = button("恢复", async () => {
          restore.disabled = true;
          try {
            await call("setDeleted", {number:item.number, digest:item.digest, deleted:false});
            dirty = true;
            toast("已恢复采集记录");
            if (screen === "deleted") {
              await loadDeleted();
              if (screen === "deleted") (materials.querySelector("button") || back).focus({preventScroll:true});
            } else if (screen === "feed") {
              dirty = false;
              loadFeed(false);
            }
          } catch (error) { toast(error.message); }
          finally { restore.disabled = false; }
        }, "btn secondary");
        restore.setAttribute("aria-label", "恢复采集记录 " + title.textContent + " " + stamp(item));
        text.append(title, time);
        row.append(text, restore); materials.append(row);
      }
      deletedCursor = page.items.at(-1)?.number ?? deletedCursor;
      message(materials.childElementCount ? "" : "暂无已删除的采集记录。");
      command(page.more ? "更多记录" : "", () => loadDeleted(true));
    } catch (error) {
      if (token !== route) return;
      message(error.message); command("重试", () => loadDeleted(append));
    }
  }
  deletedLink.onclick = () => {
    ++feedToken; clearTimeout(timer); finishGesture();
    feedTop = scroll.scrollTop; feedFocus = deletedLink;
    screen = "deleted"; clearTaskSelection(); paintScreen(); back.focus();
    loadDeleted();
  };
  function forgetDeleted(keys) {
    ++selectionRevision;
    const removed = new Set(keys.map(([number]) => number));
    confirmDeletion?.forgetDeleted(removed);
    if (dialog.open && quoteRows.some(row => removed.has(row.number))) {
      ++quoteRequest;
      quoteRows = [];
      submit.disabled = true;
      if (!quoting) el("quote-note").textContent = "引用来源已被删除，请取消后重新选择评论。";
    }
    if (openingRecord?.token === route && removed.has(openingRecord.number)) ++route;
    for (const [id, row] of selected) if (removed.has(row.number)) selected.delete(id);
    for (const number of removed) tasksSelected.delete(number);
    if (!tasksSelected.size) allSelected = false;
    syncSelection();
    dirty = true;
    if ((screen === "detail" || screen === "matches") && removed.has(current?.number)) back.click();
    else if (screen === "feed") {
      dirty = false;
      loadFeed(false);
    } else if (screen === "favorites") loadFavorites(false);
  }
  deleteButton.onclick = () => {
    if (lastCapture !== current?.number || !confirmDeletion) return;
    const keys = [[current.number,current.digest]];
    confirmDeletion.ask({keys, title:el("record-title").textContent, when:el("record-time").textContent,
      onDeleted:() => forgetDeleted(keys)});
  };
  deleteSelected.onclick = () => {
    const keys = [...tasksSelected];
    confirmDeletion?.ask({keys, onDeleted:() => {
      if (screen === "feed") {
        clearTaskSelection();
        search.focus({preventScroll:true});
      }
      forgetDeleted(keys);
    }});
  };
  back.onclick = event => {
    const fromFavorites = screen === "favorites", fromDeleted = screen === "deleted";
    const fromRecord = screen === "detail" || screen === "matches";
    const token = ++route;
    clearTimeout(timer);
    slidePage(fromRecord && (event.isTrusted || event.detail > 0) ? "back" : "", () => {
      if (token !== route) return;
      screen = "feed"; finishGesture();
      if (fromFavorites) search.value = journalQuery;
      materials.replaceChildren(); list.inert = false; paintScreen(); homeFooter();
      scroll.scrollTop = feedTop;
      (feedFocus?.isConnected && !feedFocus.hidden ? feedFocus : search).focus({preventScroll:true});
      if (dirty || ((fromFavorites || fromDeleted) && list.hasAttribute("aria-busy"))) {
        dirty = false;
        loadFeed(false, true, true);
      }
    });
  };
  search.oninput = () => {
    clearTimeout(timer); ++route; command("");
    if (screen === "favorites") {
      materials.replaceChildren();
      timer = setTimeout(() => loadFavorites(false),140);
    } else {
      ++feedToken; list.inert = true; list.setAttribute("aria-busy","true");
      clearTaskSelection();
      timer = setTimeout(() => loadFeed(),140);
    }
  };
  document.addEventListener("keydown", event => {
    if ((screen !== "feed" && screen !== "favorites") || el("quote-dialog").open || !(event.metaKey || event.ctrlKey) ||
        event.altKey || event.shiftKey || event.key.toLowerCase() !== "f") return;
    event.preventDefault(); search.focus(); search.select();
  });
  el("feed-clear").onclick = () => {
    selected.clear(); catalog.querySelectorAll(".material input:checked").forEach(box => {box.checked = false;});
    syncSelection();
  };
  el("feed-copy").onclick = async () => {
    try { await copyText([...selected.values()].map(row => row.text).join("\n\n")); toast("已复制原话"); }
    catch (error) { toast(error.message || "复制失败"); }
  };
  el("feed-export").onclick = async () => {
    const rows = [["作品","来源链接","采集时间","层级","正文","点赞数","所属一级评论","直接回应原文","作品编号","素材编号"]];
    for (const row of selected.values()) rows.push([row.title,row.url,row.captured,row.parent ? "回复" : "一级评论",
      row.text,row.likes,row.root_text,row.direct_text || (!row.target ? row.root_text : ""),"'"+row.work,"'"+row.cid]);
    const text = "\uFEFF" + rows.map(line => line.map(csvField).join(",")).join("\r\n") + "\r\n";
    try { if (await call("save",{text,name:"评论素材_" + selected.size + "条.csv"})) toast(preview ? "已发起 CSV 下载" : "已导出所选素材"); }
    catch (error) { toast(error.message); }
  };
  const dialog = el("quote-dialog"), target = el("quote-target"), submit = el("quote-save");
  let quoting = false, quoteRequest = 0;
  dialog.addEventListener("cancel", event => { if (quoting) event.preventDefault(); });
  let quoteRows = [];
  if (preview) {
    el("feed-cite").textContent = el("record-cite").textContent = "下载引用稿";
  }
  el("feed-cite").onclick = () => openQuote([...selected.values()]);
  el("record-cite").onclick = () => openQuote(selectedQuotes().map(row => ({...row,number:current.number})));
  async function openQuote(rows) {
    if (!rows.length) return;
    quoteRows = rows;
    const request = ++quoteRequest;
    target.replaceChildren(new Option(preview ? "本地文本文件（离线体验）" : "新建一篇文稿",""));
    submit.textContent = preview ? "下载引用稿" : "写入并打开";
    el("quote-context-label").hidden = !rows.some(row => row.parent);
    el("quote-note").textContent = "已选 " + rows.length + " 条素材，将保留作品出处。";
    submit.disabled = true; dialog.showModal();
    try {
      const docs = await call("documents",{});
      if (request !== quoteRequest || !dialog.open) return;
      docs.forEach(doc => target.add(new Option(doc.title || "未命名文稿",doc.id)));
      submit.disabled = false;
    } catch (error) { if (request === quoteRequest) el("quote-note").textContent = error.message; }
  };
  submit.onclick = async () => {
    if (quoting || !quoteRows.length || submit.disabled) return;
    quoting = true; submit.disabled = true; dialog.querySelector("[value=cancel]").disabled = true;
    try {
      await call("cite",{keys:quoteRows.map(row => [row.number,row.cid]),
        document:target.value,context:el("quote-context").checked});
      dialog.close(); toast(preview ? "已发起引用稿下载" : "已写入文稿");
    } catch (error) { el("quote-note").textContent = error.message; }
    finally { quoting = false; submit.disabled = !quoteRows.length; dialog.querySelector("[value=cancel]").disabled = false; }
  };
  return {
    starFor(cid, reply = false) {
      if (!current || screen !== "detail") return null;
      const node = el("material-row").content.querySelector(".star").cloneNode(true);
      wireStar(node, current.work, cid, current.number, currentStars.has(cid), reply);
      return node;
    },
    async enter(item = null, options = {}) {
      ++route; clearTimeout(timer);
      main.classList.remove("collection-home");
      main.classList.add("library-view"); main.querySelector("h1").textContent = "评论库";
      if (screen === "favorites") search.value = journalQuery;
      document.title = "Lulu · 评论库";
      syncSelection();
      if (item) {
        ++feedToken; dirty = true;
        feedFocus = search; feedTop = 0;
        await showRecord(item, options);
        if (!options.prepare && screen === "detail") back.focus({preventScroll:true});
      } else {
        screen = "feed"; paintScreen(); loadFeed(false,true);
      }
    },
    reveal() {
      back.focus({preventScroll:true});
      return new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    },
    leave() {
      if (screen === "favorites") search.value = journalQuery;
      screen = "off"; ++route; ++feedToken; clearTimeout(timer);
      main.classList.remove("library-view");
      main.classList.add("collection-home"); main.querySelector("h1").textContent = "评论采集";
      document.title = "Lulu · 评论采集"; catalog.hidden = back.hidden = el("record").hidden = true;
      source.hidden = false; results.hidden = true; el("record-cite").hidden = true;
    },
    forgetDeleted,
    refresh() {
      if (screen === "feed") loadFeed(false, true, true);
      else if (screen === "favorites") { dirty = true; loadFavorites(false); }
      else if (screen !== "off") dirty = true;
    }
  };
}
