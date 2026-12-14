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

function wireCoreUse(interactions, presentComposed, insertImageAsset) {
  const seen = {
    submit: null,
    blocked: null,
    menu: null,
    row: null,
    rowDelete: null,
    rename: null,
    pdfOpenFull: null,
    pdfRequest: null,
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
    } catch (error) {
      console.warn(`open session failed: ${error}`);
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
    // A pending followup flushes the moment the turn ends.
    const live =
      state.sessionStatus === "waiting" ||
      state.sessionStatus === "running" ||
      state.sessionStatus === "awaiting_tool";
    if (!live) flushPendingFollowup();
  }, 200);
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
// first window (fetchPdfPages, 72dpi) and the lazy-render ensure lane
// (the reader's window at the current zoom's dpi).
async function renderPdfWindow(
  versionId,
  pages,
  dpi,
  interactions,
  presentComposed,
  insertImageAsset,
) {
  const renderResponse = await fetch("/api/files/render-pages", {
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
  const adopted = interactions.apply_render_pages(
    versionId,
    JSON.stringify(envelope),
  );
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
  const dpi = 72;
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
      interactions.bind_page_raster(
        versionId,
        page,
        raster.synthetic,
        raster.width,
        raster.height,
        dpi,
      );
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

export async function fetchPdfPages(
  fileId,
  interactions,
  presentComposed,
  insertImageAsset,
) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  try {
    const id = String(fileId ?? "").trim();
    if (!id) {
      stats().pdfSkipped = (stats().pdfSkipped ?? 0) + 1;
      return;
    }
    // 1. The document: the version id the render route keys on, the page
    // count the viewer paginates over, the permission view.
    const infoResponse = await fetch(
      `/api/file-info?fileId=${encodeURIComponent(id)}`,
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
      stats().errors += 1;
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
    await renderPdfWindow(versionId, pages, 72, interactions, presentComposed, insertImageAsset);
  } catch (error) {
    console.warn(`pdf render-pages failed: ${error}`);
    stats().errors += 1;
  }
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
    );
  } catch (error) {
    console.warn(`pdf ensure failed: ${error}`);
    stats().errors += 1;
  }
}

export async function attachNomicData({
  interactions,
  presentComposed,
  insertImageAsset,
}) {
  presentComposed = makePresentComposed(interactions, presentComposed);
  publish(interactions);
  await fetchGreeting(interactions, presentComposed);
  await fetchAgentList(interactions, presentComposed);
  openListWatch(interactions, presentComposed);
  wireCoreUse(interactions, presentComposed, insertImageAsset);
  return { stats: () => stats() };
}
