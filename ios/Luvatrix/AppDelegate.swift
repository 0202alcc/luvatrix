import UIKit
import QuartzCore
import os

// MARK: - Python bootstrap helpers

private func setupPython() {
    // Locate the bundled Python standard library and site-packages
    guard let resourcePath = Bundle.main.resourcePath else {
        fatalError("Cannot locate bundle resource path")
    }
    let pythonHome = "\(resourcePath)/python"
    let pyPackages = "\(resourcePath)/PyPackages"

    // Set PYTHONHOME so the interpreter finds its stdlib
    setenv("PYTHONHOME", pythonHome, 1)
    // Prevent .pyc writes to read-only bundle
    setenv("PYTHONDONTWRITEBYTECODE", "1", 1)
    // Enable verbose output for debugging
    setenv("PYTHONVERBOSE", "0", 1)
    // Set path to bundled packages
    setenv("PYTHONPATH", pyPackages, 1)

    print("[ios-python] Setting up Python: PYTHONHOME=\(pythonHome), PYTHONPATH=\(pyPackages)")

    LuvatrixPyInitialize()

    // Extend sys.path with our bundled packages directory
    let sysPathUpdate = """
import sys
sys.path.insert(0, '\(pyPackages)')
print("[ios-python] sys.path updated: " + repr(sys.path[:3]), flush=True)
"""
    if LuvatrixPyRunSimpleString(sysPathUpdate) != 0 {
        print("[ios-python] WARNING: Failed to update sys.path")
    }
}

private func loadBundledLaunchConfig() -> [String: String] {
    guard let resourcePath = Bundle.main.resourcePath else {
        return [:]
    }
    let path = "\(resourcePath)/PyPackages/luvatrix_ios_launch_config.json"
    guard let data = try? Data(contentsOf: URL(fileURLWithPath: path)),
          let raw = try? JSONSerialization.jsonObject(with: data, options: []),
          let dict = raw as? [String: Any] else {
        print("[ios-config] WARNING: Could not load launch config from \(path)")
        return [:]
    }
    var out: [String: String] = [:]
    for (key, value) in dict {
        out[key] = "\(value)"
    }
    return out
}

private func applyBundledLaunchConfig() -> [String: String] {
    let config = loadBundledLaunchConfig()
    for (key, value) in config {
        if getenv(key) == nil {
            setenv(key, value, 1)
            print("[ios-config] Set env: \(key)=\(value)")
        }
    }
    return config
}

private func envOrConfig(_ key: String, _ config: [String: String], default defaultValue: String) -> String {
    if let val = getenv(key) {
        return String(cString: val)
    }
    return config[key] ?? defaultValue
}

private func callPythonSetupUI(width: Int, height: Int) {
    let script = """
import sys, traceback, time
try:
    from luvatrix_core.platform.ios.runner import setup_ui
    setup_ui(\(width), \(height))
    print("setup_ui: OK", flush=True)
except BaseException as e:
    print("PYTHON ERROR in setup_ui (" + type(e).__name__ + "):", flush=True)
    traceback.print_exc(file=sys.stdout)
    sys.stdout.flush()
    time.sleep(5)
    # Do not re-raise: prevents PyRun_SimpleString from calling exit() on SystemExit
"""
    if LuvatrixPyRunSimpleString(script) != 0 {
        LuvatrixPyErrPrint()
        fatalError("runner.setup_ui() failed — see Python output above")
    }
}

private func callPythonRunLoop(appDir: String) {
    // Acquire the GIL for this background thread before calling any Python API.
    let gstate = LuvatrixPyGILStateEnsure()
    defer { LuvatrixPyGILStateRelease(gstate) }

    let script = """
import sys, traceback, time
print("run_loop: starting", flush=True)
try:
    from luvatrix_core.platform.ios.runner import run_loop
    run_loop('\(appDir)')
    print("run_loop: returned normally", flush=True)
except BaseException as e:
    print("PYTHON ERROR in run_loop (" + type(e).__name__ + "):", flush=True)
    traceback.print_exc(file=sys.stdout)
    sys.stdout.flush()
    time.sleep(5)
    # Do not re-raise: prevents PyRun_SimpleString from calling exit() on SystemExit
"""
    if LuvatrixPyRunSimpleString(script) != 0 {
        LuvatrixPyErrPrint()
    }
}

