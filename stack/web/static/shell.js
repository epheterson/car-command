// The shell's two sheets (the car picker and More) are <details>, so they open without a
// script. This makes them behave like sheets: one open at a time, and Escape or a tap
// anywhere outside closes them.
(function () {
  var sheets = function () { return document.querySelectorAll("details.carsheet, details.more"); };
  function closeAll(except) {
    sheets().forEach(function (d) { if (d !== except) d.open = false; });
  }
  document.addEventListener("toggle", function (e) {
    var d = e.target;
    if (d && d.matches && d.matches("details.carsheet, details.more") && d.open) closeAll(d);
  }, true);
  document.addEventListener("keydown", function (e) {
    if (e.key !== "Escape") return;
    var open = document.querySelector("details.carsheet[open], details.more[open]");
    if (!open) return;
    open.open = false;
    var s = open.querySelector("summary");
    if (s) s.focus();
  });
  // a tap closes every sheet but the one it lands in, on the tap itself; the toggle event
  // comes a task later, which left two sheets open for a moment
  document.addEventListener("pointerdown", function (e) {
    closeAll(e.target.closest("details.carsheet, details.more"));
  }, { passive: true });
  // a date picker that navigates as soon as a day is chosen (the Day page's bar)
  document.addEventListener("change", function (e) {
    if (e.target.matches && e.target.matches("input[data-autosubmit], select[data-autosubmit]") && e.target.form) e.target.form.submit();
  });
  // A form that waits on something slow (TeslaFi, a TeslaMate database) shows the mark pulling in,
  // with what it is doing, until the next page answers. The button is held so it is not sent twice.
  document.addEventListener("submit", function (e) {
    var form = e.target, say = form.getAttribute("data-wait"), tpl = document.getElementById("cc-wait");
    if (!say || !tpl || e.defaultPrevented) return;
    var at = e.submitter || form.querySelector("button[type=submit]") || form;
    var w = document.createElement("span");
    w.className = "wait";
    w.setAttribute("role", "status");
    w.appendChild(tpl.content.cloneNode(true));
    w.appendChild(document.createTextNode(say));
    at.insertAdjacentElement("afterend", w);
    setTimeout(function () { if (at.tagName === "BUTTON") at.disabled = true; }, 0);
  });
  // A form marked data-hold has its buttons held once sent, so a second tap cannot make the change twice;
  // coming back to the page (the back button) lets them go again.
  function holdButtons(form, held) { document.querySelectorAll("button[type=submit]").forEach(function (b) { if (b.form === form) b.disabled = held; }); }
  document.addEventListener("submit", function (e) {
    var form = e.target;
    if (form.hasAttribute && form.hasAttribute("data-hold") && !e.defaultPrevented) setTimeout(function () { holdButtons(form, true); }, 0);
  });
  window.addEventListener("pageshow", function (e) { if (e.persisted) document.querySelectorAll("form[data-hold]").forEach(function (f) { holdButtons(f, false); }); });
  // Settings: a form marked data-savebar keeps its Save bar out of the way until something in
  // it changes, and again after Revert. Without this script the bar simply stays. A field that
  // belongs to another form (form="…", Find my plan's search) does not count, nor does the PIN
  // or password typed to confirm one (confirm.js): that is never a change to save.
  document.querySelectorAll("form[data-savebar]").forEach(function (f) {
    f.classList.add("sb-js");
    function dirty(e) { if (e.target.hasAttribute("data-autosave") || e.target.closest("[data-cf-row]")) return; if (!e.target.form || e.target.form === f) f.classList.add("sb-dirty"); }
    f.addEventListener("input", dirty);
    f.addEventListener("change", dirty);
    f.addEventListener("reset", function () { f.classList.remove("sb-dirty"); });
    f.addEventListener("submit", function () { f.classList.add("sb-saving"); });
  });
  // Leaving a Settings page with changes that were never saved asks first (the browser's own
  // prompt); a Save in progress, or a switch that saves as it is flipped, does not.
  window.addEventListener("beforeunload", function (e) {
    if (!document.querySelector("form[data-savebar].sb-dirty:not(.sb-saving)")) return;
    e.preventDefault();
    e.returnValue = "";
  });
})();

