// The Phase 1 data bridge (PLT-4026) for the Rust/wasm one-app: drives the
// same-origin Nomic Platform APIs with fetch + EventSource ONLY — the
// sync-request lane stays banned — and feeds the `AppInteractions` wasm state:
//
// - the greeting: GET /api/docs-session (the display name woven into the
//   compiled welcome copy by the wasm state layer);
// - the Past-sessions list: GET /api/v0/agents (list_agents) with
//   per-status dots;
// - the live session list-watch: EventSource /api/sessions/watch/list
//   (status + title frames patch rows live; heartbeats keep the stream).
//
// All same-origin, so the browser's `wos-session` cookie rides every
// request. Everything that owns state and paint lives in Rust; this module
// only bridges browser events, and it fails soft — a failed fetch leaves
// the painted art in place.

// Round 7 (PLT-4026, Alec's 7:40a re-scope): the server-action invoker is
// DRIVE-NEXT served code (public/nomic-server-actions.js) — a static
// same-origin module providing globalThis.__nomicServerActions. The wasm
// side stays a THIN caller: one optional import, optional-chain calls,
// soft degradation while the module is not served (the rename commits
// locally and skips the server call until the invoker ships).
async function loadServerActions() {
  if (globalThis.__nomicServerActions) return globalThis.__nomicServerActions;
  try {
    await import("/nomic-server-actions.js");
  } catch {
    return null; // Not served (older drive-next): features degrade soft.
  }
  return globalThis.__nomicServerActions ?? null;
}

const STATE_KEY = "__luvatrixAppUIState";
const STATS_KEY = "__luvatrixNomicData";

// Stability: a 401 on the primary APIs means the wos-session expired —
// bounce through the product's /login round trip (the drive-next route
// honors a same-site returnTo), which walks the middleware through AuthKit
// and lands back on the app signed in. No credential handling in app code.
function reAuth() {
  stats().reAuths = (stats().reAuths ?? 0) + 1;
  const path = `${globalThis.location.pathname}${globalThis.location.search}`;
  globalThis.location.href = `/login?returnTo=${encodeURIComponent(path)}`;
}

// Round 19: the sticky composer model — React's model-preference-storage
// keys and store semantics, keyed by the viewer's userId (harvested from
// the chat-history rows the invoker already serves). "auto" stores under
// the main key only; a concrete model also updates the concrete key.
function modelPreferenceKey(userId) {
  return `drive-next:assistant:model-preference:${userId}`;
}
function concreteModelPreferenceKey(userId) {
  return `drive-next:assistant:concrete-model-preference:${userId}`;
}
function storeModelPreference(userId, model) {
  if (typeof window === "undefined" || !userId || !model) return;
  try {
    window.localStorage.setItem(modelPreferenceKey(userId), model);
    if (model !== "auto") {
      window.localStorage.setItem(concreteModelPreferenceKey(userId), model);
    }
  } catch {
    stats().errors += 1;
  }
}
function readStoredModelPreference(userId) {
  if (typeof window === "undefined" || !userId) return null;
  try {
    return window.localStorage.getItem(modelPreferenceKey(userId));
  } catch {
    return null;
  }
}

function stats() {
  if (!globalThis[STATS_KEY]) {
    globalThis[STATS_KEY] = { frames: 0, lastFrameMs: 0, errors: 0 };
  }
  return globalThis[STATS_KEY];
}

function publish(interactions) {
  globalThis[STATE_KEY] = JSON.parse(interactions.ui_state_json());
}

// The interactions glue's presentComposed repaints but does not republish,
// so every present the bridge drives must publish after it — the state on
// STATE_KEY is what harnesses (and this bridge's core-use loop) observe.
function makePresentComposed(interactions, presentComposed) {
  return async () => {
    await presentComposed();
    publish(interactions);
  };
}

