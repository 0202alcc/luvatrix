//! The app-native interaction layer (Alec's Dec 13 port commission): the
//! commissioned Nomic interactions live in Rust, ship with the code, and
//! render as scene v0 overlay nodes composed onto the base frame — the
//! wasm renderer draws them in-canvas. No DOM overlay owns UI behavior.
//!
//! What this module owns, per the commission and the 11:1x review
//! corrections folded in as requirements:
//! - the REAL Nomic app frames' control rects (mobile 390x844, desktop
//!   1920x1080), including the painted composer card bounds the thread
//!   bubbles must match edge-for-edge;
//! - the interaction state machine: composer focus/typing (the browser
//!   glue drives a hidden native `<input>` so the iOS soft keyboard and
//!   IME work), submit (Enter and the send button, blocked when empty),
//!   a thread with local-echo stub replies, the + / Integrations/MCPs /
//!   model picker / hamburger / Home pill menus, desktop sidebar search,
//!   collapse + expand, New session, Drive/Workflows/profile selection,
//!   and past-session row selection;
//! - a real-chat layout: once a message is sent the welcome headline
//!   hides, the painted composer card docks at the bottom (the real card
//!   nodes re-position), and the thread fills the main column ABOVE the
//!   composer with bubbles matching the card's left AND right edges
//!   exactly — never under the sidebar;
//! - a genuine desktop collapse re-layout: sidebar nodes hide, the main
//!   column recenters into the reclaimed width (half the sidebar, so the
//!   freed width splits evenly), and the main background bands extend to
//!   the full frame — no painted shade;
//! - the model chip keeps its painted chevron: the label mask stops
//!   before the real chevron art.
//!
//! At rest — no interaction yet — `compose` returns the base frame
//! unchanged, so the at-rest render and its checksums are the base
//! scene's (the RUST-09 fixture stays banned from the render path
//! everywhere). Overlay text is measured with the runtime's own layout
//! pass when fonts are registered, so drawn text fits the emitted bubble
//! rects; without fonts a conservative estimate clamps every rect inside
//! the column either way.
//!
//! Bounded and honest: control tables are baked constants measured from
//! the real frames; unknown frames fail closed. Where the Figma design
//! defines no destination state, the responses are sensible visible
//! states — menus, ring highlights, the chip label — labeled as such in
//! the commission's report, never claims of design fidelity.

use luvatrix_runtime::text::{layout_scene_node, FontLibrary};
use luvatrix_scene::{AlignHorizontal, AlignVertical, Rgba, SceneDocument, SceneNode, StrokeAlign};
use serde_json::{json, Map, Value};
use wasm_bindgen::prelude::*;

/// Overlay nodes sit above the base art (the real frames' z stays ~<= 101).
const Z_OVERLAY: i64 = 9000;

const COLOR_TEXT: Rgba = Rgba(38, 43, 39, 255);
const COLOR_MUTED: Rgba = Rgba(163, 163, 154, 255);
const COLOR_WHITE: Rgba = Rgba(255, 255, 255, 255);
const COLOR_BUBBLE_USER: Rgba = Rgba(230, 239, 230, 255);
const COLOR_BUBBLE_ASSISTANT: Rgba = Rgba(255, 255, 255, 255);
const COLOR_BORDER: Rgba = Rgba(220, 218, 210, 255);
const COLOR_RING: Rgba = Rgba(107, 158, 107, 255);
const COLOR_ROW_FILL: Rgba = Rgba(107, 158, 107, 36);
const COLOR_SHADOW: Rgba = Rgba(38, 43, 39, 36);

// The painted placeholder's own style, measured from the real frames'
// scenes (both frames identical): 14px Switzer, dark text at 60% alpha,
// 20px line height, vertically centered in a 135x20 box. The focused /
// after-send overlay matches it pixel for pixel.
const PLACEHOLDER_FONT: f64 = 14.0;
const PLACEHOLDER_COLOR: Rgba = Rgba(46, 52, 48, 153);
const PLACEHOLDER_TYPED_COLOR: Rgba = Rgba(46, 52, 48, 255);
const PLACEHOLDER_LINE_HEIGHT: f64 = 20.0;
const PLACEHOLDER_BOX: (f64, f64) = (135.0, 20.0);

const PLACEHOLDER: &str = "Ask Nomic anything...";
const SEARCH_PLACEHOLDER: &str = "Search...";
const WELCOME_PREFIX: &str = "Welcome fellow";
const FONT_FAMILY: &str = "Switzer";

const PLUS_OPTIONS: &[&str] = &["Upload file", "Take photo", "Add from Drive"];
const INTEGRATIONS_OPTIONS: &[&str] = &["Integrations/MCPs", "Connect MCP", "Manage tools"];
const MODEL_OPTIONS: &[&str] = &["Sonnet 4.5", "Opus 4.5", "Haiku 4.5"];
const HAMBURGER_OPTIONS: &[&str] = &["New chat", "Search chats", "Settings", "Log out"];
const HOME_OPTIONS: &[&str] = &["Home", "Projects", "Notifications"];

const MENU_ROW_HEIGHT: f64 = 29.0;

// ── Phase 1 (PLT-4026): the data layer in the COMPILED frames ────────────────
// The painted at-rest UI IS the Figma compile, so real data renders through
// donor nodes cloned from the base frame itself: the greeting weaves the
// docs-session name into the compiled welcome copy, and the Past-sessions
// rows replace the painted DESKTOP sidebar rows in the compiled row
// styling. No hand-measured styles — the donors carry them. The MOBILE
// compile has no past-sessions region: sessions stay state-only there.

/// The compiled welcome copy's weave point: "Welcome fellow, nice to see
/// you. What's new?" becomes "…nice to see you, {name}. What's new?".
const WELCOME_WEAVE_HEAD: &str = "Welcome fellow, nice to see you";
const WELCOME_WEAVE_TAIL: &str = ". What’s new?";

/// The compiled sidebar anchor texts the donors derive from.
const PAST_SESSIONS_LABEL: &str = "Past sessions";

/// Donor nodes captured from the base frame at compose time — the compiled
/// styling real data renders through. Recomputed per compose; never stale.
#[derive(Clone)]
struct SessionRowDonors {
    /// Style donors: the first painted row's title and timestamp nodes —
    /// the real rows clone their exact compiled styles.
    title: SceneNode,
    stamp: SceneNode,
    /// Every painted row node the real rows replace (titles, timestamps,
    /// status-dot images) — the exact mask set.
    masked: Vec<SceneNode>,
    first_title_y: f64,
    pitch: f64,
    capacity: usize,
    /// (cx, y-offset-from-row-title): the compiled status-dot position.
    dot_center: (f64, f64),
    dot_radius: f64,
}

impl SessionRowDonors {
    fn is_donor(&self, node: &SceneNode) -> bool {
        self.masked.iter().any(|donor| donor == node)
    }
}

fn woven_greeting(name: &str) -> String {
    format!("{WELCOME_WEAVE_HEAD}, {name}{WELCOME_WEAVE_TAIL}")
}

const BUBBLE_FONT: f64 = 13.0;
const BUBBLE_LINE_HEIGHT: f64 = 19.0;
const BUBBLE_GAP: f64 = 4.0;
const BUBBLE_PADDING_Y: f64 = 14.0;
const BUBBLE_PADDING_X: f64 = 24.0;

#[derive(Clone, Copy)]
enum Kind {
    Input,
    Submit,
    Menu(&'static [&'static str]),
    Search,
    Collapse,
    Item,
    Rows(f64),
}

#[derive(Clone, Copy)]
struct Control {
    id: &'static str,
    kind: Kind,
    x: f64,
    y: f64,
    w: f64,
    h: f64,
    /// Inside the painted composer card: shifts with the dock (and the
    /// collapse recenter).
    in_card: bool,
    /// Right of the desktop sidebar: shifts with the collapse recenter.
    main_column: bool,
}

struct FrameSpec {
    name: &'static str,
    width: f64,
    height: f64,
    sidebar_width: f64,
    header_bottom: f64,
    dock_bottom_margin: f64,
    card: (f64, f64, f64, f64),
    /// The painted composer placeholder's (x, y) — the overlay matches
    /// the painted style and position exactly.
    placeholder: (f64, f64),
    /// The model chip label mask — stops before the painted chevron.
    chip_rect: (f64, f64, f64, f64),
    expand_rect: (f64, f64, f64, f64),
    controls: &'static [Control],
}

const MOBILE_CONTROLS: &[Control] = &[
    Control {
        id: "hamburger",
        kind: Kind::Menu(HAMBURGER_OPTIONS),
        x: 10.0,
        y: 14.0,
        w: 28.0,
        h: 28.0,
        in_card: false,
        main_column: true,
    },
    Control {
        id: "home-pill",
        kind: Kind::Menu(HOME_OPTIONS),
        x: 46.0,
        y: 14.0,
        w: 111.0,
        h: 28.0,
        in_card: false,
        main_column: true,
    },
    Control {
        id: "composer-input",
        kind: Kind::Input,
        x: 28.0,
        y: 366.0,
        w: 326.0,
        h: 28.0,
        in_card: true,
        main_column: true,
    },
    Control {
        id: "plus",
        kind: Kind::Menu(PLUS_OPTIONS),
        x: 28.0,
        y: 404.0,
        w: 32.0,
        h: 32.0,
        in_card: true,
        main_column: true,
    },
    Control {
        id: "integrations",
        kind: Kind::Menu(INTEGRATIONS_OPTIONS),
        x: 66.0,
        y: 404.0,
        w: 32.0,
        h: 32.0,
        in_card: true,
        main_column: true,
    },
    // The mobile model affordance sits at the PAINTED icon (300,416) —
    // not blank space (the 11:1x port correction).
    Control {
        id: "model",
        kind: Kind::Menu(MODEL_OPTIONS),
        x: 291.0,
        y: 402.0,
        w: 32.0,
        h: 32.0,
        in_card: true,
        main_column: true,
    },
    Control {
        id: "send",
        kind: Kind::Submit,
        x: 330.0,
        y: 404.0,
        w: 32.0,
        h: 32.0,
        in_card: true,
        main_column: true,
    },
];

const DESKTOP_CONTROLS: &[Control] = &[
    Control {
        id: "home-pill",
        kind: Kind::Menu(HOME_OPTIONS),
        x: 276.0,
        y: 10.0,
        w: 111.0,
        h: 32.0,
        in_card: false,
        main_column: true,
    },
    Control {
        id: "sidebar-search",
        kind: Kind::Search,
        x: 186.0,
        y: 12.0,
        w: 28.0,
        h: 28.0,
        in_card: false,
        main_column: false,
    },
    Control {
        id: "collapse",
        kind: Kind::Collapse,
        x: 216.0,
        y: 12.0,
        w: 28.0,
        h: 28.0,
        in_card: false,
        main_column: false,
    },
    Control {
        id: "new-session",
        kind: Kind::Item,
        x: 12.0,
        y: 52.0,
        w: 232.0,
        h: 28.0,
        in_card: false,
        main_column: false,
    },
    Control {
        id: "drive",
        kind: Kind::Item,
        x: 12.0,
        y: 81.0,
        w: 232.0,
        h: 28.0,
        in_card: false,
        main_column: false,
    },
    Control {
        id: "workflows",
        kind: Kind::Item,
        x: 12.0,
        y: 110.0,
        w: 232.0,
        h: 28.0,
        in_card: false,
        main_column: false,
    },
    Control {
        id: "past-rows",
        kind: Kind::Rows(29.0),
        x: 0.0,
        y: 333.0,
        w: 256.0,
        h: 715.0,
        in_card: false,
        main_column: false,
    },
    Control {
        id: "profile",
        kind: Kind::Item,
        x: 12.0,
        y: 1040.0,
        w: 232.0,
        h: 28.0,
        in_card: false,
        main_column: false,
    },
    Control {
        id: "composer-input",
        kind: Kind::Input,
        x: 802.0,
        y: 498.0,
        w: 560.0,
        h: 24.0,
        in_card: true,
        main_column: true,
    },
    Control {
        id: "plus",
        kind: Kind::Menu(PLUS_OPTIONS),
        x: 802.0,
        y: 536.0,
        w: 32.0,
        h: 32.0,
        in_card: true,
        main_column: true,
    },
    Control {
        id: "integrations",
        kind: Kind::Menu(INTEGRATIONS_OPTIONS),
        x: 846.0,
        y: 536.0,
        w: 168.0,
        h: 32.0,
        in_card: true,
        main_column: true,
    },
    Control {
        id: "model",
        kind: Kind::Menu(MODEL_OPTIONS),
        x: 1218.0,
        y: 536.0,
        w: 116.0,
        h: 32.0,
        in_card: true,
        main_column: true,
    },
    Control {
        id: "send",
        kind: Kind::Submit,
        x: 1342.0,
        y: 536.0,
        w: 32.0,
        h: 32.0,
        in_card: true,
        main_column: true,
    },
];

const MOBILE_SPEC: FrameSpec = FrameSpec {
    name: "mobile",
    width: 390.0,
    height: 844.0,
    sidebar_width: 0.0,
    header_bottom: 56.0,
    dock_bottom_margin: 84.0,
    card: (16.0, 356.0, 358.0, 92.0),
    placeholder: (28.0, 368.0),
    // The label mask covers the painted model icon fully (the icon spans
    // y 416..425) and stops short of the send circle at x=330.
    chip_rect: (278.0, 398.0, 52.0, 30.0),
    expand_rect: (4.0, 12.0, 26.0, 26.0),
    controls: MOBILE_CONTROLS,
};

const DESKTOP_SPEC: FrameSpec = FrameSpec {
    name: "desktop",
    width: 1920.0,
    height: 1080.0,
    sidebar_width: 256.0,
    header_bottom: 56.0,
    dock_bottom_margin: 96.0,
    card: (790.0, 488.0, 596.0, 92.0),
    placeholder: (802.0, 500.0),
    // The label mask ends at x=1304, BEFORE the painted chevron art at
    // x=1308 — the chip keeps its chevron after a selection.
    chip_rect: (1222.0, 540.0, 82.0, 24.0),
    expand_rect: (4.0, 12.0, 26.0, 26.0),
    controls: DESKTOP_CONTROLS,
};

struct ThreadMessage {
    role: &'static str,
    text: String,
    /// The persisted message id when the wire carries one — live deltas
    /// and upserts key on it (the final `session.message` replaces the
    /// in-flight bubble, never duplicates it).
    id: Option<String>,
}

/// Phase 1 (PLT-4026): one Past-sessions row from v0 `list_agents`
/// (`{id, status, title, updatedAt}`), rendered with a per-status dot and
/// the compiled relative-time timestamp.
#[derive(Clone)]
struct SessionRow {
    id: String,
    title: String,
    status: String,
    subtitle: String,
}

/// Round 7 (PLT-4026): the minimal row menu (Alec's 7:21a decision) — a
/// small Rename/Delete card anchored at the long-press point on a rendered
/// desktop row. It carries the session ID, never the index: the list can
/// refetch underneath an open menu, and the row resolves by id.
struct RowMenu {
    session_id: String,
    anchor: (f64, f64),
}

/// Round 7: the inline rename edit on a row — the hidden native input
/// types into `draft` while this is set (composer and search untouched).
#[derive(Clone)]
struct RenameEdit {
    session_id: String,
    draft: String,
}

/// The row menu's options, in paint order.
const ROW_MENU_OPTIONS: &[&str] = &["Rename", "Delete"];

/// One dispatched event's observable outcome.
#[wasm_bindgen]
pub struct TapOutcome {
    executed: u32,
    last_action: String,
}

#[wasm_bindgen]
impl TapOutcome {
    pub fn executed(&self) -> u32 {
        self.executed
    }
    pub fn last_action(&self) -> String {
        self.last_action.clone()
    }
}

/// The app-native Nomic interaction layer: the commissioned interactions
/// over the REAL frames, with overlay scene nodes and compose-time layout
/// surgery. Construct with the frame name (`"mobile"` / `"desktop"`); any
/// other frame fails closed.
#[wasm_bindgen]
pub struct AppInteractions {
    spec: &'static FrameSpec,
    fonts: FontLibrary,
    have_font: bool,
    focus: bool,
    text: String,
    thread: Vec<ThreadMessage>,
    /// Round 5 (core use): the active v0 session (launched or opened);
    /// watch frames for any other session are ignored.
    active_session: Option<String>,
    /// The active session's lifecycle status (the session watch's
    /// session.status frames own it).
    session_status: Option<String>,
    menu: Option<usize>,
    selection: Vec<(String, Value)>,
    search_open: bool,
    search: Option<String>,
    collapsed: bool,
    chip_label: Option<String>,
    last_action: String,
    ring: Option<usize>,
    row: Option<i64>,
    /// The blink phase for the composer caret: on while focused (reset
    /// on focus), flipped by `toggle_caret` every ~500ms by the glue.
    caret_on: bool,
    /// Phase 1 (PLT-4026): the real greeting text from
    /// `GET /api/docs-session` — woven into the compiled welcome copy at
    /// the next compose (None until the docs-session name lands).
    greeting: Option<String>,
    /// Phase 1 (PLT-4026): the real Past-sessions rows from v0
    /// `list_agents`, live-patched by the session list-watch stream.
    sessions: Vec<SessionRow>,
    /// Compose-transient: the compiled welcome node cloned at the last
    /// compose (the donor the woven greeting renders through).
    greeting_donor: Option<SceneNode>,
    /// Compose-transient: the compiled sidebar row donors captured at the
    /// last compose (desktop only; mobile has no compiled list region).
    session_donors: Option<SessionRowDonors>,
    /// Compose-transient: the compiled profile NAME donor (desktop only —
    /// the wide bottom strip's text node; the docs-session name weaves
    /// through it the same way the greeting does).
    profile_donor: Option<SceneNode>,
    /// Round 7 (PLT-4026): the open row menu (session id + anchor point).
    row_menu: Option<RowMenu>,
    /// Round 7: the active inline rename edit on a row.
    rename: Option<RenameEdit>,
    /// Round 7: the last committed rename (id, title) — the glue's one
    /// observable for the server call. Cleared by the next list adopt.
    rename_committed: Option<(String, String)>,
    // ── Global-search parity: the /search results page (the drive-search
    // submit intent's consumer; React is the spec) ───────────────────────────
    /// The screen flag: the /search results page owns the main column the
    /// way the workflows surface does (Home and a new session return to the
    /// chat surface).
    search_screen: bool,
    /// React's `q` contract: the live, trimmed query the page carries. The
    /// header bar binds it directly (React's FileSearchBar input).
    search_query: String,
    /// Whether the header bar's field owns the hidden input (React's focus).
    search_bar_open: bool,
    /// The suggestions dropdown's open state (React's showSuggestions).
    search_suggestions_open: bool,
    /// The typeahead's hits (the debounced limit-10 read).
    search_suggestions: Vec<SearchRow>,
    /// The suggestions' keyboard highlight (React's selectedIndex; None
    /// until an arrow moves it, ArrowUp from the first clears).
    search_cursor: Option<usize>,
    /// The results table's hits, the flat list React's FileList renders.
    search_rows: Vec<SearchRow>,
    /// The Type filter (React's selectedFilters.fileTypes: display names).
    search_file_types: Vec<String>,
    /// The Status filter (React's READY/RUNNING/FAILED/UNLEARNED).
    search_statuses: Vec<String>,
    /// The header bar's OWN filter state (React's FileSearchBar holds its
    /// selectedFilters locally; the toggles are local until the submit
    /// carries them into the URL contract, and the URL's changes sync
    /// them back).
    search_bar_file_types: Vec<String>,
    search_bar_statuses: Vec<String>,
    /// The results page's dropdown states.
    search_type_menu_open: bool,
    search_status_menu_open: bool,
    search_bar_filters_open: bool,
    /// Pagination: the response's hasMore and the response's nextOffset.
    search_has_more: bool,
    search_offset: u32,
    /// Loading: the first page's skeletons (React's isLoading) and the
    /// loader row's spinner (React's isLoadingMore).
    search_loading: bool,
    search_loading_more: bool,
    /// The bridge's fetch trigger (React's performSearch params): the
    /// query/fileTypes/statuses contract, the page offset, whether the page
    /// appends, and the monotonic seq. Consumed by apply.
    search_request: Option<SearchRequest>,
    /// The typeahead's own trigger (the debounced suggestions read).
    search_suggestions_request: Option<SearchRequest>,
    search_suggestions_seq: u64,
    /// The bridge's one-shot action observables (the delete confirm, the
    /// rename commit, the menu actions) — the drive lane's lastAction keys.
    search_seq: u64,
    /// The selection (React's selectedIds) and the shift anchor.
    search_selected: Vec<String>,
    search_last_selected_index: Option<usize>,
    /// The open row menu (the file id + the anchor + the delete confirm).
    search_row_menu: Option<SearchRowMenu>,
    /// The selection bar's delete confirm step (React's ConfirmationDialog
    /// semantics over the carried ids).
    search_bar_confirm: bool,
    /// The active inline rename on a results row (the Round 7 idiom).
    search_rename: Option<SearchRenameEdit>,
    search_rename_committed: Option<(String, String)>,
    /// The one-shot open intents: a chat upload's session and a Drive hit's
    /// file page (the Drive screen consumes the latter after the merge).
    search_open_hit: Option<(String, String, u64)>,
    search_open_session: Option<(String, u64)>,
    /// The bar's one-shot submit observable (the trimmed q, React's rule).
    search_bar_submitted: Option<(String, u64)>,
    /// The viewer's personal uploads folder id (the provider's own mount
    /// fetch; the Drive slice adopts the same value).
    personal_uploads_folder_id: Option<String>,
    /// React's `?integration=<slug>` scope: the page's provider scopes to
    /// the integration (the producer's TAB-suffix intent seeds it).
    search_integration_slug: Option<String>,
    /// The available integrations (React's provider's availableIntegrations,
    /// seeded from the Drive lane's published `driveIntegrations` key): the
    /// Select's options and the scope's slug→id resolution read it. An
    /// absent set or an unmatched slug keeps React's degraded no-id rule.
    search_integrations: Vec<SearchIntegration>,
    /// The integration Select's open menu (React's SelectContent).
    search_scope_menu_open: bool,
}

/// One /search hit: the /api/files/search row the results table renders
/// (the fields React's FileListRow reads).
#[derive(Clone)]
struct SearchRow {
    id: String,
    name: String,
    kind: String,
    mime_type: String,
    size: Option<i64>,
    stamp: String,
    source_service: Option<String>,
    source_title: Option<String>,
    source_url: Option<String>,
    admin: bool,
    download_kind: Option<String>,
    status: Option<&'static str>,
    status_label: &'static str,
    crumbs: Vec<(String, String)>,
    session_id: Option<String>,
}

/// The bridge's fetch trigger (React's performSearch parameters).
#[derive(Clone)]
struct SearchRequest {
    query: String,
    file_types: String,
    statuses: String,
    integration_id: Option<String>,
    offset: u32,
    append: bool,
    seq: u64,
}

/// The open row menu on a results row (the file id, never the index — the
/// list can refetch underneath an open menu — plus the delete confirm).
struct SearchRowMenu {
    file_id: String,
    anchor: (f64, f64),
    confirming_delete: bool,
}

/// The active inline rename on a results row (the Round 7 idiom's shape).
#[derive(Clone)]
struct SearchRenameEdit {
    file_id: String,
    draft: String,
}

/// The tap modifiers (React's ctrl/meta toggle and shift range) carried
/// through the modifier-aware tap lane (the Drive slice's shared shape).
#[derive(Clone, Copy)]
pub struct TapModifiers {
    pub ctrl: bool,
    pub shift: bool,
}

/// One available integration (React's availableIntegrations row: the id
/// the request's integrationId carries, the service the slug resolves).
#[derive(Clone)]
struct SearchIntegration {
    id: String,
    service: String,
}

#[wasm_bindgen]
impl AppInteractions {
    #[wasm_bindgen(constructor)]
    pub fn new(frame: String) -> Result<AppInteractions, JsValue> {
        Self::new_core(&frame).map_err(|err| JsValue::from_str(&err))
    }

    /// Register one font for overlay text measurement (the same
    /// accumulate-by-name policy as the renderer's font surface).
    pub fn set_font_bytes(&mut self, name: String, bytes: Vec<u8>) -> Result<(), JsValue> {
        if name.is_empty() {
            return Err(JsValue::from_str("font name must be non-empty"));
        }
        self.fonts.add_font_bytes(&name, bytes);
        self.have_font = true;
        Ok(())
    }

    /// The manifest's control ids (the interaction surface).
    pub fn control_ids(&self) -> Vec<String> {
        self.spec
            .controls
            .iter()
            .map(|c| c.id.to_string())
            .collect()
    }

    /// A control's BASE rect (frame coordinates) as `(x, y, w, h)`. The
    /// painted composer card is addressable as `"composer-card"` — the
    /// edges the thread bubbles must match exactly.
    pub fn control_rect(&self, id: String) -> Option<Vec<f64>> {
        if id == "composer-card" {
            let (x, y, w, h) = self.spec.card;
            return Some(vec![x, y, w, h]);
        }
        self.spec
            .controls
            .iter()
            .find(|c| c.id == id)
            .map(|c| vec![c.x, c.y, c.w, c.h])
    }

    /// Hit-test in frame coordinates against the EFFECTIVE rects (the
    /// dock and collapse states move controls). Menu options are not
    /// controls; collapsed sidebar controls are inactive.
    pub fn hit_test(&self, x: f64, y: f64) -> Option<String> {
        for (index, control) in self.spec.controls.iter().enumerate() {
            if self.control_active(index) && self.contains(control, x, y) {
                return Some(control.id.to_string());
            }
        }
        None
    }

    /// Dispatch one tap in frame coordinates. Menu option taps, the
    /// collapsed-state expand affordance, and control taps all route
    /// through here.
    pub fn tap(&mut self, x: f64, y: f64) -> TapOutcome {
        self.tap_dispatch(x, y, false, None)
    }

    /// The shared tap path: `is_double` marks the glue's double-click lane,
    /// `modifiers` carries React's ctrl/meta and shift gestures.
    fn tap_dispatch(
        &mut self,
        x: f64,
        y: f64,
        is_double: bool,
        modifiers: Option<TapModifiers>,
    ) -> TapOutcome {
        if self.collapsed {
            let (ex, ey, ew, eh) = self.spec.expand_rect;
            if x >= ex && x <= ex + ew && y >= ey && y <= ey + eh {
                self.collapsed = false;
                self.last_action = "sidebar-reexpand".to_string();
                return self.outcome(1);
            }
        }
        // Round 7: an open rename swallows the next tap — cancel first,
        // and never let the same tap also open a row or a menu (an edit
        // abandoned by tapping away must not trigger anything else).
        if self.rename.is_some() {
            self.cancel_rename();
            return self.outcome(1);
        }
        // Global-search parity: the page's own rename capture swallows the
        // next tap the same way.
        if self.search_rename.is_some() {
            self.search_rename = None;
            self.search_bar_open = false;
            self.last_action = "search-rename-cancel".to_string();
            return self.outcome(1);
        }
        // An outside-tap dismissal counts as an executed action: the page
        // only re-presents on executed > 0, and a dismissal that does not
        // re-present leaves the stale open toggle on the canvas (the
        // real-iPhone bug).
        let mut dismissed = false;
        if let Some(menu_index) = self.menu {
            if let Some(option) = self.menu_option_at(menu_index, x, y) {
                self.select_menu_option(menu_index, &option);
                return self.outcome(1);
            }
            // Outside the menu: close it, then keep dispatching the tap.
            self.menu = None;
            dismissed = true;
        }
        // Round 7: the open row menu routes like the control menus — an
        // option hit executes, an outside tap closes and keeps going.
        if self.row_menu.is_some() {
            if let Some(option) = self.row_menu_option_at(x, y) {
                self.execute_row_menu_option(&option);
                return self.outcome(1);
            }
            self.row_menu = None;
            dismissed = true;
        }
        // Global-search parity: the results page's row menu routes the same
        // way; its filter dropdowns close on an outside tap and keep
        // dispatching.
        if self.search_row_menu.is_some() {
            if let Some(option) = self.search_row_menu_option_at(x, y) {
                self.execute_search_menu_option(&option);
                return self.outcome(1);
            }
            self.search_row_menu = None;
            dismissed = true;
        }
        for (index, control) in self.spec.controls.iter().enumerate() {
            if !self.control_active(index) || !self.contains(control, x, y) {
                continue;
            }
            // Tapping anywhere that is not the search control itself
            // dismisses the open search field (real-app behavior). The
            // control hit itself reports executed=1, which re-presents.
            if self.search_open && control.id != "sidebar-search" {
                self.search_open = false;
                self.search = None;
            }
            self.dispatch(index, x, y);
            return self.outcome(1);
        }
        // Global-search parity: the results page's own regions answer taps
        // while the screen owns the main column.
        if let Some(outcome) = self.dispatch_search_tap(x, y, is_double, modifiers) {
            return outcome;
        }
        // A complete miss dismisses the open search field too.
        if self.search_open {
            self.search_open = false;
            self.search = None;
            self.last_action = "search-close".to_string();
            dismissed = true;
        }
        self.outcome(if dismissed { 1 } else { 0 })
    }

