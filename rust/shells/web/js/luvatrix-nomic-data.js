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

// The sticky composer's other picks — React's model-preference-storage
// keys and semantics for the capabilities picker and the MCP picker. The
// composer user (React's AssistantInputProvider userId) keys every read
// and write; it lives at module scope so the attach-time lanes and the
// core-use tick share it.
const composerPrefs = { userId: null };
function capabilitiesPreferenceKey(userId) {
  return `drive-next:assistant:capabilities-preference:${userId}`;
}
function mcpServersPreferenceKey(userId) {
  return `drive-next:assistant:mcp-servers-preference:${userId}`;
}
/** Superseded by the capabilities key; still read once to migrate. */
function legacyWebSearchPreferenceKey(userId) {
  return `drive-next:assistant:web-search-preference:${userId}`;
}
const CAPABILITY_KEYS = ["codeSearch", "mcpTools", "webSearch"];

/** React's workflowCapabilitiesSchema (unknown keys stripped; a wrong
 * type fails the whole value) then enabledCapabilitiesOnly. */
function parseStoredCapabilities(raw) {
  let parsed;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return null;
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return null;
  const isConfig = (value) => value && typeof value === "object" && !Array.isArray(value);
  const valid = {
    codeSearch: (value) =>
      typeof value === "boolean" ||
      (isConfig(value) &&
        (value.jurisdiction === undefined || typeof value.jurisdiction === "string")),
    mcpTools: (value) =>
      typeof value === "boolean" ||
      (isConfig(value) &&
        Array.isArray(value.servers) &&
        value.servers.length <= 100 &&
        value.servers.every((slug) => typeof slug === "string" && slug.length > 0)),
    webSearch: (value) => typeof value === "boolean",
  };
  const capabilities = {};
  for (const key of CAPABILITY_KEYS) {
    if (parsed[key] === undefined) continue;
    if (!valid[key](parsed[key])) return null;
    capabilities[key] = parsed[key];
  }
  return capabilities;
}
function enabledCapabilitiesOnly(capabilities) {
  return Object.fromEntries(
    Object.entries(capabilities).filter(
      ([, value]) => value === true || (typeof value === "object" && value !== null),
    ),
  );
}
/** React's mcpServersSchema: non-empty slugs, at most 100. */
function parseStoredMcpServers(raw) {
  let parsed;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return null;
  }
  if (!Array.isArray(parsed) || parsed.length > 100) return null;
  if (!parsed.every((slug) => typeof slug === "string" && slug.length > 0)) return null;
  return parsed;
}
function storageGet(key) {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

/** React's getStoredCapabilitiesPreference + getStoredMcpServersPreference
 * (each null when absent, invalid, or empty). */
export function readStickyComposerPreferences(userId) {
  if (typeof window === "undefined" || !userId) {
    return { capabilities: null, mcpServers: null };
  }
  let capabilities = null;
  const raw = storageGet(capabilitiesPreferenceKey(userId));
  if (raw === null) {
    // Before capabilities were stored together, web search had its own key.
    capabilities =
      storageGet(legacyWebSearchPreferenceKey(userId)) === "true" ? { webSearch: true } : null;
  } else {
    const parsed = parseStoredCapabilities(raw);
    const enabled = parsed ? enabledCapabilitiesOnly(parsed) : null;
    capabilities = enabled && Object.keys(enabled).length > 0 ? enabled : null;
  }
  const rawMcp = storageGet(mcpServersPreferenceKey(userId));
  const servers = rawMcp === null ? null : parseStoredMcpServers(rawMcp);
  return {
    capabilities,
    mcpServers: servers && servers.length > 0 ? servers : null,
  };
}

/** React's storeCapabilityPreference: merge one capability into the
 * STORED preference (not the live settings), drop the legacy key, and
 * remove the key once nothing is enabled. */
export function storeCapabilityPreference(userId, key, value) {
  if (typeof window === "undefined" || !userId) return;
  try {
    const enabled = enabledCapabilitiesOnly({
      ...readStickyComposerPreferences(userId).capabilities,
      [key]: value,
    });
    window.localStorage.removeItem(legacyWebSearchPreferenceKey(userId));
    if (Object.keys(enabled).length === 0) {
      window.localStorage.removeItem(capabilitiesPreferenceKey(userId));
      return;
    }
    window.localStorage.setItem(capabilitiesPreferenceKey(userId), JSON.stringify(enabled));
  } catch {
    stats().errors += 1;
  }
}

/** React's storeMcpServerPreference: merge one slug into the STORED list;
 * an emptied list removes the key. */
export function storeMcpServerPreference(userId, slug, enabled) {
  if (typeof window === "undefined" || !userId) return;
  try {
    const stored = readStickyComposerPreferences(userId).mcpServers ?? [];
    const next = enabled
      ? stored.includes(slug)
        ? stored
        : [...stored, slug]
      : stored.filter((selected) => selected !== slug);
    if (next.length === 0) {
      window.localStorage.removeItem(mcpServersPreferenceKey(userId));
      return;
    }
    window.localStorage.setItem(mcpServersPreferenceKey(userId), JSON.stringify(next));
  } catch {
    stats().errors += 1;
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
    // Parse parity: the page's isAdmin gate rides the same read (the
    // docs-session's showAdminSettings — canAccess && role === 'admin';
    // React's DeveloperToolHeader page computes it behind its own gate).
    // The flag gates the parse settings' admin options; a false flag is
    // the default state (no admin cards).
    if (interactions.set_parse_admin(docs?.showAdminSettings === true)) {
      await presentComposed();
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

// Round 21: the streaming reveal — React's useStreamingText algorithm
// (EMA-paced rAF reveal with the brake zone, the reveal-rate floor, and
// word-boundary snapping), with THE REDUCED-RATE DEVIATION: React
// re-renders per rAF frame; the shell's present rasterizes the whole
// scene, so the reveal keeps React's pacing but re-presents at most
// every REVEAL_PRESENT_MS.
const REVEAL_EMA_ALPHA = 0.3;
const REVEAL_DEFAULT_INTERVAL_MS = 150;
const REVEAL_DEFAULT_BATCH_SIZE = 30;
const REVEAL_MAX_INTERVAL_MS = 1000;
const REVEAL_MIN_CHARS_PER_MS = 0.03;
const REVEAL_PRESENT_MS = 100;

function snapToWordBoundary(text, pos) {
  if (pos >= text.length) return text.length;
  if (pos <= 0) return 0;
  if (text[pos] === " " || text[pos] === "\n" || text[pos] === "\t") return pos;
  for (let i = pos - 1; i >= 0; i--) {
    const c = text[i];
    if (c === " " || c === "\n" || c === "\t") return i + 1;
  }
  return pos;
}

class StreamingReveal {
  constructor(interactions, presentComposed) {
    this.interactions = interactions;
    this.presentComposed = presentComposed;
    this.target = "";
    this.cursor = 0;
    this.streaming = false;
    this.raf = 0;
    this.lastTime = 0;
    this.lastPresent = 0;
    this.avgInterval = REVEAL_DEFAULT_INTERVAL_MS;
    this.avgBatch = REVEAL_DEFAULT_BATCH_SIZE;
    this.lastBatchTime = 0;
    this.revealRate = REVEAL_DEFAULT_BATCH_SIZE / REVEAL_DEFAULT_INTERVAL_MS;
  }

  start() {
    this.target = "";
    this.cursor = 0;
    this.streaming = true;
    this.raf = 0;
    this.lastTime = 0;
    this.avgInterval = REVEAL_DEFAULT_INTERVAL_MS;
    this.avgBatch = REVEAL_DEFAULT_BATCH_SIZE;
    this.lastBatchTime = 0;
    this.revealRate = REVEAL_DEFAULT_BATCH_SIZE / REVEAL_DEFAULT_INTERVAL_MS;
  }

  push(delta) {
    if (!this.streaming) this.start();
    this.target += delta;
    if (this.raf === 0) {
      this.lastTime = 0;
      this.raf = requestAnimationFrame((t) => this.tick(t));
    }
  }

  finish() {
    if (!this.streaming) return;
    this.streaming = false;
    if (this.raf) {
      cancelAnimationFrame(this.raf);
      this.raf = 0;
    }
    this.interactions.set_streaming_text(this.target);
    void this.presentComposed();
  }

  tick(timestamp) {
    if (!this.streaming) {
      this.raf = 0;
      return;
    }
    if (this.lastTime === 0) {
      this.lastTime = timestamp;
      this.raf = requestAnimationFrame((t) => this.tick(t));
      return;
    }
    const deltaMs = timestamp - this.lastTime;
    this.lastTime = timestamp;
    const target = this.target.length;
    if (this.cursor < target) {
      const gap = target - this.cursor;
      const rate = Math.max(this.revealRate, REVEAL_MIN_CHARS_PER_MS);
      const brakeZone = this.avgBatch * 0.5;
      const dampen = brakeZone > 0 ? Math.min(gap / brakeZone, 1.0) : 1.0;
      this.cursor = Math.min(this.cursor + rate * deltaMs * dampen, target);
      const snapped = snapToWordBoundary(this.target, Math.floor(this.cursor));
      this.interactions.set_streaming_text(this.target.slice(0, snapped));
      const now = performance.now();
      if (now - this.lastPresent >= REVEAL_PRESENT_MS) {
        this.lastPresent = now;
        void this.presentComposed();
      }
      this.raf = requestAnimationFrame((t) => this.tick(t));
    } else {
      this.raf = 0;
      this.lastTime = 0;
    }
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
    this.reveal = new StreamingReveal(interactions, presentComposed);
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
      // Round 20: the queued-list panel mirrors the server's queue —
      // the canonical state rides the session stream's queue events.
      "queue.added",
      "queue.updated",
      "queue.cancelled",
      "queue.reordered",
      "queue.reserved",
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
    // Round 21: the streaming reveal holds session.live deltas while the
    // stream runs; any other event ends the reveal (everything shows)
    // and then applies as before.
    if (event === "session.live") {
      const delta = parsed.data?.msg;
      if (
        delta?.type === "agent.response.delta" &&
        typeof delta.delta === "string"
      ) {
        this.reveal.push(delta.delta);
        publish(this.interactions);
        return;
      }
    } else {
      this.reveal.finish();
    }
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

// React's start-page overlay for the capabilities and MCP picks: read the
// stored preferences and hand them to the wasm gates
// (applyStickyComposerPreferences — the org's AvailableCapabilities decide
// what lands). Nothing stored, nothing applied (hasStickyComposerPreferences).
function restoreStickyComposer(interactions, presentComposed) {
  const prefs = readStickyComposerPreferences(composerPrefs.userId);
  if (prefs.capabilities === null && prefs.mcpServers === null) return;
  if (interactions.restore_sticky_composer(JSON.stringify(prefs))) {
    void presentComposed();
  }
}

/** The composer user (React's provider userId) — every sticky read and
 * write keys on it. A new id restores the stored picks. */
export async function adoptComposerUser(userId, interactions, presentComposed) {
  if (!userId || userId === composerPrefs.userId) return false;
  composerPrefs.userId = userId;
  restoreStickyModel(userId, interactions, presentComposed);
  restoreStickyComposer(interactions, presentComposed);
  return true;
}

// The composer's capabilities picker lanes. AvailableCapabilities has no
// invoker method: the /assistant start page serves it as the
// AssistantInputProvider's `availableCapabilities` flight prop (beside
// `pickerOptions`), so the lane reads that prop with the invoker module's
// OWN exported decoders on a same-origin fetch — React's NO_CAPABILITIES
// (the compiled fail-soft) whenever the module or the prop is absent.
let serverActionsModule = null;
async function loadServerActionsModule() {
  if (serverActionsModule) return serverActionsModule;
  try {
    serverActionsModule = await import("/nomic-server-actions.js");
  } catch {
    return null;
  }
  return serverActionsModule;
}

export async function fetchAvailableCapabilities(
  interactions,
  presentComposed,
  loadModule = loadServerActionsModule,
) {
  const module = await loadModule();
  if (typeof module?.decodeFlightStream !== "function" || typeof module?.extractFlightProp !== "function") {
    stats().capabilitiesSkipped = (stats().capabilitiesSkipped ?? 0) + 1;
    return false;
  }
  try {
    const response = await fetch("/assistant", { credentials: "same-origin" });
    if (!response.ok) {
      stats().errors += 1;
      return false;
    }
    const capabilities = module.extractFlightProp(
      module.decodeFlightStream(await response.text()),
      "availableCapabilities",
    );
    if (!capabilities || typeof capabilities !== "object") return false;
    if (interactions.set_available_capabilities(JSON.stringify(capabilities))) {
      restoreStickyComposer(interactions, presentComposed);
      await presentComposed();
    }
    return true;
  } catch {
    stats().errors += 1;
    return false;
  }
}

// The member catalog (React's McpDialogsProvider fetchCatalog): one fetch
// in flight; a plain load joins it, a fresh refresh queues one behind it.
const composerCatalog = { running: null, queued: null };
function fetchComposerCatalog(fresh, interactions, presentComposed) {
  if (composerCatalog.running) {
    if (!fresh) return composerCatalog.running;
    composerCatalog.queued ??= composerCatalog.running.then(() => {
      composerCatalog.queued = null;
      return fetchComposerCatalog(false, interactions, presentComposed);
    });
    return composerCatalog.queued;
  }
  composerCatalog.running = (async () => {
    const actions = await loadServerActions();
    if (typeof actions?.getNomicMcpCatalog !== "function") {
      // No catalog lane on this deploy: React's failed-fetch state (the
      // alert's Retry), never an endless skeleton.
      stats().mcpCatalogSkipped = (stats().mcpCatalogSkipped ?? 0) + 1;
      interactions.fail_composer_mcp_catalog();
      await presentComposed();
      return;
    }
    try {
      const plugins = await actions.getNomicMcpCatalog();
      interactions.apply_composer_mcp_catalog(JSON.stringify(plugins));
    } catch {
      interactions.fail_composer_mcp_catalog();
    }
    // The load's prune queues React's forget writes.
    await drainComposerIntents(interactions, presentComposed);
    await presentComposed();
  })().finally(() => {
    composerCatalog.running = null;
  });
  return composerCatalog.running;
}

// React's toggleMcpServer for an org-offered MCP not yet on the member's
// list: setUserMcpEnabled, the catalog refresh, then the selection.
async function activateComposerMcp(slug, interactions, presentComposed) {
  let ok = false;
  const actions = await loadServerActions();
  if (actions) {
    try {
      await actions.invoke("setUserMcpEnabled", { slug, enabled: true });
      await fetchComposerCatalog(true, interactions, presentComposed);
      ok = true;
    } catch {
      stats().errors += 1;
    }
  }
  interactions.confirm_mcp_activation(slug, ok);
  await drainComposerIntents(interactions, presentComposed);
  await presentComposed();
}

/** Run the picker's queued intents (the wasm state's React side effects):
 * the sticky writes, the catalog loads, the activations, and the
 * new-chat overlay. The MCP sign-in (authorizeMcp) is the MCP dialogs
 * lane's — counted, nothing invented. */
export async function drainComposerIntents(interactions, presentComposed) {
  let intents;
  try {
    intents = JSON.parse(interactions.take_composer_intents());
  } catch {
    return 0;
  }
  if (!Array.isArray(intents)) return 0;
  for (const intent of intents) {
    switch (intent?.kind) {
      case "storeCapability":
        storeCapabilityPreference(composerPrefs.userId, intent.key, intent.value);
        break;
      case "storeMcpServer":
        storeMcpServerPreference(composerPrefs.userId, intent.slug, intent.enabled);
        break;
      case "loadMcpCatalog":
        void fetchComposerCatalog(intent.fresh === true, interactions, presentComposed);
        break;
      case "activateMcp":
        void activateComposerMcp(intent.slug, interactions, presentComposed);
        break;
      case "authorizeMcp":
        stats().mcpAuthorizeHandoffs = (stats().mcpAuthorizeHandoffs ?? 0) + 1;
        break;
      case "restoreSticky":
        restoreStickyComposer(interactions, presentComposed);
        break;
      default:
        break;
    }
  }
  return intents.length;
}

// Round 8: refresh the interactive chats in the list (merge by id — the
// v0 refetch preserves them, this brings new/updated ones in).
export async function refreshInteractive(interactions, presentComposed) {
  const actions = await loadServerActions();
  if (!actions) return;
  try {
      const history = await actions.invoke("getChatHistoryAction", {});
    const merged = interactions.merge_chat_history(JSON.stringify(history ?? {}));
    // Round 19: the viewer's userId rides the history rows — the sticky
    // preference keys use it, matching React's storage.
    const historyUser =
      history?.chatHistory?.find((item) => item?.userId)?.userId ?? null;
    await adoptComposerUser(historyUser, interactions, presentComposed);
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
  // The composer's capabilities picker: the org's AvailableCapabilities
  // (the adoption queues the member catalog's first load, which the
  // core-use tick drains).
  await fetchAvailableCapabilities(interactions, presentComposed);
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

export function wireCoreUse(interactions, presentComposed, insertImageAsset) {
  const seen = {
    submit: null,
    blocked: null,
    menu: null,
    row: null,
    rowDelete: null,
    rename: null,
    tagRow: null,
    tagCreateCommit: null,
    // Onboarding parity's keys (the one-shot writes; the hub's entry
    // rides the shared screen key above).
    onboardingTaskCommitted: null,
    onboardingTaskStarted: null,
    searchSubmit: null,
    searchRequest: null,
    paletteRequest: null,
    paletteTimer: null,
    paletteGeneration: 0,
    statusWatch: null,
    searchCreate: null,
    searchHeaderSession: null,
    driveIntegrations: null,
    searchSuggestions: null,
    searchOpenSession: null,
    searchMenu: null,
    searchRename: null,
    searchBarDelete: null,
    searchBarSession: null,
    searchBarDownload: null,
    // Projects slice 1's keys (the ladder's #446):
    projectRow: null,
    projectSession: null,
    projectCreateCommit: null,
    screen: null,
    // Workflows parity's keys:
    workflowsScreen: null,
    workflowDelete: null,
    workflowsArchivedView: null,
    workflowUnarchive: null,
// Settings parity's keys (LPM-14):
    settingsScreen: null,
    settingsPage: null,
    settingsUsagePreset: null,
    settingsEmailCommit: null,
    settingsResetCommit: null,
    settingsTheme: null,
    settingsGuideSidebar: null,
    settingsLogOut: null,
    settingsGuideOpen: null,
    workflowsGalleryTab: null,
    driveNav: null,
    driveMenu: null,
    driveRename: null,
    moveNav: null,
    moveEnsure: null,
    moveCreate: null,
    moveCommit: null,
    shareRead: null,
    shareRole: null,
    shareRemove: null,
    shareOrg: null,
    shareInvite: null,
    shareCopy: null,
    driveSearchDraft: null,
    driveBarDelete: null,
    driveBarSession: null,
    driveCreate: null,
    driveHeaderSession: null,
    inviteDraft: null,
    driveHeaderUpload: null,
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
    shareFile: null,
    model: null,
    queueSteer: null,
    queueCancel: null,
    queueCommit: null,
    pdfOpenFull: null,
    pdfRequest: null,
    pdfEnsure: null,
    cadRequest: null,
    modelRequest: null,
  };
  const pending = { followup: null, images: [] };
  let sessionWatch = null;
  let pdfPagePending = null;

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
      // Round 20: the session's pending queue — the queued-list panel's
      // data, read once on open; the stream's queue events keep it live.
      try {
        const queueResponse = await fetch(
          `/api/assistant/${encodeURIComponent(sessionId)}/queue`,
          { credentials: "same-origin" },
        );
        if (queueResponse.ok) {
          const queue = await queueResponse.json().catch(() => null);
          if (interactions.apply_queue_snapshot(JSON.stringify(queue ?? {})) > 0) {
            await presentComposed();
          } else {
            publish(interactions);
          }
        }
      } catch {
        stats().errors += 1;
      }
    } catch (error) {
      console.warn(`open session failed: ${error}`);
      stats().errors += 1;
    }
  };

  // ── Global-search parity: the /search results page lane ─────────────────
  // React's /search page (the drive-search submit intent's consumer): the
  // same-origin /api/files/search read React's SearchResults drives, at
  // React's own page size (20), and the row actions dial the same
  // server-action invoker the Drive slice's lanes use.

  const searchDownload = async (fileId) => {
    try {
      const response = await fetch(`/api/download?fileId=${encodeURIComponent(fileId)}`, {
        headers: { Accept: "application/json" },
        credentials: "same-origin",
      });
      const body = await response.json().catch(() => null);
      if (!response.ok) {
        stats().errors += 1;
        return;
      }
      if (!body?.url) {
        stats().errors += 1;
        return;
      }
      stats().searchDownloads = (stats().searchDownloads ?? 0) + 1;
      const link = document.createElement("a");
      link.href = body.url;
      link.target = "_blank";
      link.rel = "noopener";
      document.body.append(link);
      link.click();
      link.remove();
    } catch (error) {
      console.warn(`search download failed: ${error}`);
      stats().errors += 1;
    }
  };

  const searchStartSession = async (fileId, interactions, presentComposed) => {
    try {
      const actions = await loadServerActions();
      if (!actions?.createAssistantSession) {
        stats().searchSkipped = (stats().searchSkipped ?? 0) + 1;
        return;
      }
      const envelope = await actions.createAssistantSession({ fileIds: [fileId] });
      const id = envelope?.data?.id;
      if (!id) {
        stats().errors += 1;
        return;
      }
      stats().searchSessions = (stats().searchSessions ?? 0) + 1;
      interactions.bind_session(id);
      interactions.leave_search_screen();
      await presentComposed();
      await fetchAgentList(interactions, presentComposed);
    } catch (error) {
      console.warn(`search start session failed: ${error}`);
      stats().errors += 1;
    }
  };

  const searchIndex = async (action, fileId, interactions, presentComposed) => {
    try {
      const actions = await loadServerActions();
      const dial =
        action === "Relaunch" ? actions?.relaunchIndexing : actions?.indexDocument;
      if (!dial) {
        stats().searchSkipped = (stats().searchSkipped ?? 0) + 1;
        return;
      }
      await dial(fileId);
      stats().searchIndexJobs = (stats().searchIndexJobs ?? 0) + 1;
      interactions.refresh_search();
      await presentComposed();
    } catch (error) {
      console.warn(`search index failed: ${error}`);
      stats().errors += 1;
      interactions.refresh_search();
      publish(interactions);
    }
  };

  const searchDelete = async (fileId, interactions, presentComposed) => {
    try {
      const actions = await loadServerActions();
      if (!actions?.deleteFile) {
        stats().searchSkipped = (stats().searchSkipped ?? 0) + 1;
        return;
      }
      const result = await actions.deleteFile(fileId);
      if (result?.success === true || (result?.deletedCount ?? 0) > 0) {
        stats().searchDeletes = (stats().searchDeletes ?? 0) + 1;
        interactions.remove_search_selection_ids(JSON.stringify([fileId]));
      }
      interactions.refresh_search();
      await presentComposed();
    } catch (error) {
      console.warn(`search delete failed: ${error}`);
      stats().errors += 1;
      interactions.refresh_search();
      publish(interactions);
    }
  };

  const searchBarDelete = async (fileIds, interactions, presentComposed) => {
    try {
      const actions = await loadServerActions();
      if (!actions?.deleteFile) {
        stats().searchSkipped = (stats().searchSkipped ?? 0) + 1;
        return;
      }
      const deleted = [];
      for (const fileId of fileIds) {
        try {
          const result = await actions.deleteFile(fileId);
          if (result?.success === true || (result?.deletedCount ?? 0) > 0) {
            deleted.push(fileId);
          }
        } catch {
          // The per-id rule: one failure never abandons the rest.
        }
      }
      stats().searchDeletes = (stats().searchDeletes ?? 0) + deleted.length;
      if (deleted.length > 0) {
        interactions.remove_search_selection_ids(JSON.stringify(deleted));
      }
      interactions.refresh_search();
      await presentComposed();
    } catch (error) {
      console.warn(`search bulk delete failed: ${error}`);
      stats().errors += 1;
      interactions.refresh_search();
      publish(interactions);
    }
  };

  const searchBarStartSession = async (fileIds, interactions, presentComposed) => {
    try {
      const actions = await loadServerActions();
      if (!actions?.createAssistantSession) {
        stats().searchSkipped = (stats().searchSkipped ?? 0) + 1;
        return;
      }
      const envelope = await actions.createAssistantSession({ fileIds });
      const id = envelope?.data?.id;
      if (!id) {
        stats().errors += 1;
        return;
      }
      stats().searchSessions = (stats().searchSessions ?? 0) + 1;
      interactions.bind_session(id);
      interactions.leave_search_screen();
      await presentComposed();
      await fetchAgentList(interactions, presentComposed);
    } catch (error) {
      console.warn(`search start session failed: ${error}`);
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
          // The capabilities + MCP picks ride as React's
          // computeSettingsMessages does (capabilities, then mcpServers).
          try {
            settings.push(...JSON.parse(interactions.composer_settings_messages()));
          } catch {
            stats().errors += 1;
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
    void drainComposerIntents(interactions, presentComposed);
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
      storeModelPreference(composerPrefs.userId, model);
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
            interactions.apply_search_page(JSON.stringify(results ?? []));
            presentComposed();
          } catch {
            if (seen.searchRequestId !== requestId) return;
            interactions.set_search_loading(false);
            interactions.apply_search_page("[]");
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
    // PDF phase 3 (Lane A): the pages screen's "Open full viewer"
    // affordance publishes pdf-open-full — the full React viewer is NOT
    // rebuilt in the shell; the link opens the document's drive-next
    // viewer page (/drive/<fileId>) in a NEW tab (the React app's own
    // new-tab rule), so the shell's session keeps running behind it.
    const pdfOpenFull = state.selection?.["pdf-open-full"];
    if (pdfOpenFull && pdfOpenFull !== seen.pdfOpenFull) {
      seen.pdfOpenFull = pdfOpenFull;
      stats().pdfViewerOpens = (stats().pdfViewerOpens ?? 0) + 1;
      globalThis.open(
        `/drive/${encodeURIComponent(pdfOpenFull)}`,
        "_blank",
        "noopener",
      );
    }
    // PDF phase 3 (Lane A): the Drive file row's request — the pages
    // panel's producer contract. The dedup keys on fileId:seq: a re-tap
    // of the same file bumps the seq (the Rust state's monotonic
    // counter), so a repeat re-fetches after a Close — a bare selection
    // value could not distinguish it. The panel opens when the
    // document's data lands (the data-driven open).
    // PDF viewer second pass: the failed pane's Retry re-dispatches the
    // producer's fetch for the open document (the same fetchPdfPages
    // lane the OPEN action uses; the load state returns to loading).
    if (state.lastAction === "pdf-retry" && state.pdf?.open && seen.pdfRetry !== state.pdf?.fileId) {
      seen.pdfRetry = state.pdf?.fileId;
      void fetchPdfPages(
        state.pdf.fileId,
        interactions,
        presentComposed,
        insertImageAsset,
      );
    }
    const pdfRequest = state.pdfRequest;
    if (pdfRequest?.fileId) {
      const requestKey = `${pdfRequest.fileId}:${pdfRequest.seq}`;
      if (requestKey !== seen.pdfRequest) {
        seen.pdfRequest = requestKey;
        void fetchPdfPages(
          pdfRequest.fileId,
          interactions,
          presentComposed,
          insertImageAsset,
        );
      }
    }
    // CAD viewers parity: the Drive file row's drawing request — the
    // pdfRequest seq pattern. The dedup keys on fileId:seq: a re-tap of
    // the same file bumps the seq, so a repeat re-fetches after a Close.
    // A failed fetch leaves the request published (the pdf rule), and the
    // pane opens when the document's data lands.
    const cadRequest = state.cadRequest;
    if (cadRequest?.fileId) {
      const cadKey = `${cadRequest.fileId}:${cadRequest.seq}`;
      if (cadKey !== seen.cadRequest) {
        seen.cadRequest = cadKey;
        void fetchCadDrawing(
          cadRequest.fileId,
          interactions,
          presentComposed,
          insertImageAsset,
        );
      }
    }
    // 3D viewer parity: the Drive row's model request — the cadRequest
    // lane's shape exactly, including the fileId:seq dedup (a re-tap of
    // the same model bumps the seq, so a reopen re-fetches after Close).
    // A failed fetch leaves the request published (the pdf rule), and the
    // pane opens when the document's data lands.
    const modelRequest = state.modelRequest;
    if (modelRequest?.fileId) {
      const modelKey = `${modelRequest.fileId}:${modelRequest.seq}`;
      if (modelKey !== seen.modelRequest) {
        seen.modelRequest = modelKey;
        void fetchModelDrawing(
          modelRequest.fileId,
          interactions,
          presentComposed,
          insertRgbaAsset,
        );
      }
    }
    // PDF viewer second pass: the page comparison's overlay fetch — the
    // citation lane's producer names the comparison (the apply contract
    // carries the React shape); the bridge renders the OVERLAY page
    // through the same route, keyed per (version, page, openNonce) so a
    // reopened comparison re-fetches and a same-key pass does not.
    const comparison = state.pdf?.comparison;
    if (comparison?.overlayFileVersionId) {
      const comparisonKey = `${comparison.overlayFileVersionId}:${comparison.overlayPageNumber}:${comparison.openNonce ?? 0}`;
      if (comparisonKey !== seen.pdfComparison) {
        seen.pdfComparison = comparisonKey;
        void fetchComparisonPage(
          comparison.overlayFileVersionId,
          comparison.overlayPageNumber,
          interactions,
          presentComposed,
          insertImageAsset,
        );
      }
    }
    // PDF phase 3 (Lane A): React lazy-renders pages as the reader moves
    // and re-renders at the zoom's sharpness. The ensure lane keeps the
    // reader's window ([center-2, center+3], capped by the document)
    // rasterized at the CURRENT zoom's dpi: it triggers when the zoom,
    // the current page, or a deferred step's target changed, fetching
    // only the pages whose raster is missing at that dpi (the route's
    // per-dpi cache keys make re-zooms cheap). Deduped per
    // (version, dpi, center); a FAILED ensure does not auto-retry (the
    // pending key stays until its inputs change — the no-retry-storm
    // rule). A deferred step's intent completes once its pages land.
    const pdf = state.pdf;
    if (pdf?.open) {
      const pageAction = String(state.lastAction ?? "");
      if (pageAction.startsWith("pdf-page:")) {
        const target = Number(pageAction.slice("pdf-page:".length));
        if (Number.isInteger(target) && target >= 1) {
          pdfPagePending = target;
        }
      }
      const zoom = Number(pdf.zoom);
      const dpi =
        Number.isFinite(zoom) && zoom > 0
          ? Math.min(Math.max(Math.round(72 * zoom), 36), 300)
          : 72;
      const center =
        pdfPagePending &&
        pageAction === `pdf-page:${pdfPagePending}` &&
        Number.isInteger(pdfPagePending)
          ? pdfPagePending
          : Number.isInteger(pdf.currentPage)
            ? pdf.currentPage
            : 1;
      const ensureKey = `${pdf.fileVersionId}:${dpi}:${center}`;
      if (ensureKey !== seen.pdfEnsure) {
        seen.pdfEnsure = ensureKey;
        void ensurePdfPages(
          pdf.fileVersionId,
          dpi,
          center,
          pdf.pageCount,
          pdf.pages,
          interactions,
          presentComposed,
          insertImageAsset,
        ).then(() => {
          const after = readState();
          const pending = pdfPagePending;
          if (
            pending &&
            after?.lastAction === `pdf-page:${pending}` &&
            after?.pdf?.fileVersionId === pdf.fileVersionId
          ) {
            try {
              const outcome = interactions.pdf_go_to_page(pending);
              if (outcome.executed() > 0) void presentComposed();
            } catch {
              stats().errors += 1;
            } finally {
              pdfPagePending = null;
            }
          }
        });
      }
    }
    // Tags slice 3: a tapped tag row fetches its detail — the detail
    // screen opens when the data lands (apply_tag_detail drives the
    // transition).
    const tagRow = state.selection?.["tag-row"];
    if (
      state.screen === "tags" &&
      tagRow !== undefined &&
      tagRow !== null &&
      tagRow !== seen.tagRow
    ) {
      seen.tagRow = tagRow;
      const tagId = state.selectedTagId;
      if (tagId) {
        stats().tagDetailFetches = (stats().tagDetailFetches ?? 0) + 1;
        void fetchTagDetail(tagId, interactions, presentComposed);
      }
    }
    // Tags slice 3: the create capture's one-shot commit — the committed
    // name creates the tag (namespace 'user', the product surface) and
    // the list refetches so the new tag paints.
    if (
      state.tagCreateCommitted &&
      state.tagCreateCommitted !== seen.tagCreateCommit
    ) {
      seen.tagCreateCommit = state.tagCreateCommitted;
      stats().tagCreates = (stats().tagCreates ?? 0) + 1;
      (async () => {
        const actions = await loadServerActions();
        if (!actions?.createTag) {
          stats().tagCreatesSkipped = (stats().tagCreatesSkipped ?? 0) + 1;
          return;
        }
        try {
          await actions.createTag(state.tagCreateCommitted, "user");
          stats().tagCreatesOk = (stats().tagCreatesOk ?? 0) + 1;
          void fetchTags(interactions, presentComposed);
        } catch (error) {
          console.warn(`create tag via server action failed: ${error}`);
          stats().errors += 1;
          void fetchTags(interactions, presentComposed);
        }
      })();
    }
    // Onboarding parity: the two write one-shots carry the real action
    // calls (the shell's optimistic apply mirrors the server's semantics;
    // the returned truth re-adopts — the workflowDelete precedent).
    if (
      state.onboarding?.taskCommitted &&
      state.onboarding.taskCommitted !== seen.onboardingTaskCommitted
    ) {
      seen.onboardingTaskCommitted = state.onboarding.taskCommitted;
      stats().onboardingWrites = (stats().onboardingWrites ?? 0) + 1;
      void commitOnboardingTask(
        state.onboarding.taskCommitted,
        interactions,
        presentComposed,
      );
    }
    if (
      state.onboarding?.taskStarted &&
      state.onboarding.taskStarted !== seen.onboardingTaskStarted
    ) {
      seen.onboardingTaskStarted = state.onboarding.taskStarted;
      stats().onboardingWrites = (stats().onboardingWrites ?? 0) + 1;
      void startOnboardingTaskRemote(
        state.onboarding.taskStarted,
        interactions,
        presentComposed,
      );
    }
    // Round 7: the row menu's Delete intent — v0 delete_agent, then the
    // authoritative refetch repaints (a failed delete keeps the row).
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
    // choice deletes; the move choice hands the session's uploads to the
    // Drive area's move-files surface (React's delete-session dialog
    // routing the move choice there) and deletes nothing. The picker
    // opens in its session mode and the uploads fill it through the same
    // lane the delete check rides.
    if (lastAction.startsWith("delete-confirm:") && lastAction !== seen.deleteConfirm) {
      seen.deleteConfirm = lastAction;
      deleteSession(lastAction.slice("delete-confirm:".length), interactions, presentComposed);
      return;
    }
    if (lastAction.startsWith("delete-continue:") && lastAction.endsWith(":move") && lastAction !== seen.deleteMove) {
      seen.deleteMove = lastAction;
      stats().moveHandoffs = (stats().moveHandoffs ?? 0) + 1;
      void driveSessionMove(
        lastAction.slice("delete-continue:".length, -":move".length),
        interactions,
        presentComposed,
      );
      return;
    }
    // Round 20: the queued panel's actions ride the session's private
    // queue endpoints (the server owns the state; each action's
    // authoritative state returns through the same call).
    if (lastAction.startsWith("queue-steer:") && lastAction !== seen.queueSteer) {
      seen.queueSteer = lastAction;
      const sessionId = state.activeSession;
      const itemId = lastAction.slice("queue-steer:".length);
      if (sessionId) {
        (async () => {
          try {
            const response = await fetch(
              `/api/assistant/${encodeURIComponent(sessionId)}/queue/${encodeURIComponent(itemId)}/steer`,
              { method: "POST", credentials: "same-origin" },
            );
            if (response.status === 401) {
              reAuth();
              return;
            }
            if (!response.ok) {
              stats().errors += 1;
            }
          } catch {
            stats().errors += 1;
          }
        })();
      }
      return;
    }
    if (lastAction.startsWith("queue-cancel:") && lastAction !== seen.queueCancel) {
      seen.queueCancel = lastAction;
      const sessionId = state.activeSession;
      const itemId = lastAction.slice("queue-cancel:".length);
      if (sessionId) {
        (async () => {
          try {
            const response = await fetch(
              `/api/assistant/${encodeURIComponent(sessionId)}/queue/${encodeURIComponent(itemId)}`,
              { method: "DELETE", credentials: "same-origin" },
            );
            if (response.status === 401) {
              reAuth();
              return;
            }
            if (!response.ok) {
              stats().errors += 1;
            }
          } catch {
            stats().errors += 1;
          }
        })();
      }
      return;
    }
    if (lastAction.startsWith("queue-commit:") && lastAction !== seen.queueCommit) {
      seen.queueCommit = lastAction;
      const sessionId = state.activeSession;
      const itemId = lastAction.slice("queue-commit:".length);
      const commit = state.queueEditCommitted;
      if (sessionId && commit && commit.id === itemId) {
        (async () => {
          try {
            const response = await fetch(
              `/api/assistant/${encodeURIComponent(sessionId)}/queue/${encodeURIComponent(itemId)}`,
              {
                method: "PATCH",
                headers: { "Content-Type": "application/json" },
                credentials: "same-origin",
                body: JSON.stringify({ text: commit.draft, rowVersion: commit.rowVersion }),
              },
            );
            if (response.status === 401) {
              reAuth();
              return;
            }
            if (response.ok) {
              const data = await response.json().catch(() => null);
              const item = data?.item ?? data;
              if (item) {
                interactions.apply_queue_frame(
                  "queue.updated",
                  JSON.stringify({ item }),
                );
                presentComposed();
              }
            } else {
              stats().errors += 1;
            }
          } catch {
            stats().errors += 1;
          }
        })();
      }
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
    // ── Global-search parity: the /search results page's consumers ──────
    // The Drive slice's submit intent opens the page with the seeded query
    // (React's /search?q=… contract). The TAB form carries the
    // integration scope (`drive-search-submit:<query>\t<slug>`): the last
    // tab splits the pair — a trimmed query never ends in a tab, so the
    // parse is unambiguous — and an intent without a tab keeps the plain
    // open (the backward-compatible rule).
    if (
      lastAction.startsWith("drive-search-submit:") &&
      lastAction !== seen.searchSubmit
    ) {
      seen.searchSubmit = lastAction;
      const searchIntent = lastAction.slice("drive-search-submit:".length);
      const searchTab = searchIntent.lastIndexOf("\t");
      if (searchTab >= 0) {
        interactions.open_search_screen_scoped(
          searchIntent.slice(0, searchTab),
          searchIntent.slice(searchTab + 1),
        );
      } else {
        interactions.open_search_screen(searchIntent);
      }
      presentComposed();
      return;
    }
    // The Drive lane's integrations seed: the published driveIntegrations
    // set is the /search page's availableIntegrations (the Select's
    // options and the scope's slug→id resolution read it) — the echo lands
    // it in the search state, no separate invoker lane needed.
    if (Array.isArray(state.driveIntegrations)) {
      const integrationsKey = JSON.stringify(state.driveIntegrations);
      if (integrationsKey !== seen.driveIntegrations) {
        seen.driveIntegrations = integrationsKey;
        interactions.apply_search_integrations(integrationsKey);
        presentComposed();
      }
    }
    // Global-search second pass: the ⌘K palette's typeahead (React's
    // GlobalFileSearchDialog): the 250ms debounce with the generation
    // discard, the limit-10 query-only read, the hits landing in the
    // palette's list.
    const paletteState = state.filePalette;
    if (paletteState?.open && paletteState.request && paletteState.request.seq != null) {
      const paletteKey = `${paletteState.request.query}:${paletteState.request.seq}`;
      if (paletteKey !== seen.paletteRequest) {
        seen.paletteRequest = paletteKey;
        if (paletteTimer) clearTimeout(paletteTimer);
        const generation = ++paletteGeneration;
        paletteTimer = setTimeout(() => {
          void fetchPaletteResults(
            paletteState.request.query,
            generation,
            interactions,
            presentComposed,
          );
        }, 250);
      }
    }
    // The live indexing watch (React's useFileIndexingWatch on the search
    // page): the SSE over the visible ids' scope; the file.status events
    // merge last-writer-wins and the rows repaint live.
    const statusWatch = state.searchPage?.statusWatch;
    if (statusWatch !== seen.statusWatch) {
      seen.statusWatch = statusWatch;
      reopenFileStatusWatch(statusWatch, interactions, presentComposed);
    }
    // The band's create-folder commit: createFolder under the drive root,
    // then the page refetches (React's dialog's refresh).
    const searchCreate = state.searchPage?.createCommitted;
    if (
      searchCreate?.name &&
      `${searchCreate.parentFileId}:${searchCreate.name}` !== seen.searchCreate
    ) {
      seen.searchCreate = `${searchCreate.parentFileId}:${searchCreate.name}`;
      void searchCreateFolder(searchCreate.parentFileId, searchCreate.name, interactions, presentComposed);
      return;
    }
    // The header's Start session: createAssistantSession with the uploads
    // root attached (the Drive slice's Start-session mapping).
    if (
      lastAction.startsWith("search-header-start-session:") &&
      lastAction !== seen.searchHeaderSession
    ) {
      seen.searchHeaderSession = lastAction;
      void searchStartSession(
        lastAction.slice("search-header-start-session:".length),
        interactions,
        presentComposed,
      );
      return;
    }
    // The results fetch trigger (React's performSearch parameters); the
    // dedup keys on the whole contract plus the seq, so a re-toggle or a
    // refresh retriggers while identical state stays quiet.
    const searchRequest = state.searchRequest;
    if (searchRequest && searchRequest.seq != null) {
      const key = [
        searchRequest.query,
        searchRequest.fileTypes,
        searchRequest.statuses,
        searchRequest.integrationId,
        searchRequest.offset,
        searchRequest.append,
        searchRequest.seq,
      ].join(":");
      if (key !== seen.searchRequest) {
        seen.searchRequest = key;
        void fetchSearchPage(searchRequest, interactions, presentComposed);
      }
    }
    // The typeahead's trigger rides the bridge's 300ms debounce (React's
    // own delay); a stale generation's response is discarded.
    const suggestionsRequest = state.searchSuggestionsRequest;
    if (suggestionsRequest && suggestionsRequest.seq != null) {
      const key = `${suggestionsRequest.query}:${suggestionsRequest.seq}`;
      if (key !== seen.searchSuggestions) {
        seen.searchSuggestions = key;
        if (searchSuggestionsTimer) clearTimeout(searchSuggestionsTimer);
        const generation = ++searchSuggestionsGeneration;
        searchSuggestionsTimer = setTimeout(() => {
          void fetchSearchSuggestions(
            suggestionsRequest.query,
            generation,
            interactions,
            presentComposed,
          );
        }, 300);
      }
    }
    // A chat-upload hit's open: the session lane the sidebar rows ride.
    const searchOpenSession = state.searchOpenSession;
    if (
      searchOpenSession?.sessionId &&
      `${searchOpenSession.sessionId}:${searchOpenSession.seq}` !==
        seen.searchOpenSession
    ) {
      seen.searchOpenSession = `${searchOpenSession.sessionId}:${searchOpenSession.seq}`;
      void openSession(searchOpenSession.sessionId);
    }
    // The row menu's actions — every item acts (the no-invert rule): the
    // menu's observable keys are the search-menu:<fileId>:<action> strings.
    if (
      lastAction.startsWith("search-menu:") &&
      lastAction !== seen.searchMenu
    ) {
      seen.searchMenu = lastAction;
      const searchRest = lastAction.slice("search-menu:".length);
      const searchSeparator = searchRest.lastIndexOf(":");
      const searchFileId = searchRest.slice(0, searchSeparator);
      const searchAction = searchRest.slice(searchSeparator + 1);
      if (searchAction === "Open in new tab") {
        stats().searchOpens = (stats().searchOpens ?? 0) + 1;
        globalThis.open(`/drive/${encodeURIComponent(searchFileId)}`, "_blank", "noopener");
      } else if (searchAction.startsWith("Open in ")) {
        const rows = Array.isArray(state.searchPage?.rows)
          ? state.searchPage.rows
          : [];
        const row = rows.find((entry) => entry.id === searchFileId);
        if (row?.sourceUrl) {
          stats().searchSourceOpens = (stats().searchSourceOpens ?? 0) + 1;
          globalThis.open(row.sourceUrl, "_blank", "noopener");
        }
      } else if (searchAction === "Download") {
        void searchDownload(searchFileId);
      } else if (searchAction === "Start session") {
        void searchStartSession(searchFileId, interactions, presentComposed);
      } else if (searchAction === "Index" || searchAction === "Relaunch") {
        void searchIndex(searchAction, searchFileId, interactions, presentComposed);
      } else if (searchAction === "Delete confirmed") {
        void searchDelete(searchFileId, interactions, presentComposed);
      }
    }
    // The row rename's commit — the invoker's renameFile, then the page
    // refetches (the optimistic paint stays local until the truth lands).
    const searchRename = state.searchPage?.renameCommitted;
    if (
      searchRename?.fileId &&
      searchRename.name &&
      `${searchRename.fileId}:${searchRename.name}` !== seen.searchRename
    ) {
      seen.searchRename = `${searchRename.fileId}:${searchRename.name}`;
      (async () => {
        const actions = await loadServerActions();
        if (!actions?.renameFile) {
          stats().searchSkipped = (stats().searchSkipped ?? 0) + 1;
          interactions.refresh_search();
          publish(interactions);
          return;
        }
        try {
          await actions.renameFile(searchRename.fileId, searchRename.name);
          stats().searchRenames = (stats().searchRenames ?? 0) + 1;
        } catch (error) {
          console.warn(`search rename failed: ${error}`);
          stats().errors += 1;
        }
        interactions.refresh_search();
        publish(interactions);
      })();
      return;
    }
    // The selection bar's delete confirm and Start session.
    if (
      lastAction === "search-bar-delete-confirmed" &&
      lastAction !== seen.searchBarDelete
    ) {
      seen.searchBarDelete = lastAction;
      const selected = Array.isArray(state.searchPage?.selected)
        ? state.searchPage.selected
        : [];
      void searchBarDelete(selected, interactions, presentComposed);
      return;
    }
    if (
      lastAction.startsWith("search-bar-start-session:") &&
      lastAction !== seen.searchBarSession
    ) {
      seen.searchBarSession = lastAction;
      const ids = lastAction
        .slice("search-bar-start-session:".length)
        .split(",")
        .filter(Boolean);
      void searchBarStartSession(ids, interactions, presentComposed);
      return;
    }
    if (
      lastAction.startsWith("search-bar-download:") &&
      lastAction !== seen.searchBarDownload
    ) {
      seen.searchBarDownload = lastAction;
      void searchDownload(lastAction.slice("search-bar-download:".length));
      return;
    }
    // Drive slice 1: the drive area's fetch trigger — the published
    // driveNav ({path, seq}, or {id, seq} for the resolve lane). The
    // dedup keys on path/id:seq, so a re-open or a re-tap retriggers the
    // fetch (the pdfRequest seq pattern); the closed area publishes null
    // and fetches nothing.
    const driveNav = state.driveNav;
    if (driveNav && driveNav.seq != null) {
      const key = `${driveNav.path ?? ""}:${driveNav.id ?? ""}:${driveNav.seq}`;
      if (key !== seen.driveNav) {
        seen.driveNav = key;
        void fetchDriveDirectory(driveNav, interactions, presentComposed);
      }
    }
    // Drive slice 2: the row menu's actions — every item acts (the
    // no-inert rule), and every mutation refetches the current directory
    // page so the paint returns to the truth. The menu's own observable
    // keys are the state's drive-menu:<fileId>:<action> strings.
    const menuAction = String(state.lastAction ?? "");
    if (menuAction.startsWith("drive-menu:") && menuAction !== seen.driveMenu) {
      seen.driveMenu = menuAction;
      const fileId = menuAction.slice("drive-menu:".length, menuAction.lastIndexOf(":"));
      const action = menuAction.slice(menuAction.lastIndexOf(":") + 1);
      if (action === "Download") {
        void driveDownload(fileId);
      } else if (action === "Start session") {
        void driveStartSession(fileId, interactions, presentComposed);
      } else if (action === "Index") {
        void driveIndexDocument(fileId, interactions, presentComposed);
      } else if (action === "Relaunch") {
        void driveRelaunchIndexing(fileId, interactions, presentComposed);
      } else if (action === "Delete confirmed") {
        void driveDelete(fileId, interactions, presentComposed);
      } else if (action.startsWith("Open in ")) {
        const rows = Array.isArray(state.driveRows) ? state.driveRows : [];
        const row = rows.find((entry) => entry.id === fileId);
        if (row?.sourceUrl) {
          stats().driveSourceOpens = (stats().driveSourceOpens ?? 0) + 1;
          globalThis.open(row.sourceUrl, "_blank", "noopener");
        }
      }
    }
    // Drive slice 2: the rename commit — the one-shot observable calls
    // actions.renameFile and refetches (the optimistic paint stays local
    // until the truth lands).
    const renameCommit = state.driveRenameCommitted;
    if (
      renameCommit?.fileId &&
      renameCommit.name &&
      `${renameCommit.fileId}:${renameCommit.name}` !== seen.driveRename
    ) {
      seen.driveRename = `${renameCommit.fileId}:${renameCommit.name}`;
      void driveRename(
        renameCommit.fileId,
        renameCommit.name,
        interactions,
        presentComposed,
      );
    }
    // Drive slice 3: the move picker's own browse — the published
    // driveMove.nav trigger ({path|id, projectId?, seq}), the resolve
    // lane scoped when a project root is in play.
    const moveState = state.driveMove;
    if (moveState?.nav && moveState.nav.seq != null) {
      const nav = moveState.nav;
      const key = `${nav.path ?? ""}:${nav.id ?? ""}:${nav.projectId ?? ""}:${nav.seq}`;
      if (key !== seen.moveNav) {
        seen.moveNav = key;
        void fetchMoveDirectory(nav, interactions, presentComposed);
      }
    }
    // The ensure lane: a project root the viewer never opened has no
    // folder yet — ensureProjectRootFolder creates it, then the picker
    // reads the new root in the project's namespace.
    const moveEnsureAction = String(state.lastAction ?? "");
    if (
      moveEnsureAction.startsWith("drive-move-ensure:") &&
      moveEnsureAction !== seen.moveEnsure
    ) {
      seen.moveEnsure = moveEnsureAction;
      void driveEnsureProjectRoot(
        moveEnsureAction.slice("drive-move-ensure:".length),
        interactions,
        presentComposed,
      );
    }
    // The create-folder lane: the one-shot capture commit dials
    // createFolder under the viewed folder and refetches the picker's
    // page (React's dialog auto-selects the new folder; the destination
    // follows the view here).
    const moveCreateState = state.driveMoveCreate;
    if (
      moveCreateState?.parentId &&
      moveCreateState.name &&
      `${moveCreateState.parentId}:${moveCreateState.name}` !== seen.moveCreate
    ) {
      seen.moveCreate = `${moveCreateState.parentId}:${moveCreateState.name}`;
      void driveCreateFolder(
        moveCreateState.parentId,
        moveCreateState.name,
        interactions,
        presentComposed,
      );
    }
    // The move commit lane: moveFiles with the item and the destination,
    // then the list refetches so the moved item leaves it.
    const moveCommitAction = String(state.lastAction ?? "");
    if (
      moveCommitAction.startsWith("drive-move-commit:") &&
      moveCommitAction !== seen.moveCommit
    ) {
      seen.moveCommit = moveCommitAction;
      const moveRest = moveCommitAction.slice("drive-move-commit:".length);
      const moveSeparator = moveRest.lastIndexOf(":");
      const moveFileId = moveRest.slice(0, moveSeparator);
      const moveDestination = moveRest.slice(moveSeparator + 1);
      void driveMoveCommit(moveFileId, moveDestination, interactions, presentComposed);
    }
    // Drive slice 3: the share panel's lanes — the read trigger, the
    // copy link, the role upsert, the revoke, the org scope save, and the
    // invite commit; every mutation refetches the info so the panel
    // returns to the truth (React's loadInfo rule).
    const share = state.driveShare;
    if (share?.readSeq != null && `${share.fileId}:${share.readSeq}` !== seen.shareRead) {
      seen.shareRead = `${share.fileId}:${share.readSeq}`;
      lastShareFileId = share.fileId;
      void fetchSharingInfo(share.fileId, interactions, presentComposed);
    }
    if (
      lastAction === "drive-share-copy-link" &&
      lastAction !== seen.shareCopy
    ) {
      seen.shareCopy = lastAction;
      void driveShareCopyLink(share?.copyLink ?? "");
    }
    if (
      lastAction.startsWith("drive-share-role:") &&
      lastAction !== seen.shareRole
    ) {
      seen.shareRole = lastAction;
      const shareRoleParts = lastAction.slice("drive-share-role:".length).split(":");
      void driveShareRole(shareRoleParts[0], shareRoleParts[1], interactions, presentComposed);
    }
    if (
      lastAction.startsWith("drive-share-remove:") &&
      lastAction !== seen.shareRemove
    ) {
      seen.shareRemove = lastAction;
      void driveShareRemove(
        lastAction.slice("drive-share-remove:".length),
        interactions,
        presentComposed,
      );
    }
    if (
      lastAction.startsWith("drive-share-org:") &&
      lastAction !== seen.shareOrg
    ) {
      seen.shareOrg = lastAction;
      void driveShareOrgScope(
        lastAction.slice("drive-share-org:".length),
        interactions,
        presentComposed,
      );
    }
    const shareInvite = state.shareInviteCommitted;
    if (
      shareInvite?.email &&
      `${shareInvite.email}:${shareInvite.access}` !== seen.shareInvite
    ) {
      seen.shareInvite = `${shareInvite.email}:${shareInvite.access}`;
      void driveShareInvite(
        shareInvite.email,
        shareInvite.access,
        interactions,
        presentComposed,
      );
    }
    // Drive slice 4: the drive search — the published draft debounces
    // (React's 300ms) into the /api/files/search read, the hits landing
    // in the wasm state's suggestions.
    const driveSearchState = state.driveSearch;
    const driveSearchDraft = driveSearchState ? String(driveSearchState.draft ?? "") : null;
    if (driveSearchDraft !== seen.driveSearchDraft) {
        seen.driveSearchDraft = driveSearchDraft;
        if (driveSearchTimer) clearTimeout(driveSearchTimer);
        if (driveSearchDraft && driveSearchDraft.trim().length > 0) {
            const generation = ++driveSearchGeneration;
            driveSearchTimer = setTimeout(() => {
                void fetchDriveSearch(driveSearchDraft, generation, interactions, presentComposed);
            }, 300);
        }
    }
    // Drive slice 6: the selection bar's bulk actions — the confirmed
    // delete dials the delete action per id (React's Promise.all rule),
    // Start session creates with every selected id attached, and the
    // picker opens carrying the selection (the state's own arm). The list
    // refetches after the deletes.
    if (
      lastAction.startsWith("drive-bar-delete:") &&
      lastAction !== seen.driveBarDelete
    ) {
      seen.driveBarDelete = lastAction;
      void driveBarDelete(
        lastAction.slice("drive-bar-delete:".length).split(","),
        interactions,
        presentComposed,
      );
    }
    if (
      lastAction.startsWith("drive-bar-session:") &&
      lastAction !== seen.driveBarSession
    ) {
      seen.driveBarSession = lastAction;
      void driveBarSession(
        lastAction.slice("drive-bar-session:".length).split(","),
        interactions,
        presentComposed,
      );
    }
    // Drive slice 7: the header menu's actions — the create capture's
    // commit dials createFolder under the viewed folder and refetches,
    // Start session creates with the folder attached (the bridge's
    // create-and-bind, the row-menu lane's own shape).
    const driveCreateState = state.driveCreateCommitted;
    if (
      driveCreateState?.name &&
      `${driveCreateState.parentId ?? ""}:${driveCreateState.name}` !==
        seen.driveCreate
    ) {
      seen.driveCreate = `${driveCreateState.parentId ?? ""}:${driveCreateState.name}`;
      void driveHeaderCreateFolder(
        driveCreateState.parentId ?? null,
        driveCreateState.name,
        interactions,
        presentComposed,
      );
    }
    if (
      lastAction.startsWith("drive-header-session:") &&
      lastAction !== seen.driveHeaderSession
    ) {
      seen.driveHeaderSession = lastAction;
      void driveHeaderSession(
        lastAction.slice("drive-header-session:".length),
        interactions,
        presentComposed,
      );
    }
    // Drive slice 8: the invite typeahead — the published invite draft
    // (≥ the search floor) debounces into the organization people search,
    // the matches landing in the panel's suggestions.
    const inviteDraft = share ? String(share.invite ?? "") : null;
    if (inviteDraft !== seen.inviteDraft) {
        seen.inviteDraft = inviteDraft;
        if (inviteTimer) clearTimeout(inviteTimer);
        if (inviteDraft && inviteDraft.trim().length >= 3 && inviteDraft.includes("@")) {
            const generation = ++inviteGeneration;
            inviteTimer = setTimeout(() => {
                void fetchInviteSuggestions(inviteDraft.trim(), generation, interactions, presentComposed);
            }, 300);
        }
    }
    // Drive slice 9: the header's Add files intent — the bridge's own
    // multi-file input opens (raw File objects, the upload lane's bytes
    // source; the chat's image input stays data-URL-scoped).
    if (
      lastAction === "drive-header-upload" &&
      lastAction !== seen.driveHeaderUpload
    ) {
      seen.driveHeaderUpload = lastAction;
      driveUploadInput(interactions, presentComposed);
    }
    // Projects slice 1: entering the projects screen fetches the scanned
    // list (the fresh truth on every entry, like the list-watch's
    // reseed); the screen opens list-first, the paint follows the data.
    if (state.screen !== seen.screen) {
      const enteredProjects =
        state.screen === "projects" && seen.screen !== "projects";
      const enteredOnboarding =
        state.screen === "onboarding" && seen.screen !== "onboarding";
      const enteredAdmin =
        state.screen === "admin" && seen.screen !== "admin";
      seen.screen = state.screen;
      if (enteredProjects) {
        stats().projectsFetches = (stats().projectsFetches ?? 0) + 1;
        void fetchProjects(interactions, presentComposed);
      }
      if (enteredOnboarding) {
        stats().onboardingFetches = (stats().onboardingFetches ?? 0) + 1;
        void fetchGettingStartedSettings(interactions, presentComposed);
      }
      // Admin parity (LPM-15): entering the admin surface fetches the
      // /admin Overview's server-rendered page (the fresh truth on every
      // entry, the projects precedent); the cards paint when it lands.
      if (enteredAdmin) {
        stats().adminFetches = (stats().adminFetches ?? 0) + 1;
        void fetchAdminOverview(interactions, presentComposed);
      }
    }
    // Projects slice 1: a tapped project row fetches its detail — the
    // detail screen opens when the data lands (apply_project_detail
    // drives the transition).
    const projectRow = state.selection?.["project-row"];
    if (
      state.screen === "projects" &&
      projectRow !== undefined &&
      projectRow !== null &&
      projectRow !== seen.projectRow
    ) {
      seen.projectRow = projectRow;
      const projectId = state.selectedProjectId;
      if (projectId) {
        stats().projectDetailFetches = (stats().projectDetailFetches ?? 0) + 1;
        void fetchProjectDetail(projectId, interactions, presentComposed);
      }
    }
    // Projects slice 2: a tapped project-session row opens its session —
    // the same open-session flow the sidebar rows ride (the transcript
    // paints, the watch streams), now scoped by the project detail.
    const projectSessionId = state.selectedProjectSessionId;
    if (projectSessionId && projectSessionId !== seen.projectSession) {
      seen.projectSession = projectSessionId;
      stats().projectSessionOpens = (stats().projectSessionOpens ?? 0) + 1;
      void openSession(projectSessionId);
    }
    // Projects slice 1: the create capture's one-shot commit — the
    // committed name creates the project (the React create action's
    // payload), and Projects slice 5 mirrors React's post-create
    // redirect: the fresh list adopts first (the region label's source of
    // truth), then the created project opens its detail by id and its
    // sessions fetch.
    if (
      state.projectCreateCommitted &&
      state.projectCreateCommitted !== seen.projectCreateCommit
    ) {
      seen.projectCreateCommit = state.projectCreateCommitted;
      stats().projectCreates = (stats().projectCreates ?? 0) + 1;
      (async () => {
        const actions = await loadServerActions();
        if (!actions?.createProject) {
          stats().projectCreatesSkipped = (stats().projectCreatesSkipped ?? 0) + 1;
          return;
        }
        try {
          const created = await actions.createProject({
            name: state.projectCreateCommitted,
          });
          stats().projectCreatesOk = (stats().projectCreatesOk ?? 0) + 1;
          const newId = created?.id;
          // Projects second pass: React's wizard second step — the
          // carried files MOVE into the created project's root folder
          // (the wizard's own move classification rode the bar's gate:
          // every carried id qualified). A failed step degrades to
          // React's filesFailed path: the project IS created and the
          // redirect still happens.
          const carriedFiles = Array.isArray(state.projectCreateFiles)
            ? state.projectCreateFiles.filter(
                (id) => typeof id === "string" && id.length > 0,
              )
            : [];
          if (newId && carriedFiles.length > 0) {
            const moved = await createProjectFilesStep(
              newId,
              carriedFiles,
              actions,
            );
            if (!moved) {
              stats().projectCreateFilesFailed =
                (stats().projectCreateFilesFailed ?? 0) + 1;
            }
          }
          if (newId) {
            await fetchProjects(interactions, presentComposed);
            if (interactions.open_project_detail(newId)) {
              await presentComposed();
              void fetchProjectDetail(newId, interactions, presentComposed);
            }
          } else {
            void fetchProjects(interactions, presentComposed);
          }
        } catch (error) {
          console.warn(`create project via server action failed: ${error}`);
          stats().errors += 1;
          void fetchProjects(interactions, presentComposed);
        }
      })();
    }
    // Workflows parity: the confirmed delete — the one-shot
    // workflowDeleteCommitted observable calls deleteWorkflow (the
    // React table's Delete rides the same deleteAssistantAction) and
    // the authoritative refetch repaints; a missing invoker or a
    // failed call skips the vanish (the row stays until the truth
    // lands). The wasm state consumes the observable on the next list
    // adopt either way.
    const deleteCommit = state.workflowDeleteCommitted;
    if (deleteCommit && deleteCommit !== seen.workflowDelete) {
      seen.workflowDelete = deleteCommit;
      stats().workflowDeletes = (stats().workflowDeletes ?? 0) + 1;
      (async () => {
        const actions = await loadServerActions();
        if (!actions?.deleteWorkflow) {
          stats().workflowDeletesSkipped = (stats().workflowDeletesSkipped ?? 0) + 1;
          void fetchWorkflows(interactions, presentComposed);
          return;
        }
        try {
          await actions.deleteWorkflow(deleteCommit);
          stats().workflowDeletesOk = (stats().workflowDeletesOk ?? 0) + 1;
        } catch (error) {
          console.warn(`delete workflow via invoker failed: ${error}`);
          stats().errors += 1;
        }
        void fetchWorkflows(interactions, presentComposed);
      })();
    }

    // Developer parity: entering the dev screen fetches the /dev
    // landing's scan — the cards' counts ride the page's own render
    // (the fresh truth on every entry, like the projects entry);
    // leaving the screen resets the watch so a return refetches too.
    if (state.screen === "dev" && seen.devScreen !== "dev") {
      seen.devScreen = "dev";
      void fetchDevPageData(interactions, presentComposed);
    } else if (state.screen !== "dev" && seen.devScreen !== null) {
      seen.devScreen = null;
    }
    // Workflows parity: the gallery tab's activation fetches the seeded
    // templates (the cards' content and their same-origin catalog
    // images); every tab-(re)open refetches (the React page refetches on
    // navigation); leaving the tab or the screen resets the watch so a
    // return refetches too.
    if (
      state.screen === "workflows" &&
      state.workflowsVisibility === "nomic" &&
      seen.workflowsGalleryTab !== "nomic"
    ) {
      seen.workflowsGalleryTab = "nomic";
      void fetchNomicWorkflows(interactions, presentComposed, insertImageAsset);
    } else if (
      (state.screen !== "workflows" ||
        state.workflowsVisibility !== "nomic") &&
      seen.workflowsGalleryTab !== null
    ) {
      seen.workflowsGalleryTab = null;
    }

    // Workflows parity: opening the workflows screen fetches the scanned
    // list — the rows feed the wasm state's apply_workflows_page_data
    // and the paint follows. Every (re)open refetches (the React page
    // refetches on navigation); leaving the screen resets the watch so
    // a return refetches too.
    if (state.screen === "workflows" && seen.workflowsScreen !== "workflows") {
      seen.workflowsScreen = "workflows";
      void fetchWorkflows(interactions, presentComposed);
    } else if (state.screen !== "workflows" && seen.workflowsScreen !== null) {
      seen.workflowsScreen = null;
    }

    // Workflows parity: the archived browse mode loads its list lazily —
    // every mode-on (re)fetches (React's hook revalidates per enable);
    // leaving the mode resets the watch.
    if (
      state.workflowsArchivedView === true &&
      seen.workflowsArchivedView !== true
    ) {
      seen.workflowsArchivedView = true;
      void fetchArchivedWorkflows(interactions, presentComposed);
    } else if (
      state.workflowsArchivedView !== true &&
      seen.workflowsArchivedView !== null
    ) {
      seen.workflowsArchivedView = null;
    }

    // Codes parity: the /codes destination's fetches ride the screen and
    // page watches — the destination opens the explorer page's scan
    // (React's /codes route data), the layout's tab switches fetch their
    // own routes' scans, and a selection request refetches the explorer
    // with the URL params (React's router.push flow: the server re-runs
    // the agent's search and the adopt replaces the optimistic selection
    // with the server's own truth).
    if (state.screen === "codes") {
      const page = state.codes?.page ?? "explorer";
      const request = state.codes?.explorer?.selectionRequest ?? null;
      const requestSeq = request?.seq ?? null;
      if (seen.codesScreen !== "codes" || seen.codesPage !== page) {
        seen.codesScreen = "codes";
        seen.codesPage = page;
        if (page === "documents") {
          void fetchCodesDocumentsPage(interactions, presentComposed);
        } else if (page === "model-codes") {
          void fetchCodesModelCodesPage(interactions, presentComposed);
        } else if (requestSeq !== null && requestSeq !== seen.codesSelectionSeq) {
          seen.codesSelectionSeq = requestSeq;
          void fetchCodesExplorerPage(request, interactions, presentComposed);
        } else {
          void fetchCodesExplorerPage(null, interactions, presentComposed);
        }
      } else if (requestSeq !== null && requestSeq !== seen.codesSelectionSeq) {
        seen.codesSelectionSeq = requestSeq;
        void fetchCodesExplorerPage(request, interactions, presentComposed);
      }
      // The Copy affordance's one-shot: the clipboard payload is the
      // published docs JSON (React's navigator.clipboard.writeText).
      const copySeq = state.codes?.modelCodes?.copySeq ?? null;
      if (copySeq !== null && copySeq !== seen.codesCopySeq) {
        seen.codesCopySeq = copySeq;
        const payload = state.codes?.modelCodes?.processedJson;
        if (typeof payload === "string") {
          void (async () => {
            try {
              await navigator.clipboard.writeText(payload);
              stats().codesCopies = (stats().codesCopies ?? 0) + 1;
            } catch {
              stats().errors += 1;
            }
          })();
        }
      }
    } else if (seen.codesScreen !== null) {
      seen.codesScreen = null;
      seen.codesPage = null;
      seen.codesSelectionSeq = null;
      seen.codesCopySeq = null;
    }

    // Workflows parity: the confirmed unarchive — the one-shot
    // workflowUnarchiveCommitted observable calls unarchiveWorkflow (no
    // dialog in React) and refetches BOTH lists (the archived cache
    // drops the row; the active list regains it). A missing invoker
    // still refetches; the wasm state consumes the observable on the
    // next archived adopt either way.
    const unarchiveCommit = state.workflowUnarchiveCommitted;
    if (unarchiveCommit && unarchiveCommit !== seen.workflowUnarchive) {
      seen.workflowUnarchive = unarchiveCommit;
      stats().workflowUnarchives = (stats().workflowUnarchives ?? 0) + 1;
      (async () => {
        const actions = await loadServerActions();
        if (!actions?.unarchiveWorkflow) {
          stats().workflowUnarchivesSkipped =
            (stats().workflowUnarchivesSkipped ?? 0) + 1;
        } else {
          try {
            await actions.unarchiveWorkflow(unarchiveCommit);
            stats().workflowUnarchivesOk =
              (stats().workflowUnarchivesOk ?? 0) + 1;
          } catch (error) {
            console.warn(`unarchive workflow via invoker failed: ${error}`);
            stats().errors += 1;
          }
        }
        void fetchArchivedWorkflows(interactions, presentComposed);
        void fetchWorkflows(interactions, presentComposed);
      })();
    }

    // Settings parity: entering the settings area fetches the open page's
    // scan (the fresh truth on every entry, like the projects list); the
    // page switches fetch their pages (React's per-route data). Leaving
    // resets the watches so a return refetches too.
    if (state.screen === "settings" && seen.settingsScreen !== "settings") {
      seen.settingsScreen = "settings";
      seen.settingsPage = null;
      seen.settingsUsagePreset = null;
      void fetchSettingsPage(
        String(state.settings?.page ?? "overview"),
        interactions,
        presentComposed,
      );
      void feedSettingsIdentity(interactions);
      feedSettingsAppearance(interactions);
      presentComposed();
    } else if (
      state.screen !== "settings" &&
      seen.settingsScreen !== null
    ) {
      seen.settingsScreen = null;
      seen.settingsPage = null;
      seen.settingsUsagePreset = null;
    }
    // The rail's page switch (and the overview cards' route links) refetch
    // the destination page's scan.
    if (
      state.screen === "settings" &&
      lastAction.startsWith("settings-page:") &&
      lastAction !== seen.settingsPage
    ) {
      seen.settingsPage = lastAction;
      void fetchSettingsPage(
        lastAction.slice("settings-page:".length),
        interactions,
        presentComposed,
      );
    }
    // The usage preset chip republishes the preset first (the wasm state's
    // optimistic ?range=) and the refetch rides it.
    if (
      state.screen === "settings" &&
      lastAction.startsWith("settings-usage-preset:") &&
      lastAction !== seen.settingsUsagePreset
    ) {
      seen.settingsUsagePreset = lastAction;
      void fetchSettingsPage("usage", interactions, presentComposed);
    }
    // The email preference's optimistic flip commits: the one-shot invokes
    // setEmailPreference and the refetch's truth lands after (React's
    // optimistic + revert shape — a failed write still refetches).
    const emailCommit = state.settings?.emailCommitted;
    if (emailCommit && emailCommit !== seen.settingsEmailCommit) {
      seen.settingsEmailCommit = JSON.stringify(emailCommit);
      stats().settingsEmailWrites = (stats().settingsEmailWrites ?? 0) + 1;
      (async () => {
        const actions = await loadServerActions();
        if (!actions) {
          stats().settingsEmailSkipped = (stats().settingsEmailSkipped ?? 0) + 1;
          return;
        }
        try {
          await actions.invoke("setEmailPreference", {
            group: emailCommit.group,
            enabled: emailCommit.enabled,
          });
          stats().settingsEmailOk = (stats().settingsEmailOk ?? 0) + 1;
        } catch (error) {
          console.warn(`set email preference via invoker failed: ${error}`);
          stats().errors += 1;
        }
        void fetchSettingsPage("notifications", interactions, presentComposed);
      })();
    }
    // The confirmed reset commits: the one-shot invokes
    // resetGettingStartedProgress and the returned shape is the truth the
    // page adopts (React's handleReset sets settings from the action).
    const resetCommit = state.settings?.onboardingResetCommitted;
    if (resetCommit && resetCommit !== seen.settingsResetCommit) {
      seen.settingsResetCommit = JSON.stringify(resetCommit);
      stats().settingsResets = (stats().settingsResets ?? 0) + 1;
      (async () => {
        const actions = await loadServerActions();
        if (!actions) {
          stats().settingsResetSkipped = (stats().settingsResetSkipped ?? 0) + 1;
          return;
        }
        try {
          const next = await actions.invoke("resetGettingStartedProgress", {});
          interactions.apply_settings_onboarding(JSON.stringify(next));
          stats().settingsResetOk = (stats().settingsResetOk ?? 0) + 1;
          await presentComposed();
        } catch (error) {
          console.warn(`reset getting started via invoker failed: ${error}`);
          stats().errors += 1;
        }
      })();
    }

    // The General page's appearance writes: the theme pick and the guide
    // sidebar's switch publish their observables and the bridge binds
    // them to the same localStorage keys React does (next-themes' theme,
    // readShowGuideInSidebar's key + the visibility event).
    if (
      lastAction.startsWith("settings-theme:") &&
      lastAction !== seen.settingsTheme
    ) {
      seen.settingsTheme = lastAction;
      const theme = lastAction.slice("settings-theme:".length);
      if (theme === "light" || theme === "dark" || theme === "system") {
        try {
          globalThis.localStorage.setItem("theme", theme);
        } catch {
          stats().errors += 1;
        }
      }
    }
    if (
      lastAction.startsWith("settings-guide-sidebar:") &&
      lastAction !== seen.settingsGuideSidebar
    ) {
      seen.settingsGuideSidebar = lastAction;
      const shown = lastAction.endsWith(":true");
      try {
        globalThis.localStorage.setItem(
          "getting-started-sidebar-visible",
          String(shown),
        );
        globalThis.dispatchEvent(
          new Event("getting-started-sidebar-visible-change"),
        );
      } catch {
        stats().errors += 1;
      }
    }
    // The General page's Log out ghost: the same sign-out POST the
    // hamburger's menu item rides (the reload ends the wasm session).
    if (lastAction.startsWith("settings-log-out:") && lastAction !== seen.settingsLogOut) {
      seen.settingsLogOut = lastAction;
      void signOut();
    }

    // The onboarding page's Open guide: the one-shot ensures the guide is
    // enabled (React's handleOpenGuide invokes setGettingStartedEnabled
    // when the scanned settings say disabled, adopting the returned
    // shape), then opens the guide. The shell does not rebuild the
    // onboarding checklist screen (the parity-onboarding lane's surface):
    // the guide opens in a new tab, the pdf-open-full precedent — the
    // shell's session keeps running behind it.
    const guideOpen = state.settings?.guideOpenCommitted;
    if (guideOpen && guideOpen !== seen.settingsGuideOpen) {
      seen.settingsGuideOpen = JSON.stringify(guideOpen);
      stats().settingsGuideOpens = (stats().settingsGuideOpens ?? 0) + 1;
      (async () => {
        const actions = await loadServerActions();
        const enabled = readState()?.settings?.onboarding?.enabled;
        if (!enabled && actions) {
          try {
            const next = await actions.invoke("setGettingStartedEnabled", {
              enabled: true,
            });
            interactions.apply_settings_onboarding(JSON.stringify(next));
            stats().settingsGuideEnables =
              (stats().settingsGuideEnables ?? 0) + 1;
            await presentComposed();
          } catch (error) {
            console.warn(`enable getting started via invoker failed: ${error}`);
            stats().errors += 1;
          }
        }
        globalThis.open("/onboarding", "_blank", "noopener");
      })();
    }

    // A pending followup flushes the moment the turn ends.
    const live =
      state.sessionStatus === "waiting" ||
      state.sessionStatus === "running" ||
      state.sessionStatus === "awaiting_tool";
    if (!live) flushPendingFollowup();

    // ── Parse parity: the playground's observers ──
    // The upload intent: the drop zone's tap opens the bridge's own
    // parse input (the accepted types ride the input; the bytes flow
    // through the same multipart protocol the drive lane ships).
    if (lastAction === "parse-upload-intent" && lastAction !== seen.parseUploadIntent) {
      seen.parseUploadIntent = lastAction;
      openParseUploadInput();
    }
    // The admin JSON upload intent (the Load-Parse-Result panel's
    // button).
    if (lastAction === "parse-json-upload-intent" && lastAction !== seen.parseJsonIntent) {
      seen.parseJsonIntent = lastAction;
      openParseJsonInput();
    }
    // The start request: the SSE POST lane (deduped on fileVersionId:seq
    // — a re-tap of Start Parse retriggers; a re-present of the same
    // request does not).
    const parseRequest = state.parse?.parseRequest;
    if (parseRequest?.fileVersionId) {
      const requestKey = `${parseRequest.fileVersionId}:${parseRequest.seq}`;
      if (requestKey !== seen.parseRequest) {
        seen.parseRequest = requestKey;
        void runParse(parseRequest, interactions, presentComposed);
      }
    }
    // The stop: React's abort — the in-flight controller cancels (the
    // wasm state already reset; the aborted fetch surfaces nothing).
    if (lastAction === "parse-stop" && lastAction !== seen.parseStop) {
      seen.parseStop = lastAction;
      if (parseAbort) {
        parseAbort.abort();
        parseAbort = null;
      }
    }
    // The copy payload: the composed text reaches the clipboard (the
    // success toast already painted in the wasm state).
    const parseCopy = state.parse?.parseCopy;
    if (parseCopy && parseCopy.seq != null && parseCopy.seq !== seen.parseCopy) {
      seen.parseCopy = parseCopy.seq;
      void writeParseCopy(parseCopy.text);
    }
    // The example load: the remote document + the precomputed result.
    const parseExample = state.parse?.parseExample;
    if (parseExample && parseExample.seq != null && parseExample.seq !== seen.parseExample) {
      seen.parseExample = parseExample.seq;
      void loadParseExample(parseExample.exampleId, interactions, presentComposed);
    }
    // Slice 7 (the viewer): the document landing's one-shot — the first
    // render window rides the pdf lane's render route keyed to the
    // parse document's file version id (deduped on fileVersionId:seq; a
    // fresh upload is a fresh version).
    const parsePagesRequest = state.parse?.parsePagesRequest;
    if (parsePagesRequest?.fileVersionId && parsePagesRequest.seq != null) {
      const pagesKey = `${parsePagesRequest.fileVersionId}:${parsePagesRequest.seq}`;
      if (pagesKey !== seen.parsePagesRequest) {
        seen.parsePagesRequest = pagesKey;
        void fetchParseViewerPages(
          parsePagesRequest.fileVersionId,
          interactions,
          presentComposed,
          insertImageAsset,
        );
      }
    }
    // The viewer's lazy top-up: the center page moved (the wheel or the
    // selection sync) — keep [center-2, center+3] rasterized (the
    // ensure rule, deduped per version:center; skipped until the first
    // window's rows land — the pages list is the truth it tops up
    // from).
    const parseViewer = state.parse?.viewer;
    const parseVersion = state.parse?.fileVersionId;
    if (
      parseViewer?.center != null &&
      parseVersion &&
      Array.isArray(parseViewer.pages) &&
      parseViewer.pages.length > 0
    ) {
      const ensureKey = `${parseVersion}:${parseViewer.center}`;
      if (ensureKey !== seen.parseViewerEnsure) {
        seen.parseViewerEnsure = ensureKey;
        void ensureParseViewerPages(
          parseVersion,
          Number(parseViewer.center),
          parseViewer.pages,
          interactions,
          presentComposed,
          insertImageAsset,
        );
      }
    }
  }, 200);
}

// ── Settings parity: the /settings pages' wiring (LPM-14) ───────────────────
// The settings area reads its drive-next page scans through the invoker
// (getNomicSettingsOverview / getNomicNotificationPreferences /
// getNomicOnboardingSettings / getNomicMcpCatalog / getNomicIntegrationsPage
// / getNomicUsagePage) and feeds the wasm state's apply_settings_* dials;
// the write lanes invoke setEmailPreference / resetGettingStartedProgress
// (the one-shot observables' consumers). Soft-degrading like every lane: a
// missing invoker or a failed scan leaves the painted surface alive.
const SETTINGS_PAGE_ACTIONS = {
  overview: "getNomicSettingsOverview",
  notifications: "getNomicNotificationPreferences",
  onboarding: "getNomicOnboardingSettings",
  mcps: "getNomicMcpCatalog",
  integrations: "getNomicIntegrationsPage",
  usage: "getNomicUsagePage",
};

export async function fetchSettingsPage(page, interactions, presentComposed) {  presentComposed = makePresentComposed(interactions, presentComposed);
  const action = SETTINGS_PAGE_ACTIONS[page];
  if (!action) return;
  try {
    const actions = await loadServerActions();
    if (!actions?.[action]) {
      stats().settingsSkipped = (stats().settingsSkipped ?? 0) + 1;
      return;
    }
    let data;
    if (page === "usage") {
      // The preset rides the scan's URL (?range=) exactly as React's own
      // links do — the wasm state's optimistic preset is the source.
      let preset = "30d";
      try {
        preset =
          JSON.parse(interactions.ui_state_json()).settings?.usage?.preset ||
          "30d";
      } catch {
        // The state read never blocks the scan (the default answers).
      }
      data = await actions.getNomicUsagePage(preset);
    } else if (page === "overview") {
      data = await actions.getNomicSettingsOverview();
    } else if (page === "notifications") {
      data = await actions.getNomicNotificationPreferences();
    } else if (page === "onboarding") {
      data = await actions.getNomicOnboardingSettings();
    } else if (page === "mcps") {
      data = await actions.getNomicMcpCatalog();
    } else {
      data = await actions.getNomicIntegrationsPage();
    }
    if (data == null) {
      stats().settingsSkipped = (stats().settingsSkipped ?? 0) + 1;
      return;
    }
    stats().settingsFetches = (stats().settingsFetches ?? 0) + 1;
    // The dials name themselves literally (the seam gate reads the call
    // sites) — each page's scan adopts through its own dial.
    let adopted = 0;
    if (page === "overview") {
      adopted = interactions.apply_settings_overview(JSON.stringify(data));
    } else if (page === "notifications") {
      adopted = interactions.apply_settings_notifications(JSON.stringify(data));
    } else if (page === "onboarding") {
      adopted = interactions.apply_settings_onboarding(JSON.stringify(data));
    } else if (page === "mcps") {
      adopted = interactions.apply_settings_mcp_catalog(JSON.stringify(data));
    } else if (page === "integrations") {
      adopted = interactions.apply_settings_integrations(JSON.stringify(data));
    } else {
      adopted = interactions.apply_settings_usage(JSON.stringify(data));
    }
    if (adopted > 0) {
      await presentComposed();
    } else {
      publish(interactions);
    }
  } catch (error) {
    console.warn(`settings scan failed: ${error}`);
    stats().errors += 1;
  }
}

// The General page's identity lane: the /api/docs-session read (the
// greeting lane's own endpoint — React's ProfileCard rides the client
// auth context, whose shell equivalent this is) feeds the wasm state's
// set_profile_identity. Soft-degrading: a failed read leaves the card's
// Loading… state alive.
export async function feedSettingsIdentity(interactions) {
  try {
    const response = await fetch("/api/docs-session", {
      credentials: "same-origin",
    });
    if (!response.ok) {
      stats().settingsIdentitySkipped =
        (stats().settingsIdentitySkipped ?? 0) + 1;
      return;
    }
    const docs = await response.json();
    interactions.set_profile_identity(
      String(docs?.name ?? ""),
      String(docs?.email ?? ""),
    );
    stats().settingsIdentityFeeds = (stats().settingsIdentityFeeds ?? 0) + 1;
  } catch (error) {
    console.warn(`settings identity feed failed: ${error}`);
    stats().errors += 1;
  }
}

// The appearance boot feed: the localStorage keys React binds adopt into
// the wasm state before the page's first paint — the theme (next-themes'
// `theme` key; anything unpersisted answers system) and the getting
// started guide's sidebar visibility (readShowGuideInSidebar's exact
// semantics: the absent key defaults ON and writes 'true' back).
export function feedSettingsAppearance(interactions) {
  try {
    const stored = globalThis.localStorage.getItem("theme");
    interactions.set_settings_theme(
      stored === "light" || stored === "dark" || stored === "system"
        ? stored
        : "system",
    );
    let shown = globalThis.localStorage.getItem(
      "getting-started-sidebar-visible",
    );
    if (shown === null) {
      globalThis.localStorage.setItem("getting-started-sidebar-visible", "true");
      shown = "true";
    }
    interactions.set_settings_guide_sidebar(shown !== "false");
  } catch (error) {
    console.warn(`settings appearance feed failed: ${error}`);
    stats().errors += 1;
  }
}

// ── Global-search parity: the /search page's reads ──────────────────────────
// The same-origin /api/files/search read React's SearchResults and
// FileSearchBar drive (the results page at React's page size 20, the
// typeahead at its limit 10).

const SEARCH_PAGE_SIZE = 20;
const SEARCH_SUGGESTIONS_LIMIT = 10;
let searchSuggestionsTimer = null;
let searchSuggestionsGeneration = 0;

const PALETTE_DEBOUNCE_MS = 250;
const PALETTE_RESULT_LIMIT = 10;
let paletteTimer = null;
let paletteGeneration = 0;
let fileStatusWatch = null;

/** The ⌘K palette's read: React's GlobalFileSearchDialog — the debounced
 * limit-10, query-only read; a stale generation's response is discarded. */
async function fetchPaletteResults(query, generation, interactions, presentComposed) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  try {
    const params = new URLSearchParams({
      query,
      limit: String(PALETTE_RESULT_LIMIT),
    });
    const response = await fetch(`/api/files/search?${params.toString()}`, {
      credentials: "same-origin",
    });
    if (generation !== paletteGeneration) return;
    if (response.status === 401) {
      reAuth();
      return;
    }
    if (!response.ok) {
      stats().errors += 1;
      interactions.palette_fetch_failed();
      publish(interactions);
      return;
    }
    const data = await response.json();
    stats().paletteSearches = (stats().paletteSearches ?? 0) + 1;
    interactions.apply_palette_results(JSON.stringify(data), Date.now());
    await presentComposed();
  } catch (error) {
    console.warn(`file palette failed: ${error}`);
    stats().errors += 1;
    interactions.palette_fetch_failed();
    publish(interactions);
  }
}

/** The live indexing watch (React's useFileIndexingWatch): the SSE over
 * the visible ids' scope; each file.status envelope merges
 * last-writer-wins and the rows repaint. A null scope closes the stream. */
function reopenFileStatusWatch(scope, interactions, presentComposed) {
  if (fileStatusWatch) {
    fileStatusWatch.close();
    fileStatusWatch = null;
  }
  if (!scope) return;
  try {
    const source = new EventSource(
      `/api/files/watch?ids=${encodeURIComponent(scope)}`,
    );
    source.addEventListener("file.status", (event) => {
      try {
        const envelope = JSON.parse(event.data);
        interactions.apply_search_status_envelope(JSON.stringify(envelope));
        presentComposed();
      } catch {
        // Ignore malformed payloads (React's safeParse rule).
      }
    });
    source.onerror = () => {
      stats().errors += 1; // EventSource reconnects on its own.
    };
    fileStatusWatch = source;
    stats().statusWatches = (stats().statusWatches ?? 0) + 1;
  } catch (error) {
    console.warn(`file status watch failed: ${error}`);
    stats().errors += 1;
  }
}

/** The band's create-folder commit: createFolder under the drive root, then
 * the page refetches so the paint returns to the truth. */
async function searchCreateFolder(parentFileId, name, interactions, presentComposed) {
  try {
    const actions = await loadServerActions();
    if (!actions?.createFolder) {
      stats().searchSkipped = (stats().searchSkipped ?? 0) + 1;
      interactions.refresh_search();
      publish(interactions);
      return;
    }
    await actions.createFolder(parentFileId || null, name);
    stats().searchCreates = (stats().searchCreates ?? 0) + 1;
    interactions.refresh_search();
    publish(interactions);
  } catch (error) {
    console.warn(`search create folder failed: ${error}`);
    stats().errors += 1;
    interactions.refresh_search();
    publish(interactions);
  }
}

/** The results page's fetch: React's performSearch parameters — the empty
 * `query` is omitted (the API schema is min(1).optional(); `query=` 422s). */
async function fetchSearchPage(request, interactions, presentComposed) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  try {
    const params = new URLSearchParams({
      limit: String(SEARCH_PAGE_SIZE),
      offset: String(request.offset ?? 0),
    });
    if (request.query) params.set("query", request.query);
    if (request.fileTypes) params.set("fileTypes", request.fileTypes);
    if (request.statuses) params.set("statuses", request.statuses);
    // React's precedence: the resolved scope's integrationId rides the
    // request (the degraded rule — an unmatched slug or an absent set —
    // sends nothing).
    if (request.integrationId) params.append("integrationId", request.integrationId);
    const response = await fetch(`/api/files/search?${params.toString()}`, {
      credentials: "same-origin",
    });
    if (response.status === 401) {
      reAuth();
      return;
    }
    if (!response.ok) {
      stats().errors += 1;
      interactions.search_fetch_failed();
      publish(interactions);
      return;
    }
    const data = await response.json();
    stats().searches = (stats().searches ?? 0) + 1;
    interactions.apply_search_page(JSON.stringify(data), Date.now());
    // The loading/skeleton transitions matter even on an empty page: always
    // re-present.
    await presentComposed();
  } catch (error) {
    console.warn(`search page failed: ${error}`);
    stats().errors += 1;
    interactions.search_fetch_failed();
    publish(interactions);
  }
}

/** The typeahead's read (React's FileSearchBar debounce effect). */
async function fetchSearchSuggestions(query, generation, interactions, presentComposed) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  try {
    const params = new URLSearchParams({
      query,
      limit: String(SEARCH_SUGGESTIONS_LIMIT),
      includeBreadcrumbs: "true",
    });
    const response = await fetch(`/api/files/search?${params.toString()}`, {
      credentials: "same-origin",
    });
    if (generation !== searchSuggestionsGeneration) return;
    if (response.status === 401) {
      reAuth();
      return;
    }
    if (!response.ok) {
      stats().errors += 1;
      return;
    }
    const data = await response.json();
    stats().searchTypeahead = (stats().searchTypeahead ?? 0) + 1;
    interactions.apply_search_suggestions(JSON.stringify(data), Date.now());
    await presentComposed();
  } catch (error) {
    console.warn(`search suggestions failed: ${error}`);
    stats().errors += 1;
  }
}

// ── PDF viewer phase 3 (Lane A): the render-pages lane ──────────────────────
// The drive-next render route (POST /api/files/render-pages, #11357) is a
// PLAIN same-origin API route — no server action, no invoker. The document
// resolves through the file-info lane first (GET /api/file-info?fileId=…,
// the same read the invoker's phase-1 getFileVersionId makes): its
// fileVersion.id keys the render route, pageCount bounds the first page
// window, and view reports the permission the route gates on. The rasters
// are presigned S3 urls — cross-origin by design (the React app loads them
// the same way), never proxied through app state.
//
// Soft-degrading like every lane: a failed resolve or render leaves the
// painted surface alive, and the shared reAuth handles an expired session.

const PDF_PAGE_WINDOW = 20;

// One render window: POST the route for the page list at the dpi, adopt
// the results, bind the decoded rasters, and present. Shared by the
// first window (fetchPdfPages, 72dpi), the lazy-render ensure lane
// (the reader's window at the current zoom's dpi), and the parse
// viewer's windows (slice 7 — the parse dials adopt into the parse
// state instead of the pdf document; the stats counters stay the
// route's own shared keys).
async function renderPdfWindow(
  versionId,
  pages,
  dpi,
  interactions,
  presentComposed,
  insertImageAsset,
  dials,
  apiBase = "",
) {
  const adopt = dials?.adopt
    ?? ((id, json) => interactions.apply_render_pages(id, json));
  const bind = dials?.bind
    ?? ((id, page, synthetic, width, height, rasterDpi) =>
      interactions.bind_page_raster(id, page, synthetic, width, height, rasterDpi));
  // apiBase is "" in the app (same-origin); the standalone 2D viewer
  // names a backend origin when it serves split-origin. The default
  // call keeps the app's plain same-origin POST shape.
  const renderResponse = apiBase === ""
    ? await fetch("/api/files/render-pages", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ fileVersionId: versionId, pages, dpi, format: "jpg" }),
      })
    : await fetch(`${apiBase}/api/files/render-pages`, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ fileVersionId: versionId, pages, dpi, format: "jpg" }),
      });
  if (renderResponse.status === 401) {
    reAuth();
    return;
  }
  if (!renderResponse.ok) {
    stats().errors += 1;
    return;
  }
  const envelope = await renderResponse.json();
  stats().pdfFetches = (stats().pdfFetches ?? 0) + 1;
  const adopted = adopt(versionId, JSON.stringify(envelope));
  if (adopted > 0) {
    await presentComposed();
  } else {
    publish(interactions);
  }

  // The rasters: each rendered page's presigned url is fetched here
  // (credentials omitted — the url's own signature authenticates), the
  // bytes decode through the boot's asset seam, and the decoded raster
  // binds to its page so the paint emits the image node. A failed
  // raster leaves the placeholder card; a boot without the seam
  // degrades soft (the placeholders stay).
  if (typeof insertImageAsset !== "function") {
    return;
  }
  let bound = 0;
  const results = Array.isArray(envelope?.results) ? envelope.results : [];
  for (const result of results) {
    const page = Number(result?.page);
    const url = typeof result?.url === "string" ? result.url : "";
    const renderable =
      result?.status === "rendered" || result?.status === "cached";
    if (!Number.isInteger(page) || page < 1 || !renderable || !url) {
      continue;
    }
    try {
      const rasterResponse = await fetch(url, { credentials: "omit" });
      if (!rasterResponse.ok) {
        stats().pdfRasterFailures = (stats().pdfRasterFailures ?? 0) + 1;
        continue;
      }
      const bytes = await rasterResponse.arrayBuffer();
      const raster = await insertImageAsset(
        bytes,
        `pdf-${versionId}-${page}-r${dpi}`,
      );
      if (!raster) {
        stats().pdfRasterFailures = (stats().pdfRasterFailures ?? 0) + 1;
        continue;
      }
      bind(versionId, page, raster.synthetic, raster.width, raster.height, dpi);
      bound += 1;
    } catch (error) {
      console.warn(`pdf raster failed: ${error}`);
      stats().pdfRasterFailures = (stats().pdfRasterFailures ?? 0) + 1;
    }
  }
  stats().pdfRasters = (stats().pdfRasters ?? 0) + bound;
  if (bound > 0) {
    await presentComposed();
  } else {
    publish(interactions);
  }
}

