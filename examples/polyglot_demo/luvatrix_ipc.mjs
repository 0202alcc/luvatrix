/**
 * Zero-dependency Node.js ESM SDK for the Luvatrix Process IPC v3 wire protocol.
 *
 * Speaks newline-delimited UTF-8 JSON (NDJSON) over stdin/stdout conforming to
 * `luvatrix_core/schemas/process_ipc_v3.schema.json`.
 */

import crypto from "node:crypto";
import process from "node:process";
import readline from "node:readline";

export const IPC_PROTOCOL_V3 = 3;
const ASSET_CHUNK_BYTES = 256 * 1024;

export class IpcRpcError extends Error {
  constructor(code, message, { status = "ERROR", capability = null, details = null } = {}) {
    super(message);
    this.name = "IpcRpcError";
    this.code = String(code);
    this.status = status === "DENIED" ? "DENIED" : "ERROR";
    this.capability = typeof capability === "string" ? capability : null;
    this.details = details && typeof details === "object" ? details : null;
  }
}

// ── Scene Node Builders ──────────────────────────────────────────────────────

function normalizeRgba(rgba, label = "rgba") {
  if (!Array.isArray(rgba) || rgba.length !== 4) {
    throw new TypeError(`${label} must be a 4-element RGBA array`);
  }
  return rgba.map((ch) => Math.max(0, Math.min(255, Math.trunc(Number(ch)))));
}

export function rectNode({ x, y, width, height, colorRgba, zIndex = 0 }) {
  return {
    type: "RectNode",
    x: Number(x),
    y: Number(y),
    width: Number(width),
    height: Number(height),
    color_rgba: normalizeRgba(colorRgba, "RectNode.colorRgba"),
    z_index: Math.trunc(Number(zIndex)),
  };
}

export function roundedRectNode({ x, y, width, height, radius, colorRgba, zIndex = 0 }) {
  return {
    type: "RoundedRectNode",
    x: Number(x),
    y: Number(y),
    width: Number(width),
    height: Number(height),
    radius: Number(radius),
    color_rgba: normalizeRgba(colorRgba, "RoundedRectNode.colorRgba"),
    z_index: Math.trunc(Number(zIndex)),
  };
}

export function circleNode({
  cx,
  cy,
  radius,
  fillRgba,
  strokeRgba = [0, 0, 0, 0],
  strokeWidth = 0,
  zIndex = 0,
}) {
  return {
    type: "CircleNode",
    cx: Number(cx),
    cy: Number(cy),
    radius: Number(radius),
    fill_rgba: normalizeRgba(fillRgba, "CircleNode.fillRgba"),
    stroke_rgba: normalizeRgba(strokeRgba, "CircleNode.strokeRgba"),
    stroke_width: Number(strokeWidth),
    z_index: Math.trunc(Number(zIndex)),
  };
}

export function textNode({
  text,
  x,
  y,
  fontFamily = "Comic Mono",
  fontSizePx = 14,
  colorRgba = [255, 255, 255, 255],
  zIndex = 0,
  maxWidthPx = null,
  rotationDeg = 0,
  cacheKey = null,
}) {
  return {
    type: "TextNode",
    text: String(text),
    x: Number(x),
    y: Number(y),
    font_family: String(fontFamily),
    font_size_px: Number(fontSizePx),
    color_rgba: normalizeRgba(colorRgba, "TextNode.colorRgba"),
    z_index: Math.trunc(Number(zIndex)),
    max_width_px: maxWidthPx === null ? null : Number(maxWidthPx),
    rotation_deg: Number(rotationDeg),
    cache_key: cacheKey === null ? null : String(cacheKey),
  };
}

export function imageNode({ imageId, x, y, width, height, zIndex = 0 }) {
  return {
    type: "ImageNode",
    image_id: String(imageId),
    x: Number(x),
    y: Number(y),
    width: Number(width),
    height: Number(height),
    z_index: Math.trunc(Number(zIndex)),
  };
}

export function svgNode({ svgMarkup, x, y, width, height, opacity = 1.0, zIndex = 0 }) {
  return {
    type: "SvgNode",
    svg_markup: String(svgMarkup),
    x: Number(x),
    y: Number(y),
    width: Number(width),
    height: Number(height),
    opacity: Number(opacity),
    z_index: Math.trunc(Number(zIndex)),
  };
}

