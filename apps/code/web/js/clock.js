// A clock that ticks every second for something the server is working on: how long its current part (the try, the
// plan, or a step) has gone against the time limit, and in all. The server sends the times (elapsed, phase_elapsed);
// between its updates the page counts on by itself.

const clocks = new Set();

export const mmss = (seconds) => {
  const s = Math.max(0, Math.floor(seconds));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}` : `${m}:${String(r).padStart(2, "0")}`;
};

function text(c) {
  const gone = (Date.now() - c.stamp) / 1000;
  const total = c.elapsed + gone, part = (c.phase || c.elapsed) + gone;
  const limit = c.limit ? ` of ${mmss(c.limit * 60)}` : "";
  if (c.paused) return `⏸ ${mmss(c.phase || c.elapsed)}${limit}, paused while it runs ${c.paused} · ${mmss(total)} in all`;
  const plan = c.plan;
  if (plan && plan.phase === "planning") return `Planning ${mmss(part)}${limit} · ${mmss(total)} in all`;
  if (plan && plan.step) return `Step ${plan.step} of ${plan.count}: ${mmss(part)}${limit} · ${mmss(total)} in all`;
  return `${mmss(total)}${limit}`;
}

// Show (and keep ticking) a clock in el. info: {elapsed, phase_elapsed, limit, plan: {phase, step, count}}.
export function setClock(el, info) {
  const c = { el, elapsed: info.elapsed || 0, phase: info.phase_elapsed || 0, limit: info.limit || 0,
    plan: info.plan || null, paused: info.paused || "", stamp: Date.now() };
  el._clock = c;
  clocks.add(c);
  el.textContent = text(c);
}

setInterval(() => {
  for (const c of clocks) {
    if (!c.el.isConnected || c.el._clock !== c) clocks.delete(c);
    else c.el.textContent = text(c);
  }
}, 1000);