    /// Focus the composer (the glue focuses the hidden native input —
    /// that is what actually opens the iOS soft keyboard).
    pub fn focus_composer(&mut self) -> TapOutcome {
        self.focus = true;
        self.caret_on = true;
        self.last_action = "focus".to_string();
        self.outcome(1)
    }

    pub fn blur_composer(&mut self) -> TapOutcome {
        self.focus = false;
        self.outcome(0)
    }

    /// Append typed text — to the rename draft when renaming, to the open
    /// search field when the search box is open, to the composer otherwise.
    pub fn insert_text(&mut self, text: String) -> TapOutcome {
        if let Some(rename) = self.rename.as_mut() {
            rename.draft.push_str(&text);
            self.last_action = "rename-type".to_string();
        } else if self.search_open {
            let search = self.search.get_or_insert_with(String::new);
            search.push_str(&text);
            self.last_action = format!("search:{}", search);
        } else {
            self.text.push_str(&text);
            self.last_action = "type".to_string();
        }
        self.outcome(1)
    }

    /// Replace the active field's text (the hidden input's full value).
    pub fn set_text(&mut self, text: String) -> TapOutcome {
        if let Some(rename) = self.rename.as_mut() {
            rename.draft = text;
            self.last_action = "rename-type".to_string();
        } else if let Some(rename) = self.search_rename.as_mut() {
            // Global-search parity: the row rename's edit card owns the
            // input while it is open.
            rename.draft = text;
            self.last_action = "search-rename-type".to_string();
        } else if self.search_bar_open {
            // React's FileSearchBar binds the input to the live query state;
            // the typeahead trigger rides every change.
            self.search_query = text;
            self.search_suggestions_open = true;
            self.search_cursor = None;
            self.search_suggestions.clear();
            self.publish_search_suggestions_request();
            self.last_action = format!("search-bar-type:{}", self.search_query);
        } else if self.search_open {
            self.search = Some(text);
            self.last_action = format!("search:{}", self.search.clone().unwrap_or_default());
        } else {
            self.text = text;
            self.last_action = "type".to_string();
        }
        self.outcome(1)
    }

    /// Enter and the send button share this path. An empty composer is a
    /// recorded no-op (nothing is sent). The reply arrives through the
    /// session watch frames — submit appends only the user row and the
    /// glue sends the returned draft (launch on the first turn, followup
    /// after).
    pub fn submit(&mut self) -> TapOutcome {
        // Round 7: an open rename owns Enter — the commit, never a send.
        if let Some((_, _)) = self.rename_committed.take() {
            // The previous commit is consumed by the next submit (one-shot
            // semantics for the glue's observer).
        }
        if let Some(rename) = self.rename.take() {
            let title = rename.draft.trim().to_string();
            let id = rename.session_id;
            if title.is_empty() {
                // An empty draft cancels — a blank title never commits.
                self.focus = false;
                self.last_action = "rename-cancel".to_string();
                return self.outcome(1);
            }
            self.set_row_title(&id, &title);
            self.rename_committed = Some((id.clone(), title.clone()));
            self.focus = false;
            self.last_action = format!("rename-commit:{id}");
            return self.outcome(1);
        }
        // Global-search parity: the page's row rename owns Enter the same
        // way — the commit publishes the one-shot observable; an empty
        // draft cancels.
        if self.search_rename.is_some() {
            if let Some(action) = self.commit_search_rename() {
                self.last_action = action;
                return self.outcome(1);
            }
            return self.outcome(1);
        }
        // Global-search parity: the header bar's capture owns Enter — a
        // highlighted suggestion opens (React's combobox rule), otherwise
        // the /search submit contract runs.
        if self.search_bar_open {
            if let Some(cursor) = self.search_cursor {
                if let Some(action) = self.open_search_suggestion(cursor) {
                    self.last_action = action;
                    return self.outcome(1);
                }
            }
            let action = self.submit_search_bar();
            self.last_action = action;
            return self.outcome(1);
        }
        match self.submit_draft() {
            Some(value) => {
                self.last_action = format!("submit:{value}");
                self.outcome(1)
            }
            None => {
                self.last_action = "submit-blocked-empty".to_string();
                self.outcome(0)
            }
        }
    }

    // ── Round 7 (PLT-4026): the minimal row menu + the inline rename ────────

    /// Open or drive the minimal row menu (Alec's 7:21a decision): the
    /// glue calls this on a LONG-PRESS (or right-click) in frame
    /// coordinates. With no menu open it opens on the rendered row under
    /// the point; with one open it routes option taps and outside-tap
    /// closes. Fails closed (executed=0) where no row renders: mobile,
    /// an empty list, a point beyond the loaded rows, or the collapsed
    /// sidebar. An active rename cancels first.
    pub fn row_menu(&mut self, x: f64, y: f64) -> TapOutcome {
        if self.rename.is_some() {
            self.cancel_rename();
            return self.outcome(1);
        }
        // Global-search parity: the page's rename capture swallows the press
        // first, then its own row menu routes like the session one.
        if self.search_rename.is_some() {
            self.search_rename = None;
            self.search_bar_open = false;
            self.last_action = "search-rename-cancel".to_string();
            return self.outcome(1);
        }
        if self.search_row_menu.is_some() {
            if let Some(option) = self.search_row_menu_option_at(x, y) {
                self.execute_search_menu_option(&option);
                return self.outcome(1);
            }
            self.search_row_menu = None;
            self.last_action = "search-row-menu-close".to_string();
            return self.outcome(1);
        }
        if self.search_screen && self.spec.name == "desktop" && y >= SEARCH_ROWS_TOP {
            let row = ((y - SEARCH_ROWS_TOP) / SEARCH_ROW_PITCH).floor() as usize;
            if row < self.search_rows.len() && !self.search_row_menu_options_for(row).is_empty() {
                self.search_row_menu = Some(SearchRowMenu {
                    file_id: self.search_rows[row].id.clone(),
                    anchor: (x, y),
                    confirming_delete: false,
                });
                self.last_action = "search-row-menu-open".to_string();
                return self.outcome(1);
            }
        }
        if self.row_menu.is_some() {
            if let Some(option) = self.row_menu_option_at(x, y) {
                self.execute_row_menu_option(&option);
                return self.outcome(1);
            }
            self.row_menu = None;
            self.last_action = "row-menu-close".to_string();
            return self.outcome(1);
        }
        match self.row_index_at(x, y) {
            Some(index) => {
                self.row_menu = Some(RowMenu {
                    session_id: self.sessions[index].id.clone(),
                    anchor: (x, y),
                });
                self.last_action = "row-menu-open".to_string();
                self.outcome(1)
            }
            None => self.outcome(0),
        }
    }

    /// Cancel the open rename (Escape / blur / an empty commit). The row
    /// keeps its title; the commit observable stays null. A no-op when
    /// nothing renames.
    pub fn cancel_rename(&mut self) -> TapOutcome {
        if self.rename.take().is_none() {
            return self.outcome(0);
        }
        self.focus = false;
        self.last_action = "rename-cancel".to_string();
        self.outcome(1)
    }

    /// Toggle the caret's blink phase (the glue drives this every ~500ms
    /// while the composer is focused; the caret draws only in the on
    /// phase).
    pub fn toggle_caret(&mut self) -> TapOutcome {
        self.caret_on = !self.caret_on;
        self.outcome(1)
    }

    /// The current UI state plus the effective geometry manifest (frame
    /// coordinates): `focus`, `text`, `lastAction`, `menu` +
    /// `menuOptions` rects, `selection`, `search`, `searchOpen`,
    /// `collapsed`, `chip`, `thread`, and `geometry` (docked/dockTop, the
    /// composer card, the thread column, bubble rects, the chip, the
    /// expand affordance, and every control's effective rect).
    pub fn ui_state_json(&mut self) -> String {
        let bubbles = self.thread_bubbles();
        let mut selection = Map::new();
        for (key, value) in &self.selection {
            selection.insert(key.clone(), value.clone());
        }
        let focus = if self.rename.is_some() {
            Value::from("row-rename")
        } else {
            self.focus.then_some("composer").into()
        };
        let state = json!({
            "frame": self.spec.name,
            "focus": focus,
            // The observable blink phase (harness surface): true only
            // while focused AND in the blink's on phase.
            "caretOn": self.focus && self.caret_on,
            "text": self.text,
            "lastAction": self.last_action,
            "menu": self.menu.map(|i| self.spec.controls[i].id),
            "menuOptions": self.menu_options_json(),
            "selection": selection,
            "search": self.search,
            "searchOpen": self.search_open,
            "collapsed": self.collapsed,
            "chip": self.chip_label,
            "thread": self
                .thread
                .iter()
                .map(|m| json!({"role": m.role, "text": m.text}))
                .collect::<Vec<_>>(),
            // Round 5 (core use): the active v0 session + its status.
            "activeSession": self.active_session,
            "sessionStatus": self.session_status,
            // Phase 1 (PLT-4026): the read-only data layer's live state.
            "greeting": self
                .greeting
                .as_deref()
                .filter(|name| !name.is_empty())
                .map(woven_greeting),
            "profileName": self
                .greeting
                .as_deref()
                .filter(|name| !name.is_empty()),
            "sessions": self
                .sessions
                .iter()
                .map(|s| json!({
                    "id": s.id,
                    "title": s.title,
                    "status": s.status,
                    "subtitle": s.subtitle,
                }))
                .collect::<Vec<_>>(),
            // Round 7 (PLT-4026): the minimal row menu + the rename flow.
            "rowMenu": match &self.row_menu {
                Some(menu) => json!({
                    "sessionId": menu.session_id,
                    "options": self.row_menu_options_json(),
                }),
                None => Value::Null,
            },
            "rename": match &self.rename {
                Some(rename) => json!({
                    "sessionId": rename.session_id,
                    "draft": rename.draft,
                }),
                None => Value::Null,
            },
            "renameCommitted": match &self.rename_committed {
                Some((id, title)) => json!({
                    "sessionId": id,
                    "title": title,
                }),
                None => Value::Null,
            },
            // Global-search parity: the /search results page's state (the
            // drive-search submit intent's consumer). The block publishes
            // even while the screen is closed so the one-shot intents stay
            // readable for the bridge. Keyed `searchPage` — the sidebar's
            // chat-search text keeps its own `search` key.
            "screen": if self.search_screen { "search" } else { "chat" },
            "searchPage": self.search_state_json(),
            "geometry": self.geometry_json(&bubbles),
        });
        serde_json::to_string(&state).expect("ui state serializes")
    }

    /// The current overlay nodes serialized as a scene v0 node array —
    /// `[]` at rest.
    pub fn overlay_nodes_json(&mut self) -> String {
        serde_json::to_string(&self.overlay_nodes()).expect("overlay nodes serialize")
    }

    /// Compose the base frame with the interaction layer: at rest the
    /// base is returned unchanged; once a thread exists the welcome
    /// headline hides and the painted composer card docks at the bottom;
    /// when collapsed the sidebar hides and the main column recenters.
    /// Overlays ride on top at z >= 9000.
    pub fn compose(&mut self, base_json: String) -> Result<String, JsValue> {
        self.compose_core(&base_json)
            .map_err(|err| JsValue::from_str(&err))
    }

    // ── Phase 1 (PLT-4026): the read-only Nomic data layer ─────────────────
    // All same-origin, driven by the shipped glue with fetch/EventSource
    // (no XHR anywhere); these methods own the state and the paint.

    /// Store the real greeting: the display name from
    /// `GET /api/docs-session`. The next compose weaves the name into the
    /// compiled welcome copy ("Welcome fellow, nice to see you. What's
    /// new?") in the compiled node's own style. Returns whether the
    /// stored greeting changed.
    pub fn set_greeting(&mut self, name: String) -> bool {
        let trimmed = name.trim().to_string();
        if trimmed.is_empty() {
            // An empty name means no data: clear any stored greeting so
            // the compiled copy paints unchanged.
            let changed = self.greeting.take().is_some();
            return changed;
        }
        let changed = self.greeting.as_deref() != Some(trimmed.as_str());
        if changed {
            self.greeting = Some(trimmed);
        }
        changed
    }

    /// Replace the session list from the v0 `list_agents` envelope
    /// (`{data: [{id, status, title, updatedAt}], nextCursor}`). Returns
    /// the number of rows adopted. The next compose replaces the painted
    /// past-session rows. A malformed envelope adopts nothing and errors.
    pub fn apply_agent_list(&mut self, v0_json: String, now_ms: f64) -> Result<u32, JsValue> {
        self.apply_agent_list_core(&v0_json, now_ms)
            .map_err(|err| JsValue::from_str(&err))
    }

    /// Apply one session list-watch frame (`list.status` / `list.title`).
    /// Returns 1 when a row changed (a frame for an unknown session adopts
    /// a new row, matching the wire's new-session announcements), 0
    /// otherwise. Unknown events and malformed payloads are ignored,
    /// never fatal.
    pub fn apply_list_frame(&mut self, event: String, data_json: String, now_ms: f64) -> u32 {
        let Ok(data) = serde_json::from_str::<Value>(&data_json) else {
            return 0;
        };
        let Some(session_id) = data
            .get("sessionId")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|id| !id.is_empty())
            .map(str::to_string)
        else {
            return 0;
        };
        match event.as_str() {
            "list.status" => {
                let status = data
                    .get("sessionStatus")
                    .and_then(Value::as_str)
                    .unwrap_or("finished")
                    .to_string();
                let subtitle = data
                    .get("updatedAt")
                    .and_then(Value::as_str)
                    .map(|at| relative_time_from_ms(at, now_ms))
                    .unwrap_or_default();
                match self.sessions.iter().position(|row| row.id == session_id) {
                    Some(index) => {
                        let row = &mut self.sessions[index];
                        let changed = row.status != status
                            || (!subtitle.is_empty() && row.subtitle != subtitle);
                        row.status = status;
                        if !subtitle.is_empty() {
                            row.subtitle = subtitle;
                        }
                        u32::from(changed)
                    }
                    None => {
                        self.sessions.push(SessionRow {
                            id: session_id,
                            title: "New session".to_string(),
                            status,
                            subtitle,
                        });
                        1
                    }
                }
            }
            "list.title" => {
                let title = data
                    .get("title")
                    .and_then(Value::as_str)
                    .map(str::trim)
                    .filter(|t| !t.is_empty())
                    .unwrap_or("New session")
                    .to_string();
                match self.sessions.iter().position(|row| row.id == session_id) {
                    Some(index) => {
                        let row = &mut self.sessions[index];
                        let changed = row.title != title;
                        row.title = title;
                        u32::from(changed)
                    }
                    None => {
                        self.sessions.push(SessionRow {
                            id: session_id,
                            title,
                            status: "finished".to_string(),
                            subtitle: String::new(),
                        });
                        1
                    }
                }
            }
            _ => 0,
        }
    }

    // ── Round 5 (core use): the v0 chat loop state machine ────────────────
    // The wasm layer owns state; the glue owns I/O (launch/followup
    // fetches, the watch stream).

    /// New Session: clears the thread and unbinds the active session.
    /// Returns whether there was state to clear.
    pub fn begin_new_session(&mut self) -> bool {
        let had = !self.thread.is_empty()
            || self.active_session.is_some()
            || self.session_status.is_some();
        self.thread.clear();
        self.active_session = None;
        self.session_status = None;
        had
    }

    /// Binds the active session (after launch returns the new id, or an
    /// open takes an existing one). Returns whether the binding changed.
    pub fn bind_session(&mut self, id: String) -> bool {
        let trimmed = id.trim().to_string();
        if trimmed.is_empty() {
            return false;
        }
        let changed = self.active_session.as_deref() != Some(trimmed.as_str());
        if changed {
            self.active_session = Some(trimmed);
        }
        changed
    }

    /// Take the composer's draft for sending: appends the user row to the
    /// thread, clears the draft, and returns the prompt text for the glue
    /// (launch on the first turn, followup after). None when the draft is
    /// empty.
    pub fn submit_draft(&mut self) -> Option<String> {
        let value = self.text.trim().to_string();
        if value.is_empty() {
            return None;
        }
        self.thread.push(ThreadMessage {
            role: "user",
            text: value.clone(),
            id: None,
        });
        self.text = String::new();
        // The first send docks the composer and hides the welcome headline.
        Some(value)
    }

    /// Adopt a v0 `get_conversation` envelope (open a past session):
    /// binds the session, paints the transcript (user rows + assistant
    /// text + narration; thinking/tool skip). Returns the painted rows.
    pub fn apply_conversation(&mut self, conversation_json: String) -> Result<u32, JsValue> {
        self.apply_conversation_core(&conversation_json)
            .map_err(|err| JsValue::from_str(&err))
    }

    /// Apply one SESSION watch frame (snapshot / message / live / status /
    /// title) for the active session. Returns 1 when state changed.
    pub fn apply_watch_frame(&mut self, event: String, data_json: String) -> u32 {
        let Ok(data) = serde_json::from_str::<Value>(&data_json) else {
            return 0;
        };
        // Frames for any session other than the active one never apply.
        let Some(active) = self.active_session.clone() else {
            return 0;
        };
        if data
            .get("sessionId")
            .and_then(Value::as_str)
            .map(|id| id != active)
            .unwrap_or(false)
        {
            return 0;
        }
        match event.as_str() {
            "session.snapshot" => {
                let Some(messages) = data.get("messages").and_then(Value::as_array) else {
                    return 0;
                };
                let thread: Vec<ThreadMessage> =
                    messages.iter().filter_map(wire_message_to_thread).collect();
                let changed = thread.len() != self.thread.len()
                    || thread
                        .iter()
                        .zip(self.thread.iter())
                        .any(|(a, b)| a.text != b.text || a.role != b.role);
                if !changed {
                    return 0;
                }
                let painted = thread.len() as u32;
                self.thread = thread;
                if let Some(status) = data.get("sessionStatus").and_then(Value::as_str) {
                    self.session_status = Some(status.to_string());
                    self.set_row_status(&active, status, None);
                }
                if let Some(title) = data.get("title").and_then(Value::as_str) {
                    self.set_row_title(&active, title);
                }
                painted
            }
            "session.message" => {
                let Some(message) = data.get("message") else {
                    return 0;
                };
                let Some(entry) = wire_message_to_thread(message) else {
                    return 0;
                };
                // Upsert by persisted id: the final replaces the in-flight
                // bubble, never duplicates it.
                let existing = entry
                    .id
                    .as_deref()
                    .and_then(|id| self.thread.iter().position(|m| m.id.as_deref() == Some(id)));
                match existing {
                    Some(index) => {
                        let changed = self.thread[index].text != entry.text;
                        self.thread[index] = entry;
                        u32::from(changed)
                    }
                    None => {
                        self.thread.push(entry);
                        1
                    }
                }
            }
            "session.live" => {
                let delta = data
                    .get("msg")
                    .filter(|msg| {
                        msg.get("type").and_then(Value::as_str) == Some("agent.response.delta")
                    })
                    .and_then(|msg| msg.get("delta"))
                    .and_then(Value::as_str)
                    .map(str::to_string);
                let Some(delta) = delta else {
                    return 0;
                };
                let frame_id = data.get("id").and_then(Value::as_str).map(str::to_string);
                // The in-flight bubble: the last assistant row when its id
                // matches the frame's (or it has no id yet); else a new row.
                let matches_in_flight = |m: &ThreadMessage| {
                    m.role == "assistant"
                        && match (&frame_id, &m.id) {
                            (Some(frame), Some(existing)) => frame == existing,
                            (Some(_), None) => true,
                            (None, _) => true,
                        }
                };
                if let Some(index) = self.thread.iter().rposition(matches_in_flight) {
                    self.thread[index].text.push_str(&delta);
                    if let Some(id) = frame_id {
                        self.thread[index].id = Some(id);
                    }
                } else {
                    self.thread.push(ThreadMessage {
                        role: "assistant",
                        text: delta,
                        id: frame_id,
                    });
                }
                1
            }
            "session.status" => {
                let Some(status) = data
                    .get("status")
                    .and_then(Value::as_str)
                    .map(str::to_string)
                else {
                    return 0;
                };
                let changed = self.session_status.as_deref() != Some(status.as_str());
                self.session_status = Some(status.clone());
                // The sidebar row follows: the session watch is the only
                // live signal for background agents (the list-watch frames
                // interactive sessions only).
                self.set_row_status(&active, &status, None);
                u32::from(changed)
            }
            "session.title" => {
                let Some(title) = data
                    .get("title")
                    .and_then(Value::as_str)
                    .map(str::to_string)
                else {
                    return 0;
                };
                self.set_row_title(&active, &title);
                1
            }
            _ => 0,
        }
    }
}

impl AppInteractions {
    /// The portable core behind the wasm constructor (String errors, so
    /// native tests can exercise the fail-closed paths — wasm-bindgen's
    /// `JsValue` cannot be constructed off-wasm).
    fn new_core(frame: &str) -> Result<AppInteractions, String> {
        let spec = match frame {
            "mobile" => &MOBILE_SPEC,
            "desktop" => &DESKTOP_SPEC,
            other => {
                return Err(format!(
                    "unknown frame `{other}`: expected 'mobile' or 'desktop'"
                ))
            }
        };
        Ok(AppInteractions::with_spec(spec))
    }

    /// The portable core behind `compose`.
    fn compose_core(&mut self, base_json: &str) -> Result<String, String> {
        let mut document = SceneDocument::from_json_str(base_json)
            .map_err(|err| format!("invalid base document: {err}"))?;

        let docked = self.docked();
        let dock_shift = if docked {
            self.dock_top() - self.spec.card.1
        } else {
            0.0
        };
        let collapse_shift = if self.collapsed {
            -self.spec.sidebar_width / 2.0
        } else {
            0.0
        };

        // Node-level clear-before-paint: the renderer draws every text node
        // in a separate pass AFTER all shapes (headless.rs splits text out
        // of the frame), so a shape mask can never hide painted text. When
        // an overlay replaces a painted label — the chip label after a
        // model pick, the composer placeholder while focused/typing, the
        // Phase 1 woven welcome, the painted sidebar rows — the painted
        // node is REMOVED and the overlay paints once.
        let replace_chip = self.chip_label.is_some();
        let replace_input = self.focus || !self.text.is_empty();
        let weave_greeting = self
            .greeting
            .as_deref()
            .map(|name| !name.is_empty())
            .unwrap_or(false);
        let replace_sessions = !self.sessions.is_empty() && self.spec.name == "desktop";
        let input_rect = self
            .spec
            .controls
            .iter()
            .find(|c| matches!(c.kind, Kind::Input))
            .map(|c| (c.x, c.y, c.w, c.h));

        // Phase 1 donor capture (before any masking): the compiled nodes
        // the real data renders through — the welcome text (either frame)
        // and, on desktop, the painted "Past sessions" row anchors.
        let greeting_donor = if weave_greeting {
            document
                .frame
                .nodes
                .iter()
                .find(|node| Self::is_welcome(node))
                .cloned()
        } else {
            None
        };
        let session_donors = if replace_sessions {
            capture_session_donors(
                &document.frame.nodes,
                self.spec.sidebar_width,
                self.spec.height,
            )
        } else {
            None
        };
        let profile_donor = if weave_greeting {
            capture_profile_donor(
                &document.frame.nodes,
                self.spec.sidebar_width,
                self.spec.height,
            )
        } else {
            None
        };
        self.greeting_donor = greeting_donor.clone();
        self.session_donors = session_donors.clone();
        self.profile_donor = profile_donor.clone();

        let mut kept: Vec<SceneNode> = Vec::with_capacity(document.frame.nodes.len());
        for node in document.frame.nodes.iter() {
            if docked && Self::is_welcome(node) {
                continue;
            }
            // Global-search parity: the results page's main column replaces
            // the chat surface's own chrome — the welcome headline and the
            // composer card cluster yield while the page is open (React's
            // page has neither).
            if self.search_screen && self.spec.name == "desktop" {
                if Self::is_welcome(node) {
                    continue;
                }
                if node_bbox(node).is_some_and(|(x, y, w, h)| {
                    let (cx, cy, cw, ch) = self.spec.card;
                    x >= cx - 6.0
                        && y >= cy - 6.0
                        && x + w <= cx + cw + 6.0
                        && y + h <= cy + ch + 6.0
                }) {
                    continue;
                }
            }
            if self.collapsed && Self::is_sidebar_node(node, self.spec.sidebar_width) {
                continue;
            }
            if replace_chip && Self::is_text_inside(node, self.spec.chip_rect, 8.0) {
                continue;
            }
            if replace_input
                && input_rect
                    .map(|rect| Self::is_text_inside(node, rect, 8.0))
                    .unwrap_or(false)
            {
                continue;
            }
            // The woven welcome replaces its painted donor (same node,
            // same style — only the text changes).
            if weave_greeting
                && greeting_donor
                    .as_ref()
                    .is_some_and(|donor| same_node(node, donor))
            {
                continue;
            }
            // The woven profile name replaces its painted donor the same
            // way (desktop only — no compiled strip, no weave).
            if weave_greeting
                && profile_donor
                    .as_ref()
                    .is_some_and(|donor| same_node(node, donor))
            {
                continue;
            }
            // Real rows replace the painted sidebar rows they render
            // through (the donors are exactly the masked nodes).
            if replace_sessions
                && session_donors
                    .as_ref()
                    .is_some_and(|donors| donors.is_donor(node))
            {
                continue;
            }
            kept.push(node.clone());
        }
        for node in &mut kept {
            let Some((x, y, w, h)) = node_bbox(node) else {
                continue;
            };
            let (cx, cy, cw, ch) = self.spec.card;
            if x >= cx - 6.0 && y >= cy - 6.0 && x + w <= cx + cw + 6.0 && y + h <= cy + ch + 6.0 {
                // The painted composer card cluster moves with the dock.
                shift_node(node, collapse_shift, if docked { dock_shift } else { 0.0 });
            } else if self.collapsed
                && w >= self.spec.width - self.spec.sidebar_width - 40.0
                && h >= 40.0
                && x >= self.spec.sidebar_width - 2.0
            {
                // A main background band extends to the full frame so no
                // beige strip survives the reclaim.
                set_node_x_width(node, 0.0, self.spec.width);
            } else if self.collapsed && x >= self.spec.sidebar_width - 2.0 {
                // The main column recenters into the reclaimed width.
                shift_node(node, collapse_shift, 0.0);
            }
        }
        kept.extend(self.overlay_nodes());
        document.frame.nodes = kept;
        serde_json::to_string(&document).map_err(|err| format!("compose serialization: {err}"))
    }

