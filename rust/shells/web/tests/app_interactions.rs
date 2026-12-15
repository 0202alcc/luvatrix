//! Native-only: the app-native interaction tests exercise the portable
//! core directly (wasm32 test-target builds skip this file; the wasm
//! surface is exercised end to end by the browser pin lane).
#![cfg(not(target_arch = "wasm32"))]

//! The app-native interaction layer (Alec's Dec 13 port commission, with
//! the 11:1x review corrections folded in as requirements): the
//! commissioned Nomic interactions — composer focus/typing, submit, thread,
//! menus, search, collapse, sidebar/row selection — live in Rust, owned by
//! [`AppInteractions`], and render as scene v0 overlay nodes composed onto
//! the base frame (the wasm renderer draws them in-canvas; no DOM overlay).
//!
//! Port requirements encoded here, test-first:
//! - bubbles match the PAINTED composer card's left AND right edges exactly
//!   (the 11:1x defect: the DOM guard asserted the container, not the ink);
//! - a real-chat layout: once a message is sent the welcome headline hides,
//!   the composer card docks at the bottom, and the thread fills the main
//!   column ABOVE the composer (both frames);
//! - desktop collapse genuinely re-layouts: sidebar nodes hide, the main
//!   column recenters into the reclaimed width, background bands extend;
//! - the model chip keeps its painted chevron after a selection;
//! - the composer card keeps symmetric side margins on the phone (>= 12px
//!   each side, matching the real frame's 16/17px);
//! - control rects are the REAL Nomic app frames' rects (mobile 390x844,
//!   desktop 1920x1080), including the mobile model affordance at the
//!   painted icon (300,416), not blank space.

use luvatrix_web::app_interactions::AppInteractions;
use serde_json::Value;

fn mobile() -> AppInteractions {
    AppInteractions::new("mobile".to_string()).expect("mobile frame builds")
}

fn desktop() -> AppInteractions {
    AppInteractions::new("desktop".to_string()).expect("desktop frame builds")
}

fn rect(ix: &AppInteractions, id: &str) -> (f64, f64, f64, f64) {
    let r = ix
        .control_rect(id.to_string())
        .unwrap_or_else(|| panic!("control {id} missing"));
    (r[0], r[1], r[2], r[3])
}

fn center(ix: &AppInteractions, id: &str) -> (f64, f64) {
    let (x, y, w, h) = rect(ix, id);
    (x + w / 2.0, y + h / 2.0)
}

fn tap(ix: &mut AppInteractions, id: &str) -> String {
    let (x, y) = center(ix, id);
    ix.tap(x, y).last_action()
}

fn state(ix: &mut AppInteractions) -> Value {
    serde_json::from_str(&ix.ui_state_json()).expect("ui state parses")
}

fn geometry(ix: &mut AppInteractions) -> Value {
    state(ix)["geometry"].clone()
}

fn register_test_font(ix: &mut AppInteractions) {
    let bytes = std::fs::read(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../../../assets/fonts/Phosphor.ttf"
    ))
    .expect("repo test font readable");
    ix.set_font_bytes("Switzer-Regular.ttf".to_string(), bytes)
        .expect("font registers");
}

/// A representative desktop base at the REAL frame coordinates: sidebar
/// column, main background bands, home pill, welcome headline, and the
/// painted composer card cluster (card, placeholder, chip label + chevron,
/// send) — the node shapes the compose-time layout surgery classifies.
fn representative_desktop_base() -> String {
    r#"{
      "version": 0,
      "frame": {
        "revision": 1,
        "logical_width": 1920,
        "logical_height": 1080,
        "display_width": 1920,
        "display_height": 1080,
        "ts_ns": 0,
        "nodes": [
          {"type": "clear", "color_rgba": [241, 241, 234, 255]},
          {"type": "rounded_rect", "x": 0, "y": 0, "width": 256, "height": 1080, "radius": 0, "color_rgba": [241, 241, 234, 255], "z_index": 1},
          {"type": "text", "text": "Nomic.", "x": 12, "y": 8, "font_family": "Switzer", "font_size_px": 16, "color_rgba": [38, 43, 39, 255], "z_index": 2},
          {"type": "rect", "x": 256, "y": 0, "width": 1664, "height": 1080, "color_rgba": [250, 250, 249, 255], "z_index": 3},
          {"type": "rounded_rect", "x": 276, "y": 10, "width": 111, "height": 32, "radius": 16, "color_rgba": [255, 255, 255, 255], "z_index": 4},
          {"type": "text", "text": "Home", "x": 312, "y": 16, "font_family": "Switzer", "font_size_px": 14, "color_rgba": [38, 43, 39, 255], "z_index": 5},
          {"type": "text", "text": "Welcome fellow, nice to see you. What\u2019s new?", "x": 844, "y": 424, "font_family": "Switzer", "font_size_px": 24, "color_rgba": [38, 43, 39, 255], "z_index": 6},
          {"type": "shadow", "x": 790, "y": 488, "width": 596, "height": 92, "radius": 16, "color_rgba": [38, 43, 39, 40], "blur_radius": 18, "z_index": 7},
          {"type": "rounded_rect", "x": 790, "y": 488, "width": 596, "height": 92, "radius": 16, "color_rgba": [255, 255, 255, 255], "z_index": 8},
          {"type": "text", "text": "Ask Nomic anything...", "x": 802, "y": 500, "font_family": "Switzer", "font_size_px": 14, "color_rgba": [46, 52, 48, 153], "z_index": 9, "line_height_px": 20, "box_width_px": 135, "box_height_px": 20, "align_vertical": "CENTER"},
          {"type": "text", "text": "Sonnet 4.5", "x": 1230, "y": 542, "font_family": "Switzer", "font_size_px": 13, "color_rgba": [38, 43, 39, 255], "z_index": 10},
          {"type": "image", "image_id": "chevron", "x": 1308, "y": 549, "width": 11, "height": 6, "z_index": 11},
          {"type": "rounded_rect", "x": 1342, "y": 536, "width": 32, "height": 32, "radius": 16, "color_rgba": [230, 239, 230, 255], "z_index": 12}
        ]
      }
    }"#
    .to_string()
}

/// The mobile base: header, welcome, and the painted card cluster at the
/// real mobile coordinates (card 16,356 358x92).
fn representative_mobile_base() -> String {
    r#"{
      "version": 0,
      "frame": {
        "revision": 1,
        "logical_width": 390,
        "logical_height": 844,
        "display_width": 390,
        "display_height": 844,
        "ts_ns": 0,
        "nodes": [
          {"type": "clear", "color_rgba": [250, 250, 249, 255]},
          {"type": "text", "text": "Welcome fellow, nice to see you. What\u2019s new?", "x": 16, "y": 316, "font_family": "Switzer", "font_size_px": 16, "color_rgba": [38, 43, 39, 255], "z_index": 1, "max_width_px": 358},
          {"type": "rounded_rect", "x": 16, "y": 356, "width": 358, "height": 92, "radius": 18, "color_rgba": [255, 255, 255, 255], "z_index": 2},
          {"type": "text", "text": "Ask Nomic anything...", "x": 28, "y": 368, "font_family": "Switzer", "font_size_px": 14, "color_rgba": [46, 52, 48, 153], "z_index": 3, "line_height_px": 20, "box_width_px": 135, "box_height_px": 20, "align_vertical": "CENTER"},
          {"type": "image", "image_id": "model-icon", "x": 300, "y": 416, "width": 12, "height": 9, "z_index": 4}
        ]
      }
    }"#
    .to_string()
}

fn canonical_node(v: &Value) -> Value {
    let node: luvatrix_scene::SceneNode =
        serde_json::from_value(v.clone()).expect("node parses through the schema");
    serde_json::to_value(node).expect("node serializes")
}

fn composed_nodes(composed: &str) -> Vec<Value> {
    serde_json::from_str::<Value>(composed).expect("composed document parses")["frame"]["nodes"]
        .as_array()
        .unwrap()
        .clone()
}

// ── construction and the real-frame control set ─────────────────────────────

#[test]
fn unknown_frame_fails_closed() {
    assert!(AppInteractions::new_native("watchos").is_err());
}

#[test]
fn commissioned_controls_exist_on_both_frames() {
    let mobile_ids: Vec<String> = mobile().control_ids();
    for id in [
        "hamburger",
        "home-pill",
        "composer-input",
        "plus",
        "integrations",
        "model",
        "send",
    ] {
        assert!(mobile_ids.iter().any(|c| c == id), "mobile missing {id}");
    }
    let desktop_ids: Vec<String> = desktop().control_ids();
    for id in [
        "home-pill",
        "sidebar-search",
        "collapse",
        "new-session",
        "drive",
        "workflows",
        "past-rows",
        "profile",
        "composer-input",
        "plus",
        "integrations",
        "model",
        "send",
    ] {
        assert!(desktop_ids.iter().any(|c| c == id), "desktop missing {id}");
    }
}

#[test]
fn the_composer_card_keeps_symmetric_side_margins_on_both_frames() {
    // The painted card rects, measured from the real frames: desktop
    // 790,488 596x92 (centered in the 256..1920 content column); mobile
    // 16,356 358x92 (16px margins both sides). The 11:1x review asked to
    // check the phone's right edge: the margins must be >= 12px and
    // symmetric within the content column on BOTH frames.
    for (mut ix, frame_w) in [(mobile(), 390.0), (desktop(), 1920.0)] {
        let content_left = geometry(&mut ix)["sidebarRight"].as_f64().unwrap();
        let (card_x, _, card_w, _) = rect(&ix, "composer-card");
        let left = card_x - content_left;
        let right = frame_w - (card_x + card_w);
        assert!(left >= 12.0, "frame {frame_w}: left margin {left}");
        assert!(right >= 12.0, "frame {frame_w}: right margin {right}");
        assert!(
            (left - right).abs() <= 4.0,
            "frame {frame_w}: margins not symmetric: {left} vs {right}"
        );
    }
}

// ── hit-testing ──────────────────────────────────────────────────────────────

#[test]
fn hit_testing_maps_real_frame_points_to_controls() {
    let m = mobile();
    assert_eq!(m.hit_test(20.0, 25.0).as_deref(), Some("hamburger"));
    assert_eq!(m.hit_test(100.0, 28.0).as_deref(), Some("home-pill"));
    assert_eq!(m.hit_test(190.0, 380.0).as_deref(), Some("composer-input"));
    assert_eq!(m.hit_test(44.0, 420.0).as_deref(), Some("plus"));
    assert_eq!(m.hit_test(80.0, 420.0).as_deref(), Some("integrations"));
    // The mobile model affordance sits at the PAINTED icon (300,416), not
    // blank space — the 11:1x port correction.
    assert_eq!(m.hit_test(307.0, 418.0).as_deref(), Some("model"));
    assert_eq!(m.hit_test(345.0, 420.0).as_deref(), Some("send"));
    assert_eq!(m.hit_test(195.0, 200.0), None);

    let d = desktop();
    assert_eq!(d.hit_test(330.0, 26.0).as_deref(), Some("home-pill"));
    assert_eq!(d.hit_test(200.0, 26.0).as_deref(), Some("sidebar-search"));
    assert_eq!(d.hit_test(230.0, 26.0).as_deref(), Some("collapse"));
    assert_eq!(d.hit_test(128.0, 66.0).as_deref(), Some("new-session"));
    assert_eq!(d.hit_test(128.0, 95.0).as_deref(), Some("drive"));
    assert_eq!(d.hit_test(128.0, 124.0).as_deref(), Some("workflows"));
    assert_eq!(d.hit_test(1087.0, 510.0).as_deref(), Some("composer-input"));
    assert_eq!(d.hit_test(818.0, 552.0).as_deref(), Some("plus"));
    assert_eq!(d.hit_test(930.0, 552.0).as_deref(), Some("integrations"));
    assert_eq!(d.hit_test(1276.0, 552.0).as_deref(), Some("model"));
    assert_eq!(d.hit_test(1358.0, 552.0).as_deref(), Some("send"));
    assert_eq!(d.hit_test(128.0, 690.0).as_deref(), Some("past-rows"));
}

// ── composer: focus, typing, submit ─────────────────────────────────────────

#[test]
fn composer_focus_and_typing_flow_through_the_state_machine() {
    let mut m = mobile();
    register_test_font(&mut m);
    assert_eq!(tap(&mut m, "composer-input"), "focus");
    assert_eq!(state(&mut m)["focus"], "composer");

    m.insert_text("What can Nomic do?".to_string());
    assert_eq!(state(&mut m)["text"], "What can Nomic do?");
    assert_eq!(state(&mut m)["lastAction"], "type");

    m.blur_composer();
    assert_eq!(state(&mut m)["focus"], Value::Null);
    assert_eq!(state(&mut m)["text"], "What can Nomic do?");
}

#[test]
fn submit_blocked_when_composer_is_empty() {
    let mut m = mobile();
    register_test_font(&mut m);
    tap(&mut m, "composer-input");
    assert_eq!(m.submit().last_action(), "submit-blocked-empty");
    assert_eq!(state(&mut m)["thread"].as_array().map(Vec::len), Some(0));
}

#[test]
fn submit_appends_only_the_user_row_and_returns_the_prompt() {
    // Round 5 (core use): the reply arrives through the session watch
    // frames — submit appends ONLY the user row and hands the text to
    // the glue (launch/followup). The stub reply is gone.
    let mut m = mobile();
    register_test_font(&mut m);
    tap(&mut m, "composer-input");
    m.insert_text("What can Nomic do?".to_string());
    assert_eq!(m.submit().last_action(), "submit:What can Nomic do?");

    let thread = state(&mut m)["thread"].as_array().unwrap().clone();
    assert_eq!(thread.len(), 1, "the user row only — no stub reply");
    assert_eq!(thread[0]["role"], "user");
    assert_eq!(thread[0]["text"], "What can Nomic do?");
    assert_eq!(state(&mut m)["text"], "");
    assert_eq!(m.submit_draft(), None, "an empty draft submits nothing");

    m.insert_text("Second message".to_string());
    assert_eq!(m.submit().last_action(), "submit:Second message");
    assert_eq!(state(&mut m)["thread"].as_array().unwrap().len(), 2);
}

#[test]
fn send_button_submits_and_blocks_like_enter() {
    let mut d = desktop();
    register_test_font(&mut d);
    assert_eq!(tap(&mut d, "send"), "submit-blocked-empty");
    tap(&mut d, "composer-input");
    d.insert_text("Desktop hello".to_string());
    assert_eq!(tap(&mut d, "send"), "submit:Desktop hello");
    assert_eq!(
        state(&mut d)["thread"].as_array().unwrap().len(),
        1,
        "the user row only — the reply arrives via the watch frames"
    );
}

// ── menu states ──────────────────────────────────────────────────────────────

#[test]
fn menus_open_select_and_close_on_both_frames() {
    let mut m = mobile();
    register_test_font(&mut m);
    assert_eq!(tap(&mut m, "plus"), "menu-open:plus");
    assert_eq!(state(&mut m)["menu"], "plus");
    let options = state(&mut m)["menuOptions"].as_array().unwrap().clone();
    assert!(options.len() >= 3);

    let rect = options[0].clone();
    let outcome = m.tap(
        rect["x"].as_f64().unwrap() + rect["width"].as_f64().unwrap() / 2.0,
        rect["y"].as_f64().unwrap() + rect["height"].as_f64().unwrap() / 2.0,
    );
    assert_eq!(
        outcome.last_action(),
        format!("menu-select:plus:{}", rect["label"].as_str().unwrap())
    );
    assert_eq!(state(&mut m)["menu"], Value::Null);
    assert_eq!(state(&mut m)["selection"]["plus"], rect["label"]);

    assert_eq!(tap(&mut m, "hamburger"), "menu-open:hamburger");
    assert_eq!(tap(&mut m, "home-pill"), "menu-open:home-pill");

    let mut d = desktop();
    register_test_font(&mut d);
    assert_eq!(tap(&mut d, "integrations"), "menu-open:integrations");
    assert_eq!(tap(&mut d, "model"), "menu-open:model");
}

#[test]
fn model_selection_keeps_the_painted_chevron_and_updates_the_label() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap(&mut d, "model");
    let options = state(&mut d)["menuOptions"].as_array().unwrap().clone();
    let opus = options
        .iter()
        .find(|o| o["label"] == "Opus 4.5")
        .expect("Opus option exists")
        .clone();
    d.tap(
        opus["x"].as_f64().unwrap() + opus["width"].as_f64().unwrap() / 2.0,
        opus["y"].as_f64().unwrap() + opus["height"].as_f64().unwrap() / 2.0,
    );
    assert_eq!(state(&mut d)["selection"]["model"], "Opus 4.5");

    let chip = geometry(&mut d)["chip"].clone();
    // The chip label mask stops BEFORE the painted chevron (1308,549):
    // the real art keeps its chevron — the 11:1x defect-3b correction.
    assert!(
        chip["x"].as_f64().unwrap() + chip["width"].as_f64().unwrap() <= 1308.0,
        "chip mask {chip:?} covers the painted chevron"
    );

    let nodes: Value = serde_json::from_str(&d.overlay_nodes_json()).unwrap();
    let texts: Vec<&str> = nodes
        .as_array()
        .unwrap()
        .iter()
        .filter_map(|n| n.get("text").and_then(Value::as_str))
        .collect();
    assert!(
        texts.contains(&"Opus 4.5"),
        "chip label in overlays: {nodes}"
    );
}

// ── desktop sidebar: search, collapse, new session, items, rows ─────────────

#[test]
fn sidebar_search_opens_the_dialog_types_and_closes() {
    let mut d = desktop();
    register_test_font(&mut d);
    // Round 17: the search control opens React's SearchChatsDialog — a
    // centered command-palette modal, not an inline sidebar field. The
    // input autofocuses (the glue takes the hidden native input).
    assert_eq!(tap(&mut d, "sidebar-search"), "search-open");
    let s = state(&mut d);
    assert!(s["searchDialog"].is_object(), "the dialog is open");
    assert_eq!(s["searchDialog"]["query"], "");
    assert_eq!(s["focus"], "search-dialog", "the input autofocuses");

    d.insert_text("invoice".to_string());
    assert_eq!(state(&mut d)["searchDialog"]["query"], "invoice");

    // An outside tap closes the dialog; reopening starts empty (React
    // resets the query on open).
    let outcome = d.tap(1087.0, 300.0);
    let s = state(&mut d);
    assert!(
        s["searchDialog"].is_null(),
        "the outside tap closed the dialog"
    );
    assert!(outcome.executed() > 0, "the dismissal re-presents");

    assert_eq!(tap(&mut d, "sidebar-search"), "search-open");
    assert_eq!(
        state(&mut d)["searchDialog"]["query"],
        "",
        "a fresh open starts empty"
    );
}

#[test]
fn collapse_recenters_the_main_column_into_the_reclaimed_width() {
    let mut d = desktop();
    register_test_font(&mut d);
    assert_eq!(tap(&mut d, "collapse"), "sidebar-collapse");
    assert!(state(&mut d)["collapsed"].as_bool().unwrap());

    // Genuine re-layout, not a painted shade: the composed document hides
    // the sidebar nodes, shifts the main column LEFT by half the sidebar
    // (256/2 = 128) so the reclaimed width splits evenly, and extends the
    // main background bands to the full frame.
    let nodes = composed_nodes(&d.compose(representative_desktop_base()).unwrap());
    let texts: Vec<&str> = nodes
        .iter()
        .filter_map(|n| n.get("text").and_then(Value::as_str))
        .collect();
    assert!(!texts.contains(&"Nomic."), "sidebar logo hidden");

    let home: Vec<&Value> = nodes
        .iter()
        .filter(|n| n.get("text") == Some(&Value::from("Home")))
        .collect();
    assert_eq!(home.len(), 1);
    let home_x = home[0]["x"].as_f64().unwrap();
    assert_eq!(home_x, 312.0 - 128.0, "home pill text recenters by -128");

    // The main background band extends to the full frame so no beige band
    // survives on the left.
    let band = nodes
        .iter()
        .find(|n| n["type"] == "rect" && n["height"] == 1080.0)
        .expect("main background band");
    assert_eq!(band["x"], 0.0);
    assert_eq!(band["width"], 1920.0);

    // Sidebar controls are inactive while collapsed.
    assert_eq!(d.hit_test(128.0, 66.0), None);
    assert_eq!(d.hit_test(128.0, 690.0), None);

    // The re-expand affordance works and restores the layout.
    let expand = geometry(&mut d)["expand"].clone();
    let outcome = d.tap(
        expand["x"].as_f64().unwrap() + expand["width"].as_f64().unwrap() / 2.0,
        expand["y"].as_f64().unwrap() + expand["height"].as_f64().unwrap() / 2.0,
    );
    assert_eq!(outcome.last_action(), "sidebar-reexpand");
    assert!(!state(&mut d)["collapsed"].as_bool().unwrap());
    let nodes = composed_nodes(&d.compose(representative_desktop_base()).unwrap());
    let home: Vec<&Value> = nodes
        .iter()
        .filter(|n| n.get("text") == Some(&Value::from("Home")))
        .collect();
    assert_eq!(home[0]["x"].as_f64().unwrap(), 312.0, "home restores");
}

#[test]
fn new_session_clears_the_thread_and_focuses_the_composer() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap(&mut d, "composer-input");
    d.insert_text("hello".to_string());
    d.submit();
    assert_eq!(
        state(&mut d)["thread"].as_array().unwrap().len(),
        1,
        "the user row only"
    );
    d.bind_session("agent-launch-id".to_string());
    assert_eq!(
        state(&mut d)["activeSession"],
        "agent-launch-id",
        "a launched session binds"
    );

    assert_eq!(tap(&mut d, "new-session"), "select:new-session");
    let s = state(&mut d);
    assert_eq!(s["thread"].as_array().unwrap().len(), 0);
    assert!(
        s["activeSession"].is_null(),
        "New Session unbinds the active session"
    );
    assert!(
        s["sessionStatus"].is_null(),
        "New Session clears the session status"
    );
    assert_eq!(s["text"], "");
    assert_eq!(s["focus"], "composer");
}

#[test]
fn sidebar_items_and_past_rows_select_with_visible_highlights() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");
    assert_eq!(tap(&mut d, "drive"), "select:drive");
    assert_eq!(tap(&mut d, "workflows"), "select:workflows");
    assert_eq!(tap(&mut d, "profile"), "select:profile");
    let s = state(&mut d);
    assert_eq!(s["selection"]["drive"], true);
    assert_eq!(s["selection"]["workflows"], true);
    assert_eq!(s["selection"]["profile"], true);

    let (rx, ry, rw, _) = rect(&d, "past-rows");
    let outcome = d.tap(rx + rw / 2.0, ry + 2.0 * 29.0 + 10.0);
    assert_eq!(outcome.last_action(), "select-row:2");
    assert_eq!(state(&mut d)["selection"]["past-row"], 2);
}

// ── the real-chat layout (11:1x requirement 2) ──────────────────────────────

