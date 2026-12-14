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

// ── Projects slice 1: the scanned projects data layer ───────────────────────
// The bridge's getProjectsPageData() output rides into the wasm state as a
// JSON array — the same normalization the /projects flight scan produces
// ({id, name, description, projectNumber, createdAt, updatedAt, imageUrl,
// integration, members}); the compact compiled row renders the React table's
// NAME and LAST-UPDATED columns, and the rest publishes for the detail
// surface.

fn projects_page_data() -> String {
    r#"[
        {"id": "p-1", "name": "Reservoir retrofit",
         "description": "Dam retrofit scope documents",
         "projectNumber": "1042",
         "createdAt": "2026-11-02T10:00:00.000Z",
         "updatedAt": "2026-12-14T03:14:00.000Z",
         "imageUrl": null,
         "integration": null,
         "members": [
            {"id": "u-1", "name": "Alec", "email": "alec@nomic.ai", "image": null,
             "permission": "ADMIN"}
         ]},
        {"id": "p-2", "name": "Seismic survey 2026",
         "description": null,
         "projectNumber": null,
         "createdAt": "2026-12-10T09:00:00.000Z",
         "updatedAt": "2026-12-13T21:00:00.000Z",
         "imageUrl": null,
         "integration": "autodesk",
         "members": []}
    ]"#
    .to_string()
}

#[test]
fn projects_page_data_adopts_the_scanned_rows() {
    let mut d = desktop();
    let adopted = d
        .apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("the scanned array adopts");
    assert_eq!(adopted, 2);
    let s = state(&mut d);
    let projects = s["projects"]
        .as_array()
        .expect("the published projects array");
    assert_eq!(projects.len(), 2, "every renderable row publishes");
    assert_eq!(projects[0]["id"], "p-1");
    assert_eq!(projects[0]["name"], "Reservoir retrofit");
    assert_eq!(projects[0]["description"], "Dam retrofit scope documents");
    assert_eq!(projects[0]["projectNumber"], "1042");
    assert_eq!(projects[0]["integration"], Value::Null);
    assert_eq!(projects[0]["updatedAt"], "2026-12-14T03:14:00.000Z");
    assert_eq!(
        projects[0]["memberCount"], 1,
        "the member stack publishes as a count, not a payload"
    );
    assert_eq!(projects[1]["id"], "p-2");
    assert_eq!(projects[1]["integration"], "autodesk");
    assert_eq!(projects[1]["memberCount"], 0);
    assert!(
        projects[1]["description"].is_null(),
        "a missing description stays absent, never an empty string"
    );
}

#[test]
fn projects_page_data_rides_the_relative_updated_stamp() {
    // The compact row's stamp slot carries the React table's Last-updated
    // column: the compiled relative-time stamp, computed from the scanned
    // updatedAt (the sessions data layer's own rule).
    let mut d = desktop();
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("adopt");
    let s = state(&mut d);
    let projects = s["projects"].as_array().unwrap();
    assert_eq!(
        projects[0]["updatedStamp"], "6m",
        "03:14 against 03:20 reads 6m"
    );
    assert_eq!(
        projects[1]["updatedStamp"], "6h",
        "Dec 13 21:00 against Dec 14 03:20 reads 6h"
    );
}

#[test]
fn projects_page_data_skips_unrenderable_rows_and_keeps_the_rest() {
    let mut d = desktop();
    let json = r#"[
        {"name": "No id", "updatedAt": "2026-12-13T21:00:00.000Z"},
        {"id": "p-ok", "name": "Good row", "updatedAt": "2026-12-13T21:00:00.000Z"},
        {"id": "", "name": "Blank id"},
        {"id": "p-noname", "name": "  "},
        {"id": "p-noupdate", "name": "No stamp"}
    ]"#
    .to_string();
    let adopted = d
        .apply_projects_page_data_native(&json, NOW_MS)
        .expect("the array itself parses");
    assert_eq!(
        adopted, 2,
        "a row without an id, a blank id, and a blank name never render"
    );
    let s = state(&mut d);
    let projects = s["projects"].as_array().unwrap();
    assert_eq!(projects.len(), 2);
    assert_eq!(projects[0]["id"], "p-ok");
    assert_eq!(
        projects[1]["updatedStamp"], "",
        "a row without updatedAt publishes an empty stamp"
    );
}

