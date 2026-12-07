// The Ask tab: pick a model, ask, and watch the answer being written. Asking again carries the conversation on;
// "New conversation" starts a fresh one. The address is #ask/<conversation>, so History can open one here.
// Standard and Advanced are the same form; Advanced adds more Thinking levels (#ask/advanced/<conversation>).

import { render } from "./markdown.js";
import { refreshStatus } from "./status.js";
import { mmss, setClock } from "./clock.js";
import { fillConvId } from "./conv-id.js";
import { fillStories } from "./story-view.js";
import { followThinking, keepPlace, setHTML, setText } from "./live.js";
import { fillResearchThinking } from "./research.js";
import { pick } from "./picker.js";
import { connectEditor, editorHasDraft, editorPath, openEditor, setEditorBusy } from "./editor.js";

const form = document.getElementById("ask-form");
const modelSelect = document.getElementById("model");
const modelNote = document.getElementById("model-note");
const thinkingField = document.getElementById("thinking-field");
const thinkingSelect = document.getElementById("thinking");
const canEdit = document.getElementById("can-edit");
const canRun = document.getElementById("can-run");
const useWorktree = document.getElementById("use-worktree");
const limitMinutes = document.getElementById("limit-minutes");
limitMinutes.value = localStorage.getItem("codeai-limit-minutes") || "20";
limitMinutes.addEventListener("change", () => {
  const n = Math.round(Number(limitMinutes.value));
  limitMinutes.value = n >= 1 && n <= 240 ? n : 20;
  localStorage.setItem("codeai-limit-minutes", limitMinutes.value);
});
// Time per story (split): its own number, 20 by default, remembered.
const storyMinutes = document.getElementById("story-minutes");
let storyDefault = 20;   // (the setting's: GET api/models)
const storyTime = () => { const n = Math.round(Number(storyMinutes.value)); return n >= 1 && n <= 240 ? n : storyDefault; };
storyMinutes.value = localStorage.getItem("codeai-story-minutes") || "20";
storyMinutes.addEventListener("change", () => {
  storyMinutes.value = storyTime();
  localStorage.setItem("codeai-story-minutes", storyMinutes.value);
});
const prompt = document.getElementById("prompt");
const promptLabel = document.getElementById("prompt-label");
const promptError = document.getElementById("prompt-error");
const askButton = document.getElementById("ask-button");
const newButton = document.getElementById("new-button");
const stopButton = document.getElementById("stop-button");
const chat = document.getElementById("ask-chat");
const thread = document.getElementById("thread");
const title = document.getElementById("result-title");
const resultId = document.getElementById("result-id");   // the conversation's GUID

const POLL_MS = 400;
let models = [];
let conversation = "";   // the open conversation's id ("" = a new one)
let job = "";            // the question being answered now
let following = 0;       // bumps when we stop following, so an old poll loop ends
let mode = "standard";   // the sub-tab: standard or advanced
let workFolder = "";     // Work folder: its tools see only this folder ("" = all the allowed ones)

const tilde = (p) => (p || "").replace(/^\/Users\/[^/]+/, "~");
const folderName = (p) => (p || "").split("/").filter(Boolean).pop() || p;

function setWorkFolder(path) {
  workFolder = path || "";
  localStorage.setItem("codeai-work-folder", workFolder);
  const shown = document.getElementById("work-folder-shown");
  shown.textContent = workFolder ? tilde(workFolder) : "All your folders";
  shown.classList.toggle("muted", !workFolder);
  document.getElementById("work-folder-clear").hidden = !workFolder;
  // commands are fenced to one folder, so they need a work folder
  canRun.disabled = !workFolder;
  document.getElementById("can-run-note").textContent = workFolder
    ? "Lets it run its work to check it: scripts, tests, a build. In a sandbox: it can't delete your files, go online or use Git."
    : "Needs a work folder: commands are fenced into one folder.";
  showChecks();
  showWorktree();
}

// Work in a new worktree: with a work folder picked, the folder it'll make (made when you ask).
let worktreeOk = false;
async function showWorktree() {
  const box = document.getElementById("worktree-plan");
  worktreeOk = false;
  box.hidden = !useWorktree.checked;
  document.getElementById("worktree-name-field").hidden = !useWorktree.checked;
  if (box.hidden) return;
  box.classList.remove("problem");
  const path = document.getElementById("worktree-path"), branch = document.getElementById("worktree-branch");
  if (!workFolder) {
    path.textContent = "Pick a work folder: the worktree is made from its repo.";
    branch.textContent = "";
    return;
  }
  const asked = workFolder;
  path.textContent = "…";
  branch.textContent = "";
  const name = document.getElementById("worktree-name").value.trim();
  const res = await fetch(`api/worktree?folder=${encodeURIComponent(workFolder)}&name=${encodeURIComponent(name)}` +
    `&prompt=${encodeURIComponent(name ? "" : prompt.value.slice(0, 300))}`).catch(() => null);
  if (asked !== workFolder || !useWorktree.checked) return;
  const data = res ? await res.json().catch(() => ({})) : {};
  if (!res || !res.ok) {
    box.classList.add("problem");
    path.textContent = data.detail || "Can't reach the server.";
    return;
  }
  worktreeOk = true;
  path.textContent = tilde(data.path);
  branch.textContent = data.existing
    ? `Already there: it works in this worktree as it is (branch ${data.branch}).`
    : `New branch ${data.branch}, from ${data.from}. Made when you ask.`;
}
// the name (or, with none, the question's first words) picks the worktree: the preview follows them as you type
let nameTimer = 0;
const previewSoon = () => { clearTimeout(nameTimer); nameTimer = setTimeout(showWorktree, 400); };
document.getElementById("worktree-name").addEventListener("input", previewSoon);
prompt.addEventListener("input", () => { if (useWorktree.checked && !document.getElementById("worktree-name").value.trim()) previewSoon(); });
useWorktree.checked = localStorage.getItem("codeai-worktree") === "1";
useWorktree.addEventListener("change", () => {
  localStorage.setItem("codeai-worktree", useWorktree.checked ? "1" : "0");
  showWorktree();
});

