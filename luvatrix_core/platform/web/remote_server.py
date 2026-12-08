"""WebSocket scene transport: run the app server-side, stream frames to the thin client.

``RemoteSceneServer`` owns a :class:`~luvatrix_core.platform.web.remote.RemoteTarget`
and a frame mailbox: every tick produces a command buffer; input snapshots from
the connected client flow back through ``push_input`` before the next tick.
``build_websocket_app`` adapts it to an aiohttp websocket handler, and
``run_remote_server`` hosts everything (client page at ``/``, WS at ``/ws``)
on an aiohttp or stdlib server.
"""

from __future__ import annotations

import asyncio
import json
import struct
import time
from pathlib import Path
from typing import Any, Callable

from luvatrix_core.platform.web.remote import RemoteTarget

CLIENT_HTML = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Nomic Assistant</title></head>
<body style="margin:0;background:#191d1a;overflow:hidden">
<canvas id="stage" tabindex="0" style="display:block;width:100vw;height:100vh"></canvas>
<div id="status" style="position:fixed;top:8px;left:10px;color:#919492;font:12px sans-serif">Connecting…</div>
<script type="module">
const canvas = document.getElementById("stage");
const status = document.getElementById("status");
const ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws");

function render(frame) {
  if (canvas.width !== frame.width || canvas.height !== frame.height) {
    canvas.width = frame.width;
    canvas.height = frame.height;
  }
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = "rgb(" + Math.round(frame.clear[0] * 255) + "," + Math.round(frame.clear[1] * 255) + "," + Math.round(frame.clear[2] * 255) + ")";
  ctx.fillRect(0, 0, frame.width, frame.height);
  const strings = frame.strings || [];
  for (let i = 0; i < (frame.headers || []).length; i += 4) {
    const op = frame.headers[i], start = frame.headers[i + 1], count = frame.headers[i + 2], id0 = frame.headers[i + 3];
    if (op === 1) continue; // clear handled above
    if (op === 3 || op === 19) {
      const a = frame.floats.slice(start, start + count);
      let color = [1, 1, 1, 1];
      if (op === 3 && count >= 8) color = a.slice(4, 8);
      ctx.fillStyle = "rgba(" + Math.round(color[0]*255) + "," + Math.round(color[1]*255) + "," + Math.round(color[2]*255) + "," + color[3] + ")";
      ctx.fillRect(a[0], a[1], a[2], a[3]);
    } else if (op === 5) {
      const a = frame.floats.slice(start, start + count);
      const text = strings[id0] ?? "";
      const color = a.length >= 8 ? a.slice(3, 7) : [0.9, 0.9, 0.9, 1];
      ctx.fillStyle = "rgba(" + Math.round(color[0]*255) + "," + Math.round(color[1]*255) + "," + Math.round(color[2]*255) + "," + color[3] + ")";
      ctx.font = a[2] + "px " + (strings[0] === text ? "Switzer" : "Switzer");
      ctx.textBaseline = "top";
      ctx.fillText(text, a[0], a[1], a[6] || undefined);
    }
  }
}

ws.onopen = () => { status.style.display = "none"; };
ws.onmessage = (ev) => {
  const msg = JSON.parse(ev.data);
  if (msg.type === "frame") render(msg.frame);
};
ws.onclose = () => { status.textContent = "Disconnected"; status.style.display = "block"; };

