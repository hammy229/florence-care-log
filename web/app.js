/* florence web client: thread, outbox, tapbacks, log drawer, demo tools. */
(function () {
  "use strict";

  var TZ = "America/Chicago";
  var POLL_MS = 1000;
  var TYPING_THROTTLE_MS = 1500;
  var GAP_MS = 15 * 60 * 1000; // new timestamp header after 15 min of quiet
  var OUTBOX_KEY = "florence.outbox.v1";
  var SIZE_KEY = "florence.textsize.v1";
  var SIZES = [87.5, 100, 112.5, 125, 150, 175, 200];

  var REACTIONS = [
    { key: "love", emoji: "❤️", label: "Love" },
    { key: "like", emoji: "👍", label: "Like" },
    { key: "dislike", emoji: "👎", label: "Dislike" },
    { key: "laugh", emoji: "😂", label: "Laugh" },
    { key: "emphasize", emoji: "‼️", label: "Emphasize" },
    { key: "question", emoji: "❓", label: "Question" }
  ];
  var REACTION_BY_KEY = {};
  REACTIONS.forEach(function (r) { REACTION_BY_KEY[r.key] = r; });

  // ---------- state ----------
  var state = {
    messages: [],        // server messages, sorted by id
    byId: {},            // id -> message
    lastId: 0,
    outbox: loadOutbox(),// unsent Dana messages (persisted)
    confirmed: [],       // sent, waiting to appear in the thread poll
    typing: false,
    loaded: false,
    online: true,
    pendingPhoto: null,  // data url staged in the composer
    epoch: 0             // bumps on reset so in-flight polls are ignored
  };

  var $ = function (id) { return document.getElementById(id); };
  var threadEl = $("thread");
  var wrapEl = $("thread-wrap");
  var typingEl = $("typing");
  var inputEl = $("composer-input");
  var announcer = $("announcer");
  var tapbackEl = $("tapback");

  // ---------- helpers ----------
  function uuid() {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, function (c) {
      var r = (Math.random() * 16) | 0;
      return (c === "x" ? r : (r & 0x3) | 0x8).toString(16);
    });
  }

  function el(tag, attrs, children) {
    var node = document.createElement(tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (k) {
        var v = attrs[k];
        if (v === null || v === undefined || v === false) return;
        if (k === "class") node.className = v;
        else if (k === "text") node.textContent = v;
        else if (k.slice(0, 2) === "on") node.addEventListener(k.slice(2), v);
        else node.setAttribute(k, v === true ? "" : v);
      });
    }
    (children || []).forEach(function (c) {
      if (c === null || c === undefined) return;
      node.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
    });
    return node;
  }

  function api(method, path, body) {
    var opts = { method: method, headers: {} };
    if (path.indexOf("/api/admin/") === 0) opts.headers["X-Florence-Demo"] = "1"; // CSRF guard on demo endpoints
    if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    return fetch(path, opts).then(function (res) {
      if (!res.ok) {
        var err = new Error("HTTP " + res.status);
        err.status = res.status;
        throw err;
      }
      var ct = res.headers.get("content-type") || "";
      return ct.indexOf("json") >= 0 ? res.json() : res.text();
    });
  }

  function loadOutbox() {
    try {
      var raw = localStorage.getItem(OUTBOX_KEY);
      var arr = raw ? JSON.parse(raw) : [];
      return Array.isArray(arr) ? arr.map(function (m) { m.nextAt = 0; m.inflight = false; return m; }) : [];
    } catch (e) { return []; }
  }

  function saveOutbox() {
    var slim = state.outbox.map(function (m) {
      return { client_msg_id: m.client_msg_id, kind: m.kind, body: m.body, image_b64: m.image_b64,
               created_at: m.created_at, attempts: m.attempts, failed: m.failed, fatal: m.fatal };
    });
    try { localStorage.setItem(OUTBOX_KEY, JSON.stringify(slim)); }
    catch (e) {
      // Storage full (large photos): keep text-only copies so at least words survive a reload.
      try {
        localStorage.setItem(OUTBOX_KEY, JSON.stringify(slim.filter(function (m) { return m.kind !== "photo"; })));
      } catch (e2) { /* nothing more to do */ }
    }
  }

  function parseTime(iso) {
    var d = iso ? new Date(iso) : new Date();
    return isNaN(d.getTime()) ? new Date() : d;
  }

  var dayKeyFmt = new Intl.DateTimeFormat("en-CA", { timeZone: TZ, year: "numeric", month: "2-digit", day: "2-digit" });
  var timeFmt = new Intl.DateTimeFormat("en-US", { timeZone: TZ, hour: "numeric", minute: "2-digit" });
  var dayFmt = new Intl.DateTimeFormat("en-US", { timeZone: TZ, weekday: "short", month: "short", day: "numeric" });
  var longDayFmt = new Intl.DateTimeFormat("en-US", { timeZone: TZ, weekday: "long", month: "long", day: "numeric" });

  function dayKey(d) { return dayKeyFmt.format(d); }

  function dayLabel(d, long) {
    var today = dayKey(new Date());
    var y = new Date(Date.now() - 86400000);
    var k = dayKey(d);
    if (k === today) return "Today";
    if (k === dayKey(y)) return "Yesterday";
    return (long ? longDayFmt : dayFmt).format(d);
  }

  function stampText(d) { return dayLabel(d) + " " + timeFmt.format(d); }

  function isNearBottom() {
    return wrapEl.scrollHeight - wrapEl.scrollTop - wrapEl.clientHeight < 120;
  }
  function scrollToBottom() { wrapEl.scrollTop = wrapEl.scrollHeight; }

  function announce(text) {
    var p = document.createElement("p");
    p.textContent = text;
    announcer.appendChild(p);
    while (announcer.childNodes.length > 5) announcer.removeChild(announcer.firstChild);
  }

  function setConn(text) { $("conn-note").textContent = text || ""; }

  // ---------- text size ----------
  function getSizeIndex() {
    var i = parseInt(localStorage.getItem(SIZE_KEY), 10);
    return isNaN(i) ? 1 : Math.max(0, Math.min(SIZES.length - 1, i));
  }
  function applySize(i) {
    document.documentElement.style.fontSize = SIZES[i] + "%";
    try { localStorage.setItem(SIZE_KEY, String(i)); } catch (e) { /* ignore */ }
    $("text-smaller").disabled = i === 0;
    $("text-bigger").disabled = i === SIZES.length - 1;
  }
  $("text-smaller").addEventListener("click", function () { applySize(Math.max(0, getSizeIndex() - 1)); });
  $("text-bigger").addEventListener("click", function () { applySize(Math.min(SIZES.length - 1, getSizeIndex() + 1)); });
  applySize(getSizeIndex());

  // ---------- thread model ----------
  function addServerMessages(list, announceNew) {
    var added = false;
    (list || []).forEach(function (m) {
      if (!m || typeof m.id !== "number") return;
      if (state.byId[m.id]) {
        // refresh status / reactions if the server sent an update
        Object.assign(state.byId[m.id], m);
        added = true;
        return;
      }
      m.meta = m.meta || {};
      m.reactions = m.reactions || [];
      state.byId[m.id] = m;
      state.messages.push(m);
      added = true;
      if (m.id > state.lastId) state.lastId = m.id;
      if (announceNew && m.direction === "out") {
        var t = m.kind === "photo" ? "florence sent a photo" : "florence: " + (m.body || "");
        if (m.meta.link) t += ". Link: Sam's one-pager.";
        if (m.meta.quick_replies && m.meta.quick_replies.length) t += " Quick replies: " + m.meta.quick_replies.join(", ") + ".";
        announce(t);
      }
    });
    if (added) {
      state.messages.sort(function (a, b) { return a.id - b.id; });
      // drop local echoes the server now has
      state.confirmed = state.confirmed.filter(function (c) { return !state.byId[c.message_id]; });
    }
    return added;
  }

  function isMine(m) { return m.direction === "in"; }

  // Combined list for rendering: server messages, then sent-but-not-yet-polled, then outbox.
  function renderList() {
    var list = state.messages.map(function (m) {
      return { key: "s" + m.id, server: m, mine: isMine(m), kind: m.kind, body: m.body,
               created_at: m.created_at, meta: m.meta || {}, reactions: m.reactions || [],
               status: m.status === "failed" ? "failed" : "delivered" };
    });
    state.confirmed.forEach(function (c) {
      list.push({ key: "c" + c.client_msg_id, mine: true, kind: c.kind, body: c.body, image: c.image_b64,
                  created_at: c.created_at, meta: {}, reactions: [], status: "delivered" });
    });
    state.outbox.forEach(function (o) {
      list.push({ key: "o" + o.client_msg_id, outbox: o, mine: true, kind: o.kind, body: o.body, image: o.image_b64,
                  created_at: o.created_at, meta: {}, reactions: [], status: o.failed ? "failed" : "sending" });
    });
    return list;
  }

  // ---------- rendering ----------
  var renderQueued = false;
  var renderedKeys = {};
  function scheduleRender(forceBottom) {
    if (forceBottom) scheduleRender.forceBottom = true;
    if (renderQueued) return;
    renderQueued = true;
    requestAnimationFrame(function () {
      renderQueued = false;
      var stick = scheduleRender.forceBottom || isNearBottom();
      scheduleRender.forceBottom = false;
      render();
      if (stick) scrollToBottom();
    });
  }

  function render() {
    var active = document.activeElement;
    var focusKey = active && active.getAttribute ? active.getAttribute("data-fkey") : null;

    var list = renderList();
    var frag = document.createDocumentFragment();

    if (!list.length) {
      frag.appendChild(el("div", { class: "empty-state" }, [
        el("strong", { text: state.loaded ? "Hi, I'm florence." : "Loading…" }),
        state.loaded ? el("span", { text: "Your private care coordinator, right in your pocket. Text me what happened with Sam (a seizure, a bad night, a missed dose) and I'll keep the log for you." }) : null
      ]));
    }

    var lastMineIdx = -1;
    for (var i = list.length - 1; i >= 0; i--) { if (list[i].mine) { lastMineIdx = i; break; } }
    var lastIdx = list.length - 1;

    // First pass: where do timestamp headers go, and where does each run of same-sender bubbles start/end?
    var stampAt = [], runStart = [];
    var pt = null, pm = null;
    list.forEach(function (item, idx) {
      var t = parseTime(item.created_at);
      stampAt[idx] = !pt || t - pt > GAP_MS || dayKey(t) !== dayKey(pt);
      if (stampAt[idx]) pm = null;
      pt = t;
      runStart[idx] = item.kind === "system" || pm === null || pm !== item.mine;
      pm = item.kind === "system" ? null : item.mine;
    });

    var prevTime = null, prevMine = null;
    var seen = {};
    list.forEach(function (item, idx) {
      var t = parseTime(item.created_at);
      if (stampAt[idx]) {
        frag.appendChild(el("div", { class: "stamp" }, [el("b", { text: dayLabel(t) }), " " + timeFmt.format(t)]));
        prevMine = null;
      }
      prevTime = t;
      seen[item.key] = true;

      if (item.kind === "system") {
        frag.appendChild(el("div", { class: "system-msg", text: item.body || "" }));
        prevMine = null;
        return;
      }

      var node = renderMessage(item, {
        isNew: state.loaded && !renderedKeys[item.key],
        gap: prevMine !== null && prevMine !== item.mine,
        showStatus: idx === lastMineIdx,
        showQuick: idx === lastIdx && !item.mine,
        first: runStart[idx],
        last: idx === lastIdx || runStart[idx + 1] || list[idx + 1].kind === "system"
      });
      frag.appendChild(node);
      prevMine = item.mine;
    });

    threadEl.replaceChildren(frag);
    renderedKeys = seen;

    typingEl.hidden = !state.typing;

    if (focusKey) {
      var again = threadEl.querySelector('[data-fkey="' + focusKey + '"]');
      if (again) again.focus({ preventScroll: true });
    }
  }

  function renderMessage(item, opts) {
    var m = item.server;
    var cls = "msg " + (item.mine ? "me" : "them");
    if (opts.gap) cls += " gap";
    if (opts.isNew) cls += " new";
    if (item.reactions.length) cls += " has-reactions";
    if (opts.first) cls += " grp-first";
    if (opts.last) cls += " grp-last";

    var bubbleCls = "bubble " + (item.mine ? "from-me" : "from-florence");
    if (item.status === "sending") bubbleCls += " pending";
    if (item.status === "failed") bubbleCls += " failed";

    var imgSrc = item.image || (item.meta && item.meta.image_url) || null;
    var hasText = item.body && String(item.body).trim().length > 0;
    if (imgSrc && !hasText) bubbleCls += " photo-only";
    if (opts.last) bubbleCls += " tail";
    var receipt = !item.mine && hasText && !imgSrc ? parseReceipt(String(item.body)) : null;
    if (receipt) bubbleCls += " receipt";

    var t = parseTime(item.created_at);
    var bubbleChildren = [
      el("span", { class: "sr-only", text: (item.mine ? "You, " : "florence, ") + timeFmt.format(t) + ": " })
    ];
    if (imgSrc) {
      bubbleChildren.push(el("img", { class: "msg-img", src: imgSrc, loading: "lazy",
        alt: item.mine ? "Photo you sent" : "Photo from florence" }));
    } else if (item.kind === "photo") {
      bubbleChildren.push(el("span", { class: "msg-text", text: "(photo)" }));
    }
    if (receipt) bubbleChildren.push(renderReceipt(receipt));
    else if (hasText) bubbleChildren.push(el("span", { class: "msg-text", text: item.body }));

    if (item.reactions.length) {
      var uniq = [];
      item.reactions.forEach(function (r) { if (REACTION_BY_KEY[r] && uniq.indexOf(r) < 0) uniq.push(r); });
      if (uniq.length) {
        bubbleChildren.push(el("span", { class: "reactions", "aria-label": "Your reactions: " + uniq.map(function (r) { return REACTION_BY_KEY[r].label; }).join(", ") },
          uniq.map(function (r) { return el("span", { "aria-hidden": "true", text: REACTION_BY_KEY[r].emoji }); })));
      }
    }

    var bubble = el("div", { class: bubbleCls }, bubbleChildren);
    var line = el("div", { class: "bubble-line" }, [bubble]);

    // tapbacks only on florence's messages that the server knows about
    if (!item.mine && m) {
      bubble.setAttribute("data-msg-id", String(m.id));
      attachLongPress(bubble, m);
      line.appendChild(el("button", {
        type: "button", class: "react-btn", "data-fkey": "react-" + m.id,
        "aria-label": "React to this message", "aria-haspopup": "true",
        onclick: function (e) { openTapback(m, e.currentTarget); }
      }, [svgSmile()]));
    }

    var children = [line];

    if (!item.mine && item.meta && item.meta.link) {
      children.push(el("a", { class: "link-card", href: item.meta.link, target: "_blank", rel: "noopener" }, [
        el("span", { class: "link-thumb", "aria-hidden": "true" }, [el("i"), el("i"), el("i"), el("i"), el("i"), el("i")]),
        el("span", { class: "link-copy" }, [
          el("span", { class: "link-title", text: "Sam's one-pager" }),
          el("span", { class: "link-sub", text: "Ready to print" })
        ]),
        el("span", { class: "link-arrow", "aria-hidden": "true" }, [svgArrow()]),
        el("span", { class: "sr-only", text: " (opens in a new tab)" })
      ]));
    }

    if (opts.showQuick && item.meta && Array.isArray(item.meta.quick_replies) && item.meta.quick_replies.length) {
      children.push(el("div", { class: "quick-replies", role: "group", "aria-label": "Quick replies" },
        item.meta.quick_replies.map(function (q, qi) {
          return el("button", { type: "button", class: "quick-reply", "data-fkey": "qr-" + item.key + "-" + qi,
            onclick: function () { queueMessage("text", String(q), null); } }, [String(q)]);
        })));
    }

    if (opts.showStatus) {
      if (item.status === "failed") {
        children.push(el("button", { type: "button", class: "status-line failed", "data-fkey": "retry",
          onclick: function () { retryNow(item.outbox); } }, ["Not delivered. Tap to retry."]));
      } else {
        children.push(el("div", { class: "status-line", text: item.status === "sending" ? "Sending…" : "Delivered" }));
      }
    }

    return el("div", { class: cls, "data-key": item.key }, children);
  }

  function svgIcon(path) {
    var ns = "http://www.w3.org/2000/svg";
    var s = document.createElementNS(ns, "svg");
    s.setAttribute("viewBox", "0 0 24 24");
    s.setAttribute("width", "20");
    s.setAttribute("height", "20");
    s.setAttribute("aria-hidden", "true");
    s.innerHTML = path;
    return s;
  }
  function svgSmile() {
    return svgIcon('<circle cx="12" cy="12" r="8.5" fill="none" stroke="currentColor" stroke-width="1.7"/>' +
      '<circle cx="9" cy="10.2" r="1.1" fill="currentColor"/><circle cx="15" cy="10.2" r="1.1" fill="currentColor"/>' +
      '<path d="M8.6 14.2c.9 1.3 2.1 2 3.4 2s2.5-.7 3.4-2" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/>');
  }
  function svgArrow() {
    return svgIcon('<path d="M5 12h13M13 6.5l5.5 5.5-5.5 5.5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>');
  }
  function svgCheck() {
    var s = svgIcon('<path d="M5 12.5l4.2 4.2L19 7" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>');
    s.setAttribute("width", "14"); s.setAttribute("height", "14");
    return s;
  }

  // "saved:\n• seizure, mon nov 23, at lunch, about 2 min\n\nif anything's wrong..." -> head, rows, rest.
  // Only the bullet glyph is dropped (the row itself is the bullet); every word florence sent stays on screen.
  function parseReceipt(body) {
    var lines = body.split("\n");
    var head = lines[0];
    if (!/^(saved|removed|put it back):$/.test(head.trim())) return null;
    var rows = [], i = 1;
    while (i < lines.length && /^\u2022 /.test(lines[i])) { rows.push(lines[i].slice(2)); i++; }
    if (!rows.length) return null;
    var rest = lines.slice(i).join("\n").replace(/^\n+/, "");
    return { head: head, rows: rows, rest: rest };
  }

  function chipFor(row) {
    var first = row.split(",")[0].trim().toLowerCase();
    if (first === "(photo attached)" || !first) return "";
    first = first.replace(/^\d+\s+/, "").replace(/(ure|all|ose|ote|ion|eep|ood|ood|tom)s$/, "$1");
    return first.length <= 14 ? first : first.split(" ")[0];
  }

  function renderReceipt(r) {
    return el("span", { class: "msg-text" }, [
      el("span", { class: "receipt-head" }, [svgCheck(), r.head]),
      el("span", { class: "receipt-rows" }, r.rows.map(function (row) {
        var chip = chipFor(row);
        return el("span", { class: "receipt-row" }, [
          chip ? el("span", { class: "chip", "aria-hidden": "true", text: chip }) : null,
          el("span", { class: "row-text", text: row })
        ]);
      })),
      r.rest ? el("span", { class: "receipt-note", text: r.rest }) : null
    ]);
  }

  function svgDoc() {
    return svgIcon('<path d="M7 3.5h7l4 4v13H7z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/>' +
      '<path d="M14 3.5v4h4M9.5 12h6M9.5 15.5h6" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>');
  }

  // ---------- tapbacks ----------
  var tapTarget = null;
  var tapOpener = null;

  function attachLongPress(node, m) {
    var timer = null, sx = 0, sy = 0;
    function clear() { if (timer) clearTimeout(timer); timer = null; node.classList.remove("pressing"); }
    node.addEventListener("pointerdown", function (e) {
      if (e.button !== undefined && e.button !== 0) return;
      sx = e.clientX; sy = e.clientY;
      node.classList.add("pressing");
      timer = setTimeout(function () {
        timer = null;
        node.classList.remove("pressing");
        if (navigator.vibrate) { try { navigator.vibrate(10); } catch (err) { /* ignore */ } }
        openTapback(m, node.parentNode.querySelector(".react-btn") || node, node);
      }, 450);
    });
    node.addEventListener("pointermove", function (e) {
      if (timer && (Math.abs(e.clientX - sx) > 10 || Math.abs(e.clientY - sy) > 10)) clear();
    });
    ["pointerup", "pointercancel", "pointerleave"].forEach(function (ev) { node.addEventListener(ev, clear); });
    node.addEventListener("contextmenu", function (e) { e.preventDefault(); openTapback(m, node.parentNode.querySelector(".react-btn") || node, node); });
  }

  function openTapback(m, opener, anchor) {
    tapTarget = m;
    tapOpener = opener;
    var mine = m.reactions || [];
    tapbackEl.replaceChildren.apply(tapbackEl, REACTIONS.map(function (r) {
      return el("button", { type: "button", "aria-label": r.label, title: r.label,
        "aria-pressed": mine.indexOf(r.key) >= 0 ? "true" : "false",
        onclick: function () { sendReaction(m, r.key); closeTapback(true); } }, [el("span", { "aria-hidden": "true", text: r.emoji })]);
    }));
    tapbackEl.hidden = false;
    var rect = (anchor || opener).getBoundingClientRect();
    var w = tapbackEl.offsetWidth, h = tapbackEl.offsetHeight;
    var left = Math.max(8, Math.min(window.innerWidth - w - 8, rect.left));
    var top = rect.top - h - 8;
    if (top < 8) top = rect.bottom + 8;
    tapbackEl.style.left = left + "px";
    tapbackEl.style.top = top + "px";
    tapbackEl.querySelector("button").focus();
  }

  function closeTapback(restoreFocus) {
    if (tapbackEl.hidden) return;
    tapbackEl.hidden = true;
    tapTarget = null;
    if (restoreFocus && tapOpener && document.contains(tapOpener)) tapOpener.focus();
    tapOpener = null;
  }

  tapbackEl.addEventListener("keydown", function (e) {
    var btns = Array.prototype.slice.call(tapbackEl.querySelectorAll("button"));
    var i = btns.indexOf(document.activeElement);
    if (e.key === "Escape") { e.preventDefault(); closeTapback(true); }
    else if (e.key === "ArrowRight") { e.preventDefault(); btns[(i + 1) % btns.length].focus(); }
    else if (e.key === "ArrowLeft") { e.preventDefault(); btns[(i - 1 + btns.length) % btns.length].focus(); }
    else if (e.key === "Tab") { closeTapback(false); }
  });
  document.addEventListener("pointerdown", function (e) {
    if (!tapbackEl.hidden && !tapbackEl.contains(e.target) && !(e.target.closest && e.target.closest(".react-btn"))) closeTapback(false);
  });
  wrapEl.addEventListener("scroll", function () { closeTapback(false); }, { passive: true });

  function sendReaction(m, key) {
    m.reactions = m.reactions || [];
    // one tapback per message, like iMessage: picking the same one again removes it locally
    m.reactions = m.reactions.indexOf(key) >= 0 ? [] : [key];
    scheduleRender();
    announce("Reacted " + REACTION_BY_KEY[key].label.toLowerCase());
    api("POST", "/api/reactions", { message_id: m.id, reaction: key }).catch(function () {
      setConn("Couldn't send that reaction. Try again in a moment.");
    });
  }

  // ---------- sending / outbox ----------
  function queueMessage(kind, body, imageB64) {
    var item = {
      client_msg_id: uuid(), kind: kind, body: body || "", image_b64: imageB64 || undefined,
      created_at: new Date().toISOString(), attempts: 0, failed: false, fatal: false, nextAt: 0, inflight: false
    };
    state.outbox.push(item);
    saveOutbox();
    scheduleRender(true);
    flushOutbox();
  }

  function retryNow(item) {
    if (!item) return;
    item.failed = false; item.fatal = false; item.nextAt = 0;
    saveOutbox();
    scheduleRender();
    flushOutbox();
  }

  var flushTimer = null;
  var flushing = false;
  function flushOutbox() {
    if (flushing) return;
    if (flushTimer) { clearTimeout(flushTimer); flushTimer = null; }
    var now = Date.now();
    // send strictly in order so a photo stays ahead of the text that follows it
    var next = null;
    for (var i = 0; i < state.outbox.length; i++) {
      if (!state.outbox[i].fatal) { next = state.outbox[i]; break; }
    }
    if (!next) return;
    if (next.nextAt > now) {
      flushTimer = setTimeout(flushOutbox, next.nextAt - now);
      return;
    }
    flushing = true;
    var epoch = state.epoch;
    var payload = { client_msg_id: next.client_msg_id, kind: next.kind, body: next.body };
    if (next.image_b64) payload.image_b64 = next.image_b64;

    api("POST", "/api/messages", payload).then(function (res) {
      flushing = false;
      if (epoch !== state.epoch) return;
      state.outbox = state.outbox.filter(function (o) { return o !== next; });
      saveOutbox();
      var id = res && typeof res.message_id === "number" ? res.message_id : null;
      if (id === null || !state.byId[id]) {
        state.confirmed.push({ client_msg_id: next.client_msg_id, message_id: id, kind: next.kind, body: next.body,
                               image_b64: next.image_b64, created_at: next.created_at });
      }
      setOnline(true);
      scheduleRender();
      flushOutbox();
    }).catch(function (err) {
      flushing = false;
      if (epoch !== state.epoch) return;
      next.attempts = (next.attempts || 0) + 1;
      var permanent = err && err.status && err.status >= 400 && err.status < 500 && err.status !== 408 && err.status !== 429;
      if (permanent) {
        next.fatal = true; next.failed = true;
      } else {
        if (next.attempts >= 2) next.failed = true;
        next.nextAt = Date.now() + Math.min(30000, 1000 * Math.pow(2, next.attempts - 1)) + Math.random() * 300;
        setOnline(false);
      }
      saveOutbox();
      scheduleRender();
      flushOutbox();
    });
  }

  window.addEventListener("online", function () {
    state.outbox.forEach(function (o) { if (!o.fatal) o.nextAt = 0; });
    flushOutbox();
  });

  function setOnline(ok) {
    if (ok === state.online) return;
    state.online = ok;
    setConn(ok ? "" : "Can't reach florence right now. Your messages are saved and will send.");
  }

  // ---------- composer ----------
  var lastTypingPing = 0;
  function autoGrow() {
    inputEl.style.height = "auto";
    inputEl.style.height = Math.min(inputEl.scrollHeight + 2, window.innerHeight * 0.4) + "px";
  }
  function updateSendEnabled() {
    $("send-btn").disabled = !inputEl.value.trim() && !state.pendingPhoto;
  }

  inputEl.addEventListener("input", function () {
    autoGrow();
    updateSendEnabled();
    var now = Date.now();
    if (inputEl.value.trim() && now - lastTypingPing >= TYPING_THROTTLE_MS) {
      lastTypingPing = now;
      api("POST", "/api/typing", {}).catch(function () { /* best effort */ });
    }
  });

  inputEl.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
      e.preventDefault();
      submit();
    }
  });

  $("composer").addEventListener("submit", function (e) { e.preventDefault(); submit(); });

  function submit() {
    var text = inputEl.value.replace(/\s+$/, "");
    if (!text.trim() && !state.pendingPhoto) return;
    if (state.pendingPhoto) {
      queueMessage("photo", "", state.pendingPhoto);
      clearPhoto();
    }
    if (text.trim()) queueMessage("text", text, null);
    inputEl.value = "";
    autoGrow();
    updateSendEnabled();
    inputEl.focus();
  }

  // ---------- photos ----------
  $("photo-input").addEventListener("change", function (e) {
    var file = e.target.files && e.target.files[0];
    e.target.value = "";
    if (!file) return;
    downscale(file, 1280).then(function (dataUrl) {
      state.pendingPhoto = dataUrl;
      $("attach-img").src = dataUrl;
      $("attach-preview").hidden = false;
      updateSendEnabled();
      inputEl.focus();
    }).catch(function () { setConn("Couldn't open that photo."); });
  });
  $("attach-remove").addEventListener("click", function () { clearPhoto(); inputEl.focus(); });

  function clearPhoto() {
    state.pendingPhoto = null;
    $("attach-preview").hidden = true;
    $("attach-img").removeAttribute("src");
    updateSendEnabled();
  }

  function downscale(file, max) {
    return new Promise(function (resolve, reject) {
      var url = URL.createObjectURL(file);
      var img = new Image();
      img.onload = function () {
        var w = img.naturalWidth, h = img.naturalHeight;
        var scale = Math.min(1, max / Math.max(w, h));
        var cw = Math.max(1, Math.round(w * scale)), ch = Math.max(1, Math.round(h * scale));
        var canvas = document.createElement("canvas");
        canvas.width = cw; canvas.height = ch;
        var ctx = canvas.getContext("2d");
        ctx.fillStyle = "#fff";
        ctx.fillRect(0, 0, cw, ch);
        ctx.drawImage(img, 0, 0, cw, ch);
        URL.revokeObjectURL(url);
        resolve(canvas.toDataURL("image/jpeg", 0.82));
      };
      img.onerror = function () { URL.revokeObjectURL(url); reject(new Error("bad image")); };
      img.src = url;
    });
  }

  // ---------- polling ----------
  var polling = false;
  function poll() {
    if (polling) return;
    polling = true;
    var epoch = state.epoch;
    api("GET", "/api/thread?after=" + encodeURIComponent(state.lastId)).then(function (res) {
      polling = false;
      if (epoch !== state.epoch) return;
      setOnline(true);
      var firstLoad = !state.loaded;
      state.loaded = true;
      var changed = addServerMessages(res && res.messages, !firstLoad);
      var typing = !!(res && res.typing);
      if (typing !== state.typing) {
        state.typing = typing;
        changed = true;
        if (typing) announce("florence is typing");
      }
      if (changed || firstLoad) scheduleRender(firstLoad);
      if (state.outbox.length) flushOutbox();
    }).catch(function () {
      polling = false;
      if (epoch !== state.epoch) return;
      if (!state.loaded) { state.loaded = true; scheduleRender(); }
      setOnline(false);
    });
  }

  function pollLoop() {
    poll();
    setTimeout(pollLoop, document.hidden ? POLL_MS * 4 : POLL_MS);
  }

  document.addEventListener("visibilitychange", function () { if (!document.hidden) poll(); });

  function resetLocal() {
    state.epoch++;
    state.messages = [];
    state.byId = {};
    state.lastId = 0;
    state.outbox = [];
    state.confirmed = [];
    state.typing = false;
    state.loaded = false;
    polling = false;
    flushing = false;
    if (flushTimer) { clearTimeout(flushTimer); flushTimer = null; }
    saveOutbox();
    renderedKeys = {};
    scheduleRender(true);
    poll();
  }

  // ---------- dialogs ----------
  function openDialog(d) {
    if (typeof d.showModal === "function") d.showModal();
    else d.setAttribute("open", "");
  }
  function closeDialog(d) {
    if (typeof d.close === "function") d.close();
    else d.removeAttribute("open");
  }
  Array.prototype.forEach.call(document.querySelectorAll("dialog"), function (d) {
    d.addEventListener("click", function (e) {
      if (e.target === d) closeDialog(d); // backdrop click
      if (e.target.closest && e.target.closest("[data-close]")) closeDialog(d);
    });
  });

  // ---------- log drawer ----------
  var logDialog = $("log-dialog");
  var logBody = $("log-body");
  var logOpener = $("open-log");
  logOpener.addEventListener("click", function () {
    openDialog(logDialog);
    loadLog();
  });
  logDialog.addEventListener("close", function () { logOpener.focus(); });

  function loadLog() {
    logBody.replaceChildren(el("p", { class: "muted", text: "Loading…" }));
    api("GET", "/api/log").then(renderLog).catch(function () {
      logBody.replaceChildren(el("p", { class: "muted", text: "Can't load the log right now. It's safe; try again in a moment." }));
    });
  }

  function entryTime(e) {
    var w = e.when || {};
    return parseTime(w.start || w.end || e.created_at || e.logged_at);
  }

  function humanize(s) { return String(s || "").replace(/_/g, " "); }

  function fmtDuration(sec, approx) {
    sec = Number(sec);
    if (!isFinite(sec)) return "";
    var s = sec < 60 ? Math.round(sec) + " sec" : (Math.round(sec / 6) / 10).toString().replace(/\.0$/, "") + " min";
    return (approx ? "about " : "") + s;
  }

  function fmtDetails(d) {
    if (!d || typeof d !== "object") return "";
    var parts = [];
    if (d.duration_sec !== undefined) parts.push(fmtDuration(d.duration_sec, d.duration_approx));
    if (d.count !== undefined) parts.push(d.count + (d.count === 1 ? " time" : " times"));
    if (d.med_name) parts.push(d.med_name);
    if (d.quality) parts.push(humanize(d.quality));
    Object.keys(d).forEach(function (k) {
      if (["duration_sec", "duration_approx", "count", "med_name", "quality", "notes"].indexOf(k) >= 0) return;
      var v = d[k];
      if (v === null || v === undefined || v === "" || typeof v === "object") return;
      parts.push(humanize(k) + ": " + v);
    });
    if (d.notes) parts.push(d.notes);
    return parts.join(" · ");
  }

  function whenText(e) {
    var w = e.when || {};
    var t = entryTime(e);
    var precise = w.precision === "exact" || w.precision === "approx";
    var bits = [];
    if (w.text) bits.push(w.text);
    if (precise) bits.push((w.precision === "approx" ? "~" : "") + timeFmt.format(t));
    return bits.join(", ") || (w.precision === "day" || w.precision === "unknown" ? "Time not given" : "");
  }

  function renderEntry(e) {
    var history = Array.isArray(e.history) ? e.history.slice() : [];
    var top = el("div", { class: "entry-top" }, [
      el("span", { class: "entry-type", text: humanize(e.type || "note") }),
      el("span", { class: "entry-when", text: whenText(e) }),
      history.length ? el("span", { class: "badge", text: "edited" }) : null
    ]);
    var kids = [top];
    var det = fmtDetails(e.details);
    if (det) kids.push(el("p", { class: "entry-details", text: det }));
    if (e.evidence) kids.push(el("p", { class: "evidence" }, ["“" + e.evidence + "”"]));
    if (e.correction) kids.push(el("p", { class: "evidence correction" }, ["Corrected: “" + e.correction + "”"]));

    if (history.length) {
      history.sort(function (a, b) { return (b.version || 0) - (a.version || 0); });
      kids.push(el("details", null, [
        el("summary", { text: "Show earlier version" + (history.length > 1 ? "s" : "") + " (" + history.length + ")" })
      ].concat(history.map(function (h) {
        var line = humanize(h.type || "") + (whenText(h) ? ", " + whenText(h) : "") + (fmtDetails(h.details) ? " · " + fmtDetails(h.details) : "");
        return el("div", { class: "old-version" }, [
          el("del", { class: "struck", text: line }),
          h.evidence ? el("p", { class: "evidence" }, ["“" + h.evidence + "”"]) : null
        ]);
      }))));
    }
    return el("li", { class: "entry" }, kids);
  }

  function medLine(m) {
    var dose = m.dose_amount !== undefined && m.dose_amount !== null ? m.dose_amount + (m.dose_unit ? " " + m.dose_unit : "") : "";
    var times = Array.isArray(m.times_local) && m.times_local.length ? "at " + m.times_local.join(", ") : "";
    var since = m.effective_from ? "from " + m.effective_from : "";
    var until = m.effective_to || m.effective_until || m.stopped_on;
    return [dose, times, since, until ? "until " + until : ""].filter(Boolean).join(" · ");
  }

  function isPastMed(m) {
    return m.status === "superseded" || m.status === "stopped" || m.status === "inactive" || m.active === false;
  }

  function renderMeds(meds) {
    var out = [el("h3", { class: "log-section-title", text: "Medications" })];
    if (!meds.length) { out.push(el("p", { class: "muted", text: "No medications saved yet." })); return out; }
    var current = meds.filter(function (m) { return !isPastMed(m); });
    var past = meds.filter(isPastMed);
    meds.forEach(function (m) { if (Array.isArray(m.history)) past = past.concat(m.history.map(function (h) { h.name = h.name || m.name; return h; })); });
    current.forEach(function (m) {
      out.push(el("div", { class: "med" }, [
        el("div", { class: "med-name", text: m.name || "medication" }),
        el("div", { class: "med-line", text: medLine(m) || "No schedule given" }),
        m.evidence ? el("p", { class: "evidence" }, ["“" + m.evidence + "”"]) : null
      ]));
    });
    if (past.length) {
      out.push(el("h3", { class: "log-section-title", text: "Medication history" }));
      past.forEach(function (m) {
        out.push(el("div", { class: "med past" }, [
          el("div", { class: "med-name", text: (m.name || "medication") + (m.status === "stopped" ? " (stopped)" : "") }),
          el("div", { class: "med-line" }, [el("del", { text: medLine(m) || "Earlier schedule" })]),
          m.evidence ? el("p", { class: "evidence" }, ["“" + m.evidence + "”"]) : null
        ]));
      });
    }
    return out;
  }

  function renderLog(data) {
    data = data || {};
    var entries = (Array.isArray(data.entries) ? data.entries : []).filter(function (e) {
      return !e.status || e.status === "active";
    });
    var meds = Array.isArray(data.meds) ? data.meds : [];
    var frag = document.createDocumentFragment();

    renderMeds(meds).forEach(function (n) { frag.appendChild(n); });

    frag.appendChild(el("h3", { class: "log-section-title", text: "Daily log" }));
    if (!entries.length) {
      frag.appendChild(el("p", { class: "muted", text: "Nothing logged yet. Text florence what happened and it shows up here." }));
    } else {
      entries.sort(function (a, b) { return entryTime(b) - entryTime(a); });
      var groups = [];
      var byDay = {};
      entries.forEach(function (e) {
        var t = entryTime(e);
        var k = dayKey(t);
        if (!byDay[k]) { byDay[k] = { label: dayLabel(t, true), items: [] }; groups.push(byDay[k]); }
        byDay[k].items.push(e);
      });
      groups.forEach(function (g) {
        frag.appendChild(el("h4", { class: "log-day", text: g.label }));
        frag.appendChild(el("ul", { class: "log-list" }, g.items.map(renderEntry)));
      });
    }
    logBody.replaceChildren(frag);
  }

  // ---------- demo panel ----------
  var demoDialog = $("demo-dialog");
  var demoStatus = $("demo-status");
  var demoOpener = $("open-demo");
  demoOpener.addEventListener("click", function () {
    var input = $("demo-clock");
    if (!input.value) {
      var d = new Date(Date.now() - new Date().getTimezoneOffset() * 60000);
      input.value = d.toISOString().slice(0, 16);
    }
    demoStatus.textContent = "";
    openDialog(demoDialog);
  });
  demoDialog.addEventListener("close", function () { demoOpener.focus(); });

  function demoAction(btn, label, path, body, after) {
    btn.addEventListener("click", function () {
      var b = typeof body === "function" ? body() : body;
      if (b === false) return;
      btn.disabled = true;
      demoStatus.textContent = label + "…";
      api("POST", path, b).then(function () {
        demoStatus.textContent = label + ": done.";
        if (after) after();
      }).catch(function (err) {
        demoStatus.textContent = label + " failed" + (err && err.status ? " (" + err.status + ")" : " (server unreachable)") + ".";
      }).then(function () { btn.disabled = false; });
    });
  }

  demoAction($("demo-seed"), "Loading sample history", "/api/admin/seed", {}, resetLocal);
  demoAction($("demo-reset"), "Reset", "/api/admin/reset", {}, resetLocal);
  demoAction($("demo-set-clock"), "Clock set", "/api/admin/clock", function () {
    var v = $("demo-clock").value;
    if (!v) { demoStatus.textContent = "Pick a date and time first."; return false; }
    var d = new Date(v);
    if (isNaN(d.getTime())) { demoStatus.textContent = "That time doesn't look right."; return false; }
    return { now: d.toISOString() };
  });
  demoAction($("demo-real-time"), "Back to real time", "/api/admin/clock", { now: null });
  demoAction($("demo-tick"), "Running reminders", "/api/admin/tick", {}, poll);

  // ---------- boot ----------
  window.addEventListener("resize", function () { closeTapback(false); });
  updateSendEnabled();
  render();
  pollLoop();
  if (state.outbox.length) flushOutbox();
})();
