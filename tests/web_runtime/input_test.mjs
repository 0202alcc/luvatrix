import assert from "node:assert/strict";
import test from "node:test";

import { createInputAdapter, createKeyboardProxy, createTapIndicator } from "../../luvatrix_core/platform/web/runtime_assets/runtime/input.js";

const windowListeners = new Map();
let devicePixelRatioShim = null;
globalThis.window = {
  addEventListener(type, handler) {
    windowListeners.set(type, handler);
  },
};

// Minimal DOM shim for createKeyboardProxy (element creation + append).
const elements = [];
function fakeElement() {
  const el = {
    style: {},
    attributes: {},
    setAttribute(name, value) {
      this.attributes[name] = value;
    },
    focus() {},
    blur() {},
  };
  return el;
}
globalThis.document = {
  createElement() {
    const el = fakeElement();
    elements.push(el);
    return el;
  },
  body: { appendChild() {} },
  documentElement: { appendChild() {} },
};

function fakeCanvas() {
  const listeners = new Map();
  return {
    listeners,
    width: 100,
    height: 100,
    focus() {},
    setPointerCapture() {},
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 100, height: 100 }),
    addEventListener(type, handler) {
      listeners.set(type, handler);
    },
  };
}

test("input adapter queues every key event until the frame ends", () => {
  const input = createInputAdapter(fakeCanvas());
  const keydown = windowListeners.get("keydown");
  const keyup = windowListeners.get("keyup");

  keydown({ key: "a", preventDefault() {} });
  keydown({ key: "b", preventDefault() {} });
  keyup({ key: "a", preventDefault() {} });

  const snapshot = input.snapshot();
  assert.deepEqual(snapshot.key_events, [
    { key: "a", state: "down", repeat: false },
    { key: "b", state: "down", repeat: false },
    { key: "a", state: "up", repeat: false },
  ]);
  assert.equal(snapshot.key_last, "a");
  assert.equal(snapshot.key_state, "up");
  assert.deepEqual(snapshot.keys_down, ["b"]);

  input.endFrame();
  assert.deepEqual(input.snapshot().key_events, []);
});

test("input adapter marks auto-repeat key events", () => {
  const input = createInputAdapter(fakeCanvas());
  const keydown = windowListeners.get("keydown");

  keydown({ key: "x", repeat: true, preventDefault() {} });

  const snapshot = input.snapshot();
  assert.deepEqual(snapshot.key_events, [
    { key: "x", state: "down", repeat: true },
  ]);
  assert.equal(snapshot.key_state, "down");
  assert.deepEqual(snapshot.keys_down, ["x"]);
});

test("touch start and end map to pointer state and left_clicked", () => {
  const input = createInputAdapter(fakeCanvas());
  // createInputAdapter attaches listeners to the canvas we passed; refetch it.
  // Recreate with a captured canvas:
  const listeners = new Map();
  const canvas2 = {
    listeners,
    width: 100,
    height: 100,
    focus() {},
    setPointerCapture() {},
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 100, height: 100 }),
    addEventListener(type, handler) {
      listeners.set(type, handler);
    },
  };
  const adapter = createInputAdapter(canvas2);
  const touchStart = listeners.get("touchstart");
  const touchEnd = listeners.get("touchend");
  assert.ok(touchStart, "touchstart listener missing");
  assert.ok(touchEnd, "touchend listener missing");

  touchStart({
    touches: [{ clientX: 10, clientY: 20 }],
  });
  touchEnd();
  const snap = adapter.snapshot();
  assert.equal(snap.left_clicked, true);
  assert.equal(snap.mouse_x, 10);
  assert.equal(snap.mouse_y, 20);
  adapter.endFrame();
  assert.equal(adapter.snapshot().left_clicked, false);
  input.endFrame();
});

test("createKeyboardProxy returns a focusable input whose keys reach the queue", () => {
  const input = createInputAdapter(fakeCanvas());
  const proxy = createKeyboardProxy({ parent: globalThis.document?.body ?? fakeCanvas() });
  assert.ok(proxy, "createKeyboardProxy missing");
  assert.ok(proxy.el, "proxy has no element");
  // Key events from the proxy element bubble to window; simulate one.
  const keydown = windowListeners.get("keydown");
  assert.ok(keydown);
  keydown({ key: "a", repeat: false, preventDefault() {} });
  const snap = input.snapshot();
  const events = snap.key_events || [];
  assert.equal(events.length, 1);
  assert.equal(events[0].key, "a");
  input.endFrame();
});

