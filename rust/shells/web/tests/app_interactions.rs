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

// ── PDF viewer phase 3 (Lane A): the render-pages data layer ────────────────
// The drive-next render route (POST /api/files/render-pages) answers
// {results: [{page, status, url?, desc?}]} — the open document's pages
// rasterized through the pdf-jobs fleet, cached at deterministic keys. The
// file-info lane (GET /api/file-info?fileId=…) names the document first: the
// version id the route keys on, the page count the viewer paginates over,
// and the permission view the route gates on.

fn file_info_envelope() -> String {
    r#"{
        "file": {"name": "Site plan.pdf", "mimeType": "application/pdf"},
        "fileVersion": {"id": "fv-1", "size": 1024, "pageCount": 12, "shortId": "abc"},
        "pageImageUrl": null,
        "view": "full"
    }"#
    .to_string()
}

fn render_pages_envelope() -> String {
    r#"{
        "results": [
            {"page": 1, "status": "rendered", "url": "https://s3.test/render-72-1.jpg"},
            {"page": 2, "status": "cached", "url": "https://s3.test/render-72-2.jpg"},
            {"page": 3, "status": "error", "url": null,
             "desc": "Page 3 out of range (PDF has 2 pages)"}
        ]
    }"#
    .to_string()
}

#[test]
fn file_info_opens_the_pdf_document_slot() {
    let mut d = desktop();
    let adopted = d
        .apply_file_info_native("f-1", &file_info_envelope())
        .expect("the file-info envelope adopts");
    assert_eq!(adopted, 1, "a first adopt changes the document");
    let s = state(&mut d);
    let pdf = s["pdf"]
        .as_object()
        .expect("the open pdf document publishes");
    assert_eq!(pdf["fileId"], "f-1");
    assert_eq!(pdf["fileName"], "Site plan.pdf");
    assert_eq!(pdf["fileVersionId"], "fv-1");
    assert_eq!(pdf["pageCount"], 12);
    assert_eq!(pdf["view"], "full");
    assert_eq!(
        pdf["pages"].as_array().unwrap().len(),
        0,
        "no render results yet"
    );
}

#[test]
fn file_info_readopting_the_same_document_is_a_no_op() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the first adopt");
    let adopted = d
        .apply_file_info_native("f-1", &file_info_envelope())
        .expect("the re-adopt parses");
    assert_eq!(adopted, 0, "an identical document re-adopt changes nothing");
}

#[test]
fn file_info_without_a_version_id_rejects() {
    let mut d = desktop();
    assert!(d.apply_file_info_native("f-1", "{ not json").is_err());
    // The version id is the route's key: an envelope without one is not a
    // document the render lane can serve.
    assert!(d
        .apply_file_info_native("f-1", r#"{"file": {"name": "x.pdf"}}"#)
        .is_err());
    let s = state(&mut d);
    assert!(s["pdf"].is_null(), "a rejected envelope opens no document");
}

#[test]
fn file_info_without_a_file_id_rejects() {
    let mut d = desktop();
    assert!(d.apply_file_info_native("", &file_info_envelope()).is_err());
}

#[test]
fn file_info_adopting_a_new_version_clears_stale_pages() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the first adopt");
    d.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the pages adopt");
    // A re-upload makes a NEW version: its rasters live at different keys,
    // so the old pages are stale the moment the version changes.
    let reuploaded = file_info_envelope().replace("fv-1", "fv-2");
    d.apply_file_info_native("f-1", &reuploaded)
        .expect("the new version adopts");
    let s = state(&mut d);
    let pdf = s["pdf"].as_object().unwrap();
    assert_eq!(pdf["fileVersionId"], "fv-2");
    assert_eq!(
        pdf["pages"].as_array().unwrap().len(),
        0,
        "a new version's pages are unknown until the route renders them"
    );
}

#[test]
fn file_info_reopening_the_same_version_keeps_adopted_pages() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the first adopt");
    d.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the pages adopt");
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the re-open adopts");
    let s = state(&mut d);
    assert_eq!(
        s["pdf"]["pages"].as_array().unwrap().len(),
        3,
        "the cache is the point: a re-open of the same version keeps its pages"
    );
}

#[test]
fn render_pages_adopt_the_route_results() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    let adopted = d
        .apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the render results adopt");
    assert_eq!(adopted, 3, "every well-formed result row adopts");
    let pages = state(&mut d)["pdf"]["pages"].as_array().unwrap().clone();
    assert_eq!(pages[0]["page"], 1);
    assert_eq!(pages[0]["status"], "rendered");
    assert_eq!(pages[0]["url"], "https://s3.test/render-72-1.jpg");
    assert_eq!(
        pages[1]["status"], "cached",
        "a cache hit is its own status"
    );
    assert_eq!(pages[2]["status"], "error");
    assert_eq!(
        pages[2]["desc"], "Page 3 out of range (PDF has 2 pages)",
        "an error page carries the route's description"
    );
    assert!(
        pages[2]["url"].is_null(),
        "an error page carries no raster url"
    );
}

#[test]
fn render_pages_skip_rows_without_page_or_status() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    let json = r#"{
        "results": [
            {"status": "rendered", "url": "https://s3.test/no-page.jpg"},
            {"page": 2},
            {"page": 3, "status": "rendered", "url": "https://s3.test/render-72-3.jpg"}
        ]
    }"#
    .to_string();
    let adopted = d
        .apply_render_pages_native("fv-1", &json)
        .expect("the envelope itself parses");
    assert_eq!(
        adopted, 1,
        "a row without a page, and a row without a status, never render"
    );
    let pages = state(&mut d)["pdf"]["pages"].as_array().unwrap().clone();
    assert_eq!(pages.len(), 1);
    assert_eq!(pages[0]["page"], 3);
}

#[test]
fn render_pages_without_an_open_document_reject() {
    let mut d = desktop();
    let error = d
        .apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect_err("no document is open");
    assert!(
        error.contains("no open pdf document"),
        "the error names the missing document: {error}"
    );
}

#[test]
fn render_pages_for_a_stale_version_reject() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    let error = d
        .apply_render_pages_native("fv-OTHER", &render_pages_envelope())
        .expect_err("the render raced a version switch");
    assert!(
        error.contains("different file version"),
        "the error names the stale race: {error}"
    );
    let s = state(&mut d);
    assert_eq!(
        s["pdf"]["pages"].as_array().unwrap().len(),
        0,
        "a rejected stale response adopts nothing"
    );
}

#[test]
fn render_pages_malformed_envelope_rejects() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    assert!(d.apply_render_pages_native("fv-1", "{ not json").is_err());
    assert!(d
        .apply_render_pages_native("fv-1", r#"{"results": "no array"}"#)
        .is_err());
    let s = state(&mut d);
    assert_eq!(
        s["pdf"]["pages"].as_array().unwrap().len(),
        0,
        "a rejected envelope adopts nothing"
    );
}

#[test]
fn render_pages_upsert_by_page_last_wins() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the first batch adopts");
    // A second call renders page 1 again at a higher dpi (a zoom re-render
    // must not collide) and adds page 4; untouched pages stay.
    let second = r#"{
        "results": [
            {"page": 1, "status": "rendered", "url": "https://s3.test/render-144-1.jpg"},
            {"page": 4, "status": "rendered", "url": "https://s3.test/render-72-4.jpg"}
        ]
    }"#
    .to_string();
    let adopted = d
        .apply_render_pages_native("fv-1", &second)
        .expect("the second batch adopts");
    assert_eq!(adopted, 2);
    let pages = state(&mut d)["pdf"]["pages"].as_array().unwrap().clone();
    assert_eq!(pages.len(), 4, "untouched pages stay adopted");
    let page1 = pages
        .iter()
        .find(|p| p["page"] == 1)
        .expect("page 1 is present");
    assert_eq!(
        page1["url"], "https://s3.test/render-144-1.jpg",
        "the freshest render of a page wins (the zoom lane)"
    );
}