// Copy text: a promise that fails when the browser would not. The clipboard API is there only on
// https and localhost; on a plain http address the older way, a selected field, still copies.
window.ccCopy = function (text) {
  function older() {
    var was = document.activeElement, t = document.createElement("textarea"), ok = false;
    t.value = text;
    t.setAttribute("readonly", "");
    t.style.cssText = "position:fixed;top:0;left:0;opacity:0";
    document.body.appendChild(t);
    t.select();
    try { ok = document.execCommand("copy"); } catch (err) { ok = false; }
    t.remove();
    if (was && was.focus) was.focus({ preventScroll: true });
    return ok ? Promise.resolve() : Promise.reject(new Error("copy"));
  }
  return navigator.clipboard ? navigator.clipboard.writeText(text).catch(older) : older();
};

// A place name anywhere (a `.pn`: filters.place_refs, a map popup) opens the naming card
// beside it. The card's script (placecard.js) and markup come on the first tap, never with
// the page. Inside a list row the name is a span acting as a button, so its tap must not
// follow the row's link: the capture phase takes it first.
(function () {
  var me = document.currentScript, v = me && /[?&]v=([^&]+)/.exec(me.src), loading = null;
  function card() {
    if (window.CCPlaceCard) return Promise.resolve(window.CCPlaceCard);
    if (!loading) {
      loading = new Promise(function (ok, no) {
        var m = document.querySelector('meta[name="cc-root"]'), s = document.createElement("script");
        s.src = ((m && m.content) || "") + "/static/placecard.js" + (v ? "?v=" + v[1] : "");
        s.onload = function () { ok(window.CCPlaceCard); };
        s.onerror = function () { loading = null; no(new Error("placecard.js")); };
        document.head.appendChild(s);
      });
    }
    return loading;
  }
  window.ccPlaceCard = card; // the Places page opens it on its own rows and markers
  function go(el) {
    card().then(function (c) { if (c) c.open({ lat: +el.dataset.lat, lon: +el.dataset.lon, anchor: el }); }).catch(function () {});
  }
  // On a phone the first tap on a list row opens the row (the drive); the place card opens on a press and hold.
  function inRow(el) { return !!el.closest("a.row-b") && !!(window.matchMedia && matchMedia("(hover: none), (max-width: 600px)").matches); }
  var hold = null, held = false;
  document.addEventListener("pointerdown", function (e) {
    var el = e.target.closest && e.target.closest(".pn[data-lat]");
    if (!el || e.pointerType === "mouse" || !inRow(el)) return;
    clearTimeout(hold);
    hold = setTimeout(function () { held = true; go(el); }, 450);
  });
  ["pointerup", "pointercancel", "pointermove", "scroll"].forEach(function (n) { document.addEventListener(n, function () { clearTimeout(hold); }, { passive: true, capture: true }); });
  document.addEventListener("contextmenu", function (e) { if (e.target.closest && e.target.closest(".pn[data-lat]") && inRow(e.target)) e.preventDefault(); });
  document.addEventListener("click", function (e) {
    var el = e.target.closest && e.target.closest(".pn[data-lat]");
    if (!el) return;
    if (inRow(el) && !held) return;  // the row's own link takes the tap
    held = false;
    e.preventDefault();
    e.stopPropagation();
    go(el);
  }, true);
  document.addEventListener("keydown", function (e) {
    if (e.key !== "Enter" && e.key !== " ") return;
    var el = e.target;
    if (!el.matches || !el.matches("span.pn[data-lat]")) return;
    e.preventDefault();
    e.stopPropagation();
    go(el);
  }, true);
})();

