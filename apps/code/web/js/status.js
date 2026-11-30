// The line at the top: which model is loaded, and the queue. The GPU's memory too (whole Mac / taken by the model) when
// Code AI runs on its own: in AI Hub the hub's bar shows all its memory, once (the user, 2026-11-29).
// Refreshed every few seconds while the page is on screen. Others can ask for the latest with lastStatus().

import { setClock } from "./clock.js";
import { keepPlace } from "./live.js";

const box = document.getElementById("status");
const bar = document.getElementById("working-now");
const REFRESH_MS = 3000;
let latest = null;
const listeners = [];
const inHub = !!document.querySelector('script[src="/hub/bar.js"]');

const gb = (n) => `${n.toFixed(1)} GB`;

function queueText({ working, waiting }) {
  if (!working && !waiting) return "Queue: empty";
  return `Queue: ${working ? "1 answering" : "0 answering"} · ${waiting} waiting`;
}

function modelText(model) {
  if (!model.id) return "No model loaded";
  const name = model.state === "loading" ? `Loading ${model.name}…` : model.name;
  return (model.also || []).length ? `${name} + ${model.also.join(", ")}` : name;
}

async function refresh() {
  if (document.hidden) return;
  try {
    const res = await fetch("api/status");
    latest = await res.json();
    const { memory: m, model, queue } = latest;
    const placed = keepPlace(document.querySelector("main.view:not([hidden])"), { hold: false });
    box.innerHTML = `
      <span class="gpu-name"></span>
      <span class="gpu-meter" aria-hidden="true"><span class="used"></span><span class="mine"></span></span>
      <span class="gpu-text"></span>
      <span class="gpu-queue"></span>`;
    box.querySelector(".gpu-name").textContent = modelText(model);
    const queueBox = box.querySelector(".gpu-queue");
    queueBox.textContent = queueText(queue);
    queueBox.classList.toggle("busy", queue.working + queue.waiting > 0);
    if (inHub) {
      box.querySelector(".gpu-meter").remove();
      box.querySelector(".gpu-text").remove();
    } else if (!m.total_gb) {
      box.querySelector(".gpu-meter").remove();
      box.querySelector(".gpu-text").textContent = m.name;
    } else {
      box.querySelector(".used").style.width = `${Math.min(m.used_gb / m.total_gb, 1) * 100}%`;
      box.querySelector(".mine").style.width = `${Math.min(m.mine_gb / m.total_gb, 1) * 100}%`;
      box.querySelector(".gpu-text").textContent = `${gb(m.used_gb)} of ${gb(m.total_gb)} used · model ${gb(m.mine_gb)}`;
    }
    placed();
    listeners.forEach((fn) => fn(latest));
    showWorking(queue.working + queue.waiting > 0, model);
  } catch {
    box.textContent = "Can't reach the server";
  }
}

// Working now: on every tab, what's being answered (so a phone that opens Code AI sees it), with its clock. Tap it to
// open that conversation (or that batch run).
async function showWorking(busy, model) {
  const placed = () => keepPlace(document.querySelector("main.view:not([hidden])"), { hold: false });
  const hide = () => {
    const put = placed();
    bar.hidden = true;
    put();
  };
  if (!busy) return hide();
  const list = await fetch("api/queue").then((r) => r.json()).catch(() => null);
  const now = list && (list.find((j) => j.status !== "waiting") || list[0]);
  if (!now) return hide();
  const advanced = location.hash.startsWith("#ask/advanced") || localStorage.getItem("codeai-ask-mode") === "advanced";
  bar.href = now.conversation ? `#ask${advanced ? "/advanced" : ""}/${now.conversation}` : now.run ? `#bulk/${now.run}` : "#ask";
  const name = model.id === now.model ? model.name : now.model;
  const what = { loading: "loading the model", waiting: "waiting", thinking: "thinking", looking: "looking at files",
    answering: "answering", checking: "building and testing" }[now.status] || now.status;
  const put = placed();
  bar.innerHTML = `<span class="wn-dot"></span><span class="wn-text"></span><span class="wn-clock"></span><span class="wn-more"></span>`;
  bar.querySelector(".wn-text").textContent =
    `Working now: ${now.prompt.split("\n")[0].slice(0, 120)} · ${name} · ${what}`;
  if (now.elapsed > 0) {
    setClock(bar.querySelector(".wn-clock"), { elapsed: now.elapsed, phase_elapsed: now.phase_elapsed,
      limit: now.plan?.phase === "planning" && now.plan_limit ? now.plan_limit : now.limit, plan: now.plan,
      paused: now.paused });
  }
  const more = list.length - 1;
  bar.querySelector(".wn-more").textContent = more ? `+${more} waiting` : "";
  bar.hidden = false;
  put();
}

export const lastStatus = () => latest;
export const onStatus = (fn) => listeners.push(fn);
export const refreshStatus = refresh;

export function startStatus() {
  refresh();
  setInterval(refresh, REFRESH_MS);
  document.addEventListener("visibilitychange", refresh);
}
