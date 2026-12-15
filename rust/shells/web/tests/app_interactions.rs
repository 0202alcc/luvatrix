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
fn sidebar_search_opens_types_and_closes() {
    let mut d = desktop();
    register_test_font(&mut d);
    assert_eq!(tap(&mut d, "sidebar-search"), "search-open");
    assert!(state(&mut d)["searchOpen"].as_bool().unwrap());

    d.insert_text("invoice".to_string());
    assert_eq!(state(&mut d)["search"], "invoice");

    assert_eq!(tap(&mut d, "sidebar-search"), "search-close");
    let s = state(&mut d);
    assert_eq!(s["search"], Value::Null);
    assert!(!s["searchOpen"].as_bool().unwrap());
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
    assert_eq!(tap(&mut d, "drive"), "select:drive");
    assert_eq!(tap(&mut d, "workflows"), "select:workflows");
    assert_eq!(tap(&mut d, "profile"), "select:profile");
    let s = state(&mut d);
    assert_eq!(s["selection"]["drive"], true);
    assert_eq!(s["selection"]["workflows"], true);
    assert_eq!(s["selection"]["profile"], true);

    let (rx, ry, rw, _) = rect(&d, "past-rows");
    let outcome = d.tap(rx + rw / 2.0, ry + 3.0 * 29.0 + 10.0);
    assert_eq!(outcome.last_action(), "select-row:3");
    assert_eq!(state(&mut d)["selection"]["past-row"], 3);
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
fn an_outside_tap_dismisses_the_open_search_and_repaints() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap(&mut d, "sidebar-search");
    assert_eq!(state(&mut d)["searchOpen"], true);

    // A tap on empty main content (no control, no option) dismisses.
    let outcome = d.tap(1087.0, 300.0);
    let s = state(&mut d);
    assert_eq!(
        s["searchOpen"], false,
        "an outside tap closes the open search field"
    );
    assert_eq!(s["search"], serde_json::Value::Null);
    assert!(
        outcome.executed() > 0,
        "the dismissal re-presents (executed > 0), else the canvas keeps showing the open toggle"
    );

    // Re-open, then tap another control: the search still dismisses.
    tap(&mut d, "sidebar-search");
    assert_eq!(state(&mut d)["searchOpen"], true);
    let outcome = d.tap(330.0, 26.0); // the Home pill
    let s = state(&mut d);
    assert_eq!(
        s["searchOpen"], false,
        "tapping another control closes the open search field"
    );
    assert_eq!(s["lastAction"], "menu-open:home-pill");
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
    assert_eq!(
        options,
        vec!["Rename", "Delete"],
        "the minimal menu: Rename + Delete"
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

// ── Global-search parity: the /search results page (the drive-search
// submit intent's consumer) ─────────────────────────────────────────────────
//
// React is the spec (nomic-ai/drive-next, dev-alec): the /search page is a
// main-column surface — the DriveHeaderBar ("Drive" title, the All Files
// select, the FileSearchBar), the sticky "Search Results" h1, the filter row
// (Type + Status dropdowns, only when a query or a filter is active), and the
// flat results table (checkbox / Name / Source / Last Updated / Size / Status
// / actions; no sorting), with skeletons while the page loads, React's three
// empty states, and 20-per-page infinite scroll with dedupe-by-id appends.
// The producer side is the Drive slice's: a bare Enter on the drive search bar
// publishes `drive-search-submit:<query>`; this page consumes it.

const SEARCH_NOW_MS: f64 = 1_798_089_600_000.0; // 2026-12-15T00:00:00Z

/// The same page with more behind it: the open-ended case the sentinel's
/// chain reacts to.
const OPEN_ENDED_PAGE: &str = r#"{"files": [
    {"id": "file-docx", "name": "Structural notes.docx", "kind": "file",
     "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
     "size": 12800,
     "contentUpdatedAt": "2026-12-13T15:40:00.000Z",
     "capabilities": {"write": true, "admin": true, "download": {"kind": "allowed"}},
     "indexing": {"memberships": ["CHUNK_V2"], "operations": [
        {"operation": "ProcessChunksV2", "status": "READY", "message": null,
         "updatedAt": "2026-12-13T15:41:00.000Z"}]},
     "integration": {"id": "int-upload", "service": "upload"},
     "source": {"url": null, "ownerId": null, "uploader": null},
     "storage": "stored",
     "breadcrumbs": [{"id": "root-uploads", "name": "My Uploads", "origin": "drive"}]},
    {"id": "file-sp-folder", "name": "Site drawings", "kind": "directory",
     "mimeType": "application/vnd.sharepoint.folder",
     "contentUpdatedAt": "2026-12-01T09:00:00.000Z",
     "capabilities": {"write": false, "admin": false},
     "integration": {"id": "int-sp", "service": "sharepoint"},
     "source": {"url": "https://sharepoint.example/site", "ownerId": null, "uploader": null},
     "storage": "stored",
     "breadcrumbs": [{"id": "site", "name": "Project site", "origin": "drive"},
                      {"id": "lib", "name": "Drawings", "origin": "drive"}]},
    {"id": "file-session", "name": "Deck sketch.png", "kind": "file",
     "mimeType": "image/png", "size": 4096,
     "contentUpdatedAt": "2026-12-14T01:00:00.000Z",
     "capabilities": {"write": true, "admin": true, "download": {"kind": "allowed"}},
     "integration": {"id": "int-upload", "service": "upload"},
     "source": {"url": null, "ownerId": null, "uploader": null},
     "storage": "stored",
     "sessionId": "session-9", "sessionProjectId": null,
     "breadcrumbs": [{"id": "sess-root", "name": "Site visit chat", "origin": "session"}]}
], "hasMore": true, "nextOffset": 3}"#;

/// A realistic /api/files/search page: an indexed upload document, a
/// SharePoint folder with a trail, and a chat-origin image (session hit).
fn search_page_envelope() -> String {
    OPEN_ENDED_PAGE.replace(r#""hasMore": true"#, r#""hasMore": false"#)
}

/// A full capacity page: 20 distinct hits with more behind them.
fn search_page_of_twenty() -> String {
    let mut files = String::new();
    for index in 0..20 {
        if index > 0 {
            files.push(',');
        }
        files.push_str(&format!(
            r#"{{"id": "row-{index:02}", "name": "Hit {index:02}.pdf", "kind": "file",
             "mimeType": "application/pdf", "size": 2048,
             "contentUpdatedAt": "2026-12-14T00:{index:02}:00.000Z",
             "capabilities": {{"write": true, "admin": true, "download": {{"kind": "allowed"}}}},
             "integration": {{"id": "int-upload", "service": "upload"}},
             "source": {{"url": null, "ownerId": null, "uploader": null}},
             "storage": "stored"}}"#
        ));
    }
    format!(r#"{{"files": [{files}], "hasMore": true, "nextOffset": 20}}"#)
}

fn open_search(ix: &mut AppInteractions, query: &str) {
    assert!(
        ix.open_search_screen(query.to_string()),
        "the search screen opens"
    );
}

fn search(ix: &mut AppInteractions) -> Value {
    state(ix)["searchPage"].clone()
}

fn search_rows(ix: &mut AppInteractions) -> Vec<Value> {
    search(ix)["rows"].as_array().cloned().unwrap_or_default()
}

