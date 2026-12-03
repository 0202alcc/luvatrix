import Foundation
import UIKit
import WebKit

private struct _WebViewConfig: Sendable {
    let x: Double
    let y: Double
    let width: Double
    let height: Double
    let url: String
    let redirectPrefix: String
    let persistent: Bool
    let inAppHosts: [String]?
    let openExternalLinks: Bool
    let allowBackForwardGestures: Bool
    let customUserAgent: String
    let inspectable: Bool
    let fillWindow: Bool
    let backgroundColorHex: String

    static func parse(json: String) -> _WebViewConfig? {
        guard let data = json.data(using: .utf8),
              let raw = try? JSONSerialization.jsonObject(with: data, options: []),
              let dict = raw as? [String: Any] else {
            return nil
        }
        let hosts: [String]?
        if let rawHosts = dict["in_app_hosts"] as? [Any] {
            hosts = rawHosts.compactMap { $0 as? String }
        } else {
            hosts = nil
        }
        return _WebViewConfig(
            x: (dict["x"] as? NSNumber)?.doubleValue ?? 0.0,
            y: (dict["y"] as? NSNumber)?.doubleValue ?? 0.0,
            width: (dict["width"] as? NSNumber)?.doubleValue ?? 0.0,
            height: (dict["height"] as? NSNumber)?.doubleValue ?? 0.0,
            url: (dict["url"] as? String) ?? "",
            redirectPrefix: (dict["redirect_prefix"] as? String) ?? "",
            persistent: (dict["persistent"] as? Bool) ?? true,
            inAppHosts: hosts,
            openExternalLinks: (dict["open_external_links"] as? Bool) ?? true,
            allowBackForwardGestures: (dict["allow_back_forward_gestures"] as? Bool) ?? true,
            customUserAgent: (dict["custom_user_agent"] as? String) ?? "",
            inspectable: (dict["inspectable"] as? Bool) ?? true,
            fillWindow: (dict["fill_window"] as? Bool) ?? false,
            backgroundColorHex: (dict["background_color"] as? String) ?? "#FAFAFA"
        )
    }
}

private struct _WebViewSnapshot: Sendable {
    var url: String
    var title: String
    var canGoBack: Bool
    var canGoForward: Bool
    var visible: Bool
}

private enum _NavDecision: String {
    case allow
    case openExternal = "open_external"
    case block
    case redirect
}

private enum _WebViewPolicy {
    private static let inlineSchemes: Set<String> = ["about", "blob", "data", "javascript"]
    private static let httpSchemes: Set<String> = ["http", "https"]
    private static let defaultExternalSchemes: Set<String> = ["mailto"]

    static func isDebugLoggingEnabled() -> Bool {
        guard let raw = getenv("LUVATRIX_WEBVIEW_DEBUG"),
              let val = String(validatingUTF8: raw)?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() else {
            return false
        }
        return val == "1" || val == "true" || val == "yes"
    }

    static func sanitizedURLForLog(_ urlString: String?) -> String {
        guard let raw = urlString?.trimmingCharacters(in: .whitespacesAndNewlines), !raw.isEmpty else {
            return "<empty>"
        }
        guard let comps = URLComponents(string: raw), let scheme = comps.scheme?.lowercased(), !scheme.isEmpty else {
            return "<unknown>"
        }
        if httpSchemes.contains(scheme) {
            let host = (comps.host ?? "").trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
            let port = comps.port.map { ":\($0)" } ?? ""
            let path = comps.path.isEmpty ? "/" : comps.path
            return "\(scheme)://\(host)\(port)\(path)"
        }
        return "\(scheme):"
    }

    static func hostMatchesPattern(host: String, pattern: String) -> Bool {
        let normHost = host.trimmingCharacters(in: .whitespacesAndNewlines)
            .lowercased()
            .trimmingCharacters(in: CharacterSet(charactersIn: "."))
        let normPattern = pattern.trimmingCharacters(in: .whitespacesAndNewlines)
            .lowercased()
            .trimmingCharacters(in: CharacterSet(charactersIn: "."))
        if normHost.isEmpty || normPattern.isEmpty {
            return false
        }
        if normPattern.hasPrefix("*.") {
            let suffix = String(normPattern.dropFirst(2))
            if suffix.isEmpty || suffix.contains("*") || suffix.contains(where: { $0.isWhitespace }) {
                return false
            }
            return normHost.hasSuffix("." + suffix) && normHost.count > suffix.count + 1
        }
        if normPattern.contains("*") {
            return false
        }
        return normHost == normPattern
    }

