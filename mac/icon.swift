// Draws the app icon: swift mac/icon.swift out.iconset
import AppKit

let out = CommandLine.arguments[1]
try FileManager.default.createDirectory(atPath: out, withIntermediateDirectories: true)
for (points, scale) in [(16, 1), (16, 2), (32, 1), (32, 2), (128, 1), (128, 2), (256, 1), (256, 2), (512, 1), (512, 2)] {
    let n = CGFloat(points * scale)
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: Int(n), pixelsHigh: Int(n), bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    let box = NSRect(x: n * 0.1, y: n * 0.1, width: n * 0.8, height: n * 0.8)
    NSGradient(starting: NSColor(red: 0.13, green: 0.45, blue: 0.62, alpha: 1), ending: NSColor(red: 0.05, green: 0.22, blue: 0.36, alpha: 1))!
        .draw(in: NSBezierPath(roundedRect: box, xRadius: n * 0.18, yRadius: n * 0.18), angle: -90)
    let look = NSImage.SymbolConfiguration(pointSize: n * 0.4, weight: .medium).applying(.init(paletteColors: [.white]))
    let bird = NSImage(systemSymbolName: "bird.fill", accessibilityDescription: nil)!.withSymbolConfiguration(look)!
    bird.draw(in: NSRect(x: (n - bird.size.width) / 2, y: (n - bird.size.height) / 2, width: bird.size.width, height: bird.size.height))
    try rep.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: "\(out)/icon_\(points)x\(points)\(scale == 2 ? "@2x" : "").png"))
}
