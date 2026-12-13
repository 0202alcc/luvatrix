import assert from "node:assert/strict";
import test from "node:test";

import { decodeCommandBuffer, OPCODES } from "../../luvatrix_core/platform/web/runtime_assets/runtime/command-buffer.js";
import { CanvasRenderer, LayeredSceneRenderer, WebGpuRenderer } from "../../luvatrix_core/platform/web/runtime_assets/runtime/renderers.js";

test("decoder handles v1 command headers", () => {
  const decoded = decodeCommandBuffer({
    headers: new Uint32Array([
      OPCODES.CLEAR, 0, 4, 0,
      OPCODES.CAMERA_3D, 12, 12, 0,
      OPCODES.CUBE_3D, 24, 15, 0,
      OPCODES.TEXT, 4, 8, 0, 1,
    ]),
    floats: new Float32Array([
      0, 0, 0, 1,
      10, 20, 12, 1, 1, 1, 1, 0,
      0, 0, 5, 0, 0, 0, 0, 1, 0, 60, 0.1, 100,
      0, 0, 0, 1, 0.1, 0.2, 0.3, 0.3, 0.7, 1, 1, 1, 1, 1, 1,
    ]),
    strings: ["hello", "system"],
  });

  assert.equal(decoded.length, 4);
  assert.equal(decoded[1].opcode, OPCODES.CAMERA_3D);
  assert.equal(decoded[2].opcode, OPCODES.CUBE_3D);
  assert.equal(decoded[3].text, "hello");
  assert.equal(decoded[3].font, "system");
});

test("canvas fallback consumes command buffer", () => {
  const calls = [];
  const ctx = {
    fillStyle: "",
    strokeStyle: "",
    lineWidth: 0,
    font: "",
    fillRect: (...args) => calls.push(["fillRect", ...args]),
    beginPath: () => calls.push(["beginPath"]),
    arc: (...args) => calls.push(["arc", ...args]),
    fill: () => calls.push(["fill"]),
    stroke: () => calls.push(["stroke"]),
    fillText: (...args) => calls.push(["fillText", ...args]),
    createLinearGradient: () => ({ addColorStop: () => {} }),
    moveTo: () => {},
    lineTo: () => {},
  };
  const canvas = { width: 1, height: 1, getContext: () => ctx };
  const renderer = new CanvasRenderer(canvas);
  renderer.render({
    width: 32,
    height: 16,
    headers: new Uint32Array([OPCODES.CLEAR, 0, 4, 0]),
    floats: new Float32Array([0, 0, 0, 1]),
    strings: [],
  });

  assert.equal(canvas.width, 32);
  assert.equal(canvas.height, 16);
  assert.deepEqual(calls[0], ["fillRect", 0, 0, 32, 16]);
});

test("webgpu support reports false without navigator gpu", () => {
  assert.equal(WebGpuRenderer.isSupported({}), false);
  assert.equal(WebGpuRenderer.isSupported({ gpu: {} }), true);
});

test("canvas renderer wraps text at max width", () => {
  const calls = [];
  const ctx = {
    fillStyle: "",
    font: "",
    textBaseline: "",
    measureText: (text) => ({ width: text.length * 10 }),
    fillRect: () => {},
    fillText: (...args) => calls.push([...args]),
    beginPath: () => {},
    arc: () => {},
    fill: () => {},
  };
  const canvas = { width: 1, height: 1, getContext: () => ctx };
  const renderer = new CanvasRenderer(canvas);

  renderer.render({
    width: 64,
    height: 64,
    headers: new Uint32Array([OPCODES.TEXT, 0, 9, 0, 1]),
    floats: new Float32Array([5, 7, 10, 1, 1, 1, 1, 70, 0]),
    strings: ["aaa bb ccc dddd", "system"],
  });

  assert.deepEqual(calls, [
    ["aaa bb", 5, 7],
    ["ccc", 5, 19],
    ["dddd", 5, 31],
  ]);
});