#[test]
fn sending_docks_the_composer_and_hides_the_welcome_headline() {
    let mut d = desktop();
    register_test_font(&mut d);

    // At rest the welcome headline renders and the composer sits mid-frame.
    let at_rest = composed_nodes(&d.compose(representative_desktop_base()).unwrap());
    assert!(at_rest.iter().any(|n| n
        .get("text")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .starts_with("Welcome fellow")));

    tap(&mut d, "composer-input");
    d.insert_text("hello".to_string());
    d.submit();

    let g = geometry(&mut d);
    assert!(g["docked"].as_bool().unwrap(), "docked after first send");
    let (_, card_y, _, card_h) = rect(&d, "composer-card");
    let dock_top = g["dockTop"].as_f64().unwrap();
    assert!(dock_top > card_y, "dock target below the resting card");
    assert!(
        dock_top + card_h <= 1080.0 - 64.0,
        "docked card keeps a bottom margin: {dock_top} + {card_h} > {}",
        1080.0 - 64.0
    );

    let nodes = composed_nodes(&d.compose(representative_desktop_base()).unwrap());
    // The welcome headline is gone.
    assert!(!nodes.iter().any(|n| n
        .get("text")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .starts_with("Welcome fellow")));
    // The painted card moved with the dock (the real card art re-positions).
    let card_node = nodes
        .iter()
        .find(|n| n["type"] == "rounded_rect" && n["width"] == 596.0 && n["radius"] == 16.0)
        .expect("painted card node");
    assert_eq!(card_node["y"].as_f64().unwrap(), dock_top);
    // A persisting card-cluster node moves with the card. (The painted
    // placeholder is intentionally REMOVED while focused — clear-before-
    // paint, pinned by the replacement tests — so the dock move is
    // asserted on the send circle, which no state removes.)
    let send_circle = nodes
        .iter()
        .find(|n| n["type"] == "rounded_rect" && n["width"] == 32.0 && n["radius"] == 16.0)
        .expect("send circle moved with the card");
    assert_eq!(
        send_circle["y"].as_f64().unwrap(),
        536.0 + (dock_top - 488.0)
    );

    // Hit-testing follows the dock: the composer control now lives at the
    // docked position, and the resting position is dead.
    assert_eq!(
        d.hit_test(1087.0, dock_top + 24.0).as_deref(),
        Some("composer-input")
    );
    assert_eq!(d.hit_test(1087.0, 510.0), None);
}

#[test]
fn the_thread_fills_the_main_column_above_the_docked_composer_on_both_frames() {
    for (frame, base) in [
        ("mobile", representative_mobile_base()),
        ("desktop", representative_desktop_base()),
    ] {
        let mut ix = AppInteractions::new(frame.to_string()).unwrap();
        register_test_font(&mut ix);
        tap(&mut ix, "composer-input");
        ix.insert_text("What can Nomic do?".to_string());
        ix.submit();
        ix.bind_session("agent-1".to_string());
        ix.insert_text("Second message".to_string());
        ix.submit();
        // Round 5 (core use): the replies arrive through the session
        // watch frames — two `session.message` finals complete the thread.
        let reply = r#"{"sessionId": "agent-1", "message": {"id": "m-final", "createdAt": "2026-12-14T03:20:00.000Z", "type": "assistant", "text": "I reviewed the standards and summarized them."}}"#;
        ix.apply_watch_frame("session.message".to_string(), reply.to_string());
        let reply = r#"{"sessionId": "agent-1", "message": {"id": "m-final-2", "createdAt": "2026-12-14T03:21:00.000Z", "type": "assistant", "text": "Second reply landed."}}"#;
        ix.apply_watch_frame("session.message".to_string(), reply.to_string());
        assert_eq!(
            state(&mut ix)["thread"].as_array().unwrap().len(),
            4,
            "{frame}"
        );

        let g = geometry(&mut ix);
        let (card_x, _, card_w, _) = rect(&ix, "composer-card");
        let dock_top = g["dockTop"].as_f64().unwrap();
        let column_x = g["thread"]["x"].as_f64().unwrap();
        let column_w = g["thread"]["width"].as_f64().unwrap();

        // Requirement 1: bubbles match the painted card's left AND right
        // edges EXACTLY — asserted on every bubble rect, not a container.
        assert_eq!(column_x, card_x, "{frame}: thread x != card x");
        assert_eq!(column_w, card_w, "{frame}: thread width != card width");
        let bubbles = g["bubbles"].as_array().unwrap();
        assert_eq!(bubbles.len(), 4, "{frame}: bubble count");
        for (i, b) in bubbles.iter().enumerate() {
            let x = b["x"].as_f64().unwrap();
            let w = b["width"].as_f64().unwrap();
            assert_eq!(x, card_x, "{frame}: bubble {i} left edge != card left edge");
            assert_eq!(
                x + w,
                card_x + card_w,
                "{frame}: bubble {i} right edge {} != card right edge {}",
                x + w,
                card_x + card_w
            );
            let y = b["y"].as_f64().unwrap();
            let h = b["height"].as_f64().unwrap();
            // Requirement 2: the thread sits ABOVE the docked composer,
            // below the header.
            assert!(
                y >= g["threadTop"].as_f64().unwrap() - 0.5,
                "{frame}: bubble {i} above thread top"
            );
            assert!(
                y + h <= dock_top - 8.0,
                "{frame}: bubble {i} bottom {} overlaps the docked card top {dock_top}",
                y + h
            );
        }
        // Never under the sidebar (desktop 256; mobile has none).
        assert!(
            column_x >= g["sidebarRight"].as_f64().unwrap() - 0.5,
            "{frame}: under sidebar"
        );

        // Requirement 2, node level on the real base: the welcome hides
        // and the painted card docks on BOTH frames.
        let composed = ix.compose(base.clone()).unwrap();
        let nodes = composed_nodes(&composed);
        assert!(
            !nodes.iter().any(|n| {
                n.get("text")
                    .and_then(|t| t.as_str())
                    .unwrap_or("")
                    .starts_with("Welcome fellow")
            }),
            "{frame}: welcome headline still renders after a send"
        );
        let card_w = ix.control_rect("composer-card".to_string()).unwrap()[2];
        let card_node = nodes
            .iter()
            .find(|n| n["type"] == "rounded_rect" && n["width"] == card_w)
            .unwrap_or_else(|| panic!("{frame}: painted card node missing"));
        assert_eq!(
            card_node["y"].as_f64().unwrap(),
            dock_top,
            "{frame}: painted card docks at dockTop"
        );
    }
}

// ── composition: at-rest pixels untouched, overlays ride on top ─────────────

#[test]
fn compose_at_rest_leaves_the_base_frame_untouched() {
    let mut d = desktop();
    let base = representative_desktop_base();
    let composed = d.compose(base.clone()).expect("compose at rest");
    let base_count = serde_json::from_str::<Value>(&base).unwrap()["frame"]["nodes"]
        .as_array()
        .unwrap()
        .len();
    let composed_nodes = composed_nodes(&composed);
    assert_eq!(
        composed_nodes.len(),
        base_count,
        "no overlays and no surgery at rest — the at-rest checksum is the base frame's"
    );
    assert_eq!(d.overlay_nodes_json(), "[]");
    let base_nodes: Vec<Value> = serde_json::from_str::<Value>(&base).unwrap()["frame"]["nodes"]
        .as_array()
        .unwrap()
        .clone();
    for (i, node) in base_nodes.iter().enumerate() {
        assert_eq!(
            canonical_node(&composed_nodes[i]),
            canonical_node(node),
            "at-rest node {i} identical through the schema — the render is the base's"
        );
    }
}

#[test]
fn compose_keeps_every_surviving_base_node_in_order() {
    use std::collections::HashSet;

    let mut d = desktop();
    register_test_font(&mut d);
    tap(&mut d, "composer-input");
    d.insert_text("hello".to_string());
    d.submit();

    let dock_top = geometry(&mut d)["dockTop"].as_f64().unwrap();
    let dock_shift = dock_top - 488.0;

    let base = representative_desktop_base();
    let base_nodes: Vec<Value> = serde_json::from_str::<Value>(&base).unwrap()["frame"]["nodes"]
        .as_array()
        .unwrap()
        .clone();
    let nodes = composed_nodes(&d.compose(base).unwrap());

    // Removed by design in this state: the hidden welcome headline AND the
    // painted composer placeholder (the focused overlay replaces it —
    // clear-before-paint).
    let survivors: Vec<&Value> = base_nodes
        .iter()
        .filter(|n| {
            let text = n.get("text").and_then(|t| t.as_str()).unwrap_or("");
            !(text.starts_with("Welcome fellow") || text == "Ask Nomic anything...")
        })
        .collect();

    let mut present: HashSet<String> = nodes
        .iter()
        .map(|n| canonical_node(n).to_string())
        .collect();
    for survivor in &survivors {
        let resting = canonical_node(survivor).to_string();
        let mut moved = serde_json::from_value::<luvatrix_scene::SceneNode>((**survivor).clone())
            .expect("survivor parses");
        // The dock shift is the only y translation; x is untouched (no
        // collapse in this test).
        match &mut moved {
            luvatrix_scene::SceneNode::Text { y, .. }
            | luvatrix_scene::SceneNode::Rect { y, .. }
            | luvatrix_scene::SceneNode::RoundedRect { y, .. }
            | luvatrix_scene::SceneNode::Shadow { y, .. }
            | luvatrix_scene::SceneNode::Image { y, .. } => *y += dock_shift,
            luvatrix_scene::SceneNode::Circle { cy, .. } => *cy += dock_shift,
            luvatrix_scene::SceneNode::ShaderRect { y, .. } => *y += dock_shift,
            luvatrix_scene::SceneNode::Clear { .. } => {}
        }
        // The same canonical form as `present` holds (value-map key order,
        // not struct declaration order).
        let moved_json = serde_json::to_value(&moved).unwrap().to_string();
        assert!(
            present.remove(&resting) || present.remove(&moved_json),
            "base node {:?} missing from the composed frame (resting or docked)",
            survivor["type"]
        );
    }

    // Everything unmatched is an overlay, and overlays sit above the art.
    assert_eq!(
        present.len(),
        nodes.len() - survivors.len(),
        "every non-overlay node is a matched base survivor"
    );
    for node in &nodes {
        if present.contains(&canonical_node(node).to_string()) {
            if let Some(z) = node.get("z_index").and_then(Value::as_i64) {
                assert!(z >= 9000, "overlay z {z} must sit above the art");
            }
        }
    }
}

#[test]
fn compose_fails_closed_on_an_invalid_base_document() {
    let mut d = desktop();
    assert!(d.compose_native("{ not json").is_err());
}

// ── clear-before-paint: replaced labels never stack (Alec's Dec 13
// 11:5x catch) ──────────────────────────────────────────────────────────────
//
// The renderer paints every text node in a separate pass AFTER all shapes
// (headless.rs splits text out of the frame), so a shape mask can never
// hide painted text — the chip drew "Opus 4.5" over "Sonnet 4.5" and the
// focused composer drew its placeholder beside the painted one. The
// correct clear-before-paint is node-level: compose REMOVES the painted
// text an overlay replaces. These tests pin the class.

#[test]
fn chip_selection_replaces_the_painted_label_instead_of_stacking() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap(&mut d, "model");
    let options = state(&mut d)["menuOptions"].as_array().unwrap().clone();
    let opus = options
        .iter()
        .find(|o| o["label"] == "Opus 4.5")
        .expect("Opus option exists")
        .clone();
    d.tap(
        opus["x"].as_f64().unwrap() + opus["width"].as_f64().unwrap() / 2.0,
        opus["y"].as_f64().unwrap() + opus["height"].as_f64().unwrap() / 2.0,
    );

    let nodes = composed_nodes(&d.compose(representative_desktop_base()).unwrap());
    let texts: Vec<&str> = nodes
        .iter()
        .filter_map(|n| n.get("text").and_then(|t| t.as_str()))
        .collect();
    // The painted label is REMOVED — the chip paints once.
    assert!(
        !texts.contains(&"Sonnet 4.5"),
        "the painted chip label still renders under the selection: {texts:?}"
    );
    assert!(texts.contains(&"Opus 4.5"), "the selected label renders");
    // ...and the painted chevron art survives beside it.
    assert!(
        nodes
            .iter()
            .any(|n| n["type"] == "image" && n["x"] == 1308.0),
        "the painted chevron survives the label replacement"
    );
}

#[test]
fn composer_overlay_replaces_the_painted_placeholder_instead_of_stacking() {
    for (frame, base) in [
        ("mobile", representative_mobile_base()),
        ("desktop", representative_desktop_base()),
    ] {
        let mut ix = AppInteractions::new(frame.to_string()).unwrap();
        register_test_font(&mut ix);

        // At rest the painted placeholder renders (the base frame is
        // untouched — pinned separately by the at-rest test).
        let at_rest = composed_nodes(&ix.compose(base.clone()).unwrap());
        assert!(
            at_rest
                .iter()
                .any(|n| n.get("text").and_then(|t| t.as_str()) == Some("Ask Nomic anything...")),
            "{frame}: painted placeholder renders at rest"
        );

        // Focused with typed text: the painted placeholder is REMOVED,
        // the typed text paints once.
        tap(&mut ix, "composer-input");
        ix.insert_text("hello".to_string());
        let focused = composed_nodes(&ix.compose(base.clone()).unwrap());
        let texts: Vec<&str> = focused
            .iter()
            .filter_map(|n| n.get("text").and_then(|t| t.as_str()))
            .collect();
        assert!(
            !texts.contains(&"Ask Nomic anything..."),
            "{frame}: painted placeholder still renders under the overlay: {texts:?}"
        );
        assert!(texts.contains(&"hello"), "{frame}: typed text renders once");

        // Focused with empty text: the overlay's placeholder renders and
        // the painted one is gone.
        ix.set_text("".to_string());
        let emptied = composed_nodes(&ix.compose(base.clone()).unwrap());
        let texts: Vec<&str> = emptied
            .iter()
            .filter_map(|n| n.get("text").and_then(|t| t.as_str()))
            .collect();
        assert_eq!(
            texts
                .iter()
                .filter(|t| **t == "Ask Nomic anything...")
                .count(),
            1,
            "{frame}: exactly one placeholder renders (the overlay's): {texts:?}"
        );

        // Blurred and empty: the painted placeholder is back, overlay gone.
        ix.blur_composer();
        let blurred = composed_nodes(&ix.compose(base).unwrap());
        let texts: Vec<&str> = blurred
            .iter()
            .filter_map(|n| n.get("text").and_then(|t| t.as_str()))
            .collect();
        assert_eq!(
            texts
                .iter()
                .filter(|t| **t == "Ask Nomic anything...")
                .count(),
            1,
            "{frame}: exactly the painted placeholder renders after blur: {texts:?}"
        );
    }
}

// ── the placeholder style match (Alec's Dec 13 12:24p follow-up) ─────────────
//
// The focused/after-send placeholder must render EXACTLY like the
// painted at-rest one: same Figma style and position (same size, same x
// inset) — pixel-matching the at-rest golden region. The node-level
// contract here: the overlay's placeholder node field-matches the
// painted node's style, and the pin pixel-diffs the captures (0
// differing px when aligned).

#[test]
fn overlay_placeholder_matches_the_painted_placeholder_style() {
    for (frame, base) in [
        ("mobile", representative_mobile_base()),
        ("desktop", representative_desktop_base()),
    ] {
        let mut ix = AppInteractions::new(frame.to_string()).unwrap();
        register_test_font(&mut ix);

        let painted: Value = serde_json::from_str::<Value>(&base).unwrap()["frame"]["nodes"]
            .as_array()
            .unwrap()
            .iter()
            .find(|n| n.get("text").and_then(|t| t.as_str()) == Some("Ask Nomic anything..."))
            .cloned()
            .unwrap();
        let style_keys = [
            "x",
            "y",
            "font_size_px",
            "color_rgba",
            "line_height_px",
            "box_width_px",
            "box_height_px",
            "align_vertical",
        ];

        // Focused with empty text: the overlay placeholder field-matches
        // the painted node's style.
        tap(&mut ix, "composer-input");
        let nodes = composed_nodes(&ix.compose(base.clone()).unwrap());
        let placeholder: Value = nodes
            .iter()
            .find(|n| n.get("text").and_then(|t| t.as_str()) == Some("Ask Nomic anything..."))
            .cloned()
            .unwrap_or_else(|| panic!("{frame}: no placeholder renders while focused"));
        let canonical_overlay = canonical_node(&placeholder);
        let canonical_painted = canonical_node(&painted);
        let mut delta: Vec<String> = Vec::new();
        for key in style_keys {
            if canonical_overlay.get(key) != canonical_painted.get(key) {
                delta.push(format!(
                    "{key}: overlay {:?} vs painted {:?}",
                    canonical_overlay.get(key),
                    canonical_painted.get(key)
                ));
            }
        }
        assert!(
            delta.is_empty(),
            "{frame}: focused placeholder style differs from the painted one: {}",
            delta.join("; ")
        );

        // Focused with typed text: the typed node sits at the painted
        // placeholder's position and size.
        ix.insert_text("hello".to_string());
        let nodes = composed_nodes(&ix.compose(base.clone()).unwrap());
        let typed: Value = nodes
            .iter()
            .find(|n| n.get("text").and_then(|t| t.as_str()) == Some("hello"))
            .cloned()
            .unwrap_or_else(|| panic!("{frame}: typed text does not render"));
        let canonical_typed = canonical_node(&typed);
        for key in ["x", "y", "font_size_px", "line_height_px"] {
            assert_eq!(
                canonical_typed.get(key),
                canonical_painted.get(key),
                "{frame}: typed text {key} differs from the painted placeholder style"
            );
        }
    }
}

// ── outside-tap dismissal (Alec's Dec 13 5:50p real-iPhone catch, bug 2) ────
//
// A button toggles ON, but tapping elsewhere must toggle it OFF or
// dismiss it — matching Figma and real-app behavior. Two contracts:
// the open search field (a real toggle) must close on any tap outside
// itself, and an outside tap on an open menu must both close the menu
// AND count as an executed action so the canvas actually re-presents
// (the real-iPhone bug: the state closed but the canvas still showed
// the open menu, so the tap visibly did nothing).

#[test]
fn an_outside_tap_dismisses_the_open_search_dialog_and_repaints() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap(&mut d, "sidebar-search");
    assert!(state(&mut d)["searchDialog"].is_object());

    // A tap on empty main content (no control, no option) dismisses the
    // modal.
    let outcome = d.tap(1087.0, 300.0);
    let s = state(&mut d);
    assert!(
        s["searchDialog"].is_null(),
        "an outside tap closes the open dialog"
    );
    assert!(
        outcome.executed() > 0,
        "the dismissal re-presents (executed > 0), else the canvas keeps showing the stale modal"
    );

    // Re-open, then tap another control: React's modal overlay swallows
    // the outside click — the dialog closes and the control does NOT
    // fire (the inline field's pass-through was the old behavior).
    tap(&mut d, "sidebar-search");
    assert!(state(&mut d)["searchDialog"].is_object());
    let outcome = d.tap(330.0, 26.0); // the Home pill
    let s = state(&mut d);
    assert!(
        s["searchDialog"].is_null(),
        "tapping another control closes the open dialog"
    );
    assert_eq!(
        s["lastAction"], "search-close",
        "the modal swallows the outside click, React's overlay semantics"
    );
    assert!(outcome.executed() > 0);
}

#[test]
fn an_outside_tap_dismisses_the_open_menu_and_repaints() {
    let mut m = mobile();
    register_test_font(&mut m);
    tap(&mut m, "hamburger");
    assert_eq!(state(&mut m)["menu"], "hamburger");

    // A tap on empty main content closes the menu AND re-presents.
    let outcome = m.tap(195.0, 200.0);
    let s = state(&mut m);
    assert_eq!(s["menu"], serde_json::Value::Null, "the menu closes");
    assert!(
        outcome.executed() > 0,
        "the dismissal re-presents (executed > 0), else the canvas keeps showing the open menu"
    );
}

// ── the caret (Alec's Dec 13 5:50p real-iPhone catch, bug 1) ─────────────────
//
// The composer is drawn in-canvas, so the caret must be drawn too: a
// blinking text cursor AT THE INSERTION POINT while focused/typing. The
// blink phase is page-driven (the glue toggles every 500ms and
// re-presents); the Rust layer owns position + visibility state. A caret
// at the insertion point: after the last typed character (the hidden
// native input appends there), or at the text origin when empty.

#[test]
fn caret_blinks_at_the_insertion_point_while_focused() {
    let mut m = mobile();
    register_test_font(&mut m);

    // Unfocused: no caret.
    assert!(
        caret_nodes(&m.overlay_nodes_json()).is_empty(),
        "no caret renders while unfocused"
    );

    // Focused, empty text: the caret sits at the placeholder's text origin.
    tap(&mut m, "composer-input");
    let focused = caret_nodes(&m.overlay_nodes_json());
    assert!(
        !focused.is_empty(),
        "the caret renders while focused (empty text)"
    );

    let painted: Value = representative_mobile_base_parsed();
    let placeholder_x = painted["frame"]["nodes"]
        .as_array()
        .unwrap()
        .iter()
        .find(|n| n.get("text").and_then(|t| t.as_str()) == Some("Ask Nomic anything..."))
        .unwrap()["x"]
        .as_f64()
        .unwrap();
    let caret = &caret_nodes(&m.overlay_nodes_json())[0];
    assert!(
        (caret["x"].as_f64().unwrap() - placeholder_x).abs() <= 1.0,
        "empty-field caret sits at the text origin: {:?}",
        caret
    );
    assert_caret_shape(caret);

    // Focused with typed text: the caret advances past the typed ink.
    m.insert_text("hello".to_string());
    let typing = caret_nodes(&m.overlay_nodes_json());
    assert!(!typing.is_empty(), "the caret renders while typing");

    let caret = &caret_nodes(&m.overlay_nodes_json())[0];
    assert!(
        caret["x"].as_f64().unwrap() >= placeholder_x + 10.0,
        "the caret advances past typed ink: {:?}",
        caret
    );
    assert_caret_shape(caret);

    // The blink: toggle_caret flips visibility, and it comes back.
    m.toggle_caret();
    assert!(
        caret_nodes(&m.overlay_nodes_json()).is_empty(),
        "the caret hides on the blink's off phase"
    );
    m.toggle_caret();
    assert!(
        !caret_nodes(&m.overlay_nodes_json()).is_empty(),
        "the caret returns on the blink's on phase"
    );

    // Blur: no caret, regardless of phase.
    m.blur_composer();
    assert!(
        caret_nodes(&m.overlay_nodes_json()).is_empty(),
        "no caret after blur"
    );
}

fn representative_mobile_base_parsed() -> Value {
    serde_json::from_str(&representative_mobile_base()).unwrap()
}

/// The caret overlay node: a thin dark bar at the text line. It is the
/// only plain `rect` the composer overlay emits, `2px` wide and
/// `10..=20` tall in dark ink.
fn caret_nodes(overlay_json: &str) -> Vec<Value> {
    let nodes: Value = serde_json::from_str(overlay_json).unwrap();
    nodes
        .as_array()
        .unwrap()
        .iter()
        .filter(|n| {
            n["type"] == "rect"
                && n["width"].as_f64().unwrap_or(0.0) <= 4.0
                && n["width"].as_f64().unwrap_or(0.0) >= 1.0
        })
        .cloned()
        .collect()
}

fn assert_caret_shape(caret: &Value) {
    let h = caret["height"].as_f64().unwrap();
    assert!(
        (10.0..=20.0).contains(&h),
        "caret height sane (text-line height): {h}"
    );
    let color = caret["color_rgba"].as_array().unwrap();
    assert_eq!(color[0], 46.0, "caret is ink-dark");
}

// ── Phase 1 (PLT-4026): the read-only data layer in the COMPILED frames ─────
//
// The one-app's painted at-rest UI IS the Figma compile (the parity goldens'
// mapped frames). Real data must land IN those frames: the greeting weaves
// the docs-session display name into the compiled welcome copy (same node,
// same style), and the Past-sessions rows replace the painted sidebar rows
// on the DESKTOP frame with the compiled row styling (donor-cloned title,
// right-aligned timestamp, status dot at the compiled dot position). The
// MOBILE compile has no past-sessions region — real sessions stay
// state-only there (published, never painted: no placeholder layouts).
// At rest (no data), compose leaves every frame byte-identical.

