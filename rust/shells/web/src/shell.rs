//! The portable prototype interaction shell (Alec's Dec 12 functionality
//! workstream): a GPU-free surface over the RUST-06
//! [`InteractionInterpreter`] so the browser page can dispatch
//! pointer/key events and re-present the recomposed frame. The shell
//! never renders (the iOS shell's contract): `frame_json()` hands the
//! composed scene document to `SceneRuntime::present_scene`, and the
//! interpreter, hit-testing, and composition are untouched — this is
//! browser wiring only.
//!
//! Compiles on every target (native tests exercise it directly; the
//! wasm build exports it to JS beside the renderer module).

use luvatrix_runtime::interactions::{InteractionEvent, InteractionInterpreter};
use luvatrix_scene::{SceneDocument, ScenePrototype};
use wasm_bindgen::prelude::*;

/// The idle composed-frame state (no dispatch attached).
#[wasm_bindgen]
pub struct FrameInfo {
    frame_id: String,
    revision: i64,
    overlays: u32,
}

#[wasm_bindgen]
impl FrameInfo {
    #[wasm_bindgen(getter)]
    pub fn frame_id(&self) -> String {
        self.frame_id.clone()
    }
    pub fn revision(&self) -> i64 {
        self.revision
    }
    pub fn overlays(&self) -> u32 {
        self.overlays
    }
}

/// One dispatch's observable outcome: how many actions executed, plus
/// the composed state after them (one revision bump per applied action).
#[wasm_bindgen]
pub struct DispatchSummary {
    executed: u32,
    frame_id: String,
    revision: i64,
    overlays: u32,
}

#[wasm_bindgen]
impl DispatchSummary {
    pub fn executed(&self) -> u32 {
        self.executed
    }
    #[wasm_bindgen(getter)]
    pub fn frame_id(&self) -> String {
        self.frame_id.clone()
    }
    pub fn revision(&self) -> i64 {
        self.revision
    }
    pub fn overlays(&self) -> u32 {
        self.overlays
    }
}

fn summary(executed: usize, interpreter: &InteractionInterpreter) -> DispatchSummary {
    DispatchSummary {
        executed: executed as u32,
        frame_id: interpreter.current_frame_id().to_string(),
        revision: interpreter.revision(),
        overlays: interpreter.overlays().len() as u32,
    }
}

/// The prototype interaction shell: load an emitted `prototype.json`,
/// dispatch pointer/key events, read the recomposed frame.
///
/// The interpreter build is fail-closed (bad interaction tables refuse
/// to run), mirroring every other shell entry point.
#[wasm_bindgen]
pub struct PrototypeShell {
    interpreter: InteractionInterpreter,
}

#[wasm_bindgen]
impl PrototypeShell {
    /// Build from the emitted prototype JSON (the RUST-09 artifact, the
    /// same wire text `emitted_prototype.rs` replays natively).
    #[wasm_bindgen(constructor)]
    pub fn new(prototype_json: String) -> Result<PrototypeShell, JsValue> {
        let prototype = ScenePrototype::from_json_str(&prototype_json)
            .map_err(|err| JsValue::from_str(&format!("invalid prototype: {err}")))?;
        let interpreter = InteractionInterpreter::new(prototype).map_err(|err| {
            JsValue::from_str(&format!(
                "interaction tables failed to build an interpreter: {err}"
            ))
        })?;
        Ok(PrototypeShell { interpreter })
    }

    /// Dispatch one pointer event in the prototype's canvas coordinates
    /// (the baked hit-node space). `phase` is `"move"`, `"down"`, or
    /// `"up"` — the interpreter applies its own hover/press semantics.
    pub fn dispatch_pointer(
        &mut self,
        phase: String,
        x: f64,
        y: f64,
    ) -> Result<DispatchSummary, JsValue> {
        let event = match phase.as_str() {
            "move" => InteractionEvent::PointerMove { x, y },
            "down" => InteractionEvent::PointerDown { x, y },
            "up" => InteractionEvent::PointerUp { x, y },
            other => {
                return Err(JsValue::from_str(&format!(
                    "unknown pointer phase `{other}`: expected 'move', 'down', or 'up'"
                )))
            }
        };
        let outcome = self.interpreter.dispatch(event);
        Ok(summary(outcome.executed.len(), &self.interpreter))
    }

    /// Dispatch one key event (the prototype's `key_down` entries; the
    /// key name matches the baked key codes, e.g. `"space"`).
    pub fn dispatch_key(&mut self, key: String) -> Result<DispatchSummary, JsValue> {
        let outcome = self
            .interpreter
            .dispatch(InteractionEvent::KeyDown { key: Some(key) });
        Ok(summary(outcome.executed.len(), &self.interpreter))
    }

    /// The idle composed-frame state (current frame, revision, overlays).
    pub fn frame_info(&self) -> FrameInfo {
        FrameInfo {
            frame_id: self.interpreter.current_frame_id().to_string(),
            revision: self.interpreter.revision(),
            overlays: self.interpreter.overlays().len() as u32,
        }
    }

    /// The current per-instance variant selections (persistent merged
    /// with transient hover overrides), serialized as
    /// `{"instance_id": "variant_id", ...}` — the composed UI state the
    /// demo harness asserts (the engine's `instance_variants` property;
    /// hover reverts show here, entries or not).
    pub fn variants_json(&self) -> String {
        let variants = self.interpreter.instance_variants();
        serde_json::to_string(&variants).expect("variant map serializes")
    }

    /// The recomposed frame serialized as a scene v0 document — the exact
    /// text `SceneRuntime::present_scene` takes, so the page composes
    /// shell dispatch -> present. Image node ids ride through unchanged
    /// (the caller registers payloads under the emitted ids).
    pub fn frame_json(&self) -> Result<String, JsValue> {
        let frame = self.interpreter.current_frame();
        let document = SceneDocument {
            version: luvatrix_scene::SCENE_FORMAT_VERSION,
            frame,
        };
        serde_json::to_string(&document)
            .map_err(|err| JsValue::from_str(&format!("frame serialization: {err}")))
    }
}