async function fetchGreeting(interactions, presentComposed) {
  try {
    const response = await fetch("/api/docs-session", { credentials: "same-origin" });
    if (response.status === 401) {
      reAuth();
      return;
    }
    if (!response.ok) {
      stats().errors += 1;
      return;
    }
    const docs = await response.json();
    const name = String(docs?.name || docs?.email || "").trim();
    if (interactions.set_greeting(name)) {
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
    if (response.status === 401) {
      reAuth();
      return;
    }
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
    // Stability: the wire only streams deltas — the client seeds the list.
    // Every (re)connect reseeds (the watch may have missed frames while
    // down), and errors trigger an immediate recovery poll so a dead
    // stream never leaves the sidebar stale beyond one poll.
    source.onopen = () => {
      stats().listWatchOpens = (stats().listWatchOpens ?? 0) + 1;
      void fetchAgentList(interactions, presentComposed);
    };
    source.onerror = () => {
      stats().errors += 1; // EventSource reconnects on its own.
    };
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
  } catch {
    stats().errors += 1;
  }
}

// ── Round 5 (core use): the v0 chat loop ─────────────────────────────────────
//
// The wasm layer owns the state machine; this module owns the I/O the
// frames demand. It OBSERVES the published ui_state (the interactions glue
// republishes after every dispatch) and reacts:
//
// - a submit ("submit:<text>") → launch (first turn) or followup (after);
// - an empty submit while the session is live ("submit-blocked-empty") →
//   stop_agent (the React app's send-becomes-stop affordance);
// - the hamburger menu's "Log out" → POST /api/docs-session/sign-out;
// - the plus menu's "Upload file" → a hidden file input; the image rides
//   the next prompt as an inline base64 image (max 4, the v0 contract);
// - a Past-sessions row selection → open the session: get_conversation
//   paints the transcript, and the per-session watch (WebSocket, SSE
//   fallback) streams the frames into the wasm layer.

function readState() {
  return globalThis[STATE_KEY] ?? null;
}

function watchUrl(sessionId) {
  const proto = globalThis.location.protocol === "https:" ? "wss:" : "ws:";
  const params = new URLSearchParams({
    sessionId,
    selectedLeafId: sessionId,
    includeSubagents: "true",
  });
  return `${proto}//${globalThis.location.host}/api/sessions/watch/ws?${params}`;
}

function sseUrl(sessionId) {
  return `/api/sessions/watch?sessionId=${encodeURIComponent(sessionId)}`;
}

// Stability: resync the active session's thread from the authoritative
// conversation endpoint (used when a watch stream (re)connects — the
// stream may have missed frames while down).
async function resyncConversation(sessionId, interactions, presentComposed) {
  try {
    const state = readState();
    if (state?.activeSession !== sessionId) return;
    const response = await fetch(
      `/api/v0/agents/${encodeURIComponent(sessionId)}/conversation`,
      { credentials: "same-origin" },
    );
    if (response.status === 401) {
      reAuth();
      return;
    }
    if (!response.ok) return;
    const painted = interactions.apply_conversation(await response.text());
    if (painted > 0) {
      await presentComposed();
    }
  } catch {
    stats().errors += 1;
  }
}

class SessionWatch {
  constructor(sessionId, interactions, presentComposed, onFallback) {
    this.sessionId = sessionId;
    this.interactions = interactions;
    this.presentComposed = presentComposed;
    this.onFallback = onFallback;
    this.closed = false;
    this.usingSse = false;
    this.openWebSocket();
  }

  openWebSocket() {
    let ws;
    try {
      ws = new WebSocket(watchUrl(this.sessionId));
    } catch {
      this.openSse();
      return;
    }
    this.ws = ws;
    ws.onmessage = (event) => this.ingest(event.data);
    ws.onerror = () => {};
    ws.onclose = () => {
      if (this.closed) return;
      this.openSse();
    };
  }

  openSse() {
    if (this.usingSse) return;
    this.usingSse = true;
    const source = new EventSource(sseUrl(this.sessionId));
    // Stability: on (re)connect, resync the thread from the authoritative
    // conversation (the stream may have missed frames while down).
    source.onopen = () => {
      stats().sessionWatchOpens = (stats().sessionWatchOpens ?? 0) + 1;
      void resyncConversation(this.sessionId, this.interactions, this.presentComposed);
    };
    this.es = source;
    for (const name of [
      "session.snapshot",
      "session.message",
      "session.live",
      "session.status",
      "session.title",
    ]) {
      source.addEventListener(name, (event) => this.ingest(event.data, name));
    }
    source.onerror = () => {
      // EventSource reconnects on its own; count and move on.
      stats().errors += 1;
    };
  }

  ingest(raw, fallbackName) {
    stats().frames += 1;
    stats().lastFrameMs = Date.now();
    let parsed;
    try {
      parsed = JSON.parse(raw);
    } catch {
      return;
    }
    const event = parsed.event || fallbackName;
    if (parsed.event === "heartbeat" || parsed.event === undefined) return;
    try {
      const changed = this.interactions.apply_watch_frame(
        event,
        JSON.stringify(parsed.data ?? {}),
      );
      if (changed > 0) {
        this.presentComposed();
      } else {
        publish(this.interactions);
      }
    } catch (error) {
      console.warn(`watch frame ${event} failed: ${error}`);
      stats().errors += 1;
    }
  }

  close() {
    this.closed = true;
    if (this.ws) this.ws.close();
    if (this.es) this.es.close();
  }
}

function base64Image(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const dataUrl = String(reader.result);
      const comma = dataUrl.indexOf(",");
      resolve({ media_type: file.type, data: dataUrl.slice(comma + 1) });
    };
    reader.onerror = () => reject(new Error("image read failed"));
    reader.readAsDataURL(file);
  });
}

