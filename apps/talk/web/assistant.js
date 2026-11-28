// The AI Assistant page: who the assistant is. Her name, personality, voice and thinking model are Talk's
// (api/assistant); how she looks on the desktop is the hub's (/hub/api/avatar), which her window follows.

const $ = (id) => document.getElementById(id);
let me = null;      // api/assistant
let looks = null;   // /hub/api/avatar

function say(text, ok = false) {
  const m = $("message");
  m.textContent = text;
  m.style.color = ok ? "var(--listen)" : "";
  m.hidden = !text;
  if (ok) setTimeout(() => { if (m.textContent === text) m.hidden = true; }, 2500);
}

async function send(url, body) {
  const res = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || "That didn't save.");
  return data;
}

// ---- name, personality, voice, thinking model (Talk) ----

function showMe(data) {
  me = data;
  document.title = `AI Assistant · ${me.name}`;
  $("name").value = me.name;
  $("phrases").textContent = `Say "${me.wake_phrase}" to start talking, and "${me.end_phrase}" to end.`;
  $("persona").value = me.persona;
  const own = me.personality ? [] : [new Option("Your own", "")];
  $("personality").replaceChildren(...me.personalities.map((p) => new Option(p.name, p.id)), ...own);
  $("personality").value = me.personality;
  $("personality-about").textContent = me.personalities.find((p) => p.id === me.personality)?.about
    || "Written for her here. Pick one above to start from a ready-made one.";
  $("voice").replaceChildren(...me.voices.map((v) => new Option(v.name, v.id)));
  $("voice").value = me.voice;
  $("voice-about").textContent = me.voices.find((v) => v.id === me.voice)?.about || "";
}

async function save(body, done) {
  try {
    showMe(await send("api/assistant", body));
    say(done, true);
  } catch (err) {
    say(err.message);
  }
}

$("save-name").addEventListener("click", () => save({ name: $("name").value }, "Saved. That's her name now."));
$("name").addEventListener("keydown", (e) => e.key === "Enter" && $("save-name").click());
$("save-persona").addEventListener("click", () => save({ persona: $("persona").value }, "Saved."));
$("personality").addEventListener("change", () => {
  const p = me.personalities.find((x) => x.id === $("personality").value);
  if (p) save({ persona: p.text }, `Saved. She's ${p.name.toLowerCase()} now.`);
});
$("voice").addEventListener("change", () => save({ voice: $("voice").value }, "Saved."));

$("hear").addEventListener("click", async () => {
  const b = $("hear");
  b.disabled = true;
  try {
    const res = await fetch("api/say", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: `Hi, I'm ${me.name}. What can I do for you?`, voice: $("voice").value }) });
    await new Audio(URL.createObjectURL(await res.blob())).play();
  } finally {
    b.disabled = false;
  }
});

// the thinking models are Code AI's (it's started with Talk, so normally it's there)
async function loadModels() {
  const select = $("think");
  try {
    const res = await fetch("/code/api/models");
    if (!res.ok) throw new Error();
    const { models } = await res.json();
    select.replaceChildren(...models.map((m) => new Option(m.note ? `${m.name} · ${m.note}` : m.name, m.id)));
    if (!models.some((m) => m.id === me.think_model)) select.prepend(new Option(me.think_model, me.think_model));
  } catch {
    select.replaceChildren(new Option(`${me.think_model} (Code AI isn't running: start it to pick another)`, me.think_model));
  }
  select.value = me.think_model;
}
$("think").addEventListener("change", () => save({ think_model: $("think").value }, "Saved. Loading it now."));

async function showThinking() {
  const data = await fetch("api/thinking-model").then((r) => r.json()).catch(() => null);
  if (!data) return;
  const m = data.model || me?.think_model || "";
  $("think-state").textContent = {
    starting: `Getting ${m} ready…`, loading: `Loading ${m}…`, ready: `${m} is loaded and ready.`,
    none: `${m} loads when you talk.`, busy: `Code AI is busy. ${m} loads when it's done.`,
    bigger: `A bigger model is loaded in Code AI: the Talk page asks whether to load ${m}.`,
    kept: `${m} loads when you talk.`, failed: `Couldn't load ${m}: ${data.message}`,
  }[data.state] || "";
}

// ---- on the desktop (the hub) ----

function showLooks(data) {
  looks = data;
  const select = $("model");
  select.replaceChildren(...(looks.choices.length ? looks.choices : [""]).map((f) => new Option(f.replace(/\.glb$/i, "") || "None yet", f)));
  select.value = looks.file;
  $("model-about").textContent = `To add another, put its GLB file (rigged, with Mixamo bone names) in ${looks.folder}.`;
  $("height").value = looks.height_px;
  $("height-value").textContent = `${looks.height_px} points`;
  for (const b of $("lively").children) b.setAttribute("aria-checked", String(b.dataset.lively === looks.lively));
}

async function change(body, done) {
  try {
    showLooks(await send("/hub/api/avatar", body));
    say(done, true);
  } catch (err) {
    say(err.message);
  }
}

$("model").addEventListener("change", () => change({ model: $("model").value }, "Saved. She'll change in a few seconds."));
$("height").addEventListener("input", () => { $("height-value").textContent = `${$("height").value} points`; });
$("height").addEventListener("change", () => change({ height_px: Number($("height").value) }, "Saved."));
for (const b of $("lively").children) b.addEventListener("click", () => change({ lively: b.dataset.lively }, "Saved."));

// send her somewhere on the desktop (as Talk's go_to does when you ask her)
for (const b of $("send").children) {
  b.addEventListener("click", async () => {
    try {
      const data = await send("/hub/api/avatar/go", { place: b.dataset.place });
      say(data.message, true);
    } catch (err) {
      say(err.message);
    }
  });
}

// ---- the tabs: Assistant (these settings) and Animations (the viewer); the address says which (#animations) ----
function showTab() {
  const tab = location.hash === "#animations" ? "animations" : "assistant";
  for (const name of ["assistant", "animations"]) {
    $(`tab-${name}`).hidden = name !== tab;
    $(`tab-${name}-link`).setAttribute("aria-selected", String(name === tab));
  }
}
addEventListener("hashchange", showTab);
showTab();

// ---- start ----

(async () => {
  try {
    showMe(await fetch("api/assistant").then((r) => r.json()));
    showLooks(await fetch("/hub/api/avatar").then((r) => r.json()));
  } catch {
    return say("Couldn't load her settings. Is the hub running?");
  }
  loadModels();
  showThinking();
  setInterval(showThinking, 3000);
})();