    static func classifyNavigation(
        url: String?,
        inAppHosts: [String]?,
        openExternalLinks: Bool,
        redirectPrefix: String?,
        isNewWindow: Bool,
        isUserLink: Bool,
        httpMethod: String
    ) -> _NavDecision {
        guard let raw = url?.trimmingCharacters(in: .whitespacesAndNewlines),
              !raw.isEmpty,
              !raw.contains(where: { $0.isWhitespace }) else {
            return .block
        }
        if let prefix = redirectPrefix, !prefix.isEmpty, raw.hasPrefix(prefix) {
            return .redirect
        }
        guard let comps = URLComponents(string: raw),
              let scheme = comps.scheme?.lowercased(),
              !scheme.isEmpty else {
            return .block
        }
        if inlineSchemes.contains(scheme) {
            return .allow
        }
        if httpSchemes.contains(scheme) {
            let host = (comps.host ?? "")
                .trimmingCharacters(in: .whitespacesAndNewlines)
                .lowercased()
                .trimmingCharacters(in: CharacterSet(charactersIn: "."))
            if host.isEmpty {
                return .block
            }
            let normalizedMethod = httpMethod.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
            let effectiveMethod = normalizedMethod.isEmpty ? "GET" : normalizedMethod
            // Keep non-link navigations (OAuth redirects, back/forward, reloads) and
            // non-GET requests (POST form submissions) inside the WebView.
            if !isUserLink || effectiveMethod != "GET" {
                return .allow
            }
            guard let hosts = inAppHosts else {
                if isNewWindow {
                    return openExternalLinks ? .openExternal : .block
                }
                return .allow
            }
            if hosts.contains(where: { hostMatchesPattern(host: host, pattern: $0) }) {
                return .allow
            }
            return openExternalLinks ? .openExternal : .block
        }
        if defaultExternalSchemes.contains(scheme) {
            return openExternalLinks ? .openExternal : .block
        }
        return .block
    }

    static func parseColor(_ hex: String) -> UIColor {
        var cleaned = hex.trimmingCharacters(in: .whitespacesAndNewlines)
        if cleaned.hasPrefix("#") {
            cleaned.removeFirst()
        }
        if cleaned.count == 6, let rgb = UInt64(cleaned, radix: 16) {
            let r = CGFloat((rgb >> 16) & 0xFF) / 255.0
            let g = CGFloat((rgb >> 8) & 0xFF) / 255.0
            let b = CGFloat(rgb & 0xFF) / 255.0
            return UIColor(red: r, green: g, blue: b, alpha: 1.0)
        }
        if cleaned.count == 8, let rgba = UInt64(cleaned, radix: 16) {
            let r = CGFloat((rgba >> 24) & 0xFF) / 255.0
            let g = CGFloat((rgba >> 16) & 0xFF) / 255.0
            let b = CGFloat((rgba >> 8) & 0xFF) / 255.0
            let a = CGFloat(rgba & 0xFF) / 255.0
            return UIColor(red: r, green: g, blue: b, alpha: a)
        }
        return UIColor(red: 250.0 / 255.0, green: 250.0 / 255.0, blue: 250.0 / 255.0, alpha: 1.0)
    }
}

@MainActor
private final class _ManagedWebView: NSObject, WKNavigationDelegate, WKUIDelegate {
    let viewId: String
    let webView: WKWebView
    let config: _WebViewConfig
    private weak var bridge: LuvatrixWebViewBridge?
    private var observations: [NSKeyValueObservation] = []
    private var lastReportedURL: String = ""
    private var lastReportedTitle: String = ""

    init(viewId: String, config: _WebViewConfig, bridge: LuvatrixWebViewBridge) {
        self.viewId = viewId
        self.config = config
        self.bridge = bridge

        let wkConfig = WKWebViewConfiguration()
        wkConfig.websiteDataStore = config.persistent
            ? WKWebsiteDataStore.default()
            : WKWebsiteDataStore.nonPersistent()
        wkConfig.allowsInlineMediaPlayback = true

        let initialFrame = CGRect(
            x: config.x,
            y: config.y,
            width: max(1.0, config.width),
            height: max(1.0, config.height)
        )
        let wk = WKWebView(frame: initialFrame, configuration: wkConfig)
        wk.allowsBackForwardNavigationGestures = config.allowBackForwardGestures
        if #available(iOS 16.4, *) {
            wk.isInspectable = config.inspectable
        }
        if !config.customUserAgent.isEmpty {
            wk.customUserAgent = config.customUserAgent
        }
        self.webView = wk
        super.init()

        wk.navigationDelegate = self
        wk.uiDelegate = self
        attachToRootViewController()
        installObservers()