private func callPythonImportProbe() {
    let script = """
import importlib, importlib.util, os, sys, traceback

def log(value=""):
    print(value, flush=True)

def inspect_module(name):
    log("")
    log("=== PROBE " + name + " ===")
    try:
        spec = importlib.util.find_spec(name)
        log("spec=" + repr(spec))
        if spec is not None:
            log("origin=" + repr(getattr(spec, "origin", None)))
            log("loader=" + type(getattr(spec, "loader", None)).__name__)
            origin = getattr(spec, "origin", None)
            if isinstance(origin, str) and origin.endswith(".fwork"):
                try:
                    with open(origin, "r", encoding="utf-8") as fh:
                        target = fh.read().strip()
                    bundle = os.path.dirname(sys.executable)
                    log("fwork_target=" + target)
                    log("framework_exists=" + str(os.path.exists(os.path.join(bundle, target))))
                except BaseException:
                    traceback.print_exc(file=sys.stdout)
    except BaseException:
        log("find_spec failed")
        traceback.print_exc(file=sys.stdout)
    sys.stdout.flush()

    log("importing " + name)
    sys.stdout.flush()
    try:
        module = importlib.import_module(name)
        log("imported " + name + " file=" + repr(getattr(module, "__file__", None)))
    except BaseException:
        log("import failed " + name)
        traceback.print_exc(file=sys.stdout)
    sys.stdout.flush()

log("=== LUVATRIX IOS IMPORT PROBE ===")
log("sys.version=" + sys.version.replace("\\n", " "))
log("sys.platform=" + sys.platform)
log("sys.executable=" + sys.executable)
log("sys.path=" + repr(sys.path))
try:
    import importlib.machinery
    log("EXTENSION_SUFFIXES=" + repr(importlib.machinery.EXTENSION_SUFFIXES))
except BaseException:
    traceback.print_exc(file=sys.stdout)

bundle = os.path.dirname(sys.executable)
for rel in [
    "PyPackages/numpy/core/_multiarray_umath.cpython-312-iphoneos.fwork",
    "PyPackages/numpy/core/_multiarray_umath.cpython-312-ios.fwork",
    "PyPackages/numpy/_core/_multiarray_umath.cpython-312-iphoneos.fwork",
    "Frameworks/numpy.core._multiarray_umath.framework/numpy.core._multiarray_umath",
]:
    path = os.path.join(bundle, rel)
    log("path " + rel + " exists=" + str(os.path.exists(path)))
    if path.endswith(".fwork") and os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                log("  content=" + fh.read().strip())
        except BaseException:
            traceback.print_exc(file=sys.stdout)

inspect_module("numpy.core._multiarray_umath")
inspect_module("numpy.core.multiarray")
inspect_module("numpy")
inspect_module("PIL._imaging")
inspect_module("PIL.Image")
log("=== PROBE COMPLETE ===")
sys.stdout.flush()
os._exit(0)
"""
    if LuvatrixPyRunSimpleString(script) != 0 {
        LuvatrixPyErrPrint()
    }
}

private func callPythonTouchEvents(_ events: [[String: Any]]) {
    guard !events.isEmpty else {
        return
    }
    let gstate = LuvatrixPyGILStateEnsure()
    defer { LuvatrixPyGILStateRelease(gstate) }

    guard let data = try? JSONSerialization.data(withJSONObject: events, options: []),
          let json = String(data: data, encoding: .utf8) else {
        print("[ios-hdi] failed to encode touch events")
        return
    }

    let script = """
try:
    from luvatrix_core.platform.ios.hdi_source import enqueue_native_touch_events
    enqueue_native_touch_events(\(json))
except BaseException as e:
    import sys, traceback
    print("PYTHON ERROR in touch HDI (" + type(e).__name__ + "):", flush=True)
    traceback.print_exc(file=sys.stdout)
"""
    if LuvatrixPyRunSimpleString(script) != 0 {
        LuvatrixPyErrPrint()
    }
}

private func callPythonSetAppActive(_ active: Bool) {
    let gstate = LuvatrixPyGILStateEnsure()
    defer { LuvatrixPyGILStateRelease(gstate) }

    let value = active ? "True" : "False"
    let script = """
try:
    from luvatrix_core.platform.ios.lifecycle import set_app_active
    set_app_active(\(value))
except BaseException as e:
    import sys, traceback
    print("PYTHON ERROR in iOS lifecycle (" + type(e).__name__ + "):", flush=True)
    traceback.print_exc(file=sys.stdout)
"""
    if LuvatrixPyRunSimpleString(script) != 0 {
        LuvatrixPyErrPrint()
    }
}

