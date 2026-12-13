//! Stage A goldens for RUST-06: behavior triples transcribed from
//! `luvatrix_core/core/figma_interactions.py` and
//! `tests/test_figma_interactions.py` BEFORE porting. Each golden is a
//! (prototype fixture, event, expected new state) triple run headless —
//! no GPU, no Python.
//!
//! The main fixture transcribes the Python suite's Assistant-page prototype
//! (Home/Detail/Modal/Deep section) with the same coordinates, ids, colors,
//! and action vocabulary, extended with key-trigger, drag, deco/hidden hit
//! nodes, and containing-instance rules the Python suite exercises only at
//! parse time. All assertions mirror the Python test's observable state:
//! current frame, back stack, overlays, instance variants, variables,
//! content offset, warnings, and the composed frame's paint.

use super::event::InteractionEvent;
use super::interpreter::{AppliedAction, DispatchOutcome, InteractionInterpreter};
use luvatrix_scene::{
    Navigation, Rgba, SceneFrame, SceneNode, ScenePrototype, Transition, VariableValue,
};

// ── fixtures ───────────────────────────────────────────────────────────────

/// The transcribed Assistant prototype (Python `_document()`), plus nodes
/// covering key triggers, drag, deco/hidden hit nodes, and the containing
/// instance rules.
fn main_prototype_json() -> String {
    r#"{
  "version": 0,
  "start_frame_id": "9000:1",
  "frames": [
    {
      "id": "9000:1", "name": "Home",
      "x": 0.0, "y": 0.0, "width": 480.0, "height": 360.0,
      "hit_nodes": [
        {"node_id": "9000:2", "x": 20.0, "y": 20.0, "width": 662.0, "height": 56.0,
         "instance_id": "9000:2", "z_index": 1},
        {"node_id": "9000:2;pill", "x": 40.0, "y": 30.0, "width": 20.0, "height": 20.0,
         "instance_id": "9000:2", "z_index": 2},
        {"node_id": "9000:3", "x": 20.0, "y": 100.0, "width": 100.0, "height": 40.0,
         "z_index": 3},
        {"node_id": "9000:3;deco", "x": 20.0, "y": 100.0, "width": 100.0, "height": 40.0,
         "z_index": 99},
        {"node_id": "9000:4", "x": 20.0, "y": 160.0, "width": 100.0, "height": 40.0,
         "z_index": 4},
        {"node_id": "9000:5", "x": 20.0, "y": 220.0, "width": 100.0, "height": 40.0,
         "z_index": 5},
        {"node_id": "9000:7", "x": 20.0, "y": 320.0, "width": 100.0, "height": 30.0,
         "z_index": 6},
        {"node_id": "9000:6", "x": 20.0, "y": 280.0, "width": 100.0, "height": 40.0,
         "z_index": 7},
        {"node_id": "9000:8", "x": 200.0, "y": 20.0, "width": 60.0, "height": 24.0,
         "z_index": 8},
        {"node_id": "9000:1;anykey", "x": 200.0, "y": 50.0, "width": 60.0, "height": 24.0,
         "z_index": 9},
        {"node_id": "9000:1;hidden", "x": 200.0, "y": 80.0, "width": 60.0, "height": 24.0,
         "visible": false, "z_index": 10},
        {"node_id": "9000:1;loose", "x": 20.0, "y": 200.0, "width": 40.0, "height": 20.0,
         "z_index": 11}
      ],
      "base_nodes": [
        {"type": "rect", "x": 0.0, "y": 0.0, "width": 480.0, "height": 360.0,
         "color_rgba": [250, 250, 249, 255], "z_index": 0}
      ],
      "variants": [
        {"instance_id": "9000:2", "variant_id": "2:35787",
         "nodes": [{"type": "rounded_rect", "x": 20.0, "y": 20.0, "width": 662.0,
                    "height": 56.0, "radius": 8.0, "color_rgba": [255, 255, 255, 255],
                    "z_index": 1}]},
        {"instance_id": "9000:2", "variant_id": "2:35793",
         "nodes": [{"type": "rounded_rect", "x": 20.0, "y": 20.0, "width": 662.0,
                    "height": 56.0, "radius": 8.0, "color_rgba": [241, 241, 234, 255],
                    "z_index": 1}]},
        {"instance_id": "9000:2", "variant_id": "2:35799",
         "nodes": [{"type": "rounded_rect", "x": 20.0, "y": 20.0, "width": 662.0,
                    "height": 56.0, "radius": 8.0, "color_rgba": [235, 236, 235, 255],
                    "z_index": 1}]}
      ]
    },
    {
      "id": "9000:9", "name": "Detail",
      "x": 0.0, "y": 0.0, "width": 480.0, "height": 360.0,
      "hit_nodes": [
        {"node_id": "9000:10", "x": 20.0, "y": 20.0, "width": 80.0, "height": 32.0,
         "z_index": 1},
        {"node_id": "9000:11", "x": 20.0, "y": 80.0, "width": 100.0, "height": 40.0,
         "z_index": 2},
        {"node_id": "9000:12", "x": 20.0, "y": 140.0, "width": 100.0, "height": 40.0,
         "z_index": 3},
        {"node_id": "9000:9;key", "x": 200.0, "y": 20.0, "width": 60.0, "height": 24.0,
         "z_index": 4}
      ],
      "base_nodes": [
        {"type": "rect", "x": 0.0, "y": 0.0, "width": 480.0, "height": 360.0,
         "color_rgba": [255, 255, 255, 255], "z_index": 0}
      ]
    },
    {
      "id": "9000:20", "name": "Modal",
      "x": 90.0, "y": 130.0, "width": 300.0, "height": 100.0,
      "hit_nodes": [
        {"node_id": "9000:21", "x": 350.0, "y": 140.0, "width": 30.0, "height": 30.0,
         "z_index": 1}
      ],
      "base_nodes": [
        {"type": "rect", "x": 0.0, "y": 0.0, "width": 300.0, "height": 100.0,
         "color_rgba": [255, 255, 255, 255], "z_index": 0}
      ]
    },
    {
      "id": "9000:30", "name": "Deep section",
      "x": 0.0, "y": 400.0, "width": 480.0, "height": 200.0,
      "hit_nodes": [],
      "base_nodes": [
        {"type": "rect", "x": 0.0, "y": 0.0, "width": 480.0, "height": 200.0,
         "color_rgba": [241, 241, 234, 255], "z_index": 0}
      ]
    }
  ],
  "entries": [
    {"node_id": "9000:2", "trigger": "on_hover", "actions": [
      {"type": "node", "navigation": "change_to", "destination_id": "2:35793"}]},
    {"node_id": "9000:2", "trigger": "on_click", "actions": [
      {"type": "node", "navigation": "change_to", "destination_id": "2:35799"}]},
    {"node_id": "9000:2;pill", "trigger": "on_hover", "actions": [
      {"type": "node", "navigation": "change_to", "destination_id": "2:35793"}]},
    {"node_id": "9000:2;pill", "trigger": "on_click", "actions": [
      {"type": "node", "navigation": "change_to", "destination_id": "2:35799"}]},
    {"node_id": "9000:3", "trigger": "on_click", "actions": [
      {"type": "node", "navigation": "navigate", "destination_id": "9000:9",
       "transition": {"easing": "smart_animate", "duration_ms": 300.0}},
      {"type": "set_variable", "variable_id": "VariableID:abc123/10064:1", "value": true},
      {"type": "conditional", "conditional_id": "c1"}]},
    {"node_id": "9000:3", "trigger": "on_drag", "actions": [
      {"type": "set_variable", "variable_id": "9000:1;dragged", "value": true}]},
    {"node_id": "9000:4", "trigger": "on_hover", "actions": [
      {"type": "url", "url": "https://example.test"}]},
    {"node_id": "9000:5", "trigger": "after_timeout", "actions": [
      {"type": "node", "navigation": "navigate", "destination_id": "9000:9"}]},
    {"node_id": "9000:6", "trigger": "on_press", "actions": [
      {"type": "node", "navigation": "navigate", "destination_id": "9000:9"}]},
    {"node_id": "9000:7", "trigger": "on_click", "actions": [
      {"type": "conditional", "conditional_id": "c1"}]},
    {"node_id": "9000:8", "trigger": "key_down", "key_codes": ["Enter", "k"], "actions": [
      {"type": "node", "navigation": "navigate", "destination_id": "9000:9"}]},
    {"node_id": "9000:1;anykey", "trigger": "key_down", "key_codes": [], "actions": [
      {"type": "set_variable", "variable_id": "9000:1;anykey", "value": true}]},
    {"node_id": "9000:1;hidden", "trigger": "after_timeout", "actions": [
      {"type": "set_variable", "variable_id": "9000:1;fired", "value": true}]},
    {"node_id": "9000:1;loose", "trigger": "on_click", "actions": [
      {"type": "node", "navigation": "change_to", "destination_id": "2:35799"}]},
    {"node_id": "9000:10", "trigger": "on_click", "actions": [
      {"type": "node", "navigation": "back", "destination_id": "9000:1"}]},
    {"node_id": "9000:11", "trigger": "on_click", "actions": [
      {"type": "node", "navigation": "overlay", "destination_id": "9000:20"}]},
    {"node_id": "9000:12", "trigger": "on_click", "actions": [
      {"type": "node", "navigation": "scroll_to", "destination_id": "9000:30"}]},
    {"node_id": "9000:9;key", "trigger": "key_down", "key_codes": ["b"], "actions": [
      {"type": "node", "navigation": "navigate", "destination_id": "9000:1"}]},
    {"node_id": "9000:21", "trigger": "on_click", "actions": [
      {"type": "node", "navigation": "close_overlay", "destination_id": "9000:20"}]}
  ],
  "conditionals": [
    {"id": "c1", "expression_variable_id": "VariableID:abc123/10064:1",
     "then_actions": [
       {"type": "set_variable", "variable_id": "VariableID:abc123/10064:2", "value": "then"}],
     "else_actions": [
       {"type": "set_variable", "variable_id": "VariableID:abc123/10064:2", "value": "else"}]}
  ],
  "variant_selections": [
    {"instance_id": "9000:2", "variant_id": "2:35787"}
  ]
}"#
    .to_string()
}

