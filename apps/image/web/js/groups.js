// The group picker at the top. One group per game or project: each keeps its own pictures, Staging,
// workflows and experiments (themes are shared). One group is picked for every page and the
// connector: picking one here switches them all, and this page follows when another one picks.

const button = document.getElementById("group-button");
const nameBox = document.getElementById("group-name");
const chooser = document.getElementById("group-chooser");
const list = document.getElementById("group-list");
const newName = document.getElementById("group-new-name");
const renameName = document.getElementById("group-rename-name");
const renameLabel = document.getElementById("group-rename-label");
const error = document.getElementById("group-error");

let groups = []; // { name, folder }
let picked = ""; // the picked group's folder
let onSwitch = () => {};

const pickedName = () => groups.find((g) => g.folder === picked)?.name || picked;

function show(out) {
  const was = picked;
  ({ groups, picked } = out);
  nameBox.textContent = pickedName();
  button.setAttribute("aria-label", `Group: ${pickedName()}. Change group`);
  list.replaceChildren(...groups.map(choice));
  renameLabel.textContent = `Rename ${pickedName()}`;
  renameName.value = pickedName();
  if (was && was !== picked) onSwitch();
}

function choice(group) {
  const item = document.createElement("button");
  item.type = "button";
  item.className = "choice";
  item.textContent = group.folder === picked ? `${group.name} ✓` : group.name;
  item.classList.toggle("chosen", group.folder === picked);
  item.addEventListener("click", async () => {
    if (group.folder === picked || (await send(`api/groups/${encodeURIComponent(group.folder)}/pick`, "POST"))) chooser.close();
  });
  return item;
}

// Ask the server; it answers with every group and the picked one. Problems show in the sheet.
async function send(url, method = "GET", body = null) {
  error.hidden = true;
  try {
    const res = await fetch(url, {
      method,
      headers: body ? { "Content-Type": "application/json" } : {},
      body: body ? JSON.stringify(body) : undefined,
    });
    const out = await res.json();
    if (!res.ok) throw new Error(out.detail || "That didn't work. Try again.");
    show(out);
    return true;
  } catch (err) {
    error.textContent = err instanceof TypeError ? "Couldn't reach the server. Is it running?" : err.message;
    error.hidden = false;
    return false;
  }
}

button.addEventListener("click", () => {
  error.hidden = true;
  newName.value = "";
  send("api/groups");
  chooser.showModal();
});
document.getElementById("group-close").addEventListener("click", () => chooser.close());
chooser.addEventListener("click", (event) => {
  if (event.target === chooser) chooser.close();
});

document.getElementById("group-new").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (await send("api/groups", "POST", { name: newName.value })) chooser.close();
});
document.getElementById("group-rename").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (await send(`api/groups/${encodeURIComponent(picked)}`, "PUT", { name: renameName.value })) chooser.close();
});

// switched: called when the picked group changes, here or on another page.
export function startGroups(switched) {
  onSwitch = switched;
  send("api/groups");
}

// The status line says which group is picked; another page may have picked a new one.
export function noticeGroup(folder) {
  if (picked && folder && folder !== picked) send("api/groups");
}