// The Now tab goes back to the Now view last left in this session: the tiles (every car) or a car's
// own Now (the car the switcher has chosen, which the server already put in the link). On Now itself
// the server's links stand: a second tap on a car's Now goes to the tiles. Only with more than one car.
(function () {
  var KEY = "cc-now", nav = document.querySelector("nav.side"), here = nav && nav.getAttribute("data-now-view"), mode = here;
  try {
    if (here) sessionStorage.setItem(KEY, here);
    else mode = sessionStorage.getItem(KEY);
  } catch (_) {}
  if (here || mode !== "all") return;
  var m = document.querySelector('meta[name="cc-root"]'), root = (m && m.content) || "";
  document.querySelectorAll("a[data-now]").forEach(function (a) { a.setAttribute("href", root + "/?vin=all"); });
})();

// The live Now page: a page whose <main> names a stream gets each card swapped in place when
// what it shows changes. The stream rests while the tab is hidden; reopening it sends every
// card again, so a page brought back is current at once.
(function () {
  var main = document.querySelector("main[data-live-src]");
  if (!main || !window.EventSource) return;
  var src = main.getAttribute("data-live-src"), es = null;
  function swap(e) {
    var c;
    try { c = JSON.parse(e.data); } catch (_) { return; }
    var old = document.querySelector('[data-live="' + CSS.escape(c.vin) + '"]');
    if (!old) return;
    var t = document.createElement("template");
    t.innerHTML = c.html.trim();
    var fresh = t.content.firstElementChild;
    // the same cars doing the same things (the Now banners): only the words change, so the scene keeps moving
    var sig = fresh && fresh.getAttribute("data-sig");
    if (sig && sig === old.getAttribute("data-sig")) {
      var to = old.querySelectorAll("[data-fill]"), from = fresh.querySelectorAll("[data-fill]");
      if (to.length === from.length) {
        from.forEach(function (f, i) { if (to[i].innerHTML !== f.innerHTML) to[i].innerHTML = f.innerHTML; });
        document.dispatchEvent(new CustomEvent("cc:live", { detail: c }));
        return;
      }
    }
    // a card someone is using (a marker being moved, a command waiting for its second tap) is
    // left alone; the next update brings it current
    if (fresh && window.CCDockSync) window.CCDockSync(fresh);  // its arrow set as this browser left it, so an unchanged card stays untouched
    var busy = old.querySelector("button.confirm, button.busy") || (old.contains(document.activeElement) && document.activeElement.matches("input, select"));
    if (fresh && !busy && fresh.outerHTML !== old.outerHTML) old.replaceWith(fresh);
    document.dispatchEvent(new CustomEvent("cc:live", { detail: c }));
  }
  function open() {
    if (es) return;
    es = new EventSource(src);
    es.addEventListener("card", swap);
    es.addEventListener("open", function () { try { sessionStorage.removeItem("cc-live-reload"); } catch (_) {} });
    // A refused stream (a sign-in that ran out) closes for good, and the page would go quietly
    // stale: reload once, so the sign-in shows; never twice in a row.
    es.addEventListener("error", function () {
      if (!es || es.readyState !== EventSource.CLOSED) return;
      var again = false;
      try { again = !sessionStorage.getItem("cc-live-reload"); sessionStorage.setItem("cc-live-reload", "1"); } catch (_) {}
      if (again) location.reload();
    });
  }
  function close() {
    if (es) { es.close(); es = null; }
  }
  // a hidden tab stops the banners' animation too (html.cc-hidden, style.css), not only the stream
  document.addEventListener("visibilitychange", function () {
    document.documentElement.classList.toggle("cc-hidden", document.hidden);
    if (document.hidden) close(); else open();
  });
  window.addEventListener("pagehide", close);
  if (!document.hidden) open();
})();