fn search_row_point(_ix: &AppInteractions, index: usize) -> (f64, f64) {
    // The results table's rows: 44px pitch from y 236 in the main column.
    (400.0, 236.0 + index as f64 * 44.0 + 22.0)
}

fn search_row_checkbox_point(_ix: &AppInteractions, index: usize) -> (f64, f64) {
    // The checkbox column (React's w-10, the shell's 296..336).
    (316.0, 236.0 + index as f64 * 44.0 + 22.0)
}

fn tap_search_bar(ix: &mut AppInteractions) -> String {
    // The header bar's search field (React's FileSearchBar on the page).
    ix.tap(1600.0, 76.0).last_action()
}

fn type_into_bar(ix: &mut AppInteractions, text: &str) {
    // The hidden input's full value arrives wholesale (the glue's set_text);
    // React's bar binds it to the live query state.
    ix.set_text(text.to_string());
}

#[test]
fn the_submit_intent_opens_the_search_page_with_the_query() {
    // React's /search?q=… contract: the drive bar's bare Enter lands on the
    // results page with the query seeded; the page mounts fresh (no rows, no
    // selection, offset 0) and immediately loads its first page.
    let mut d = desktop();
    register_test_font(&mut d);
    open_search(&mut d, "spec review deck");

    let s = search(&mut d);
    assert_eq!(state(&mut d)["screen"], "search");
    assert_eq!(s["query"], "spec review deck");
    assert!(
        s["barOpen"].as_bool() != Some(true),
        "the bar is not auto-focused"
    );
    assert!(s["rows"].as_array().unwrap().is_empty());
    assert_eq!(s["loading"], Value::Bool(true));
    let request = &s["request"];
    assert_eq!(request["query"], "spec review deck");
    assert_eq!(request["offset"], 0);
    assert_eq!(request["append"], Value::Bool(false));
    assert_eq!(request["seq"], 1);
    assert_eq!(request["fileTypes"], "");
    assert_eq!(request["statuses"], "");
}

#[test]
fn the_intent_seeds_the_trimmed_query_react_sets() {
    // React's FileSearchBar: "Submit always sets trimmed q."
    let mut d = desktop();
    register_test_font(&mut d);
    open_search(&mut d, "  deck plan  ");
    assert_eq!(search(&mut d)["query"], "deck plan");
}

#[test]
fn the_search_page_paints_reacts_chrome_over_the_chat_surface() {
    // React's SearchPageInner: the DriveHeaderBar ("Drive" title, the All
    // Files select, the search bar) above the scroll area; the sticky
    // "Search Results" h1 and the filter row below; the welcome headline and
    // the composer card yield; the app's sidebar persists.
    let mut d = desktop();
    register_test_font(&mut d);
    open_search(&mut d, "spec review deck");
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);

    assert!(
        texts.iter().any(|t| t == "Drive"),
        "the header bar's root title paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "All"),
        "the integration select's All trigger paints (React's SelectTrigger): {texts:?}"
    );
    assert_eq!(
        texts.iter().filter(|t| **t == "Search Results").count(),
        1,
        "the sticky h1 paints once: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Type") && texts.iter().any(|t| t == "Status"),
        "the filter row's triggers paint while a query is active: {texts:?}"
    );
    assert!(
        !texts.iter().any(|t| t.starts_with("Welcome fellow")),
        "the welcome headline yields to the page (React's page has neither)"
    );
    assert!(
        !texts.iter().any(|t| t == "Ask Nomic anything..."),
        "the composer card yields to the page: {texts:?}"
    );
    // React's skeletons (skeletonRowCount 10) replace the table body while
    // the first page loads.
    let skeletons = nodes
        .iter()
        .filter(|n| n["z_index"].as_i64() == Some(9330) && n["width"].as_f64() == Some(360.0))
        .count();
    assert_eq!(
        skeletons, 10,
        "React's 10 skeleton rows paint while loading"
    );
}

#[test]
fn the_page_leaves_for_the_chat_surface_from_home_or_new_chat() {
    // React: navigation away from /search unmounts the page fresh.
    let mut d = desktop();
    register_test_font(&mut d);
    open_search(&mut d, "spec review deck");

    assert_eq!(tap(&mut d, "new-session"), "select:new-session");
    assert_eq!(state(&mut d)["screen"], "chat");

    open_search(&mut d, "spec review deck");
    let (x, y) = center(&d, "home-pill");
    d.tap(x, y); // the pill's menu opens
    d.tap(x, 66.0); // the menu's first option ("Home") commits
    assert_eq!(
        state(&mut d)["screen"],
        "chat",
        "Home returns to the chat surface"
    );
}

#[test]
fn applying_results_paints_reacts_table_and_clears_the_skeletons() {
    let mut d = desktop();
    register_test_font(&mut d);
    open_search(&mut d, "site");
    d.apply_search_results_native(&search_page_envelope(), SEARCH_NOW_MS)
        .expect("the envelope parses");

    let s = search(&mut d);
    assert_eq!(s["loading"], Value::Bool(false));
    let rows = s["rows"].as_array().unwrap();
    assert_eq!(rows.len(), 3);
    assert_eq!(rows[0]["name"], "Structural notes.docx");
    assert_eq!(rows[0]["source"], "Direct Upload");
    assert_eq!(rows[1]["source"], "SharePoint");
    assert_eq!(rows[1]["status"], Value::Null, "folders show no status");
    assert_eq!(rows[2]["sessionId"], "session-9");
    assert_eq!(
        rows[0]["status"], "indexed",
        "an ingestable document with a CHUNK_V2 membership is indexed"
    );
    assert_eq!(
        rows[2]["status"], "ready",
        "images are not ingestable: the status stays the plain ready check"
    );
    assert_eq!(
        rows[0]["stamp"], "Dec 13, 2026, 3:40 PM",
        "the Last Updated cell"
    );
    assert_eq!(rows[0]["size"], "12.5 KB");
    assert_eq!(rows[2]["size"], "4 KB", "React's parseFloat drops the zero");
    assert_eq!(
        rows[1]["crumbs"][1]["name"], "Drawings",
        "the hit's trail rides the row"
    );

    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    for column in ["Name", "Source", "Last Updated", "Size", "Status"] {
        assert!(
            texts.iter().any(|t| t == column),
            "the {column} column header paints: {texts:?}"
        );
    }
    assert!(
        texts.iter().any(|t| t == "Structural notes.docx"),
        "the row name paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Site visit chat"),
        "the session-origin crumb paints under the name: {texts:?}"
    );
    // The skeletons leave with the rows.
    let skeletons = nodes
        .iter()
        .filter(|n| n["z_index"].as_i64() == Some(9330) && n["width"].as_f64() == Some(360.0))
        .count();
    assert_eq!(skeletons, 0, "no skeleton paints once rows land");
}