fn interpreter() -> InteractionInterpreter {
    let prototype = ScenePrototype::from_json_str(&main_prototype_json())
        .unwrap_or_else(|err| panic!("main fixture must parse: {err}"));
    InteractionInterpreter::new(prototype).unwrap_or_else(|err| panic!("fixture is valid: {err}"))
}

fn click(engine: &mut InteractionInterpreter, x: f64, y: f64) {
    engine.dispatch(InteractionEvent::PointerDown { x, y });
    engine.dispatch(InteractionEvent::PointerUp { x, y });
}

fn move_to(engine: &mut InteractionInterpreter, x: f64, y: f64) -> DispatchOutcome {
    engine.dispatch(InteractionEvent::PointerMove { x, y })
}

fn rounded_rects(frame: &SceneFrame) -> Vec<Rgba> {
    frame
        .nodes
        .iter()
        .filter_map(|node| match node {
            SceneNode::RoundedRect { color_rgba, .. } => Some(*color_rgba),
            _ => None,
        })
        .collect()
}

fn expect_navigation(applied: &AppliedAction, navigation: Navigation) {
    let AppliedAction::Node {
        navigation: nav, ..
    } = applied
    else {
        panic!("expected a node action, got {applied:?}");
    };
    assert_eq!(nav, &navigation);
}