/// The real mapped MOBILE frame (goldens-mobile, 390x844): header cluster,
/// compiled welcome copy, and the composer card cluster — measured from
/// the mapped scene the parity lane gates.
fn mapped_mobile_base() -> String {
    r#"{
      "version": 0,
      "frame": {
        "revision": 1,
        "logical_width": 390,
        "logical_height": 844,
        "display_width": 390,
        "display_height": 844,
        "ts_ns": 0,
        "nodes": [
          {"type": "clear", "color_rgba": [241, 241, 236, 255]},
          {"type": "rect", "x": 0, "y": 0, "width": 390, "height": 828, "color_rgba": [245, 245, 240, 255], "z_index": 1},
          {"type": "rect", "x": 0, "y": 0, "width": 390, "height": 56, "color_rgba": [255, 255, 255, 255], "z_index": 2},
          {"type": "image", "image_id": "mobile-hamburger", "x": 18.0, "y": 23.5, "width": 12.0, "height": 9.0, "z_index": 3},
          {"type": "rounded_rect", "x": 46, "y": 14, "width": 111, "height": 28, "radius": 8, "color_rgba": [238, 238, 233, 255], "z_index": 4},
          {"type": "image", "image_id": "mobile-home-icon", "x": 60.0, "y": 21.5, "width": 12.0, "height": 12.5, "z_index": 5},
          {"type": "text", "text": "Home", "x": 82, "y": 18, "font_family": "Switzer", "font_size_px": 14, "color_rgba": [38, 43, 39, 255], "z_index": 6, "font_weight": 500, "line_height_px": 20, "align_vertical": "CENTER", "box_width_px": 28, "box_height_px": 20},
          {"type": "text", "text": "Welcome fellow, nice to see you. What’s new?", "x": 16, "y": 316, "font_family": "Switzer", "font_size_px": 16, "color_rgba": [38, 43, 39, 255], "z_index": 8, "font_weight": 500, "line_height_px": 24, "max_width_px": 358},
          {"type": "shadow", "x": 16, "y": 356, "width": 358, "height": 92, "radius": 20, "color_rgba": [38, 43, 39, 40], "blur_radius": 18, "z_index": 9},
          {"type": "rounded_rect", "x": 16, "y": 356, "width": 358, "height": 92, "radius": 20, "color_rgba": [255, 255, 255, 255], "z_index": 11},
          {"type": "text", "text": "Ask Nomic anything...", "x": 28, "y": 368, "font_family": "Switzer", "font_size_px": 14, "color_rgba": [46, 52, 48, 153], "z_index": 12, "font_weight": 400, "line_height_px": 20, "box_width_px": 135, "box_height_px": 20, "align_vertical": "CENTER"},
          {"type": "image", "image_id": "mobile-plus", "x": 38, "y": 414, "width": 12, "height": 12, "z_index": 13},
          {"type": "image", "image_id": "mobile-upload", "x": 75.5, "y": 413.5, "width": 12, "height": 12, "z_index": 14},
          {"type": "image", "image_id": "mobile-ai", "x": 299.9, "y": 415.6, "width": 12.3, "height": 8.7, "z_index": 15},
          {"type": "rounded_rect", "x": 330, "y": 404, "width": 32, "height": 32, "radius": 8, "color_rgba": [230, 239, 230, 255], "z_index": 16},
          {"type": "image", "image_id": "mobile-send", "x": 340.5, "y": 413.0, "width": 12.5, "height": 14.0, "z_index": 17}
        ]
      }
    }"#
    .to_string()
}

/// The real mapped DESKTOP frame (goldens-desktop, 1920x1080): the sidebar
/// with its compiled Pinned rows, the "Past sessions" label + painted rows
/// (title / right-aligned timestamp / status-dot image), the profile row,
/// and the main column's welcome + composer cluster — measured from the
/// mapped scene the parity lane gates.
fn mapped_desktop_base() -> String {
    r#"{
      "version": 0,
      "frame": {
        "revision": 1,
        "logical_width": 1920,
        "logical_height": 1080,
        "display_width": 1920,
        "display_height": 1080,
        "ts_ns": 0,
        "nodes": [
          {"type": "clear", "color_rgba": [241, 241, 236, 255]},
          {"type": "rounded_rect", "x": 0, "y": 0, "width": 256, "height": 1080, "radius": 0, "color_rgba": [245, 245, 240, 255], "z_index": 1},
          {"type": "text", "text": "Pinned", "x": 18, "y": 156, "font_family": "Switzer", "font_size_px": 12, "color_rgba": [46, 52, 48, 153], "z_index": 2, "font_weight": 500, "line_height_px": 18},
          {"type": "image", "image_id": "pin-icon-1", "x": 19.5, "y": 188.0, "width": 13.0, "height": 14.0, "z_index": 3},
          {"type": "text", "text": "Chestnut Hill Reservoir", "x": 40, "y": 185, "font_family": "Switzer", "font_size_px": 13, "color_rgba": [38, 43, 39, 255], "z_index": 4, "font_weight": 400, "line_height_px": 20},
          {"type": "image", "image_id": "pin-icon-2", "x": 19.5, "y": 217.0, "width": 13.0, "height": 14.0, "z_index": 5},
          {"type": "text", "text": "test project", "x": 40, "y": 214, "font_family": "Switzer", "font_size_px": 13, "color_rgba": [38, 43, 39, 255], "z_index": 6, "font_weight": 400, "line_height_px": 20},
          {"type": "text", "text": "Past sessions", "x": 18, "y": 343, "font_family": "Switzer", "font_size_px": 12, "color_rgba": [46, 52, 48, 153], "z_index": 13, "font_weight": 500, "line_height_px": 18},
          {"type": "text", "text": "Habitat House Residential Drawing", "x": 18, "y": 372, "font_family": "Switzer", "font_size_px": 13, "color_rgba": [38, 43, 39, 255], "z_index": 14, "font_weight": 400, "line_height_px": 20},
          {"type": "image", "image_id": "dot-yellow", "x": 226.67, "y": 378.67, "width": 6.67, "height": 6.67, "z_index": 15},
          {"type": "text", "text": "Write a thesis statement for your agreement", "x": 18, "y": 401, "font_family": "Switzer", "font_size_px": 13, "color_rgba": [38, 43, 39, 255], "z_index": 16, "font_weight": 400, "line_height_px": 20},
          {"type": "image", "image_id": "dot-green", "x": 226.67, "y": 407.67, "width": 6.67, "height": 6.67, "z_index": 17},
          {"type": "text", "text": "Analyze the competitive landscape", "x": 18, "y": 430, "font_family": "Switzer", "font_size_px": 13, "color_rgba": [38, 43, 39, 255], "z_index": 18, "font_weight": 400, "line_height_px": 20},
          {"type": "text", "text": "1m", "x": 219, "y": 430, "font_family": "Switzer", "font_size_px": 13, "color_rgba": [46, 52, 48, 153], "z_index": 19, "font_weight": 400, "line_height_px": 20, "box_width_px": 19, "box_height_px": 16, "align_vertical": "CENTER"},
          {"type": "text", "text": "Designing Sustainable Cities", "x": 18, "y": 459, "font_family": "Switzer", "font_size_px": 13, "color_rgba": [38, 43, 39, 255], "z_index": 20, "font_weight": 400, "line_height_px": 20},
          {"type": "image", "image_id": "dot-red", "x": 222.0, "y": 461.0, "width": 16.0, "height": 16.0, "z_index": 21},
          {"type": "text", "text": "Innovations in Green Building", "x": 18, "y": 488, "font_family": "Switzer", "font_size_px": 13, "color_rgba": [38, 43, 39, 255], "z_index": 22, "font_weight": 400, "line_height_px": 20},
          {"type": "image", "image_id": "dot-yellow-2", "x": 226.67, "y": 494.67, "width": 6.67, "height": 6.67, "z_index": 23},
          {"type": "shadow", "x": 0, "y": 1028, "width": 256, "height": 52, "radius": 0, "color_rgba": [0, 0, 0, 20], "blur_radius": 0, "z_index": 77},
          {"type": "rect", "x": 0, "y": 1028, "width": 256, "height": 52, "color_rgba": [238, 238, 233, 255], "z_index": 78},
          {"type": "image", "image_id": "avatar", "x": 16, "y": 1044, "width": 20, "height": 20, "z_index": 79},
          {"type": "text", "text": "Andriy Mulyar", "x": 44, "y": 1044, "font_family": "Switzer", "font_size_px": 13, "color_rgba": [38, 43, 39, 255], "z_index": 80, "font_weight": 400, "line_height_px": 20},
          {"type": "image", "image_id": "profile-chevron", "x": 136.5, "y": 1051.5, "width": 11.0, "height": 6.0, "z_index": 81},
          {"type": "image", "image_id": "bell", "x": 224.0, "y": 1047.5, "width": 12.0, "height": 13.0, "z_index": 82},
          {"type": "circle", "cx": 235.0, "cy": 1049.0, "radius": 3.0, "fill_rgba": [72, 129, 109, 255], "stroke_rgba": [0, 0, 0, 0], "stroke_width": 0.0, "stroke_align": "INSIDE", "z_index": 83},
          {"type": "rect", "x": 256, "y": 0, "width": 1664, "height": 1080, "color_rgba": [255, 255, 255, 255], "z_index": 84},
          {"type": "rect", "x": 256, "y": 0, "width": 1664, "height": 52, "color_rgba": [255, 255, 255, 255], "z_index": 85},
          {"type": "rounded_rect", "x": 276, "y": 10, "width": 111, "height": 32, "radius": 8, "color_rgba": [238, 238, 233, 255], "z_index": 86},
          {"type": "image", "image_id": "home-icon", "x": 290, "y": 19.5, "width": 12.0, "height": 12.5, "z_index": 87},
          {"type": "text", "text": "Home", "x": 312, "y": 16, "font_family": "Switzer", "font_size_px": 14, "color_rgba": [38, 43, 39, 255], "z_index": 88, "font_weight": 500, "line_height_px": 20, "align_vertical": "CENTER", "box_width_px": 28, "box_height_px": 20},
          {"type": "text", "text": "Welcome fellow, nice to see you. What’s new?", "x": 844, "y": 424, "font_family": "Switzer", "font_size_px": 24, "color_rgba": [38, 43, 39, 255], "z_index": 90, "font_weight": 600, "line_height_px": 32},
          {"type": "shadow", "x": 790, "y": 488, "width": 596, "height": 92, "radius": 16, "color_rgba": [38, 43, 39, 40], "blur_radius": 18, "z_index": 91},
          {"type": "rounded_rect", "x": 790, "y": 488, "width": 596, "height": 92, "radius": 16, "color_rgba": [255, 255, 255, 255], "z_index": 93},
          {"type": "text", "text": "Ask Nomic anything...", "x": 802, "y": 500, "font_family": "Switzer", "font_size_px": 14, "color_rgba": [46, 52, 48, 153], "z_index": 94, "font_weight": 400, "line_height_px": 20, "box_width_px": 135, "box_height_px": 20, "align_vertical": "CENTER"},
          {"type": "image", "image_id": "plus-icon", "x": 812, "y": 546, "width": 12, "height": 12, "z_index": 95},
          {"type": "text", "text": "Integrations/MCPs", "x": 858, "y": 542, "font_family": "Switzer", "font_size_px": 14, "color_rgba": [38, 43, 39, 255], "z_index": 96, "font_weight": 500, "line_height_px": 20},
          {"type": "text", "text": "Sonnet 4.5", "x": 1230, "y": 542, "font_family": "Switzer", "font_size_px": 14, "color_rgba": [38, 43, 39, 255], "z_index": 98, "font_weight": 500, "line_height_px": 20},
          {"type": "rounded_rect", "x": 1342, "y": 536, "width": 32, "height": 32, "radius": 8, "color_rgba": [230, 239, 230, 255], "z_index": 100},
          {"type": "image", "image_id": "send-icon", "x": 1352.5, "y": 545.0, "width": 12.5, "height": 14.0, "z_index": 101}
        ]
      }
    }"#
    .to_string()
}

const NOW_MS: f64 = 1_797_218_400_000.0; // 2026-12-14T03:20:00Z

fn v0_agent_list() -> String {
    r#"{"data":[
            {"id": "agent-1", "status": "running", "title": "Draft the quarterly report", "updatedAt": "2026-12-14T03:18:53.585Z"},
            {"id": "agent-2", "status": "finished", "title": "Seismic survey digest", "updatedAt": "2026-12-14T02:10:00.000Z"},
            {"id": "agent-3", "status": "failed", "title": null}
        ], "nextCursor": null}"#
        .to_string()
}

fn composed(ix: &mut AppInteractions, base: &str) -> Vec<Value> {
    let text = ix.compose(base.to_string()).expect("compose runs");
    composed_nodes(&text)
}

fn node_texts(nodes: &[Value]) -> Vec<String> {
    nodes
        .iter()
        .filter(|n| n["type"] == "text")
        .map(|n| n["text"].as_str().unwrap_or("").to_string())
        .collect()
}

fn styled_text_nodes<'a>(nodes: &'a [Value], needle: &str) -> Vec<&'a Value> {
    nodes
        .iter()
        .filter(|n| n["type"] == "text" && n["text"].as_str() == Some(needle))
        .collect()
}

/// The painted status dots in the ROWS region — the compiled profile
/// strip's presence circle (y >= 1020 in the desktop golden) is chrome,
/// not a row dot.
fn status_dot_circles(nodes: &[Value]) -> Vec<Value> {
    nodes
        .iter()
        .filter(|n| {
            n["type"] == "circle" && n["cy"].as_f64().map(|cy| cy < 1000.0).unwrap_or(false)
        })
        .cloned()
        .collect()
}

#[test]
fn set_greeting_weaves_the_name_into_the_compiled_welcome() {
    let mut m = mobile();
    register_test_font(&mut m);
    assert!(m.set_greeting("E2E Agent".to_string()));
    let nodes = composed(&mut m, &mapped_mobile_base());
    let texts = node_texts(&nodes);
    assert!(
        !texts
            .iter()
            .any(|t| t == "Welcome fellow, nice to see you. What’s new?"),
        "the painted welcome copy must be masked while the real one paints: {texts:?}"
    );
    let woven = "Welcome fellow, nice to see you, E2E Agent. What’s new?";
    let donors = styled_text_nodes(&nodes, woven);
    assert_eq!(donors.len(), 1, "exactly one woven greeting: {texts:?}");
    // The weave is the COMPILED welcome node: same position, size, weight,
    // color (measured from the goldens-mobile mapped frame).
    let greeting = donors[0];
    assert_eq!(greeting["x"], 16.0, "compiled mobile welcome x");
    assert_eq!(greeting["y"], 316.0, "compiled mobile welcome y");
    assert_eq!(greeting["font_size_px"], 16.0, "compiled size");
    assert_eq!(greeting["font_weight"], 500, "compiled weight");
    assert_eq!(
        greeting["color_rgba"],
        serde_json::json!([38, 43, 39, 255]),
        "compiled ink"
    );

    let mut d = desktop();
    register_test_font(&mut d);
    assert!(d.set_greeting("E2E Agent".to_string()));
    let nodes = composed(&mut d, &mapped_desktop_base());
    let woven = "Welcome fellow, nice to see you, E2E Agent. What’s new?";
    let donors = styled_text_nodes(&nodes, woven);
    assert_eq!(donors.len(), 1, "the desktop weave paints once");
    let greeting = donors[0];
    assert_eq!(greeting["x"], 844.0, "compiled desktop welcome x");
    assert_eq!(greeting["y"], 424.0, "compiled desktop welcome y");
    assert_eq!(greeting["font_size_px"], 24.0, "compiled size");
    assert_eq!(greeting["font_weight"], 600, "compiled weight");
}

#[test]
fn empty_greeting_keeps_the_compiled_copy() {
    let mut m = mobile();
    assert!(!m.set_greeting(String::new()));
    let nodes = composed(&mut m, &mapped_mobile_base());
    let texts = node_texts(&nodes);
    assert!(
        texts
            .iter()
            .any(|t| t == "Welcome fellow, nice to see you. What’s new?"),
        "no name means the compiled copy stays, byte-identical: {texts:?}"
    );
}

#[test]
fn agent_list_fills_the_compiled_desktop_rows() {
    let mut d = desktop();
    register_test_font(&mut d);
    let adopted = d
        .apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");
    assert_eq!(adopted, 3);

    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    // The painted rows' titles are masked; the compiled labels and the
    // pinned rows stay untouched. (The painted timestamps share their copy
    // with the real rows' stamps — the title masking plus the stamp
    // presence assertions below carry the contract.)
    for painted in [
        "Habitat House Residential Drawing",
        "Write a thesis statement for your agreement",
        "Analyze the competitive landscape",
        "Designing Sustainable Cities",
        "Innovations in Green Building",
    ] {
        assert!(
            !texts.iter().any(|t| t == painted),
            "painted row content `{painted}` must be masked: {texts:?}"
        );
    }
    for chrome in [
        "Past sessions",
        "Pinned",
        "Chestnut Hill Reservoir",
        "test project",
        "Andriy Mulyar",
        "New session",
        "Sonnet 4.5",
    ] {
        assert!(
            texts.iter().any(|t| t == chrome),
            "compiled chrome `{chrome}` must stay: {texts:?}"
        );
    }
    // Real rows: compiled row styling (donor-cloned) at the compiled
    // positions — first row at the first painted row's y, pitch 29.
    for (title, expected_y) in [
        ("Draft the quarterly report", 372.0),
        ("Seismic survey digest", 401.0),
        ("New session", 430.0),
    ] {
        let donors = styled_text_nodes(&nodes, title);
        assert_eq!(donors.len(), 1, "row `{title}` paints once");
        let row = donors[0];
        assert_eq!(row["x"], 18.0, "compiled row title x");
        assert_eq!(row["y"], expected_y, "compiled row y (pitch 29)");
        assert_eq!(row["font_size_px"], 13.0, "compiled row size");
        assert_eq!(row["font_weight"], 400, "compiled row weight");
        assert_eq!(
            row["color_rgba"],
            serde_json::json!([38, 43, 39, 255]),
            "compiled row ink"
        );
    }
    // Round 4 — the Figma either/or contract: a row paints EITHER a
    // status dot (live statuses: waiting/running/awaiting_tool) OR a
    // relative-time stamp (terminal statuses), never both.
    //
    // agent-1 is RUNNING -> the live dot, no stamp.
    // agent-2 is FINISHED -> the "1h" stamp, no dot.
    // agent-3 is FAILED with no updatedAt -> no right-edge element.
    let stamps: Vec<&Value> = nodes
        .iter()
        .filter(|n| n["type"] == "text" && matches!(n["text"].as_str(), Some("1m") | Some("1h")))
        .collect();
    assert_eq!(
        stamps.len(),
        1,
        "only the terminal row's stamp paints (either/or): {:?}",
        stamps
            .iter()
            .map(|s| s["text"].as_str())
            .collect::<Vec<_>>()
    );
    assert_eq!(stamps[0]["text"], "1h", "the finished row's stamp");
    assert_eq!(
        stamps[0]["color_rgba"],
        serde_json::json!([46, 52, 48, 153]),
        "compiled muted timestamp ink"
    );
    let stamp_x = stamps[0]["x"].as_f64().unwrap();
    assert!(
        (210.0..=240.0).contains(&stamp_x),
        "right-aligned to the compiled edge: x={stamp_x}"
    );
    let dots = status_dot_circles(&nodes);
    assert_eq!(dots.len(), 1, "only the live row's dot paints (either/or)");
    let fills: Vec<String> = dots
        .iter()
        .map(|d| serde_json::to_string(&d["fill_rgba"]).unwrap())
        .collect();
    assert!(
        fills.contains(&"[59,130,246,255]".to_string()),
        "running=blue: {fills:?}"
    );
    for dot in &dots {
        let cx = dot["cx"].as_f64().unwrap();
        let cy = dot["cy"].as_f64().unwrap();
        assert!(
            (225.0..=235.0).contains(&cx),
            "dots sit at the compiled dot x: cx={cx}"
        );
        assert!(
            (375.0..=500.0).contains(&cy),
            "dots sit on their rows: cy={cy}"
        );
    }
}

#[test]
fn agent_list_is_state_only_on_mobile_no_compiled_list_region() {
    let mut m = mobile();
    register_test_font(&mut m);
    m.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");
    let base = mapped_mobile_base();
    let composed_frame = m.compose(base.clone()).expect("compose runs");
    let before: Vec<Value> = serde_json::from_str::<Value>(&base).unwrap()["frame"]["nodes"]
        .as_array()
        .unwrap()
        .clone();
    let after = composed_nodes(&composed_frame);
    assert_eq!(
        after.len(),
        before.len(),
        "the mobile compile has no past-sessions region — real sessions are state-only there (no placeholder rows)"
    );
    for (a, b) in after.iter().zip(before.iter()) {
        assert_eq!(
            &canonical_node(a),
            &canonical_node(b),
            "every mobile node is the compiled node unchanged"
        );
    }
    let s = state(&mut m);
    assert_eq!(
        s["sessions"].as_array().unwrap().len(),
        3,
        "state still published"
    );
}

#[test]
fn list_watch_patches_the_compiled_rows_live() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");

    let status_frame = r#"{"sessionId": "agent-1", "sessionStatus": "stopped", "updatedAt": "2026-12-14T03:19:30.000Z"}"#;
    assert_eq!(
        d.apply_list_frame("list.status".to_string(), status_frame.to_string(), NOW_MS),
        1
    );
    // Round 4: the live frame flips the either/or — agent-1 goes RUNNING
    // (dot) -> STOPPED (terminal), so its dot disappears and its stamp
    // appears ("1m"; 30s clamps to the compiled granularity's floor).
    let nodes = composed(&mut d, &mapped_desktop_base());
    let dots = status_dot_circles(&nodes);
    assert!(
        dots.is_empty(),
        "the running dot is gone once the row is terminal (either/or): {dots:?}"
    );
    let flipped_stamps: Vec<&Value> = nodes
        .iter()
        .filter(|n| n["type"] == "text" && n["text"].as_str() == Some("1m"))
        .collect();
    assert_eq!(
        flipped_stamps.len(),
        1,
        "the stopped row's stamp appears: {:?}",
        node_texts(&nodes)
    );

    let title_frame = r#"{"sessionId": "agent-2", "title": "Seismic survey digest v2"}"#;
    assert_eq!(
        d.apply_list_frame("list.title".to_string(), title_frame.to_string(), NOW_MS),
        1
    );
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    assert!(
        texts.iter().any(|t| t == "Seismic survey digest v2"),
        "the live title replaces the row's: {texts:?}"
    );
    assert!(
        !texts.iter().any(|t| t == "Seismic survey digest"),
        "the old title is gone: {texts:?}"
    );
}

#[test]
fn list_watch_ignores_unknown_events_and_malformed_payloads() {
    let mut ix = desktop();
    ix.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");
    let before = state(&mut ix)["sessions"].clone();
    assert_eq!(
        ix.apply_list_frame(
            "list.section".to_string(),
            r#"{"sessionId": "agent-1"}"#.to_string(),
            NOW_MS
        ),
        0
    );
    assert_eq!(
        ix.apply_list_frame("list.status".to_string(), "{ not json".to_string(), NOW_MS),
        0
    );
    let after = state(&mut ix)["sessions"].clone();
    assert_eq!(before, after, "ignored frames must not touch the rows");
}

