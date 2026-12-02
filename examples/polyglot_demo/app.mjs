/**
 * Reference non-Python (Node.js ESM) Luvatrix process-lane app speaking IPC v3.
 *
 * Demonstrates:
 *  - `host.hello` -> `app.ready` handshake with custom `mcp_tools`
 *  - Retained `scene.submit` frames (RectNode, RoundedRectNode, TextNode) + `scene.set_content_offset`
 *  - Native control registration (`control.upsert`)
 *  - Pointer/keyboard HDI event handling mutating state and redrawing
 *  - Host RPC round-trip (`storage.get` OK + `secrets.get` CAPABILITY_DENIED handled cleanly)
 *  - Custom app MCP tools (`host.mcp_call` -> `app.mcp_result`)
 *  - Clean shutdown on `host.stop` and stdin EOF
 */

import process from "node:process";

import {
  IpcRpcError,
  rectNode,
  roundedRectNode,
  runLuvatrixApp,
  textNode,
} from "./luvatrix_ipc.mjs";

const CLEAR_RGBA = [18, 22, 32, 255];
const IDLE_RECT_RGBA = [40, 180, 255, 255];
const ACTIVE_RECT_RGBA = [255, 140, 40, 255];
const BADGE_RGBA = [70, 210, 140, 255];
const TEXT_RGBA = [240, 244, 248, 255];

export class PolyglotDemoApp {
  constructor() {
    this.ticks = 0;
    this.clicks = 0;
    this.keys = 0;
    this.scrollOffset = [0.0, 0.0];
    this.rpcOk = null;
    this.rpcDenied = null;
    this.controlId = "status-input";
    this._bootstrapped = false;
  }

  async init(_ctx) {
    this.ticks = 0;
    this.clicks = 0;
    this.keys = 0;
    this.scrollOffset = [0.0, 0.0];
    this.rpcOk = null;
    this.rpcDenied = null;
    this._bootstrapped = false;
  }

  async loop(ctx, _dt) {
    this.ticks += 1;

    if (!this._bootstrapped) {
      this._bootstrapped = true;
      ctx.upsertControl(this.controlId, "text_field", {
        x: 4.0,
        y: 4.0,
        width: 48.0,
        height: 14.0,
        placeholder: "Polyglot",
        value: "ready",
      });

      try {
        this.rpcOk = await ctx.rpc("storage.get", { key: "greeting" });
      } catch (err) {
        this.rpcOk =
          err instanceof IpcRpcError
            ? {
                ok: false,
                status: err.status,
                code: err.code,
                capability: err.capability,
              }
            : { ok: false, status: "ERROR", code: "RPC_ERROR", capability: null };
      }

      try {
        await ctx.rpc("secrets.get", { key: "restricted_token" });
      } catch (err) {
        this.rpcDenied =
          err instanceof IpcRpcError
            ? {
                ok: false,
                status: err.status,
                code: err.code,
                capability: err.capability,
              }
            : { ok: false, status: "ERROR", code: "RPC_ERROR", capability: null };
      }
    }

    for (const ev of ctx.pollHdiEvents(32)) {
      if (ev.status !== "OK") {
        continue;
      }
      if (ev.device === "mouse" && ev.event_type === "click") {
        this.clicks += 1;
      } else if (
        ev.device === "keyboard" &&
        (ev.event_type === "key_down" || (ev.event_type === "press" && ev.payload?.phase === "down"))
      ) {
        this.keys += 1;
      }
    }

    if (ctx.renderPermitted && ctx.hasCapability("window.write")) {
      const rectColor = this.clicks > 0 || this.keys > 0 ? ACTIVE_RECT_RGBA : IDLE_RECT_RGBA;
      if (ctx.render.supports_scene_graph) {
        ctx.submitScene({
          clearRgba: CLEAR_RGBA,
          retained: true,
          contentOffset: this.scrollOffset,
          nodes: [
            rectNode({ x: 10, y: 10, width: 24, height: 24, colorRgba: rectColor, zIndex: 1 }),
            roundedRectNode({
              x: 40,
              y: 10,
              width: 24,
              height: 24,
              radius: 4,
              colorRgba: BADGE_RGBA,
              zIndex: 2,
            }),
            textNode({
              text: `clicks=${this.clicks} keys=${this.keys}`,
              x: 10,
              y: 40,
              fontSizePx: 10,
              colorRgba: TEXT_RGBA,
              zIndex: 3,
            }),
          ],
        });
      } else {
        ctx.submitMatrix([{ op: "solid_fill", rgba: CLEAR_RGBA }]);
      }
    }
  }

  mcpTools() {
    return [
      {
        name: "conformance_status",
        description: "Return current conformance state.",
        inputSchema: { type: "object", properties: {} },
      },
      {
        name: "conformance_ping",
        description: "Echo a message back from the app.",
        inputSchema: {
          type: "object",
          properties: { message: { type: "string" } },
        },
      },
      {
        name: "conformance_scroll",
        description: "Update retained scene content offset.",
        inputSchema: {
          type: "object",
          properties: {
            x: { type: "number" },
            y: { type: "number" },
          },
        },
      },
      {
        name: "conformance_fail",
        description: "Raise an intentional error for MCP error propagation testing.",
        inputSchema: { type: "object", properties: {} },
      },
    ];
  }

  async mcpCall(name, args, ctx) {
    if (name === "conformance_status") {
      return {
        language: "javascript",
        ticks: this.ticks,
        clicks: this.clicks,
        keys: this.keys,
        scroll_offset: [...this.scrollOffset],
        rpc_ok: this.rpcOk,
        rpc_denied: this.rpcDenied,
        control_id: this.controlId,
      };
    }
    if (name === "conformance_ping") {
      return {
        pong: String(args.message ?? ""),
        language: "javascript",
        ticks: this.ticks,
        clicks: this.clicks,
        keys: this.keys,
      };
    }
    if (name === "conformance_scroll") {
      const x = Number(args.x ?? 0);
      const y = Number(args.y ?? 0);
      this.scrollOffset = [x, y];
      if (ctx.render.supports_scene_graph) {
        ctx.setSceneContentOffset(x, y);
      }
      return { scroll_offset: [...this.scrollOffset] };
    }
    if (name === "conformance_fail") {
      const err = new Error("intentional conformance tool failure");
      err.code = "CONFORMANCE_TEST_ERROR";
      throw err;
    }
    const err = new Error(`unknown tool: ${name}`);
    err.code = "MCP_TOOL_NOT_FOUND";
    throw err;
  }

  mcpState() {
    return {
      language: "javascript",
      ticks: this.ticks,
      clicks: this.clicks,
      keys: this.keys,
      scroll_offset: [...this.scrollOffset],
      rpc_ok: this.rpcOk,
      rpc_denied: this.rpcDenied,
    };
  }

  async stop(_ctx) {
    // No persistent resources to close; clean exit.
  }
}

runLuvatrixApp(new PolyglotDemoApp()).catch((err) => {
  process.stderr.write(`[polyglot_demo] fatal: ${err?.stack || err}\n`);
  process.exitCode = 1;
});
