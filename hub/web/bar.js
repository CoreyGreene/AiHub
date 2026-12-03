// The hub's bar, added to the top of every page (the tile page and each tool's): all the memory AI Hub is using, in one
// place. Tap it for what's taking it, program by program, with a Stop for each tool.
// Self-contained: its own styles, all names start with "aihub-" so they can't clash.

(() => {
  if (document.getElementById("aihub-bar")) return;

  const here = location.pathname.split("/")[1] || ""; // the tool this page belongs to ("" = tiles)
  const css = document.createElement("style");
  css.textContent = `
    #aihub-bar { position: relative; z-index: 1000; display: flex; flex-wrap: wrap; align-items: center; gap: 6px 8px;
      margin: 0 0 4px; padding: 8px 0; border-bottom: 1px solid #34343f;
      font: 14px/1.3 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; color: #ececf1; }
    #aihub-bar a.aihub-home { color: #ececf1; text-decoration: none; font-weight: 700;
      padding: 6px 10px; border-radius: 10px; background: #20202a; border: 1px solid #34343f; }
    #aihub-mem { margin-left: auto; display: inline-flex; align-items: center; gap: 8px; font: inherit; color: #ececf1;
      background: #20202a; border: 1px solid #34343f; border-radius: 10px; padding: 6px 10px; min-height: 36px;
      cursor: pointer; white-space: nowrap; }
    #aihub-mem[aria-expanded="true"] { border-color: #7c6cff; }
    .aihub-starting { color: #f5b942; }
    /* over the page, under its button: opening it moves nothing */
    #aihub-list { position: absolute; top: calc(100% - 4px); right: 0; width: min(460px, 100%); box-sizing: border-box;
      display: grid; gap: 2px; padding: 8px 12px; border: 1px solid #4a4a58; border-radius: 12px; background: #20202a;
      box-shadow: 0 12px 40px rgba(0, 0, 0, 0.6); max-height: min(70vh, 640px); overflow-y: auto;
      overscroll-behavior: contain; }
    #aihub-list[hidden] { display: none; }
    .aihub-row { display: flex; align-items: center; gap: 10px; min-height: 30px; }
    .aihub-row > :first-child { flex: 1; min-width: 0; overflow-wrap: anywhere; color: inherit; text-decoration: none; }
    .aihub-gb { font-variant-numeric: tabular-nums; white-space: nowrap; }
    .aihub-tool { font-weight: 700; min-height: 36px; }
    .aihub-here > :first-child { color: #a99fff; }
    .aihub-part { color: #9a9aa8; padding-left: 14px; font-size: 13px; }
    .aihub-slot { flex: none; width: 74px; display: flex; justify-content: flex-end; }
    .aihub-stop { font: 13px/1 system-ui, -apple-system, sans-serif; color: #ececf1; background: #34343f; border: 0;
      border-radius: 999px; padding: 4px 10px; min-height: 30px; cursor: pointer; white-space: nowrap; }
    .aihub-stop.aihub-sure { background: #d9534f; }
    .aihub-note { color: #f5b942; font-size: 13px; padding: 2px 0 4px 14px; }
    .aihub-note[hidden] { display: none; }
    .aihub-sum { border-top: 1px solid #34343f; margin-top: 4px; padding-top: 4px; }
  `;
  const bar = document.createElement("div");
  bar.id = "aihub-bar";
  document.head.append(css);
  document.body.prepend(bar);

  // GB as Activity Monitor counts them (1 GB = 2^30 bytes), so a 128 GB Mac shows 128, not 137
  const GB = 2 ** 30;
  const gb = (bytes) => bytes / GB >= 10 ? `${(bytes / GB).toFixed(0)} GB`
    : bytes / GB >= 0.95 ? `${(bytes / GB).toFixed(1)} GB` : `${Math.round(bytes / 2 ** 20)} MB`;
  const make = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text) e.textContent = text;
    return e;
  };
  const write = (el, text) => { if (el.textContent !== text) el.textContent = text; };

  // The bar's parts are made once and then only their words change, so a tap
  // never lands on a button that was just replaced.
  const home = make("a", "aihub-home", "⌂ AI Hub");
  home.href = "/";
  const button = make("button", "", "Memory");
  button.id = "aihub-mem";
  button.type = "button";
  button.setAttribute("aria-expanded", "false");
  button.setAttribute("aria-controls", "aihub-list");
  const starting = make("span", "aihub-starting");
  const total = make("span");
  const arrow = make("span", "", "▾");
  arrow.setAttribute("aria-hidden", "true");
  button.replaceChildren(starting, total, arrow);
  const list = make("div");
  list.id = "aihub-list";
  list.hidden = true;
  const open = (on) => {
    list.hidden = !on;
    arrow.textContent = on ? "▴" : "▾";
    button.setAttribute("aria-expanded", String(on));
  };
  button.addEventListener("click", () => open(list.hidden));
  // a tap anywhere else, or Esc, closes it
  document.addEventListener("pointerdown", (e) => {
    if (!asking && !list.hidden && !list.contains(e.target) && !button.contains(e.target)) open(false);
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !list.hidden) {
      open(false);
      button.focus();
    }
  });
  bar.append(home, button, list);

  const row = (cls, name, href) => {
    const el = make("div", `aihub-row ${cls}`);
    const label = make(href ? "a" : "span", "", name);
    if (href) label.href = href;
    const size = make("span", "aihub-gb");
    const slot = make("span", "aihub-slot");
    el.append(label, size, slot);
    return { el, label, size, slot };
  };

  const rows = new Map(); // tool id -> its row and its parts' rows
  function toolRows(tool) {
    const box = make("div");
    const head = row("aihub-tool" + (tool.id === here ? " aihub-here" : ""), tool.name, `/${tool.id}/`);
    const stop = make("button", "aihub-stop", "Stop");
    stop.type = "button";
    let sure = null; // a first tap asks "Stop it?"; it resets after a few seconds
    const calm = () => {
      clearTimeout(sure);
      sure = null;
      stop.textContent = "Stop";
      stop.classList.remove("aihub-sure");
    };
    stop.addEventListener("click", async () => {
      if (!sure) {
        stop.textContent = "Stop it?";
        stop.classList.add("aihub-sure");
        sure = setTimeout(calm, 5000);
        return;
      }
      clearTimeout(sure);
      stop.disabled = true;
      stop.textContent = "Stopping…";
      await fetch(`/hub/api/apps/${tool.id}/stop`, { method: "POST" }).catch(() => {});
      if (tool.id === here) location.href = "/";
      else load();
    });
    head.slot.append(stop);
    const parts = make("div");
    box.append(head.el, parts);
    return { box, head, parts };
  }

  const hubRow = row("aihub-tool", "AI Hub itself");
  const sumRow = row("aihub-tool aihub-sum", "AI Hub in all");
  const macRow = row("aihub-part", "The whole Mac, everything open");

  // How much of the Mac's memory the models may use: More raises it, Normal puts it back. macOS asks for the password on
  // the Mac's screen, so the button is only there (a phone sees the number).
  const gpuRow = row("aihub-part", "The models can use up to");
  const gpuNote = make("div", "aihub-note");
  gpuNote.hidden = true;
  const gpuButton = make("button", "aihub-stop", "More");
  gpuButton.type = "button";
  const onMac = ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);
  if (onMac) gpuRow.slot.append(gpuButton);
  let gpuNow = null, asking = false, noteTimer = null;
  const say = (text, stay) => {
    clearTimeout(noteTimer);
    write(gpuNote, text);
    gpuNote.hidden = !text;
    if (text && !stay) noteTimer = setTimeout(() => say(""), 12000);
  };
  function showGraphics(g) {
    gpuNow = g;
    write(gpuRow.size, gb(g.limit).replace(/^1\d\d GB$/, `${(g.limit / GB).toFixed(1).replace(".0", "")} GB`));
    if (!asking) write(gpuButton, g.raised ? "Normal" : "More");
    gpuButton.title = g.raised ? "Back to macOS's own limit" : `Let the models use up to ${gb(g.more)}`;
  }
  gpuButton.addEventListener("click", async () => {
    if (!gpuNow || asking) return;
    asking = true;
    const raise = !gpuNow.raised;
    gpuButton.disabled = true;
    write(gpuButton, "Waiting…");
    say(raise ? `Type your Mac's password in the box to let the models use up to ${gb(gpuNow.more)}.`
      : "Type your Mac's password in the box to go back to normal.", true);
    let done = null;
    try {
      const res = await fetch("/hub/api/graphics", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ raised: raise }) });
      done = await res.json();
      if (!res.ok) done = { ok: false, message: typeof done.detail === "string" ? done.detail : "That didn't work." };
    } catch {
      done = { ok: false, message: "Can't reach AI Hub." };
    }
    asking = false;
    gpuButton.disabled = false;
    if (done.graphics) showGraphics(done.graphics);
    else showGraphics(gpuNow);
    say(done.ok ? (raise ? "Done, until the Mac restarts. A loaded model uses it the next time it loads." : "Back to normal.")
      : done.message);
  });

  function show(data) {
    const live = data.apps.filter((t) => t.state === "starting" || t.state === "running").sort((a, b) => b.memory - a.memory);
    // (a hub from before it counted program by program: the tools' own totals)
    const all = data.total ?? live.reduce((sum, t) => sum + t.memory, 0);
    write(total, `Memory: ${gb(all)}`);
    const opening = live.filter((t) => t.state === "starting");
    write(starting, opening.length ? `${opening[0].name} is starting…` : "");
    starting.hidden = !opening.length;
    for (const id of rows.keys()) if (!live.some((t) => t.id === id)) rows.delete(id);
    const wanted = [];
    for (const tool of live) {
      if (!rows.has(tool.id)) rows.set(tool.id, toolRows(tool));
      const r = rows.get(tool.id);
      write(r.head.size, tool.state === "running" ? gb(tool.memory) : "starting…");
      // one part with the tool's whole size says nothing new
      const parts = (tool.parts || []).length > 1 || (tool.parts || []).some((p) => p.memory >= GB) ? tool.parts : [];
      while (r.parts.children.length > parts.length) r.parts.lastChild.remove();
      parts.forEach((p, i) => {
        const el = r.parts.children[i] || r.parts.appendChild(row("aihub-part", "").el);
        write(el.children[0], p.name);
        write(el.children[1], gb(p.memory));
      });
      wanted.push(r.box);
    }
    if (data.hub != null) {
      write(hubRow.size, gb(data.hub));
      wanted.push(hubRow.el);
    }
    write(sumRow.size, gb(all));
    write(macRow.size, `${gb(data.mac.used)} of ${gb(data.mac.total)}`);
    wanted.push(sumRow.el, macRow.el);
    if (data.graphics) {   // (not from a hub from before it could)
      showGraphics(data.graphics);
      wanted.push(gpuRow.el, gpuNote);
    }
    // Only re-order when something came or went (moving a node keeps it).
    if (wanted.some((el, i) => list.children[i] !== el) || list.children.length !== wanted.length) list.replaceChildren(...wanted);
  }

  let timer = null;
  async function load() {
    clearTimeout(timer);
    try {
      const data = await (await fetch("/hub/api/status", { cache: "no-store" })).json();
      show(data);
      window.dispatchEvent(new CustomEvent("aihub-status", { detail: data }));
    } catch { /* the hub is restarting; try again shortly */ }
    timer = setTimeout(load, 3000);
  }
  load();
  // --- 🎤 next to every prompt box (every <textarea>, in every tool) ---
  // Tap to record, tap again to stop; Talk (Whisper, on this Mac) writes
  // what was said into the box, after anything already there. Browsers only
  // allow the mic on a secure page (https, or localhost on the Mac itself),
  // so elsewhere the button isn't added.
  if (window.isSecureContext && navigator.mediaDevices?.getUserMedia && window.MediaRecorder) {
    const micCss = document.createElement("style");
    micCss.textContent = `
      .aihub-mic-row { display: flex; justify-content: flex-end; margin-top: 6px; }
      .aihub-mic { font: 600 14px/1 system-ui, -apple-system, sans-serif; color: #ececf1; background: #20202a;
        border: 1px solid #34343f; border-radius: 999px; padding: 0 14px; min-height: 36px; cursor: pointer; }
      .aihub-mic:hover { border-color: #7c6cff; }
      .aihub-mic.aihub-rec { background: #d9534f; border-color: #d9534f; }
      .aihub-mic:disabled { opacity: 0.7; cursor: default; }
      .aihub-mic-note { color: #ff8a80; font: 13px system-ui, sans-serif; margin: 4px 0 0; text-align: right; }
    `;
    document.head.append(micCss);

    const addMic = (box) => {
      if (box.dataset.aihubMic) return;
      box.dataset.aihubMic = "1";
      const row = make("div", "aihub-mic-row");
      const btn = make("button", "aihub-mic", "🎤 Speak");
      btn.type = "button";
      const note = make("p", "aihub-mic-note");
      note.hidden = true;
      row.append(btn);
      box.after(row, note);
      let rec = null;

      btn.addEventListener("click", async () => {
        if (rec) return rec.stop(); // second tap: stop and write it down
        note.hidden = true;
        let stream;
        try {
          stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        } catch {
          note.textContent = "The mic isn't allowed. Allow it for this page in the browser's settings.";
          note.hidden = false;
          return;
        }
        const parts = [];
        rec = new MediaRecorder(stream);
        rec.ondataavailable = (e) => e.data.size && parts.push(e.data);
        rec.onstop = async () => {
          stream.getTracks().forEach((t) => t.stop());
          const type = rec.mimeType || "audio/webm";
          rec = null;
          btn.classList.remove("aihub-rec");
          btn.disabled = true;
          btn.textContent = "Writing it down…";
          try {
            const res = await fetch("/hub/api/listen", { method: "POST", headers: { "Content-Type": type }, body: new Blob(parts, { type }) });
            const data = await res.json();
            if (!res.ok) throw new Error(data.detail);
            if (data.text) {
              const before = box.value.trimEnd();
              box.value = before ? `${before} ${data.text}` : data.text;
              box.dispatchEvent(new Event("input", { bubbles: true })); // the page sees the change
            } else {
              note.textContent = "Didn't catch any words. Try again a little closer to the mic.";
              note.hidden = false;
            }
          } catch (err) {
            note.textContent = err.message || "Couldn't reach Talk. Is the hub running?";
            note.hidden = false;
          }
          btn.disabled = false;
          btn.textContent = "🎤 Speak";
        };
        rec.start();
        btn.classList.add("aihub-rec");
        btn.textContent = "■ Stop";
      });
    };

    document.querySelectorAll("textarea").forEach(addMic);
    // Prompt boxes a page adds later (an Edit box, a new form) get one too.
    new MutationObserver(() => document.querySelectorAll("textarea:not([data-aihub-mic])").forEach(addMic))
      .observe(document.body, { childList: true, subtree: true });
  }
})();