// PDF viewer second pass: the page comparison's overlay fetch — the
// OVERLAY version's page renders through the same route (the React
// comparison renders the overlay document through the viewer's own
// worker). The observer dials it per (version, page, openNonce); the
// overlay's render failure reads the React error status; the decoded
// raster binds to the comparison (the paint places it at the
// alignment).
async function fetchComparisonPage(
  fileVersionId,
  page,
  interactions,
  presentComposed,
  insertImageAsset,
  apiBase = "",
) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  try {
    if (!fileVersionId || !Number.isInteger(page) || page < 1) {
      stats().pdfSkipped = (stats().pdfSkipped ?? 0) + 1;
      return;
    }
    interactions.set_pdf_comparison_status("loading");
    const response = await fetch(`${apiBase}/api/files/render-pages`, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ fileVersionId, pages: [page], dpi: 72, format: "jpg" }),
    });
    if (response.status === 401) {
      reAuth();
      return;
    }
    if (!response.ok) {
      stats().errors += 1;
      interactions.set_pdf_comparison_status("error");
      return;
    }
    const envelope = await response.json();
    stats().pdfFetches = (stats().pdfFetches ?? 0) + 1;
    const results = Array.isArray(envelope?.results) ? envelope.results : [];
    const result = results.find((candidate) => Number(candidate?.page) === page);
    const renderable =
      result?.status === "rendered" || result?.status === "cached";
    if (!renderable || typeof result.url !== "string") {
      interactions.set_pdf_comparison_status("error");
      return;
    }
    if (typeof insertImageAsset !== "function") {
      return;
    }
    const rasterResponse = await fetch(result.url, { credentials: "omit" });
    if (!rasterResponse.ok) {
      stats().pdfRasterFailures = (stats().pdfRasterFailures ?? 0) + 1;
      interactions.set_pdf_comparison_status("error");
      return;
    }
    const bytes = await rasterResponse.arrayBuffer();
    const raster = await insertImageAsset(bytes, `pdf-comp-${fileVersionId}-${page}`);
    if (!raster) {
      stats().pdfRasterFailures = (stats().pdfRasterFailures ?? 0) + 1;
      interactions.set_pdf_comparison_status("error");
      return;
    }
    const bound = interactions.bind_comparison_raster(
      fileVersionId,
      page,
      raster.synthetic,
      raster.width,
      raster.height,
      72,
    );
    if (bound > 0) {
      await presentComposed();
    } else {
      publish(interactions);
    }
  } catch (error) {
    console.warn(`comparison overlay failed: ${error}`);
    stats().errors += 1;
    interactions.set_pdf_comparison_status("error");
  }
}