    fn with_spec(spec: &'static FrameSpec) -> AppInteractions {
        AppInteractions {
            spec,
            fonts: FontLibrary::empty(),
            have_font: false,
            focus: false,
            text: String::new(),
            thread: Vec::new(),
            menu: None,
            selection: Vec::new(),
            search_open: false,
            search: None,
            collapsed: false,
            chip_label: None,
            last_action: String::new(),
            ring: None,
            row: None,
            caret_on: false,
            active_session: None,
            session_status: None,
            greeting: None,
            sessions: Vec::new(),
            greeting_donor: None,
            session_donors: None,
            profile_donor: None,
            row_menu: None,
            rename: None,
            rename_committed: None,
            search_screen: false,
            search_query: String::new(),
            search_bar_open: false,
            search_suggestions_open: false,
            search_suggestions: Vec::new(),
            search_cursor: None,
            search_rows: Vec::new(),
            search_file_types: Vec::new(),
            search_statuses: Vec::new(),
            search_bar_file_types: Vec::new(),
            search_bar_statuses: Vec::new(),
            search_type_menu_open: false,
            search_status_menu_open: false,
            search_bar_filters_open: false,
            search_has_more: false,
            search_offset: 0,
            search_loading: false,
            search_loading_more: false,
            search_request: None,
            search_suggestions_request: None,
            search_suggestions_seq: 0,
            search_seq: 0,
            search_selected: Vec::new(),
            search_last_selected_index: None,
            search_row_menu: None,
            search_bar_confirm: false,
            search_rename: None,
            search_rename_committed: None,
            search_open_hit: None,
            search_open_session: None,
            search_bar_submitted: None,
            personal_uploads_folder_id: None,
            search_integration_slug: None,
            search_integrations: Vec::new(),
            search_scope_menu_open: false,
        }
    }
}

#[cfg(not(target_arch = "wasm32"))]
impl AppInteractions {
    /// Native test surface: the same fail-closed paths with plain error
    /// text (wasm-bindgen's `JsValue` panics off-wasm, so the error-path
    /// tests ride these shims — the same core the wasm methods call).
    pub fn new_native(frame: &str) -> Result<AppInteractions, String> {
        Self::new_core(frame)
    }

    pub fn compose_native(&mut self, base_json: &str) -> Result<String, String> {
        self.compose_core(base_json)
    }

    /// The v0 envelope parse with plain error text, for the native
    /// error-path tests.
    pub fn apply_agent_list_native(&mut self, v0_json: &str, now_ms: f64) -> Result<u32, String> {
        self.apply_agent_list_core(v0_json, now_ms)
    }

    /// The conversation envelope parse with plain error text.
    pub fn apply_conversation_native(&mut self, conversation_json: &str) -> Result<u32, String> {
        self.apply_conversation_core(conversation_json)
    }
}

// ── internal: state machine ─────────────────────────────────────────────────

impl AppInteractions {
    /// Update a sidebar row's status (and subtitle when given) by session
    /// id — the session watch's own frames keep the active session's row
    /// live (the list-watch frames interactive sessions only).
    fn set_row_status(&mut self, session_id: &str, status: &str, subtitle: Option<String>) {
        if let Some(row) = self.sessions.iter_mut().find(|row| row.id == session_id) {
            row.status = status.to_string();
            if let Some(subtitle) = subtitle {
                if !subtitle.is_empty() {
                    row.subtitle = subtitle;
                }
            }
        }
    }

    /// Retitle a sidebar row by session id.
    fn set_row_title(&mut self, session_id: &str, title: &str) {
        if let Some(row) = self.sessions.iter_mut().find(|row| row.id == session_id) {
            row.title = title.to_string();
        }
    }

    // ── Round 7 internals: the row menu + the inline rename ──────────────

    /// The rendered rows control (desktop), when active.
    fn rows_control(&self) -> Option<&Control> {
        let (index, control) = self
            .spec
            .controls
            .iter()
            .enumerate()
            .find(|(_, c)| matches!(c.kind, Kind::Rows(_)))?;
        if self.control_active(index) && !self.sessions.is_empty() {
            Some(control)
        } else {
            None
        }
    }

    /// The row index under a point, when a rendered row is there.
    fn row_index_at(&self, x: f64, y: f64) -> Option<usize> {
        let control = self.rows_control()?;
        if !self.contains(control, x, y) {
            return None;
        }
        let pitch = match control.kind {
            Kind::Rows(pitch) => pitch,
            _ => return None,
        };
        let index = ((y - control.y) / pitch).floor() as usize;
        if index < self.sessions.len() {
            Some(index)
        } else {
            None
        }
    }

    /// The row menu's card rect, anchored at the press point and clamped
    /// inside the frame (and inside the sidebar's width band on desktop).
    fn row_menu_box(&self) -> (f64, f64, f64, f64) {
        let width = 140.0;
        let height = ROW_MENU_OPTIONS.len() as f64 * MENU_ROW_HEIGHT + 12.0;
        let Some(menu) = &self.row_menu else {
            return (0.0, 0.0, width, height);
        };
        let sidebar = self.spec.sidebar_width;
        let max_x = if sidebar > 0.0 {
            (sidebar - width - 8.0).max(8.0)
        } else {
            (self.spec.width - width - 8.0).max(8.0)
        };
        let x = menu.anchor.0.clamp(8.0, max_x);
        let y = menu
            .anchor
            .1
            .clamp(8.0, (self.spec.height - height - 8.0).max(8.0));
        (x, y, width, height)
    }

    /// The row menu's option rects (frame coordinates).
    fn row_menu_option_rects(&self) -> Vec<(String, f64, f64, f64, f64)> {
        let (bx, by, bw, _) = self.row_menu_box();
        ROW_MENU_OPTIONS
            .iter()
            .enumerate()
            .map(|(i, option)| {
                (
                    option.to_string(),
                    bx,
                    by + 6.0 + i as f64 * MENU_ROW_HEIGHT,
                    bw,
                    MENU_ROW_HEIGHT,
                )
            })
            .collect()
    }

    fn row_menu_option_at(&self, x: f64, y: f64) -> Option<String> {
        self.row_menu_option_rects()
            .into_iter()
            .find(|(_, ox, oy, ow, oh)| x >= *ox && x <= ox + ow && y >= *oy && y <= oy + oh)
            .map(|(label, _, _, _, _)| label)
    }

    /// The row menu options with rects, for ui_state (harness clicks).
    fn row_menu_options_json(&self) -> Vec<Value> {
        self.row_menu_option_rects()
            .into_iter()
            .map(|(label, x, y, w, h)| json!({"label": label, "x": x, "y": y, "width": w, "height": h}))
            .collect()
    }

    /// Execute one row menu option: Rename opens the inline edit seeded
    /// with the row's current title; Delete emits the delete intent (the
    /// row stays until the authoritative refetch repaints — a failed
    /// delete must not vanish it).
    fn execute_row_menu_option(&mut self, option: &str) {
        let Some(menu) = self.row_menu.take() else {
            return;
        };
        let id = menu.session_id;
        match option {
            "Rename" => {
                let draft = self
                    .sessions
                    .iter()
                    .find(|row| row.id == id)
                    .map(|row| row.title.clone())
                    .unwrap_or_default();
                self.rename = Some(RenameEdit {
                    session_id: id.clone(),
                    draft,
                });
                self.focus = true;
                self.caret_on = true;
                self.last_action = format!("row-menu-select:{id}:Rename");
            }
            "Delete" => {
                self.last_action = format!("row-menu-select:{id}:Delete");
            }
            _ => {
                self.last_action = "row-menu-close".to_string();
            }
        }
    }

    /// The rect of the row being renamed (the edit card's slot), from the
    /// compiled donors when present, else the control geometry.
    fn rename_row_rect(&self) -> Option<(f64, f64, f64, f64)> {
        let rename = self.rename.as_ref()?;
        let index = self
            .sessions
            .iter()
            .position(|row| row.id == rename.session_id)?;
        if let Some(donors) = &self.session_donors {
            let y = donors.first_title_y + index as f64 * donors.pitch;
            let width = (donors.dot_center.0 - 26.0).max(40.0);
            let title_x = match &donors.title {
                SceneNode::Text { x, .. } => *x,
                _ => 18.0,
            };
            return Some((title_x, y - 5.0, width, 28.0));
        }
        let control = self.rows_control()?;
        let pitch = match control.kind {
            Kind::Rows(pitch) => pitch,
            _ => 29.0,
        };
        Some((18.0, control.y + index as f64 * pitch - 5.0, 200.0, 28.0))
    }

    /// The portable core behind `apply_conversation` (String errors).
    fn apply_conversation_core(&mut self, conversation_json: &str) -> Result<u32, String> {
        let value: Value = serde_json::from_str(conversation_json)
            .map_err(|err| format!("invalid conversation envelope: {err}"))?;
        let data = value
            .get("data")
            .ok_or_else(|| "conversation envelope has no data object".to_string())?;
        let id = data
            .get("id")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|id| !id.is_empty())
            .ok_or_else(|| "conversation envelope has no session id".to_string())?
            .to_string();
        let messages = data
            .get("messages")
            .and_then(Value::as_array)
            .ok_or_else(|| "conversation envelope has no messages array".to_string())?;
        let thread: Vec<ThreadMessage> =
            messages.iter().filter_map(wire_message_to_thread).collect();
        let painted = thread.len() as u32;
        self.bind_session(id.clone());
        if let Some(status) = data.get("status").and_then(Value::as_str) {
            self.session_status = Some(status.to_string());
        }
        if let Some(title) = data.get("title").and_then(Value::as_str) {
            self.set_row_title(&id, title);
        }
        self.thread = thread;
        Ok(painted)
    }

    /// The portable core behind `apply_agent_list` (String errors).
    fn apply_agent_list_core(&mut self, v0_json: &str, now_ms: f64) -> Result<u32, String> {
        let parsed = parse_agent_rows(v0_json)?;
        let count = parsed.len() as u32;
        self.sessions = parsed
            .into_iter()
            .map(|agent| SessionRow {
                id: agent.id,
                title: agent
                    .title
                    .filter(|t| !t.trim().is_empty())
                    .unwrap_or_else(|| "New session".to_string()),
                status: agent.status,
                subtitle: agent
                    .updated_at
                    .as_deref()
                    .map(|at| relative_time_from_ms(at, now_ms))
                    .unwrap_or_default(),
            })
            .collect();
        // Round 7: a fresh list is the new truth — the last rename commit
        // is consumed, and an open menu for a session that vanished closes.
        self.rename_committed = None;
        if let Some(menu) = &self.row_menu {
            if !self.sessions.iter().any(|row| row.id == menu.session_id) {
                self.row_menu = None;
            }
        }
        Ok(count)
    }

    fn outcome(&self, executed: u32) -> TapOutcome {
        TapOutcome {
            executed,
            last_action: self.last_action.clone(),
        }
    }

    fn docked(&self) -> bool {
        !self.thread.is_empty()
    }

    fn dock_top(&self) -> f64 {
        self.spec.height - self.spec.dock_bottom_margin - self.spec.card.3
    }

    fn collapse_shift(&self) -> f64 {
        if self.collapsed {
            -self.spec.sidebar_width / 2.0
        } else {
            0.0
        }
    }

    fn dock_shift(&self) -> f64 {
        if self.docked() {
            self.dock_top() - self.spec.card.1
        } else {
            0.0
        }
    }

    fn control_active(&self, index: usize) -> bool {
        let control = &self.spec.controls[index];
        if self.search_screen && self.spec.name == "desktop" {
            // React's page: the composer card cluster is not on the /search
            // page (the welcome and the composer yield); the card's
            // controls stop answering taps while it is hidden. The
            // sidebar's own affordances stay live (React's sidebar
            // persists, its SearchChatsButton included).
            if control.in_card && matches!(control.kind, Kind::Input | Kind::Submit | Kind::Menu(_))
            {
                return false;
            }
        }
        !(self.collapsed && !control.main_column && self.spec.sidebar_width > 0.0)
    }

    fn contains(&self, control: &Control, x: f64, y: f64) -> bool {
        let (ex, ey, ew, eh) = self.effective_rect(control);
        x >= ex && x <= ex + ew && y >= ey && y <= ey + eh
    }

    fn effective_rect(&self, control: &Control) -> (f64, f64, f64, f64) {
        let (mut x, mut y) = (control.x, control.y);
        if control.in_card {
            x += self.collapse_shift();
            y += self.dock_shift();
        } else if control.main_column {
            x += self.collapse_shift();
        }
        (x, y, control.w, control.h)
    }

    fn menu_box(&self, menu_index: usize) -> (f64, f64, f64, f64) {
        let control = &self.spec.controls[menu_index];
        let (x, y, w, h) = self.effective_rect(control);
        let rows = match control.kind {
            Kind::Menu(options) => options.len() as f64,
            _ => 1.0,
        };
        (x, y + h + 4.0, w.max(180.0), rows * MENU_ROW_HEIGHT + 12.0)
    }

    fn menu_option_rects(&self, menu_index: usize) -> Vec<(String, f64, f64, f64, f64)> {
        let control = &self.spec.controls[menu_index];
        let (bx, by, bw, _) = self.menu_box(menu_index);
        match control.kind {
            Kind::Menu(options) => options
                .iter()
                .enumerate()
                .map(|(i, option)| {
                    (
                        option.to_string(),
                        bx,
                        by + 6.0 + i as f64 * MENU_ROW_HEIGHT,
                        bw,
                        MENU_ROW_HEIGHT,
                    )
                })
                .collect(),
            _ => Vec::new(),
        }
    }

    fn menu_option_at(&self, menu_index: usize, x: f64, y: f64) -> Option<String> {
        self.menu_option_rects(menu_index)
            .into_iter()
            .find(|(_, ox, oy, ow, oh)| x >= *ox && x <= ox + ow && y >= *oy && y <= oy + oh)
            .map(|(label, _, _, _, _)| label)
    }

    fn select_menu_option(&mut self, menu_index: usize, option: &str) {
        let id = self.spec.controls[menu_index].id;
        self.menu = None;
        self.set_selection(id.to_string(), Value::from(option));
        if id == "model" {
            self.chip_label = Some(option.to_string());
        }
        // Global-search parity: the shell's screen follows its destinations
        // — the home-pill's Home and the hamburger's New chat return to the
        // chat surface from the results page (React's navigation away).
        if (id == "home-pill" && option == "Home") || (id == "hamburger" && option == "New chat") {
            self.leave_search_screen();
        }
        self.ring = Some(menu_index);
        self.last_action = format!("menu-select:{id}:{option}");
    }

    fn set_selection(&mut self, key: String, value: Value) {
        self.selection.retain(|(k, _)| *k != key);
        self.selection.push((key, value));
    }

    fn dispatch(&mut self, index: usize, x: f64, y: f64) {
        let control = self.spec.controls[index];
        match control.kind {
            Kind::Input => {
                self.focus = true;
                self.caret_on = true;
                self.last_action = "focus".to_string();
            }
            Kind::Submit => {
                self.submit();
            }
            Kind::Menu(_) => {
                self.menu = Some(index);
                self.last_action = format!("menu-open:{}", control.id);
            }
            Kind::Search => {
                if self.search_open {
                    self.search_open = false;
                    self.search = None;
                    self.last_action = "search-close".to_string();
                } else {
                    self.search_open = true;
                    self.search = Some(String::new());
                    self.last_action = "search-open".to_string();
                }
            }
            Kind::Collapse => {
                self.collapsed = true;
                self.last_action = "sidebar-collapse".to_string();
            }
            Kind::Item => {
                self.set_selection(control.id.to_string(), Value::Bool(true));
                self.ring = Some(index);
                self.last_action = format!("select:{}", control.id);
                if control.id == "new-session" {
                    // Round 5 (core use): New Session unbinds the active
                    // session and clears the thread + status too.
                    self.begin_new_session();
                    self.text = String::new();
                    self.focus = true;
                }
                // Global-search parity: the sidebar's destinations are
                // exclusive (React navigates away from /search) — every
                // item tap leaves the results page.
                if self.search_screen {
                    self.leave_search_screen();
                }
            }
            Kind::Rows(pitch) => {
                let row = ((y - control.y) / pitch).floor() as i64;
                if y >= control.y && y <= control.y + control.h && row >= 0 {
                    self.set_selection("past-row".to_string(), Value::from(row));
                    self.row = Some(row);
                    self.last_action = format!("select-row:{row}");
                }
                let _ = x;
            }
        }
    }
}

// ── internal: overlays and geometry ─────────────────────────────────────────

impl AppInteractions {
    /// The ink advance of one display string at the placeholder's own
    /// style (14px Switzer), measured with the runtime's layout pass
    /// when fonts are registered, else the conservative estimate.
    fn measure_width(&mut self, text: &str) -> f64 {
        if self.have_font && !text.is_empty() {
            let probe = text_node(text, 0.0, 0.0, PLACEHOLDER_FONT, COLOR_TEXT, 0, None);
            if let Ok(Some(layout)) = layout_scene_node(&probe, (1.0, 1.0), &mut self.fonts) {
                if let Some((x0, _, x1, _)) = layout.ink_box() {
                    return (x1 - x0).max(0.0);
                }
            }
        }
        text.chars().count() as f64 * PLACEHOLDER_FONT * 0.55
    }

    /// Wrapped-line count for one display string, measured with the
    /// runtime's own layout pass when fonts are registered (so drawn text
    /// fits the emitted rects), else a conservative estimate.
    fn measure_lines(&mut self, text: &str, max_width: f64) -> usize {
        if self.have_font && !text.is_empty() {
            let probe = text_node(text, 0.0, 0.0, BUBBLE_FONT, COLOR_TEXT, 0, Some(max_width));
            if let Ok(Some(layout)) = layout_scene_node(&probe, (1.0, 1.0), &mut self.fonts) {
                return layout.runs().len().max(1);
            }
        }
        let est = text.chars().count() as f64 * BUBBLE_FONT * 0.55;
        ((est / max_width).ceil() as usize).max(1)
    }