fn small_prototype(text: &str) -> InteractionInterpreter {
    let prototype = ScenePrototype::from_json_str(text)
        .unwrap_or_else(|err| panic!("fixture must parse: {err}"));
    InteractionInterpreter::new(prototype).unwrap_or_else(|err| panic!("fixture is valid: {err}"))
}

// ── frame graph ────────────────────────────────────────────────────────────

#[test]
fn start_frame_comes_from_the_prototype_start_node() {
    let engine = interpreter();
    assert_eq!(engine.current_frame_id(), "9000:1");
    assert_eq!(engine.revision(), 1);
}

#[test]
fn composed_frame_carries_frame_header_and_z_order() {
    let engine = interpreter();
    let frame = engine.current_frame();
    assert_eq!(frame.revision, 1);
    assert_eq!(frame.logical_width, 480);
    assert_eq!(frame.logical_height, 360);
    assert_eq!(frame.display_width, 480);
    assert_eq!(frame.display_height, 360);
    assert_eq!(frame.content_offset_x, 0.0);
    assert_eq!(frame.content_offset_y, 0.0);
    // Base node plus the initial variant selection's group paint.
    assert_eq!(frame.nodes.len(), 2);
    let z: Vec<i64> = frame.nodes.iter().map(SceneNode::z_index).collect();
    assert_eq!(z, vec![0, 1]);
    assert!(
        rounded_rects(&frame).contains(&Rgba(255, 255, 255, 255)),
        "the default variant group paints the row"
    );
}

// ── navigation ─────────────────────────────────────────────────────────────

#[test]
fn click_navigates_and_back_returns() {
    let mut engine = interpreter();
    let outcome = engine.dispatch(InteractionEvent::PointerDown { x: 60.0, y: 110.0 });
    assert!(outcome.executed.is_empty(), "on_press has no entry on go");
    let outcome = engine.dispatch(InteractionEvent::PointerUp { x: 60.0, y: 110.0 });
    assert_eq!(outcome.executed.len(), 3);
    expect_navigation(&outcome.executed[0], Navigation::Navigate);
    assert_eq!(
        outcome.executed[1],
        AppliedAction::SetVariable {
            variable_id: "VariableID:abc123/10064:1".to_string()
        }
    );
    assert_eq!(
        outcome.executed[2],
        AppliedAction::Conditional {
            conditional_id: "c1".to_string()
        }
    );
    assert_eq!(engine.current_frame_id(), "9000:9");
    assert_eq!(engine.back_stack(), &["9000:1".to_string()]);

    click(&mut engine, 50.0, 36.0);
    assert_eq!(engine.current_frame_id(), "9000:1");
    assert!(engine.back_stack().is_empty());
}

#[test]
fn navigate_entry_surfaces_its_transition() {
    let mut engine = interpreter();
    engine.dispatch(InteractionEvent::PointerDown { x: 60.0, y: 110.0 });
    let outcome = engine.dispatch(InteractionEvent::PointerUp { x: 60.0, y: 110.0 });
    let AppliedAction::Node {
        navigation,
        destination_id,
        transition,
    } = &outcome.executed[0]
    else {
        panic!("expected the navigate action first");
    };
    assert_eq!(navigation, &Navigation::Navigate);
    assert_eq!(destination_id.as_deref(), Some("9000:9"));
    assert_eq!(
        transition.as_ref(),
        Some(&Transition {
            easing: "smart_animate".to_string(),
            duration_ms: 300.0,
        })
    );
}

#[test]
fn press_trigger_navigates_on_pointer_down() {
    let mut engine = interpreter();
    engine.dispatch(InteractionEvent::PointerDown { x: 60.0, y: 290.0 });
    assert_eq!(engine.current_frame_id(), "9000:9");
}

#[test]
fn timeout_trigger_navigates() {
    let mut engine = interpreter();
    let outcome = engine.dispatch(InteractionEvent::Timeout);
    // The visible "auto" node navigates and the hidden node's timer entry
    // fires too (the engine's timeout walk ignores visibility).
    assert_eq!(outcome.executed.len(), 2);
    expect_navigation(&outcome.executed[0], Navigation::Navigate);
    assert_eq!(
        outcome.executed[1],
        AppliedAction::SetVariable {
            variable_id: "9000:1;fired".to_string()
        }
    );
    assert_eq!(engine.current_frame_id(), "9000:9");
}

#[test]
fn hidden_timeout_node_still_fires() {
    let mut engine = interpreter();
    engine.dispatch(InteractionEvent::Timeout);
    assert_eq!(
        engine.variable("9000:1;fired"),
        Some(&VariableValue::Bool(true))
    );
}

#[test]
fn scroll_to_sets_content_offset() {
    let mut engine = interpreter();
    click(&mut engine, 60.0, 110.0);
    click(&mut engine, 60.0, 160.0);
    assert_eq!(engine.content_offset(), (0.0, 400.0));
    let frame = engine.current_frame();
    assert_eq!(frame.content_offset_x, 0.0);
    assert_eq!(frame.content_offset_y, 400.0);
}

#[test]
fn navigate_resets_content_offset_back_does_not() {
    let mut engine = interpreter();
    click(&mut engine, 60.0, 110.0);
    click(&mut engine, 60.0, 160.0);
    assert_eq!(engine.content_offset(), (0.0, 400.0));
    // BACK keeps the offset (the engine never resets it there).
    click(&mut engine, 50.0, 36.0);
    assert_eq!(engine.current_frame_id(), "9000:1");
    assert_eq!(engine.content_offset(), (0.0, 400.0));
    // NAVIGATE resets it.
    click(&mut engine, 60.0, 110.0);
    assert_eq!(engine.content_offset(), (0.0, 0.0));
}

