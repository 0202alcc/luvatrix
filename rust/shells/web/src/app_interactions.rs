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

/// PDF viewer phase 3 (Lane A): one rendered page of the open document —
/// the render route's per-page result, passed through verbatim. The
/// statuses are the route's (`rendered` / `cached` / `error`); `url` rides
/// the rendered and cached rows, `desc` the errors. `raster` is the
/// decoded asset bound to the page (the bridge's asset-table entry; the
/// paint emits its image node and the placeholder yields).
#[derive(Clone)]
struct RenderedPage {
    page: u64,
    status: String,
    url: Option<String>,
    desc: Option<String>,
    raster: Option<PdfRaster>,
}

/// The decoded raster bound to a page: the synthetic asset id the
/// runtime's image nodes reference, the raster's pixel dimensions (the
/// aspect-fit's inputs), and the dpi it rendered at (the route's per-dpi
/// cache keys — the glue's lazy-render lane reads it to know which
/// pages already exist at the current zoom's sharpness).
#[derive(Clone)]
struct PdfRaster {
    asset_id: String,
    width: f64,
    height: f64,
    dpi: f64,
}

/// The producer contract's pending request: the file the Drive surface
/// asked to view, and the monotonic seq that makes a RE-TAP of the same
/// file distinguishable (a re-tap after a Close must retrigger the
/// fetch — a bare selection value could not).
#[derive(Clone)]
struct PdfRequest {
    file_id: String,
    seq: u32,
}

/// The pdf pane's inline edit contexts (the house input pattern — the
/// tags lane's Option A, mirroring the inline rename): the page-number
/// field and the zoom percent field. The draft belongs to the value it
/// was typed against (React's useDraftInput staleness rule: a value
/// that changes underneath drops the draft instead of committing over
/// it); Enter and blur COMMIT a changed draft through the field's own
/// validation, Escape cancels.
#[derive(Clone, Copy, PartialEq)]
enum PdfEditField {
    Page,
    Zoom,
}

#[derive(Clone)]
struct PdfEdit {
    field: PdfEditField,
    from: String,
    draft: String,
}

/// React's `parseInt(text, 10)`: an optional sign, then leading digits —
/// the parse stops at the first non-digit; no digits at all is NaN
/// (None).
fn parse_int_react(text: &str) -> Option<i64> {
    let trimmed = text.trim();
    let (sign, rest) = match trimmed.strip_prefix('-') {
        Some(rest) => (-1i64, rest),
        None => (1i64, trimmed.strip_prefix('+').unwrap_or(trimmed)),
    };
    let digits: String = rest.chars().take_while(char::is_ascii_digit).collect();
    if digits.is_empty() {
        return None;
    }
    digits.parse::<i64>().ok().map(|value| sign * value)
}

/// React's `parseFloat`: an optional sign, leading digits with an
/// optional fraction, an optional exponent — no leading number is NaN
/// (None).
fn parse_float_react(text: &str) -> Option<f64> {
    let trimmed = text.trim();
    let (sign, rest) = match trimmed.strip_prefix('-') {
        Some(rest) => (-1.0f64, rest),
        None => (1.0f64, trimmed.strip_prefix('+').unwrap_or(trimmed)),
    };
    let mut digits = String::new();
    let mut chars = rest.chars().peekable();
    while let Some(digit) = chars.peek().filter(|c| c.is_ascii_digit()) {
        digits.push(*digit);
        chars.next();
    }
    if chars.peek() == Some(&'.') {
        digits.push('.');
        chars.next();
        while let Some(digit) = chars.peek().filter(|c| c.is_ascii_digit()) {
            digits.push(*digit);
            chars.next();
        }
    }
    if digits.is_empty() || digits == "." {
        return None;
    }
    // The exponent, when present, must carry digits.
    if matches!(chars.peek(), Some('e') | Some('E')) {
        let mut exponent = String::new();
        exponent.push('e');
        chars.next();
        if matches!(chars.peek(), Some('+') | Some('-')) {
            exponent.push(chars.next().expect("peeked above"));
        }
        let mantissa_digits: String = chars.by_ref().take_while(|c| c.is_ascii_digit()).collect();
        if mantissa_digits.is_empty() {
            // A dangling exponent ("1e") stops the parse before it —
            // parseFloat reads the mantissa alone.
            return digits.parse::<f64>().ok().map(|value| sign * value);
        }
        exponent.push_str(&mantissa_digits);
        digits.push_str(&exponent);
    }
    digits.parse::<f64>().ok().map(|value| sign * value)
}

/// PDF viewer phase 3 (Lane A): the open PDF document — the file the
/// Drive surface named (fileId), the version the render route keys on
/// (fileVersionId), the page count the viewer paginates over, and the
/// permission view (`full` / `blur`) the route gates on. Rendered pages
/// upsert by page number: a zoom re-render replaces its page, untouched
/// pages stay. `open` is the data-driven surface state: the file-info
/// adopt IS the open intent, so the landing document opens the pages
/// screen (the producer decides what to view; the data decides when the
/// surface appears — the tag-detail pattern).
#[derive(Clone)]
struct PdfDocument {
    file_id: String,
    file_name: Option<String>,
    file_version_id: String,
    page_count: Option<u64>,
    view: Option<String>,
    open: bool,
    pages: Vec<RenderedPage>,
}

// ── PDF viewer phase 3 (Lane A): the pages panel ────────────────────────────
// Visual spec (Alec's standing rule: the default is whatever the React
// app does — escalate only when React has no answer). The React file
// viewer is a DOCKED SPLIT PANE (ResizablePanelGroup, bg-background,
// the tab strip closes it) — not a floating modal — so the pane is
// full-bleed over the covered area with square corners, and its chrome
// is FileViewerContainer's: a 36px header band (h-9, px-3) with the
// document's name as a 12px label at the left, the page indicator at
// the center, and the actions at the right; a border under the band;
// the page viewport starts pt-12 (48px) below the pane top. The React
// modal wrapper's own backdrop never came into play (there is none —
// the pane docks), so no escalation was needed.

/// The React pane's header band: h-9 (36px) with px-3 (12px) side
/// insets; its actions are size-sm (32px) controls 8px apart; the page
/// navigation's step buttons are the React ghost icons' size-7 (28px).
const PDF_HEADER_H: f64 = 36.0;
const PDF_HEADER_INSET: f64 = 12.0;
const PDF_ACTION_GAP: f64 = 8.0;
const PDF_NAV_BTN: f64 = 28.0;
const PDF_NAV_GAP: f64 = 4.0;
/// The viewport's top inset under the header (React's pt-12) and the
/// 16px side padding (px-4).
const PDF_VIEWPORT_TOP: f64 = 48.0;
const PDF_VIEWPORT_INSET: f64 = 16.0;
/// The continuous stack's gap between page cards (the WebViewer
/// continuous layout's inter-page margin).
const PDF_STACK_GAP: f64 = 24.0;

// ── the zoom (the React ZoomControls pill + the WebViewer step grid) ────────
/// WebViewer's default `zoomStepFactors`, verbatim: percentage points per
/// step, from each zoom percentage upward; zooming out uses the band
/// below the current percentage.
const PDF_ZOOM_STEPS: &[(f64, f64)] = &[
    (0.0, 7.5),
    (80.0, 25.0),
    (150.0, 50.0),
    (250.0, 100.0),
    (400.0, 200.0),
    (800.0, 400.0),
    (3200.0, 800.0),
    (6400.0, 1600.0),
];
/// The raster pipeline's zoom bounds: the route's dpi range (36–300)
/// over the 72dpi base — the vector viewer's WebViewer bounds do not
/// bind here, the RENDER route's do (documented deviation).
const PDF_ZOOM_MIN: f64 = 36.0 / 72.0;
const PDF_ZOOM_MAX: f64 = 300.0 / 72.0;
/// The zoom pill (the React ZoomControls): bottom-3 (12px above the
/// pane's bottom edge), centered in the pane; px-1 + py-1 with size-7
/// (28px) controls and the w-10 (40px) readout, gap-0.5 (2px).
const PDF_PILL_H: f64 = 36.0;
const PDF_PILL_BOTTOM: f64 = 12.0;
const PDF_PILL_PAD: f64 = 4.0;
const PDF_PILL_GAP: f64 = 2.0;
const PDF_ZOOM_BTN: f64 = 28.0;
const PDF_ZOOM_READOUT_W: f64 = 40.0;
/// The presets dropdown's caret-up trigger (the React size-5 ghost,
/// 20px) inside the pill, right of the readout.
const PDF_ZOOM_TRIGGER: f64 = 20.0;
/// The zoom menu's options, in paint order (the React dropdown's:
/// the fit modes, a separator, then the presets).
const PDF_ZOOM_MENU_OPTIONS: &[&str] = &[
    "Fit width",
    "Fit page",
    "50%",
    "75%",
    "100%",
    "125%",
    "150%",
    "200%",
    "400%",
];
const PDF_MENU_ROW_H: f64 = 29.0;
const PDF_MENU_W: f64 = 128.0;
/// Letter page aspect (width / height) until a page's own raster binds —
/// the placeholder card keeps a page's shape.
const PDF_PAGE_ASPECT: f64 = 612.0 / 792.0;
const PDF_PAGE_CARD_MAX_W: f64 = 560.0;
const PDF_LINK_W: f64 = 170.0;
const PDF_CLOSE_W: f64 = 88.0;
const PDF_BUTTON_H: f64 = 32.0;
const PDF_OPEN_VIEWER_LABEL: &str = "Open full viewer";
const PDF_CLOSE_LABEL: &str = "Close";