// Round 19: restore the sticky model preference once both the served
// picker options and the viewer's userId are known; isPickable's gate is
// Rust's (set_selected_model rejects unpickable values).
function restoreStickyModel(userId, interactions, presentComposed) {
  if (!userId) return;
  const stored = readStoredModelPreference(userId);
  if (!stored) return;
  if (interactions.set_selected_model(stored)) {
    void presentComposed();
  }
}

// Round 8: refresh the interactive chats in the list (merge by id — the
// v0 refetch preserves them, this brings new/updated ones in).
async function refreshInteractive(interactions, presentComposed) {
  const actions = await loadServerActions();
  if (!actions) return;
  try {
      const history = await actions.invoke("getChatHistoryAction", {});
    const merged = interactions.merge_chat_history(JSON.stringify(history ?? {}));
    // Round 19: the viewer's userId rides the history rows — the sticky
    // preference keys use it, matching React's storage.
    const historyUser =
      history?.chatHistory?.find((item) => item?.userId)?.userId ?? null;
    if (historyUser && historyUser !== seen.userId) {
      seen.userId = historyUser;
      restoreStickyModel(historyUser, interactions, presentComposed);
    }
    if (merged > 0) {
      await presentComposed();
    } else {
      publish(interactions);
    }
  } catch {
    stats().errors += 1;
  }
}

// Round 8: the attach-time flag loads — the pinned section, the model
// picker rows, and the interactive chat history. Every one degrades
// soft while the invoker is not served.
async function wireFlags(interactions, presentComposed) {
  const actions = await loadServerActions();
  if (!actions) {
    stats().flagsSkipped = (stats().flagsSkipped ?? 0) + 1;
    return;
  }
  try {
    const pins = await actions.listPins();
    if (interactions.apply_pins(JSON.stringify(pins ?? [])) > 0) {
      await presentComposed();
    }
  } catch {
    stats().errors += 1;
  }
  try {
    const options = await actions.getPickerOptions();
    if (interactions.set_model_options(JSON.stringify(options))) {
      await presentComposed();
    }
  } catch {
    // No picker options this deploy — the compiled demo rows stay.
    stats().errors += 1;
  }
  // Round 12: the Add-to-project card's rows — getWritableProjects
  // (React loads them through its project-list provider; the card opens
  // later from the row menu, so no re-present rides this).
  try {
    const projects = await actions.invoke("getWritableProjects", {});
    interactions.apply_writable_projects(JSON.stringify(projects ?? []));
  } catch {
    stats().errors += 1;
  }
  // Round 14: the instance capabilities — the share dialog's ORG copy
  // reads selfServeMode (React's InstanceCapabilitiesProvider, extracted
  // from the served flight stream by the invoker helper).
  try {
    const capabilities = await actions.getInstanceCapabilities();
    if (capabilities && interactions.set_self_serve_mode(capabilities.selfServeMode === true)) {
      await presentComposed();
    }
  } catch {
    stats().errors += 1;
  }
  await refreshInteractive(interactions, presentComposed);
}