let mouse = { mouse_x: 0, mouse_y: 0, mouse_in_window: true, left_down: false, left_clicked: false, key_last: "", key_state: "", keys_down: [], touch_count: 0, scroll_x: 0, scroll_y: 0 };
window.addEventListener("keydown", (e) => { mouse.key_last = e.key; mouse.key_state = "down"; send(); });
window.addEventListener("keyup", (e) => { mouse.key_last = e.key; mouse.key_state = "up"; send(); });
canvas.addEventListener("pointermove", (e) => {
  const r = canvas.getBoundingClientRect();
  mouse.mouse_x = (e.clientX - r.left) * (canvas.width / r.width);
  mouse.mouse_y = (e.clientY - r.top) * (canvas.height / r.height);
});
canvas.addEventListener("pointerdown", (e) => { mouse.left_down = true; mouse.left_clicked = true; send(); });
window.addEventListener("pointerup", () => { mouse.left_down = false; });
let sendTimer = null;
function send() {
  if (sendTimer) return;
  sendTimer = setTimeout(() => {
    sendTimer = null;
    if (ws.readyState === 1) ws.send(JSON.stringify({ type: "input", snapshot: mouse }));
    mouse.left_clicked = false;
    mouse.key_state = "";
  }, 8);
}
setInterval(() => { if (ws.readyState === 1) send(); }, 16);
</script>
</body>
</html>
"""


class RemoteSceneServer:
    """Server-side scene pump with a frame mailbox for the connected client."""

    def __init__(self, app_dir: str | Path, *, width: int = 402, height: int = 874) -> None:
        self.target = RemoteTarget.load(app_dir)
        self.width = int(width)
        self.height = int(height)
        self.target.init_browser(width=self.width, height=self.height)
        self._frames: list[dict[str, Any]] = []
        self._last_tick = time.monotonic()
        self._clear: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 1.0)

    def tick(self, dt: float) -> dict[str, Any] | None:
        """Run one app loop; returns the new frame (or None if unchanged)."""
        frame = self.target.loop(dt)
        if frame is None:
            return None
        self._frames.append(frame)
        self._capture_clear(frame)
        return frame

    def _capture_clear(self, frame: dict[str, Any]) -> None:
        headers = frame.get("headers") or []
        floats = frame.get("floats") or []
        for i in range(0, len(headers), 4):
            if headers[i] == 1:  # OP_CLEAR
                start, count = headers[i + 1], headers[i + 2]
                values = floats[start : start + count]
                if len(values) >= 4:
                    self._clear = (
                        float(values[0]),
                        float(values[1]),
                        float(values[2]),
                        float(values[3]),
                    )
                return

    def push_input(self, snapshot: dict[str, Any]) -> None:
        """Run one app loop with the client's snapshot; resize on viewport changes.

        A snapshot carrying a new ``viewport`` re-layouts THIS session through
        the same deterministic path (the app reads the context dimensions on
        its next render), so resize/rotation/URL-bar collapse need no special
        casing.
        """
        viewport = snapshot.get("viewport") if isinstance(snapshot, dict) else None
        if isinstance(viewport, dict):
            try:
                new_width = int(round(float(viewport.get("width") or 0)))
                new_height = int(round(float(viewport.get("height") or 0)))
                dpr = float(viewport.get("devicePixelRatio") or 0)
            except (TypeError, ValueError):
                new_width = new_height = 0
                dpr = 0.0
            if new_width > 0 and new_height > 0:
                if (new_width, new_height) != (self.width, self.height) or dpr > 0:
                    self.width = new_width
                    self.height = new_height
                    self.target.resize(new_width, new_height, dpr if dpr > 0 else None)
        self.target.push_input(snapshot)

    def focus_input_hint(self) -> bool:
        """Whether the app wants a real keyboard focused in the client.

        Apps implement an optional ``remote_focus_input() -> bool`` hook; the
        scene renderer cannot raise a mobile OS keyboard on its own, so the
        hint travels on the frame protocol and the thin client focuses its
        hidden input element when it flips to True.
        """
        hook = getattr(self.target._app, "remote_focus_input", None)
        if not callable(hook):
            return False
        try:
            return bool(hook())
        except Exception:  # noqa: BLE001 - a broken hint must not kill ticks
            return False

    def composer_rect_hint(self) -> list[float] | None:
        """Scene rect of the composer input area, for synchronous focusing.

        Apps implement an optional ``remote_composer_rect() -> [x, y, w, h]``
        hook. iOS Safari only opens the OS keyboard for focus() inside the
        touch gesture; a frame-driven hint arrives outside it and works only
        sometimes. The client hit-tests taps against this rect in its
        touchend handler and focuses the proxy right there.
        """
        hook = getattr(self.target._app, "remote_composer_rect", None)
        if not callable(hook):
            return None
        try:
            rect = hook()
        except Exception:  # noqa: BLE001 - a broken hint must not kill ticks
            return None
        if not isinstance(rect, (list, tuple)) or len(rect) != 4:
            return None
        try:
            return [float(rect[0]), float(rect[1]), float(rect[2]), float(rect[3])]
        except (TypeError, ValueError):
            return None

    def collect_frames(self) -> list[dict[str, Any]]:
        """Drain the mailbox; the WS handler sends these to the client."""
        frames = self._frames
        self._frames = []
        return frames

    def client_html(self) -> str:
        return CLIENT_HTML


REMOTE_CLIENT_DIR = "remote_client"


def _app_font_face_rules(app_dir: str | Path | None) -> str:
    """One @font-face rule per bundled font file, served same-origin via /app/.

    Family comes from the file stem; a trailing -NNN suffix names the weight
    (Switzer-500.ttf -> family "Switzer", weight 500), matching how apps draw
    weighted canvas text through the command buffer. Without these rules the
    browser has no registered faces for the app's families and canvas text
    falls back to the renderer's monospace stack.
    """
    import re

    if app_dir is None:
        return ""
    fonts_dir = Path(app_dir) / "assets" / "fonts"
    if not fonts_dir.is_dir():
        return ""
    formats = {".ttf": "truetype", ".otf": "opentype", ".woff": "woff", ".woff2": "woff2"}
    rules = []
    for path in sorted(fonts_dir.iterdir()):
        if not path.is_file() or path.suffix.lower() not in formats:
            continue
        stem = path.stem
        match = re.fullmatch(r"(.*)-(\d{3})", stem)
        family, weight = (match.group(1), match.group(2)) if match else (stem, "400")
        rules.append(
            f'@font-face {{ font-family: "{family}"; font-weight: {weight}; '
            f'font-style: normal; src: url("./app/assets/fonts/{path.name}") '
            f'format("{formats[path.suffix.lower()]}"); }}'
        )
    return "\n".join(rules)


def build_remote_client(out_dir: str | Path, *, app_dir: str | Path | None = None) -> Path:
    """Emit the standalone Pyodide-free thin client.

    Copies the existing runtime renderer/input JS (the same command-buffer
    contract the Pyodide client renders) plus a WS glue page. No Python
    runtime ships: the browser runs JS only.
    """
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    runtime_src = Path(__file__).with_name("runtime_assets") / "runtime"
    for name in ("renderers.js", "command-buffer.js", "input.js"):
        source = runtime_src / name
        if source.is_file():
            (out / name).write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    # Content-hash cache busting: iOS Safari caches scripts when responses
    # carry no Cache-Control (the dev server adds no-store too, but the URL
    # must also change with content so a reload can never serve stale JS).
    import hashlib

    stamp = hashlib.sha256(
        ((out / "input.js").read_text(encoding="utf-8") + CLIENT_GLUE_JS).encode("utf-8")
    ).hexdigest()[:12]
    glue = CLIENT_GLUE_JS.replace('from "./input.js"', f'from "./input.js?v={stamp}"')
    glue = glue.replace('from "./renderers.js"', f'from "./renderers.js?v={stamp}"')
    (out / "client.js").write_text(glue, encoding="utf-8")
    html = CLIENT_HTML.replace('src="./client.js"', f'src="./client.js?v={stamp}"')
    # The app's bundled fonts become real registered faces on the page.
    html = html.replace("/* __APP_FONTS__ */", _app_font_face_rules(app_dir))
    (out / "index.html").write_text(html, encoding="utf-8")
    return out


CLIENT_GLUE_JS = """
// Thin WS client: renders server-side scene command buffers. JS only.
import { createInputAdapter, createKeyboardProxy, createTapIndicator, anchorStage, viewportMetrics } from "./input.js";
import { createRenderer } from "./renderers.js";

