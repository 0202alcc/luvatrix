// The app-native interaction glue (Alec's Dec 13 port commission): wires
// the Rust `AppInteractions` wasm surface into a browser page. Everything
// that owns behavior lives in Rust — this file only bridges DOM events:
//
// - a HIDDEN NATIVE <input> carries composer typing, so the iOS soft
//   keyboard and IME work on a real phone (the input is visually hidden
//   but focusable: opacity 0, 1px, positioned over the composer field;
//   its font-size is 16px so iOS Safari never focus-auto-zooms);
// - pointer events on the fitted canvas are mapped page-CSS -> frame
//   coordinates and dispatched to `AppInteractions::tap`, which owns
//   hit-testing, menus, the thread, and the layout surgery;
// - after any executed dispatch the page re-presents
//   `AppInteractions::compose(base)` through the scene runtime, so the
//   overlays (thread bubbles, menus, chip, highlights, the collapsed
//   re-layout) render IN-CANVAS — no DOM overlay owns UI behavior;
// - the state + geometry manifest is published as
//   `globalThis.__luvatrixAppUIState` after every change, for harnesses.

const STATE_KEY = "__luvatrixAppUIState";
const COMPOSER_INPUT_ID = "luvatrix-composer-input";

function defaultEnvError(missing) {
  return new Error(
    `luvatrix-app-interactions: ${missing} is required (see attachAppInteractions)`,
  );
}