#[test]
fn projects_page_data_rejects_malformed_envelopes() {
    let mut d = desktop();
    assert!(d
        .apply_projects_page_data_native("{ not json", NOW_MS)
        .is_err());
    assert!(d
        .apply_projects_page_data_native(r#"{"projects": []}"#, NOW_MS)
        .is_err());
    let s = state(&mut d);
    assert!(
        s["projects"].as_array().unwrap().is_empty(),
        "a rejected envelope adopts nothing"
    );
}

#[test]
fn projects_page_data_adopting_an_empty_list_clears_the_rows() {
    let mut d = desktop();
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("the first scan adopts");
    let adopted = d
        .apply_projects_page_data_native("[]", NOW_MS)
        .expect("an empty scan is a valid scan");
    assert_eq!(adopted, 0);
    let s = state(&mut d);
    assert!(
        s["projects"].as_array().unwrap().is_empty(),
        "the fresh scan is the new truth: a deleted project leaves the list"
    );
}

#[test]
fn projects_page_data_leaves_the_at_rest_frame_untouched() {
    // Projects slice 1: adopting the scanned rows is a DATA-layer change —
    // until the projects surface paints, the at-rest frame must stay
    // byte-identical on both frames (the same invariant the sessions and
    // tags data layers pin).
    for frame in ["mobile", "desktop"] {
        let mut ix = AppInteractions::new_native(frame).expect("frame builds");
        register_test_font(&mut ix);
        let base = if frame == "mobile" {
            mapped_mobile_base()
        } else {
            mapped_desktop_base()
        };
        let before: Vec<Value> = serde_json::from_str::<Value>(&base).unwrap()["frame"]["nodes"]
            .as_array()
            .unwrap()
            .clone();
        ix.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
            .expect("the scanned rows adopt");
        let composed_frame = ix.compose(base.clone()).expect("compose at rest");
        let after = composed_nodes(&composed_frame);
        assert_eq!(
            after.len(),
            before.len(),
            "{frame}: no overlays and no surgery at rest with projects data present"
        );
        assert_eq!(ix.overlay_nodes_json(), "[]");
        for (composed, base) in after.iter().zip(before.iter()) {
            assert_eq!(
                &canonical_node(composed),
                &canonical_node(base),
                "{frame}: every at-rest node is the base node unchanged"
            );
        }
    }
}

// ── Projects slice 1: the projects screen navigation ────────────────────────
// React's Projects surface is a first-class destination (the sidebar nav's
// Projects item → /projects); in the one-app shell the same destination hangs
// off the home-pill destinations menu's existing Projects option (both
// frames), the shell's Home returns from it, and a new session navigates back
// into the chat. The screen is state first: the published ui_state carries
// `screen` ("chat" | "projects"), the rows ride the data layer, the paint
// follows.

/// Dispatch one home-pill menu option tap by label (the tags slice's own
/// helper keeps its name; this one stays projects-scoped).
fn menu_tap(ix: &mut AppInteractions, control: &str, label: &str) -> String {
    tap(ix, control);
    let options = state(ix)["menuOptions"].as_array().unwrap().clone();
    let option = options
        .iter()
        .find(|o| o["label"] == label)
        .unwrap_or_else(|| panic!("the {label} option exists in the {control} menu"))
        .clone();
    ix.tap(
        option["x"].as_f64().unwrap() + option["width"].as_f64().unwrap() / 2.0,
        option["y"].as_f64().unwrap() + option["height"].as_f64().unwrap() / 2.0,
    )
    .last_action()
}

#[test]
fn projects_slice_starts_on_the_chat_screen() {
    let mut d = desktop();
    register_test_font(&mut d);
    assert_eq!(state(&mut d)["screen"], "chat");
    let mut m = mobile();
    register_test_font(&mut m);
    assert_eq!(state(&mut m)["screen"], "chat");
}

#[test]
fn the_home_pill_reaches_the_projects_surface() {
    let mut d = desktop();
    register_test_font(&mut d);
    assert_eq!(
        menu_tap(&mut d, "home-pill", "Projects"),
        "menu-select:home-pill:Projects"
    );
    let s = state(&mut d);
    assert_eq!(
        s["screen"], "projects",
        "the Projects destination opens the projects screen"
    );
    // The screen carries the adopted rows with it.
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("the scanned rows adopt");
    let s = state(&mut d);
    assert_eq!(s["screen"], "projects");
    assert_eq!(s["projects"].as_array().unwrap().len(), 2);
}

#[test]
fn the_projects_screen_is_reachable_on_mobile_too() {
    let mut m = mobile();
    register_test_font(&mut m);
    menu_tap(&mut m, "home-pill", "Projects");
    assert_eq!(
        state(&mut m)["screen"],
        "projects",
        "the destination exists on both frames (state-only paint on mobile, like sessions)"
    );
}

#[test]
fn home_returns_from_the_projects_screen_to_the_chat() {
    let mut d = desktop();
    register_test_font(&mut d);
    menu_tap(&mut d, "home-pill", "Projects");
    assert_eq!(state(&mut d)["screen"], "projects");
    assert_eq!(
        menu_tap(&mut d, "home-pill", "Home"),
        "menu-select:home-pill:Home"
    );
    assert_eq!(
        state(&mut d)["screen"],
        "chat",
        "the shell's Home is the way back"
    );
}

#[test]
fn a_new_session_leaves_the_projects_screen() {
    // React parity: starting a new chat navigates back into the chat
    // surface, wherever the viewer was.
    let mut d = desktop();
    register_test_font(&mut d);
    menu_tap(&mut d, "home-pill", "Projects");
    assert_eq!(state(&mut d)["screen"], "projects");
    assert_eq!(tap(&mut d, "new-session"), "select:new-session");
    assert_eq!(state(&mut d)["screen"], "chat");
}

// ── Projects slice 1: the projects list paints through the compiled rows ────
// The same compiled sidebar row donors the sessions and tags rows render
// through carry the projects list: the region's label weaves "Projects", each
// project paints its name in the title slot and its relative updated stamp in
// the stamp slot (the React table's Name and Last-updated columns). Mobile
// stays state-only (no compiled list region). Paint exists only while the
// projects surface owns its region — the at-rest and chat frames are never
// touched.

#[test]
fn the_projects_screen_paints_the_scanned_rows_through_the_compiled_rows() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("adopt");
    menu_tap(&mut d, "home-pill", "Projects");

    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    assert!(
        texts.iter().filter(|t| **t == "Projects").count() == 1,
        "the region label reads Projects while the projects screen owns it: {texts:?}"
    );
    assert!(
        !texts.iter().any(|t| t == "Past sessions"),
        "the sessions label yields with its rows: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Reservoir retrofit"),
        "the scanned rows paint: {texts:?}"
    );
    assert!(texts.iter().any(|t| t == "Seismic survey 2026"));
    // The stamp slots carry the relative updated stamps.
    let stamps: Vec<&String> = texts.iter().filter(|t| *t == "6m" || *t == "6h").collect();
    assert_eq!(
        stamps.len(),
        2,
        "both rows paint their relative updated stamps: {texts:?}"
    );

    // Home restores the compiled region untouched.
    menu_tap(&mut d, "home-pill", "Home");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "Past sessions"),
        "the compiled label returns with its rows: {texts:?}"
    );
    assert!(
        !texts.iter().any(|t| t == "Projects"),
        "the projects paint leaves with its screen"
    );
}