const canvas = document.getElementById("stage");
const canvas3d = document.getElementById("stage3d");
const status = document.getElementById("status");
const cacheKey = Date.now().toString(36);
// The server scene (frame.width/height) stays 1x; the backing store scales
// by the device pixel ratio so 3x phones paint crisp scene pixels.
const scene = { width: 0, height: 0 };
function deviceDpr() {
  return (window.devicePixelRatio || 1);
}
// One endpoint serves every device: the client reports its metrics and the
// server sizes this connection's session to them.
function viewportSize() {
  const metrics = viewportMetrics(getVisualViewport());
  return { width: metrics.width, height: metrics.height };
}
// env() insets are only readable from a probe element's computed style.
function safeAreaInsets() {
  const zero = { top: 0, right: 0, bottom: 0, left: 0 };
  try {
    const probe = document.createElement("div");
    probe.style.cssText =
      "position:fixed;top:-1px;left:-1px;visibility:hidden;" +
      "padding-top:env(safe-area-inset-top);padding-right:env(safe-area-inset-right);" +
      "padding-bottom:env(safe-area-inset-bottom);padding-left:env(safe-area-inset-left);";
    document.body.appendChild(probe);
    const cs = getComputedStyle(probe);
    const insets = {
      top: parseFloat(cs.paddingTop) || 0,
      right: parseFloat(cs.paddingRight) || 0,
      bottom: parseFloat(cs.paddingBottom) || 0,
      left: parseFloat(cs.paddingLeft) || 0,
    };
    probe.remove();
    return insets;
  } catch {
    return zero;
  }
}
function deviceMetrics() {
  return {
    viewport: viewportSize(),
    devicePixelRatio: deviceDpr(),
    touch: (navigator.maxTouchPoints || 0) > 0 ||
      (window.matchMedia && matchMedia("(pointer: coarse)").matches),
    safeArea: safeAreaInsets(),
  };
}

