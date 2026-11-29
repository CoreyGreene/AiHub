// The tile page: one tile per tool, with whether it's running. The bar
// (bar.js) fetches the status every few seconds and shares it here.

const tiles = document.getElementById("tiles");

const WORDS = {
  running: "Ready",
  starting: "Starting…",
  stopped: "Stopped",
  failed: "Didn't start",
  not_set_up: "Not set up yet",
};

// a page's tile (Octavia): opens its page, and shows the state of the tool it's part of (or whether she's open)
function pageTile(page, data) {
  const a = document.createElement("a");
  a.className = "tile";
  a.href = page.href;
  const name = document.createElement("strong");
  name.textContent = page.name;
  const about = document.createElement("span");
  about.className = "muted";
  about.textContent = page.about;
  a.append(name, about);
  const tool = page.follows !== "octavia" ? data.apps.find((t) => t.id === page.follows)
    : data.octavia?.state === "running" ? { state: "running" } : { state: "stopped", word: "Open her on the Mac" };
  if (tool) {
    const badge = document.createElement("span");
    badge.className = `badge ${tool.state === "running" ? "ready" : tool.state}`;
    badge.textContent = tool.word || WORDS[tool.state] || tool.state;
    a.append(badge);
  }
  return a;
}

function show(data) {
  const pages = (data.pages || []).map((page) => pageTile(page, data));
  tiles.replaceChildren(...pages, ...data.apps.filter((tool) => tool.tile !== false).map((tool) => {
    const a = document.createElement("a");
    a.className = "tile" + (tool.state === "not_set_up" ? " off" : "");
    a.href = `/${tool.id}/`;
    const name = document.createElement("strong");
    name.textContent = tool.name;
    const about = document.createElement("span");
    about.className = "muted";
    about.textContent = tool.about;
    const badge = document.createElement("span");
    const inUse = tool.state === "running" && tool.memory >= 1e9; // a model is loaded
    badge.className = `badge ${inUse ? "running" : tool.state === "running" ? "ready" : tool.state}`;
    badge.textContent = inUse ? `In use · ${(tool.memory / 2 ** 30).toFixed(0)} GB` : WORDS[tool.state] || tool.state;
    a.append(name, about, badge);
    return a;
  }));
}

window.addEventListener("aihub-status", (e) => show(e.detail));