// The checks it may run in this folder (set in Code AI's settings), so you know it can test its work.
async function showChecks() {
  const line = document.getElementById("work-checks");
  line.hidden = true;
  if (!workFolder) return;
  const asked = workFolder;
  const data = await fetch(`api/checks?folder=${encodeURIComponent(workFolder)}`).then((r) => r.json()).catch(() => null);
  if (asked !== workFolder || !data) return;
  if (!data.checks.length) return; // none named: with Can run commands it finds its own way to test
  line.textContent = `Checks set for this folder: ${data.checks.map((c) => c.name).join(", ")}.`;
  line.hidden = false;
}
setWorkFolder(localStorage.getItem("codeai-work-folder") || "");
connectEditor(() => workFolder);
document.getElementById("work-folder-choose").addEventListener("click", async () => {
  const path = await pick({ mode: "folder", start: workFolder });
  if (path) setWorkFolder(path);
});
document.getElementById("work-folder-clear").addEventListener("click", () => setWorkFolder(""));

// The address for a conversation in this sub-tab.
const address = (conv, inMode = mode) => `#ask${inMode === "advanced" ? "/advanced" : ""}${conv ? `/${conv}` : ""}`;

// ---------- models ----------

export async function loadModels() {
  const res = await fetch("api/models");
  const data = await res.json();
  models = data.models;
  storyDefault = data.story_minutes || 20;
  if (!localStorage.getItem("codeai-story-minutes")) storyMinutes.value = storyDefault;
  modelSelect.innerHTML = "";
  if (!models.length) {
    modelSelect.innerHTML = "<option>No models found</option>";
    modelNote.textContent = "Add one to server/settings.local.json, then restart.";
    askButton.disabled = true;
    return;
  }
  for (const m of models) modelSelect.add(new Option(m.name, m.id));
  const research = document.getElementById("research-model");
  research.innerHTML = "";
  for (const m of models) research.add(new Option(m.name, m.id));
  const savedResearch = localStorage.getItem("codeai-research-model");
  research.value = models.some((m) => m.id === savedResearch) ? savedResearch
    : (models.find((m) => /qwen3\.8/i.test(m.name)) || models[0]).id;   // (the best researcher in the tests)
  fillResearchThinking(document.getElementById("research-thinking"), models, research.value);
  const saved = localStorage.getItem("codeai-model");
  modelSelect.value = models.some((m) => m.id === saved) ? saved : data.default;
  showNote();
}

// The model's note, and its Thinking choices for this sub-tab (hidden for a model that has none). The choice is
// kept per model and sub-tab.
const thinkingKey = () => `codeai-thinking-${mode}-${modelSelect.value}`;

function showNote() {
  const m = models.find((x) => x.id === modelSelect.value);
  modelNote.textContent = m?.note || "";
  const levels = (m?.thinking || []).filter((t) => t.where === "both" || t.where === mode);
  thinkingField.hidden = !levels.length;
  thinkingSelect.innerHTML = "";
  for (const t of levels) thinkingSelect.add(new Option(t.label, t.id));
  const saved = localStorage.getItem(thinkingKey());
  if (levels.some((t) => t.id === saved)) thinkingSelect.value = saved;
}

modelSelect.addEventListener("change", () => {
  localStorage.setItem("codeai-model", modelSelect.value);
  showNote();
});

thinkingSelect.addEventListener("change", () => {
  localStorage.setItem(thinkingKey(), thinkingSelect.value);
});

// ---------- the conversation on screen ----------

// The settings a question was asked with (asking.py keeps them with it), folded away.
const SETTING_NAMES = { model: "Model", thinking: "Thinking", limit_minutes: "Time limit (min)",
  story_minutes: "Time per story (min)", can_edit: "Can change files",
  can_run: "Can run commands", folder: "Work folder", build_check: "Build and test", plan_first: "Plan first",
  plan_minutes: "Planning time (min)", research_model: "Research model", research_thinking: "Research thinking",
  one_conversation: "One conversation", worktree: "Worktree", editor_path: "Editor file", picked_up: "Picked up",
  story_thinking: "Thinking per story", loop_judge: "Loop check's second opinion", loop_judge_thinking: "Its thinking" };

function settingsEl(asked) {
  const box = document.createElement("details");
  box.className = "asked-settings";
  box.innerHTML = `<summary>Settings</summary><pre></pre>`;
  const show = (v) => (v && typeof v === "object" ? JSON.stringify(v) : v === true ? "yes" : v === false ? "no" : String(v));
  box.querySelector("pre").textContent = Object.entries(asked)
    .filter(([, v]) => v !== "" && v !== null && v !== undefined)
    .map(([k, v]) => `${SETTING_NAMES[k] || k}: ${show(v)}`).join("\n");
  return box;
}