/// The open pages panel's geometry: the panel rect, the header's content
/// row, the two affordance rects, and the page navigation's step rects.
/// The paint and the tap hit-testing share this one layout; the page
/// cards come from the stack helper.
struct PdfLayout {
    panel: (f64, f64, f64, f64),
    link: (f64, f64, f64, f64),
    close: (f64, f64, f64, f64),
    prev: (f64, f64, f64, f64),
    next: (f64, f64, f64, f64),
    zoom_out: (f64, f64, f64, f64),
    zoom_trigger: (f64, f64, f64, f64),
    zoom_in: (f64, f64, f64, f64),
    page_readout: (f64, f64, f64, f64),
    zoom_readout: (f64, f64, f64, f64),
}

/// One stacked page card in frame coordinates: (page, x, y, width,
/// height), scroll-applied.
type PdfCards = Vec<(u64, f64, f64, f64, f64)>;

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
    /// PDF viewer phase 3 (Lane A): the open document and its rendered
    /// pages (None until a file-info adopt names one).
    pdf: Option<PdfDocument>,
    /// PDF viewer phase 3 (Lane A): the producer's pending request (the
    /// Drive file row's OPEN action — a double tap or the row menu's
    /// Open item under the strict React parity; a single tap selects and
    /// publishes nothing here). The landing document fulfills it.
    pdf_request: Option<PdfRequest>,
    /// The request seq's counter — monotonic for the state's lifetime,
    /// so a re-tap of the same file always reads as a new request.
    pdf_request_seq: u32,
    /// The open pane's scroll offset over the page stack (0 = the
    /// stack's top at the viewport top). React's viewer scrolls
    /// continuously; the offset persists across a Close/re-open of the
    /// same version (the restored view) and resets with the version.
    pdf_scroll: f64,
    /// The pane's zoom (1.0 = 100%), stepped on the WebViewer grid and
    /// clamped to the route's dpi bounds; the cards scale with it.
    pdf_zoom: f64,
    /// The horizontal pan offset (a zoom past fit-width opens the axis;
    /// the WebViewer pan).
    pdf_scroll_x: f64,
    /// The zoom presets menu (the React dropdown) open over the pill.
    pdf_menu_open: bool,
    /// The pane's inline edit (the page-number or the zoom percent
    /// field) — the house input context.
    pdf_edit: Option<PdfEdit>,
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
        // PDF phase 3 (Lane A): the open pages screen owns the area it
        // covers — its affordances dispatch, other covered taps are
        // swallowed (the covered composer must not focus through the
        // panel). Outside the panel (the desktop sidebar) the shell's
        // own controls keep working, like the React split view.
        if self.pdf.as_ref().is_some_and(|pdf| pdf.open) {
            if let Some(layout) = self.pdf_layout() {
                let (px, py, pw, ph) = layout.panel;
                if x >= px && x <= px + pw && y >= py && y <= py + ph {
                    let hits = |rect: (f64, f64, f64, f64)| {
                        let (rx, ry, rw, rh) = rect;
                        x >= rx && x <= rx + rw && y >= ry && y <= ry + rh
                    };
                    // The open zoom menu routes first: an option hit
                    // applies and closes; an outside tap closes (the
                    // house menus' dismissal), with a tap on the
                    // trigger absorbed (the toggle's close, never an
                    // instant reopen).
                    if self.pdf_menu_open {
                        let (mx, my, mw, mh) = self.pdf_menu_box(&layout);
                        if x >= mx && x <= mx + mw && y >= my && y <= my + mh {
                            let index = (((y - my) / PDF_MENU_ROW_H).floor() as usize)
                                .min(PDF_ZOOM_MENU_OPTIONS.len() - 1);
                            let option = PDF_ZOOM_MENU_OPTIONS[index].to_string();
                            self.pdf_menu_open = false;
                            if self.pdf_apply_zoom_option(&option) {
                                self.last_action = format!("pdf-zoom:{option}");
                                return self.outcome(1);
                            }
                            return self.outcome(0);
                        }
                        self.pdf_menu_open = false;
                        if hits(layout.zoom_trigger) {
                            return self.outcome(1);
                        }
                    } else if hits(layout.zoom_trigger) {
                        self.pdf_menu_open = true;
                        self.last_action = "pdf-zoom-menu-open".to_string();
                        return self.outcome(1);
                    }
                    // The readouts open their edit contexts (the house
                    // input pattern) when not already editing.
                    if self.pdf_edit.is_none() {
                        if hits(layout.page_readout) {
                            if self.open_pdf_edit_core(PdfEditField::Page) {
                                self.last_action = "pdf-edit-open".to_string();
                                return self.outcome(1);
                            }
                            return self.outcome(0);
                        }
                        if hits(layout.zoom_readout) {
                            if self.open_pdf_edit_core(PdfEditField::Zoom) {
                                self.last_action = "pdf-edit-open".to_string();
                                return self.outcome(1);
                            }
                            return self.outcome(0);
                        }
                    }
                    if hits(layout.link) {
                        let file_id = self
                            .pdf
                            .as_ref()
                            .expect("layout implies the document")
                            .file_id
                            .clone();
                        self.set_selection("pdf-open-full".to_string(), Value::from(file_id));
                        self.last_action = "pdf-open-full".to_string();
                        return self.outcome(1);
                    }
                    if hits(layout.close) {
                        return self.close_pdf();
                    }
                    if hits(layout.prev) {
                        return self.pdf_step_tap(-1);
                    }
                    if hits(layout.next) {
                        return self.pdf_step_tap(1);
                    }
                    if hits(layout.zoom_out) {
                        if self.pdf_zoom_core(-1) {
                            self.last_action = "pdf-zoom-out".to_string();
                            return self.outcome(1);
                        }
                        return self.outcome(0);
                    }
                    if hits(layout.zoom_in) {
                        if self.pdf_zoom_core(1) {
                            self.last_action = "pdf-zoom-in".to_string();
                            return self.outcome(1);
                        }
                        return self.outcome(0);
                    }
                    return self.outcome(0);
                }
            }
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
        } else if let Some(edit) = self.pdf_edit.as_mut() {
            // The house input pattern: the pdf fields' context receives
            // the typing while it owns the input.
            edit.draft.push_str(&text);
            self.last_action = "pdf-edit-type".to_string();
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
        } else if let Some(edit) = self.pdf_edit.as_mut() {
            edit.draft = text;
            self.last_action = "pdf-edit-type".to_string();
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
        // The house input pattern: an open pdf edit owns Enter — the
        // commit (validated per the field), never a send. The edit ends
        // whether the draft applied, dropped, or was rejected.
        if self.pdf_edit.is_some() {
            // The house input pattern: an open pdf edit owns Enter —
            // the commit (validated per the field), never a send. The
            // edit ends whether the draft applied, dropped, or was
            // rejected.
            self.commit_pdf_edit_core();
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
        let pdf_scroll_value = self.pdf_scroll;
        let pdf_scroll_x_value = self.pdf_scroll_x;
        let pdf_zoom_value = self.pdf_zoom;
        let pdf_current_page_value = self.pdf_current_page();
        let mut selection = Map::new();
        for (key, value) in &self.selection {
            selection.insert(key.clone(), value.clone());
        }
        let focus = if self.rename.is_some() {
            Value::from("row-rename")
        } else if self.pdf_edit.is_some() {
            Value::from("pdf-edit")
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
            // PDF viewer phase 3 (Lane A): the open document and its
            // rendered pages (None until a file-info adopt names one).
            "pdf": self.pdf.as_ref().map(|pdf| {
                json!({
                    "fileId": pdf.file_id,
                    "fileName": pdf.file_name,
                    "fileVersionId": pdf.file_version_id,
                    "pageCount": pdf.page_count,
                    "view": pdf.view,
                    "open": pdf.open,
                    "scroll": pdf_scroll_value,
                    "scrollX": pdf_scroll_x_value,
                    "zoom": pdf_zoom_value,
                    "currentPage": pdf_current_page_value,
                    "pages": pdf
                        .pages
                        .iter()
                        .map(|p| {
                            json!({
                                "page": p.page,
                                "status": p.status,
                                "url": p.url,
                                "desc": p.desc,
                                "raster": p.raster.as_ref().map(|raster| {
                                    json!({
                                        "assetId": raster.asset_id,
                                        "width": raster.width,
                                        "height": raster.height,
                                        "dpi": raster.dpi,
                                    })
                                }),
                            })
                        })
                        .collect::<Vec<_>>(),
                })
            }),
            // PDF viewer phase 3 (Lane A): the producer's pending request
            // (the Drive file row's OPEN action — a double tap or the
            // row menu's Open item) — the glue's fetch trigger.
            "pdfRequest": match &self.pdf_request {
                Some(request) => json!({
                    "fileId": request.file_id,
                    "seq": request.seq,
                }),
                None => Value::Null,
            },
            // The house input pattern: the open pdf edit's context (the
            // glue seeds the hidden input from the draft and selects it).
            "pdfEdit": match &self.pdf_edit {
                Some(edit) => json!({
                    "field": match edit.field {
                        PdfEditField::Page => "page",
                        PdfEditField::Zoom => "zoom",
                    },
                    "draft": edit.draft,
                    "from": edit.from,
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

    /// Open (or refresh) the PDF document slot from the file-info lane
    /// (`GET /api/file-info?fileId=…`): the version id the render route
    /// keys on, the page count the viewer paginates over, and the
    /// permission view the route gates on. A different version id clears
    /// the adopted pages (its rasters live at different keys); reopening
    /// the SAME version keeps them — the cache is the point of a
    /// re-open. Returns 1 when the document changed, 0 when identical.
    pub fn apply_file_info(&mut self, file_id: String, info_json: String) -> Result<u32, JsValue> {
        self.apply_file_info_core(&file_id, &info_json)
            .map_err(|err| JsValue::from_str(&err))
    }

    /// Adopt one render route response (`POST /api/files/render-pages`):
    /// the open document's rendered pages, upserted by page number. A
    /// response for a version other than the open document's is a stale
    /// race and errors. A malformed envelope adopts nothing and errors.
    pub fn apply_render_pages(
        &mut self,
        file_version_id: String,
        results_json: String,
    ) -> Result<u32, JsValue> {
        self.apply_render_pages_core(&file_version_id, &results_json)
            .map_err(|err| JsValue::from_str(&err))
    }

    /// Close the open pages screen (the panel's Close affordance, and the
    /// shell's navigation paths as they land). The document's DATA stays
    /// published (open=false) so a producer re-open shows the already
    /// adopted pages — the render cache — never a blank slate.
    pub fn close_pdf(&mut self) -> TapOutcome {
        if self.close_pdf_core() {
            self.last_action = "pdf-close".to_string();
            self.outcome(1)
        } else {
            self.outcome(0)
        }
    }

    /// Record the producer's request to view a file (the Drive file
    /// row's tap — the pages panel's producer contract): the published
    /// `pdfRequest {fileId, seq}` is what the glue's observer fetches
    /// through. The seq is monotonic, so a re-tap of the SAME file
    /// retriggers after a Close. The request is an intent, not a
    /// surface: nothing opens until the document's data lands. The
    /// landing document fulfills (clears) the request.
    pub fn request_pdf(&mut self, file_id: String) -> Result<u32, JsValue> {
        self.request_pdf_core(&file_id)
            .map(|seq| seq as u32)
            .map_err(|err| JsValue::from_str(&err))
    }

    /// Open the page-number edit (the readout's tap — the house input
    /// pattern): the edit context takes the hidden input, seeded with
    /// the page in view.
    pub fn open_pdf_page_edit(&mut self) -> TapOutcome {
        if self.open_pdf_edit_core(PdfEditField::Page) {
            self.last_action = "pdf-edit-open".to_string();
            self.outcome(1)
        } else {
            self.outcome(0)
        }
    }

    /// Open the zoom percent edit (the readout's tap), seeded with the
    /// rounded percent without its suffix (the React editing display).
    pub fn open_pdf_zoom_edit(&mut self) -> TapOutcome {
        if self.open_pdf_edit_core(PdfEditField::Zoom) {
            self.last_action = "pdf-edit-open".to_string();
            self.outcome(1)
        } else {
            self.outcome(0)
        }
    }

    /// Commit the open pdf edit (the blur's path; Enter rides submit's
    /// routing): the React useDraftInput contract — a stale draft drops,
    /// an unchanged draft never fires, a changed draft applies through
    /// the field's validation. The edit ends on every path.
    pub fn commit_pdf_edit(&mut self) -> TapOutcome {
        if self.commit_pdf_edit_core() {
            self.outcome(1)
        } else {
            self.outcome(0)
        }
    }

    /// Cancel the open pdf edit (Escape): the draft discards, nothing
    /// applies.
    pub fn cancel_pdf_edit(&mut self) -> TapOutcome {
        if self.cancel_pdf_edit_core() {
            self.outcome(1)
        } else {
            self.outcome(0)
        }
    }

    /// Bind one decoded page raster (the bridge's asset-table entry) to
    /// its page: the paint emits the asset's image node, aspect-fit into
    /// the page card, and the placeholder yields. A bind for another
    /// version is a stale race and errors; a bind for a page the route
    /// never answered binds nothing (fail soft). The page number must be
    /// a whole 1-based page — the wasm surface speaks f64, and a
    /// fractional or 0 page is not a page.
    pub fn bind_page_raster(
        &mut self,
        file_version_id: String,
        page: f64,
        asset_id: String,
        width: f64,
        height: f64,
        dpi: f64,
    ) -> Result<u32, JsValue> {
        self.bind_page_raster_f64_core(&file_version_id, page, &asset_id, width, height, dpi)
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
        // PDF phase 3 (Lane A): the open pages panel replaces the main
        // column's painted nodes wholesale (desktop: everything right of
        // the sidebar; mobile: the whole frame except the background
        // clear) — the clear-before-paint rule (text renders in its own
        // pass, so no shape can mask covered text). The sidebar keeps its
        // chrome and rows beside the panel, like the React split view.
        let pdf_screen_open = self.pdf.as_ref().is_some_and(|pdf| pdf.open);
        for node in document.frame.nodes.iter() {
            if pdf_screen_open && !matches!(node, SceneNode::Clear { .. }) {
                if self.spec.sidebar_width == 0.0 {
                    continue;
                }
                match node_bbox(node) {
                    Some((x, _, _, _)) if x >= self.spec.sidebar_width - 2.0 => continue,
                    Some(_) => {}
                    // An unplaceable node in a covered frame cannot be
                    // classified as beside the panel: drop it while the
                    // panel owns the frame.
                    None => continue,
                }
            }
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
            pdf: None,
            pdf_request: None,
            pdf_request_seq: 0,
            pdf_scroll: 0.0,
            pdf_zoom: 1.0,
            pdf_scroll_x: 0.0,
            pdf_menu_open: false,
            pdf_edit: None,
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

    /// The pdf close with a plain boolean, for the native tests.
    pub fn close_pdf_native(&mut self) -> bool {
        self.close_pdf_core()
    }

    /// The producer request with plain error text, for the native tests.
    pub fn request_pdf_native(&mut self, file_id: &str) -> Result<u32, String> {
        self.request_pdf_core(file_id).map(|seq| seq as u32)
    }

    /// The raster bind with plain error text, for the native tests.
    pub fn bind_page_raster_native(
        &mut self,
        file_version_id: &str,
        page: u64,
        asset_id: &str,
        width: f64,
        height: f64,
        dpi: f64,
    ) -> Result<u32, String> {
        self.bind_page_raster_core(file_version_id, page, asset_id, width, height, dpi)
    }

    /// The f64 raster bind (the wasm surface's own validation path) with
    /// plain error text, for the native tests.
    pub fn bind_page_raster_f64_native(
        &mut self,
        file_version_id: &str,
        page: f64,
        asset_id: &str,
        width: f64,
        height: f64,
        dpi: f64,
    ) -> Result<u32, String> {
        self.bind_page_raster_f64_core(file_version_id, page, asset_id, width, height, dpi)
    }

    /// The scroll with a plain boolean, for the native tests.
    pub fn scroll_pdf_native(&mut self, dy: f64) -> bool {
        self.scroll_pdf_core(dy)
    }

    /// The horizontal pan with a plain boolean, for the native tests.
    pub fn scroll_pdf_x_native(&mut self, dx: f64) -> bool {
        self.scroll_pdf_x_core(dx)
    }

    /// The zoom step with the resulting zoom value, for the native tests.
    pub fn pdf_zoom_native(&mut self, direction: i64) -> f64 {
        self.pdf_zoom_core(direction);
        self.pdf_zoom
    }

    /// The zoom set with the resulting zoom value — the native layout
    /// shim driving exact zooms (the real paths are the stepped in/out
    /// taps and the presets menu); clamped like the steps.
    pub fn pdf_zoom_set_native(&mut self, zoom: f64) -> f64 {
        self.pdf_zoom_set_core(zoom);
        self.pdf_zoom
    }

    /// The file-info parse with plain error text, for the native
    /// error-path tests.
    pub fn apply_file_info_native(
        &mut self,
        file_id: &str,
        info_json: &str,
    ) -> Result<u32, String> {
        self.apply_file_info_core(file_id, info_json)
    }

    /// The render-pages parse with plain error text, for the native
    /// error-path tests.
    pub fn apply_render_pages_native(
        &mut self,
        file_version_id: &str,
        results_json: &str,
    ) -> Result<u32, String> {
        self.apply_render_pages_core(file_version_id, results_json)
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

    /// The portable core behind `apply_file_info` (String errors).
    fn apply_file_info_core(&mut self, file_id: &str, info_json: &str) -> Result<u32, String> {
        let parsed = parse_file_info(file_id, info_json)?;
        // A re-open of the SAME version keeps its adopted pages (the
        // render cache is the point) and its scroll offset (the React
        // viewer's restored view); any other change starts the new
        // document's page list empty, back at the top.
        let same_document = matches!(
            &self.pdf,
            Some(existing)
                if existing.file_id == parsed.file_id
                    && existing.file_version_id == parsed.file_version_id
        );
        let pages_kept = if same_document {
            self.pdf.as_ref().expect("checked above").pages.clone()
        } else {
            self.pdf_scroll = 0.0;
            self.pdf_scroll_x = 0.0;
            self.pdf_zoom = 1.0;
            Vec::new()
        };
        let next = PdfDocument {
            file_id: parsed.file_id,
            file_name: parsed.file_name,
            file_version_id: parsed.file_version_id,
            page_count: parsed.page_count,
            view: parsed.view,
            // The adopt IS the open intent: the fetch happened because a
            // producer asked to view this document.
            open: true,
            pages: pages_kept,
        };
        let changed = match &self.pdf {
            Some(existing) => {
                existing.file_id != next.file_id
                    || existing.file_name != next.file_name
                    || existing.file_version_id != next.file_version_id
                    || existing.page_count != next.page_count
                    || existing.view != next.view
                    || !existing.open
            }
            None => true,
        };
        if changed {
            // The surface switched: open menus and the search field are
            // the previous surface's transient state (the same rule the
            // fresh-scan adopt applies to stale selections). A landing
            // document also FULFILLS whatever producer request was
            // pending (the fetch pipeline it triggered is done).
            self.menu = None;
            self.row_menu = None;
            self.search_open = false;
            self.search = None;
            self.pdf_request = None;
            self.pdf = Some(next);
        }
        Ok(if changed { 1 } else { 0 })
    }

    /// The portable core behind `apply_render_pages` (String errors).
    fn apply_render_pages_core(
        &mut self,
        file_version_id: &str,
        results_json: &str,
    ) -> Result<u32, String> {
        let parsed = parse_render_pages(results_json)?;
        let document = self
            .pdf
            .as_mut()
            .ok_or_else(|| "render-pages results arrived with no open pdf document".to_string())?;
        if document.file_version_id != file_version_id {
            return Err(format!(
                "render-pages results are for a different file version (open {}, results {file_version_id})",
                document.file_version_id
            ));
        }
        let mut adopted = 0u32;
        for mut row in parsed {
            adopted += 1;
            match document.pages.iter_mut().find(|page| page.page == row.page) {
                Some(existing) => {
                    // A raster belongs to its page until a new bind
                    // replaces it: a data refetch never blanks a bound
                    // page (the paint falls back only when the raster
                    // itself is gone).
                    row.raster = existing.raster.take();
                    *existing = row;
                }
                None => document.pages.push(row),
            }
        }
        Ok(adopted)
    }

    /// The portable core behind `bind_page_raster` (String errors): the
    /// f64 page number the wasm surface carries must be a whole 1-based
    /// page before the u64 core sees it.
    fn bind_page_raster_f64_core(
        &mut self,
        file_version_id: &str,
        page: f64,
        asset_id: &str,
        width: f64,
        height: f64,
        dpi: f64,
    ) -> Result<u32, String> {
        if !page.is_finite() || page < 1.0 || page.fract() != 0.0 {
            return Err(format!(
                "a raster bind requires a whole 1-based page number, got {page}"
            ));
        }
        self.bind_page_raster_core(file_version_id, page as u64, asset_id, width, height, dpi)
    }

    /// The portable core behind `bind_page_raster` (String errors).
    fn bind_page_raster_core(
        &mut self,
        file_version_id: &str,
        page: u64,
        asset_id: &str,
        width: f64,
        height: f64,
        dpi: f64,
    ) -> Result<u32, String> {
        let asset_id = asset_id.trim();
        if asset_id.is_empty() {
            return Err("a raster bind requires its asset id".to_string());
        }
        if !(width.is_finite() && width > 0.0 && height.is_finite() && height > 0.0) {
            return Err("a raster bind requires positive finite dimensions".to_string());
        }
        // The dpi must sit inside the render route's own bounds — the
        // raster claims a sharpness the route can actually produce.
        if !(dpi.is_finite() && (36.0..=300.0).contains(&dpi)) {
            return Err("a raster bind requires a dpi inside the route's 36–300".to_string());
        }
        let document = self
            .pdf
            .as_mut()
            .ok_or_else(|| "a raster bind arrived with no open pdf document".to_string())?;
        if document.file_version_id != file_version_id {
            return Err(format!(
                "a raster bind is for a different file version (open {}, bind {file_version_id})",
                document.file_version_id
            ));
        }
        match document
            .pages
            .iter_mut()
            .find(|candidate| candidate.page == page)
        {
            Some(existing) => {
                existing.raster = Some(PdfRaster {
                    asset_id: asset_id.to_string(),
                    width,
                    height,
                    dpi,
                });
                Ok(1)
            }
            // A page the route never answered has no slot to bind into:
            // fail soft (the next adopt re-syncs the page list).
            None => Ok(0),
        }
    }

    /// The portable core behind `close_pdf` (a plain boolean).
    fn close_pdf_core(&mut self) -> bool {
        match &mut self.pdf {
            Some(pdf) if pdf.open => {
                pdf.open = false;
                true
            }
            _ => false,
        }
    }

    /// The portable core behind `request_pdf` (String errors).
    fn request_pdf_core(&mut self, file_id: &str) -> Result<u64, String> {
        let file_id = file_id.trim();
        if file_id.is_empty() {
            return Err("a pdf request requires the file id to view".to_string());
        }
        self.pdf_request_seq += 1;
        self.pdf_request = Some(PdfRequest {
            file_id: file_id.to_string(),
            seq: self.pdf_request_seq,
        });
        Ok(self.pdf_request_seq as u64)
    }

    /// The open pane's full-bleed panel rect (the geometry that needs no
    /// measurement): desktop takes the main column beside the sidebar
    /// (the React split view), mobile the whole frame.
    fn pdf_panel_rect(&self) -> Option<(f64, f64, f64, f64)> {
        let pdf = self.pdf.as_ref()?;
        if !pdf.open {
            return None;
        }
        let (frame_w, frame_h) = (self.spec.width, self.spec.height);
        Some(if self.spec.sidebar_width > 0.0 {
            (
                self.spec.sidebar_width,
                0.0,
                frame_w - self.spec.sidebar_width,
                frame_h,
            )
        } else {
            (0.0, 0.0, frame_w, frame_h)
        })
    }

    /// The open pages panel's shared layout (the paint and the tap
    /// hit-testing's one source): the full-bleed panel rect, the two
    /// action rects, and the page navigation's step rects (measured —
    /// the React ghost step buttons around the page readout, the group
    /// centered in the pane).
    fn pdf_layout(&mut self) -> Option<PdfLayout> {
        let (panel_x, panel_y, panel_w, panel_h) = self.pdf_panel_rect()?;
        let link = (
            panel_x + panel_w - PDF_LINK_W - PDF_HEADER_INSET,
            panel_y + (PDF_HEADER_H - PDF_BUTTON_H) / 2.0,
            PDF_LINK_W,
            PDF_BUTTON_H,
        );
        let close = (
            link.0 - PDF_ACTION_GAP - PDF_CLOSE_W,
            link.1,
            PDF_CLOSE_W,
            PDF_BUTTON_H,
        );
        // The page navigation: the React ghost step buttons (28px
        // squares) around the page readout, the group centered in the
        // pane. The readout's width is measured from its own strings;
        // the document's fields extract before the mutable calls.
        let page_count = self.pdf.as_ref().and_then(|pdf| pdf.page_count);
        let current = self.pdf_current_page();
        let count_text = page_count
            .map(|count| format!("/ {count}"))
            .unwrap_or_default();
        let num_w = current
            .map(|page| self.measure_width(&page.to_string()))
            .unwrap_or(0.0);
        let count_w = if count_text.is_empty() {
            0.0
        } else {
            self.measure_width(&count_text)
        };
        let group_w =
            PDF_NAV_BTN + PDF_NAV_GAP + num_w + PDF_NAV_GAP + count_w + PDF_NAV_GAP + PDF_NAV_BTN;
        let group_x = panel_x + (panel_w - group_w) / 2.0;
        let nav_y = panel_y + (PDF_HEADER_H - PDF_NAV_BTN) / 2.0;
        let prev = (group_x, nav_y, PDF_NAV_BTN, PDF_NAV_BTN);
        let next = (
            group_x + group_w - PDF_NAV_BTN,
            nav_y,
            PDF_NAV_BTN,
            PDF_NAV_BTN,
        );
        // The zoom pill: bottom-3 above the pane's bottom edge, centered
        // in the pane — [out][readout][caret-up trigger][in] with the
        // pill's own padding and gaps. While the zoom field edits, its
        // readout's box grows with the draft (the paint and the
        // hit-testing share the same measure).
        let zoom_draft = self
            .pdf_edit
            .as_ref()
            .filter(|edit| edit.field == PdfEditField::Zoom)
            .map(|edit| edit.draft.clone());
        let zoom_readout_w = match zoom_draft.as_deref() {
            Some(draft) => PDF_ZOOM_READOUT_W.max(self.measure_width(draft) + 8.0),
            None => PDF_ZOOM_READOUT_W,
        };
        let pill_w = PDF_PILL_PAD
            + PDF_ZOOM_BTN
            + PDF_PILL_GAP
            + zoom_readout_w
            + PDF_PILL_GAP
            + PDF_ZOOM_TRIGGER
            + PDF_PILL_GAP
            + PDF_ZOOM_BTN
            + PDF_PILL_PAD;
        let pill_x = panel_x + (panel_w - pill_w) / 2.0;
        let pill_y = panel_y + panel_h - PDF_PILL_BOTTOM - PDF_PILL_H;
        let zoom_out = (
            pill_x + PDF_PILL_PAD,
            pill_y + PDF_PILL_PAD,
            PDF_ZOOM_BTN,
            PDF_ZOOM_BTN,
        );
        let zoom_readout = (
            zoom_out.0 + PDF_ZOOM_BTN + PDF_PILL_GAP,
            pill_y + PDF_PILL_PAD,
            zoom_readout_w,
            PDF_ZOOM_BTN,
        );
        let zoom_trigger = (
            zoom_readout.0 + zoom_readout_w + PDF_PILL_GAP,
            pill_y + (PDF_PILL_H - PDF_ZOOM_TRIGGER) / 2.0,
            PDF_ZOOM_TRIGGER,
            PDF_ZOOM_TRIGGER,
        );
        let zoom_in = (
            pill_x + pill_w - PDF_PILL_PAD - PDF_ZOOM_BTN,
            pill_y + PDF_PILL_PAD,
            PDF_ZOOM_BTN,
            PDF_ZOOM_BTN,
        );
        // The page readout's box: the nav's number slot, grown with an
        // open page-edit draft the same way.
        let page_draft = self
            .pdf_edit
            .as_ref()
            .filter(|edit| edit.field == PdfEditField::Page)
            .map(|edit| edit.draft.clone());
        let page_readout_w = match page_draft.as_deref() {
            Some(draft) => num_w.max(self.measure_width(draft) + 8.0),
            None => num_w,
        };
        let page_readout = (
            prev.0 + prev.2 + PDF_NAV_GAP,
            panel_y,
            page_readout_w,
            PDF_HEADER_H,
        );
        Some(PdfLayout {
            panel: (panel_x, panel_y, panel_w, panel_h),
            link,
            close,
            prev,
            next,
            zoom_out,
            zoom_trigger,
            zoom_in,
            page_readout,
            zoom_readout,
        })
    }

    /// The open stack's page cards in frame coordinates
    /// `(page, x, y, w, h)`, scroll-applied and in page order, plus
    /// `(stack_height, max_scroll)`. The card width is the viewport's
    /// shared width; each card's height follows its page's own aspect (a
    /// bound raster's, else the letter default) — the WebViewer
    /// continuous layout, centered in the pane.
    fn pdf_stack(&self, panel: (f64, f64, f64, f64)) -> (PdfCards, f64, f64) {
        let Some(pdf) = self.pdf.as_ref() else {
            return (Vec::new(), 0.0, 0.0);
        };
        let base_w = (panel.2 - 2.0 * PDF_VIEWPORT_INSET).min(PDF_PAGE_CARD_MAX_W);
        let card_w = base_w * self.pdf_zoom;
        let usable_w = panel.2 - 2.0 * PDF_VIEWPORT_INSET;
        let overflow = (card_w - usable_w).max(0.0);
        // Centered while the card fits; past fit-width the card's left
        // edge docks at the viewport's inset and the pan offset moves it
        // (the WebViewer pan).
        let base_x = if overflow > 0.0 {
            panel.0 + PDF_VIEWPORT_INSET
        } else {
            panel.0 + (panel.2 - card_w) / 2.0
        };
        let mut ordered: Vec<&RenderedPage> = pdf.pages.iter().collect();
        ordered.sort_by_key(|page| page.page);
        let mut cards = Vec::with_capacity(ordered.len());
        let mut cursor = panel.1 + PDF_VIEWPORT_TOP;
        for page in ordered {
            let aspect = page
                .raster
                .as_ref()
                .map(|raster| raster.width / raster.height)
                .unwrap_or(PDF_PAGE_ASPECT);
            let height = card_w / aspect;
            cards.push((
                page.page,
                base_x - self.pdf_scroll_x,
                cursor,
                card_w,
                height,
            ));
            cursor += height + PDF_STACK_GAP;
        }
        let stack_height = (cursor - PDF_STACK_GAP) - (panel.1 + PDF_VIEWPORT_TOP);
        let viewport_height = panel.3 - PDF_VIEWPORT_TOP;
        let max_scroll = (stack_height - viewport_height).max(0.0);
        let scroll = self.pdf_scroll.clamp(0.0, max_scroll);
        for card in &mut cards {
            card.2 -= scroll;
        }
        (cards, stack_height, max_scroll)
    }

    /// The page currently in view (the WebViewer getCurrentPage
    /// analog): the last card whose top sits at or above the viewport's
    /// top edge — in the stack's gaps, the page scrolled just past —
    /// except at the stack's END, where the viewport cannot scroll
    /// further and the LAST page is the one in view (the same rule
    /// WebViewer applies at the document's end).
    fn pdf_current_page(&mut self) -> Option<u64> {
        let panel = self.pdf_panel_rect()?;
        let (cards, _, max_scroll) = self.pdf_stack(panel);
        let at_end = max_scroll > 0.0 && (self.pdf_scroll - max_scroll).abs() <= f64::EPSILON;
        if at_end {
            return cards.last().map(|(page, ..)| *page);
        }
        let viewport_top = panel.1 + PDF_VIEWPORT_TOP;
        cards
            .iter()
            .rev()
            .find(|(_, _, y, ..)| *y <= viewport_top)
            .or_else(|| cards.first())
            .map(|(page, ..)| *page)
    }

    /// The portable core behind `scroll_pdf` (a plain boolean): the
    /// offset clamps to `[0, max_scroll]`; only a real move reports
    /// changed.
    fn scroll_pdf_core(&mut self, dy: f64) -> bool {
        let Some(panel) = self.pdf_panel_rect() else {
            return false;
        };
        let (_, _, max_scroll) = self.pdf_stack(panel);
        let next = (self.pdf_scroll + dy).clamp(0.0, max_scroll);
        let changed = (next - self.pdf_scroll).abs() > f64::EPSILON;
        if changed {
            self.pdf_scroll = next;
        }
        changed
    }

    /// The WebViewer zoom step grid, verbatim: the next zoom on the
    /// grid; zooming out uses the band below the current percentage.
    fn stepped_zoom(zoom: f64, direction: i64) -> f64 {
        let percent = zoom * 100.0;
        let step = PDF_ZOOM_STEPS
            .iter()
            .rev()
            .find(|(from, _)| {
                if direction > 0 {
                    *from <= percent
                } else {
                    *from < percent
                }
            })
            .map(|(_, step)| *step)
            .unwrap_or(PDF_ZOOM_STEPS[0].1);
        // The epsilon keeps a zoom already on the grid from rounding back
        // onto itself (the WebViewer comment's own rule).
        let next = if direction > 0 {
            (percent / step + 1e-6).floor() * step + step
        } else {
            (percent / step - 1e-6).ceil() * step - step
        };
        next / 100.0
    }

    /// The portable core behind the zoom steps (a plain boolean): the
    /// stepped zoom clamps to the route's dpi bounds; only a real move
    /// reports changed. A zoom change re-clamps the vertical scroll (the
    /// stack's extent changed).
    fn pdf_zoom_core(&mut self, direction: i64) -> bool {
        if !self.pdf.as_ref().is_some_and(|pdf| pdf.open) {
            return false;
        }
        let next = Self::stepped_zoom(self.pdf_zoom, direction).clamp(PDF_ZOOM_MIN, PDF_ZOOM_MAX);
        let changed = (next - self.pdf_zoom).abs() > f64::EPSILON;
        if changed {
            self.pdf_zoom = next;
            let Some(panel) = self.pdf_panel_rect() else {
                return changed;
            };
            let (_, _, max_scroll) = self.pdf_stack(panel);
            self.pdf_scroll = self.pdf_scroll.clamp(0.0, max_scroll);
            self.pdf_scroll_x = self.pdf_scroll_x.clamp(0.0, self.pdf_max_scroll_x(panel));
        }
        changed
    }

    /// The portable core behind `scroll_pdf_x` (a plain boolean): the
    /// horizontal pan clamps to the zoomed card's overflow extent.
    fn scroll_pdf_x_core(&mut self, dx: f64) -> bool {
        let Some(panel) = self.pdf_panel_rect() else {
            return false;
        };
        let max = self.pdf_max_scroll_x(panel);
        if max <= 0.0 {
            return false;
        }
        let next = (self.pdf_scroll_x + dx).clamp(0.0, max);
        let changed = (next - self.pdf_scroll_x).abs() > f64::EPSILON;
        if changed {
            self.pdf_scroll_x = next;
        }
        changed
    }

    /// The horizontal pan's extent: a zoomed card wider than the pane's
    /// usable width overflows by exactly that much.
    fn pdf_max_scroll_x(&self, panel: (f64, f64, f64, f64)) -> f64 {
        if self.pdf.is_none() {
            return 0.0;
        }
        let card_w = (panel.2 - 2.0 * PDF_VIEWPORT_INSET).min(PDF_PAGE_CARD_MAX_W) * self.pdf_zoom;
        (card_w - (panel.2 - 2.0 * PDF_VIEWPORT_INSET)).max(0.0)
    }

    /// The zoom menu's box: anchored ABOVE the pill, centered on it (the
    /// React dropdown's side=top, align=center), one row per option plus
    /// the fit/preset separator line.
    fn pdf_menu_box(&self, layout: &PdfLayout) -> (f64, f64, f64, f64) {
        let rows = PDF_ZOOM_MENU_OPTIONS.len() as f64;
        let height = rows * PDF_MENU_ROW_H + 1.0;
        let pill_center = layout.zoom_trigger.0 + layout.zoom_trigger.2 / 2.0;
        let pill_top = layout.zoom_out.1 - PDF_PILL_PAD;
        let x = pill_center - PDF_MENU_W / 2.0;
        (x, pill_top - 8.0 - height, PDF_MENU_W, height)
    }

    /// The zoom set (the presets/fit paths and the native shim's shared
    /// core): clamps to the route's bounds and re-clamps both scroll
    /// axes (the stack's extent changed with the zoom).
    fn pdf_zoom_set_core(&mut self, zoom: f64) {
        self.pdf_zoom = zoom.clamp(PDF_ZOOM_MIN, PDF_ZOOM_MAX);
        let Some(panel) = self.pdf_panel_rect() else {
            return;
        };
        let (_, _, max_scroll) = self.pdf_stack(panel);
        self.pdf_scroll = self.pdf_scroll.clamp(0.0, max_scroll);
        self.pdf_scroll_x = self.pdf_scroll_x.clamp(0.0, self.pdf_max_scroll_x(panel));
    }

    /// Apply one zoom menu option (the React dropdown's onSelect): the
    /// fit modes compute their zoom from the pane's own geometry; the
    /// presets are their own percent. Returns whether the zoom moved.
    fn pdf_apply_zoom_option(&mut self, option: &str) -> bool {
        let Some(panel) = self.pdf_panel_rect() else {
            return false;
        };
        let usable_w = panel.2 - 2.0 * PDF_VIEWPORT_INSET;
        let base_w = usable_w.min(PDF_PAGE_CARD_MAX_W);
        let target = match option {
            "Fit width" => usable_w / base_w,
            "Fit page" => {
                let base_page_h = base_w / PDF_PAGE_ASPECT;
                let viewport_h = panel.3 - PDF_VIEWPORT_TOP;
                (usable_w / base_w).min(viewport_h / base_page_h)
            }
            text => match text
                .strip_suffix('%')
                .and_then(|percent| percent.parse::<f64>().ok())
            {
                Some(percent) if percent > 0.0 => percent / 100.0,
                _ => return false,
            },
        };
        let next = target.clamp(PDF_ZOOM_MIN, PDF_ZOOM_MAX);
        let changed = (next - self.pdf_zoom).abs() > f64::EPSILON;
        self.pdf_zoom_set_core(next);
        changed
    }

    /// The edit context's current display value (the string the draft
    /// started from, and the staleness check's comparison value): the
    /// page field reads the page in view; the zoom field the rounded
    /// percent, WITHOUT the % suffix (the React editing display).
    fn pdf_edit_display(&mut self, field: PdfEditField) -> Option<String> {
        match field {
            PdfEditField::Page => self.pdf_current_page().map(|page| page.to_string()),
            PdfEditField::Zoom => Some(format!("{}", (self.pdf_zoom * 100.0).round())),
        }
    }

    /// Open an edit context (the readout's tap): seeded with the field's
    /// current display value; the caret turns on. A field already being
    /// edited does not re-open.
    fn open_pdf_edit_core(&mut self, field: PdfEditField) -> bool {
        if self
            .pdf_edit
            .as_ref()
            .is_some_and(|edit| edit.field == field)
        {
            return false;
        }
        let Some(from) = self.pdf_edit_display(field) else {
            return false;
        };
        self.pdf_edit = Some(PdfEdit {
            field,
            from: from.clone(),
            draft: from,
        });
        self.caret_on = true;
        true
    }

    /// Commit the open edit (Enter and the blur's shared path, the React
    /// useDraftInput contract): the staleness rule drops a draft whose
    /// value changed underneath; an unchanged draft never fires; a
    /// changed draft applies through the field's validation — the page
    /// field parses like parseInt and clamps to 1..pageCount (paging via
    /// the deferred-step machinery), the zoom field parses like
    /// parseFloat, requires > 0, and clamps to the route's dpi bounds.
    /// The edit ends on every path.
    fn commit_pdf_edit_core(&mut self) -> bool {
        let Some(edit) = self.pdf_edit.take() else {
            return false;
        };
        let current = self.pdf_edit_display(edit.field);
        if current.as_deref() != Some(edit.from.as_str()) {
            // The stale draft drops; the edit still ends.
            self.last_action = "pdf-edit-drop".to_string();
            return true;
        }
        if edit.draft == edit.from {
            self.last_action = "pdf-edit-end".to_string();
            return true; // an unchanged draft never commits
        }
        match edit.field {
            PdfEditField::Page => {
                let Some(parsed) = parse_int_react(&edit.draft).filter(|value| *value >= 1) else {
                    self.last_action = "pdf-edit-reject".to_string();
                    return true; // invalid: the edit ends, nothing pages
                };
                let page_count = self
                    .pdf
                    .as_ref()
                    .and_then(|pdf| pdf.page_count)
                    .map(|count| count as i64);
                let clamped = match page_count {
                    Some(count) => parsed.clamp(1, count.max(1)),
                    None => parsed.max(1),
                };
                self.pdf_go_to_page_core(clamped as u64);
                self.last_action = format!("pdf-page:{clamped}");
            }
            PdfEditField::Zoom => {
                let Some(percent) = parse_float_react(&edit.draft)
                    .filter(|value| value.is_finite() && *value > 0.0)
                else {
                    self.last_action = "pdf-edit-reject".to_string();
                    return true; // invalid: the edit ends, nothing zooms
                };
                self.pdf_zoom_set_core(percent / 100.0);
                self.last_action = format!("pdf-zoom:{}%", (self.pdf_zoom * 100.0).round());
            }
        }
        true
    }

    /// Cancel the open edit (Escape): the draft discards, nothing
    /// applies, the edit ends.
    fn cancel_pdf_edit_core(&mut self) -> bool {
        if self.pdf_edit.take().is_some() {
            self.last_action = "pdf-edit-cancel".to_string();
            true
        } else {
            false
        }
    }

    /// Scroll the open pane's page stack (the glue's wheel lane). A
    /// closed or absent pane never scrolls; the offset clamps to the
    /// stack's extent.
    pub fn scroll_pdf(&mut self, dy: f64) -> TapOutcome {
        if self.scroll_pdf_core(dy) {
            self.last_action = "pdf-scroll".to_string();
            self.outcome(1)
        } else {
            self.outcome(0)
        }
    }

    /// Pan the open pane horizontally (the glue's wheel deltaX lane —
    /// the WebViewer pan over a zoomed document). A pane whose cards fit
    /// (no overflow) never pans.
    pub fn scroll_pdf_x(&mut self, dx: f64) -> TapOutcome {
        if self.scroll_pdf_x_core(dx) {
            self.last_action = "pdf-pan".to_string();
            self.outcome(1)
        } else {
            self.outcome(0)
        }
    }

    /// Scroll so the page's card tops the viewport (the React goToPage
    /// semantics), clamped to the stack's extent; an unanswered page
    /// rides to the stack's end (the fetch-more lane fills it in).
    fn pdf_go_to_page_core(&mut self, page: u64) {
        let Some(panel) = self.pdf_panel_rect() else {
            return;
        };
        let (cards, _, max_scroll) = self.pdf_stack(panel);
        let viewport_top = panel.1 + PDF_VIEWPORT_TOP;
        let target = match cards.iter().find(|(candidate, ..)| *candidate == page) {
            Some(&(_, _, y, _, _)) => ((y + self.pdf_scroll) - viewport_top).clamp(0.0, max_scroll),
            // Beyond the answered stack: the viewport rides to its end.
            None => max_scroll,
        };
        self.pdf_scroll = target;
    }

    /// The nav's step taps (the React step semantics: ±1 page, clamped
    /// to 1..pageCount, disabled at the document's ends).
    fn pdf_step_tap(&mut self, direction: i64) -> TapOutcome {
        let Some(current) = self.pdf_current_page() else {
            return self.outcome(0);
        };
        let page_count = self.pdf.as_ref().and_then(|pdf| pdf.page_count);
        let last_answered = self
            .pdf
            .as_ref()
            .and_then(|pdf| pdf.pages.iter().map(|page| page.page).max());
        let can_step = match direction {
            -1 => current > 1,
            _ => match page_count {
                Some(count) => current < count,
                None => last_answered.is_some_and(|last| current < last),
            },
        };
        if !can_step {
            return self.outcome(0);
        }
        let target = if direction < 0 {
            current - 1
        } else {
            current + 1
        };
        self.pdf_go_to_page_core(target);
        self.last_action = format!("pdf-page:{target}");
        self.outcome(1)
    }

    /// The glue's deferred-jump lane: once a fetch-more window lands, the
    /// glue completes a step's pending intent by jumping to the now-
    /// answered page. The page must be a whole 1-based number — anything
    /// else is a blocked dispatch (observable, the view never moves).
    pub fn pdf_go_to_page(&mut self, page: f64) -> TapOutcome {
        if !page.is_finite() || page < 1.0 || page.fract() != 0.0 {
            self.last_action = "pdf-page-blocked".to_string();
            return self.outcome(0);
        }
        let page = page as u64;
        let before = self.pdf_scroll;
        self.pdf_go_to_page_core(page);
        let moved = (self.pdf_scroll - before).abs() > f64::EPSILON;
        if moved {
            self.last_action = format!("pdf-page:{page}");
            self.outcome(1)
        } else {
            self.outcome(0)
        }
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

        // PDF phase 3 (Lane A): the open pages panel replaces the chat
        // overlays wholesale — the panel is the surface now, and the
        // chat's transient overlays (bubbles, menus, chip) return when
        // the panel closes.
        if let Some(layout) = self.pdf_layout() {
            let pdf = self
                .pdf
                .as_ref()
                .expect("layout implies the document")
                .clone();
            let (px, py, pw, ph) = layout.panel;
            // The pane surface: the React split pane's own
            // bg-background — full-bleed, square corners, no floating
            // shadow (the pane docks; it does not float).
            nodes.push(SceneNode::Rect {
                x: px,
                y: py,
                width: pw,
                height: ph,
                color_rgba: COLOR_WHITE,
                z_index: Z_OVERLAY,
            });
            // The header band's border-b (the React header's own border).
            nodes.push(SceneNode::Rect {
                x: px,
                y: py + PDF_HEADER_H,
                width: pw,
                height: 1.0,
                color_rgba: COLOR_BORDER,
                z_index: Z_OVERLAY + 1,
            });
            // The name: the React header's text-xs label at the left,
            // truncating before the nearest center/right column (the
            // nav's step buttons on a narrow pane, else the actions).
            let name_edge = layout.prev.0.min(layout.close.0);
            let name_max =
                (name_edge - PDF_ACTION_GAP) - (px + PDF_HEADER_INSET) - PDF_HEADER_INSET;
            nodes.push(text_node(
                pdf.file_name.as_deref().unwrap_or("PDF"),
                px + PDF_HEADER_INSET,
                py + (PDF_HEADER_H - 17.0) / 2.0,
                12.0,
                COLOR_TEXT,
                Z_OVERLAY + 4,
                Some(name_max),
            ));
            // The page navigation at the header's center column (the
            // React header grid's auto-width center): the caret step
            // buttons around the page readout. DEVIATION (documented):
            // React paints Phosphor CaretLeft/CaretRight icons — the
            // compiled capture carries no such glyphs, so the interim
            // paints text stand-ins ("<"/">") with the exact step
            // behavior; the icon-asset lane (PR #447) replaces them.
            // The readout matches React's composite read shape: the
            // current page in the foreground, "/ N" muted (the input's
            // editability rides the pending input-machinery decision).
            let current = self.pdf_current_page();
            if let Some(current) = current {
                let page_count = pdf.page_count;
                let count_text = page_count
                    .map(|count| format!("/ {count}"))
                    .unwrap_or_default();
                let can_step_back = current > 1;
                let can_step_forward = match page_count {
                    Some(count) => current < count,
                    None => pdf
                        .pages
                        .iter()
                        .map(|page| page.page)
                        .max()
                        .is_some_and(|last| current < last),
                };
                let step_color = |enabled| if enabled { COLOR_TEXT } else { COLOR_MUTED };
                // The back caret.
                let (bx, by, bw, bh) = layout.prev;
                nodes.push(centered_text(
                    "<",
                    bx,
                    by,
                    bw,
                    bh,
                    14.0,
                    step_color(can_step_back),
                    Z_OVERLAY + 4,
                ));
                // The readout: the number, then the muted "/ N" beside
                // it — each in its measured box so the composite's
                // geometry (and the hit-testing) read true. While the
                // page field edits, the draft paints in the readout's
                // (grown) box with the caret at its end (the rename's
                // caret pattern); the "/ N" span rides after.
                let page_editing = self
                    .pdf_edit
                    .as_ref()
                    .is_some_and(|edit| edit.field == PdfEditField::Page);
                let num_text = if page_editing {
                    self.pdf_edit.as_ref().expect("checked above").draft.clone()
                } else {
                    current.to_string()
                };
                let num_x = layout.page_readout.0;
                let num_w = layout.page_readout.2;
                nodes.push(centered_text(
                    &num_text,
                    num_x,
                    py,
                    num_w,
                    PDF_HEADER_H,
                    12.0,
                    COLOR_TEXT,
                    Z_OVERLAY + 4,
                ));
                if page_editing && self.caret_on {
                    let draft_w = self.measure_width(&num_text);
                    nodes.push(SceneNode::Rect {
                        x: num_x + num_w / 2.0 + draft_w / 2.0 + 1.0,
                        y: py + (PDF_HEADER_H - 14.0) / 2.0,
                        width: 2.0,
                        height: 14.0,
                        color_rgba: COLOR_TEXT,
                        z_index: Z_OVERLAY + 6,
                    });
                }
                if !count_text.is_empty() {
                    let count_w = self.measure_width(&count_text);
                    nodes.push(centered_text(
                        &count_text,
                        num_x + num_w + PDF_NAV_GAP,
                        py,
                        count_w,
                        PDF_HEADER_H,
                        12.0,
                        COLOR_MUTED,
                        Z_OVERLAY + 4,
                    ));
                }
                // The forward caret.
                let (bx, by, bw, bh) = layout.next;
                nodes.push(centered_text(
                    ">",
                    bx,
                    by,
                    bw,
                    bh,
                    14.0,
                    step_color(can_step_forward),
                    Z_OVERLAY + 4,
                ));
            }
            // The actions at the right, in the React header's outline
            // style (a border + foreground label): the full-viewer link
            // (Lane A's deliverable) and the close affordance (the
            // React tab strip's X, mapped to the shell's labeled
            // control).
            for (rect, label) in [
                (layout.link, PDF_OPEN_VIEWER_LABEL),
                (layout.close, PDF_CLOSE_LABEL),
            ] {
                let (bx, by, bw, bh) = rect;
                nodes.push(rounded(
                    bx,
                    by,
                    bw,
                    bh,
                    8.0,
                    COLOR_WHITE,
                    COLOR_BORDER,
                    1.0,
                    Z_OVERLAY + 3,
                ));
                nodes.push(centered_text(
                    label,
                    bx,
                    by,
                    bw,
                    bh,
                    13.0,
                    COLOR_TEXT,
                    Z_OVERLAY + 4,
                ));
            }
            // The continuous stack: every answered page paints at its
            // stack position (the WebViewer continuous layout), the
            // canvas clipping what falls outside the frame. A
            // raster-bound page paints its raster aspect-fit into its
            // card; until then the card carries the page's own status
            // text.
            let (cards, _, _) = self.pdf_stack(layout.panel);
            for (page, cx, cy, cw, ch) in cards {
                nodes.push(rounded(
                    cx,
                    cy,
                    cw,
                    ch,
                    8.0,
                    COLOR_WHITE,
                    COLOR_BORDER,
                    1.0,
                    Z_OVERLAY + 2,
                ));
                let page_data = pdf.pages.iter().find(|candidate| candidate.page == page);
                match page_data.and_then(|candidate| candidate.raster.as_ref()) {
                    Some(raster) => {
                        let scale = (cw / raster.width).min(ch / raster.height);
                        let (dw, dh) = (raster.width * scale, raster.height * scale);
                        nodes.push(SceneNode::Image {
                            image_id: raster.asset_id.clone(),
                            x: cx + (cw - dw) / 2.0,
                            y: cy + (ch - dh) / 2.0,
                            width: dw,
                            height: dh,
                            z_index: Z_OVERLAY + 4,
                        });
                    }
                    None => {
                        let label = match page_data.map(|candidate| candidate.status.as_str()) {
                            Some("error") => page_data
                                .and_then(|candidate| candidate.desc.clone())
                                .unwrap_or_else(|| format!("Page {page} failed to render")),
                            _ => format!("Page {page}"),
                        };
                        nodes.push(centered_text(
                            &label,
                            cx,
                            cy,
                            cw,
                            ch,
                            14.0,
                            COLOR_MUTED,
                            Z_OVERLAY + 5,
                        ));
                    }
                }
            }
            // The zoom pill (the React ZoomControls): a bordered pill
            // floating 12px above the pane's bottom edge, centered in
            // the pane — the zoom-out and zoom-in ghost controls around
            // the muted percent readout. DEVIATION (the icon gap,
            // documented + reported): React paints Phosphor
            // MinusIcon/PlusIcon — the capture lacks those glyphs, so
            // the interim paints text stand-ins ("−"/"+") with the
            // exact step behavior; the icon-asset lane (PR #447)
            // replaces them. React's leading Select/Pan/markup tool
            // buttons are WebViewer tool-mode affordances with no
            // raster-pane analog (panning IS the pane's scroll; a
            // raster cannot take markup selection) and are omitted with
            // that reason, not deferred.
            {
                let pill = (
                    layout.zoom_out.0 - PDF_PILL_PAD,
                    layout.zoom_out.1 - PDF_PILL_PAD,
                    (layout.zoom_in.0 + layout.zoom_in.2 + PDF_PILL_PAD)
                        - (layout.zoom_out.0 - PDF_PILL_PAD),
                    PDF_PILL_H,
                );
                nodes.push(rounded(
                    pill.0,
                    pill.1,
                    pill.2,
                    pill.3,
                    PDF_PILL_H / 2.0,
                    COLOR_WHITE,
                    COLOR_BORDER,
                    1.0,
                    Z_OVERLAY + 8,
                ));
                let zoom = self.pdf_zoom;
                let can_out = zoom > PDF_ZOOM_MIN;
                let can_in = zoom < PDF_ZOOM_MAX;
                let zoom_color = |enabled| if enabled { COLOR_TEXT } else { COLOR_MUTED };
                let (ox, oy, ow, oh) = layout.zoom_out;
                nodes.push(centered_text(
                    "−",
                    ox,
                    oy,
                    ow,
                    oh,
                    14.0,
                    zoom_color(can_out),
                    Z_OVERLAY + 9,
                ));
                let percent = if self
                    .pdf_edit
                    .as_ref()
                    .is_some_and(|edit| edit.field == PdfEditField::Zoom)
                {
                    // The editing display: the draft without its suffix
                    // (the React onFocus swap).
                    self.pdf_edit.as_ref().expect("checked above").draft.clone()
                } else {
                    format!("{}%", (zoom * 100.0).round())
                };
                nodes.push(centered_text(
                    &percent,
                    layout.zoom_readout.0,
                    layout.zoom_readout.1,
                    layout.zoom_readout.2,
                    layout.zoom_readout.3,
                    12.0,
                    if self
                        .pdf_edit
                        .as_ref()
                        .is_some_and(|edit| edit.field == PdfEditField::Zoom)
                    {
                        COLOR_TEXT
                    } else {
                        COLOR_MUTED
                    },
                    Z_OVERLAY + 9,
                ));
                if self
                    .pdf_edit
                    .as_ref()
                    .is_some_and(|edit| edit.field == PdfEditField::Zoom)
                    && self.caret_on
                {
                    let draft_w = self.measure_width(&percent);
                    nodes.push(SceneNode::Rect {
                        x: layout.zoom_readout.0
                            + layout.zoom_readout.2 / 2.0
                            + draft_w / 2.0
                            + 1.0,
                        y: layout.zoom_readout.1 + (layout.zoom_readout.3 - 14.0) / 2.0,
                        width: 2.0,
                        height: 14.0,
                        color_rgba: COLOR_TEXT,
                        z_index: Z_OVERLAY + 9,
                    });
                }
                let (ix_, iy, iw_, ih_) = layout.zoom_in;
                nodes.push(centered_text(
                    "+",
                    ix_,
                    iy,
                    iw_,
                    ih_,
                    14.0,
                    zoom_color(can_in),
                    Z_OVERLAY + 9,
                ));
                // The presets trigger (the React dropdown's caret-up, a
                // size-5 ghost right of the readout). DEVIATION (the
                // icon gap, documented + reported): CaretUpIcon is a
                // Phosphor glyph the capture lacks — the interim paints
                // the text stand-in with the exact open behavior.
                let (tx, ty, tw, th) = layout.zoom_trigger;
                nodes.push(centered_text(
                    "▲",
                    tx,
                    ty,
                    tw,
                    th,
                    10.0,
                    COLOR_MUTED,
                    Z_OVERLAY + 9,
                ));
                // The open menu: the React dropdown's rows (the fit
                // modes, a separator, the presets) in a card above the
                // pill.
                if self.pdf_menu_open {
                    let (mx, my, mw, mh) = self.pdf_menu_box(&layout);
                    nodes.push(rounded(
                        mx,
                        my,
                        mw,
                        mh,
                        10.0,
                        COLOR_WHITE,
                        COLOR_BORDER,
                        1.0,
                        Z_OVERLAY + 10,
                    ));
                    for (index, option) in PDF_ZOOM_MENU_OPTIONS.iter().enumerate() {
                        let row_y = my + index as f64 * PDF_MENU_ROW_H;
                        nodes.push(centered_text(
                            option,
                            mx,
                            row_y,
                            mw,
                            PDF_MENU_ROW_H,
                            12.0,
                            COLOR_TEXT,
                            Z_OVERLAY + 11,
                        ));
                        if index == 1 {
                            // The React dropdown's separator between the
                            // fit modes and the presets.
                            nodes.push(SceneNode::Rect {
                                x: mx,
                                y: my + (index as f64 + 1.0) * PDF_MENU_ROW_H,
                                width: mw,
                                height: 1.0,
                                color_rgba: COLOR_BORDER,
                                z_index: Z_OVERLAY + 11,
                            });
                        }
                    }
                }
            }
            return nodes;
        }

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

/// PDF viewer phase 3 (Lane A): the file-info envelope's document fields,
/// pre-slot.
struct ParsedFileInfo {
    file_id: String,
    file_name: Option<String>,
    file_version_id: String,
    page_count: Option<u64>,
    view: Option<String>,
}

/// Parse the file-info envelope (`GET /api/file-info?fileId=…` →
/// `{file: {…}, fileVersion: {id, pageCount, …}, pageImageUrl, view}`).
/// The version id is the render route's key: an envelope without one is
/// rejected wholesale (adopting nothing). A blank file id never opens.
fn parse_file_info(file_id: &str, json: &str) -> Result<ParsedFileInfo, String> {
    let file_id = file_id.trim().to_string();
    if file_id.is_empty() {
        return Err("file-info requires the file id it resolved".to_string());
    }
    let value: Value =
        serde_json::from_str(json).map_err(|err| format!("invalid file-info envelope: {err}"))?;
    let version = value
        .get("fileVersion")
        .ok_or_else(|| "file-info envelope has no fileVersion".to_string())?;
    let file_version_id = version
        .get("id")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|id| !id.is_empty())
        .ok_or_else(|| "file-info envelope has no fileVersion id".to_string())?
        .to_string();
    let file_name = value
        .get("file")
        .and_then(|file| file.get("name"))
        .and_then(Value::as_str)
        .map(str::to_string)
        .filter(|name| !name.trim().is_empty());
    let page_count = version.get("pageCount").and_then(Value::as_u64);
    let view = value
        .get("view")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|view| !view.is_empty())
        .map(str::to_string);
    Ok(ParsedFileInfo {
        file_id,
        file_name,
        file_version_id,
        page_count,
        view,
    })
}

/// Parse the render route's envelope (`POST /api/files/render-pages` →
/// `{results: [{page, status, url?, desc?}]}`). Rows without a whole
/// 1-based page number or a non-blank status never render; everything
/// else passes through verbatim (the route owns the statuses).
fn parse_render_pages(json: &str) -> Result<Vec<RenderedPage>, String> {
    let value: Value = serde_json::from_str(json)
        .map_err(|err| format!("invalid render-pages envelope: {err}"))?;
    let results = value
        .get("results")
        .and_then(Value::as_array)
        .ok_or_else(|| "render-pages envelope has no results array".to_string())?;
    let mut pages: Vec<RenderedPage> = Vec::with_capacity(results.len());
    for row in results {
        let Some(page) = row
            .get("page")
            .and_then(Value::as_u64)
            .filter(|page| *page >= 1)
        else {
            continue;
        };
        let Some(status) = row
            .get("status")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|status| !status.is_empty())
        else {
            continue;
        };
        let url = row
            .get("url")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|url| !url.is_empty())
            .map(str::to_string);
        let desc = row
            .get("desc")
            .and_then(Value::as_str)
            .map(str::to_string)
            .filter(|desc| !desc.trim().is_empty());
        pages.push(RenderedPage {
            page,
            status: status.to_string(),
            url,
            desc,
            raster: None,
        });
    }
    Ok(pages)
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