// Address suggestions: an address field marked data-suggest offers what the local maps
// add-on's own index matches as you type (the site's /places/search, which asks nothing
// else). Debounced; a slow answer for older text never replaces a newer one; the list
// floats over what is below it, so nothing moves; arrows, Enter and Escape work. Picking
// one fills the field and tells the page where it is (a "cc:suggestion" event).
(function () {
  var seq = 0, timer = null;
  function root() { var m = document.querySelector('meta[name="cc-root"]'); return (m && m.content) || ""; }
  function listOf(input) { return document.getElementById(input.getAttribute("aria-controls")); }
  function near(input) {
    if (window.CCPlaceMap) return window.CCPlaceMap.center();
    var f = input.form, la = f && f.querySelector('input[name="lat"],input[name="latitude"]'), lo = f && f.querySelector('input[name="lon"],input[name="longitude"]');
    return la && lo && la.value && lo.value ? { lat: +la.value, lon: +lo.value } : null;
  }
  function close(input) {
    var list = listOf(input);
    if (!list) return;
    list.hidden = true;
    list.innerHTML = "";
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
  }
  function active(input, step) {
    var list = listOf(input), opts = list ? Array.prototype.slice.call(list.querySelectorAll('[role="option"]')) : [];
    if (!opts.length) return null;
    var i = opts.findIndex(function (o) { return o.getAttribute("aria-selected") === "true"; });
    if (step) {
      i = i < 0 ? (step > 0 ? 0 : opts.length - 1) : (i + step + opts.length) % opts.length;
      opts.forEach(function (o, j) { o.setAttribute("aria-selected", j === i ? "true" : "false"); });
      input.setAttribute("aria-activedescendant", opts[i].id);
      opts[i].scrollIntoView({ block: "nearest" });
    }
    return i < 0 ? null : opts[i];
  }
  function pick(input, opt) {
    input.value = opt.dataset.text;
    close(input);
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new CustomEvent("cc:suggestion", { bubbles: true, detail: { lat: +opt.dataset.lat, lon: +opt.dataset.lon, label: opt.dataset.text } }));
  }
  function show(input, data) {
    var list = listOf(input);
    if (!list) return;
    list.innerHTML = "";
    var rows = (data && data.results) || [];
    if (data && data.available === false) {
      var li = document.createElement("li");
      li.className = "sugg-note";
      li.textContent = "No suggestions: the local maps add-on isn’t ready.";
      list.appendChild(li);
    }
    rows.forEach(function (r, i) {
      var li = document.createElement("li"), b = document.createElement("span"), m = document.createElement("span");
      li.id = list.id + "-" + i;
      li.setAttribute("role", "option");
      li.setAttribute("aria-selected", "false");
      li.dataset.lat = r.lat;
      li.dataset.lon = r.lon;
      li.dataset.text = r.city ? r.label + ", " + r.city : r.label;
      b.textContent = r.label;
      m.className = "muted";
      m.textContent = [r.city, r.kind === "address" || r.kind === "street" ? "" : String(r.kind || "").replace(/_/g, " ")].filter(Boolean).join(" · ");
      li.appendChild(b);
      li.appendChild(m);
      list.appendChild(li);
    });
    var open = list.children.length > 0;
    list.hidden = !open;
    input.setAttribute("aria-expanded", open ? "true" : "false");
  }
  document.addEventListener("input", function (e) {
    var input = e.target;
    if (!input.matches || !input.matches("input[data-suggest]") || !e.isTrusted) return;
    clearTimeout(timer);
    var q = input.value.trim(), mine = ++seq;
    if (q.length < 3) { close(input); return; }
    timer = setTimeout(function () {
      var at = near(input), url = root() + "/places/search?q=" + encodeURIComponent(q) + (at ? "&lat=" + at.lat.toFixed(5) + "&lon=" + at.lon.toFixed(5) : "") + (input.dataset.suggest === "mine" ? "&mine=1" : "");
      fetch(url, { credentials: "same-origin" })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (data) { if (mine === seq) show(input, data); })
        .catch(function () { if (mine === seq) close(input); });
    }, 250);
  });
  document.addEventListener("keydown", function (e) {
    var input = e.target;
    if (!input.matches || !input.matches("input[data-suggest]")) return;
    var list = listOf(input), open = list && !list.hidden;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") { if (open) { e.preventDefault(); active(input, e.key === "ArrowDown" ? 1 : -1); } }
    else if (e.key === "Enter") { var o = open && active(input, 0); if (o) { e.preventDefault(); pick(input, o); } }
    else if (e.key === "Escape") { if (open) { e.preventDefault(); e.stopPropagation(); close(input); } }
  });
  document.addEventListener("mousedown", function (e) {
    var opt = e.target.closest && e.target.closest('.sugg-list [role="option"]');
    if (!opt) return;
    e.preventDefault(); // keep the field's focus: the pick happens before any blur
    var input = document.querySelector('input[aria-controls="' + opt.parentElement.id + '"]');
    if (input) pick(input, opt);
  });
  document.addEventListener("focusout", function (e) {
    var input = e.target;
    if (input.matches && input.matches("input[data-suggest]")) setTimeout(function () { if (document.activeElement !== input) close(input); }, 150);
  });
})();

