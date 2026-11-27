# AI Hub for the Mac

A small Mac app around the hub: opening it starts the hub and shows its pages in a window, exactly the website's
own pages (nothing is copied or rewritten here). Your phone still connects to the Mac as before.

```bash
./mac/build.sh             # makes mac/build/AI Hub.app
./mac/build.sh --install   # ... and copies it to ~/Applications
```

- **Opening it** starts the hub (`python3 start.py` in this folder; its output goes to `logs/hub.log`) and shows
  `http://localhost:8000` once it answers. If a hub is already running (from Terminal, say), it shows that one.
- **Closing the window** keeps the hub running; the ✨ icon in the menu bar reopens it. **Quit** (⌘Q, or the menu
  bar icon) stops the hub and every tool it started, also a hub that was already running when the app opened.
- **Menu bar icon:** whether the hub is running, Open AI Hub, **Open on Your Phone…** (a QR code with the Mac's
  address), Open at Login, Quit.
- **Octavia:** her 3D model walks along the very bottom of the main screen, in front of windows and the Dock
  (clicks pass through her; she isn't shown over full-screen apps). When you talk to her (Talk's Always listening)
  she stops and turns to you, and moves with her voice as she answers. The menu bar icon's **Octavia** menu shows or
  hides her and sets how much she wanders: Still, Calm or Lively. Tell her where to go ("walk to the left of the
  screen", "go play on the other monitor"): she walks (or runs, if it's far) there; with two monitors she crosses
  over, and stays on that one next time. Her model is `avatar` in `hub/settings.json`; the
  page is `hub/web/octavia.html` (`Sources/OctaviaWindow.swift` is the window).
- **On her own** she also sits, reads, stretches and looks away; on the screen with the Dock she polishes a Dock
  icon now and then, and looks in the Trash when it has something in it (then turns to you, arms up: "empty it!").
  For those the app asks once for **Accessibility** (where the Dock's icons are; without it, an estimate) and to
  **control Finder** (whether the Trash has anything in it; without it, she leaves the Trash alone).
- **Permissions:** the mic (Talk, the 🎤 buttons) and Bluetooth (Lights) belong to this app, for everything the hub
  starts, so they stay the same however it was started. The build is signed with your Apple Development
  certificate if there is one, so macOS keeps them from one build to the next.
- **The folder:** the app runs the AiHub folder it was built from (written into its Info.plist). If that folder
  moves, it asks where it is.
- **Another port:** `open "mac/build/AI Hub.app" --args -AIHubPort 9000`.

Files: `Sources/main.swift` (the app, menus), `Sources/Hub.swift` (starting and stopping the hub),
`Sources/HubWindow.swift` (the window: mic, file picking, downloads, links), `Sources/PhoneWindow.swift`,
`Info.plist` (with the permission texts), `MakeIcon.swift` (draws the icon), `build.sh`.