export async function fetchPdfPages(
  fileId,
  interactions,
  presentComposed,
  insertImageAsset,
  apiBase = "",
) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  try {
    const id = String(fileId ?? "").trim();
    if (!id) {
      stats().pdfSkipped = (stats().pdfSkipped ?? 0) + 1;
      return;
    }
    // The pipeline's phase (the React ViewerStatus analog): the pane
    // reports loading while the fetch runs, failed when it fails, ready
    // when the pages adopt.
    interactions.set_pdf_load_state("loading");
    // 1. The document: the version id the render route keys on, the page
    // count the viewer paginates over, the permission view.
    const infoResponse = await fetch(
      `${apiBase}/api/file-info?fileId=${encodeURIComponent(id)}`,
      { credentials: "same-origin" },
    );
    if (infoResponse.status === 401) {
      reAuth();
      return;
    }
    if (!infoResponse.ok) {
      stats().errors += 1;
      return;
    }
    const info = await infoResponse.json();
    const versionId = String(info?.fileVersion?.id ?? "").trim();
    // The 2D viewer's DXF lane (Alec's Dec 16 direction: one 2D viewer
    // for PDF and DXF): the mime branches here, before the versionless
    // and render-pages paths (a DXF file's request rides the same
    // pdfRequest, but its drawing never enters the raster route).
    const mime = String(info?.file?.mimeType ?? "")
      .trim()
      .toLowerCase();
    if (mime === "image/vnd.dxf") {
      await openDxfDrawing(id, versionId, info, interactions, presentComposed);
      return;
    }
    if (!versionId) {
      stats().errors += 1;
      interactions.set_pdf_load_state("failed");
      return;
    }
    const opened = interactions.apply_file_info(id, JSON.stringify(info));
    if (opened > 0) {
      await presentComposed();
    } else {
      publish(interactions);
    }

    // 2. The first page window (the route caps a call at 20 pages; the
    // remaining pages ride later windows as the reader approaches).
    const pageCount = Number(info?.fileVersion?.pageCount);
    const windowEnd = Number.isFinite(pageCount) && pageCount > 0
      ? Math.min(Math.trunc(pageCount), PDF_PAGE_WINDOW)
      : PDF_PAGE_WINDOW;
    const pages = Array.from({ length: windowEnd }, (_, index) => index + 1);
    await renderPdfWindow(versionId, pages, 72, interactions, presentComposed, insertImageAsset, null, apiBase);
  } catch (error) {
    console.warn(`pdf render-pages failed: ${error}`);
    stats().errors += 1;
  }
}

