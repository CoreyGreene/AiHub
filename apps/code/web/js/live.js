// Updating a page someone is reading (2026-11-30: on the phone the view kept jumping while reading a run's logs).
// A live answer is refilled every 400 ms, so: write only what changed (setText, setHTML), and keep the reader's place
// (keepPlace) when something above it grows or shrinks, or the answer gets shorter under them.

// el's text. Text that only grew is added to, not written again (a long thinking, scrolled in its own box).
export function setText(el, text) {
  const was = el._text;
  if (was === text) return;
  el._text = text;
  const node = el.firstChild;
  if (was && node === el.lastChild && node?.nodeType === Node.TEXT_NODE && text.startsWith(was)) node.appendData(text.slice(was.length));
  else el.textContent = text;
}

// el's HTML: the parts that are the same stay as they are (a code block being scrolled sideways isn't rebuilt under the
// finger), what differs is changed.
export function setHTML(el, html) {
  if (el._html === html) return;
  el._html = html;
  const next = document.createElement("template");
  next.innerHTML = html;
  patch(el, next.content);
}

function patch(el, next) {
  const news = [...next.childNodes];
  while (el.childNodes.length > news.length) el.lastChild.remove();
  news.forEach((b, i) => {
    const a = el.childNodes[i];
    if (!a) el.append(b);
    else if (a.nodeType === Node.TEXT_NODE && b.nodeType === Node.TEXT_NODE) {
      if (a.data !== b.data) b.data.startsWith(a.data) ? a.appendData(b.data.slice(a.data.length)) : (a.data = b.data);
    } else if (a.nodeName === b.nodeName && a.cloneNode(false).isEqualNode?.(b.cloneNode(false))) patch(a, b);
    else a.replaceWith(b);
  });
}

// What scrolls el: a box it's in, else the page.
function scrollerOf(el) {
  for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
    if (p.scrollHeight > p.clientHeight && /auto|scroll/.test(getComputedStyle(p).overflowY)) return p;
  }
  return document.scrollingElement;
}

// The page's height on screen at its tallest: on a phone, with the browser's own bars out of the way (100lvh), since
// that's what its lowest scroll goes by.
let ruler;
function tallest() {
  if (!ruler) {
    ruler = document.createElement("div");
    ruler.style.cssText = "position:fixed;top:0;width:0;height:100vh;height:100lvh;visibility:hidden;pointer-events:none";
    document.body.append(ruler);
  }
  return Math.max(innerHeight, document.scrollingElement.clientHeight, ruler.offsetHeight);
}

// Call before changing el; call what it returns after. The line at the top of the screen stays where it is, and (hold)
// el doesn't get so short that the page scrolls up by itself: it keeps some empty room at its end until it's filled.
export function keepPlace(el, { hold = true } = {}) {
  if (!el?.isConnected || !el.getClientRects().length) return () => {};
  const page = document.scrollingElement;
  const sc = scrollerOf(el);
  if (sc.scrollTop <= 0) {   // (at the top, or bouncing: nothing to keep)
    if (hold) el.style.minHeight = "";
    return () => {};
  }
  const top = sc === page ? 0 : sc.getBoundingClientRect().top;
  const path = [];
  for (let node = el; node; ) {
    const rect = node.getBoundingClientRect();
    path.push([node, rect.top]);
    if (rect.top >= top) break;   // (the first thing that starts on the screen: the place to keep)
    node = [...node.children].find((c) => {
      if (c.classList.contains("story-nav") || c.id === "thread-side") return false;   // (they stay in sight by themselves)
      const r = c.getBoundingClientRect();
      return r.height > 0 && r.bottom > top + 1;
    });
  }
  const height = el.offsetHeight;
  if (hold) el.style.minHeight = `${height}px`;
  return () => {
    const kept = path.reverse().find(([node]) => node.isConnected && node.getClientRects().length);
    const moved = kept ? kept[0].getBoundingClientRect().top - kept[1] : 0;
    if (Math.abs(moved) >= 1) sc.scrollTop += moved;
    if (!hold) return;
    const last = el.lastElementChild;
    const needs = last ? last.getBoundingClientRect().bottom - el.getBoundingClientRect().top : 0;
    const screen = sc === page ? tallest() : sc.clientHeight;
    const short = sc.scrollTop + screen - (sc.scrollHeight - el.offsetHeight + needs);
    el.style.minHeight = short > 0 ? `${Math.ceil(needs + short)}px` : "";
  };
}

// Its thinking, shown as it thinks (the user, 2026-11-30: on the phone there was no seeing how a question was getting
// on). fold: the <details>; box: the text in it. Before the text is changed, call this; after, call what it returns.
// While it's thinking the fold is opened by itself and kept at its newest line (if that's where the reader is); when
// it starts to answer, or is done, it closes again. Once the reader opens or closes it themselves, it's left to them.
export function followThinking(fold, box, thinkingNow, over) {
  if (!fold._watched) {
    fold._watched = true;
    fold.querySelector("summary").addEventListener("click", () => { fold._theirs = true; });
  }
  const atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 60;
  return () => {
    if (fold._theirs) {
      if (thinkingNow && fold.open && atEnd) box.scrollTop = box.scrollHeight;
      return;
    }
    if (thinkingNow && !fold.open) { fold.open = true; fold._auto = true; box.scrollTop = box.scrollHeight; }
    else if (thinkingNow && atEnd) box.scrollTop = box.scrollHeight;
    else if (over && fold._auto && fold.open) { fold.open = false; fold._auto = false; }
  };
}