    /// Bubble rects for the current thread: full card width (the edges
    /// match the painted composer card exactly), stacked from the thread
    /// top above the docked composer; when space runs out the most recent
    /// messages win (chat-like).
    fn thread_bubbles(&mut self) -> Vec<(f64, f64, f64, f64, &'static str, String)> {
        if self.thread.is_empty() {
            return Vec::new();
        }
        let column_x = self.spec.card.0 + self.collapse_shift();
        let column_w = self.spec.card.2;
        let thread_top = self.spec.header_bottom + 8.0;
        let bottom_limit = self.dock_top() - 12.0;
        let text_width = column_w - BUBBLE_PADDING_X;

        // The display strings first (the measure pass needs &mut self,
        // so the thread borrow must end before it). Round 5 (core use):
        // real transcripts render the message text itself — the demo-era
        // "You: / Nomic:" prefixes are gone.
        let displays: Vec<(String, &'static str)> = self
            .thread
            .iter()
            .map(|message| (message.text.clone(), message.role))
            .collect();
        let mut sized: Vec<(f64, String, &'static str)> = Vec::new();
        for (display, role) in displays {
            let lines = self.measure_lines(&display, text_width);
            sized.push((
                lines as f64 * BUBBLE_LINE_HEIGHT + BUBBLE_PADDING_Y,
                display,
                role,
            ));
        }

        let mut kept: Vec<(f64, String, &'static str)> = Vec::new();
        let mut used = 0.0;
        for entry in sized.iter().rev() {
            let needed = entry.0 + BUBBLE_GAP;
            if used + needed > bottom_limit - thread_top {
                break;
            }
            used += needed;
            kept.push((entry.0, entry.1.clone(), entry.2));
        }
        kept.reverse();

        let mut y = thread_top;
        kept.into_iter()
            .map(|(h, display, role)| {
                let rect = (column_x, y, column_w, h, role, display);
                y += h + BUBBLE_GAP;
                rect
            })
            .collect()
    }

    fn overlay_nodes(&mut self) -> Vec<SceneNode> {
        let mut nodes: Vec<SceneNode> = Vec::new();

        // The composer mask + typed text / placeholder. The results page's
        // main column yields the composer entirely (React's page has
        // neither the welcome nor the composer).
        if let Some(control) = self
            .spec
            .controls
            .iter()
            .find(|c| matches!(c.kind, Kind::Input))
        {
            if (self.focus || !self.text.is_empty())
                && !(self.search_screen && self.spec.name == "desktop")
            {
                let (x, y, w, h) = self.effective_rect(control);
                nodes.push(rounded(
                    x,
                    y,
                    w,
                    h,
                    6.0,
                    COLOR_WHITE,
                    Rgba::TRANSPARENT,
                    0.0,
                    Z_OVERLAY,
                ));
                // The text node matches the painted placeholder's own
                // style and position (plus the dock/collapse shifts), so
                // the focused/after-send render pixel-matches at rest.
                let (content, color) = if self.text.is_empty() {
                    (PLACEHOLDER.to_string(), PLACEHOLDER_COLOR)
                } else {
                    (self.text.clone(), PLACEHOLDER_TYPED_COLOR)
                };
                let (px, py) = self.spec.placeholder;
                nodes.push(placeholder_styled_text(
                    &content,
                    px + self.collapse_shift(),
                    py + self.dock_shift(),
                    color,
                    Z_OVERLAY + 1,
                ));
                // The caret: a thin dark bar at the insertion point,
                // visible only while FOCUSED, in the blink's on phase.
                if self.focus && self.caret_on {
                    let typed = self.text.clone();
                    let advance = if typed.is_empty() {
                        0.0
                    } else {
                        self.measure_width(&typed)
                    };
                    nodes.push(SceneNode::Rect {
                        x: px + advance + self.collapse_shift(),
                        y: py + 3.0 + self.dock_shift(),
                        width: 2.0,
                        height: 14.0,
                        color_rgba: PLACEHOLDER_TYPED_COLOR,
                        z_index: Z_OVERLAY + 15,
                    });
                }
            }
        }

        // The open menu.
        if let Some(menu_index) = self.menu {
            let (bx, by, bw, bh) = self.menu_box(menu_index);
            nodes.push(SceneNode::Shadow {
                x: bx,
                y: by,
                width: bw,
                height: bh,
                radius: 10.0,
                color_rgba: COLOR_SHADOW,
                offset_x: 0.0,
                offset_y: 6.0,
                blur_radius: 24.0,
                spread: 0.0,
                z_index: Z_OVERLAY + 2,
            });
            nodes.push(rounded(
                bx,
                by,
                bw,
                bh,
                10.0,
                COLOR_WHITE,
                Rgba::TRANSPARENT,
                0.0,
                Z_OVERLAY + 3,
            ));
            for (label, ox, oy, ow, _) in self.menu_option_rects(menu_index) {
                nodes.push(text_node(
                    &label,
                    ox + 16.0,
                    oy + 7.0,
                    BUBBLE_FONT,
                    COLOR_TEXT,
                    Z_OVERLAY + 4,
                    Some(ow - 32.0),
                ));
            }
        }

        // The model chip label — the mask stops before the painted chevron.
        if let Some(label) = self.chip_label.clone() {
            let (mut cx, mut cy, cw, ch) = self.spec.chip_rect;
            if self
                .spec
                .controls
                .iter()
                .any(|c| c.id == "model" && c.in_card)
            {
                cx += self.collapse_shift();
                cy += self.dock_shift();
            }
            nodes.push(rounded(
                cx,
                cy,
                cw,
                ch,
                ch / 2.0,
                COLOR_WHITE,
                Rgba::TRANSPARENT,
                0.0,
                Z_OVERLAY + 5,
            ));
            let font = if cw < 60.0 { 11.0 } else { 13.0 };
            nodes.push(centered_text(
                &label,
                cx,
                cy,
                cw,
                ch,
                font,
                COLOR_TEXT,
                Z_OVERLAY + 6,
            ));
        }

        // The search box.
        if self.search_open {
            if let Some(control) = self
                .spec
                .controls
                .iter()
                .find(|c| matches!(c.kind, Kind::Search))
            {
                let (x, y, _, h) = self.effective_rect(control);
                let (bx, by, bw, bh) = (x, y + h + 6.0, 224.0, 40.0);
                nodes.push(rounded(
                    bx,
                    by,
                    bw,
                    bh,
                    10.0,
                    COLOR_WHITE,
                    Rgba::TRANSPARENT,
                    0.0,
                    Z_OVERLAY + 7,
                ));
                let (content, color) = match self.search.as_deref() {
                    Some(s) if !s.is_empty() => (s.to_string(), COLOR_TEXT),
                    _ => (SEARCH_PLACEHOLDER.to_string(), COLOR_MUTED),
                };
                nodes.push(text_node(
                    &content,
                    bx + 12.0,
                    by + 10.0,
                    16.0,
                    color,
                    Z_OVERLAY + 8,
                    Some(bw - 24.0),
                ));
            }
        }

        // The collapsed-state expand affordance (the sidebar itself is
        // genuinely re-laid out by compose; this is the way back).
        if self.collapsed {
            let (ex, ey, ew, eh) = self.spec.expand_rect;
            nodes.push(rounded(
                ex,
                ey,
                ew,
                eh,
                8.0,
                COLOR_WHITE,
                COLOR_BORDER,
                1.0,
                Z_OVERLAY + 9,
            ));
            nodes.push(centered_text(
                "<",
                ex,
                ey,
                ew,
                eh,
                13.0,
                COLOR_TEXT,
                Z_OVERLAY + 10,
            ));
        }

        // The item ring highlight (a sensible visible state: the Figma
        // defines no destination for sidebar item taps).
        if let Some(ring_index) = self.ring {
            let control = &self.spec.controls[ring_index];
            if !matches!(control.kind, Kind::Rows(_)) {
                let (x, y, w, h) = self.effective_rect(control);
                nodes.push(rounded(
                    x - 2.0,
                    y - 2.0,
                    w + 4.0,
                    h + 4.0,
                    8.0,
                    Rgba::TRANSPARENT,
                    COLOR_RING,
                    2.0,
                    Z_OVERLAY + 11,
                ));
            }
        }

        // The past-row highlight (persistent).
        if let Some(row) = self.row {
            if let Some(control) = self
                .spec
                .controls
                .iter()
                .find(|c| matches!(c.kind, Kind::Rows(_)))
            {
                let pitch = match control.kind {
                    Kind::Rows(p) => p,
                    _ => 29.0,
                };
                let (x, y, w, _) = self.effective_rect(control);
                nodes.push(rounded(
                    x + 12.0,
                    y + row as f64 * pitch,
                    w - 24.0,
                    pitch,
                    6.0,
                    COLOR_ROW_FILL,
                    Rgba::TRANSPARENT,
                    0.0,
                    Z_OVERLAY + 12,
                ));
            }
        }

        // The thread bubbles — full card width, stacked above the docked
        // composer, measured so the drawn text fits.
        for (x, y, w, h, role, display) in self.thread_bubbles() {
            let fill = if role == "user" {
                COLOR_BUBBLE_USER
            } else {
                COLOR_BUBBLE_ASSISTANT
            };
            nodes.push(rounded(
                x,
                y,
                w,
                h,
                10.0,
                fill,
                COLOR_BORDER,
                1.0,
                Z_OVERLAY + 13,
            ));
            nodes.push(text_node(
                &display,
                x + 12.0,
                y + 7.0,
                BUBBLE_FONT,
                COLOR_TEXT,
                Z_OVERLAY + 14,
                Some(w - BUBBLE_PADDING_X),
            ));
        }

        // Phase 1 (PLT-4026): the woven welcome — the docs-session name
        // inside the COMPILED welcome copy, rendered through the compiled
        // donor node itself (same position, size, weight, ink; only the
        // text changed).
        if let (Some(name), Some(donor)) = (self.greeting.clone(), self.greeting_donor.clone()) {
            if !name.is_empty() {
                if let SceneNode::Text { .. } = donor {
                    nodes.push(clone_text_node(
                        &donor,
                        woven_greeting(&name),
                        None,
                        None,
                        None,
                        Z_OVERLAY + 40,
                    ));
                }
            }
        }

        // Phase 1 (PLT-4026): the real Past-sessions rows — v0 list_agents
        // data rendered through the compiled DESKTOP sidebar row donors:
        // donor-cloned titles at the compiled positions (first painted row
        // y, compiled pitch), the compiled "1m"-style timestamps
        // right-aligned to the compiled edge, and status dots at the
        // compiled dot positions. Capacity caps at the painted region's
        // rows — the compile is the layout.
        if let (Some(donors), false) = (self.session_donors.clone(), self.sessions.is_empty()) {
            let rows_to_paint: Vec<(usize, SessionRow)> = self
                .sessions
                .clone()
                .into_iter()
                .enumerate()
                .take(donors.capacity)
                .collect();
            let stamp_donor_text = match &donors.stamp {
                SceneNode::Text { text, .. } => text.clone(),
                _ => String::new(),
            };
            let stamp_donor_x = match &donors.stamp {
                SceneNode::Text { x, .. } => *x,
                _ => 18.0,
            };
            let stamp_right_x = stamp_donor_x + self.measure_width(&stamp_donor_text).max(1.0);
            for (index, row) in rows_to_paint {
                let row_y = donors.first_title_y + index as f64 * donors.pitch;
                // Title: the donor's own style, real text, clamped before
                // the dot column.
                let max_title_width = Some((donors.dot_center.0 - 26.0).max(40.0));
                nodes.push(clone_text_node(
                    &donors.title,
                    row.title.clone(),
                    None,
                    Some(row_y),
                    max_title_width,
                    Z_OVERLAY + 41,
                ));
                // Round 4 — the Figma either/or: a row paints EITHER a
                // status dot OR a relative-time stamp, never both. LIVE
                // statuses (waiting/running/awaiting_tool) paint the dot —
                // what the session is doing now is the information; terminal
                // statuses paint the compiled "1m"-style stamp right-aligned
                // to the compiled edge — when it finished is the information.
                let live = matches!(row.status.as_str(), "waiting" | "running" | "awaiting_tool");
                if live {
                    nodes.push(SceneNode::Circle {
                        cx: donors.dot_center.0,
                        cy: row_y + donors.dot_center.1,
                        radius: donors.dot_radius,
                        fill_rgba: status_dot_color(&row.status),
                        stroke_rgba: Rgba::TRANSPARENT,
                        stroke_width: 0.0,
                        stroke_align: StrokeAlign::Inside,
                        z_index: Z_OVERLAY + 43,
                    });
                } else if !row.subtitle.is_empty() {
                    // Timestamp: the donor's own style, the compiled copy
                    // ("1m"-style), right-aligned to the compiled edge.
                    let stamp_width = self.measure_width(&row.subtitle).max(1.0);
                    nodes.push(clone_text_node(
                        &donors.stamp,
                        row.subtitle.clone(),
                        Some((stamp_right_x - stamp_width).max(18.0)),
                        Some(row_y),
                        None,
                        Z_OVERLAY + 42,
                    ));
                }
            }
        }

        // Phase 1 (PLT-4026): the woven profile name — the docs-session
        // display name in the compiled profile strip's own node (plain
        // name, not the woven welcome copy; desktop only — the mobile
        // compile has no profile strip).
        if let (Some(name), Some(donor)) = (self.greeting.clone(), self.profile_donor.clone()) {
            if !name.is_empty() && matches!(donor, SceneNode::Text { .. }) {
                nodes.push(clone_text_node(
                    &donor,
                    name,
                    None,
                    None,
                    None,
                    Z_OVERLAY + 44,
                ));
            }
        }

        // Round 7 (PLT-4026): the minimal row menu — the same card idiom
        // as the app's other menus (shadow + white rounded card + option
        // rows), small, anchored at the long-press point. It paints above
        // the row band so the either/or right-edge contract is untouched.
        if self.row_menu.is_some() {
            let (bx, by, bw, bh) = self.row_menu_box();
            nodes.push(SceneNode::Shadow {
                x: bx,
                y: by,
                width: bw,
                height: bh,
                radius: 10.0,
                color_rgba: COLOR_SHADOW,
                offset_x: 0.0,
                offset_y: 6.0,
                blur_radius: 24.0,
                spread: 0.0,
                z_index: Z_OVERLAY + 45,
            });
            nodes.push(rounded(
                bx,
                by,
                bw,
                bh,
                10.0,
                COLOR_WHITE,
                Rgba::TRANSPARENT,
                0.0,
                Z_OVERLAY + 46,
            ));
            for (label, ox, oy, ow, _) in self.row_menu_option_rects() {
                nodes.push(text_node(
                    &label,
                    ox + 16.0,
                    oy + 7.0,
                    BUBBLE_FONT,
                    COLOR_TEXT,
                    Z_OVERLAY + 47,
                    Some(ow - 32.0),
                ));
            }
        }

        // Round 7: the inline rename — an edit card over the row's title
        // slot, the draft in the row title donor's own style, a caret at
        // the draft's end while focused (the hidden native input types).
        if let Some(rename) = self.rename.clone() {
            if let Some((ex, ey, ew, eh)) = self.rename_row_rect() {
                nodes.push(rounded(
                    ex,
                    ey,
                    ew,
                    eh,
                    6.0,
                    COLOR_WHITE,
                    COLOR_BORDER,
                    1.0,
                    Z_OVERLAY + 48,
                ));
                if let Some(donors) = self.session_donors.clone() {
                    nodes.push(clone_text_node(
                        &donors.title,
                        rename.draft.clone(),
                        Some(ex),
                        Some(ey + 5.0),
                        Some(ew - 12.0),
                        Z_OVERLAY + 49,
                    ));
                } else {
                    nodes.push(text_node(
                        &rename.draft,
                        ex + 8.0,
                        ey + 6.0,
                        BUBBLE_FONT,
                        COLOR_TEXT,
                        Z_OVERLAY + 49,
                        Some(ew - 16.0),
                    ));
                }
                if self.focus && self.caret_on {
                    let advance = if rename.draft.is_empty() {
                        0.0
                    } else {
                        self.measure_width(&rename.draft)
                    };
                    let caret_x = (ex + 8.0 + advance).min(ex + ew - 6.0);
                    nodes.push(SceneNode::Rect {
                        x: caret_x,
                        y: ey + 6.0,
                        width: 2.0,
                        height: eh - 12.0,
                        color_rgba: COLOR_TEXT,
                        z_index: Z_OVERLAY + 50,
                    });
                }
            }
        }

        // Global-search parity: the /search results page's main-column
        // chrome, its own z-band above the overlays.
        if self.search_screen && self.spec.name == "desktop" {
            nodes.extend(self.search_overlay_nodes());
        }

        nodes
    }

    fn menu_options_json(&self) -> Vec<Value> {
        match self.menu {
            Some(menu_index) => self
                .menu_option_rects(menu_index)
                .into_iter()
                .map(|(label, x, y, w, h)| json!({"label": label, "x": x, "y": y, "width": w, "height": h}))
                .collect(),
            None => Vec::new(),
        }
    }

    fn geometry_json(&self, bubbles: &[(f64, f64, f64, f64, &'static str, String)]) -> Value {
        let mut controls = Map::new();
        for control in self.spec.controls {
            let (x, y, w, h) = self.effective_rect(control);
            controls.insert(
                control.id.to_string(),
                json!({"x": x, "y": y, "width": w, "height": h}),
            );
        }
        let card = self.spec.card;
        let bubble_rects: Vec<Value> = bubbles
            .iter()
            .map(|(x, y, w, h, _, _)| json!({"x": x, "y": y, "width": w, "height": h}))
            .collect();
        let send_bottom = self
            .spec
            .controls
            .iter()
            .find(|c| matches!(c.kind, Kind::Submit))
            .map(|c| {
                let (_, y, _, h) = self.effective_rect(c);
                y + h
            })
            .unwrap_or(0.0);
        let (mut chip_x, mut chip_y, chip_w, chip_h) = self.spec.chip_rect;
        if self.chip_label.is_some() {
            chip_x += self.collapse_shift();
            chip_y += self.dock_shift();
        }
        let (ex, ey, ew, eh) = self.spec.expand_rect;
        json!({
            "frame": {"width": self.spec.width, "height": self.spec.height},
            "docked": self.docked(),
            "dockTop": if self.docked() { Value::from(self.dock_top()) } else { Value::Null },
            "composerCard": {"x": card.0, "y": card.1, "width": card.2, "height": card.3},
            "actionRowBottom": send_bottom,
            "sidebarRight": self.spec.sidebar_width,
            "collapseShift": self.collapse_shift(),
            "thread": {
                "x": card.0 + self.collapse_shift(),
                "width": card.2,
                "top": self.spec.header_bottom + 8.0,
            },
            "threadTop": self.spec.header_bottom + 8.0,
            "bubbles": bubble_rects,
            "chip": if self.chip_label.is_some() {
                json!({"x": chip_x, "y": chip_y, "width": chip_w, "height": chip_h})
            } else {
                Value::Null
            },
            "expand": {"x": ex, "y": ey, "width": ew, "height": eh},
            "controls": controls,
        })
    }
}

// ── node classification and surgery ────────────────────────────────────────

fn node_bbox(node: &SceneNode) -> Option<(f64, f64, f64, f64)> {
    match node {
        SceneNode::Clear { .. } => None,
        // Text carries no width; the card-cluster test classifies by
        // position, so a zero width stands in.
        SceneNode::Text { x, y, .. } => Some((*x, *y, 0.0, 0.0)),
        SceneNode::ShaderRect {
            x,
            y,
            width,
            height,
            ..
        }
        | SceneNode::Rect {
            x,
            y,
            width,
            height,
            ..
        }
        | SceneNode::RoundedRect {
            x,
            y,
            width,
            height,
            ..
        }
        | SceneNode::Shadow {
            x,
            y,
            width,
            height,
            ..
        }
        | SceneNode::Image {
            x,
            y,
            width,
            height,
            ..
        } => Some((*x, *y, *width, *height)),
        SceneNode::Circle { cx, cy, radius, .. } => {
            Some((*cx - *radius, *cy - *radius, *radius * 2.0, *radius * 2.0))
        }
    }
}

fn shift_node(node: &mut SceneNode, dx: f64, dy: f64) {
    match node {
        SceneNode::Clear { .. } => {}
        SceneNode::ShaderRect { x, y, .. }
        | SceneNode::Rect { x, y, .. }
        | SceneNode::RoundedRect { x, y, .. }
        | SceneNode::Shadow { x, y, .. }
        | SceneNode::Image { x, y, .. }
        | SceneNode::Text { x, y, .. } => {
            *x += dx;
            *y += dy;
        }
        SceneNode::Circle { cx, cy, .. } => {
            *cx += dx;
            *cy += dy;
        }
    }
}

fn set_node_x_width(node: &mut SceneNode, x: f64, width: f64) {
    match node {
        SceneNode::ShaderRect {
            x: nx, width: nw, ..
        }
        | SceneNode::Rect {
            x: nx, width: nw, ..
        }
        | SceneNode::RoundedRect {
            x: nx, width: nw, ..
        }
        | SceneNode::Shadow {
            x: nx, width: nw, ..
        } => {
            *nx = x;
            *nw = width;
        }
        _ => {}
    }
}

impl AppInteractions {
    fn is_welcome(node: &SceneNode) -> bool {
        match node {
            SceneNode::Text { text, .. } => text.starts_with(WELCOME_PREFIX),
            _ => false,
        }
    }

    /// A text node whose (x, y) lies inside `rect` padded by `pad` — the
    /// painted labels the overlays replace.
    fn is_text_inside(node: &SceneNode, (rx, ry, rw, rh): (f64, f64, f64, f64), pad: f64) -> bool {
        match node {
            SceneNode::Text { x, y, .. } => {
                *x >= rx - pad && *x <= rx + rw + pad && *y >= ry - pad && *y <= ry + rh + pad
            }
            _ => false,
        }
    }

    fn is_sidebar_node(node: &SceneNode, sidebar_width: f64) -> bool {
        if sidebar_width <= 0.0 {
            return false;
        }
        match node_bbox(node) {
            // Text nodes carry no width: classify by their left edge.
            Some((x, _, w, _)) => {
                if w == 0.0 {
                    x <= sidebar_width
                } else {
                    x + w <= sidebar_width + 2.0
                }
            }
            None => false,
        }
    }
}

// ── node constructors ─────────────────────────────────────────────────────

// The node constructors mirror the scene fields one-to-one; packing them
// into a builder struct adds nothing over the field list.
#[allow(clippy::too_many_arguments)]
fn rounded(
    x: f64,
    y: f64,
    w: f64,
    h: f64,
    radius: f64,
    fill: Rgba,
    stroke: Rgba,
    stroke_width: f64,
    z: i64,
) -> SceneNode {
    SceneNode::RoundedRect {
        x,
        y,
        width: w,
        height: h,
        radius,
        color_rgba: fill,
        z_index: z,
        stroke_rgba: stroke,
        stroke_width,
        stroke_align: StrokeAlign::Inside,
    }
}

fn text_node(
    content: &str,
    x: f64,
    y: f64,
    size: f64,
    color: Rgba,
    z: i64,
    max_width: Option<f64>,
) -> SceneNode {
    SceneNode::Text {
        text: content.to_string(),
        x,
        y,
        font_family: FONT_FAMILY.to_string(),
        font_size_px: size,
        color_rgba: color,
        z_index: z,
        max_width_px: max_width,
        rotation_deg: 0.0,
        cache_key: None,
        line_height_px: Some(size * 1.45),
        letter_spacing_px: 0.0,
        font_weight: 400,
        align_horizontal: AlignHorizontal::Left,
        align_vertical: AlignVertical::Top,
        box_width_px: None,
        box_height_px: None,
    }
}

/// A composer-field text node in the painted placeholder's own style
/// (14px Switzer, 20px line height, vertically centered in the 135x20
/// box) — the focused/typed overlay renders exactly like the paint.
fn placeholder_styled_text(content: &str, x: f64, y: f64, color: Rgba, z: i64) -> SceneNode {
    SceneNode::Text {
        text: content.to_string(),
        x,
        y,
        font_family: FONT_FAMILY.to_string(),
        font_size_px: PLACEHOLDER_FONT,
        color_rgba: color,
        z_index: z,
        max_width_px: None,
        rotation_deg: 0.0,
        cache_key: None,
        line_height_px: Some(PLACEHOLDER_LINE_HEIGHT),
        letter_spacing_px: 0.0,
        font_weight: 400,
        align_horizontal: AlignHorizontal::Left,
        align_vertical: AlignVertical::Center,
        box_width_px: Some(PLACEHOLDER_BOX.0),
        box_height_px: Some(PLACEHOLDER_BOX.1),
    }
}

#[allow(clippy::too_many_arguments)]
fn centered_text(
    content: &str,
    x: f64,
    y: f64,
    w: f64,
    h: f64,
    size: f64,
    color: Rgba,
    z: i64,
) -> SceneNode {
    SceneNode::Text {
        text: content.to_string(),
        x,
        y,
        font_family: FONT_FAMILY.to_string(),
        font_size_px: size,
        color_rgba: color,
        z_index: z,
        max_width_px: None,
        rotation_deg: 0.0,
        cache_key: None,
        line_height_px: None,
        letter_spacing_px: 0.0,
        font_weight: 400,
        align_horizontal: AlignHorizontal::Center,
        align_vertical: AlignVertical::Center,
        box_width_px: Some(w),
        box_height_px: Some(h),
    }
}

// ── Phase 1 (PLT-4026): the data-layer helpers ──────────────────────────────

/// One adopted v0 `list_agents` row, pre-subtitle.
struct ParsedAgent {
    id: String,
    title: Option<String>,
    status: String,
    updated_at: Option<String>,
}

/// Parse the v0 `list_agents` cursor envelope
/// (`{data: [{id, status, title, updatedAt}], nextCursor}`). Rows without an
/// id are skipped; `data` must be an array or the envelope is rejected
/// wholesale (adopting nothing).
fn parse_agent_rows(v0_json: &str) -> Result<Vec<ParsedAgent>, String> {
    let value: Value =
        serde_json::from_str(v0_json).map_err(|err| format!("invalid v0 envelope: {err}"))?;
    let rows = value
        .get("data")
        .and_then(Value::as_array)
        .ok_or_else(|| "list_agents envelope has no data array".to_string())?;
    let mut agents: Vec<ParsedAgent> = Vec::with_capacity(rows.len());
    for row in rows {
        let Some(id) = row.get("id").and_then(Value::as_str).map(str::trim) else {
            continue;
        };
        if id.is_empty() {
            continue;
        }
        agents.push(ParsedAgent {
            id: id.to_string(),
            title: row.get("title").and_then(Value::as_str).map(str::to_string),
            status: row
                .get("status")
                .and_then(Value::as_str)
                .unwrap_or("finished")
                .to_string(),
            updated_at: row
                .get("updatedAt")
                .and_then(Value::as_str)
                .map(str::to_string),
        });
    }
    Ok(agents)
}

/// The session status dot palette (the sidebar's status-dot language):
/// waiting amber, running blue, awaiting_tool purple, finished green,
/// stopped slate, failed red; unknown statuses read as slate.
fn status_dot_color(status: &str) -> Rgba {
    match status {
        "waiting" => Rgba(245, 158, 11, 255),
        "running" => Rgba(59, 130, 246, 255),
        "awaiting_tool" => Rgba(167, 139, 250, 255),
        "finished" => Rgba(34, 197, 94, 255),
        "failed" => Rgba(239, 68, 68, 255),
        _ => Rgba(148, 163, 184, 255),
    }
}

/// Clone a compiled text donor with new content — the compiled styling
/// (position, size, weight, ink, tracking, boxes) rides through unchanged;
/// only the text (and any explicit x/y/max-width overrides) change. This
/// is how real data renders "in the Figma frames": the donor IS the frame.
fn clone_text_node(
    donor: &SceneNode,
    text: String,
    x_override: Option<f64>,
    y_override: Option<f64>,
    max_width: Option<f64>,
    z: i64,
) -> SceneNode {
    match donor {
        SceneNode::Text {
            x,
            y,
            font_family,
            font_size_px,
            color_rgba,
            max_width_px,
            rotation_deg,
            line_height_px,
            letter_spacing_px,
            font_weight,
            align_horizontal,
            align_vertical,
            ..
        } => SceneNode::Text {
            text,
            x: x_override.unwrap_or(*x),
            y: y_override.unwrap_or(*y),
            font_family: font_family.clone(),
            font_size_px: *font_size_px,
            color_rgba: *color_rgba,
            z_index: z,
            max_width_px: max_width.or(*max_width_px),
            rotation_deg: *rotation_deg,
            cache_key: None,
            line_height_px: *line_height_px,
            letter_spacing_px: *letter_spacing_px,
            font_weight: *font_weight,
            align_horizontal: *align_horizontal,
            align_vertical: *align_vertical,
            // The donor's boxes are fit to the DONOR's text ("1m" -> a
            // 19px clip); new text must never inherit that clip (round 3:
            // the stamps painted as just "h" without this).
            box_width_px: None,
            box_height_px: None,
        },
        // Fail closed: a non-text donor never fabricates a node.
        other => other.clone(),
    }
}

/// Whether two scene nodes are the same painted node (byte-level equality —
/// the mask identifies donors by identity, not geometry).
fn same_node(a: &SceneNode, b: &SceneNode) -> bool {
    a == b
}

/// The profile strip's top edge: the wide rect/shadow band near the frame
/// bottom (the compiled sidebar's profile row). None when the compile has
/// no profile strip — the mobile frame, for instance.
fn profile_strip_top(nodes: &[SceneNode], sidebar_width: f64, frame_height: f64) -> Option<f64> {
    nodes
        .iter()
        .filter_map(|node| match node {
            SceneNode::Rect { x, y, width, .. }
            | SceneNode::RoundedRect { x, y, width, .. }
            | SceneNode::Shadow { x, y, width, .. }
                if *x <= 1.0 && *width >= sidebar_width * 0.9 && *y >= frame_height - 100.0 =>
            {
                Some(*y)
            }
            _ => None,
        })
        .fold(None::<f64>, |acc, y| match acc {
            Some(min) if min <= y => Some(min),
            _ => Some(y),
        })
}

/// The compiled profile NAME donor: the text node inside the profile
/// strip (the wide bottom band), within the sidebar column. None when
/// the compile has no profile strip.
fn capture_profile_donor(
    nodes: &[SceneNode],
    sidebar_width: f64,
    frame_height: f64,
) -> Option<SceneNode> {
    let profile_top = profile_strip_top(nodes, sidebar_width, frame_height)?;
    nodes
        .iter()
        .find(|node| match node {
            SceneNode::Text { x, y, .. } => {
                *x < sidebar_width && *y >= profile_top && *y < frame_height
            }
            _ => false,
        })
        .cloned()
}

/// Capture the compiled Past-sessions row donors from a base frame's
/// sidebar: anchored on the compiled "Past sessions" label, the painted
/// row titles (x at the label's column), the right-aligned timestamps
/// (muted ink, right of the titles), and the small status-dot images.
/// The rows stop where the PROFILE STRIP begins (round 3: the unbounded
/// sweep masked the profile avatar, chevron, and bell as row dots). Fail
/// closed: a frame without the compiled label or rows yields None.
fn capture_session_donors(
    nodes: &[SceneNode],
    sidebar_width: f64,
    frame_height: f64,
) -> Option<SessionRowDonors> {
    let label_y = nodes.iter().find_map(|node| match node {
        SceneNode::Text { text, y, .. } if text == PAST_SESSIONS_LABEL => Some(*y),
        _ => None,
    })?;
    if sidebar_width <= 0.0 {
        return None;
    }
    let profile_top = profile_strip_top(nodes, sidebar_width, frame_height);
    let in_rows = |node: &SceneNode| -> bool {
        node_bbox(node)
            .map(|(x, y, _w, _h)| {
                x < sidebar_width
                    && y > label_y + 8.0
                    && profile_top.map(|top| y < top - 8.0).unwrap_or(true)
            })
            .unwrap_or(false)
    };
    let mut titles: Vec<&SceneNode> = Vec::new();
    let mut stamps: Vec<&SceneNode> = Vec::new();
    let mut dots: Vec<&SceneNode> = Vec::new();
    for node in nodes.iter() {
        if !in_rows(node) {
            continue;
        }
        match node {
            SceneNode::Text { x, color_rgba, .. } => {
                // Row titles sit at the label's column; timestamps sit
                // right of them in the compiled muted ink.
                let muted = color_rgba.0 == 46 && color_rgba.1 == 52 && color_rgba.2 == 48;
                if *x <= 30.0 {
                    titles.push(node);
                } else if muted && *x >= 150.0 {
                    stamps.push(node);
                }
            }
            SceneNode::Image {
                width,
                height,
                // Status dots are the small images of the row cluster (the
                // pinned icons and the avatar sit outside it).
                ..
            } if *width <= 20.0 && *height <= 20.0 => {
                dots.push(node);
            }
            _ => {}
        }
    }
    let first_title = titles.first().map(|node| (*node).clone())?;
    let stamp = stamps.first().map(|node| (*node).clone())?;
    let first_title_y = match &first_title {
        SceneNode::Text { y, .. } => *y,
        _ => return None,
    };
    let pitch = titles
        .get(1)
        .and_then(|node| match node {
            SceneNode::Text { y, .. } => Some(*y - first_title_y),
            _ => None,
        })
        .map(|delta| delta.max(8.0))
        .unwrap_or(29.0);
    let last_title_y = titles.last().and_then(|node| match node {
        SceneNode::Text { y, .. } => Some(*y),
        _ => None,
    })?;
    let capacity = (((last_title_y - first_title_y) / pitch) as usize + 1).max(1);
    // The compiled dot position: center of the first small dot image, as a
    // (cx, y-offset-from-row-title) pair.
    let dot_center = dots.first().and_then(|dot| match dot {
        SceneNode::Image {
            x,
            y,
            width,
            height,
            ..
        } => Some((x + width / 2.0, y + height / 2.0 - first_title_y)),
        _ => None,
    })?;
    let dot_radius = dots
        .first()
        .and_then(|dot| match dot {
            SceneNode::Image { width, height, .. } => Some(width.min(*height) / 2.0),
            _ => None,
        })
        .unwrap_or(3.33);
    let masked = titles
        .into_iter()
        .chain(stamps)
        .chain(dots)
        .cloned()
        .collect();
    Some(SessionRowDonors {
        title: first_title,
        stamp,
        masked,
        first_title_y,
        pitch,
        capacity,
        dot_center,
        dot_radius,
    })
}

/// Days since the Unix epoch for a civil date (Howard Hinnant's
/// `days_from_civil`) — no chrono dependency, no panics.
fn days_from_civil(year: i64, month: i64, day: i64) -> i64 {
    let year = if month <= 2 { year - 1 } else { year };
    let era = year.div_euclid(400);
    let year_of_era = year - era * 400;
    let month_index = if month > 2 { month - 3 } else { month + 9 };
    let day_of_year = (153 * month_index + 2) / 5 + day - 1;
    let day_of_era = year_of_era * 365 + year_of_era / 4 - year_of_era / 100 + day_of_year;
    era * 146_097 + day_of_era - 719_468
}

/// Parse a UTC ISO-8601 timestamp ("2026-12-14T03:18:53.585Z") to epoch
/// milliseconds. Anything unparseable yields None (callers render no
/// subtitle rather than a wrong one); offsets other than `Z` are treated
/// as UTC — the v0 API always emits UTC `Z` timestamps.
fn iso8601_to_epoch_ms(text: &str) -> Option<f64> {
    let text = text.trim();
    if text.len() < 19 {
        return None;
    }
    let year: i64 = text.get(0..4)?.parse().ok()?;
    let month: i64 = text.get(5..7)?.parse().ok()?;
    let day: i64 = text.get(8..10)?.parse().ok()?;
    let hour: i64 = text.get(11..13)?.parse().ok()?;
    let minute: i64 = text.get(14..16)?.parse().ok()?;
    let second: i64 = text.get(17..19)?.parse().ok()?;
    let mut milliseconds: i64 = 0;
    if text.get(19..20) == Some(".") {
        let fraction: String = text[20..]
            .chars()
            .take_while(char::is_ascii_digit)
            .collect();
        let padded = format!("{fraction:0<3}");
        milliseconds = padded.get(0..3)?.parse().ok()?;
    }
    let seconds = days_from_civil(year, month, day) * 86_400 + hour * 3_600 + minute * 60 + second;
    Some((seconds * 1_000 + milliseconds) as f64)
}

/// The compiled timestamp copy ("1m", "10m", "1h", "3d", "1w", "1mo",
/// "1y" — the Past sessions column's own vocabulary; no "ago"). Ages
/// under a minute clamp to the compiled granularity's floor.
fn relative_time_from_ms(updated_at: &str, now_ms: f64) -> String {
    let Some(then_ms) = iso8601_to_epoch_ms(updated_at) else {
        return String::new();
    };
    let age_seconds = ((now_ms - then_ms) / 1_000.0).max(0.0) as i64;
    if age_seconds < 60 {
        "1m".to_string()
    } else if age_seconds < 3_600 {
        format!("{}m", age_seconds / 60)
    } else if age_seconds < 86_400 {
        format!("{}h", age_seconds / 3_600)
    } else if age_seconds < 7 * 86_400 {
        format!("{}d", age_seconds / 86_400)
    } else if age_seconds < 30 * 86_400 {
        format!("{}w", age_seconds / (7 * 86_400))
    } else if age_seconds < 365 * 86_400 {
        format!("{}mo", age_seconds / (30 * 86_400))
    } else {
        format!("{}y", age_seconds / (365 * 86_400))
    }
}

// ── Round 5 (core use): the wire message reader ──────────────────────────────

/// Read one wire message (v0 `get_conversation` shape: flat
/// `{id, type, text}`; watch `session.message` shape: registry payload
/// `{id, data: {type, response | text | delta}}`) into a thread row.
/// User rows paint as "user"; assistant, agent.response, and narration
/// paint as "assistant" (the v0 conversation contract returns narration
/// as assistant text when nothing else was written); thinking, tool,
/// compaction, and unknown kinds are skipped — no invented rendering.
fn wire_message_to_thread(message: &Value) -> Option<ThreadMessage> {
    let kind = message.get("type").and_then(Value::as_str).or_else(|| {
        message
            .get("data")
            .and_then(|data| data.get("type"))
            .and_then(Value::as_str)
    })?;
    let role: &str = match kind {
        "user" => "user",
        "assistant" | "agent.response" | "narration" => "assistant",
        _ => return None,
    };
    let text = message
        .get("text")
        .or_else(|| message.get("response"))
        .or_else(|| message.get("delta"))
        .or_else(|| {
            message.get("data").and_then(|data| {
                data.get("text")
                    .or_else(|| data.get("response"))
                    .or_else(|| data.get("delta"))
            })
        })
        .and_then(Value::as_str)
        .map(str::to_string)
        .unwrap_or_default();
    let id = message
        .get("id")
        .or_else(|| message.get("data").and_then(|d| d.get("id")))
        .and_then(Value::as_str)
        .map(str::to_string);
    Some(ThreadMessage { role, text, id })
}

// ── Global-search parity: the /search results page ──────────────────────────
//
// React is the spec (nomic-ai/drive-next): the /search page is a main-column
// surface — the DriveHeaderBar ("Drive" title, the All Files select, the
// FileSearchBar), the sticky "Search Results" h1, the filter row (Type +
// Status dropdowns, only while a query or a filter is active), and the flat
// results table (checkbox / Name / Source / Last Updated / Size / Status /
// actions; no sorting), with React's skeleton rows while the first page
// loads, the three empty states, and 20-per-page infinite scroll whose
// appends dedupe by id. The producer side is the Drive slice's: a bare Enter
// on the drive search bar publishes `drive-search-submit:<query>`; this
// page's bridge consumes it and seeds the query contract.
//
// No Figma frames exist for the page, so the chrome's geometry is
// React-derived and mapped onto the desktop frame's main column
// (x 276..1896), the /workflows precedent. Mobile stays state-only (the
// page's paint is its own slice), the same constraint the sessions data
// layer documents.

/// React's Type dropdown: the fixed MIME list (search-results.tsx), each
/// rendered through mimeTypeToFileType — name + icon + checkbox.
const SEARCH_TYPE_MENU_MIMES: &[&str] = &[
    "application/vnd.google-apps.folder",
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "application/vnd.google-apps.document",
    "application/vnd.google-apps.spreadsheet",
    "application/vnd.google-apps.presentation",
    "application/x-step", // .ifc (+ ifczip / other IFC mimes via the reverse map)
    "application/acad",   // .dwg
];

/// React's Status dropdown: the four index statuses with their labels
/// (search-results.tsx).
const SEARCH_STATUS_MENU: &[(&str, &str)] = &[
    ("READY", "Indexed"),
    ("RUNNING", "Indexing"),
    ("FAILED", "Failed"),
    ("UNLEARNED", "Not Indexed"),
];

/// React's FileListRowSkeleton count while the first page loads (the
/// provider's default skeletonRowCount).
const SEARCH_SKELETON_ROW_COUNT: usize = 10;

// The page's React-derived geometry, mapped onto the desktop frame's main
// column. The compiled app strip (y 0..52, the Home pill) is the app chrome
// and stays; the page's own chrome starts below it.
const SEARCH_PAGE_X: f64 = 276.0;
const SEARCH_PAGE_RIGHT: f64 = 1896.0;
/// px-5: React's header and content inset inside the main column.
const SEARCH_CONTENT_LEFT: f64 = 296.0;
/// The header bar's title row (AppProjectHeader: px-5 py-2.5, min-h-8).
const SEARCH_TITLE_Y: f64 = 62.0;
/// The integration Select's trigger (w-15, h-8) and the FileSearchBar
/// (h-8, React's xl:w-96), right-aligned to the main column's edge.
const SEARCH_SELECT_RECT: (f64, f64, f64, f64) = (1424.0, 60.0, 60.0, 32.0);
const SEARCH_BAR_RECT: (f64, f64, f64, f64) = (1492.0, 60.0, 384.0, 32.0);
/// The bar's inline-end addon zones: the filters trigger, then the
/// magnifying-glass submit (React's InputGroupAddon order).
const SEARCH_BAR_SLIDERS_ZONE: (f64, f64) = (1796.0, 1824.0);
const SEARCH_BAR_SUBMIT_ZONE: (f64, f64) = (1828.0, 1872.0);
/// The sticky h1 (py-2 wrapper, h-11 row, text-base font-medium).
const SEARCH_RESULTS_TITLE_Y: f64 = 108.0;
/// The filter row (the triggers' border buttons, h-9 at px-3 py-2 text-sm).
const SEARCH_TYPE_TRIGGER: (f64, f64, f64, f64) = (296.0, 140.0, 96.0, 36.0);
const SEARCH_STATUS_TRIGGER: (f64, f64, f64, f64) = (408.0, 140.0, 104.0, 36.0);
/// React's Clear Filters link rides the header bar's right content; the
/// shell's fixed bar width parks it on the filter row's right end (the
/// documented placement deviation — the behavior is exact).
const SEARCH_CLEAR_FILTERS: (f64, f64, f64, f64) = (1770.0, 140.0, 106.0, 36.0);
/// The table header's row (the TableHead row) and the body rows.
const SEARCH_TABLE_HEADER_Y: f64 = 196.0;
const SEARCH_ROWS_TOP: f64 = 236.0;
const SEARCH_ROW_PITCH: f64 = 44.0;
/// The painted table's row capacity: the viewport-filling list a 1080 frame
/// shows. The infinite scroll's sentinel (React's IntersectionObserver) is
/// "visible" while the list is shorter than this and hasMore stands.
const SEARCH_TABLE_CAPACITY: usize = 19;
/// The checkbox column (React's w-10) and the fixed column starts the
/// colgroup widths produce at the main column's 1620px width
/// (name = 1620 - 40 - 136 - 216 - 104 - 80 - 96 = 948).
const SEARCH_COL_CHECKBOX_X: f64 = 308.0;
const SEARCH_COL_NAME_ICON_X: f64 = 336.0;
const SEARCH_COL_NAME_X: f64 = 368.0;
const SEARCH_COL_SOURCE_X: f64 = 1292.0;
const SEARCH_COL_SOURCE_ZONE: (f64, f64) = (1284.0, 1420.0);
const SEARCH_COL_STAMP_X: f64 = 1428.0;
const SEARCH_COL_SIZE_X: f64 = 1644.0;
const SEARCH_COL_STATUS_CX: f64 = 1760.0;
const SEARCH_COL_ACTIONS_ZONE: (f64, f64) = (1840.0, 1896.0);
/// The selection bar (React's FileSelectionBar) replaces the header's
/// action-bar band while rows are selected.
const SEARCH_SELECTION_BAR: (f64, f64, f64, f64) = (296.0, 96.0, 1580.0, 48.0);

/// The overlay z-band the page paints in (Z_OVERLAY + 300..).
const SEARCH_Z_BASE: i64 = 300;

/// mimeTypeToFileType (packages/integrations/src/client/client-utils.ts):
/// the display name a MIME renders as. Unknown MIMEs render as themselves.
fn search_mime_type_name(mime: &str) -> String {
    match mime {
        "application/vnd.nomic-platform.tag" => "tag",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        | "application/vnd.ms-word.document.macroenabled.12"
        | "application/vnd.openxmlformats-officedocument.wordprocessingml.template"
        | "application/vnd.ms-word.template.macroenabled.12" => "docx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        | "application/vnd.ms-excel.sheet.macroenabled.12"
        | "application/vnd.openxmlformats-officedocument.spreadsheetml.template"
        | "application/vnd.ms-excel.template.macroenabled.12" => "xlsx",
        "text/csv" => "csv",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation"
        | "application/vnd.ms-powerpoint.presentation.macroenabled.12"
        | "application/vnd.openxmlformats-officedocument.presentationml.template"
        | "application/vnd.ms-powerpoint.template.macroenabled.12" => "pptx",
        "application/pdf" => "pdf",
        "image/jpeg" | "image/jpg" | "image/png" | "image/gif" | "image/webp" => "image",
        "application/vnd.autodesk.revit" => "revit",
        "application/x-step" | "application/x-ifc" | "model/ifc" | "application/x-ifczip" => "IFC",
        "application/acad" | "image/vnd.dwg" => "DWG",
        "application/vnd.google-apps.presentation" => "google slide",
        "application/vnd.google-apps.spreadsheet" => "google sheet",
        "application/vnd.google-apps.document" => "google doc",
        "application/vnd.google-apps.folder"
        | "application/vnd.sharepoint.folder"
        | "application/vnd.egnyte.folder"
        | "application/vnd.autodesk.acc.folder"
        | "application/vnd.fieldwire.folder"
        | "application/vnd.fieldwire.project-folder"
        | "application/vnd.bentley.folder"
        | "application/vnd.bentley.itwin.folder"
        | "application/vnd.trimble.projectsight.folder"
        | "application/vnd.trimble.projectsight.project-folder"
        | "application/vnd.procore.folder"
        | "application/vnd.procore.project-folder"
        | "application/vnd.aconex.folder"
        | "application/vnd.aconex.project-folder"
        | "application/x-directory" => "folder",
        "application/vnd.nomic-drive.integration-folder" => "integration",
        other => other,
    }
    .to_string()
}

/// The CSS `capitalize` the menu's span applies (the first letter of each
/// word uppercased, the rest unchanged).
fn search_capitalize(name: &str) -> String {
    let mut out = String::with_capacity(name.len());
    let mut new_word = true;
    for ch in name.chars() {
        if new_word && ch.is_ascii_alphabetic() {
            out.extend(ch.to_uppercase());
        } else {
            out.push(ch);
        }
        new_word = ch == ' ';
    }
    out
}

/// fileTypeNameToMimeTypes (client-utils.ts): the display name's MIME list,
/// keyed lowercased; an unknown name maps to itself (React's fallback).
fn search_type_name_mimes(name: &str) -> Vec<String> {
    let lowered = name.to_lowercase();
    let mimes: &[&str] = match lowered.as_str() {
        "folder" => &[
            "application/vnd.google-apps.folder",
            "application/vnd.sharepoint.folder",
            "application/vnd.egnyte.folder",
            "application/vnd.autodesk.acc.folder",
            "application/vnd.fieldwire.folder",
            "application/vnd.fieldwire.project-folder",
            "application/vnd.bentley.folder",
            "application/vnd.bentley.itwin.folder",
            "application/vnd.trimble.projectsight.folder",
            "application/vnd.trimble.projectsight.project-folder",
            "application/vnd.procore.folder",
            "application/vnd.procore.project-folder",
            "application/vnd.aconex.folder",
            "application/vnd.aconex.project-folder",
            "application/x-directory",
        ],
        "pdf" => &["application/pdf"],
        "image" => &[
            "image/jpeg",
            "image/jpg",
            "image/png",
            "image/gif",
            "image/webp",
        ],
        "docx" | "document" => &[
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "application/vnd.ms-word.document.macroenabled.12",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.template",
            "application/vnd.ms-word.template.macroenabled.12",
        ],
        "xlsx" | "spreadsheet" => &[
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "application/vnd.ms-excel.sheet.macroenabled.12",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.template",
            "application/vnd.ms-excel.template.macroenabled.12",
        ],
        "csv" => &["text/csv"],
        "pptx" | "presentation" => &[
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            "application/vnd.ms-powerpoint.presentation.macroenabled.12",
            "application/vnd.openxmlformats-officedocument.presentationml.template",
            "application/vnd.ms-powerpoint.template.macroenabled.12",
        ],
        "google doc" | "google-doc" => &["application/vnd.google-apps.document"],
        "google sheet" | "google-sheet" => &["application/vnd.google-apps.spreadsheet"],
        "google slide" | "google-slides" => &["application/vnd.google-apps.presentation"],
        "ifc" => &[
            "application/x-step",
            "application/x-ifc",
            "model/ifc",
            "application/x-ifczip",
        ],
        "dwg" => &["application/acad", "image/vnd.dwg"],
        "integration" => &["application/vnd.nomic-drive.integration-folder"],
        _ => &[],
    };
    if mimes.is_empty() {
        return vec![name.to_string()];
    }
    if lowered == "spreadsheet" {
        // React's spreadsheet entry also covers CSV (text/csv).
        let mut list: Vec<String> = mimes.iter().map(|m| m.to_string()).collect();
        list.push("text/csv".to_string());
        return list;
    }
    search_mimes_dedup(mimes)
}

fn search_mimes_dedup(mimes: &[&str]) -> Vec<String> {
    let mut out = Vec::with_capacity(mimes.len());
    for mime in mimes {
        if !out.iter().any(|existing: &String| existing == mime) {
            out.push(mime.to_string());
        }
    }
    out
}

/// IntegrationConfigs' titles (packages/config/src/integrations.ts) — the
/// Source column and the row menu's external-open label render these.
fn search_integration_title(service: &str) -> Option<&'static str> {
    match service {
        "upload" => Some("Direct Upload"),
        "google-drive" => Some("Google Drive"),
        "sharepoint" => Some("SharePoint"),
        "egnyte" => Some("Egnyte"),
        "autodesk-construction-cloud" => Some("Autodesk"),
        "fieldwire" => Some("Fieldwire"),
        "bentley-projectwise" => Some("Bentley ProjectWise"),
        "trimble-projectsight" => Some("Trimble ProjectSight"),
        "procore" => Some("Procore"),
        "aconex" => Some("Oracle Aconex"),
        "microsoft-teams" => Some("Microsoft Teams"),
        "outlook" => Some("Outlook"),
        "gmail" => Some("Gmail"),
        "dropbox" => Some("Dropbox"),
        _ => None,
    }
}

/// mimeInfo's category predicates (packages/operations/src/mime.ts) — the
/// status column's derivation reads them.
fn search_mime_is_ingestable(mime: &str) -> bool {
    matches!(
        mime,
        "application/pdf"
            | "application/msword"
            | "application/vnd.ms-powerpoint"
            | "application/vnd.ms-powerpoint.presentation.macroenabled.12"
            | "application/vnd.openxmlformats-officedocument.presentationml.template"
            | "application/vnd.ms-powerpoint.template.macroenabled.12"
            | "application/vnd.openxmlformats-officedocument.presentationml.presentation"
            | "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            | "application/vnd.ms-word.document.macroenabled.12"
            | "application/vnd.openxmlformats-officedocument.wordprocessingml.template"
            | "application/vnd.ms-word.template.macroenabled.12"
            | "application/vnd.ms-excel"
            | "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            | "application/vnd.ms-excel.sheet.macroenabled.12"
            | "application/vnd.openxmlformats-officedocument.spreadsheetml.template"
            | "application/vnd.ms-excel.template.macroenabled.12"
    )
}

fn search_mime_is_bim(mime: &str) -> bool {
    matches!(
        mime,
        "application/vnd.autodesk.revit"
            | "application/x-step"
            | "application/x-ifc"
            | "model/ifc"
            | "application/x-ifczip"
    )
}

fn search_mime_is_cad(mime: &str) -> bool {
    matches!(mime, "application/acad" | "image/vnd.dxf")
}

fn search_mime_is_displayable(mime: &str) -> bool {
    search_mime_is_ingestable(mime)
        || search_mime_is_bim(mime)
        || search_mime_is_cad(mime)
        || matches!(
            mime,
            "image/jpeg"
                | "image/jpg"
                | "image/png"
                | "image/gif"
                | "image/webp"
                | "image/svg+xml"
                | "image/bmp"
                | "image/avif"
                | "video/mp4"
                | "video/quicktime"
                | "model/gltf-binary"
                | "model/gltf+json"
                | "model/obj"
                | "application/vnd.autodesk.fbx"
                | "model/vnd.collada+xml"
                | "model/stl"
                | "model/x-ply"
                | "model/3mf"
                | "image/x-3ds"
                | "model/vrml"
                | "model/vnd.usdz+zip"
                | "model/vnd.usda"
                | "model/vnd.3dm"
                | "model/x-xyz"
        )
        || mime.starts_with("text/")
        || matches!(
            mime,
            "application/json"
                | "application/sql"
                | "application/toml"
                | "application/x-bat"
                | "application/x-fishscript"
                | "application/x-httpd-php"
                | "application/x-ipynb+json"
                | "application/x-perl"
                | "application/x-powershell"
                | "application/x-ruby"
                | "application/x-shellscript"
                | "application/x-subrip"
                | "application/xml"
                | "application/xfdf"
        )
}

/// isFileContextReady (lib/files/utils.ts): openable documents, BIM models,
/// and CAD drawings — the gate for open and the status column.
fn search_file_context_ready(kind: &str, mime: &str) -> bool {
    kind == "directory"
        || search_mime_is_displayable(mime)
        || search_mime_is_bim(mime)
        || search_mime_is_cad(mime)
}

/// showsDriveIndexingBadge (lib/files/utils.ts): the rows whose indexing
/// state the status column derives (ingestable or CAD documents only).
fn search_shows_indexing_badge(kind: &str, mime: &str) -> bool {
    kind == "file" && (search_mime_is_ingestable(mime) || search_mime_is_cad(mime))
}

/// React's formatFileSize at the row's 1 decimal place
/// (packages/integrations/src/files/format-file-size.ts): 1024-based,
/// Bytes/KB/MB/GB, trailing zeros dropped the way parseFloat does.
fn search_format_file_size(bytes: i64) -> String {
    if bytes == 0 {
        return "0 Bytes".to_string();
    }
    const SIZES: [&str; 4] = ["Bytes", "KB", "MB", "GB"];
    let bytes = bytes as f64;
    let index = ((bytes.ln() / 1024.0_f64.ln()).floor() as usize).min(3);
    let value = bytes / 1024.0_f64.powi(index as i32);
    let rounded = (value * 10.0).round() / 10.0;
    format!("{rounded} {}", SIZES[index])
}

/// React's formatFileVersionTimestamp (a Date's toLocaleString), in a fixed
/// en-US shape ("Dec 13, 2026, 3:40 PM") — the locale-dependent tail of
/// React's formatting is the shell's one documented deviation here.
fn search_absolute_stamp(iso: &str) -> String {
    let rest = iso.as_bytes();
    if rest.len() < 16 {
        return String::new();
    }
    let year: u32 = iso.get(0..4).and_then(|s| s.parse().ok()).unwrap_or(0);
    let month: u32 = iso.get(5..7).and_then(|s| s.parse().ok()).unwrap_or(0);
    let day: u32 = iso.get(8..10).and_then(|s| s.parse().ok()).unwrap_or(0);
    let hour: u32 = iso.get(11..13).and_then(|s| s.parse().ok()).unwrap_or(0);
    let minute: u32 = iso.get(14..16).and_then(|s| s.parse().ok()).unwrap_or(0);
    const MONTHS: [&str; 12] = [
        "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
    ];
    if month == 0 || month > 12 {
        return String::new();
    }
    let (hour12, suffix) = match hour {
        0 => (12, "AM"),
        1..=11 => (hour, "AM"),
        12 => (12, "PM"),
        _ => (hour - 12, "PM"),
    };
    format!(
        "{} {}, {}, {}:{:02} {}",
        MONTHS[(month - 1) as usize],
        day,
        year,
        hour12,
        minute,
        suffix
    )
}

// ── Global-search parity: the /search page's state machine ──────────────────
impl AppInteractions {
    /// Open the /search results page with a seeded query (React's
    /// `/search?q=…` contract; the bridge consumes the Drive slice's
    /// `drive-search-submit:<query>` intent here). The page mounts fresh —
    /// no rows, no selection, offset 0 — and immediately runs React's first
    /// performSearch when a query or a filter stands (an empty page mounts
    /// without a fetch: React's "empty query alone is not a search").
    /// Returns whether the screen changed.
    pub fn open_search_screen(&mut self, query: String) -> bool {
        self.open_search_screen_core(&query, None)
    }

    /// The scoped entry (the producer's TAB-suffix intent:
    /// `drive-search-submit:<query>\t<slug>`). An empty slug degrades to
    /// the unscoped page.
    pub fn open_search_screen_scoped(&mut self, query: String, slug: String) -> bool {
        let trimmed_slug = slug.trim().to_string();
        self.open_search_screen_core(&query, Some(trimmed_slug).filter(|s| !s.is_empty()))
    }

    fn open_search_screen_core(&mut self, query: &str, slug: Option<String>) -> bool {
        let trimmed = query.trim().to_string();
        if self.search_screen
            && self.search_query == trimmed
            && self.search_integration_slug == slug
        {
            return false;
        }
        self.search_screen = true;
        self.reset_search_page_state();
        self.search_integration_slug = slug;
        self.search_query = trimmed;
        // The bar shows the query (React's input binds it); the field is not
        // auto-focused (React has no autofocus; the suggestions open on
        // focus).
        self.search_suggestions_open = false;
        self.publish_search_suggestions_request();
        if self.search_runs() {
            self.publish_search_request(false, 0);
        }
        true
    }

    /// Leave the results page (React's navigation away unmounts it). The
    /// page's state block stays published — the one-shot intents
    /// (`searchOpenHit` / `searchOpenSession`) must stay readable for the
    /// bridge — and the next open resets it.
    pub fn leave_search_screen(&mut self) -> bool {
        if !self.search_screen {
            return false;
        }
        self.search_screen = false;
        self.search_bar_open = false;
        self.search_type_menu_open = false;
        self.search_status_menu_open = false;
        self.search_bar_filters_open = false;
        self.search_row_menu = None;
        self.search_bar_confirm = false;
        if self.search_rename.is_some() {
            self.search_rename = None;
        }
        true
    }

    /// The page's own fresh-mount state (React's remount rule).
    fn reset_search_page_state(&mut self) {
        self.search_rows.clear();
        self.search_suggestions.clear();
        self.search_cursor = None;
        self.search_suggestions_open = false;
        self.search_file_types.clear();
        self.search_statuses.clear();
        self.search_bar_file_types.clear();
        self.search_bar_statuses.clear();
        self.search_selected.clear();
        self.search_last_selected_index = None;
        self.search_has_more = false;
        self.search_offset = 0;
        self.search_loading = false;
        self.search_loading_more = false;
        self.search_request = None;
        self.search_suggestions_request = None;
        self.search_type_menu_open = false;
        self.search_status_menu_open = false;
        self.search_bar_filters_open = false;
        self.search_row_menu = None;
        self.search_bar_confirm = false;
        self.search_rename = None;
        self.search_rename_committed = None;
        self.search_bar_open = false;
        self.search_integration_slug = None;
        self.search_scope_menu_open = false;
    }

    /// Whether React's performSearch would call the API at all: a trimmed
    /// query or a Type/Status filter stands ("empty query alone is not a
    /// search").
    fn search_runs(&self) -> bool {
        !self.search_query.trim().is_empty()
            || !self.search_file_types.is_empty()
            || !self.search_statuses.is_empty()
    }

    /// The Type filter's MIME list for the request (React: the display
    /// names through fileTypeNameToMimeTypes, deduped, comma-joined).
    fn search_file_type_mimes(&self) -> Vec<String> {
        let mut mimes: Vec<String> = Vec::new();
        for name in &self.search_file_types {
            for mime in search_type_name_mimes(name) {
                if !mimes.contains(&mime) {
                    mimes.push(mime);
                }
            }
        }
        mimes
    }

    /// Publish the results fetch trigger (React's performSearch
    /// parameters). A non-append run shows the skeletons; an append shows
    /// the loader row's spinner.
    fn publish_search_request(&mut self, append: bool, offset: u32) {
        self.search_seq += 1;
        self.search_request = Some(SearchRequest {
            query: self.search_query.trim().to_string(),
            file_types: self.search_file_type_mimes().join(","),
            statuses: self.search_statuses.join(","),
            integration_id: self.search_resolved_integration_id(),
            offset,
            append,
            seq: self.search_seq,
        });
        if append {
            self.search_loading_more = true;
        } else {
            self.search_loading = true;
            self.search_loading_more = false;
        }
    }

    /// Publish the typeahead trigger (React's debounced suggestions read;
    /// the bridge owns the 300ms debounce). An empty query clears the
    /// suggestions instead (React's early return).
    fn publish_search_suggestions_request(&mut self) {
        let trimmed = self.search_query.trim().to_string();
        if trimmed.is_empty() {
            self.search_suggestions.clear();
            self.search_cursor = None;
            self.search_suggestions_request = None;
            return;
        }
        self.search_suggestions_seq += 1;
        self.search_suggestions_request = Some(SearchRequest {
            query: trimmed,
            file_types: String::new(),
            statuses: String::new(),
            integration_id: None,
            offset: 0,
            append: false,
            seq: self.search_suggestions_seq,
        });
    }

    /// React's FileSearchBar toggleFilter: the bar holds its filters
    /// locally — the toggles update the bar's badges and stay local until
    /// the submit carries them into the contract (React's URL push); the
    /// URL's own changes (the results row's pushes, the submit) sync them
    /// back. No re-search fires here.
    pub fn toggle_search_bar_filter(&mut self, category: &str, value: &str) -> bool {
        if !self.search_screen {
            return false;
        }
        let list = match category {
            "fileTypes" => &mut self.search_bar_file_types,
            "statuses" => &mut self.search_bar_statuses,
            _ => return false,
        };
        if let Some(position) = list.iter().position(|item| item == value) {
            list.remove(position);
        } else {
            list.push(value.to_string());
        }
        true
    }

    /// Sync the bar's local filters from the results contract (React's
    /// URL-params sync effect: the URL's changes overwrite the bar's
    /// local state).
    fn sync_search_bar_filters_from_contract(&mut self) {
        self.search_bar_file_types = self.search_file_types.clone();
        self.search_bar_statuses = self.search_statuses.clone();
    }
    /// Toggle one Type/Status filter (React's toggleFilter: the menus stay
    /// open, the badge counts, the request re-runs from offset 0, and the
    /// selection clears with the contract change). Clearing the last
    /// filter with no query leaves the page (React's pushFiltersToUrl
    /// rule).
    pub fn toggle_search_filter(&mut self, category: &str, value: &str) -> bool {
        if !self.search_screen {
            return false;
        }
        let (removed, list): (bool, Vec<String>) = match category {
            "fileTypes" => {
                let present = self.search_file_types.iter().any(|item| item == value);
                let next: Vec<String> = if present {
                    self.search_file_types
                        .iter()
                        .filter(|item| item.as_str() != value)
                        .cloned()
                        .collect()
                } else {
                    let mut next = self.search_file_types.clone();
                    next.push(value.to_string());
                    next
                };
                (present, next)
            }
            "statuses" => {
                let present = self.search_statuses.iter().any(|item| item == value);
                let next: Vec<String> = if present {
                    self.search_statuses
                        .iter()
                        .filter(|item| item.as_str() != value)
                        .cloned()
                        .collect()
                } else {
                    let mut next = self.search_statuses.clone();
                    next.push(value.to_string());
                    next
                };
                (present, next)
            }
            _ => return false,
        };
        let _ = removed;
        match category {
            "fileTypes" => self.search_file_types = list,
            _ => self.search_statuses = list,
        }
        // React's URL-params effect: the selection clears with the change,
        // and the bar's own state syncs from the URL.
        self.search_selected.clear();
        self.search_last_selected_index = None;
        self.sync_search_bar_filters_from_contract();
        if !self.search_runs() {
            // The last filter cleared with no query: the exit path.
            self.leave_search_screen();
            return true;
        }
        self.publish_search_request(false, 0);
        true
    }

    /// React's handleClearFilters: both categories clear; with no text query
    /// left on /search the page exits, with a query it re-searches
    /// unfiltered.
    pub fn clear_search_filters(&mut self) -> bool {
        if !self.search_screen {
            return false;
        }
        self.search_file_types.clear();
        self.search_statuses.clear();
        self.search_bar_file_types.clear();
        self.search_bar_statuses.clear();
        self.search_selected.clear();
        self.search_last_selected_index = None;
        self.search_bar_filters_open = false;
        if !self.search_runs() {
            self.leave_search_screen();
            return true;
        }
        self.publish_search_request(false, 0);
        true
    }

    /// React's refreshFiles({ background: true }) → refreshVersion++ →
    /// performSearch(0, false): the first page re-runs as a replace.
    pub fn refresh_search(&mut self) -> bool {
        if !self.search_screen || !self.search_runs() {
            return false;
        }
        self.publish_search_request(false, 0);
        true
    }

    /// A failed or non-ok fetch: React's finally clears the loading state
    /// whatever the fetch did; the rows stay as they were.
    pub fn search_fetch_failed(&mut self) -> bool {
        let had = self.search_loading || self.search_loading_more;
        self.search_loading = false;
        self.search_loading_more = false;
        self.search_request = None;
        had
    }

    /// Adopt the viewer's personal uploads folder id (the provider's own
    /// mount fetch; the row's specials — the personal-folder icon, the info
    /// copy, the no-manage capability rule — read it).
    pub fn set_personal_uploads_folder_id(&mut self, id: String) -> bool {
        let trimmed = id.trim().to_string();
        if trimmed.is_empty() {
            return self.personal_uploads_folder_id.take().is_some();
        }
        let changed = self.personal_uploads_folder_id.as_deref() != Some(trimmed.as_str());
        if changed {
            self.personal_uploads_folder_id = Some(trimmed);
        }
        changed
    }

    /// The blur path for the page's own captures (the glue's blur handler):
    /// the bar's suggestions close while the query stays (React's rule),
    /// the row rename abandons like the session rename does. A no-op when
    /// neither capture is open.
    pub fn cancel_search_capture(&mut self) -> TapOutcome {
        let had = self.search_bar_open || self.search_rename.is_some();
        self.search_bar_open = false;
        self.search_suggestions_open = false;
        self.search_cursor = None;
        self.search_suggestions.clear();
        self.search_suggestions_request = None;
        if self.search_rename.take().is_some() {
            self.last_action = "search-rename-cancel".to_string();
        }
        self.outcome(if had { 1 } else { 0 })
    }

    /// Close the typeahead's dropdown without touching the query or the
    /// cached suggestions (React's Escape: the dropdown closes while the
    /// field keeps its focus and value).
    pub fn dismiss_search_suggestions(&mut self) -> bool {
        if !self.search_suggestions_open && self.search_cursor.is_none() {
            return false;
        }
        self.search_suggestions_open = false;
        self.search_cursor = None;
        self.search_suggestions_request = None;
        true
    }

    /// Close the typeahead's dropdown without touching the query or the
    /// cached suggestions (React's blur-on-click: the field blurs, the
    /// list refocus shows).
    fn close_search_suggestions(&mut self) {
        self.search_bar_open = false;
        self.search_suggestions_open = false;
        self.search_cursor = None;
        self.search_suggestions_request = None;
    }

    /// Move the typeahead's keyboard highlight (React's combobox rules:
    /// ArrowDown clamps at the last row, ArrowUp from the first clears).
    /// Positive is down. Returns whether the highlight changed.
    pub fn move_search_cursor(&mut self, delta: i64) -> bool {
        if self.search_suggestions.is_empty() {
            return false;
        }
        let count = self.search_suggestions.len() as i64;
        let next = match self.search_cursor {
            Some(current) if delta > 0 => (current as i64 + delta).min(count - 1) as usize,
            Some(current) if delta < 0 => {
                if current as i64 + delta < 0 {
                    return self.search_cursor.take().is_some();
                }
                (current as i64 + delta) as usize
            }
            Some(current) => current,
            None if delta > 0 => 0,
            None => return false,
        };
        let changed = self.search_cursor != Some(next);
        self.search_cursor = Some(next);
        changed
    }

    /// Remove ids from the selection (the bridge's per-id delete rule:
    /// only the succeeded ids leave, React's setFiles filter).
    pub fn remove_search_selection_ids(&mut self, ids_json: String) -> bool {
        let Ok(value) = serde_json::from_str::<Value>(&ids_json) else {
            return false;
        };
        let Some(ids) = value.as_array() else {
            return false;
        };
        let ids: Vec<String> = ids
            .iter()
            .filter_map(|id| id.as_str().map(str::to_string))
            .collect();
        if ids.is_empty() {
            return false;
        }
        let before = self.search_selected.len();
        self.search_selected
            .retain(|selected| !ids.iter().any(|id| id == selected));
        if self.search_selected.len() != before {
            if self.search_selected.is_empty() {
                self.search_bar_confirm = false;
            }
            return true;
        }
        false
    }

    /// The scope's slug resolved against the adopted set (React's
    /// precedence: the context's integration id first, else the URL slug's
    /// resolution; an absent set or an unmatched slug contributes none —
    /// React's degraded rule).
    fn search_resolved_integration_id(&self) -> Option<String> {
        let slug = self.search_integration_slug.as_deref()?;
        self.search_integrations
            .iter()
            .find(|integration| integration.service == slug)
            .map(|integration| integration.id.clone())
    }

    /// Adopt the available integrations (the Drive lane's published
    /// `driveIntegrations` set — the same rows React's provider holds).
    /// Malformed rows drop; a changed set re-runs the page's search when
    /// the scope's resolution changed (React's effect dependency rule).
    /// Returns the adopted count.
    pub fn apply_search_integrations(&mut self, integrations_json: String) -> Result<u32, JsValue> {
        self.apply_search_integrations_core(&integrations_json)
            .map_err(|err| JsValue::from_str(&err))
    }

    /// The parse with plain error text, for the native error-path tests.
    pub fn apply_search_integrations_native(
        &mut self,
        integrations_json: &str,
    ) -> Result<u32, String> {
        self.apply_search_integrations_core(integrations_json)
    }

    fn apply_search_integrations_core(&mut self, integrations_json: &str) -> Result<u32, String> {
        let value: Value = serde_json::from_str(integrations_json)
            .map_err(|err| format!("integrations set: {err}"))?;
        let rows = value
            .as_array()
            .ok_or_else(|| "the integrations set is not an array".to_string())?;
        let mut integrations: Vec<SearchIntegration> = Vec::with_capacity(rows.len());
        for row in rows {
            let id = row
                .get("id")
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|id| !id.is_empty());
            let service = row
                .get("service")
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|service| !service.is_empty());
            if let (Some(id), Some(service)) = (id, service) {
                if !integrations
                    .iter()
                    .any(|existing| existing.id == id && existing.service == service)
                {
                    integrations.push(SearchIntegration {
                        id: id.to_string(),
                        service: service.to_string(),
                    });
                }
            }
        }
        let adopted = integrations.len() as u32;
        let resolved_before = self.search_resolved_integration_id();
        self.search_integrations = integrations;
        let resolved_after = self.search_resolved_integration_id();
        if resolved_before != resolved_after && self.search_screen && self.search_runs() {
            // React's performSearch identity changes with
            // availableIntegrations: the effect re-runs the search.
            self.publish_search_request(false, 0);
        }
        Ok(adopted)
    }

    /// The Select's options (React's SelectContent): "All Files" first,
    /// then each adopted integration's title in the set's order; a service
    /// the configs don't know renders its own service string.
    fn search_scope_options(&self) -> Vec<String> {
        let mut options = vec!["All Files".to_string()];
        for integration in &self.search_integrations {
            let title = search_integration_title(&integration.service)
                .map(str::to_string)
                .unwrap_or_else(|| integration.service.clone());
            if !options.contains(&title) {
                options.push(title);
            }
        }
        options
    }

    /// Execute one Select option (React's onValueChange: a CHANGE
    /// navigates the drive area — the intent carries the chosen value;
    /// the current value's re-selection is no change and acts not).
    pub fn execute_search_scope_option(&mut self, label: &str) -> bool {
        if !self.search_scope_menu_open {
            return false;
        }
        let options = self.search_scope_options();
        if !options.iter().any(|option| option == label) {
            return false;
        }
        self.search_scope_menu_open = false;
        // The label back to its value: "All Files" → all; a title → its
        // service slug.
        let value = if label == "All Files" {
            "all".to_string()
        } else {
            self.search_integrations
                .iter()
                .find(|integration| {
                    search_integration_title(&integration.service)
                        .map(str::to_string)
                        .as_deref()
                        == Some(label)
                        || integration.service == label
                })
                .map(|integration| integration.service.clone())
                .unwrap_or_else(|| label.to_string())
        };
        if Some(value.as_str()) == self.search_integration_slug.as_deref()
            || (value == "all" && self.search_integration_slug.is_none())
        {
            // No change: the Select stays on its value.
            self.last_action = "search-scope-unchanged".to_string();
            return true;
        }
        self.last_action = format!("search-scope-select:{value}");
        true
    }

    /// The select-all checkbox's state over the selectable rows in view:
    /// React's `boolean | 'indeterminate'` as "all" / "indeterminate" /
    /// "none".
    pub fn search_select_all_state(&self) -> &'static str {
        let selectable: Vec<&SearchRow> = self
            .search_rows
            .iter()
            .filter(|row| row.selectable())
            .collect();
        if selectable.is_empty() {
            return "none";
        }
        let selected_count = selectable
            .iter()
            .filter(|row| self.search_selected.iter().any(|id| id == &row.id))
            .count();
        if selected_count == selectable.len() {
            "all"
        } else if selected_count > 0 {
            "indeterminate"
        } else {
            "none"
        }
    }

    /// React's handleSelectAllChange: reflect and toggle only the selectable
    /// rows currently in view; the shift anchor resets. Inert while the
    /// page loads (React's disabled header checkbox).
    pub fn toggle_search_select_all(&mut self) -> bool {
        if !self.search_screen || self.search_loading || self.search_rows.is_empty() {
            return false;
        }
        let selectable: Vec<String> = self
            .search_rows
            .iter()
            .filter(|row| row.selectable())
            .map(|row| row.id.clone())
            .collect();
        if selectable.is_empty() {
            return false;
        }
        self.search_last_selected_index = None;
        let all_selected = selectable
            .iter()
            .all(|id| self.search_selected.contains(id));
        if all_selected {
            let selectable_set = selectable.clone();
            self.search_selected
                .retain(|id| !selectable_set.contains(id));
        } else {
            for id in selectable {
                if !self.search_selected.contains(&id) {
                    self.search_selected.push(id);
                }
            }
        }
        true
    }
}

impl SearchRow {
    /// React's isDriveFileSelectable with the provider's own
    /// selectableFileTypes (['DOCUMENT', 'FOLDER']): every stored row
    /// qualifies; synthetic rows (none in search responses) never do.
    fn selectable(&self) -> bool {
        true
    }
}

impl AppInteractions {
    /// Adopt one /api/files/search response (React's performSearch
    /// continuation). The pending request decides replace-vs-append
    /// (React's setFiles with the dedupe-by-id set on append); the
    /// response's hasMore/nextOffset become the pagination state; the
    /// consumed request clears; and the sentinel's chain publishes the
    /// next page while the painted list has room and hasMore stands
    /// (React's IntersectionObserver latch). Returns the adopted row
    /// count.
    pub fn apply_search_results(
        &mut self,
        results_json: String,
        now_ms: f64,
    ) -> Result<u32, JsValue> {
        self.apply_search_results_core(&results_json, now_ms)
            .map_err(|err| JsValue::from_str(&err))
    }