// ── IPC v3 Client ────────────────────────────────────────────────────────────

export class LuvatrixIpcClient {
  constructor({ input = process.stdin, output = process.stdout, errorOutput = process.stderr } = {}) {
    this._input = input;
    this._output = output;
    this._errorOutput = errorOutput;

    this.appId = "";
    this.protocolVersion = "3";
    this.display = {
      logical_width: 1,
      logical_height: 1,
      matrix_width: 1,
      matrix_height: 1,
      backing_scale: 1,
      default_coordinate_frame: "screen_tl",
    };
    this.render = { supports_scene_graph: true, preferred: "scene" };
    this.nativeControls = { available: false, capabilities: [] };
    this.capabilities = new Set();
    this.mcp = { enabled: false, allow: [] };
    this.renderPermitted = true;

    this._continuousRender = true;
    this._lastReportedContinuous = true;
    this._pendingInvalidate = false;
    this._tickEndedByApp = false;
    this._rpcCounter = 0;
    this._lastMcpStateJson = null;

    this._hdiQueue = [];
    this._controlEvents = [];
    this._desktopEvents = [];

    this._hostQueue = [];
    this._hostWaiters = [];
    this._pendingRpcs = new Map();
    this._eof = false;
    this._rl = null;
  }

  hasCapability(capability) {
    return this.capabilities.has(String(capability));
  }

  pollHdiEvents(maxEvents = 256) {
    if (!Number.isInteger(maxEvents) || maxEvents <= 0) {
      throw new RangeError("maxEvents must be a positive integer");
    }
    return this._hdiQueue.splice(0, maxEvents);
  }

  pollControlEvents(maxEvents = Infinity) {
    if (maxEvents === Infinity) {
      return this._controlEvents.splice(0, this._controlEvents.length);
    }
    return this._controlEvents.splice(0, maxEvents);
  }

  pollDesktopEvents(maxEvents = Infinity) {
    if (maxEvents === Infinity) {
      return this._desktopEvents.splice(0, this._desktopEvents.length);
    }
    return this._desktopEvents.splice(0, maxEvents);
  }

  send(payload) {
    this._output.write(`${JSON.stringify(payload)}\n`);
  }

  submitScene({
    clearRgba = null,
    retained = true,
    contentOffset = [0, 0],
    presentationMode = null,
    adaptiveQualityTier = 0,
    nodes = [],
  } = {}) {
    const msg = {
      v: IPC_PROTOCOL_V3,
      type: "scene.submit",
      retained: Boolean(retained),
      content_offset: [Number(contentOffset[0]), Number(contentOffset[1])],
      adaptive_quality_tier: Math.trunc(Number(adaptiveQualityTier)),
      nodes: Array.isArray(nodes) ? nodes : [],
    };
    if (clearRgba !== null) {
      msg.clear_rgba = normalizeRgba(clearRgba, "scene.submit.clear_rgba");
    }
    if (presentationMode !== null) {
      msg.presentation_mode = String(presentationMode);
    }
    this.send(msg);
  }

  setSceneContentOffset(x, y) {
    this.send({
      v: IPC_PROTOCOL_V3,
      type: "scene.set_content_offset",
      x: Number(x),
      y: Number(y),
    });
  }

  submitMatrix(ops) {
    this.send({
      v: IPC_PROTOCOL_V3,
      type: "matrix.submit",
      ops: Array.isArray(ops) ? ops : [],
    });
  }