#[test]
fn agent_list_rejects_malformed_envelopes() {
    let mut ix = desktop();
    assert!(ix.apply_agent_list_native("{ not json", NOW_MS).is_err());
    assert!(ix
        .apply_agent_list_native(r#"{"data": {"not": "a list"}}"#, NOW_MS)
        .is_err());
    let s = state(&mut ix);
    assert!(
        s["sessions"].as_array().unwrap().is_empty(),
        "a rejected envelope adopts nothing"
    );
}

#[test]
fn ui_state_publishes_greeting_and_sessions() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.set_greeting("E2E Agent".to_string());
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");

    let s = state(&mut d);
    assert_eq!(
        s["greeting"],
        "Welcome fellow, nice to see you, E2E Agent. What’s new?"
    );
    let sessions = s["sessions"].as_array().unwrap();
    assert_eq!(sessions.len(), 3);
    assert_eq!(sessions[0]["id"], "agent-1");
    assert_eq!(sessions[0]["status"], "running");
    assert_eq!(sessions[0]["title"], "Draft the quarterly report");
    // The compiled timestamp copy: "1m"-style.
    assert_eq!(sessions[0]["subtitle"], "1m");
    assert_eq!(sessions[1]["subtitle"], "1h");
    assert_eq!(sessions[2]["title"], "New session");
}

#[test]
fn phase1_data_layer_leaves_the_at_rest_frame_untouched() {
    let mut m = mobile();
    register_test_font(&mut m);
    let base = mapped_mobile_base();
    let composed_frame = m.compose(base.clone()).expect("compose at rest");
    let before: Vec<Value> = serde_json::from_str::<Value>(&base).unwrap()["frame"]["nodes"]
        .as_array()
        .unwrap()
        .clone();
    let after = composed_nodes(&composed_frame);
    assert_eq!(
        after.len(),
        before.len(),
        "no overlays and no surgery at rest (no greeting/session data applied)"
    );
    assert_eq!(m.overlay_nodes_json(), "[]");
    for (composed, base) in after.iter().zip(before.iter()) {
        assert_eq!(
            &canonical_node(composed),
            &canonical_node(base),
            "every at-rest node is the base node unchanged"
        );
    }

    let mut d = desktop();
    register_test_font(&mut d);
    let base = mapped_desktop_base();
    let composed_frame = d.compose(base.clone()).expect("compose at rest");
    let after = composed_nodes(&composed_frame);
    let before: Vec<Value> = serde_json::from_str::<Value>(&base).unwrap()["frame"]["nodes"]
        .as_array()
        .unwrap()
        .clone();
    assert_eq!(
        after.len(),
        before.len(),
        "desktop at rest is untouched too"
    );
    assert_eq!(d.overlay_nodes_json(), "[]");
}

// ── Round 3 (PLT-4026): the visible gaps in the data-landed render ──────────
//
// Alec's 9:07p go: the desktop sidebar's relative-time stamps clipped to
// just "h" (the donor stamp's box, fit to the compiled 2-char text, rode
// through the clone), and the profile row lost its compiled avatar and
// bell (the donor capture swept every small image below the "Past
// sessions" label — including the profile strip's icons — and masked
// them all as row dots) while the name stayed the compiled placeholder.

#[test]
fn full_stamps_paint_without_the_donor_box() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");
    let nodes = composed(&mut d, &mapped_desktop_base());
    // Round 4: only the TERMINAL rows' stamps paint (either/or). The
    // compiled stamp donors carry a box fit to their 2-char text
    // ("1m" -> box_width 19); the real stamps must not inherit that
    // clip — the full value paints.
    let stamps: Vec<&Value> = nodes
        .iter()
        .filter(|n| n["type"] == "text" && matches!(n["text"].as_str(), Some("1m") | Some("1h")))
        .collect();
    assert_eq!(
        stamps.len(),
        1,
        "only the finished row's stamp paints (either/or)"
    );
    for stamp in &stamps {
        assert!(
            stamp
                .get("box_width_px")
                .map(Value::is_null)
                .unwrap_or(true),
            "the stamp must not inherit the donor's clip box: {stamp:#?}"
        );
    }
}

#[test]
fn profile_strip_stays_painted_when_sessions_land() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");
    let nodes = composed(&mut d, &mapped_desktop_base());
    // The profile strip's compiled icons survive: the avatar, the
    // chevron, and the bell are NOT row dots and must never be masked.
    let image_ids: Vec<String> = nodes
        .iter()
        .filter(|n| n["type"] == "image")
        .map(|n| n["image_id"].as_str().unwrap_or("").to_string())
        .collect();
    for icon in ["avatar", "profile-chevron", "bell"] {
        assert!(
            image_ids.iter().any(|id| id == icon),
            "compiled profile icon `{icon}` must survive the row masking: {image_ids:?}"
        );
    }
    // Round 4: the either/or contract — only the LIVE row paints a dot.
    let dots = status_dot_circles(&nodes);
    assert_eq!(dots.len(), 1, "only the live row's dot paints (either/or)");
    // The row dot donors are masked (by id), the profile icons are not.
    assert!(
        !image_ids.iter().any(|id| id == "dot-yellow"),
        "the row dot donors stay masked: {image_ids:?}"
    );
}

#[test]
fn set_greeting_weaves_the_profile_name_into_the_compiled_strip() {
    let mut d = desktop();
    register_test_font(&mut d);
    assert!(d.set_greeting("E2E Agent".to_string()));
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    // The profile name is the plain docs-session name (not the woven
    // welcome copy), in the compiled profile node's own style.
    let profile = styled_text_nodes(&nodes, "E2E Agent");
    assert_eq!(
        profile.len(),
        1,
        "exactly one plain profile name paints: {texts:?}"
    );
    let row = profile[0];
    assert_eq!(row["x"], 44.0, "compiled profile name x");
    assert_eq!(row["y"], 1044.0, "compiled profile name y");
    assert_eq!(row["font_size_px"], 13.0, "compiled profile size");
    assert!(
        !texts.iter().any(|t| t == "Andriy Mulyar"),
        "the compiled placeholder name is masked: {texts:?}"
    );
    // The compiled avatar and bell still paint beside it.
    let image_ids: Vec<String> = nodes
        .iter()
        .filter(|n| n["type"] == "image")
        .map(|n| n["image_id"].as_str().unwrap_or("").to_string())
        .collect();
    for icon in ["avatar", "bell"] {
        assert!(
            image_ids.iter().any(|id| id == icon),
            "compiled `{icon}` paints beside the woven name: {image_ids:?}"
        );
    }
    // The greeting weave still lands too.
    assert!(
        texts
            .iter()
            .any(|t| t == "Welcome fellow, nice to see you, E2E Agent. What’s new?"),
        "the woven welcome still paints: {texts:?}"
    );

    // Mobile: no compiled profile strip exists — the name lands in the
    // greeting only, everything else stays untouched.
    let mut m = mobile();
    register_test_font(&mut m);
    assert!(m.set_greeting("E2E Agent".to_string()));
    let nodes = composed(&mut m, &mapped_mobile_base());
    let texts = node_texts(&nodes);
    assert!(
        !texts.iter().any(|t| t == "E2E Agent"),
        "mobile has no profile strip — the plain name never paints there: {texts:?}"
    );
    assert!(
        texts
            .iter()
            .any(|t| t == "Welcome fellow, nice to see you, E2E Agent. What’s new?"),
        "the mobile weave still paints"
    );
}

#[test]
fn ui_state_publishes_the_profile_name() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.set_greeting("E2E Agent".to_string());
    let s = state(&mut d);
    assert_eq!(s["profileName"], "E2E Agent");
    // An empty name clears both weaves.
    assert!(d.set_greeting(String::new()));
    let s = state(&mut d);
    assert!(s["profileName"].is_null(), "no name -> no profile weave");
}

// ── Round 4 (PLT-4026): the Figma either/or contract ────────────────────────
//
// The compiled sidebar never paints a status dot AND a time stamp on the
// same row — the golden shows one or the other (Alec's 10:55p directive:
// "Figma shows either a dot or a time, never both"). The rule, stated for
// Alec's veto: LIVE statuses (waiting / running / awaiting_tool) paint the
// dot — what the session is doing now is the information; terminal statuses
// (finished / stopped / failed) paint the relative-time stamp — when it
// finished is the information.

fn v0_status_list() -> String {
    r#"{"data":[
            {"id": "row-waiting", "status": "waiting", "title": "Waiting row", "updatedAt": "2026-12-14T03:19:00.000Z"},
            {"id": "row-running", "status": "running", "title": "Running row", "updatedAt": "2026-12-14T03:19:30.000Z"},
            {"id": "row-awaiting", "status": "awaiting_tool", "title": "Awaiting row", "updatedAt": "2026-12-14T03:10:00.000Z"},
            {"id": "row-finished", "status": "finished", "title": "Finished row", "updatedAt": "2026-12-14T02:20:00.000Z"},
            {"id": "row-stopped", "status": "stopped", "title": "Stopped row", "updatedAt": "2026-12-13T03:20:00.000Z"}
        ], "nextCursor": null}"#
        .to_string()
}

#[test]
fn rows_paint_either_a_dot_or_a_stamp_never_both() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_status_list(), NOW_MS)
        .expect("v0 envelope parses");
    let nodes = composed(&mut d, &mapped_desktop_base());
    let dots = status_dot_circles(&nodes);
    assert_eq!(
        dots.len(),
        3,
        "exactly the three LIVE rows paint dots (waiting, running, awaiting_tool)"
    );
    let dot_cys: Vec<f64> = dots.iter().map(|c| c["cy"].as_f64().unwrap()).collect();
    for (index, cy) in dot_cys.iter().enumerate() {
        // The donor dot image's CENTER rides the row: (378.67 + 6.67/2) - 372.
        let expected = 372.0 + index as f64 * 29.0 + 10.005;
        assert!(
            (cy - expected).abs() < 1.5,
            "dot {index} sits on its row: cy={cy}, expected ≈ {expected}"
        );
    }
    // The terminal rows (finished -> "1h", stopped -> "1d") paint stamps
    // at their own row positions, in the compiled muted ink.
    let stamps: Vec<&Value> = nodes
        .iter()
        .filter(|n| n["type"] == "text" && matches!(n["text"].as_str(), Some("1h") | Some("1d")))
        .collect();
    assert_eq!(stamps.len(), 2, "the two terminal rows' stamps paint");
    let mut stamp_ys: Vec<f64> = stamps.iter().map(|s| s["y"].as_f64().unwrap()).collect();
    stamp_ys.sort_by(|a, b| a.partial_cmp(b).unwrap());
    assert_eq!(stamp_ys[0], 459.0, "the finished row's stamp (row 3)");
    assert_eq!(stamp_ys[1], 488.0, "the stopped row's stamp (row 4)");
    // NEVER BOTH: the dot count + stamp count equals the row count, and
    // no dot shares a row with a stamp.
    assert_eq!(
        dots.len() + stamps.len(),
        5,
        "every row paints exactly one right-edge element"
    );
    for cy in &dot_cys {
        for stamp in &stamps {
            let stamp_y = stamp["y"].as_f64().unwrap();
            assert!(
                (cy - stamp_y).abs() > 4.0,
                "no dot shares a row with a stamp: cy={cy}, stamp y={stamp_y}"
            );
        }
    }
}

#[test]
fn live_frame_flips_the_right_edge_element() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_status_list(), NOW_MS)
        .expect("v0 envelope parses");

    // waiting -> finished: the dot drops, the stamp appears.
    let frame = r#"{"sessionId": "row-waiting", "sessionStatus": "finished", "updatedAt": "2026-12-14T02:00:00.000Z"}"#;
    assert_eq!(
        d.apply_list_frame("list.status".to_string(), frame.to_string(), NOW_MS),
        1
    );
    let nodes = composed(&mut d, &mapped_desktop_base());
    let dots = status_dot_circles(&nodes);
    assert_eq!(dots.len(), 2, "the waiting row's dot dropped");
    let texts = node_texts(&nodes);
    assert!(
        texts.iter().any(|t| t == "1h"),
        "the finished flip paints the stamp: {texts:?}"
    );

    // finished -> running: the stamp drops, the dot returns.
    let frame = r#"{"sessionId": "row-finished", "sessionStatus": "running"}"#;
    assert_eq!(
        d.apply_list_frame("list.status".to_string(), frame.to_string(), NOW_MS),
        1
    );
    let nodes = composed(&mut d, &mapped_desktop_base());
    let dots = status_dot_circles(&nodes);
    assert_eq!(dots.len(), 3, "the running flip paints the dot back");
    // NEVER BOTH, per row: the flip-back's row paints a dot and no stamp.
    // The OTHER finished row (row-waiting, flipped in the first leg) keeps
    // its own "1h" — the count is per-row, so "1h" appears exactly once.
    let one_hour_count = nodes
        .iter()
        .filter(|n| n["type"] == "text" && n["text"].as_str() == Some("1h"))
        .count();
    assert_eq!(
        one_hour_count,
        1,
        "only the still-finished row's '1h' remains (the flip-back's stamp is gone): {:?}",
        node_texts(&nodes)
    );
    // The flip-back's dot sits on the finished row's own row (index 3).
    let flip_cy = dots[2]["cy"].as_f64().unwrap();
    let expected = 372.0 + 3.0 * 29.0 + 10.005;
    assert!(
        (flip_cy - expected).abs() < 1.5,
        "the flip-back dot sits on its row: cy={flip_cy}, expected ≈ {expected}"
    );
}

// ── Round 5 (core use): open/transcript, new session, send, stream ───────────
//
// The real v0 chat loop through the compiled frames: a past session opens
// with its transcript (v0 get_conversation), the composer's first submit
// launches (POST /api/v0/agents), follow-ups go to followup, and the
// session watch frames stream the reply into the thread. The wasm layer
// owns the state machine; the glue owns I/O.

fn conversation_envelope() -> String {
    r#"{"data": {
        "id": "agent-open", "status": "finished", "title": "Quarterly report",
        "updatedAt": "2026-12-14T02:00:00.000Z",
        "messages": [
            {"id": "m1", "createdAt": "2026-12-14T01:58:00.000Z", "type": "user", "text": "Draft the quarterly report"},
            {"id": "m2", "createdAt": "2026-12-14T01:59:00.000Z", "type": "assistant", "text": "Done — the draft covers Q3 and Q4."},
            {"id": "m3", "createdAt": "2026-12-14T01:59:30.000Z", "type": "narration", "text": "Reviewed the figures first."},
            {"id": "m4", "createdAt": "2026-12-14T01:59:10.000Z", "type": "thinking", "redacted": true},
            {"id": "m5", "createdAt": "2026-12-14T01:59:20.000Z", "type": "tool", "toolName": "run_python", "status": "completed"}
        ]
    }, "nextCursor": null}"#
        .to_string()
}

#[test]
fn apply_conversation_binds_the_session_and_paints_the_transcript() {
    let mut d = desktop();
    register_test_font(&mut d);
    let painted = d
        .apply_conversation(conversation_envelope())
        .expect("conversation envelope parses");
    assert_eq!(
        painted, 3,
        "user + assistant + narration paint; thinking/tool skip"
    );

    let s = state(&mut d);
    assert_eq!(s["activeSession"], "agent-open");
    assert_eq!(s["sessionStatus"], "finished");
    let thread = s["thread"].as_array().unwrap().clone();
    assert_eq!(thread.len(), 3);
    assert_eq!(thread[0]["role"], "user");
    assert_eq!(thread[0]["text"], "Draft the quarterly report");
    assert_eq!(thread[1]["role"], "assistant");
    assert_eq!(thread[1]["text"], "Done — the draft covers Q3 and Q4.");
    // Narration is progress text, not an answer — it paints as assistant
    // per the v0 conversation contract.
    assert_eq!(thread[2]["role"], "assistant");
    assert_eq!(thread[2]["text"], "Reviewed the figures first.");

    // The thread paints in the composed frame and the welcome hides (the
    // real-chat layout: composer docks, bubbles fill the column).
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    assert!(
        !texts.iter().any(|t| t.starts_with("Welcome fellow")),
        "a loaded transcript docks the composer and hides the welcome: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Draft the quarterly report"),
        "the transcript's user row paints"
    );
}

#[test]
fn apply_conversation_rejects_malformed_envelopes() {
    let mut d = desktop();
    assert!(d.apply_conversation_native("{ not json").is_err());
    assert!(d
        .apply_conversation_native(r#"{"data": {"id": "s1"}}"#)
        .is_err());
    assert!(state(&mut d)["thread"].as_array().unwrap().is_empty());
}

#[test]
fn watch_live_deltas_stream_into_the_in_flight_assistant_bubble() {
    let mut m = mobile();
    register_test_font(&mut m);
    tap(&mut m, "composer-input");
    m.insert_text("Hello".to_string());
    m.submit();
    m.bind_session("agent-live".to_string());

    let live = |delta: &str| {
        format!(
            r#"{{"sessionId": "agent-live", "id": "m-stream", "msg": {{"type": "agent.response.delta", "delta": {delta:?}}}}}"#
        )
    };
    assert_eq!(
        m.apply_watch_frame("session.live".to_string(), live("Hel")),
        1
    );
    assert_eq!(
        m.apply_watch_frame("session.live".to_string(), live("lo world")),
        1
    );
    let thread = state(&mut m)["thread"].as_array().unwrap().clone();
    assert_eq!(
        thread.len(),
        2,
        "the user row + one in-flight assistant bubble"
    );
    assert_eq!(thread[1]["role"], "assistant");
    assert_eq!(thread[1]["text"], "Hello world", "the deltas accumulate");

    // The final message upserts BY ID: the in-flight bubble (id m-stream)
    // is replaced by the authoritative text, not appended beside it.
    let final_frame = r#"{"sessionId": "agent-live", "message": {"id": "m-stream", "createdAt": "2026-12-14T03:20:00.000Z", "data": {"type": "agent.response", "response": "Hello world — final."}}}"#;
    assert_eq!(
        m.apply_watch_frame("session.message".to_string(), final_frame.to_string()),
        1
    );
    let thread = state(&mut m)["thread"].as_array().unwrap().clone();
    assert_eq!(thread.len(), 2, "the upsert replaces, never duplicates");
    assert_eq!(thread[1]["text"], "Hello world — final.");

    // The registry-shaped payload (data.type / data.response) and the flat
    // v0 shape (type / text) are both readable.
    let flat = r#"{"sessionId": "agent-live", "message": {"id": "m-extra", "createdAt": "2026-12-14T03:21:00.000Z", "type": "assistant", "text": "Flat shape."}}"#;
    assert_eq!(
        m.apply_watch_frame("session.message".to_string(), flat.to_string()),
        1
    );
    let thread = state(&mut m)["thread"].as_array().unwrap().clone();
    assert_eq!(thread.len(), 3);
    assert_eq!(thread[2]["text"], "Flat shape.");
}

#[test]
fn watch_snapshot_replaces_the_thread() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_conversation(conversation_envelope())
        .expect("conversation envelope parses");
    let snapshot = r#"{"sessionId": "agent-open", "messages": [
            {"id": "s1", "createdAt": "2026-12-14T03:00:00.000Z", "type": "user", "text": "Fresh"},
            {"id": "s2", "createdAt": "2026-12-14T03:01:00.000Z", "type": "assistant", "text": "Snapshot reply"}
        ], "activeRunnerJobs": [], "sessionStatus": "running", "title": "Fresh title"}"#;
    assert_eq!(
        d.apply_watch_frame("session.snapshot".to_string(), snapshot.to_string()),
        2
    );
    let s = state(&mut d);
    assert_eq!(s["sessionStatus"], "running");
    assert_eq!(s["thread"].as_array().unwrap().len(), 2);
    assert_eq!(s["thread"].as_array().unwrap()[0]["text"], "Fresh");
}

#[test]
fn watch_status_and_title_update_the_session_and_its_sidebar_row() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");
    d.bind_session("agent-1".to_string());
    assert_eq!(state(&mut d)["sessionStatus"], Value::Null);

    // The session watch's status frames are the ONLY live signal for
    // background agents (the list-watch frames interactive sessions
    // only) — the active session's sidebar row updates from them.
    let frame = r#"{"sessionId": "agent-1", "status": "finished"}"#;
    assert_eq!(
        d.apply_watch_frame("session.status".to_string(), frame.to_string()),
        1
    );
    let s = state(&mut d);
    assert_eq!(s["sessionStatus"], "finished");
    let rows = s["sessions"].as_array().unwrap().clone();
    assert_eq!(rows[0]["status"], "finished", "the sidebar row follows");
    assert_eq!(rows[0]["title"], "Draft the quarterly report");

    let frame = r#"{"sessionId": "agent-1", "title": "Quarterly report v2"}"#;
    assert_eq!(
        d.apply_watch_frame("session.title".to_string(), frame.to_string()),
        1
    );
    let s = state(&mut d);
    assert_eq!(
        s["sessions"].as_array().unwrap()[0]["title"],
        "Quarterly report v2",
        "the title frame retitles the sidebar row"
    );
}

#[test]
fn watch_frames_for_other_sessions_are_ignored() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");
    d.bind_session("agent-1".to_string());
    let before = state(&mut d)["thread"].clone();
    for (event, frame) in [
        (
            "session.status",
            r#"{"sessionId": "agent-2", "status": "failed"}"#,
        ),
        (
            "session.title",
            r#"{"sessionId": "agent-2", "title": "Nope"}"#,
        ),
        (
            "session.live",
            r#"{"sessionId": "agent-2", "msg": {"type": "agent.response.delta", "delta": "x"}}"#,
        ),
    ] {
        assert_eq!(
            d.apply_watch_frame(event.to_string(), frame.to_string()),
            0,
            "frames for other sessions never touch the active one"
        );
    }
    let after = state(&mut d);
    assert_eq!(before, after["thread"]);
    assert_eq!(after["sessionStatus"], Value::Null);
    assert_eq!(
        after["sessions"].as_array().unwrap()[1]["status"],
        "finished",
        "agent-2's sidebar row is untouched"
    );
}

// ── Round 7 (PLT-4026): the minimal row menu + the rename flow ───────────────
// Alec's 7:21a decision: a minimal row menu on session rows — small,
// consistent with the existing Figma styling, NOT React's UI — with
// Rename and Delete. The menu opens by LONG-PRESS (or right-click) on a
// rendered desktop row; Delete emits the delete intent (the glue calls
// v0 delete_agent) and Rename opens an inline edit on the row.

/// A long-press point on desktop row `index` (the rows control's own
/// geometry: y 333, pitch 29).
fn row_point(_ix: &AppInteractions, index: usize) -> (f64, f64) {
    (120.0, 333.0 + index as f64 * 29.0 + 14.0)
}

#[test]
fn row_menu_opens_on_a_long_pressed_rendered_row() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");

    let (x, y) = row_point(&d, 1);
    let outcome = d.row_menu(x, y);
    assert_eq!(outcome.executed(), 1, "the long-press opens the menu");
    let s = state(&mut d);
    let menu = &s["rowMenu"];
    assert_eq!(menu["sessionId"], "agent-2", "the pressed row's session");
    let options: Vec<&str> = menu["options"]
        .as_array()
        .unwrap()
        .iter()
        .filter_map(|o| o["label"].as_str())
        .collect();
    // Round 12: the menu is React's owner menu, in React's order — the
    // pin toggle leads, then Share, Rename, Add to project, Delete.
    assert_eq!(
        options,
        vec!["Pin", "Share", "Rename", "Add to project", "Delete"],
        "React's owner menu, in React's order"
    );

    // The menu paints: a small card (shadow + white rounded rect) with
    // the two option texts, ABOVE the row overlays' z band.
    let nodes = composed(&mut d, &mapped_desktop_base());
    let labels: Vec<&Value> = nodes
        .iter()
        .filter(|n| {
            n["type"] == "text" && matches!(n["text"].as_str(), Some("Rename") | Some("Delete"))
        })
        .collect();
    assert_eq!(labels.len(), 2, "both option labels paint once");
    for label in labels {
        let z = label["z_index"].as_i64().unwrap_or(0);
        assert!(z > 9043, "the menu paints above the row dots/stamps: z={z}");
        assert!(
            label["font_size_px"].as_f64().unwrap_or(0.0) == 13.0,
            "menu text uses the existing menu style"
        );
    }
    let menu_rects: Vec<&Value> = nodes
        .iter()
        .filter(|n| n["type"] == "rounded_rect" && n["z_index"].as_i64().unwrap_or(0) > 9043)
        .collect();
    assert!(!menu_rects.is_empty(), "the menu card paints");
}