private func callPythonRestoreMetalLayerAfterForeground() {
    let gstate = LuvatrixPyGILStateEnsure()
    defer { LuvatrixPyGILStateRelease(gstate) }

    let script = """
try:
    from luvatrix_core.platform.ios.runner import restore_metal_layer_after_foreground
    restore_metal_layer_after_foreground()
except BaseException as e:
    import sys, traceback
    print("PYTHON ERROR in iOS layer restore (" + type(e).__name__ + "):", flush=True)
    traceback.print_exc(file=sys.stdout)
"""
    if LuvatrixPyRunSimpleString(script) != 0 {
        LuvatrixPyErrPrint()
    }
}

@MainActor
private func currentKeyWindow() -> UIWindow? {
    let scenes = UIApplication.shared.connectedScenes
        .compactMap { $0 as? UIWindowScene }
    let windows = scenes.flatMap { $0.windows }
    return windows.first { $0.isKeyWindow } ?? windows.first
}

@MainActor
private func activeWindowScreen() -> UIScreen? {
    let scenes = UIApplication.shared.connectedScenes
        .compactMap { $0 as? UIWindowScene }
    return scenes.first(where: { $0.activationState == .foregroundActive })?.screen
        ?? scenes.first?.screen
}

private let _appRenderLog = OSLog(subsystem: "com.luvatrix.app", category: "Render")
private let _appSignposter = OSSignposter(logHandle: _appRenderLog)

@MainActor
final class LuvatrixDisplayLinkTelemetry: NSObject {
    private var displayLink: CADisplayLink?
    private var callbackCount: Int = 0
    private var lastReportTimestamp: CFTimeInterval = 0
    private var reportWindowCount: Int = 0
    private var measuredFPS: Double = 0.0
    private let telemetryPath: String
    private let requestedFPS: Int
    private weak var screen: UIScreen?
    private let signposter = OSSignposter(logHandle: _appRenderLog)
    private var vsyncWriteFD: Int32 = -1
    private var vsyncFDResolved: Bool = false
    private var vsyncResolveAttempts: Int = 0

    private var screenMaxFPS: Int {
        screen?.maximumFramesPerSecond ?? activeWindowScreen()?.maximumFramesPerSecond ?? 60
    }

    private func resolveVsyncFD() {
        guard !vsyncFDResolved else { return }
        // Give up after ~600 ticks (~5s at 120Hz) so we stop calling getenv forever
        // if the app is running in matrix/non-scene mode with no pipe.
        vsyncResolveAttempts += 1
        guard vsyncResolveAttempts <= 600 else { vsyncFDResolved = true; return }
        guard let val = getenv("LUVATRIX_IOS_VSYNC_WRITE_FD"),
              let str = String(validatingUTF8: val),
              let fd = Int32(str), fd >= 0 else { return }
        // Only mark resolved once we have a valid fd so we keep retrying until
        // run_loop finishes its Python imports and creates the pipe (~1-2s).
        vsyncFDResolved = true
        vsyncWriteFD = fd
        print("[ios-vsync] resolved fd=\(fd) after \(vsyncResolveAttempts) ticks")
    }

    init(requestedFPS: Int, screen: UIScreen?) {
        self.requestedFPS = requestedFPS
        self.screen = screen
        let documents = NSSearchPathForDirectoriesInDomains(.documentDirectory, .userDomainMask, true).first
            ?? NSTemporaryDirectory()
        telemetryPath = (documents as NSString).appendingPathComponent("luvatrix_display_link.json")
        super.init()
        setenv("LUVATRIX_IOS_DISPLAY_LINK_TELEMETRY_PATH", telemetryPath, 1)
        setenv("LUVATRIX_IOS_SCREEN_MAX_FPS", "\(screenMaxFPS)", 1)
        setenv("LUVATRIX_IOS_LOW_POWER_MODE", ProcessInfo.processInfo.isLowPowerModeEnabled ? "1" : "0", 1)
    }

