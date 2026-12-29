import AppKit
import WebKit

@MainActor
final class Receipt: NSObject, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler, WKDownloadDelegate {
    let address: URL
    let view: WKWebView
    var collapse: (() -> Void)?
    var failure: ((String) -> Void)?
    private(set) var ready = false

    init(origin: String) {
        address = URL(string: origin + "/desktop")!
        let config = WKWebViewConfiguration()
        // Adapt the existing WebView2 host contract without forking the shared reader.
        let bridge = """
        if (location.origin === '\(origin)' && location.pathname === '/desktop') {
            if (document.documentElement) document.documentElement.setAttribute('data-macos', '');
            const channel = new EventTarget();
            channel.postMessage = value => window.webkit.messageHandlers.dawnfold.postMessage(value);
            window.chrome = { webview: channel };
        }
        """
        config.userContentController.addUserScript(WKUserScript(
            source: bridge, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        view = WKWebView(frame: .zero, configuration: config)
        super.init()
        config.userContentController.add(self, name: "dawnfold")
        view.navigationDelegate = self
        view.uiDelegate = self
        view.underPageBackgroundColor = NSColor(srgbRed: 243/255, green: 240/255, blue: 233/255, alpha: 1)
    }

    func load() {
        ready = false
        view.load(URLRequest(url: address, cachePolicy: .reloadIgnoringLocalCacheData))
    }

    func opened() {
        guard ready else { return }
        view.window?.makeFirstResponder(view)
        view.evaluateJavaScript("""
            window.chrome.webview.dispatchEvent(new MessageEvent('message', {data: 'receipt-opened'}))
        """)
    }

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.frameInfo.isMainFrame, message.frameInfo.request.url == address,
              view.url == address else { return }
        switch message.body as? String {
        case "collapse": collapse?()
        case "choose-project": chooseProject()
        default: break
        }
    }

    private func chooseProject() {
        guard let window = view.window, window.isVisible, window.attachedSheet == nil else { return }
        let dialog = NSOpenPanel()
        dialog.canChooseFiles = false
        dialog.canChooseDirectories = true
        dialog.allowsMultipleSelection = false
        dialog.canCreateDirectories = false
        dialog.prompt = "Choose"
        dialog.message = "Select one project folder. Connect it in Dawnfold to use its topics."
        dialog.beginSheetModal(for: window) { [weak self] result in
            guard result == .OK, let folder = dialog.url, let self, self.view.url == self.address else { return }
            self.view.callAsyncJavaScript("""
                window.chrome.webview.dispatchEvent(new MessageEvent('message', {
                    data: {type: 'project-folder', path: path}
                }))
                """, arguments: ["path": folder.path], in: nil, in: .page, completionHandler: nil)
        }
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        ready = true
        if view.window?.isVisible == true { opened() }
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!,
                 withError error: Error) {
        if (error as NSError).code != NSURLErrorCancelled { failure?(error.localizedDescription) }
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) { load() }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if action.shouldPerformDownload {
            decisionHandler(.download)
        } else if action.request.url == address, action.targetFrame?.isMainFrame == true {
            decisionHandler(.allow)
        } else {
            decisionHandler(.cancel)
            if let url = action.request.url, ["https", "http"].contains(url.scheme ?? ""),
               action.navigationType == .linkActivated || action.targetFrame == nil {
                NSWorkspace.shared.open(url)
            }
        }
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse,
                  suggestedFilename: String, completionHandler: @escaping (URL?) -> Void) {
        let dialog = NSSavePanel()
        dialog.nameFieldStringValue = suggestedFilename
        dialog.begin { result in completionHandler(result == .OK ? dialog.url : nil) }
    }

    func close() {
        view.configuration.userContentController.removeScriptMessageHandler(forName: "dawnfold")
    }
}