// A place's size as a slider and a typed number, kept together both ways (a place's page,
// and anywhere else that sizes a place). `flag` is the form's "resized" field: it is set only
// when the size really changes, by the slider or by a typed number that differs from the
// size now, so a place nobody resized is never resized, nor one bigger than the slider's
// range clamped. Typing waits for a number in range; leaving the field (or Enter) clamps it,
// or puts the size back when it is not a number. `onSize(m, done)` draws it.
(function () {
  function sizeTyped(text, cur, min, max, commit) {
    var v = Math.round(parseFloat(text));
    if (!isFinite(v)) return { v: cur, changed: false, show: commit ? cur : null };
    if (v === cur) return { v: cur, changed: false, show: null }; // as it was: even 1500 m stays
    if (v < min || v > max) {
      if (!commit) return { v: cur, changed: false, show: null };
      v = Math.min(max, Math.max(min, v));
    }
    return { v: v, changed: v !== cur, show: commit ? v : null };
  }
  function bind(range, number, flag, onSize) {
    var min = +number.dataset.min || +range.min, max = +number.dataset.max || +range.max;
    var cur = Math.round(+number.value); // the size as stored, even outside the slider's range
    function set(v, done) {
      cur = v;
      if (flag) flag.value = "1";
      if (onSize) onSize(v, done);
    }
    range.addEventListener("input", function () { number.value = range.value; set(+range.value, false); });
    range.addEventListener("change", function () { if (onSize) onSize(cur, true); });
    function typed(commit) {
      var t = sizeTyped(number.value, cur, min, max, commit);
      if (t.show !== null && String(t.show) !== number.value) number.value = t.show;
      if (!t.changed) return;
      range.value = t.v;
      set(t.v, commit);
    }
    number.addEventListener("input", function () { typed(false); });
    number.addEventListener("change", function () { typed(true); });
    // Enter in the field sends the form: what it says then is the size, clamped
    if (number.form) number.form.addEventListener("submit", function () { typed(true); }, true);
  }
  window.CCSize = { bind: bind, sizeTyped: sizeTyped };
})();

// The (i) notes: one open at a time, and a tap anywhere else, a tap on the note itself or
// Escape closes it. On a phone the note sits at the foot of the screen, far from its (i).
(function () {
  function closeAll(except) {
    document.querySelectorAll("details.info[open]").forEach(function (d) { if (d !== except) d.removeAttribute("open"); });
  }
  document.addEventListener("click", function (e) {
    var tip = e.target.closest && e.target.closest("details.info > .tip");
    if (tip) { tip.parentElement.removeAttribute("open"); return; }
    var own = e.target.closest && e.target.closest("details.info");
    closeAll(own);
  });
  document.addEventListener("toggle", function (e) {
    if (e.target.matches && e.target.matches("details.info") && e.target.open) closeAll(e.target);
  }, true);
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") closeAll(null); });
})();