// The 2D viewer's DXF lane (the branch fetchPdfPages routes to): the
// document adopt opens the viewer pane, the presigned source url's RAW
// bytes fetch (the same lane the drawing pane's preview rides — CAD
// mimes never enter render-pages), and the bytes parse on the WASM side
// (apply_dxf_source) into the sheets the pane paints. No decode step
// here: the DXF format carries no embedded preview, so the parse IS the
// render. The load states map onto the pane's pipeline: a missing
// invoker, a null/thrown url, or a failed parse land the pane's failed
// state (the retry card) — never a silent viewport.
async function openDxfDrawing(
  fileId,
  versionId,
  info,
  interactions,
  presentComposed,
) {
  if (!versionId) {
    // The versionless DXF keeps the drive file page's not-ready marker
    // (the drawing lane's own file-page state; no pane opens).
    interactions.apply_cad_not_ready(fileId);
    await presentComposed();
    return;
  }
  const opened = interactions.apply_file_info(fileId, JSON.stringify(info));
  if (opened > 0) {
    await presentComposed();
  } else {
    publish(interactions);
  }

  const actions = await loadServerActions();
  if (!actions?.getDwgSourceUrl) {
    stats().dxfSourceSkipped = (stats().dxfSourceSkipped ?? 0) + 1;
    interactions.set_pdf_load_state("failed");
    await presentComposed();
    return;
  }
  let sourceUrl;
  try {
    sourceUrl = await actions.getDwgSourceUrl({
      fileId,
      fileVersionId: versionId,
    });
  } catch {
    interactions.set_pdf_load_state("failed");
    await presentComposed();
    return;
  }
  if (!sourceUrl) {
    interactions.set_pdf_load_state("failed");
    await presentComposed();
    return;
  }
  let sourceResponse;
  try {
    sourceResponse = await fetch(sourceUrl, { credentials: "omit" });
  } catch {
    stats().dxfSourceFailures = (stats().dxfSourceFailures ?? 0) + 1;
    interactions.set_pdf_load_state("failed");
    await presentComposed();
    return;
  }
  if (sourceResponse.status === 401) {
    reAuth();
    return;
  }
  if (!sourceResponse.ok) {
    stats().dxfSourceFailures = (stats().dxfSourceFailures ?? 0) + 1;
    interactions.set_pdf_load_state("failed");
    await presentComposed();
    return;
  }
  const sourceBytes = await sourceResponse.arrayBuffer();
  try {
    const adopted = interactions.apply_dxf_source(
      versionId,
      new Uint8Array(sourceBytes),
    );
    stats().dxfDrawings = (stats().dxfDrawings ?? 0) + (adopted > 0 ? 1 : 0);
  } catch (error) {
    console.warn(`dxf parse failed: ${error}`);
    stats().dxfParseFailures = (stats().dxfParseFailures ?? 0) + 1;
    interactions.set_pdf_load_state("failed");
  }
  await presentComposed();
}

// The lazy-render lane: keep the reader's window ([center-2, center+3],
// capped by the document) rasterized at the given dpi — fetching ONLY
// the pages whose raster is missing at that sharpness (the route's
// per-dpi cache keys make re-zooms cheap). A no-op when the window is
// already sharp; the caller dedups per (version, dpi, center).
async function ensurePdfPages(
  versionId,
  dpi,
  center,
  pageCount,
  knownPages,
  interactions,
  presentComposed,
  insertImageAsset,
  apiBase = "",
) {
  try {
    const from = Math.max(1, center - 2);
    const to = Math.min(
      Number.isInteger(pageCount) && pageCount > 0 ? pageCount : center + 3,
      center + 3,
    );
    if (to < from) return;
    const missing = [];
    for (let page = from; page <= to; page++) {
      const row = Array.isArray(knownPages)
        ? knownPages.find((candidate) => Number(candidate?.page) === page)
        : null;
      if (!row?.raster || Number(row.raster.dpi) !== dpi) {
        missing.push(page);
      }
    }
    if (missing.length === 0) return;
    await renderPdfWindow(
      versionId,
      missing,
      dpi,
      interactions,
      presentComposed,
      insertImageAsset,
      null,
      apiBase,
    );
  } catch (error) {
    console.warn(`pdf ensure failed: ${error}`);
    stats().errors += 1;
  }
}

// ── CAD viewers parity: the drawing pane's lanes ────────────────────────────
// React mounts the DwgViewer for a CAD file's page (file-explorer-view.tsx:
// kind file + mimeInfo.isCad + latestFileVersionId); the shell cannot run
// the mlightcad embed (React's own client-side parse+render), and there is
// NO server-side raster route for CAD (render-pages excludes CAD mimes and
// pdfium cannot read raw DWG). The pane paints the drawing's OWN embedded
// preview image instead — what AutoCAD saved into the file — parsed from
// the same raw source bytes React's embed downloads
// (operations/src/cad/dwg-preview-image.ts, ported below).

const DWG_PREVIEW_SENTINEL = [
  0x1f, 0x25, 0x6d, 0x07, 0xd4, 0x36, 0x28, 0x28, 0x9d, 0x57, 0xca, 0x3f, 0x9d,
  0x44, 0x10, 0x2b,
];
const DWG_PREVIEW_ADDRESS_OFFSET = 0x0d;
const DWG_PREVIEW_HEADER_BYTES = 16 + 4 + 1;
const DWG_PREVIEW_ENTRY_BYTES = 9;
const DWG_PREVIEW_CODE_BMP = 2;
const DWG_PREVIEW_CODE_PNG = 6;
const DWG_PREVIEW_MAX_BYTES = 8 * 1024 * 1024;
const PNG_SIGNATURE = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a];
const DIB_BITMAPINFOHEADER_BYTES = 40;

function dwgBytesStartWith(bytes, prefix) {
  return prefix.every((byte, index) => bytes[index] === byte);
}

function dwgDataView(bytes) {
  return new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
}

/**
 * The drawing's embedded preview, PNG when the file has one (2013 and
 * later), else the DIB. Null when the bytes are not a DWG or saved no
 * preview, as files written by most non-Autodesk tools do (and DXF
 * carries none at all). The port of readDwgPreviewImage.
 */
export async function readDwgPreviewImage(read) {
  const head = await read(0, DWG_PREVIEW_ADDRESS_OFFSET + 4);
  if (
    head.length < DWG_PREVIEW_ADDRESS_OFFSET + 4 ||
    String.fromCharCode(...head.subarray(0, 4)) !== "AC10"
  ) {
    return null;
  }
  const address = dwgDataView(head).getUint32(DWG_PREVIEW_ADDRESS_OFFSET, true);
  if (address === 0) return null;

  const directory = await read(
    address,
    address + DWG_PREVIEW_HEADER_BYTES + 255 * DWG_PREVIEW_ENTRY_BYTES,
  );
  if (
    directory.length < DWG_PREVIEW_HEADER_BYTES ||
    !dwgBytesStartWith(directory, DWG_PREVIEW_SENTINEL)
  ) {
    return null;
  }
  const entryCount = directory[DWG_PREVIEW_HEADER_BYTES - 1];
  const entries = dwgDataView(directory);
  const images = new Map();
  for (let index = 0; index < entryCount; index++) {
    const offset = DWG_PREVIEW_HEADER_BYTES + index * DWG_PREVIEW_ENTRY_BYTES;
    if (offset + DWG_PREVIEW_ENTRY_BYTES > directory.length) break;
    images.set(directory[offset], {
      start: entries.getUint32(offset + 1, true),
      size: entries.getUint32(offset + 5, true),
    });
  }

  const readImage = async (code) => {
    const image = images.get(code);
    if (!image || image.size === 0 || image.size > DWG_PREVIEW_MAX_BYTES) {
      return null;
    }
    const bytes = await read(image.start, image.start + image.size);
    return bytes.length === image.size ? bytes : null;
  };

  const png = await readImage(DWG_PREVIEW_CODE_PNG);
  if (png && dwgBytesStartWith(png, PNG_SIGNATURE)) {
    return { format: "png", bytes: png };
  }
  const dib = await readImage(DWG_PREVIEW_CODE_BMP);
  if (
    dib &&
    dib.length >= DIB_BITMAPINFOHEADER_BYTES &&
    dwgDataView(dib).getUint32(0, true) >= DIB_BITMAPINFOHEADER_BYTES
  ) {
    return { format: "dib", bytes: dib };
  }
  return null;
}

/**
 * Re-head a DIB (a BITMAPINFOHEADER and pixels, without the BMP file
 * header) into a BMP file so the browser's decode lane can read it
 * through the boot's asset seam. Uncompressed (BI_RGB) DIBs of 1, 4, 8,
 * 24 or 32 bpp are the forms AutoCAD writes.
 */
export function dibToBmp(dib) {
  const headerSize = dwgDataView(dib).getUint32(0, true);
  const bitCount = dwgDataView(dib).getUint16(14, true);
  const colorsUsed = dwgDataView(dib).getUint32(32, true);
  const paletteSize = bitCount <= 8 ? colorsUsed || 1 << bitCount : 0;
  const pixelOffset = 14 + headerSize + paletteSize * 4;
  const bmp = new Uint8Array(14 + dib.length);
  bmp[0] = 0x42; // "B"
  bmp[1] = 0x4d; // "M"
  const view = dwgDataView(bmp);
  view.setUint32(2, bmp.length, true);
  view.setUint32(10, pixelOffset, true);
  bmp.set(dib, 14);
  return bmp;
}

// The drawing fetch: the document (file-info), the source url (the
// invoker's getDwgSourceUrl — the presigned url to the RAW drawing bytes,
// NOT a converted PDF), the raw bytes, the embedded preview, the decode,
// the bind. React's load states map: a null url → unavailable, a thrown
// fetch → error, a resolved source → ready.
export async function fetchCadDrawing(
  fileId,
  interactions,
  presentComposed,
  insertImageAsset,
) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  try {
    const id = String(fileId ?? "").trim();
    if (!id) {
      stats().cadSkipped = (stats().cadSkipped ?? 0) + 1;
      return;
    }
    // 1. The document: the version id the source lane keys on, the name
    // the chrome paints.
    const infoResponse = await fetch(
      `${apiBase}/api/file-info?fileId=${encodeURIComponent(id)}`,
      { credentials: "same-origin" },
    );
    if (infoResponse.status === 401) {
      reAuth();
      return;
    }
    if (!infoResponse.ok) {
      stats().errors += 1;
      return;
    }
    const info = await infoResponse.json();
    const versionId = String(info?.fileVersion?.id ?? "").trim();
    if (!versionId) {
      // React's versionless mount (file-explorer-view.tsx's else-branch):
      // the file page paints "This file is not ready to view yet" — the
      // still-indexing upload's state. No pane opens; the copy is the
      // surface.
      interactions.apply_cad_not_ready(id);
      await presentComposed();
      return;
    }
    const opened = interactions.apply_cad_info(id, JSON.stringify(info));
    if (opened > 0) {
      await presentComposed();
    } else {
      publish(interactions);
    }

    // 2. The save gate rides its own lane (the drawing's own read).
    void fetchCadCanSave(id, interactions);

    // 3. The source: the presigned url to the raw bytes. A missing
    // invoker degrades soft — the pane stays open on its empty viewport
    // (the url is the embed's input, and the shell has no embed).
    const actions = await loadServerActions();
    if (!actions?.getDwgSourceUrl) {
      stats().cadSourceSkipped = (stats().cadSourceSkipped ?? 0) + 1;
      return;
    }
    let sourceUrl;
    try {
      sourceUrl = await actions.getDwgSourceUrl({
        fileId: id,
        fileVersionId: versionId,
      });
    } catch {
      await interactions.apply_cad_source(versionId, "error");
      await presentComposed();
      return;
    }
    if (!sourceUrl) {
      await interactions.apply_cad_source(versionId, "unavailable");
      await presentComposed();
      return;
    }

    // 4. The raw bytes (the url's own signature authenticates).
    const sourceResponse = await fetch(sourceUrl, { credentials: "omit" });
    if (sourceResponse.status === 401) {
      reAuth();
      return;
    }
    if (!sourceResponse.ok) {
      stats().cadSourceFailures = (stats().cadSourceFailures ?? 0) + 1;
      await interactions.apply_cad_source(versionId, "error");
      await presentComposed();
      return;
    }
    const sourceBytes = await sourceResponse.arrayBuffer();
    const preview = await readDwgPreviewImage((start, end) =>
      Promise.resolve(new Uint8Array(sourceBytes.slice(start, end))),
    );
    if (!preview) {
      // No embedded preview (DXF carries none; most non-Autodesk tools
      // save none): the drawing still opened — the pane stays on its
      // empty viewport (reported).
      await interactions.apply_cad_source(versionId, "ready");
      await presentComposed();
      return;
    }
    const imageBytes =
      preview.format === "png" ? preview.bytes : dibToBmp(preview.bytes);
    if (typeof insertImageAsset !== "function") {
      // A boot without the asset seam degrades soft (the pdf rule).
      await interactions.apply_cad_source(versionId, "ready");
      await presentComposed();
      return;
    }
    let raster = null;
    try {
      raster = await insertImageAsset(imageBytes, `cad-${versionId}-preview`);
    } catch (error) {
      console.warn(`cad preview decode failed: ${error}`);
      stats().cadRasterFailures = (stats().cadRasterFailures ?? 0) + 1;
    }
    if (raster) {
      interactions.bind_cad_preview(
        versionId,
        raster.synthetic,
        raster.width,
        raster.height,
      );
      stats().cadDrawings = (stats().cadDrawings ?? 0) + 1;
    } else {
      stats().cadRasterFailures = (stats().cadRasterFailures ?? 0) + 1;
    }
    await interactions.apply_cad_source(versionId, "ready");
    await presentComposed();
  } catch (error) {
    console.warn(`cad drawing fetch failed: ${error}`);
    stats().errors += 1;
  }
}

// The save gate: the drawing's own canWrite read (getCadCanSave), keyed
// to the open file; the Save button renders only when it grants.
export async function fetchCadCanSave(fileId, interactions) {
  try {
    const id = String(fileId ?? "").trim();
    if (!id) {
      return;
    }
    const actions = await loadServerActions();
    if (!actions?.getCadCanSave) {
      return;
    }
    const allowed = await actions.getCadCanSave({ fileId: id });
    interactions.apply_cad_can_save(id, Boolean(allowed));
    publish(interactions);
  } catch (error) {
    console.warn(`cad canSave failed: ${error}`);
    stats().errors += 1;
  }
}

// ── 3D viewer parity (PG-05): the mesh core ─────────────────────────────────
// The shell's composed scene vocabulary has no 3D tier (luvatrix-scene's
// node.rs keeps 3D nodes out of scene v0 by design), so a model file is
// parsed and rasterized HERE and bound as an image asset — the seam the CAD
// lane's embedded preview already proved. The side benefit is the one this
// lane's D6 bar depends on: the composed document carries a plain Image
// node, so the frame is identical on every lane and the only lane-dependent
// input is present_scene itself.
//
// Every parser lands on ONE contract — {positions, triangleCount, bounds} —
// with positions a flat Float32Array of x,y,z triples, so the rasterizer and
// the pane never learn which format the file used.

// The resource caps (the parse-DoS threat model): a hostile model must never
// make the parser allocate without bound. Refusal is total (null), so the
// pane paints its unavailable state instead of freezing the frame.
export const MESH_CAPS = Object.freeze({
  maxBytes: 64 * 1024 * 1024,
  maxTriangles: 500_000,
});

/** The bytes every parser needs before it can trust a length. */
function meshBytes(bytes) {
  if (!bytes || typeof bytes.length !== "number") {
    return null;
  }
  if (bytes.length === 0 || bytes.length > MESH_CAPS.maxBytes) {
    return null;
  }
  return bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
}

function meshView(bytes) {
  return new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
}

/** Triangle area is compared against a squared epsilon: a facet whose three
 *  corners are (nearly) collinear carries no surface and would only add
 *  z-fighting noise to the raster. */
const MESH_DEGENERATE_EPSILON = 1e-12;

function meshTriangleHasArea(ax, ay, az, bx, by, bz, cx, cy, cz) {
  const ux = bx - ax;
  const uy = by - ay;
  const uz = bz - az;
  const vx = cx - ax;
  const vy = cy - ay;
  const vz = cz - az;
  const nx = uy * vz - uz * vy;
  const ny = uz * vx - ux * vz;
  const nz = ux * vy - uy * vx;
  return nx * nx + ny * ny + nz * nz > MESH_DEGENERATE_EPSILON;
}

/** Assemble the one mesh contract from raw triangle corners. Bounds come out
 *  of the same pass that copies the positions, so the rasterizer's framing
 *  can never disagree with the geometry it frames. */
function buildMesh(positions) {
  const triangleCount = positions.length / 9;
  if (triangleCount === 0) {
    return null;
  }
  let minX = Infinity;
  let minY = Infinity;
  let minZ = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  let maxZ = -Infinity;
  for (let i = 0; i < positions.length; i += 3) {
    const x = positions[i];
    const y = positions[i + 1];
    const z = positions[i + 2];
    if (x < minX) minX = x;
    if (y < minY) minY = y;
    if (z < minZ) minZ = z;
    if (x > maxX) maxX = x;
    if (y > maxY) maxY = y;
    if (z > maxZ) maxZ = z;
  }
  if (![minX, minY, minZ, maxX, maxY, maxZ].every(Number.isFinite)) {
    return null;
  }
  return {
    positions: Float32Array.from(positions),
    triangleCount,
    bounds: { min: [minX, minY, minZ], max: [maxX, maxY, maxZ] },
  };
}

/** Push one triangle's corners onto the list, dropping degenerate facets and
 *  refusing to grow past the triangle cap. Returns false when the cap is hit
 *  so the caller can abandon the whole parse. */
function pushMeshTriangle(out, ax, ay, az, bx, by, bz, cx, cy, cz) {
  if (![ax, ay, az, bx, by, bz, cx, cy, cz].every(Number.isFinite)) {
    return true;
  }
  if (!meshTriangleHasArea(ax, ay, az, bx, by, bz, cx, cy, cz)) {
    return true;
  }
  if (out.length / 9 >= MESH_CAPS.maxTriangles) {
    return false;
  }
  out.push(ax, ay, az, bx, by, bz, cx, cy, cz);
  return true;
}

/** A binary STL: 80-byte header, u32 triangle count, then 50 bytes a
 *  triangle. The declared count must match the bytes actually present —
 *  a truncated stream is refused rather than half-read. */
function parseBinaryStl(bytes) {
  if (bytes.length < 84) {
    return null;
  }
  const view = meshView(bytes);
  const declared = view.getUint32(80, true);
  if (declared === 0 || declared > MESH_CAPS.maxTriangles) {
    return null;
  }
  if (bytes.length < 84 + declared * 50) {
    return null;
  }
  const out = [];
  for (let t = 0; t < declared; t += 1) {
    const base = 84 + t * 50;
    // Skip the facet normal (12 bytes): the rasterizer shades from the
    // geometry's own face normal, so a file's stored normals cannot skew it.
    const v = base + 12;
    const ok = pushMeshTriangle(
      out,
      view.getFloat32(v, true),
      view.getFloat32(v + 4, true),
      view.getFloat32(v + 8, true),
      view.getFloat32(v + 12, true),
      view.getFloat32(v + 16, true),
      view.getFloat32(v + 20, true),
      view.getFloat32(v + 24, true),
      view.getFloat32(v + 28, true),
      view.getFloat32(v + 32, true),
    );
    if (!ok) {
      return null;
    }
  }
  return buildMesh(out);
}

/** An ASCII STL: `facet normal … outer loop` + three `vertex` lines. */
/** Fold one ASCII STL line into the facet being accumulated.
 *
 *  Returns false when the file is malformed: a non-finite vertex coordinate,
 *  or an `endsolid` arriving while a facet is still incomplete (a half-facet
 *  is a broken file, never a partial one worth keeping). A completed facet is
 *  flushed to `out` and the accumulator reset. */
function accumulateStlLine(parts, corners, out) {
  if (parts[0] === "endsolid") {
    return corners.length === 0;
  }
  if (parts[0] !== "vertex" || parts.length < 4) {
    return true;
  }
  const x = Number(parts[1]);
  const y = Number(parts[2]);
  const z = Number(parts[3]);
  if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(z)) {
    return false;
  }
  corners.push(x, y, z);
  if (corners.length < 9) {
    return true;
  }
  const ok = pushMeshTriangle(out, ...corners);
  corners.length = 0;
  return ok;
}

function parseAsciiStl(text) {
  const out = [];
  const corners = [];
  for (const rawLine of text.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line) {
      continue;
    }
    if (!accumulateStlLine(line.split(/\s+/), corners, out)) {
      return null;
    }
  }
  if (corners.length !== 0) {
    return null;
  }
  return buildMesh(out);
}

/** Detect and parse an STL in either encoding. The sniff is the size
 *  arithmetic, never the magic prefix: a binary STL's 80-byte header is free
 *  text and legitimately begins with "solid". */