test("canvas renderer preserves explicit line breaks when wrapping", () => {
  const calls = [];
  const ctx = {
    fillStyle: "",
    font: "",
    textBaseline: "",
    measureText: (text) => ({ width: text.length * 10 }),
    fillRect: () => {},
    fillText: (...args) => calls.push([...args]),
    beginPath: () => {},
    arc: () => {},
    fill: () => {},
  };
  const canvas = { width: 1, height: 1, getContext: () => ctx };
  const renderer = new CanvasRenderer(canvas);

  renderer.render({
    width: 64,
    height: 64,
    headers: new Uint32Array([OPCODES.TEXT, 0, 9, 0, 1]),
    floats: new Float32Array([0, 0, 10, 1, 1, 1, 1, 500, 0]),
    strings: ["aa bb\ncc", "system"],
  });

  assert.deepEqual(calls, [
    ["aa bb", 0, 0],
    ["cc", 0, 12],
  ]);
});

test("canvas renderer draws single-line text without max width", () => {  const calls = [];
  const ctx = {
    fillStyle: "",
    font: "",
    textBaseline: "",
    measureText: () => ({ width: 0 }),
    fillRect: () => {},
    fillText: (...args) => calls.push([...args]),
    beginPath: () => {},
    arc: () => {},
    fill: () => {},
  };
  const canvas = { width: 1, height: 1, getContext: () => ctx };
  const renderer = new CanvasRenderer(canvas);

  renderer.render({
    width: 64,
    height: 64,
    headers: new Uint32Array([OPCODES.TEXT, 0, 9, 0, 1]),
    floats: new Float32Array([4, 5, 12, 1, 1, 1, 1, 0, 0]),
    strings: ["hello", "system"],
  });

  assert.deepEqual(calls, [["hello", 4, 5]]);
});

test("decoder exposes image asset string", () => {
  const decoded = decodeCommandBuffer({
    headers: new Uint32Array([OPCODES.IMAGE, 0, 5, 0]),
    floats: new Float32Array([10, 20, 100, 50, 0.5]),
    strings: ["assets/wordmark.png"],
  });

  assert.equal(decoded.length, 1);
  assert.equal(decoded[0].opcode, OPCODES.IMAGE);
  assert.equal(decoded[0].asset, "assets/wordmark.png");
});

test("canvas renderer skips image until loaded, then draws it at the rect", async () => {
  globalThis.Image = class {
    constructor() {
      this._src = "";
    }
    set src(value) {
      this._src = value;
      queueMicrotask(() => this.onload?.());
    }
    get src() {
      return this._src;
    }
  };
  const calls = [];
  const ctx = {
    fillStyle: "",
    font: "",
    textBaseline: "",
    globalAlpha: 1,
    measureText: () => ({ width: 0 }),
    fillRect: (...args) => calls.push(["fillRect", ...args]),
    fillText: (...args) => calls.push(["fillText", ...args]),
    drawImage: (image, ...args) => calls.push(["drawImage", image, ...args, ctx.globalAlpha]),
    beginPath: () => {},
    arc: () => {},
    fill: () => {},
  };
  const canvas = { width: 1, height: 1, getContext: () => ctx };
  const renderer = new CanvasRenderer(canvas);
  const buffer = {
    width: 64,
    height: 64,
    headers: new Uint32Array([OPCODES.IMAGE, 0, 5, 0]),
    floats: new Float32Array([10, 20, 100, 50, 0.5]),
    strings: ["assets/wordmark.png"],
  };

  renderer.render(buffer);
  assert.equal(calls.filter((call) => call[0] === "drawImage").length, 0);

  await new Promise((resolve) => setTimeout(resolve, 0));
  renderer.render(buffer);

  const drawCalls = calls.filter((call) => call[0] === "drawImage");
  assert.equal(drawCalls.length, 1);
  assert.deepEqual(drawCalls[0].slice(2), [10, 20, 100, 50, 0.5]);
  assert.equal(drawCalls[0][1]._src, "assets/wordmark.png");
});