    func start() {
        guard displayLink == nil else {
            return
        }
        let link = CADisplayLink(target: self, selector: #selector(tick(_:)))
        if #available(iOS 15.0, *) {
            link.preferredFrameRateRange = CAFrameRateRange(
                minimum: Float(min(60, requestedFPS)),
                maximum: Float(requestedFPS),
                preferred: Float(requestedFPS)
            )
        } else {
            link.preferredFramesPerSecond = requestedFPS
        }
        link.add(to: .main, forMode: .common)
        displayLink = link
        print("[ios-displaylink] requested=\(requestedFPS) screen_max=\(screenMaxFPS) low_power=\(ProcessInfo.processInfo.isLowPowerModeEnabled ? 1 : 0) path=\(telemetryPath)")
        writeTelemetry(timestamp: CACurrentMediaTime())
    }

    func stop() {
        displayLink?.invalidate()
        displayLink = nil
    }

    @objc private func tick(_ link: CADisplayLink) {
        let spState = signposter.beginInterval("display_link_tick")
        defer { signposter.endInterval("display_link_tick", spState) }
        callbackCount += 1
        reportWindowCount += 1
        let now = link.timestamp
        if lastReportTimestamp == 0 {
            lastReportTimestamp = now
            resolveVsyncFD()
            return
        }
        let elapsed = now - lastReportTimestamp
        if elapsed >= 0.5 {
            measuredFPS = Double(reportWindowCount) / max(0.001, elapsed)
            reportWindowCount = 0
            lastReportTimestamp = now
            writeTelemetry(timestamp: now)
        }
        // Signal the Python present thread to wake and render the latest frame.
        if !vsyncFDResolved { resolveVsyncFD() }
        if vsyncWriteFD >= 0 {
            var ts: Double = link.targetTimestamp
            withUnsafeBytes(of: &ts) { buf in
                _ = write(vsyncWriteFD, buf.baseAddress!, 8)
            }
        }
    }

    private func writeTelemetry(timestamp: CFTimeInterval) {
        let payload: [String: Any] = [
            "callback_count": callbackCount,
            "measured_fps": measuredFPS,
            "requested_fps": requestedFPS,
            "screen_max_fps": screenMaxFPS,
            "low_power_mode": ProcessInfo.processInfo.isLowPowerModeEnabled,
            "timestamp": timestamp,
        ]
        guard let data = try? JSONSerialization.data(withJSONObject: payload, options: []) else {
            return
        }
        try? data.write(to: URL(fileURLWithPath: telemetryPath), options: [.atomic])
    }
}

final class LuvatrixTouchCaptureView: UIView {
    private var touchIDs: [ObjectIdentifier: Int] = [:]
    private var nextTouchID: Int = 1

    override init(frame: CGRect) {
        super.init(frame: frame)
        isOpaque = false
        backgroundColor = .clear
        isMultipleTouchEnabled = true
        isUserInteractionEnabled = true
        autoresizingMask = [.flexibleWidth, .flexibleHeight]
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    private func touchID(for touch: UITouch) -> Int {
        let key = ObjectIdentifier(touch)
        if let existing = touchIDs[key] {
            return existing
        }
        let assigned = nextTouchID
        nextTouchID += 1
        touchIDs[key] = assigned
        return assigned
    }

    private func emit(_ touches: Set<UITouch>, phase: String) {
        var events: [[String: Any]] = []
        for touch in touches {
            let p = touch.location(in: self)
            events.append([
                "touch_id": touchID(for: touch),
                "phase": phase,
                "x": Double(p.x),
                "y": Double(p.y),
                "force": Double(touch.force),
                "major_radius": Double(touch.majorRadius),
                "tap_count": touch.tapCount,
            ])
        }
        callPythonTouchEvents(events)
        if phase == "up" || phase == "cancel" {
            for touch in touches {
                touchIDs.removeValue(forKey: ObjectIdentifier(touch))
            }
        }
    }

    override func hitTest(_ point: CGPoint, with event: UIEvent?) -> UIView? {
        if LuvatrixWebViewBridge.shared.containsPoint(point, in: self) {
            return nil
        }
        return super.hitTest(point, with: event)
    }

    override func touchesBegan(_ touches: Set<UITouch>, with event: UIEvent?) {
        emit(touches, phase: "down")
    }

    override func touchesMoved(_ touches: Set<UITouch>, with event: UIEvent?) {
        emit(touches, phase: "move")
    }

    override func touchesEnded(_ touches: Set<UITouch>, with event: UIEvent?) {
        emit(touches, phase: "up")
    }

    override func touchesCancelled(_ touches: Set<UITouch>, with event: UIEvent?) {
        emit(touches, phase: "cancel")
    }
}

// MARK: - AppDelegate & SceneDelegate

@MainActor
@objc class AppDelegate: UIResponder, UIApplicationDelegate {
    // Owned strongly so UIWindow is not deallocated while running.
    @objc var window: UIWindow?
    private var displayLinkTelemetry: LuvatrixDisplayLinkTelemetry?
    private var hasStartedRuntime: Bool = false
    private var needsForegroundRestore: Bool = false