// Now's home row (the Powerwall and the garage): drawn again every 20 s while the page is in view,
// from the site's own /energy/row (the same markup as the page; the door read then). A row with
// nothing fresh comes back empty and goes; one that was not there is not added. A door not read
// yet asks at once.
(function () {
  function root() { var m = document.querySelector('meta[name="cc-root"]'); return (m && m.content) || ""; }
  function put(html) {
    var now = document.querySelector(".homerow");
    if (!now || (now.contains(document.activeElement) && document.activeElement.matches("input"))) return;
    var holder = document.createElement("div");
    holder.innerHTML = html.trim();
    var next = holder.firstElementChild;
    if (next) now.replaceWith(next); else now.remove();
  }
  function tick() {
    if (!document.querySelector(".homerow") || document.hidden) return;
    fetch(root() + "/energy/row", { credentials: "same-origin", headers: { Accept: "text/html" } })
      .then(function (r) { return r.ok ? r.text() : null; })
      .then(function (html) { if (html !== null) put(html); })
      .catch(function () {});
  }
  if (!document.querySelector(".homerow")) return;
  setInterval(tick, 20000);
  if (document.querySelector("[data-door-pending]")) tick();

  // the garage's main switch: off at once; on, when that opens or closes the door, confirmed first
  // with Face ID (a passkey for this site), else Settings asks for the PIN or the password
  var csrf = (document.querySelector('meta[name="csrf-token"]') || {}).content;
  function post(url, body, form) {
    return fetch(root() + url, { method: "POST", credentials: "same-origin", headers: { "X-CSRF-Token": csrf, "Content-Type": form ? "application/x-www-form-urlencoded" : "application/json" }, body: form ? new URLSearchParams(body).toString() : JSON.stringify(body || {}) })
      .then(function (r) { return r.json().catch(function () { return { ok: false, said: "The site didn't answer (" + r.status + ")." }; }); });
  }
  // Safari drops a passkey sheet asked for after a round trip: the challenge is fetched ahead
  // pkNone: the site said there is no passkey to ask for (none enrolled here); the tap then goes to the site, which says what to do
  var pkReady = null, pkNone = false;
  function canPk() { return !!(window.CCPasskey && window.PublicKeyCredential && window.isSecureContext && navigator.credentials); }
  function pkFetch() {
    var box = document.querySelector("[data-garage-on][data-raises]");
    pkReady = null;
    if (!box || box.checked || !canPk() || document.hidden) return;
    post("/passkeys/challenge", { purpose: "step" }).then(function (o) { pkReady = o.ok ? o.options : null; pkNone = !o.ok; }).catch(function () {});
  }
  pkFetch();
  window.addEventListener("load", pkFetch);  // passkeys.js loads after this file; once it has, ask again
  setInterval(pkFetch, 50000);
  function confirmed() {
    var opts = pkReady;
    pkReady = null;
    if (!opts) return Promise.reject(new Error("One moment, then switch it on again."));
    return navigator.credentials.get({ publicKey: CCPasskey.request(opts) })
      .then(function (cred) { return post("/passkeys/step", { passkey: CCPasskey.answer(cred) }); })
      .then(function (out) { if (!out.ok) throw new Error(out.said); });
  }
  document.addEventListener("change", function (e) {
    var box = e.target.closest && e.target.closest("[data-garage-on]");
    if (!box) return;
    var row = box.closest(".garow"), said = row.querySelector("[data-garage-said]"), on = box.checked;
    box.disabled = true;
    said.textContent = "";
    function send() { return post("/garage/switch", { on: on ? "1" : "0" }, true); }
    // on, where it opens or closes the door: Face ID first, in the tap itself
    (on && box.hasAttribute("data-raises") && canPk() && !pkNone ? confirmed().then(send) : send())
      .then(function (out) {
        if (!out.ok) throw new Error(out.said || "Not saved.");
        box.blur();
        put(out.html);
        pkFetch();
      })
      .catch(function (err) {
        box.checked = !on;
        box.disabled = false;
        said.textContent = canPk() && CCPasskey.quiet(err) ? "" : (err.message || "Not saved.");
        pkFetch();
      });
  });
})();

