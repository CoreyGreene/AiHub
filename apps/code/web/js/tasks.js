// The Task queue tab: different tasks, each set up like an Ask question (its own model, thinking, time limit, work
// folder, worktree, switches), done one after another. Add opens a pop-up like Ask's; tap a task to change it.
// The server keeps the list and works through it (server/tasks.py), so it carries on with the page closed.

import { pick } from "./picker.js";
import { fillResearchThinking } from "./research.js";
import { convIdEl } from "./conv-id.js";

const $ = (id) => document.getElementById(id);
const tilde = (p) => (p || "").replace(/^\/Users\/[^/]+/, "~");
const folderName = (p) => (p || "").split("/").filter(Boolean).pop() || p;

let models = [];
let storyDefault = 20;   // Time per story: the setting's
const minutes = (id, otherwise) => Math.max(1, Math.min(240, Math.round(Number($(id).value) || otherwise)));
let editing = null;      // the task the pop-up is changing (null = adding one)
let folder = "";         // the pop-up's work folder
let timer = 0;
let shown = false;

const STATE = { queued: "To do", running: "Working", done: "Done", failed: "Failed", stopped: "Stopped",
  hold: "Needs you" };
const CHIP = { queued: "", running: "is-running", done: "is-done", failed: "is-failed", stopped: "is-stopped",
  hold: "is-hold" };

async function api(path, method = "GET", body) {
  const res = await fetch(path, {
    method, headers: body ? { "Content-Type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined,
  }).catch(() => null);
  if (!res) throw new Error("Can't reach the server.");
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || "That didn't work.");
  return data;
}

function showError(text) {
  $("tasks-error").textContent = text || "";
  $("tasks-error").hidden = !text;
}

// ---------- the list ----------

export async function showTasks() {
  shown = true;
  if (!models.length) await loadModels();
  await refresh();
}

async function refresh() {
  clearTimeout(timer);
  let data;
  try {
    data = await api("api/tasks");
  } catch (err) {
    showError(err.message);
    return;
  }
  draw(data);
  // while it's working, keep the list up to date (only while this tab is on screen)
  if (!$("view-tasks").hidden) timer = setTimeout(refresh, data.running ? 3000 : 15000);
}

function modelName(id) {
  return models.find((m) => m.id === id)?.name || id || "the default model";
}

function draw(data) {
  const list = $("task-list");
  list.innerHTML = "";
  $("tasks-empty").hidden = data.tasks.length > 0;
  const left = data.tasks.filter((t) => t.state === "queued" && !t.skip).length;
  $("tasks-go").hidden = data.running;
  $("tasks-go").disabled = !left;
  $("tasks-stop").hidden = !data.running;
  $("tasks-later").hidden = data.running;
  $("tasks-later").disabled = !left;
  $("tasks-later-note").hidden = !data.start_at || data.running;
  if (data.start_at) $("tasks-later-text").textContent = `Starts ${clock(data.start_at)}`;
  $("tasks-state").textContent = data.running ? "Working" : left ? `${left} to do` : data.tasks.length ? "All done" : "";
  $("tasks-state").className = `chip ${data.running ? "is-running" : ""}`;
  data.tasks.forEach((t, i) => list.append(row(t, i, data.tasks.length)));
  finished = data.tasks.filter((t) => ["done", "failed", "stopped", "hold"].includes(t.state)).map((t) => t.id);
  $("tasks-clear").hidden = !finished.length;
  $("tasks-clear").textContent = `Clear finished (${finished.length})`;
  removable = data.tasks.filter((t) => t.state !== "running").map((t) => t.id);
  $("tasks-clear-all").hidden = !removable.length;
  $("tasks-clear-all").textContent = `Remove all (${removable.length})`;
  showCounts(data);
}

// The counts at the top (in queue, working, done, failed), and the number on the tab.
function showCounts(data) {
  const n = (state) => data.tasks.filter((t) => t.state === state).length;
  const counts = [["In queue", n("queued"), "queued"], ["Working", n("running"), "running"], ["Done", n("done"), "done"],
    ["Needs you", n("hold"), "hold"], ["Failed", n("failed"), "failed"], ["Stopped", n("stopped"), "stopped"]];
  const box = $("tasks-counts");
  box.innerHTML = "";
  for (const [label, count, state] of counts) {
    if (!count && !["queued", "running"].includes(state)) continue;   // (in queue and working always show)
    const item = document.createElement("div");
    item.className = `tasks-count is-${state}`;
    item.innerHTML = `<strong></strong><span></span>`;
    item.querySelector("strong").textContent = count;
    item.querySelector("span").textContent = label;
    box.append(item);
  }
  showBadge(n("queued") + n("running"));
}

function showBadge(count) {
  const badge = $("tasks-badge");
  badge.hidden = !count;
  badge.textContent = count;
}

// The tab's number, kept up to date from any tab (every 20 seconds).
async function badgeLoop() {
  if ($("view-tasks").hidden) {
    const data = await api("api/tasks").catch(() => null);
    if (data) showBadge(data.tasks.filter((t) => t.state === "queued" || t.state === "running").length);
  }
  setTimeout(badgeLoop, 20000);
}
badgeLoop();