#[test]
fn scroll_to_missing_target_is_a_state_no_op() {
    let text = r#"{
  "version": 0,
  "start_frame_id": "s",
  "frames": [
    {"id": "s", "name": "S", "x": 0.0, "y": 0.0, "width": 100.0, "height": 100.0,
     "hit_nodes": [{"node_id": "t", "x": 10.0, "y": 10.0, "width": 20.0, "height": 20.0,
                    "z_index": 0}]}
  ],
  "entries": [
    {"node_id": "t", "trigger": "on_click", "actions": [
      {"type": "node", "navigation": "scroll_to", "destination_id": "missing"}]}
  ]
}"#;
    let mut engine = small_prototype(text);
    engine.dispatch(InteractionEvent::PointerDown { x: 15.0, y: 15.0 });
    let outcome = engine.dispatch(InteractionEvent::PointerUp { x: 15.0, y: 15.0 });
    // The action is applied (the engine returns it) but the offset is
    // untouched — the target does not exist.
    assert_eq!(outcome.executed.len(), 1);
    expect_navigation(&outcome.executed[0], Navigation::ScrollTo);
    assert_eq!(engine.content_offset(), (0.0, 0.0));
}

// ── overlays ───────────────────────────────────────────────────────────────

#[test]
fn overlay_open_close_and_base_shielding() {
    let mut engine = interpreter();
    click(&mut engine, 60.0, 110.0);
    click(&mut engine, 60.0, 100.0);
    assert_eq!(engine.overlays(), &["9000:20".to_string()]);

    // While the overlay is open, the base screen is not hit-testable:
    // clicking the "deep" node's box does nothing.
    click(&mut engine, 60.0, 160.0);
    assert_eq!(engine.content_offset(), (0.0, 0.0));
    assert_eq!(engine.overlays(), &["9000:20".to_string()]);

    // The overlay's close button: Detail sits at the canvas origin, so the
    // frame-relative click equals the canvas point (the interpreter
    // translates by the frame origin for canvas-space overlay hit boxes).
    click(&mut engine, 365.0, 155.0);
    assert!(engine.overlays().is_empty());
    assert_eq!(engine.current_frame_id(), "9000:9");
}

#[test]
fn overlay_nodes_compose_shifted_onto_the_canvas_box() {
    let mut engine = interpreter();
    click(&mut engine, 60.0, 110.0);
    click(&mut engine, 60.0, 100.0);
    let frame = engine.current_frame();
    // Detail's base rect, then the modal's white rect at its position
    // relative to Detail (Detail sits at the canvas origin, so the
    // frame-relative shift equals the modal's canvas box) in one z-band
    // above the max base z.
    assert_eq!(frame.nodes.len(), 2);
    let SceneNode::Rect {
        x,
        y,
        z_index,
        color_rgba,
        ..
    } = &frame.nodes[1]
    else {
        panic!("expected the shifted modal rect, got {:?}", frame.nodes[1]);
    };
    assert_eq!((*x, *y), (90.0, 130.0));
    assert_eq!(*color_rgba, Rgba(255, 255, 255, 255));
    assert_eq!(*z_index, 1, "overlay band is max base z + 1");
}

#[test]
fn stacked_overlays_hit_test_topmost_only() {
    let text = r#"{
  "version": 0,
  "start_frame_id": "edge",
  "frames": [
    {"id": "edge", "name": "Edge", "x": 0.0, "y": 0.0, "width": 100.0, "height": 100.0,
     "hit_nodes": [
       {"node_id": "n3", "x": 30.0, "y": 10.0, "width": 20.0, "height": 20.0, "z_index": 1}
     ]},
    {"id": "o1", "name": "O1", "x": 0.0, "y": 0.0, "width": 50.0, "height": 50.0,
     "hit_nodes": [
       {"node_id": "c1", "x": 5.0, "y": 5.0, "width": 10.0, "height": 10.0, "z_index": 0},
       {"node_id": "stack", "x": 5.0, "y": 20.0, "width": 10.0, "height": 10.0, "z_index": 1}
     ]},
    {"id": "o2", "name": "O2", "x": 20.0, "y": 20.0, "width": 50.0, "height": 50.0,
     "hit_nodes": [
       {"node_id": "c2", "x": 25.0, "y": 25.0, "width": 10.0, "height": 10.0, "z_index": 0}
     ]}
  ],
  "entries": [
    {"node_id": "n3", "trigger": "on_click", "actions": [
      {"type": "node", "navigation": "overlay", "destination_id": "o1"}]},
    {"node_id": "stack", "trigger": "on_click", "actions": [
      {"type": "node", "navigation": "overlay", "destination_id": "o2"}]},
    {"node_id": "c1", "trigger": "on_click", "actions": [
      {"type": "node", "navigation": "close_overlay"}]},
    {"node_id": "c2", "trigger": "on_click", "actions": [
      {"type": "node", "navigation": "close_overlay"}]}
  ]
}"#;
    let mut engine = small_prototype(text);

    click(&mut engine, 40.0, 15.0);
    assert_eq!(engine.overlays(), &["o1".to_string()]);
    // An overlay node can stack a second overlay while its frame is
    // topmost.
    click(&mut engine, 10.0, 25.0);
    assert_eq!(engine.overlays(), &["o1".to_string(), "o2".to_string()]);

    // With o2 topmost, a point inside o1's close button but outside o2's
    // box hits nothing — lower overlays are shielded too.
    click(&mut engine, 7.0, 7.0);
    assert_eq!(engine.overlays(), &["o1".to_string(), "o2".to_string()]);

    // The base screen stays shielded while any overlay is open.
    click(&mut engine, 40.0, 15.0);
    assert_eq!(engine.overlays(), &["o1".to_string(), "o2".to_string()]);

    // o2's close button (canvas 25..35, 25..35; the edge frame sits at the
    // canvas origin so the frame-relative click equals it) pops back to o1.
    click(&mut engine, 30.0, 30.0);
    assert_eq!(engine.overlays(), &["o1".to_string()]);
    // And now o1's close button works again.
    click(&mut engine, 7.0, 7.0);
    assert!(engine.overlays().is_empty());
    // Base is hit-testable once more.
    click(&mut engine, 40.0, 15.0);
    assert_eq!(engine.overlays(), &["o1".to_string()]);
}

