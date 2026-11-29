// The Talk page: tap Talk, and it's a conversation until you tap again. The mic is heard the whole time, so nothing
// you say is lost: what you say is sent to be written down and answered, and the answer plays a sentence at a time
// as it comes. Talking while she thinks: she waits, and if it's more of the same thing it's asked all together.
// Talking over her: she stops ("mm-hmm" and she carries on). Words that sound cut off ("...and", "um") get a longer
// pause before she answers. All the work is on the server.

const $ = (id) => document.getElementById(id);
const button = $("talk");
const label = $("talk-label");
const stateLine = $("state");
const note = $("note");
const log = $("log");
const voiceSelect = $("voice");

const SILENCE_MS = 900;      // a pause this long after words that sound finished ends what you said
const UNFINISHED_MS = 2200;  // ... after words that sound cut off ("...and", "um")
const LONGEST_MS = 20000;    // the longest one stretch of talking is
const GIVE_UP_MS = 30000;    // nothing said for this long ends the conversation
const BARGE_MS = 300;        // talking over her this much of the last BARGE_WINDOW_MS stops her (speech has gaps)
const BARGE_WINDOW_MS = 800;
const LEAD_S = 0.5;          // the moment before you started, kept so your first word isn't cut
const KEEP_S = 40;           // how much of the mic is kept

let state = "idle";          // idle, listening, thinking, speaking
let stream = null, ctx = null, analyser = null, levels = null, tap = null;
let floor = 0.01;            // the room's own noise (measured at the start)
let pcm = [], heardSamples = 0;  // the mic, all the time: [{at, data}] (at: its first sample's number)
let speech = null;           // you talking: {from, heardAt, quietSince, result, checking}
let recent = [], listenStart = 0;  // recent: [{at, ms, loud}] for the last BARGE_WINDOW_MS
let history = [];            // the conversation so far (sent each turn)
let turn = null;             // her answer: see answer()
let voices = [];
let assistantName = "Assistant";  // her name (the AI Assistant page sets it)
fetch("api/assistant").then((r) => r.json()).then((a) => { assistantName = a.name; }).catch(() => {});

function setState(next, words) {
  state = next;
  button.dataset.state = next;
  label.textContent = { idle: "Talk", listening: "Listening", thinking: "Thinking", speaking: "Speaking" }[next];
  stateLine.textContent = words ?? {
    idle: "Tap to start", listening: "Go ahead, I'm listening. Tap to end.",
    thinking: "Thinking…", speaking: "Talk over her to interrupt. Tap to end.",
  }[next];
}

function show(who, text, cls = "") {
  if (log.querySelector("p.muted")) log.innerHTML = "";
  const el = document.createElement("div");
  if (who === "did") {
    el.className = "did";
    el.textContent = text;
  } else {
    el.className = `msg ${who}`;
    const name = document.createElement("span");
    name.className = "who";
    name.textContent = who === "you" ? "You" : assistantName;
    el.append(name, document.createTextNode(text));
  }
  log.append(el);
  el.scrollIntoView({ block: "nearest", behavior: "smooth" });
  $("clear").hidden = false;
  return el;
}

function warn(text) {
  note.textContent = text;
  note.hidden = !text;
}

// ---------- the mic ----------

function level() {
  analyser.getFloatTimeDomainData(levels);
  let sum = 0;
  for (const x of levels) sum += x * x;
  return Math.sqrt(sum / levels.length);
}

// hands the mic's samples to the page as they come (an AudioWorklet: its own little script)
const TAP = `registerProcessor("tap", class extends AudioWorkletProcessor {
  process(inputs) { const ch = inputs[0] && inputs[0][0]; if (ch) this.port.postMessage(ch.slice(0)); return true; }
});`;