function row(t, index, count) {
  const li = document.createElement("li");
  li.className = `task-row is-${t.state}${t.skip ? " is-skipped" : ""}`;
  const editable = t.state !== "running";

  // Run it or not (the user, 2026-12-07): unticked, Go passes it by and it waits in the list, so Go can run just two
  // or three. Only a task to do has one; the others hold its place in the row.
  const pick = document.createElement("span");
  pick.className = "task-pick";
  if (t.state === "queued") {
    const box = document.createElement("input");
    box.type = "checkbox";
    box.checked = !t.skip;
    box.title = box.checked ? "Runs when you press Go (untick to skip it)" : "Skipped: Go passes it by (tick to run it)";
    box.addEventListener("change", () => act(() => api(`api/tasks/${t.id}/skip`, "POST", { skip: !box.checked })));
    pick.append(box);
  }
  li.append(pick);

  const main = document.createElement(editable ? "button" : "div");
  main.className = "task-main";
  if (editable) {
    main.type = "button";
    main.title = "Change this task";
    main.addEventListener("click", () => openDialog(t));
  }
  const title = document.createElement("span");
  title.className = "task-title";
  title.textContent = `${index + 1}. ${t.prompt.split("\n")[0].slice(0, 140)}`;
  const meta = document.createElement("span");
  meta.className = "task-meta muted small";
  const where = t.worktree_made ? `${tilde(t.worktree_made.path)} (new worktree)`
    : t.folder ? tilde(t.folder) + (t.worktree ? ` → worktree "${t.worktree_name}"` : "") : "all your folders";
  const time = t.research_model || t.resume ? `${t.story_minutes} min a story` : `${t.limit_minutes} min`;
  meta.textContent = `${modelName(t.model)} · ${time} · ${t.continues ? `${tilde(t.folder)} (carries on)` : where}`;
  main.append(title, meta);
  if (t.resume && t.state !== "done") {   // (picked up: its earlier research's stories, from one of them on)
    const picked = document.createElement("span");
    picked.className = "task-meta small";
    const n = t.resume.stories.length;
    picked.textContent = `Picked up from earlier research: story ${t.resume.start_at} of ${n}`
      + (t.resume.start_at > 1 ? ` (1${t.resume.start_at > 2 ? `–${t.resume.start_at - 1}` : ""} done before)` : "");
    main.append(picked);
  }
  const live = t.live;
  if (t.state === "running" && live) {
    const now = document.createElement("span");
    now.className = "task-now small";
    const plan = live.plan;
    const working = plan?.steps?.findIndex((x) => x.state === "working") ?? -1;
    now.textContent = plan?.phase === "planning" && plan.kind === "stories"
        ? `Researching (${plan.research || "research model"}): reading the project, writing the stories…`
      : plan?.phase === "planning" ? "Over its time limit: making a plan…"
      : plan && working >= 0 ? `Plan: step ${working + 1} of ${plan.steps.length}`
      : { loading: "Loading the model…", waiting: "Waiting in the queue…", looking: "Looking at files…",
          checking: "Final check: building and testing…" }[live.status]
        || "Working…";
    main.append(now);
  }
  if (t.final_check) {   // (Code AI's own build and tests once it finished: jobs.py _final_check)
    const fc = t.final_check;
    const check = document.createElement("span");
    // passed, but the run itself didn't finish (t.message says why): the folder still builds, nothing more
    const unfinished = fc.passed && t.message;
    check.className = `task-check small ${unfinished ? "" : fc.passed ? "is-passed" : "is-failed"}`;
    check.textContent = (unfinished ? "Still builds, tests pass (not proof it's done): "
      : fc.passed ? "✅ Checks passed: " : "❌ Checks failed: ")
      + fc.results.map((r) => `${r.name} ${r.passed ? "✓" : "✗"}`).join(", ");
    main.append(check);
  }
  if (t.conversation) main.append(convIdEl(t.conversation));   // (its run's GUID: History's record)
  if (t.message) {
    const note = document.createElement("span");
    note.className = "task-note small";
    note.textContent = t.message;
    main.append(note);
  }

  const side = document.createElement("div");
  side.className = "task-side";
  const chip = document.createElement("span");
  chip.className = `chip ${CHIP[t.state] || ""}`;
  chip.textContent = STATE[t.state] || t.state;
  side.append(chip);

  const actions = document.createElement("div");
  actions.className = "task-actions";
  if (t.conversation) {
    const open = document.createElement("a");
    open.className = "button small-button";
    open.href = `#ask/watch/${t.conversation}`;
    open.textContent = t.state === "running" ? "Watch" : t.state === "queued" ? "Last run" : "See what it did";
    open.title = "Its log: what the model is doing, or did";
    actions.append(open);
  }
  if (editable) {   // (Save keeps it in the list without running it; a finished one goes back in as a fresh run)
    actions.append(button("Edit", () => openDialog(t), "Change this task's prompt and settings"));
  }
  if (t.state === "queued" && t.resume) {   // (queued as a pick-up: back to a full run, research and all)
    actions.append(button("From scratch", async () => {
      await act(() => api(`api/tasks/${t.id}/again`, "POST"));
    }, "Run it from the start instead: new research, then every story"));
  }
  if (["done", "failed", "stopped", "hold"].includes(t.state) && t.conversation && (t.research_model || t.resume)) {
    actions.append(button("Pick up", () => openPickup(t), "Carry on from its research: no new research, from the story you pick"));
  }
  if (["done", "failed", "stopped", "hold"].includes(t.state) && t.conversation && (t.worktree_made?.path || t.folder)) {
    actions.append(button("Continue", () => openDialog(null, t),
      "A new task on top of this one's work: the same folder, its changes and its conversation"));
  }
  if (["done", "failed", "stopped", "hold"].includes(t.state) && t.conversation) {
    actions.append(button("Run again", async () => {
      await act(() => api(`api/tasks/${t.id}/again`, "POST"));
    }));
  }
  if (t.state !== "running") {   // (its worktree and its conversation are left as they are)
    actions.append(sureButton("Remove", "Tap again to remove", () => act(() => api(`api/tasks/${t.id}`, "DELETE"))));
  }
  if (t.state !== "running" && count > 1) {
    if (index > 0) actions.append(button("↑", () => act(() => api(`api/tasks/${t.id}/move`, "POST", { step: -1 })), "Move up"));
    if (index < count - 1) actions.append(button("↓", () => act(() => api(`api/tasks/${t.id}/move`, "POST", { step: 1 })), "Move down"));
  }
  li.append(main, side, actions);
  return li;
}