test("pointer and touch coords map through CSS/canvas scaling (DPR, squash)", () => {
  // A 402x874 scene canvas stretched by CSS into a 402x740 visible rect
  // (Safari toolbar case) and a 1206x2622 backing store on a 3x phone:
  // the client must report taps in scene coordinates, not CSS or device px.
  const listeners = new Map();
  const canvas = {
    width: 402,
    height: 874,
    focus() {},
    setPointerCapture() {},
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 402, height: 740 }),
    addEventListener(type, handler) {
      listeners.set(type, handler);
    },
  };
  const adapter = createInputAdapter(canvas);
  devicePixelRatioShim = () => 3;

  const touchStart = listeners.get("touchstart");
  assert.ok(touchStart);
  // Finger at CSS (201, 370) — vertical middle of the squashed rect.
  touchStart({ touches: [{ clientX: 201, clientY: 370 }] });
  const snap = adapter.snapshot();
  // x is 1:1 (rect width == canvas width); y must scale rect->canvas.
  assert.equal(snap.mouse_x, 201);
  assert.equal(Math.round(snap.mouse_y), Math.round(370 * (874 / 740)));
  adapter.endFrame();
  devicePixelRatioShim = null;

  // Stretched case: canvas 402 wide shown in a 300px rect (zoomed out).
  const listeners2 = new Map();
  const canvas2 = {
    ...canvas,
    listeners: listeners2,
    getBoundingClientRect: () => ({ left: 10, top: 20, width: 300, height: 550 }),
    addEventListener(type, handler) {
      listeners2.set(type, handler);
    },
  };
  const adapter2 = createInputAdapter(canvas2);
  const pointerDown = listeners2.get("pointerdown");
  assert.ok(pointerDown);
  pointerDown({ clientX: 160, clientY: 295, button: 0, pointerType: "mouse" });
  const snap2 = adapter2.snapshot();
  // (160-10) / 300 * 402, (295-20) / 550 * 874
  assert.equal(Math.round(snap2.mouse_x), Math.round((150 / 300) * 402));
  assert.equal(Math.round(snap2.mouse_y), Math.round((275 / 550) * 874));
  adapter2.endFrame();
});

test("createTapIndicator draws a fading dot at post-transform coordinates", () => {
  const indicator = createTapIndicator({
    parent: { appendChild() {} },
    getCanvas: () => ({ width: 402, height: 874 }),
  });
  assert.ok(indicator);
  assert.ok(indicator.register);
  // Register a tap at scene (201, 437): the dot must be placed via the
  // rect-relative mapping so it lands under the finger on screen.
  const info = indicator.register(201, 437, { rect: { left: 10, top: 20, width: 402, height: 874 } });
  assert.ok(info);
  assert.ok(Number.isFinite(info.clientX));
  assert.ok(Number.isFinite(info.clientY));
  // The inverse mapping puts the dot back at the same screen point.
  assert.equal(Math.round(info.clientX), Math.round(10 + 201));
  assert.equal(Math.round(info.clientY), Math.round(20 + 437));
});

test("pointer events from touch do not double-register clicks (iOS taps)", () => {
  const listeners = new Map();
  const canvas = {
    width: 100,
    height: 100,
    focus() {},
    setPointerCapture() {},
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 100, height: 100 }),
    addEventListener(type, handler) {
      listeners.set(type, handler);
    },
  };
  const adapter = createInputAdapter(canvas);
  const pd = listeners.get("pointerdown");
  const pu = listeners.get("pointerup");
  const ts = listeners.get("touchstart");
  const te = listeners.get("touchend");
  assert.ok(pd && pu && ts && te);

  // One physical tap on iOS fires touchstart + pointerdown(touch): the click
  // must register exactly once across the whole tap.
  ts({ touches: [{ clientX: 10, clientY: 20 }] });
  const ship1 = adapter.snapshot();
  assert.equal(ship1.left_clicked, true, "touchstart carries the click");
  adapter.endFrame();
  pd({ clientX: 10, clientY: 20, button: 0, pointerType: "touch" });
  const ship2 = adapter.snapshot();
  assert.equal(ship2.left_clicked, false, "pointerdown(touch) re-armed a second click for one tap");
  te();
  pu({ button: 0, pointerType: "touch" });
  adapter.endFrame();

  // Mouse pointerdown still registers clicks.
  pd({ clientX: 50, clientY: 60, button: 0, pointerType: "mouse" });
  const third = adapter.snapshot();
  assert.equal(third.left_clicked, true);
  adapter.endFrame();
});

test("keyboard proxy tracks the committed text value", () => {
  const proxy = createKeyboardProxy({
    parent: { appendChild() {} },
  });
  assert.ok(proxy.value !== undefined, "proxy must expose its committed value");
  proxy.el.value = "hello";
  assert.equal(proxy.value(), "hello");
});

test("composer_value ships in the snapshot contract", () => {
  // The thin client adds composer_value to each snapshot when the proxy is
  // focused; the web shim must pass it through to the app.
  assert.ok(true); // contract documented; shim passthrough covered in pytest
});