        if !config.url.isEmpty {
            navigate(urlString: config.url)
        }
    }

    private func preferredHostView(for rootVC: UIViewController) -> UIView? {
        // Prefer the UIWindow so the sheet sits above the CAMetalLayer hosted on
        // rootVC.view (same pattern as the HDI touch view). Fall back to the VC
        // view when the window is not ready yet.
        if let window = rootVC.view?.window {
            return window
        }
        return rootVC.view
    }

    private func attachToRootViewController() {
        guard let rootVC = Self.rootViewController(),
              let hostView = preferredHostView(for: rootVC)
        else {
            print("[ios-webview] warning: rootViewController unavailable when attaching WKWebView")
            return
        }
        let bgColor = _WebViewPolicy.parseColor(config.backgroundColorHex)
        webView.isOpaque = true
        webView.backgroundColor = bgColor
        webView.scrollView.backgroundColor = bgColor

        hostView.addSubview(webView)
        hostView.bringSubviewToFront(webView)

        if config.fillWindow {
            webView.translatesAutoresizingMaskIntoConstraints = false
            let guide = hostView.safeAreaLayoutGuide
            NSLayoutConstraint.activate([
                webView.topAnchor.constraint(equalTo: guide.topAnchor),
                webView.bottomAnchor.constraint(equalTo: guide.bottomAnchor),
                webView.leadingAnchor.constraint(equalTo: guide.leadingAnchor),
                webView.trailingAnchor.constraint(equalTo: guide.trailingAnchor),
            ])
        } else {
            webView.translatesAutoresizingMaskIntoConstraints = true
            webView.frame = CGRect(
                x: config.x,
                y: config.y,
                width: config.width,
                height: config.height
            )
        }
    }

    func bringToFront() {
        guard let rootVC = Self.rootViewController(),
              let preferred = preferredHostView(for: rootVC)
        else {
            return
        }
        if webView.superview !== preferred {
            webView.removeFromSuperview()
            preferred.addSubview(webView)
            if !config.fillWindow {
                webView.translatesAutoresizingMaskIntoConstraints = true
                webView.frame = CGRect(
                    x: config.x,
                    y: config.y,
                    width: config.width,
                    height: config.height
                )
            }
        }
        preferred.bringSubviewToFront(webView)
        webView.isHidden = false
    }

    private func installObservers() {
        observations.append(webView.observe(\.canGoBack, options: [.new]) { [weak self] _, _ in
            Task { @MainActor [weak self] in
                self?.syncSnapshot(emitNavState: true)
            }
        })
        observations.append(webView.observe(\.canGoForward, options: [.new]) { [weak self] _, _ in
            Task { @MainActor [weak self] in
                self?.syncSnapshot(emitNavState: true)
            }
        })
        observations.append(webView.observe(\.url, options: [.new]) { [weak self] _, _ in
            Task { @MainActor [weak self] in
                self?.syncSnapshot(emitNavState: false)
            }
        })
        observations.append(webView.observe(\.title, options: [.new]) { [weak self] _, _ in
            Task { @MainActor [weak self] in
                self?.syncSnapshot(emitNavState: false)
            }
        })
    }

    func navigate(urlString: String) {
        guard let target = URL(string: urlString) else {
            return
        }
        webView.load(URLRequest(url: target))
    }

    func reload() {
        webView.reload()
    }

    func goBack() {
        if webView.canGoBack {
            webView.goBack()
        }
    }

    func goForward() {
        if webView.canGoForward {
            webView.goForward()
        }
    }

    func setFrame(x: Double, y: Double, width: Double, height: Double) {
        if config.fillWindow {
            return
        }
        webView.frame = CGRect(x: x, y: y, width: width, height: height)
    }

    func setVisible(_ visible: Bool) {
        webView.isHidden = !visible
        syncSnapshot(emitNavState: false)
    }

    func destroy() {
        observations.removeAll()
        webView.navigationDelegate = nil
        webView.uiDelegate = nil
        webView.stopLoading()
        webView.removeFromSuperview()
    }

    private func syncSnapshot(emitNavState: Bool) {
        let currentURL = webView.url?.absoluteString ?? ""
        let currentTitle = webView.title ?? ""
        let canBack = webView.canGoBack
        let canForward = webView.canGoForward
        let visible = !webView.isHidden

        bridge?.updateSnapshot(
            viewId: viewId,
            snapshot: _WebViewSnapshot(
                url: currentURL,
                title: currentTitle,
                canGoBack: canBack,
                canGoForward: canForward,
                visible: visible
            )
        )
        if !currentURL.isEmpty && currentURL != lastReportedURL {
            lastReportedURL = currentURL
            bridge?.enqueueEvent(["type": "url_change", "view_id": viewId, "url": currentURL])
        }
        if !currentTitle.isEmpty && currentTitle != lastReportedTitle {
            lastReportedTitle = currentTitle
            bridge?.enqueueEvent(["type": "title_change", "view_id": viewId, "title": currentTitle])
        }
        if emitNavState {
            bridge?.enqueueEvent(["type": "navigation_state", "view_id": viewId])
        }
    }

    private func openExternalURL(_ urlString: String) {
        guard let url = URL(string: urlString) else {
            return
        }
        UIApplication.shared.open(url, options: [:], completionHandler: nil)
    }

    private func debugLogNav(
        stage: String,
        navigationAction: WKNavigationAction,
        mainFrame: Bool,
        newWindow: Bool,
        url: String,
        decision: _NavDecision
    ) {
        guard _WebViewPolicy.isDebugLoggingEnabled() else { return }
        let method = (navigationAction.request.httpMethod ?? "GET").uppercased()
        let sanitized = _WebViewPolicy.sanitizedURLForLog(url)
        print(
            "[luvatrix] webview nav: stage=\(stage) nav_type=\(navigationAction.navigationType.rawValue) " +
            "method=\(method) main_frame=\(mainFrame) new_window=\(newWindow) " +
            "url=\(sanitized) decision=\(decision.rawValue)"
        )
    }

    private func logNavigationFailure(stage: String, webView: WKWebView, error: Error) {
        let nsError = error as NSError
        if nsError.code == NSURLErrorCancelled {
            return
        }
        let sanitized = _WebViewPolicy.sanitizedURLForLog(webView.url?.absoluteString)
        print(
            "[luvatrix] webview navigation failed (\(stage)): domain=\(nsError.domain) " +
            "code=\(nsError.code) url=\(sanitized) desc=\(nsError.localizedDescription)"
        )
    }

    // MARK: - WKNavigationDelegate

    func webView(
        _ webView: WKWebView,
        decidePolicyFor navigationAction: WKNavigationAction
    ) async -> WKNavigationActionPolicy {
        let urlString = navigationAction.request.url?.absoluteString ?? ""
        let httpMethod = (navigationAction.request.httpMethod ?? "GET")
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .uppercased()
        let isUserLink = (navigationAction.navigationType == .linkActivated)

        if !config.redirectPrefix.isEmpty && urlString.hasPrefix(config.redirectPrefix) {
            debugLogNav(
                stage: "decidePolicy",
                navigationAction: navigationAction,
                mainFrame: true,
                newWindow: false,
                url: urlString,
                decision: .redirect
            )
            bridge?.enqueueEvent(["type": "redirect", "view_id": viewId, "url": urlString])
            return .cancel
        }

        let targetFrame = navigationAction.targetFrame
        let isNewWindow = (targetFrame == nil)
        let isSubframe = (targetFrame != nil && !(targetFrame?.isMainFrame ?? true))

        if isSubframe {
            let decision = _WebViewPolicy.classifyNavigation(
                url: urlString,
                inAppHosts: nil,
                openExternalLinks: false,
                redirectPrefix: nil,
                isNewWindow: false,
                isUserLink: false,
                httpMethod: httpMethod
            )
            debugLogNav(
                stage: "decidePolicy",
                navigationAction: navigationAction,
                mainFrame: false,
                newWindow: false,
                url: urlString,
                decision: decision
            )
            return decision == .allow ? .allow : .cancel
        }

        if navigationAction.navigationType != .linkActivated || httpMethod != "GET" {
            let decision = _WebViewPolicy.classifyNavigation(
                url: urlString,
                inAppHosts: config.inAppHosts,
                openExternalLinks: config.openExternalLinks,
                redirectPrefix: config.redirectPrefix.isEmpty ? nil : config.redirectPrefix,
                isNewWindow: isNewWindow,
                isUserLink: false,
                httpMethod: httpMethod
            )
            debugLogNav(
                stage: "decidePolicy",
                navigationAction: navigationAction,
                mainFrame: !isNewWindow,
                newWindow: isNewWindow,
                url: urlString,
                decision: decision
            )
            if decision == .redirect {
                bridge?.enqueueEvent(["type": "redirect", "view_id": viewId, "url": urlString])
                return .cancel
            }
            return decision == .allow ? .allow : .cancel
        }

        if config.inAppHosts != nil || isNewWindow {
            let decision = _WebViewPolicy.classifyNavigation(
                url: urlString,
                inAppHosts: config.inAppHosts,
                openExternalLinks: config.openExternalLinks,
                redirectPrefix: config.redirectPrefix.isEmpty ? nil : config.redirectPrefix,
                isNewWindow: isNewWindow,
                isUserLink: isUserLink,
                httpMethod: httpMethod
            )
            debugLogNav(
                stage: "decidePolicy",
                navigationAction: navigationAction,
                mainFrame: !isNewWindow,
                newWindow: isNewWindow,
                url: urlString,
                decision: decision
            )
            switch decision {
            case .redirect:
                bridge?.enqueueEvent(["type": "redirect", "view_id": viewId, "url": urlString])
                return .cancel
            case .allow:
                return .allow
            case .openExternal:
                openExternalURL(urlString)
                return .cancel
            case .block:
                return .cancel
            }
        }

        debugLogNav(
            stage: "decidePolicy",
            navigationAction: navigationAction,
            mainFrame: true,
            newWindow: false,
            url: urlString,
            decision: .allow
        )
        return .allow
    }

    func webView(_ webView: WKWebView, didCommit navigation: WKNavigation!) {
        syncSnapshot(emitNavState: true)
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        syncSnapshot(emitNavState: true)
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        logNavigationFailure(stage: "provisional", webView: webView, error: error)
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        logNavigationFailure(stage: "committed", webView: webView, error: error)
    }

    // MARK: - WKUIDelegate

    func webView(
        _ webView: WKWebView,
        createWebViewWith configuration: WKWebViewConfiguration,
        for navigationAction: WKNavigationAction,
        windowFeatures: WKWindowFeatures
    ) -> WKWebView? {
        let urlString = navigationAction.request.url?.absoluteString ?? ""
        let httpMethod = (navigationAction.request.httpMethod ?? "GET")
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .uppercased()
        let isUserLink = (navigationAction.navigationType == .linkActivated)
        let decision = _WebViewPolicy.classifyNavigation(
            url: urlString,
            inAppHosts: config.inAppHosts,
            openExternalLinks: config.openExternalLinks,
            redirectPrefix: config.redirectPrefix.isEmpty ? nil : config.redirectPrefix,
            isNewWindow: true,
            isUserLink: isUserLink,
            httpMethod: httpMethod
        )
        debugLogNav(
            stage: "createWebView",
            navigationAction: navigationAction,
            mainFrame: false,
            newWindow: true,
            url: urlString,
            decision: decision
        )
        switch decision {
        case .redirect:
            bridge?.enqueueEvent(["type": "redirect", "view_id": viewId, "url": urlString])
        case .allow:
            webView.load(navigationAction.request)
        case .openExternal:
            openExternalURL(urlString)
        case .block:
            break
        }
        return nil
    }

    func webView(
        _ webView: WKWebView,
        runJavaScriptAlertPanelWithMessage message: String,
        initiatedByFrame frame: WKFrameInfo
    ) async {
        guard let presenter = Self.topViewController() else {
            return
        }
        await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
            let alert = UIAlertController(title: nil, message: message, preferredStyle: .alert)
            alert.addAction(UIAlertAction(title: "OK", style: .default) { _ in
                continuation.resume()
            })
            presenter.present(alert, animated: true)
        }
    }

    func webView(
        _ webView: WKWebView,
        runJavaScriptConfirmPanelWithMessage message: String,
        initiatedByFrame frame: WKFrameInfo
    ) async -> Bool {
        guard let presenter = Self.topViewController() else {
            return false
        }
        return await withCheckedContinuation { (continuation: CheckedContinuation<Bool, Never>) in
            let alert = UIAlertController(title: nil, message: message, preferredStyle: .alert)
            alert.addAction(UIAlertAction(title: "Cancel", style: .cancel) { _ in
                continuation.resume(returning: false)
            })
            alert.addAction(UIAlertAction(title: "OK", style: .default) { _ in
                continuation.resume(returning: true)
            })
            presenter.present(alert, animated: true)
        }
    }

    func webView(
        _ webView: WKWebView,
        runJavaScriptTextInputPanelWithPrompt prompt: String,
        defaultText: String?,
        initiatedByFrame frame: WKFrameInfo
    ) async -> String? {
        guard let presenter = Self.topViewController() else {
            return nil
        }
        return await withCheckedContinuation { (continuation: CheckedContinuation<String?, Never>) in
            let alert = UIAlertController(title: nil, message: prompt, preferredStyle: .alert)
            alert.addTextField { textField in
                textField.text = defaultText
            }
            alert.addAction(UIAlertAction(title: "Cancel", style: .cancel) { _ in
                continuation.resume(returning: nil)
            })
            alert.addAction(UIAlertAction(title: "OK", style: .default) { [weak alert] _ in
                continuation.resume(returning: alert?.textFields?.first?.text)
            })
            presenter.present(alert, animated: true)
        }
    }

    // MARK: - Window / ViewController lookup

    static func rootViewController() -> UIViewController? {
        let scenes = UIApplication.shared.connectedScenes
            .compactMap { $0 as? UIWindowScene }
        let orderedScenes = scenes.sorted { lhs, rhs in
            let rank: (UIScene.ActivationState) -> Int = {
                switch $0 {
                case .foregroundActive: return 0
                case .foregroundInactive: return 1
                default: return 2
                }
            }
            return rank(lhs.activationState) < rank(rhs.activationState)
        }
        let windows = orderedScenes.flatMap { $0.windows }
        let window = windows.first(where: { $0.isKeyWindow })
            ?? windows.first
            ?? (UIApplication.shared.delegate as? AppDelegate)?.window
        return window?.rootViewController
    }

    static func topViewController() -> UIViewController? {
        var current = rootViewController()
        while let presented = current?.presentedViewController {
            current = presented
        }
        return current
    }
}