    /// The parse with plain error text, for the native error-path tests.
    pub fn apply_search_results_native(
        &mut self,
        results_json: &str,
        now_ms: f64,
    ) -> Result<u32, String> {
        self.apply_search_results_core(results_json, now_ms)
    }

    fn apply_search_results_core(
        &mut self,
        results_json: &str,
        _now_ms: f64,
    ) -> Result<u32, String> {
        let value: Value =
            serde_json::from_str(results_json).map_err(|err| format!("search envelope: {err}"))?;
        let files = value
            .get("files")
            .and_then(Value::as_array)
            .ok_or_else(|| "search envelope carries no files array".to_string())?;
        let has_more = value
            .get("hasMore")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        let next_offset = value.get("nextOffset").and_then(Value::as_u64).unwrap_or(0) as u32;
        let append = self
            .search_request
            .as_ref()
            .map(|request| request.append)
            .unwrap_or(false);

        let mut rows: Vec<SearchRow> = Vec::with_capacity(files.len());
        for file in files {
            if let Some(row) = parse_search_row(file) {
                rows.push(row);
            }
        }
        let adopted = rows.len() as u32;

        if append {
            let existing: Vec<String> = self.search_rows.iter().map(|row| row.id.clone()).collect();
            for row in rows {
                if !existing.contains(&row.id) {
                    self.search_rows.push(row);
                }
            }
        } else {
            self.search_rows = rows;
        }
        self.search_has_more = has_more;
        self.search_offset = next_offset;
        self.search_loading = false;
        self.search_loading_more = false;
        self.search_request = None;

        // The sentinel: React's IntersectionObserver fires whenever the
        // loader row is in view and no load is running. The shell's fixed
        // list shows it while the rows leave room in the painted table.
        if self.search_has_more && self.search_rows.len() < SEARCH_TABLE_CAPACITY {
            self.publish_search_request(true, self.search_offset);
        }
        Ok(adopted)
    }