// ── variants ───────────────────────────────────────────────────────────────

#[test]
fn hover_swaps_variant_state_and_repaints() {
    let mut engine = interpreter();

    move_to(&mut engine, 100.0, 40.0);
    assert_eq!(
        engine.instance_variants().get("9000:2"),
        Some(&"2:35793".to_string())
    );
    let frame = engine.current_frame();
    assert!(
        rounded_rects(&frame).contains(&Rgba(241, 241, 234, 255)),
        "hover variant must repaint the row"
    );

    move_to(&mut engine, 10.0, 200.0);
    assert!(!engine.instance_variants().contains_key("9000:2"));
    let frame = engine.current_frame();
    assert!(
        rounded_rects(&frame).contains(&Rgba(255, 255, 255, 255)),
        "leaving the row must repaint the default variant"
    );

    click(&mut engine, 100.0, 40.0);
    assert_eq!(
        engine.instance_variants().get("9000:2"),
        Some(&"2:35799".to_string())
    );
    let frame = engine.current_frame();
    assert!(
        rounded_rects(&frame).contains(&Rgba(235, 236, 235, 255)),
        "click variant must stick"
    );
}

#[test]
fn click_inside_instance_resolves_containing_instance() {
    // The pill is a child of the row instance: clicking it flips the
    // instance's variant through the baked instance_id.
    let mut engine = interpreter();
    click(&mut engine, 50.0, 40.0);
    assert_eq!(
        engine.instance_variants().get("9000:2"),
        Some(&"2:35799".to_string())
    );
}

#[test]
fn hover_beats_persistent_until_leave() {
    let mut engine = interpreter();
    click(&mut engine, 100.0, 40.0); // persistent click variant
    move_to(&mut engine, 100.0, 40.0); // hover the same node
    assert_eq!(
        engine.instance_variants().get("9000:2"),
        Some(&"2:35793".to_string()),
        "hover overrides the persistent selection"
    );
    move_to(&mut engine, 10.0, 200.0); // leave
    assert_eq!(
        engine.instance_variants().get("9000:2"),
        Some(&"2:35799".to_string()),
        "leaving restores the persistent click variant"
    );
}

#[test]
fn hover_variant_revert_is_keyed_by_node_id_transcribed_quirk() {
    // Transcribed quirk, pinned deliberately (Bugbot pass finding, medium,
    // relayed to the engine's owner): the Python engine pops hover variants
    // by the hovered NODE id (figma_interactions.py `_dispatch_move`) while
    // CHANGE_TO writes them keyed by the containing INSTANCE id, so a hover
    // flip fired from a child node inside an instance never reverts on
    // leave. Parity with the engine is this row's gate, so the interpreter
    // mirrors it exactly; hovering the instance node itself (node id ==
    // instance id) still reverts normally.
    let mut engine = interpreter();
    move_to(&mut engine, 50.0, 40.0); // hover the pill, a child of instance 9000:2
    assert_eq!(
        engine.instance_variants().get("9000:2"),
        Some(&"2:35793".to_string()),
        "the pill's hover flip targets the containing instance"
    );
    // Leave: the revert is keyed by the pill's node id, so the
    // instance-keyed hover variant persists — exactly like the engine.
    move_to(&mut engine, 10.0, 200.0);
    assert_eq!(
        engine.instance_variants().get("9000:2"),
        Some(&"2:35793".to_string()),
        "transcribed quirk: leaving a child node never reverts the instance's hover variant"
    );
    // Hovering the instance node itself reverts normally (its node id is
    // the instance id), which is why the Python suite never sees the quirk.
    move_to(&mut engine, 100.0, 40.0);
    move_to(&mut engine, 10.0, 200.0);
    assert!(
        !engine.instance_variants().contains_key("9000:2"),
        "hovering the instance node itself still reverts"
    );
}

#[test]
fn change_to_without_instance_warns_and_noops() {
    let mut engine = interpreter();
    click(&mut engine, 30.0, 205.0); // the loose node has no instance_id
    assert_eq!(
        engine.warnings(),
        &["CHANGE_TO_WITHOUT_INSTANCE".to_string()],
        "warn once, exactly like the engine"
    );
    assert!(engine.instance_variants().is_empty());
    // A second click does not warn again.
    click(&mut engine, 30.0, 205.0);
    assert_eq!(engine.warnings().len(), 1);
}

// ── variables and conditionals ─────────────────────────────────────────────

#[test]
fn set_variable_and_conditional_dispatch() {
    let mut engine = interpreter();

    click(&mut engine, 60.0, 110.0); // "go": navigate + set(true) + conditional

    assert_eq!(
        engine.variable("VariableID:abc123/10064:1"),
        Some(&VariableValue::Bool(true))
    );
    // The conditional's boolean expression sees the just-set variable, so
    // the then branch runs.
    assert_eq!(
        engine.variable("VariableID:abc123/10064:2"),
        Some(&VariableValue::String("then".to_string()))
    );

    // The else branch: flip the variable (host-side write — the engine's
    // runtime override point), go back, and click the conditional-only
    // node.
    engine.set_variable("VariableID:abc123/10064:1", VariableValue::Bool(false));
    click(&mut engine, 50.0, 36.0);
    click(&mut engine, 60.0, 335.0);
    assert_eq!(
        engine.variable("VariableID:abc123/10064:2"),
        Some(&VariableValue::String("else".to_string()))
    );
}

// ── unsupported vocabulary ──────────────────────────────────────────────────

#[test]
fn url_action_warns_once_and_noops() {
    let mut engine = interpreter();
    move_to(&mut engine, 60.0, 180.0); // hover the ghost node -> url action
    assert_eq!(engine.warnings(), &["URL".to_string()]);
    // The URL action never executes anything.
    assert!(engine.instance_variants().is_empty());
    engine.dispatch(InteractionEvent::PointerDown { x: 60.0, y: 180.0 });
    assert_eq!(engine.warnings(), &["URL".to_string()]);
    assert_eq!(engine.current_frame_id(), "9000:1");
    assert_eq!(engine.revision(), 1, "no applied action, no new revision");
}

