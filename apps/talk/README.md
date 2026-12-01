# Talk

The ears and the voice for your assistant, Octavia, on your Mac. Talk hears you (Whisper), passes what you say to
Octavia (her own app: she thinks with Code AI's model and does things), and says her answer in her voice, a
sentence at a time, so she starts speaking within a second or two. It's one of the tools in AiHub (`apps/talk`), and
it's also the hearing behind the 🎤 buttons on every prompt box (those work without her).

## Two ways to talk

- **The Talk page:** tap Talk and talk. It hears when you stop, she answers, then it listens again; talk over her to
  interrupt; tap to end. The mic works on a secure page, so for now on the Mac itself (`localhost`). Needs her app
  open.
- **Always listening:** a switch on the page. While Octavia's app is open (she checks in every few seconds), Talk
  listens on the Mac through its own microphone for her name (`wake_phrase`, "Hello Octavia": short stretches of
  speech are checked by Whisper; or a wake word model, `wake_mode`) and answers out of its speakers, no page needed.
  Before the chime it checks she's really there: if she isn't, there's no chime and no reply. "Hello Octavia, what's
  running?" works in one breath. Nothing said is kept until it hears the wake phrase. After the wake word: a chime,
  what you say, her answer, and it waits a few seconds for a follow-up before a falling chime. Say "Goodbye Octavia"
  or "Bye Octavia" on its own to end the conversation early. Saying the wake word while she talks stops her.
- **Train wake and goodbye phrases:** turn Always listening off, then open the training section on the
  Talk page. Record at least five examples of each phrase you want to train. Use Test phrase with a new
  recording, then turn Always listening back on. Talk compares short recordings with your examples
  when the transcript misses the phrase. The examples are stored locally as sound features.

Her name, phrases and voice are hers: she says them when she checks in (until then, `name` and `voice` here).

## Voices

`voices` in `server/settings.json`: each names a model folder in SoundModels and its voice. Kokoro (82M, the
quickest) and Qwen3-TTS 1.7B CustomVoice (natural; takes a tone, like "warm and friendly"), through mlx-audio.
Her settings page picks hers.

## How it's built

- `server/app.py`: the routes (listed at its top). `server/ears.py`: Whisper. `server/voice.py`: the voices.
- `server/her.py`: Octavia: her check-ins, whether she's there, and one turn (her words in, Talk's audio added).
- `server/listener.py`: Always listening (sounddevice for the mic and speakers, openWakeWord for the wake word).
- **Taking turns** (both ways): the mic is heard the whole time. Talking while she thinks: she waits, and if she
  hadn't said anything yet it's all asked together. Talking over her: she stops ("mm-hmm", or her own voice in the
  mic, and she carries on). A pause after words that sound unfinished ("...and", "um") waits longer.
  `server/turns.py` checks the words; `barge_seconds` and `unfinished_pause_seconds` in settings.json tune it.
- **Background noise:** Whisper writes something even for a click, a breath or silence ("you", "Thank you."), so a
  few words with no voice in the sound are ignored, and so is anyone much quieter than you were saying the wake
  phrase (`others_level`; raise it if people nearby still get through). `checks/noise_check.py` tries both.
- `POST /api/speak`: something said out loud with her mouth moving (her connector, when Claude has her say it).
- `web/`: the page (plain HTML, CSS and JS).
- Models (in AiHub's `SoundModels`): Whisper, the voices, and `openWakeWord/` (the wake word and its two helpers).
  Nothing is downloaded while it runs.
  `models_here` in `server/settings.local.json`: a folder on the Mac's own disk, looked in first. Whisper and
  her voice kept there load quickly when the rest are on an outside drive.

## On its own

```bash
python3 start.py      # http://127.0.0.1:8500
```