async function openMic() {
  if (stream) return true;
  if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
    warn("The mic only works on a secure page: open Talk on the Mac (localhost) for now.");
    return false;
  }
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
  } catch {
    warn("The mic isn't allowed. Allow it for this page in the browser's settings, then tap Talk again.");
    return false;
  }
  ctx = new AudioContext();
  analyser = ctx.createAnalyser();
  analyser.fftSize = 1024;
  levels = new Float32Array(analyser.fftSize);
  const source = ctx.createMediaStreamSource(stream);
  source.connect(analyser);
  await ctx.audioWorklet.addModule(URL.createObjectURL(new Blob([TAP], { type: "application/javascript" })));
  tap = new AudioWorkletNode(ctx, "tap");
  tap.port.onmessage = (e) => keep(e.data);
  const mute = ctx.createGain();
  mute.gain.value = 0;
  source.connect(tap).connect(mute).connect(ctx.destination); // (it only runs when connected through)
  // a moment of the room, to know what quiet sounds like
  let total = 0;
  for (let i = 0; i < 10; i++) {
    await new Promise((r) => setTimeout(r, 50));
    total += level();
  }
  floor = Math.max(0.004, total / 10);
  requestAnimationFrame(watch);
  return true;
}

function closeMic() {
  stream?.getTracks().forEach((t) => t.stop());
  ctx?.close();
  stream = ctx = analyser = tap = null;
  pcm = [];
  heardSamples = 0;
}

function keep(data) {
  pcm.push({ at: heardSamples, data });
  heardSamples += data.length;
  const oldest = Math.min(speech ? speech.from : Infinity, heardSamples - KEEP_S * ctx.sampleRate);
  while (pcm.length && pcm[0].at + pcm[0].data.length < oldest) pcm.shift();
}

// the mic from sample `from` until now, as a 16 kHz .wav (what Whisper wants)
function wavFrom(from) {
  const parts = pcm.filter((p) => p.at + p.data.length > from);
  const all = new Float32Array(parts.reduce((n, p) => n + p.data.length, 0));
  let n = 0;
  for (const p of parts) {
    all.set(p.data, n);
    n += p.data.length;
  }
  const skip = Math.max(0, from - (parts[0]?.at ?? from));
  const step = ctx.sampleRate / 16000;
  const out = new Int16Array(Math.max(0, Math.floor((all.length - skip) / step)));
  for (let i = 0; i < out.length; i++) {
    const a = skip + Math.floor(i * step), b = Math.max(a + 1, skip + Math.floor((i + 1) * step));
    let sum = 0;
    for (let j = a; j < b; j++) sum += all[j] || 0;
    out[i] = Math.max(-1, Math.min(1, sum / (b - a))) * 32767;
  }
  const head = new DataView(new ArrayBuffer(44));
  const text = (o, s) => [...s].forEach((c, i) => head.setUint8(o + i, c.charCodeAt(0)));
  text(0, "RIFF"); head.setUint32(4, 36 + out.length * 2, true); text(8, "WAVEfmt ");
  head.setUint32(16, 16, true); head.setUint16(20, 1, true); head.setUint16(22, 1, true);
  head.setUint32(24, 16000, true); head.setUint32(28, 32000, true); head.setUint16(32, 2, true);
  head.setUint16(34, 16, true); text(36, "data"); head.setUint32(40, out.length * 2, true);
  return new Blob([head, out], { type: "audio/wav" });
}

const speechLevel = () => Math.max(0.015, floor * 3);
const bargeLevel = () => Math.max(0.05, floor * 6);

