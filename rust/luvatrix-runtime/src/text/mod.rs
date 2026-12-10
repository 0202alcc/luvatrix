//! The RUST-04 text pipeline: cosmic-text shaping (per resolved decision D3),
//! the `font_fallback.py` chain policy, the #411 placement model, a glyph
//! atlas per font/size/weight, and the wgpu glyph pass.
//!
//! Stage A contract (ledger row RUST-04):
//! - placement mirrors the #411 text-placement goldens: half-leading over
//!   the font's own line height, align+box placement, weight-hinted font
//!   file selection;
//! - the fallback chain mirrors `luvatrix_core/core/font_fallback.py`
//!   (`LUVATRIX_FONT_DIRS` + app-embedded assets only — never repo paths
//!   or system dirs, never repo-vendored font bytes: the FFL boundary);
//! - one draw call per text node per atlas page, with an atlas texture per
//!   font/size/weight and bounded atlas memory (LRU cap).
//!
//! Coordinate model: layouts are computed in logical pixels at the given
//! scale, mirroring `scene_rasterizer._text_mask_for_node`; glyph bitmaps
//! are rasterized at the scaled size and their pixel dimensions are
//! reported unscaled (raster px) so renderers can map them back to logical
//! space.

pub mod atlas;
pub mod font;
pub mod layout;
pub mod pipeline;

pub use atlas::{
    AtlasPlacement, AtlasRegistry, GlyphAtlasKey, ATLAS_SIZE, MAX_ATLAS_PAGES, MAX_TEXT_ATLASES,
};
pub use font::{
    is_default_ignorable, FontChainSpec, FontLibrary, FontSpec, GlyphImage, ShapedGlyph, TextError,
};
pub use layout::{layout_scene_node, LaidGlyph, LineLayout, TextLayout, TextRun};
pub use pipeline::{NodeGlyphs, PresentTextStats, TextDrawGroup, TextPipeline};