#[test]
fn the_empty_states_match_reacts_copy_per_case() {
    // React's SearchResultsTable empty card: the same "No results found"
    // heading with three contextual messages.
    let mut d = desktop();
    register_test_font(&mut d);

    // No query and no filter: React's third message.
    open_search(&mut d, "");
    let mut texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts
            .iter()
            .any(|t| t == "Enter a search or pick a type/status filter."),
        "the bare page's empty message paints: {texts:?}"
    );
    assert!(
        !texts.iter().any(|t| t == "Type"),
        "the filter row hides with neither a query nor a filter: {texts:?}"
    );

    // A query with no hits: React's query message (the raw q, unbackticked).
    open_search(&mut d, "missing report");
    d.apply_search_results_native(
        r#"{"files": [], "hasMore": false, "nextOffset": 0}"#,
        SEARCH_NOW_MS,
    )
    .expect("the empty page parses");
    texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts
            .iter()
            .any(|t| t == "No results found for missing report. Try another search, or use search options to find a file by source, status, type and more."),
        "the query's empty message paints: {texts:?}"
    );

    // Filters only: React's filter message.
    open_search(&mut d, "");
    d.toggle_search_filter("statuses", "FAILED");
    d.apply_search_results_native(
        r#"{"files": [], "hasMore": false, "nextOffset": 0}"#,
        SEARCH_NOW_MS,
    )
    .expect("the empty page parses");
    texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts
            .iter()
            .any(|t| t == "No files match these filters. Try another type or status."),
        "the filters' empty message paints: {texts:?}"
    );
}

#[test]
fn the_type_menu_lists_reacts_ten_types_and_stays_open() {
    // React's Type dropdown: the fixed MIME list, checkbox rows, capitalized
    // names, and the menu stays open so several types can toggle.
    let mut d = desktop();
    register_test_font(&mut d);
    open_search(&mut d, "site");
    assert_eq!(d.tap(341.0, 158.0).last_action(), "search-type-menu-open");

    let s = search(&mut d);
    let options: Vec<String> = s["typeMenuOptions"]
        .as_array()
        .unwrap()
        .iter()
        .map(|o| o.as_str().unwrap().to_string())
        .collect();
    assert_eq!(
        options,
        vec![
            "Folder",
            "Pdf",
            "Docx",
            "Xlsx",
            "Pptx",
            "Google Doc",
            "Google Sheet",
            "Google Slide",
            "IFC",
            "DWG",
        ],
        "React's fixed Type list, capitalized"
    );
    assert_eq!(
        s["typeMenuOpen"],
        Value::Bool(true),
        "the menu stays open (React's keep-open dropdown)"
    );
}

#[test]
fn toggling_types_researches_and_badges_react_way() {
    // React's toggleFilter: the filter joins the request (MIME names via the
    // reverse map), the trigger's badge counts, and the selection clears (the
    // URL-params effect's rule).
    let mut d = desktop();
    register_test_font(&mut d);
    open_search(&mut d, "site");
    d.apply_search_results_native(&search_page_envelope(), SEARCH_NOW_MS)
        .expect("the envelope parses");
    d.tap(500.0, 242.0); // select the first row (a plain name tap)
    assert_eq!(search(&mut d)["selected"].as_array().unwrap().len(), 1);

    // The Type dropdown opens first; the toggles keep it open (React's
    // keep-open rule).
    assert_eq!(d.tap(341.0, 158.0).last_action(), "search-type-menu-open");
    d.toggle_search_filter("fileTypes", "Folder");
    d.toggle_search_filter("fileTypes", "Pdf");

    let s = search(&mut d);
    assert_eq!(
        s["request"]["fileTypes"],
        "application/vnd.google-apps.folder,application/vnd.sharepoint.folder,application/vnd.egnyte.folder,application/vnd.autodesk.acc.folder,application/vnd.fieldwire.folder,application/vnd.fieldwire.project-folder,application/vnd.bentley.folder,application/vnd.bentley.itwin.folder,application/vnd.trimble.projectsight.folder,application/vnd.trimble.projectsight.project-folder,application/vnd.procore.folder,application/vnd.procore.project-folder,application/vnd.aconex.folder,application/vnd.aconex.project-folder,application/x-directory,application/pdf",
        "the reverse map's full MIME list joins the request (React's flatMap)"
    );
    assert_eq!(
        s["fileTypes"].as_array().unwrap().len(),
        2,
        "the badge counts"
    );
    assert_eq!(
        s["selected"].as_array().unwrap().len(),
        0,
        "React's URL-params effect clears the selection"
    );
    assert_eq!(
        s["request"]["seq"], 3,
        "each toggle re-searches from offset 0"
    );
    assert_eq!(s["loading"], Value::Bool(true));
    // The menu stays open across the toggles (React's keep-open rule).
    assert_eq!(s["typeMenuOpen"], Value::Bool(true));
}

#[test]
fn unchecking_a_type_drops_it_and_the_badge() {
    let mut d = desktop();
    register_test_font(&mut d);
    open_search(&mut d, "site");
    d.toggle_search_filter("fileTypes", "Pdf");
    d.toggle_search_filter("fileTypes", "Pdf");
    let s = search(&mut d);
    assert!(s["fileTypes"].as_array().unwrap().is_empty());
    assert_eq!(s["request"]["fileTypes"], "");
}

#[test]
fn the_status_menu_lists_reacts_four_statuses() {
    let mut d = desktop();
    register_test_font(&mut d);
    open_search(&mut d, "site");
    assert_eq!(d.tap(452.0, 158.0).last_action(), "search-status-menu-open");
    let s = search(&mut d);
    let options: Vec<Value> = s["statusMenuOptions"].as_array().unwrap().clone();
    let labels: Vec<&str> = options
        .iter()
        .map(|o| o["label"].as_str().unwrap())
        .collect();
    assert_eq!(labels, vec!["Indexed", "Indexing", "Failed", "Not Indexed"]);
    let values: Vec<&str> = options
        .iter()
        .map(|o| o["value"].as_str().unwrap())
        .collect();
    assert_eq!(values, vec!["READY", "RUNNING", "FAILED", "UNLEARNED"]);
}

#[test]
fn clearing_the_last_filter_with_no_query_leaves_the_page() {
    // React's pushFiltersToUrl: clearing the last Type/Status filter with no
    // text query exits the results page (the empty-submit path).
    let mut d = desktop();
    register_test_font(&mut d);
    open_search(&mut d, "");
    d.toggle_search_filter("statuses", "READY");
    assert_eq!(state(&mut d)["screen"], "search");
    d.toggle_search_filter("statuses", "READY");
    assert_eq!(
        state(&mut d)["screen"],
        "chat",
        "the last cleared filter exits (React's router.push('/drive'))"
    );
}

#[test]
fn submitting_the_page_bar_researches_and_closing_the_query_exits() {
    // React's handleSearch on /search: a non-empty trimmed q re-searches; an
    // empty submit with no filters leaves for Drive.
    let mut d = desktop();
    register_test_font(&mut d);
    open_search(&mut d, "site");

    assert_eq!(tap_search_bar(&mut d), "search-bar-open");
    type_into_bar(&mut d, "drawings");
    let outcome = d.submit();
    assert_eq!(outcome.last_action(), "search-bar-submit:drawings");
    let s = search(&mut d);
    assert_eq!(s["query"], "drawings");
    assert_eq!(s["request"]["query"], "drawings");
    assert_eq!(
        s["request"]["seq"], 2,
        "the submit re-searches from offset 0"
    );
    assert_eq!(
        s["barOpen"],
        Value::Bool(false),
        "the capture closes (React's blur)"
    );

    // The empty submit: React's rule — the query empties first (the bar binds
    // it live), then an empty submit with no filters leaves for /drive.
    tap_search_bar(&mut d);
    type_into_bar(&mut d, "");
    d.submit();
    assert_eq!(state(&mut d)["screen"], "chat", "the empty submit exits");
}

