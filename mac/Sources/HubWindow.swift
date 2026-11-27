// The window: AI Hub's own pages (the tiles, each tool, the bar), exactly as in a browser. The mic works in it
// (Talk, the 🎤 buttons), files can be picked and downloaded, and links to other sites open in the browser.

import AppKit
import WebKit

final class HubWindow: NSObject, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate {
    let window: NSWindow
    let web: WKWebView
    private let home: URL
    var onClose: (() -> Void)?

    init(home: URL) {
        self.home = home
        let config = WKWebViewConfiguration()
        config.mediaTypesRequiringUserActionForPlayback = []  // Talk's answers play as they come
        config.preferences.javaScriptCanOpenWindowsAutomatically = true
        config.preferences.isElementFullscreenEnabled = true
        web = WKWebView(frame: .zero, configuration: config)
        web.allowsBackForwardNavigationGestures = true
        web.allowsMagnification = true
        web.setValue(false, forKey: "drawsBackground")  // no white flash before the page's own dark colors
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1200, height: 860),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        super.init()
        window.title = "AI Hub"
        window.appearance = NSAppearance(named: .darkAqua)  // a dark title bar (to drag it by), like the pages
        window.backgroundColor = NSColor(red: 0.07, green: 0.08, blue: 0.10, alpha: 1)
        window.contentView = web
        window.minSize = NSSize(width: 380, height: 480)
        window.isReleasedWhenClosed = false
        window.delegate = self
        window.center()
        window.setFrameAutosaveName("AIHubWindow")
        web.navigationDelegate = self
        web.uiDelegate = self
    }

    func show() {
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    func goHome() { web.load(URLRequest(url: home)) }

    /// A plain page while the hub starts (or if it couldn't).
    func showMessage(_ title: String, _ detail: String = "") {
        let esc = { (s: String) in s.replacingOccurrences(of: "&", with: "&amp;").replacingOccurrences(of: "<", with: "&lt;") }
        web.loadHTMLString("""
            <!doctype html><meta name="viewport" content="width=device-width">
            <body style="margin:0;height:100vh;display:grid;place-items:center;background:#121419;color:#e8eaf0;
              font:16px -apple-system,system-ui,sans-serif;text-align:center">
            <div style="max-width:30em;padding:24px"><h2 style="font-weight:600">\(esc(title))</h2>
            <p style="color:#9aa0ad;white-space:pre-wrap;word-break:break-word">\(esc(detail))</p></div>
            """, baseURL: nil)
    }

    func windowWillClose(_ notification: Notification) { onClose?() }

    // ---- the hub's own pages stay here; other sites open in the browser ----

    private func isHub(_ url: URL?) -> Bool {
        guard let url, let host = url.host else { return url?.scheme == "about" || url?.scheme == "blob" || url?.scheme == "data" }
        return (host == "localhost" || host == "127.0.0.1") && url.port == home.port
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if action.shouldPerformDownload {
            decisionHandler(.download)
        } else if action.targetFrame?.isMainFrame != false, !isHub(action.request.url),
                  let url = action.request.url, url.scheme == "http" || url.scheme == "https" {
            NSWorkspace.shared.open(url)
            decisionHandler(.cancel)
        } else {
            decisionHandler(.allow)
        }
    }

    func webView(_ webView: WKWebView, decidePolicyFor response: WKNavigationResponse,
                 decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        let disposition = (response.response as? HTTPURLResponse)?.value(forHTTPHeaderField: "Content-Disposition") ?? ""
        decisionHandler(!response.canShowMIMEType || disposition.lowercased().hasPrefix("attachment") ? .download : .allow)
    }

    // a link meant for a new tab: here if it's the hub, else the browser
    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = action.request.url {
            if isHub(url) { webView.load(action.request) } else { NSWorkspace.shared.open(url) }
        }
        return nil
    }

    // ---- the mic, for the hub's own pages ----

    func webView(_ webView: WKWebView, requestMediaCapturePermissionFor origin: WKSecurityOrigin,
                 initiatedByFrame frame: WKFrameInfo, type: WKMediaCaptureType,
                 decisionHandler: @escaping (WKPermissionDecision) -> Void) {
        let local = origin.host == "localhost" || origin.host == "127.0.0.1"
        decisionHandler(local && type == .microphone ? .grant : .deny)
    }

    // ---- picking files (a picture for 3D AI, a start picture for Movie AI) ----

    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.canChooseDirectories = parameters.allowsDirectories
        panel.beginSheetModal(for: window) { completionHandler($0 == .OK ? panel.urls : nil) }
    }

    // ---- downloads go to Downloads ----

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }

    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) {
        download.delegate = self
    }

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String,
                  completionHandler: @escaping (URL?) -> Void) {
        let folder = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask)[0]
        let name = suggestedFilename.isEmpty ? "download" : suggestedFilename
        var target = folder.appendingPathComponent(name)
        let stem = target.deletingPathExtension().lastPathComponent, ext = target.pathExtension
        var n = 2
        while FileManager.default.fileExists(atPath: target.path) {
            target = folder.appendingPathComponent(ext.isEmpty ? "\(stem) \(n)" : "\(stem) \(n).\(ext)")
            n += 1
        }
        completionHandler(target)
    }

    func downloadDidFinish(_ download: WKDownload) {
        // bounce the Downloads stack in the Dock, like a browser does
        if let path = download.progress.fileURL?.path {
            DistributedNotificationCenter.default().post(name: .init("com.apple.DownloadFileFinished"), object: path)
        }
    }
}
