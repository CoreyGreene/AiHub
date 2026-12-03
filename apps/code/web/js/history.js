import { convIdEl } from "./conv-id.js";

// The History tab: every past conversation, newest first. Open carries it on in Ask; Delete asks first (in the
// page, no pop-ups). Keep moves one out of History into the training folder, ready to train a model on (training.py),
// with a note from you if you like ("right", "wrong: ..."). The tick box beside each lets several be kept or deleted
// at once (the bar over the list: the same asks, one note for them all).

const list = document.getElementById("history-list");
const deleteAll = document.getElementById("delete-all");
const askAll = document.getElementById("delete-all-ask");
const askAllText = document.getElementById("delete-all-text");
const pickedBar = document.getElementById("history-picked");
const pickedAsk = document.getElementById("history-picked-ask");

function when(seconds) {
  return new Date(seconds * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
}

// Each run's ending, as its chip: [word, chip colour, what it means]. "Checks passed" is Code AI's build and tests,
// not proof the change is right.
const RESULT = {
  passed: ["✓ Checks passed", "is-done", "Code AI's build and tests passed at the end (read the change to be sure it's right)"],
  check_failed: ["✗ Checks failed", "is-failed", "Code AI's build or tests failed at the end"],
  hold: ["Needs you", "is-hold", "On hold for you in the Task queue: it asked something, or changed what a test checks"],
  failed: ["Failed", "is-failed", "It failed before it finished"],
  stopped: ["Stopped", "is-stopped", "Stopped before it finished"],
};

function row(c, names) {
  const el = document.createElement("div");
  el.className = "history-row";
  el.dataset.id = c.id;
  el.innerHTML = `
    <label class="history-pick"><input type="checkbox" aria-label="Pick this conversation"></label>
    <a class="history-open"><strong></strong><span></span></a>
    <div class="history-actions"><button type="button" class="button small-button keep">Keep</button>
    <button type="button" class="button small-button danger">Delete</button></div>`;
  const open = el.querySelector(".history-open");
  open.href = `#ask/${c.id}`;
  open.querySelector("strong").textContent = c.title;
  const questions = `${c.questions} question${c.questions === 1 ? "" : "s"}`;
  open.querySelector("span").textContent =
    `${c.task ? "Task queue · " : ""}${names[c.model] || c.model} · ${questions} · ${when(c.updated)}`;
  if (c.result) {   // (how its last run ended: Code AI's checks, or on hold for you)
    const [word, kind, about] = RESULT[c.result] || [];
    if (word) {
      const chip = document.createElement("span");
      chip.className = `chip history-result ${kind}`;
      chip.textContent = word;
      chip.title = about;
      open.append(chip);
    }
  }
  open.append(convIdEl(c.id));
  el.querySelector(".danger").addEventListener("click", () => askToDelete(el, c));
  el.querySelector(".keep").addEventListener("click", () => askToKeep(el, c));
  el.querySelector(".history-pick input").addEventListener("change", showPicked);
  return el;
}

// ---- several at once: the ticked rows ----

function pickedRows() {
  return [...list.querySelectorAll(".history-row")].filter((r) => r.querySelector(".history-pick input").checked);
}

function showPicked() {
  const rows = pickedRows();
  pickedBar.hidden = !rows.length;
  document.getElementById("history-picked-count").textContent = `${rows.length} picked`;
  if (!rows.length) pickedAsk.hidden = true;
}

function askPicked(keep) {
  const rows = pickedRows();
  const n = rows.length, them = `${n} conversation${n === 1 ? "" : "s"}`;
  pickedAsk.innerHTML = keep
    ? `<p>Keep ${them} for training? They move to the training folder and leave History.</p>
       <input class="text-input keep-note" type="text" autocomplete="off" placeholder="A note for them all, if you like: right, or wrong and why">
       <button type="button" class="button small-button">Yes, keep</button>`
    : `<p>Delete ${them} for good?</p><button type="button" class="button small-button danger">Yes, delete</button>`;
  pickedAsk.insertAdjacentHTML("beforeend",
    `<button type="button" class="button small-button">Cancel</button><span class="error-line" hidden></span>`);
  const [yes, no] = pickedAsk.querySelectorAll("button");
  no.addEventListener("click", () => (pickedAsk.hidden = true));
  yes.addEventListener("click", async () => {
    yes.disabled = true;
    const note = keep ? pickedAsk.querySelector(".keep-note").value : "";
    const failed = [];
    for (const r of rows) {   // (one at a time, as the single buttons do)
      const res = await fetch(keep ? `api/history/${r.dataset.id}/keep` : `api/history/${r.dataset.id}`, keep
        ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ note }) }
        : { method: "DELETE" }).catch(() => null);
      if (res?.ok) gone(r);
      else failed.push(res ? (await res.json().catch(() => ({}))).detail || "That didn't work." : "Can't reach the server.");
    }
    yes.disabled = false;
    if (!failed.length) {
      pickedAsk.hidden = true;
      return showPicked();
    }
    showPicked();
    const error = pickedAsk.querySelector(".error-line");
    error.textContent = `${failed.length} not done: ${[...new Set(failed)].join(" ")}`;
    error.hidden = false;
    pickedBar.hidden = false;
  });
  pickedAsk.hidden = false;
  pickedAsk.querySelector(".keep-note")?.focus();
}