export function parseStlMesh(rawBytes) {
  const bytes = meshBytes(rawBytes);
  if (!bytes) {
    return null;
  }
  if (bytes.length >= 84) {
    const declared = meshView(bytes).getUint32(80, true);
    if (
      declared > 0 &&
      declared <= MESH_CAPS.maxTriangles &&
      bytes.length === 84 + declared * 50
    ) {
      return parseBinaryStl(bytes);
    }
  }
  // Not an exact binary length: read it as text. A binary file that reaches
  // here fails the vertex-line grammar and yields null on its own.
  let text;
  try {
    text = new TextDecoder("utf-8", { fatal: false }).decode(bytes);
  } catch {
    return null;
  }
  if (!/^\s*solid\b/i.test(text)) {
    return null;
  }
  return parseAsciiStl(text);
}

/** Resolve one OBJ face token's vertex index. The token may carry vertex,
 *  texture and normal fields (`a`, `a/b`, `a/b/c`); only the vertex field is
 *  read. OBJ indices are 1-based, and a negative index counts back from the
 *  vertices seen so far. Returns null for anything that cannot name a known
 *  vertex, so the caller refuses the file instead of inventing geometry. */
function resolveObjIndex(token, vertexCount) {
  const raw = Number(token.split("/")[0]);
  if (!Number.isInteger(raw) || raw === 0) {
    return null;
  }
  const index = raw < 0 ? vertexCount + raw : raw - 1;
  return index >= 0 && index < vertexCount ? index : null;
}

/** Fold one OBJ `v` line into the vertex list. Returns false when a
 *  coordinate is not finite (the file is refused, never half-read). */
function pushObjVertex(parts, sourceVertices) {
  const x = Number(parts[1]);
  const y = Number(parts[2]);
  const z = Number(parts[3]);
  if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(z)) {
    return false;
  }
  sourceVertices.push([x, y, z]);
  return true;
}

/** Resolve a whole `f` line to vertex triples, fan-triangulating it. Returns
 *  null when any token names an unknown vertex. */
function objFaceVertices(parts, sourceVertices) {
  if (sourceVertices.length === 0) {
    return null;
  }
  const face = [];
  for (const part of parts.slice(1)) {
    const index = resolveObjIndex(part, sourceVertices.length);
    if (index === null) {
      return null;
    }
    face.push(sourceVertices[index]);
  }
  return face;
}

/** Fan-triangulate one resolved face into `out`. Returns false on a cap hit. */
function pushObjFaceTriangles(face, out) {
  for (let i = 1; i < face.length - 1; i += 1) {
    const a = face[0];
    const b = face[i];
    const c = face[i + 1];
    const ok = pushMeshTriangle(
      out,
      a[0], a[1], a[2],
      b[0], b[1], b[2],
      c[0], c[1], c[2],
    );
    if (!ok) {
      return false;
    }
  }
  return true;
}

/** An OBJ: `v` vertices plus `f` faces, fan-triangulated exactly as the web
 *  runtime's own parseObj does (so a quad becomes two triangles and the
 *  shell's mesh matches the app-protocol renderer's). Face indices may carry
 *  texture/normal suffixes and be negative (relative to the vertices seen so
 *  far). */
/** Consume one non-empty, non-comment OBJ line. Returns false when the line is
 *  a malformed `v` or `f` record, which the caller turns into a whole-file
 *  refusal rather than a silently smaller mesh. */
function consumeObjLine(parts, sourceVertices, out) {
  if (parts[0] === "f") {
    const face = parts.length >= 4 ? objFaceVertices(parts, sourceVertices) : null;
    return Boolean(face) && pushObjFaceTriangles(face, out);
  }
  if (parts[0] !== "v") {
    return true;
  }
  return parts.length >= 4 && pushObjVertex(parts, sourceVertices);
}

export function parseObjMesh(rawBytes) {
  const bytes = meshBytes(rawBytes);
  if (!bytes) {
    return null;
  }
  let text;
  try {
    text = new TextDecoder("utf-8", { fatal: false }).decode(bytes);
  } catch {
    return null;
  }
  const sourceVertices = [];
  const out = [];
  for (const rawLine of text.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line || line.startsWith("#")) {
      continue;
    }
    if (!consumeObjLine(line.split(/\s+/), sourceVertices, out)) {
      return null;
    }
  }
  return buildMesh(out);
}

const GLB_MAGIC = 0x46546c67; // "glTF"
const GLB_CHUNK_JSON = 0x4e4f534a; // "JSON"
const GLB_CHUNK_BIN = 0x004e4942; // "BIN\0"
const GLTF_FLOAT = 5126;
const GLTF_UNSIGNED_BYTE = 5121;
const GLTF_UNSIGNED_SHORT = 5123;
const GLTF_UNSIGNED_INT = 5125;

function gltfComponent(bytes, view, offset, componentType) {
  if (componentType === GLTF_FLOAT) return view.getFloat32(offset, true);
  if (componentType === GLTF_UNSIGNED_SHORT) return view.getUint16(offset, true);
  if (componentType === GLTF_UNSIGNED_INT) return view.getUint32(offset, true);
  if (componentType === GLTF_UNSIGNED_BYTE) return view.getUint8(offset);
  return NaN;
}

function gltfComponentSize(componentType) {
  if (componentType === GLTF_FLOAT) return 4;
  if (componentType === GLTF_UNSIGNED_SHORT) return 2;
  if (componentType === GLTF_UNSIGNED_INT) return 4;
  if (componentType === GLTF_UNSIGNED_BYTE) return 1;
  return 0;
}

/** The accessor itself, refusing a mismatched type or a non-float component
 *  where the reader needs floats. */
function gltfAccessorOf(gltf, accessorIndex, expectedType, requireFloat) {
  const accessor = gltf?.accessors?.[accessorIndex];
  if (!accessor || accessor.type !== expectedType) {
    return null;
  }
  if (requireFloat && accessor.componentType !== GLTF_FLOAT) {
    return null;
  }
  return accessor;
}

/** The element stride, element count and BIN-relative byte offset an accessor
 *  reads under `options`. Null when it names no buffer view or the stride is
 *  unknown, so the caller refuses rather than reading at a guessed offset. */
function gltfAccessorSpan(gltf, accessor, options) {
  const bufferView = gltf.bufferViews?.[accessor.bufferView];
  const size = options.bytesPerElement || gltfComponentSize(accessor.componentType);
  if (!bufferView || !size) {
    return null;
  }
  return {
    size,
    count: accessor.count ?? 0,
    start: (bufferView.byteOffset ?? 0) + (accessor.byteOffset ?? 0),
  };
}

/** True when `span` is a range this reader can take exactly: a positive count
 *  inside the caller's cap whose last byte lands inside the BIN chunk. */
function gltfSpanAdmissible(span, cap, bin) {
  return (
    span.count > 0 &&
    span.count <= cap &&
    span.start + span.count * span.size <= bin.length
  );
}

/** Resolve an accessor to the byte range it occupies, refusing anything the
 *  reader cannot take exactly: a missing bufferView, an impossible count, or a
 *  range past the BIN chunk. Shared by the scalar and VEC3 readers so the
 *  guard rules cannot drift apart.
 *
 *  `bytesPerElement` is the element stride (12 for a VEC3 float triple);
 *  `requireFloat` pins the component type where the reader needs it. */
function gltfAccessorRange(gltf, bin, accessorIndex, expectedType, options = {}) {
  const accessor = gltfAccessorOf(
    gltf,
    accessorIndex,
    expectedType,
    options.requireFloat === true,
  );
  const span = accessor ? gltfAccessorSpan(gltf, accessor, options) : null;
  const cap = options.maxCount ?? MESH_CAPS.maxTriangles * 3;
  if (!span || !gltfSpanAdmissible(span, cap, bin)) {
    return null;
  }
  return { accessor, ...span };
}

/** Read one scalar accessor into a plain array. Only the tightly-packed
 *  layout is accepted (no byteStride): the mesh lane refuses anything it
 *  cannot read exactly rather than guessing at interleaving. */
function gltfReadScalars(gltf, bin, accessorIndex) {
  const range = gltfAccessorRange(gltf, bin, accessorIndex, "SCALAR");
  if (!range) {
    return null;
  }
  const view = meshView(bin);
  const out = new Array(range.count);
  for (let i = 0; i < range.count; i += 1) {
    const value = gltfComponent(
      bin,
      view,
      range.start + i * range.size,
      range.accessor.componentType,
    );
    if (!Number.isFinite(value)) {
      return null;
    }
    out[i] = value;
  }
  return out;
}

/** Read a VEC3 float accessor (the POSITION attribute) into triples. */
function gltfReadVec3(gltf, bin, accessorIndex) {
  const range = gltfAccessorRange(gltf, bin, accessorIndex, "VEC3", {
    bytesPerElement: 12,
    requireFloat: true,
    maxCount: Number.MAX_SAFE_INTEGER,
  });
  if (!range) {
    return null;
  }
  const view = meshView(bin);
  const out = new Array(range.count);
  for (let i = 0; i < range.count; i += 1) {
    const base = range.start + i * 12;
    const x = view.getFloat32(base, true);
    const y = view.getFloat32(base + 4, true);
    const z = view.getFloat32(base + 8, true);
    if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(z)) {
      return null;
    }
    out[i] = [x, y, z];
  }
  return out;
}

/** Fold one GLB chunk into the container being built. Returns false on a
 *  length that runs past the container, or JSON that will not parse. */
function gltfTakeChunk(bytes, view, offset, found) {
  const chunkLength = view.getUint32(offset, true);
  const chunkType = view.getUint32(offset + 4, true);
  const body = offset + 8;
  if (body + chunkLength > bytes.length) {
    return false;
  }
  const chunk = bytes.subarray(body, body + chunkLength);
  if (chunkType === GLB_CHUNK_JSON && found.gltf === null) {
    try {
      found.gltf = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(chunk));
    } catch {
      return false;
    }
  } else if (chunkType === GLB_CHUNK_BIN && found.bin === null) {
    found.bin = chunk;
  }
  // Chunks are 4-byte aligned per the spec.
  found.offset = body + chunkLength + ((4 - (chunkLength % 4)) % 4);
  return true;
}

/** Walk a GLB's container: the 12-byte header, then the JSON and BIN chunks.
 *  Every length is cross-checked against the actual byte count, so a truncated
 *  or lying file is refused rather than half-read. Returns null on any
 *  structural fault, including a container without both chunks. */
function gltfReadChunks(bytes) {
  if (!bytes || bytes.length < 20) {
    return null;
  }
  const view = meshView(bytes);
  if (view.getUint32(0, true) !== GLB_MAGIC || view.getUint32(4, true) !== 2) {
    return null;
  }
  if (view.getUint32(8, true) !== bytes.length) {
    return null;
  }
  const found = { gltf: null, bin: null, offset: 12 };
  while (found.offset + 8 <= bytes.length) {
    if (!gltfTakeChunk(bytes, view, found.offset, found)) {
      return null;
    }
  }
  if (!found.gltf || !found.bin) {
    return null;
  }
  return { gltf: found.gltf, bin: found.bin };
}

/** The triangle order a primitive draws: its index accessor when present,
 *  otherwise POSITION in order. Returns null when the index accessor is
 *  unreadable or the positions cannot be read at all. */
function gltfPrimitiveOrder(primitive, gltf, bin) {
  const positionIndex = primitive?.attributes?.POSITION;
  if (positionIndex === undefined) {
    return { positions: null, order: null };
  }
  const positions = gltfReadVec3(gltf, bin, positionIndex);
  if (!positions) {
    return null;
  }
  if (primitive.indices === undefined) {
    return { positions, order: positions.map((_, index) => index) };
  }
  const indices = gltfReadScalars(gltf, bin, primitive.indices);
  if (!indices) {
    return null;
  }
  return { positions, order: indices };
}

/** Append one primitive's triangles. Only TRIANGLES (mode 4, the default) is a
 *  surface the pane can draw. Returns false on an unreadable accessor or a hit
 *  cap, so the caller abandons the whole parse rather than keeping a partial
 *  mesh. */
function gltfAppendPrimitiveTriangles(primitive, gltf, bin, out) {
  if (primitive.mode !== undefined && primitive.mode !== 4) {
    return true;
  }
  const resolved = gltfPrimitiveOrder(primitive, gltf, bin);
  if (!resolved) {
    return false;
  }
  const { positions, order } = resolved;
  if (!positions) {
    return true;
  }
  for (let i = 0; i + 2 < order.length; i += 3) {
    const a = positions[order[i]];
    const b = positions[order[i + 1]];
    const c = positions[order[i + 2]];
    if (!a || !b || !c) {
      return false;
    }
    const ok = pushMeshTriangle(
      out,
      a[0], a[1], a[2],
      b[0], b[1], b[2],
      c[0], c[1], c[2],
    );
    if (!ok) {
      return false;
    }
  }
  return true;
}

/** A GLB: the 12-byte header, then JSON and BIN chunks. Every primitive of
 *  every mesh in the default scene contributes; indices are optional (a
 *  non-indexed primitive walks its POSITION accessor in order). */
export function parseGlbMesh(rawBytes) {
  const bytes = meshBytes(rawBytes);
  if (!bytes) {
    return null;
  }
  const container = gltfReadChunks(bytes);
  if (!container) {
    return null;
  }
  const { gltf, bin } = container;
  const meshes = Array.isArray(gltf.meshes) ? gltf.meshes : [];
  const out = [];
  for (const mesh of meshes) {
    const primitives = Array.isArray(mesh?.primitives) ? mesh.primitives : [];
    for (const primitive of primitives) {
      if (!gltfAppendPrimitiveTriangles(primitive, gltf, bin, out)) {
        return null;
      }
    }
  }
  return buildMesh(out);
}

/** Route a model's bytes to its parser by the MIME the drive row carried.
 *  An unregistered format yields null — the caller paints the pane's
 *  unavailable state, never a guess. */
export function parseModelMesh(rawBytes, mime) {
  const type = String(mime ?? "").trim().toLowerCase();
  if (type === "model/stl" || type === "model/x-stl") {
    return parseStlMesh(rawBytes);
  }
  if (type === "model/obj") {
    return parseObjMesh(rawBytes);
  }
  if (type === "model/gltf-binary" || type === "model/glb") {
    return parseGlbMesh(rawBytes);
  }
  return null;
}

// The rasterizer's fixed camera and light. Both are constants on purpose:
// any input the raster could read from the clock, the pointer, or device
// state would make the composed frame differ per lane and per run, and this
// lane's whole verification bar is bit-for-bit agreement. The view is a
// three-quarter front-left, which reads a mesh's depth and silhouette
// without the ambiguity of an axis-aligned view.
export const MESH_VIEW = Object.freeze({
  // Rotation applied before the orthographic projection, in radians.
  yaw: -0.62,
  pitch: 0.42,
  // The light direction in view space (normalized at use).
  light: Object.freeze([-0.42, 0.62, 0.66]),
  ambient: 0.34,
  diffuse: 0.66,
  // Coverage (in viewport fraction) the framing leaves as margin.
  margin: 0.06,
});

const MESH_BASE_COLOR = Object.freeze([198, 145, 255]);

/** The raster's own size caps: the pane never asks for more than its
 *  viewport, and a caller asking for more is refused (threat model). */
const MESH_RASTER_MAX = 4096;

/** The raster's work budget, counted in pixel samples.
 *
 *  MESH_CAPS bounds the PARSE. Raster cost is the pixel samples each triangle's
 *  screen-space bounding box covers, so a mesh well inside the triangle cap can
 *  still be pathological: many large, heavily overlapping triangles. Measured
 *  before this budget existed, 500k within-cap viewport-sized triangles cost
 *  ~12.5s of synchronous main-thread work — a frozen frame, not a preview, and
 *  exactly the freeze the threat model says the caps prevent.
 *
 *  Sized from measurements at 640x480, where samples cost ~2.1ns each:
 *  the densest REALISTIC mesh I could construct (a 262k-triangle torus) spends
 *  1.6M samples / 30ms, and a low-poly terrain spends 0.5M. 256M samples is
 *  ~160x that realistic ceiling, so real models keep their preview, while the
 *  worst admissible freeze is bounded to ~550ms instead of 12.5s.
 *
 *  Over-budget input is refused outright (null), so the pane paints its
 *  unavailable state instead of blocking the frame. */
export const MESH_RASTER_SAMPLE_BUDGET = 256_000_000;

/** The fixed camera and the framing it implies: rotate every vertex about the
 *  mesh's own centre, then scale the rotated XY bounds into the viewport less
 *  the margin, so the whole mesh is always visible. Returns null when the
 *  rotated geometry has no extent to frame. */
function meshFraming(mesh, width, height) {
  const { min, max } = mesh.bounds;
  const centerX = (min[0] + max[0]) / 2;
  const centerY = (min[1] + max[1]) / 2;
  const centerZ = (min[2] + max[2]) / 2;

  const cosYaw = Math.cos(MESH_VIEW.yaw);
  const sinYaw = Math.sin(MESH_VIEW.yaw);
  const cosPitch = Math.cos(MESH_VIEW.pitch);
  const sinPitch = Math.sin(MESH_VIEW.pitch);

  let rMinX = Infinity;
  let rMinY = Infinity;
  let rMaxX = -Infinity;
  let rMaxY = -Infinity;
  const rotated = new Float32Array(mesh.positions.length);
  for (let i = 0; i < mesh.positions.length; i += 3) {
    const dx = mesh.positions[i] - centerX;
    const dy = mesh.positions[i + 1] - centerY;
    const dz = mesh.positions[i + 2] - centerZ;
    const rx = dx * cosYaw + dz * sinYaw;
    const rz = dz * cosYaw - dx * sinYaw;
    const ry = dy * cosPitch - rz * sinPitch;
    const rz2 = rz * cosPitch + dy * sinPitch;
    rotated[i] = rx;
    rotated[i + 1] = ry;
    rotated[i + 2] = rz2;
    if (rx < rMinX) rMinX = rx;
    if (ry < rMinY) rMinY = ry;
    if (rx > rMaxX) rMaxX = rx;
    if (ry > rMaxY) rMaxY = ry;
  }

  const span = Math.max(rMaxX - rMinX, rMaxY - rMinY);
  if (!(span > 0) || !Number.isFinite(span)) {
    return null;
  }
  const usableW = width * (1 - 2 * MESH_VIEW.margin);
  const usableH = height * (1 - 2 * MESH_VIEW.margin);
  const scale = Math.min(usableW / span, usableH / span);
  return {
    rotated,
    scale,
    offsetX: width / 2 - ((rMinX + rMaxX) / 2) * scale,
    offsetY: height / 2 + ((rMinY + rMaxY) / 2) * scale,
  };
}

/** The fixed light, as a closure over its normalized direction. Shading is
 *  single-sided and clamped, so it is deterministic per face normal. */
function meshShade() {
  const lightLength = Math.hypot(
    MESH_VIEW.light[0],
    MESH_VIEW.light[1],
    MESH_VIEW.light[2],
  );
  const lightX = MESH_VIEW.light[0] / lightLength;
  const lightY = MESH_VIEW.light[1] / lightLength;
  const lightZ = MESH_VIEW.light[2] / lightLength;
  return (nx, ny, nz) => {
    const length = Math.hypot(nx, ny, nz);
    if (!(length > 0)) {
      return MESH_VIEW.ambient;
    }
    const dot = (nx * lightX + ny * lightY + nz * lightZ) / length;
    const lit = Math.max(0, Math.min(1, dot));
    return MESH_VIEW.ambient + MESH_VIEW.diffuse * lit;
  };
}

/** Fill one projected triangle's samples into the target, keeping the
 *  z-buffer. `tri` carries the screen-space corners and view-space depths. */
function fillTriangleSamples(tri, ctx) {
  const { p0x, p0y, p1x, p1y, p2x, p2y, az, bz, cz, cr, cg, cb } = tri;
  const { width, rgba, depth } = ctx;
  const invArea = 1 / tri.area;
  for (let py = tri.minPY; py <= tri.maxPY; py += 1) {
    const sampleY = py + 0.5;
    for (let px = tri.minPX; px <= tri.maxPX; px += 1) {
      const sampleX = px + 0.5;
      const w1 =
        ((sampleX - p0x) * (p2y - p0y) - (p2x - p0x) * (sampleY - p0y)) * invArea;
      const w2 =
        ((p1x - p0x) * (sampleY - p0y) - (sampleX - p0x) * (p1y - p0y)) * invArea;
      const w0 = 1 - w1 - w2;
      if (w0 < 0 || w1 < 0 || w2 < 0) {
        continue;
      }
      // View-space depth, larger = closer to the camera.
      const z = w0 * az + w1 * bz + w2 * cz;
      const index = py * width + px;
      if (!(z > depth[index])) {
        continue;
      }
      depth[index] = z;
      const out = index * 4;
      // Integer channels, clamped: the deterministic write.
      rgba[out] = cr;
      rgba[out + 1] = cg;
      rgba[out + 2] = cb;
      rgba[out + 3] = 255;
    }
  }
}

/** One triangle, from view space to written pixels.
 *
 *  Returns false when the mesh's remaining work budget cannot cover this
 *  triangle's bounding box — the caller abandons the whole raster, so an
 *  over-budget mesh is refused rather than painted halfway. The charge is
 *  taken BEFORE the pixel work, because the budget exists to bound the
 *  main-thread block time, not to report it after the fact. */
function rasterizeTriangle(base, ctx) {
  const { rotated } = ctx;
  const ax = rotated[base];
  const ay = rotated[base + 1];
  const az = rotated[base + 2];
  const bx = rotated[base + 3];
  const by = rotated[base + 4];
  const bz = rotated[base + 5];
  const cx = rotated[base + 6];
  const cy = rotated[base + 7];
  const cz = rotated[base + 8];

  // The face normal in view space, from the rotated geometry itself.
  const ux = bx - ax;
  const uy = by - ay;
  const uz = bz - az;
  const vx = cx - ax;
  const vy = cy - ay;
  const vz = cz - az;
  const nx = uy * vz - uz * vy;
  const ny = uz * vx - ux * vz;
  const nz = ux * vy - uy * vx;
  // Back-face cull: the camera looks down -z, so a face whose normal points
  // away cannot be seen. Culling keeps the z-buffer honest and makes the
  // shading single-sided.
  if (nz <= 0) {
    return true;
  }

  // Screen-space vertices (y flips: the scene's origin is top-left).
  const p0x = ax * ctx.scale + ctx.offsetX;
  const p0y = ctx.offsetY - ay * ctx.scale;
  const p1x = bx * ctx.scale + ctx.offsetX;
  const p1y = ctx.offsetY - by * ctx.scale;
  const p2x = cx * ctx.scale + ctx.offsetX;
  const p2y = ctx.offsetY - cy * ctx.scale;

  const area = (p1x - p0x) * (p2y - p0y) - (p2x - p0x) * (p1y - p0y);
  if (area === 0 || !Number.isFinite(area)) {
    return true;
  }

  // The barycentric bounding box, clamped to the viewport.
  const minPX = Math.max(0, Math.floor(Math.min(p0x, p1x, p2x)));
  const maxPX = Math.min(ctx.width - 1, Math.ceil(Math.max(p0x, p1x, p2x)));
  const minPY = Math.max(0, Math.floor(Math.min(p0y, p1y, p2y)));
  const maxPY = Math.min(ctx.height - 1, Math.ceil(Math.max(p0y, p1y, p2y)));
  if (minPX > maxPX || minPY > maxPY) {
    return true;
  }
  const samples = (maxPX - minPX + 1) * (maxPY - minPY + 1);
  if (samples > ctx.budget.left) {
    return false;
  }
  ctx.budget.left -= samples;

  // The three channel bytes are constant for the whole triangle, so they are
  // resolved once here rather than per covered pixel.
  const shadeByte = Math.round(
    255 * Math.max(0, Math.min(1, ctx.shade(nx, ny, nz))),
  );
  const cr = Math.max(0, Math.min(255, Math.round((MESH_BASE_COLOR[0] * shadeByte) / 255)));
  const cg = Math.max(0, Math.min(255, Math.round((MESH_BASE_COLOR[1] * shadeByte) / 255)));
  const cb = Math.max(0, Math.min(255, Math.round((MESH_BASE_COLOR[2] * shadeByte) / 255)));

  fillTriangleSamples(
    { p0x, p0y, p1x, p1y, p2x, p2y, az, bz, cz, area, minPX, maxPX, minPY, maxPY, cr, cg, cb },
    ctx,
  );
  return true;
}

/** The raster's option/size guards: a positive size inside the ceiling, and a
 *  mesh carrying the three fields the raster reads. Split out so the raster
 *  body reads as framing, loop, return. */
function rasterRequestValid(mesh, width, height) {
  if (!(width > 0 && height > 0)) {
    return false;
  }
  if (width > MESH_RASTER_MAX || height > MESH_RASTER_MAX) {
    return false;
  }
  return Boolean(mesh && mesh.positions && mesh.triangleCount > 0 && mesh.bounds);
}

/** Rasterize a parsed mesh into raw RGBA at the requested size.
 *
 *  Determinism is the load-bearing property, so every step is integer or
 *  IEEE-deterministic: the framing is a fixed camera, the shading is a fixed
 *  light with clamped arithmetic, and pixel writes round to integers before
 *  they land in the buffer. The z-buffer resolves depth per pixel so the
 *  result does not depend on triangle order. */
export function rasterizeMesh(mesh, options = {}) {
  const width = Math.floor(Number(options.width ?? 0));
  const height = Math.floor(Number(options.height ?? 0));
  if (!rasterRequestValid(mesh, width, height)) {
    return null;
  }

  const framing = meshFraming(mesh, width, height);
  if (!framing) {
    return null;
  }

  const ctx = {
    width,
    height,
    rgba: new Uint8Array(width * height * 4),
    depth: new Float32Array(width * height).fill(-Infinity),
    shade: meshShade(),
    budget: { left: MESH_RASTER_SAMPLE_BUDGET },
    ...framing,
  };

  for (let t = 0; t < mesh.triangleCount; t += 1) {
    if (!rasterizeTriangle(t * 9, ctx)) {
      return null;
    }
  }

  return { width, height, rgba: ctx.rgba };
}


// The model fetch: the document (file-info), the source url (the invoker's
// getModelSourceUrl — the presigned url to the RAW model bytes), the raw
// bytes, the mesh parse, the software raster, the bind. React's load states
// map the same way the drawing lane's do: a null url → unavailable, a
// thrown fetch → error, a resolved source → ready.
//
// The raster enters the runtime as RAW RGBA, not an encoded image: the
// mesh is rendered by the deterministic CPU rasterizer above, so encoding
// it to PNG and decoding it back inside insertImageAsset would put an
// encoder between the pixels we computed and the pixels the scene binds —
// and the D6 bit-for-bit bar compares exactly those pixels across lanes.
// insertRgbaAsset is that seam (the boot registers the id the same way).
/** Paint one terminal load state and present it. Every "this request is
 *  spent" exit routes here, so the three effects (the stat, the pane's phase,
 *  the composed frame) can never drift apart between arms. */
async function settleModelPhase(interactions, presentComposed, versionId, phase, statsKey) {
  if (statsKey) {
    stats()[statsKey] = (stats()[statsKey] ?? 0) + 1;
  }
  await interactions.apply_model_source(versionId, phase);
  await presentComposed();
}

/** Step 1: the document envelope, and the version id the source lane keys on.
 *  Returns `{kind}` where `spent` means the request is simply over — a 401 has
 *  already re-authed, a versionless file is React's not-ready path (no pane,
 *  no fake document). */
async function fetchModelDocument(id) {
  const infoResponse = await fetch(
    `/api/file-info?fileId=${encodeURIComponent(id)}`,
    { credentials: "same-origin" },
  );
  if (infoResponse.status === 401) {
    reAuth();
    return { kind: "reauth" };
  }
  if (!infoResponse.ok) {
    stats().errors += 1;
    return { kind: "spent" };
  }
  const info = await infoResponse.json();
  const versionId = String(info?.fileVersion?.id ?? "").trim();
  if (!versionId) {
    // React's versionless mount (file-explorer-view.tsx's else-branch) paints
    // "This file is not ready to view yet". The shell has no such file page,
    // so no pane opens and no document is adopted — the not-ready path.
    stats().modelsNotReady = (stats().modelsNotReady ?? 0) + 1;
    return { kind: "spent" };
  }
  return { kind: "ok", info, versionId };
}

/** Step 2: the presigned url to the raw bytes. A missing invoker degrades
 *  soft (the pane stays open on its empty viewport); a throwing invoker is an
 *  error, a falsy url is unavailable — React's distinction, preserved. */
async function fetchModelSourceUrl(id, versionId) {
  const actions = await loadServerActions();
  if (!actions?.getModelSourceUrl) {
    stats().modelSourceSkipped = (stats().modelSourceSkipped ?? 0) + 1;
    return { kind: "spent" };
  }
  try {
    const url = await actions.getModelSourceUrl({
      fileId: id,
      fileVersionId: versionId,
    });
    return { kind: "ok", url };
  } catch {
    return { kind: "error" };
  }
}

/** Step 3: the raw bytes. The url's own signature authenticates, so the
 *  request carries no credentials. */
async function fetchModelSourceBytes(url) {
  const response = await fetch(url, { credentials: "omit" });
  if (response.status === 401) {
    reAuth();
    return { kind: "reauth" };
  }
  if (!response.ok) {
    stats().modelSourceFailures = (stats().modelSourceFailures ?? 0) + 1;
    return { kind: "error" };
  }
  return { kind: "ok", bytes: new Uint8Array(await response.arrayBuffer()) };
}

/** Steps 2 and 3 composed: the source url, then the bytes behind it. Every
 *  early exit is settled here that needs a phase, so the caller only has to
 *  distinguish "the request is spent" from "here are the bytes". */
async function fetchModelBytes(id, versionId, interactions, presentComposed) {
  const source = await fetchModelSourceUrl(id, versionId);
  if (source.kind === "spent") {
    return { kind: "spent" };
  }
  if (source.kind === "error" || !source.url) {
    const phase = source.kind === "error" ? "error" : "unavailable";
    await settleModelPhase(interactions, presentComposed, versionId, phase);
    return { kind: "spent" };
  }
  const fetched = await fetchModelSourceBytes(source.url);
  if (fetched.kind === "reauth") {
    return { kind: "spent" };
  }
  if (fetched.kind === "error") {
    await settleModelPhase(interactions, presentComposed, versionId, "error");
    return { kind: "spent" };
  }
  return { kind: "bytes", bytes: fetched.bytes };
}

