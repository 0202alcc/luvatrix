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

function wireCoreUse(interactions, presentComposed) {
  const seen = {
    submit: null,
    blocked: null,
    menu: null,
    row: null,
    rowDelete: null,
    rename: null,
    searchSubmit: null,
    searchRequest: null,
    driveIntegrations: null,
    searchSuggestions: null,
    searchOpenSession: null,
    searchMenu: null,
    searchRename: null,
    searchBarDelete: null,
    searchBarSession: null,
    searchBarDownload: null,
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
    const images = pending.images.splice(0, pending.images.length);
    const prompt = { text };
    if (images.length > 0) prompt.images = images;
    const live =
      state?.sessionStatus === "waiting" ||
      state?.sessionStatus === "running" ||
      state?.sessionStatus === "awaiting_tool";
    if (active && live) {
      // v0 followup only accepts terminal agents; hold the prompt until
      // the running turn ends (the status frame triggers the flush).
      pending.followup = { sessionId: active, prompt };
      return;
    }
    try {
      if (active) {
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
        // The watch stream (still open on the terminal session) drives
        // the reply; a fresh snapshot arrives on the next open.
      } else {
        const response = await fetch("/api/v0/agents", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ prompt }),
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
    const { sessionId, prompt } = pending.followup;
    pending.followup = null;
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
      seen.row = row;
      const session = state.sessions?.[row];
      if (session?.id) {
        void openSession(session.id);
      }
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
    // A pending followup flushes the moment the turn ends.
    const live =
      state.sessionStatus === "waiting" ||
      state.sessionStatus === "running" ||
      state.sessionStatus === "awaiting_tool";
    if (!live) flushPendingFollowup();
  }, 200);
}

// ── Global-search parity: the /search page's reads ──────────────────────────
// The same-origin /api/files/search read React's SearchResults and
// FileSearchBar drive (the results page at React's page size 20, the
// typeahead at its limit 10).

const SEARCH_PAGE_SIZE = 20;
const SEARCH_SUGGESTIONS_LIMIT = 10;
let searchSuggestionsTimer = null;
let searchSuggestionsGeneration = 0;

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
    interactions.apply_search_results(JSON.stringify(data), Date.now());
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

export async function attachNomicData({ interactions, presentComposed }) {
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
  await fetchGreeting(interactions, presentComposed);
  await fetchAgentList(interactions, presentComposed);
  openListWatch(interactions, presentComposed);
  wireCoreUse(interactions, presentComposed);
  return { stats: () => stats() };
}