test("canvas renderer restores alpha after drawing an image", async () => {
  globalThis.Image = class {
    constructor() {
      this._src = "";
    }
    set src(value) {
      this._src = value;
      queueMicrotask(() => this.onload?.());
    }
    get src() {
      return this._src;
    }
  };
  const alphas = [];
  const ctx = {
    fillStyle: "",
    font: "",
    textBaseline: "",
    globalAlpha: 1,
    measureText: () => ({ width: 0 }),
    fillRect: () => {},
    fillText: () => {},
    drawImage: () => alphas.push(ctx.globalAlpha),
    beginPath: () => {},
    arc: () => {},
    fill: () => {},
  };
  const canvas = { width: 1, height: 1, getContext: () => ctx };
  const renderer = new CanvasRenderer(canvas);
  const buffer = {
    width: 64,
    height: 64,
    headers: new Uint32Array([OPCODES.IMAGE, 0, 5, 0]),
    floats: new Float32Array([0, 0, 10, 10, 0.25]),
    strings: ["assets/wordmark.png"],
  };

  renderer.render(buffer);
  await new Promise((resolve) => setTimeout(resolve, 0));
  renderer.render(buffer);

  assert.deepEqual(alphas, [0.25]);
  assert.equal(ctx.globalAlpha, 1);
});

test("layered renderer routes 3d commands to webgl and overlay commands to 2d", () => {
  const calls = [];
  const ctx2d = {
    fillStyle: "",
    font: "",
    textBaseline: "",
    clearRect: (...args) => calls.push(["clearRect", ...args]),
    fillRect: (...args) => calls.push(["fillRect", ...args]),
    fillText: (...args) => calls.push(["fillText", ...args]),
    beginPath: () => {},
    arc: () => {},
    fill: () => {},
  };
  const gl = fakeGl(calls);
  const canvas2d = { width: 1, height: 1, getContext: (kind) => kind === "2d" ? ctx2d : null };
  const canvas3d = { width: 1, height: 1, getContext: (kind) => kind === "webgl" ? gl : null };
  const renderer = new LayeredSceneRenderer(canvas2d, canvas3d);

  renderer.render({
    width: 64,
    height: 64,
    headers: new Uint32Array([
      OPCODES.CLEAR, 0, 4, 0,
      OPCODES.CAMERA_3D, 4, 12, 0,
      OPCODES.CUBE_3D, 16, 15, 0,
      OPCODES.TEXT, 31, 8, 0, 1,
    ]),
    floats: new Float32Array([
      0.01, 0.02, 0.03, 1,
      0, 0, 5, 0, 0, 0, 0, 1, 0, 60, 0.1, 100,
      0, 0, 0, 1, 0.1, 0.2, 0.3, 0.3, 0.7, 1, 1, 1, 1, 1, 1,
      4, 5, 12, 1, 1, 1, 1, 0,
    ]),
    strings: ["overlay", "system"],
  });

  assert.equal(calls.filter((call) => call[0] === "drawElements").length, 2);
  assert.ok(calls.some((call) => call[0] === "clearRect"));
  assert.ok(calls.some((call) => call[0] === "fillText"));
});

