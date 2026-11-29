(() => {
  "use strict";
  const byId = (id) => document.getElementById(id);
  let sample = null, archive = null, recentTasks = null;
  let recordReplySummary = "";
  let host = null;
  let reading = false;
  let rootsReady = false;
  let account = null;
  let loginPending = false;
  const demo = document.getElementById("sample");
  document.addEventListener("keydown", (event) => {
    if (["Tab", "Enter", " ", "Escape", "ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(event.key)) {
      document.documentElement.classList.add("keyboard-mode");
    }
  }, true);
  document.addEventListener("pointerdown", () => {
    document.documentElement.classList.remove("keyboard-mode");
    document.body.classList.remove("keyboard-mode");
  }, true);
  const icons = {
    trash: "M3 6h18 M9 6V3h6v3 M5 6l1 15h12l1-15 M10 10v7 M14 10v7",
    star: "m12 3 2.7 5.6 6.2.9-4.5 4.3 1.1 6.2-5.5-2.9-5.5 2.9 1.1-6.2-4.5-4.3 6.2-.9Z",
    headphones: "M3 17v-5a9 9 0 0 1 18 0v5 M3 13h4v7H5a2 2 0 0 1-2-2z M21 13h-4v7h2a2 2 0 0 0 2-2z",
    comment: "M4 4h16v12H9l-5 4z M8 8h8 M8 12h5",
    archiveComments: "M3 4h13v9H7l-4 3z M7 7.5h5 M8 16h9l4 4V8h-2",
    grid: "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
    mic: "M9 6a3 3 0 0 1 6 0v7a3 3 0 0 1-6 0z M5 12a7 7 0 0 0 14 0 M12 19v3 M9 22h6",
    video: "M3 5h12v14H3z M15 10l6-4v12l-6-4",
    film: "M4 4h16a1 1 0 0 1 1 1v14a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1z M3 8h18 M7 4l2 4 M13 4l2 4 m-4 3 4 2.5-4 2.5z",
    doc: "M6 3h8l4 4v14H6z M14 3v5h4 M9 12h6 M9 16h6",
    wave: "M4 9v6 M8 5v14 M12 8v8 M16 3v18 M20 9v6",
    bin: "M3 6h18 M9 6V3h6v3 M5 6l1 15h12l1-15 M10 10v7 M14 10v7",
    cube: "M12 2 3 7v10l9 5 9-5V7z M3 7l9 5 9-5 M12 12v10",
    book: "M3 4q6-1 9 2 3-3 9-2v14q-6-1-9 2-3-3-9-2z M12 6v14",
    send: "m3 10 18-7-6 18-4-8z M11 13 21 3",
    link: "m10 13 4-4 M8 16l-1 1a4 4 0 0 1-6-6l4-4a4 4 0 0 1 6 0 M16 8l1-1a4 4 0 0 1 6 6l-4 4a4 4 0 0 1-6 0",
    chevron: "m9 5 7 7-7 7",
    back: "m14 5-7 7 7 7",
    search: "M15.5 15.5 21 21 M17.5 10.5a7 7 0 1 1-14 0 7 7 0 1 1 14 0",
    refresh: "M20 5v5h-5 M19.5 10a8 8 0 1 0 .3 4",
    close: "m6 6 12 12 M18 6 6 18",
    checklist: "m3 6 1.5 1.5L7 4 M10 6h11 M3 12l1.5 1.5L7 10 M10 12h11 M3 18l1.5 1.5L7 16 M10 18h11",
    copy: "M8 8h12v13H8z M16 5V3H3v14h2",
    download: "M12 3v11 M7 10l5 5 5-5 M4 16v5h16v-5",
  };
  document.querySelectorAll("[data-icon]").forEach((icon) => {
    icon.setAttribute("aria-hidden", "true");
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "1.65");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    const path = document.createElementNS(svg.namespaceURI, "path");
    path.setAttribute("d", icons[icon.dataset.icon]);
    svg.append(path);
    icon.append(svg);
  });

  let ranked = [];
  let byComment = new Map();
  const orderPicker = byId("comment-order");
  const oldestOption = byId("oldest-order");
  LuluSelect.enhance(orderPicker.parentElement);
  window.addEventListener("hashchange", () => LuluSelect.close({immediate: true}));
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) LuluSelect.close({immediate: true});
  });
  const hasDate = row => Number.isSafeInteger(row.postedAt) && row.postedAt > 0 && row.postedAt <= 253402300799;
  const commentClock = new Intl.DateTimeFormat("zh-CN", {
    timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23"
  });
  function dateText(row) {
    return hasDate(row) ? commentClock.format(row.postedAt * 1000) : "时间未知";
  }

  function rank(rows, order = "most") {
    return [...rows].sort((a, b) => {
      if (order === "oldest") {
        const datedA = hasDate(a), datedB = hasDate(b);
        if (datedA !== datedB) return datedA ? -1 : 1;
        if (datedA && a.postedAt !== b.postedAt) return a.postedAt - b.postedAt;
      } else if (a.likes !== b.likes) {
        return b.likes - a.likes;
      }
      return a.id.length - b.id.length || a.id.localeCompare(b.id, "en");
    }).map((row, index) => ({...row, rank: index + 1}));
  }
  const expanded = new Set();
  const excluded = new Set();
  const pickedReplies = new Map();
  let mode = "all";
  let missingDates = 0;
  let visible = [];
  let rendered = 0;
  const scrollArea = byId("scroll-area");
  let toastTimer;

  function visibleLimit() {
    if (mode === "all" || !ranked.length) return {count: ranked.length};
    const raw = byId("top").value.trim();
    const count = Number(raw);
    if (!/^\d+$/.test(raw) || !Number.isSafeInteger(count) || count < 1) {
      return {count: 0, error: "请输入大于 0 的整数。"};
    }
    return {count, note: count > ranked.length ? "实有 " + ranked.length + " 条" : ""};
  }

  function selectionCounts() {
    let roots = 0, replies = 0, remaining = 0, replyTotal = 0;
    let declared = 0, parentRead = 0, unknown = false;
    for (const row of visible) {
      const picked = pickedReplies.get(row.id)?.size || 0;
      replyTotal += row.thread.length;
      replies += picked;
      if (!excluded.has(row.id)) {
        roots++;
        parentRead += row.thread.length;
        if (row.replies == null) unknown = true;
        else declared += row.replies;
        remaining += row.thread.length - picked;
      }
    }
    return {roots, replies, remaining, replyTotal, declared, parentRead, unknown};
  }

  function updateBulkBox(box, selected, total) {
    box.disabled = total === 0;
    box.checked = total > 0 && selected === total;
    box.indeterminate = selected > 0 && selected < total;
  }

  function refreshSelection() {
    const {roots, replies, replyTotal} = selectionCounts();
    updateBulkBox(byId("select-all"), roots, visible.length);
    updateBulkBox(byId("select-all-replies"), replies, replyTotal);
    const picked = byId("picked");
    const rootCount = Object.assign(document.createElement("b"), {textContent: roots});
    picked.replaceChildren("已选 ", rootCount, replies ? " 条评论" : " / " + visible.length + " 条");
    if (replies) picked.append(Object.assign(document.createElement("span"), {className: "reply-count", textContent: replies + " 条回复"}));
    const empty = roots + replies === 0;
    byId("record-cite").disabled = byId("copy").disabled = byId("export").disabled = empty;
    picked.closest("footer").classList.toggle("without-selection", empty);
  }

  function selectionBox(id, name, checked) {
    const box = document.createElement("input");
    box.type = "checkbox";
    box.checked = checked;
    box.dataset.id = id;
    box.setAttribute("aria-label", name);
    const label = document.createElement("label");
    label.className = "check-hit";
    label.append(box);
    return label;
  }

  function replyText(reply) {
    return reply.text || "〔" + reply.kind + "〕";
  }

  function makeReplyItem(row, reply, texts) {
    const item = document.createElement("li");
    item.dataset.reply = reply.id;
    const body = document.createElement("div");
    if (reply.to) {
      const quote = document.createElement("small");
      quote.className = "reply-target";
      const target = texts.get(reply.to);
      quote.textContent = target ? "回复「" + target + "」" : "回复的楼内原文未收录";
      quote.title = quote.textContent;
      body.append(quote);
    }
    const text = document.createElement("span");
    text.className = "reply-text";
    text.textContent = replyText(reply);
    body.append(text);
    const likes = document.createElement("span");
    likes.className = "reply-likes";
    likes.textContent = reply.likes == null ? "" : reply.likes + " 赞";
    const label = selectionBox(reply.id, "选择第 " + row.rank + " 条评论的回复：" + replyText(reply), pickedReplies.get(row.id)?.has(reply.id) || false);
    const star = archive?.starFor(reply.id, true);
    if (star) likes.append(star);
    item.append(label, body, likes);
    return item;
  }

  function threadRow(row, open) {
    const detail = document.createElement("tr");
    detail.className = "reply-detail";
    const cell = detail.insertCell();
    cell.colSpan = 5;
    const drawer = document.createElement("div");
    drawer.className = "reply-drawer";
    drawer.id = "thread-" + row.id;
    drawer.dataset.open = String(open);
    drawer.inert = !open;
    const clip = document.createElement("div");
    clip.className = "reply-clip";
    const group = document.createElement("div");
    group.className = "thread-group";
    const bulk = document.createElement("label");
    bulk.className = "check-hit bulk-replies";
    const bulkBox = document.createElement("input");
    bulkBox.type = "checkbox";
    bulkBox.dataset.threadSelect = row.id;
    bulkBox.setAttribute("aria-label", "全选第 " + row.rank + " 条评论的回复");
    updateBulkBox(bulkBox, pickedReplies.get(row.id)?.size || 0, row.thread.length);
    bulk.append(bulkBox, "全选本条回复");
    const list = document.createElement("ul");
    list.className = "thread-list";
    list.setAttribute("aria-label", "第 " + row.rank + " 条评论的回复");
    const texts = new Map(row.thread.map(reply => [reply.id, replyText(reply)]));
    const more = document.createElement("button");
    more.type = "button";
    more.className = "btn quiet more-replies";
    function appendReplies() {
      const start = list.childElementCount;
      const batch = row.thread.slice(start, start + 80);
      const fragment = document.createDocumentFragment();
      for (const reply of batch) fragment.append(makeReplyItem(row, reply, texts));
      list.append(fragment);
      const remaining = row.thread.length - list.childElementCount;
      more.hidden = remaining === 0;
      more.textContent = "继续查看回复（剩 " + remaining + " 条）";
    }
    more.onclick = () => {
      const start = list.childElementCount;
      const position = scrollArea.scrollTop;
      appendReplies();
      if (document.documentElement.classList.contains("keyboard-mode")) {
        list.children[start]?.querySelector("input")?.focus();
      } else {
        scrollArea.scrollTop = position;
      }
    };
    appendReplies();
    group.append(bulk, list, more);
    clip.append(group);
    drawer.append(clip);
    cell.append(drawer);
    return detail;
  }

  function removeClosedThread(drawer) {
    if (!drawer.inert) return;
    const detail = drawer.closest(".reply-detail");
    detail.previousElementSibling.querySelector(".reply-toggle").removeAttribute("aria-controls");
    detail.remove();
  }

  const commentRows = byId("rows");
  commentRows.addEventListener("transitionend", (event) => {
    if (event.target.matches(".reply-drawer") && event.propertyName === "grid-template-rows") {
      removeClosedThread(event.target);
    }
  });
  function toggleThread(button) {
    const row = byComment.get(button.dataset.parent);
    const parent = button.closest("tr");
    const open = !expanded.has(row.id);
    let drawer = byId("thread-" + row.id);
    if (!drawer) {
      const detail = threadRow(row, false);
      parent.after(detail);
      drawer = detail.querySelector(".reply-drawer");
      drawer.getBoundingClientRect(); // Establish the collapsed height before starting the transition.
    }
    if (open) expanded.add(row.id);
    else expanded.delete(row.id);
    parent.classList.toggle("thread-open", open);
    button.setAttribute("aria-expanded", String(open));
    button.setAttribute("aria-controls", drawer.id);
    drawer.dataset.open = String(open);
    drawer.inert = !open;
    if (!open && drawer.getAnimations().length === 0) removeClosedThread(drawer);
  }

  function bindRowGestures(container, rowSelector, toggleSelector, onToggle) {
    function rowAt(target) {
      if (target.closest("button, label, input")) return null;
      return target.closest(rowSelector);
    }

    // Wait briefly on expandable rows so a normal double-click never flashes a selection.
    // Keep the first state for slower double-clicks recognized by the user's system.
    let firstClick;
    function finishSingleClick() {
      if (!firstClick?.timer) return;
      clearTimeout(firstClick.timer);
      firstClick.timer = null;
      firstClick.box.click();
    }
    function finishGesture() {
      finishSingleClick();
      firstClick = null;
    }
    document.addEventListener("pointerdown", event => {
      if (firstClick && rowAt(event.target) !== firstClick.row) finishGesture();
    }, true);
    document.addEventListener("keydown", finishGesture, true);

    container.addEventListener("mousedown", event => {
      if (event.button === 0 && event.detail === 2 && rowAt(event.target)?.querySelector(toggleSelector)) {
        event.preventDefault();
      }
    });
    container.addEventListener("click", event => {
      const button = event.target.closest(toggleSelector);
      if (button) {
        if (event.detail <= 1) onToggle(button);
        return;
      }
      const row = rowAt(event.target);
      if (!row || event.detail > 1 || !window.getSelection().isCollapsed) return;
      finishGesture();
      const box = row.querySelector("input");
      if (!row.querySelector(toggleSelector)) {
        box.click();
        return;
      }
      firstClick = {row, box, checked: box.checked, timer: setTimeout(finishSingleClick, 220)};
      if (event.pointerType === "touch" || event.detail === 0) finishSingleClick();
    });
    container.addEventListener("dblclick", event => {
      const row = rowAt(event.target);
      const toggle = row?.querySelector(toggleSelector);
      if (!toggle || !window.getSelection().isCollapsed) return;
      if (firstClick?.row === row) {
        clearTimeout(firstClick.timer);
        if (firstClick.box.checked !== firstClick.checked) firstClick.box.click();
        firstClick = null;
      }
      onToggle(toggle);
    });
    container.addEventListener("keydown", event => {
      if (event.key !== "Enter" || !event.target.matches("input[type=checkbox]")) return;
      const toggle = event.target.closest(rowSelector)?.querySelector(toggleSelector);
      if (toggle) {
        event.preventDefault();
        if (!event.repeat) onToggle(toggle);
      }
    });
    return finishGesture;
  }
  const finishGesture = bindRowGestures(commentRows, 'tr[data-comment], li[data-reply]', '.reply-toggle', toggleThread);

  function render() {
    finishGesture();
    const range = visibleLimit();
    const next = ranked.slice(0, range.count);
    const dateOrder = orderPicker.value === "oldest";
    const skipped = sample?.repliesRequested === false;
    const partial = sample?.repliesComplete === false && !skipped;
    const note = byId("range-note");
    note.parentElement.dataset.state = !sample || skipped ? "idle" : partial ? "partial" : "ready";
    note.textContent = !sample ? "等待读取" : skipped ? "本次未采回复" : partial ? "部分回复未读全" : range.note || "已读到末页";
    if (sample && byId("library").classList.contains("library-view") && !skipped) {
      note.textContent = recordReplySummary;
    }
    byId("empty").textContent = range.error || (!sample ? "粘贴作品链接后，点击「读取作品」。" : !ranked.length ? "这条作品暂无可见一级评论。" : "");
    byId("empty").hidden = !byId("empty").textContent;
    const top = byId("top");
    if (range.error) {
      top.setAttribute("aria-invalid", "true");
      top.setAttribute("aria-describedby", "empty");
    } else {
      top.removeAttribute("aria-invalid");
      top.removeAttribute("aria-describedby");
    }
    if (dateOrder && missingDates) note.textContent += " · " + missingDates + " 条时间未知，排在末尾";
    note.title = note.textContent;
    byId("position-head").textContent = dateOrder ? "序号" : "名次";
    byId("sort-head").setAttribute("aria-sort", dateOrder ? "none" : "descending");
    if (next.length === visible.length && next.every((row, index) => row === visible[index])) {
      refreshSelection();
      return;
    }
    visible = next;
    rendered = 0;
    commentRows.replaceChildren();
    scrollArea.scrollTop = 0;
    appendRows();
    refreshSelection();
  }

  function appendRows(count = 150) {
    const fragment = document.createDocumentFragment();
    const batch = visible.slice(rendered, rendered + count);
    const journal = byId("library").classList.contains("library-view");
    for (const row of batch) {
      const tr = document.createElement("tr");
      tr.dataset.comment = row.id;
      const hitArea = selectionBox(row.id, "选择第 " + row.rank + " 条评论", !excluded.has(row.id));
      tr.insertCell().append(hitArea);
      const rank = document.createElement("span");
      rank.className = orderPicker.value === "most" && row.rank <= 3 ? "rank lead" : "rank";
      rank.textContent = journal ? String(row.rank).padStart(2, "0") : row.rank;
      tr.insertCell().append(rank);
      const content = tr.insertCell();
      content.className = row.text ? "text" : "text image-comment";
      content.textContent = row.text || "〔" + (row.kind || "图片") + "评论〕";
      if (orderPicker.value === "oldest") {
        const when = document.createElement(hasDate(row) ? "time" : "span");
        if (hasDate(row)) when.dateTime = new Date(row.postedAt * 1000).toISOString();
        when.className = "comment-date";
        when.textContent = dateText(row);
        content.append(when);
      }
      const star = archive?.starFor(row.id);
      if (star) content.append(star);
      const likes = tr.insertCell();
      likes.className = "numeric";
      likes.textContent = journal ? row.likes + " 赞" : row.likes;
      const replies = tr.insertCell();
      replies.className = "reply";
      fragment.append(tr);
      if (row.thread.length) {
        content.title = "单击勾选，双击展开或收起回复";
        hitArea.firstElementChild.setAttribute("aria-keyshortcuts", "Enter");
        const toggle = document.createElement("button");
        toggle.type = "button";
        toggle.className = "btn quiet reply-toggle";
        toggle.dataset.parent = row.id;
        toggle.textContent = row.thread.length;
        if (row.replies != null && row.replies !== row.thread.length) {
          toggle.title = "已读 " + row.thread.length + " 条，平台标注 " + row.replies + " 条";
          toggle.textContent += "/" + row.replies;
        }
        if (journal) {
          toggle.textContent = row.thread.length + " 条回复";
          if (row.replies != null && row.replies !== row.thread.length) toggle.textContent += " · 平台标注 " + row.replies + " 条";
        }
        toggle.setAttribute("aria-label", "第 " + row.rank + " 条评论的 " + row.thread.length + " 条回复");
        toggle.setAttribute("aria-expanded", String(expanded.has(row.id)));
        replies.append(toggle);
        if (expanded.has(row.id)) {
          tr.classList.add("thread-open");
          toggle.setAttribute("aria-controls", "thread-" + row.id);
          fragment.append(threadRow(row, true));
        }
      } else {
        replies.classList.add("reply-zero");
        if (journal) {
          replies.textContent = sample.repliesRequested === false ? "本次未采回复" :
            row.replies ? "已读 0 条，平台标注 " + row.replies + " 条回复" : row.replies === null ? "回复数未知" : "";
        } else {
          replies.textContent = sample.repliesRequested === false ? "未采" : row.replies ? "0/" + row.replies : row.replies === null ? "—" : "0";
        }
      }
    }
    rendered += batch.length;
    commentRows.append(fragment);
  }
  scrollArea.addEventListener("scroll", () => {
    if (rendered < visible.length && scrollArea.scrollTop + scrollArea.clientHeight + 200 >= scrollArea.scrollHeight) {
      appendRows();
    }
  }, {passive: true});

  document.querySelectorAll("[data-mode]").forEach((radio) => {
    radio.addEventListener("change", () => {
      mode = radio.value;
      byId("top-options").inert = mode !== "top";
      render();
    });
  });
  byId("top").addEventListener("input", render);
  function updateOrder() {
    ranked = rank(sample?.rows || [], orderPicker.value);
    byComment = new Map(ranked.map(row => [row.id, row]));
  }
  orderPicker.addEventListener("change", () => {
    updateOrder();
    render();
  });
  function selectReplies(rows, checked) {
    for (const row of rows) {
      if (!row.thread.length) continue;
      if (checked) pickedReplies.set(row.id, new Set(row.thread.map(reply => reply.id)));
      else pickedReplies.delete(row.id);
      const drawer = byId("thread-" + row.id);
      if (drawer) {
        for (const box of drawer.querySelectorAll("li[data-reply] input")) box.checked = checked;
        updateBulkBox(drawer.querySelector("[data-thread-select]"), checked ? row.thread.length : 0, row.thread.length);
      }
    }
    refreshSelection();
  }
  byId("select-all-replies").addEventListener("change", event => selectReplies(visible, event.target.checked));
  byId("rows").addEventListener("change", (event) => {
    const box = event.target;
    if (box.dataset.threadSelect) {
      selectReplies([byComment.get(box.dataset.threadSelect)], box.checked);
      return;
    }
    const drawer = box.closest(".reply-drawer");
    if (drawer) {
      const parentId = drawer.closest("tr").previousElementSibling.dataset.comment;
      const ids = pickedReplies.get(parentId) || new Set();
      if (box.checked) ids.add(box.dataset.id);
      else ids.delete(box.dataset.id);
      if (ids.size) pickedReplies.set(parentId, ids);
      else pickedReplies.delete(parentId);
      updateBulkBox(drawer.querySelector("[data-thread-select]"), ids.size, byComment.get(parentId).thread.length);
    } else if (box.checked) excluded.delete(box.dataset.id);
    else excluded.add(box.dataset.id);
    refreshSelection();
  });
  byId("select-all").addEventListener("change", (event) => {
    const checked = event.target.checked;
    for (const row of visible) {
      if (checked) excluded.delete(row.id);
      else excluded.add(row.id);
    }
    for (const box of commentRows.querySelectorAll("tr[data-comment] input")) box.checked = checked;
    refreshSelection();
  });

  function readStatus(text) {
    const status = byId("link-status");
    status.textContent = text;
    status.title = text;
  }
  function syncAccount() {
    const button = byId("account-login");
    if (!account) return;
    renderCollectionLogin(byId("account-status"), button, {...account, pending: loginPending, reading});
    if (!reading) {
      const read = document.querySelector(".read");
      read.disabled = !host || loginPending || Boolean(account.readBlockReason);
      read.title = account.readBlockReason || "";
    }
  }

  byId("account-login").addEventListener("click", async () => {
    if (!host || !account || loginPending || reading) return;
    loginPending = true;
    syncAccount();
    try { await host.call("login", {cancel: account.loginActive}); }
    catch (error) { readStatus(error.message); }
    finally { loginPending = false; syncAccount(); }
  });

  async function readWork(event) {
    event.preventDefault();
    if (!host) return;
    const button = event.currentTarget.querySelector(".read");
    const input = byId("work-url");
    if (reading) {
      button.disabled = true;
      try { await host.call(rootsReady ? "finishReplies" : "cancel"); }
      catch (error) { button.disabled = false; readStatus(error.message); }
      return;
    }
    if (loginPending || account?.readBlockReason) { readStatus(account?.readBlockReason || "正在打开登录"); return; }
    if (!byId("retry-archive").hidden) {
      if (byId("retry-archive").disabled) return;
      const confirmation = byId("unsaved-dialog");
      confirmation.returnValue = "";
      confirmation.showModal();
      await new Promise(resolve => confirmation.addEventListener("close", resolve, {once:true}));
      if (confirmation.returnValue !== "continue") return;
    }
    reading = true;
    syncAccount();
    rootsReady = false;
    input.readOnly = true;
    document.querySelector(".results").inert = true;
    byId("details-button").disabled = true;
    button.textContent = "取消读取";
    readStatus("正在读取作品");
    try {
      const result = await host.call("read", {text: input.value});
      if (result.archiveFailed) {
        applySnapshot(result);
        byId("retry-archive").hidden = false;
        byId("collection-tasks").hidden = true;
        document.querySelector(".results").hidden = document.querySelector(".source-band").hidden = false;
        readStatus("尚未保存到评论库，可重试或导出。");
      } else {
        captureSaved(result);
      }
    } catch (error) {
      readStatus(error.message + (sample ? "。下方保留未保存的结果。" : ""));
    } finally {
      reading = false;
      input.readOnly = false;
      document.querySelector(".results").inert = false;
      byId("details-button").disabled = !sample;
      button.disabled = false;
      button.textContent = "读取作品";
      syncAccount();
    }
  }
  byId("work-url").addEventListener("input", () => {
    document.querySelector(".read").textContent = demo ? "查看示例" : "读取作品";
    readStatus("");
    byId("work-url").removeAttribute("aria-invalid");
  });

  const details = byId("details");
  for (const id of ["details-button", "record-details"]) {
    byId(id).addEventListener("click", () => details.showModal());
  }
  details.querySelector(".close").addEventListener("click", () => details.close());
  details.addEventListener("click", (event) => {
    if (event.target !== details) return;
    const rect = details.getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) details.close();
  });
  function showFacts() {
    byId("detail-title").textContent = sample.title || "";
    byId("facts").replaceChildren();
    const time = sample.captured.slice(0, 16).replace("T", " ");
    const publication = workPublication(sample);
    const repliesTime = Date.parse(sample.repliesCaptured);
    const separateReplyCheck = Number.isFinite(repliesTime) && repliesTime !== Date.parse(sample.captured);
    const declared = sample.rows.reduce((total, row) => total + (row.replies ?? 0), 0);
    const unknown = sample.rows.some(row => row.replies == null);
    const facts = [
      ["作品发布时间", publication ? commentClock.format(publication) + " 北京时间" : "未记录"],
      ["采集时间", time + " 北京时间"],
      ["已读页数", sample.pageCount + " 页"],
      ["平台标注的评论总数", sample.websiteTotal == null ? "未标注" : sample.websiteTotal + " 条"],
      ["参与排名的一级评论", ranked.length + " 条"],
      ["平台标注的楼内回复", unknown && !declared ? "未标全" : (unknown ? "至少 " : "") + declared + " 条"],
      ["已收录的楼中楼回复", sample.replyTotal + " 条"],
      ...(separateReplyCheck ? [["回复另行核对时间", commentClock.format(repliesTime) + " 北京时间"]] : []),
      ...(sample.repliesRequested === false ? [["回复读取情况", "本次未采回复"]] :
        sample.repliesComplete === false ? [["回复读取情况", "部分回复未能核齐，仅展示已读内容"]] : []),
      ["同赞时的顺序", "评论编号从小到大"],
    ];
    for (const [label, value] of facts) {
      byId("facts").append(Object.assign(document.createElement("dt"), {textContent: label}),
        Object.assign(document.createElement("dd"), {textContent: value}));
    }
  }

  function selectedGroups(includeRemaining = false) {
    const groups = [];
    for (const row of visible) {
      const parentSelected = !excluded.has(row.id);
      const ids = pickedReplies.get(row.id);
      if (!parentSelected && !ids) continue;
      let replies = [];
      if (parentSelected && includeRemaining) replies = row.thread;
      else if (ids) replies = row.thread.filter(reply => ids.has(reply.id));
      groups.push({row, parentSelected, replies});
    }
    return groups;
  }
  function selectedQuotes() {
    return selectedGroups().flatMap(({row, parentSelected, replies}) => [
      ...(parentSelected ? [{cid:row.id}] : []), ...replies.map(reply => ({cid:reply.id,parent:row.id}))
    ]);
  }
  function selectionText(roots, replies) {
    return [roots && roots + " 条一级评论", replies && replies + " 条回复"].filter(Boolean).join("、");
  }
  function toast(text) {
    clearTimeout(toastTimer);
    byId("toast").textContent = text;
    byId("toast").hidden = false;
    toastTimer = setTimeout(() => { byId("toast").hidden = true; }, 3000);
  }
  async function copyText(text) {
    if (host) return host.call("copy", {text});
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      const active = document.activeElement;
      const field = document.createElement("textarea");
      field.value = text;
      field.style.cssText = "position:fixed;left:-10000px;top:0";
      document.body.append(field);
      field.select();
      let copied = false;
      try { copied = document.execCommand("copy"); }
      finally { field.remove(); active?.focus(); }
      if (!copied) throw new Error("clipboard");
    }
  }
  byId("copy").addEventListener("click", async () => {
    const parts = [];
    const {roots, replies} = selectionCounts();
    for (const group of selectedGroups()) {
      const {row, parentSelected} = group;
      const position = orderPicker.selectedOptions[0].text + " · 第 " + row.rank + " 条";
      if (parentSelected) parts.push(position + (orderPicker.value === "oldest" ? " · " + dateText(row) : "") +
        " · " + row.likes + " 赞 · " +
        (row.replies == null ? "回复数未标注" : row.replies + " 回复") +
        "\n" + (row.text || "〔" + (row.kind || "图片") + "评论〕"));
      for (const reply of group.replies) {
        const likes = reply.likes == null ? "" : " · " + reply.likes + " 赞";
        parts.push(position + "的回复" + likes + "\n" + replyText(reply));
      }
    }
    try { await copyText(parts.join("\n\n")); toast("已复制 " + selectionText(roots, replies)); }
    catch (error) { toast(host ? error.message : "浏览器未允许复制，可用「导出 CSV」保存。"); }
  });
  function csvField(value) {
    let text = String(value ?? "");
    if (/^\s*[=+@-]|^[\t\r\n]/.test(text)) text = "'" + text;
    return '"' + text.replace(/"/g, '""') + '"';
  }
  const exportDialog = byId("export-dialog");
  const includeReplies = byId("include-replies");
  byId("export").addEventListener("click", () => {
    const {roots, replies, remaining, declared, parentRead, unknown} = selectionCounts();
    byId("export-summary").textContent = "已勾选 " + selectionText(roots, replies);
    if (roots && sample.repliesComplete === false && sample.repliesRequested !== false) {
      byId("export-summary").textContent += "。所选评论" + (unknown && !declared ? "的回复数未标全" :
        "的平台标注回复" + (unknown ? "至少 " : " ") + declared + " 条") + "，实收 " + parentRead + " 条。";
    }
    let label = "所选评论没有回复";
    if (remaining) label = "同时导出已读的 " + remaining + " 条回复";
    else if (sample.repliesRequested === false) label = "本次未采回复";
    else if (declared) label = "平台标注" + (unknown ? "至少 " : " ") + declared + " 条回复，本次读到 0 条";
    else if (unknown) label = "回复数量未标注，本次读到 0 条";
    byId("include-label").textContent = label;
    includeReplies.closest("label").hidden = remaining === 0 && replies > 0;
    includeReplies.disabled = !remaining;
    includeReplies.checked = false;
    exportDialog.showModal();
  });
  byId("confirm-export").addEventListener("click", async () => {
    const {roots, replies} = selectionCounts();
    const mixed = includeReplies.checked || replies > 0;
    const rows = [mixed
      ? ["一级评论名次", "层级", "正文", "点赞数", "类型", "平台标注回复数", "一级评论编号", "本条编号", "直接回复的楼内编号"]
      : ["名次", "点赞数", "一级评论内容", "类型", "平台标注回复数"]];
    const dateOrder = orderPicker.value === "oldest";
    if (dateOrder) rows[0][0] = orderPicker.selectedOptions[0].text + "序号";
    if (dateOrder) rows[0].push("一级评论发表时间（北京时间）");
    let replyCount = 0;
    for (const group of selectedGroups(includeReplies.checked)) {
      const {row, parentSelected} = group;
      const kind = row.kind || (row.text ? "文字" : "图片");
      const dates = dateOrder ? [dateText(row)] : [];
      if (!mixed) {
        rows.push([row.rank, row.likes, row.text, kind, row.replies, ...dates]);
        continue;
      }
      const parent = "'" + row.id;
      if (parentSelected) rows.push([row.rank, "一级评论", row.text, row.likes, kind, row.replies, parent, parent, "", ...dates]);
      for (const reply of group.replies) {
        rows.push([row.rank, "楼中楼回复", reply.text, reply.likes ?? "", reply.kind, "", parent,
          "'" + reply.id, reply.to ? "'" + reply.to : "", ...dates]);
        replyCount++;
      }
    }
    if (host) {
      rows[0].push("作品编号", "采集时间", "一级评论读取情况", "回复读取情况");
      for (let i = 1; i < rows.length; i++) {
        rows[i].push("'" + sample.id, sample.captured, "已读到末页",
          sample.repliesRequested === false ? "未采回复" : sample.repliesComplete ? "已核齐" : "部分未核齐");
      }
    }
    const csv = "\uFEFF" + rows.map(line => line.map(csvField).join(",")).join("\r\n") + "\r\n";
    const name = "抖音评论_" + sample.id + "_" + (roots ? roots + "条" : "") + (roots && replyCount ? "_" : "") +
      (replyCount ? replyCount + "条回复" : "") + ".csv";
    if (host) {
      const button = byId("confirm-export");
      button.disabled = true;
      try {
        if (!await host.call("save", {text: csv, name})) return;
      } catch (error) {
        toast(error.message);
        return;
      } finally {
        button.disabled = false;
      }
    } else {
      const url = URL.createObjectURL(new Blob([csv], {type: "text/csv;charset=utf-8"}));
      const link = Object.assign(document.createElement("a"), {href: url, download: name});
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 30000);
    }
    exportDialog.close();
    toast(host ? "已导出 " + selectionText(roots, replyCount) : "已发起 CSV 下载");
  });

  function applySnapshot(result, resetSelection = false) {
    finishGesture();
    const sameWork = !resetSelection && Boolean(result && result.id === sample?.id);
    const position = scrollArea.scrollTop;
    const previousRendered = rendered;
    sample = result;
    const inLibrary = byId("library").classList.contains("library-view");
    byId("range-label").textContent = inLibrary ? "查看范围" : "提取范围";
    if (result && inLibrary) {
      const declared = result.rows.reduce((sum,row) => sum + (row.replies ?? 0), 0);
      const unknown = result.rows.some(row => row.replies == null);
      const read = "已读 " + result.replyTotal + " 条回复";
      recordReplySummary = result.repliesComplete !== false ? read : read + (unknown ?
        "，平台总数未标全" : "，平台标注 " + declared + " 条" + (declared === result.replyTotal ? "（仍待核齐）" : ""));
    }
    const rows = result?.rows || [];
    missingDates = rows.reduce((count, row) => count + Number(!hasDate(row)), 0);
    LuluSelect.close({immediate: true});
    oldestOption.disabled = missingDates === rows.length;
    oldestOption.dataset.description = rows.length && oldestOption.disabled ? "本次未记录发表时间" : "";
    orderPicker.disabled = !rows.length;
    if (!sameWork || oldestOption.disabled) orderPicker.value = "most";
    LuluSelect.syncAll();
    updateOrder();
    if (sameWork) {
      for (const [id, selected] of pickedReplies) {
        const current = new Set(byComment.get(id)?.thread.map(reply => reply.id));
        for (const reply of selected) if (!current.has(reply)) selected.delete(reply);
        if (!selected.size) pickedReplies.delete(id);
      }
      for (const id of excluded) if (!byComment.has(id)) excluded.delete(id);
      for (const id of expanded) if (!byComment.get(id)?.thread.length) expanded.delete(id);
    } else {
      pickedReplies.clear();
      expanded.clear();
      excluded.clear();
      if (inLibrary) {
        for (const row of ranked) excluded.add(row.id);
      }
      document.querySelector('[data-mode="all"]').checked = true;
      mode = "all";
      byId("top-options").inert = true;
    }
    byId("work-title").textContent = result?.title || "等待读取作品";
    byId("work-title").title = result?.title || "";
    byId("details-button").disabled = !result;
    byId("total").textContent = ranked.length;
    if (result) {
      byId("work-url").value = result.shortUrl;
      showFacts();
    }
    render();
    if (sameWork) {
      if (previousRendered > rendered) appendRows(previousRendered - rendered);
      scrollArea.scrollTop = position;
    }
  }
  function captureSaved(result) {
    byId("retry-archive").hidden = true;
    byId("work-url").value = result.shortUrl;
    document.querySelector(".results").hidden = document.querySelector(".source-band").hidden = true;
    byId("collection-tasks").hidden = false;
    if (sample) applySnapshot(null);
    readStatus(result.replyNotice || "");
    toast("已保存到评论库");
    recentTasks.load();
  }
  byId("retry-archive").onclick = async event => {
    const button = event.currentTarget;
    button.disabled = true;
    try {
      await host.call("retryArchive");
      captureSaved(sample);
    } catch (error) { readStatus(error.message); }
    finally { button.disabled = false; }
  };
  if (location.hash !== "#library" || demo) {
    byId("library").classList.add("collection-home");
    byId("collection-tasks").hidden = false;
  }
  if (demo) {
    const result = JSON.parse(demo.textContent);
    archive = bindPreviewLibrary(result, applySnapshot, {copyText, csvField, toast, bindRowGestures, selectedQuotes, rank});
  } else {
    applySnapshot(null);
    const button = document.querySelector(".read");
    button.disabled = true;
    byId("load-form").addEventListener("submit", readWork);
    archive = location.hash === "#library" ?
      setupCommentLibrary((name, args) => host.call(name, args), applySnapshot, {copyText, csvField, toast, bindRowGestures, selectedQuotes}) : null;
    connectWorkspace((event, value) => {
      if (event === "motion") document.documentElement.classList.toggle("reduce-motion", value);
      if (event === "libraryChanged") archive?.refresh();
      if (event === "commentRecordsRemoved") archive?.forgetDeleted(value);
      if (event === "prepareCommentRecord" && archive) {
        const {token, ...item} = value;
        archive.enter(item, {prepare:true}).then(() => host.call("recordPrepared", {token})).catch(error => toast(error.message));
      }
      if (event === "cancelCommentRecord") archive?.enter();
      if (event === "commentRecordShown" && archive) {
        archive.reveal().then(() => host.call("recordRevealed", {token:value})).catch(error => toast(error.message));
      }
      if (event === "recentRecordsChanged") {
        if (value.length) recentTasks?.forgetDeleted(value);
        else recentTasks?.load({reset:true});
      }
      if (event === "collectionShown") recentTasks?.load({sync:true,resume:true});
      if (event === "account") {
        account = value;
        syncAccount();
      }
      if (event === "accountFeedback") readStatus(value);
      if (!reading) return;
      if (event === "archiving") {
        button.disabled = true;
        button.textContent = "保存中…";
        readStatus("正在保存到评论库");
      }
      if (event === "progress") readStatus(value);
      if (event === "rootsReady") {
        rootsReady = true;
        button.textContent = "结束并保存";
      }
    }).then(channel => {
      host = channel;
      host.ready();
      if (archive) archive.enter();
      else {
        recentTasks = bindRecentCommentTasks((name, args) => host.call(name, args), toast);
        syncAccount();
        recentTasks.load({sync:true});
      }
    });
  }
})();