#[test]
fn the_projects_screen_owns_nothing_without_data_or_off_desktop() {
    // The region is owned only while the projects screen is open AND rows
    // are loaded (desktop). An empty scan owns nothing; the chat frame
    // keeps its sessions; mobile stays state-only.
    let mut d = desktop();
    register_test_font(&mut d);
    let base = mapped_desktop_base();
    let at_rest: Vec<Value> = serde_json::from_str::<Value>(&base).unwrap()["frame"]["nodes"]
        .as_array()
        .unwrap()
        .clone();

    // Open with no data: the hero owns the main column (the React empty
    // state shows immediately; the scan swaps it for rows when it lands)
    // plus the pill's own tap-feedback ring.
    menu_tap(&mut d, "home-pill", "Projects");
    let nodes = composed(&mut d, &base);
    // The welcome headline is REPLACED by the hero's headline (the same
    // donor, the same weave the greeting rides): base - welcome + ring +
    // hero headline + button + button label.
    assert_eq!(
        nodes.len(),
        at_rest.len() - 1 + 4,
        "the hero (headline + React's button) plus the pill's tap ring"
    );
    let texts = node_texts(&nodes);
    assert!(
        !texts.iter().any(|t| t == "Seismic survey 2026"),
        "no scanned project content paints without rows: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Past sessions"),
        "the compiled label stands while the hero owns the main column"
    );

    // An empty scan adopts (a valid scan) — the hero stands.
    d.apply_projects_page_data_native("[]", NOW_MS)
        .expect("an empty scan is a valid scan");
    let nodes = composed(&mut d, &base);
    assert_eq!(nodes.len(), at_rest.len() - 1 + 4);
    let texts = node_texts(&nodes);
    assert!(
        texts.iter().any(|t| t == "Projects") && texts.iter().any(|t| t == "New project"),
        "the hero paints over the empty scan: {texts:?}"
    );
    // The CTA is React's own button: a teal-500 fill (React's --primary,
    // sRGB 105,154,137) under the white label — the visual-first rule.
    let button = nodes
        .iter()
        .find(|n| {
            n["type"] == "rounded_rect"
                && n["color_rgba"]
                    .as_array()
                    .map(|c| c[..3] == [105, 154, 137])
                    .unwrap_or(false)
        })
        .expect("the hero CTA paints React's primary fill");
    assert_eq!(button["height"], 32.0, "the button is React's h-8");
    assert_eq!(button["radius"], 8.0, "the button is React's rounded-md");

    // The chat surface with rows loaded keeps the sessions paint.
    d.apply_agent_list(v0_agent_list(), NOW_MS).expect("adopt");
    menu_tap(&mut d, "home-pill", "Home");
    let texts = node_texts(&composed(&mut d, &base));
    assert!(
        texts.iter().any(|t| t == "Draft the quarterly report"),
        "the sessions rows render through the region on chat: {texts:?}"
    );

    // Mobile: the destination exists, the paint never does.
    let mut m = mobile();
    register_test_font(&mut m);
    m.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("adopt");
    menu_tap(&mut m, "home-pill", "Projects");
    let mbase = mapped_mobile_base();
    let before: Vec<Value> = serde_json::from_str::<Value>(&mbase).unwrap()["frame"]["nodes"]
        .as_array()
        .unwrap()
        .clone();
    let after = composed(&mut m, &mbase);
    assert_eq!(
        after.len(),
        before.len() + 1,
        "mobile stays state-only with projects data present (the pill's tap ring alone)"
    );
    assert_eq!(m.overlay_nodes_json().matches("rounded_rect").count(), 1);
    let texts = node_texts(&after);
    assert!(
        !texts
            .iter()
            .any(|t| t == "Reservoir retrofit" || *t == "Seismic survey 2026" || *t == "Projects"),
        "no project content paints on the mobile compile: {texts:?}"
    );
}

// ── Projects slice 1: the project row tap publishes its selection ───────────
// The projects screen's rows answer taps the way the sessions rows do: the
// tapped row publishes its selection (index + the project's id) — the
// affordance the detail surface hangs off.

#[test]
fn a_project_row_tap_publishes_the_selected_project() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("adopt");
    menu_tap(&mut d, "home-pill", "Projects");

    // The rows control's first row slot (the compiled region's geometry).
    let rect = d
        .control_rect("past-rows".to_string())
        .expect("the rows control exists on desktop");
    let (x, y, _w, _h) = (rect[0], rect[1], rect[2], rect[3]);
    let outcome = d.tap(x + 40.0, y + 10.0);
    assert_eq!(outcome.last_action(), "select-project-row:0");
    let s = state(&mut d);
    assert_eq!(s["selection"]["project-row"], 0);
    assert_eq!(
        s["selectedProjectId"], "p-1",
        "the selection carries the project's id, not just the slot"
    );

    // The second row selects its own project.
    let row_pitch = 29.0;
    let outcome = d.tap(x + 40.0, y + 10.0 + row_pitch);
    assert_eq!(outcome.last_action(), "select-project-row:1");
    assert_eq!(state(&mut d)["selectedProjectId"], "p-2");
}

#[test]
fn a_project_row_tap_beyond_the_rows_is_dead() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("adopt");
    menu_tap(&mut d, "home-pill", "Projects");
    let rect = d.control_rect("past-rows".to_string()).unwrap();
    // Two rows loaded: the create affordance owns the third slot (the
    // tags list's own idiom), so the fourth slot (and beyond) is dead.
    // The control hit itself still reports executed=1 (the shell's
    // re-present contract) — but it selects nothing and changes no action.
    let before = state(&mut d)["lastAction"].clone();
    let outcome = d.tap(rect[0] + 40.0, rect[1] + 10.0 + 3.0 * 29.0);
    let s = state(&mut d);
    assert_eq!(
        s["lastAction"], before,
        "a slot beyond the loaded rows does nothing"
    );
    assert!(s["selectedProjectId"].is_null());
    let _ = outcome;
}

#[test]
fn the_sessions_rows_stay_dead_while_the_projects_screen_owns_the_region() {
    // The region's truth follows its owner: with the projects screen open
    // the compiled region answers PROJECT taps, never session ones — a
    // long-press opens no session row menu over projects rows.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS).expect("adopt");
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("adopt");
    menu_tap(&mut d, "home-pill", "Projects");
    let rect = d.control_rect("past-rows".to_string()).unwrap();
    let (x, y) = (rect[0] + 40.0, rect[1] + 10.0);
    let outcome = d.row_menu(x, y);
    assert_eq!(
        outcome.executed(),
        0,
        "no session row menu over the projects region"
    );
    // And the tap itself selects the project, not the session.
    let outcome = d.tap(x, y);
    assert_eq!(outcome.last_action(), "select-project-row:0");
    assert_eq!(state(&mut d)["selectedProjectId"], "p-1");
}

// ── Projects slice 1: the project detail data layer ─────────────────────────
// The bridge's getProjectSessions(projectId) output ({allSessions, sessions} —
// the project provider's own load) rides into the wasm state; the detail
// screen opens when its data lands (the same data-driven transition the tag
// detail rides). The painted rows come from allSessions when the shape
// carries it (React's default tab when project sharing is enabled), else
// sessions; each session paints its title (the React card's "Untitled
// conversation" fallback) and its relative updated stamp.

fn project_detail_data() -> String {
    r#"{
        "allSessions": [
            {"id": "s-1", "title": "Dam instrument readings",
             "createdAt": "2026-12-12T10:00:00.000Z",
             "updatedAt": "2026-12-14T03:10:00.000Z",
             "user": {"id": "u-1", "name": "Alec", "email": "alec@nomic.ai", "image": null}},
            {"id": "s-2", "title": null,
             "createdAt": "2026-12-13T10:00:00.000Z",
             "updatedAt": "2026-12-14T02:00:00.000Z",
             "user": {"id": "u-2", "name": "Andriy", "email": "andriy@nomic.ai", "image": null}}
        ],
        "sessions": [
            {"id": "s-1", "title": "Dam instrument readings",
             "createdAt": "2026-12-12T10:00:00.000Z",
             "updatedAt": "2026-12-14T03:10:00.000Z",
             "user": {"id": "u-1", "name": "Alec", "email": "alec@nomic.ai", "image": null}}
        ]
    }"#
    .to_string()
}