// A button that needs two taps (the first turns it red for 4 seconds), so a slip doesn't lose anything.
function sureButton(label, sure, onSure) {
  const b = button(label, () => {
    if (!b.classList.contains("sure")) {
      b.classList.add("sure");
      b.textContent = sure;
      setTimeout(() => { b.classList.remove("sure"); b.textContent = label; }, 4000);
      return;
    }
    onSure();
  });
  return b;
}

function button(label, onClick, title = "") {
  const b = document.createElement("button");
  b.type = "button";
  b.className = "button small-button";
  b.textContent = label;
  if (title) b.title = title;
  b.addEventListener("click", onClick);
  return b;
}

async function act(fn) {
  showError("");
  try {
    await fn();
  } catch (err) {
    showError(err.message);
  }
  await refresh();
}

$("task-add").addEventListener("click", () => openDialog(null));
// Clear finished: every done, failed and stopped task off the list at once (their worktrees and conversations stay)
let finished = [];
$("tasks-clear").addEventListener("click", async () => {
  const b = $("tasks-clear");
  if (!b.classList.contains("sure")) {
    b.classList.add("sure");
    b.textContent = `Tap again to remove ${finished.length}`;
    setTimeout(() => { b.classList.remove("sure"); b.textContent = `Clear finished (${finished.length})`; }, 4000);
    return;
  }
  b.classList.remove("sure");
  await act(async () => { for (const id of finished) await api(`api/tasks/${id}`, "DELETE"); });
});
// Remove all: every task not being worked on, queued ones too (their worktrees and conversations stay)
let removable = [];
$("tasks-clear-all").addEventListener("click", async () => {
  const b = $("tasks-clear-all");
  if (!b.classList.contains("sure")) {
    b.classList.add("sure");
    b.textContent = `Tap again to remove ${removable.length}`;
    setTimeout(() => { b.classList.remove("sure"); b.textContent = `Remove all (${removable.length})`; }, 4000);
    return;
  }
  b.classList.remove("sure");
  await act(async () => { for (const id of removable) await api(`api/tasks/${id}`, "DELETE"); });
});
// Go: if the loop check's judge can't be in memory beside a task's model, nothing starts and the pop-up says why,
// with the numbers (server/tasks.py go's "room"); Start anyway goes without it.
$("tasks-go").addEventListener("click", () => act(async () => {
  const data = await api("api/tasks-go", "POST");
  if (data.room && !data.room.fits) showRoom(data.room);
}));
$("room-cancel").addEventListener("click", () => $("room-dialog").close());
$("room-go").addEventListener("click", () => {
  $("room-dialog").close();
  act(() => api("api/tasks-go?force=true", "POST"));
});

function showRoom(r) {
  const sizes = Object.entries(r.sizes).map(([name, gb]) => `${name} ${gb} GB`).join(" + ");
  $("room-text").textContent =
    `${r.judge} can't be loaded beside ${r.worker}. They need ${r.need_gb} GB (${sizes} + ` +
    `${r.headroom_gb} GB headroom), and ${r.have_gb} GB can be had (${r.free_gb} GB free now, plus what's loaded).`;
  $("room-dialog").showModal();
}
$("tasks-stop").addEventListener("click", () => act(() => api("api/tasks-stop", "POST")));

