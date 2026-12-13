//! `luvatrix-ios-shell` — the RUST-10 (M2) iOS scene-app shell.
//!
//! A scene app bundle (scene v0 document + optional interaction prototype +
//! asset manifest + pre-rasterized payloads + app-embedded fonts) loads
//! fail-closed, drives the RUST-06 interaction interpreter through the
//! shell core, and presents composed frames on a winit-backed surface —
//! on iOS through the thin Xcode wrapper ([`ios_app`]), with **no embedded
//! Python anywhere on the path** (the 3.12 pin dissolves for scene apps).
//!
//! Bundle layout (the authoring side emits; this crate consumes):
//!
//! ```text
//! <bundle-dir>/
//!   scene.json        # required, scene v0 document
//!   prototype.json    # optional, interaction tables
//!   scene-assets.json # optional, asset manifest: ids only, never bytes
//!   payloads/         # optional, pre-rasterized payloads named
//!                     # payloads/<fnv1a64(asset_id) as hex>.rgba with a
//!                     # <hash>.json sidecar {"width","height"}
//!   fonts/            # optional, app-embedded font files (FFL boundary:
//!                     # fonts are app-embedded, never repo-vendored)
//! ```
//!
//! Asset ids from untrusted manifest JSON never touch the filesystem as
//! paths: payload lookup is by content-hash filename, and ids carrying
//! path-traversal shapes are rejected fail-closed.
//!
//! The legacy embedded-Python app under `ios/` builds unchanged; this
//! shell is additive beside it (D5: legacy stays available during
//! transition, scene apps run Python-free).

pub mod bundle;
pub mod mapping;
pub mod replay;
pub mod shell;

#[cfg(target_os = "ios")]
pub mod ios_app;

pub use bundle::{
    synthetic_asset_key, AssetSubstitution, PayloadPolicy, SceneAppBundle, ShellError,
};
pub use mapping::SurfaceGeometry;
pub use replay::{ReplayPhase, ReplayStep};
pub use shell::{SceneShell, ShellAction};