// Every frame: how loud it is, and what that means for whose turn it is.
function watch() {
  if (!analyser) return;
  const now = performance.now();
  const v = level();
  button.style.setProperty("--level", Math.min(1, v / (speechLevel() * 4)).toFixed(2));
  const herVoice = !!turn && turn.sources.some((s) => ctx.currentTime < s.end + 0.1);

  if (!speech) {
    const loud = v > (herVoice ? bargeLevel() : speechLevel());
    recent.push({ at: now, ms: now - (recent[recent.length - 1]?.at ?? now), loud });
    while (recent.length && now - recent[0].at > BARGE_WINDOW_MS) recent.shift();
    const loudMs = recent.reduce((sum, f) => sum + (f.loud ? f.ms : 0), 0);
    if (loud && (!herVoice || loudMs > BARGE_MS)) startSpeech(now);
  } else if (v > speechLevel()) {
    speech.quietSince = 0;
    speech.result = null; // more words: what was written down so far isn't all of it
  } else {
    speech.quietSince ||= now;
    const pause = now - speech.quietSince;
    if (pause > SILENCE_MS && !speech.result && !speech.checking) check(speech);
    const r = speech.result;
    if (r && (!r.unfinished || pause > UNFINISHED_MS)) heard(r);
  }
  if (speech && now - speech.heardAt > LONGEST_MS && !speech.checking) check(speech, true);

  if (turn) {
    for (const s of turn.sources.filter((s) => ctx.currentTime >= s.end)) {
      turn.said.push(s.text);
      turn.sources.splice(turn.sources.indexOf(s), 1);
    }
    if (!speech) play();
    if (turn.done && !turn.queue.length && !turn.sources.length && !turn.cut) finishTurn();
  } else if (!speech && state === "listening" && now - listenStart > GIVE_UP_MS) {
    end("Ended: nothing said for a while. Tap to talk again.");
  }
  requestAnimationFrame(watch);
}

function startSpeech(now) {
  speech = { from: Math.max(0, heardSamples - LEAD_S * ctx.sampleRate), heardAt: now, quietSince: 0, result: null,
             checking: false };
  recent = [];
  if (turn) cut();
  setState("listening");
}

// write down what you've said so far; once it's back (and you're still quiet), watch() decides
async function check(s, force = false) {
  s.checking = true;
  let result = { text: "", unfinished: false, noises: true };
  try {
    const res = await fetch("api/transcribe", { method: "POST", headers: { "Content-Type": "audio/wav" },
      body: wavFrom(s.from) });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail);
    result = { ...data, text: data.text.trim() };
  } catch (err) {
    warn(err.message || "Couldn't write down what you said.");
  }
  s.checking = false;
  if (speech !== s) return;
  if (force) return heard(result);
  if (s.quietSince) s.result = result; // still quiet: it's all of it
}

// a stretch of your talking is over: what it means
function heard(result) {
  speech = null;
  let text = result.text;
  if (!/[a-z0-9]/i.test(text) || (turn && result.noises)) { // a noise, or "mm-hmm" while she talks
    if (turn) resume();
    else setState("listening");
    return;
  }
  if (turn) {
    const together = nothingSaid(turn);
    const old = turn;
    cancelTurn();
    if (together) { // she hadn't said anything yet: it was all one thing
      text = `${old.text} ${text}`;
      old.you.lastChild.textContent = text;
      return answer(text, old.you);
    }
  }
  answer(text, show("you", text));
}

// ---------- her answer ----------

async function answer(text, you) {
  const t = turn = { text, you, abort: new AbortController(), queue: [], sources: [], said: [], did: [], cut: null,
                     done: false, messages: null, reply: show("hub", "") };
  setState("thinking");
  warn("");
  try {
    const res = await fetch("api/turn", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, history, voice: voiceSelect.value }),
      signal: t.abort.signal,
    });
    if (!res.ok) throw new Error((await res.json()).detail);
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    while (turn === t) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let nl;
      while ((nl = buffer.indexOf("\n")) >= 0) {
        const line = buffer.slice(0, nl);
        buffer = buffer.slice(nl + 1);
        if (!line.trim()) continue;
        const event = JSON.parse(line);
        if (event.say) {
          const bytes = Uint8Array.from(atob(event.audio), (c) => c.charCodeAt(0));
          t.queue.push({ text: event.say, buffer: await ctx.decodeAudioData(bytes.buffer) });
        } else if (event.did) {
          t.did.push(event.did);
          t.reply.before(show("did", event.did)); // what it did, above what it says about it
        } else if (event.error) {
          warn(event.error);
        } else if (event.done) {
          t.messages = event.messages;
        }
      }
    }
  } catch (err) {
    if (err.name !== "AbortError") warn(err.message || "Something went wrong. Is Code AI's model there?");
  }
  t.done = true;
}

