//! Frame composition: projects the interpreter's state back into one
//! scene v0 `SceneFrame` per action, the data-driven twin of the Python
//! engine's `render()`.

use super::interpreter::InteractionInterpreter;
use luvatrix_scene::{PrototypeFrame, SceneFrame, SceneNode};
use std::collections::BTreeMap;

impl InteractionInterpreter {
    /// Compose the current frame: base nodes plus the variant groups for
    /// each instance's effective selection (initial, overridden by
    /// persistent, overridden by hover), overlay frames shifted onto their
    /// canvas positions one z-band above the composed content, and the
    /// retained content offset — mirroring the engine's `render()` node for
    /// node. The frame header carries the interpreter's revision.
    pub fn current_frame(&self) -> SceneFrame {
        let frame = &self.prototype.frames[self.current_frame_index()];
        let selections = self.effective_variants();
        let mut nodes = frame.base_nodes.clone();
        append_variant_nodes(&mut nodes, frame, &selections);

        // Each overlay composes in its own z-band above everything so far
        // (the engine's max-composed-z + 1 rule, so later overlays stack).
        let mut band = nodes.iter().map(SceneNode::z_index).max().unwrap_or(0);
        for overlay_id in self.overlays() {
            let overlay = &self.prototype.frames[self.frame_index[overlay_id]];
            let mut overlay_nodes = overlay.base_nodes.clone();
            append_variant_nodes(&mut overlay_nodes, overlay, &selections);
            band += 1;
            for mut node in overlay_nodes {
                shift_node(&mut node, overlay.x, overlay.y, band);
                nodes.push(node);
            }
        }

        nodes.sort_by_key(SceneNode::z_index);
        let logical_width = (frame.width.round() as i64).max(1);
        let logical_height = (frame.height.round() as i64).max(1);
        SceneFrame {
            revision: self.revision(),
            logical_width,
            logical_height,
            display_width: logical_width,
            display_height: logical_height,
            ts_ns: 0,
            presentation_mode: None,
            content_offset_x: self.content_offset().0,
            content_offset_y: self.content_offset().1,
            retained: false,
            nodes,
        }
    }

    /// Selections that drive composition: baked initial selections under
    /// persistent overrides under hover overrides — the paint-side view of
    /// the engine's componentId-then-override mapping.
    fn effective_variants(&self) -> BTreeMap<String, String> {
        let mut merged = self.initial_variants.clone();
        for (instance, variant) in self
            .persistent_variants
            .iter()
            .chain(self.hover_variants.iter())
        {
            merged.insert(instance.clone(), variant.clone());
        }
        merged
    }
}

/// Append the frame's variant node groups for the currently selected
/// variants. Variant-managed content lives only in groups, so an instance
/// with no matching group paints nothing.
fn append_variant_nodes(
    nodes: &mut Vec<SceneNode>,
    frame: &PrototypeFrame,
    selections: &BTreeMap<String, String>,
) {
    for variant in &frame.variants {
        if selections
            .get(&variant.instance_id)
            .is_some_and(|selected| selected == &variant.variant_id)
        {
            nodes.extend(variant.nodes.iter().cloned());
        }
    }
}

/// Shift one scene node by an overlay's canvas origin and re-band its
/// z-index, the engine's `_shift_node`. Clear nodes carry neither position
/// nor z and pass through untouched.
fn shift_node(node: &mut SceneNode, shift_x: f64, shift_y: f64, z_index: i64) {
    match node {
        SceneNode::Clear { .. } => {}
        SceneNode::Circle {
            cx, cy, z_index: z, ..
        } => {
            *cx += shift_x;
            *cy += shift_y;
            *z = z_index;
        }
        SceneNode::ShaderRect {
            x, y, z_index: z, ..
        }
        | SceneNode::Rect {
            x, y, z_index: z, ..
        }
        | SceneNode::RoundedRect {
            x, y, z_index: z, ..
        }
        | SceneNode::Text {
            x, y, z_index: z, ..
        }
        | SceneNode::Image {
            x, y, z_index: z, ..
        }
        | SceneNode::Shadow {
            x, y, z_index: z, ..
        } => {
            *x += shift_x;
            *y += shift_y;
            *z = z_index;
        }
    }
}
