// Octavia on the desktop: a see-through window over a whole screen (the main one, until she's sent to another), in
// front of other windows and the Dock, showing the hub's octavia.html (her 3D model, walking about, reacting to Talk).
// Clicks pass through it everywhere but on her: the app tells her page where the pointer is, and her page says when
// it's on her ({over}), or that she's holding it (picked up: {over: true} till she lets go). It isn't shown over apps
// in full screen.
//
// Going to the other monitor: as she sets off, her page says {prepare: side}, and a second window (her page again,
// told to wait off its edge: ?arrive=) opens on the screen on that side. Once it's ready, her page tells it where she
// is as she nears the edge ({mirror}), so she runs off one screen and onto the other at once, both halves showing.
// When she's gone from the first ({move: side, handoff}), the second one carries on as hers and the first closes.
// If it wasn't ready, the old way: her window moves to that screen and she walks in from its edge.

import AppKit
import ApplicationServices
import WebKit

final class OctaviaWindow: NSObject, WKNavigationDelegate, WKScriptMessageHandler {
    enum Lively: String, CaseIterable {
        case still, calm, lively
        var title: String { rawValue.capitalized }
    }

    private var window: NSWindow
    private var web: WKWebView
    /// the one opened on the next screen as she heads there, till she's on it (then it's hers: window and web)
    private var incoming: (window: NSWindow, web: WKWebView, screen: NSScreen, ready: Bool)?
    private let page: URL
    private var loaded = false

    var shown: Bool {
        get { UserDefaults.standard.object(forKey: "OctaviaShown") as? Bool ?? true }
        set {
            UserDefaults.standard.set(newValue, forKey: "OctaviaShown")
            newValue ? show() : hide()
        }
    }

    /// How much she wanders: kept by the hub (the AI Assistant page sets it too); her page follows it.
    var lively: Lively {
        get { Lively(rawValue: (Self.request(avatar, body: nil)?["lively"] as? String) ?? "") ?? .calm }
        set {
            _ = Self.request(avatar, body: ["lively": newValue.rawValue])
            web.evaluateJavaScript("window.octavia && octavia.setLively('\(newValue.rawValue)')")
        }
    }

    private let avatar: URL