// play her sentences that are ready, one after another
function play() {
  if (!turn.queue.length || state === "idle") return;
  for (const item of turn.queue) {
    const src = ctx.createBufferSource();
    src.buffer = item.buffer;
    src.connect(ctx.destination);
    const last = turn.sources[turn.sources.length - 1];
    const start = Math.max(ctx.currentTime + 0.05, last ? last.end : 0);
    src.start(start);
    turn.sources.push({ ...item, src, start, end: start + item.buffer.duration });
  }
  turn.queue = [];
  showSaid(turn);
  setState("speaking");
}

function showSaid(t, cutText = "") {
  const words = [...t.said, ...t.sources.map((s) => s.text)].join(" ");
  t.reply.lastChild.textContent = `${words} ${cutText}`.trim();
}

// you started talking over her: she stops (the sentence she was on, and what's left, wait in case it wasn't you)
function cut() {
  const now = ctx.currentTime;
  const ahead = [];
  for (const s of turn.sources) {
    try { s.src.stop(); } catch { /* already done */ }
    if (s.start <= now && now < s.end) turn.cut = { item: s, fraction: (now - s.start) / (s.end - s.start) };
    else if (s.start > now) ahead.push({ text: s.text, buffer: s.buffer });
  }
  turn.sources = [];
  turn.queue = [...ahead, ...turn.queue];
}

// it wasn't you after all: she says that sentence again from its start, and carries on
function resume() {
  if (turn.cut) turn.queue.unshift({ text: turn.cut.item.text, buffer: turn.cut.item.buffer });
  turn.cut = null;
  setState(turn.queue.length ? "speaking" : "thinking");
}

const nothingSaid = (t) => !t.said.length && !t.cut && !t.did.length && !t.sources.length;

// she stops for good: kept is what you asked and what she got to say (cut off: "…")
function cancelTurn() {
  const t = turn;
  turn = null;
  t.abort.abort();
  for (const s of t.sources) {
    try { s.src.stop(); } catch { /* already done */ }
  }
  let said = t.said.join(" ");
  if (t.cut) {
    const words = t.cut.item.text.split(" ");
    said = `${said} ${words.slice(0, Math.floor(words.length * t.cut.fraction)).join(" ")}…`.trim();
  }
  t.reply.lastChild.textContent = said;
  if (!said) t.reply.remove();
  if (t.did.length) said = `(Done: ${t.did.join("; ")}) ${said}`.trim();
  if (said) history.push({ role: "user", content: t.text }, { role: "assistant", content: said });
}

function finishTurn() {
  const t = turn;
  turn = null;
  if (t.messages) history.push(...t.messages);
  if (!t.said.length) t.reply.remove();
  listenStart = performance.now();
  setState("listening");
}

// ---------- start and end ----------

async function begin() {
  warn("");
  if (!(await openMic())) return;
  await ctx.resume();
  listenStart = performance.now();
  setState("listening");
}

function end(words) {
  if (turn) cancelTurn();
  speech = null;
  closeMic();
  setState("idle", words);
}

button.addEventListener("click", () => (state === "idle" ? begin() : end()));
$("clear").addEventListener("click", () => {
  history = [];
  log.innerHTML = '<p class="muted">What you both say shows here.</p>';
  $("clear").hidden = true;
});

// ---------- the voice ----------

async function loadVoices() {
  const data = await fetch("api/voices").then((r) => r.json());
  voices = data.voices;
  voiceSelect.replaceChildren(...voices.map((v) => new Option(v.name, v.id)));
  voiceSelect.value = data.voice;
  showAbout();
}

function showAbout() {
  $("voice-about").textContent = voices.find((v) => v.id === voiceSelect.value)?.about || "";
}

voiceSelect.addEventListener("change", async () => {
  showAbout();
  await fetch("api/voice", { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id: voiceSelect.value }) });
});

$("hear").addEventListener("click", async () => {
  const b = $("hear");
  b.disabled = true;
  b.textContent = "…";
  try {
    const name = voiceSelect.selectedOptions[0]?.text || "";
    const res = await fetch("api/say", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: `Hi, I'm ${name}. What would you like to make today?`, voice: voiceSelect.value }) });
    const audio = new Audio(URL.createObjectURL(await res.blob()));
    await audio.play();
  } finally {
    b.disabled = false;
    b.textContent = "Hear it";
  }
});

