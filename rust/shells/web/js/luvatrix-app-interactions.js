// The app-native interaction glue (Alec's Dec 13 port commission): wires
// the Rust `AppInteractions` wasm surface into a browser page. Everything
// that owns behavior lives in Rust — this file only bridges DOM events:
//
// - a HIDDEN NATIVE <input> carries composer typing, so the iOS soft
//   keyboard and IME work on a real phone (the input is visually hidden
//   but focusable: opacity 0, 1px, positioned over the composer field;
//   its font-size is 16px so iOS Safari never focus-auto-zooms);
// - pointer events on the fitted canvas are mapped page-CSS -> frame
//   coordinates and dispatched to `AppInteractions::tap`, which owns
//   hit-testing, menus, the thread, and the layout surgery;
// - after any executed dispatch the page re-presents
//   `AppInteractions::compose(base)` through the scene runtime, so the
//   overlays (thread bubbles, menus, chip, highlights, the collapsed
//   re-layout) render IN-CANVAS — no DOM overlay owns UI behavior;
// - the state + geometry manifest is published as
//   `globalThis.__luvatrixAppUIState` after every change, for harnesses.

const STATE_KEY = "__luvatrixAppUIState";
const COMPOSER_INPUT_ID = "luvatrix-composer-input";

function defaultEnvError(missing) {
  return new Error(
    `luvatrix-app-interactions: ${missing} is required (see attachAppInteractions)`,
  );
}

export function attachAppInteractions(env) {
  const {
    wasm, // the initialized wasm module (exports AppInteractions)
    frame, // "mobile" | "desktop"
    canvas, // the fitted <canvas>
    getBaseJson, // () => string: the base scene document JSON
    repaint, // async (runtime) => void: present + read back the frame
    runtime, // the SceneRuntime instance fonts are also registered with
    fonts = [], // [{ name, bytes }] — Switzer, for measurement parity
  } = env;
  if (!wasm) throw defaultEnvError("wasm");
  if (!frame) throw defaultEnvError("frame");
  if (!canvas) throw defaultEnvError("canvas");
  if (!getBaseJson) throw defaultEnvError("getBaseJson");
  if (!repaint) throw defaultEnvError("repaint");

  const interactions = new wasm.AppInteractions(frame);
  for (const font of fonts) {
    interactions.set_font_bytes(font.name, font.bytes);
  }

  // The hidden native composer input: the ONLY DOM piece of the
  // interaction layer. It must stay focusable (iOS refuses keyboards for
  // display:none inputs), so it is visually hidden instead — opacity 0,
  // 1x1, parked inside the composer field's page rect. font-size 16px is
  // the iOS focus-auto-zoom defense.
  let input = document.getElementById(COMPOSER_INPUT_ID);
  if (!input) {
    input = document.createElement("input");
    input.id = COMPOSER_INPUT_ID;
    input.type = "text";
    input.autocomplete = "off";
    input.setAttribute("aria-label", "Ask Nomic anything");
    input.style.cssText =
      "position: fixed; opacity: 0; width: 1px; height: 1px; " +
      "border: none; background: transparent; padding: 0; margin: 0; " +
      "font-size: 16px; pointer-events: none; z-index: -1;";
    document.body.appendChild(input);
  }

  let inFlight = false;
  let pending = false;
  async function presentComposed() {
    if (inFlight) {
      // Never drop the latest state: queue a trailing repaint so the
      // canvas always lands on the most recent dispatch (a dropped
      // send-button repaint once left a stale 2-bubble frame).
      pending = true;
      return;
    }
    inFlight = true;
    try {
      await repaint(getBaseJson(), interactions);
    } finally {
      inFlight = false;
      if (pending) {
        pending = false;
        presentComposed();
      }
    }
  }

  function publish() {
    globalThis[STATE_KEY] = JSON.parse(interactions.ui_state_json());
  }

  // Page CSS -> frame coordinates (the fitted canvas transform).
  function framePointWith(rect, clientX, clientY) {
    const state = globalThis[STATE_KEY];
    const frameWidth = state ? state.geometry.frame.width : 390;
    const scale = rect.width / frameWidth;
    return { x: (clientX - rect.left) / scale, y: (clientY - rect.top) / scale };
  }

  async function dispatchTap(event) {
    const rect = canvas.getBoundingClientRect();
    const { x, y } = framePointWith(rect, event.clientX, event.clientY);
    const outcome = interactions.tap(x, y);
    // Publish even on no-ops: the state machine records blocked submits
    // and misses as observable state (harnesses assert on them).
    const state = JSON.parse(interactions.ui_state_json());
    globalThis[STATE_KEY] = state;
    if (outcome.executed() > 0) {
      if (state.focus === "composer") {
        // The hidden native input is what opens the iOS soft keyboard.
        input.focus({ preventScroll: true });
        input.value = state.text;
      } else if (state.searchOpen) {
        // The open search field takes the keyboard too.
        input.focus({ preventScroll: true });
        input.value = state.search || "";
      } else if (state.lastAction === "search-close") {
        input.blur();
      }
      await presentComposed();
    } else if (env.onMiss) {
      // A tap outside every app control: the page decides (the prototype
      // replay lane, in the demo).
      env.onMiss(x, y);
    }
  }

  canvas.addEventListener("pointerup", (event) => {
    dispatchTap(event);
  });

  // Touch taps on the canvas must not steal the hidden input's focus:
  // Chromium's touchend default action focuses the tapped node (the
  // canvas), which blurs the composer and kills the caret on
  // Chromium-based touch devices. iOS keeps the programmatic focus from
  // the user-gesture handler; this makes touch behavior uniform. The
  // glue reads pointerup, so suppressing the touchend default (synthetic
  // clicks/focus) has no other effect.
  canvas.addEventListener("touchend", (event) => event.preventDefault(), {
    passive: false,
  });

  input.addEventListener("input", () => {
    interactions.set_text(input.value);
    publish();
    presentComposed();
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      const outcome = interactions.submit();
      publish();
      if (outcome.executed() > 0) {
        input.value = "";
        presentComposed();
      }
    }
  });
  input.addEventListener("blur", () => {
    interactions.blur_composer();
    publish();
    presentComposed();
  });

  // The caret blink: the composer is drawn in-canvas, so the blink is a
  // re-present driven here every 500ms while the composer is focused
  // (Rust owns the caret's position and phase; the page only ticks it).
  setInterval(() => {
    const state = globalThis[STATE_KEY];
    if (state && state.focus === "composer") {
      interactions.toggle_caret();
      publish();
      presentComposed();
    }
  }, 500);

  publish();
  return {
    interactions,
    presentComposed,
    refresh: publish,
    get state() {
      return globalThis[STATE_KEY];
    },
  };
}