#[test]
fn row_menu_option_taps_route_to_rename_and_delete_intents() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");

    let (x, y) = row_point(&d, 1);
    assert_eq!(d.row_menu(x, y).executed(), 1);
    let s = state(&mut d);
    let rename_rect = s["rowMenu"]["options"]
        .as_array()
        .unwrap()
        .iter()
        .find(|o| o["label"] == "Rename")
        .cloned()
        .expect("Rename option rect is published");

    // Tap the Rename option (plain tap — the menu is open, tap routes).
    let outcome = d.tap(
        rename_rect["x"].as_f64().unwrap() + 10.0,
        rename_rect["y"].as_f64().unwrap() + 10.0,
    );
    assert_eq!(outcome.executed(), 1);
    let s = state(&mut d);
    assert_eq!(
        s["lastAction"], "row-menu-select:agent-2:Rename",
        "the rename selection is the observable intent"
    );
    assert_eq!(s["rowMenu"], Value::Null, "the menu closed on selection");
    assert_eq!(
        s["rename"]["sessionId"], "agent-2",
        "rename mode bound the row's session"
    );
    assert_eq!(
        s["rename"]["draft"], "Seismic survey digest",
        "the rename draft seeds with the current title"
    );

    // End the rename first: a long-press while renaming cancels the edit
    // (one action per gesture), so the reopen needs a clean slate.
    assert_eq!(d.cancel_rename().executed(), 1);

    // Reopen on the same row and tap Delete.
    let (x, y) = row_point(&d, 1);
    assert_eq!(d.row_menu(x, y).executed(), 1);
    let s = state(&mut d);
    let delete_rect = s["rowMenu"]["options"]
        .as_array()
        .unwrap()
        .iter()
        .find(|o| o["label"] == "Delete")
        .cloned()
        .expect("Delete option rect is published");
    let outcome = d.tap(
        delete_rect["x"].as_f64().unwrap() + 10.0,
        delete_rect["y"].as_f64().unwrap() + 10.0,
    );
    assert_eq!(outcome.executed(), 1);
    let s = state(&mut d);
    assert_eq!(s["lastAction"], "row-menu-select:agent-2:Delete");
    assert_eq!(s["rowMenu"], Value::Null);
    // The delete intent is emitted; the row stays until the authoritative
    // refetch repaints (a failed delete must not vanish the row).
    assert_eq!(
        s["sessions"].as_array().unwrap().len(),
        3,
        "Rust only emits the intent — no optimistic vanish"
    );
}

#[test]
fn row_menu_tap_outside_closes_the_menu() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");

    let (x, y) = row_point(&d, 0);
    assert_eq!(d.row_menu(x, y).executed(), 1);
    let outcome = d.tap(900.0, 200.0); // far outside the sidebar
    assert_eq!(outcome.executed(), 1, "the dismissal re-presents");
    let s = state(&mut d);
    assert_eq!(s["rowMenu"], Value::Null, "the menu closed");
}

#[test]
fn rename_edits_type_into_the_row_not_the_composer() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");

    let (x, y) = row_point(&d, 1);
    d.row_menu(x, y);
    let s = state(&mut d);
    let rename_rect = s["rowMenu"]["options"]
        .as_array()
        .unwrap()
        .iter()
        .find(|o| o["label"] == "Rename")
        .cloned()
        .unwrap();
    d.tap(
        rename_rect["x"].as_f64().unwrap() + 10.0,
        rename_rect["y"].as_f64().unwrap() + 10.0,
    );

    let outcome = d.set_text("Renamed digest".to_string());
    assert_eq!(outcome.executed(), 1);
    let s = state(&mut d);
    assert_eq!(s["rename"]["draft"], "Renamed digest", "the draft edits");
    assert_eq!(s["text"], "", "the composer draft is untouched");
    assert_eq!(
        s["focus"], "row-rename",
        "focus reports the rename field (the glue focuses the hidden input on it)"
    );
    // The inline edit paints: the draft in the row's own title style,
    // over an edit card, above the row band.
    let nodes = composed(&mut d, &mapped_desktop_base());
    let edit = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"].as_str() == Some("Renamed digest"))
        .expect("the rename draft paints in the row slot");
    let z = edit["z_index"].as_i64().unwrap_or(0);
    assert!(z > 9044, "the edit paints above the row overlays: z={z}");
}

#[test]
fn rename_submit_commits_the_title_and_emits_the_commit() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");

    let (x, y) = row_point(&d, 1);
    d.row_menu(x, y);
    let s = state(&mut d);
    let rename_rect = s["rowMenu"]["options"]
        .as_array()
        .unwrap()
        .iter()
        .find(|o| o["label"] == "Rename")
        .cloned()
        .unwrap();
    d.tap(
        rename_rect["x"].as_f64().unwrap() + 10.0,
        rename_rect["y"].as_f64().unwrap() + 10.0,
    );
    d.set_text("  Q4 seismic digest  ".to_string());

    let outcome = d.submit();
    assert_eq!(outcome.executed(), 1, "Enter commits the rename");
    let s = state(&mut d);
    assert_eq!(
        s["renameCommitted"]["sessionId"], "agent-2",
        "the commit is observable for the glue to send"
    );
    assert_eq!(
        s["renameCommitted"]["title"], "Q4 seismic digest",
        "the commit carries the TRIMMED title"
    );
    assert_eq!(s["rename"], Value::Null, "rename mode ended");
    assert_eq!(
        s["lastAction"], "rename-commit:agent-2",
        "the commit is the observable action"
    );
    assert_eq!(
        s["sessions"].as_array().unwrap()[1]["title"],
        "Q4 seismic digest",
        "the row adopts the new title immediately (optimistic)"
    );
    assert_eq!(
        s["thread"],
        serde_json::json!([]),
        "the rename Enter never sends a chat message"
    );
    // The composed row paints the new title.
    let nodes = composed(&mut d, &mapped_desktop_base());
    assert!(
        nodes
            .iter()
            .any(|n| n["type"] == "text" && n["text"].as_str() == Some("Q4 seismic digest")),
        "the renamed title paints through the donor"
    );
}

#[test]
fn rename_empty_submit_cancels_instead_of_committing() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");

    let (x, y) = row_point(&d, 2);
    d.row_menu(x, y);
    let s = state(&mut d);
    let rename_rect = s["rowMenu"]["options"]
        .as_array()
        .unwrap()
        .iter()
        .find(|o| o["label"] == "Rename")
        .cloned()
        .unwrap();
    d.tap(
        rename_rect["x"].as_f64().unwrap() + 10.0,
        rename_rect["y"].as_f64().unwrap() + 10.0,
    );
    d.set_text("   ".to_string());

    let outcome = d.submit();
    assert_eq!(outcome.executed(), 1, "the empty commit is observable");
    let s = state(&mut d);
    assert_eq!(s["rename"], Value::Null, "rename mode ended");
    assert_eq!(
        s["renameCommitted"],
        Value::Null,
        "an empty title never commits"
    );
    assert_eq!(
        s["sessions"].as_array().unwrap()[2]["title"],
        "New session",
        "agent-3 had a null title; it keeps its fallback"
    );
}

#[test]
fn rename_cancel_keeps_the_original_title() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");

    let (x, y) = row_point(&d, 1);
    d.row_menu(x, y);
    let s = state(&mut d);
    let rename_rect = s["rowMenu"]["options"]
        .as_array()
        .unwrap()
        .iter()
        .find(|o| o["label"] == "Rename")
        .cloned()
        .unwrap();
    d.tap(
        rename_rect["x"].as_f64().unwrap() + 10.0,
        rename_rect["y"].as_f64().unwrap() + 10.0,
    );
    d.set_text("Should not stick".to_string());

    let outcome = d.cancel_rename();
    assert_eq!(outcome.executed(), 1);
    let s = state(&mut d);
    assert_eq!(s["rename"], Value::Null, "cancel clears rename mode");
    assert_eq!(s["renameCommitted"], Value::Null);
    assert_eq!(
        s["sessions"].as_array().unwrap()[1]["title"],
        "Seismic survey digest",
        "the row keeps its title"
    );
    assert_eq!(s["lastAction"], "rename-cancel");
}

#[test]
fn a_tap_while_renaming_cancels_the_rename_first() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");

    let (x, y) = row_point(&d, 1);
    d.row_menu(x, y);
    let s = state(&mut d);
    let rename_rect = s["rowMenu"]["options"]
        .as_array()
        .unwrap()
        .iter()
        .find(|o| o["label"] == "Rename")
        .cloned()
        .unwrap();
    d.tap(
        rename_rect["x"].as_f64().unwrap() + 10.0,
        rename_rect["y"].as_f64().unwrap() + 10.0,
    );

    // A tap anywhere while renaming: cancel first, swallow the tap (the
    // same tap must NOT also open the row or a menu).
    let outcome = d.tap(900.0, 200.0);
    assert_eq!(outcome.executed(), 1);
    let s = state(&mut d);
    assert_eq!(s["rename"], Value::Null);
    assert_eq!(
        s["rowMenu"],
        Value::Null,
        "no menu opened from the same tap"
    );
    assert_eq!(s["lastAction"], "rename-cancel");
}

#[test]
fn row_menu_fails_closed_where_no_row_renders() {
    // Mobile has no compiled list region: no row menu.
    let mut m = mobile();
    register_test_font(&mut m);
    m.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");
    let outcome = m.row_menu(120.0, 400.0);
    assert_eq!(outcome.executed(), 0, "mobile fails closed");
    assert_eq!(state(&mut m)["rowMenu"], Value::Null);

    // Desktop with no sessions: nothing to press.
    let mut d = desktop();
    register_test_font(&mut d);
    let outcome = d.row_menu(120.0, 333.0 + 14.0);
    assert_eq!(outcome.executed(), 0, "an empty list fails closed");
    assert_eq!(state(&mut d)["rowMenu"], Value::Null);

    // A press below the last rendered row: fail closed.
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");
    let outcome = d.row_menu(120.0, 333.0 + 3.0 * 29.0 + 14.0);
    assert_eq!(outcome.executed(), 0, "beyond the loaded rows fails closed");
    assert_eq!(state(&mut d)["rowMenu"], Value::Null);
}

#[test]
fn the_either_or_contract_holds_while_the_row_menu_is_open() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");

    let (x, y) = row_point(&d, 0);
    assert_eq!(d.row_menu(x, y).executed(), 1);
    let nodes = composed(&mut d, &mapped_desktop_base());

    // The dot column (z 9043) and stamp column (z 9042): no row may carry
    // both. The menu card (z 9046+) is chrome, not a row element.
    let dot_rows: Vec<(f64, f64)> = nodes
        .iter()
        .filter(|n| n["type"] == "circle" && n["z_index"].as_i64() == Some(9043))
        .map(|n| {
            (
                n["cx"].as_f64().unwrap_or(0.0),
                n["cy"].as_f64().unwrap_or(0.0),
            )
        })
        .collect();
    let stamp_ys: Vec<f64> = nodes
        .iter()
        .filter(|n| n["type"] == "text" && n["z_index"].as_i64() == Some(9042))
        .map(|n| n["y"].as_f64().unwrap_or(0.0))
        .collect();
    for (_, dot_y) in &dot_rows {
        assert!(
            !stamp_ys.contains(dot_y),
            "a row painted a dot AND a stamp at y={dot_y} while the menu was open"
        );
    }
    assert_eq!(dot_rows.len(), 1, "agent-1 (running) still paints its dot");
}

// ── Round 8 (PLT-4026): the five flags through the drive-next invoker ───────
// Chat search, the pinned section, the model picker, chat sharing, and
// interactive sessions — the UI authored luvatrix-side; every server
// call rides the THIN surface (globalThis.__nomicServerActions, served
// by drive-next as public/nomic-server-actions.js). This batch pins the
// Rust state contracts the glue drives.

// ── Flag 1: chat search ─────────────────────────────────────────────────────

#[test]
fn search_results_adopt_paint_and_navigate() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap(&mut d, "sidebar-search");

    // The glue adopts searchSessionsAction's results into the dialog.
    let results = r#"[{"id": "s-1", "title": "Quarterly planning", "updatedAt": "2026-12-14T03:00:00.000Z"}, {"id": "s-2", "title": null, "updatedAt": "2026-12-14T02:00:00.000Z"}]"#;
    assert_eq!(d.apply_search_results(results.to_string()), 2);

    let s = state(&mut d);
    let results_state = s["searchDialog"]["results"].as_array().unwrap();
    assert_eq!(results_state.len(), 2);
    assert_eq!(results_state[0]["id"], "s-1");
    assert_eq!(results_state[0]["title"], "Quarterly planning");
    assert_eq!(
        results_state[1]["title"], "New chat",
        "a null title falls back"
    );

    // The rows paint inside the dialog (the modal is the surface).
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    assert!(
        texts.iter().any(|t| t == "Quarterly planning"),
        "the search result paints in the dialog"
    );
    assert!(
        texts.iter().any(|t| t == "Search chats..."),
        "React's placeholder paints while the query is empty"
    );
    assert!(
        texts.iter().any(|t| t == "New chat"),
        "React's New chat row leads the list"
    );

    // Selecting a result emits the open intent and closes the dialog.
    let rect = s["searchDialog"]["results"][0].clone();
    let outcome = d.tap(
        rect["x"].as_f64().unwrap() + 40.0,
        rect["y"].as_f64().unwrap() + 10.0,
    );
    assert_eq!(outcome.executed(), 1);
    let s = state(&mut d);
    assert_eq!(s["lastAction"], "search-select:s-1");
    assert!(s["searchDialog"].is_null(), "selecting closes the dialog");

    // New chat: the dialog's leading row emits its intent and starts a
    // fresh session.
    assert_eq!(tap(&mut d, "sidebar-search"), "search-open");
    assert_eq!(d.apply_search_results(results.to_string()), 2);
    let new_chat = state(&mut d)["searchDialog"]["newChat"].clone();
    let outcome = d.tap(
        new_chat["x"].as_f64().unwrap() + 10.0,
        new_chat["y"].as_f64().unwrap() + 10.0,
    );
    assert_eq!(outcome.executed(), 1);
    let s = state(&mut d);
    assert_eq!(s["lastAction"], "search-new-chat");
    assert!(s["searchDialog"].is_null(), "New chat closes the dialog");
    assert!(
        s["activeSession"].is_null(),
        "New chat unbinds the active session"
    );
}

#[test]
fn search_results_fail_closed_on_garbage() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap(&mut d, "sidebar-search");
    assert_eq!(d.apply_search_results("not json".to_string()), 0);
    assert_eq!(d.apply_search_results("{}".to_string()), 0);
}

#[test]
fn the_search_dialog_shows_react_s_loading_and_empty_states() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap(&mut d, "sidebar-search");

    // Loading with no results: React's "Searching…" interim (the spinner
    // glyph is the icon lane's; the interim paints the labeled state).
    d.set_search_loading(true);
    let nodes = composed(&mut d, &mapped_desktop_base());
    assert!(
        node_texts(&nodes).iter().any(|t| t == "Searching…"),
        "the loading state paints"
    );

    // Results clear the loading state; an empty result set shows
    // React's empty copy.
    d.set_search_loading(false);
    d.apply_search_results("[]".to_string());
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    assert!(
        !texts.iter().any(|t| t == "Searching…"),
        "the loading state clears"
    );
    assert!(
        texts.iter().any(|t| t == "No chats found."),
        "the empty state paints"
    );
}

// ── Flag 2: the pinned section ──────────────────────────────────────────────

#[test]
fn pins_adopt_and_paint_a_pinned_section_above_the_past_rows() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");

    let pins = r#"[{"itemType": "session", "itemId": "agent-2", "title": "Seismic survey digest", "sessionStatus": "finished", "updatedAt": "2026-12-14T02:10:00.000Z"}, {"itemType": "project", "itemId": "p-1", "name": "Skunkworks", "updatedAt": "2026-12-14T02:00:00.000Z"}]"#;
    assert_eq!(
        d.apply_pins(pins.to_string()),
        1,
        "session pins only for now"
    );

    let s = state(&mut d);
    let pins_state = s["pins"].as_array().unwrap();
    assert_eq!(pins_state.len(), 1);
    assert_eq!(pins_state[0]["id"], "agent-2");

    // The compose paints a "Pinned" header + the pinned row, ABOVE the
    // Past-sessions rows (which shift down to make room).
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    assert!(
        texts.iter().any(|t| t == "Pinned"),
        "the pinned section header paints: {texts:?}"
    );
    let past_rows_y = nodes
        .iter()
        .filter(|n| n["type"] == "text" && n["z_index"].as_i64() == Some(9041))
        .map(|n| n["y"].as_f64().unwrap_or(0.0))
        .collect::<Vec<f64>>();
    let baseline = {
        let mut d2 = desktop();
        register_test_font(&mut d2);
        d2.apply_agent_list(v0_agent_list(), NOW_MS).unwrap();
        let nodes2 = composed(&mut d2, &mapped_desktop_base());
        nodes2
            .iter()
            .filter(|n| n["type"] == "text" && n["z_index"].as_i64() == Some(9041))
            .map(|n| n["y"].as_f64().unwrap_or(0.0))
            .collect::<Vec<f64>>()
    };
    assert!(
        past_rows_y[0] > baseline[0],
        "the past rows shift below the pinned section: {} vs {}",
        past_rows_y[0],
        baseline[0]
    );

    // An empty pins payload clears the section (the layout returns).
    assert_eq!(d.apply_pins("[]".to_string()), 0);
    assert_eq!(state(&mut d)["pins"].as_array().unwrap().len(), 0);
}

#[test]
fn the_row_menu_offers_pin_and_share_alongside_rename_and_delete() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");

    let (x, y) = row_point(&d, 0);
    assert_eq!(d.row_menu(x, y).executed(), 1);
    let labels: Vec<String> = state(&mut d)["rowMenu"]["options"]
        .as_array()
        .unwrap()
        .iter()
        .map(|o| o["label"].as_str().unwrap_or("").to_string())
        .collect();
    assert_eq!(
        labels,
        vec!["Pin", "Share", "Rename", "Add to project", "Delete"]
    );

    // A pinned row flips its FIRST option to Unpin.
    let pins = r#"[{"itemType": "session", "itemId": "agent-1", "title": "Draft the quarterly report", "sessionStatus": "running", "updatedAt": "2026-12-14T03:18:53.585Z"}]"#;
    assert_eq!(d.apply_pins(pins.to_string()), 1);
    let (x, y) = row_point(&d, 0);
    assert_eq!(d.row_menu(x, y).executed(), 1);
    let labels: Vec<String> = state(&mut d)["rowMenu"]["options"]
        .as_array()
        .unwrap()
        .iter()
        .map(|o| o["label"].as_str().unwrap_or("").to_string())
        .collect();
    assert_eq!(
        labels,
        vec!["Unpin", "Share", "Rename", "Add to project", "Delete"]
    );

    // Selecting Pin / Unpin emits the intent.
    let s = state(&mut d);
    let pin_rect = s["rowMenu"]["options"]
        .as_array()
        .unwrap()
        .iter()
        .find(|o| o["label"] == "Unpin")
        .cloned()
        .unwrap();
    let outcome = d.tap(
        pin_rect["x"].as_f64().unwrap() + 10.0,
        pin_rect["y"].as_f64().unwrap() + 10.0,
    );
    assert_eq!(outcome.executed(), 1);
    assert_eq!(state(&mut d)["lastAction"], "row-menu-select:agent-1:Unpin");
}

// ── Flag 3: the model picker ────────────────────────────────────────────────

#[test]
fn model_options_come_from_the_server_and_flow_to_selection() {
    let mut d = desktop();
    register_test_font(&mut d);
    // The served row: `value` is the ModelName the launch paths send;
    // `label` is the display row (PickerModel in enabled-models.ts).
    let options = r#"{"models": [{"value": "claude-sonnet-5-5", "label": "Claude Sonnet 5.5"}, {"value": "gpt-6.2", "label": "GPT 6.2"}], "recommended": [], "defaultModel": "claude-sonnet-5-5"}"#;
    assert!(d.set_model_options(options.to_string()));

    let s = state(&mut d);
    assert_eq!(
        s["modelOptions"],
        serde_json::json!(["Auto", "Claude Sonnet 5.5", "GPT 6.2"])
    );
    assert_eq!(s["selectedModel"], "auto", "Auto is the initial selection");

    // The model menu lists the real display rows (not the demo-era constants).
    tap(&mut d, "model");
    let s = state(&mut d);
    let menu_labels: Vec<String> = s["menuOptions"]
        .as_array()
        .unwrap()
        .iter()
        .map(|o| o["label"].as_str().unwrap_or("").to_string())
        .collect();
    assert_eq!(menu_labels, vec!["Auto", "Claude Sonnet 5.5", "GPT 6.2"]);

    // Selecting paints the chip with the LABEL and persists the VALUE.
    let gpt = s["menuOptions"]
        .as_array()
        .unwrap()
        .iter()
        .find(|o| o["label"] == "GPT 6.2")
        .cloned()
        .unwrap();
    let outcome = d.tap(
        gpt["x"].as_f64().unwrap() + 10.0,
        gpt["y"].as_f64().unwrap() + 10.0,
    );
    assert_eq!(outcome.executed(), 1);
    let s = state(&mut d);
    assert_eq!(s["chip"], "GPT 6.2");
    assert_eq!(
        s["selectedModel"], "gpt-6.2",
        "the launch paths send the served value, not the display label"
    );

    // The demo-era hardcoded model rows are gone.
    assert_ne!(
        s["modelOptions"],
        serde_json::json!(["Auto", "Sonnet 4.5", "Opus 4.5", "Haiku 4.5"])
    );
}

#[test]
fn model_options_absent_means_the_demo_menu_stays() {
    // Without server options (invoker unserved), the picker keeps its
    // painted affordance — it never renders an empty menu.
    let mut d = desktop();
    register_test_font(&mut d);
    let s = state(&mut d);
    assert_eq!(
        s["modelOptions"],
        serde_json::json!(["Auto", "Sonnet 4.5", "Opus 4.5", "Haiku 4.5"]),
        "the compiled demo rows are the fail-soft default"
    );
}

// ── Flag 4: chat sharing — round 14 rebuilds it as React's dialog ───────────
// Divergence check verdict: the round-8 share card diverged from React's
// full share surface (packages/components/src/assistant/
// session-sharing-controls.tsx SessionShareView): React's copy is
// "Share session" framing, a General access SELECT whose choices carry
// labels AND descriptions ("Everyone at your organization can view" —
// never "Anyone (read)"), the write choice DISABLED (not hidden) while
// !canCollaborate, and a Copy link + Done footer. Standing rule: React
// is the default — the card is rebuilt as React's modal, centered in
// the main column. React's choice icons (Lock/UsersThree/LinkSimple/
// Buildings) are not in the compiled capture: the interim paints the
// labeled rows without them (documented deviation; the glyphs are
// reported for the icon-asset lane, PR #447).

