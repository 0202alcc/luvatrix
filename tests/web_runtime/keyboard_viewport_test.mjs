import assert from "node:assert/strict";
import test from "node:test";

import { viewportMetrics, anchorStage } from "../../luvatrix_core/platform/web/runtime_assets/runtime/input.js";

// The iOS software keyboard shrinks visualViewport and grows offsetTop
// without a window resize; the stage must re-anchor to the visual viewport
// or a solid body-background void shows between the stage and the keyboard.

function fakeViewport({ width, height, offsetLeft = 0, offsetTop = 0, scale = 1 }) {
  const listeners = new Map();
  return {
    width,
    height,
    offsetLeft,
    offsetTop,
    scale,
    addEventListener(type, handler) {
      listeners.set(type, handler);
    },
    listeners,
  };
}

test("viewportMetrics reports visual viewport geometry incl. offsets", () => {
  const vv = fakeViewport({ width: 390, height: 350, offsetLeft: 0, offsetTop: 118 });
  const metrics = viewportMetrics(vv);
  assert.equal(metrics.width, 390);
  assert.equal(metrics.height, 350);
  assert.equal(metrics.offsetLeft, 0);
  assert.equal(metrics.offsetTop, 118);
  assert.equal(metrics.scale, 1);
});

test("anchorStage pins the stage to the visual viewport (keyboard open)", () => {
  const stage = { style: {} };
  const anchor = anchorStage(stage, fakeViewport({ width: 390, height: 350, offsetLeft: 8, offsetTop: 118 }));
  assert.equal(anchor.left, 8);
  assert.equal(anchor.top, 118);
  assert.equal(stage.style.left, "8px");
  assert.equal(stage.style.top, "118px");
});

test("anchorStage is the identity at zero offsets (keyboard closed)", () => {
  const stage = { style: {} };
  const anchor = anchorStage(stage, fakeViewport({ width: 390, height: 844 }));
  assert.equal(anchor.left, 0);
  assert.equal(anchor.top, 0);
  assert.equal(stage.style.left, "0px");
  assert.equal(stage.style.top, "0px");
});

test("anchorStage tolerates a missing viewport", () => {
  const stage = { style: {} };
  const anchor = anchorStage(stage, null);
  assert.deepEqual(anchor, { left: 0, top: 0 });
});