#[test]
fn unsupported_navigation_warns_once_and_noops() {
    let text = r#"{
  "version": 0,
  "start_frame_id": "edge",
  "frames": [
    {"id": "edge", "name": "Edge", "x": 0.0, "y": 0.0, "width": 100.0, "height": 100.0,
     "hit_nodes": [{"node_id": "n", "x": 10.0, "y": 10.0, "width": 20.0, "height": 20.0,
                    "z_index": 0}]}
  ],
  "entries": [
    {"node_id": "n", "trigger": "on_click", "actions": [
      {"type": "node", "navigation": "moon_walk"}]}
  ]
}"#;
    let mut engine = small_prototype(text);
    click(&mut engine, 15.0, 15.0);
    assert_eq!(
        engine.warnings(),
        &["UNSUPPORTED_NAVIGATION:moon_walk".to_string()]
    );
    click(&mut engine, 15.0, 15.0);
    assert_eq!(engine.warnings().len(), 1);
    assert_eq!(engine.current_frame_id(), "edge");
}

#[test]
fn no_op_navigation_paths_stay_silent() {
    // Empty back stack and empty overlay stack no-op without warnings,
    // exactly like the engine's silent `return None` paths; missing
    // destinations warn once per kind.
    let text = r#"{
  "version": 0,
  "start_frame_id": "edge",
  "frames": [
    {"id": "edge", "name": "Edge", "x": 0.0, "y": 0.0, "width": 100.0, "height": 100.0,
     "hit_nodes": [{"node_id": "n", "x": 10.0, "y": 10.0, "width": 20.0, "height": 20.0,
                    "z_index": 0}]}
  ],
  "entries": [
    {"node_id": "n", "trigger": "on_click", "actions": [
      {"type": "node", "navigation": "back"}]},
    {"node_id": "n", "trigger": "on_press", "actions": [
      {"type": "node", "navigation": "close_overlay"}]},
    {"node_id": "n", "trigger": "on_hover", "actions": [
      {"type": "node", "navigation": "swap"}]},
    {"node_id": "n", "trigger": "after_timeout", "actions": [
      {"type": "node", "navigation": "navigate"}]}
  ]
}"#;
    let mut engine = small_prototype(text);

    click(&mut engine, 15.0, 15.0);
    assert!(engine.warnings().is_empty(), "back/close no-ops are silent");
    move_to(&mut engine, 15.0, 15.0);
    assert_eq!(engine.warnings(), &["SWAP_WITHOUT_DESTINATION".to_string()]);
    engine.dispatch(InteractionEvent::Timeout);
    assert_eq!(
        engine.warnings(),
        &[
            "SWAP_WITHOUT_DESTINATION".to_string(),
            "NAVIGATE_WITHOUT_DESTINATION".to_string()
        ]
    );
    assert_eq!(engine.current_frame_id(), "edge");
    assert_eq!(engine.revision(), 1);
}

// ── figma fix-round parity (tip 0bd2888): frame-relative overlays ─────────
//
// Transcribed from tests/test_figma_interactions.py's
// InteractionEngineOverlayGeometryTests: the current frame sits at a
// NON-ORIGIN canvas position, so the raw-canvas overlay semantics the
// first port transcribed are observable here. The engine now (1) composes
// overlay content at overlay.canvas - frame.canvas, (2) translates
// frame-relative event points back to canvas for overlay hit boxes, and
// (3) drops the overlay's ClearNode at compose.

fn overlay_geometry_prototype_json() -> String {
    r#"{
  "version": 0,
  "start_frame_id": "9200:1",
  "frames": [
    {"id": "9200:1", "name": "Home",
     "x": 1000.0, "y": 500.0, "width": 480.0, "height": 360.0,
     "hit_nodes": [
       {"node_id": "9200:2", "x": 1020.0, "y": 520.0, "width": 100.0,
        "height": 40.0, "z_index": 0}
     ],
     "base_nodes": [
       {"type": "clear", "color_rgba": [250, 250, 249, 255]}
     ]},
    {"id": "9200:20", "name": "Modal",
     "x": 1080.0, "y": 560.0, "width": 300.0, "height": 100.0,
     "hit_nodes": [
       {"node_id": "9200:21", "x": 1300.0, "y": 600.0, "width": 30.0,
        "height": 30.0, "z_index": 0}
     ],
     "base_nodes": [
       {"type": "clear", "color_rgba": [255, 255, 255, 255]},
       {"type": "rect", "x": 0.0, "y": 0.0, "width": 300.0, "height": 100.0,
        "color_rgba": [255, 255, 255, 255], "z_index": 0},
       {"type": "rect", "x": 220.0, "y": 40.0, "width": 30.0, "height": 30.0,
        "color_rgba": [185, 28, 28, 255], "z_index": 1}
     ]}
  ],
  "entries": [
    {"node_id": "9200:2", "trigger": "on_click", "actions": [
      {"type": "node", "navigation": "overlay", "destination_id": "9200:20"}]},
    {"node_id": "9200:21", "trigger": "on_click", "actions": [
      {"type": "node", "navigation": "close_overlay"}]}
  ]
}"#
    .to_string()
}