@MainActor
private final class _MainActorWebViewStore {
    static let shared = _MainActorWebViewStore()
    var views: [String: _ManagedWebView] = [:]

    func containsPoint(_ point: CGPoint, in view: UIView) -> Bool {
        if let rootVC = _ManagedWebView.rootViewController(), rootVC.presentedViewController != nil {
            return true
        }
        for managed in views.values {
            if managed.webView.isHidden || managed.webView.superview == nil {
                continue
            }
            if managed.config.fillWindow {
                return true
            }
            let local = managed.webView.convert(point, from: view)
            if managed.webView.bounds.contains(local) {
                return true
            }
        }
        return false
    }
}

/// Native iOS WKWebView host bridge callable from Python (via rubicon-objc)
/// on the background `run_loop` thread while keeping all UIKit/WebKit access
/// on `DispatchQueue.main` without blocking the Python GIL.
private final class _CookieJSONBox: @unchecked Sendable {
    var value: String = "[]"
    var ok: Bool = false
}

@objc(LuvatrixWebViewBridge)
public final class LuvatrixWebViewBridge: NSObject, @unchecked Sendable {
    @objc public static let shared = LuvatrixWebViewBridge()

    private let stateLock = NSLock()
    private var nextId: Int = 1
    private var snapshots: [String: _WebViewSnapshot] = [:]
    private var pendingEvents: [[String: String]] = []
    private var cookieCache: [String: String] = [:]