const input = createInputAdapter(canvas);
const renderer = await createRenderer(canvas, status, { webglCanvas: canvas3d });

// Dev-only tap indicator (?dev=taps): a fading dot + x/y label at the
// post-transform coordinates each tap resolves to. Off by default.
const tapDev =
  new URLSearchParams(location.search).get("dev") === "taps" ||
  /[#&?]dev=taps\b/.test(location.hash + "?" + location.search) ||
  location.hash.includes("dev=taps");
const tapIndicator = tapDev
  ? createTapIndicator({
      getCanvas: () => ({ width: canvas.width, height: canvas.height }),
      getSceneSize: () => ({ width: scene.width, height: scene.height }),
    })
  : null;

// Hidden input so a composer tap raises the mobile OS keyboard: the server
// reports focusInput when the app focuses the scene composer.
const keyboard = createKeyboardProxy();
// The OS keyboard's committed text is ground truth: iOS Safari double-fires
// keydowns through autocorrect/predictive inserts, and raw key events cannot
// be trusted for text. The app prefers this value when present.
// Enter must still ship the PRE-Enter value alongside the Enter key event
// (that pair IS the submit); the proxy then restarts empty for the next
// draft, so chars typed right after Enter never join the submitted text.
let pendingSubmitValue = null;
window.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && keyboard) {
    pendingSubmitValue = keyboard.value();
    keyboard.setValue("");
  }
});
// Synchronous in-gesture focus: iOS Safari opens the OS keyboard reliably
// only when focus() runs inside the touch handler. The frame-driven hint
// above is a best-effort backup; every tap inside the composer rect (shipped
// on frames) focuses the proxy right here, in the gesture call stack.
canvas.addEventListener(
  "touchend",
  (event) => {
    if (!composerRect || !keyboard) return;
    for (const touch of event.changedTouches) {
      const [x, y] = input.toScene(touch.clientX, touch.clientY);
      const [rx, ry, rw, rh] = composerRect;
      if (x >= rx && x <= rx + rw && y >= ry && y <= ry + rh) {
        keyboard.focus();
        break;
      }
    }
  },
  { passive: true },
);
const focusInputEl = document.getElementById("focus-proxy") || null;

