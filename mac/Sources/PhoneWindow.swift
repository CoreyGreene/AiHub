// "Open on your phone": the Mac's address on the home network, as a QR code to scan and as text to copy.

import AppKit
import CoreImage.CIFilterBuiltins

final class PhoneWindow {
    private var window: NSWindow?
    private let port: Int

    init(port: Int) { self.port = port }

    /// The Mac's address on the local network (Wi-Fi or Ethernet), or nil if it isn't on one.
    static func lanAddress() -> String? {
        var list: UnsafeMutablePointer<ifaddrs>?
        guard getifaddrs(&list) == 0, let first = list else { return nil }
        defer { freeifaddrs(list) }
        var found: [String: String] = [:]
        for entry in sequence(first: first, next: { $0.pointee.ifa_next }) {
            let item = entry.pointee
            guard let addr = item.ifa_addr, addr.pointee.sa_family == UInt8(AF_INET),
                  (item.ifa_flags & UInt32(IFF_UP)) != 0, (item.ifa_flags & UInt32(IFF_LOOPBACK)) == 0 else { continue }
            var host = [CChar](repeating: 0, count: Int(NI_MAXHOST))
            if getnameinfo(addr, socklen_t(addr.pointee.sa_len), &host, socklen_t(host.count), nil, 0, NI_NUMERICHOST) == 0 {
                found[String(cString: item.ifa_name)] = String(cString: host)
            }
        }
        // the usual Wi-Fi / Ethernet ones first, then anything that looks like a home network
        for name in ["en0", "en1", "en2", "en3"] { if let a = found[name] { return a } }
        return found.values.first { $0.hasPrefix("192.168.") || $0.hasPrefix("10.") || $0.hasPrefix("172.") }
    }

    func show() {
        let address = Self.lanAddress().map { "http://\($0):\(port)" }
        let panel = window ?? NSWindow(contentRect: NSRect(x: 0, y: 0, width: 340, height: 440),
                                       styleMask: [.titled, .closable], backing: .buffered, defer: false)
        panel.title = "Open on your phone"
        panel.isReleasedWhenClosed = false
        let stack = NSStackView()
        stack.orientation = .vertical
        stack.alignment = .centerX
        stack.spacing = 14
        stack.edgeInsets = NSEdgeInsets(top: 24, left: 24, bottom: 24, right: 24)
        if let address {
            let image = NSImageView(image: Self.qr(address, size: 240))
            image.widthAnchor.constraint(equalToConstant: 240).isActive = true
            image.heightAnchor.constraint(equalToConstant: 240).isActive = true
            let hint = NSTextField(wrappingLabelWithString: "Scan with your phone's camera. Your phone needs to be on the same Wi-Fi as this Mac.")
            hint.alignment = .center
            hint.textColor = .secondaryLabelColor
            let text = NSTextField(labelWithString: address)
            text.font = .monospacedSystemFont(ofSize: 14, weight: .medium)
            text.isSelectable = true
            let copy = NSButton(title: "Copy address", target: nil, action: nil)
            copy.bezelStyle = .rounded
            copy.onClick {
                NSPasteboard.general.clearContents()
                NSPasteboard.general.setString(address, forType: .string)
                copy.title = "Copied"
            }
            [image, text, hint, copy].forEach(stack.addArrangedSubview)
            hint.widthAnchor.constraint(equalToConstant: 280).isActive = true
        } else {
            let text = NSTextField(wrappingLabelWithString: "This Mac isn't on a network right now. Connect it to Wi-Fi, then open this again.")
            text.alignment = .center
            stack.addArrangedSubview(text)
            text.widthAnchor.constraint(equalToConstant: 280).isActive = true
        }
        panel.contentView = stack
        panel.setContentSize(stack.fittingSize)
        panel.center()
        window = panel
        panel.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    private static func qr(_ text: String, size: CGFloat) -> NSImage {
        let filter = CIFilter.qrCodeGenerator()
        filter.message = Data(text.utf8)
        filter.correctionLevel = "M"
        guard let output = filter.outputImage else { return NSImage() }
        let scale = size / output.extent.width
        let scaled = output.transformed(by: CGAffineTransform(scaleX: scale, y: scale))  // sharp squares, not blurred
        let rep = NSCIImageRep(ciImage: scaled)
        let image = NSImage(size: rep.size)
        image.addRepresentation(rep)
        return image
    }
}

// A button that runs a closure when clicked.
private var clickHandlers: [ObjectIdentifier: ClickTarget] = [:]

private final class ClickTarget: NSObject {
    let run: () -> Void
    init(_ run: @escaping () -> Void) { self.run = run }
    @objc func fire() { run() }
}

extension NSButton {
    func onClick(_ run: @escaping () -> Void) {
        let target = ClickTarget(run)
        clickHandlers[ObjectIdentifier(self)] = target
        self.target = target
        self.action = #selector(ClickTarget.fire)
    }
}
