// A conversation's GUID on screen, for reference (the user, 2026-11-29): its record in history/<id>.json. Click to
// copy it (or, with no clipboard over plain http on a phone, it's selected to copy by hand).

export function fillConvId(el, id) {
  el.hidden = !id;
  if (!id) return;
  el.classList.add("conv-id");
  el.title = "This conversation's ID (its record in History). Click to copy.";
  el.textContent = `ID ${id}`;
  el.onclick = async (event) => {
    event.preventDefault();
    event.stopPropagation();
    try {
      await navigator.clipboard.writeText(id);
      el.textContent = "Copied";
    } catch {
      const range = document.createRange();
      range.selectNodeContents(el);
      getSelection().removeAllRanges();
      getSelection().addRange(range);
      return;
    }
    setTimeout(() => (el.textContent = `ID ${id}`), 1500);
  };
}

export function convIdEl(id) {
  const el = document.createElement("span");
  fillConvId(el, id);
  return el;
}
