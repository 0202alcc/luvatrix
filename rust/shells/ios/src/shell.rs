//! The shell core: a renderer-agnostic state machine pairing the scene
//! document with the RUST-06 interaction interpreter. Every executed
//! action produces a recomposed frame revision the caller presents on
//! its platform surface; nothing here touches winit or wgpu.

use luvatrix_runtime::AppliedAction;
use luvatrix_scene::{SceneDocument, SceneFrame, VariableValue};

use crate::bundle::{SceneAppBundle, ShellError};

/// One interpreter turn that changed state and warrants a re-present.
#[derive(Debug, Clone, PartialEq)]
pub struct ShellAction {
    /// The actions the interpreter executed this turn.
    pub executed: Vec<AppliedAction>,
    /// The recomposed frame to present (carries the new revision).
    pub frame: SceneFrame,
}

/// The scene shell: scene document + optional interaction interpreter.
///
/// Without a prototype the shell is a static scene presenter (dispatch
/// never executes anything). With one, the initial composed frame equals
/// the emitted `scene.json` node-for-node (the RUST-09 fold-back
/// contract), and each dispatch that executes actions recomposes the
/// frame — the caller presents [`ShellAction::frame`].
pub struct SceneShell {
    document: SceneDocument,
    interpreter: Option<luvatrix_runtime::InteractionInterpreter>,
    assets: luvatrix_runtime::AssetTable,
    font_dirs: Vec<std::path::PathBuf>,
    substitutions: Vec<crate::bundle::AssetSubstitution>,
}

impl SceneShell {
    /// Build a shell from a loaded bundle. The interpreter build is
    /// fail-closed (bad interaction tables refuse to run).
    pub fn from_bundle(bundle: SceneAppBundle) -> Result<SceneShell, ShellError> {
        let interpreter = match bundle.prototype {
            Some(prototype) => Some(
                luvatrix_runtime::InteractionInterpreter::new(prototype).map_err(|err| {
                    ShellError::Invalid(format!(
                        "interaction tables failed to build an interpreter: {err}"
                    ))
                })?,
            ),
            None => None,
        };
        Ok(SceneShell {
            document: bundle.document,
            interpreter,
            assets: bundle.assets,
            font_dirs: bundle.font_dirs,
            substitutions: bundle.substitutions,
        })
    }

    /// Hand the bundle's asset table to the platform renderer (the shell
    /// never renders; the table leaves the shell exactly once).
    pub fn take_asset_table(&mut self) -> luvatrix_runtime::AssetTable {
        std::mem::take(&mut self.assets)
    }

    /// The font library for this bundle's font sources (bundle-local
    /// `fonts/` + the extra dirs the bundle loaded with) — the FFL
    /// contract: explicit app-embedded sources only, no system scan.
    pub fn font_library(&self) -> luvatrix_runtime::text::FontLibrary {
        luvatrix_runtime::text::FontLibrary::from_dirs(&self.font_dirs)
    }

    /// The frame to present first: the interpreter's composed initial
    /// frame when interaction tables exist, else the scene document's
    /// own frame.
    pub fn initial_frame(&self) -> SceneFrame {
        match &self.interpreter {
            Some(interpreter) => interpreter.current_frame(),
            None => self.document.frame.clone(),
        }
    }

    /// Wrap a frame in the scene-document envelope a renderer takes,
    /// remapping image node ids onto the synthetic opaque keys of the
    /// bundle's asset table (the renderer's fail-closed id contract; the
    /// parity gate applies the same node-id remap at its render
    /// boundary). Geometry is never touched — only the id strings.
    pub fn present_document(&self, frame: &SceneFrame) -> SceneDocument {
        let mut document = SceneDocument {
            version: 0,
            frame: frame.clone(),
        };
        for node in document.frame.nodes.iter_mut() {
            if let luvatrix_scene::SceneNode::Image { image_id, .. } = node {
                *image_id = crate::bundle::synthetic_asset_key(image_id);
            }
        }
        document
    }

    /// Dispatch one interaction event. Returns `Some` only when actions
    /// executed (the caller re-presents the recomposed frame); no-op
    /// turns stay `None` so static scenes never churn.
    pub fn dispatch(&mut self, event: luvatrix_runtime::InteractionEvent) -> Option<ShellAction> {
        let interpreter = self.interpreter.as_mut()?;
        let outcome = interpreter.dispatch(event);
        if outcome.executed.is_empty() {
            return None;
        }
        Some(ShellAction {
            executed: outcome.executed,
            frame: interpreter.current_frame(),
        })
    }

    /// Fire the interpreter's timer tick (`after_timeout` entries).
    pub fn timeout(&mut self) -> Option<ShellAction> {
        self.dispatch(luvatrix_runtime::InteractionEvent::Timeout)
    }

    /// The asset substitutions recorded at bundle load (smoke evidence).
    pub fn substitutions(&self) -> &[crate::bundle::AssetSubstitution] {
        &self.substitutions
    }

    /// One interpreter variable's current value, if the prototype declares
    /// variables (the shell's read-side surface for state evidence).
    pub fn variable(&self, variable_id: &str) -> Option<&VariableValue> {
        self.interpreter.as_ref()?.variable(variable_id)
    }
}