    func application(
        _ application: UIApplication,
        didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]?
    ) -> Bool {
        // Window attachment and Python runtime bootstrap run once when the
        // initial UIWindowScene connects in SceneDelegate.
        return true
    }

    func application(
        _ application: UIApplication,
        configurationForConnecting connectingSceneSession: UISceneSession,
        options: UIScene.ConnectionOptions
    ) -> UISceneConfiguration {
        let config = UISceneConfiguration(
            name: "Default Configuration",
            sessionRole: connectingSceneSession.role
        )
        config.delegateClass = SceneDelegate.self
        return config
    }

    func attachWindowAndStartRuntimeIfNeeded(for windowScene: UIWindowScene) -> UIWindow {
        let window = UIWindow(windowScene: windowScene)
        let rootVC = LuvatrixRootViewController()
        // Dark chrome so edge-to-edge WKWebView never flashes white under the
        // status bar / home indicator before the page paints.
        rootVC.view.backgroundColor = UIColor(
            red: 28.0 / 255.0,
            green: 28.0 / 255.0,
            blue: 28.0 / 255.0,
            alpha: 1.0
        )
        window.backgroundColor = rootVC.view.backgroundColor
        window.rootViewController = rootVC
        window.makeKeyAndVisible()
        self.window = window

        startRuntimeIfNeeded(in: window, screen: windowScene.screen)
        return window
    }

    private func installTouchCaptureIfNeeded(in window: UIWindow) {
        if window.subviews.contains(where: { $0 is LuvatrixTouchCaptureView }) {
            return
        }
        let capture = LuvatrixTouchCaptureView(frame: window.bounds)
        window.addSubview(capture)
        print("[ios-hdi] native touch capture installed frame=\(window.bounds)")
    }

    private func startRuntimeIfNeeded(in window: UIWindow, screen: UIScreen) {
        if hasStartedRuntime {
            installTouchCaptureIfNeeded(in: window)
            return
        }
        hasStartedRuntime = true

        let bounds = window.bounds.isEmpty ? screen.bounds : window.bounds
        let w = max(1, Int(bounds.width))
        let h = max(1, Int(bounds.height))

        if ProcessInfo.processInfo.arguments.contains("--luvatrix-import-probe")
            || Bundle.main.path(forResource: "LuvatrixImportProbe", ofType: nil) != nil {
            setenv("LUVATRIX_IMPORT_PROBE", "1", 1)
        }

        setupPython()
        luvatrix_signpost_init()

        let launchConfig = applyBundledLaunchConfig()
        let renderMode = envOrConfig("LUVATRIX_RENDER_MODE", launchConfig, default: "auto")
        let requestedFPS = Int(envOrConfig("LUVATRIX_IOS_PRESENT_FPS", launchConfig, default: "120")) ?? 120
        if renderMode == "scene" || renderMode == "auto" {
            displayLinkTelemetry = LuvatrixDisplayLinkTelemetry(
                requestedFPS: requestedFPS,
                screen: screen
            )
            // Do NOT start() yet — setup_ui sets LUVATRIX_IOS_VSYNC_WRITE_FD and we
            // need that env var to be visible before the first CADisplayLink tick fires.
        }

        // setup_ui must run on the main thread — we are on the main thread here.
        let setupState = _appSignposter.beginInterval("python_setup_ui")
        callPythonSetupUI(width: w, height: h)
        _appSignposter.endInterval("python_setup_ui", setupState)

        // Start after setup_ui so resolveVsyncFD() finds the pipe fd on the first tick.
        displayLinkTelemetry?.start()

        let targetWindow = currentKeyWindow() ?? window
        self.window = targetWindow
        installTouchCaptureIfNeeded(in: targetWindow)

        // Release the GIL on the main thread. After LuvatrixPyInitialize() the calling
        // thread owns the GIL. UIKit doesn't need it, and if we don't release it
        // the background thread's LuvatrixPyGILStateEnsure() will deadlock.
        LuvatrixPyEvalSaveThread()

        // Locate the bundled app directory (synced by the run-app CLI before xcodebuild)
        let appDir: String
        if let bundledPath = Bundle.main.path(forResource: "luvatrix_app", ofType: nil, inDirectory: "PyPackages") {
            appDir = bundledPath
        } else {
            fatalError("luvatrix_app not found in bundle — run: uv run main.py run-app <app_dir> --render ios-simulator")
        }

        // run_loop blocks; run it on a high-priority background thread.
        DispatchQueue.global(qos: .userInteractive).async {
            callPythonRunLoop(appDir: appDir)
        }
    }

