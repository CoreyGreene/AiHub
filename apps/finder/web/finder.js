// Finder AI's page: the projects (folder to index + output folder) and a folder picker walked on the server,
// so it works from the phone too and gives real paths on this Mac.

const $ = (id) => document.getElementById(id);
const tilde = (p) => (p || "").replace(/^\/Users\/[^/]+/, "~");

async function api(path, options = {}) {
  const res = await fetch(path, {
    ...options,
    headers: options.body ? { "Content-Type": "application/json" } : undefined,
  }).catch(() => null);
  if (!res) throw new Error("Can't reach Finder AI.");
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `Something went wrong (${res.status}).`);
  return data;
}

function note(text) {
  $("note").textContent = text || "";
  $("note").hidden = !text;
}

// ---- The folder picker ----

const picker = { current: null, finish: () => {}, allowNew: false };

function pickerError(text) {
  $("picker-error").textContent = text || "";
  $("picker-error").hidden = !text;
}

async function openFolder(path) {
  pickerError("");
  try {
    picker.current = await api(`api/browse?path=${encodeURIComponent(path || "")}`);
  } catch (err) {
    if (path) return openFolder("");
    return pickerError(err.message);
  }
  const here = picker.current;
  $("picker-path").textContent = here.path ? tilde(here.path) : here.name;
  $("picker-up").disabled = here.up === null;
  $("picker-use").hidden = !here.path;
  $("picker-new").hidden = !(picker.allowNew && here.path);
  const list = $("picker-list");
  list.innerHTML = "";
  for (const f of here.folders) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "picker-row";
    b.textContent = f.name;
    b.addEventListener("click", () => openFolder(f.path));
    list.append(b);
  }
  if (!here.folders.length) list.innerHTML = `<p class="muted small">No folders inside this one.</p>`;
}

function closePicker(path) {
  if (path) localStorage.setItem("finder-picker-last", picker.current.path);
  $("picker").close();
  picker.finish(path);
}

function pick({ title, start, allowNew }) {
  picker.allowNew = allowNew;
  $("picker-title").textContent = title;
  $("picker-new-name").value = "";
  $("picker").showModal();
  openFolder(start || localStorage.getItem("finder-picker-last") || "");
  return new Promise((resolve) => (picker.finish = resolve));
}

$("picker-up").addEventListener("click", () => picker.current?.up !== null && openFolder(picker.current.up));
$("picker-use").addEventListener("click", () => closePicker(picker.current.path));
$("picker-close").addEventListener("click", () => closePicker(null));
$("picker").addEventListener("cancel", (event) => {
  event.preventDefault();
  closePicker(null);
});
$("picker-new").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const made = await api("api/folder", {
      method: "POST",
      body: JSON.stringify({ parent: picker.current.path, name: $("picker-new-name").value }),
    });
    $("picker-new-name").value = "";
    await openFolder(made.path);
  } catch (err) {
    pickerError(err.message);
  }
});

// ---- The form: a new project, or changing one ----

// auto: the output and name were filled in from the folder (so picking another folder fills them again)
const form = { source: "", output: "", editing: "", autoOutput: false, autoName: false };

function showPicked() {
  $("source-path").textContent = form.source ? tilde(form.source) : "Not picked";
  $("output-path").textContent = form.output ? tilde(form.output) : "Not picked";
}

function resetForm() {
  Object.assign(form, { source: "", output: "", editing: "", autoOutput: false, autoName: false });
  $("name").value = "";
  $("skip").value = "";
  $("form-title").textContent = "New project";
  $("cancel-edit").hidden = true;
  showPicked();
}

$("pick-source").addEventListener("click", async () => {
  const path = await pick({ title: "Folder to index", start: form.source, allowNew: false });
  if (path) {
    form.source = path;
    const folderName = path.split("/").pop();
    if (!$("name").value.trim() || form.autoName) {
      $("name").value = folderName;
      form.autoName = true;
    }
    if (!form.output || form.autoOutput) {
      try {
        form.output = (await api(`api/default-output?source=${encodeURIComponent(path)}`)).path;
        form.autoOutput = true;
      } catch (err) {
        note(err.message);
      }
    }
  }
  showPicked();
});

$("pick-output").addEventListener("click", async () => {
  const path = await pick({ title: "Output folder", start: form.autoOutput ? "" : form.output, allowNew: true });
  if (path) Object.assign(form, { output: path, autoOutput: false });
  showPicked();
});

$("cancel-edit").addEventListener("click", resetForm);
$("name").addEventListener("input", () => (form.autoName = false));

