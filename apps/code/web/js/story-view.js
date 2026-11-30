// A stories run (research, then stories), side by side (the user, 2026-11-29: "everything's just stacked on top of
// each other"): on the left every story (✓ ▶ ○), with Research before them and After the stories (the final check)
// after; on the right the one picked, with what it was to do, its closing note or what went wrong, its part of the
// log, and its own thinking, steps and loop checks. "Whole log" shows the run as it was before, all of it.
// While it runs, the story being worked on is shown, until you pick another one.
//
// Each story's own thinking and steps: the plan keeps where each began in the run's (jobs.py: steps_at,
// thinking_at, and after_steps_at for the final check). Runs before that show the rest without them.

const MARK = { waiting: "○", working: "▶", done: "✓", "out of time": "⏱", stopped: "■", failed: "✗" };
const WORK_HEAD = "\n---\n**Work (";
const FINAL_HEAD = "\n---\n**Final check";
const STORY_HEAD = /\n---\n\*\*Story (\d+) of \d+:\*\*[^\n]*\n/g;

// The answer in parts: the research (before the work), each story's log, and what came after the stories.
function sections(text) {
  text = text || "";
  const work = text.indexOf(WORK_HEAD);
  const final = text.indexOf(FINAL_HEAD);
  const out = { research: work >= 0 ? text.slice(0, work) : text, stories: {}, after: final >= 0 ? text.slice(final) : "" };
  const heads = [...text.matchAll(STORY_HEAD)];
  heads.forEach((h, i) => {
    const end = i + 1 < heads.length ? heads[i + 1].index : final >= 0 && final > h.index ? final : text.length;
    const n = Number(h[1]);
    out.stories[n] = (out.stories[n] || "") + text.slice(h.index + h[0].length, end);
  });
  return out;
}

// Where a story's (or the research's, or the after part's) steps and thinking are: [from, to) in the run's lists.
function ranges(plan, a) {
  const steps = plan.steps || [];
  const started = steps.map((x, i) => ({ i, steps: x.steps_at, thinking: x.thinking_at }))
    .filter((x) => x.steps != null);
  const endSteps = plan.after_steps_at ?? (a.steps || []).length;
  const endThinking = plan.after_thinking_at ?? (a.thinking || "").length;
  const out = {};
  started.forEach((x, k) => {
    const next = started[k + 1];
    out[x.i] = { steps: [x.steps, next ? next.steps : endSteps], thinking: [x.thinking, next ? next.thinking : endThinking] };
  });
  if (started.length) {
    out.research = { steps: [0, started[0].steps], thinking: [0, started[0].thinking] };
    if (plan.after_steps_at != null) {
      out.after = { steps: [plan.after_steps_at, (a.steps || []).length],
        thinking: [plan.after_thinking_at ?? endThinking, (a.thinking || "").length] };
    }
  }
  return out;
}

function navItem(key, mark, label, state) {
  const b = document.createElement("button");
  b.type = "button";
  b.className = `story-nav-item ${state || ""}`.trim();
  b.dataset.key = key;
  b.innerHTML = `<span class="story-nav-mark"></span><span class="story-nav-label"></span>`;
  b.querySelector(".story-nav-mark").textContent = mark;
  b.querySelector(".story-nav-label").textContent = label;
  return b;
}

// The right side for one part: built once when picked, then filled on every update (so what you opened stays open).
function buildPane(pane) {
  pane.innerHTML = `
    <h3 class="sv-head"><span class="sv-chip"></span><span class="sv-title"></span></h3>
    <p class="sv-budget muted small" hidden></p>
    <div class="sv-block sv-todo" hidden><div class="sv-label">What to do</div><p class="sv-text"></p></div>
    <div class="sv-block sv-result" hidden><div class="sv-label"></div><p class="sv-text"></p></div>
    <details class="sv-fold sv-thinking" hidden><summary><span class="live-dot" hidden></span><span class="sv-thinking-label"></span></summary>
      <div class="thinking-text"></div></details>
    <details class="sv-fold sv-steps" hidden><summary class="sv-steps-label"></summary><ol class="steps-list"></ol></details>
    <details class="sv-fold sv-loops" hidden><summary class="sv-loops-label"></summary><ol class="loop-checks-list"></ol></details>
    <div class="sv-block sv-log" hidden><div class="sv-label">Its log</div><div class="answer sv-log-text"></div></div>
    <p class="sv-empty muted" hidden></p>`;
}