// Go + (the user, 2026-12-10): the queue started some hours from now; the server keeps the time (tasks.go_later).
function clock(seconds) {
  const d = new Date(seconds * 1000);
  const day = d.toDateString() === new Date().toDateString() ? "" : " tomorrow";
  return `at ${d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}${day}`;
}
function showLaterWhen() {
  const hours = parseFloat($("later-hours").value);
  $("later-when").textContent = hours > 0 ? `It starts ${clock(Date.now() / 1000 + hours * 3600)}.` : "";
}
$("tasks-later").addEventListener("click", () => { showLaterWhen(); $("later-dialog").showModal(); });
$("later-hours").addEventListener("input", showLaterWhen);
$("later-cancel").addEventListener("click", () => $("later-dialog").close());
$("later-go").addEventListener("click", () => {
  $("later-dialog").close();
  act(() => api("api/tasks-go-later", "POST", { hours: parseFloat($("later-hours").value) }));
});
$("tasks-later-cancel").addEventListener("click", () => act(() => api("api/tasks-go-later", "DELETE")));

// ---------- the pop-up: a task set up like an Ask question ----------

async function loadModels() {
  const data = await api("api/models").catch(() => ({ models: [] }));
  models = data.models || [];
  storyDefault = data.story_minutes || 20;
  const select = $("task-model");
  select.innerHTML = "";
  for (const m of models) select.add(new Option(m.name, m.id));
  select.dataset.default = data.default || models[0]?.id || "";
  const research = $("task-research-model");
  research.innerHTML = "";
  for (const m of models) research.add(new Option(m.name, m.id));
  research.dataset.default = (models.find((m) => /qwen3\.8/i.test(m.name)) || models[0] || {}).id || "";
}

function showThinking(value = "") {
  const m = models.find((x) => x.id === $("task-model").value);
  const levels = (m?.thinking || []).filter((t) => t.where === "both" || t.where === "advanced");   // (Advanced's)
  $("task-thinking-field").hidden = !levels.length;
  const select = $("task-thinking");
  select.innerHTML = "";
  for (const t of levels) select.add(new Option(leastLabel(t.label, $("task-split").checked), t.id));
  if (levels.some((t) => t.id === value)) select.value = value;
}

// With research, a level's budget is each story's least (more for a story with big files: jobs.py _story_budget)
const leastLabel = (label, least) => least ? label.replace(/\bup to\b/i, "at least") : label;
$("task-model").addEventListener("change", () => showThinking());
function showTaskSplit() {
  $("task-split-models").hidden = !$("task-split").checked;
  $("task-limit-field").hidden = $("task-split").checked;   // (split: each story's time instead)
  $("task-story-minutes-field").hidden = !$("task-split").checked;
  $("task-model-label").textContent = $("task-split").checked ? "Working model" : "Model";
  $("task-thinking-label").textContent = $("task-split").checked ? "Minimum thinking, each story" : "Thinking";
  $("task-thinking-least").hidden = !$("task-split").checked;
  showThinking($("task-thinking").value);   // (its choices say "at least" with research)
  $("task-plan-first").closest(".switch-row").hidden = $("task-split").checked;   // (research comes first anyway)
  showTaskPlanTime();
}
$("task-split").addEventListener("change", showTaskSplit);
// Planning time: only with the split or Plan first on (else a plan over the time limit gets the limit)
const taskPlanTimeUsed = () => $("task-split").checked || $("task-plan-first").checked;
function showTaskPlanTime() {
  $("task-plan-minutes-field").hidden = !taskPlanTimeUsed();
}
$("task-plan-first").addEventListener("change", showTaskPlanTime);
$("task-research-model").addEventListener("change", () =>
  fillResearchThinking($("task-research-thinking"), models, $("task-research-model").value));

function setFolder(path) {
  folder = path || "";
  $("task-folder-shown").textContent = folder ? tilde(folder) : "All your folders";
  $("task-folder-shown").classList.toggle("muted", !folder);
  $("task-folder-clear").hidden = !folder;
  $("task-can-run").disabled = !folder;
  showWorktree();
  loadChecks();   // (its tests, for the Validate picker)
}

let worktreeOk = false;
async function showWorktree() {
  const box = $("task-worktree-plan");
  worktreeOk = false;
  box.hidden = !$("task-worktree").checked;
  $("task-worktree-name-field").hidden = !$("task-worktree").checked;
  if (box.hidden) return;
  box.classList.remove("problem");
  if (!folder) {
    $("task-worktree-path").textContent = "Pick a work folder: the worktree is made from its repo.";
    $("task-worktree-branch").textContent = "";
    return;
  }
  const asked = folder;
  $("task-worktree-path").textContent = "…";
  const name = $("task-worktree-name").value.trim();
  const res = await fetch(`api/worktree?folder=${encodeURIComponent(folder)}&name=${encodeURIComponent(name)}` +
    `&prompt=${encodeURIComponent(name ? "" : $("task-prompt").value.slice(0, 300))}`).catch(() => null);
  if (asked !== folder || !$("task-worktree").checked) return;
  const data = res ? await res.json().catch(() => ({})) : {};
  if (!res || !res.ok) {
    box.classList.add("problem");
    $("task-worktree-path").textContent = data.detail || "Can't reach the server.";
    $("task-worktree-branch").textContent = "";
    return;
  }
  worktreeOk = true;
  $("task-worktree-path").textContent = tilde(data.path);
  $("task-worktree-branch").textContent = data.existing
    ? `Already there: the task works in this worktree as it is (branch ${data.branch}).`
    : `New branch ${data.branch}, from ${data.from}. Made when the task starts; later tasks with the same name use it too.`;
}
$("task-worktree").addEventListener("change", showWorktree);
let nameTimer = 0;
const previewSoon = () => { clearTimeout(nameTimer); nameTimer = setTimeout(showWorktree, 400); };
$("task-worktree-name").addEventListener("input", previewSoon);
$("task-prompt").addEventListener("input", () => { if ($("task-worktree").checked && !$("task-worktree-name").value.trim()) previewSoon(); });
$("task-folder-choose").addEventListener("click", async () => {
  const path = await pick({ mode: "folder", start: folder });
  if (path) setFolder(path);
});
$("task-folder-clear").addEventListener("click", () => setFolder(""));

