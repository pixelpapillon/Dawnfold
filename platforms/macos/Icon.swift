import AppKit

let folder = URL(fileURLWithPath: CommandLine.arguments[1])
let image = NSImage(size: NSSize(width: 1024, height: 1024))
image.lockFocus()
let base = NSBezierPath(roundedRect: NSRect(x: 90, y: 90, width: 844, height: 844),
                        xRadius: 196, yRadius: 196)
let shadow = NSShadow()
shadow.shadowBlurRadius = 30
shadow.shadowOffset = NSSize(width: 0, height: -15)
shadow.shadowColor = NSColor.black.withAlphaComponent(0.24)
NSGraphicsContext.saveGraphicsState()
shadow.set()
NSColor(calibratedRed: 0.97, green: 0.93, blue: 0.84, alpha: 1).setFill()
base.fill()
NSGraphicsContext.restoreGraphicsState()
let ink = NSColor(calibratedRed: 0.20, green: 0.15, blue: 0.12, alpha: 1)
let red = NSColor(calibratedRed: 0.69, green: 0.25, blue: 0.12, alpha: 1)
red.setFill()
NSBezierPath(ovalIn: NSRect(x: 339, y: 480, width: 346, height: 346)).fill()
ink.setFill()
let cup = NSBezierPath()
cup.move(to: NSPoint(x: 277, y: 536))
cup.line(to: NSPoint(x: 699, y: 536))
cup.curve(to: NSPoint(x: 488, y: 294), controlPoint1: NSPoint(x: 699, y: 375),
          controlPoint2: NSPoint(x: 620, y: 294))
cup.curve(to: NSPoint(x: 277, y: 536), controlPoint1: NSPoint(x: 356, y: 294),
          controlPoint2: NSPoint(x: 277, y: 375))
cup.close()
cup.fill()
ink.setStroke()
let handle = NSBezierPath(ovalIn: NSRect(x: 627, y: 369, width: 150, height: 130))
handle.lineWidth = 34
handle.stroke()
NSBezierPath(roundedRect: NSRect(x: 227, y: 231, width: 570, height: 35),
             xRadius: 17, yRadius: 17).fill()
image.unlockFocus()
for size in [16, 32, 128, 256, 512] {
    for scale in [1, 2] {
        let pixels = size * scale
        let rect = NSRect(x: 0, y: 0, width: pixels, height: pixels)
        let bitmap = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: pixels,
            pixelsHigh: pixels, bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true,
            isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: bitmap)
        NSGraphicsContext.current?.imageInterpolation = .high
        image.draw(in: rect)
        NSGraphicsContext.restoreGraphicsState()
        let suffix = scale == 2 ? "@2x" : ""
        let path = folder.appendingPathComponent("icon_\(size)x\(size)\(suffix).png")
        try bitmap.representation(using: .png, properties: [:])!.write(to: path)
    }
}