#[test]
fn project_detail_adopts_and_opens_the_detail_screen() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("the list adopts");
    menu_tap(&mut d, "home-pill", "Projects");
    let rect = d.control_rect("past-rows".to_string()).unwrap();
    d.tap(rect[0] + 40.0, rect[1] + 10.0);
    assert_eq!(state(&mut d)["screen"], "projects");

    let adopted = d
        .apply_project_detail_native(&project_detail_data(), NOW_MS)
        .expect("the detail adopts");
    assert_eq!(adopted, 2, "the painted source's rows adopt");
    let s = state(&mut d);
    assert_eq!(
        s["screen"], "project-detail",
        "the detail screen opens when its data lands"
    );
    let detail = &s["projectDetail"];
    assert_eq!(
        detail["id"], "p-1",
        "the detail carries the selected project"
    );
    let sessions = detail["sessions"].as_array().expect("the detail sessions");
    assert_eq!(sessions.len(), 2);
    assert_eq!(sessions[0]["id"], "s-1");
    assert_eq!(sessions[0]["title"], "Dam instrument readings");
    assert_eq!(
        sessions[1]["title"], "Untitled conversation",
        "the React card's fallback carries untitled chats"
    );
    assert_eq!(sessions[0]["updatedStamp"], "10m");
    assert_eq!(
        sessions[1]["updatedStamp"], "1h",
        "02:00 against 03:20 reads 1h"
    );
}

#[test]
fn project_detail_paints_from_all_sessions_when_the_shape_carries_it() {
    // allSessions is the React default tab when project sharing is on; the
    // sessions key stays the fallback for shapes without it.
    let mut d = desktop();
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("the list adopts");
    menu_tap(&mut d, "home-pill", "Projects");
    let rect = d.control_rect("past-rows".to_string()).unwrap();
    d.tap(rect[0] + 40.0, rect[1] + 10.0);
    d.apply_project_detail_native(&project_detail_data(), NOW_MS)
        .expect("adopt");
    let s = state(&mut d);
    assert_eq!(
        s["projectDetail"]["sessions"].as_array().unwrap().len(),
        2,
        "the all-sessions source (2 rows) paints, not the mine scope (1 row)"
    );

    let mine_only = r#"{"sessions": [{"id": "s-9", "title": "Only mine",
        "updatedAt": "2026-12-14T03:00:00.000Z"}]}"#
        .to_string();
    let mut d2 = desktop();
    d2.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("the list adopts");
    menu_tap(&mut d2, "home-pill", "Projects");
    let rect = d2.control_rect("past-rows".to_string()).unwrap();
    d2.tap(rect[0] + 40.0, rect[1] + 10.0);
    d2.apply_project_detail_native(&mine_only, NOW_MS)
        .expect("adopt");
    let s = state(&mut d2);
    let sessions = s["projectDetail"]["sessions"].as_array().unwrap();
    assert_eq!(sessions.len(), 1);
    assert_eq!(sessions[0]["title"], "Only mine");
}

#[test]
fn project_detail_skips_unrenderable_sessions_and_keeps_the_rest() {
    let mut d = desktop();
    let json = r#"{
        "allSessions": [
            {"title": "No id", "updatedAt": "2026-12-14T03:00:00.000Z"},
            {"id": "s-ok", "title": "Good row", "updatedAt": "2026-12-14T03:00:00.000Z"},
            {"id": "", "title": "Blank id"},
            {"id": "s-nostamp", "title": "No stamp"}
        ]
    }"#
    .to_string();
    let adopted = d
        .apply_project_detail_native(&json, NOW_MS)
        .expect("the shape itself parses");
    assert_eq!(
        adopted, 2,
        "a session without an id, and a blank id, never render"
    );
    let s = state(&mut d);
    let sessions = s["projectDetail"]["sessions"].as_array().unwrap();
    assert_eq!(sessions.len(), 2);
    assert_eq!(sessions[0]["id"], "s-ok");
    assert_eq!(
        sessions[1]["updatedStamp"], "",
        "a session without updatedAt publishes an empty stamp"
    );
}

#[test]
fn project_detail_rejects_malformed_envelopes() {
    let mut d = desktop();
    assert!(d.apply_project_detail_native("{ not json", NOW_MS).is_err());
    assert!(
        d.apply_project_detail_native(r#"{"allSessions": "nope"}"#, NOW_MS)
            .is_err(),
        "neither key an array rejects"
    );
    assert!(
        d.apply_project_detail_native(r#"{}"#, NOW_MS).is_err(),
        "neither key present rejects"
    );
    let s = state(&mut d);
    assert!(
        s["projectDetail"].is_null(),
        "a rejected envelope adopts nothing"
    );
}

#[test]
fn a_fresh_list_scan_clears_a_stale_selection_and_detail() {
    // The list is the truth: a fresh scan that drops the selected project
    // clears the selection and closes the detail (the tags selection's own
    // rule).
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("the list adopts");
    menu_tap(&mut d, "home-pill", "Projects");
    let rect = d.control_rect("past-rows".to_string()).unwrap();
    d.tap(rect[0] + 40.0, rect[1] + 10.0);
    d.apply_project_detail_native(&project_detail_data(), NOW_MS)
        .expect("the detail adopts");
    assert_eq!(state(&mut d)["screen"], "project-detail");

    // A fresh scan without p-1: the selection and the detail drop.
    let fresh = r#"[{"id": "p-2", "name": "Seismic survey 2026",
        "updatedAt": "2026-12-13T21:00:00.000Z"}]"#
        .to_string();
    d.apply_projects_page_data_native(&fresh, NOW_MS)
        .expect("the fresh scan adopts");
    let s = state(&mut d);
    assert!(
        s["selectedProjectId"].is_null(),
        "the dropped project deselects"
    );
    assert!(s["projectDetail"].is_null(), "the detail closes with it");
    assert_eq!(
        s["screen"], "projects",
        "the shell falls back to the projects list, not the chat"
    );
}

#[test]
fn home_leaves_the_detail_for_the_chat() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("the list adopts");
    menu_tap(&mut d, "home-pill", "Projects");
    let rect = d.control_rect("past-rows".to_string()).unwrap();
    d.tap(rect[0] + 40.0, rect[1] + 10.0);
    d.apply_project_detail_native(&project_detail_data(), NOW_MS)
        .expect("adopt");
    assert_eq!(state(&mut d)["screen"], "project-detail");
    menu_tap(&mut d, "home-pill", "Home");
    assert_eq!(
        state(&mut d)["screen"],
        "chat",
        "Home is the way back to the chat surface from anywhere"
    );
}

// ── Projects slice 1: the detail screen paints ───────────────────────────────
// The region label weaves the project's own name (from the scanned list —
// the same weave the greeting rides), and the project's sessions render
// through the row donors (title in the title slot, the relative updated
// stamp in the stamp slot — the React card's own fields). An empty project
// paints React's empty-state copy in the region. Mobile stays state-only.