export function attachAppInteractions(env) {
  const {
    wasm, // the initialized wasm module (exports AppInteractions)
    frame, // "mobile" | "desktop"
    canvas, // the fitted <canvas>
    getBaseJson, // () => string: the base scene document JSON
    repaint, // async (runtime) => void: present + read back the frame
    runtime, // the SceneRuntime instance fonts are also registered with
    fonts = [], // [{ name, bytes }] — Switzer, for measurement parity
  } = env;
  if (!wasm) throw defaultEnvError("wasm");
  if (!frame) throw defaultEnvError("frame");
  if (!canvas) throw defaultEnvError("canvas");
  if (!getBaseJson) throw defaultEnvError("getBaseJson");
  if (!repaint) throw defaultEnvError("repaint");

  const interactions = new wasm.AppInteractions(frame);
  for (const font of fonts) {
    interactions.set_font_bytes(font.name, font.bytes);
  }

  // The hidden native composer input: the ONLY DOM piece of the
  // interaction layer. It must stay focusable (iOS refuses keyboards for
  // display:none inputs), so it is visually hidden instead — opacity 0,
  // 1x1, parked inside the composer field's page rect. font-size 16px is
  // the iOS focus-auto-zoom defense.
  let input = document.getElementById(COMPOSER_INPUT_ID);
  if (!input) {
    input = document.createElement("input");
    input.id = COMPOSER_INPUT_ID;
    input.type = "text";
    input.autocomplete = "off";
    input.setAttribute("aria-label", "Ask Nomic anything");
    input.style.cssText =
      "position: fixed; opacity: 0; width: 1px; height: 1px; " +
      "border: none; background: transparent; padding: 0; margin: 0; " +
      "font-size: 16px; pointer-events: none; z-index: -1;";
    document.body.appendChild(input);
  }

  let inFlight = false;
  let pending = false;
  async function presentComposed() {
    if (inFlight) {
      // Never drop the latest state: queue a trailing repaint so the
      // canvas always lands on the most recent dispatch (a dropped
      // send-button repaint once left a stale 2-bubble frame).
      pending = true;
      return;
    }
    inFlight = true;
    try {
      await repaint(getBaseJson(), interactions);
    } finally {
      inFlight = false;
      if (pending) {
        pending = false;
        presentComposed();
      }
    }
  }

  function publish() {
    globalThis[STATE_KEY] = JSON.parse(interactions.ui_state_json());
  }

  // Global-search second pass: the ⌘K / Ctrl+K chord (React's
  // GlobalSearchShortcut) toggles the file palette from anywhere. A
  // modifier chord claims itself even over a focused field (React's rule);
  // it yields to an in-flight IME composition or a handler that already
  // claimed the chord.
  window.addEventListener("keydown", (event) => {
    if (event.key?.toLowerCase() !== "k" || !(event.metaKey || event.ctrlKey)) {
      return;
    }
    if (event.isComposing || event.defaultPrevented) {
      return;
    }
    event.preventDefault();
    interactions.toggle_file_palette();
    const state = JSON.parse(interactions.ui_state_json());
    globalThis[STATE_KEY] = state;
    presentComposed();
  });

  // Page CSS -> frame coordinates (the fitted canvas transform).
  function framePointWith(rect, clientX, clientY) {
    const state = globalThis[STATE_KEY];
    const frameWidth = state ? state.geometry.frame.width : 390;
    const scale = rect.width / frameWidth;
    return { x: (clientX - rect.left) / scale, y: (clientY - rect.top) / scale };
  }


  // The double-tap lane (the select/open model): the second tap of a
  // double-click — the same point within React's dblclick window — dials
  // the wasm surface's double_tap instead of a second tap.
  const DOUBLE_TAP_WINDOW_MS = 500;
  const DOUBLE_TAP_SLOP_PX = 8;
  let lastTap = null;

  // The hidden input's focus routing (the shared body): the state's
  // focus context takes the keyboard, seeded per context — the tap path
  // and the markup draw's placement (a text tool's opened comment edit)
  // both call it, so a context's seed lives in exactly one branch.
  function focusInputForState(state) {
    if (state.focus === "composer") {
      // The hidden native input is what opens the iOS soft keyboard.
      input.focus({ preventScroll: true });
      input.value = state.text;
    } else if (state.focus === "row-rename") {
      // Round 7: the inline rename takes the keyboard, seeded with the
      // row's current title as the draft.
      input.focus({ preventScroll: true });
      input.value = state.rename?.draft || "";
    } else if (state.focus === "queue-edit") {
      // Round 20: the queue row's inline editor takes the keyboard.
      input.focus({ preventScroll: true });
      input.value = state.queueEdit?.draft || "";
    } else if (state.focus === "search-dialog") {
      // Round 17: the search dialog's input takes the keyboard
      // (React's autoFocus).
      input.focus({ preventScroll: true });
      input.value = state.searchDialog?.query || "";
    } else if (state.focus === "pdf-edit") {
      // PDF phase 3 (Lane A): the pdf fields' edit context (the house
      // input pattern) takes the keyboard, seeded from the published
      // draft and SELECTED — typing replaces, the React onFocus swap.
      input.focus({ preventScroll: true });
      input.value = state.pdfEdit?.draft || "";
      input.select();
    } else if (state.focus === "parse-edit") {
      // Parse parity: the parse form's edit context (the word limit +
      // the YAML editor) takes the keyboard the same way — seeded from
      // the published draft and SELECTED (typing replaces; the React
      // controlled input's onFocus swap).
      input.focus({ preventScroll: true });
      input.value = state.parse?.editDraft || "";
      input.select();
    } else if (state.filePalette?.open) {
      // The ⌘K palette's field takes the keyboard (React's autoFocus).
      input.focus({ preventScroll: true });
      input.value = state.filePalette.query || "";
      // Global-search parity: the results page's header bar binds the
      // live query (React's controlled input).
      input.focus({ preventScroll: true });
      input.value = state.searchPage.query || "";
    } else if (state.searchPage?.rename) {
      // The page's row rename takes the keyboard the same way.
      input.focus({ preventScroll: true });
      input.value = state.searchPage.rename.draft || "";
    } else if (state.lastAction === "search-close") {
      input.blur();
    }
  }

  async function dispatchTap(event) {
    const rect = canvas.getBoundingClientRect();
    const { x, y } = framePointWith(rect, event.clientX, event.clientY);
    const ctrl = event.ctrlKey || event.metaKey;
    const shift = event.shiftKey;
    let outcome;
    const now = Date.now();
    if (ctrl || shift) {
      // A modifier-holding click rides the modifier-aware lane; it never
      // participates in the double-tap detection (React's modifiers are
      // their own selection gestures).
      lastTap = null;
      outcome = interactions.tap_with_modifiers(x, y, ctrl, shift);
    } else if (
      lastTap &&
      now - lastTap.t <= DOUBLE_TAP_WINDOW_MS &&
      Math.abs(lastTap.x - x) <= DOUBLE_TAP_SLOP_PX &&
      Math.abs(lastTap.y - y) <= DOUBLE_TAP_SLOP_PX
    ) {
      lastTap = null;
      outcome = interactions.double_tap(x, y);
    } else {
      lastTap = { x, y, t: now };
      outcome = interactions.tap(x, y);
    }
    // Publish even on no-ops: the state machine records blocked submits
    // and misses as observable state (harnesses assert on them).
    const state = JSON.parse(interactions.ui_state_json());
    globalThis[STATE_KEY] = state;
    if (outcome.executed() > 0) {
      focusInputForState(state);
      await presentComposed();
      } else if (state.lastAction === "pdf-download") {
        // PDF viewer second pass: the download intent carries the OPEN
        // document's version id; the browser download rides React's
        // /api/download lane exactly — the route answers {url} (the
        // use-file-download startDownload flow), the browser saves
        // from it, and the flight's busy flag paints the control's
        // spinner (the React isDownloading).
        const versionId = state.selection?.["pdf-download"];
        if (versionId && !state.pdf?.download?.busy) {
          interactions.set_pdf_download_busy(true);
          globalThis[STATE_KEY] = JSON.parse(interactions.ui_state_json());
          await presentComposed();
          try {
            const response = await fetch(
              `/api/download?fileVersionId=${encodeURIComponent(versionId)}`,
              {
                headers: { Accept: "application/json" },
                credentials: "same-origin",
              },
            );
            const body = await response.json().catch(() => null);
            if (response.ok && body && typeof body.url === "string" && body.url) {
              const anchor = document.createElement("a");
              anchor.href = body.url;
              anchor.target = "_blank";
              anchor.rel = "noopener";
              document.body.appendChild(anchor);
              anchor.click();
              anchor.remove();
            }
          } catch (error) {
            // React toasts the failure; the shell has no toast
            // vocabulary — the flight clears and nothing downloads
            // (fail-soft, the house style).
          } finally {
            interactions.set_pdf_download_busy(false);
            globalThis[STATE_KEY] = JSON.parse(interactions.ui_state_json());
            await presentComposed();
          }
        }
      } else if (state.lastAction === "pdf-fullscreen") {
        // PDF viewer second pass: the pane's fullscreen intent — the
        // Fullscreen API on the canvas (the React viewer's scope
        // analog); fullscreenchange reflects the pressed state back.
        if (globalThis.document.fullscreenElement === canvas) {
          globalThis.document.exitFullscreen().catch(() => {});
        } else {
          canvas.requestFullscreen().catch(() => {});
        }
      } else if (env.onMiss) {
        // A tap outside every app control: the page decides (the prototype
        // replay lane, in the demo).
        env.onMiss(x, y);
      }
  }

  // Round 7 (PLT-4026): a LONG-PRESS (>= 450ms, < 8px drift) opens the
  // minimal row menu instead of tapping; right-click does the same on
  // desktop mice. The Rust layer owns what opens (it fails closed where
  // no row renders — the plain tap path is untouched).
  let press = null;
  // PDF phase 3 (Lane A): the open pane's DRAG pan — React's viewer pans
  // the document by dragging (the Pan affordance's actual behavior). A
  // pointer that moves past the tap-drift threshold while the pane is
  // open pans the stack (both axes, the content following the pointer);
  // the release dispatches nothing — a drag is not a tap.
  let pdfDrag = null;
  // Round 23: an active shell drag (the drag model's begin captured a
  // source); the move and release route to the drag model while it runs.
  let shellDrag = false;
  // PDF viewer second pass: the markup tools' DRAW lane — a pointer
  // that begins on a page while a markup tool is active draws that
  // tool's markup (begin/extend/end) instead of panning or tapping;
  // the release never double-dispatches as a tap.
  let pdfDraw = false;
  canvas.addEventListener("pointerdown", (event) => {
    // Only the primary button taps or long-presses — the right button
    // owns the contextmenu path below, and its pointerup must never
    // tap (it would instantly close the menu contextmenu just opened).
    if (event.button !== 0) {
      press = null;
      return;
    }
    press = { t: Date.now(), x: event.clientX, y: event.clientY };
    // Round 23: the drag model's begin — a source hit starts a shell
    // drag; the tap and long-press suppress while it runs (a drag is
    // not a tap), and the pdf pane's pan waits for the next press.
    const dragRect = canvas.getBoundingClientRect();
    const dragPoint = framePointWith(dragRect, event.clientX, event.clientY);
    if (interactions.drag_begin(dragPoint.x, dragPoint.y) === 1) {
      shellDrag = true;
      press = null;
      return;
    }
    const state = globalThis[STATE_KEY];
    if (state?.pdf?.open) {
      const rect = canvas.getBoundingClientRect();
      const scale = rect.width / state.geometry.frame.width;
      const fx = (event.clientX - rect.left) / scale;
      const fy = (event.clientY - rect.top) / scale;
      const divider = state.pdf?.thumbsDivider;
      if (
        divider &&
        fx >= divider.x &&
        fx <= divider.x + divider.width &&
        fy >= divider.y &&
        fy <= divider.y + divider.height
      ) {
        // The divider's drag resizes the rail (the React Resizer); it
        // never pans and never taps.
        pdfDrag = { x: event.clientX, y: event.clientY, dragged: true, resize: true };
        return;
      }
      if (state.pdf?.markup?.tool) {
        // The draw lane: the press begins the markup draw when the
        // wasm accepts it (a page card under the pointer, no chrome);
        // a rejected press keeps the pan/tap lanes.
        const drawOutcome = interactions.pdf_markup_begin(fx, fy);
        if (drawOutcome.executed() > 0) {
          pdfDraw = true;
          globalThis[STATE_KEY] = JSON.parse(interactions.ui_state_json());
          return;
        }
      }
      pdfDrag = { x: event.clientX, y: event.clientY, dragged: false };
    }
  });
  canvas.addEventListener("pointermove", (event) => {
    if (shellDrag) {
      const dragRect = canvas.getBoundingClientRect();
      const dragPoint = framePointWith(dragRect, event.clientX, event.clientY);
      interactions.drag_move(dragPoint.x, dragPoint.y);
      globalThis[STATE_KEY] = JSON.parse(interactions.ui_state_json());
      return;
    }
    const state = globalThis[STATE_KEY];
    if (pdfDraw) {
      // The draw's extension: the pointer's frame point feeds the
      // in-flight markup (the stroke tools capture vertices).
      if (!state?.pdf?.open) {
        pdfDraw = false;
        return;
      }
      const rect = canvas.getBoundingClientRect();
      const scale = rect.width / state.geometry.frame.width;
      const fx = (event.clientX - rect.left) / scale;
      const fy = (event.clientY - rect.top) / scale;
      interactions.pdf_markup_extend(fx, fy);
      globalThis[STATE_KEY] = JSON.parse(interactions.ui_state_json());
      presentComposed();
      return;
    }
    if (pdfDrag === null) return;
    if (!state?.pdf?.open) {
      pdfDrag = null;
      return;
    }
    const rect = canvas.getBoundingClientRect();
    const scale = rect.width / state.geometry.frame.width;
    const dx = (event.clientX - pdfDrag.x) / scale;
    const dy = (event.clientY - pdfDrag.y) / scale;
    if (dx === 0 && dy === 0) return;
    pdfDrag = {
      x: event.clientX,
      y: event.clientY,
      dragged: true,
      resize: pdfDrag.resize,
    };
    if (pdfDrag.resize) {
      // The divider's drag widens/narrows the rail with the pointer.
      interactions.pdf_thumbs_resize(dx);
    } else {
      // The content follows the pointer: the scroll offsets move
      // opposite the pointer's travel.
      interactions.scroll_pdf_x(-dx);
      interactions.scroll_pdf(-dy);
    }
    globalThis[STATE_KEY] = JSON.parse(interactions.ui_state_json());
    presentComposed();
  });
  canvas.addEventListener("pointerup", (event) => {
    if (event.button !== 0) return;
    if (pdfDraw) {
      // The draw's release: the markup places (a zero-span drag-tool
      // draw cancels), the tap never dispatches (a draw is not a tap),
      // and a text tool's opened comment edit takes the hidden input.
      pdfDraw = false;
      press = null;
      const endOutcome = interactions.pdf_markup_end();
      const state = JSON.parse(interactions.ui_state_json());
      globalThis[STATE_KEY] = state;
      // A text tool's placement opened its comment edit — the shared
      // focus routing takes the hidden input, seeded and selected.
      focusInputForState(state);
      if (endOutcome.executed() > 0) {
        presentComposed();
      }
      event.preventDefault();
      return;
    }
    const p = press;
    press = null;
    const drag = pdfDrag;
    pdfDrag = null;
    // Round 23: an active shell drag's release drops (or cancels) — it
    // never taps.
    if (shellDrag) {
      shellDrag = false;
      const dragRect = canvas.getBoundingClientRect();
      const dragPoint = framePointWith(dragRect, event.clientX, event.clientY);
      const outcome = interactions.drag_end(dragPoint.x, dragPoint.y);
      globalThis[STATE_KEY] = JSON.parse(interactions.ui_state_json());
      if (outcome === 1) {
        void presentComposed();
      }
      event.preventDefault();
      return;
    }
    if (drag?.dragged) {
      // A drag's release dispatches nothing (a drag is not a tap).
      event.preventDefault();
      return;
    }
    if (p) {
      const held = Date.now() - p.t;
      const drift = Math.hypot(event.clientX - p.x, event.clientY - p.y);
      if (held >= 450 && drift < 8) {
        event.preventDefault();
        const rect = canvas.getBoundingClientRect();
        const { x, y } = framePointWith(rect, event.clientX, event.clientY);
        const outcome = interactions.row_menu(x, y);
        globalThis[STATE_KEY] = JSON.parse(interactions.ui_state_json());
        if (outcome.executed() > 0) {
          presentComposed();
        }
        return;
      }
    }
    dispatchTap(event);
  });
  canvas.addEventListener("contextmenu", (event) => {
    event.preventDefault();
    const rect = canvas.getBoundingClientRect();
    const { x, y } = framePointWith(rect, event.clientX, event.clientY);
    const outcome = interactions.row_menu(x, y);
    globalThis[STATE_KEY] = JSON.parse(interactions.ui_state_json());
    if (outcome.executed() > 0) {
      presentComposed();
    }
  });

  // Touch taps on the canvas must not steal the hidden input's focus:
  // Chromium's touchend default action focuses the tapped node (the
  // canvas), which blurs the composer and kills the caret on
  // Chromium-based touch devices. iOS keeps the programmatic focus from
  // the user-gesture handler; this makes touch behavior uniform. The
  // glue reads pointerup, so suppressing the touchend default (synthetic
  // clicks/focus) has no other effect.
  // Drive slice 10: the drop target (the probe's verdict — the canvas
  // hosts it without any new wasm capability): the dropped files ride the
  // SAME upload lane the input change does.
  canvas.addEventListener("dragover", (event) => {
    // preventDefault: the browser's file-open guard.
    event.preventDefault();
    // Global search pass 3: the open folder dialog's zone lights while a
    // file drag hovers it (React's dragover/dragleave on the zone).
    if (globalThis[STATE_KEY]?.folderUpload?.open) {
      const rect = canvas.getBoundingClientRect();
      const { x, y } = framePointWith(rect, event.clientX, event.clientY);
      const carriesFiles = Array.from(event.dataTransfer?.types ?? []).includes("Files");
      if (interactions.folder_upload_drag(x, y, carriesFiles)) {
        publish();
        presentComposed();
      }
    }
  });
  canvas.addEventListener("dragleave", () => {
    if (
      globalThis[STATE_KEY]?.folderUpload?.open &&
      interactions.folder_upload_drag_leave()
    ) {
      publish();
      presentComposed();
    }
  });
  canvas.addEventListener("drop", (event) => {
    event.preventDefault();
    // Global search pass 3: the modal folder dialog owns the drop. A drop
    // on its zone collects the entries now (the DataTransfer goes stale
    // after this handler) for the bridge's walk; nothing reaches the page
    // beneath the dialog.
    if (globalThis[STATE_KEY]?.folderUpload?.open) {
      const rect = canvas.getBoundingClientRect();
      const { x, y } = framePointWith(rect, event.clientX, event.clientY);
      const entries = [];
      if (interactions.folder_upload_drop(x, y)) {
        for (const item of Array.from(event.dataTransfer?.items ?? [])) {
          if (item.kind !== "file") continue;
          const entry = item.webkitGetAsEntry?.();
          if (entry) entries.push(entry);
        }
      }
      publish();
      presentComposed();
      if (entries.length > 0 && env.onFolderDrop) {
        env.onFolderDrop(entries);
      }
      return;
    }
    const files = Array.from(event.dataTransfer?.files ?? []);
    if (files.length > 0 && env.onDriveDrop) {
      env.onDriveDrop(files);
    }
  });
  canvas.addEventListener("touchend", (event) => event.preventDefault(), {
    passive: false,
  });

  // PDF phase 3 (Lane A): the open pane's wheel scroll — React's viewer
  // scrolls the document with the wheel; the shell's canvas owns that
  // gesture. Gated on the open pdf pane; the CSS-pixel deltas convert
  // to frame space via the fitted canvas transform (deltaY scrolls the
  // stack; deltaX pans a zoomed card); only real moves re-present.
  canvas.addEventListener(
    "wheel",
    (event) => {
      const state = globalThis[STATE_KEY];
      // Developer parity: the /dev page is a ~2500px document in the
      // frame's viewport — the wheel scrolls it like React's own
      // document scroll (the pane precedent's wheel lane, routed by the
      // open screen).
      if (state?.screen === "dev") {
        event.preventDefault();
        const rect = canvas.getBoundingClientRect();
        const scale = rect.width / state.geometry.frame.width;
        const deltaY = event.deltaY / scale;
        const scrolled = interactions.scroll_dev(deltaY);
        globalThis[STATE_KEY] = JSON.parse(interactions.ui_state_json());
        if (scrolled) {
          presentComposed();
        }
        return;
      }
      if (!state?.pdf?.open) {
        // Parse parity: the parse surface's scrolled panes (the settings
        // content and the results content — React's overflow-auto
        // regions) scroll with the wheel while the tool is open. Slice
        // 7 (the viewer): with a document loaded the viewer's pane owns
        // the left region's wheel (React's Apryse viewer), so the
        // pointer's frame x routes the delta.
        if (state?.screen === "parse") {
          event.preventDefault();
          const rect = canvas.getBoundingClientRect();
          const frameWidth = state.geometry.frame.width;
          const scale = rect.width / frameWidth;
          const deltaY = event.deltaY / scale;
          const frameX = (event.clientX - rect.left) / scale;
          const outcome = interactions.scroll_parse_at(deltaY, frameX);
          globalThis[STATE_KEY] = JSON.parse(interactions.ui_state_json());
          if (outcome.executed() > 0) {
            presentComposed();
          }
        }
        return;
      }
      event.preventDefault();
      const rect = canvas.getBoundingClientRect();
      const frameWidth = state.geometry.frame.width;
      const scale = rect.width / frameWidth;
      const deltaY = event.deltaY / scale;
      const deltaX = event.deltaX / scale;
      // PDF viewer second pass: the wheel over the open tools menu
      // scrolls the menu (the React dropdown's overflow-y-auto), never
      // the document underneath.
      if (state.pdf?.markup?.menuOpen) {
        const menuOutcome = interactions.pdf_menu_scroll(deltaY);
        globalThis[STATE_KEY] = JSON.parse(interactions.ui_state_json());
        if (menuOutcome.executed() > 0) {
          presentComposed();
        }
        return;
      }
      const outcome = interactions.scroll_pdf(deltaY);
      if (deltaX !== 0) interactions.scroll_pdf_x(deltaX);
      globalThis[STATE_KEY] = JSON.parse(interactions.ui_state_json());
      if (outcome.executed() > 0) {
        presentComposed();
      }
    },
    { passive: false },
  );

  input.addEventListener("input", () => {
    interactions.set_text(input.value);
    publish();
    presentComposed();
  });
  input.addEventListener("keydown", (event) => {
    // Global-search second pass: the ⌘K palette's combobox rules — the
    // arrows move the highlight, Enter opens through submit(), Escape
    // closes the dialog.
    const paletteState = globalThis[STATE_KEY]?.filePalette;
    if (
      paletteState?.open &&
      paletteState.rows?.length > 0 &&
      (event.key === "ArrowDown" || event.key === "ArrowUp")
    ) {
      event.preventDefault();
      interactions.move_palette_cursor(event.key === "ArrowDown" ? 1 : -1);
      const state = JSON.parse(interactions.ui_state_json());
      globalThis[STATE_KEY] = state;
      presentComposed();
      return;
    }
    // Drive slice 10: while a drive capture owns the input (the invite
    // combobox's keyboard nav), the arrows dial the wasm state's cursor
    // mover and never reach the text.
    const driveState = globalThis[STATE_KEY];
    if (
      driveState?.driveShare?.invite != null &&
      (event.key === "ArrowDown" || event.key === "ArrowUp")
    ) {
      event.preventDefault();
      interactions.move_invite_cursor(event.key === "ArrowDown" ? 1 : -1);
      const state = JSON.parse(interactions.ui_state_json());
      globalThis[STATE_KEY] = state;
      input.value = state.driveShare.invite || "";
      presentComposed();
      return;
    }
    if (
      driveState?.driveSearch?.draft != null &&
      (event.key === "ArrowDown" || event.key === "ArrowUp")
    ) {
      // The search suggestions' keyboard nav (React's combobox rules —
      // the mover clamps and clears on ArrowUp from the first).
      event.preventDefault();
      interactions.move_drive_search_cursor(event.key === "ArrowDown" ? 1 : -1);
      const state = JSON.parse(interactions.ui_state_json());
      globalThis[STATE_KEY] = state;
      presentComposed();
      return;
    }
    // Global-search parity: while the results page's typeahead owns the
    // input (the bar focused with suggestions open), the arrows dial the
    // wasm state's cursor mover and never reach the text — React's
    // combobox rules.
    const searchPage = globalThis[STATE_KEY]?.searchPage;
    if (
      searchPage?.barOpen &&
      searchPage.suggestions?.length > 0 &&
      (event.key === "ArrowDown" || event.key === "ArrowUp")
    ) {
      event.preventDefault();
      interactions.move_search_cursor(event.key === "ArrowDown" ? 1 : -1);
      const state = JSON.parse(interactions.ui_state_json());
      globalThis[STATE_KEY] = state;
      presentComposed();
      return;
    }
    if (event.key === "Enter") {
      event.preventDefault();
      const before = globalThis[STATE_KEY];
      const wasPdfEdit = before?.focus === "pdf-edit";
      const parseEdit =
        before?.focus === "parse-edit" ? before?.parse?.editField : null;
      const outcome = interactions.submit();
      publish();
      if (outcome.executed() > 0) {
        if (wasPdfEdit) {
          // The React inputs' Enter: the commit ends the edit — the
          // field blurs (the blur path finds no edit and no-ops).
          input.blur();
        } else if (parseEdit != null) {
          // The parse form's fields: the word limit's Enter ends the
          // edit (blur); the YAML editor's Enter was a NEWLINE (the
          // wasm state appended it) — the input re-seeds from the
          // published draft and keeps editing (React's textarea).
          const state = globalThis[STATE_KEY];
          if (parseEdit === "yaml") {
            input.value = state?.parse?.editDraft || "";
          } else {
            input.blur();
          }
        } else {
          input.value = "";
        }
        presentComposed();
      }
    } else if (event.key === "Escape") {
      // Round 7: Escape abandons an open rename (a no-op otherwise).
      // The house input pattern: an open pdf edit's Escape cancels it.
      event.preventDefault();
      // Global-search parity: Escape on the page's bar closes only the
      // typeahead (React's rule — the field keeps its focus and value).
      if (globalThis[STATE_KEY]?.searchPage?.suggestionsOpen) {
        interactions.dismiss_search_suggestions();
        publish();
        presentComposed();
        return;
      }
      const state = globalThis[STATE_KEY];
      // PDF viewer second pass: the pane's overlays (the tools menu, the
      // shortcuts dialog) close on Escape before the edit contexts
      // (an open overlay owns the key — the React dialogs' rules).
      const pdfMarkup = state?.pdf?.markup;
      if (pdfMarkup?.shortcutsOpen || pdfMarkup?.menuOpen) {
        interactions.pdf_close_overlay();
        publish();
        presentComposed();
        return;
      }
      const outcome =
        state?.focus === "pdf-edit"
          ? interactions.cancel_pdf_edit()
          : state?.focus === "parse-edit"
            ? interactions.close_parse_edit()
            : interactions.cancel_rename();
      publish();
      if (outcome.executed() > 0) {
        input.blur();
        presentComposed();
      }
    }
  });
  input.addEventListener("blur", () => {
    // Round 7: blurring mid-rename abandons the edit (the Rust layer's
    // blur path keeps the composer semantics for the composer itself).
    // The house input pattern: blurring a pdf edit COMMITS it (the
    // React useDraftInput contract — blur commits a changed draft).
    // The parse form's fields: the value already applied live — the
    // blur just ends the edit context.
    const state = globalThis[STATE_KEY];
    if (state?.focus === "pdf-edit") {
      interactions.commit_pdf_edit();
    } else if (state?.focus === "parse-edit") {
      interactions.close_parse_edit();
    } else {
      interactions.cancel_search_capture();
      interactions.cancel_rename();
      interactions.blur_composer();
    }
    publish();
    presentComposed();
  });

  // PDF viewer second pass: the selected markup's Delete key
  // (WebViewer's own binding): a document-level keydown when no input
  // context owns typing (the house guard: the hidden input focused or
  // a state focus context means typing owns the key).
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Delete" && event.key !== "Backspace") return;
    const state = globalThis[STATE_KEY];
    if (!state?.pdf?.markup?.selected) return;
    if (document.activeElement === input || state.focus) return;
    event.preventDefault();
    const outcome = interactions.pdf_delete_selected();
    globalThis[STATE_KEY] = JSON.parse(interactions.ui_state_json());
    if (outcome.executed() > 0) {
      presentComposed();
    }
  });

  // Global search pass 3: Escape closes the folder upload dialog (Radix),
  // else the open Add files dropdown — whichever element holds focus.
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    const state = globalThis[STATE_KEY];
    if (!state?.folderUpload?.open && !state?.uploadMenu) return;
    event.preventDefault();
    if (interactions.close_folder_upload()) {
      publish();
      presentComposed();
    }
  });

  // The caret blink: the composer is drawn in-canvas, so the blink is a
  // re-present driven here every 500ms while the composer is focused
  // (Rust owns the caret's position and phase; the page only ticks it).
  // The rename's and the pdf fields' inline drafts blink the same way.
  setInterval(() => {
    const state = globalThis[STATE_KEY];
    if (
      state &&
      (state.focus === "composer" ||
        state.focus === "row-rename" ||
        state.focus === "pdf-edit" ||
        state.focus === "search-dialog" ||
        state.focus === "queue-edit" ||
        state.focus === "parse-edit" ||
        state.searchPage?.barOpen ||
        state.searchPage?.rename ||
        state.filePalette?.open)
    ) {
      interactions.toggle_caret();
      publish();
      presentComposed();
    }
  }, 500);

  // PDF viewer second pass: the loading sheet's sweep (the React
  // drafting loader's 3.6s cycle) — the tick advances the phase while
  // a loader covers the pane (the caret-blink's pattern).
  setInterval(() => {
    const state = globalThis[STATE_KEY];
    if (state?.pdf?.open && state.pdf.loadState === "loading") {
      interactions.pdf_loader_tick();
      publish();
      presentComposed();
    }
  }, 60);

  // PDF viewer second pass: the pane's fullscreen action drives the
  // Fullscreen API on the canvas (the React viewer's scope analog);
  // fullscreenchange reflects the state back for the pressed look.
  globalThis.document.addEventListener("fullscreenchange", () => {
    interactions.set_pdf_fullscreen(
      globalThis.document.fullscreenElement === canvas,
    );
    publish();
    presentComposed();
  });

  publish();
  return {
    interactions,
    presentComposed,
    refresh: publish,
    get state() {
      return globalThis[STATE_KEY];
    },
  };
}