function questionEl(text, from, edits, folder, runs, asked) {
  const el = document.createElement("div");
  el.className = "question";
  const tags = [from === "claude" ? "Claude asked" : "", folder ? `in ${folderName(folder)}` : "",
    edits ? "can change files" : "", runs ? "can run commands" : ""].filter(Boolean);
  if (tags.length) {
    const tag = document.createElement("span");
    tag.className = "from";
    tag.textContent = tags.join(" · ");
    el.append(tag);
  }
  el.append(text);
  if (asked) el.append(settingsEl(asked));
  return el;
}

// An answer: its thinking (folded away), the answer, and a line with the model, time and speed.
function answerEl() {
  const el = document.createElement("div");
  el.className = "answer-box";
  // (a stories run: the stories on the left, the one picked on the right; story-view.js. The whole run, as it always
  // was, is run-all: first in the box, so the lookups below find its parts, not the picked story's)
  el.innerHTML = `
    <div class="story-layout"><nav class="story-nav" hidden></nav><section class="story-main"><div class="run-all">
    <details class="thinking" hidden><summary><span class="live-dot" hidden></span><span class="thinking-label">Thinking</span></summary>
      <div class="thinking-text"></div></details>
    <details class="thinking steps" hidden><summary class="steps-label"></summary><ol class="steps-list"></ol></details>
    <details class="thinking loop-checks" hidden><summary class="loop-checks-label"></summary><ol class="loop-checks-list"></ol></details>
    <section class="plan-box" hidden><h3 class="plan-head"></h3><p class="plan-why muted small"></p>
      <div class="plan-now" hidden><div class="plan-now-title"></div><p class="plan-now-detail"></p></div>
      <details class="plan-all"><summary class="plan-all-label"></summary><ol class="plan-list"></ol></details></section>
    <div class="answer"></div>
    </div><div class="story-pane" hidden></div></section></div>
    <div class="changes" hidden>
      <details class="thinking"><summary class="changes-label"></summary><div class="changes-list"></div></details>
      <div class="changes-actions"><button type="button" class="button small-button undo-button">Undo these changes</button>
        <span class="undo-note muted small"></span></div>
    </div>
    <div class="answer-meta"></div>`;
  return el;
}

// Live answers are refilled every poll, under someone reading them: live.js keeps their place.
function fillAnswer(el, a, live) {
  const placed = keepPlace(el);
  fillParts(el, a, live);
  placed();
}

function fillParts(el, a, live) {
  const thinking = el.querySelector(".thinking");
  thinking.hidden = !(a.thinking || "").trim();
  const followed = followThinking(thinking, el.querySelector(".thinking-text"), !!live && a.status === "thinking",
    !live || a.status === "answering");
  setText(el.querySelector(".thinking-text"), a.thinking || "");
  followed();
  el.querySelector(".live-dot").hidden = !(live && a.status === "thinking");
  el.querySelector(".thinking-label").textContent = live && a.status === "thinking" ? "Thinking…" : "Thinking";
  showSteps(el, a.steps || [], live && a.status === "looking");
  showLoopChecks(el, a.loop_checks || []);
  const stories = !!(a.plan && a.plan.kind === "stories" && (a.plan.steps || []).length);
  showPlan(el, stories ? null : a.plan, live);   // (a stories run has its stories list instead)
  showChanges(el, a, live);
  const answer = el.querySelector(".answer");
  answer.classList.toggle("failed", a.status === "failed");
  const text = a.content ?? a.answer ?? "";
  if (live && !text) {
    const what = {
      waiting: a.ahead ? `Waiting: ${a.ahead} question${a.ahead > 1 ? "s" : ""} ahead of this one` : "Waiting…",
      loading: "Loading the model (20-60 seconds the first time)…",
      thinking: "Thinking before it answers…",
      looking: "Looking at your files…",
    }[a.status] || "Working…";
    setHTML(answer, `<div class="waiting-line"><span class="spinner"></span><span></span></div>`);
    answer.querySelector(".waiting-line span:last-child").textContent = what;
  } else {
    setHTML(answer, render(a.status === "failed" ? `Something went wrong: ${text || a.message}` : text));
  }
  const meta = el.querySelector(".answer-meta");
  const parts = [];
  if (a.model_name || (!live && a.model)) parts.push(a.model_name || a.model);
  const ticking = live && a.elapsed > 0 && ["thinking", "looking", "answering"].includes(a.status);
  if (!ticking && a.seconds) parts.push(mmss(a.seconds));
  if (a.per_second) parts.push(`${a.per_second} tokens/s`);
  if (a.status === "stopped") parts.push("stopped");
  meta.textContent = parts.join(" · ");
  if (ticking) {   // a clock that ticks every second: this part's time against the limit (and in all, in a plan)
    const clock = document.createElement("span");
    clock.className = "live-timer";
    const plan = a.plan && { phase: a.plan.phase, count: (a.plan.steps || []).length,
      step: (a.plan.steps || []).findIndex((x) => x.state === "working") + 1 };
    // (while planning or researching, its own Planning time; else the time limit)
    const limit = a.plan?.phase === "planning" && a.plan_limit ? a.plan_limit : a.limit;
    setClock(clock, { elapsed: a.elapsed, phase_elapsed: a.phase_elapsed, limit, plan, paused: a.paused });
    meta.prepend(clock, parts.length ? " · " : "");
  }
  if (a.message && a.status !== "failed" && a.status !== "stopped") {
    const note = document.createElement("span");
    note.className = "note-line";
    note.textContent = a.message;
    meta.append(note);
  }
  fillStories(el, a, live, { render, setHTML, setText, stepText, keepPlace, followThinking });
}