fn open_project_detail() -> (AppInteractions, String) {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("the list adopts");
    menu_tap(&mut d, "home-pill", "Projects");
    let rect = d.control_rect("past-rows".to_string()).unwrap();
    d.tap(rect[0] + 40.0, rect[1] + 10.0);
    d.apply_project_detail_native(&project_detail_data(), NOW_MS)
        .expect("the detail adopts");
    (d, mapped_desktop_base())
}

#[test]
fn the_project_detail_paints_the_project_and_its_sessions() {
    let (mut d, base) = open_project_detail();
    let texts = node_texts(&composed(&mut d, &base));
    assert!(
        texts.iter().filter(|t| **t == "Reservoir retrofit").count() == 1,
        "the region label weaves the project's own name: {texts:?}"
    );
    assert!(
        !texts.iter().any(|t| t == "Past sessions"),
        "the sessions label yields with its rows: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Dam instrument readings"),
        "the project's sessions paint: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Untitled conversation"),
        "untitled chats carry the React fallback: {texts:?}"
    );
    let stamps: Vec<&String> = texts.iter().filter(|t| *t == "10m" || *t == "1h").collect();
    assert_eq!(
        stamps.len(),
        2,
        "both sessions paint their stamps: {texts:?}"
    );

    // Home restores the compiled region untouched.
    menu_tap(&mut d, "home-pill", "Home");
    let texts = node_texts(&composed(&mut d, &base));
    assert!(
        texts.iter().any(|t| t == "Past sessions"),
        "the compiled label returns: {texts:?}"
    );
    assert!(
        !texts.iter().any(|t| t == "Dam instrument readings"),
        "the detail paint leaves with its screen"
    );
}

#[test]
fn the_project_detail_paints_reacts_empty_state_when_the_project_has_no_sessions() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("the list adopts");
    menu_tap(&mut d, "home-pill", "Projects");
    let rect = d.control_rect("past-rows".to_string()).unwrap();
    d.tap(rect[0] + 40.0, rect[1] + 10.0);
    d.apply_project_detail_native(r#"{"allSessions": [], "sessions": []}"#, NOW_MS)
        .expect("an empty project is a valid project");
    assert_eq!(state(&mut d)["screen"], "project-detail");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "Reservoir retrofit"),
        "the region label still weaves the project's name: {texts:?}"
    );
    assert!(
        texts
            .iter()
            .any(|t| t == "No sessions in this project yet."),
        "the all-sessions tab's empty copy paints in the region: {texts:?}"
    );
}

#[test]
fn the_project_detail_empty_copy_follows_the_painted_source() {
    // A shape without allSessions paints from the mine scope, and its
    // empty copy is React's own for that tab.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("the list adopts");
    menu_tap(&mut d, "home-pill", "Projects");
    let rect = d.control_rect("past-rows".to_string()).unwrap();
    d.tap(rect[0] + 40.0, rect[1] + 10.0);
    d.apply_project_detail_native(r#"{"sessions": []}"#, NOW_MS)
        .expect("an empty mine scope is a valid scope");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts
            .iter()
            .any(|t| t == "No sessions yet. Start a conversation to get started."),
        "the mine tab's empty copy paints in the region: {texts:?}"
    );
}

#[test]
fn the_project_detail_leaves_the_at_rest_frame_untouched() {
    // Adopting a detail while the chat surface is active is a DATA-layer
    // change only — the at-rest frame stays byte-identical (the same
    // invariant every data layer pins).
    let mut d = desktop();
    register_test_font(&mut d);
    let base = mapped_desktop_base();
    let before: Vec<Value> = serde_json::from_str::<Value>(&base).unwrap()["frame"]["nodes"]
        .as_array()
        .unwrap()
        .clone();
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("the list adopts");
    d.apply_project_detail_native(&project_detail_data(), NOW_MS)
        .expect("the detail adopts");
    let composed_frame = d.compose(base.clone()).expect("compose at rest");
    let after = composed_nodes(&composed_frame);
    assert_eq!(
        after.len(),
        before.len(),
        "no overlays and no surgery at rest"
    );
    assert_eq!(d.overlay_nodes_json(), "[]");
    for (composed, base) in after.iter().zip(before.iter()) {
        assert_eq!(&canonical_node(composed), &canonical_node(base));
    }
}

#[test]
fn the_project_detail_stays_state_only_on_mobile() {
    let mut m = mobile();
    register_test_font(&mut m);
    m.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("the list adopts");
    menu_tap(&mut m, "home-pill", "Projects");
    let rect = m.control_rect("past-rows".to_string());
    assert!(
        rect.is_none(),
        "mobile has no rows control: the detail opens state-only"
    );
    m.apply_project_detail_native(&project_detail_data(), NOW_MS)
        .expect("the detail adopts");
    assert_eq!(
        state(&mut m)["screen"],
        "project-detail",
        "the screen state rides on both frames"
    );
    let mbase = mapped_mobile_base();
    let before: Vec<Value> = serde_json::from_str::<Value>(&mbase).unwrap()["frame"]["nodes"]
        .as_array()
        .unwrap()
        .clone();
    let after = composed(&mut m, &mbase);
    assert_eq!(
        after.len(),
        before.len() + 1,
        "mobile paints nothing but the pill's tap ring"
    );
    let texts = node_texts(&after);
    assert!(
        !texts
            .iter()
            .any(|t| t == "Dam instrument readings" || *t == "Reservoir retrofit"),
        "no detail content paints on the mobile compile: {texts:?}"
    );
}

// ── Projects slice 1: the create-project affordance + the name capture ──────
// The React list header carries a "New project" button (plus icon) and the
// empty state carries the same CTA; the create wizard's first field is the
// name. The shell mirrors the affordance as a "+ New project" row trailing
// the projects rows (the tags list's own idiom), and the name capture is an
// input context like the inline rename: the composer owns the keystrokes
// while it is open, Enter commits (an empty draft cancels), a tap away
// cancels, and the committed name publishes once for the bridge.