#[test]
fn the_bar_sliders_toggles_stay_local_until_submit() {
    // React's FileSearchBar holds its own filter state: the sliders menu's
    // toggles update the bar's badges only — the URL (and the results
    // re-search) changes when the bar SUBMITS, which carries the bar's
    // filters into the contract. The results row's own dropdowns are the
    // surface that pushes immediately.
    let mut d = desktop();
    register_test_font(&mut d);
    open_search(&mut d, "site");
    assert_eq!(d.tap(1808.0, 76.0).last_action(), "search-bar-filters-open");

    d.toggle_search_bar_filter("statuses", "FAILED");
    d.toggle_search_bar_filter("fileTypes", "Docx");
    let s = search(&mut d);
    assert_eq!(
        s["barStatuses"].as_array().unwrap(),
        &[Value::from("FAILED")]
    );
    assert_eq!(
        s["barFileTypes"].as_array().unwrap(),
        &[Value::from("Docx")]
    );
    assert_eq!(
        s["request"]["statuses"], "",
        "the bar's toggle is local: the results contract is untouched"
    );
    assert_eq!(s["statuses"].as_array().unwrap().len(), 0);

    // The submit carries the bar's filters into the contract (React's
    // handleSearch URL push) — the magnifying-glass button submits without
    // needing the field focused.
    let outcome = d.tap(1848.0, 76.0);
    assert_eq!(outcome.last_action(), "search-bar-submit:site");
    let s = search(&mut d);
    assert_eq!(s["request"]["statuses"], "FAILED");
    assert_eq!(
        s["request"]["fileTypes"],
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document,application/vnd.ms-word.document.macroenabled.12,application/vnd.openxmlformats-officedocument.wordprocessingml.template,application/vnd.ms-word.template.macroenabled.12",
        "React's docx entry expands to its full MIME family"
    );
    assert_eq!(s["statuses"].as_array().unwrap(), &[Value::from("FAILED")]);
    assert_eq!(
        s["barStatuses"].as_array().unwrap(),
        &[Value::from("FAILED")],
        "the two surfaces agree after the submit (React's URL sync)"
    );
}

#[test]
fn a_failed_fetch_clears_loading_and_keeps_reacts_empty_contract() {
    // React's finally: the loading state clears whatever the fetch did; the
    // rows stay as they were (the empty state's copy on a fresh page).
    let mut d = desktop();
    register_test_font(&mut d);
    open_search(&mut d, "site");
    assert!(
        d.search_fetch_failed(),
        "the failure clears the loading state"
    );
    let s = search(&mut d);
    assert_eq!(s["loading"], Value::Bool(false));
    assert!(s["rows"].as_array().unwrap().is_empty());
}

#[test]
fn pages_append_dedupe_by_id_and_the_sentinel_fills_the_table() {
    // React's load-more: append with a dedupe-by-id set, nextOffset from the
    // response, hasMore from the response. The shell's sentinel: while the
    // painted list is shorter than its viewport and hasMore stands, the next
    // page chains automatically (React's IntersectionObserver latch); a full
    // list's sentinel sits below the fold and stops the chain.
    let mut d = desktop();
    register_test_font(&mut d);
    open_search(&mut d, "deck");
    d.apply_search_results_native(OPEN_ENDED_PAGE, SEARCH_NOW_MS)
        .expect("the page parses");

    // A short page with more behind it chains the next page.
    let s = search(&mut d);
    let chained = &s["request"];
    assert_eq!(
        chained["append"],
        Value::Bool(true),
        "the chain requests append"
    );
    assert_eq!(chained["offset"], 3, "nextOffset carries");
    assert_eq!(chained["seq"], 2, "the chain is a fresh fetch trigger");
    assert_eq!(s["loading"], Value::Bool(false));
    assert_eq!(s["loadingMore"], Value::Bool(true));
    assert_eq!(s["hasMore"], Value::Bool(true));

    // The second page lands with one duplicate id: the dedupe keeps 3+3-1=5.
    let second_page = r#"{"files": [
        {"id": "file-docx", "name": "Structural notes.docx", "kind": "file",
         "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
         "size": 12800,
         "capabilities": {"write": true, "admin": true, "download": {"kind": "allowed"}},
         "integration": {"id": "int-upload", "service": "upload"},
         "source": {"url": null, "ownerId": null, "uploader": null},
         "storage": "stored"},
        {"id": "row-4", "name": "Hit 4.pdf", "kind": "file",
         "mimeType": "application/pdf", "size": 2048,
         "capabilities": {"write": true, "admin": true, "download": {"kind": "allowed"}},
         "integration": {"id": "int-upload", "service": "upload"},
         "source": {"url": null, "ownerId": null, "uploader": null},
         "storage": "stored"},
        {"id": "row-5", "name": "Hit 5.pdf", "kind": "file",
         "mimeType": "application/pdf", "size": 2048,
         "capabilities": {"write": true, "admin": true, "download": {"kind": "allowed"}},
         "integration": {"id": "int-upload", "service": "upload"},
         "source": {"url": null, "ownerId": null, "uploader": null},
         "storage": "stored"}
    ], "hasMore": false, "nextOffset": 6}"#;
    d.apply_search_results_native(second_page, SEARCH_NOW_MS)
        .expect("the page parses");
    let rows = search_rows(&mut d);
    assert_eq!(rows.len(), 5, "the duplicate id never appends twice");
    assert_eq!(search(&mut d)["offset"], 6, "nextOffset still advances");
    assert_eq!(search(&mut d)["hasMore"], Value::Bool(false));
    // The consumed request clears; no chain fires with nothing behind it.
    assert_eq!(search(&mut d)["request"], Value::Null);

    // A full painted table stops the chain too: React's sentinel sits below
    // the fold of the fixed list. (A fresh query mounts the page fresh.)
    open_search(&mut d, "full table");
    d.apply_search_results_native(&search_page_of_twenty(), SEARCH_NOW_MS)
        .expect("the page parses");
    assert_eq!(
        search(&mut d)["request"],
        Value::Null,
        "no chain fires while the table is full"
    );
    assert_eq!(search(&mut d)["loadingMore"], Value::Bool(false));
}

#[test]
fn a_short_page_without_more_paints_no_loader_row() {
    // React's FileListPageLoader renders nothing when hasMore is false.
    let mut d = desktop();
    register_test_font(&mut d);
    open_search(&mut d, "site");
    d.apply_search_results_native(&search_page_envelope(), SEARCH_NOW_MS)
        .expect("the page parses");
    assert_eq!(search(&mut d)["hasMore"], Value::Bool(false));
    let nodes = composed(&mut d, &mapped_desktop_base());
    assert!(
        !node_texts(&nodes)
            .iter()
            .any(|t| t == "Loading more files..."),
        "no loader row paints without more pages"
    );
}