    /// Adopt the typeahead's hits (React's suggestions state; the debounced
    /// limit-10 read). Returns the adopted count.
    pub fn apply_search_suggestions(
        &mut self,
        suggestions_json: String,
        now_ms: f64,
    ) -> Result<u32, JsValue> {
        self.apply_search_suggestions_core(&suggestions_json, now_ms)
            .map_err(|err| JsValue::from_str(&err))
    }

    /// The parse with plain error text, for the native error-path tests.
    pub fn apply_search_suggestions_native(
        &mut self,
        suggestions_json: &str,
        now_ms: f64,
    ) -> Result<u32, String> {
        self.apply_search_suggestions_core(suggestions_json, now_ms)
    }

    fn apply_search_suggestions_core(
        &mut self,
        suggestions_json: &str,
        _now_ms: f64,
    ) -> Result<u32, String> {
        let value: Value = serde_json::from_str(suggestions_json)
            .map_err(|err| format!("suggestions envelope: {err}"))?;
        let files = value
            .get("files")
            .and_then(Value::as_array)
            .ok_or_else(|| "suggestions envelope carries no files array".to_string())?;
        let mut rows = Vec::with_capacity(files.len());
        for file in files {
            if let Some(row) = parse_search_row(file) {
                rows.push(row);
            }
        }
        let adopted = rows.len() as u32;
        self.search_suggestions = rows;
        self.search_cursor = None;
        self.search_suggestions_request = None;
        Ok(adopted)
    }

    /// Open one typeahead hit from the keyboard highlight (React's
    /// handleSelectSuggestion): the bar closes and clears, a chat upload
    /// opens the originating session (the shell's own chat), a Drive hit
    /// publishes the file-page intent the Drive screen consumes after the
    /// merge. Returns the observable last action.
    fn open_search_suggestion(&mut self, index: usize) -> Option<String> {
        let hit = self.search_suggestions.get(index)?.clone();
        self.search_suggestions_open = false;
        self.search_cursor = None;
        self.search_bar_open = false;
        self.search_query.clear();
        self.search_suggestions.clear();
        self.search_suggestions_request = None;
        Some(self.publish_search_hit_open(&hit))
    }

    /// The shared open path (React's openRow): a chat upload opens the
    /// originating session — the shell leaves the page for its own chat —
    /// and every other hit publishes the Drive file-page intent.
    fn publish_search_hit_open(&mut self, hit: &SearchRow) -> String {
        if let Some(session_id) = &hit.session_id {
            self.search_open_session = Some((session_id.clone(), self.search_seq + 1));
            self.search_screen = false;
            self.search_bar_open = false;
            return format!("search-suggestion-open:{}", hit.id);
        }
        self.search_open_hit = Some((hit.id.clone(), hit.kind.clone(), self.search_seq + 1));
        format!("search-hit-open:{}", hit.id)
    }

    /// React's handleSearch for the page's own bar (Enter or the
    /// magnifying glass): the trimmed q re-searches from offset 0; an empty
    /// submit with no filters leaves for Drive (React's
    /// router.push('/drive')). Returns the observable last action.
    fn submit_search_bar(&mut self) -> String {
        let trimmed = self.search_query.trim().to_string();
        self.search_bar_open = false;
        self.search_suggestions_open = false;
        self.search_cursor = None;
        self.search_suggestions.clear();
        self.search_suggestions_request = None;
        if !self.search_runs() {
            self.leave_search_screen();
            self.search_bar_submitted = Some((String::new(), self.search_seq + 1));
            return "search-bar-exit".to_string();
        }
        self.search_query = trimmed;
        // React's handleSearch pushes the bar's own filters into the URL;
        // the URL's change then syncs both surfaces to it.
        self.search_file_types = self.search_bar_file_types.clone();
        self.search_statuses = self.search_bar_statuses.clone();
        self.search_selected.clear();
        self.search_last_selected_index = None;
        self.publish_search_request(false, 0);
        let query = self.search_query.clone();
        self.search_bar_submitted = Some((query.clone(), self.search_seq + 1));
        format!("search-bar-submit:{query}")
    }

    /// The row menu's options for the row under the open menu — React's
    /// FileListRowActionMenu reduced to the actions this slice executes end
    /// to end (Move and Permissions ride the Drive slice's move picker and
    /// share panel; they arrive with its merge and stay unpainted here).
    fn search_row_menu_options(&self) -> Vec<(String, bool)> {
        let Some(menu) = &self.search_row_menu else {
            return Vec::new();
        };
        self.search_row_options_for_id(&menu.file_id, menu.confirming_delete)
    }

    /// The options for a row index (the long-press path's probe).
    fn search_row_menu_options_for(&self, row: usize) -> Vec<(String, bool)> {
        match self.search_rows.get(row) {
            Some(hit) => self.search_row_options_for_id(&hit.id, false),
            None => Vec::new(),
        }
    }

    fn search_row_options_for_id(
        &self,
        file_id: &str,
        confirming_delete: bool,
    ) -> Vec<(String, bool)> {
        let Some(row) = self.search_rows.iter().find(|row| row.id == file_id) else {
            return Vec::new();
        };
        if confirming_delete {
            return vec![
                ("Cancel".to_string(), true),
                ("Delete confirmed".to_string(), true),
            ];
        }
        let is_integration_owned = row
            .source_service
            .as_deref()
            .map(|service| service != "upload")
            .unwrap_or(false);
        let is_personal_uploads_root = self
            .personal_uploads_folder_id
            .as_deref()
            .map(|id| id == row.id)
            .unwrap_or(false);
        // React's storage block: integration-owned files and the uploads
        // root take no manage actions.
        let storage_block = is_integration_owned || is_personal_uploads_root;
        let can_manage = !storage_block && row.admin;
        let can_open = search_file_context_ready(&row.kind, &row.mime_type);
        let can_download = row
            .download_kind
            .as_deref()
            .map(|kind| kind == "allowed" || kind == "connect")
            .unwrap_or(false);

        let mut options: Vec<(String, bool)> = Vec::new();
        if can_open {
            options.push(("Open in new tab".to_string(), true));
        }
        if let Some(url) = &row.source_url {
            if !url.is_empty() {
                let title = row
                    .source_service
                    .as_deref()
                    .and_then(search_integration_title)
                    .unwrap_or("source");
                options.push((format!("Open in {title}"), true));
            }
        }
        if can_download {
            options.push(("Download".to_string(), true));
        }
        if can_manage {
            options.push(("Rename".to_string(), true));
        }
        if can_open && row.session_id.is_none() {
            options.push(("Start session".to_string(), true));
        }
        if let Some(action) = search_index_action(row) {
            options.push((action.to_string(), true));
        }
        if can_manage {
            options.push(("Delete".to_string(), true));
        }
        options
    }

    /// Execute one open row-menu option (the tap path and the native test
    /// surface share it).
    pub fn execute_search_menu_option(&mut self, label: &str) -> bool {
        let Some(menu) = &self.search_row_menu else {
            return false;
        };
        let file_id = menu.file_id.clone();
        let known: Vec<String> = self
            .search_row_menu_options()
            .into_iter()
            .map(|(option, _)| option)
            .collect();
        if !known.iter().any(|option| option == label) {
            return false;
        }
        match label {
            "Rename" => {
                if let Some(row) = self.search_rows.iter().find(|row| row.id == file_id) {
                    self.search_rename = Some(SearchRenameEdit {
                        file_id: file_id.clone(),
                        draft: row.name.clone(),
                    });
                }
                self.search_row_menu = None;
                self.last_action = "search-rename-open".to_string();
            }
            "Delete" => {
                if let Some(menu) = self.search_row_menu.as_mut() {
                    menu.confirming_delete = true;
                }
                self.last_action = "search-menu-delete-confirm".to_string();
            }
            other => {
                self.search_row_menu = None;
                self.last_action = format!("search-menu:{file_id}:{other}");
            }
        }
        true
    }

    /// Commit the row rename (the Round 7 idiom's Enter): the one-shot
    /// observable carries the new name; the bridge calls the invoker's
    /// renameFile and refetches the page.
    fn commit_search_rename(&mut self) -> Option<String> {
        let rename = self.search_rename.take()?;
        let name = rename.draft.trim().to_string();
        if name.is_empty() {
            self.last_action = "search-rename-cancel".to_string();
            return None;
        }
        self.search_rename_committed = Some((rename.file_id.clone(), name.clone()));
        self.search_bar_open = false;
        Some(format!("search-rename-commit:{}", rename.file_id))
    }
}

/// indexActionFor (lib/files/utils.ts), reduced to the row menu's labels.
fn search_index_action(row: &SearchRow) -> Option<&'static str> {
    if row.kind == "directory" {
        return Some("Index Folder");
    }
    if !search_mime_is_ingestable(&row.mime_type) {
        return None;
    }
    match row.status {
        Some("failed") => Some("Relaunch Indexing"),
        Some("indexed") | Some("ready") => None,
        _ => Some("Index Document"),
    }
}

/// One /api/files/search row → the SearchRow the table renders. A row with
/// corrupt provider metadata drops (React's getBrowserEntries rule — the
/// route already dropped it, the parser stays defensive).
fn parse_search_row(file: &Value) -> Option<SearchRow> {
    let id = file.get("id")?.as_str()?.to_string();
    let name = file
        .get("name")
        .and_then(Value::as_str)
        .unwrap_or("Unknown File")
        .to_string();
    let kind = file
        .get("kind")
        .and_then(Value::as_str)
        .unwrap_or("file")
        .to_string();
    let mime_type = file
        .get("mimeType")
        .and_then(Value::as_str)
        .unwrap_or("application/octet-stream")
        .to_lowercase();
    let size = file.get("size").and_then(Value::as_i64);
    let stamp = file
        .get("contentUpdatedAt")
        .and_then(Value::as_str)
        .map(search_absolute_stamp)
        .unwrap_or_default();
    let integration = file.get("integration");
    let source_service = integration
        .and_then(|integration| integration.get("service"))
        .and_then(Value::as_str)
        .map(str::to_string);
    let source_title = source_service
        .as_deref()
        .and_then(search_integration_title)
        .map(str::to_string);
    let source_url = file
        .get("source")
        .and_then(|source| source.get("url"))
        .and_then(Value::as_str)
        .map(str::to_string);
    let admin = file
        .get("capabilities")
        .and_then(|capabilities| capabilities.get("admin"))
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let download_kind = file
        .get("capabilities")
        .and_then(|capabilities| capabilities.get("download"))
        .and_then(|download| download.get("kind"))
        .and_then(Value::as_str)
        .map(str::to_string);
    let crumbs = file
        .get("breadcrumbs")
        .and_then(Value::as_array)
        .map(|crumbs| {
            crumbs
                .iter()
                .filter_map(|crumb| {
                    let name = crumb.get("name").and_then(Value::as_str)?;
                    let origin = crumb
                        .get("origin")
                        .and_then(Value::as_str)
                        .unwrap_or("drive");
                    Some((name.to_string(), origin.to_string()))
                })
                .collect()
        })
        .unwrap_or_default();
    let session_id = file
        .get("sessionId")
        .and_then(Value::as_str)
        .map(str::to_string);

    // The status column's derivation (effectiveFileStatus + statusView):
    // folders and non-openable files show nothing; a FAILED operation whose
    // code says the file itself is unreadable shows the unopenable X;
    // everything else openable is ready, with the indexing sub-state when
    // the badge applies.
    let operations: Vec<(String, Option<String>)> = file
        .get("indexing")
        .and_then(|indexing| indexing.get("operations"))
        .and_then(Value::as_array)
        .map(|operations| {
            operations
                .iter()
                .filter(|operation| {
                    operation.get("operation").and_then(Value::as_str) == Some("ProcessChunksV2")
                })
                .filter_map(|operation| {
                    let status = operation.get("status").and_then(Value::as_str)?.to_string();
                    let message = operation
                        .get("message")
                        .and_then(Value::as_str)
                        .map(str::to_string);
                    Some((status, message))
                })
                .collect()
        })
        .unwrap_or_default();
    let indexed = file
        .get("indexing")
        .and_then(|indexing| indexing.get("memberships"))
        .and_then(Value::as_array)
        .map(|members| members.iter().any(|m| m.as_str() == Some("CHUNK_V2")))
        .unwrap_or(false);
    let (status, status_label) = search_row_status(&kind, &mime_type, &operations, indexed);

    Some(SearchRow {
        id,
        name,
        kind,
        mime_type,
        size,
        stamp,
        source_service,
        source_title,
        source_url,
        admin,
        download_kind,
        status,
        status_label,
        crumbs,
        session_id,
    })
}