/** Step 5: hand the raster to the runtime through the raw-RGBA seam and bind
 *  the id it returns. A failed or absent bind is counted and leaves the pane on
 *  its empty viewport — it never invents a preview. */
async function bindModelRaster(raster, versionId, interactions, insertRgbaAsset) {
  let bound = null;
  try {
    bound = await insertRgbaAsset(
      raster.width,
      raster.height,
      raster.rgba,
      `model-${versionId}-preview`,
    );
  } catch (error) {
    console.warn(`model raster bind failed: ${error}`);
    stats().modelRasterFailures = (stats().modelRasterFailures ?? 0) + 1;
  }
  if (!bound) {
    stats().modelRasterFailures = (stats().modelRasterFailures ?? 0) + 1;
    return;
  }
  interactions.bind_model_preview(
    versionId,
    bound.synthetic,
    bound.width,
    bound.height,
  );
  stats().modelsDrawn = (stats().modelsDrawn ?? 0) + 1;
}

/** Adopt the document as the open intent, then make sure the surface shows the
 *  adoption: a composed present when the interaction changed anything, a plain
 *  publish when it did not. */
async function adoptModelDocument(id, info, interactions, presentComposed) {
  if (interactions.apply_model_info(id, JSON.stringify(info)) > 0) {
    await presentComposed();
  } else {
    publish(interactions);
  }
}

/** Steps 4-6: parse the bytes, raster them at the proof's resolution, and bind
 *  the result. A mesh we cannot read, or one whose pixel work exceeds the
 *  raster budget, reports unavailable rather than pretending or freezing.
 *  Returns false when nothing was drawn, so the caller stops before "ready". */
async function drawModelMesh({
  bytes,
  mimeType,
  versionId,
  interactions,
  presentComposed,
  insertRgbaAsset,
}) {
  const mesh = parseModelMesh(bytes, mimeType ?? "");
  // Sized to the pane viewport's aspect at the proof's resolution, clamped by
  // the rasterizer's own ceiling.
  const raster = mesh ? rasterizeMesh(mesh, { width: 640, height: 480 }) : null;
  if (!raster) {
    await settleModelPhase(
      interactions,
      presentComposed,
      versionId,
      "unavailable",
      "modelParseFailures",
    );
    return false;
  }
  // A boot without the raw-RGBA seam degrades soft (the pdf rule).
  if (typeof insertRgbaAsset === "function") {
    await bindModelRaster(raster, versionId, interactions, insertRgbaAsset);
  }
  return true;
}

export async function fetchModelDrawing(
  fileId,
  interactions,
  presentComposed,
  insertRgbaAsset,
) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  try {
    const id = String(fileId ?? "").trim();
    if (!id) {
      stats().modelsSkipped = (stats().modelsSkipped ?? 0) + 1;
      return;
    }

    // 1. The document: the adopt IS the open intent.
    const doc = await fetchModelDocument(id);
    if (doc.kind !== "ok") {
      return;
    }
    const { info, versionId } = doc;
    await adoptModelDocument(id, info, interactions, presentComposed);

    // 2-3. The source url, then the raw bytes.
    const source = await fetchModelBytes(id, versionId, interactions, presentComposed);
    if (source.kind !== "bytes") {
      return;
    }

    // 4-6. The mesh, the raster, the bind.
    const drawn = await drawModelMesh({
      bytes: source.bytes,
      mimeType: info?.file?.mimeType,
      versionId,
      interactions,
      presentComposed,
      insertRgbaAsset,
    });
    if (!drawn) {
      return;
    }
    await settleModelPhase(interactions, presentComposed, versionId, "ready");
  } catch (error) {
    console.warn(`model drawing fetch failed: ${error}`);
    stats().errors += 1;
  }
}

export async function attachNomicData({
  interactions,
  presentComposed,
  insertImageAsset,
  insertRgbaAsset,
}) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  publish(interactions);
  // Global-search parity: the viewer's personal uploads folder id (the
  // provider's own mount fetch; the row specials read it).
  (async () => {
    const actions = await loadServerActions();
    if (!actions?.getPersonalUploadsFolderId) return;
    try {
      const id = await actions.getPersonalUploadsFolderId();
      if (id && interactions.set_personal_uploads_folder_id(String(id))) {
        presentComposed();
      }
    } catch (error) {
      console.warn(`personal uploads id failed: ${error}`);
      stats().errors += 1;
    }
  })();
  // Projects second pass: the viewer's user id (React's auth context's
  // userId — the Create-project-from-files gate's owner comparisons read
  // it). A null read keeps the gates fail-closed.
  (async () => {
    const actions = await loadServerActions();
    if (!actions?.getViewerId) return;
    try {
      const id = await actions.getViewerId();
      if (id && interactions.set_viewer_id(String(id))) {
        presentComposed();
      }
      // The same auth userId keys React's sticky composer storage.
      await adoptComposerUser(id ? String(id) : null, interactions, presentComposed);
    } catch (error) {
      console.warn(`viewer id failed: ${error}`);
      stats().errors += 1;
    }
  })();
  await fetchGreeting(interactions, presentComposed);
  await fetchPersonalUploadsFolderId(interactions);
  await fetchWritableProjects(interactions);
  await fetchAgentList(interactions, presentComposed);
  // Misc parity: the full-frame pages' attach-time scan (each gate's
  // own redirect truth decides whether its screen opens) and the
  // pages' observables.
  void fetchMiscPageData(interactions, presentComposed);
  wireMiscObservables(interactions, presentComposed);
  // Misc parity: the /welcome/[step] stepper — its attach-time scan (only
  // when the address IS a step route; the page 404s a step the viewer is
  // not served, and the scan's null keeps the dashboard) and its own
  // observables.
  const welcomeStepRoute = welcomeStepFromPath(globalThis.location?.pathname);
  if (welcomeStepRoute) {
    void fetchWelcomeStepPageData(welcomeStepRoute, interactions, presentComposed);
  }
  wireWelcomeStepObservables(interactions, presentComposed);
  openListWatch(interactions, presentComposed);
  wireCoreUse(interactions, presentComposed, insertImageAsset);
  // Onboarding parity: the sidebar pref lane (React's localStorage
  // listeners), the attach-time settings load (the callout renders on
  // every dashboard page), and the gallery's PNG registry (the loaded-
  // asset rule; the misses drop, never fatally).
  wireOnboardingSidebarPref(interactions, presentComposed);
  void fetchGettingStartedSettings(interactions, presentComposed);
  void registerOnboardingGallery(insertImageAsset);
  // Round 8: the five flags' attach-time loads (pins, picker rows,
  // interactive history) — soft-skipped while the invoker is unserved.
  void wireFlags(interactions, presentComposed);
  globalThis.__luvatrixNomicDataBridge = {
    driveUploadFiles,
    parseUploadFiles,
  };
  globalThis.__luvatrixNomicDataHandle = {
    interactions,
    presentComposed,
  };
  return { stats: () => stats() };
}

// ── Tags slice 3: the scanned tags list ─────────────────────────────────────
// The tags surface reads the tags list through the invoker's getTags() (the
// listTags action — the Indexed badge's source), falling back to the /tags
// page's server-rendered flight scan (getTagsPageData) on servers without
// the action yet, and feeds the wasm state's apply_tags_page_data. Writes
// ride the same invoker (createTag / addFilesToTag / toggleTagIndexed).
// Soft-degrading like every lane: a missing invoker or a failed scan leaves
// the painted surface alive.
// ── Onboarding parity: the getting-started lanes (LPM-13) ───────────────────
// The getting-started surfaces read the settings through the invoker's
// getGettingStartedSettings() (action-first, scanRoutes ['/onboarding']),
// falling back to the /onboarding page's server-rendered scan
// (getOnboardingPageData) on servers without the read action yet, and feed
// the wasm state's apply_getting_started_settings. The writes ride the
// same invoker (completeOnboardingTask / setCurrentOnboardingTask); the
// shell's optimistic local apply mirrors the server's semantics, the
// one-shot observables carry the real calls, and the returned truth
// re-adopts. Soft-degrading like every lane: a missing invoker or a
// failed read leaves the painted surfaces alive.

export async function fetchGettingStartedSettings(interactions, presentComposed) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  try {
    const actions = await loadServerActions();
    if (!actions?.getGettingStartedSettings && !actions?.getOnboardingPageData) {
      stats().onboardingSkipped = (stats().onboardingSkipped ?? 0) + 1;
      return;
    }
    let settings = null;
    if (actions.getGettingStartedSettings) {
      try {
        settings = await actions.getGettingStartedSettings();
      } catch {
        // No resolved read id on this server yet — the page scan answers.
      }
    }
    if (!settings && actions.getOnboardingPageData) {
      settings = await actions.getOnboardingPageData();
    }
    if (!settings) {
      stats().onboardingSkipped = (stats().onboardingSkipped ?? 0) + 1;
      return;
    }
    stats().onboardingFetches = (stats().onboardingFetches ?? 0) + 1;
    const adopted = interactions.apply_getting_started_settings(
      JSON.stringify(settings),
    );
    if (adopted > 0) {
      await presentComposed();
    } else {
      publish(interactions);
    }
  } catch (error) {
    console.warn(`getting-started fetch failed: ${error}`);
    stats().errors += 1;
  }
}

async function adoptOnboardingSettings(
  settings,
  interactions,
  presentComposed,
) {
  if (!settings) {
    void fetchGettingStartedSettings(interactions, presentComposed);
    return;
  }
  const adopted = interactions.apply_getting_started_settings(
    JSON.stringify(settings),
  );
  if (adopted > 0) {
    await presentComposed();
  } else {
    publish(interactions);
  }
}

// The learn-basics Continue (React's completeOnboardingTask): the real
// action call, then the returned settings re-adopt (the server truth).
async function commitOnboardingTask(taskId, interactions, presentComposed) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  const actions = await loadServerActions();
  if (!actions?.completeOnboardingTask) {
    stats().onboardingWritesSkipped = (stats().onboardingWritesSkipped ?? 0) + 1;
    return;
  }
  try {
    const settings = await actions.completeOnboardingTask({ taskId });
    stats().onboardingWritesOk = (stats().onboardingWritesOk ?? 0) + 1;
    await adoptOnboardingSettings(settings, interactions, presentComposed);
  } catch (error) {
    console.warn(`complete onboarding task failed: ${error}`);
    stats().errors += 1;
    void fetchGettingStartedSettings(interactions, presentComposed);
  }
}

// A progress row's start (React's setCurrentOnboardingTask): the real
// action call, then the returned settings re-adopt.
async function startOnboardingTaskRemote(taskId, interactions, presentComposed) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  const actions = await loadServerActions();
  if (!actions?.setCurrentOnboardingTask) {
    stats().onboardingWritesSkipped = (stats().onboardingWritesSkipped ?? 0) + 1;
    return;
  }
  try {
    const settings = await actions.setCurrentOnboardingTask({ taskId });
    stats().onboardingWritesOk = (stats().onboardingWritesOk ?? 0) + 1;
    await adoptOnboardingSettings(settings, interactions, presentComposed);
  } catch (error) {
    console.warn(`start onboarding task failed: ${error}`);
    stats().errors += 1;
    void fetchGettingStartedSettings(interactions, presentComposed);
  }
}

// Onboarding parity: the sidebar pref lane — React's
// getting-started-sidebar-visibility (the exact storage key and the same
// two listeners: the custom change event and the storage event).
const GETTING_STARTED_SIDEBAR_VISIBLE_KEY = "getting-started-sidebar-visible";
const GETTING_STARTED_SIDEBAR_VISIBLE_EVENT =
  "getting-started-sidebar-visible-change";

function readShowGuideInSidebar() {
  try {
    const storage = globalThis.localStorage;
    const stored = storage?.getItem(GETTING_STARTED_SIDEBAR_VISIBLE_KEY);
    if (stored === null || stored === undefined) {
      storage?.setItem(GETTING_STARTED_SIDEBAR_VISIBLE_KEY, "true");
      return true;
    }
    return stored !== "false";
  } catch {
    return true;
  }
}

function wireOnboardingSidebarPref(interactions, presentComposed) {
  const apply = () => {
    if (interactions.set_onboarding_sidebar_pref(readShowGuideInSidebar())) {
      presentComposed();
    } else {
      publish(interactions);
    }
  };
  apply();
  globalThis.addEventListener?.(
    GETTING_STARTED_SIDEBAR_VISIBLE_EVENT,
    apply,
  );
  globalThis.addEventListener?.("storage", (event) => {
    if (event.key === GETTING_STARTED_SIDEBAR_VISIBLE_KEY) {
      apply();
    }
  });
}

// The gallery's PNGs ride the same-origin fetch + the insertImageAsset
// registry (the pdf-raster precedent): the image nodes carry stable ids
// (onboarding-<slug>), an unloaded id drops at render — never fatal.
const ONBOARDING_GALLERY_SLUGS = [
  "drawingreviews",
  "specsanddrawings",
  "codecompliance",
  "proposals",
  "submittals",
];

async function registerOnboardingGallery(insertImageAsset) {
  if (typeof insertImageAsset !== "function") {
    return;
  }
  for (const slug of ONBOARDING_GALLERY_SLUGS) {
    try {
      const response = await fetch(`/onboarding/${slug}.png`, {
        credentials: "same-origin",
      });
      if (!response.ok) {
        stats().onboardingImageMisses =
          (stats().onboardingImageMisses ?? 0) + 1;
        continue;
      }
      const bytes = await response.arrayBuffer();
      await insertImageAsset(bytes, `onboarding-${slug}`);
      stats().onboardingImages = (stats().onboardingImages ?? 0) + 1;
    } catch (error) {
      console.warn(`onboarding image failed: ${error}`);
      stats().errors += 1;
    }
  }
}

export async function fetchTags(interactions, presentComposed) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  try {
    const actions = await loadServerActions();
    if (!actions?.getTags && !actions?.getTagsPageData) {
      stats().tagsSkipped = (stats().tagsSkipped ?? 0) + 1;
      return;
    }
    let tags = null;
    if (actions.getTags) {
      try {
        tags = await actions.getTags();
      } catch {
        // No listTags action on this server yet — the page scan answers.
      }
    }
    if (!tags && actions.getTagsPageData) {
      tags = await actions.getTagsPageData();
    }
    stats().tagsFetches = (stats().tagsFetches ?? 0) + 1;
    const adopted = interactions.apply_tags_page_data(JSON.stringify(tags));
    if (adopted > 0) {
      await presentComposed();
    } else {
      publish(interactions);
    }
  } catch (error) {
    console.warn(`tags scan failed: ${error}`);
    stats().errors += 1;
  }
}

// ── Developer parity: the /dev tools landing's scan lane ────────────────────
// The landing (apps/drive-next/src/app/dev/(tools)/page.tsx) is
// sysadmin-gated and renders its stats INLINE — the component's own
// getStats() prisma counts, no named flight prop, no list action, no API
// route. The invoker's getDevPageData() reads the page's own flight scan
// (extractDevPageData) and this lane feeds the wasm state's
// apply_dev_page_data; the paint follows (the chrome paints React's own
// loading shape until the scan lands). Soft-degrading like every lane: a
// missing invoker or a failed scan leaves the surface alive, and the
// shared reAuth handles an expired session.
export async function fetchDevPageData(interactions, presentComposed) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  try {
    const actions = await loadServerActions();
    if (!actions?.getDevPageData) {
      stats().devSkipped = (stats().devSkipped ?? 0) + 1;
      return;
    }
    const page = await actions.getDevPageData();
    stats().devFetches = (stats().devFetches ?? 0) + 1;
    const adopted = interactions.apply_dev_page_data(JSON.stringify(page));
    if (adopted > 0) {
      await presentComposed();
    } else {
      publish(interactions);
    }
  } catch (error) {
    console.warn(`dev landing scan failed: ${error}`);
    stats().errors += 1;
  }
}

// ── Drive slice 1: the drive directory lanes ────────────────────────────────
// The drive area reads the React explorer's own server actions through the
// invoker: readBrowserDirectory (the provider's every-navigation read) and,
// for a row whose shape carried no path, resolveExplorerLocation (the same
// resolve the provider runs before browsing). The FilesystemResult envelope
// unwraps here like React's unwrapFilesystemResult: only the success status
// applies; an unavailable target or a failed call leaves the painted surface
// alive (soft-degrading like every lane).
export async function fetchDriveDirectory(nav, interactions, presentComposed) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  lastDriveFetch = nav;
  try {
    const actions = await loadServerActions();
    if (!actions?.readBrowserDirectory) {
      stats().driveSkipped = (stats().driveSkipped ?? 0) + 1;
      return;
    }
    let path = nav?.path ?? null;
    if (!path && nav?.id) {
      const resolved = await actions.resolveExplorerLocation(nav.id);
      if (resolved?.status !== "success") {
        stats().driveUnavailable = (stats().driveUnavailable ?? 0) + 1;
        return;
      }
      path = resolved.value;
    }
    if (!path) {
      stats().driveUnavailable = (stats().driveUnavailable ?? 0) + 1;
      return;
    }
    const page = await actions.readBrowserDirectory({ path });
    if (page?.status !== "success") {
      // React's "Could not open this location" case: the explorer keeps
      // its painted state; so does the shell.
      stats().driveUnavailable = (stats().driveUnavailable ?? 0) + 1;
      return;
    }
    stats().driveFetches = (stats().driveFetches ?? 0) + 1;
    const adopted = interactions.apply_drive_directory(
      JSON.stringify(page.value),
      Date.now(),
    );
    if (adopted > 0) {
      await presentComposed();
    } else {
      publish(interactions);
    }
  } catch (error) {
    console.warn(`drive directory fetch failed: ${error}`);
    stats().errors += 1;
  }
}

// ── Drive slice 2: the row menu's write lanes ───────────────────────────────
// The same actions the React row menu and its dialogs call, through the
// invoker; every mutation refetches the current directory page (the
// driveNav key the observer already dedups on — a manual refetch bumps
// nothing, it just re-runs the same read).

/** The drive area's current fetch (re-run after mutations). */
let lastDriveFetch = null;

/** The move picker's current fetch (re-run after its mutations). */
let lastMoveFetch = null;

/** The drive search's debounce timer (React's 300ms) and its in-flight
 * generation guard. */
let driveSearchTimer = null;
let driveSearchGeneration = 0;

/** The invite typeahead's debounce timer and generation guard. */
let inviteTimer = null;
let inviteGeneration = 0;

function refetchDriveDirectory(interactions, presentComposed) {
  if (!lastDriveFetch) return;
  void fetchDriveDirectory(lastDriveFetch, interactions, presentComposed);
}

/** Download a stored file's original — the same GET lane React's
 * use-file-download drives: the route answers {url}, and the browser
 * saves it from a new tab (PDF.js can't replace the page). */
async function driveDownload(fileId) {
  try {
    const response = await fetch(`/api/download?fileId=${encodeURIComponent(fileId)}`, {
      headers: { Accept: "application/json" },
      credentials: "same-origin",
    });
    const body = await response.json().catch(() => null);
    if (!response.ok) {
      stats().errors += 1;
      console.warn(
        typeof body?.error === "string"
          ? body.error
          : `download failed (${response.status})`,
      );
      return;
    }
    if (typeof body?.url !== "string" || body.url.length === 0) {
      stats().errors += 1;
      return;
    }
    stats().driveDownloads = (stats().driveDownloads ?? 0) + 1;
    const link = document.createElement("a");
    link.href = body.url;
    link.target = "_blank"; // PDF.js opens even attachments in place of the page
    link.rel = "noopener";
    document.body.append(link);
    link.click();
    link.remove();
  } catch (error) {
    console.warn(`download failed: ${error}`);
    stats().errors += 1;
  }
}

/** Start a session with the file attached — createAssistantSessionAction
 * with fileIds (the Drive Start-session flow); the created session binds
 * into the chat surface the navigation already landed on. */
async function driveStartSession(fileId, interactions, presentComposed) {
  try {
    const actions = await loadServerActions();
    if (!actions?.createAssistantSession) {
      stats().driveSkipped = (stats().driveSkipped ?? 0) + 1;
      return;
    }
    const envelope = await actions.createAssistantSession({ fileIds: [fileId] });
    const id = envelope?.data?.id;
    if (!id) {
      stats().errors += 1;
      return;
    }
    stats().driveSessions = (stats().driveSessions ?? 0) + 1;
    interactions.bind_session(id);
    await presentComposed();
    await fetchAgentList(interactions, presentComposed);
  } catch (error) {
    console.warn(`start session failed: ${error}`);
    stats().errors += 1;
  }
}

/** Index a document or folder (the Index dialog's confirm path — the
 * action returns VOID, so resolution itself is the success signal). The
 * page refetches so the status dots return to the truth. */
async function driveIndexDocument(fileId, interactions, presentComposed) {
  await runDriveIndex("indexDocument", fileId, interactions, presentComposed);
}

/** Relaunch a file's failed indexing operations. The page refetches the
 * same way. */
async function driveRelaunchIndexing(fileId, interactions, presentComposed) {
  await runDriveIndex("relaunchIndexing", fileId, interactions, presentComposed);
}

/** The shared index lane: dial the action, count it, refetch. */
async function runDriveIndex(action, fileId, interactions, presentComposed) {
  try {
    const actions = await loadServerActions();
    if (!actions?.[action]) {
      stats().driveSkipped = (stats().driveSkipped ?? 0) + 1;
      return;
    }
    await actions[action](fileId);
    stats().driveIndexes = (stats().driveIndexes ?? 0) + 1;
    refetchDriveDirectory(interactions, presentComposed);
  } catch (error) {
    console.warn(`${action} failed: ${error}`);
    stats().errors += 1;
  }
}

/** Delete a file/folder (soft) after the menu's confirmation step — the
 * React menu's handleDelete rule: a partial folder delete answers
 * {success: false} with deletedCount > 0 and still refetches (the rows
 * that did delete must leave the list). */
async function driveDelete(fileId, interactions, presentComposed) {
  try {
    const actions = await loadServerActions();
    if (!actions?.deleteFile) {
      stats().driveSkipped = (stats().driveSkipped ?? 0) + 1;
      return;
    }
    const result = await actions.deleteFile(fileId);
    const deleted = result?.success === true || (result?.deletedCount ?? 0) > 0;
    if (deleted) {
      stats().driveDeletes = (stats().driveDeletes ?? 0) + 1;
    } else {
      stats().errors += 1;
    }
    refetchDriveDirectory(interactions, presentComposed);
  } catch (error) {
    console.warn(`delete failed: ${error}`);
    stats().errors += 1;
    refetchDriveDirectory(interactions, presentComposed);
  }
}

/** Commit a rename — actions.renameFile, then the refetch (the React
 * menu's optimistic setFiles is the refetch here: the truth lands and
 * repaints). */
async function driveRename(fileId, name, interactions, presentComposed) {
  try {
    const actions = await loadServerActions();
    if (!actions?.renameFile) {
      stats().driveSkipped = (stats().driveSkipped ?? 0) + 1;
      return;
    }
    await actions.renameFile(fileId, name);
    stats().driveRenames = (stats().driveRenames ?? 0) + 1;
    refetchDriveDirectory(interactions, presentComposed);
  } catch (error) {
    console.warn(`rename failed: ${error}`);
    stats().errors += 1;
    refetchDriveDirectory(interactions, presentComposed);
  }
}

// ── Drive slice 2: the capability lane ──────────────────────────────────────
// The row-menu capability rule's own input: the viewer's personal uploads
// folder id, fetched once at attach (the React provider's mount-time
// read) and adopted into the wasm state. Soft-degrading like every lane.
async function fetchPersonalUploadsFolderId(interactions) {
  try {
    const actions = await loadServerActions();
    if (!actions?.getPersonalUploadsFolderId) {
      stats().driveSkipped = (stats().driveSkipped ?? 0) + 1;
      return;
    }
    const envelope = await actions.getPersonalUploadsFolderId();
    if (envelope?.status !== "success") return;
    const id = typeof envelope.value === "string" ? envelope.value : "";
    interactions.set_personal_uploads_folder_id(id);
  } catch (error) {
    console.warn(`personal uploads read failed: ${error}`);
    stats().errors += 1;
  }
}

// ── Drive slice 3: the move picker's lanes ──────────────────────────────────
// The picker is the drive lanes' second consumer: its own browse rides the
// same readBrowserDirectory read (the project scope riding both the resolve
// and the read), the root switcher's rows ride getWritableProjects, the
// create capture dials createFolder, and the commit dials moveFiles — every
// mutation refetching the page it mutated.

/** The writable projects for the root switcher (React's dialog fetches
 * them on mount). */
async function fetchWritableProjects(interactions) {
  try {
    const actions = await loadServerActions();
    if (!actions?.getWritableProjects) {
      stats().driveSkipped = (stats().driveSkipped ?? 0) + 1;
      return;
    }
    const envelope = await actions.getWritableProjects();
    if (envelope?.status !== "success") return;
    stats().moveFetches = (stats().moveFetches ?? 0) + 1;
    interactions.apply_move_projects(JSON.stringify(envelope.value));
  } catch (error) {
    console.warn(`writable projects read failed: ${error}`);
    stats().errors += 1;
  }
}

/** The picker's directory page: resolve an id location first (scoped when
 * a project root is in play), then read the page (scoped the same way),
 * and feed the wasm state's picker. */
export async function fetchMoveDirectory(nav, interactions, presentComposed) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  lastMoveFetch = nav;
  try {
    const actions = await loadServerActions();
    if (!actions?.readBrowserDirectory) {
      stats().driveSkipped = (stats().driveSkipped ?? 0) + 1;
      return;
    }
    const scope = nav?.projectId ? { projectId: nav.projectId } : {};
    let path = nav?.path ?? null;
    if (!path && nav?.id) {
      const resolved = await actions.resolveExplorerLocation(nav.id, scope);
      if (resolved?.status !== "success") {
        stats().driveUnavailable = (stats().driveUnavailable ?? 0) + 1;
        return;
      }
      path = resolved.value;
    }
    if (!path) {
      stats().driveUnavailable = (stats().driveUnavailable ?? 0) + 1;
      return;
    }
    const page = await actions.readBrowserDirectory({ ...scope, path });
    if (page?.status !== "success") {
      stats().driveUnavailable = (stats().driveUnavailable ?? 0) + 1;
      return;
    }
    stats().moveFetches = (stats().moveFetches ?? 0) + 1;
    const adopted = interactions.apply_move_directory(
      JSON.stringify(page.value),
      Date.now(),
    );
    if (adopted > 0) {
      await presentComposed();
    } else {
      publish(interactions);
    }
  } catch (error) {
    console.warn(`move directory fetch failed: ${error}`);
    stats().errors += 1;
  }
}

/** A project root the viewer never opened: ensureProjectRootFolder
 * creates it, then the picker reads the new root in the project's
 * namespace. */
async function driveEnsureProjectRoot(projectId, interactions, presentComposed) {
  try {
    const actions = await loadServerActions();
    if (!actions?.ensureProjectRootFolder) {
      stats().driveSkipped = (stats().driveSkipped ?? 0) + 1;
      return;
    }
    const result = await actions.ensureProjectRootFolder({ projectId });
    const folderId = result?.folderId;
    if (!folderId) {
      stats().errors += 1;
      return;
    }
    await fetchMoveDirectory(
      { id: folderId, projectId, seq: Date.now() },
      interactions,
      presentComposed,
    );
  } catch (error) {
    console.warn(`ensure project root failed: ${error}`);
    stats().errors += 1;
  }
}

/** The create-folder capture's commit: createFolder under the viewed
 * folder, then the picker's page refetches (the new folder lands in the
 * list; the destination follows the view). */
async function driveCreateFolder(parentId, name, interactions, presentComposed) {
  try {
    const actions = await loadServerActions();
    if (!actions?.createFolder) {
      stats().driveSkipped = (stats().driveSkipped ?? 0) + 1;
      return;
    }
    await actions.createFolder(parentId, name);
    stats().moveCreates = (stats().moveCreates ?? 0) + 1;
    refetchMoveDirectory(interactions, presentComposed);
  } catch (error) {
    console.warn(`create folder failed: ${error}`);
    stats().errors += 1;
    refetchMoveDirectory(interactions, presentComposed);
  }
}

/** The picker's own refetch (the last move fetch re-runs). */
function refetchMoveDirectory(interactions, presentComposed) {
  if (!lastMoveFetch) return;
  void fetchMoveDirectory(lastMoveFetch, interactions, presentComposed);
}

/** Projects second pass: the create wizard's second step — the carried
 * files MOVE into the new project's root folder. ensureProjectRootFolder
 * resolves (or creates) the folder first; moveFiles carries the whole
 * batch (the same actions React's handleSubmit calls, in the same
 * order). Returns whether every step landed — a failure leaves the
 * caller on React's filesFailed path (the project is created, the
 * redirect still happens). */
async function createProjectFilesStep(projectId, fileIds, actions) {
  if (!actions?.ensureProjectRootFolder || !actions?.moveFiles) {
    return false;
  }
  try {
    const ensured = await actions.ensureProjectRootFolder(projectId);
    const folderId = ensured?.folderId;
    if (!folderId) {
      return false;
    }
    const moved = await actions.moveFiles(fileIds, folderId);
    if (moved?.success === false) {
      return false;
    }
    stats().projectCreateFilesMoved =
      (stats().projectCreateFilesMoved ?? 0) + fileIds.length;
    return true;
  } catch (error) {
    console.warn(`create-project files move failed: ${error}`);
    return false;
  }
}

/** The Move-here commit: moveFiles with the item and the destination
 * folder, then the LIST refetches so the moved item leaves it (the picker
 * is already closed by the state's own arm). */
async function driveMoveCommit(fileId, destination, interactions, presentComposed) {
  try {
    const actions = await loadServerActions();
    if (!actions?.moveFiles) {
      stats().driveSkipped = (stats().driveSkipped ?? 0) + 1;
      return;
    }
    const result = await actions.moveFiles([fileId], destination);
    if (result?.success === false) {
      stats().errors += 1;
      console.warn(String(result.error ?? "the move failed"));
      return;
    }
    stats().moveCommits = (stats().moveCommits ?? 0) + 1;
    refetchDriveDirectory(interactions, presentComposed);
  } catch (error) {
    console.warn(`move failed: ${error}`);
    stats().errors += 1;
    refetchDriveDirectory(interactions, presentComposed);
  }
}