#[test]
fn a_plain_tap_selects_one_and_the_same_tap_clears() {
    // React's useFileSelection normal click: replace with the single file;
    // the same row again clears (prev.includes && length === 1).
    let mut d = desktop();
    register_test_font(&mut d);
    open_search(&mut d, "site");
    d.apply_search_results_native(&search_page_envelope(), SEARCH_NOW_MS)
        .expect("the envelope parses");

    let (x, y) = search_row_point(&d, 0);
    d.tap(x, y);
    assert_eq!(
        search(&mut d)["selected"].as_array().unwrap(),
        &[Value::from("file-docx")],
    );
    d.tap(x, y);
    assert!(search(&mut d)["selected"].as_array().unwrap().is_empty());

    // A second row replaces the first.
    d.tap(x, y);
    let (x2, y2) = search_row_point(&d, 1);
    d.tap(x2, y2);
    assert_eq!(
        search(&mut d)["selected"].as_array().unwrap(),
        &[Value::from("file-sp-folder")],
    );
}

#[test]
fn the_checkbox_column_toggles_without_the_row_select() {
    // React's checkbox: a pure toggle (stopPropagation'd) that updates the
    // range anchor.
    let mut d = desktop();
    register_test_font(&mut d);
    open_search(&mut d, "site");
    d.apply_search_results_native(&search_page_envelope(), SEARCH_NOW_MS)
        .expect("the envelope parses");

    let (x, y) = search_row_checkbox_point(&d, 0);
    d.tap(x, y);
    assert_eq!(
        search(&mut d)["selected"].as_array().unwrap(),
        &[Value::from("file-docx")],
    );
    d.tap(x, y);
    assert!(search(&mut d)["selected"].as_array().unwrap().is_empty());
}

#[test]
fn ctrl_and_shift_taps_follow_reacts_selection_rules() {
    // React: ctrl/meta toggles one; shift ranges from the anchor and keeps it.
    let mut d = desktop();
    register_test_font(&mut d);
    let mut rows = String::new();
    for index in 0..5 {
        if index > 0 {
            rows.push(',');
        }
        rows.push_str(&format!(
            r#"{{"id": "s{index}", "name": "Row {index}", "kind": "file",
             "mimeType": "application/pdf", "size": 10,
             "capabilities": {{"write": true, "admin": true, "download": {{"kind": "allowed"}}}},
             "integration": {{"id": "i", "service": "upload"}},
             "source": {{"url": null, "ownerId": null, "uploader": null}},
             "storage": "stored"}}"#
        ));
    }
    let envelope = format!(r#"{{"files": [{rows}], "hasMore": false, "nextOffset": 5}}"#);
    open_search(&mut d, "rows");
    d.apply_search_results_native(&envelope, SEARCH_NOW_MS)
        .expect("the envelope parses");

    // Plain select on row 1, then shift on row 3: rows 1..3 join.
    let (x, y) = search_row_point(&d, 1);
    d.tap(x, y);
    let (x3, y3) = search_row_point(&d, 3);
    d.tap_with_modifiers_native(x3, y3, false, true);
    let selected: Vec<String> = search(&mut d)["selected"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap().to_string())
        .collect();
    assert_eq!(
        selected,
        vec!["s1".to_string(), "s2".to_string(), "s3".to_string()]
    );

    // Ctrl toggles row 2 off, keeping the rest.
    let (x2, y2) = search_row_point(&d, 2);
    d.tap_with_modifiers_native(x2, y2, true, false);
    let selected: Vec<String> = search(&mut d)["selected"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap().to_string())
        .collect();
    assert_eq!(selected, vec!["s1".to_string(), "s3".to_string()]);
}

#[test]
fn select_all_reflects_indeterminate_and_toggles_the_selectable_rows() {
    // React's header checkbox: indeterminate while partial, selects every
    // selectable row, then deselects them all.
    let mut d = desktop();
    register_test_font(&mut d);
    open_search(&mut d, "site");
    d.apply_search_results_native(&search_page_envelope(), SEARCH_NOW_MS)
        .expect("the envelope parses");

    assert_eq!(search(&mut d)["selectAll"], "none");
    d.tap(316.0, 216.0); // the header checkbox
    let selected: Vec<String> = search(&mut d)["selected"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap().to_string())
        .collect();
    assert_eq!(selected.len(), 3, "every selectable row joins");
    assert_eq!(search(&mut d)["selectAll"], "all");

    d.tap(316.0, 216.0);
    assert!(search(&mut d)["selected"].as_array().unwrap().is_empty());

    d.tap(316.0, 216.0);
    let (x, y) = search_row_checkbox_point(&d, 0);
    d.tap(x, y); // one drops off: indeterminate
    assert_eq!(search(&mut d)["selectAll"], "indeterminate");
}

#[test]
fn a_double_tap_opens_the_hit_react_way() {
    // React's openRow: a chat upload opens the originating session; every
    // other hit navigates the Drive file page (the intent the Drive screen
    // consumes once its slice is in the tree).
    let mut d = desktop();
    register_test_font(&mut d);
    open_search(&mut d, "site");
    d.apply_search_results_native(&search_page_envelope(), SEARCH_NOW_MS)
        .expect("the envelope parses");

    // The chat-origin hit (row 2): the session opens in the shell's chat.
    let (x, y) = search_row_point(&d, 2);
    let outcome = d.double_tap(x, y);
    assert_eq!(outcome.executed(), 1);
    let s = search(&mut d);
    let opened = &s["openSession"];
    assert_eq!(opened["sessionId"], "session-9");
    assert_eq!(
        state(&mut d)["screen"],
        "chat",
        "React's router.push to the session URL"
    );

    // A drive hit: the open intent publishes; the Drive slice's file page
    // consumes it after the merge (this branch has no drive screen yet).
    open_search(&mut d, "site");
    d.apply_search_results_native(&search_page_envelope(), SEARCH_NOW_MS)
        .expect("the envelope parses");
    let (x, y) = search_row_point(&d, 0);
    d.double_tap(x, y);
    let s = search(&mut d);
    assert_eq!(s["openHit"]["id"], "file-docx");
    assert_eq!(s["openHit"]["kind"], "file");
}

#[test]
fn the_row_menu_offers_the_actions_this_lane_executes() {
    // React's FileListRowActionMenu, reduced to the actions whose lanes this
    // slice owns end to end (the move picker and the share panel are the
    // Drive slice's sub-screens and arrive with its merge).
    let mut d = desktop();
    register_test_font(&mut d);
    open_search(&mut d, "site");
    d.apply_search_results_native(&search_page_envelope(), SEARCH_NOW_MS)
        .expect("the envelope parses");

    let (x, y) = search_row_point(&d, 0);
    assert_eq!(d.row_menu(x, y).last_action(), "search-row-menu-open");
    let menu = &search(&mut d)["rowMenu"];
    let options: Vec<String> = menu["options"]
        .as_array()
        .unwrap()
        .iter()
        .map(|o| o["label"].as_str().unwrap().to_string())
        .collect();
    assert_eq!(
        options,
        vec![
            "Open in new tab",
            "Download",
            "Rename",
            "Start session",
            "Delete"
        ],
        "the upload-owned admin document's menu"
    );

    // A SharePoint-owned row: storage-blocked manage actions never offer.
    // The open menu closes on the outside tap first (its idiom).
    d.tap(960.0, 700.0);
    let (x, y) = search_row_point(&d, 1);
    d.row_menu(x, y);
    let options: Vec<String> = search(&mut d)["rowMenu"]["options"]
        .as_array()
        .unwrap()
        .iter()
        .map(|o| o["label"].as_str().unwrap().to_string())
        .collect();
    assert_eq!(
        options,
        vec!["Open in new tab", "Open in SharePoint", "Start session", "Index Folder"],
        "an integration-owned row's menu: the storage block removes the manage group only (React's getFileCapabilities)"
    );
}