    init(hub: URL) {
        page = hub.appendingPathComponent("hub/octavia.html")
        avatar = hub.appendingPathComponent("hub/api/avatar")
        (window, web) = Self.stage()
        super.init()
        web.configuration.userContentController.add(self, name: "octavia")
        web.navigationDelegate = self
        NotificationCenter.default.addObserver(forName: NSApplication.didChangeScreenParametersNotification,
                                               object: nil, queue: .main) { [weak self] _ in
            self?.place()
            self?.tellScreens()
        }
        // where the pointer is, for her page (to know when it's on her: then her window takes the click)
        Timer.scheduledTimer(withTimeInterval: 1.0 / 30, repeats: true) { [weak self] _ in self?.tellPointer() }
        // the Dock's icons move as apps open and close: tell her page where they are now and then, and just after an
        // app opens or quits (once the Dock has slid its icons over)
        Timer.scheduledTimer(withTimeInterval: 30, repeats: true) { [weak self] _ in self?.tellDock() }
        for name in [NSWorkspace.didLaunchApplicationNotification, NSWorkspace.didTerminateApplicationNotification] {
            NSWorkspace.shared.notificationCenter.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) { self?.tellDock() }
            }
        }
        // their real positions need Accessibility: ask once (macOS shows its own prompt; without it, an estimate)
        if !AXIsProcessTrusted() && !UserDefaults.standard.bool(forKey: "OctaviaAskedAccessibility") {
            UserDefaults.standard.set(true, forKey: "OctaviaAskedAccessibility")
            _ = AXIsProcessTrustedWithOptions([kAXTrustedCheckOptionPrompt.takeUnretainedValue(): true] as CFDictionary)
        }
    }

    /// A see-through window showing her page, along the bottom of a screen.
    private static func stage() -> (NSWindow, WKWebView) {
        let config = WKWebViewConfiguration()
        config.mediaTypesRequiringUserActionForPlayback = []
        config.userContentController = WKUserContentController()
        let web = OctaviaWebView(frame: .zero, configuration: config)
        web.setValue(false, forKey: "drawsBackground")  // see-through: only she shows
        web.underPageBackgroundColor = .clear
        let window = NSWindow(contentRect: .zero, styleMask: .borderless, backing: .buffered, defer: false)
        window.isOpaque = false
        window.backgroundColor = .clear
        window.hasShadow = false
        window.ignoresMouseEvents = true
        window.isReleasedWhenClosed = false
        // just above the Dock, so she walks in front of it; on every desktop, but not over full-screen apps
        window.level = NSWindow.Level(rawValue: Int(CGWindowLevelForKey(.dockWindow)) + 1)
        window.collectionBehavior = [.canJoinAllSpaces, .stationary, .ignoresCycle]
        window.contentView = web
        return (window, web)
    }

    // ---- the Dock, for polishing its icons and looking in its Trash ----

    /// Tell her page where the Dock's icons are on her screen (or that the Dock isn't on it).
    private func tellDock() {
        guard let here = screen else { return }
        let dockDefaults = UserDefaults(suiteName: "com.apple.dock")
        let atBottom = (dockDefaults?.string(forKey: "orientation") ?? "bottom") == "bottom"
        let onMain = NSScreen.screens.first.map { Self.id($0) == Self.id(here) } ?? false  // the Dock lives there
        var info: [String: Any] = ["here": false, "icons": []]
        if atBottom && onMain {
            let icons = Self.dockIcons(on: here) ?? Self.estimatedIcons(on: here, tile: dockDefaults?.double(forKey: "tilesize") ?? 0)
            info = ["here": true, "icons": icons, "estimated": !AXIsProcessTrusted()]
        }
        // how many things are in the Trash (asked of Finder, off the main thread): she only rummages in a full one
        DispatchQueue.global().async { [weak self] in
            info["trash"] = atBottom && onMain ? Self.trashCount() : 0
            guard let data = try? JSONSerialization.data(withJSONObject: info),
                  let json = String(data: data, encoding: .utf8) else { return }
            DispatchQueue.main.async { self?.web.evaluateJavaScript("window.octavia && octavia.setDock(\(json))") }
        }
    }

    /// Things in the Trash, from Finder (the Trash folder itself is closed to apps); -1 if Finder won't say.
    private static func trashCount() -> Int {
        var error: NSDictionary?
        let result = NSAppleScript(source: "tell application \"Finder\" to count items of trash")?.executeAndReturnError(&error)
        return error == nil ? Int(result?.int32Value ?? 0) : -1
    }

    /// Empty the Trash, through Finder (as its Empty Trash does): she asks once she has rummaged in it, and only when
    /// you asked her to (Talk's empty_trash, which asks you first).
    private func emptyTrash() {
        DispatchQueue.global().async { [weak self] in
            var error: NSDictionary?
            NSAppleScript(source: "tell application \"Finder\" to empty trash")?.executeAndReturnError(&error)
            if let error { NSLog("Emptying the Trash didn't work: \(error)") }
            DispatchQueue.main.async { self?.tellDock() }
        }
    }

    /// The Dock's icons, read through Accessibility: [{name, x, w, y}] in her screen's points (x from its left,
    /// y up from its bottom); nil without the permission.
    private static func dockIcons(on screen: NSScreen) -> [[String: Any]]? {
        guard AXIsProcessTrusted(),
              let dock = NSRunningApplication.runningApplications(withBundleIdentifier: "com.apple.dock").first else { return nil }
        func value(_ element: AXUIElement, _ key: String) -> CFTypeRef? {
            var out: CFTypeRef?
            return AXUIElementCopyAttributeValue(element, key as CFString, &out) == .success ? out : nil
        }
        guard let lists = value(AXUIElementCreateApplication(dock.processIdentifier), kAXChildrenAttribute) as? [AXUIElement],
              let list = lists.first, let items = value(list, kAXChildrenAttribute) as? [AXUIElement] else { return nil }
        let top = NSScreen.screens.first?.frame.height ?? screen.frame.height  // Accessibility measures from the top
        var icons: [[String: Any]] = []
        for item in items {
            if (value(item, kAXSubroleAttribute) as? String) == "AXSeparatorDockItem" { continue }
            var at = CGPoint.zero, size = CGSize.zero
            guard let p = value(item, kAXPositionAttribute), let z = value(item, kAXSizeAttribute) else { continue }
            AXValueGetValue(p as! AXValue, .cgPoint, &at)
            AXValueGetValue(z as! AXValue, .cgSize, &size)
            icons.append(["name": value(item, kAXTitleAttribute) as? String ?? "", "w": size.width,
                          "x": at.x - screen.frame.minX + size.width / 2,
                          "y": top - (at.y + size.height / 2) - screen.frame.minY])
        }
        return icons.isEmpty ? nil : icons
    }

    /// Without Accessibility: icons spread evenly across the middle of the screen (the Dock's usual span on a wide
    /// screen with many apps), the last being the Trash.
    private static func estimatedIcons(on screen: NSScreen, tile: Double) -> [[String: Any]] {
        let size = tile > 0 ? tile : 48, width = screen.frame.width
        let left = width * 0.131, right = width * 0.873, pitch = size * 1.08
        let count = max(2, Int((right - left) / pitch))
        return (0..<count).map { i in
            ["name": i == count - 1 ? "Trash" : "Icon", "w": size, "x": left + (Double(i) + 0.5) * pitch, "y": size * 0.6 + 4]
        }
    }

    // ---- which screen she's on ----

    private static func id(_ screen: NSScreen) -> Int {
        (screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber)?.intValue ?? 0
    }

    /// Where she is: the screen she was sent to (remembered), if it's still there; else the main one.
    private var screen: NSScreen? {
        let saved = UserDefaults.standard.integer(forKey: "OctaviaScreen")
        return NSScreen.screens.first { Self.id($0) == saved } ?? NSScreen.screens.first
    }

    /// The nearest other screen to that side of hers ("left" or "right"), if there is one.
    private func neighbour(_ side: String) -> NSScreen? {
        guard let here = screen else { return nil }
        let others = NSScreen.screens.filter { Self.id($0) != Self.id(here) }
        let onSide = others.filter { side == "left" ? $0.frame.midX < here.frame.midX : $0.frame.midX > here.frame.midX }
        return onSide.min { abs($0.frame.midX - here.frame.midX) < abs($1.frame.midX - here.frame.midX) }
    }

    /// Tell her page how many screens there are, and which side of hers the other one is on.
    private func tellScreens() {
        let other = neighbour("right") != nil ? "'right'" : neighbour("left") != nil ? "'left'" : "null"
        web.evaluateJavaScript("window.octavia && octavia.setScreens({count: \(NSScreen.screens.count), other: \(other)})")
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) { tellScreens() }

    // her page: {hello} when it starts (its live feeds can keep it from ever "finishing" loading), {prepare: side}
    // as she sets off for the other monitor, {mirror: {...}} as she nears its edge, {move: side} when she has walked
    // off that edge, {stay} if she was sent somewhere else on the way, {emptyTrash} when she empties it, or {dock}
    // as she sets off for a Dock icon (its positions, fresh). The waiting page (incoming) says {ready} once she's
    // loaded in it.
    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        guard let body = message.body as? [String: Any] else { return }
        if let incoming, message.webView === incoming.web {
            if body["ready"] != nil {
                self.incoming?.ready = true
                web.evaluateJavaScript("octavia.partnerReady()")
            }
            return
        }
        guard message.webView === web else { return }  // a page closed a moment ago
        if let mirror = body["mirror"] {
            guard let incoming, incoming.ready, let data = try? JSONSerialization.data(withJSONObject: mirror),
                  let json = String(data: data, encoding: .utf8) else { return }
            incoming.web.evaluateJavaScript("octavia.mirror(\(json))")
            return
        }
        if let side = body["prepare"] as? String {
            prepare(side)
            return
        }
        if body["stay"] != nil {
            dropIncoming()
            return
        }
        if let over = body["over"] as? Bool {  // the pointer is on her (or she's holding it): her window takes clicks
            window.ignoresMouseEvents = !over
            return
        }
        if body["hello"] != nil {
            window.ignoresMouseEvents = true  // (a page that reloaded while she held the pointer)
            tellScreens()
            tellDock()
            return
        }
        if body["emptyTrash"] != nil {
            emptyTrash()
            return
        }
        if body["dock"] != nil {  // she's setting off for a Dock icon: where they are right now
            tellDock()
            return
        }
        guard let side = body["move"] as? String, let next = neighbour(side) else { return }
        if let incoming, incoming.ready, Self.id(incoming.screen) == Self.id(next) {
            handOver()
            return
        }
        dropIncoming()
        UserDefaults.standard.set(Self.id(next), forKey: "OctaviaScreen")
        place()
        let from = side == "right" ? "left" : "right"  // going right, she comes in at the new screen's left edge
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) { [weak self] in  // the page sees its new width first
            self?.web.evaluateJavaScript("octavia.enter('\(from)')")
            self?.tellScreens()
            self?.tellDock()
        }
    }

    // ---- crossing to the other monitor ----

    /// She's setting off for the screen on that side: open her page there, waiting off its near edge.
    private func prepare(_ side: String) {
        dropIncoming()
        guard let next = neighbour(side), window.isVisible else { return }
        let from = side == "right" ? "left" : "right"
        let (window, web) = Self.stage()
        web.configuration.userContentController.add(self, name: "octavia")
        Self.place(window, on: next)
        var url = URLComponents(url: page, resolvingAgainstBaseURL: false)!
        url.queryItems = [URLQueryItem(name: "arrive", value: from)]
        web.load(URLRequest(url: url.url!))
        window.orderFrontRegardless()
        incoming = (window, web, next, false)
    }

    /// She's off her screen and on the next: the waiting page is hers now; the old one closes.
    private func handOver() {
        guard let incoming else { return }
        let (oldWindow, oldWeb) = (window, web)
        oldWeb.navigationDelegate = nil
        oldWeb.configuration.userContentController.removeScriptMessageHandler(forName: "octavia")
        (window, web) = (incoming.window, incoming.web)
        web.navigationDelegate = self
        self.incoming = nil
        UserDefaults.standard.set(Self.id(incoming.screen), forKey: "OctaviaScreen")
        web.evaluateJavaScript("octavia.takeOver()")
        tellScreens()
        tellDock()
        oldWindow.orderOut(nil)
        oldWeb.load(URLRequest(url: URL(string: "about:blank")!))
    }

    /// The waiting page isn't wanted (she went elsewhere, or she's hidden): close it.
    private func dropIncoming() {
        guard let incoming else { return }
        self.incoming = nil
        incoming.web.configuration.userContentController.removeScriptMessageHandler(forName: "octavia")
        incoming.window.orderOut(nil)
        incoming.web.load(URLRequest(url: URL(string: "about:blank")!))
    }

    /// Where the pointer is, in her window (points: x from its left, y up from its bottom), when it has moved.
    private var pointerWas = CGPoint(x: -1, y: -1)
    private func tellPointer() {
        guard window.isVisible else { return }
        let at = NSEvent.mouseLocation
        guard at != pointerWas else { return }
        pointerWas = at
        let f = window.frame
        web.evaluateJavaScript("window.octavia && octavia.pointer(\(at.x - f.minX), \(at.y - f.minY))")
    }

    /// Her whole screen.
    private func place() {
        guard let screen else { return }
        Self.place(window, on: screen)
    }

    private static func place(_ window: NSWindow, on screen: NSScreen) {
        window.setFrame(screen.frame, display: true)
    }

    /// Show her (if she's wanted): once the hub is running.
    func show() {
        guard shown else { return }
        place()
        if !loaded {
            web.load(URLRequest(url: page))
            loaded = true
        }
        window.orderFrontRegardless()
    }

    /// A quick call to the hub on this Mac (a menu waits for it, so at most half a second): its answer, or nil.
    private static func request(_ url: URL, body: [String: Any]?) -> [String: Any]? {
        var req = URLRequest(url: url, timeoutInterval: 0.5)
        if let body {
            req.httpMethod = "POST"
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        }
        var answer: [String: Any]?
        let done = DispatchSemaphore(value: 0)
        URLSession.shared.dataTask(with: req) { data, _, _ in
            answer = data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
            done.signal()
        }.resume()
        _ = done.wait(timeout: .now() + 0.6)
        return answer
    }

    /// Hide her (and stop drawing her): when she isn't wanted, or the hub stops.
    func hide() {
        dropIncoming()
        window.orderOut(nil)
        web.load(URLRequest(url: URL(string: "about:blank")!))
        loaded = false
    }
}

/// Her page's view: takes a click at once, without the app being in front first (a double-click on her).
final class OctaviaWebView: WKWebView {
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
}
