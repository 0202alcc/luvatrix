export function createInputAdapter(canvas) {
  const activeKeys = new Set();
  const touches = new Map();
  const keyEvents = [];
  let lastPinchDistance = 0;
  // When the canvas backing store is DPR-scaled (thin remote client), the
  // adapter must map CSS px to SCENE px, not backing px: the caller feeds the
  // server's frame dimensions after each frame (setSceneSize); without it
  // the mapping keeps using the backing store (1x behavior).
  let sceneSize = null;
  const state = {
    mouse_x: 0,
    mouse_y: 0,
    mouse_in_window: false,
    left_down: false,
    right_down: false,
    left_clicked: false,
    right_clicked: false,
    pressure: 0,
    pinch: 0,
    rotation: 0,
    scroll_x: 0,
    scroll_y: 0,
    key_last: "",
    key_state: "",
    keys_down: [],
    active_touches: {},
  };

  function point(event) {
    const rect = canvas.getBoundingClientRect();
    const sourceWidth = sceneSize ? sceneSize.width : canvas.width;
    const sourceHeight = sceneSize ? sceneSize.height : canvas.height;
    const scaleX = sourceWidth / Math.max(1, rect.width);
    const scaleY = sourceHeight / Math.max(1, rect.height);
    return {
      x: (event.clientX - rect.left) * scaleX,
      y: (event.clientY - rect.top) * scaleY,
    };
  }

  function updateTouchGesture() {
    const points = Array.from(touches.values());
    state.active_touches = Object.fromEntries(touches);
    if (points.length < 2) {
      lastPinchDistance = 0;
      return;
    }
    const [a, b] = points;
    const dx = b[0] - a[0];
    const dy = b[1] - a[1];
    const distance = Math.hypot(dx, dy);
    if (lastPinchDistance > 0 && distance > 0) {
      state.pinch = distance / lastPinchDistance - 1;
    }
    lastPinchDistance = distance;
  }

  canvas.addEventListener("pointermove", (event) => {
    const pt = point(event);
    state.mouse_x = pt.x;
    state.mouse_y = pt.y;
    state.mouse_in_window = true;
    state.pressure = Number(event.pressure || state.pressure || 0);
    if (event.pointerType === "touch" && touches.has(event.pointerId)) {
      touches.set(event.pointerId, [pt.x, pt.y]);
      updateTouchGesture();
    }
  });
  canvas.addEventListener("pointerleave", () => {
    state.mouse_in_window = false;
  });
  canvas.addEventListener("pointerdown", (event) => {
    // Touch gestures are owned by the touchstart/touchend handlers: iOS fires
    // BOTH pointer and touch events for one tap, and registering the click
    // here too made every tap land twice.
    if (event.pointerType === "touch") {
      canvas.focus();
      canvas.setPointerCapture?.(event.pointerId);
      const pt = point(event);
      touches.set(event.pointerId, [pt.x, pt.y]);
      updateTouchGesture();
      return;
    }
    canvas.focus();
    canvas.setPointerCapture?.(event.pointerId);
    const pt = point(event);
    state.mouse_x = pt.x;
    state.mouse_y = pt.y;
    state.mouse_in_window = true;
    state.left_down = (event.button || 0) === 0 ? true : state.left_down;
    state.right_down = (event.button || 0) === 2 ? true : state.right_down;
    state.left_clicked = (event.button || 0) === 0 ? true : state.left_clicked;
    state.right_clicked = (event.button || 0) === 2 ? true : state.right_clicked;
    state.pressure = Number(event.pressure || 0);
  });
  canvas.addEventListener("pointerup", (event) => {
    if (event.pointerType === "touch") {
      touches.delete(event.pointerId);
      updateTouchGesture();
      return;
    }
    state.left_down = (event.button || 0) === 0 ? false : state.left_down;
    state.right_down = (event.button || 0) === 2 ? false : state.right_down;
    state.pressure = 0;
  });
  canvas.addEventListener("touchstart", (event) => {
    // iOS Safari fires pointer events for taps since 13, but suppresses them
    // during scroll/gesture handling; this touch fallback guarantees taps
    // always map onto the pointer state the app hit-tests.
    if (event.defaultPrevented) return;
    const touch = event.touches[0] || event.changedTouches[0];
    if (!touch) return;
    const pt = point(touch);
    state.mouse_x = pt.x;
    state.mouse_y = pt.y;
    state.mouse_in_window = true;
    state.left_down = true;
    state.left_clicked = true;
  }, { passive: true });
  canvas.addEventListener("touchend", () => {
    state.left_down = false;
  }, { passive: true });
  canvas.addEventListener("contextmenu", (event) => event.preventDefault());
  canvas.addEventListener("wheel", (event) => {
    event.preventDefault();
    const pt = point(event);
    state.mouse_x = pt.x;
    state.mouse_y = pt.y;
    state.mouse_in_window = pt.x >= 0 && pt.y >= 0 && pt.x <= canvas.width && pt.y <= canvas.height;
    state.scroll_x = event.deltaX;
    state.scroll_y = event.deltaY;
  }, { passive: false });
  window.addEventListener("keydown", (event) => {
    if (["w", "a", "s", "d", "q", "e", "ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(event.key)) {
      event.preventDefault();
    }
    activeKeys.add(event.key);
    state.key_last = event.key;
    state.key_state = "down";
    state.keys_down = Array.from(activeKeys);
    if (keyEvents.length < 128) {
      keyEvents.push({ key: event.key, state: "down", repeat: Boolean(event.repeat) });
    }
  }, { passive: false });
  window.addEventListener("keyup", (event) => {
    if (["w", "a", "s", "d", "q", "e", "ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(event.key)) {
      event.preventDefault();
    }
    activeKeys.delete(event.key);
    state.key_last = event.key;
    state.key_state = "up";
    state.keys_down = Array.from(activeKeys);
    if (keyEvents.length < 128) {
      keyEvents.push({ key: event.key, state: "up", repeat: false });
    }
  }, { passive: false });

  return {
    // CSS->scene mapping override for DPR-scaled backing stores: the caller
    // (thin client) feeds the server frame's scene dimensions here.
    setSceneSize(width, height) {
      sceneSize = {
        width: Number(width) > 0 ? Number(width) : canvas.width,
        height: Number(height) > 0 ? Number(height) : canvas.height,
      };
    },
    // Screen (client) coordinates -> scene coordinates, the same transform
    // the pointer/touch handlers use. The thin client reuses it to hit-test
    // taps against server-shipped rects (e.g. the composer) synchronously.
    toScene(clientX, clientY) {
      const pt = point({ clientX, clientY });
      return [pt.x, pt.y];
    },
    snapshot() {
      return {
        ...state,
        active_touches: { ...state.active_touches },
        touch_count: Object.keys(state.active_touches).length,
        keys_down: [...state.keys_down],
        key_events: keyEvents.map((event) => ({ ...event })),
      };
    },
    endFrame() {
      state.scroll_x = 0;
      state.scroll_y = 0;
      state.pinch = 0;
      state.left_clicked = false;
      state.right_clicked = false;
      state.key_state = "";
      keyEvents.length = 0;
    },
  };
}


/**
 * A hidden focusable input so mobile browsers will open the OS keyboard.
 *
 * iOS/Android Safari only raise the soft keyboard for a focused form control;
 * a canvas-focused page has none. The proxy input sits off-screen (still
 * focusable), and its key events bubble to the window listeners the input
 * adapter already uses — no extra wiring. Callers should disable zoom side
 * effects by keeping font-size >= 16px (set here).
 */
export function createKeyboardProxy({ parent = null } = {}) {
  if (typeof document === "undefined") return null;
  const el = document.createElement("input");
  el.type = "text";
  el.autocapitalize = "off";
  el.autocorrect = "off";
  el.autocomplete = "off";
  el.spellcheck = false;
  el.setAttribute("aria-label", "Keyboard input");
  el.style.position = "fixed";
  el.style.left = "-9999px";
  el.style.top = "0";
  el.style.width = "1px";
  el.style.height = "1px";
  el.style.opacity = "0";
  el.style.fontSize = "16px"; // iOS zooms the viewport below 16px on focus.
  // The proxy is a focus anchor, never a tap target: taps belong to the
  // canvas (scene hit-testing), so keep pointer events flowing past it.
  el.style.pointerEvents = "none";
  (parent || document.body || document.documentElement).appendChild(el);
  return {
    el,
    value() {
      return el.value;
    },
    setValue(next) {
      el.value = next;
    },
    focus() {
      el.focus({ preventScroll: true });
    },
    blur() {
      el.blur();
    },
  };
}


/**
 * Dev-only tap indicator: a fading dot at the *post-transform* coordinates
 * each registered tap actually resolved to. Enable via a query param like
 * ?dev=taps; never on in production. If the dot lands offset from the finger
 * on a real device, the CSS/canvas transform is wrong.
 *
 * `register(x, y, { rect })` takes scene coordinates plus the canvas's
 * getBoundingClientRect, maps them back to screen space for the overlay, and
 * returns the screen point. The caller wires input events through it.
 */
export function createTapIndicator({ parent = null, getCanvas = null, getSceneSize = null } = {}) {
  if (typeof document === "undefined") return null;
  const host = parent || document.body || document.documentElement;
  let dot = null;
  let label = null;
  let animationHandle = null;
  let startedAt = 0;
  let lastInfo = null;
  const DURATION_MS = 1500;

  function ensureElements() {
    if (dot) return;
    dot = document.createElement("div");
    dot.setAttribute("aria-hidden", "true");
    Object.assign(dot.style, {
      position: "fixed",
      width: "36px",
      height: "36px",
      borderRadius: "50%",
      background: "rgba(102, 154, 144, 0.95)",
      border: "3px solid rgba(255,255,255,0.95)",
      boxShadow: "0 0 12px 2px rgba(102, 154, 144, 0.7)",
      pointerEvents: "none",
      zIndex: "99999",
      opacity: "0",
      transform: "translate(-50%, -50%) scale(1.6)",
    });
    label = document.createElement("div");
    Object.assign(label.style, {
      position: "fixed",
      font: "11px monospace",
      color: "#fff",
      background: "rgba(0,0,0,0.65)",
      padding: "1px 4px",
      borderRadius: "3px",
      pointerEvents: "none",
      zIndex: "9999",
      opacity: "0",
    });
    host.appendChild(dot);
    host.appendChild(label);
  }

  function tick(now) {
    if (!dot || !lastInfo) return;
    const elapsed = now - startedAt;
    const t = Math.min(1, elapsed / DURATION_MS);
    // Pulse in, then fade out.
    const scale = t < 0.2 ? 1.6 - 3 * t : 1.0;
    const opacity = t < 0.25 ? t / 0.25 : 1 - (t - 0.25) / 0.75;
    dot.style.opacity = String(opacity);
    dot.style.transform = `translate(-50%, -50%) scale(${scale})`;
    label.style.opacity = String(Math.max(0, opacity - 0.2));
    if (t < 1) {
      animationHandle = requestAnimationFrame(tick);
    } else {
      dot.style.opacity = "0";
      label.style.opacity = "0";
      animationHandle = null;
    }
  }

  return {
    register(x, y, { rect } = {}) {
      ensureElements();
      let clientX = x;
      let clientY = y;
      const canvas = typeof getCanvas === "function" ? getCanvas() : null;
      // DPR-scaled backing stores must map back through the SCENE size, or
      // the dot lands a fraction of the way toward the finger.
      const scene = typeof getSceneSize === "function" ? getSceneSize() : null;
      const mapWidth = scene && scene.width ? scene.width : canvas ? canvas.width : 0;
      const mapHeight = scene && scene.height ? scene.height : canvas ? canvas.height : 0;
      if (rect && rect.width && rect.height && mapWidth && mapHeight) {
        // Inverse of the input mapping: scene px -> screen CSS px.
        clientX = rect.left + (x / mapWidth) * rect.width;
        clientY = rect.top + (y / mapHeight) * rect.height;
      }
      const info = { clientX, clientY, sceneX: x, sceneY: y };
      lastInfo = info;
      dot.style.left = `${clientX}px`;
      dot.style.top = `${clientY}px`;
      label.style.left = `${clientX + 26}px`;
      label.style.top = `${clientY - 30}px`;
      label.textContent = `${Math.round(x)},${Math.round(y)}`;
      startedAt = (typeof performance !== "undefined" ? performance.now() : Date.now());
      // Paint the peak state immediately so the dot is visible even if
      // requestAnimationFrame is throttled or stalls on a real device.
      dot.style.opacity = "1";
      dot.style.transform = "translate(-50%, -50%) scale(1.2)";
      label.style.opacity = "1";
      if (typeof requestAnimationFrame === "function") {
        if (animationHandle) cancelAnimationFrame(animationHandle);
        animationHandle = requestAnimationFrame(tick);
      } else {
        setTimeout(tick, 33);
      }
      return info;
    },
    get lastTap() {
      return lastInfo;
    },
  };
}

/**
 * Visual viewport geometry, offsets included. iOS Safari shrinks
 * visualViewport.height and grows offsetTop when the software keyboard
 * opens — without firing a window resize — so offsets are first-class
 * metrics: the client anchors its stage to them and reports the size to
 * the server through the same deterministic layout path.
 */
export function viewportMetrics(vv = null) {
  if (vv) {
    return {
      width: Math.round(vv.width),
      height: Math.round(vv.height),
      offsetLeft: vv.offsetLeft || 0,
      offsetTop: vv.offsetTop || 0,
      scale: vv.scale || 1,
    };
  }
  if (typeof window !== "undefined") {
    return {
      width: window.innerWidth,
      height: window.innerHeight,
      offsetLeft: 0,
      offsetTop: 0,
      scale: (window.devicePixelRatio && 1) || 1,
    };
  }
  return { width: 0, height: 0, offsetLeft: 0, offsetTop: 0, scale: 1 };
}

/**
 * Pin the stage to the visual viewport: fixed-position left/top from the
 * visual viewport offsets, so keyboard pans never leave a body-background
 * void between the stage and the keyboard. Pure: the anchor is a function
 * of the current visual viewport geometry only.
 */
export function anchorStage(stage, vv = null) {
  const anchor = viewportMetrics(vv);
  if (!stage || !stage.style) return { left: 0, top: 0 };
  stage.style.left = `${anchor.offsetLeft}px`;
  stage.style.top = `${anchor.offsetTop}px`;
  return { left: anchor.offsetLeft, top: anchor.offsetTop };
}