// What it looked at: one line per tool it used ("Read ~/Desktop/notes.txt: 40 lines").
const VERB = { list_files: "Listed", find_files: "Looked for", read_file: "Read", search: "Searched", open_editor: "Opened",
  delete_file: "Deleted", move_file: "Moved", restore_file: "Put back" };

export function stepText(s) {
  const a = s.arguments || {};
  const where = (a.path || "").replace(/^\/Users\/[^/]+/, "~");
  if (s.tool === "find_files") return `Looked for "${a.name}" in ${where}`;
  if (s.tool === "search") return `Searched ${where} for "${a.pattern}"`;
  if (s.tool === "finder") return `Asked the project's index before starting`;
  if (s.tool === "loop") return `Caught going round in circles`;
  if (s.tool === "loop_check") return `Second opinion on a repeated thought`;
  if (s.tool === "budget") return `Thinking budget`;
  if (s.tool === "retry") return `Tried a turn again`;
  if (s.tool === "cut") return `Out of turns`;
  if (s.tool === "clock") return `Time check`;
  if (s.tool === "needs_you") return `Stopped to ask you`;
  if (s.tool === "room") return `Made room in the conversation`;
  if (s.tool === "nothing") return `No file changed`;
  if (s.tool === "comments") return `Comment edits stopped`;
  if (s.tool === "tests_picked") return `Picked tests`;
  if (s.tool === "final_fix") return `Fix turn after the final check`;
  if (s.tool === "finder_search") return `Asked the project's index "${a.question || a.query || ""}"`;
  if (s.tool === "read_notes") return `Read its notes (${a.action || "list"}${a.turn ? `, turn ${a.turn}` : ""}${a.part ? ` ${a.part}` : ""}${a.query ? ` "${a.query}"` : ""})`;
  return `${VERB[s.tool] || s.tool} ${where}`;
}

function showSteps(el, steps, live) {
  const box = el.querySelector(".steps");
  box.hidden = !steps.length;
  if (!steps.length) return;
  el.querySelector(".steps-label").textContent =
    `${live ? "Looking at" : "Looked at"} ${steps.length} thing${steps.length > 1 ? "s" : ""}${live ? "…" : ""}`;
  const list = el.querySelector(".steps-list");
  const key = steps.length + ":" + JSON.stringify(steps[steps.length - 1]);
  if (list._key === key) return;
  list._key = key;
  list.innerHTML = "";
  for (const s of steps) {
    const li = document.createElement("li");
    li.textContent = `${stepText(s)}: ${s.summary}`;
    if (!s.ok) li.className = "step-failed";
    list.append(li);
  }
}

// The loop check's second opinions (jobs.py _second_opinion): when, the repeated line, the verdict and its reason,
// and the judge's own thinking, folded away.
function showLoopChecks(el, checks) {
  const box = el.querySelector(".loop-checks");
  box.hidden = !checks.length;
  if (!checks.length) return;
  // (early: no verdict, but too early in the task for the line count alone to call it a loop; it carried on)
  const loops = checks.filter((c) => c.verdict !== "progress" && !c.early).length;
  const early = checks.filter((c) => c.early).length;
  el.querySelector(".loop-checks-label").textContent =
    `Loop checks: ${checks.length} (${checks.length - loops - early} progress, ${loops} loop` +
    `${early ? `, ${early} too early` : ""})`;
  const key = JSON.stringify(checks.map((c) => c.n));
  const list = el.querySelector(".loop-checks-list");
  if (list._key === key) return;   // (live: redrawn only when there's a new one, so an open one stays open)
  list._key = key;
  list.innerHTML = "";
  for (const c of checks) {
    const li = document.createElement("li");
    li.className = c.verdict === "progress" || c.early ? "is-progress" : "is-loop";
    const verdict = c.verdict ? c.verdict.toUpperCase() : c.early ? "TOO EARLY (line count)" : "LOOP (line count)";
    li.innerHTML = `<span class="loop-verdict"></span> <span class="loop-reason"></span><span class="loop-line"></span>`;
    li.querySelector(".loop-verdict").textContent = `${c.minutes} min · ${verdict}`;
    li.querySelector(".loop-reason").textContent = c.reason || c.why || "";
    li.querySelector(".loop-line").textContent =
      `The line: "${c.line}" · ${c.by}${c.seconds ? `, ${c.seconds} s` : ""}${c.reason && c.why ? ` · ${c.why}` : ""}`;
    if (c.judge_thinking) {
      const more = document.createElement("details");
      more.innerHTML = `<summary>Its thinking</summary><pre></pre>`;
      more.querySelector("pre").textContent = c.judge_thinking;
      li.append(more);
    }
    list.append(li);
  }
}

// A conversation from the Task queue: the task as JSON (its settings, and how it went), with Copy.
function taskJsonEl(task) {
  const box = document.createElement("details");
  box.className = "thinking task-json";
  const r = task.result || {};
  box.innerHTML = `<summary></summary><pre class="task-json-text"></pre>
    <button type="button" class="button small-button">Copy JSON</button>`;
  box.querySelector("summary").textContent =
    `From the Task queue: ${r.state || "finished"}${r.minutes != null ? `, ${r.minutes} min` : ""} (JSON)`;
  const text = JSON.stringify(task, null, 2);
  box.querySelector("pre").textContent = text;
  const copy = box.querySelector("button");
  copy.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(text);
      copy.textContent = "Copied";
    } catch {
      const range = document.createRange();   // (no clipboard over plain http on a phone: select it to copy by hand)
      range.selectNodeContents(box.querySelector("pre"));
      getSelection().removeAllRanges();
      getSelection().addRange(range);
      copy.textContent = "Selected: copy it";
    }
    setTimeout(() => (copy.textContent = "Copy JSON"), 2500);
  });
  return box;
}