  uploadAsset(imageId, rgbaBuffer, width, height, { chunkSize = ASSET_CHUNK_BYTES } = {}) {
    const buf = Buffer.isBuffer(rgbaBuffer) ? rgbaBuffer : Buffer.from(rgbaBuffer);
    const w = Math.trunc(Number(width));
    const h = Math.trunc(Number(height));
    if (buf.length !== w * h * 4) {
      throw new RangeError(`asset ${imageId} byte length ${buf.length} != expected ${w * h * 4}`);
    }
    const digest = crypto.createHash("sha256").update(buf).digest("hex");
    const size = Math.max(1, Math.trunc(Number(chunkSize)));
    const totalChunks = Math.max(1, Math.ceil(buf.length / size));
    for (let idx = 0; idx < totalChunks; idx += 1) {
      const slice = buf.subarray(idx * size, (idx + 1) * size);
      this.send({
        v: IPC_PROTOCOL_V3,
        type: "asset.upload",
        image_id: String(imageId),
        width: w,
        height: h,
        format: "rgba8",
        chunk_index: idx,
        total_chunks: totalChunks,
        data_b64: slice.toString("base64"),
        sha256: digest,
      });
    }
    return digest;
  }

  upsertControl(controlId, kind, props = {}) {
    this.send({
      v: IPC_PROTOCOL_V3,
      type: "control.upsert",
      control_id: String(controlId),
      kind: String(kind),
      props: { ...props },
    });
  }

  removeControl(controlId) {
    this.send({
      v: IPC_PROTOCOL_V3,
      type: "control.remove",
      control_id: String(controlId),
    });
  }

  focusControl(controlId) {
    this.send({
      v: IPC_PROTOCOL_V3,
      type: "control.focus",
      control_id: String(controlId),
    });
  }

  blurControl(controlId) {
    this.send({
      v: IPC_PROTOCOL_V3,
      type: "control.blur",
      control_id: String(controlId),
    });
  }

  setControlValue(controlId, value) {
    this.send({
      v: IPC_PROTOCOL_V3,
      type: "control.set_value",
      control_id: String(controlId),
      value,
    });
  }

  configureWindow({ title, minSize, maxSize, cursor, dockBadge, titlebarStyle } = {}) {
    const msg = { v: IPC_PROTOCOL_V3, type: "window.configure" };
    if (title !== undefined) msg.title = String(title);
    if (minSize !== undefined) msg.min_size = [Number(minSize[0]), Number(minSize[1])];
    if (maxSize !== undefined) msg.max_size = [Number(maxSize[0]), Number(maxSize[1])];
    if (cursor !== undefined) msg.cursor = String(cursor);
    if (dockBadge !== undefined) msg.dock_badge = dockBadge === null ? null : String(dockBadge);
    if (titlebarStyle !== undefined) msg.titlebar_style = String(titlebarStyle);
    this.send(msg);
  }

  setContinuousRender(enabled) {
    this._continuousRender = Boolean(enabled);
    this.send({
      v: IPC_PROTOCOL_V3,
      type: "app.set_continuous_render",
      enabled: this._continuousRender,
    });
  }

  invalidate(reason = null) {
    this._pendingInvalidate = true;
    const msg = { v: IPC_PROTOCOL_V3, type: "app.invalidate" };
    if (reason !== null) {
      msg.reason = String(reason);
    }
    this.send(msg);
  }

  publishMcpState(state) {
    if (!state || typeof state !== "object") {
      return;
    }
    const serialized = JSON.stringify(state);
    if (serialized === this._lastMcpStateJson) {
      return;
    }
    this._lastMcpStateJson = serialized;
    this.send({
      v: IPC_PROTOCOL_V3,
      type: "app.mcp_state_update",
      state,
    });
  }

  rpcRaw(method, params = {}) {
    if (typeof method !== "string" || !method.trim()) {
      throw new TypeError("rpc method must be a non-empty string");
    }
    if (this._eof) {
      return Promise.reject(new Error(`host stream closed before rpc ${method}`));
    }
    this._rpcCounter += 1;
    const reqId = `js-${this._rpcCounter}`;
    return new Promise((resolve, reject) => {
      this._pendingRpcs.set(reqId, { resolve, reject, method });
      this.send({
        v: IPC_PROTOCOL_V3,
        type: "app.rpc_request",
        req_id: reqId,
        method,
        params: params && typeof params === "object" ? params : {},
      });
    });
  }

