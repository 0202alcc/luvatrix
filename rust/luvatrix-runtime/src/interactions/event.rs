//! Input events for the interaction interpreter, in the engine's scene
//! coordinate contract: frame-local for the current frame, raw canvas for
//! open overlays (see the `luvatrix-scene` interactions module docs).

/// One input event, mirroring the Python `InteractionEvent`.
#[derive(Debug, Clone, PartialEq)]
pub enum InteractionEvent {
    PointerDown {
        x: f64,
        y: f64,
    },
    PointerUp {
        x: f64,
        y: f64,
    },
    PointerMove {
        x: f64,
        y: f64,
    },
    /// `key` mirrors the engine's optional key string: entries with empty
    /// key codes fire on any key, including none.
    KeyDown {
        key: Option<String>,
    },
    /// The timer tick that fires `after_timeout` entries.
    Timeout,
}