// The 20-minute rule's plan: each step and how it's going (waiting, working, done, out of time).
const PLAN_MARK = { waiting: "○", working: "▶", done: "✓", "out of time": "⏱", stopped: "■", failed: "✗" };
function showPlan(el, plan, live) {
  const box = el.querySelector(".plan-box");
  box.hidden = !plan;
  if (!plan) return;
  const steps = plan.steps || [];
  const doneCount = steps.filter((x) => x.state === "done").length;
  const working = steps.findIndex((x) => x.state === "working");
  const stories = plan.kind === "stories";
  const noun = stories ? "stories" : "steps";
  el.querySelector(".plan-head").textContent = stories ? (
    plan.phase === "planning" ? (live ? `Researching… (${plan.research})` : "Stories (not finished)")
    : plan.phase === "done" ? `Stories: all ${steps.length} done`
    : plan.phase === "unable" ? `Stories: stopped, ${doneCount} of ${steps.length} done`
    : plan.phase === "stopped" ? `Stories: you stopped it, ${doneCount} of ${steps.length} done`
    : `Stories: ${doneCount} of ${steps.length} done`)
    : plan.phase === "planning" ? (live ? "Making a plan…" : "Plan (not finished)")
    : plan.phase === "done" ? `Plan: all ${steps.length} steps done`
    : plan.phase === "unable" ? `Plan: stopped, ${doneCount} of ${steps.length} steps done`
    : plan.phase === "stopped" ? `Plan: you stopped it, ${doneCount} of ${steps.length} steps done`
    : working >= 0 && live ? `Plan: step ${working + 1} of ${steps.length}` : `Plan: ${doneCount} of ${steps.length} steps done`;
  el.querySelector(".plan-why").textContent = stories
    ? `${plan.size ? `Sized as a ${plan.size} job. ` : ""}Researched by ${plan.research}, done by ${plan.work}, in order: one that fails stops the run. The stories are the researcher's: read only.`
    : plan.first ? `Planned first, as asked: each step done fresh (up to ${plan.minutes || 20} minutes each).`
      : `It worked ${plan.minutes || 20} minutes without finishing, so it stopped, made this plan, and does each step fresh (${plan.minutes || 20} minutes each).`;
  // The story being worked on, on its own with what it's to do; the whole list folded under "All N stories", so the
  // list doesn't read as that story's own steps (the user, 2026-11-29).
  const now = el.querySelector(".plan-now");
  const current = stories && live && working >= 0 ? steps[working] : null;
  now.hidden = !current;
  if (current) {
    now.querySelector(".plan-now-title").textContent = `Now: story ${working + 1} of ${steps.length}: ${current.text}`;
    now.querySelector(".plan-now-detail").textContent = current.detail || "";
  }
  const all = el.querySelector(".plan-all");
  all.classList.toggle("plain", !current);   // (nothing being worked on: the list as it is, not folded)
  if (!current) all.open = true;
  const counts = {};
  for (const x of steps) counts[x.state] = (counts[x.state] || 0) + 1;
  el.querySelector(".plan-all-label").textContent = `All ${steps.length} ${noun} (` +
    Object.entries(counts).map(([k, v]) => `${v} ${k}`).join(", ") + ")";
  const list = el.querySelector(".plan-list");
  // (redrawn every update while it's live: the Details you opened stay open)
  const opened = new Set([...list.querySelectorAll(".plan-step")].map((li, i) =>
    li.querySelector(".plan-detail")?.open ? i : -1).filter((i) => i >= 0));
  list.innerHTML = "";
  for (const [i, x] of steps.entries()) {
    const li = document.createElement("li");
    li.className = `plan-step ${x.state.replace(/ /g, "-")}`;
    const mark = document.createElement("span");
    mark.className = "plan-mark";
    mark.textContent = PLAN_MARK[x.state] || "○";
    mark.title = x.state;
    const text = document.createElement("span");
    text.textContent = x.text;
    if (x.detail) {   // (a story: what to do, which files, done when, folded under its title)
      const more = document.createElement("details");
      more.className = "plan-detail";
      more.open = opened.has(i);
      more.innerHTML = "<summary>Details</summary><p></p>";
      more.querySelector("p").textContent = x.detail;
      text.append(more);
    }
    li.append(mark, text);
    list.append(li);
  }
}

// The files an answer changed: each one's changes (a diff), and Undo.
function showChanges(el, a, live) {
  const files = a.changes || [];
  const box = el.querySelector(".changes");
  box.hidden = !files.length;
  if (!files.length) return;
  const tilde = (p) => p.replace(/^\/Users\/[^/]+/, "~");
  el.querySelector(".changes-label").textContent =
    `${a.undone ? "Undone: changed" : "Changed"} ${files.length} file${files.length > 1 ? "s" : ""}`;
  setHTML(el.querySelector(".changes-list"), files
    .map((f) => {
      const tags = [f.moved_to ? "moved" : f.deleted ? "deleted" : f.moved_from ? "moved here" : f.existed ? "" : "new",
        f.runnable ? "made runnable" : ""].filter(Boolean).join(", ");
      const head = `**${tilde(f.path)}**${tags ? ` (${tags})` : ""}`;
      return render(f.diff ? `${head}\n\n\`\`\`diff\n${f.diff}\n\`\`\`` : head);
    })
    .join(""));
  const undo = el.querySelector(".undo-button");
  undo.hidden = live || !!a.undone;
  el.querySelector(".undo-note").textContent = a.undone ? (a.undo_notes || []).join(" ") || "Put back as they were." : "";
}