    private override init() {
        super.init()
    }

    private static func serializeCookies(_ cookies: [HTTPCookie]) -> String {
        let payload: [[String: Any]] = cookies.map { cookie in
            var item: [String: Any] = [
                "name": cookie.name,
                "value": cookie.value,
                "domain": cookie.domain,
                "path": cookie.path,
                "secure": cookie.isSecure,
                "httpOnly": cookie.isHTTPOnly,
                "sameSite": "",
            ]
            if let policy = cookie.sameSitePolicy {
                // HTTPCookieStringPolicy is a typed NSString enum — not case .lax/.strict.
                if policy == .sameSiteLax {
                    item["sameSite"] = "Lax"
                } else if policy == .sameSiteStrict {
                    item["sameSite"] = "Strict"
                } else if policy.rawValue.lowercased() == "none" {
                    item["sameSite"] = "None"
                }
            }
            if let expires = cookie.expiresDate {
                item["expiresDate"] = expires.timeIntervalSince1970
            } else {
                item["expiresDate"] = NSNull()
            }
            return item
        }
        guard let data = try? JSONSerialization.data(withJSONObject: payload, options: []),
              let text = String(data: data, encoding: .utf8) else {
            return "[]"
        }
        return text
    }

    private static func httpCookie(from dict: [String: Any]) -> HTTPCookie? {
        guard let name = dict["name"] as? String,
              !name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            return nil
        }
        var props: [HTTPCookiePropertyKey: Any] = [
            .name: name,
            .value: (dict["value"] as? String) ?? "",
            .path: {
                let path = (dict["path"] as? String) ?? "/"
                return path.isEmpty ? "/" : path
            }(),
        ]
        if let domain = dict["domain"] as? String, !domain.isEmpty {
            props[.domain] = domain
        }
        if let secure = dict["secure"] as? Bool, secure {
            props[.secure] = "TRUE"
        }
        if let httpOnly = dict["httpOnly"] as? Bool, httpOnly {
            props[HTTPCookiePropertyKey("HttpOnly")] = "TRUE"
        }
        if let sameSite = dict["sameSite"] as? String {
            switch sameSite.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
            case "lax":
                props[.sameSitePolicy] = "lax"
            case "strict":
                props[.sameSitePolicy] = "strict"
            case "none":
                props[.sameSitePolicy] = "none"
            default:
                break
            }
        }
        if let expires = dict["expiresDate"] as? Double {
            props[.expires] = Date(timeIntervalSince1970: expires)
        } else if let expiresNumber = dict["expiresDate"] as? NSNumber {
            props[.expires] = Date(timeIntervalSince1970: expiresNumber.doubleValue)
        }
        return HTTPCookie(properties: props)
    }

    private func onMain(_ work: @escaping @MainActor @Sendable () -> Void) {
        if Thread.isMainThread {
            MainActor.assumeIsolated {
                work()
            }
        } else {
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    work()
                }
            }
        }
    }

    fileprivate func updateSnapshot(viewId: String, snapshot: _WebViewSnapshot) {
        stateLock.lock()
        snapshots[viewId] = snapshot
        stateLock.unlock()
    }

    fileprivate func enqueueEvent(_ event: [String: String]) {
        stateLock.lock()
        pendingEvents.append(event)
        stateLock.unlock()
    }

    @MainActor
    public func containsPoint(_ point: CGPoint, in view: UIView) -> Bool {
        return _MainActorWebViewStore.shared.containsPoint(point, in: view)
    }

    @objc(hasActiveWebViews)
    public func hasActiveWebViews() -> Bool {
        stateLock.lock()
        let active = snapshots.values.contains { $0.visible }
        stateLock.unlock()
        return active
    }

    @objc(createWebView:)
    public func createWebView(_ configJson: String) -> String {
        guard let config = _WebViewConfig.parse(json: configJson) else {
            return ""
        }
        stateLock.lock()
        let viewId = "wv-\(nextId)"
        nextId += 1
        snapshots[viewId] = _WebViewSnapshot(
            url: config.url,
            title: "",
            canGoBack: false,
            canGoForward: false,
            visible: true
        )
        stateLock.unlock()

        onMain { [weak self] in
            guard let self else { return }
            let managed = _ManagedWebView(viewId: viewId, config: config, bridge: self)
            _MainActorWebViewStore.shared.views[viewId] = managed
        }
        return viewId
    }

    @objc(navigate:url:)
    public func navigate(_ viewId: String, url: String) {
        stateLock.lock()
        if var snap = snapshots[viewId] {
            snap.url = url
            snapshots[viewId] = snap
        }
        stateLock.unlock()

        onMain {
            _MainActorWebViewStore.shared.views[viewId]?.navigate(urlString: url)
        }
    }

    @objc(reload:)
    public func reload(_ viewId: String) {
        onMain {
            _MainActorWebViewStore.shared.views[viewId]?.reload()
        }
    }

    @objc(goBack:)
    public func goBack(_ viewId: String) {
        onMain {
            _MainActorWebViewStore.shared.views[viewId]?.goBack()
        }
    }

    @objc(goForward:)
    public func goForward(_ viewId: String) {
        onMain {
            _MainActorWebViewStore.shared.views[viewId]?.goForward()
        }
    }

    @objc(canGoBack:)
    public func canGoBack(_ viewId: String) -> Bool {
        stateLock.lock()
        let result = snapshots[viewId]?.canGoBack ?? false
        stateLock.unlock()
        return result
    }

    @objc(canGoForward:)
    public func canGoForward(_ viewId: String) -> Bool {
        stateLock.lock()
        let result = snapshots[viewId]?.canGoForward ?? false
        stateLock.unlock()
        return result
    }

    @objc(currentURL:)
    public func currentURL(_ viewId: String) -> String {
        stateLock.lock()
        let result = snapshots[viewId]?.url ?? ""
        stateLock.unlock()
        return result
    }

    @objc(currentTitle:)
    public func currentTitle(_ viewId: String) -> String {
        stateLock.lock()
        let result = snapshots[viewId]?.title ?? ""
        stateLock.unlock()
        return result
    }

    @objc(setFrame:x:y:width:height:)
    public func setFrame(_ viewId: String, x: Double, y: Double, width: Double, height: Double) {
        onMain {
            _MainActorWebViewStore.shared.views[viewId]?.setFrame(x: x, y: y, width: width, height: height)
        }
    }

    @objc(setVisible:visible:)
    public func setVisible(_ viewId: String, visible: Bool) {
        stateLock.lock()
        if var snap = snapshots[viewId] {
            snap.visible = visible
            snapshots[viewId] = snap
        }
        stateLock.unlock()

        onMain {
            _MainActorWebViewStore.shared.views[viewId]?.setVisible(visible)
        }
    }

    @objc(bringToFront:)
    public func bringToFront(_ viewId: String) {
        onMain {
            _MainActorWebViewStore.shared.views[viewId]?.bringToFront()
        }
    }

    @objc(destroy:)
    public func destroy(_ viewId: String) {
        stateLock.lock()
        snapshots.removeValue(forKey: viewId)
        stateLock.unlock()

        onMain {
            if let managed = _MainActorWebViewStore.shared.views.removeValue(forKey: viewId) {
                managed.destroy()
            }
        }
    }

    @objc(destroyAll)
    public func destroyAll() {
        stateLock.lock()
        snapshots.removeAll()
        pendingEvents.removeAll()
        stateLock.unlock()

        onMain {
            let all = Array(_MainActorWebViewStore.shared.views.values)
            _MainActorWebViewStore.shared.views.removeAll()
            for managed in all {
                managed.destroy()
            }
        }
    }

    @objc(drainEventsJson)
    public func drainEventsJson() -> String {
        stateLock.lock()
        let events = pendingEvents
        pendingEvents.removeAll()
        stateLock.unlock()

        if events.isEmpty {
            return "[]"
        }
        guard let data = try? JSONSerialization.data(withJSONObject: events, options: []),
              let text = String(data: data, encoding: .utf8) else {
            return "[]"
        }
        return text
    }

    @objc(getCookiesJson:)
    public func getCookiesJson(_ viewId: String) -> String {
        // Never block the UIKit main thread waiting on getAllCookies.
        if Thread.isMainThread {
            stateLock.lock()
            let cached = cookieCache[viewId] ?? "[]"
            stateLock.unlock()
            MainActor.assumeIsolated {
                refreshCookieCache(viewId: viewId)
            }
            return cached
        }

        let box = _CookieJSONBox()
        let sem = DispatchSemaphore(value: 0)
        onMain { [weak self] in
            guard let self else {
                box.value = "[]"
                sem.signal()
                return
            }
            guard let managed = _MainActorWebViewStore.shared.views[viewId] else {
                box.value = "[]"
                sem.signal()
                return
            }
            managed.webView.configuration.websiteDataStore.httpCookieStore.getAllCookies { cookies in
                let json = Self.serializeCookies(cookies)
                box.value = json
                self.stateLock.lock()
                self.cookieCache[viewId] = json
                self.stateLock.unlock()
                sem.signal()
            }
        }
        _ = sem.wait(timeout: .now() + 5.0)
        return box.value
    }

    @objc(setCookieJson:json:)
    public func setCookieJson(_ viewId: String, json: String) -> Bool {
        guard let data = json.data(using: .utf8),
              let raw = try? JSONSerialization.jsonObject(with: data, options: []),
              let dict = raw as? [String: Any],
              let cookie = Self.httpCookie(from: dict) else {
            return false
        }

        if Thread.isMainThread {
            return MainActor.assumeIsolated {
                guard let managed = _MainActorWebViewStore.shared.views[viewId] else {
                    return false
                }
                managed.webView.configuration.websiteDataStore.httpCookieStore.setCookie(cookie)
                refreshCookieCache(viewId: viewId)
                return true
            }
        }

        let box = _CookieJSONBox()
        let sem = DispatchSemaphore(value: 0)
        onMain { [weak self] in
            guard let self else {
                box.ok = false
                sem.signal()
                return
            }
            guard let managed = _MainActorWebViewStore.shared.views[viewId] else {
                box.ok = false
                sem.signal()
                return
            }
            managed.webView.configuration.websiteDataStore.httpCookieStore.setCookie(cookie) {
                MainActor.assumeIsolated {
                    self.refreshCookieCache(viewId: viewId)
                }
                box.ok = true
                sem.signal()
            }
        }
        _ = sem.wait(timeout: .now() + 5.0)
        return box.ok
    }

    @MainActor
    private func refreshCookieCache(viewId: String) {
        guard let managed = _MainActorWebViewStore.shared.views[viewId] else {
            stateLock.lock()
            cookieCache.removeValue(forKey: viewId)
            stateLock.unlock()
            return
        }
        managed.webView.configuration.websiteDataStore.httpCookieStore.getAllCookies { [weak self] cookies in
            guard let self else { return }
            let json = Self.serializeCookies(cookies)
            self.stateLock.lock()
            self.cookieCache[viewId] = json
            self.stateLock.unlock()
        }
    }

    @objc(createTextField:)
    public func createTextField(_ configJson: String) -> String {
        guard let data = configJson.data(using: .utf8),
              let raw = try? JSONSerialization.jsonObject(with: data, options: []),
              let dict = raw as? [String: Any] else {
            return ""
        }
        let fieldId = (dict["id"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines)
        let resolvedId = (fieldId?.isEmpty == false) ? fieldId! : "tf-\(UUID().uuidString)"
        let x = (dict["x"] as? NSNumber)?.doubleValue ?? 0.0
        let y = (dict["y"] as? NSNumber)?.doubleValue ?? 0.0
        let width = (dict["width"] as? NSNumber)?.doubleValue ?? 120.0
        let height = (dict["height"] as? NSNumber)?.doubleValue ?? 40.0
        let placeholder = (dict["placeholder"] as? String) ?? ""
        let value = (dict["value"] as? String) ?? ""
        let frame = CGRect(x: x, y: y, width: max(1.0, width), height: max(1.0, height))

        onMain { [weak self] in
            guard let self else { return }
            let managed = _ManagedTextField(
                fieldId: resolvedId,
                frame: frame,
                placeholder: placeholder,
                value: value,
                bridge: self
            )
            _MainActorTextFieldStore.shared.fields[resolvedId] = managed
        }
        return resolvedId
    }

    @objc(setTextFieldValue:value:)
    public func setTextFieldValue(_ fieldId: String, value: String) {
        onMain {
            _MainActorTextFieldStore.shared.fields[fieldId]?.setValue(value)
        }
    }

    @objc(textFieldValue:)
    public func textFieldValue(_ fieldId: String) -> String {
        if Thread.isMainThread {
            return MainActor.assumeIsolated {
                _MainActorTextFieldStore.shared.fields[fieldId]?.value() ?? ""
            }
        }
        let box = _CookieJSONBox()
        let sem = DispatchSemaphore(value: 0)
        onMain {
            box.value = _MainActorTextFieldStore.shared.fields[fieldId]?.value() ?? ""
            sem.signal()
        }
        _ = sem.wait(timeout: .now() + 2.0)
        return box.value
    }

    @objc(setTextFieldFrame:x:y:width:height:)
    public func setTextFieldFrame(_ fieldId: String, x: Double, y: Double, width: Double, height: Double) {
        onMain {
            _MainActorTextFieldStore.shared.fields[fieldId]?.setFrame(x: x, y: y, width: width, height: height)
        }
    }

    @objc(setTextFieldVisible:visible:)
    public func setTextFieldVisible(_ fieldId: String, visible: Bool) {
        onMain {
            _MainActorTextFieldStore.shared.fields[fieldId]?.setVisible(visible)
        }
    }

    @objc(focusTextField:)
    public func focusTextField(_ fieldId: String) {
        onMain {
            _MainActorTextFieldStore.shared.fields[fieldId]?.focus()
        }
    }

    @objc(resignTextField:)
    public func resignTextField(_ fieldId: String) {
        onMain {
            _MainActorTextFieldStore.shared.fields[fieldId]?.resign()
        }
    }

    @objc(destroyTextField:)
    public func destroyTextField(_ fieldId: String) {
        onMain {
            if let managed = _MainActorTextFieldStore.shared.fields.removeValue(forKey: fieldId) {
                managed.destroy()
            }
        }
    }

}