// ---------- always listening (on the Mac itself) ----------

const always = $("always");
const STATE_WORDS = {
  off: "", waiting: "Waiting for the wake word", listening: "Listening to you…",
  thinking: "Thinking…", speaking: "Speaking (talk over her to interrupt)",
};
let shownLog = 0;

async function showListening(data) {
  data ||= await fetch("api/listening").then((r) => r.json()).catch(() => null);
  if (!data) return;
  always.checked = data.on;
  updatePhraseTraining();
  $("listen-about").textContent = `On this Mac, through its own mic and speakers: say "${data.wake_word}" any time ` +
    "to start talking, no page needed." +
    (data.end_phrase ? ` Say "${data.end_phrase}" on its own to end the conversation.` : "");
  const words = STATE_WORDS[data.state] || data.state;
  $("listen-state").textContent = words ? `Now: ${words}` : "";
  $("listen-state").hidden = !words;
  $("listen-message").textContent = data.message;
  $("listen-message").hidden = !data.message;
  // what's said aloud on the Mac shows in the conversation too
  const fresh = data.log.filter((e) => e.time * 1000 > shownLog);
  for (const e of fresh) show(e.who === "you" ? "you" : e.who === "did" ? "did" : "hub", e.text);
  if (fresh.length) shownLog = fresh[fresh.length - 1].time * 1000;
}

// Octavia's thinking model (Code AI's, kept loaded by her app; asked through /api/thinking-model); asks before
// replacing a bigger one.
async function showThinking(data) {
  data ||= await fetch("api/thinking-model").then((r) => r.json()).catch(() => null);
  if (!data) return;
  const m = data.model || "The talking model";
  const words = {
    starting: `Getting ${m} ready…`,
    loading: `Loading ${m} so answers come right away…`,
    ready: `${m} is loaded and ready.`,
    none: `${m} isn't loaded right now (something else needed the room). It loads when you talk.`,
    busy: `Code AI is busy. ${m} loads when it's done.`,
    bigger: `Code AI has ${data.bigger} loaded, which is bigger than ${m}. Load ${m} for talking?`,
    kept: `Keeping ${data.bigger} loaded. ${m} loads when you talk.`,
    failed: `Couldn't load ${m}: ${data.message}`,
  }[data.state] || "";
  $("think-state").textContent = words;
  $("think").hidden = !words;
  $("think-ask").hidden = data.state !== "bigger";
  $("think-load").textContent = `Load ${m}`;
  $("think-keep").textContent = `Keep ${data.bigger}`;
}

for (const [id, load] of [["think-load", true], ["think-keep", false]]) {
  $(id).addEventListener("click", async () => {
    $(id).disabled = true;
    try {
      const data = await fetch("api/thinking-model", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ load }) }).then((r) => r.json());
      showThinking(data);
    } finally {
      $(id).disabled = false;
    }
  });
}

always.addEventListener("change", async () => {
  always.disabled = true;
  const on = always.checked;
  try {
    const data = await fetch("api/listening", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ on }) }).then((r) => r.json());
    // the hub starts Talk with itself while it's on, so it's always listening while Ai-Hub runs
    await fetch(`/hub/api/apps/talk/autostart`, { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ on }) }).catch(() => {});
    showListening(data);
  } finally {
    always.disabled = false;
  }
});

// Always listening's microphone and speakers (on the Mac), picked by name.
const micSelect = $("mic");
const speakerSelect = $("speakers");

async function loadDevices() {
  const data = await fetch("api/devices").then((r) => r.json()).catch(() => null);
  if (!data) return;
  const fill = (select, names, picked) => {
    const options = [new Option("The Mac's default", ""), ...names.map((n) => new Option(n, n))];
    if (picked && !names.includes(picked)) options.push(new Option(`${picked} (not connected)`, picked));
    select.replaceChildren(...options);
    select.value = picked;
  };
  fill(micSelect, data.inputs, data.mic);
  fill(speakerSelect, data.outputs, data.speakers);
}

