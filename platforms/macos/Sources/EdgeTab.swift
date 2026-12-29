import AppKit

// Match desktop/ReceiptTab.cs in logical points, including the torn paper edge.
final class EdgeTab: NSButton {
    static let size = NSSize(width: 36, height: 184)
    // Match the reader's monospace family ("Courier Prime" first, as in receipt.css).
    private static let labelFont: NSFont = NSFont(name: "Courier Prime Bold", size: 12)
        ?? NSFont(name: "Courier Prime", size: 12)
        ?? NSFont.monospacedSystemFont(ofSize: 12, weight: .bold)
    var move: ((CGFloat, NSPoint) -> Void)?
    private var initialPoint = NSPoint.zero
    private var originY: CGFloat = 0
    private var dragging = false

    init() {
        super.init(frame: NSRect(origin: .zero, size: Self.size))
        isBordered = false
        title = ""
        toolTip = "Click to read. Drag to move. Right-click for options."
        setAccessibilityLabel("Open Dawnfold")
    }

    required init?(coder: NSCoder) { fatalError("init(coder:) is unavailable") }

    override var isFlipped: Bool { false }

    override func draw(_ dirtyRect: NSRect) {
        let paper = NSBezierPath()
        paper.move(to: NSPoint(x: bounds.maxX, y: 0))
        for y in stride(from: 0, to: Int(bounds.height), by: 3) {
            paper.line(to: NSPoint(x: y.isMultiple(of: 6) ? 3 : 0, y: y))
        }
        paper.line(to: NSPoint(x: 3, y: bounds.maxY))
        paper.line(to: NSPoint(x: bounds.maxX, y: bounds.maxY))
        paper.close()
        let cream = NSColor(srgbRed: 252/255, green: 247/255, blue: 236/255, alpha: 1)
        let shade = NSColor(srgbRed: 233/255, green: 226/255, blue: 209/255, alpha: 1)
        NSGradient(starting: cream, ending: shade)?.draw(in: paper, angle: 0)
        NSColor(srgbRed: 84/255, green: 107/255, blue: 130/255, alpha: 1).setFill()
        NSRect(x: bounds.maxX - 3, y: 0, width: 3, height: bounds.height).fill()

        let ink = NSColor(srgbRed: 45/255, green: 43/255, blue: 39/255, alpha: 1)
        ink.setStroke()
        let lines = NSBezierPath()
        lines.lineJoinStyle = .round
        lines.lineCapStyle = .round
        lines.lineWidth = 1.35
        let x = bounds.midX
        let top = bounds.maxY - 16
        lines.move(to: NSPoint(x: x - 5, y: top))
        for (dx, dy) in [(5.0, 0.0), (5, 14), (2.5, 12.5), (0, 14), (-2.5, 12.5), (-5, 14)] {
            lines.line(to: NSPoint(x: x + dx, y: top - dy))
        }
        lines.close()
        for y in [4.0, 6.8, 9.6] {
            lines.move(to: NSPoint(x: x - 2.5, y: top - y))
            lines.line(to: NSPoint(x: x + 2.5, y: top - y))
        }
        lines.move(to: NSPoint(x: x + 2, y: 25))
        lines.line(to: NSPoint(x: x - 2, y: 21))
        lines.line(to: NSPoint(x: x + 2, y: 17))
        lines.stroke()

        let label = NSAttributedString(string: "D A W N F O L D", attributes: [
            .font: Self.labelFont, .foregroundColor: ink
        ])
        NSGraphicsContext.saveGraphicsState()
        let transform = NSAffineTransform()
        transform.translateX(by: x, yBy: bounds.midY - 2)
        transform.rotate(byDegrees: -90)
        transform.concat()
        label.draw(at: NSPoint(x: -label.size().width / 2, y: -label.size().height / 2))
        NSGraphicsContext.restoreGraphicsState()
    }

    override func resetCursorRects() { addCursorRect(bounds, cursor: .pointingHand) }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

    override func mouseDown(with event: NSEvent) {
        initialPoint = NSEvent.mouseLocation
        originY = window?.frame.minY ?? 0
        dragging = false
    }

    override func mouseDragged(with event: NSEvent) {
        let point = NSEvent.mouseLocation
        let dy = point.y - initialPoint.y
        guard dragging || abs(dy) >= 4 || abs(point.x - initialPoint.x) >= 4 else { return }
        dragging = true
        move?(originY + dy, point)
    }

    override func mouseUp(with event: NSEvent) {
        if !dragging { performClick(nil) }
    }
}