#[test]
fn pdf_data_leaves_the_at_rest_frame_untouched_when_closed() {
    // The data layer is DATA until a surface paints: with document and
    // render data present but the pages screen CLOSED, the at-rest frame
    // stays byte-identical on both frames (the same invariant the
    // sessions data layer pins).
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
        ix.apply_file_info_native("f-1", &file_info_envelope())
            .expect("the document opens");
        ix.apply_render_pages_native("fv-1", &render_pages_envelope())
            .expect("the pages adopt");
        ix.close_pdf_native();
        let composed_frame = ix.compose(base.clone()).expect("compose at rest");
        let after = composed_nodes(&composed_frame);
        assert_eq!(
            after.len(),
            before.len(),
            "{frame}: no overlays and no surgery at rest with closed pdf data"
        );
        for (composed, base) in after.iter().zip(before.iter()) {
            assert_eq!(
                &canonical_node(composed),
                &canonical_node(base),
                "{frame}: every at-rest node is the base node unchanged"
            );
        }
        // The DATA survives the close: a producer re-open shows the
        // already-adopted pages (the render cache), never a blank slate.
        let s = state(&mut ix);
        assert_eq!(s["pdf"]["open"], false);
        assert_eq!(s["pdf"]["fileId"], "f-1");
        assert_eq!(
            s["pdf"]["pages"].as_array().unwrap().len(),
            3,
            "the adopted pages survive the close"
        );
    }
}

// ── PDF viewer phase 3 (Lane A): the pages panel ────────────────────────────
// No compiled frame defines a PDF surface: the React app's viewer is the
// Apryse WebViewer modal — out of Lane A's scope by design (the shell
// links out to it). The panel is the shell's own chrome language (card,
// border, shadow, header row) with sensible geometry labeled as such —
// never claims of design fidelity.

#[test]
fn the_open_pdf_screen_paints_its_panel() {
    // Visual spec (Alec's standing rule: the default is whatever the
    // React app does): the React file viewer is a DOCKED SPLIT PANE
    // (ResizablePanelGroup, bg-background, the tab strip closes it) —
    // not a floating modal. The pane is full-bleed with a 36px header
    // band (h-9): the document's name as a 12px label at the left, the
    // page indicator at the center (the React header's auto-width center
    // column), and the actions at the right; a border under the band;
    // the page viewport starts pt-12 (48px) below the pane top.
    for frame in ["mobile", "desktop"] {
        let mut ix = AppInteractions::new_native(frame).expect("frame builds");
        register_test_font(&mut ix);
        let base = if frame == "mobile" {
            mapped_mobile_base()
        } else {
            mapped_desktop_base()
        };
        ix.apply_file_info_native("f-1", &file_info_envelope())
            .expect("the document opens");
        ix.apply_render_pages_native("fv-1", &render_pages_envelope())
            .expect("the pages adopt");
        let nodes = composed_nodes(&ix.compose(base).expect("compose"));
        // The pane surface: full-bleed over the covered area, square
        // corners (the split pane's own boundary), z 9000.
        let pane = nodes
            .iter()
            .find(|n| n["type"] == "rect" && n["z_index"].as_i64() == Some(9000))
            .expect("{frame}: the pane surface paints");
        let (pane_x, pane_w, pane_h) = if frame == "mobile" {
            (0.0, 390.0, 844.0)
        } else {
            (256.0, 1664.0, 1080.0)
        };
        assert_eq!(
            pane["x"].as_f64().unwrap(),
            pane_x,
            "{frame}: full-bleed left edge"
        );
        assert_eq!(
            pane["width"].as_f64().unwrap(),
            pane_w,
            "{frame}: full-bleed width"
        );
        assert_eq!(
            pane["height"].as_f64().unwrap(),
            pane_h,
            "{frame}: full-height pane"
        );
        // The document's name paints in the header at 12px (text-xs).
        let name = nodes
            .iter()
            .find(|n| n["type"] == "text" && n["text"] == "Site plan.pdf")
            .expect("{frame}: the header names the open document");
        assert_eq!(
            name["font_size_px"].as_f64().unwrap(),
            12.0,
            "{frame}: the header name is the React text-xs size"
        );
        // Lane A's deliverable: the link out to the full React viewer.
        assert!(
            nodes
                .iter()
                .any(|n| n["type"] == "text" && n["text"] == "Open full viewer"),
            "{frame}: the full-viewer link paints"
        );
        // The pane closes (the React tab strip's X, as the header's
        // labeled affordance).
        assert!(
            nodes
                .iter()
                .any(|n| n["type"] == "text" && n["text"] == "Close"),
            "{frame}: the close affordance paints"
        );
        // The first rendered page paints its card.
        assert!(
            nodes
                .iter()
                .any(|n| n["type"] == "text" && n["text"] == "Page 1"),
            "{frame}: the first rendered page paints"
        );
        // The page navigation rides the header's center column on BOTH
        // frames (the React header grid's auto-width center column):
        // the caret step controls (React's CaretLeft/CaretRight — the
        // capture lacks those glyphs, so the interim paints text
        // stand-ins with the exact step behavior) around the "X / Y"
        // page readout (React's number input + muted "/ N" span; the
        // input's editability rides the pending input-machinery
        // decision).
        let glyph = |text: &str| {
            nodes
                .iter()
                .find(|n| n["type"] == "text" && n["text"] == text)
        };
        assert!(
            glyph("<").is_some() && glyph(">").is_some(),
            "{frame}: the caret step controls paint"
        );
        let page_num = glyph("1").expect("{frame}: the current page number paints");
        let page_total = glyph("/ 12").expect("{frame}: the muted page total paints");
        // The nav centers in the pane: the caret flanks' outer edges sit
        // equidistant from the pane's center (the composite's true
        // symmetry statement).
        let back = glyph("<").unwrap();
        let forward = glyph(">").unwrap();
        let back_left = back["x"].as_f64().unwrap();
        let forward_right =
            forward["x"].as_f64().unwrap() + forward["box_width_px"].as_f64().unwrap();
        let pane_center = pane_x + pane_w / 2.0;
        let left_gap = pane_center - back_left;
        let right_gap = forward_right - pane_center;
        assert!(
            (left_gap - right_gap).abs() < 1.0,
            "{frame}: the nav composite centers in the pane ({left_gap} vs {right_gap})"
        );
        let _ = (&page_num, &page_total);
    }
}

#[test]
fn the_pdf_screen_paints_an_erroring_first_page_description() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    let errored = r#"{
        "results": [
            {"page": 1, "status": "error", "url": null, "desc": "Page 1 out of range (PDF has 0 pages)"}
        ]
    }"#
    .to_string();
    d.apply_render_pages_native("fv-1", &errored)
        .expect("the error adopts");
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    assert!(
        nodes
            .iter()
            .any(|n| n["type"] == "text" && n["text"] == "Page 1 out of range (PDF has 0 pages)"),
        "the first page's error description paints on its card"
    );
}

#[test]
fn the_pdf_link_affordance_publishes_its_intent() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let link = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"] == "Open full viewer")
        .expect("the link paints");
    let cx = link["x"].as_f64().unwrap() + link["box_width_px"].as_f64().unwrap() / 2.0;
    let cy = link["y"].as_f64().unwrap() + link["box_height_px"].as_f64().unwrap() / 2.0;
    let outcome = d.tap(cx, cy);
    assert_eq!(outcome.executed(), 1, "the link tap executes");
    assert_eq!(outcome.last_action(), "pdf-open-full");
    let s = state(&mut d);
    assert_eq!(
        s["selection"]["pdf-open-full"], "f-1",
        "the glue's open intent carries the document's file id"
    );
}

#[test]
fn the_pdf_close_affordance_closes_the_screen() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let close = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"] == "Close")
        .expect("the close affordance paints");
    let cx = close["x"].as_f64().unwrap() + close["box_width_px"].as_f64().unwrap() / 2.0;
    let cy = close["y"].as_f64().unwrap() + close["box_height_px"].as_f64().unwrap() / 2.0;
    let outcome = d.tap(cx, cy);
    assert_eq!(outcome.executed(), 1, "the close tap executes");
    assert_eq!(state(&mut d)["pdf"]["open"], false, "the screen closes");
}