#[test]
fn overlay_paints_relative_to_current_frame_origin() {
    let mut engine = small_prototype(&overlay_geometry_prototype_json());
    // Home-relative click on the open-modal button (canvas 1020,520
    // against the frame origin 1000,500).
    click(&mut engine, 40.0, 40.0);
    assert_eq!(engine.overlays(), &["9200:20".to_string()]);

    let frame = engine.current_frame();
    // The overlay composes at overlay.canvas - frame.canvas =
    // (1080,560) - (1000,500) = (80,60), and its close button (canvas
    // 1300,600) lands at frame-relative (300,100) — not at raw canvas
    // coordinates.
    let close_rects: Vec<(f64, f64)> = frame
        .nodes
        .iter()
        .filter_map(|node| match node {
            SceneNode::Rect {
                x,
                y,
                color_rgba: Rgba(185, 28, 28, 255),
                ..
            } => Some((*x, *y)),
            _ => None,
        })
        .collect();
    assert_eq!(
        close_rects,
        vec![(300.0, 100.0)],
        "the overlay must paint relative to the current frame origin"
    );
    let modal_rects: Vec<(f64, f64)> = frame
        .nodes
        .iter()
        .filter_map(|node| match node {
            SceneNode::Rect {
                x,
                y,
                color_rgba: Rgba(255, 255, 255, 255),
                ..
            } => Some((*x, *y)),
            _ => None,
        })
        .collect();
    assert_eq!(modal_rects, vec![(80.0, 60.0)]);
}

#[test]
fn overlay_hit_tests_in_frame_relative_space() {
    let mut engine = small_prototype(&overlay_geometry_prototype_json());
    click(&mut engine, 40.0, 40.0); // open the overlay
                                    // Home-relative click on the close button's center: canvas
                                    // (1315,615) against the frame origin (1000,500).
    click(&mut engine, 315.0, 115.0);
    assert!(
        engine.overlays().is_empty(),
        "frame-relative points must hit overlay nodes"
    );
}

#[test]
fn overlay_clear_node_is_dropped_at_compose() {
    let mut engine = small_prototype(&overlay_geometry_prototype_json());
    click(&mut engine, 40.0, 40.0);
    let frame = engine.current_frame();
    // Exactly one Clear remains — the base screen's. The overlay's own
    // Clear is dropped: compositing paints on top of the base screen, it
    // does not re-clear it.
    let clears = frame
        .nodes
        .iter()
        .filter(|node| matches!(node, SceneNode::Clear { .. }))
        .count();
    assert_eq!(clears, 1, "the overlay's ClearNode must be dropped");
    // The close button composes above the base content's z band.
    let close_z = frame
        .nodes
        .iter()
        .filter_map(|node| match node {
            SceneNode::Rect {
                z_index,
                color_rgba: Rgba(185, 28, 28, 255),
                ..
            } => Some(*z_index),
            _ => None,
        })
        .next_back();
    assert_eq!(close_z, Some(1));
}

#[test]
fn conditional_expression_reads_the_same_id_space_as_set_variable() {
    // Post-fix-round parity: the engine normalizes short-ref conditional
    // expressions through the variable store so the condition reads what
    // SET_VARIABLE wrote. Scene v0 carries no runtime store — the contract
    // is that expression ids and set_variable ids share one space (the
    // authoring side normalizes through its store before emitting), so a
    // short-ref pair behaves exactly like a full-id pair.
    let text = r#"{
  "version": 0,
  "start_frame_id": "f",
  "frames": [
    {"id": "f", "name": "F", "x": 0.0, "y": 0.0, "width": 100.0, "height": 100.0,
     "hit_nodes": [{"node_id": "n", "x": 10.0, "y": 10.0, "width": 20.0,
                    "height": 20.0, "z_index": 0}]}
  ],
  "entries": [
    {"node_id": "n", "trigger": "on_click", "actions": [
      {"type": "set_variable", "variable_id": "abc/1", "value": true},
      {"type": "conditional", "conditional_id": "c2"}]}
  ],
  "conditionals": [
    {"id": "c2", "expression_variable_id": "abc/1",
     "then_actions": [
       {"type": "set_variable", "variable_id": "abc/2", "value": "then"}],
     "else_actions": [
       {"type": "set_variable", "variable_id": "abc/2", "value": "else"}]}
  ]
}"#;
    let mut engine = small_prototype(text);
    click(&mut engine, 15.0, 15.0);
    assert_eq!(engine.variable("abc/1"), Some(&VariableValue::Bool(true)));
    assert_eq!(
        engine.variable("abc/2"),
        Some(&VariableValue::String("then".to_string())),
        "the expression must read the just-set variable in the same id space"
    );
}

// ── key triggers ────────────────────────────────────────────────────────────

#[test]
fn key_trigger_fires_on_matching_key_only() {
    let mut engine = interpreter();
    // "z" matches no key code of the filtered entry, but the any-key entry
    // (empty key codes) fires on any key.
    engine.dispatch(InteractionEvent::KeyDown {
        key: Some("z".to_string()),
    });
    assert_eq!(
        engine.current_frame_id(),
        "9000:1",
        "filtered entry must not fire"
    );
    assert_eq!(
        engine.variable("9000:1;anykey"),
        Some(&VariableValue::Bool(true)),
        "empty key codes fire on any key"
    );

    let mut engine = interpreter();
    engine.dispatch(InteractionEvent::KeyDown {
        key: Some("k".to_string()),
    });
    assert_eq!(engine.current_frame_id(), "9000:9");
    assert_eq!(
        engine.variable("9000:1;anykey"),
        Some(&VariableValue::Bool(true))
    );
}

#[test]
fn key_trigger_with_no_key_fires_only_unfiltered_entries() {
    let mut engine = interpreter();
    engine.dispatch(InteractionEvent::KeyDown { key: None });
    assert_eq!(
        engine.current_frame_id(),
        "9000:1",
        "no key: filtered entries stay quiet"
    );
    assert_eq!(
        engine.variable("9000:1;anykey"),
        Some(&VariableValue::Bool(true))
    );
}