function fakeGl(calls) {
  let next = 1;
  return {
    VERTEX_SHADER: 1,
    FRAGMENT_SHADER: 2,
    COMPILE_STATUS: 3,
    LINK_STATUS: 4,
    ARRAY_BUFFER: 5,
    ELEMENT_ARRAY_BUFFER: 6,
    STATIC_DRAW: 7,
    FLOAT: 8,
    TRIANGLES: 9,
    LINES: 10,
    UNSIGNED_SHORT: 11,
    POINTS: 12,
    TRIANGLE_STRIP: 13,
    BLEND: 0x0be2,
    SRC_ALPHA: 0x0302,
    ONE_MINUS_SRC_ALPHA: 0x0303,
    DYNAMIC_DRAW: 0x88e8,
    TEXTURE0: 0x84c0,
    TEXTURE_2D: 0x0de1,
    COLOR_BUFFER_BIT: 0x4000,
    DEPTH_BUFFER_BIT: 0x0100,
    DEPTH_TEST: 0x0b71,
    getExtension: () => null,
    createShader: () => ({ id: next++ }),
    shaderSource: () => {},
    compileShader: () => {},
    getShaderParameter: () => true,
    getShaderInfoLog: () => "",
    createProgram: () => ({ id: next++ }),
    attachShader: () => {},
    linkProgram: () => {},
    getProgramParameter: () => true,
    getProgramInfoLog: () => "",
    getAttribLocation: () => 0,
    getUniformLocation: () => ({}),
    createBuffer: () => ({ id: next++ }),
    bindBuffer: () => {},
    bufferData: () => {},
    enable: () => {},
    viewport: (...args) => calls.push(["viewport", ...args]),
    clearColor: (...args) => calls.push(["clearColor", ...args]),
    clear: (...args) => calls.push(["clear", ...args]),
    useProgram: () => {},
    enableVertexAttribArray: () => {},
    vertexAttribPointer: () => {},
    uniformMatrix4fv: () => {},
    uniform4fv: () => {},
    uniform1f: () => {},
    uniform1i: () => {},
    blendFunc: () => {},
    lineWidth: () => {},
    drawArrays: (...args) => calls.push(["drawArrays", ...args]),
    drawElements: (...args) => calls.push(["drawElements", ...args]),
    activeTexture: () => {},
    bindTexture: () => {},
    disableVertexAttribArray: () => {},
    depthMask: () => {},
  };
}

test("shadow opcode decodes and renders as offset blurred rounded rect", () => {
  const events = [];
  const ctx = {
    fillStyle: "",
    filter: "",
    save: () => events.push(["save"]),
    restore: () => events.push(["restore"]),
    beginPath: () => {},
    roundRect: (...args) => events.push(["roundRect", ...args]),
    fill: () => events.push(["fill", ctx.filter, ctx.fillStyle]),
    fillRect: () => {},
    moveTo: () => {},
    lineTo: () => {},
    quadraticCurveTo: () => {},
    closePath: () => {},
  };
  const canvas = { width: 1, height: 1, getContext: () => ctx };
  const renderer = new CanvasRenderer(canvas);

  const decoded = decodeCommandBuffer({
    headers: new Uint32Array([OPCODES.SHADOW, 0, 13, 0]),
    floats: new Float32Array([10, 20, 100, 40, 8, 0, 0, 0, 0.1, 0, 4, 6, -4]),
    strings: [],
  });
  assert.equal(decoded[0].opcode, OPCODES.SHADOW);

  renderer.render({
    width: 64,
    height: 64,
    headers: new Uint32Array([OPCODES.SHADOW, 0, 13, 0]),
    floats: new Float32Array([10, 20, 100, 40, 8, 0, 0, 0, 0.1, 0, 4, 6, -4]),
    strings: [],
  });

  assert.equal(OPCODES.SHADOW, 24);
  assert.deepEqual(events.find((e) => e[0] === "roundRect"), ["roundRect", 10, 24, 100, 40, 8]);
  const fill = events.find((e) => e[0] === "fill");
  assert.equal(fill[1], "blur(6px)");
  assert.equal(events[events.length - 1][0], "restore");
});

test("canvas renderer strokes rounded rect when stroke floats present", () => {
  const calls = [];
  const ctx = {
    fillStyle: "",
    strokeStyle: "",
    lineWidth: 0,
    beginPath: () => {},
    roundRect: () => {},
    fill: () => calls.push(["fill"]),
    stroke: () => calls.push(["stroke", ctx.strokeStyle, ctx.lineWidth]),
    fillRect: () => {},
    moveTo: () => {},
    lineTo: () => {},
    quadraticCurveTo: () => {},
    closePath: () => {},
  };
  const canvas = { width: 1, height: 1, getContext: () => ctx };
  const renderer = new CanvasRenderer(canvas);

  renderer.render({
    width: 64,
    height: 64,
    headers: new Uint32Array([OPCODES.ROUNDED_RECT, 0, 14, 0]),
    floats: new Float32Array([
      0, 0, 100, 40, 8,
      1, 1, 1, 1,
      190 / 255, 192 / 255, 191 / 255, 1,
      2,
    ]),
    strings: [],
  });

  assert.deepEqual(calls, [["fill"], ["stroke", "rgba(190, 192, 191, 1)", 2]]);
});