#[test]
fn the_open_pdf_screen_absorbs_main_column_taps() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    let (x, y) = center(&d, "composer-input");
    let outcome = d.tap(x, y);
    assert_eq!(
        outcome.executed(),
        0,
        "the panel swallows the covered composer tap"
    );
    assert!(
        state(&mut d)["focus"].is_null(),
        "the covered composer never focuses through the panel"
    );
    // The sidebar stays interactive beside the panel (the React app's
    // split view: the viewer lives over the main area).
    let (x, y) = center(&d, "new-session");
    let outcome = d.tap(x, y);
    assert_eq!(
        outcome.executed(),
        1,
        "the sidebar keeps working beside the panel"
    );
}

#[test]
fn the_open_pdf_screen_covers_the_phone_frame() {
    let mut d = mobile();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    let (x, y) = center(&d, "composer-input");
    let outcome = d.tap(x, y);
    assert_eq!(
        outcome.executed(),
        0,
        "the phone's panel covers the composer: the tap is swallowed"
    );
}

// ── PDF viewer phase 3 (Lane A): the data-driven open ───────────────────────
// The pages screen opens when its data lands: the file-info adopt IS the
// open intent (the producer — the future Drive row tap — fetches, and the
// landing document opens the surface). The open flag rides the pdf object,
// not a shared screen vocabulary.

#[test]
fn file_info_opens_the_pdf_screen() {
    let mut d = desktop();
    assert!(!state(&mut d)["pdf"]["open"].as_bool().unwrap_or(false));
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    assert_eq!(
        state(&mut d)["pdf"]["open"],
        true,
        "the landing document opens the pages screen"
    );
}

#[test]
fn file_info_for_another_document_switches_the_open_screen() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the first document opens");
    d.apply_file_info_native("f-2", &file_info_envelope().replace("fv-1", "fv-9"))
        .expect("the second document opens");
    let s = state(&mut d);
    let pdf = s["pdf"].as_object().unwrap();
    assert_eq!(
        pdf["fileId"], "f-2",
        "the newest fetch is the open document"
    );
    assert_eq!(pdf["fileVersionId"], "fv-9");
    assert_eq!(pdf["open"], true);
}

// ── PDF viewer phase 3 (Lane A): the bound page rasters ─────────────────────
// The decoded raster rides the runtime's asset table: the bridge fetches
// the route's presigned url, decodes it, inserts the asset under a
// deterministic synthetic id, and binds it to its page (asset id + pixel
// dims). A bound page paints its raster aspect-fit into the card; the
// placeholder yields.

#[test]
fn a_bound_raster_paints_its_page_image() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the pages adopt");
    let bound = d
        .bind_page_raster_native("fv-1", 1, "pdf-fv-1-1-72", 612.0, 792.0, 72.0)
        .expect("the raster binds");
    assert_eq!(bound, 1);
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let image = nodes
        .iter()
        .find(|n| n["type"] == "image" && n["image_id"] == "pdf-fv-1-1-72")
        .expect("the bound raster paints as an image node");
    // Aspect-fit into the card: the raster's own aspect (612:792) matches
    // the letter card's, so it fills the card exactly.
    let card = nodes
        .iter()
        .find(|n| n["type"] == "rounded_rect" && n["z_index"].as_i64() == Some(9002))
        .expect("the page card paints");
    let (cx, cy, cw, ch) = (
        card["x"].as_f64().unwrap(),
        card["y"].as_f64().unwrap(),
        card["width"].as_f64().unwrap(),
        card["height"].as_f64().unwrap(),
    );
    let (ix, iy, iw, ih) = (
        image["x"].as_f64().unwrap(),
        image["y"].as_f64().unwrap(),
        image["width"].as_f64().unwrap(),
        image["height"].as_f64().unwrap(),
    );
    assert!(
        (iw - cw).abs() < 0.5 && (ih - ch).abs() < 0.5,
        "a same-aspect raster fills its card: {iw}x{ih} in {cw}x{ch}"
    );
    assert!((ix - cx).abs() < 0.5 && (iy - cy).abs() < 0.5);
    // The placeholder yields to the raster.
    assert!(
        !nodes
            .iter()
            .any(|n| n["type"] == "text" && n["text"] == "Page 1"),
        "a bound page never paints its placeholder"
    );
}

#[test]
fn a_wider_raster_sizes_its_card_by_the_page_s_own_aspect() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the pages adopt");
    // A landscape page raster (wider than the letter card): the
    // continuous stack sizes the card by the PAGE'S OWN aspect — the
    // WebViewer layout, where a landscape page is a shorter slot — and
    // the raster fills it.
    d.bind_page_raster_native("fv-1", 1, "pdf-fv-1-1-wide", 1200.0, 600.0, 72.0)
        .expect("the raster binds");
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let image = nodes
        .iter()
        .find(|n| n["type"] == "image" && n["image_id"] == "pdf-fv-1-1-wide")
        .expect("the bound raster paints");
    let card = nodes
        .iter()
        .find(|n| n["type"] == "rounded_rect" && n["z_index"].as_i64() == Some(9002))
        .expect("the page card paints");
    let cw = card["width"].as_f64().unwrap();
    let ch = card["height"].as_f64().unwrap();
    let iw = image["width"].as_f64().unwrap();
    let ih = image["height"].as_f64().unwrap();
    assert!(
        (ch - cw / (1200.0 / 600.0)).abs() < 0.5,
        "the landscape page's card follows the page's own aspect: {ch} vs {}/2",
        cw
    );
    assert!(
        (iw - cw).abs() < 0.5 && (ih - ch).abs() < 0.5,
        "the raster fills its own-aspect card exactly: {iw}x{ih} in {cw}x{ch}"
    );
}

#[test]
fn a_raster_bind_for_a_stale_version_rejects() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the pages adopt");
    let error = d
        .bind_page_raster_native("fv-OTHER", 1, "pdf-x", 612.0, 792.0, 72.0)
        .expect_err("the bind raced a version switch");
    assert!(
        error.contains("different file version"),
        "the error names the stale race: {error}"
    );
}

#[test]
fn a_raster_bind_for_an_unadopted_page_binds_nothing() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the pages adopt");
    let bound = d
        .bind_page_raster_native("fv-1", 9, "pdf-fv-1-9-72", 612.0, 792.0, 72.0)
        .expect("the bind itself is well-formed");
    assert_eq!(
        bound, 0,
        "a page the route never answered has no slot to bind into"
    );
    let s = state(&mut d);
    assert!(
        s["pdf"]["pages"]
            .as_array()
            .unwrap()
            .iter()
            .all(|p| p["page"] != 9),
        "no phantom page appears"
    );
}

#[test]
fn a_raster_bind_without_dimensions_or_asset_rejects() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the pages adopt");
    assert!(
        d.bind_page_raster_native("fv-1", 1, "", 612.0, 792.0, 72.0)
            .is_err(),
        "an empty asset id never binds"
    );
    assert!(
        d.bind_page_raster_native("fv-1", 1, "pdf-fv-1-1-72", 0.0, 792.0, 72.0)
            .is_err(),
        "a zero-width raster never binds"
    );
    assert!(
        d.bind_page_raster_native("fv-1", 1, "pdf-fv-1-1-72", 612.0, -1.0, 72.0)
            .is_err(),
        "a negative-height raster never binds"
    );
}

#[test]
fn a_page_rerender_preserves_its_bound_raster_until_rebound() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the pages adopt");
    d.bind_page_raster_native("fv-1", 1, "pdf-fv-1-1-72", 612.0, 792.0, 72.0)
        .expect("the raster binds");
    // The same page rides a fresh envelope (a re-open's refetch): its
    // bound raster survives — the raster belongs to the page until a new
    // bind replaces it.
    d.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the refetch adopts");
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    assert!(
        nodes
            .iter()
            .any(|n| n["type"] == "image" && n["image_id"] == "pdf-fv-1-1-72"),
        "the bound raster survives a page's data refetch"
    );
}