function formError(text) {
  $("task-form-error").textContent = text || "";
  $("task-form-error").hidden = !text;
}

// The task's text in parts (the user, 2026-12-02: always Task, Goal, Ignore, Validation, so a box for each). The
// parts are joined into the one prompt the server gets ("Task: ...", "Goal: ...", "Ignore: ...", "Validation: ..."),
// and a prompt in that form is split back into them; any other text is shown as it is, in the plain box.
// Older tasks read the same: Leave alone is Ignore, Validate and Done when are Validation, and Size is left out.
const PART_KEYS = [["task", "Task"], ["size", "Size"], ["goal", "Goal"], ["ignore", "Ignore"], ["ignore2", "Leave alone"],
  ["validate", "Validation"], ["validate2", "Validate"], ["done", "Done when"]];
const PART_LINE = /^\s*(Task|Size|Goal|Ignore|Leave alone|Validation|Validate|Done when)\s*:\s?(.*)$/i;

function splitPrompt(text) {
  const parts = {};
  let key = "";
  for (const line of (text || "").split("\n")) {
    const found = line.match(PART_LINE);
    if (found) {
      key = PART_KEYS.find(([, label]) => label.toLowerCase() === found[1].toLowerCase())[0];
      if (parts[key] !== undefined) return null;   // (the same part twice: not this form)
      parts[key] = found[2];
    } else if (key) parts[key] += "\n" + line;
    else if (line.trim()) return null;             // (text before any part: not this form)
  }
  for (const k of Object.keys(parts)) parts[k] = parts[k].trim();
  return parts.task !== undefined || parts.goal !== undefined || !(text || "").trim() ? parts : null;
}

// Validation: how the task is checked. The work folder's checks (GET api/checks: its named ones, and the tests its
// "any test" check can run) are picked by tapping, so no test's name has to be remembered; they're written into the
// task as a "Validation:" line Code AI reads. A folder with no checks set: a line to type instead.
let checkList = { named: [], tests: [] };
let picked = new Set();
let wanted = "";   // a task's own Validation text, kept until its folder's checks are here to match it against

async function loadChecks() {
  let data = { checks: [], tests: [] };
  if (folder) data = await api(`api/checks?folder=${encodeURIComponent(folder)}`).catch(() => data);
  checkList = { named: data.checks.filter((c) => !c.any && c.name !== "build"), tests: data.tests || [],
    build: data.checks.some((c) => c.name === "build") };
  pickFrom(wanted);
  showChecks();
  $("task-prompt").value = $("task-parts").hidden ? $("task-prompt").value : joinParts();
}

function pickFrom(text) {   // the checks a Validation line names
  const words = new Set((text || "").match(/[A-Za-z0-9_.-]+/g) || []);
  picked = new Set([...checkList.tests, ...checkList.named.map((c) => c.name)].filter((n) => words.has(n)));
}

function doneLine() {
  const how = $("task-part-how").value;
  if (how === "me") return "me";
  const any = checkList.named.length || checkList.tests.length;
  if (!any) return how === "build" ? "it builds" : $("task-part-done").value.trim();
  const tests = checkList.tests.filter((n) => picked.has(n));
  const named = checkList.named.map((c) => c.name).filter((n) => picked.has(n));
  const bits = ["it builds"];
  if (how === "tests") {
    if (tests.length) bits.push(`${tests.join(" and ")} pass${tests.length === 1 ? "es" : ""}`);
    for (const n of named) bits.push(`the ${n} check passes`);
  }
  return bits.join(", and ");
}

function pickButton(name, on, about) {
  const b = document.createElement("button");
  b.type = "button";
  b.className = `check-pick ${on ? "is-on" : ""}`;
  b.textContent = on ? `${name} ✕` : name;
  if (about) b.title = about;
  b.addEventListener("click", () => {
    if (picked.has(name)) picked.delete(name); else picked.add(name);
    showChecks();
    $("task-prompt").value = joinParts();
  });
  return b;
}