/** The delete flow's Move hand-off: open the picker's session mode, then
 * fetch the session's uploads through the same getSessionUploads lane the
 * delete check rides and fill the carried files. A failed fetch leaves
 * the picker pending (the request stays published — the pdfRequest
 * rule). */
async function driveSessionMove(sessionId, interactions, presentComposed) {
  try {
    interactions.begin_session_move(sessionId);
    await presentComposed();
    const actions = await loadServerActions();
    if (!actions) {
      stats().moveHandoffsSkipped = (stats().moveHandoffsSkipped ?? 0) + 1;
      return;
    }
    const result = await actions.invoke("getSessionUploads", { sessionId });
    if (result?.uploads) {
      const filled = interactions.fill_move_session_uploads(
        JSON.stringify(result.uploads),
      );
      stats().moveHandoffFiles = (stats().moveHandoffFiles ?? 0) + filled;
      await presentComposed();
    }
  } catch (error) {
    console.warn(`session move hand-off failed: ${error}`);
    stats().errors += 1;
  }
}

// ── Drive slice 3: the share panel's lanes ──────────────────────────────────
// The Permissions surface rides the invoker: the read lands the panel's
// info, and every mutation refetches it (React's loadInfo rule).

/** The share panel's current read (re-run after its mutations). */
let lastShareFileId = null;

/** The sharing read: getFileSharingInfo lands the panel's info. */
async function fetchSharingInfo(fileId, interactions, presentComposed) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  try {
    const actions = await loadServerActions();
    if (!actions?.getFileSharingInfo) {
      stats().driveSkipped = (stats().driveSkipped ?? 0) + 1;
      return;
    }
    const info = await actions.getFileSharingInfo(fileId);
    stats().shareReads = (stats().shareReads ?? 0) + 1;
    const adopted = interactions.apply_sharing_info(JSON.stringify(info));
    if (adopted > 0) {
      await presentComposed();
    } else {
      publish(interactions);
    }
  } catch (error) {
    console.warn(`sharing read failed: ${error}`);
    stats().errors += 1;
  }
}

function refetchSharingInfo(interactions, presentComposed) {
  if (!lastShareFileId) return;
  void fetchSharingInfo(lastShareFileId, interactions, presentComposed);
}

/** The copy link: the drive route into the clipboard (React's
 * handleCopyLink; the toast is the React app's own UI). */
async function driveShareCopyLink(copyLink) {
  try {
    const origin = `${globalThis.location.protocol}//${globalThis.location.host}`;
    await navigator.clipboard.writeText(`${origin}${copyLink}`);
    stats().shareCopies = (stats().shareCopies ?? 0) + 1;
  } catch (error) {
    console.warn(`copy link failed: ${error}`);
    stats().errors += 1;
  }
}

/** The role upsert: addFileCollaborator by the collaborator's email (the
 * same action React's role change rides), then the info refetches. */
async function driveShareRole(userId, access, interactions, presentComposed) {
  try {
    const actions = await loadServerActions();
    if (!actions?.addFileCollaborator) {
      stats().driveSkipped = (stats().driveSkipped ?? 0) + 1;
      return;
    }
    const shareState = readState();
    const people = shareState?.driveShare?.info?.collaborators ?? [];
    const person = people.find((entry) => entry.userId === userId);
    if (!person?.email) {
      stats().errors += 1;
      return;
    }
    const result = await actions.addFileCollaborator(lastShareFileId, {
      email: person.email,
      access,
    });
    if (result?.success === false) {
      stats().errors += 1;
      console.warn(String(result.error ?? "the access change failed"));
    } else {
      stats().shareRoles = (stats().shareRoles ?? 0) + 1;
    }
    refetchSharingInfo(interactions, presentComposed);
  } catch (error) {
    console.warn(`access change failed: ${error}`);
    stats().errors += 1;
    refetchSharingInfo(interactions, presentComposed);
  }
}

/** The revoke: removeFileCollaborator by the collaborator's user id, then
 * the info refetches (an inherited access answers {success:false} with
 * the backend's reason — surfaced, never a false success). */
async function driveShareRemove(userId, interactions, presentComposed) {
  try {
    const actions = await loadServerActions();
    if (!actions?.removeFileCollaborator) {
      stats().driveSkipped = (stats().driveSkipped ?? 0) + 1;
      return;
    }
    const result = await actions.removeFileCollaborator(lastShareFileId, {
      collaboratorUserId: userId,
    });
    if (result?.success === false) {
      stats().errors += 1;
      console.warn(String(result.error ?? "the remove failed"));
    } else {
      stats().shareRemoves = (stats().shareRemoves ?? 0) + 1;
    }
    refetchSharingInfo(interactions, presentComposed);
  } catch (error) {
    console.warn(`remove failed: ${error}`);
    stats().errors += 1;
    refetchSharingInfo(interactions, presentComposed);
  }
}

/** The org scope save: setFileGeneralAccess — invited-only is null (the
 * action's own shape), then the info refetches. */
async function driveShareOrgScope(scope, interactions, presentComposed) {
  try {
    const actions = await loadServerActions();
    if (!actions?.setFileGeneralAccess) {
      stats().driveSkipped = (stats().driveSkipped ?? 0) + 1;
      return;
    }
    const access = scope === "none" ? null : scope;
    await actions.setFileGeneralAccess(lastShareFileId, access);
    stats().shareScopes = (stats().shareScopes ?? 0) + 1;
    refetchSharingInfo(interactions, presentComposed);
  } catch (error) {
    console.warn(`scope save failed: ${error}`);
    stats().errors += 1;
    refetchSharingInfo(interactions, presentComposed);
  }
}

/** The invite commit: addFileCollaborator by the typed email with the
 * capture's access level, then the info refetches (the new collaborator
 * lands in the list). */
async function driveShareInvite(email, access, interactions, presentComposed) {
  try {
    const actions = await loadServerActions();
    if (!actions?.addFileCollaborator) {
      stats().driveSkipped = (stats().driveSkipped ?? 0) + 1;
      return;
    }
    const result = await actions.addFileCollaborator(lastShareFileId, {
      email,
      access,
    });
    if (result?.success === false) {
      stats().errors += 1;
      console.warn(String(result.error ?? "the invite failed"));
    } else {
      stats().shareInvites = (stats().shareInvites ?? 0) + 1;
    }
    refetchSharingInfo(interactions, presentComposed);
  } catch (error) {
    console.warn(`invite failed: ${error}`);
    stats().errors += 1;
    refetchSharingInfo(interactions, presentComposed);
  }
}

// ── Drive slice 4: the drive search lane ────────────────────────────────────
// The same-origin /api/files/search read React's FileSearchBar drives.

/** The drive search: the debounced query's hits land in the wasm state's
 * suggestions; a stale generation's response is dropped (React's
 * isCurrentSearch rule). */
async function fetchDriveSearch(query, generation, interactions, presentComposed) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  try {
    const params = new URLSearchParams({
      query,
      limit: "10",
      includeBreadcrumbs: "true",
    });
    const response = await fetch(`/api/files/search?${params.toString()}`, {
      credentials: "same-origin",
    });
    if (generation !== driveSearchGeneration) return;
    if (!response.ok) {
      stats().errors += 1;
      return;
    }
    const data = await response.json();
    stats().driveSearches = (stats().driveSearches ?? 0) + 1;
    const adopted = interactions.apply_drive_search_results(
      JSON.stringify(data),
      Date.now(),
    );
    if (adopted > 0) {
      await presentComposed();
    } else {
      publish(interactions);
    }
  } catch (error) {
    console.warn(`drive search failed: ${error}`);
    stats().errors += 1;
  }
}

// ── Drive slice 6: the selection bar's bulk lanes ───────────────────────────
// React's bar's deletes run per id (the same per-id rule its row menu
// rides); Start session creates with the selection attached.

/** The bulk delete: deleteFileAction per id, then the list refetches (the
 * React bar's per-id deletes, the succeeded ids leaving the list). */
async function driveBarDelete(fileIds, interactions, presentComposed) {
  try {
    const actions = await loadServerActions();
    if (!actions?.deleteFile) {
      stats().driveSkipped = (stats().driveSkipped ?? 0) + 1;
      return;
    }
    let deleted = 0;
    for (const fileId of fileIds) {
      try {
        const result = await actions.deleteFile(fileId);
        if (result?.success === true || (result?.deletedCount ?? 0) > 0) {
          deleted += 1;
        }
      } catch {
        // The per-id rule: one failure never abandons the rest.
      }
    }
    stats().barDeletes = (stats().barDeletes ?? 0) + deleted;
    refetchDriveDirectory(interactions, presentComposed);
  } catch (error) {
    console.warn(`bulk delete failed: ${error}`);
    stats().errors += 1;
    refetchDriveDirectory(interactions, presentComposed);
  }
}

/** The bulk Start session: createAssistantSession with every selected id
 * attached (the Drive Start-session flow's multi shape). */
async function driveBarSession(fileIds, interactions, presentComposed) {
  try {
    const actions = await loadServerActions();
    if (!actions?.createAssistantSession) {
      stats().driveSkipped = (stats().driveSkipped ?? 0) + 1;
      return;
    }
    const envelope = await actions.createAssistantSession({ fileIds });
    const id = envelope?.data?.id;
    if (!id) {
      stats().errors += 1;
      return;
    }
    stats().barSessions = (stats().barSessions ?? 0) + 1;
    interactions.bind_session(id);
    await presentComposed();
    await fetchAgentList(interactions, presentComposed);
  } catch (error) {
    console.warn(`bulk session start failed: ${error}`);
    stats().errors += 1;
  }
}

// ── Drive slice 7: the header bar's lanes ───────────────────────────────────
// The header's Create folder dials createFolder under the viewed folder
// (the same action the move picker's create rides) and refetches; Start
// session creates with the folder attached.

/** The header's create-folder commit: createFolder under the viewed
 * folder, then the LIST refetches (the new folder lands in it — the
 * picker's own create lane refetches the picker's page instead). */
async function driveHeaderCreateFolder(parentId, name, interactions, presentComposed) {
  try {
    const actions = await loadServerActions();
    if (!actions?.createFolder) {
      stats().driveSkipped = (stats().driveSkipped ?? 0) + 1;
      return;
    }
    await actions.createFolder(parentId, name);
    stats().driveCreates = (stats().driveCreates ?? 0) + 1;
    refetchDriveDirectory(interactions, presentComposed);
  } catch (error) {
    console.warn(`create folder failed: ${error}`);
    stats().errors += 1;
    refetchDriveDirectory(interactions, presentComposed);
  }
}

/** The header's Start session: createAssistantSession with the folder
 * attached (the row-menu lane's own shape), the created session binding
 * into the chat the navigation already landed on. */
async function driveHeaderSession(folderId, interactions, presentComposed) {
  try {
    const actions = await loadServerActions();
    if (!actions?.createAssistantSession) {
      stats().driveSkipped = (stats().driveSkipped ?? 0) + 1;
      return;
    }
    const envelope = await actions.createAssistantSession({ fileIds: [folderId] });
    const id = envelope?.data?.id;
    if (!id) {
      stats().errors += 1;
      return;
    }
    stats().driveSessions = (stats().driveSessions ?? 0) + 1;
    interactions.bind_session(id);
    await presentComposed();
    await fetchAgentList(interactions, presentComposed);
  } catch (error) {
    console.warn(`header session start failed: ${error}`);
    stats().errors += 1;
  }
}

// ── Drive slice 8: the invite typeahead's lane ──────────────────────────────
// The combobox's typeahead: searchOrganizationPeople scoped to the
// caller's tenant organization, the matches landing in the panel.

/** The invite typeahead: the debounced query's matches land in the
 * panel's suggestions; a stale generation's response is dropped. */
async function fetchInviteSuggestions(query, generation, interactions, presentComposed) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  try {
    const actions = await loadServerActions();
    if (!actions?.searchOrganizationPeople) {
      stats().driveSkipped = (stats().driveSkipped ?? 0) + 1;
      return;
    }
    const envelope = await actions.searchOrganizationPeople(query, 5);
    if (generation !== inviteGeneration) return;
    if (envelope?.status !== "success") return;
    stats().inviteSearches = (stats().inviteSearches ?? 0) + 1;
    const adopted = interactions.apply_invite_suggestions(
      JSON.stringify(envelope.value),
    );
    if (adopted > 0) {
      await presentComposed();
    } else {
      publish(interactions);
    }
  } catch (error) {
    console.warn(`invite search failed: ${error}`);
    stats().errors += 1;
  }
}

// ── Drive slice 9: the upload lane ──────────────────────────────────────────
// React's upload flow rides /api/upload's multipart S3 protocol directly —
// initiate → signPart → the PUT → complete — no invoker change (the route
// is same-origin). One part per file (the whole file as part 1 — the S3
// multipart's last-part rule makes a single part always valid).

/** The bridge's own multi-file input (raw File objects — the chat's
 * image input reads data URLs, the upload needs the bytes); the listener
 * closes over the current interactions/presentComposed pair. */
function driveUploadInput(interactions, presentComposed) {
  let input = document.getElementById("luvatrix-drive-upload-input");
  if (!input) {
    input = document.createElement("input");
    input.id = "luvatrix-drive-upload-input";
    input.type = "file";
    input.multiple = true;
    input.style.display = "none";
    document.body.appendChild(input);
    input.addEventListener("change", () => {
      const files = Array.from(input.files ?? []);
      input.value = "";
      if (files.length > 0) {
        const names = files.map((file) => file.name);
        interactions.begin_drive_uploads(JSON.stringify(names));
        void driveUploadFiles(files, interactions, presentComposed);
      }
    });
  }
  input.click();
}

/** The multipart S3 protocol for the files: initiate → signPart → the
 * PUT → complete with the viewed folder as the base parent (React's
 * baseParentId rule — the server lands root uploads in the viewer's own
 * uploads folder); the list refetches when the files land (React's
 * handleUploadSuccess rule). */
async function driveUploadFiles(files, interactions, presentComposed) {
  const state = readState();
  const baseParentId = state?.driveTarget?.id ?? undefined;
  let done = 0;
  for (const file of files) {
    try {
      const initiateResponse = await fetch("/api/upload", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({ action: "initiate", fileName: file.name }),
      });
      if (!initiateResponse.ok) {
        throw new Error(`initiate failed (${initiateResponse.status})`);
      }
      const session = await initiateResponse.json();

      const signResponse = await fetch("/api/upload", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({
          action: "signPart",
          key: session.key,
          uploadId: session.uploadId,
          partNumber: 1,
        }),
      });
      if (!signResponse.ok) {
        throw new Error(`signPart failed (${signResponse.status})`);
      }
      const sign = await signResponse.json();

      const etag = await new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open("PUT", sign.url);
        xhr.upload.onprogress = (event) => {
          if (event.lengthComputable) {
            const percent = Math.round((event.loaded / event.total) * 100);
            interactions.set_drive_upload_progress(file.name, percent);
          }
        };
        xhr.onload = () => {
          if (xhr.status >= 200 && xhr.status < 300) {
            resolve(xhr.getResponseHeader("ETag") ?? "");
          } else {
            reject(new Error(`part PUT failed (${xhr.status})`));
          }
        };
        xhr.onerror = () => reject(new Error("part PUT failed (network)"));
        xhr.send(file);
      });

      const completeResponse = await fetch("/api/upload", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({
          action: "complete",
          key: session.key,
          uploadId: session.uploadId,
          parts: [{ PartNumber: 1, ETag: etag }],
          fileName: file.name,
          baseParentId,
        }),
      });
      if (!completeResponse.ok) {
        throw new Error(`complete failed (${completeResponse.status})`);
      }
      stats().driveUploads = (stats().driveUploads ?? 0) + 1;
      done += 1;
      if (done === files.length) {
        interactions.end_drive_uploads();
      }
    } catch (error) {
      console.warn(`upload failed: ${error}`);
      stats().errors += 1;
      interactions.end_drive_uploads();
    }
  }
  await fetchAgentList(interactions, presentComposed);
  refetchDriveDirectory(interactions, presentComposed);
}

// ── Projects slice 1: the projects lanes (recovered from 7c3be3ea) ──────────

export async function fetchProjects(interactions, presentComposed) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  try {
    const actions = await loadServerActions();
    if (!actions?.getProjectsPageData) {
      stats().projectsSkipped = (stats().projectsSkipped ?? 0) + 1;
      return;
    }
    const projects = await actions.getProjectsPageData();
    stats().projectsFetches = (stats().projectsFetches ?? 0) + 1;
    const adopted = interactions.apply_projects_page_data(
      JSON.stringify(projects),
      Date.now(),
    );
    if (adopted > 0) {
      await presentComposed();
    } else {
      publish(interactions);
    }
  } catch (error) {
    console.warn(`projects scan failed: ${error}`);
    stats().errors += 1;
  }
}

// ── Projects slice 1: the project detail lane ───────────────────────────────
// A tapped project row fetches its detail through the invoker's
// getProjectSessions (the project provider's own load — {allSessions,
// sessions}, the same query shape the React project page renders) and feeds
// the wasm state's apply_project_detail; the detail screen opens when the
// data lands. Soft-degrading like every lane.

export async function fetchProjectDetail(projectId, interactions, presentComposed) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  try {
    const actions = await loadServerActions();
    if (!actions?.getProjectSessions) {
      stats().projectDetailSkipped = (stats().projectDetailSkipped ?? 0) + 1;
      return;
    }
    const detail = await actions.getProjectSessions(projectId);
    stats().projectDetailFetches = (stats().projectDetailFetches ?? 0) + 1;
    const adopted = interactions.apply_project_detail(
      JSON.stringify(detail),
      Date.now(),
    );
    if (adopted > 0) {
      await presentComposed();
    } else {
      publish(interactions);
    }
  } catch (error) {
    console.warn(`project detail failed: ${error}`);
    stats().errors += 1;
  }
}

// ── Admin parity (LPM-15): the admin Overview lane ──────────────────────────
// The admin surface reads the /admin route group's Overview through the
// invoker's getAdminOverviewPageData() (the /admin page's server-rendered
// flight scan — the setup steps, the usage metrics, the active-users chart
// block, the pending-requests banner count, and the nav gates) and feeds
// the wasm state's apply_admin_overview_data; the cards paint when the
// data lands. Soft-degrading like every lane: a missing invoker or a
// failed scan leaves the painted surface alive.
export async function fetchAdminOverview(interactions, presentComposed) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  try {
    const actions = await loadServerActions();
    if (!actions?.getAdminOverviewPageData) {
      stats().adminSkipped = (stats().adminSkipped ?? 0) + 1;
      return;
    }
    const overview = await actions.getAdminOverviewPageData();
    stats().adminFetches = (stats().adminFetches ?? 0) + 1;
    const adopted = interactions.apply_admin_overview_data(
      JSON.stringify(overview),
    );
    if (adopted > 0) {
      await presentComposed();
    } else {
      publish(interactions);
    }
  } catch (error) {
    console.warn(`admin overview scan failed: ${error}`);
    stats().errors += 1;
  }
}

// ── Workflows parity: the workflows lanes ──────────────────────────────



// ── Workflows parity: the scanned workflows list ────────────────────────────
// The workflows surface reads the /workflows list through the invoker's
// getWorkflowsPageData() (the /workflows page's server-rendered flight scan —
// the same rows the React browse surface renders, normalized to the
// workflows-page shape: {id, name, description, inputs, outputs,
// workflowClass, isArchived, isAdmin, isOwner, hasReleasedVersion, isNomic,
// lastActivityAt, projectId}) and feeds the wasm state's
// apply_workflows_page_data. Soft-degrading like every lane: a missing
// invoker or a failed scan leaves the painted surface alive.
// The card image per Nomic workflow id, from the shell's copy of the
// static catalog (NOMIC_WORKFLOW_IMAGE_BY_SLUG + the id→slug pairs):
// same-origin paths under /nomic-workflows, with React's own default for
// anything unlisted.
const NOMIC_IMAGE_BY_ID = {
  "019e6b0e-fad9-77b5-a872-6ff377369cc3": "/nomic-workflows/rfi-anticipator.png",
  "a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d": "/nomic-workflows/submittal-log-generator.png",
  "019ddaf1-23b4-760f-9252-e66aa29cfc4d": "/nomic-workflows/drawing-revision-analysis.png",
  "b2c3d4e5-f6a7-4b8c-9d0e-1f2a3b4c5d6e": "/nomic-workflows/rfp-response-drafter.png",
  "8b4f9c2e-1d3a-4f7e-9c2b-0e1f2a3b4c5d": "/nomic-workflows/invoice-processing-automation.jpg",
  "53ed1aca-f8d3-4e41-9e18-edd1fd5b73c7": "/nomic-workflows/submittal-review.png",
  "c3d4e5f6-a7b8-4c9d-0e1f-2a3b4c5d6e7f": "/nomic-workflows/rfi-response.png",
  "d4e5f6a7-b8c9-4d0e-1f2a-3b4c5d6e7f80": "/nomic-workflows/drawing-standards-creation.png",
  "ac91467a-0da4-4c1b-883f-d418fd9764b2": "/nomic-workflows/drawing-standards-review.png",
  "ada3a8ca-a75f-4fec-a77f-b619282c8072": "/nomic-workflows/drawing-review.jpg",
  "e5f6a7b8-c9d0-4e1f-2a3b-4c5d6e7f8091": "/nomic-workflows/document-extractor.jpg",
};
const DEFAULT_NOMIC_IMAGE = "/onboarding/specsanddrawings.png";
function nomicImageUrl(templateId) {
  return NOMIC_IMAGE_BY_ID[templateId] ?? DEFAULT_NOMIC_IMAGE;
}

export async function fetchNomicWorkflows(
  interactions,
  presentComposed,
  insertImageAsset,
) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  try {
    const actions = await loadServerActions();
    if (!actions?.getNomicWorkflows) {
      stats().workflowsSkipped = (stats().workflowsSkipped ?? 0) + 1;
      return;
    }
    const rows = await actions.getNomicWorkflows();
    stats().workflowsFetches = (stats().workflowsFetches ?? 0) + 1;
    const adopted = interactions.apply_nomic_workflows_page_data(
      JSON.stringify(rows),
      Date.now(),
    );
    if (adopted > 0) {
      await presentComposed();
    } else {
      publish(interactions);
    }
    // The cards' images: the static catalog's same-origin paths, fetched
    // and registered through the boot's asset seam so the paint's image
    // nodes find their bytes. A failed fetch counts an error and leaves
    // the muted block; the lane itself never throws.
    if (typeof insertImageAsset === "function") {
      for (const row of rows) {
        try {
          const response = await fetch(nomicImageUrl(row.id), {
            credentials: "same-origin",
          });
          if (!response.ok) {
            stats().errors += 1;
            continue;
          }
          const bytes = await response.arrayBuffer();
          await insertImageAsset(bytes, `nomic-${row.id}`);
        } catch (error) {
          console.warn(`nomic gallery image failed: ${error}`);
          stats().errors += 1;
        }
      }
    }
  } catch (error) {
    console.warn(`nomic gallery scan failed: ${error}`);
    stats().errors += 1;
  }
}

export async function fetchWorkflows(interactions, presentComposed) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  try {
    const actions = await loadServerActions();
    if (!actions?.getWorkflowsPageData) {
      stats().workflowsSkipped = (stats().workflowsSkipped ?? 0) + 1;
      return;
    }
    const workflows = await actions.getWorkflowsPageData();
    stats().workflowsFetches = (stats().workflowsFetches ?? 0) + 1;
    const adopted = interactions.apply_workflows_page_data(
      JSON.stringify(workflows),
      Date.now(),
    );
    if (adopted > 0) {
      await presentComposed();
    } else {
      publish(interactions);
    }
  } catch (error) {
    console.warn(`workflows scan failed: ${error}`);
    stats().errors += 1;
  }
}

// ── Workflows parity: the archived browse mode's lazy lane ──────────────────
// The Status filter's Archived selection switches the page into the
// archived-only mode; React loads that list lazily (the archived hook's
// read runs only while the mode is on). The lane dials the invoker's
// listArchivedWorkflows and feeds the wasm state's
// apply_archived_workflows_page_data — the same normalization the page
// scan produces. Soft-degrading like every lane.
export async function fetchArchivedWorkflows(interactions, presentComposed) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  try {
    const actions = await loadServerActions();
    if (!actions?.listArchivedWorkflows) {
      stats().archivedSkipped = (stats().archivedSkipped ?? 0) + 1;
      return;
    }
    const archived = await actions.listArchivedWorkflows();
    stats().archivedFetches = (stats().archivedFetches ?? 0) + 1;
    const adopted = interactions.apply_archived_workflows_page_data(
      JSON.stringify(archived),
      Date.now(),
    );
    if (adopted > 0) {
      await presentComposed();
    } else {
      publish(interactions);
    }
  } catch (error) {
    console.warn(`archived workflows fetch failed: ${error}`);
    stats().errors += 1;
  }
}

// ── Tags slice 3: the tag detail lane ───────────────────────────────────────
// A tapped tag row fetches its detail through the invoker's getTagDetail
// (the getTag action — the same query shape the React detail page renders)
// and feeds the wasm state's apply_tag_detail; the detail screen opens
// when the data lands. Soft-degrading like every lane.
export async function fetchTagDetail(tagId, interactions, presentComposed) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  try {
    const actions = await loadServerActions();
    if (!actions?.getTagDetail) {
      stats().tagDetailSkipped = (stats().tagDetailSkipped ?? 0) + 1;
      return;
    }
    const detail = await actions.getTagDetail(tagId);
    stats().tagDetailFetches = (stats().tagDetailFetches ?? 0) + 1;
    const adopted = interactions.apply_tag_detail(JSON.stringify(detail));
    if (adopted > 0) {
      await presentComposed();
    } else {
      publish(interactions);
    }
  } catch (error) {
    console.warn(`tag detail failed: ${error}`);
    stats().errors += 1;
  }
}

// ── Codes parity: the /codes pages' scans ───────────────────────────────────
// React's /codes route group reads its data through the same page loads the
// browser makes (the layout's nav tabs are Links; the query explorer's
// selections ride the URL and the server re-renders). The invoker scans the
// served pages' flight streams (the CodesQueryExplorer / DocumentsFilter /
// ModelCodesList client components' own named props) and these lanes feed
// the wasm state's apply_codes_*_page_data. Soft-degrading like every lane.

/** The explorer page's URL, built exactly as React's updateParams builds
 * it (the null keys drop out of the query string). */
function codesExplorerRoute(request) {
  const params = new URLSearchParams();
  if (request?.jurisdiction) params.set("jurisdiction", request.jurisdiction);
  if (request?.codeYear != null) params.set("codeYear", String(request.codeYear));
  if (request?.codeFamily) params.set("codeFamily", request.codeFamily);
  const query = params.toString();
  return query ? `/codes?${query}` : "/codes";
}

/** The explorer page's scan: the stats, the dropdown seeds, and — when the
 * params select a jurisdiction — the agent view's own result. */
export async function fetchCodesExplorerPage(request, interactions, presentComposed) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  try {
    const actions = await loadServerActions();
    if (!actions?.getCodesExplorerPageData) {
      stats().codesExplorerSkipped = (stats().codesExplorerSkipped ?? 0) + 1;
      return;
    }
    const page = await actions.getCodesExplorerPageData({
      jurisdiction: request?.jurisdiction ?? null,
      codeYear: request?.codeYear ?? null,
      codeFamily: request?.codeFamily ?? null,
      route: codesExplorerRoute(request),
    });
    stats().codesExplorerFetches = (stats().codesExplorerFetches ?? 0) + 1;
    const adopted = interactions.apply_codes_explorer_page_data(
      JSON.stringify(page),
    );
    if (adopted > 0) {
      await presentComposed();
    } else {
      publish(interactions);
    }
  } catch (error) {
    console.warn(`codes explorer scan failed: ${error}`);
    stats().errors += 1;
  }
}

/** The documents page's scan (the filter's seeds and the coverage map). */
export async function fetchCodesDocumentsPage(interactions, presentComposed) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  try {
    const actions = await loadServerActions();
    if (!actions?.getCodesDocumentsPageData) {
      stats().codesDocumentsSkipped = (stats().codesDocumentsSkipped ?? 0) + 1;
      return;
    }
    const page = await actions.getCodesDocumentsPageData();
    stats().codesDocumentsFetches = (stats().codesDocumentsFetches ?? 0) + 1;
    const adopted = interactions.apply_codes_documents_page_data(
      JSON.stringify(page),
    );
    if (adopted > 0) {
      await presentComposed();
    } else {
      publish(interactions);
    }
  } catch (error) {
    console.warn(`codes documents scan failed: ${error}`);
    stats().errors += 1;
  }
}

/** The model-codes page's scan (the codes, the adoptions, the folder
 * statuses). */
export async function fetchCodesModelCodesPage(interactions, presentComposed) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  try {
    const actions = await loadServerActions();
    if (!actions?.getCodesModelCodesPageData) {
      stats().codesModelCodesSkipped = (stats().codesModelCodesSkipped ?? 0) + 1;
      return;
    }
    const page = await actions.getCodesModelCodesPageData();
    stats().codesModelCodesFetches = (stats().codesModelCodesFetches ?? 0) + 1;
    const adopted = interactions.apply_codes_model_codes_page_data(
      JSON.stringify(page),
    );
    if (adopted > 0) {
      await presentComposed();
    } else {
      publish(interactions);
    }
  } catch (error) {
    console.warn(`codes model-codes scan failed: ${error}`);
    stats().errors += 1;
  }
}
// ── Parse parity: the /developer/parse playground's lanes ───────────────────
// The parse tool's endpoints are PLAIN same-origin API routes (no server
// action, no invoker — the render-pages precedent): POST /api/parse (the
// SSE stream React's useParseSession consumes: heartbeat events keep the
// connection alive, the result row carries the chunks, the error row
// carries the failure) and the multipart /api/upload protocol (the drive
// lane's; the complete response's fileVersionId is what the parse keys
// on). React's own client drives both routes the same way.

// The in-flight parse run's abort controller (React's
// abortControllerRef — one run at a time; the Stop Parse observer
// aborts it).
let parseAbort = null;

/** One part PUT (the signed url's bytes; fetch — the parse flow paints
 * no upload progress, so the XHR progress vehicle stays the drive
 * lane's alone). */
async function putParsePart(url, file) {
  const response = await fetch(url, { method: "PUT", body: file });
  if (!response.ok) {
    throw new Error(`part PUT failed (${response.status})`);
  }
  return response.headers.get("ETag") ?? "";
}