document.getElementById("history-picked-keep").addEventListener("click", () => askPicked(true));
document.getElementById("history-picked-delete").addEventListener("click", () => askPicked(false));

function gone(el) {
  el.remove();
  if (!list.querySelector(".history-row")) {
    list.innerHTML = `<p class="muted">No conversations yet.</p>`;
    deleteAll.hidden = true;
  }
}

function askToKeep(el, c) {
  if (el.querySelector(".history-ask")) return;
  const box = document.createElement("div");
  box.className = "history-ask";
  box.innerHTML = `<p>Keep this for training? It moves to the training folder and leaves History.</p>
    <input class="text-input keep-note" type="text" autocomplete="off" placeholder="A note, if you like: right, or wrong and why">
    <button type="button" class="button small-button">Yes, keep</button>
    <button type="button" class="button small-button">Cancel</button>
    <span class="error-line" hidden></span>`;
  const [yes, no] = box.querySelectorAll("button");
  const error = box.querySelector(".error-line");
  no.addEventListener("click", () => box.remove());
  yes.addEventListener("click", async () => {
    yes.disabled = true;
    error.hidden = true;
    const res = await fetch(`api/history/${c.id}/keep`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ note: box.querySelector(".keep-note").value }),
    }).catch(() => null);
    if (res?.ok) return gone(el);
    error.textContent = res ? (await res.json()).detail || "That didn't work." : "Can't reach the server.";
    error.hidden = false;
    yes.disabled = false;
  });
  el.append(box);
  box.querySelector(".keep-note").focus();
}

function askToDelete(el, c) {
  if (el.querySelector(".history-ask")) return;
  const box = document.createElement("div");
  box.className = "history-ask";
  box.innerHTML = `<p>Delete this conversation for good?</p>
    <button type="button" class="button small-button danger">Yes, delete</button>
    <button type="button" class="button small-button">Cancel</button>
    <span class="error-line" hidden></span>`;
  const [yes, no] = box.querySelectorAll("button");
  no.addEventListener("click", () => box.remove());
  yes.addEventListener("click", async () => {
    yes.disabled = true;
    const res = await fetch(`api/history/${c.id}`, { method: "DELETE" });
    if (res.ok) return gone(el);
    const error = box.querySelector(".error-line");
    error.textContent = (await res.json()).detail || "That didn't work.";
    error.hidden = false;
    yes.disabled = false;
  });
  el.append(box);
}

export async function loadHistory() {
  try {
    const [convs, models] = await Promise.all([
      fetch("api/history").then((r) => r.json()),
      fetch("api/models").then((r) => r.json()),
    ]);
    const names = Object.fromEntries(models.models.map((m) => [m.id, m.name]));
    list.innerHTML = "";
    askAll.hidden = true;
    deleteAll.hidden = !convs.length;
    if (!convs.length) list.innerHTML = `<p class="muted">No conversations yet.</p>`;
    for (const c of convs) list.append(row(c, names));
    showPicked();
  } catch {
    list.innerHTML = `<p class="muted">Can't reach the server.</p>`;
  }
}

// Delete all: asks first, in the page.
deleteAll.addEventListener("click", () => {
  const count = list.querySelectorAll(".history-row").length;
  askAll.querySelectorAll("button").forEach((b) => (b.hidden = false));
  askAllText.textContent = `Delete all ${count} conversation${count === 1 ? "" : "s"} for good? One still being answered is kept.`;
  askAll.hidden = false;
});

document.getElementById("delete-all-no").addEventListener("click", () => (askAll.hidden = true));

document.getElementById("delete-all-yes").addEventListener("click", async (event) => {
  event.target.disabled = true;
  const res = await fetch("api/history", { method: "DELETE" }).catch(() => null);
  event.target.disabled = false;
  if (!res?.ok) {
    askAllText.textContent = "That didn't work. Is CodeAi still running?";
    return;
  }
  const { kept } = await res.json();
  await loadHistory();
  if (kept) {
    askAllText.textContent = `Kept ${kept}: it's still being answered.`;
    askAll.hidden = false;
    askAll.querySelectorAll("button").forEach((b) => (b.hidden = true));
  }
});
