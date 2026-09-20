import AppKit
import Foundation

// The app icon, drawn rather than shipped: the same mark as the GTK icons, so
// one source of truth for the shape and no binary in the tree.

let canvas = 128.0
let sizes = [16, 32, 64, 128, 256, 512, 1024]
let entries = [
    ("icon_16x16.png", 16), ("icon_16x16@2x.png", 32),
    ("icon_32x32.png", 32), ("icon_32x32@2x.png", 64),
    ("icon_128x128.png", 128), ("icon_128x128@2x.png", 256),
    ("icon_256x256.png", 256), ("icon_256x256@2x.png", 512),
    ("icon_512x512.png", 512), ("icon_512x512@2x.png", 1024),
]

func color(_ hex: UInt32) -> NSColor {
    NSColor(
        srgbRed: Double((hex >> 16) & 0xFF) / 255,
        green: Double((hex >> 8) & 0xFF) / 255,
        blue: Double(hex & 0xFF) / 255,
        alpha: 1
    )
}

/// The speech bubble with its tail, in the 128-unit space the SVG uses.
func bubble() -> NSBezierPath {
    let path = NSBezierPath(roundedRect: NSRect(x: 12, y: 42, width: 104, height: 76),
                            xRadius: 18, yRadius: 18)
    let tail = NSBezierPath()
    tail.move(to: NSPoint(x: 42, y: 52))
    tail.line(to: NSPoint(x: 62, y: 52))
    tail.line(to: NSPoint(x: 30, y: 18))
    tail.close()
    path.append(tail)
    return path
}

func mark() -> NSBezierPath {
    let chevron = NSBezierPath()
    chevron.lineWidth = 10
    chevron.lineCapStyle = .round
    chevron.lineJoinStyle = .round
    chevron.move(to: NSPoint(x: 38, y: 96))
    chevron.line(to: NSPoint(x: 56, y: 82))
    chevron.line(to: NSPoint(x: 38, y: 68))
    return chevron
}

func render(size: Int) -> Data? {
    guard let rep = NSBitmapImageRep(
        bitmapDataPlanes: nil, pixelsWide: size, pixelsHigh: size,
        bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
        colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0
    ) else { return nil }
    guard let context = NSGraphicsContext(bitmapImageRep: rep) else { return nil }
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = context
    let scale = Double(size) / canvas
    let transform = NSAffineTransform()
    transform.scale(by: scale)
    transform.concat()

    let shape = bubble()
    NSGradient(starting: color(0xC061CB), ending: color(0x9141AC))?.draw(in: shape, angle: -90)
    NSColor.white.withAlphaComponent(0.3).setStroke()
    let rim = NSBezierPath(roundedRect: NSRect(x: 13, y: 43, width: 102, height: 74),
                           xRadius: 17, yRadius: 17)
    rim.lineWidth = 2
    rim.stroke()

    NSColor(white: 0.25, alpha: 0.35).setStroke()
    let shadow = mark()
    var shift = AffineTransform.identity
    shift.translate(x: 0, y: -2)
    shadow.transform(using: shift)
    shadow.stroke()
    NSColor(white: 0.25, alpha: 0.35).setFill()
    NSBezierPath(roundedRect: NSRect(x: 66, y: 52, width: 28, height: 10), xRadius: 5, yRadius: 5).fill()

    NSColor.white.setStroke()
    mark().stroke()
    NSColor.white.setFill()
    NSBezierPath(roundedRect: NSRect(x: 66, y: 54, width: 28, height: 10), xRadius: 5, yRadius: 5).fill()

    NSGraphicsContext.restoreGraphicsState()
    return rep.representation(using: .png, properties: [:])
}

let arguments = CommandLine.arguments
guard arguments.count == 2 else {
    FileHandle.standardError.write(Data("usage: minx-icon <path to AppIcon.icns>\n".utf8))
    exit(2)
}

let target = URL(fileURLWithPath: arguments[1])
let iconset = target.deletingLastPathComponent().appendingPathComponent("Minx.iconset")
try? FileManager.default.removeItem(at: iconset)
try FileManager.default.createDirectory(at: iconset, withIntermediateDirectories: true)

var drawn: [Int: Data] = [:]
for size in sizes {
    guard let data = render(size: size) else {
        FileHandle.standardError.write(Data("minx-icon: cannot render \(size)px\n".utf8))
        exit(1)
    }
    drawn[size] = data
}
for (name, size) in entries {
    try drawn[size]?.write(to: iconset.appendingPathComponent(name))
}

let iconutil = Process()
iconutil.executableURL = URL(fileURLWithPath: "/usr/bin/iconutil")
iconutil.arguments = ["-c", "icns", iconset.path, "-o", target.path]
try iconutil.run()
iconutil.waitUntilExit()
try? FileManager.default.removeItem(at: iconset)
exit(iconutil.terminationStatus)