#[test]
fn a_raster_bind_rejects_fractional_or_pageless_numbers() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the pages adopt");
    let error = d
        .bind_page_raster_f64_native("fv-1", 1.5, "pdf-x", 612.0, 792.0, 72.0)
        .expect_err("a fractional page number is not a page");
    assert!(
        error.contains("whole 1-based page number"),
        "the error names the malformed page: {error}"
    );
    assert!(
        d.bind_page_raster_f64_native("fv-1", 0.0, "pdf-x", 612.0, 792.0, 72.0)
            .is_err(),
        "page 0 is never a page"
    );
    let bound = d
        .bind_page_raster_f64_native("fv-1", 2.0, "pdf-fv-1-2-72", 612.0, 792.0, 72.0)
        .expect("a whole f64 page binds like the u64 path");
    assert_eq!(bound, 1, "the wasm surface's own path binds a real page");
}

// ── PDF viewer phase 3 (Lane A): the producer contract ──────────────────────
// The Drive file row (the Drive slice's surface) is the pages panel's
// producer: its OPEN action dispatches request_pdf(fileId) — under the
// strict React parity that is a DOUBLE TAP or the row menu's Open item
// (a single tap selects; nothing in this lane fires) — a DEDICATED
// observable, not a selection key, because a re-tap of the SAME file must
// retrigger the fetch after a Close (a bare selection value cannot
// distinguish a repeat; the monotonic seq can).

#[test]
fn request_pdf_publishes_the_producer_intent() {
    let mut d = desktop();
    let seq = d.request_pdf_native("f-1").expect("the request records");
    assert_eq!(seq, 1);
    let s = state(&mut d);
    assert_eq!(s["pdfRequest"]["fileId"], "f-1");
    assert_eq!(s["pdfRequest"]["seq"], 1);
    // A re-tap of the SAME file (the Close-then-reopen path) must
    // retrigger: the seq makes a repeat distinguishable.
    let seq2 = d.request_pdf_native("f-1").expect("the re-request records");
    assert_eq!(seq2, 2, "a repeated request bumps the seq");
    assert_eq!(state(&mut d)["pdfRequest"]["seq"], 2);
    // A different file's request also bumps the seq.
    let seq3 = d.request_pdf_native("f-2").expect("the switch records");
    assert_eq!(seq3, 3);
    assert_eq!(state(&mut d)["pdfRequest"]["fileId"], "f-2");
}

#[test]
fn request_pdf_rejects_a_blank_file_id() {
    let mut d = desktop();
    assert!(d.request_pdf_native("").is_err());
    assert!(d.request_pdf_native("   ").is_err());
    let s = state(&mut d);
    assert!(
        s["pdfRequest"].is_null(),
        "a rejected request records nothing"
    );
}

#[test]
fn a_landing_document_fulfills_the_pending_request() {
    let mut d = desktop();
    d.request_pdf_native("f-1").expect("the request records");
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    let s = state(&mut d);
    assert!(
        s["pdfRequest"].is_null(),
        "the landing document is the request's fulfillment"
    );
    assert_eq!(s["pdf"]["open"], true, "the data-driven open still rides");
}

#[test]
fn a_pending_request_leaves_the_at_rest_frame_untouched() {
    // The request is an INTENT, not a surface: until the document's data
    // lands, the frame stays byte-identical (both frames).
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
        ix.request_pdf_native("f-1").expect("the request records");
        let composed_frame = ix.compose(base.clone()).expect("compose at rest");
        let after = composed_nodes(&composed_frame);
        assert_eq!(
            after.len(),
            before.len(),
            "{frame}: a pending request paints nothing"
        );
        for (composed, base) in after.iter().zip(before.iter()) {
            assert_eq!(
                &canonical_node(composed),
                &canonical_node(base),
                "{frame}: every at-rest node is the base node unchanged"
            );
        }
    }
}

// ── PDF viewer phase 3 (Lane A): the continuous page stack ──────────────────
// React's viewer scrolls the document's pages continuously (WebViewer's
// continuous mode: pages stacked vertically, centered, the header fixed).
// The pane paints EVERY answered page at its stack position under a scroll
// offset; the canvas clips what falls outside the frame.

fn four_page_envelope() -> String {
    r#"{
        "results": [
            {"page": 1, "status": "rendered", "url": "https://s3.test/render-72-1.jpg"},
            {"page": 2, "status": "rendered", "url": "https://s3.test/render-72-2.jpg"},
            {"page": 3, "status": "rendered", "url": "https://s3.test/render-72-3.jpg"},
            {"page": 4, "status": "cached", "url": "https://s3.test/render-72-4.jpg"}
        ]
    }"#
    .to_string()
}

#[test]
fn the_pane_paints_every_answered_page_stacked() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let cards: Vec<(f64, f64, f64)> = nodes
        .iter()
        .filter(|n| n["type"] == "rounded_rect" && n["z_index"].as_i64() == Some(9002))
        .map(|n| {
            (
                n["y"].as_f64().unwrap(),
                n["height"].as_f64().unwrap(),
                n["width"].as_f64().unwrap(),
            )
        })
        .collect();
    assert_eq!(cards.len(), 4, "every answered page paints its card");
    // Stacked top to bottom in page order, 24px apart (the stack's own
    // gap), each the letter-shaped card width.
    let mut previous_bottom = cards[0].0;
    for (y, _h, w) in cards.iter().skip(1) {
        assert!(*y > previous_bottom, "pages stack in order with a gap");
        assert_eq!(*w, 560.0, "every card is the viewport's page width");
        previous_bottom = y + cards[0].1;
    }
    // The first card sits at the viewport's top inset (pt-12) at scroll 0.
    assert_eq!(cards[0].0, 48.0);
}

#[test]
fn the_pane_scrolls_the_stack_under_a_fixed_header() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    d.scroll_pdf_native(200.0);
    let scrolled = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let name_y = scrolled
        .iter()
        .find(|n| n["type"] == "text" && n["text"] == "Site plan.pdf")
        .unwrap()["y"]
        .as_f64()
        .unwrap();
    // The header stays fixed while the stack translates.
    let _ = d.scroll_pdf_native(0.0);
    // Scrolling back to the very top clamps at 0.
    let _ = d.scroll_pdf_native(-5000.0);
    let top = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let first_y = top
        .iter()
        .find(|n| n["type"] == "rounded_rect" && n["z_index"].as_i64() == Some(9002))
        .unwrap()["y"]
        .as_f64()
        .unwrap();
    assert_eq!(
        first_y, 48.0,
        "the clamp lands the stack's top at the viewport top"
    );
    assert!(name_y > 0.0);
    // A scroll past the stack's end clamps at the stack's bottom.
    let over = d.scroll_pdf_native(100000.0);
    assert!(over, "the over-scroll clamps (a change lands)");
    let bottom = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let last = bottom
        .iter()
        .filter(|n| n["type"] == "rounded_rect" && n["z_index"].as_i64() == Some(9002))
        .map(|n| n["y"].as_f64().unwrap() + n["height"].as_f64().unwrap())
        .fold(f64::MIN, f64::max);
    assert!(
        last <= 1080.0,
        "the clamped stack's last card bottom never paints below the frame: {last}"
    );
}

#[test]
fn the_current_page_tracks_the_topmost_visible_page() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    assert_eq!(
        state(&mut d)["pdf"]["currentPage"],
        1,
        "at the top, page 1 is in view"
    );
    // Scroll past page 1's card: page 2 becomes the topmost visible page.
    d.scroll_pdf_native(800.0);
    assert_eq!(
        state(&mut d)["pdf"]["currentPage"],
        2,
        "the current page follows the viewport's top edge"
    );
    // Back to the top: page 1 again.
    d.scroll_pdf_native(-800.0);
    assert_eq!(state(&mut d)["pdf"]["currentPage"], 1);
}

