import assert from "node:assert/strict";
import test from "node:test";

import { createInputAdapter } from "../../luvatrix_core/platform/web/runtime_assets/runtime/input.js";

const windowListeners = new Map();
globalThis.window = {
  addEventListener(type, handler) {
    windowListeners.set(type, handler);
  },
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
  assert.deepEqual(snapshot.keys_down, ["a", "b"]);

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