thread.addEventListener("click", async (event) => {
  const button = event.target.closest(".undo-button");
  if (!button) return;
  const el = button.closest(".answer-box");
  const note = el.querySelector(".undo-note");
  if (!button.dataset.sure) {
    button.dataset.sure = "1";
    button.textContent = "Yes, put the files back";
    note.textContent = "This puts every file this answer changed back as it was (new files are removed, deleted ones come back).";
    return;
  }
  button.disabled = true;
  const res = await fetch(`api/history/${conversation}/undo/${el.dataset.index}`, { method: "POST" });
  const data = await res.json();
  button.disabled = false;
  if (!res.ok) {
    note.textContent = data.detail || "That didn't work.";
    return;
  }
  button.hidden = true;
  el.querySelector(".changes-label").textContent = el.querySelector(".changes-label").textContent.replace(/^Changed/, "Undone: changed");
  note.textContent = data.notes.join(" ");
});

// The stories list beside the prompt (story-view.js puts it there): gone with the conversation it was for.
function clearSide() {
  const side = document.getElementById("thread-side");
  side.replaceChildren();
  side.hidden = true;
  side.parentElement.classList.remove("has-side");
}

function clearThread(text = "Your answer will show up here.") {
  clearSide();
  thread.innerHTML = "";
  const p = document.createElement("p");
  p.className = "empty muted";
  p.textContent = text;
  thread.append(p);
}

function showConversationState() {
  newButton.hidden = !conversation;
  showForm();
  fillConvId(resultId, conversation);
  // the Ask tab goes back to this conversation (from History or Settings)
  document.querySelector('.tab[data-view="ask"]').href = address(conversation);
  // switching sub-tab keeps the conversation
  document.querySelectorAll("#view-ask [data-subview]").forEach((el) => (el.href = address(conversation, el.dataset.subview)));
  promptLabel.textContent = conversation ? "Ask a follow-up" : "Question";
}

// ---------- asking and following an answer ----------

function setBusy(busy) {
  askButton.disabled = busy;
  askButton.textContent = busy ? "Answering…" : "Ask";
  stopButton.hidden = !busy;
  setEditorBusy(busy);
}

async function follow(jobId, el) {
  job = jobId;
  const mine = ++following;
  setBusy(true);
  let shownFile = editorPath(workFolder);
  while (mine === following) {
    let a;
    try {
      const res = await fetch(`api/jobs/${jobId}`);
      if (!res.ok) break;
      a = await res.json();
    } catch {
      await new Promise((r) => setTimeout(r, 2000));
      continue;
    }
    if (mine !== following) return;
    a.model_name = models.find((m) => m.id === a.model)?.name;
    fillAnswer(el, a, true);
    if (a.editor_path && a.editor_path !== shownFile) {
      shownFile = a.editor_path;
      await openEditor(shownFile);
      if (mine !== following) return;
    }
    if (!["waiting", "loading", "thinking", "looking", "answering", "checking"].includes(a.status)) break;
    await new Promise((r) => setTimeout(r, POLL_MS));
  }
  if (mine !== following) return;
  job = "";
  setBusy(false);
  refreshStatus();
  // the answer is saved now: find its place in the conversation (for Undo) and show it as saved
  const conv = await fetch(`api/history/${conversation}`).then((r) => (r.ok ? r.json() : null)).catch(() => null);
  if (conv && mine === following) {
    const index = conv.messages.length - 1;
    el.dataset.index = index;
    if (conv.messages[index]?.role === "assistant") fillAnswer(el, conv.messages[index], false);
  }
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (askButton.disabled) return;
  const text = prompt.value.trim();
  promptError.hidden = true;
  if (!text) {
    promptError.textContent = "Type a question first.";
    promptError.hidden = false;
    return;
  }
  if (mode === "advanced" && useWorktree.checked && !worktreeOk) {
    promptError.textContent = workFolder ? "That folder can't have a worktree (see under Work folder)." :
      "Pick a work folder for the worktree to be made from.";
    promptError.hidden = false;
    return;
  }
  if (editorHasDraft()) {
    promptError.textContent = "Save or discard your edits before asking.";
    promptError.hidden = false;
    return;
  }
  askButton.disabled = true;
  const making = mode === "advanced" && useWorktree.checked;
  askButton.innerHTML = `<span class="button-spinner" aria-hidden="true"></span><span></span>`;
  askButton.lastChild.textContent = making ? "Making the worktree…" : "Sending…";
  const unsent = () => { askButton.textContent = "Ask"; askButton.disabled = false; setEditorBusy(false); };
  setEditorBusy(true);
  let res;
  try {
    res = await fetch("api/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        prompt: text, model: modelSelect.value, thinking: thinkingField.hidden ? "" : thinkingSelect.value,
        can_edit: canEdit.checked, can_run: canRun.checked && !!workFolder,
        folder: workFolder, conversation, editor_path: editorPath(workFolder),
        // (a follow-up too: the switch on means this question works in the worktree, and the conversation after it)
        worktree: mode === "advanced" && useWorktree.checked,
        worktree_name: document.getElementById("worktree-name").value.trim(),
        limit_minutes: mode === "advanced" ? Number(limitMinutes.value) || 20 : 20,
        story_minutes: splitting() ? storyTime() : 0,
        plan_first: mode === "advanced" && !splitting() && document.getElementById("plan-first").checked,
        plan_minutes: planTimeUsed() ? Number(document.getElementById("plan-minutes").value) || 8 : 0,
        research_model: splitting() ? document.getElementById("research-model").value : "",
        research_thinking: splitting() ? document.getElementById("research-thinking").value : "",
        one_conversation: splitting() && oneConversation.checked,
        build_check: mode !== "advanced" || document.getElementById("build-check").checked,
      }),
    });
  } catch {
    promptError.textContent = "Can't reach the server.";
    promptError.hidden = false;
    unsent();
    return;
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    promptError.textContent = data.detail || "That didn't work.";
    promptError.hidden = false;
    unsent();
    return;
  }
  if (!conversation) {
    thread.innerHTML = "";
    title.textContent = text;
  }
  conversation = data.conversation;
  if (data.worktree) {   // made: this conversation works in it from now on
    useWorktree.checked = false;
    localStorage.setItem("codeai-worktree", "0");
    setWorkFolder(data.worktree.work);
  }
  history.replaceState(null, "", address(conversation));
  showConversationState();
  prompt.value = "";
  thread.append(questionEl(text, "you", canEdit.checked, workFolder, canRun.checked && !!workFolder));
  const el = answerEl();
  thread.append(el);
  if (!chat.hidden) {
    if (matchMedia("(max-width: 799px)").matches) {
      thread.lastElementChild.previousElementSibling.scrollIntoView({ behavior: "smooth" });
    } else {
      chat.scrollTop = chat.scrollHeight;
    }
  }
  follow(data.job, el);
  refreshStatus();
});