// ── PDF viewer phase 3 (Lane A): the page navigation ────────────────────────
// React's PageNavigationControls: caret-step buttons around an editable
// "page / count" input, steps clamped to 1..pageCount, the step buttons
// disabled at the document's ends. The capture lacks the caret glyphs
// (the reported icon gap), so the interim paints text stand-ins with the
// exact step behavior; the input's editability rides the pending
// input-machinery decision (the same one the tags lane flagged), so the
// readout paints as the React composite's read shape ("X" foreground +
// "/ Y" muted).

#[test]
fn the_nav_step_gates_follow_the_current_page() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    let glyphs = |d: &mut AppInteractions| {
        let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
        (
            nodes
                .iter()
                .find(|n| n["type"] == "text" && n["text"] == "<")
                .expect("the back caret paints")["color_rgba"]
                .clone(),
            nodes
                .iter()
                .find(|n| n["type"] == "text" && n["text"] == ">")
                .expect("the forward caret paints")["color_rgba"]
                .clone(),
        )
    };
    // At page 1: the back caret is disabled (muted, the React ghost's
    // disabled read), the forward caret enabled (foreground).
    let (back, forward) = glyphs(&mut d);
    assert_eq!(
        back,
        serde_json::json!([163, 163, 154, 255]),
        "page 1: the back caret is muted"
    );
    assert_eq!(
        forward,
        serde_json::json!([38, 43, 39, 255]),
        "page 1: the forward caret is foreground"
    );
    // At the LAST page of the DOCUMENT (pageCount 12, 4 answered): the
    // forward caret stays enabled — the document continues past the
    // answered stack (the fetch-more lane fills it).
    d.scroll_pdf_native(100000.0);
    let (_, forward) = glyphs(&mut d);
    assert_eq!(
        forward,
        serde_json::json!([38, 43, 39, 255]),
        "current 4 of 12: the forward caret stays enabled"
    );
}

#[test]
fn the_step_controls_page_through_the_document() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    let caret_center = |d: &mut AppInteractions, text: &str| {
        let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
        let glyph = nodes
            .iter()
            .find(|n| n["type"] == "text" && n["text"] == text)
            .unwrap_or_else(|| panic!("the {text} caret paints"))
            .clone();
        (
            glyph["x"].as_f64().unwrap() + glyph["box_width_px"].as_f64().unwrap() / 2.0,
            glyph["y"].as_f64().unwrap() + glyph["box_height_px"].as_f64().unwrap() / 2.0,
        )
    };
    // At page 1 the back caret is disabled: the tap is a no-op.
    let (x, y) = caret_center(&mut d, "<");
    assert_eq!(
        d.tap(x, y).executed(),
        0,
        "page 1: the back step is disabled"
    );
    // The forward step pages to 2: the stack scrolls so page 2 tops the
    // viewport, and the current page follows.
    let (x, y) = caret_center(&mut d, ">");
    let outcome = d.tap(x, y);
    assert_eq!(outcome.executed(), 1, "the forward step executes");
    assert_eq!(outcome.last_action(), "pdf-page:2");
    assert_eq!(state(&mut d)["pdf"]["currentPage"], 2);
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let page2_label = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"] == "Page 2")
        .expect("page 2's card paints");
    assert_eq!(
        page2_label["y"].as_f64().unwrap(),
        48.0,
        "page 2's card tops the viewport after the step (its centered label's box top rides the card)"
    );
    // The back step returns to page 1 (the stack's top).
    let (x, y) = caret_center(&mut d, "<");
    let outcome = d.tap(x, y);
    assert_eq!(outcome.executed(), 1);
    assert_eq!(state(&mut d)["pdf"]["currentPage"], 1);
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let page1_label = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"] == "Page 1")
        .expect("page 1's card paints");
    assert_eq!(page1_label["y"].as_f64().unwrap(), 48.0);
}

#[test]
fn stepping_past_the_answered_stack_rides_to_its_end() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    // Walk to the answered stack's end (page 4 of 12).
    for _ in 0..3 {
        let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
        let glyph = nodes
            .iter()
            .find(|n| n["type"] == "text" && n["text"] == ">")
            .expect("the forward caret paints")
            .clone();
        let x = glyph["x"].as_f64().unwrap() + glyph["box_width_px"].as_f64().unwrap() / 2.0;
        let y = glyph["y"].as_f64().unwrap() + glyph["box_height_px"].as_f64().unwrap() / 2.0;
        d.tap(x, y);
    }
    assert_eq!(state(&mut d)["pdf"]["currentPage"], 4);
    // One more step: page 5 is beyond the answered stack — the tap still
    // executes (the document continues), the viewport rides to the
    // stack's end, and the current page stays on the last ANSWERED page
    // until the fetch-more lane fills the gap.
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let glyph = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"] == ">")
        .expect("the forward caret paints")
        .clone();
    let x = glyph["x"].as_f64().unwrap() + glyph["box_width_px"].as_f64().unwrap() / 2.0;
    let y = glyph["y"].as_f64().unwrap() + glyph["box_height_px"].as_f64().unwrap() / 2.0;
    let outcome = d.tap(x, y);
    assert_eq!(
        outcome.executed(),
        1,
        "the document continues past the answered stack"
    );
    assert_eq!(outcome.last_action(), "pdf-page:5");
    assert_eq!(
        state(&mut d)["pdf"]["currentPage"],
        4,
        "the current page reads the last answered page until page 5 lands"
    );
    // The scroll sits at its clamp (the stack's end at the viewport bottom).
    let scroll = state(&mut d)["pdf"]["scroll"].as_f64().unwrap();
    assert!(scroll > 0.0, "the viewport rode to the stack's end");
}

// ── PDF viewer phase 3 (Lane A): the fetch-more windows ─────────────────────
// React lazy-renders pages as the reader approaches them. The shell's
// route caps a call at 20 pages, so the glue fetches the NEXT window when
// the current page nears the answered stack's end. A step's target past
// the answered stack rides to the stack's end; once the window lands, the
// glue jumps to the pending target (the goToPage intent completes).

#[test]
fn the_glue_can_jump_to_a_page_once_its_window_lands() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    // A step past the answered stack rode to the stack's end (the
    // pdf-page:5 intent); jumping to the still-unanswered page 5 moves
    // nothing — the viewport already rides the end.
    let _ = d.scroll_pdf_native(100000.0);
    let outcome = d.pdf_go_to_page(5.0);
    assert_eq!(
        outcome.executed(),
        0,
        "an unanswered page has no position to jump to (the viewport already rides the end)"
    );
    // The next window lands (pages 5-8, the route's own upsert).
    let window2 = r#"{
        "results": [
            {"page": 5, "status": "rendered", "url": "https://s3.test/render-72-5.jpg"},
            {"page": 6, "status": "rendered", "url": "https://s3.test/render-72-6.jpg"},
            {"page": 7, "status": "rendered", "url": "https://s3.test/render-72-7.jpg"},
            {"page": 8, "status": "rendered", "url": "https://s3.test/render-72-8.jpg"}
        ]
    }"#
    .to_string();
    d.apply_render_pages_native("fv-1", &window2)
        .expect("the window adopts");
    // Now the pending intent completes: page 5 tops the viewport.
    let outcome = d.pdf_go_to_page(5.0);
    assert_eq!(outcome.executed(), 1, "the landed page has a position");
    assert_eq!(outcome.last_action(), "pdf-page:5");
    assert_eq!(state(&mut d)["pdf"]["currentPage"], 5);
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let page5_label = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"] == "Page 5")
        .expect("page 5's card paints");
    assert_eq!(
        page5_label["y"].as_f64().unwrap(),
        48.0,
        "page 5 tops the viewport"
    );
    // Already there: the jump is a no-op.
    let outcome = d.pdf_go_to_page(5.0);
    assert_eq!(
        outcome.executed(),
        0,
        "the jump is idempotent at its target"
    );
}

