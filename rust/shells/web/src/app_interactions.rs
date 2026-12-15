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
/// Round 13: the delete dialog's z band — above every menu card (the
/// project card tops out at +77), a modal over all of them.
const Z_DIALOG_BAND: i64 = Z_OVERLAY + 90;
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
const SEARCH_PLACEHOLDER: &str = "Search chats...";
const WELCOME_PREFIX: &str = "Welcome fellow";
const FONT_FAMILY: &str = "Switzer";
const PLUS_OPTIONS: &[&str] = &["Upload file", "Take photo", "Add from Drive"];
const INTEGRATIONS_OPTIONS: &[&str] = &["Integrations/MCPs", "Connect MCP", "Manage tools"];
const MODEL_OPTIONS: &[&str] = &["Sonnet 4.5", "Opus 4.5", "Haiku 4.5"];
const HAMBURGER_OPTIONS: &[&str] = &["New chat", "Drive", "Search chats", "Settings", "Log out"];
const HOME_OPTIONS: &[&str] = &["Home", "Projects", "Notifications", "Workflows", "Tags"];
/// The desktop profile strip's menu (React's sidebar user menu mapped onto
/// the shell's carried destinations: the Personal Settings entry opens the
/// settings area, Log out rides the bridge's sign-out watcher; the org
/// switchers, Help, Changelog, and the platform-surface upsells are the
/// account area's follow-ups).
const PROFILE_OPTIONS: &[&str] = &["Personal Settings", "Log out"];
const MENU_ROW_HEIGHT: f64 = 29.0;
/// A (x, y, w, h) rect in frame coordinates.
type Rect = (f64, f64, f64, f64);
/// Round 10: the pinned section's page size (React's PINS_PAGE_SIZE —
/// five pins per page; Show more adds a page, Show less collapses).
const PINS_PAGE_SIZE: usize = 5;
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
    /// The compiled "Past sessions" section label — the pinned section's
    /// header renders through it (round 8).
    /// Style donors: the first painted row's title and timestamp nodes —
    /// the real rows clone their exact compiled styles.
    title: SceneNode,
    stamp: SceneNode,
    /// The region's section label ("Past sessions") — any area that owns
    /// the region (the drive screen, the tags screens) weaves its own
    /// label through it while it owns the region.
    label: SceneNode,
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
        kind: Kind::Menu(PROFILE_OPTIONS),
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
    /// Round 8: which product surface owns the session — background
    /// (v0 API agents) or interactive (the React app's web chats). The
    /// glue routes submits by it: interactive sessions go through
    /// /api/assistant/<id>/submit, background through v0 followup_agent.
    kind: SessionKind,
}
/// Round 10: a pinned row — the pin payload's own fields plus the
/// updatedAt instant the recency sort reads. A pin whose activity is
/// still resolving (no updatedAt yet) carries positive infinity so it
/// sorts first, matching React's pending-row ordering.
struct PinRow {
    id: String,
    title: String,
    status: String,
    updated_ms: f64,
}
#[derive(Clone, Copy, PartialEq, Eq)]
enum SessionKind {
    Background,
    Interactive,
}
impl SessionKind {
    fn as_str(&self) -> &'static str {
        match self {
            SessionKind::Background => "background",
            SessionKind::Interactive => "interactive",
        }
    }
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
/// Drive slice 2: the inline rename capture on a drive row — the hidden
/// native input types into `draft` while this is set (composer and search
/// untouched; the tag-create pattern's input-context shape).
#[derive(Clone)]
struct DriveRenameEdit {
    file_id: String,
    draft: String,
}
/// Drive slice 3: one share-panel collaborator — the Collaborator
/// projection the sharing UIs surface ({userId, email, name, image,
/// permission} at the effective role).
#[derive(Clone)]
struct ShareCollaborator {
    user_id: String,
    name: Option<String>,
    email: String,
    permission: Option<&'static str>,
}
/// Drive slice 3: one project group row (Admins / Members / Viewers) with
/// its role on the file — `permission: None` when the group holds no role
/// (the panel's re-add surface), never a guessed level.
#[derive(Clone)]
struct ShareGroup {
    group_id: String,
    label: String,
    permission: Option<&'static str>,
}
/// Drive slice 3: the adopted sharing info (the getFileSharingInfo
/// output's fields the panel renders).
#[derive(Clone)]
struct ShareInfo {
    can_manage: bool,
    org_access: Option<&'static str>,
    collaborators: Vec<ShareCollaborator>,
    groups: Vec<ShareGroup>,
    nomic_support: Option<(String, Option<&'static str>)>,
}
/// Drive slice 10: one running upload's progress (the file's name and
/// its transfer percent).
#[derive(Clone)]
struct UploadProgress {
    name: String,
    percent: u32,
}
/// Drive slice 8: one typeahead match (the organization person the
/// combobox lists).
#[derive(Clone)]
struct SharePerson {
    id: String,
    name: Option<String>,
    email: String,
}
/// Drive slice 3: the open share panel — React's FolderShareDialog as a
/// sub-screen: the file it shares, its own read (the bridge's
/// getFileSharingInfo landing), the invite capture, the access level the
/// invite grants (React's 'view' default), and the org-scope change's
/// pending confirm step.
struct SharePanel {
    file_id: String,
    is_folder: bool,
    copy_link: String,
    info: Option<ShareInfo>,
    invite: Option<String>,
    /// The typeahead's matches (the bridge's searchOrganizationPeople
    /// output) — cleared once the draft carries the chosen email.
    suggestions: Vec<SharePerson>,
    /// The keyboard highlight (React's combobox cursor) — None until an
    /// arrow moves it.
    invite_cursor: Option<usize>,
    invite_access: &'static str,
    pending_org: Option<&'static str>,
    read_seq: u64,
    row_menu: Option<(String, f64, f64)>, // (target key, anchor x, y)
}
impl SharePanel {
    /// The open row menu's options — the org scope's menu (its levels,
    /// the current first) or the confirm step, or a collaborator's access
    /// menu (their current level first, then the others, then Remove).
    fn row_menu_options(&self) -> Vec<String> {
        let Some((target, _, _)) = &self.row_menu else {
            return Vec::new();
        };
        if target == "org" {
            if self.pending_org.is_some() {
                return vec!["Cancel".to_string(), "Continue".to_string()];
            }
            let mut options = Vec::new();
            match self.info.as_ref().and_then(|info| info.org_access) {
                Some("READ") => options.push("Can view".to_string()),
                Some("WRITE") => options.push("Can edit".to_string()),
                _ => options.push("Invited only".to_string()),
            }
            for level in ["Invited only", "Can view", "Can edit"] {
                if options[0] != level {
                    options.push(level.to_string());
                }
            }
            return options;
        }
        let Some(info) = &self.info else {
            return Vec::new();
        };
        let Some(person) = info.collaborators.iter().find(|p| p.user_id == *target) else {
            return Vec::new();
        };
        let mut options = Vec::new();
        let current = match person.permission {
            Some("WRITE") => "Can edit",
            Some("ADMIN") => "Can admin",
            _ => "Can view",
        };
        options.push(current.to_string());
        for level in ["Can edit", "Can view", "Can admin", "Remove"] {
            if options[0] != level {
                options.push(level.to_string());
            }
        }
        options
    }
}
/// Drive slice 6: the tap modifiers (React's ctrl/meta toggle and shift
/// range) carried through the modifier-aware tap lane.
#[derive(Clone, Copy)]
pub struct TapModifiers {
    pub ctrl: bool,
    pub shift: bool,
}
/// Drive slice 4: the drive search capture — React's FileSearchBar on the
/// drive pages: the draft (the bridge's debounce trigger), the adopted
/// suggestion hits, and the seq. The results replace the list rows while
/// the capture is open (React's suggestion dropdown over the page).
struct DriveSearch {
    draft: String,
    results: Vec<DriveRow>,
    /// The keyboard highlight (React's selectedIndex) — None until an
    /// arrow moves it; ArrowUp from the first clears it.
    cursor: Option<usize>,
    seq: u64,
}
/// Drive slice 3: one writable project root (the move picker's root
/// switcher rows — React's DriveRootBrowser dropdown): a null folder id
/// means the project root gets created on first open (the picker then
/// rides the bridge's ensureProjectRootFolder lane).
#[derive(Clone)]
struct MoveProjectRoot {
    id: String,
    name: String,
    root_folder_file_id: Option<String>,
}
/// Drive slice 3: the move picker's fetch trigger — the location to read
/// (a path, or an id for the resolve lane), the project scope it browses
/// in (None = the viewer namespace), and the monotonic seq.
struct MoveNav {
    path: Option<String>,
    id: Option<String>,
    project_id: Option<String>,
    seq: u64,
}
/// Drive slice 3: the open move picker — React's MoveFilesDialog as a
/// sub-screen: the item being moved, its own directory page (a separate
/// explorer instance; the list's rows stay put), the viewed destination,
/// the create-folder capture, and the root it browses in.
struct MovePicker {
    /// The carried files (React's fileIds[]): one for the row menu's Move,
    /// the session's uploads for the delete flow's hand-off.
    file_ids: Vec<String>,
    /// The explicitly selected destination folder (React's selectedIds[0]
    /// — the Move commit's first choice, the viewed folder the fallback).
    selected: Option<String>,
    /// The pending session-move request (the delete flow's hand-off): the
    /// session whose uploads the bridge is fetching. Clears when the
    /// uploads land (the pdfRequest rule — a failed fetch leaves it).
    session_move: Option<(String, u64)>,
    nav: Option<MoveNav>,
    rows: Vec<DriveRow>,
    target: Option<DriveEntry>,
    ancestors: Vec<DriveBreadcrumb>,
    creating: Option<String>,
}
/// Drive slice 2: the open drive row menu — the file id (never the index:
/// the list can refetch underneath an open menu, and the row resolves by
/// id), the anchor point, and the delete confirmation step (React's
/// ConfirmationDialog semantics, the menu idiom's shape).
struct DriveRowMenu {
    file_id: String,
    anchor: (f64, f64),
    confirming_delete: bool,
}
/// The row menu's options, in paint order.
/// The row menu's base options, in paint order. Round 8 appends Share and
/// Pin/Unpin dynamically (the pinned set decides Pin vs Unpin).
const ROW_MENU_BASE_OPTIONS: &[&str] = &["Share", "Rename", "Add to project", "Delete"];
/// Round 12: the Add-to-project card — the row menu's submenu (React's
/// MoveToProjectMenu): the viewer's writable projects, each row its
/// name; the current project's row is disabled and checked. The home
/// surface's sessions are never in a project (React's global history is
/// projectId-scoped out), so `current` stays false here and the
/// "No Project" row never applies.
#[derive(Clone)]
struct ProjectOption {
    id: String,
    name: String,
    current: bool,
    disabled: bool,
}
#[derive(Clone)]
struct ProjectMenu {
    session_id: String,
    options: Vec<ProjectOption>,
    anchor: (f64, f64),
}
/// Round 13: the delete confirmation's choice (React's radio group;
/// move is the default).
#[derive(Clone, Copy, PartialEq)]
enum DeleteChoice {
    Move,
    Delete,
}
impl DeleteChoice {
    fn as_str(&self) -> &'static str {
        match self {
            DeleteChoice::Move => "move",
            DeleteChoice::Delete => "delete",
        }
    }
}
/// Round 13: the open delete confirmation — React's DeleteSessionDialog
/// ("Delete chat?", the count-and-noun description, the Move files /
/// Delete files choice, Cancel + Continue). Continue on Move files
/// hands off to the Drive area's move-files surface (a reported
/// blocker); Continue on Delete files deletes.
#[derive(Clone)]
struct DeleteDialog {
    session_id: String,
    count: u32,
    noun: String,
    choice: DeleteChoice,
}
/// Round 13: a tap's routed action inside the open delete dialog.
enum DeleteDialogAction {
    Choice(DeleteChoice),
    Cancel,
    Continue,
}
/// Round 17: the chat search dialog's state — React's SearchChatsDialog:
/// the typed query, the adopted results (searchSessionsAction), and the
/// loading flag the glue reports while a search is in flight.
#[derive(Clone)]
struct SearchDialog {
    query: String,
    /// The query that produced the results (React's appliedQuery — the
    /// highlights line up with the displayed list, not in-flight input).
    applied_query: String,
    results: Vec<SearchRow>,
    loading: bool,
}
/// Round 18: one band of the search dialog's body — a group heading or
/// a result row (the result index into the dialog's list).
enum SearchLayoutItem {
    Label(&'static str),
    Row(usize),
}
/// One adopted search result, with the updatedAt instant the buckets,
/// stamps, and React's NaN-falls-to-Older rule read (an unparseable
/// timestamp reads as NaN, exactly `new Date(bad).getTime()`'s NaN).
#[derive(Clone)]
struct SearchRow {
    id: String,
    title: String,
    updated_ms: f64,
}
/// Round 14: the share surface — React's SessionShareView as a modal
/// (the round-8 card rebuilt after the divergence check): the loaded
/// sharing state, the General access select's open state, the
/// copy-link flip, and the instance's self-serve mode (the ORG copy's
/// source; adopted from the served flight stream, dedicated until it
/// lands).
#[derive(Clone)]
struct ShareDialog {
    session_id: String,
    preset: String,
    /// The audience's level; PRIVATE normalizes to READ (a private
    /// session has no audience).
    level: String,
    can_collaborate: bool,
    owner_name: String,
    owner_email: String,
    options_open: bool,
    copied: bool,
    /// Round 15: which view the dialog shows — React's SessionShareView
    /// swaps to SessionFilesView when the viewer reviews their files.
    view: ShareView,
    /// Round 15: the chat's upload visibility, adopted from
    /// getSessionFileVisibilityInfo while the dialog is open.
    visibility: Option<ShareVisibility>,
}
/// Round 15: the share dialog's two views (React's main/files swap).
#[derive(Clone, Copy, PartialEq)]
enum ShareView {
    Main,
    Files,
}
impl ShareView {
    fn as_str(&self) -> &'static str {
        match self {
            ShareView::Main => "main",
            ShareView::Files => "files",
        }
    }
}
/// One file row in the visibility lists.
#[derive(Clone)]
struct ShareFile {
    id: String,
    name: String,
}
/// Round 15: the chat's upload visibility (getSessionFileVisibilityInfo's
/// three lists, in the server's order).
#[derive(Clone, Default)]
struct ShareVisibility {
    private: Vec<ShareFile>,
    shared: Vec<ShareFile>,
    external: Vec<ShareFile>,
}
/// One of the General access select's choices — React's
/// GeneralAccessChoice without the icon (the compiled capture carries
/// no icon set; the interim paints the labeled rows and the glyphs are
/// reported for the icon-asset lane).
#[derive(Clone)]
struct ShareChoice {
    value: String,
    preset: String,
    level: String,
    label: String,
    description: String,
    disabled: bool,
}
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
    /// Round 17: the chat search surface — React's SearchChatsDialog (a
    /// centered command palette; the sidebar's search button opens it).
    search_dialog: Option<SearchDialog>,
    /// Round 18: the search clock — now and the viewer's LOCAL midnight
    /// (the glue feeds both; React groups days in the viewer's zone).
    search_now_ms: f64,
    search_midnight_ms: f64,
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
    /// Tags slice 3: the scanned /tags page rows (the bridge's
    /// `getTagsPageData()` output), newest-modified order as scanned.
    tags: Vec<TagRow>,
    /// Tags slice 3: the shell's screen — the home-pill's Tags
    /// destination opens the tags area (list, then a tag's detail);
    /// Home and a new session return to the chat surface. State first;
    /// the paint follows (desktop first, like the sessions rows).
    tags_screen: bool,
    /// Tags slice 3: the tapped tag row's tag id (the detail surface's
    /// affordance) — cleared when a fresh scan drops the tag.
    selected_tag: Option<String>,
    /// Tags slice 3: the open tag-create capture's draft (the fourth
    /// input context, mirroring the inline rename — the composer owns
    /// the keystrokes while it is open).
    tag_create: Option<String>,
    /// Tags slice 3: the last committed tag name (one-shot, consumed by
    /// the next submit; the glue creates the tag and refetches the list).
    tag_create_committed: Option<String>,
    /// Tags slice 3: the adopted tag detail — Some while the detail
    /// sub-screen is open (the screen opens when its data lands).
    tag_detail: Option<TagDetail>,
    /// Workflows parity: the scanned /workflows page rows (the bridge's
    /// `getWorkflowsPageData()` output), last-used order as scanned.
    workflows: Vec<WorkflowRow>,
    /// Workflows parity: the shell's screen — the sidebar's Workflows
    /// destination opens the workflows browse surface (the list; a
    /// workflow's run surface follows); Home and a new session return
    /// to the chat surface. State first; the paint follows (desktop
    /// first, like the sessions rows).
    workflows_screen: bool,
    /// Workflows parity: the tapped workflow row's workflow id (the run
    /// surface's affordance) — cleared when a fresh scan drops the
    /// workflow.
    selected_workflow: Option<String>,
    /// Workflows parity: the browse surface's visibility tab (React's
    /// WorkflowVisibilityTabs; the shell's personal-account strip is
    /// All | Private | Nomic — the Organization tab rides the org
    /// context when it lands). None is All.
    workflows_visibility: Option<WorkflowsVisibility>,
    /// Workflows parity: the open row menu on a visible table row (the
    /// workflow id + the anchor point) — React's per-row overflow menu.
    workflows_row_menu: Option<WorkflowsRowMenu>,
    /// Workflows parity: the search bar's filter dropdown's open state
    /// (React's SearchBar trigger toggles it; an outside tap closes).
    workflows_filters_open: bool,
    /// Workflows parity: the open filter group's submenu (React's
    /// DropdownMenuSub; None when no submenu is open).
    workflows_filters_group: Option<&'static str>,
    /// Workflows parity: the Access filter's selections (React's
    /// WorkflowAccess multi: managed = admin rows, shared = run-only).
    workflows_access_managed: bool,
    workflows_access_shared: bool,
    /// Workflows parity: the Category filter's selections (the row's
    /// workflowClass values).
    workflows_category: Vec<String>,
    /// Workflows parity: the Status filter's Archived selection — the
    /// archived browse mode's flag; while it is on the table's rows are
    /// the archived list's.
    workflows_show_archived: bool,
    /// Workflows parity: the archived rows (the bridge's
    /// listArchivedWorkflows output — the same normalization the page
    /// scan produces), loaded lazily while the mode is on.
    archived: Vec<WorkflowRow>,
    /// Workflows parity: whether the archived list has loaded at all —
    /// React's SWR cache: the mode-on shows cached rows immediately
    /// (stale-while-revalidate); the spinner state is mode-on with no
    /// cache yet.
    workflows_archived_loaded: bool,
    /// Workflows parity: the last confirmed unarchive (one-shot, consumed
    /// by the next archived adopt; the glue calls unarchiveWorkflow and
    /// refetches both lists — no dialog in React).
    workflow_unarchive_committed: Option<String>,
    /// Workflows parity: the delete confirmation's pending workflow id —
    /// React's ConfirmationDialog stands between the menu's Delete and
    /// the commit.
    workflows_delete_confirm: Option<String>,
    workflows_search_open: bool,
    workflows_search: Option<String>,

    /// Workflows parity: the last confirmed delete (one-shot, consumed by
    /// the next list adopt; the glue calls deleteWorkflow and refetches).
    workflow_delete_committed: Option<String>,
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
    /// Drive slice 1: the explorer's current directory page (the bridge's
    /// `readBrowserDirectory()` output, the React explorer's own read):
    /// the page's target (the folder the page sits in), its rows, the
    /// breadcrumb trail, the pagination cursor, and the drive sync
    /// summary. State first; the paint follows (desktop first, like the
    /// sessions rows).
    drive_target: Option<DriveEntry>,
    drive_rows: Vec<DriveRow>,
    drive_ancestors: Vec<DriveBreadcrumb>,
    drive_next_cursor: Option<String>,
    drive_sync: Option<DriveSync>,
    /// The adopted page's availableIntegrations seed — the provider's
    /// scope-match set (React seeds its set from the page the same way).
    /// Drives the scoped search submit's slug and the /search Select's
    /// slug→id resolution; a page that seeds nothing leaves it empty.
    drive_integrations: Vec<DriveIntegration>,
    /// Drive slice 1: the open file page's file (the tapped file row's
    /// own data — the page's target IS the file, the same truth the list
    /// row came from). Some while the file sub-screen is open.
    drive_file: Option<DriveRow>,
    /// Drive slice 1: the shell's screen — the sidebar's Drive
    /// destination opens the drive area (the list, then a folder's page,
    /// then a file's page); Home and a new session return to the chat
    /// surface.
    drive_screen: bool,
    /// Drive slice 1: the drive area's fetch trigger — the path to read
    /// (None = the bridge resolves the row's id first) and the monotonic
    /// seq that makes a re-navigation observable (the same pattern as the
    /// PDF lane's pdfRequest: deliberately NOT a selection key, so a
    /// re-open or a re-tap retriggers the fetch while the bridge dedups
    /// on path/id:seq).
    drive_nav: Option<DriveNav>,
    drive_seq: u64,
    /// Drive slice 2: the viewer's personal uploads folder id (the
    /// row-menu capability rule's own input — the uploads root itself
    /// can't be renamed, moved, deleted, or shared). The bridge adopts it
    /// from the invoker's getPersonalUploadsFolderId read (the React
    /// provider's own mount-time fetch); an empty id clears.
    personal_uploads_folder_id: Option<String>,
    /// Drive slice 2: the open drive row menu (the file id + the anchor
    /// point + the delete-confirm step).
    drive_row_menu: Option<DriveRowMenu>,
    /// Drive slice 2: the active inline rename capture on a drive row.
    drive_rename: Option<DriveRenameEdit>,
    /// Drive slice 3: the open move picker (React's MoveFilesDialog as a
    /// sub-screen) and its writable-project roots; the create-folder
    /// capture's one-shot commit rides beside them.
    move_picker: Option<MovePicker>,
    move_projects: Vec<MoveProjectRoot>,
    move_root_menu: Option<(f64, f64)>,
    move_create_committed: Option<(String, String)>,
    move_seq: u64,
    /// Drive slice 4: the drive search capture (the FileSearchBar).
    drive_search: Option<DriveSearch>,
    /// Drive slice 6: the multi-selection (React's selectedIds) and the
    /// shift range's anchor (React's lastSelectedIndex).
    drive_selected: Vec<String>,
    drive_last_selected_index: Option<usize>,
    /// Drive slice 6: the selection bar's pending delete confirm (the
    /// carried ids) and its anchor (the menu idiom's placement).
    /// Drive slice 6: the selection bar's menu (the bar's actions; the
    /// delete's confirm step is the menu's second state) and its anchor.
    drive_bar_menu: Option<(f64, f64)>,
    drive_bar_confirm: Option<Vec<String>>,
    /// Drive slice 7: the header menu (Create folder / Start session) and
    /// the list-level create capture + its one-shot commit.
    drive_header_menu: Option<(f64, f64)>,
    drive_create_draft: Option<String>,
    drive_create_committed: Option<(String, String)>,
    /// Drive slice 10: the running uploads' progress (React's per-file
    /// bars) — the names and their percents, cleared when they end.
    drive_uploads: Vec<UploadProgress>,
    /// Drive slice 3: the open share panel (the Permissions surface).
    share_panel: Option<SharePanel>,
    share_seq: u64,
    /// Drive slice 3: the invite capture's one-shot commit (email,
    /// access) — the bridge's addFileCollaborator trigger.
    share_invite_committed: Option<(String, String)>,
    /// Drive slice 2: the last committed drive rename (file id, name) —
    /// the glue's one-shot observable for actions.renameFile. Consumed by
    /// the next submit; cleared by the next page adopt.
    drive_rename_committed: Option<(String, String)>,
    pdf_request: Option<PdfRequest>,
    pdf_seq: u64,
    /// Round 8: the pinned section's rows (listPins — session pins only
    /// while the compile has no project-row region).
    pins: Vec<PinRow>,
    /// Round 10: how many pins the pinned section shows (the page size
    /// is five; Show more reveals the next five, Show less collapses).
    pins_shown: usize,
    /// Round 12: the viewer's writable projects (getWritableProjects) —
    /// the Add-to-project card's rows, in their served order.
    writable_projects: Vec<ProjectOption>,
    /// Round 12: the open Add-to-project card (the row menu's submenu).
    project_menu: Option<ProjectMenu>,
    /// Round 13: the open delete confirmation (React's
    /// DeleteSessionDialog), opened by the glue after the uploads check.
    delete_dialog: Option<DeleteDialog>,
    /// Round 11: the pagination footer's tap zones, captured at the last
    /// compose (the paint owns the geometry; taps follow it): the Show
    /// more zone and the Show less zone, each (x, y, w, h) in frame
    /// coordinates, when that label painted.
    footer_more_rect: Option<(f64, f64, f64, f64)>,
    footer_less_rect: Option<(f64, f64, f64, f64)>,
    /// Round 8: the server-provided model picker rows — (label, value)
    /// pairs; the label paints, the value rides the launch paths. None
    /// keeps the compiled demo rows (the fail-soft default while the
    /// invoker is unserved).
    model_options: Option<Vec<(String, String)>>,
    /// Round 8: the picker's selection — "auto" or a served model name.
    /// The launch paths carry it (interactive settingsMessages.model /
    /// v0 launch body.model).
    selected_model: String,
    /// Round 14: the open share dialog (React's SessionShareView).
    share_dialog: Option<ShareDialog>,
    /// Round 14: the instance's self-serve mode — the ORG copy's source,
    /// adopted from the served flight stream (dedicated until it lands).
    self_serve: bool,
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
    search_suggestions: Vec<SearchHit>,
    /// The suggestions' keyboard highlight (React's selectedIndex; None
    /// until an arrow moves it, ArrowUp from the first clears).
    search_cursor: Option<usize>,
    /// The results table's hits, the flat list React's FileList renders.
    search_rows: Vec<SearchHit>,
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
    /// PDF viewer phase 3 (Lane A): the open document and its rendered
    /// pages (None until a file-info adopt names one).
    pdf: Option<PdfDocument>,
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
    // ── Settings parity: the /settings pages (LPM-14; React is the spec) ────
    /// The screen flag: the settings area owns the main column the way the
    /// workflows surface does (Home and a new session return to the chat
    /// surface). Entered from the hamburger's Settings destination (the
    /// React drawer's map of the sidebar user menu's Personal Settings).
    settings_screen: bool,
    /// The open settings page (React's route under /settings; the rail's
    /// own destination switches it).
    settings_page: SettingsPage,
    /// The overview page's scanned six cards (the bridge's
    /// getNomicSettingsOverview output; null until a scan lands).
    settings_overview: Option<SettingsOverview>,
    /// The notifications page's scanned preference rows ({group, enabled};
    /// the shell's bounds drop rows outside the schema's groups).
    settings_notifications: Option<Vec<SettingsNotificationPref>>,
    /// The onboarding page's scanned settings (the card's full shape).
    settings_onboarding: Option<SettingsOnboarding>,
    /// The onboarding page's reset confirmation (React's
    /// ConfirmationDialog stands between Reset progress and the commit).
    settings_reset_confirm: bool,
    /// The integrations page's branch (the org render's per-service rows
    /// or the sandbox upsell's marker).
    settings_integrations: Option<SettingsIntegrations>,
    /// The MCP page's scanned catalog rows (the raw McpPlugin objects;
    /// the member policy's derivations ride the shell).
    settings_mcp_plugins: Option<Vec<Value>>,
    /// The General page's account identity (the /api/docs-session lane
    /// the bridge feeds; null until it lands).
    settings_profile: Option<SettingsProfile>,
    /// The appearance state React binds to localStorage: the theme
    /// (next-themes' `theme` key; the None default paints System) and
    /// the getting-started guide's sidebar visibility
    /// (readShowGuideInSidebar; the None default paints ON).
    settings_theme: Option<String>,
    settings_guide_sidebar: Option<bool>,
    /// The theme select's open menu (React's SelectContent popup).
    settings_theme_menu: bool,
    /// The usage page's scanned window (the range shell's range plus the
    /// summary tiles' props).
    settings_usage: Option<SettingsUsage>,
    /// The usage breakdown card's selected slice family (React's local
    /// useState('source'); None is Source).
    settings_usage_breakdown: Option<String>,
    /// The write lanes' one-shot observables (the glue invokes the
    /// actions and refetches the page's scan; the shell flips the
    /// optimistic state first, React's useOptimistic rule).
    settings_email_committed: Option<(String, bool)>,
    settings_onboarding_reset_committed: Option<u64>,
    /// The Open guide button's one-shot (React's handleOpenGuide: the
    /// bridge ensures the guide is enabled, then opens it).
    settings_guide_open_committed: Option<u64>,
    settings_seq: u64,
}

/// One /search hit: the /api/files/search row the results table renders
/// (the fields React's FileListRow reads).
#[derive(Clone)]
struct SearchHit {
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

    /// The double-tap lane (Alec's strict-parity call — React's
    /// single-click-selects, double-click-opens): the glue detects the
    /// second tap of a double-click (the same point within React's
    /// dblclick window) and calls this instead of the second tap. Every
    /// surface's double tap behaves exactly as its second tap would,
    /// except the drive rows: the double tap OPENS the row (the row's own
    /// open — a folder navigates, a file opens its page), while the first
    /// tap's select published nothing more than the selection.
    pub fn double_tap(&mut self, x: f64, y: f64) -> TapOutcome {
        self.tap_dispatch(x, y, true, None)
    }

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
        // Tags slice 3: an open tag-create capture swallows the next tap
        // the same way — cancel first (an edit abandoned by tapping away
        // must not create anything or trigger anything else).
        if self.tag_create.is_some() {
            self.cancel_tag_create();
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
        // Drive slice 2: an open drive rename capture swallows the next
        // tap the same way — an edit abandoned by tapping away must not
        // rename anything or trigger anything else.
        if self.drive_rename.is_some() {
            self.cancel_drive_rename();
            return self.outcome(1);
        }
        // Drive slice 7: the header menu — Create folder opens the
        // capture, Start session publishes the create-with-file
        // observable; a tap anywhere else closes it.
        if self.drive_header_menu.is_some() {
            if let Some(option) = self.drive_header_option_at(x, y) {
                self.execute_drive_header_option(&option);
                return self.outcome(1);
            }
            self.drive_header_menu = None;
            self.last_action = "drive-header-close".to_string();
            return self.outcome(1);
        }
        // Drive slice 6: the selection bar's menu — a tap on an option
        // acts; the delete's choice lands as the confirm step (the menu's
        // second state, React's ConfirmationDialog semantics); a tap
        // anywhere else closes it.
        if self.drive_bar_menu.is_some() {
            if let Some(option) = self.drive_bar_option_at(x, y) {
                self.execute_drive_bar_option(&option);
                return self.outcome(1);
            }
            self.drive_bar_menu = None;
            self.drive_bar_confirm = None;
            self.last_action = "drive-bar-close".to_string();
            return self.outcome(1);
        }
        // Drive slice 3: the share panel's row menu — a tap on an option
        // acts (the access upsert, the revoke, the scope confirm); a tap
        // anywhere else closes it.
        if self
            .share_panel
            .as_ref()
            .is_some_and(|panel| panel.row_menu.is_some())
        {
            if let Some(option) = self.share_row_option_at(x, y) {
                self.execute_share_row_option(&option);
                return self.outcome(1);
            }
            if let Some(panel) = self.share_panel.as_mut() {
                panel.row_menu = None;
                panel.pending_org = None;
            }
            self.last_action = "drive-share-menu-close".to_string();
            return self.outcome(1);
        }
        // Drive slice 3: the move picker's root-switch menu — a tap on an
        // option switches the root; a tap anywhere else closes it.
        if self.move_root_menu.is_some() {
            if let Some(option) = self.move_root_option_at(x, y) {
                self.execute_move_root_option(&option);
                return self.outcome(1);
            }
            self.move_root_menu = None;
            self.last_action = "drive-move-root-close".to_string();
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
        // Round 14: the open share dialog — React's SessionShareView as
        // a modal, the topmost surface. With the select open its choice
        // rows route first (a selection emits the round-8 intent shape
        // and closes the dropdown, the dialog stays; a disabled choice
        // emits nothing); a dialog-body tap off the dropdown closes just
        // the dropdown (React's select swallows its outside tap); the
        // trigger toggles the dropdown; the footer copies or closes; an
        // outside-of-dialog tap closes the whole dialog.
        if self.share_dialog.is_some() {
            let inside_dialog = {
                let (dx, dy, dw, dh) = self.share_dialog_box();
                x >= dx && x <= dx + dw && y >= dy && y <= dy + dh
            };
            if self
                .share_dialog
                .as_ref()
                .is_some_and(|dialog| dialog.options_open)
            {
                if let Some((choice, _)) = self.share_choice_at(x, y) {
                    if !choice.disabled {
                        let session_id = self
                            .share_dialog
                            .as_ref()
                            .map(|dialog| dialog.session_id.clone())
                            .unwrap_or_default();
                        if let Some(dialog) = &mut self.share_dialog {
                            dialog.preset = choice.preset.clone();
                            dialog.level = choice.level.clone();
                            dialog.options_open = false;
                        }
                        self.last_action = if choice.preset == "PRIVATE" {
                            format!("share-select:{session_id}:PRIVATE")
                        } else {
                            format!(
                                "share-select:{}:{}:{}",
                                session_id, choice.preset, choice.level
                            )
                        };
                    }
                    return self.outcome(1);
                }
                if inside_dialog {
                    if let Some(dialog) = &mut self.share_dialog {
                        dialog.options_open = false;
                    }
                    return self.outcome(1);
                }
                self.share_dialog = None;
                dismissed = true;
            } else if self
                .share_dialog
                .as_ref()
                .is_some_and(|dialog| dialog.view == ShareView::Files)
            {
                // Round 15: the files view — the back button, the
                // private rows' Share actions, and the Share-all button;
                // anything else inside the dialog is a body hit.
                let (bx, by, bw, bh) = self.share_files_back_rect();
                if x >= bx && x <= bx + bw && y >= by && y <= by + bh {
                    if let Some(dialog) = &mut self.share_dialog {
                        dialog.view = ShareView::Main;
                    }
                    return self.outcome(1);
                }
                let session_id = self
                    .share_dialog
                    .as_ref()
                    .map(|dialog| dialog.session_id.clone())
                    .unwrap_or_default();
                for (file, _, _, action) in self.share_files_rows() {
                    let Some((ax, ay, aw, ah)) = action else {
                        continue;
                    };
                    if x >= ax && x <= ax + aw && y >= ay && y <= ay + ah {
                        self.last_action = format!("share-file:{}:{}", session_id, file.id);
                        return self.outcome(1);
                    }
                }
                if self.share_files_share_all_shown() {
                    let (sx, sy, sw, sh) = self.share_all_rect();
                    if x >= sx && x <= sx + sw && y >= sy && y <= sy + sh {
                        self.last_action = format!("share-file:{session_id}:all");
                        return self.outcome(1);
                    }
                }
                if inside_dialog {
                    return self.outcome(1);
                }
                self.share_dialog = None;
                dismissed = true;
            } else {
                // Round 15: the notice's Review files button opens the
                // files view.
                if self.share_notice_shown() {
                    let (rx, ry, rw, rh) = self.share_review_rect();
                    if x >= rx && x <= rx + rw && y >= ry && y <= ry + rh {
                        if let Some(dialog) = &mut self.share_dialog {
                            dialog.view = ShareView::Files;
                        }
                        return self.outcome(1);
                    }
                }
                let (tx, ty, tw, th) = self.share_dialog_trigger_rect();
                if x >= tx && x <= tx + tw && y >= ty && y <= ty + th {
                    if let Some(dialog) = &mut self.share_dialog {
                        dialog.options_open = true;
                    }
                    return self.outcome(1);
                }
                let (copy, done) = self.share_footer_rects();
                if Self::rect_contains(copy, x, y) {
                    let session_id = self
                        .share_dialog
                        .as_ref()
                        .map(|dialog| dialog.session_id.clone())
                        .unwrap_or_default();
                    self.last_action = format!("share-copy:{session_id}");
                    return self.outcome(1);
                }
                if Self::rect_contains(done, x, y) {
                    self.share_dialog = None;
                    return self.outcome(1);
                }
                if inside_dialog {
                    return self.outcome(1);
                }
                self.share_dialog = None;
                dismissed = true;
            }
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
        // Round 17: the open search dialog routes like the modals — a
        // result tap opens that chat, New chat starts a fresh session,
        // and an inside tap is swallowed.
        if self.search_dialog.is_some() {
            if let Some(index) = self.search_result_at(x, y) {
                let id = self
                    .search_dialog
                    .as_ref()
                    .map(|dialog| dialog.results[index].id.clone())
                    .unwrap_or_default();
                self.close_search();
                self.last_action = format!("search-select:{id}");
                return self.outcome(1);
            }
            if self.search_new_chat_hit(x, y) {
                self.close_search();
                self.begin_new_session();
                self.last_action = "search-new-chat".to_string();
                return self.outcome(1);
            }
            let (dx, dy, dw, dh) = self.search_dialog_box();
            if x >= dx && x <= dx + dw && y >= dy && y <= dy + dh {
                return self.outcome(1);
            }
            self.close_search();
            self.last_action = "search-close".to_string();
            dismissed = true;
            return self.outcome(if dismissed { 1 } else { 0 });
        }
        // Round 13: the open delete dialog is the topmost surface — a
        // choice row selects, the footer buttons confirm or cancel, an
        // outside tap closes (React's outside dismissal), and nothing
        // here deletes by itself: the glue acts on the emitted intents.
        if self.delete_dialog.is_some() {
            if let Some(action) = self.delete_dialog_action_at(x, y) {
                match action {
                    DeleteDialogAction::Choice(choice) => {
                        if let Some(dialog) = &mut self.delete_dialog {
                            dialog.choice = choice;
                        }
                    }
                    DeleteDialogAction::Cancel => {
                        self.delete_dialog = None;
                    }
                    DeleteDialogAction::Continue => {
                        let dialog = self.delete_dialog.take().expect("dialog was open");
                        self.last_action = match dialog.choice {
                            DeleteChoice::Delete => {
                                format!("delete-confirm:{}", dialog.session_id)
                            }
                            DeleteChoice::Move => {
                                format!("delete-continue:{}:move", dialog.session_id)
                            }
                        };
                    }
                }
                return self.outcome(1);
            }
            self.delete_dialog = None;
            dismissed = true;
        }
        // Round 12: the open project card routes like the row menu — an
        // option hit executes (a disabled row emits nothing and keeps
        // the card open), an outside tap closes and keeps going.
        if self.project_menu.is_some() {
            if let Some(option) = self.project_menu_option_at(x, y) {
                if !option.disabled {
                    let session_id = self
                        .project_menu
                        .take()
                        .map(|menu| menu.session_id)
                        .unwrap_or_default();
                    self.last_action = format!("move-select:{}:{}", session_id, option.id);
                }
                return self.outcome(1);
            }
            self.project_menu = None;
            dismissed = true;
        }
        // Workflows parity: the page's own chrome routes before the
        // frame's controls — the confirm card's buttons, the open row
        // menu's options, a tab chip, the search bar, the row's Run
        // pill, a table row; an outside tap keeps dispatching.
        if self.workflows_screen && self.spec.name == "desktop" {
            if self.workflows_delete_confirm.is_some() {
                if let Some(label) = self.workflows_confirm_button_at(x, y) {
                    self.execute_workflows_confirm_button(&label);
                    return self.outcome(1);
                }
                self.workflows_delete_confirm = None;
                self.last_action = "workflow-delete-cancel".to_string();
                return self.outcome(u32::from(dismissed) + 1);
            }
            if self.workflows_row_menu.is_some() {
                if let Some((option, enabled)) = self.workflows_menu_option_at(x, y) {
                    self.execute_workflows_menu_option(&option, enabled);
                    return self.outcome(1);
                }
                self.workflows_row_menu = None;
                self.last_action = "workflows-row-menu-close".to_string();
                return self.outcome(u32::from(dismissed) + 1);
            }
            if let Some(label) = self.workflows_tab_at(x, y) {
                self.select_workflows_tab(label);
                return self.outcome(1);
            }
            // React's filter dropdown: an outside tap closes it and
            // keeps dispatching (the menus' own dismissal rule); while
            // it is open its group rows and checkbox options route
            // first (React keeps the menu open so several filters
            // toggle in one pass), then the trigger itself toggles.
            if self.workflows_filters_open && !self.workflows_trigger_at(x, y) {
                if self.workflows_filter_clear_at(x, y) {
                    self.clear_workflows_filters();
                    return self.outcome(1);
                }
                if let Some((group, _)) = self.workflows_filter_group_at(x, y) {
                    self.workflows_filters_group = if self.workflows_filters_group == Some(group) {
                        None
                    } else {
                        Some(group)
                    };
                    self.last_action = format!("workflows-filter-group:{group}");
                    return self.outcome(1);
                }
                if let Some((value, group)) = self.workflows_filter_option_at(x, y) {
                    self.select_workflows_filter_option(group, &value);
                    return self.outcome(1);
                }
                self.workflows_filters_open = false;
                self.workflows_filters_group = None;
                self.last_action = "workflows-filters-close".to_string();
                dismissed = true;
            }
            if self.workflows_trigger_at(x, y) {
                self.workflows_filters_open = !self.workflows_filters_open;
                self.last_action = if self.workflows_filters_open {
                    "workflows-filters-open"
                } else {
                    "workflows-filters-close"
                }
                .to_string();
                return self.outcome(1);
            }
            if self.workflows_search_at(x, y) {
                if !self.workflows_search_open {
                    self.workflows_search_open = true;
                    self.workflows_search = Some(String::new());
                }
                self.last_action = "workflows-search-open".to_string();
                return self.outcome(1);
            }
            if let Some(index) = self.workflows_run_at(x, y) {
                // The archived mode's Run stays disabled — React's
                // disabled button executes nothing (the affordance stays
                // discoverable; the tooltip copy rides the paint).
                if !self.workflows_show_archived {
                    if let Some(workflow) = self.workflows_active_rows().get(index) {
                        let id = workflow.id.clone();
                        self.set_selection("workflow-row".to_string(), Value::from(index as i64));
                        self.selected_workflow = Some(id.clone());
                        self.last_action = format!("workflow-run-intent:{id}");
                        return self.outcome(1);
                    }
                }
                return self.outcome(1);
            }
            if let Some(index) = self.workflows_row_at(x, y) {
                if let Some(workflow) = self.workflows_active_rows().get(index) {
                    let id = workflow.id.clone();
                    self.set_selection("workflow-row".to_string(), Value::from(index as i64));
                    self.selected_workflow = Some(id.clone());
                    // React's archived row click routes to the
                    // workflow's settings (the Danger zone's page).
                    self.last_action = if self.workflows_show_archived {
                        format!("workflow-settings-intent:{id}")
                    } else {
                        format!("select-workflow-row:{index}")
                    };
                }
            }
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
            // dismisses the open dialog (real-app behavior). The
            // control hit itself reports executed=1, which re-presents.
            // Projects slice 4: the projects search's FOCUS drops the same
            // way; its query stays (React keeps the input's value).
            if self.projects_search_focus && control.id != "projects-search" {
                self.projects_search_focus = false;
            }
            // (Unreachable while the modal is open — the dialog routes
            // first and returns — kept for the control-loop's contract.)
            if self.search_dialog.is_some() && control.id != "sidebar-search" {
                self.close_search();
            }
            self.dispatch(index, x, y, is_double, modifiers);
            return self.outcome(1);
        }
        // Global-search parity: the results page's own regions answer taps
        // while the screen owns the main column.
        if let Some(outcome) = self.dispatch_settings_tap(x, y) {
            return outcome;
        }
        if let Some(outcome) = self.dispatch_search_tap(x, y, is_double, modifiers) {
            return outcome;
        }
        // A complete miss dismisses the open search field too.
        if self.projects_search_focus {
            self.projects_search_focus = false;
        }
        // Drive slice 6: the selection bar's menu opens from the label
        // band's tap (the count row — React's bar's own row) when a
        // selection exists. The band's geometry is stable (right above
        // the rows region), not a live donor — the taps run between
        // composes.
        if self.drive_screen
            && self.drive_file.is_none()
            && self.move_picker.is_none()
            && self.share_panel.is_none()
            && self.drive_bar_menu.is_none()
            && self.drive_header_menu.is_none()
        {
            // The label band (React's bar replaces the title row either
            // way): a selection opens the bar's menu, none opens the
            // header's.
            if let Some(control) = self
                .spec
                .controls
                .iter()
                .find(|c| matches!(c.kind, Kind::Rows(_)))
            {
                let band_top = control.y - MENU_ROW_HEIGHT;
                if y >= band_top && y <= control.y + 4.0 {
                    if self.drive_selected.is_empty() {
                        self.drive_header_menu = Some((x, y));
                        self.last_action = "drive-header-open".to_string();
                    } else {
                        self.drive_bar_menu = Some((x, y));
                        self.last_action = "drive-bar-open".to_string();
                    }
                    return self.outcome(1);
                }
            }
        }
        // A complete miss dismisses the open dialog too.
        if self.search_dialog.is_some() {
            self.close_search();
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

    /// Append typed text — to the rename draft when renaming, to the
    /// tag-create draft when capturing a new tag's name, to the open
    /// search field when the search box is open, to the composer
    /// otherwise.
    pub fn insert_text(&mut self, text: String) -> TapOutcome {
        if let Some(rename) = self.rename.as_mut() {
            rename.draft.push_str(&text);
            self.last_action = "rename-type".to_string();
        } else if self.tag_create.is_some() {
            let draft = self.tag_create.get_or_insert_with(String::new);
            draft.push_str(&text);
            self.last_action = "tag-create-type".to_string();
        } else if let Some(rename) = self.drive_rename.as_mut() {
            rename.draft.push_str(&text);
            self.last_action = "drive-rename-type".to_string();
        } else if self
            .move_picker
            .as_mut()
            .is_some_and(|picker| picker.creating.is_some())
        {
            let draft = self
                .move_picker
                .as_mut()
                .and_then(|picker| picker.creating.as_mut())
                .unwrap();
            draft.push_str(&text);
            self.last_action = "drive-move-create-type".to_string();
        } else if self
            .share_panel
            .as_mut()
            .is_some_and(|panel| panel.invite.is_some())
        {
            let draft = self
                .share_panel
                .as_mut()
                .and_then(|panel| panel.invite.as_mut())
                .unwrap();
            draft.push_str(&text);
            self.last_action = "drive-share-invite-type".to_string();
        } else if let Some(draft) = self.drive_create_draft.as_mut() {
            draft.push_str(&text);
            self.last_action = "drive-create-type".to_string();
        } else if let Some(search) = self.drive_search.as_mut() {
            search.draft.push_str(&text);
            self.last_action = format!("drive-search:{}", search.draft);
        } else if let Some(dialog) = self.search_dialog.as_mut() {
            // Round 17: the dialog's input is the active field — the
            // query takes the text (React's command input).
            dialog.query.push_str(&text);
            self.last_action = format!("search:{}", dialog.query);
        } else if self.project_create.is_some() {
            let draft = self.project_create.get_or_insert_with(String::new);
            draft.push_str(&text);
            self.last_action = "project-create-type".to_string();
        } else if self.projects_search_focus {
            self.projects_search.push_str(&text);
            self.last_action = "projects-search-type".to_string();
        } else if let Some(edit) = self.pdf_edit.as_mut() {
            // The house input pattern: the pdf fields' context receives
            // the typing while it owns the input.
            edit.draft.push_str(&text);
            self.last_action = "pdf-edit-type".to_string();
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
        } else if self.tag_create.is_some() {
            self.tag_create = Some(text);
            self.last_action = "tag-create-type".to_string();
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
        } else if self.workflows_search_open {
            // Workflows parity: the page's own search field takes the
            // hidden input's full value while it is open.
            self.workflows_search = Some(text);
            self.last_action = format!(
                "search:{}",
                self.workflows_search.clone().unwrap_or_default()
            );
        } else if let Some(rename) = self.drive_rename.as_mut() {
            rename.draft = text;
            self.last_action = "drive-rename-type".to_string();
        } else if self
            .move_picker
            .as_mut()
            .is_some_and(|picker| picker.creating.is_some())
        {
            let draft = self
                .move_picker
                .as_mut()
                .and_then(|picker| picker.creating.as_mut())
                .unwrap();
            *draft = text;
            self.last_action = "drive-move-create-type".to_string();
        } else if self
            .share_panel
            .as_mut()
            .is_some_and(|panel| panel.invite.is_some())
        {
            let draft = self
                .share_panel
                .as_mut()
                .and_then(|panel| panel.invite.as_mut())
                .unwrap();
            *draft = text;
            self.last_action = "drive-share-invite-type".to_string();
        } else if let Some(draft) = self.drive_create_draft.as_mut() {
            *draft = text;
            self.last_action = "drive-create-type".to_string();
        } else if let Some(dialog) = self.search_dialog.as_mut() {
            dialog.query = text;
            self.last_action = format!("search:{}", dialog.query);
        } else if self.project_create.is_some() {
            self.project_create = Some(text);
            self.last_action = "project-create-type".to_string();
        } else if self.projects_search_focus {
            self.projects_search = text;
            self.last_action = "projects-search-type".to_string();
        } else if let Some(edit) = self.pdf_edit.as_mut() {
            edit.draft = text;
            self.last_action = "pdf-edit-type".to_string();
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
        // Tags slice 3: the previous tag-create commit is consumed by the
        // next submit (one-shot semantics for the glue's observer).
        self.tag_create_committed.take();
        // Tags slice 3: an open tag-create owns Enter the same way — the
        // commit (an empty draft cancels, the rename's own rule), never a
        // send.
        if let Some(draft) = self.tag_create.take() {
            let name = draft.trim().to_string();
            if name.is_empty() {
                // An empty draft cancels — a blank name never commits.
                self.focus = false;
                self.last_action = "tag-create-cancel".to_string();
                return self.outcome(1);
            }
            self.tag_create_committed = Some(name);
            self.focus = false;
            self.last_action = "tag-create-commit".to_string();
            return self.outcome(1);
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
        // Drive slice 2: the same one-shot rule for the drive rename.
        self.drive_rename_committed.take();
        if let Some(rename) = self.drive_rename.take() {
            let name = rename.draft.trim().to_string();
            if name.is_empty() {
                // An empty draft cancels — a blank name never commits.
                self.focus = false;
                self.last_action = "drive-rename-cancel".to_string();
                return self.outcome(1);
            }
            self.drive_rename_committed = Some((rename.file_id, name));
            self.focus = false;
            self.last_action = "drive-rename-commit".to_string();
            return self.outcome(1);
        }
        // Drive slice 3: the move picker's create-folder capture owns
        // Enter the same way — the commit (an empty draft cancels), the
        // one-shot observable carrying the parent folder's id.
        self.move_create_committed.take();
        if let Some(draft) = self
            .move_picker
            .as_mut()
            .and_then(|picker| picker.creating.take())
        {
            let name = draft.trim().to_string();
            self.focus = false;
            if name.is_empty() {
                self.last_action = "drive-move-create-cancel".to_string();
                return self.outcome(1);
            }
            let parent = self
                .move_picker
                .as_ref()
                .and_then(|picker| picker.target.as_ref().map(|t| t.id.clone()))
                .unwrap_or_default();
            self.move_create_committed = Some((parent, name));
            self.last_action = "drive-move-create-commit".to_string();
            return self.outcome(1);
        }
        // Drive slice 11: the drive search capture owns Enter — the
        // HIGHLIGHTED suggestion opens (React's selectedIndex rule) and a
        // bare Enter submits to /search?q= (the global results page's
        // intent — the page lands in the parallel worker's PR); an empty
        // draft is a recorded no-op (React's rule on Drive pages).
        if let Some(search) = self.drive_search.take() {
            self.focus = false;
            let highlighted = search
                .cursor
                .and_then(|cursor| search.results.get(cursor))
                .cloned();
            if let Some(hit) = highlighted {
                self.open_drive_hit(hit);
                return self.outcome(1);
            }
            let query = search.draft.trim().to_string();
            if query.is_empty() {
                self.last_action = "drive-search-empty".to_string();
                return self.outcome(1);
            }
            // React's scoped submit (FileSearchBar.handleSearch): the
            // header hands the bar the current integration's service, so a
            // scoped submit carries it — the driveSearchSubmitIntent
            // contract (the dev-alec producer composer): the trimmed
            // query, then the TAB-slug suffix when the drive screen is
            // scoped; the consumer splits at the LAST tab (a trimmed query
            // can never end in one). Unscoped stays byte-identical to the
            // pre-suffix publish.
            let mut intent = format!("drive-search-submit:{query}");
            if let Some(slug) =
                drive_scope_slug(self.drive_target.as_ref(), &self.drive_integrations)
            {
                intent.push('\t');
                intent.push_str(&slug);
            }
            self.last_action = intent;
            return self.outcome(1);
        }
        // Drive slice 7: the list-level create capture owns Enter the same
        // way — the commit (an empty draft cancels), the one-shot
        // observable carrying the viewed folder as the parent.
        self.drive_create_committed.take();
        if let Some(draft) = self.drive_create_draft.take() {
            let name = draft.trim().to_string();
            self.focus = false;
            if name.is_empty() {
                self.last_action = "drive-create-cancel".to_string();
                return self.outcome(1);
            }
            let parent = self
                .drive_target
                .as_ref()
                .map(|target| target.id.clone())
                .unwrap_or_default();
            self.drive_create_committed = Some((parent, name));
            self.last_action = "drive-create-commit".to_string();
            return self.outcome(1);
        }
        // Drive slice 3: the share panel's invite capture owns Enter the
        // same way — the commit (an empty draft cancels), the one-shot
        // observable carrying the email and the access level.
        self.share_invite_committed.take();
        if let Some(panel) = self.share_panel.as_mut() {
            // React's combobox: Enter selects the HIGHLIGHTED match when
            // the arrows moved; otherwise the typed draft commits.
            let highlighted = panel
                .invite_cursor
                .and_then(|cursor| panel.suggestions.get(cursor))
                .map(|person| person.email.clone());
            if let Some(email) = highlighted {
                // React's combobox: the selection FILLS the input (the
                // invite itself fires on the confirm).
                panel.invite = Some(email);
                panel.invite_cursor = None;
                panel.suggestions.clear();
                self.last_action = "drive-share-invite-pick".to_string();
                return self.outcome(1);
            }
        }
        if let Some(draft) = self
            .share_panel
            .as_mut()
            .and_then(|panel| panel.invite.take())
        {
            let email = draft.trim().to_string();
            self.focus = false;
            if email.is_empty() {
                self.last_action = "drive-share-invite-cancel".to_string();
                return self.outcome(1);
            }
            let access = self
                .share_panel
                .as_ref()
                .map(|panel| panel.invite_access)
                .unwrap_or("view");
            self.share_invite_committed = Some((email, access.to_string()));
            self.last_action = "drive-share-invite-commit".to_string();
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
        // The house input pattern: an open pdf edit owns Enter — the
        // commit (validated per the field), never a send. The edit ends
        // whether the draft applied, dropped, or was rejected.
        if self.pdf_edit.is_some() {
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
        // Settings parity: the settings pages carry no row menus — a
        // long-press on the covered main column dispatches nothing (the
        // covered chat rows must not open through the pages); the
        // sidebar's own rows keep their menus (React's sidebar persists).
        if self.settings_screen && self.spec.name == "desktop" && x >= 276.0 {
            return self.outcome(0);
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
        // Workflows parity: the page's own menus route first — an open
        // confirm card or row menu resolves (an option hit executes, an
        // outside press closes), then a long-press on a visible table
        // row opens the row's menu. The sidebar's session rows keep
        // their own menus (React's sidebar persists on the page).
        if self.workflows_delete_confirm.is_some() {
            if let Some(label) = self.workflows_confirm_button_at(x, y) {
                self.execute_workflows_confirm_button(&label);
                return self.outcome(1);
            }
            self.workflows_delete_confirm = None;
            self.last_action = "workflow-delete-cancel".to_string();
            return self.outcome(1);
        }
        if self.workflows_row_menu.is_some() {
            if let Some((option, enabled)) = self.workflows_menu_option_at(x, y) {
                self.execute_workflows_menu_option(&option, enabled);
                return self.outcome(1);
            }
            self.workflows_row_menu = None;
            self.last_action = "workflows-row-menu-close".to_string();
            return self.outcome(1);
        }
        if self.workflows_screen && self.spec.name == "desktop" {
            if let Some(index) = self.workflows_row_at(x, y) {
                if let Some(workflow) = self.workflows_active_rows().get(index) {
                    let id = workflow.id.clone();
                    self.workflows_row_menu = Some(WorkflowsRowMenu {
                        workflow_id: id,
                        anchor: (x, y),
                    });
                    self.last_action = "workflows-row-menu-open".to_string();
                    return self.outcome(1);
                }
            }
        }
        // Round 12: a long-press dismisses the open project card first —
        // one gesture, one menu (React closes the submenu likewise).
        self.project_menu = None;
        if self.project_create.is_some() {
            self.cancel_project_create();
            return self.outcome(1);
        }
        if self.row_menu.is_some() {
            if let Some(option) = self.row_menu_option_at(x, y) {
                self.execute_row_menu_option(&option);
                return self.outcome(1);
            }
            // A long-press on another row swaps the menu to it (the
            // press sits inside the open card, off every option); a
            // press nowhere closes.
            if let Some(index) = self.row_index_at(x, y) {
                self.row_menu = Some(RowMenu {
                    session_id: self.combined_row_id(index).unwrap_or_default(),
                    anchor: (x, y),
                });
                self.last_action = "row-menu-open".to_string();
                return self.outcome(1);
            }
            self.row_menu = None;
            self.last_action = "row-menu-close".to_string();
            return self.outcome(1);
        }
        match self.row_index_at(x, y) {
            Some(index) => {
                self.row_menu = Some(RowMenu {
                    session_id: self.combined_row_id(index).unwrap_or_default(),
                    anchor: (x, y),
                });
                self.last_action = "row-menu-open".to_string();
                self.outcome(1)
            }
            None => self.outcome(0),
        }
    }

    /// Open or drive the drive row menu (React's FileListRowActionMenu,
    /// the sessions row menu's card idiom): the first call opens the menu
    /// anchored at the point when a drive row is there; a follow-up call
    /// taps an option (or confirms/cancels the delete step) or closes.
    /// No-op when the drive list doesn't own the region.
    pub fn drive_row_menu(&mut self, x: f64, y: f64) -> TapOutcome {
        if self.drive_row_menu.is_some() {
            if let Some(option) = self.drive_menu_option_at(x, y) {
                self.execute_drive_menu_option(&option);
                return self.outcome(1);
            }
            self.drive_row_menu = None;
            self.last_action = "drive-menu-close".to_string();
            return self.outcome(1);
        }
        if !self.drive_screen || self.drive_file.is_some() {
            return self.outcome(0);
        }
        match self.drive_row_index_at(x, y) {
            Some(index) => {
                let file_id = self.drive_rows[index].id.clone();
                self.drive_row_menu = Some(DriveRowMenu {
                    file_id,
                    anchor: (x, y),
                    confirming_delete: false,
                });
                self.last_action = "drive-menu-open".to_string();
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

    /// Cancel the open tag-create capture (Escape / blur / a tap away /
    /// an empty commit). Nothing is created; the commit observable stays
    /// null. A no-op when nothing captures.
    pub fn cancel_tag_create(&mut self) -> TapOutcome {
        if self.tag_create.take().is_none() {
            return self.outcome(0);
        }
        self.focus = false;
        self.last_action = "tag-create-cancel".to_string();
        self.outcome(1)
    }

    /// Cancel the open drive rename capture (Escape / blur / a tap away /
    /// an empty commit). The row keeps its name; the commit observable
    /// stays null. A no-op when nothing captures.
    pub fn cancel_drive_rename(&mut self) -> TapOutcome {
        if self.drive_rename.take().is_none() {
            return self.outcome(0);
        }
        self.focus = false;
        self.last_action = "drive-rename-cancel".to_string();
        self.outcome(1)
    }

    // ── Round 8 (PLT-4026): the five flags, state in Rust; I/O in the ────
    // glue through the thin drive-next invoker surface.

    /// Flag 1 — adopt `searchSessionsAction` results
    /// (`[{id, title, updatedAt}]`), painted while the search field is
    /// open. Returns the adopted count; garbage adopts nothing.
    /// Flag 1 — adopt `searchSessionsAction`'s results
    /// (`[{id, title, updatedAt}]`) into the open dialog. Returns the
    /// adopted count; fail-closed: garbage adopts nothing and leaves the
    /// prior list intact.
    pub fn apply_search_results(&mut self, results_json: String) -> u32 {
        let Ok(rows) = serde_json::from_str::<Value>(&results_json) else {
            return 0;
        };
        let Some(items) = rows.as_array() else {
            return 0;
        };
        let parsed: Vec<SearchRow> = items
            .iter()
            .filter_map(|item| {
                let id = item.get("id")?.as_str()?.trim().to_string();
                if id.is_empty() {
                    return None;
                }
                let title = item
                    .get("title")
                    .and_then(Value::as_str)
                    .map(|t| t.trim().to_string())
                    .filter(|t| !t.is_empty())
                    .unwrap_or_else(|| "New chat".to_string());
                let updated_ms = item
                    .get("updatedAt")
                    .and_then(Value::as_str)
                    .and_then(iso8601_to_epoch_ms)
                    .unwrap_or(f64::NAN);
                Some(SearchRow {
                    id,
                    title,
                    updated_ms,
                })
            })
            .collect();
        let count = parsed.len() as u32;
        // The dialog's list is bounded — React scrolls a 60vh list; the
        // shell paints sixteen rows (the modal's visible band).
        if let Some(dialog) = &mut self.search_dialog {
            dialog.results = parsed.into_iter().take(16).collect();
            dialog.applied_query = dialog.query.trim().to_string();
            dialog.loading = false;
        }
        count
    }

    /// Round 18: the search clock — now and the viewer's LOCAL midnight
    /// (the glue feeds both per search; React groups days in the
    /// viewer's zone). Returns whether the clock changed.
    pub fn set_search_day_boundary(&mut self, now_ms: f64, midnight_ms: f64) -> bool {
        let changed = self.search_now_ms != now_ms || self.search_midnight_ms != midnight_ms;
        self.search_now_ms = now_ms;
        self.search_midnight_ms = midnight_ms;
        changed
    }

    /// React's groupSessionsByDate bucket for one result: the labels in
    /// React's order; an unset clock buckets to "" (no group label
    /// paints), and a NaN timestamp — a malformed updatedAt reads NaN
    /// exactly like `new Date(bad).getTime()` — falls to Older.
    fn search_bucket_of(&self, updated_ms: f64) -> &'static str {
        if self.search_midnight_ms <= 0.0 {
            return "";
        }
        const DAY: f64 = 86_400_000.0;
        let midnight = self.search_midnight_ms;
        if updated_ms >= midnight {
            "Today"
        } else if updated_ms >= midnight - DAY {
            "Yesterday"
        } else if updated_ms >= midnight - 7.0 * DAY {
            "Previous 7 Days"
        } else if updated_ms >= midnight - 30.0 * DAY {
            "Previous 30 Days"
        } else {
            "Older"
        }
    }

    /// React's formatRelativeTimeShort (showAgo default true): the
    /// short vocabulary, then the absolute UTC date past a week.
    fn search_stamp_of(&self, updated_ms: f64) -> String {
        if updated_ms.is_nan() {
            return "Invalid date".to_string();
        }
        let now = if self.search_now_ms.is_nan() {
            0.0
        } else {
            self.search_now_ms
        };
        let diff_ms = (now - updated_ms).max(0.0);
        let diff_mins = (diff_ms / 60_000.0).floor() as i64;
        let diff_hours = (diff_ms / 3_600_000.0).floor() as i64;
        let diff_days = (diff_ms / 86_400_000.0).floor() as i64;
        if diff_mins < 1 {
            return "just now".to_string();
        }
        if diff_mins < 60 {
            return format!("{diff_mins}m ago");
        }
        if diff_hours < 24 {
            return format!("{diff_hours}h ago");
        }
        if diff_days < 7 {
            return format!("{diff_days}d ago");
        }
        utc_absolute_date(updated_ms)
    }

    /// Round 17: the glue's search-in-flight flag — React shows
    /// "Searching…" while a request runs with no results yet.
    pub fn set_search_loading(&mut self, loading: bool) -> bool {
        let Some(dialog) = self.search_dialog.as_mut() else {
            return false;
        };
        let changed = dialog.loading != loading;
        dialog.loading = loading;
        changed
    }

    /// Flag 2 — adopt `listPins` results (session pins only; the compile
    /// has no project-row region, so project pins stay state-only for
    /// now). Returns the adopted session-pin count; garbage adopts
    /// nothing. An empty payload clears the section.
    pub fn apply_pins(&mut self, pins_json: String) -> u32 {
        let Ok(items) = serde_json::from_str::<Value>(&pins_json) else {
            return 0;
        };
        let Some(array) = items.as_array() else {
            return 0;
        };
        let mut parsed: Vec<PinRow> = array
            .iter()
            .filter(|item| item.get("itemType").and_then(Value::as_str) == Some("session"))
            .filter_map(|item| {
                let id = item.get("itemId")?.as_str()?.trim().to_string();
                if id.is_empty() {
                    return None;
                }
                let title = item
                    .get("title")
                    .and_then(Value::as_str)
                    .map(|t| t.trim().to_string())
                    .filter(|t| !t.is_empty())
                    .unwrap_or_else(|| "New chat".to_string());
                let updated_ms = item
                    .get("updatedAt")
                    .and_then(Value::as_str)
                    .and_then(iso8601_to_epoch_ms)
                    .unwrap_or(f64::INFINITY);
                Some(PinRow {
                    id,
                    title,
                    status: item
                        .get("sessionStatus")
                        .and_then(Value::as_str)
                        .unwrap_or("finished")
                        .to_string(),
                    updated_ms,
                })
            })
            .collect();
        // Round 10: recency order — a pin whose activity is still
        // resolving (no updatedAt) sorts first, then newest updatedAt
        // first (React's comparePrioritizedFirstByRecency for the
        // sessions group; stable, so ties keep the served order).
        parsed.sort_by(|a, b| b.updated_ms.total_cmp(&a.updated_ms));
        let count = parsed.len() as u32;
        self.pins = parsed;
        count
    }

    /// Round 12 — adopt `getWritableProjects`
    /// (`[{id, name, rootFolderFileId}]`) — the Add-to-project card's
    /// rows, in their served order. Returns the adopted count;
    /// fail-closed: garbage adopts nothing and leaves the list intact.
    pub fn apply_writable_projects(&mut self, projects_json: String) -> u32 {
        let Ok(items) = serde_json::from_str::<Value>(&projects_json) else {
            return 0;
        };
        let Some(array) = items.as_array() else {
            return 0;
        };
        let parsed: Vec<ProjectOption> = array
            .iter()
            .filter_map(|item| {
                let id = item.get("id")?.as_str()?.trim().to_string();
                if id.is_empty() {
                    return None;
                }
                let name = item
                    .get("name")
                    .and_then(Value::as_str)
                    .map(|n| n.trim().to_string())
                    .filter(|n| !n.is_empty())
                    .unwrap_or_else(|| id.clone());
                Some(ProjectOption {
                    id,
                    name,
                    current: false,
                    disabled: false,
                })
            })
            .collect();
        let count = parsed.len() as u32;
        self.writable_projects = parsed;
        count
    }

    /// The Add-to-project card's options: the adopted writable projects;
    /// none adopted renders React's exact disabled placeholder row.
    fn project_menu_options(&self) -> Vec<ProjectOption> {
        if self.writable_projects.is_empty() {
            return vec![ProjectOption {
                id: String::new(),
                name: "No projects available".to_string(),
                current: false,
                disabled: true,
            }];
        }
        self.writable_projects.clone()
    }

    /// Round 13 — open the delete confirmation from the glue's uploads
    /// check (`{sessionId, uploads: {fileIds, itemNoun}}`). React opens
    /// the dialog only when uploads exist, so an empty or missing
    /// uploads payload (and garbage) opens nothing — the caller deletes
    /// immediately instead. Returns whether the dialog opened.
    pub fn open_delete_dialog(&mut self, state_json: String) -> bool {
        let Ok(value) = serde_json::from_str::<Value>(&state_json) else {
            return false;
        };
        let Some(session_id) = value
            .get("sessionId")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(str::to_string)
        else {
            return false;
        };
        let Some(uploads) = value.get("uploads").filter(|uploads| uploads.is_object()) else {
            return false;
        };
        let Some(count) = uploads
            .get("fileIds")
            .and_then(Value::as_array)
            .map(|ids| ids.len() as u32)
            .filter(|count| *count > 0)
        else {
            return false;
        };
        let noun = match uploads.get("itemNoun").and_then(Value::as_str) {
            Some("folder") => {
                if count == 1 {
                    "folder"
                } else {
                    "folders"
                }
            }
            _ => {
                if count == 1 {
                    "file"
                } else {
                    "files"
                }
            }
        };
        self.delete_dialog = Some(DeleteDialog {
            session_id,
            count,
            noun: noun.to_string(),
            choice: DeleteChoice::Move,
        });
        true
    }

    /// Flag 3 — store the server-provided model picker rows
    /// (`getPickerOptions`: `{models: [{value, label}], defaultModel}`).
    /// "Auto" leads the list; each row keeps its served VALUE (what the
    /// launch paths send) alongside its display label. Returns whether
    /// the rows changed. Without a call (the invoker unserved) the
    /// compiled demo rows stay.
    pub fn set_model_options(&mut self, options_json: String) -> bool {
        let Ok(value) = serde_json::from_str::<Value>(&options_json) else {
            return false;
        };
        let Some(models) = value.get("models").and_then(Value::as_array) else {
            return false;
        };
        let mut rows: Vec<(String, String)> = vec![("Auto".to_string(), "auto".to_string())];
        for model in models {
            // The served row: `value` is the ModelName the launch paths
            // send back; `label` is the display row (fallback to value).
            let Some(row_value) = model
                .get("value")
                .or_else(|| model.get("name"))
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|v| !v.is_empty())
                .map(str::to_string)
            else {
                continue;
            };
            let label = model
                .get("label")
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|l| !l.is_empty())
                .unwrap_or(row_value.as_str())
                .to_string();
            if !rows.iter().any(|(_, v)| *v == row_value) {
                rows.push((label, row_value));
            }
        }
        if rows.len() < 2 {
            return false;
        }
        let changed = self.model_options.as_ref() != Some(&rows);
        self.model_options = Some(rows);
        changed
    }

    /// Flag 4 — open the share surface with `getSessionSharingState`'s
    /// result. Round 14: React's SessionShareView as a modal — the
    /// loaded sharing state, the General access select (closed), the
    /// copy-link flip reset. A private session normalizes its level to
    /// READ (it has no audience).
    pub fn open_share_dialog(&mut self, state_json: String) -> bool {
        let Ok(value) = serde_json::from_str::<Value>(&state_json) else {
            return false;
        };
        let Some(session_id) = value
            .get("sessionId")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|id| !id.is_empty())
            .map(str::to_string)
        else {
            return false;
        };
        let preset = value
            .pointer("/sharing/preset")
            .and_then(Value::as_str)
            .unwrap_or("PRIVATE")
            .trim()
            .to_string();
        let level = match value.pointer("/sharing/level").and_then(Value::as_str) {
            Some(level) if !level.trim().is_empty() => level.trim().to_string(),
            _ => "READ".to_string(),
        };
        let can_collaborate = value
            .get("canCollaborate")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        let owner_name = value
            .pointer("/owner/name")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        let owner_email = value
            .pointer("/owner/email")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        self.share_dialog = Some(ShareDialog {
            session_id,
            preset,
            level,
            can_collaborate,
            owner_name,
            owner_email,
            options_open: false,
            copied: false,
            view: ShareView::Main,
            visibility: None,
        });
        self.last_action = "share-dialog-open".to_string();
        true
    }

    /// Round 15 — adopt `getSessionFileVisibilityInfo`'s result while the
    /// share dialog is open (`{privateUploadFiles, sharedUploadFiles,
    /// externalIntegrationFiles}`, each `[{id, name, kind}]`). Returns
    /// the adopted file count; fail-closed: garbage adopts nothing and
    /// leaves the prior list intact.
    pub fn apply_share_visibility(&mut self, visibility_json: String) -> u32 {
        if self.share_dialog.is_none() {
            return 0;
        }
        let Ok(value) = serde_json::from_str::<Value>(&visibility_json) else {
            return 0;
        };
        if !value.is_object() {
            return 0;
        }
        let parse_list = |key: &str| -> Vec<ShareFile> {
            value
                .get(key)
                .and_then(Value::as_array)
                .map(|rows| {
                    rows.iter()
                        .filter_map(|row| {
                            let id = row.get("id")?.as_str()?.trim().to_string();
                            if id.is_empty() {
                                return None;
                            }
                            let name = row
                                .get("name")
                                .and_then(Value::as_str)
                                .unwrap_or("")
                                .trim()
                                .to_string();
                            Some(ShareFile { id, name })
                        })
                        .collect()
                })
                .unwrap_or_default()
        };
        let visibility = ShareVisibility {
            private: parse_list("privateUploadFiles"),
            shared: parse_list("sharedUploadFiles"),
            external: parse_list("externalIntegrationFiles"),
        };
        let count =
            (visibility.private.len() + visibility.shared.len() + visibility.external.len()) as u32;
        if let Some(dialog) = &mut self.share_dialog {
            dialog.visibility = Some(visibility);
        }
        count
    }

    /// Round 15: switch the dialog's view (React's Review files / back
    /// navigation). Returns whether the view changed.
    pub fn set_share_view(&mut self, view: &str) -> bool {
        let next = match view.trim() {
            "files" => ShareView::Files,
            "main" => ShareView::Main,
            _ => return false,
        };
        let Some(dialog) = self.share_dialog.as_mut() else {
            return false;
        };
        let changed = dialog.view != next;
        dialog.view = next;
        changed
    }

    /// Round 14: the copy-link button's flip — the glue writes the
    /// clipboard and reports back; React reverts after two seconds.
    pub fn set_share_link_copied(&mut self, copied: bool) -> bool {
        let Some(dialog) = self.share_dialog.as_mut() else {
            return false;
        };
        let changed = dialog.copied != copied;
        dialog.copied = copied;
        changed
    }

    /// Round 14: the instance's self-serve mode — the ORG copy's source.
    /// Returns whether the mode changed (the glue re-presents when it
    /// did).
    pub fn set_self_serve_mode(&mut self, self_serve: bool) -> bool {
        let changed = self.self_serve != self_serve;
        self.self_serve = self_serve;
        changed
    }

    /// Round 19: restore the sticky composer model — the glue reads the
    /// persisted preference (React's model-preference-storage keys) and
    /// hands the VALUE here; React's isPickable gate decides: "auto" is
    /// always pickable, a concrete model must be a served picker VALUE.
    /// The chip repaints the restored row's display label (React's
    /// getModelDisplayName). Returns whether the selection changed.
    pub fn set_selected_model(&mut self, model: String) -> bool {
        let model = model.trim().to_string();
        if model.is_empty() {
            return false;
        }
        let is_auto = model == "auto";
        let label = if is_auto {
            Some("Auto".to_string())
        } else {
            self.model_options.as_ref().and_then(|rows| {
                rows.iter()
                    .find(|(_, value)| *value == model)
                    .map(|(label, _)| label.clone())
            })
        };
        let Some(label) = label else {
            return false;
        };
        let changed = self.selected_model != model;
        self.selected_model = model;
        self.chip_label = Some(label);
        changed
    }

    /// React's buildGeneralAccessChoices, ported for the home surface
    /// (hasProject is false there — the project rows only ride a
    /// PROJECT-preset current state, which the home list never serves).
    fn share_choices(&self) -> Vec<ShareChoice> {
        let Some(dialog) = &self.share_dialog else {
            return Vec::new();
        };
        let can = dialog.can_collaborate;
        let current_preset = dialog.preset.as_str();
        let current_level = dialog.level.as_str();
        let include_project = current_preset == "PROJECT";
        let show_write =
            |preset: &str| can || (current_preset == preset && current_level == "WRITE");
        let (org_view, org_chat) = if self.self_serve {
            (
                (
                    "Anyone with the link can view",
                    "Anyone signed in with the link can view this session.",
                ),
                (
                    "Anyone with the link can chat",
                    "Anyone signed in with the link can view and send messages.",
                ),
            )
        } else {
            (
                (
                    "Everyone at your organization can view",
                    "Anyone in your org can view this session and its uploads.",
                ),
                (
                    "Everyone at your organization can chat",
                    "Anyone in your org can view and send messages in this session.",
                ),
            )
        };
        let mut choices = vec![ShareChoice {
            value: "PRIVATE:READ".to_string(),
            preset: "PRIVATE".to_string(),
            level: "READ".to_string(),
            label: "Private".to_string(),
            description: "Only you can access this session.".to_string(),
            disabled: false,
        }];
        if include_project {
            choices.push(ShareChoice {
                value: "PROJECT:READ".to_string(),
                preset: "PROJECT".to_string(),
                level: "READ".to_string(),
                label: "Project members can view".to_string(),
                description: "Project members can view this session and its uploads.".to_string(),
                disabled: false,
            });
            if show_write("PROJECT") {
                choices.push(ShareChoice {
                    value: "PROJECT:WRITE".to_string(),
                    preset: "PROJECT".to_string(),
                    level: "WRITE".to_string(),
                    label: "Project members can chat".to_string(),
                    description: "Project members can view and send messages in this session."
                        .to_string(),
                    disabled: !can,
                });
            }
        }
        choices.push(ShareChoice {
            value: "ORG:READ".to_string(),
            preset: "ORG".to_string(),
            level: "READ".to_string(),
            label: org_view.0.to_string(),
            description: org_view.1.to_string(),
            disabled: false,
        });
        if show_write("ORG") {
            choices.push(ShareChoice {
                value: "ORG:WRITE".to_string(),
                preset: "ORG".to_string(),
                level: "WRITE".to_string(),
                label: org_chat.0.to_string(),
                description: org_chat.1.to_string(),
                disabled: !can,
            });
        }
        choices
    }

    /// Flag 5 — merge `getChatHistoryAction`'s interactive chats
    /// (`{success, chatHistory: [...]}`) into the session list. Existing
    /// rows update in place (a list-watch frame may have announced one
    /// already); interactive rows sort ahead of the background agents.
    /// Returns the adopted/updated chat count; garbage merges nothing.
    pub fn merge_chat_history(&mut self, history_json: String) -> u32 {
        let Ok(value) = serde_json::from_str::<Value>(&history_json) else {
            return 0;
        };
        if value.get("success").and_then(Value::as_bool) != Some(true) {
            return 0;
        }
        let Some(items) = value.get("chatHistory").and_then(Value::as_array) else {
            return 0;
        };
        let mut merged = 0;
        for item in items {
            let Some(id) = item
                .get("id")
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|id| !id.is_empty())
                .map(str::to_string)
            else {
                continue;
            };
            let title = item
                .get("title")
                .and_then(Value::as_str)
                .map(|t| t.trim().to_string())
                .filter(|t| !t.is_empty())
                .unwrap_or_else(|| "New chat".to_string());
            let status = item
                .get("sessionStatus")
                .or_else(|| item.get("status"))
                .and_then(Value::as_str)
                .unwrap_or("finished")
                .to_string();
            match self.sessions.iter_mut().find(|row| row.id == id) {
                Some(row) => {
                    let changed = row.title != title
                        || row.status != status
                        || row.kind != SessionKind::Interactive;
                    if changed {
                        merged += 1;
                    }
                    row.title = title;
                    row.status = status;
                    row.kind = SessionKind::Interactive;
                }
                None => {
                    self.sessions.push(SessionRow {
                        id,
                        title,
                        status,
                        subtitle: String::new(),
                        kind: SessionKind::Interactive,
                    });
                    merged += 1;
                }
            }
        }
        if merged > 0 {
            // Interactive chats first (they are the React app's main
            // list), preserving each group's own order.
            self.sessions
                .sort_by_key(|row| row.kind == SessionKind::Background);
        }
        merged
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
        } else if self.tag_create.is_some() {
            Value::from("tag-create")
        } else if self.project_create.is_some() {
            Value::from("project-create")
        } else if self.projects_search_focus {
            Value::from("projects-search")
        } else if self.search_dialog.is_some() {
            // Round 17: the dialog's input autofocuses (React's
            // autoFocus).
            Value::from("search-dialog")
        } else if self.pdf_edit.is_some() {
            Value::from("pdf-edit")
        } else {
            self.focus.then_some("composer").into()
        };
        // The workflows surface's structured state, bound before the
        // big literal (the json! macro's recursion budget stays shallow).
        let workflows_rows_json = if self.workflows_screen && self.spec.name == "desktop" {
            let published = self.workflows_active_rows();
            let run_enabled = !self.workflows_show_archived;
            published
                .iter()
                .enumerate()
                .take(WORKFLOWS_TABLE_CAPACITY)
                .map(|(index, _)| {
                    let row_y = 264.0 + index as f64 * WORKFLOWS_ROW_PITCH;
                    let (rx, ry, rw, rh) = Self::workflows_run_rect(row_y);
                    json!({
                        "index": index,
                        "x": 276.0,
                        "y": row_y - 2.0,
                        "width": 1620.0,
                        "height": WORKFLOWS_ROW_PITCH,
                        "run": {
                            "x": rx,
                            "y": ry,
                            "width": rw,
                            "height": rh,
                            "enabled": run_enabled,
                        },
                    })
                })
                .collect::<Vec<_>>()
        } else {
            Vec::new()
        };
        let workflows_tabs_json = self
            .workflows_tabs()
            .into_iter()
            .map(|(label, _, x, y, width, height)| {
                json!({"label": label, "x": x, "y": y, "width": width, "height": height})
            })
            .collect::<Vec<_>>();
        let workflows_filter_groups_json = self
            .workflows_filter_group_rects()
            .into_iter()
            .map(|(id, label, _, x, y, width, height)| {
                json!({"id": id, "label": label, "x": x, "y": y, "width": width, "height": height})
            })
            .collect::<Vec<_>>();
        let workflows_filter_options_json = self
            .workflows_filter_option_rects()
            .into_iter()
            .map(|(value, label, checked, x, y, width, height)| {
                json!({"value": value, "label": label, "checked": checked, "x": x, "y": y,
                       "width": width, "height": height})
            })
            .collect::<Vec<_>>();
        let mut workflows_access_json = Vec::new();
        if self.workflows_access_shared {
            workflows_access_json.push("shared");
        }
        if self.workflows_access_managed {
            workflows_access_json.push("managed");
        }
        let workflows_delete_confirm_json = match &self.workflows_delete_confirm {
            Some(id) => {
                let name = self
                    .workflows_active_rows()
                    .iter()
                    .find(|row| row.id == *id)
                    .map(|row| row.name.clone())
                    .unwrap_or_default();
                let (bx, by, bw, bh) = self.workflows_confirm_box();
                let mut card = json!({
                    "id": id,
                    "name": name,
                    "x": bx,
                    "y": by,
                    "width": bw,
                    "height": bh,
                });
                for (label, x, y, width, height) in self.workflows_confirm_buttons() {
                    card[label.to_lowercase()] =
                        json!({"x": x, "y": y, "width": width, "height": height});
                }
                card
            }
            None => Value::Null,
        };
        let workflows_row_menu_json = match &self.workflows_row_menu {
            Some(menu) => {
                let options = self
                    .workflows_menu_option_rects()
                    .into_iter()
                    .map(|(label, enabled, x, y, width, height)| {
                        json!({"label": label, "enabled": enabled, "x": x, "y": y,
                               "width": width, "height": height})
                    })
                    .collect::<Vec<_>>();
                json!({"workflowId": menu.workflow_id, "options": options})
            }
            None => Value::Null,
        };

        // The delete confirmation's value, built outside the big state
        // macro (the nested json! depth would blow the recursion limit).
        let delete_dialog_json = match &self.delete_dialog {
            Some(dialog) => {
                let (cancel, confirm) = self.delete_dialog_button_rects();
                let (cx, cy, cw, ch) = cancel;
                let (fx, fy, fw, fh) = confirm;
                let confirm_label = if dialog.choice == DeleteChoice::Delete {
                    "Delete chat"
                } else {
                    "Continue"
                };
                let choices = self
                    .delete_dialog_choice_rects()
                    .into_iter()
                    .map(|(choice, x, y, w, h)| {
                        let label = if choice == DeleteChoice::Move {
                            "Move files"
                        } else {
                            "Delete files"
                        };
                        json!({
                            "label": label,
                            "choice": choice.as_str(),
                            "x": x,
                            "y": y,
                            "width": w,
                            "height": h,
                        })
                    })
                    .collect::<Vec<_>>();
                json!({
                    "sessionId": dialog.session_id,
                    "count": dialog.count,
                    "noun": dialog.noun,
                    "choice": dialog.choice.as_str(),
                    "confirmLabel": confirm_label,
                    "choices": choices,
                    "cancel": {"x": cx, "y": cy, "width": cw, "height": ch},
                    "confirm": {"x": fx, "y": fy, "width": fw, "height": fh},
                })
            }
            None => Value::Null,
        };
        // The share dialog's value, likewise built outside the big state
        // macro (the nested json! depth would blow the recursion limit).
        let share_dialog_json = match &self.share_dialog {
            Some(dialog) => {
                let (tx, ty, tw, th) = self.share_dialog_trigger_rect();
                let current_value = format!("{}:{}", dialog.preset, dialog.level);
                let (current_label, current_description) = self
                    .share_choices()
                    .into_iter()
                    .find(|choice| choice.value == current_value)
                    .map(|choice| (choice.label, choice.description))
                    .unwrap_or_else(|| {
                        (
                            "Private".to_string(),
                            "Only you can access this session.".to_string(),
                        )
                    });
                let choices_json = self
                    .share_choice_rects()
                    .into_iter()
                    .map(|(choice, (x, y, w, h))| {
                        json!({
                            "value": choice.value,
                            "label": choice.label,
                            "description": choice.description,
                            "disabled": choice.disabled,
                            "x": x,
                            "y": y,
                            "width": w,
                            "height": h,
                        })
                    })
                    .collect::<Vec<_>>();
                let (copy, done) = self.share_footer_rects();
                let (cx, cy, cw, ch) = copy;
                let (fx, fy, fw, fh) = done;
                let visibility_json = dialog.visibility.as_ref().map(|visibility| {
                    let list = |files: &[ShareFile]| {
                        files
                            .iter()
                            .map(|file| json!({"id": file.id, "name": file.name}))
                            .collect::<Vec<_>>()
                    };
                    json!({
                        "privateUploadFiles": list(&visibility.private),
                        "sharedUploadFiles": list(&visibility.shared),
                        "externalIntegrationFiles": list(&visibility.external),
                    })
                });
                let files_json = if dialog.view == ShareView::Files {
                    let (back_x, back_y, back_w, back_h) = self.share_files_back_rect();
                    let rows = self
                        .share_files_rows()
                        .into_iter()
                        .map(|(file, kind, (x, y, w, h), action)| {
                            let action_json = match (kind, action) {
                                ("private", Some((ax, ay, aw, ah))) => json!({
                                    "label": "Share", "x": ax, "y": ay, "width": aw, "height": ah,
                                }),
                                ("shared", Some((ax, ay, aw, ah))) => json!({
                                    "label": "Shared", "x": ax, "y": ay, "width": aw, "height": ah,
                                }),
                                _ => Value::Null,
                            };
                            json!({
                                "id": file.id,
                                "name": file.name,
                                "state": kind,
                                "x": x,
                                "y": y,
                                "width": w,
                                "height": h,
                                "action": action_json,
                            })
                        })
                        .collect::<Vec<_>>();
                    let share_all = if self.share_files_share_all_shown() {
                        let (sx, sy, sw, sh) = self.share_all_rect();
                        json!({"x": sx, "y": sy, "width": sw, "height": sh})
                    } else {
                        Value::Null
                    };
                    json!({
                        "back": {"x": back_x, "y": back_y, "width": back_w, "height": back_h},
                        "rows": rows,
                        "shareAll": share_all,
                    })
                } else {
                    Value::Null
                };
                json!({
                    "sessionId": dialog.session_id,
                    "preset": dialog.preset,
                    "level": dialog.level,
                    "canCollaborate": dialog.can_collaborate,
                    "selfServe": self.self_serve,
                    "optionsOpen": dialog.options_open,
                    "copied": dialog.copied,
                    "view": dialog.view.as_str(),
                    "visibility": visibility_json,
                    "files": files_json,
                    "reviewFiles": if self.share_notice_shown() {
                        let (rx, ry, rw, rh) = self.share_review_rect();
                        json!({"x": rx, "y": ry, "width": rw, "height": rh})
                    } else {
                        Value::Null
                    },
                    "owner": if dialog.owner_name.is_empty() && dialog.owner_email.is_empty() {
                        Value::Null
                    } else {
                        json!({"name": dialog.owner_name, "email": dialog.owner_email})
                    },
                    "trigger": {
                        "label": current_label,
                        "description": current_description,
                        "x": tx,
                        "y": ty,
                        "width": tw,
                        "height": th,
                    },
                    "choices": choices_json,
                    "copyLink": {"x": cx, "y": cy, "width": cw, "height": ch},
                    "done": {"x": fx, "y": fy, "width": fw, "height": fh},
                })
            }
            None => Value::Null,
        };
        // The search dialog's value, built outside the big state macro
        // (the recursion limit again).
        let search_dialog_json = match &self.search_dialog {
            Some(dialog) => {
                let (dx, dy, dw, dh) = self.search_dialog_box();
                let (ix, iy, iw, ih) = self.search_dialog_input_rect();
                let (nx, ny, nw, nh) = self.search_new_chat_rect();
                let results = self
                    .search_result_rects()
                    .into_iter()
                    .zip(dialog.results.iter())
                    .map(|((x, y, w, h), row)| {
                        json!({
                            "id": row.id,
                            "title": row.title,
                            "bucket": self.search_bucket_of(row.updated_ms),
                            "stamp": self.search_stamp_of(row.updated_ms),
                            "x": x,
                            "y": y,
                            "width": w,
                            "height": h,
                        })
                    })
                    .collect::<Vec<_>>();
                json!({
                    "query": dialog.query,
                    "appliedQuery": dialog.applied_query,
                    "loading": dialog.loading,
                    "input": {"x": ix, "y": iy, "width": iw, "height": ih},
                    "newChat": {"x": nx, "y": ny, "width": nw, "height": nh},
                    "results": results,
                    "x": dx,
                    "y": dy,
                    "width": dw,
                    "height": dh,
                })
            }
            None => Value::Null,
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
            "searchDialog": search_dialog_json,
            "collapsed": self.collapsed,
            "chip": self.chip_label,
            "thread": self
                .thread
                .iter()
                .map(|m| json!({"role": m.role, "text": m.text}))
                .collect::<Vec<_>>(),
            // Workflows parity: the scanned /workflows page rows (the
            // React table's fields; absent strings stay absent, never a
            // guessed empty string).
            "workflows": self
                .workflows
                .iter()
                .map(|w| {
                    let mut row = json!({
                        "id": w.id,
                        "name": w.name,
                        "isArchived": w.is_archived,
                        "isAdmin": w.is_admin,
                        "isOwner": w.is_owner,
                        "hasReleasedVersion": w.has_released_version,
                        "isNomic": w.is_nomic,
                    });
                    // The optional strings publish only when the shape
                    // carried them — absence stays absence.
                    if let Some(description) = &w.description {
                        row["description"] = Value::from(description.clone());
                    }
                    if let Some(inputs) = &w.inputs {
                        row["inputs"] = Value::from(inputs.clone());
                    }
                    if let Some(outputs) = &w.outputs {
                        row["outputs"] = Value::from(outputs.clone());
                    }
                    if let Some(class) = &w.workflow_class {
                        row["workflowClass"] = Value::from(class.clone());
                    }
                    if let Some(at) = &w.last_activity_at {
                        row["lastActivityAt"] = Value::from(at.clone());
                    }
                    // The relative stamp computed at adopt time (the
                    // "1m"-style compiled vocabulary).
                    if let Some(stamp) = &w.last_activity {
                        row["lastActivity"] = Value::from(stamp.clone());
                    }
                    if let Some(project) = &w.project_id {
                        row["projectId"] = Value::from(project.clone());
                    }
                    // The placements (the visibility tabs' predicates
                    // read them).
                    row["isOrganizationWide"] = Value::from(w.is_organization_wide);
                    row["placements"] = json!(w.placements);
                    row["hiddenPlacementCount"] = Value::from(w.hidden_placement_count);
                    row
                })
                .collect::<Vec<_>>(),
            // Workflows parity: the tapped workflow row's id (the run
            // surface's affordance).
            "selectedWorkflowId": self.selected_workflow,
            // Workflows parity: the browse surface's view state — the
            // visibility tab (React's strip vocabulary), the live
            // search query (the shell's sidebar search field while the
            // screen is open), and the tab strip's chip rects (the
            // same publish-the-rects contract the menus ride).
            "workflowsVisibility": match self.workflows_visibility {
                Some(visibility) => Value::from(visibility.as_str()),
                None => Value::from("all"),
            },
            "workflowsQuery": if self.workflows_screen {
                Value::from(self.workflows_search.clone().unwrap_or_default())
            } else {
                Value::Null
            },
            // Workflows parity: the search chrome — the filter trigger's
            // rect and the dropdown's open state.
            "workflowsFilterTrigger": if self.workflows_screen && self.spec.name == "desktop" {
                let (tx, ty, tw, th) = Self::workflows_trigger_rect();
                json!({"x": tx, "y": ty, "width": tw, "height": th})
            } else {
                Value::Null
            },
            "workflowsFiltersOpen": self.workflows_screen && self.workflows_filters_open,
            // Workflows parity: the filter state — the Access and
            // Category selections, the archived flag, the active count,
            // and the open menu's published rects (the menus'
            // publish-the-rects contract).
            "workflowsAccess": json!(workflows_access_json),
            "workflowsCategory": json!(self.workflows_category),
            "workflowsArchivedView": self.workflows_screen && self.workflows_show_archived,
            "workflowsFilterCount": self.workflows_filter_count(),
            "workflowsFilterGroups": workflows_filter_groups_json,
            "workflowsFilterOptions": workflows_filter_options_json,
            "workflowsFilterClear": match self.workflows_filter_clear_rect() {
                Some((x, y, width, height)) => json!({"x": x, "y": y, "width": width, "height": height}),
                None => Value::Null,
            },
            // Workflows parity: the archived browse mode's own state —
            // the lazily loaded rows, the in-flight flag, and the
            // unarchive one-shot observable.
            "workflowsArchived": self
                .archived
                .iter()
                .map(|w| {
                    let mut row = json!({
                        "id": w.id,
                        "name": w.name,
                        "isArchived": w.is_archived,
                        "isAdmin": w.is_admin,
                        "isOwner": w.is_owner,
                        "hasReleasedVersion": w.has_released_version,
                        "isNomic": w.is_nomic,
                        "isOrganizationWide": w.is_organization_wide,
                        "placements": json!(w.placements),
                        "hiddenPlacementCount": w.hidden_placement_count,
                    });
                    if let Some(description) = &w.description {
                        row["description"] = Value::from(description.clone());
                    }
                    if let Some(inputs) = &w.inputs {
                        row["inputs"] = Value::from(inputs.clone());
                    }
                    if let Some(outputs) = &w.outputs {
                        row["outputs"] = Value::from(outputs.clone());
                    }
                    if let Some(class) = &w.workflow_class {
                        row["workflowClass"] = Value::from(class.clone());
                    }
                    if let Some(at) = &w.last_activity_at {
                        row["lastActivityAt"] = Value::from(at.clone());
                    }
                    if let Some(stamp) = &w.last_activity {
                        row["lastActivity"] = Value::from(stamp.clone());
                    }
                    if let Some(project) = &w.project_id {
                        row["projectId"] = Value::from(project.clone());
                    }
                    row
                })
                .collect::<Vec<_>>(),
            "workflowsArchivedLoading": self.workflows_archived_loading(),
            "workflowUnarchiveCommitted": self.workflow_unarchive_committed,
            "workflowsTabs": workflows_tabs_json,
            // Workflows parity: the page's search bar rect (the query
            // field's tap target), null while the page is closed.
            "workflowsSearch": if self.workflows_screen && self.spec.name == "desktop" {
                json!({
                    "x": WORKFLOWS_SEARCH_RECT.0,
                    "y": WORKFLOWS_SEARCH_RECT.1,
                    "width": WORKFLOWS_SEARCH_RECT.2,
                    "height": WORKFLOWS_SEARCH_RECT.3,
                })
            } else {
                Value::Null
            },
            // Workflows parity: the visible table rows' rects (the same
            // publish-the-rects contract; the index maps the visible
            // list, and each row's Run pill rides its own rect).
            "workflowsRows": workflows_rows_json,
            // Workflows parity: the open row menu (the workflow's id and
            // its options with rects and enabled states) and the delete
            // confirmation's pending card.
            "workflowsRowMenu": workflows_row_menu_json,
            "workflowsDeleteConfirm": workflows_delete_confirm_json,
            // Workflows parity: the confirmed delete's one-shot observable.
            "workflowDeleteCommitted": self.workflow_delete_committed,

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
                    "kind": s.kind.as_str(),
                }))
                .collect::<Vec<_>>(),
            // Drive slice 1: the explorer's directory page (the bridge's
            // readBrowserDirectory output — the page's target folder, its
            // rows in server order, the breadcrumb trail, the pagination
            // cursor, and the drive sync summary).
            "driveTarget": match &self.drive_target {
                Some(target) => json!({
                    "id": target.id,
                    "name": target.name,
                    "kind": match target.kind {
                        DriveKind::Directory => "directory",
                        DriveKind::File => "file",
                    },
                    "path": target.path,
                }),
                None => Value::Null,
            },
            // The adopted page's availableIntegrations seed — the set the
            // scoped search submit's slug validates against, published so
            // the /search page's Select can resolve a slug to its
            // integration id without a further invoker lane.
            "driveIntegrations": self
                .drive_integrations
                .iter()
                .map(|integration| {
                    json!({"id": integration.id, "service": integration.service})
                })
                .collect::<Vec<_>>(),
            "driveRows": self
                .drive_rows
                .iter()
                .map(|row| {
                    let mut json = json!({
                        "id": row.id,
                        "name": row.name,
                        "kind": match row.kind {
                            DriveKind::Directory => "directory",
                            DriveKind::File => "file",
                        },
                        "canWrite": row.can_write,
                        "canAdmin": row.can_admin,
                        // The manage group's live block (rename/move/
                        // delete/share): integration-owned rows, the
                        // personal uploads root, and non-admin rows are
                        // out (React's getFileCapabilities, mirrored
                        // from the same inputs).
                        "manage": self.drive_row_manage(row),
                    });
                    // Absence stays absence: a field the entry shape
                    // carried publishes, one it didn't never invents.
                    if let Some(mime) = &row.mime_type {
                        json["mimeType"] = Value::from(mime.clone());
                    }
                    if let Some(size) = row.size {
                        json["size"] = Value::from(size);
                    }
                    if let Some(at) = &row.updated_at {
                        json["updatedAt"] = Value::from(at.clone());
                    }
                    if !row.stamp.is_empty() {
                        json["updated"] = Value::from(row.stamp.clone());
                    }
                    if let Some(path) = &row.path {
                        json["path"] = Value::from(path.clone());
                    }
                    if let Some(parent) = &row.parent_id {
                        json["parentId"] = Value::from(parent.clone());
                    }
                    if let Some(creator) = &row.creator {
                        json["creator"] = Value::from(creator.clone());
                    }
                    if let Some(service) = &row.source_service {
                        json["source"] = Value::from(service.clone());
                    }
                    if let Some(url) = &row.source_url {
                        json["sourceUrl"] = Value::from(url.clone());
                    }
                    if let Some(download) = row.download {
                        json["download"] = Value::from(download.as_str());
                    }
                    if let Some(status) = row.status {
                        json["status"] = Value::from(status.as_str());
                    }
                    json
                })
                .collect::<Vec<_>>(),
            // Drive slice 6: the multi-selection (React's selectedIds)
            // and the selection bar's rows + confirm step.
            "driveSelectedIds": self
                .drive_selected
                .iter()
                .map(|id| Value::from(id.clone()))
                .collect::<Vec<_>>(),
            "driveBar": self.drive_bar_options_json(),
            // Drive slice 7: the header menu + the list-level create
            // capture and its one-shot commit.
            "driveHeader": match &self.drive_header_menu {
                Some(_) => Value::from(
                    self.drive_header_option_rects()
                        .into_iter()
                        .map(|(label, x, y, w, h)| {
                            json!({"label": label, "x": x, "y": y, "width": w, "height": h})
                        })
                        .collect::<Vec<_>>(),
                ),
                None => Value::Null,
            },
            "driveCreate": match &self.drive_create_draft {
                Some(draft) => json!({ "draft": draft }),
                None => Value::Null,
            },
            "driveCreateCommitted": match &self.drive_create_committed {
                Some((parent, name)) => json!({
                    "parentId": parent,
                    "name": name,
                }),
                None => Value::Null,
            },
            // Drive slice 10: the running uploads' progress (the names and
            // their percents).
            "driveUploads": self
                .drive_uploads
                .iter()
                .map(|upload| {
                    json!({
                        "name": upload.name,
                        "percent": upload.percent,
                    })
                })
                .collect::<Vec<_>>(),
            "driveBarConfirm": match &self.drive_bar_confirm {
                Some(_) => Value::from(
                    vec!["Continue", "Cancel"]
                        .into_iter()
                        .map(Value::from)
                        .collect::<Vec<_>>(),
                ),
                None => Value::Null,
            },
            "driveLabel": self.drive_label(),
            "driveAncestors": self
                .drive_ancestors
                .iter()
                .map(|crumb| json!({
                    "id": crumb.id,
                    "name": crumb.name,
                    "path": crumb.path,
                }))
                .collect::<Vec<_>>(),
            "driveNextCursor": match &self.drive_next_cursor {
                Some(cursor) => Value::from(cursor.clone()),
                None => Value::Null,
            },
            // Drive slice 4: the drive search capture — the draft (the
            // bridge's debounce trigger) and the adopted suggestion hits.
            "driveSearch": match &self.drive_search {
                Some(search) => {
                    let mut json = json!({
                        "draft": search.draft,
                        "seq": search.seq,
                    });
                    if let Some(cursor) = search.cursor {
                        json["cursor"] = Value::from(cursor);
                    }
                    json["results"] = Value::from(
                        search
                            .results
                            .iter()
                            .map(|row| {
                                let mut json = json!({
                                    "id": row.id,
                                    "name": row.name,
                                    "kind": match row.kind {
                                        DriveKind::Directory => "directory",
                                        DriveKind::File => "file",
                                    },
                                });
                                if !row.stamp.is_empty() {
                                    json["trail"] = Value::from(row.stamp.clone());
                                }
                                if let Some(status) = row.status {
                                    json["status"] = Value::from(status.as_str());
                                }
                                json
                            })
                            .collect::<Vec<_>>(),
                    );
                    json
                }
                None => Value::Null,
            },
            "personalUploadsFolderId": match &self.personal_uploads_folder_id {
                Some(id) => Value::from(id.clone()),
                None => Value::Null,
            },
            "driveSync": match &self.drive_sync {
                Some(sync) => json!({ "phase": sync.phase }),
                None => Value::Null,
            },
            // Drive slice 1: the shell's screen — the sidebar's Drive
            // destination opens the drive area; Home and a new session
            // return to the chat surface. The drive fetch trigger rides
            // beside it ({path, seq}; null while the area is closed).
            "screen": if self.workflows_screen {
                "workflows"
            } else if self.share_panel.is_some() {
                "drive-share"
            } else if self.move_picker.is_some() {
                "drive-move"
            } else if self.drive_file.is_some() {
                "drive-file"
            } else if self.drive_screen {
                "drive"
            } else if self.project_detail.is_some() {
                "project-detail"
            } else if self.projects_screen {
                "projects"
            } else if self.tag_detail.is_some() {
                "tag-detail"
            } else if self.tags_screen {
                "tags"
            } else if self.search_screen {
                "search"
            } else if self.settings_screen {
                "settings"
            } else {
                "chat"
            },
            "driveNav": match &self.drive_nav {
                Some(nav) => {
                    let mut json = json!({ "seq": nav.seq });
                    if let Some(path) = &nav.path {
                        json["path"] = Value::from(path.clone());
                    }
                    if let Some(id) = &nav.id {
                        json["id"] = Value::from(id.clone());
                    }
                    json
                }
                None => Value::Null,
            },
            // Drive slice 1: the open file page's file (the tapped row's
            // own data; null while no file page is open).
            "driveFile": match &self.drive_file {
                Some(file) => {
                    let mut json = json!({
                        "id": file.id,
                        "name": file.name,
                        "kind": match file.kind {
                            DriveKind::Directory => "directory",
                            DriveKind::File => "file",
                        },
                        "canWrite": file.can_write,
                    });
                    if let Some(mime) = &file.mime_type {
                        json["mimeType"] = Value::from(mime.clone());
                    }
                    if let Some(size) = file.size {
                        json["size"] = Value::from(size);
                    }
                    if let Some(at) = &file.updated_at {
                        json["updatedAt"] = Value::from(at.clone());
                    }
                    if !file.stamp.is_empty() {
                        json["updated"] = Value::from(file.stamp.clone());
                    }
                    if let Some(path) = &file.path {
                        json["path"] = Value::from(path.clone());
                    }
                    if let Some(parent) = &file.parent_id {
                        json["parentId"] = Value::from(parent.clone());
                    }
                    if let Some(creator) = &file.creator {
                        json["creator"] = Value::from(creator.clone());
                    }
                    if let Some(service) = &file.source_service {
                        json["source"] = Value::from(service.clone());
                    }
                    if let Some(status) = file.status {
                        json["status"] = Value::from(status.as_str());
                    }
                    json
                }
                None => Value::Null,
            },
            // Drive slice 1: the file page's painted rows (the fields and
            // the viewer entry), shared with the tap dispatch so the two
            // can never drift.
            "driveFilePage": self
                .drive_file_page_rows()
                .into_iter()
                .map(Value::from)
                .collect::<Vec<_>>(),
            // Drive slice 1: the pending full-viewer request (the PDF
            // lane's producer contract: {fileId, seq} | null; the bridge
            // dedups on fileId:seq and a failed fetch leaves it
            // published).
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
            "pdfRequest": match &self.pdf_request {
                Some(request) => json!({
                    "fileId": request.file_id,
                    "seq": request.seq,
                }),
                None => Value::Null,
            },
            // Drive slice 2: the open drive row menu (the file id + the
            // gated option rects, the harness's click targets).
            "driveRowMenu": match &self.drive_row_menu {
                Some(menu) => json!({
                    "fileId": menu.file_id,
                    "options": self.drive_menu_options_json(),
                }),
                None => Value::Null,
            },
            // Drive slice 2: the open rename capture and its one-shot
            // commit observable (the glue's actions.renameFile trigger).
            "driveRename": match &self.drive_rename {
                Some(rename) => json!({
                    "fileId": rename.file_id,
                    "draft": rename.draft,
                }),
                None => Value::Null,
            },
            "driveRenameCommitted": match &self.drive_rename_committed {
                Some((file_id, name)) => json!({
                    "fileId": file_id,
                    "name": name,
                }),
                None => Value::Null,
            },
            // Drive slice 3: the move picker's live state (the item, the
            // fetch trigger, its own page's rows/target/trail, the create
            // capture, the writable roots) and the painted row list the
            // tap dispatch reads.
            "driveMove": self.drive_move_json(),
            "driveMovePage": self
                .move_picker_rows()
                .into_iter()
                .map(Value::from)
                .collect::<Vec<_>>(),
            "driveMoveRootMenu": match &self.move_root_menu {
                Some(_) => json!({
                    "options": self
                        .move_root_option_rects()
                        .into_iter()
                        .map(|(label, x, y, w, h)| {
                            json!({"label": label, "x": x, "y": y, "width": w, "height": h})
                        })
                        .collect::<Vec<_>>(),
                }),
                None => Value::Null,
            },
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
            // Tags slice 3: the scanned /tags page rows.
            "tags": self
                .tags
                .iter()
                .map(|t| {
                    let mut row = json!({
                        "id": t.id,
                        "name": t.name,
                        "namespace": t.namespace,
                        "fileCount": t.file_count,
                        "createdAt": t.created_at,
                        "modifiedAt": t.modified_at,
                    });
                    // The indexed flag publishes only when the shape
                    // carried it — absence stays absence.
                    if let Some(indexed) = t.indexed {
                        row["indexed"] = Value::from(indexed);
                    }
                    row
                })
                .collect::<Vec<_>>(),
            // Tags slice 3: the tapped tag row's id (the detail surface's
            // affordance).
            "selectedTagId": self.selected_tag,
            // Tags slice 3: the adopted tag detail (null until the
            // detail's data lands).
            "tagDetail": match &self.tag_detail {
                Some(detail) => json!({
                    "id": detail.id,
                    "name": detail.name,
                    "namespace": detail.namespace,
                    "fileCount": detail.file_count,
                    "indexed": detail.indexed,
                    "createdAt": detail.created_at,
                    "modifiedAt": detail.modified_at,
                    "files": detail
                        .files
                        .iter()
                        .map(|f| json!({
                            "id": f.id,
                            "name": f.name,
                            "fileType": f.file_type,
                            "mimeType": f.mime_type,
                        }))
                        .collect::<Vec<_>>(),
                }),
                None => Value::Null,
            },
            // Tags slice 3: the open tag-create capture (the fourth input
            // context) and its one-shot commit observable.
            "tagCreate": match &self.tag_create {
                Some(draft) => json!({ "draft": draft }),
                None => Value::Null,
            },
            "tagCreateCommitted": match &self.tag_create_committed {
                Some(name) => Value::from(name.clone()),
                None => Value::Null,
            },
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
            "driveMoveCreate": match &self.move_create_committed {
                Some((parent, name)) => json!({
                    "parentId": parent,
                    "name": name,
                }),
                None => Value::Null,
            },
            // Drive slice 3: the share panel's live state (the file, its
            // copy link, its read's landing, the invite capture), the
            // painted row list, and the open row menu.
            "driveShare": self.share_panel_json(),
            "driveSharePage": self
                .share_panel_rows()
                .into_iter()
                .map(Value::from)
                .collect::<Vec<_>>(),
            // Drive slice 3: the invite capture's one-shot commit (email,
            // access) — the bridge's addFileCollaborator trigger.
            "shareInviteCommitted": match &self.share_invite_committed {
                Some((email, access)) => json!({
                    "email": email,
                    "access": access,
                }),
                None => Value::Null,
            },
            "driveShareRowMenu": match &self.share_panel {
                Some(panel) if panel.row_menu.is_some() => json!({
                    "options": panel
                        .row_menu_options()
                        .into_iter()
                        .zip(self.share_row_menu_option_rects())
                        .map(|(label, (_, x, y, w, h))| {
                            json!({"label": label, "x": x, "y": y, "width": w, "height": h})
                        })
                        .collect::<Vec<_>>(),
                }),
                _ => Value::Null,
            },
            "pins": self
                .pins
                .iter()
                .map(|s| json!({
                    "id": s.id,
                    "title": s.title,
                    "status": s.status,
                }))
                .collect::<Vec<_>>(),
            // Round 10: the pinned page state — how many pins paint.
            "pinsShown": self.pins_shown_effective(),
            // Round 9: the combined painted rows — pins first, then the
            // past rows — the order the rows paint in; the glue opens
            // rows[row].id (and dedupes by id, not by index: pins
            // arriving shift the indexes).
            "rows": self
                .pins
                .iter()
                .map(|s| json!({"id": s.id, "kind": "pin"}))
                .chain(self.sessions.iter().map(|s| json!({"id": s.id, "kind": "past"})))
                .collect::<Vec<_>>(),
            "modelOptions": self
                .model_options
                .as_ref()
                .map(|rows| rows.iter().map(|(label, _)| label.clone()).collect::<Vec<_>>())
                .unwrap_or_else(|| {
                    ["Auto"]
                        .iter()
                        .chain(MODEL_OPTIONS.iter())
                        .map(|o| o.to_string())
                        .collect()
                }),
            "selectedModel": self.selected_model,
            "shareDialog": share_dialog_json,
            // Round 8: the active session's kind — the glue routes
            // submits and stops by it (interactive vs v0 background).
            "activeSessionKind": self
                .active_session
                .as_deref()
                .and_then(|id| self.sessions.iter().find(|row| row.id == id))
                .map(|row| row.kind.as_str()),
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
            // Round 12: the Add-to-project card — the row menu's
            // submenu over the adopted writable projects.
            "projectMenu": match &self.project_menu {
                Some(menu) => json!({
                    "sessionId": menu.session_id,
                    "options": self.project_menu_options_json(),
                }),
                None => Value::Null,
            },
            // Round 13: the delete confirmation — React's dialog copy,
            // the choice state, and the tappable rects.
            "deleteDialog": delete_dialog_json,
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
            // readable for the bridge. Keyed `searchPage` — the chat
            // search's own `searchDialog` state keeps its keys.
            "searchPage": self.search_state_json(),
            // Settings parity: the /settings pages' state (the page, the
            // rail's rects, the scans' data, the write lanes' observables).
            "settings": self.settings_state_json(),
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

    /// Store the viewer's personal uploads folder id (the row-menu
    /// capability rule's own input). Returns whether the stored id
    /// changed; an empty id means no data and clears.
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

    /// Replace the session list from the v0 `list_agents` envelope
    /// (`{data: [{id, status, title, updatedAt}], nextCursor}`). Returns
    /// the number of rows adopted. The next compose replaces the painted
    /// past-session rows. A malformed envelope adopts nothing and errors.
    pub fn apply_agent_list(&mut self, v0_json: String, now_ms: f64) -> Result<u32, JsValue> {
        self.apply_agent_list_core(&v0_json, now_ms)
            .map_err(|err| JsValue::from_str(&err))
    }

    /// Replace the tags list from the scanned /tags page data (the
    /// bridge's `getTagsPageData()` output: a bare JSON array of
    /// {id, name, namespace, fileCount, createdAt, modifiedAt}). Returns
    /// the number of rows adopted; an empty array is a valid scan and
    /// clears the list. A malformed envelope adopts nothing and errors.
    pub fn apply_tags_page_data(&mut self, tags_json: String) -> Result<u32, JsValue> {
        self.apply_tags_page_data_core(&tags_json)
            .map_err(|err| JsValue::from_str(&err))
    }

    /// Adopt one tag's detail (the bridge's `getTagDetail(tagId)`
    /// output). The detail screen opens when its data lands — the same
    /// data-driven transition the chat surface rides when a
    /// conversation paints. Returns the number of file rows adopted. A
    /// malformed envelope adopts nothing and errors.
    pub fn apply_tag_detail(&mut self, detail_json: String) -> Result<u32, JsValue> {
        self.apply_tag_detail_core(&detail_json)
            .map_err(|err| JsValue::from_str(&err))
    }

    /// Replace the drive area's directory page from the bridge's
    /// `readBrowserDirectory()` output — the React explorer's own read,
    /// the unwrapped `{target, entries, nextCursor, ancestors, driveSync}`
    /// page. `now_ms` stamps each row's relative-time display (the
    /// sessions rows' own rule). Returns the number of rows adopted; an
    /// empty entries array is a valid page and clears the list. A
    /// malformed envelope adopts nothing and errors.
    pub fn apply_drive_directory(
        &mut self,
        page_json: String,
        now_ms: f64,
    ) -> Result<u32, JsValue> {
        self.apply_drive_directory_core(&page_json, now_ms)
            .map_err(|err| JsValue::from_str(&err))
    }

    /// Adopt the move picker's writable-project roots (the bridge's
    /// `getWritableProjects()` output — React's DriveRootBrowser
    /// dropdown rows). Returns the number of roots adopted; a malformed
    /// envelope adopts nothing and errors.
    pub fn apply_move_projects(&mut self, projects_json: String) -> Result<u32, JsValue> {
        self.apply_move_projects_core(&projects_json)
            .map_err(|err| JsValue::from_str(&err))
    }

    /// Replace the move picker's directory page from the bridge's
    /// `readBrowserDirectory()` output for the picker's own browse (the
    /// same unwrapped page shape the list rides). Returns the number of
    /// rows adopted. A malformed envelope adopts nothing and errors.
    pub fn apply_move_directory(&mut self, page_json: String, now_ms: f64) -> Result<u32, JsValue> {
        self.apply_move_directory_core(&page_json, now_ms)
            .map_err(|err| JsValue::from_str(&err))
    }

    /// The modifier-aware tap (the multi-select lane): ctrl/meta toggles
    /// the row in the selection, shift selects the range from the
    /// last-selected row, and a plain modifier call behaves like a plain
    /// tap. The glue routes a modifier-holding click here; a modifier
    /// click never participates in the double-tap detection.
    pub fn tap_with_modifiers(&mut self, x: f64, y: f64, ctrl: bool, shift: bool) -> TapOutcome {
        self.tap_dispatch(x, y, false, Some(TapModifiers { ctrl, shift }))
    }

    /// Replace the drive search's suggestion hits (the bridge's
    /// `/api/files/search` output — the same fields the drive rows ride,
    /// plus the breadcrumb trail). Returns the number of hits adopted. A
    /// malformed envelope adopts nothing and errors.
    pub fn apply_drive_search_results(
        &mut self,
        results_json: String,
        now_ms: f64,
    ) -> Result<u32, JsValue> {
        self.apply_drive_search_results_core(&results_json, now_ms)
            .map_err(|err| JsValue::from_str(&err))
    }

    /// Begin the drive uploads (the bridge's input change): the carried
    /// names publish at 0.
    pub fn begin_drive_uploads(&mut self, names_json: String) -> Result<u32, JsValue> {
        self.begin_drive_uploads_core(&names_json)
            .map_err(|err| JsValue::from_str(&err))
    }

    /// Set one uploading file's percent (the bridge's part-PUT progress
    /// events).
    pub fn set_drive_upload_progress(&mut self, name: String, percent: u32) -> bool {
        let percent = percent.clamp(0, 100);
        let changed = self
            .drive_uploads
            .iter_mut()
            .find(|upload| upload.name == name)
            .is_some_and(|upload| {
                if upload.percent == percent {
                    false
                } else {
                    upload.percent = percent;
                    true
                }
            });
        changed
    }

    /// End the drive uploads (the last completion): the card leaves.
    pub fn end_drive_uploads(&mut self) -> bool {
        let had = !self.drive_uploads.is_empty();
        self.drive_uploads.clear();
        had
    }

    /// Move the invite typeahead's keyboard highlight (the glue forwards
    /// the arrows while the capture owns the input). Positive is down;
    /// the position clamps at the ends.
    pub fn move_invite_cursor(&mut self, delta: i64) -> bool {
        let Some(panel) = self.share_panel.as_mut() else {
            return false;
        };
        if panel.suggestions.is_empty() {
            return false;
        }
        let count = panel.suggestions.len() as i64;
        let next = match panel.invite_cursor {
            Some(current) => (current as i64 + delta).clamp(0, count - 1) as usize,
            None if delta > 0 => 0,
            None => (count - 1) as usize,
        };
        let changed = panel.invite_cursor != Some(next);
        panel.invite_cursor = Some(next);
        changed
    }

    /// Adopt the invite typeahead's matches (the bridge's
    /// `searchOrganizationPeople()` output). Returns the number of
    /// matches adopted; a malformed envelope adopts nothing and errors.
    pub fn apply_invite_suggestions(&mut self, people_json: String) -> Result<u32, JsValue> {
        self.apply_invite_suggestions_core(&people_json)
            .map_err(|err| JsValue::from_str(&err))
    }

    /// The modifier-aware tap, for the native test surface.
    pub fn tap_with_modifiers_native(
        &mut self,
        x: f64,
        y: f64,
        ctrl: bool,
        shift: bool,
    ) -> TapOutcome {
        self.tap_with_modifiers(x, y, ctrl, shift)
    }

    /// The search-results parse with plain error text, for the native
    /// error-path tests.
    pub fn apply_drive_search_results_native(
        &mut self,
        results_json: &str,
        now_ms: f64,
    ) -> Result<u32, String> {
        self.apply_drive_search_results_core(results_json, now_ms)
    }

    /// The search cursor mover, for the native test surface.
    pub fn move_drive_search_cursor_native(&mut self, delta: i64) -> bool {
        self.move_drive_search_cursor(delta)
    }

    /// Cancel the drive search capture, for the native test surface.
    pub fn cancel_drive_search_native(&mut self) -> TapOutcome {
        self.cancel_drive_search()
    }

    /// Move the search suggestions' keyboard highlight (the glue forwards
    /// the arrows while the capture owns the input). Positive is down;
    /// ArrowUp from the first CLEARS the highlight (React's prev > 0
    /// rule) and the position clamps at the end.
    pub fn move_drive_search_cursor(&mut self, delta: i64) -> bool {
        let Some(search) = self.drive_search.as_mut() else {
            return false;
        };
        if search.results.is_empty() {
            return false;
        }
        let count = search.results.len() as i64;
        let next = match (search.cursor, delta) {
            (Some(current), 1) => (current as i64 + 1).min(count - 1) as usize,
            (Some(0), -1) => {
                // ArrowUp from the first: the highlight clears.
                search.cursor = None;
                return true;
            }
            (Some(current), -1) => (current as i64 - 1).max(0) as usize,
            (None, 1) => 0,
            (None, -1) => return false,
            _ => return false,
        };
        let changed = search.cursor != Some(next);
        search.cursor = Some(next);
        changed
    }

    /// Cancel the drive search capture (Escape / blur / the toggle). The
    /// results clear with it.
    pub fn cancel_drive_search(&mut self) -> TapOutcome {
        if self.drive_search.take().is_none() {
            return self.outcome(0);
        }
        self.focus = false;
        self.last_action = "drive-search-close".to_string();
        self.outcome(1)
    }

    /// Adopt the share panel's sharing info (the bridge's
    /// `getFileSharingInfo()` output). Returns the number of
    /// collaborators adopted; a malformed envelope adopts nothing and
    /// errors.
    pub fn apply_sharing_info(&mut self, info_json: String) -> Result<u32, JsValue> {
        self.apply_sharing_info_core(&info_json)
            .map_err(|err| JsValue::from_str(&err))
    }

    /// Request the file's full viewer (the PDF lane's producer contract):
    /// the request publishes as `pdfRequest` {fileId, seq} — seq is the
    /// state's monotonic counter, deliberately NOT a selection key, so a
    /// re-tap of the same file after a close retriggers the fetch. The
    /// request never touches lastAction (the caller keeps its own
    /// observable) and errors only on a blank file id — a valid request
    /// never throws. Returns the request's seq.
    pub fn request_pdf(&mut self, file_id: String) -> Result<u32, JsValue> {
        self.request_pdf_core(&file_id)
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
                        // The list-watch wire streams INTERACTIVE sessions
                        // only, so announced rows are interactive chats.
                        self.sessions.push(SessionRow {
                            id: session_id,
                            title: "New session".to_string(),
                            status,
                            subtitle,
                            kind: SessionKind::Interactive,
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
                            kind: SessionKind::Interactive,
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

    /// The glyph ids this layer's own chrome may paint (the icon-asset
    /// lane's boot contract): the runtime pre-registers each id's asset
    /// from its icon dir before the first present, so the composed
    /// overlays' image nodes ride the same wire prep as the base
    /// scene's images.
    pub fn overlay_image_ids(&self) -> Vec<String> {
        OVERLAY_IMAGE_IDS.iter().map(|id| id.to_string()).collect()
    }

    /// Replace the workflows list from the scanned /workflows page data
    /// (the bridge's `getWorkflowsPageData()` output: a bare JSON array
    /// of {id, name, description, inputs, outputs, workflowClass,
    /// isArchived, isAdmin, isOwner, hasReleasedVersion, isNomic,
    /// lastActivityAt, projectId}). Returns the number of rows adopted;
    /// an empty array is a valid scan and clears the list. A malformed
    /// envelope adopts nothing and errors. The last-activity stamp
    /// computes at adopt time (the sessions rows' subtitle contract).
    pub fn apply_workflows_page_data(
        &mut self,
        workflows_json: String,
        now_ms: f64,
    ) -> Result<u32, JsValue> {
        self.apply_workflows_page_data_core(&workflows_json, now_ms)
            .map_err(|err| JsValue::from_str(&err))
    }

    /// Replace the archived list from the bridge's
    /// `listArchivedWorkflows()` output (the same bare array the page
    /// scan produces). Returns the number of rows adopted; an empty
    /// array is a valid list and clears it. A malformed envelope adopts
    /// nothing and errors. The adopt clears the lazy loading flag and
    /// consumes the unarchive one-shot (the fresh list is the truth).
    pub fn apply_archived_workflows_page_data(
        &mut self,
        workflows_json: String,
        now_ms: f64,
    ) -> Result<u32, JsValue> {
        self.apply_archived_workflows_page_data_core(&workflows_json, now_ms)
            .map_err(|err| JsValue::from_str(&err))
    }

    /// Adopt the overview page's scanned six cards (the bridge's
    /// getNomicSettingsOverview output). Returns 1 when the page's data
    /// adopted (the bridge re-presents); a malformed envelope adopts
    /// nothing and errors.
    pub fn apply_settings_overview(&mut self, json: String) -> Result<u32, JsValue> {
        self.apply_settings_overview_core(&json)
            .map_err(|err| JsValue::from_str(&err))
    }

    /// Adopt the notifications page's scanned rows. Returns the rows
    /// adopted; rows outside the schema's groups stay in the published
    /// shape (the shell's bounds drop them from the paint and the
    /// toggles, the wire tests' rule).
    pub fn apply_settings_notifications(&mut self, json: String) -> Result<u32, JsValue> {
        self.apply_settings_notifications_core(&json)
            .map_err(|err| JsValue::from_str(&err))
    }

    /// Adopt the onboarding page's scanned settings.
    pub fn apply_settings_onboarding(&mut self, json: String) -> Result<u32, JsValue> {
        self.apply_settings_onboarding_core(&json)
            .map_err(|err| JsValue::from_str(&err))
    }

    /// Adopt the MCP page's scanned catalog (the raw plugin rows; an
    /// empty list IS a list).
    pub fn apply_settings_mcp_catalog(&mut self, json: String) -> Result<u32, JsValue> {
        self.apply_settings_mcp_catalog_core(&json)
            .map_err(|err| JsValue::from_str(&err))
    }

    /// Adopt the integrations page's branch (the org rows or the sandbox
    /// upsell's marker).
    pub fn apply_settings_integrations(&mut self, json: String) -> Result<u32, JsValue> {
        self.apply_settings_integrations_core(&json)
            .map_err(|err| JsValue::from_str(&err))
    }

    /// Adopt the usage page's scanned window.
    pub fn apply_settings_usage(&mut self, json: String) -> Result<u32, JsValue> {
        self.apply_settings_usage_core(&json)
            .map_err(|err| JsValue::from_str(&err))
    }

    /// Adopt the General page's account identity (the /api/docs-session
    /// lane the bridge feeds — React's ProfileCard rides the client auth
    /// context, whose shell equivalent is the greeting lane's endpoint).
    /// Empty strings stay absent (React's fullName trim; a missing name
    /// promotes the email to the title line).
    pub fn set_profile_identity(&mut self, name: String, email: String) {
        let name = name.trim();
        let email = email.trim();
        self.settings_profile = Some(SettingsProfile {
            name: (!name.is_empty()).then(|| name.to_string()),
            email: (!email.is_empty()).then(|| email.to_string()),
        });
    }

    /// Adopt the appearance state React binds to localStorage: the theme
    /// (next-themes' `theme` key; the boot feed reads it). An unknown
    /// value errors (the shell's bounds — React's setTheme carries only
    /// light | dark | system).
    pub fn set_settings_theme(&mut self, theme: String) -> Result<(), JsValue> {
        self.set_settings_theme_core(&theme)
            .map_err(|err| JsValue::from_str(&err))
    }

    /// Adopt the guide sidebar's stored visibility (the boot feed's
    /// readShowGuideInSidebar semantics: the JS resolves the absent-key
    /// default to true before the dial).
    pub fn set_settings_guide_sidebar(&mut self, shown: bool) {
        self.settings_guide_sidebar = Some(shown);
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
        // Tags slice 3: the tags area owns the compiled row region while
        // it is open — the sessions rows yield, and whichever tags
        // surface is active (the list, or a tag's detail) renders through
        // the same donors. The capture runs for the owning data (the
        // donors are the compiled rows themselves).
        let tags_list_owns = self.tags_screen
            && self.tag_detail.is_none()
            && !self.tags.is_empty()
            && self.spec.name == "desktop";
        let tag_detail_owns = self.tag_detail.is_some()
            && self
                .tag_detail
                .as_ref()
                .is_some_and(|detail| !detail.files.is_empty())
            && self.spec.name == "desktop";
        let tags_area_owns_rows = tags_list_owns || tag_detail_owns;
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
        // Drive slice 1: the drive area owns the compiled row region while
        // it is open — the sessions rows yield, and the drive list renders
        // through the same donors (the donors are the compiled rows
        // themselves). The capture runs for the owning data (the move
        // picker owns it too — the delete flow's hand-off opens it without
        // the drive screen).
        let drive_area_owns_rows =
            (self.drive_screen || self.move_picker.is_some() || self.share_panel.is_some())
                && self.spec.name == "desktop";
        let replace_sessions = !self.drive_screen
            && !self.projects_screen
            && !self.tags_screen
            && !self.sessions.is_empty()
            && self.spec.name == "desktop";
        let replace_rows = replace_sessions
            || projects_area_owns_rows
            || drive_area_owns_rows
            || tags_area_owns_rows;
        // Round 8: a pinned section re-stacks the sidebar — the compiled
        // "Past sessions" label is masked and repainted below the pins.
        let mask_past_label = !self.pins.is_empty() && self.spec.name == "desktop";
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
            // Workflows parity: the page's main column replaces the chat
            // surface's own chrome — the welcome headline and the
            // composer card cluster yield while the page is open
            // (React's page has neither).
            if self.workflows_screen && self.spec.name == "desktop" {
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
            // Settings parity: the settings pages replace the chat
            // surface's own chrome the same way.
            if self.settings_screen && self.spec.name == "desktop" {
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
            // through (the donors are exactly the masked nodes) — the
            // sessions rows normally; the drive, projects, or tags rows
            // while their screen owns the region. The owning screen also
            // weaves the region's label (the sessions label yields with
            // its rows).
            if replace_rows
                && session_donors
                    .as_ref()
                    .is_some_and(|donors| donors.is_donor(node))
            {
                continue;
            }
            if tags_area_owns_rows
                || drive_area_owns_rows
                    && session_donors
                        .as_ref()
                        .is_some_and(|donors| same_node(node, &donors.label))
            {
                continue;
            }
            // Round 8: the pinned section moves the label down — mask the
            // compiled "Past sessions" text so it paints exactly once.
            if mask_past_label
                && matches!(node, SceneNode::Text { text, .. } if text == PAST_SESSIONS_LABEL)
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
            search_dialog: None,
            search_now_ms: f64::NAN,
            search_midnight_ms: 0.0,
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
            tags: Vec::new(),
            tags_screen: false,
            selected_tag: None,
            tag_detail: None,
            tag_create: None,
            tag_create_committed: None,
            workflows: Vec::new(),
            workflows_screen: false,
            selected_workflow: None,
            workflows_visibility: None,
            workflows_row_menu: None,
            workflows_filters_open: false,
            workflows_filters_group: None,
            workflows_access_managed: false,
            workflows_access_shared: false,
            workflows_category: Vec::new(),
            workflows_show_archived: false,
            archived: Vec::new(),
            workflows_archived_loaded: false,
            workflow_unarchive_committed: None,
            workflows_delete_confirm: None,
            workflows_search_open: false,
            workflows_search: None,

            workflow_delete_committed: None,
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
            drive_target: None,
            drive_rows: Vec::new(),
            drive_ancestors: Vec::new(),
            drive_next_cursor: None,
            drive_sync: None,
            drive_integrations: Vec::new(),
            drive_file: None,
            drive_screen: false,
            drive_nav: None,
            drive_seq: 0,
            personal_uploads_folder_id: None,
            drive_row_menu: None,
            drive_rename: None,
            drive_rename_committed: None,
            move_picker: None,
            move_projects: Vec::new(),
            move_root_menu: None,
            move_create_committed: None,
            move_seq: 0,
            drive_search: None,
            drive_selected: Vec::new(),
            drive_last_selected_index: None,
            drive_bar_menu: None,
            drive_bar_confirm: None,
            drive_header_menu: None,
            drive_create_draft: None,
            drive_create_committed: None,
            drive_uploads: Vec::new(),
            share_panel: None,
            share_seq: 0,
            share_invite_committed: None,
            pdf_request: None,
            pdf_seq: 0,
            pins: Vec::new(),
            pins_shown: PINS_PAGE_SIZE,
            footer_more_rect: None,
            footer_less_rect: None,
            writable_projects: Vec::new(),
            project_menu: None,
            delete_dialog: None,
            model_options: None,
            selected_model: "auto".to_string(),
            share_dialog: None,
            self_serve: false,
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
            search_integration_slug: None,
            search_integrations: Vec::new(),
            search_scope_menu_open: false,
            settings_screen: false,
            settings_page: SettingsPage::Overview,
            settings_overview: None,
            settings_notifications: None,
            settings_onboarding: None,
            settings_reset_confirm: false,
            settings_integrations: None,
            settings_mcp_plugins: None,
            settings_profile: None,
            settings_theme: None,
            settings_guide_sidebar: None,
            settings_theme_menu: false,
            settings_usage: None,
            settings_usage_breakdown: None,
            settings_email_committed: None,
            settings_onboarding_reset_committed: None,
            settings_guide_open_committed: None,
            settings_seq: 0,
            pdf: None,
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

    /// The tags-page parse with plain error text, for the native
    /// error-path tests.
    pub fn apply_tags_page_data_native(&mut self, tags_json: &str) -> Result<u32, String> {
        self.apply_tags_page_data_core(tags_json)
    }

    /// The tag detail parse with plain error text, for the native
    /// error-path tests.
    pub fn apply_tag_detail_native(&mut self, detail_json: &str) -> Result<u32, String> {
        self.apply_tag_detail_core(detail_json)
    }

    /// The drive directory page parse with plain error text, for the
    /// native error-path tests.
    pub fn apply_drive_directory_native(
        &mut self,
        page_json: &str,
        now_ms: f64,
    ) -> Result<u32, String> {
        self.apply_drive_directory_core(page_json, now_ms)
    }

    /// The pdf request with plain error text, for the native error-path
    /// tests.
    pub fn request_pdf_native(&mut self, file_id: &str) -> Result<u32, String> {
        self.request_pdf_core(file_id)
    }

    /// The uploads-begin with plain error text, for the native test
    /// surface.
    pub fn begin_drive_uploads_native(&mut self, names_json: &str) -> Result<u32, String> {
        self.begin_drive_uploads_core(names_json)
    }

    /// The progress setter, for the native test surface.
    pub fn set_drive_upload_progress_native(&mut self, name: &str, percent: u32) -> bool {
        self.set_drive_upload_progress(name.to_string(), percent)
    }

    /// The cursor mover, for the native test surface.
    pub fn move_invite_cursor_native(&mut self, delta: i64) -> bool {
        self.move_invite_cursor(delta)
    }

    /// The typeahead parse with plain error text, for the native
    /// error-path tests.
    pub fn apply_invite_suggestions_native(&mut self, people_json: &str) -> Result<u32, String> {
        self.apply_invite_suggestions_core(people_json)
    }

    /// The sharing-info parse with plain error text, for the native
    /// error-path tests.
    pub fn apply_sharing_info_native(&mut self, info_json: &str) -> Result<u32, String> {
        self.apply_sharing_info_core(info_json)
    }

    /// The session-move hand-off with plain error text, for the native
    /// error-path tests.
    pub fn begin_session_move_native(&mut self, session_id: &str) -> Result<u32, String> {
        self.begin_session_move_core(session_id)
    }

    /// The uploads fill with plain error text, for the native error-path
    /// tests.
    pub fn fill_move_session_uploads_native(&mut self, uploads_json: &str) -> Result<u32, String> {
        self.fill_move_session_uploads_core(uploads_json)
    }

    /// The writable-projects parse with plain error text, for the native
    /// error-path tests.
    pub fn apply_move_projects_native(&mut self, projects_json: &str) -> Result<u32, String> {
        self.apply_move_projects_core(projects_json)
    }

    /// The move picker's page parse with plain error text, for the
    /// native error-path tests.
    pub fn apply_move_directory_native(
        &mut self,
        page_json: &str,
        now_ms: f64,
    ) -> Result<u32, String> {
        self.apply_move_directory_core(page_json, now_ms)
    }

    /// The personal-uploads id setter for the native test surface.
    pub fn set_personal_uploads_folder_id_native(&mut self, id: &str) -> bool {
        self.set_personal_uploads_folder_id(id.to_string())
    }

    /// The conversation envelope parse with plain error text.
    pub fn apply_conversation_native(&mut self, conversation_json: &str) -> Result<u32, String> {
        self.apply_conversation_core(conversation_json)
    }

    /// The pdf close with a plain boolean, for the native tests.
    pub fn close_pdf_native(&mut self) -> bool {
        self.close_pdf_core()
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

    /// The archived-list parse with plain error text, for the native
    /// error-path tests.
    pub fn apply_archived_workflows_page_data_native(
        &mut self,
        workflows_json: &str,
        now_ms: f64,
    ) -> Result<u32, String> {
        self.apply_archived_workflows_page_data_core(workflows_json, now_ms)
    }

    /// The workflows-page parse with plain error text, for the native
    /// error-path tests.
    pub fn apply_workflows_page_data_native(
        &mut self,
        workflows_json: &str,
        now_ms: f64,
    ) -> Result<u32, String> {
        self.apply_workflows_page_data_core(workflows_json, now_ms)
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
        // Round 16: a pinned row paints the session's LIVE title (React's
        // pinned rows read the chat history's live title) — the same
        // update reaches the pin row the moment it lands.
        if let Some(pin) = self.pins.iter_mut().find(|pin| pin.id == session_id) {
            pin.title = title.to_string();
        }
    }

    // ── Round 7 internals: the row menu + the inline rename ──────────────

    /// The rendered rows control (desktop), when active. The tags screen
    /// owns the region while it is open — its rows answer taps too.
    fn rows_control(&self) -> Option<&Control> {
        let (index, control) = self
            .spec
            .controls
            .iter()
            .enumerate()
            .find(|(_, c)| matches!(c.kind, Kind::Rows(_)))?;
        // The tags LIST owns the region's taps while it is open (the
        // detail's file rows do not answer taps yet); the drive screen
        // owns it while it is open — its rows answer taps too (the
        // breadcrumb trail's rows included).
        let region_has_rows = if self.tags_screen && self.tag_detail.is_none() {
            !self.tags.is_empty()
        } else if self.drive_screen {
            !self.drive_rows.is_empty() || !self.drive_ancestors.is_empty()
        } else {
            !self.sessions.is_empty()
        };
        if self.control_active(index) && region_has_rows {
            Some(control)
        } else {
            None
        }
    }

    /// The painted rows' grid when the compiled donors are present: the
    /// first painted row's y and the row pitch. The rows control's static
    /// grid sits one label-band above the compiled paint (control y 333,
    /// first painted title y 372 on the mapped desktop frame) — the taps
    /// follow the paint, not the stale control grid.
    fn painted_rows_grid(&self) -> Option<(f64, f64)> {
        let donors = self.session_donors.as_ref()?;
        Some((donors.first_title_y, donors.pitch))
    }

    /// How many past rows the compose paints with the current pins
    /// (the pinned section takes a header, its shown pin rows, and any
    /// pagination footer bands from the compiled region's capacity).
    fn painted_past_count(&self) -> Option<usize> {
        let donors = self.session_donors.as_ref()?;
        let taken = self.pinned_bands();
        let capacity = donors.capacity.saturating_sub(taken).max(1);
        Some(self.sessions.len().min(capacity))
    }

    /// The bands the pinned section takes ahead of the past rows: the
    /// shown pin rows, the section header, and any pagination footer
    /// bands. Zero when no pins paint.
    fn pinned_bands(&self) -> usize {
        if self.pins.is_empty() {
            return 0;
        }
        self.pins_shown_effective() + 1 + self.pins_footer_bands()
    }

    /// How many pins the pinned section paints (the page state, clamped
    /// to the pins that exist).
    fn pins_shown_effective(&self) -> usize {
        self.pins_shown.min(self.pins.len())
    }

    /// The pagination footer's bands: React paints ONE row (Show more
    /// stretching from the left, Show less right after it; a lone label
    /// takes the whole row), so the footer takes one band whenever
    /// either label applies — nothing when neither does.
    fn pins_footer_bands(&self) -> usize {
        if self.pins.is_empty() {
            return 0;
        }
        let shown = self.pins_shown_effective();
        let can_show_more = self.pins.len() > shown;
        let can_show_less = shown > PINS_PAGE_SIZE;
        (can_show_more || can_show_less) as usize
    }

    /// The footer action under a point, when a footer label painted
    /// there: Some(0) shows more, Some(1) shows less. The zones are the
    /// rects the last compose captured — the paint owns the geometry.
    fn pins_footer_action_at(&self, x: f64, y: f64) -> Option<u8> {
        let hit = |rect: &(f64, f64, f64, f64)| {
            let (rx, ry, rw, rh) = *rect;
            x >= rx && x <= rx + rw && y >= ry && y <= ry + rh
        };
        if self.footer_more_rect.as_ref().is_some_and(hit) {
            return Some(0);
        }
        if self.footer_less_rect.as_ref().is_some_and(hit) {
            return Some(1);
        }
        None
    }

    /// The painted y of combined row `index` (the combined rows list:
    /// every pin in recency order, then the past rows). A pin row
    /// paints only while its page shows it; a past row paints below the
    /// pinned section's bands. Without pins the past rows start
    /// directly at the origin (the compiled label sits above it).
    fn painted_row_y(&self, index: usize) -> Option<f64> {
        let (origin, pitch) = self.painted_rows_grid()?;
        let pins_total = self.pins.len();
        if index < pins_total {
            let shown = self.pins_shown_effective();
            return (index < shown).then_some(origin + index as f64 * pitch);
        }
        let past = index.checked_sub(pins_total)?;
        let label_band = if pins_total == 0 { 0 } else { 1 };
        Some(
            origin
                + (self.pins_shown_effective() + self.pins_footer_bands() + label_band + past)
                    as f64
                    * pitch,
        )
    }

    /// The session id of combined painted row `index` (pins first, then
    /// the past rows).
    fn combined_row_id(&self, index: usize) -> Option<String> {
        if index < self.pins.len() {
            return Some(self.pins[index].id.clone());
        }
        self.sessions
            .get(index.checked_sub(self.pins.len())?)
            .map(|row| row.id.clone())
    }

    /// The combined painted row index under a point, when a rendered row
    /// is there — the index into the combined rows list (every pin in
    /// recency order, then the past rows): pin rows first (their painted
    /// bands), then the pagination footer bands and the repainted
    /// "Past sessions" label band (neither is a row), then the past
    /// rows. With no compiled donors (a harness that never composed)
    /// the rows control's own grid stays the mapping — the pre-round-9
    /// behavior.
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
        let Some((origin, painted_pitch)) = self.painted_rows_grid() else {
            let index = ((y - control.y) / pitch).floor() as usize;
            // The fallback grid indexes the past rows; the combined rows
            // list puts every pin ahead of them, so the combined index
            // carries the pin offset (combined_row_id reads this space).
            return (index < self.sessions.len()).then_some(self.pins.len() + index);
        };
        let y_rel = y - origin;
        if y_rel < 0.0 {
            return None;
        }
        let slot = (y_rel / painted_pitch).floor() as usize;
        let pins_total = self.pins.len();
        if pins_total == 0 {
            // The painted rows start directly at the origin: every slot
            // is a past row.
            let painted_past = self.painted_past_count()?;
            return (slot < painted_past).then_some(slot);
        }
        let shown = self.pins_shown_effective();
        if slot < shown {
            return Some(slot);
        }
        // The footer bands and the repainted "Past sessions" label band
        // are not rows.
        let first_past_slot = shown + self.pins_footer_bands() + 1;
        let past = slot.checked_sub(first_past_slot)?;
        let painted_past = self.painted_past_count()?;
        (past < painted_past).then_some(pins_total + past)
    }

    /// The row menu's card rect, anchored at the press point and clamped
    /// inside the frame (and inside the sidebar's width band on desktop).
    fn row_menu_box(&self) -> (f64, f64, f64, f64) {
        let width = 140.0;
        let height = self.row_menu_options().len() as f64 * MENU_ROW_HEIGHT + 12.0;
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

    /// Round 12: the row menu's options — React's owner menu, in React's
    /// order: the pin toggle leads, then Share, Rename, Add to project,
    /// Delete.
    fn row_menu_options(&self) -> Vec<String> {
        let mut options: Vec<String> = Vec::new();
        if let Some(menu) = &self.row_menu {
            let pinned = self.pins.iter().any(|pin| pin.id == menu.session_id);
            options.push(if pinned {
                "Unpin".to_string()
            } else {
                "Pin".to_string()
            });
        }
        options.extend(
            ROW_MENU_BASE_OPTIONS
                .iter()
                .map(|option| option.to_string()),
        );
        options
    }

    /// The row menu's option rects (frame coordinates).
    fn row_menu_option_rects(&self) -> Vec<(String, f64, f64, f64, f64)> {
        let (bx, by, bw, _) = self.row_menu_box();
        self.row_menu_options()
            .into_iter()
            .enumerate()
            .map(|(i, option)| {
                (
                    option,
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

    // ── Round 14 internals: the share dialog + the search results panel ──

    /// React's modal rect: max-w-lg (512px), centered in the frame. The
    /// height grows with the owner block and the private-files notice
    /// (round 15), exactly the sections React stacks.
    fn share_dialog_box(&self) -> (f64, f64, f64, f64) {
        let width = 512.0;
        let height = match self.share_dialog.as_ref().map(|d| d.view) {
            Some(ShareView::Files) => self.share_files_height(),
            _ => self.share_main_height(),
        };
        let x = ((self.spec.width - width) / 2.0).max(8.0);
        let y = ((self.spec.height - height) / 2.0).max(8.0);
        (x, y, width, height)
    }

    /// The main view's height: the base (framing + select + footer)
    /// grows by the owner block and the private-files notice.
    fn share_main_height(&self) -> f64 {
        let owner = self
            .share_dialog
            .as_ref()
            .map(|d| !d.owner_name.is_empty() || !d.owner_email.is_empty())
            .unwrap_or(false);
        let notice = self.share_notice_shown();
        let mut height = 250.0;
        if owner {
            height += 74.0;
        }
        if notice {
            height += 78.0;
        }
        height
    }

    /// The files view's height: the header, the sections' rows, and the
    /// share-all button when more than one private file exists.
    fn share_files_height(&self) -> f64 {
        let Some(Some(visibility)) = self.share_dialog.as_ref().map(|d| d.visibility.clone())
        else {
            return 250.0;
        };
        let mut height = 110.0; // back + title + description
        if !visibility.private.is_empty() || !visibility.shared.is_empty() {
            height += 24.0; // the "Your uploaded files" label
            height += (visibility.private.len() + visibility.shared.len()) as f64 * 40.0;
        }
        if !visibility.external.is_empty() {
            height += 24.0 + visibility.external.len() as f64 * 40.0;
        }
        if visibility.private.len() > 1 {
            height += 48.0; // the Share-all button
        }
        height + 20.0
    }

    /// Whether the private-files notice paints: React's
    /// SessionFileAccessNotice — a non-PRIVATE preset with private
    /// uploads loaded.
    fn share_notice_shown(&self) -> bool {
        self.share_dialog
            .as_ref()
            .map(|dialog| {
                dialog.preset != "PRIVATE"
                    && dialog
                        .visibility
                        .as_ref()
                        .map(|visibility| !visibility.private.is_empty())
                        .unwrap_or(false)
            })
            .unwrap_or(false)
    }

    /// The General access select's trigger row (the current choice),
    /// below the owner block when one paints.
    fn share_dialog_trigger_rect(&self) -> Rect {
        let (dx, dy, dw, _) = self.share_dialog_box();
        let owner = self
            .share_dialog
            .as_ref()
            .map(|d| !d.owner_name.is_empty() || !d.owner_email.is_empty())
            .unwrap_or(false);
        let y = if owner { dy + 168.0 } else { dy + 106.0 };
        (dx + 24.0, y, dw - 48.0, 68.0)
    }

    /// The private-files notice's rect (the banner), below the trigger.
    fn share_notice_rect(&self) -> Rect {
        let (_, _, tx, _) = self.share_dialog_trigger_rect();
        let (_, ty, _, th) = self.share_dialog_trigger_rect();
        let _ = tx;
        let (dx, _, dw, _) = self.share_dialog_box();
        (dx + 24.0, ty + th + 12.0, dw - 48.0, 64.0)
    }

    /// The notice's Review files button rect (right side of the banner).
    fn share_review_rect(&self) -> Rect {
        let (nx, ny, nw, nh) = self.share_notice_rect();
        (nx + nw - 96.0 - 12.0, ny + (nh - 28.0) / 2.0, 96.0, 28.0)
    }

    /// The select's floating choice rows — React's SelectContent, one
    /// row per choice below the trigger.
    fn share_choice_rects(&self) -> Vec<(ShareChoice, Rect)> {
        let (tx, ty, tw, _) = self.share_dialog_trigger_rect();
        self.share_choices()
            .into_iter()
            .enumerate()
            .map(|(i, choice)| (choice, (tx, ty + 68.0 + 4.0 + i as f64 * 56.0, tw, 56.0)))
            .collect()
    }

    fn share_choice_at(&self, x: f64, y: f64) -> Option<(ShareChoice, Rect)> {
        self.share_choice_rects()
            .into_iter()
            .find(|(_, (rx, ry, rw, rh))| x >= *rx && x <= rx + rw && y >= *ry && y <= ry + rh)
    }

    /// The files view's back button rect.
    fn share_files_back_rect(&self) -> Rect {
        let (dx, dy, _, _) = self.share_dialog_box();
        (dx + 24.0, dy + 18.0, 64.0, 28.0)
    }

    /// The files view's rows with their action rects: uploads first
    /// (private rows carry the Share action, shared rows the disabled
    /// Shared), then the external rows (no action).
    fn share_files_rows(&self) -> Vec<(ShareFile, &'static str, Rect, Option<Rect>)> {
        let Some(visibility) = self
            .share_dialog
            .as_ref()
            .and_then(|dialog| dialog.visibility.clone())
        else {
            return Vec::new();
        };
        let (box_x, _, box_w, _) = self.share_dialog_box();
        let mut y = {
            let (_, dy, _, _) = self.share_dialog_box();
            let mut y = dy + 78.0;
            if !(visibility.private.is_empty() && visibility.shared.is_empty()) {
                y += 24.0; // the "Your uploaded files" label
            }
            y
        };
        let mut rows = Vec::new();
        for file in visibility.private.iter() {
            rows.push((
                file.clone(),
                "private",
                (box_x + 24.0, y, box_w - 48.0, 40.0),
                Some((box_x + box_w - 24.0 - 76.0 - 12.0, y + 6.0, 76.0, 28.0)),
            ));
            y += 40.0;
        }
        for file in visibility.shared.iter() {
            rows.push((
                file.clone(),
                "shared",
                (box_x + 24.0, y, box_w - 48.0, 40.0),
                Some((box_x + box_w - 24.0 - 84.0 - 12.0, y + 6.0, 84.0, 28.0)),
            ));
            y += 40.0;
        }
        for file in visibility.external.iter() {
            rows.push((
                file.clone(),
                "external",
                (box_x + 24.0, y, box_w - 48.0, 40.0),
                None,
            ));
            y += 40.0;
        }
        rows
    }

    /// Whether the files view's Share-all button paints: React's >1
    /// private-file gate.
    fn share_files_share_all_shown(&self) -> bool {
        self.share_dialog
            .as_ref()
            .and_then(|dialog| dialog.visibility.as_ref())
            .map(|visibility| visibility.private.len() > 1)
            .unwrap_or(false)
    }

    /// The files view's Share-all button rect (more than one private
    /// file); below the rows.
    fn share_all_rect(&self) -> Rect {
        let (box_x, _, box_w, _) = self.share_dialog_box();
        let last_y = self
            .share_files_rows()
            .last()
            .map(|(_, _, (_, ry, _, rh), _)| ry + rh)
            .unwrap_or(0.0);
        (box_x + 24.0, last_y + 8.0, box_w - 48.0, 36.0)
    }

    fn share_footer_rects(&self) -> (Rect, Rect) {
        let (dx, _, dw, _) = self.share_dialog_box();
        let (_, _, _, trigger_bottom) = self.share_dialog_trigger_rect();
        let footer_y = if self.share_notice_shown() {
            let (_, _, _, notice_bottom) = self.share_notice_rect();
            notice_bottom + 12.0
        } else {
            trigger_bottom + 16.0
        };
        (
            (dx + 24.0, footer_y, 110.0, 36.0),
            (dx + dw - 24.0 - 80.0, footer_y, 80.0, 36.0),
        )
    }

    /// The search dialog's rect — React's max-w-xl (576px) command
    /// palette, centered in the frame. The height follows the content:
    /// the input row, New chat, the results (sixteen-row paint cap), or
    /// the loading/empty band.
    fn search_dialog_box(&self) -> (f64, f64, f64, f64) {
        let width = 576.0;
        let Some(dialog) = &self.search_dialog else {
            return (0.0, 0.0, width, 68.0);
        };
        let bands: f64 = self
            .search_dialog_layout()
            .iter()
            .map(|item| match item {
                SearchLayoutItem::Label(_) => 28.0,
                SearchLayoutItem::Row(_) => 36.0,
            })
            .sum();
        let band = if dialog.results.is_empty() { 48.0 } else { 0.0 };
        let height = 12.0 + 48.0 + 8.0 + 36.0 + bands + band + 12.0;
        let x = ((self.spec.width - width) / 2.0).max(8.0);
        let y = ((self.spec.height - height) / 2.0).max(8.0);
        (x, y, width, height)
    }

    /// The dialog's input row (the command input, autofocus).
    fn search_dialog_input_rect(&self) -> (f64, f64, f64, f64) {
        let (dx, dy, dw, _) = self.search_dialog_box();
        (dx + 12.0, dy + 12.0, dw - 24.0, 48.0)
    }

    /// The leading New chat row's rect.
    fn search_new_chat_rect(&self) -> (f64, f64, f64, f64) {
        let (dx, _, dw, _) = self.search_dialog_box();
        let (_, iy, _, ih) = self.search_dialog_input_rect();
        (dx + 12.0, iy + ih + 8.0, dw - 24.0, 36.0)
    }

    fn search_new_chat_hit(&self, x: f64, y: f64) -> bool {
        if self.search_dialog.is_none() {
            return false;
        }
        let (rx, ry, rw, rh) = self.search_new_chat_rect();
        x >= rx && x <= rx + rw && y >= ry && y <= ry + rh
    }

    /// The dialog body's bands (round 18): a group label or a result
    /// row, in paint order — the paint owns the geometry, the taps
    /// follow it.
    fn search_dialog_layout(&self) -> Vec<SearchLayoutItem> {
        let Some(dialog) = &self.search_dialog else {
            return Vec::new();
        };
        let mut items = Vec::new();
        let mut previous_bucket = "";
        for (index, row) in dialog.results.iter().enumerate() {
            let bucket = self.search_bucket_of(row.updated_ms);
            if !bucket.is_empty() && bucket != previous_bucket {
                items.push(SearchLayoutItem::Label(bucket));
                previous_bucket = bucket;
            }
            items.push(SearchLayoutItem::Row(index));
        }
        items
    }

    /// The adopted results' painted rows (inside the dialog, below New
    /// chat; the group labels take their own bands between them).
    fn search_result_rects(&self) -> Vec<(f64, f64, f64, f64)> {
        let Some(dialog) = &self.search_dialog else {
            return Vec::new();
        };
        if dialog.results.is_empty() {
            return Vec::new();
        }
        let (dx, _, dw, _) = self.search_dialog_box();
        let (_, ny, _, nh) = self.search_new_chat_rect();
        let mut y = ny + nh;
        let mut rects = Vec::new();
        for item in self.search_dialog_layout() {
            match item {
                SearchLayoutItem::Label(_) => y += 28.0,
                SearchLayoutItem::Row(_) => {
                    rects.push((dx + 12.0, y, dw - 24.0, 36.0));
                    y += 36.0;
                }
            }
        }
        rects
    }

    fn search_result_at(&self, x: f64, y: f64) -> Option<usize> {
        self.search_result_rects()
            .iter()
            .position(|(rx, ry, rw, rh)| x >= *rx && x <= rx + rw && y >= *ry && y <= ry + rh)
    }

    /// Close the search dialog and drop its results (every dismissal
    /// path); a fresh open starts empty (React resets the query on
    /// open).
    fn close_search(&mut self) {
        self.search_dialog = None;
    }

    /// The row menu options with rects, for ui_state (harness clicks).
    fn row_menu_options_json(&self) -> Vec<Value> {
        self.row_menu_option_rects()
            .into_iter()
            .map(|(label, x, y, w, h)| json!({"label": label, "x": x, "y": y, "width": w, "height": h}))
            .collect()
    }

    /// The Add-to-project card's rect — the row menu's card idiom,
    /// anchored where the menu was, clamped in frame (and inside the
    /// sidebar's width band on desktop).
    fn project_menu_box(&self) -> (f64, f64, f64, f64) {
        let width = 180.0;
        let height = self
            .project_menu
            .as_ref()
            .map(|menu| menu.options.len() as f64 * MENU_ROW_HEIGHT + 12.0)
            .unwrap_or(64.0);
        let sidebar = self.spec.sidebar_width;
        let max_x = if sidebar > 0.0 {
            (sidebar - width - 8.0).max(8.0)
        } else {
            (self.spec.width - width - 8.0).max(8.0)
        };
        let Some(menu) = &self.project_menu else {
            return (0.0, 0.0, width, height);
        };
        let x = menu.anchor.0.clamp(8.0, max_x);
        let y = menu
            .anchor
            .1
            .clamp(8.0, (self.spec.height - height - 8.0).max(8.0));
        (x, y, width, height)
    }

    /// The card's option rows with their rects (frame coordinates).
    fn project_menu_option_rects(&self) -> Vec<(ProjectOption, f64, f64, f64, f64)> {
        let (bx, by, bw, _) = self.project_menu_box();
        let options = self
            .project_menu
            .as_ref()
            .map(|menu| menu.options.clone())
            .unwrap_or_default();
        options
            .into_iter()
            .enumerate()
            .map(|(i, option)| {
                (
                    option,
                    bx,
                    by + 6.0 + i as f64 * MENU_ROW_HEIGHT,
                    bw,
                    MENU_ROW_HEIGHT,
                )
            })
            .collect()
    }

    fn project_menu_option_at(&self, x: f64, y: f64) -> Option<ProjectOption> {
        self.project_menu_option_rects()
            .into_iter()
            .find(|(_, ox, oy, ow, oh)| x >= *ox && x <= ox + ow && y >= *oy && y <= oy + oh)
            .map(|(option, _, _, _, _)| option)
    }

    /// The card's options with rects, for ui_state (harness clicks).
    fn project_menu_options_json(&self) -> Vec<Value> {
        self.project_menu_option_rects()
            .into_iter()
            .map(|(option, x, y, w, h)| {
                json!({
                    "id": option.id,
                    "name": option.name,
                    "current": option.current,
                    "disabled": option.disabled,
                    "x": x,
                    "y": y,
                    "width": w,
                    "height": h,
                })
            })
            .collect()
    }

    /// The delete dialog's card rect — React's centered modal: a fixed
    /// size card centered in the frame (the compiled paint has no modal
    /// donor; the card is built from React's UI, the house pattern).
    fn delete_dialog_box(&self) -> (f64, f64, f64, f64) {
        let (width, height) = (320.0, 252.0);
        let x = ((self.spec.width - width) / 2.0).max(8.0);
        let y = ((self.spec.height - height) / 2.0).max(8.0);
        (x, y, width, height)
    }

    /// The dialog's internal layout: the two choice rows and the two
    /// footer buttons, as rects in frame coordinates.
    fn delete_dialog_choice_rects(&self) -> Vec<(DeleteChoice, f64, f64, f64, f64)> {
        let (dx, dy, dw, _) = self.delete_dialog_box();
        let row_w = dw - 2.0 * 20.0;
        vec![
            (DeleteChoice::Move, dx + 20.0, dy + 74.0, row_w, 52.0),
            (DeleteChoice::Delete, dx + 20.0, dy + 134.0, row_w, 52.0),
        ]
    }

    fn delete_dialog_button_rects(&self) -> (Rect, Rect) {
        let (dx, dy, dw, _) = self.delete_dialog_box();
        // Right-aligned footer: Continue at the edge, Cancel to its left.
        let confirm = (dx + dw - 20.0 - 96.0, dy + 200.0, 96.0, 32.0);
        let cancel = (dx + dw - 20.0 - 96.0 - 8.0 - 76.0, dy + 200.0, 76.0, 32.0);
        (cancel, confirm)
    }

    /// The dialog action under a point: a choice row selects it; the
    /// footer buttons confirm or cancel.
    fn delete_dialog_action_at(&self, x: f64, y: f64) -> Option<DeleteDialogAction> {
        for (choice, rx, ry, rw, rh) in self.delete_dialog_choice_rects() {
            if x >= rx && x <= rx + rw && y >= ry && y <= ry + rh {
                return Some(DeleteDialogAction::Choice(choice));
            }
        }
        let (cancel, confirm) = self.delete_dialog_button_rects();
        if Self::rect_contains(confirm, x, y) {
            return Some(DeleteDialogAction::Continue);
        }
        if Self::rect_contains(cancel, x, y) {
            return Some(DeleteDialogAction::Cancel);
        }
        None
    }

    fn rect_contains(rect: (f64, f64, f64, f64), x: f64, y: f64) -> bool {
        let (rx, ry, rw, rh) = rect;
        x >= rx && x <= rx + rw && y >= ry && y <= ry + rh
    }

    /// Execute one row menu option: Rename opens the inline edit seeded
    /// with the row's current title; Delete emits the delete intent (the
    /// row stays until the authoritative refetch repaints — a failed
    /// delete must not vanish it); Share emits the share intent (the
    /// glue fetches the sharing state and opens the share card); Pin /
    /// Unpin emit the pin intent (the glue calls the pin actions and
    /// refreshes the pinned section).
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
                    .or_else(|| {
                        // Round 9: a pinned session that is not in the
                        // loaded past list still renames from its pin row.
                        self.pins
                            .iter()
                            .find(|row| row.id == id)
                            .map(|row| row.title.clone())
                    })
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
            "Share" => {
                self.last_action = format!("row-menu-select:{id}:Share");
            }
            "Add to project" => {
                // Round 12: the row menu closes into the project card —
                // the adopted writable projects (or React's disabled
                // placeholder when none).
                self.project_menu = Some(ProjectMenu {
                    session_id: id.clone(),
                    options: self.project_menu_options(),
                    anchor: menu.anchor,
                });
                self.last_action = format!("row-menu-select:{id}:Add to project");
            }
            "Pin" | "Unpin" => {
                self.last_action = format!("row-menu-select:{id}:{option}");
            }
            _ => {
                self.last_action = "row-menu-close".to_string();
            }
        }
    }

    /// The rect of the row being renamed (the edit card's slot), from the
    /// compiled donors when present, else the control geometry. A pinned
    /// session renames on its pin row when it is not in the past list.
    fn rename_row_rect(&self) -> Option<(f64, f64, f64, f64)> {
        let rename = self.rename.as_ref()?;
        let past = self
            .sessions
            .iter()
            .position(|row| row.id == rename.session_id);
        let pin = self.pins.iter().position(|row| row.id == rename.session_id);
        let (index, is_pin) = match (past, pin) {
            (Some(index), _) => (index, false),
            (None, Some(index)) => (index, true),
            (None, None) => return None,
        };
        if let Some(donors) = &self.session_donors {
            let y = if is_pin {
                donors.first_title_y + index as f64 * donors.pitch
            } else {
                self.painted_row_y(self.pins.len() + index)?
            };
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

    /// The rect of the drive row being renamed (the edit card's slot),
    /// from the compiled donors when present, else the control geometry.
    fn drive_rename_row_rect(&self) -> Option<(f64, f64, f64, f64)> {
        let rename = self.drive_rename.as_ref()?;
        let index = self
            .drive_rows
            .iter()
            .position(|row| row.id == rename.file_id)?;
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
        // Round 8: the v0 envelope carries BACKGROUND agents only, so it
        // replaces the background set and PRESERVES merged interactive
        // rows (a list-watch reseed must not vaporize the React app's
        // chats). Interactive rows stay first — they are the main list.
        let interactive: Vec<SessionRow> = self
            .sessions
            .iter()
            .filter(|row| row.kind == SessionKind::Interactive)
            .cloned()
            .collect();
        let background: Vec<SessionRow> = parsed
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
                kind: SessionKind::Background,
            })
            .collect();
        self.sessions = interactive.into_iter().chain(background).collect();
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

    /// The portable core behind `apply_tags_page_data` (String errors).
    fn apply_tags_page_data_core(&mut self, tags_json: &str) -> Result<u32, String> {
        let parsed = parse_tags_page_data(tags_json)?;
        let count = parsed.len() as u32;
        self.tags = parsed
            .into_iter()
            .map(|tag| TagRow {
                id: tag.id,
                name: tag.name,
                namespace: tag.namespace,
                file_count: tag.file_count,
                indexed: tag.indexed,
                created_at: tag.created_at,
                modified_at: tag.modified_at,
            })
            .collect();
        // A fresh scan is the new truth: a selection whose tag vanished
        // clears (the same rule the sessions list applies to its menus).
        if let Some(id) = &self.selected_tag {
            if !self.tags.iter().any(|tag| &tag.id == id) {
                self.selected_tag = None;
            }
        }
        Ok(count)
    }

    /// The portable core behind `apply_tag_detail` (String errors).
    fn apply_tag_detail_core(&mut self, detail_json: &str) -> Result<u32, String> {
        let detail = parse_tag_detail(detail_json)?;
        let count = detail.files.len() as u32;
        self.tag_detail = Some(detail);
        Ok(count)
    }
    /// The portable core behind `apply_drive_directory` (String errors).
    fn apply_drive_directory_core(&mut self, page_json: &str, now_ms: f64) -> Result<u32, String> {
        let page = parse_drive_directory(page_json)?;
        let count = page.entries.len() as u32;
        self.drive_target = page.target.map(|entry| DriveEntry {
            id: entry.id,
            name: entry.name,
            kind: entry.kind,
            path: entry.path,
            source_id: entry.source_id,
            source_service: entry.source_service,
        });
        self.drive_integrations = page.available_integrations;
        self.drive_rows = page
            .entries
            .into_iter()
            .map(|row| DriveRow {
                stamp: row
                    .updated_at
                    .as_deref()
                    .map(|at| relative_time_from_ms(at, now_ms))
                    .unwrap_or_default(),
                id: row.id,
                name: row.name,
                kind: row.kind,
                mime_type: row.mime_type,
                size: row.size,
                updated_at: row.updated_at,
                path: row.path,
                parent_id: row.parent_id,
                can_write: row.can_write,
                can_admin: row.can_admin,
                download: row.download,
                creator: row.creator,
                source_service: row.source_service,
                source_url: row.source_url,
                status: row.status,
                indexing_failed: row.indexing_failed,
            })
            .collect();
        self.drive_ancestors = page.ancestors;
        self.drive_next_cursor = page.next_cursor;
        self.drive_sync = page.sync;
        // A fresh page is the new truth: the rename capture and its
        // one-shot commit clear with it (the sessions list's own rule).
        self.drive_rename = None;
        self.drive_rename_committed = None;
        Ok(count)
    }

    /// The portable core behind `request_pdf` (String errors).
    fn request_pdf_core(&mut self, file_id: &str) -> Result<u32, String> {
        let id = file_id.trim();
        if id.is_empty() {
            return Err("pdf request needs a file id".to_string());
        }
        self.pdf_seq += 1;
        self.pdf_request = Some(PdfRequest {
            file_id: id.to_string(),
            seq: self.pdf_seq,
        });
        Ok(self.pdf_seq as u32)
    }

    /// The portable core behind `apply_move_projects` (String errors).
    fn apply_move_projects_core(&mut self, projects_json: &str) -> Result<u32, String> {
        let value: Value = serde_json::from_str(projects_json)
            .map_err(|err| format!("invalid move projects envelope: {err}"))?;
        let rows = value
            .as_array()
            .ok_or_else(|| "move projects data is not an array".to_string())?;
        let mut projects: Vec<MoveProjectRoot> = Vec::with_capacity(rows.len());
        for row in rows {
            let Some(id) = row.get("id").and_then(Value::as_str).map(str::trim) else {
                continue;
            };
            if id.is_empty() {
                continue;
            }
            let Some(name) = row.get("name").and_then(Value::as_str).map(str::trim) else {
                continue;
            };
            if name.is_empty() {
                continue;
            }
            projects.push(MoveProjectRoot {
                id: id.to_string(),
                name: name.to_string(),
                root_folder_file_id: row
                    .get("rootFolderFileId")
                    .and_then(Value::as_str)
                    .filter(|folder| !folder.trim().is_empty())
                    .map(str::to_string),
            });
        }
        let count = projects.len() as u32;
        self.move_projects = projects;
        Ok(count)
    }

    /// The portable core behind `apply_drive_search_results` (String
    /// errors) — the hits parse through the same row parser, the trail
    /// becoming the display stamp (React's Drive > ... suggestion line).
    fn apply_drive_search_results_core(
        &mut self,
        results_json: &str,
        _now_ms: f64,
    ) -> Result<u32, String> {
        let value: Value = serde_json::from_str(results_json)
            .map_err(|err| format!("invalid search envelope: {err}"))?;
        let rows = value
            .get("files")
            .and_then(Value::as_array)
            .ok_or_else(|| "search envelope has no files array".to_string())?;
        let mut hits: Vec<DriveRow> = Vec::with_capacity(rows.len());
        for row in rows {
            let Some(id) = row.get("id").and_then(Value::as_str).map(str::trim) else {
                continue;
            };
            if id.is_empty() {
                continue;
            }
            let Some(name) = row.get("name").and_then(Value::as_str).map(str::trim) else {
                continue;
            };
            if name.is_empty() {
                continue;
            }
            let kind = match row.get("kind").and_then(Value::as_str) {
                Some("file") => DriveKind::File,
                Some("directory") => DriveKind::Directory,
                _ => continue,
            };
            let mime_type = row
                .get("mimeType")
                .and_then(Value::as_str)
                .map(str::to_string);
            let trail = row
                .get("breadcrumbs")
                .and_then(Value::as_array)
                .map(|crumbs| {
                    crumbs
                        .iter()
                        .filter_map(|crumb| crumb.get("name").and_then(Value::as_str))
                        .collect::<Vec<_>>()
                        .join(" / ")
                })
                .unwrap_or_default();
            let status = drive_row_status(kind, mime_type.as_deref(), row.get("indexing"));
            hits.push(DriveRow {
                id: id.to_string(),
                name: name.to_string(),
                kind,
                stamp: trail,
                mime_type,
                size: row.get("size").and_then(Value::as_i64),
                updated_at: row
                    .get("contentUpdatedAt")
                    .and_then(Value::as_str)
                    .map(str::to_string),
                path: row.get("path").and_then(Value::as_str).map(str::to_string),
                parent_id: row
                    .get("parentId")
                    .and_then(Value::as_str)
                    .map(str::to_string),
                can_write: row
                    .get("capabilities")
                    .and_then(|caps| caps.get("write"))
                    .and_then(Value::as_bool)
                    .unwrap_or(false),
                can_admin: row
                    .get("capabilities")
                    .and_then(|caps| caps.get("admin"))
                    .and_then(Value::as_bool)
                    .unwrap_or(false),
                download: row
                    .get("capabilities")
                    .and_then(|caps| caps.get("download"))
                    .and_then(|download| download.get("kind"))
                    .and_then(Value::as_str)
                    .and_then(|kind| match kind {
                        "allowed" => Some(DownloadKind::Allowed),
                        "connect" => Some(DownloadKind::Connect),
                        "unavailable" => Some(DownloadKind::Unavailable),
                        _ => None,
                    }),
                creator: row
                    .get("source")
                    .and_then(|source| source.get("uploader"))
                    .and_then(|uploader| {
                        uploader
                            .get("name")
                            .and_then(Value::as_str)
                            .filter(|name| !name.trim().is_empty())
                            .or_else(|| uploader.get("email").and_then(Value::as_str))
                    })
                    .map(str::to_string),
                source_service: row
                    .get("integration")
                    .and_then(|integration| integration.get("service"))
                    .and_then(Value::as_str)
                    .map(str::to_string),
                source_url: None,
                status,
                indexing_failed: row
                    .get("indexing")
                    .and_then(|indexing| indexing.get("operations"))
                    .and_then(Value::as_array)
                    .is_some_and(|operations| {
                        operations.iter().any(|operation| {
                            is_badge_operation(
                                operation
                                    .get("operation")
                                    .and_then(Value::as_str)
                                    .unwrap_or_default(),
                            ) && operation.get("status").and_then(Value::as_str) == Some("FAILED")
                        })
                    }),
            });
        }
        let count = hits.len() as u32;
        if let Some(search) = self.drive_search.as_mut() {
            search.results = hits;
            search.cursor = None;
        }
        Ok(count)
    }

    /// The portable core behind `begin_drive_uploads` (String errors).
    fn begin_drive_uploads_core(&mut self, names_json: &str) -> Result<u32, String> {
        let value: Value = serde_json::from_str(names_json)
            .map_err(|err| format!("invalid uploads envelope: {err}"))?;
        let rows = value
            .as_array()
            .ok_or_else(|| "uploads data is not an array".to_string())?;
        let uploads: Vec<UploadProgress> = rows
            .iter()
            .filter_map(|row| {
                let name = row.as_str().map(str::trim)?;
                if name.is_empty() {
                    return None;
                }
                Some(UploadProgress {
                    name: name.to_string(),
                    percent: 0,
                })
            })
            .collect();
        let count = uploads.len() as u32;
        self.drive_uploads = uploads;
        Ok(count)
    }

    /// The portable core behind `apply_invite_suggestions` (String
    /// errors).
    fn apply_invite_suggestions_core(&mut self, people_json: &str) -> Result<u32, String> {
        let value: Value = serde_json::from_str(people_json)
            .map_err(|err| format!("invalid people envelope: {err}"))?;
        let rows = value
            .as_array()
            .ok_or_else(|| "people data is not an array".to_string())?;
        let people: Vec<SharePerson> = rows
            .iter()
            .filter_map(|row| {
                let id = row.get("id").and_then(Value::as_str).map(str::trim)?;
                if id.is_empty() {
                    return None;
                }
                let email = row.get("email").and_then(Value::as_str).map(str::trim)?;
                if email.is_empty() {
                    return None;
                }
                Some(SharePerson {
                    id: id.to_string(),
                    name: row
                        .get("name")
                        .and_then(Value::as_str)
                        .filter(|name| !name.trim().is_empty())
                        .map(str::to_string),
                    email: email.to_string(),
                })
            })
            .collect();
        let count = people.len() as u32;
        if let Some(panel) = self.share_panel.as_mut() {
            panel.suggestions = people;
            panel.invite_cursor = None;
        }
        Ok(count)
    }

    /// The portable core behind `apply_sharing_info` (String errors).
    fn apply_sharing_info_core(&mut self, info_json: &str) -> Result<u32, String> {
        let value: Value = serde_json::from_str(info_json)
            .map_err(|err| format!("invalid sharing info: {err}"))?;
        let object = value
            .as_object()
            .ok_or_else(|| "sharing info is not an object".to_string())?;
        let permission_str = |value: Option<&Value>| -> Option<&'static str> {
            match value.and_then(Value::as_str) {
                Some("READ") => Some("READ"),
                Some("WRITE") => Some("WRITE"),
                Some("ADMIN") => Some("ADMIN"),
                _ => None,
            }
        };
        let collaborators = object
            .get("collaborators")
            .and_then(Value::as_array)
            .map(|rows| {
                rows.iter()
                    .filter_map(|row| {
                        let user_id = row.get("userId").and_then(Value::as_str).map(str::trim)?;
                        if user_id.is_empty() {
                            return None;
                        }
                        let email = row
                            .get("email")
                            .and_then(Value::as_str)
                            .unwrap_or_default()
                            .to_string();
                        Some(ShareCollaborator {
                            user_id: user_id.to_string(),
                            name: row
                                .get("name")
                                .and_then(Value::as_str)
                                .filter(|name| !name.trim().is_empty())
                                .map(str::to_string),
                            email,
                            permission: permission_str(row.get("permission")),
                        })
                    })
                    .collect::<Vec<_>>()
            })
            .unwrap_or_default();
        let groups = object
            .get("groups")
            .and_then(Value::as_array)
            .map(|rows| {
                rows.iter()
                    .filter_map(|row| {
                        let group_id = row.get("groupId").and_then(Value::as_str).map(str::trim)?;
                        if group_id.is_empty() {
                            return None;
                        }
                        Some(ShareGroup {
                            group_id: group_id.to_string(),
                            label: row
                                .get("label")
                                .and_then(Value::as_str)
                                .unwrap_or("Group")
                                .to_string(),
                            permission: permission_str(row.get("permission")),
                        })
                    })
                    .collect::<Vec<_>>()
            })
            .unwrap_or_default();
        let info = ShareInfo {
            can_manage: object
                .get("canManageAccess")
                .and_then(Value::as_bool)
                .unwrap_or(false),
            org_access: permission_str(object.get("orgAccess")),
            nomic_support: object.get("nomicSupport").and_then(|support| {
                let group_id = support.get("groupId").and_then(Value::as_str)?;
                Some((
                    group_id.to_string(),
                    permission_str(support.get("permission")),
                ))
            }),
            collaborators,
            groups,
        };
        let count = info.collaborators.len() as u32;
        if let Some(panel) = self.share_panel.as_mut() {
            panel.info = Some(info);
        }
        Ok(count)
    }

    /// The portable core behind `begin_session_move` (String errors).
    fn begin_session_move_core(&mut self, session_id: &str) -> Result<u32, String> {
        let id = session_id.trim();
        if id.is_empty() {
            return Err("session move needs a session id".to_string());
        }
        self.move_seq += 1;
        self.move_picker = Some(MovePicker {
            file_ids: Vec::new(),
            session_move: Some((id.to_string(), self.move_seq)),
            selected: None,
            nav: Some(MoveNav {
                path: None,
                id: Some("upload".to_string()),
                project_id: None,
                seq: 1,
            }),
            rows: Vec::new(),
            target: None,
            ancestors: Vec::new(),
            creating: None,
        });
        self.drive_row_menu = None;
        self.drive_rename = None;
        self.drive_rename_committed = None;
        self.last_action = format!("drive-move-session-open:{id}");
        Ok(self.move_seq as u32)
    }

    /// The portable core behind `fill_move_session_uploads` (String
    /// errors).
    fn fill_move_session_uploads_core(&mut self, uploads_json: &str) -> Result<u32, String> {
        let value: Value = serde_json::from_str(uploads_json)
            .map_err(|err| format!("invalid uploads envelope: {err}"))?;
        let rows = value
            .as_array()
            .ok_or_else(|| "uploads data is not an array".to_string())?;
        let ids: Vec<String> = rows
            .iter()
            .filter_map(|row| {
                let id = row
                    .get("id")
                    .or_else(|| row.get("fileId"))
                    .and_then(Value::as_str)
                    .map(str::trim)?;
                if id.is_empty() {
                    return None;
                }
                Some(id.to_string())
            })
            .collect();
        let count = ids.len() as u32;
        if let Some(picker) = self.move_picker.as_mut() {
            picker.file_ids = ids;
            picker.session_move = None;
        }
        Ok(count)
    }

    /// The portable core behind `apply_move_directory` (String errors) —
    /// the list's parse, feeding the picker's own page (a separate
    /// explorer instance; the list's rows stay put). A fresh page is the
    /// new truth: the create capture and its commit clear with it.
    fn apply_move_directory_core(&mut self, page_json: &str, now_ms: f64) -> Result<u32, String> {
        let page = parse_drive_directory(page_json)?;
        let count = page.entries.len() as u32;
        let Some(picker) = self.move_picker.as_mut() else {
            return Ok(0);
        };
        picker.target = page.target.map(|entry| DriveEntry {
            id: entry.id,
            name: entry.name,
            kind: entry.kind,
            path: entry.path,
            source_id: entry.source_id,
            source_service: entry.source_service,
        });
        picker.rows = page
            .entries
            .into_iter()
            .map(|row| DriveRow {
                stamp: row
                    .updated_at
                    .as_deref()
                    .map(|at| relative_time_from_ms(at, now_ms))
                    .unwrap_or_default(),
                id: row.id,
                name: row.name,
                kind: row.kind,
                mime_type: row.mime_type,
                size: row.size,
                updated_at: row.updated_at,
                path: row.path,
                parent_id: row.parent_id,
                can_write: row.can_write,
                can_admin: row.can_admin,
                download: row.download,
                creator: row.creator,
                source_service: row.source_service,
                source_url: row.source_url,
                status: row.status,
                indexing_failed: row.indexing_failed,
            })
            .collect();
        picker.ancestors = page.ancestors;
        picker.creating = None;
        self.move_create_committed = None;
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
            // The surface switched: open menus and the chat's search
            // dialog are the previous surface's transient state (the
            // same rule the fresh-scan adopt applies to stale
            // selections). A landing document also FULFILLS whatever
            // producer request was pending (the fetch pipeline it
            // triggered is done).
            self.menu = None;
            self.row_menu = None;
            self.search_dialog = None;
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
        if self.workflows_screen && self.spec.name == "desktop" {
            // React's page: the composer card cluster and the sidebar's
            // chat-search affordance are not on the workflows page; the
            // card's controls stop answering taps while it is hidden.
            if control.in_card && matches!(control.kind, Kind::Input | Kind::Submit | Kind::Menu(_))
            {
                return false;
            }
            if control.id == "sidebar-search" {
                return false;
            }
        }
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
        if self.settings_screen && self.spec.name == "desktop" {
            // React's page: the composer card cluster is not on the
            // settings pages (the welcome and the composer yield); the
            // card's controls stop answering taps while the pages cover
            // them. The sidebar's own affordances stay live.
            if control.in_card && matches!(control.kind, Kind::Input | Kind::Submit | Kind::Menu(_))
            {
                return false;
            }
        }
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
        let rows = self.menu_options_for(menu_index).len().max(1) as f64;
        (x, y + h + 4.0, w.max(180.0), rows * MENU_ROW_HEIGHT + 12.0)
    }

    /// The options one control's menu lists. The model picker's rows come
    /// from the server (round 8: getPickerOptions via the invoker); every
    /// other menu keeps its compiled constants. The picker's fail-soft
    /// default prepends "Auto" to the compiled demo rows — Auto is the
    /// product's real picker row.
    fn menu_options_for(&self, menu_index: usize) -> Vec<String> {
        let control = &self.spec.controls[menu_index];
        match control.kind {
            Kind::Menu(options) if control.id == "model" => match self.model_options.as_ref() {
                Some(rows) => rows.iter().map(|(label, _)| label.clone()).collect(),
                None => ["Auto"]
                    .iter()
                    .chain(options.iter())
                    .map(|o| o.to_string())
                    .collect(),
            },
            Kind::Menu(options) => options.iter().map(|o| o.to_string()).collect(),
            _ => Vec::new(),
        }
    }

    fn menu_option_rects(&self, menu_index: usize) -> Vec<(String, f64, f64, f64, f64)> {
        let (bx, by, bw, _) = self.menu_box(menu_index);
        self.menu_options_for(menu_index)
            .into_iter()
            .enumerate()
            .map(|(i, option)| {
                (
                    option,
                    bx,
                    by + 6.0 + i as f64 * MENU_ROW_HEIGHT,
                    bw,
                    MENU_ROW_HEIGHT,
                )
            })
            .collect()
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
            // Round 8: the picker's selection persists as the served
            // VALUE (what the launch paths send); the label paints.
            self.selected_model = if option == "Auto" {
                "auto".to_string()
            } else {
                self.model_options
                    .as_ref()
                    .and_then(|rows| {
                        rows.iter()
                            .find(|(label, _)| label == option)
                            .map(|(_, value)| value.clone())
                    })
                    .unwrap_or_else(|| option.to_string())
            };
        }
        // Projects slice 1: the shell's screen navigation — the home-pill's
        // Projects destination opens the projects area, the same menu's
        // Home returns to the chat surface. State first; the paint follows.
        if id == "home-pill" && option == "Projects" {
            self.projects_screen = true;
            self.project_detail = None;
            // Destinations-exclusive: entering leaves the settings area.
            self.leave_settings_screen();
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
        // Workflows parity: the shell's screen follows its destinations —
        // the home-pill's Workflows entry opens the workflows surface
        // (the mobile compile has no sidebar items), the home-pill's
        // Home returns to the chat surface and unmounts the page's view
        // state the way React's navigation does.
        if id == "home-pill" && option == "Workflows" {
            self.enter_workflows_screen();
        }
        if id == "home-pill" && option == "Home" {
            self.leave_workflows_screen();
        }
        // Workflows parity: a new chat navigates back into the chat
        // surface, wherever the viewer was.
        if id == "hamburger" && option == "New chat" {
            self.leave_workflows_screen();
        }
        // Global-search parity: the shell's screen follows its destinations
        // — the home-pill's Home and the hamburger's New chat return to the
        // chat surface from the results page (React's navigation away).
        if (id == "home-pill" && option == "Home") || (id == "hamburger" && option == "New chat") {
            self.leave_search_screen();
        }
        // Tags slice 3: the shell's screen navigation — the home-pill's
        // Tags destination opens the tags area's LIST (clearing any open
        // detail), the same menu's Home and a new session return to the
        // chat surface (React parity: starting a new chat navigates back
        // into the chat, wherever the viewer was).
        if id == "home-pill" && option == "Tags" {
            self.tags_screen = true;
            self.tag_detail = None;
            // The destinations are exclusive (React navigates away):
            // opening Tags leaves the other screens.
            self.leave_workflows_screen();
            self.leave_search_screen();
            self.leave_settings_screen();
            self.projects_screen = false;
            self.project_detail = None;
            self.project_create = None;
            self.projects_search = String::new();
            self.projects_search_focus = false;
            self.drive_screen = false;
            self.drive_nav = None;
            self.drive_file = None;
            self.drive_row_menu = None;
            self.drive_rename = None;
            self.drive_rename_committed = None;
            self.move_picker = None;
            self.move_root_menu = None;
            self.move_create_committed = None;
            self.share_panel = None;
            self.drive_header_menu = None;
            self.drive_create_draft = None;
            self.drive_create_committed = None;
            self.drive_selected.clear();
            self.drive_last_selected_index = None;
            self.drive_bar_confirm = None;
        }
        if (id == "home-pill" && option == "Home") || (id == "hamburger" && option == "New chat") {
            self.tags_screen = false;
            self.tag_detail = None;
        }
        // Settings parity: the hamburger's Settings destination opens the
        // settings area (React's drawer maps the sidebar user menu's
        // Personal Settings entry); Home and a new session return to the
        // chat surface.
        if id == "hamburger" && option == "Settings" {
            self.enter_settings_screen();
        }
        if (id == "home-pill" && option == "Home") || (id == "hamburger" && option == "New chat") {
            self.leave_settings_screen();
        }
        // Settings parity: the desktop profile strip is React's sidebar
        // user menu's trigger — its Personal Settings entry opens the
        // settings area the same way.
        if id == "profile" && option == "Personal Settings" {
            self.enter_settings_screen();
        }
        self.ring = Some(menu_index);
        self.last_action = format!("menu-select:{id}:{option}");
        // Drive slice 1: the drive area opens from the sidebar's Drive
        // destination (desktop) or the mobile drawer's Drive entry (the
        // React app's mobile nav maps the sidebar's Drive link onto the
        // drawer).
        if id == "hamburger" && option == "Drive" {
            self.open_drive_root();
        }
        // Drive slice 1: the shell's Home (the home-pill) and a new
        // session (the hamburger) navigate back into the chat surface,
        // wherever the viewer was — the drive area closes with them.
        if (id == "home-pill" && option == "Home") || (id == "hamburger" && option == "New chat") {
            self.drive_screen = false;
            self.drive_nav = None;
            self.drive_file = None;
            self.drive_row_menu = None;
            self.drive_rename = None;
            self.drive_rename_committed = None;
            self.move_picker = None;
            self.move_root_menu = None;
            self.move_create_committed = None;
            self.share_panel = None;
            self.drive_header_menu = None;
            self.drive_create_draft = None;
            self.drive_create_committed = None;
            self.drive_selected.clear();
            self.drive_last_selected_index = None;
            self.drive_bar_confirm = None;
        }
    }

    fn set_selection(&mut self, key: String, value: Value) {
        self.selection.retain(|(k, _)| *k != key);
        self.selection.push((key, value));
    }

    /// Open the drive area at its root (the sidebar's Drive destination —
    /// React's /drive). A fresh open re-points the fetch trigger at the
    /// root and bumps the seq, so a re-open retriggers the fetch (the
    /// same seq rationale as the PDF lane's pdfRequest); the adopted rows
    /// stay until the refetch lands, and any open file page closes.
    fn open_drive_root(&mut self) {
        self.drive_screen = true;
        // Destinations-exclusive: entering leaves the settings area.
        self.leave_settings_screen();
        self.drive_file = None;
        self.drive_seq += 1;
        self.drive_nav = Some(DriveNav {
            path: Some("/".to_string()),
            id: None,
            seq: self.drive_seq,
        });
    }

    /// Open the share panel for one file (React's FolderShareDialog): the
    /// panel carries the file and the read trigger publishes (the
    /// pdfRequest seq pattern); the copy link is the drive route.
    fn open_share_panel(&mut self, file_id: String, is_folder: bool) {
        self.share_seq += 1;
        self.share_panel = Some(SharePanel {
            copy_link: format!("/drive/{file_id}"),
            file_id,
            is_folder,
            info: None,
            invite: None,
            suggestions: Vec::new(),
            invite_cursor: None,
            invite_access: "view",
            pending_org: None,
            read_seq: self.share_seq,
            row_menu: None,
        });
        self.drive_row_menu = None;
        self.drive_rename = None;
        self.drive_rename_committed = None;
        self.last_action = "drive-share-open".to_string();
    }

    /// The share panel's painted rows — the layout the paint and the tap
    /// dispatch share: the copy-link affordance, the general-access row
    /// (its value), the group rows, the collaborator rows, and the invite
    /// affordance. Rows the viewer can't manage stay painted but dead
    /// (React's disabled selects).
    fn share_panel_rows(&self) -> Vec<String> {
        let Some(panel) = &self.share_panel else {
            return Vec::new();
        };
        // React's panel order: the invite row, the individuals, the
        // project groups, Nomic Support, and the general access scope;
        // the Copy link is the dialog footer's affordance and trails.
        let mut rows = vec!["Add people".to_string()];
        for person in &panel.suggestions {
            rows.push(person.email.clone());
        }
        if let Some(info) = &panel.info {
            for person in &info.collaborators {
                rows.push(person.name.clone().unwrap_or_else(|| person.email.clone()));
            }
            for group in &info.groups {
                rows.push(match group.permission {
                    Some("ADMIN") => format!("{} \u{b7} Can admin", group.label),
                    Some("WRITE") => format!("{} \u{b7} Can edit", group.label),
                    Some("READ") => format!("{} \u{b7} Can view", group.label),
                    _ => format!("{} \u{b7} No access", group.label),
                });
            }
            if let Some((_, permission)) = &info.nomic_support {
                rows.push(match permission {
                    Some("READ") => "Nomic Support \u{b7} Can view".to_string(),
                    Some("WRITE") => "Nomic Support \u{b7} Can edit".to_string(),
                    Some("ADMIN") => "Nomic Support \u{b7} Can admin".to_string(),
                    _ => "Nomic Support \u{b7} No access".to_string(),
                });
            }
            rows.push(match info.org_access {
                Some("WRITE") => "Can edit".to_string(),
                Some("READ") => "Can view".to_string(),
                _ => "Invited only".to_string(),
            });
        }
        rows.push("Copy link".to_string());
        rows
    }

    /// Navigate to a breadcrumb crumb (the React header trail's links):
    /// picker browses from My Drive — the uploads root, the dialog's own
    /// default — and the fetch trigger carries the uploads slug for the
    /// bridge's resolve lane.
    /// The OPEN dispatch's viewer entry (the PDF lane's producer notes):
    /// a PDF-like file's open fires request_pdf ONCE per open (the seq
    /// models open→Close→re-open — every open bumps it), the surface
    /// never throwing on a valid id; a non-PDF id would fetch file-info
    /// and fail at render-pages, so only application/pdf dispatches —
    /// React's viewer routing matched.
    fn dispatch_viewer_entry(&mut self, entry: &DriveRow) {
        let is_pdf = entry
            .mime_type
            .as_deref()
            .map(|mime| mime.trim().eq_ignore_ascii_case("application/pdf"))
            .unwrap_or(false);
        if !is_pdf {
            return;
        }
        let _ = self.request_pdf_core(&entry.id);
    }

    /// Open one search hit (React's suggestion selection): a file opens
    /// its page (riding the list row's own data when present), a
    /// directory navigates into it. The capture closes with the
    /// navigation.
    fn open_drive_hit(&mut self, hit: DriveRow) {
        self.drive_search = None;
        // React's clearSelection on every navigation (the path effect).
        self.drive_selected.clear();
        self.drive_last_selected_index = None;
        self.last_action = format!("drive-search-open:{}", hit.id);
        if hit.kind == DriveKind::File {
            let id = hit.id.clone();
            let entry = self
                .drive_rows
                .iter()
                .find(|row| row.id == id.as_str())
                .cloned()
                .unwrap_or(hit);
            let openable =
                mime_is_context_ready(entry.mime_type.as_deref().and_then(mime_category));
            self.drive_file = Some(entry.clone());
            self.drive_screen = true;
            if openable {
                self.dispatch_viewer_entry(&entry);
            }
        } else {
            self.drive_file = None;
            self.drive_seq += 1;
            let nav_id = hit.path.is_none().then_some(hit.id);
            self.drive_nav = Some(DriveNav {
                path: hit.path,
                id: nav_id,
                seq: self.drive_seq,
            });
        }
    }

    /// Close the drive search capture (the toggle, Escape, a navigation).
    fn close_drive_search(&mut self) {
        self.drive_search = None;
        self.focus = false;
        self.last_action = "drive-search-close".to_string();
    }

    fn open_move_picker(&mut self, file_id: String) {
        self.move_picker = Some(MovePicker {
            file_ids: vec![file_id],
            session_move: None,
            selected: None,
            nav: Some(MoveNav {
                path: None,
                id: Some("upload".to_string()),
                project_id: None,
                seq: 1,
            }),
            rows: Vec::new(),
            target: None,
            ancestors: Vec::new(),
            creating: None,
        });
        self.drive_row_menu = None;
        self.drive_rename = None;
        self.drive_rename_committed = None;
        self.last_action = "drive-move-open".to_string();
    }

    /// Open the move picker for a SESSION's uploads (the Assistant area's
    /// delete dialog handing off — React's delete-session dialog routing
    /// the move choice to the Drive area's move-files surface). The
    /// picker opens pending: the request publishes as
    /// driveMove.sessionMove {sessionId, seq} (the pdfRequest seq
    /// pattern — deliberately NOT a selection key), and the bridge fills
    /// the carried files through the uploads lane. Returns the request's
    /// seq.
    pub fn begin_session_move(&mut self, session_id: String) -> Result<u32, JsValue> {
        self.begin_session_move_core(&session_id)
            .map_err(|err| JsValue::from_str(&err))
    }

    /// Fill the pending session move with the session's uploads (the
    /// bridge's getSessionUploads output). Returns the number of files
    /// carried; rows without an id are skipped (an upload without its
    /// identity is not one the dialog can move). A malformed envelope
    /// adopts nothing and errors.
    pub fn fill_move_session_uploads(&mut self, uploads_json: String) -> Result<u32, JsValue> {
        self.fill_move_session_uploads_core(&uploads_json)
            .map_err(|err| JsValue::from_str(&err))
    }

    /// The move picker's painted rows — the layout the paint and the tap
    /// dispatch share so they can never drift: the root row (React's
    /// dropdown trigger), the trail crumbs, the page's rows (folders
    /// navigate, files render dead — React's folders-only selection), and
    /// the create/Move-here affordances.
    fn move_picker_rows(&self) -> Vec<String> {
        let Some(picker) = &self.move_picker else {
            return Vec::new();
        };
        let mut rows = vec!["My Drive".to_string()];
        let parents = picker.ancestors.len().saturating_sub(1);
        for crumb in picker.ancestors.iter().take(parents) {
            rows.push(crumb.name.clone());
        }
        for row in &picker.rows {
            rows.push(row.name.clone());
        }
        rows.push("+ Create folder".to_string());
        rows.push("Move here".to_string());
        rows
    }

    /// Navigate the move picker (React's picker navigation): a path
    /// re-points directly, an id resolves through the bridge's resolve
    /// lane — with the project scope riding when the picker browses a
    /// project's tree (the caller supplies the scope; the within-tree
    /// callers pass the picker's current one).
    fn navigate_move_picker(&mut self, path: Option<String>, id: Option<String>) {
        let project_id = self
            .move_picker
            .as_ref()
            .and_then(|picker| picker.nav.as_ref())
            .and_then(|nav| nav.project_id.clone());
        self.navigate_move_picker_scoped(path, id, project_id);
    }

    /// The scoped form — a root switch sets the scope it switches to.
    fn navigate_move_picker_scoped(
        &mut self,
        path: Option<String>,
        id: Option<String>,
        project_id: Option<String>,
    ) {
        let Some(picker) = self.move_picker.as_mut() else {
            return;
        };
        let seq = picker.nav.as_ref().map(|nav| nav.seq).unwrap_or(0) + 1;
        picker.nav = Some(MoveNav {
            path,
            id,
            project_id,
            seq,
        });
    }

    /// Navigate to a breadcrumb crumb (the React header trail's links):
    /// the root crumb re-points at the drive root, a parent crumb at its
    /// own path (a crumb without a path resolves by id, the same lane a
    /// pathless row rides). The file page closes — the crumb navigates
    /// the LIST.
    fn navigate_drive_crumb(&mut self, crumb: usize) {
        // React's clearSelection on every navigation (the path effect).
        self.drive_selected.clear();
        self.drive_last_selected_index = None;
        let trail = self.drive_crumb_rows();
        let Some((root_label, entry)) = trail.get(crumb) else {
            return;
        };
        let (path, id) = match entry {
            Some(crumb) => (crumb.path.clone(), crumb.id.clone()),
            None => (Some("/".to_string()), String::new()),
        };
        let _ = root_label;
        self.drive_file = None;
        self.drive_seq += 1;
        self.drive_nav = Some(DriveNav {
            path: path.clone(),
            id: path.is_none().then_some(id),
            seq: self.drive_seq,
        });
        self.last_action = format!("select-drive-crumb:{crumb}");
    }

    /// Open the move picker for a SELECTION (the bar's Move): the carried
    /// files are the selection's ids.
    fn open_move_picker_ids(&mut self, file_ids: Vec<String>) {
        self.drive_search = None;
        self.move_seq += 1;
        self.move_picker = Some(MovePicker {
            file_ids,
            session_move: None,
            selected: None,
            nav: Some(MoveNav {
                path: None,
                id: Some("upload".to_string()),
                project_id: None,
                seq: 1,
            }),
            rows: Vec::new(),
            target: None,
            ancestors: Vec::new(),
            creating: None,
        });
        self.drive_row_menu = None;
        self.drive_rename = None;
        self.drive_rename_committed = None;
        self.drive_selected.clear();
        self.drive_last_selected_index = None;
        self.last_action = "drive-move-open".to_string();
    }

    /// The bar menu's box (the row menu's card idiom at the label band's
    /// tap point); the confirm step re-renders it with two options.
    fn drive_bar_menu_box(&self) -> (f64, f64, f64, f64) {
        let width = 140.0;
        let count = if self.drive_bar_confirm.is_some() {
            2
        } else {
            self.drive_bar_options().len()
        };
        let height = count as f64 * MENU_ROW_HEIGHT + 12.0;
        let Some((ax, ay)) = self.drive_bar_menu else {
            return (0.0, 0.0, width, height);
        };
        let sidebar = self.spec.sidebar_width;
        let max_x = if sidebar > 0.0 {
            (sidebar - width - 8.0).max(8.0)
        } else {
            (self.spec.width - width - 8.0).max(8.0)
        };
        let x = ax.clamp(8.0, max_x);
        let y = ay.clamp(8.0, (self.spec.height - height - 8.0).max(8.0));
        (x, y, width, height)
    }

    /// The header menu's box (the row menu's card idiom at the label
    /// band's tap point).
    fn drive_header_menu_box(&self) -> (f64, f64, f64, f64) {
        let width = 140.0;
        let height = 2.0 * MENU_ROW_HEIGHT + 12.0;
        let Some((ax, ay)) = self.drive_header_menu else {
            return (0.0, 0.0, width, height);
        };
        let sidebar = self.spec.sidebar_width;
        let max_x = if sidebar > 0.0 {
            (sidebar - width - 8.0).max(8.0)
        } else {
            (self.spec.width - width - 8.0).max(8.0)
        };
        let x = ax.clamp(8.0, max_x);
        let y = ay.clamp(8.0, (self.spec.height - height - 8.0).max(8.0));
        (x, y, width, height)
    }

    fn drive_header_option_rects(&self) -> Vec<(String, f64, f64, f64, f64)> {
        let (bx, by, bw, _) = self.drive_header_menu_box();
        vec!["Add files", "Create folder", "Start session"]
            .into_iter()
            .map(String::from)
            .enumerate()
            .map(|(i, label)| {
                (
                    label,
                    bx,
                    by + 6.0 + i as f64 * MENU_ROW_HEIGHT,
                    bw,
                    MENU_ROW_HEIGHT,
                )
            })
            .collect()
    }

    fn drive_header_option_at(&self, x: f64, y: f64) -> Option<String> {
        self.drive_header_option_rects()
            .into_iter()
            .find(|(_, ox, oy, ow, oh)| x >= *ox && x <= ox + ow && y >= *oy && y <= oy + oh)
            .map(|(label, _, _, _, _)| label)
    }

    /// Execute one header-menu option (the no-inert rule): Create folder
    /// opens the capture (the parent is the viewed folder), Start session
    /// publishes the create-with-file observable and lands in the chat.
    fn execute_drive_header_option(&mut self, option: &str) {
        let target_id = self
            .drive_target
            .as_ref()
            .map(|target| target.id.clone())
            .unwrap_or_default();
        self.drive_header_menu = None;
        match option {
            "Add files" => {
                // React's bar's primary action: the file input opens (the
                // bridge's own multi-file input — the upload lane's bytes
                // flow is bridge-side).
                self.last_action = "drive-header-upload".to_string();
            }
            "Create folder" => {
                if self.drive_create_draft.is_none() {
                    self.drive_create_draft = Some(String::new());
                    self.focus = true;
                    self.caret_on = true;
                }
                self.last_action = "drive-header-create-intent".to_string();
            }
            "Start session" => {
                self.last_action = format!("drive-header-session:{target_id}");
                // React's Start session routes to the chat surface with
                // the folder attached (the bridge's create-and-bind).
                self.drive_screen = false;
                self.drive_nav = None;
                self.drive_file = None;
                self.drive_row_menu = None;
                self.drive_rename = None;
                self.drive_rename_committed = None;
                self.drive_selected.clear();
                self.drive_last_selected_index = None;
            }
            _ => {
                self.last_action = "drive-header-close".to_string();
            }
        }
    }

    /// The bar menu's option rects.
    fn drive_bar_option_rects(&self) -> Vec<(String, f64, f64, f64, f64)> {
        let (bx, by, bw, _) = self.drive_bar_menu_box();
        let labels: Vec<String> = if self.drive_bar_confirm.is_some() {
            vec!["Continue".to_string(), "Cancel".to_string()]
        } else {
            self.drive_bar_options()
                .into_iter()
                .map(String::from)
                .collect()
        };
        labels
            .into_iter()
            .enumerate()
            .map(|(i, label)| {
                (
                    label,
                    bx,
                    by + 6.0 + i as f64 * MENU_ROW_HEIGHT,
                    bw,
                    MENU_ROW_HEIGHT,
                )
            })
            .collect()
    }

    fn drive_bar_option_at(&self, x: f64, y: f64) -> Option<String> {
        self.drive_bar_option_rects()
            .into_iter()
            .find(|(_, ox, oy, ow, oh)| x >= *ox && x <= ox + ow && y >= *oy && y <= oy + oh)
            .map(|(label, _, _, _, _)| label)
    }

    /// Execute one bar-menu option (the no-inert rule); the delete's
    /// choice lands as the confirm step (the menu's second state).
    fn execute_drive_bar_option(&mut self, option: &str) {
        if self.drive_bar_confirm.is_some() {
            match option {
                "Continue" => {
                    let ids = self.drive_bar_confirm.take().unwrap_or_default();
                    self.drive_selected.clear();
                    self.drive_last_selected_index = None;
                    self.drive_bar_menu = None;
                    self.last_action = format!("drive-bar-delete:{}", ids.join(","));
                }
                _ => {
                    self.drive_bar_confirm = None;
                    self.drive_bar_menu = None;
                    self.last_action = "drive-bar-delete-cancel".to_string();
                }
            }
            return;
        }
        match option {
            "Clear" => {
                self.drive_selected.clear();
                self.drive_last_selected_index = None;
                self.drive_bar_menu = None;
                self.last_action = "drive-bar-clear".to_string();
            }
            "Start session" => {
                let ids = self.drive_selected.clone();
                self.drive_bar_menu = None;
                self.last_action = format!("drive-bar-session:{}", ids.join(","));
            }
            "Move" => {
                let ids = self.drive_selected.clone();
                self.drive_bar_menu = None;
                self.open_move_picker_ids(ids);
            }
            "Delete" => {
                // The confirm step re-renders INSIDE the menu (the menu's
                // second state) — the menu stays open.
                self.drive_bar_confirm = Some(self.drive_selected.clone());
                self.last_action = "drive-bar-delete-confirm".to_string();
            }
            _ => {
                self.drive_bar_menu = None;
                self.last_action = "drive-bar-close".to_string();
            }
        }
    }

    /// The plain selection: ONE row (replacing — React's plain click).
    fn apply_plain_drive_selection(&mut self, row: usize, id: &str) {
        self.drive_selected = vec![id.to_string()];
        self.drive_last_selected_index = Some(row);
    }

    /// The ctrl/meta toggle (React's toggle-one).
    fn toggle_drive_selection(&mut self, row: usize, id: &str) {
        if let Some(position) = self
            .drive_selected
            .iter()
            .position(|selected| selected == id)
        {
            self.drive_selected.remove(position);
        } else {
            self.drive_selected.push(id.to_string());
        }
        self.drive_last_selected_index = Some(row);
    }

    /// The shift range (React's range from the last-selected row).
    fn range_drive_selection(&mut self, row: usize) {
        let Some(anchor) = self.drive_last_selected_index else {
            // No anchor: React's selection treats it as the plain click.
            let id = self.drive_rows.get(row).map(|row| row.id.clone());
            if let Some(id) = id {
                self.apply_plain_drive_selection(row, &id);
            }
            return;
        };
        let (start, end) = if anchor <= row {
            (anchor, row)
        } else {
            (row, anchor)
        };
        self.drive_selected = self
            .drive_rows
            .get(start..=end)
            .map(|rows| rows.iter().map(|row| row.id.clone()).collect())
            .unwrap_or_default();
        // The anchor stays (React's shift extends from the original
        // anchor; a subsequent plain click re-anchors).
    }

    fn open_drive_row(&mut self, row: usize) -> String {
        let Some(entry) = self.drive_rows.get(row).cloned() else {
            return self.last_action.clone();
        };
        // React's clearSelection on every navigation (the path effect).
        self.drive_selected.clear();
        self.drive_last_selected_index = None;
        let id = entry.id.clone();
        if entry.kind == DriveKind::File {
            // React's canOpenRow gate: a type no viewer opens stays put
            // (the row renders, nothing opens).
            if !mime_is_context_ready(entry.mime_type.as_deref().and_then(mime_category)) {
                self.last_action = "drive-row-blocked".to_string();
                return self.last_action.clone();
            }
            self.dispatch_viewer_entry(&entry);
            self.drive_file = Some(entry);
            self.last_action = format!("drive-row-open:{id}");
            return self.last_action.clone();
        }
        self.drive_file = None;
        self.drive_seq += 1;
        self.drive_nav = Some(DriveNav {
            path: entry.path.clone(),
            id: entry.path.is_none().then_some(id),
            seq: self.drive_seq,
        });
        self.last_action = format!("select-drive-row:{row}");
        self.last_action.clone()
    }

    fn dispatch(
        &mut self,
        index: usize,
        x: f64,
        y: f64,
        is_double: bool,
        modifiers: Option<TapModifiers>,
    ) {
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
                // Drive slice 4: the drive screen's search control opens
                // the DRIVE search capture (React's FileSearchBar on the
                // drive pages); the chat surface's own search keeps its
                // behavior.
                if self.drive_screen || self.move_picker.is_some() {
                    if self.drive_search.is_some() {
                        self.close_drive_search();
                    } else {
                        self.drive_search = Some(DriveSearch {
                            draft: String::new(),
                            results: Vec::new(),
                            cursor: None,
                            seq: 1,
                        });
                        self.focus = true;
                        self.caret_on = true;
                        self.last_action = "drive-search-open".to_string();
                    }
                    return;
                }
                if self.search_dialog.is_some() {
                    self.close_search();
                    self.last_action = "search-close".to_string();
                } else {
                    // Round 17: React's SearchChatsDialog — autofocus on
                    // open (the glue takes the hidden native input).
                    self.search_dialog = Some(SearchDialog {
                        query: String::new(),
                        applied_query: String::new(),
                        results: Vec::new(),
                        loading: false,
                    });
                    self.focus = true;
                    self.caret_on = true;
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
                // Workflows parity: the sidebar navigates — the
                // Workflows item opens the workflows browse surface
                // (a fresh page state when it opens from elsewhere,
                // React's remount), every other sidebar item navigates
                // out of it (React: the sidebar's destinations are
                // exclusive).
                if control.id == "workflows" {
                    self.enter_workflows_screen();
                } else {
                    self.leave_workflows_screen();
                }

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
                    // Tags slice 3: a new session navigates back into the
                    // chat surface, wherever the viewer was.
                    self.tags_screen = false;
                    self.tag_detail = None;
                    // Projects slice 1: a new session navigates back into
                    // the chat surface, wherever the viewer was.
                    self.projects_screen = false;
                    self.project_detail = None;
                    self.project_create = None;
                    self.projects_search = String::new();
                    self.projects_search_focus = false;
                    self.text = String::new();
                    self.focus = true;
                    // Drive slice 1: a new session navigates back into the
                    // chat surface, wherever the viewer was.
                    self.drive_screen = false;
                    self.drive_nav = None;
                    self.drive_file = None;
                    self.drive_row_menu = None;
                    self.drive_rename = None;
                    self.drive_rename_committed = None;
                    self.move_picker = None;
                    self.move_root_menu = None;
                    self.move_create_committed = None;
                    self.share_panel = None;
                    // Settings parity: a new session navigates back into
                    // the chat surface the same way.
                    self.leave_settings_screen();
                }
                if control.id == "drive" {
                    // Drive slice 1: the sidebar's Drive destination opens
                    // the drive area at its root — React's /drive.
                    self.open_drive_root();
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
                    if self.tags_screen && self.tag_detail.is_none() {
                        // Tags slice 3: the tags LIST's rows select the
                        // tapped tag — the selection carries the tag's id
                        // (the detail surface's affordance). The slot
                        // AFTER the tags is the create affordance; slots
                        // beyond it are dead.
                        if row == self.tags.len() as i64 {
                            // The create affordance opens the name
                            // capture (the fourth input context) — the
                            // composer owns the keystrokes from here.
                            if self.tag_create.is_none() {
                                self.tag_create = Some(String::new());
                                self.focus = true;
                                self.caret_on = true;
                            }
                            self.set_selection("tag-create".to_string(), Value::Bool(true));
                            self.last_action = "tag-create-intent".to_string();
                        } else if let Some(tag) = self.tags.get(row as usize) {
                            let id = tag.id.clone();
                            self.set_selection("tag-row".to_string(), Value::from(row));
                            self.selected_tag = Some(id);
                            self.last_action = format!("select-tag-row:{row}");
                        }
                    } else {
                        // Drive slice 1: the drive LIST's rows answer taps
                        // while the drive screen owns the region — a folder
                        // navigates into the folder, a file opens the file
                        // page. The slots beyond the adopted rows are dead.
                        // Drive slice 4: the search results' taps navigate to
                        // the hits while the capture is open (React's
                        // suggestion selection).
                        if self.drive_search.is_some() {
                            let hit = self
                                .drive_search
                                .as_ref()
                                .and_then(|search| search.results.get(row as usize))
                                .cloned();
                            if let Some(hit) = hit {
                                self.open_drive_hit(hit);
                            }
                            return;
                        }
                        // Drive slice 3: the share panel's rows answer taps
                        // while the panel owns the region — the copy link
                        // copies, the general-access row and the collaborator
                        // rows open their access menus, the invite affordance
                        // opens the capture.
                        if self.share_panel.is_some() {
                            let rows = self.share_panel_rows();
                            let Some(text) = rows.get(row as usize) else {
                                return;
                            };
                            self.dispatch_share_panel_row(row as usize, text);
                            return;
                        }
                        // Drive slice 3: the move picker's rows answer taps
                        // while the picker owns the region — the root row
                        // opens the root-switch menu, the trail crumbs
                        // navigate, folder rows navigate in (the destination
                        // follows the view), file rows are dead (React's
                        // folders-only selection), and the affordances act.
                        if self.move_picker.is_some() {
                            let rows = self.move_picker_rows();
                            let Some(text) = rows.get(row as usize) else {
                                return;
                            };
                            self.dispatch_move_picker_row(row as usize, text, is_double);
                            return;
                        }
                        if self.drive_screen && self.drive_file.is_none() {
                            // Drive slice 3: the breadcrumb trail's rows sit
                            // above the file rows; a crumb tap navigates to
                            // the crumb (the React header trail's links).
                            let trail_len = self.drive_crumb_rows().len();
                            if (row as usize) < trail_len {
                                self.set_selection("drive-crumb".to_string(), Value::from(row));
                                self.navigate_drive_crumb(row as usize);
                                return;
                            }
                            let file_row = row as usize - trail_len;
                            if file_row < self.drive_rows.len() {
                                // Drive slice 8: the checkbox column's pure
                                // toggle (React's stopPropagation'd checkbox —
                                // the row's select/open never fires from it).
                                if x <= 40.0 {
                                    let id = self.drive_rows[file_row].id.clone();
                                    if let Some(position) = self
                                        .drive_selected
                                        .iter()
                                        .position(|selected| selected == &id)
                                    {
                                        self.drive_selected.remove(position);
                                    } else {
                                        self.drive_selected.push(id.clone());
                                    }
                                    self.drive_last_selected_index = Some(file_row);
                                    self.last_action = format!("drive-checkbox-toggle:{id}");
                                    return;
                                }
                                // Drive slice 6: React's selection semantics —
                                // the plain tap selects ONE (replacing), the
                                // ctrl/meta tap toggles, the shift tap selects
                                // the range from the last-selected row; the
                                // double tap opens (the row's own open).
                                let id = self.drive_rows[file_row].id.clone();
                                self.set_selection("drive-row".to_string(), Value::from(row));
                                match (is_double, modifiers) {
                                    (true, _) => {
                                        self.apply_plain_drive_selection(file_row, &id);
                                        let action = self.open_drive_row(file_row);
                                        self.last_action = action;
                                    }
                                    (false, Some(mods)) if mods.ctrl => {
                                        self.toggle_drive_selection(file_row, &id);
                                        self.last_action = format!("select-drive-row:{row}");
                                    }
                                    (false, Some(mods)) if mods.shift => {
                                        self.range_drive_selection(file_row);
                                        self.last_action = format!("select-drive-row:{row}");
                                    }
                                    (false, _) => {
                                        self.apply_plain_drive_selection(file_row, &id);
                                        self.last_action = format!("select-drive-row:{row}");
                                    }
                                }
                            }
                            return;
                        }
                        // Drive slice 1: the file page's rows answer the
                        // viewer entry's tap — the PDF lane's producer call
                        // (request_pdf publishes pdfRequest and never touches
                        // lastAction; the entry keeps the drive area's own
                        // observable). The field rows and the slots beyond
                        // the painted rows are dead.
                        if self.drive_screen && self.drive_file.is_some() {
                            let rows = self.drive_file_page_rows();
                            if let Some(text) = rows.get(row as usize) {
                                if text == DRIVE_VIEWER_ENTRY_LABEL {
                                    let file_id = self
                                        .drive_file
                                        .as_ref()
                                        .map(|file| file.id.clone())
                                        .unwrap_or_default();
                                    self.last_action = format!("drive-viewer-entry:{file_id}");
                                    let _ = self.request_pdf_core(&file_id);
                                }
                            }
                            return;
                        }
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
                                self.set_selection(
                                    "project-session-row".to_string(),
                                    Value::from(row),
                                );
                                self.selected_project_session = Some(id);
                                // The shell returns to the chat surface (the
                                // session view) — React leaves the project
                                // page for the project's session page.
                                self.projects_screen = false;
                                self.project_detail = None;
                                self.last_action = format!("select-project-session:{row}");
                                return;
                            }
                        }
                        if self.projects_screen {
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
                                return;
                            } else if let Some(project) = visible.get(row as usize) {
                                let id = project.id.clone();
                                self.set_selection("project-row".to_string(), Value::from(row));
                                self.selected_project = Some(id);
                                self.last_action = format!("select-project-row:{row}");
                                return;
                            }
                        }
                        // The chat surface's rows: main's footer zones + the painted-geometry selection.
                        let _ = pitch;
                        if let Some(action) = self.pins_footer_action_at(x, y) {
                            match action {
                                0 => {
                                    self.pins_shown += PINS_PAGE_SIZE;
                                    self.last_action = "pins-show-more".to_string();
                                }
                                _ => {
                                    self.pins_shown = PINS_PAGE_SIZE;
                                    self.last_action = "pins-show-less".to_string();
                                }
                            }
                        } else {
                            match self.row_index_at(x, y) {
                                Some(row) => {
                                    self.set_selection(
                                        "past-row".to_string(),
                                        Value::from(row as i64),
                                    );
                                    self.row = Some(row as i64);
                                    self.last_action = format!("select-row:{row}");
                                }
                                None => {
                                    // A region hit that names no painted row (the
                                    // section header, the past label, below the
                                    // painted rows) selects nothing — the prior
                                    // selection stands.
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    // ── Workflows parity: the browse surface's view state ────────────────

    /// The tab strip's chip rects (frame coordinates), in paint order —
    /// published in ui_state (the menus' publish-the-rects contract) and
    /// the tap hit-test's source. Empty unless the workflows page is
    /// open on the desktop compile (the mobile compile stays
    /// state-only).
    fn workflows_tabs(&mut self) -> Vec<WorkflowsTabRect> {
        // React's archived mode hides the visibility tabs.
        if !(self.workflows_screen && self.spec.name == "desktop" && !self.workflows_show_archived)
        {
            return Vec::new();
        }
        let mut rects = Vec::with_capacity(WorkflowsVisibility::chips().len());
        // React's strip rides beside the search bar, its track starting
        // where the bar ends.
        let mut x = WORKFLOWS_SEARCH_RECT.0 + WORKFLOWS_SEARCH_RECT.2 + 16.0;
        for (label, visibility) in WorkflowsVisibility::chips().iter().copied() {
            let width = (self.measure_width(label) * 13.0 / 14.0).max(28.0) + 24.0;
            rects.push((label, visibility, x, 114.0, width, 32.0));
            x += width;
        }
        rects
    }

    /// The tab chip under a point, when the strip is live.
    fn workflows_tab_at(&mut self, x: f64, y: f64) -> Option<&'static str> {
        if !(self.workflows_screen && self.spec.name == "desktop") {
            return None;
        }
        for (label, _visibility, cx, cy, cw, ch) in self.workflows_tabs() {
            if x >= cx && x <= cx + cw && y >= cy && y <= cy + ch {
                return Some(label);
            }
        }
        None
    }

    /// Whether the point lands in the page's search bar (the query
    /// field's tap target).
    fn workflows_search_at(&self, x: f64, y: f64) -> bool {
        if !(self.workflows_screen && self.spec.name == "desktop") {
            return false;
        }
        let (bx, by, bw, bh) = WORKFLOWS_SEARCH_RECT;
        x >= bx && x <= bx + bw && y >= by && y <= by + bh
    }

    /// The search bar's filter-trigger rect — React's InputGroupButton
    /// at the input's right edge.
    fn workflows_trigger_rect() -> (f64, f64, f64, f64) {
        let (bx, by, bw, bh) = WORKFLOWS_SEARCH_RECT;
        (bx + bw - 36.0, by, 36.0, bh)
    }

    /// Whether the point lands in the filter trigger.
    fn workflows_trigger_at(&self, x: f64, y: f64) -> bool {
        if !(self.workflows_screen && self.spec.name == "desktop") {
            return false;
        }
        let (tx, ty, tw, th) = Self::workflows_trigger_rect();
        x >= tx && x <= tx + tw && y >= ty && y <= ty + th
    }

    /// The visible table row under a point, when the page is open.
    fn workflows_row_at(&self, x: f64, y: f64) -> Option<usize> {
        if !(self.workflows_screen && self.spec.name == "desktop") {
            return None;
        }
        if !(276.0..=1896.0).contains(&x) {
            return None;
        }
        let index = ((y - 264.0) / WORKFLOWS_ROW_PITCH).floor();
        if index < 0.0 {
            return None;
        }
        let index = index as usize;
        let visible_count = self
            .workflows_active_rows()
            .len()
            .min(WORKFLOWS_TABLE_CAPACITY);
        if index >= visible_count {
            return None;
        }
        Some(index)
    }

    /// A visible row's primary Run pill rect (frame coordinates).
    fn workflows_run_rect(row_y: f64) -> (f64, f64, f64, f64) {
        (1806.0, row_y + 8.0, 56.0, 28.0)
    }

    /// The row's Run pill, when the point lands in it.
    fn workflows_run_at(&self, x: f64, y: f64) -> Option<usize> {
        let index = self.workflows_row_at(x, y)?;
        let row_y = 264.0 + index as f64 * WORKFLOWS_ROW_PITCH;
        let (rx, ry, rw, rh) = Self::workflows_run_rect(row_y);
        if x >= rx && x <= rx + rw && y >= ry && y <= ry + rh {
            Some(index)
        } else {
            None
        }
    }

    /// The row menu's options with their enabled state, in React's
    /// order: Edit (managers only), Clone (disabled until a version is
    /// released — discoverable, never hidden), Delete (the owner's).
    /// The archived view's Unarchive lands with the archived slice.
    fn workflows_menu_options(&self, workflow: &WorkflowRow) -> Vec<(&'static str, bool)> {
        let mut options = Vec::new();
        if self.workflows_show_archived {
            // React's archived menu: Unarchive beside Edit, both
            // manager-gated; the run-only rows carry nothing.
            if workflow.is_admin {
                options.push(("Unarchive", true));
                options.push(("Edit", true));
            }
            return options;
        }
        if workflow.is_admin {
            options.push(("Edit", true));
        }
        options.push(("Clone", workflow.has_released_version));
        if workflow.is_owner {
            options.push(("Delete", true));
        }
        options
    }

    /// The workflows row menu's card rect, anchored at the press point
    /// and clamped inside the frame (the sessions row menu's own rule).
    fn workflows_menu_box(&self) -> (f64, f64, f64, f64) {
        let rows = self
            .workflows_row_menu
            .as_ref()
            .map(|menu| {
                self.workflows
                    .iter()
                    .find(|row| row.id == menu.workflow_id)
                    .map(|row| self.workflows_menu_options(row).len())
                    .unwrap_or(0)
            })
            .unwrap_or(0);
        let width = 140.0;
        let height = rows.max(1) as f64 * MENU_ROW_HEIGHT + 12.0;
        let Some(menu) = &self.workflows_row_menu else {
            return (0.0, 0.0, width, height);
        };
        let max_x = (self.spec.width - width - 8.0).max(8.0);
        let x = menu.anchor.0.clamp(8.0, max_x);
        let y = menu
            .anchor
            .1
            .clamp(8.0, (self.spec.height - height - 8.0).max(8.0));
        (x, y, width, height)
    }

    /// The workflows row menu's option rects (frame coordinates), each
    /// with its enabled state.
    fn workflows_menu_option_rects(&self) -> Vec<(String, bool, f64, f64, f64, f64)> {
        let Some(menu) = &self.workflows_row_menu else {
            return Vec::new();
        };
        let Some(workflow) = self
            .workflows_active_rows()
            .into_iter()
            .find(|row| row.id == menu.workflow_id)
        else {
            return Vec::new();
        };
        let (bx, by, bw, _) = self.workflows_menu_box();
        self.workflows_menu_options(&workflow)
            .into_iter()
            .enumerate()
            .map(|(i, (label, enabled))| {
                (
                    label.to_string(),
                    enabled,
                    bx,
                    by + 6.0 + i as f64 * MENU_ROW_HEIGHT,
                    bw,
                    MENU_ROW_HEIGHT,
                )
            })
            .collect()
    }

    /// The workflows menu option under a point, with its enabled state.
    fn workflows_menu_option_at(&mut self, x: f64, y: f64) -> Option<(String, bool)> {
        self.workflows_menu_option_rects()
            .into_iter()
            .find(|(_, _, ox, oy, ow, oh)| x >= *ox && x <= ox + ow && y >= *oy && y <= oy + oh)
            .map(|(label, enabled, _, _, _, _)| (label, enabled))
    }

    /// Execute one workflows menu option: Edit and Clone name their
    /// intents (the settings and copy-to-edit destinations land with
    /// their slices); Delete opens the confirmation dialog — React's
    /// ConfirmationDialog stands between the menu and the commit. A
    /// disabled option executes nothing (the menu stays).
    fn execute_workflows_menu_option(&mut self, label: &str, enabled: bool) {
        let Some(menu) = self.workflows_row_menu.take() else {
            return;
        };
        let id = menu.workflow_id.clone();
        if !enabled {
            self.workflows_row_menu = Some(menu);
            return;
        }
        match label {
            "Edit" => {
                self.last_action = format!("workflow-edit-intent:{id}");
            }
            "Clone" => {
                self.last_action = format!("workflow-clone-intent:{id}");
            }
            "Delete" => {
                self.workflows_row_menu = None;
                self.workflows_delete_confirm = Some(id);
                self.last_action = "workflow-delete-confirm".to_string();
                return;
            }
            "Unarchive" => {
                // React's unarchive executes straight through (no
                // dialog); the one-shot rides and the row stays until
                // the refetch.
                self.workflows_row_menu = None;
                self.workflow_unarchive_committed = Some(id);
                self.last_action = "workflow-unarchive-commit".to_string();
                return;
            }
            _ => {}
        }
        self.workflows_row_menu = Some(menu);
    }

    /// The delete confirmation card's button: Cancel closes with no
    /// commit; Delete closes the card and publishes the one-shot
    /// observable (the row stays until the authoritative refetch
    /// repaints — a failed delete must not vanish it).
    fn execute_workflows_confirm_button(&mut self, label: &str) {
        let Some(id) = self.workflows_delete_confirm.take() else {
            return;
        };
        match label {
            "Delete" => {
                self.workflow_delete_committed = Some(id);
                self.last_action = "workflow-delete-commit".to_string();
            }
            _ => {
                self.last_action = "workflow-delete-cancel".to_string();
            }
        }
    }

    /// The delete confirmation card's rect, centered in the main column
    /// (React's dialog is modal-centered).
    fn workflows_confirm_box(&self) -> (f64, f64, f64, f64) {
        let (width, height) = (440.0, 156.0);
        let x = 256.0 + (self.spec.width - 256.0 - width) / 2.0;
        let y = (self.spec.height - height) / 2.0;
        (x, y, width, height)
    }

    /// The confirm card's button rects (frame coordinates):
    /// ("Cancel", outline) then ("Delete", destructive), bottom-right.
    fn workflows_confirm_buttons(&self) -> Vec<(String, f64, f64, f64, f64)> {
        let (bx, by, bw, bh) = self.workflows_confirm_box();
        vec![
            (
                "Cancel".to_string(),
                bx + bw - 176.0,
                by + bh - 44.0,
                80.0,
                32.0,
            ),
            (
                "Delete".to_string(),
                bx + bw - 88.0,
                by + bh - 44.0,
                80.0,
                32.0,
            ),
        ]
    }

    /// The confirm card's button under a point.
    fn workflows_confirm_button_at(&self, x: f64, y: f64) -> Option<String> {
        self.workflows_confirm_buttons()
            .into_iter()
            .find(|(_, bx, by, bw, bh)| x >= *bx && x <= bx + bw && y >= *by && y <= by + bh)
            .map(|(label, _, _, _, _)| label)
    }

    /// Select one tab chip: the visibility follows (All is the None
    /// state), the selection publishes the tab's value (the lowercase
    /// vocabulary), and the action names it.
    fn select_workflows_tab(&mut self, label: &'static str) {
        self.workflows_visibility = WorkflowsVisibility::chips()
            .iter()
            .find(|(chip, _)| *chip == label)
            .and_then(|(_, visibility)| *visibility);
        self.set_selection(
            "workflows-tab".to_string(),
            Value::from(match self.workflows_visibility {
                Some(visibility) => visibility.as_str(),
                None => "all",
            }),
        );
        self.last_action = format!("workflows-tab:{}", label.to_lowercase());
    }

    /// Whether a workflow row shows under the current view state —
    /// React's matchesSearch + workflowMatchesFilters on the top-level
    /// page (the query is a case-insensitive name substring; the Nomic
    /// templates are the gallery's content, so the All and Private
    /// views exclude them; a private row is one with no default
    /// project that is not placed anywhere — organization-wide counts
    /// as placed).
    fn workflow_matches(&self, row: &WorkflowRow) -> bool {
        self.workflow_matches_gated(row, true)
    }

    /// The shared gate behind both lists' filters: the query (a
    /// case-insensitive name substring), the visibility tab (the
    /// archived list forces it null — React's archived browse ignores
    /// it), and the access/category filters (React's
    /// matchesGatedFilters: managed = admin rows, shared = run-only,
    /// selections OR within the group; the category matches the row's
    /// own workflowClass).
    fn workflow_matches_gated(&self, row: &WorkflowRow, apply_visibility: bool) -> bool {
        let query = self.workflows_search.as_deref().unwrap_or("").trim();
        if !query.is_empty() && !row.name.to_lowercase().contains(&query.to_lowercase()) {
            return false;
        }
        if apply_visibility {
            match self.workflows_visibility {
                None => {
                    if row.is_nomic {
                        return false;
                    }
                }
                Some(WorkflowsVisibility::Private) => {
                    if row.is_nomic
                        || row.is_organization_wide
                        || row.project_id.is_some()
                        || row.is_placed()
                    {
                        return false;
                    }
                }
            }
        }
        // React's matchesGatedFilters: the Access filter (managed =
        // admin rows, shared = run-only) and the Category filter (the
        // row's own workflowClass) gate on top of the visibility tab.
        if self.workflows_access_managed || self.workflows_access_shared {
            let matches = (self.workflows_access_managed && row.is_admin)
                || (self.workflows_access_shared && !row.is_admin);
            if !matches {
                return false;
            }
        }
        if !self.workflows_category.is_empty() {
            let Some(class) = &row.workflow_class else {
                return false;
            };
            if !self.workflows_category.contains(class) {
                return false;
            }
        }
        true
    }

    /// The rows the current view shows, in scan order.
    fn workflows_visible(&self) -> Vec<WorkflowRow> {
        self.workflows
            .iter()
            .filter(|row| self.workflow_matches(row))
            .cloned()
            .collect()
    }

    /// The lazy archived read's in-flight state (React's spinner): the
    /// mode is on and the list has never loaded.
    fn workflows_archived_loading(&self) -> bool {
        self.workflows_show_archived && !self.workflows_archived_loaded
    }

    /// The archived list under the current query and the shared access
    /// and category filters (the visibility tab never applies here).
    fn workflows_archived_visible(&self) -> Vec<WorkflowRow> {
        self.archived
            .iter()
            .filter(|row| self.workflow_matches_gated(row, false))
            .cloned()
            .collect()
    }

    /// The rows the page's table paints right now: the archived list
    /// while the archived mode is on, the active list otherwise.
    fn workflows_active_rows(&self) -> Vec<WorkflowRow> {
        if self.workflows_show_archived {
            self.workflows_archived_visible()
        } else {
            self.workflows_visible()
        }
    }

    /// The distinct, sorted workflow classes the scanned rows carry —
    /// React's useWorkflowCategories (the Category group's options).
    fn workflows_categories(&self) -> Vec<String> {
        let mut seen: Vec<String> = Vec::new();
        for row in &self.workflows {
            if let Some(class) = &row.workflow_class {
                if !class.is_empty() && !seen.contains(class) {
                    seen.push(class.clone());
                }
            }
        }
        seen.sort();
        seen
    }

    /// The active filter selections' count (React's badge: one per
    /// selected value across the groups).
    fn workflows_filter_count(&self) -> u32 {
        u32::from(self.workflows_access_managed)
            + u32::from(self.workflows_access_shared)
            + self.workflows_category.len() as u32
            + u32::from(self.workflows_show_archived)
    }

    /// The filter menu's group rows (id, label, count, rect) — React's
    /// DropdownMenuSub triggers; the Category group offers only when
    /// the rows carry classes.
    fn workflows_filter_group_rects(&self) -> Vec<(&'static str, String, u32, f64, f64, f64, f64)> {
        if !(self.workflows_filters_open && self.workflows_screen && self.spec.name == "desktop") {
            return Vec::new();
        }
        let (tx, ty, tw, th) = Self::workflows_trigger_rect();
        let (card_x, card_y, card_w) = (tx + tw - 224.0, ty + th + 4.0, 224.0);
        let mut groups: Vec<(&'static str, String, u32)> = vec![(
            "access",
            "Access".to_string(),
            u32::from(self.workflows_access_managed) + u32::from(self.workflows_access_shared),
        )];
        let categories = self.workflows_categories();
        if !categories.is_empty() {
            groups.push(("category", "Category".to_string(), categories.len() as u32));
        }
        groups.push((
            "status",
            "Status".to_string(),
            u32::from(self.workflows_show_archived),
        ));
        groups
            .into_iter()
            .enumerate()
            .map(|(i, (id, label, count))| {
                (
                    id,
                    label,
                    count,
                    card_x,
                    card_y + 6.0 + i as f64 * MENU_ROW_HEIGHT,
                    card_w,
                    MENU_ROW_HEIGHT,
                )
            })
            .collect()
    }

    /// The open group's option rows (value, label, checked, rect) —
    /// React's checkbox items; the menu stays open on selection.
    fn workflows_filter_option_rects(&self) -> Vec<(String, String, bool, f64, f64, f64, f64)> {
        let Some(group) = self.workflows_filters_group else {
            return Vec::new();
        };
        if !(self.workflows_filters_open && self.workflows_screen && self.spec.name == "desktop") {
            return Vec::new();
        }
        let groups = self.workflows_filter_group_rects();
        let Some((_, _, _, gx, gy, _, _gh)) =
            groups.iter().find(|(id, _, _, _, _, _, _)| *id == group)
        else {
            return Vec::new();
        };
        let options: Vec<(String, String, bool)> = match group {
            "access" => vec![
                (
                    "shared".to_string(),
                    "Shared with me".to_string(),
                    self.workflows_access_shared,
                ),
                (
                    "managed".to_string(),
                    "Managed by me".to_string(),
                    self.workflows_access_managed,
                ),
            ],
            "category" => self
                .workflows_categories()
                .into_iter()
                .map(|class| {
                    let checked = self.workflows_category.contains(&class);
                    (class.clone(), class, checked)
                })
                .collect(),
            _ => vec![(
                "archived".to_string(),
                "Archived".to_string(),
                self.workflows_show_archived,
            )],
        };
        let (sx, sy, sw) = (gx + 232.0, *gy, 200.0);
        options
            .into_iter()
            .enumerate()
            .map(|(i, (value, label, checked))| {
                (
                    value,
                    label,
                    checked,
                    sx,
                    sy + 6.0 + i as f64 * MENU_ROW_HEIGHT,
                    sw,
                    MENU_ROW_HEIGHT,
                )
            })
            .collect()
    }

    /// The Clear filters row's rect, offered only while filters are
    /// active (React's separator + row at the menu's bottom).
    fn workflows_filter_clear_rect(&self) -> Option<(f64, f64, f64, f64)> {
        if !(self.workflows_filters_open && self.workflows_screen && self.spec.name == "desktop") {
            return None;
        }
        if self.workflows_filter_count() == 0 {
            return None;
        }
        let groups = self.workflows_filter_group_rects();
        let last = groups.last()?;
        Some((last.3, last.4 + last.6 + 6.0, last.5, MENU_ROW_HEIGHT))
    }

    /// The filter group row under a point, when the menu is open.
    fn workflows_filter_group_at(&self, x: f64, y: f64) -> Option<(&'static str, &'static str)> {
        self.workflows_filter_group_rects()
            .into_iter()
            .find(|(_, _, _, gx, gy, gw, gh)| x >= *gx && x <= gx + gw && y >= *gy && y <= gy + gh)
            .map(|(id, _, _, _, _, _, _)| (id, id))
    }

    /// The filter option row under a point, when a submenu is open.
    fn workflows_filter_option_at(&self, x: f64, y: f64) -> Option<(String, &'static str)> {
        let group = self.workflows_filters_group?;
        self.workflows_filter_option_rects()
            .into_iter()
            .find(|(_, _, _, ox, oy, ow, oh)| x >= *ox && x <= ox + ow && y >= *oy && y <= oy + oh)
            .map(|(value, _, _, _, _, _, _)| (value, group))
    }

    /// The Clear filters row under a point.
    fn workflows_filter_clear_at(&self, x: f64, y: f64) -> bool {
        self.workflows_filter_clear_rect()
            .is_some_and(|(cx, cy, cw, ch)| x >= cx && x <= cx + cw && y >= cy && y <= cy + ch)
    }

    /// Toggle one filter option (React's nextSelection: a single group
    /// collapses to at most one selected value — clicking the selected
    /// value clears it; a multi toggles freely). The menu stays open.
    fn select_workflows_filter_option(&mut self, group: &'static str, value: &str) {
        match group {
            "access" => match value {
                "shared" => self.workflows_access_shared = !self.workflows_access_shared,
                "managed" => self.workflows_access_managed = !self.workflows_access_managed,
                _ => {}
            },
            "category" => {
                if let Some(class) = self.workflows_category.iter().position(|c| c == value) {
                    self.workflows_category.remove(class);
                } else {
                    self.workflows_category.push(value.to_string());
                }
            }
            "status" if value == "archived" => {
                self.workflows_show_archived = !self.workflows_show_archived;
            }
            _ => {}
        }
        self.last_action = format!("workflows-filter:{group}:{value}");
    }

    /// Clear every filter (React's clearFilters): the tab, the access,
    /// the category, the archived flag — and the menu closes with it.
    fn clear_workflows_filters(&mut self) {
        self.workflows_visibility = None;
        self.workflows_access_managed = false;
        self.workflows_access_shared = false;
        self.workflows_category.clear();
        self.workflows_show_archived = false;
        self.workflows_filters_open = false;
        self.workflows_filters_group = None;
        self.last_action = "workflows-filters-clear".to_string();
    }

    /// The empty view's copy, in React's own order (the query first,
    /// then the filter mismatch, then the fresh page).
    fn workflows_empty_message(&self) -> String {
        let query = self.workflows_search.as_deref().unwrap_or("").trim();
        if !query.is_empty() {
            return format!("No workflows match \"{query}\". Try a different search term.");
        }
        // React's hasNarrowingFilters: the access and the category
        // filters narrow; the visibility tab does when it is on; the
        // archived status alone switches the list source.
        let has_narrowing = self.workflows_visibility.is_some()
            || self.workflows_access_managed
            || self.workflows_access_shared
            || !self.workflows_category.is_empty();
        if has_narrowing {
            return "No workflows match the selected filters.".to_string();
        }
        if self.workflows_show_archived {
            return "No archived workflows.".to_string();
        }
        "You don't have any workflows yet.".to_string()
    }

    /// Leave the workflows screen the way React unmounts the page: the
    /// view state dies with it (the All tab, no query, no search field
    /// open). A no-op when the screen is not open.
    fn leave_workflows_screen(&mut self) {
        if !self.workflows_screen {
            return;
        }
        self.workflows_screen = false;
        self.workflows_visibility = None;
        self.workflows_search_open = false;
        self.workflows_search = None;
        self.workflows_filters_open = false;
        self.workflows_filters_group = None;
        self.workflows_access_managed = false;
        self.workflows_access_shared = false;
        self.workflows_category.clear();
        self.workflows_show_archived = false;
        self.workflows_row_menu = None;
        self.workflows_delete_confirm = None;
        self.workflow_delete_committed = None;
        self.workflow_unarchive_committed = None;
    }

    /// Open the workflows screen the way React mounts the page: a fresh
    /// view state (the All tab), the composer unfocused (the page has
    /// no composer). A no-op when the screen is already open.
    fn enter_workflows_screen(&mut self) {
        if self.workflows_screen {
            return;
        }
        // Destinations-exclusive: entering leaves the settings area (the
        // React navigation rule in both directions).
        self.leave_settings_screen();
        self.workflows_screen = true;
        self.workflows_visibility = None;
        self.workflows_filters_open = false;
        self.workflows_filters_group = None;
        self.workflows_access_managed = false;
        self.workflows_access_shared = false;
        self.workflows_category.clear();
        self.workflows_show_archived = false;
        self.focus = false;
        self.caret_on = false;
    }

    /// The portable core behind `apply_workflows_page_data` (String
    /// errors). A fresh scan is the new truth: a selection whose
    /// workflow vanished clears (the same rule the sessions and tags
    /// lists apply).
    fn apply_workflows_page_data_core(
        &mut self,
        workflows_json: &str,
        now_ms: f64,
    ) -> Result<u32, String> {
        let parsed = parse_workflows_page_data(workflows_json)?;
        let count = parsed.len() as u32;
        self.workflows = parsed
            .into_iter()
            .map(|workflow| WorkflowRow {
                last_activity: workflow
                    .last_activity_at
                    .as_deref()
                    .map(|at| relative_time_from_ms(at, now_ms))
                    .filter(|stamp| !stamp.is_empty()),
                id: workflow.id,
                name: workflow.name,
                description: workflow.description,
                inputs: workflow.inputs,
                outputs: workflow.outputs,
                workflow_class: workflow.workflow_class,
                is_archived: workflow.is_archived,
                is_admin: workflow.is_admin,
                is_owner: workflow.is_owner,
                has_released_version: workflow.has_released_version,
                is_nomic: workflow.is_nomic,
                is_organization_wide: workflow.is_organization_wide,
                placements: workflow.placements,
                hidden_placement_count: workflow.hidden_placement_count,
                last_activity_at: workflow.last_activity_at,
                project_id: workflow.project_id,
            })
            .collect();
        if let Some(id) = &self.selected_workflow {
            if !self.workflows.iter().any(|row| &row.id == id) {
                self.selected_workflow = None;
            }
        }
        // A fresh list is the new truth: the last delete commit is
        // consumed (the same rule the sessions' rename rides), and an
        // open menu for a workflow that vanished closes.
        self.workflow_delete_committed = None;
        if let Some(menu) = &self.workflows_row_menu {
            if !self.workflows.iter().any(|row| row.id == menu.workflow_id) {
                self.workflows_row_menu = None;
            }
        }
        if let Some(id) = &self.workflows_delete_confirm {
            if !self.workflows.iter().any(|row| row.id == *id) {
                self.workflows_delete_confirm = None;
            }
        }
        Ok(count)
    }

    /// The portable core behind `apply_archived_workflows_page_data`
    /// (String errors) — the same parse the page scan rides; a fresh
    /// archived list is the truth: the unarchive one-shot consumes and
    /// an open menu for a workflow that left the archive closes.
    fn apply_archived_workflows_page_data_core(
        &mut self,
        workflows_json: &str,
        now_ms: f64,
    ) -> Result<u32, String> {
        let parsed = parse_workflows_page_data(workflows_json)?;
        let count = parsed.len() as u32;
        self.archived = parsed
            .into_iter()
            .map(|workflow| WorkflowRow {
                last_activity: workflow
                    .last_activity_at
                    .as_deref()
                    .map(|at| relative_time_from_ms(at, now_ms))
                    .filter(|stamp| !stamp.is_empty()),
                id: workflow.id,
                name: workflow.name,
                description: workflow.description,
                inputs: workflow.inputs,
                outputs: workflow.outputs,
                workflow_class: workflow.workflow_class,
                is_archived: workflow.is_archived,
                is_admin: workflow.is_admin,
                is_owner: workflow.is_owner,
                has_released_version: workflow.has_released_version,
                is_nomic: workflow.is_nomic,
                is_organization_wide: workflow.is_organization_wide,
                placements: workflow.placements,
                hidden_placement_count: workflow.hidden_placement_count,
                last_activity_at: workflow.last_activity_at,
                project_id: workflow.project_id,
            })
            .collect();
        self.workflows_archived_loaded = true;
        self.workflow_unarchive_committed = None;
        if let Some(menu) = &self.workflows_row_menu {
            if !self.archived.iter().any(|row| row.id == menu.workflow_id) {
                self.workflows_row_menu = None;
            }
        }
        Ok(count)
    }
}
// ── internal: overlays and geometry ─────────────────────────────────────────

impl AppInteractions {
    /// The row's index action (React's indexActionFor): a folder always
    /// indexes ('index'); an ingestable document reads 'relaunch' when a
    /// badge operation FAILED, 'index' when not indexed yet, and nothing
    /// when already indexed; a non-ingestable type offers nothing.
    fn drive_index_action(&self, row: &DriveRow) -> Option<&'static str> {
        if row.kind == DriveKind::Directory {
            return Some("index");
        }
        let category = row.mime_type.as_deref().and_then(mime_category);
        if !matches!(
            category,
            Some(MimeCategory::PagedDocument | MimeCategory::DocxLike | MimeCategory::Spreadsheet)
        ) {
            return None;
        }
        if row.indexing_failed {
            return Some("relaunch");
        }
        if row.status == Some(DriveStatus::Indexed) {
            return None;
        }
        Some("index")
    }

    /// The drive row index under a point, when the drive screen owns the
    /// region and a row is there.
    fn drive_row_index_at(&self, x: f64, y: f64) -> Option<usize> {
        if !self.drive_screen || self.drive_file.is_some() {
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
        if index < self.drive_rows.len() {
            Some(index)
        } else {
            None
        }
    }

    /// The drive row menu's options for one row, in React's
    /// FileListRowActionMenu order, gated by the same rules: content
    /// gates for Open/Start session/Index, the storage+admin gates for
    /// the manage group's Delete, and the download capability for
    /// Download. The delete confirmation swaps the list.
    fn drive_menu_options(&self, file_id: &str, confirming_delete: bool) -> Vec<String> {
        if confirming_delete {
            return vec!["Cancel".to_string(), "Delete".to_string()];
        }
        let Some(row) = self.drive_rows.iter().find(|row| row.id == file_id) else {
            return Vec::new();
        };
        let context_ready = mime_is_context_ready(row.mime_type.as_deref().and_then(mime_category));
        let mut options = Vec::new();
        if row.kind == DriveKind::Directory || context_ready {
            options.push("Open".to_string());
        }
        if let Some(url) = &row.source_url {
            let service = row
                .source_service
                .clone()
                .unwrap_or_else(|| "source".into());
            let _ = url;
            options.push(format!("Open in {service}"));
        }
        if matches!(
            row.download,
            Some(DownloadKind::Allowed) | Some(DownloadKind::Connect)
        ) {
            options.push("Download".to_string());
        }
        if self.drive_row_manage(row) {
            options.push("Rename".to_string());
            options.push("Move".to_string());
            options.push("Permissions".to_string());
        }
        if row.kind == DriveKind::Directory || context_ready {
            options.push("Start session".to_string());
        }
        match self.drive_index_action(row) {
            Some("index") => options.push(
                if row.kind == DriveKind::Directory {
                    "Index Folder"
                } else {
                    "Index Document"
                }
                .to_string(),
            ),
            Some("relaunch") => options.push("Relaunch Indexing".to_string()),
            _ => {}
        }
        if self.drive_row_manage(row) {
            options.push("Delete".to_string());
        }
        options
    }

    /// The drive row menu's card rect, the sessions menu's own idiom,
    /// anchored at the press point and clamped inside the frame (and the
    /// sidebar's width band on desktop).
    fn drive_menu_box(&self) -> (f64, f64, f64, f64) {
        let width = 140.0;
        let count = self
            .drive_row_menu
            .as_ref()
            .map(|menu| {
                self.drive_menu_options(&menu.file_id, menu.confirming_delete)
                    .len()
            })
            .unwrap_or(0)
            .max(1);
        let height = count as f64 * MENU_ROW_HEIGHT + 12.0;
        let Some(menu) = &self.drive_row_menu else {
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

    /// The drive row menu's option rects (frame coordinates).
    fn drive_menu_option_rects(&self) -> Vec<(String, f64, f64, f64, f64)> {
        let (bx, by, bw, _) = self.drive_menu_box();
        let labels = self
            .drive_row_menu
            .as_ref()
            .map(|menu| self.drive_menu_options(&menu.file_id, menu.confirming_delete))
            .unwrap_or_default();
        labels
            .into_iter()
            .enumerate()
            .map(|(i, label)| {
                (
                    label,
                    bx,
                    by + 6.0 + i as f64 * MENU_ROW_HEIGHT,
                    bw,
                    MENU_ROW_HEIGHT,
                )
            })
            .collect()
    }

    /// The move picker's root-switch menu box — the row menu's card
    /// idiom, anchored at the root row.
    fn move_root_menu_box(&self) -> (f64, f64, f64, f64) {
        let width = 140.0;
        // My Drive + the writable projects.
        let count = self.move_projects.len() + 1;
        let height = count as f64 * MENU_ROW_HEIGHT + 12.0;
        let Some((ax, ay)) = self.move_root_menu else {
            return (0.0, 0.0, width, height);
        };
        let sidebar = self.spec.sidebar_width;
        let max_x = if sidebar > 0.0 {
            (sidebar - width - 8.0).max(8.0)
        } else {
            (self.spec.width - width - 8.0).max(8.0)
        };
        let x = ax.clamp(8.0, max_x);
        let y = ay.clamp(8.0, (self.spec.height - height - 8.0).max(8.0));
        (x, y, width, height)
    }

    fn move_root_option_rects(&self) -> Vec<(String, f64, f64, f64, f64)> {
        let (bx, by, bw, _) = self.move_root_menu_box();
        let mut labels = vec!["My Drive".to_string()];
        labels.extend(self.move_projects.iter().map(|p| p.name.clone()));
        labels
            .into_iter()
            .enumerate()
            .map(|(i, label)| {
                (
                    label,
                    bx,
                    by + 6.0 + i as f64 * MENU_ROW_HEIGHT,
                    bw,
                    MENU_ROW_HEIGHT,
                )
            })
            .collect()
    }

    fn move_root_option_at(&self, x: f64, y: f64) -> Option<String> {
        self.move_root_option_rects()
            .into_iter()
            .find(|(_, ox, oy, ow, oh)| x >= *ox && x <= ox + ow && y >= *oy && y <= oy + oh)
            .map(|(label, _, _, _, _)| label)
    }

    /// The drive menu's options with rects, for ui_state (harness clicks).
    fn drive_menu_options_json(&self) -> Vec<Value> {
        self.drive_menu_option_rects()
            .into_iter()
            .map(|(label, x, y, w, h)| {
                json!({"label": label, "x": x, "y": y, "width": w, "height": h})
            })
            .collect()
    }

    fn drive_menu_option_at(&self, x: f64, y: f64) -> Option<String> {
        self.drive_menu_option_rects()
            .into_iter()
            .find(|(_, ox, oy, ow, oh)| x >= *ox && x <= ox + ow && y >= *oy && y <= oy + oh)
            .map(|(label, _, _, _, _)| label)
    }

    /// Execute one drive row menu option — every item acts (the no-inert
    /// rule): Open performs the row's own open, Download/Start session/
    /// Index/Relaunch and the confirmed Delete publish the bridge's
    /// observables, Rename waits for its capture (the item is not offered
    /// until then), and the delete step re-renders as Cancel | Delete.
    fn execute_drive_menu_option(&mut self, option: &str) {
        let Some(menu) = self.drive_row_menu.take() else {
            return;
        };
        let id = menu.file_id.clone();
        if menu.confirming_delete {
            match option {
                "Delete" => {
                    self.last_action = format!("drive-menu:{id}:Delete confirmed");
                }
                _ => {
                    self.last_action = "drive-menu-close".to_string();
                }
            }
            return;
        }
        match option {
            "Open" => {
                let index = self.drive_rows.iter().position(|row| row.id == id);
                if let Some(index) = index {
                    self.open_drive_row(index);
                } else {
                    self.last_action = "drive-menu-close".to_string();
                }
            }
            "Download" => {
                self.last_action = format!("drive-menu:{id}:Download");
            }
            "Move" => {
                // React's MoveFilesDialog: the picker opens carrying the
                // item, browsing from My Drive (the uploads root — the
                // dialog's own default root).
                self.open_move_picker(id);
            }
            "Permissions" => {
                // React's FolderShareDialog: the share panel opens
                // carrying the file, its read riding the bridge.
                let is_folder = self
                    .drive_rows
                    .iter()
                    .find(|row| row.id == id)
                    .is_some_and(|row| row.kind == DriveKind::Directory);
                self.open_share_panel(id, is_folder);
            }
            "Rename" => {
                // React's RenameFileDialog: the capture opens seeded with
                // the row's current name, the composer owning the
                // keystrokes from here.
                let draft = self
                    .drive_rows
                    .iter()
                    .find(|row| row.id == id)
                    .map(|row| row.name.clone())
                    .unwrap_or_default();
                self.drive_rename = Some(DriveRenameEdit {
                    file_id: id.clone(),
                    draft,
                });
                self.focus = true;
                self.caret_on = true;
                self.last_action = format!("drive-menu:{id}:Rename");
            }
            "Start session" => {
                self.last_action = format!("drive-menu:{id}:Start session");
                // React's startChatWithFile routes to
                // /assistant?fileIds=<id> — the chat surface, wherever
                // the viewer was. The drive area closes with the
                // navigation (the same rule a new session follows); the
                // bridge's create-and-bind lands the session in the chat.
                self.drive_screen = false;
                self.drive_nav = None;
                self.drive_file = None;
                self.drive_row_menu = None;
                self.drive_rename = None;
                self.drive_rename_committed = None;
            }
            "Delete" => {
                // React's ConfirmationDialog: the menu re-renders as the
                // confirmation step (Cancel | Delete) instead of firing.
                self.drive_row_menu = Some(DriveRowMenu {
                    file_id: id,
                    anchor: menu.anchor,
                    confirming_delete: true,
                });
                self.last_action = "drive-delete-confirm".to_string();
            }
            "Index Document" | "Index Folder" => {
                self.last_action = format!("drive-menu:{id}:Index");
            }
            "Relaunch Indexing" => {
                self.last_action = format!("drive-menu:{id}:Relaunch");
            }
            other if other.starts_with("Open in ") => {
                self.last_action = format!("drive-menu:{id}:{other}");
            }
            _ => {
                self.last_action = "drive-menu-close".to_string();
            }
        }
    }

    /// The share row menu's box — the row menu's card idiom, anchored at
    /// the tapped row.
    fn share_row_menu_box(&self) -> (f64, f64, f64, f64) {
        let width = 140.0;
        let count = self
            .share_panel
            .as_ref()
            .map(|panel| panel.row_menu_options().len())
            .unwrap_or(0)
            .max(1);
        let height = count as f64 * MENU_ROW_HEIGHT + 12.0;
        let Some((_, ax, ay)) = self.share_panel.as_ref().and_then(|p| p.row_menu.clone()) else {
            return (0.0, 0.0, width, height);
        };
        let sidebar = self.spec.sidebar_width;
        let max_x = if sidebar > 0.0 {
            (sidebar - width - 8.0).max(8.0)
        } else {
            (self.spec.width - width - 8.0).max(8.0)
        };
        let x = ax.clamp(8.0, max_x);
        let y = ay.clamp(8.0, (self.spec.height - height - 8.0).max(8.0));
        (x, y, width, height)
    }

    fn share_row_menu_option_rects(&self) -> Vec<(String, f64, f64, f64, f64)> {
        let (bx, by, bw, _) = self.share_row_menu_box();
        self.share_panel
            .as_ref()
            .map(|panel| panel.row_menu_options())
            .unwrap_or_default()
            .into_iter()
            .enumerate()
            .map(|(i, label)| {
                (
                    label,
                    bx,
                    by + 6.0 + i as f64 * MENU_ROW_HEIGHT,
                    bw,
                    MENU_ROW_HEIGHT,
                )
            })
            .collect()
    }

    fn share_row_option_at(&self, x: f64, y: f64) -> Option<String> {
        self.share_row_menu_option_rects()
            .into_iter()
            .find(|(_, ox, oy, ow, oh)| x >= *ox && x <= ox + ow && y >= *oy && y <= oy + oh)
            .map(|(label, _, _, _, _)| label)
    }

    /// Dispatch one painted share-panel row (the shared layout function
    /// keeps the paint and the taps aligned). Every affordance acts (the
    /// no-inert rule); rows the viewer can't manage record the blocked
    /// tap (React's disabled selects).
    fn dispatch_share_panel_row(&mut self, row: usize, text: &str) {
        let can_manage = self
            .share_panel
            .as_ref()
            .and_then(|panel| panel.info.as_ref())
            .is_some_and(|info| info.can_manage);
        match text {
            "Copy link" => {
                self.last_action = "drive-share-copy-link".to_string();
            }
            "Add people" => {
                if !can_manage {
                    self.last_action = "drive-share-blocked".to_string();
                    return;
                }
                let Some(panel) = self.share_panel.as_mut() else {
                    return;
                };
                if panel.invite.is_none() {
                    panel.invite = Some(String::new());
                    self.focus = true;
                    self.caret_on = true;
                }
                self.last_action = "drive-share-invite-intent".to_string();
            }
            "Invited only" | "Can view" | "Can edit" => {
                // The general-access row: its tap opens the scope menu
                // when the viewer can manage.
                if !can_manage {
                    self.last_action = "drive-share-blocked".to_string();
                    return;
                }
                let (x, y) = self.share_row_anchor(row);
                if let Some(panel) = self.share_panel.as_mut() {
                    panel.row_menu = Some(("org".to_string(), x, y));
                }
                self.last_action = "drive-share-org-open".to_string();
            }
            other if other.contains('@') => {
                // Drive slice 8: the typeahead row's tap fills the draft
                // with the email (React's combobox selection) and clears
                // the matches.
                let Some(panel) = self.share_panel.as_mut() else {
                    return;
                };
                if panel.invite.is_some() {
                    panel.invite = Some(other.to_string());
                    panel.suggestions.clear();
                    self.last_action = "drive-share-invite-pick".to_string();
                } else {
                    self.last_action = "drive-share-blocked".to_string();
                }
            }
            other => {
                // The collaborator rows (after the chrome) open their
                // access menus; the group rows record their tap (their
                // role change rides the group menu — the same idiom, the
                // group's own options).
                let Some(panel) = self.share_panel.as_ref() else {
                    return;
                };
                let Some(info) = &panel.info else {
                    return;
                };
                // The people start right after the invite row (slot 0).
                let person_index = row as i64 - 1;
                if person_index >= 0 && (person_index as usize) < info.collaborators.len() {
                    let person = &info.collaborators[person_index as usize];
                    let key = person.user_id.clone();
                    let (x, y) = self.share_row_anchor(row);
                    if let Some(panel) = self.share_panel.as_mut() {
                        panel.row_menu = Some((key, x, y));
                    }
                    self.last_action = "drive-share-person-open".to_string();
                } else {
                    self.last_action = "drive-share-blocked".to_string();
                }
                let _ = other;
            }
        }
    }

    /// The painted y of one share-panel row (the row menus' anchor).
    fn share_row_anchor(&self, row: usize) -> (f64, f64) {
        if let (Some(donors), true) = (self.session_donors.clone(), self.spec.name == "desktop") {
            return (18.0, donors.first_title_y + row as f64 * donors.pitch);
        }
        let control = self
            .spec
            .controls
            .iter()
            .find(|c| matches!(c.kind, Kind::Rows(_)));
        if let Some(control) = control {
            return (18.0, control.y + row as f64 * 29.0);
        }
        (18.0, 333.0)
    }

    /// Dispatch the share row menu (React's per-row select / the org
    /// scope's confirm step).
    fn execute_share_row_option(&mut self, option: &str) {
        let Some((target, _, _)) = self.share_panel.as_ref().and_then(|p| p.row_menu.clone())
        else {
            return;
        };
        if target == "org" {
            // The org scope's flow: a choice lands as the pending confirm
            // (React's ShareConfirmDialog semantics — the menu re-renders
            // as Cancel | Continue); Continue publishes the save.
            match option {
                "Cancel" => {
                    if let Some(panel) = self.share_panel.as_mut() {
                        panel.pending_org = None;
                        panel.row_menu = None;
                    }
                    self.last_action = "drive-share-org-cancel".to_string();
                }
                "Continue" => {
                    let scope = self
                        .share_panel
                        .as_ref()
                        .and_then(|panel| panel.pending_org)
                        .unwrap_or("none");
                    if let Some(panel) = self.share_panel.as_mut() {
                        panel.pending_org = None;
                        panel.row_menu = None;
                    }
                    self.last_action = format!("drive-share-org:{scope}");
                }
                chosen => {
                    let scope = match chosen {
                        "Invited only" => "none",
                        "Can view" => "READ",
                        "Can edit" => "WRITE",
                        _ => "none",
                    };
                    if let Some(panel) = self.share_panel.as_mut() {
                        panel.pending_org = Some(scope);
                    }
                    self.last_action = "drive-share-org-confirm".to_string();
                }
            }
            return;
        }
        // A collaborator row's menu: the access upsert or the remove.
        match option {
            "Remove" => {
                self.last_action = format!("drive-share-remove:{target}");
            }
            "Can view" => {
                self.last_action = format!("drive-share-role:{target}:view");
            }
            "Can edit" => {
                self.last_action = format!("drive-share-role:{target}:edit");
            }
            "Can admin" => {
                self.last_action = format!("drive-share-role:{target}:admin");
            }
            _ => {
                if let Some(panel) = self.share_panel.as_mut() {
                    panel.row_menu = None;
                }
                self.last_action = "drive-share-menu-close".to_string();
            }
        }
        if let Some(panel) = self.share_panel.as_mut() {
            panel.row_menu = None;
        }
    }

    /// Dispatch one painted move-picker row (the shared layout function
    /// keeps the paint and the taps aligned). Every affordance acts (the
    /// no-inert rule).
    fn dispatch_move_picker_row(&mut self, row: usize, text: &str, is_double: bool) {
        match text {
            "My Drive" => {
                // React's root trigger: the dropdown opens (the shell's
                // menu idiom) at the row's press point.
                let (x, y) = self.move_picker_anchor(row);
                self.move_root_menu = Some((x, y));
                self.last_action = "drive-move-root-open".to_string();
            }
            "+ Create folder" => {
                let Some(picker) = self.move_picker.as_mut() else {
                    return;
                };
                if picker.creating.is_none() {
                    picker.creating = Some(String::new());
                    self.focus = true;
                    self.caret_on = true;
                }
                self.last_action = "drive-move-create-intent".to_string();
            }
            "Move here" => {
                // React's destinationFolderId: the explicit selection,
                // else the folder currently viewed in the picker. React's
                // handleMove guard: nothing carried commits nothing (the
                // button is inert with fileIds empty).
                let Some(picker) = self.move_picker.as_ref() else {
                    return;
                };
                if picker.file_ids.is_empty() {
                    self.last_action = "drive-move-blocked".to_string();
                    return;
                }
                let destination = picker
                    .selected
                    .clone()
                    .or_else(|| picker.target.as_ref().map(|target| target.id.clone()))
                    .unwrap_or_default();
                let file_ids = picker.file_ids.join(",");
                self.move_picker = None;
                self.move_root_menu = None;
                self.move_create_committed = None;
                self.last_action = format!("drive-move-commit:{file_ids}:{destination}");
            }
            _ => {
                // The trail crumbs sit between the root row and the page
                // rows; a crumb navigates to its own entry, a folder row
                // navigates in, a file row is dead (React's folders-only
                // selection).
                let Some(picker) = self.move_picker.as_ref() else {
                    return;
                };
                let parents = picker.ancestors.len().saturating_sub(1);
                if row > 0 && row <= parents {
                    let crumb = &picker.ancestors[row - 1];
                    let path = crumb.path.clone();
                    let id = crumb.id.clone();
                    self.navigate_move_picker(path, Some(id));
                    self.last_action = format!("select-drive-crumb:{row}");
                    return;
                }
                let page_row = row - 1 - parents;
                if let Some(entry) = picker.rows.get(page_row) {
                    if entry.kind != DriveKind::Directory {
                        // React's move-dialog rows: documents render
                        // disabled — a tap is a recorded no-op.
                        self.last_action = "drive-move-blocked".to_string();
                        return;
                    }
                    if is_double {
                        // The double tap enters the folder (React's
                        // dblclick); the destination follows the view.
                        let path = entry.path.clone();
                        let id = entry.id.clone();
                        self.navigate_move_picker(path, Some(id));
                        self.last_action = format!("select-drive-row:{page_row}");
                    } else {
                        // The single tap selects the destination (React's
                        // selectedIds[0] — the Move commit's first choice).
                        let id = entry.id.clone();
                        if let Some(picker) = self.move_picker.as_mut() {
                            picker.selected = Some(id);
                        }
                        self.last_action = format!("select-drive-row:{page_row}");
                    }
                }
            }
        }
    }

    /// The painted y of one move-picker row (the root menu's anchor).
    fn move_picker_anchor(&self, row: usize) -> (f64, f64) {
        if let (Some(donors), true) = (self.session_donors.clone(), self.spec.name == "desktop") {
            return (18.0, donors.first_title_y + row as f64 * donors.pitch);
        }
        let control = self
            .spec
            .controls
            .iter()
            .find(|c| matches!(c.kind, Kind::Rows(_)));
        if let Some(control) = control {
            return (18.0, control.y + row as f64 * 29.0);
        }
        (18.0, 333.0)
    }

    /// Dispatch the move picker's root-switch menu (React's dropdown): My
    /// Drive re-points at the uploads root; a project at its root folder
    /// id — or, when the project has no folder yet, the ensure observable
    /// the bridge resolves before navigating.
    fn execute_move_root_option(&mut self, option: &str) {
        self.move_root_menu = None;
        if option == "My Drive" {
            self.navigate_move_picker(None, Some("upload".to_string()));
            self.last_action = "drive-move-root:upload".to_string();
            return;
        }
        let Some(project) = self
            .move_projects
            .iter()
            .find(|project| project.name == option)
            .cloned()
        else {
            self.last_action = "drive-move-root-close".to_string();
            return;
        };
        match project.root_folder_file_id {
            Some(folder_id) => {
                self.navigate_move_picker_scoped(None, Some(folder_id), Some(project.id.clone()));
                self.last_action = format!("drive-move-root:{}", project.id);
            }
            None => {
                // The project has no root folder yet: the bridge creates
                // it (ensureProjectRootFolder) and then points the picker
                // at the new folder.
                self.last_action = format!("drive-move-ensure:{}", project.id);
            }
        }
    }

    /// The manage group's live block for one drive row — React's
    /// getFileCapabilities rule: rename/move/delete/share are blocked when
    /// the file is owned by a connected integration (the crawler owns it;
    /// a row with no integration is synthetic and blocked the same way),
    /// when the row IS the viewer's personal uploads root, or when the
    /// viewer lacks ADMIN on it. Runs live so a late-adopted uploads id
    /// re-derives the same rows' blocks (the provider's per-render rule).
    fn drive_row_manage(&self, row: &DriveRow) -> bool {
        let integration_owned = match &row.source_service {
            Some(service) => service != "upload",
            None => true,
        };
        let uploads_root = self
            .personal_uploads_folder_id
            .as_deref()
            .is_some_and(|id| id == row.id);
        !(integration_owned || uploads_root) && row.can_admin
    }

    /// The bar menu's options with rects, for ui_state (harness clicks).
    fn drive_bar_options_json(&self) -> Value {
        if self.drive_bar_menu.is_none() {
            return Value::Null;
        }
        Value::from(
            self.drive_bar_option_rects()
                .into_iter()
                .map(|(label, x, y, w, h)| {
                    json!({"label": label, "x": x, "y": y, "width": w, "height": h})
                })
                .collect::<Vec<_>>(),
        )
    }

    /// The selection bar's actions — React's bar's primary actions (the
    /// count is the label): Clear, Start session, Move, and Delete (the
    /// delete carrying its own confirmation step). The bar opens as a
    /// menu from the label band's tap — React's bar is always inline, the
    /// shell's actions sit one tap deeper (the count stays the label;
    /// documented deviation).
    fn drive_bar_options(&self) -> Vec<&'static str> {
        if self.drive_selected.is_empty() {
            return Vec::new();
        }
        vec!["Clear", "Start session", "Move", "Delete"]
    }

    /// The breadcrumb trail's crumb rows — React's header trail
    /// (getFileExplorerHeaderPath): the drive root label first, then each
    /// PARENT folder (the page's ancestors minus the current folder,
    /// which is the title weave instead). Empty on the root page.
    fn drive_crumb_rows(&self) -> Vec<(&'static str, Option<&DriveBreadcrumb>)> {
        if self.drive_file.is_some() || self.drive_ancestors.is_empty() {
            return Vec::new();
        }
        let mut rows: Vec<(&'static str, Option<&DriveBreadcrumb>)> = vec![("Drive", None)];
        let parents = self.drive_ancestors.len() - 1;
        for crumb in self.drive_ancestors.iter().take(parents) {
            rows.push(("", Some(crumb)));
        }
        rows
    }

    /// The move picker's published state — the helper keeps the ui_state
    /// assembly small (serde_json's json! recursion budget is finite).
    fn drive_move_json(&self) -> Value {
        let Some(picker) = &self.move_picker else {
            return Value::Null;
        };
        let mut json = json!({
            "files": picker
                .file_ids
                .iter()
                .map(|id| Value::from(id.clone()))
                .collect::<Vec<_>>(),
            "selected": match &picker.selected {
                Some(id) => Value::from(id.clone()),
                None => Value::Null,
            },
            "rows": picker
                .rows
                .iter()
                .map(|row| {
                    json!({
                        "id": row.id,
                        "name": row.name,
                        "kind": match row.kind {
                            DriveKind::Directory => "directory",
                            DriveKind::File => "file",
                        },
                    })
                })
                .collect::<Vec<_>>(),
            "target": match &picker.target {
                Some(target) => json!({
                    "id": target.id,
                    "name": target.name,
                    "path": target.path,
                }),
                None => Value::Null,
            },
            "projects": self
                .move_projects
                .iter()
                .map(|project| {
                    let mut json = json!({
                        "id": project.id,
                        "name": project.name,
                    });
                    if let Some(folder) = &project.root_folder_file_id {
                        json["rootFolderFileId"] = Value::from(folder.clone());
                    }
                    json
                })
                .collect::<Vec<_>>(),
        });
        json["ancestors"] = Value::from(
            picker
                .ancestors
                .iter()
                .map(|crumb| {
                    json!({
                        "id": crumb.id,
                        "name": crumb.name,
                        "path": crumb.path,
                    })
                })
                .collect::<Vec<_>>(),
        );
        if let Some(nav) = &picker.nav {
            let mut nav_json = json!({ "seq": nav.seq });
            if let Some(path) = &nav.path {
                nav_json["path"] = Value::from(path.clone());
            }
            if let Some(id) = &nav.id {
                nav_json["id"] = Value::from(id.clone());
            }
            if let Some(project) = &nav.project_id {
                nav_json["projectId"] = Value::from(project.clone());
            }
            json["nav"] = nav_json;
        }
        if let Some(draft) = &picker.creating {
            json["creating"] = Value::from(draft.clone());
        }
        if let Some((session_id, seq)) = &picker.session_move {
            json["sessionMove"] = json!({
                "sessionId": session_id,
                "seq": seq,
            });
        }
        json
    }

    /// The shared file's display name, from the list's own rows.
    fn share_panel_subject_name(&self, panel: &SharePanel) -> Option<String> {
        self.drive_rows
            .iter()
            .find(|row| row.id == panel.file_id)
            .map(|row| row.name.clone())
    }

    /// A painted row's access stamp (the React select's value) for the
    /// collaborator rows.
    fn share_row_stamp(&self, text: &str) -> Option<String> {
        let info = self.share_panel.as_ref()?.info.as_ref()?;
        let person = info
            .collaborators
            .iter()
            .find(|person| person.name.as_deref() == Some(text) || person.email == text)?;
        Some(match person.permission {
            Some("WRITE") => "Can edit".to_string(),
            Some("ADMIN") => "Can admin".to_string(),
            _ => "Can view".to_string(),
        })
    }

    /// The stamp donor's own text (the right-edge anchor).
    fn stamp_donor_text_of(&self, donors: &SessionRowDonors) -> String {
        match &donors.stamp {
            SceneNode::Text { text, .. } => text.clone(),
            _ => String::new(),
        }
    }

    /// The share panel's published state — the helper keeps the ui_state
    /// assembly small.
    fn share_panel_json(&self) -> Value {
        let Some(panel) = &self.share_panel else {
            return Value::Null;
        };
        let mut json = json!({
            "fileId": panel.file_id,
            "copyLink": panel.copy_link,
            "readSeq": panel.read_seq,
        });
        if panel.is_folder {
            json["isFolder"] = Value::from(true);
        }
        if let Some(draft) = &panel.invite {
            json["invite"] = Value::from(draft.clone());
        }
        if let Some(cursor) = panel.invite_cursor {
            json["inviteCursor"] = Value::from(cursor);
        }
        json["suggestions"] = Value::from(
            panel
                .suggestions
                .iter()
                .map(|person| {
                    let mut json = json!({
                        "id": person.id,
                        "email": person.email,
                    });
                    if let Some(name) = &person.name {
                        json["name"] = Value::from(name.clone());
                    }
                    json
                })
                .collect::<Vec<_>>(),
        );
        match &panel.info {
            Some(info) => {
                let mut info_json = json!({
                    "canManage": info.can_manage,
                    "orgAccess": match info.org_access {
                        Some(level) => Value::from(level),
                        None => Value::Null,
                    },
                });
                info_json["collaborators"] = Value::from(
                    info.collaborators
                        .iter()
                        .map(|person| {
                            let mut json = json!({
                                "userId": person.user_id,
                                "email": person.email,
                            });
                            if let Some(name) = &person.name {
                                json["name"] = Value::from(name.clone());
                            }
                            if let Some(level) = person.permission {
                                json["permission"] = Value::from(level.to_string());
                            }
                            json
                        })
                        .collect::<Vec<_>>(),
                );
                info_json["groups"] = Value::from(
                    info.groups
                        .iter()
                        .map(|group| {
                            let mut json = json!({
                                "groupId": group.group_id,
                                "label": group.label,
                            });
                            if let Some(level) = group.permission {
                                json["permission"] = Value::from(level.to_string());
                            }
                            json
                        })
                        .collect::<Vec<_>>(),
                );
                if let Some((group_id, permission)) = &info.nomic_support {
                    let mut json = json!({ "groupId": group_id });
                    if let Some(level) = permission {
                        json["permission"] = Value::from(level.to_string());
                    }
                    info_json["nomicSupport"] = json;
                }
                json["info"] = info_json;
            }
            None => {
                json["info"] = Value::Null;
            }
        }
        json
    }

    /// The moved item's display name, from the list's own rows (the
    /// picker carries only the id; the list is the name's source). The
    /// single-file case only — the plural title carries the count.
    fn drive_rows_picked_name(&self, picker: &MovePicker) -> Option<String> {
        let file_id = picker.file_ids.first()?;
        self.drive_rows
            .iter()
            .find(|row| row.id == file_id.as_str())
            .map(|row| row.name.clone())
    }

    /// The drive region's label — the React header's title: "Drive" at
    /// the root, the page's own target name on a folder page, the file's
    /// name on the file page.
    fn drive_label(&self) -> String {
        if !self.drive_selected.is_empty() {
            // React's bar replaces the title row: the count is the label.
            return format!("{} selected", self.drive_selected.len());
        }
        if let Some(file) = &self.drive_file {
            return file.name.clone();
        }
        match &self.drive_target {
            Some(target) if target.path.as_deref() != Some("/") => target.name.clone(),
            _ => "Drive".to_string(),
        }
    }

    /// The file page's painted rows — the fields React's file page
    /// carries (the type name, the formatted size, the relative update
    /// stamp, the Status label) and the viewer entry affordance trailing
    /// them. A type no viewer opens paints React's not-ready copy alone.
    /// Shared with the tap dispatch so the paint and the taps never
    /// drift.
    fn drive_file_page_rows(&self) -> Vec<String> {
        let Some(file) = &self.drive_file else {
            return Vec::new();
        };
        let category = file.mime_type.as_deref().and_then(mime_category);
        if !mime_is_context_ready(category) {
            return vec!["This file is not ready to view yet".to_string()];
        }
        let mut rows = vec![drive_mime_type_name(
            file.mime_type.as_deref().unwrap_or(""),
        )];
        if let Some(size) = file.size {
            rows.push(format_file_size(size));
        }
        if !file.stamp.is_empty() {
            rows.push(file.stamp.clone());
        }
        if let Some(status) = file.status {
            rows.push(drive_status_label(status).to_string());
        }
        rows.push(DRIVE_VIEWER_ENTRY_LABEL.to_string());
        rows
    }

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

        // The past-row highlight (persistent) — on the selected row's
        // PAINTED band when the compiled donors are present (pins shift
        // the past rows; the highlight follows the paint), else the rows
        // control's own grid (the pre-round-9 harness path).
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
                let highlight_y = self
                    .painted_row_y(row.max(0) as usize)
                    .unwrap_or(y + row as f64 * pitch);
                nodes.push(rounded(
                    x + 12.0,
                    highlight_y,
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
        // rows — the compile is the layout. The tags or projects screens
        // own the region while open (the sessions rows yield). Round 8: a
        // pinned section (header + pin rows, in the same compiled styles)
        // sits ABOVE, and the whole Past-sessions section shifts below it.
        // rows — the compile is the layout. Round 8: a pinned section
        // (header + pin rows, in the same compiled styles) sits ABOVE,
        // and the whole Past-sessions section shifts below it.
        if let (Some(donors), false) = (
            self.session_donors.clone(),
            self.sessions.is_empty() || self.tags_screen || self.projects_screen,
        ) {
            // The pinned section: "Pinned" in the compiled label's own
            // style, pin rows in the compiled row style, and (round 10)
            // the pagination footer's Show more / Show less labels in
            // the compiled label style. No pins: no section, no shift —
            // the compile is the layout. The footer's tap zones reset
            // every compose so a section that stops painting leaves no
            // stale zones behind.
            self.footer_more_rect = None;
            self.footer_less_rect = None;
            let pinned_shift = self.pinned_bands() as f64 * donors.pitch;
            if !self.pins.is_empty() {
                if matches!(donors.label, SceneNode::Text { .. }) {
                    nodes.push(clone_text_node(
                        &donors.label,
                        "Pinned".to_string(),
                        None,
                        None,
                        None,
                        Z_OVERLAY + 52,
                    ));
                }
                let shown = self.pins_shown_effective();
                for (index, pin) in self.pins.iter().enumerate().take(shown) {
                    let row_y = donors.first_title_y + index as f64 * donors.pitch;
                    nodes.push(clone_text_node(
                        &donors.title,
                        pin.title.clone(),
                        None,
                        Some(row_y),
                        Some((donors.dot_center.0 - 26.0).max(40.0)),
                        Z_OVERLAY + 53,
                    ));
                    // A pin is live only while its session runs — the same
                    // either/or contract as the past rows.
                    let live =
                        matches!(pin.status.as_str(), "waiting" | "running" | "awaiting_tool");
                    if live {
                        nodes.push(SceneNode::Circle {
                            cx: donors.dot_center.0,
                            cy: row_y + donors.dot_center.1,
                            radius: donors.dot_radius,
                            fill_rgba: status_dot_color(&pin.status),
                            stroke_rgba: Rgba::TRANSPARENT,
                            stroke_width: 0.0,
                            stroke_align: StrokeAlign::Inside,
                            z_index: Z_OVERLAY + 54,
                        });
                    }
                }
                // The pagination footer (round 11): React's ONE row —
                // "Show more" stretches from the left, "Show less" sits
                // right after it (auto width), and a lone label takes
                // the whole row. Each label paints in the compiled
                // label's own style on the band right below the shown
                // pin rows; the band's tap zones are captured here so
                // the taps follow the paint.
                let can_show_more = self.pins.len() > shown;
                let can_show_less = shown > PINS_PAGE_SIZE;
                if can_show_more || can_show_less {
                    let band_y = donors.first_title_y + shown as f64 * donors.pitch;
                    let (control_x, control_w) = {
                        let control = self
                            .spec
                            .controls
                            .iter()
                            .find(|c| matches!(c.kind, Kind::Rows(_)))
                            .map(|c| (c.x, c.w))
                            .unwrap_or((0.0, self.spec.sidebar_width));
                        (control.0, control.1)
                    };
                    let label_x = match &donors.label {
                        SceneNode::Text { x, .. } => *x,
                        _ => 18.0,
                    };
                    let mut less_x = label_x;
                    if can_show_more {
                        let more_width = self.measure_width("Show more");
                        if can_show_less {
                            less_x = label_x + more_width + 12.0;
                            // The more-zone stretches to just short of
                            // the Show less ink (React's flex-1); the
                            // 6px midline belongs to neither label.
                            self.footer_more_rect = Some((
                                control_x,
                                band_y,
                                (less_x - 6.0 - control_x).max(0.0),
                                donors.pitch,
                            ));
                            self.footer_less_rect = Some((
                                less_x - 6.0,
                                band_y,
                                (control_x + control_w - (less_x - 6.0)).max(0.0),
                                donors.pitch,
                            ));
                        } else {
                            self.footer_more_rect =
                                Some((control_x, band_y, control_w, donors.pitch));
                        }
                        nodes.push(clone_text_node(
                            &donors.label,
                            "Show more".to_string(),
                            Some(label_x),
                            Some(band_y),
                            None,
                            Z_OVERLAY + 55,
                        ));
                    }
                    if can_show_less {
                        if !can_show_more {
                            self.footer_less_rect =
                                Some((control_x, band_y, control_w, donors.pitch));
                        }
                        nodes.push(clone_text_node(
                            &donors.label,
                            "Show less".to_string(),
                            Some(less_x),
                            Some(band_y),
                            None,
                            Z_OVERLAY + 55,
                        ));
                    }
                }
                // The compiled label repaints below the pinned section
                // (compose masked the painted original).
                if matches!(donors.label, SceneNode::Text { .. }) {
                    if let SceneNode::Text { x, y, .. } = &donors.label {
                        nodes.push(clone_text_node(
                            &donors.label,
                            PAST_SESSIONS_LABEL.to_string(),
                            Some(*x),
                            Some(*y + pinned_shift),
                            None,
                            Z_OVERLAY + 51,
                        ));
                    }
                }
            }
            let capacity = donors.capacity.saturating_sub(self.pinned_bands()).max(1);
            let rows_to_paint: Vec<(usize, SessionRow)> = self
                .sessions
                .clone()
                .into_iter()
                .enumerate()
                .take(capacity)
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
                let row_y = donors.first_title_y + pinned_shift + index as f64 * donors.pitch;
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

        // Tags slice 3: the tags area renders through the SAME compiled
        // sidebar donors — the LIST paints tag rows (name, fileCount,
        // indexed dot, the "+ New tag" affordance), the DETAIL paints the
        // tag's files (name, file type) under the tag's own name in the
        // region label. Mobile stays state-only (no compiled list
        // region), the same constraint the sessions data layer documents.
        if let (Some(donors), true) = (
            self.session_donors.clone(),
            self.tags_screen && self.tag_detail.is_none(),
        ) {
            // The region's label weaves through its own compiled node:
            // the section reads its truth while the tags rows own it.
            nodes.push(clone_text_node(
                &donors.label,
                "Tags".to_string(),
                None,
                None,
                None,
                Z_OVERLAY + 40,
            ));
            let rows_to_paint: Vec<(usize, TagRow)> = self
                .tags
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
            for (index, tag) in rows_to_paint {
                let row_y = donors.first_title_y + index as f64 * donors.pitch;
                let max_title_width = Some((donors.dot_center.0 - 26.0).max(40.0));
                nodes.push(clone_text_node(
                    &donors.title,
                    tag.name.clone(),
                    None,
                    Some(row_y),
                    max_title_width,
                    Z_OVERLAY + 41,
                ));
                // The fileCount rides the compiled stamp slot, right-aligned
                // to the compiled edge.
                let count = tag.file_count.to_string();
                let stamp_width = self.measure_width(&count).max(1.0);
                nodes.push(clone_text_node(
                    &donors.stamp,
                    count,
                    Some((stamp_right_x - stamp_width).max(18.0)),
                    Some(row_y),
                    None,
                    Z_OVERLAY + 42,
                ));
                // The indexed flag paints the row dot: green indexed, slate
                // not. No flag (the page-scan shape) paints no dot —
                // absence stays absence.
                if let Some(indexed) = tag.indexed {
                    nodes.push(SceneNode::Circle {
                        cx: donors.dot_center.0,
                        cy: row_y + donors.dot_center.1,
                        radius: donors.dot_radius,
                        fill_rgba: if indexed {
                            Rgba(34, 197, 94, 255)
                        } else {
                            Rgba(148, 163, 184, 255)
                        },
                        stroke_rgba: Rgba::TRANSPARENT,
                        stroke_width: 0.0,
                        stroke_align: StrokeAlign::Inside,
                        z_index: Z_OVERLAY + 43,
                    });
                }
            }
            // The create affordance trails the rows — the surviving React
            // surface puts creation on the tags list page itself (the
            // pre-removal inline path died with the file-row UI).
            let create_index = self.tags.len();
            if create_index < donors.capacity {
                let create_y = donors.first_title_y + create_index as f64 * donors.pitch;
                nodes.push(clone_text_node(
                    &donors.title,
                    "+ New tag".to_string(),
                    None,
                    Some(create_y),
                    Some((donors.dot_center.0 - 26.0).max(40.0)),
                    Z_OVERLAY + 41,
                ));
            }
        }

        // Tags slice 3: the DETAIL screen — the region label weaves the
        // tag's own name, and the tag's files render through the row
        // donors (name in the title slot, the file's type in the stamp
        // slot — the fields the React detail table renders).
        if let (Some(donors), Some(detail)) = (self.session_donors.clone(), self.tag_detail.clone())
        {
            nodes.push(clone_text_node(
                &donors.label,
                detail.name.clone(),
                None,
                None,
                None,
                Z_OVERLAY + 40,
            ));
            let rows_to_paint: Vec<(usize, TagFile)> = detail
                .files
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
            for (index, file) in rows_to_paint {
                let row_y = donors.first_title_y + index as f64 * donors.pitch;
                nodes.push(clone_text_node(
                    &donors.title,
                    file.name.clone(),
                    None,
                    Some(row_y),
                    Some((donors.dot_center.0 - 26.0).max(40.0)),
                    Z_OVERLAY + 41,
                ));
                let stamp_width = self.measure_width(&file.file_type).max(1.0);
                nodes.push(clone_text_node(
                    &donors.stamp,
                    file.file_type.clone(),
                    Some((stamp_right_x - stamp_width).max(18.0)),
                    Some(row_y),
                    None,
                    Z_OVERLAY + 42,
                ));
            }
        }

        // Phase 1 (PLT-4026):

        // Drive slice 1: the drive area renders through the SAME compiled
        // sidebar donors — the LIST paints the directory page's rows (the
        // name in the title slot, the relative-time stamp in the stamp
        // slot — React's Last Updated column — and the status as the row
        // dot, the sessions dot palette's language mapped from React's
        // Status column). The region label weaves the destination ("Drive"
        // at the root — the React header's root label). Mobile stays
        // state-only (no compiled list region), the same constraint the
        // sessions data layer documents. An empty page paints React's
        // empty-folder copy.
        // Drive slice 10: the upload progress card — React's per-file
        // bars: the file's name in the title style, its percent in the
        // stamp slot, and the bar as a filled rect whose width is
        // proportional to the percent.
        if !self.drive_uploads.is_empty() {
            if let (Some(donors), true) = (self.session_donors.clone(), self.spec.name == "desktop")
            {
                let (bx, by, bw, bh) = {
                    let count = self.drive_uploads.len() as f64;
                    (12.0, donors.first_title_y - 6.0, 232.0, count * 28.0 + 12.0)
                };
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
                    z_index: Z_OVERLAY + 44,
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
                    Z_OVERLAY + 45,
                ));
                let uploads = self.drive_uploads.clone();
                for (index, upload) in uploads.iter().enumerate().take(donors.capacity) {
                    let row_y = by + 6.0 + index as f64 * 28.0;
                    nodes.push(clone_text_node(
                        &donors.title,
                        upload.name.clone(),
                        Some(bx + 12.0),
                        Some(row_y + 4.0),
                        Some(120.0),
                        Z_OVERLAY + 46,
                    ));
                    let percent = format!("{}%", upload.percent);
                    let stamp_width = self.measure_width(&percent).max(1.0);
                    nodes.push(clone_text_node(
                        &donors.stamp,
                        percent,
                        Some((bx + bw - 14.0 - stamp_width).max(18.0)),
                        Some(row_y + 4.0),
                        None,
                        Z_OVERLAY + 47,
                    ));
                    // The bar: the track + the fill (the width proportional).
                    let bar_width = bw - 24.0;
                    nodes.push(SceneNode::Rect {
                        x: bx + 12.0,
                        y: row_y + 20.0,
                        width: bar_width,
                        height: 4.0,
                        color_rgba: Rgba(148, 163, 184, 255),
                        z_index: Z_OVERLAY + 48,
                    });
                    let fill_width = (bar_width * upload.percent as f64 / 100.0).max(2.0);
                    nodes.push(SceneNode::Rect {
                        x: bx + 12.0,
                        y: row_y + 20.0,
                        width: fill_width,
                        height: 4.0,
                        color_rgba: Rgba(34, 197, 94, 255),
                        z_index: Z_OVERLAY + 51,
                    });
                }
            }
        }

        // Drive slice 7: the header menu's card + the create capture's
        // edit card (the same idioms the bar/picker cards use).
        if self.drive_header_menu.is_some() {
            let (bx, by, bw, bh) = self.drive_header_menu_box();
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
            for (label, ox, oy, ow, _) in self.drive_header_option_rects() {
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
        if let Some(draft) = self.drive_create_draft.clone() {
            if let (Some(donors), true) = (self.session_donors.clone(), self.spec.name == "desktop")
            {
                let row_y = donors.first_title_y - 5.0;
                nodes.push(rounded(
                    18.0,
                    row_y,
                    (donors.dot_center.0 - 26.0).max(40.0),
                    28.0,
                    6.0,
                    COLOR_WHITE,
                    COLOR_BORDER,
                    1.0,
                    Z_OVERLAY + 48,
                ));
                nodes.push(clone_text_node(
                    &donors.title,
                    draft.clone(),
                    Some(24.0),
                    Some(row_y + 5.0),
                    Some((donors.dot_center.0 - 38.0).max(20.0)),
                    Z_OVERLAY + 49,
                ));
                if self.focus && self.caret_on {
                    let advance = self.measure_width(&draft);
                    nodes.push(SceneNode::Rect {
                        x: 24.0 + advance,
                        y: row_y + 5.0,
                        width: 2.0,
                        height: 16.0,
                        color_rgba: COLOR_TEXT,
                        z_index: Z_OVERLAY + 50,
                    });
                }
            }
        }

        // Drive slice 6: the selection bar's menu — the card idiom at the
        // label band's tap point; the confirm step re-renders it with
        // Continue | Cancel.
        if self.drive_bar_menu.is_some() {
            let (bx, by, bw, bh) = self.drive_bar_menu_box();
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
            for (label, ox, oy, ow, _) in self.drive_bar_option_rects() {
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

        // Drive slice 3: the share panel owns the region while it is
        // open — React's dialog as a sub-screen painting through the same
        // donors: the label weaves the dialog's title, the chrome rows
        // (Copy link, Add people) and the general-access row ride the
        // label's muted style, the group/collaborator rows ride the title
        // style with their access in the stamp slot.
        if let (Some(donors), true) = (
            self.session_donors.clone(),
            self.share_panel.is_some() && self.spec.name == "desktop",
        ) {
            let title = match &self.share_panel {
                Some(panel) => match self.share_panel_subject_name(panel) {
                    Some(name) => format!("Share \u{201c}{name}\u{201d}"),
                    None => "Share".to_string(),
                },
                None => "Share".to_string(),
            };
            nodes.push(clone_text_node(
                &donors.label,
                title,
                None,
                None,
                None,
                Z_OVERLAY + 40,
            ));
            let rows = self.share_panel_rows();
            for (index, text) in rows.iter().enumerate().take(donors.capacity) {
                let row_y = donors.first_title_y + index as f64 * donors.pitch;
                let is_chrome = *text == "Copy link" || *text == "Add people" || index == 1;
                let donor = if is_chrome {
                    &donors.label
                } else {
                    &donors.title
                };
                nodes.push(clone_text_node(
                    donor,
                    text.clone(),
                    None,
                    Some(row_y),
                    Some((donors.dot_center.0 - 26.0).max(40.0)),
                    Z_OVERLAY + 41,
                ));
                if !is_chrome {
                    // The collaborator rows carry their access level in
                    // the stamp slot (the React select's value).
                    if let Some(stamp) = self.share_row_stamp(text) {
                        let stamp_width = self.measure_width(&stamp).max(1.0);
                        let stamp_donor_x = match &donors.stamp {
                            SceneNode::Text { x, .. } => *x,
                            _ => 18.0,
                        };
                        let stamp_right_x = stamp_donor_x
                            + self
                                .measure_width(&self.stamp_donor_text_of(&donors))
                                .max(1.0);
                        nodes.push(clone_text_node(
                            &donors.stamp,
                            stamp,
                            Some((stamp_right_x - stamp_width).max(18.0)),
                            Some(row_y),
                            None,
                            Z_OVERLAY + 42,
                        ));
                    }
                }
            }
            // The row menu paints (the card idiom) when open.
            if self
                .share_panel
                .as_ref()
                .is_some_and(|panel| panel.row_menu.is_some())
            {
                let (bx, by, bw, bh) = self.share_row_menu_box();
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
                for (label, ox, oy, ow, _) in self.share_row_menu_option_rects() {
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
            // The invite capture paints (the edit card idiom).
            if let Some(draft) = self
                .share_panel
                .as_ref()
                .and_then(|panel| panel.invite.clone())
            {
                let invite_slot = self
                    .share_panel_rows()
                    .iter()
                    .position(|row| row == "Add people")
                    .unwrap_or(0);
                let invite_y = donors.first_title_y + invite_slot as f64 * donors.pitch - 5.0;
                nodes.push(rounded(
                    18.0,
                    invite_y,
                    (donors.dot_center.0 - 26.0).max(40.0),
                    28.0,
                    6.0,
                    COLOR_WHITE,
                    COLOR_BORDER,
                    1.0,
                    Z_OVERLAY + 48,
                ));
                nodes.push(clone_text_node(
                    &donors.title,
                    draft.clone(),
                    Some(24.0),
                    Some(invite_y + 5.0),
                    Some((donors.dot_center.0 - 38.0).max(20.0)),
                    Z_OVERLAY + 49,
                ));
                if self.focus && self.caret_on {
                    let advance = self.measure_width(&draft);
                    nodes.push(SceneNode::Rect {
                        x: 24.0 + advance,
                        y: invite_y + 5.0,
                        width: 2.0,
                        height: 16.0,
                        color_rgba: COLOR_TEXT,
                        z_index: Z_OVERLAY + 50,
                    });
                }
            }
        }

        // Drive slice 3: the move picker owns the region while it is
        // open — React's dialog as a sub-screen painting through the same
        // donors: the label weaves the dialog's title, the root row and
        // the trail crumbs ride the label's muted style, the page's rows
        // ride the title style (folders navigate, files render dead), and
        // the create/Move-here affordances trail.
        if let (Some(donors), true) = (
            self.session_donors.clone(),
            self.move_picker.is_some() && self.spec.name == "desktop",
        ) {
            let title = match &self.move_picker {
                Some(picker) => match picker.file_ids.len() {
                    0 => "Move to folder".to_string(),
                    1 => match self.drive_rows_picked_name(picker) {
                        Some(name) => format!("Move {name} to folder"),
                        None => "Move file to folder".to_string(),
                    },
                    count => format!("Move {count} files to folder"),
                },
                None => "Move to folder".to_string(),
            };
            nodes.push(clone_text_node(
                &donors.label,
                title,
                None,
                None,
                None,
                Z_OVERLAY + 40,
            ));
            let rows = self.move_picker_rows();
            let stamp_donor_text = match &donors.stamp {
                SceneNode::Text { text, .. } => text.clone(),
                _ => String::new(),
            };
            let stamp_donor_x = match &donors.stamp {
                SceneNode::Text { x, .. } => *x,
                _ => 18.0,
            };
            let stamp_right_x = stamp_donor_x + self.measure_width(&stamp_donor_text).max(1.0);
            for (index, text) in rows.iter().enumerate().take(donors.capacity) {
                let row_y = donors.first_title_y + index as f64 * donors.pitch;
                let is_chrome = index == 0
                    || *text == "+ Create folder"
                    || *text == "Move here"
                    || index
                        < 1 + self
                            .move_picker
                            .as_ref()
                            .map(|picker| picker.ancestors.len().saturating_sub(1))
                            .unwrap_or(0);
                let donor = if is_chrome {
                    &donors.label
                } else {
                    &donors.title
                };
                nodes.push(clone_text_node(
                    donor,
                    text.clone(),
                    None,
                    Some(row_y),
                    Some((donors.dot_center.0 - 26.0).max(40.0)),
                    Z_OVERLAY + 41,
                ));
                if !is_chrome {
                    // The page rows carry their relative-time stamps (the
                    // React picker's rows render the full list row).
                    let page_row = index
                        - 1
                        - self
                            .move_picker
                            .as_ref()
                            .map(|picker| picker.ancestors.len().saturating_sub(1))
                            .unwrap_or(0);
                    let stamp = self
                        .move_picker
                        .as_ref()
                        .and_then(|picker| picker.rows.get(page_row))
                        .map(|row| row.stamp.clone())
                        .unwrap_or_default();
                    if !stamp.is_empty() {
                        let stamp_width = self.measure_width(&stamp).max(1.0);
                        nodes.push(clone_text_node(
                            &donors.stamp,
                            stamp,
                            Some((stamp_right_x - stamp_width).max(18.0)),
                            Some(row_y),
                            None,
                            Z_OVERLAY + 42,
                        ));
                    }
                }
            }
            // The root-switch menu paints (the card idiom) when open.
            if self.move_root_menu.is_some() {
                let (bx, by, bw, bh) = self.move_root_menu_box();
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
                for (label, ox, oy, ow, _) in self.move_root_option_rects() {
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
            // The create-folder capture paints (the edit card idiom) with
            // the caret while focused.
            if let Some(draft) = self
                .move_picker
                .as_ref()
                .and_then(|picker| picker.creating.clone())
            {
                let create_slot = self
                    .move_picker_rows()
                    .iter()
                    .position(|row| row == "+ Create folder")
                    .unwrap_or(0);
                let (cx, cy, cw, ch) = {
                    let y = donors.first_title_y + create_slot as f64 * donors.pitch - 5.0;
                    (18.0, y, (donors.dot_center.0 - 26.0).max(40.0), 28.0)
                };
                nodes.push(rounded(
                    cx,
                    cy,
                    cw,
                    ch,
                    6.0,
                    COLOR_WHITE,
                    COLOR_BORDER,
                    1.0,
                    Z_OVERLAY + 48,
                ));
                nodes.push(clone_text_node(
                    &donors.title,
                    draft.clone(),
                    Some(cx + 6.0),
                    Some(cy + 5.0),
                    Some((cw - 12.0).max(20.0)),
                    Z_OVERLAY + 49,
                ));
                if self.focus && self.caret_on {
                    let advance = self.measure_width(&draft);
                    nodes.push(SceneNode::Rect {
                        x: cx + 6.0 + advance,
                        y: cy + 5.0,
                        width: 2.0,
                        height: 16.0,
                        color_rgba: COLOR_TEXT,
                        z_index: Z_OVERLAY + 50,
                    });
                }
            }
        }

        if let (Some(donors), true) = (
            self.session_donors.clone(),
            self.drive_screen && self.spec.name == "desktop" && self.move_picker.is_none(),
        ) {
            // The region label weaves the destination: "Drive" at the
            // root, the folder's name on a folder page, the file's name
            // on the file page (React's header title).
            nodes.push(clone_text_node(
                &donors.label,
                self.drive_label(),
                None,
                None,
                None,
                Z_OVERLAY + 40,
            ));
            // The file page owns the region alone: the file's fields
            // paint through the same donors (the shared row list the tap
            // dispatch reads), the folder list yields entirely.
            if self.drive_file.is_some() {
                let rows = self.drive_file_page_rows();
                let max_title_width = Some((donors.dot_center.0 - 26.0).max(40.0));
                for (index, text) in rows.iter().enumerate().take(donors.capacity) {
                    let row_y = donors.first_title_y + index as f64 * donors.pitch;
                    nodes.push(clone_text_node(
                        &donors.title,
                        text.clone(),
                        None,
                        Some(row_y),
                        max_title_width,
                        Z_OVERLAY + 41,
                    ));
                }
            } else if self.drive_search.is_some() {
                // The search results replace the list rows while the
                // capture is open (React's suggestion dropdown over the
                // page): the name in the title slot, the trail in the
                // stamp slot, the status as the dot.
                let hits = self
                    .drive_search
                    .as_ref()
                    .map(|search| search.results.clone())
                    .unwrap_or_default();
                let stamp_donor_text = match &donors.stamp {
                    SceneNode::Text { text, .. } => text.clone(),
                    _ => String::new(),
                };
                let stamp_donor_x = match &donors.stamp {
                    SceneNode::Text { x, .. } => *x,
                    _ => 18.0,
                };
                let stamp_right_x = stamp_donor_x + self.measure_width(&stamp_donor_text).max(1.0);
                let cursor = self.drive_search.as_ref().and_then(|search| search.cursor);
                for (index, row) in hits.into_iter().enumerate().take(donors.capacity) {
                    let row_y = donors.first_title_y + index as f64 * donors.pitch;
                    if cursor == Some(index) {
                        // The keyboard highlight (React's bg-accent
                        // suggestion row — the shell's marker in the dot
                        // slot, the glyph register's language).
                        nodes.push(SceneNode::Circle {
                            cx: donors.dot_center.0,
                            cy: row_y + donors.dot_center.1,
                            radius: donors.dot_radius,
                            fill_rgba: Rgba(59, 130, 246, 255),
                            stroke_rgba: Rgba::TRANSPARENT,
                            stroke_width: 0.0,
                            stroke_align: StrokeAlign::Inside,
                            z_index: Z_OVERLAY + 43,
                        });
                    }
                    nodes.push(clone_text_node(
                        &donors.title,
                        row.name.clone(),
                        None,
                        Some(row_y),
                        Some((donors.dot_center.0 - 26.0).max(40.0)),
                        Z_OVERLAY + 41,
                    ));
                    if !row.stamp.is_empty() {
                        let stamp_width = self.measure_width(&row.stamp).max(1.0);
                        nodes.push(clone_text_node(
                            &donors.stamp,
                            row.stamp.clone(),
                            Some((stamp_right_x - stamp_width).max(18.0)),
                            Some(row_y),
                            None,
                            Z_OVERLAY + 42,
                        ));
                    }
                    if let Some(status) = row.status {
                        nodes.push(SceneNode::Circle {
                            cx: donors.dot_center.0,
                            cy: row_y + donors.dot_center.1,
                            radius: donors.dot_radius,
                            fill_rgba: drive_status_dot_color(status),
                            stroke_rgba: Rgba::TRANSPARENT,
                            stroke_width: 0.0,
                            stroke_align: StrokeAlign::Inside,
                            z_index: Z_OVERLAY + 43,
                        });
                    }
                }
            } else {
                // The breadcrumb trail paints as the region's prefix rows
                // (React's header trail, the shell's row idiom): each
                // crumb in the region label's own muted style — a
                // navigation affordance, not a file row.
                let trail = self.drive_crumb_rows();
                let trail_len = trail.len();
                for (index, (root_label, crumb)) in
                    trail.into_iter().enumerate().take(donors.capacity)
                {
                    let row_y = donors.first_title_y + index as f64 * donors.pitch;
                    let text = match crumb {
                        Some(crumb) => crumb.name.clone(),
                        None => root_label.to_string(),
                    };
                    nodes.push(clone_text_node(
                        &donors.label,
                        text,
                        None,
                        Some(row_y),
                        None,
                        Z_OVERLAY + 41,
                    ));
                }
                if self.drive_rows.is_empty() && trail_len == 0 {
                    nodes.push(clone_text_node(
                        &donors.title,
                        "No files found in this folder".to_string(),
                        None,
                        Some(donors.first_title_y),
                        Some((donors.dot_center.0 - 26.0).max(40.0)),
                        Z_OVERLAY + 41,
                    ));
                }
                let rows_to_paint: Vec<(usize, DriveRow)> = self
                    .drive_rows
                    .clone()
                    .into_iter()
                    .enumerate()
                    .take(donors.capacity.saturating_sub(trail_len))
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
                    let row_y = donors.first_title_y + (index + trail_len) as f64 * donors.pitch;
                    // Drive slice 2: the row under an open rename capture
                    // yields its title slot to the edit card (the sessions
                    // rename's own rule).
                    if self
                        .drive_rename
                        .as_ref()
                        .is_some_and(|rename| rename.file_id == row.id)
                    {
                        continue;
                    }
                    nodes.push(clone_text_node(
                        &donors.title,
                        row.name.clone(),
                        None,
                        Some(row_y),
                        Some((donors.dot_center.0 - 26.0).max(40.0)),
                        Z_OVERLAY + 41,
                    ));
                    if !row.stamp.is_empty() {
                        let stamp_width = self.measure_width(&row.stamp).max(1.0);
                        nodes.push(clone_text_node(
                            &donors.stamp,
                            row.stamp.clone(),
                            Some((stamp_right_x - stamp_width).max(18.0)),
                            Some(row_y),
                            None,
                            Z_OVERLAY + 42,
                        ));
                    }
                    if self
                        .drive_selected
                        .iter()
                        .any(|selected| selected == &row.id)
                    {
                        // The selection marker (the interim visual for
                        // React's row highlight — the glyph register).
                        nodes.push(SceneNode::Circle {
                            cx: donors.dot_center.0,
                            cy: row_y + donors.dot_center.1,
                            radius: donors.dot_radius,
                            fill_rgba: Rgba(59, 130, 246, 255),
                            stroke_rgba: Rgba::TRANSPARENT,
                            stroke_width: 0.0,
                            stroke_align: StrokeAlign::Inside,
                            z_index: Z_OVERLAY + 43,
                        });
                    } else if let Some(status) = row.status {
                        nodes.push(SceneNode::Circle {
                            cx: donors.dot_center.0,
                            cy: row_y + donors.dot_center.1,
                            radius: donors.dot_radius,
                            fill_rgba: drive_status_dot_color(status),
                            stroke_rgba: Rgba::TRANSPARENT,
                            stroke_width: 0.0,
                            stroke_align: StrokeAlign::Inside,
                            z_index: Z_OVERLAY + 43,
                        });
                    }
                }
            }
        }

        // Drive slice 2: the rename capture — an edit card over the
        // edited row's title slot, the draft in the row title donor's own
        // style, a caret at the draft's end while focused (the hidden
        // native input types; the sessions rename's own idiom).
        if let Some(rename) = self.drive_rename.clone() {
            if let Some((ex, ey, ew, eh)) = self.drive_rename_row_rect() {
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
                        Some(ex + 6.0),
                        Some(ey + 5.0),
                        Some((ew - 12.0).max(20.0)),
                        Z_OVERLAY + 49,
                    ));
                    if self.focus && self.caret_on {
                        let advance = self.measure_width(&rename.draft);
                        nodes.push(SceneNode::Rect {
                            x: ex + 6.0 + advance,
                            y: ey + 5.0,
                            width: 2.0,
                            height: 16.0,
                            color_rgba: COLOR_TEXT,
                            z_index: Z_OVERLAY + 50,
                        });
                    }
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

        // Workflows parity: the workflows PAGE is a main-column surface
        // (React's own layout — the standing visual rule: the default is
        // whatever the React app does). The page header (title + Create
        // workflow), the search bar and the visibility tab strip beside
        // it, the section header, and the browse table under the current
        // view state; the welcome headline and the composer card yield
        // (React's page has neither — masked above), and the app's
        // sidebar persists. No Figma frames exist for this page, so the
        // chrome's styles are React-derived. Mobile stays state-only
        // (its page paint is its own slice).
        if self.workflows_screen && self.spec.name == "desktop" {
            let archived_mode = self.workflows_show_archived;
            let active = self.workflows_active_rows();
            let page_x = 276.0;
            let page_right = 1896.0;
            // ── the page header ──
            nodes.push(text_node(
                "Workflows",
                page_x,
                64.0,
                20.0,
                COLOR_TEXT,
                Z_OVERLAY + 50,
                None,
            ));
            nodes.push(rounded(
                page_right - 140.0,
                60.0,
                140.0,
                36.0,
                8.0,
                COLOR_PRIMARY,
                Rgba::TRANSPARENT,
                0.0,
                Z_OVERLAY + 50,
            ));
            nodes.push(text_node(
                "Create workflow",
                page_right - 124.0,
                71.0,
                14.0,
                COLOR_WHITE,
                Z_OVERLAY + 51,
                Some(120.0),
            ));
            // ── the search bar (React's SearchBar) ──
            nodes.push(rounded(
                page_x,
                112.0,
                448.0,
                36.0,
                8.0,
                COLOR_WHITE,
                COLOR_BORDER,
                1.0,
                Z_OVERLAY + 50,
            ));
            let query = self.workflows_search.as_deref().unwrap_or("");
            let (bar_text, bar_color) = if query.trim().is_empty() {
                ("Search workflows", COLOR_MUTED)
            } else {
                (query, COLOR_TEXT)
            };
            nodes.push(text_node(
                bar_text,
                page_x + 12.0,
                122.0,
                14.0,
                bar_color,
                Z_OVERLAY + 51,
                Some(420.0),
            ));
            // React's filter trigger: the sliders glyph at the input's
            // right edge (the icon-asset lane's image node — an
            // unregistered asset drops from the wire, the painted
            // surface stays alive without it).
            let (tx, ty, tw, _th) = Self::workflows_trigger_rect();
            nodes.push(SceneNode::Image {
                image_id: "icon-sliders-horizontal".to_string(),
                x: tx + 10.0,
                y: ty + 10.0,
                width: 16.0,
                height: 16.0,
                z_index: Z_OVERLAY + 51,
            });
            // React's badge: the active filter count at the trigger's
            // corner, offered only while filters are active.
            let count = self.workflows_filter_count();
            if count > 0 {
                nodes.push(rounded(
                    tx + tw - 12.0,
                    ty - 3.0,
                    16.0,
                    16.0,
                    8.0,
                    COLOR_PRIMARY,
                    Rgba::TRANSPARENT,
                    0.0,
                    Z_OVERLAY + 53,
                ));
                nodes.push(text_node(
                    &count.to_string(),
                    tx + tw - 8.0,
                    ty + 1.0,
                    10.0,
                    COLOR_WHITE,
                    Z_OVERLAY + 54,
                    Some(12.0),
                ));
            }
            // ── the tab strip (React's segmented control) ──
            let tabs = self.workflows_tabs();
            if let Some(track) = tabs
                .first()
                .zip(tabs.last())
                .map(|(first, last)| (first.2 - 4.0, last.2 + last.4 + 4.0))
            {
                nodes.push(rounded(
                    track.0,
                    114.0,
                    track.1 - track.0,
                    32.0,
                    8.0,
                    COLOR_TRACK,
                    Rgba::TRANSPARENT,
                    0.0,
                    Z_OVERLAY + 50,
                ));
            }
            for (label, visibility, cx, cy, cw, ch) in tabs {
                let active = self.workflows_visibility == visibility;
                if active {
                    nodes.push(rounded(
                        cx + 2.0,
                        cy + 2.0,
                        cw - 4.0,
                        ch - 4.0,
                        6.0,
                        COLOR_WHITE,
                        Rgba::TRANSPARENT,
                        0.0,
                        Z_OVERLAY + 51,
                    ));
                }
                nodes.push(text_node(
                    label,
                    cx + 4.0,
                    cy + 7.0,
                    13.0,
                    if active { COLOR_TEXT } else { COLOR_MUTED },
                    Z_OVERLAY + 52,
                    Some(cw - 8.0),
                ));
            }
            let content_rows = if archived_mode {
                // The archived mode: React's spinner-while-loading paints
                // no content, and the loaded-empty state names the
                // archive under the EmptyState's title.
                if self.workflows_archived_loading() {
                    None
                } else {
                    Some(active.is_empty())
                }
            } else {
                Some(active.is_empty())
            };
            if content_rows.is_none() {
                // React's spinner state: the content area stays blank
                // while the lazy read is in flight.
            } else if content_rows == Some(true) {
                let fresh = !archived_mode
                    && self
                        .workflows_search
                        .as_deref()
                        .unwrap_or("")
                        .trim()
                        .is_empty()
                    && self.workflows_visibility.is_none();
                if fresh {
                    // React's gallery-first activation headline (the
                    // gallery's cards land with the gallery slice).
                    nodes.push(text_node(
                        "Start with a workflow built for your industry",
                        page_x,
                        172.0,
                        20.0,
                        COLOR_TEXT,
                        Z_OVERLAY + 50,
                        None,
                    ));
                    nodes.push(text_node(
                        "Run a Nomic workflow as-is, or edit one to make it your own.",
                        page_x,
                        200.0,
                        14.0,
                        COLOR_MUTED,
                        Z_OVERLAY + 50,
                        Some(640.0),
                    ));
                    nodes.push(text_node(
                        "Anything you create stays private to you until you share it.",
                        page_x,
                        220.0,
                        14.0,
                        COLOR_MUTED,
                        Z_OVERLAY + 50,
                        Some(640.0),
                    ));
                } else {
                    // React's EmptyState: the title, then the state's
                    // own copy (getEmptyWorkflowsMessage).
                    nodes.push(text_node(
                        "No results found",
                        page_x,
                        280.0,
                        16.0,
                        COLOR_TEXT,
                        Z_OVERLAY + 50,
                        None,
                    ));
                    nodes.push(text_node(
                        &self.workflows_empty_message(),
                        page_x,
                        306.0,
                        14.0,
                        COLOR_MUTED,
                        Z_OVERLAY + 50,
                        Some(700.0),
                    ));
                }
            } else {
                // ── the section header (React's WorkflowSectionHeader) ──
                // The archived mode paints the table alone (React's
                // archived view carries no section chrome).
                if !archived_mode {
                    let (title, description) = workflows_section_copy(self.workflows_visibility);
                    nodes.push(text_node(
                        title,
                        page_x,
                        168.0,
                        18.0,
                        COLOR_TEXT,
                        Z_OVERLAY + 50,
                        None,
                    ));
                    nodes.push(text_node(
                        description,
                        page_x,
                        194.0,
                        14.0,
                        COLOR_MUTED,
                        Z_OVERLAY + 50,
                        None,
                    ));
                }
                // ── the table's column headers ──
                for (column, cx) in [
                    ("Name", page_x),
                    ("Inputs", 980.0),
                    ("Outputs", 1250.0),
                    ("Visibility", 1500.0),
                    ("Last activity", 1660.0),
                ] {
                    nodes.push(text_node(
                        column,
                        cx,
                        240.0,
                        12.0,
                        COLOR_MUTED,
                        Z_OVERLAY + 50,
                        None,
                    ));
                }
                // ── the table's rows under the current view state ──
                for (index, workflow) in active.iter().enumerate().take(WORKFLOWS_TABLE_CAPACITY) {
                    let row_y = 264.0 + index as f64 * WORKFLOWS_ROW_PITCH;
                    nodes.push(text_node(
                        &workflow.name,
                        page_x,
                        row_y + 6.0,
                        14.0,
                        COLOR_TEXT,
                        Z_OVERLAY + 51,
                        Some(640.0),
                    ));
                    if let Some(description) = &workflow.description {
                        nodes.push(text_node(
                            description,
                            page_x,
                            row_y + 24.0,
                            12.0,
                            COLOR_MUTED,
                            Z_OVERLAY + 51,
                            Some(640.0),
                        ));
                    }
                    if let Some(inputs) = &workflow.inputs {
                        nodes.push(text_node(
                            inputs,
                            980.0,
                            row_y + 8.0,
                            13.0,
                            COLOR_MUTED,
                            Z_OVERLAY + 51,
                            Some(240.0),
                        ));
                    }
                    if let Some(outputs) = &workflow.outputs {
                        nodes.push(text_node(
                            outputs,
                            1250.0,
                            row_y + 8.0,
                            13.0,
                            COLOR_MUTED,
                            Z_OVERLAY + 51,
                            Some(220.0),
                        ));
                    }
                    nodes.push(text_node(
                        if workflow.is_organization_wide {
                            "Organization"
                        } else {
                            "Private"
                        },
                        1500.0,
                        row_y + 8.0,
                        13.0,
                        COLOR_MUTED,
                        Z_OVERLAY + 51,
                        Some(140.0),
                    ));
                    if let Some(stamp) = &workflow.last_activity {
                        let stamp_width = self.measure_width(stamp).max(1.0);
                        nodes.push(text_node(
                            stamp,
                            1750.0 - stamp_width,
                            row_y + 8.0,
                            13.0,
                            COLOR_MUTED,
                            Z_OVERLAY + 51,
                            None,
                        ));
                    }
                    // The row's primary Run pill (React's Play
                    // affordance; the label is React's own Run-button
                    // copy from the gallery cards). The archived mode's
                    // pill paints dimmed — archived workflows can't be
                    // run (React's disabled button + tooltip copy).
                    let (rx, ry, rw, rh) = Self::workflows_run_rect(row_y);
                    let (fill, ink) = if archived_mode {
                        (COLOR_TRACK, COLOR_MUTED)
                    } else {
                        (COLOR_PRIMARY, COLOR_WHITE)
                    };
                    nodes.push(rounded(
                        rx,
                        ry,
                        rw,
                        rh,
                        8.0,
                        fill,
                        Rgba::TRANSPARENT,
                        0.0,
                        Z_OVERLAY + 52,
                    ));
                    nodes.push(text_node(
                        "Run",
                        rx + 18.0,
                        ry + 7.0,
                        13.0,
                        ink,
                        Z_OVERLAY + 53,
                        Some(rw - 24.0),
                    ));
                }
            }
            // The row menu card (the sessions menu's own idiom): the
            // options in React's order, the disabled ones dimmed.
            if self.workflows_row_menu.is_some() {
                let (bx, by, bw, bh) = self.workflows_menu_box();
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
                    z_index: Z_OVERLAY + 55,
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
                    Z_OVERLAY + 56,
                ));
                for (label, enabled, ox, oy, ow, _) in self.workflows_menu_option_rects() {
                    nodes.push(text_node(
                        &label,
                        ox + 16.0,
                        oy + 7.0,
                        BUBBLE_FONT,
                        if enabled { COLOR_TEXT } else { COLOR_MUTED },
                        Z_OVERLAY + 57,
                        Some(ow - 32.0),
                    ));
                }
            }
            // The delete confirmation card (React's ConfirmationDialog,
            // modal-centered): the title, the description naming the
            // workflow and the irreversibility, Cancel and Delete.
            if let Some(id) = self.workflows_delete_confirm.clone() {
                let (bx, by, bw, bh) = self.workflows_confirm_box();
                nodes.push(rounded(
                    bx,
                    by,
                    bw,
                    bh,
                    12.0,
                    COLOR_WHITE,
                    Rgba::TRANSPARENT,
                    0.0,
                    Z_OVERLAY + 58,
                ));
                nodes.push(text_node(
                    "Delete Workflow",
                    bx + 20.0,
                    by + 18.0,
                    16.0,
                    COLOR_TEXT,
                    Z_OVERLAY + 59,
                    None,
                ));
                let name = self
                    .workflows_active_rows()
                    .iter()
                    .find(|row| row.id == id)
                    .map(|row| row.name.clone())
                    .unwrap_or_default();
                nodes.push(text_node(
                    &format!(
                        "Are you sure you want to delete \"{name}\"? This action cannot \
                         be undone. The workflow will no longer be available to other users."
                    ),
                    bx + 20.0,
                    by + 44.0,
                    13.0,
                    COLOR_MUTED,
                    Z_OVERLAY + 59,
                    Some(bw - 40.0),
                ));
                for (label, lx, ly, lw, lh) in self.workflows_confirm_buttons() {
                    let (fill, ink) = if label == "Delete" {
                        (COLOR_DESTRUCTIVE, COLOR_WHITE)
                    } else {
                        (COLOR_WHITE, COLOR_TEXT)
                    };
                    nodes.push(rounded(
                        lx,
                        ly,
                        lw,
                        lh,
                        8.0,
                        fill,
                        if label == "Delete" {
                            Rgba::TRANSPARENT
                        } else {
                            COLOR_BORDER
                        },
                        1.0,
                        Z_OVERLAY + 60,
                    ));
                    nodes.push(text_node(
                        &label,
                        lx + 16.0,
                        ly + 8.0,
                        13.0,
                        ink,
                        Z_OVERLAY + 61,
                        Some(lw - 24.0),
                    ));
                }
            }
            // The filter dropdown (React's SearchBar menu): the group
            // rows, the open group's checkbox submenu to its right, and
            // the Clear filters row while filters are active. Selection
            // keeps the menu open (React's own behavior).
            if self.workflows_filters_open {
                let groups = self.workflows_filter_group_rects();
                if let Some((_, _, _, gx, gy, gw, _)) = groups.first() {
                    let rows = groups.len() as f64;
                    let clear = self.workflows_filter_clear_rect();
                    let height = 12.0
                        + rows * MENU_ROW_HEIGHT
                        + clear.as_ref().map_or(0.0, |_| MENU_ROW_HEIGHT + 7.0);
                    nodes.push(SceneNode::Shadow {
                        x: *gx,
                        y: *gy,
                        width: *gw,
                        height,
                        radius: 10.0,
                        color_rgba: COLOR_SHADOW,
                        offset_x: 0.0,
                        offset_y: 6.0,
                        blur_radius: 24.0,
                        spread: 0.0,
                        z_index: Z_OVERLAY + 65,
                    });
                    nodes.push(rounded(
                        *gx,
                        *gy,
                        *gw,
                        height,
                        10.0,
                        COLOR_WHITE,
                        Rgba::TRANSPARENT,
                        0.0,
                        Z_OVERLAY + 66,
                    ));
                }
                for (id, label, count, gx, gy, gw, gh) in groups {
                    let open = self.workflows_filters_group == Some(id);
                    if open {
                        nodes.push(rounded(
                            gx + 4.0,
                            gy,
                            gw - 8.0,
                            gh,
                            6.0,
                            COLOR_ROW_FILL,
                            Rgba::TRANSPARENT,
                            0.0,
                            Z_OVERLAY + 67,
                        ));
                    }
                    nodes.push(text_node(
                        &label,
                        gx + 16.0,
                        gy + 7.0,
                        BUBBLE_FONT,
                        COLOR_TEXT,
                        Z_OVERLAY + 67,
                        Some(gw - 60.0),
                    ));
                    if count > 0 {
                        let count_text = count.to_string();
                        let count_width = self.measure_width(&count_text).max(1.0);
                        nodes.push(text_node(
                            &count_text,
                            gx + gw - 20.0 - count_width,
                            gy + 7.0,
                            BUBBLE_FONT,
                            COLOR_MUTED,
                            Z_OVERLAY + 67,
                            Some(40.0),
                        ));
                    }
                }
                let options = self.workflows_filter_option_rects();
                if !options.is_empty() {
                    let (_, _, _, sx, sy, sw, _) = options[0];
                    let height = 12.0 + options.len() as f64 * MENU_ROW_HEIGHT;
                    nodes.push(SceneNode::Shadow {
                        x: sx,
                        y: sy,
                        width: sw,
                        height,
                        radius: 10.0,
                        color_rgba: COLOR_SHADOW,
                        offset_x: 0.0,
                        offset_y: 6.0,
                        blur_radius: 24.0,
                        spread: 0.0,
                        z_index: Z_OVERLAY + 68,
                    });
                    nodes.push(rounded(
                        sx,
                        sy,
                        sw,
                        height,
                        10.0,
                        COLOR_WHITE,
                        Rgba::TRANSPARENT,
                        0.0,
                        Z_OVERLAY + 69,
                    ));
                    for (value, label, checked, ox, oy, ow, oh) in options {
                        // React's Checkbox: a filled primary square with
                        // the white check glyph when checked, a bordered
                        // square when not.
                        nodes.push(rounded(
                            ox + 12.0,
                            oy + 7.0,
                            14.0,
                            14.0,
                            3.0,
                            if checked { COLOR_PRIMARY } else { COLOR_WHITE },
                            if checked {
                                Rgba::TRANSPARENT
                            } else {
                                COLOR_BORDER
                            },
                            1.0,
                            Z_OVERLAY + 70,
                        ));
                        if checked {
                            nodes.push(SceneNode::Image {
                                image_id: "icon-check".to_string(),
                                x: ox + 14.0,
                                y: oy + 9.0,
                                width: 10.0,
                                height: 10.0,
                                z_index: Z_OVERLAY + 71,
                            });
                        }
                        nodes.push(text_node(
                            &label,
                            ox + 34.0,
                            oy + 7.0,
                            BUBBLE_FONT,
                            COLOR_TEXT,
                            Z_OVERLAY + 70,
                            Some(ow - 46.0),
                        ));
                        let _ = oh;
                        let _ = value;
                    }
                }
                if let Some((cx, cy, cw, ch)) = self.workflows_filter_clear_rect() {
                    nodes.push(text_node(
                        "Clear filters",
                        cx + 16.0,
                        cy + 7.0,
                        BUBBLE_FONT,
                        COLOR_MUTED,
                        Z_OVERLAY + 70,
                        Some(cw - 32.0),
                    ));
                    let _ = ch;
                }
            }
        }
        // Phase 1 (PLT-4026):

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

        // Drive slice 2: the drive row menu — the SAME card idiom (shadow
        // + white rounded card + option rows), anchored at the press
        // point, painting above the row band. The delete confirmation
        // re-renders the same card with Cancel | Delete.
        if self.drive_row_menu.is_some() {
            let (bx, by, bw, bh) = self.drive_menu_box();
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
            for (label, ox, oy, ow, _) in self.drive_menu_option_rects() {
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
        // Settings parity: the settings pages' main-column chrome, its own
        // z-band above the search band.
        if self.settings_screen && self.spec.name == "desktop" {
            nodes.extend(self.settings_overlay_nodes());
        }
        // Round 17: the search dialog — React's SearchChatsDialog built
        // from React's UI (no compiled modal donor): the centered card,
        // the command input (placeholder while empty; the caret at the
        // query's end while focused), the leading New chat row, the
        // "Searching…" / "No chats found." states, and the result rows.
        // React's row icons (PlusIcon/ChatTextIcon) and the spinner are
        // the icon lane's — the interim paints the labeled rows.
        if let Some(dialog) = self.search_dialog.clone() {
            let (dx, dy, dw, dh) = self.search_dialog_box();
            nodes.push(SceneNode::Shadow {
                x: dx,
                y: dy,
                width: dw,
                height: dh,
                radius: 16.0,
                color_rgba: COLOR_SHADOW,
                offset_x: 0.0,
                offset_y: 8.0,
                blur_radius: 32.0,
                spread: 0.0,
                z_index: Z_DIALOG_BAND,
            });
            nodes.push(rounded(
                dx,
                dy,
                dw,
                dh,
                16.0,
                COLOR_WHITE,
                Rgba::TRANSPARENT,
                0.0,
                Z_DIALOG_BAND + 1,
            ));
            let (ix, iy, iw, _ih) = self.search_dialog_input_rect();
            let (content, color) = if dialog.query.is_empty() {
                (SEARCH_PLACEHOLDER.to_string(), COLOR_MUTED)
            } else {
                (dialog.query.clone(), COLOR_TEXT)
            };
            nodes.push(text_node(
                &content,
                ix + 12.0,
                iy + 14.0,
                16.0,
                color,
                Z_DIALOG_BAND + 2,
                Some(iw - 24.0),
            ));
            // The caret at the query's end while the dialog holds focus.
            if self.focus && self.caret_on {
                let advance = if dialog.query.is_empty() {
                    0.0
                } else {
                    self.measure_width(&dialog.query)
                };
                nodes.push(SceneNode::Rect {
                    x: (ix + 12.0 + advance).min(ix + iw - 8.0),
                    y: iy + 14.0,
                    width: 2.0,
                    height: 20.0,
                    color_rgba: COLOR_TEXT,
                    z_index: Z_DIALOG_BAND + 3,
                });
            }
            let (nx, ny, nw, nh) = self.search_new_chat_rect();
            nodes.push(text_node(
                "New chat",
                nx + 16.0,
                ny + 9.0,
                13.0,
                COLOR_TEXT,
                Z_DIALOG_BAND + 2,
                Some(nw - 32.0),
            ));
            if dialog.loading && dialog.results.is_empty() {
                nodes.push(text_node(
                    "Searching…",
                    dx + 24.0,
                    ny + nh + 16.0,
                    13.0,
                    COLOR_MUTED,
                    Z_DIALOG_BAND + 2,
                    Some(dw - 48.0),
                ));
            } else if dialog.results.is_empty() {
                nodes.push(text_node(
                    "No chats found.",
                    dx + 24.0,
                    ny + nh + 16.0,
                    13.0,
                    COLOR_MUTED,
                    Z_DIALOG_BAND + 2,
                    Some(dw - 48.0),
                ));
            }
            // Round 18: the grouped layout — React's group headings in
            // their bands, the titles with every case-insensitive match
            // semibold (HighlightedText), and the RelativeTime stamp at
            // the row's right edge. The paint walks the same band list
            // the tap rects derive from.
            let (_, ny, _, nh) = self.search_new_chat_rect();
            let mut y = ny + nh;
            for item in self.search_dialog_layout() {
                match item {
                    SearchLayoutItem::Label(label) => {
                        nodes.push(text_node(
                            label,
                            dx + 24.0,
                            y,
                            12.0,
                            COLOR_MUTED,
                            Z_DIALOG_BAND + 2,
                            Some(dw - 48.0),
                        ));
                        y += 28.0;
                    }
                    SearchLayoutItem::Row(index) => {
                        let Some(row) = dialog.results.get(index) else {
                            continue;
                        };
                        let rx = dx + 12.0;
                        let rw = dw - 24.0;
                        let mut segment_x = rx + 16.0;
                        for (segment, matched) in
                            highlighted_segments(&row.title, &dialog.applied_query)
                        {
                            let node = if matched {
                                text_node_weighted(
                                    &segment,
                                    segment_x,
                                    y + 9.0,
                                    13.0,
                                    COLOR_TEXT,
                                    Z_DIALOG_BAND + 2,
                                    Some(rw - 32.0),
                                    600,
                                )
                            } else {
                                text_node(
                                    &segment,
                                    segment_x,
                                    y + 9.0,
                                    13.0,
                                    COLOR_TEXT,
                                    Z_DIALOG_BAND + 2,
                                    Some(rw - 32.0),
                                )
                            };
                            nodes.push(node);
                            segment_x += self.measure_width(&segment);
                        }
                        let stamp = self.search_stamp_of(row.updated_ms);
                        let stamp_width = self.measure_width(&stamp);
                        nodes.push(text_node(
                            &stamp,
                            (rx + rw - 16.0 - stamp_width).max(rx + 16.0),
                            y + 11.0,
                            12.0,
                            COLOR_MUTED,
                            Z_DIALOG_BAND + 2,
                            Some(96.0),
                        ));
                        y += 36.0;
                    }
                }
            }
        }

        // Round 14: the share dialog — React's SessionShareView built
        // from React's UI (no compiled modal donor): the centered card,
        // the framing copy, the General access trigger row, the select's
        // floating choice rows (the current choice's row rings, disabled
        // rows in muted ink), and the Copy link + Done footer. React's
        // choice icons are not in the compiled capture — the interim
        // paints the labeled rows without them (deviation documented;
        // the glyphs are reported for the icon-asset lane).
        if let Some(dialog) = self.share_dialog.clone() {
            let (dx, dy, dw, dh) = self.share_dialog_box();
            nodes.push(SceneNode::Shadow {
                x: dx,
                y: dy,
                width: dw,
                height: dh,
                radius: 16.0,
                color_rgba: COLOR_SHADOW,
                offset_x: 0.0,
                offset_y: 8.0,
                blur_radius: 32.0,
                spread: 0.0,
                z_index: Z_DIALOG_BAND,
            });
            nodes.push(rounded(
                dx,
                dy,
                dw,
                dh,
                16.0,
                COLOR_WHITE,
                Rgba::TRANSPARENT,
                0.0,
                Z_DIALOG_BAND + 1,
            ));
            if dialog.view == ShareView::Main {
                nodes.push(text_node(
                    "Share session",
                    dx + 24.0,
                    dy + 24.0,
                    16.0,
                    COLOR_TEXT,
                    Z_DIALOG_BAND + 2,
                    Some(dw - 48.0),
                ));
                nodes.push(text_node(
                    "Choose who can access this session and what they can do.",
                    dx + 24.0,
                    dy + 50.0,
                    13.0,
                    COLOR_MUTED,
                    Z_DIALOG_BAND + 2,
                    Some(dw - 48.0),
                ));
                // Round 15: the owner block — React's avatar fallback (the
                // single letter on its email-keyed solid circle; the image
                // lane is PR #447's), the name over the email, and the
                // Owner label at the right.
                let has_owner = !dialog.owner_name.is_empty() || !dialog.owner_email.is_empty();
                let general_access_y = if has_owner { dy + 148.0 } else { dy + 86.0 };
                if has_owner {
                    nodes.push(text_node(
                        "Session owner",
                        dx + 24.0,
                        dy + 78.0,
                        13.0,
                        COLOR_TEXT,
                        Z_DIALOG_BAND + 2,
                        Some(dw - 48.0),
                    ));
                    let (r, g, b) = {
                        let color = avatar_color(&dialog.owner_email);
                        (color.0, color.1, color.2)
                    };
                    nodes.push(SceneNode::Circle {
                        cx: dx + 42.0,
                        cy: dy + 118.0,
                        radius: 18.0,
                        fill_rgba: Rgba(r, g, b, 255),
                        stroke_rgba: Rgba::TRANSPARENT,
                        stroke_width: 0.0,
                        stroke_align: StrokeAlign::Inside,
                        z_index: Z_DIALOG_BAND + 3,
                    });
                    nodes.push(text_node(
                        &avatar_initial(&dialog.owner_name, &dialog.owner_email).to_string(),
                        dx + 42.0,
                        dy + 111.0,
                        12.0,
                        COLOR_WHITE,
                        Z_DIALOG_BAND + 4,
                        Some(24.0),
                    ));
                    let (display_name, display_email) = if dialog.owner_name.is_empty() {
                        (dialog.owner_email.clone(), String::new())
                    } else {
                        (dialog.owner_name.clone(), dialog.owner_email.clone())
                    };
                    nodes.push(text_node(
                        &display_name,
                        dx + 72.0,
                        dy + 102.0,
                        13.0,
                        COLOR_TEXT,
                        Z_DIALOG_BAND + 4,
                        Some(dw - 72.0 - 120.0),
                    ));
                    if !display_email.is_empty() {
                        nodes.push(text_node(
                            &display_email,
                            dx + 72.0,
                            dy + 122.0,
                            13.0,
                            COLOR_MUTED,
                            Z_DIALOG_BAND + 4,
                            Some(dw - 72.0 - 120.0),
                        ));
                    }
                    nodes.push(text_node(
                        "Owner",
                        dx + dw - 24.0 - 60.0,
                        dy + 110.0,
                        13.0,
                        COLOR_MUTED,
                        Z_DIALOG_BAND + 4,
                        Some(60.0),
                    ));
                }
                nodes.push(text_node(
                    "General access",
                    dx + 24.0,
                    general_access_y,
                    13.0,
                    COLOR_TEXT,
                    Z_DIALOG_BAND + 2,
                    Some(dw - 48.0),
                ));
                let (tx, ty, tw, th) = self.share_dialog_trigger_rect();
                let current_value = format!("{}:{}", dialog.preset, dialog.level);
                let current = self
                    .share_choices()
                    .into_iter()
                    .find(|choice| choice.value == current_value);
                let (current_label, current_description) = current
                    .map(|choice| (choice.label, choice.description))
                    .unwrap_or_else(|| {
                        (
                            "Private".to_string(),
                            "Only you can access this session.".to_string(),
                        )
                    });
                nodes.push(rounded(
                    tx,
                    ty,
                    tw,
                    th,
                    12.0,
                    COLOR_WHITE,
                    COLOR_BORDER,
                    1.0,
                    Z_DIALOG_BAND + 3,
                ));
                nodes.push(text_node(
                    &current_label,
                    tx + 16.0,
                    ty + 12.0,
                    13.0,
                    COLOR_TEXT,
                    Z_DIALOG_BAND + 4,
                    Some(tw - 32.0),
                ));
                nodes.push(text_node(
                    &current_description,
                    tx + 16.0,
                    ty + 34.0,
                    11.0,
                    COLOR_MUTED,
                    Z_DIALOG_BAND + 4,
                    Some(tw - 32.0),
                ));
                if dialog.options_open {
                    let (ddx, _, ddw, _) = self.share_dialog_trigger_rect();
                    let drop_y = ty + th + 4.0;
                    let drop_height = self.share_choices().len() as f64 * 56.0 + 8.0;
                    nodes.push(SceneNode::Shadow {
                        x: ddx,
                        y: drop_y,
                        width: ddw,
                        height: drop_height,
                        radius: 12.0,
                        color_rgba: COLOR_SHADOW,
                        offset_x: 0.0,
                        offset_y: 4.0,
                        blur_radius: 16.0,
                        spread: 0.0,
                        z_index: Z_DIALOG_BAND + 5,
                    });
                    nodes.push(rounded(
                        ddx,
                        drop_y,
                        ddw,
                        drop_height,
                        12.0,
                        COLOR_WHITE,
                        COLOR_BORDER,
                        1.0,
                        Z_DIALOG_BAND + 6,
                    ));
                    for (choice, (rx, ry, rw, rh)) in self.share_choice_rects() {
                        let is_current = choice.value == current_value;
                        if is_current {
                            nodes.push(rounded(
                                rx + 4.0,
                                ry + 4.0,
                                rw - 8.0,
                                rh - 8.0,
                                8.0,
                                COLOR_ROW_FILL,
                                Rgba::TRANSPARENT,
                                0.0,
                                Z_DIALOG_BAND + 7,
                            ));
                        }
                        nodes.push(text_node(
                            &choice.label,
                            rx + 16.0,
                            ry + 10.0,
                            13.0,
                            if choice.disabled {
                                COLOR_MUTED
                            } else {
                                COLOR_TEXT
                            },
                            Z_DIALOG_BAND + 8,
                            Some(rw - 32.0),
                        ));
                        nodes.push(text_node(
                            &choice.description,
                            rx + 16.0,
                            ry + 30.0,
                            11.0,
                            COLOR_MUTED,
                            Z_DIALOG_BAND + 8,
                            Some(rw - 32.0),
                        ));
                    }
                }
                // Round 15: the private-files notice — React's
                // SessionFileAccessNotice (a non-PRIVATE preset with private
                // uploads loaded): the count-and-grammar headline, the
                // dedicated-copy warning line, and the Review files button.
                if self.share_notice_shown() {
                    let (nx, ny, nw, nh) = self.share_notice_rect();
                    nodes.push(rounded(
                        nx,
                        ny,
                        nw,
                        nh,
                        8.0,
                        Rgba(255, 251, 235, 255),
                        Rgba(245, 158, 11, 77),
                        1.0,
                        Z_DIALOG_BAND + 3,
                    ));
                    let (visibility_count, visibility_copy) = {
                        let visibility = dialog.visibility.clone().unwrap_or_default();
                        (
                        visibility.private.len(),
                        "Others won't be able to open these files, but they still see what this session already shows from them.",
                    )
                    };
                    let headline = if visibility_count == 1 {
                        "1 referenced file may not be accessible".to_string()
                    } else {
                        format!("{visibility_count} referenced files may not be accessible")
                    };
                    nodes.push(text_node(
                        &headline,
                        nx + 12.0,
                        ny + 10.0,
                        13.0,
                        COLOR_TEXT,
                        Z_DIALOG_BAND + 4,
                        Some(nw - 24.0 - 108.0),
                    ));
                    nodes.push(text_node(
                        visibility_copy,
                        nx + 12.0,
                        ny + 30.0,
                        11.0,
                        COLOR_MUTED,
                        Z_DIALOG_BAND + 4,
                        Some(nw - 24.0 - 108.0),
                    ));
                    let (rx, ry, rw, rh) = self.share_review_rect();
                    nodes.push(rounded(
                        rx,
                        ry,
                        rw,
                        rh,
                        6.0,
                        COLOR_WHITE,
                        COLOR_BORDER,
                        1.0,
                        Z_DIALOG_BAND + 5,
                    ));
                    nodes.push(text_node(
                        "Review files",
                        rx + 10.0,
                        ry + 7.0,
                        13.0,
                        COLOR_TEXT,
                        Z_DIALOG_BAND + 6,
                        Some(rw - 20.0),
                    ));
                }
                let (copy, done) = self.share_footer_rects();
                let (cx, cy, cw, ch) = copy;
                nodes.push(rounded(
                    cx,
                    cy,
                    cw,
                    ch,
                    8.0,
                    COLOR_WHITE,
                    COLOR_BORDER,
                    1.0,
                    Z_DIALOG_BAND + 3,
                ));
                nodes.push(text_node(
                    if dialog.copied { "Copied" } else { "Copy link" },
                    cx + 12.0,
                    cy + 10.0,
                    13.0,
                    COLOR_TEXT,
                    Z_DIALOG_BAND + 4,
                    Some(cw - 24.0),
                ));
                let (fx, fy, fw, fh) = done;
                nodes.push(rounded(
                    fx,
                    fy,
                    fw,
                    fh,
                    8.0,
                    COLOR_TEXT,
                    Rgba::TRANSPARENT,
                    0.0,
                    Z_DIALOG_BAND + 3,
                ));
                nodes.push(text_node(
                    "Done",
                    fx + 12.0,
                    fy + 10.0,
                    13.0,
                    COLOR_WHITE,
                    Z_DIALOG_BAND + 4,
                    Some(fw - 24.0),
                ));
            // Round 15: the files view — React's SessionFilesView: the
            // back button, the title and description, the uploads
            // sections with their Share / Shared actions, and the
            // Share-all button at more than one private file.
            } else {
                let (back_x, back_y, back_w, back_h) = self.share_files_back_rect();
                nodes.push(rounded(
                    back_x,
                    back_y,
                    back_w,
                    back_h,
                    6.0,
                    COLOR_WHITE,
                    COLOR_BORDER,
                    1.0,
                    Z_DIALOG_BAND + 3,
                ));
                nodes.push(text_node(
                    "Back",
                    back_x + 10.0,
                    back_y + 7.0,
                    13.0,
                    COLOR_TEXT,
                    Z_DIALOG_BAND + 4,
                    Some(back_w - 20.0),
                ));
                nodes.push(text_node(
                    "Share files",
                    back_x + back_w + 12.0,
                    back_y + 4.0,
                    16.0,
                    COLOR_TEXT,
                    Z_DIALOG_BAND + 4,
                    Some(dw - back_w - 60.0),
                ));
                nodes.push(text_node(
                    "Manage file visibility so others can see them in this session.",
                    dx + 24.0,
                    dy + 50.0,
                    13.0,
                    COLOR_MUTED,
                    Z_DIALOG_BAND + 2,
                    Some(dw - 48.0),
                ));
                let Some(visibility) = dialog.visibility.clone() else {
                    return nodes;
                };
                let y = dy + 78.0;
                if !visibility.private.is_empty() || !visibility.shared.is_empty() {
                    nodes.push(text_node(
                        "Your uploaded files",
                        dx + 24.0,
                        y,
                        11.0,
                        COLOR_MUTED,
                        Z_DIALOG_BAND + 2,
                        Some(dw - 48.0),
                    ));
                    for (file, kind, (rx, ry, rw, _rh), action) in self.share_files_rows() {
                        if kind == "external" {
                            continue;
                        }
                        nodes.push(text_node(
                            &file.name,
                            rx + 8.0,
                            ry + 11.0,
                            13.0,
                            COLOR_TEXT,
                            Z_DIALOG_BAND + 4,
                            Some(rw - 120.0),
                        ));
                        if let Some((ax, ay, aw, ah)) = action {
                            let (label, ink) = if kind == "private" {
                                ("Share", COLOR_TEXT)
                            } else {
                                ("Shared", COLOR_MUTED)
                            };
                            nodes.push(rounded(
                                ax,
                                ay,
                                aw,
                                ah,
                                6.0,
                                COLOR_WHITE,
                                COLOR_BORDER,
                                1.0,
                                Z_DIALOG_BAND + 5,
                            ));
                            nodes.push(text_node(
                                label,
                                ax + 10.0,
                                ay + 7.0,
                                13.0,
                                ink,
                                Z_DIALOG_BAND + 6,
                                Some(aw - 20.0),
                            ));
                        }
                    }
                }
                if !visibility.external.is_empty() {
                    // The external section's label sits one band above
                    // the first external row.
                    let external_top = self
                        .share_files_rows()
                        .iter()
                        .find(|(file, kind, _, _)| {
                            *kind == "external"
                                && !visibility
                                    .private
                                    .iter()
                                    .chain(visibility.shared.iter())
                                    .any(|f| f.id == file.id)
                        })
                        .map(|(_, _, (_, ry, _, _), _)| *ry)
                        .unwrap_or(y);
                    nodes.push(text_node(
                        "External integration files",
                        dx + 24.0,
                        external_top - 24.0,
                        11.0,
                        COLOR_MUTED,
                        Z_DIALOG_BAND + 2,
                        Some(dw - 48.0),
                    ));

                    for (file, _, (rx, ry, rw, _rh), _) in self.share_files_rows() {
                        if file.id.is_empty() {
                            continue;
                        }
                        // External rows only paint where the row scan
                        // placed them; the shared/private rows already
                        // painted above.
                        let _ = (rx, rw);
                        if visibility
                            .private
                            .iter()
                            .chain(visibility.shared.iter())
                            .any(|f| f.id == file.id)
                        {
                            continue;
                        }
                        nodes.push(text_node(
                            &file.name,
                            dx + 32.0,
                            ry + 11.0,
                            13.0,
                            COLOR_TEXT,
                            Z_DIALOG_BAND + 4,
                            Some(rw - 40.0),
                        ));
                    }
                }
                if self.share_files_share_all_shown() {
                    let (sx, sy, sw, sh) = self.share_all_rect();
                    nodes.push(rounded(
                        sx,
                        sy,
                        sw,
                        sh,
                        8.0,
                        COLOR_WHITE,
                        COLOR_BORDER,
                        1.0,
                        Z_DIALOG_BAND + 5,
                    ));
                    nodes.push(text_node(
                        "Share all with organization",
                        sx + 12.0,
                        sy + 10.0,
                        13.0,
                        COLOR_TEXT,
                        Z_DIALOG_BAND + 6,
                        Some(sw - 24.0),
                    ));
                }
            }
        }

        // Round 12: the Add-to-project card — the row menu's card idiom
        // over the adopted writable projects (or React's disabled
        // placeholder); the topmost menu band.
        if self.project_menu.is_some() {
            let (bx, by, bw, bh) = self.project_menu_box();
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
                z_index: Z_OVERLAY + 75,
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
                Z_OVERLAY + 76,
            ));
            for (option, ox, oy, ow, _) in self.project_menu_option_rects() {
                nodes.push(text_node(
                    &option.name,
                    ox + 16.0,
                    oy + 7.0,
                    BUBBLE_FONT,
                    if option.disabled {
                        COLOR_MUTED
                    } else {
                        COLOR_TEXT
                    },
                    Z_OVERLAY + 77,
                    Some(ow - 32.0),
                ));
            }
        }

        // Round 13: the delete confirmation — React's modal, built from
        // React's UI (no compiled modal donor): the centered card, the
        // title, the count-and-noun description, the two bordered
        // choice rows (the selected one rings), and the right-aligned
        // footer buttons (Cancel; Continue, destructive red on the
        // Delete files choice).
        if let Some(dialog) = self.delete_dialog.clone() {
            let (dx, dy, dw, dh) = self.delete_dialog_box();
            nodes.push(SceneNode::Shadow {
                x: dx,
                y: dy,
                width: dw,
                height: dh,
                radius: 16.0,
                color_rgba: COLOR_SHADOW,
                offset_x: 0.0,
                offset_y: 8.0,
                blur_radius: 32.0,
                spread: 0.0,
                z_index: Z_DIALOG_BAND,
            });
            nodes.push(rounded(
                dx,
                dy,
                dw,
                dh,
                16.0,
                COLOR_WHITE,
                Rgba::TRANSPARENT,
                0.0,
                Z_DIALOG_BAND + 1,
            ));
            nodes.push(text_node(
                "Delete chat?",
                dx + 20.0,
                dy + 20.0,
                16.0,
                COLOR_TEXT,
                Z_DIALOG_BAND + 2,
                Some(dw - 40.0),
            ));
            nodes.push(text_node(
                &format!("This chat has {} uploaded {}.", dialog.count, dialog.noun),
                dx + 20.0,
                dy + 46.0,
                13.0,
                COLOR_MUTED,
                Z_DIALOG_BAND + 2,
                Some(dw - 40.0),
            ));
            for (choice, rx, ry, rw, rh) in self.delete_dialog_choice_rects() {
                let selected = dialog.choice == choice;
                nodes.push(rounded(
                    rx,
                    ry,
                    rw,
                    rh,
                    8.0,
                    if selected {
                        COLOR_ROW_FILL
                    } else {
                        COLOR_WHITE
                    },
                    COLOR_BORDER,
                    1.0,
                    Z_DIALOG_BAND + 3,
                ));
                let (label, sub) = match choice {
                    DeleteChoice::Move => (
                        "Move files",
                        "Choose a folder to keep them in; only the chat is deleted.",
                    ),
                    DeleteChoice::Delete => {
                        ("Delete files", "The files are deleted along with the chat.")
                    }
                };
                nodes.push(text_node(
                    label,
                    rx + 12.0,
                    ry + 8.0,
                    13.0,
                    COLOR_TEXT,
                    Z_DIALOG_BAND + 4,
                    Some(rw - 24.0),
                ));
                nodes.push(text_node(
                    sub,
                    rx + 12.0,
                    ry + 28.0,
                    11.0,
                    COLOR_MUTED,
                    Z_DIALOG_BAND + 4,
                    Some(rw - 24.0),
                ));
            }
            let (cancel, confirm) = self.delete_dialog_button_rects();
            let (cx, cy, cw, ch) = cancel;
            nodes.push(rounded(
                cx,
                cy,
                cw,
                ch,
                8.0,
                COLOR_WHITE,
                COLOR_BORDER,
                1.0,
                Z_DIALOG_BAND + 3,
            ));
            nodes.push(text_node(
                "Cancel",
                cx + 12.0,
                cy + 7.0,
                13.0,
                COLOR_TEXT,
                Z_DIALOG_BAND + 4,
                Some(cw - 24.0),
            ));
            let (fx, fy, fw, fh) = confirm;
            let destructive = dialog.choice == DeleteChoice::Delete;
            nodes.push(rounded(
                fx,
                fy,
                fw,
                fh,
                8.0,
                if destructive {
                    Rgba(239, 68, 68, 255)
                } else {
                    COLOR_TEXT
                },
                Rgba::TRANSPARENT,
                0.0,
                Z_DIALOG_BAND + 3,
            ));
            nodes.push(text_node(
                if destructive {
                    "Delete chat"
                } else {
                    "Continue"
                },
                fx + 12.0,
                fy + 7.0,
                13.0,
                COLOR_WHITE,
                Z_DIALOG_BAND + 4,
                Some(fw - 24.0),
            ));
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
        let search_result_rects: Vec<Value> = self
            .search_result_rects()
            .iter()
            .map(|(x, y, w, h)| json!({"x": x, "y": y, "width": w, "height": h}))
            .collect();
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
            "searchResults": search_result_rects,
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
/// Round 18: a text node with an explicit weight — the search rows'
/// matched segments paint semibold (React's HighlightedText mark).
#[allow(clippy::too_many_arguments)]
fn text_node_weighted(
    content: &str,
    x: f64,
    y: f64,
    size: f64,
    color: Rgba,
    z: i64,
    max_width: Option<f64>,
    weight: i64,
) -> SceneNode {
    let mut node = text_node(content, x, y, size, color, z, max_width);
    if let SceneNode::Text { font_weight, .. } = &mut node {
        *font_weight = weight;
    }
    node
}
/// React's HighlightedText — every case-insensitive occurrence of the
/// query bolded, the surrounding text regular. Char-wise single-char
/// lowercase folding (the ASCII-and-Latin behavior of JS's toLowerCase
/// for realistic queries); segments carry whether they matched.
fn highlighted_segments(title: &str, query: &str) -> Vec<(String, bool)> {
    if query.trim().is_empty() {
        return vec![(title.to_string(), false)];
    }
    let fold = |c: char| {
        let mut lowered = c.to_lowercase();
        let first = lowered.next().unwrap_or(c);
        if lowered.next().is_none() {
            first
        } else {
            c
        }
    };
    let query_chars: Vec<char> = query.chars().map(fold).collect();
    if query_chars.is_empty() {
        return vec![(title.to_string(), false)];
    }
    let title_chars: Vec<char> = title.chars().collect();
    let folded: Vec<char> = title.chars().map(fold).collect();
    let needle = query_chars.as_slice();
    let mut parts: Vec<(String, bool)> = Vec::new();
    let mut cursor = 0usize;
    let mut scan = 0usize;
    while scan + needle.len() <= folded.len() {
        if folded[scan..scan + needle.len()] == *needle {
            if scan > cursor {
                parts.push((title_chars[cursor..scan].iter().collect(), false));
            }
            parts.push((
                title_chars[scan..scan + needle.len()].iter().collect(),
                true,
            ));
            cursor = scan + needle.len();
            scan = cursor;
        } else {
            scan += 1;
        }
    }
    if cursor < title_chars.len() {
        parts.push((title_chars[cursor..].iter().collect(), false));
    }
    parts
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

/// One adopted tags-page row — the bridge's tags-list shape
/// ({id, name, namespace, fileCount, [indexed], createdAt,
/// modifiedAt}); the fileCount is the /tags flight scan's
/// `_count.files`, so 0 is data. `indexed` rides only the action
/// shape (getTags) — the page scan carries no flag, and absence stays
/// absence.
struct ParsedTag {
    id: String,
    name: String,
    namespace: String,
    file_count: i64,
    indexed: Option<bool>,
    created_at: Option<String>,
    modified_at: Option<String>,
}

/// The stored tags-page row (the paint layer derives display fields —
/// a formatted date, an indexed badge — without touching the parser).
#[derive(Clone)]
struct TagRow {
    id: String,
    name: String,
    namespace: String,
    file_count: i64,
    indexed: Option<bool>,
    created_at: Option<String>,
    modified_at: Option<String>,
}

/// One file row of a tag's detail (the React detail page's files table
/// fields).
#[derive(Clone)]
struct TagFile {
    id: String,
    name: String,
    file_type: String,
    mime_type: String,
}

/// The adopted tag detail — the bridge's getTagDetail(tagId) output, the
/// same query shape the React /dev/tags/[tagId] page renders.
#[derive(Clone)]
struct TagDetail {
    id: String,
    name: String,
    namespace: String,
    file_count: i64,
    indexed: Option<bool>,
    created_at: Option<String>,
    modified_at: Option<String>,
    files: Vec<TagFile>,
}

/// Parse the scanned tags-page array (a bare JSON array — the bridge
/// already unwrapped the named `tags` prop). Rows without an id, a name,
/// or a numeric fileCount are skipped: a tags row without its count is
/// not the page's contract, and a painted list must never guess 0. A
/// non-array envelope is rejected wholesale (adopting nothing).
fn parse_tags_page_data(json: &str) -> Result<Vec<ParsedTag>, String> {
    let value: Value =
        serde_json::from_str(json).map_err(|err| format!("invalid tags envelope: {err}"))?;
    let rows = value
        .as_array()
        .ok_or_else(|| "tags page data is not an array".to_string())?;
    let mut tags: Vec<ParsedTag> = Vec::with_capacity(rows.len());
    for row in rows {
        let Some(id) = row.get("id").and_then(Value::as_str).map(str::trim) else {
            continue;
        };
        if id.is_empty() {
            continue;
        }
        let Some(name) = row.get("name").and_then(Value::as_str).map(str::trim) else {
            continue;
        };
        if name.is_empty() {
            continue;
        }
        let Some(file_count) = row.get("fileCount").and_then(Value::as_i64) else {
            continue;
        };
        tags.push(ParsedTag {
            id: id.to_string(),
            name: name.to_string(),
            namespace: row
                .get("namespace")
                .and_then(Value::as_str)
                .unwrap_or("user")
                .to_string(),
            file_count,
            indexed: row.get("indexed").and_then(Value::as_bool),
            created_at: row
                .get("createdAt")
                .and_then(Value::as_str)
                .map(str::to_string),
            modified_at: row
                .get("modifiedAt")
                .and_then(Value::as_str)
                .map(str::to_string),
        });
    }
    Ok(tags)
}

/// Parse the tag detail envelope (the bridge's getTagDetail(tagId)
/// output: {id, name, namespace, fileCount, [indexed], createdAt,
/// modifiedAt, files:[{id, name, fileType, mimeType}]}). The envelope
/// must be an object carrying id and name; file rows without an id or
/// a name are skipped; a non-array files field is rejected wholesale.
fn parse_tag_detail(json: &str) -> Result<TagDetail, String> {
    let value: Value =
        serde_json::from_str(json).map_err(|err| format!("invalid tag detail: {err}"))?;
    let object = value
        .as_object()
        .ok_or_else(|| "tag detail is not an object".to_string())?;
    let id = object
        .get("id")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|id| !id.is_empty())
        .ok_or_else(|| "tag detail has no id".to_string())?;
    let name = object
        .get("name")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|name| !name.is_empty())
        .ok_or_else(|| "tag detail has no name".to_string())?;
    let files_value = object
        .get("files")
        .and_then(Value::as_array)
        .ok_or_else(|| "tag detail has no files array".to_string())?;
    let files: Vec<TagFile> = files_value
        .iter()
        .filter_map(|row| {
            let id = row.get("id").and_then(Value::as_str).map(str::trim)?;
            if id.is_empty() {
                return None;
            }
            let name = row.get("name").and_then(Value::as_str).map(str::trim)?;
            if name.is_empty() {
                return None;
            }
            Some(TagFile {
                id: id.to_string(),
                name: name.to_string(),
                file_type: row
                    .get("fileType")
                    .and_then(Value::as_str)
                    .unwrap_or("DOCUMENT")
                    .to_string(),
                mime_type: row
                    .get("mimeType")
                    .and_then(Value::as_str)
                    .unwrap_or("application/octet-stream")
                    .to_string(),
            })
        })
        .collect();
    // fileCount is the files list's length by construction (the action
    // derives it); an omitted field reads the list, never a guessed 0.
    let file_count = object
        .get("fileCount")
        .and_then(Value::as_i64)
        .unwrap_or(files.len() as i64);
    Ok(TagDetail {
        id: id.to_string(),
        name: name.to_string(),
        namespace: object
            .get("namespace")
            .and_then(Value::as_str)
            .unwrap_or("user")
            .to_string(),
        file_count,
        indexed: object.get("indexed").and_then(Value::as_bool),
        created_at: object
            .get("createdAt")
            .and_then(Value::as_str)
            .map(str::to_string),
        modified_at: object
            .get("modifiedAt")
            .and_then(Value::as_str)
            .map(str::to_string),
        files,
    })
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
/// React's formatAbsoluteDateUtc — "Nov 4, 2026" from epoch ms, in UTC
/// (Intl's month-short/day/year shape, en-US order).
fn utc_absolute_date(epoch_ms: f64) -> String {
    const MONTHS: [&str; 12] = [
        "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
    ];
    let secs = (epoch_ms / 1000.0).floor() as i64;
    let days = secs.div_euclid(86_400);
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z.rem_euclid(146_097);
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let y = if m <= 2 { y + 1 } else { y };
    format!("{} {}, {}", MONTHS[(m - 1) as usize], d, y)
}
/// React's UserAvatar.initialFor — the first alphanumeric character of
/// the name (the email when the name is empty), uppercased.
fn avatar_initial(name: &str, email: &str) -> char {
    let source = if name.trim().is_empty() { email } else { name };
    let letter = source
        .chars()
        .find(|c| c.is_alphanumeric())
        .unwrap_or_else(|| source.chars().next().unwrap_or(' '));
    letter.to_uppercase().next().unwrap_or(letter)
}
/// React's UserAvatar.colorForKey — the email hashed with the JS int32
/// wrapping (hash*31 + charCode)|0, indexing the ten solid Tailwind
/// palette colors the fallback circles use.
fn avatar_color(email: &str) -> Rgba {
    const COLORS: [(u8, u8, u8); 10] = [
        (234, 88, 12),  // orange-600
        (37, 99, 235),  // blue-600
        (5, 150, 105),  // emerald-600
        (124, 58, 237), // violet-600
        (217, 119, 6),  // amber-600
        (13, 148, 136), // teal-600
        (225, 29, 72),  // rose-600
        (8, 145, 178),  // cyan-600
        (79, 70, 229),  // indigo-600
        (101, 163, 13), // lime-600
    ];
    let mut hash: i32 = 0;
    for ch in email.chars() {
        hash = hash.wrapping_mul(31).wrapping_add(ch as u32 as i32);
    }
    let index = (hash as i64).unsigned_abs() as usize % COLORS.len();
    let (r, g, b) = COLORS[index];
    Rgba(r, g, b, 255)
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
    let label = nodes
        .iter()
        .find(|node| matches!(node, SceneNode::Text { text, .. } if text == PAST_SESSIONS_LABEL))?
        .clone();
    let label_y = match &label {
        SceneNode::Text { y, .. } => *y,
        _ => return None,
    };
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
        label,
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
        // Destinations-exclusive: entering leaves the settings area (the
        // React navigation rule in both directions).
        self.leave_settings_screen();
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
        let selectable: Vec<&SearchHit> = self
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

impl SearchHit {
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
    pub fn apply_search_page(&mut self, results_json: String, now_ms: f64) -> Result<u32, JsValue> {
        self.apply_search_page_core(&results_json, now_ms)
            .map_err(|err| JsValue::from_str(&err))
    }

    /// The parse with plain error text, for the native error-path tests.
    pub fn apply_search_page_native(
        &mut self,
        results_json: &str,
        now_ms: f64,
    ) -> Result<u32, String> {
        self.apply_search_page_core(results_json, now_ms)
    }

    fn apply_search_page_core(&mut self, results_json: &str, _now_ms: f64) -> Result<u32, String> {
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

        let mut rows: Vec<SearchHit> = Vec::with_capacity(files.len());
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
    fn publish_search_hit_open(&mut self, hit: &SearchHit) -> String {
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
fn search_index_action(row: &SearchHit) -> Option<&'static str> {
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

/// One /api/files/search row → the SearchHit the table renders. A row with
/// corrupt provider metadata drops (React's getBrowserEntries rule — the
/// route already dropped it, the parser stays defensive).
fn parse_search_row(file: &Value) -> Option<SearchHit> {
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

    Some(SearchHit {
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
}

/// The single selected row's id when it may download (React's
/// singleSelected + downloadTarget rules).
fn single_download_target(selected: &[String], rows: &[SearchHit]) -> Option<String> {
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

impl SearchHit {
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

// ── Drive slice 1: the drive directory data layer ───────────────────────────
// The bridge's readBrowserDirectory() output (the React explorer's own read,
// unwrapped by the bridge like React's unwrapFilesystemResult) rides into the
// wasm state as one directory page. The shapes below mirror drive-next's
// BrowserDirectoryPage/BrowserFileEntry contract
// (packages/filesystem/src/{entry,browser-entry}.ts) — only the fields the
// Drive area renders are carried; absence stays absence.

/// A parsed row's kind — the two kinds the explorer renders.
#[derive(Clone, Copy, PartialEq, Eq)]
enum DriveKind {
    File,
    Directory,
}
/// The row's Status-column value — the provider's `effectiveFileStatus`
/// derivation, mirrored shell-side from the same server snapshot (no SSE
/// overlay in the shell): React's "Ready to use"/"Indexed"/"Indexing…"/
/// "Couldn't index"/"Not indexed"/"Can't open" states.
#[derive(Clone, Copy, PartialEq, Eq)]
enum DriveStatus {
    Ready,
    Indexed,
    Indexing,
    Failed,
    NotIndexed,
    Unopenable,
}
impl DriveStatus {
    fn as_str(self) -> &'static str {
        match self {
            DriveStatus::Ready => "ready",
            DriveStatus::Indexed => "indexed",
            DriveStatus::Indexing => "indexing",
            DriveStatus::Failed => "failed",
            DriveStatus::NotIndexed => "not-indexed",
            DriveStatus::Unopenable => "unopenable",
        }
    }
}
/// The page's target — the folder the page sits in (the root page's target
/// is the drive root; the file page's target is the file itself).
#[derive(Clone)]
struct DriveEntry {
    id: String,
    name: String,
    kind: DriveKind,
    path: Option<String>,
    /// The target's own integration identity (the BrowserEntry's
    /// integration.{id,service}) — the currentIntegration match's first
    /// arm (the provider's `integration.id === currentFile?.integration?.id`).
    source_id: Option<String>,
    source_service: Option<String>,
}
/// One page-seeded available integration — the directory page's
/// availableIntegrations, the set React's provider seeds its scope
/// matching from before any browserIntegrations fallback. The fields the
/// currentIntegration match reads, and the id the /search Select's
/// slug→integrationId resolution needs.
#[derive(Clone)]
struct DriveIntegration {
    id: String,
    service: String,
}
/// The drive area's fetch trigger — the path to read (None = the bridge
/// resolves the carried id first, the resolveExplorerLocation lane) and
/// the monotonic seq that makes every re-navigation observable.
struct DriveNav {
    path: Option<String>,
    id: Option<String>,
    seq: u64,
}
/// The pending full-viewer request (the PDF lane's producer contract) —
/// the file id and the state's monotonic counter. Not a selection key: a
/// re-tap of the same file after a close bumps the seq and retriggers.
struct PdfRequest {
    file_id: String,
    seq: u64,
}
/// The server's `capabilities.download` kinds (drive-next
/// downloadCapabilitySchema): `allowed` = the stored original's bytes,
/// `connect` = the viewer must connect the owning source first (offered
/// too — the click tells them which), `unavailable` = a folder, a file
/// with no stored version, or a cite-only viewer. Absent on synthetic
/// entries, which have no stored original.
#[derive(Clone, Copy, PartialEq, Eq)]
enum DownloadKind {
    Allowed,
    Connect,
    Unavailable,
}
impl DownloadKind {
    fn as_str(self) -> &'static str {
        match self {
            DownloadKind::Allowed => "allowed",
            DownloadKind::Connect => "connect",
            DownloadKind::Unavailable => "unavailable",
        }
    }
}
/// One adopted drive row — the BrowserFileEntry fields the Drive list
/// renders. `status` is derived at adoption (the provider's rule), so the
/// paint layer never re-derives it; `stamp` is the relative-time display
/// computed at adoption (the sessions rows' own rule), empty when the
/// entry carries no timestamp. The capability inputs (write/admin/
/// download) ride raw: the row-menu blocks derive LIVE from them and the
/// current personal-uploads id, the way React's getFileCapabilities runs
/// per render.
#[derive(Clone)]
struct DriveRow {
    id: String,
    name: String,
    kind: DriveKind,
    mime_type: Option<String>,
    size: Option<i64>,
    updated_at: Option<String>,
    stamp: String,
    path: Option<String>,
    parent_id: Option<String>,
    can_write: bool,
    can_admin: bool,
    download: Option<DownloadKind>,
    creator: Option<String>,
    source_service: Option<String>,
    source_url: Option<String>,
    status: Option<DriveStatus>,
    /// Whether any badge operation FAILED (React's
    /// `statuses.includes('FAILED')` — the relaunch gate).
    indexing_failed: bool,
}
/// One breadcrumb — the ancestor trail the folder page carries.
#[derive(Clone)]
struct DriveBreadcrumb {
    id: String,
    name: String,
    path: Option<String>,
}
/// The drive a page sits in's sync summary (phase only — the shell has no
/// freshness copy to render yet).
#[derive(Clone)]
struct DriveSync {
    phase: String,
}
/// One adopted directory page.
struct ParsedDrivePage {
    target: Option<DriveEntry>,
    entries: Vec<ParsedDriveRow>,
    ancestors: Vec<DriveBreadcrumb>,
    next_cursor: Option<String>,
    sync: Option<DriveSync>,
    /// The page's availableIntegrations seed (the provider's scope-match
    /// set); absent from the transport is an empty set, never an error.
    available_integrations: Vec<DriveIntegration>,
}
/// One parsed entry — the transport shape before adoption.
struct ParsedDriveRow {
    id: String,
    name: String,
    kind: DriveKind,
    mime_type: Option<String>,
    size: Option<i64>,
    updated_at: Option<String>,
    path: Option<String>,
    parent_id: Option<String>,
    can_write: bool,
    can_admin: bool,
    download: Option<DownloadKind>,
    creator: Option<String>,
    source_service: Option<String>,
    source_url: Option<String>,
    status: Option<DriveStatus>,
    indexing_failed: bool,
}
/// The drive-next mime taxonomy's shell-side mirror
/// (packages/operations/src/mime.ts) — only the classifications the Drive
/// area renders: whether the type is displayable (opens in a viewer), and
/// whether it shows the list's indexing badge (ingestable documents and
/// CAD drawings; BIM models are queryable but never indexed, zip/exe and
/// other unregistered types have no status at all).
#[derive(Clone, Copy, PartialEq, Eq)]
enum MimeCategory {
    PagedDocument,
    DocxLike,
    Spreadsheet,
    Markdown,
    TextLike,
    Bim,
    Cad,
    Image,
    Video,
    Model,
}
/// The one kind an unregistered MIME never gets: a React `mimeInfo` call on
/// an unregistered type throws, and the shell mirrors the *painted* result —
/// no status, not openable — rather than the throw.
fn mime_category(mime: &str) -> Option<MimeCategory> {
    let mime = mime.trim().to_ascii_lowercase();
    let mime = mime.as_str();
    const PAGED: &[&str] = &[
        "application/pdf",
        "application/msword",
        "application/vnd.ms-powerpoint",
        "application/vnd.ms-powerpoint.presentation.macroenabled.12",
        "application/vnd.openxmlformats-officedocument.presentationml.template",
        "application/vnd.ms-powerpoint.template.macroenabled.12",
    ];
    const DOCX_LIKE: &[&str] = &[
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.ms-word.document.macroenabled.12",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.template",
        "application/vnd.ms-word.template.macroenabled.12",
    ];
    const SPREADSHEET: &[&str] = &[
        "application/vnd.ms-excel",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.ms-excel.sheet.macroenabled.12",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.template",
        "application/vnd.ms-excel.template.macroenabled.12",
    ];
    const MARKDOWN: &[&str] = &["text/markdown", "text/x-markdown", "application/markdown"];
    const TEXT_LIKE: &[&str] = &[
        "application/json",
        "application/sql",
        "application/toml",
        "application/x-bat",
        "application/x-fishscript",
        "application/x-httpd-php",
        "application/x-ipynb+json",
        "application/x-perl",
        "application/x-powershell",
        "application/x-ruby",
        "application/x-shellscript",
        "application/x-subrip",
        "application/xml",
        "application/xfdf",
    ];
    const BIM: &[&str] = &[
        "application/x-step",
        "application/x-ifc",
        "model/ifc",
        "application/x-ifczip",
        "application/vnd.autodesk.revit",
    ];
    const CAD: &[&str] = &["application/acad", "image/vnd.dxf"];
    const IMAGE: &[&str] = &[
        "image/jpeg",
        "image/jpg",
        "image/png",
        "image/gif",
        "image/webp",
        "image/svg+xml",
        "image/bmp",
        "image/avif",
    ];
    const VIDEO: &[&str] = &["video/mp4", "video/quicktime"];
    const MODEL: &[&str] = &[
        "model/gltf-binary",
        "model/gltf+json",
        "model/obj",
        "application/vnd.autodesk.fbx",
        "model/vnd.collada+xml",
        "model/stl",
        "model/x-ply",
        "model/3mf",
        "image/x-3ds",
        "model/vrml",
        "model/vnd.usdz+zip",
        "model/vnd.usda",
        "model/vnd.3dm",
        "model/x-xyz",
        "model/x-pts",
    ];
    let category = if PAGED.contains(&mime) {
        MimeCategory::PagedDocument
    } else if DOCX_LIKE.contains(&mime) {
        MimeCategory::DocxLike
    } else if SPREADSHEET.contains(&mime) {
        MimeCategory::Spreadsheet
    } else if MARKDOWN.contains(&mime) {
        MimeCategory::Markdown
    } else if TEXT_LIKE.contains(&mime) {
        MimeCategory::TextLike
    } else if BIM.contains(&mime) {
        MimeCategory::Bim
    } else if CAD.contains(&mime) {
        MimeCategory::Cad
    } else if IMAGE.contains(&mime) {
        MimeCategory::Image
    } else if VIDEO.contains(&mime) {
        MimeCategory::Video
    } else if MODEL.contains(&mime) {
        MimeCategory::Model
    } else if mime.starts_with("text/") {
        // React's registry: any text/* counts as text-like.
        MimeCategory::TextLike
    } else {
        return None;
    };
    Some(category)
}
/// Whether a type opens in a viewer (React's `isDisplayable`) or — like
/// BIM models — is still openable through its dedicated route (React's
/// `isFileContextReady`: openable OR BIM OR CAD).
fn mime_is_context_ready(category: Option<MimeCategory>) -> bool {
    match category {
        Some(
            MimeCategory::PagedDocument
            | MimeCategory::DocxLike
            | MimeCategory::Spreadsheet
            | MimeCategory::Markdown
            | MimeCategory::TextLike
            | MimeCategory::Cad
            | MimeCategory::Image
            | MimeCategory::Video
            | MimeCategory::Model
            | MimeCategory::Bim,
        ) => true,
        None => false,
    }
}
/// Whether the type shows the list's indexing badge (React's
/// `showsDriveIndexingBadge`: ingestable documents and CAD drawings).
fn mime_shows_indexing_badge(category: Option<MimeCategory>) -> bool {
    matches!(
        category,
        Some(
            MimeCategory::PagedDocument
                | MimeCategory::DocxLike
                | MimeCategory::Spreadsheet
                | MimeCategory::Cad
        )
    )
}
/// The failure codes for a file no one can open (drive-next
/// operations/platform/error-codes.ts) — a FAILED operation whose message
/// carries one of these reads "Can't open", not merely "Couldn't index".
fn unopenable_error_code(message: &str) -> bool {
    let Ok(value) = serde_json::from_str::<Value>(message) else {
        return false;
    };
    matches!(
        value.get("errorCode").and_then(Value::as_str),
        Some("CORRUPT_FILE") | Some("ENCRYPTED_FILE") | Some("UNSUPPORTED_FILE")
    )
}
/// The list's badge operations (React's LIST_BADGE_OPERATIONS) — the two
/// operations whose statuses collapse into the row's Status cell.
fn is_badge_operation(operation: &str) -> bool {
    operation == "ProcessChunksV2" || operation == "CadExtract"
}
/// The row's status from the same effective state React's
/// `effectiveFileStatus` reads: openable types only, the unopenable code
/// first, then the badge collapse (READY aggregate or CHUNK_V2 membership
/// reads indexed; any RUNNING/REQUESTED reads indexing; any other FAILED
/// reads failed; a badge-showing type with no operations reads
/// not-indexed). Folders and non-openable types paint no status.
fn drive_row_status(
    kind: DriveKind,
    mime_type: Option<&str>,
    indexing: Option<&Value>,
) -> Option<DriveStatus> {
    if kind == DriveKind::Directory {
        return None;
    }
    let category = mime_type.and_then(mime_category);
    if !mime_is_context_ready(category) {
        return None;
    }
    let operations: Vec<(Option<&str>, Option<&str>)> = indexing
        .and_then(|indexing| indexing.get("operations"))
        .and_then(Value::as_array)
        .map(|operations| {
            operations
                .iter()
                .filter_map(|operation| {
                    let name = operation.get("operation").and_then(Value::as_str)?;
                    if !is_badge_operation(name) {
                        return None;
                    }
                    Some((
                        operation.get("status").and_then(Value::as_str),
                        operation.get("message").and_then(Value::as_str),
                    ))
                })
                .collect()
        })
        .unwrap_or_default();
    for (status, message) in &operations {
        if *status == Some("FAILED") {
            if let Some(message) = message {
                if unopenable_error_code(message) {
                    return Some(DriveStatus::Unopenable);
                }
            }
        }
    }
    if !mime_shows_indexing_badge(category) {
        return Some(DriveStatus::Ready);
    }
    let mut failed = false;
    let mut running = false;
    let mut all_ready = !operations.is_empty();
    let mut indexed = indexing
        .and_then(|indexing| indexing.get("memberships"))
        .and_then(Value::as_array)
        .is_some_and(|members| {
            members
                .iter()
                .any(|member| member.as_str() == Some("CHUNK_V2"))
        });
    for (status, _) in &operations {
        match *status {
            Some("READY") => {}
            Some("FAILED") => {
                failed = true;
                all_ready = false;
            }
            Some("RUNNING") | Some("REQUESTED") => {
                running = true;
                all_ready = false;
            }
            _ => all_ready = false,
        }
    }
    if all_ready {
        indexed = true;
    }
    Some(if running {
        DriveStatus::Indexing
    } else if failed {
        DriveStatus::Failed
    } else if indexed {
        DriveStatus::Indexed
    } else {
        DriveStatus::NotIndexed
    })
}
/// Parse the unwrapped directory page. The envelope must be an object
/// carrying an `entries` array; rows without an id, a name, or a
/// file/directory kind are skipped (a row without its identity is not the
/// page's contract); the target, ancestors, cursor, and sync ride when
/// present. A malformed envelope is rejected wholesale (adopting nothing).
fn parse_drive_directory(json: &str) -> Result<ParsedDrivePage, String> {
    let value: Value =
        serde_json::from_str(json).map_err(|err| format!("invalid drive page: {err}"))?;
    let object = value
        .as_object()
        .ok_or_else(|| "drive page is not an object".to_string())?;
    let entries_value = object
        .get("entries")
        .and_then(Value::as_array)
        .ok_or_else(|| "drive page has no entries array".to_string())?;
    let target = object.get("target").and_then(parse_drive_entry);
    let entries = entries_value
        .iter()
        .filter_map(|row| {
            let id = row.get("id").and_then(Value::as_str).map(str::trim)?;
            if id.is_empty() {
                return None;
            }
            let name = row.get("name").and_then(Value::as_str).map(str::trim)?;
            if name.is_empty() {
                return None;
            }
            let kind = match row.get("kind").and_then(Value::as_str) {
                Some("file") => DriveKind::File,
                Some("directory") => DriveKind::Directory,
                _ => return None,
            };
            let mime_type = row
                .get("mimeType")
                .and_then(Value::as_str)
                .map(str::to_string);
            let status = drive_row_status(kind, mime_type.as_deref(), row.get("indexing"));
            let capabilities = row.get("capabilities");
            let indexing_failed = row
                .get("indexing")
                .and_then(|indexing| indexing.get("operations"))
                .and_then(Value::as_array)
                .is_some_and(|operations| {
                    operations.iter().any(|operation| {
                        let name = operation
                            .get("operation")
                            .and_then(Value::as_str)
                            .unwrap_or_default();
                        is_badge_operation(name)
                            && operation.get("status").and_then(Value::as_str) == Some("FAILED")
                    })
                });
            Some(ParsedDriveRow {
                id: id.to_string(),
                name: name.to_string(),
                kind,
                status,
                can_write: capabilities
                    .and_then(|caps| caps.get("write"))
                    .and_then(Value::as_bool)
                    .unwrap_or(false),
                can_admin: capabilities
                    .and_then(|caps| caps.get("admin"))
                    .and_then(Value::as_bool)
                    .unwrap_or(false),
                download: capabilities
                    .and_then(|caps| caps.get("download"))
                    .and_then(|download| download.get("kind"))
                    .and_then(Value::as_str)
                    .and_then(|kind| match kind {
                        "allowed" => Some(DownloadKind::Allowed),
                        "connect" => Some(DownloadKind::Connect),
                        "unavailable" => Some(DownloadKind::Unavailable),
                        _ => None,
                    }),
                mime_type,
                size: row.get("size").and_then(Value::as_i64),
                updated_at: row
                    .get("contentUpdatedAt")
                    .and_then(Value::as_str)
                    .map(str::to_string),
                path: row.get("path").and_then(Value::as_str).map(str::to_string),
                parent_id: row
                    .get("parentId")
                    .and_then(Value::as_str)
                    .map(str::to_string),
                creator: row
                    .get("source")
                    .and_then(|source| source.get("uploader"))
                    .and_then(|uploader| {
                        uploader
                            .get("name")
                            .and_then(Value::as_str)
                            .filter(|name| !name.trim().is_empty())
                            .or_else(|| uploader.get("email").and_then(Value::as_str))
                    })
                    .map(str::to_string),
                source_service: row
                    .get("integration")
                    .and_then(|integration| integration.get("service"))
                    .and_then(Value::as_str)
                    .map(str::to_string),
                source_url: row
                    .get("source")
                    .and_then(|source| source.get("url"))
                    .and_then(Value::as_str)
                    .filter(|url| !url.trim().is_empty())
                    .map(str::to_string),
                indexing_failed,
            })
        })
        .collect();
    let ancestors = object
        .get("ancestors")
        .and_then(Value::as_array)
        .map(|ancestors| {
            ancestors
                .iter()
                .filter_map(|crumb| {
                    let id = crumb.get("id").and_then(Value::as_str).map(str::trim)?;
                    if id.is_empty() {
                        return None;
                    }
                    let name = crumb.get("name").and_then(Value::as_str).map(str::trim)?;
                    if name.is_empty() {
                        return None;
                    }
                    Some(DriveBreadcrumb {
                        id: id.to_string(),
                        name: name.to_string(),
                        path: crumb
                            .get("path")
                            .and_then(Value::as_str)
                            .map(str::to_string),
                    })
                })
                .collect()
        })
        .unwrap_or_default();
    let next_cursor = object
        .get("nextCursor")
        .and_then(Value::as_str)
        .map(str::to_string);
    let sync = object.get("driveSync").and_then(|sync| {
        let phase = sync.get("phase").and_then(Value::as_str).map(str::trim)?;
        if phase.is_empty() {
            return None;
        }
        Some(DriveSync {
            phase: phase.to_string(),
        })
    });
    let available_integrations = object
        .get("availableIntegrations")
        .and_then(Value::as_array)
        .map(|integrations| {
            integrations
                .iter()
                .filter_map(|integration| {
                    let id = integration
                        .get("id")
                        .and_then(Value::as_str)
                        .map(str::trim)?;
                    if id.is_empty() {
                        return None;
                    }
                    let service = integration
                        .get("service")
                        .and_then(Value::as_str)
                        .map(str::trim)?;
                    if service.is_empty() {
                        return None;
                    }
                    Some(DriveIntegration {
                        id: id.to_string(),
                        service: service.to_string(),
                    })
                })
                .collect()
        })
        .unwrap_or_default();
    Ok(ParsedDrivePage {
        target,
        entries,
        ancestors,
        next_cursor,
        sync,
        available_integrations,
    })
}
/// Parse the page's target entry (the folder the page sits in, or the
/// file page's file) — the same minimal fields a row carries. An
/// unusable target (no id/name/kind) is no target rather than a rejected
/// page: the entries list stands on its own.
fn parse_drive_entry(value: &Value) -> Option<DriveEntry> {
    let id = value.get("id").and_then(Value::as_str).map(str::trim)?;
    if id.is_empty() {
        return None;
    }
    let name = value.get("name").and_then(Value::as_str).map(str::trim)?;
    if name.is_empty() {
        return None;
    }
    let kind = match value.get("kind").and_then(Value::as_str) {
        Some("file") => DriveKind::File,
        Some("directory") => DriveKind::Directory,
        _ => return None,
    };
    let integration = value.get("integration");
    Some(DriveEntry {
        id: id.to_string(),
        name: name.to_string(),
        kind,
        path: value
            .get("path")
            .and_then(Value::as_str)
            .map(str::to_string),
        source_id: integration
            .and_then(|integration| integration.get("id"))
            .and_then(Value::as_str)
            .map(str::to_string),
        source_service: integration
            .and_then(|integration| integration.get("service"))
            .and_then(Value::as_str)
            .map(str::to_string),
    })
}
/// The drive screen's integration scope — React's currentIntegration
/// derivation (file-explorer-provider.tsx): the current folder path's
/// second segment is the integration slug, matched against the page's
/// availableIntegrations by service, OR by the target folder's own
/// integration id; the matched service is what the header hands the
/// search bar (drive-header-bar.tsx searchBarProps.integrationService),
/// so it is what the scoped submit's suffix carries. No match (the root,
/// a project scope, a page that seeded no integrations) is React's
/// unscoped submit — the publish stays byte-identical. The segment reads
/// raw (the server paths are not URL-encoded the way React's routed
/// paths are, so there is nothing to decode).
fn drive_scope_slug(
    target: Option<&DriveEntry>,
    integrations: &[DriveIntegration],
) -> Option<String> {
    let target = target?;
    let slug = target.path.as_deref().and_then(drive_path_slug);
    integrations
        .iter()
        .find(|integration| {
            Some(integration.service.as_str()) == slug
                || target.source_id.as_deref() == Some(integration.id.as_str())
        })
        .map(|integration| integration.service.clone())
}
/// React's integrationSlug derivation (file-explorer-provider.tsx): the
/// drive path's second segment — `/google-drive/…` scopes to
/// google-drive; the root `/` splits to an empty second segment and
/// scopes to nothing.
fn drive_path_slug(path: &str) -> Option<&str> {
    let mut segments = path.split('/');
    segments.next()?;
    let slug = segments.next()?;
    (!slug.is_empty()).then_some(slug)
}
/// The drive row's dot color — the status ICON COLORS React's Status
/// column itself paints (Alec's strict-parity call and standing rule: the
/// default is whatever React does): the ready/indexed check is accent
/// green, and the spinner, the warning triangle, the X, and the empty
/// circle all ride React's text-muted-foreground — the muted slate. React's
/// drive status column never paints red.
fn drive_status_dot_color(status: DriveStatus) -> Rgba {
    match status {
        DriveStatus::Ready | DriveStatus::Indexed => Rgba(34, 197, 94, 255),
        DriveStatus::Indexing
        | DriveStatus::Failed
        | DriveStatus::NotIndexed
        | DriveStatus::Unopenable => Rgba(148, 163, 184, 255),
    }
}
/// The viewer entry's painted label — the file page's affordance into the
/// full viewer (the PDF pages screen for PDFs, the lane the request_pdf
/// surface feeds).
const DRIVE_VIEWER_ENTRY_LABEL: &str = "Open full viewer";
/// React's formatFileSize at the row's 1 decimal place
/// (packages/integrations/src/files/format-file-size.ts): 1024-based,
/// Bytes/KB/MB/GB, trailing zeros dropped the way parseFloat does.
fn format_file_size(bytes: i64) -> String {
    if bytes == 0 {
        return "0 Bytes".to_string();
    }
    const SIZES: [&str; 4] = ["Bytes", "KB", "MB", "GB"];
    let bytes = bytes as f64;
    let i = ((bytes.ln() / 1024.0_f64.ln()).floor() as usize).min(3);
    let value = bytes / 1024.0_f64.powi(i as i32);
    let rounded = (value * 10.0).round() / 10.0;
    format!("{rounded} {}", SIZES[i])
}
/// The row icon's type name (drive-next mimeTypeToFileType) — the label
/// the file page paints where React paints the type icon.
fn drive_mime_type_name(mime: &str) -> String {
    match mime.trim().to_ascii_lowercase().as_str() {
        "application/pdf" => "pdf",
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
/// The Status column's label for a row's status (React's
/// FileStatusIndicator labels).
fn drive_status_label(status: DriveStatus) -> &'static str {
    match status {
        DriveStatus::Ready => "Ready to use",
        DriveStatus::Indexed => "Indexed",
        DriveStatus::Indexing => "Indexing\u{2026}",
        DriveStatus::Failed => "Couldn't index",
        DriveStatus::NotIndexed => "Not indexed",
        DriveStatus::Unopenable => "Can't open",
    }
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
const COLOR_TRACK: Rgba = Rgba(238, 238, 233, 255);
// The destructive action's red (React's destructive variant).
const COLOR_DESTRUCTIVE: Rgba = Rgba(220, 38, 38, 255);
// Workflows parity: the icon-asset lane — the glyph ids the shell's own
// chrome may paint (React's own icon sources, captured as vector assets;
// never font bytes). The boot registers each id's asset from the runtime's
// icon dir before the first present; an unloaded icon drops, never fatal.
const OVERLAY_IMAGE_IDS: &[&str] = &[
    "icon-sliders-horizontal",
    "icon-check",
    "icon-plus",
    "icon-magnifying-glass",
    "icon-lock",
    "icon-users-three",
    "icon-link-simple",
    "icon-buildings",
    "icon-check-ink",
    "icon-caret-left",
    "icon-caret-right",
    "icon-caret-up",
    "icon-minus",
    "icon-x",
    // The Drive area's register (#448): the rows' type icons (the
    // mimeTypeToFileType set), the row menu's per-item icons, and the
    // share panel's row icons.
    "icon-cube",
    "icon-file-doc",
    "icon-file",
    "icon-file-image",
    "icon-file-pdf",
    "icon-file-ppt",
    "icon-file-xls",
    "icon-folder",
    "icon-folder-simple",
    "icon-tag",
    "icon-arrow-square-out",
    "icon-download-simple",
    "icon-pencil-simple",
    "icon-arrows-out-cardinal",
    "icon-chat",
    "icon-book-open",
    "icon-trash",
    "icon-dots-three-circle",
    "icon-circle-notch",
    "icon-link-break",
    "icon-eye",
    "icon-gear-six",
    "icon-headset",
    "icon-question",
    "icon-user-minus",
];
// Workflows parity: the browse table's layout constants (React's
// /workflows page mapped onto the desktop frame's main column,
// x 276..1896; no Figma frames exist for the page, so the geometry is
// React-derived).
const WORKFLOWS_ROW_PITCH: f64 = 44.0;
const WORKFLOWS_TABLE_CAPACITY: usize = 17;
const WORKFLOWS_SEARCH_RECT: (f64, f64, f64, f64) = (276.0, 112.0, 448.0, 36.0);
/// Workflows parity: the browse surface's visibility tab (React's
/// WorkflowVisibility). All is `None` on the shell's state — the
/// default, unrestricted view. The Nomic tab arrives with the gallery
/// slice (its cards are the tab's content); the Organization tab rides
/// the org context when it lands.
#[derive(Clone, Copy, PartialEq)]
enum WorkflowsVisibility {
    Private,
}
impl WorkflowsVisibility {
    fn as_str(self) -> &'static str {
        match self {
            Self::Private => "private",
        }
    }

    /// The tab strip's chip labels, in paint order (React's strip on a
    /// personal account: All | Private | Nomic — the Nomic chip lands
    /// with the gallery slice, the Organization chip with the org
    /// context).
    fn chips() -> &'static [(&'static str, Option<Self>)] {
        &[("All", None), ("Private", Some(Self::Private))]
    }
}
/// One tab chip's layout: (label, visibility, x, y, width, height).
type WorkflowsTabRect = (
    &'static str,
    Option<WorkflowsVisibility>,
    f64,
    f64,
    f64,
    f64,
);
/// The section header's copy for the active tab (React's
/// WorkflowSectionHeader — titles and descriptions verbatim; the
/// Organization and Project sections arrive with their tabs).
fn workflows_section_copy(visibility: Option<WorkflowsVisibility>) -> (&'static str, &'static str) {
    match visibility {
        Some(WorkflowsVisibility::Private) => (
            "Private workflows",
            "Workflows only you and invited collaborators can see and run.",
        ),
        _ => (
            "All workflows",
            "Private and organization workflows you can see and run.",
        ),
    }
}
/// Workflows parity: the open row menu on a visible table row — it
/// carries the workflow ID, never the index (the list can refetch
/// underneath an open menu, and the row resolves by id).
#[derive(Clone)]
struct WorkflowsRowMenu {
    workflow_id: String,
    anchor: (f64, f64),
}
/// One adopted workflows-page row — the bridge's workflows-list shape
/// (the invoker's /workflows flight scan: {id, name, description,
/// inputs, outputs, workflowClass, isArchived, isAdmin, isOwner,
/// hasReleasedVersion, isNomic, lastActivityAt, projectId}). id and
/// name are the row's contract (a painted list must never guess
/// either); everything else is optional and stays absent when the scan
/// carries nothing.
struct ParsedWorkflow {
    id: String,
    name: String,
    description: Option<String>,
    inputs: Option<String>,
    outputs: Option<String>,
    workflow_class: Option<String>,
    is_archived: bool,
    is_admin: bool,
    is_owner: bool,
    has_released_version: bool,
    is_nomic: bool,
    /// Organization-wide (React's WorkflowPlacements.isOrganizationWide).
    is_organization_wide: bool,
    /// The project placements the scan carried (their project ids).
    placements: Vec<String>,
    /// Placements withheld because the viewer cannot read the project.
    hidden_placement_count: i64,
    last_activity_at: Option<String>,
    project_id: Option<String>,
}
/// The stored workflows row (the paint layer derives the display
/// stamp — the relative last-activity label — without touching the
/// parser).
#[derive(Clone)]
struct WorkflowRow {
    id: String,
    name: String,
    description: Option<String>,
    inputs: Option<String>,
    outputs: Option<String>,
    workflow_class: Option<String>,
    is_archived: bool,
    is_admin: bool,
    is_owner: bool,
    has_released_version: bool,
    is_nomic: bool,
    is_organization_wide: bool,
    placements: Vec<String>,
    hidden_placement_count: i64,
    /// The computed relative stamp ("1m"-style), set at adopt time.
    last_activity: Option<String>,
    last_activity_at: Option<String>,
    project_id: Option<String>,
}
impl WorkflowRow {
    /// Whether anyone beyond the workflow's collaborators can find and
    /// run it (React's isWorkflowPlaced — organization-wide counts).
    fn is_placed(&self) -> bool {
        self.is_organization_wide || !self.placements.is_empty() || self.hidden_placement_count > 0
    }
}
/// Parse the scanned workflows-page array (a bare JSON array — the
/// bridge already unwrapped the named `workflows` prop). Rows without
/// an id or a name are skipped; a non-array envelope is rejected
/// wholesale (adopting nothing).
fn parse_workflows_page_data(json: &str) -> Result<Vec<ParsedWorkflow>, String> {
    let value: Value =
        serde_json::from_str(json).map_err(|err| format!("invalid workflows envelope: {err}"))?;
    let rows = value
        .as_array()
        .ok_or_else(|| "workflows page data is not an array".to_string())?;
    let mut workflows: Vec<ParsedWorkflow> = Vec::with_capacity(rows.len());
    for row in rows {
        let Some(id) = row.get("id").and_then(Value::as_str).map(str::trim) else {
            continue;
        };
        if id.is_empty() {
            continue;
        }
        let Some(name) = row.get("name").and_then(Value::as_str).map(str::trim) else {
            continue;
        };
        if name.is_empty() {
            continue;
        }
        workflows.push(ParsedWorkflow {
            id: id.to_string(),
            name: name.to_string(),
            description: row
                .get("description")
                .and_then(Value::as_str)
                .map(str::to_string),
            inputs: row
                .get("inputs")
                .and_then(Value::as_str)
                .map(str::to_string),
            outputs: row
                .get("outputs")
                .and_then(Value::as_str)
                .map(str::to_string),
            workflow_class: row
                .get("workflowClass")
                .and_then(Value::as_str)
                .map(str::to_string),
            is_archived: row
                .get("isArchived")
                .and_then(Value::as_bool)
                .unwrap_or(false),
            is_admin: row.get("isAdmin").and_then(Value::as_bool).unwrap_or(false),
            is_owner: row.get("isOwner").and_then(Value::as_bool).unwrap_or(false),
            has_released_version: row
                .get("hasReleasedVersion")
                .and_then(Value::as_bool)
                .unwrap_or(false),
            is_nomic: row.get("isNomic").and_then(Value::as_bool).unwrap_or(false),
            is_organization_wide: row
                .get("isOrganizationWide")
                .and_then(Value::as_bool)
                .unwrap_or(false),
            placements: row
                .get("placements")
                .and_then(Value::as_array)
                .map(|rows| {
                    rows.iter()
                        .filter_map(|placement| {
                            // The bridge's normalized shape is a bare
                            // project id; a raw {projectId} object is
                            // tolerated too (the React DTO's own
                            // placement shape).
                            if let Some(id) = placement.as_str() {
                                return Some(id.to_string());
                            }
                            placement
                                .get("projectId")
                                .and_then(Value::as_str)
                                .map(str::to_string)
                        })
                        .collect()
                })
                .unwrap_or_default(),
            hidden_placement_count: row
                .get("hiddenPlacementCount")
                .and_then(Value::as_i64)
                .unwrap_or(0),
            last_activity_at: row
                .get("lastActivityAt")
                .and_then(Value::as_str)
                .map(str::to_string),
            project_id: row
                .get("projectId")
                .and_then(Value::as_str)
                .map(str::to_string),
        });
    }
    Ok(workflows)
}
// ── Settings parity: the /settings pages (LPM-14; React is the spec) ────────
//
// The personal settings surfaces: the secondary-nav rail (React's
// settings-nav groups) plus each page's content in the main column. The
// data rides the page scans the invoker serves (the drive-next LPM-14
// suite): getNomicSettingsOverview / getNomicNotificationPreferences /
// getNomicOnboardingSettings / getNomicMcpCatalog / getNomicIntegrationsPage
// / getNomicUsagePage; the write lanes invoke setEmailPreference /
// setGettingStartedEnabled / resetGettingStartedProgress. No Figma frame
// inventory exists for these screens — the geometry is React-derived (the
// /workflows and /search precedents), documented per screen below.

/// The settings pages the shell carries (React's route family under
/// /settings). The carried set is the pages whose data rides the page
/// scans: General's identity rides the client auth provider (no scan),
/// Nomic MCP the hosted-OAuth gate, Billing the sandbox branch — all
/// follow-ups, and the rail lists the acting items only.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(crate) enum SettingsPage {
    Overview,
    General,
    Notifications,
    Onboarding,
    Integrations,
    Mcps,
    Usage,
}

impl SettingsPage {
    pub(crate) fn slug(self) -> &'static str {
        match self {
            Self::Overview => "overview",
            Self::General => "general",
            Self::Notifications => "notifications",
            Self::Onboarding => "onboarding",
            Self::Integrations => "integrations",
            Self::Mcps => "mcps",
            Self::Usage => "usage",
        }
    }

    fn label(self) -> &'static str {
        match self {
            Self::Overview => "Overview",
            Self::General => "General",
            Self::Notifications => "Notifications",
            Self::Onboarding => "Onboarding",
            Self::Integrations => "Integrations",
            Self::Mcps => "MCPs",
            Self::Usage => "Usage",
        }
    }
}

/// The overview page's account card (the scanned props; the avatar image
/// rides the icon lane — the interim paints the initial chip).
#[derive(Clone, Debug, Default)]
struct SettingsAccount {
    name: Option<String>,
    email: Option<String>,
    account_label: Option<String>,
    badge: Option<String>,
}

/// The raw allowance the scans pass through (the shapes describeAllowance
/// words: memberCap / uncapped / selfServe). The cents fields carry the
/// shape's own names — memberCap spends `spentCents` against `limitCents`,
/// selfServe uses `usedCents` against `grantedCents` — unified here so the
/// painter's one describe reads the right pair.
#[derive(Clone, Debug)]
struct SettingsAllowance {
    kind: String,
    used_cents: Option<f64>,
    limit_cents: Option<f64>,
    plan: Option<String>,
    period: Option<String>,
    on_demand_cents: Option<f64>,
}

/// The overview usage card (the scanned insights + the allowance).
#[derive(Clone, Debug)]
struct SettingsOverviewUsage {
    total_usd: f64,
    previous_total_usd: f64,
    session_usd: f64,
    days: u32,
    daily: Vec<(String, f64)>,
    sources: Vec<SettingsUsageSource>,
    allowance: Option<SettingsAllowance>,
}

/// One top-spend source row (React's breakdowns.source slice).
#[derive(Clone, Debug)]
struct SettingsUsageSource {
    label: Option<String>,
    cost_usd: f64,
}

/// The overview page's six cards (the connections card's rows stay raw —
/// the member policy's derivations ride the painter).
#[derive(Clone, Debug)]
struct SettingsOverview {
    account: SettingsAccount,
    usage: Option<SettingsOverviewUsage>,
    getting_started: Option<(u32, u32)>,
    notifications_card: Option<(u32, u32)>,
    integrations: Option<Vec<(String, bool)>>,
    mcp_plugins: Vec<Value>,
}

/// One notifications-page preference row (the scan's raw pass-through; the
/// shell's bounds drop rows outside the schema's groups).
#[derive(Clone, Debug, PartialEq)]
struct SettingsNotificationPref {
    group: String,
    enabled: bool,
}

/// The General page's account identity row (the /api/docs-session lane the
/// bridge feeds — React's ProfileCard rides the client auth context, whose
/// shell equivalent is the greeting lane's own endpoint). Empty strings
/// stay absent (React's fullName trim; a missing name promotes the email
/// to the title line).
#[derive(Clone, Debug, Default, PartialEq)]
struct SettingsProfile {
    name: Option<String>,
    email: Option<String>,
}

/// The onboarding page's settings (the card's full shape).
#[derive(Clone, Debug)]
struct SettingsOnboarding {
    enabled: bool,
    is_complete: bool,
    completed_count: u32,
    total_tasks: u32,
}

/// The integrations page's branch: the org render's per-service rows or
/// the sandbox upsell's marker.
#[derive(Clone, Debug)]
struct SettingsIntegrations {
    sandbox: bool,
    rows: Vec<(Option<String>, Vec<Value>)>,
}

/// The usage page's scanned window (the range shell's range plus the
/// summary tiles' allowance/insights/sessionCount and the spend
/// breakdowns the breakdown card renders).
#[derive(Clone, Debug)]
struct SettingsUsage {
    preset: Option<String>,
    from: Option<String>,
    to: Option<String>,
    days: u32,
    allowance: Option<SettingsAllowance>,
    total_usd: f64,
    previous_total_usd: f64,
    session_usd: f64,
    daily: Vec<(String, f64)>,
    session_count: u32,
    breakdowns: Vec<(String, Vec<SettingsUsageSource>)>,
}

/// React's fixed email groups (emailPreferenceGroupSchema.options) with
/// the card's own copy (email-preferences-card.tsx GROUP_COPY).
const SETTINGS_EMAIL_GROUPS: [(&str, &str, &str); 3] = [
    (
        "requestsToReview",
        "Requests to review",
        "Someone asks you to approve a spend limit, top-up, or access.",
    ),
    ("projects", "Projects", "You are added to a project."),
    (
        "workflows",
        "Workflows",
        "You are added to a workflow or become its owner.",
    ),
];

/// The usage page's preset chips (React's USAGE_RANGE_PRESET_OPTIONS; the
/// custom calendar range rides the date-picker lane — a follow-up).
const SETTINGS_USAGE_PRESETS: [&str; 3] = ["7d", "30d", "90d"];

/// The overlay z-band the settings pages paint in (Z_OVERLAY + 400..: the
/// pages sit above the /search band like every later screen slice).
const SETTINGS_Z_BASE: i64 = 400;

/// The layout frame (React-derived, documented): the settings layout's
/// `p-5` (20px) inside the main column, the rail's `lg:w-[234px]`
/// (secondaryNavColumnClassName), the flex gap-6 (24px) between the rail
/// and the content, the content's right inset mirroring the left pad.
const SETTINGS_RAIL_X: f64 = 296.0;
const SETTINGS_RAIL_W: f64 = 234.0;
const SETTINGS_RAIL_Y: f64 = 116.0;
const SETTINGS_CONTENT_X: f64 = 554.0;
const SETTINGS_CONTENT_RIGHT: f64 = 1876.0;
/// The rail's rows (secondaryNavItemClassName: h-7) and the group blocks
/// (label text-xs, the group's gap-1, the groups' gap-4).
const SETTINGS_NAV_ROW_H: f64 = 28.0;
const SETTINGS_GROUP_LABEL_H: f64 = 16.0;
const SETTINGS_GROUP_INNER_GAP: f64 = 4.0;
const SETTINGS_GROUP_GAP: f64 = 16.0;
/// The page's title block (PageTitle: title text-lg font-semibold, the
/// description text-sm muted) and where the cards start (the space-y-6).
const SETTINGS_TITLE_Y: f64 = 116.0;
const SETTINGS_DESC_Y: f64 = 142.0;
const SETTINGS_PAGE_TOP: f64 = 180.0;
const SETTINGS_CARD_RADIUS: f64 = 12.0;
const SETTINGS_CARD_PAD: f64 = 20.0;
/// The overview grid (lg:grid-cols-2 gap-4: the 16px gap rides the right
/// column's fixed start at 1223).
const SETTINGS_COL_W: f64 = 653.0;
const SETTINGS_OVERVIEW_COL_X: f64 = 1223.0;
/// The painted switches (React's Switch: w-9 h-5, the knob the rest).
const SETTINGS_SWITCH_W: f64 = 36.0;
const SETTINGS_SWITCH_H: f64 = 20.0;
/// The mcp rows' cap (the connections card's MAX_MCP_ROWS).
const SETTINGS_MAX_MCP_ROWS: usize = 5;
/// The sparkline's capacity (the 30d window; the scan's array caps here).
const SETTINGS_SPARKLINE_CAP: usize = 62;

/// The rail layout's shared shape (the group labels' y positions and each
/// item's painted tap rect — one geometry for the paint and the dispatch).
type SettingsNavLayout = (
    Vec<(&'static str, f64)>,
    Vec<(SettingsPage, f64, f64, f64, f64)>,
);

impl AppInteractions {
    /// Open the settings area the way React mounts /settings: the Overview
    /// page, a fresh view state (no confirmation open). Destinations
    /// exclusive like every screen: entering leaves the other screens (the
    /// React navigation rule in both directions).
    fn enter_settings_screen(&mut self) {
        if self.settings_screen {
            return;
        }
        self.settings_screen = true;
        self.settings_page = SettingsPage::Overview;
        self.settings_reset_confirm = false;
        self.settings_theme_menu = false;
        self.focus = false;
        self.caret_on = false;
        self.leave_workflows_screen();
        self.leave_search_screen();
        self.tags_screen = false;
        self.tag_detail = None;
        self.selected_tag = None;
        self.projects_screen = false;
        self.project_detail = None;
        self.selected_project = None;
        self.drive_screen = false;
        self.drive_nav = None;
        self.drive_file = None;
        self.drive_row_menu = None;
        self.drive_rename = None;
        self.drive_rename_committed = None;
        self.move_picker = None;
        self.move_root_menu = None;
        self.move_create_committed = None;
        self.share_panel = None;
        self.drive_header_menu = None;
        self.drive_create_draft = None;
        self.drive_create_committed = None;
        self.drive_selected.clear();
        self.drive_last_selected_index = None;
        self.drive_bar_confirm = None;
    }

    /// Leave the settings area (React's navigation away unmounts the
    /// pages; the scans' data stays cached like the tags list — a return
    /// shows the cached page and the bridge refetches on the open).
    fn leave_settings_screen(&mut self) {
        if !self.settings_screen {
            return;
        }
        self.settings_screen = false;
        self.settings_reset_confirm = false;
        self.settings_theme_menu = false;
    }

    /// The rail's page switch (React's navigation to the route): a fresh
    /// view state per page, the bridge refetches the page's scan on the
    /// published change. A no-op on the open page.
    fn select_settings_page(&mut self, page: SettingsPage) {
        if !self.settings_screen || self.settings_page == page {
            return;
        }
        self.settings_page = page;
        self.settings_reset_confirm = false;
        self.settings_theme_menu = false;
        self.settings_usage_breakdown = None;
        self.last_action = format!("settings-page:{}", page.slug());
    }

    /// Flip one email preference (React's Switch onCheckedChange with the
    /// card's useOptimistic: the flip paints immediately, the one-shot
    /// observable drives the action, the refetch's truth lands after).
    /// Rows outside the schema's groups never toggle (the shell's bounds).
    fn toggle_settings_notification(&mut self, group: &str) -> bool {
        if !self.settings_screen || self.settings_page != SettingsPage::Notifications {
            return false;
        }
        if !SETTINGS_EMAIL_GROUPS
            .iter()
            .any(|(known, _, _)| *known == group)
        {
            return false;
        }
        let Some(prefs) = self.settings_notifications.as_mut() else {
            return false;
        };
        let Some(row) = prefs.iter_mut().find(|row| row.group == group) else {
            return false;
        };
        row.enabled = !row.enabled;
        let enabled = row.enabled;
        self.settings_seq += 1;
        self.settings_email_committed = Some((group.to_string(), enabled));
        self.last_action = format!("settings-email:{group}:{enabled}");
        true
    }

    /// The reset confirmation's open state (React's ConfirmationDialog).
    fn set_settings_reset_confirm(&mut self, open: bool) -> bool {
        if !self.settings_screen || self.settings_page != SettingsPage::Onboarding {
            return false;
        }
        if self.settings_reset_confirm == open {
            return false;
        }
        self.settings_reset_confirm = open;
        self.last_action = if open {
            "settings-reset-open".to_string()
        } else {
            "settings-reset-cancel".to_string()
        };
        true
    }

    /// The confirmed reset (React's dialog's Reset): the one-shot
    /// observable drives resetGettingStartedProgress; the refetch's
    /// truth lands after (the optimistic zero paints when the adopt
    /// consumes the observable).
    fn commit_settings_onboarding_reset(&mut self) -> bool {
        if !self.settings_screen
            || self.settings_page != SettingsPage::Onboarding
            || !self.settings_reset_confirm
        {
            return false;
        }
        self.settings_reset_confirm = false;
        self.settings_seq += 1;
        self.settings_onboarding_reset_committed = Some(self.settings_seq);
        if let Some(onboarding) = self.settings_onboarding.as_mut() {
            onboarding.completed_count = 0;
        }
        self.last_action = "settings-reset-commit".to_string();
        true
    }

    /// The theme select's pick (React's Select onValueChange): the state
    /// adopts, the menu closes, and the observable carries the value the
    /// bridge's localStorage writer binds. The current value's pick closes
    /// without a republish (React's Select only fires on a change).
    fn pick_settings_theme(&mut self, value: &str) -> bool {
        if !self.settings_screen || self.settings_page != SettingsPage::General {
            return false;
        }
        if !SETTINGS_THEME_OPTIONS.contains(&value) {
            return false;
        }
        self.settings_theme_menu = false;
        if self.settings_theme.as_deref() == Some(value) {
            return true;
        }
        self.settings_theme = Some(value.to_string());
        self.last_action = format!("settings-theme:{value}");
        true
    }

    /// The guide sidebar's switch (React's Switch onCheckedChange): the
    /// state flips and the observable carries it — the same localStorage
    /// key the General page's switch binds (one setting, two rows).
    fn toggle_settings_guide_sidebar(&mut self) -> bool {
        if !self.settings_screen {
            return false;
        }
        let shown = !self.settings_guide_sidebar.unwrap_or(true);
        self.settings_guide_sidebar = Some(shown);
        self.last_action = format!("settings-guide-sidebar:{shown}");
        true
    }

    /// The usage page's preset chip (React's QuickSelectButtonGroup → the
    /// URL's ?range=; the shell publishes the preset and the bridge
    /// refetches the scan with it).
    fn set_settings_usage_preset(&mut self, preset: &str) -> bool {
        if !self.settings_screen || self.settings_page != SettingsPage::Usage {
            return false;
        }
        if !SETTINGS_USAGE_PRESETS.contains(&preset) {
            return false;
        }
        let current = self
            .settings_usage
            .as_ref()
            .and_then(|usage| usage.preset.clone())
            .unwrap_or_else(|| "30d".to_string());
        if current == preset {
            return false;
        }
        if let Some(usage) = self.settings_usage.as_mut() {
            usage.preset = Some(preset.to_string());
        }
        self.last_action = format!("settings-usage-preset:{preset}");
        true
    }

    /// The breakdown card's slice-family switch (React's local select).
    fn select_settings_usage_breakdown(&mut self, key: &str) -> bool {
        if !self.settings_screen || self.settings_page != SettingsPage::Usage {
            return false;
        }
        if !matches!(key, "source" | "workflow" | "project" | "model") {
            return false;
        }
        let current = self
            .settings_usage_breakdown
            .clone()
            .unwrap_or_else(|| "source".to_string());
        if current == key {
            return false;
        }
        self.settings_usage_breakdown = Some(key.to_string());
        self.last_action = format!("settings-usage-breakdown:{key}");
        true
    }

    /// The portable core behind `apply_settings_overview` (String errors),
    /// the native tests' entry.
    pub fn apply_settings_overview_native(&mut self, json: &str) -> Result<u32, String> {
        self.apply_settings_overview_core(json)
    }

    fn apply_settings_overview_core(&mut self, json: &str) -> Result<u32, String> {
        let value: Value =
            serde_json::from_str(json).map_err(|err| format!("settings overview: {err}"))?;
        let account_value = value
            .get("account")
            .ok_or_else(|| "settings overview: no account card".to_string())?;
        let account = SettingsAccount {
            name: string_prop(account_value, "name"),
            email: string_prop(account_value, "email"),
            account_label: string_prop(account_value, "accountLabel"),
            badge: string_prop(account_value, "badge"),
        };
        let usage = value.get("usageCard").and_then(parse_settings_usage_card);
        let getting_started = value.get("gettingStarted").and_then(|card| {
            Some((
                u32_prop(card, "completedCount")?,
                u32_prop(card, "totalTasks")?,
            ))
        });
        let notifications_card = value.get("notificationsCard").and_then(|card| {
            Some((
                u32_prop(card, "enabledCount")?,
                u32_prop(card, "totalCount")?,
            ))
        });
        let (integrations, mcp_plugins) = match value.get("connections") {
            Some(connections) => {
                let integrations = connections.get("integrations").and_then(|rows| {
                    rows.as_array().map(|rows| {
                        rows.iter()
                            .filter_map(|row| {
                                Some((
                                    row.get("service")?.as_str()?.to_string(),
                                    row.get("needsReauth").and_then(Value::as_bool)?,
                                ))
                            })
                            .collect::<Vec<_>>()
                    })
                });
                let mcp_plugins = connections
                    .get("mcpPlugins")
                    .and_then(Value::as_array)
                    .map(|rows| rows.to_vec())
                    .unwrap_or_default();
                (integrations, mcp_plugins)
            }
            None => (None, Vec::new()),
        };
        self.settings_overview = Some(SettingsOverview {
            account,
            usage,
            getting_started,
            notifications_card,
            integrations,
            mcp_plugins,
        });
        Ok(1)
    }

    pub fn apply_settings_notifications_native(&mut self, json: &str) -> Result<u32, String> {
        self.apply_settings_notifications_core(json)
    }

    fn apply_settings_notifications_core(&mut self, json: &str) -> Result<u32, String> {
        let value: Value =
            serde_json::from_str(json).map_err(|err| format!("settings notifications: {err}"))?;
        let rows = value
            .as_array()
            .ok_or_else(|| "settings notifications: not a list".to_string())?;
        let prefs: Vec<SettingsNotificationPref> = rows
            .iter()
            .filter_map(|row| {
                Some(SettingsNotificationPref {
                    group: row.get("group")?.as_str()?.to_string(),
                    enabled: row.get("enabled").and_then(Value::as_bool).unwrap_or(false),
                })
            })
            .collect();
        let count = prefs.len() as u32;
        self.settings_notifications = Some(prefs);
        Ok(count)
    }

    pub fn apply_settings_onboarding_native(&mut self, json: &str) -> Result<u32, String> {
        self.apply_settings_onboarding_core(json)
    }

    fn apply_settings_onboarding_core(&mut self, json: &str) -> Result<u32, String> {
        let value: Value =
            serde_json::from_str(json).map_err(|err| format!("settings onboarding: {err}"))?;
        self.settings_onboarding = Some(SettingsOnboarding {
            enabled: value
                .get("enabled")
                .and_then(Value::as_bool)
                .unwrap_or(false),
            is_complete: value
                .get("isComplete")
                .and_then(Value::as_bool)
                .unwrap_or(false),
            completed_count: u32_prop(&value, "completedCount").unwrap_or(0),
            total_tasks: u32_prop(&value, "totalTasks").unwrap_or(0),
        });
        Ok(1)
    }

    pub fn apply_settings_mcp_catalog_native(&mut self, json: &str) -> Result<u32, String> {
        self.apply_settings_mcp_catalog_core(json)
    }

    fn apply_settings_mcp_catalog_core(&mut self, json: &str) -> Result<u32, String> {
        let value: Value =
            serde_json::from_str(json).map_err(|err| format!("settings mcp: {err}"))?;
        let rows = value
            .as_array()
            .ok_or_else(|| "settings mcp: not a list".to_string())?
            .to_vec();
        let count = rows.len() as u32;
        self.settings_mcp_plugins = Some(rows);
        Ok(count)
    }

    pub fn apply_settings_integrations_native(&mut self, json: &str) -> Result<u32, String> {
        self.apply_settings_integrations_core(json)
    }

    fn apply_settings_integrations_core(&mut self, json: &str) -> Result<u32, String> {
        let value: Value =
            serde_json::from_str(json).map_err(|err| format!("settings integrations: {err}"))?;
        let sandbox = value.get("mode").and_then(Value::as_str) == Some("sandbox");
        let rows = value
            .get("integrations")
            .and_then(Value::as_array)
            .map(|rows| {
                rows.iter()
                    .map(|row| {
                        (
                            string_prop(row, "service"),
                            row.get("userIntegrations")
                                .and_then(Value::as_array)
                                .map(|rows| rows.to_vec())
                                .unwrap_or_default(),
                        )
                    })
                    .collect::<Vec<_>>()
            })
            .unwrap_or_default();
        let count = rows.len() as u32;
        self.settings_integrations = Some(SettingsIntegrations { sandbox, rows });
        Ok(count)
    }

    pub fn apply_settings_usage_native(&mut self, json: &str) -> Result<u32, String> {
        self.apply_settings_usage_core(json)
    }

    /// The portable core behind `set_settings_theme` (String errors),
    /// the native tests' entry.
    pub fn set_settings_theme_native(&mut self, theme: &str) -> Result<(), String> {
        self.set_settings_theme_core(theme)
    }

    fn set_settings_theme_core(&mut self, theme: &str) -> Result<(), String> {
        if !SETTINGS_THEME_OPTIONS.contains(&theme) {
            return Err("settings theme: unknown value".to_string());
        }
        self.settings_theme = Some(theme.to_string());
        Ok(())
    }

    fn apply_settings_usage_core(&mut self, json: &str) -> Result<u32, String> {
        let value: Value =
            serde_json::from_str(json).map_err(|err| format!("settings usage: {err}"))?;
        let range = value
            .get("range")
            .ok_or_else(|| "settings usage: no range".to_string())?;
        let insights_raw = value.get("insights");
        let (total_usd, previous_total_usd, session_usd, daily) = match insights_raw {
            Some(insights) => (
                f64_prop(insights, "totalUsd").unwrap_or(0.0),
                f64_prop(insights, "previousTotalUsd").unwrap_or(0.0),
                f64_prop(insights, "sessionUsd").unwrap_or(0.0),
                parse_daily_points(insights),
            ),
            None => (0.0, 0.0, 0.0, Vec::new()),
        };
        self.settings_usage = Some(SettingsUsage {
            preset: string_prop(range, "preset"),
            from: string_prop(range, "from"),
            to: string_prop(range, "to"),
            days: u32_prop(range, "days").unwrap_or(30),
            allowance: value.get("allowance").and_then(parse_settings_allowance),
            total_usd,
            previous_total_usd,
            session_usd,
            daily,
            session_count: u32_prop(&value, "sessionCount").unwrap_or(0),
            breakdowns: ["source", "workflow", "project", "model"]
                .iter()
                .filter_map(|key| {
                    let slices = insights_raw
                        .and_then(|insights| insights.get("breakdowns"))?
                        .get(*key)?
                        .as_array()?
                        .iter()
                        .map(|row| SettingsUsageSource {
                            label: string_prop(row, "label"),
                            cost_usd: f64_prop(row, "costUsd").unwrap_or(0.0),
                        })
                        .collect::<Vec<_>>();
                    Some(((*key).to_string(), slices))
                })
                .collect(),
        });
        Ok(1)
    }
}

/// One string prop out of a scanned object (absent stays absent).
fn string_prop(value: &Value, key: &str) -> Option<String> {
    value.get(key).and_then(Value::as_str).map(str::to_string)
}

fn f64_prop(value: &Value, key: &str) -> Option<f64> {
    value.get(key).and_then(Value::as_f64)
}

fn u32_prop(value: &Value, key: &str) -> Option<u32> {
    value
        .get(key)
        .and_then(Value::as_f64)
        .map(|count| count.max(0.0) as u32)
}

/// The insights' daily points (the [{date, count}] rows, capped at the
/// sparkline's window).
fn parse_daily_points(insights: &Value) -> Vec<(String, f64)> {
    insights
        .get("daily")
        .and_then(Value::as_array)
        .map(|rows| {
            rows.iter()
                .map(|row| {
                    (
                        string_prop(row, "date").unwrap_or_default(),
                        f64_prop(row, "count").unwrap_or(0.0),
                    )
                })
                .take(SETTINGS_SPARKLINE_CAP)
                .collect()
        })
        .unwrap_or_default()
}

/// The scanned allowance's shape (the raw kinds; unknown kinds drop —
/// describeAllowance's unhandled arm is a React panic, the shell's
/// fail-soft drops the meter instead).
fn parse_settings_allowance(value: &Value) -> Option<SettingsAllowance> {
    let kind = value.get("kind")?.as_str()?.to_string();
    if !matches!(kind.as_str(), "memberCap" | "uncapped" | "selfServe") {
        return None;
    }
    Some(SettingsAllowance {
        kind,
        used_cents: f64_prop(value, "usedCents").or_else(|| f64_prop(value, "spentCents")),
        limit_cents: f64_prop(value, "limitCents").or_else(|| f64_prop(value, "grantedCents")),
        plan: string_prop(value, "plan"),
        period: string_prop(value, "period"),
        on_demand_cents: f64_prop(value, "onDemandCents"),
    })
}

/// The overview's usageCard shape (a null/absent card stays absent — the
/// page renders the card only when the insights exist).
fn parse_settings_usage_card(value: &Value) -> Option<SettingsOverviewUsage> {
    if !value.is_object() {
        return None;
    }
    Some(SettingsOverviewUsage {
        total_usd: f64_prop(value, "totalUsd").unwrap_or(0.0),
        previous_total_usd: f64_prop(value, "previousTotalUsd").unwrap_or(0.0),
        session_usd: f64_prop(value, "sessionUsd").unwrap_or(0.0),
        days: u32_prop(value, "days").unwrap_or(30),
        daily: parse_daily_points(value),
        sources: value
            .get("sources")
            .and_then(Value::as_array)
            .map(|rows| {
                rows.iter()
                    .map(|row| SettingsUsageSource {
                        label: string_prop(row, "label"),
                        cost_usd: f64_prop(row, "costUsd").unwrap_or(0.0),
                    })
                    .collect()
            })
            .unwrap_or_default(),
        allowance: value.get("allowance").and_then(parse_settings_allowance),
    })
}

impl AppInteractions {
    /// The settings pages' published state (the ui_state's "settings"
    /// key): the page, the rail's tap rects, the pages' scanned data, and
    /// the write lanes' one-shot observables.
    fn settings_state_json(&mut self) -> Value {
        let nav = self
            .settings_nav_layout()
            .1
            .iter()
            .map(|(page, x, y, w, h)| {
                json!({
                    "slug": page.slug(),
                    "label": page.label(),
                    "x": x,
                    "y": y,
                    "width": w,
                    "height": h,
                })
            })
            .collect::<Vec<_>>();
        let overview = self.settings_overview.as_ref().map(|overview| {
            let mut card = json!({
                "account": {
                    "name": overview.account.name,
                    "email": overview.account.email,
                    "accountLabel": overview.account.account_label,
                    "badge": overview.account.badge,
                },
                "gettingStarted": match overview.getting_started {
                    Some((completed, total)) => json!({
                        "completedCount": completed,
                        "totalTasks": total,
                    }),
                    None => Value::Null,
                },
                "notificationsCard": match overview.notifications_card {
                    Some((enabled, total)) => json!({
                        "enabledCount": enabled,
                        "totalCount": total,
                    }),
                    None => Value::Null,
                },
            });
            if let Some(usage) = &overview.usage {
                card["usageCard"] = json!({
                    "totalUsd": usage.total_usd,
                    "previousTotalUsd": usage.previous_total_usd,
                    "sessionUsd": usage.session_usd,
                    "days": usage.days,
                    "daily": usage
                        .daily
                        .iter()
                        .map(|(date, count)| json!({"date": date, "count": count}))
                        .collect::<Vec<_>>(),
                    "sources": usage
                        .sources
                        .iter()
                        .map(|source| {
                            json!({"label": source.label, "costUsd": source.cost_usd})
                        })
                        .collect::<Vec<_>>(),
                    "allowance": settings_allowance_json(usage.allowance.as_ref()),
                });
            }
            let mcps = settings_available_mcps(&overview.mcp_plugins);
            let broken = overview
                .integrations
                .as_ref()
                .map(|rows| rows.iter().filter(|(_, needs)| *needs).count())
                .unwrap_or(0)
                + mcps.iter().filter(|row| row.auth == "reconnect").count();
            card["connections"] = json!({
                "integrations": match &overview.integrations {
                    Some(rows) => Value::from(
                        rows.iter()
                            .map(|(service, needs_reauth)| {
                                json!({"service": service, "needsReauth": needs_reauth})
                            })
                            .collect::<Vec<_>>(),
                    ),
                    None => Value::Null,
                },
                "mcps": mcps
                    .iter()
                    .map(|row| {
                        json!({
                            "slug": row.slug,
                            "name": row.name,
                            "auth": row.auth,
                            "needsConnection": row.needs_connection,
                        })
                    })
                    .collect::<Vec<_>>(),
                "broken": broken,
            });
            card
        });
        json!({
            "page": self.settings_page.slug(),
            "nav": nav,
            "overview": overview,
            "notifications": self.settings_notifications.as_ref().map(|rows| {
                rows.iter()
                    .map(|row| json!({"group": row.group, "enabled": row.enabled}))
                    .collect::<Vec<_>>()
            }),
            "onboarding": self.settings_onboarding.as_ref().map(|onboarding| {
                json!({
                    "enabled": onboarding.enabled,
                    "isComplete": onboarding.is_complete,
                    "completedCount": onboarding.completed_count,
                    "totalTasks": onboarding.total_tasks,
                })
            }),
            "resetConfirm": self.settings_reset_confirm,
            "integrations": self.settings_integrations.as_ref().map(|page| {
                json!({
                    "mode": if page.sandbox { "sandbox" } else { "org" },
                    "integrations": page
                        .rows
                        .iter()
                        .map(|(service, rows)| {
                            json!({"service": service, "userIntegrations": rows})
                        })
                        .collect::<Vec<_>>(),
                })
            }),
            "mcpPlugins": self.settings_mcp_plugins.clone().unwrap_or_default(),
            "usage": self.settings_usage.as_ref().map(|usage| {
                json!({
                    "preset": usage.preset,
                    "from": usage.from,
                    "to": usage.to,
                    "days": usage.days,
                    "allowance": settings_allowance_json(usage.allowance.as_ref()),
                    "totalUsd": usage.total_usd,
                    "previousTotalUsd": usage.previous_total_usd,
                    "sessionUsd": usage.session_usd,
                    "daily": usage
                        .daily
                        .iter()
                        .map(|(date, count)| json!({"date": date, "count": count}))
                        .collect::<Vec<_>>(),
                    "sessionCount": usage.session_count,
                })
            }),
            "emailCommitted": match &self.settings_email_committed {
                Some((group, enabled)) => json!({"group": group, "enabled": enabled}),
                None => Value::Null,
            },
            "onboardingResetCommitted": match self.settings_onboarding_reset_committed {
                Some(seq) => json!({ "seq": seq }),
                None => Value::Null,
            },
            "guideOpenCommitted": match self.settings_guide_open_committed {
                Some(seq) => json!({ "seq": seq }),
                None => Value::Null,
            },
            "profile": self.settings_profile.as_ref().map(|profile| {
                json!({
                    "name": profile.name,
                    "email": profile.email,
                })
            }),
            "theme": self
                .settings_theme
                .clone()
                .unwrap_or_else(|| "system".to_string()),
            "guideSidebar": self.settings_guide_sidebar.unwrap_or(true),
            "themeMenu": self.settings_theme_menu,
        })
    }

    /// The rail's layout (React's visibleGroups with the carried pages:
    /// Account [Overview, Notifications, Onboarding], Connections
    /// [Integrations, MCPs], and the lone Usage item — a lone item names
    /// its group, React's own rule). One geometry both the paint and the
    /// tap dispatch read, so the two can never drift: the group labels'
    /// y positions and each item's painted tap rect.
    fn settings_nav_layout(&self) -> SettingsNavLayout {
        let groups: [(&str, &[SettingsPage]); 3] = [
            (
                "Account",
                &[
                    SettingsPage::Overview,
                    SettingsPage::General,
                    SettingsPage::Notifications,
                    SettingsPage::Onboarding,
                ],
            ),
            (
                "Connections",
                &[SettingsPage::Integrations, SettingsPage::Mcps],
            ),
            ("Usage", &[SettingsPage::Usage]),
        ];
        let mut labels = Vec::new();
        let mut items = Vec::new();
        let mut y = SETTINGS_RAIL_Y;
        for (group, pages) in groups {
            labels.push((group, y));
            // The group label (text-xs) then the items (h-7, gap-px).
            y += SETTINGS_GROUP_LABEL_H + SETTINGS_GROUP_INNER_GAP;
            for (index, page) in pages.iter().enumerate() {
                if index > 0 {
                    y += 1.0;
                }
                items.push((
                    *page,
                    SETTINGS_RAIL_X,
                    y,
                    SETTINGS_RAIL_W,
                    SETTINGS_NAV_ROW_H,
                ));
                y += SETTINGS_NAV_ROW_H;
            }
            y += SETTINGS_GROUP_GAP;
        }
        (labels, items)
    }

    /// The rail item under the point (the painted geometry's own rule).
    fn settings_nav_page_at(&self, x: f64, y: f64) -> Option<SettingsPage> {
        self.settings_nav_layout()
            .1
            .into_iter()
            .find(|(_, ix, iy, iw, ih)| x >= *ix && x <= ix + iw && y >= *iy && y <= iy + ih)
            .map(|(page, _, _, _, _)| page)
    }

    /// The settings pages' tap regions (the search dispatch's contract:
    /// Some while the screen owns the main column — an affordance hit
    /// dispatches, any other covered tap swallows; None lets the shell's
    /// own controls keep working, React's sidebar persists).
    fn dispatch_settings_tap(&mut self, x: f64, y: f64) -> Option<TapOutcome> {
        if !self.settings_screen || self.spec.name != "desktop" {
            return None;
        }
        // The reset confirmation is a modal: its buttons route first, an
        // outside tap closes it (the house dialogs' dismissal rule).
        if self.settings_reset_confirm {
            if let Some(label) = self.settings_confirm_button_at(x, y) {
                if label == "Reset" {
                    self.commit_settings_onboarding_reset();
                } else {
                    self.set_settings_reset_confirm(false);
                }
                return Some(self.outcome(1));
            }
            self.set_settings_reset_confirm(false);
            return Some(self.outcome(1));
        }
        // The rail: the page switch (React's route navigation).
        if let Some(page) = self.settings_nav_page_at(x, y) {
            self.select_settings_page(page);
            return Some(self.outcome(1));
        }
        // The page's own affordances (each returns whether it acted).
        let acted = match self.settings_page {
            SettingsPage::Overview => self.dispatch_overview_tap(x, y),
            SettingsPage::General => self.dispatch_general_tap(x, y),
            SettingsPage::Notifications => self.dispatch_notifications_tap(x, y),
            SettingsPage::Onboarding => self.dispatch_onboarding_tap(x, y),
            SettingsPage::Usage => self.dispatch_usage_tap(x, y),
            // The integrations and MCPs pages paint rows and statuses;
            // their connect/reconnect actions ride the integration OAuth
            // flows (external URLs) — a follow-up lane.
            SettingsPage::Integrations | SettingsPage::Mcps => false,
        };
        Some(self.outcome(u32::from(acted)))
    }

    /// The overview page's acting links (React's CardLinks): Details →
    /// the usage page, Continue → the onboarding page, the notifications
    /// card's Manage → the notifications page, the connections card's
    /// Manage → the integrations page and Browse → the MCPs page, and
    /// the account card's Preferences button → the General page
    /// (React's /settings/general).
    fn dispatch_overview_tap(&mut self, x: f64, y: f64) -> bool {
        let hits = |(rx, ry, rw, rh): (f64, f64, f64, f64)| {
            x >= rx && x <= rx + rw && y >= ry && y <= ry + rh
        };
        if self.settings_overview.is_none() {
            return false;
        }
        if hits(settings_overview_preferences_rect()) {
            self.select_settings_page(SettingsPage::General);
            return true;
        }
        if hits(settings_usage_details_rect()) {
            self.select_settings_page(SettingsPage::Usage);
            return true;
        }
        if self
            .settings_overview
            .as_ref()
            .is_some_and(|overview| overview.getting_started.is_some())
            && hits(settings_getting_started_link_rect())
        {
            self.select_settings_page(SettingsPage::Onboarding);
            return true;
        }
        if self
            .settings_overview
            .as_ref()
            .is_some_and(|overview| overview.notifications_card.is_some())
            && hits(settings_notifications_card_link_rect(
                self.settings_overview
                    .as_ref()
                    .is_some_and(|overview| overview.getting_started.is_some()),
            ))
        {
            self.select_settings_page(SettingsPage::Notifications);
            return true;
        }
        if hits(settings_connections_manage_rect()) {
            self.select_settings_page(SettingsPage::Integrations);
            return true;
        }
        if hits(settings_connections_browse_rect()) {
            self.select_settings_page(SettingsPage::Mcps);
            return true;
        }
        false
    }

    /// The General page's affordances (React's ProfileCard and
    /// AppearanceCard): the theme select's trigger and menu, the guide
    /// sidebar's switch, and the Log out ghost.
    fn dispatch_general_tap(&mut self, x: f64, y: f64) -> bool {
        let hits = |(rx, ry, rw, rh): (f64, f64, f64, f64)| {
            x >= rx && x <= rx + rw && y >= ry && y <= ry + rh
        };
        // The open menu owns its area (the house menus' rule): an option
        // pick routes, an outside tap closes (swallowed either way).
        if self.settings_theme_menu {
            if let Some(value) = settings_general_theme_option_at(x, y) {
                return self.pick_settings_theme(value);
            }
            self.settings_theme_menu = false;
            return true;
        }
        if hits(settings_general_theme_trigger_rect()) {
            self.settings_theme_menu = true;
            self.last_action = "settings-theme-menu-open".to_string();
            return true;
        }
        if hits(settings_general_guide_switch_rect()) {
            return self.toggle_settings_guide_sidebar();
        }
        if hits(settings_general_logout_rect()) {
            // The bridge's signOut watcher consumes any action ending
            // "Log out" (the hamburger menu's mapping is the same shape).
            self.last_action = "settings-log-out:Log out".to_string();
            return true;
        }
        false
    }

    /// The notifications page's switches (React's Switch rows; the flip
    /// is optimistic and the observable carries it).
    fn dispatch_notifications_tap(&mut self, x: f64, y: f64) -> bool {
        let Some(index) = self.settings_notification_switch_at(x, y) else {
            return false;
        };
        let Some(prefs) = self.settings_notifications.as_ref() else {
            return false;
        };
        let group = prefs[index].group.clone();
        self.toggle_settings_notification(&group)
    }

    /// The onboarding page's bottom row: the guide sidebar's switch (the
    /// General page's same setting), the Open guide button (React's
    /// handleOpenGuide publishes its one-shot; the bridge ensures the
    /// guide is enabled and opens it), and the Reset progress ghost (the
    /// confirm dialog opens from it; React disables it at zero progress —
    /// the disabled button executes nothing).
    fn dispatch_onboarding_tap(&mut self, x: f64, y: f64) -> bool {
        let hits = |(rx, ry, rw, rh): (f64, f64, f64, f64)| {
            x >= rx && x <= rx + rw && y >= ry && y <= ry + rh
        };
        if hits(settings_onboarding_guide_switch_rect()) {
            return self.toggle_settings_guide_sidebar();
        }
        if hits(settings_onboarding_open_guide_rect()) {
            self.settings_seq += 1;
            self.settings_guide_open_committed = Some(self.settings_seq);
            self.last_action = "settings-open-guide-commit".to_string();
            return true;
        }
        let enabled = self
            .settings_onboarding
            .as_ref()
            .is_some_and(|onboarding| onboarding.completed_count > 0);
        if !enabled {
            return false;
        }
        let (rx, ry, rw, rh) = settings_onboarding_reset_rect();
        if x >= rx && x <= rx + rw && y >= ry && y <= ry + rh {
            return self.set_settings_reset_confirm(true);
        }
        false
    }

    /// The usage page's preset chips (React's QuickSelectButtonGroup) and
    /// the breakdown card's slice-family chips.
    fn dispatch_usage_tap(&mut self, x: f64, y: f64) -> bool {
        if let Some(preset) = settings_usage_preset_at(x, y) {
            return self.set_settings_usage_preset(preset);
        }
        if let Some(key) = settings_usage_breakdown_at(x, y) {
            return self.select_settings_usage_breakdown(key);
        }
        false
    }

    /// The open notifications row's switch index under the point.
    fn settings_notification_switch_at(&self, x: f64, y: f64) -> Option<usize> {
        let prefs = self.settings_notifications.as_ref()?;
        SETTINGS_EMAIL_GROUPS
            .iter()
            .enumerate()
            .filter(|(index, (group, _, _))| {
                prefs.iter().any(|row| &row.group == group)
                    && settings_notification_switch_rect(*index).is_some()
            })
            .find(|(index, _)| {
                let (sx, sy, sw, sh) = settings_notification_switch_rect(*index).unwrap();
                x >= sx && x <= sx + sw && y >= sy && y <= sy + sh
            })
            .map(|(index, _)| index)
    }

    /// The confirm dialog's button under the point.
    fn settings_confirm_button_at(&self, x: f64, y: f64) -> Option<&'static str> {
        let (cancel, reset) = settings_confirm_button_rects();
        for (label, (bx, by, bw, bh)) in [("Cancel", cancel), ("Reset", reset)] {
            if x >= bx && x <= bx + bw && y >= by && y <= by + bh {
                return Some(label);
            }
        }
        None
    }
}

/// formatUsd (React's usage-format: the USD currency style, two decimals,
/// grouped thousands).
fn settings_format_usd(amount: f64) -> String {
    let rounded = (amount * 100.0).round() / 100.0;
    let whole = rounded.trunc().abs() as i64;
    let cents = ((rounded.abs() - rounded.abs().trunc()) * 100.0).round() as i64;
    let sign = if rounded < 0.0 { "-" } else { "" };
    let grouped = {
        let digits = whole.to_string();
        let mut out = String::new();
        for (index, ch) in digits.chars().enumerate() {
            if index > 0 && (digits.len() - index).is_multiple_of(3) {
                out.push(',');
            }
            out.push(ch);
        }
        out
    };
    format!("{sign}${grouped}.{cents:02}")
}

/// formatCents (the cents-shaped allowances render through the same USD
/// style).
fn settings_format_cents(cents: f64) -> String {
    settings_format_usd(cents / 100.0)
}

/// The allowances' shared wording (describeAllowance): the label, the
/// meter (None when the kind measures nothing), and the detail line.
fn settings_describe_allowance(
    allowance: &SettingsAllowance,
) -> (String, Option<(f64, f64)>, String) {
    match allowance.kind.as_str() {
        "memberCap" => {
            let (label, window) = match allowance.period.as_deref() {
                Some("DAILY") => ("Daily spending limit", "today"),
                Some("WEEKLY") => ("Weekly spending limit", "this week"),
                Some("MONTHLY") => ("Monthly spending limit", "this month"),
                _ => ("Spending limit", "in total"),
            };
            let meter = allowance
                .used_cents
                .zip(allowance.limit_cents)
                .filter(|(_, limit)| *limit > 0.0);
            let detail = match meter {
                Some((used, limit)) => {
                    format!("{:.0}% used {window}", (used / limit * 100.0).min(100.0))
                }
                None => format!("100% used {window}"),
            };
            (label.to_string(), meter, detail)
        }
        "uncapped" => (
            "Spending limit".to_string(),
            None,
            "Your organization hasn't capped your usage.".to_string(),
        ),
        _ => {
            // selfServe: the meter rides used/granted; the status line
            // names the on-demand balance, a lapsed subscription, or the
            // plan (sandboxPlanName).
            let individual = matches!(
                allowance.plan.as_deref(),
                Some("individual") | Some("expired")
            );
            let label = if individual {
                "Monthly included AI usage"
            } else {
                "Included AI usage"
            };
            let meter = allowance
                .used_cents
                .zip(allowance.limit_cents)
                .filter(|(_, limit)| *limit > 0.0);
            let status = if allowance.on_demand_cents.is_some() {
                format!(
                    "{} on-demand balance",
                    settings_format_cents(allowance.on_demand_cents.unwrap_or(0.0))
                )
            } else if allowance.plan.as_deref() == Some("expired") {
                "Subscription expired".to_string()
            } else {
                match allowance.plan.as_deref() {
                    Some("individual") | Some("expired") => "Individual".to_string(),
                    Some("paused") => "Paused".to_string(),
                    _ => "Free plan".to_string(),
                }
            };
            let detail = match meter {
                Some((used, limit)) => {
                    format!("{:.0}% used · {status}", (used / limit * 100.0).min(100.0))
                }
                None => format!("0% used · {status}"),
            };
            (label.to_string(), meter, detail)
        }
    }
}

/// SpendDelta's copy (the current window against the prior one).
fn settings_spend_delta(current: f64, previous: f64, days: u32) -> String {
    let window = if days == 1 {
        "prior 1 day".to_string()
    } else {
        format!("prior {days} days")
    };
    if previous == 0.0 {
        return if current == 0.0 {
            "No spend in this period".to_string()
        } else {
            format!("No spend in the {window}")
        };
    }
    let change = (current - previous) / previous;
    let arrow = if change >= 0.0 { "↑" } else { "↓" };
    format!(
        "{arrow} {:.0}% {} than the {window}",
        (change.abs() * 100.0),
        if change >= 0.0 { "more" } else { "less" }
    )
}

/// The overview card rows' derived MCP view (mcpAvailableServers: the
/// installed plugins only, the member auth derived, problems first).
struct SettingsMcpRow {
    slug: String,
    name: String,
    auth: &'static str,
    needs_connection: bool,
}

/// mcpInstalledForMember: on the member's list unless they opted out —
/// added, or installed for everyone by default.
fn settings_mcp_installed(plugin: &Value) -> bool {
    if plugin
        .get("optedOut")
        .and_then(Value::as_bool)
        .unwrap_or(false)
    {
        return false;
    }
    plugin
        .get("added")
        .and_then(Value::as_bool)
        .unwrap_or(false)
        || plugin
            .get("offering")
            .and_then(|offering| offering.get("installMode"))
            .and_then(Value::as_str)
            == Some("default_on")
}

/// mcpMemberAuth: reconnect beats ready beats the not-signed-in kinds.
fn settings_mcp_auth(plugin: &Value) -> &'static str {
    if plugin
        .get("needsReauth")
        .and_then(Value::as_bool)
        .unwrap_or(false)
    {
        return "reconnect";
    }
    let connected = plugin
        .get("connected")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let auth_kind = plugin
        .get("authKind")
        .and_then(Value::as_str)
        .unwrap_or("none");
    if auth_kind == "none" || connected {
        return "ready";
    }
    if auth_kind == "oauth" {
        "signIn"
    } else {
        "credentials"
    }
}

/// mcpAuthorizeLabel: the sign-in button's copy per auth kind.
fn settings_mcp_authorize_label(auth: &str) -> &'static str {
    match auth {
        "signIn" => "Sign in",
        "credentials" => "Connect",
        _ => "Reconnect",
    }
}

/// authRank (problems first: reconnect, then the not-signed-in kinds,
/// then ready).
fn settings_mcp_auth_rank(auth: &str) -> u8 {
    match auth {
        "reconnect" => 0,
        "ready" => 2,
        _ => 1,
    }
}

fn settings_available_mcps(plugins: &[Value]) -> Vec<SettingsMcpRow> {
    let mut rows: Vec<SettingsMcpRow> = plugins
        .iter()
        .filter(|plugin| settings_mcp_installed(plugin))
        .filter_map(|plugin| {
            Some(SettingsMcpRow {
                slug: plugin.get("slug")?.as_str()?.to_string(),
                name: plugin
                    .get("name")
                    .and_then(Value::as_str)
                    .unwrap_or_default()
                    .to_string(),
                auth: settings_mcp_auth(plugin),
                needs_connection: !plugin
                    .get("added")
                    .and_then(Value::as_bool)
                    .unwrap_or(false),
            })
        })
        .collect();
    rows.sort_by_key(|row| settings_mcp_auth_rank(row.auth));
    rows
}

fn settings_allowance_json(allowance: Option<&SettingsAllowance>) -> Value {
    match allowance {
        Some(allowance) => json!({
            "kind": allowance.kind,
            "usedCents": allowance.used_cents,
            "limitCents": allowance.limit_cents,
            "plan": allowance.plan,
            "period": allowance.period,
        }),
        None => Value::Null,
    }
}

// ── Settings parity: the painted geometry (React-derived; one source for
// the paint and the tap dispatch) ────────────────────────────────────────────

/// The overview page's account card (the content row: the 48px avatar, the
/// name + `email · label` lines, the badge pill at the right).
const SETTINGS_ACCOUNT_CARD: (f64, f64, f64, f64) = (554.0, 180.0, 1322.0, 88.0);
/// The overview grid's top (the space-y-6 after the account card) and its
/// two columns (lg:grid-cols-2 at the 1322px content width; the gap-4's
/// 16px rides the two columns' fixed starts).
const SETTINGS_OVERVIEW_GRID_Y: f64 = 292.0;
/// The usage card (header + the total block + the 48px sparkline + up to
/// three source rows + the allowance summary behind the border-t).
const SETTINGS_USAGE_CARD_H: f64 = 448.0;
/// The compact cards' height (the icon chip + the two text lines).
const SETTINGS_COMPACT_CARD_H: f64 = 88.0;
/// The connections card's height (the header + both sections' rows).
const SETTINGS_CONNECTIONS_CARD_H: f64 = 448.0;
/// The connections card's content start (the header's two text lines) and
/// the row pitch (ConnectionRow min-h-9).
const SETTINGS_CONNECTIONS_CONTENT_Y: f64 = 392.0;
const SETTINGS_CONNECTIONS_ROW_PITCH: f64 = 36.0;
/// The notifications page's card (h3 "Email" + the three rows, py-4
/// separated).
const SETTINGS_NOTIF_CARD_Y: f64 = 212.0;
const SETTINGS_NOTIF_ROW_PITCH: f64 = 76.0;
const SETTINGS_NOTIF_ROW_COUNT: usize = 3;
/// The onboarding page's card and its inner progress box.
const SETTINGS_ONBOARDING_CARD_H: f64 = 276.0;
const SETTINGS_ONBOARDING_BOX: (f64, f64, f64, f64) = (574.0, 252.0, 1282.0, 100.0);
/// The reset confirmation's dialog (the house dialog band, centered).
const SETTINGS_CONFIRM_BOX: (f64, f64, f64, f64) = (750.0, 456.0, 420.0, 168.0);
/// The usage page's summary tiles (lg:grid-cols-3 gap-3) and the two
/// report cards below (lg:grid-cols-5: the chart 3 cols, the breakdown 2).
const SETTINGS_TILE_W: f64 = 432.7;
const SETTINGS_TILE_H: f64 = 132.0;
const SETTINGS_USAGE_CHART_W: f64 = 786.0;
const SETTINGS_USAGE_REPORT_H: f64 = 264.0;

fn settings_usage_card_rect() -> (f64, f64, f64, f64) {
    (
        SETTINGS_CONTENT_X,
        SETTINGS_OVERVIEW_GRID_Y,
        SETTINGS_COL_W,
        SETTINGS_USAGE_CARD_H,
    )
}

fn settings_connections_card_rect() -> (f64, f64, f64, f64) {
    (
        SETTINGS_OVERVIEW_COL_X,
        SETTINGS_OVERVIEW_GRID_Y,
        SETTINGS_COL_W,
        SETTINGS_CONNECTIONS_CARD_H,
    )
}

fn settings_usage_details_rect() -> (f64, f64, f64, f64) {
    let (x, y, w, _) = settings_usage_card_rect();
    (x + w - 20.0 - 64.0, y + 22.0, 64.0, 20.0)
}

/// The compact cards ride the grid's left column, stacked after the usage
/// card (the flex gap-4); the notifications card shifts down when the
/// getting-started card renders (React's own conditional stack).
fn settings_getting_started_card_rect(
    getting_started_present: bool,
) -> Option<(f64, f64, f64, f64)> {
    if !getting_started_present {
        return None;
    }
    let (_, gy, _, gh) = settings_usage_card_rect();
    Some((
        SETTINGS_CONTENT_X,
        gy + gh + 16.0,
        SETTINGS_COL_W,
        SETTINGS_COMPACT_CARD_H,
    ))
}

fn settings_notifications_card_rect(getting_started_present: bool) -> (f64, f64, f64, f64) {
    let base = settings_getting_started_card_rect(getting_started_present)
        .map(|(_, y, _, h)| y + h + 16.0)
        .unwrap_or_else(|| {
            let (_, gy, _, gh) = settings_usage_card_rect();
            gy + gh + 16.0
        });
    (
        SETTINGS_CONTENT_X,
        base,
        SETTINGS_COL_W,
        SETTINGS_COMPACT_CARD_H,
    )
}

fn settings_getting_started_link_rect() -> (f64, f64, f64, f64) {
    let (_, y, w, _) = settings_getting_started_card_rect(true).expect("present when queried");
    (SETTINGS_CONTENT_X + w - 20.0 - 84.0, y + 24.0, 84.0, 20.0)
}

fn settings_notifications_card_link_rect(getting_started_present: bool) -> (f64, f64, f64, f64) {
    let (_, y, w, _) = settings_notifications_card_rect(getting_started_present);
    (SETTINGS_CONTENT_X + w - 20.0 - 78.0, y + 24.0, 78.0, 20.0)
}

/// The connections card's sections (the label rows and the rows' starts)
/// given the integrations section's presence and row count — the MCPs
/// section follows the integrations rows (self-serve renders no
/// integrations section at all).
fn settings_connections_sections(
    integrations_present: bool,
    integration_rows: usize,
) -> ((f64, f64), (f64, f64)) {
    let content_y = SETTINGS_CONNECTIONS_CONTENT_Y;
    let int_label_y = if integrations_present {
        content_y
    } else {
        // No integrations section: the MCPs section starts at the content.
        f64::NAN
    };
    let int_rows_y = content_y + 24.0;
    let mcps_label_y = if integrations_present {
        int_rows_y + integration_rows as f64 * SETTINGS_CONNECTIONS_ROW_PITCH + 20.0
    } else {
        content_y
    };
    (
        (int_label_y, int_rows_y),
        (mcps_label_y, mcps_label_y + 24.0),
    )
}

fn settings_connections_manage_rect() -> (f64, f64, f64, f64) {
    let (cx, _, cw, _) = settings_connections_card_rect();
    let ((int_label_y, _), _) = settings_connections_sections(true, 0);
    (cx + cw - 20.0 - 70.0, int_label_y - 2.0, 70.0, 20.0)
}

fn settings_connections_browse_rect() -> (f64, f64, f64, f64) {
    let (cx, _, cw, _) = settings_connections_card_rect();
    let (_, (mcps_label_y, _)) = settings_connections_sections(true, 0);
    (cx + cw - 20.0 - 74.0, mcps_label_y - 2.0, 74.0, 20.0)
}

/// The notifications page's row rect (the card's py-4 rows; the first
/// row's top pad rides inside the pitch).
fn settings_notification_row_rect(index: usize) -> (f64, f64, f64, f64) {
    (
        SETTINGS_CONTENT_X,
        SETTINGS_NOTIF_CARD_Y + 8.0 + index as f64 * SETTINGS_NOTIF_ROW_PITCH,
        1322.0,
        SETTINGS_NOTIF_ROW_PITCH - 8.0,
    )
}

fn settings_notification_switch_rect(index: usize) -> Option<(f64, f64, f64, f64)> {
    if index >= SETTINGS_NOTIF_ROW_COUNT {
        return None;
    }
    let (_, ry, _, _) = settings_notification_row_rect(index);
    Some((
        SETTINGS_CONTENT_RIGHT - SETTINGS_CARD_PAD - SETTINGS_SWITCH_W,
        ry + 28.0,
        SETTINGS_SWITCH_W,
        SETTINGS_SWITCH_H,
    ))
}

fn settings_onboarding_card_rect() -> (f64, f64, f64, f64) {
    (
        SETTINGS_CONTENT_X,
        SETTINGS_PAGE_TOP,
        1322.0,
        SETTINGS_ONBOARDING_CARD_H,
    )
}

/// The onboarding card's bottom row (React's card footer: the guide
/// sidebar's switch on the left, the Reset progress ghost and the Open
/// guide button on the right).
fn settings_onboarding_row_y() -> f64 {
    let (_, cy, _, ch) = settings_onboarding_card_rect();
    cy + ch - SETTINGS_CARD_PAD - 32.0
}

/// The Reset progress button (the ghost; left of the Open guide button,
/// the confirm dialog opens from it). React disables it at zero progress.
fn settings_onboarding_reset_rect() -> (f64, f64, f64, f64) {
    let (cx, _, cw, _) = settings_onboarding_card_rect();
    (
        cx + cw - SETTINGS_CARD_PAD - 96.0 - 8.0 - 120.0,
        settings_onboarding_row_y(),
        120.0,
        32.0,
    )
}

/// The Open guide button (the row's right end; React's size-sm default
/// variant — the primary fill).
fn settings_onboarding_open_guide_rect() -> (f64, f64, f64, f64) {
    let (cx, _, cw, _) = settings_onboarding_card_rect();
    (
        cx + cw - SETTINGS_CARD_PAD - 96.0,
        settings_onboarding_row_y(),
        96.0,
        32.0,
    )
}

/// The guide sidebar's switch (the row's left end; the same state the
/// General page's switch binds — one setting, two rows).
fn settings_onboarding_guide_switch_rect() -> (f64, f64, f64, f64) {
    let (cx, _, _, _) = settings_onboarding_card_rect();
    (
        cx + SETTINGS_CARD_PAD,
        settings_onboarding_row_y() + 6.0,
        SETTINGS_SWITCH_W,
        SETTINGS_SWITCH_H,
    )
}

/// The General page's cards (React's ProfileCard and AppearanceCard in
/// the space-y-6 column: the account card's avatar row, the appearance
/// card's theme row, divider, and guide-sidebar row).
const SETTINGS_GENERAL_ACCOUNT_CARD: (f64, f64, f64, f64) = (554.0, 208.0, 1322.0, 96.0);
const SETTINGS_GENERAL_APPEARANCE_CARD: (f64, f64, f64, f64) = (554.0, 356.0, 1322.0, 168.0);

/// The theme select's trigger (React's SelectTrigger w-36 h-9) and its
/// popup's rows (React's SelectContent: one h-9 row per option).
const SETTINGS_THEME_TRIGGER_W: f64 = 144.0;
const SETTINGS_THEME_TRIGGER_H: f64 = 36.0;
const SETTINGS_THEME_MENU_ROW_H: f64 = 36.0;
const SETTINGS_THEME_OPTIONS: [&str; 3] = ["light", "dark", "system"];
const SETTINGS_THEME_LABELS: [&str; 3] = ["Light", "Dark", "System"];

fn settings_general_theme_trigger_rect() -> (f64, f64, f64, f64) {
    let (cx, cy, cw, _) = SETTINGS_GENERAL_APPEARANCE_CARD;
    (
        cx + cw - SETTINGS_CARD_PAD - SETTINGS_THEME_TRIGGER_W,
        cy + 24.0,
        SETTINGS_THEME_TRIGGER_W,
        SETTINGS_THEME_TRIGGER_H,
    )
}

fn settings_general_theme_menu_rect() -> (f64, f64, f64, f64) {
    let (tx, ty, tw, th) = settings_general_theme_trigger_rect();
    (
        tx,
        ty + th + 6.0,
        tw,
        SETTINGS_THEME_OPTIONS.len() as f64 * SETTINGS_THEME_MENU_ROW_H + 8.0,
    )
}

fn settings_general_theme_option_at(x: f64, y: f64) -> Option<&'static str> {
    let (mx, my, mw, _) = settings_general_theme_menu_rect();
    if x < mx || x > mx + mw {
        return None;
    }
    SETTINGS_THEME_OPTIONS
        .iter()
        .enumerate()
        .find(|(index, _)| {
            let ry = my + 4.0 + *index as f64 * SETTINGS_THEME_MENU_ROW_H;
            y >= ry && y <= ry + SETTINGS_THEME_MENU_ROW_H
        })
        .map(|(_, value)| *value)
}

/// The guide sidebar's switch (the appearance card's second row's right
/// end; the onboarding card's row binds the same state).
fn settings_general_guide_switch_rect() -> (f64, f64, f64, f64) {
    let (cx, cy, cw, _) = SETTINGS_GENERAL_APPEARANCE_CARD;
    (
        cx + cw - SETTINGS_CARD_PAD - SETTINGS_SWITCH_W,
        cy + 108.0,
        SETTINGS_SWITCH_W,
        SETTINGS_SWITCH_H,
    )
}

/// The profile card's Log out ghost (the card row's right end; React's
/// ghost variant paints the label only, the destructive red).
fn settings_general_logout_rect() -> (f64, f64, f64, f64) {
    let (cx, cy, cw, _) = SETTINGS_GENERAL_ACCOUNT_CARD;
    (cx + cw - SETTINGS_CARD_PAD - 96.0, cy + 32.0, 96.0, 32.0)
}

/// The overview account card's Preferences outline button (the stacked
/// CardAction's second row under the badge pill).
fn settings_overview_preferences_rect() -> (f64, f64, f64, f64) {
    let (ax, ay, aw, _) = SETTINGS_ACCOUNT_CARD;
    (ax + aw - SETTINGS_CARD_PAD - 104.0, ay + 46.0, 104.0, 28.0)
}

fn settings_confirm_button_rects() -> (Rect, Rect) {
    let (dx, dy, dw, dh) = SETTINGS_CONFIRM_BOX;
    (
        (dx + dw - 20.0 - 184.0, dy + dh - 20.0 - 32.0, 92.0, 32.0),
        (dx + dw - 20.0 - 84.0, dy + dh - 20.0 - 32.0, 84.0, 32.0),
    )
}

/// The usage page's preset chips (the header row's right end; the
/// calendar picker is the custom-range follow-up).
const SETTINGS_USAGE_PRESET_CHIP_W: f64 = 56.0;
const SETTINGS_USAGE_PRESET_CHIP_H: f64 = 32.0;

fn settings_usage_preset_rects() -> Vec<(&'static str, Rect)> {
    SETTINGS_USAGE_PRESETS
        .iter()
        .enumerate()
        .map(|(index, preset)| {
            (
                *preset,
                (
                    SETTINGS_CONTENT_RIGHT - 348.0 + index as f64 * 60.0,
                    SETTINGS_TITLE_Y - 4.0,
                    SETTINGS_USAGE_PRESET_CHIP_W,
                    SETTINGS_USAGE_PRESET_CHIP_H,
                ),
            )
        })
        .collect()
}

fn settings_usage_preset_at(x: f64, y: f64) -> Option<&'static str> {
    settings_usage_preset_rects()
        .into_iter()
        .find(|(_, (rx, ry, rw, rh))| x >= *rx && x <= rx + rw && y >= *ry && y <= ry + rh)
        .map(|(preset, _)| preset)
}

/// The breakdown card's slice-family chips (the card header's
/// QuickSelectButtonGroup).
const SETTINGS_BREAKDOWN_KEYS: [&str; 4] = ["source", "workflow", "project", "model"];
const SETTINGS_BREAKDOWN_LABELS: [&str; 4] = ["Source", "Workflows", "Projects", "Models"];

fn settings_usage_breakdown_rects() -> Vec<(&'static str, Rect)> {
    let (bx, by, bw, _) = settings_usage_breakdown_card();
    let chip_w = (bw - 32.0 - 6.0) / 4.0;
    SETTINGS_BREAKDOWN_KEYS
        .iter()
        .enumerate()
        .map(|(index, key)| {
            (
                *key,
                (
                    bx + 16.0 + index as f64 * (chip_w + 2.0),
                    by + 58.0,
                    chip_w,
                    28.0,
                ),
            )
        })
        .collect()
}

fn settings_usage_breakdown_at(x: f64, y: f64) -> Option<&'static str> {
    settings_usage_breakdown_rects()
        .into_iter()
        .find(|(_, (rx, ry, rw, rh))| x >= *rx && x <= rx + rw && y >= *ry && y <= ry + rh)
        .map(|(key, _)| key)
}

fn settings_usage_breakdown_card() -> (f64, f64, f64, f64) {
    let chart_w = SETTINGS_USAGE_CHART_W;
    (
        SETTINGS_CONTENT_X + chart_w + 16.0,
        SETTINGS_PAGE_TOP + SETTINGS_TILE_H + 16.0,
        1322.0 - chart_w - 16.0,
        SETTINGS_USAGE_REPORT_H,
    )
}

fn settings_usage_chart_card() -> (f64, f64, f64, f64) {
    (
        SETTINGS_CONTENT_X,
        SETTINGS_PAGE_TOP + SETTINGS_TILE_H + 16.0,
        SETTINGS_USAGE_CHART_W,
        SETTINGS_USAGE_REPORT_H,
    )
}

// ── Settings parity: the pages' paint (React-derived geometry; every
// screen is "frame unverified" until Alec's Figma inventory lands) ────────
impl AppInteractions {
    /// The settings pages' main-column paint (the /search precedent: the
    /// page's chrome paints over the covered chat surface, its own z-band
    /// above the overlays).
    fn settings_overlay_nodes(&mut self) -> Vec<SceneNode> {
        let mut nodes: Vec<SceneNode> = Vec::new();
        let z = |offset: i64| Z_OVERLAY + SETTINGS_Z_BASE + offset;
        // The surface: the React layout's own bg-background fills the main
        // column (square, full-bleed — the page docks like the /search
        // page's column).
        nodes.push(SceneNode::Rect {
            x: 276.0,
            y: 52.0,
            width: 1620.0,
            height: 1028.0,
            color_rgba: COLOR_WHITE,
            z_index: z(0),
        });
        self.paint_settings_rail(&mut nodes, z(1));
        match self.settings_page {
            SettingsPage::Overview => self.paint_settings_overview(&mut nodes, z(1)),
            SettingsPage::General => self.paint_settings_general(&mut nodes, z(1)),
            SettingsPage::Notifications => self.paint_settings_notifications(&mut nodes, z(1)),
            SettingsPage::Onboarding => self.paint_settings_onboarding(&mut nodes, z(1)),
            SettingsPage::Integrations => self.paint_settings_integrations(&mut nodes, z(1)),
            SettingsPage::Mcps => self.paint_settings_mcps(&mut nodes, z(1)),
            SettingsPage::Usage => self.paint_settings_usage(&mut nodes, z(1)),
        }
        if self.settings_reset_confirm {
            self.paint_settings_confirm(&mut nodes, z(60));
        }
        nodes
    }

    /// The secondary-nav rail (React's SettingsNav: the group labels
    /// text-xs muted, the items h-7 rounded-sm — the active page's row
    /// carries the bg-secondary fill).
    fn paint_settings_rail(&mut self, nodes: &mut Vec<SceneNode>, z: i64) {
        let (labels, items) = self.settings_nav_layout();
        for (label, y) in labels {
            nodes.push(text_node(
                label,
                SETTINGS_RAIL_X + 6.0,
                y,
                12.0,
                COLOR_MUTED,
                z,
                None,
            ));
        }
        for (page, x, y, w, h) in items {
            if self.settings_page == page {
                nodes.push(rounded(
                    x,
                    y,
                    w,
                    h,
                    4.0,
                    COLOR_TRACK,
                    Rgba::TRANSPARENT,
                    0.0,
                    z,
                ));
            }
            nodes.push(text_node(
                page.label(),
                x + 16.0,
                y + 6.0,
                13.0,
                COLOR_TEXT,
                z,
                Some(w - 24.0),
            ));
        }
    }

    /// A page title block (React's PageTitle: the title text-lg
    /// font-semibold, the description text-sm muted).
    fn paint_settings_page_title(
        &mut self,
        nodes: &mut Vec<SceneNode>,
        z: i64,
        title: &str,
        description: &str,
    ) {
        nodes.push(text_node_weighted(
            title,
            SETTINGS_CONTENT_X,
            SETTINGS_TITLE_Y,
            18.0,
            COLOR_TEXT,
            z,
            None,
            600,
        ));
        nodes.push(text_node(
            description,
            SETTINGS_CONTENT_X,
            SETTINGS_DESC_Y,
            13.0,
            COLOR_MUTED,
            z,
            Some(900.0),
        ));
    }

    /// A card's chrome (rounded-xl border, white fill).
    fn paint_settings_card(
        &mut self,
        nodes: &mut Vec<SceneNode>,
        z: i64,
        rect: (f64, f64, f64, f64),
    ) {
        let (x, y, w, h) = rect;
        nodes.push(rounded(
            x,
            y,
            w,
            h,
            SETTINGS_CARD_RADIUS,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z,
        ));
    }

    /// The overview page (React's SettingsOverviewPage): the account
    /// card, then the two-column grid (the usage/getting-started/
    /// notifications stack left, the connections card right).
    fn paint_settings_overview(&mut self, nodes: &mut Vec<SceneNode>, z: i64) {
        self.paint_settings_page_title(
            nodes,
            z,
            "Overview",
            "Your account, connections, and usage at a glance.",
        );
        let Some(overview) = self.settings_overview.clone() else {
            nodes.push(text_node(
                "Loading…",
                SETTINGS_CONTENT_X,
                SETTINGS_PAGE_TOP,
                13.0,
                COLOR_MUTED,
                z,
                None,
            ));
            return;
        };
        // The account card: the avatar chip (the icon lane's interim), the
        // name + the `email · label` line, the badge pill.
        let (ax, ay, aw, ah) = SETTINGS_ACCOUNT_CARD;
        self.paint_settings_card(nodes, z, SETTINGS_ACCOUNT_CARD);
        nodes.push(SceneNode::Circle {
            cx: ax + 20.0 + 24.0,
            cy: ay + ah / 2.0,
            radius: 24.0,
            fill_rgba: COLOR_ROW_FILL,
            stroke_rgba: COLOR_BORDER,
            stroke_width: 1.0,
            stroke_align: StrokeAlign::Inside,
            z_index: z + 1,
        });
        let initial = overview
            .account
            .name
            .as_deref()
            .and_then(|name| name.chars().next())
            .or_else(|| {
                overview
                    .account
                    .email
                    .as_deref()
                    .and_then(|email| email.chars().next())
            })
            .map(|ch| ch.to_uppercase().to_string())
            .unwrap_or_else(|| "?".to_string());
        nodes.push(centered_text(
            &initial,
            ax + 20.0,
            ay + ah / 2.0 - 12.0,
            48.0,
            24.0,
            16.0,
            COLOR_TEXT,
            z + 2,
        ));
        let shown_name = overview
            .account
            .name
            .clone()
            .or_else(|| overview.account.email.clone())
            .unwrap_or_default();
        nodes.push(text_node_weighted(
            &shown_name,
            ax + 84.0,
            ay + 22.0,
            16.0,
            COLOR_TEXT,
            z + 1,
            Some(aw - 400.0),
            600,
        ));
        let secondary = [
            overview
                .account
                .name
                .as_ref()
                .and_then(|_| overview.account.email.clone()),
            overview.account.account_label.clone(),
        ]
        .into_iter()
        .flatten()
        .collect::<Vec<_>>()
        .join(" · ");
        nodes.push(text_node(
            &secondary,
            ax + 84.0,
            ay + 46.0,
            13.0,
            COLOR_MUTED,
            z + 1,
            Some(aw - 400.0),
        ));
        if let Some(badge) = &overview.account.badge {
            let badge_w = 12.0 + badge.len() as f64 * 7.5;
            let bx = ax + aw - SETTINGS_CARD_PAD - badge_w;
            nodes.push(rounded(
                bx,
                ay + 14.0,
                badge_w,
                26.0,
                6.0,
                COLOR_TRACK,
                Rgba::TRANSPARENT,
                0.0,
                z + 1,
            ));
            nodes.push(text_node(
                badge,
                bx + 12.0,
                ay + 19.0,
                12.0,
                COLOR_TEXT,
                z + 2,
                None,
            ));
        }
        // The stacked CardAction's Preferences outline button (React's
        // /settings/general route; the dispatch routes the tap).
        let (px, py, pw, ph) = settings_overview_preferences_rect();
        nodes.push(rounded(
            px,
            py,
            pw,
            ph,
            6.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z + 1,
        ));
        nodes.push(centered_text(
            "Preferences",
            px,
            py + 6.0,
            pw,
            16.0,
            12.0,
            COLOR_TEXT,
            z + 2,
        ));
        // The grid.
        self.paint_settings_usage_card(nodes, z + 1, overview.usage.as_ref());
        let getting_started_present = overview.getting_started.is_some();
        if let Some((completed, total)) = overview.getting_started {
            self.paint_settings_compact_card(
                nodes,
                z + 1,
                settings_getting_started_card_rect(true).expect("present when painted"),
                "GS",
                "Getting started",
                &format!("{completed} of {total} steps done"),
                "Continue",
                settings_getting_started_link_rect(),
                Some((completed, total)),
            );
        }
        if let Some((enabled, total)) = overview.notifications_card {
            let description = if enabled == 0 {
                "Email is off for every notification type".to_string()
            } else if enabled == total {
                "Email is on for every notification type".to_string()
            } else {
                format!("Email is on for {enabled} of {total} notification types")
            };
            self.paint_settings_compact_card(
                nodes,
                z + 1,
                settings_notifications_card_rect(getting_started_present),
                "BL",
                "Notifications",
                &description,
                "Manage",
                settings_notifications_card_link_rect(getting_started_present),
                None,
            );
        }
        self.paint_settings_connections_card(nodes, z + 1, &overview);
    }

    /// The usage card (the header, the 30px total, the delta, the 48px
    /// sparkline with the zero-bars at their 2px, the top sources, and
    /// the allowance summary behind the border-t).
    fn paint_settings_usage_card(
        &mut self,
        nodes: &mut Vec<SceneNode>,
        z: i64,
        usage: Option<&SettingsOverviewUsage>,
    ) {
        let (x, y, w, h) = settings_usage_card_rect();
        self.paint_settings_card(nodes, z, (x, y, w, h));
        nodes.push(text_node_weighted(
            "Usage",
            x + SETTINGS_CARD_PAD,
            y + 20.0,
            15.0,
            COLOR_TEXT,
            z + 1,
            None,
            600,
        ));
        nodes.push(text_node(
            "Last 30 days",
            x + SETTINGS_CARD_PAD,
            y + 44.0,
            13.0,
            COLOR_MUTED,
            z + 1,
            None,
        ));
        let (lx, ly, lw, _lh) = settings_usage_details_rect();
        nodes.push(text_node(
            "Details →",
            lx,
            ly + 2.0,
            12.0,
            COLOR_MUTED,
            z + 1,
            Some(lw),
        ));
        let Some(usage) = usage else {
            return;
        };
        nodes.push(text_node_weighted(
            &settings_format_usd(usage.total_usd),
            x + SETTINGS_CARD_PAD,
            y + 76.0,
            30.0,
            COLOR_TEXT,
            z + 1,
            None,
            600,
        ));
        nodes.push(text_node(
            &settings_spend_delta(usage.total_usd, usage.previous_total_usd, usage.days),
            x + SETTINGS_CARD_PAD,
            y + 118.0,
            12.0,
            COLOR_MUTED,
            z + 1,
            Some(w - 40.0),
        ));
        // The sparkline (React's SpendSparkline: the h-12 flex of flex-1
        // bars, the zero-days' 2px bars at 35% opacity, the max-scaled
        // rest with the 6% floor).
        let spark_x = x + SETTINGS_CARD_PAD;
        let spark_y = y + 144.0;
        let spark_w = w - SETTINGS_CARD_PAD * 2.0;
        let count = usage.daily.len().max(1);
        let gap = 2.0;
        let bar_w = ((spark_w - gap * (count.max(2) - 1) as f64) / count as f64).max(2.0);
        let max = usage
            .daily
            .iter()
            .map(|(_, count)| *count)
            .fold(0.0_f64, f64::max);
        for (index, (_, spend)) in usage.daily.iter().enumerate() {
            let bar_h = if max > 0.0 && *spend > 0.0 {
                ((spend / max) * 48.0).max(2.88)
            } else {
                2.0
            };
            nodes.push(rounded(
                spark_x + index as f64 * (bar_w + gap),
                spark_y + 48.0 - bar_h,
                bar_w,
                bar_h,
                2.0,
                if *spend > 0.0 {
                    COLOR_RING
                } else {
                    Rgba(107, 158, 107, 92)
                },
                Rgba::TRANSPARENT,
                0.0,
                z + 1,
            ));
        }
        // The top sources (up to three, React's slice(0, 3)).
        let sources_y = spark_y + 64.0;
        for (index, source) in usage.sources.iter().take(3).enumerate() {
            let row_y = sources_y + index as f64 * 24.0;
            nodes.push(text_node(
                source.label.as_deref().unwrap_or("Other"),
                spark_x,
                row_y,
                13.0,
                COLOR_MUTED,
                z + 1,
                Some(220.0),
            ));
            nodes.push(text_node_weighted(
                &settings_format_usd(source.cost_usd),
                spark_x + 240.0,
                row_y,
                13.0,
                COLOR_TEXT,
                z + 1,
                Some(120.0),
                600,
            ));
        }
        // The allowance summary behind the border-t.
        let allowance_y = y + h - SETTINGS_CARD_PAD - 64.0;
        nodes.push(SceneNode::Rect {
            x: x + SETTINGS_CARD_PAD,
            y: allowance_y - 16.0,
            width: w - SETTINGS_CARD_PAD * 2.0,
            height: 1.0,
            color_rgba: COLOR_BORDER,
            z_index: z + 1,
        });
        if let Some(allowance) = &usage.allowance {
            let (label, meter, detail) = settings_describe_allowance(allowance);
            nodes.push(text_node(
                &label,
                spark_x,
                allowance_y,
                13.0,
                COLOR_MUTED,
                z + 1,
                Some(240.0),
            ));
            let amount = match meter {
                Some((used, limit)) => {
                    format!(
                        "{} / {}",
                        settings_format_cents(used),
                        settings_format_cents(limit)
                    )
                }
                None => "No limit".to_string(),
            };
            nodes.push(text_node_weighted(
                &amount,
                x + w - SETTINGS_CARD_PAD - 160.0,
                allowance_y,
                13.0,
                COLOR_TEXT,
                z + 1,
                Some(160.0),
                600,
            ));
            if let Some((used, limit)) = meter {
                let meter_y = allowance_y + 24.0;
                nodes.push(rounded(
                    spark_x,
                    meter_y,
                    w - SETTINGS_CARD_PAD * 2.0,
                    6.0,
                    3.0,
                    COLOR_TRACK,
                    Rgba::TRANSPARENT,
                    0.0,
                    z + 1,
                ));
                let pct = ((used / limit) * 100.0).min(100.0);
                nodes.push(rounded(
                    spark_x,
                    meter_y,
                    ((w - SETTINGS_CARD_PAD * 2.0) * pct / 100.0).max(1.5),
                    6.0,
                    3.0,
                    COLOR_RING,
                    Rgba::TRANSPARENT,
                    0.0,
                    z + 2,
                ));
            }
            nodes.push(text_node(
                &detail,
                spark_x,
                allowance_y + 40.0,
                12.0,
                COLOR_MUTED,
                z + 1,
                Some(w - 40.0),
            ));
        }
    }

    /// A compact card (the icon chip + the title/description + the right
    /// link, and the optional progress bar).
    #[allow(clippy::too_many_arguments)]
    fn paint_settings_compact_card(
        &mut self,
        nodes: &mut Vec<SceneNode>,
        z: i64,
        rect: (f64, f64, f64, f64),
        icon_label: &str,
        title: &str,
        description: &str,
        link_label: &str,
        link_rect: (f64, f64, f64, f64),
        progress: Option<(u32, u32)>,
    ) {
        let (x, y, w, h) = rect;
        self.paint_settings_card(nodes, z, rect);
        nodes.push(rounded(
            x + SETTINGS_CARD_PAD,
            y + (h - 32.0) / 2.0,
            32.0,
            32.0,
            8.0,
            COLOR_TRACK,
            Rgba::TRANSPARENT,
            0.0,
            z + 1,
        ));
        nodes.push(centered_text(
            icon_label,
            x + SETTINGS_CARD_PAD,
            y + (h - 32.0) / 2.0 + 8.0,
            32.0,
            16.0,
            11.0,
            COLOR_MUTED,
            z + 2,
        ));
        nodes.push(text_node_weighted(
            title,
            x + SETTINGS_CARD_PAD + 44.0,
            y + 24.0,
            14.0,
            COLOR_TEXT,
            z + 1,
            Some(w - 260.0),
            500,
        ));
        nodes.push(text_node(
            description,
            x + SETTINGS_CARD_PAD + 44.0,
            y + 46.0,
            13.0,
            COLOR_MUTED,
            z + 1,
            Some(w - 260.0),
        ));
        let (lx, ly, lw, _lh) = link_rect;
        nodes.push(text_node(
            &format!("{link_label} →"),
            lx,
            ly + 2.0,
            12.0,
            COLOR_MUTED,
            z + 1,
            Some(lw),
        ));
        if let Some((completed, total)) = progress {
            let pct = if total > 0 {
                (completed as f64 / total as f64) * 100.0
            } else {
                0.0
            };
            let bar_y = y + 68.0;
            let bar_w = w - SETTINGS_CARD_PAD * 2.0 - 44.0;
            let bar_x = x + SETTINGS_CARD_PAD + 44.0;
            nodes.push(rounded(
                bar_x,
                bar_y,
                bar_w,
                6.0,
                3.0,
                COLOR_TRACK,
                Rgba::TRANSPARENT,
                0.0,
                z + 1,
            ));
            nodes.push(rounded(
                bar_x,
                bar_y,
                (bar_w * pct / 100.0).max(1.5),
                6.0,
                3.0,
                COLOR_RING,
                Rgba::TRANSPARENT,
                0.0,
                z + 2,
            ));
        }
    }

    /// The connections card (the problems-first copy, the broken badge,
    /// the integrations rows — Reconnect outline buttons or the Ready
    /// label — and the MCPs rows sorted problems-first, capped at five
    /// with the "{n} more" row).
    fn paint_settings_connections_card(
        &mut self,
        nodes: &mut Vec<SceneNode>,
        z: i64,
        overview: &SettingsOverview,
    ) {
        let (x, y, w, h) = settings_connections_card_rect();
        self.paint_settings_card(nodes, z, (x, y, w, h));
        let mcps = settings_available_mcps(&overview.mcp_plugins);
        let broken = overview
            .integrations
            .as_ref()
            .map(|rows| rows.iter().filter(|(_, needs)| *needs).count())
            .unwrap_or(0)
            + mcps.iter().filter(|row| row.auth == "reconnect").count();
        nodes.push(text_node_weighted(
            "Connections",
            x + SETTINGS_CARD_PAD,
            y + 20.0,
            15.0,
            COLOR_TEXT,
            z + 1,
            None,
            600,
        ));
        let description = if broken > 0 {
            if broken == 1 {
                "1 connection stopped working. Sign in again to keep using it.".to_string()
            } else {
                format!("{broken} connections stopped working. Sign in again to keep using them.")
            }
        } else if !mcps.is_empty() {
            let ready = mcps.iter().filter(|row| row.auth == "ready").count();
            format!("{ready} of {} MCPs ready to use.", mcps.len())
        } else {
            "Connect your tools so the assistant can use them.".to_string()
        };
        nodes.push(text_node(
            &description,
            x + SETTINGS_CARD_PAD,
            y + 44.0,
            13.0,
            COLOR_MUTED,
            z + 1,
            Some(w - 160.0),
        ));
        if broken > 0 {
            let badge_w = 76.0;
            let bx = x + w - SETTINGS_CARD_PAD - badge_w;
            nodes.push(rounded(
                bx,
                y + 24.0,
                badge_w,
                24.0,
                6.0,
                Rgba(255, 214, 130, 60),
                Rgba(201, 151, 48, 102),
                1.0,
                z + 1,
            ));
            nodes.push(text_node(
                &format!("{broken} to fix"),
                bx + 10.0,
                y + 29.0,
                12.0,
                COLOR_TEXT,
                z + 2,
                None,
            ));
        }
        let ((int_label_y, int_rows_y), (mcps_label_y, mcp_rows_y)) =
            settings_connections_sections(overview.integrations.is_some(), {
                overview.integrations.as_ref().map_or(0, |rows| rows.len())
            });
        if let Some(integrations) = &overview.integrations {
            nodes.push(text_node(
                "Integrations",
                x + SETTINGS_CARD_PAD,
                int_label_y,
                12.0,
                COLOR_MUTED,
                z + 1,
                None,
            ));
            let (mx, my, mw, _mh) = settings_connections_manage_rect();
            nodes.push(text_node(
                "Manage →",
                mx,
                my + 2.0,
                12.0,
                COLOR_MUTED,
                z + 1,
                Some(mw),
            ));
            // The rows sorted broken-first (React's sort).
            let mut sorted = integrations.clone();
            sorted.sort_by_key(|(_, needs_reauth)| !*needs_reauth);
            for (index, (service, needs_reauth)) in sorted.iter().enumerate() {
                let row_y = int_rows_y + index as f64 * SETTINGS_CONNECTIONS_ROW_PITCH;
                nodes.push(rounded(
                    x + SETTINGS_CARD_PAD,
                    row_y + 4.0,
                    24.0,
                    24.0,
                    6.0,
                    COLOR_TRACK,
                    Rgba::TRANSPARENT,
                    0.0,
                    z + 1,
                ));
                nodes.push(text_node(
                    service,
                    x + SETTINGS_CARD_PAD + 36.0,
                    row_y + 9.0,
                    13.0,
                    COLOR_TEXT,
                    z + 1,
                    Some(360.0),
                ));
                if *needs_reauth {
                    nodes.push(rounded(
                        x + w - SETTINGS_CARD_PAD - 104.0,
                        row_y + 3.0,
                        104.0,
                        28.0,
                        6.0,
                        COLOR_WHITE,
                        COLOR_BORDER,
                        1.0,
                        z + 1,
                    ));
                    nodes.push(centered_text(
                        "Reconnect",
                        x + w - SETTINGS_CARD_PAD - 104.0,
                        row_y + 9.0,
                        104.0,
                        16.0,
                        12.0,
                        COLOR_TEXT,
                        z + 2,
                    ));
                } else {
                    nodes.push(text_node(
                        "✓ Ready",
                        x + w - SETTINGS_CARD_PAD - 70.0,
                        row_y + 9.0,
                        12.0,
                        COLOR_MUTED,
                        z + 1,
                        None,
                    ));
                }
            }
        } else {
            nodes.push(text_node(
                "No storage or project tools connected. Browse integrations",
                x + SETTINGS_CARD_PAD,
                int_rows_y,
                13.0,
                COLOR_MUTED,
                z + 1,
                Some(w - 40.0),
            ));
        }
        nodes.push(text_node(
            "MCPs",
            x + SETTINGS_CARD_PAD,
            mcps_label_y,
            12.0,
            COLOR_MUTED,
            z + 1,
            None,
        ));
        let (bx, by, bw, _bh) = settings_connections_browse_rect();
        nodes.push(text_node(
            "Browse →",
            bx,
            by + 2.0,
            12.0,
            COLOR_MUTED,
            z + 1,
            Some(bw),
        ));
        if mcps.is_empty() {
            nodes.push(text_node(
                "No MCPs on your list yet. Browse MCPs",
                x + SETTINGS_CARD_PAD,
                mcp_rows_y,
                13.0,
                COLOR_MUTED,
                z + 1,
                Some(w - 40.0),
            ));
        } else {
            for (index, row) in mcps.iter().take(SETTINGS_MAX_MCP_ROWS).enumerate() {
                let row_y = mcp_rows_y + index as f64 * SETTINGS_CONNECTIONS_ROW_PITCH;
                nodes.push(rounded(
                    x + SETTINGS_CARD_PAD,
                    row_y + 5.0,
                    24.0,
                    24.0,
                    6.0,
                    COLOR_TRACK,
                    Rgba::TRANSPARENT,
                    0.0,
                    z + 1,
                ));
                nodes.push(text_node(
                    &row.name,
                    x + SETTINGS_CARD_PAD + 36.0,
                    row_y + 9.0,
                    13.0,
                    COLOR_TEXT,
                    z + 1,
                    Some(360.0),
                ));
                if row.auth == "ready" {
                    nodes.push(text_node(
                        "✓ Ready",
                        x + w - SETTINGS_CARD_PAD - 70.0,
                        row_y + 9.0,
                        12.0,
                        COLOR_MUTED,
                        z + 1,
                        None,
                    ));
                } else {
                    let label = settings_mcp_authorize_label(row.auth);
                    nodes.push(rounded(
                        x + w - SETTINGS_CARD_PAD - 104.0,
                        row_y + 3.0,
                        104.0,
                        28.0,
                        6.0,
                        COLOR_WHITE,
                        COLOR_BORDER,
                        1.0,
                        z + 1,
                    ));
                    nodes.push(centered_text(
                        label,
                        x + w - SETTINGS_CARD_PAD - 104.0,
                        row_y + 9.0,
                        104.0,
                        16.0,
                        12.0,
                        COLOR_TEXT,
                        z + 2,
                    ));
                }
            }
            let hidden = mcps.len().saturating_sub(SETTINGS_MAX_MCP_ROWS);
            if hidden > 0 {
                nodes.push(text_node(
                    &format!("{hidden} more"),
                    x + SETTINGS_CARD_PAD,
                    mcp_rows_y + SETTINGS_MAX_MCP_ROWS as f64 * SETTINGS_CONNECTIONS_ROW_PITCH,
                    12.0,
                    COLOR_MUTED,
                    z + 1,
                    None,
                ));
            }
        }
    }

    /// The General page (React's ProfileCard and AppearanceCard): the
    /// account card rides the /api/docs-session identity the bridge feeds
    /// (React's own client auth context), the appearance card binds the
    /// localStorage keys (the theme select and the guide sidebar's
    /// switch). The Loading… state matches the other pages'.
    fn paint_settings_general(&mut self, nodes: &mut Vec<SceneNode>, z: i64) {
        self.paint_settings_page_title(
            nodes,
            z,
            "General",
            "Manage your account and appearance preferences.",
        );
        // The account section: the h3 sits above the card (React's
        // space-y-3 inside the ProfileCard wrapper).
        nodes.push(text_node_weighted(
            "Account",
            SETTINGS_CONTENT_X,
            SETTINGS_PAGE_TOP,
            15.0,
            COLOR_TEXT,
            z,
            None,
            500,
        ));
        let (ax, ay, aw, ah) = SETTINGS_GENERAL_ACCOUNT_CARD;
        self.paint_settings_card(nodes, z, SETTINGS_GENERAL_ACCOUNT_CARD);
        nodes.push(SceneNode::Circle {
            cx: ax + 20.0 + 24.0,
            cy: ay + ah / 2.0,
            radius: 24.0,
            fill_rgba: COLOR_ROW_FILL,
            stroke_rgba: COLOR_BORDER,
            stroke_width: 1.0,
            stroke_align: StrokeAlign::Inside,
            z_index: z + 1,
        });
        if let Some(profile) = self.settings_profile.clone() {
            let initial = profile
                .name
                .as_deref()
                .and_then(|name| name.chars().next())
                .or_else(|| {
                    profile
                        .email
                        .as_deref()
                        .and_then(|email| email.chars().next())
                })
                .map(|ch| ch.to_uppercase().to_string())
                .unwrap_or_else(|| "?".to_string());
            nodes.push(centered_text(
                &initial,
                ax + 20.0,
                ay + ah / 2.0 - 12.0,
                48.0,
                24.0,
                16.0,
                COLOR_TEXT,
                z + 2,
            ));
            let tx = ax + 84.0;
            if let Some(name) = &profile.name {
                nodes.push(text_node_weighted(
                    name,
                    tx,
                    ay + 24.0,
                    18.0,
                    COLOR_TEXT,
                    z + 1,
                    Some(aw - 260.0),
                    600,
                ));
                if let Some(email) = &profile.email {
                    nodes.push(text_node(
                        email,
                        tx,
                        ay + 50.0,
                        14.0,
                        COLOR_MUTED,
                        z + 1,
                        Some(aw - 260.0),
                    ));
                }
            } else if let Some(email) = &profile.email {
                nodes.push(text_node_weighted(
                    email,
                    tx,
                    ay + 24.0,
                    18.0,
                    COLOR_TEXT,
                    z + 1,
                    Some(aw - 260.0),
                    600,
                ));
            }
        } else {
            nodes.push(text_node(
                "Loading…",
                ax + SETTINGS_CARD_PAD,
                ay + 24.0,
                13.0,
                COLOR_MUTED,
                z + 1,
                None,
            ));
        }
        let (lx, ly, lw, _) = settings_general_logout_rect();
        nodes.push(centered_text(
            "Log out",
            lx,
            ly + 8.0,
            lw,
            16.0,
            13.0,
            COLOR_DESTRUCTIVE,
            z + 1,
        ));
        // The appearance section: the theme row, the divider, the
        // guide-sidebar row (React's space-y-6 with the border-t pt-6).
        nodes.push(text_node_weighted(
            "Appearance",
            SETTINGS_CONTENT_X,
            ay + ah + 24.0,
            15.0,
            COLOR_TEXT,
            z,
            None,
            500,
        ));
        let (gx, gy, gw, _) = SETTINGS_GENERAL_APPEARANCE_CARD;
        self.paint_settings_card(nodes, z, SETTINGS_GENERAL_APPEARANCE_CARD);
        nodes.push(text_node_weighted(
            "Theme",
            gx + SETTINGS_CARD_PAD,
            gy + 36.0,
            15.0,
            COLOR_TEXT,
            z + 1,
            None,
            500,
        ));
        let (tx, ty, tw, th) = settings_general_theme_trigger_rect();
        let theme = self
            .settings_theme
            .clone()
            .unwrap_or_else(|| "system".to_string());
        let label = SETTINGS_THEME_LABELS[SETTINGS_THEME_OPTIONS
            .iter()
            .position(|option| *option == theme)
            .unwrap_or(2)];
        nodes.push(rounded(
            tx,
            ty,
            tw,
            th,
            8.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z + 1,
        ));
        nodes.push(text_node(
            label,
            tx + 12.0,
            ty + 10.0,
            13.0,
            COLOR_TEXT,
            z + 2,
            Some(tw - 40.0),
        ));
        nodes.push(text_node(
            "▾",
            tx + tw - 20.0,
            ty + 10.0,
            13.0,
            COLOR_MUTED,
            z + 2,
            None,
        ));
        nodes.push(SceneNode::Rect {
            x: gx + 1.0,
            y: gy + 84.0,
            width: gw - 2.0,
            height: 1.0,
            color_rgba: COLOR_BORDER,
            z_index: z + 1,
        });
        nodes.push(text_node_weighted(
            "Show getting started guide in sidebar",
            gx + SETTINGS_CARD_PAD,
            gy + 116.0,
            14.0,
            COLOR_TEXT,
            z + 1,
            Some(900.0),
            500,
        ));
        nodes.push(text_node(
            "Display the onboarding checklist in the sidebar.",
            gx + SETTINGS_CARD_PAD,
            gy + 138.0,
            13.0,
            COLOR_MUTED,
            z + 1,
            Some(900.0),
        ));
        let (sx, sy, sw, sh) = settings_general_guide_switch_rect();
        let on = self.settings_guide_sidebar.unwrap_or(true);
        nodes.push(rounded(
            sx,
            sy,
            sw,
            sh,
            sh / 2.0,
            if on { COLOR_RING } else { COLOR_TRACK },
            Rgba::TRANSPARENT,
            0.0,
            z + 1,
        ));
        nodes.push(SceneNode::Circle {
            cx: if on { sx + sw - 11.0 } else { sx + 11.0 },
            cy: sy + sh / 2.0,
            radius: 8.0,
            fill_rgba: COLOR_WHITE,
            stroke_rgba: Rgba::TRANSPARENT,
            stroke_width: 0.0,
            stroke_align: StrokeAlign::Inside,
            z_index: z + 2,
        });
        // The theme select's open popup (React's SelectContent).
        if self.settings_theme_menu {
            let (mx, my, mw, mh) = settings_general_theme_menu_rect();
            nodes.push(SceneNode::Shadow {
                x: mx,
                y: my,
                width: mw,
                height: mh,
                radius: 10.0,
                color_rgba: COLOR_SHADOW,
                offset_x: 0.0,
                offset_y: 6.0,
                blur_radius: 24.0,
                spread: 0.0,
                z_index: z + 3,
            });
            nodes.push(rounded(
                mx,
                my,
                mw,
                mh,
                10.0,
                COLOR_WHITE,
                Rgba::TRANSPARENT,
                0.0,
                z + 4,
            ));
            for (index, (value, label)) in SETTINGS_THEME_OPTIONS
                .iter()
                .zip(SETTINGS_THEME_LABELS.iter())
                .enumerate()
            {
                let ry = my + 4.0 + index as f64 * SETTINGS_THEME_MENU_ROW_H;
                let active = self.settings_theme.as_deref().unwrap_or("system") == *value;
                nodes.push(text_node_weighted(
                    label,
                    mx + 16.0,
                    ry + 10.0,
                    13.0,
                    COLOR_TEXT,
                    z + 5,
                    None,
                    if active { 600 } else { 400 },
                ));
            }
        }
    }

    /// The notifications page (the EmailPreferencesCard: the h3 "Email",
    /// the card's divide-y rows with the schema's copy and the switches).
    fn paint_settings_notifications(&mut self, nodes: &mut Vec<SceneNode>, z: i64) {
        self.paint_settings_page_title(
            nodes,
            z,
            "Notifications",
            "Choose which notifications also reach you by email.",
        );
        nodes.push(text_node_weighted(
            "Email",
            SETTINGS_CONTENT_X,
            SETTINGS_PAGE_TOP,
            15.0,
            COLOR_TEXT,
            z,
            None,
            500,
        ));
        let card_y = SETTINGS_NOTIF_CARD_Y;
        let card_h = SETTINGS_NOTIF_ROW_PITCH * SETTINGS_NOTIF_ROW_COUNT as f64 + 8.0;
        self.paint_settings_card(nodes, z, (SETTINGS_CONTENT_X, card_y, 1322.0, card_h));
        let Some(prefs) = self.settings_notifications.clone() else {
            nodes.push(text_node(
                "Loading…",
                SETTINGS_CONTENT_X + SETTINGS_CARD_PAD,
                card_y + 24.0,
                13.0,
                COLOR_MUTED,
                z + 1,
                None,
            ));
            return;
        };
        for (index, (group, label, description)) in SETTINGS_EMAIL_GROUPS.iter().enumerate() {
            let Some(row) = prefs.iter().find(|row| &row.group == group) else {
                continue;
            };
            let (_, ry, _, _) = settings_notification_row_rect(index);
            // The divide-y rule's separator above every row after the first.
            if index > 0 {
                nodes.push(SceneNode::Rect {
                    x: SETTINGS_CONTENT_X,
                    y: ry - 4.0,
                    width: 1322.0,
                    height: 1.0,
                    color_rgba: COLOR_BORDER,
                    z_index: z + 1,
                });
            }
            nodes.push(text_node_weighted(
                label,
                SETTINGS_CONTENT_X + SETTINGS_CARD_PAD,
                ry + 6.0,
                14.0,
                COLOR_TEXT,
                z + 1,
                Some(900.0),
                500,
            ));
            nodes.push(text_node(
                description,
                SETTINGS_CONTENT_X + SETTINGS_CARD_PAD,
                ry + 28.0,
                12.0,
                COLOR_MUTED,
                z + 1,
                Some(900.0),
            ));
            let (sx, sy, sw, sh) =
                settings_notification_switch_rect(index).expect("row within the schema");
            let on = row.enabled;
            nodes.push(rounded(
                sx,
                sy,
                sw,
                sh,
                sh / 2.0,
                if on { COLOR_RING } else { COLOR_TRACK },
                Rgba::TRANSPARENT,
                0.0,
                z + 1,
            ));
            nodes.push(SceneNode::Circle {
                cx: if on { sx + sw - 11.0 } else { sx + 11.0 },
                cy: sy + sh / 2.0,
                radius: 8.0,
                fill_rgba: COLOR_WHITE,
                stroke_rgba: Rgba::TRANSPARENT,
                stroke_width: 0.0,
                stroke_align: StrokeAlign::Inside,
                z_index: z + 2,
            });
        }
    }

    /// The onboarding page (the GettingStartedSettingsCard: the progress
    /// box, the labels, and the Reset progress affordance behind its own
    /// confirmation).
    fn paint_settings_onboarding(&mut self, nodes: &mut Vec<SceneNode>, z: i64) {
        self.paint_settings_page_title(
            nodes,
            z,
            "Onboarding",
            "Configure the getting started guide and onboarding experience.",
        );
        let (cx, cy, cw, ch) = settings_onboarding_card_rect();
        self.paint_settings_card(nodes, z, (cx, cy, cw, ch));
        nodes.push(text_node_weighted(
            "Getting started",
            cx + SETTINGS_CARD_PAD,
            cy + 20.0,
            15.0,
            COLOR_TEXT,
            z + 1,
            None,
            600,
        ));
        nodes.push(text_node(
            "Track your onboarding progress and open the getting started guide.",
            cx + SETTINGS_CARD_PAD,
            cy + 44.0,
            13.0,
            COLOR_MUTED,
            z + 1,
            Some(900.0),
        ));
        let Some(onboarding) = self.settings_onboarding.clone() else {
            nodes.push(text_node(
                "Loading…",
                cx + SETTINGS_CARD_PAD,
                cy + 76.0,
                13.0,
                COLOR_MUTED,
                z + 1,
                None,
            ));
            return;
        };
        let (bx, by, bw, bh) = SETTINGS_ONBOARDING_BOX;
        nodes.push(rounded(
            bx,
            by,
            bw,
            bh,
            8.0,
            Rgba(238, 238, 233, 128),
            COLOR_BORDER,
            1.0,
            z + 1,
        ));
        let pct = if onboarding.total_tasks > 0 {
            ((onboarding.completed_count as f64 / onboarding.total_tasks as f64) * 100.0).round()
        } else {
            0.0
        };
        nodes.push(text_node_weighted(
            &format!("{pct}%"),
            bx + 16.0,
            by + 16.0,
            24.0,
            COLOR_TEXT,
            z + 2,
            None,
            600,
        ));
        nodes.push(text_node_weighted(
            "complete",
            bx + 90.0,
            by + 26.0,
            13.0,
            COLOR_MUTED,
            z + 2,
            None,
            500,
        ));
        let progress_label = if onboarding.is_complete {
            "All tasks complete".to_string()
        } else if onboarding.completed_count == 0 {
            "Not started".to_string()
        } else {
            format!(
                "{} of {} tasks complete",
                onboarding.completed_count, onboarding.total_tasks
            )
        };
        nodes.push(text_node(
            &progress_label,
            bx + 16.0,
            by + 52.0,
            13.0,
            COLOR_MUTED,
            z + 2,
            None,
        ));
        nodes.push(rounded(
            bx + 16.0,
            by + bh - 24.0,
            bw - 32.0,
            6.0,
            3.0,
            COLOR_TRACK,
            Rgba::TRANSPARENT,
            0.0,
            z + 2,
        ));
        nodes.push(rounded(
            bx + 16.0,
            by + bh - 24.0,
            ((bw - 32.0) * pct / 100.0).max(if pct > 0.0 { 1.5 } else { 0.0 }),
            6.0,
            3.0,
            COLOR_RING,
            Rgba::TRANSPARENT,
            0.0,
            z + 3,
        ));
        // The bottom row: the guide sidebar's switch (the General page's
        // same setting), the Reset progress ghost (disabled at zero
        // progress — the disabled button paints muted and executes
        // nothing), and the Open guide button (React's default variant —
        // the primary fill).
        let (sx, sy, sw, sh) = settings_onboarding_guide_switch_rect();
        let guide_on = self.settings_guide_sidebar.unwrap_or(true);
        nodes.push(rounded(
            sx,
            sy,
            sw,
            sh,
            sh / 2.0,
            if guide_on { COLOR_RING } else { COLOR_TRACK },
            Rgba::TRANSPARENT,
            0.0,
            z + 1,
        ));
        nodes.push(SceneNode::Circle {
            cx: if guide_on { sx + sw - 11.0 } else { sx + 11.0 },
            cy: sy + sh / 2.0,
            radius: 8.0,
            fill_rgba: COLOR_WHITE,
            stroke_rgba: Rgba::TRANSPARENT,
            stroke_width: 0.0,
            stroke_align: StrokeAlign::Inside,
            z_index: z + 2,
        });
        nodes.push(text_node(
            "Show guide in sidebar",
            sx + sw + 10.0,
            sy + 2.0,
            13.0,
            COLOR_MUTED,
            z + 1,
            None,
        ));
        let enabled = onboarding.completed_count > 0;
        let (rx, ry, rw, rh) = settings_onboarding_reset_rect();
        nodes.push(rounded(
            rx,
            ry,
            rw,
            rh,
            6.0,
            COLOR_WHITE,
            if enabled {
                COLOR_BORDER
            } else {
                Rgba(220, 218, 210, 128)
            },
            1.0,
            z + 1,
        ));
        nodes.push(centered_text(
            "Reset progress",
            rx,
            ry + 8.0,
            rw,
            16.0,
            13.0,
            if enabled { COLOR_TEXT } else { COLOR_MUTED },
            z + 2,
        ));
        let (ox, oy, ow, oh) = settings_onboarding_open_guide_rect();
        nodes.push(rounded(
            ox,
            oy,
            ow,
            oh,
            6.0,
            COLOR_PRIMARY,
            Rgba::TRANSPARENT,
            0.0,
            z + 1,
        ));
        nodes.push(centered_text(
            "Open guide",
            ox,
            oy + 8.0,
            ow,
            16.0,
            13.0,
            COLOR_WHITE,
            z + 2,
        ));
    }

    /// The reset confirmation (React's DialogContent: the title, the
    /// description, and the outline Cancel beside the primary Reset).
    fn paint_settings_confirm(&mut self, nodes: &mut Vec<SceneNode>, z: i64) {
        let (dx, dy, dw, dh) = SETTINGS_CONFIRM_BOX;
        nodes.push(SceneNode::Shadow {
            x: dx,
            y: dy,
            width: dw,
            height: dh,
            radius: 16.0,
            color_rgba: COLOR_SHADOW,
            offset_x: 0.0,
            offset_y: 8.0,
            blur_radius: 32.0,
            spread: 0.0,
            z_index: Z_DIALOG_BAND,
        });
        nodes.push(rounded(
            dx,
            dy,
            dw,
            dh,
            16.0,
            COLOR_WHITE,
            Rgba::TRANSPARENT,
            0.0,
            z,
        ));
        nodes.push(text_node_weighted(
            "Reset getting started progress?",
            dx + 20.0,
            dy + 24.0,
            14.0,
            COLOR_TEXT,
            z + 1,
            Some(dw - 40.0),
            600,
        ));
        nodes.push(text_node(
            "Your checklist will restart from the beginning.",
            dx + 20.0,
            dy + 50.0,
            13.0,
            COLOR_MUTED,
            z + 1,
            Some(dw - 40.0),
        ));
        let (cancel, reset) = settings_confirm_button_rects();
        nodes.push(rounded(
            cancel.0,
            cancel.1,
            cancel.2,
            cancel.3,
            6.0,
            COLOR_WHITE,
            COLOR_BORDER,
            1.0,
            z + 1,
        ));
        nodes.push(centered_text(
            "Cancel",
            cancel.0,
            cancel.1 + 8.0,
            cancel.2,
            16.0,
            13.0,
            COLOR_TEXT,
            z + 2,
        ));
        nodes.push(rounded(
            reset.0,
            reset.1,
            reset.2,
            reset.3,
            6.0,
            COLOR_RING,
            Rgba::TRANSPARENT,
            0.0,
            z + 1,
        ));
        nodes.push(centered_text(
            "Reset",
            reset.0,
            reset.1 + 8.0,
            reset.2,
            16.0,
            13.0,
            COLOR_WHITE,
            z + 2,
        ));
    }

    /// The integrations page (the org render's per-service cards, or the
    /// sandbox upsell's banner and group cards; the connect/reconnect
    /// actions ride the integration OAuth flows — a follow-up lane).
    fn paint_settings_integrations(&mut self, nodes: &mut Vec<SceneNode>, z: i64) {
        self.paint_settings_page_title(
            nodes,
            z,
            "Integrations",
            "Connect your apps and services to Nomic.",
        );
        let Some(page) = self.settings_integrations.clone() else {
            nodes.push(text_node(
                "Loading…",
                SETTINGS_CONTENT_X,
                SETTINGS_PAGE_TOP,
                13.0,
                COLOR_MUTED,
                z,
                None,
            ));
            return;
        };
        if page.sandbox {
            // The upsell banner (border-primary/20 bg-primary/10): the
            // headline, the Business & Enterprise badge, the copy, and
            // the Implement Nomic CTA (the sales dialog is the platform
            // upsell lane's — the banner paints, the CTA is a follow-up).
            nodes.push(rounded(
                SETTINGS_CONTENT_X,
                SETTINGS_PAGE_TOP,
                1322.0,
                120.0,
                12.0,
                Rgba(105, 154, 137, 26),
                Rgba(105, 154, 137, 51),
                1.0,
                z,
            ));
            nodes.push(text_node_weighted(
                "Integrations",
                SETTINGS_CONTENT_X + SETTINGS_CARD_PAD,
                SETTINGS_PAGE_TOP + 20.0,
                18.0,
                COLOR_TEXT,
                z + 1,
                None,
                500,
            ));
            nodes.push(rounded(
                SETTINGS_CONTENT_X + SETTINGS_CARD_PAD + 118.0,
                SETTINGS_PAGE_TOP + 18.0,
                168.0,
                24.0,
                6.0,
                Rgba(107, 158, 107, 36),
                Rgba::TRANSPARENT,
                0.0,
                z + 1,
            ));
            nodes.push(text_node(
                "Business & Enterprise",
                SETTINGS_CONTENT_X + SETTINGS_CARD_PAD + 128.0,
                SETTINGS_PAGE_TOP + 23.0,
                12.0,
                COLOR_TEXT,
                z + 2,
                None,
            ));
            nodes.push(text_node(
                "Connect the systems your firm already runs — project delivery, file storage, and communications — so Nomic works on live data. Available on Business and Enterprise.",
                SETTINGS_CONTENT_X + SETTINGS_CARD_PAD,
                SETTINGS_PAGE_TOP + 56.0,
                13.0,
                COLOR_MUTED,
                z + 1,
                Some(1000.0),
            ));
            // The three group cards (Project delivery, Project
            // communications, File systems) with their service rows.
            let groups: [(&str, &str, &[&str]); 3] = [
                (
                    "Project delivery",
                    "Nomic works against live drawings, specs, and project files in Autodesk, Fieldwire, and ProjectWise — so assistants and workflows run on the systems your teams already use.",
                    &["Autodesk Construction Cloud", "Fieldwire", "ProjectWise"],
                ),
                (
                    "Project communications",
                    "Bring email into Nomic so assistants can work from project conversations — drafting replies, triaging threads, and starting workflows from the same places your firm coordinates.",
                    &["Outlook", "Gmail"],
                ),
                (
                    "File systems",
                    "Keep documents in SharePoint and Egnyte. Nomic connects to the source of truth instead of asking you to re-upload project data.",
                    &["SharePoint", "Egnyte"],
                ),
            ];
            let mut gy = SETTINGS_PAGE_TOP + 120.0 + 24.0;
            for (title, description, services) in groups {
                let card_h = 64.0 + services.len() as f64 * 52.0 + 16.0;
                self.paint_settings_card(nodes, z, (SETTINGS_CONTENT_X, gy, 1322.0, card_h));
                nodes.push(text_node_weighted(
                    title,
                    SETTINGS_CONTENT_X + SETTINGS_CARD_PAD,
                    gy + 18.0,
                    15.0,
                    COLOR_TEXT,
                    z + 1,
                    None,
                    600,
                ));
                nodes.push(text_node(
                    description,
                    SETTINGS_CONTENT_X + SETTINGS_CARD_PAD,
                    gy + 42.0,
                    13.0,
                    COLOR_MUTED,
                    z + 1,
                    Some(1200.0),
                ));
                nodes.push(SceneNode::Rect {
                    x: SETTINGS_CONTENT_X,
                    y: gy + 66.0,
                    width: 1322.0,
                    height: 1.0,
                    color_rgba: COLOR_BORDER,
                    z_index: z + 1,
                });
                for (index, service) in services.iter().enumerate() {
                    let row_y = gy + 74.0 + index as f64 * 52.0;
                    nodes.push(rounded(
                        SETTINGS_CONTENT_X + SETTINGS_CARD_PAD,
                        row_y + 8.0,
                        28.0,
                        28.0,
                        6.0,
                        COLOR_TRACK,
                        Rgba::TRANSPARENT,
                        0.0,
                        z + 1,
                    ));
                    nodes.push(text_node_weighted(
                        service,
                        SETTINGS_CONTENT_X + SETTINGS_CARD_PAD + 44.0,
                        row_y + 13.0,
                        13.0,
                        COLOR_TEXT,
                        z + 1,
                        Some(1000.0),
                        500,
                    ));
                }
                gy += card_h + 16.0;
            }
        } else {
            // The org render: one card per service with its account rows
            // (the sign-in states the card carries).
            let mut cy = SETTINGS_PAGE_TOP;
            for (service, rows) in &page.rows {
                let card_h = 88.0 + rows.len() as f64 * 44.0;
                self.paint_settings_card(nodes, z, (SETTINGS_CONTENT_X, cy, 1322.0, card_h));
                nodes.push(text_node_weighted(
                    service.as_deref().unwrap_or("Integration"),
                    SETTINGS_CONTENT_X + SETTINGS_CARD_PAD,
                    cy + 20.0,
                    15.0,
                    COLOR_TEXT,
                    z + 1,
                    None,
                    600,
                ));
                for (index, row) in rows.iter().enumerate() {
                    let row_y = cy + 56.0 + index as f64 * 44.0;
                    let needs_reauth = row
                        .get("metadata")
                        .and_then(|metadata| metadata.get("needsReauth"))
                        .and_then(Value::as_bool)
                        .unwrap_or(false);
                    nodes.push(text_node(
                        row.get("id").and_then(Value::as_str).unwrap_or("Account"),
                        SETTINGS_CONTENT_X + SETTINGS_CARD_PAD,
                        row_y + 6.0,
                        13.0,
                        COLOR_MUTED,
                        z + 1,
                        Some(700.0),
                    ));
                    if needs_reauth {
                        nodes.push(rounded(
                            SETTINGS_CONTENT_RIGHT - SETTINGS_CARD_PAD - 104.0,
                            row_y,
                            104.0,
                            28.0,
                            6.0,
                            COLOR_WHITE,
                            COLOR_BORDER,
                            1.0,
                            z + 1,
                        ));
                        nodes.push(centered_text(
                            "Reconnect",
                            SETTINGS_CONTENT_RIGHT - SETTINGS_CARD_PAD - 104.0,
                            row_y + 6.0,
                            104.0,
                            16.0,
                            12.0,
                            COLOR_TEXT,
                            z + 2,
                        ));
                    } else {
                        nodes.push(text_node(
                            "✓ Ready",
                            SETTINGS_CONTENT_RIGHT - SETTINGS_CARD_PAD - 70.0,
                            row_y + 6.0,
                            12.0,
                            COLOR_MUTED,
                            z + 1,
                            None,
                        ));
                    }
                }
                cy += card_h + 16.0;
            }
        }
    }

    /// The MCPs page (the catalog's rows: the installed/not-installed
    /// plugins with the member auth's labels; the add/detail dialogs are
    /// the MCP dialogs lane's follow-up).
    fn paint_settings_mcps(&mut self, nodes: &mut Vec<SceneNode>, z: i64) {
        self.paint_settings_page_title(
            nodes,
            z,
            "MCPs",
            "Connect MCPs, then choose which ones the assistant may use.",
        );
        let Some(plugins) = self.settings_mcp_plugins.clone() else {
            nodes.push(text_node(
                "Loading…",
                SETTINGS_CONTENT_X,
                SETTINGS_PAGE_TOP,
                13.0,
                COLOR_MUTED,
                z,
                None,
            ));
            return;
        };
        let mut cy = SETTINGS_PAGE_TOP;
        for plugin in &plugins {
            let installed = settings_mcp_installed(plugin);
            let auth = settings_mcp_auth(plugin);
            let name = plugin.get("name").and_then(Value::as_str).unwrap_or("MCP");
            let subtitle = plugin
                .get("description")
                .and_then(Value::as_str)
                .unwrap_or("");
            let card_h = 84.0;
            self.paint_settings_card(nodes, z, (SETTINGS_CONTENT_X, cy, 1322.0, card_h));
            nodes.push(rounded(
                SETTINGS_CONTENT_X + SETTINGS_CARD_PAD,
                cy + 20.0,
                32.0,
                32.0,
                8.0,
                COLOR_TRACK,
                Rgba::TRANSPARENT,
                0.0,
                z + 1,
            ));
            nodes.push(text_node_weighted(
                name,
                SETTINGS_CONTENT_X + SETTINGS_CARD_PAD + 44.0,
                cy + 20.0,
                14.0,
                COLOR_TEXT,
                z + 1,
                Some(900.0),
                500,
            ));
            if !subtitle.is_empty() {
                nodes.push(text_node(
                    subtitle,
                    SETTINGS_CONTENT_X + SETTINGS_CARD_PAD + 44.0,
                    cy + 42.0,
                    12.0,
                    COLOR_MUTED,
                    z + 1,
                    Some(1000.0),
                ));
            }
            if installed && auth == "ready" {
                nodes.push(text_node(
                    "✓ Ready",
                    SETTINGS_CONTENT_RIGHT - SETTINGS_CARD_PAD - 70.0,
                    cy + 32.0,
                    12.0,
                    COLOR_MUTED,
                    z + 1,
                    None,
                ));
            } else if installed {
                let label = settings_mcp_authorize_label(auth);
                nodes.push(rounded(
                    SETTINGS_CONTENT_RIGHT - SETTINGS_CARD_PAD - 104.0,
                    cy + 26.0,
                    104.0,
                    28.0,
                    6.0,
                    COLOR_WHITE,
                    COLOR_BORDER,
                    1.0,
                    z + 1,
                ));
                nodes.push(centered_text(
                    label,
                    SETTINGS_CONTENT_RIGHT - SETTINGS_CARD_PAD - 104.0,
                    cy + 32.0,
                    104.0,
                    16.0,
                    12.0,
                    COLOR_TEXT,
                    z + 2,
                ));
            } else {
                nodes.push(rounded(
                    SETTINGS_CONTENT_RIGHT - SETTINGS_CARD_PAD - 104.0,
                    cy + 26.0,
                    104.0,
                    28.0,
                    6.0,
                    COLOR_WHITE,
                    COLOR_BORDER,
                    1.0,
                    z + 1,
                ));
                nodes.push(centered_text(
                    "Add",
                    SETTINGS_CONTENT_RIGHT - SETTINGS_CARD_PAD - 104.0,
                    cy + 32.0,
                    104.0,
                    16.0,
                    12.0,
                    COLOR_TEXT,
                    z + 2,
                ));
            }
            cy += card_h + 12.0;
        }
    }

    /// The usage page (the range shell's header + the preset chips, the
    /// three summary tiles, the daily-spend chart, and the breakdown
    /// card; the activity card waits on the sessions lane).
    fn paint_settings_usage(&mut self, nodes: &mut Vec<SceneNode>, z: i64) {
        self.paint_settings_page_title(
            nodes,
            z,
            "Usage",
            "Your AI spend across sessions and workflows.",
        );
        // The preset chips (React's QuickSelectButtonGroup at the header's
        // right; the active preset carries the filled treatment).
        let active = self
            .settings_usage
            .as_ref()
            .and_then(|usage| usage.preset.clone())
            .unwrap_or_else(|| "30d".to_string());
        for (preset, (px, py, pw, ph)) in settings_usage_preset_rects() {
            let is_active = preset == active;
            nodes.push(rounded(
                px,
                py,
                pw,
                ph,
                6.0,
                if is_active { COLOR_TRACK } else { COLOR_WHITE },
                COLOR_BORDER,
                1.0,
                z,
            ));
            nodes.push(centered_text(
                preset,
                px,
                py + 8.0,
                pw,
                16.0,
                12.0,
                COLOR_TEXT,
                z + 1,
            ));
        }
        let Some(usage) = self.settings_usage.clone() else {
            nodes.push(text_node(
                "Loading…",
                SETTINGS_CONTENT_X,
                SETTINGS_PAGE_TOP,
                13.0,
                COLOR_MUTED,
                z,
                None,
            ));
            return;
        };
        // The three tiles (the allowance tile's label/amount/detail, the
        // Spend tile, the Sessions tile).
        let tile_specs: [(f64, f64); 3] = [
            (SETTINGS_CONTENT_X, SETTINGS_PAGE_TOP),
            (
                SETTINGS_CONTENT_X + SETTINGS_TILE_W + 12.0,
                SETTINGS_PAGE_TOP,
            ),
            (
                SETTINGS_CONTENT_X + 2.0 * (SETTINGS_TILE_W + 12.0),
                SETTINGS_PAGE_TOP,
            ),
        ];
        let (allowance_label, allowance_meter, allowance_detail) = usage
            .allowance
            .as_ref()
            .map(settings_describe_allowance)
            .unwrap_or_else(|| ("Spending limit".to_string(), None, String::new()));
        let tile_texts: [(String, String, String); 3] = [
            (
                allowance_label,
                match allowance_meter {
                    Some((used, limit)) => format!(
                        "{} / {}",
                        settings_format_cents(used),
                        settings_format_cents(limit)
                    ),
                    None => "No limit".to_string(),
                },
                allowance_detail,
            ),
            (
                "Spend".to_string(),
                settings_format_usd(usage.total_usd),
                settings_spend_delta(usage.total_usd, usage.previous_total_usd, usage.days),
            ),
            (
                "Sessions".to_string(),
                usage.session_count.to_string(),
                if usage.session_count > 0 {
                    format!(
                        "{} average per session",
                        settings_format_usd(usage.session_usd / usage.session_count as f64)
                    )
                } else {
                    "Sessions and workflow runs".to_string()
                },
            ),
        ];
        for ((tx, ty), (label, value, detail)) in tile_specs.iter().zip(tile_texts.iter()) {
            self.paint_settings_card(nodes, z, (*tx, *ty, SETTINGS_TILE_W, SETTINGS_TILE_H));
            nodes.push(text_node(
                label,
                tx + 16.0,
                ty + 16.0,
                13.0,
                COLOR_MUTED,
                z + 1,
                Some(SETTINGS_TILE_W - 32.0),
            ));
            nodes.push(text_node_weighted(
                value,
                tx + 16.0,
                ty + 40.0,
                24.0,
                COLOR_TEXT,
                z + 1,
                Some(SETTINGS_TILE_W - 32.0),
                600,
            ));
            nodes.push(text_node(
                detail,
                tx + 16.0,
                ty + 76.0,
                12.0,
                COLOR_MUTED,
                z + 1,
                Some(SETTINGS_TILE_W - 32.0),
            ));
        }
        if let Some((used, limit)) = allowance_meter {
            let meter_y = tile_specs[0].1 + 100.0;
            nodes.push(rounded(
                tile_specs[0].0 + 16.0,
                meter_y,
                SETTINGS_TILE_W - 32.0,
                6.0,
                3.0,
                COLOR_TRACK,
                Rgba::TRANSPARENT,
                0.0,
                z + 1,
            ));
            let pct = ((used / limit) * 100.0).min(100.0);
            nodes.push(rounded(
                tile_specs[0].0 + 16.0,
                meter_y,
                ((SETTINGS_TILE_W - 32.0) * pct / 100.0).max(1.5),
                6.0,
                3.0,
                COLOR_RING,
                Rgba::TRANSPARENT,
                0.0,
                z + 2,
            ));
        }
        // The daily-spend chart (the bar variant; the empty copy when the
        // window carries no spend).
        let (chx, chy, chw, chh) = settings_usage_chart_card();
        self.paint_settings_card(nodes, z, (chx, chy, chw, chh));
        nodes.push(text_node_weighted(
            "Daily spend",
            chx + 16.0,
            chy + 18.0,
            14.0,
            COLOR_TEXT,
            z + 1,
            None,
            600,
        ));
        nodes.push(text_node(
            "By UTC day",
            chx + 16.0,
            chy + 40.0,
            12.0,
            COLOR_MUTED,
            z + 1,
            None,
        ));
        if usage.daily.is_empty() {
            nodes.push(text_node(
                "No spend in this period",
                chx + 16.0,
                chy + 120.0,
                13.0,
                COLOR_MUTED,
                z + 1,
                Some(chw - 32.0),
            ));
        } else {
            let count = usage.daily.len();
            let spark_y = chy + 72.0;
            let spark_h = chh - 96.0;
            let spark_w = chw - 32.0;
            let gap = 3.0;
            let bar_w = ((spark_w - gap * (count.max(2) - 1) as f64) / count as f64).max(2.0);
            let max = usage
                .daily
                .iter()
                .map(|(_, spend)| *spend)
                .fold(0.0_f64, f64::max);
            for (index, (_, spend)) in usage.daily.iter().enumerate() {
                let bar_h = if max > 0.0 && *spend > 0.0 {
                    ((spend / max) * spark_h).max(3.0)
                } else {
                    2.0
                };
                nodes.push(rounded(
                    chx + 16.0 + index as f64 * (bar_w + gap),
                    spark_y + spark_h - bar_h,
                    bar_w,
                    bar_h,
                    2.0,
                    if *spend > 0.0 {
                        COLOR_RING
                    } else {
                        Rgba(107, 158, 107, 92)
                    },
                    Rgba::TRANSPARENT,
                    0.0,
                    z + 1,
                ));
            }
        }
        // The breakdown card (the family chips + the slice rows' share
        // bars; the selected family rides the published state).
        let (bx, by, bw, bh) = settings_usage_breakdown_card();
        self.paint_settings_card(nodes, z, (bx, by, bw, bh));
        nodes.push(text_node_weighted(
            "Where it went",
            bx + 16.0,
            by + 16.0,
            14.0,
            COLOR_TEXT,
            z + 1,
            None,
            600,
        ));
        nodes.push(text_node(
            "Share of spend in this period",
            bx + 16.0,
            by + 36.0,
            12.0,
            COLOR_MUTED,
            z + 1,
            None,
        ));
        let selected = self
            .settings_usage_breakdown
            .clone()
            .unwrap_or_else(|| "source".to_string());
        for (key, (rx, ry, rw, rh)) in settings_usage_breakdown_rects() {
            let index = SETTINGS_BREAKDOWN_KEYS
                .iter()
                .position(|known| *known == key)
                .unwrap_or(0);
            let is_active = key == selected;
            nodes.push(rounded(
                rx,
                ry,
                rw,
                rh,
                6.0,
                if is_active { COLOR_TRACK } else { COLOR_WHITE },
                COLOR_BORDER,
                1.0,
                z + 1,
            ));
            nodes.push(centered_text(
                SETTINGS_BREAKDOWN_LABELS[index],
                rx,
                ry + 6.0,
                rw,
                16.0,
                12.0,
                COLOR_TEXT,
                z + 2,
            ));
        }
        let slices = usage
            .breakdowns
            .iter()
            .find(|(key, _)| *key == selected)
            .map(|(_, slices)| slices.clone())
            .unwrap_or_default();
        if slices.is_empty() {
            let empty = match selected.as_str() {
                "workflow" => "No workflow runs in this period",
                "project" => "No project spend in this period",
                "model" => "No model usage in this period",
                _ => "No spend in this period",
            };
            nodes.push(text_node(
                empty,
                bx + 16.0,
                by + 110.0,
                13.0,
                COLOR_MUTED,
                z + 1,
                Some(bw - 32.0),
            ));
        } else {
            let total = slices.iter().map(|slice| slice.cost_usd).sum::<f64>();
            let max = slices
                .iter()
                .map(|slice| slice.cost_usd)
                .fold(0.0_f64, f64::max);
            for (index, slice) in slices.iter().take(6).enumerate() {
                let row_y = by + 104.0 + index as f64 * 40.0;
                nodes.push(text_node(
                    slice.label.as_deref().unwrap_or("Other"),
                    bx + 16.0,
                    row_y,
                    13.0,
                    COLOR_TEXT,
                    z + 1,
                    Some(bw - 160.0),
                ));
                nodes.push(text_node_weighted(
                    &settings_format_usd(slice.cost_usd),
                    bx + bw - 120.0,
                    row_y,
                    13.0,
                    COLOR_TEXT,
                    z + 1,
                    Some(70.0),
                    600,
                ));
                let share = if total > 0.0 {
                    slice.cost_usd / total
                } else {
                    0.0
                };
                nodes.push(text_node(
                    &if share > 0.0 && share < 0.005 {
                        "<1%".to_string()
                    } else {
                        format!("{:.0}%", share * 100.0)
                    },
                    bx + bw - 52.0,
                    row_y,
                    12.0,
                    COLOR_MUTED,
                    z + 1,
                    Some(36.0),
                ));
                nodes.push(rounded(
                    bx + 16.0,
                    row_y + 20.0,
                    bw - 32.0,
                    6.0,
                    3.0,
                    COLOR_TRACK,
                    Rgba::TRANSPARENT,
                    0.0,
                    z + 1,
                ));
                nodes.push(rounded(
                    bx + 16.0,
                    row_y + 20.0,
                    ((bw - 32.0) * (if max > 0.0 { slice.cost_usd / max } else { 0.0 })).max(1.5),
                    6.0,
                    3.0,
                    Rgba(105, 154, 137, 204),
                    Rgba::TRANSPARENT,
                    0.0,
                    z + 2,
                ));
            }
        }
    }
}
