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
/// React's primary button (packages/components globals.css: --primary =
/// teal-500 oklch(64.6% 0.059 171) -> sRGB (105,154,137); foreground
/// white). The visual-first rule: the shell paints React's own tokens,
/// not invented ones.
const COLOR_PRIMARY: Rgba = Rgba(105, 154, 137, 255);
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
    /// Projects slice 4: the projects list's always-visible search input
    /// (React's toolbar input; taps focus it, typing filters the rows).
    ProjectsSearch,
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
    // Projects slice 3: NO mobile hero CTA — the compiled mobile welcome
    // band (316..356) holds the headline alone; React's mobile CTA needs
    // the real mobile hero frame to place.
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
    // Projects slice 3: the empty-projects hero's CTA (the React empty
    // state's button). Its paint defines its region; it is active only
    // while the hero owns the main column.
    Control {
        id: "projects-hero-cta",
        kind: Kind::Item,
        x: 836.0,
        y: 454.0,
        w: 140.0,
        h: 32.0,
        in_card: false,
        main_column: true,
    },
    // Projects slice 4: the list's search input (React's toolbar: px-6
    // inset, h-9, max-w-sm). Active only while the list owns the region.
    Control {
        id: "projects-search",
        kind: Kind::ProjectsSearch,
        x: 280.0,
        y: 64.0,
        w: 384.0,
        h: 36.0,
        in_card: false,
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
    /// Projects slice 1: the scanned projects rows (the bridge's
    /// getProjectsPageData() output), scanned order.
    projects: Vec<ProjectRow>,
    /// Projects slice 1: the shell's screen — the home-pill's Projects
    /// destination opens the projects area (list, then a project's
    /// detail); Home and a new session return to the chat surface. State
    /// first; the paint follows (desktop first, like the sessions rows).
    projects_screen: bool,
    /// Projects slice 1: the tapped project row's project id (the detail
    /// surface's affordance) — cleared when a fresh scan drops it.
    selected_project: Option<String>,
    /// Projects slice 1: the adopted project detail — Some while the
    /// detail sub-screen is open (the screen opens when its data lands).
    project_detail: Option<ProjectDetail>,
    /// Projects slice 1: the open project-create capture's draft (an input
    /// context, mirroring the inline rename — the composer owns the
    /// keystrokes while it is open).
    project_create: Option<String>,
    /// Projects slice 2: the tapped project-session row's session id (the
    /// bridge's open-session affordance) — cleared when the detail
    /// re-adopts fresh data.
    selected_project_session: Option<String>,
    /// Projects slice 1: the last committed project name (one-shot,
    /// consumed by the next submit; the glue creates the project and
    /// refetches the list).
    project_create_committed: Option<String>,
    /// Projects slice 4: the projects list's search query (React's input
    /// value) and its focus. The query persists across an outside tap
    /// (React keeps the input's value on blur) and resets when the screen
    /// is left (React unmounts the input).
    projects_search: String,
    projects_search_focus: bool,
    /// Compose-transient: the compiled region-label donor (desktop only —
    /// the "Past sessions" label node the projects list re-weaves while
    /// its screen owns the region).
    region_label_donor: Option<SceneNode>,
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
        if self.project_create.is_some() {
            self.cancel_project_create();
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
        for (index, control) in self.spec.controls.iter().enumerate() {
            if !self.control_active(index) || !self.contains(control, x, y) {
                continue;
            }
            // Tapping anywhere that is not the search control itself
            // dismisses the open search field (real-app behavior). The
            // control hit itself reports executed=1, which re-presents.
            // Projects slice 4: the projects search's FOCUS drops the same
            // way; its query stays (React keeps the input's value).
            if self.projects_search_focus && control.id != "projects-search" {
                self.projects_search_focus = false;
            }
            if self.search_open && control.id != "sidebar-search" {
                self.search_open = false;
                self.search = None;
            }
            self.dispatch(index, x, y);
            return self.outcome(1);
        }
        // A complete miss dismisses the open search field too.
        if self.projects_search_focus {
            self.projects_search_focus = false;
        }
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
        } else if self.project_create.is_some() {
            let draft = self.project_create.get_or_insert_with(String::new);
            draft.push_str(&text);
            self.last_action = "project-create-type".to_string();
        } else if self.projects_search_focus {
            self.projects_search.push_str(&text);
            self.last_action = "projects-search-type".to_string();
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
        } else if self.project_create.is_some() {
            self.project_create = Some(text);
            self.last_action = "project-create-type".to_string();
        } else if self.projects_search_focus {
            self.projects_search = text;
            self.last_action = "projects-search-type".to_string();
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
        // Projects slice 1: the previous project-create commit is consumed
        // by the next submit (one-shot semantics for the glue's observer).
        self.project_create_committed.take();
        // Projects slice 1: an open project-create owns Enter the same way
        // — the commit (an empty draft cancels, the rename's own rule),
        // never a send.
        if let Some(draft) = self.project_create.take() {
            let name = draft.trim().to_string();
            if name.is_empty() {
                // An empty draft cancels — a blank name never commits.
                self.focus = false;
                self.last_action = "project-create-cancel".to_string();
                return self.outcome(1);
            }
            self.project_create_committed = Some(name);
            self.focus = false;
            self.last_action = "project-create-commit".to_string();
            return self.outcome(1);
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
        if self.project_create.is_some() {
            self.cancel_project_create();
            return self.outcome(1);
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

    /// Cancel the open project-create capture (Escape / blur / a tap away
    /// / an empty commit). Nothing is created; the commit observable stays
    /// null. A no-op when nothing captures.
    pub fn cancel_project_create(&mut self) -> TapOutcome {
        if self.project_create.take().is_none() {
            return self.outcome(0);
        }
        self.focus = false;
        self.last_action = "project-create-cancel".to_string();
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
        } else if self.project_create.is_some() {
            Value::from("project-create")
        } else if self.projects_search_focus {
            Value::from("projects-search")
        } else {
            self.focus.then_some("composer").into()
        };
        let state = json!({
            "frame": self.spec.name,
            // Projects slice 1: the shell's screen — the projects area's
            // destination owns the surface while it is open.
            "screen": if self.project_detail.is_some() {
                "project-detail"
            } else if self.projects_screen {
                "projects"
            } else {
                "chat"
            },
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
            // Projects slice 1: the scanned projects rows (the compact
            // row's name + relative stamp render; the rest publishes for
            // the detail surface).
            "projects": self
                .projects
                .iter()
                .map(|p| {
                    let visible = self.project_is_visible(p);
                    let mut row = json!({
                        "id": p.id,
                        "name": p.name,
                        "updatedStamp": p.updated_stamp,
                        "memberCount": p.member_count,
                        "visible": visible,
                    });
                    if let Some(description) = &p.description {
                        row["description"] = Value::from(description.clone());
                    }
                    if let Some(number) = &p.project_number {
                        row["projectNumber"] = Value::from(number.clone());
                    }
                    if let Some(updated_at) = &p.updated_at {
                        row["updatedAt"] = Value::from(updated_at.clone());
                    }
                    if let Some(integration) = &p.integration {
                        row["integration"] = Value::from(integration.clone());
                    }
                    row
                })
                .collect::<Vec<_>>(),
            // Projects slice 4: the list's search query (React's input
            // value).
            "projectsQuery": self.projects_search,
            // Projects slice 1: the tapped project row's id (the detail
            // surface's affordance).
            "selectedProjectId": self.selected_project,
            // Projects slice 1: the open project-create capture (an input
            // context) and its one-shot commit observable.
            "projectCreate": match &self.project_create {
                Some(draft) => json!({ "draft": draft }),
                None => Value::Null,
            },
            "projectCreateCommitted": match &self.project_create_committed {
                Some(name) => Value::from(name.clone()),
                None => Value::Null,
            },
            // Projects slice 2: the tapped project-session row's id (the
            // bridge's open-session affordance).
            "selectedProjectSessionId": self.selected_project_session,
            // Projects slice 1: the adopted project detail (null until the
            // detail's data lands).
            "projectDetail": match &self.project_detail {
                Some(detail) => json!({
                    "id": self.selected_project,
                    "sessions": detail
                        .sessions
                        .iter()
                        .map(|s| json!({
                            "id": s.id,
                            "title": s.title,
                            "updatedStamp": s.updated_stamp,
                        }))
                        .collect::<Vec<_>>(),
                }),
                None => Value::Null,
            },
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

    /// Projects slice 1: adopt the scanned projects rows (the bridge's
    /// getProjectsPageData() output). The relative-updated stamp computes
    /// at adopt time against the caller's now (the sessions data layer's
    /// rule). Returns the renderable row count.
    pub fn apply_projects_page_data(
        &mut self,
        projects_json: String,
        now_ms: f64,
    ) -> Result<u32, JsValue> {
        self.apply_projects_page_data_core(&projects_json, now_ms)
            .map_err(|err| JsValue::from_str(&err))
    }

    /// Projects slice 5: open a project's detail by id (the bridge's
    /// post-create redirect: the created project opens the way a tapped
    /// row does). Succeeds only when the scanned list carries the id —
    /// the shell never invents a project surface for an unknown id.
    /// Returns whether the selection moved.
    pub fn open_project_detail(&mut self, project_id: String) -> bool {
        let id = project_id.trim().to_string();
        if id.is_empty() || !self.projects.iter().any(|p| p.id == id) {
            return false;
        }
        self.selected_project = Some(id);
        self.project_detail = None;
        true
    }

    /// Projects slice 1: adopt one project's detail (the bridge's
    /// getProjectSessions(projectId) output). The detail screen opens when
    /// its data lands — the same data-driven transition the tag detail
    /// rides. Returns the painted session count.
    pub fn apply_project_detail(
        &mut self,
        detail_json: String,
        now_ms: f64,
    ) -> Result<u32, JsValue> {
        self.apply_project_detail_core(&detail_json, now_ms)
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
        // Projects slice 1: the projects area owns the compiled row region
        // while its screen is open with rows loaded (desktop) — the
        // sessions rows yield, and the region's label weaves the section's
        // truth. The capture runs for the owning data (the donors are the
        // compiled rows themselves).
        let projects_list_owns = self.projects_screen
            && self.project_detail.is_none()
            && !self.projects.is_empty()
            && self.spec.name == "desktop";
        let project_detail_owns =
            self.projects_screen && self.project_detail.is_some() && self.spec.name == "desktop";
        // Projects slice 3: the empty scan's hero owns the MAIN column
        // (the React empty state) — the sidebar keeps its compiled rows.
        let projects_hero_owns =
            self.projects_screen && self.project_detail.is_none() && self.projects.is_empty();
        // The hero's headline weaves through the compiled welcome donor,
        // so the welcome is captured for the hero exactly as the greeting
        // captures it.
        let weave_hero = projects_hero_owns;
        let projects_area_owns_rows = projects_list_owns || project_detail_owns;
        let replace_sessions =
            !self.projects_screen && !self.sessions.is_empty() && self.spec.name == "desktop";
        let replace_rows = replace_sessions || projects_area_owns_rows;
        let input_rect = self
            .spec
            .controls
            .iter()
            .find(|c| matches!(c.kind, Kind::Input))
            .map(|c| (c.x, c.y, c.w, c.h));

        // Phase 1 donor capture (before any masking): the compiled nodes
        // the real data renders through — the welcome text (either frame)
        // and, on desktop, the painted "Past sessions" row anchors.
        let greeting_donor = if weave_greeting || weave_hero {
            document
                .frame
                .nodes
                .iter()
                .find(|node| Self::is_welcome(node))
                .cloned()
        } else {
            None
        };
        let session_donors = if replace_rows {
            capture_session_donors(
                &document.frame.nodes,
                self.spec.sidebar_width,
                self.spec.height,
            )
        } else {
            None
        };
        // Projects slice 1: the region-label donor — the compiled section
        // label the projects list re-weaves while it owns the region
        // (captured here, compose-transient, instead of riding the shared
        // donors struct: the sessions region keeps its own label).
        let region_label_donor = if projects_area_owns_rows {
            capture_region_label_donor(&document.frame.nodes, self.spec.sidebar_width)
        } else {
            None
        };
        self.region_label_donor = region_label_donor.clone();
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
            // same style — only the text changes). The hero's headline
            // weaves through the same donor.
            if (weave_greeting || weave_hero)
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
            // Projects slice 1: while the projects area owns the region its
            // label weaves — the painted section label yields with the
            // rows it labels, and the overlay paints once.
            if projects_area_owns_rows
                && region_label_donor
                    .as_ref()
                    .is_some_and(|donor| same_node(node, donor))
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
            projects: Vec::new(),
            projects_screen: false,
            selected_project: None,
            project_detail: None,
            project_create: None,
            project_create_committed: None,
            selected_project_session: None,
            projects_search: String::new(),
            projects_search_focus: false,
            region_label_donor: None,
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

    /// The project detail parse with plain error text, for the native
    /// error-path tests.
    pub fn apply_project_detail_native(
        &mut self,
        detail_json: &str,
        now_ms: f64,
    ) -> Result<u32, String> {
        self.apply_project_detail_core(detail_json, now_ms)
    }

    /// The projects-page parse with plain error text, for the native
    /// error-path tests.
    pub fn apply_projects_page_data_native(
        &mut self,
        projects_json: &str,
        now_ms: f64,
    ) -> Result<u32, String> {
        self.apply_projects_page_data_core(projects_json, now_ms)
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
        // Projects slice 1: the region's truth follows its owner — while
        // the projects screen is open the compiled region answers project
        // taps, never session ones.
        if self.projects_screen {
            return None;
        }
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

    /// The portable core behind `apply_projects_page_data` (String errors).
    fn apply_projects_page_data_core(
        &mut self,
        projects_json: &str,
        now_ms: f64,
    ) -> Result<u32, String> {
        let parsed = parse_projects_page_data(projects_json)?;
        let count = parsed.len() as u32;
        self.projects = parsed
            .into_iter()
            .map(|row| ProjectRow {
                id: row.id,
                name: row.name,
                description: row.description,
                project_number: row.project_number,
                updated_stamp: row
                    .updated_at
                    .as_deref()
                    .map(|at| relative_time_from_ms(at, now_ms))
                    .unwrap_or_default(),
                updated_at: row.updated_at,
                integration: row.integration,
                member_count: row.member_count,
            })
            .collect();
        // The list is the truth: a fresh scan that drops the selected
        // project clears the selection and closes the detail (the tags
        // selection's own rule).
        if let Some(selected) = &self.selected_project {
            if !self.projects.iter().any(|p| &p.id == selected) {
                self.selected_project = None;
                self.project_detail = None;
            }
        }
        Ok(count)
    }

    /// The portable core behind `apply_project_detail` (String errors).
    fn apply_project_detail_core(&mut self, detail_json: &str, now_ms: f64) -> Result<u32, String> {
        let parsed = parse_project_detail(detail_json)?;
        let count = parsed.sessions.len() as u32;
        let source_all = parsed.source_all;
        self.selected_project_session = None;
        self.project_detail = Some(ProjectDetail {
            sessions: parsed
                .sessions
                .into_iter()
                .map(|row| ProjectSessionRow {
                    id: row.id,
                    title: row.title,
                    updated_stamp: row
                        .updated_at
                        .as_deref()
                        .map(|at| relative_time_from_ms(at, now_ms))
                        .unwrap_or_default(),
                })
                .collect(),
            source_all,
        });
        Ok(count)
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
        if control.id == "projects-search" {
            // Projects slice 4: the search input lives only while the
            // projects LIST owns its region (rows loaded, no detail).
            return self.projects_screen
                && self.project_detail.is_none()
                && !self.projects.is_empty()
                && self.spec.name == "desktop";
        }
        if control.id == "projects-hero-cta" {
            // Projects slice 3: the hero's CTA is live only while the
            // hero owns the main column — never at rest, never with rows
            // (desktop only; the mobile table carries no hero CTA).
            return self.spec.name == "desktop"
                && self.projects_screen
                && self.project_detail.is_none()
                && self.projects.is_empty();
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
        // Projects slice 1: the shell's screen navigation — the home-pill's
        // Projects destination opens the projects area, the same menu's
        // Home returns to the chat surface. State first; the paint follows.
        if id == "home-pill" && option == "Projects" {
            self.projects_screen = true;
            self.project_detail = None;
        }
        if id == "home-pill" && option == "Home" {
            self.projects_screen = false;
            self.project_detail = None;
            self.project_create = None;
            self.projects_search = String::new();
            self.projects_search_focus = false;
        }
        if id == "hamburger" && option == "New chat" {
            self.projects_screen = false;
            self.project_detail = None;
            self.project_create = None;
            self.projects_search = String::new();
            self.projects_search_focus = false;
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
            Kind::ProjectsSearch => {
                // Projects slice 4: the input focuses on tap; the query
                // persists across later outside taps (React keeps the
                // input's value on blur).
                self.projects_search_focus = true;
                self.last_action = "projects-search-focus".to_string();
            }
            Kind::Item => {
                self.set_selection(control.id.to_string(), Value::Bool(true));
                self.ring = Some(index);
                self.last_action = format!("select:{}", control.id);
                if control.id == "projects-hero-cta" {
                    // Projects slice 3: the hero's CTA opens the same
                    // name capture the list's trailing affordance opens.
                    if self.project_create.is_none() {
                        self.project_create = Some(String::new());
                        self.focus = true;
                        self.caret_on = true;
                    }
                    self.set_selection("project-create".to_string(), Value::Bool(true));
                    self.last_action = "project-create-intent".to_string();
                    return;
                }
                if control.id == "new-session" {
                    // Round 5 (core use): New Session unbinds the active
                    // session and clears the thread + status too.
                    self.begin_new_session();
                    // Projects slice 1: a new session navigates back into
                    // the chat surface, wherever the viewer was.
                    self.projects_screen = false;
                    self.project_detail = None;
                    self.project_create = None;
                    self.projects_search = String::new();
                    self.projects_search_focus = false;
                    self.text = String::new();
                    self.focus = true;
                }
            }
            Kind::Rows(pitch) => {
                let row = ((y - control.y) / pitch).floor() as i64;
                if y >= control.y && y <= control.y + control.h && row >= 0 {
                    if self.projects_screen && self.project_detail.is_some() {
                        // Projects slice 2: the detail's rows open their
                        // session the way React's project page does — the
                        // selection carries the session's id (the bridge's
                        // open-session affordance) and the shell returns
                        // to the chat surface (the session view). Slots
                        // beyond the loaded sessions are dead.
                        if let Some(session) = self
                            .project_detail
                            .as_ref()
                            .and_then(|d| d.sessions.get(row as usize))
                        {
                            let id = session.id.clone();
                            self.set_selection("project-session-row".to_string(), Value::from(row));
                            self.selected_project_session = Some(id);
                            // The shell returns to the chat surface (the
                            // session view) — React leaves the project
                            // page for the project's session page.
                            self.projects_screen = false;
                            self.project_detail = None;
                            self.last_action = format!("select-project-session:{row}");
                        }
                    } else if self.projects_screen {
                        // Projects slice 1: the projects LIST's rows select
                        // the tapped project — the selection carries the
                        // project's id (the detail surface's affordance).
                        // Slots beyond the loaded rows are dead.
                        let visible = self.visible_projects();
                        if row == visible.len() as i64 {
                            // The create affordance opens the name capture
                            // — the composer owns the keystrokes from here.
                            if self.project_create.is_none() {
                                self.project_create = Some(String::new());
                                self.focus = true;
                                self.caret_on = true;
                            }
                            self.set_selection("project-create".to_string(), Value::Bool(true));
                            self.last_action = "project-create-intent".to_string();
                        } else if let Some(project) = visible.get(row as usize) {
                            let id = project.id.clone();
                            self.set_selection("project-row".to_string(), Value::from(row));
                            self.selected_project = Some(id);
                            self.last_action = format!("select-project-row:{row}");
                        }
                    } else {
                        self.set_selection("past-row".to_string(), Value::from(row));
                        self.row = Some(row);
                        self.last_action = format!("select-row:{row}");
                    }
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

        // The composer mask + typed text / placeholder.
        if let Some(control) = self
            .spec
            .controls
            .iter()
            .find(|c| matches!(c.kind, Kind::Input))
        {
            if self.focus || !self.text.is_empty() {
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
        // The greeting yields while the projects hero owns the main
        // column (both weave through the same compiled welcome donor).
        let hero_owns_main =
            self.projects_screen && self.project_detail.is_none() && self.projects.is_empty();
        if let (Some(name), Some(donor)) = (self.greeting.clone(), self.greeting_donor.clone()) {
            if !name.is_empty() && !hero_owns_main {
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
        if let (Some(donors), false) = (
            self.session_donors.clone(),
            self.sessions.is_empty() || self.projects_screen,
        ) {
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

        // Projects slice 1: the projects LIST renders through the SAME
        // compiled sidebar donors — the region label weaves "Projects", and
        // each project paints its name in the title slot and its relative
        // updated stamp in the stamp slot (the React table's Name and
        // Last-updated columns). Mobile stays state-only (no compiled list
        // region), the same constraint the sessions data layer documents.
        let projects_list_owns = self.projects_screen
            && self.project_detail.is_none()
            && !self.projects.is_empty()
            && self.spec.name == "desktop";
        // Projects slice 4: the search input's chrome paints with the list
        // (React's always-visible toolbar input). The typed value paints
        // in the input's own foreground ink when present; the placeholder
        // rides React's muted-foreground ink otherwise.
        if projects_list_owns {
            let (sx, sy, sw, sh) = self
                .spec
                .controls
                .iter()
                .find(|c| c.id == "projects-search")
                .map(|c| (c.x, c.y, c.w, c.h))
                .unwrap_or((280.0, 64.0, 384.0, 36.0));
            nodes.push(rounded(
                sx,
                sy,
                sw,
                sh,
                8.0,
                COLOR_WHITE,
                Rgba(225, 225, 225, 255),
                1.0,
                Z_OVERLAY + 44,
            ));
            let query = self.projects_search.clone();
            if query.is_empty() {
                nodes.push(text_node(
                    "Search projects...",
                    sx + 36.0,
                    sy + 10.0,
                    14.0,
                    Rgba(130, 133, 131, 255),
                    Z_OVERLAY + 45,
                    Some(sw - 48.0),
                ));
            } else {
                nodes.push(text_node(
                    &query,
                    sx + 36.0,
                    sy + 10.0,
                    14.0,
                    COLOR_TEXT,
                    Z_OVERLAY + 45,
                    Some(sw - 48.0),
                ));
            }
        }
        if let (Some(donors), Some(label_donor), true) = (
            self.session_donors.clone(),
            self.region_label_donor.clone(),
            projects_list_owns,
        ) {
            nodes.push(clone_text_node(
                &label_donor,
                "Projects".to_string(),
                None,
                None,
                None,
                Z_OVERLAY + 40,
            ));
            // Owned clones: the paint's measure_width borrows self mutably
            // while the rows borrow it immutably.
            let visible: Vec<ProjectRow> = self.visible_projects().into_iter().cloned().collect();
            let rows_to_paint: Vec<(usize, ProjectRow)> = visible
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
            for (index, project) in rows_to_paint {
                let row_y = donors.first_title_y + index as f64 * donors.pitch;
                // Title: the donor's own style, real text, clamped before
                // the dot column.
                let max_title_width = Some((donors.dot_center.0 - 26.0).max(40.0));
                nodes.push(clone_text_node(
                    &donors.title,
                    project.name.clone(),
                    None,
                    Some(row_y),
                    max_title_width,
                    Z_OVERLAY + 41,
                ));
                // The React table's Last-updated column rides the compiled
                // stamp slot, right-aligned to the compiled edge. An empty
                // stamp paints nothing — absence stays absence.
                if !project.updated_stamp.is_empty() {
                    let stamp_width = self.measure_width(&project.updated_stamp).max(1.0);
                    nodes.push(clone_text_node(
                        &donors.stamp,
                        project.updated_stamp.clone(),
                        Some((stamp_right_x - stamp_width).max(18.0)),
                        Some(row_y),
                        None,
                        Z_OVERLAY + 42,
                    ));
                }
            }
            // The create affordance trails the VISIBLE rows — the React
            // list page puts creation in its header ("New project", the
            // plus icon) and the empty state carries the same CTA; the
            // compiled region renders it as the trailing row (the tags
            // list's own idiom). A query that filters everything out paints
            // React's empty-filter copy instead.
            let create_index = self.visible_projects().len();
            if create_index == 0 {
                // React's table's own empty-filter row, verbatim.
                nodes.push(clone_text_node(
                    &donors.title,
                    "No projects found.".to_string(),
                    None,
                    Some(donors.first_title_y),
                    Some((donors.dot_center.0 - 26.0).max(40.0)),
                    Z_OVERLAY + 41,
                ));
            } else if create_index < donors.capacity {
                let create_y = donors.first_title_y + create_index as f64 * donors.pitch;
                nodes.push(clone_text_node(
                    &donors.title,
                    "+ New project".to_string(),
                    None,
                    Some(create_y),
                    Some((donors.dot_center.0 - 26.0).max(40.0)),
                    Z_OVERLAY + 41,
                ));
            }
        }

        // Projects slice 1: the DETAIL screen — the region label weaves the
        // project's own name (the scanned list's row for the selection; the
        // list is the label's source of truth), and the project's sessions
        // render through the row donors (title in the title slot, the
        // relative updated stamp in the stamp slot — the React card's own
        // fields). An empty project paints the React empty-state copy for
        // the scope the shape painted from.
        let project_detail_owns =
            self.projects_screen && self.project_detail.is_some() && self.spec.name == "desktop";
        if let (Some(donors), Some(label_donor), Some(detail), true) = (
            self.session_donors.clone(),
            self.region_label_donor.clone(),
            self.project_detail.clone(),
            project_detail_owns,
        ) {
            let label = self
                .selected_project
                .as_ref()
                .and_then(|id| self.projects.iter().find(|p| &p.id == id))
                .map(|p| p.name.clone())
                .unwrap_or_else(|| "Projects".to_string());
            nodes.push(clone_text_node(
                &label_donor,
                label,
                None,
                None,
                None,
                Z_OVERLAY + 40,
            ));
            if detail.sessions.is_empty() {
                // React's ActivityFeed empty states, verbatim per tab.
                let empty = if detail.source_all {
                    "No sessions in this project yet."
                } else {
                    "No sessions yet. Start a conversation to get started."
                };
                nodes.push(clone_text_node(
                    &donors.title,
                    empty.to_string(),
                    None,
                    Some(donors.first_title_y),
                    Some((donors.dot_center.0 - 26.0).max(40.0)),
                    Z_OVERLAY + 41,
                ));
            } else {
                let rows_to_paint: Vec<(usize, ProjectSessionRow)> = detail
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
                for (index, session) in rows_to_paint {
                    let row_y = donors.first_title_y + index as f64 * donors.pitch;
                    nodes.push(clone_text_node(
                        &donors.title,
                        session.title.clone(),
                        None,
                        Some(row_y),
                        Some((donors.dot_center.0 - 26.0).max(40.0)),
                        Z_OVERLAY + 41,
                    ));
                    if !session.updated_stamp.is_empty() {
                        let stamp_width = self.measure_width(&session.updated_stamp).max(1.0);
                        nodes.push(clone_text_node(
                            &donors.stamp,
                            session.updated_stamp.clone(),
                            Some((stamp_right_x - stamp_width).max(18.0)),
                            Some(row_y),
                            None,
                            Z_OVERLAY + 42,
                        ));
                    }
                }
            }
        }

        // Projects slice 3: the empty-projects hero — the React empty
        // state's headline and CTA, woven through the compiled welcome
        // donor's own style (the main column's compiled headline; the same
        // weave the greeting rides). The CTA rides the donor's style too —
        // the compile defines no button style for this state, so the shell
        // presents the CTA as headline-styled text over its own hit rect
        // (a sensible visible state, not a claimed design fidelity). The
        // sidebar keeps its compiled rows the whole time.
        if let (Some(donor), true) = (self.greeting_donor.clone(), hero_owns_main) {
            if matches!(donor, SceneNode::Text { .. }) {
                nodes.push(clone_text_node(
                    &donor,
                    "Projects".to_string(),
                    None,
                    None,
                    None,
                    Z_OVERLAY + 40,
                ));
            }
            // The CTA paints as React's own button (the visual-first
            // rule): the default variant — teal-500 fill, white 14px
            // medium label, radius 8 (rounded-md), h-8 — at the control's
            // rect. Desktop only: the compiled mobile welcome band holds
            // the headline alone (the real mobile hero frame is the
            // follow-up).
            if self.spec.name == "desktop" {
                let (bx, by, bw, bh) = self
                    .spec
                    .controls
                    .iter()
                    .find(|c| c.id == "projects-hero-cta")
                    .map(|c| (c.x, c.y, c.w, c.h))
                    .unwrap_or((836.0, 454.0, 140.0, 32.0));
                nodes.push(rounded(
                    bx,
                    by,
                    bw,
                    bh,
                    8.0,
                    COLOR_PRIMARY,
                    Rgba::TRANSPARENT,
                    0.0,
                    Z_OVERLAY + 41,
                ));
                nodes.push(text_node(
                    "New project",
                    bx + 12.0,
                    by + 9.0,
                    14.0,
                    COLOR_WHITE,
                    Z_OVERLAY + 42,
                    Some(bw - 24.0),
                ));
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

// ── Projects slice 1: the scanned projects data layer ───────────────────────
// The /projects page server-renders the viewer's projects (ProjectsDataTable's
// `projects` prop; no list action exists). The bridge's getProjectsPageData()
// page scan rides the same normalized shape in: {id, name, description,
// projectNumber, createdAt, updatedAt, imageUrl, integration, members}. The
// compact compiled sidebar row renders the React table's NAME and LAST-UPDATED
// columns (title + stamp slots); description, number, integration, and the
// member stack's size publish for the detail surface.

/// One scanned project row: the list's renderable state.
#[derive(Clone)]
struct ProjectRow {
    id: String,
    name: String,
    description: Option<String>,
    project_number: Option<String>,
    updated_at: Option<String>,
    /// The relative-time stamp computed from `updated_at` at adopt time
    /// (the sessions data layer's own rule).
    updated_stamp: String,
    /// The integration slug (null = a native Nomic project).
    integration: Option<String>,
    member_count: usize,
}

fn parse_projects_page_data(json: &str) -> Result<Vec<ParsedProjectRow>, String> {
    let value: Value =
        serde_json::from_str(json).map_err(|err| format!("projects envelope: {err}"))?;
    let rows = value
        .as_array()
        .ok_or_else(|| "projects envelope: not an array".to_string())?;
    let parsed = rows
        .iter()
        .filter_map(|row| {
            let id = row.get("id").and_then(Value::as_str)?;
            if id.trim().is_empty() {
                return None;
            }
            let name = row.get("name").and_then(Value::as_str)?;
            if name.trim().is_empty() {
                return None;
            }
            let description = row
                .get("description")
                .and_then(Value::as_str)
                .filter(|d| !d.trim().is_empty())
                .map(str::to_string);
            let project_number = row
                .get("projectNumber")
                .and_then(Value::as_str)
                .filter(|n| !n.trim().is_empty())
                .map(str::to_string);
            let updated_at = row
                .get("updatedAt")
                .and_then(Value::as_str)
                .filter(|u| !u.trim().is_empty())
                .map(str::to_string);
            let integration = row
                .get("integration")
                .and_then(Value::as_str)
                .filter(|i| !i.trim().is_empty())
                .map(str::to_string);
            let member_count = row
                .get("members")
                .and_then(Value::as_array)
                .map(|members| members.len())
                .unwrap_or(0);
            Some(ParsedProjectRow {
                id: id.to_string(),
                name: name.to_string(),
                description,
                project_number,
                updated_at,
                integration,
                member_count,
            })
        })
        .collect();
    Ok(parsed)
}

/// The parse's intermediate row (before the relative stamp exists).
struct ParsedProjectRow {
    id: String,
    name: String,
    description: Option<String>,
    project_number: Option<String>,
    updated_at: Option<String>,
    integration: Option<String>,
    member_count: usize,
}

/// Projects slice 1: the compiled region-label donor — the painted
/// "Past sessions" section label the projects list re-weaves while its
/// screen owns the region (the donor carries the compiled label's own
/// style; only the text changes). None when the frame paints no such
/// label (mobile).
fn capture_region_label_donor(nodes: &[SceneNode], sidebar_width: f64) -> Option<SceneNode> {
    if sidebar_width <= 0.0 {
        return None;
    }
    nodes.iter().find_map(|node| match node {
        SceneNode::Text { text, x, .. }
            if text == PAST_SESSIONS_LABEL && *x >= 0.0 && *x < sidebar_width =>
        {
            Some(node.clone())
        }
        _ => None,
    })
}

// ── Projects slice 1: the project detail ────────────────────────────────────
// The detail lane's data is the project provider's own load shape
// ({allSessions, sessions} — the getProjectSessions action's output). The
// painted rows come from allSessions when the shape carries it (the React
// default tab when project sharing is enabled), else sessions.

/// One session in an open project's detail.
#[derive(Clone)]
struct ProjectSessionRow {
    id: String,
    title: String,
    updated_stamp: String,
}

/// The adopted detail: the open project's sessions and which scope the
/// shape painted from (the React tabs' empty copies differ per scope).
#[derive(Clone)]
struct ProjectDetail {
    sessions: Vec<ProjectSessionRow>,
    /// True when the shape carried allSessions (the React default tab
    /// when project sharing is enabled); false when it painted from the
    /// mine scope.
    source_all: bool,
}

fn parse_project_detail(json: &str) -> Result<ParsedProjectDetail, String> {
    let value: Value =
        serde_json::from_str(json).map_err(|err| format!("project detail envelope: {err}"))?;
    // The painted source: allSessions when the shape carries it as an
    // array (the React default tab when project sharing is on), else
    // sessions. Neither present (or neither an array) rejects — a shape
    // the action never produces is never invented into rows.
    let source_all = value
        .get("allSessions")
        .map(Value::is_array)
        .unwrap_or(false);
    let rows = value
        .get("allSessions")
        .filter(|v| v.is_array())
        .or_else(|| value.get("sessions").filter(|v| v.is_array()))
        .and_then(Value::as_array)
        .ok_or_else(|| "project detail envelope: no sessions array".to_string())?;
    let parsed = rows
        .iter()
        .filter_map(|row| {
            let id = row.get("id").and_then(Value::as_str)?;
            if id.trim().is_empty() {
                return None;
            }
            // The React card's own fallback: `session.title ||
            // 'Untitled conversation'`.
            let title = row
                .get("title")
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|t| !t.is_empty())
                .unwrap_or("Untitled conversation")
                .to_string();
            let updated_at = row
                .get("updatedAt")
                .and_then(Value::as_str)
                .filter(|u| !u.trim().is_empty())
                .map(str::to_string);
            Some(ParsedProjectSession {
                id: id.to_string(),
                title,
                updated_at,
            })
        })
        .collect();
    Ok(ParsedProjectDetail {
        sessions: parsed,
        source_all,
    })
}

struct ParsedProjectDetail {
    sessions: Vec<ParsedProjectSession>,
    source_all: bool,
}

struct ParsedProjectSession {
    id: String,
    title: String,
    updated_at: Option<String>,
}

// ── Projects slice 4: the list's search filter ──────────────────────────────
// React's /projects search matches a project's name OR its project number,
// case-insensitively; the matched rows are the table's visible ones.

impl AppInteractions {
    /// The projects rows the search leaves visible, in scanned order (an
    /// empty query is every row).
    fn visible_projects(&self) -> Vec<&ProjectRow> {
        let query = self.projects_search.to_lowercase();
        if query.is_empty() {
            return self.projects.iter().collect();
        }
        self.projects
            .iter()
            .filter(|p| {
                p.name.to_lowercase().contains(&query)
                    || p.project_number
                        .as_deref()
                        .map(|n| n.to_lowercase().contains(&query))
                        .unwrap_or(false)
            })
            .collect()
    }

    /// One row's search visibility (the published flag's source).
    fn project_is_visible(&self, row: &ProjectRow) -> bool {
        let query = self.projects_search.to_lowercase();
        if query.is_empty() {
            return true;
        }
        row.name.to_lowercase().contains(&query)
            || row
                .project_number
                .as_deref()
                .map(|n| n.to_lowercase().contains(&query))
                .unwrap_or(false)
    }
}
