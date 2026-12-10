// The page only shows things and talks to the server.
// All image work happens on the server (server/generation.py).

import { startGpu } from "./gpu.js";
import { loadThemes } from "./theme-picker.js";
import { fillCustom } from "./custom.js";
import { showThemeWords } from "./theme-words.js";
import { isAdding, setAddMode } from "./create.js";
import "./character-picker.js";
import { loadLibrary } from "./library.js";
import { loadSettings } from "./settings.js";
import { startQueueList } from "./queue-list.js";
import { loadThemeInfo } from "./theme-info.js";
import { loadWorkflows } from "./workflows.js";
import { showExperiments } from "./experiments.js";
import { startGroups } from "./groups.js";

// Tabs: Create, Library, Theme, Workflows, Experiments, and the Settings gear. The address ends in
// #create, #library and so on, so the phone's Back button works too.
// #library/<folder> opens one character, #library/<folder>/<date> one day of it.
const onShow = {
  library: loadLibrary,
  theme: loadThemeInfo,
  workflows: () => loadWorkflows(),
  experiments: showExperiments,
  settings: () => {
    loadSettings();
    startQueueList();
  },
};

function showView() {
  // "#create/advanced" = the Create tab, its Advanced sub-tab.
  const [name, sub, more, last] = location.hash.slice(1).split("/");
  const view = document.getElementById(`view-${name}`) ? name : "create";
  document.querySelectorAll(".view").forEach((el) => (el.hidden = el.id !== `view-${view}`));
  document.querySelectorAll("[data-view]").forEach((el) => {
    if (el.dataset.view === view) el.setAttribute("aria-current", "page");
    else el.removeAttribute("aria-current");
  });
  if (view === "create") showCreateMode(["advanced", "custom"].includes(sub) ? sub : "standard");
  onShow[view]?.(sub, more, last);
}

// Inside Create: Standard, Advanced and Custom share one form. Advanced adds
// "How many pictures" and the theme's words to change, and shows the results
// as a grid to pick from; Custom has no theme: you make your own.
function showCreateMode(mode) {
  // Adding a workflow item: it needs a count, so no Standard.
  if (mode === "standard" && isAdding()) return location.replace("#create/advanced");
  document.getElementById("view-create").dataset.mode = mode;
  if (mode === "custom") fillCustom();
  if (mode === "advanced") showThemeWords();
  document.querySelectorAll("#view-create [data-subview]").forEach((el) => {
    if (el.dataset.subview === mode) el.setAttribute("aria-current", "page");
    else el.removeAttribute("aria-current");
  });
}

// If the code lock comes on while the page is open (or this browser's
// pass runs out), the server answers "locked": reload to show the lock page.
const realFetch = window.fetch;
window.fetch = async (...args) => {
  const res = await realFetch(...args);
  if (res.status === 401) location.reload();
  return res;
};

// Another group was picked: show its things. A workflow item being added
// belonged to the old group's workflow, so that stops. One character or
// run of the old group can't be open any more: back to the tab's list.
function groupSwitched() {
  if (isAdding()) setAddMode(null);
  const [view, sub] = location.hash.slice(1).split("/");
  if (!view || view === "create") return;
  const list = view === "library" && sub?.startsWith("_") ? `#library/${sub}` : `#${view}`;
  if (location.hash !== list) location.hash = list;
  else showView();
}

window.addEventListener("hashchange", showView);
showView();
loadThemes();
startGpu();
startGroups(groupSwitched);