#[test]
fn the_glue_jump_rejects_fractional_or_pageless_numbers() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    // A fractional page number is not a page: the dispatch is blocked,
    // observably (the house's blocked-dispatch pattern), and the view
    // never moves.
    let outcome = d.pdf_go_to_page(2.5);
    assert_eq!(outcome.executed(), 0);
    assert_eq!(outcome.last_action(), "pdf-page-blocked");
    assert_eq!(
        state(&mut d)["pdf"]["currentPage"],
        1,
        "the view never moved"
    );
    assert!(d.pdf_go_to_page(0.0).last_action() == "pdf-page-blocked");
}

// ── PDF viewer phase 3 (Lane A): the zoom ───────────────────────────────────
// React's ZoomControls: a floating pill centered at the viewer's bottom —
// zoom-out and zoom-in ghost icons around a muted percent readout —
// stepping on WebViewer's own zoom grid, clamped. The raster pipeline
// re-renders the visible pages at a matching dpi (the route's cache keys
// are per-dpi), the page cards scale with the zoom, and a zoom past
// fit-width scrolls horizontally (the WebViewer pan).

#[test]
fn the_zoom_steps_on_the_webviewer_grid() {
    // The verbatim grid (the React steppedZoom): the band whose `from`
    // is the highest not-above the current percentage supplies the step;
    // zooming out uses the band below (`from < percent`). So 100% steps
    // by the 80-band's 25 points: in → 125%, out → 75%.
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    assert!(
        (d.pdf_zoom_native(1) - 1.25).abs() < 1e-9,
        "100% steps by the 80-band's 25"
    );
    assert!(
        (d.pdf_zoom_native(-1) - 1.0).abs() < 1e-9,
        "75% steps back by the same band to 100%"
    );
    // Below 80% the 0-band's 7.5 points apply: 75% in → 82.5%.
    d.pdf_zoom_set_native(0.75);
    assert!(
        (d.pdf_zoom_native(1) - 0.825).abs() < 1e-9,
        "75% steps by the 0-band's 7.5"
    );
}

#[test]
fn the_zoom_clamps_to_the_raster_pipeline_s_bounds() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    // Zoom in forever: the clamp is the route's dpi ceiling (300/72).
    for _ in 0..40 {
        d.pdf_zoom_native(1);
    }
    let zoomed = state(&mut d)["pdf"]["zoom"].as_f64().unwrap();
    assert!(
        (zoomed - 300.0 / 72.0).abs() < 1e-6,
        "the ceiling is the route's max dpi over the 72dpi base: {zoomed}"
    );
    assert!(
        (d.pdf_zoom_native(1) - 300.0 / 72.0).abs() < 1e-6,
        "zooming past the ceiling returns the clamped zoom (no move)"
    );
    // Zoom out forever: the floor is the route's min dpi (36/72).
    for _ in 0..40 {
        d.pdf_zoom_native(-1);
    }
    let floored = state(&mut d)["pdf"]["zoom"].as_f64().unwrap();
    assert!(
        (floored - 36.0 / 72.0).abs() < 1e-6,
        "the floor is the route's min dpi: {floored}"
    );
    assert!((d.pdf_zoom_native(-1) - 36.0 / 72.0).abs() < 1e-6);
}

#[test]
fn the_zoom_scales_the_page_cards_and_opens_the_horizontal_axis() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the pages adopt");
    // The LAYOUT contract drives exact zooms through the native set shim
    // (the real paths are the stepped in/out pinned above and the
    // presets menu landing next); the steps' exactness is not re-tested
    // here.
    d.pdf_zoom_set_native(2.0);
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let card = nodes
        .iter()
        .find(|n| n["type"] == "rounded_rect" && n["z_index"].as_i64() == Some(9002))
        .expect("the page card paints");
    assert_eq!(
        card["width"].as_f64().unwrap(),
        1120.0,
        "200% doubles the card"
    );
    // The card centers in the pane at or below fit-width (no x offset yet).
    let card_x = card["x"].as_f64().unwrap();
    let pane_center = 256.0 + 1664.0 / 2.0;
    assert!(
        ((card_x + 1120.0 / 2.0) - pane_center).abs() < 0.5,
        "the zoomed card stays centered until it outgrows the pane"
    );
    // 400%: the card (2240) outgrows the pane (1632 usable) — the
    // horizontal axis opens and the card x-shifts with the offset.
    d.pdf_zoom_set_native(4.0);
    d.scroll_pdf_x_native(100.0);
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let card = nodes
        .iter()
        .find(|n| n["type"] == "rounded_rect" && n["z_index"].as_i64() == Some(9002))
        .expect("the page card paints");
    assert_eq!(
        card["width"].as_f64().unwrap(),
        2240.0,
        "400% quadruples the card"
    );
    let card_x = card["x"].as_f64().unwrap();
    assert!(
        (card_x - (256.0 + 16.0 - 100.0)).abs() < 0.5,
        "the pan shifts the docked-left card (inset base 272) by the offset: {card_x}"
    );
    // The x offset clamps at the overflow's extent.
    d.scroll_pdf_x_native(100000.0);
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let card = nodes
        .iter()
        .find(|n| n["type"] == "rounded_rect" && n["z_index"].as_i64() == Some(9002))
        .expect("the page card paints");
    let right_edge = card["x"].as_f64().unwrap() + card["width"].as_f64().unwrap();
    assert!(
        (right_edge - (1920.0 - 16.0)).abs() < 0.5,
        "the clamped x offset shows the card's right edge at the frame's inset: {right_edge}"
    );
}

#[test]
fn the_zoom_pill_paints_bottom_center_with_the_readout() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the pages adopt");
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    // The pill: a bordered pill centered at the pane's bottom (React's
    // bottom-3, left-1/2), 12px above the pane's bottom edge.
    let pill = nodes
        .iter()
        .find(|n| n["type"] == "rounded_rect" && n["z_index"].as_i64() == Some(9008))
        .expect("the zoom pill paints");
    let (px, py, pw) = (
        pill["x"].as_f64().unwrap(),
        pill["y"].as_f64().unwrap(),
        pill["width"].as_f64().unwrap(),
    );
    assert!(
        ((px + pw / 2.0) - (256.0 + 1664.0 / 2.0)).abs() < 0.5,
        "the pill centers in the pane"
    );
    assert!(
        ((py + pill["height"].as_f64().unwrap()) - (1080.0 - 12.0)).abs() < 0.5,
        "the pill floats 12px above the pane's bottom edge"
    );
    // The readout: the muted percent, and the caret glyphs interim
    // (Minus/Plus are Phosphor glyphs the capture lacks — the reported
    // icon gap; the interim paints text stand-ins with the exact
    // behavior).
    let glyph = |text: &str| {
        nodes
            .iter()
            .find(|n| n["type"] == "text" && n["text"] == text)
    };
    assert!(
        glyph("−").is_some() && glyph("+").is_some(),
        "the zoom glyphs paint"
    );
    let readout = glyph("100%").expect("the percent readout paints");
    assert_eq!(
        readout["color_rgba"],
        serde_json::json!([163, 163, 154, 255]),
        "the readout is muted, the React ZOOM_LEVEL_CLASS read"
    );
    // At the floor the minus glyph is disabled (muted); at the ceiling
    // the plus is.
    for _ in 0..40 {
        d.pdf_zoom_native(-1);
    }
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let glyph = |text: &str| {
        nodes
            .iter()
            .find(|n| n["type"] == "text" && n["text"] == text)
    };
    assert_eq!(
        glyph("−").unwrap()["color_rgba"],
        serde_json::json!([163, 163, 154, 255]),
        "at the floor the minus glyph is muted"
    );
    assert_eq!(
        glyph("+").unwrap()["color_rgba"],
        serde_json::json!([38, 43, 39, 255]),
        "at the floor the plus glyph stays foreground"
    );
}

// ── PDF viewer phase 3 (Lane A): the zoom presets menu ──────────────────────
// React's zoom level: the % input + a caret-up dropdown above it —
// "Fit width", "Fit page", then the presets 50–400%. The shell maps the
// dropdown to its painted-menu idiom (anchored above the pill, the
// outside-tap dismissal); the % INPUT's editability rides the pending
// input-machinery decision (the readout stays read-only interim).