$("form").addEventListener("submit", async (event) => {
  event.preventDefault();
  note("");
  try {
    await api("api/projects", {
      method: "POST",
      body: JSON.stringify({ name: $("name").value, source: form.source, output: form.output, old_name: form.editing,
        skip: $("skip").value }),
    });
    resetForm();
    await loadProjects();
  } catch (err) {
    note(err.message);
  }
});

// ---- The projects ----

function card(p) {
  const el = $("card").content.firstElementChild.cloneNode(true);
  el.querySelector(".name").textContent = p.name;
  el.querySelector(".source").textContent = tilde(p.source);
  el.querySelector(".output").textContent = tilde(p.output);
  if (p.skip?.length) {
    el.querySelector(".skip-list").textContent = p.skip.join(", ");
    el.querySelector(".skips").hidden = false;
  }
  el.querySelector(".built").textContent = p.built ? `Last built ${p.built}` : "Not built yet";
  const build = el.querySelector(".build");
  build.disabled = !(p.source_ok && p.output_ok);
  build.addEventListener("click", async () => {
    note("");
    try {
      showBuild(await api(`api/projects/${encodeURIComponent(p.name)}/build`, { method: "POST" }));
      followBuild();
    } catch (err) {
      note(err.message);
    }
  });
  const missing = [!p.source_ok && "the folder to index", !p.output_ok && "the output folder"].filter(Boolean);
  if (missing.length) {
    el.querySelector(".missing").textContent = `Can't find ${missing.join(" or ")} any more.`;
    el.querySelector(".missing").hidden = false;
  }
  el.querySelector(".edit").addEventListener("click", () => {
    Object.assign(form, { source: p.source, output: p.output, editing: p.name });
    $("name").value = p.name;
    $("skip").value = (p.skip || []).join("\n");
    $("form-title").textContent = `Change ${p.name}`;
    $("cancel-edit").hidden = false;
    showPicked();
    $("form").scrollIntoView({ behavior: "smooth" });
  });
  // Two taps to forget: no browser pop-ups.
  const forget = el.querySelector(".forget");
  forget.addEventListener("click", async () => {
    if (!forget.classList.contains("sure")) {
      forget.classList.add("sure");
      forget.textContent = "Tap again to forget";
      setTimeout(() => {
        forget.classList.remove("sure");
        forget.textContent = "Forget";
      }, 3000);
      return;
    }
    try {
      await api(`api/projects/${encodeURIComponent(p.name)}`, { method: "DELETE" });
      if (form.editing === p.name) resetForm();
      await loadProjects();
    } catch (err) {
      note(err.message);
    }
  });
  return el;
}

async function loadProjects() {
  const box = $("projects");
  try {
    const { projects } = await api("api/projects");
    box.innerHTML = "";
    if (!projects.length) box.innerHTML = `<p class="muted small">None yet. Make one below.</p>`;
    for (const p of projects) box.append(card(p));
    fillProjectChoice(projects);
  } catch (err) {
    box.innerHTML = "";
    note(err.message);
  }
}

// ---- The build ----

let following = null;

function fillList(id, items, label) {
  const box = $(id);
  box.hidden = !items.length;
  box.querySelector("summary").textContent = label;
  const ul = box.querySelector("ul");
  ul.innerHTML = "";
  for (const item of items) {
    const li = document.createElement("li");
    li.textContent = item.path ? `${item.path}: ${item.why}` : item.why;
    ul.append(li);
  }
}

function showBuild(b) {
  if (!b || b.state === "idle") return ($("build").hidden = true);
  const running = b.state === "starting" || b.state === "building";
  $("build").hidden = false;
  $("build-title").textContent = `${running ? "Building" : "Built"} ${b.project}`;
  $("build-stop").hidden = !running;
  const vec = b.phase === "vectors";
  $("build-bar").max = Math.max(vec ? b.vectors_total : b.total, 1);
  $("build-bar").value = vec ? b.vectors_done : b.done;
  const counts = `${b.made} new note${b.made === 1 ? "" : "s"}, ${b.unchanged} unchanged` +
    (b.removed ? `, ${b.removed} removed (files gone)` : "");
  $("build-line").textContent =
    b.state === "starting" ? "Looking through the folder…" :
    b.state === "building" && b.phase === "vectors" ?
      `Search vectors: ${b.vectors_done} of ${b.vectors_total}${b.current ? `: ${b.current}` : ""}` :
    b.state === "building" ? `Notes: ${b.done} of ${b.total} files: ${b.current || "…"} (${counts})` :
    b.state === "done" ? `Done: ${b.total} files, ${counts}, ${b.vectors_made} searchable again.` :
    b.state === "stopped" ? `Stopped after ${b.done} of ${b.total} files (${counts}).` :
    "It stopped with a problem (below).";
  fillList("build-left", b.left_out, `${b.left_out.length} left out (too big or not text)`);
  fillList("build-errors", b.errors, `${b.errors.length} problem${b.errors.length === 1 ? "" : "s"}`);
  if (b.state === "failed") $("build-errors").open = true;
  return running;
}

