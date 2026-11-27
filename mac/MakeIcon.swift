// Draws AI Hub's app icon (a 1024 px PNG): run by build.sh as `swift MakeIcon.swift <out.png>`.

import AppKit

let size: CGFloat = 1024
let image = NSImage(size: NSSize(width: size, height: size))
image.lockFocus()
let inset = size * 0.1  // macOS icons leave a margin around the rounded square
let box = NSRect(x: inset, y: inset, width: size - 2 * inset, height: size - 2 * inset)
let shape = NSBezierPath(roundedRect: box, xRadius: box.width * 0.225, yRadius: box.width * 0.225)
NSGradient(colors: [NSColor(red: 0.42, green: 0.36, blue: 0.98, alpha: 1),
                    NSColor(red: 0.13, green: 0.55, blue: 0.95, alpha: 1)])!.draw(in: shape, angle: -60)
let config = NSImage.SymbolConfiguration(pointSize: box.width * 0.5, weight: .medium)
    .applying(.init(paletteColors: [.white]))
if let symbol = NSImage(systemSymbolName: "sparkles", accessibilityDescription: nil)?.withSymbolConfiguration(config) {
    let s = symbol.size
    symbol.draw(in: NSRect(x: (size - s.width) / 2, y: (size - s.height) / 2, width: s.width, height: s.height))
}
image.unlockFocus()
let rep = NSBitmapImageRep(data: image.tiffRepresentation!)!
try! rep.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: CommandLine.arguments[1]))