#[test]
fn the_share_dialog_opens_with_react_s_framing_and_choices() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");

    // The glue fetches getSessionSharingState, then hands it to Rust.
    let state_json = r#"{"sessionId": "agent-2", "sharing": {"preset": "PRIVATE"}, "canCollaborate": true, "owner": {"name": "E2E Agent", "email": "agent@drive-e2e.local", "image": null}}"#;
    assert!(
        d.open_share_dialog(state_json.to_string()),
        "the dialog opens on the sharing state"
    );

    let s = state(&mut d);
    let dialog = &s["shareDialog"];
    assert_eq!(dialog["sessionId"], "agent-2");
    assert_eq!(dialog["preset"], "PRIVATE");
    assert_eq!(dialog["level"], "READ", "a private session reads as READ");
    assert_eq!(dialog["canCollaborate"], true);
    assert_eq!(dialog["optionsOpen"], false, "the select starts closed");
    assert_eq!(
        dialog["trigger"]["label"], "Private",
        "the trigger reads the current choice"
    );
    assert_eq!(
        dialog["trigger"]["description"],
        "Only you can access this session."
    );

    // React's framing copy paints, centered in the main column.
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    for copy in [
        "Share session",
        "Choose who can access this session and what they can do.",
        "General access",
        "Private",
        "Only you can access this session.",
        "Copy link",
        "Done",
    ] {
        assert!(
            texts.iter().any(|t| t == copy),
            "`{copy}` paints: {texts:?}"
        );
    }
    let card: Vec<&Value> = nodes
        .iter()
        .filter(|n| n["type"] == "rounded_rect" && n["z_index"].as_i64().unwrap_or(0) > 9090)
        .collect();
    assert!(!card.is_empty(), "the dialog card paints above the menus");
    assert!(
        card[0]["x"].as_f64().unwrap() >= 256.0,
        "the dialog centers in the main column"
    );
}

#[test]
fn the_share_select_opens_react_s_choice_rows_and_maps_selections() {
    let mut d = desktop();
    register_test_font(&mut d);
    let state_json = r#"{"sessionId": "agent-2", "sharing": {"preset": "PRIVATE"}, "canCollaborate": true, "owner": null}"#;
    assert!(d.open_share_dialog(state_json.to_string()));

    // Tapping the trigger opens the select's choice rows: React's
    // dedicated-instance set for a home session — Private, the org view
    // choice, and the org chat choice (canCollaborate unlocks it).
    let trigger = state(&mut d)["shareDialog"]["trigger"].clone();
    d.tap(
        trigger["x"].as_f64().unwrap() + 10.0,
        trigger["y"].as_f64().unwrap() + 10.0,
    );
    let s = state(&mut d);
    assert_eq!(s["shareDialog"]["optionsOpen"], true);
    let choices = s["shareDialog"]["choices"].as_array().unwrap();
    let labels: Vec<&str> = choices.iter().filter_map(|c| c["label"].as_str()).collect();
    assert_eq!(
        labels,
        vec![
            "Private",
            "Everyone at your organization can view",
            "Everyone at your organization can chat"
        ],
        "React's dedicated choices, in React's order"
    );
    assert_eq!(
        choices[1]["description"],
        "Anyone in your org can view this session and its uploads."
    );
    assert_eq!(
        choices[2]["description"],
        "Anyone in your org can view and send messages in this session."
    );
    assert_eq!(choices[0]["disabled"], false);
    assert_eq!(choices[2]["disabled"], false, "canCollaborate unlocks chat");

    // The dialog paints the choice descriptions (React's two-line rows).
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    assert!(
        texts
            .iter()
            .any(|t| t == "Anyone in your org can view and send messages in this session."),
        "the choice descriptions paint"
    );

    // Selecting the chat choice emits the round-8 intent shape (the
    // glue's updateSessionSharing contract is unchanged), closes the
    // dropdown, and KEEPS the dialog open with the optimistic state.
    let choice = choices[2].clone();
    let outcome = d.tap(
        choice["x"].as_f64().unwrap() + 10.0,
        choice["y"].as_f64().unwrap() + 10.0,
    );
    assert_eq!(outcome.executed(), 1);
    let s = state(&mut d);
    assert_eq!(s["lastAction"], "share-select:agent-2:ORG:WRITE");
    assert_eq!(
        s["shareDialog"]["optionsOpen"], false,
        "the select closes on a selection"
    );
    assert!(
        !s["shareDialog"].is_null(),
        "the dialog stays open, like React's"
    );
    assert_eq!(
        s["shareDialog"]["trigger"]["label"], "Everyone at your organization can chat",
        "the trigger reads the optimistic choice"
    );
}

#[test]
fn collaboration_gates_the_write_choice_disabled_not_hidden() {
    let mut d = desktop();
    register_test_font(&mut d);
    // Current ORG:WRITE with canCollaborate=false: React still offers
    // the write choice (showWrite passes on the current level) but
    // DISABLED — the shell's round-8 card HID it.
    let state_json = r#"{"sessionId": "s-1", "sharing": {"preset": "ORG", "level": "WRITE"}, "canCollaborate": false, "owner": null}"#;
    assert!(d.open_share_dialog(state_json.to_string()));
    let trigger = state(&mut d)["shareDialog"]["trigger"].clone();
    d.tap(
        trigger["x"].as_f64().unwrap() + 10.0,
        trigger["y"].as_f64().unwrap() + 10.0,
    );
    let shared_state = state(&mut d);
    let choices = shared_state["shareDialog"]["choices"].as_array().unwrap();
    let labels: Vec<&str> = choices.iter().filter_map(|c| c["label"].as_str()).collect();
    assert_eq!(
        labels,
        vec![
            "Private",
            "Everyone at your organization can view",
            "Everyone at your organization can chat"
        ],
        "the write choice stays visible on a write session"
    );
    assert_eq!(
        choices[2]["disabled"], true,
        "disabled while !canCollaborate"
    );
    assert_eq!(choices[1]["disabled"], false, "the view choice stays open");

    // A tap on the disabled row emits nothing and keeps the dropdown.
    let before = state(&mut d)["lastAction"].clone();
    let outcome = d.tap(
        choices[2]["x"].as_f64().unwrap() + 10.0,
        choices[2]["y"].as_f64().unwrap() + 10.0,
    );
    assert_eq!(outcome.executed(), 1, "the dropdown region was hit");
    assert_eq!(
        state(&mut d)["lastAction"],
        before,
        "a disabled choice emits no intent"
    );
    assert_eq!(state(&mut d)["shareDialog"]["optionsOpen"], true);

    // The current choice rings in the open dropdown (React's selected item).
    let current = &choices[2];
    let expected_ring_x = current["x"].as_f64().unwrap_or(f64::NAN) + 4.0;
    let nodes = composed(&mut d, &mapped_desktop_base());
    let rings: Vec<&Value> = nodes
        .iter()
        .filter(|n| {
            // The ring is the dialog's only row-fill rounded rect above
            // the menu band; it insets 4px into the current row.
            n["type"] == "rounded_rect"
                && n["z_index"].as_i64().unwrap_or(0) > 9090
                && n["x"].as_f64() == Some(expected_ring_x)
                && n["color_rgba"]
                    .as_array()
                    .map(|c| c.first() == Some(&serde_json::json!(107)))
                    .unwrap_or(false)
        })
        .collect();
    assert_eq!(rings.len(), 1, "the current choice's row rings: {rings:?}");
}

#[test]
fn the_share_dialog_footer_copies_and_done_closes() {
    let mut d = desktop();
    register_test_font(&mut d);
    let state_json = r#"{"sessionId": "agent-2", "sharing": {"preset": "PRIVATE"}, "canCollaborate": true, "owner": null}"#;
    assert!(d.open_share_dialog(state_json.to_string()));

    // Copy link emits its intent (the glue writes the clipboard and
    // reports back); the label flips to Copied and reverts.
    let copy = state(&mut d)["shareDialog"]["copyLink"].clone();
    let outcome = d.tap(
        copy["x"].as_f64().unwrap() + 10.0,
        copy["y"].as_f64().unwrap() + 10.0,
    );
    assert_eq!(outcome.executed(), 1);
    assert_eq!(state(&mut d)["lastAction"], "share-copy:agent-2");
    assert_eq!(
        state(&mut d)["shareDialog"]["copied"],
        false,
        "the flip waits for the glue's report"
    );
    d.set_share_link_copied(true);
    let nodes = composed(&mut d, &mapped_desktop_base());
    assert!(
        node_texts(&nodes).iter().any(|t| t == "Copied"),
        "the button reads Copied after the copy lands"
    );
    d.set_share_link_copied(false);
    let nodes = composed(&mut d, &mapped_desktop_base());
    assert!(
        node_texts(&nodes).iter().any(|t| t == "Copy link"),
        "the button reverts after React's two seconds"
    );

    // Done closes the dialog without an intent.
    let before = state(&mut d)["lastAction"].clone();
    let done = state(&mut d)["shareDialog"]["done"].clone();
    let outcome = d.tap(
        done["x"].as_f64().unwrap() + 10.0,
        done["y"].as_f64().unwrap() + 10.0,
    );
    assert_eq!(outcome.executed(), 1);
    let s = state(&mut d);
    assert_eq!(s["lastAction"], before, "Done emits no intent");
    assert!(s["shareDialog"].is_null(), "Done closed the dialog");

    // An outside tap closes a reopened dialog too.
    assert!(d.open_share_dialog(state_json.to_string()));
    let outcome = d.tap(900.0, 200.0);
    assert_eq!(outcome.executed(), 1);
    assert!(state(&mut d)["shareDialog"].is_null());
}

#[test]
fn the_share_dialog_reads_sandbox_copy_when_the_instance_is_self_serve() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.set_self_serve_mode(true);
    let state_json = r#"{"sessionId": "s-1", "sharing": {"preset": "ORG", "level": "READ"}, "canCollaborate": true, "owner": null}"#;
    assert!(d.open_share_dialog(state_json.to_string()));
    let trigger = state(&mut d)["shareDialog"]["trigger"].clone();
    d.tap(
        trigger["x"].as_f64().unwrap() + 10.0,
        trigger["y"].as_f64().unwrap() + 10.0,
    );
    let s = state(&mut d);
    assert_eq!(s["shareDialog"]["selfServe"], true);
    let choices = s["shareDialog"]["choices"].as_array().unwrap();
    let labels: Vec<&str> = choices.iter().filter_map(|c| c["label"].as_str()).collect();
    assert_eq!(
        labels,
        vec![
            "Private",
            "Anyone with the link can view",
            "Anyone with the link can chat"
        ],
        "React's sandbox copy"
    );
    assert_eq!(
        choices[1]["description"],
        "Anyone signed in with the link can view this session."
    );
    assert_eq!(
        choices[2]["description"],
        "Anyone signed in with the link can view and send messages."
    );

    // And the dedicated copy returns when the mode flips back.
    d.set_self_serve_mode(false);
    let s = state(&mut d);
    assert_eq!(s["shareDialog"]["selfServe"], false);
    let choices = s["shareDialog"]["choices"].as_array().unwrap();
    assert_eq!(
        choices[1]["label"],
        "Everyone at your organization can view"
    );
}

// ── Flag 5: interactive sessions ────────────────────────────────────────────

#[test]
fn chat_history_merges_interactive_rows_marked_by_kind() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");

    let history = r#"{"success": true, "chatHistory": [{"id": "chat-1", "title": "Website revamp", "sessionStatus": "waiting", "updatedAt": "2026-12-14T03:30:00.000Z"}, {"id": "chat-2", "title": null, "sessionStatus": "finished", "updatedAt": "2026-12-14T03:00:00.000Z"}]}"#;
    assert_eq!(d.merge_chat_history(history.to_string()), 2);

    let s = state(&mut d);
    let sessions = s["sessions"].as_array().unwrap();
    assert_eq!(sessions.len(), 5, "3 background + 2 interactive");
    assert_eq!(sessions[0]["id"], "chat-1", "interactive chats sort first");
    assert_eq!(sessions[0]["kind"], "interactive");
    assert_eq!(sessions[1]["kind"], "interactive");
    assert_eq!(sessions[1]["title"], "New chat", "null title falls back");
    assert_eq!(sessions[2]["id"], "agent-1");
    assert_eq!(sessions[2]["kind"], "background");

    // Binding an interactive session publishes its kind (the glue routes
    // submits to /api/assistant/<id>/submit and stops to /api/assistant/abort).
    d.bind_session("chat-1".to_string());
    assert_eq!(state(&mut d)["activeSessionKind"], "interactive");
    d.bind_session("agent-1".to_string());
    assert_eq!(state(&mut d)["activeSessionKind"], "background");
    assert_eq!(
        state(&mut d)["activeSessionKind"],
        "background",
        "binding a background agent flips the kind"
    );
}

#[test]
fn chat_history_merges_updates_existing_rows_and_ignores_garbage() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");

    // A list-watch title frame may have already added an interactive row;
    // the merge updates it in place (no duplicate).
    d.apply_list_frame(
        "list.title".to_string(),
        r#"{"sessionId": "chat-1", "title": "Website revamp"}"#.to_string(),
        NOW_MS,
    );
    let history = r#"{"success": true, "chatHistory": [{"id": "chat-1", "title": "Website revamp (v2)", "sessionStatus": "running", "updatedAt": "2026-12-14T03:35:00.000Z"}]}"#;
    assert_eq!(d.merge_chat_history(history.to_string()), 1);
    let s = state(&mut d);
    let sessions = s["sessions"].as_array().unwrap();
    assert_eq!(
        sessions.len(),
        4,
        "the pre-announced row merged, not duplicated"
    );
    assert_eq!(sessions[0]["id"], "chat-1");
    assert_eq!(sessions[0]["title"], "Website revamp (v2)");
    assert_eq!(sessions[0]["kind"], "interactive");

    assert_eq!(d.merge_chat_history("not json".to_string()), 0);
    assert_eq!(d.merge_chat_history(r#"{"success": false}"#.to_string()), 0);
}

// ── Round 9 (LUV-119 continuation): the painted rows own the taps ───────────
// The rows control's static grid (control y 333) sits one label-band above
// the compiled rows' painted grid (first title y 372 on the mapped desktop
// frame): a tap on a VISIBLE row selected the row below it, a long-press
// menu'd the wrong session, and the pinned section's shifted rows made the
// offset worse (painted past row j landed on combined row pins+2+j). Pin
// rows had no identity at all — a tap on a pin row fell through to the
// past-row grid and opened whichever session the stale grid named.
//
// This round pins the painted truth: a tap or long-press targets the row
// that PAINTED under the pointer — the combined painted list (pin rows
// first, then the past rows; the "Pinned" header and the "Past sessions"
// label bands are not rows) — the persistent highlight paints on the
// selected row's painted band, and ui_state exposes that combined `rows`
// list (id + kind) so the glue opens the chat that rendered.

/// A tap point on the painted row band `index` of the combined painted
/// rows (the mapped desktop frame's own geometry: first title y 372,
/// pitch 29). Compose must have run — this is the runtime-realistic path.
fn painted_row_point(_ix: &AppInteractions, index: usize) -> (f64, f64) {
    (120.0, 372.0 + index as f64 * 29.0 + 14.0)
}

#[test]
fn a_tap_on_a_painted_past_row_selects_that_row() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");
    d.compose(mapped_desktop_base())
        .expect("the mapped frame composes");

    // The first painted row's band selects row 0 — the row whose title
    // painted there, not the row the stale control grid named.
    let (x, y) = painted_row_point(&d, 0);
    let outcome = d.tap(x, y);
    assert_eq!(
        outcome.last_action(),
        "select-row:0",
        "the first painted row selects row 0"
    );
    assert_eq!(state(&mut d)["selection"]["past-row"], 0);

    // A lower painted row selects its own index too.
    let (x, y) = painted_row_point(&d, 2);
    let outcome = d.tap(x, y);
    assert_eq!(outcome.last_action(), "select-row:2");
    assert_eq!(state(&mut d)["selection"]["past-row"], 2);

    // The section-header band above the rows is not a row: the prior
    // selection stands (the tap executes — a control region was hit —
    // but names no row).
    d.tap(120.0, 343.0 + 9.0);
    assert_eq!(
        state(&mut d)["selection"]["past-row"],
        2,
        "the label band selects nothing"
    );
}

#[test]
fn a_long_press_on_a_painted_row_menus_that_row() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");
    d.compose(mapped_desktop_base())
        .expect("the mapped frame composes");

    // The label band opens no menu (checked first — a later press swaps
    // or closes an OPEN menu, which is its own contract).
    let outcome = d.row_menu(120.0, 343.0 + 9.0);
    assert_eq!(outcome.executed(), 0, "the label band is not a row");
    assert_eq!(state(&mut d)["rowMenu"], Value::Null);

    // The second painted row's band menus ITS session (agent-2), not the
    // session one grid slot down.
    let (x, y) = painted_row_point(&d, 1);
    let outcome = d.row_menu(x, y);
    assert_eq!(outcome.executed(), 1);
    assert_eq!(
        state(&mut d)["rowMenu"]["sessionId"],
        "agent-2",
        "the menu anchors the session that painted under the press"
    );
}

#[test]
fn a_tap_on_a_painted_pin_row_targets_the_pinned_session() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");
    // Pins deliberately NOT in list-head order: the pinned rows paint
    // their own sessions regardless of where those sessions sit in the
    // past list.
    let pins = r#"[
            {"itemType": "session", "itemId": "agent-3", "title": "Untitled chat", "sessionStatus": "failed", "updatedAt": "2026-12-14T01:00:00.000Z"},
            {"itemType": "session", "itemId": "agent-1", "title": "Draft the quarterly report", "sessionStatus": "running", "updatedAt": "2026-12-14T03:18:53.585Z"}
        ]"#;
    assert_eq!(d.apply_pins(pins.to_string()), 2);
    d.compose(mapped_desktop_base())
        .expect("the mapped frame composes");

    // Recency order paints agent-1 (03:18) ahead of agent-3 (01:00);
    // pin row 0's painted band targets the PIN that painted there,
    // exposed through the combined rows list the glue opens by id.
    let (x, y) = painted_row_point(&d, 0);
    let outcome = d.tap(x, y);
    assert_eq!(outcome.last_action(), "select-row:0");
    let s = state(&mut d);
    assert_eq!(s["selection"]["past-row"], 0);
    assert_eq!(s["rows"][0]["id"], "agent-1", "rows[0] is the newest pin");
    assert_eq!(s["rows"][0]["kind"], "pin");
    assert_eq!(s["rows"][1]["id"], "agent-3", "rows[1] is the older pin");
    assert_eq!(
        s["rows"][2]["id"], "agent-1",
        "rows[2] is the first past row"
    );
    assert_eq!(s["rows"][2]["kind"], "past");

    // The pinned section's header band is not a row; the past label band
    // (below the pin rows) is not either — the first PAST row paints one
    // band below it (combined index pins + past 0 = 2).
    d.tap(120.0, 343.0 + 9.0);
    assert_eq!(
        state(&mut d)["selection"]["past-row"],
        0,
        "the pinned header band changes nothing"
    );
    let (x, y) = painted_row_point(&d, 2 + 1);
    d.tap(x, y);
    let s = state(&mut d);
    assert_eq!(
        s["selection"]["past-row"], 2,
        "the first painted past row is combined row 2 (two pins ahead of it)"
    );
    assert_eq!(
        s["rows"][2]["id"], "agent-1",
        "the past list restarts under the pinned section"
    );

    // A long-press on a pin row menus the pinned session.
    let (x, y) = painted_row_point(&d, 1);
    let outcome = d.row_menu(x, y);
    assert_eq!(outcome.executed(), 1);
    assert_eq!(
        state(&mut d)["rowMenu"]["sessionId"],
        "agent-3",
        "the pin row's menu anchors the pinned session that painted there"
    );
}

#[test]
fn the_row_highlight_paints_on_the_painted_band() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");
    d.compose(mapped_desktop_base())
        .expect("the mapped frame composes");

    // Select the third painted row; the highlight paints on ITS band.
    let (x, y) = painted_row_point(&d, 2);
    d.tap(x, y);
    let nodes = composed(&mut d, &mapped_desktop_base());
    let highlights: Vec<&Value> = nodes
        .iter()
        .filter(|n| {
            n["type"] == "rounded_rect"
                && n["y"].as_f64() == Some(372.0 + 2.0 * 29.0)
                && n["color_rgba"]
                    .as_array()
                    .map(|c| c.first() == Some(&serde_json::json!(107)))
                    .unwrap_or(false)
        })
        .collect();
    assert_eq!(
        highlights.len(),
        1,
        "the highlight paints on the selected row's painted band: {highlights:?}"
    );

    // With pins, the past rows shift down a band — the highlight follows
    // the shifted painted band of the row that painted there.
    let pins = r#"[{"itemType": "session", "itemId": "agent-2", "title": "Seismic survey digest", "sessionStatus": "finished", "updatedAt": "2026-12-14T02:10:00.000Z"}]"#;
    assert_eq!(d.apply_pins(pins.to_string()), 1);
    // The second painted past row's band (slot 3: pin row, label band,
    // then two past rows) is combined row 2 — the highlight paints on
    // ITS shifted band.
    let (x, y) = painted_row_point(&d, 3);
    d.tap(x, y);
    assert_eq!(state(&mut d)["selection"]["past-row"], 2);
    let nodes = composed(&mut d, &mapped_desktop_base());
    let highlights: Vec<&Value> = nodes
        .iter()
        .filter(|n| {
            n["type"] == "rounded_rect"
                && n["y"].as_f64() == Some(372.0 + 3.0 * 29.0)
                && n["color_rgba"]
                    .as_array()
                    .map(|c| c.first() == Some(&serde_json::json!(107)))
                    .unwrap_or(false)
        })
        .collect();
    assert_eq!(
        highlights.len(),
        1,
        "the highlight follows the shifted painted band: {highlights:?}"
    );
}

#[test]
fn the_combined_rows_list_publishes_in_paint_order() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");
    d.compose(mapped_desktop_base())
        .expect("the mapped frame composes");

    // No pins: the combined list is the past list — ids and kinds line up.
    let s = state(&mut d);
    let rows = s["rows"].as_array().expect("rows publishes");
    assert_eq!(rows.len(), 3);
    assert_eq!(rows[0]["id"], "agent-1");
    assert_eq!(rows[0]["kind"], "past");

    // With pins: pin rows first (their served order), then the past rows.
    let pins = r#"[
            {"itemType": "session", "itemId": "agent-3", "title": "Untitled chat", "sessionStatus": "failed", "updatedAt": "2026-12-14T01:00:00.000Z"},
            {"itemType": "session", "itemId": "agent-1", "title": "Draft the quarterly report", "sessionStatus": "running", "updatedAt": "2026-12-14T03:18:53.585Z"}
        ]"#;
    assert_eq!(d.apply_pins(pins.to_string()), 2);
    let s = state(&mut d);
    let rows = s["rows"].as_array().expect("rows publishes");
    assert_eq!(rows.len(), 5, "pins first, then every past row");
    assert_eq!(rows[0]["id"], "agent-1", "the newest pin leads");
    assert_eq!(rows[0]["kind"], "pin");
    assert_eq!(rows[1]["id"], "agent-3");
    assert_eq!(rows[1]["kind"], "pin");
    assert_eq!(rows[2]["id"], "agent-1");
    assert_eq!(rows[2]["kind"], "past");
    assert_eq!(rows[4]["id"], "agent-3");
    assert_eq!(rows[4]["kind"], "past");

    // An empty pins payload collapses back to the past list.
    assert_eq!(d.apply_pins("[]".to_string()), 0);
    let s = state(&mut d);
    let rows = s["rows"].as_array().unwrap();
    assert_eq!(rows.len(), 3);
    assert!(rows.iter().all(|r| r["kind"] == "past"));
}