function showChecks() {
  const how = $("task-part-how").value;
  const any = checkList.named.length || checkList.tests.length;
  $("task-part-checks").hidden = how !== "tests" && !(how === "build" && !any);
  $("task-part-done").hidden = !!any || how !== "tests";
  $("task-part-find").hidden = !checkList.tests.length || how !== "tests";
  const pickedBox = $("task-part-picked"), found = $("task-part-found");
  pickedBox.innerHTML = "";
  found.innerHTML = "";
  if (how === "tests" && any) {
    for (const c of checkList.named) pickedBox.append(pickButton(c.name, picked.has(c.name), c.about));
    for (const n of checkList.tests.filter((x) => picked.has(x))) pickedBox.append(pickButton(n, true));
    const find = $("task-part-find").value.trim().toLowerCase();
    if (find) {
      const hits = checkList.tests.filter((n) => !picked.has(n) && n.toLowerCase().includes(find));
      for (const n of hits.slice(0, 12)) found.append(pickButton(n, false));
      if (!hits.length) found.textContent = "No test with that in its name.";
    }
  }
  const line = doneLine();
  $("task-part-line").textContent = how === "me" ? "" : line ? `It will check: ${line}.`
    : folder ? "Nothing picked yet: it will only build." : "Pick a work folder below to choose its tests.";
}

function joinParts() {
  const lines = [];
  const add = (label, value) => { if (value.trim()) lines.push(`${label}: ${value.trim()}`); };
  add("Task", $("task-part-title").value);
  add("Goal", $("task-part-goal").value);
  add("Ignore", $("task-part-ignore").value);
  add("Validation", doneLine());
  return lines.join("\n");
}

function showParts(on) {
  $("task-parts").hidden = !on;
  $("task-plain").hidden = on;
  $("task-parts-switch").textContent = on ? "Write it as plain text" : "Fill it in as parts";
  showChecks();
}