    func handleWillResignActive() {
        guard hasStartedRuntime else { return }
        needsForegroundRestore = true
        setenv("LUVATRIX_IOS_APP_ACTIVE", "0", 1)
        callPythonSetAppActive(false)
        displayLinkTelemetry?.stop()
    }

    func handleDidEnterBackground() {
        guard hasStartedRuntime else { return }
        if !needsForegroundRestore {
            handleWillResignActive()
        }
    }

    func handleWillEnterForeground() {
        guard hasStartedRuntime else { return }
        setenv("LUVATRIX_IOS_APP_ACTIVE", "1", 1)
    }

    func handleDidBecomeActive() {
        guard hasStartedRuntime else { return }
        setenv("LUVATRIX_IOS_APP_ACTIVE", "1", 1)
        if needsForegroundRestore {
            needsForegroundRestore = false
            let restoreState = _appSignposter.beginInterval("foreground_restore")
            callPythonRestoreMetalLayerAfterForeground()
            _appSignposter.endInterval("foreground_restore", restoreState)
            callPythonSetAppActive(true)
            // Reset the display link so measured_fps reflects post-foreground rate
            displayLinkTelemetry?.stop()
            displayLinkTelemetry?.start()
        } else {
            callPythonSetAppActive(true)
        }
    }

    func applicationWillResignActive(_ application: UIApplication) {
        handleWillResignActive()
    }

    func applicationDidBecomeActive(_ application: UIApplication) {
        handleDidBecomeActive()
    }
}

/// Root VC for the Metal + WKWebView host. Forces a light status bar over dark chrome.
@MainActor
@objc class LuvatrixRootViewController: UIViewController {
    override var preferredStatusBarStyle: UIStatusBarStyle {
        .lightContent
    }

    override var prefersStatusBarHidden: Bool {
        false
    }

    override func viewDidLoad() {
        super.viewDidLoad()
        // Let child WKWebViews paint under the status bar / home indicator.
        edgesForExtendedLayout = .all
        extendedLayoutIncludesOpaqueBars = true
        additionalSafeAreaInsets = .zero
    }
}

@MainActor
@objc class SceneDelegate: UIResponder, UIWindowSceneDelegate {
    @objc var window: UIWindow?

    func scene(
        _ scene: UIScene,
        willConnectTo session: UISceneSession,
        options connectionOptions: UIScene.ConnectionOptions
    ) {
        guard let windowScene = scene as? UIWindowScene else {
            return
        }
        if let appDelegate = UIApplication.shared.delegate as? AppDelegate {
            self.window = appDelegate.attachWindowAndStartRuntimeIfNeeded(for: windowScene)
        }
    }

    func sceneWillResignActive(_ scene: UIScene) {
        (UIApplication.shared.delegate as? AppDelegate)?.handleWillResignActive()
    }

    func sceneDidEnterBackground(_ scene: UIScene) {
        (UIApplication.shared.delegate as? AppDelegate)?.handleDidEnterBackground()
    }

    func sceneWillEnterForeground(_ scene: UIScene) {
        (UIApplication.shared.delegate as? AppDelegate)?.handleWillEnterForeground()
    }

    func sceneDidBecomeActive(_ scene: UIScene) {
        (UIApplication.shared.delegate as? AppDelegate)?.handleDidBecomeActive()
    }
}