async function followBuild() {
  clearTimeout(following);
  try {
    const running = showBuild(await api("api/build"));
    if (running) following = setTimeout(followBuild, 1000);
    else loadProjects();
  } catch {
    following = setTimeout(followBuild, 3000);
  }
}

$("build-stop").addEventListener("click", async () => {
  $("build-stop").disabled = true;
  try {
    await api("api/build/stop", { method: "POST" });
  } finally {
    $("build-stop").disabled = false;
  }
});

// ---- Search ----

let knownProjects = [];

function fillProjectChoice(projects) {
  knownProjects = projects;
  const select = $("search-project");
  const was = select.value || localStorage.getItem("finder-search-project") || "";
  select.innerHTML = "";
  for (const p of projects.filter((p) => p.built)) select.append(new Option(p.name, p.name));
  if ([...select.options].some((o) => o.value === was)) select.value = was;
  $("search").hidden = !select.options.length;
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    // http from the phone has no clipboard API: fall back to a hidden box
    const box = Object.assign(document.createElement("textarea"), { value: text });
    document.body.append(box);
    box.select();
    document.execCommand("copy");
    box.remove();
  }
}

function actionButton(label, onClick) {
  const b = document.createElement("button");
  b.type = "button";
  b.className = "button";
  b.textContent = label;
  b.addEventListener("click", async () => {
    try {
      await onClick();
      const was = b.textContent;
      b.textContent = "✓";
      setTimeout(() => (b.textContent = was), 1200);
    } catch (err) {
      $("search-line").textContent = err.message;
    }
  });
  return b;
}

function resultItem(r, project) {
  const li = document.createElement("li");
  if (r.fits === true) li.className = "fits";
  if (r.fits === false) li.className = "no-fit";
  const head = document.createElement("div");
  head.className = "head";
  const file = document.createElement("span");
  file.className = "file";
  file.textContent = r.path + (r.lines ? `  (lines ${r.lines})` : "");
  const tags = document.createElement("span");
  tags.className = "tags";
  tags.textContent = `meaning ${r.meaning.toFixed(2)}${r.words ? " · words" : ""}`;
  head.append(file, tags);
  li.append(head);
  if (r.fits === true) {
    const b = document.createElement("span");
    b.className = "badge fits";
    b.textContent = "fits";
    li.append(b);
  }
  const where = `api/projects/${encodeURIComponent(project.name)}/open`;
  const line = parseInt(r.lines, 10) || 1;
  const actions = document.createElement("div");
  actions.className = "result-actions";
  actions.append(
    actionButton("Open", () => api(where, { method: "POST", body: JSON.stringify({ path: r.path, line }) })),
    actionButton("Show in Finder", () => api(where, { method: "POST", body: JSON.stringify({ path: r.path, reveal: true }) })),
    actionButton("Copy path", () => copyText(`${project.source}/${r.path}`)),
  );
  li.append(actions);
  const more = document.createElement("details");
  more.innerHTML = "<summary>Its note</summary><p></p>";
  more.querySelector("p").textContent = r.note;
  li.append(more);
  return li;
}

$("search").addEventListener("submit", async (event) => {
  event.preventDefault();
  const name = $("search-project").value;
  const checking = $("search-check").checked;
  localStorage.setItem("finder-search-project", name);
  const line = $("search-line");
  line.hidden = false;
  line.textContent = checking ? "Searching, then Gemma is reading the top notes…" : "Searching…";
  $("results").innerHTML = "";
  $("search-go").disabled = true;
  try {
    const q = encodeURIComponent($("q").value);
    const found = await api(`api/projects/${encodeURIComponent(name)}/search?q=${q}&check=${checking}`);
    const fitting = found.results.filter((r) => r.fits).length;
    line.textContent = !found.results.length ? "Nothing found." :
      found.checked ? (fitting ? `${fitting} file${fitting === 1 ? "" : "s"} fit, best first.` :
        "No good match: Gemma says none of the top files fit. The closest are below.") :
      "Best guesses, best first. Scores can't tell a weak match from none: tick the check to be sure.";
    const project = knownProjects.find((p) => p.name === name) || { name, source: "" };
    for (const r of found.results) $("results").append(resultItem(r, project));
  } catch (err) {
    line.textContent = err.message;
  } finally {
    $("search-go").disabled = false;
  }
});

resetForm();
loadProjects();
followBuild();