// Fill the boxes from a prompt. False when it isn't in the form (it stays in the plain box).
function fillParts(text) {
  const parts = splitPrompt(text);
  if (!parts) return false;
  $("task-part-title").value = parts.task || "";
  $("task-part-goal").value = parts.goal || "";
  $("task-part-ignore").value = [parts.ignore, parts.ignore2].filter(Boolean).join("\n");
  // (an old "Validate:" or "Done when:" line reads the same as a Validation: line that names checks)
  const how = [parts.validate, parts.validate2].filter(Boolean).join(", ");
  const me = /\b(me|myself|mine|hand|manual|manually|i'?ll|i will)\b/i.test(how);
  wanted = me ? "" : [how, parts.done || ""].filter(Boolean).join(", ");
  $("task-part-done").value = wanted;
  pickFrom(wanted);
  $("task-part-how").value = me ? "me" : /\b(pass|passes|check|test)\b/i.test(wanted) || !wanted ? "tests" : "build";
  $("task-part-find").value = "";
  return true;
}

$("task-parts").addEventListener("input", () => {
  showChecks();
  $("task-prompt").value = joinParts();
  $("task-prompt").dispatchEvent(new Event("input"));   // (the worktree's name is made from it)
});
$("task-parts-switch").addEventListener("click", () => {
  const toParts = $("task-parts").hidden;
  if (toParts && !fillParts($("task-prompt").value)) {
    formError("This text isn't in parts (Task:, Goal:, Ignore:, Validation:), so it stays as plain text.");
    return;
  }
  formError("");
  showParts(toParts);
});

// Continue (the user, 2026-12-02): a new task that carries on a finished one: the next turn of its conversation, in its
// folder as it is (its changes the starting point), with its settings; only the new requirements are written.
let carrying = null;   // {conversation, folder, title} while the dialog is for such a task

function showCarry() {
  const on = !!carrying;
  $("task-carry-note").hidden = !on;
  $("task-folder-row").hidden = on;
  $("task-worktree-row").hidden = on;
  if (on) {
    $("task-worktree").checked = false;
    showWorktree();
    $("task-carry-note").textContent = `Carries on from “${carrying.title}” in ${tilde(carrying.folder)}: on top of its ` +
      "changes, with its conversation (it sees what it was asked, what it answered and the changes so far). " +
      "Write only what's new.";
  }
}

async function openDialog(task, from = null) {
  if (!models.length) await loadModels();
  editing = task;
  formError("");
  const earlier = from || null;
  carrying = task?.continues ? { conversation: task.continues, folder: task.folder, title: "an earlier task" }
    : earlier ? { conversation: earlier.conversation, folder: earlier.worktree_made?.path || earlier.folder,
                  title: (splitPrompt(earlier.prompt)?.task || earlier.prompt.split("\n")[0]).slice(0, 80) }
    : null;
  $("task-dialog-title").textContent = task ? "Change this task" : earlier ? "Continue this task" : "Add a task";
  $("task-save").textContent = task ? "Save" : "Add";
  $("task-edit-note").hidden = !(task && task.state === "done");
  $("task-remove").hidden = !task;
  // a new task starts from the last one's settings (or Ask's), so a list of similar tasks is quick to make
  const last = JSON.parse(localStorage.getItem("codeai-task-last") || "null") || {
    model: localStorage.getItem("codeai-model") || "", limit_minutes: Number(localStorage.getItem("codeai-limit-minutes")) || 20,
    folder: localStorage.getItem("codeai-work-folder") || "", worktree: true, can_edit: true, can_run: true,
  };
  // (carried on: its Ignore and Validation lines to start from; the Task and Goal are the new part)
  const was = earlier ? splitPrompt(earlier.prompt) || {} : {};
  const keep = [["Ignore", was.ignore || was.ignore2], ["Validation", was.validate || was.validate2 || was.done]]
    .filter(([, v]) => v).map(([k, v]) => `\n${k}: ${v}`).join("");
  const seeded = `Task: \nGoal: ${keep}`;   // (empty Task and Goal: so it opens in its boxes)
  const t = task || (earlier ? { ...earlier, prompt: seeded, plan_first: false, research_model: "" } : { ...last, prompt: "" });
  const select = $("task-model");
  select.value = models.some((m) => m.id === t.model) ? t.model : select.dataset.default;
  showThinking(task ? t.thinking : "medium");   // (a new task: Medium thinking, the user's default for tasks)
  $("task-limit").value = t.limit_minutes || 20;
  $("task-story-minutes").value = t.story_minutes || storyDefault;
  $("task-plan-minutes").value = t.plan_minutes || 8;
  $("task-prompt").value = t.prompt || "";
  showParts(fillParts(t.prompt || ""));
  $("task-worktree").checked = !!t.worktree;
  // a new task's name: the last one entered, so a batch shares one worktree unless you change or clear it
  $("task-worktree-name").value = task ? t.worktree_name || "" : localStorage.getItem("codeai-task-last-name") || "";
  $("task-can-edit").checked = t.can_edit !== false;
  $("task-plan-first").checked = !!t.plan_first;
  $("task-build-check").checked = t.build_check !== false;
  $("task-split").checked = !!t.research_model;
  $("task-research-model").value = models.some((m) => m.id === t.research_model) ? t.research_model
    : $("task-research-model").dataset.default;
  $("task-one-conversation").checked = !!t.one_conversation;
  fillResearchThinking($("task-research-thinking"), models, $("task-research-model").value, task ? t.research_thinking : "");
  showTaskSplit();
  $("task-can-run").checked = t.can_run !== false;
  setFolder(carrying ? carrying.folder : t.folder || "");
  showCarry();
  $("task-dialog").showModal();
  if (!task) $("task-part-title").focus();
}

function closeDialog() {
  $("task-dialog").close();
  editing = null;
  carrying = null;
}
$("task-cancel").addEventListener("click", closeDialog);

$("task-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const body = {
    prompt: $("task-prompt").value.trim(), model: $("task-model").value,
    thinking: $("task-thinking-field").hidden ? "" : $("task-thinking").value,
    limit_minutes: minutes("task-limit", 20), story_minutes: minutes("task-story-minutes", storyDefault),
    plan_minutes: taskPlanTimeUsed() ? Math.max(1, Math.min(240, Math.round(Number($("task-plan-minutes").value) || 8))) : 0,
    folder, worktree: $("task-worktree").checked, worktree_name: $("task-worktree-name").value.trim(),
    can_edit: $("task-can-edit").checked, plan_first: $("task-plan-first").checked && !$("task-split").checked,
    build_check: $("task-build-check").checked,
    research_model: $("task-split").checked ? $("task-research-model").value : "",
    research_thinking: $("task-split").checked ? $("task-research-thinking").value : "",
    one_conversation: $("task-split").checked && $("task-one-conversation").checked,
    can_run: $("task-can-run").checked && !!folder,
    continues: carrying?.conversation || "",
  };
  if (carrying) Object.assign(body, { worktree: false, worktree_name: "", research_model: "", research_thinking: "" });
  if (!body.prompt) return formError("Write the task first.");
  if (body.worktree && !worktreeOk) return formError(folder ? "That folder can't have a worktree." : "Pick a work folder for the worktree.");
  try {
    if (editing) await api(`api/tasks/${editing.id}`, "PUT", body);
    else await api("api/tasks", "POST", body);
  } catch (err) {
    return formError(err.message);
  }
  const { prompt, worktree_name, continues, ...settings } = body;
  if (!carrying) localStorage.setItem("codeai-task-last", JSON.stringify(settings));   // (a carried-on one's are its own)
  if (body.worktree) localStorage.setItem("codeai-task-last-name", worktree_name);   // (what was entered: blank too)
  closeDialog();
  await refresh();
});

$("task-remove").addEventListener("click", async () => {
  if (!editing) return;
  const b = $("task-remove");
  if (!b.classList.contains("sure")) {   // two taps, so a slip doesn't lose a task
    b.classList.add("sure");
    b.textContent = "Tap again to remove";
    setTimeout(() => { b.classList.remove("sure"); b.textContent = "Remove"; }, 4000);
    return;
  }
  b.classList.remove("sure");
  b.textContent = "Remove";
  try {
    await api(`api/tasks/${editing.id}`, "DELETE");
  } catch (err) {
    return formError(err.message);
  }
  closeDialog();
  await refresh();
});

// ---------- Pick up: carry on from a finished task's research (its stories), from a story on ----------

let pickingUp = null;