prompt.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) form.requestSubmit();
});

stopButton.addEventListener("click", async () => {
  if (!job) return;
  stopButton.disabled = true;
  await fetch(`api/queue/${job}`, { method: "DELETE" });
  stopButton.disabled = false;
});

newButton.addEventListener("click", () => {
  location.hash = address("");
});

// ---------- opening a conversation (from History, or a reload) ----------

// Hide settings: the form on the left goes, so an open conversation (its stories and log) has the whole width. Remembered
// (the user, 2026-11-29). With no conversation open the form always shows: there'd be nothing else.
const formToggle = document.getElementById("form-toggle");
let formHidden = localStorage.getItem("codeai-hide-form") === "1";
function showForm() {
  const hidden = formHidden && !!conversation;
  document.getElementById("view-ask").classList.toggle("form-hidden", hidden);
  // (on a phone, an open conversation comes first and the form after it, to ask a follow-up: app.css)
  document.getElementById("view-ask").classList.toggle("has-conversation", !!conversation);
  formToggle.hidden = !conversation;
  formToggle.textContent = hidden ? "Show settings" : "Hide settings";
  formToggle.setAttribute("aria-expanded", String(!hidden));
}
formToggle.addEventListener("click", () => {
  formHidden = !formHidden;
  localStorage.setItem("codeai-hide-form", formHidden ? "1" : "0");
  showForm();
  if (!formHidden && matchMedia("(max-width: 799px)").matches) form.scrollIntoView();
});

// Advanced shows more: its extra Thinking levels, the Time limit and Work in a new worktree. On Standard those are
// hidden, and a question gets the default limit (20 minutes) and no worktree.
function showAdvanced() {
  document.querySelectorAll("#ask-form .advanced-only").forEach((el) => (el.hidden = mode !== "advanced"));
  showSplit();
}

// Split research and work (Advanced): the research model's picker shows, and Model becomes the working model.
const splitBox = document.getElementById("split");
const splitting = () => mode === "advanced" && splitBox.checked;
function showSplit() {
  document.getElementById("split-models").hidden = !splitting();
  // (split: each story's time instead of the time limit)
  document.getElementById("limit-field").hidden = mode !== "advanced" || splitting();
  document.getElementById("story-minutes-field").hidden = !splitting();
  // (research always comes first when split: Plan first isn't needed then)
  document.getElementById("plan-first-field").hidden = mode !== "advanced" || splitting();
  showPlanTime();
  modelSelect.closest(".field").querySelector(".label").textContent = splitting() ? "Working model" : "Model";
}
splitBox.checked = localStorage.getItem("codeai-split") === "1";
splitBox.addEventListener("change", () => { localStorage.setItem("codeai-split", splitBox.checked ? "1" : "0"); showSplit(); });
document.getElementById("research-model").addEventListener("change", (e) => {
  localStorage.setItem("codeai-research-model", e.target.value);
  fillResearchThinking(document.getElementById("research-thinking"), models, e.target.value);
});
document.getElementById("research-thinking").addEventListener("change", (e) => localStorage.setItem(
  `codeai-research-thinking-${document.getElementById("research-model").value}`, e.target.value));
const oneConversation = document.getElementById("one-conversation");
oneConversation.checked = localStorage.getItem("codeai-one-conversation") === "1";
oneConversation.addEventListener("change", () =>
  localStorage.setItem("codeai-one-conversation", oneConversation.checked ? "1" : "0"));