#[test]
fn key_triggers_only_fire_for_the_current_frame() {
    let mut engine = interpreter();
    engine.dispatch(InteractionEvent::KeyDown {
        key: Some("b".to_string()),
    });
    assert_eq!(
        engine.current_frame_id(),
        "9000:1",
        "the Detail-only key node is dormant on Home"
    );

    // On Detail the same key navigates — and NAVIGATE pushes onto the back
    // stack (unlike BACK, which pops it): first the go-click's Home entry,
    // then Detail itself.
    click(&mut engine, 60.0, 110.0);
    engine.dispatch(InteractionEvent::KeyDown {
        key: Some("b".to_string()),
    });
    assert_eq!(engine.current_frame_id(), "9000:1");
    assert_eq!(
        engine.back_stack(),
        &["9000:1".to_string(), "9000:9".to_string()]
    );
}

// ── hit-testing ─────────────────────────────────────────────────────────────

#[test]
fn non_interactive_and_invisible_nodes_do_not_shield() {
    let mut engine = interpreter();
    // The deco node (z 99, no entries) exactly covers "go"; clicking
    // through it still hits "go".
    click(&mut engine, 60.0, 110.0);
    assert_eq!(engine.current_frame_id(), "9000:9");

    let mut engine = interpreter();
    // A click in empty space presses and executes nothing.
    let outcome = engine.dispatch(InteractionEvent::PointerDown { x: 400.0, y: 300.0 });
    assert!(outcome.executed.is_empty());
    let outcome = engine.dispatch(InteractionEvent::PointerUp { x: 400.0, y: 300.0 });
    assert!(outcome.executed.is_empty());
    assert_eq!(engine.current_frame_id(), "9000:1");
}

#[test]
fn hit_testing_normalizes_the_frame_not_the_event() {
    // Transcribed coordinate contract: base-frame events are frame-local —
    // the engine shifts the node by the frame origin and compares against
    // the raw event.
    let text = r#"{
  "version": 0,
  "start_frame_id": "f",
  "frames": [
    {"id": "f", "name": "F", "x": 100.0, "y": 50.0, "width": 120.0, "height": 80.0,
     "hit_nodes": [
       {"node_id": "a", "x": 120.0, "y": 80.0, "width": 10.0, "height": 10.0, "z_index": 0},
       {"node_id": "deco", "x": 115.0, "y": 65.0, "width": 40.0, "height": 40.0, "z_index": 5}
     ]}
  ],
  "entries": [
    {"node_id": "a", "trigger": "on_click", "actions": [
      {"type": "set_variable", "variable_id": "hit", "value": true}]}
  ]
}"#;

    // Node "a" sits at canvas (120, 80); with the frame origin at
    // (100, 50) its hit window in event space is (20..30, 30..40). The
    // deco node covers the same point but carries no entries, so it never
    // shields.
    let mut engine = small_prototype(text);
    click(&mut engine, 25.0, 35.0);
    assert_eq!(engine.variable("hit"), Some(&VariableValue::Bool(true)));

    // Raw canvas coordinates do NOT hit the normalized base frame.
    let mut engine = small_prototype(text);
    click(&mut engine, 125.0, 85.0);
    assert_eq!(engine.variable("hit"), None);
}

// ── drag ────────────────────────────────────────────────────────────────────

#[test]
fn drag_fires_once_per_press_on_the_pressed_node() {
    let mut engine = interpreter();
    engine.dispatch(InteractionEvent::PointerDown { x: 60.0, y: 110.0 });
    let first = move_to(&mut engine, 60.0, 110.0);
    assert_eq!(first.executed.len(), 1);
    assert_eq!(
        first.executed[0],
        AppliedAction::SetVariable {
            variable_id: "9000:1;dragged".to_string()
        }
    );
    // Moving again within the same press does not re-fire.
    let second = move_to(&mut engine, 70.0, 115.0);
    assert!(second.executed.is_empty());
    // Releasing off the node clears the press without firing the click;
    // moving with no press does not drag.
    engine.dispatch(InteractionEvent::PointerUp { x: 400.0, y: 300.0 });
    let bare = move_to(&mut engine, 60.0, 110.0);
    assert!(bare.executed.is_empty());
    // Pressing again re-arms the drag.
    engine.dispatch(InteractionEvent::PointerDown { x: 60.0, y: 110.0 });
    let third = move_to(&mut engine, 70.0, 115.0);
    assert_eq!(third.executed.len(), 1);
}

// ── revisions ───────────────────────────────────────────────────────────────

#[test]
fn revision_bumps_once_per_applied_action() {
    let mut engine = interpreter();
    assert_eq!(engine.revision(), 1);
    click(&mut engine, 60.0, 110.0);
    assert_eq!(
        engine.revision(),
        4,
        "navigate + set + conditional = 3 bumps"
    );
    assert_eq!(engine.current_frame().revision, 4);
    click(&mut engine, 50.0, 36.0);
    assert_eq!(engine.revision(), 5);
    assert_eq!(engine.current_frame().revision, 5);
}

#[test]
fn parse_warnings_flow_through_to_the_interpreter() {
    // A prototype whose emitter dropped a teleport trigger carries the
    // parse warning; the interpreter never fires the dropped entry.
    let teleport_entry = r#"{"node_id": "9000:3", "trigger": "teleport", "actions": [
      {"type": "node", "navigation": "navigate", "destination_id": "9000:9"}]},"#;
    let text = main_prototype_json().replace(
        "  \"entries\": [",
        &format!("  \"entries\": [\n    {teleport_entry}"),
    );
    let prototype =
        ScenePrototype::from_json_str(&text).expect("unknown triggers parse tolerantly");
    assert!(prototype
        .warnings
        .iter()
        .any(|warning| warning.contains("teleport")));
    let mut engine = InteractionInterpreter::new(prototype).expect("valid prototype");
    click(&mut engine, 60.0, 110.0);
    assert_eq!(engine.current_frame_id(), "9000:9", "the click navigates");
    click(&mut engine, 50.0, 36.0);
    assert_eq!(engine.current_frame_id(), "9000:1");
    // The teleport entry never contributed an action: only the go click's
    // three actions plus the back fired.
    assert_eq!(engine.revision(), 5);
}