#[test]
fn the_delete_option_confirms_before_it_commits() {
    // React's ConfirmationDialog semantics through the menu idiom's
    // second state, the Drive slice's shape.
    let mut d = desktop();
    register_test_font(&mut d);
    open_search(&mut d, "site");
    d.apply_search_results_native(&search_page_envelope(), SEARCH_NOW_MS)
        .expect("the envelope parses");

    let (x, y) = search_row_point(&d, 0);
    d.row_menu(x, y);
    d.execute_search_menu_option("Delete");
    let menu = &search(&mut d)["rowMenu"];
    let labels: Vec<String> = menu["options"]
        .as_array()
        .unwrap()
        .iter()
        .map(|o| o["label"].as_str().unwrap().to_string())
        .collect();
    assert_eq!(labels, vec!["Cancel", "Delete confirmed"]);

    d.execute_search_menu_option("Delete confirmed");
    assert_eq!(
        state(&mut d)["lastAction"],
        format!("search-menu:file-docx:Delete confirmed"),
        "the bridge's one-shot observable"
    );
}

#[test]
fn renaming_reuses_the_inline_edit_idiom() {
    // React's RenameFileDialog through the shell's Round 7 rename idiom.
    let mut d = desktop();
    register_test_font(&mut d);
    open_search(&mut d, "site");
    d.apply_search_results_native(&search_page_envelope(), SEARCH_NOW_MS)
        .expect("the envelope parses");

    let (x, y) = search_row_point(&d, 0);
    d.row_menu(x, y);
    d.execute_search_menu_option("Rename");
    assert!(search(&mut d)["rename"].is_object(), "the edit card opens");
    d.set_text("Notes v2".to_string());
    let outcome = d.submit();
    assert_eq!(outcome.last_action(), "search-rename-commit:file-docx");
    assert_eq!(
        search(&mut d)["renameCommitted"]["name"],
        "Notes v2",
        "the bridge's one-shot observable"
    );
}

#[test]
fn the_source_cell_publishes_the_drive_navigation() {
    // React's handleSourceClick: the Source cell navigates to the drive
    // integration page (/drive/<slug>); the intent publishes here and the
    // Drive screen consumes it after the merge.
    let mut d = desktop();
    register_test_font(&mut d);
    open_search(&mut d, "site");
    d.apply_search_results_native(&search_page_envelope(), SEARCH_NOW_MS)
        .expect("the envelope parses");

    d.tap(1350.0, 302.0);
    assert_eq!(
        state(&mut d)["lastAction"],
        "search-source-open:sharepoint",
        "the drive page's navigation intent"
    );
}

#[test]
fn the_refresh_reruns_the_first_page_with_skeletons() {
    // React's refreshFiles({background: true}) → refreshVersion++ →
    // performSearch(0, false): a replace re-search whose skeleton rows show
    // while the truth returns.
    let mut d = desktop();
    register_test_font(&mut d);
    open_search(&mut d, "site");
    d.apply_search_results_native(&search_page_envelope(), SEARCH_NOW_MS)
        .expect("the envelope parses");
    assert!(d.refresh_search(), "the refresh republishes the request");
    let s = search(&mut d);
    assert_eq!(s["loading"], Value::Bool(true));
    assert_eq!(s["request"]["offset"], 0);
    assert_eq!(s["request"]["append"], Value::Bool(false));
    assert_eq!(s["request"]["seq"], 2);
}

#[test]
fn the_personal_uploads_row_reads_reacts_specials() {
    // React's row anatomy: the viewer's personal uploads folder paints the
    // personal-folder icon and can never be managed (the uploads-root block).
    let mut d = desktop();
    register_test_font(&mut d);
    open_search(&mut d, "uploads");
    assert!(
        d.set_personal_uploads_folder_id("root-uploads".to_string()),
        "the adopted id lands"
    );
    d.apply_search_results_native(
        r#"{"files": [{"id": "root-uploads", "name": "My Uploads", "kind": "directory",
             "mimeType": "application/vnd.google-apps.folder",
             "capabilities": {"write": true, "admin": false},
             "integration": {"id": "int-upload", "service": "upload"},
             "source": {"url": null, "ownerId": null, "uploader": null},
             "storage": "stored"}], "hasMore": false, "nextOffset": 1}"#,
        SEARCH_NOW_MS,
    )
    .expect("the envelope parses");

    let rows = search_rows(&mut d);
    assert_eq!(rows[0]["isPersonalUploads"], Value::Bool(true));

    let (x, y) = search_row_point(&d, 0);
    d.row_menu(x, y);
    let options: Vec<String> = search(&mut d)["rowMenu"]["options"]
        .as_array()
        .unwrap()
        .iter()
        .map(|o| o["label"].as_str().unwrap().to_string())
        .collect();
    assert_eq!(
        options,
        vec!["Open in new tab", "Start session", "Index Folder"],
        "the uploads root takes no manage actions, but indexing its contents is a content operation React still offers"
    );
}

#[test]
fn an_empty_query_and_no_filters_publishes_no_request() {
    // React's performSearch: "Empty query alone is not a search — clear
    // results instead of calling the API."
    let mut d = desktop();
    register_test_font(&mut d);
    open_search(&mut d, "site");
    d.apply_search_results_native(&search_page_envelope(), SEARCH_NOW_MS)
        .expect("the envelope parses");
    // The bar binds the query live: clearing it empties the contract state.
    tap_search_bar(&mut d);
    type_into_bar(&mut d, "");
    d.submit();
    let s = search(&mut d);
    assert_eq!(s["query"], "");
    assert_eq!(s["request"], Value::Null, "no API call for an empty search");
    assert_eq!(s["loading"], Value::Bool(false));
}

#[test]
fn the_clear_filters_button_follows_reacts_exit_rule() {
    // React's handleClearFilters: both categories clear; with no text query
    // left on /search the page exits, with a query it re-searches unfiltered.
    let mut d = desktop();
    register_test_font(&mut d);

    open_search(&mut d, "site");
    d.toggle_search_filter("statuses", "READY");
    d.tap(1820.0, 158.0); // the Clear Filters control
    let s = search(&mut d);
    assert!(s["statuses"].as_array().unwrap().is_empty());
    assert_eq!(
        s["request"]["statuses"], "",
        "the re-search runs unfiltered"
    );
    assert_eq!(
        state(&mut d)["screen"],
        "search",
        "the query keeps the page"
    );

    open_search(&mut d, "");
    d.toggle_search_filter("statuses", "READY");
    d.tap(1820.0, 158.0);
    assert_eq!(
        state(&mut d)["screen"],
        "chat",
        "no query left: React's exit rule"
    );
}

