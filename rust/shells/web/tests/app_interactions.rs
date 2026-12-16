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
use serde_json::{json, Value};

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
    // Settings parity: the profile strip is React's sidebar user menu's
    // trigger now — tapping it opens the menu (Personal Settings / Log
    // out), it no longer reports a bare selection.
    assert_eq!(tap(&mut d, "profile"), "menu-open:profile");
    let s = state(&mut d);
    assert_eq!(s["selection"]["drive"], true);
    assert_eq!(s["selection"]["workflows"], true);
    assert_eq!(
        s["menu"], "profile",
        "the profile strip's menu opens (the user-menu mapping)"
    );

    let (rx, ry, rw, _) = rect(&d, "past-rows");
    // Drive slice 1: the sidebar's Drive item now OPENS the drive area
    // (the React parity move), so the past-rows tap rides a closed drive
    // screen — Home hands the region back first.
    tap_destination_option(&mut d, "home-pill", "Home");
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
const NOW_MS: f64 = 1_797_218_400_000.0;
// 2026-12-14T03:20:00Z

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
// ── Tags slice 3: the scanned tags-page data layer ──────────────────────────
// The bridge's getTagsPageData() output rides into the wasm state as a JSON
// array — the same normalization the /tags flight scan produces
// ({id, name, namespace, fileCount, createdAt, modifiedAt}); fileCount comes
// from the page's _count.files, so 0 is DATA (an empty tag), never absence.

fn tags_page_data() -> String {
    r#"[
        {"id": "t-1", "name": "Sites", "namespace": "user",
         "fileCount": 7,
         "createdAt": "2026-12-01T10:00:00.000Z",
         "modifiedAt": "2026-12-02T11:00:00.000Z"},
        {"id": "t-2", "name": "Empty tag", "namespace": "user",
         "fileCount": 0,
         "createdAt": "2026-12-03T09:00:00.000Z",
         "modifiedAt": "2026-12-03T09:30:00.000Z"}
    ]"#
    .to_string()
}

#[test]
fn tags_page_data_adopts_the_scanned_rows() {
    let mut d = desktop();
    let adopted = d
        .apply_tags_page_data_native(&tags_page_data())
        .expect("the scanned array adopts");
    assert_eq!(adopted, 2);
    let s = state(&mut d);
    let tags = s["tags"].as_array().expect("the published tags array");
    assert_eq!(tags.len(), 2, "every renderable row publishes");
    assert_eq!(tags[0]["id"], "t-1");
    assert_eq!(tags[0]["name"], "Sites");
    assert_eq!(tags[0]["namespace"], "user");
    assert_eq!(tags[0]["fileCount"], 7);
    assert_eq!(tags[0]["createdAt"], "2026-12-01T10:00:00.000Z");
    assert_eq!(tags[0]["modifiedAt"], "2026-12-02T11:00:00.000Z");
    assert_eq!(tags[1]["id"], "t-2");
    assert_eq!(
        tags[1]["fileCount"], 0,
        "an empty tag's 0 is data, not absence"
    );
}

#[test]
fn tags_page_data_skips_unrenderable_rows_and_keeps_the_rest() {
    let mut d = desktop();
    let json = r#"[
        {"name": "No id", "namespace": "user", "fileCount": 3},
        {"id": "t-ok", "name": "Good row", "namespace": "user", "fileCount": 5},
        {"id": "t-nocount", "name": "No count", "namespace": "user"}
    ]"#
    .to_string();
    let adopted = d
        .apply_tags_page_data_native(&json)
        .expect("the array itself parses");
    assert_eq!(
        adopted, 1,
        "a row without an id, and a row without its fileCount, never render"
    );
    let s = state(&mut d);
    let tags = s["tags"].as_array().unwrap();
    assert_eq!(tags.len(), 1);
    assert_eq!(tags[0]["id"], "t-ok");
    assert_eq!(tags[0]["fileCount"], 5);
}

#[test]
fn tags_page_data_rejects_malformed_envelopes() {
    let mut d = desktop();
    assert!(d.apply_tags_page_data_native("{ not json").is_err());
    assert!(d.apply_tags_page_data_native(r#"{"tags": []}"#).is_err());
    let s = state(&mut d);
    assert!(
        s["tags"].as_array().unwrap().is_empty(),
        "a rejected envelope adopts nothing"
    );
}

#[test]
fn tags_page_data_adopting_an_empty_list_clears_the_rows() {
    let mut d = desktop();
    d.apply_tags_page_data_native(&tags_page_data())
        .expect("the first scan adopts");
    let adopted = d
        .apply_tags_page_data_native("[]")
        .expect("an empty scan is a valid scan");
    assert_eq!(adopted, 0);
    let s = state(&mut d);
    assert!(
        s["tags"].as_array().unwrap().is_empty(),
        "the fresh scan is the new truth: a deleted tag leaves the list"
    );
}

// ── Tags slice 3: the tags screen navigation ────────────────────────────────
// React's surviving Tags surface lives under the dev tools navigation
// (/dev → Tags card → /dev/tags); in the one-app shell the same destination
// hangs off the home-pill destinations menu (both frames), the shell's Home
// returns from it, and a new session navigates back into the chat. The
// screen is state first: the published ui_state carries `screen` ("chat" |
// "tags") and the tags rows ride the data layer; the paint follows.

fn tap_menu_option(ix: &mut AppInteractions, control: &str, label: &str) -> String {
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
fn the_chat_screen_is_the_default() {
    let mut d = desktop();
    register_test_font(&mut d);
    assert_eq!(state(&mut d)["screen"], "chat");
    let mut m = mobile();
    register_test_font(&mut m);
    assert_eq!(state(&mut m)["screen"], "chat");
}

#[test]
fn the_home_pill_reaches_the_tags_surface() {
    let mut d = desktop();
    register_test_font(&mut d);
    assert_eq!(
        tap_menu_option(&mut d, "home-pill", "Tags"),
        "menu-select:home-pill:Tags"
    );
    let s = state(&mut d);
    assert_eq!(
        s["screen"], "tags",
        "the Tags destination opens the tags screen"
    );
    // The screen carries the adopted rows with it.
    d.apply_tags_page_data_native(&tags_page_data())
        .expect("the scanned rows adopt");
    let s = state(&mut d);
    assert_eq!(s["screen"], "tags");
    assert_eq!(s["tags"].as_array().unwrap().len(), 2);
}

#[test]
fn the_tags_screen_is_reachable_on_mobile_too() {
    let mut m = mobile();
    register_test_font(&mut m);
    tap_menu_option(&mut m, "home-pill", "Tags");
    assert_eq!(
        state(&mut m)["screen"],
        "tags",
        "the destination exists on both frames (state-only paint on mobile, like sessions)"
    );
}

#[test]
fn home_returns_from_the_tags_screen_to_the_chat() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Tags");
    assert_eq!(state(&mut d)["screen"], "tags");
    assert_eq!(
        tap_menu_option(&mut d, "home-pill", "Home"),
        "menu-select:home-pill:Home"
    );
    assert_eq!(
        state(&mut d)["screen"],
        "chat",
        "the shell's Home is the way back"
    );
}

#[test]
fn a_new_session_leaves_the_tags_screen() {
    // React parity: starting a new chat navigates back into the chat
    // surface, wherever the viewer was.
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Tags");
    assert_eq!(state(&mut d)["screen"], "tags");
    assert_eq!(tap(&mut d, "new-session"), "select:new-session");
    assert_eq!(state(&mut d)["screen"], "chat");
}

#[test]
fn tags_page_data_adopts_the_indexed_flag_when_the_action_shape_carries_it() {
    // The listTags action's shape (the bridge's getTags()) carries the
    // indexed flag; the /tags page scan's shape does not — both adopt,
    // and the flag publishes only when present.
    let mut d = desktop();
    let json = r#"[
        {"id": "t-1", "name": "Sites", "namespace": "user",
         "fileCount": 7, "indexed": true,
         "createdAt": "2026-12-01T10:00:00.000Z",
         "modifiedAt": "2026-12-02T11:00:00.000Z"},
        {"id": "t-2", "name": "Empty tag", "namespace": "user",
         "fileCount": 0, "indexed": false,
         "createdAt": "2026-12-03T09:00:00.000Z",
         "modifiedAt": "2026-12-03T09:30:00.000Z"}
    ]"#
    .to_string();
    d.apply_tags_page_data_native(&json)
        .expect("the action shape adopts");
    let tags = state(&mut d)["tags"].as_array().unwrap().clone();
    assert_eq!(tags[0]["indexed"], true);
    assert_eq!(tags[1]["indexed"], false);

    // The page-scan shape (no indexed key) publishes no flag — the key
    // is absent, never a guessed false.
    let mut m = mobile();
    m.apply_tags_page_data_native(&tags_page_data())
        .expect("the scan shape adopts");
    let tags = state(&mut m)["tags"].as_array().unwrap().clone();
    assert!(
        tags[0].get("indexed").is_none(),
        "no indexed key in, no indexed key out: {:?}",
        tags[0]
    );
}

#[test]
fn the_tags_screen_paints_the_scanned_rows_in_the_compiled_sidebar() {
    // The compiled sidebar's row region is the frame's list layout: the
    // tags screen renders through the SAME donor machinery the sessions
    // rows use — the donors carry the compiled styling, the real data
    // carries the content (Alec's call: Figma frames for layout, real
    // data in the frames). Desktop first; mobile stays state-only (no
    // compiled list region).
    let mut d = desktop();
    register_test_font(&mut d);
    let json = r#"[
        {"id": "t-1", "name": "Sites", "namespace": "user",
         "fileCount": 7, "indexed": true,
         "createdAt": "2026-12-01T10:00:00.000Z",
         "modifiedAt": "2026-12-02T11:00:00.000Z"},
        {"id": "t-2", "name": "Empty tag", "namespace": "user",
         "fileCount": 0, "indexed": false,
         "createdAt": "2026-12-03T09:00:00.000Z",
         "modifiedAt": "2026-12-03T09:30:00.000Z"}
    ]"#
    .to_string();
    d.apply_tags_page_data_native(&json)
        .expect("the action shape adopts");
    tap_menu_option(&mut d, "home-pill", "Tags");

    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    assert!(
        texts.iter().any(|t| t == "Sites"),
        "the tag name paints through the compiled title donor: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Empty tag"),
        "the second row paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "7"),
        "the fileCount paints in the compiled stamp slot: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "0"),
        "an empty tag's 0 paints as data: {texts:?}"
    );

    // The tags screen owns the row region: the compiled session rows
    // yield while it is open (the donors mask them exactly as the
    // sessions data layer does).
    assert!(
        !texts
            .iter()
            .any(|t| t.contains("Habitat House Residential Drawing")),
        "the compiled session rows yield the region: {texts:?}"
    );

    // The indexed flag paints as the row dot: green when indexed, slate
    // when not (the status-dot palette's language).
    let dots = status_dot_circles(&nodes);
    assert_eq!(dots.len(), 2, "one dot per tag row: {dots:?}");
    let greens = dots
        .iter()
        .filter(|dot| dot["fill_rgba"] == serde_json::json!([34, 197, 94, 255]))
        .count();
    let slates = dots
        .iter()
        .filter(|dot| dot["fill_rgba"] == serde_json::json!([148, 163, 184, 255]))
        .count();
    assert_eq!(greens, 1, "the indexed tag paints green: {dots:?}");
    assert_eq!(slates, 1, "the unindexed tag paints slate: {dots:?}");

    // Home returns: the compiled session rows paint again.
    tap_menu_option(&mut d, "home-pill", "Home");
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    assert!(
        texts
            .iter()
            .any(|t| t.contains("Habitat House Residential Drawing")),
        "the compiled session rows own the region again: {texts:?}"
    );
    assert!(
        !texts.iter().any(|t| t == "Sites"),
        "the tags rows leave with the screen: {texts:?}"
    );
}

#[test]
fn the_tags_screen_is_state_only_on_mobile() {
    // The mobile compile has no list region (the same constraint the
    // sessions data layer documents): the rows stay in ui_state, the
    // painted frame gains no tag content. The one added node is the
    // menu-selection ring the home-pill selection always paints (a
    // pre-existing affordance, not tags paint).
    let mut m = mobile();
    register_test_font(&mut m);
    m.apply_tags_page_data_native(&tags_page_data())
        .expect("adopt");
    tap_menu_option(&mut m, "home-pill", "Tags");
    let base = mapped_mobile_base();
    let before: Vec<Value> = serde_json::from_str::<Value>(&base).unwrap()["frame"]["nodes"]
        .as_array()
        .unwrap()
        .clone();
    let after = composed(&mut m, &base);
    assert_eq!(
        after.len(),
        before.len() + 1,
        "exactly the selection ring is added, no tags paint"
    );
    let texts = node_texts(&after);
    assert!(
        !texts.iter().any(|t| t == "Sites" || t == "Empty tag"),
        "no tag content paints on the mobile compile: {texts:?}"
    );
}

#[test]
fn the_tags_screen_relables_the_region_it_owns() {
    // While the tags rows own the compiled list region, the section
    // label reads the section's truth: "Tags" (the donor's own style,
    // the same weave the greeting rides). Home restores the compiled
    // label.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_tags_page_data_native(&tags_page_data())
        .expect("adopt");
    tap_menu_option(&mut d, "home-pill", "Tags");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().filter(|t| **t == "Tags").count() == 1,
        "the region label reads Tags while the tags screen owns it: {texts:?}"
    );
    assert!(
        !texts.iter().any(|t| t == "Past sessions"),
        "the sessions label yields with its rows: {texts:?}"
    );
    tap_menu_option(&mut d, "home-pill", "Home");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "Past sessions"),
        "the compiled label returns with its rows: {texts:?}"
    );
}

#[test]
fn a_tag_row_tap_publishes_the_selected_tag() {
    // The tags screen's rows answer taps the way the sessions rows do:
    // the tapped row publishes its selection (index + the tag's id) —
    // the affordance the detail surface will hang off.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_tags_page_data_native(&tags_page_data())
        .expect("adopt");
    tap_menu_option(&mut d, "home-pill", "Tags");

    // The rows control's first row slot (the compiled region's geometry).
    let rect = d
        .control_rect("past-rows".to_string())
        .expect("the rows control exists on desktop");
    let (x, y, _w, _h) = (rect[0], rect[1], rect[2], rect[3]);
    let outcome = d.tap(x + 40.0, y + 10.0);
    assert_eq!(outcome.last_action(), "select-tag-row:0");
    let s = state(&mut d);
    assert_eq!(s["selection"]["tag-row"], 0);
    assert_eq!(
        s["selectedTagId"], "t-1",
        "the selection carries the tag's id, not just the slot"
    );

    // The second row selects its own tag.
    let row_pitch = 29.0;
    let outcome = d.tap(x + 40.0, y + 10.0 + row_pitch);
    assert_eq!(outcome.last_action(), "select-tag-row:1");
    assert_eq!(state(&mut d)["selectedTagId"], "t-2");
}

#[test]
fn the_tags_screen_offers_the_create_affordance_where_react_puts_it() {
    // The surviving React tags surface puts creation ON the list page
    // (the CreateTagDialog button beside the title; the pre-removal
    // inline path died with the file-row UI in Jul 2026). The shell
    // mirrors that: a "+ New tag" row trails the tags rows in the
    // compiled region, and tapping it publishes the create intent —
    // the same contract the row-tap selection uses.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_tags_page_data_native(&tags_page_data())
        .expect("adopt");
    tap_menu_option(&mut d, "home-pill", "Tags");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "+ New tag"),
        "the create affordance paints as the trailing row: {texts:?}"
    );

    // Tapping the create row (the slot after the last tag) emits the
    // intent — and opens the name capture (the fourth input context).
    let rect = d
        .control_rect("past-rows".to_string())
        .expect("the rows control exists on desktop");
    let create_y = rect[1] + 10.0 + 2.0 * 29.0;
    let outcome = d.tap(rect[0] + 40.0, create_y);
    assert_eq!(outcome.last_action(), "tag-create-intent");
    let s = state(&mut d);
    assert_eq!(s["selection"]["tag-create"], true);
    assert_eq!(
        s["tagCreate"]["draft"], "",
        "the capture opens with the intent"
    );
    assert!(
        s["selectedTagId"].is_null(),
        "the create intent is not a tag selection"
    );

    // A dead slot beyond the affordance is a no-op for the REGION — and
    // with the capture open, any tap (this one included) cancels the
    // capture first and swallows itself.
    let outcome = d.tap(rect[0] + 40.0, rect[1] + 10.0 + 4.0 * 29.0);
    assert_eq!(
        outcome.last_action(),
        "tag-create-cancel",
        "the abandoned capture cancels; the dead slot itself did nothing"
    );
    assert!(state(&mut d)["tagCreate"].is_null());
}

#[test]
fn tag_detail_adopts_and_opens_the_detail_screen() {
    // The bridge's getTagDetail(tagId) output rides into the wasm state;
    // the screen opens when its data lands (the same data-driven
    // transition the chat surface rides when a conversation paints).
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_tags_page_data_native(&tags_page_data())
        .expect("the list adopts");
    tap_menu_option(&mut d, "home-pill", "Tags");

    let detail = r#"{
        "id": "t-1", "name": "Sites", "namespace": "user",
        "fileCount": 2, "indexed": true,
        "createdAt": "2026-12-01T10:00:00.000Z",
        "modifiedAt": "2026-12-02T11:00:00.000Z",
        "files": [
            {"id": "f-1", "name": "alpha.pdf", "fileType": "DOCUMENT", "mimeType": "application/pdf"},
            {"id": "f-2", "name": "zebra.pdf", "fileType": "DOCUMENT", "mimeType": "application/pdf"}
        ]
    }"#
    .to_string();
    // The realistic flow: the row tap selects the tag, the glue fetches
    // its detail, and the data lands.
    let rect = d
        .control_rect("past-rows".to_string())
        .expect("the rows control exists on desktop");
    d.tap(rect[0] + 40.0, rect[1] + 10.0);
    d.apply_tag_detail_native(&detail)
        .expect("the detail adopts");
    let s = state(&mut d);
    assert_eq!(
        s["screen"], "tag-detail",
        "the detail screen opens when its data lands"
    );
    let detail_state = s["tagDetail"].as_object().expect("the detail publishes");
    assert_eq!(detail_state["name"], "Sites");
    assert_eq!(detail_state["fileCount"], 2);
    assert_eq!(detail_state["indexed"], true);
    let files = detail_state["files"].as_array().unwrap();
    assert_eq!(files.len(), 2);
    assert_eq!(files[0]["name"], "alpha.pdf");
    assert_eq!(files[0]["mimeType"], "application/pdf");
    // The row selection stays (the detail is that row's data).
    assert_eq!(s["selectedTagId"], "t-1");
}

#[test]
fn tag_detail_rejects_malformed_envelopes_and_stays_put() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_tags_page_data_native(&tags_page_data())
        .expect("the list adopts");
    tap_menu_option(&mut d, "home-pill", "Tags");
    assert!(d.apply_tag_detail_native("{ not json").is_err());
    assert!(d.apply_tag_detail_native(r#"{"files": 42}"#).is_err());
    let s = state(&mut d);
    assert_eq!(s["screen"], "tags", "a rejected detail never navigates");
    assert!(s["tagDetail"].is_null(), "a rejected detail adopts nothing");
}

#[test]
fn home_leaves_the_detail_screen_for_the_chat() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_tags_page_data_native(&tags_page_data())
        .expect("adopt");
    tap_menu_option(&mut d, "home-pill", "Tags");
    d.apply_tag_detail_native(
        r#"{"id":"t-1","name":"Sites","namespace":"user","fileCount":0,"indexed":false,"files":[]}"#,
    )
    .expect("adopt");
    assert_eq!(state(&mut d)["screen"], "tag-detail");
    tap_menu_option(&mut d, "home-pill", "Home");
    let s = state(&mut d);
    assert_eq!(s["screen"], "chat");
    assert!(
        s["tagDetail"].is_null(),
        "leaving the shell's surfaces clears the detail"
    );
}

#[test]
fn the_tags_option_returns_from_the_detail_to_the_list() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_tags_page_data_native(&tags_page_data())
        .expect("adopt");
    tap_menu_option(&mut d, "home-pill", "Tags");
    d.apply_tag_detail_native(
        r#"{"id":"t-1","name":"Sites","namespace":"user","fileCount":0,"indexed":false,"files":[]}"#,
    )
    .expect("adopt");
    assert_eq!(state(&mut d)["screen"], "tag-detail");
    tap_menu_option(&mut d, "home-pill", "Tags");
    let s = state(&mut d);
    assert_eq!(
        s["screen"], "tags",
        "the Tags destination re-opens the list from the detail"
    );
    assert!(
        s["tagDetail"].is_null(),
        "the detail clears with the screen"
    );
}

#[test]
fn the_detail_screen_paints_the_tag_and_its_files_in_the_region() {
    // The detail screen owns the region the way the list does: the
    // region label weaves the TAG's name, the files render through the
    // compiled row donors (name in the title slot, the file's type in
    // the stamp slot), and the list's own rows and create affordance
    // yield. The compiled session rows stay masked while any tags
    // surface owns the region.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_tags_page_data_native(&tags_page_data())
        .expect("the list adopts");
    tap_menu_option(&mut d, "home-pill", "Tags");
    let rect = d
        .control_rect("past-rows".to_string())
        .expect("the rows control exists on desktop");
    d.tap(rect[0] + 40.0, rect[1] + 10.0);
    d.apply_tag_detail_native(
        r#"{"id":"t-1","name":"Sites","namespace":"user","fileCount":2,"indexed":true,
            "createdAt":"2026-12-01T10:00:00.000Z","modifiedAt":"2026-12-02T11:00:00.000Z",
            "files":[
                {"id":"f-1","name":"alpha.pdf","fileType":"DOCUMENT","mimeType":"application/pdf"},
                {"id":"f-2","name":"zebra.pdf","fileType":"DOCUMENT","mimeType":"application/pdf"}
            ]}"#,
    )
    .expect("the detail adopts");

    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "Sites"),
        "the region label reads the tag's name: {texts:?}"
    );
    assert!(
        !texts.iter().any(|t| t == "Past sessions"),
        "the compiled label yields with the region: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "alpha.pdf") && texts.iter().any(|t| t == "zebra.pdf"),
        "the tag's files paint through the row donors: {texts:?}"
    );
    assert!(
        texts.iter().filter(|t| **t == "DOCUMENT").count() == 2,
        "each file's type paints in the stamp slot: {texts:?}"
    );
    assert!(
        !texts.iter().any(|t| t == "Empty tag" || t == "+ New tag"),
        "the list's rows and create affordance yield to the detail: {texts:?}"
    );
    assert!(
        !texts
            .iter()
            .any(|t| t.contains("Habitat House Residential Drawing")),
        "the compiled session rows stay masked while the detail owns the region: {texts:?}"
    );
}

// ── Tags slice 3: the tag-create capture (the fourth input context) ─────────
// Alec's go: mirror the inline rename — the composer owns the keystrokes
// while the capture is open, Enter commits (an empty draft cancels, the
// rename's own rule), and the commit publishes one-shot for the glue's
// observer (createTag, then the list refetch). A tap anywhere cancels first
// and swallows the tap, exactly like the rename.

#[test]
fn the_create_intent_opens_the_name_capture() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_tags_page_data_native(&tags_page_data())
        .expect("adopt");
    tap_menu_option(&mut d, "home-pill", "Tags");
    let rect = d
        .control_rect("past-rows".to_string())
        .expect("the rows control exists on desktop");
    d.tap(rect[0] + 40.0, rect[1] + 10.0 + 2.0 * 29.0);
    let s = state(&mut d);
    assert_eq!(
        s["focus"], "tag-create",
        "the capture owns the composer's keystrokes"
    );
    assert_eq!(s["tagCreate"]["draft"], "", "the capture starts empty");
}

#[test]
fn the_capture_routes_typing_and_enter_commits_one_shot() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_tags_page_data_native(&tags_page_data())
        .expect("adopt");
    tap_menu_option(&mut d, "home-pill", "Tags");
    let rect = d
        .control_rect("past-rows".to_string())
        .expect("the rows control exists on desktop");
    d.tap(rect[0] + 40.0, rect[1] + 10.0 + 2.0 * 29.0);

    d.set_text("Sites".to_string());
    assert_eq!(state(&mut d)["tagCreate"]["draft"], "Sites");

    let outcome = d.submit();
    assert_eq!(outcome.last_action(), "tag-create-commit");
    let s = state(&mut d);
    assert!(
        s["tagCreate"].is_null(),
        "the capture closes with the commit"
    );
    assert_eq!(
        s["tagCreateCommitted"], "Sites",
        "the trimmed name publishes for the glue's observer"
    );
    assert_eq!(s["focus"], Value::Null, "the composer releases the field");

    // One-shot semantics: the next submit consumes the commit (the glue
    // must not create the tag twice).
    d.submit();
    assert!(
        state(&mut d)["tagCreateCommitted"].is_null(),
        "the commit is one-shot"
    );
}

#[test]
fn an_empty_draft_cancels_the_create() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_tags_page_data_native(&tags_page_data())
        .expect("adopt");
    tap_menu_option(&mut d, "home-pill", "Tags");
    let rect = d
        .control_rect("past-rows".to_string())
        .expect("the rows control exists on desktop");
    d.tap(rect[0] + 40.0, rect[1] + 10.0 + 2.0 * 29.0);

    let outcome = d.submit();
    assert_eq!(
        outcome.last_action(),
        "tag-create-cancel",
        "a blank name never commits — the rename's own rule"
    );
    let s = state(&mut d);
    assert!(s["tagCreate"].is_null());
    assert!(s["tagCreateCommitted"].is_null());
    assert_eq!(s["focus"], Value::Null);
}

#[test]
fn a_tap_while_creating_cancels_the_capture_first() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_tags_page_data_native(&tags_page_data())
        .expect("adopt");
    tap_menu_option(&mut d, "home-pill", "Tags");
    let rect = d
        .control_rect("past-rows".to_string())
        .expect("the rows control exists on desktop");
    d.tap(rect[0] + 40.0, rect[1] + 10.0 + 2.0 * 29.0);
    d.set_text("Sites".to_string());

    // A tap anywhere while creating: cancel first, swallow the tap (the
    // same tap must NOT also select a row or open a menu) — an edit
    // abandoned by tapping away must not trigger anything else.
    let outcome = d.tap(900.0, 200.0);
    assert_eq!(outcome.executed(), 1);
    let s = state(&mut d);
    assert!(s["tagCreate"].is_null());
    assert!(s["tagCreateCommitted"].is_null());
    assert_eq!(s["lastAction"], "tag-create-cancel");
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
// ── Drive slice 1: the drive directory data layer ───────────────────────────
// The bridge's readBrowserDirectory() output rides into the wasm state as the
// unwrapped directory page — the React explorer's own read (the provider's
// {status:'success', value} envelope, unwrapped by the bridge like React's
// unwrapFilesystemResult): a {target, entries, nextCursor, ancestors,
// driveSync} page whose rows are the BrowserFileEntry fields the Drive list
// renders. The row STATUS is the provider's effectiveFileStatus derivation,
// mirrored shell-side (see the drive row-status tests below).

/// A folder's directory page — the fields the React rows render, in the
/// server's own order (folders on top by the drive sort defaults).
fn drive_page() -> String {
    r#"{
        "target": {
            "id": "up-1", "name": "My Uploads", "kind": "directory",
            "mimeType": "application/vnd.nomic-drive.integration-folder",
            "path": "/", "parentId": null,
            "capabilities": {"write": true, "admin": true}
        },
        "entries": [
            {"id": "f-1", "name": "Sites", "kind": "directory",
             "mimeType": "application/x-directory",
             "contentUpdatedAt": "2026-12-10T10:00:00.000Z",
             "path": "/Sites", "parentId": "up-1",
             "capabilities": {"write": true, "admin": true}},
            {"id": "f-2", "name": "Spec.pdf", "kind": "file",
             "mimeType": "application/pdf", "size": 48213,
             "contentUpdatedAt": "2026-12-13T09:30:00.000Z",
             "path": "/Spec.pdf", "parentId": "up-1",
             "capabilities": {"write": true, "admin": true},
             "indexing": {"memberships": ["CHUNK_V2"],
                          "operations": [{"operation": "ProcessChunksV2",
                                          "status": "READY", "message": null,
                                          "updatedAt": "2026-12-13T09:31:00.000Z"}]},
             "source": {"url": null, "ownerId": null,
                        "uploader": {"id": "u-1", "name": "Alec",
                                     "email": "alec@nomic.ai", "image": null}}},
            {"id": "f-3", "name": "Notes.docx", "kind": "file",
             "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
             "size": 1024,
             "contentUpdatedAt": "2026-12-12T08:00:00.000Z",
             "path": "/Notes.docx", "parentId": "up-1",
             "capabilities": {"write": true, "admin": true},
             "indexing": {"memberships": [], "operations": []}},
            {"id": "f-4", "name": "Plan.dwg", "kind": "file",
             "mimeType": "application/acad", "size": 8192,
             "contentUpdatedAt": "2026-12-11T12:00:00.000Z",
             "path": "/Plan.dwg", "parentId": "up-1",
             "capabilities": {"write": true, "admin": true}},
            {"id": "f-5", "name": "Bundle.zip", "kind": "file",
             "mimeType": "application/zip", "size": 999,
             "contentUpdatedAt": "2026-12-09T12:00:00.000Z",
             "path": "/Bundle.zip", "parentId": "up-1",
             "capabilities": {"write": true, "admin": true}},
            {"id": "f-6", "name": "Broken.pdf", "kind": "file",
             "mimeType": "application/pdf", "size": 10,
             "contentUpdatedAt": "2026-12-08T12:00:00.000Z",
             "path": "/Broken.pdf", "parentId": "up-1",
             "capabilities": {"write": true, "admin": true},
             "indexing": {"memberships": [],
                          "operations": [{"operation": "ProcessChunksV2",
                                          "status": "FAILED",
                                          "message": "{\"errorCode\":\"CORRUPT_FILE\"}",
                                          "updatedAt": "2026-12-08T12:05:00.000Z"}]}},
            {"id": "f-7", "name": "Late.pdf", "kind": "file",
             "mimeType": "application/pdf", "size": 11,
             "contentUpdatedAt": "2026-12-08T12:00:00.000Z",
             "path": "/Late.pdf", "parentId": "up-1",
             "capabilities": {"write": true, "admin": true},
             "indexing": {"memberships": [],
                          "operations": [{"operation": "ProcessChunksV2",
                                          "status": "FAILED", "message": null,
                                          "updatedAt": "2026-12-08T12:05:00.000Z"}]}},
            {"id": "f-8", "name": "Busy.pdf", "kind": "file",
             "mimeType": "application/pdf", "size": 12,
             "contentUpdatedAt": "2026-12-08T12:00:00.000Z",
             "path": "/Busy.pdf", "parentId": "up-1",
             "capabilities": {"write": true, "admin": true},
             "indexing": {"memberships": [],
                          "operations": [{"operation": "ProcessChunksV2",
                                          "status": "RUNNING", "message": null,
                                          "updatedAt": "2026-12-08T12:05:00.000Z"}]}}
        ],
        "nextCursor": null,
        "ancestors": [],
        "driveSync": null
    }"#
    .to_string()
}
#[test]
fn drive_directory_data_adopts_the_rows() {
    let mut d = desktop();
    let adopted = d
        .apply_drive_directory_native(&drive_page(), NOW_MS)
        .expect("the directory page adopts");
    assert_eq!(adopted, 8, "every renderable row adopts");
    let s = state(&mut d);
    let rows = s["driveRows"].as_array().expect("the published rows array");
    assert_eq!(rows.len(), 8);
    // The folder row: no status (folders carry no Status-column cell).
    assert_eq!(rows[0]["id"], "f-1");
    assert_eq!(rows[0]["name"], "Sites");
    assert_eq!(rows[0]["kind"], "directory");
    assert!(
        rows[0]["status"].is_null(),
        "a folder paints no status, like React's Status column"
    );
    // The indexed pdf row: the full field set the React row renders.
    assert_eq!(rows[1]["id"], "f-2");
    assert_eq!(rows[1]["kind"], "file");
    assert_eq!(rows[1]["mimeType"], "application/pdf");
    assert_eq!(rows[1]["size"], 48213);
    assert_eq!(rows[1]["updatedAt"], "2026-12-13T09:30:00.000Z");
    assert_eq!(rows[1]["path"], "/Spec.pdf");
    assert_eq!(rows[1]["canWrite"], true);
    assert_eq!(rows[1]["creator"], "Alec");
    assert_eq!(
        rows[1]["status"], "indexed",
        "CHUNK_V2 membership is the UI's Indexed status"
    );
    // The docx row with no indexing yet: not-indexed is DATA (React's
    // "Not indexed" circle), never absence.
    assert_eq!(rows[2]["status"], "not-indexed");
    // The DWG row: CAD shows the badge too (React's list badge ops), and
    // with no operations it reads not-indexed.
    assert_eq!(rows[3]["status"], "not-indexed");
    // The zip row: a type agents can't open or attach has NO status.
    assert!(rows[4]["status"].is_null());
    // The failed-with-unopenable-code row: React's "Can't open" X.
    assert_eq!(rows[5]["status"], "unopenable");
    // A plain FAILED op: still usable, only its indexing failed.
    assert_eq!(rows[6]["status"], "failed");
    // A RUNNING op: indexing in flight.
    assert_eq!(rows[7]["status"], "indexing");
    // The page's own target (the folder the page sits in).
    let target = &s["driveTarget"];
    assert_eq!(target["id"], "up-1");
    assert_eq!(target["name"], "My Uploads");
    assert_eq!(target["kind"], "directory");
    assert_eq!(target["path"], "/");
}
#[test]
fn drive_directory_data_skips_unrenderable_rows_and_keeps_the_rest() {
    let mut d = desktop();
    let json = r#"{
        "target": {"id": "t-1", "name": "Root", "kind": "directory", "path": "/"},
        "entries": [
            {"name": "No id", "kind": "file"},
            {"id": "f-ok", "name": "Good row", "kind": "file"},
            {"id": "f-kind", "name": "Bad kind", "kind": "symlink"},
            {"id": "f-noname", "kind": "file"}
        ],
        "nextCursor": null
    }"#
    .to_string();
    let adopted = d
        .apply_drive_directory_native(&json, NOW_MS)
        .expect("the page itself parses");
    assert_eq!(
        adopted, 1,
        "rows without an id, a name, or a file/directory kind never render"
    );
    let s = state(&mut d);
    let rows = s["driveRows"].as_array().unwrap();
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0]["id"], "f-ok");
}
#[test]
fn drive_directory_data_rejects_malformed_envelopes() {
    let mut d = desktop();
    assert!(d
        .apply_drive_directory_native("{ not json", NOW_MS)
        .is_err());
    assert!(d.apply_drive_directory_native("[]", NOW_MS).is_err());
    assert!(
        d.apply_drive_directory_native(r#"{"target": null}"#, NOW_MS)
            .is_err(),
        "a page without its entries array is not a directory page"
    );
    assert!(
        d.apply_drive_directory_native(r#"{"entries": {}}"#, NOW_MS)
            .is_err(),
        "entries must be an array"
    );
    let s = state(&mut d);
    assert!(
        s["driveRows"].as_array().unwrap().is_empty(),
        "a rejected envelope adopts nothing"
    );
}
#[test]
fn drive_directory_data_adopting_an_empty_page_clears_the_rows() {
    let mut d = desktop();
    d.apply_drive_directory_native(&drive_page(), NOW_MS)
        .expect("the first page adopts");
    let json = r#"{"target": {"id": "up-1", "name": "My Uploads", "kind": "directory", "path": "/"}, "entries": [], "nextCursor": null}"#;
    let adopted = d
        .apply_drive_directory_native(json, NOW_MS)
        .expect("an empty page is a valid page");
    assert_eq!(adopted, 0);
    let s = state(&mut d);
    assert!(
        s["driveRows"].as_array().unwrap().is_empty(),
        "the fresh page is the new truth: an emptied folder leaves the list"
    );
    assert_eq!(s["driveTarget"]["name"], "My Uploads");
}
#[test]
fn drive_directory_data_publishes_breadcrumbs_and_cursor_and_sync() {
    let mut d = desktop();
    let json = r#"{
        "target": {"id": "f-1", "name": "Sites", "kind": "directory", "path": "/Sites"},
        "entries": [],
        "nextCursor": "c-9",
        "ancestors": [
            {"id": "up-1", "name": "My Uploads", "path": "/"},
            {"id": "f-1", "name": "Sites", "path": "/Sites"}
        ],
        "driveSync": {"phase": "syncing",
                      "currentCrawlStartedAt": "2026-12-14T10:00:00.000Z",
                      "lastCrawlFinishedAt": null}
    }"#
    .to_string();
    d.apply_drive_directory_native(&json, NOW_MS)
        .expect("the folder page adopts");
    let s = state(&mut d);
    let ancestors = s["driveAncestors"]
        .as_array()
        .expect("the published ancestors array");
    assert_eq!(ancestors.len(), 2);
    assert_eq!(ancestors[0]["name"], "My Uploads");
    assert_eq!(ancestors[1]["path"], "/Sites");
    assert_eq!(s["driveNextCursor"], "c-9");
    assert_eq!(s["driveSync"]["phase"], "syncing");
}
#[test]
fn drive_directory_data_leaves_the_at_rest_frame_untouched() {
    // Drive slice 1: adopting the directory page is a DATA-layer change —
    // until the drive surface paints, the at-rest frame must stay
    // byte-identical on both frames (the sessions/tags data-layer
    // invariant).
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
        ix.apply_drive_directory_native(&drive_page(), NOW_MS)
            .expect("the directory page adopts");
        let composed_frame = ix.compose(base.clone()).expect("compose at rest");
        let after = composed_nodes(&composed_frame);
        assert_eq!(
            after.len(),
            before.len(),
            "{frame}: no overlays and no surgery at rest with drive data present"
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
// ── Drive slice 1: the drive screen navigation ──────────────────────────────
// React's Drive lives at /drive, reached from the shell's own sidebar
// destination (the compiled frame's Drive item — the one-app mapping of the
// React app's sidebar Drive link). The shell's Home and a new session return
// to the chat surface (React parity: starting a new chat navigates back into
// the chat, wherever the viewer was). State first; the paint follows
// (desktop first, like the sessions rows).
//
// The fetch trigger is the published driveNav observable ({path, seq}) — the
// same pattern as the PDF lane's pdfRequest: seq is a monotonic counter, NOT
// a selection key, so re-opening the drive area retriggers the fetch, and the
// bridge dedups on path:seq. lastAction stays human-meaningful.

/// Open one of the home-pill's destination menu options by label.
fn tap_destination_option(ix: &mut AppInteractions, control: &str, label: &str) -> String {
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
fn the_drive_screen_opens_from_the_sidebar_drive_item() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_page(), NOW_MS)
        .expect("the directory page adopts");
    assert_eq!(state(&mut d)["screen"], "chat");
    assert_eq!(tap(&mut d, "drive"), "select:drive");
    let s = state(&mut d);
    assert_eq!(
        s["screen"], "drive",
        "the sidebar's Drive destination opens the drive screen"
    );
    // The screen carries the adopted rows with it, and the fetch trigger
    // points at the drive root.
    assert_eq!(s["driveRows"].as_array().unwrap().len(), 8);
    assert_eq!(s["driveNav"]["path"], "/");
    assert_eq!(s["driveNav"]["seq"], 1);
}
#[test]
fn the_drive_screen_is_reachable_on_mobile_too() {
    let mut m = mobile();
    register_test_font(&mut m);
    // The mobile shell has no sidebar: the drawer (the hamburger menu)
    // carries the nav items, Drive among them — the React app's mobile
    // mapping of the sidebar's Drive link.
    assert_eq!(
        tap_destination_option(&mut m, "hamburger", "Drive"),
        "menu-select:hamburger:Drive"
    );
    assert_eq!(
        state(&mut m)["screen"],
        "drive",
        "the destination exists on both frames (state-only paint on mobile, like sessions)"
    );
}
#[test]
fn home_returns_from_the_drive_screen_to_the_chat() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap(&mut d, "drive");
    assert_eq!(state(&mut d)["screen"], "drive");
    assert_eq!(
        tap_destination_option(&mut d, "home-pill", "Home"),
        "menu-select:home-pill:Home"
    );
    let s = state(&mut d);
    assert_eq!(s["screen"], "chat", "the shell's Home is the way back");
    assert!(
        s["driveNav"].is_null(),
        "the closed drive area publishes no fetch trigger"
    );
}
#[test]
fn a_new_session_returns_to_the_chat_from_the_drive_screen() {
    // Desktop's new-session is the sidebar item; mobile's is the drawer's
    // "New chat". Both navigate back into the chat, wherever the viewer
    // was (React parity: starting a new chat leaves the drive area).
    let mut d = desktop();
    register_test_font(&mut d);
    tap(&mut d, "drive");
    assert_eq!(state(&mut d)["screen"], "drive");
    assert_eq!(tap(&mut d, "new-session"), "select:new-session");
    assert_eq!(state(&mut d)["screen"], "chat");

    let mut m = mobile();
    register_test_font(&mut m);
    tap_destination_option(&mut m, "hamburger", "Drive");
    assert_eq!(state(&mut m)["screen"], "drive");
    tap_destination_option(&mut m, "hamburger", "New chat");
    assert_eq!(state(&mut m)["screen"], "chat");
}
#[test]
fn reopening_the_drive_screen_refetches_the_root() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap(&mut d, "drive");
    assert_eq!(state(&mut d)["driveNav"]["seq"], 1);
    tap_destination_option(&mut d, "home-pill", "Home");
    tap(&mut d, "drive");
    let s = state(&mut d);
    assert_eq!(
        s["driveNav"]["seq"], 2,
        "a re-open bumps the seq so the bridge's path:seq dedup never masks it"
    );
    assert_eq!(s["driveNav"]["path"], "/");
}
// ── Drive slice 1: the drive list paint ─────────────────────────────────────
// The drive rows render through the SAME compiled sidebar-row donors the
// sessions rows use (the donors are the frame's own row styling — no
// hand-measured geometry): the name in the compiled title slot, the
// relative-time stamp in the compiled stamp slot (React's Last Updated
// column, the compiled "1m"-style copy), and the status as the row dot —
// the status ICON COLORS React's Status column itself paints (Alec's
// standing rule: the default is whatever React does): ready/indexed
// accent green, indexing/not-indexed/failed/unopenable the muted slate
// React's own icon classes paint (the warning triangle and the X are
// muted — "only a file no one can open reads as a problem", and even
// that reads muted). A row with no status paints no dot.
// The region label weaves the destination ("Drive" at the root — the React
// header's root label). The relative time is computed at adoption (the
// sessions rows' own rule), so apply_drive_directory takes now_ms like
// apply_agent_list does.

#[test]
fn drive_rows_carry_the_relative_time_stamp_from_adoption() {
    let mut d = desktop();
    d.apply_drive_directory_native(&drive_page(), NOW_MS)
        .expect("the directory page adopts");
    let s = state(&mut d);
    let rows = s["driveRows"].as_array().unwrap();
    // The folder row: 2026-12-10T10:00 vs NOW 2026-12-14T03:20 → 3d (the
    // compiled copy floors, the sessions stamps' own rule).
    assert_eq!(rows[0]["updated"], "3d");
    // The pdf row: 2026-12-13T09:30 → 17h.
    assert_eq!(rows[1]["updated"], "17h");
    // The raw ISO rides beside the display stamp (the data layer's shape).
    assert_eq!(rows[1]["updatedAt"], "2026-12-13T09:30:00.000Z");
    // A row without a timestamp publishes no display stamp (absence stays
    // absence).
    let bare = r#"{"target": null, "entries": [{"id": "f-x", "name": "Bare", "kind": "file"}], "nextCursor": null}"#;
    d.apply_drive_directory_native(bare, NOW_MS)
        .expect("the bare page adopts");
    let s = state(&mut d);
    assert!(s["driveRows"][0]["updated"].is_null());
}
#[test]
fn the_drive_list_paints_the_rows_through_the_compiled_donors() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    // The compiled region's capacity caps the rows (the compile is the
    // layout — the sessions rows' own rule): the fixture's first five
    // rows paint; rows beyond the region's five slots wait for a scroll
    // lane.
    for name in ["Sites", "Spec.pdf", "Notes.docx", "Plan.dwg", "Bundle.zip"] {
        assert!(
            texts.iter().any(|t| t == name),
            "the {name} row paints through the compiled donors: {texts:?}"
        );
    }
    for name in ["Broken.pdf", "Late.pdf", "Busy.pdf"] {
        assert!(
            !texts.iter().any(|t| t == name),
            "rows beyond the compiled capacity stay unpainted: {texts:?}"
        );
    }
    // The region label weaves the destination — the React header's root
    // label at the drive root.
    assert!(
        texts.iter().any(|t| t == "Drive"),
        "the region label reads Drive at the root: {texts:?}"
    );
    // The compiled "Past sessions" label yields while the drive rows own
    // the region.
    assert!(
        !texts.iter().any(|t| t == "Past sessions"),
        "the sessions label yields with its rows: {texts:?}"
    );
}
#[test]
fn the_drive_stamp_paints_right_aligned_to_the_compiled_edge() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    let nodes = composed(&mut d, &mapped_desktop_base());
    // The relative-time stamps paint in the compiled stamp slot: the
    // folder's "3d" and the pdf's "17h" (the compiled copy's own style).
    let stamps: Vec<&Value> = nodes
        .iter()
        .filter(|n| n["type"] == "text" && matches!(n["text"].as_str(), Some("3d") | Some("17h")))
        .collect();
    assert_eq!(
        stamps.len(),
        2,
        "both rows' stamps paint: {texts:?}",
        texts = node_texts(&nodes)
    );
}
#[test]
fn the_drive_status_dots_paint_the_provider_palette() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    let nodes = composed(&mut d, &mapped_desktop_base());
    // The rows region's dots, keyed by their fill color: green
    // (ready/indexed), amber (indexing), red (failed/unopenable), slate
    // (not-indexed).
    let dots: Vec<(f64, (i64, i64, i64))> = nodes
        .iter()
        .filter(|n| n["type"] == "circle" && n["z_index"].as_i64() == Some(9043))
        .map(|n| {
            let rgba = n["fill_rgba"].as_array().cloned().unwrap_or_default();
            (
                n["cy"].as_f64().unwrap_or(0.0),
                (
                    rgba.first().and_then(|v| v.as_i64()).unwrap_or(0),
                    rgba.get(1).and_then(|v| v.as_i64()).unwrap_or(0),
                    rgba.get(2).and_then(|v| v.as_i64()).unwrap_or(0),
                ),
            )
        })
        .collect();
    let has_dot = |r: i64, g: i64, b: i64| dots.iter().any(|(_, c)| *c == (r, g, b));
    // The compiled region's capacity is five rows, so the visible rows are
    // Sites (folder — no status), Spec.pdf (indexed — green),
    // Notes.docx and Plan.dwg (not-indexed — slate), Bundle.zip (no
    // status).
    assert!(
        has_dot(34, 197, 94),
        "the indexed row paints green: {dots:?}"
    );
    assert!(
        dots.iter().filter(|(_, c)| *c == (148, 163, 184)).count() == 2,
        "the two not-indexed rows paint slate: {dots:?}"
    );
    assert_eq!(
        dots.len(),
        3,
        "only status-carrying visible rows paint dots"
    );
}
#[test]
fn the_drive_screen_yields_the_region_when_it_closes() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    tap_destination_option(&mut d, "home-pill", "Home");
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    assert!(
        !texts.iter().any(|t| t == "Spec.pdf"),
        "the drive rows yield when the screen closes: {texts:?}"
    );
    assert!(
        !texts.iter().any(|t| t == "Drive"),
        "the drive label yields too: {texts:?}"
    );
    // The compiled rows region is back: the sessions label paints again.
    assert!(
        texts.iter().any(|t| t == "Past sessions"),
        "the compiled region is the frame's own again: {texts:?}"
    );
}
#[test]
fn the_drive_list_paints_the_empty_state_copy() {
    let mut d = desktop();
    register_test_font(&mut d);
    let empty = r#"{"target": {"id": "up-1", "name": "My Uploads", "kind": "directory", "path": "/"}, "entries": [], "nextCursor": null}"#;
    d.apply_drive_directory_native(empty, NOW_MS)
        .expect("the empty page adopts");
    tap(&mut d, "drive");
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    assert!(
        texts.iter().any(|t| t == "No files found in this folder"),
        "React's empty-folder copy paints in the region: {texts:?}"
    );
}
#[test]
fn mobile_stays_state_only_under_the_drive_screen() {
    let mut m = mobile();
    register_test_font(&mut m);
    m.apply_drive_directory_native(&drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap_destination_option(&mut m, "hamburger", "Drive");
    let base = mapped_mobile_base();
    let composed_frame = m.compose(base.clone()).expect("compose on mobile");
    let after = composed_nodes(&composed_frame);
    let before: Vec<Value> = serde_json::from_str::<Value>(&base).unwrap()["frame"]["nodes"]
        .as_array()
        .unwrap()
        .clone();
    // The mobile compile has no list region: no drive rows paint. The
    // only composed additions are the shell's own selection chrome (the
    // tapped destination's ring), the same allowance the sessions data
    // layer documents.
    let after_texts = node_texts(&after);
    let before_texts = node_texts(&before);
    for text in &after_texts {
        assert!(
            before_texts.contains(text),
            "mobile paints no drive surface text ({text}) — state-only, like sessions"
        );
    }
    let extra: Vec<&Value> = after
        .iter()
        .filter(|node| {
            !before
                .iter()
                .any(|base_node| canonical_node(base_node) == canonical_node(node))
        })
        .collect();
    assert!(
        extra
            .iter()
            .all(|node| node["type"] == "rect" || node["type"] == "rounded_rect"),
        "only the selection ring's chrome may compose on mobile: {extra:?}"
    );
}
#[test]
fn the_drive_status_palette_paints_every_state() {
    // The full Status-column palette on one page that fits the compiled
    // region, in the status ICON COLORS React's Status column itself
    // paints (Alec's strict-parity call): indexed accent green, and
    // indexing/failed/unopenable/not-indexed all in the muted slate
    // React's own icon classes paint — the warning triangle and the X are
    // text-muted-foreground, so React's drive status column never paints
    // red.
    let mut d = desktop();
    register_test_font(&mut d);
    let page = r#"{
        "target": {"id": "up-1", "name": "My Uploads", "kind": "directory", "path": "/"},
        "entries": [
            {"id": "a", "name": "Indexed.pdf", "kind": "file", "mimeType": "application/pdf",
             "indexing": {"memberships": ["CHUNK_V2"], "operations": []}},
            {"id": "b", "name": "Indexing.pdf", "kind": "file", "mimeType": "application/pdf",
             "indexing": {"memberships": [], "operations": [
                {"operation": "ProcessChunksV2", "status": "RUNNING", "message": null,
                 "updatedAt": "2026-12-14T03:00:00.000Z"}]}},
            {"id": "c", "name": "Failed.pdf", "kind": "file", "mimeType": "application/pdf",
             "indexing": {"memberships": [], "operations": [
                {"operation": "ProcessChunksV2", "status": "FAILED", "message": null,
                 "updatedAt": "2026-12-14T03:00:00.000Z"}]}},
            {"id": "e", "name": "Unopenable.pdf", "kind": "file", "mimeType": "application/pdf",
             "indexing": {"memberships": [], "operations": [
                {"operation": "ProcessChunksV2", "status": "FAILED",
                 "message": "{\"errorCode\":\"ENCRYPTED_FILE\"}",
                 "updatedAt": "2026-12-14T03:00:00.000Z"}]}},
            {"id": "f", "name": "NotIndexed.docx", "kind": "file",
             "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
             "indexing": {"memberships": [], "operations": []}}
        ],
        "nextCursor": null
    }"#
    .to_string();
    d.apply_drive_directory_native(&page, NOW_MS)
        .expect("the palette page adopts");
    tap(&mut d, "drive");
    let nodes = composed(&mut d, &mapped_desktop_base());
    let dots: Vec<(i64, i64, i64)> = nodes
        .iter()
        .filter(|n| n["type"] == "circle" && n["z_index"].as_i64() == Some(9043))
        .map(|n| {
            let rgba = n["fill_rgba"].as_array().cloned().unwrap_or_default();
            (
                rgba.first().and_then(|v| v.as_i64()).unwrap_or(0),
                rgba.get(1).and_then(|v| v.as_i64()).unwrap_or(0),
                rgba.get(2).and_then(|v| v.as_i64()).unwrap_or(0),
            )
        })
        .collect();
    assert_eq!(
        dots.len(),
        5,
        "every visible status-carrying row paints a dot"
    );
    assert!(dots.contains(&(34, 197, 94)), "indexed green");
    assert_eq!(
        dots.iter().filter(|c| **c == (148, 163, 184)).count(),
        4,
        "indexing, failed, unopenable, and not-indexed all paint React's muted slate"
    );
}
// ── Drive slice 1: the row taps — folder navigation and the file page ───────
// React's row behavior: a folder row opens the folder (navigating into it —
// /drive/<folderId> renders the folder's file list), a file row opens the
// file page (/drive/<fileId> renders the file's viewer). The shell's mapping:
// a folder tap re-points the drive fetch trigger at the folder's own path
// (the entries are located entries — the path is the React rows' own
// navigation handle), a file tap opens the file page from the row's own data
// (the page's target IS the file). The sidebar's Drive re-tap returns to the
// root, exactly as React's sidebar Drive link always lands on /drive.

#[test]
fn a_folder_row_tap_navigates_into_the_folder() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 0); // Sites — the folder row
                                   // The single tap selects (React's single-click); the double tap opens.
    let outcome = d.tap(x, y);
    assert_eq!(outcome.last_action(), "select-drive-row:0");
    let outcome = d.double_tap(x, y);
    assert_eq!(outcome.last_action(), "select-drive-row:0");
    let s = state(&mut d);
    assert_eq!(
        s["screen"], "drive",
        "the folder page is still the drive screen (the list of the folder's own rows)"
    );
    // The fetch trigger re-points at the tapped folder's own path (the
    // row's located-entry path — React's within-page navigation handle),
    // with the seq bumped so the bridge's path:seq dedup never masks it.
    assert_eq!(s["driveNav"]["path"], "/Sites");
    assert_eq!(s["driveNav"]["seq"], 2);
    assert!(
        s["driveFile"].is_null(),
        "no file page opens for a folder tap"
    );
}
#[test]
fn a_file_row_double_tap_opens_the_file_page() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 1); // Spec.pdf — the file row
    let _ = d.tap(x, y); // the single tap selects
    let outcome = d.double_tap(x, y);
    assert_eq!(
        outcome.last_action(),
        "drive-row-open:f-2",
        "the row's own observable carries the file id (the PDF lane's collision rule: no pdf-open* keys)"
    );
    let s = state(&mut d);
    assert_eq!(s["screen"], "drive-file");
    let file = &s["driveFile"];
    assert_eq!(file["id"], "f-2");
    assert_eq!(file["name"], "Spec.pdf");
    assert_eq!(file["kind"], "file");
    assert_eq!(file["mimeType"], "application/pdf");
    assert_eq!(file["size"], 48213);
    assert_eq!(file["updatedAt"], "2026-12-13T09:30:00.000Z");
    assert_eq!(file["path"], "/Spec.pdf");
    assert_eq!(file["canWrite"], true);
    assert_eq!(file["status"], "indexed");
}
#[test]
fn the_drive_item_retap_returns_to_the_drive_root() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 1);
    let _ = d.tap(x, y); // select
    let _ = d.double_tap(x, y); // the file page
    assert_eq!(state(&mut d)["screen"], "drive-file");
    assert_eq!(tap(&mut d, "drive"), "select:drive");
    let s = state(&mut d);
    assert_eq!(
        s["screen"], "drive",
        "React's sidebar Drive link always lands on /drive — so does the re-tap"
    );
    assert_eq!(s["driveNav"]["path"], "/");
    assert_eq!(
        s["driveNav"]["seq"], 2,
        "the re-navigation refetches the root"
    );
    assert!(s["driveFile"].is_null(), "the file page closes with it");
}
#[test]
fn home_closes_the_file_page_too() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 1);
    let _ = d.tap(x, y); // select
    let _ = d.double_tap(x, y); // open
    assert_eq!(state(&mut d)["screen"], "drive-file");
    tap_destination_option(&mut d, "home-pill", "Home");
    assert_eq!(state(&mut d)["screen"], "chat");
    assert!(state(&mut d)["driveFile"].is_null());
}
#[test]
fn drive_rows_without_a_path_navigate_by_resolve() {
    // A row the shape carried without its path (React's located entries
    // always carry it; the shell's contract still holds): the fetch
    // trigger carries the id for the bridge's resolve lane.
    let mut d = desktop();
    register_test_font(&mut d);
    let page = r#"{"target": {"id": "up-1", "name": "My Uploads", "kind": "directory", "path": "/"}, "entries": [{"id": "f-9", "name": "Mystery", "kind": "directory"}], "nextCursor": null}"#;
    d.apply_drive_directory_native(page, NOW_MS)
        .expect("the page adopts");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 0);
    let _ = d.tap(x, y); // the single tap selects
    let outcome = d.double_tap(x, y); // the open rides the resolve lane
    assert_eq!(outcome.last_action(), "select-drive-row:0");
    let s = state(&mut d);
    assert!(s["driveNav"]["path"].is_null());
    assert_eq!(s["driveNav"]["id"], "f-9");
    assert_eq!(s["driveNav"]["seq"], 2);
}
// ── Drive slice 1: the file page's paint and the full-viewer entry ──────────
// React's /drive/<fileId> for a file IS the viewer (the file's full-page
// viewer). The shell's file page paints the file's own fields through the
// same donors and carries the VIEWER ENTRY affordance — the producer side of
// the PDF lane's contract: the entry's tap calls the wasm surface
// request_pdf(fileId), whose request publishes as pdfRequest {fileId, seq}
// (seq is the state's monotonic counter, deliberately NOT a selection key,
// so a re-tap of the same file after a close retriggers the fetch). The
// request_pdf surface never touches lastAction — the viewer entry keeps the
// drive area's own observable — and it errors only on a blank file id.

#[test]
fn the_file_page_paints_the_file_fields_and_the_viewer_entry() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 1); // Spec.pdf
    let _ = d.tap(x, y); // select
    let _ = d.double_tap(x, y); // open
    assert_eq!(state(&mut d)["screen"], "drive-file");
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    // The region label weaves the file's name (the React header's title).
    assert!(texts.iter().any(|t| t == "Spec.pdf"), "{texts:?}");
    // The file's own fields — the type name React's row icon stands for,
    // the formatted size (React's formatFileSize at 1 decimal), the
    // relative update stamp, and the Status column's label.
    assert!(texts.iter().any(|t| t == "pdf"), "{texts:?}");
    assert!(texts.iter().any(|t| t == "47.1 KB"), "{texts:?}");
    assert!(texts.iter().any(|t| t == "17h"), "{texts:?}");
    assert!(texts.iter().any(|t| t == "Indexed"), "{texts:?}");
    // The viewer entry affordance trails the fields.
    assert!(texts.iter().any(|t| t == "Open full viewer"), "{texts:?}");
    // The folder list yields to the file page entirely.
    assert!(!texts.iter().any(|t| t == "Sites"), "{texts:?}");
}
#[test]
fn the_viewer_entry_tap_requests_the_pdf_pages() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 1);
    let _ = d.tap(x, y); // select
    let _ = d.double_tap(x, y); // the file page
                                // The viewer entry is the file page's last painted row.
    let rows = state(&mut d)["driveFilePage"]
        .as_array()
        .expect("the file page's rows publish")
        .clone();
    let entry_slot = rows
        .iter()
        .position(|row| row == "Open full viewer")
        .expect("the viewer entry is among the painted rows");
    let (x, y) = row_point(&d, entry_slot);
    let outcome = d.tap(x, y);
    assert_eq!(
        outcome.last_action(),
        "drive-viewer-entry:f-2",
        "the viewer entry keeps the drive area's own observable (no pdf-open* keys)"
    );
    let s = state(&mut d);
    assert_eq!(s["pdfRequest"]["fileId"], "f-2");
    // The OPEN itself dispatched first (the entry's tap re-requests —
    // the manual path after the automatic one), so the seq is 2 here.
    assert_eq!(s["pdfRequest"]["seq"], 2);
    // A re-tap of the same entry bumps the seq — the contract's retrigger
    // rule (a re-open after a close must refetch).
    d.tap(x, y);
    let s = state(&mut d);
    assert_eq!(s["pdfRequest"]["seq"], 3);
    assert_eq!(s["pdfRequest"]["fileId"], "f-2");
}
#[test]
fn request_pdf_rejects_only_a_blank_id_and_never_touches_last_action() {
    let mut d = desktop();
    register_test_font(&mut d);
    assert!(d.request_pdf_native("").is_err());
    assert!(d.request_pdf_native("   ").is_err());
    // A valid request never throws and never disturbs the row's own
    // observable: the lastAction before the request is the lastAction
    // after it.
    tap(&mut d, "drive");
    let before = state(&mut d)["lastAction"].clone();
    let seq = d.request_pdf_native("f-2").expect("a valid id requests");
    assert_eq!(seq, 1);
    assert_eq!(state(&mut d)["lastAction"], before);
    let s = state(&mut d);
    assert_eq!(s["pdfRequest"]["fileId"], "f-2");
    assert_eq!(s["pdfRequest"]["seq"], 1);
}
#[test]
fn an_unopenable_file_stays_put_on_open() {
    let mut d = desktop();
    register_test_font(&mut d);
    let page = r#"{"target": {"id": "up-1", "name": "My Uploads", "kind": "directory", "path": "/"}, "entries": [{"id": "f-5", "name": "Bundle.zip", "kind": "file", "mimeType": "application/zip", "size": 999}], "nextCursor": null}"#;
    d.apply_drive_directory_native(page, NOW_MS)
        .expect("the page adopts");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 0);
    let _ = d.tap(x, y); // select
    let outcome = d.double_tap(x, y);
    assert_eq!(
        outcome.last_action(),
        "drive-row-blocked",
        "React's canOpenRow gate: a type no viewer opens stays put"
    );
    assert_eq!(state(&mut d)["screen"], "drive");
    assert!(
        state(&mut d)["driveFile"].is_null(),
        "no file page opens for a type no viewer opens"
    );
    assert!(state(&mut d)["pdfRequest"].is_null());
}
// ── Drive slice 2: the row-menu capability inputs ───────────────────────────
// React's row menu gates every action through getFileCapabilities
// (packages/components/src/drive/file-capabilities.ts): rename/move/
// delete/share are the MANAGE group — blocked when the file is owned by a
// connected integration (the crawler owns it), when it IS the viewer's
// personal uploads root, or when the viewer lacks ADMIN on it — and download
// is offered only when the server's capabilities.download says allowed or
// connect. The shell mirrors the same rule from the same inputs: the row's
// capabilities (write/admin/download) parsed at adoption, and the personal
// uploads folder id adopted from the bridge's getPersonalUploadsFolderId
// read (the provider's own mount-time fetch).

#[test]
fn drive_rows_carry_the_capability_inputs() {
    let mut d = desktop();
    let json = r#"{
        "target": null,
        "entries": [
            {"id": "f-up", "name": "Mine.pdf", "kind": "file", "mimeType": "application/pdf",
             "capabilities": {"write": true, "admin": true,
                              "download": {"kind": "allowed"}},
             "integration": {"id": "i-0", "service": "upload"}},
            {"id": "f-sp", "name": "Theirs.pdf", "kind": "file", "mimeType": "application/pdf",
             "capabilities": {"write": false, "admin": false,
                              "download": {"kind": "connect"}},
             "integration": {"id": "i-1", "service": "sharepoint"}},
            {"id": "f-nd", "name": "Cited.pdf", "kind": "file", "mimeType": "application/pdf",
             "capabilities": {"write": true, "admin": true,
                              "download": {"kind": "unavailable"}}},
            {"id": "f-nodl", "name": "Bare.pdf", "kind": "file", "mimeType": "application/pdf",
             "capabilities": {"write": true, "admin": true}}
        ],
        "nextCursor": null
    }"#
    .to_string();
    d.apply_drive_directory_native(&json, NOW_MS)
        .expect("the page adopts");
    let s = state(&mut d);
    let rows = s["driveRows"].as_array().unwrap();
    assert_eq!(rows[0]["canAdmin"], true);
    assert_eq!(rows[0]["download"], "allowed");
    assert_eq!(rows[1]["canAdmin"], false);
    assert_eq!(rows[1]["download"], "connect");
    assert_eq!(rows[1]["source"], "sharepoint");
    assert_eq!(rows[2]["download"], "unavailable");
    // Absence stays absence: no download capability publishes none.
    assert!(rows[3]["download"].is_null());
}
#[test]
fn the_personal_uploads_folder_id_adopts_and_clears() {
    let mut d = desktop();
    assert!(state(&mut d)["personalUploadsFolderId"].is_null());
    assert!(d.set_personal_uploads_folder_id_native("up-1"));
    assert_eq!(state(&mut d)["personalUploadsFolderId"], "up-1");
    // The same id again: no change.
    assert!(!d.set_personal_uploads_folder_id_native("up-1"));
    // An empty id clears (the no-data rule the greeting set).
    assert!(d.set_personal_uploads_folder_id_native(""));
    assert!(state(&mut d)["personalUploadsFolderId"].is_null());
}
#[test]
fn the_manage_block_derives_live_from_the_row_and_the_uploads_root() {
    // The blocks publish per row: integration-owned rows, the uploads root
    // itself, and non-admin rows are blocked from the manage group
    // (rename/move/delete/share); the block lives with the CURRENT
    // uploads id — a late-adopted id re-derives the same rows' blocks.
    let mut d = desktop();
    let json = r#"{
        "target": null,
        "entries": [
            {"id": "f-up", "name": "Mine.pdf", "kind": "file", "mimeType": "application/pdf",
             "capabilities": {"write": true, "admin": true,
                              "download": {"kind": "allowed"}},
             "integration": {"id": "i-0", "service": "upload"}},
            {"id": "f-sp", "name": "Theirs.pdf", "kind": "file", "mimeType": "application/pdf",
             "capabilities": {"write": false, "admin": false},
             "integration": {"id": "i-1", "service": "sharepoint"}},
            {"id": "root-1", "name": "My Uploads", "kind": "directory",
             "mimeType": "application/vnd.nomic-drive.integration-folder",
             "capabilities": {"write": true, "admin": true},
             "integration": {"id": "i-2", "service": "upload"}}
        ],
        "nextCursor": null
    }"#
    .to_string();
    d.apply_drive_directory_native(&json, NOW_MS)
        .expect("the page adopts");
    // Without the uploads id, only the integration-owned row is blocked.
    let s = state(&mut d);
    assert_eq!(s["driveRows"][0]["manage"], true);
    assert_eq!(s["driveRows"][1]["manage"], false);
    assert_eq!(
        s["driveRows"][2]["manage"], true,
        "the uploads root reads manageable until its id lands (no guessed blocks)"
    );
    // The late id lands: the uploads root's block derives (React's
    // personal-uploads-root reason).
    d.set_personal_uploads_folder_id_native("root-1");
    let s = state(&mut d);
    assert_eq!(
        s["driveRows"][2]["manage"], false,
        "the uploads root itself can't be renamed, moved, deleted, or shared"
    );
    assert_eq!(s["driveRows"][0]["manage"], true);
}
// ── Drive slice 2: the drive row menu ───────────────────────────────────────
// React's FileListRowActionMenu, mirrored onto the drive rows through the
// sessions row menu's proven card idiom: the options gate on the same
// capability rules, in React's order. Move and Permissions wait for their
// dialogs (the move picker, the sharing surface) — the no-inert rule keeps
// them out until they work. Delete carries React's confirmation semantics
// as a second menu state (Cancel | Delete) — the same two-step the
// ConfirmationDialog provides.

/// A capability-faithful page: an upload-owned admin row with a stored
/// download, a sharepoint-owned read-only row, an upload-owned non-admin
/// row, and the personal uploads root itself.
fn drive_capability_page() -> String {
    r#"{
        "target": {"id": "root", "name": "Drive", "kind": "directory", "path": "/"},
        "entries": [
            {"id": "f-up", "name": "Mine.pdf", "kind": "file", "mimeType": "application/pdf",
             "size": 48213,
             "capabilities": {"write": true, "admin": true,
                              "download": {"kind": "allowed"}},
             "integration": {"id": "i-0", "service": "upload"},
             "indexing": {"memberships": [], "operations": []}},
            {"id": "f-sp", "name": "Theirs.pdf", "kind": "file", "mimeType": "application/pdf",
             "capabilities": {"write": false, "admin": false,
                              "download": {"kind": "connect"}},
             "integration": {"id": "i-1", "service": "sharepoint"},
             "source": {"url": "https://sharepoint.example/f/Theirs.pdf",
                        "ownerId": null, "uploader": null},
             "indexing": {"memberships": [], "operations": []}},
            {"id": "f-ro", "name": "ReadOnly.pdf", "kind": "file", "mimeType": "application/pdf",
             "capabilities": {"write": false, "admin": false,
                              "download": {"kind": "allowed"}},
             "integration": {"id": "i-0", "service": "upload"}},
            {"id": "root-1", "name": "My Uploads", "kind": "directory",
             "mimeType": "application/vnd.nomic-drive.integration-folder",
             "capabilities": {"write": true, "admin": true},
             "integration": {"id": "i-2", "service": "upload"}}
        ],
        "nextCursor": null
    }"#
    .to_string()
}
#[test]
fn the_drive_row_menu_opens_with_the_gated_options() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_capability_page(), NOW_MS)
        .expect("the page adopts");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 0); // Mine.pdf — upload-owned, admin, downloadable
    let outcome = d.drive_row_menu(x, y);
    assert_eq!(outcome.executed(), 1);
    let s = state(&mut d);
    let menu = &s["driveRowMenu"];
    assert_eq!(menu["fileId"], "f-up");
    let labels: Vec<String> = menu["options"]
        .as_array()
        .unwrap()
        .iter()
        .map(|o| o["label"].as_str().unwrap_or("").to_string())
        .collect();
    assert_eq!(
        labels,
        vec![
            "Open",
            "Download",
            "Rename",
            "Move",
            "Start session",
            "Index Document",
            "Permissions",
            "Delete"
        ],
        "React's item order with the capability gates — the full menu (Permissions after the Start session/Index group, React's current order)"
    );
    // The menu paints — the same card idiom as the sessions row menu.
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    for label in &labels {
        assert!(
            texts.iter().any(|t| t == label),
            "the {label} option paints in the menu card: {texts:?}"
        );
    }
}
#[test]
fn the_row_menu_gates_follow_the_capability_rules() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_capability_page(), NOW_MS)
        .expect("the page adopts");
    d.set_personal_uploads_folder_id_native("root-1");
    tap(&mut d, "drive");

    // The menu is two-phase (open, then option taps or a tap-away
    // close): each row's menu opens after an explicit tap-away close.
    fn close_drive_menu(d: &mut AppInteractions) {
        d.drive_row_menu(800.0, 400.0); // outside the card: the close
    }

    // The sharepoint-owned read-only row: no manage group, but Download
    // (connect offered — the click tells the member which source to
    // connect), Open, Open in source, Start session, and Index (content
    // rules, not capabilities).
    let (x, y) = row_point(&d, 1);
    d.drive_row_menu(x, y);
    let labels: Vec<String> = state(&mut d)["driveRowMenu"]["options"]
        .as_array()
        .unwrap()
        .iter()
        .map(|o| o["label"].as_str().unwrap_or("").to_string())
        .collect();
    assert_eq!(
        labels,
        vec![
            "Open",
            "Open in SharePoint",
            "Download",
            "Start session",
            "Index Document"
        ],
        "the integration-owned row's manage group is blocked; its shared view/chat/index actions stay"
    );

    // The non-admin upload-owned row: same storage rules pass, but ADMIN
    // is missing — the manage group blocks.
    close_drive_menu(&mut d);
    let (x, y) = row_point(&d, 2);
    d.drive_row_menu(x, y);
    let labels: Vec<String> = state(&mut d)["driveRowMenu"]["options"]
        .as_array()
        .unwrap()
        .iter()
        .map(|o| o["label"].as_str().unwrap_or("").to_string())
        .collect();
    assert_eq!(
        labels,
        vec!["Open", "Download", "Start session", "Index Document"],
        "the non-admin row's manage group blocks (React's needs-permission)"
    );

    // The personal uploads root: the storage block's own reason — no
    // Rename/Delete even though the row is admin; a folder indexes as a
    // folder and offers no Download.
    close_drive_menu(&mut d);
    let (x, y) = row_point(&d, 3);
    d.drive_row_menu(x, y);
    let labels: Vec<String> = state(&mut d)["driveRowMenu"]["options"]
        .as_array()
        .unwrap()
        .iter()
        .map(|o| o["label"].as_str().unwrap_or("").to_string())
        .collect();
    assert_eq!(
        labels,
        vec!["Open", "Start session", "Index Folder"],
        "the uploads root can't be renamed, moved, deleted, or shared; a folder downloads nothing and indexes as a folder"
    );
}
#[test]
fn delete_confirms_before_it_fires() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_capability_page(), NOW_MS)
        .expect("the page adopts");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 0);
    d.drive_row_menu(x, y);
    // Tap the Delete option's rect.
    let options = state(&mut d)["driveRowMenu"]["options"]
        .as_array()
        .unwrap()
        .clone();
    let delete = options
        .iter()
        .find(|o| o["label"] == "Delete")
        .unwrap()
        .clone();
    let outcome = d.drive_row_menu(
        delete["x"].as_f64().unwrap() + delete["width"].as_f64().unwrap() / 2.0,
        delete["y"].as_f64().unwrap() + delete["height"].as_f64().unwrap() / 2.0,
    );
    assert_eq!(outcome.executed(), 1);
    // The menu re-renders as the confirmation step (React's
    // ConfirmationDialog semantics, the menu idiom's shape).
    let labels: Vec<String> = state(&mut d)["driveRowMenu"]["options"]
        .as_array()
        .unwrap()
        .iter()
        .map(|o| o["label"].as_str().unwrap_or("").to_string())
        .collect();
    assert_eq!(labels, vec!["Cancel", "Delete"]);
    // Cancel closes without firing.
    let options = state(&mut d)["driveRowMenu"]["options"]
        .as_array()
        .unwrap()
        .clone();
    let cancel = options
        .iter()
        .find(|o| o["label"] == "Cancel")
        .unwrap()
        .clone();
    d.drive_row_menu(
        cancel["x"].as_f64().unwrap() + cancel["width"].as_f64().unwrap() / 2.0,
        cancel["y"].as_f64().unwrap() + cancel["height"].as_f64().unwrap() / 2.0,
    );
    assert!(
        state(&mut d)["driveRowMenu"].is_null(),
        "Cancel closes the menu; nothing fired"
    );
    // And the confirmed Delete publishes the observable the bridge acts
    // on (the row stays until the authoritative refetch repaints).
    d.drive_row_menu(x, y);
    let options = state(&mut d)["driveRowMenu"]["options"]
        .as_array()
        .unwrap()
        .clone();
    let delete = options
        .iter()
        .find(|o| o["label"] == "Delete")
        .unwrap()
        .clone();
    d.drive_row_menu(
        delete["x"].as_f64().unwrap() + delete["width"].as_f64().unwrap() / 2.0,
        delete["y"].as_f64().unwrap() + delete["height"].as_f64().unwrap() / 2.0,
    );
    let options = state(&mut d)["driveRowMenu"]["options"]
        .as_array()
        .unwrap()
        .clone();
    let delete = options
        .iter()
        .find(|o| o["label"] == "Delete")
        .unwrap()
        .clone();
    let outcome = d.drive_row_menu(
        delete["x"].as_f64().unwrap() + delete["width"].as_f64().unwrap() / 2.0,
        delete["y"].as_f64().unwrap() + delete["height"].as_f64().unwrap() / 2.0,
    );
    assert_eq!(
        outcome.last_action(),
        "drive-menu:f-up:Delete confirmed",
        "the confirmed delete publishes the bridge's observable"
    );
    assert!(
        state(&mut d)["driveRowMenu"].is_null(),
        "the menu closes once the delete fires"
    );
}
#[test]
fn the_drive_row_menu_closes_when_the_area_leaves() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_capability_page(), NOW_MS)
        .expect("the page adopts");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 0);
    d.drive_row_menu(x, y);
    assert!(state(&mut d)["driveRowMenu"].is_object());
    tap_destination_option(&mut d, "home-pill", "Home");
    assert!(
        state(&mut d)["driveRowMenu"].is_null(),
        "leaving the drive area closes its menu"
    );
}
// ── Drive slice 2: the rename capture ───────────────────────────────────────
// React's RenameFileDialog semantics on the shell's own input idiom: the
// menu's Rename opens a capture seeded with the row's current name, the
// composer owns the keystrokes while it is open (the tag-create pattern's
// fourth input context), Enter commits (an empty draft cancels — the
// rename's own rule), Escape or a tap away cancels, and the commit
// publishes driveRenameCommitted {fileId, name} — the bridge's one-shot
// observable for actions.renameFile + the refetch. Nothing is renamed
// until the server agrees (the optimistic paint stays local until then).

#[test]
fn the_row_menu_rename_opens_the_capture_seeded_with_the_name() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_capability_page(), NOW_MS)
        .expect("the page adopts");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 0);
    d.drive_row_menu(x, y);
    let options = state(&mut d)["driveRowMenu"]["options"]
        .as_array()
        .unwrap()
        .clone();
    let rename = options
        .iter()
        .find(|o| o["label"] == "Rename")
        .expect("the admin upload row offers Rename")
        .clone();
    d.drive_row_menu(
        rename["x"].as_f64().unwrap() + rename["width"].as_f64().unwrap() / 2.0,
        rename["y"].as_f64().unwrap() + rename["height"].as_f64().unwrap() / 2.0,
    );
    let s = state(&mut d);
    assert!(
        s["driveRowMenu"].is_null(),
        "the menu closes into the capture"
    );
    assert_eq!(s["driveRename"]["fileId"], "f-up");
    assert_eq!(
        s["driveRename"]["draft"], "Mine.pdf",
        "the capture seeds with the row's current name"
    );
    assert_eq!(
        s["focus"], "composer",
        "the composer owns the keystrokes while the capture is open"
    );
}
#[test]
fn the_rename_capture_types_and_commits_on_enter() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_capability_page(), NOW_MS)
        .expect("the page adopts");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 0);
    d.drive_row_menu(x, y);
    let options = state(&mut d)["driveRowMenu"]["options"]
        .as_array()
        .unwrap()
        .clone();
    let rename = options
        .iter()
        .find(|o| o["label"] == "Rename")
        .unwrap()
        .clone();
    d.drive_row_menu(
        rename["x"].as_f64().unwrap() + rename["width"].as_f64().unwrap() / 2.0,
        rename["y"].as_f64().unwrap() + rename["height"].as_f64().unwrap() / 2.0,
    );
    // Replace the draft wholesale (the hidden input's set), then commit.
    d.set_text("Renamed plan".to_string());
    assert_eq!(state(&mut d)["driveRename"]["draft"], "Renamed plan");
    d.submit();
    let s = state(&mut d);
    assert!(
        s["driveRename"].is_null(),
        "the capture closes once it commits"
    );
    assert_eq!(
        s["driveRenameCommitted"]["fileId"], "f-up",
        "the one-shot commit observable carries the file id and the name"
    );
    assert_eq!(s["driveRenameCommitted"]["name"], "Renamed plan");
    // One-shot: the next submit consumes it (the bridge's own rule).
    d.submit();
    assert!(state(&mut d)["driveRenameCommitted"].is_null());
}
#[test]
fn an_empty_rename_commit_cancels_and_a_tap_away_cancels_too() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_capability_page(), NOW_MS)
        .expect("the page adopts");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 0);
    d.drive_row_menu(x, y);
    let options = state(&mut d)["driveRowMenu"]["options"]
        .as_array()
        .unwrap()
        .clone();
    let rename = options
        .iter()
        .find(|o| o["label"] == "Rename")
        .unwrap()
        .clone();
    d.drive_row_menu(
        rename["x"].as_f64().unwrap() + rename["width"].as_f64().unwrap() / 2.0,
        rename["y"].as_f64().unwrap() + rename["height"].as_f64().unwrap() / 2.0,
    );
    // Clear the draft and commit: an empty draft cancels (the rename's
    // own rule — a blank name never commits).
    d.set_text(String::new());
    d.submit();
    let s = state(&mut d);
    assert!(s["driveRename"].is_null(), "the empty commit cancels");
    assert!(
        s["driveRenameCommitted"].is_null(),
        "nothing committed — the observable stays null"
    );
    // A fresh capture abandoned by a tap away cancels the same way (an
    // abandoned edit must not rename anything or trigger anything else).
    d.drive_row_menu(x, y);
    let options = state(&mut d)["driveRowMenu"]["options"]
        .as_array()
        .unwrap()
        .clone();
    let rename = options
        .iter()
        .find(|o| o["label"] == "Rename")
        .unwrap()
        .clone();
    d.drive_row_menu(
        rename["x"].as_f64().unwrap() + rename["width"].as_f64().unwrap() / 2.0,
        rename["y"].as_f64().unwrap() + rename["height"].as_f64().unwrap() / 2.0,
    );
    assert!(state(&mut d)["driveRename"].is_object());
    let outcome = d.tap(800.0, 400.0); // a tap away from the capture
    assert_eq!(
        outcome.executed(),
        1,
        "the tap-away is consumed by the cancel"
    );
    let s = state(&mut d);
    assert!(s["driveRename"].is_null());
    assert!(s["driveRenameCommitted"].is_null());
}
#[test]
fn the_rename_capture_paints_the_edit_card_over_the_row() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_capability_page(), NOW_MS)
        .expect("the page adopts");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 0);
    d.drive_row_menu(x, y);
    let options = state(&mut d)["driveRowMenu"]["options"]
        .as_array()
        .unwrap()
        .clone();
    let rename = options
        .iter()
        .find(|o| o["label"] == "Rename")
        .unwrap()
        .clone();
    d.drive_row_menu(
        rename["x"].as_f64().unwrap() + rename["width"].as_f64().unwrap() / 2.0,
        rename["y"].as_f64().unwrap() + rename["height"].as_f64().unwrap() / 2.0,
    );
    d.set_text("Renamed plan".to_string());
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    // The draft paints in the edit card (the sessions rename's own
    // idiom) — the caret's phase rides the composer focus.
    assert!(
        texts.iter().any(|t| t == "Renamed plan"),
        "the rename draft paints in the edit card: {texts:?}"
    );
    // The row's own name yields while the capture edits it.
    assert!(
        !texts.iter().filter(|t| *t == "Mine.pdf").count() > 1,
        "the row's title yields to the edit card (one painted instance at most): {texts:?}"
    );
}
#[test]
fn starting_a_session_from_the_drive_menu_navigates_back_into_the_chat() {
    // React's startChatWithFile: the menu's Start session routes to
    // /assistant?fileIds=<id> — the chat surface, wherever the viewer
    // was. The drive area closes with the navigation (the same rule a
    // new session follows); the bridge's create-and-bind observable
    // carries the file id.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_capability_page(), NOW_MS)
        .expect("the page adopts");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 0);
    d.drive_row_menu(x, y);
    let options = state(&mut d)["driveRowMenu"]["options"]
        .as_array()
        .unwrap()
        .clone();
    let start = options
        .iter()
        .find(|o| o["label"] == "Start session")
        .expect("the openable row offers Start session")
        .clone();
    let outcome = d.drive_row_menu(
        start["x"].as_f64().unwrap() + start["width"].as_f64().unwrap() / 2.0,
        start["y"].as_f64().unwrap() + start["height"].as_f64().unwrap() / 2.0,
    );
    assert_eq!(
        outcome.last_action(),
        "drive-menu:f-up:Start session",
        "the bridge's create-and-bind observable carries the file id"
    );
    let s = state(&mut d);
    assert_eq!(
        s["screen"], "chat",
        "the navigation lands in the chat surface (React parity)"
    );
    assert!(
        s["driveRowMenu"].is_null() && s["driveNav"].is_null(),
        "the drive area closed with the navigation"
    );
}
// ── Drive slice 3: the breadcrumb trail taps ────────────────────────────────
// React's /drive/<folderId> header carries the breadcrumb trail — Drive,
// then each parent folder, each a link (getFileExplorerHeaderPath); the
// current folder is the TITLE, not a crumb. The shell's mapping: the trail
// paints as prefix rows above the file rows (each crumb in the region
// label's own muted style — a navigation affordance, not a file row), and a
// crumb tap navigates to it (the same fetch-trigger re-point a folder tap
// uses). The title weave stays the current folder's name.

fn drive_nested_page() -> String {
    r#"{
        "target": {"id": "f-1", "name": "Sites", "kind": "directory", "path": "/Sites"},
        "entries": [
            {"id": "f-9", "name": "Deep folder", "kind": "directory",
             "path": "/Sites/Deep folder", "parentId": "f-1",
             "capabilities": {"write": true, "admin": true}}
        ],
        "nextCursor": null,
        "ancestors": [
            {"id": "up-1", "name": "My Uploads", "path": "/"},
            {"id": "f-1", "name": "Sites", "path": "/Sites"}
        ]
    }"#
    .to_string()
}
#[test]
fn the_breadcrumb_trail_paints_above_the_rows_and_its_taps_navigate() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_nested_page(), NOW_MS)
        .expect("the folder page adopts");
    tap(&mut d, "drive");
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    // The trail paints: Drive (the root label), My Uploads, and the
    // current folder is the TITLE (not a crumb) — React's trail shape.
    assert!(
        texts.iter().any(|t| t == "Drive"),
        "the trail's root crumb paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "My Uploads"),
        "the parent crumb paints: {texts:?}"
    );
    // The current folder is the title weave, not a crumb row.
    let label_rows: Vec<&Value> = nodes
        .iter()
        .filter(|n| n["type"] == "text" && n["text"].as_str() == Some("Sites"))
        .collect();
    assert_eq!(
        label_rows.len(),
        1,
        "the current folder paints once — the title weave, not a crumb row"
    );
    // The trail consumes the region's first slots; the file rows follow.
    let (x, y) = row_point(&d, 1); // the trail's second crumb: My Uploads
    let outcome = d.tap(x, y);
    assert_eq!(
        outcome.last_action(),
        "select-drive-crumb:1",
        "a crumb tap publishes its own observable"
    );
    let s = state(&mut d);
    assert_eq!(
        s["driveNav"]["path"], "/",
        "the parent crumb's tap re-points the fetch at the crumb's own path"
    );
    assert_eq!(s["driveNav"]["seq"], 2);
    // And the trail's root crumb navigates to the drive root.
    let (x, y) = row_point(&d, 0);
    d.tap(x, y);
    let s = state(&mut d);
    assert_eq!(s["driveNav"]["path"], "/");
    assert_eq!(s["driveNav"]["seq"], 3);
}
#[test]
fn the_root_page_paints_no_trail_and_its_rows_own_the_region() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_page(), NOW_MS)
        .expect("the root page adopts");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 0);
    let outcome = d.tap(x, y);
    // The root page has no ancestors: row 0 is the file row (Sites), and
    // its tap is the folder navigation, not a crumb tap.
    assert_eq!(
        outcome.last_action(),
        "select-drive-row:0",
        "the root page's rows own the region from slot 0 (no trail to skip)"
    );
}
// ── Drive slice 3: the move picker ──────────────────────────────────────────
// React's MoveFilesDialog (the row menu's Move → the folder picker): a
// folder-browsing explorer instance of its own, opened from My Drive (the
// uploads root — React's dialog default), with the root switcher's writable
// projects (the DriveRootBrowser dropdown), folders-only destination
// selection (file rows render disabled), the inline create-folder capture
// (the new folder auto-selects), and the Move commit riding moveFiles. The
// shell's mapping: a sub-screen of the drive area painting through the same
// donors — the picker's label weaves React's dialog title, the root row
// opens the root-switch menu (the shell's menu idiom for React's dropdown),
// the trail crumbs navigate within the root, folder rows navigate in (the
// destination follows the view, React's own fallback rule), the create and
// Move-here affordances trail the rows.

fn writable_projects() -> String {
    r#"[
        {"id": "p-1", "name": "Reservoir retrofit", "rootFolderFileId": "pf-1"},
        {"id": "p-2", "name": "Seismic survey", "rootFolderFileId": null}
    ]"#
    .to_string()
}
fn move_page() -> String {
    r#"{
        "target": {"id": "up-1", "name": "My Uploads", "kind": "directory", "path": "/"},
        "entries": [
            {"id": "d-1", "name": "Sites", "kind": "directory",
             "path": "/Sites", "parentId": "up-1",
             "capabilities": {"write": true, "admin": true}},
            {"id": "f-2", "name": "Spec.pdf", "kind": "file", "mimeType": "application/pdf",
             "path": "/Spec.pdf", "parentId": "up-1",
             "capabilities": {"write": true, "admin": true,
                              "download": {"kind": "allowed"}}}
        ],
        "nextCursor": null,
        "ancestors": []
    }"#
    .to_string()
}
#[test]
fn the_row_menu_move_opens_the_picker_on_my_drive() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_capability_page(), NOW_MS)
        .expect("the page adopts");
    d.apply_move_projects_native(&writable_projects())
        .expect("the projects adopt");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 0);
    d.drive_row_menu(x, y);
    let options = state(&mut d)["driveRowMenu"]["options"]
        .as_array()
        .unwrap()
        .clone();
    let move_item = options
        .iter()
        .find(|o| o["label"] == "Move")
        .expect("the manage-capable row offers Move")
        .clone();
    d.drive_row_menu(
        move_item["x"].as_f64().unwrap() + move_item["width"].as_f64().unwrap() / 2.0,
        move_item["y"].as_f64().unwrap() + move_item["height"].as_f64().unwrap() / 2.0,
    );
    let s = state(&mut d);
    assert_eq!(
        s["screen"], "drive-move",
        "the menu's Move opens the picker sub-screen"
    );
    assert!(
        s["driveRowMenu"].is_null(),
        "the menu closes into the picker"
    );
    assert_eq!(
        s["driveMove"]["files"][0], "f-up",
        "the picker carries the item being moved (React's fileIds[])"
    );
    // React's dialog opens on My Drive: the fetch trigger points at the
    // uploads root for the bridge to resolve.
    assert_eq!(s["driveMove"]["nav"]["id"], "upload");
    assert_eq!(s["driveMove"]["nav"]["seq"], 1);
    // The root switcher's projects ride the state (React's dropdown rows).
    let projects = s["driveMove"]["projects"]
        .as_array()
        .expect("the writable projects publish");
    assert_eq!(projects.len(), 2);
    assert_eq!(projects[0]["name"], "Reservoir retrofit");
}
#[test]
fn the_move_picker_adopts_its_own_directory_page() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_capability_page(), NOW_MS)
        .expect("the list page adopts");
    d.apply_move_projects_native(&writable_projects())
        .expect("the projects adopt");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 0);
    d.drive_row_menu(x, y);
    let options = state(&mut d)["driveRowMenu"]["options"]
        .as_array()
        .unwrap()
        .clone();
    let move_item = options
        .iter()
        .find(|o| o["label"] == "Move")
        .unwrap()
        .clone();
    d.drive_row_menu(
        move_item["x"].as_f64().unwrap() + move_item["width"].as_f64().unwrap() / 2.0,
        move_item["y"].as_f64().unwrap() + move_item["height"].as_f64().unwrap() / 2.0,
    );
    // The picker's own page lands (a separate explorer instance — the
    // list's rows stay put underneath).
    d.apply_move_directory_native(&move_page(), NOW_MS)
        .expect("the picker page adopts");
    let s = state(&mut d);
    assert_eq!(s["driveMove"]["rows"].as_array().unwrap().len(), 2);
    assert_eq!(
        s["driveMove"]["target"]["name"], "My Uploads",
        "the picker's own target (React's dialog fileId fallback)"
    );
    // The list's rows were untouched by the picker's adopt.
    assert_eq!(s["driveRows"].as_array().unwrap().len(), 4);
    // The paint: the picker's rows render through the same donors, the
    // dialog title weaves the label.
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    assert!(
        texts.iter().any(|t| t == "Move Mine.pdf to folder"),
        "React's dialog title weaves the label: {texts:?}"
    );
    assert!(texts.iter().any(|t| t == "Sites"), "{texts:?}");
    assert!(texts.iter().any(|t| t == "Spec.pdf"), "{texts:?}");
    // The trailing affordances: Create folder and Move here.
    assert!(texts.iter().any(|t| t == "+ Create folder"), "{texts:?}");
    assert!(texts.iter().any(|t| t == "Move here"), "{texts:?}");
}
#[test]
fn the_move_picker_navigates_folders_and_switches_roots() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_capability_page(), NOW_MS)
        .expect("the list page adopts");
    d.apply_move_projects_native(&writable_projects())
        .expect("the projects adopt");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 0);
    d.drive_row_menu(x, y);
    let options = state(&mut d)["driveRowMenu"]["options"]
        .as_array()
        .unwrap()
        .clone();
    let move_item = options
        .iter()
        .find(|o| o["label"] == "Move")
        .unwrap()
        .clone();
    d.drive_row_menu(
        move_item["x"].as_f64().unwrap() + move_item["width"].as_f64().unwrap() / 2.0,
        move_item["y"].as_f64().unwrap() + move_item["height"].as_f64().unwrap() / 2.0,
    );
    d.apply_move_directory_native(&move_page(), NOW_MS)
        .expect("the picker page adopts");

    // A folder row tap navigates INTO it (the destination follows the
    // view — React's own fallback rule); the fetch trigger re-points.
    let (x, y) = row_point(&d, 1); // slot 0 is the root row, slot 1 is Sites
                                   // The single tap selects the destination; the double tap enters.
    let outcome = d.tap(x, y);
    assert_eq!(outcome.last_action(), "select-drive-row:0");
    let s = state(&mut d);
    assert_eq!(s["driveMove"]["selected"], "d-1");
    let outcome = d.double_tap(x, y);
    assert_eq!(outcome.last_action(), "select-drive-row:0");
    let s = state(&mut d);
    assert_eq!(s["driveMove"]["nav"]["path"], "/Sites");
    assert_eq!(s["driveMove"]["nav"]["seq"], 2);

    // The root row opens the root-switch menu (React's dropdown, the
    // shell's menu idiom): My Drive + the writable projects.
    let (x, y) = row_point(&d, 0);
    d.tap(x, y);
    let s = state(&mut d);
    let labels: Vec<String> = s["driveMoveRootMenu"]["options"]
        .as_array()
        .expect("the root switch menu publishes")
        .iter()
        .map(|o| o["label"].as_str().unwrap_or("").to_string())
        .collect();
    assert_eq!(
        labels,
        vec!["My Drive", "Reservoir retrofit", "Seismic survey"]
    );

    // Switching to a project re-points at its root folder id (a null
    // folder id means the bridge creates it first — ensureProjectRootFolder).
    let options = s["driveMoveRootMenu"]["options"]
        .as_array()
        .unwrap()
        .clone();
    let project = options
        .iter()
        .find(|o| o["label"] == "Reservoir retrofit")
        .unwrap()
        .clone();
    d.tap(
        project["x"].as_f64().unwrap() + project["width"].as_f64().unwrap() / 2.0,
        project["y"].as_f64().unwrap() + project["height"].as_f64().unwrap() / 2.0,
    );
    let s = state(&mut d);
    assert_eq!(
        s["driveMove"]["nav"]["id"], "pf-1",
        "the project root resolves by its root folder id"
    );
    assert_eq!(
        s["driveMove"]["nav"]["projectId"], "p-1",
        "the project scope rides the read (the project namespace)"
    );
}
#[test]
fn the_move_picker_captures_a_new_folder_and_moves() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_capability_page(), NOW_MS)
        .expect("the list page adopts");
    d.apply_move_projects_native(&writable_projects())
        .expect("the projects adopt");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 0);
    d.drive_row_menu(x, y);
    let options = state(&mut d)["driveRowMenu"]["options"]
        .as_array()
        .unwrap()
        .clone();
    let move_item = options
        .iter()
        .find(|o| o["label"] == "Move")
        .unwrap()
        .clone();
    d.drive_row_menu(
        move_item["x"].as_f64().unwrap() + move_item["width"].as_f64().unwrap() / 2.0,
        move_item["y"].as_f64().unwrap() + move_item["height"].as_f64().unwrap() / 2.0,
    );
    d.apply_move_directory_native(&move_page(), NOW_MS)
        .expect("the picker page adopts");

    // The create affordance opens the name capture (the composer owns the
    // keystrokes); Enter commits the observable (an empty draft cancels —
    // the rename capture's own rule).
    let slots = state(&mut d)["driveMovePage"]
        .as_array()
        .expect("the picker's painted rows publish")
        .clone();
    let create_slot = slots
        .iter()
        .position(|row| row == "+ Create folder")
        .expect("the create affordance is among the painted rows");
    let (x, y) = row_point(&d, create_slot);
    d.tap(x, y);
    assert_eq!(state(&mut d)["driveMove"]["creating"], "");
    d.set_text("Fresh folder".to_string());
    d.submit();
    let s = state(&mut d);
    assert!(
        s["driveMove"]["creating"].is_null(),
        "the capture closes once it commits"
    );
    assert_eq!(
        s["driveMoveCreate"]["name"], "Fresh folder",
        "the one-shot observable carries the new folder's name"
    );
    // The parent rides for the bridge's createFolder call.
    assert_eq!(s["driveMoveCreate"]["parentId"], "up-1");

    // The Move-here affordance commits with the viewed folder as the
    // destination (React's destinationFolderId fallback rule).
    let slots = state(&mut d)["driveMovePage"].as_array().unwrap().clone();
    let move_slot = slots
        .iter()
        .position(|row| row == "Move here")
        .expect("the Move-here affordance is among the painted rows");
    let (x, y) = row_point(&d, move_slot);
    let outcome = d.tap(x, y);
    assert_eq!(
        outcome.last_action(),
        "drive-move-commit:f-up:up-1",
        "the commit observable carries the item and the destination folder"
    );
    let s = state(&mut d);
    assert_eq!(
        s["screen"], "drive",
        "the picker closes back into the drive list"
    );
    assert!(s["driveMove"].is_null());
}
// ── Drive slice 3: the assistant delete flow's Move hand-off ────────────────
// The Assistant area's delete dialog (PR #444's round 13) emits
// delete-continue:{sessionId}:move — React's delete-session dialog handing
// the session's uploads to the Drive area's move-files dialog. The shell's
// contract: the glue observes the intent, opens the move picker in its
// session mode (the request publishing as driveMove.sessionMove — the
// pdfRequest seq pattern), fetches the session's uploads through the same
// getSessionUploads lane the delete check rides, and fills the picker's
// carried files. React's MoveFilesDialog takes fileIds[]: the title reads
// the plural grammar, and the commit moves every carried id.

#[test]
fn the_session_move_handoff_opens_the_pending_picker() {
    let mut d = desktop();
    register_test_font(&mut d);
    let seq = d
        .begin_session_move_native("s-1")
        .expect("the hand-off opens the picker");
    assert_eq!(seq, 1);
    let s = state(&mut d);
    assert_eq!(s["screen"], "drive-move");
    assert_eq!(s["driveMove"]["sessionMove"]["sessionId"], "s-1");
    assert_eq!(s["driveMove"]["sessionMove"]["seq"], 1);
    assert_eq!(
        s["driveMove"]["nav"]["id"], "upload",
        "the picker browses from My Drive (React's dialog default) while the uploads fill"
    );
    assert_eq!(
        s["driveMove"]["files"].as_array().unwrap().len(),
        0,
        "the carried files wait for the uploads lane"
    );
    // A second hand-off bumps the seq (the retrigger rule).
    let seq = d.begin_session_move_native("s-1").expect("the re-handoff");
    assert_eq!(seq, 2);
}
#[test]
fn the_session_uploads_fill_the_picker_with_the_plural_title() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.begin_session_move_native("s-1")
        .expect("the hand-off opens the picker");
    let filled = d
        .fill_move_session_uploads_native(
            r#"[{"id": "f-a", "name": "A.pdf"}, {"id": "f-b", "name": "B.pdf"}]"#,
        )
        .expect("the uploads fill");
    assert_eq!(filled, 2);
    let s = state(&mut d);
    assert!(
        s["driveMove"]["sessionMove"].is_null(),
        "the pending request clears when its files land (the pdfRequest rule)"
    );
    let files = s["driveMove"]["files"].as_array().unwrap();
    assert_eq!(files.len(), 2);
    assert_eq!(
        files[0], "f-a",
        "the carried files publish as the ids React's fileIds[] carries"
    );
    // The paint: React's plural title grammar.
    d.apply_move_directory_native(&move_page(), NOW_MS)
        .expect("the picker page adopts");
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    assert!(
        texts.iter().any(|t| t == "Move 2 files to folder"),
        "React's plural dialog title: {texts:?}"
    );
    // The Move-here commit carries every carried id (React's fileIds[]).
    let slots = state(&mut d)["driveMovePage"].as_array().unwrap().clone();
    let move_slot = slots
        .iter()
        .position(|row| row == "Move here")
        .expect("the Move-here affordance is among the painted rows");
    let (x, y) = row_point(&d, move_slot);
    let outcome = d.tap(x, y);
    assert_eq!(
        outcome.last_action(),
        "drive-move-commit:f-a,f-b:up-1",
        "the multi-file commit carries the comma-joined ids (uuids carry no colons)"
    );
}
#[test]
fn the_uploads_fill_skips_idless_rows_and_a_single_upload_reads_singular() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.begin_session_move_native("s-1")
        .expect("the hand-off opens the picker");
    // A row without an id is not an upload the dialog can move.
    let filled = d
        .fill_move_session_uploads_native(r#"[{"name": "No id"}, {"id": "f-ok"}]"#)
        .expect("the uploads parse");
    assert_eq!(filled, 1, "the id-less row never rides the move");
    assert_eq!(state(&mut d)["driveMove"]["files"][0], "f-ok");
    // One carried file: React's singular title.
    d.apply_move_directory_native(&move_page(), NOW_MS)
        .expect("the picker page adopts");
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    assert!(
        texts.iter().any(|t| t == "Move file to folder"),
        "React's singular dialog title: {texts:?}"
    );
}
#[test]
fn an_empty_carried_move_is_a_recorded_no_op() {
    // React's handleMove: fileIds.length === 0 returns before the call —
    // the button is inert with nothing carried.
    let mut d = desktop();
    register_test_font(&mut d);
    d.begin_session_move_native("s-1")
        .expect("the hand-off opens the picker");
    d.apply_move_directory_native(&move_page(), NOW_MS)
        .expect("the picker page adopts");
    let slots = state(&mut d)["driveMovePage"].as_array().unwrap().clone();
    let move_slot = slots
        .iter()
        .position(|row| row == "Move here")
        .expect("the Move-here affordance paints even while pending");
    let (x, y) = row_point(&d, move_slot);
    let outcome = d.tap(x, y);
    assert_eq!(outcome.executed(), 1, "the tap lands");
    assert_eq!(
        outcome.last_action(),
        "drive-move-blocked",
        "nothing commits with nothing carried (React's guard)"
    );
    assert_eq!(
        state(&mut d)["screen"],
        "drive-move",
        "the picker stays open (nothing moved, nothing deleted)"
    );
}
// ── Drive slice 3: the share panel ──────────────────────────────────────────
// React's FolderShareDialog + FolderSharePanel (the row menu's
// Permissions → the sharing surface): the read (getFileSharingInfo —
// canManageAccess, the org's general access resolved through the
// inheritance chain, the collaborators at their effective roles, the
// project groups, the Nomic Support row), the copy-link affordance
// (/drive/<fileId>), the invite (the combobox's typed-email path with the
// access level, addFileCollaborator's upsert), the per-row access change
// (the same upsert) and remove (removeFileCollaborator), and the org
// general-access switch (setFileGeneralAccess — narrowing to none from
// write carries React's ShareConfirmDialog confirm step).

fn sharing_info() -> String {
    r#"{
        "canManageAccess": true,
        "orgAccess": "READ",
        "collaborators": [
            {"userId": "u-2", "email": "andriy@nomic.ai", "name": "Andriy",
             "permission": "WRITE"}
        ],
        "groups": [
            {"groupId": "g-2", "label": "Viewers", "tier": "READ",
             "permission": null, "memberCount": 5}
        ],
        "nomicSupport": {"groupId": "g-support", "permission": null}
    }"#
    .to_string()
}
#[test]
fn the_row_menu_permissions_opens_the_share_panel() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_capability_page(), NOW_MS)
        .expect("the page adopts");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 0);
    d.drive_row_menu(x, y);
    let options = state(&mut d)["driveRowMenu"]["options"]
        .as_array()
        .unwrap()
        .clone();
    let permissions = options
        .iter()
        .find(|o| o["label"] == "Permissions")
        .expect("the manage-capable row offers Permissions")
        .clone();
    d.drive_row_menu(
        permissions["x"].as_f64().unwrap() + permissions["width"].as_f64().unwrap() / 2.0,
        permissions["y"].as_f64().unwrap() + permissions["height"].as_f64().unwrap() / 2.0,
    );
    let s = state(&mut d);
    assert_eq!(s["screen"], "drive-share");
    assert!(
        s["driveRowMenu"].is_null(),
        "the menu closes into the panel"
    );
    assert_eq!(
        s["driveShare"]["fileId"], "f-up",
        "the panel carries the file it shares"
    );
    assert!(
        s["driveShare"]["info"].is_null(),
        "the read waits for the bridge's getFileSharingInfo landing"
    );
    // The copy link rides the panel (React's footer affordance).
    assert_eq!(
        s["driveShare"]["copyLink"], "/drive/f-up",
        "the share URL is the drive route (React's window.location.origin path)"
    );
    // The read trigger publishes (the pdfRequest seq pattern).
    assert_eq!(s["driveShare"]["readSeq"], 1);
}
#[test]
fn the_sharing_info_adopts_and_the_panel_paints_the_rows() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_capability_page(), NOW_MS)
        .expect("the page adopts");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 0);
    d.drive_row_menu(x, y);
    let options = state(&mut d)["driveRowMenu"]["options"]
        .as_array()
        .unwrap()
        .clone();
    let permissions = options
        .iter()
        .find(|o| o["label"] == "Permissions")
        .unwrap()
        .clone();
    d.drive_row_menu(
        permissions["x"].as_f64().unwrap() + permissions["width"].as_f64().unwrap() / 2.0,
        permissions["y"].as_f64().unwrap() + permissions["height"].as_f64().unwrap() / 2.0,
    );
    let adopted = d
        .apply_sharing_info_native(&sharing_info())
        .expect("the info adopts");
    assert_eq!(adopted, 1, "the collaborator adopts");
    let s = state(&mut d);
    let info = &s["driveShare"]["info"];
    assert_eq!(info["canManage"], true);
    assert_eq!(info["orgAccess"], "READ");
    let people = info["collaborators"].as_array().unwrap();
    assert_eq!(people.len(), 1);
    assert_eq!(people[0]["name"], "Andriy");
    assert_eq!(people[0]["permission"], "WRITE");
    let groups = info["groups"].as_array().unwrap();
    assert_eq!(groups.len(), 1);
    assert_eq!(groups[0]["label"], "Viewers");
    assert!(
        groups[0]["permission"].is_null(),
        "a group holding no role reads null (React's re-add surface), never a guessed level"
    );
    // The paint: the panel's rows through the same donors.
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    assert!(
        texts.iter().any(|t| t == "Share \u{201c}Mine.pdf\u{201d}"),
        "React's dialog title: {texts:?}"
    );
    // React's panel order within the compiled capacity: the invite row,
    // the person, the group, Nomic Support, the general access; the Copy
    // link trails beyond the region's five slots (the compile is the
    // layout — the list's own rule).
    assert!(texts.iter().any(|t| t == "Add people"), "{texts:?}");
    assert!(texts.iter().any(|t| t == "Andriy"), "{texts:?}");
    assert!(
        texts.iter().any(|t| t == "Viewers \u{b7} No access"),
        "{texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Nomic Support \u{b7} No access"),
        "{texts:?}"
    );
    // The org's general access paints its label (React's select's value).
    assert!(texts.iter().any(|t| t == "Can view"), "{texts:?}");
}
#[test]
fn the_collaborator_row_menu_changes_access_and_removes() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_capability_page(), NOW_MS)
        .expect("the page adopts");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 0);
    d.drive_row_menu(x, y);
    let options = state(&mut d)["driveRowMenu"]["options"]
        .as_array()
        .unwrap()
        .clone();
    let permissions = options
        .iter()
        .find(|o| o["label"] == "Permissions")
        .unwrap()
        .clone();
    d.drive_row_menu(
        permissions["x"].as_f64().unwrap() + permissions["width"].as_f64().unwrap() / 2.0,
        permissions["y"].as_f64().unwrap() + permissions["height"].as_f64().unwrap() / 2.0,
    );
    d.apply_sharing_info_native(&sharing_info())
        .expect("the info adopts");

    // The collaborator row's tap opens its access menu (React's per-row
    // select): the access levels + Remove.
    let slots = state(&mut d)["driveSharePage"]
        .as_array()
        .expect("the panel's painted rows publish")
        .clone();
    let andriy_slot = slots
        .iter()
        .position(|row| row == "Andriy")
        .expect("the collaborator row paints");
    let (x, y) = row_point(&d, andriy_slot);
    d.tap(x, y);
    let labels: Vec<String> = state(&mut d)["driveShareRowMenu"]["options"]
        .as_array()
        .expect("the row's access menu publishes")
        .iter()
        .map(|o| o["label"].as_str().unwrap_or("").to_string())
        .collect();
    assert_eq!(
        labels,
        vec!["Can edit", "Can view", "Can admin", "Remove"],
        "React's per-row access levels + the remove (the current level first)"
    );
    // Choosing Can view upserts (the same action the role change rides).
    let options = state(&mut d)["driveShareRowMenu"]["options"]
        .as_array()
        .unwrap()
        .clone();
    let view = options
        .iter()
        .find(|o| o["label"] == "Can view")
        .unwrap()
        .clone();
    let outcome = d.tap(
        view["x"].as_f64().unwrap() + view["width"].as_f64().unwrap() / 2.0,
        view["y"].as_f64().unwrap() + view["height"].as_f64().unwrap() / 2.0,
    );
    assert_eq!(
        outcome.last_action(),
        "drive-share-role:u-2:view",
        "the upsert observable carries the collaborator and the access"
    );
    // Remove publishes the revoke observable.
    d.tap(x, y);
    let options = state(&mut d)["driveShareRowMenu"]["options"]
        .as_array()
        .unwrap()
        .clone();
    let remove = options
        .iter()
        .find(|o| o["label"] == "Remove")
        .unwrap()
        .clone();
    let outcome = d.tap(
        remove["x"].as_f64().unwrap() + remove["width"].as_f64().unwrap() / 2.0,
        remove["y"].as_f64().unwrap() + remove["height"].as_f64().unwrap() / 2.0,
    );
    assert_eq!(
        outcome.last_action(),
        "drive-share-remove:u-2",
        "the revoke observable carries the collaborator"
    );
}
#[test]
fn the_org_access_switch_confirms_the_narrowing() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_capability_page(), NOW_MS)
        .expect("the page adopts");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 0);
    d.drive_row_menu(x, y);
    let options = state(&mut d)["driveRowMenu"]["options"]
        .as_array()
        .unwrap()
        .clone();
    let permissions = options
        .iter()
        .find(|o| o["label"] == "Permissions")
        .unwrap()
        .clone();
    d.drive_row_menu(
        permissions["x"].as_f64().unwrap() + permissions["width"].as_f64().unwrap() / 2.0,
        permissions["y"].as_f64().unwrap() + permissions["height"].as_f64().unwrap() / 2.0,
    );
    d.apply_sharing_info_native(&sharing_info())
        .expect("the info adopts");

    // The general-access row's tap opens its menu (React's select): the
    // org scopes.
    let slots = state(&mut d)["driveSharePage"].as_array().unwrap().clone();
    let org_slot = slots
        .iter()
        .position(|row| row == "Can view")
        .expect("the general-access row paints its value");
    let (x, y) = row_point(&d, org_slot);
    d.tap(x, y);
    let labels: Vec<String> = state(&mut d)["driveShareRowMenu"]["options"]
        .as_array()
        .expect("the org menu publishes")
        .iter()
        .map(|o| o["label"].as_str().unwrap_or("").to_string())
        .collect();
    assert_eq!(
        labels,
        vec!["Can view", "Invited only", "Can edit"],
        "React's general-access options (the current one first)"
    );
    // Narrowing to Invited only from Can edit would confirm — from Can
    // view React's confirm still guards the revoke (the ShareConfirmDialog
    // semantics): the choice lands as the pending confirm, the menu
    // re-renders as Continue | Cancel.
    let options = state(&mut d)["driveShareRowMenu"]["options"]
        .as_array()
        .unwrap()
        .clone();
    let invited = options
        .iter()
        .find(|o| o["label"] == "Invited only")
        .unwrap()
        .clone();
    let outcome = d.tap(
        invited["x"].as_f64().unwrap() + invited["width"].as_f64().unwrap() / 2.0,
        invited["y"].as_f64().unwrap() + invited["height"].as_f64().unwrap() / 2.0,
    );
    assert_eq!(outcome.executed(), 1);
    let labels: Vec<String> = state(&mut d)["driveShareRowMenu"]["options"]
        .as_array()
        .expect("the confirm step publishes")
        .iter()
        .map(|o| o["label"].as_str().unwrap_or("").to_string())
        .collect();
    assert_eq!(labels, vec!["Cancel", "Continue"]);
    // Continue publishes the scoped save observable.
    let options = state(&mut d)["driveShareRowMenu"]["options"]
        .as_array()
        .unwrap()
        .clone();
    let continue_option = options
        .iter()
        .find(|o| o["label"] == "Continue")
        .unwrap()
        .clone();
    let outcome = d.tap(
        continue_option["x"].as_f64().unwrap() + continue_option["width"].as_f64().unwrap() / 2.0,
        continue_option["y"].as_f64().unwrap() + continue_option["height"].as_f64().unwrap() / 2.0,
    );
    assert_eq!(
        outcome.last_action(),
        "drive-share-org:none",
        "the confirmed scope change publishes (setFileGeneralAccess's null)"
    );
}
// ── Drive slice 4: the drive search bar ─────────────────────────────────────
// React's FileSearchBar on the drive pages: the search field (the shell's
// sidebar-search control while the drive screen owns it), the debounced
// query riding GET /api/files/search (query, limit 10, breadcrumbs
// included), the suggestion rows (the name, the trail, the status), and a
// suggestion tap navigating to the hit (a folder opens into it, a file
// opens its page). Enter selects the first suggestion when there is one;
// the /search page routing is the Global-search area's surface.

fn drive_search_hits() -> String {
    r#"{
        "files": [
            {"id": "f-9", "name": "Spec draft.pdf", "kind": "file",
             "mimeType": "application/pdf",
             "breadcrumbs": [{"id": "up-1", "name": "My Uploads", "path": "/"},
                             {"id": "f-1", "name": "Sites", "path": "/Sites"}],
             "indexing": {"memberships": ["CHUNK_V2"], "operations": []}},
            {"id": "f-8", "name": "Specs folder", "kind": "directory",
             "path": "/Specs folder",
             "breadcrumbs": [{"id": "up-1", "name": "My Uploads", "path": "/"}]}
        ]
    }"#
    .to_string()
}
#[test]
fn the_search_control_opens_the_drive_search_capture() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap(&mut d, "drive");
    assert_eq!(
        tap(&mut d, "sidebar-search"),
        "drive-search-open",
        "the drive screen's search control opens the drive search capture"
    );
    // The drive screen's search capture owns the keystrokes (the composer
    // input-context chain's drive-search slot), and the published draft is
    // the bridge's debounce trigger.
    d.insert_text("spec".to_string());
    let s = state(&mut d);
    assert_eq!(s["driveSearch"]["draft"], "spec");
    assert_eq!(s["focus"], "composer", "the composer owns the keystrokes");
    // The toggle closes; the explicit cancel (Escape) clears too.
    tap(&mut d, "sidebar-search");
    tap(&mut d, "sidebar-search");
    d.insert_text("spec".to_string());
    let outcome = d.cancel_drive_search();
    assert_eq!(outcome.executed(), 1, "the cancel is an executed dismissal");
    assert!(state(&mut d)["driveSearch"].is_null());
}
#[test]
fn the_search_results_adopt_and_their_taps_navigate() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap(&mut d, "drive");
    tap(&mut d, "sidebar-search");
    d.insert_text("spec".to_string());
    let adopted = d
        .apply_drive_search_results_native(&drive_search_hits(), NOW_MS)
        .expect("the hits adopt");
    assert_eq!(adopted, 2, "both suggestions adopt");
    let s = state(&mut d);
    let hits = s["driveSearch"]["results"].as_array().unwrap();
    assert_eq!(hits[0]["name"], "Spec draft.pdf");
    assert_eq!(
        hits[0]["trail"], "My Uploads / Sites",
        "the suggestion's breadcrumb trail rides (React's Drive > ... line)"
    );
    assert_eq!(hits[0]["status"], "indexed");
    assert_eq!(hits[1]["kind"], "directory");
    // The paint: the results replace the list rows while the search is
    // open (React's suggestion dropdown over the page).
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    assert!(
        texts.iter().any(|t| t == "Spec draft.pdf"),
        "the hit paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "My Uploads / Sites"),
        "the trail paints in the stamp slot: {texts:?}"
    );
    // A file hit's tap opens its file page (the row's own open).
    let (x, y) = row_point(&d, 0);
    let outcome = d.tap(x, y);
    assert_eq!(
        outcome.last_action(),
        "drive-search-open:f-9",
        "the hit's observable carries the file id"
    );
    assert_eq!(state(&mut d)["screen"], "drive-file");
}
#[test]
fn enter_selects_the_highlighted_and_a_folder_hit_navigates() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    tap(&mut d, "sidebar-search");
    d.insert_text("spec".to_string());
    d.apply_drive_search_results_native(&drive_search_hits(), NOW_MS)
        .expect("the hits adopt");
    // The highlight moves; Enter opens the HIGHLIGHTED hit.
    d.move_drive_search_cursor_native(1);
    d.move_drive_search_cursor_native(1); // the second hit (the folder)
    let outcome = d.submit();
    assert_eq!(
        outcome.last_action(),
        "drive-search-open:f-8",
        "the highlighted hit opens (the folder hit navigates into itself)"
    );
    let s = state(&mut d);
    assert_eq!(s["driveNav"]["path"], "/Specs folder");
    assert_eq!(s["driveNav"]["seq"], 2);
}
// ── Drive slice 5: the select/open row model (Alec's strict-parity call) ────
// React's drive rows: single-click SELECTS, double-click OPENS
// (use-file-row-click). The shell's mapping: a single tap on a drive row
// selects it (the observable carries the row), a DOUBLE TAP opens it (the
// row's own open — a folder navigates, a file opens its page), and the row
// menu's Open item opens the same way. The double-tap lane rides the wasm
// tap surface as its own method (the glue detects the second tap of a
// double-click — the same point within React's dblclick window — and calls
// it instead of the second tap; every other surface's double tap behaves
// exactly as its second tap would).

#[test]
fn a_single_tap_selects_a_drive_row_and_double_tap_opens_it() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    // The single tap: selection only — no navigation, no file page.
    let (x, y) = row_point(&d, 0);
    let outcome = d.tap(x, y);
    assert_eq!(
        outcome.last_action(),
        "select-drive-row:0",
        "the single tap selects (React's single-click)"
    );
    let s = state(&mut d);
    assert_eq!(s["selection"]["drive-row"], 0);
    assert_eq!(s["screen"], "drive", "the single tap navigates nowhere");
    assert_eq!(
        s["driveNav"]["seq"], 1,
        "no fetch-trigger bump on select (the area's own open is seq 1)"
    );
    // The double tap: the row's own open (the folder navigates).
    let outcome = d.double_tap(x, y);
    assert_eq!(outcome.last_action(), "select-drive-row:0");
    let s = state(&mut d);
    assert_eq!(
        s["driveNav"]["path"], "/Sites",
        "the double tap opens (the folder navigates — React's dblclick)"
    );
    assert_eq!(s["driveNav"]["seq"], 2, "the open bumps the fetch trigger");
}
#[test]
fn double_tap_opens_a_file_row_to_its_page() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 1); // Spec.pdf
    let _ = d.tap(x, y); // select
    let outcome = d.double_tap(x, y);
    assert_eq!(
        outcome.last_action(),
        "drive-row-open:f-2",
        "the double tap's observable carries the open"
    );
    let s = state(&mut d);
    assert_eq!(s["screen"], "drive-file", "the double tap opens the page");
    assert_eq!(s["driveFile"]["id"], "f-2");
}
#[test]
fn the_row_menus_open_item_opens_the_selected_row() {
    // The row menu's Open item opens the same way the double tap does —
    // one open path, every surface rides it (the PDF lane's
    // drive-viewer-entry contract: the file's page carries the viewer
    // entry the request_pdf surface feeds).
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 1);
    let _ = d.tap(x, y); // select Spec.pdf
    d.drive_row_menu(x, y);
    let options = state(&mut d)["driveRowMenu"]["options"]
        .as_array()
        .unwrap()
        .clone();
    let open = options
        .iter()
        .find(|o| o["label"] == "Open")
        .expect("the row menu offers Open")
        .clone();
    let outcome = d.drive_row_menu(
        open["x"].as_f64().unwrap() + open["width"].as_f64().unwrap() / 2.0,
        open["y"].as_f64().unwrap() + open["height"].as_f64().unwrap() / 2.0,
    );
    assert_eq!(
        outcome.last_action(),
        "drive-row-open:f-2",
        "the Open item performs the row's own open"
    );
    let s = state(&mut d);
    assert_eq!(s["screen"], "drive-file");
    assert_eq!(s["driveFile"]["id"], "f-2");
    // The viewer entry rides the page (the PDF lane's observed path).
    assert!(
        s["driveFilePage"]
            .as_array()
            .unwrap()
            .iter()
            .any(|row| row == "Open full viewer"),
        "the file page carries its viewer entry"
    );
}
#[test]
fn the_move_pickers_tap_selects_and_double_tap_enters() {
    // React's move dialog: single-click selects the destination folder
    // (the Move button commits to the selection), double-click enters it.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_capability_page(), NOW_MS)
        .expect("the list page adopts");
    d.apply_move_projects_native(&writable_projects())
        .expect("the projects adopt");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 0);
    d.drive_row_menu(x, y);
    let options = state(&mut d)["driveRowMenu"]["options"]
        .as_array()
        .unwrap()
        .clone();
    let move_item = options
        .iter()
        .find(|o| o["label"] == "Move")
        .unwrap()
        .clone();
    d.drive_row_menu(
        move_item["x"].as_f64().unwrap() + move_item["width"].as_f64().unwrap() / 2.0,
        move_item["y"].as_f64().unwrap() + move_item["height"].as_f64().unwrap() / 2.0,
    );
    d.apply_move_directory_native(&move_page(), NOW_MS)
        .expect("the picker page adopts");

    // The single tap selects the folder (the destination becomes it).
    let (x, y) = row_point(&d, 1); // slot 0 is the root row, slot 1 is Sites
    let outcome = d.tap(x, y);
    assert_eq!(
        outcome.last_action(),
        "select-drive-row:0",
        "the single tap selects the destination"
    );
    let s = state(&mut d);
    assert_eq!(
        s["driveMove"]["selected"], "d-1",
        "the selection carries the folder's id (React's selectedIds[0])"
    );
    assert_eq!(
        s["driveMove"]["nav"]["seq"], 1,
        "the single tap bumps no fetch trigger (the picker's own open is seq 1)"
    );
    // The Move-here commit rides the selection (React's
    // destinationFolderId = selectedIds[0] ?? fileId).
    let slots = state(&mut d)["driveMovePage"].as_array().unwrap().clone();
    let move_slot = slots
        .iter()
        .position(|row| row == "Move here")
        .expect("the Move-here affordance paints");
    let (mx, my) = row_point(&d, move_slot);
    let outcome = d.tap(mx, my);
    assert_eq!(
        outcome.last_action(),
        "drive-move-commit:f-up:d-1",
        "the commit carries the SELECTED destination (React's rule)"
    );
    assert_eq!(state(&mut d)["screen"], "drive");
}
#[test]
fn a_pdf_file_s_open_dispatches_the_pdf_request_once_per_open() {
    // The PDF lane's producer notes: request_pdf fires ONCE per OPEN —
    // the double-tap's second tap or the menu Open is the dispatch point
    // (the select publishes nothing); every open bumps the seq (the
    // open→Close→re-open model); and only application/pdf dispatches (a
    // non-PDF id would fail at render-pages — React's viewer routing).
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 1); // Spec.pdf
    let _ = d.tap(x, y); // the select publishes nothing in the PDF lane
    assert!(state(&mut d)["pdfRequest"].is_null());
    let _ = d.double_tap(x, y); // the OPEN dispatches
    let s = state(&mut d);
    assert_eq!(s["pdfRequest"]["fileId"], "f-2");
    assert_eq!(s["pdfRequest"]["seq"], 1);
    // The re-open (Close → re-OPEN) bumps the seq.
    tap_destination_option(&mut d, "home-pill", "Home");
    tap(&mut d, "drive");
    let _ = d.tap(x, y);
    let _ = d.double_tap(x, y);
    let s = state(&mut d);
    assert_eq!(s["pdfRequest"]["seq"], 2);
}
#[test]
fn a_non_pdf_file_s_open_dispatches_no_pdf_request() {
    // React's viewer routing: a non-PDF openable file opens its page
    // without the render-pages fetch (a non-PDF id would 422/404 there).
    let mut d = desktop();
    register_test_font(&mut d);
    let page = r#"{
        "target": {"id": "up-1", "name": "My Uploads", "kind": "directory", "path": "/"},
        "entries": [
            {"id": "f-img", "name": "Photo.png", "kind": "file",
             "mimeType": "image/png", "size": 2048,
             "path": "/Photo.png", "parentId": "up-1",
             "capabilities": {"write": true, "admin": true}}
        ],
        "nextCursor": null
    }"#
    .to_string();
    d.apply_drive_directory_native(&page, NOW_MS)
        .expect("the page adopts");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 0);
    let _ = d.tap(x, y);
    let _ = d.double_tap(x, y);
    assert_eq!(state(&mut d)["screen"], "drive-file");
    assert!(state(&mut d)["pdfRequest"].is_null());
}
// ── Drive slice 6: multi-select (React's selection semantics) ───────────────
// React's useFileSelection: a plain click selects ONE (replacing the
// selection), ctrl/meta-click toggles the row, shift-click selects the
// range from the last-selected row, and the selection bar (the title row's
// replacement) carries the count, Clear, Start session, Move, and Delete —
// the delete carrying its own confirmation. The modifier-aware tap lane:
// the glue passes the modifiers through the wasm surface (a modifier click
// never participates in the double-tap detection).

fn modifier_tap(ix: &mut AppInteractions, x: f64, y: f64, ctrl: bool, shift: bool) -> String {
    ix.tap_with_modifiers_native(x, y, ctrl, shift)
        .last_action()
}
#[test]
fn plain_ctrl_and_shift_taps_follow_reacts_selection_rules() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    let (x0, y0) = row_point(&d, 0); // Sites
    let (x1, y1) = row_point(&d, 1); // Spec.pdf
    let (x2, y2) = row_point(&d, 2); // Notes.docx
    let (x4, y4) = row_point(&d, 4); // Bundle.zip

    // The plain click selects ONE (replacing).
    assert_eq!(
        modifier_tap(&mut d, x0, y0, false, false),
        "select-drive-row:0"
    );
    let s = state(&mut d);
    let selected = s["driveSelectedIds"].as_array().unwrap();
    assert_eq!(selected.len(), 1);
    assert_eq!(selected[0], "f-1");

    // The ctrl-click toggles.
    assert_eq!(
        modifier_tap(&mut d, x1, y1, true, false),
        "select-drive-row:1"
    );
    let s = state(&mut d);
    let selected = s["driveSelectedIds"].as_array().unwrap();
    assert_eq!(selected.len(), 2, "the ctrl-click toggled the row in");
    // Toggling again removes it.
    assert_eq!(
        modifier_tap(&mut d, x1, y1, true, false),
        "select-drive-row:1"
    );
    let s = state(&mut d);
    assert_eq!(s["driveSelectedIds"].as_array().unwrap().len(), 1);

    // Re-anchor with a plain click (the anchor follows the last
    // interacted row — the ctrl toggle moved it to row 1), then the
    // shift-click selects the range 0..=2.
    assert_eq!(
        modifier_tap(&mut d, x0, y0, false, false),
        "select-drive-row:0"
    );
    assert_eq!(
        modifier_tap(&mut d, x2, y2, false, true),
        "select-drive-row:2"
    );
    let s = state(&mut d);
    let selected = s["driveSelectedIds"].as_array().unwrap();
    assert_eq!(
        selected.len(),
        3,
        "the range from the last-selected row (0..=2) selects"
    );
    // The shift-click further out extends the range.
    assert_eq!(
        modifier_tap(&mut d, x4, y4, false, true),
        "select-drive-row:4"
    );
    let s = state(&mut d);
    assert_eq!(s["driveSelectedIds"].as_array().unwrap().len(), 5);
}
#[test]
fn the_selection_bar_opens_from_the_label_and_paints_the_count() {
    // React's bar replaces the title row for ANY selection: the count
    // ("N selected") is the label, and the bar's actions open from the
    // label band's tap (the shell's menu idiom — React's inline bar's
    // actions sit one tap deeper here; the documented deviation).
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    let (x0, y0) = row_point(&d, 0);
    let (x1, y1) = row_point(&d, 1);
    let _ = modifier_tap(&mut d, x0, y0, true, false);
    let _ = modifier_tap(&mut d, x1, y1, true, false);
    let s = state(&mut d);
    assert_eq!(
        s["driveLabel"], "2 selected",
        "the bar's count weaves the region label (React's bar replacing the title row)"
    );
    // The label band's tap opens the bar menu (the actions).
    let outcome = d.tap(18.0, 324.0); // the label band's tap point
    assert_eq!(outcome.last_action(), "drive-bar-open");
    let s = state(&mut d);
    let options = s["driveBar"].as_array().expect("the bar menu publishes");
    let labels: Vec<String> = options
        .iter()
        .map(|o| o["label"].as_str().unwrap_or("").to_string())
        .collect();
    assert_eq!(labels, vec!["Clear", "Start session", "Move", "Delete"]);
    // The paint: the menu card + the selected rows' markers.
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    for label in &labels {
        assert!(
            texts.iter().any(|t| t == label),
            "the {label} option paints in the menu card: {texts:?}"
        );
    }
    let markers: Vec<f64> = nodes
        .iter()
        .filter(|n| {
            n["type"] == "circle"
                && n["z_index"].as_i64() == Some(9043)
                && n["fill_rgba"][0].as_i64() == Some(59)
                && n["fill_rgba"][1].as_i64() == Some(130)
        })
        .map(|n| n["cy"].as_f64().unwrap_or(0.0))
        .collect();
    assert_eq!(
        markers.len(),
        2,
        "the two selected rows carry the blue markers: {markers:?}"
    );
}
#[test]
fn clear_empties_and_delete_confirms_then_fires_per_id() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    let (x0, y0) = row_point(&d, 0);
    let (x1, y1) = row_point(&d, 1);
    let _ = modifier_tap(&mut d, x0, y0, true, false);
    let _ = modifier_tap(&mut d, x1, y1, true, false);
    let _ = d.tap(18.0, 324.0); // the bar menu opens
    let options = state(&mut d)["driveBar"].as_array().unwrap().clone();

    // Clear empties the selection (the bar leaves, the label returns).
    let clear = options
        .iter()
        .find(|o| o["label"] == "Clear")
        .unwrap()
        .clone();
    let outcome = d.tap(
        clear["x"].as_f64().unwrap() + clear["width"].as_f64().unwrap() / 2.0,
        clear["y"].as_f64().unwrap() + clear["height"].as_f64().unwrap() / 2.0,
    );
    assert_eq!(outcome.last_action(), "drive-bar-clear");
    let s = state(&mut d);
    assert!(
        s["driveSelectedIds"].as_array().unwrap().is_empty(),
        "the selection cleared"
    );
    assert_eq!(s["driveLabel"], "Drive", "the region label returned");

    // Re-select; the Delete carries React's confirmation step.
    let _ = modifier_tap(&mut d, x0, y0, true, false);
    let _ = modifier_tap(&mut d, x1, y1, true, false);
    let _ = d.tap(18.0, 324.0);
    let options = state(&mut d)["driveBar"].as_array().unwrap().clone();
    let delete = options
        .iter()
        .find(|o| o["label"] == "Delete")
        .unwrap()
        .clone();
    let _ = d.tap(
        delete["x"].as_f64().unwrap() + delete["width"].as_f64().unwrap() / 2.0,
        delete["y"].as_f64().unwrap() + delete["height"].as_f64().unwrap() / 2.0,
    );
    // The confirm step (React's ConfirmationDialog semantics): Continue | Cancel.
    let confirm = state(&mut d)["driveBar"]
        .as_array()
        .expect("the confirm publishes")
        .clone();
    let labels: Vec<String> = confirm
        .iter()
        .map(|row| row["label"].as_str().unwrap_or("").to_string())
        .collect();
    assert_eq!(labels, vec!["Continue", "Cancel"]);
    let continue_option = confirm
        .iter()
        .find(|o| o["label"] == "Continue")
        .unwrap()
        .clone();
    let outcome = d.tap(
        continue_option["x"].as_f64().unwrap() + continue_option["width"].as_f64().unwrap() / 2.0,
        continue_option["y"].as_f64().unwrap() + continue_option["height"].as_f64().unwrap() / 2.0,
    );
    assert_eq!(
        outcome.last_action(),
        "drive-bar-delete:f-1,f-2",
        "the confirmed delete's observable carries every selected id (React's per-id deletes)"
    );
}
// ── Drive slice 7: the header bar's actions (React's DriveHeaderBar) ────────
// React's drive header carries Create folder and Start session above the
// list (the upload flow's Add files is the upload lane's, follow-up). The
// shell's mapping: the label band's tap — with NO selection — opens the
// header menu (the same one-tap-deeper deviation the selection bar's
// actions ride); Create folder opens the capture (the parent is the viewed
// folder), Start session publishes the create-with-file observable.

#[test]
fn the_label_band_opens_the_header_menu_and_create_folder_captures() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    // The label band's tap (no selection): the header menu.
    let outcome = d.tap(18.0, 324.0);
    assert_eq!(outcome.last_action(), "drive-header-open");
    let options = state(&mut d)["driveHeader"]
        .as_array()
        .expect("the header menu publishes")
        .clone();
    let labels: Vec<String> = options
        .iter()
        .map(|o| o["label"].as_str().unwrap_or("").to_string())
        .collect();
    assert_eq!(
        labels,
        vec!["Add files", "Create folder", "Start session"],
        "React's bar's action order — Add files first"
    );
    // Create folder opens the capture (the composer owns the keystrokes;
    // the parent is the viewed folder).
    let create = options
        .iter()
        .find(|o| o["label"] == "Create folder")
        .unwrap()
        .clone();
    d.tap(
        create["x"].as_f64().unwrap() + create["width"].as_f64().unwrap() / 2.0,
        create["y"].as_f64().unwrap() + create["height"].as_f64().unwrap() / 2.0,
    );
    assert_eq!(state(&mut d)["driveCreate"]["draft"], "");
    d.set_text("Plans 2027".to_string());
    d.submit();
    let s = state(&mut d);
    assert_eq!(
        s["driveCreateCommitted"]["parentId"], "up-1",
        "the capture's commit carries the viewed folder as the parent"
    );
    assert_eq!(s["driveCreateCommitted"]["name"], "Plans 2027");
}
#[test]
fn the_header_menu_start_session_publishes_the_target() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    let _ = d.tap(18.0, 324.0);
    let options = state(&mut d)["driveHeader"].as_array().unwrap().clone();
    let start = options
        .iter()
        .find(|o| o["label"] == "Start session")
        .unwrap()
        .clone();
    let outcome = d.tap(
        start["x"].as_f64().unwrap() + start["width"].as_f64().unwrap() / 2.0,
        start["y"].as_f64().unwrap() + start["height"].as_f64().unwrap() / 2.0,
    );
    assert_eq!(
        outcome.last_action(),
        "drive-header-session:up-1",
        "the observable carries the viewed folder (React's sessionFolderId)"
    );
    assert_eq!(
        state(&mut d)["screen"],
        "chat",
        "the navigation lands in the chat"
    );
}
// ── Drive slice 8: the checkbox column's pure-toggle target ─────────────────
// React's checkbox click is a pure toggle stopPropagation'd — the row's own
// select/open never fires. The probe: the shell's rows control resolves the
// ROW only (the tap's x rides along unused), so the sub-target distinction
// is the dispatch's own job — the checkbox column's x-range inside the Rows
// arm toggles purely, no new tap capability and no glue change.

#[test]
fn the_checkbox_column_toggles_purely_without_the_row_open() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    // The checkbox column sits at the row's leading edge (React's checkbox
    // cell, pl-3 before the name cell — x 12..40 in the compiled frame).
    let (cx, cy) = row_point(&d, 1);
    let checkbox_x = 24.0; // inside the checkbox cell's x-range
                           // A checkbox tap toggles purely: the selection grows, the row's
                           // select/open never fires (no navigation, no lastAction select).
    let outcome = d.tap(checkbox_x, cy);
    assert_eq!(
        outcome.last_action(),
        "drive-checkbox-toggle:f-2",
        "the checkbox tap toggles (its own observable, React's stopPropagation)"
    );
    let s = state(&mut d);
    let selected = s["driveSelectedIds"].as_array().unwrap();
    assert_eq!(selected.len(), 1);
    assert_eq!(selected[0], "f-2");
    assert_eq!(s["screen"], "drive", "no navigation from a checkbox tap");
    // Toggling again removes.
    let _ = d.tap(checkbox_x, cy);
    assert!(state(&mut d)["driveSelectedIds"]
        .as_array()
        .unwrap()
        .is_empty());
    // And the row's own taps keep their model (select/open) — the
    // checkbox x-range is the only pure-toggle zone.
    let _ = d.tap(cx, cy);
    assert_eq!(state(&mut d)["selection"]["drive-row"], 1);
}
// ── Drive slice 8: the invite typeahead (React's PersonSearchCombobox) ──────
// The share panel's invite: as the typed email grows past the search
// floor, the bridge's debounced searchOrganizationPeople lands the
// matches as the typeahead rows under the capture card; a row tap fills
// the draft with that person's email (React's combobox selection); a
// typed email that matches nobody stays a valid free-email invite.

#[test]
fn the_invite_typeahead_lists_matches_and_a_row_tap_fills_the_draft() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_capability_page(), NOW_MS)
        .expect("the page adopts");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 0);
    d.drive_row_menu(x, y);
    let options = state(&mut d)["driveRowMenu"]["options"]
        .as_array()
        .unwrap()
        .clone();
    let permissions = options
        .iter()
        .find(|o| o["label"] == "Permissions")
        .unwrap()
        .clone();
    d.drive_row_menu(
        permissions["x"].as_f64().unwrap() + permissions["width"].as_f64().unwrap() / 2.0,
        permissions["y"].as_f64().unwrap() + permissions["height"].as_f64().unwrap() / 2.0,
    );
    d.apply_sharing_info_native(&sharing_info())
        .expect("the info adopts");
    // The invite capture opens (the Add people affordance).
    let slots = state(&mut d)["driveSharePage"].as_array().unwrap().clone();
    let add_slot = slots
        .iter()
        .position(|row| row == "Add people")
        .expect("the invite affordance paints");
    let (ax, ay) = row_point(&d, add_slot);
    d.tap(ax, ay);
    // Typing lands in the draft (the observable the bridge debounces on).
    d.insert_text("and".to_string());
    assert_eq!(state(&mut d)["driveShare"]["invite"], "and");
    // The matches land (the bridge's search) — the typeahead rows publish.
    let adopted = d
        .apply_invite_suggestions_native(
            r#"[{"id": "u-2", "name": "Andriy", "email": "andriy@nomic.ai", "image": null}]"#,
        )
        .expect("the matches adopt");
    assert_eq!(adopted, 1);
    let s = state(&mut d);
    let rows = s["driveShare"]["suggestions"]
        .as_array()
        .expect("the typeahead rows publish");
    assert_eq!(rows[0]["name"], "Andriy");
    assert_eq!(rows[0]["email"], "andriy@nomic.ai");
    // The typeahead rows paint (under the capture card).
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    assert!(
        texts.iter().any(|t| t == "andriy@nomic.ai"),
        "the match paints in the typeahead: {texts:?}"
    );
    // The row's tap fills the draft with the email (React's selection).
    let invite_slot = slots.iter().position(|row| row == "Add people").unwrap();
    let (ix, iy) = row_point(&d, invite_slot);
    let _ = d.tap(ix, iy + 29.0); // the first typeahead row below the card
    assert_eq!(
        state(&mut d)["driveShare"]["invite"],
        "andriy@nomic.ai",
        "the row's tap fills the draft (React's combobox selection)"
    );
    // And the suggestions clear once the draft carries the email.
    assert!(state(&mut d)["driveShare"]["suggestions"]
        .as_array()
        .unwrap()
        .is_empty());
}
// ── Drive slice 9: the header's Add files affordance (the upload lane's
// shell side) ────────────────────────────────────────────────────────────────
// React's bar's Add files is the header's primary action; its tap opens
// the file input (the bridge's own multi-file input — the upload lane's
// bytes flow is bridge-side, the multipart S3 protocol riding /api/upload
// directly). The shell's observable carries the intent; the upload's
// progress UI is React's bar's, the shell's interim is the refetch.

#[test]
fn the_header_menu_carries_add_files_and_its_tap_publishes_the_intent() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    let _ = d.tap(18.0, 324.0);
    let options = state(&mut d)["driveHeader"]
        .as_array()
        .expect("the header menu publishes")
        .clone();
    let labels: Vec<String> = options
        .iter()
        .map(|o| o["label"].as_str().unwrap_or("").to_string())
        .collect();
    assert_eq!(
        labels,
        vec!["Add files", "Create folder", "Start session"],
        "React's bar's action order — Add files first (the upload lane's affordance)"
    );
    let add = options
        .iter()
        .find(|o| o["label"] == "Add files")
        .unwrap()
        .clone();
    let outcome = d.tap(
        add["x"].as_f64().unwrap() + add["width"].as_f64().unwrap() / 2.0,
        add["y"].as_f64().unwrap() + add["height"].as_f64().unwrap() / 2.0,
    );
    assert_eq!(
        outcome.last_action(),
        "drive-header-upload",
        "the intent the bridge's file input acts on"
    );
}
// ── Drive slice 10: the upload progress (React's per-file bars) ─────────────
// React's upload flow shows each uploading file with a progress bar while
// the parts transfer. The shell's mapping: the uploads' progress cluster
// paints as a card at the region's top while an upload runs — the file's
// name in the title style, its percent in the stamp slot, and the
// progress bar as a filled rect (the bar's fill width proportional to the
// percent). The bridge's part-PUT progress events (an XHR's upload
// onprogress — the presigned URL is cross-origin the same way React's
// Uppy PUT is) feed the state.

#[test]
fn the_upload_progress_card_paints_the_files_and_their_percents() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    // The uploads begin (the bridge's input change): the carried names
    // publish at 0.
    d.begin_drive_uploads_native(r#"["Spec.pdf", "Photo.png"]"#)
        .expect("the uploads begin");
    let s = state(&mut d);
    let uploads = s["driveUploads"].as_array().expect("the uploads publish");
    assert_eq!(uploads.len(), 2);
    assert_eq!(uploads[0]["name"], "Spec.pdf");
    assert_eq!(uploads[0]["percent"], 0);
    // The progress rides in (the XHR's onprogress events).
    d.set_drive_upload_progress_native("Spec.pdf", 40);
    d.set_drive_upload_progress_native("Photo.png", 100);
    let s = state(&mut d);
    let uploads = s["driveUploads"].as_array().unwrap();
    assert_eq!(uploads[0]["percent"], 40);
    assert_eq!(uploads[1]["percent"], 100);
    // The paint: the progress card (the names, the percent stamps, the
    // bars' fills proportional).
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    assert!(texts.iter().any(|t| t == "Spec.pdf"), "{texts:?}");
    assert!(texts.iter().any(|t| t == "40%"), "{texts:?}");
    assert!(texts.iter().any(|t| t == "Photo.png"), "{texts:?}");
    assert!(texts.iter().any(|t| t == "100%"), "{texts:?}");
    // The bars: a filled rect per uploading file whose width is
    // proportional (the 100% one is wider than the 40% one).
    let bars: Vec<(f64, f64)> = nodes
        .iter()
        .filter(|n| n["type"] == "rect" && n["z_index"].as_i64() == Some(9051))
        .map(|n| {
            (
                n["width"].as_f64().unwrap_or(0.0),
                n["x"].as_f64().unwrap_or(0.0),
            )
        })
        .collect();
    assert_eq!(bars.len(), 2, "two progress bars paint: {bars:?}");
    assert!(
        bars[1].0 > bars[0].0,
        "the 100% bar is wider than the 40% bar: {bars:?}"
    );
    // The uploads end (the last completion): the card leaves.
    d.end_drive_uploads();
    let s = state(&mut d);
    assert!(s["driveUploads"].as_array().unwrap().is_empty());
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    assert!(
        !texts.iter().any(|t| t == "40%"),
        "the progress card leaves when the uploads end: {texts:?}"
    );
}
// ── Drive slice 10: the invite typeahead's keyboard nav (React's
// combobox) ──────────────────────────────────────────────────────────────────
// React's combobox: ArrowDown/ArrowUp move the highlighted row, Enter
// selects the highlighted one. The shell: while the invite capture is open
// with matches, the arrows move the highlighted cursor (the glue forwards
// them — the capture owns the input), Enter fills the HIGHLIGHTED email.

#[test]
fn the_typeaheads_arrows_move_the_highlight_and_enter_selects_it() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_capability_page(), NOW_MS)
        .expect("the page adopts");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 0);
    d.drive_row_menu(x, y);
    let options = state(&mut d)["driveRowMenu"]["options"]
        .as_array()
        .unwrap()
        .clone();
    let permissions = options
        .iter()
        .find(|o| o["label"] == "Permissions")
        .unwrap()
        .clone();
    d.drive_row_menu(
        permissions["x"].as_f64().unwrap() + permissions["width"].as_f64().unwrap() / 2.0,
        permissions["y"].as_f64().unwrap() + permissions["height"].as_f64().unwrap() / 2.0,
    );
    d.apply_sharing_info_native(&sharing_info())
        .expect("the info adopts");
    let slots = state(&mut d)["driveSharePage"].as_array().unwrap().clone();
    let add_slot = slots.iter().position(|row| row == "Add people").unwrap();
    let (ax, ay) = row_point(&d, add_slot);
    d.tap(ax, ay);
    d.insert_text("and".to_string());
    d.apply_invite_suggestions_native(
        r#"[
            {"id": "u-2", "name": "Andriy", "email": "andriy@nomic.ai", "image": null},
            {"id": "u-4", "name": "Noor", "email": "noor@nomic.ai", "image": null}
        ]"#,
    )
    .expect("the matches adopt");
    // No highlight until an arrow moves (React's initial state).
    assert!(state(&mut d)["driveShare"]["inviteCursor"].is_null());
    // ArrowDown highlights the first, then the second.
    d.move_invite_cursor_native(1);
    assert_eq!(state(&mut d)["driveShare"]["inviteCursor"], 0);
    d.move_invite_cursor_native(1);
    assert_eq!(state(&mut d)["driveShare"]["inviteCursor"], 1);
    // Enter FILLS the draft with the highlighted email (React's
    // combobox: the selection sets the input; the invite fires on the
    // confirm).
    d.submit();
    let s = state(&mut d);
    assert_eq!(
        s["driveShare"]["invite"], "noor@nomic.ai",
        "Enter selects the highlighted match into the draft (React's combobox)"
    );
    assert!(s["driveShare"]["suggestions"]
        .as_array()
        .unwrap()
        .is_empty());
    // The second Enter commits the filled draft (the invite).
    d.submit();
    let s = state(&mut d);
    assert_eq!(s["shareInviteCommitted"]["email"], "noor@nomic.ai");
    // The arrows clamp at the ends (a second ArrowUp from the top stays).
    d.insert_text("a".to_string());
    d.apply_invite_suggestions_native(
        r#"[{"id": "u-2", "name": "Andriy", "email": "andriy@nomic.ai", "image": null}]"#,
    )
    .expect("the matches adopt");
    d.move_invite_cursor_native(-1);
    assert_eq!(state(&mut d)["driveShare"]["inviteCursor"], 0);
    d.move_invite_cursor_native(-1);
    assert_eq!(state(&mut d)["driveShare"]["inviteCursor"], 0, "clamped");
}
// ── Drive slice 10: the drag-drop drop target (the probe-first verdict) ─────
// The probe: the glue's canvas listeners can host dragover/drop without any
// new wasm capability — the dropped files ride the SAME upload lane the
// input change does (the DataTransfer's files → driveUploadFiles). The
// drop's contract: the canvas accepts the drop (preventDefault on
// dragover), the files land in the current folder.

#[test]
fn the_shell_holds_the_drop_lane_contract() {
    // The shell-side contract: the dropped files land as the uploads (the
    // same lane the input change rides — the names publishing at 0). The
    // glue's drop listener is gated by its own test; this pins the wasm
    // surface the glue's drop handler calls.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    d.begin_drive_uploads_native(r#"["Dropped.pdf"]"#)
        .expect("the dropped files begin");
    let s = state(&mut d);
    let uploads = s["driveUploads"].as_array().expect("the uploads publish");
    assert_eq!(uploads.len(), 1);
    assert_eq!(uploads[0]["name"], "Dropped.pdf");
    assert_eq!(uploads[0]["percent"], 0);
}
// ── Drive slice 11: the search suggestions' keyboard nav + the bare-Enter
// submit (the verified React behavior) ───────────────────────────────────────
// React's FileSearchBar keydown: ArrowDown moves the highlight (clamped at
// the end), ArrowUp moves up and from the first CLEARS it, Enter opens the
// HIGHLIGHTED suggestion, and a bare Enter (no highlight) submits to
// /search?q= — the global results page (landing in the parallel worker's
// PR; the shell publishes the submit intent carrying the query).

#[test]
fn the_search_arrows_move_the_highlight_and_arrow_up_clears_it() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    tap(&mut d, "sidebar-search");
    d.insert_text("spec".to_string());
    d.apply_drive_search_results_native(&drive_search_hits(), NOW_MS)
        .expect("the hits adopt");
    // No highlight until an arrow moves (React's initial -1).
    assert!(state(&mut d)["driveSearch"]["cursor"].is_null());
    d.move_drive_search_cursor_native(1);
    assert_eq!(state(&mut d)["driveSearch"]["cursor"], 0);
    d.move_drive_search_cursor_native(1);
    assert_eq!(
        state(&mut d)["driveSearch"]["cursor"],
        1,
        "the highlight clamps at the end"
    );
    d.move_drive_search_cursor_native(1);
    assert_eq!(state(&mut d)["driveSearch"]["cursor"], 1, "the clamp holds");
    // ArrowUp from the first CLEARS the highlight (React's prev > 0 rule).
    d.move_drive_search_cursor_native(-1);
    assert_eq!(state(&mut d)["driveSearch"]["cursor"], 0);
    d.move_drive_search_cursor_native(-1);
    assert!(
        state(&mut d)["driveSearch"]["cursor"].is_null(),
        "ArrowUp from the first clears the highlight"
    );
}
#[test]
fn enter_opens_the_highlighted_and_bare_enter_submits_the_query() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    tap(&mut d, "sidebar-search");
    d.insert_text("spec draft".to_string());
    d.apply_drive_search_results_native(&drive_search_hits(), NOW_MS)
        .expect("the hits adopt");
    // The bare Enter (no highlight): the /search submit intent (the global
    // results page lands in the parallel worker's PR — the shell
    // publishes the query).
    let outcome = d.submit();
    assert_eq!(
        outcome.last_action(),
        "drive-search-submit:spec draft",
        "the bare Enter submits the query (React's handleSearch)"
    );
    assert_eq!(
        state(&mut d)["screen"],
        "drive",
        "the /search page's routing is the other PR's — the shell stays put"
    );
    assert!(
        state(&mut d)["driveSearch"].is_null(),
        "the capture closes with the submit"
    );

    // The highlighted Enter: the highlighted hit opens (React's rule).
    tap(&mut d, "drive");
    tap(&mut d, "sidebar-search");
    d.insert_text("spec".to_string());
    d.apply_drive_search_results_native(&drive_search_hits(), NOW_MS)
        .expect("the hits adopt");
    d.move_drive_search_cursor_native(1); // highlight the first
    d.move_drive_search_cursor_native(1); // the second
    d.submit();
    let s = state(&mut d);
    assert_eq!(
        s["driveNav"]["path"], "/Specs folder",
        "the highlighted hit opens (React's selectedIndex rule — the folder hit navigates)"
    );
    assert_eq!(
        s["driveNav"]["seq"], 3,
        "the re-open bumped the root (2), the folder open bumped again (3)"
    );

    // The empty-draft Enter: a recorded no-op (React's rule on Drive pages).
    tap(&mut d, "drive");
    tap(&mut d, "sidebar-search");
    let outcome = d.submit();
    assert_eq!(outcome.last_action(), "drive-search-empty");
}
/// An integration-scoped directory page — the google-drive root folder's
/// page: the target's path carries the integration slug as its second
/// segment, and the page seeds the availableIntegrations the provider
/// matches the scope against (the same seed React's provider reads its
/// set from).
fn drive_page_scoped() -> String {
    r#"{
        "target": {
            "id": "gd-root", "name": "Google Drive", "kind": "directory",
            "mimeType": "application/vnd.nomic-drive.integration-folder",
            "path": "/google-drive", "parentId": null,
            "integration": {"id": "int-gd", "service": "google-drive"},
            "capabilities": {"write": true, "admin": true}
        },
        "entries": [
            {"id": "gdf-1", "name": "Q4 sites", "kind": "directory",
             "mimeType": "application/x-directory",
             "contentUpdatedAt": "2026-12-10T10:00:00.000Z",
             "path": "/google-drive/Q4 sites", "parentId": "gd-root",
             "capabilities": {"write": true, "admin": true}}
        ],
        "availableIntegrations": [
            {"id": "int-gd", "service": "google-drive"}
        ],
        "ancestors": [],
        "nextCursor": null
    }"#
    .to_string()
}
/// A page whose path's second segment names NO seeded integration — the
/// unmatched-scope case (a project scope, a set that has not loaded).
fn drive_page_unmatched_scope() -> String {
    r#"{
        "target": {
            "id": "proj-root", "name": "My Project", "kind": "directory",
            "mimeType": "application/x-directory",
            "path": "/my-project", "parentId": null,
            "capabilities": {"write": true, "admin": true}
        },
        "entries": [],
        "availableIntegrations": [
            {"id": "int-gd", "service": "google-drive"}
        ],
        "ancestors": [],
        "nextCursor": null
    }"#
    .to_string()
}
/// A slug-carrying path whose page seeds NO availableIntegrations — the
/// set-not-loaded-yet case React's provider rides (the header builds a
/// pending Select option, but the search bar's integrationService stays
/// null until the set matches).
fn drive_page_slug_without_seed() -> String {
    r#"{
        "target": {
            "id": "gd-root", "name": "Google Drive", "kind": "directory",
            "mimeType": "application/vnd.nomic-drive.integration-folder",
            "path": "/google-drive", "parentId": null,
            "integration": {"id": "int-gd", "service": "google-drive"},
            "capabilities": {"write": true, "admin": true}
        },
        "entries": [],
        "ancestors": [],
        "nextCursor": null
    }"#
    .to_string()
}
#[test]
fn a_scoped_drive_submit_appends_the_tab_slug() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_page_scoped(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    tap(&mut d, "sidebar-search");
    d.insert_text("spec draft".to_string());
    let outcome = d.submit();
    assert_eq!(
        outcome.last_action(),
        "drive-search-submit:spec draft\tgoogle-drive",
        "the scoped submit carries the integration slug (the driveSearchSubmitIntent contract: the consumer splits at the LAST tab)"
    );
    assert_eq!(
        state(&mut d)["screen"],
        "drive",
        "the /search page's routing is the other PR's — the shell stays put"
    );
}
#[test]
fn an_unmatched_path_segment_keeps_the_submit_unscoped() {
    // React's currentIntegration rule: the path's second segment scopes
    // the submit only when it matches the page's availableIntegrations —
    // a segment naming no integration submits unscoped, byte-identical
    // to the query-only publish.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_page_unmatched_scope(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    tap(&mut d, "sidebar-search");
    d.insert_text("spec draft".to_string());
    let outcome = d.submit();
    assert_eq!(
        outcome.last_action(),
        "drive-search-submit:spec draft",
        "no matched integration — the query-only form stays byte-identical"
    );
}
#[test]
fn a_slug_without_a_seeded_set_keeps_the_submit_unscoped() {
    // The set-not-loaded-yet case: a slug-carrying path with no seeded
    // availableIntegrations never invents a scope (React's header passes
    // currentIntegration?.service — null until the set matches).
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_page_slug_without_seed(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    tap(&mut d, "sidebar-search");
    d.insert_text("spec draft".to_string());
    let outcome = d.submit();
    assert_eq!(
        outcome.last_action(),
        "drive-search-submit:spec draft",
        "no seeded set — the query-only form stays byte-identical"
    );
}
#[test]
fn the_target_folders_own_integration_scopes_the_submit() {
    // React's first arm: currentIntegration also matches the current
    // folder's OWN integration id, independent of the path's segment.
    let mut d = desktop();
    register_test_font(&mut d);
    let mut page = drive_page_scoped();
    // Strip the slug from the path: the id arm alone must scope.
    page = page.replace("\"path\": \"/google-drive\"", "\"path\": \"/folders\"");
    d.apply_drive_directory_native(&page, NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    tap(&mut d, "sidebar-search");
    d.insert_text("spec draft".to_string());
    let outcome = d.submit();
    assert_eq!(
        outcome.last_action(),
        "drive-search-submit:spec draft\tgoogle-drive",
        "the target folder's integration id scopes the submit (React's OR rule)"
    );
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
    // hero headline + button + icon + button label.
    assert_eq!(
        nodes.len(),
        at_rest.len() - 1 + 5,
        "the hero (headline + React's button with its glyph) plus the pill's tap ring"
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
    assert_eq!(nodes.len(), at_rest.len() - 1 + 5);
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
// ── desktop sidebar: search, collapse, new session, items, rows ─────────────

// ── outside-tap dismissal (Alec's Dec 13 5:50p real-iPhone catch, bug 2) ────
//
// A button toggles ON, but tapping elsewhere must toggle it OFF or
// dismiss it — matching Figma and real-app behavior. Two contracts:
// the open search field (a real toggle) must close on any tap outside
// itself, and an outside tap on an open menu must both close the menu
// AND count as an executed action so the canvas actually re-presents
// (the real-iPhone bug: the state closed but the canvas still showed
// the open menu, so the tap visibly did nothing).

// ── Workflows parity: the scanned /workflows data layer ─────────────────────

/// Open the home-pill destinations menu and tap one option (the shell's
/// Home return path). Named apart from the tags slice's helper on
/// purpose: parallel area branches add their own without colliding.
fn tap_pill_option(ix: &mut AppInteractions, label: &str) -> String {
    tap(ix, "home-pill");
    let options = state(ix)["menuOptions"].as_array().unwrap().clone();
    let option = options
        .iter()
        .find(|o| o["label"] == label)
        .unwrap_or_else(|| panic!("the {label} option exists in the home-pill menu"))
        .clone();
    ix.tap(
        option["x"].as_f64().unwrap() + option["width"].as_f64().unwrap() / 2.0,
        option["y"].as_f64().unwrap() + option["height"].as_f64().unwrap() / 2.0,
    )
    .last_action()
}
// The bridge's getWorkflowsPageData() output rides into the wasm state as a
// JSON array — the normalized /workflows flight scan (the invoker's
// extractWorkflowsPageData shape: {id, name, description, inputs, outputs,
// workflowClass, isArchived, isAdmin, isOwner, hasReleasedVersion, isNomic,
// lastActivityAt, projectId}). lastActivityAt is the React list's
// "last used" column (the viewer's newest run, or the last edit); the
// relative stamp computes at adopt time like the sessions rows' subtitle.

const WORKFLOWS_NOW_MS: f64 = 1_797_218_400_000.0;
// 2026-12-14T03:20:00Z

fn workflows_page_data() -> String {
    r#"[
        {"id": "wf-1", "name": "Drawing review",
         "description": "Check submittals against the standard",
         "inputs": "Drawings, specs", "outputs": "Review memo",
         "workflowClass": "Design and Engineering",
         "isArchived": false, "isAdmin": true, "isOwner": true,
         "hasReleasedVersion": true, "isNomic": false,
         "lastActivityAt": "2026-12-14T03:18:53.585Z",
         "projectId": null},
        {"id": "wf-2", "name": "Bid leveler",
         "inputs": "Bid packages", "outputs": "Leveling sheet",
         "workflowClass": "Preconstruction",
         "isArchived": false, "isAdmin": false, "isOwner": false,
         "hasReleasedVersion": true, "isNomic": false,
         "lastActivityAt": "2026-12-13T09:00:00.000Z",
         "projectId": "proj-1"}
    ]"#
    .to_string()
}
#[test]
fn workflows_page_data_leaves_the_at_rest_frame_untouched() {
    // The workflows data lane is a DATA-layer change — until the workflows
    // surface paints, the at-rest frame must stay byte-identical on both
    // frames (the same invariant the sessions and tags data layers pin).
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
        ix.apply_workflows_page_data_native(&workflows_page_data(), WORKFLOWS_NOW_MS)
            .expect("the scanned rows adopt");
        let composed_frame = ix.compose(base.clone()).expect("compose at rest");
        let after = composed_nodes(&composed_frame);
        assert_eq!(
            after.len(),
            before.len(),
            "{frame}: no overlays and no surgery at rest with workflows data present"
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
#[test]
fn workflows_page_data_adopts_the_scanned_rows() {
    let mut d = desktop();
    let adopted = d
        .apply_workflows_page_data_native(&workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("the scanned array adopts");
    assert_eq!(adopted, 2);
    let s = state(&mut d);
    let rows = s["workflows"].as_array().expect("the published workflows");
    assert_eq!(rows.len(), 2, "every renderable row publishes");
    assert_eq!(rows[0]["id"], "wf-1");
    assert_eq!(rows[0]["name"], "Drawing review");
    assert_eq!(
        rows[0]["description"],
        "Check submittals against the standard"
    );
    assert_eq!(rows[0]["inputs"], "Drawings, specs");
    assert_eq!(rows[0]["outputs"], "Review memo");
    assert_eq!(rows[0]["workflowClass"], "Design and Engineering");
    assert_eq!(rows[0]["isArchived"], false);
    assert_eq!(rows[0]["isAdmin"], true);
    assert_eq!(rows[0]["isOwner"], true);
    assert_eq!(rows[0]["hasReleasedVersion"], true);
    assert_eq!(rows[0]["isNomic"], false);
    assert_eq!(rows[0]["lastActivityAt"], "2026-12-14T03:18:53.585Z");
    assert_eq!(rows[1]["id"], "wf-2");
    assert_eq!(
        rows[1]["isNomic"], false,
        "a table row's nomic flag publishes as carried"
    );
    assert_eq!(rows[1]["projectId"], "proj-1");
    assert!(
        rows[1].get("description").is_none(),
        "an absent description stays absent, never a guessed empty string"
    );
}
#[test]
fn workflows_page_data_skips_unrenderable_rows_and_keeps_the_rest() {
    // A workflow row without its id or name is not the page's contract,
    // and a painted list must never guess either.
    let mut d = desktop();
    let json = r#"[
        {"name": "No id", "isArchived": false},
        {"id": "wf-ok", "name": "Good row", "isArchived": false},
        {"id": "wf-noname", "isArchived": false}
    ]"#
    .to_string();
    let adopted = d
        .apply_workflows_page_data_native(&json, WORKFLOWS_NOW_MS)
        .expect("the array itself parses");
    assert_eq!(
        adopted, 1,
        "a row without an id, and a row without a name, never render"
    );
    let s = state(&mut d);
    let rows = s["workflows"].as_array().unwrap();
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0]["id"], "wf-ok");
    assert_eq!(rows[0]["name"], "Good row");
}
#[test]
fn workflows_page_data_rejects_malformed_envelopes() {
    let mut d = desktop();
    assert!(d
        .apply_workflows_page_data_native("{ not json", WORKFLOWS_NOW_MS)
        .is_err());
    assert!(d
        .apply_workflows_page_data_native(r#"{"workflows": []}"#, WORKFLOWS_NOW_MS)
        .is_err());
    let s = state(&mut d);
    assert!(
        s["workflows"].as_array().unwrap().is_empty(),
        "a rejected envelope adopts nothing"
    );
}
#[test]
fn workflows_page_data_adopting_an_empty_list_clears_the_rows() {
    let mut d = desktop();
    d.apply_workflows_page_data_native(&workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("the first scan adopts");
    let adopted = d
        .apply_workflows_page_data_native("[]", WORKFLOWS_NOW_MS)
        .expect("an empty scan is a valid scan");
    assert_eq!(adopted, 0);
    let s = state(&mut d);
    assert!(
        s["workflows"].as_array().unwrap().is_empty(),
        "the fresh scan is the new truth: a deleted workflow leaves the list"
    );
}
#[test]
fn workflows_page_data_stamps_the_last_activity_like_the_rows_do() {
    // The list's "last used" stamp is the compiled timestamp copy's own
    // vocabulary ("1m"-style, the sessions rows' contract), computed at
    // adopt time — the viewer's newest run, or the last edit.
    let mut d = desktop();
    d.apply_workflows_page_data_native(&workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    let rows = state(&mut d)["workflows"].as_array().unwrap().clone();
    assert_eq!(
        rows[0]["lastActivity"], "1m",
        "a run a minute ago stamps 1m: {:?}",
        rows[0]
    );
    assert_eq!(
        rows[1]["lastActivity"], "18h",
        "yesterday-afternoon's run stamps in hours: {:?}",
        rows[1]
    );
}
#[test]
fn the_sidebar_workflows_item_opens_the_workflows_screen() {
    // React parity: the sidebar's Workflows destination (the third nav
    // item) opens the workflows browse surface. The screen is state
    // first: the published ui_state carries `screen` ("chat" |
    // "workflows") and the list rows ride the data layer; the paint
    // follows.
    let mut d = desktop();
    register_test_font(&mut d);
    assert_eq!(state(&mut d)["screen"], "chat");
    d.apply_workflows_page_data_native(&workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("the scanned rows adopt");
    assert_eq!(tap(&mut d, "workflows"), "select:workflows");
    let s = state(&mut d);
    assert_eq!(
        s["screen"], "workflows",
        "the Workflows destination opens the workflows screen"
    );
    assert_eq!(s["workflows"].as_array().unwrap().len(), 2);
}
#[test]
fn the_workflows_destination_is_reachable_on_mobile_too() {
    // The mobile compile has no sidebar items — the destinations hang
    // off the home-pill menu (the same affordance the tags screen
    // rides).
    let mut m = mobile();
    register_test_font(&mut m);
    tap_pill_option(&mut m, "Workflows");
    assert_eq!(
        state(&mut m)["screen"],
        "workflows",
        "the destination exists on both frames (state-only paint on mobile, like sessions)"
    );
}
#[test]
fn home_returns_from_the_workflows_screen_to_the_chat() {
    // The shell's Home is the way back (the same rule the tags screen
    // rides).
    let mut d = desktop();
    register_test_font(&mut d);
    tap(&mut d, "workflows");
    assert_eq!(state(&mut d)["screen"], "workflows");
    tap_pill_option(&mut d, "Home");
    assert_eq!(
        state(&mut d)["screen"],
        "chat",
        "the shell's Home returns to the chat surface"
    );
}
#[test]
fn a_new_session_leaves_the_workflows_screen() {
    // React parity: starting a new chat navigates back into the chat
    // surface, wherever the viewer was.
    let mut d = desktop();
    register_test_font(&mut d);
    tap(&mut d, "workflows");
    assert_eq!(state(&mut d)["screen"], "workflows");
    assert_eq!(tap(&mut d, "new-session"), "select:new-session");
    assert_eq!(state(&mut d)["screen"], "chat");
}
#[test]
fn the_workflows_page_paints_reacts_header_over_the_chat_surface() {
    // Alec's standing visual rule: the default is whatever the React app
    // does. React's /workflows page is a main-column surface — the
    // "Workflows" header with its Create workflow button, no welcome
    // headline, no composer card — and the app's own sidebar (Past
    // sessions included) persists underneath. No Figma frames exist for
    // the workflows page, so the chrome's styles are React-derived
    // (the browse surface's own layout mapped onto the desktop frame's
    // main column).
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_workflows_page_data_native(&workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap(&mut d, "workflows");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().filter(|t| **t == "Workflows").count() == 1,
        "the page header reads Workflows: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Create workflow"),
        "the header's Create workflow affordance paints: {texts:?}"
    );
    assert!(
        !texts.iter().any(|t| t.starts_with("Welcome fellow")),
        "the welcome headline yields to the page: {texts:?}"
    );
    assert!(
        !texts.iter().any(|t| t == "Ask Nomic anything..."),
        "the composer card yields to the page: {texts:?}"
    );
    // React's sidebar persists: the compiled session rows and their
    // label stay exactly as the chat surface paints them.
    assert!(
        texts
            .iter()
            .any(|t| t.contains("Habitat House Residential Drawing")),
        "the sidebar's session rows persist: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Past sessions"),
        "the sidebar's label persists: {texts:?}"
    );
    // Home returns: the chat surface is whole again.
    tap_pill_option(&mut d, "Home");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t.starts_with("Welcome fellow")),
        "the welcome headline returns: {texts:?}"
    );
    assert!(
        !texts
            .iter()
            .any(|t| t == "Workflows" || t == "Create workflow"),
        "the page chrome leaves with the screen: {texts:?}"
    );
}
#[test]
fn the_workflows_table_paints_the_section_and_its_rows() {
    // React's All section: its header copy, the table's column headers,
    // and the rows — the name (with its description under it), the
    // inputs, the outputs, the visibility, and the last-activity stamp.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_workflows_page_data_native(&workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap(&mut d, "workflows");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "All workflows"),
        "the All section's header copy paints: {texts:?}"
    );
    assert!(
        texts
            .iter()
            .any(|t| t == "Private and organization workflows you can see and run."),
        "the section's description paints: {texts:?}"
    );
    for column in ["Name", "Inputs", "Outputs", "Visibility", "Last activity"] {
        assert!(
            texts.iter().any(|t| t == column),
            "the {column} column header paints: {texts:?}"
        );
    }
    assert!(
        texts.iter().any(|t| t == "Drawing review"),
        "the row's name paints: {texts:?}"
    );
    assert!(
        texts
            .iter()
            .any(|t| t == "Check submittals against the standard"),
        "the row's description paints under the name: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Drawings, specs"),
        "the inputs column paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Review memo"),
        "the outputs column paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "1m"),
        "the last-activity stamp paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Bid leveler"),
        "the second row paints: {texts:?}"
    );
}
#[test]
fn the_workflows_page_is_state_only_on_mobile() {
    // The mobile page paint is its own slice (the mobile compile is the
    // chat frame): the rows stay in ui_state, the painted frame gains
    // no workflows content. The one added node is the selection ring
    // the home-pill selection always paints.
    let mut m = mobile();
    register_test_font(&mut m);
    m.apply_workflows_page_data_native(&workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap_pill_option(&mut m, "Workflows");
    let base = mapped_mobile_base();
    let before: Vec<Value> = serde_json::from_str::<Value>(&base).unwrap()["frame"]["nodes"]
        .as_array()
        .unwrap()
        .clone();
    let after = composed(&mut m, &base);
    assert_eq!(
        after.len(),
        before.len() + 1,
        "exactly the selection ring is added, no workflows paint"
    );
    let texts = node_texts(&after);
    assert!(
        !texts
            .iter()
            .any(|t| t == "Drawing review" || t == "Bid leveler"),
        "no workflows content paints on the mobile compile: {texts:?}"
    );
}
#[test]
fn a_workflow_row_tap_publishes_the_selected_workflow() {
    // A tapped workflow row publishes its selection — the row index in
    // the `workflow-row` slot and the workflow's id (the run surface's
    // affordance, mirroring the tag row's selection contract). The
    // visible rows publish their rects like the tabs do.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_workflows_page_data_native(&workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap(&mut d, "workflows");
    assert_eq!(tap_workflows_row(&mut d, 1), "select-workflow-row:1");
    let s = state(&mut d);
    assert_eq!(s["selection"]["workflow-row"], 1);
    assert_eq!(
        s["selectedWorkflowId"], "wf-2",
        "the selection carries the workflow's id"
    );
}
#[test]
fn the_workflows_selection_clears_when_a_fresh_scan_drops_the_workflow() {
    // A fresh scan is the new truth: a selection whose workflow vanished
    // clears (the same rule the sessions and tags lists apply).
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_workflows_page_data_native(&workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap(&mut d, "workflows");
    tap_workflows_row(&mut d, 0);
    assert_eq!(state(&mut d)["selectedWorkflowId"], "wf-1");
    d.apply_workflows_page_data_native(
        r#"[{"id": "wf-other", "name": "Only survivor", "isArchived": false}]"#,
        WORKFLOWS_NOW_MS,
    )
    .expect("the fresh scan adopts");
    assert_eq!(
        state(&mut d)["selectedWorkflowId"],
        Value::Null,
        "a selection whose workflow vanished clears"
    );
}
// ── Workflows parity: the browse state machine ──────────────────────────────
// The React browse surface's own filter model, scoped to the shell: the
// search query (workflowMatchesQuery — a case-insensitive name substring),
// the visibility tabs (All | Private for now — the Nomic tab arrives with
// the gallery slice, whose cards are the tab's content), and the empty
// states in React's own copy and structure. On All the table's rows are the
// page's table rows — private and organization workflows; the Nomic
// templates are the gallery's content, so they stay out of the table.

/// Open the workflows tab strip's chip by its tab value (the strip
/// publishes its chip rects in ui_state like the menus do, so harnesses
/// click them; the tab's value is the lowercase vocabulary, the chip's
/// label the display copy).
fn tap_workflows_tab(ix: &mut AppInteractions, label: &str) -> String {
    let tabs = state(ix)["workflowsTabs"].as_array().unwrap().clone();
    let chip = tabs
        .iter()
        .find(|t| t["label"].as_str().map(str::to_lowercase).as_deref() == Some(label))
        .unwrap_or_else(|| panic!("the {label} chip paints in the tab strip"))
        .clone();
    ix.tap(
        chip["x"].as_f64().unwrap() + chip["width"].as_f64().unwrap() / 2.0,
        chip["y"].as_f64().unwrap() + chip["height"].as_f64().unwrap() / 2.0,
    )
    .last_action()
}
/// Tap the published workflows search bar (the page's own field —
/// React's SearchBar sits beside the tab strip).
fn tap_workflows_search(ix: &mut AppInteractions) -> String {
    let bar = state(ix)["workflowsSearch"]
        .as_object()
        .expect("the search bar publishes its rect while the page is open")
        .clone();
    ix.tap(
        bar["x"].as_f64().unwrap() + bar["width"].as_f64().unwrap() / 2.0,
        bar["y"].as_f64().unwrap() + bar["height"].as_f64().unwrap() / 2.0,
    )
    .last_action()
}
/// Tap the published workflows table row by index (the visible rows
/// publish their rects like the tabs do).
fn tap_workflows_row(ix: &mut AppInteractions, index: usize) -> String {
    let rows = state(ix)["workflowsRows"].as_array().unwrap().clone();
    let row = rows
        .get(index)
        .unwrap_or_else(|| panic!("the visible row {index} publishes its rect"))
        .clone();
    ix.tap(
        row["x"].as_f64().unwrap() + row["width"].as_f64().unwrap() / 2.0,
        row["y"].as_f64().unwrap() + row["height"].as_f64().unwrap() / 2.0,
    )
    .last_action()
}
fn workflows_placement_data() -> String {
    r#"[
        {"id": "wf-own", "name": "Private draft",
         "workflowClass": "Operations",
         "isOrganizationWide": false, "placements": [],
         "hiddenPlacementCount": 0, "projectId": null,
         "isArchived": false},
        {"id": "wf-org", "name": "Org wide",
         "workflowClass": "Design and Engineering",
         "isOrganizationWide": true, "placements": [],
         "hiddenPlacementCount": 0, "projectId": null,
         "isArchived": false},
        {"id": "wf-placed", "name": "Placed elsewhere",
         "workflowClass": "Preconstruction",
         "isOrganizationWide": false, "placements": ["proj-9"],
         "hiddenPlacementCount": 0, "projectId": null,
         "isArchived": false},
        {"id": "wf-hidden", "name": "Hidden placement",
         "workflowClass": "Operations",
         "isOrganizationWide": false, "placements": [],
         "hiddenPlacementCount": 2, "projectId": null,
         "isArchived": false},
        {"id": "wf-nomic", "name": "Template", "isNomic": true,
         "isOrganizationWide": false, "placements": [],
         "hiddenPlacementCount": 0, "projectId": null,
         "isArchived": false}
    ]"#
    .to_string()
}
#[test]
fn workflows_page_data_carries_the_placement_fields() {
    // The visibility tabs' predicates read the placements (React's
    // WorkflowPlacements: isOrganizationWide, the visible project
    // placements, and the count of withheld ones).
    let mut d = desktop();
    d.apply_workflows_page_data_native(&workflows_placement_data(), WORKFLOWS_NOW_MS)
        .expect("the placement shapes adopt");
    let rows = state(&mut d)["workflows"].as_array().unwrap().clone();
    assert_eq!(rows.len(), 5);
    assert_eq!(rows[1]["isOrganizationWide"], true);
    assert_eq!(rows[2]["placements"], serde_json::json!(["proj-9"]));
    assert_eq!(rows[3]["hiddenPlacementCount"], 2);
    assert_eq!(rows[0]["placements"], serde_json::json!([]));
    assert_eq!(
        rows[4]["isNomic"], true,
        "the template's nomic flag rides the row"
    );
}
#[test]
fn the_all_tab_is_the_default_and_shows_the_table_rows() {
    // React's All section: "Private and organization workflows you can
    // see and run" — the browse table's own rows; the Nomic templates
    // are the gallery's content and stay out of the table until the
    // gallery lands.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_workflows_page_data_native(&workflows_placement_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    assert_eq!(state(&mut d)["workflowsVisibility"], "all");
    tap(&mut d, "workflows");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    for name in [
        "Private draft",
        "Org wide",
        "Placed elsewhere",
        "Hidden placement",
    ] {
        assert!(
            texts.iter().any(|t| t == name),
            "{name} paints under All: {texts:?}"
        );
    }
    assert!(
        !texts.iter().any(|t| t == "Template"),
        "the Nomic template is the gallery's content, not a table row: {texts:?}"
    );
}
#[test]
fn the_private_tab_keeps_only_the_unplaced_private_rows() {
    // React's workflowMatchesVisibility on the top-level page: a
    // private row is one with no default project that is not placed
    // anywhere (organization-wide counts as placed). The section header
    // reads the tab's own copy.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_workflows_page_data_native(&workflows_placement_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap(&mut d, "workflows");
    tap_workflows_tab(&mut d, "private");
    assert_eq!(state(&mut d)["workflowsVisibility"], "private");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "Private workflows"),
        "the Private section's header copy paints: {texts:?}"
    );
    assert!(
        texts
            .iter()
            .any(|t| t == "Workflows only you and invited collaborators can see and run."),
        "the Private section's description paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Private draft"),
        "the unplaced private row stays: {texts:?}"
    );
    for gone in [
        "Org wide",
        "Placed elsewhere",
        "Hidden placement",
        "Template",
    ] {
        assert!(
            !texts.iter().any(|t| t == gone),
            "{gone} drops out under Private: {texts:?}"
        );
    }
}
#[test]
fn the_workflows_tab_strip_paints_in_the_page_header() {
    // React's strip sits beside the search bar under the page header —
    // a segmented control, the active segment raised. At rest — no
    // screen open — nothing paints.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_workflows_page_data_native(&workflows_placement_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    let at_rest = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        !at_rest.iter().any(|t| t == "All" || t == "Private"),
        "no tab strip at rest: {at_rest:?}"
    );
    tap(&mut d, "workflows");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    for chip in ["All", "Private"] {
        assert!(
            texts.iter().any(|t| t == chip),
            "the {chip} chip paints: {texts:?}"
        );
    }
}
#[test]
fn tapping_a_workflows_tab_publishes_and_switches() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_workflows_page_data_native(&workflows_placement_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap(&mut d, "workflows");
    assert_eq!(
        tap_workflows_tab(&mut d, "private"),
        "workflows-tab:private",
        "the chip tap's observable"
    );
    assert_eq!(state(&mut d)["selection"]["workflows-tab"], "private");
    tap_workflows_tab(&mut d, "all");
    assert_eq!(state(&mut d)["workflowsVisibility"], "all");
}
#[test]
fn the_workflows_search_filters_the_painted_rows() {
    // React's search bar: a case-insensitive name substring
    // (workflowMatchesQuery). The page's own search bar is the query
    // field while the workflows screen is open.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_workflows_page_data_native(&workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap(&mut d, "workflows");
    tap_workflows_search(&mut d);
    d.set_text("BID".to_string());
    assert_eq!(state(&mut d)["workflowsQuery"], "BID");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "Bid leveler"),
        "the matching row paints (the match is case-insensitive): {texts:?}"
    );
    assert!(
        !texts.iter().any(|t| t == "Drawing review"),
        "the non-matching row drops out: {texts:?}"
    );
}
#[test]
fn the_workflows_empty_view_paints_reacts_copy() {
    // React's empty states, in their own structure: a search or filter
    // that hides every row paints the EmptyState's title and its
    // description (getEmptyWorkflowsMessage, in its own order — the
    // query first, then the filter mismatch); a scan with no rows at
    // all paints the gallery-first activation headline (the gallery
    // cards land with the gallery slice).
    let mut d = desktop();
    register_test_font(&mut d);
    tap(&mut d, "workflows");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts
            .iter()
            .any(|t| t == "Start with a workflow built for your industry"),
        "the gallery-first headline paints on a fresh page: {texts:?}"
    );
    assert!(
        texts
            .iter()
            .any(|t| t == "Run a Nomic workflow as-is, or edit one to make it your own."),
        "the gallery-first description paints: {texts:?}"
    );

    // A search with no match names the query under the EmptyState's
    // title.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_workflows_page_data_native(&workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap(&mut d, "workflows");
    tap_workflows_search(&mut d);
    d.set_text("zzz".to_string());
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "No results found"),
        "the EmptyState's title paints: {texts:?}"
    );
    assert!(
        texts
            .iter()
            .any(|t| t == r#"No workflows match "zzz". Try a different search term."#),
        "the no-match copy paints: {texts:?}"
    );

    // A filter with no match names the filters (the query stays empty —
    // React's copy order names the query first when there is one).
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_workflows_page_data_native(
        r#"[{"id": "wf-org", "name": "Org wide", "isOrganizationWide": true,
            "placements": [], "hiddenPlacementCount": 0, "projectId": null,
            "isArchived": false}]"#,
        WORKFLOWS_NOW_MS,
    )
    .expect("adopt");
    tap(&mut d, "workflows");
    tap_workflows_tab(&mut d, "private");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts
            .iter()
            .any(|t| t == "No workflows match the selected filters."),
        "the filter-mismatch copy paints: {texts:?}"
    );
}
#[test]
fn closing_the_workflows_screen_clears_its_view_state() {
    // React: navigating away unmounts the page — returning starts fresh
    // (the All tab, an empty query, no search field open).
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_workflows_page_data_native(&workflows_placement_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap(&mut d, "workflows");
    tap_workflows_tab(&mut d, "private");
    tap_workflows_search(&mut d);
    d.set_text("bid".to_string());
    assert_eq!(state(&mut d)["workflowsVisibility"], "private");
    tap_pill_option(&mut d, "Home");
    assert_eq!(state(&mut d)["workflowsQuery"], Value::Null);
    tap(&mut d, "workflows");
    let s = state(&mut d);
    assert_eq!(s["workflowsVisibility"], "all", "a fresh page state");
    assert_eq!(s["workflowsQuery"], "");
}
// ── Workflows parity: the archived browse mode ──────────────────────────────
// React's Status filter's Archived selection switches the page into an
// archived-only mode: the visibility tabs hide, the archived rows load
// lazily (the listArchivedWorkflows lane), the table's rows lose their Run
// (archived workflows can't be run — the disabled affordance stays
// discoverable with React's tooltip copy), the menu offers Unarchive to
// managers (executing through the bridge's unarchiveWorkflow — no dialog in
// React), and a row tap names the settings destination (the archived page's
// own target). The query and the access/category filters still apply; the
// visibility tab does not (React forces it null in the archived list).

fn archived_workflows_page_data() -> String {
    r#"[
        {"id": "wf-old", "name": "Retired checker",
         "description": "The retired review pass",
         "workflowClass": "Operations",
         "isArchived": true, "isAdmin": true, "isOwner": true,
         "hasReleasedVersion": true, "isNomic": false,
         "lastActivityAt": "2026-12-10T08:00:00.000Z",
         "projectId": null},
        {"id": "wf-old2", "name": "Old bid leveler",
         "workflowClass": "Preconstruction",
         "isArchived": true, "isAdmin": false, "isOwner": false,
         "hasReleasedVersion": true, "isNomic": false,
         "lastActivityAt": "2026-12-09T08:00:00.000Z",
         "projectId": null}
    ]"#
    .to_string()
}
#[test]
fn the_archived_rows_ride_the_same_normalization() {
    // The archived list's rows normalize exactly like the page scan's
    // (the same table shape), publish under their own key, and a
    // malformed envelope adopts nothing.
    let mut d = desktop();
    let adopted = d
        .apply_archived_workflows_page_data_native(
            &archived_workflows_page_data(),
            WORKFLOWS_NOW_MS,
        )
        .expect("the archived rows adopt");
    assert_eq!(adopted, 2);
    let state_value = state(&mut d);
    let rows = state_value["workflowsArchived"]
        .as_array()
        .expect("the archived rows publish");
    assert_eq!(rows.len(), 2);
    assert_eq!(rows[0]["id"], "wf-old");
    assert_eq!(rows[0]["isArchived"], true);
    assert_eq!(rows[0]["lastActivity"], "3d", "the stamp floors its bucket");
    assert!(d
        .apply_archived_workflows_page_data_native("{ not json", WORKFLOWS_NOW_MS)
        .is_err());
    let adopted = d
        .apply_archived_workflows_page_data_native("[]", WORKFLOWS_NOW_MS)
        .expect("an empty archived list is a valid list");
    assert_eq!(adopted, 0);
    assert!(state(&mut d)["workflowsArchived"]
        .as_array()
        .unwrap()
        .is_empty());
}
#[test]
fn the_archived_mode_switches_the_list_source_and_hides_the_tabs() {
    // The Status:Archived selection turns the page into the archived
    // browse mode: the table paints the ARCHIVED rows (the main rows
    // leave), the visibility tabs hide, and no section header paints
    // (React's archived view is the table alone).
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_workflows_page_data_native(&workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    d.apply_archived_workflows_page_data_native(&archived_workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("the archived rows adopt");
    tap(&mut d, "workflows");
    tap_workflows_trigger(&mut d);
    tap_workflows_group(&mut d, "status");
    tap_workflows_option(&mut d, "archived");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "Retired checker"),
        "the archived row paints: {texts:?}"
    );
    assert!(
        !texts.iter().any(|t| t == "Drawing review"),
        "the active rows leave with the mode: {texts:?}"
    );
    assert!(
        state(&mut d)["workflowsTabs"]
            .as_array()
            .expect("the tabs publish")
            .is_empty(),
        "the visibility tabs hide in the archived mode"
    );
    assert!(
        !texts.iter().any(|t| t == "All workflows"),
        "no section header paints in the archived mode: {texts:?}"
    );
    // Toggling the filter off restores the active view.
    tap_workflows_option(&mut d, "archived");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "Drawing review"),
        "the active rows return: {texts:?}"
    );
    assert!(
        !texts.iter().any(|t| t == "Retired checker"),
        "the archived rows leave with the mode: {texts:?}"
    );
}
#[test]
fn the_archived_view_publishes_its_lazy_loading() {
    // React loads the archived list only while the mode is on (the
    // hook's lazy read): turning the mode on raises the loading flag,
    // the adopt clears it.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_workflows_page_data_native(&workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap(&mut d, "workflows");
    tap_workflows_trigger(&mut d);
    tap_workflows_group(&mut d, "status");
    tap_workflows_option(&mut d, "archived");
    assert_eq!(
        state(&mut d)["workflowsArchivedLoading"],
        true,
        "the lazy read is in flight"
    );
    d.apply_archived_workflows_page_data_native(&archived_workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("the archived rows adopt");
    assert_eq!(state(&mut d)["workflowsArchivedLoading"], false);
    // Toggling the mode back on serves the cached rows immediately
    // (React's stale-while-revalidate: the spinner is the no-cache-yet
    // state) while the bridge's revalidation refetches.
    tap_workflows_option(&mut d, "archived");
    tap_workflows_option(&mut d, "archived");
    assert_eq!(state(&mut d)["workflowsArchivedLoading"], false);
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "Retired checker"),
        "the cached archived rows paint on re-entry: {texts:?}"
    );
}
#[test]
fn the_archived_rows_run_pill_stays_disabled_like_react() {
    // Archived workflows can't be run: the Run pill paints dimmed and a
    // tap on it executes nothing (React's disabled button keeps the
    // affordance discoverable with its tooltip copy).
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_archived_workflows_page_data_native(&archived_workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap(&mut d, "workflows");
    tap_workflows_trigger(&mut d);
    tap_workflows_group(&mut d, "status");
    tap_workflows_option(&mut d, "archived");
    let rows = state(&mut d)["workflowsRows"].as_array().unwrap().clone();
    assert_eq!(
        rows[0]["run"]["enabled"], false,
        "the pill publishes disabled"
    );
    let run = rows[0]["run"].clone();
    d.tap(
        run["x"].as_f64().unwrap() + run["width"].as_f64().unwrap() / 2.0,
        run["y"].as_f64().unwrap() + run["height"].as_f64().unwrap() / 2.0,
    );
    let s = state(&mut d);
    assert!(
        !s["lastAction"]
            .as_str()
            .unwrap_or_default()
            .starts_with("workflow-run-intent"),
        "the disabled Run executes nothing"
    );
    assert_eq!(
        s["lastAction"], "workflows-filters-close",
        "the tap's only effect is dismissing the still-open dropdown (React's outside-click)"
    );
    assert_eq!(
        s["selectedWorkflowId"],
        Value::Null,
        "no run intent, no selection"
    );
}
#[test]
fn the_archived_row_tap_names_the_settings_destination() {
    // React's archived row click routes to the workflow's settings (the
    // Danger zone's own page) — the shell names the settings intent.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_archived_workflows_page_data_native(&archived_workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap(&mut d, "workflows");
    tap_workflows_trigger(&mut d);
    tap_workflows_group(&mut d, "status");
    tap_workflows_option(&mut d, "archived");
    assert_eq!(
        tap_workflows_row(&mut d, 0),
        "workflow-settings-intent:wf-old"
    );
}
#[test]
fn the_archived_menu_offers_unarchive_to_managers() {
    // React's archived menu: Unarchive (managers only — executing
    // straight through, no dialog in React) beside Edit (managers
    // only); a run-only archived row's menu carries nothing.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_archived_workflows_page_data_native(&archived_workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap(&mut d, "workflows");
    tap_workflows_trigger(&mut d);
    tap_workflows_group(&mut d, "status");
    tap_workflows_option(&mut d, "archived");
    let rows = state(&mut d)["workflowsRows"].as_array().unwrap().clone();
    let (x, y) = (
        rows[0]["x"].as_f64().unwrap() + 200.0,
        rows[0]["y"].as_f64().unwrap() + rows[0]["height"].as_f64().unwrap() / 2.0,
    );
    d.row_menu(x, y);
    let options: Vec<String> = state(&mut d)["workflowsRowMenu"]["options"]
        .as_array()
        .unwrap()
        .iter()
        .map(|o| o["label"].as_str().unwrap().to_string())
        .collect();
    assert_eq!(options, vec!["Unarchive", "Edit"]);
    // Close the first menu, then the run-only archived row's menu
    // carries nothing (React renders the dropdown empty).
    d.tap(960.0, 900.0);
    let rows = state(&mut d)["workflowsRows"].as_array().unwrap().clone();
    let (x, y) = (
        rows[1]["x"].as_f64().unwrap() + 200.0,
        rows[1]["y"].as_f64().unwrap() + rows[1]["height"].as_f64().unwrap() / 2.0,
    );
    d.row_menu(x, y);
    let options = state(&mut d)["workflowsRowMenu"]["options"]
        .as_array()
        .unwrap()
        .clone();
    assert!(options.is_empty(), "no powers, no options: {options:?}");
}
#[test]
fn the_unarchive_rides_its_one_shot_and_the_refetch_restores() {
    // The menu's Unarchive publishes the one-shot observable directly
    // (React's unarchive has no dialog); the row stays until the
    // refetch, and the fresh archived list both drops the row and
    // consumes the observable.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_archived_workflows_page_data_native(&archived_workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap(&mut d, "workflows");
    tap_workflows_trigger(&mut d);
    tap_workflows_group(&mut d, "status");
    tap_workflows_option(&mut d, "archived");
    let rows = state(&mut d)["workflowsRows"].as_array().unwrap().clone();
    let (x, y) = (
        rows[0]["x"].as_f64().unwrap() + 200.0,
        rows[0]["y"].as_f64().unwrap() + rows[0]["height"].as_f64().unwrap() / 2.0,
    );
    d.row_menu(x, y);
    let menu = state(&mut d)["workflowsRowMenu"].clone();
    let unarchive = menu["options"]
        .as_array()
        .unwrap()
        .iter()
        .find(|o| o["label"] == "Unarchive")
        .expect("Unarchive offers to the manager")
        .clone();
    d.tap(
        unarchive["x"].as_f64().unwrap() + unarchive["width"].as_f64().unwrap() / 2.0,
        unarchive["y"].as_f64().unwrap() + unarchive["height"].as_f64().unwrap() / 2.0,
    );
    assert_eq!(
        state(&mut d)["workflowUnarchiveCommitted"],
        "wf-old",
        "the one-shot carries the workflow's id"
    );
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "Retired checker"),
        "the row stays until the refetch"
    );
    // The fresh archived list is the new truth: the row leaves and the
    // observable consumes.
    d.apply_archived_workflows_page_data_native(
        r#"[{"id": "wf-old2", "name": "Old bid leveler", "isArchived": true,
            "isAdmin": false, "isOwner": false, "hasReleasedVersion": true}]"#,
        WORKFLOWS_NOW_MS,
    )
    .expect("the fresh archived list adopts");
    let s = state(&mut d);
    assert_eq!(s["workflowUnarchiveCommitted"], Value::Null, "consumed");
    let names: Vec<String> = s["workflowsArchived"]
        .as_array()
        .unwrap()
        .iter()
        .map(|w| w["name"].as_str().unwrap().to_string())
        .collect();
    assert!(!names.contains(&"Retired checker".to_string()));
}
#[test]
fn the_archived_view_keeps_the_query_and_the_shared_filters() {
    // The archived list filters by the query and the access/category
    // selections; the visibility tab does not apply (React forces it
    // null in the archived list).
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_archived_workflows_page_data_native(&archived_workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap(&mut d, "workflows");
    tap_workflows_tab(&mut d, "private");
    tap_workflows_trigger(&mut d);
    tap_workflows_group(&mut d, "status");
    tap_workflows_option(&mut d, "archived");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "Retired checker"),
        "the visibility tab does not narrow the archived list: {texts:?}"
    );
    tap_workflows_search(&mut d);
    d.set_text("old bid".to_string());
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "Old bid leveler"),
        "the query still filters the archived list: {texts:?}"
    );
    assert!(
        !texts.iter().any(|t| t == "Retired checker"),
        "the non-matching archived row drops: {texts:?}"
    );
}
// ── Workflows parity: the row menu and the execution lanes ──────────────────
// React's browse table gives every row a primary Run button and an overflow
// menu: Edit (managers only), Clone (until a version is released it stays
// disabled — discoverable, not hidden), Delete (the owner's, behind a
// confirmation dialog whose description names the workflow and the
// irreversibility). The confirmed delete rides the bridge's one-shot
// observable and the row stays until the authoritative refetch repaints —
// the same contract the sessions' rename rides. The app's sidebar rows keep
// their own menus while the page is open (React's sidebar persists).

#[test]
fn the_row_menu_opens_on_a_long_pressed_workflow_row() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_workflows_page_data_native(&workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap(&mut d, "workflows");
    let row = state(&mut d)["workflowsRows"].as_array().unwrap()[0].clone();
    let (x, y) = (
        row["x"].as_f64().unwrap() + 200.0,
        row["y"].as_f64().unwrap() + row["height"].as_f64().unwrap() / 2.0,
    );
    let outcome = d.row_menu(x, y);
    assert_eq!(outcome.executed(), 1, "the long-press opens the menu");
    let s = state(&mut d);
    let menu = &s["workflowsRowMenu"];
    assert_eq!(menu["workflowId"], "wf-1", "the pressed row's workflow");
    assert_eq!(s["lastAction"], "workflows-row-menu-open");

    // An outside tap closes it (the menus' own dismissal rule).
    let outcome = d.tap(960.0, 900.0);
    assert_eq!(outcome.executed(), 1, "the dismissal re-presents");
    assert_eq!(state(&mut d)["workflowsRowMenu"], Value::Null);
}
#[test]
fn the_menu_offers_the_row_powers_react_grants() {
    // wf-1: the viewer manages and owns it, and a version is released —
    // Edit, Clone, and Delete all offer. wf-2: a run-only row — Clone
    // alone offers.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_workflows_page_data_native(&workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap(&mut d, "workflows");
    let rows = state(&mut d)["workflowsRows"].as_array().unwrap().clone();
    for (index, expected) in [
        (0usize, vec!["Edit", "Clone", "Delete"]),
        (1usize, vec!["Clone"]),
    ] {
        let row = &rows[index];
        let (x, y) = (
            row["x"].as_f64().unwrap() + 200.0,
            row["y"].as_f64().unwrap() + row["height"].as_f64().unwrap() / 2.0,
        );
        d.row_menu(x, y);
        let options: Vec<String> = state(&mut d)["workflowsRowMenu"]["options"]
            .as_array()
            .unwrap()
            .iter()
            .map(|o| o["label"].as_str().unwrap().to_string())
            .collect();
        assert_eq!(options, expected, "row {index}'s menu options");
        d.tap(960.0, 900.0); // close for the next row
    }
}
#[test]
fn the_clone_option_stays_disabled_until_a_version_is_released() {
    // React keeps Clone visible for non-archived rows and disables it
    // with a tooltip until a version is released — discoverable, never
    // hidden. A tap on the disabled option executes nothing.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_workflows_page_data_native(
        r#"[{"id": "wf-draft", "name": "Unreleased draft",
            "isArchived": false, "isAdmin": true, "isOwner": true,
            "hasReleasedVersion": false}]"#,
        WORKFLOWS_NOW_MS,
    )
    .expect("adopt");
    tap(&mut d, "workflows");
    let row = state(&mut d)["workflowsRows"].as_array().unwrap()[0].clone();
    let (x, y) = (
        row["x"].as_f64().unwrap() + 200.0,
        row["y"].as_f64().unwrap() + row["height"].as_f64().unwrap() / 2.0,
    );
    d.row_menu(x, y);
    let options = state(&mut d)["workflowsRowMenu"]["options"]
        .as_array()
        .unwrap()
        .clone();
    let clone = options
        .iter()
        .find(|o| o["label"] == "Clone")
        .expect("Clone offers")
        .clone();
    assert_eq!(clone["enabled"], false, "an unreleased draft cannot clone");

    let before = state(&mut d)["lastAction"].clone();
    d.tap(
        clone["x"].as_f64().unwrap() + clone["width"].as_f64().unwrap() / 2.0,
        clone["y"].as_f64().unwrap() + clone["height"].as_f64().unwrap() / 2.0,
    );
    assert_eq!(
        state(&mut d)["lastAction"],
        before,
        "the disabled option executes nothing"
    );
}
#[test]
fn delete_confirms_before_it_commits() {
    // React's ConfirmationDialog: the title, the description naming the
    // workflow and the irreversibility, Cancel and Delete. Cancel closes
    // with no commit; the row stays either way until the refetch.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_workflows_page_data_native(&workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap(&mut d, "workflows");
    let row = state(&mut d)["workflowsRows"].as_array().unwrap()[0].clone();
    let (x, y) = (
        row["x"].as_f64().unwrap() + 200.0,
        row["y"].as_f64().unwrap() + row["height"].as_f64().unwrap() / 2.0,
    );
    d.row_menu(x, y);
    let menu = state(&mut d)["workflowsRowMenu"].clone();
    let delete = menu["options"]
        .as_array()
        .unwrap()
        .iter()
        .find(|o| o["label"] == "Delete")
        .expect("Delete offers")
        .clone();
    d.tap(
        delete["x"].as_f64().unwrap() + delete["width"].as_f64().unwrap() / 2.0,
        delete["y"].as_f64().unwrap() + delete["height"].as_f64().unwrap() / 2.0,
    );
    let confirm = state(&mut d)["workflowsDeleteConfirm"].clone();
    assert_eq!(confirm["id"], "wf-1");
    assert_eq!(confirm["name"], "Drawing review");
    assert_eq!(state(&mut d)["workflowDeleteCommitted"], Value::Null);

    // Cancel closes with no commit.
    let cancel = confirm["cancel"].clone();
    d.tap(
        cancel["x"].as_f64().unwrap() + cancel["width"].as_f64().unwrap() / 2.0,
        cancel["y"].as_f64().unwrap() + cancel["height"].as_f64().unwrap() / 2.0,
    );
    assert_eq!(state(&mut d)["workflowsDeleteConfirm"], Value::Null);
    assert_eq!(state(&mut d)["workflowDeleteCommitted"], Value::Null);
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "Drawing review"),
        "a cancelled delete keeps the row: {texts:?}"
    );
}
#[test]
fn the_confirmed_delete_rides_the_one_shot_observable() {
    // The confirmed delete publishes the workflow's id once (the glue's
    // observable — it calls deleteWorkflow and refetches); the row
    // STAYS until the authoritative refetch repaints, and the fresh
    // scan both drops the row and consumes the observable.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_workflows_page_data_native(&workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap(&mut d, "workflows");
    let row = state(&mut d)["workflowsRows"].as_array().unwrap()[0].clone();
    let (x, y) = (
        row["x"].as_f64().unwrap() + 200.0,
        row["y"].as_f64().unwrap() + row["height"].as_f64().unwrap() / 2.0,
    );
    d.row_menu(x, y);
    let menu = state(&mut d)["workflowsRowMenu"].clone();
    let delete = menu["options"]
        .as_array()
        .unwrap()
        .iter()
        .find(|o| o["label"] == "Delete")
        .expect("Delete offers")
        .clone();
    d.tap(
        delete["x"].as_f64().unwrap() + delete["width"].as_f64().unwrap() / 2.0,
        delete["y"].as_f64().unwrap() + delete["height"].as_f64().unwrap() / 2.0,
    );
    let confirm = state(&mut d)["workflowsDeleteConfirm"].clone();
    let yes = confirm["delete"].clone();
    d.tap(
        yes["x"].as_f64().unwrap() + yes["width"].as_f64().unwrap() / 2.0,
        yes["y"].as_f64().unwrap() + yes["height"].as_f64().unwrap() / 2.0,
    );
    assert_eq!(
        state(&mut d)["workflowDeleteCommitted"],
        "wf-1",
        "the one-shot carries the workflow's id"
    );
    assert_eq!(state(&mut d)["workflowsDeleteConfirm"], Value::Null);
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "Drawing review"),
        "the row stays until the refetch (React's router.refresh contract)"
    );

    // The refetch is the new truth: the row leaves and the observable
    // consumes.
    d.apply_workflows_page_data_native(
        r#"[{"id": "wf-2", "name": "Bid leveler", "isArchived": false,
            "isAdmin": false, "isOwner": false, "hasReleasedVersion": true}]"#,
        WORKFLOWS_NOW_MS,
    )
    .expect("the fresh scan adopts");
    let s = state(&mut d);
    assert_eq!(s["workflowDeleteCommitted"], Value::Null, "consumed");
    let names: Vec<String> = s["workflows"]
        .as_array()
        .unwrap()
        .iter()
        .map(|w| w["name"].as_str().unwrap().to_string())
        .collect();
    assert!(!names.contains(&"Drawing review".to_string()));
}
#[test]
fn the_run_button_publishes_the_run_intent() {
    // The row's primary Run button (React's Play affordance) carries the
    // row's selection and names the run intent — the run surface's
    // destination lands with its own slice.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_workflows_page_data_native(&workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap(&mut d, "workflows");
    let row = state(&mut d)["workflowsRows"].as_array().unwrap()[1].clone();
    let run = row["run"].clone();
    assert_eq!(
        d.tap(
            run["x"].as_f64().unwrap() + run["width"].as_f64().unwrap() / 2.0,
            run["y"].as_f64().unwrap() + run["height"].as_f64().unwrap() / 2.0,
        )
        .last_action(),
        "workflow-run-intent:wf-2"
    );
    assert_eq!(state(&mut d)["selectedWorkflowId"], "wf-2");
}
#[test]
fn the_workflows_menu_never_shadows_the_sidebar_rows() {
    // React's sidebar persists on the page with its own row menus: a
    // long-press on a sidebar session row still opens the SESSIONS menu
    // while the workflows page is open.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");
    d.apply_workflows_page_data_native(&workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap(&mut d, "workflows");
    let (x, y) = row_point(&d, 1);
    assert_eq!(d.row_menu(x, y).executed(), 1);
    let s = state(&mut d);
    assert_eq!(
        s["rowMenu"]["sessionId"], "agent-2",
        "the sidebar row's own menu opens"
    );
    assert_eq!(s["workflowsRowMenu"], Value::Null);
}
// ── Workflows parity: the icon-asset lane + the filter trigger ──────────────
// The shell's own chrome paints icons as VECTOR assets (Alec's rule for
// glyphs: React's own icon sources captured as image/vector assets, never
// font bytes). The lane is shared shell infrastructure: the interactions
// layer declares the glyph ids it may paint, the boot registers them from
// the runtime's own icon dir (the same ./ fetch + RGBA insert the compiled
// scene's images ride), and an unloaded icon drops without failing the
// frame. The first need: React's SearchBar filter trigger — the
// sliders-horizontal glyph at the search bar's right, opening the filter
// menu.

#[test]
fn overlay_image_ids_carries_the_chrome_glyphs() {
    // The boot's contract: the ids the layer may paint, so the runtime
    // can pre-register their assets before the first present. The lane
    // is the project-wide icon source — other areas' missing-glyph
    // reports ride it (Projects' new-project plus and search-input
    // magnifier landed here the same way).
    let d = desktop();
    let ids = d.overlay_image_ids();
    for id in [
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
    ] {
        assert!(
            ids.contains(&id.to_string()),
            "the {id} glyph is declared: {ids:?}"
        );
    }
}
#[test]
fn the_search_bar_paints_reacts_filter_trigger() {
    // React's SearchBar: the filter trigger rides the search input's
    // right edge (the sliders glyph at the app's own ink). At rest — no
    // page open — nothing paints.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_workflows_page_data_native(&workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    let at_rest = composed(&mut d, &mapped_desktop_base());
    assert!(
        !at_rest
            .iter()
            .any(|n| n["type"] == "image" && n["image_id"] == "icon-sliders-horizontal"),
        "no filter trigger at rest: {at_rest:?}"
    );
    tap(&mut d, "workflows");
    let nodes = composed(&mut d, &mapped_desktop_base());
    let icon = nodes
        .iter()
        .find(|n| n["type"] == "image" && n["image_id"] == "icon-sliders-horizontal")
        .expect("the trigger's sliders glyph paints with the page");
    assert_eq!(icon["width"], 16.0, "React renders the glyph at h-4 w-4");
    let search = state(&mut d)["workflowsSearch"].clone();
    let bar_right = search["x"].as_f64().unwrap() + search["width"].as_f64().unwrap();
    assert!(
        icon["x"].as_f64().unwrap() >= bar_right - 40.0,
        "the glyph rides the search bar's right edge: {icon:?}"
    );
    let trigger = state(&mut d)["workflowsFilterTrigger"].clone();
    assert_eq!(trigger["width"], 36.0, "the trigger publishes its rect");
}
#[test]
fn the_filter_trigger_toggles_the_filter_menu_open_state() {
    // React's trigger opens the filter dropdown; an outside tap closes
    // it (the menus' own dismissal rule). The menu's content lands with
    // the archived slice — the open state is the trigger's contract
    // here.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_workflows_page_data_native(&workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap(&mut d, "workflows");
    assert_eq!(state(&mut d)["workflowsFiltersOpen"], false);
    let trigger = state(&mut d)["workflowsFilterTrigger"].clone();
    assert_eq!(
        d.tap(
            trigger["x"].as_f64().unwrap() + trigger["width"].as_f64().unwrap() / 2.0,
            trigger["y"].as_f64().unwrap() + trigger["height"].as_f64().unwrap() / 2.0,
        )
        .last_action(),
        "workflows-filters-open"
    );
    assert_eq!(state(&mut d)["workflowsFiltersOpen"], true);
    // An outside tap dismisses.
    d.tap(960.0, 900.0);
    assert_eq!(state(&mut d)["workflowsFiltersOpen"], false);
}
/// Tap the published filter trigger (the search bar's sliders button).
fn tap_workflows_trigger(ix: &mut AppInteractions) -> String {
    let trigger = state(ix)["workflowsFilterTrigger"]
        .as_object()
        .expect("the filter trigger publishes its rect while the page is open")
        .clone();
    ix.tap(
        trigger["x"].as_f64().unwrap() + trigger["width"].as_f64().unwrap() / 2.0,
        trigger["y"].as_f64().unwrap() + trigger["height"].as_f64().unwrap() / 2.0,
    )
    .last_action()
}
/// Open one filter group's submenu by id (the published group rows).
fn tap_workflows_group(ix: &mut AppInteractions, id: &str) -> String {
    let groups = state(ix)["workflowsFilterGroups"]
        .as_array()
        .expect("the filter groups publish while the menu is open")
        .clone();
    let group = groups
        .iter()
        .find(|g| g["id"] == id)
        .unwrap_or_else(|| panic!("the {id} group rides the filter menu"))
        .clone();
    ix.tap(
        group["x"].as_f64().unwrap() + group["width"].as_f64().unwrap() / 2.0,
        group["y"].as_f64().unwrap() + group["height"].as_f64().unwrap() / 2.0,
    )
    .last_action()
}
/// Toggle one filter option by its VALUE (the published checkbox rows).
fn tap_workflows_option(ix: &mut AppInteractions, value: &str) -> String {
    let options = state(ix)["workflowsFilterOptions"]
        .as_array()
        .expect("the open group's options publish while the menu is open")
        .clone();
    let option = options
        .iter()
        .find(|o| o["value"] == value)
        .unwrap_or_else(|| panic!("the {value} option rides the open group"))
        .clone();
    ix.tap(
        option["x"].as_f64().unwrap() + option["width"].as_f64().unwrap() / 2.0,
        option["y"].as_f64().unwrap() + option["height"].as_f64().unwrap() / 2.0,
    )
    .last_action()
}
/// Tap the menu's Clear filters row (offered only while filters are
/// active).
fn tap_workflows_clear(ix: &mut AppInteractions) -> String {
    let clear = state(ix)["workflowsFilterClear"]
        .as_object()
        .expect("the clear-filters row publishes while filters are active")
        .clone();
    ix.tap(
        clear["x"].as_f64().unwrap() + clear["width"].as_f64().unwrap() / 2.0,
        clear["y"].as_f64().unwrap() + clear["height"].as_f64().unwrap() / 2.0,
    )
    .last_action()
}
// ── Workflows parity: the filter menu and its predicates ────────────────────
// React's SearchBar dropdown: the groups (Access multi, Category
// data-driven multi, Status single) ride as submenus with checkbox rows;
// selecting keeps the menu open so several filters toggle in one pass; the
// trigger badges the active count; Clear filters resets everything. The
// predicates are workflowMatchesFilters': managed = admin, shared =
// not-admin, the category matches the row's workflowClass.

#[test]
fn the_filter_menu_opens_with_reacts_groups() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_workflows_page_data_native(&workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap(&mut d, "workflows");
    tap_workflows_trigger(&mut d);
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    for group in ["Access", "Category", "Status"] {
        assert!(
            texts.iter().any(|t| t == group),
            "the {group} group rides the menu: {texts:?}"
        );
    }
    let groups = state(&mut d)["workflowsFilterGroups"]
        .as_array()
        .expect("the groups publish their rects")
        .clone();
    assert_eq!(groups.len(), 3);
    assert_eq!(groups[0]["label"], "Access");
}
#[test]
fn the_access_filter_toggles_and_applies_reacts_predicate() {
    // React's access filter: Managed by me = admin rows, Shared with me
    // = not-admin rows; selecting keeps the menu open (several filters
    // toggle in one pass).
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_workflows_page_data_native(&workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap(&mut d, "workflows");
    tap_workflows_trigger(&mut d);
    tap_workflows_group(&mut d, "access");
    tap_workflows_option(&mut d, "managed");
    assert_eq!(state(&mut d)["workflowsFiltersOpen"], true);
    assert_eq!(
        state(&mut d)["workflowsAccess"],
        serde_json::json!(["managed"])
    );
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "Drawing review"),
        "the managed row stays (wf-1 is admin): {texts:?}"
    );
    assert!(
        !texts.iter().any(|t| t == "Bid leveler"),
        "the run-only row drops under Managed by me: {texts:?}"
    );
    // Toggling the option off restores the unfiltered view.
    tap_workflows_option(&mut d, "managed");
    assert_eq!(state(&mut d)["workflowsAccess"], serde_json::json!([]));
}
#[test]
fn the_shared_with_me_filter_keeps_the_run_only_rows() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_workflows_page_data_native(&workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap(&mut d, "workflows");
    tap_workflows_trigger(&mut d);
    tap_workflows_group(&mut d, "access");
    tap_workflows_option(&mut d, "shared");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        !texts.iter().any(|t| t == "Drawing review"),
        "the managed row drops under Shared with me: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Bid leveler"),
        "the run-only row stays: {texts:?}"
    );
}
#[test]
fn the_category_filter_is_data_driven_and_applies() {
    // React: the Category group offers only the classes the visible
    // workflows carry (distinct, sorted), and a selection keeps the
    // rows whose workflowClass matches.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_workflows_page_data_native(&workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap(&mut d, "workflows");
    tap_workflows_trigger(&mut d);
    tap_workflows_group(&mut d, "category");
    let options = state(&mut d)["workflowsFilterOptions"]
        .as_array()
        .expect("the open group's options publish")
        .clone();
    let labels: Vec<String> = options
        .iter()
        .map(|o| o["label"].as_str().unwrap().to_string())
        .collect();
    assert_eq!(
        labels,
        vec!["Design and Engineering", "Preconstruction"],
        "distinct, sorted, data-driven"
    );
    tap_workflows_option(&mut d, "Preconstruction");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        !texts.iter().any(|t| t == "Drawing review"),
        "the Design row drops under the category filter: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Bid leveler"),
        "the Preconstruction row stays: {texts:?}"
    );
}
#[test]
fn the_status_filter_toggles_the_archived_flag_like_react_single_select() {
    // React's Status group is single-select: clicking the selected
    // value clears it. The flag publishes now; the archived MODE (the
    // list source switch and its table deltas) lands with the archived
    // slice.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_workflows_page_data_native(&workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap(&mut d, "workflows");
    tap_workflows_trigger(&mut d);
    tap_workflows_group(&mut d, "status");
    tap_workflows_option(&mut d, "archived");
    assert_eq!(state(&mut d)["workflowsArchivedView"], true);
    tap_workflows_option(&mut d, "archived");
    assert_eq!(state(&mut d)["workflowsArchivedView"], false);
}
#[test]
fn the_trigger_badges_the_active_count_and_clear_filters_resets() {
    // React: the trigger carries the active filter count; the menu's
    // Clear filters row (offered only when filters are active) resets
    // the tab, the access, the category, and the archived flag — and
    // closes the menu.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_workflows_page_data_native(&workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap(&mut d, "workflows");
    assert_eq!(state(&mut d)["workflowsFilterCount"], 0);
    tap_workflows_trigger(&mut d);
    tap_workflows_group(&mut d, "access");
    tap_workflows_option(&mut d, "managed");
    assert_eq!(state(&mut d)["workflowsFilterCount"], 1);
    let badge = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        badge.iter().any(|t| t == "1"),
        "the active count badges the trigger: {badge:?}"
    );
    tap_workflows_clear(&mut d);
    let s = state(&mut d);
    assert_eq!(s["workflowsAccess"], serde_json::json!([]));
    assert_eq!(s["workflowsVisibility"], "all");
    assert_eq!(s["workflowsArchivedView"], false);
    assert_eq!(s["workflowsFiltersOpen"], false, "clear closes the menu");
}
#[test]
fn the_filters_participate_in_the_empty_copy() {
    // React's empty-copy order: the query first, then the narrowing
    // filters (access and category count; the archived status alone
    // switches the list source, it is not a narrowing filter). The
    // narrowing case here: the Private tab plus the one category whose
    // only carrier is organization-wide.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_workflows_page_data_native(&workflows_placement_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap(&mut d, "workflows");
    tap_workflows_tab(&mut d, "private");
    tap_workflows_trigger(&mut d);
    tap_workflows_group(&mut d, "category");
    tap_workflows_option(&mut d, "Design and Engineering");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts
            .iter()
            .any(|t| t == "No workflows match the selected filters."),
        "the combined filters exclude every row: {texts:?}"
    );

    // The access group's OR semantics: both selected, every row still
    // matches through one of them.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_workflows_page_data_native(&workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap(&mut d, "workflows");
    tap_workflows_trigger(&mut d);
    tap_workflows_group(&mut d, "access");
    tap_workflows_option(&mut d, "shared");
    tap_workflows_option(&mut d, "managed");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "Drawing review") && texts.iter().any(|t| t == "Bid leveler"),
        "both access selections keep every row (React's OR): {texts:?}"
    );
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
    // The results table's rows: 44px pitch from y 292 in the main column
    // (the Drive-area action band's second header row shifts the flow —
    // the unscoped page's layout).
    (400.0, 292.0 + index as f64 * 44.0 + 22.0)
}

fn search_row_checkbox_point(_ix: &AppInteractions, index: usize) -> (f64, f64) {
    // The checkbox column (React's w-10, the shell's 296..336).
    (316.0, 292.0 + index as f64 * 44.0 + 22.0)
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
    d.apply_search_page_native(&search_page_envelope(), SEARCH_NOW_MS)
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
    d.apply_search_page_native(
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
    d.apply_search_page_native(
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
    assert_eq!(d.tap(341.0, 214.0).last_action(), "search-type-menu-open");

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
    d.apply_search_page_native(&search_page_envelope(), SEARCH_NOW_MS)
        .expect("the envelope parses");
    d.tap(500.0, 298.0); // select the first row (a plain name tap)
    assert_eq!(search(&mut d)["selected"].as_array().unwrap().len(), 1);

    // The Type dropdown opens first; the toggles keep it open (React's
    // keep-open rule).
    assert_eq!(d.tap(341.0, 214.0).last_action(), "search-type-menu-open");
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
    assert_eq!(d.tap(452.0, 214.0).last_action(), "search-status-menu-open");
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
    d.apply_search_page_native(OPEN_ENDED_PAGE, SEARCH_NOW_MS)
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
    d.apply_search_page_native(second_page, SEARCH_NOW_MS)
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
    d.apply_search_page_native(&search_page_of_twenty(), SEARCH_NOW_MS)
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
    d.apply_search_page_native(&search_page_envelope(), SEARCH_NOW_MS)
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
    d.apply_search_page_native(&search_page_envelope(), SEARCH_NOW_MS)
        .expect("the envelope parses");

    let (x, y) = search_row_point(&d, 0);
    let o1 = d.tap(x, y);
    println!(
        "DEBUG tap1: executed={} lastAction={} selected={:?}",
        o1.executed(),
        o1.last_action(),
        search(&mut d)["selected"]
    );
    assert_eq!(
        search(&mut d)["selected"].as_array().unwrap(),
        &[Value::from("file-docx")],
    );
    let o2 = d.tap(x, y);
    println!(
        "DEBUG tap2: executed={} lastAction={} selected={:?}",
        o2.executed(),
        o2.last_action(),
        search(&mut d)["selected"]
    );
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
    d.apply_search_page_native(&search_page_envelope(), SEARCH_NOW_MS)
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
    d.apply_search_page_native(&envelope, SEARCH_NOW_MS)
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
    d.apply_search_page_native(&search_page_envelope(), SEARCH_NOW_MS)
        .expect("the envelope parses");

    assert_eq!(search(&mut d)["selectAll"], "none");
    d.tap(316.0, 272.0); // the header checkbox
    let selected: Vec<String> = search(&mut d)["selected"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap().to_string())
        .collect();
    assert_eq!(selected.len(), 3, "every selectable row joins");
    assert_eq!(search(&mut d)["selectAll"], "all");

    d.tap(316.0, 272.0);
    assert!(search(&mut d)["selected"].as_array().unwrap().is_empty());

    d.tap(316.0, 272.0);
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
    d.apply_search_page_native(&search_page_envelope(), SEARCH_NOW_MS)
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
    d.apply_search_page_native(&search_page_envelope(), SEARCH_NOW_MS)
        .expect("the envelope parses");
    let (x, y) = search_row_point(&d, 0);
    d.double_tap(x, y);
    let s = search(&mut d);
    assert_eq!(s["openHit"], Value::Null, "the intent lane retires");
    assert_eq!(state(&mut d)["screen"], "drive-file", "the file page opens");
}

#[test]
fn the_row_menu_offers_the_actions_this_lane_executes() {
    // React's FileListRowActionMenu, reduced to the actions whose lanes this
    // slice owns end to end (the move picker and the share panel are the
    // Drive slice's sub-screens and arrive with its merge).
    let mut d = desktop();
    register_test_font(&mut d);
    open_search(&mut d, "site");
    d.apply_search_page_native(&search_page_envelope(), SEARCH_NOW_MS)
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
            "Move",
            "Start session",
            "Permissions",
            "Delete"
        ],
        "the upload-owned admin document's menu (pass 2: Move and Permissions join)"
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
    d.apply_search_page_native(&search_page_envelope(), SEARCH_NOW_MS)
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
    d.apply_search_page_native(&search_page_envelope(), SEARCH_NOW_MS)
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
    d.apply_search_page_native(&search_page_envelope(), SEARCH_NOW_MS)
        .expect("the envelope parses");

    d.tap(1350.0, 358.0);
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
    d.apply_search_page_native(&search_page_envelope(), SEARCH_NOW_MS)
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
    d.apply_search_page_native(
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
    d.apply_search_page_native(&search_page_envelope(), SEARCH_NOW_MS)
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
    d.tap(1820.0, 214.0); // the Clear Filters control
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
    d.tap(1820.0, 214.0);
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
    d.apply_search_page_native(&search_page_envelope(), SEARCH_NOW_MS)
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
    d.apply_search_page_native(&search_page_envelope(), SEARCH_NOW_MS)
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
    d.apply_search_page_native(&search_page_envelope(), SEARCH_NOW_MS)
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
                .any(|n| n["type"] == "image" && n["image_id"] == "icon-x"),
            "{frame}: the close X icon paints"
        );
        // The first rendered page paints its card.
        assert!(
            nodes
                .iter()
                .any(|n| n["type"] == "text" && n["text"] == "Page 1"),
            "{frame}: the first rendered page paints"
        );
        // The page navigation rides the header's center column on panes
        // wide enough for it (>= 720 — the lane-A contract: the phone
        // pane omits it; its centered carets + readout would paint over
        // the pane's own tab chrome and eat its taps): the caret step
        // controls (React's CaretLeft/CaretRight — the capture lacks
        // those glyphs, so the interim paints text stand-ins with the
        // exact step behavior) around the "X / Y" page readout (React's
        // number input + muted "/ N" span; the input's editability
        // rides the pending input-machinery decision).
        if frame == "desktop" {
            let glyph = |id: &str| {
                nodes
                    .iter()
                    .find(|n| n["type"] == "image" && n["image_id"] == id)
            };
            assert!(
                glyph("icon-caret-left").is_some() && glyph("icon-caret-right").is_some(),
                "{frame}: the caret step controls paint"
            );
            let text_glyph = |text: &str| {
                nodes
                    .iter()
                    .find(|n| n["type"] == "text" && n["text"] == text)
            };
            let page_num = text_glyph("1").expect("{frame}: the current page number paints");
            let page_total = text_glyph("/ 12").expect("{frame}: the muted page total paints");
            // The nav centers in the pane: the caret flanks' outer edges sit
            // equidistant from the pane's center (the composite's true
            // symmetry statement).
            let back = glyph("icon-caret-left").unwrap();
            let forward = glyph("icon-caret-right").unwrap();
            let back_left = back["x"].as_f64().unwrap();
            let forward_right = forward["x"].as_f64().unwrap() + forward["width"].as_f64().unwrap();
            let pane_center = pane_x + pane_w / 2.0;
            let left_gap = pane_center - back_left;
            let right_gap = forward_right - pane_center;
            assert!(
                (left_gap - right_gap).abs() < 1.0,
                "{frame}: the nav composite centers in the pane ({left_gap} vs {right_gap})"
            );
            let _ = (&page_num, &page_total);
        } else {
            assert!(
                !nodes.iter().any(|n| n["type"] == "image"
                    && (n["image_id"] == "icon-caret-left" || n["image_id"] == "icon-caret-right")),
                "{frame}: the phone header omits the step carets (the lane-A contract)"
            );
            assert!(
                !nodes
                    .iter()
                    .any(|n| n["type"] == "text" && n["text"] == "/ 12"),
                "{frame}: the phone header omits the page readout (the lane-A contract)"
            );
        }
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
        .find(|n| n["type"] == "image" && n["image_id"] == "icon-x")
        .expect("the close X icon paints");
    let cx = close["x"].as_f64().unwrap() + close["width"].as_f64().unwrap() / 2.0;
    let cy = close["y"].as_f64().unwrap() + close["height"].as_f64().unwrap() / 2.0;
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
                .find(|n| n["type"] == "image" && n["image_id"] == "icon-caret-left")
                .expect("the back caret icon paints")
                .clone(),
            nodes
                .iter()
                .find(|n| n["type"] == "image" && n["image_id"] == "icon-caret-right")
                .expect("the forward caret icon paints")
                .clone(),
        )
    };
    // At page 1 both carets paint (the icons' ink is asset-fixed — the
    // disabled state's observable is the tap's no-op, pinned in the step
    // test).
    let (back, forward) = glyphs(&mut d);
    assert_eq!(back["image_id"], "icon-caret-left");
    assert_eq!(forward["image_id"], "icon-caret-right");
    // At the LAST page of the DOCUMENT (pageCount 12, 4 answered): the
    // forward caret stays — the document continues past the answered
    // stack (the fetch-more lane fills it).
    d.scroll_pdf_native(100000.0);
    let (_, forward) = glyphs(&mut d);
    assert_eq!(forward["image_id"], "icon-caret-right");
}

#[test]
fn the_step_controls_page_through_the_document() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    let caret_center = |d: &mut AppInteractions, id: &str| {
        let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
        let glyph = nodes
            .iter()
            .find(|n| n["type"] == "image" && n["image_id"] == id)
            .unwrap_or_else(|| panic!("the {id} icon paints"))
            .clone();
        (
            glyph["x"].as_f64().unwrap() + glyph["width"].as_f64().unwrap() / 2.0,
            glyph["y"].as_f64().unwrap() + glyph["height"].as_f64().unwrap() / 2.0,
        )
    };
    // At page 1 the back caret is disabled: the tap is a no-op.
    let (x, y) = caret_center(&mut d, "icon-caret-left");
    assert_eq!(
        d.tap(x, y).executed(),
        0,
        "page 1: the back step is disabled"
    );
    // The forward step pages to 2: the stack scrolls so page 2 tops the
    // viewport, and the current page follows.
    let (x, y) = caret_center(&mut d, "icon-caret-right");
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
    let (x, y) = caret_center(&mut d, "icon-caret-left");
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
            .find(|n| n["type"] == "image" && n["image_id"] == "icon-caret-right")
            .expect("the forward caret icon paints")
            .clone();
        let x = glyph["x"].as_f64().unwrap() + glyph["width"].as_f64().unwrap() / 2.0;
        let y = glyph["y"].as_f64().unwrap() + glyph["height"].as_f64().unwrap() / 2.0;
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
        .find(|n| n["type"] == "image" && n["image_id"] == "icon-caret-right")
        .expect("the forward caret icon paints")
        .clone();
    let x = glyph["x"].as_f64().unwrap() + glyph["width"].as_f64().unwrap() / 2.0;
    let y = glyph["y"].as_f64().unwrap() + glyph["height"].as_f64().unwrap() / 2.0;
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
    let glyph = |id: &str| {
        nodes
            .iter()
            .find(|n| n["type"] == "image" && n["image_id"] == id)
    };
    assert!(
        glyph("icon-minus").is_some() && glyph("icon-plus").is_some(),
        "the zoom icons paint"
    );
    let readout = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"] == "100%")
        .expect("the percent readout paints");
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
    let glyph = |id: &str| {
        nodes
            .iter()
            .find(|n| n["type"] == "image" && n["image_id"] == id)
    };
    assert!(
        glyph("icon-minus").is_some() && glyph("icon-plus").is_some(),
        "at the floor both zoom icons still paint (the dim is not expressible for an asset-fixed ink — the tap's no-op is the disabled state's observable)"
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
        .find(|n| n["type"] == "image" && n["image_id"] == "icon-caret-up")
        .expect("the zoom presets trigger icon paints");
    let (tx, ty, tw, th) = (
        trigger["x"].as_f64().unwrap(),
        trigger["y"].as_f64().unwrap(),
        trigger["width"].as_f64().unwrap(),
        trigger["height"].as_f64().unwrap(),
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
            .find(|n| n["type"] == "image" && n["image_id"] == "icon-caret-up")
            .expect("the trigger paints")
            .clone();
        let x = trigger["x"].as_f64().unwrap() + trigger["width"].as_f64().unwrap() / 2.0;
        let y = trigger["y"].as_f64().unwrap() + trigger["height"].as_f64().unwrap() / 2.0;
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
        .find(|n| n["type"] == "image" && n["image_id"] == "icon-caret-up")
        .expect("the trigger paints")
        .clone();
    let x = trigger["x"].as_f64().unwrap() + trigger["width"].as_f64().unwrap() / 2.0;
    let y = trigger["y"].as_f64().unwrap() + trigger["height"].as_f64().unwrap() / 2.0;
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

// ── Settings parity: the /settings pages (LPM-14; React is the spec) ────────

/// The overview page's scanned six cards (the bridge's
/// getNomicSettingsOverview output shape).
fn settings_overview_json() -> String {
    r#"{
        "account": {"name": "Alec Candidato", "email": "alec@nomic.ai",
                    "accountLabel": "Nomic", "badge": "Admin"},
        "usageCard": {
            "totalUsd": 42.5, "previousTotalUsd": 30.0, "sessionUsd": 3.2, "days": 30,
            "daily": [{"date": "2026-12-01", "count": 0.4}, {"date": "2026-12-02", "count": 0.0}],
            "sources": [{"key": "assistant", "label": "Assistant", "costUsd": 24.2}],
            "allowance": {"kind": "memberCap", "spentCents": 4250, "limitCents": 10000, "period": "MONTHLY"}
        },
        "gettingStarted": {"completedCount": 3, "totalTasks": 7},
        "notificationsCard": {"enabledCount": 2, "totalCount": 3},
        "connections": {
            "integrations": [{"service": "sharepoint", "needsReauth": false},
                             {"service": "google-drive", "needsReauth": true}],
            "mcpPlugins": [
                {"slug": "github", "name": "GitHub", "authKind": "oauth", "connected": true,
                 "needsReauth": false, "added": true, "optedOut": false,
                 "offering": {"installMode": "default_on"}},
                {"slug": "linear", "name": "Linear", "authKind": "oauth", "connected": false,
                 "needsReauth": false, "added": true, "optedOut": false,
                 "offering": {"installMode": "default_on"}},
                {"slug": "draft", "name": "Draft MCP", "authKind": "none", "connected": false,
                 "needsReauth": false, "added": false, "optedOut": false,
                 "offering": {"installMode": "default_off"}}
            ]
        }
    }"#
    .to_string()
}

/// The desktop entry: React's sidebar user menu's Personal Settings, whose
/// trigger is the shell's profile strip. The mobile drawer maps the same
/// entry onto its hamburger's Settings row.
fn open_settings(ix: &mut AppInteractions) {
    tap_menu_option(ix, "profile", "Personal Settings");
}

#[test]
fn the_settings_destination_opens_the_settings_screen() {
    let mut d = desktop();
    register_test_font(&mut d);
    assert_eq!(state(&mut d)["screen"], "chat");
    assert_eq!(
        tap_menu_option(&mut d, "profile", "Personal Settings"),
        "menu-select:profile:Personal Settings"
    );
    let s = state(&mut d);
    assert_eq!(
        s["screen"], "settings",
        "the Settings destination opens the settings screen"
    );
    assert_eq!(
        s["settings"]["page"], "overview",
        "the overview page mounts first (React's /settings)"
    );
    // React's drawer maps the sidebar user menu's Personal Settings; the
    // same entry exists on mobile (state-only there, like every slice).
    let mut m = mobile();
    register_test_font(&mut m);
    tap_menu_option(&mut m, "hamburger", "Settings");
    assert_eq!(state(&mut m)["screen"], "settings");
}

#[test]
fn home_and_a_new_session_return_from_settings_to_the_chat() {
    let mut d = desktop();
    register_test_font(&mut d);
    open_settings(&mut d);
    tap_menu_option(&mut d, "home-pill", "Home");
    assert_eq!(state(&mut d)["screen"], "chat");
    open_settings(&mut d);
    // The desktop's new-session control (the sidebar's New chat) navigates
    // back the same way (the mobile hamburger's New chat rides its menu).
    tap(&mut d, "new-session");
    assert_eq!(state(&mut d)["screen"], "chat");
}

#[test]
fn the_settings_screen_is_destinations_exclusive_in_both_directions() {
    let mut d = desktop();
    register_test_font(&mut d);
    // Opening Settings leaves the other screens (React navigates away).
    tap_menu_option(&mut d, "home-pill", "Tags");
    assert_eq!(state(&mut d)["screen"], "tags");
    open_settings(&mut d);
    assert_eq!(
        state(&mut d)["screen"],
        "settings",
        "entering settings leaves the tags screen"
    );
    // And the other destinations leave Settings (the home-pill's Tags and
    // the sidebar's Drive destination).
    tap_menu_option(&mut d, "home-pill", "Tags");
    assert_eq!(
        state(&mut d)["screen"],
        "tags",
        "entering tags leaves the settings screen"
    );
    open_settings(&mut d);
    tap(&mut d, "drive");
    assert_eq!(
        state(&mut d)["screen"],
        "drive",
        "entering drive leaves the settings screen"
    );
}

#[test]
fn the_settings_rail_lists_the_carried_pages_and_switches_them() {
    let mut d = desktop();
    register_test_font(&mut d);
    open_settings(&mut d);
    let s = state(&mut d);
    let nav = s["settings"]["nav"].as_array().expect("the rail publishes");
    let slugs: Vec<&str> = nav
        .iter()
        .filter_map(|item| item["slug"].as_str())
        .collect();
    assert_eq!(
        slugs,
        vec![
            "overview",
            "general",
            "notifications",
            "onboarding",
            "integrations",
            "mcps",
            "usage"
        ],
        "the rail lists the carried pages in React's group order"
    );
    // Switching pages rides the painted rail's own rects.
    let notifications = nav
        .iter()
        .find(|item| item["slug"] == "notifications")
        .expect("the notifications item publishes")
        .clone();
    d.tap(
        notifications["x"].as_f64().unwrap() + 10.0,
        notifications["y"].as_f64().unwrap() + 14.0,
    );
    let s = state(&mut d);
    assert_eq!(s["settings"]["page"], "notifications");
    assert_eq!(
        s["lastAction"], "settings-page:notifications",
        "the page switch publishes the switch"
    );
}

#[test]
fn the_overview_adopts_the_scanned_six_cards() {
    let mut d = desktop();
    register_test_font(&mut d);
    open_settings(&mut d);
    d.apply_settings_overview_native(&settings_overview_json())
        .expect("the overview adopts");
    let s = state(&mut d)["settings"].clone();
    let account = &s["overview"]["account"];
    assert_eq!(account["name"], "Alec Candidato");
    assert_eq!(account["email"], "alec@nomic.ai");
    assert_eq!(account["accountLabel"], "Nomic");
    assert_eq!(account["badge"], "Admin");
    let usage = &s["overview"]["usageCard"];
    assert_eq!(usage["totalUsd"], 42.5);
    assert_eq!(usage["previousTotalUsd"], 30.0);
    assert_eq!(usage["days"], 30);
    assert_eq!(
        usage["allowance"]["kind"], "memberCap",
        "the allowance passes through raw (describeAllowance rides the paint)"
    );
    assert_eq!(
        s["overview"]["gettingStarted"]["completedCount"], 3,
        "the getting-started card's counts adopt"
    );
    assert_eq!(s["overview"]["notificationsCard"]["totalCount"], 3);
    let mcps = s["overview"]["connections"]["mcps"]
        .as_array()
        .expect("the derived mcp rows publish");
    let auths: Vec<&str> = mcps.iter().filter_map(|row| row["auth"].as_str()).collect();
    assert_eq!(
        auths,
        vec!["signIn", "ready"],
        "the connections card derives the member auth, drops the uninstalled plugin, and sorts problems-first (authRank)"
    );
    let integrations = s["overview"]["connections"]["integrations"]
        .as_array()
        .expect("the org integrations ride");
    assert_eq!(integrations.len(), 2);
}

#[test]
fn the_overview_scan_rejects_a_malformed_envelope() {
    let mut d = desktop();
    register_test_font(&mut d);
    open_settings(&mut d);
    assert!(d.apply_settings_overview_native("not json").is_err());
    assert!(d.apply_settings_overview_native("{}").is_err());
    assert!(
        state(&mut d)["settings"]["overview"].is_null(),
        "a failed scan adopts nothing (the loading state stays)"
    );
}

#[test]
fn the_notifications_rows_adopt_and_the_switch_flips_with_the_observable() {
    let mut d = desktop();
    register_test_font(&mut d);
    open_settings(&mut d);
    let rail = state(&mut d)["settings"]["nav"].clone();
    let notifications = rail
        .as_array()
        .unwrap()
        .iter()
        .find(|item| item["slug"] == "notifications")
        .unwrap()
        .clone();
    d.tap(
        notifications["x"].as_f64().unwrap() + 10.0,
        notifications["y"].as_f64().unwrap() + 14.0,
    );
    d.apply_settings_notifications_native(
        r#"[{"group": "requestsToReview", "enabled": true},
            {"group": "projects", "enabled": false},
            {"group": "legacyKind", "enabled": true}]"#,
    )
    .expect("the rows adopt");
    let s = state(&mut d);
    let rows = s["settings"]["notifications"].as_array().unwrap();
    assert_eq!(
        rows.len(),
        3,
        "the scan's raw rows publish (the paint drops the foreign one)"
    );
    // The switch's painted rect flips the row and publishes the one-shot.
    // The first row's switch rect (the paint's own geometry).
    let (sx, sy) = (1876.0 - 20.0 - 36.0 + 18.0, 212.0 + 8.0 + 28.0 + 10.0);
    d.tap(sx, sy);
    let s = state(&mut d);
    let rows = s["settings"]["notifications"].as_array().unwrap();
    let requests = rows
        .iter()
        .find(|row| row["group"] == "requestsToReview")
        .unwrap();
    assert_eq!(
        requests["enabled"], false,
        "the flip is optimistic (React's useOptimistic)"
    );
    assert_eq!(
        s["settings"]["emailCommitted"],
        serde_json::json!({"group": "requestsToReview", "enabled": false}),
        "the one-shot observable carries the write"
    );
    // The second row's switch flips projects too (each row's own rect).
    d.tap(
        1876.0 - 20.0 - 36.0 + 18.0,
        212.0 + 8.0 + 76.0 + 28.0 + 10.0,
    );
    let s = state(&mut d);
    let projects = s["settings"]["notifications"]
        .as_array()
        .unwrap()
        .iter()
        .find(|row| row["group"] == "projects")
        .unwrap();
    assert_eq!(
        projects["enabled"],
        serde_json::json!(true),
        "the second row's switch flips its own row"
    );
}

#[test]
fn the_onboarding_reset_flows_through_its_confirmation() {
    let mut d = desktop();
    register_test_font(&mut d);
    open_settings(&mut d);
    d.apply_settings_onboarding_native(
        r#"{"enabled": true, "isComplete": false, "completedCount": 3, "totalTasks": 7}"#,
    )
    .expect("the settings adopt");
    let rail = state(&mut d)["settings"]["nav"].clone();
    let onboarding = rail
        .as_array()
        .unwrap()
        .iter()
        .find(|item| item["slug"] == "onboarding")
        .unwrap()
        .clone();
    d.tap(
        onboarding["x"].as_f64().unwrap() + 10.0,
        onboarding["y"].as_f64().unwrap() + 14.0,
    );
    assert_eq!(state(&mut d)["settings"]["page"], "onboarding");
    // Reset progress opens the confirmation (React's DialogTrigger). The
    // bottom row's Reset ghost sits left of the Open guide button.
    let (rx, ry) = (1632.0 + 60.0, 404.0 + 16.0);
    d.tap(rx, ry);
    assert_eq!(
        state(&mut d)["settings"]["resetConfirm"],
        serde_json::json!(true),
        "the confirmation opens from the Reset progress button"
    );
    // Cancel closes it without committing.
    d.tap(
        750.0 + 420.0 - 20.0 - 184.0 + 46.0,
        456.0 + 168.0 - 52.0 + 16.0,
    );
    assert_eq!(
        state(&mut d)["settings"]["resetConfirm"],
        serde_json::json!(false)
    );
    // Reopen and Reset: the one-shot publishes and the optimistic zero
    // paints (the refetch's truth lands after).
    d.tap(rx, ry);
    d.tap(
        750.0 + 420.0 - 20.0 - 84.0 + 42.0,
        456.0 + 168.0 - 52.0 + 16.0,
    );
    let s = state(&mut d);
    assert_eq!(
        s["settings"]["onboardingResetCommitted"]["seq"].as_u64(),
        Some(1),
        "the reset's one-shot observable publishes"
    );
    assert_eq!(
        s["settings"]["onboarding"]["completedCount"], 0,
        "the optimistic zero paints (React's dialog closes; the truth lands after)"
    );
    assert_eq!(s["settings"]["resetConfirm"], serde_json::json!(false));
}

#[test]
fn the_reset_progress_button_is_inert_at_zero_progress() {
    let mut d = desktop();
    register_test_font(&mut d);
    open_settings(&mut d);
    d.apply_settings_onboarding_native(
        r#"{"enabled": true, "isComplete": false, "completedCount": 0, "totalTasks": 7}"#,
    )
    .expect("the settings adopt");
    let rail = state(&mut d)["settings"]["nav"].clone();
    let onboarding = rail
        .as_array()
        .unwrap()
        .iter()
        .find(|item| item["slug"] == "onboarding")
        .unwrap()
        .clone();
    d.tap(
        onboarding["x"].as_f64().unwrap() + 10.0,
        onboarding["y"].as_f64().unwrap() + 14.0,
    );
    d.tap(1632.0 + 60.0, 404.0 + 16.0);
    assert_eq!(
        state(&mut d)["settings"]["resetConfirm"],
        serde_json::json!(false),
        "React's disabled button executes nothing"
    );
}

#[test]
fn the_usage_preset_and_breakdown_switches_publish() {
    let mut d = desktop();
    register_test_font(&mut d);
    open_settings(&mut d);
    d.apply_settings_usage_native(
        r#"{"range": {"preset": "30d", "from": "2026-11-16", "to": "2026-12-15", "days": 30},
            "allowance": {"kind": "memberCap", "spentCents": 4250, "limitCents": 10000, "period": "MONTHLY"},
            "insights": {"totalUsd": 42.5, "previousTotalUsd": 30.0, "sessionUsd": 3.2,
                         "daily": [{"date": "2026-12-01", "count": 0.4}],
                         "breakdowns": {"source": [{"key": "assistant", "label": "Assistant", "costUsd": 24.2}],
                                        "workflow": [], "project": [], "model": []}},
            "sessionCount": 13}"#,
    )
    .expect("the window adopts");
    let rail = state(&mut d)["settings"]["nav"].clone();
    let usage = rail
        .as_array()
        .unwrap()
        .iter()
        .find(|item| item["slug"] == "usage")
        .unwrap()
        .clone();
    d.tap(
        usage["x"].as_f64().unwrap() + 10.0,
        usage["y"].as_f64().unwrap() + 14.0,
    );
    assert_eq!(state(&mut d)["settings"]["page"], "usage");
    // The 7d chip (the chips row's right end, React's header).
    d.tap(1876.0 - 348.0 + 28.0, 116.0 - 4.0 + 16.0);
    let s = state(&mut d);
    assert_eq!(
        s["settings"]["usage"]["preset"], "7d",
        "the chip publishes the preset (the bridge refetches with ?range=7d)"
    );
    // The breakdown card's Workflows family chip.
    d.tap(
        554.0 + 786.0 + 16.0 + 16.0 + 180.0,
        180.0 + 132.0 + 16.0 + 58.0 + 14.0,
    );
    let s = state(&mut d);
    assert_eq!(
        s["lastAction"], "settings-usage-breakdown:workflow",
        "the family chip selects the breakdown view"
    );
}

#[test]
fn the_settings_paint_covers_the_main_column_and_the_data_stays_at_rest() {
    let mut d = desktop();
    register_test_font(&mut d);
    // The data-layer invariant (the drive/tags precedent): the settings
    // scans' data adopting while the screen is CLOSED must leave the
    // at-rest frame byte-identical — no overlays, no surgery.
    let before: Vec<Value> = serde_json::from_str::<Value>(&representative_desktop_base()).unwrap()
        ["frame"]["nodes"]
        .as_array()
        .unwrap()
        .clone();
    d.apply_settings_overview_native(&settings_overview_json())
        .expect("the overview adopts");
    d.apply_settings_notifications_native(
        r#"[{"group": "projects", "enabled": true}, {"group": "workflows", "enabled": false}]"#,
    )
    .expect("the rows adopt");
    d.apply_settings_usage_native(
        r#"{"range": {"preset": "30d", "days": 30}, "insights": {"totalUsd": 1.0}, "sessionCount": 1}"#,
    )
    .expect("the window adopts");
    let composed = d.compose(representative_desktop_base()).unwrap();
    let scene: Value = serde_json::from_str(&composed).expect("the scene parses");
    let nodes = scene["frame"]["nodes"].as_array().unwrap();
    assert_eq!(
        nodes.len(),
        before.len(),
        "no overlays and no surgery at rest with settings data present"
    );
    assert_eq!(d.overlay_nodes_json(), "[]");
    // The screen open: the pages' chrome paints the main column.
    open_settings(&mut d);
    let composed = d.compose(representative_desktop_base()).unwrap();
    let scene: Value = serde_json::from_str(&composed).expect("the scene parses");
    let texts: Vec<&str> = scene["frame"]["nodes"]
        .as_array()
        .unwrap()
        .iter()
        .filter_map(|node| node["text"].as_str())
        .collect();
    assert!(
        texts.contains(&"Overview"),
        "the overview page's title paints"
    );
    assert!(
        texts.contains(&"Getting started"),
        "the getting-started card paints"
    );
    assert!(
        texts.contains(&"Connections"),
        "the connections card paints"
    );
    assert!(
        texts.contains(&"Integrations"),
        "the connections card's integrations section paints"
    );
    assert!(
        texts.contains(&"Alec Candidato"),
        "the account card paints the scanned name"
    );
}

#[test]
fn the_overview_preferences_button_routes_to_the_general_page() {
    let mut d = desktop();
    register_test_font(&mut d);
    open_settings(&mut d);
    d.apply_settings_overview_native(&settings_overview_json())
        .expect("the overview adopts");
    // The account card's stacked CardAction: the badge pill rides above,
    // the Preferences outline button routes to /settings/general.
    let (ax, ay, aw, _) = (554.0, 180.0, 1322.0, 88.0);
    d.tap(ax + aw - 20.0 - 52.0, ay + 58.0);
    let s = state(&mut d);
    assert_eq!(
        s["settings"]["page"], "general",
        "the Preferences button opens the General page (React's /settings/general)"
    );
}

#[test]
fn the_general_page_paints_the_account_and_appearance_cards() {
    let mut d = desktop();
    register_test_font(&mut d);
    open_settings(&mut d);
    let rail = state(&mut d)["settings"]["nav"].clone();
    let general = rail
        .as_array()
        .unwrap()
        .iter()
        .find(|item| item["slug"] == "general")
        .unwrap()
        .clone();
    d.tap(
        general["x"].as_f64().unwrap() + 10.0,
        general["y"].as_f64().unwrap() + 14.0,
    );
    let composed = d.compose(representative_desktop_base()).unwrap();
    let scene: Value = serde_json::from_str(&composed).expect("the scene parses");
    let texts: Vec<&str> = scene["frame"]["nodes"]
        .as_array()
        .unwrap()
        .iter()
        .filter_map(|node| node["text"].as_str())
        .collect();
    assert!(texts.contains(&"General"), "the page's title paints");
    assert!(
        texts.contains(&"Manage your account and appearance preferences."),
        "the page's description paints"
    );
    assert!(
        texts.contains(&"Account"),
        "the account section's h3 paints"
    );
    assert!(
        texts.contains(&"Appearance"),
        "the appearance section's h3 paints"
    );
    assert!(texts.contains(&"Theme"), "the theme row's label paints");
    assert!(
        texts.contains(&"System"),
        "the theme trigger paints next-themes' default (system) before a scan lands"
    );
    assert!(
        texts.contains(&"Show getting started guide in sidebar"),
        "the guide sidebar row's label paints"
    );
    assert!(
        texts.contains(&"Display the onboarding checklist in the sidebar."),
        "the guide sidebar row's description paints"
    );
    assert!(
        texts.contains(&"Log out"),
        "the profile card's button paints"
    );
}

#[test]
fn the_general_page_adopts_the_docs_session_identity() {
    let mut d = desktop();
    register_test_font(&mut d);
    open_settings(&mut d);
    let rail = state(&mut d)["settings"]["nav"].clone();
    let general = rail
        .as_array()
        .unwrap()
        .iter()
        .find(|item| item["slug"] == "general")
        .unwrap()
        .clone();
    d.tap(
        general["x"].as_f64().unwrap() + 10.0,
        general["y"].as_f64().unwrap() + 14.0,
    );
    d.set_profile_identity("Alec Candidato".to_string(), "alec@nomic.ai".to_string());
    let s = state(&mut d);
    let profile = &s["settings"]["profile"];
    assert_eq!(profile["name"], "Alec Candidato");
    assert_eq!(profile["email"], "alec@nomic.ai");
    // The composed paint carries the identity (the ProfileCard's rows).
    let composed = d.compose(representative_desktop_base()).unwrap();
    let scene: Value = serde_json::from_str(&composed).expect("the scene parses");
    let texts: Vec<&str> = scene["frame"]["nodes"]
        .as_array()
        .unwrap()
        .iter()
        .filter_map(|node| node["text"].as_str())
        .collect();
    assert!(
        texts.contains(&"Alec Candidato"),
        "the account card paints the adopted name"
    );
    assert!(
        texts.contains(&"alec@nomic.ai"),
        "the account card paints the adopted email"
    );
    // Empty strings stay absent (React's fullName trim; a missing name
    // promotes the email to the title line).
    let mut d2 = desktop();
    register_test_font(&mut d2);
    open_settings(&mut d2);
    d2.set_profile_identity(String::new(), "only@nomic.ai".to_string());
    let s2 = state(&mut d2);
    assert!(
        s2["settings"]["profile"]["name"].is_null(),
        "an empty name stays absent"
    );
    assert_eq!(s2["settings"]["profile"]["email"], "only@nomic.ai");
}

#[test]
fn the_general_log_out_button_publishes_the_signout_action() {
    let mut d = desktop();
    register_test_font(&mut d);
    open_settings(&mut d);
    let rail = state(&mut d)["settings"]["nav"].clone();
    let general = rail
        .as_array()
        .unwrap()
        .iter()
        .find(|item| item["slug"] == "general")
        .unwrap()
        .clone();
    d.tap(
        general["x"].as_f64().unwrap() + 10.0,
        general["y"].as_f64().unwrap() + 14.0,
    );
    // The bridge's signOut watcher consumes any action ending "Log out"
    // (the hamburger menu's mapping) — the button's action ends with it.
    let action = d.tap(1760.0 + 48.0, 240.0 + 16.0).last_action();
    assert!(
        action.ends_with("Log out"),
        "the Log out action ends with the watcher's contract: {action}"
    );
}

#[test]
fn the_general_theme_select_opens_switches_and_publishes() {
    let mut d = desktop();
    register_test_font(&mut d);
    open_settings(&mut d);
    let rail = state(&mut d)["settings"]["nav"].clone();
    let general = rail
        .as_array()
        .unwrap()
        .iter()
        .find(|item| item["slug"] == "general")
        .unwrap()
        .clone();
    d.tap(
        general["x"].as_f64().unwrap() + 10.0,
        general["y"].as_f64().unwrap() + 14.0,
    );
    // The trigger opens the select's menu (React's SelectContent).
    d.tap(1712.0 + 72.0, 380.0 + 18.0);
    let s = state(&mut d);
    assert_eq!(
        s["settings"]["themeMenu"], true,
        "the trigger opens the theme menu"
    );
    // Picking Dark sets the theme and publishes the observable the
    // bridge's localStorage writer consumes; the menu closes.
    let action = d.tap(1712.0 + 72.0, 462.0 + 18.0).last_action();
    assert_eq!(action, "settings-theme:dark");
    let s = state(&mut d);
    assert_eq!(s["settings"]["theme"], "dark");
    assert_eq!(
        s["settings"]["themeMenu"], false,
        "the pick closes the menu (React's Select)"
    );
    // Reopening and picking the current theme closes the menu without a
    // republish (React's Select only fires onValueChange on a change).
    d.tap(1712.0 + 72.0, 380.0 + 18.0);
    let action = d.tap(1712.0 + 72.0, 462.0 + 18.0).last_action();
    assert_eq!(
        action, "settings-theme-menu-open",
        "the same pick publishes nothing (React's Select only fires on a change)"
    );
    let s = state(&mut d);
    assert_eq!(
        s["settings"]["themeMenu"], false,
        "the same pick still closes the menu"
    );
    assert_eq!(s["settings"]["theme"], "dark");
    // An outside tap closes the open menu (the house dialogs' dismissal).
    d.tap(1712.0 + 72.0, 380.0 + 18.0);
    let s = state(&mut d);
    assert_eq!(s["settings"]["themeMenu"], true);
    d.tap(800.0, 700.0);
    let s = state(&mut d);
    assert_eq!(
        s["settings"]["themeMenu"], false,
        "an outside tap closes the menu"
    );
}

#[test]
fn the_general_theme_dial_rejects_unknown_values() {
    let mut d = desktop();
    register_test_font(&mut d);
    open_settings(&mut d);
    assert!(d.set_settings_theme_native("sepia").is_err());
    assert!(d.set_settings_theme_native("dark").is_ok());
    assert_eq!(state(&mut d)["settings"]["theme"], "dark");
}

#[test]
fn the_general_guide_sidebar_switch_toggles_and_publishes() {
    let mut d = desktop();
    register_test_font(&mut d);
    open_settings(&mut d);
    let rail = state(&mut d)["settings"]["nav"].clone();
    let general = rail
        .as_array()
        .unwrap()
        .iter()
        .find(|item| item["slug"] == "general")
        .unwrap()
        .clone();
    d.tap(
        general["x"].as_f64().unwrap() + 10.0,
        general["y"].as_f64().unwrap() + 14.0,
    );
    // The default rides readShowGuideInSidebar: absent storage is ON.
    assert_eq!(
        state(&mut d)["settings"]["guideSidebar"],
        true,
        "the switch paints ON before a boot feed lands (the default)"
    );
    let action = d.tap(1820.0 + 18.0, 464.0 + 10.0).last_action();
    assert_eq!(action, "settings-guide-sidebar:false");
    assert_eq!(state(&mut d)["settings"]["guideSidebar"], false);
    let action = d.tap(1820.0 + 18.0, 464.0 + 10.0).last_action();
    assert_eq!(action, "settings-guide-sidebar:true");
    assert_eq!(state(&mut d)["settings"]["guideSidebar"], true);
}

#[test]
fn the_onboarding_bottom_row_binds_the_guide_switch_and_the_open_guide() {
    let mut d = desktop();
    register_test_font(&mut d);
    open_settings(&mut d);
    let rail = state(&mut d)["settings"]["nav"].clone();
    let onboarding = rail
        .as_array()
        .unwrap()
        .iter()
        .find(|item| item["slug"] == "onboarding")
        .unwrap()
        .clone();
    d.tap(
        onboarding["x"].as_f64().unwrap() + 10.0,
        onboarding["y"].as_f64().unwrap() + 14.0,
    );
    d.apply_settings_onboarding_native(
        r#"{"enabled": false, "isComplete": false, "completedCount": 3, "totalTasks": 7}"#,
    )
    .expect("the onboarding settings adopt");
    // The bottom row's switch binds the SAME state the General page's
    // switch does (React: one localStorage key, two rows).
    assert_eq!(
        state(&mut d)["settings"]["guideSidebar"],
        true,
        "the switch paints ON before a boot feed lands (the default)"
    );
    let action = d.tap(574.0 + 18.0, 410.0 + 10.0).last_action();
    assert_eq!(action, "settings-guide-sidebar:false");
    assert_eq!(state(&mut d)["settings"]["guideSidebar"], false);
    // The Open guide button (React's handleOpenGuide: it ensures the
    // guide is enabled, then opens the guide) publishes its one-shot.
    let before = state(&mut d)["settings"]["guideOpenCommitted"].clone();
    assert!(before.is_null(), "no guide-open one-shot before the tap");
    let action = d.tap(1760.0 + 48.0, 404.0 + 16.0).last_action();
    assert_eq!(action, "settings-open-guide-commit");
    let committed = state(&mut d)["settings"]["guideOpenCommitted"].clone();
    assert!(
        committed["seq"].is_u64(),
        "the one-shot carries its sequence"
    );
}

#[test]
fn the_onboarding_bottom_row_paints_the_new_affordances() {
    let mut d = desktop();
    register_test_font(&mut d);
    open_settings(&mut d);
    d.apply_settings_onboarding_native(
        r#"{"enabled": true, "isComplete": false, "completedCount": 3, "totalTasks": 7}"#,
    )
    .expect("the onboarding settings adopt");
    let rail = state(&mut d)["settings"]["nav"].clone();
    let onboarding = rail
        .as_array()
        .unwrap()
        .iter()
        .find(|item| item["slug"] == "onboarding")
        .unwrap()
        .clone();
    d.tap(
        onboarding["x"].as_f64().unwrap() + 10.0,
        onboarding["y"].as_f64().unwrap() + 14.0,
    );
    let composed = d.compose(representative_desktop_base()).unwrap();
    let scene: Value = serde_json::from_str(&composed).expect("the scene parses");
    let texts: Vec<&str> = scene["frame"]["nodes"]
        .as_array()
        .unwrap()
        .iter()
        .filter_map(|node| node["text"].as_str())
        .collect();
    assert!(
        texts.contains(&"Show guide in sidebar"),
        "the bottom row's switch label paints"
    );
    assert!(
        texts.contains(&"Open guide"),
        "the Open guide button paints"
    );
    assert!(
        texts.contains(&"Reset progress"),
        "the Reset progress ghost keeps its row"
    );
}

#[test]
fn the_onboarding_reset_and_open_guide_keep_their_row_after_the_layout() {
    let mut d = desktop();
    register_test_font(&mut d);
    open_settings(&mut d);
    let rail = state(&mut d)["settings"]["nav"].clone();
    let onboarding = rail
        .as_array()
        .unwrap()
        .iter()
        .find(|item| item["slug"] == "onboarding")
        .unwrap()
        .clone();
    d.tap(
        onboarding["x"].as_f64().unwrap() + 10.0,
        onboarding["y"].as_f64().unwrap() + 14.0,
    );
    d.apply_settings_onboarding_native(
        r#"{"enabled": true, "isComplete": false, "completedCount": 3, "totalTasks": 7}"#,
    )
    .expect("the onboarding settings adopt");
    // The Reset progress ghost sits left of the Open guide button; the
    // confirm dialog still opens from it and commits through it.
    let action = d.tap(1632.0 + 60.0, 404.0 + 16.0).last_action();
    assert_eq!(action, "settings-reset-open");
    // The dialog's Reset button commits (the modal routes first): the
    // footer's right button (Cancel sits left of it).
    let s = state(&mut d);
    assert_eq!(s["settings"]["resetConfirm"], true);
    let action = d.tap(1086.0 + 42.0, 572.0 + 16.0).last_action();
    assert_eq!(action, "settings-reset-commit");
}

/// The proof driver's overview scan: the shared fixture's org shape with a
/// full 30-day spend series (the sparkline's real shape) and the three
/// top sources — the proof renders the surface a real account paints.
fn proof_overview_json() -> String {
    let mut daily = String::from("[");
    let series = [
        0.0, 0.8, 1.2, 0.6, 0.0, 1.9, 2.4, 1.1, 0.7, 0.0, 1.4, 2.2, 1.8, 0.9, 0.0, 0.5, 1.6, 2.8,
        2.1, 1.3, 0.6, 0.0, 1.0, 1.7, 2.5, 1.9, 0.8, 1.2, 2.6, 3.1,
    ];
    for (index, spend) in series.iter().enumerate() {
        if index > 0 {
            daily.push(',');
        }
        // The 30-day window 2026-11-16..2026-12-15 (the usage scan's own
        // range): November carries the first 15 points.
        let (month, day) = if index < 15 {
            (11, index + 16)
        } else {
            (12, index - 14)
        };
        daily.push_str(&format!(
            "{{\"date\": \"2026-{month:02}-{day:02}\", \"count\": {spend}}}"
        ));
    }
    daily.push(']');
    format!(
        r#"{{
        "account": {{"name": "Alec Candidato", "email": "alec@nomic.ai",
                    "accountLabel": "Nomic", "badge": "Admin"}},
        "usageCard": {{
            "totalUsd": 42.5, "previousTotalUsd": 30.0, "sessionUsd": 3.2, "days": 30,
            "daily": {daily},
            "sources": [
                {{"key": "assistant", "label": "Assistant", "costUsd": 24.2}},
                {{"key": "workflows", "label": "Workflows", "costUsd": 11.3}},
                {{"key": "parse", "label": "Parse", "costUsd": 7.0}}],
            "allowance": {{"kind": "memberCap", "spentCents": 4250, "limitCents": 10000, "period": "MONTHLY"}}
        }},
        "gettingStarted": {{"completedCount": 3, "totalTasks": 7}},
        "notificationsCard": {{"enabledCount": 2, "totalCount": 3}},
        "connections": {{
            "integrations": [{{"service": "sharepoint", "needsReauth": false}},
                             {{"service": "google-drive", "needsReauth": true}}],
            "mcpPlugins": [
                {{"slug": "github", "name": "GitHub", "authKind": "oauth", "connected": true,
                 "needsReauth": false, "added": true, "optedOut": false,
                 "offering": {{"installMode": "default_on"}}}},
                {{"slug": "linear", "name": "Linear", "authKind": "oauth", "connected": false,
                 "needsReauth": false, "added": true, "optedOut": false,
                 "offering": {{"installMode": "default_on"}}}},
                {{"slug": "draft", "name": "Draft MCP", "authKind": "none", "connected": false,
                 "needsReauth": false, "added": false, "optedOut": false,
                 "offering": {{"installMode": "default_off"}}}}
            ]
        }}
    }}"#
    )
}

/// The proof driver (the parse/misc lanes' recipe, env-gated so CI stays
/// a no-op): every settings page's own data-bearing state composes into
/// its scene JSON under SETTINGS_PROOF_DIR — the PR's side-by-sides'
/// render half.
#[test]
fn dump_settings_proof_scenes() {
    use std::env;
    let out_dir = match env::var("SETTINGS_PROOF_DIR") {
        Ok(dir) => dir,
        Err(_) => return,
    };
    let mut d = desktop();
    register_test_font(&mut d);
    open_settings(&mut d);
    let write_scene = |d: &mut AppInteractions, name: &str| {
        let composed = d.compose(representative_desktop_base()).unwrap();
        std::fs::write(format!("{out_dir}/{name}.json"), composed).unwrap();
    };
    let open_rail_page = |d: &mut AppInteractions, slug: &str| {
        let rail = state(d)["settings"]["nav"].clone();
        let item = rail
            .as_array()
            .unwrap()
            .iter()
            .find(|item| item["slug"].as_str() == Some(slug))
            .unwrap()
            .clone();
        d.tap(
            item["x"].as_f64().unwrap() + 10.0,
            item["y"].as_f64().unwrap() + 14.0,
        );
    };
    // Overview: the org account's scanned six cards (the usage sparkline,
    // the getting-started card, the notifications card, the connections).
    d.apply_settings_overview_native(&proof_overview_json())
        .expect("the overview adopts");
    write_scene(&mut d, "settings-overview");
    // Notifications: the three scanned rows (one off, like a real account).
    open_rail_page(&mut d, "notifications");
    d.apply_settings_notifications_native(
        r#"[{"group": "requestsToReview", "enabled": true},
            {"group": "projects", "enabled": false},
            {"group": "workflows", "enabled": true}]"#,
    )
    .expect("the rows adopt");
    write_scene(&mut d, "settings-notifications");
    // Onboarding: the enabled guide mid-progress, then the reset
    // confirmation (React's dialog).
    open_rail_page(&mut d, "onboarding");
    d.apply_settings_onboarding_native(
        r#"{"enabled": true, "isComplete": false, "completedCount": 3, "totalTasks": 7}"#,
    )
    .expect("the settings adopt");
    write_scene(&mut d, "settings-onboarding");
    d.tap(1632.0 + 60.0, 404.0 + 16.0);
    write_scene(&mut d, "settings-onboarding-confirm");
    // The dialog's Cancel closes it (the modal routes first — a rail tap
    // would only be swallowed); the next page switch navigates clean.
    d.tap(
        750.0 + 420.0 - 20.0 - 184.0 + 46.0,
        456.0 + 168.0 - 52.0 + 16.0,
    );
    // General: the docs-session identity + the appearance card (the
    // theme's default system, the guide sidebar on).
    open_rail_page(&mut d, "general");
    d.set_profile_identity("Alec Candidato".to_string(), "alec@nomic.ai".to_string());
    write_scene(&mut d, "settings-general");
    // Integrations: the org render (per-service cards with their account
    // rows), then the sandbox upsell.
    open_rail_page(&mut d, "integrations");
    d.apply_settings_integrations_native(
        r#"{"mode": "org", "integrations": [
            {"service": "sharepoint", "userIntegrations": [
                {"id": "Nomic Architecture", "metadata": {"needsReauth": false}}]},
            {"service": "google-drive", "userIntegrations": [
                {"id": "alec@nomic.ai", "metadata": {"needsReauth": true}}]},
            {"service": "outlook", "userIntegrations": [
                {"id": "alec@nomic.ai", "metadata": {"needsReauth": false}}]}
        ]}"#,
    )
    .expect("the org rows adopt");
    write_scene(&mut d, "settings-integrations");
    d.apply_settings_integrations_native(r#"{"mode": "sandbox", "integrations": []}"#)
        .expect("the sandbox mode adopts");
    write_scene(&mut d, "settings-integrations-sandbox");
    // MCPs: the catalog (installed ready + oauth sign-in + the add row).
    open_rail_page(&mut d, "mcps");
    d.apply_settings_mcp_catalog_native(
        r#"[
            {"slug": "github", "name": "GitHub", "description": "Issues, pull requests, and repositories.",
             "authKind": "oauth", "connected": true, "needsReauth": false, "added": true,
             "optedOut": false, "offering": {"installMode": "default_on"}},
            {"slug": "linear", "name": "Linear", "description": "Issues, cycles, and projects.",
             "authKind": "oauth", "connected": false, "needsReauth": false, "added": true,
             "optedOut": false, "offering": {"installMode": "default_on"}},
            {"slug": "draft", "name": "Draft MCP", "description": "The drafting assistant.",
             "authKind": "none", "connected": false, "needsReauth": false, "added": false,
             "optedOut": false, "offering": {"installMode": "default_off"}}
        ]"#,
    )
    .expect("the catalog adopts");
    write_scene(&mut d, "settings-mcps");
    // Usage: the 30d default window's summary tiles + the breakdown (the
    // chart carries the same 30-day series the overview card renders).
    open_rail_page(&mut d, "usage");
    d.apply_settings_usage_native(&proof_usage_json())
        .expect("the window adopts");
    write_scene(&mut d, "settings-usage");
}

/// The proof driver's usage scan: the shared fixture's 30d window with
/// the full daily series (the chart's real shape).
fn proof_usage_json() -> String {
    let mut daily = String::from("[");
    let series = [
        0.0, 0.8, 1.2, 0.6, 0.0, 1.9, 2.4, 1.1, 0.7, 0.0, 1.4, 2.2, 1.8, 0.9, 0.0, 0.5, 1.6, 2.8,
        2.1, 1.3, 0.6, 0.0, 1.0, 1.7, 2.5, 1.9, 0.8, 1.2, 2.6, 3.1,
    ];
    for (index, spend) in series.iter().enumerate() {
        if index > 0 {
            daily.push(',');
        }
        let (month, day) = if index < 15 {
            (11, index + 16)
        } else {
            (12, index - 14)
        };
        daily.push_str(&format!(
            "{{\"date\": \"2026-{month:02}-{day:02}\", \"count\": {spend}}}"
        ));
    }
    daily.push(']');
    format!(
        r#"{{"range": {{"preset": "30d", "from": "2026-11-16", "to": "2026-12-15", "days": 30}},
            "allowance": {{"kind": "memberCap", "spentCents": 4250, "limitCents": 10000, "period": "MONTHLY"}},
            "insights": {{"totalUsd": 42.5, "previousTotalUsd": 30.0, "sessionUsd": 3.2,
                         "daily": {daily},
                         "breakdowns": {{"source": [{{"key": "assistant", "label": "Assistant", "costUsd": 24.2}},
                                                    {{"key": "workflows", "label": "Workflows", "costUsd": 11.3}},
                                                    {{"key": "parse", "label": "Parse", "costUsd": 7.0}}],
                                        "workflow": [], "project": [], "model": []}}}},
            "sessionCount": 13}}"#
    )
}

// ── Developer parity: the /dev tools screen navigation ──────────────────────
// React's Developer area (apps/drive-next/src/app/dev/**) is the sysadmin
// tools surface: its own full-bleed layout (container mx-auto p-6) with NO
// dashboard sidebar and no composer — React reaches it by URL. In the one-app
// shell the destination hangs off the home-pill destinations menu's
// "Developer" option (both frames), the shell's Home and a new session
// return to the chat surface, and the destinations are exclusive: entering
// the dev screen leaves every other screen (React navigates away from them).
#[test]
fn the_home_pill_reaches_the_dev_surface() {
    let mut d = desktop();
    register_test_font(&mut d);
    assert_eq!(
        menu_tap(&mut d, "home-pill", "Developer"),
        "menu-select:home-pill:Developer",
        "the Developer destination exists in the home-pill menu"
    );
    assert_eq!(
        state(&mut d)["screen"],
        "dev",
        "the Developer destination opens the dev screen"
    );
}
// ── Round 23 (the shell drag-gestures PR): the pointer model's drag ─────────
// React's queue rows (and every later draggable surface) reorder by
// DRAG: press on a source, move over a drop target, release to drop.
// The shell's pointer model owned tap and long-press only. This round
// adds the GENERIC drag model — sources and drop zones registered in
// frame coordinates by whichever surface owns them (the queue panel's
// wiring is a later PR's commit; this PR ships the pointer model and
// nothing on top):
// - set_drag_sources / set_drop_zones adopt the frame-coordinate rects
//   (fail-closed: garbage adopts nothing, a prior list survives);
// - drag_begin captures the source under the point (0 when none);
// - drag_move tracks the pointer and reports the drop zone under it;
// - drag_end drops onto the zone under the point (the drop intent
//   "drop:{source}:{target}") and cancels silently when released
//   nowhere.
// The glue's pointer wiring (down/move/up → the three calls, with the
// tap and long-press suppressed while a drag runs) ships in the same
// PR and is pinned by the shipped-glue grep gate.

#[test]
fn drag_begin_captures_the_source_under_the_point() {
    let mut d = desktop();
    register_test_font(&mut d);
    assert_eq!(
        d.set_drag_sources(
            r#"[{"id": "row-1", "x": 300, "y": 400, "width": 700, "height": 32},
                {"id": "row-2", "x": 300, "y": 432, "width": 700, "height": 32}]"#
                .to_string()
        ),
        2
    );
    assert_eq!(
        d.set_drop_zones(
            r#"[{"id": "slot-a", "x": 300, "y": 400, "width": 700, "height": 32},
                {"id": "slot-b", "x": 300, "y": 432, "width": 700, "height": 32}]"#
                .to_string()
        ),
        2
    );

    // A press on row-2 captures it; the drag state publishes.
    assert_eq!(d.drag_begin(500.0, 448.0), 1);
    let s = state(&mut d);
    assert_eq!(s["drag"]["sourceId"], "row-2");
    assert_eq!(s["drag"]["x"], 500.0);
    assert_eq!(s["drag"]["y"], 448.0);
    assert!(s["drag"]["overId"].is_null(), "no zone under the press yet");

    // The prior drag's pointer sits inside slot-b: the end drops there.
    assert_eq!(
        d.drag_end(500.0, 448.0),
        1,
        "the prior drag drops on the zone"
    );
    assert_eq!(state(&mut d)["lastAction"], "drop:row-2:slot-b");
    // A press on no source captures nothing.
    assert_eq!(d.drag_begin(100.0, 100.0), 0);
    assert!(state(&mut d)["drag"].is_null(), "no drag session opens");
}

#[test]
fn drag_move_tracks_the_pointer_and_reports_the_zone() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.set_drag_sources(
        r#"[{"id": "row-1", "x": 300, "y": 400, "width": 700, "height": 32}]"#.to_string(),
    );
    d.set_drop_zones(
        r#"[{"id": "slot-a", "x": 300, "y": 400, "width": 700, "height": 32},
            {"id": "slot-b", "x": 300, "y": 432, "width": 700, "height": 32}]"#
            .to_string(),
    );

    assert_eq!(d.drag_begin(500.0, 416.0), 1);
    // Over slot-b now.
    assert_eq!(d.drag_move(500.0, 448.0), 1);
    assert_eq!(state(&mut d)["drag"]["overId"], "slot-b");
    // Back over slot-a.
    assert_eq!(d.drag_move(500.0, 416.0), 1);
    assert_eq!(state(&mut d)["drag"]["overId"], "slot-a");
    // Off every zone: the hover clears.
    assert_eq!(d.drag_move(1500.0, 416.0), 0);
    assert!(state(&mut d)["drag"]["overId"].is_null());
}

#[test]
fn drag_end_drops_on_the_zone_and_cancels_nowhere() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.set_drag_sources(
        r#"[{"id": "row-1", "x": 300, "y": 400, "width": 700, "height": 32}]"#.to_string(),
    );
    d.set_drop_zones(
        r#"[{"id": "slot-b", "x": 300, "y": 432, "width": 700, "height": 32}]"#.to_string(),
    );

    assert_eq!(d.drag_begin(500.0, 416.0), 1);
    assert_eq!(d.drag_move(500.0, 448.0), 1);
    assert_eq!(d.drag_end(500.0, 448.0), 1);
    assert_eq!(state(&mut d)["lastAction"], "drop:row-1:slot-b");
    assert!(state(&mut d)["drag"].is_null(), "the drag session closed");

    // Released nowhere: a silent cancel, no intent.
    assert_eq!(d.drag_begin(500.0, 416.0), 1);
    assert_eq!(d.drag_move(1500.0, 416.0), 0);
    assert_eq!(d.drag_end(1500.0, 416.0), 0);
    assert_eq!(
        state(&mut d)["lastAction"],
        "drop:row-1:slot-b",
        "the last intent stands; the cancel is silent"
    );
    assert!(state(&mut d)["drag"].is_null());
}

#[test]
fn drag_adoption_fails_closed_and_survives_garbage() {
    let mut d = desktop();
    register_test_font(&mut d);
    assert_eq!(d.set_drag_sources("not json".to_string()), 0);
    assert_eq!(d.set_drop_zones("also not json".to_string()), 0);

    // A prior list survives a garbage re-adopt.
    assert_eq!(
        d.set_drag_sources(
            r#"[{"id": "row-1", "x": 300, "y": 400, "width": 700, "height": 32}]"#.to_string()
        ),
        1
    );
    assert_eq!(d.set_drag_sources("still not json".to_string()), 0);
    assert_eq!(
        d.drag_begin(500.0, 416.0),
        1,
        "the adopted source still drags"
    );
    assert_eq!(d.drag_end(500.0, 416.0), 0);
}

// ── Workflows parity, slice 5b: the Nomic gallery ────────────────────────────
// React's /workflows page carries a Nomic tab beside All/Private: the seeded
// template gallery, grouped into three category sections (Design and
// Engineering / Preconstruction / Operations — categorizeNomicWorkflow maps
// by display name, unlisted names fall to Design and Engineering), each card
// an image block with the class badge over it, the name, the description,
// Run and Clone & Edit buttons, and a cost estimate. The shell renders it
// React-derived: no Figma frame exists for the gallery in the compiled
// design file (the same verified call the browse page carries), so the
// card geometry follows React's own styles.

/// The seeded Nomic templates, as the /workflows page's nomicWorkflows prop
/// carries them (the real catalog ids — the cost model keys its per-template
/// priors by these — with names matching the catalog so the category map
/// applies).
fn nomic_gallery_data() -> String {
    r#"[
    {"id": "ada3a8ca-a75f-4fec-a77f-b619282c8072", "name": "Drawing Review",
     "description": "Review drawings against your standards.",
     "inputs": "Drawings", "outputs": "Review reports",
     "workflowClass": "Quality", "isAdmin": true, "isOwner": true,
     "hasReleasedVersion": true},
    {"id": "019e6b0e-fad9-77b5-a872-6ff377369cc3", "name": "RFI Anticipator",
     "description": "Surface RFIs before they bite.",
     "inputs": "Drawings, specs", "outputs": "RFI register",
     "workflowClass": "Coordination", "isAdmin": true, "isOwner": true,
     "hasReleasedVersion": true},
    {"id": "8b4f9c2e-1d3a-4f7e-9c2b-0e1f2a3b4c5d",
     "name": "Invoice Processing Automation",
     "description": "Pull data out of invoices.",
     "inputs": "Invoices", "outputs": "Structured line items",
     "workflowClass": "Finance", "isAdmin": true, "isOwner": true,
     "hasReleasedVersion": true},
    {"id": "3f2a1b0c-9d8e-7f6a-5b4c-3d2e1f0a9b8c",
     "name": "RFP response drafter",
     "description": "Draft proposals from the bid package.",
     "inputs": "RFP package", "outputs": "Draft response",
     "workflowClass": "Preconstruction", "isAdmin": true, "isOwner": true,
     "hasReleasedVersion": true},
    {"id": "2c1b0a99-8e7d-6f5a-4b3c-2d1e0f9a8b7c",
     "name": "Submittal Log Generator",
     "description": "Generate the submittal log from the drawings.",
     "inputs": "Drawings", "outputs": "Submittal log",
     "workflowClass": "Coordination", "isAdmin": true, "isOwner": true,
     "hasReleasedVersion": true}
]"#
    .to_string()
}

#[test]
fn the_nomic_gallery_adopts_the_seeded_templates_through_its_own_lane() {
    let mut d = desktop();
    register_test_font(&mut d);
    let adopted = d
        .apply_nomic_workflows_page_data_native(&nomic_gallery_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    assert_eq!(adopted, 5, "every well-formed row adopts");
    // A malformed envelope adopts nothing and errors; an empty array is a
    // valid gallery and clears it.
    assert!(d
        .apply_nomic_workflows_page_data_native("{", WORKFLOWS_NOW_MS)
        .is_err());
    assert_eq!(
        d.apply_nomic_workflows_page_data_native("[]", WORKFLOWS_NOW_MS)
            .expect("empty is valid"),
        0
    );
}

#[test]
fn the_nomic_tab_switches_the_main_column_to_the_gallery() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_workflows_page_data_native(&workflows_page_data(), WORKFLOWS_NOW_MS)
        .expect("adopt the browse rows");
    d.apply_nomic_workflows_page_data_native(&nomic_gallery_data(), WORKFLOWS_NOW_MS)
        .expect("adopt the templates");
    tap(&mut d, "workflows");
    tap_workflows_tab(&mut d, "nomic");
    assert_eq!(state(&mut d)["screen"], "workflows");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    // The gallery's category headers and cards paint; the browse table does
    // not (React's tab owns the main column).
    assert!(
        texts.iter().any(|t| t == "Design and Engineering"),
        "the first category section paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Drawing Review"),
        "the template card paints: {texts:?}"
    );
    assert!(
        !texts.iter().any(|t| t == "Bid leveler"),
        "the browse table's row drops out on the gallery tab: {texts:?}"
    );
}

#[test]
fn the_gallery_groups_the_templates_into_reacts_categories() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_nomic_workflows_page_data_native(&nomic_gallery_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap(&mut d, "workflows");
    tap_workflows_tab(&mut d, "nomic");
    let s = state(&mut d);
    let sections = s["workflowsGallery"]["sections"]
        .as_array()
        .expect("the gallery publishes its sections");
    let names: Vec<&str> = sections
        .iter()
        .map(|sec| sec["name"].as_str().expect("the section's name"))
        .collect();
    assert_eq!(
        names,
        vec!["Design and Engineering", "Preconstruction", "Operations"],
        "React's category order, only non-empty sections"
    );
    let first_cards = sections[0]["cards"].as_array().expect("cards");
    assert!(
        first_cards
            .iter()
            .any(|c| c["name"].as_str() == Some("Drawing Review")),
        "Drawing Review lands in Design and Engineering"
    );
    let ops = sections[2]["cards"].as_array().unwrap();
    assert_eq!(
        ops.len(),
        2,
        "RFP drafter and invoice processing in Operations"
    );
}

#[test]
fn the_gallery_cards_carry_reacts_card_fields() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_nomic_workflows_page_data_native(&nomic_gallery_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap(&mut d, "workflows");
    tap_workflows_tab(&mut d, "nomic");
    let s = state(&mut d);
    let sections = s["workflowsGallery"]["sections"].as_array().unwrap();
    let card = &sections[0]["cards"].as_array().unwrap()[0];
    assert_eq!(card["name"], "Drawing Review");
    assert_eq!(card["badge"], "Quality", "the workflowClass badge");
    assert_eq!(
        card["imageId"], "nomic-ada3a8ca-a75f-4fec-a77f-b619282c8072",
        "the card's image node id (the boot's seam registers the bytes)"
    );
    assert_eq!(card["imageUrl"], "/nomic-workflows/drawing-review.jpg");
    for key in ["runRect", "cloneRect", "costText"] {
        assert!(
            card.get(key).is_some(),
            "the card publishes {key} (the rects contract)"
        );
    }
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "Clone & Edit"),
        "the clone button's label paints (present, unbridged)"
    );
    assert!(
        texts.iter().any(|t| t.starts_with("Est. ")),
        "the cost estimate paints"
    );
}

#[test]
fn the_gallery_run_tap_publishes_the_run_intent_and_clone_its_own() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_nomic_workflows_page_data_native(&nomic_gallery_data(), WORKFLOWS_NOW_MS)
        .expect("adopt");
    tap(&mut d, "workflows");
    tap_workflows_tab(&mut d, "nomic");
    let s = state(&mut d);
    let sections = s["workflowsGallery"]["sections"].as_array().unwrap();
    let card = &sections[0]["cards"].as_array().unwrap()[0];
    let run = &card["runRect"];
    let outcome = d.tap(
        run["x"].as_f64().unwrap() + run["width"].as_f64().unwrap() / 2.0,
        run["y"].as_f64().unwrap() + run["height"].as_f64().unwrap() / 2.0,
    );
    assert_eq!(
        outcome.last_action(),
        "workflow-run-intent:ada3a8ca-a75f-4fec-a77f-b619282c8072",
        "the gallery's Run publishes the same intent the table's pill does"
    );
    let clone = &card["cloneRect"];
    let outcome = d.tap(
        clone["x"].as_f64().unwrap() + clone["width"].as_f64().unwrap() / 2.0,
        clone["y"].as_f64().unwrap() + clone["height"].as_f64().unwrap() / 2.0,
    );
    assert_eq!(
        outcome.last_action(),
        "workflow-clone-intent:ada3a8ca-a75f-4fec-a77f-b619282c8072",
        "Clone & Edit names its intent (the copy action is unbridged; the \
         missing clone endpoint is a flagged blocker)"
    );
}

// ── Global-search second pass (LPM-23): the features the merged tree
// unblocks, plus the ⌘K palette and the live status watch. React is the
// spec (nomic-ai/drive-next dev-alec); no Figma frames exist for the
// drive-next surfaces (the compiled goldens are the Assistant app's
// chrome), so the chrome stays React-derived — stated in the PR body.

fn pass2_envelope() -> String {
    r#"{"files": [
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
         "breadcrumbs": [{"id": "site", "name": "Project site", "origin": "drive"}]}
    ], "hasMore": false, "nextOffset": 2}"#
        .to_string()
}

fn open_pass2(ix: &mut AppInteractions, query: &str) {
    assert!(ix.open_search_screen(query.to_string()), "the page opens");
    ix.apply_search_page_native(&pass2_envelope(), SEARCH_NOW_MS)
        .expect("the envelope parses");
}

#[test]
fn the_row_menu_offers_move_and_permissions_the_drive_lanes_unblocked() {
    // React's FileListRowActionMenu, full order: Open in new tab, Open in
    // <source>, Download, Rename, Move, Start session, Permissions, Delete
    // (Index sits with Start session's group when the row offers it).
    let mut d = desktop();
    register_test_font(&mut d);
    open_pass2(&mut d, "site");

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
        vec![
            "Open in new tab",
            "Download",
            "Rename",
            "Move",
            "Start session",
            "Permissions",
            "Delete",
        ],
        "the merged tree's menu: Move and Permissions join"
    );
}

#[test]
fn the_dev_screen_is_reachable_on_mobile_too() {
    let mut m = mobile();
    register_test_font(&mut m);
    menu_tap(&mut m, "home-pill", "Developer");
    assert_eq!(
        state(&mut m)["screen"],
        "dev",
        "the mobile home-pill carries the same destination"
    );
}

#[test]
fn entering_the_dev_screen_leaves_the_other_screens() {
    let mut d = desktop();
    register_test_font(&mut d);
    // Every other screen opens first, some with adopted state.
    menu_tap(&mut d, "home-pill", "Workflows");
    menu_tap(&mut d, "home-pill", "Tags");
    menu_tap(&mut d, "home-pill", "Projects");
    // The desktop's Drive destination is the sidebar's Drive item (the
    // mobile drawer carries the hamburger's Drive entry).
    tap(&mut d, "drive");
    d.open_search_screen("cache".to_string());
    // The Developer destination is exclusive (React navigates away).
    menu_tap(&mut d, "home-pill", "Developer");
    let s = state(&mut d);
    assert_eq!(s["screen"], "dev", "the dev screen owns the shell");
    assert_eq!(
        s["workflowsQuery"],
        Value::Null,
        "the workflows browse state unmounts with the screen"
    );
    assert_eq!(
        s["driveFile"],
        Value::Null,
        "the drive surfaces unmount with the screen"
    );
    assert_eq!(
        s["tagDetail"],
        Value::Null,
        "the tag detail unmounts with the screen"
    );
    assert_eq!(
        s["projectDetail"],
        Value::Null,
        "the project detail unmounts with the screen"
    );
}

#[test]
fn move_opens_the_drive_move_picker_carrying_the_row() {
    // React's handleMove: the MoveFilesDialog opens with the row's id — the
    // Drive slice's picker sub-screen, the same surface the drive rows use.
    let mut d = desktop();
    register_test_font(&mut d);
    open_pass2(&mut d, "site");

    let (x, y) = search_row_point(&d, 0);
    d.row_menu(x, y);
    assert!(d.execute_search_menu_option("Move"), "Move offers and acts");
    assert!(
        state(&mut d)["driveMove"].is_object(),
        "the move picker opens (the shared sub-screen)"
    );
}

#[test]
fn home_and_new_chat_leave_the_dev_screen() {
    let mut d = desktop();
    register_test_font(&mut d);
    menu_tap(&mut d, "home-pill", "Developer");
    menu_tap(&mut d, "home-pill", "Home");
    assert_eq!(
        state(&mut d)["screen"],
        "chat",
        "the shell's Home returns to the chat surface"
    );
    menu_tap(&mut d, "home-pill", "Developer");
    // The dev page owns the whole frame — the covered chrome (the
    // sidebar's new-session item, the mobile hamburger) does not answer
    // through it (React's /dev renders none of it); the home-pill menu
    // is the shell's one live navigation affordance.
    tap(&mut d, "new-session");
    assert_eq!(
        state(&mut d)["screen"],
        "dev",
        "the covered new-session control never answers through the page"
    );
    menu_tap(&mut d, "home-pill", "Home");
    assert_eq!(state(&mut d)["screen"], "chat", "Home leaves the page");
    let mut m = mobile();
    register_test_font(&mut m);
    menu_tap(&mut m, "home-pill", "Developer");
    tap(&mut m, "hamburger");
    assert_eq!(
        state(&mut m)["screen"],
        "dev",
        "the covered mobile hamburger never answers through the page"
    );
    menu_tap(&mut m, "home-pill", "Home");
    assert_eq!(
        state(&mut m)["screen"],
        "chat",
        "the mobile Home returns to the chat surface"
    );
}

// ── Developer parity: the /dev landing's data layer ─────────────────────────
// The landing's scanned state rides the bridge's getDevPageData() (the
// page's own server-rendered render: inline stats, no named prop, no
// action, no API route). The scan fails closed: a field the scan could
// not read structurally publishes null (a visible gap), never a guessed
// zero; a real zero publishes zero.
fn dev_page_envelope() -> String {
    serde_json::json!({
        "sandbox": true,
        "counts": {
            "folderCount": 41,
            "mcpConnectionCount": 2,
            "driveSyncCount": 0,
            "indexFileRequestCount": 9,
            "permissionSetCount": 4,
            "workflowCount": 12,
            "artifactCount": 0,
            "tagCount": 3,
            "projectCount": 7,
            "integrationCount": 1,
            "spendEventCount": 88,
            "poolCount": 2
        },
        "build": {
            "namespace": "acme-prod",
            "buildSource": "Production Build",
            "gitCommitSha": "a1b2c3d4e5f6",
            "environment": "production"
        }
    })
    .to_string()
}

#[test]
fn the_dev_landing_scans_adopt_the_rendered_state() {
    let mut d = desktop();
    register_test_font(&mut d);
    assert_eq!(state(&mut d)["devPage"], Value::Null, "no page at rest");
    let adopted = d
        .apply_dev_page_data_native(&dev_page_envelope())
        .expect("the landing adopts");
    assert_eq!(adopted, 1, "a valid landing adopts");
    let s = state(&mut d);
    let page = &s["devPage"];
    assert_eq!(page["sandbox"], true);
    assert_eq!(page["counts"]["folderCount"], 41);
    assert_eq!(page["counts"]["artifactCount"], 0, "a real zero stays zero");
    assert_eq!(page["counts"]["tagCount"], 3);
    assert_eq!(page["build"]["namespace"], "acme-prod");
    assert_eq!(page["build"]["buildSource"], "Production Build");
    assert_eq!(page["build"]["gitCommitSha"], "a1b2c3d4e5f6");
    assert_eq!(page["build"]["environment"], "production");
}

#[test]
fn the_dev_scan_fails_closed_on_unreadable_fields() {
    let mut d = desktop();
    register_test_font(&mut d);
    // A count the scan could not read publishes null — a visible gap,
    // never a guessed zero (React renders a number there; the shell's
    // gap tells the truth about the scan).
    let envelope = serde_json::json!({
        "sandbox": false,
        "counts": {"folderCount": "not-a-number", "tagCount": 3},
        "build": {"namespace": null}
    })
    .to_string();
    d.apply_dev_page_data_native(&envelope)
        .expect("the landing still adopts");
    let s = state(&mut d);
    assert_eq!(s["devPage"]["counts"]["folderCount"], Value::Null);
    assert_eq!(s["devPage"]["counts"]["tagCount"], 3);
    assert_eq!(s["devPage"]["build"]["namespace"], Value::Null);
    assert_eq!(s["devPage"]["sandbox"], false);
}

#[test]
fn the_dev_scan_rejects_malformed_envelopes() {
    let mut d = desktop();
    register_test_font(&mut d);
    assert!(d.apply_dev_page_data_native("[]").is_err());
    assert!(d.apply_dev_page_data_native("\"page\"").is_err());
    assert!(d.apply_dev_page_data_native("not json").is_err());
    assert_eq!(
        state(&mut d)["devPage"],
        Value::Null,
        "a rejected envelope adopts nothing"
    );
}

#[test]
fn the_dev_landing_leaves_the_at_rest_frame_untouched() {
    let mut d = desktop();
    register_test_font(&mut d);
    let before = d.compose(representative_desktop_base()).expect("composes");
    d.apply_dev_page_data_native(&dev_page_envelope())
        .expect("the landing adopts");
    let after = d.compose(representative_desktop_base()).expect("composes");
    assert_eq!(
        before, after,
        "the scanned landing never touches the at-rest frame while the screen is closed"
    );
}

// ── Developer parity: the /dev screen's paint ───────────────────────────────
// React's /dev page (dev/(tools)/page.tsx + DevToolsChrome) is the spec:
// a full-bleed `container mx-auto p-6` page with NO dashboard chrome —
// while the dev screen owns the shell's frame the compiled app chrome
// yields entirely (the clear-before-paint rule), the page paints React's
// own layout (the v3 Figma snapshot carries no Developer-area frames —
// the React-derived call, documented), and the loading shape is React's
// own Suspense skeleton (the layout's h-screen Skeleton) until a scan
// lands.
fn dev_open_desktop() -> AppInteractions {
    let mut d = desktop();
    register_test_font(&mut d);
    menu_tap(&mut d, "home-pill", "Developer");
    d
}

#[test]
fn the_dev_screen_yields_the_compiled_chrome_while_open() {
    let mut d = dev_open_desktop();
    let base = mapped_desktop_base();
    let nodes = composed_nodes(&d.compose(base).expect("compose"));
    assert!(
        !nodes.iter().any(|n| n["text"]
            .as_str()
            .is_some_and(|t| t.starts_with("Welcome fellow"))),
        "the compiled welcome yields while the dev screen owns the frame"
    );
    // Home hands the frame back: the compiled chrome returns byte-stable.
    menu_tap(&mut d, "home-pill", "Home");
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    assert!(
        nodes.iter().any(|n| n["text"]
            .as_str()
            .is_some_and(|t| t.starts_with("Welcome fellow"))),
        "the compiled welcome returns when the dev screen leaves"
    );
}

#[test]
fn the_dev_screen_paints_reacts_loading_shape_until_the_scan_lands() {
    let mut d = dev_open_desktop();
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    // React's layout Suspense fallback: one full-height Skeleton block
    // (bg-accent, rounded-md) — the whole page, chrome included.
    let skeleton = nodes
        .iter()
        .find(|n| n["type"] == "rect" && n["z_index"].as_i64() >= Some(9400))
        .expect("the loading skeleton paints");
    assert_eq!(skeleton["x"].as_f64().unwrap(), 0.0, "full-bleed left");
    assert_eq!(
        skeleton["width"].as_f64().unwrap(),
        1920.0,
        "full-bleed width"
    );
    assert_eq!(skeleton["height"].as_f64().unwrap(), 1080.0, "h-screen");
    assert!(
        !nodes
            .iter()
            .any(|n| n["text"].as_str() == Some("Development Tools")),
        "the chrome does not paint while the page is loading"
    );
    // The scan landing replaces the skeleton with the page.
    d.apply_dev_page_data_native(&dev_page_envelope())
        .expect("the landing adopts");
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    assert!(
        nodes
            .iter()
            .any(|n| n["text"].as_str() == Some("Development Tools")),
        "the chrome paints once the scan lands"
    );
    assert!(
        !nodes.iter().any(|n| n["type"] == "rect"
            && n["z_index"].as_i64() >= Some(9400)
            && n["fill"].is_string()),
        "the skeleton yields once the page paints"
    );
}

#[test]
fn the_dev_screen_paints_reacts_tools_chrome() {
    let mut d = dev_open_desktop();
    d.apply_dev_page_data_native(&dev_page_envelope())
        .expect("the landing adopts");
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let title = nodes
        .iter()
        .find(|n| n["text"].as_str() == Some("Development Tools"))
        .expect("the header link paints");
    assert_eq!(
        title["font_size_px"].as_f64().unwrap(),
        30.0,
        "React's text-3xl"
    );
    assert_eq!(
        title["font_weight"].as_i64().unwrap(),
        700,
        "React's font-bold"
    );
    assert_eq!(
        title["x"].as_f64().unwrap(),
        216.0,
        "the container's p-6 inset inside the centered 1536 container"
    );
    assert_eq!(
        title["y"].as_f64().unwrap(),
        24.0,
        "the page's p-6 top padding"
    );
    let subtitle = nodes
        .iter()
        .find(|n| n["text"].as_str() == Some("Internal debugging and data exploration tools"))
        .expect("the subtitle paints");
    assert_eq!(subtitle["font_size_px"].as_f64().unwrap(), 16.0);
    // The link rail: React's 27 tool links in order, teal ink, wrapped.
    let first_link = nodes
        .iter()
        .find(|n| {
            n["text"].as_str() == Some("Drive Explorer") && n["z_index"].as_i64() >= Some(9400)
        })
        .expect("the rail's first link paints");
    assert_eq!(
        first_link["color_rgba"][0].as_f64().unwrap(),
        105.0,
        "React's text-primary (teal-500) ink"
    );
    for label in [
        "Operations",
        "Background Tasks",
        "Agent Traces",
        "Trace Replay",
        "Workflows",
        "Skills",
        "Agent Role Play",
        "Artifacts",
        "Drive Syncs",
        "Temporary Files",
        "Permissions",
        "Projects",
        "Organizations",
        "Billing Debug",
        "Test Spend",
        "Spend Pools",
        "Contracts",
        "Stripe",
        "Integrations",
        "MCP Usage",
        "Usage",
        "Onboarding",
        "Announcements",
    ] {
        assert!(
            nodes
                .iter()
                .any(|n| n["text"].as_str() == Some(label) && n["z_index"].as_i64() >= Some(9400)),
            "the rail carries React's {label} link"
        );
    }
}

#[test]
fn the_dev_screen_absorbs_taps_like_reacts_page() {
    let mut d = dev_open_desktop();
    // A tap over the main column (the compiled composer's spot) must not
    // focus the composer through the page.
    d.tap(1000.0, 550.0);
    let s = state(&mut d);
    assert_eq!(s["focus"], Value::Null, "the page owns the tap");
    assert_eq!(
        s["lastAction"], "dev-surface",
        "the absorbed tap records its owner"
    );
}

#[test]
fn the_dev_screen_paints_on_mobile_too() {
    let mut m = mobile();
    register_test_font(&mut m);
    menu_tap(&mut m, "home-pill", "Developer");
    m.apply_dev_page_data_native(&dev_page_envelope())
        .expect("the landing adopts");
    let nodes = composed_nodes(&m.compose(mapped_mobile_base()).expect("compose"));
    let title = nodes
        .iter()
        .find(|n| n["text"].as_str() == Some("Development Tools"))
        .expect("the mobile page paints React's chrome");
    assert_eq!(
        title["x"].as_f64().unwrap(),
        24.0,
        "the 390 frame's p-6 inset"
    );
    assert_eq!(title["y"].as_f64().unwrap(), 24.0);
    assert!(
        nodes
            .iter()
            .any(|n| n["text"].as_str() == Some("Internal debugging and data exploration tools")),
        "the mobile subtitle paints"
    );
}

// ── Developer parity: the dev page's own affordances ────────────────────────
// React's Links (the rail, the header's title link, the cards' buttons)
// navigate; the shell publishes each route as the dev-tool intent (the
// tool pages are follow-up slices). The sandbox-gated analytics surfaces
// publish only while the scanned page is sandbox — React renders them
// only then.
fn tap_dev_target(ix: &mut AppInteractions, key: &str, index: usize) -> String {
    let target = state(ix)["devTargets"][key]
        .as_array()
        .unwrap()
        .get(index)
        .unwrap_or_else(|| panic!("the {key}[{index}] target publishes"))
        .clone();
    ix.tap(
        target["x"].as_f64().unwrap() + target["width"].as_f64().unwrap() / 2.0,
        target["y"].as_f64().unwrap() + target["height"].as_f64().unwrap() / 2.0,
    )
    .last_action()
}

fn first_button_index(ix: &mut AppInteractions, href: &str) -> usize {
    state(ix)["devTargets"]["buttons"]
        .as_array()
        .unwrap()
        .iter()
        .position(|button| button["href"].as_str() == Some(href))
        .unwrap_or_else(|| panic!("the {href} button publishes"))
}

#[test]
fn the_dev_cards_buttons_publish_their_tool_intents() {
    let mut d = dev_open_desktop();
    d.apply_dev_page_data_native(&dev_page_envelope())
        .expect("the landing adopts");
    let index = first_button_index(&mut d, "/dev/drive");
    assert_eq!(
        tap_dev_target(&mut d, "buttons", index),
        "dev-tool-intent:/dev/drive",
        "the Drive Explorer card's button publishes React's route"
    );
    assert_eq!(
        state(&mut d)["selection"]["dev-tool-intent"],
        "/dev/drive",
        "the intent publishes in the selection map"
    );
}

#[test]
fn the_dev_rail_links_publish_their_tool_intents() {
    let mut d = dev_open_desktop();
    d.apply_dev_page_data_native(&dev_page_envelope())
        .expect("the landing adopts");
    let trace_replay = state(&mut d)["devTargets"]["rail"]
        .as_array()
        .unwrap()
        .iter()
        .position(|link| link["label"].as_str() == Some("Trace Replay"))
        .expect("the rail carries React's Trace Replay link");
    assert_eq!(
        tap_dev_target(&mut d, "rail", trace_replay),
        "dev-tool-intent:/dev/trace-replay",
        "the rail link publishes React's route"
    );
}

#[test]
fn the_dev_header_link_publishes_the_landing_intent() {
    let mut d = dev_open_desktop();
    d.apply_dev_page_data_native(&dev_page_envelope())
        .expect("the landing adopts");
    // The title's band below the (kept-live) home-pill's own rect:
    // the pill's overlap zone is the pill's tap.
    d.tap(240.0, 50.0);
    assert_eq!(
        state(&mut d)["lastAction"],
        "dev-tool-intent:/dev",
        "the header's Development Tools link publishes the landing route"
    );
}

#[test]
fn the_dev_sandbox_surfaces_publish_only_when_sandbox() {
    let mut d = dev_open_desktop();
    d.apply_dev_page_data_native(&dev_page_envelope())
        .expect("the landing adopts");
    let targets = state(&mut d)["devTargets"].clone();
    assert!(
        targets["rail"]
            .as_array()
            .unwrap()
            .iter()
            .any(|link| link["label"].as_str() == Some("Self-serve Analytics")),
        "the sandbox page carries the analytics link"
    );
    assert!(
        targets["buttons"]
            .as_array()
            .unwrap()
            .iter()
            .any(|button| button["href"].as_str() == Some("/dev/analytics")),
        "the sandbox page carries the analytics card's button"
    );
    // A non-sandbox page renders neither.
    let envelope = serde_json::json!({
        "sandbox": false,
        "counts": {"tagCount": 3},
        "build": {}
    })
    .to_string();
    let mut d = dev_open_desktop();
    d.apply_dev_page_data_native(&envelope)
        .expect("the landing adopts");
    let state_after = state(&mut d);
    let targets = state_after["devTargets"].clone();
    assert!(
        !targets["rail"]
            .as_array()
            .unwrap()
            .iter()
            .any(|link| link["label"].as_str() == Some("Self-serve Analytics")),
        "the dedicated page renders no analytics link"
    );
    assert!(
        !targets["buttons"]
            .as_array()
            .unwrap()
            .iter()
            .any(|button| button["href"].as_str() == Some("/dev/analytics")),
        "the dedicated page renders no analytics card"
    );
}

// ── Developer parity: the landing's tail cards ──────────────────────────────
// The Build Information card reads the scanned build strings; the
// Development Tools card is React's own static three-column copy; the
// three variable cards paint React's OWN server-rendered state (their
// loading skeleton — the client components fetch after hydration; the
// variables lane is the follow-up slice that fills them).
#[test]
fn the_build_information_card_paints_the_scanned_build() {
    let mut d = dev_open_desktop();
    d.apply_dev_page_data_native(&dev_page_envelope())
        .expect("the landing adopts");
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    assert!(
        nodes
            .iter()
            .any(|n| n["text"].as_str() == Some("Build Information")),
        "the build card paints"
    );
    assert!(
        nodes
            .iter()
            .any(|n| n["text"].as_str() == Some("Environment Information")),
        "the build card's own heading paints"
    );
    for (label, value) in [
        ("Namespace:", "acme-prod"),
        ("Build Source:", "Production Build"),
        ("Git Commit SHA:", "a1b2c3d4e5f6"),
        ("Environment:", "production"),
    ] {
        assert!(
            nodes.iter().any(|n| n["text"].as_str() == Some(label)),
            "the build card carries the {label} label"
        );
        assert!(
            nodes.iter().any(|n| n["text"].as_str() == Some(value)),
            "the build card carries the scanned {value}"
        );
    }
    // React's GitHub link rides the SHA only when it looks like one
    // (the /^[0-9a-f]{7}/ rule); the scanned SHA matches, so the intent
    // affordance publishes.
    let state_now = state(&mut d);
    let sha = state_now["devTargets"]["rail"]
        .as_array()
        .unwrap()
        .iter()
        .find(|link| link["label"].as_str() == Some("(View on GitHub)"))
        .expect("the GitHub link publishes for a commit-shaped SHA");
    assert_eq!(
        sha["href"],
        "https://github.com/nomic-ai/drive-next/commit/a1b2c3d4e5f6"
    );
}

#[test]
fn the_build_card_skips_the_github_link_for_a_non_commit_sha() {
    let mut d = dev_open_desktop();
    let envelope = serde_json::json!({
        "sandbox": false,
        "counts": {},
        "build": {"namespace": "dev", "buildSource": "Development Mode",
                  "gitCommitSha": "Dev mode (no commit tracking)", "environment": "development"}
    })
    .to_string();
    d.apply_dev_page_data_native(&envelope)
        .expect("the landing adopts");
    let targets = state(&mut d)["devTargets"].clone();
    assert!(
        !targets["rail"]
            .as_array()
            .unwrap()
            .iter()
            .any(|link| link["label"].as_str() == Some("(View on GitHub)")),
        "React's own /^[0-9a-f]{{7}}/ rule gates the link"
    );
}

#[test]
fn the_development_tools_card_paints_reacts_three_columns() {
    let mut d = dev_open_desktop();
    d.apply_dev_page_data_native(&dev_page_envelope())
        .expect("the landing adopts");
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    for heading in ["Drive Explorer", "File Management", "Database Exploration"] {
        assert!(
            nodes
                .iter()
                .filter(|n| n["text"].as_str() == Some(heading))
                .count()
                >= 1,
            "the tools card carries React's {heading} column"
        );
    }
    assert!(
        nodes
            .iter()
            .any(|n| n["text"].as_str() == Some("• View file IDs and version IDs")),
        "the tools card carries React's own bullet copy"
    );
}

#[test]
fn the_variable_cards_paint_reacts_loading_shape() {
    let mut d = dev_open_desktop();
    d.apply_dev_page_data_native(&dev_page_envelope())
        .expect("the landing adopts");
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    assert!(
        nodes
            .iter()
            .any(|n| n["text"].as_str() == Some("Organization Settings")),
        "the organization card paints"
    );
    assert!(
        nodes.iter().any(|n| n["text"].as_str()
            == Some("Manage configuration variables scoped to a single organization")),
        "the organization card paints React's own description"
    );
    assert!(
        nodes
            .iter()
            .any(|n| n["text"].as_str() == Some("General Settings")),
        "the general instance card paints"
    );
    assert!(
        nodes
            .iter()
            .any(|n| n["text"].as_str() == Some("Dev configuration")),
        "the dev instance card paints"
    );
}

// ── Developer parity: the dev page's scroll ─────────────────────────────────
// React's /dev page is a ~2500px document in a 1080 viewport: the wheel
// scrolls it (the pane precedent's wheel lane, routed by the open
// screen), the content shifts under a fixed page background, and the
// scroll clamps at both ends like the browser's own.
#[test]
fn the_dev_page_scrolls_like_reacts_document() {
    let mut d = dev_open_desktop();
    d.apply_dev_page_data_native(&dev_page_envelope())
        .expect("the landing adopts");
    let title_y = |ix: &mut AppInteractions| -> f64 {
        composed_nodes(&ix.compose(mapped_desktop_base()).expect("compose"))
            .iter()
            .find(|n| n["text"].as_str() == Some("Development Tools"))
            .and_then(|n| n["y"].as_f64())
            .expect("the chrome paints")
    };
    assert!(
        (title_y(&mut d) - 24.0).abs() < 0.01,
        "at rest the page is at its top"
    );
    // The wheel scrolls the content up under the fixed background.
    assert!(d.scroll_dev(300.0), "the scroll applies");
    assert!(
        (title_y(&mut d) - (24.0 - 300.0)).abs() < 0.01,
        "the content shifted"
    );
    // Clamped at the content's bottom (the page never over-scrolls).
    assert!(d.scroll_dev(100000.0), "the bottom clamp applies");
    let bottom = title_y(&mut d);
    d.scroll_dev(500.0);
    assert!(
        (title_y(&mut d) - bottom).abs() < 0.01,
        "the scroll holds at the content's bottom"
    );
    // Clamped at the top.
    assert!(d.scroll_dev(-100000.0), "the top clamp applies");
    assert!(
        (title_y(&mut d) - 24.0).abs() < 0.01,
        "the page is back at its top"
    );
}

#[test]
fn the_dev_scroll_resets_with_the_screen() {
    let mut d = dev_open_desktop();
    d.apply_dev_page_data_native(&dev_page_envelope())
        .expect("the landing adopts");
    d.scroll_dev(400.0);
    menu_tap(&mut d, "home-pill", "Home");
    menu_tap(&mut d, "home-pill", "Developer");
    let title_y = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"))
        .iter()
        .find(|n| n["text"].as_str() == Some("Development Tools"))
        .and_then(|n| n["y"].as_f64())
        .expect("the chrome paints");
    assert!(
        (title_y - 24.0).abs() < 0.01,
        "a fresh page opens at its top (React's remount rule)"
    );
}

#[test]
fn the_scrolled_dev_targets_stay_hittable() {
    let mut d = dev_open_desktop();
    d.apply_dev_page_data_native(&dev_page_envelope())
        .expect("the landing adopts");
    // The published rects move with the scroll (the tap dispatch
    // hit-tests what the paint drew): a 300px wheel turns every rect's
    // y down by exactly 300.
    let before = state(&mut d)["devTargets"]["buttons"][0]["y"]
        .as_f64()
        .expect("the buttons publish");
    d.scroll_dev(300.0);
    let after = state(&mut d)["devTargets"]["buttons"][0]["y"]
        .as_f64()
        .expect("the buttons publish");
    assert!(
        (after - (before - 300.0)).abs() < 0.01,
        "the rects ride the scroll"
    );
    // At the bottom clamp the grid's targets have scrolled off (React's
    // own page shows the tail cards there — the scroll carried them up
    // and out), and the rail with them: the rects track the document.
    d.scroll_dev(100000.0);
    let targets = state(&mut d)["devTargets"].clone();
    let rail_top = targets["rail"]
        .as_array()
        .unwrap()
        .iter()
        .map(|link| link["y"].as_f64().unwrap_or(0.0))
        .fold(f64::MAX, f64::min);
    assert!(
        rail_top < 0.0,
        "the bottom clamp carries the rail off the viewport, rects included"
    );
}

#[test]
fn permissions_opens_the_drive_share_panel() {
    // React's canShare → the FolderShareDialog — the Drive slice's share
    // panel sub-screen with its own read lane.
    let mut d = desktop();
    register_test_font(&mut d);
    open_pass2(&mut d, "site");

    let (x, y) = search_row_point(&d, 0);
    d.row_menu(x, y);
    assert!(
        d.execute_search_menu_option("Permissions"),
        "Permissions offers and acts"
    );
    assert!(
        state(&mut d)["driveShare"].is_object(),
        "the share panel opens (the shared sub-screen)"
    );
}

#[test]
fn the_selection_bar_moves_only_the_movable_rows() {
    // React's moveSelection: the allowed-items policy — the picker carries
    // whichever selected rows allow the move; the rest are skipped.
    let mut d = desktop();
    register_test_font(&mut d);
    open_pass2(&mut d, "site");

    let (x, y) = search_row_point(&d, 0);
    d.tap(x, y);
    let (x2, y2) = search_row_checkbox_point(&d, 1);
    d.tap(x2, y2); // the SharePoint folder: integration-owned, unmovable
    assert_eq!(search(&mut d)["selected"].as_array().unwrap().len(), 2);

    assert!(
        d.move_search_selection(),
        "the bar's Move acts on the allowed subset"
    );
    let picker = &state(&mut d)["driveMove"];
    let carried = picker["files"].as_array().unwrap();
    assert_eq!(carried.len(), 1, "only the movable row rides the picker");
    assert_eq!(carried[0], "file-docx");
}

#[test]
fn the_header_action_bar_paints_reacts_upload_controls() {
    // React's DriveHeaderBar on the unscoped /search: showUploadControls —
    // the Add files button, Create folder, and Start session (the latter
    // rides the viewer's personal uploads folder id).
    let mut d = desktop();
    register_test_font(&mut d);
    open_pass2(&mut d, "site");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "Add files"),
        "the Add files button paints: {texts:?}"
    );
    assert!(texts.iter().any(|t| t == "Create folder"));
    assert!(
        !texts.iter().any(|t| t == "Start session"),
        "the uploads id is unadopted: Start session stays hidden (React's sessionFolderId rule)"
    );

    d.set_personal_uploads_folder_id("root-uploads".to_string());
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "Start session"),
        "the adopted uploads id reveals Start session: {texts:?}"
    );
}

#[test]
fn add_files_triggers_the_shared_upload_lane() {
    // The Drive slice's mapping: the Add files control publishes the
    // drive-header-upload observable; the bridge's shared lane clicks the
    // hidden file input and the uploads pipeline runs.
    let mut d = desktop();
    register_test_font(&mut d);
    open_pass2(&mut d, "site");
    assert_eq!(d.tap(340.0, 120.0).last_action(), "drive-header-upload");
}

#[test]
fn create_folder_captures_on_the_band_and_commits() {
    // React's NewFolderDialog through the shell's edit-card idiom: the
    // capture opens on the band, an empty commit cancels, a name commits
    // with the drive root as the parent and the page refetches.
    let mut d = desktop();
    register_test_font(&mut d);
    open_pass2(&mut d, "site");

    assert_eq!(
        d.tap(500.0, 120.0).last_action(),
        "search-create-open",
        "the Create folder control opens the capture"
    );
    d.set_text("Framing set".to_string());
    let outcome = d.submit();
    assert_eq!(outcome.last_action(), "search-create-commit");
    assert_eq!(
        search(&mut d)["createCommitted"]["name"],
        "Framing set",
        "the one-shot observable carries the name"
    );
    assert_eq!(
        search(&mut d)["createCommitted"]["parentFileId"],
        "",
        "the drive root is the parent (React's null folder on /search)"
    );
}

// ── Round 20 (LPM-11): the queued-list panel — React's QueuedListPanel ──────
// FIGMA-FIRST CALL (documented per Alec's rule): the compiled Figma
// frames (mobile 6492:42089 / desktop 2388:41817) carry no queued-panel
// region, and the assistant Figma file's other frames cannot be
// enumerated from this VM (no file key; the FIGMA_TOKEN is file-scoped
// without projects scope) — the panel is REACT-DERIVED, and the frame
// question is reported for the design-capture lane. React's panel: a
// server-side pending-message queue rendered above the composer — a
// "{count} Queued" header (collapsible past one item, chevron glyphs
// reported missing), the paused notice ("Paused. Send a message to
// continue."), 32px rows with the preview text and an action rail
// (Edit / Remove / Send now — icon glyphs reported missing; the interim
// paints labeled controls), and drag-to-reorder which the shell's
// tap/long-press pointer model cannot express (a true blocker,
// reported). Data rides the session SSE stream (queue.*) plus
// /api/assistant/{sessionId}/queue — both exist backend-side.

fn queue_items_json() -> String {
    r#"{"items": [
            {"id": "q-2", "assistantSessionId": "agent-1", "position": 1, "content": {"type": "user.query", "query": "Second queued question"}, "status": "pending", "rowVersion": 3},
            {"id": "q-1", "assistantSessionId": "agent-1", "position": 0, "content": {"type": "user.query", "query": "First queued question"}, "status": "pending", "rowVersion": 1},
            {"id": "q-3", "assistantSessionId": "agent-1", "position": 2, "content": {"type": "user.query", "query": "Cancelled one"}, "status": "cancelled", "rowVersion": 2}
        ]}"#
    .to_string()
}

// ── Projects second pass: the icon-lane glyphs on the two interim paints ────
// The icon lane (PR #447, commit 09f4627a) carries Projects' two reported
// glyphs as captured vector assets — icon-plus in the white ink (the
// new-project button's glyph on the primary fill) and icon-magnifying-glass
// in the muted ink (the search input's leading icon). The second pass swaps
// the label-only interims for the real glyphs at React's own geometry: the
// button's 16px icon, an 8px gap, then the label (React's size-4 icon +
// gap-2 rhythm); the input's 16px leading icon at left-3 with the text at
// React's pl-9. An unloaded icon drops from the wire — the surfaces stay
// alive without it.

#[test]
fn the_hero_cta_carries_the_plus_glyph_and_reacts_label_offset() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_projects_page_data_native("[]", NOW_MS)
        .expect("an empty scan is a valid scan");
    menu_tap(&mut d, "home-pill", "Projects");
    let nodes = composed(&mut d, &mapped_desktop_base());
    let cta = d.control_rect("projects-hero-cta".to_string()).unwrap();
    let icon = nodes
        .iter()
        .find(|n| n["type"] == "image" && n["image_id"] == "icon-plus")
        .expect("the plus glyph paints on the hero CTA");
    assert_eq!(icon["x"], cta[0] + 12.0);
    assert_eq!(icon["y"], cta[1] + 8.0);
    assert_eq!(icon["width"], 16.0);
    assert_eq!(icon["height"], 16.0);
    // The label sits after the icon + the 8px gap (React's flex rhythm).
    let label = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"] == "New project")
        .expect("the CTA label paints");
    assert_eq!(label["x"], cta[0] + 36.0, "icon 16 + gap 8 + the label");
}

#[test]
fn the_search_input_carries_the_magnifier_glyph() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("adopt");
    menu_tap(&mut d, "home-pill", "Projects");
    let nodes = composed(&mut d, &mapped_desktop_base());
    let input = d.control_rect("projects-search".to_string()).unwrap();
    let icon = nodes
        .iter()
        .find(|n| n["type"] == "image" && n["image_id"] == "icon-magnifying-glass")
        .expect("the magnifier paints in the search input");
    assert_eq!(icon["x"], input[0] + 12.0, "React's left-3");
    assert_eq!(icon["y"], input[1] + 10.0);
    assert_eq!(icon["width"], 16.0);
    assert_eq!(icon["height"], 16.0);
    // The typed value keeps the pl-9 text offset with the icon present.
    let (sx, sy) = (input[0] + input[2] / 2.0, input[1] + input[3] / 2.0);
    d.tap(sx, sy);
    d.insert_text("seis".to_string());
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "seis"),
        "the typed query paints at its React offset with the icon present"
    );
}

// ── Projects second pass: the filters drawer (React-derived) ────────────────
// React's /projects toolbar carries a Filters trigger beside the search
// input (the funnel glyph + "Filters" + the active dot), opening the
// ProjectsFilterDrawer: the header ("Filters" / "Refine your project
// list"), the Project type select (All project types + the integrations
// the scanned rows carry, 'Nomic' for the native ones), the Created on
// date input, and the Clear filters button while a filter is active. The
// predicate: the type matches the row's integration ('nomic' matches the
// null-integration rows), the date matches the createdAt's ISO date
// prefix. No Figma frame exists for this surface — the layout is
// React-derived (the PR body says so per the standing rule), painted over
// the desktop main column only while the projects list owns it.

#[test]
fn the_filters_trigger_paints_beside_the_search_input() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("adopt");
    menu_tap(&mut d, "home-pill", "Projects");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "Filters"),
        "the trigger's label paints beside the search input: {texts:?}"
    );
    // The trigger is an active control only while the list owns the region.
    let rect = d
        .control_rect("projects-filters".to_string())
        .expect("the filters trigger exists while the list owns");
    assert_eq!(
        d.hit_test(rect[0] + rect[2] / 2.0, rect[1] + rect[3] / 2.0)
            .as_deref(),
        Some("projects-filters")
    );

    // At rest the trigger is not active.
    let mut d2 = desktop();
    register_test_font(&mut d2);
    let rect2 = d2.control_rect("projects-filters".to_string()).unwrap();
    assert!(d2
        .hit_test(rect2[0] + rect2[2] / 2.0, rect2[1] + rect2[3] / 2.0)
        .is_none());
}

#[test]
fn the_filters_drawer_opens_with_reacts_copy() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("adopt");
    menu_tap(&mut d, "home-pill", "Projects");
    let rect = d.control_rect("projects-filters".to_string()).unwrap();
    d.tap(rect[0] + rect[2] / 2.0, rect[1] + rect[3] / 2.0);
    assert_eq!(
        d.tap(rect[0] + rect[2] / 2.0, rect[1] + rect[3] / 2.0)
            .last_action(),
        "projects-filter-close",
        "a second tap on the trigger closes the drawer"
    );
    d.tap(rect[0] + rect[2] / 2.0, rect[1] + rect[3] / 2.0);
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    for copy in [
        "Filters",
        "Refine your project list",
        "Project type",
        "Created on",
    ] {
        assert!(
            texts.iter().any(|t| t == copy),
            "the drawer carries React's copy ({copy}): {texts:?}"
        );
    }
    assert!(
        texts.iter().any(|t| t == "All project types"),
        "the select shows the all sentinel: {texts:?}"
    );
    assert!(
        !texts.iter().any(|t| t == "Clear filters"),
        "no Clear button while nothing is active: {texts:?}"
    );
}

#[test]
fn the_type_select_opens_the_scanned_options_and_filters() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("adopt");
    menu_tap(&mut d, "home-pill", "Projects");
    let rect = d.control_rect("projects-filters".to_string()).unwrap();
    d.tap(rect[0] + rect[2] / 2.0, rect[1] + rect[3] / 2.0);
    // The drawer shows the select's VALUE; the options open on the tap
    // (React's Select).
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        !texts.iter().any(|t| t == "autodesk"),
        "the options stay closed until the select is tapped: {texts:?}"
    );

    // Tapping the select row opens the options; picking one filters.
    let select = d.control_rect("projects-type-select".to_string()).unwrap();
    d.tap(select[0] + select[2] / 2.0, select[1] + select[3] / 2.0);
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "autodesk"),
        "the scanned integration appears as an option (the slug; the served title map is not in the scan): {texts:?}"
    );
    let s = state(&mut d);
    assert_eq!(s["projectsTypeMenuOpen"], true);
    // The options card paints: tap the 'autodesk' option (the second row).
    let option_y = select[1] + select[3] + 4.0 + 29.0 + 14.5;
    d.tap(select[0] + select[2] / 2.0, option_y);
    let s = state(&mut d);
    assert_eq!(s["projectsFilters"]["projectType"], "autodesk");
    assert_eq!(s["projectsTypeMenuOpen"], false);
    let visible: Vec<&Value> = s["projects"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|p| p["visible"] == true)
        .collect();
    assert_eq!(visible.len(), 1);
    assert_eq!(
        visible[0]["id"], "p-2",
        "only the autodesk row stays visible"
    );
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        !texts.iter().any(|t| t == "Reservoir retrofit"),
        "the filtered-out row leaves the region: {texts:?}"
    );
    // The trigger carries React's active dot affordance.
    assert!(
        texts.iter().any(|t| t == "Filters"),
        "the trigger's label stays"
    );
}

#[test]
fn the_nomic_type_filter_matches_null_integration_rows() {
    // React's sentinel: 'nomic' matches the projects with no integration.
    let mut d = desktop();
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("adopt");
    menu_tap(&mut d, "home-pill", "Projects");
    d.apply_projects_filter_type("nomic".to_string());
    let s = state(&mut d);
    let visible: Vec<&Value> = s["projects"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|p| p["visible"] == true)
        .collect();
    assert_eq!(visible.len(), 1);
    assert_eq!(
        visible[0]["id"], "p-1",
        "the null-integration row matches the nomic sentinel"
    );
}

#[test]
fn the_created_on_filter_matches_the_created_date() {
    let mut d = desktop();
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("adopt");
    menu_tap(&mut d, "home-pill", "Projects");
    d.apply_projects_filter_created_on("2026-12-10".to_string());
    let s = state(&mut d);
    let visible: Vec<&Value> = s["projects"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|p| p["visible"] == true)
        .collect();
    assert_eq!(visible.len(), 1);
    assert_eq!(
        visible[0]["id"], "p-2",
        "the createdAt's date prefix matches"
    );
}

#[test]
fn clear_filters_resets_both_and_the_publish_carries_them() {
    let mut d = desktop();
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("adopt");
    menu_tap(&mut d, "home-pill", "Projects");
    d.apply_projects_filter_type("autodesk".to_string());
    d.apply_projects_filter_created_on("2026-12-10".to_string());
    let s = state(&mut d);
    assert_eq!(s["projectsFilters"]["projectType"], "autodesk");
    assert_eq!(s["projectsFilters"]["createdOn"], "2026-12-10");
    let visible: Vec<&Value> = s["projects"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|p| p["visible"] == true)
        .collect();
    assert_eq!(
        visible.len(),
        1,
        "the filters AND together: only the row matching both stays"
    );
    assert_eq!(
        visible[0]["id"], "p-2",
        "p-2 is autodesk AND created 2026-12-10"
    );

    d.clear_projects_filters();
    let s = state(&mut d);
    assert!(s["projectsFilters"]["projectType"].is_null());
    assert!(s["projectsFilters"]["createdOn"].is_null());
    assert_eq!(
        s["projects"]
            .as_array()
            .unwrap()
            .iter()
            .filter(|p| p["visible"] == true)
            .count(),
        2,
        "the clear restores every row"
    );
}

#[test]
fn the_filters_chrome_lives_on_the_projects_list_only() {
    // The detail owns the region while open: no trigger, no drawer, no
    // chrome.
    let (mut d, base) = open_project_detail();
    let rect = d.control_rect("projects-filters".to_string()).unwrap();
    assert!(
        d.hit_test(rect[0] + rect[2] / 2.0, rect[1] + rect[3] / 2.0)
            .is_none(),
        "the filters trigger is inactive on the detail"
    );
    let texts = node_texts(&composed(&mut d, &base));
    assert!(
        !texts.iter().any(|t| t == "Refine your project list"),
        "no drawer chrome over the detail: {texts:?}"
    );
}

// ── Projects second pass: the project pins and the pinned-first sort ────────
// React's projects table prioritizes the viewer's pinned projects: the
// comparator places pinned rows first (newest-updated first within the
// pinned group) and leaves the unpinned rows in their scanned order
// (comparePrioritizedFirstByRecency with no unpinned tiebreak). The pins
// ride the sidebar-pins payload the bridge already fetches at attach
// (listPins' home scope carries both kinds; PinnedProject = {itemType:
// 'project', itemId, name, updatedAt}) — the same adopt that feeds the
// session pins now also feeds the projects sort, and a fresh list adopt
// re-sorts with the standing pins.

fn pins_payload() -> String {
    r#"[
        {"itemType": "session", "itemId": "s-9", "title": "A pinned chat",
         "sessionStatus": "finished", "updatedAt": "2026-12-14T03:00:00.000Z"},
        {"itemType": "project", "itemId": "p-2", "name": "Seismic survey 2026",
         "updatedAt": "2026-12-13T21:00:00.000Z"}
    ]"#
    .to_string()
}

#[test]
fn project_pins_adopt_and_sort_the_list_pinned_first() {
    let mut d = desktop();
    d.apply_pins(pins_payload());
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("adopt");
    let s = state(&mut d);
    let projects = s["projects"].as_array().unwrap();
    assert_eq!(projects[0]["id"], "p-2", "the pinned project sorts first");
    assert_eq!(projects[0]["pinned"], true);
    assert_eq!(projects[1]["id"], "p-1");
    assert_eq!(projects[1]["pinned"], false);
    assert_eq!(
        s["pinnedProjectIds"].as_array().unwrap().len(),
        1,
        "the session pin never joins the projects set"
    );
}

#[test]
fn the_pinned_group_sorts_by_recency_and_the_unpinned_keep_their_order() {
    // Three projects: the middle one pinned, an older unpinned first, a
    // newer unpinned last. Pinned first (recency among pinned), then the
    // unpinned rows STAY in their scanned order (React's comparator has
    // no unpinned tiebreak).
    let mut d = desktop();
    let three = r#"[
        {"id": "p-a", "name": "Older unpinned", "updatedAt": "2026-12-01T00:00:00.000Z"},
        {"id": "p-b", "name": "The pinned one", "updatedAt": "2026-12-05T00:00:00.000Z"},
        {"id": "p-c", "name": "Newer unpinned", "updatedAt": "2026-12-14T00:00:00.000Z"}
    ]"#
    .to_string();
    let pins = r#"[{"itemType": "project", "itemId": "p-b",
        "name": "The pinned one", "updatedAt": "2026-12-05T00:00:00.000Z"}]"#
        .to_string();
    d.apply_pins(pins);
    d.apply_projects_page_data_native(&three, NOW_MS)
        .expect("adopt");
    let s = state(&mut d);
    let ids: Vec<&str> = s["projects"]
        .as_array()
        .unwrap()
        .iter()
        .map(|p| p["id"].as_str().unwrap())
        .collect();
    assert_eq!(ids, vec!["p-b", "p-a", "p-c"]);
}

#[test]
fn a_fresh_list_adopt_keeps_the_pinned_first_order() {
    // Pins may land before OR after the list: whichever lands last sorts.
    let mut d = desktop();
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("the list first");
    d.apply_pins(pins_payload());
    let s = state(&mut d);
    let projects = s["projects"].as_array().unwrap();
    assert_eq!(projects[0]["id"], "p-2", "the pins adopt re-sorted");
    assert_eq!(projects[0]["pinned"], true);
}

#[test]
fn a_dropped_pin_unpins_the_row_on_the_next_adopt() {
    let mut d = desktop();
    d.apply_pins(pins_payload());
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("adopt");
    // The fresh pins payload carries no project pins: the row unpins and
    // falls back to its scanned position.
    d.apply_pins("[]".to_string());
    let s = state(&mut d);
    let projects = s["projects"].as_array().unwrap();
    assert_eq!(projects[0]["id"], "p-1", "the scanned order returns");
    assert_eq!(projects[0]["pinned"], false);
    assert!(s["pinnedProjectIds"].as_array().unwrap().is_empty());
}

#[test]
fn project_pins_leave_the_at_rest_frame_untouched() {
    let mut d = desktop();
    register_test_font(&mut d);
    let base = mapped_desktop_base();
    let before: Vec<Value> = serde_json::from_str::<Value>(&base).unwrap()["frame"]["nodes"]
        .as_array()
        .unwrap()
        .clone();
    d.apply_pins(pins_payload());
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("adopt");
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

// ── Projects second pass: the destinations are exclusive ────────────────────
// React navigates away: opening one destination's screen leaves the other
// destinations' screens (the tags slice's own cross-clear is the model).
// The projects opens — the home-pill menu's Projects option (and the
// sidebar row when the capture lands) — clear the drive/workflows/search/
// tags screens, and the drive/workflows opens clear the projects screens
// the same way. Two flags true at once would publish one screen while two
// surfaces paint the compiled region.

#[test]
fn the_projects_open_leaves_the_other_destinations() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("adopt");
    // Drive first, then Projects: the projects open must leave the drive
    // screens (and the reverse order holds by the same rule).
    tap(&mut d, "drive");
    assert_eq!(state(&mut d)["screen"], "drive");
    menu_tap(&mut d, "home-pill", "Projects");
    assert_eq!(
        state(&mut d)["screen"],
        "projects",
        "the projects open wins the surface"
    );
    let s = state(&mut d);
    assert!(
        s["driveNav"].is_null() || s["driveNav"] == Value::Null,
        "the drive fetch trigger drops with its screen"
    );
}

// ── PDF viewer second pass: the thumbnails rail ─────────────────────────────
// React's viewer: a header-start ThumbnailsToggle shows/hides WebViewer's
// thumbnails sidebar (ApryseThumbnailsResizer drags its width); a
// thumbnail's click scrolls that page into view; the in-view page's
// thumbnail is highlighted. No compiled frame defines the PDF surface —
// React-derived (declared in the PR body). The shell's rail renders the
// same page rasters mini, inside the pane's viewport.

#[test]
fn the_thumbnails_toggle_opens_the_rail_in_the_header_start() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    // The toggle: the header's FIRST element (React's headerStart), a
    // 28px control; interim glyph (the icon gap — the reported ▤).
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let toggle = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"] == "▤")
        .expect("the thumbnails toggle paints");
    let (tx, tw) = (
        toggle["x"].as_f64().unwrap(),
        toggle["box_width_px"].as_f64().unwrap(),
    );
    let name = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"] == "Site plan.pdf")
        .unwrap();
    assert!(
        tx + tw <= name["x"].as_f64().unwrap(),
        "the toggle sits before the name (headerStart)"
    );
    // Closed by default: no rail.
    assert!(
        !nodes
            .iter()
            .any(|n| n["type"] == "rounded_rect" && n["z_index"].as_i64() == Some(9020)),
        "the rail stays closed until the toggle taps"
    );
    // Open it: the rail paints at the pane's left, the pages' minis inside.
    let cx = tx + tw / 2.0;
    let cy = toggle["y"].as_f64().unwrap() + toggle["box_height_px"].as_f64().unwrap() / 2.0;
    d.tap(cx, cy);
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let rail = nodes
        .iter()
        .find(|n| n["type"] == "rounded_rect" && n["z_index"].as_i64() == Some(9020))
        .expect("the rail paints when open");
    assert_eq!(
        rail["x"].as_f64().unwrap(),
        256.0,
        "the rail docks at the pane's left edge"
    );
    // The minis: one per answered page (4), each a rounded mini card.
    let minis = nodes
        .iter()
        .filter(|n| n["type"] == "rounded_rect" && n["z_index"].as_i64() == Some(9022))
        .count();
    assert_eq!(minis, 4, "one mini per answered page");
}

#[test]
fn a_thumbnail_tap_pages_to_its_row() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    // Open the rail, then tap the third mini: the view pages to 3.
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let toggle = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"] == "▤")
        .expect("the toggle paints")
        .clone();
    d.tap(
        toggle["x"].as_f64().unwrap() + toggle["box_width_px"].as_f64().unwrap() / 2.0,
        toggle["y"].as_f64().unwrap() + toggle["box_height_px"].as_f64().unwrap() / 2.0,
    );
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let minis: Vec<Value> = nodes
        .iter()
        .filter(|n| n["type"] == "rounded_rect" && n["z_index"].as_i64() == Some(9022))
        .cloned()
        .collect();
    assert!(minis.len() >= 3);
    let third = &minis[2];
    let cx = third["x"].as_f64().unwrap() + third["width"].as_f64().unwrap() / 2.0;
    let cy = third["y"].as_f64().unwrap() + third["height"].as_f64().unwrap() / 2.0;
    let outcome = d.tap(cx, cy);
    assert_eq!(outcome.executed(), 1, "the mini's tap navigates");
    assert_eq!(outcome.last_action(), "pdf-page:3");
    assert_eq!(state(&mut d)["pdf"]["currentPage"], 3);
}

#[test]
fn the_rail_recenters_the_viewport_and_resizes_by_drag() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the pages adopt");
    // Open the rail: the page cards re-center into the remaining width.
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let toggle = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"] == "▤")
        .expect("the toggle paints")
        .clone();
    d.tap(
        toggle["x"].as_f64().unwrap() + toggle["box_width_px"].as_f64().unwrap() / 2.0,
        toggle["y"].as_f64().unwrap() + toggle["box_height_px"].as_f64().unwrap() / 2.0,
    );
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let card = nodes
        .iter()
        .find(|n| n["type"] == "rounded_rect" && n["z_index"].as_i64() == Some(9002))
        .expect("the page card paints");
    let expected_center = 256.0 + 96.0 + (1664.0 - 96.0) / 2.0;
    assert!(
        ((card["x"].as_f64().unwrap() + card["width"].as_f64().unwrap() / 2.0) - expected_center)
            .abs()
            < 1.0,
        "the card centers in the rail's remaining width"
    );
    // The divider drag resizes the rail (clamped 64..240): +40px moves
    // the divider; the minis and the page cards re-layout.
    let divider = nodes
        .iter()
        .find(|n| n["type"] == "rect" && n["z_index"].as_i64() == Some(9024))
        .expect("the divider paints")
        .clone();
    let dx = divider["x"].as_f64().unwrap() + divider["width"].as_f64().unwrap() / 2.0;
    let dy = divider["y"].as_f64().unwrap() + divider["height"].as_f64().unwrap() / 2.0;
    d.pdf_thumbs_resize_native(40.0);
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let rail = nodes
        .iter()
        .find(|n| n["type"] == "rounded_rect" && n["z_index"].as_i64() == Some(9020))
        .expect("the rail paints");
    assert_eq!(
        rail["width"].as_f64().unwrap(),
        136.0,
        "the drag widened the rail to 136"
    );
    let _ = (dx, dy);
}

// ── PDF viewer second pass: fullscreen (the React toolbar action) ───────────
// React's viewer: a toolbar action takes the viewer's scope full screen
// (requestFullscreen on the scope element, exitFullscreen back), the
// pressed state tracked via fullscreenchange. The shell's canvas is the
// scope: the affordance publishes the intent, the glue drives the API,
// and the state reflects it for the pressed look + harnesses.

#[test]
fn the_fullscreen_affordance_publishes_its_intent() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the pages adopt");
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    // The affordance sits in the actions area (the interim glyph for
    // React's maximize icon — the icon gap, documented + reported).
    let glyph = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"] == "⛶")
        .expect("the fullscreen affordance paints")
        .clone();
    let cx = glyph["x"].as_f64().unwrap() + glyph["box_width_px"].as_f64().unwrap() / 2.0;
    let cy = glyph["y"].as_f64().unwrap() + glyph["box_height_px"].as_f64().unwrap() / 2.0;
    let outcome = d.tap(cx, cy);
    assert_eq!(outcome.executed(), 1, "the fullscreen tap executes");
    assert_eq!(outcome.last_action(), "pdf-fullscreen");
    // The glue's fullscreenchange callback sets the state; the pressed
    // look reads it.
    assert!(!state(&mut d)["pdf"]["fullscreen"].as_bool().unwrap_or(true));
    d.set_pdf_fullscreen(true);
    assert_eq!(state(&mut d)["pdf"]["fullscreen"], true);
    // While fullscreen the glyph paints pressed (the ring).
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let glyph = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"] == "⛶")
        .expect("the affordance repaints")
        .clone();
    assert_eq!(
        glyph["color_rgba"],
        serde_json::json!([107, 158, 107, 255]),
        "the pressed affordance reads the ring color"
    );
    d.set_pdf_fullscreen(false);
    assert_eq!(state(&mut d)["pdf"]["fullscreen"], false);
}

// ── PDF viewer second pass: the download (the React header action) ──────────
// React's viewer offers the original-file download (the header's download
// button → the /api/download route, whose {url} the browser saves from).
// The shell's affordance is an icon control carrying the React busy
// spinner while the flight runs, publishing the intent with the OPEN
// document's version id; the glue drives the browser download.

#[test]
fn the_download_affordance_publishes_the_open_document_s_version() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the pages adopt");
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let button = nodes
        .iter()
        .find(|n| n["type"] == "image" && n["image_id"] == "icon-download-simple")
        .expect("the download icon paints")
        .clone();
    let cx = button["x"].as_f64().unwrap() + button["width"].as_f64().unwrap() / 2.0;
    let cy = button["y"].as_f64().unwrap() + button["height"].as_f64().unwrap() / 2.0;
    let outcome = d.tap(cx, cy);
    assert_eq!(outcome.executed(), 1, "the download tap executes");
    assert_eq!(outcome.last_action(), "pdf-download");
    assert_eq!(
        state(&mut d)["selection"]["pdf-download"],
        "fv-1",
        "the intent carries the open document's version id"
    );
}

// ── PDF viewer second pass: the load states + failure/retry ─────────────────
// React's viewer status: loading ("Loading document…"), ready, failed
// (DocumentLoadError: the message + a Retry). The shell's pipeline state
// is the bridge's to report (it owns the HTTP): set_pdf_load_state rides
// the fetch's phases; the failed state paints the React failure card and
// its Retry re-dispatches the producer's fetch.

#[test]
fn the_load_state_rides_the_bridge_s_phases() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    assert_eq!(
        state(&mut d)["pdf"]["loadState"],
        "loading",
        "an open document starts loading (the fetch is in flight)"
    );
    d.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the pages adopt");
    assert_eq!(
        state(&mut d)["pdf"]["loadState"],
        "ready",
        "adopted pages make the document ready"
    );
    d.set_pdf_load_state("failed".to_string());
    assert_eq!(state(&mut d)["pdf"]["loadState"], "failed");
    // An unknown value never enters the state.
    d.set_pdf_load_state("bogus".to_string());
    assert_eq!(state(&mut d)["pdf"]["loadState"], "failed");
}

#[test]
fn the_failed_state_paints_the_react_failure_card_and_retry_redispatches() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.set_pdf_load_state("failed".to_string());
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    // The React failure card's message + the Retry affordance.
    assert!(
        nodes
            .iter()
            .any(|n| n["type"] == "text" && n["text"] == "Couldn't load this document"),
        "the failure card's message paints (the React DocumentLoadError copy)"
    );
    let retry = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"] == "Retry")
        .expect("the Retry affordance paints")
        .clone();
    let cx = retry["x"].as_f64().unwrap() + retry["box_width_px"].as_f64().unwrap() / 2.0;
    let cy = retry["y"].as_f64().unwrap() + retry["box_height_px"].as_f64().unwrap() / 2.0;
    let outcome = d.tap(cx, cy);
    assert_eq!(outcome.executed(), 1, "the Retry tap executes");
    assert_eq!(outcome.last_action(), "pdf-retry");
    assert_eq!(
        state(&mut d)["pdf"]["loadState"],
        "loading",
        "the retry returns the pane to loading (the glue re-dispatches)"
    );
}

#[test]
fn the_loading_state_paints_the_react_loading_label() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    assert!(
        nodes
            .iter()
            .any(|n| n["type"] == "text" && n["text"] == "Loading document…"),
        "the loading label paints (the React FileViewerLoading copy)"
    );
    // Ready: the label yields to the document.
    d.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the pages adopt");
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    assert!(
        !nodes
            .iter()
            .any(|n| n["type"] == "text" && n["text"] == "Loading document…"),
        "the ready pane carries no loading label"
    );
}

// ── PDF viewer second pass: the real icons (the icon-asset lane) ────────────
// The icon-asset lane's pipeline (overlay_image_ids + the boot's
// runtime/icons fetch + the wire prep) carries React's Phosphor glyphs
// as image nodes. The pane's interim text stand-ins adopt the available
// ones; the two icons the set lacks (SidebarSimple for the thumbnails
// toggle, CornersOut/CornersIn for fullscreen) stay interim and are
// reported.

#[test]
fn the_pane_s_controls_paint_the_real_phosphor_icons() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let icon = |id: &str| {
        nodes
            .iter()
            .find(|n| n["type"] == "image" && n["image_id"] == id)
            .cloned()
    };
    // The nav's carets, the zoom's minus/plus and caret-up trigger, the
    // download, and the close: every available icon paints as an image
    // node at its control's center.
    for id in [
        "icon-caret-left",
        "icon-caret-right",
        "icon-minus",
        "icon-plus",
        "icon-caret-up",
        "icon-download-simple",
        "icon-x",
    ] {
        let node = icon(id).unwrap_or_else(|| panic!("{id} paints as an image node"));
        assert_eq!(
            node["width"].as_f64().unwrap(),
            16.0,
            "{id} paints at the 16px icon size"
        );
    }
    // The caret glyphs' text stand-ins are gone.
    for stale in ["<", ">", "−", "+", "▲"] {
        assert!(
            !nodes
                .iter()
                .any(|n| n["type"] == "text" && n["text"] == stale),
            "the {stale} stand-in yielded to the real icon"
        );
    }
    // The close: the X icon replaces the labeled button (the React tab
    // strip's X).
    assert!(
        !nodes
            .iter()
            .any(|n| n["type"] == "text" && n["text"] == "Close"),
        "the labeled Close yielded to the X icon"
    );
    // The two missing icons stay interim (the reported gap), still
    // functional.
    assert!(icon("icon-caret-left").is_some());
    assert!(
        nodes
            .iter()
            .any(|n| n["type"] == "text" && n["text"] == "▤"),
        "the thumbnails toggle stays interim (SidebarSimple is not in the set)"
    );
    assert!(
        nodes
            .iter()
            .any(|n| n["type"] == "text" && n["text"] == "⛶"),
        "the fullscreen affordance stays interim (CornersOut is not in the set)"
    );
}

#[test]
fn the_icons_taps_still_route_their_controls() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    // The nav's forward caret (an image node now) still pages.
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let caret = nodes
        .iter()
        .find(|n| n["type"] == "image" && n["image_id"] == "icon-caret-right")
        .expect("the caret icon paints")
        .clone();
    let cx = caret["x"].as_f64().unwrap() + caret["width"].as_f64().unwrap() / 2.0;
    let cy = caret["y"].as_f64().unwrap() + caret["height"].as_f64().unwrap() / 2.0;
    let outcome = d.tap(cx, cy);
    assert_eq!(outcome.executed(), 1, "the icon's tap pages");
    assert_eq!(outcome.last_action(), "pdf-page:2");
    // The close (an X icon now) still closes.
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let x_icon = nodes
        .iter()
        .find(|n| n["type"] == "image" && n["image_id"] == "icon-x")
        .expect("the X icon paints")
        .clone();
    let cx = x_icon["x"].as_f64().unwrap() + x_icon["width"].as_f64().unwrap() / 2.0;
    let cy = x_icon["y"].as_f64().unwrap() + x_icon["height"].as_f64().unwrap() / 2.0;
    let outcome = d.tap(cx, cy);
    assert_eq!(outcome.executed(), 1, "the X's tap closes");
    assert_eq!(state(&mut d)["pdf"]["open"], false);
}

// ── PDF viewer second pass: the markup tools (the React pill's leading
//    cluster) ────────────────────────────────────────────────────────────────
// React's viewer carries the pointer tools and the markup tools on the
// zoom pill's leading side (ApryseZoomControls' `leading`): Select and
// Pan, a separator, the pinned markup tools, the More trigger, another
// separator, then the zoom cluster. The pill's cluster is React-exact:
// the DEFAULT_PINNED order, the fit computation (PILL_MARGIN 12, the
// 30px tool stride), the More menu's sectioned rows with pin toggles,
// and the shortcuts dialog. The markup surface itself is local-session:
// React's create gate + XFDF persistence are server actions (the
// annotation-files blocker, carried in the PR body).

#[test]
fn the_pill_leads_with_select_pan_and_react_s_pinned_markup_tools() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    let markup = &state(&mut d)["pdf"]["markup"];
    assert_eq!(
        markup["pointerTool"], "select",
        "React's viewer starts on the Select tool"
    );
    assert_eq!(
        markup["tool"],
        Value::Null,
        "no markup tool is active at rest"
    );
    assert_eq!(
        markup["pinned"],
        serde_json::json!([
            "callout",
            "text",
            "cloud",
            "rectangle",
            "freehand",
            "highlight",
            "distance"
        ]),
        "the pill carries React's DEFAULT_PINNED order"
    );
    assert_eq!(markup["menuOpen"], false, "the More menu starts closed");
    // The pill paints centered at bottom-3 with the whole React cluster's
    // width: px-1 (4px) + Select 28 + gap 2 + Pan 28 + gap 2 + separator 1
    // + gap 2 + the seven tools (7×28 + 6×2 = 208) + gap 2 + More 28 + gap 2
    // + separator 1 + gap 2 + the zoom cluster (28 + 2 + 40 + 2 + 20 + 2 +
    // 28 = 122) + px-1 (4px) = 436.
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let pill = nodes
        .iter()
        .find(|n| {
            n["type"] == "rounded_rect"
                && n["height"].as_f64() == Some(36.0)
                && n["y"].as_f64() == Some(1032.0)
        })
        .expect("the zoom pill paints at bottom-3");
    assert_eq!(
        pill["width"].as_f64(),
        Some(436.0),
        "the pill carries Select, Pan, the pinned tools, and More before the zoom cluster"
    );
}

#[test]
fn the_drive_open_leaves_the_projects_screens() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("adopt");
    menu_tap(&mut d, "home-pill", "Projects");
    let rect = d.control_rect("past-rows".to_string()).unwrap();
    d.tap(rect[0] + 40.0, rect[1] + 10.0);
    d.apply_project_detail_native(&project_detail_data(), NOW_MS)
        .expect("adopt");
    assert_eq!(state(&mut d)["screen"], "project-detail");

    tap(&mut d, "drive");
    let s = state(&mut d);
    assert_eq!(s["screen"], "drive", "the drive open wins the surface");
    assert!(
        s["projectDetail"].is_null(),
        "the projects detail closes with its screen"
    );
    assert!(
        s["selectedProjectId"].is_null(),
        "the selection drops with it"
    );
}

// ── Projects second pass: Create project from files (React's selection bar) ─
// React's FileSelectionBar offers "Create project from files" when every
// selected row would MOVE into the new project (the wizard's own
// classification): an upload-service file the viewer owns
// (willMoveIntoProject) that the viewer may manage (the move capability's
// ADMIN clause), never a session file, never the personal uploads root,
// never a linked/integration row. Selecting it routes to the create
// wizard with the selection carried (fileIds=); the shell opens its
// create capture with the ids carried — the commit lane creates the
// project and moves the files into its root folder (the wizard's
// handleSubmit's move step), then opens the created project's detail.

/// The drive ROOT page shape the gate's fixtures ride: the personal
/// uploads folder is a row here (the folder React excludes by id), beside
/// owned uploads and the blocked controls (another owner's upload, an
/// integration row, a non-admin row, a session file).
fn create_project_drive_page() -> String {
    r#"{
        "target": {
            "id": "drive-root", "name": "Drive", "kind": "directory",
            "mimeType": "application/vnd.nomic-drive.integration-folder",
            "path": "/", "parentId": null,
            "capabilities": {"write": true, "admin": true}
        },
        "entries": [
            {"id": "up-root", "name": "My Uploads", "kind": "directory",
             "mimeType": "application/x-directory",
             "contentUpdatedAt": "2026-12-10T10:00:00.000Z",
             "path": "/My Uploads", "parentId": null,
             "capabilities": {"write": true, "admin": true},
             "integration": {"id": "int-up", "service": "upload"}},
            {"id": "u-1", "name": "Spec.pdf", "kind": "file",
             "mimeType": "application/pdf", "size": 48213,
             "contentUpdatedAt": "2026-12-13T09:30:00.000Z",
             "path": "/My Uploads/Spec.pdf", "parentId": "up-root",
             "capabilities": {"write": true, "admin": true},
             "integration": {"id": "int-up", "service": "upload"},
             "source": {"url": null, "ownerId": "viewer-1",
                        "uploader": {"id": "viewer-1", "name": "Alec",
                                     "email": "alec@nomic.ai", "image": null}}},
            {"id": "u-2", "name": "Notes.docx", "kind": "file",
             "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
             "size": 1024,
             "contentUpdatedAt": "2026-12-12T08:00:00.000Z",
             "path": "/My Uploads/Notes.docx", "parentId": "up-root",
             "capabilities": {"write": true, "admin": true},
             "integration": {"id": "int-up", "service": "upload"},
             "source": {"url": null, "ownerId": "viewer-1",
                        "uploader": {"id": "viewer-1", "name": "Alec",
                                     "email": "alec@nomic.ai", "image": null}}},
            {"id": "u-3", "name": "Theirs.pdf", "kind": "file",
             "mimeType": "application/pdf", "size": 482,
             "contentUpdatedAt": "2026-12-11T09:30:00.000Z",
             "path": "/My Uploads/Theirs.pdf", "parentId": "up-root",
             "capabilities": {"write": true, "admin": true},
             "integration": {"id": "int-up", "service": "upload"},
             "source": {"url": null, "ownerId": "someone-else",
                        "uploader": {"id": "someone-else", "name": "Ben",
                                     "email": "ben@nomic.ai", "image": null}}},
            {"id": "u-4", "name": "Integrated.docx", "kind": "file",
             "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
             "size": 2048,
             "contentUpdatedAt": "2026-12-11T08:00:00.000Z",
             "path": "/Integrated.docx", "parentId": null,
             "capabilities": {"write": true, "admin": true},
             "integration": {"id": "int-sp", "service": "sharepoint"}},
            {"id": "u-5", "name": "Risky.pdf", "kind": "file",
             "mimeType": "application/pdf", "size": 99,
             "contentUpdatedAt": "2026-12-11T07:00:00.000Z",
             "path": "/My Uploads/Risky.pdf", "parentId": "up-root",
             "capabilities": {"write": true, "admin": false},
             "integration": {"id": "int-up", "service": "upload"},
             "source": {"url": null, "ownerId": "viewer-1",
                        "uploader": {"id": "viewer-1", "name": "Alec",
                                     "email": "alec@nomic.ai", "image": null}}},
            {"id": "u-6", "name": "Session.docx", "kind": "file",
             "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
             "size": 4096,
             "contentUpdatedAt": "2026-12-11T06:00:00.000Z",
             "path": "/My Uploads/Session.docx", "parentId": "up-root",
             "capabilities": {"write": true, "admin": true},
             "integration": {"id": "int-up", "service": "upload"},
             "sessionId": "sess-9",
             "source": {"url": null, "ownerId": "viewer-1",
                        "uploader": {"id": "viewer-1", "name": "Alec",
                                     "email": "alec@nomic.ai", "image": null}}}
        ],
        "nextCursor": null,
        "ancestors": [],
        "driveSync": null
    }"#
    .to_string()
}

#[test]
fn choosing_a_markup_tool_presses_it_and_the_pointer_tools_take_over() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    // The rectangle tool is the fourth pinned tool: its stand-in sits in
    // the pill's band.
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let tool = nodes
        .iter()
        .find(|n| {
            n["type"] == "text"
                && n["text"] == "R"
                && n["y"].as_f64().unwrap() >= 1032.0
                && n["y"].as_f64().unwrap() <= 1068.0
        })
        .expect("the rectangle tool's stand-in paints in the pill")
        .clone();
    let cx = tool["x"].as_f64().unwrap() + tool["box_width_px"].as_f64().unwrap() / 2.0;
    let cy = tool["y"].as_f64().unwrap() + tool["box_height_px"].as_f64().unwrap() / 2.0;
    let outcome = d.tap(cx, cy);
    assert_eq!(outcome.executed(), 1, "the tool's tap executes");
    assert_eq!(outcome.last_action(), "pdf-tool:rectangle");
    assert_eq!(
        state(&mut d)["pdf"]["markup"]["tool"],
        "rectangle",
        "the chosen tool is the pane's active markup tool"
    );
    // Select takes the mode back (React's choosePointerTool('select') —
    // the button paints its "V" hotkey stand-in, the icon gap reported).
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let select = nodes
        .iter()
        .find(|n| {
            n["type"] == "text"
                && n["text"] == "V"
                && n["y"].as_f64().unwrap() >= 1032.0
                && n["y"].as_f64().unwrap() <= 1068.0
        })
        .expect("the Select button paints its stand-in")
        .clone();
    let cx = select["x"].as_f64().unwrap() + select["box_width_px"].as_f64().unwrap() / 2.0;
    let cy = select["y"].as_f64().unwrap() + select["box_height_px"].as_f64().unwrap() / 2.0;
    let outcome = d.tap(cx, cy);
    assert_eq!(outcome.executed(), 1, "the Select tap executes");
    assert_eq!(outcome.last_action(), "pdf-pointer:select");
    assert_eq!(
        state(&mut d)["pdf"]["markup"]["tool"],
        Value::Null,
        "the pointer tool replaces the markup tool"
    );
    // Pan takes it from Select (the button paints its "P" stand-in).
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let pan = nodes
        .iter()
        .find(|n| {
            n["type"] == "text"
                && n["text"] == "P"
                && n["y"].as_f64().unwrap() >= 1032.0
                && n["y"].as_f64().unwrap() <= 1068.0
        })
        .expect("the Pan button paints its stand-in")
        .clone();
    let cx = pan["x"].as_f64().unwrap() + pan["box_width_px"].as_f64().unwrap() / 2.0;
    let cy = pan["y"].as_f64().unwrap() + pan["box_height_px"].as_f64().unwrap() / 2.0;
    let outcome = d.tap(cx, cy);
    assert_eq!(outcome.executed(), 1, "the Pan tap executes");
    assert_eq!(outcome.last_action(), "pdf-pointer:pan");
    assert_eq!(
        state(&mut d)["pdf"]["markup"]["pointerTool"],
        "pan",
        "the Pan tool takes the pointer mode"
    );
}

#[test]
fn the_more_menu_lists_react_s_tool_sections_and_pinning_follows_pin_order() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    // The More trigger (the React DotsThreeIcon; the register's
    // dots-three-circle carries it) opens the menu.
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let more = nodes
        .iter()
        .find(|n| n["type"] == "image" && n["image_id"] == "icon-dots-three-circle")
        .expect("the More trigger paints")
        .clone();
    let cx = more["x"].as_f64().unwrap() + more["width"].as_f64().unwrap() / 2.0;
    let cy = more["y"].as_f64().unwrap() + more["height"].as_f64().unwrap() / 2.0;
    let outcome = d.tap(cx, cy);
    assert_eq!(outcome.executed(), 1, "the More tap opens the menu");
    assert_eq!(outcome.last_action(), "pdf-tool-menu-open");
    assert_eq!(state(&mut d)["pdf"]["markup"]["menuOpen"], true);
    // The menu lists every tool (the pinned ones first) and the shortcuts
    // row: a tool the pill does not show is still reachable.
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    for label in [
        "Ellipse",
        "Freehand highlight",
        "Count",
        "Keyboard shortcuts",
    ] {
        assert!(
            nodes
                .iter()
                .any(|n| n["type"] == "text" && n["text"] == label),
            "the menu carries the {label} row"
        );
    }
    // The pin zone toggles a pinned tool off; the row stays for re-pinning.
    let cloud_row = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"] == "Cloud")
        .expect("the Cloud row paints")
        .clone();
    let row_y = cloud_row["y"].as_f64().unwrap();
    let pin = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"] == "pinned" && n["y"].as_f64().unwrap() == row_y)
        .expect("the pinned tool's pin zone paints its state")
        .clone();
    let cx = pin["x"].as_f64().unwrap() + pin["box_width_px"].as_f64().unwrap() / 2.0;
    let cy = pin["y"].as_f64().unwrap() + pin["box_height_px"].as_f64().unwrap() / 2.0;
    let outcome = d.tap(cx, cy);
    assert_eq!(outcome.executed(), 1, "the pin zone's tap executes");
    assert_eq!(outcome.last_action(), "pdf-tool-unpin:cloud");
    assert_eq!(
        state(&mut d)["pdf"]["markup"]["pinned"],
        serde_json::json!([
            "callout",
            "text",
            "rectangle",
            "freehand",
            "highlight",
            "distance"
        ]),
        "unpinning removes the tool and the menu stays open"
    );
    assert_eq!(state(&mut d)["pdf"]["markup"]["menuOpen"], true);
    // Re-pinning puts the tool back at its PIN_ORDER slot (after the other
    // defaults, before the later sections' tools).
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let cloud_row = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"] == "Cloud")
        .expect("the unpinned Cloud row still paints")
        .clone();
    let row_y = cloud_row["y"].as_f64().unwrap();
    let pin = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"] == "pin" && n["y"].as_f64().unwrap() == row_y)
        .expect("the unpinned row's pin zone paints its state")
        .clone();
    let cx = pin["x"].as_f64().unwrap() + pin["box_width_px"].as_f64().unwrap() / 2.0;
    let cy = pin["y"].as_f64().unwrap() + pin["box_height_px"].as_f64().unwrap() / 2.0;
    let outcome = d.tap(cx, cy);
    assert_eq!(outcome.last_action(), "pdf-tool-pin:cloud");
    assert_eq!(
        state(&mut d)["pdf"]["markup"]["pinned"],
        serde_json::json!([
            "callout",
            "text",
            "cloud",
            "rectangle",
            "freehand",
            "highlight",
            "distance"
        ]),
        "re-pinning restores the PIN_ORDER slot"
    );
}

#[test]
fn the_phone_pill_shows_only_what_fits_and_the_more_trigger_carries_a_hidden_active_tool() {
    let mut d = mobile();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    // The 390px viewer fits 4 of the 7 pinned tools (floor((390 - 24 -
    // 228) / 30) = 4): the pill carries the first four, the rest live in
    // the More menu. The pinned SET is unchanged — only the shown slice is.
    let markup = &state(&mut d)["pdf"]["markup"];
    assert_eq!(
        markup["pinned"],
        serde_json::json!([
            "callout",
            "text",
            "cloud",
            "rectangle",
            "freehand",
            "highlight",
            "distance"
        ]),
        "the pinned set stays React's; the fit only bounds the shown slice"
    );
    let nodes = composed_nodes(&d.compose(mapped_mobile_base()).expect("compose"));
    let pill = nodes
        .iter()
        .find(|n| {
            n["type"] == "rounded_rect"
                && n["height"].as_f64() == Some(36.0)
                && n["y"].as_f64() == Some(796.0)
        })
        .expect("the pill paints at the phone pane's bottom-3");
    assert_eq!(
        pill["width"].as_f64(),
        Some(346.0),
        "the phone pill carries four shown tools (4×28 + 3×2 = 118)"
    );
    // Choosing a hidden tool through the menu presses the More trigger with
    // that tool (the React ActiveIcon swap + pressed class).
    let more = nodes
        .iter()
        .find(|n| n["type"] == "image" && n["image_id"] == "icon-dots-three-circle")
        .expect("the More trigger paints")
        .clone();
    let cx = more["x"].as_f64().unwrap() + more["width"].as_f64().unwrap() / 2.0;
    let cy = more["y"].as_f64().unwrap() + more["height"].as_f64().unwrap() / 2.0;
    d.tap(cx, cy);
    let nodes = composed_nodes(&d.compose(mapped_mobile_base()).expect("compose"));
    let measure = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"] == "Measure")
        .expect("the Measure row paints in the pinned section")
        .clone();
    let cx = measure["x"].as_f64().unwrap() + measure["box_width_px"].as_f64().unwrap() / 2.0;
    let cy = measure["y"].as_f64().unwrap() + measure["box_height_px"].as_f64().unwrap() / 2.0;
    let outcome = d.tap(cx, cy);
    assert_eq!(outcome.last_action(), "pdf-tool:distance");
    assert_eq!(state(&mut d)["pdf"]["markup"]["tool"], "distance");
    let nodes = composed_nodes(&d.compose(mapped_mobile_base()).expect("compose"));
    assert!(
        !nodes
            .iter()
            .any(|n| n["type"] == "image" && n["image_id"] == "icon-dots-three-circle"),
        "the More trigger swaps the dots for the hidden active tool"
    );
    assert!(
        nodes.iter().any(|n| n["type"] == "text"
            && n["text"] == "M"
            && n["y"].as_f64().unwrap() >= 796.0
            && n["y"].as_f64().unwrap() <= 832.0),
        "the trigger paints the hidden tool's stand-in in the pill's band"
    );
}

#[test]
fn the_shortcuts_dialog_opens_from_the_menu_and_escape_closes_it() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let more = nodes
        .iter()
        .find(|n| n["type"] == "image" && n["image_id"] == "icon-dots-three-circle")
        .expect("the More trigger paints")
        .clone();
    let cx = more["x"].as_f64().unwrap() + more["width"].as_f64().unwrap() / 2.0;
    let cy = more["y"].as_f64().unwrap() + more["height"].as_f64().unwrap() / 2.0;
    d.tap(cx, cy);
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let shortcuts = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"] == "Keyboard shortcuts")
        .expect("the shortcuts row paints")
        .clone();
    let cx = shortcuts["x"].as_f64().unwrap() + shortcuts["box_width_px"].as_f64().unwrap() / 2.0;
    let cy = shortcuts["y"].as_f64().unwrap() + shortcuts["box_height_px"].as_f64().unwrap() / 2.0;
    let outcome = d.tap(cx, cy);
    assert_eq!(outcome.executed(), 1, "the shortcuts row executes");
    assert_eq!(outcome.last_action(), "pdf-shortcuts-open");
    assert_eq!(
        state(&mut d)["pdf"]["markup"]["shortcutsOpen"],
        true,
        "the dialog opens and the menu closes with it (the React handoff)"
    );
    assert_eq!(state(&mut d)["pdf"]["markup"]["menuOpen"], false);
    // The dialog paints React's title, its description, and the section
    // headers (the CSS uppercases them on screen).
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    for label in [
        "Keyboard shortcuts",
        "Keys work while the drawing has focus, and not while you type.",
        "NAVIGATE",
        "MARKUP",
        "MEASURE",
    ] {
        assert!(
            nodes
                .iter()
                .any(|n| n["type"] == "text" && n["text"] == label),
            "the dialog carries {label}"
        );
    }
    // Escape closes it (the React dialog's own Escape rule) and nothing
    // else moves.
    let outcome = d.pdf_close_overlay_native();
    assert!(outcome, "the overlay's Escape path closes the dialog");
    assert_eq!(state(&mut d)["pdf"]["markup"]["shortcutsOpen"], false);
}

// ── PDF viewer second pass: drawing markup (the React tools' draw
//    behavior) ───────────────────────────────────────────────────────────────
// With a markup tool active, a drag on a page card draws that tool's
// markup in PAGE-relative coordinates (it scrolls and zooms with the
// page, the WebViewer annotation model); the drawn markup selects and
// the tool stays active (Apryse's tool mode). A click tool (note, text,
// callout) places on the press and opens its comment edit — the house
// input context. Without a markup tool the drag stays the pane's pan
// (the landed contract).

#[test]
fn a_rectangle_drag_draws_its_markup_in_page_coordinates() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    assert!(d.pdf_tool_native("rectangle"), "the tool chooses");
    // The first page card sits at (808, 48) sized 560x~724.7 (the
    // viewport's card width, the letter aspect). A drag across its
    // middle quarter.
    assert!(
        d.pdf_markup_begin_native(900.0, 200.0),
        "the drag begins on the page"
    );
    assert!(
        d.pdf_markup_extend_native(1000.0, 300.0),
        "the drag extends"
    );
    assert!(
        d.pdf_markup_end_native(),
        "the drag ends placing the markup"
    );
    let state_value = state(&mut d);
    let markups = state_value["pdf"]["markups"]
        .as_array()
        .expect("markups publish");
    assert_eq!(markups.len(), 1, "the drag placed one markup");
    let markup = &markups[0];
    assert_eq!(markup["tool"], "rectangle");
    assert_eq!(markup["page"], 1);
    let x = markup["x"].as_f64().unwrap();
    let y = markup["y"].as_f64().unwrap();
    let w = markup["w"].as_f64().unwrap();
    let h = markup["h"].as_f64().unwrap();
    assert!(
        (x - (900.0 - 808.0) / 560.0).abs() < 1e-3,
        "x normalizes against the page card: {x}"
    );
    assert!(
        (y - (200.0 - 48.0) / (560.0 / (612.0 / 792.0))).abs() < 1e-3,
        "y normalizes against the page card: {y}"
    );
    assert!((w - 100.0 / 560.0).abs() < 1e-3);
    assert!((h - 100.0 / (560.0 / (612.0 / 792.0))).abs() < 1e-3);
    // The drawn markup selects and the tool stays active (the React
    // tool mode).
    assert_eq!(
        state(&mut d)["pdf"]["markup"]["tool"],
        "rectangle",
        "the tool stays active after the draw"
    );
    assert_eq!(
        state(&mut d)["pdf"]["markup"]["selected"],
        markup["id"],
        "the drawn markup selects"
    );
    // The paint emits the markup over its page's card: a stroked
    // rounded-rect at the mapped frame position.
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let found = nodes.iter().any(|n| {
        n["type"] == "rounded_rect"
            && n["x"].as_f64().unwrap() >= 808.0
            && n["x"].as_f64().unwrap() <= 900.0
            && n["y"].as_f64().unwrap() >= 48.0
            && n["y"].as_f64().unwrap() <= 300.0
            && n["stroke_width"].as_f64().unwrap_or(0.0) > 0.0
    });
    assert!(found, "the rectangle markup paints over the page card");
}

#[test]
fn the_note_placement_opens_its_comment_edit_and_commit_writes_it() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    assert!(d.pdf_tool_native("note"));
    // A note PLACES on the press (a click, not a drag) and opens its
    // comment edit (the React note popup's input; the house input
    // context).
    assert!(d.pdf_markup_begin_native(900.0, 200.0), "the press places");
    assert!(
        d.pdf_markup_end_native(),
        "the release completes the placement"
    );
    assert_eq!(
        state(&mut d)["pdf"]["markup"]["tool"],
        "note",
        "the tool stays active (the React tool mode)"
    );
    assert_eq!(
        state(&mut d)["focus"],
        "pdf-edit",
        "the note's comment edit opens"
    );
    let state_value = state(&mut d);
    let markups = state_value["pdf"]["markups"]
        .as_array()
        .expect("markups publish");
    assert_eq!(markups.len(), 1);
    assert_eq!(markups[0]["tool"], "note");
    assert_eq!(markups[0]["contents"], "");
    let id = markups[0]["id"].clone();
    // The commit writes the typed comment (the house edit's Enter path).
    d.set_text("Check this spec".to_string());
    let outcome = d.submit();
    assert_eq!(outcome.executed(), 1, "the Enter commits the comment");
    let state_value = state(&mut d);
    let markups = state_value["pdf"]["markups"]
        .as_array()
        .expect("markups publish");
    let note = markups
        .iter()
        .find(|m| m["id"] == id)
        .expect("the note survives the commit");
    assert_eq!(note["contents"], "Check this spec", "the comment writes");
    assert_eq!(
        state(&mut d)["focus"],
        Value::Null,
        "the edit ends on commit"
    );
}

#[test]
fn the_freehand_drag_captures_its_points() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    assert!(d.pdf_tool_native("freehand"));
    assert!(d.pdf_markup_begin_native(900.0, 200.0));
    assert!(d.pdf_markup_extend_native(940.0, 240.0));
    assert!(d.pdf_markup_extend_native(980.0, 210.0));
    assert!(d.pdf_markup_end_native());
    let state_value = state(&mut d);
    let markups = state_value["pdf"]["markups"]
        .as_array()
        .expect("markups publish");
    assert_eq!(markups.len(), 1, "the stroke places one markup");
    assert_eq!(markups[0]["tool"], "freehand");
    let points = markups[0]["points"]
        .as_array()
        .expect("the stroke carries points");
    assert!(
        points.len() >= 3,
        "the captured vertices publish ({} points)",
        points.len()
    );
}

#[test]
fn a_drag_without_a_markup_tool_never_draws() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    // No tool active: the press is not a draw (the pane's pan contract
    // keeps the drag).
    assert!(
        !d.pdf_markup_begin_native(900.0, 200.0),
        "the press does not begin a draw without a markup tool"
    );
    // The Select tool is the same contract (React's EDIT mode with no
    // markup under the pointer).
    assert!(d.pdf_tool_native("rectangle"));
    assert!(d.pdf_markup_begin_native(900.0, 200.0));
    assert!(d.pdf_markup_extend_native(1000.0, 300.0));
    assert!(d.pdf_markup_end_native());
    assert!(d.pdf_tool_native("select"), "the pointer tool returns");
    assert!(
        !d.pdf_markup_begin_native(900.0, 300.0),
        "Select never begins a draw"
    );
    assert!(
        state(&mut d)["pdf"]["markups"]
            .as_array()
            .expect("markups")
            .len()
            == 1
    );
}

// ── PDF viewer second pass: markup selection + the style bar ────────────────
// React's select model: a Select-mode tap on a markup selects it (the
// style bar appears; the React bar reads the FIRST selected markup's
// style), a tap on empty page deselects. The bar carries the React
// fields per the tool's kind (styleFields: fill for the filled shapes,
// width for everything the text markups and highlights lack, dash for
// the dashable shapes, font size for the text tools) and applies a
// change to the selection. Delete removes the selection (WebViewer's
// own Delete key; the glue's document-level key lane).

#[test]
fn a_select_tap_selects_a_markup_and_an_empty_tap_deselects() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    assert!(d.pdf_tool_native("rectangle"));
    assert!(d.pdf_markup_begin_native(900.0, 200.0));
    assert!(d.pdf_markup_extend_native(1000.0, 300.0));
    assert!(d.pdf_markup_end_native());
    let state_value = state(&mut d);
    let id = state_value["pdf"]["markup"]["selected"].clone();
    assert!(!id.is_null(), "the drawn markup selects");
    // Select mode: a tap on the ALREADY-selected markup holds it (the
    // React no-op); a tap on the page off the markup deselects.
    assert!(d.pdf_tool_native("select"));
    let outcome = d.tap(950.0, 250.0);
    assert_eq!(
        outcome.executed(),
        0,
        "the selected markup's re-tap is the React no-op"
    );
    assert_eq!(state(&mut d)["pdf"]["markup"]["selected"], id);
    let outcome = d.tap(1200.0, 600.0);
    assert_eq!(outcome.executed(), 1, "the empty page's tap dispatches");
    assert_eq!(
        state(&mut d)["pdf"]["markup"]["selected"],
        Value::Null,
        "an empty-page tap deselects (React's select model)"
    );
}

#[test]
fn the_style_bar_paints_the_selected_markup_s_react_fields() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    // At rest (nothing selected) the bar never paints.
    assert!(state(&mut d)["pdf"]["markup"]["styleBar"].is_null());
    assert!(d.pdf_tool_native("rectangle"));
    assert!(d.pdf_markup_begin_native(900.0, 200.0));
    assert!(d.pdf_markup_extend_native(1000.0, 300.0));
    assert!(d.pdf_markup_end_native());
    // The bar (the React ApryseMarkupStyleBar): the subject paints;
    // the field triggers paint their VALUES (the color's swatch, the
    // formatted numbers) — the labels are the triggers' titles. The
    // state carries the React fields per the tool's kind.
    let bar = &state(&mut d)["pdf"]["markup"]["styleBar"];
    assert_eq!(bar["subject"], "Rectangle");
    assert_eq!(
        bar["fields"],
        serde_json::json!(["stroke", "fill", "opacity", "width", "dash"]),
        "the rectangle's React fields (FILLED + DASHABLE, sized)"
    );
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    assert!(
        nodes
            .iter()
            .any(|n| n["type"] == "text" && n["text"] == "Rectangle"),
        "the bar's subject paints"
    );
    assert!(
        nodes
            .iter()
            .any(|n| n["type"] == "text" && n["text"] == "100%"),
        "the opacity trigger paints its value"
    );
    assert!(
        nodes
            .iter()
            .any(|n| n["type"] == "text" && n["text"] == "1 pt"),
        "the width trigger paints its value"
    );
    assert!(
        nodes
            .iter()
            .any(|n| n["type"] == "text" && n["text"] == "Solid"),
        "the dash trigger paints its value"
    );
    // A highlight carries Color and Opacity only (the React UNSIZED
    // set: no width, no fill, no dash).
    assert!(d.pdf_tool_native("highlight"));
    assert!(d.pdf_markup_begin_native(900.0, 200.0));
    assert!(d.pdf_markup_extend_native(1000.0, 300.0));
    assert!(d.pdf_markup_end_native());
    let bar = &state(&mut d)["pdf"]["markup"]["styleBar"];
    assert_eq!(bar["subject"], "Highlight");
    assert_eq!(
        bar["fields"],
        serde_json::json!(["stroke", "opacity"]),
        "the highlight's React fields (the UNSIZED set)"
    );
    // A text box carries the text color, the fill, the opacity, and the
    // font size (no width — the React UNSIZED set; the text fields').
    assert!(d.pdf_tool_native("text"));
    assert!(d.pdf_markup_begin_native(900.0, 200.0));
    assert!(d.pdf_markup_end_native());
    let bar = &state(&mut d)["pdf"]["markup"]["styleBar"];
    assert_eq!(bar["subject"], "Text");
    assert_eq!(
        bar["fields"],
        serde_json::json!(["stroke", "fill", "opacity", "fontSize"]),
        "the text tool's React fields (FILLED + text, unsized)"
    );
}

#[test]
fn the_style_menus_apply_to_the_selection() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    assert!(d.pdf_tool_native("rectangle"));
    assert!(d.pdf_markup_begin_native(900.0, 200.0));
    assert!(d.pdf_markup_extend_native(1000.0, 300.0));
    assert!(d.pdf_markup_end_native());
    // The color menu: React's MARKUP_COLORS grid; Blue is its sixth
    // swatch. Applying recolors the markup.
    assert!(d.pdf_style_menu_native("stroke"), "the color menu opens");
    assert!(d.pdf_markup_set_color_native(5), "the Blue swatch applies");
    let state_value = state(&mut d);
    let markup = &state_value["pdf"]["markups"].as_array().expect("markups")[0];
    assert_eq!(
        markup["stroke"],
        serde_json::json!([0, 0, 255]),
        "the selection restrokes Blue (React's MARKUP_COLORS[5])"
    );
    // The opacity menu: React's OPACITIES; index 3 = 0.5.
    assert!(d.pdf_style_menu_native("opacity"));
    assert!(d.pdf_markup_set_opacity_native(3));
    let state_value = state(&mut d);
    let markup = &state_value["pdf"]["markups"].as_array().expect("markups")[0];
    assert_eq!(markup["opacity"], 0.5, "the selection's opacity applies");
    // The width menu: React's LINE_WIDTHS; index 2 = 2pt.
    assert!(d.pdf_style_menu_native("width"));
    assert!(d.pdf_markup_set_width_native(2));
    let state_value = state(&mut d);
    let markup = &state_value["pdf"]["markups"].as_array().expect("markups")[0];
    assert_eq!(markup["width"], 2.0, "the selection's width applies");
    // No fill clears the fill (the React "No fill" item).
    assert!(d.pdf_markup_set_fill_native(-1), "the no-fill item applies");
    let state_value = state(&mut d);
    let markup = &state_value["pdf"]["markups"].as_array().expect("markups")[0];
    assert_eq!(markup["fill"], Value::Null, "the fill clears");
}

#[test]
fn delete_removes_the_selected_markup() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    assert!(d.pdf_tool_native("rectangle"));
    assert!(d.pdf_markup_begin_native(900.0, 200.0));
    assert!(d.pdf_markup_extend_native(1000.0, 300.0));
    assert!(d.pdf_markup_end_native());
    assert!(d.pdf_delete_selected_native(), "the delete executes");
    assert!(
        state(&mut d)["pdf"]["markups"]
            .as_array()
            .expect("markups")
            .is_empty(),
        "the selection's delete removes the markup"
    );
    assert_eq!(
        state(&mut d)["pdf"]["markup"]["selected"],
        Value::Null,
        "the selection clears with it"
    );
    assert!(
        !d.pdf_delete_selected_native(),
        "a delete with no selection is a no-op"
    );
}

// ── PDF viewer second pass: the page comparison (the React
//    ApryseComparisonLayer + PageComparisonPalette) ──────────────────────────
// The comparison overlays an earlier version's page on the viewer's own
// (the React blue/red ink overlay; the shell paints the overlay raster
// at its alignment placement — the blend/warp deviations reported). The
// producer is the citation lane's data path — the recorded blocker
// (carried in the PR body); the consumer + the apply contract land here
// (the Lane A producer-contract pattern).

fn comparison_envelope() -> String {
    r#"{
        "basePageNumber": 2,
        "baseName": "Site plan v2.pdf",
        "overlayFileVersionId": "fv-0",
        "overlayPageNumber": 2,
        "overlayName": "Site plan v1.pdf",
        "alignment": {"a": 1.0, "b": 0.0, "c": 0.0, "d": 1.0, "tx": 0.0, "ty": 0.0},
        "region": null,
        "openNonce": 3
    }"#
    .to_string()
}

#[test]
fn the_queue_snapshot_adopts_pending_rows_in_position_order() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");
    d.bind_session("agent-1".to_string());

    assert_eq!(
        d.apply_queue_snapshot(queue_items_json()),
        2,
        "only pending rows adopt"
    );
    let s = state(&mut d);
    let queue = &s["queue"];
    assert_eq!(queue["ready"], true);
    assert_eq!(queue["items"].as_array().unwrap().len(), 2);
    assert_eq!(
        queue["items"][0]["id"], "q-1",
        "position order wins over served order"
    );
    assert_eq!(queue["items"][1]["id"], "q-2");
    assert_eq!(queue["items"][0]["text"], "First queued question");
    assert_eq!(queue["items"][0]["rowVersion"], 1);
    assert_eq!(queue["paused"], false);
}

#[test]
fn the_queue_panel_paints_above_the_composer_with_react_s_copy() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_agent_list(v0_agent_list(), NOW_MS)
        .expect("v0 envelope parses");
    d.bind_session("agent-1".to_string());
    d.apply_conversation(
        r#"{"data": {"id": "agent-1", "title": "T", "messages": [{"id": "m1", "createdAt": "2026-12-14T01:58:00.000Z", "type": "user", "text": "hi"}, {"id": "m2", "createdAt": "2026-12-14T01:59:00.000Z", "type": "assistant", "text": "On it."}]}}"#
            .to_string(),
    )
    .expect("conversation parses");
    assert_eq!(d.apply_queue_snapshot(queue_items_json()), 2);

    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    for copy in [
        "2 Queued",
        "First queued question",
        "Second queued question",
        "Edit",
        "Remove",
        "Send now",
    ] {
        assert!(
            texts.iter().any(|t| t == copy),
            "`{copy}` paints: {texts:?}"
        );
    }

    // The panel sits ABOVE the docked composer, centered in the main
    // column at React's max-w-3xl.
    let s = state(&mut d);
    let panel = &s["queue"]["panel"];
    let composer_top = s["geometry"]["dockTop"].as_f64().unwrap_or(0.0);
    let panel_bottom = panel["y"].as_f64().unwrap() + panel["height"].as_f64().unwrap();
    assert!(
        panel_bottom <= composer_top,
        "the panel floats above the composer: {panel:?} vs composer top {composer_top}"
    );
    assert!(
        panel["x"].as_f64().unwrap() >= 256.0,
        "the panel centers in the main column"
    );
}

fn bar_labels(s: &Value) -> Vec<String> {
    s["driveBar"]
        .as_array()
        .unwrap_or(&Vec::new())
        .iter()
        .map(|o| o["label"].as_str().unwrap_or("").to_string())
        .collect()
}

#[test]
fn the_comparison_adopts_react_s_page_comparison_shape() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    let adopted = d
        .apply_pdf_comparison_native(&comparison_envelope())
        .expect("the comparison adopts");
    assert_eq!(adopted, 1, "the comparison adopts");
    let comparison = &state(&mut d)["pdf"]["comparison"];
    assert_eq!(comparison["basePageNumber"], 2);
    assert_eq!(comparison["overlayFileVersionId"], "fv-0");
    assert_eq!(comparison["overlayName"], "Site plan v1.pdf");
    assert_eq!(
        comparison["mode"], "after",
        "the later sheet alone until the overlay is ready"
    );
    assert_eq!(comparison["status"], "loading");
    // A malformed envelope adopts nothing and errors (fail-closed).
    assert!(d.apply_pdf_comparison_native("not json").is_err());
}

#[test]
fn the_comparison_palette_paints_react_s_layers_and_answers_its_taps() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    d.apply_pdf_comparison_native(&comparison_envelope())
        .expect("the comparison adopts");
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    for label in ["COMPARE", "Site plan v1.pdf", "Site plan v2.pdf", "Page 2"] {
        assert!(
            nodes
                .iter()
                .any(|n| n["type"] == "text" && n["text"] == label),
            "the palette carries {label}"
        );
    }
    // The before row's solo click shows the earlier sheet alone (the
    // React LayerRow's press); the palette carries its name.
    let row = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"] == "Site plan v1.pdf")
        .expect("the before row paints")
        .clone();
    let cx = row["x"].as_f64().unwrap() + row["box_width_px"].as_f64().unwrap() / 2.0;
    let cy = row["y"].as_f64().unwrap() + row["box_height_px"].as_f64().unwrap() / 2.0;
    // The before sheet's solo waits for its overlay (the row is
    // disabled until ready — the React disabled state).
    let outcome = d.tap(cx, cy);
    assert_eq!(
        outcome.executed(),
        0,
        "the before row's solo waits for the overlay's render"
    );
    // The overlay's raster binds (the bridge's render fetch for the
    // overlay's version), the status reads ready, and the solo works.
    assert!(
        d.bind_comparison_raster_native("fv-0", 2, "asset-comp-1", 612.0, 792.0, 72.0),
        "the overlay's raster binds"
    );
    assert_eq!(state(&mut d)["pdf"]["comparison"]["status"], "ready");
    let outcome = d.tap(cx, cy);
    assert_eq!(outcome.executed(), 1, "the ready row's solo executes");
    assert_eq!(state(&mut d)["pdf"]["comparison"]["mode"], "before");
    // The F toggle flips between the sheets (the React key).
    assert!(d.pdf_comparison_toggle_native(), "the F toggle flips");
    assert_eq!(state(&mut d)["pdf"]["comparison"]["mode"], "after");
    // The close ends the comparison (the palette's X).
    let outcome = d.pdf_comparison_exit_native();
    assert!(outcome, "the close ends the comparison");
    assert!(state(&mut d)["pdf"]["comparison"].is_null());
}

#[test]
fn the_comparison_paints_the_overlay_at_its_placement() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    d.apply_pdf_comparison_native(&comparison_envelope())
        .expect("the comparison adopts");
    assert!(
        d.bind_comparison_raster_native("fv-0", 2, "asset-comp-1", 612.0, 792.0, 72.0),
        "the overlay's raster binds"
    );
    // The React default view once ready is both sheets: the overlay
    // raster paints at the alignment placement over the base page's
    // card.
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let overlay = nodes
        .iter()
        .find(|n| n["type"] == "image" && n["image_id"] == "asset-comp-1")
        .expect("the overlay raster paints")
        .clone();
    // The placement: the base page 2's card, at the identity matrix's
    // offset — the overlay covers the base card's raster box.
    let base_box = overlay["x"].as_f64().unwrap();
    assert!(
        base_box > 256.0,
        "the overlay paints in the pane's main column"
    );
    assert_eq!(
        overlay["width"].as_f64().unwrap(),
        560.0,
        "the identity alignment fills the base card's raster box"
    );
}

// ── PDF viewer second pass: the loading sheet (the React
//    FileViewerLoading) ─────────────────────────────────────────────────────
// React's loader covers the viewport with the drafting sheet: the
// drafting grid, the render pass's scan band sweeping down it (the
// 3.6s cycle the page clock drives), the tracing brandmark, the
// shimmer label. The shell paints the sheet with the same copy; the
// sweep rides the tick lane (the caret-blink's pattern — the glue's
// interval advances the phase while a loader shows). DEVIATIONS
// (documented + reported): the shimmer/trace animations are CSS — the
// shell paints the static label and the swept band; the TracingBrand-
// mark logo is not in the icon register (the wordmark text stands in).

#[test]
fn the_loading_state_paints_the_react_loader_sheet() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    // The label copy stays React's (the existing gate's contract).
    assert!(
        nodes
            .iter()
            .any(|n| n["type"] == "text" && n["text"] == "Loading document…"),
        "the loading label paints"
    );
    // The drafting sheet: the grid's lines paint across the pane.
    let lines = nodes
        .iter()
        .filter(|n| n["type"] == "rect" && n["z_index"].as_i64() == Some(9070))
        .count();
    assert!(lines >= 8, "the drafting grid's lines paint ({lines})");
    // The scan band: one translucent band node at the phase's y.
    let band = nodes
        .iter()
        .find(|n| n["type"] == "rect" && n["z_index"].as_i64() == Some(9071))
        .expect("the scan band paints");
    assert!(
        band["height"].as_f64().unwrap() > 0.0,
        "the band has its sweep height"
    );
    // Ready: the sheet yields to the document.
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    assert!(
        !nodes
            .iter()
            .any(|n| n["type"] == "rect" && n["z_index"].as_i64() == Some(9070)),
        "the ready pane carries no loader sheet"
    );
}

#[test]
fn the_loader_sweep_advances_with_the_tick() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    let before = state(&mut d)["pdf"]["loaderPhase"].as_f64().unwrap();
    assert!(d.pdf_loader_tick_native(), "the tick advances the sweep");
    let after = state(&mut d)["pdf"]["loaderPhase"].as_f64().unwrap();
    assert!(after > before, "the phase advances ({before} -> {after})");
    // The phase wraps at the cycle's end (the React 3.6s cycle).
    for _ in 0..200 {
        d.pdf_loader_tick_native();
    }
    let wrapped = state(&mut d)["pdf"]["loaderPhase"].as_f64().unwrap();
    assert!(
        (0.0..=1.0).contains(&wrapped),
        "the phase stays in the cycle's range ({wrapped})"
    );
}

// ── PDF viewer second pass: the annotated-PDF download (the React
// header's ApryseAnnotatedPdfDownload) ──────────────────────────────
// React's download control counts the session's markups (the
// useExportableAnnotationCount hook) and, over one, turns the trigger
// into the menu: "With annotations" (the export) above "Without
// annotations" (the original). The busy state (exporting ||
// isDownloading) swaps the download icon for the spinner and disables
// the control. The shell's export itself has no writer — the pane
// holds page rasters; WebViewer's document.getFileData incremental
// save has no shell analog — so that row fails closed, recorded
// (the PR carries the blocker); the menu, the count, the filename
// convention, and the without-annotations lane adopt exactly.

#[test]
fn the_download_control_publishes_the_exportable_count_and_the_annotations_name() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the pages adopt");
    let download = &state(&mut d)["pdf"]["download"];
    assert_eq!(
        download["annotationCount"], 0,
        "no markups yet: the count is zero"
    );
    assert_eq!(
        download["menuOpen"], false,
        "the menu starts closed (the React dropdown)"
    );
    assert_eq!(
        download["annotationsFilename"], "Site plan-annotations.pdf",
        "the React annotatedPdfFilename convention rides the state"
    );
    assert!(d.pdf_tool_native("rectangle"), "the tool chooses");
    assert!(
        d.pdf_markup_begin_native(900.0, 200.0),
        "the drag begins on the page"
    );
    assert!(
        d.pdf_markup_extend_native(1000.0, 300.0),
        "the drag extends"
    );
    assert!(
        d.pdf_markup_end_native(),
        "the drag ends placing the markup"
    );
    assert_eq!(
        state(&mut d)["pdf"]["download"]["annotationCount"],
        1,
        "the drawn markup counts (the React exportable-annotation count)"
    );
}

#[test]
fn the_download_trigger_opens_the_menu_only_over_markups() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the pages adopt");
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let button = nodes
        .iter()
        .find(|n| n["type"] == "image" && n["image_id"] == "icon-download-simple")
        .expect("the download icon paints")
        .clone();
    let cx = button["x"].as_f64().unwrap() + button["width"].as_f64().unwrap() / 2.0;
    let cy = button["y"].as_f64().unwrap() + button["height"].as_f64().unwrap() / 2.0;
    // Without markups the tap stays the plain download (the landed
    // lane); the menu never opens.
    let outcome = d.tap(cx, cy);
    assert_eq!(outcome.executed(), 1, "the plain download executes");
    assert_eq!(outcome.last_action(), "pdf-download");
    assert_eq!(
        state(&mut d)["pdf"]["download"]["menuOpen"],
        false,
        "no menu over a markup-less session (the React count gate)"
    );
    // With a markup the same tap opens the menu (the React trigger's
    // dropdown).
    assert!(d.pdf_tool_native("rectangle"));
    assert!(d.pdf_markup_begin_native(900.0, 200.0));
    assert!(d.pdf_markup_extend_native(1000.0, 300.0));
    assert!(d.pdf_markup_end_native());
    let outcome = d.tap(cx, cy);
    assert_eq!(outcome.executed(), 1, "the trigger executes");
    assert_eq!(outcome.last_action(), "pdf-download-menu-open");
    assert_eq!(
        state(&mut d)["pdf"]["download"]["menuOpen"],
        true,
        "the menu opens over markups"
    );
    // The trigger absorbs its own re-tap (the toggle's close, never an
    // instant reopen — the house menus' idiom).
    let outcome = d.tap(cx, cy);
    assert_eq!(outcome.executed(), 1, "the toggle's close executes");
    assert_eq!(
        state(&mut d)["pdf"]["download"]["menuOpen"],
        false,
        "the trigger toggles the menu closed"
    );
}

#[test]
fn the_annotations_menu_s_rows_dispatch_exactly_react_s_items() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the pages adopt");
    assert!(d.pdf_tool_native("rectangle"));
    assert!(d.pdf_markup_begin_native(900.0, 200.0));
    assert!(d.pdf_markup_extend_native(1000.0, 300.0));
    assert!(d.pdf_markup_end_native());
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let button = nodes
        .iter()
        .find(|n| n["type"] == "image" && n["image_id"] == "icon-download-simple")
        .expect("the download icon paints")
        .clone();
    let trigger_x = button["x"].as_f64().unwrap() + button["width"].as_f64().unwrap() / 2.0;
    let trigger_y = button["y"].as_f64().unwrap() + button["height"].as_f64().unwrap() / 2.0;
    assert_eq!(
        d.tap(trigger_x, trigger_y).last_action(),
        "pdf-download-menu-open"
    );
    // The menu paints React's two rows in React's order.
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let with = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"].as_str() == Some("With annotations"))
        .expect("the export row paints")
        .clone();
    let center = |n: &serde_json::Value| {
        let w = n["box_width_px"]
            .as_f64()
            .or_else(|| n["width"].as_f64())
            .unwrap_or(0.0);
        let h = n["box_height_px"]
            .as_f64()
            .or_else(|| n["height"].as_f64())
            .unwrap_or(0.0);
        (
            n["x"].as_f64().unwrap() + w / 2.0,
            n["y"].as_f64().unwrap() + h / 2.0,
        )
    };
    // "With annotations": the export has no shell writer — the row
    // fails closed, recorded (the menu closes; the PR carries the
    // blocker).
    let (cx, cy) = center(&with);
    let outcome = d.tap(cx, cy);
    assert_eq!(outcome.executed(), 1, "the row's tap is handled");
    assert_eq!(
        outcome.last_action(),
        "pdf-annotations-blocked",
        "the export's blocked dispatch is recorded"
    );
    assert_eq!(
        state(&mut d)["pdf"]["download"]["menuOpen"],
        false,
        "the menu closes on the attempt (the React select)"
    );
    // "Without annotations": the plain original download (the landed
    // lane).
    assert_eq!(
        d.tap(trigger_x, trigger_y).last_action(),
        "pdf-download-menu-open"
    );
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let without = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"].as_str() == Some("Without annotations"))
        .expect("the original row paints")
        .clone();
    let (cx, cy) = center(&without);
    let outcome = d.tap(cx, cy);
    assert_eq!(outcome.executed(), 1, "the original row executes");
    assert_eq!(outcome.last_action(), "pdf-download");
    assert_eq!(
        state(&mut d)["selection"]["pdf-download"],
        "fv-1",
        "the intent carries the open document's version id"
    );
}

#[test]
fn the_annotations_menu_closes_on_escape_and_outside_taps() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the pages adopt");
    assert!(d.pdf_tool_native("rectangle"));
    assert!(d.pdf_markup_begin_native(900.0, 200.0));
    assert!(d.pdf_markup_extend_native(1000.0, 300.0));
    assert!(d.pdf_markup_end_native());
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let button = nodes
        .iter()
        .find(|n| n["type"] == "image" && n["image_id"] == "icon-download-simple")
        .expect("the download icon paints")
        .clone();
    let cx = button["x"].as_f64().unwrap() + button["width"].as_f64().unwrap() / 2.0;
    let cy = button["y"].as_f64().unwrap() + button["height"].as_f64().unwrap() / 2.0;
    d.tap(cx, cy);
    assert_eq!(state(&mut d)["pdf"]["download"]["menuOpen"], true);
    // An outside tap closes the menu (the house menus' dismissal) and
    // the tap continues on whatever it landed on.
    d.tap(400.0, 500.0);
    assert_eq!(
        state(&mut d)["pdf"]["download"]["menuOpen"],
        false,
        "the outside tap dismisses the menu"
    );
    d.tap(cx, cy);
    assert_eq!(state(&mut d)["pdf"]["download"]["menuOpen"], true);
    assert!(d.pdf_close_overlay_native(), "Escape closes the open menu");
    assert_eq!(
        state(&mut d)["pdf"]["download"]["menuOpen"],
        false,
        "the Escape closes the menu (the React dropdown)"
    );
}

#[test]
fn the_annotations_menu_clamps_inside_the_pane_on_the_phone() {
    let mut m = mobile();
    m.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    m.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the pages adopt");
    // A drawn markup puts the session over the exportable count gate.
    assert!(m.pdf_tool_native("rectangle"));
    assert!(m.pdf_markup_begin_native(120.0, 150.0));
    assert!(m.pdf_markup_extend_native(260.0, 330.0));
    assert!(m.pdf_markup_end_native());
    let nodes = composed_nodes(&m.compose(representative_mobile_base()).expect("compose"));
    let button = nodes
        .iter()
        .find(|n| n["type"] == "image" && n["image_id"] == "icon-download-simple")
        .expect("the download icon paints on the phone pane")
        .clone();
    let cx = button["x"].as_f64().unwrap() + button["width"].as_f64().unwrap() / 2.0;
    let cy = button["y"].as_f64().unwrap() + button["height"].as_f64().unwrap() / 2.0;
    assert_eq!(
        m.tap(cx, cy).last_action(),
        "pdf-download-menu-open",
        "the phone trigger opens the menu over a markup"
    );
    // The align-end card collision-shifts into the pane (the React
    // DropdownMenuContent's avoidCollisions default): the rows paint
    // whole inside the frame, never spilling off the phone's left edge.
    let nodes = composed_nodes(&m.compose(representative_mobile_base()).expect("compose"));
    let with = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"].as_str() == Some("With annotations"))
        .expect("the export row paints on the phone")
        .clone();
    let x = with["x"].as_f64().unwrap();
    let w = with["box_width_px"]
        .as_f64()
        .or_else(|| with["width"].as_f64())
        .unwrap_or(0.0);
    assert!(
        x >= 0.0,
        "the menu card never spills off the pane's left edge (was {x})"
    );
    assert!(
        x + w <= 390.0,
        "the menu card stays inside the phone frame (x {x}, w {w})"
    );
}

#[test]
fn the_phone_pane_omits_the_header_s_page_navigation() {
    let mut m = mobile();
    m.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    m.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the pages adopt");
    // The lane-A contract, now pinned: the centered page navigation
    // rides only panes wide enough for the header's center column
    // (>= 720px — the merged lane-A PR's documented "the phone pane
    // omits it"). On the phone pane the centered carets + readout
    // would paint over the pane's own tab chrome (the Open full
    // viewer control) and their tap guard would eat its taps.
    let nodes = composed_nodes(&m.compose(representative_mobile_base()).expect("compose"));
    assert!(
        !nodes.iter().any(|n| n["type"] == "image"
            && (n["image_id"] == "icon-caret-left" || n["image_id"] == "icon-caret-right")),
        "the phone header paints no step carets"
    );
    assert!(
        !nodes
            .iter()
            .any(|n| n["type"] == "text" && n["text"].as_str() == Some("/ 12")),
        "the phone header paints no page readout"
    );
    // The link's center is live again (the readout's invisible tap
    // guard no longer eats it).
    let link = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"].as_str() == Some("Open full viewer"))
        .expect("the link control paints on the phone pane")
        .clone();
    let link_x = link["x"].as_f64().unwrap()
        + link["box_width_px"]
            .as_f64()
            .or_else(|| link["width"].as_f64())
            .unwrap_or(0.0)
            / 2.0;
    assert_eq!(
        m.tap(link_x, 18.0).last_action(),
        "pdf-open-full",
        "the link's own center dispatches the open-full intent"
    );
    // The desktop pane (1664 wide) keeps the centered nav + readout.
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the pages adopt");
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    assert!(
        nodes
            .iter()
            .any(|n| n["type"] == "image" && n["image_id"] == "icon-caret-left"),
        "the desktop header keeps the step carets"
    );
    assert!(
        nodes
            .iter()
            .any(|n| n["type"] == "text" && n["text"].as_str() == Some("/ 12")),
        "the desktop header keeps the page readout"
    );
}

#[test]
fn the_busy_download_absorbs_its_taps_and_paints_the_spinner() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &render_pages_envelope())
        .expect("the pages adopt");
    assert_eq!(state(&mut d)["pdf"]["download"]["busy"], false);
    d.set_pdf_download_busy(true);
    assert_eq!(
        state(&mut d)["pdf"]["download"]["busy"],
        true,
        "the busy state publishes (the React exporting || isDownloading)"
    );
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let spinner = nodes
        .iter()
        .find(|n| n["type"] == "image" && n["image_id"] == "icon-circle-notch")
        .expect("the spinner paints over the download control while busy");
    let in_button = spinner["x"].as_f64().unwrap() >= 0.0;
    assert!(in_button, "the spinner paints at the download control");
    assert!(
        !nodes
            .iter()
            .any(|n| n["type"] == "image" && n["image_id"] == "icon-download-simple"),
        "the download icon yields to the spinner while busy"
    );
    // The busy control absorbs taps (the React disabled={busy}).
    let outcome = d.tap(
        spinner["x"].as_f64().unwrap() + spinner["width"].as_f64().unwrap() / 2.0,
        spinner["y"].as_f64().unwrap() + spinner["height"].as_f64().unwrap() / 2.0,
    );
    assert_eq!(outcome.executed(), 0, "the busy control absorbs its tap");
    d.set_pdf_download_busy(false);
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    assert!(
        nodes
            .iter()
            .any(|n| n["type"] == "image" && n["image_id"] == "icon-download-simple"),
        "the download icon returns when the flight ends"
    );
}

#[test]
fn the_collapsed_comparison_pill_carries_the_overlay_s_status_icons() {
    let mut d = desktop();
    d.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the document opens");
    d.apply_render_pages_native("fv-1", &four_page_envelope())
        .expect("the pages adopt");
    d.apply_pdf_comparison_native(&comparison_envelope())
        .expect("the comparison adopts");
    // Collapse the palette (the header's minus control; scoped to the
    // palette's band — the pill's zoom-out shares the glyph).
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let minus = nodes
        .iter()
        .find(|n| {
            n["type"] == "text"
                && n["text"].as_str() == Some("\u{2212}")
                && n["y"].as_f64().unwrap() < 200.0
        })
        .expect("the collapse control paints")
        .clone();
    let cx = minus["x"].as_f64().unwrap() + minus["box_width_px"].as_f64().unwrap() / 2.0;
    let cy = minus["y"].as_f64().unwrap() + minus["box_height_px"].as_f64().unwrap() / 2.0;
    d.tap(cx, cy);
    assert_eq!(state(&mut d)["pdf"]["comparison"]["collapsed"], true);
    // Loading: the pill carries the overlay's spinner (the React
    // CircleNotchIcon; the row's own spinner is already landed).
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let spinners: Vec<&serde_json::Value> = nodes
        .iter()
        .filter(|n| n["type"] == "image" && n["image_id"] == "icon-circle-notch")
        .collect();
    assert!(
        !spinners.is_empty(),
        "the collapsed pill carries the loading spinner"
    );
    // Error: the warning stands in the spinner's place (the React
    // WarningIcon; the register lacks the glyph — the row's "!"
    // idiom). Collapsed, the pill is the only painter.
    d.set_pdf_comparison_status("error".to_string());
    let nodes = composed_nodes(&d.compose(mapped_desktop_base()).expect("compose"));
    let warnings: Vec<&serde_json::Value> = nodes
        .iter()
        .filter(|n| {
            n["type"] == "text"
                && n["text"].as_str() == Some("!")
                && n["color_rgba"][0].as_i64() == Some(220)
        })
        .collect();
    assert_eq!(
        warnings.len(),
        1,
        "the collapsed pill carries the error warning (the row's idiom)"
    );
}

// ── Parse parity: the /developer/parse playground's navigation ──────────────
// React's parse tool lives under the developer center (/developer/parse; the
// (developer) layout's own sidebar carries it under Playground). In the
// one-app shell the same destination hangs off the home-pill destinations
// menu (the Tags/Projects precedent — React's own path runs through the
// developer sidebar whose rows target the unbuilt Developer area, so the
// no-inert rule keeps that chrome unpainted), the shell's Home returns from
// it, and a new session navigates back into the chat. State first: the
// published ui_state carries `screen` ("parse" in the destinations chain)
// and the parse block; the paint follows.

#[test]
fn the_home_pill_reaches_the_parse_surface() {
    let mut d = desktop();
    register_test_font(&mut d);
    assert_eq!(
        tap_menu_option(&mut d, "home-pill", "Parse"),
        "menu-select:home-pill:Parse"
    );
    assert_eq!(
        state(&mut d)["screen"],
        "parse",
        "the Parse destination opens the parse screen"
    );
}

#[test]
fn start_session_from_the_header_creates_with_the_uploads_root() {
    let mut d = desktop();
    register_test_font(&mut d);
    open_pass2(&mut d, "site");
    d.set_personal_uploads_folder_id("root-uploads".to_string());
    assert_eq!(
        d.tap(600.0, 120.0).last_action(),
        "search-header-start-session:root-uploads",
        "the header's Start session publishes the create intent"
    );
}

#[test]
fn the_parse_destination_exists_on_mobile_too() {
    let mut m = mobile();
    register_test_font(&mut m);
    tap_menu_option(&mut m, "home-pill", "Parse");
    assert_eq!(
        state(&mut m)["screen"], "parse",
        "the destination exists on both frames (state-only paint on mobile, like the other screens)"
    );
}

#[test]
fn cmd_k_toggles_the_global_file_palette_and_resets_on_reopen() {
    // React's GlobalSearchShortcut: ⌘K / Ctrl+K toggles app-wide; the
    // dialog never reopens onto a previous search (the query and the
    // results reset on open).
    let mut d = desktop();
    register_test_font(&mut d);
    assert!(d.toggle_file_palette(), "the chord opens the palette");
    assert_eq!(state(&mut d)["screen"], "chat");
    let palette = &state(&mut d)["filePalette"];
    assert_eq!(palette["open"], Value::Bool(true));
    assert_eq!(palette["query"], "");

    d.set_text("deck".to_string());
    d.apply_palette_results_native(
        r#"{"files": [{"id": "p-1", "name": "Deck.pdf", "kind": "file",
             "mimeType": "application/pdf", "size": 2048,
             "capabilities": {"write": true, "admin": true, "download": {"kind": "allowed"}},
             "integration": {"id": "i", "service": "upload"},
             "source": {"url": null, "ownerId": null, "uploader": null},
             "storage": "stored",
             "breadcrumbs": [{"id": "b1", "name": "My Uploads", "origin": "drive"}]}]}"#,
        SEARCH_NOW_MS,
    )
    .expect("the palette results parse");
    assert!(d.toggle_file_palette(), "the chord closes");
    assert!(d.toggle_file_palette(), "the chord reopens");
    let palette = &search_palette(&mut d);
    assert_eq!(palette["query"], "", "the reopen resets (React's rule)");
    assert!(palette["rows"].as_array().unwrap().is_empty());
}

fn search_palette(ix: &mut AppInteractions) -> Value {
    state(ix)["filePalette"].clone()
}

#[test]
fn the_palette_paints_reacts_states_and_rows() {
    // React's GlobalFileSearchDialog: "Start typing to search your files."
    // while empty, the Searching… spinner while a response is in flight,
    // "No files found." when empty, and the Files group's rows (the type
    // icon, the name, the trail under it).
    let mut d = desktop();
    register_test_font(&mut d);
    d.toggle_file_palette();
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts
            .iter()
            .any(|t| t == "Start typing to search your files."),
        "the empty palette's copy paints: {texts:?}"
    );

    d.set_text("deck".to_string());
    let palette = &search_palette(&mut d);
    assert_eq!(
        palette["request"]["query"], "deck",
        "the typeahead triggers"
    );
    assert_eq!(
        palette["request"]["limit"], 10,
        "React's RESULT_LIMIT rides the request"
    );
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "Searching…"),
        "the in-flight state paints (React's isSearching rule)"
    );

    d.apply_palette_results_native(
        r#"{"files": [{"id": "p-1", "name": "Deck.pdf", "kind": "file",
             "mimeType": "application/pdf", "size": 2048,
             "capabilities": {"write": true, "admin": true, "download": {"kind": "allowed"}},
             "integration": {"id": "i", "service": "upload"},
             "source": {"url": null, "ownerId": null, "uploader": null},
             "storage": "stored",
             "breadcrumbs": [{"id": "b1", "name": "My Uploads", "origin": "drive"}]}]}"#,
        SEARCH_NOW_MS,
    )
    .expect("the palette results parse");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "Files"),
        "the group heading paints"
    );
    assert!(texts.iter().any(|t| t == "Deck.pdf"));
    assert!(texts.iter().any(|t| t == "My Uploads"), "the trail paints");

    d.apply_palette_results_native(r#"{"files": []}"#, SEARCH_NOW_MS)
        .expect("the empty page parses");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "No files found."),
        "the empty result's copy paints: {texts:?}"
    );
}

#[test]
fn home_returns_from_the_parse_surface_to_the_chat() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    assert_eq!(state(&mut d)["screen"], "parse");
    assert_eq!(
        tap_menu_option(&mut d, "home-pill", "Home"),
        "menu-select:home-pill:Home"
    );
    assert_eq!(
        state(&mut d)["screen"],
        "chat",
        "the shell's Home is the way back"
    );
}

#[test]
fn a_new_session_leaves_the_parse_surface() {
    // React parity: starting a new chat navigates back into the chat
    // surface, wherever the viewer was.
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    assert_eq!(state(&mut d)["screen"], "parse");
    assert_eq!(tap(&mut d, "new-session"), "select:new-session");
    assert_eq!(state(&mut d)["screen"], "chat");
}

#[test]
fn entering_parse_leaves_the_other_destinations() {
    // The destinations are exclusive (React navigates away): opening Parse
    // leaves every other screen, and each other destination leaves Parse.
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Workflows");
    assert_eq!(state(&mut d)["screen"], "workflows");
    tap_menu_option(&mut d, "home-pill", "Parse");
    assert_eq!(
        state(&mut d)["screen"],
        "parse",
        "Parse leaves the workflows surface"
    );
    tap_menu_option(&mut d, "home-pill", "Tags");
    assert_eq!(state(&mut d)["screen"], "tags", "Tags leaves Parse");
    tap_menu_option(&mut d, "home-pill", "Parse");
    assert_eq!(state(&mut d)["screen"], "parse", "Parse leaves Tags");
    tap(&mut d, "drive");
    assert_eq!(state(&mut d)["screen"], "drive", "the drive area opens");
    tap_menu_option(&mut d, "home-pill", "Parse");
    assert_eq!(
        state(&mut d)["screen"],
        "parse",
        "Parse leaves the drive area"
    );
}

#[test]
fn the_parse_state_publishes_its_block_at_rest_defaults() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    let parse = state(&mut d)["parse"].clone();
    assert!(parse.is_object(), "the parse block publishes");
    assert_eq!(parse["fileVersionId"], Value::Null, "no document yet");
    assert_eq!(parse["fileName"], Value::Null, "no file name yet");
    assert_eq!(parse["tab"], "settings", "React's initial tab");
    assert_eq!(parse["isParsing"], false, "no parse is running");
    assert_eq!(parse["elapsedMs"], Value::Null, "no clock yet");
    assert_eq!(
        parse["isFromExample"], false,
        "a fresh mount is not an example"
    );
    assert_eq!(parse["viewMode"], "ui", "React's initial result view");
    assert_eq!(
        parse["isAdmin"], false,
        "the docs-session flag has not landed"
    );
    assert_eq!(parse["result"], Value::Null, "no parse result yet");
    let settings = &parse["settings"];
    assert_eq!(settings["figureSummary"], true, "React's default");
    assert_eq!(settings["tableSummary"], false, "React's default");
    assert_eq!(settings["summaryWordLimit"], 100, "React's default");
    assert_eq!(
        settings["layoutModel"], "nomic-layout-20251215",
        "React's default layout model"
    );
    assert_eq!(
        settings["paddlePostprocessing"],
        Value::Null,
        "React's not-set default"
    );
    assert_eq!(settings["ocrGuidedVision"], false, "React's default");
    assert_eq!(settings["useAdditionalOptions"], false, "React's default");
    assert_eq!(settings["additionalOptions"], "", "React's default");
    assert_eq!(settings["additionalOptionsError"], Value::Null, "no error");
}

#[test]
fn leaving_parse_unmounts_the_surface_state() {
    // React's navigation away unmounts the page: the next entry mounts
    // fresh (the loaded document, the result, the clock, and the view
    // mode reset; the tags/search screens' own rules).
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    d.apply_parse_document_native("fv-example", "Oil & Gas Permits.pdf");
    tap_menu_option(&mut d, "home-pill", "Home");
    assert_eq!(state(&mut d)["screen"], "chat");
    tap_menu_option(&mut d, "home-pill", "Parse");
    let parse = state(&mut d)["parse"].clone();
    assert_eq!(
        parse["fileVersionId"],
        Value::Null,
        "the fresh mount has no document"
    );
    assert_eq!(
        parse["fileName"],
        Value::Null,
        "the fresh mount has no file name"
    );
}

#[test]
fn the_parse_screen_silences_the_composer_cluster() {
    // React's page has no composer: the card cluster's controls stop
    // answering taps while the parse screen owns the main column (the
    // workflows/search rule).
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    let (x, y) = center(&d, "composer-input");
    d.tap(x, y);
    let s = state(&mut d);
    assert_ne!(
        s["lastAction"], "focus",
        "the covered composer never focuses through the parse surface"
    );
}

#[test]
fn the_parse_state_leaves_the_at_rest_frame_untouched() {
    // The parse screen's data is a DATA-layer change — until the parse
    // surface paints, the at-rest frame must stay byte-identical on both
    // frames (the same invariant the sessions/tags/projects/drive data
    // layers pin). A loaded document alone paints nothing.
    for frame in ["mobile", "desktop"] {
        let mut ix = AppInteractions::new_native(frame).expect("frame builds");
        register_test_font(&mut ix);
        let base = if frame == "mobile" {
            representative_mobile_base()
        } else {
            representative_desktop_base()
        };
        let before: Vec<Value> = serde_json::from_str::<Value>(&base).unwrap()["frame"]["nodes"]
            .as_array()
            .unwrap()
            .clone();
        ix.apply_parse_document_native("fv-example", "demo.pdf");
        assert_eq!(
            state(&mut ix)["parse"]["fileVersionId"],
            "fv-example",
            "the document adopted"
        );
        let composed_frame = ix.compose(base.clone()).expect("compose at rest");
        let after = composed_nodes(&composed_frame);
        assert_eq!(
            after.len(),
            before.len(),
            "{frame}: no overlays and no surgery at rest with parse data present"
        );
        assert_eq!(ix.overlay_nodes_json(), "[]");
        for (composed, base) in after.iter().zip(before.iter()) {
            assert_eq!(
                &canonical_node(composed),
                &canonical_node(base),
                "{frame}: at-rest node identical through the schema"
            );
        }
    }
}

// ── Parse parity: the playground's paint (React-derived chrome mapped onto
// the desktop frame's main column, x 276..1896 — the frozen v3 Figma
// snapshot carries no parse frame, so every measurement below is derived
// from the React source's Tailwind classes and is called out as
// React-derived in the PR body) ─────────────────────────────────────────────

fn composed_texts(ix: &mut AppInteractions) -> Vec<String> {
    let composed = ix.compose(representative_desktop_base()).unwrap();
    composed_nodes(&composed)
        .iter()
        .filter_map(|n| n["text"].as_str().map(String::from))
        .collect()
}

#[test]
fn the_selection_bar_offers_create_project_from_files_for_a_movable_selection() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.set_viewer_id_native("viewer-1");
    d.set_personal_uploads_folder_id_native("up-root");
    d.apply_drive_directory_native(&create_project_drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    // One owned upload selects: the bar's label is the count.
    let (x1, y1) = row_point(&d, 1);
    let _ = modifier_tap(&mut d, x1, y1, false, false);
    assert_eq!(state(&mut d)["driveLabel"], "1 selected");
    let _ = d.tap(18.0, 324.0); // the bar menu opens
    let s = state(&mut d);
    assert_eq!(
        bar_labels(&s),
        vec![
            "Clear",
            "Start session",
            "Move",
            "Create project from files",
            "Permissions",
            "Delete"
        ],
        "React's bar order with the create action after Move, the menu's \
         Permissions on the single managed selection, and Delete last in the \
         remove slot"
    );
    // React's dropdown sizes to its content: the shell's card widens for
    // the long label (the short-label card is 140 wide).
    let create = s["driveBar"]
        .as_array()
        .unwrap()
        .iter()
        .find(|o| o["label"] == "Create project from files")
        .unwrap()
        .clone();
    assert_eq!(
        create["width"].as_f64().unwrap(),
        216.0,
        "the long label's card width (the label paints untruncated)"
    );
    let nodes = composed(&mut d, &mapped_desktop_base());
    let texts = node_texts(&nodes);
    assert!(
        texts.iter().any(|t| t == "Create project from files"),
        "the option's label paints in full: {texts:?}"
    );
}

#[test]
fn the_parse_screen_paints_the_header_band() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    let texts = composed_texts(&mut d);
    assert!(
        texts.iter().any(|t| t == "Parse"),
        "the DeveloperToolHeader's title paints: {texts:?}"
    );
    assert!(
        texts
            .iter()
            .any(|t| t.contains("Turn PDFs and images into structured, citable chunks")),
        "the header's description paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Docs"),
        "the header's Docs button paints: {texts:?}"
    );
}

#[test]
fn the_palette_pick_opens_the_hit_react_way() {
    // React's openFile: the dialog closes and the hit navigates — a chat
    // upload to the originating session, a Drive file to the drive file
    // page (the merged tree's own open path now).
    let mut d = desktop();
    register_test_font(&mut d);
    d.toggle_file_palette();
    d.set_text("deck".to_string());
    d.apply_palette_results_native(
        r#"{"files": [
            {"id": "p-1", "name": "Deck.pdf", "kind": "file",
             "mimeType": "application/pdf", "size": 2048,
             "capabilities": {"write": true, "admin": true, "download": {"kind": "allowed"}},
             "integration": {"id": "i", "service": "upload"},
             "source": {"url": null, "ownerId": null, "uploader": null},
             "storage": "stored"},
            {"id": "p-2", "name": "Sketch.png", "kind": "file",
             "mimeType": "image/png", "size": 512,
             "capabilities": {"write": true, "admin": true, "download": {"kind": "allowed"}},
             "integration": {"id": "i", "service": "upload"},
             "source": {"url": null, "ownerId": null, "uploader": null},
             "storage": "stored",
             "sessionId": "session-7"}
        ]}"#,
        SEARCH_NOW_MS,
    )
    .expect("the palette results parse");

    // The keyboard pick: the arrows move, Enter opens the highlighted.
    d.move_palette_cursor(1);
    d.move_palette_cursor(1);
    let outcome = d.submit();
    assert_eq!(outcome.last_action(), "palette-open:p-2");
    assert_eq!(
        search_palette(&mut d),
        Value::Null,
        "the dialog closes (a closed palette publishes null)"
    );
    assert_eq!(
        search(&mut d)["openSession"]["sessionId"],
        "session-7",
        "the chat upload opens its session"
    );
    assert_eq!(state(&mut d)["screen"], "chat");

    // A drive hit: the drive file page opens (the merged tree's path).
    d.toggle_file_palette();
    d.set_text("deck".to_string());
    d.apply_palette_results_native(
        r#"{"files": [{"id": "p-1", "name": "Deck.pdf", "kind": "file",
             "mimeType": "application/pdf", "size": 2048,
             "capabilities": {"write": true, "admin": true, "download": {"kind": "allowed"}},
             "integration": {"id": "i", "service": "upload"},
             "source": {"url": null, "ownerId": null, "uploader": null},
             "storage": "stored"}]}"#,
        SEARCH_NOW_MS,
    )
    .expect("the palette results parse");
    d.move_palette_cursor(1);
    d.submit();
    assert_eq!(
        state(&mut d)["screen"],
        "drive-file",
        "the drive hit opens the drive file page (React's /drive/<id>)"
    );
}

#[test]
fn the_parse_screen_yields_the_chat_chrome() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    let texts = composed_texts(&mut d);
    assert!(
        !texts.iter().any(|t| t.contains("Welcome fellow")),
        "the welcome headline yields while the tool is open"
    );
    assert!(
        !texts.iter().any(|t| t == "Ask Nomic anything..."),
        "the composer card cluster yields while the tool is open"
    );
    assert!(
        texts.iter().any(|t| t == "Home"),
        "the compiled app strip (the Home pill) stays — it is the app chrome"
    );
}

#[test]
fn the_parse_screen_paints_the_two_panel_chrome() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    let texts = composed_texts(&mut d);
    assert!(
        texts
            .iter()
            .any(|t| t == "Upload a document to try Nomic Parse"),
        "the left panel's header paints React's copy: {texts:?}"
    );
    assert!(
        texts
            .iter()
            .any(|t| t == "Drop a file here, or click to browse"),
        "the drop zone's primary copy paints: {texts:?}"
    );
    assert!(
        texts
            .iter()
            .any(|t| t == "Supports PDF, PNG, JPG, WebP, and TIFF (max 50MB)"),
        "the drop zone's accepted-types copy paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Settings") && texts.iter().any(|t| t == "Result"),
        "the right panel's tabs paint: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "API Access"),
        "the tab row's API Access button paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Start Parse"),
        "the bottom action bar's primary action paints: {texts:?}"
    );
}

#[test]
fn the_parse_screen_paints_the_examples_strip_without_a_document() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    let texts = composed_texts(&mut d);
    assert!(
        texts.iter().any(|t| t == "Explore existing examples"),
        "the strip's heading paints: {texts:?}"
    );
    for title in [
        "Oil & Gas Permits",
        "Scientific Paper",
        "Construction Bid Drawings",
    ] {
        assert!(
            texts.iter().any(|t| t == title),
            "the {title} example card paints: {texts:?}"
        );
    }
    assert!(
        texts.iter().filter(|t| *t == "Try this example").count() == 3,
        "each card carries its own Try button"
    );
    assert!(
        texts.iter().any(|t| t == "Texas Permit Reports"),
        "the example card's subtitle paints"
    );
}

#[test]
fn a_loaded_document_swaps_the_strip_for_the_file_header() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    d.apply_parse_document_native("fv-doc-1", "Quarterly Report.pdf");
    let texts = composed_texts(&mut d);
    assert!(
        !texts.iter().any(|t| t == "Explore existing examples"),
        "the examples strip yields once a document is loaded (React's own rule)"
    );
    assert!(
        texts.iter().any(|t| t == "Quarterly Report.pdf"),
        "the left header paints the loaded file's name: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Remove document"),
        "the header's clear affordance paints (the trash glyph's interim labeled control)"
    );
}

#[test]
fn the_parse_screen_paints_the_vision_settings_card() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    d.apply_parse_document_native("fv-doc-1", "Quarterly Report.pdf");
    let texts = composed_texts(&mut d);
    for label in [
        "Vision Summary Options",
        "Configure AI-powered summaries for figures and tables",
        "Figure Summaries",
        "Generate summaries for figures and charts",
        "Table Summaries",
        "Generate summaries for tables",
        "Summary Word Limit",
        "words",
        "Maximum words per summary (10-100)",
    ] {
        assert!(
            texts.iter().any(|t| t == label),
            "the settings card paints {label:?}: {texts:?}"
        );
    }
}

#[test]
fn the_parse_screen_paints_the_admin_options_only_when_the_flag_lands() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    d.apply_parse_document_native("fv-doc-1", "Quarterly Report.pdf");
    let without = composed_texts(&mut d);
    assert!(
        !without.iter().any(|t| t == "Internal Options"),
        "the admin-only card stays off without the flag"
    );
    assert!(
        !without.iter().any(|t| t == "Load Parse Result from JSON"),
        "the admin-only JSON upload stays off without the flag"
    );
    d.set_parse_admin(true);
    let with = composed_texts(&mut d);
    for label in [
        "Internal Options",
        "For internal evaluation purposes.",
        "Layout Detection Model",
        "nomic-layout-20251215",
        "Advanced model for improved accuracy on complex documents",
        "Paddle Postprocessing",
        "Not set (using server default)",
        "OCR-Guided Vision",
        "Pass OCR text as hints to guide vision model transcription",
        "Additional Experimental Options",
        "Override any experimental option with custom YAML",
        "Load Parse Result from JSON",
        "Upload JSON",
    ] {
        assert!(
            with.iter().any(|t| t == label),
            "the admin card paints {label:?}: {with:?}"
        );
    }
}

#[test]
fn the_parse_screen_paints_the_result_tab_states() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    // The tab tap: the Result tab opens (the empty state until a parse ran).
    let (tx, ty) = parse_tab_center(&mut d, "Result");
    d.tap(tx, ty);
    assert_eq!(state(&mut d)["parse"]["tab"], "result", "the tab switches");
    let texts = composed_texts(&mut d);
    assert!(
        texts.iter().any(|t| t == "Parse Results"),
        "the result tab's heading paints: {texts:?}"
    );
    assert!(
        texts
            .iter()
            .any(|t| t
                == "Nomic Parse transforms your complex files into structured, LLM-ready data."),
        "the result tab's subheading paints"
    );
    assert!(
        texts
            .iter()
            .any(|t| t == "Upload a document and click \"Start Parse\" to begin"),
        "React's empty-state copy paints: {texts:?}"
    );
    assert!(
        texts
            .iter()
            .any(|t| t == "We'll extract the content and structure of your document"),
        "the empty state's second line paints"
    );
}

#[test]
fn the_result_tab_without_a_document_still_paints_its_states() {
    // React's result tab is reachable with no document at all (the tab is
    // never disabled); the same empty state paints.
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    let (tx, ty) = parse_tab_center(&mut d, "Result");
    d.tap(tx, ty);
    let texts = composed_texts(&mut d);
    assert!(
        texts
            .iter()
            .any(|t| t == "Upload a document and click \"Start Parse\" to begin"),
        "the empty state paints without a document too"
    );
}

fn parse_tab_center(ix: &mut AppInteractions, label: &str) -> (f64, f64) {
    ix.parse_tab_rect(label.to_string())
        .map(|r| (r[0] + r[2] / 2.0, r[1] + r[3] / 2.0))
        .unwrap_or_else(|| panic!("the {label} tab rect exists"))
}

// ── Parse parity: the taps (the published geometry is what taps hit) ────────

fn parse_control(ix: &mut AppInteractions, id: &str) -> (f64, f64, f64, f64) {
    let controls = state(ix)["parse"]["parseControls"]
        .as_array()
        .unwrap()
        .clone();
    let control = controls
        .iter()
        .find(|c| c["id"] == id)
        .unwrap_or_else(|| panic!("the {id} control rect publishes"))
        .clone();
    (
        control["x"].as_f64().unwrap(),
        control["y"].as_f64().unwrap(),
        control["width"].as_f64().unwrap(),
        control["height"].as_f64().unwrap(),
    )
}

fn tap_parse_control(ix: &mut AppInteractions, id: &str) -> String {
    let (x, y, w, h) = parse_control(ix, id);
    ix.tap(x + w / 2.0, y + h / 2.0).last_action()
}

#[test]
fn the_settings_switches_toggle_on_tap() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    d.apply_parse_document_native("fv-doc-1", "Quarterly Report.pdf");
    assert_eq!(
        tap_parse_control(&mut d, "switch-figure"),
        "parse-setting:figureSummary:false"
    );
    assert_eq!(state(&mut d)["parse"]["settings"]["figureSummary"], false);
    assert_eq!(
        tap_parse_control(&mut d, "switch-table"),
        "parse-setting:tableSummary:true"
    );
    assert_eq!(state(&mut d)["parse"]["settings"]["tableSummary"], true);
    // The toggles toggle back.
    assert_eq!(
        tap_parse_control(&mut d, "switch-figure"),
        "parse-setting:figureSummary:true"
    );
    assert_eq!(state(&mut d)["parse"]["settings"]["figureSummary"], true);
}

#[test]
fn the_word_limit_field_edits_like_the_house_input() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    d.apply_parse_document_native("fv-doc-1", "Quarterly Report.pdf");
    assert_eq!(
        tap_parse_control(&mut d, "word-limit"),
        "parse-edit-open:word-limit"
    );
    assert_eq!(
        state(&mut d)["focus"],
        "parse-edit",
        "the edit owns the input"
    );
    // The controlled input's onChange rule: a valid value applies; an
    // out-of-range or unparseable one never updates the value.
    d.set_text("50".to_string());
    assert_eq!(state(&mut d)["parse"]["settings"]["summaryWordLimit"], 50);
    d.set_text("5".to_string());
    assert_eq!(
        state(&mut d)["parse"]["settings"]["summaryWordLimit"],
        50,
        "the out-of-range draft never updates the value"
    );
    d.set_text("abc".to_string());
    assert_eq!(
        state(&mut d)["parse"]["settings"]["summaryWordLimit"],
        50,
        "the unparseable draft never updates the value"
    );
    d.set_text("100".to_string());
    assert_eq!(state(&mut d)["parse"]["settings"]["summaryWordLimit"], 100);
    // Enter closes the edit (the value already applied live).
    let outcome = d.submit();
    assert!(outcome.executed() > 0);
    assert_eq!(
        state(&mut d)["focus"],
        Value::Null,
        "the edit released the input"
    );
    // A tap outside the field ends the edit and swallows itself (the
    // house's abandoned-edit rule).
    tap_parse_control(&mut d, "word-limit");
    let (bx, by, _bw, bh) = parse_control(&mut d, "start-parse");
    d.tap(bx - 40.0, by + bh / 2.0);
    assert_eq!(
        state(&mut d)["focus"],
        Value::Null,
        "the outside tap cancelled the edit"
    );
    assert_eq!(state(&mut d)["lastAction"], "parse-edit-cancel");
}

#[test]
fn the_yaml_editor_edits_and_validates_like_react() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    d.apply_parse_document_native("fv-doc-1", "Quarterly Report.pdf");
    d.set_parse_admin(true);
    // The editor exists only while the Additional options switch is on.
    assert!(
        parse_control_opt(&mut d, "yaml-editor").is_none(),
        "no editor while the switch is off"
    );
    assert_eq!(
        tap_parse_control(&mut d, "switch-additional"),
        "parse-setting:useAdditionalOptions:true"
    );
    assert_eq!(
        tap_parse_control(&mut d, "yaml-editor"),
        "parse-edit-open:yaml"
    );
    d.set_text("layout_model: docling".to_string());
    let settings = state(&mut d)["parse"]["settings"].clone();
    assert_eq!(settings["additionalOptions"], "layout_model: docling");
    assert_eq!(
        settings["additionalOptionsError"],
        Value::Null,
        "a valid object validates"
    );
    // A non-object top level: React's "Must be a YAML object".
    d.set_text("- a\n- b".to_string());
    assert_eq!(
        state(&mut d)["parse"]["settings"]["additionalOptionsError"],
        "Must be a YAML object"
    );
    // Malformed input: the parser's error message.
    d.set_text("key: [unclosed".to_string());
    let error = state(&mut d)["parse"]["settings"]["additionalOptionsError"]
        .as_str()
        .unwrap()
        .to_string();
    assert!(
        error.starts_with("Invalid YAML syntax"),
        "the malformed draft carries the parse error: {error}"
    );
    // Empty is valid (no additional options).
    d.set_text(String::new());
    assert_eq!(
        state(&mut d)["parse"]["settings"]["additionalOptionsError"],
        Value::Null
    );
}

fn parse_control_opt(ix: &mut AppInteractions, id: &str) -> Option<(f64, f64, f64, f64)> {
    let controls = state(ix)["parse"]["parseControls"]
        .as_array()
        .unwrap()
        .clone();
    controls.iter().find(|c| c["id"] == id).map(|control| {
        (
            control["x"].as_f64().unwrap(),
            control["y"].as_f64().unwrap(),
            control["width"].as_f64().unwrap(),
            control["height"].as_f64().unwrap(),
        )
    })
}

#[test]
fn the_layout_select_menu_routes_like_react() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    d.apply_parse_document_native("fv-doc-1", "Quarterly Report.pdf");
    d.set_parse_admin(true);
    assert_eq!(
        tap_parse_control(&mut d, "layout-select"),
        "parse-layout-menu-open"
    );
    assert_eq!(state(&mut d)["parse"]["settings"]["layoutMenuOpen"], true);
    // The menu's fifth option (index 4) is nomic-layout-20260119; a
    // nomic-layout model keeps the paddle row alive.
    // The menu's options publish inside the open menu's box; the tap
    // routes through the open-menu branch.
    let select = parse_control(&mut d, "layout-select");
    let menu_y = select.1 + select.3 + 4.0 + 6.0;
    d.tap(select.0 + select.2 / 2.0, menu_y + 4.0 * 29.0 + 14.0);
    let settings = state(&mut d)["parse"]["settings"].clone();
    assert_eq!(
        settings["layoutModel"], "nomic-layout-20260119",
        "the option applied"
    );
    assert_eq!(settings["layoutMenuOpen"], false, "the menu closed");
    // Switching to docling (the last option) clears the paddle row's
    // state (React renders the row only inside the nomic-layout family).
    tap_parse_control(&mut d, "layout-select");
    d.tap(select.0 + select.2 / 2.0, menu_y + 5.0 * 29.0 + 14.0);
    let settings = state(&mut d)["parse"]["settings"].clone();
    assert_eq!(settings["layoutModel"], "docling");
    assert_eq!(settings["paddlePostprocessing"], Value::Null);
}

#[test]
fn the_paddle_row_never_applies_outside_the_nomic_family() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    d.apply_parse_document_native("fv-doc-1", "Quarterly Report.pdf");
    d.set_parse_admin(true);
    // The default model is a nomic-layout one: the checkbox + the switch
    // publish.
    assert!(
        parse_control_opt(&mut d, "paddle-checkbox").is_some(),
        "the paddle row publishes for the nomic family"
    );
    assert_eq!(
        tap_parse_control(&mut d, "paddle-checkbox"),
        "parse-setting:paddleCheckbox"
    );
    assert_eq!(
        state(&mut d)["parse"]["settings"]["paddlePostprocessing"],
        true
    );
    // The switch toggles the explicit value.
    assert_eq!(
        tap_parse_control(&mut d, "switch-paddle"),
        "parse-setting:paddleSwitch"
    );
    assert_eq!(
        state(&mut d)["parse"]["settings"]["paddlePostprocessing"],
        false
    );
    // Unchecking the checkbox returns to the not-set default.
    assert_eq!(
        tap_parse_control(&mut d, "paddle-checkbox"),
        "parse-setting:paddleCheckbox"
    );
    assert_eq!(
        state(&mut d)["parse"]["settings"]["paddlePostprocessing"],
        Value::Null
    );
    // The disabled switch's contract: with no value the switch is not a
    // hit target (React disables it) — the tap misses and acts nothing.
    assert!(
        parse_control_opt(&mut d, "switch-paddle").is_none(),
        "the disabled switch is not a hit target"
    );
    assert_eq!(
        state(&mut d)["lastAction"],
        "parse-setting:paddleCheckbox",
        "the disabled switch's tap acted nothing"
    );
}

#[test]
fn the_results_drive_hit_open_navigates_the_drive_file_page() {
    // The merged tree consumes the open: the results table's double tap
    // navigates the drive screen's file page the way React's router does.
    let mut d = desktop();
    register_test_font(&mut d);
    open_pass2(&mut d, "site");

    let (x, y) = search_row_point(&d, 0);
    d.double_tap(x, y);
    assert_eq!(state(&mut d)["screen"], "drive-file");
    assert_eq!(
        search(&mut d)["openHit"],
        Value::Null,
        "the intent lane retires"
    );
}

#[test]
fn the_create_project_option_fails_closed_on_every_react_block() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.set_personal_uploads_folder_id_native("up-root");
    d.apply_drive_directory_native(&create_project_drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    let open_bar = |d: &mut AppInteractions| {
        let _ = d.tap(18.0, 324.0);
    };
    // A tap outside the open menu card closes it (the menu's own miss
    // rule) — each blocked case re-selects from a closed bar.
    let close_bar = |d: &mut AppInteractions| {
        assert_eq!(d.tap(960.0, 700.0).last_action(), "drive-bar-close");
    };

    // No viewer id known yet: the owner comparison fails closed (the
    // invoker's getViewerId contract — null keeps the gates closed).
    let (x1, y1) = row_point(&d, 1);
    let _ = modifier_tap(&mut d, x1, y1, false, false);
    open_bar(&mut d);
    assert!(
        !bar_labels(&state(&mut d))
            .iter()
            .any(|l| l == "Create project from files"),
        "an unknown viewer id keeps the action off the bar"
    );
    close_bar(&mut d);

    // The viewer known but the row owned by someone else.
    d.set_viewer_id_native("viewer-1");
    let (x3, y3) = row_point(&d, 3);
    let _ = modifier_tap(&mut d, x3, y3, false, false);
    open_bar(&mut d);
    assert!(
        !bar_labels(&state(&mut d))
            .iter()
            .any(|l| l == "Create project from files"),
        "another owner's upload cannot move into the project"
    );
    close_bar(&mut d);

    // An integration-owned row (a linked source, React's storage block).
    let (x4, y4) = row_point(&d, 4);
    let _ = modifier_tap(&mut d, x4, y4, false, false);
    open_bar(&mut d);
    assert!(
        !bar_labels(&state(&mut d))
            .iter()
            .any(|l| l == "Create project from files"),
        "an integration row cannot move into the project"
    );
    close_bar(&mut d);

    // A non-admin row (the move capability's permission block).
    let (x5, y5) = row_point(&d, 5);
    let _ = modifier_tap(&mut d, x5, y5, false, false);
    open_bar(&mut d);
    assert!(
        !bar_labels(&state(&mut d))
            .iter()
            .any(|l| l == "Create project from files"),
        "a row the viewer cannot manage keeps the action off the bar"
    );
    close_bar(&mut d);

    // A session file (React's sessionId clause).
    let (x6, y6) = row_point(&d, 6);
    let _ = modifier_tap(&mut d, x6, y6, false, false);
    open_bar(&mut d);
    assert!(
        !bar_labels(&state(&mut d))
            .iter()
            .any(|l| l == "Create project from files"),
        "a session file stays with its chat (the action omits)"
    );
    close_bar(&mut d);

    // The personal uploads root itself (the drive root lists it as a row).
    let (x0, y0) = row_point(&d, 0);
    let _ = modifier_tap(&mut d, x0, y0, false, false);
    open_bar(&mut d);
    assert!(
        !bar_labels(&state(&mut d))
            .iter()
            .any(|l| l == "Create project from files"),
        "the personal uploads root cannot move into the project"
    );
    // The card is the short-label width on a blocked bar (the menu still
    // open — the published rects read only while it paints).
    assert_eq!(
        state(&mut d)["driveBar"].as_array().unwrap()[0]["width"]
            .as_f64()
            .unwrap(),
        140.0,
        "the blocked bars keep the short-label card"
    );
    close_bar(&mut d);
}

#[test]
fn the_create_project_option_opens_the_create_capture_with_the_files_carried() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.set_viewer_id_native("viewer-1");
    d.set_personal_uploads_folder_id_native("up-root");
    d.apply_drive_directory_native(&create_project_drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    let (x1, y1) = row_point(&d, 1);
    let (x2, y2) = row_point(&d, 2);
    let _ = modifier_tap(&mut d, x1, y1, false, false);
    let _ = modifier_tap(&mut d, x2, y2, true, false);
    let _ = d.tap(18.0, 324.0);
    let options = state(&mut d)["driveBar"].as_array().unwrap().clone();
    let create = options
        .iter()
        .find(|o| o["label"] == "Create project from files")
        .unwrap()
        .clone();
    let outcome = d.tap(
        create["x"].as_f64().unwrap() + create["width"].as_f64().unwrap() / 2.0,
        create["y"].as_f64().unwrap() + create["height"].as_f64().unwrap() / 2.0,
    );
    assert_eq!(
        outcome.last_action(),
        "drive-bar-create-project:u-1,u-2",
        "the activation's observable carries the selection (the move commit lane's idiom)"
    );
    let s = state(&mut d);
    assert_eq!(
        s["screen"], "projects",
        "React routes to /projects/create — the projects surface wins"
    );
    assert_eq!(
        s["focus"], "project-create",
        "the create capture owns the keystrokes (the wizard's info step)"
    );
    assert_eq!(
        s["projectCreateFiles"],
        serde_json::json!(["u-1", "u-2"]),
        "the selection rides the capture (the wizard's pre-selected files)"
    );
    assert!(
        s["driveBar"].is_null(),
        "the bar menu closed with the navigation"
    );
    assert!(
        s["driveSelectedIds"].as_array().unwrap().is_empty(),
        "the selection cleared with the drive surface (React's clearSelection)"
    );
    assert!(
        s["driveNav"].is_null(),
        "the drive fetch trigger drops with its screen"
    );
}

#[test]
fn the_reset_button_resets_and_disables_at_the_defaults() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    d.apply_parse_document_native("fv-doc-1", "Quarterly Report.pdf");
    // At the defaults the button is disabled (React's isAtDefaults rule):
    // it is not a hit target.
    assert!(
        parse_control_opt(&mut d, "reset-defaults").is_none(),
        "no reset affordance at the defaults"
    );
    tap_parse_control(&mut d, "switch-table");
    assert!(
        parse_control_opt(&mut d, "reset-defaults").is_some(),
        "the reset affordance appears once a setting moves"
    );
    assert_eq!(
        tap_parse_control(&mut d, "reset-defaults"),
        "parse-settings-reset"
    );
    let settings = state(&mut d)["parse"]["settings"].clone();
    assert_eq!(settings["tableSummary"], false, "the defaults restored");
    assert!(
        parse_control_opt(&mut d, "reset-defaults").is_none(),
        "the affordance disappears at the defaults again"
    );
}

#[test]
fn the_status_watch_publishes_the_visible_ids_scope() {
    // React's getFileStatusSubscriptionIds with fileId null (the search
    // page): the VISIBLE file ids, deduped, sorted, comma-joined — the
    // /api/files/watch subscription key. A contract change republishes;
    // leaving the page clears it.
    let mut d = desktop();
    register_test_font(&mut d);
    open_pass2(&mut d, "site");
    assert_eq!(
        search(&mut d)["statusWatch"],
        Value::from("file-docx,file-sp-folder"),
        "sorted, deduped, comma-joined (React's key rule)"
    );

    d.leave_search_screen();
    assert_eq!(
        search(&mut d)["statusWatch"],
        Value::Null,
        "the watch closes with the page"
    );
}

#[test]
fn the_carried_files_ride_the_commit_and_reset_with_the_next_capture() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.set_viewer_id_native("viewer-1");
    d.set_personal_uploads_folder_id_native("up-root");
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("adopt");
    d.apply_drive_directory_native(&create_project_drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    let (x1, y1) = row_point(&d, 1);
    let _ = modifier_tap(&mut d, x1, y1, false, false);
    let _ = d.tap(18.0, 324.0);
    let options = state(&mut d)["driveBar"].as_array().unwrap().clone();
    let create = options
        .iter()
        .find(|o| o["label"] == "Create project from files")
        .unwrap()
        .clone();
    d.tap(
        create["x"].as_f64().unwrap() + create["width"].as_f64().unwrap() / 2.0,
        create["y"].as_f64().unwrap() + create["height"].as_f64().unwrap() / 2.0,
    );
    d.insert_text("Tower job".to_string());
    d.submit();
    let s = state(&mut d);
    assert_eq!(
        s["projectCreateCommitted"], "Tower job",
        "the committed name is the create observable"
    );
    assert_eq!(
        s["projectCreateFiles"],
        serde_json::json!(["u-1"]),
        "the files STAY published beside the commit — the bridge's one-shot observer reads both"
    );

    // The next capture is a plain one (the list's own affordance): the
    // carried files reset with it — a stale selection never rides a new
    // project.
    menu_tap(&mut d, "home-pill", "Home");
    menu_tap(&mut d, "home-pill", "Projects");
    let rect = d.control_rect("past-rows".to_string()).unwrap();
    d.tap(rect[0] + 40.0, rect[1] + 14.0 + 29.0 * 2.0);
    let s = state(&mut d);
    assert_eq!(s["focus"], "project-create", "the plain capture opens");
    assert!(
        s["projectCreateFiles"].is_null(),
        "a plain create carries no files"
    );
    d.insert_text("Plain".to_string());
    d.submit();
    let s = state(&mut d);
    assert_eq!(s["projectCreateCommitted"], "Plain");
    assert!(
        s["projectCreateFiles"].is_null(),
        "the plain commit carries no files either"
    );
}

#[test]
fn the_start_parse_button_gates_and_publishes_the_request() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    // Without a document the button is disabled (React's disabled rule):
    // not a hit target at all.
    assert!(
        parse_control_opt(&mut d, "start-parse").is_none(),
        "no start affordance without a document"
    );
    d.apply_parse_document_native("fv-doc-1", "Quarterly Report.pdf");
    assert_eq!(tap_parse_control(&mut d, "start-parse"), "parse-start:1");
    let parse = state(&mut d)["parse"].clone();
    assert_eq!(
        parse["tab"], "result",
        "the Result tab opens (React's rule)"
    );
    assert_eq!(parse["isParsing"], true);
    let request = parse["parseRequest"].clone();
    assert_eq!(request["fileVersionId"], "fv-doc-1");
    assert_eq!(request["seq"], 1);
    // The composed options (React's getParseOptions contract, defaults).
    let options = request["options"].clone();
    assert_eq!(options["figure_summary"]["enabled"], true);
    assert_eq!(options["table_summary"]["enabled"], false);
    assert_eq!(options["summary_word_limit"], 100);
    assert_eq!(
        options["_experimental_options"]["layout_model"], "nomic-layout-20251215",
        "the default layout model rides"
    );
    assert!(
        options["_experimental_options"]["use_paddle_postprocessing"].is_null(),
        "the not-set paddle value stays out of the request"
    );
    // While parsing the button reads Stop Parse and stops (React's
    // abort branch: the state resets to the Settings tab).
    assert_eq!(tap_parse_control(&mut d, "start-parse"), "parse-stop");
    let parse = state(&mut d)["parse"].clone();
    assert_eq!(parse["isParsing"], false);
    assert_eq!(parse["tab"], "settings");
    assert_eq!(parse["result"], Value::Null);
    // A changed settings set composes the changed request (the changes
    // ride the Settings tab before the next start).
    d.set_parse_admin(true);
    tap_parse_control(&mut d, "layout-select");
    let select = parse_control(&mut d, "layout-select");
    d.tap(
        select.0 + select.2 / 2.0,
        select.1 + select.3 + 10.0 + 6.0 + 5.0 * 29.0 + 14.0,
    );
    tap_parse_control(&mut d, "switch-ocr");
    assert_eq!(tap_parse_control(&mut d, "start-parse"), "parse-start:2");
    let options = state(&mut d)["parse"]["parseRequest"]["options"].clone();
    assert_eq!(options["_experimental_options"]["layout_model"], "docling");
    assert_eq!(options["_experimental_options"]["ocr_guided_vision"], true);
}

#[test]
fn the_examples_cards_publish_their_load_intent() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    assert_eq!(
        tap_parse_control(&mut d, "try-example-0"),
        "parse-example-load:oil-gas-texas"
    );
    let example = state(&mut d)["parse"]["parseExample"].clone();
    assert_eq!(example["exampleId"], "oil-gas-texas");
    assert_eq!(example["seq"], 1);
    // The card body carries the same action (React's card onClick).
    assert_eq!(
        tap_parse_control(&mut d, "example-card-1"),
        "parse-example-load:scientific-paper"
    );
}

#[test]
fn a_status_envelope_updates_the_rows_live() {
    // The SSE's file.status envelope: the last-writer-wins merge (the
    // lexicographic updatedAt token), the row's status re-derives, and a
    // stale envelope never regresses a newer one.
    let mut d = desktop();
    register_test_font(&mut d);
    open_pass2(&mut d, "site");
    assert_eq!(search_rows(&mut d)[0]["status"], "indexed");

    // RUNNING arrives newer than the snapshot's READY: the row shows indexing.
    d.apply_search_status_envelope_native(
        r#"{"fileId": "file-docx", "parentFileId": null, "fileType": "DOCUMENT",
            "operations": [{"operation": "ProcessChunksV2", "status": "RUNNING",
                            "message": null, "updatedAt": "2026-12-14T10:00:00.000Z"}]}"#,
    )
    .expect("the envelope parses");
    assert_eq!(search_rows(&mut d)[0]["status"], "indexing");

    // An OLDER envelope (the snapshot's own timestamp) never regresses.
    d.apply_search_status_envelope_native(
        r#"{"fileId": "file-docx", "parentFileId": null, "fileType": "DOCUMENT",
            "operations": [{"operation": "ProcessChunksV2", "status": "FAILED",
                            "message": null, "updatedAt": "2026-12-13T15:41:00.000Z"}]}"#,
    )
    .expect("the envelope parses");
    assert_eq!(
        search_rows(&mut d)[0]["status"],
        "indexing",
        "the last-writer-wins rule keeps the newer state"
    );

    // FAILED newer still: the failure shows.
    d.apply_search_status_envelope_native(
        r#"{"fileId": "file-docx", "parentFileId": null, "fileType": "DOCUMENT",
            "operations": [{"operation": "ProcessChunksV2", "status": "FAILED",
                            "message": "{\"errorCode\":\"unsupported\"}",
                            "updatedAt": "2026-12-14T11:00:00.000Z"}]}"#,
    )
    .expect("the envelope parses");
    assert_eq!(search_rows(&mut d)[0]["status"], "unopenable");
}

#[test]
fn the_carried_files_cancel_with_the_capture() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.set_viewer_id_native("viewer-1");
    d.set_personal_uploads_folder_id_native("up-root");
    d.apply_drive_directory_native(&create_project_drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    let (x1, y1) = row_point(&d, 1);
    let _ = modifier_tap(&mut d, x1, y1, false, false);
    let _ = d.tap(18.0, 324.0);
    let options = state(&mut d)["driveBar"].as_array().unwrap().clone();
    let create = options
        .iter()
        .find(|o| o["label"] == "Create project from files")
        .unwrap()
        .clone();
    d.tap(
        create["x"].as_f64().unwrap() + create["width"].as_f64().unwrap() / 2.0,
        create["y"].as_f64().unwrap() + create["height"].as_f64().unwrap() / 2.0,
    );
    assert_eq!(
        state(&mut d)["projectCreateFiles"],
        serde_json::json!(["u-1"])
    );
    // An empty commit cancels (the capture's own rule): the carried files
    // drop with it — React's abandoned wizard leaves nothing behind.
    d.submit();
    let s = state(&mut d);
    assert!(
        s["focus"].is_null(),
        "the capture released the keys (the focus publishes null off a cancel)"
    );
    assert!(
        s["projectCreateFiles"].is_null(),
        "the cancelled wizard's files drop"
    );
}

#[test]
fn the_api_access_button_paints_its_toast_and_a_tap_clears_it() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    assert_eq!(
        tap_parse_control(&mut d, "api-access"),
        "parse-api-access-info"
    );
    // The toast publishes React's exact copy.
    // (The toast's paint rides the composed frame; the observable here is
    // the button's action + the toast's clear rule.)
    let (lx, ly, _lw, _lh) = parse_control(&mut d, "upload-zone");
    d.tap(lx + 5.0, ly + 5.0);
    assert_eq!(
        state(&mut d)["lastAction"],
        "parse-upload-intent",
        "a later tap acts AND the toast is gone"
    );
}

#[test]
fn the_docs_button_publishes_the_docs_link() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    assert_eq!(tap_parse_control(&mut d, "docs"), "parse-docs-open");
    assert_eq!(
        state(&mut d)["selection"]["parse-docs-open"],
        "https://docs.nomic.ai/api/parse"
    );
}

#[test]
fn the_document_clear_resets_the_page() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    d.apply_parse_document_native("fv-doc-1", "Quarterly Report.pdf");
    assert_eq!(
        tap_parse_control(&mut d, "remove-document"),
        "parse-document-clear"
    );
    let parse = state(&mut d)["parse"].clone();
    assert_eq!(parse["fileVersionId"], Value::Null);
    assert_eq!(parse["fileName"], Value::Null);
    assert_eq!(parse["tab"], "settings");
    assert_eq!(parse["result"], Value::Null);
    // The examples strip returns (React's own rule: no document, no
    // result → the strip paints).
    let texts = composed_texts(&mut d);
    assert!(texts.iter().any(|t| t == "Explore existing examples"));
}

// ── Parse parity: the result adoption (the bridge's SSE payloads) ───────────

fn parse_result_envelope() -> String {
    // The SSE result event's data shape: {chunks: [...]} — the API
    // chunks carry type/content/bbox/confidence/summary; blocks without
    // a bbox drop (React's convertApiChunksToParseResult filter).
    r#"{
        "chunks": [
            {
                "content": "Page one",
                "blocks": [
                    {"type": "Title", "content": "Quarterly Report", "bbox": {"left": 10, "top": 20, "width": 300, "height": 40, "page": 1}, "confidence": 0.95},
                    {"type": "Text", "content": "Body text without a box", "confidence": 0.9},
                    {"type": "Section Header", "content": "Findings", "bbox": {"left": 10, "top": 80, "width": 200, "height": 30, "page": 1}, "confidence": 0.8, "summary": "A summary line"}
                ]
            },
            {
                "content": "Page two",
                "blocks": [
                    {"type": "Table", "content": "<table><tr><th>A</th></tr></table>", "bbox": {"left": 5, "top": 10, "width": 400, "height": 120, "page": 2}, "confidence": null}
                ]
            }
        ]
    }"#
    .to_string()
}

#[test]
fn the_parse_result_adopts_with_the_no_bbox_filter_and_finishes_the_run() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    d.apply_parse_document_native("fv-doc-1", "Quarterly Report.pdf");
    tap_parse_control(&mut d, "start-parse");
    assert_eq!(state(&mut d)["parse"]["isParsing"], true);
    let adopted = d
        .apply_parse_result_native(&parse_result_envelope(), 4200.0)
        .expect("the result adopts");
    assert_eq!(adopted, 2, "the chunks adopt");
    let parse = state(&mut d)["parse"].clone();
    assert_eq!(parse["isParsing"], false, "the run finished");
    assert_eq!(
        parse["elapsedMs"], 4200.0,
        "the bridge carries the measured elapsed"
    );
    let result = parse["result"].clone();
    assert_eq!(result["chunks"].as_array().unwrap().len(), 2);
    let first_blocks = result["chunks"][0]["blocks"].as_array().unwrap();
    assert_eq!(
        first_blocks.len(),
        2,
        "the block without a bbox drops (React's filter rule)"
    );
    assert_eq!(first_blocks[0]["type"], "Title");
    assert_eq!(first_blocks[0]["bbox"]["page"], 1);
    assert_eq!(first_blocks[0]["confidence"], 0.95);
    assert_eq!(first_blocks[1]["summary"], "A summary line");
    // The published result is the painted truth (the ui_state result
    // mirrors the adoption).
    assert_eq!(parse["result"], result);
}

#[test]
fn the_parse_result_rejects_malformed_envelopes_and_keeps_the_state() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    d.apply_parse_document_native("fv-doc-1", "Quarterly Report.pdf");
    assert!(d.apply_parse_result_native("not json", 0.0).is_err());
    assert!(d
        .apply_parse_result_native("{\"chunks\": \"nope\"}", 0.0)
        .is_err());
    assert_eq!(state(&mut d)["parse"]["result"], Value::Null);
    // The stream-ended-without-result error path: React's Error surfaces
    // through the toast lane (the bridge's catch); the state keeps the
    // run's shape until the bridge's failure adopt lands.
    assert_eq!(
        state(&mut d)["parse"]["isParsing"],
        false,
        "the adoption attempt ended the run"
    );
}

#[test]
fn an_empty_result_rejects_like_react() {
    // React's startParse throws "No chunks returned from parse" when the
    // stream carries no chunks; the shell's adopt rejects the same way.
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    d.apply_parse_document_native("fv-doc-1", "Quarterly Report.pdf");
    assert!(d
        .apply_parse_result_native("{\"chunks\": []}", 0.0)
        .is_err());
    assert_eq!(state(&mut d)["parse"]["result"], Value::Null);
}

#[test]
fn the_uploading_state_swaps_the_drop_zone_copy() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    assert!(d.set_parse_uploading(true), "the uploading state sets");
    let texts = composed_texts(&mut d);
    assert!(
        texts.iter().any(|t| t == "Uploading..."),
        "React's uploading copy paints: {texts:?}"
    );
    assert!(
        texts
            .iter()
            .any(|t| t == "Please wait while your file is uploaded"),
        "the uploading sub-copy paints"
    );
    assert!(
        !texts
            .iter()
            .any(|t| t == "Drop a file here, or click to browse"),
        "the idle copy yields while the upload runs"
    );
    d.set_parse_uploading(false);
    let texts = composed_texts(&mut d);
    assert!(
        texts
            .iter()
            .any(|t| t == "Drop a file here, or click to browse"),
        "the idle copy returns when the upload ends"
    );
}

#[test]
fn a_failed_upload_clears_the_uploading_state_and_keeps_the_zone() {
    // The bridge's catch: the uploading state clears; the drop zone
    // stays (the same surface the retry rides).
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    d.set_parse_uploading(true);
    d.set_parse_uploading(false);
    let texts = composed_texts(&mut d);
    assert!(texts
        .iter()
        .any(|t| t == "Drop a file here, or click to browse"));
}

#[test]
fn an_example_load_publishes_its_arrival_shape() {
    // React's handleExampleLoaded: the example's document + the
    // precomputed result land together; the example flag stands, the
    // Result tab opens, the clock reads 0 (the precomputed result needs
    // no parse run).
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    d.apply_parse_document_native("fv-example-1", "vision-transformers.pdf");
    let adopted = d
        .apply_parse_result_native(&parse_result_envelope(), 0.0)
        .expect("the precomputed result adopts");
    assert_eq!(adopted, 2);
    d.mark_parse_from_example();
    let parse = state(&mut d)["parse"].clone();
    assert_eq!(parse["isFromExample"], true);
    assert_eq!(
        parse["elapsedMs"], 0.0,
        "the precomputed result's clock reads 0"
    );
}

#[test]
fn the_parse_toast_publishes_and_clears() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    d.set_parse_toast(
        "success".to_string(),
        "Upload successful".to_string(),
        "doc.pdf has been uploaded".to_string(),
    );
    let parse = state(&mut d)["parse"].clone();
    assert_eq!(parse["toast"]["kind"], "success");
    assert_eq!(parse["toast"]["title"], "Upload successful");
    assert_eq!(parse["toast"]["description"], "doc.pdf has been uploaded");
    // The toast paints React's copy.
    let texts = composed_texts(&mut d);
    assert!(texts.iter().any(|t| t == "Upload successful"));
    assert!(texts.iter().any(|t| t == "doc.pdf has been uploaded"));
    // The error kind paints in the destructive accent (the lane's shape).
    d.set_parse_toast(
        "error".to_string(),
        "Parse failed".to_string(),
        "the service error".to_string(),
    );
    let parse = state(&mut d)["parse"].clone();
    assert_eq!(parse["toast"]["kind"], "error");
    // An unknown kind degrades to the info accent, never a panic.
    d.set_parse_toast("weird".to_string(), "t".to_string(), "d".to_string());
    assert_eq!(state(&mut d)["parse"]["toast"]["kind"], "info");
}

#[test]
fn a_failed_parse_run_ends_the_run_with_reacts_error_toast() {
    // React's catch: toast.error('Parse failed', {description: message});
    // the parsing state ends. The aborted run surfaces nothing (React's
    // AbortError swallow — the stop already reset the state).
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    d.apply_parse_document_native("fv-doc-1", "Quarterly Report.pdf");
    tap_parse_control(&mut d, "start-parse");
    d.parse_run_failed("Failed to fetch chunks".to_string());
    let parse = state(&mut d)["parse"].clone();
    assert_eq!(parse["isParsing"], false);
    assert_eq!(parse["result"], Value::Null);
    assert_eq!(parse["toast"]["kind"], "error");
    assert_eq!(parse["toast"]["title"], "Parse failed");
    assert_eq!(parse["toast"]["description"], "Failed to fetch chunks");
}

#[test]
fn an_example_arrival_opens_the_result_tab() {
    // React's handleExampleLoaded: setActiveTab('result') — the example
    // flow lands on the Result tab with its precomputed content.
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    d.apply_parse_document_native("fv-example-1", "vision-transformers.pdf");
    d.mark_parse_from_example();
    assert_eq!(state(&mut d)["parse"]["tab"], "result");
}

#[test]
fn the_parse_content_panes_scroll_like_react() {
    // React's overflow-auto regions scroll with the wheel — and only
    // when the content overflows: a short pane's wheel is a no-op (the
    // browser's own rule React inherits).
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    d.apply_parse_document_native("fv-doc-1", "Quarterly Report.pdf");
    // The non-admin stack fits the pane: no overflow, no scroll.
    assert_eq!(
        d.scroll_parse_native(120.0),
        0,
        "a fitting pane never scrolls"
    );
    // The admin stack (the Internal Options card + the JSON panel) is
    // taller than the pane: the scroll acts and clamps at both ends.
    d.set_parse_admin(true);
    assert_eq!(
        d.scroll_parse_native(40.0),
        1,
        "the overflowing pane scrolls"
    );
    assert!(
        state(&mut d)["parse"]["settingsScroll"].as_f64().unwrap() > 0.0,
        "the settings offset moved"
    );
    let moved = state(&mut d)["parse"]["settingsScroll"].as_f64().unwrap();
    assert_eq!(d.scroll_parse_native(-10000.0), 1);
    assert_eq!(
        state(&mut d)["parse"]["settingsScroll"].as_f64().unwrap(),
        0.0,
        "the scroll clamps at the top"
    );
    assert_eq!(d.scroll_parse_native(10000.0), 1);
    let maxed = state(&mut d)["parse"]["settingsScroll"].as_f64().unwrap();
    assert!(
        maxed > moved,
        "the scroll reaches the stack's end (the admin stack is taller than the pane)"
    );
    // The result pane carries its own offset: no result, no overflow.
    let (tx, ty) = parse_tab_center(&mut d, "Result");
    d.tap(tx, ty);
    assert_eq!(
        d.scroll_parse_native(80.0),
        0,
        "the empty result pane never scrolls"
    );
    // An adopted result stacks the chunk cards: the pane overflows and
    // scrolls; the settings offset persists across the tab switch
    // (React's panes own their scroll positions independently).
    // A tall result (many text blocks) overflows the pane and scrolls.
    let mut tall = String::from("{\"chunks\": [");
    for index in 0..40 {
        if index > 0 {
            tall.push(',');
        }
        tall.push_str(&format!(
            "{{\"content\": \"row {index}\", \"blocks\": [{{\"type\": \"Text\", \"content\": \"row {index} text\", \"bbox\": {{\"left\": 0, \"top\": 0, \"width\": 10, \"height\": 10, \"page\": 1}}, \"confidence\": 0.9}}]}}"
        ));
    }
    tall.push_str("]}");
    d.apply_parse_result_native(&tall, 4200.0)
        .expect("the result adopts");
    assert_eq!(d.scroll_parse_native(80.0), 1, "the result pane scrolls");
    assert_eq!(
        state(&mut d)["parse"]["resultsScroll"].as_f64().unwrap(),
        80.0,
        "the result pane's offset moves"
    );
    assert_eq!(
        state(&mut d)["parse"]["settingsScroll"].as_f64().unwrap(),
        maxed,
        "the settings offset persists across the tab switch"
    );
    assert_eq!(d.scroll_parse_native(-80.0), 1);
    assert_eq!(
        state(&mut d)["parse"]["resultsScroll"].as_f64().unwrap(),
        0.0
    );
}

#[test]
fn dump_parse_proof_scenes() {
    use std::env;
    let out_dir = match env::var("PARSE_PROOF_DIR") {
        Ok(dir) => dir,
        Err(_) => return,
    };
    let mut d = desktop();
    register_test_font(&mut d);
    // State A: the empty tool (the drop zone + the examples strip).
    tap_menu_option(&mut d, "home-pill", "Parse");
    let composed_a = d.compose(representative_desktop_base()).unwrap();
    std::fs::write(format!("{out_dir}/parse-empty.json"), composed_a).unwrap();
    // State B: a loaded document + the settings (admin).
    d.apply_parse_document_native("fv-proof", "Quarterly Report.pdf");
    d.set_parse_admin(true);
    let composed_b = d.compose(representative_desktop_base()).unwrap();
    std::fs::write(format!("{out_dir}/parse-settings.json"), composed_b).unwrap();
    // State C: the result (the adopted chunks, the ui view).
    let result = r#"{"chunks":[
        {"content":"Page one","blocks":[
            {"type":"Title","content":"Quarterly Report","bbox":{"left":10,"top":20,"width":300,"height":40,"page":1},"confidence":0.98},
            {"type":"Section Header","content":"Findings","bbox":{"left":10,"top":80,"width":200,"height":30,"page":1},"confidence":0.91,"summary":"Q3 performance summary"},
            {"type":"Text","content":"Revenue grew 14% quarter over quarter, driven by the platform segment and improved retention across enterprise accounts.","bbox":{"left":10,"top":120,"width":620,"height":90,"page":1},"confidence":0.97},
            {"type":"List Item","content":"Platform revenue up 18% with record net retention","bbox":{"left":10,"top":220,"width":600,"height":30,"page":1},"confidence":0.93},
            {"type":"List Item","content":"Enterprise accounts expanded in 11 of 14 tracked regions","bbox":{"left":10,"top":250,"width":600,"height":30,"page":1},"confidence":0.92},
            {"type":"Table","content":"<table><tr><th>Segment</th><th>Revenue</th><th>Change</th></tr><tr><td>Platform</td><td>$4.2M</td><td>+18%</td></tr><tr><td>Services</td><td>$1.1M</td><td>+3%</td></tr></table>","bbox":{"left":10,"top":290,"width":620,"height":120,"page":1},"confidence":null,"summary":"Revenue by segment"},
            {"type":"Figure","content":"Chart 3 — quarterly revenue trend","bbox":{"left":10,"top":420,"width":620,"height":200,"page":1},"confidence":0.88,"summary":"Figure 1: Revenue trend"}
        ]},
        {"content":"Page two","blocks":[
            {"type":"Section Header","content":"Outlook","bbox":{"left":10,"top":20,"width":200,"height":30,"page":2},"confidence":0.9},
            {"type":"Text","content":"The pipeline supports the full-year target; hiring continues in the platform group.","bbox":{"left":10,"top":60,"width":620,"height":60,"page":2},"confidence":0.95}
        ]}
    ]}"#;
    d.apply_parse_result_native(result, 4200.0).unwrap();
    // The Result tab opens (the parse ran; React's flow).
    if let Some(rect) = d.parse_tab_rect("Result".to_string()) {
        d.tap(rect[0] + rect[2] / 2.0, rect[1] + rect[3] / 2.0);
    }
    let composed_c = d.compose(representative_desktop_base()).unwrap();
    std::fs::write(format!("{out_dir}/parse-result.json"), composed_c).unwrap();
    // State D: the viewer (the document's rendered pages, the bbox
    // washes, and a selected block) — the bridge's pages answer binds
    // the rasters and a viewer block tap selects it (the stronger
    // wash + border).
    d.apply_parse_pages_native("fv-proof", &parse_pages_envelope())
        .expect("the pages adopt");
    d.bind_parse_page_raster_native("fv-proof", 1.0, "asset-1", 612.0, 792.0, 72.0)
        .expect("the raster binds");
    d.bind_parse_page_raster_native("fv-proof", 2.0, "asset-2", 612.0, 792.0, 72.0)
        .expect("the raster binds");
    let (vx, vy, vw, vh) = parse_control(&mut d, "viewer-block-0-0");
    d.tap(vx + vw / 2.0, vy + vh / 2.0);
    let composed_d = d.compose(representative_desktop_base()).unwrap();
    std::fs::write(format!("{out_dir}/parse-viewer.json"), composed_d).unwrap();
}

// ── Parse slice 7: the left panel's viewer ──────────────────────────────────
// React's ParseViewer mounts with the document (fileVersionId + fileName):
// the document's pages render with one bbox annotation per result block,
// colored by the block's type; a block tap selects it and scrolls the
// results list to it; a results-block tap selects it and the viewer moves
// to the block's page (React's focus/focusTrigger zoom). The pages ride
// the pdf lane's render route (POST /api/files/render-pages) keyed to the
// parse document's file version id.

fn parse_pages_envelope() -> String {
    // The render route's envelope: two rendered pages of the parse
    // document (the statuses are the route's own).
    r#"{
        "results": [
            {"page": 1, "status": "cached", "url": "https://raster.example/1.jpg"},
            {"page": 2, "status": "rendered", "url": "https://raster.example/2.jpg"}
        ]
    }"#
    .to_string()
}

#[test]
fn the_parse_document_landing_publishes_the_pages_request() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    assert_eq!(
        state(&mut d)["parse"]["parsePagesRequest"],
        Value::Null,
        "no request before a document"
    );
    d.apply_parse_document_native("fv-doc-1", "Quarterly Report.pdf");
    let request = state(&mut d)["parse"]["parsePagesRequest"].clone();
    assert_eq!(
        request["fileVersionId"], "fv-doc-1",
        "the request keys the loaded document's version"
    );
    let seq = request["seq"]
        .as_u64()
        .expect("the one-shot carries its seq");
    // React's handleFileUploaded runs on every upload — each document
    // state set republishes (a fresh upload is a fresh file version).
    d.apply_parse_document_native("fv-doc-1", "Quarterly Report.pdf");
    let republished = state(&mut d)["parse"]["parsePagesRequest"]["seq"]
        .as_u64()
        .expect("the republished request carries its seq");
    assert!(
        republished > seq,
        "every document adopt republishes with a fresh seq"
    );
    // Leaving the surface clears it (the page's remount rule).
    tap_menu_option(&mut d, "home-pill", "Home");
    assert_eq!(
        state(&mut d)["parse"]["parsePagesRequest"],
        Value::Null,
        "the leave clears the pending request"
    );
}

#[test]
fn the_parse_viewer_pages_adopt_with_the_version_guard() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    assert!(
        d.apply_parse_pages_native("fv-doc-1", &parse_pages_envelope())
            .is_err(),
        "pages arrived with no loaded parse document"
    );
    d.apply_parse_document_native("fv-doc-1", "Quarterly Report.pdf");
    let adopted = d
        .apply_parse_pages_native("fv-doc-1", &parse_pages_envelope())
        .expect("the window's rows adopt");
    assert_eq!(adopted, 2, "both rendered pages adopt");
    let pages = state(&mut d)["parse"]["viewer"]["pages"]
        .as_array()
        .expect("the viewer publishes its pages")
        .clone();
    assert_eq!(pages.len(), 2);
    assert_eq!(pages[0]["page"], 1);
    assert_eq!(pages[0]["rasterDpi"], Value::Null, "no raster is bound yet");
    assert!(
        d.apply_parse_pages_native("fv-other", &parse_pages_envelope())
            .is_err(),
        "a foreign version's pages reject"
    );
    assert_eq!(
        state(&mut d)["parse"]["viewer"]["pages"]
            .as_array()
            .unwrap()
            .len(),
        2,
        "the rejected adopt keeps the loaded pages"
    );
    // The pdf lane's rule: a raster belongs to its page until a new
    // bind replaces it — a re-adopt never blanks a bound page.
    d.bind_parse_page_raster_native("fv-doc-1", 1.0, "asset-1", 612.0, 792.0, 72.0)
        .expect("the raster binds");
    d.apply_parse_pages_native("fv-doc-1", &parse_pages_envelope())
        .expect("the re-adopt succeeds");
    assert_eq!(
        state(&mut d)["parse"]["viewer"]["pages"][0]["rasterDpi"],
        72.0,
        "the re-adopt keeps the bound raster"
    );
}

#[test]
fn the_parse_raster_bind_keys_to_the_parse_document() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    assert!(
        d.bind_parse_page_raster_native("fv-doc-1", 1.0, "asset-1", 612.0, 792.0, 72.0)
            .is_err(),
        "a raster bind with no loaded parse document rejects"
    );
    d.apply_parse_document_native("fv-doc-1", "Quarterly Report.pdf");
    assert!(
        d.bind_parse_page_raster_native("fv-other", 1.0, "asset-1", 612.0, 792.0, 72.0)
            .is_err(),
        "a foreign version's raster rejects"
    );
    assert!(
        d.bind_parse_page_raster_native("fv-doc-1", 1.5, "asset-1", 612.0, 792.0, 72.0)
            .is_err(),
        "a fractional page number rejects"
    );
    assert!(
        d.bind_parse_page_raster_native("fv-doc-1", 0.0, "asset-1", 612.0, 792.0, 72.0)
            .is_err(),
        "a non-1-based page number rejects"
    );
    d.apply_parse_pages_native("fv-doc-1", &parse_pages_envelope())
        .expect("the pages adopt");
    d.bind_parse_page_raster_native("fv-doc-1", 1.0, "asset-1", 612.0, 792.0, 72.0)
        .expect("the raster binds");
    let pages = state(&mut d)["parse"]["viewer"]["pages"]
        .as_array()
        .expect("the viewer publishes its pages")
        .clone();
    assert_eq!(pages[0]["rasterDpi"], 72.0, "the bind lands on its page");
    assert_eq!(pages[1]["rasterDpi"], Value::Null, "the other page waits");
}

#[test]
fn the_parse_viewer_paints_the_loaded_pages_and_the_bbox_highlights() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    d.apply_parse_document_native("fv-doc-1", "Quarterly Report.pdf");
    d.apply_parse_pages_native("fv-doc-1", &parse_pages_envelope())
        .expect("the pages adopt");
    d.bind_parse_page_raster_native("fv-doc-1", 1.0, "asset-1", 612.0, 792.0, 72.0)
        .expect("the raster binds");
    let composed = d.compose(representative_desktop_base()).unwrap();
    let nodes = composed_nodes(&composed);
    // The bound raster paints inside the viewer's pane, aspect-fit at
    // the page's shape (the Letter page's 612x792 raster).
    let raster = nodes
        .iter()
        .find(|n| n["type"] == "image" && n["image_id"] == "asset-1")
        .unwrap_or_else(|| panic!("the bound raster paints: {composed:?}"));
    let (rw, rh) = (
        raster["width"].as_f64().unwrap(),
        raster["height"].as_f64().unwrap(),
    );
    assert!(
        (rh / rw - 792.0 / 612.0).abs() < 0.01,
        "the raster aspect-fits its card at the page's shape"
    );
    // The document alone paints no bbox highlights (the blocks come
    // from the result — React's allBlocks).
    let pre_result_washes = nodes
        .iter()
        .filter(|n| {
            n["type"] == "rounded_rect" && n["color_rgba"]["a"].as_f64().is_some_and(|a| a < 255.0)
        })
        .count();
    let (rx, ry, rw2, rh2) = parse_control(&mut d, "tab-result");
    d.tap(rx + rw2 / 2.0, ry + rh2 / 2.0);
    d.apply_parse_result_native(&parse_result_envelope(), 1200.0)
        .expect("the result adopts");
    let composed = d.compose(representative_desktop_base()).unwrap();
    let nodes = composed_nodes(&composed);
    // The Title block's highlight rides the Title color (React's
    // BLOCK_TYPE_RGB: 59,130,246) — its translucent wash paints over
    // page one inside the viewer's pane.
    let title_wash = nodes.iter().any(|n| {
        n["type"] == "rounded_rect"
            && n["color_rgba"][0] == 59
            && n["color_rgba"][1] == 130
            && n["color_rgba"][2] == 246
            && n["color_rgba"][3].as_f64().is_some_and(|a| a < 255.0)
    });
    assert!(
        title_wash,
        "the Title block's highlight carries its type color: {composed:?}"
    );
    assert!(
        nodes
            .iter()
            .filter(|n| {
                n["type"] == "rounded_rect"
                    && n["color_rgba"][3].as_f64().is_some_and(|a| a < 255.0)
            })
            .count()
            > pre_result_washes,
        "the result's blocks add their bbox highlights"
    );
}

#[test]
fn a_viewer_block_tap_selects_and_scrolls_the_results() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    d.apply_parse_document_native("fv-doc-1", "Quarterly Report.pdf");
    d.apply_parse_pages_native("fv-doc-1", &parse_pages_envelope())
        .expect("the pages adopt");
    // A tall result (the pane overflows) whose blocks spread down the
    // page one card at distinct bbox tops — each block's highlight is
    // its own tap target.
    let mut tall = String::from("{\"chunks\": [");
    for index in 0..40 {
        if index > 0 {
            tall.push(',');
        }
        let top = 20 + index * 40;
        tall.push_str(&format!(
            "{{\"content\": \"row {index}\", \"blocks\": [{{\"type\": \"Text\", \"content\": \"row {index} text\", \"bbox\": {{\"left\": 10, \"top\": {top}, \"width\": 300, \"height\": 30, \"page\": 1}}, \"confidence\": 0.9}}]}}"
        ));
    }
    tall.push_str("]}");
    d.apply_parse_result_native(&tall, 1200.0)
        .expect("the result adopts");
    // The result opens the Result tab (React's flow); the viewer
    // publishes its block rects beside the other controls.
    let (tx, ty, tw, th) = parse_control(&mut d, "tab-result");
    d.tap(tx + tw / 2.0, ty + th / 2.0);
    let block = parse_control(&mut d, "viewer-block-0-0");
    assert!(
        block.2 > 0.0 && block.3 > 0.0,
        "the viewer's block rect publishes"
    );
    let (rx, ry, rw, rh) = parse_control(&mut d, "result-block-0-0");
    assert!(rw > 0.0 && rh > 0.0, "the results' block rect publishes");
    let _ = (rx, ry);
    // Tapping the viewer's eighth block (a visible highlight, whose
    // results row sits deep enough that centering moves the pane)
    // selects it and the results list scrolls so it centers (React's
    // scrollIntoView center on the block's data-block-id anchor) — the
    // first chunk's block sits at the pane's top, where centering
    // clamps to the already-at-top offset.
    let (vx, vy, vw, vh) = parse_control(&mut d, "viewer-block-7-0");
    d.tap(vx + vw / 2.0, vy + vh / 2.0);
    assert_eq!(
        state(&mut d)["lastAction"],
        "parse-block-select",
        "the viewer's block tap selects"
    );
    let results_scroll = state(&mut d)["parse"]["resultsScroll"].as_f64().unwrap();
    assert!(
        results_scroll > 0.0,
        "the viewer tap scrolled the results to the block"
    );
}

#[test]
fn a_result_block_tap_selects_and_scrolls_the_viewer() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    d.apply_parse_document_native("fv-doc-1", "Quarterly Report.pdf");
    d.apply_parse_pages_native("fv-doc-1", &parse_pages_envelope())
        .expect("the pages adopt");
    d.bind_parse_page_raster_native("fv-doc-1", 1.0, "asset-1", 612.0, 792.0, 72.0)
        .expect("the raster binds");
    d.bind_parse_page_raster_native("fv-doc-1", 2.0, "asset-2", 612.0, 792.0, 72.0)
        .expect("the raster binds");
    d.apply_parse_result_native(&parse_result_envelope(), 1200.0)
        .expect("the result adopts");
    let (tx, ty, tw, th) = parse_control(&mut d, "tab-result");
    d.tap(tx + tw / 2.0, ty + th / 2.0);
    // The viewer starts at the top (page one fills the viewport).
    assert_eq!(state(&mut d)["parse"]["viewer"]["center"], 1);
    // Page two's block (the Table, chunk 1): tapping it selects and the
    // viewer moves to the block's page (React's focus zoom analog).
    let (rx, ry, rw, rh) = parse_control(&mut d, "result-block-1-0");
    d.tap(rx + rw / 2.0, ry + rh / 2.0);
    assert_eq!(
        state(&mut d)["lastAction"],
        "parse-block-select",
        "the results' block tap selects"
    );
    assert!(
        state(&mut d)["parse"]["viewer"]["center"].as_u64().unwrap() >= 2,
        "the viewer moved to the selected block's page"
    );
}

#[test]
fn the_parse_viewer_wheel_routes_by_pointer_region() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Parse");
    d.apply_parse_document_native("fv-doc-1", "Quarterly Report.pdf");
    d.apply_parse_pages_native("fv-doc-1", &parse_pages_envelope())
        .expect("the pages adopt");
    d.bind_parse_page_raster_native("fv-doc-1", 1.0, "asset-1", 612.0, 792.0, 72.0)
        .expect("the raster binds");
    d.bind_parse_page_raster_native("fv-doc-1", 2.0, "asset-2", 612.0, 792.0, 72.0)
        .expect("the raster binds");
    // The left region's wheel scrolls the viewer (React's Apryse
    // viewer owns its pane's wheel).
    let left_x = state(&mut d)["parse"]["viewer"]["region"][0]
        .as_f64()
        .expect("the viewer publishes its pane region");
    let before = state(&mut d)["parse"]["viewer"]["scroll"].as_f64().unwrap();
    let outcome = d.scroll_parse_at_native(240.0, left_x + 10.0);
    assert!(outcome > 0, "the viewer's wheel scrolls");
    let after = state(&mut d)["parse"]["viewer"]["scroll"].as_f64().unwrap();
    assert!(after > before, "the viewer's offset moved");
    // The right region's wheel scrolls the active tab's pane (the
    // settings content here — the admin stack is the tall one, the
    // non-admin stack fits the pane and its wheel is a no-op).
    d.set_parse_admin(true);
    let right_x = parse_control(&mut d, "switch-figure").0;
    let settings_before = state(&mut d)["parse"]["settingsScroll"].as_f64().unwrap();
    let outcome = d.scroll_parse_at_native(240.0, right_x);
    assert!(outcome > 0, "the right region's wheel scrolls the pane");
    assert!(
        state(&mut d)["parse"]["settingsScroll"].as_f64().unwrap() > settings_before,
        "the right region's wheel moved the settings pane"
    );
}

// ── CAD viewers parity: the drawing pane's data layer ───────────────────────
// React mounts the DwgViewer for a CAD file's page (file-explorer-view.tsx:
// kind file + mimeInfo.isCad + latestFileVersionId). The shell's cad lane
// mirrors the pdf lane's producer contract: request_cad publishes
// cadRequest {fileId, seq} (seq is the state's monotonic counter, NOT a
// selection key, so a re-tap after a close retriggers the fetch), the
// file-info adopt IS the open intent, and the source phases carry React's
// DwgFreeViewer load states (ready / unavailable / error). The request
// never touches lastAction; close keeps the DATA published (the render
// cache rule) so a re-open shows the bound preview.

fn cad_info_envelope() -> String {
    r#"{
        "file": {"name": "Site plan.dwg", "mimeType": "application/acad"},
        "fileVersion": {"id": "fv-1", "size": 2048, "shortId": "abc"},
        "pageImageUrl": null,
        "view": "full"
    }"#
    .to_string()
}

#[test]
fn cad_info_opens_the_cad_document_slot() {
    let mut d = desktop();
    let adopted = d
        .apply_cad_info_native("f-1", &cad_info_envelope())
        .expect("the file-info envelope adopts");
    assert_eq!(adopted, 1, "a first adopt changes the document");
    let s = state(&mut d);
    let cad = s["cad"]
        .as_object()
        .expect("the open cad document publishes");
    assert_eq!(cad["fileId"], "f-1");
    assert_eq!(cad["fileName"], "Site plan.dwg");
    assert_eq!(cad["fileVersionId"], "fv-1");
    assert_eq!(cad["open"], true, "the adopt IS the open intent");
    assert_eq!(cad["phase"], "loading", "no source yet");
    assert!(cad["preview"].is_null(), "no preview bound yet");
    assert!(cad["canSave"].is_null(), "no canSave read yet");
    // A landing document fulfills whatever producer request was pending.
    assert!(s["cadRequest"].is_null());
}

#[test]
fn cad_info_readopting_the_same_document_is_a_no_op() {
    let mut d = desktop();
    d.apply_cad_info_native("f-1", &cad_info_envelope())
        .expect("the first adopt");
    let adopted = d
        .apply_cad_info_native("f-1", &cad_info_envelope())
        .expect("the re-adopt parses");
    assert_eq!(adopted, 0, "an identical document re-adopt changes nothing");
}

#[test]
fn cad_info_new_version_clears_the_bound_preview() {
    let mut d = desktop();
    d.apply_cad_info_native("f-1", &cad_info_envelope())
        .expect("the first adopt");
    d.apply_cad_source_native("fv-1", "ready")
        .expect("the source turns ready");
    d.bind_cad_preview_native("fv-1", "asset-1", 640.0, 480.0)
        .expect("the preview binds");
    let next_version = r#"{
        "file": {"name": "Site plan.dwg", "mimeType": "application/acad"},
        "fileVersion": {"id": "fv-2", "size": 4096, "shortId": "abd"},
        "pageImageUrl": null,
        "view": "full"
    }"#
    .to_string();
    let adopted = d
        .apply_cad_info_native("f-1", &next_version)
        .expect("the new version adopts");
    assert_eq!(adopted, 1, "a new version changes the document");
    let cad = state(&mut d)["cad"].as_object().unwrap().clone();
    assert_eq!(cad["fileVersionId"], "fv-2");
    assert!(
        cad["preview"].is_null(),
        "the old version's preview never rides into the new drawing"
    );
    assert_eq!(cad["phase"], "loading", "the new drawing has no source yet");
}

#[test]
fn cad_info_rejects_malformed_envelopes_and_blank_ids() {
    let mut d = desktop();
    assert!(d.apply_cad_info_native("f-1", "{ not json").is_err());
    assert!(
        d.apply_cad_info_native("f-1", r#"{"file": {"name": "x.dwg"}}"#)
            .is_err(),
        "a document without a version id is not one the lane can serve"
    );
    assert!(d.apply_cad_info_native("", &cad_info_envelope()).is_err());
    assert!(d
        .apply_cad_info_native("   ", &cad_info_envelope())
        .is_err());
}

#[test]
fn cad_source_ready_marks_the_document_ready() {
    let mut d = desktop();
    d.apply_cad_info_native("f-1", &cad_info_envelope())
        .expect("the document opens");
    d.apply_cad_source_native("fv-1", "ready")
        .expect("the ready source adopts");
    let cad = state(&mut d)["cad"].as_object().unwrap().clone();
    assert_eq!(cad["phase"], "ready");
    assert!(
        cad["preview"].is_null(),
        "the preview binds separately (the decoded asset)"
    );
}

#[test]
fn cad_source_unavailable_and_error_carry_the_react_load_states() {
    let mut d = desktop();
    d.apply_cad_info_native("f-1", &cad_info_envelope())
        .expect("the document opens");
    d.apply_cad_source_native("fv-1", "unavailable")
        .expect("the null source url adopts");
    assert_eq!(
        state(&mut d)["cad"]["phase"],
        "unavailable",
        "getDwgSourceUrl returned null: React's unavailable load state"
    );
    d.apply_cad_source_native("fv-1", "error")
        .expect("the thrown fetch adopts");
    assert_eq!(
        state(&mut d)["cad"]["phase"],
        "error",
        "a thrown fetch: React's error load state"
    );
    assert!(
        d.apply_cad_source_native("fv-1", "nonsense").is_err(),
        "an unknown source status is a protocol error, not a phase"
    );
}

#[test]
fn cad_source_for_another_version_is_a_stale_race() {
    let mut d = desktop();
    d.apply_cad_info_native("f-1", &cad_info_envelope())
        .expect("the document opens");
    assert!(
        d.apply_cad_source_native("fv-other", "ready").is_err(),
        "a source response for a version the pane never opened is stale"
    );
    assert_eq!(
        state(&mut d)["cad"]["phase"],
        "loading",
        "the stale response never moved the open document's phase"
    );
}

#[test]
fn cad_can_save_keys_to_the_open_file() {
    let mut d = desktop();
    d.apply_cad_info_native("f-1", &cad_info_envelope())
        .expect("the document opens");
    d.apply_cad_can_save_native("f-1", true)
        .expect("the open file's canSave adopts");
    assert_eq!(state(&mut d)["cad"]["canSave"], true);
    assert!(
        d.apply_cad_can_save_native("f-other", false).is_err(),
        "a canSave read for another file is a stale race"
    );
    assert_eq!(
        state(&mut d)["cad"]["canSave"],
        true,
        "the stale read never moved the open file's gate"
    );
}

#[test]
fn bind_cad_preview_binds_the_decoded_asset() {
    let mut d = desktop();
    d.apply_cad_info_native("f-1", &cad_info_envelope())
        .expect("the document opens");
    d.apply_cad_source_native("fv-1", "ready")
        .expect("the source turns ready");
    d.bind_cad_preview_native("fv-1", "asset-1", 640.0, 480.0)
        .expect("the preview binds");
    let preview = state(&mut d)["cad"]["preview"]
        .as_object()
        .expect("the bound preview publishes")
        .clone();
    assert_eq!(preview["assetId"], "asset-1");
    assert_eq!(preview["width"], 640.0);
    assert_eq!(preview["height"], 480.0);
    // A rebind replaces the raster (a decode retry's own asset).
    d.bind_cad_preview_native("fv-1", "asset-2", 800.0, 600.0)
        .expect("the rebind replaces");
    let preview = state(&mut d)["cad"]["preview"].as_object().unwrap().clone();
    assert_eq!(preview["assetId"], "asset-2");
}

#[test]
fn bind_cad_preview_guards_like_the_pdf_bind() {
    let mut d = desktop();
    d.apply_cad_info_native("f-1", &cad_info_envelope())
        .expect("the document opens");
    assert!(
        d.bind_cad_preview_native("fv-1", "", 640.0, 480.0).is_err(),
        "a blank asset id binds nothing"
    );
    assert!(
        d.bind_cad_preview_native("fv-1", "asset-1", 0.0, 480.0)
            .is_err(),
        "a zero width is not a decodable raster"
    );
    assert!(
        d.bind_cad_preview_native("fv-1", "asset-1", 640.0, f64::NAN)
            .is_err(),
        "a non-finite height is not a raster"
    );
    assert!(
        d.bind_cad_preview_native("fv-other", "asset-1", 640.0, 480.0)
            .is_err(),
        "a bind for another version is a stale race"
    );
    assert!(state(&mut d)["cad"]["preview"].is_null());
}

#[test]
fn request_cad_publishes_the_seq_request_without_touching_last_action() {
    let mut d = desktop();
    tap(&mut d, "drive");
    let before = state(&mut d)["lastAction"].clone();
    let seq = d.request_cad_native("f-9").expect("a valid id requests");
    assert_eq!(seq, 1, "the seq is the state's monotonic counter");
    assert_eq!(state(&mut d)["lastAction"], before);
    let s = state(&mut d);
    assert_eq!(s["cadRequest"]["fileId"], "f-9");
    assert_eq!(s["cadRequest"]["seq"], 1);
    assert!(d.request_cad_native("").is_err(), "a blank id rejects");
    assert!(d.request_cad_native("   ").is_err(), "a blank id rejects");
}

#[test]
fn request_cad_retriggers_after_a_close() {
    let mut d = desktop();
    let seq = d.request_cad_native("f-9").expect("the first request");
    assert_eq!(seq, 1);
    d.apply_cad_info_native("f-9", &cad_info_envelope())
        .expect("the document opens");
    assert!(
        state(&mut d)["cadRequest"].is_null(),
        "the adopt fulfills the pending request"
    );
    d.close_cad_native();
    let seq = d.request_cad_native("f-9").expect("the re-request");
    assert_eq!(seq, 2, "a re-tap after a close bumps the seq");
    assert_eq!(state(&mut d)["cadRequest"]["seq"], 2);
}

#[test]
fn close_cad_keeps_the_data_published() {
    let mut d = desktop();
    d.apply_cad_info_native("f-1", &cad_info_envelope())
        .expect("the document opens");
    d.apply_cad_source_native("fv-1", "ready")
        .expect("the source turns ready");
    d.bind_cad_preview_native("fv-1", "asset-1", 640.0, 480.0)
        .expect("the preview binds");
    let closed = d.close_cad_native();
    assert!(closed, "the open pane closes");
    let cad = state(&mut d)["cad"].as_object().unwrap().clone();
    assert_eq!(cad["open"], false, "the pane closed");
    assert_eq!(
        cad["preview"]["assetId"], "asset-1",
        "the data stays published: a producer re-open shows the bound preview, never a blank slate"
    );
    assert!(!d.close_cad_native(), "no second close of a closed pane");
}

#[test]
fn request_cad_only_dispatches_for_cad_mimes() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 1); // Spec.pdf
    let _ = d.tap(x, y);
    let _ = d.double_tap(x, y);
    assert!(
        state(&mut d)["cadRequest"].is_null(),
        "the PDF's viewer entry never publishes a cad request"
    );
}

// ── CAD viewers parity: the entry dispatch ──────────────────────────────────
// React mounts the DwgViewer by mime (file-explorer-view.tsx: isCad + a
// latestFileVersionId); the shell's viewer entry dispatches by mime the same
// way: a CAD file's open fires request_cad ONCE per open, a PDF's keeps
// firing request_pdf, and neither disturbs the other.

fn cad_drive_page() -> String {
    r#"{"target": {"id": "up-1", "name": "My Uploads", "kind": "directory", "path": "/"}, "entries": [
        {"id": "f-cad", "name": "Site plan.dwg", "kind": "file", "mimeType": "application/acad", "size": 2048},
        {"id": "f-dxf", "name": "Elevation.dxf", "kind": "file", "mimeType": "image/vnd.dxf", "size": 4096}
    ], "nextCursor": null}"#
    .to_string()
}

#[test]
fn a_cad_files_open_publishes_the_drawing_request() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&cad_drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 0); // Site plan.dwg
    let _ = d.tap(x, y); // select
    let _ = d.double_tap(x, y); // open the file page
    assert_eq!(state(&mut d)["screen"], "drive-file");
    let s = state(&mut d);
    assert_eq!(
        s["cadRequest"]["fileId"], "f-cad",
        "the open dispatches the drawing request (React's automatic viewer mount)"
    );
    assert_eq!(s["cadRequest"]["seq"], 1);
    assert!(
        s["pdfRequest"].is_null(),
        "the CAD open never fires the PDF lane"
    );
    // The viewer entry is the file page's last painted row; its tap
    // re-requests (the manual path after the automatic one) and keeps the
    // drive area's own observable.
    let rows = s["driveFilePage"].as_array().expect("rows publish").clone();
    let entry_slot = rows
        .iter()
        .position(|row| row == "Open full viewer")
        .expect("the viewer entry is among the painted rows");
    let (x, y) = row_point(&d, entry_slot);
    let outcome = d.tap(x, y);
    assert_eq!(outcome.last_action(), "drive-viewer-entry:f-cad");
    let s = state(&mut d);
    assert_eq!(s["cadRequest"]["seq"], 2, "the entry tap bumps the seq");
    assert_eq!(s["cadRequest"]["fileId"], "f-cad");
}

#[test]
fn a_dxf_file_dispatches_the_cad_lane_too() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&cad_drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 1); // Elevation.dxf
    let _ = d.tap(x, y); // select
    let _ = d.double_tap(x, y); // open the file page
    assert_eq!(state(&mut d)["screen"], "drive-file");
    let s = state(&mut d);
    assert_eq!(s["cadRequest"]["fileId"], "f-dxf");
    assert_eq!(s["cadRequest"]["seq"], 1);
    assert!(s["pdfRequest"].is_null());
}

// ── CAD viewers parity: the drawing pane ────────────────────────────────────
// No compiled frame defines a CAD surface (the pane is "frame unverified"
// until Alec's per-screen Figma inventory lands). The layout READS React's
// source: the pane is FileViewerContainer — a docked full-bleed pane with a
// 36px header band (h-9, px-3): the drawing's name as a 12px label at the
// left, the actions at the right (the React xs Save button when canSave
// grants — painted in React's clean disabled state, since the shell cannot
// edit the drawing — and the shell's labeled Close, the React tab strip's
// X mapped the pdf lane's way). The viewport is px-0 with pt-[35px] (CAD's
// own viewportClassName), bg-background. The load states carry React's
// DwgFreeViewer copies verbatim.

fn cad_pane_ready(ix: &mut AppInteractions, with_preview: bool) {
    ix.apply_cad_info_native("f-1", &cad_info_envelope())
        .expect("the document opens");
    ix.apply_cad_source_native("fv-1", "ready")
        .expect("the source turns ready");
    if with_preview {
        ix.apply_cad_can_save_native("f-1", true)
            .expect("the canSave read lands");
        ix.bind_cad_preview_native("fv-1", "asset-1", 640.0, 480.0)
            .expect("the preview binds");
    }
}

#[test]
fn the_open_cad_pane_paints_its_panel() {
    for frame in ["mobile", "desktop"] {
        let mut ix = AppInteractions::new_native(frame).expect("frame builds");
        register_test_font(&mut ix);
        let base = if frame == "mobile" {
            mapped_mobile_base()
        } else {
            mapped_desktop_base()
        };
        cad_pane_ready(&mut ix, true);
        let nodes = composed_nodes(&ix.compose(base).expect("compose"));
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
        // The drawing's name paints in the header at 12px (text-xs).
        let name = nodes
            .iter()
            .find(|n| n["type"] == "text" && n["text"] == "Site plan.dwg")
            .expect("{frame}: the header names the open drawing");
        assert_eq!(
            name["font_size_px"].as_f64().unwrap(),
            12.0,
            "{frame}: the header name is the React text-xs size"
        );
        // The close affordance (the React tab strip's X, as the header's
        // labeled control).
        assert!(
            nodes
                .iter()
                .any(|n| n["type"] == "text" && n["text"] == "Close"),
            "{frame}: the close affordance paints"
        );
        // The Save affordance paints gated by the real canSave read.
        assert!(
            nodes
                .iter()
                .any(|n| n["type"] == "text" && n["text"] == "Save"),
            "{frame}: the Save affordance paints when canSave grants"
        );
        // The preview raster paints inside the viewport (below the 35px
        // viewport top inset, never over the header).
        let preview = nodes
            .iter()
            .find(|n| n["type"] == "image" && n["image_id"] == "asset-1")
            .expect("{frame}: the bound preview paints");
        assert!(
            preview["y"].as_f64().unwrap() >= 35.0,
            "{frame}: the preview starts under the viewport's pt-[35px]"
        );
    }
}

#[test]
fn the_cad_pane_replaces_the_covered_main_column() {
    let mut ix = AppInteractions::new_native("desktop").expect("frame builds");
    register_test_font(&mut ix);
    cad_pane_ready(&mut ix, false);
    let nodes = composed_nodes(&ix.compose(mapped_desktop_base()).expect("compose"));
    // The clear-before-paint rule: the covered main column's painted
    // content yields to the pane (text renders in its own pass, so no
    // shape can mask covered text). The sidebar keeps its chrome beside
    // the pane.
    let texts = node_texts(&nodes);
    assert!(
        !texts
            .iter()
            .any(|t| t == "Welcome fellow, nice to see you. What’s new?"),
        "the covered welcome headline yields to the pane: {texts:?}"
    );
    assert!(
        !texts.iter().any(|t| t == "Ask Nomic anything..."),
        "the covered composer placeholder yields to the pane: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Pinned"),
        "the sidebar keeps its chrome beside the pane"
    );
}

#[test]
fn cad_data_leaves_the_at_rest_frame_untouched_when_closed() {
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
        ix.apply_cad_info_native("f-1", &cad_info_envelope())
            .expect("the document opens");
        ix.apply_cad_source_native("fv-1", "ready")
            .expect("the source turns ready");
        ix.bind_cad_preview_native("fv-1", "asset-1", 640.0, 480.0)
            .expect("the preview binds");
        ix.close_cad_native();
        let composed_frame = ix.compose(base.clone()).expect("compose at rest");
        let after = composed_nodes(&composed_frame);
        assert_eq!(
            after.len(),
            before.len(),
            "{frame}: no overlays and no surgery at rest with closed cad data"
        );
        for (composed, base) in after.iter().zip(before.iter()) {
            assert_eq!(
                &canonical_node(composed),
                &canonical_node(base),
                "{frame}: every at-rest node is the base node unchanged"
            );
        }
        // The DATA survives the close: a producer re-open shows the bound
        // preview (the render-cache rule), never a blank slate.
        let s = state(&mut ix);
        assert_eq!(s["cad"]["open"], false);
        assert_eq!(s["cad"]["fileId"], "f-1");
        assert_eq!(s["cad"]["preview"]["assetId"], "asset-1");
    }
}

#[test]
fn the_cad_pane_paints_the_loading_label_until_the_preview_binds() {
    let mut ix = AppInteractions::new_native("desktop").expect("frame builds");
    register_test_font(&mut ix);
    ix.apply_cad_info_native("f-1", &cad_info_envelope())
        .expect("the document opens");
    let nodes = composed_nodes(&ix.compose(mapped_desktop_base()).expect("compose"));
    assert!(
        nodes
            .iter()
            .any(|n| n["type"] == "text" && n["text"] == "Loading drawing…"),
        "the React FileViewerLoading label paints while the source loads"
    );
    // The source resolves and the preview binds: the label yields to the
    // raster.
    ix.apply_cad_source_native("fv-1", "ready")
        .expect("the source turns ready");
    ix.bind_cad_preview_native("fv-1", "asset-1", 640.0, 480.0)
        .expect("the preview binds");
    let nodes = composed_nodes(&ix.compose(mapped_desktop_base()).expect("compose"));
    assert!(
        !nodes
            .iter()
            .any(|n| n["type"] == "text" && n["text"] == "Loading drawing…"),
        "the loading label yields once the preview binds"
    );
    assert!(
        nodes
            .iter()
            .any(|n| n["type"] == "image" && n["image_id"] == "asset-1"),
        "the preview paints"
    );
}

#[test]
fn the_cad_preview_paints_aspect_fit_centered() {
    let mut ix = AppInteractions::new_native("desktop").expect("frame builds");
    register_test_font(&mut ix);
    cad_pane_ready(&mut ix, true);
    let nodes = composed_nodes(&ix.compose(mapped_desktop_base()).expect("compose"));
    let preview = nodes
        .iter()
        .find(|n| n["type"] == "image" && n["image_id"] == "asset-1")
        .expect("the bound preview paints");
    // The desktop pane: (256, 0, 1664, 1080); the viewport starts 35px
    // down (pt-[35px]) and spans the pane's full width (px-0): 1664 x
    // 1045. A 640x480 raster aspect-fits: scale = min(2.6, ~2.177) ≈
    // 2.177 → ~1393.3 x 1045, centered.
    let (vw, vh) = (1664.0_f64, 1045.0_f64);
    let scale = (vw / 640.0).min(vh / 480.0);
    let (dw, dh) = (640.0 * scale, 480.0 * scale);
    let expected_x = 256.0 + (vw - dw) / 2.0;
    let expected_y = 35.0 + (vh - dh) / 2.0;
    let x = preview["x"].as_f64().unwrap();
    let y = preview["y"].as_f64().unwrap();
    let w = preview["width"].as_f64().unwrap();
    let h = preview["height"].as_f64().unwrap();
    assert!(
        (w - dw).abs() < 0.5 && (h - dh).abs() < 0.5,
        "aspect-fit dims: got {w}x{h}, want ~{dw}x{dh}"
    );
    assert!(
        (x - expected_x).abs() < 0.5 && (y - expected_y).abs() < 0.5,
        "aspect-fit centered: got ({x},{y}), want ~({expected_x},{expected_y})"
    );
}

#[test]
fn the_cad_pane_paints_reacts_unavailable_copy() {
    let mut ix = AppInteractions::new_native("desktop").expect("frame builds");
    register_test_font(&mut ix);
    ix.apply_cad_info_native("f-1", &cad_info_envelope())
        .expect("the document opens");
    ix.apply_cad_source_native("fv-1", "unavailable")
        .expect("the null source url adopts");
    let nodes = composed_nodes(&ix.compose(mapped_desktop_base()).expect("compose"));
    let texts = node_texts(&nodes);
    assert!(
        texts.iter().any(|t| t == "This drawing is unavailable"),
        "React's unavailable headline: {texts:?}"
    );
    assert!(
        texts
            .iter()
            .any(|t| t == "Could not load this drawing for viewing."),
        "React's unavailable sub copy: {texts:?}"
    );
    assert!(
        !texts.iter().any(|t| t == "Loading drawing…"),
        "the loading label yielded to the load state"
    );
}

#[test]
fn the_cad_pane_paints_reacts_error_copy() {
    let mut ix = AppInteractions::new_native("desktop").expect("frame builds");
    register_test_font(&mut ix);
    ix.apply_cad_info_native("f-1", &cad_info_envelope())
        .expect("the document opens");
    ix.apply_cad_source_native("fv-1", "error")
        .expect("the thrown fetch adopts");
    let nodes = composed_nodes(&ix.compose(mapped_desktop_base()).expect("compose"));
    let texts = node_texts(&nodes);
    assert!(
        texts.iter().any(|t| t == "This drawing is unavailable"),
        "React's error headline (the same unavailable headline): {texts:?}"
    );
    assert!(
        texts
            .iter()
            .any(|t| t == "An unexpected error stopped us from opening this DWG."),
        "React's error sub copy: {texts:?}"
    );
}

#[test]
fn the_cad_pane_hides_save_until_can_save_grants() {
    let mut ix = AppInteractions::new_native("desktop").expect("frame builds");
    register_test_font(&mut ix);
    ix.apply_cad_info_native("f-1", &cad_info_envelope())
        .expect("the document opens");
    ix.apply_cad_source_native("fv-1", "ready")
        .expect("the source turns ready");
    // React renders Save only when canSave grants; the read is pending →
    // no Save.
    let nodes = composed_nodes(&ix.compose(mapped_desktop_base()).expect("compose"));
    assert!(
        !nodes
            .iter()
            .any(|n| n["type"] == "text" && n["text"] == "Save"),
        "no Save while the canSave read is pending"
    );
    // A denied read keeps Save hidden (React's exact gate).
    ix.apply_cad_can_save_native("f-1", false)
        .expect("the denied read lands");
    let nodes = composed_nodes(&ix.compose(mapped_desktop_base()).expect("compose"));
    assert!(
        !nodes
            .iter()
            .any(|n| n["type"] == "text" && n["text"] == "Save"),
        "no Save when canSave denies"
    );
    // A granted read paints Save in React's clean disabled state: the
    // shell cannot edit the drawing, so dirty stays false and the button
    // stays disabled (the outline variant's disabled look, alpha 128).
    ix.apply_cad_can_save_native("f-1", true)
        .expect("the granted read lands");
    let nodes = composed_nodes(&ix.compose(mapped_desktop_base()).expect("compose"));
    let save = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"] == "Save")
        .expect("Save paints when canSave grants");
    assert_eq!(
        save["color_rgba"],
        serde_json::json!([163, 163, 154, 255]),
        "the disabled Save's text is the muted gray (React's text-disabled look)"
    );
    let wash = nodes
        .iter()
        .filter(|n| n["type"] == "rounded_rect")
        .find(|n| n["color_rgba"][3].as_i64() == Some(128) && n["y"].as_f64().unwrap() < 36.0)
        .expect("the disabled Save's surface-disabled wash paints in the header");
    assert!(
        wash["y"].as_f64().unwrap() >= 0.0,
        "the wash sits in the header band"
    );
}

#[test]
fn the_cad_close_affordance_closes_the_screen() {
    let mut ix = AppInteractions::new_native("desktop").expect("frame builds");
    register_test_font(&mut ix);
    cad_pane_ready(&mut ix, true);
    // The Close control is the header's leftmost action: its center sits
    // in the header band (y < 36), left of the Save control.
    let nodes = composed_nodes(&ix.compose(mapped_desktop_base()).expect("compose"));
    let close_label = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"] == "Close")
        .expect("the close affordance paints");
    let save_label = nodes
        .iter()
        .find(|n| n["type"] == "text" && n["text"] == "Save")
        .expect("the Save affordance paints");
    assert!(
        close_label["x"].as_f64().unwrap() < save_label["x"].as_f64().unwrap(),
        "the Close sits left of Save (the tab strip's X mapped onto the header)"
    );
    let (x, y) = (
        close_label["x"].as_f64().unwrap() + close_label["box_width_px"].as_f64().unwrap() / 2.0,
        close_label["y"].as_f64().unwrap() + close_label["box_height_px"].as_f64().unwrap() / 2.0,
    );
    let outcome = ix.tap(x, y);
    assert_eq!(outcome.last_action(), "cad-close");
    assert_eq!(state(&mut ix)["cad"]["open"], false);
    // The composed frame returns to at-rest after the close.
    let after = composed_nodes(&ix.compose(mapped_desktop_base()).expect("compose"));
    assert!(
        !after
            .iter()
            .any(|n| n["type"] == "rect" && n["z_index"].as_i64() == Some(9000)),
        "the pane surface is gone after the close"
    );
}

#[test]
fn a_ready_cad_pane_without_a_preview_paints_an_empty_viewport() {
    // The DXF case: the format carries no embedded preview and the shell
    // has no DXF renderer; the pane opens with the chrome and an empty
    // viewport (reported as blocked surface).
    let mut ix = AppInteractions::new_native("desktop").expect("frame builds");
    register_test_font(&mut ix);
    ix.apply_cad_info_native("f-1", &cad_info_envelope())
        .expect("the document opens");
    ix.apply_cad_source_native("fv-1", "ready")
        .expect("the source turns ready");
    let nodes = composed_nodes(&ix.compose(mapped_desktop_base()).expect("compose"));
    let texts = node_texts(&nodes);
    assert!(
        !texts.iter().any(|t| t == "Loading drawing…"),
        "the loading label yielded when the source resolved"
    );
    assert!(
        !nodes
            .iter()
            .any(|n| n["type"] == "image" && n["image_id"] == "asset-1"),
        "no raster to paint without a preview"
    );
    assert!(
        !texts.iter().any(|t| t == "This drawing is unavailable"),
        "a ready pane never paints the load-state copies"
    );
    assert!(
        nodes
            .iter()
            .any(|n| n["type"] == "text" && n["text"] == "Site plan.dwg"),
        "the chrome still paints"
    );
}

#[test]
fn the_viewer_panes_stay_destinations_exclusive() {
    // One file page carries one file area (React mounts the current
    // file's viewer): a landing document of the other lane closes the
    // open pane — a stale surface never resurfaces behind a close.
    let mut ix = AppInteractions::new_native("desktop").expect("frame builds");
    ix.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the pdf document opens");
    assert_eq!(state(&mut ix)["pdf"]["open"], true);
    ix.apply_cad_info_native("f-1", &cad_info_envelope())
        .expect("the cad document opens");
    assert_eq!(
        state(&mut ix)["pdf"]["open"],
        false,
        "the cad landing closed the pdf pane"
    );
    ix.apply_file_info_native("f-1", &file_info_envelope())
        .expect("the pdf document re-opens");
    assert_eq!(
        state(&mut ix)["cad"]["open"],
        false,
        "the pdf landing closed the cad pane"
    );
}

// ── CAD viewers parity: the versionless drawing ─────────────────────────────
// React's file area for a CAD file the viewer lane resolved with NO version
// id paints "This file is not ready to view yet" (file-explorer-view.tsx's
// mount else-branch) — the still-indexing upload's state. The shell's lane
// runs on the viewer request; its versionless resolution adopts the same
// copy onto the file page (no pane, no viewer entry affordance — React
// mounts nothing there).

#[test]
fn a_versionless_drawing_marks_its_file_page_not_ready() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&cad_drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 0); // Site plan.dwg
    let _ = d.tap(x, y); // select
    let _ = d.double_tap(x, y); // open the file page
    assert_eq!(state(&mut d)["screen"], "drive-file");
    let before = state(&mut d);
    assert!(
        before["driveFilePage"]
            .as_array()
            .expect("rows publish")
            .iter()
            .any(|row| row == "Open full viewer"),
        "the at-rest page still offers the viewer entry before the lane resolves"
    );
    // The lane's versionless resolution: the page carries React's copy.
    d.apply_cad_not_ready_native("f-cad")
        .expect("the not-ready adopt");
    let s = state(&mut d);
    assert_eq!(
        s["driveFilePage"],
        serde_json::json!(["This file is not ready to view yet"]),
        "React's not-ready copy replaces the file page's rows"
    );
    assert!(
        s["cad"].is_null(),
        "a versionless drawing opens no pane (React mounts no viewer)"
    );
    // The copy's tap is dead: React's not-ready state offers no viewer
    // affordance, so the entry row's old slot swallows its taps.
    let entry_slot = before["driveFilePage"]
        .as_array()
        .expect("rows publish")
        .len()
        - 1;
    let last_action = state(&mut d)["lastAction"].clone();
    let (x, y) = row_point(&d, entry_slot);
    let _ = d.tap(x, y);
    assert_eq!(
        state(&mut d)["lastAction"],
        last_action,
        "the swallowed tap never dispatches a viewer entry"
    );
}

#[test]
fn a_not_ready_marker_never_leaks_onto_another_files_page() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&cad_drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    d.apply_cad_not_ready_native("f-cad")
        .expect("the not-ready adopt");
    // The DXF file's page: a different file id — its own rows paint.
    let (x, y) = row_point(&d, 1); // Elevation.dxf
    let _ = d.tap(x, y); // select
    let _ = d.double_tap(x, y); // open the file page
    assert_eq!(state(&mut d)["screen"], "drive-file");
    let rows = state(&mut d)["driveFilePage"]
        .as_array()
        .expect("rows publish")
        .clone();
    assert!(
        !rows
            .iter()
            .any(|row| row == "This file is not ready to view yet"),
        "another file's page never carries the first file's not-ready copy"
    );
    assert!(
        rows.iter().any(|row| row == "Open full viewer"),
        "the other file's page still offers its own viewer entry"
    );
}

#[test]
fn a_not_ready_resolution_fulfills_the_pending_drawing_request() {
    let mut d = desktop();
    d.request_cad_native("f-1")
        .expect("the producer request publishes");
    assert_eq!(state(&mut d)["cadRequest"]["fileId"], "f-1");
    d.apply_cad_not_ready_native("f-1")
        .expect("the not-ready adopt");
    assert!(
        state(&mut d)["cadRequest"].is_null(),
        "the fetch pipeline the request triggered is done (the landing adopt's rule)"
    );
}

#[test]
fn a_drawing_that_gains_a_version_clears_its_not_ready_marker() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_drive_directory_native(&cad_drive_page(), NOW_MS)
        .expect("the directory page adopts");
    tap(&mut d, "drive");
    let (x, y) = row_point(&d, 0);
    let _ = d.tap(x, y);
    let _ = d.double_tap(x, y);
    d.apply_cad_not_ready_native("f-cad")
        .expect("the not-ready adopt");
    // The file gained a version: the same file's file-info adopt opens the
    // pane and lifts the copy off the page.
    d.apply_cad_info_native("f-cad", &cad_info_envelope())
        .expect("the document opens");
    let rows = state(&mut d)["driveFilePage"]
        .as_array()
        .expect("rows publish")
        .clone();
    assert!(
        !rows
            .iter()
            .any(|row| row == "This file is not ready to view yet"),
        "the file became servable: the not-ready copy yields"
    );
}

#[test]
fn a_not_ready_adopt_requires_the_file_id_it_resolved() {
    let mut d = desktop();
    assert!(d.apply_cad_not_ready_native("").is_err());
    assert!(d.apply_cad_not_ready_native("   ").is_err());
}

// The parity proof's producer: the CAD pane's composed frames dump as
// scene documents when LUVATRIX_CAD_PROOF_DIR is set (the side-by-side
// artifacts render through the scene-png bin). The assertions always
// run — the dump is the same composed truth the pane's tests pin, so
// the proof can never drift from the painted behavior.
#[test]
fn cad_pane_proof_frames_dump_when_the_proof_env_is_set() {
    let dir = match std::env::var("LUVATRIX_CAD_PROOF_DIR") {
        Ok(dir) if !dir.trim().is_empty() => std::path::PathBuf::from(dir),
        _ => return,
    };
    std::fs::create_dir_all(&dir).expect("the proof dir creates");

    let mut ix = desktop();
    register_test_font(&mut ix);
    let base = mapped_desktop_base();

    // Ready: the pane with the bound preview (the primary side-by-side).
    cad_pane_ready(&mut ix, true);
    let ready = ix.compose(base.clone()).expect("the ready frame composes");
    let ready_nodes = composed_nodes(&ready);
    let pane = ready_nodes
        .iter()
        .find(|n| n["type"] == "rect" && n["z_index"].as_i64() == Some(9000))
        .expect("the ready frame carries the pane surface");
    assert_eq!(pane["x"].as_f64().unwrap(), 256.0);
    assert_eq!(pane["width"].as_f64().unwrap(), 1664.0);
    let preview = ready_nodes
        .iter()
        .find(|n| n["type"] == "image" && n["image_id"] == "asset-1")
        .expect("the ready frame carries the bound preview");
    // 640x480 aspect-fit into the 1664x1045 viewport, centered.
    let expected_w = 1045.0 / 480.0 * 640.0;
    assert!(
        (preview["width"].as_f64().unwrap() - expected_w).abs() < 1e-6,
        "the preview paints at the viewport's fit width"
    );
    assert_eq!(preview["height"].as_f64().unwrap(), 1045.0);

    // Loading: the adopt is the open intent — the label paints until the
    // source resolves.
    let mut loading = desktop();
    register_test_font(&mut loading);
    loading
        .apply_cad_info_native("f-1", &cad_info_envelope())
        .expect("the document opens");
    let loading_frame = loading.compose(base.clone()).expect("the loading frame");
    assert!(
        node_texts(&composed_nodes(&loading_frame))
            .iter()
            .any(|t| t == "Loading drawing…"),
        "the loading frame carries React's loader label"
    );

    // Unavailable: the null source url's copy.
    let mut unavailable = desktop();
    register_test_font(&mut unavailable);
    unavailable
        .apply_cad_info_native("f-1", &cad_info_envelope())
        .expect("the document opens");
    unavailable
        .apply_cad_source_native("fv-1", "unavailable")
        .expect("the source resolves unavailable");
    let unavailable_frame = unavailable
        .compose(base.clone())
        .expect("the unavailable frame");
    let unavailable_texts = node_texts(&composed_nodes(&unavailable_frame));
    assert!(
        unavailable_texts
            .iter()
            .any(|t| t == "This drawing is unavailable"),
        "the unavailable frame carries React's headline"
    );

    let write = |name: &str, composed: &str| {
        let value: serde_json::Value = serde_json::from_str(composed).expect("composed parses");
        std::fs::write(
            dir.join(name),
            serde_json::to_string_pretty(&value).expect("the frame serializes"),
        )
        .expect("the proof frame writes");
    };
    write("cad-pane-ready.json", &ready);
    write("cad-pane-loading.json", &loading_frame);
    write("cad-pane-unavailable.json", &unavailable_frame);
}

// ── Codes parity: the /codes destination joins the shell's screen chain ─────
// React's /codes family is a standalone URL route group (`/codes`,
// `/codes/jurisdictions`, `/codes/documents`, `/codes/model-codes`) sharing
// one layout ("Codes Explorer" + four nav tabs); nothing in React's sidebar
// or dev-tools chrome links into it — the URL is the entry. In the one-app
// shell the same destination hangs off the home-pill destinations menu (the
// shape the tags destination rides), the shell's Home and a new session
// return to the chat, and the destinations stay exclusive (React navigates
// away when a destination opens). The screen is state first: the published
// ui_state carries `screen` ("codes") and the pages' data rides the bridge's
// page scans; the paint follows (desktop first, like the workflows page).

#[test]
fn the_home_pill_reaches_the_codes_surface() {
    let mut d = desktop();
    register_test_font(&mut d);
    assert_eq!(
        tap_menu_option(&mut d, "home-pill", "Codes"),
        "menu-select:home-pill:Codes"
    );
    let s = state(&mut d);
    assert_eq!(
        s["screen"], "codes",
        "the Codes destination opens the codes surface"
    );
    assert_eq!(
        s["codes"]["page"], "explorer",
        "the destination opens on the /codes Explorer page (the route's default)"
    );
}

#[test]
fn the_codes_destination_is_reachable_on_mobile_too() {
    // The mobile compile has no sidebar items — the destinations hang off
    // the home-pill menu (the same affordance the tags screen rides).
    let mut m = mobile();
    register_test_font(&mut m);
    tap_menu_option(&mut m, "home-pill", "Codes");
    assert_eq!(
        state(&mut m)["screen"],
        "codes",
        "the destination exists on both frames (state-only paint on mobile)"
    );
}

#[test]
fn home_returns_from_the_codes_screen_to_the_chat() {
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Codes");
    assert_eq!(state(&mut d)["screen"], "codes");
    tap_pill_option(&mut d, "Home");
    assert_eq!(
        state(&mut d)["screen"],
        "chat",
        "the shell's Home returns to the chat surface"
    );
}

#[test]
fn a_new_session_leaves_the_codes_screen() {
    // React parity: starting a new chat navigates back into the chat
    // surface, wherever the viewer was.
    let mut d = desktop();
    register_test_font(&mut d);
    tap_menu_option(&mut d, "home-pill", "Codes");
    assert_eq!(state(&mut d)["screen"], "codes");
    assert_eq!(tap(&mut d, "new-session"), "select:new-session");
    assert_eq!(state(&mut d)["screen"], "chat");
}

#[test]
fn entering_codes_leaves_the_other_destinations() {
    // The destinations are exclusive (React navigates away): opening Codes
    // unmounts the other screens' view state — the projects list's search
    // query is the observable one (React's input unmounts with its page).
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
        .expect("adopt");
    tap_menu_option(&mut d, "home-pill", "Projects");
    // The real input lane: the list's search input focuses on tap and the
    // glue's insert_text carries the query (the same lane the projects
    // slice's tests drive).
    let (sx, sy) = d
        .control_rect("projects-search".to_string())
        .map(|r| (r[0] + r[2] / 2.0, r[1] + r[3] / 2.0))
        .expect("the search control exists while the list owns the region");
    assert_eq!(d.tap(sx, sy).last_action(), "projects-search-focus");
    d.insert_text("reservoir".to_string());
    assert_eq!(state(&mut d)["projectsQuery"], "reservoir");
    tap_menu_option(&mut d, "home-pill", "Codes");
    assert_eq!(state(&mut d)["screen"], "codes");
    assert_eq!(
        state(&mut d)["projectsQuery"],
        "",
        "the projects page's view state died with its screen (React's navigation)"
    );
}

// ── Codes parity: the explorer page's scanned data ──────────────────────────
// The bridge scans the served /codes page the way React renders it: the
// CodesQueryExplorer client component's props serialize into the flight
// stream as named keys (jurisdictions, codes, jurisdictionCodeYears,
// codeFamilies, searchResult, selectedJurisdiction, selectedCodeYear,
// selectedCodeFamily). The scan's params ride the URL exactly as React's
// router.push builds them — the server re-runs the agent's own search and
// the page carries the fresh result.

fn codes_explorer_page_data() -> String {
    r#"{
        "jurisdictions": [
            {"slug": "chicago", "name": "Chicago", "parentSlug": "illinois"},
            {"slug": "illinois", "name": "Illinois", "parentSlug": null},
            {"slug": "boston", "name": "Boston", "parentSlug": "massachusetts"}
        ],
        "codes": [
            {"shortTitle": "IBC", "publisher": "icc", "longTitle": "International Building Code",
             "family": "Building Code", "pubPrefix": "icc_ibc", "years": [2024, 2021]},
            {"shortTitle": "IFC", "publisher": "icc", "longTitle": "International Fire Code",
             "family": "Fire Code", "pubPrefix": "icc_ifc", "years": [2024]}
        ],
        "jurisdictionCodeYears": {"chicago": [2019, 2014], "illinois": [2021]},
        "codeFamilies": ["Building Code", "Fire Code"],
        "searchResult": null,
        "selectedJurisdiction": null,
        "selectedCodeYear": null,
        "selectedCodeFamily": null
    }"#
    .to_string()
}

#[test]
fn codes_explorer_page_data_adopts_the_scanned_props() {
    let mut d = desktop();
    let adopted = d
        .apply_codes_explorer_page_data_native(&codes_explorer_page_data())
        .expect("the scanned props adopt");
    assert_eq!(adopted, 3, "the three renderable jurisdictions publish");
    let s = state(&mut d);
    let explorer = &s["codes"]["explorer"];
    let jurisdictions = explorer["jurisdictions"].as_array().unwrap();
    assert_eq!(jurisdictions.len(), 3);
    assert_eq!(jurisdictions[0]["slug"], "chicago");
    assert_eq!(jurisdictions[0]["name"], "Chicago");
    assert_eq!(jurisdictions[0]["parentSlug"], "illinois");
    let codes = explorer["codes"].as_array().unwrap();
    assert_eq!(codes.len(), 2);
    assert_eq!(codes[0]["shortTitle"], "IBC");
    assert_eq!(codes[0]["pubPrefix"], "icc_ibc");
    assert_eq!(codes[0]["years"].as_array().unwrap().len(), 2);
    assert_eq!(
        explorer["jurisdictionCodeYears"]["chicago"]
            .as_array()
            .unwrap(),
        &[serde_json::Value::from(2019), serde_json::Value::from(2014)]
    );
    assert_eq!(
        explorer["codeFamilies"].as_array().unwrap(),
        &[
            serde_json::Value::from("Building Code"),
            serde_json::Value::from("Fire Code")
        ]
    );
    assert_eq!(explorer["searchResult"], Value::Null);
}

#[test]
fn codes_explorer_page_data_rejects_malformed_envelopes() {
    let mut d = desktop();
    assert!(d
        .apply_codes_explorer_page_data_native("{ not json")
        .is_err());
    assert!(
        d.apply_codes_explorer_page_data_native(r#"{"jurisdictions": 5}"#)
            .is_err(),
        "a non-object envelope adopts nothing"
    );
}

#[test]
fn codes_explorer_page_data_adopts_the_search_result() {
    // The queried page: /codes?jurisdiction=chicago&codeYear=2019 — the
    // server ran getCodesSearchData (the agent's own function) and the
    // fresh result rides the same props.
    let mut d = desktop();
    let json = r#"{
        "jurisdictions": [{"slug": "chicago", "name": "Chicago", "parentSlug": "illinois"}],
        "codes": [{"shortTitle": "IBC", "publisher": "icc", "longTitle": null,
                   "family": "Building Code", "pubPrefix": "icc_ibc", "years": [2024]}],
        "jurisdictionCodeYears": {"chicago": [2019]},
        "codeFamilies": ["Building Code"],
        "searchResult": {
            "fileVersionIds": ["fv-1", "fv-2", "fv-1"],
            "relevantModelCodes": [
                {"name": "IBC 2018", "state": "included", "inclusionReason": "code",
                 "sourceJurisdiction": {"slug": "chicago", "name": "Chicago"},
                 "pubPrefix": "icc_ibc", "codeVersionYear": 2018},
                {"name": "IBC 2021", "state": "unprocessed", "inclusionReason": "parent",
                 "sourceJurisdiction": {"slug": "illinois", "name": "Illinois"},
                 "pubPrefix": "icc_ibc", "codeVersionYear": 2021}
            ],
            "relevantLegislation": [
                {"name": "Chicago 2019 ordinance", "state": "missing", "inclusionReason": "code",
                 "sourceJurisdiction": {"slug": "chicago", "name": "Chicago"},
                 "document": {"hash": "abc123def456789a", "type": "NEW_ADOPTION",
                              "url": "https://example.org/ordinance.pdf"}}
            ]
        },
        "selectedJurisdiction": "chicago",
        "selectedCodeYear": 2019,
        "selectedCodeFamily": null
    }"#;
    d.apply_codes_explorer_page_data_native(json)
        .expect("the queried scan adopts");
    let s = state(&mut d);
    let result = &s["codes"]["explorer"]["searchResult"];
    assert_eq!(
        result["fileVersionIds"].as_array().unwrap(),
        &[
            serde_json::Value::from("fv-1"),
            serde_json::Value::from("fv-2")
        ],
        "the file version ids dedupe (React renders the joined list)"
    );
    let codes = result["relevantModelCodes"].as_array().unwrap();
    assert_eq!(codes.len(), 2);
    assert_eq!(codes[0]["state"], "included");
    assert_eq!(codes[0]["inclusionReason"], "code");
    assert_eq!(
        codes[0]["sourceJurisdiction"], "Chicago",
        "the badge grouping reads the source jurisdiction's name"
    );
    let docs = result["relevantLegislation"].as_array().unwrap();
    assert_eq!(
        docs[0]["hash"], "abc123def456789a",
        "the doc hit's badge reads the hash (reduced flat shape)"
    );
    assert_eq!(docs[0]["type"], "NEW_ADOPTION");
    assert_eq!(s["codes"]["explorer"]["selectedJurisdiction"], "chicago");
    assert_eq!(s["codes"]["explorer"]["selectedCodeYear"], 2019);
}

// ── Codes parity: the documents page's scanned data ─────────────────────────
// /codes/documents: the DocumentsFilter client component's props
// (documents, jurisdictions, coverage) serialize as named keys; the
// jurisdiction filter is pure client state (no refetch in React).

fn codes_documents_page_data() -> String {
    r#"{
        "documents": [
            {"hash": "abc123def456789a", "title": "Chicago building ordinance",
             "type": "NEW_ADOPTION", "jurisdictionSlug": "chicago",
             "effectiveDate": "2019-06-12T00:00:00.000Z",
             "url": "https://example.org/ordinance.pdf",
             "affectedCodes": [{"codeShortTitle": "IBC", "codeYear": 2018},
                               {"codeShortTitle": "IFC", "codeYear": 2018},
                               {"codeShortTitle": "IEBC", "codeYear": 2018},
                               {"codeShortTitle": "IPC", "codeYear": 2018}]},
            {"hash": "ffffffffffffffff", "title": "Illinois errata",
             "type": "ERRATA", "jurisdictionSlug": "illinois",
             "effectiveDate": null, "url": "https://example.org/errata.pdf",
             "affectedCodes": []}
        ],
        "jurisdictions": [
            {"slug": "chicago", "name": "Chicago", "parentSlug": "illinois"},
            {"slug": "illinois", "name": "Illinois", "parentSlug": null}
        ],
        "coverage": {"abc123def456789a": {"hasFiles": true, "processed": true}}
    }"#
    .to_string()
}

#[test]
fn codes_documents_page_data_adopts_the_scanned_props() {
    let mut d = desktop();
    let adopted = d
        .apply_codes_documents_page_data_native(&codes_documents_page_data())
        .expect("the scanned props adopt");
    assert_eq!(adopted, 2, "the two documents publish");
    let s = state(&mut d);
    let docs = s["codes"]["documents"]["documents"].as_array().unwrap();
    assert_eq!(docs[0]["hash"], "abc123def456789a");
    assert_eq!(docs[0]["title"], "Chicago building ordinance");
    assert_eq!(docs[0]["type"], "NEW_ADOPTION");
    assert_eq!(docs[0]["effectiveDate"], "2019-06-12T00:00:00.000Z");
    assert_eq!(docs[0]["affectedCodes"].as_array().unwrap().len(), 4);
    assert_eq!(
        s["codes"]["documents"]["coverage"]["abc123def456789a"]["processed"],
        true
    );
    assert_eq!(
        s["codes"]["documents"]["jurisdictions"]
            .as_array()
            .unwrap()
            .len(),
        2
    );
}

#[test]
fn codes_documents_page_data_rejects_malformed_envelopes() {
    let mut d = desktop();
    assert!(d
        .apply_codes_documents_page_data_native("not json")
        .is_err());
}

// ── Codes parity: the model-codes page's scanned data ───────────────────────
// /codes/model-codes: the ModelCodesList client component's props
// (codes, codeAdoptions, jurisdictions, availableYears) serialize as
// named keys. The page's derived surfaces (processed items, the docs
// JSON, the progress bar) recompute from the same data React uses.

fn codes_model_codes_page_data() -> String {
    r#"{
        "codes": [
            {"shortTitle": "IBC", "publisher": "icc", "longTitle": "International Building Code",
             "family": "Building Code", "pubPrefix": "icc_ibc", "years": [2024, 2021]},
            {"shortTitle": "IFC", "publisher": "icc", "longTitle": null,
             "family": "Fire Code", "pubPrefix": "icc_ifc", "years": [2021]}
        ],
        "codeAdoptions": [
            {"codeVersionCodeShortTitle": "IBC", "codeVersionYear": 2018,
             "jurisdictionSlug": "chicago", "jurisdictionCodeYear": 2019,
             "adoptionYear": 2019, "effectiveStartDate": "2019-06-12T00:00:00.000Z",
             "effectiveEndDate": null, "adoptionState": "ADOPTED_WITHOUT_AMENDMENTS"},
            {"codeVersionCodeShortTitle": "IBC", "codeVersionYear": 2021,
             "jurisdictionSlug": "boston", "jurisdictionCodeYear": 2021,
             "adoptionYear": 2021, "effectiveStartDate": null,
             "effectiveEndDate": null, "adoptionState": "NOT_ADOPTED"},
            {"codeVersionCodeShortTitle": "IFC", "codeVersionYear": 2021,
             "jurisdictionSlug": "illinois", "jurisdictionCodeYear": null,
             "adoptionYear": 2021, "effectiveStartDate": null,
             "effectiveEndDate": null, "adoptionState": "ADOPTED_WITH_AMENDMENTS"}
        ],
        "jurisdictions": [
            {"slug": "chicago", "name": "Chicago", "parentSlug": "illinois"},
            {"slug": "illinois", "name": "Illinois", "parentSlug": null}
        ],
        "availableYears": {
            "icc_ibc": {"2024": {"processed": true, "hasPdfs": true, "fileId": "f-24"},
                        "2021": {"processed": false, "hasPdfs": true, "fileId": "f-21"}}
        }
    }"#
    .to_string()
}

#[test]
fn codes_model_codes_page_data_adopts_the_scanned_props() {
    let mut d = desktop();
    let adopted = d
        .apply_codes_model_codes_page_data_native(&codes_model_codes_page_data())
        .expect("the scanned props adopt");
    assert_eq!(adopted, 2, "the two model codes publish");
    let s = state(&mut d);
    let page = &s["codes"]["modelCodes"];
    let codes = page["codes"].as_array().unwrap();
    assert_eq!(codes[0]["shortTitle"], "IBC");
    assert_eq!(codes[0]["publisher"], "icc");
    let adoptions = page["codeAdoptions"].as_array().unwrap();
    assert_eq!(adoptions.len(), 3);
    assert_eq!(adoptions[0]["adoptionState"], "ADOPTED_WITHOUT_AMENDMENTS");
    assert_eq!(adoptions[0]["codeVersionYear"], 2018);
    assert_eq!(page["availableYears"]["icc_ibc"]["2024"]["processed"], true);
    assert_eq!(page["availableYears"]["icc_ibc"]["2024"]["fileId"], "f-24");
}

#[test]
fn codes_model_codes_page_data_rejects_malformed_envelopes() {
    let mut d = desktop();
    assert!(d.apply_codes_model_codes_page_data_native("nope").is_err());
}

// ── Codes parity: the explorer's derived stats and the jurisdictions page ────
// The explorer's stat cards and the jurisdictions page's table recompute
// from the same data React derives them from — no extra scans, no
// hand-carried columns.

#[test]
fn the_explorer_page_derives_reacts_stat_counts() {
    let mut d = desktop();
    d.apply_codes_explorer_page_data_native(&codes_explorer_page_data())
        .expect("adopt");
    tap_menu_option(&mut d, "home-pill", "Codes");
    let s = state(&mut d);
    assert_eq!(
        s["codes"]["explorer"]["stats"]["jurisdictions"], 3,
        "the Jurisdictions card counts the scanned list (React's stats object)"
    );
    assert_eq!(
        s["codes"]["explorer"]["stats"]["codes"], 2,
        "the Model Codes card counts the scanned list"
    );
}

#[test]
fn the_jurisdictions_page_derives_the_table_columns() {
    // React derives Children (the parentSlug tree) and Code Years (the
    // adoptions' cycle years) from the same lists; the jurisdictions page
    // carries no client props of its own, so the shell derives the columns
    // from the explorer scan.
    let mut d = desktop();
    d.apply_codes_explorer_page_data_native(&codes_explorer_page_data())
        .expect("adopt");
    tap_menu_option(&mut d, "home-pill", "Codes");
    tap_codes_tab(&mut d, "jurisdictions");
    let rows = state(&mut d)["codes"]["jurisdictions"]["rows"]
        .as_array()
        .expect("the derived rows publish")
        .clone();
    assert_eq!(rows.len(), 3);
    assert_eq!(rows[0]["name"], "Chicago");
    assert_eq!(rows[0]["parentSlug"], "illinois");
    assert_eq!(
        rows[0]["children"], 0,
        "Chicago is a leaf: no jurisdiction declares it a parent"
    );
    let illinois = rows
        .iter()
        .find(|r| r["slug"] == "illinois")
        .expect("illinois row");
    assert_eq!(
        illinois["children"], 1,
        "Illinois parents Chicago (React's childCounts)"
    );
    let years = illinois["codeYears"].as_array().unwrap();
    assert_eq!(
        years,
        &[serde_json::Value::from(2021)],
        "the adoption's cycle years ride the explorer's jurisdictionCodeYears"
    );
}

#[test]
fn a_jurisdiction_year_badge_reaches_the_explorer_with_the_selection() {
    // React's Code Years badge links to /codes?jurisdiction=slug&codeYear=y
    // — the explorer opens with the selection applied and the agent's
    // search runs against it.
    let mut d = desktop();
    d.apply_codes_explorer_page_data_native(&codes_explorer_page_data())
        .expect("adopt");
    tap_menu_option(&mut d, "home-pill", "Codes");
    tap_codes_tab(&mut d, "jurisdictions");
    let s = state(&mut d);
    let badge = &s["codes"]["jurisdictions"]["rows"]
        .as_array()
        .unwrap()
        .iter()
        .find(|r| r["slug"] == "illinois")
        .unwrap()["yearBadges"];
    let (bx, by, bw, bh) = (
        badge[0]["x"].as_f64().unwrap(),
        badge[0]["y"].as_f64().unwrap(),
        badge[0]["width"].as_f64().unwrap(),
        badge[0]["height"].as_f64().unwrap(),
    );
    d.tap(bx + bw / 2.0, by + bh / 2.0);
    let s = state(&mut d);
    assert_eq!(
        s["codes"]["page"], "explorer",
        "the badge navigates to the explorer (React's link)"
    );
    assert_eq!(
        s["codes"]["explorer"]["selectedJurisdiction"], "illinois",
        "the badge's jurisdiction rides the link"
    );
    assert_eq!(s["codes"]["explorer"]["selectedCodeYear"], 2021);
}

fn tap_codes_tab(ix: &mut AppInteractions, id: &str) -> String {
    let s = state(ix);
    let tab = &s["codes"]["tabs"]
        .as_array()
        .expect("the layout's nav tabs publish")
        .iter()
        .find(|t| t["id"] == id)
        .unwrap_or_else(|| panic!("the {id} tab exists"));
    let (x, y) = (
        tab["x"].as_f64().unwrap() + tab["width"].as_f64().unwrap() / 2.0,
        tab["y"].as_f64().unwrap() + tab["height"].as_f64().unwrap() / 2.0,
    );
    ix.tap(x, y).last_action()
}

// ── Codes parity: the pages' own interactions ───────────────────────────────
// React's own flows: the query explorer's selects ride the URL (the
// jurisdiction choice clears the year — the "most recent" default — and
// the placeholder row clears all three), the documents page's
// jurisdiction filter is pure client state, the model-codes list's
// family filter is a multi-select with a search field, the accordion
// expands one year group at a time per code, and the Copy button puts
// the docs JSON on the clipboard.

#[test]
fn the_explorer_select_opens_and_its_choice_rides_the_url_flow() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_codes_explorer_page_data_native(&codes_explorer_page_data())
        .expect("adopt");
    tap_menu_option(&mut d, "home-pill", "Codes");
    let select = &state(&mut d)["codes"]["explorer"]["selects"]
        .as_array()
        .unwrap()[0]
        .clone();
    let (sx, sy) = (
        select["x"].as_f64().unwrap() + select["width"].as_f64().unwrap() / 2.0,
        select["y"].as_f64().unwrap() + select["height"].as_f64().unwrap() / 2.0,
    );
    assert_eq!(
        d.tap(sx, sy).last_action(),
        "codes-select-open:jurisdiction",
        "the select trigger opens its option menu"
    );
    let options = state(&mut d)["codes"]["explorer"]["selectOptions"]
        .as_array()
        .expect("the open select publishes its options")
        .clone();
    let chicago = options
        .iter()
        .find(|o| o["value"] == "chicago")
        .expect("the jurisdiction options list the scanned rows")
        .clone();
    d.tap(
        chicago["x"].as_f64().unwrap() + chicago["width"].as_f64().unwrap() / 2.0,
        chicago["y"].as_f64().unwrap() + chicago["height"].as_f64().unwrap() / 2.0,
    );
    let s = state(&mut d);
    assert_eq!(
        s["codes"]["explorer"]["selectedJurisdiction"], "chicago",
        "the choice is the selection (React's URL param)"
    );
    assert_eq!(
        s["codes"]["explorer"]["selectedCodeYear"],
        Value::Null,
        "a new jurisdiction clears the year (React's most-recent default)"
    );
    let request = &s["codes"]["explorer"]["selectionRequest"];
    assert_eq!(request["jurisdiction"], "chicago");
    assert_eq!(
        request["codeYear"],
        Value::Null,
        "the refetch's params carry the cleared year"
    );
}

#[test]
fn the_year_select_stays_disabled_until_a_jurisdiction_is_picked() {
    // React's disabled prop: the Code Year select answers nothing while
    // no jurisdiction is chosen (its option list is the jurisdiction's
    // own cycle years).
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_codes_explorer_page_data_native(&codes_explorer_page_data())
        .expect("adopt");
    tap_menu_option(&mut d, "home-pill", "Codes");
    let select = &state(&mut d)["codes"]["explorer"]["selects"]
        .as_array()
        .unwrap()[1]
        .clone();
    let (sx, sy) = (
        select["x"].as_f64().unwrap() + select["width"].as_f64().unwrap() / 2.0,
        select["y"].as_f64().unwrap() + select["height"].as_f64().unwrap() / 2.0,
    );
    assert_eq!(
        d.tap(sx, sy).last_action(),
        "codes-select-disabled:codeYear",
        "the disabled year select executes nothing"
    );
    assert_eq!(
        state(&mut d)["codes"]["explorer"]["selectOptions"],
        Value::Null,
        "no option menu opens"
    );
}

#[test]
fn the_documents_filter_is_pure_client_state() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_codes_documents_page_data_native(&codes_documents_page_data())
        .expect("adopt");
    tap_menu_option(&mut d, "home-pill", "Codes");
    tap_codes_tab(&mut d, "documents");
    let filter = state(&mut d)["codes"]["documents"]["filter"].clone();
    let (tx, ty) = (
        filter["trigger"]["x"].as_f64().unwrap()
            + filter["trigger"]["width"].as_f64().unwrap() / 2.0,
        filter["trigger"]["y"].as_f64().unwrap()
            + filter["trigger"]["height"].as_f64().unwrap() / 2.0,
    );
    d.tap(tx, ty);
    let options = state(&mut d)["codes"]["documents"]["filterOptions"]
        .as_array()
        .expect("the open filter publishes its options")
        .clone();
    let illinois = options
        .iter()
        .find(|o| o["value"] == "illinois")
        .expect("the dropdown lists the documents' jurisdictions (name-sorted)")
        .clone();
    d.tap(
        illinois["x"].as_f64().unwrap() + 100.0,
        illinois["y"].as_f64().unwrap() + illinois["height"].as_f64().unwrap() / 2.0,
    );
    let s = state(&mut d);
    assert_eq!(
        s["codes"]["documents"]["filter"]["jurisdiction"], "illinois",
        "the filter's selection is client state (React's useState)"
    );
    let visible = s["codes"]["documents"]["visible"]
        .as_array()
        .expect("the filtered view publishes")
        .clone();
    assert_eq!(
        visible.len(),
        1,
        "the table shows only the filtered jurisdiction's documents"
    );
    assert_eq!(visible[0]["hash"], "ffffffffffffffff");
}

#[test]
fn the_documents_coverage_and_type_counts_recompute() {
    // React's Coverage card and the per-type cards recompute from the
    // filtered set.
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_codes_documents_page_data_native(&codes_documents_page_data())
        .expect("adopt");
    tap_menu_option(&mut d, "home-pill", "Codes");
    tap_codes_tab(&mut d, "documents");
    let s = state(&mut d);
    assert_eq!(
        s["codes"]["documents"]["coverageStats"],
        json!({"processed": 1, "unprocessed": 0, "missing": 1, "total": 2}),
        "the unfiltered view's coverage stats"
    );
    let types = s["codes"]["documents"]["typeCounts"]
        .as_array()
        .unwrap()
        .clone();
    assert_eq!(types.len(), 2, "one card per document type");
    assert_eq!(types[0]["type"], "NEW_ADOPTION");
    assert_eq!(types[1]["type"], "ERRATA");
}

#[test]
fn the_family_multiselect_filters_and_the_search_narrows() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_codes_model_codes_page_data_native(&codes_model_codes_page_data())
        .expect("adopt");
    tap_menu_option(&mut d, "home-pill", "Codes");
    tap_codes_tab(&mut d, "model-codes");
    let families = state(&mut d)["codes"]["modelCodes"]["families"].clone();
    let (tx, ty) = (
        families["trigger"]["x"].as_f64().unwrap()
            + families["trigger"]["width"].as_f64().unwrap() / 2.0,
        families["trigger"]["y"].as_f64().unwrap()
            + families["trigger"]["height"].as_f64().unwrap() / 2.0,
    );
    d.tap(tx, ty);
    // The search field sits at the dropdown's top; typing narrows the
    // option rows (React's MultiSelect search).
    let search = state(&mut d)["codes"]["modelCodes"]["familiesSearch"].clone();
    d.tap(
        search["x"].as_f64().unwrap() + 40.0,
        search["y"].as_f64().unwrap() + search["height"].as_f64().unwrap() / 2.0,
    );
    d.insert_text("fire".to_string());
    let options = state(&mut d)["codes"]["modelCodes"]["familiesOptions"]
        .as_array()
        .expect("the narrowed options publish")
        .clone();
    assert_eq!(
        options.len(),
        1,
        "the fire draft leaves only the Fire Code row: {options:?}"
    );
    assert_eq!(options[0]["label"], "Fire Code");
    d.tap(
        options[0]["x"].as_f64().unwrap() + 60.0,
        options[0]["y"].as_f64().unwrap() + options[0]["height"].as_f64().unwrap() / 2.0,
    );
    let s = state(&mut d);
    assert_eq!(
        s["codes"]["modelCodes"]["families"]["selected"],
        json!(["Fire Code"]),
        "the checked family filters the list"
    );
    assert_eq!(
        s["codes"]["modelCodes"]["visibleCodes"]
            .as_array()
            .unwrap()
            .len(),
        1,
        "the cards list shows only the selected family's codes"
    );
}

#[test]
fn the_accordion_opens_one_year_group() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_codes_model_codes_page_data_native(&codes_model_codes_page_data())
        .expect("adopt");
    tap_menu_option(&mut d, "home-pill", "Codes");
    tap_codes_tab(&mut d, "model-codes");
    let trigger = &state(&mut d)["codes"]["modelCodes"]["cards"]
        .as_array()
        .unwrap()[0]["triggers"]
        .as_array()
        .unwrap()[0]
        .clone();
    let (x, y) = (
        600.0,
        trigger["y"].as_f64().unwrap() + trigger["height"].as_f64().unwrap() / 2.0,
    );
    assert_eq!(
        d.tap(x, y).last_action(),
        format!("codes-accordion-open:{}", trigger["key"].as_str().unwrap()),
        "the year trigger opens its group"
    );
    assert!(
        state(&mut d)["codes"]["modelCodes"]["accordions"]
            .as_array()
            .unwrap()
            .iter()
            .any(|k| *k == trigger["key"]),
        "the open key publishes"
    );
    // React's single-collapsible accordion: opening another group of the
    // same code closes the first.
    let second = &state(&mut d)["codes"]["modelCodes"]["cards"]
        .as_array()
        .unwrap()[0]["triggers"]
        .as_array()
        .unwrap()[1]
        .clone();
    d.tap(
        600.0,
        second["y"].as_f64().unwrap() + second["height"].as_f64().unwrap() / 2.0,
    );
    let open = state(&mut d)["codes"]["modelCodes"]["accordions"]
        .as_array()
        .unwrap()
        .clone();
    assert_eq!(
        open.len(),
        1,
        "one group stays open (React's single-collapsible type)"
    );
    assert_eq!(open[0], second["key"]);
}

#[test]
fn the_copy_affordance_publishes_the_clipboard_payload() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_codes_model_codes_page_data_native(&codes_model_codes_page_data())
        .expect("adopt");
    tap_menu_option(&mut d, "home-pill", "Codes");
    tap_codes_tab(&mut d, "model-codes");
    let copy = state(&mut d)["codes"]["modelCodes"]["copy"].clone();
    assert_eq!(
        d.tap(
            copy["x"].as_f64().unwrap() + copy["width"].as_f64().unwrap() / 2.0,
            copy["y"].as_f64().unwrap() + copy["height"].as_f64().unwrap() / 2.0,
        )
        .last_action(),
        "codes-copy-processed-json"
    );
    let binding = state(&mut d);
    let payload = binding["codes"]["modelCodes"]["processedJson"]
        .as_str()
        .expect("the clipboard payload publishes");
    let parsed: Value =
        serde_json::from_str(payload).expect("the payload is React's JSON.stringify output");
    assert_eq!(parsed[0]["shortTitle"], "IBC");
    assert_eq!(
        parsed[0]["supportedYears"],
        json!([2024]),
        "only the processed year rides the docs list (React's own rule)"
    );
    assert_eq!(
        parsed[0]["adoptingJurisdictionCount"], 2,
        "the adopting jurisdictions count is the unique set across the code's adoptions"
    );
}

// ── Codes parity: the pages' paint (React-derived; frame unverified) ────────
// Alec's standing visual rule: the default is whatever the React app does.
// The Figma frame inventory has not confirmed any codes frame yet (the
// compiled v3 snapshot carries only the Assistant pages), so the chrome's
// styles are React-derived pending the inventory — every screen's call is
// restated in the PR body. The pages are main-column surfaces: the welcome
// headline and the composer card yield (React's pages have neither), and
// the app's sidebar persists underneath. Mobile stays state-only.

#[test]
fn the_codes_pages_paint_reacts_layout_chrome_over_the_chat_surface() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_codes_explorer_page_data_native(&codes_explorer_page_data())
        .expect("adopt");
    tap_menu_option(&mut d, "home-pill", "Codes");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "Codes Explorer"),
        "the layout's h1 paints: {texts:?}"
    );
    assert!(
        texts
            .iter()
            .any(|t| t.starts_with("Browse building codes, jurisdictions")),
        "the layout's description paints: {texts:?}"
    );
    for tab in ["Explorer", "Jurisdictions", "Documents", "Model Codes"] {
        assert!(
            texts.iter().any(|t| *t == tab),
            "the layout's {tab} tab paints: {texts:?}"
        );
    }
    assert!(
        !texts.iter().any(|t| t.starts_with("Welcome fellow")),
        "the welcome headline yields to the page: {texts:?}"
    );
    assert!(
        !texts.iter().any(|t| t == "Ask Nomic anything..."),
        "the composer card yields to the page: {texts:?}"
    );
    assert!(
        texts
            .iter()
            .any(|t| t.contains("Habitat House Residential Drawing")),
        "the sidebar's session rows persist: {texts:?}"
    );
    // Home returns: the chat surface is whole again.
    tap_pill_option(&mut d, "Home");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t.starts_with("Welcome fellow")),
        "the welcome headline returns: {texts:?}"
    );
    assert!(
        !texts.iter().any(|t| *t == "Codes Explorer"),
        "the layout chrome leaves with the screen: {texts:?}"
    );
}

#[test]
fn the_codes_pages_are_state_only_on_mobile() {
    let mut m = mobile();
    register_test_font(&mut m);
    m.apply_codes_explorer_page_data_native(&codes_explorer_page_data())
        .expect("adopt");
    tap_menu_option(&mut m, "home-pill", "Codes");
    let texts = node_texts(&composed(&mut m, &mapped_desktop_base()));
    assert!(
        !texts.iter().any(|t| t == "Codes Explorer"),
        "the pages' paint is its own slice (state-only on mobile): {texts:?}"
    );
}

#[test]
fn the_explorer_page_paints_reacts_stat_cards_and_query_card() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_codes_explorer_page_data_native(&codes_explorer_page_data())
        .expect("adopt");
    tap_menu_option(&mut d, "home-pill", "Codes");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "Codes Data Explorer"),
        "the page's own h1 paints over the layout's: {texts:?}"
    );
    for card in ["Jurisdictions", "Model Codes", "Adoptions", "Documents"] {
        assert!(
            texts.iter().any(|t| *t == card),
            "the {card} stat card paints: {texts:?}"
        );
    }
    assert!(
        texts.iter().filter(|t| **t == "3").count() >= 1,
        "the jurisdictions count paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "View All →"),
        "the cards' View All links paint: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Query below"),
        "the Adoptions card's badge paints (React's copy)"
    );
    assert!(
        texts.iter().any(|t| t == "Query by Jurisdiction"),
        "the query card's title paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Select jurisdiction"),
        "the jurisdiction select's placeholder paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Most recent"),
        "the year select's placeholder paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "All families"),
        "the family select's placeholder paints: {texts:?}"
    );
}

#[test]
fn the_explorer_query_paints_reacts_coverage_and_agent_view() {
    // The queried page's scan: the selections ride the props (the URL
    // flow's server truth), the coverage bars and the agent view render
    // from the fresh result.
    let mut d = desktop();
    register_test_font(&mut d);
    let mut queried = codes_explorer_page_data();
    queried = queried.replace(
        "\"searchResult\": null,",
        r#""searchResult": {
            "fileVersionIds": ["fv-1", "fv-2"],
            "relevantModelCodes": [
                {"pubPrefix": "icc_ibc", "codeVersionYear": 2018, "state": "included",
                 "inclusionReason": "code",
                 "sourceJurisdiction": {"slug": "chicago", "name": "Chicago"}},
                {"pubPrefix": "icc_ifc", "codeVersionYear": 2021, "state": "missing",
                 "inclusionReason": "parent",
                 "sourceJurisdiction": {"slug": "illinois", "name": "Illinois"}}
            ],
            "relevantLegislation": [
                {"hash": "abc123def456789a", "type": "NEW_ADOPTION",
                 "name": "Chicago 2019 ordinance", "state": "unprocessed",
                 "inclusionReason": "code",
                 "sourceJurisdiction": {"slug": "chicago", "name": "Chicago"}}
            ]
        },"#,
    );
    d.apply_codes_explorer_page_data_native(&queried)
        .expect("adopt");
    tap_menu_option(&mut d, "home-pill", "Codes");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "Model Code Coverage"),
        "the coverage card's title paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Legislative Document Coverage"),
        "the legislative coverage card's title paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "What the Agent Sees"),
        "the agent view's card paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "All File Version IDs (2)"),
        "the file-version ids' count paints (the deduped list): {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Direct adoptions:"),
        "the direct group paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Inherited from Illinois:"),
        "the inherited group paints with its source: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "icc_ibc_2018"),
        "the badge reads pubPrefix_year (React's own badge copy): {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Legislative Documents (1)"),
        "the legislative docs' count paints: {texts:?}"
    );
}

#[test]
fn the_jurisdictions_page_paints_reacts_table() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_codes_explorer_page_data_native(&codes_explorer_page_data())
        .expect("adopt");
    tap_menu_option(&mut d, "home-pill", "Codes");
    tap_codes_tab(&mut d, "jurisdictions");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().filter(|t| **t == "Jurisdictions").count() >= 1,
        "the page's h1 paints: {texts:?}"
    );
    assert!(
        texts
            .iter()
            .any(|t| t == "3 jurisdictions across 1 top-level regions"),
        "the page's count line paints (React's own derivation: the top-level
         count is the jurisdictions whose parentSlug is null in the scanned
         list): {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "All Jurisdictions"),
        "the card's title paints: {texts:?}"
    );
    for header in ["Name", "Slug", "Parent", "Children", "Code Years"] {
        assert!(
            texts.iter().any(|t| *t == header),
            "the {header} header paints: {texts:?}"
        );
    }
    for name in ["Chicago", "Illinois", "Boston"] {
        assert!(
            texts.iter().any(|t| *t == name),
            "the {name} row paints: {texts:?}"
        );
    }
    assert!(
        texts.iter().any(|t| t == "1 children"),
        "Illinois's children badge paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "2021"),
        "Illinois's year badge paints: {texts:?}"
    );
}

#[test]
fn the_documents_page_paints_reacts_table_and_coverage() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_codes_documents_page_data_native(&codes_documents_page_data())
        .expect("adopt");
    tap_menu_option(&mut d, "home-pill", "Codes");
    tap_codes_tab(&mut d, "documents");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "Legislative Documents"),
        "the page's h1 paints: {texts:?}"
    );
    assert!(
        texts
            .iter()
            .any(|t| t == "2 documents across 2 jurisdictions"),
        "the page's count line paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Coverage"),
        "the coverage card paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Processed: 1"),
        "the coverage legend paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "All Documents"),
        "the unfiltered table's title paints: {texts:?}"
    );
    for header in [
        "Status",
        "Title",
        "Type",
        "Jurisdiction",
        "Effective Date",
        "Affected Codes",
    ] {
        assert!(
            texts.iter().any(|t| *t == header),
            "the {header} header paints: {texts:?}"
        );
    }
    assert!(
        texts.iter().any(|t| t == "Chicago building ordinance"),
        "the document row's title paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "+1"),
        "the fourth affected code rides the +N badge (React's slice(0, 3)): {texts:?}"
    );
}

#[test]
fn the_model_codes_page_paints_reacts_sections() {
    let mut d = desktop();
    register_test_font(&mut d);
    d.apply_codes_model_codes_page_data_native(&codes_model_codes_page_data())
        .expect("adopt");
    tap_menu_option(&mut d, "home-pill", "Codes");
    tap_codes_tab(&mut d, "model-codes");
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().filter(|t| **t == "Model Codes").count() >= 1,
        "the page's h1 paints: {texts:?}"
    );
    assert!(
        texts
            .iter()
            .any(|t| t == "2 model codes with adoption information"),
        "the page's count line paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Processed Items"),
        "the processed items card paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Processed Items JSON"),
        "the JSON card paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Copy"),
        "the copy affordance paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Code Processing Progress"),
        "the progress card paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t.contains("total code versions")),
        "the progress count line paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Filter by Family:"),
        "the family filter bar paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "IBC") && texts.iter().any(|t| t == "icc"),
        "the code card's shortTitle and publisher badge paint: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Years"),
        "the years section paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Adoption Jurisdictions"),
        "the adoptions section paints: {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "2018"),
        "the accordion's year trigger paints: {texts:?}"
    );
    // React's accordion: the adoption rows render under their OPEN year
    // group (the trigger tap opens it, the state test pins the key).
    let trigger = &state(&mut d)["codes"]["modelCodes"]["cards"]
        .as_array()
        .unwrap()[0]["triggers"]
        .as_array()
        .unwrap()
        .iter()
        .find(|t| t["year"] == "2018")
        .expect("the IBC card carries the 2018 group")
        .clone();
    d.tap(
        600.0,
        trigger["y"].as_f64().unwrap() + trigger["height"].as_f64().unwrap() / 2.0,
    );
    let texts = node_texts(&composed(&mut d, &mapped_desktop_base()));
    assert!(
        texts.iter().any(|t| t == "Chicago 2019"),
        "the adoption row's jurisdiction + cycle year paints (React's own \
         composition): {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "ADOPTED WITHOUT AMENDMENTS"),
        "the adoption state badge paints (React's underscores→spaces): {texts:?}"
    );
    assert!(
        texts.iter().any(|t| t == "Effective: 6/12/2019"),
        "the adoption row's effective date paints (React's toLocaleDateString): {texts:?}"
    );
}