#[test]
fn the_projects_list_offers_the_new_project_affordance_where_react_puts_it() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("adopt");
    menu_tap(&mut d, "home-pill", "Projects");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "+ New project"),
        "the create affordance paints as the trailing row: {texts:?}"
    );

    // Tapping the create row (the slot after the last project) emits the
    // intent — and opens the name capture.
    let rect = d.control_rect("past-rows".to_string()).unwrap();
    let create_y = rect[1] + 10.0 + 2.0 * 29.0;
    let outcome = d.tap(rect[0] + 40.0, create_y);
    assert_eq!(outcome.last_action(), "project-create-intent");
    let s = state(&mut d);
    assert_eq!(s["selection"]["project-create"], true);
    assert_eq!(
        s["projectCreate"]["draft"], "",
        "the capture opens with the intent"
    );
    assert_eq!(
        s["focus"], "project-create",
        "the capture is its own input context"
    );
    assert!(
        s["selectedProjectId"].is_null(),
        "the create intent is not a project selection"
    );

    // A dead slot beyond the affordance is a no-op for the REGION — and
    // with the capture open, any tap (this one included) cancels the
    // capture first and swallows itself.
    let outcome = d.tap(rect[0] + 40.0, rect[1] + 10.0 + 4.0 * 29.0);
    assert_eq!(
        outcome.last_action(),
        "project-create-cancel",
        "the abandoned capture cancels; the dead slot itself did nothing"
    );
    assert!(state(&mut d)["projectCreate"].is_null());
}

#[test]
fn the_project_create_capture_commits_a_name() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("adopt");
    menu_tap(&mut d, "home-pill", "Projects");
    let rect = d.control_rect("past-rows".to_string()).unwrap();
    d.tap(rect[0] + 40.0, rect[1] + 10.0 + 2.0 * 29.0);
    assert_eq!(state(&mut d)["focus"], "project-create");

    // The draft rides the same keystroke lane as the composer.
    d.insert_text("Waterline ".to_string());
    d.insert_text("retrofit".to_string());
    let s = state(&mut d);
    assert_eq!(s["projectCreate"]["draft"], "Waterline retrofit");
    assert!(
        s["text"].as_str().unwrap().is_empty(),
        "the composer draft stays untouched while the capture owns the keystrokes"
    );

    let outcome = d.submit();
    assert_eq!(outcome.last_action(), "project-create-commit");
    let s = state(&mut d);
    assert_eq!(
        s["projectCreateCommitted"], "Waterline retrofit",
        "the committed name publishes once for the bridge"
    );
    assert!(s["projectCreate"].is_null(), "the capture closes on commit");
    assert!(
        s["focus"].is_null(),
        "the capture's commit does not focus the composer"
    );

    // The commit observable is one-shot: the next submit consumes it and
    // sends nothing (the composer is empty).
    let outcome = d.submit();
    assert_eq!(
        outcome.last_action(),
        "submit-blocked-empty",
        "the consumed commit never sends a chat message"
    );
    assert!(state(&mut d)["projectCreateCommitted"].is_null());
}

#[test]
fn an_empty_project_create_commit_cancels() {
    // A blank name never commits — the rename's own rule.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("adopt");
    menu_tap(&mut d, "home-pill", "Projects");
    let rect = d.control_rect("past-rows".to_string()).unwrap();
    d.tap(rect[0] + 40.0, rect[1] + 10.0 + 2.0 * 29.0);
    let outcome = d.submit();
    assert_eq!(outcome.last_action(), "project-create-cancel");
    let s = state(&mut d);
    assert!(s["projectCreate"].is_null());
    assert!(s["projectCreateCommitted"].is_null());
}

#[test]
fn cancel_project_create_is_a_clean_noop_without_a_capture() {
    let mut d = desktop();
    let outcome = d.cancel_project_create();
    assert_eq!(outcome.executed(), 0, "nothing to cancel executes nothing");
}

#[test]
fn the_create_affordance_lives_on_the_projects_list_only() {
    // The detail screen owns the region while it is open: no create
    // affordance paints over it, and its rows answer session taps.
    let (mut d, base) = open_project_detail();
    let texts = node_texts(&composed(&mut d, &base));
    assert!(
        !texts.iter().any(|t| t == "+ New project"),
        "the detail screen carries no create affordance: {texts:?}"
    );
}

// ── Projects slice 2: a project's session opens from the detail ─────────────
// React's project detail opens a chat at /projects/{id}/assistant/{id}: the
// session card IS the affordance. The shell mirrors it on the compiled
// region: a detail row tap publishes the session selection and returns to
// the chat surface (the shell's session view), where the bridge's existing
// open-session flow paints the transcript and streams the watch. The
// session-id selection self-clears when the detail re-adopts fresh data.

#[test]
fn a_project_session_row_tap_publishes_the_session_and_returns_to_chat() {
    let (mut d, _base) = open_project_detail();

    // The rows control's first row slot (the compiled region's geometry).
    let rect = d.control_rect("past-rows".to_string()).unwrap();
    let outcome = d.tap(rect[0] + 40.0, rect[1] + 10.0);
    assert_eq!(outcome.last_action(), "select-project-session:0");
    let s = state(&mut d);
    assert_eq!(s["selection"]["project-session-row"], 0);
    assert_eq!(
        s["selectedProjectSessionId"], "s-1",
        "the selection carries the session's id for the bridge's open flow"
    );
    assert_eq!(
        s["screen"], "chat",
        "opening a project session returns to the chat surface (the session view)"
    );
    assert!(
        s["projectDetail"].is_null(),
        "the detail sub-screen closes — the shell keeps one active surface, like every other navigation"
    );
}

#[test]
fn a_project_session_row_tap_beyond_the_rows_is_dead() {
    let (mut d, _base) = open_project_detail();
    let rect = d.control_rect("past-rows".to_string()).unwrap();
    let before = state(&mut d)["lastAction"].clone();
    d.tap(rect[0] + 40.0, rect[1] + 10.0 + 3.0 * 29.0);
    let s = state(&mut d);
    assert_eq!(
        s["lastAction"], before,
        "a slot beyond the loaded sessions does nothing"
    );
    assert!(s["selectedProjectSessionId"].is_null());
}

#[test]
fn a_fresh_detail_adoption_clears_a_stale_session_selection() {
    let (mut d, _base) = open_project_detail();
    let rect = d.control_rect("past-rows".to_string()).unwrap();
    d.tap(rect[0] + 40.0, rect[1] + 10.0);
    assert_eq!(state(&mut d)["selectedProjectSessionId"], "s-1");

    // The fresh detail is the new truth: the re-adopt clears the session
    // selection (and stays on the detail screen).
    d.apply_project_detail_native(&project_detail_data(), NOW_MS)
        .expect("the re-adopt lands");
    let s = state(&mut d);
    assert!(
        s["selectedProjectSessionId"].is_null(),
        "the stale session selection drops with the fresh detail"
    );
    assert_eq!(s["screen"], "project-detail");
}