async function saveDevices() {
  micSelect.disabled = speakerSelect.disabled = true;
  try {
    await fetch("api/devices", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mic: micSelect.value, speakers: speakerSelect.value }) });
    await loadDevices();
    showListening();
  } finally {
    micSelect.disabled = speakerSelect.disabled = false;
  }
}
micSelect.addEventListener("change", saveDevices);
speakerSelect.addEventListener("change", saveDevices);

// ---------- personal phrase examples ----------

const phraseKind = $("phrase-kind");
const phraseRecord = $("phrase-record");
const phraseTest = $("phrase-test");
const phraseClear = $("phrase-clear");
const phraseStatus = $("phrase-status");
let phraseTraining = null, phraseBusy = false, confirmClear = false;

function updatePhraseTraining() {
  if (!phraseTraining) return;
  const { counts, minimum, wake_mode } = phraseTraining;
  const kind = phraseKind.value;
  const unavailable = kind === "wake" && wake_mode !== "phrase";
  const ready = counts[kind] >= minimum;
  $("phrase-count").textContent = unavailable ? "Wake examples need phrase mode." :
    ready ? `${counts[kind]} examples saved. Ready to test.` : `${counts[kind]} of ${minimum} examples saved.`;
  phraseKind.disabled = phraseBusy;
  phraseRecord.disabled = phraseBusy || always.checked || unavailable;
  phraseTest.disabled = phraseRecord.disabled || !ready;
  phraseClear.disabled = phraseBusy;
}

async function loadPhraseTraining() {
  try {
    const res = await fetch("api/phrase-examples");
    if (!res.ok) return;
    phraseTraining = await res.json();
    phraseKind.replaceChildren(...Object.entries(phraseTraining.phrases)
      .map(([kind, phrase]) => new Option(phrase, kind)));
    $("phrase-training").hidden = false;
    updatePhraseTraining();
  } catch { /* The Talk server may still be starting. */ }
}

async function trainPhrase(action) {
  if (phraseBusy) return;
  if (action === "clear" && !confirmClear) {
    confirmClear = true;
    phraseClear.textContent = "Confirm clear";
    phraseStatus.textContent = "This clears the examples for both phrases.";
    return;
  }
  confirmClear = false;
  phraseClear.textContent = "Clear examples";
  phraseBusy = true;
  updatePhraseTraining();
  const kind = phraseKind.value;
  phraseStatus.textContent = action === "clear" ? "Clearing…" : "Get ready…";
  try {
    if (action !== "clear") {
      await new Promise((resolve) => setTimeout(resolve, 650));
      phraseStatus.textContent = `Recording for 3 seconds. Say “${phraseTraining.phrases[kind]}” once.`;
    }
    const url = action === "clear" ? "api/phrase-examples" :
      `api/phrase-examples/${kind}?test=${action === "test"}`;
    const res = await fetch(url, { method: action === "clear" ? "DELETE" : "POST" });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail);
    if (action === "test") {
      const heard = data.heard ? `Whisper heard “${data.heard}”.` : "Whisper didn’t hear clear words.";
      const result = data.matched ? "Your voice examples matched." :
        data.whisper_matched ? "Whisper recognized the phrase on its own." :
          "Neither method recognized the phrase.";
      phraseStatus.textContent = `${result} ${heard}`;
    } else {
      phraseTraining = data;
      phraseStatus.textContent = action === "clear" ? "Examples cleared." : "Example saved.";
    }
  } catch (err) {
    phraseStatus.textContent = err.message || "Couldn’t use the microphone.";
  } finally {
    phraseBusy = false;
    updatePhraseTraining();
  }
}

phraseKind.addEventListener("change", updatePhraseTraining);
phraseRecord.addEventListener("click", () => trainPhrase("record"));
phraseTest.addEventListener("click", () => trainPhrase("test"));
phraseClear.addEventListener("click", () => trainPhrase("clear"));

setState("idle");
loadVoices();
loadDevices();
loadPhraseTraining();
shownLog = Date.now();
showListening();
setInterval(showListening, 2000);
showThinking();
setInterval(showThinking, 3000);