// The accepted types + the size cap (React's ParseDropZone
// ALLOWED_TYPES + the 50MB rule).
const PARSE_ALLOWED_TYPES = [
  "application/pdf",
  "image/png",
  "image/jpeg",
  "image/webp",
  "image/tiff",
];
const PARSE_MAX_BYTES = 50 * 1024 * 1024;

/** The bridge's own parse file input (raw File objects — the multipart
 * lane's bytes flow); the listener closes over the current
 * interactions/presentComposed pair. */
function parseUploadInput(interactions, presentComposed) {
  let input = document.getElementById("luvatrix-parse-upload-input");
  if (!input) {
    input = document.createElement("input");
    input.id = "luvatrix-parse-upload-input";
    input.type = "file";
    input.accept = ".pdf,.png,.jpg,.jpeg,.webp,.tiff,.tif";
    input.style.display = "none";
    document.body.appendChild(input);
    input.addEventListener("change", () => {
      const file = input.files?.[0];
      input.value = "";
      if (file) {
        void parseUploadFiles([file], interactions, presentComposed);
      }
    });
  }
  input.click();
}

function openParseUploadInput() {
  // The observers carry no interactions pair; the input re-reads the
  // attached bridge handle (the same pattern the drive input's
  // listeners ride).
  const handle = globalThis.__luvatrixNomicDataHandle;
  if (handle) {
    parseUploadInput(handle.interactions, handle.presentComposed);
  }
}

/** The admin JSON input (the Load-Parse-Result panel's Upload JSON): a
 * JSON file's text adopts as the result directly (React's
 * handleJsonUpload). */
function openParseJsonInput() {
  const handle = globalThis.__luvatrixNomicDataHandle;
  if (!handle) return;
  const { interactions, presentComposed } = handle;
  let input = document.getElementById("luvatrix-parse-json-input");
  if (!input) {
    input = document.createElement("input");
    input.id = "luvatrix-parse-json-input";
    input.type = "file";
    input.accept = ".json,application/json";
    input.style.display = "none";
    document.body.appendChild(input);
    input.addEventListener("change", async () => {
      const file = input.files?.[0];
      input.value = "";
      if (!file) return;
      try {
        const json = JSON.parse(await file.text());
        if (!json.status || !json.chunks) {
          throw new Error("Invalid JSON format. Expected { status, chunks } structure.");
        }
        const elapsed = json.elapsedMs ?? null;
        const adopted = interactions.apply_parse_result(
          JSON.stringify({ chunks: json.chunks }),
          elapsed ?? 0,
        );
        interactions.set_parse_toast(
          "success",
          "JSON loaded successfully",
          `Loaded parse result with ${json.chunks.length} chunks`,
        );
        if (adopted > 0) {
          await presentComposed();
        } else {
          publish(interactions);
        }
      } catch (error) {
        console.warn(`json load failed: ${error}`);
        stats().errors += 1;
        interactions.set_parse_toast(
          "error",
          "Invalid JSON file",
          error instanceof Error ? error.message : "Could not parse the JSON file. Please check the format.",
        );
        publish(interactions);
      }
    });
  }
  input.click();
}

/** The validate-and-upload flow (React's validateAndUploadFile): the
 * type + size gates surface React's exact toasts; the multipart
 * protocol rides the same four calls the drive lane ships, and the
 * complete response's fileVersionId adopts as the parse document. */
async function parseUploadFiles(files, interactionsArg, presentComposedArg) {
  const handle = globalThis.__luvatrixNomicDataHandle;
  const interactions = interactionsArg ?? handle?.interactions;
  let presentComposed = presentComposedArg ?? handle?.presentComposed;
  if (!interactions) return;
  presentComposed = makePresentComposed(interactions, presentComposed);
  const file = files[0];
  if (!file) return;
  if (!PARSE_ALLOWED_TYPES.includes(file.type)) {
    interactions.set_parse_toast(
      "error",
      "Invalid file",
      "Please upload a valid PDF or image file",
    );
    publish(interactions);
    return;
  }
  if (file.size > PARSE_MAX_BYTES) {
    interactions.set_parse_toast(
      "error",
      "File too large",
      "File size exceeds 50MB limit",
    );
    publish(interactions);
    return;
  }
  interactions.set_parse_uploading(true);
  publish(interactions);
  try {
    const initiateResponse = await fetch("/api/upload", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify({ action: "initiate", fileName: file.name }),
    });
    if (!initiateResponse.ok) {
      throw new Error(`initiate failed (${initiateResponse.status})`);
    }
    const session = await initiateResponse.json();

    const signResponse = await fetch("/api/upload", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify({
        action: "signPart",
        key: session.key,
        uploadId: session.uploadId,
        partNumber: 1,
      }),
    });
    if (!signResponse.ok) {
      throw new Error(`signPart failed (${signResponse.status})`);
    }
    const sign = await signResponse.json();

    const etag = await putParsePart(sign.url, file);
    const completeResponse = await fetch("/api/upload", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify({
        action: "complete",
        key: session.key,
        uploadId: session.uploadId,
        parts: [{ PartNumber: 1, ETag: etag }],
        fileName: file.name,
      }),
    });
    if (!completeResponse.ok) {
      throw new Error(`complete failed (${completeResponse.status})`);
    }
    const complete = await completeResponse.json();
    stats().parseUploads = (stats().parseUploads ?? 0) + 1;
    interactions.set_parse_uploading(false);
    interactions.apply_parse_document(complete.fileVersionId, file.name);
    interactions.set_parse_toast(
      "success",
      "Upload successful",
      `${file.name} has been uploaded`,
    );
    await presentComposed();
  } catch (error) {
    console.warn(`parse upload failed: ${error}`);
    stats().errors += 1;
    interactions.set_parse_uploading(false);
    interactions.set_parse_toast(
      "error",
      "Upload failed",
      error instanceof Error ? error.message : "Failed to upload file",
    );
    publish(interactions);
  }
}

/** The parse run: React's startParse — the POST /api/parse SSE stream,
 * the heartbeat skip, the result/error rows, and the Stop Parse abort
 * lane (the fetch's own AbortController signal). */
async function runParse(request, interactions, presentComposed) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  const controller = new AbortController();
  parseAbort = controller;
  const startedAt = Date.now();
  try {
    const response = await fetch("/api/parse", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify({
        fileVersionId: request.fileVersionId,
        options: request.options ?? undefined,
      }),
      signal: controller.signal,
    });
    if (response.status === 401) {
      reAuth();
      return;
    }
    if (!response.ok) {
      const errorText = await response.text();
      throw new Error(`Failed to parse document: ${errorText}`);
    }
    const chunks = await consumeParseSse(response, controller.signal);
    const elapsed = Date.now() - startedAt;
    stats().parseRuns = (stats().parseRuns ?? 0) + 1;
    const adopted = interactions.apply_parse_result(
      JSON.stringify({ chunks }),
      elapsed,
    );
    if (adopted > 0) {
      await presentComposed();
    } else {
      publish(interactions);
    }
  } catch (error) {
    if (controller.signal.aborted) {
      // React's AbortError swallow: the stop already reset the state.
      return;
    }
    console.warn(`parse failed: ${error}`);
    stats().errors += 1;
    interactions.parse_run_failed(
      error instanceof Error ? error.message : "Failed to parse document",
    );
    publish(interactions);
  } finally {
    if (parseAbort === controller) {
      parseAbort = null;
    }
  }
}

/** The SSE consumption (React's consumeParseSSEStream over
 * EventSourceParserStream — the wire's row shape parsed here: the
 * `event:`/`data:` pairs; heartbeats skip, the error row throws its
 * message, the result row returns the chunks). */
async function consumeParseSse(response, signal) {
  if (!response.body) {
    throw new Error("Response body is not readable");
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let chunks = null;
  while (chunks === null) {
    if (signal?.aborted) {
      throw new DOMException("Aborted", "AbortError");
    }
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let separator;
    while ((separator = buffer.indexOf("\n\n")) !== -1 && chunks === null) {
      const block = buffer.slice(0, separator);
      buffer = buffer.slice(separator + 2);
      const event = parseSseBlock(block);
      if (!event) continue;
      if (event.event === "heartbeat") continue;
      if (event.event === "error") {
        throw new Error(event.data.error);
      }
      if (event.event === "result") {
        chunks = event.data.chunks;
      }
    }
  }
  if (chunks === null) {
    throw new Error("Stream ended without receiving result");
  }
  return chunks;
}

function parseSseBlock(block) {
  let event = "message";
  let data = "";
  for (const line of block.split("\n")) {
    if (line.startsWith("event:")) {
      event = line.slice(6).trim();
    } else if (line.startsWith("data:")) {
      data += (data ? "\n" : "") + line.slice(5).trim();
    }
  }
  if (!data) return null;
  try {
    return { event, data: JSON.parse(data) };
  } catch {
    return null;
  }
}

/** The copy payload's clipboard write (React's
 * handleCopyToClipboard's write; the toast already painted). */
async function writeParseCopy(text) {
  try {
    await navigator.clipboard.writeText(String(text ?? ""));
  } catch (error) {
    console.warn(`copy failed: ${error}`);
    stats().errors += 1;
  }
}

/** The example loader (React's loadSampleExample): the remote document
 * fetch (the CDNs answer the app's origin — the shell is same-origin
 * with the React app), the multipart upload, then the precomputed
 * result's fetch feeding the adoption + the example arrival contract. */
const PARSE_EXAMPLE_SOURCES = {
  "oil-gas-texas": {
    fileUrl:
      "https://assets.nomicatlas.com/permits-texas-examples/pair1/Main-Documents___05022025___PA_42-115-34059-0000_906888_Plat_Nicole%20D%204H_Plat%202_LGL.pdf",
    parsedResult:
      "https://assets.nomicatlas.com/permits-texas-examples/pair1/Main-Documents___05022025___PA_42-115-34059-0000_906888_Plat_Nicole%20D%204H_Plat%202_LGL.json",
  },
  "scientific-paper": {
    fileUrl: "https://assets.nomicatlas.com/vision-transformers.pdf",
    parsedResult: "https://assets.nomicatlas.com/vision-transformers.json",
  },
  "perry-trail-bid-drawings": {
    fileUrl: "https://nomic-public-data.com/demo/2022-05-04_perry_trail_bid_drawings.pdf",
    parsedResult:
      "https://nomic-public-data.com/demo/2022-05-04_perry_trail_bid_drawings.json",
  },
};

async function loadParseExample(exampleId, interactions, presentComposed) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  const source = PARSE_EXAMPLE_SOURCES[exampleId];
  if (!source) return;
  try {
    const response = await fetch(source.fileUrl);
    if (!response.ok) {
      throw new Error(`Failed to fetch document: ${response.statusText}`);
    }
    const blob = await response.blob();
    const fileName = source.fileUrl.split("/").pop() || "example-document";
    const file = new File([blob], fileName, {
      type: blob.type || "application/pdf",
    });
    interactions.set_parse_uploading(true);
    publish(interactions);
    // The upload rides the same lane (the accepted types cover the
    // example's PDFs; the fileVersionId comes back from complete).
    const fileVersionId = await parseUploadForExample(file, interactions);
    interactions.set_parse_uploading(false);
    interactions.apply_parse_document(fileVersionId, fileName);
    let precomputed = null;
    if (source.parsedResult) {
      const parseResponse = await fetch(source.parsedResult);
      if (parseResponse.ok) {
        precomputed = await parseResponse.json();
      }
    }
    stats().parseExampleLoads = (stats().parseExampleLoads ?? 0) + 1;
    if (precomputed?.chunks?.length) {
      const adopted = interactions.apply_parse_result(
        JSON.stringify({ chunks: precomputed.chunks }),
        0,
      );
      interactions.mark_parse_from_example();
      if (adopted > 0) {
        await presentComposed();
      } else {
        publish(interactions);
      }
    } else {
      // No precomputed result: the example still loads its document
      // (React leaves the result absent; the Settings tab stands).
      interactions.mark_parse_from_example();
      interactions.set_parse_tab("settings");
      publish(interactions);
    }
  } catch (error) {
    console.warn(`example load failed: ${error}`);
    stats().errors += 1;
    interactions.set_parse_uploading(false);
    interactions.set_parse_toast(
      "error",
      "Failed to load example",
      error instanceof Error ? error.message : "Unknown error",
    );
    publish(interactions);
  }
}

/** The example's own multipart upload (the same protocol without the
 * drop zone's progress card — React's loadSampleExample awaits the
 * uploader directly). */
async function parseUploadForExample(file, interactions) {
  const initiateResponse = await fetch("/api/upload", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    credentials: "same-origin",
    body: JSON.stringify({ action: "initiate", fileName: file.name }),
  });
  if (!initiateResponse.ok) {
    throw new Error(`initiate failed (${initiateResponse.status})`);
  }
  const session = await initiateResponse.json();
  const signResponse = await fetch("/api/upload", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    credentials: "same-origin",
    body: JSON.stringify({
      action: "signPart",
      key: session.key,
      uploadId: session.uploadId,
      partNumber: 1,
    }),
  });
  if (!signResponse.ok) {
    throw new Error(`signPart failed (${signResponse.status})`);
  }
  const sign = await signResponse.json();
  const etag = await putParsePart(sign.url, file);
  const completeResponse = await fetch("/api/upload", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    credentials: "same-origin",
    body: JSON.stringify({
      action: "complete",
      key: session.key,
      uploadId: session.uploadId,
      parts: [{ PartNumber: 1, ETag: etag }],
      fileName: file.name,
    }),
  });
  if (!completeResponse.ok) {
    throw new Error(`complete failed (${completeResponse.status})`);
  }
  const complete = await completeResponse.json();
  return complete.fileVersionId;
}

// ── Parse slice 7: the left panel's viewer's lanes ──────────────────────────
// React's ParseViewer renders the loaded document through the Apryse
// viewer; the shell rides the pdf lane's render route (POST
// /api/files/render-pages) keyed to the parse document's file version
// id: the document landing's one-shot fetches the first window (the
// pdf lane's 20-page first-window rule at the reader's 72dpi), and the
// viewer's center-page moves top the window up ([center-2, center+3],
// the ensure rule). Soft-degrading like every lane.

/** The parse dials' render window adapter: the shared renderPdfWindow
 * flow pointed at the parse state's adoption dials (the pdf lane's
 * dials stay the default for its own callers). */
function parseRenderDials(interactions) {
  return {
    adopt: (versionId, json) => interactions.apply_parse_pages(versionId, json),
    bind: (versionId, page, synthetic, width, height, dpi) =>
      interactions.bind_parse_page_raster(
        versionId,
        page,
        synthetic,
        width,
        height,
        dpi,
      ),
  };
}

/** The viewer's first render window (the document landing's one-shot). */
async function fetchParseViewerPages(
  versionId,
  interactions,
  presentComposed,
  insertImageAsset,
) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  try {
    const id = String(versionId ?? "").trim();
    if (!id) {
      stats().parseSkipped = (stats().parseSkipped ?? 0) + 1;
      return;
    }
    const pages = Array.from({ length: PDF_PAGE_WINDOW }, (_, index) => index + 1);
    await renderPdfWindow(
      id,
      pages,
      72,
      interactions,
      presentComposed,
      insertImageAsset,
      parseRenderDials(interactions),
    );
  } catch (error) {
    console.warn(`parse viewer pages failed: ${error}`);
    stats().errors += 1;
  }
}

/** The viewer's lazy top-up: the pages whose raster is missing inside
 * the reader's window ([center-2, center+3]) — the ensure rule, deduped
 * per (version, center) by the observer. */
async function ensureParseViewerPages(
  versionId,
  center,
  knownPages,
  interactions,
  presentComposed,
  insertImageAsset,
) {
  try {
    const from = Math.max(1, center - 2);
    const to = center + 3;
    if (to < from) return;
    const missing = [];
    for (let page = from; page <= to; page++) {
      const row = Array.isArray(knownPages)
        ? knownPages.find((candidate) => Number(candidate?.page) === page)
        : null;
      if (!row?.rasterDpi) {
        missing.push(page);
      }
    }
    if (missing.length === 0) return;
    await renderPdfWindow(
      versionId,
      missing,
      72,
      interactions,
      presentComposed,
      insertImageAsset,
      parseRenderDials(interactions),
    );
  } catch (error) {
    console.warn(`parse viewer ensure failed: ${error}`);
    stats().errors += 1;
  }
}

// The timer's tick (React's Timer interval: 100ms while a parse runs —
// the painted "Parsing for N" recomputes from the carried clock).
setInterval(() => {
  const handle = globalThis.__luvatrixNomicDataHandle;
  if (!handle) return;
  const state = readState();
  if (!state?.parse?.isParsing) return;
  handle.interactions.parse_tick(Date.now());
  publish(handle.interactions);
  handle.presentComposed();
}, 100);

// ── Misc parity: the full-frame pages' lanes ────────────────────────────────
// The React routes served outside the dashboard layout (the first-run
// welcome card, the auth gates, the organization chooser, the bare setup
// page) read their server-rendered truth through the invoker's
// get*PageData scans (the misc lane's dev-alec commits) and feed the wasm
// state's apply_misc_page_data. Each scan answers its own redirect truth:
// a page that is not the requested one (React's middleware redirect away)
// carries no props and scans to null — the redirect IS the state's
// absence, so the shell never opens that screen. Soft-degrading like
// every lane: a missing invoker or a failed scan leaves the painted
// surface alive.
const MISC_PAGE_LANES = [
  ["welcome", "getWelcomePageData"],
  ["unauthorized", "getUnauthorizedPageData"],
  ["waiting", "getWaitingPageData"],
  ["disabled", "getDisabledPageData"],
  ["org-switch", "getOrgSwitchPageData"],
  ["setup", "getSetupPageData"],
];

export async function fetchMiscPageData(interactions, presentComposed) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  try {
    const actions = await loadServerActions();
    if (!actions?.getWelcomePageData) {
      stats().miscSkipped = (stats().miscSkipped ?? 0) + 1;
      return;
    }
    let adopted = 0;
    for (const [screen, method] of MISC_PAGE_LANES) {
      if (typeof actions[method] !== "function") {
        stats().miscSkipped = (stats().miscSkipped ?? 0) + 1;
        continue;
      }
      try {
        const data = await actions[method]();
        if (interactions.apply_misc_page_data(screen, JSON.stringify(data)) > 0) {
          adopted += 1;
        }
      } catch (error) {
        // The redirect truth or a soft scan failure: the screen stays
        // closed either way.
        stats().miscSkipped = (stats().miscSkipped ?? 0) + 1;
      }
    }
    stats().miscFetches = (stats().miscFetches ?? 0) + 1;
    if (adopted > 0) {
      await presentComposed();
    } else {
      publish(interactions);
    }
  } catch (error) {
    console.warn(`misc pages scan failed: ${error}`);
    stats().errors += 1;
  }
}

/// One gate's own rescan (the waiting page's Try again — React's
/// `<a href="/waiting">` remount).
export async function fetchMiscPageLane(screen, interactions, presentComposed) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  try {
    const actions = await loadServerActions();
    const lane = MISC_PAGE_LANES.find(([name]) => name === screen);
    if (!lane || typeof actions?.[lane[1]] !== "function") {
      stats().miscSkipped = (stats().miscSkipped ?? 0) + 1;
      return;
    }
    const data = await actions[lane[1]]();
    if (interactions.apply_misc_page_data(screen, JSON.stringify(data)) > 0) {
      await presentComposed();
    } else {
      // The page redirected away — the gate released (React's own
      // navigation truth), so the shell's screen closes with it.
      interactions.close_misc_screen(screen);
      publish(interactions);
    }
  } catch (error) {
    console.warn(`misc lane ${screen} failed: ${error}`);
    stats().errors += 1;
  }
}

// The pages' own constants (React's values; the shell's observables
// carry the targets the bridge acts on).
const MISC_SUPPORT_MAILTO = "mailto:support@nomic.ai";
const MISC_HELP_CENTER_URL = "https://docs.nomic.ai/help";
const MISC_INVITE_HELP_URL =
  "https://docs.nomic.ai/help/access-and-login/invite-or-login-code";
const MISC_SALES_PATH = "/api/contact-nomic";

function miscOpenExternal(url) {
  if (!url) return;
  try {
    globalThis.open(url, "_blank", "noopener");
  } catch {
    stats().errors += 1;
  }
}

/// The full-frame pages' observables (the wasm state's lastAction keys):
/// the external anchors open their targets, the sign-outs publish (the
/// WorkOS signOut has no same-origin REST equivalent — the reported
/// missing-endpoint item), the request-access commits ride the generic
/// invoke, and the welcome continue performs React's action sequence.
function wireMiscObservables(interactions, presentComposed) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  const seen = { lastAction: "" };
  setInterval(() => {
    const state = readState();
    if (!state) return;
    const lastAction = String(state.lastAction ?? "");
    if (!lastAction || lastAction === seen.lastAction) return;
    seen.lastAction = lastAction;
    const misc = state.misc ?? {};
    const act = async (work) => {
      try {
        await work();
      } catch (error) {
        console.warn(`misc observable failed: ${error}`);
        stats().errors += 1;
      }
      interactions.ack_welcome_continue?.();
      publish(interactions);
    };
    if (lastAction === "welcome-open-terms") {
      miscOpenExternal(misc.termsUrl);
      return;
    }
    if (lastAction === "welcome-open-privacy") {
      miscOpenExternal(misc.privacyUrl);
      return;
    }
    if (lastAction.startsWith("welcome-continue:")) {
      const route = lastAction.slice("welcome-continue:".length);
      void act(async () => {
        const actions = await loadServerActions();
        await actions?.invoke?.("recordWelcomePoliciesAccepted", {});
        if (route === "assistant") {
          await actions?.invoke?.("markOnboardingCompleted", {});
          await actions?.invoke?.("enableGettingStartedForNewUser", {});
          interactions.close_misc_screen("welcome");
          return;
        }
        // React's `getStepUrl` pushes `/welcome/<stepId>` — the stepper is
        // its own screen, so the card's Continue hands the step id to the
        // stepper's dial. The merged slice dialed `open_onboarding_screen`
        // with an index that dial never took, which landed the card on the
        // /onboarding hub instead of the step it named.
        await fetchWelcomeStepPageData(
          route,
          interactions,
          presentComposed,
        );
      });
      return;
    }
    if (
      lastAction === "waiting-request-access" ||
      lastAction === "disabled-request-access"
    ) {
      void act(async () => {
        const actions = await loadServerActions();
        try {
          await actions?.invoke?.("requestOrgAccess", {});
          interactions.set_misc_access_requested();
        } catch (error) {
          const message = String(error?.message ?? error);
          if (message.includes("already have a pending")) {
            interactions.set_misc_access_requested();
          } else {
            throw error;
          }
        }
      });
      return;
    }
    if (lastAction === "waiting-try-again") {
      void fetchMiscPageLane("waiting", interactions, presentComposed);
      return;
    }
    if (lastAction.startsWith("waiting-admin-mailto:")) {
      miscOpenExternal(lastAction.slice("waiting-admin-mailto:".length));
      return;
    }
    if (
      lastAction === "waiting-contact-support" ||
      lastAction === "disabled-contact-support" ||
      lastAction === "unauthorized-contact-support"
    ) {
      miscOpenExternal(MISC_SUPPORT_MAILTO);
      return;
    }
    if (lastAction === "unauthorized-contact-sales") {
      miscOpenExternal(MISC_SALES_PATH);
      return;
    }
    if (
      lastAction === "unauthorized-signout" ||
      lastAction === "waiting-signout" ||
      lastAction === "disabled-signout" ||
      lastAction === "org-switch-signout"
    ) {
      // WorkOS signOut({ returnTo }) has no same-origin REST
      // equivalent — the observable publishes; the host's own session
      // endpoint is the missing-endpoint item (reported).
      stats().signoutRequests = (stats().signoutRequests ?? 0) + 1;
      return;
    }
    if (lastAction.startsWith("org-switch-login:")) {
      const organizationId = lastAction.slice("org-switch-login:".length);
      try {
        globalThis.location.href = `/login?organizationId=${encodeURIComponent(organizationId)}`;
      } catch {
        stats().errors += 1;
      }
      return;
    }
    if (lastAction === "org-switch-accept-invite") {
      miscOpenExternal(misc.invite?.acceptUrl);
      return;
    }
    if (lastAction === "org-switch-invite-help") {
      miscOpenExternal(MISC_INVITE_HELP_URL);
      return;
    }
    if (
      lastAction === "waiting-help-center" ||
      lastAction === "disabled-help-center" ||
      lastAction === "not-found-help-center"
    ) {
      miscOpenExternal(MISC_HELP_CENTER_URL);
      return;
    }
    if (lastAction === "error-copy-details") {
      void act(async () => {
        const details = String(misc.details ?? "");
        if (details && globalThis.navigator?.clipboard) {
          await globalThis.navigator.clipboard.writeText(details);
        }
      });
      return;
    }
    if (lastAction === "error-retry") {
      // React's reset(): the failed lane re-runs. The shell's screen
      // already closed onto the chat surface; the misc scan re-runs so
      // a still-standing gate reopens it (React's re-render truth).
      void fetchMiscPageData(interactions, presentComposed);
      return;
    }
  }, 250);
}

// ── Misc parity: the welcome stepper ────────────────────────────────────────
// React's `(welcome)/welcome/[step]` — the OnboardingStepper. The page
// resolves its step set from the viewer's own props (a first-time admin
// walks login-rules → invite-members → integrations; everyone else gets
// connect-integrations alone) and 404s an id outside it, so the scan answers
// null for a step this viewer is not served and the shell never opens a
// blank card. Soft-degrading like every lane: a missing invoker or a failed
// scan leaves the painted surface alive.

/** The step id when the address is React's own `/welcome/<step>` route
 * (null on every other address — the dashboard, the welcome card's bare
 * `/welcome`, and the app's own routes never scan the stepper). */
function welcomeStepFromPath(pathname) {
  const match = /^\/welcome\/([^/?#]+)\/?$/.exec(String(pathname ?? ""));
  if (!match) return null;
  const step = decodeURIComponent(match[1]);
  if (step === "about-you") return null; // React's own notFound() stub.
  return step;
}

/** The stepper's own scan. `step` is the id the caller wants painted (the
 * welcome card's Continue hand-off, or the bridge's own walk). A null scan
 * means React would have 404'd — the current surface stays as it was. */
export async function fetchWelcomeStepPageData(
  step,
  interactions,
  presentComposed,
) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  try {
    const actions = await loadServerActions();
    if (!actions?.getWelcomeStepPageData) {
      // No invoker on this deploy: the scan cannot run, so the stepper opens
      // from the shell's own step set. The card's Continue still lands on the
      // step it names instead of dying on an unpainted hand-off.
      stats().miscSkipped = (stats().miscSkipped ?? 0) + 1;
      if (interactions.open_welcome_step?.(step)) {
        await presentComposed();
      }
      return;
    }
    const data = await actions.getWelcomeStepPageData(step);
    if (!data) return;
    if (interactions.apply_misc_page_data("welcome-step", JSON.stringify(data)) > 0) {
      stats().miscFetches = (stats().miscFetches ?? 0) + 1;
      await presentComposed();
    }
  } catch (error) {
    // The redirect truth (an unserved step) or a soft scan failure: the
    // surface stays closed either way.
    stats().miscSkipped = (stats().miscSkipped ?? 0) + 1;
    console.warn(`welcome step lane ${step} failed: ${error}`);
  }
}

/// The stepper's observables (the wasm state's lastAction keys): the step
/// walk re-scans the page React would have navigated to, the admin-portal
/// hand-offs leave for their same-site intents, the per-user sign-in rows
/// start their OAuth flows, and the invite commit rides the invoker's
/// inviteMembers.
export function wireWelcomeStepObservables(interactions, presentComposed) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  const seen = { lastAction: "" };
  setInterval(() => {
    const state = readState();
    if (!state) return;
    const lastAction = String(state.lastAction ?? "");
    if (!lastAction || lastAction === seen.lastAction) return;
    seen.lastAction = lastAction;
    const stepper = state.welcomeStep;
    if (!stepper) return;
    const act = async (work) => {
      try {
        await work();
      } catch (error) {
        console.warn(`welcome step observable failed: ${error}`);
        stats().errors += 1;
      }
      publish(interactions);
    };
    if (
      lastAction.startsWith("welcome-step-next:") ||
      lastAction.startsWith("welcome-step-back:")
    ) {
      // React's router.push(getStepUrl(id)): the page for that step loads.
      const separator = lastAction.indexOf(":");
      const step = lastAction.slice(separator + 1);
      void fetchWelcomeStepPageData(step, interactions, presentComposed);
      return;
    }
    if (lastAction === "welcome-step-complete") {
      // React's handleComplete: markOnboardingCompleted + enableGettingStarted,
      // then /assistant (the /admin fallback on an isAdmin error).
      void act(async () => {
        const actions = await loadServerActions();
        try {
          await actions?.invoke?.("markOnboardingCompleted", {});
          await actions?.invoke?.("enableGettingStartedForNewUser", {});
        } finally {
          interactions.ack_welcome_step_complete();
        }
      });
      return;
    }
    if (lastAction === "welcome-step-verify-domain") {
      miscOpenExternal("/api/auth/admin-portal?intent=domain_verification");
      return;
    }
    if (lastAction === "welcome-step-sso-portal") {
      miscOpenExternal("/api/auth/admin-portal?intent=sso");
      return;
    }
    if (lastAction.startsWith("welcome-step-integration:")) {
      // React's IntegrationCard in the sign-in presentation: the row links
      // to the same-site OAuth start with ?returnTo=the current page.
      const slug = lastAction.slice("welcome-step-integration:".length);
      const path = `${globalThis.location.pathname}${globalThis.location.search}`;
      const returnTo = new URLSearchParams({ returnTo: path });
      miscOpenExternal(
        `/api/integration/${encodeURIComponent(slug)}/init?${returnTo}`,
      );
      return;
    }
    if (lastAction === "welcome-step-invite-commit") {
      // React's inviteMembers({ emails, role }) — the one-shot commit the
      // shell published.
      const committed = state.welcomeStepInviteCommitted;
      if (!committed) return;
      void act(async () => {
        const actions = await loadServerActions();
        await actions?.invoke?.("inviteMembers", {
          emails: committed.emails,
          role: committed.role,
        });
      });
      return;
    }
  }, 250);
}
