//! The glyph atlas: one atlas (possibly several pages) per
//! font/size/weight key, shelf-packed R8 masks, bounded by an LRU cap on
//! keys and a page cap per key (stage F: atlas memory bounded).

use super::font::{GlyphImage, TextError};
use std::collections::HashMap;

/// Atlas pages are square, this many pixels per side.
pub const ATLAS_SIZE: u32 = 512;

/// At most this many font/size/weight atlases stay resident; the
/// least-recently-used key is evicted beyond it.
pub const MAX_TEXT_ATLASES: usize = 16;

/// At most this many pages per key; a present needing more fails loudly
/// rather than growing without bound.
pub const MAX_ATLAS_PAGES: usize = 4;

/// Atlas key: one texture set per font source / pixel size / weight
/// ("an atlas texture per font/size/weight").
#[derive(Debug, Clone, PartialEq)]
pub struct GlyphAtlasKey {
    pub font: String,
    pub size_px: f64,
    pub weight: i64,
}

impl std::hash::Hash for GlyphAtlasKey {
    fn hash<H: std::hash::Hasher>(&self, state: &mut H) {
        self.font.hash(state);
        self.size_px.to_bits().hash(state);
        self.weight.hash(state);
    }
}

impl Eq for GlyphAtlasKey {}

/// Where a glyph landed: page index inside the key's atlas plus the
/// normalized UV rect.
#[derive(Debug, Clone, Copy)]
pub struct AtlasPlacement {
    pub page: usize,
    pub u: (f32, f32),
    pub v: (f32, f32),
}

#[derive(Default)]
struct Shelf {
    y: u32,
    height: u32,
    used: u32,
}

struct AtlasPage {
    pixels: Vec<u8>,
    shelves: Vec<Shelf>,
    dirty: bool,
}

struct Atlas {
    pages: Vec<AtlasPage>,
    glyphs: HashMap<u16, AtlasPlacement>,
}

struct AtlasEntry {
    atlas: Atlas,
    last_used: u64,
}

/// The LRU registry over atlas keys, with the CPU pixel backing store the
/// renderer uploads to wgpu textures.
pub struct AtlasRegistry {
    entries: HashMap<GlyphAtlasKey, AtlasEntry>,
    use_counter: u64,
    dirty: Vec<(GlyphAtlasKey, usize)>,
}

impl AtlasRegistry {
    pub fn new() -> AtlasRegistry {
        todo!("green")
    }

    /// Number of resident atlas keys (bounded by MAX_TEXT_ATLASES).
    pub fn len(&self) -> usize {
        todo!("green")
    }

    /// Whether the key is resident.
    pub fn contains(&self, key: &GlyphAtlasKey) -> bool {
        todo!("green")
    }

    /// Place a glyph image into the key's atlas, returning its placement.
    /// Touches the key (LRU), evicting the least-recently-used key when
    /// over the cap.
    pub fn place_glyph(
        &mut self,
        key: &GlyphAtlasKey,
        glyph_id: u16,
        image: &GlyphImage,
    ) -> Result<AtlasPlacement, TextError> {
        todo!("green")
    }

    /// Pages dirtied since the last `mark_uploaded`, in use order.
    pub fn dirty_pages(&self) -> &[(GlyphAtlasKey, usize)] {
        todo!("green")
    }

    /// The R8 pixel backing for one page (the wgpu upload source).
    pub fn page_pixels(&self, key: &GlyphAtlasKey, page: usize) -> Option<&[u8]> {
        todo!("green")
    }

    /// Clears the dirty list after the renderer uploaded the pages.
    pub fn mark_uploaded(&mut self) {
        todo!("green")
    }
}
