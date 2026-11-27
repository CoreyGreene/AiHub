// AI Hub for the Mac: opening it starts the hub (python3 start.py in the AiHub folder) and shows its pages in a
// window. Your phone still connects to the Mac as before. Closing the window keeps the hub running, with an icon in
// the menu bar; Quit stops the hub and every tool it started (also a hub that was already running when it opened).

import AVFoundation
import AppKit
import ServiceManagement
import WebKit

final class App: NSObject, NSApplicationDelegate, NSMenuDelegate {
    private var hub: Hub!
    private var hubWindow: HubWindow!
    private var phone: PhoneWindow!
    private var octavia: OctaviaWindow!
    private let octaviaShown = NSMenuItem(title: "Show Octavia", action: #selector(toggleOctavia), keyEquivalent: "")
    private var octaviaLively: [NSMenuItem] = []
    private var statusItem: NSStatusItem!
    private let statusLine = NSMenuItem(title: "", action: nil, keyEquivalent: "")
    private let startItem = NSMenuItem(title: "Start AI Hub", action: #selector(startHub), keyEquivalent: "")
    private let loginItem = NSMenuItem(title: "Open at Login", action: #selector(toggleLogin), keyEquivalent: "")
    private var quitting = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        guard let folder = Self.aiHubFolder() else {
            NSApp.terminate(nil)
            return
        }
        let port = UserDefaults.standard.integer(forKey: "AIHubPort")
        hub = Hub(folder: folder, port: port > 0 ? port : 8000)
        hubWindow = HubWindow(home: hub.url)
        hubWindow.onClose = { [weak self] in self?.windowClosed() }
        phone = PhoneWindow(port: hub.port)
        octavia = OctaviaWindow(hub: hub.url)
        buildMainMenu()
        buildStatusItem()
        hub.onChange = { [weak self] in self?.hubChanged() }
        hubWindow.showMessage("Starting AI Hub…")
        hubWindow.show()
        // ask for the mic once, for this app: Talk's Always listening and the 🎤 buttons use it through the hub
        if AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined {
            AVCaptureDevice.requestAccess(for: .audio) { _ in }
        }
        startHub()
    }

    /// The AiHub folder: the one this app was built from (Info.plist), unless one was picked since.
    private static func aiHubFolder() -> URL? {
        let candidates = [UserDefaults.standard.string(forKey: "AIHubFolder"),
                          Bundle.main.object(forInfoDictionaryKey: "AIHubFolder") as? String]
        for path in candidates.compactMap({ $0 }) where FileManager.default.fileExists(atPath: path + "/start.py") {
            return URL(fileURLWithPath: path)
        }
        NSApp.activate(ignoringOtherApps: true)
        let panel = NSOpenPanel()
        panel.message = "Where is your AiHub folder? (The one with start.py in it.)"
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        while panel.runModal() == .OK, let url = panel.url {
            if FileManager.default.fileExists(atPath: url.appendingPathComponent("start.py").path) {
                UserDefaults.standard.set(url.path, forKey: "AIHubFolder")
                return url
            }
            panel.message = "That folder has no start.py. Pick the AiHub folder."
        }
        return nil
    }

    @objc private func startHub() {
        Task { @MainActor in await hub.begin() }
    }

    private func hubChanged() {
        switch hub.state {
        case .starting:
            statusLine.title = "AI Hub is starting…"
            hubWindow.showMessage("Starting AI Hub…", "The first time can take a few minutes while it sets itself up.")
        case .running:
            statusLine.title = hub.startedHere ? "AI Hub is running" : "AI Hub is running (started elsewhere)"
            hubWindow.goHome()
            octavia.show()
        case .stopping:
            octavia.hide()
            statusLine.title = "Stopping AI Hub and its tools…"
            hubWindow.showMessage("Stopping AI Hub…", "Stopping the tools it started.")
        case .stopped:
            statusLine.title = "AI Hub is stopped"
        case .failed(let why):
            octavia.hide()
            statusLine.title = "AI Hub isn't running"
            if !quitting { hubWindow.showMessage("AI Hub isn't running", why + "\n\nChoose Start AI Hub in the menu bar to try again.") }
        }
        startItem.isHidden = !(hub.state == .stopped || { if case .failed = hub.state { return true }; return false }())
    }

    // ---- the window: closing it keeps the hub running in the menu bar ----

    @objc private func openWindow() {
        NSApp.setActivationPolicy(.regular)
        hubWindow.show()
    }

    private func windowClosed() {
        guard !quitting else { return }
        NSApp.setActivationPolicy(.accessory)  // no Dock icon while there's no window; the menu bar icon stays
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
        if !hasVisibleWindows { openWindow() }
        return true
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }

    // ---- quitting stops the hub and its tools ----

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard let hub, hub.state == .running || hub.state == .starting, !quitting else { return .terminateNow }
        quitting = true
        hub.end { NSApp.reply(toApplicationShouldTerminate: true) }
        return .terminateLater
    }

    // ---- menus ----

    private func buildStatusItem() {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        let icon = NSImage(systemSymbolName: "sparkles", accessibilityDescription: "AI Hub")
        icon?.isTemplate = true
        statusItem.button?.image = icon
        let menu = NSMenu()
        menu.delegate = self
        statusLine.isEnabled = false
        menu.addItem(statusLine)
        menu.addItem(startItem)
        menu.addItem(.separator())
        menu.addItem(item("Open AI Hub", #selector(openWindow)))
        menu.addItem(item("Open on Your Phone…", #selector(openPhone)))
        menu.addItem(.separator())
        // Octavia on the desktop: shown or not, and how much she walks about on her own
        let her = NSMenu()
        octaviaShown.target = self
        her.addItem(octaviaShown)
        her.addItem(.separator())
        for lively in OctaviaWindow.Lively.allCases {
            let choice = item(lively.title, #selector(pickLively(_:)))
            choice.representedObject = lively.rawValue
            octaviaLively.append(choice)
            her.addItem(choice)
        }
        let herItem = NSMenuItem(title: "Octavia", action: nil, keyEquivalent: "")
        herItem.submenu = her
        her.delegate = self
        menu.addItem(herItem)
        menu.addItem(.separator())
        menu.addItem(loginItem)
        menu.addItem(.separator())
        menu.addItem(item("Quit AI Hub", #selector(NSApplication.terminate(_:)), "q", target: NSApp))
        statusItem.menu = menu
        startItem.target = self
        loginItem.target = self
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        loginItem.state = SMAppService.mainApp.status == .enabled ? .on : .off
        octaviaShown.state = octavia.shown ? .on : .off
        for choice in octaviaLively {
            choice.state = choice.representedObject as? String == octavia.lively.rawValue ? .on : .off
        }
    }

    @objc private func toggleOctavia() {
        octavia.shown.toggle()
        if octavia.shown, hub.state != .running { octavia.hide() }  // she comes once the hub runs
    }

    @objc private func pickLively(_ sender: NSMenuItem) {
        if let value = sender.representedObject as? String, let lively = OctaviaWindow.Lively(rawValue: value) {
            octavia.lively = lively
        }
    }

    @objc private func openPhone() { phone.show() }

    @objc private func toggleLogin() {
        do {
            if SMAppService.mainApp.status == .enabled {
                try SMAppService.mainApp.unregister()
            } else {
                try SMAppService.mainApp.register()
            }
        } catch {
            let alert = NSAlert()
            alert.messageText = "Couldn't change Open at Login"
            alert.informativeText = "\(error.localizedDescription)\n\nYou can add AI Hub in System Settings → General → Login Items."
            alert.runModal()
        }
    }

    private func item(_ title: String, _ action: Selector, _ key: String = "", mods: NSEvent.ModifierFlags = .command,
                      target: AnyObject? = nil) -> NSMenuItem {
        let item = NSMenuItem(title: title, action: action, keyEquivalent: key)
        item.keyEquivalentModifierMask = mods
        item.target = target ?? self
        return item
    }

    private func buildMainMenu() {
        let main = NSMenu()
        func submenu(_ title: String, _ items: [NSMenuItem]) {
            let holder = NSMenuItem(title: title, action: nil, keyEquivalent: "")
            let menu = NSMenu(title: title)
            items.forEach(menu.addItem)
            holder.submenu = menu
            main.addItem(holder)
        }
        let web = hubWindow.web
        submenu("AI Hub", [
            item("About AI Hub", #selector(NSApplication.orderFrontStandardAboutPanel(_:)), target: NSApp),
            .separator(),
            item("Open on Your Phone…", #selector(openPhone)),
            .separator(),
            item("Hide AI Hub", #selector(NSApplication.hide(_:)), "h", target: NSApp),
            item("Quit AI Hub", #selector(NSApplication.terminate(_:)), "q", target: NSApp),
        ])
        // the standard edit commands, so copy and paste work in the pages' boxes
        submenu("Edit", [
            item("Undo", Selector(("undo:")), "z").firstResponder(),
            item("Redo", Selector(("redo:")), "z", mods: [.command, .shift]).firstResponder(),
            .separator(),
            item("Cut", #selector(NSText.cut(_:)), "x").firstResponder(),
            item("Copy", #selector(NSText.copy(_:)), "c").firstResponder(),
            item("Paste", #selector(NSText.paste(_:)), "v").firstResponder(),
            item("Select All", #selector(NSText.selectAll(_:)), "a").firstResponder(),
        ])
        submenu("View", [
            item("Home", #selector(goHome), "h", mods: [.command, .shift]),
            item("Reload", #selector(WKWebView.reload(_:)), "r", target: web),
            item("Back", #selector(WKWebView.goBack(_:)), "[", target: web),
            item("Forward", #selector(WKWebView.goForward(_:)), "]", target: web),
            .separator(),
            item("Actual Size", #selector(zoomReset), "0"),
            item("Zoom In", #selector(zoomIn), "+"),
            item("Zoom Out", #selector(zoomOut), "-"),
            .separator(),
            item("Enter Full Screen", #selector(NSWindow.toggleFullScreen(_:)), "f", mods: [.command, .control]).firstResponder(),
        ])
        submenu("Window", [
            item("Minimize", #selector(NSWindow.performMiniaturize(_:)), "m").firstResponder(),
            item("Close", #selector(NSWindow.performClose(_:)), "w").firstResponder(),
            .separator(),
            item("AI Hub", #selector(openWindow), "1"),
        ])
        NSApp.mainMenu = main
    }

    @objc private func goHome() { hubWindow.goHome() }
    @objc private func zoomReset() { hubWindow.web.pageZoom = 1 }
    @objc private func zoomIn() { hubWindow.web.pageZoom = min(3, hubWindow.web.pageZoom + 0.1) }
    @objc private func zoomOut() { hubWindow.web.pageZoom = max(0.5, hubWindow.web.pageZoom - 0.1) }
}

private extension NSMenuItem {
    /// Sent to whatever has focus (a text box, the window), not to the app.
    func firstResponder() -> NSMenuItem {
        target = nil
        return self
    }
}

let app = NSApplication.shared
let delegate = App()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