// Can change files: on by default on Advanced (the user, 2026-11-28), off on Standard; each remembers your choice.
function showCanEdit() {
  const saved = localStorage.getItem(`codeai-can-edit-${mode}`);
  canEdit.checked = saved === null ? mode === "advanced" : saved === "1";
}
canEdit.addEventListener("change", () => localStorage.setItem(`codeai-can-edit-${mode}`, canEdit.checked ? "1" : "0"));
// Build and test to check its work (Advanced): remembered; on unless you turn it off
// Planning time: only with Split research and work or Plan first on (else a plan over the time limit gets the limit)
const planTimeUsed = () => mode === "advanced" && (splitting() || document.getElementById("plan-first").checked);
function showPlanTime() {
  document.getElementById("plan-limit-field").hidden = !planTimeUsed();
}
document.getElementById("plan-first").addEventListener("change", showPlanTime);
const planMinutes = document.getElementById("plan-minutes");
planMinutes.value = localStorage.getItem("codeai-plan-minutes") || "8";
planMinutes.addEventListener("change", () => {
  const n = Math.round(Number(planMinutes.value));
  planMinutes.value = n >= 1 && n <= 240 ? n : 8;
  localStorage.setItem("codeai-plan-minutes", planMinutes.value);
});
const buildCheck = document.getElementById("build-check");
buildCheck.checked = localStorage.getItem("codeai-build-check") !== "0";
buildCheck.addEventListener("change", () => localStorage.setItem("codeai-build-check", buildCheck.checked ? "1" : "0"));
showCanEdit();

function setMode(next) {
  showAdvanced();
  if (next === mode) return;
  mode = next;
  localStorage.setItem("codeai-ask-mode", mode);   // (the Working now bar opens a conversation on the tab you use)
  showAdvanced();
  showCanEdit();
  document.querySelectorAll("#view-ask [data-subview]").forEach((el) => {
    if (el.dataset.subview === mode) el.setAttribute("aria-current", "page");
    else el.removeAttribute("aria-current");
  });
  showNote();
  showConversationState();
}

// parts: what follows #ask/ in the address: ["advanced", conversation], ["watch", conversation] or [conversation].
// Opening Ask (on the phone, say) while a question is being answered: that conversation, live, as on the computer.
// Only when the page is first opened: New conversation afterwards stays new.
let firstOpen = true;

export async function showAsk(parts = []) {
  // #ask/watch/<conversation> (the Task queue's Watch): only the conversation's log, no form to ask or edit
  const watching = parts[0] === "watch";
  document.getElementById("view-ask").classList.toggle("watching", watching);
  if (watching) parts = parts.slice(1);
  const advanced = parts[0] === "advanced";
  setMode(advanced ? "advanced" : "standard");
  const convId = (advanced ? parts[1] : parts[0]) || "";
  if (firstOpen) {
    firstOpen = false;
    if (!convId) {
      const list = await fetch("api/queue").then((r) => r.json()).catch(() => []);
      const now = Array.isArray(list) && (list.find((j) => j.conversation && j.status !== "waiting") ||
                                          list.find((j) => j.conversation));
      if (now) {
        location.replace(address(now.conversation));   // (its hashchange opens it)
        return;
      }
    }
  }
  // (Watch always loads it again: a carried-on task shares its conversation with the task before, so the same id
  // can have a new turn running that the page doesn't show yet)
  if (convId === conversation && !watching) return;
  following++;
  job = "";
  setBusy(false);
  conversation = "";
  title.textContent = "Answer";
  if (!convId) {
    clearThread();
    showConversationState();
    return;
  }
  clearThread("Loading…");
  const res = await fetch(`api/history/${convId}`);
  if (!res.ok) {
    clearThread("That conversation is gone. Ask something new.");
    showConversationState();
    return;
  }
  const conv = await res.json();
  conversation = conv.id;
  title.textContent = conv.title;
  clearSide();
  thread.innerHTML = "";
  // Watch, with earlier turns (a carried-on task, the user, 2026-12-02): they're folded away at the top, so the turn
  // being watched (the last question, and its answer) is what shows
  const lastAsked = conv.messages.map((m) => m.role).lastIndexOf("user");
  let into = thread;
  if (watching && lastAsked > 0) {
    const fold = document.createElement("details");
    fold.className = "earlier-turns";
    const turns = conv.messages.slice(0, lastAsked).filter((m) => m.role === "user").length;
    fold.innerHTML = `<summary>Earlier turn${turns === 1 ? "" : "s"} (${turns}): what it was asked and did before</summary>`;
    thread.append(fold);
    into = fold;
  }
  if (conv.task) into.append(taskJsonEl(conv.task));   // (a finished task's record: with the turns it came from)
  let lastQuestionEl = null;
  conv.messages.forEach((m, i) => {
    const where = i < lastAsked ? into : thread;
    if (m.role === "user") {
      const q = questionEl(m.content, m.from, m.can_edit, m.folder, m.can_run, m.settings);
      where.append(q);
      if (i === lastAsked) lastQuestionEl = q;
    } else {
      const el = answerEl();
      el.dataset.index = i;
      fillAnswer(el, m, false);
      where.append(el);
    }
  });
  // carrying a conversation on keeps its work folder (the one its last question had)
  const lastQuestion = [...conv.messages].reverse().find((m) => m.role === "user");
  if (lastQuestion && "folder" in lastQuestion) setWorkFolder(lastQuestion.folder);
  if (conv.job) {
    const el = answerEl();
    thread.append(el);
    follow(conv.job, el);
  }
  if (watching && lastAsked > 0) lastQuestionEl?.scrollIntoView({ block: "start" });
  if (models.some((m) => m.id === conv.model)) {
    modelSelect.value = conv.model;
    showNote();
  }
  showConversationState();
}