function pickupStory(story, index) {
  const box = document.createElement("div");
  box.className = "pickup-story";
  const head = document.createElement("div");
  head.className = "pickup-story-head";
  const num = document.createElement("strong");
  num.className = "pickup-num";
  const title = document.createElement("input");
  title.className = "text-input pickup-title";
  title.value = story.title || "";
  title.placeholder = "A short title";
  const state = document.createElement("span");
  state.className = "pickup-state muted";
  state.textContent = { done: "done last time", failed: "failed last time", "out of time": "ran out of time",
    stopped: "stopped here", working: "stopped here" }[story.state] || "";
  const remove = document.createElement("button");
  remove.type = "button";
  remove.className = "button small-button";
  remove.textContent = "Remove";
  remove.addEventListener("click", () => { box.remove(); numberStories(); });
  head.append(num, title, state, remove);
  const detail = document.createElement("textarea");
  detail.className = "text-input pickup-detail";
  detail.value = story.detail || "";
  detail.placeholder = "Do: …\nFiles: …\nDone when: …";
  detail.rows = 8;
  box.append(head, detail);
  return box;
}

function numberStories() {
  const boxes = [...$("pickup-stories").children];
  const select = $("pickup-start");
  const keep = Number(select.value) || 1;
  select.innerHTML = "";
  boxes.forEach((box, k) => {
    box.querySelector(".pickup-num").textContent = `${k + 1}.`;
    select.add(new Option(`${k + 1}. ${box.querySelector(".pickup-title").value || "(no title)"}`, k + 1));
  });
  select.value = String(Math.min(keep, boxes.length) || 1);
  if (!pickingUp?.worktreeThere) select.value = "1";
  select.disabled = !pickingUp?.worktreeThere;
  showSkipped();
}

function showSkipped() {   // (the stories before the start count as done: shown faded)
  const start = Number($("pickup-start").value) || 1;
  [...$("pickup-stories").children].forEach((box, k) => box.classList.toggle("is-skipped", k + 1 < start));
}
$("pickup-start").addEventListener("change", showSkipped);
$("pickup-stories").addEventListener("input", (event) => {
  if (event.target.classList.contains("pickup-title")) {
    const k = [...$("pickup-stories").children].indexOf(event.target.closest(".pickup-story"));
    const option = $("pickup-start").options[k];
    if (option) option.textContent = `${k + 1}. ${event.target.value || "(no title)"}`;
  }
});
$("pickup-add").addEventListener("click", () => {
  $("pickup-stories").append(pickupStory({ title: "", detail: "Do: \nFiles: \nDone when: " }));
  numberStories();
});

function pickupThinking(value = "") {
  const m = models.find((x) => x.id === $("pickup-model").value);
  const levels = (m?.thinking || []).filter((t) => t.where === "both" || t.where === "advanced");
  $("pickup-thinking-field").hidden = !levels.length;
  const select = $("pickup-thinking");
  select.innerHTML = "";
  for (const t of levels) select.add(new Option(leastLabel(t.label, true), t.id));
  if (levels.some((t) => t.id === value)) select.value = value;
}
$("pickup-model").addEventListener("change", () => pickupThinking());

function pickupError(text) {
  $("pickup-error").textContent = text || "";
  $("pickup-error").hidden = !text;
}

async function openPickup(task) {
  showError("");
  if (!models.length) await loadModels();
  let data;
  try {
    data = await api(`api/tasks/${task.id}/stories`);
  } catch (err) {
    return showError(err.message);
  }
  pickingUp = { task, worktreeThere: data.worktree_there };
  pickupError("");
  $("pickup-worktree-note").hidden = data.worktree_there;
  const list = $("pickup-stories");
  list.innerHTML = "";
  data.stories.forEach((x, k) => list.append(pickupStory(x, k)));
  const select = $("pickup-model");
  select.innerHTML = "";
  for (const m of models) select.add(new Option(m.name, m.id));
  select.value = models.some((m) => m.id === task.model) ? task.model : models[0]?.id || "";
  pickupThinking(task.thinking);
  $("pickup-limit").value = task.story_minutes || storyDefault;
  $("pickup-start").value = "";
  numberStories();
  $("pickup-start").value = String(data.worktree_there ? data.start_at : 1);
  showSkipped();
  $("pickup-dialog").showModal();
}

$("pickup-cancel").addEventListener("click", () => { $("pickup-dialog").close(); pickingUp = null; });

$("pickup-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!pickingUp) return;
  const stories = [...$("pickup-stories").children].map((box) => ({
    title: box.querySelector(".pickup-title").value.trim(), detail: box.querySelector(".pickup-detail").value.trim(),
  }));
  const body = {
    stories, start_at: Number($("pickup-start").value) || 1, model: $("pickup-model").value,
    thinking: $("pickup-thinking-field").hidden ? "" : $("pickup-thinking").value,
    story_minutes: minutes("pickup-limit", storyDefault),
  };
  try {
    await api(`api/tasks/${pickingUp.task.id}/pickup`, "POST", body);
  } catch (err) {
    return pickupError(err.message);
  }
  $("pickup-dialog").close();
  pickingUp = null;
  await refresh();
});