// Round 8: refresh the pinned section (after a pin/unpin).
async function refreshPins(actions, interactions, presentComposed) {
  try {
    const pins = await actions.listPins();
    interactions.apply_pins(JSON.stringify(pins ?? []));
    await presentComposed();
  } catch {
    stats().errors += 1;
  }
}

// Round 13: the confirmed delete — React's deleteAssistantSession server
// action first (matching React exactly), the v0 DELETE kept as the
// fail-soft fallback (the same transport every round used, and the only
// one when the invoker is unserved). Either way the authoritative
// refetch repaints; a failed delete keeps the row.
function deleteSession(sessionId, interactions, presentComposed) {
  (async () => {
    const actions = await loadServerActions();
    if (actions) {
      try {
        await actions.invoke("deleteAssistantSession", { sessionId });
        stats().deletesOk = (stats().deletesOk ?? 0) + 1;
        await refreshInteractive(interactions, presentComposed);
        void fetchAgentList(interactions, presentComposed);
        return;
      } catch {
        stats().errors += 1;
      }
    }
    fetch(`/api/v0/agents/${encodeURIComponent(sessionId)}`, {
      method: "DELETE",
      credentials: "same-origin",
    })
      .then((response) => {
        if (response.status === 401) {
          reAuth();
          return;
        }
        if (response.ok) {
          stats().deletesOk = (stats().deletesOk ?? 0) + 1;
          void fetchAgentList(interactions, presentComposed);
        } else {
          stats().errors += 1;
        }
      })
      .catch(() => {
        stats().errors += 1;
      });
  })();
}

