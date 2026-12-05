// Make → "Choose from Image AI": its Library (characters and items) right here, so a picture needn't be
// downloaded and dropped in. Image AI is reached through the hub (/image/…), started if it isn't running.

import { api, el, showError } from "./api.js";

const IMAGE = "/image/";
const open = document.getElementById("pick-open");
const box = document.getElementById("pick-box");
const search = document.getElementById("pick-search");
const back = document.getElementById("pick-back");
const where = document.getElementById("pick-where");
const grid = document.getElementById("pick-grid");
const error = document.getElementById("pick-error");

let everyone = null; // Image AI's Library: [{name, folder, count, cover}]
let picked = () => {};
const SHOWN = 60; // covers shown at once; search for the rest

const wait = (ms) => new Promise((r) => setTimeout(r, ms));

// Image AI's Library list; starts Image AI first if it isn't running (up to 2 minutes).
async function loadAll() {
  for (let tries = 0; ; tries++) {
    try {
      return await api(`${IMAGE}api/characters`);
    } catch (err) {
      if (tries === 0) {
        grid.replaceChildren(el("p", "muted", "Starting Image AI…"));
        await fetch("/hub/api/apps/image/start", { method: "POST" }).catch(() => {});
      }
      if (tries >= 60) throw new Error("Image AI didn't start. Open its tile on the AI Hub page to see why.");
      await wait(2000);
    }
  }
}

function card(image, title, line, onPick) {
  const button = el("button", "model pick-card");
  button.type = "button";
  const img = el("img");
  img.src = image;
  img.alt = "";
  img.loading = "lazy";
  button.append(img, el("h3", "", title));
  if (line) button.append(el("p", "muted", line));
  button.addEventListener("click", onPick);
  return button;
}

function showAll() {
  back.hidden = true;
  search.hidden = false;
  where.textContent = "";
  const words = search.value.trim().toLowerCase();
  const found = everyone.filter((c) => c.name.toLowerCase().includes(words));
  const cards = found.slice(0, SHOWN).map((c) =>
    card(IMAGE + c.cover, c.name, c.count > 1 ? `${c.count} pictures` : "", () => openOne(c))
  );
  if (!found.length) cards.push(el("p", "muted", words ? "Nothing by that name." : "Image AI's Library is empty."));
  if (found.length > SHOWN) cards.push(el("p", "muted small", `${found.length - SHOWN} more: search for them by name.`));
  grid.replaceChildren(...cards);
}

async function openOne(c) {
  if (c.count === 1) return use(IMAGE + c.cover, c.name);
  showError(error, null);
  try {
    const one = await api(`${IMAGE}api/characters/${encodeURIComponent(c.folder)}`);
    back.hidden = false;
    search.hidden = true;
    where.textContent = one.name;
    grid.replaceChildren(...one.pictures.map((p, i) => card(IMAGE + p.image, `${i + 1}`, p.theme, () => use(IMAGE + p.image, one.name))));
  } catch (err) {
    showError(error, err);
  }
}

async function use(url, name) {
  showError(error, null);
  try {
    const res = await fetch(url);
    if (!res.ok) throw new Error("That picture isn't in Image AI's Library any more.");
    const blob = await res.blob();
    const file = new File([blob], `${name}.png`, { type: blob.type || "image/png" });
    box.hidden = true;
    open.hidden = false;
    picked(file, name);
  } catch (err) {
    showError(error, err);
  }
}

// onPicked(file, name) is called with the chosen picture.
export function setupPicker(onPicked) {
  picked = onPicked;
  open.addEventListener("click", async () => {
    open.hidden = true;
    box.hidden = false;
    showError(error, null);
    try {
      everyone = await loadAll();
      showAll();
      search.focus({ preventScroll: true });
    } catch (err) {
      grid.replaceChildren();
      showError(error, err);
    }
  });
  document.getElementById("pick-close").addEventListener("click", () => {
    box.hidden = true;
    open.hidden = false;
  });
  search.addEventListener("input", () => everyone && showAll());
  back.addEventListener("click", showAll);
}
