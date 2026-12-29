import AppKit
import WebKit

final class SidePanel: NSPanel {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { true }
}

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate {
    let service = Service()
    lazy var receipt = Receipt(origin: service.origin)
    private var connecting = false
    let status = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
    let panel = SidePanel(contentRect: .zero,
                          styleMask: [.borderless, .nonactivatingPanel],
                          backing: .buffered, defer: false)
    let tab = NSPanel(contentRect: NSRect(origin: .zero, size: EdgeTab.size),
                      styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
    private var keyMonitor: Any?
    private var targetScreen: NSScreen?
    private var wantsPanelOpen = false
    private var transitionID = 0
    private var receiptWasOpened = false
    private let panelMotionDistance: CGFloat = 58
    private let panelMotionDuration: TimeInterval = 0.24

    func applicationDidFinishLaunching(_ notification: Notification) {
        status.button?.image = NSImage(systemSymbolName: "cup.and.saucer.fill",
                                       accessibilityDescription: "Dawnfold")
        status.button?.target = self
        status.button?.action = #selector(statusClick)
        status.button?.sendAction(on: [.leftMouseUp, .rightMouseUp])
        status.button?.toolTip = "Dawnfold"
        panel.title = "Dawnfold"
        targetScreen = screen(containing: NSEvent.mouseLocation)
        configureTab()
        panel.isReleasedWhenClosed = false
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.isFloatingPanel = true
        panel.level = .floating
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        panel.hidesOnDeactivate = false
        receipt.view.wantsLayer = true
        // Give WebKit its final viewport before loading the collapsed reader.
        if let screen = targetScreen {
            panel.setFrame(panelFrame(on: screen), display: false)
        }
        panel.contentView = receipt.view
        receipt.collapse = { [weak self] in self?.hide() }
        receipt.failure = { [weak self] reason in self?.showError(reason) }
        keyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] event in
            guard let self, event.window == panel, event.modifierFlags.contains(.command),
                  event.charactersIgnoringModifiers == "w" else { return event }
            hide()
            return nil
        }
        let firstLaunch = !UserDefaults.standard.bool(forKey: "hasLaunched")
        UserDefaults.standard.set(true, forKey: "hasLaunched")
        if firstLaunch || CommandLine.arguments.contains("--open") {
            show()
        } else {
            showTab()
            connect()
        }
    }

    private func configureTab() {
        tab.title = "Dawnfold"
        tab.isOpaque = false
        tab.backgroundColor = .clear
        tab.level = .floating
        tab.hidesOnDeactivate = false
        tab.hasShadow = true
        tab.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        let button = EdgeTab()
        button.target = self
        button.action = #selector(toggle)
        button.menu = optionsMenu()
        button.move = { [weak self] y, point in self?.placeTab(y, point: point) }
        tab.contentView = button
        NotificationCenter.default.addObserver(self, selector: #selector(screenChanged),
            name: NSApplication.didChangeScreenParametersNotification, object: nil)
    }

    private func screen(containing point: NSPoint) -> NSScreen? {
        NSScreen.screens.first { $0.frame.contains(point) } ?? NSScreen.main
    }

    @objc func screenChanged() {
        targetScreen = screen(containing: NSEvent.mouseLocation)
        if wantsPanelOpen {
            // A display reconfiguration is not a user gesture. Keep the panel
            // attached to the new edge instead of animating from the old one.
            transitionID += 1
            let frame = panelFrame(on: targetScreen)
            panel.setFrame(frame, display: true)
            if panel.isVisible {
                panel.makeKeyAndOrderFront(nil)
                finishOpening()
            }
        } else {
            panel.orderOut(nil)
            showTab()
        }
    }

    private func placeTab(_ y: CGFloat, point: NSPoint) {
        guard let screen = screen(containing: point) else { return }
        targetScreen = screen
        let area = screen.visibleFrame
        let distance = max(1, area.height - tab.frame.height)
        let origin = min(area.maxY - tab.frame.height, max(area.minY, y))
        tab.setFrameOrigin(NSPoint(x: area.maxX - tab.frame.width, y: origin))
        UserDefaults.standard.set((origin - area.minY) / distance, forKey: "tabPosition")
    }

    private func showTab() {
        guard let screen = targetScreen ?? NSScreen.main else { return }
        let area = screen.visibleFrame
        let fraction = UserDefaults.standard.object(forKey: "tabPosition") as? CGFloat ?? 0.78
        let y = area.minY + (area.height - tab.frame.height) * fraction
        tab.setFrameOrigin(NSPoint(x: area.maxX - tab.frame.width, y: y))
        tab.orderFrontRegardless()
    }

    @objc func statusClick() {
        if NSApp.currentEvent?.type == .rightMouseUp, let button = status.button {
            optionsMenu().popUp(positioning: nil, at: NSPoint(x: 0, y: button.bounds.minY), in: button)
        } else {
            toggle()
        }
    }

    private func optionsMenu() -> NSMenu {
        let menu = NSMenu()
        let toggleItem = menu.addItem(withTitle: panel.isVisible ? "Collapse Dawnfold" : "Open Dawnfold",
                                      action: #selector(toggle), keyEquivalent: "")
        toggleItem.target = self
        menu.addItem(withTitle: "Open in browser", action: #selector(openBrowser),
                     keyEquivalent: "").target = self
        menu.addItem(withTitle: "Reconnect", action: #selector(reconnect), keyEquivalent: "").target = self
        menu.addItem(.separator())
        menu.addItem(withTitle: "Quit Dawnfold", action: #selector(NSApplication.terminate(_:)),
                     keyEquivalent: "q").target = NSApp
        return menu
    }

    @objc func openBrowser() {
        NSWorkspace.shared.open(URL(string: service.origin + "/")!)
    }

    @objc func reconnect() {
        show()
        connect()
    }

    private func connect() {
        guard !connecting else { return }
        connecting = true
        Task {
            defer { connecting = false }
            do {
                try await service.connect()
                receipt.load()
            } catch { showError(error.localizedDescription) }
        }
    }

    private func showError(_ reason: String) {
        guard panel.isVisible else { return }
        let alert = NSAlert()
        alert.messageText = "Dawnfold"
        alert.informativeText = reason
        alert.addButton(withTitle: "Reconnect")
        alert.addButton(withTitle: "Close")
        alert.beginSheetModal(for: panel) { [weak self] response in
            if response == .alertFirstButtonReturn { self?.connect() }
            else { self?.hide() }
        }
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        show()
        return false
    }

    @objc func toggle() {
        if wantsPanelOpen { hide() } else { show() }
    }

    func show() {
        let wasOpening = wantsPanelOpen
        wantsPanelOpen = true
        guard !wasOpening || !panel.isVisible else {
            panel.makeKeyAndOrderFront(nil)
            if receipt.ready { receipt.opened() }
            return
        }
        transitionID += 1
        let currentTransition = transitionID
        guard let screen = targetScreen ?? NSScreen.main else { return }
        tab.orderOut(nil)
        let finalFrame = panelFrame(on: screen)
        let edge = CGMutablePath()
        edge.move(to: CGPoint(x: 0, y: 2))
        for x in stride(from: 4, to: Int(finalFrame.width), by: 4) {
            edge.addLine(to: CGPoint(x: x, y: x.isMultiple(of: 8) ? 2 : 0))
        }
        edge.addLine(to: CGPoint(x: finalFrame.width, y: 2))
        edge.addLine(to: CGPoint(x: finalFrame.width, y: finalFrame.height - 2))
        for x in stride(from: (Int(finalFrame.width) - 1) / 4 * 4, through: 0, by: -4) {
            edge.addLine(to: CGPoint(x: CGFloat(x),
                                     y: x.isMultiple(of: 8) ? finalFrame.height - 2 : finalFrame.height))
        }
        edge.closeSubpath()
        let mask = CAShapeLayer()
        mask.path = edge
        receipt.view.layer?.mask = mask
        receiptWasOpened = false

        let reduceMotion = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        let startingFrame = panel.isVisible
            ? panel.frame
            : finalFrame.offsetBy(dx: panelMotionDistance, dy: 0)
        if !panel.isVisible {
            panel.alphaValue = reduceMotion ? 1 : 0.68
        }
        panel.setFrame(startingFrame, display: true)
        panel.makeKeyAndOrderFront(nil)

        guard !reduceMotion else {
            panel.setFrame(finalFrame, display: true)
            finishOpening()
            return
        }

        NSAnimationContext.runAnimationGroup { context in
            context.duration = panelMotionDuration
            context.timingFunction = CAMediaTimingFunction(controlPoints: 0.22, 0.65, 0.27, 1)
            context.allowsImplicitAnimation = true
            panel.animator().setFrame(finalFrame, display: true)
            panel.animator().alphaValue = 1
        } completionHandler: { [weak self] in
            Task { @MainActor [weak self] in
                guard let self, self.transitionID == currentTransition, self.wantsPanelOpen else { return }
                self.finishOpening()
            }
        }
    }

    func hide() {
        guard wantsPanelOpen, panel.attachedSheet == nil else { return }
        wantsPanelOpen = false
        transitionID += 1
        let currentTransition = transitionID
        guard panel.isVisible else {
            showTab()
            return
        }

        let reduceMotion = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        guard !reduceMotion else {
            panel.orderOut(nil)
            showTab()
            return
        }

        let destination = panelFrame(on: targetScreen).offsetBy(dx: panelMotionDistance, dy: 0)
        NSAnimationContext.runAnimationGroup { context in
            context.duration = panelMotionDuration
            context.timingFunction = CAMediaTimingFunction(controlPoints: 0.22, 0.65, 0.27, 1)
            context.allowsImplicitAnimation = true
            panel.animator().setFrame(destination, display: true)
            panel.animator().alphaValue = 0.68
        } completionHandler: { [weak self] in
            Task { @MainActor [weak self] in
                guard let self, self.transitionID == currentTransition, !self.wantsPanelOpen else { return }
                self.panel.orderOut(nil)
                self.showTab()
            }
        }
    }

    private func panelFrame(on screen: NSScreen?) -> NSRect {
        guard let screen else { return panel.frame }
        let area = screen.visibleFrame
        let width = min(364, area.width)
        let height = min(620, (area.height * 0.8).rounded())
        return NSRect(x: area.maxX - width, y: area.midY - height / 2,
                      width: width, height: height)
    }

    private func finishOpening() {
        guard wantsPanelOpen else { return }
        panel.setFrame(panelFrame(on: targetScreen ?? NSScreen.main), display: true)
        panel.alphaValue = 1
        panel.makeKeyAndOrderFront(nil)
        if !receiptWasOpened, receipt.ready {
            receiptWasOpened = true
            receipt.opened()
        } else if !receipt.ready, !receipt.view.isLoading {
            connect()
        }
    }

    func applicationWillTerminate(_ notification: Notification) {
        receipt.close()
        if let keyMonitor { NSEvent.removeMonitor(keyMonitor) }
        NotificationCenter.default.removeObserver(self)
        service.stop()
    }
}

@main
struct Dawnfold {
    @MainActor static func main() {
        let app = NSApplication.shared
        let delegate = AppDelegate()
        app.delegate = delegate
        app.setActivationPolicy(.accessory)
        app.run()
        withExtendedLifetime(delegate) {}
    }
}