// The Powerwall history backfill's bar: redrawn in place every few seconds from the site's own
// progress answer while it runs, with no reload. It stops when the run is over, and while the tab
// is hidden (it looks again when the tab comes back).
(function () {
  var row = document.querySelector("[data-bf]");
  if (!row) return;
  var timer = null, url = row.getAttribute("data-bf");
  function paint(d) {
    row.setAttribute("data-state", d.state);
    var text = row.querySelector(".bf-text");
    if (text) text.textContent = d.error && d.state === "error" ? d.error : d.text || text.textContent;
    var bar = document.querySelector(".bf-bar"), stop = row.querySelector(".bf-stop");
    if (bar) { bar.hidden = d.state !== "running"; var p = bar.querySelector("progress"), n = bar.querySelector(".bf-pct"); if (p) p.value = d.percent; if (n) n.textContent = d.percent + "%"; }
    if (stop) stop.hidden = d.state !== "running";
  }
  function halt() { if (timer) clearInterval(timer); timer = null; }
  function tick() {
    if (document.hidden) return;
    fetch(url, { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) { if (!d) return; paint(d); if (d.state !== "running") halt(); })
      .catch(function () {});
  }
  function begin() { if (!timer && row.getAttribute("data-state") === "running") timer = setInterval(tick, 4000); }
  document.addEventListener("visibilitychange", function () {
    if (document.hidden) halt();
    else if (row.getAttribute("data-state") === "running") { tick(); begin(); }
  });
  begin();
})();

// The 24-hour strip: pointing at a stretch (or focusing it) says what it was in the line under
// the strip, where the legend sits; leaving puts the legend back.
(function () {
  function show(e) {
    var seg = e.target.closest && e.target.closest(".strip [data-tip]");
    var sec = seg && seg.closest("section");
    var line = sec && sec.querySelector("[data-strip-tip]");
    if (!line) return;
    if (line._legend == null) line._legend = line.innerHTML;
    line.textContent = seg.getAttribute("data-tip");
    line.classList.add("tip");
  }
  function hide(e) {
    var seg = e.target.closest && e.target.closest(".strip [data-tip]");
    var line = seg && seg.closest("section") && seg.closest("section").querySelector("[data-strip-tip]");
    if (!line || line._legend == null) return;
    line.innerHTML = line._legend;
    line._legend = null;
    line.classList.remove("tip");
  }
  document.addEventListener("pointerover", show);
  document.addEventListener("focusin", show);
  document.addEventListener("pointerout", hide);
  document.addEventListener("focusout", hide);
})();

// ← and → step to the previous and next drive, charge or parked stretch (_prevnext.html),
// unless a field, a map or a modified key has them.
(function () {
  document.addEventListener("keydown", function (e) {
    if ((e.key !== "ArrowLeft" && e.key !== "ArrowRight") || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey || e.defaultPrevented) return;
    var t = e.target;
    if (t && t.closest && t.closest("input, textarea, select, [contenteditable], .leaflet-container, .chart-segs, details[open], [role=dialog]")) return;
    var a = document.querySelector(".prevnext a[rel=" + (e.key === "ArrowLeft" ? "prev" : "next") + "]");
    if (a) location.href = a.href;
  });
})();

