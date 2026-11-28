// The page only shows things and talks to the server; the models run on the server.

import { startStatus } from "./status.js";
import { loadModels, showAsk } from "./ask.js";
import { loadHistory } from "./history.js";
import { showBulk } from "./bulk.js";
import { showTasks } from "./tasks.js";
import "./research.js";
import { showPipelines } from "./pipelines.js";
import { loadSettings } from "./settings.js";

// Tabs: Ask, History, and the Settings gear. The address ends in #ask, #history and so on, so the phone's Back
// button works too. #ask/<conversation> opens one conversation in Ask; #ask/advanced and
// #ask/advanced/<conversation> are the same in Ask's Advanced sub-tab. #bulk/<run> opens one bulk run; #pipelines/<run> one pipeline run.
const onShow = {
  ask: (parts) => showAsk(parts),
  tasks: () => showTasks(),
  bulk: (parts) => showBulk(parts),
  pipelines: (parts) => showPipelines(parts),
  history: loadHistory,
  settings: loadSettings,
};

function showView() {
  const [name, ...parts] = location.hash.slice(1).split("/");
  const view = document.getElementById(`view-${name}`) ? name : "ask";
  document.querySelectorAll(".view").forEach((el) => (el.hidden = el.id !== `view-${view}`));
  document.querySelectorAll("[data-view]").forEach((el) => {
    if (el.dataset.view === view) el.setAttribute("aria-current", "page");
    else el.removeAttribute("aria-current");
  });
  onShow[view]?.(parts);
}

window.addEventListener("hashchange", showView);
startStatus();
loadModels().then(showView);