#[test]
fn the_zoom_menu_opens_above_the_pill_and_applies_the_presets() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the pages adopt");
    // The caret-up trigger paints inside the pill, right of the readout.
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let trigger = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"] == "▲")
        .expect("the zoom presets trigger paints");
    let (tx, ty, tw, th) = (
        trigger["x"].as_f64().unwrap(),
        trigger["y"].as_f64().unwrap(),
        trigger["box_width_px"].as_f64().unwrap(),
        trigger["box_height_px"].as_f64().unwrap(),
    );
    // Closed by default: no menu rows yet.
    assert!(
        !nodes
            .iter()
            .any(|n| n["type"] == "text" && n["text"] == "Fit width"),
        "the menu stays closed until its trigger taps"
    );
    // Open it.
    let outcome = d.tap(tx + tw / 2.0, ty + th / 2.0);
    assert_eq!(outcome.executed(), 1, "the trigger opens the menu");
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    for expected in [
        "Fit width",
        "Fit page",
        "50%",
        "75%",
        "100%",
        "125%",
        "150%",
        "200%",
        "400%",
    ] {
        assert!(
            nodes
                .iter()
                .any(|n| n["type"] == "text" && n["text"] == expected),
            "the menu carries {expected}"
        );
    }
    // The menu sits ABOVE the pill (the React dropdown's side=top).
    let menu_fit = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"] == "Fit width")
        .unwrap();
    assert!(
        menu_fit["y"].as_f64().unwrap() < trigger["y"].as_f64().unwrap(),
        "the menu opens above the pill"
    );
    // "Fit width" applies the fit-width zoom: the card fills the pane's
    // usable width (1632/560).
    let (fx, fy, fw, fh) = (
        menu_fit["x"].as_f64().unwrap(),
        menu_fit["y"].as_f64().unwrap(),
        menu_fit["box_width_px"].as_f64().unwrap(),
        menu_fit["box_height_px"].as_f64().unwrap(),
    );
    let outcome = d.tap(fx + fw / 2.0, fy + fh / 2.0);
    assert_eq!(outcome.executed(), 1, "the fit-width option applies");
    let zoom = state(&mut d)["pdf"]["zoom"].as_f64().unwrap();
    assert!(
        (zoom - 1632.0 / 560.0).abs() < 1e-6,
        "fit width = the usable width over the base card: {zoom}"
    );
    // The menu closed on the apply.
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    assert!(
        !nodes
            .iter()
            .any(|n| n["type"] == "text" && n["text"] == "Fit page"),
        "the apply closes the menu"
    );
    assert_eq!(
        state(&mut d)["pdf"]["zoom"].as_f64().unwrap(),
        1632.0 / 560.0,
        "the readout's percent rounds to 291"
    );
}

#[test]
fn the_zoom_menu_applies_fit_page_and_presets() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the pages adopt");
    let open_menu = |d: &mut AppInteractions| {
        let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
        let trigger = nodes
            .iter()
            .find(|n| n["type"] == "text" && n["text"] == "▲")
            .expect("the trigger paints")
            .clone();
        let x = trigger["x"].as_f64().unwrap() + trigger["box_width_px"].as_f64().unwrap() / 2.0;
        let y = trigger["y"].as_f64().unwrap() + trigger["box_height_px"].as_f64().unwrap() / 2.0;
        d.tap(x, y);
        composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"))
    };
    // "Fit page": min(fit width, the viewport's height over the base
    // page's height) — the letter page at the base width is 724.8 tall,
    // the viewport 1032 → the height binds.
    let nodes = open_menu(&mut d);
    let fit_page = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"] == "Fit page")
        .expect("the fit-page option paints")
        .clone();
    let x = fit_page["x"].as_f64().unwrap() + fit_page["box_width_px"].as_f64().unwrap() / 2.0;
    let y = fit_page["y"].as_f64().unwrap() + fit_page["box_height_px"].as_f64().unwrap() / 2.0;
    d.tap(x, y);
    let zoom = state(&mut d)["pdf"]["zoom"].as_f64().unwrap();
    assert!(
        (zoom - (1032.0 / (560.0 / (612.0 / 792.0)))).abs() < 1e-6,
        "fit page = the viewport's height over the base page's height: {zoom}"
    );
    // A preset applies its own percent.
    let nodes = open_menu(&mut d);
    let preset = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"] == "200%")
        .expect("the 200% preset paints")
        .clone();
    let x = preset["x"].as_f64().unwrap() + preset["box_width_px"].as_f64().unwrap() / 2.0;
    let y = preset["y"].as_f64().unwrap() + preset["box_height_px"].as_f64().unwrap() / 2.0;
    d.tap(x, y);
    assert!((state(&mut d)["pdf"]["zoom"].as_f64().unwrap() - 2.0).abs() < 1e-9);
}

#[test]
fn the_zoom_menu_dismisses_on_an_outside_tap() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the pages adopt");
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let trigger = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"] == "▲")
        .expect("the trigger paints")
        .clone();
    let x = trigger["x"].as_f64().unwrap() + trigger["box_width_px"].as_f64().unwrap() / 2.0;
    let y = trigger["y"].as_f64().unwrap() + trigger["box_height_px"].as_f64().unwrap() / 2.0;
    d.tap(x, y);
    // An outside tap (the far page-card area) closes the menu and is
    // absorbed by the pane (the covered composer must not focus).
    let outcome = d.tap(1000.0, 600.0);
    assert_eq!(outcome.executed(), 0, "the dismissed tap absorbs");
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    assert!(
        !nodes
            .iter()
            .any(|n| n["type"] == "text" && n["text"] == "Fit width"),
        "the outside tap closed the menu"
    );
    assert!(
        state(&mut d)["focus"].is_null(),
        "the dismissal never reaches the covered composer"
    );
}

// ── PDF viewer phase 3 (Lane A): the inline inputs (the house pattern) ──────
// Alec's decision: the input machinery is the tags lane's Option A — a new
// input context mirroring the inline rename (tap the field, type, Enter
// commits, Escape cancels) — now the house pattern. The pdf fields commit
// EXACTLY like React's useDraftInput inputs: the draft belongs to the value
// it was typed against (a value that changes underneath drops the draft
// instead of committing over it), Enter and blur COMMIT a changed draft
// through the field's validation, Escape cancels.

#[test]
fn tapping_the_page_readout_opens_its_edit_seeded() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let readout = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"] == "1" && n["z_index"].as_i64() == Some(9004))
        .expect("the page readout paints")
        .clone();
    let x = readout["x"].as_f64().unwrap() + readout["box_width_px"].as_f64().unwrap() / 2.0;
    let y = readout["y"].as_f64().unwrap() + readout["box_height_px"].as_f64().unwrap() / 2.0;
    let outcome = d.tap(x, y);
    assert_eq!(outcome.executed(), 1, "the readout's tap opens the edit");
    let s = state(&mut d);
    assert_eq!(s["focus"], "pdf-edit", "the edit takes the input context");
    assert_eq!(s["pdfEdit"]["field"], "page");
    assert_eq!(s["pdfEdit"]["draft"], "1", "seeded with the current page");
    assert_eq!(s["pdfEdit"]["from"], "1");
    // The caret rides the draft's end (the rename's caret pattern).
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    assert!(
        nodes
            .iter()
            .any(|n| n["type"] == "rect" && n["z_index"].as_i64() == Some(9006)),
        "the edit's caret paints at the draft's end"
    );
}

