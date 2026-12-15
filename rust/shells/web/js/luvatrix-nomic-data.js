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
    driveNav: null,
    driveMenu: null,
    driveRename: null,
    moveNav: null,
    moveEnsure: null,
    moveCreate: null,
    moveCommit: null,
    deleteMoveHandoff: null,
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
    // Drive slice 3: the Assistant delete flow's Move hand-off —
    // delete-continue:{sessionId}:move hands the session's uploads to the
    // Drive area's move-files surface (React's delete-session dialog
    // routing the move choice there). The picker opens in its session
    // mode and the uploads fill it through the same lane the delete
    // check rides.
    if (
      lastAction.startsWith("delete-continue:") &&
      lastAction.endsWith(":move") &&
      lastAction !== seen.deleteMoveHandoff
    ) {
      seen.deleteMoveHandoff = lastAction;
      void driveSessionMove(
        lastAction.slice("delete-continue:".length, -":move".length),
        interactions,
        presentComposed,
      );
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
      driveCreateState?.parentId &&
      driveCreateState.name &&
      `${driveCreateState.parentId}:${driveCreateState.name}` !== seen.driveCreate
    ) {
      seen.driveCreate = `${driveCreateState.parentId}:${driveCreateState.name}`;
      void driveHeaderCreateFolder(
        driveCreateState.parentId,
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
  await fetchPersonalUploadsFolderId(interactions);
  await fetchWritableProjects(interactions);
  await fetchAgentList(interactions, presentComposed);
  openListWatch(interactions, presentComposed);
  wireCoreUse(interactions, presentComposed);
  globalThis.__luvatrixNomicDataBridge = {
    driveUploadFiles,
  };
  return { stats: () => stats() };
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