  async rpc(method, params = {}) {
    const response = await this.rpcRaw(method, params);
    if (response.ok === true && response.status === "OK") {
      return response.result;
    }
    const status = response.status === "DENIED" ? "DENIED" : "ERROR";
    const err = response.error && typeof response.error === "object" ? response.error : {};
    throw new IpcRpcError(
      err.code || (status === "DENIED" ? "CAPABILITY_DENIED" : "RPC_ERROR"),
      err.message || `host rpc ${method} failed with status ${status}`,
      {
        status,
        capability: err.capability ?? null,
        details: err.details ?? null,
      },
    );
  }

  _enqueueHostMessage(msg) {
    if (this._hostWaiters.length > 0) {
      const waiter = this._hostWaiters.shift();
      waiter(msg);
      return;
    }
    this._hostQueue.push(msg);
  }

  _nextHostMessage() {
    if (this._hostQueue.length > 0) {
      return Promise.resolve(this._hostQueue.shift());
    }
    if (this._eof) {
      return Promise.resolve(null);
    }
    return new Promise((resolve) => {
      this._hostWaiters.push(resolve);
    });
  }

  _startReader() {
    this._rl = readline.createInterface({
      input: this._input,
      crlfDelay: Infinity,
    });
    this._rl.on("line", (rawLine) => {
      const trimmed = rawLine.trim();
      if (!trimmed) {
        return;
      }
      let msg;
      try {
        msg = JSON.parse(trimmed);
      } catch (err) {
        this._errorOutput.write(`[luvatrix_ipc] invalid JSON from host: ${err.message}\n`);
        return;
      }
      if (msg && msg.type === "host.rpc_response") {
        const pending = this._pendingRpcs.get(msg.req_id);
        if (pending) {
          this._pendingRpcs.delete(msg.req_id);
          pending.resolve(msg);
          return;
        }
      }
      if (msg && msg.type === "host.stop") {
        for (const [reqId, pending] of this._pendingRpcs.entries()) {
          this._pendingRpcs.delete(reqId);
          pending.reject(new Error(`received host.stop while awaiting rpc ${pending.method}`));
        }
      }
      this._enqueueHostMessage(msg);
    });
    this._rl.on("close", () => {
      this._eof = true;
      for (const [reqId, pending] of this._pendingRpcs.entries()) {
        this._pendingRpcs.delete(reqId);
        pending.reject(new Error(`stdin closed while awaiting rpc ${pending.method}`));
      }
      while (this._hostWaiters.length > 0) {
        const waiter = this._hostWaiters.shift();
        waiter(null);
      }
    });
  }

  _applyHostHello(hello) {
    this.appId = String(hello.app_id ?? "");
    this.protocolVersion = String(hello.protocol_version ?? "3");
    if (hello.display && typeof hello.display === "object") {
      this.display = { ...this.display, ...hello.display };
    } else if (hello.matrix && typeof hello.matrix === "object") {
      this.display = {
        ...this.display,
        logical_width: Number(hello.matrix.width ?? 1),
        logical_height: Number(hello.matrix.height ?? 1),
        matrix_width: Number(hello.matrix.width ?? 1),
        matrix_height: Number(hello.matrix.height ?? 1),
      };
    }
    if (hello.render && typeof hello.render === "object") {
      this.render = { ...this.render, ...hello.render };
    }
    if (hello.native_controls && typeof hello.native_controls === "object") {
      this.nativeControls = {
        available: Boolean(hello.native_controls.available),
        capabilities: Array.isArray(hello.native_controls.capabilities)
          ? [...hello.native_controls.capabilities]
          : [],
      };
    }
    this.capabilities = new Set(Array.isArray(hello.capabilities) ? hello.capabilities.map(String) : []);
    if (hello.mcp && typeof hello.mcp === "object") {
      this.mcp = {
        enabled: Boolean(hello.mcp.enabled),
        allow: Array.isArray(hello.mcp.allow) ? [...hello.mcp.allow] : [],
      };
    }
  }

  _applyHostTick(tick) {
    this.renderPermitted = tick.render_permitted !== undefined ? Boolean(tick.render_permitted) : true;
    if (tick.display && typeof tick.display === "object") {
      this.display = { ...this.display, ...tick.display };
    }
    if (Array.isArray(tick.hdi_events)) {
      this._hdiQueue.push(...tick.hdi_events);
    }
    if (Array.isArray(tick.control_events)) {
      this._controlEvents.push(...tick.control_events);
    }
    if (Array.isArray(tick.desktop_events)) {
      this._desktopEvents.push(...tick.desktop_events);
    }
    return Math.max(0, Number(tick.dt ?? 0));
  }