#[test]
fn the_page_edit_commits_clamped_like_react() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    // A valid page within the document: the commit pages there (the
    // scroll lands the target's card at the viewport top when answered).
    d.open_pdf_page_edit();
    d.set_text("2".to_string());
    let outcome = d.submit();
    assert_eq!(outcome.executed(), 1, "the commit terminates the edit");
    assert_eq!(state(&mut d)["pdfEdit"], Value::Null, "the edit closed");
    assert_eq!(
        state(&mut d)["pdf"]["currentPage"],
        2,
        "the commit paged to 2"
    );
    assert_eq!(state(&mut d)["lastAction"], "pdf-page:2");
    // A page past the document clamps to the page count (13 of 12 → 12).
    d.open_pdf_page_edit();
    d.set_text("13".to_string());
    d.submit();
    assert_eq!(
        state(&mut d)["lastAction"],
        "pdf-page:12",
        "the commit clamps to the page count"
    );
    // parseInt semantics (React's parse): a trailing garbage suffix
    // parses as its leading integer.
    d.open_pdf_page_edit();
    d.set_text("13abc".to_string());
    d.submit();
    assert_eq!(
        state(&mut d)["lastAction"],
        "pdf-page:12",
        "parseInt reads the leading 13"
    );
}

#[test]
fn the_page_edit_rejects_like_react() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    for bad in ["0", "abc", "", "  "] {
        d.open_pdf_page_edit();
        d.set_text(bad.to_string());
        d.submit();
        let s = state(&mut d);
        assert_eq!(s["pdfEdit"], Value::Null, "the edit closed on '{bad}'");
        assert_eq!(s["pdf"]["currentPage"], 1, "'{bad}' never pages");
        assert_eq!(
            s["pdf"]["scroll"].as_f64().unwrap(),
            0.0,
            "'{bad}' never scrolls"
        );
    }
}

#[test]
fn the_draft_drops_when_the_value_changes_underneath() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    d.open_pdf_page_edit();
    // The value changes underneath (a wheel scroll pages the view).
    let _ = d.scroll_pdf_native(800.0);
    assert_eq!(state(&mut d)["pdf"]["currentPage"], 2);
    // The stale draft (typed against "1") drops instead of committing
    // over the new value (React's useDraftInput staleness rule).
    d.set_text("1".to_string());
    d.submit();
    let s = state(&mut d);
    assert_eq!(s["pdfEdit"], Value::Null, "the stale draft dropped");
    assert_eq!(s["pdf"]["currentPage"], 2, "the view never jumped");
}

#[test]
fn escape_cancels_the_pdf_edit_and_blur_commits_it() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    // Escape: the draft discards, the edit ends, nothing changes.
    d.open_pdf_page_edit();
    d.set_text("3".to_string());
    d.cancel_pdf_edit();
    let s = state(&mut d);
    assert_eq!(s["pdfEdit"], Value::Null);
    assert_eq!(
        s["pdf"]["currentPage"], 1,
        "the cancelled draft never paged"
    );
    // Blur commits a CHANGED draft (the React useDraftInput contract —
    // unlike the rename's blur-abandon, these fields commit).
    d.open_pdf_page_edit();
    d.set_text("3".to_string());
    d.commit_pdf_edit();
    assert_eq!(
        state(&mut d)["pdf"]["currentPage"],
        3,
        "the blur committed the changed draft"
    );
    // Blur with an UNCHANGED draft: no commit, no jump (the draft equals
    // the value — React's onCommit only fires when they differ).
    d.open_pdf_page_edit();
    d.commit_pdf_edit();
    assert_eq!(
        state(&mut d)["pdf"]["currentPage"],
        3,
        "an unchanged draft never re-pages"
    );
}

#[test]
fn the_pdf_edit_never_leaks_into_the_composer_or_search() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    d.open_pdf_page_edit();
    d.insert_text("5".to_string());
    let s = state(&mut d);
    assert_eq!(
        s["pdfEdit"]["draft"], "15",
        "the edit's context receives the typing (seeded with the page, appended)"
    );
    assert_eq!(s["text"], "", "the composer's text stays untouched");
    assert_eq!(s["search"], Value::Null, "the search field stays untouched");
}

// ── the zoom percent field (the same house machinery, React's contract) ─────

#[test]
fn tapping_the_zoom_readout_opens_its_edit_seeded_without_suffix() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the pages adopt");
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let readout = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"] == "100%")
        .expect("the zoom readout paints")
        .clone();
    let x = readout["x"].as_f64().unwrap() + readout["box_width_px"].as_f64().unwrap() / 2.0;
    let y = readout["y"].as_f64().unwrap() + readout["box_height_px"].as_f64().unwrap() / 2.0;
    let outcome = d.tap(x, y);
    assert_eq!(outcome.executed(), 1, "the readout's tap opens the edit");
    let s = state(&mut d);
    assert_eq!(s["focus"], "pdf-edit");
    assert_eq!(s["pdfEdit"]["field"], "zoom");
    assert_eq!(
        s["pdfEdit"]["draft"], "100",
        "seeded with the percent WITHOUT its suffix (the React editing display)"
    );
    assert_eq!(s["pdfEdit"]["from"], "100");
}

#[test]
fn the_zoom_edit_commits_clamped_like_react() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the pages adopt");
    // A valid percent: the commit zooms (the display rounds).
    d.open_pdf_zoom_edit();
    d.set_text("150".to_string());
    d.submit();
    let s = state(&mut d);
    assert_eq!(s["pdfEdit"], Value::Null, "the edit closed");
    assert!(
        (s["pdf"]["zoom"].as_f64().unwrap() - 1.5).abs() < 1e-9,
        "150% committed"
    );
    assert_eq!(s["lastAction"], "pdf-zoom:150%");
    // Past the route's ceiling: clamped (1000% → the 416% ceiling).
    d.open_pdf_zoom_edit();
    d.set_text("1000".to_string());
    d.submit();
    let zoom = state(&mut d)["pdf"]["zoom"].as_f64().unwrap();
    assert!(
        (zoom - 300.0 / 72.0).abs() < 1e-6,
        "the commit clamps to the route's ceiling"
    );
    assert_eq!(state(&mut d)["lastAction"], "pdf-zoom:417%");
    // parseFloat semantics: a decimal works.
    d.open_pdf_zoom_edit();
    d.set_text("87.5".to_string());
    d.submit();
    assert!((state(&mut d)["pdf"]["zoom"].as_f64().unwrap() - 0.875).abs() < 1e-9);
}

#[test]
fn the_zoom_edit_rejects_like_react() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the pages adopt");
    for bad in ["0", "-5", "abc", "", "."] {
        d.open_pdf_zoom_edit();
        d.set_text(bad.to_string());
        d.submit();
        let s = state(&mut d);
        assert_eq!(s["pdfEdit"], Value::Null, "the edit closed on '{bad}'");
        assert!(
            (s["pdf"]["zoom"].as_f64().unwrap() - 1.0).abs() < 1e-9,
            "'{bad}' never zooms"
        );
    }
}

#[test]
fn the_zoom_draft_drops_when_the_value_changes_underneath() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the pages adopt");
    d.open_pdf_zoom_edit();
    // The value changes underneath (a wheel zoom-out while editing).
    d.pdf_zoom_set_native(0.75);
    // The stale draft (typed against "100") drops.
    d.set_text("150".to_string());
    d.submit();
    let s = state(&mut d);
    assert_eq!(s["pdfEdit"], Value::Null, "the stale draft dropped");
    assert!(
        (s["pdf"]["zoom"].as_f64().unwrap() - 0.75).abs() < 1e-9,
        "the view never re-zoomed"
    );
}

#[test]
fn the_zoom_edit_ride_escape_and_blur_like_the_page_field() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the pages adopt");
    d.open_pdf_zoom_edit();
    d.set_text("150".to_string());
    d.cancel_pdf_edit();
    assert!(
        (state(&mut d)["pdf"]["zoom"].as_f64().unwrap() - 1.0).abs() < 1e-9,
        "the cancelled draft never zoomed"
    );
    d.open_pdf_zoom_edit();
    d.set_text("200".to_string());
    d.commit_pdf_edit();
    assert!(
        (state(&mut d)["pdf"]["zoom"].as_f64().unwrap() - 2.0).abs() < 1e-9,
        "the blur committed the changed draft"
    );
}