// A link marked data-keep-scroll changes only part of a page (the Now window's 24 h / 7 d): the
// page it loads opens where the reader was, not at the top.
(function () {
  var KEY = "cc-keep-scroll";
  try {
    var kept = JSON.parse(sessionStorage.getItem(KEY) || "null");
    sessionStorage.removeItem(KEY);
    if (kept && kept.path === location.pathname) {
      if ("scrollRestoration" in history) history.scrollRestoration = "manual";
      window.scrollTo(0, kept.y);
      document.addEventListener("DOMContentLoaded", function () { window.scrollTo(0, kept.y); });
    }
  } catch (e) {}
  document.addEventListener("click", function (e) {
    var a = e.target.closest && e.target.closest("a[data-keep-scroll]");
    if (!a) return;
    try { sessionStorage.setItem(KEY, JSON.stringify({ path: new URL(a.href).pathname, y: window.scrollY })); } catch (err) {}
  });
})();

// The Now window's 24 h / 7 d switch changes the strip and the battery line in place: the clicked word
// takes the underline at once, the two sections dim while /now/window answers, and the page keeps its
// scroll. Any failure (or a modified click) falls back to the link's own full load.
(function () {
  var pending = null;
  document.addEventListener("click", function (e) {
    var a = e.target.closest && e.target.closest("a[data-win-to]");
    var box = document.getElementById("now-win");
    if (!a || !box || !window.fetch || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button) return;
    e.preventDefault();
    try { sessionStorage.removeItem("cc-keep-scroll"); } catch (err) {}  // the page is not reloading: nothing to scroll back to later
    var to = a.getAttribute("data-win-to");
    if (to === box.getAttribute("data-win") && box.getAttribute("aria-busy") !== "true") return;
    if (pending) pending.abort();
    var ctl = pending = new AbortController();
    box.setAttribute("aria-busy", "true");
    box.querySelectorAll(".win a").forEach(function (l) { l.toggleAttribute("aria-current", l === a); });
    var src = box.getAttribute("data-win-src"), url = src + (src.indexOf("?") < 0 ? "?" : "&") + "win=" + encodeURIComponent(to);
    fetch(url, { signal: ctl.signal, credentials: "same-origin", headers: { Accept: "text/html" } })
      .then(function (r) { if (!r.ok) throw new Error(r.status); return r.text(); })
      .then(function (html) {
        var t = document.createElement("template");
        t.innerHTML = html.trim();
        var fresh = t.content.querySelector("#now-win");
        if (!fresh) throw new Error("no window");
        pending = null;
        box.replaceWith(fresh);
        try { history.replaceState(null, "", a.href); } catch (err) {}
      })
      .catch(function (err) {
        if (err && err.name === "AbortError") return;
        pending = null;
        location.href = a.href;
      });
  });
})();

// An (i) never wraps onto a line of its own: it is tied to the word or element just before it.
(function () {
  document.querySelectorAll("details.info").forEach(function (d) {
    var prev = d.previousSibling, first;
    if (prev && prev.nodeType === 3 && /^\s*$/.test(prev.data) && prev.previousSibling && prev.previousSibling.nodeType === 1 && prev.previousSibling.textContent.length < 24) { first = prev.previousSibling; }
    else if (prev && prev.nodeType === 3 && /^\s*$/.test(prev.data) && prev.previousSibling && prev.previousSibling.nodeType === 1) { first = prev; }  // a long label wraps itself; only the space and the (i) are tied, so the (i) stays on its last line
    else if (prev && prev.nodeType === 3) {
      var m = prev.data.match(/(\S+)\s*$/);
      if (!m) return;
      first = m.index ? prev.splitText(m.index) : prev;
    } else if (prev && prev.nodeType === 1 && prev.textContent.length < 24) first = prev;
    else return;
    var tie = document.createElement("span");
    tie.className = "nb";
    d.parentNode.insertBefore(tie, first);
    while (first !== d) { var n = first.nextSibling; tie.appendChild(first); first = n; }
    tie.appendChild(d);
  });
})();