  _syncAppMcpState(app) {
    if (typeof app.mcpState === "function") {
      const state = app.mcpState(this);
      if (state && typeof state === "object") {
        this.publishMcpState(state);
      }
    }
  }

  async run(app) {
    this._startReader();
    let initialized = false;
    let stopped = false;

    const runStopOnce = async () => {
      if (initialized && !stopped) {
        stopped = true;
        if (typeof app.stop === "function") {
          await app.stop(this);
        }
      }
    };

    try {
      const hello = await this._nextHostMessage();
      if (hello === null) {
        return 0;
      }
      if (hello.type !== "host.hello") {
        throw new Error(`expected host.hello, got ${JSON.stringify(hello)}`);
      }
      this._applyHostHello(hello);

      if (typeof app.init === "function") {
        await app.init(this);
      }
      initialized = true;

      this._lastReportedContinuous = this._continuousRender;
      const readyMsg = {
        v: IPC_PROTOCOL_V3,
        type: "app.ready",
        protocol_version: "3",
        continuous_render: this._continuousRender,
      };
      if (typeof app.mcpTools === "function") {
        const tools = app.mcpTools(this);
        if (Array.isArray(tools) && tools.length > 0) {
          readyMsg.mcp_tools = tools;
        }
      }
      this.send(readyMsg);

      while (true) {
        const msg = await this._nextHostMessage();
        if (msg === null) {
          await runStopOnce();
          return 0;
        }

        if (msg.type === "host.tick") {
          const dt = this._applyHostTick(msg);
          this._tickEndedByApp = false;
          if (typeof app.loop === "function") {
            await app.loop(this, dt, msg);
          }
          this._syncAppMcpState(app);
          if (!this._tickEndedByApp) {
            const tickDone = { v: IPC_PROTOCOL_V3, type: "app.tick_done" };
            if (this._continuousRender !== this._lastReportedContinuous) {
              tickDone.continuous_render = this._continuousRender;
              this._lastReportedContinuous = this._continuousRender;
            }
            if (this._pendingInvalidate) {
              tickDone.invalidate = true;
              this._pendingInvalidate = false;
            }
            this.send(tickDone);
          }
          continue;
        }

        if (msg.type === "host.mcp_call") {
          const reqId = msg.req_id;
          const toolName = String(msg.name);
          const args = msg.arguments && typeof msg.arguments === "object" ? msg.arguments : {};
          if (typeof app.mcpCall !== "function") {
            this.send({
              v: IPC_PROTOCOL_V3,
              type: "app.mcp_result",
              req_id: reqId,
              ok: false,
              error: {
                code: "MCP_TOOL_NOT_FOUND",
                message: `app does not implement mcpCall for tool '${toolName}'`,
              },
            });
            continue;
          }
          try {
            const result = await app.mcpCall(toolName, args, this);
            this._syncAppMcpState(app);
            this.send({
              v: IPC_PROTOCOL_V3,
              type: "app.mcp_result",
              req_id: reqId,
              ok: true,
              result,
            });
          } catch (err) {
            this.send({
              v: IPC_PROTOCOL_V3,
              type: "app.mcp_result",
              req_id: reqId,
              ok: false,
              error: {
                code: err && err.code ? String(err.code) : err?.name || "MCP_TOOL_ERROR",
                message: err && err.message ? String(err.message) : String(err),
              },
            });
          }
          continue;
        }

        if (msg.type === "host.stop") {
          await runStopOnce();
          this.send({ v: IPC_PROTOCOL_V3, type: "app.stop_ok" });
          return 0;
        }

        throw new Error(`unexpected host message type: ${String(msg.type)}`);
      }
    } finally {
      await runStopOnce();
      if (this._rl) {
        this._rl.close();
      }
    }
  }
}

export async function runLuvatrixApp(app, options = {}) {
  const client = new LuvatrixIpcClient(options);
  return client.run(app);
}