// ── Round 10 (LUV-119 continuation): the pinned section's order and page ────
// React's pinned section (packages/components/src/pins/): pins sort by
// recency of activity — a pin whose activity is still resolving sorts
// first, then newest updatedAt first — and show five at a time, with a
// "Show more" / "Show less" footer (SidebarListPagination, page size 5)
// only when something is hidden or more than a page shows. The shell
// kept the served order and painted every pin, so a busy sidebar's
// pinned section could crowd the past list out of the compiled region
// entirely. This round pins the order and the page.

/// Seven past sessions (the pagination fixtures need more than one page).
fn seven_agent_list() -> String {
    let mut rows = String::new();
    for index in 1..=7 {
        if index > 1 {
            rows.push_str(",\n            ");
        }
        rows.push_str(&format!(
            r#"{{"id": "agent-{index}", "status": "finished", "title": "Past session {index}", "updatedAt": "2026-12-14T0{index}:00:00.000Z"}}"#
        ));
    }
    format!(r#"{{"data": [{rows}], "nextCursor": null}}"#)
}

fn seven_pins() -> String {
    let mut rows = String::new();
    for index in 1..=7 {
        if index > 1 {
            rows.push_str(",\n            ");
        }
        // Served newest-first (hour 8-index), so the recency sort keeps
        // the served order and the page math reads plainly.
        rows.push_str(&format!(
            r#"{{"itemType": "session", "itemId": "agent-{index}", "title": "Pinned {index}", "sessionStatus": "finished", "updatedAt": "2026-12-14T0{hour}:00:00.000Z"}}"#,
            hour = 8 - index,
        ));
    }
    format!(r#"[{rows}]"#)
}

#[test]
fn pins_sort_newest_first_among_themselves() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");
    // Served order: agent-2 (02:10), agent-1 (03:18), agent-3 (no
    // updatedAt — its activity is still resolving). The pinned section
    // sorts: the resolving pin first, then newest first.
    let pins = r#"[
            {"itemType": "session", "itemId": "agent-2", "title": "Middle pin", "sessionStatus": "finished", "updatedAt": "2026-12-14T02:10:00.000Z"},
            {"itemType": "session", "itemId": "agent-1", "title": "Newest pin", "sessionStatus": "running", "updatedAt": "2026-12-14T03:18:53.585Z"},
            {"itemType": "session", "itemId": "agent-3", "title": "Resolving pin", "sessionStatus": "failed"}
        ]"#;
    assert_eq!(d.apply_pins(pins.to_string()), 3);

    let s = state(&mut d);
    let rows = s["rows"].as_array().unwrap();
    assert_eq!(rows[0]["id"], "agent-3", "a resolving pin sorts first");
    assert_eq!(rows[1]["id"], "agent-1", "the newest pin sorts next");
    assert_eq!(rows[2]["id"], "agent-2", "the older pin sorts last");

    // The painted bands carry the sorted order (the compiled row style
    // at the pinned grid: first title y 372, pitch 29).
    let nodes = composed(&mut d, &mapped_desktop_base());
    for (expected_index, title) in [
        (0usize, "Resolving pin"),
        (1, "Newest pin"),
        (2, "Middle pin"),
    ] {
        let band = styled_text_nodes(&nodes, title);
        assert_eq!(band.len(), 1, "pin `{title}` paints once");
        assert_eq!(
            band[0]["y"].as_f64(),
            Some(372.0 + expected_index as f64 * 29.0),
            "pin `{title}` paints at sorted band {expected_index}"
        );
    }
}

#[test]
fn pins_paginate_five_at_a_time_with_show_more_and_show_less() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(seven_agent_list(), NOW_MS)
        .expect("v0 envelope parses");
    assert_eq!(d.apply_pins(seven_pins().to_string()), 7);

    // First page: five pin rows, a "Show more" footer, no "Show less".
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    for index in 1..=5 {
        assert!(
            texts.contains(&format!("Pinned {index}")),
            "page one paints pin {index}: {texts:?}"
        );
    }
    for index in 6..=7 {
        assert!(
            !texts.contains(&format!("Pinned {index}")),
            "pin {index} stays hidden on page one"
        );
    }
    assert!(texts.iter().any(|t| t == "Show more"), "Show more paints");
    assert!(
        !texts.iter().any(|t| t == "Show less"),
        "Show less paints only past the first page"
    );

    // The past section shifts below the footer (five pins + the header
    // + the footer band), and the "Show more" band is not a row.
    let nodes = composed(&mut d, &mapped_desktop_base());
    let past_label_y: Vec<f64> = nodes
        .iter()
        .filter(|n| n["type"] == "text" && n["text"] == "Past sessions")
        .filter_map(|n| n["y"].as_f64())
        .collect();
    assert_eq!(
        past_label_y,
        vec![372.0 + 6.0 * 29.0],
        "the past label sits below the pinned page and its footer"
    );
    let (x, y) = painted_row_point(&d, 5);
    let outcome = d.tap(x, y);
    assert_eq!(
        outcome.last_action(),
        "pins-show-more",
        "the Show more band shows the next page"
    );

    // After Show more: every pin paints, "Show less" replaces "Show
    // more", and the past section shifts further down.
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    for index in 1..=7 {
        assert!(
            texts.contains(&format!("Pinned {index}")),
            "pin {index} paints"
        );
    }
    assert!(
        !texts.iter().any(|t| t == "Show more"),
        "nothing stays hidden"
    );
    assert!(texts.iter().any(|t| t == "Show less"), "Show less paints");

    let (x, y) = painted_row_point(&d, 7);
    let outcome = d.tap(x, y);
    assert_eq!(
        outcome.last_action(),
        "pins-show-less",
        "the Show less band collapses back to the first page"
    );
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    assert!(
        texts.iter().any(|t| t == "Show more"),
        "collapsed back to page one"
    );
    assert!(
        !texts.iter().any(|t| t == "Show less"),
        "Show less hides again"
    );

    // Exactly one page: no footer at all.
    let pins = r#"[
            {"itemType": "session", "itemId": "agent-1", "title": "Pinned 1", "sessionStatus": "finished", "updatedAt": "2026-12-14T03:00:00.000Z"},
            {"itemType": "session", "itemId": "agent-2", "title": "Pinned 2", "sessionStatus": "finished", "updatedAt": "2026-12-14T02:00:00.000Z"},
            {"itemType": "session", "itemId": "agent-3", "title": "Pinned 3", "sessionStatus": "finished", "updatedAt": "2026-12-14T01:00:00.000Z"},
            {"itemType": "session", "itemId": "agent-4", "title": "Pinned 4", "sessionStatus": "finished", "updatedAt": "2026-12-13T23:00:00.000Z"},
            {"itemType": "session", "itemId": "agent-5", "title": "Pinned 5", "sessionStatus": "finished", "updatedAt": "2026-12-13T22:00:00.000Z"}
        ]"#;
    assert_eq!(d.apply_pins(pins.to_string()), 5);
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    assert!(
        !texts.iter().any(|t| t == "Show more"),
        "a full page hides the footer"
    );
    assert!(
        !texts.iter().any(|t| t == "Show less"),
        "a full page hides the footer"
    );
}

#[test]
fn the_pins_footer_publishes_its_page_state() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(seven_agent_list(), NOW_MS)
        .expect("v0 envelope parses");
    assert_eq!(d.apply_pins(seven_pins().to_string()), 7);
    d.compose(mapped_desktop_base())
        .expect("the mapped frame composes");
    assert_eq!(state(&mut d)["pinsShown"], 5, "page one is five pins");

    let (x, y) = painted_row_point(&d, 5);
    d.tap(x, y);
    assert_eq!(state(&mut d)["pinsShown"], 7, "Show more reveals the rest");
    // The combined rows list now names every pin (the glue opens any of
    // them by id).
    let s = state(&mut d);
    let rows = s["rows"].as_array().unwrap();
    assert_eq!(
        rows[6]["id"], "agent-7",
        "the last pin joins the combined rows"
    );
    assert_eq!(rows[6]["kind"], "pin");

    // The glue re-presents after every executed tap; the footer's tap
    // zones are the last compose's paint, so re-present before the next.
    composed(&mut d, &mapped_desktop_base());
    let (x, y) = painted_row_point(&d, 7);
    d.tap(x, y);
    assert_eq!(state(&mut d)["pinsShown"], 5, "Show less collapses back");
}

// ── Round 11 (LUV-119 continuation): the footer is React's one row ──────────
// Standing rule (Alec): for visual calls the default is whatever the React
// app does — escalate only when React has no answer. React's
// SidebarListPagination paints ONE flex row: "Show more" stretches from the
// left, "Show less" sits right after it (auto width), and a lone button
// takes the whole row. The shell painted the two labels as two STACKED
// bands — its own invention where React has an answer. This round paints
// the one row and splits the band's tap zones the way the buttons lay out:
// the left ink zone is Show more, everything right of it is Show less; a
// lone label owns the whole band.

/// Twelve pins (ids agent-1..agent-12, served newest-first), enough to
/// hold a mid-page state where BOTH footer labels apply (shown 10 of 12).
fn twelve_pins() -> String {
    let mut rows = String::new();
    for index in 1..=12 {
        if index > 1 {
            rows.push_str(",\n            ");
        }
        rows.push_str(&format!(
            r#"{{"itemType": "session", "itemId": "agent-{index}", "title": "Pinned {index}", "sessionStatus": "finished", "updatedAt": "2026-12-{day}:00:00.000Z"}}"#,
            day = 15 - index,
        ));
    }
    format!(r#"[{rows}]"#)
}

#[test]
fn the_footer_paints_react_s_one_row_and_splits_its_tap() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(seven_agent_list(), NOW_MS)
        .expect("v0 envelope parses");
    assert_eq!(d.apply_pins(twelve_pins().to_string()), 12);
    d.compose(mapped_desktop_base())
        .expect("the mapped frame composes");

    // Page one: "Show more" alone on its one footer band (nothing to
    // show less yet) — at the band right below the five pin rows.
    let nodes = composed(&mut d, &mapped_desktop_base());
    let more: Vec<&Value> = styled_text_nodes(&nodes, "Show more");
    let less: Vec<&Value> = styled_text_nodes(&nodes, "Show less");
    assert_eq!(more.len(), 1, "Show more paints once");
    assert!(less.is_empty(), "Show less stays off page one");
    assert_eq!(more[0]["y"].as_f64(), Some(372.0 + 5.0 * 29.0));

    // Show more reveals the second page: ten pins shown, and now BOTH
    // labels paint on the SAME band (React's one row), Show less to the
    // right of Show more's ink.
    let (x, y) = painted_row_point(&d, 5);
    assert_eq!(d.tap(x, y).last_action(), "pins-show-more");
    let nodes = composed(&mut d, &mapped_desktop_base());
    let more: Vec<&Value> = styled_text_nodes(&nodes, "Show more");
    let less: Vec<&Value> = styled_text_nodes(&nodes, "Show less");
    assert_eq!(more.len(), 1, "Show more still paints");
    assert_eq!(less.len(), 1, "Show less joins the row");
    assert_eq!(
        more[0]["y"].as_f64(),
        less[0]["y"].as_f64(),
        "the footer is one row: both labels share its band"
    );
    assert_eq!(more[0]["y"].as_f64(), Some(372.0 + 10.0 * 29.0));
    assert!(
        less[0]["x"].as_f64().unwrap() > more[0]["x"].as_f64().unwrap(),
        "Show less sits right of Show more, React's flex row order"
    );

    // The band's tap zones follow the layout: the right side (past Show
    // more's stretch) is Show less — it collapses back to page one.
    let band_y = 372.0 + 10.0 * 29.0 + 14.0;
    let outcome = d.tap(200.0, band_y);
    assert_eq!(
        outcome.last_action(),
        "pins-show-less",
        "the right zone shows less"
    );
    assert_eq!(state(&mut d)["pinsShown"], 5);

    // And the left side of the lone-label band is Show more again (the
    // re-present after the collapse repaints the footer zones).
    composed(&mut d, &mapped_desktop_base());
    let outcome = d.tap(30.0, 372.0 + 5.0 * 29.0 + 14.0);
    assert_eq!(
        outcome.last_action(),
        "pins-show-more",
        "the lone band's left zone shows more"
    );
    assert_eq!(state(&mut d)["pinsShown"], 10);
}

// ── Round 12 (LUV-119 continuation): the row menu is React's owner menu ─────
// Standing rule (Alec): React features aren't deferred unless truly
// blocked — build them as test-first slices, matching React exactly.
// React's SessionActionMenu (owner view) is, in order: Pin (or Unpin),
// Share, Rename, Add to project (a submenu of the viewer's writable
// projects), Delete. The shell had Rename/Delete/Share/Pin in its own
// order and no Add-to-project at all. The home surface's sessions are
// never in a project (React's own global history is projectId-scoped
// out), so the "No Project" row never applies here; zero writable
// projects renders the disabled "No projects available" row, exactly
// React's copy.

#[test]
fn the_row_menu_carries_react_s_owner_order() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");

    // An unpinned row's menu, in React's owner order.
    let (x, y) = row_point(&d, 1);
    assert_eq!(d.row_menu(x, y).executed(), 1);
    let options: Vec<String> = state(&mut d)["rowMenu"]["options"]
        .as_array()
        .unwrap()
        .iter()
        .filter_map(|o| o["label"].as_str().map(str::to_string))
        .collect();
    assert_eq!(
        options,
        vec![
            "Pin".to_string(),
            "Share".to_string(),
            "Rename".to_string(),
            "Add to project".to_string(),
            "Delete".to_string()
        ],
        "React's owner menu, in React's order"
    );

    // A pinned row leads with Unpin (the same toggle, React's order).
    let pins = r#"[{"itemType": "session", "itemId": "agent-2", "title": "Seismic survey digest", "sessionStatus": "finished", "updatedAt": "2026-12-14T02:10:00.000Z"}]"#;
    assert_eq!(d.apply_pins(pins.to_string()), 1);
    assert_eq!(d.row_menu(x, y).executed(), 1);
    let options: Vec<String> = state(&mut d)["rowMenu"]["options"]
        .as_array()
        .unwrap()
        .iter()
        .filter_map(|o| o["label"].as_str().map(str::to_string))
        .collect();
    assert_eq!(
        options.first(),
        Some(&"Unpin".to_string()),
        "the pinned row's menu leads with Unpin"
    );
}

#[test]
fn add_to_project_opens_the_project_card_with_the_adopted_rows() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");
    assert_eq!(
        d.apply_writable_projects(
            r#"[{"id": "p-1", "name": "Skunkworks"}, {"id": "p-2", "name": "Atlas"}]"#.to_string()
        ),
        2,
        "both writable projects adopt"
    );

    // Open the row menu and choose Add to project: the project card
    // opens on the menu's session, listing the adopted rows in their
    // served order.
    let (x, y) = row_point(&d, 1);
    assert_eq!(d.row_menu(x, y).executed(), 1);
    let option = state(&mut d)["rowMenu"]["options"]
        .as_array()
        .unwrap()
        .iter()
        .find(|o| o["label"] == "Add to project")
        .cloned()
        .expect("Add to project is published with its rect");
    let outcome = d.tap(
        option["x"].as_f64().unwrap() + 10.0,
        option["y"].as_f64().unwrap() + 10.0,
    );
    assert_eq!(outcome.executed(), 1);
    let s = state(&mut d);
    assert_eq!(
        s["rowMenu"],
        Value::Null,
        "the row menu closed into the card"
    );
    let card = &s["projectMenu"];
    assert_eq!(
        card["sessionId"], "agent-2",
        "the card carries the row's session"
    );
    let rows = card["options"].as_array().unwrap();
    assert_eq!(rows.len(), 2);
    assert_eq!(rows[0]["id"], "p-1");
    assert_eq!(rows[0]["name"], "Skunkworks");
    assert_eq!(
        rows[0]["current"], false,
        "home sessions are never in a project"
    );
    assert_eq!(rows[0]["disabled"], false);
    assert_eq!(rows[1]["name"], "Atlas");

    // The card paints the project names in the menu card idiom, above
    // the rows band.
    let nodes = composed(&mut d, &mapped_desktop_base());
    for name in ["Skunkworks", "Atlas"] {
        let painted = styled_text_nodes(&nodes, name);
        assert_eq!(painted.len(), 1, "`{name}` paints once");
        assert!(
            painted[0]["z_index"].as_i64().unwrap_or(0) > 9043,
            "the card paints above the rows band"
        );
    }
    assert!(
        !node_texts(&nodes).iter().any(|t| t == "No Project"),
        "the No Project row never applies on the home surface"
    );

    // Selecting a project row emits the move intent and closes the card.
    let rect = state(&mut d)["projectMenu"]["options"][0].clone();
    let outcome = d.tap(
        rect["x"].as_f64().unwrap() + 10.0,
        rect["y"].as_f64().unwrap() + 10.0,
    );
    assert_eq!(outcome.executed(), 1);
    let s = state(&mut d);
    assert_eq!(s["lastAction"], "move-select:agent-2:p-1");
    assert_eq!(
        s["projectMenu"],
        Value::Null,
        "the card closed on selection"
    );
}

#[test]
fn the_project_card_fails_closed_on_empty_and_garbage() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");

    // Garbage adopts nothing and leaves any prior list intact.
    assert_eq!(d.apply_writable_projects("not json".to_string()), 0);
    assert_eq!(d.apply_writable_projects("{}".to_string()), 0);

    // Zero writable projects: React's exact disabled placeholder row.
    let (x, y) = row_point(&d, 0);
    assert_eq!(d.row_menu(x, y).executed(), 1);
    let option = state(&mut d)["rowMenu"]["options"]
        .as_array()
        .unwrap()
        .iter()
        .find(|o| o["label"] == "Add to project")
        .cloned()
        .expect("Add to project is published");
    d.tap(
        option["x"].as_f64().unwrap() + 10.0,
        option["y"].as_f64().unwrap() + 10.0,
    );
    let s = state(&mut d);
    let rows = s["projectMenu"]["options"].as_array().unwrap();
    assert_eq!(rows.len(), 1, "the placeholder row is the only row");
    assert_eq!(rows[0]["name"], "No projects available");
    assert_eq!(rows[0]["disabled"], true, "React's placeholder is disabled");

    // A tap on the disabled row emits nothing and keeps the card open.
    let rect = rows[0].clone();
    let before = state(&mut d)["lastAction"].clone();
    d.tap(
        rect["x"].as_f64().unwrap() + 10.0,
        rect["y"].as_f64().unwrap() + 10.0,
    );
    let s = state(&mut d);
    assert_eq!(s["lastAction"], before, "a disabled row emits no intent");
    assert!(
        !s["projectMenu"].is_null(),
        "the card stays open on a disabled row"
    );
}

// ── Round 13 (LUV-119 continuation): the delete flow checks the uploads ─────
// React's Delete menu item runs getSessionUploads first: uploads null
// deletes immediately; uploads present open the DeleteSessionDialog —
// "Delete chat?", the count-and-noun description, the Move files /
// Delete files radio choice (move is the default), and Cancel plus a
// footer button that reads Continue until the choice is Delete files,
// where it reads the destructive "Delete chat". Continue on Delete
// files deletes; Continue on Move files opens the Drive move-files
// dialog — that surface is the Drive area's (a reported blocker), so
// the shell emits the intent for it and deletes nothing. Cancel or an
// outside tap deletes nothing.

#[test]
fn the_delete_dialog_opens_with_react_s_copy_and_defaults_to_move() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");

    assert!(
        d.open_delete_dialog(
            r#"{"sessionId": "agent-2", "uploads": {"fileIds": ["f-1", "f-2", "f-3"], "itemNoun": "file"}}"#
                .to_string()
        ),
        "the dialog opens on an uploads payload"
    );
    let s = state(&mut d);
    let dialog = &s["deleteDialog"];
    assert_eq!(dialog["sessionId"], "agent-2");
    assert_eq!(dialog["count"], 3);
    assert_eq!(dialog["noun"], "files");
    assert_eq!(dialog["choice"], "move", "move is the default choice");

    // The card paints React's exact copy, centered in the main column.
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    for copy in [
        "Delete chat?",
        "This chat has 3 uploaded files.",
        "Move files",
        "Choose a folder to keep them in; only the chat is deleted.",
        "Delete files",
        "The files are deleted along with the chat.",
        "Cancel",
        "Continue",
    ] {
        assert!(
            texts.iter().any(|t| t == copy),
            "`{copy}` paints: {texts:?}"
        );
    }
    let card: Vec<&Value> = nodes
        .iter()
        .filter(|n| {
            // The dialog's z band: Z_OVERLAY (9000) + 90 — above every
            // menu card.
            n["type"] == "rounded_rect" && n["z_index"].as_i64().unwrap_or(0) > 9090
        })
        .collect();
    assert!(!card.is_empty(), "the dialog card paints above the menus");
    let card_x = card[0]["x"].as_f64().unwrap();
    assert!(
        card_x >= 256.0,
        "the dialog centers in the main column, not the sidebar: x={card_x}"
    );
}

#[test]
fn the_delete_dialog_routes_its_choices_and_buttons() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");
    d.open_delete_dialog(
        r#"{"sessionId": "agent-2", "uploads": {"fileIds": ["f-1"], "itemNoun": "file"}}"#
            .to_string(),
    );

    // The choice rows are tappable: selecting Delete files flips the
    // choice and the footer button's label.
    let s = state(&mut d);
    let rows = s["deleteDialog"]["choices"].as_array().unwrap();
    let delete_row = rows
        .iter()
        .find(|r| r["label"] == "Delete files")
        .cloned()
        .expect("the Delete files row is published with its rect");
    d.tap(
        delete_row["x"].as_f64().unwrap() + 10.0,
        delete_row["y"].as_f64().unwrap() + 10.0,
    );
    let s = state(&mut d);
    assert_eq!(s["deleteDialog"]["choice"], "delete");
    assert_eq!(
        s["deleteDialog"]["confirmLabel"], "Delete chat",
        "the destructive choice renames the footer button"
    );

    // Continue on the destructive choice emits the delete intent and
    // closes the dialog.
    let confirm = s["deleteDialog"]["confirm"].clone();
    let outcome = d.tap(
        confirm["x"].as_f64().unwrap() + 10.0,
        confirm["y"].as_f64().unwrap() + 10.0,
    );
    assert_eq!(outcome.executed(), 1);
    let s = state(&mut d);
    assert_eq!(s["lastAction"], "delete-confirm:agent-2");
    assert!(s["deleteDialog"].is_null(), "the dialog closed on confirm");

    // Cancel closes without any intent.
    d.open_delete_dialog(
        r#"{"sessionId": "agent-2", "uploads": {"fileIds": ["f-1"], "itemNoun": "file"}}"#
            .to_string(),
    );
    let before = state(&mut d)["lastAction"].clone();
    let cancel = state(&mut d)["deleteDialog"]["cancel"].clone();
    d.tap(
        cancel["x"].as_f64().unwrap() + 10.0,
        cancel["y"].as_f64().unwrap() + 10.0,
    );
    let s = state(&mut d);
    assert_eq!(s["lastAction"], before, "Cancel emits no intent");
    assert!(s["deleteDialog"].is_null(), "Cancel closed the dialog");

    // Continue on the default move choice emits the Drive hand-off
    // intent (the move-files surface is the Drive area's) and deletes
    // nothing.
    d.open_delete_dialog(
        r#"{"sessionId": "agent-3", "uploads": {"fileIds": ["f-1", "f-2"], "itemNoun": "folder"}}"#
            .to_string(),
    );
    let confirm = state(&mut d)["deleteDialog"]["confirm"].clone();
    let outcome = d.tap(
        confirm["x"].as_f64().unwrap() + 10.0,
        confirm["y"].as_f64().unwrap() + 10.0,
    );
    assert_eq!(outcome.executed(), 1);
    let s = state(&mut d);
    assert_eq!(s["lastAction"], "delete-continue:agent-3:move");
    assert!(
        s["deleteDialog"].is_null(),
        "the dialog closed on the hand-off"
    );
}