function fillPane(pane, part, h) {
  const q = (s) => pane.querySelector(s);
  q(".sv-chip").textContent = part.chip || "";
  q(".sv-chip").className = `sv-chip ${(part.state || "").replace(/ /g, "-")}`;
  q(".sv-title").textContent = part.title;
  q(".sv-budget").hidden = !part.budget;
  q(".sv-budget").textContent = part.budget ? `Thinking budget: ${part.budget}` : "";
  q(".sv-todo").hidden = !part.todo;
  q(".sv-todo .sv-text").textContent = part.todo || "";
  q(".sv-result").hidden = !part.result;
  q(".sv-result").classList.toggle("is-bad", !!part.bad);
  q(".sv-result .sv-label").textContent = part.resultLabel || "";
  q(".sv-result .sv-text").textContent = part.result || "";
  // its own thinking, steps and loop checks
  const thinking = q(".sv-thinking");
  thinking.hidden = !part.thinking?.trim();
  q(".sv-thinking .thinking-text").textContent = part.thinking || "";
  q(".sv-thinking .live-dot").hidden = !part.thinkingLive;
  q(".sv-thinking-label").textContent = part.thinkingLive ? "Its thinking…" : "Its thinking";
  const steps = part.steps || [];
  q(".sv-steps").hidden = !steps.length;
  q(".sv-steps-label").textContent = `Looked at and did ${steps.length} thing${steps.length === 1 ? "" : "s"}`;
  const list = q(".sv-steps .steps-list");
  const stepKey = steps.length + ":" + (steps[steps.length - 1]?.summary || "");
  if (list._key !== stepKey) {
    list._key = stepKey;
    list.innerHTML = "";
    for (const s of steps) {
      const li = document.createElement("li");
      li.textContent = `${h.stepText(s)}: ${s.summary}`;
      if (!s.ok) li.className = "step-failed";
      list.append(li);
    }
  }
  const loops = part.loops || [];
  q(".sv-loops").hidden = !loops.length;
  q(".sv-loops-label").textContent = `Loop checks: ${loops.length} (${loops.filter((c) => c.verdict === "progress").length} progress)`;
  const ll = q(".sv-loops .loop-checks-list");
  const loopKey = loops.map((c) => c.n).join(",");
  if (ll._key !== loopKey) {
    ll._key = loopKey;
    ll.innerHTML = "";
    for (const c of loops) {
      const li = document.createElement("li");
      li.className = c.verdict === "progress" ? "is-progress" : "is-loop";
      li.innerHTML = `<span class="loop-verdict"></span> <span class="loop-reason"></span><span class="loop-line"></span>`;
      li.querySelector(".loop-verdict").textContent = `${c.minutes} min · ${c.verdict ? c.verdict.toUpperCase() : "LOOP (line count)"}`;
      li.querySelector(".loop-reason").textContent = c.reason || c.why || "";
      li.querySelector(".loop-line").textContent = `The line: "${c.line}"`;
      ll.append(li);
    }
  }
  const log = (part.log || "").trim().replace(/^-{3,}\s*/, "")   // (its own heading's rule: not needed here)
    .replace(/^\*Thinking budget:[^\n]*\*\s*/, "");                   // (shown above it already)
  q(".sv-log").hidden = !log;
  h.setHTML(q(".sv-log-text"), log ? h.render(log) : "");
  const empty = !part.todo && !part.result && !log && !part.thinking?.trim() && !steps.length;
  q(".sv-empty").hidden = !empty;
  q(".sv-empty").textContent = part.emptyText || "Nothing here yet.";
}

const RESULT_LABEL = { done: "Its closing note", failed: "What went wrong", "out of time": "What went wrong",
  stopped: "Where it stopped" };

// The parts of the run: { key: {title, chip, state, todo, budget, result, ...} }.
function parts(a, live) {
  const plan = a.plan;
  const steps = plan.steps || [];
  const text = a.content ?? a.answer ?? "";
  const sec = sections(text);
  const at = ranges(plan, a);
  const slice = (r) => (r ? { steps: (a.steps || []).slice(...r.steps), thinking: (a.thinking || "").slice(...r.thinking),
    loops: (a.loop_checks || []).filter((c) => c.steps_at >= r.steps[0] && c.steps_at < r.steps[1]) } : {});
  const out = {};
  out.research = { title: plan.phase === "planning" ? "Researching…" : "Research: the stories as written",
    chip: plan.research || "", log: sec.research, ...slice(at.research),
    thinkingLive: live && plan.phase === "planning" && a.status === "thinking",
    emptyText: "Picked up from earlier research: its stories are on the left." };
  steps.forEach((x, i) => {
    const bad = ["failed", "out of time"].includes(x.state);
    out[`s${i + 1}`] = {
      title: `Story ${i + 1} of ${steps.length}: ${x.text}`, chip: x.state, state: x.state, todo: x.detail,
      budget: x.budget, result: bad ? x.report || x.note : x.note || (x.state === "stopped" ? x.report : ""),
      resultLabel: RESULT_LABEL[x.state] || "Its note", bad, log: sec.stories[i + 1], ...slice(at[i]),
      thinkingLive: live && x.state === "working" && a.status === "thinking",
      emptyText: x.state === "waiting" ? "Not started yet." : "Done before, in an earlier run.",
    };
  });
  if (sec.after || at.after) {
    const fc = a.final_check;
    out.after = { title: "After the stories: the final check", chip: fc ? (fc.passed ? "passed" : "failed") : "",
      state: fc ? (fc.passed ? "done" : "failed") : "", log: sec.after, ...slice(at.after),
      thinkingLive: live && !!at.after && a.status === "thinking" };
  }
  return out;
}