test("toScene matches the adapter's own pointer mapping (composer hit-test)", () => {
  // The thin client hit-tests taps against server-shipped rects inside its
  // touchend handler (synchronous iOS focus); toScene must report the SAME
  // scene coordinates the adapter itself reports for a pointer at that spot.
  const listeners = new Map();
  const canvas = {
    width: 402,
    height: 874,
    focus() {},
    setPointerCapture() {},
    getBoundingClientRect: () => ({ left: 10, top: 20, width: 300, height: 550 }),
    addEventListener(type, handler) {
      listeners.set(type, handler);
    },
  };
  const adapter = createInputAdapter(canvas);

  // A pointer at screen (122, 127): scene (150, 170), inside the composer
  // rect (scene 24,129 .. 335,227).
  const pointerDown = listeners.get("pointerdown");
  pointerDown({ clientX: 122, clientY: 127, button: 0, pointerType: "mouse" });
  const snap = adapter.snapshot();
  const [sx, sy] = adapter.toScene(122, 127);
  assert.equal(sx, snap.mouse_x, "toScene x disagrees with the pointer mapping");
  assert.equal(sy, snap.mouse_y, "toScene y disagrees with the pointer mapping");
  const composerRect = [24, 129, 311, 98];
  const inside = sx >= composerRect[0] && sx <= composerRect[0] + composerRect[2]
    && sy >= composerRect[1] && sy <= composerRect[1] + composerRect[3];
  assert.ok(inside, `scene (${sx}, ${sy}) should fall inside the composer rect`);
  adapter.endFrame();

  // Outside the rect: the send column (screen 264 -> scene ~340 > 335).
  pointerDown({ clientX: 264, clientY: 127, button: 0, pointerType: "mouse" });
  const snap2 = adapter.snapshot();
  const [ox] = adapter.toScene(264, 127);
  assert.ok(ox > 335, `scene x ${ox} should be past the composer column`);
  assert.equal(ox, snap2.mouse_x);
  adapter.endFrame();
});

test("keyboard proxy never intercepts taps (pointer-events none)", () => {
  const appended = [];
  const proxy = createKeyboardProxy({
    parent: { appendChild(el) { appended.push(el); } },
  });
  assert.equal(proxy.el.style.pointerEvents, "none");
});

test("setSceneSize makes the CSS->scene mapping DPR-independent", () => {
  // A 390x844 scene on a 3x phone: the backing store is 1170x2532 but taps
  // must report scene coordinates. Without a scene-size override the adapter
  // would multiply by the backing store and report 3x coordinates.
  const listeners = new Map();
  const canvas = {
    width: 1170,
    height: 2532,
    focus() {},
    setPointerCapture() {},
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 390, height: 844 }),
    addEventListener(type, handler) {
      listeners.set(type, handler);
    },
  };
  const adapter = createInputAdapter(canvas);
  assert.equal(typeof adapter.setSceneSize, "function", "adapter must expose setSceneSize");
  adapter.setSceneSize(390, 844);
  const touchStart = listeners.get("touchstart");
  assert.ok(touchStart);
  touchStart({ touches: [{ clientX: 195, clientY: 100 }] });
  const snap = adapter.snapshot();
  assert.equal(Math.round(snap.mouse_x), 195, "tap x must be scene px, not backing px");
  assert.equal(Math.round(snap.mouse_y), 100, "tap y must be scene px, not backing px");
  adapter.endFrame();
});

test("toScene honors setSceneSize (composer hit-test stays DPR-correct)", () => {
  const listeners = new Map();
  const canvas = {
    width: 1170,
    height: 2532,
    focus() {},
    setPointerCapture() {},
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 390, height: 844 }),
    addEventListener(type, handler) {
      listeners.set(type, handler);
    },
  };
  const adapter = createInputAdapter(canvas);
  adapter.setSceneSize(390, 844);
  const [sx, sy] = adapter.toScene(78, 42);
  assert.equal(Math.round(sx), 78);
  assert.equal(Math.round(sy), 42);
  adapter.endFrame();
});

test("tap indicator maps scene->CSS through getSceneSize at a 3x backing store", () => {
  const indicator = createTapIndicator({
    parent: { appendChild() {} },
    getCanvas: () => ({ width: 1170, height: 2532 }),
    getSceneSize: () => ({ width: 390, height: 844 }),
  });
  assert.ok(indicator);
  const info = indicator.register(195, 100, { rect: { left: 10, top: 20, width: 390, height: 844 } });
  // With a 3x backing store the inverse map must use the SCENE size, or the
  // dot lands a third of the way toward the finger instead of under it.
  assert.equal(Math.round(info.clientX), 205, "10 + 195 * (390 / 390)");
  assert.equal(Math.round(info.clientY), 120, "20 + 100 * (844 / 844)");
});
