import assert from "node:assert/strict";
import test from "node:test";

import { CanvasRenderer } from "../../luvatrix_core/platform/web/runtime_assets/runtime/renderers.js";

// The thin client renders the server's scene into the canvas backing store.
// On a 3x phone the backing store must be scene x DPR with a matching context
// transform, or the browser upscales 1x CSS pixels and everything looks
// pixelated. The server scene (frame.width/height) stays 1x; only the
// backing store and the ctx transform carry the DPR.

function recordingCanvas() {
  const calls = { setTransform: [], fillRect: [], clearRect: [] };
  const ctx = {
    fillStyle: null,
    font: "",
    textBaseline: "",
    setTransform(...args) {
      calls.setTransform.push(args);
    },
    fillRect(...args) {
      calls.fillRect.push(args);
    },
    clearRect(...args) {
      calls.clearRect.push(args);
    },
  };
  const canvas = {
    width: 0,
    height: 0,
    getContext() {
      return ctx;
    },
    addEventListener() {},
  };
  return { canvas, ctx, calls };
}

function clearFrame(width, height) {
  return {
    headers: [1, 0, 4, 0],
    floats: [0.98, 0.98, 0.976, 1.0],
    strings: [],
    width,
    height,
  };
}

test("canvas backing store scales by the device pixel ratio", () => {
  const { canvas, calls } = recordingCanvas();
  const renderer = new CanvasRenderer(canvas);
  renderer.render(clearFrame(390, 844), { dpr: 3 });
  assert.equal(canvas.width, 1170, "backing width must be scene width x dpr");
  assert.equal(canvas.height, 2532, "backing height must be scene height x dpr");
  assert.ok(
    calls.setTransform.some((args) => args.length >= 6 && args[0] === 3 && args[3] === 3),
    "the 2d context must draw scene coordinates under a dpr transform",
  );
});

test("clear fills the scene rectangle, not the backing store", () => {
  const { canvas, calls } = recordingCanvas();
  const renderer = new CanvasRenderer(canvas);
  renderer.render(clearFrame(390, 844), { dpr: 3 });
  const clearFill = calls.fillRect.find((args) => args[2] >= 390);
  assert.ok(clearFill, "a clear fill wider than one scene row must have been issued");
  assert.equal(clearFill[0], 0);
  assert.equal(clearFill[1], 0);
  assert.equal(clearFill[2], 390, "clear must cover scene width, not backing width");
  assert.equal(clearFill[3], 844, "clear must cover scene height, not backing height");
});

test("dpr defaults to 1 so 1x displays never upscale", () => {
  const { canvas } = recordingCanvas();
  const renderer = new CanvasRenderer(canvas);
  renderer.render(clearFrame(390, 844));
  assert.equal(canvas.width, 390);
  assert.equal(canvas.height, 844);
});

test("every render re-applies the transform so mid-session zoom stays crisp", () => {
  const { canvas, calls } = recordingCanvas();
  const renderer = new CanvasRenderer(canvas);
  renderer.render(clearFrame(390, 844), { dpr: 3 });
  renderer.render(clearFrame(390, 844), { dpr: 2 });
  assert.equal(canvas.width, 780, "a dpr change must resize the backing store");
  const scales = calls.setTransform.map((args) => args[0]);
  assert.deepEqual(scales, [3, 2], "the transform must be re-applied per render");
});

test("transparent clears cover the scene rectangle under the transform", () => {
  const { canvas, calls } = recordingCanvas();
  const renderer = new CanvasRenderer(canvas);
  renderer.render(clearFrame(390, 844), { dpr: 3, transparent: true });
  assert.equal(calls.clearRect.length, 1);
  assert.equal(calls.clearRect[0][2], 390, "clearRect must use scene width");
  assert.equal(calls.clearRect[0][3], 844, "clearRect must use scene height");
});