function wireCoreUse(interactions, presentComposed) {
  const seen = {
    submit: null,
    blocked: null,
    menu: null,
    row: null,
    rowDelete: null,
    rename: null,
    share: null,
    searchSelect: null,
    searchQuery: null,
    searchQueryAt: 0,
    searchFiredQuery: null,
    searchInFlight: false,
    searchRequestId: 0,
    moveSelect: null,
    deleteConfirm: null,
    deleteMove: null,
    shareCopy: null,
    shareFile: null,
    userId: null,
    model: null,
  };
  const pending = { followup: null, images: [] };
  let sessionWatch = null;

  const openSession = async (sessionId) => {
    try {
      const response = await fetch(
        `/api/v0/agents/${encodeURIComponent(sessionId)}/conversation`,
        { credentials: "same-origin" },
      );
      if (!response.ok) {
        stats().errors += 1;
        return;
      }
      const painted = interactions.apply_conversation(await response.text());
      if (painted > 0) {
        await presentComposed();
      }
      if (sessionWatch) sessionWatch.close();
      sessionWatch = new SessionWatch(
        sessionId,
        interactions,
        presentComposed,
      );
    } catch (error) {
      console.warn(`open session failed: ${error}`);
      stats().errors += 1;
    }
  };

  const sendPrompt = async (text) => {
    const state = readState();
    const active = state?.activeSession ?? null;
    const kind = state?.activeSessionKind ?? null;
    const images = pending.images.splice(0, pending.images.length);
    const prompt = { text };
    if (images.length > 0) prompt.images = images;
    const live =
      state?.sessionStatus === "waiting" ||
      state?.sessionStatus === "running" ||
      state?.sessionStatus === "awaiting_tool";
    if (active && live) {
      // v0 followup only accepts terminal agents; hold the prompt until
      // the running turn ends (the status frame triggers the flush). The
      // interactive queue accepts mid-turn submits by design, but holding
      // keeps one code path and one visible rhythm.
      pending.followup = { sessionId: active, kind, prompt };
      return;
    }
    try {
      if (active) {
        if (kind === "interactive") {
          // Round 8: the React app's web chats submit through the durable
          // assistant queue — the same route the React composer uses.
          const response = await fetch(
            `/api/assistant/${encodeURIComponent(active)}/submit`,
            {
              method: "POST",
              credentials: "same-origin",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                clientRequestId: crypto.randomUUID(),
                prompt: { text },
              }),
            },
          );
          if (!response.ok) stats().errors += 1;
        } else {
          const response = await fetch(
            `/api/v0/agents/${encodeURIComponent(active)}/followup`,
            {
              method: "POST",
              credentials: "same-origin",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ prompt }),
            },
          );
          if (!response.ok) stats().errors += 1;
        }
        // The watch stream (still open on the terminal session) drives
        // the reply; a fresh snapshot arrives on the next open.
      } else {
        // Round 8: new sessions are INTERACTIVE (the React app's chats)
        // through the drive-next invoker; the v0 background launch stays
        // the fallback while the invoker is not served.
        const actions = await loadServerActions();
        if (actions) {
          const settings = [];
          const selected = readState()?.selectedModel;
          if (selected && selected !== "auto") {
            settings.push({ type: "settings.set", key: "model", value: selected });
          }
          const result = await actions.createAssistantSession({
            query: text,
            settingsMessages: settings.length > 0 ? settings : undefined,
          });
          if (!result?.success || !result?.assistantSessionId) {
            stats().errors += 1;
            return;
          }
          const id = result.assistantSessionId;
          interactions.bind_session(id);
          await presentComposed();
          if (sessionWatch) sessionWatch.close();
          sessionWatch = new SessionWatch(id, interactions, presentComposed);
          void refreshInteractive(interactions, presentComposed);
          return;
        }
        const launch = { prompt };
        const selected = readState()?.selectedModel;
        if (selected && selected !== "auto") launch.model = selected;
        const response = await fetch("/api/v0/agents", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(launch),
        });
        if (!response.ok) {
          stats().errors += 1;
          return;
        }
        const envelope = await response.json();
        const id = envelope?.data?.id;
        if (!id) return;
        interactions.bind_session(id);
        await presentComposed();
        if (sessionWatch) sessionWatch.close();
        sessionWatch = new SessionWatch(id, interactions, presentComposed);
        await fetchAgentList(interactions, presentComposed);
      }
    } catch (error) {
      console.warn(`send failed: ${error}`);
      stats().errors += 1;
    }
  };

  const flushPendingFollowup = () => {
    if (!pending.followup) return;
    const { sessionId, kind, prompt } = pending.followup;
    pending.followup = null;
    if (kind === "interactive") {
      fetch(`/api/assistant/${encodeURIComponent(sessionId)}/submit`, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          clientRequestId: crypto.randomUUID(),
          prompt: { text: prompt.text },
        }),
      }).catch(() => {
        stats().errors += 1;
      });
      return;
    }
    fetch(`/api/v0/agents/${encodeURIComponent(sessionId)}/followup`, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ prompt }),
    }).catch(() => {
      stats().errors += 1;
    });
  };

  const stopAgent = () => {
    const state = readState();
    const active = state?.activeSession;
    if (!active) return;
    if (state?.activeSessionKind === "interactive") {
      // Round 8: the interactive chats stop through the assistant abort
      // route (the React app's stop affordance).
      fetch(`/api/assistant/abort`, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sessionId: active }),
      }).catch(() => {
        stats().errors += 1;
      });
      return;
    }
    fetch(`/api/v0/agents/${encodeURIComponent(active)}/stop`, {
      method: "POST",
      credentials: "same-origin",
    }).catch(() => {
      stats().errors += 1;
    });
  };

  const signOut = async () => {
    try {
      await fetch("/api/docs-session/sign-out", {
        method: "POST",
        credentials: "same-origin",
      });
    } finally {
      globalThis.location.reload();
    }
  };

  const fileInput = document.createElement("input");
  fileInput.type = "file";
  fileInput.accept = "image/png,image/jpeg,image/webp,image/gif";
  fileInput.multiple = true;
  fileInput.style.display = "none";
  document.body.appendChild(fileInput);
  fileInput.addEventListener("change", async () => {
    for (const file of fileInput.files ?? []) {
      if (pending.images.length >= 4) break;
      try {
        const image = await base64Image(file);
        pending.images.push(image);
        interactions.set_text(`[image: ${file.name}]`);
        await presentComposed();
      } catch (error) {
        console.warn(`image attach failed: ${error}`);
      }
    }
    fileInput.value = "";
  });

  setInterval(() => {
    const state = readState();
    if (!state) return;
    const lastAction = String(state.lastAction ?? "");

    if (lastAction.startsWith("submit:") && lastAction !== seen.submit) {
      seen.submit = lastAction;
      void sendPrompt(lastAction.slice("submit:".length));
      return;
    }
    if (
      lastAction === "submit-blocked-empty" &&
      lastAction !== seen.blocked
    ) {
      seen.blocked = lastAction;
      const live =
        state.sessionStatus === "waiting" ||
        state.sessionStatus === "running" ||
        state.sessionStatus === "awaiting_tool";
      if (live) stopAgent();
      return;
    }
    if (lastAction.startsWith("menu-select:") && lastAction !== seen.menu) {
      seen.menu = lastAction;
      if (lastAction.endsWith("Log out")) {
        void signOut();
      } else if (lastAction.includes("plus:")) {
        fileInput.click();
      }
      return;
    }
    const row = state.selection?.["past-row"];
    if (row !== undefined && row !== null && row !== seen.row) {
      // Round 9: the combined painted rows — pin rows first, then the
      // past rows. The dedupe key is the row's ID (pins arriving shift
      // the indexes; an index alone would swallow the next open or fire
      // the wrong one).
      const combined = state.rows?.[row] ?? state.sessions?.[row];
      if (combined?.id) {
        seen.row = combined.id;
        void openSession(combined.id);
      }
    }
    // Round 8 — flag 1: the open search field's query drives the chat
    // search (searchSessionsAction through the invoker); the 200ms tick
    // is the debounce. An empty query lists recent chats, matching the
    // React modal.
    // Round 19: the picker's selection persists (React's sticky
    // composer preference) — store on change.
    const model = state.selectedModel;
    if (model && model !== seen.model) {
      seen.model = model;
      storeModelPreference(seen.userId, model);
    }
    // Round 17: the search dialog's query drives searchSessionsAction —
    // React's 250ms debounce from the last keystroke, one request in
    // flight, and only the latest request may commit (the out-of-order
    // guard). An empty query lists recent chats, matching the modal.
    if (state.searchDialog) {
      const query = String(state.searchDialog.query ?? "");
      if (query !== seen.searchQuery) {
        seen.searchQuery = query;
        seen.searchQueryAt = Date.now();
        if (interactions.set_search_loading(true)) {
          void presentComposed();
        }
      }
      if (
        query !== seen.searchFiredQuery &&
        Date.now() - (seen.searchQueryAt ?? 0) >= 250 &&
        !seen.searchInFlight
      ) {
        seen.searchFiredQuery = query;
        seen.searchInFlight = true;
        const requestId = (seen.searchRequestId = (seen.searchRequestId ?? 0) + 1);
        (async () => {
          try {
            const actions = await loadServerActions();
            if (!actions) return;
            const results = await actions.searchSessions(query);
            if (seen.searchRequestId !== requestId) return; // a stale response
            interactions.set_search_loading(false);
            interactions.apply_search_results(JSON.stringify(results ?? []));
            presentComposed();
          } catch {
            if (seen.searchRequestId !== requestId) return;
            interactions.set_search_loading(false);
            interactions.apply_search_results("[]");
            presentComposed();
            stats().errors += 1;
          } finally {
            seen.searchInFlight = false;
          }
        })();
      }
    }
    // Round 8: selecting a search result opens that chat.
    if (lastAction.startsWith("search-select:") && lastAction !== seen.searchSelect) {
      seen.searchSelect = lastAction;
      const sessionId = lastAction.slice("search-select:".length);
      void openSession(sessionId);
      return;
    }
    // Round 8 — flags 2+4: the row menu's Share fetches the sharing
    // state and opens the share card; Pin/Unpin ride the pin actions.
    if (
      lastAction.startsWith("row-menu-select:") &&
      lastAction !== seen.share
    ) {
      if (lastAction.endsWith(":Share")) {
        seen.share = lastAction;
        const sessionId = lastAction.slice("row-menu-select:".length, -":Share".length);
        (async () => {
          const actions = await loadServerActions();
          if (!actions) return;
          try {
            // The action's result carries {sharing, canCollaborate,
            // owner} — the session id is NOT in it, so the glue composes
            // it into the state the wasm menu opens on.
            const sharing = await actions.getSessionSharingState(sessionId);
            const stateJson = JSON.stringify({
              sessionId,
              ...(sharing ?? {}),
            });
            interactions.open_share_dialog(stateJson);
            presentComposed();
          try {
            const visibility = await actions.invoke("getSessionFileVisibilityInfo", { sessionId });
            if (interactions.apply_share_visibility(JSON.stringify(visibility ?? {})) > 0) {
              presentComposed();
            }
          } catch {
            stats().errors += 1;
          }
          } catch {
            stats().errors += 1;
          }
        })();
        return;
      }
      if (lastAction.endsWith(":Pin") || lastAction.endsWith(":Unpin")) {
        seen.share = lastAction;
        const pin = lastAction.endsWith(":Pin");
        const sessionId = lastAction.slice(
          "row-menu-select:".length,
          pin ? -":Pin".length : -":Unpin".length,
        );
        (async () => {
          const actions = await loadServerActions();
          if (!actions) return;
          try {
            if (pin) {
              await actions.pinSession(sessionId);
            } else {
              await actions.unpinSession(sessionId);
            }
            await refreshPins(actions, interactions, presentComposed);
          } catch {
            stats().errors += 1;
          }
        })();
        return;
      }
    }
    // Round 14: the share dialog's Copy link — React writes the
    // canonical session URL to the clipboard, flips the button to
    // "Copied", and reverts it after two seconds.
    if (lastAction.startsWith("share-copy:") && lastAction !== seen.shareCopy) {
      seen.shareCopy = lastAction;
      const sessionId = lastAction.slice("share-copy:".length);
      (async () => {
        try {
          await navigator.clipboard.writeText(
            `${globalThis.location.origin}/assistant/${encodeURIComponent(sessionId)}`,
          );
          interactions.set_share_link_copied(true);
          presentComposed();
          setTimeout(() => {
            interactions.set_share_link_copied(false);
            presentComposed();
          }, 2000);
        } catch {
          stats().errors += 1;
        }
      })();
      return;
    }
    // Round 15: the files view's actions — shareChatUploads shares the
    // chat's uploads (one file, or every private file at once), then the
    // visibility refetch repaints the lists.
    if (lastAction.startsWith("share-file:") && lastAction !== seen.shareFile) {
      seen.shareFile = lastAction;
      const parts = lastAction.split(":"); // share-file <sessionId> <fileId|all>
      const sessionId = parts[1];
      const target = parts.slice(2).join(":");
      (async () => {
        const actions = await loadServerActions();
        if (!actions) return;
        try {
          const state = JSON.parse(interactions.ui_state_json());
          const privateFiles =
            state.shareDialog?.visibility?.privateUploadFiles ?? [];
          const fileIds =
            target === "all"
              ? privateFiles.map((file) => file.id)
              : [target];
          if (fileIds.length === 0) return;
          await actions.invoke("shareChatUploads", { sessionId, fileIds });
          const visibility = await actions.invoke("getSessionFileVisibilityInfo", { sessionId });
          interactions.apply_share_visibility(JSON.stringify(visibility ?? {}));
          presentComposed();
        } catch {
          stats().errors += 1;
        }
      })();
      return;
    }
    // Round 8: a share selection maps back to the sharing action.
    if (lastAction.startsWith("share-select:") && lastAction !== seen.share) {
      seen.share = lastAction;
      const parts = lastAction.split(":"); // share-select <id> <preset> [level]
      const sessionId = parts[1];
      const preset = parts[2];
      const level = parts[3];
      (async () => {
        const actions = await loadServerActions();
        if (!actions) return;
        const sharing = level
          ? { preset, level }
          : { preset };
        try {
          await actions.updateSessionSharing(sessionId, sharing);
          stats().sharesOk = (stats().sharesOk ?? 0) + 1;
        } catch {
          stats().errors += 1;
        }
      })();
      return;
    }
    // Round 13: the row menu's Delete intent — React checks the chat's
    // uploads first (getSessionUploads): uploads present open the delete
    // confirmation; uploads null (or a failed/unserved check — the check
    // is assistant-session-scoped, so v0 rows skip it) deletes
    // immediately, as before.
    if (
      lastAction.startsWith("row-menu-select:") &&
      lastAction.endsWith(":Delete") &&
      lastAction !== seen.rowDelete
    ) {
      seen.rowDelete = lastAction;
      const sessionId = lastAction.slice("row-menu-select:".length, -":Delete".length);
      stats().deletes = (stats().deletes ?? 0) + 1;
      (async () => {
        const actions = await loadServerActions();
        if (actions) {
          try {
            const result = await actions.invoke("getSessionUploads", { sessionId });
            if (result && result.uploads) {
              interactions.open_delete_dialog(
                JSON.stringify({ sessionId, uploads: result.uploads }),
              );
              presentComposed();
              return;
            }
          } catch {
            // The check is assistant-session-scoped; a v0 row (or an
            // unserved action) deletes immediately.
          }
        }
        deleteSession(sessionId, interactions, presentComposed);
      })();
      return;
    }
    // Round 13: the delete confirmation's outcomes — the destructive
    // choice deletes; the move choice hands off to the Drive area's
    // move-files surface (a reported blocker) and deletes nothing.
    if (lastAction.startsWith("delete-confirm:") && lastAction !== seen.deleteConfirm) {
      seen.deleteConfirm = lastAction;
      deleteSession(lastAction.slice("delete-confirm:".length), interactions, presentComposed);
      return;
    }
    if (lastAction.startsWith("delete-continue:") && lastAction.endsWith(":move") && lastAction !== seen.deleteMove) {
      seen.deleteMove = lastAction;
      // The Drive hand-off: the move-files dialog is the Drive area's
      // surface (PR-lane blocker, reported). Nothing deletes here.
      stats().moveHandoffs = (stats().moveHandoffs ?? 0) + 1;
      return;
    }
    // Round 12: the Add-to-project card's selection — moveAssistantSession,
    // then the authoritative refreshes (the moved chat leaves the home
    // list; React drives the same sidebar refresh).
    if (lastAction.startsWith("move-select:") && lastAction !== seen.moveSelect) {
      seen.moveSelect = lastAction;
      const parts = lastAction.split(":"); // move-select <sessionId> <projectId>
      const sessionId = parts[1];
      const projectId = parts[2] === "null" ? null : parts.slice(2).join(":");
      (async () => {
        const actions = await loadServerActions();
        if (!actions) {
          stats().movesSkipped = (stats().movesSkipped ?? 0) + 1;
          return;
        }
        try {
          await actions.invoke("moveAssistantSession", { sessionId, projectId });
          stats().movesOk = (stats().movesOk ?? 0) + 1;
          await refreshInteractive(interactions, presentComposed);
          void fetchAgentList(interactions, presentComposed);
        } catch {
          stats().errors += 1;
        }
      })();
      return;
    }
    // Round 7: the rename commit — the row already adopted the title
    // optimistically; the server rename rides the drive-next invoker
    // (renameAssistantSession — v0 update_agent changes sharing only,
    // no title). A missing invoker skips the call (the title stays
    // local until the list refetches); a failed call refetches so the
    // row falls back to the truth.
    const commit = state.renameCommitted;
    if (
      commit &&
      commit.sessionId &&
      commit.title &&
      `${commit.sessionId}:${commit.title}` !== seen.rename
    ) {
      seen.rename = `${commit.sessionId}:${commit.title}`;
      stats().renames = (stats().renames ?? 0) + 1;
      (async () => {
        const actions = await loadServerActions();
        if (!actions) {
          stats().renamesSkipped = (stats().renamesSkipped ?? 0) + 1;
          return;
        }
        try {
          await actions.invoke("renameAssistantSession", {
            sessionId: commit.sessionId,
            title: commit.title,
          });
          stats().renamesOk = (stats().renamesOk ?? 0) + 1;
        } catch (error) {
          console.warn(`rename via server action failed: ${error}`);
          stats().errors += 1;
          void fetchAgentList(interactions, presentComposed);
        }
      })();
      return;
    }
    // A pending followup flushes the moment the turn ends.
    const live =
      state.sessionStatus === "waiting" ||
      state.sessionStatus === "running" ||
      state.sessionStatus === "awaiting_tool";
    if (!live) flushPendingFollowup();
  }, 200);
}

export async function attachNomicData({ interactions, presentComposed }) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  publish(interactions);
  await fetchGreeting(interactions, presentComposed);
  await fetchAgentList(interactions, presentComposed);
  openListWatch(interactions, presentComposed);
  wireCoreUse(interactions, presentComposed);
  // Round 8: the five flags' attach-time loads (pins, picker rows,
  // interactive history) — soft-skipped while the invoker is unserved.
  void wireFlags(interactions, presentComposed);
  return { stats: () => stats() };
}
