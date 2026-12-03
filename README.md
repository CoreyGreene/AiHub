# AiHub

One website for local AI tools: a page of tiles (Image AI, 3D AI, Code AI, Movie AI, Talk). Open a tile and that tool
starts and shows its own pages. Your assistant, Octavia, is her own app (the Octavia repo): she uses these tools, and
her tile here opens her pages while she's open. A bar at the top of every page shows all the memory AI Hub is using; tap it
for what's taking it, program by program, with a Stop for each tool. Every prompt box gets a 🎤 button: say it, and the words are typed in (Whisper, on this
Mac). Browsers allow the mic only on a secure page, so for now that's on the Mac itself (`localhost`).

```bash
python3 start.py              # http://localhost:8000
python3 start.py --port 9000  # another port
```

Or as a Mac app: `./mac/build.sh --install` once, then open **AI Hub** like any app. It starts the hub and shows it
in a window; your phone still connects as before (its menu bar icon has **Open on Your Phone…**). See `mac/README.md`.

Each tool lives in `apps/` with its own README. Set the folder that holds your AI models in
`hub/settings.local.json`:

```json
{"models_dir": "~/AIModels"}
```

Inside it, one folder per kind: `ImageModels`, `MeshModels`, `GeneralModels` (language models), `MovieModels`, `SafetyModels`, and
`SoundModels`: Whisper, for the 🎤 buttons.

## API

- `GET /hub/api/status`: each tool's state (running, starting, stopped, failed, not_set_up), its memory and its
  `parts` (each program's), the hub's own (`hub`), all of it (`total`), and the computer's memory (`mac`).
- `POST /hub/api/apps/{id}/start`, `POST /hub/api/apps/{id}/stop`
- `POST /hub/api/graphics`: `{"raised": true}` raises how much memory the models may use (all but `graphics_keep_gb`), false puts
  it back; macOS asks for the password on the Mac's screen. Only from the Mac itself.
- `POST /hub/api/listen`: a recording in (the body), its words out (`{"text"}`); starts Talk if needed.
- `/{id}/…`: that tool's own pages and API.