// Wide enough (the Watch view, a big window): the stories list goes up beside the prompt, at the top of the
// conversation, and stays in sight while you scroll (the user, 2026-11-29). Narrow (a phone, or the Ask tab beside its
// form): it stays in the answer, a row to swipe. Only the conversation's last stories answer gets the side.
const SIDE_WIDTH = 900;
function placeNav(el, nav, on) {
  const side = document.getElementById("thread-side");
  const wrap = side?.parentElement;
  const thread = el.closest(".thread");
  const last = thread && [...thread.querySelectorAll(".answer-box.has-stories")].pop() === el;
  const wide = wrap && wrap.clientWidth >= SIDE_WIDTH;
  const outside = !!(on && side && last && wide);
  if (outside && nav.parentElement !== side) side.replaceChildren(nav);
  if (!outside && nav.parentElement === side) el.querySelector(".story-layout").prepend(nav);
  el.querySelector(".story-layout").classList.toggle("nav-out", outside);
  if (side && (outside || side.firstChild === null)) {
    side.hidden = !outside;
    wrap.classList.toggle("has-side", outside);
  }
}

// el: the answer box. Returns true when it's a stories run (shown side by side), else false (the usual view).
export function fillStories(el, a, live, h) {
  const layout = el.querySelector(".story-layout");
  const plan = a.plan;
  const on = !!(plan && plan.kind === "stories" && (plan.steps || []).length);
  el.classList.toggle("has-stories", on);
  layout.classList.toggle("is-on", on);
  const nav = (el._nav ||= layout.querySelector(".story-nav"));   // (it may live beside the prompt: placeNav)
  const pane = layout.querySelector(".story-pane");
  const all = layout.querySelector(".run-all");
  nav.hidden = !on;
  placeNav(el, nav, on);
  if (!el.isConnected) requestAnimationFrame(() => placeNav(el, nav, on));   // (filled before it's on the page)
  if (!on) {
    pane.hidden = true;
    all.hidden = false;
    return false;
  }
  const p = parts(a, live);
  const steps = plan.steps;
  // the nav: Research, each story, After the stories, Whole log
  const navKey = JSON.stringify([steps.map((x) => x.state), !!p.after, p.after?.state, plan.phase]);
  if (nav._key !== navKey) {
    nav._key = navKey;
    nav.innerHTML = "";
    nav.append(navItem("research", "◇", "Research", plan.phase === "planning" ? "working" : ""));
    steps.forEach((x, i) => nav.append(navItem(`s${i + 1}`, MARK[x.state] || "○", `${i + 1}. ${x.text}`, x.state.replace(/ /g, "-"))));
    if (p.after) nav.append(navItem("after", p.after.state === "done" ? "✓" : p.after.state === "failed" ? "✗" : "◇", "After the stories", p.after.state));
    nav.append(navItem("all", "≡", "Whole log"));
    nav.querySelectorAll(".story-nav-item").forEach((b) => b.addEventListener("click", () => {
      el._storyPick = b.dataset.key;   // (picked by hand: it stays, until you pick the one being worked on again)
      fillStories(el, el._last.a, el._last.live, h);
    }));
  }
  el._last = { a, live };
  // which one: picked by hand, else the one being worked on, else where it ended
  const working = steps.findIndex((x) => x.state === "working");
  const failed = steps.findIndex((x) => ["failed", "out of time"].includes(x.state));
  const auto = plan.phase === "planning" ? "research" : working >= 0 ? `s${working + 1}`
    : failed >= 0 ? `s${failed + 1}` : p.after ? "after" : `s${Math.max(1, steps.filter((x) => x.state === "done").length)}`;
  if (el._storyPick === auto) el._storyPick = null;   // (back to following along)
  const key = el._storyPick && (el._storyPick === "all" || p[el._storyPick]) ? el._storyPick : auto;
  nav.querySelectorAll(".story-nav-item").forEach((b) => b.classList.toggle("is-picked", b.dataset.key === key));
  all.hidden = key !== "all";
  pane.hidden = key === "all";
  if (key === "all") return true;
  if (pane._key !== key) {
    pane._key = key;
    buildPane(pane);
  }
  fillPane(pane, p[key], h);
  return true;
}