#[test]
fn the_bar_typeahead_debounces_reacts_suggestions_and_opens_the_pick() {
    // React's FileSearchBar suggestions on /search: the query's change
    // triggers the debounced limit-10 read, the arrows move the highlight
    // (ArrowUp from the first clears it), Enter on a highlight opens it — a
    // chat upload through the session lane, a Drive hit through the file
    // intent — and the bar clears the way React's selection does.
    let mut d = desktop();
    register_test_font(&mut d);
    open_search(&mut d, "deck");

    tap_search_bar(&mut d);
    type_into_bar(&mut d, "deck pla");
    let trigger = &search(&mut d)["suggestionsRequest"];
    assert_eq!(trigger["query"], "deck pla");
    assert_eq!(trigger["seq"], 2, "the query change triggers the typeahead");
    assert_eq!(search(&mut d)["suggestionsOpen"], Value::Bool(true));

    d.apply_search_suggestions_native(
        r#"{"files": [
            {"id": "sug-1", "name": "Deck plan.pdf", "kind": "file",
             "mimeType": "application/pdf", "size": 2048,
             "capabilities": {"write": true, "admin": true, "download": {"kind": "allowed"}},
             "integration": {"id": "int-upload", "service": "upload"},
             "source": {"url": null, "ownerId": null, "uploader": null},
             "storage": "stored"},
            {"id": "sug-2", "name": "Deck notes", "kind": "file",
             "mimeType": "text/markdown", "size": 512,
             "capabilities": {"write": true, "admin": true, "download": {"kind": "allowed"}},
             "integration": {"id": "int-upload", "service": "upload"},
             "source": {"url": null, "ownerId": null, "uploader": null},
             "storage": "stored",
             "sessionId": "session-4"}
        ]}"#,
        SEARCH_NOW_MS,
    )
    .expect("the suggestions parse");

    d.move_search_cursor_native(1);
    d.move_search_cursor_native(1); // clamps at the last row
    assert_eq!(search(&mut d)["cursor"], 1);
    d.move_search_cursor_native(-1);
    d.move_search_cursor_native(-1);
    d.move_search_cursor_native(-1); // ArrowUp from the first clears (React's rule)
    assert_eq!(search(&mut d)["cursor"], Value::Null);

    // Enter on the highlighted chat upload: the session lane's intent.
    d.move_search_cursor_native(1);
    d.move_search_cursor_native(1);
    let outcome = d.submit();
    assert_eq!(outcome.last_action(), "search-suggestion-open:sug-2");
    assert_eq!(search(&mut d)["openSession"]["sessionId"], "session-4");
    assert_eq!(
        search(&mut d)["query"],
        "",
        "React's selection clears the bar"
    );
    assert_eq!(
        state(&mut d)["screen"],
        "chat",
        "the session URL navigation"
    );
}

#[test]
fn the_selection_bar_paints_and_its_controls_act() {
    // React's FileSelectionBar (showSelectionBar=true on the provider): the
    // clear X, the "N selected" count, Start session, Download for a single
    // row, and the delete's confirm step.
    let mut d = desktop();
    register_test_font(&mut d);
    open_search(&mut d, "site");
    d.apply_search_results_native(&search_page_envelope(), SEARCH_NOW_MS)
        .expect("the envelope parses");

    let (x, y) = search_row_point(&d, 0);
    d.tap(x, y);
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "1 selected"),
        "the count paints: {texts:?}"
    );
    assert!(texts.iter().any(|t| t == "Start session"));
    assert!(texts.iter().any(|t| t == "Download"));
    assert!(texts.iter().any(|t| t == "Delete"));

    // The clear X empties the selection (React's setSelectedIds([])).
    assert_eq!(d.tap(320.0, 120.0).last_action(), "search-selection-clear");
    assert!(search(&mut d)["selected"].as_array().unwrap().is_empty());

    // The delete's confirm step: the carried ids' dialog, then the commit.
    d.tap(x, y);
    assert_eq!(d.tap(1728.0, 120.0).last_action(), "search-bar-delete-open");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(texts.iter().any(|t| t == "Delete confirmed"));
    assert!(texts.iter().any(|t| t == "Cancel"));
    assert_eq!(
        d.tap(1760.0, 120.0).last_action(),
        "search-bar-delete-confirmed",
        "the bridge's one-shot observable"
    );
}

#[test]
fn start_session_gates_react_way_in_the_selection_bar() {
    // React: a single session file hides Start session; a multi-selection
    // including one disables it.
    let mut d = desktop();
    register_test_font(&mut d);
    open_search(&mut d, "site");
    d.apply_search_results_native(&search_page_envelope(), SEARCH_NOW_MS)
        .expect("the envelope parses");

    // The session-origin row alone: no Start session control.
    let (x, y) = search_row_point(&d, 2);
    d.tap(x, y);
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        !texts.iter().any(|t| t == "Start session"),
        "a single chat upload hides Start session: {texts:?}"
    );

    // The session file + a second row: the control paints disabled (a tap
    // executes nothing).
    let (x2, y2) = search_row_checkbox_point(&d, 0);
    d.tap(x2, y2);
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(texts.iter().any(|t| t == "Start session"));
    assert_eq!(
        d.tap(1560.0, 120.0).executed(),
        0,
        "the disabled control acts not"
    );
}

#[test]
fn escape_closes_only_the_typeahead_and_keeps_the_field() {
    // React's Escape on the bar: the suggestions close, the field keeps its
    // focus and its value.
    let mut d = desktop();
    register_test_font(&mut d);
    open_search(&mut d, "deck");
    tap_search_bar(&mut d);
    type_into_bar(&mut d, "deck pla");
    d.apply_search_suggestions_native(
        r#"{"files": [{"id": "sug-1", "name": "Deck plan.pdf", "kind": "file",
             "mimeType": "application/pdf", "size": 2048,
             "capabilities": {"write": true, "admin": true, "download": {"kind": "allowed"}},
             "integration": {"id": "int-upload", "service": "upload"},
             "source": {"url": null, "ownerId": null, "uploader": null},
             "storage": "stored"}]}"#,
        SEARCH_NOW_MS,
    )
    .expect("the suggestions parse");

    assert!(d.dismiss_search_suggestions(), "the dropdown dismisses");
    let s = search(&mut d);
    assert_eq!(s["suggestionsOpen"], Value::Bool(false));
    assert_eq!(s["query"], "deck pla", "the field keeps its value");
    assert_eq!(
        s["barOpen"],
        Value::Bool(true),
        "the field keeps the capture"
    );
    // A second dismiss is a no-op (React's closed dropdown ignores Escape).
    assert!(!d.dismiss_search_suggestions());
}

#[test]
fn the_select_all_is_inert_while_the_page_loads() {
    // React's header checkbox: disabled while loading (a refresh keeps the
    // old rows visible under it).
    let mut d = desktop();
    register_test_font(&mut d);
    open_search(&mut d, "site");
    d.apply_search_results_native(&search_page_envelope(), SEARCH_NOW_MS)
        .expect("the envelope parses");
    d.refresh_search();
    assert_eq!(search(&mut d)["loading"], Value::Bool(true));
    assert!(
        !d.toggle_search_select_all(),
        "the loading state's select-all acts not"
    );
    assert!(search(&mut d)["selected"].as_array().unwrap().is_empty());
}