#[test]
fn the_projects_list_stays_dead_to_session_selections() {
    // Only the DETAIL's rows open sessions; the projects list's rows
    // select projects (their own contract) and never a session id.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("adopt");
    menu_tap(&mut d, "home-pill", "Projects");
    let rect = d.control_rect("past-rows".to_string()).unwrap();
    let outcome = d.tap(rect[0] + 40.0, rect[1] + 10.0);
    assert_eq!(outcome.last_action(), "select-project-row:0");
    let s = state(&mut d);
    assert!(s["selectedProjectSessionId"].is_null());
    assert_eq!(s["screen"], "projects");
}

// ── Projects slice 3: the empty-projects hero ────────────────────────────────
// React's /projects with no projects renders a centered hero in the main
// column: the "Projects" headline, the description line, and the "New
// project" CTA. The shell paints the hero only while the projects screen
// owns the main column with an empty scan — the headline weaves through the
// compiled welcome donor's own style (the main column's compiled headline;
// the same weave the greeting rides), and the CTA rides the row donors'
// title style. The sidebar keeps its compiled rows the whole time.

#[test]
fn the_empty_projects_screen_paints_the_hero_in_the_main_column() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_projects_page_data_native("[]", NOW_MS)
        .expect("an empty scan is a valid scan");
    menu_tap(&mut d, "home-pill", "Projects");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "Projects"),
        "the hero's headline paints in the main column: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "New project"),
        "the hero's CTA paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Past sessions"),
        "the sidebar keeps its compiled rows while the hero owns the main column: {texts:?}"
    );

    // The hero's CTA opens the create capture (the same intent the list's
    // trailing affordance opens) — React's hero CTA is the button.
    let (cta_x, cta_y) = d
        .control_rect("projects-hero-cta".to_string())
        .map(|r| (r[0] + r[2] / 2.0, r[1] + r[3] / 2.0))
        .expect("the hero CTA is an active control while the hero paints");
    let outcome = d.tap(cta_x, cta_y);
    assert_eq!(outcome.last_action(), "project-create-intent");
    let s = state(&mut d);
    assert_eq!(s["focus"], "project-create");

    d.insert_text("Hero project".to_string());
    let outcome = d.submit();
    assert_eq!(outcome.last_action(), "project-create-commit");
    assert_eq!(state(&mut d)["projectCreateCommitted"], "Hero project");

    // Mobile carries the same hero (the compiled welcome weave exists on
    // both frames; the CTA rides its own frame's rect).
    let mut m = mobile();
    register_test_font(&mut m);
    m.apply_projects_page_data_native("[]", NOW_MS)
        .expect("an empty scan is a valid scan");
    menu_tap(&mut m, "home-pill", "Projects");
    let texts = node_texts(&composed(&mut m, &mapped_mobile_base()));
    assert!(
        texts.iter().any(|t| t == "Projects"),
        "the hero's headline paints on mobile too: {texts:?}"
    );
    assert!(
        !texts.iter().any(|t| t == "New project"),
        "no CTA paints on mobile: the compiled welcome band (316..356) holds the headline alone (the real mobile hero frame is the follow-up): {texts:?}"
    );
    assert!(
        m.control_rect("projects-hero-cta".to_string()).is_none(),
        "mobile carries no hero CTA control"
    );
}

#[test]
fn the_hero_leaves_when_the_list_has_rows_or_the_screen_closes() {
    let mut d = desktop();
    register_test_font(&mut d);
    let base = mapped_desktop_base();
    let at_rest: Vec<Value> = serde_json::from_str::<Value>(&base).unwrap()["frame"]["nodes"]
        .as_array()
        .unwrap()
        .clone();

    // Empty scan + open: the hero is up.
    d.apply_projects_page_data_native("[]", NOW_MS)
        .expect("adopt");
    menu_tap(&mut d, "home-pill", "Projects");
    let texts = node_texts(&composed(&mut d, &base));
    assert!(texts.iter().any(|t| t == "Projects"));

    // Rows land (a refetch after creation): the hero leaves, the list owns
    // the sidebar region again.
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("the refetch lands");
    let texts = node_texts(&composed(&mut d, &base));
    assert!(
        !texts.iter().any(|t| t == "New project"),
        "the hero's CTA leaves with the empty state: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Reservoir retrofit"),
        "the rows paint through the region: {texts:?}"
    );

    // Home: the welcome headline returns, the hero is gone.
    menu_tap(&mut d, "home-pill", "Home");
    let nodes = composed(&mut d, &base);
    let texts = node_texts(&nodes);
    assert!(
        texts.iter().any(|t| t.starts_with("Welcome fellow")),
        "the compiled welcome returns on chat: {texts:?}"
    );
    assert_eq!(
        nodes.len(),
        at_rest.len() + 1,
        "chat after the projects round-trip paints only the pill's tap ring"
    );
}

// ── Projects slice 4: the list's search input (React's toolbar) ─────────────
// React's /projects renders a always-visible search input above the table
// (the MagnifyingGlass icon, the "Search projects..." placeholder, h-9,
// rounded-md, the 1px --border) that live-filters by name OR project
// number, case-insensitively; an all-filtered-out list shows "No projects
// found."; the query resets when the page unmounts. The shell paints the
// input chrome only while the projects list owns its region (the compiled
// band above the compiled rows), focuses it on tap, and keeps the typed
// query across an outside tap (React keeps the input's value on blur).

#[test]
fn the_projects_list_paints_reacts_search_input_above_the_rows() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("adopt");
    menu_tap(&mut d, "home-pill", "Projects");
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    assert!(
        texts.iter().any(|t| t == "Search projects..."),
        "the input's placeholder paints: {texts:?}"
    );
    // The input chrome: a white rounded rect with the 1px --border
    // (#E1E1E1) at the control's rect.
    let input = d
        .control_rect("projects-search".to_string())
        .expect("the search control exists while the list owns the region");
    let chrome = nodes
        .iter()
        .find(|n| {
            n["type"] == "rounded_rect"
                && n["x"] == input[0]
                && n["y"] == input[1]
                && n["width"] == input[2]
        })
        .expect("the input's chrome paints at the control's rect");
    assert_eq!(chrome["height"], input[3]);
    assert_eq!(
        chrome["stroke_rgba"],
        serde_json::json!([225, 225, 225, 255]),
        "the border is React's --border (#E1E1E1)"
    );

    // At rest the chrome never paints.
    let mut d2 = desktop();
    register_test_font(&mut d2);
    d2.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("adopt");
    let texts = node_texts(&composed(&mut d2, &mapped_desktop_base()));
    assert!(
        !texts.iter().any(|t| t == "Search projects..."),
        "no search chrome at rest: {texts:?}"
    );
}