/// The status column's kind + the hover card's primary label
/// (file-status-indicator.tsx's statusView over effectiveFileStatus).
fn search_row_status(
    kind: &str,
    mime_type: &str,
    operations: &[(String, Option<String>)],
    indexed: bool,
) -> (Option<&'static str>, &'static str) {
    if kind != "file" || !search_file_context_ready(kind, mime_type) {
        return (None, "");
    }
    let unopenable = operations.iter().any(|(status, message)| {
        status == "FAILED"
            && message
                .as_deref()
                .map(|message| message.contains("errorCode"))
                .unwrap_or(false)
    });
    if unopenable {
        return (Some("unopenable"), "Can't open");
    }
    if !search_shows_indexing_badge(kind, mime_type) {
        return (Some("ready"), "Ready to use");
    }
    let any_failed = operations.iter().any(|(status, _)| status == "FAILED");
    let any_running = operations
        .iter()
        .any(|(status, _)| status == "RUNNING" || status == "REQUESTED");
    let all_ready =
        !operations.is_empty() && operations.iter().all(|(status, _)| status == "READY");
    if all_ready || indexed {
        (Some("indexed"), "Indexed")
    } else if any_failed {
        (Some("failed"), "Couldn't index")
    } else if any_running {
        (Some("indexing"), "Indexing…")
    } else {
        (Some("not-indexed"), "Not indexed")
    }
}

/// The status dot's color (the shell's shared status-dot language, the
/// Drive slice's palette).
fn search_status_dot_color(status: Option<&str>) -> Option<Rgba> {
    match status {
        Some("ready") | Some("indexed") => Some(Rgba(34, 197, 94, 255)),
        Some(_) => Some(Rgba(148, 163, 184, 255)),
        None => None,
    }
}

// ── Global-search parity: taps, menus, and the native test surface ──────────
impl AppInteractions {
    /// The modifier-aware tap (React's ctrl/meta toggle and shift range;
    /// the Drive slice's shared lane — the glue dials it for modifier keys,
    /// which never participate in the double-tap detection).
    pub fn tap_with_modifiers(&mut self, x: f64, y: f64, ctrl: bool, shift: bool) -> TapOutcome {
        self.tap_dispatch(x, y, false, Some(TapModifiers { ctrl, shift }))
    }

    /// The double-tap lane (React's single-click-selects,
    /// double-click-opens): the glue detects the second tap of a
    /// double-click and dials this; the results rows OPEN on it the way the
    /// drive rows do.
    pub fn double_tap(&mut self, x: f64, y: f64) -> TapOutcome {
        self.tap_dispatch(x, y, true, None)
    }

    /// The search page's own tap regions (everything that is not a spec
    /// control). Returns None when the point touches nothing of the page —
    /// the caller's miss path continues.
    fn dispatch_search_tap(
        &mut self,
        x: f64,
        y: f64,
        is_double: bool,
        modifiers: Option<TapModifiers>,
    ) -> Option<TapOutcome> {
        if !self.search_screen || self.spec.name != "desktop" {
            return None;
        }
        // The open dropdowns route first: an option toggles (React's
        // keep-open rule); an outside tap closes and keeps dispatching (the
        // row-menu idiom). The Select's menu routes first of all — its
        // options navigate the drive area (React's onValueChange).
        if self.search_scope_menu_open {
            if let Some(option) = self.search_scope_option_at(x, y) {
                self.execute_search_scope_option(&option);
                return Some(self.outcome(1));
            }
            self.search_scope_menu_open = false;
            self.last_action = "search-scope-menu-close".to_string();
            // The closing tap keeps dispatching (React's outside click
            // reaches what was under it).
        }
        if self.search_type_menu_open
            || self.search_status_menu_open
            || self.search_bar_filters_open
        {
            if let Some(category) = self.search_menu_option_at(x, y) {
                let value = category.1;
                self.toggle_search_filter(category.0, &value);
                return Some(self.outcome(1));
            }
            self.search_type_menu_open = false;
            self.search_status_menu_open = false;
            self.search_bar_filters_open = false;
            self.last_action = "search-filter-menu-close".to_string();
            // The closing tap keeps dispatching (React's outside click
            // reaches what was under it).
        }
        // The typeahead's dropdown (React's listbox overlay): its rows take
        // the taps while it is open.
        if self.search_suggestions_open && !self.search_suggestions.is_empty() {
            let (bar_x, bar_y, bar_w, _) = SEARCH_BAR_RECT;
            let dropdown_top = bar_y + 32.0;
            let rows = self.search_suggestions.len().min(6) as f64;
            if y >= dropdown_top
                && y <= dropdown_top + rows * 44.0
                && x >= bar_x
                && x <= bar_x + bar_w
            {
                let index = ((y - dropdown_top) / 44.0).floor() as usize;
                if let Some(action) = self.open_search_suggestion(index) {
                    self.last_action = action;
                    return Some(self.outcome(1));
                }
                return Some(self.outcome(0));
            }
        }
        // The selection bar (React's FileSelectionBar) routes before the
        // header bar: it overlays the header's band while rows are selected.
        if self.search_selected_nonempty_or_confirming() {
            if let Some(outcome) = self.dispatch_search_bar_tap(x, y) {
                return Some(outcome);
            }
        }
        // The header bar's inline-end addon: the filters trigger, then the
        // magnifying-glass submit, then the field itself.
        let (bar_x, bar_y, bar_w, bar_h) = SEARCH_BAR_RECT;
        if y >= bar_y && y <= bar_y + bar_h && x >= bar_x && x <= bar_x + bar_w {
            if x >= SEARCH_BAR_SLIDERS_ZONE.0 && x <= SEARCH_BAR_SLIDERS_ZONE.1 {
                self.search_bar_filters_open = !self.search_bar_filters_open;
                self.search_type_menu_open = false;
                self.search_status_menu_open = false;
                self.last_action = if self.search_bar_filters_open {
                    "search-bar-filters-open".to_string()
                } else {
                    "search-bar-filters-close".to_string()
                };
                return Some(self.outcome(1));
            }
            if x >= SEARCH_BAR_SUBMIT_ZONE.0 && x <= SEARCH_BAR_SUBMIT_ZONE.1 {
                let action = self.submit_search_bar();
                self.last_action = action;
                return Some(self.outcome(1));
            }
            self.search_bar_open = true;
            self.search_suggestions_open = !self.search_query.trim().is_empty();
            self.last_action = "search-bar-open".to_string();
            return Some(self.outcome(1));
        }
        // Every non-bar region click blurs the bar (React's rule): the
        // suggestions close, the query stays.
        self.close_search_suggestions();
        // The integration Select's trigger: React's Select opens its
        // options; a CHANGE navigates the drive area (the option taps'
        // intents; the Drive screen consumes them after the merge).
        let (select_x, select_y, select_w, select_h) = SEARCH_SELECT_RECT;
        if x >= select_x && x <= select_x + select_w && y >= select_y && y <= select_y + select_h {
            self.search_scope_menu_open = !self.search_scope_menu_open;
            self.last_action = if self.search_scope_menu_open {
                "search-scope-menu-open".to_string()
            } else {
                "search-scope-menu-close".to_string()
            };
            return Some(self.outcome(1));
        }
        // The filter row's triggers and the Clear Filters control.
        let (type_x, type_y, type_w, type_h) = SEARCH_TYPE_TRIGGER;
        if x >= type_x && x <= type_x + type_w && y >= type_y && y <= type_y + type_h {
            self.search_type_menu_open = !self.search_type_menu_open;
            self.search_status_menu_open = false;
            self.last_action = if self.search_type_menu_open {
                "search-type-menu-open".to_string()
            } else {
                "search-type-menu-close".to_string()
            };
            return Some(self.outcome(1));
        }
        let (status_x, status_y, status_w, status_h) = SEARCH_STATUS_TRIGGER;
        if x >= status_x && x <= status_x + status_w && y >= status_y && y <= status_y + status_h {
            self.search_status_menu_open = !self.search_status_menu_open;
            self.search_type_menu_open = false;
            self.last_action = if self.search_status_menu_open {
                "search-status-menu-open".to_string()
            } else {
                "search-status-menu-close".to_string()
            };
            return Some(self.outcome(1));
        }
        if self.search_has_filters() {
            let (clear_x, clear_y, clear_w, clear_h) = SEARCH_CLEAR_FILTERS;
            if x >= clear_x && x <= clear_x + clear_w && y >= clear_y && y <= clear_y + clear_h {
                self.clear_search_filters();
                return Some(self.outcome(1));
            }
        }
        // The table's header checkbox (the select-all).
        if (SEARCH_TABLE_HEADER_Y..SEARCH_ROWS_TOP).contains(&y) {
            if (SEARCH_COL_CHECKBOX_X - 8.0..=SEARCH_COL_CHECKBOX_X + 24.0).contains(&x) {
                self.toggle_search_select_all();
                self.last_action = "search-select-all-toggle".to_string();
                return Some(self.outcome(1));
            }
            return None;
        }
        // The rows.
        if y >= SEARCH_ROWS_TOP {
            let row = ((y - SEARCH_ROWS_TOP) / SEARCH_ROW_PITCH).floor() as usize;
            if row >= self.search_rows.len() {
                return None;
            }
            return Some(self.dispatch_search_row_tap(row, x, is_double, modifiers));
        }
        None
    }

    /// Whether the selection bar's band is live (a selection, or its confirm
    /// step mid-flight).
    fn search_selected_nonempty_or_confirming(&self) -> bool {
        !self.search_selected.is_empty() || self.search_bar_confirm
    }

    fn search_has_filters(&self) -> bool {
        !self.search_file_types.is_empty() || !self.search_statuses.is_empty()
    }

    /// One results row's tap: React's checkbox is a pure toggle; the Source
    /// cell navigates the integration page; the name body selects
    /// (single-click), toggles (ctrl/meta), ranges (shift), and opens
    /// (double-click).
    fn dispatch_search_row_tap(
        &mut self,
        row: usize,
        x: f64,
        is_double: bool,
        modifiers: Option<TapModifiers>,
    ) -> TapOutcome {
        let hit = self.search_rows[row].clone();
        if x <= SEARCH_COL_NAME_ICON_X {
            // The checkbox column's pure toggle (React's stopPropagation'd
            // checkbox — the row's select/open never fires from it).
            self.toggle_search_row_selection(row, &hit.id);
            self.last_action = format!("search-checkbox-toggle:{}", hit.id);
            return self.outcome(1);
        }
        if x >= SEARCH_COL_ACTIONS_ZONE.0 && x <= SEARCH_COL_ACTIONS_ZONE.1 {
            if self.search_row_menu_options().is_empty() {
                return self.outcome(0);
            }
            self.search_row_menu = Some(SearchRowMenu {
                file_id: hit.id.clone(),
                anchor: (x, y_at_row(row)),
                confirming_delete: false,
            });
            self.last_action = "search-row-menu-open".to_string();
            return self.outcome(1);
        }
        if x >= SEARCH_COL_SOURCE_ZONE.0 && x <= SEARCH_COL_SOURCE_ZONE.1 {
            if let Some(service) = &hit.source_service {
                self.last_action = format!("search-source-open:{service}");
                return self.outcome(1);
            }
            return self.outcome(0);
        }
        // The name body.
        self.set_selection("search-row".to_string(), Value::from(row));
        match (is_double, modifiers) {
            (true, _) => {
                let action = self.publish_search_hit_open(&hit);
                self.last_action = action;
            }
            (false, Some(mods)) if mods.ctrl => {
                self.toggle_search_row_selection(row, &hit.id);
                self.last_action = format!("select-search-row:{row}");
            }
            (false, Some(mods)) if mods.shift => {
                self.range_search_selection(row);
                self.last_action = format!("select-search-row:{row}");
            }
            (false, _) => {
                self.plain_search_selection(row, &hit.id);
                self.last_action = format!("select-search-row:{row}");
            }
        }
        self.outcome(1)
    }

    /// React's useFileSelection, per rule:
    /// - plain: replace with the single file; the same row again clears;
    /// - ctrl/meta: toggle one in place (the anchor follows);
    /// - shift: the range from the anchor, unselectable rows skipped, the
    ///   anchor kept.
    fn plain_search_selection(&mut self, row: usize, id: &str) {
        if self.search_selected.len() == 1 && self.search_selected.contains(&id.to_string()) {
            self.search_selected.clear();
        } else {
            self.search_selected = vec![id.to_string()];
        }
        self.search_last_selected_index = Some(row);
    }

    fn toggle_search_row_selection(&mut self, row: usize, id: &str) {
        if let Some(position) = self
            .search_selected
            .iter()
            .position(|selected| selected == id)
        {
            self.search_selected.remove(position);
        } else {
            self.search_selected.push(id.to_string());
        }
        self.search_last_selected_index = Some(row);
    }

    fn range_search_selection(&mut self, row: usize) {
        let Some(anchor) = self.search_last_selected_index else {
            return;
        };
        let start = anchor.min(row);
        let end = anchor.max(row);
        for index in start..=end {
            if let Some(hit) = self.search_rows.get(index) {
                if hit.selectable() && !self.search_selected.contains(&hit.id) {
                    self.search_selected.push(hit.id.clone());
                }
            }
        }
    }

    /// The open filter menu's option under a point: (category, value). The
    /// Type and Status dropdowns list their options below their triggers;
    /// the bar's combined menu lists Status's section then Type's.
    fn search_menu_option_at(&self, x: f64, y: f64) -> Option<(&'static str, String)> {
        if self.search_type_menu_open {
            if let Some(value) = self.search_dropdown_option_at(SEARCH_TYPE_TRIGGER, x, y) {
                return Some(("fileTypes", value));
            }
        }
        if self.search_status_menu_open {
            if let Some(value) = self.search_status_option_at(SEARCH_STATUS_TRIGGER, x, y) {
                return Some(("statuses", value));
            }
        }
        if self.search_bar_filters_open {
            // React's bar menu: the Status submenu's rows first, then the
            // Type submenu's (the shell renders both sections flat).
            let bar_anchor = (
                SEARCH_BAR_RECT.0,
                SEARCH_BAR_RECT.1 + SEARCH_BAR_RECT.3,
                0.0,
                0.0,
            );
            if let Some(value) = self.search_status_option_at(bar_anchor, x, y) {
                return Some(("statuses", value));
            }
            let type_anchor = (
                SEARCH_BAR_RECT.0,
                SEARCH_BAR_RECT.1 + SEARCH_BAR_RECT.3 + 4.0 * MENU_ROW_HEIGHT,
                0.0,
                0.0,
            );
            if let Some(value) = self.search_dropdown_option_at(type_anchor, x, y) {
                return Some(("fileTypes", value));
            }
        }
        None
    }

    /// The Select's option rows below its trigger (React's SelectContent:
    /// min-w-[8rem] — the shell's menu width floor).
    fn search_scope_option_at(&self, x: f64, y: f64) -> Option<String> {
        let (sel_x, sel_y, sel_w, sel_h) = SEARCH_SELECT_RECT;
        let menu_width = sel_w.max(128.0);
        let menu_top = sel_y + sel_h + 4.0;
        if y < menu_top || x < sel_x || x > sel_x + menu_width {
            return None;
        }
        let index = ((y - menu_top) / MENU_ROW_HEIGHT).floor() as usize;
        self.search_scope_options().get(index).cloned()
    }

    /// The Type dropdown's option rows below their trigger (the fixed MIME
    /// list's capitalized names).
    fn search_dropdown_option_at(
        &self,
        trigger: (f64, f64, f64, f64),
        x: f64,
        y: f64,
    ) -> Option<String> {
        let menu_top = trigger.1 + trigger.3 + 4.0;
        if y < menu_top || x < trigger.0 || x > trigger.0 + 224.0 {
            return None;
        }
        let index = ((y - menu_top) / MENU_ROW_HEIGHT).floor() as usize;
        let mime = SEARCH_TYPE_MENU_MIMES.get(index)?;
        Some(search_capitalize(&search_mime_type_name(mime)))
    }

    /// The Status dropdown's option rows below their trigger.
    fn search_status_option_at(
        &self,
        trigger: (f64, f64, f64, f64),
        x: f64,
        y: f64,
    ) -> Option<String> {
        let menu_top = trigger.1 + trigger.3 + 4.0;
        if y < menu_top || x < trigger.0 || x > trigger.0 + 192.0 {
            return None;
        }
        let index = ((y - menu_top) / MENU_ROW_HEIGHT).floor() as usize;
        let (value, _) = SEARCH_STATUS_MENU.get(index)?;
        Some(value.to_string())
    }

    /// The open row menu's option under a point.
    fn search_row_menu_option_at(&self, x: f64, y: f64) -> Option<String> {
        let Some(menu) = &self.search_row_menu else {
            return None;
        };
        let (anchor_x, anchor_y) = menu.anchor;
        let options = self.search_row_menu_options();
        let menu_top = anchor_y + 6.0;
        if y < menu_top || x < anchor_x || x > anchor_x + 208.0 {
            return None;
        }
        let index = ((y - menu_top) / MENU_ROW_HEIGHT).floor() as usize;
        options.get(index).map(|(label, _)| label.clone())
    }
}

/// A row's own mid-line y (the tap dispatch's menu anchor).
fn y_at_row(row: usize) -> f64 {
    SEARCH_ROWS_TOP + row as f64 * SEARCH_ROW_PITCH + 22.0
}

// ── Global-search parity: the ui_state projection + the native shims ────────
impl AppInteractions {
    /// The /search page's published state (the bridge's lanes and the
    /// harnesses read it; the paint reads the same fields).
    fn search_state_json(&mut self) -> Value {
        let rows = self
            .search_rows
            .iter()
            .map(|row| {
                json!({
                    "id": row.id,
                    "name": row.name,
                    "kind": row.kind,
                    "mimeType": row.mime_type,
                    "size": row.size.map(search_format_file_size),
                    "stamp": row.stamp,
                    "source": row.source_title.clone().or_else(|| row.source_service.clone()),
                    "sourceService": row.source_service,
                    "sourceUrl": row.source_url,
                    "status": row.status,
                    "statusLabel": row.status_label,
                    "crumbs": row.crumbs.iter().map(|(name, origin)| json!({
                        "name": name,
                        "origin": origin,
                    })).collect::<Vec<_>>(),
                    "sessionId": row.session_id,
                    "isPersonalUploads": self
                        .personal_uploads_folder_id
                        .as_deref()
                        .map(|id| id == row.id)
                        .unwrap_or(false),
                    "selected": self.search_selected.iter().any(|id| id == &row.id),
                })
            })
            .collect::<Vec<_>>();
        let suggestions = self
            .search_suggestions
            .iter()
            .map(|row| {
                json!({
                    "id": row.id,
                    "name": row.name,
                    "kind": row.kind,
                    "mimeType": row.mime_type,
                    "sessionId": row.session_id,
                    "source": row.source_title.clone().or_else(|| row.source_service.clone()),
                    "crumbs": row.crumbs.iter().map(|(name, _)| name.clone()).collect::<Vec<_>>(),
                })
            })
            .collect::<Vec<_>>();
        let row_menu = match &self.search_row_menu {
            Some(menu) => {
                let options: Vec<Value> = self
                    .search_row_menu_options()
                    .into_iter()
                    .map(|(label, enabled)| json!({"label": label, "enabled": enabled}))
                    .collect();
                json!({
                    "fileId": menu.file_id,
                    "confirmingDelete": menu.confirming_delete,
                    "options": options,
                })
            }
            None => Value::Null,
        };
        json!({
            "query": self.search_query,
            "integrationSlug": self.search_integration_slug,
            "integrations": self
                .search_integrations
                .iter()
                .map(|integration| json!({"id": integration.id, "service": integration.service}))
                .collect::<Vec<_>>(),
            "scopeMenuOpen": self.search_scope_menu_open,
            "scopeMenuOptions": self.search_scope_options(),
            "barOpen": self.search_bar_open,
            "suggestionsOpen": self.search_suggestions_open,
            "suggestions": suggestions,
            "cursor": self.search_cursor,
            "fileTypes": self.search_file_types,
            "statuses": self.search_statuses,
            "barFileTypes": self.search_bar_file_types,
            "barStatuses": self.search_bar_statuses,
            "rows": rows,
            "selected": self.search_selected,
            "lastSelectedIndex": self.search_last_selected_index,
            "loading": self.search_loading,
            "loadingMore": self.search_loading_more,
            "hasMore": self.search_has_more,
            "offset": self.search_offset,
            "typeMenuOpen": self.search_type_menu_open,
            "typeMenuOptions": SEARCH_TYPE_MENU_MIMES
                .iter()
                .map(|mime| search_capitalize(&search_mime_type_name(mime)))
                .collect::<Vec<_>>(),
            "statusMenuOpen": self.search_status_menu_open,
            "statusMenuOptions": SEARCH_STATUS_MENU
                .iter()
                .map(|(value, label)| json!({"value": value, "label": label}))
                .collect::<Vec<_>>(),
            "barFiltersOpen": self.search_bar_filters_open,
            "selectAll": self.search_select_all_state(),
            "rowMenu": row_menu,
            "barConfirm": self.search_bar_confirm,
            "request": self.search_request.as_ref().map(|request| json!({
                "query": request.query,
                "fileTypes": request.file_types,
                "statuses": request.statuses,
                "integrationId": request.integration_id,
                "offset": request.offset,
                "append": request.append,
                "seq": request.seq,
            })),
            "suggestionsRequest": self.search_suggestions_request.as_ref().map(|request| json!({
                "query": request.query,
                "seq": request.seq,
            })),
            "openHit": match &self.search_open_hit {
                Some((id, kind, seq)) => json!({"id": id, "kind": kind, "seq": seq}),
                None => Value::Null,
            },
            "openSession": match &self.search_open_session {
                Some((session_id, seq)) => json!({"sessionId": session_id, "seq": seq}),
                None => Value::Null,
            },
            "rename": match &self.search_rename {
                Some(rename) => json!({"fileId": rename.file_id, "draft": rename.draft}),
                None => Value::Null,
            },
            "renameCommitted": match &self.search_rename_committed {
                Some((file_id, name)) => json!({"fileId": file_id, "name": name}),
                None => Value::Null,
            },
            "barSubmitted": match &self.search_bar_submitted {
                Some((query, seq)) => json!({"query": query, "seq": seq}),
                None => Value::Null,
            },
        })
    }

    /// The typeahead cursor mover with plain plumbing, for the native test
    /// surface.
    pub fn move_search_cursor_native(&mut self, delta: i64) -> bool {
        self.move_search_cursor(delta)
    }

    /// The modifier-aware tap with plain plumbing, for the native test
    /// surface.
    pub fn tap_with_modifiers_native(
        &mut self,
        x: f64,
        y: f64,
        ctrl: bool,
        shift: bool,
    ) -> TapOutcome {
        self.tap_with_modifiers(x, y, ctrl, shift)
    }

    /// The personal-uploads id setter with plain plumbing, for the native
    /// test surface.
    pub fn set_personal_uploads_folder_id_native(&mut self, id: &str) -> bool {
        self.set_personal_uploads_folder_id(id.to_string())
    }
}

/// The single selected row's id when it may download (React's
/// singleSelected + downloadTarget rules).
fn single_download_target(selected: &[String], rows: &[SearchRow]) -> Option<String> {
    if selected.len() != 1 {
        return None;
    }
    rows.iter()
        .find(|row| row.id == selected[0] && row.download_allowed())
        .map(|row| row.id.clone())
}