#[test]
fn the_scoped_intent_seeds_the_integration_scope_react_way() {
    // React's /search?integration=<slug>: the page's provider scopes to the
    // integration, the header select shows it (the trigger renders the
    // integration's identity, not "All"), and the search runs — while the
    // slug's integrationId cannot resolve without the availableIntegrations
    // lane, React's own degraded rule applies: the request contributes no
    // integrationId.
    let mut d = desktop();
    register_test_font(&mut d);
    assert!(
        d.open_search_screen_scoped("spec deck".to_string(), "sharepoint".to_string()),
        "the scoped entry opens"
    );
    let s = search(&mut d);
    assert_eq!(s["integrationSlug"], "sharepoint");
    assert_eq!(s["query"], "spec deck");
    assert_eq!(s["request"]["query"], "spec deck");
    assert_eq!(
        s["request"]["statuses"], "",
        "the scope alone never runs as a filter (React's rule)"
    );
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "SharePoint"),
        "the scoped select paints the integration's title: {texts:?}"
    );
    assert!(
        !texts.iter().any(|t| t == "All"),
        "the unscoped All trigger yields while scoped: {texts:?}"
    );

    // The select's menu opens on the trigger (React's Select); the option
    // for another scope carries the navigation intent. The adopted set
    // (without this page's scope) keeps the degraded no-id rule while the
    // menu still lists its options.
    d.apply_search_integrations_native(r#"[{"id": "int-gd", "service": "google-drive"}]"#)
        .expect("the set parses");
    d.tap(1454.0, 76.0);
    assert_eq!(
        search(&mut d)["scopeMenuOpen"],
        Value::Bool(true),
        "the trigger opens the options"
    );
    d.execute_search_scope_option("Google Drive");
    assert_eq!(
        state(&mut d)["lastAction"],
        "search-scope-select:google-drive",
        "the drive area's navigation intent carries the chosen scope"
    );
}

#[test]
fn the_scoped_empty_contract_still_exits_on_empty_submit() {
    // React: "Do not count integration alone" — a scope without a query or
    // a filter is not a search, and the empty submit still leaves.
    let mut d = desktop();
    register_test_font(&mut d);
    d.open_search_screen_scoped(String::new(), "sharepoint".to_string());
    assert_eq!(search(&mut d)["request"], Value::Null);
    tap_search_bar(&mut d);
    type_into_bar(&mut d, "");
    d.submit();
    assert_eq!(state(&mut d)["screen"], "chat", "the empty submit exits");
}

#[test]
fn an_empty_scope_degrades_to_the_unscoped_page() {
    // The producer's defensive tail: an empty slug is no scope.
    let mut d = desktop();
    register_test_font(&mut d);
    d.open_search_screen_scoped("deck".to_string(), String::new());
    assert_eq!(search(&mut d)["integrationSlug"], Value::Null);
    assert_eq!(search(&mut d)["request"]["query"], "deck");
}

#[test]
fn the_integrations_seed_resolves_the_scopes_id_react_way() {
    // React's availableIntegrations: the scope's slug resolves against the
    // set and the request carries the integrationId (the context-first
    // precedence); a set landing after the page opened re-runs the search
    // with the id (the effect's dependency rule).
    let mut d = desktop();
    register_test_font(&mut d);
    d.open_search_screen_scoped("deck".to_string(), "sharepoint".to_string());
    assert_eq!(
        search(&mut d)["request"]["integrationId"],
        Value::Null,
        "the set is absent: React's degraded no-id rule"
    );

    d.apply_search_integrations_native(
        r#"[{"id": "int-sp-1", "service": "sharepoint"},
            {"id": "int-gd", "service": "google-drive"}]"#,
    )
    .expect("the set parses");
    let s = search(&mut d);
    assert_eq!(
        s["request"]["integrationId"], "int-sp-1",
        "the scope's slug resolves against the adopted set"
    );
    assert_eq!(s["request"]["seq"], 2, "the seed re-runs the search");

    // The set lands before the open: the first request carries the id.
    let mut d2 = desktop();
    register_test_font(&mut d2);
    d2.apply_search_integrations_native(r#"[{"id": "int-sp-1", "service": "sharepoint"}]"#)
        .expect("the set parses");
    d2.open_search_screen_scoped("deck".to_string(), "sharepoint".to_string());
    assert_eq!(search(&mut d2)["request"]["integrationId"], "int-sp-1");
    assert_eq!(
        search(&mut d2)["request"]["seq"],
        1,
        "the first request rides it"
    );
}

#[test]
fn an_unmatched_slug_keeps_reacts_degraded_no_id_rule() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_search_integrations_native(r#"[{"id": "int-gd", "service": "google-drive"}]"#)
        .expect("the set parses");
    d.open_search_screen_scoped("deck".to_string(), "sharepoint".to_string());
    assert_eq!(
        search(&mut d)["request"]["integrationId"],
        Value::Null,
        "an unmatched slug contributes no integrationId (React's rule)"
    );
    assert_eq!(search(&mut d)["request"]["seq"], 1, "the search still runs");
}

#[test]
fn the_select_lists_reacts_options_and_navigates_on_change() {
    // React's SelectContent: "All Files" first, then the integrations; a
    // change NAVIGATES the drive area (the intent), the current value's
    // re-selection is no change and acts not.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_search_integrations_native(
        r#"[{"id": "int-gd", "service": "google-drive"},
            {"id": "int-sp-1", "service": "sharepoint"}]"#,
    )
    .expect("the set parses");
    d.open_search_screen_scoped("deck".to_string(), "sharepoint".to_string());

    assert_eq!(d.tap(1454.0, 76.0).last_action(), "search-scope-menu-open");
    let options: Vec<String> = search(&mut d)["scopeMenuOptions"]
        .as_array()
        .unwrap()
        .iter()
        .map(|o| o.as_str().unwrap().to_string())
        .collect();
    assert_eq!(options, vec!["All Files", "Google Drive", "SharePoint"]);
    // The open menu paints its options (the shell's menu idiom).
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    for option in ["All Files", "Google Drive", "SharePoint"] {
        assert!(
            texts.iter().any(|t| t == option),
            "the {option} option paints: {texts:?}"
        );
    }

    // The current scope's row: no change, no intent (the menu closes; each
    // next option reopens it, React's Select closes on a selection).
    d.execute_search_scope_option("SharePoint");
    assert_eq!(
        state(&mut d)["lastAction"],
        "search-scope-unchanged",
        "re-selecting the current value is no change (React's Select)"
    );
    // A different row navigates (React's onValueChange → the drive area).
    d.tap(1454.0, 76.0);
    d.execute_search_scope_option("Google Drive");
    assert_eq!(
        state(&mut d)["lastAction"],
        "search-scope-select:google-drive"
    );
    // All Files navigates back to the drive root.
    d.tap(1454.0, 76.0);
    d.execute_search_scope_option("All Files");
    assert_eq!(state(&mut d)["lastAction"], "search-scope-select:all");
}

#[test]
fn the_tab_scoped_submit_contract_holds_end_to_end() {
    // The producer's TAB form, pinned end to end through the consumer's
    // contract: `drive-search-submit:<query>\t<slug>` seeds the scope (the
    // bridge's tab split), the scope resolves against the adopted set, and
    // the request carries the integrationId React's precedence produces.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_search_integrations_native(r#"[{"id": "int-sp-1", "service": "sharepoint"}]"#)
        .expect("the set parses");
    // The bridge's parse of the tab form lands here as the scoped open.
    d.open_search_screen_scoped("site survey".to_string(), "sharepoint".to_string());
    let s = search(&mut d);
    assert_eq!(s["query"], "site survey");
    assert_eq!(s["integrationSlug"], "sharepoint");
    assert_eq!(s["request"]["integrationId"], "int-sp-1");
    assert_eq!(s["request"]["fileTypes"], "");
    assert_eq!(s["request"]["offset"], 0);
    assert_eq!(s["request"]["append"], Value::Bool(false));
}