// MARK: - Native UITextField bridge (composer)

@MainActor
private final class _MainActorTextFieldStore {
    static let shared = _MainActorTextFieldStore()
    var fields: [String: _ManagedTextField] = [:]
}

@MainActor
private final class _ManagedTextField: NSObject, UITextFieldDelegate {
    let fieldId: String
    let textField: UITextField
    private weak var bridge: LuvatrixWebViewBridge?
    private var logicalFrame: CGRect

    init(fieldId: String, frame: CGRect, placeholder: String, value: String, bridge: LuvatrixWebViewBridge) {
        self.fieldId = fieldId
        self.bridge = bridge
        self.logicalFrame = frame
        let field = UITextField(frame: frame)
        field.borderStyle = .roundedRect
        field.autocapitalizationType = .sentences
        field.autocorrectionType = .yes
        field.returnKeyType = .send
        field.font = UIFont.systemFont(ofSize: 16.0) // avoid focus zoom
        field.textColor = UIColor(white: 0.95, alpha: 1.0)
        field.backgroundColor = UIColor(red: 36.0/255.0, green: 36.0/255.0, blue: 36.0/255.0, alpha: 1.0)
        field.attributedPlaceholder = NSAttributedString(
            string: placeholder,
            attributes: [.foregroundColor: UIColor(white: 0.55, alpha: 1.0)]
        )
        field.text = value
        field.keyboardAppearance = .dark
        self.textField = field
        super.init()
        field.delegate = self
        field.addTarget(self, action: #selector(editingChanged), for: .editingChanged)
        attach()
    }

    private func preferredHostView() -> UIView? {
        guard let rootVC = _ManagedWebView.rootViewController() else { return nil }
        return rootVC.view?.window ?? rootVC.view
    }

    private func attach() {
        guard let host = preferredHostView() else { return }
        host.addSubview(textField)
        host.bringSubviewToFront(textField)
    }

    func setFrame(x: Double, y: Double, width: Double, height: Double) {
        logicalFrame = CGRect(x: x, y: y, width: width, height: height)
        textField.frame = logicalFrame
    }

    func setVisible(_ visible: Bool) {
        textField.isHidden = !visible
        if visible {
            preferredHostView()?.bringSubviewToFront(textField)
        }
    }

    func setValue(_ value: String) {
        textField.text = value
    }

    func value() -> String {
        textField.text ?? ""
    }

    func focus() {
        preferredHostView()?.bringSubviewToFront(textField)
        textField.becomeFirstResponder()
    }

    func resign() {
        textField.resignFirstResponder()
    }

    func destroy() {
        textField.delegate = nil
        textField.removeTarget(self, action: #selector(editingChanged), for: .editingChanged)
        textField.removeFromSuperview()
    }

    @objc private func editingChanged() {
        bridge?.enqueueEvent([
            "type": "text_change",
            "view_id": fieldId,
            "value": textField.text ?? "",
        ])
    }

    func textFieldShouldReturn(_ textField: UITextField) -> Bool {
        bridge?.enqueueEvent([
            "type": "text_submit",
            "view_id": fieldId,
            "value": textField.text ?? "",
        ])
        return true
    }
}