const ws = new WebSocket(
  (location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws"
);
function getVisualViewport() {
  return typeof window !== "undefined" ? window.visualViewport || null : null;
}
// Keyboard show/hide is another viewport change: iOS Safari shrinks
// visualViewport.height and grows offsetTop without a window resize, so the
// stage re-anchors to the visual viewport (no body-background void between
// the stage and the keyboard) and the snapshot re-reports the metrics.
function reanchor() {
  anchorStage(canvas, getVisualViewport());
}
// iOS visualViewport resize bursts carry intermediate heights during the
// keyboard animation and can miss the final settled state; the trailing
// settle timer re-reports so the settled metrics always win the layout.
let viewportSettleTimer = null;
function reportViewportSettled() {
  if (viewportSettleTimer) clearTimeout(viewportSettleTimer);
  viewportSettleTimer = setTimeout(() => { viewportSettleTimer = null; sendInput(); }, 120);
}
const visualViewportObject = getVisualViewport();
if (visualViewportObject) {
  visualViewportObject.addEventListener("resize", () => { reanchor(); sendInput(); reportViewportSettled(); });
  // iOS pans the VISUAL viewport during keyboard cycles; pin the page scroll
  // there too or offsetTop residue shifts the anchored stage between cycles.
  visualViewportObject.addEventListener("scroll", () => { window.scrollTo(0, 0); reanchor(); });
}
window.addEventListener("resize", () => { sendInput(); reportViewportSettled(); });
window.addEventListener("orientationchange", () => { sendInput(); reportViewportSettled(); });
// iOS scroll-into-view on focus scrolls the document; pin the page scroll
// so the layout viewport cannot drift across a keyboard cycle.
window.addEventListener("scroll", () => window.scrollTo(0, 0));
ws.onopen = () => {
  status && (status.style.display = "none");
  // First thing on connect: report this device so the server sizes the
  // session (layout picks mobile vs desktop from these metrics).
  ws.send(JSON.stringify({ type: "hello", metrics: deviceMetrics() }));
};
ws.onclose = () => {
  if (status) {
    status.textContent = "Disconnected";
    status.style.display = "block";
  }
};
let composerRect = null;
let focusHintSeen = false;

function positionProxyOverComposer() {
  if (!keyboard || !composerRect) return;
  const rect = canvas.getBoundingClientRect();
  // Scene size, not the (DPR-scaled) backing store: the proxy overlays CSS px.
  const sceneWidth = Math.max(1, scene.width || canvas.width / deviceDpr());
  const sceneHeight = Math.max(1, scene.height || canvas.height / deviceDpr());
  const scaleX = Math.max(1, rect.width) / sceneWidth;
  const scaleY = Math.max(1, rect.height) / sceneHeight;
  const style = keyboard.el.style;
  style.left = `${rect.left + composerRect[0] * scaleX}px`;
  style.top = `${rect.top + composerRect[1] * scaleY}px`;
  style.width = `${Math.max(1, composerRect[2] * scaleX)}px`;
  style.height = `${Math.max(1, composerRect[3] * scaleY)}px`;
}

ws.onmessage = (ev) => {
  const msg = JSON.parse(ev.data);
  if (msg.type !== "frame") return;
  if (msg.composerRect) {
    composerRect = msg.composerRect;
    positionProxyOverComposer();
  }
  // Edge-triggered keyboard hint: focus only on the false->true transition.
  // A per-frame focus re-opened the keyboard on every tap; blurs stay app-
  // owned (the app drops the hint when the composer blurs), so the client
  // never blurs the proxy from a frame.
  const focusHint = !!msg.focusInput;
  if (focusHint && keyboard && !focusHintSeen) keyboard.focus();
  focusHintSeen = focusHint;
  // NEVER blur from a frame: iOS only reopens the OS keyboard for focus()
  // inside a touch gesture, so a snapshot-driven blur would strand the user
  // with a closed keyboard mid-draft. Focus comes from the touchend path.
  const f = msg.frame;
  // The server sends plain JSON arrays; the renderer consumes typed arrays.
  const frame = {
    headers: new Uint32Array(f.headers || []),
    floats: new Float32Array(f.floats || []),
    strings: f.strings || [],
    width: f.width || 1,
    height: f.height || 1,
    clear: f.clear || [],
  };
  scene.width = frame.width;
  scene.height = frame.height;
  // Exact scene-px CSS sizing: the canvas is never CSS-stretched, so a
  // frame that lags a window resize letterboxes instead of squashing.
  canvas.style.width = frame.width + "px";
  canvas.style.height = frame.height + "px";
  // Anchor to the visual viewport (keyboard pans) and paint the page
  // background with the frame's clear color so no dark void shows between
  // the stage and the keyboard or in transient letterbox bands.
  reanchor();
  if (frame.clear && frame.clear.length >= 3) {
    const [r, g, b] = frame.clear;
    document.body.style.background = `rgb(${Math.round(r * 255)}, ${Math.round(g * 255)}, ${Math.round(b * 255)})`;
  }
  // Keep the CSS->scene input mapping DPR-independent while the backing
  // store scales by the device ratio (crisp on 3x phones).
  input.setSceneSize(frame.width, frame.height);
  const dpr = deviceDpr();
  renderer.render(frame, { dpr });
};

function sendInput() {
  if (ws.readyState !== 1) return;
  const snapshot = input.snapshot();
  snapshot.key_events = snapshot.key_events || [];
  snapshot.viewport = { width: viewportSize().width, height: viewportSize().height, devicePixelRatio: deviceDpr() };
  if (keyboard) {
    // Always ship the key: string while focused, null when blurred, so a
    // stale value can never linger server-side and overwrite app state.
    snapshot.composer_value =
      pendingSubmitValue !== null
        ? pendingSubmitValue
        : document.activeElement === keyboard.el
          ? keyboard.value()
          : null;
  }
  if (tapIndicator && (snapshot.left_clicked || snapshot.touch_count > 0)) {
    // Show the post-transform point the hit-test actually received.
    tapIndicator.register(snapshot.mouse_x, snapshot.mouse_y, {
      rect: canvas.getBoundingClientRect(),
    });
  }
  ws.send(JSON.stringify({ type: "input", snapshot }));
  // Events ship exactly once: drain the queue the same tick it was read, so
  // the next send cannot replay a key that already reached the server.
  input.endFrame();
  pendingSubmitValue = null;
}

// Touch must ship its snapshot in the same tick the adapter recorded it:
// the 33ms interval can race endFrame on WebKit and drop the tap entirely.
canvas.addEventListener("touchstart", () => sendInput(), { passive: true });
canvas.addEventListener("touchend", () => sendInput(), { passive: true });
canvas.addEventListener("pointerdown", () => sendInput(), { passive: true });
window.setInterval(sendInput, 33);
canvas.focus();
"""

CLIENT_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Nomic Assistant</title>
<style>
  /* __APP_FONTS__ */
  html, body { width: 100%; height: 100%; margin: 0; background: #191d1a; overflow: hidden; }
  #stage-wrap { position: relative; width: 100dvw; height: 100dvh; }
  #stage3d { position: absolute; inset: 0; width: 100%; height: 100%; display: block; z-index: 0; }
  #stage { position: fixed; left: 0; top: 0; display: block; z-index: 1; outline: none; touch-action: manipulation; image-rendering: pixelated; }
  #status { position: fixed; left: 10px; top: 8px; color: #919492; font: 12px system-ui; }
</style>
</head>
<body>
<div id="stage-wrap">
  <canvas id="stage3d" aria-hidden="true"></canvas>
  <canvas id="stage" tabindex="0"></canvas>
</div>
<div id="status" data-transport="WebSocket">Connecting…</div>
<script type="module" src="./client.js"></script>
</body>
</html>
"""


def format_input_log_line(payload: dict[str, Any], *, now: float | None = None) -> str | None:
    """One JSON log line for a snapshot worth diagnosing, else None.

    Only snapshots that carry typing/tap signal are logged (a key event, a
    non-null composer_value, a click, or a touch): the idle 33ms heartbeat
    would drown the interesting lines otherwise.
    """
    import json as _json
    from datetime import datetime, timezone

    key_events = payload.get("key_events")
    composer_value = payload.get("composer_value")
    if (
        not key_events
        and composer_value is None
        and not payload.get("left_clicked")
        and not payload.get("touch_count")
    ):
        return None
    stamp = datetime.fromtimestamp(now if now is not None else time.time(), tz=timezone.utc)
    return (
        _json.dumps(
            {
                "ts": stamp.isoformat(timespec="milliseconds"),
                "composer_value": composer_value,
                "key_events": key_events,
                "key_last": payload.get("key_last"),
                "keys_down": payload.get("keys_down"),
                "touch_count": payload.get("touch_count"),
                "left_clicked": payload.get("left_clicked"),
                "mouse": [payload.get("mouse_x"), payload.get("mouse_y")],
            }
        )
        + "\n"
    )


def resolve_scene_size(metrics: Any) -> tuple[int, int]:
    """Resolve the scene's CSS-px size from reported client device metrics.

    Pure and deterministic by construction: identical metrics always resolve
    to identical output (no clocks, counters, or hidden state), inputs are
    clamped, and the fallback is the CLI default. The scene stays in CSS px —
    ``devicePixelRatio`` never changes it (the client scales only the canvas
    backing store), and safe-area insets are carried for apps that inset
    their chrome without shrinking the scene.
    """
    viewport: dict[str, Any] = {}
    if isinstance(metrics, dict) and isinstance(metrics.get("viewport"), dict):
        viewport = metrics["viewport"]

    def clamp(value: Any, fallback: int) -> int:
        try:
            number = int(round(float(value)))
        except (TypeError, ValueError):
            return fallback
        return max(1, min(16384, number))

    return (
        clamp(viewport.get("width"), 402),
        clamp(viewport.get("height"), 874),
    )


class RemoteSessionManager:
    """One app instance per connected client, sized by its device metrics.

    A single serve-web-remote endpoint serves every device: each WebSocket
    connection opens its own ``RemoteSceneServer`` (and therefore its own
    app instance), sized either from the client's hello metrics or from the
    CLI default for metric-less clients (tests, raw sockets) — preserving
    the single-server behavior those rely on.
    """

    def __init__(self, app_dir: str | Path, *, width: int = 402, height: int = 874) -> None:
        self._app_dir = app_dir
        self._default_size = (int(width), int(height))

    def open_session(self) -> "RemoteSceneServer":
        return RemoteSceneServer(
            self._app_dir, width=self._default_size[0], height=self._default_size[1]
        )

    def open_session_for_metrics(self, metrics: Any) -> "RemoteSceneServer":
        width, height = resolve_scene_size(metrics)
        session = RemoteSceneServer(self._app_dir, width=width, height=height)
        try:
            dpr = float(metrics.get("devicePixelRatio") or 0) if isinstance(metrics, dict) else 0.0
        except (TypeError, ValueError):
            dpr = 0.0
        if dpr > 0:
            session.target.set_device_pixel_ratio(dpr)
        return session

    @staticmethod
    def close_session(session: "RemoteSceneServer") -> None:
        try:
            session.target.teardown()
        except Exception:  # noqa: BLE001 - teardown must never break the connection loop
            pass


def build_websocket_app(server: Any) -> Callable[[Any], Any]:
    """Build a websocket handler coroutine for the server."""

    async def handler(ws: Any) -> None:
        import os as _os

        input_log_path = _os.environ.get("LUVATRIX_REMOTE_INPUT_LOG") or None
        # A RemoteSessionManager gives every connection its own app
        # instance; a bare RemoteSceneServer keeps the legacy single-server
        # behavior (tests drive it directly).
        manager = server if isinstance(server, RemoteSessionManager) else None
        session = manager.open_session() if manager is not None else server
        # Send the first frame immediately so the client paints.
        session.tick(0.016)
        for frame in session.collect_frames():
            await _send_frame(ws, frame, session._clear, session.focus_input_hint(), session.composer_rect_hint())
        try:
            while True:
                # The socket timeout (not asyncio.wait_for) drives the tick:
                # wait_for cannot cancel a blocking recv.
                try:
                    message = await ws.receive_str(timeout=0.033)
                except (TimeoutError, asyncio.TimeoutError):
                    message = None
                if message:
                    parsed = json.loads(message)
                    if parsed.get("type") == "hello" and manager is not None:
                        # The client's reported metrics size THIS connection's
                        # session from now on; the interim default-sized
                        # session is torn down.
                        next_session = manager.open_session_for_metrics(parsed.get("metrics"))
                        manager.close_session(session)
                        session = next_session
                        session.tick(0.016)
                        for frame in session.collect_frames():
                            await _send_frame(ws, frame, session._clear, session.focus_input_hint(), session.composer_rect_hint())
                    elif parsed.get("type") == "input":
                        snapshot = parsed.get("snapshot") or {}
                        if input_log_path is not None:
                            line = format_input_log_line(snapshot)
                            if line is not None:
                                try:
                                    with open(input_log_path, "a", encoding="utf-8") as fh:
                                        fh.write(line)
                                except OSError:
                                    pass  # logging must never break the input path
                        session.push_input(snapshot)
                dt = min(0.1, max(0.001, time.monotonic() - session._last_tick))
                session._last_tick = time.monotonic()
                session.tick(dt)
                focus = session.focus_input_hint()
                composer_rect = session.composer_rect_hint()
                for frame in session.collect_frames():
                    await _send_frame(ws, frame, session._clear, focus, composer_rect)
        except Exception:  # noqa: BLE001 - connection closed
            return
        finally:
            if manager is not None:
                manager.close_session(session)

    return handler


async def _send_frame(
    ws: Any,
    frame: dict[str, Any],
    clear: tuple[float, float, float, float],
    focus_input: bool = False,
    composer_rect: list[float] | None = None,
) -> None:
    frame = dict(frame)
    frame.setdefault("clear", list(clear))
    payload: dict[str, Any] = {"type": "frame", "frame": frame, "focusInput": focus_input}
    if composer_rect is not None:
        payload["composerRect"] = composer_rect
    await ws.send_str(json.dumps(payload))


def run_remote_server(
    app_dir: str | Path,
    *,
    host: str = "127.0.0.1",
    port: int = 8769,
    width: int = 402,
    height: int = 874,
) -> None:
    """Host the thin client and its WebSocket with the stdlib only.

    Uses ``http.server`` for the page and a raw-socket WebSocket (RFC 6455
    subset: text frames, no compression) to avoid adding aiohttp as a
    dependency of the web target.
    """
    import base64
    import hashlib
    import struct
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    server = RemoteSessionManager(app_dir, width=width, height=height)
    ws_handler = build_websocket_app(server)

    import mimetypes

    client_dir = Path(__file__).with_name(REMOTE_CLIENT_DIR)
    build_remote_client(client_dir, app_dir=app_dir)
    app_dir = Path(app_dir)  # the /app/ route joins app_dir with asset paths

    class ClientHandler(BaseHTTPRequestHandler):
        # RFC 6455 requires HTTP/1.1: WebKit (real iOS Safari) rejects a
        # WebSocket upgrade answered over an HTTP/1.0 status line, which is
        # BaseHTTPRequestHandler's default protocol_version.
        protocol_version = "HTTP/1.1"
        # Unbuffered request reads: a buffered rfile would swallow WebSocket
        # frames that arrive in the same TCP segment as the HTTP upgrade.
        rbufsize = 0

        def do_GET(self):  # noqa: N802 - stdlib naming
            route = self.path.split("?")[0]
            if route.startswith("/ws"):
                self._handle_ws()
                return
            if route == "/":
                self._serve_file(client_dir / "index.html", "text/html; charset=utf-8")
                return
            if route.startswith("/app/"):
                rel = route[len("/app/"):].lstrip("/")
                target = (app_dir / rel).resolve()
                if not target.is_file() or app_dir.resolve() not in target.parents:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self._serve_file(target, mimetypes.guess_type(str(target))[0] or "application/octet-stream")
                return
            rel = route.lstrip("/")
            target = (client_dir / rel).resolve()
            if client_dir.resolve() not in target.parents or not target.is_file():
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self._serve_file(target, mimetypes.guess_type(str(target))[0] or "application/octet-stream")

        def _serve_file(self, target: Path, content_type: str) -> None:
            body = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            # This is a live preview server: a cached page or script must
            # never mask a deploy. Versioned URLs bust on content change;
            # no-store keeps mid-session reloads fresh too.
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _handle_ws(self) -> None:
            key = self.headers.get("Sec-WebSocket-Key")
            if not key:
                self.send_response(400)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            accept = base64.b64encode(
                hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()
                ).digest()
            ).decode()
            self.send_response(101)
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.send_header("Sec-WebSocket-Accept", accept)
            self.end_headers()
            _ws_serve(self.connection, server, ws_handler)

        def log_message(self, format: str, *args: object) -> None:
            return

    httpd = ThreadingHTTPServer((host, port), ClientHandler)
    print(f"[luvatrix] remote web app ready at http://{host}:{port}")
    httpd.serve_forever()