#[test]
fn the_search_input_focuses_and_filters_live() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("adopt");
    menu_tap(&mut d, "home-pill", "Projects");
    let (sx, sy) = d
        .control_rect("projects-search".to_string())
        .map(|r| (r[0] + r[2] / 2.0, r[1] + r[3] / 2.0))
        .expect("the search control");
    let outcome = d.tap(sx, sy);
    assert_eq!(outcome.last_action(), "projects-search-focus");
    assert_eq!(state(&mut d)["focus"], "projects-search");

    // Typing filters by name, case-insensitively.
    d.insert_text("seis".to_string());
    let s = state(&mut d);
    assert_eq!(s["projectsQuery"], "seis");
    let visible: Vec<&Value> = s["projects"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|p| p["visible"] == true)
        .collect();
    assert_eq!(
        visible.len(),
        1,
        "only the name match stays visible: {:?}",
        visible
            .iter()
            .map(|p| p["name"].clone())
            .collect::<Vec<_>>()
    );
    assert_eq!(visible[0]["name"], "Seismic survey 2026");
    // The paint follows the filter.
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        !texts.iter().any(|t| t == "Reservoir retrofit"),
        "the filtered-out row leaves the region: {texts:?}"
    );

    // The project number matches too (React matches name OR number).
    d.set_text("1042".to_string());
    let s = state(&mut d);
    let visible: Vec<&Value> = s["projects"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|p| p["visible"] == true)
        .collect();
    assert_eq!(visible.len(), 1);
    assert_eq!(visible[0]["id"], "p-1", "1042 matches p-1 by its number");

    // A query that matches nothing paints React's empty-filter copy.
    d.set_text("zzz".to_string());
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "No projects found."),
        "the all-filtered-out copy paints: {texts:?}"
    );
}

#[test]
fn an_outside_tap_keeps_the_query_and_leaving_resets_it() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("adopt");
    menu_tap(&mut d, "home-pill", "Projects");
    let (sx, sy) = d
        .control_rect("projects-search".to_string())
        .map(|r| (r[0] + r[2] / 2.0, r[1] + r[3] / 2.0))
        .unwrap();
    d.tap(sx, sy);
    d.insert_text("reservoir".to_string());
    assert_eq!(state(&mut d)["projectsQuery"], "reservoir");

    // React keeps the input's value on blur; the shell keeps the query.
    d.tap(960.0, 300.0);
    let s = state(&mut d);
    assert!(
        s["focus"].is_null() || s["focus"] == "composer",
        "the input unfocuses on an outside tap"
    );
    assert_eq!(
        s["projectsQuery"], "reservoir",
        "the query persists across the blur (React keeps the input's value)"
    );

    // Leaving the screen resets the query (React unmounts the input).
    menu_tap(&mut d, "home-pill", "Home");
    assert_eq!(
        state(&mut d)["projectsQuery"],
        "",
        "the query resets with the page (React's local state unmounts)"
    );
}

#[test]
fn the_search_lives_on_the_projects_list_only() {
    // The detail screen owns the region while it is open: no search chrome
    // paints over it and the control goes inactive.
    let (mut d, base) = open_project_detail();
    // control_rect reports the baked rect for any known id; the CONTROL's
    // activity is the hit-test surface.
    let rect = d.control_rect("projects-search".to_string()).unwrap();
    assert!(
        d.hit_test(rect[0] + rect[2] / 2.0, rect[1] + rect[3] / 2.0)
            .is_none(),
        "the detail owns the region: the search control is inactive"
    );
    let texts = node_texts(&composed(&mut d, &base));
    assert!(
        !texts.iter().any(|t| t == "Search projects..."),
        "no search chrome over the detail: {texts:?}"
    );
    // And at rest the control is never active either.
    let d2 = desktop();
    let rect2 = d2.control_rect("projects-search".to_string()).unwrap();
    assert!(
        d2.hit_test(rect2[0] + rect2[2] / 2.0, rect2[1] + rect2[3] / 2.0)
            .is_none(),
        "no active search control at rest"
    );
}

// ── Projects slice 5: the created project opens its detail ──────────────────
// React's create wizard redirects to the new project's page when the
// create lands. The shell mirrors it: the bridge creates the project
// (createProject → {id}), refetches the list (the new row is the truth the
// region label reads), then opens the new project's detail by id — the
// same detail surface a row tap opens, driven by data instead of a tap.

#[test]
fn the_created_project_opens_its_detail_by_id() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("the list adopts");
    menu_tap(&mut d, "home-pill", "Projects");
    assert_eq!(state(&mut d)["screen"], "projects");

    // The bridge's post-create sequence: the fresh list adopts first (the
    // created row is in it), then the detail opens by id.
    let fresh = r#"[
        {"id": "p-1", "name": "Reservoir retrofit",
         "updatedAt": "2026-12-14T03:14:00.000Z"},
        {"id": "p-2", "name": "Seismic survey 2026",
         "updatedAt": "2026-12-13T21:00:00.000Z"},
        {"id": "p-new", "name": "Waterline retrofit",
         "updatedAt": "2026-12-14T03:19:00.000Z"}
    ]"#
    .to_string();
    d.apply_projects_page_data_native(&fresh, NOW_MS)
        .expect("the refetch adopts");
    assert!(
        d.open_project_detail("p-new".to_string()),
        "the created project opens by id"
    );
    assert_eq!(state(&mut d)["selectedProjectId"], "p-new");

    let detail = r#"{"allSessions": [], "sessions": []}"#.to_string();
    d.apply_project_detail_native(&detail, NOW_MS)
        .expect("the created project's empty detail adopts");
    assert_eq!(state(&mut d)["screen"], "project-detail");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "Waterline retrofit"),
        "the region label reads the created project's name: {texts:?}"
    );
    assert!(
        texts
            .iter()
            .any(|t| t == "No sessions in this project yet."),
        "the created project's empty copy paints: {texts:?}"
    );
}

#[test]
fn open_project_detail_fails_closed_for_unknown_ids() {
    // An id the list does not carry opens nothing (the shell never
    // invents a project surface for an unknown id).
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("adopt");
    menu_tap(&mut d, "home-pill", "Projects");
    assert!(!d.open_project_detail("p-gone".to_string()));
    assert_eq!(state(&mut d)["screen"], "projects");
    assert!(state(&mut d)["selectedProjectId"].is_null());
}

#[test]
fn a_tapped_row_and_the_created_open_agree_on_the_selection() {
    // The row tap and the post-create open drive the SAME selection —
    // the detail surface's single entry contract.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("adopt");
    menu_tap(&mut d, "home-pill", "Projects");
    let rect = d.control_rect("past-rows".to_string()).unwrap();
    d.tap(rect[0] + 40.0, rect[1] + 10.0);
    assert_eq!(state(&mut d)["selectedProjectId"], "p-1");
    assert!(d.open_project_detail("p-2".to_string()));
    assert_eq!(state(&mut d)["selectedProjectId"], "p-2");
}
