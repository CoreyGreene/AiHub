// The research prompt (Split research and work): what the research model is told. One for Ask, the Task queue and
// Claude's tasks alike, kept on the server (saved/research-prompt.txt). Opened from the Research prompt buttons.

const $ = (id) => document.getElementById(id);
let fallback = "";

async function openPrompt() {
  const data = await fetch("api/research-prompt").then((r) => r.json()).catch(() => null);
  if (!data) return;
  fallback = data.default;
  $("research-text").value = data.prompt;
  note(data.custom ? "Your own prompt." : "The default prompt.");
  $("research-dialog").showModal();
}

function note(text) {
  $("research-note").textContent = text;
}

async function save(text) {
  const res = await fetch("api/research-prompt", {
    method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ prompt: text }),
  }).catch(() => null);
  const data = res ? await res.json().catch(() => ({})) : {};
  if (!res || !res.ok) return note(data.detail || "Couldn't save it.");
  $("research-text").value = data.prompt;
  note(data.custom ? "Saved: your own prompt is used from now on." : "Back to the default prompt.");
}

document.querySelectorAll(".research-prompt-open").forEach((b) => b.addEventListener("click", openPrompt));
$("research-cancel").addEventListener("click", () => $("research-dialog").close());
$("research-save").addEventListener("click", () => save($("research-text").value));
$("research-default").addEventListener("click", () => save(""));

// Research thinking (Split research and work): the research model's own thinking levels, Deep by default when it has
// it (the user, 2026-11-28: the researcher used up Medium's 4,000 tokens half way); the main Thinking is the working
// model's. Remembered per research model.
export function fillResearchThinking(select, models, modelId, chosen = "") {
  const m = models.find((x) => x.id === modelId);
  const levels = (m?.thinking || []).filter((t) => t.where === "both" || t.where === "advanced");
  select.innerHTML = "";
  for (const t of levels) select.add(new Option(t.label, t.id));
  const saved = chosen || localStorage.getItem(`codeai-research-thinking-${modelId}`);
  select.value = levels.some((t) => t.id === saved) ? saved
    : levels.some((t) => t.id === "deep") ? "deep" : levels[0]?.id || "";
  select.closest(".field").hidden = !levels.length;
}