class _WsConnection:
    """Raw-socket RFC 6455 text-frame websocket for the stdlib server."""

    def __init__(self, sock: Any) -> None:
        self._sock = sock
        self._buf = b""

    async def send_str(self, text: str) -> None:
        payload = text.encode("utf-8")
        # Server frames are unmasked per RFC 6455: no mask bit, no mask key.
        header = bytearray([0x81])  # FIN + text opcode
        length = len(payload)
        if length < 126:
            header.append(length)
        elif length < 65536:
            header.append(126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(127)
            header.extend(struct.pack("!Q", length))
        self._sock.sendall(bytes(header) + payload)

    async def receive_str(self, timeout=None):
        # Read one client text frame (masked). Simplified: single-frame only.
        try:
            if timeout is not None:
                self._sock.settimeout(timeout)
            header = self._recv_exact(2)
            opcode = header[0] & 0x0F
            length = header[1] & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8))[0]
            mask = self._recv_exact(4)
            payload = bytearray(self._recv_exact(length))
            for i in range(len(payload)):
                payload[i] ^= mask[i % 4]
            if opcode == 0x8:  # close
                raise ConnectionError("client closed")
            return payload.decode("utf-8", errors="replace")
        except TimeoutError:
            raise TimeoutError("no message") from None

    def _recv_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise ConnectionError("socket closed")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    async def close(self):
        try:
            self._sock.close()
        except OSError:
            pass


def _ws_serve(sock: Any, server: Any, handler: Any) -> None:
    """Drive the async handler on a dedicated event loop for this socket."""

    async def runner() -> None:
        connection = _WsConnection(sock)
        await handler(connection)

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(runner())
    except (ConnectionError, TimeoutError, OSError):
        pass
    finally:
        loop.close()