// ── Global-search parity: the /search page's paint ──────────────────────────
impl AppInteractions {
    /// The /search results page's overlay paint (React's SearchPageInner
    /// chrome mapped onto the main column; z >= Z_OVERLAY + SEARCH_Z_BASE).
    /// No Figma frames exist for the page — the chrome is React-derived.
    /// The type icons' glyphs ride the #447 icon lane; the icon slots paint
    /// as outlined squares (the interim labeled-controls rule).
    fn search_overlay_nodes(&mut self) -> Vec<SceneNode> {
        let mut nodes: Vec<SceneNode> = Vec::new();
        let z = |offset: i64| Z_OVERLAY + SEARCH_Z_BASE + offset;

        // ── the header bar (React's DriveHeaderBar on /search) ──
        nodes.push(text_node(
            "Drive",
            SEARCH_CONTENT_LEFT,
            SEARCH_TITLE_Y,
            14.0,
            COLOR_TEXT,
            z(1),
            None,
        ));
        // The integration Select's trigger (w-15): the "All" text span.
        let (sel_x, sel_y, sel_w, sel_h) = SEARCH_SELECT_RECT;
        nodes.push(rounded(
            sel_x,
            sel_y,
            sel_w,
            sel_h,
            8.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z(2),
        ));
        let select_label = self
            .search_integration_slug
            .as_deref()
            .and_then(search_integration_title)
            .unwrap_or("All");
        nodes.push(text_node(
            select_label,
            sel_x + 12.0,
            sel_y + 8.0,
            13.0,
            COLOR_TEXT,
            z(3),
            Some(sel_w - 16.0),
        ));
        // The FileSearchBar (h-8): the input, the filters trigger, the
        // magnifying-glass submit.
        let (bar_x, bar_y, bar_w, bar_h) = SEARCH_BAR_RECT;
        nodes.push(rounded(
            bar_x,
            bar_y,
            bar_w,
            bar_h,
            8.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z(2),
        ));
        let bar_text = if self.search_query.is_empty() {
            "Search".to_string()
        } else {
            self.search_query.clone()
        };
        let bar_text_color = if self.search_query.is_empty() {
            PLACEHOLDER_COLOR
        } else {
            COLOR_TEXT
        };
        nodes.push(text_node(
            &bar_text,
            bar_x + 12.0,
            bar_y + 8.0,
            13.0,
            bar_text_color,
            z(3),
            Some(280.0),
        ));
        if self.search_bar_open && self.search_query.is_empty() {
            // The focused empty field paints a caret.
            nodes.push(SceneNode::Rect {
                x: bar_x + 12.0,
                y: bar_y + 8.0,
                width: 2.0,
                height: 16.0,
                color_rgba: COLOR_TEXT,
                z_index: z(4),
            });
        }
        // The filters trigger's interim mark (the sliders glyph's stand-in:
        // three short bars).
        for offset in [0.0, 5.0, 10.0] {
            nodes.push(SceneNode::Rect {
                x: SEARCH_BAR_SLIDERS_ZONE.0 + 2.0,
                y: bar_y + 10.0 + offset,
                width: 18.0,
                height: 2.0,
                color_rgba: COLOR_MUTED,
                z_index: z(5),
            });
        }
        if !self.search_bar_file_types.is_empty() || !self.search_bar_statuses.is_empty() {
            // The trigger's count badge (both categories together, React's
            // getFilterCount on the bar's own state).
            let count = self.search_bar_file_types.len() + self.search_bar_statuses.len();
            nodes.push(rounded(
                SEARCH_BAR_SLIDERS_ZONE.0 + 22.0,
                bar_y + 4.0,
                16.0,
                16.0,
                8.0,
                COLOR_RING,
                Rgba::TRANSPARENT,
                0.0,
                z(5),
            ));
            nodes.push(text_node(
                &count.to_string(),
                SEARCH_BAR_SLIDERS_ZONE.0 + 27.0,
                bar_y + 7.0,
                10.0,
                COLOR_WHITE,
                z(6),
                None,
            ));
        }
        // The magnifying glass's interim mark: a circle outline + a handle.
        nodes.push(SceneNode::Circle {
            cx: SEARCH_BAR_SUBMIT_ZONE.0 + 12.0,
            cy: bar_y + 14.0,
            radius: 7.0,
            fill_rgba: Rgba::TRANSPARENT,
            stroke_rgba: COLOR_MUTED,
            stroke_width: 2.0,
            stroke_align: StrokeAlign::Inside,
            z_index: z(5),
        });
        nodes.push(SceneNode::Rect {
            x: SEARCH_BAR_SUBMIT_ZONE.0 + 18.0,
            y: bar_y + 19.0,
            width: 7.0,
            height: 2.0,
            color_rgba: COLOR_MUTED,
            z_index: z(5),
        });

        // ── the sticky "Search Results" h1 ──
        nodes.push(text_node(
            "Search Results",
            SEARCH_CONTENT_LEFT,
            SEARCH_RESULTS_TITLE_Y,
            16.0,
            COLOR_TEXT,
            z(10),
            None,
        ));

        // ── the filter row (only while a query or a filter is active) ──
        if self.search_runs() {
            self.paint_search_filter_row(&mut nodes, z(20));
            if self.search_has_filters() {
                let (cx, cy, cw, ch) = SEARCH_CLEAR_FILTERS;
                nodes.push(rounded(
                    cx,
                    cy,
                    cw,
                    ch,
                    8.0,
                    Rgba::TRANSPARENT,
                    Rgba::TRANSPARENT,
                    0.0,
                    z(21),
                ));
                nodes.push(text_node(
                    "Clear Filters",
                    cx + 24.0,
                    cy + 10.0,
                    12.0,
                    COLOR_MUTED,
                    z(22),
                    None,
                ));
            }
        }

        // ── the results table / the empty card ──
        if self.search_loading {
            self.paint_search_skeletons(&mut nodes, z(30));
        } else if self.search_rows.is_empty() {
            self.paint_search_empty_state(&mut nodes, z(30));
        } else {
            self.paint_search_table(&mut nodes, z(30));
            if self.search_has_more {
                self.paint_search_page_loader(&mut nodes, z(30));
            }
        }

        // ── the selection bar (React's FileSelectionBar overlay) ──
        if !self.search_selected.is_empty() {
            self.paint_search_selection_bar(&mut nodes, z(60));
        }

        // ── the open row menu ──
        if self.search_row_menu.is_some() {
            self.paint_search_row_menu(&mut nodes, z(70));
        }

        // ── the Select's open options (React's SelectContent) ──
        if self.search_scope_menu_open {
            let (sel_x, sel_y, sel_w, sel_h) = SEARCH_SELECT_RECT;
            let options = self.search_scope_options();
            let menu_width = sel_w.max(128.0);
            let height = options.len() as f64 * MENU_ROW_HEIGHT + 12.0;
            nodes.push(SceneNode::Shadow {
                x: sel_x,
                y: sel_y + sel_h + 4.0,
                width: menu_width,
                height,
                radius: 10.0,
                color_rgba: COLOR_SHADOW,
                offset_x: 0.0,
                offset_y: 6.0,
                blur_radius: 24.0,
                spread: 0.0,
                z_index: z(72),
            });
            nodes.push(rounded(
                sel_x,
                sel_y + sel_h + 4.0,
                menu_width,
                height,
                10.0,
                COLOR_WHITE,
                Rgba::TRANSPARENT,
                0.0,
                z(73),
            ));
            for (index, option) in options.iter().enumerate() {
                nodes.push(text_node(
                    option,
                    sel_x + 16.0,
                    sel_y + sel_h + 10.0 + index as f64 * MENU_ROW_HEIGHT + 7.0,
                    13.0,
                    COLOR_TEXT,
                    z(74),
                    Some(menu_width - 24.0),
                ));
            }
        }

        // ── the suggestions dropdown (React's listbox under the bar) ──
        if self.search_suggestions_open && !self.search_suggestions.is_empty() {
            self.paint_search_suggestions(&mut nodes, z(80));
        }

        // ── the row rename's edit card (the Round 7 idiom) ──
        if let Some(rename) = self.search_rename.clone() {
            if let Some(index) = self
                .search_rows
                .iter()
                .position(|row| row.id == rename.file_id)
            {
                let row_y = SEARCH_ROWS_TOP + index as f64 * SEARCH_ROW_PITCH;
                let (ex, ey, ew, eh) = (
                    SEARCH_COL_NAME_X - 4.0,
                    row_y + 2.0,
                    (SEARCH_COL_SOURCE_ZONE.0 - SEARCH_COL_NAME_X - 12.0).max(120.0),
                    32.0,
                );
                nodes.push(rounded(
                    ex,
                    ey,
                    ew,
                    eh,
                    6.0,
                    COLOR_WHITE,
                    COLOR_BORDER,
                    1.0,
                    z(90),
                ));
                nodes.push(text_node(
                    &rename.draft,
                    ex + 8.0,
                    ey + 8.0,
                    13.0,
                    COLOR_TEXT,
                    z(91),
                    Some(ew - 16.0),
                ));
                if self.search_bar_open {
                    let advance = self.measure_width(&rename.draft);
                    nodes.push(SceneNode::Rect {
                        x: ex + 8.0 + advance,
                        y: ey + 8.0,
                        width: 2.0,
                        height: 16.0,
                        color_rgba: COLOR_TEXT,
                        z_index: z(92),
                    });
                }
            }
        }

        nodes
    }

    fn paint_search_filter_row(&mut self, nodes: &mut Vec<SceneNode>, z: i64) {
        // The Type trigger (React's button: the icon, the label, the count
        // badge, the caret).
        let (tx, ty, tw, th) = SEARCH_TYPE_TRIGGER;
        nodes.push(rounded(
            tx,
            ty,
            tw,
            th,
            8.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z,
        ));
        nodes.push(text_node(
            "Type",
            tx + 14.0,
            ty + 10.0,
            13.0,
            COLOR_TEXT,
            z + 1,
            None,
        ));
        if !self.search_file_types.is_empty() {
            let count = self.search_file_types.len();
            nodes.push(rounded(
                tx + 52.0,
                ty + 10.0,
                16.0,
                16.0,
                8.0,
                COLOR_RING,
                Rgba::TRANSPARENT,
                0.0,
                z + 1,
            ));
            nodes.push(text_node(
                &count.to_string(),
                tx + 57.0,
                ty + 13.0,
                10.0,
                COLOR_WHITE,
                z + 2,
                None,
            ));
        }
        // The caret's interim mark (a small triangle reads as text).
        nodes.push(text_node(
            "▾",
            tx + tw - 20.0,
            ty + 10.0,
            12.0,
            COLOR_MUTED,
            z + 1,
            None,
        ));
        // The Status trigger.
        let (sx, sy, sw, sh) = SEARCH_STATUS_TRIGGER;
        nodes.push(rounded(
            sx,
            sy,
            sw,
            sh,
            8.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z,
        ));
        nodes.push(text_node(
            "Status",
            sx + 14.0,
            sy + 10.0,
            13.0,
            COLOR_TEXT,
            z + 1,
            None,
        ));
        if !self.search_statuses.is_empty() {
            let count = self.search_statuses.len();
            nodes.push(rounded(
                sx + 58.0,
                sy + 10.0,
                16.0,
                16.0,
                8.0,
                COLOR_RING,
                Rgba::TRANSPARENT,
                0.0,
                z + 1,
            ));
            nodes.push(text_node(
                &count.to_string(),
                sx + 63.0,
                sy + 13.0,
                10.0,
                COLOR_WHITE,
                z + 2,
                None,
            ));
        }
        nodes.push(text_node(
            "▾",
            sx + sw - 20.0,
            sy + 10.0,
            12.0,
            COLOR_MUTED,
            z + 1,
            None,
        ));
    }

    fn paint_search_table(&mut self, nodes: &mut Vec<SceneNode>, z: i64) {
        // The column headers (React's TableHead row, muted 13px).
        let header_y = SEARCH_TABLE_HEADER_Y + 8.0;
        // The select-all checkbox: React's boolean | 'indeterminate' state.
        let select_all = self.search_select_all_state();
        nodes.push(rounded(
            SEARCH_COL_CHECKBOX_X,
            SEARCH_TABLE_HEADER_Y + 12.0,
            16.0,
            16.0,
            4.0,
            if select_all == "all" {
                COLOR_RING
            } else {
                COLOR_WHITE
            },
            COLOR_RING,
            1.0,
            z,
        ));
        if select_all == "indeterminate" {
            nodes.push(SceneNode::Rect {
                x: SEARCH_COL_CHECKBOX_X + 3.0,
                y: SEARCH_TABLE_HEADER_Y + 19.0,
                width: 10.0,
                height: 2.0,
                color_rgba: COLOR_RING,
                z_index: z + 1,
            });
        }
        for (label, x) in [
            ("Name", SEARCH_COL_NAME_X),
            ("Source", SEARCH_COL_SOURCE_X),
            ("Last Updated", SEARCH_COL_STAMP_X),
            ("Size", SEARCH_COL_SIZE_X),
            ("Status", SEARCH_COL_STATUS_CX - 12.0),
        ] {
            nodes.push(text_node(
                label,
                x,
                header_y,
                13.0,
                COLOR_MUTED,
                z + 1,
                None,
            ));
        }
        // The rows.
        for (index, row) in self
            .search_rows
            .iter()
            .enumerate()
            .take(SEARCH_TABLE_CAPACITY)
        {
            let row_y = SEARCH_ROWS_TOP + index as f64 * SEARCH_ROW_PITCH;
            if self.search_selected.iter().any(|id| id == &row.id) {
                nodes.push(rounded(
                    SEARCH_PAGE_X,
                    row_y,
                    SEARCH_PAGE_RIGHT - SEARCH_PAGE_X,
                    SEARCH_ROW_PITCH,
                    6.0,
                    COLOR_ROW_FILL,
                    Rgba::TRANSPARENT,
                    0.0,
                    z,
                ));
            }
            // The checkbox.
            let checked = self.search_selected.iter().any(|id| id == &row.id);
            nodes.push(rounded(
                SEARCH_COL_CHECKBOX_X,
                row_y + 14.0,
                16.0,
                16.0,
                4.0,
                if checked { COLOR_RING } else { COLOR_WHITE },
                COLOR_RING,
                1.0,
                z + 1,
            ));
            // The icon slot (the glyph rides the #447 icon lane).
            nodes.push(rounded(
                SEARCH_COL_NAME_ICON_X,
                row_y + 12.0,
                20.0,
                20.0,
                4.0,
                Rgba::TRANSPARENT,
                COLOR_BORDER,
                1.0,
                z + 1,
            ));
            // The name (+ the trail under it).
            let name_width = SEARCH_COL_SOURCE_ZONE.0 - 16.0 - SEARCH_COL_NAME_X;
            nodes.push(text_node(
                &row.name,
                SEARCH_COL_NAME_X,
                row_y + 8.0,
                13.0,
                COLOR_TEXT,
                z + 2,
                Some(name_width),
            ));
            if !row.crumbs.is_empty() {
                nodes.push(text_node(
                    &search_crumbs_text(&row.crumbs),
                    SEARCH_COL_NAME_X,
                    row_y + 26.0,
                    11.0,
                    COLOR_MUTED,
                    z + 2,
                    Some(name_width),
                ));
            }
            // The Source column (React's IntegrationIcon + title).
            if let Some(source) = &row.source_title {
                nodes.push(text_node(
                    source,
                    SEARCH_COL_SOURCE_X,
                    row_y + 14.0,
                    13.0,
                    COLOR_MUTED,
                    z + 2,
                    Some(SEARCH_COL_SOURCE_ZONE.1 - SEARCH_COL_SOURCE_X - 8.0),
                ));
            }
            // Last Updated / Size.
            if !row.stamp.is_empty() {
                nodes.push(text_node(
                    &row.stamp,
                    SEARCH_COL_STAMP_X,
                    row_y + 14.0,
                    13.0,
                    COLOR_MUTED,
                    z + 2,
                    Some(200.0),
                ));
            }
            if let Some(size) = row.size {
                nodes.push(text_node(
                    &search_format_file_size(size),
                    SEARCH_COL_SIZE_X,
                    row_y + 14.0,
                    13.0,
                    COLOR_MUTED,
                    z + 2,
                    Some(96.0),
                ));
            }
            // The status dot (the shell's status-dot language).
            if let Some(color) = search_status_dot_color(row.status) {
                nodes.push(SceneNode::Circle {
                    cx: SEARCH_COL_STATUS_CX,
                    cy: row_y + 22.0,
                    radius: 5.0,
                    fill_rgba: color,
                    stroke_rgba: Rgba::TRANSPARENT,
                    stroke_width: 0.0,
                    stroke_align: StrokeAlign::Inside,
                    z_index: z + 2,
                });
            }
            // The actions' interim dots.
            for offset in [0.0, 6.0, 12.0] {
                nodes.push(SceneNode::Circle {
                    cx: SEARCH_COL_ACTIONS_ZONE.0 + 16.0 + offset,
                    cy: row_y + 22.0,
                    radius: 2.0,
                    fill_rgba: COLOR_MUTED,
                    stroke_rgba: Rgba::TRANSPARENT,
                    stroke_width: 0.0,
                    stroke_align: StrokeAlign::Inside,
                    z_index: z + 2,
                });
            }
        }
    }

    fn paint_search_skeletons(&mut self, nodes: &mut Vec<SceneNode>, z: i64) {
        // React's FileListRowSkeleton: the checkbox, the icon + name bar,
        // the source bars, the stamp, the size, the status, the actions —
        // pulse-filled placeholders (the shell paints the muted fill).
        let skeleton_fill = Rgba(229, 229, 224, 255);
        for index in 0..SEARCH_SKELETON_ROW_COUNT {
            let row_y = SEARCH_ROWS_TOP + index as f64 * SEARCH_ROW_PITCH;
            nodes.push(rounded(
                SEARCH_COL_CHECKBOX_X,
                row_y + 14.0,
                16.0,
                16.0,
                4.0,
                skeleton_fill,
                Rgba::TRANSPARENT,
                0.0,
                z,
            ));
            nodes.push(rounded(
                SEARCH_COL_NAME_ICON_X,
                row_y + 12.0,
                20.0,
                20.0,
                4.0,
                skeleton_fill,
                Rgba::TRANSPARENT,
                0.0,
                z,
            ));
            nodes.push(rounded(
                SEARCH_COL_NAME_X,
                row_y + 14.0,
                360.0,
                16.0,
                4.0,
                skeleton_fill,
                Rgba::TRANSPARENT,
                0.0,
                z,
            ));
            nodes.push(rounded(
                SEARCH_COL_SOURCE_X,
                row_y + 14.0,
                64.0,
                16.0,
                4.0,
                skeleton_fill,
                Rgba::TRANSPARENT,
                0.0,
                z,
            ));
            nodes.push(rounded(
                SEARCH_COL_STAMP_X,
                row_y + 14.0,
                128.0,
                16.0,
                4.0,
                skeleton_fill,
                Rgba::TRANSPARENT,
                0.0,
                z,
            ));
            nodes.push(rounded(
                SEARCH_COL_SIZE_X,
                row_y + 14.0,
                56.0,
                16.0,
                4.0,
                skeleton_fill,
                Rgba::TRANSPARENT,
                0.0,
                z,
            ));
            nodes.push(rounded(
                SEARCH_COL_STATUS_CX - 12.0,
                row_y + 14.0,
                24.0,
                16.0,
                4.0,
                skeleton_fill,
                Rgba::TRANSPARENT,
                0.0,
                z,
            ));
            nodes.push(rounded(
                SEARCH_COL_ACTIONS_ZONE.0 + 16.0,
                row_y + 10.0,
                32.0,
                24.0,
                4.0,
                skeleton_fill,
                Rgba::TRANSPARENT,
                0.0,
                z,
            ));
        }
    }

    fn paint_search_empty_state(&mut self, nodes: &mut Vec<SceneNode>, z: i64) {
        // React's SearchResultsTable empty card: the icon box, the
        // "No results found" heading, and the contextual message.
        let center_x = (SEARCH_PAGE_X + SEARCH_PAGE_RIGHT) / 2.0;
        nodes.push(rounded(
            center_x - 20.0,
            448.0,
            40.0,
            40.0,
            8.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z,
        ));
        nodes.push(text_node(
            "No results found",
            center_x - 70.0,
            508.0,
            18.0,
            COLOR_TEXT,
            z + 1,
            None,
        ));
        let message = if !self.search_query.is_empty() {
            format!(
                "No results found for {}. Try another search, or use search options to find a file by source, status, type and more.",
                self.search_query
            )
        } else if self.search_has_filters() {
            "No files match these filters. Try another type or status.".to_string()
        } else {
            "Enter a search or pick a type/status filter.".to_string()
        };
        nodes.push(text_node(
            &message,
            center_x - 288.0,
            540.0,
            13.0,
            COLOR_MUTED,
            z + 2,
            Some(576.0),
        ));
    }

    fn paint_search_page_loader(&mut self, nodes: &mut Vec<SceneNode>, z: i64) {
        // React's FileListPageLoader: a border-t row under the list; the
        // spinner while the next page loads, an empty spacer otherwise.
        let loader_y = SEARCH_ROWS_TOP + self.search_rows.len() as f64 * SEARCH_ROW_PITCH;
        if loader_y >= 1076.0 {
            return;
        }
        nodes.push(SceneNode::Rect {
            x: SEARCH_PAGE_X,
            y: loader_y + 2.0,
            width: SEARCH_PAGE_RIGHT - SEARCH_PAGE_X,
            height: 1.0,
            color_rgba: COLOR_BORDER,
            z_index: z,
        });
        if self.search_loading_more {
            nodes.push(text_node(
                "Loading more files...",
                (SEARCH_PAGE_X + SEARCH_PAGE_RIGHT) / 2.0 - 60.0,
                loader_y + 12.0,
                12.0,
                COLOR_MUTED,
                z + 1,
                None,
            ));
        }
    }

    fn paint_search_selection_bar(&mut self, nodes: &mut Vec<SceneNode>, z: i64) {
        // React's FileSelectionBar: the clear X, the count, Start session,
        // then the actions this slice executes (Download for a single row,
        // the delete's confirm step). The confirm step swaps the actions
        // for React's dialog's Cancel/Delete pair.
        let (bx, by, bw, bh) = SEARCH_SELECTION_BAR;
        nodes.push(rounded(
            bx,
            by,
            bw,
            bh,
            12.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z,
        ));
        if self.search_bar_confirm {
            nodes.push(text_node(
                "Cancel",
                bx + bw - 200.0,
                by + 16.0,
                13.0,
                COLOR_TEXT,
                z + 2,
                None,
            ));
            nodes.push(text_node(
                "Delete confirmed",
                bx + bw - 124.0,
                by + 16.0,
                13.0,
                COLOR_TEXT,
                z + 2,
                None,
            ));
            return;
        }
        let count = self.search_selected.len();
        nodes.push(text_node(
            &format!("{count} selected"),
            bx + 44.0,
            by + 16.0,
            13.0,
            COLOR_MUTED,
            z + 1,
            None,
        ));
        // Start session: hidden when a single session file is selected;
        // disabled while a multi-selection includes one (React's rules).
        let includes_session = self.search_selected.iter().any(|id| {
            self.search_rows
                .iter()
                .any(|row| &row.id == id && row.session_id.is_some())
        });
        let show_start = !(count == 1 && includes_session);
        let start_disabled = count > 1 && includes_session;
        if show_start {
            nodes.push(rounded(
                bx + bw - 372.0,
                by + 8.0,
                116.0,
                32.0,
                8.0,
                COLOR_WHITE,
                COLOR_BORDER,
                1.0,
                z + 1,
            ));
            nodes.push(text_node(
                "Start session",
                bx + bw - 356.0,
                by + 16.0,
                13.0,
                if start_disabled {
                    COLOR_MUTED
                } else {
                    COLOR_TEXT
                },
                z + 2,
                None,
            ));
        }
        // Download (a single selected row only, React's singleSelected rule)
        // and Delete (every selected item must allow it).
        if single_download_target(&self.search_selected, &self.search_rows).is_some() {
            nodes.push(text_node(
                "Download",
                bx + bw - 236.0,
                by + 16.0,
                13.0,
                COLOR_TEXT,
                z + 2,
                None,
            ));
        }
        if self.search_selection_deletable() {
            nodes.push(text_node(
                "Delete",
                bx + bw - 148.0,
                by + 16.0,
                13.0,
                COLOR_TEXT,
                z + 2,
                None,
            ));
        }
    }

    /// The selection bar's own taps (React's bar's controls): the clear X,
    /// Start session, Download, and the delete's confirm step.
    fn dispatch_search_bar_tap(&mut self, x: f64, y: f64) -> Option<TapOutcome> {
        if self.search_selected.is_empty() {
            return None;
        }
        let (bx, by, bw, bh) = SEARCH_SELECTION_BAR;
        if y < by || y > by + bh || x < bx || x > bx + bw {
            return None;
        }
        if self.search_bar_confirm {
            if x >= bx + bw - 200.0 && x <= bx + bw - 148.0 {
                self.search_bar_confirm = false;
                self.last_action = "search-bar-delete-cancel".to_string();
                return Some(self.outcome(1));
            }
            if x >= bx + bw - 124.0 {
                self.search_bar_confirm = false;
                self.last_action = "search-bar-delete-confirmed".to_string();
                return Some(self.outcome(1));
            }
            return Some(self.outcome(1));
        }
        // The clear X (React's Clear selection).
        if x <= bx + 48.0 {
            self.search_selected.clear();
            self.search_last_selected_index = None;
            self.last_action = "search-selection-clear".to_string();
            return Some(self.outcome(1));
        }
        let count = self.search_selected.len();
        let includes_session = self.search_selected.iter().any(|id| {
            self.search_rows
                .iter()
                .any(|row| &row.id == id && row.session_id.is_some())
        });
        // Start session (React's gating).
        if count > 0
            && !(count == 1 && includes_session)
            && x >= bx + bw - 372.0
            && x <= bx + bw - 256.0
        {
            let start_disabled = count > 1 && includes_session;
            if start_disabled {
                return Some(self.outcome(0));
            }
            let ids = self.search_selected.join(",");
            self.last_action = format!("search-bar-start-session:{ids}");
            return Some(self.outcome(1));
        }
        // Download (a single selected row only).
        if count == 1 {
            if let Some(id) = single_download_target(&self.search_selected, &self.search_rows) {
                if x >= bx + bw - 236.0 && x <= bx + bw - 172.0 {
                    self.last_action = format!("search-bar-download:{id}");
                    return Some(self.outcome(1));
                }
            }
        }
        // Delete (the confirm step).
        if self.search_selection_deletable() && x >= bx + bw - 148.0 && x <= bx + bw - 84.0 {
            self.search_bar_confirm = true;
            self.last_action = "search-bar-delete-open".to_string();
            return Some(self.outcome(1));
        }
        Some(self.outcome(1))
    }

    /// React's delete gating for the selection: every item must allow it
    /// (the every-item policy), which means admin + upload-owned here.
    fn search_selection_deletable(&self) -> bool {
        !self.search_selected.is_empty()
            && self.search_selected.iter().all(|id| {
                self.search_rows
                    .iter()
                    .find(|row| &row.id == id)
                    .map(|row| row.manageable(&self.personal_uploads_folder_id))
                    .unwrap_or(false)
            })
    }

    fn paint_search_row_menu(&mut self, nodes: &mut Vec<SceneNode>, z: i64) {
        let Some(menu) = &self.search_row_menu else {
            return;
        };
        let (anchor_x, anchor_y) = menu.anchor;
        let options = self.search_row_menu_options();
        let height = options.len() as f64 * MENU_ROW_HEIGHT + 12.0;
        nodes.push(SceneNode::Shadow {
            x: anchor_x,
            y: anchor_y + 6.0,
            width: 208.0,
            height,
            radius: 10.0,
            color_rgba: COLOR_SHADOW,
            offset_x: 0.0,
            offset_y: 6.0,
            blur_radius: 24.0,
            spread: 0.0,
            z_index: z,
        });
        nodes.push(rounded(
            anchor_x,
            anchor_y + 6.0,
            208.0,
            height,
            10.0,
            COLOR_WHITE,
            Rgba::TRANSPARENT,
            0.0,
            z + 1,
        ));
        for (index, (label, enabled)) in options.iter().enumerate() {
            let oy = anchor_y + 12.0 + index as f64 * MENU_ROW_HEIGHT;
            let color = if *enabled { COLOR_TEXT } else { COLOR_MUTED };
            nodes.push(text_node(
                label,
                anchor_x + 16.0,
                oy + 7.0,
                13.0,
                color,
                z + 2,
                Some(176.0),
            ));
        }
    }

    fn paint_search_suggestions(&mut self, nodes: &mut Vec<SceneNode>, z: i64) {
        // React's listbox under the bar (max-h 300px): each row's icon, the
        // name, and the Drive > source > trail line; the keyboard
        // highlight's bg-accent fill.
        let (bar_x, bar_y, bar_w, _) = SEARCH_BAR_RECT;
        let count = self.search_suggestions.len().min(6);
        let height = count as f64 * 44.0;
        nodes.push(rounded(
            bar_x,
            bar_y + 32.0,
            bar_w,
            height,
            0.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z,
        ));
        for index in 0..count {
            let row = &self.search_suggestions[index];
            let row_y = bar_y + 32.0 + index as f64 * 44.0;
            if self.search_cursor == Some(index) {
                nodes.push(rounded(
                    bar_x + 1.0,
                    row_y + 1.0,
                    bar_w - 2.0,
                    42.0,
                    0.0,
                    Rgba(240, 240, 235, 255),
                    Rgba::TRANSPARENT,
                    0.0,
                    z + 1,
                ));
            }
            nodes.push(rounded(
                bar_x + 12.0,
                row_y + 12.0,
                20.0,
                20.0,
                4.0,
                Rgba::TRANSPARENT,
                COLOR_BORDER,
                1.0,
                z + 2,
            ));
            nodes.push(text_node(
                &row.name,
                bar_x + 42.0,
                row_y + 8.0,
                13.0,
                COLOR_TEXT,
                z + 2,
                Some(bar_w - 60.0),
            ));
            let mut trail = vec!["Drive".to_string()];
            if let Some(source) = &row.source_title {
                trail.push(source.clone());
            }
            for (name, _) in row.crumbs.iter().take(3) {
                trail.push(name.clone());
            }
            nodes.push(text_node(
                &trail.join("  ›  "),
                bar_x + 42.0,
                row_y + 26.0,
                11.0,
                COLOR_MUTED,
                z + 2,
                Some(bar_w - 60.0),
            ));
        }
    }
}

/// The trail's painted text: React's crumb trail with separators, >3 crumbs
/// collapsed to the first, an ellipsis, and the last two.
fn search_crumbs_text(crumbs: &[(String, String)]) -> String {
    let names: Vec<String> = crumbs.iter().map(|(name, _)| name.clone()).collect();
    if names.len() > 3 {
        let mut parts = vec![names[0].clone(), "…".to_string()];
        parts.extend(names.iter().skip(names.len() - 2).cloned());
        parts.join("  ›  ")
    } else {
        names.join("  ›  ")
    }
}

impl SearchRow {
    /// The download capability's allowed/connect kinds (downloadOffered).
    fn download_allowed(&self) -> bool {
        self.download_kind
            .as_deref()
            .map(|kind| kind == "allowed" || kind == "connect")
            .unwrap_or(false)
    }

    /// The manage block (getFileCapabilities): integration-owned files and
    /// the personal uploads root take no manage actions; otherwise the row
    /// needs ADMIN.
    fn manageable(&self, personal_uploads_folder_id: &Option<String>) -> bool {
        let is_integration_owned = self
            .source_service
            .as_deref()
            .map(|service| service != "upload")
            .unwrap_or(false);
        let is_uploads_root = personal_uploads_folder_id
            .as_deref()
            .map(|id| id == self.id)
            .unwrap_or(false);
        !is_integration_owned && !is_uploads_root && self.admin
    }
}