test("canvas renderer honors explicit line height and letter spacing", () => {
  const calls = [];
  const ctx = {
    fillStyle: "",
    font: "",
    textBaseline: "",
    letterSpacing: "",
    measureText: (text) => ({ width: text.length * 10 }),
    fillText: (...args) => calls.push([...args, ctx.letterSpacing]),
    fillRect: () => {},
    beginPath: () => {},
    arc: () => {},
    fill: () => {},
  };
  const canvas = { width: 1, height: 1, getContext: () => ctx };
  const renderer = new CanvasRenderer(canvas);

  renderer.render({
    width: 64,
    height: 64,
    headers: new Uint32Array([OPCODES.TEXT, 0, 11, 0, 1]),
    floats: new Float32Array([5, 7, 10, 1, 1, 1, 1, 70, 0, 24, -2]),
    strings: ["aaa bb ccc dddd", "system"],
  });

  assert.deepEqual(calls, [
    ["aaa bb", 5, 7, "-2px"],
    ["ccc", 5, 31, "-2px"],
    ["dddd", 5, 55, "-2px"],
  ]);
});

test("canvas renderer applies weight, box alignment to centered text", () => {
  const calls = [];
  const ctx = {
    fillStyle: "",
    font: "",
    textBaseline: "",
    letterSpacing: "",
    measureText: (text) => ({ width: text.length * 10 }),
    fillText: (...args) => calls.push([...args, ctx.letterSpacing, ctx.font]),
    fillRect: () => {},
    beginPath: () => {},
    arc: () => {},
    fill: () => {},
  };
  const canvas = { width: 1, height: 1, getContext: () => ctx };
  const renderer = new CanvasRenderer(canvas);

  renderer.render({
    width: 64,
    height: 64,
    headers: new Uint32Array([OPCODES.TEXT, 0, 16, 0, 1]),
    floats: new Float32Array([5, 7, 10, 1, 1, 1, 1, 0, 0, 24, -2, 64, 20, 1, 1, 600]),
    strings: ["hello", "Switzer"],
  });

  assert.equal(calls.length, 1);
  const [text, x, y, spacing, font] = calls[0];
  assert.equal(text, "hello");
  // horizontal center: x + (box_w - measure)/2 = 5 + (64 - 50)/2 = 12
  assert.equal(x, 12);
  // vertical center: y + (box_h - line_height)/2 + half-leading = 7 + (20-24)/2 + 6 = 11
  assert.equal(y, 11);
  assert.equal(spacing, "-2px");
  assert.ok(font.startsWith("600 10px Switzer"), font);
});

test("canvas renderer keeps legacy text args without box floats", () => {
  const calls = [];
  const ctx = {
    fillStyle: "",
    font: "",
    textBaseline: "",
    measureText: (text) => ({ width: text.length * 10 }),
    fillText: (...args) => calls.push([...args]),
    fillRect: () => {},
    beginPath: () => {},
    arc: () => {},
    fill: () => {},
  };
  const canvas = { width: 1, height: 1, getContext: () => ctx };
  const renderer = new CanvasRenderer(canvas);

  renderer.render({
    width: 64,
    height: 64,
    headers: new Uint32Array([OPCODES.TEXT, 0, 9, 0, 1]),
    floats: new Float32Array([5, 7, 10, 1, 1, 1, 1, 0, 0]),
    strings: ["hello", "system"],
  });

  assert.deepEqual(calls, [["hello", 5, 7]]);
  assert.ok(ctx.font.startsWith("10px system"), ctx.font);
});
