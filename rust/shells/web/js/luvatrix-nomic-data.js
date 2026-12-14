// The Phase 1 data bridge (PLT-4026) for the Rust/wasm one-app: drives the
// same-origin Nomic Platform APIs with fetch + EventSource ONLY — the
// sync-request lane stays banned — and feeds the `AppInteractions` wasm state:
//
// - the greeting: GET /api/docs-session (the display name + the browser's
//   local hour);
// - the Past-sessions list: GET /api/v0/agents (list_agents) with
//   per-status dots;
// - the live session list-watch: EventSource /api/sessions/watch/list
//   (status + title frames patch rows live; heartbeats keep the stream).
//
// All same-origin, so the browser's `wos-session` cookie rides every
// request. Everything that owns state and paint lives in Rust; this module
// only bridges browser events, and it fails soft — a failed fetch leaves
// the painted art in place.

const STATE_KEY = "__luvatrixAppUIState";
const STATS_KEY = "__luvatrixNomicData";

function stats() {
  if (!globalThis[STATS_KEY]) {
    globalThis[STATS_KEY] = { frames: 0, lastFrameMs: 0, errors: 0 };
  }
  return globalThis[STATS_KEY];
}

function publish(interactions) {
  globalThis[STATE_KEY] = JSON.parse(interactions.ui_state_json());
}

async function fetchGreeting(interactions, presentComposed) {
  try {
    const response = await fetch("/api/docs-session", { credentials: "same-origin" });
    if (!response.ok) {
      stats().errors += 1;
      return;
    }
    const docs = await response.json();
    const name = String(docs?.name || docs?.email || "").trim();
    const hour = new Date().getHours();
    if (interactions.set_greeting(name, hour)) {
      await presentComposed();
    } else {
      publish(interactions);
    }
  } catch {
    stats().errors += 1;
  }
}

async function fetchAgentList(interactions, presentComposed) {
  try {
    const response = await fetch("/api/v0/agents?limit=50", {
      credentials: "same-origin",
    });
    if (!response.ok) {
      stats().errors += 1;
      return;
    }
    const envelope = await response.text();
    const adopted = interactions.apply_agent_list(envelope, Date.now());
    if (adopted > 0) {
      await presentComposed();
    } else {
      publish(interactions);
    }
  } catch {
    stats().errors += 1;
  }
}

function openListWatch(interactions, presentComposed) {
  try {
    const source = new EventSource("/api/sessions/watch/list?kind=user");
    for (const eventName of ["list.status", "list.title", "heartbeat"]) {
      source.addEventListener(eventName, (event) => {
        const data = stats();
        data.frames += 1;
        data.lastFrameMs = Date.now();
        if (eventName === "heartbeat") {
          return;
        }
        const changed = interactions.apply_list_frame(eventName, event.data, Date.now());
        if (changed > 0) {
          presentComposed();
        } else {
          publish(interactions);
        }
      });
    }
    source.onerror = () => {
      stats().errors += 1; // EventSource reconnects on its own.
    };
  } catch {
    stats().errors += 1;
  }
}

export async function attachNomicData({ interactions, presentComposed }) {
  publish(interactions);
  await fetchGreeting(interactions, presentComposed);
  await fetchAgentList(interactions, presentComposed);
  openListWatch(interactions, presentComposed);
  return { stats: () => stats() };
}
