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

impl AtlasPage {
    fn new() -> AtlasPage {
        AtlasPage {
            pixels: vec![0; (ATLAS_SIZE * ATLAS_SIZE) as usize],
            shelves: Vec::new(),
            dirty: false,
        }
    }

    /// First-fit shelf packing: an existing shelf tall enough with room,
    /// else a new shelf when the page has vertical space left.
    fn place(&mut self, width: u32, height: u32) -> Option<(u32, u32)> {
        for shelf in &mut self.shelves {
            if shelf.height >= height && shelf.used + width <= ATLAS_SIZE {
                let x = shelf.used;
                shelf.used += width;
                return Some((x, shelf.y));
            }
        }
        let next_y = self
            .shelves
            .iter()
            .map(|shelf| shelf.y + shelf.height)
            .max()
            .unwrap_or(0);
        if height > 0 && next_y + height <= ATLAS_SIZE {
            self.shelves.push(Shelf {
                y: next_y,
                height,
                used: width,
            });
            Some((0, next_y))
        } else {
            None
        }
    }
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

impl Default for AtlasRegistry {
    fn default() -> Self {
        AtlasRegistry::new()
    }
}

impl AtlasRegistry {
    pub fn new() -> AtlasRegistry {
        AtlasRegistry {
            entries: HashMap::new(),
            use_counter: 0,
            dirty: Vec::new(),
        }
    }

    /// Number of resident atlas keys (bounded by MAX_TEXT_ATLASES).
    pub fn len(&self) -> usize {
        self.entries.len()
    }

    /// Whether any atlas key is resident.
    pub fn is_empty(&self) -> bool {
        self.entries.is_empty()
    }

    /// Whether the key is resident.
    pub fn contains(&self, key: &GlyphAtlasKey) -> bool {
        self.entries.contains_key(key)
    }

    /// Place a glyph image into the key's atlas, returning its placement.
    /// Touches the key (LRU), evicting the least-recently-used key when
    /// over the cap. Already-placed glyphs return their existing rect.
    pub fn place_glyph(
        &mut self,
        key: &GlyphAtlasKey,
        glyph_id: u16,
        image: &GlyphImage,
    ) -> Result<AtlasPlacement, TextError> {
        self.use_counter += 1;
        let used = self.use_counter;
        if let Some(entry) = self.entries.get_mut(key) {
            entry.last_used = used;
            if let Some(existing) = entry.atlas.glyphs.get(&glyph_id) {
                return Ok(*existing);
            }
        }

        let (width, height) = (image.width.max(1), image.height.max(1));
        if width > ATLAS_SIZE || height > ATLAS_SIZE {
            return Err(TextError(format!(
                "glyph {glyph_id} ({width}x{height}px) exceeds the {ATLAS_SIZE}px atlas"
            )));
        }

        // Create the key's atlas (evicting the LRU key when over the cap).
        if !self.entries.contains_key(key) {
            while self.entries.len() >= MAX_TEXT_ATLASES {
                let victim = self
                    .entries
                    .iter()
                    .min_by_key(|(_, entry)| entry.last_used)
                    .map(|(key, _)| key.clone());
                let Some(victim) = victim else { break };
                self.entries.remove(&victim);
                self.dirty.retain(|(k, _)| *k != victim);
            }
            self.entries.insert(
                key.clone(),
                AtlasEntry {
                    atlas: Atlas {
                        pages: vec![AtlasPage::new()],
                        glyphs: HashMap::new(),
                    },
                    last_used: used,
                },
            );
        }

        let entry = self.entries.get_mut(key).expect("entry just created");
        entry.last_used = used;
        // First-fit across existing pages, then a new page under the cap.
        let mut target: Option<(usize, u32, u32)> = None;
        for (page_index, page) in entry.atlas.pages.iter_mut().enumerate() {
            if let Some((x, y)) = page.place(width, height) {
                page.dirty = true;
                target = Some((page_index, x, y));
                break;
            }
        }
        let (page_index, x, y) = match target {
            Some(found) => found,
            None => {
                if entry.atlas.pages.len() >= MAX_ATLAS_PAGES {
                    return Err(TextError(format!(
                        "atlas for {} at {:.1}px is full ({} pages); \
                         reduce live glyphs or raise MAX_ATLAS_PAGES",
                        key.font, key.size_px, MAX_ATLAS_PAGES
                    )));
                }
                entry.atlas.pages.push(AtlasPage::new());
                let page_index = entry.atlas.pages.len() - 1;
                let page = entry.atlas.pages.last_mut().expect("page just pushed");
                let (x, y) = page
                    .place(width, height)
                    .ok_or_else(|| TextError("fresh atlas page rejected the glyph".into()))?;
                page.dirty = true;
                (page_index, x, y)
            }
        };

        // Blit the mask into the page (R8, top-left origin).
        let page = &mut entry.atlas.pages[page_index];
        for row in 0..height {
            let src = (row * image.width) as usize;
            let dst = ((y + row) * ATLAS_SIZE + x) as usize;
            let span = width as usize;
            page.pixels[dst..dst + span].copy_from_slice(&image.data[src..src + span]);
        }

        let size = ATLAS_SIZE as f32;
        let placement = AtlasPlacement {
            page: page_index,
            u: (x as f32 / size, (x + width) as f32 / size),
            v: (y as f32 / size, (y + height) as f32 / size),
        };
        if !self.dirty.iter().any(|(k, p)| k == key && *p == page_index) {
            self.dirty.push((key.clone(), page_index));
        }
        entry.atlas.glyphs.insert(glyph_id, placement);
        Ok(placement)
    }

    /// Pages dirtied since the last `mark_uploaded`, in use order.
    pub fn dirty_pages(&self) -> &[(GlyphAtlasKey, usize)] {
        &self.dirty
    }

    /// The R8 pixel backing for one page (the wgpu upload source).
    pub fn page_pixels(&self, key: &GlyphAtlasKey, page: usize) -> Option<&[u8]> {
        self.entries
            .get(key)
            .and_then(|entry| entry.atlas.pages.get(page))
            .map(|page| page.pixels.as_slice())
    }

    /// Clears the dirty list after the renderer uploaded the pages.
    pub fn mark_uploaded(&mut self) {
        self.dirty.clear();
        for entry in self.entries.values_mut() {
            for page in &mut entry.atlas.pages {
                page.dirty = false;
            }
        }
    }
}