#[test]
fn the_delete_dialog_parses_the_noun_and_fails_closed() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");

    // One folder: the singular noun, React's grammar.
    assert!(d.open_delete_dialog(
        r#"{"sessionId": "agent-1", "uploads": {"fileIds": ["f-1"], "itemNoun": "folder"}}"#
            .to_string()
    ));
    assert_eq!(state(&mut d)["deleteDialog"]["noun"], "folder");
    let nodes = composed(&mut d, &mapped_desktop_base());
    assert!(
        node_texts(&nodes)
            .iter()
            .any(|t| t == "This chat has 1 uploaded folder."),
        "the singular folder copy paints"
    );
    d.tap(10.0, 10.0); // outside tap closes (React's outside dismissal)
    assert!(state(&mut d)["deleteDialog"].is_null());

    // Garbage and missing-uploads payloads fail closed.
    assert!(!d.open_delete_dialog("not json".to_string()));
    assert!(
        !d.open_delete_dialog(r#"{"sessionId": "agent-1"}"#.to_string()),
        "no uploads payload opens nothing"
    );
    assert!(state(&mut d)["deleteDialog"].is_null());
}

// ── Round 15 (LUV-119 continuation): the share dialog's owner, notice, ──────
// and files view — the rest of React's SessionShareView. The owner block
// paints React's avatar fallback (a single-letter circle keyed by the
// email's hash — the image lane is PR #447's; the interim uses React's
// own initials fallback), the private-files warning appears exactly when
// React's SessionFileAccessNotice does (a non-PRIVATE preset with private
// uploads loaded), with React's grammar and copy, and the files
// sub-view lists the uploads with React's Share / Shared / external
// sections and the Share-all button at >1 private file.

const AVATAR_TEST_STATE: &str = r#"{"sessionId": "agent-2", "sharing": {"preset": "ORG", "level": "READ"}, "canCollaborate": true, "owner": {"name": "E2E Agent", "email": "agent@drive-e2e.local", "image": null}}"#;

#[test]
fn the_share_dialog_paints_the_owner_block_with_react_s_layout() {
    let mut d = desktop();
    register_test_font(&mut d);
    assert!(d.open_share_dialog(AVATAR_TEST_STATE.to_string()));

    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    for copy in [
        "Session owner",
        "E2E Agent",
        "agent@drive-e2e.local",
        "Owner",
    ] {
        assert!(
            texts.iter().any(|t| t == copy),
            "`{copy}` paints: {texts:?}"
        );
    }

    // The avatar fallback: React's initialFor — the first alphanumeric
    // character of the name, uppercased, on a solid circle keyed by the
    // email's hash.
    let initials: Vec<&Value> = styled_text_nodes(&nodes, "E");
    assert!(
        !initials.is_empty(),
        "the avatar's single-letter fallback paints"
    );
    let circles: Vec<&Value> = nodes
        .iter()
        .filter(|n| n["type"] == "circle" && n["radius"].as_f64() == Some(18.0))
        .collect();
    assert_eq!(circles.len(), 1, "the avatar's circle paints once");

    // No owner: no block at all.
    let mut d2 = desktop();
    register_test_font(&mut d2);
    assert!(d2.open_share_dialog(
        r#"{"sessionId": "agent-2", "sharing": {"preset": "PRIVATE"}, "canCollaborate": true, "owner": null}"#
            .to_string()
    ));
    let nodes = composed(&mut d2, &mapped_desktop_base());
    assert!(
        !node_texts(&nodes).iter().any(|t| t == "Session owner"),
        "no owner block paints without an owner"
    );
}

#[test]
fn the_share_dialog_warns_when_private_uploads_would_be_unreachable() {
    let mut d = desktop();
    register_test_font(&mut d);
    assert!(d.open_share_dialog(AVATAR_TEST_STATE.to_string()));
    assert_eq!(
        d.apply_share_visibility(
            r#"{"privateUploadFiles": [{"id": "f-1", "name": "Notes.pdf"}, {"id": "f-2", "name": "Deck.pptx"}], "sharedUploadFiles": [], "externalIntegrationFiles": []}"#
                .to_string()
        ),
        2,
        "both private uploads adopt"
    );

    // ORG (non-PRIVATE) with private uploads: React's warning banner,
    // dedicated-instance copy.
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    for copy in [
        "2 referenced files may not be accessible",
        "Others won't be able to open these files, but they still see what this session already shows from them.",
        "Review files",
    ] {
        assert!(texts.iter().any(|t| t == copy), "`{copy}` paints: {texts:?}");
    }

    // Review files opens the files sub-view.
    let review = state(&mut d)["shareDialog"]["reviewFiles"].clone();
    let outcome = d.tap(
        review["x"].as_f64().unwrap() + 10.0,
        review["y"].as_f64().unwrap() + 10.0,
    );
    assert_eq!(outcome.executed(), 1);
    assert_eq!(state(&mut d)["shareDialog"]["view"], "files");

    // PRIVATE presets never warn (React returns null there).
    let mut d2 = desktop();
    register_test_font(&mut d2);
    assert!(d2.open_share_dialog(
        r#"{"sessionId": "agent-2", "sharing": {"preset": "PRIVATE"}, "canCollaborate": true, "owner": null}"#
            .to_string()
    ));
    assert_eq!(
        d2.apply_share_visibility(
            r#"{"privateUploadFiles": [{"id": "f-1", "name": "Notes.pdf"}], "sharedUploadFiles": [], "externalIntegrationFiles": []}"#
                .to_string()
        ),
        1
    );
    let nodes = composed(&mut d2, &mapped_desktop_base());
    assert!(
        !node_texts(&nodes)
            .iter()
            .any(|t| t == "1 referenced file may not be accessible"),
        "a PRIVATE session never warns"
    );
}

#[test]
fn the_files_view_lists_uploads_with_react_s_actions() {
    let mut d = desktop();
    register_test_font(&mut d);
    assert!(d.open_share_dialog(AVATAR_TEST_STATE.to_string()));
    assert_eq!(
        d.apply_share_visibility(
            r#"{"privateUploadFiles": [{"id": "f-1", "name": "Notes.pdf"}], "sharedUploadFiles": [{"id": "f-2", "name": "Deck.pptx"}], "externalIntegrationFiles": [{"id": "f-3", "name": "Drive doc"}]}"#
                .to_string()
        ),
        3,
        "the count spans all three visibility lists"
    );
    // Straight to the files view for this test (the notice's routing is
    // pinned in the warning test).
    assert!(d.set_share_view("files"));

    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    for copy in [
        "Share files",
        "Manage file visibility so others can see them in this session.",
        "Your uploaded files",
        "Notes.pdf",
        "Share",
        "Deck.pptx",
        "Shared",
        "External integration files",
        "Drive doc",
    ] {
        assert!(
            texts.iter().any(|t| t == copy),
            "`{copy}` paints: {texts:?}"
        );
    }

    // Tapping a private file's Share emits the share-file intent (the
    // glue runs shareChatUploads and refetches); the view stays.
    let s = state(&mut d);
    let rows = s["shareDialog"]["files"]["rows"].as_array().unwrap();
    let private_row = rows
        .iter()
        .find(|r| r["name"] == "Notes.pdf")
        .cloned()
        .expect("the private row publishes with its action rect");
    let action = &private_row["action"];
    let outcome = d.tap(
        action["x"].as_f64().unwrap() + 8.0,
        action["y"].as_f64().unwrap() + 8.0,
    );
    assert_eq!(outcome.executed(), 1);
    assert_eq!(state(&mut d)["lastAction"], "share-file:agent-2:f-1");
    assert_eq!(state(&mut d)["shareDialog"]["view"], "files");

    // One private file: no Share-all button (React's >1 gate).
    assert!(
        !node_texts(&composed(&mut d, &mapped_desktop_base()))
            .iter()
            .any(|t| t == "Share all with organization"),
        "a single private file hides Share all"
    );

    // Back returns to the main view.
    let back = state(&mut d)["shareDialog"]["files"]["back"].clone();
    let outcome = d.tap(
        back["x"].as_f64().unwrap() + 8.0,
        back["y"].as_f64().unwrap() + 8.0,
    );
    assert_eq!(outcome.executed(), 1);
    assert_eq!(state(&mut d)["shareDialog"]["view"], "main");
}

#[test]
fn share_all_appears_when_more_than_one_private_file() {
    let mut d = desktop();
    register_test_font(&mut d);
    assert!(d.open_share_dialog(AVATAR_TEST_STATE.to_string()));
    assert_eq!(
        d.apply_share_visibility(
            r#"{"privateUploadFiles": [{"id": "f-1", "name": "Notes.pdf"}, {"id": "f-2", "name": "Deck.pptx"}], "sharedUploadFiles": [], "externalIntegrationFiles": []}"#
                .to_string()
        ),
        2
    );
    assert!(d.set_share_view("files"));

    let nodes = composed(&mut d, &mapped_desktop_base());
    assert!(
        node_texts(&nodes)
            .iter()
            .any(|t| t == "Share all with organization"),
        "two private files surface React's share-all button"
    );

    let share_all = state(&mut d)["shareDialog"]["files"]["shareAll"].clone();
    let outcome = d.tap(
        share_all["x"].as_f64().unwrap() + 8.0,
        share_all["y"].as_f64().unwrap() + 8.0,
    );
    assert_eq!(outcome.executed(), 1);
    assert_eq!(
        state(&mut d)["lastAction"],
        "share-file:agent-2:all",
        "the share-all intent names the whole private set"
    );
}

#[test]
fn visibility_adoption_fails_closed() {
    let mut d = desktop();
    register_test_font(&mut d);
    assert!(d.open_share_dialog(AVATAR_TEST_STATE.to_string()));
    assert_eq!(d.apply_share_visibility("not json".to_string()), 0);
    assert_eq!(d.apply_share_visibility("{}".to_string()), 0);
    // A prior list survives garbage.
    assert_eq!(
        d.apply_share_visibility(
            r#"{"privateUploadFiles": [{"id": "f-1", "name": "Notes.pdf"}], "sharedUploadFiles": [], "externalIntegrationFiles": []}"#
                .to_string()
        ),
        1
    );
    assert_eq!(d.apply_share_visibility("still not json".to_string()), 0);
    let s = state(&mut d);
    assert_eq!(
        s["shareDialog"]["visibility"]["privateUploadFiles"]
            .as_array()
            .unwrap()
            .len(),
        1,
        "the adopted list survives a garbage re-adopt"
    );
}

// ── Round 16 (LUV-119 continuation): the pinned row's live title ────────────
// React's pinned rows read the chat history's live title, so a rename
// (or any title event) shows on the pinned row the moment it lands.
// The shell painted the pin payload's title until the next listPins
// load — a renamed pinned chat read stale in the sidebar.

#[test]
fn a_title_event_updates_the_pinned_rows_title_live() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");
    let pins = r#"[{"itemType": "session", "itemId": "agent-2", "title": "Seismic survey digest", "sessionStatus": "finished", "updatedAt": "2026-12-14T02:10:00.000Z"}]"#;
    assert_eq!(d.apply_pins(pins.to_string()), 1);

    // The watch stream's title event (the same event a rename rides).
    d.bind_session("agent-2".to_string());
    let frame = r#"{"sessionId": "agent-2", "title": "Seismic survey digest (renamed)"}"#;
    assert_eq!(
        d.apply_watch_frame("session.title".to_string(), frame.to_string()),
        1
    );

    // The pinned row paints the live title, and the state carries it.
    assert_eq!(
        state(&mut d)["pins"][0]["title"],
        "Seismic survey digest (renamed)"
    );
    let nodes = composed(&mut d, &mapped_desktop_base());
    let painted = styled_text_nodes(&nodes, "Seismic survey digest (renamed)");
    assert_eq!(
        painted.len(),
        2,
        "the past row AND its pinned row paint the live title"
    );
    let ys: Vec<f64> = painted.iter().filter_map(|n| n["y"].as_f64()).collect();
    assert!(
        ys.contains(&372.0),
        "the first pinned band carries the live title: {ys:?}"
    );

    // The same through the conversation envelope (a session open's
    // authoritative title).
    let conversation =
        r#"{"data": {"id": "agent-2", "title": "Renamed from the conversation", "messages": []}}"#;
    assert_eq!(
        d.apply_conversation(conversation.to_string()).unwrap_or(0),
        0
    );
    assert_eq!(
        state(&mut d)["pins"][0]["title"],
        "Renamed from the conversation",
        "the conversation's title reaches the pin row"
    );
}

// ── Round 18 (LUV-119 continuation): the search rows' React presentation ────
// React's SearchChatsDialog groups results into recency buckets
// (Today / Yesterday / Previous 7 Days / Previous 30 Days / Older, at
// the viewer's LOCAL day boundary — groupSessionsByDate), bolds every
// case-insensitive occurrence of the applied query in each title
// (HighlightedText), and stamps each row with RelativeTime
// (formatRelativeTimeShort: "just now", "Nm ago", "Nh ago", "Nd ago",
// then the absolute UTC date). The shell painted a flat list of plain
// titles.

/// Five results, one per recency bucket, relative to the fixed clock.
fn bucketed_search_results(now_ms: f64) -> String {
    let at = |delta_ms: f64| {
        // ISO from epoch-ms via days math; the fixtures span hours to
        // weeks, so civil-date math stays exact here.
        let secs = ((now_ms - delta_ms) / 1000.0) as i64;
        let days = secs.div_euclid(86_400);
        let rem = secs.rem_euclid(86_400);
        // days_from_civil's inverse (Howard Hinnant's civil_from_days).
        let z = days + 719_468;
        let era = z.div_euclid(146_097);
        let doe = z.rem_euclid(146_097);
        let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146_096) / 365;
        let y = yoe + era * 400;
        let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
        let mp = (5 * doy + 2) / 153;
        let d = doy - (153 * mp + 2) / 5 + 1;
        let m = if mp < 10 { mp + 3 } else { mp - 9 };
        let y = if m <= 2 { y + 1 } else { y };
        format!(
            "{y:04}-{m:02}-{d:02}T{:02}:{:02}:{:02}.000Z",
            rem / 3600,
            (rem % 3600) / 60,
            rem % 60
        )
    };
    format!(
        r#"[
            {{"id": "s-1", "title": "Quarterly planning", "updatedAt": "{}"}},
            {{"id": "s-2", "title": "Deck review", "updatedAt": "{}"}},
            {{"id": "s-3", "title": "Sprint retro", "updatedAt": "{}"}},
            {{"id": "s-4", "title": "Budget draft", "updatedAt": "{}"}},
            {{"id": "s-5", "title": "Old kickoff", "updatedAt": "{}"}}
        ]"#,
        at(3_600_000.0),         // 1h ago → Today
        at(17.0 * 3_600_000.0),  // 17h ago → Yesterday (the 13th, 10:20)
        at(3.0 * 86_400_000.0),  // 3d ago → Previous 7 Days
        at(20.0 * 86_400_000.0), // 20d ago → Previous 30 Days
        at(40.0 * 86_400_000.0), // 40d ago → Older
    )
}

#[test]
fn search_results_group_by_react_s_recency_buckets() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap(&mut d, "sidebar-search");

    // Without a day boundary the list stays flat (the glue sets the
    // boundary attach-time; nothing groups before it lands).
    assert_eq!(
        d.apply_search_results(bucketed_search_results(1_797_218_400_000.0)),
        5
    );
    let nodes = composed(&mut d, &mapped_desktop_base());
    assert!(
        !node_texts(&nodes).iter().any(|t| t == "Today"),
        "no buckets paint before the boundary lands"
    );

    // The glue feeds React's LOCAL midnight; buckets follow it.
    let now_ms = 1_797_218_400_000.0; // 2026-12-14T03:20:00Z in the fixture
    let midnight_ms = now_ms - 12_000_000.0; // local midnight (03:20 - 3h20m)
    assert!(d.set_search_day_boundary(now_ms, midnight_ms));
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    for label in [
        "Today",
        "Yesterday",
        "Previous 7 Days",
        "Previous 30 Days",
        "Older",
    ] {
        assert!(
            texts.iter().any(|t| t == label),
            "`{label}` paints: {texts:?}"
        );
    }

    // The labels are group headings ABOVE their rows (the paint owns the
    // geometry; the taps follow it): the Yesterday row's rect sits below
    // the Yesterday heading, and the tap still selects the right chat.
    let s = state(&mut d);
    let rows = s["searchDialog"]["results"].as_array().unwrap();
    let yesterday_row = rows
        .iter()
        .find(|r| r["id"] == "s-2")
        .cloned()
        .expect("the Yesterday row publishes");
    assert_eq!(yesterday_row["bucket"], "Yesterday");
    let outcome = d.tap(
        yesterday_row["x"].as_f64().unwrap() + 40.0,
        yesterday_row["y"].as_f64().unwrap() + 10.0,
    );
    assert_eq!(outcome.executed(), 1);
    assert_eq!(state(&mut d)["lastAction"], "search-select:s-2");
}

#[test]
fn search_rows_highlight_the_matched_term_in_weight() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap(&mut d, "sidebar-search");
    d.set_search_day_boundary(1_797_218_400_000.0, 1_797_218_400_000.0 - 12_000_000.0);

    // The applied query bolds every case-insensitive occurrence.
    d.insert_text("PLAN".to_string());
    let results = r#"[{"id": "s-1", "title": "Quarterly planning", "updatedAt": "2026-12-14T03:00:00.000Z"}]"#;
    assert_eq!(d.apply_search_results(results.to_string()), 1);

    let nodes = composed(&mut d, &mapped_desktop_base());
    let segments: Vec<(String, i64)> = nodes
        .iter()
        .filter_map(|n| {
            let text = n["text"].as_str()?;
            if !["Quarterly ", "plan", "ning"].contains(&text) {
                return None;
            }
            Some((text.to_string(), n["font_weight"].as_i64().unwrap_or(0)))
        })
        .collect();
    assert!(
        segments.contains(&("plan".to_string(), 600)),
        "the matched term paints semibold: {segments:?}"
    );
    assert!(
        segments.contains(&("Quarterly ".to_string(), 400)),
        "the surrounding text stays regular: {segments:?}"
    );
    assert!(
        segments.contains(&("ning".to_string(), 400)),
        "the tail after the match stays regular: {segments:?}"
    );

    // No query: the title paints as one regular segment.
    let mut d2 = desktop();
    register_test_font(&mut d2);
    tap(&mut d2, "sidebar-search");
    d2.apply_search_results(results.to_string());
    let nodes = composed(&mut d2, &mapped_desktop_base());
    let whole: Vec<&Value> = styled_text_nodes(&nodes, "Quarterly planning");
    assert_eq!(whole.len(), 1, "an empty applied query paints one segment");
}

#[test]
fn search_rows_carry_relative_time_stamps() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap(&mut d, "sidebar-search");
    let now_ms = 1_797_218_400_000.0;
    d.set_search_day_boundary(now_ms, now_ms - 12_000_000.0);
    // 30 seconds → "just now"; 5 minutes → "5m ago"; 3 hours → "3h ago";
    // 2 days → "2d ago"; 40 days → the absolute UTC date.
    let results = r#"[
            {"id": "s-1", "title": "Just now chat", "updatedAt": "2026-12-14T03:19:30.000Z"},
            {"id": "s-2", "title": "Minutes chat", "updatedAt": "2026-12-14T03:15:00.000Z"},
            {"id": "s-3", "title": "Hours chat", "updatedAt": "2026-12-14T00:20:00.000Z"},
            {"id": "s-4", "title": "Days chat", "updatedAt": "2026-12-12T03:20:00.000Z"},
            {"id": "s-5", "title": "Old chat", "updatedAt": "2026-11-04T03:20:00.000Z"}
        ]"#;
    assert_eq!(d.apply_search_results(results.to_string()), 5);

    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    for stamp in ["just now", "5m ago", "3h ago", "2d ago", "Nov 4, 2026"] {
        assert!(
            texts.iter().any(|t| t == stamp),
            "`{stamp}` paints: {texts:?}"
        );
    }
}

// ── Round 19 (LUV-119 continuation): the sticky composer model ──────────────
// React's sticky composer preferences persist the picker's selection
// (model-preference-storage: drive-next:assistant:model-preference:{userId},
// plus the concrete key for non-auto) and restore it onto new sessions,
// validated by isPickable: "auto" is always pickable; a concrete model
// must be a served picker VALUE. The shell's selection lived in memory
// only — a reload lost it. The glue owns the storage (React's keys, the
// userId harvested from the chat-history rows); Rust owns the
// validation and the restore (set_selected_model).

#[test]
fn the_stored_model_preference_restores_when_pickable() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");
    assert!(d.set_model_options(
        r#"{"models": [{"value": "sonnet-4-5", "label": "Sonnet 4.5"}, {"value": "opus-4-5", "label": "Opus 4.5"}], "defaultModel": "sonnet-4-5"}"#
            .to_string()
    ));

    // The glue restores the stored VALUE: the selection and the chip
    // label both come back.
    assert!(d.set_selected_model("sonnet-4-5".to_string()));
    assert_eq!(state(&mut d)["selectedModel"], "sonnet-4-5");
    let nodes = composed(&mut d, &mapped_desktop_base());
    assert!(
        styled_text_nodes(&nodes, "Sonnet 4.5")
            .iter()
            .any(|n| n["z_index"].as_i64().unwrap_or(0) == 9006),
        "the restored model paints on the compiled chip"
    );
}

#[test]
fn auto_restores_even_without_served_options() {
    let mut d = desktop();
    register_test_font(&mut d);
    // Auto is always pickable (React's isPickable); restoring it onto an
    // already-auto selection is a successful no-op (the return reports
    // whether the selection CHANGED, so the glue skips the re-present).
    assert_eq!(state(&mut d)["selectedModel"], "auto");
    assert!(!d.set_selected_model("auto".to_string()));
    assert_eq!(state(&mut d)["selectedModel"], "auto");
}

#[test]
fn unpickable_values_reject_and_keep_the_prior_selection() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");
    assert!(d.set_model_options(
        r#"{"models": [{"value": "sonnet-4-5", "label": "Sonnet 4.5"}], "defaultModel": "sonnet-4-5"}"#
            .to_string()
    ));
    assert!(d.set_selected_model("sonnet-4-5".to_string()));

    // A model the instance no longer serves: rejected, the prior
    // selection stands (React's isPickable gate).
    assert!(!d.set_selected_model("ghost-model".to_string()));
    assert_eq!(state(&mut d)["selectedModel"], "sonnet-4-5");

    // Without served options nothing concrete is pickable (the compiled
    // demo rows are paint-only, not the served list).
    let mut d2 = desktop();
    register_test_font(&mut d2);
    assert!(!d2.set_selected_model("sonnet-4-5".to_string()));
    assert_eq!(state(&mut d2)["selectedModel"], "auto");
}
