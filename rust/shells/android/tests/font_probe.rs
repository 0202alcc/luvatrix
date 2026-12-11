//! A compact synthetic TrueType font for the shell's conformance tests.
//!
//! Same design as the RUST-04 text-pipeline probes (`luvatrix-runtime`'s
//! `tests/common/mod.rs`): a minimal but conformant sfnt built from the
//! same spec — identical units-per-em and hhea metrics, cmap format 4,
//! rectangle outlines. The bytes are project-authored synthetic test
//! data, so the FFL boundary holds: no third-party typeface bytes, and
//! nothing here is ever committed as a font file. The runtime only ever
//! loads fonts handed to it through explicit sources
//! (`AndroidRuntime::add_font_bytes` — the app-embedded path).

pub const FAMILY: &str = "LuvatrixProbe";

pub fn probe_ttf() -> Vec<u8> {
    // Glyph order: [.notdef, then spec glyphs in cmap order].
    // Rectangle outline in font units: (x0, x1, y0, y1), y-up from baseline.
    let glyphs: [(char, u16, Option<(i16, i16, i16, i16)>); 10] = [
        ('L', 550, Some((40, 510, 0, 700))),
        ('u', 560, Some((30, 530, 0, 540))),
        ('v', 520, Some((20, 500, 0, 700))),
        ('a', 520, Some((20, 500, 0, 540))),
        ('t', 380, Some((30, 350, 0, 620))),
        ('r', 420, Some((30, 390, 0, 540))),
        ('i', 240, Some((70, 170, 0, 700))),
        ('x', 500, Some((20, 480, 0, 540))),
        ('e', 500, Some((25, 475, 0, 540))),
        ('c', 480, Some((25, 455, 0, 540))),
    ];

    fn put_u16(out: &mut Vec<u8>, v: u16) {
        out.extend_from_slice(&v.to_be_bytes());
    }
    fn put_i16(out: &mut Vec<u8>, v: i16) {
        out.extend_from_slice(&v.to_be_bytes());
    }
    fn put_u32(out: &mut Vec<u8>, v: u32) {
        out.extend_from_slice(&v.to_be_bytes());
    }

    // glyf + loca (long format): .notdef empty, then rectangle outlines.
    let mut glyf: Vec<u8> = Vec::new();
    let mut loca: Vec<u32> = Vec::new();
    loca.push(0);
    for (_ch, advance, outline) in glyphs.iter() {
        let _ = advance;
        match outline {
            None => {}
            Some((x0, x1, y0, y1)) => {
                put_i16(&mut glyf, 1); // one contour
                put_i16(&mut glyf, *x0); // xMin
                put_i16(&mut glyf, *y0); // yMin
                put_i16(&mut glyf, *x1); // xMax
                put_i16(&mut glyf, *y1); // yMax
                put_u16(&mut glyf, 3); // endPtsOfContours
                put_u16(&mut glyf, 0); // instructionLength
                glyf.extend_from_slice(&[0x01; 4]); // on-curve flags
                let pts = [(*x0, *y0), (*x1, *y0), (*x1, *y1), (*x0, *y1)];
                let mut prev = 0i32;
                for (x, _y) in pts {
                    put_i16(&mut glyf, (i32::from(x) - prev) as i16);
                    prev = i32::from(x);
                }
                let mut prev = 0i32;
                for (_x, y) in pts {
                    put_i16(&mut glyf, (i32::from(y) - prev) as i16);
                    prev = i32::from(y);
                }
            }
        }
        glyf.resize(glyf.len().div_ceil(4) * 4, 0);
        loca.push(glyf.len() as u32);
    }
    // The space glyph: zero-length outline, nonzero advance via hmtx below.
    loca.push(glyf.len() as u32);
    let mut loca_bytes = Vec::with_capacity(loca.len() * 4);
    for offset in &loca {
        put_u32(&mut loca_bytes, *offset);
    }

    // hmtx: .notdef + glyphs + space.
    let mut hmtx: Vec<u8> = Vec::new();
    put_u16(&mut hmtx, 600);
    put_i16(&mut hmtx, 0);
    for (_ch, advance, _outline) in glyphs.iter() {
        put_u16(&mut hmtx, *advance);
        put_i16(&mut hmtx, 0);
    }
    put_u16(&mut hmtx, 250); // space
    put_i16(&mut hmtx, 0);

    // cmap (format 4: one idDelta segment per char + 0xFFFF sentinel).
    let mut mapped: Vec<(u32, u16)> = glyphs
        .iter()
        .enumerate()
        .map(|(index, (ch, _, _))| (u32::from(*ch), index as u16 + 1))
        .collect();
    mapped.push((u32::from(' '), (glyphs.len() + 1) as u16));
    mapped.sort();
    let seg_count = mapped.len() + 1;
    let subtable_len = 14 + seg_count * 8 + 2;
    let mut cmap = Vec::new();
    put_u16(&mut cmap, 0);
    put_u16(&mut cmap, 1);
    put_u16(&mut cmap, 3); // platformID: Windows
    put_u16(&mut cmap, 1); // encodingID: Unicode BMP
    put_u32(&mut cmap, 12);
    put_u16(&mut cmap, 4); // format
    put_u16(&mut cmap, subtable_len as u16);
    put_u16(&mut cmap, 0);
    put_u16(&mut cmap, seg_count as u16 * 2);
    let entry_selector = usize::BITS - seg_count.leading_zeros() - 1;
    let search_range = 2u16 * (1u16 << entry_selector);
    put_u16(&mut cmap, search_range);
    put_u16(&mut cmap, entry_selector as u16);
    put_u16(&mut cmap, seg_count as u16 * 2 - search_range);
    for (code, _id) in &mapped {
        put_u16(&mut cmap, *code as u16); // endCode
    }
    put_u16(&mut cmap, 0xFFFF);
    put_u16(&mut cmap, 0); // reservedPad
    for (code, _id) in &mapped {
        put_u16(&mut cmap, *code as u16); // startCode
    }
    put_u16(&mut cmap, 0xFFFF);
    for (code, id) in &mapped {
        let delta = i64::from(*id) - i64::from(*code);
        put_u16(&mut cmap, (delta & 0xFFFF) as u16); // idDelta
    }
    put_u16(&mut cmap, 1); // sentinel idDelta (0xFFFF + 1 wraps to glyph 0)
    for _ in 0..seg_count {
        put_u16(&mut cmap, 0); // idRangeOffset: deltas apply
    }

    // head
    let (x_min, y_min, x_max, y_max) = glyphs
        .iter()
        .filter_map(|(_ch, _advance, outline)| *outline)
        .fold(
            (i16::MAX, i16::MAX, i16::MIN, i16::MIN),
            |acc, (x0, x1, y0, y1)| {
                (
                    acc.0.min(x0),
                    acc.1.min(y0),
                    acc.2.max(x1),
                    acc.3.max(y1),
                )
            },
        );
    let mut head = Vec::with_capacity(54);
    put_u32(&mut head, 0x00010000);
    put_u32(&mut head, 0x00010000);
    put_u32(&mut head, 0); // checkSumAdjustment (filled at the end)
    put_u32(&mut head, 0x5F0F3CF5);
    put_u16(&mut head, 0x0003);
    put_u16(&mut head, 1000); // unitsPerEm
    head.extend_from_slice(&[0u8; 16]);
    put_i16(&mut head, x_min);
    put_i16(&mut head, y_min);
    put_i16(&mut head, x_max);
    put_i16(&mut head, y_max);
    put_u16(&mut head, 0); // macStyle
    put_u16(&mut head, 8); // lowestRecPPEM
    put_i16(&mut head, 2);
    put_i16(&mut head, 1); // indexToLocFormat: long
    put_i16(&mut head, 0);

    // hhea
    let mut hhea = Vec::with_capacity(36);
    put_u32(&mut hhea, 0x00010000);
    put_i16(&mut hhea, 960); // ascent
    put_i16(&mut hhea, -250); // descent
    put_i16(&mut hhea, 110); // lineGap
    put_u16(&mut hhea, 600); // advanceWidthMax
    put_i16(&mut hhea, 0); // minLeftSideBearing
    put_i16(&mut hhea, 0); // minRightSideBearing
    put_i16(&mut hhea, x_max); // xMaxExtent
    put_i16(&mut hhea, 1); // caretSlopeRise
    put_i16(&mut hhea, 0); // caretSlopeRun
    put_i16(&mut hhea, 0); // caretOffset
    hhea.extend_from_slice(&[0u8; 8]);
    put_i16(&mut hhea, 0);
    put_u16(
        &mut hhea,
        (glyphs.len() + 2) as u16, // numberOfHMetrics: .notdef + glyphs + space
    );

    // maxp
    let mut maxp = Vec::with_capacity(32);
    put_u32(&mut maxp, 0x00010000);
    put_u16(&mut maxp, (glyphs.len() + 2) as u16);
    put_u16(&mut maxp, 4);
    put_u16(&mut maxp, 1);
    maxp.extend_from_slice(&[0u8; 20]);

    // name (format 0, Windows UTF-16 records)
    let name_strings: [(u16, String); 4] = [
        (1, FAMILY.to_string()),
        (2, "Regular".to_string()),
        (4, format!("{FAMILY} Regular")),
        (6, format!("{FAMILY}-Regular")),
    ];
    let mut name_payload: Vec<u8> = Vec::new();
    let mut records: Vec<(u16, u16, u16)> = Vec::new();
    for (id, value) in &name_strings {
        let utf16: Vec<u16> = value.encode_utf16().collect();
        records.push((*id, utf16.len() as u16 * 2, name_payload.len() as u16));
        for unit in utf16 {
            put_u16(&mut name_payload, unit);
        }
    }
    let mut name = Vec::new();
    put_u16(&mut name, 0);
    put_u16(&mut name, records.len() as u16);
    put_u16(&mut name, 6 + records.len() as u16 * 12);
    for (id, length, offset) in &records {
        put_u16(&mut name, 3);
        put_u16(&mut name, 1);
        put_u16(&mut name, 0x0409);
        put_u16(&mut name, *id);
        put_u16(&mut name, *length);
        put_u16(&mut name, *offset);
    }
    name.extend_from_slice(&name_payload);

    // post (format 3.0)
    let mut post = Vec::with_capacity(32);
    put_u32(&mut post, 0x00030000);
    put_u32(&mut post, 0);
    put_i16(&mut post, -100);
    put_i16(&mut post, 50);
    post.extend_from_slice(&[0u8; 16]);

    // OS/2 v4
    let first_char = mapped.first().map(|(c, _)| *c).unwrap_or(0x20) as u16;
    let last_char = mapped
        .iter()
        .rev()
        .find(|(c, _)| *c != 0xFFFF)
        .map(|(c, _)| *c)
        .unwrap_or(0x20) as u16;
    let mut os2 = Vec::with_capacity(96);
    put_u16(&mut os2, 4);
    put_i16(&mut os2, 500);
    put_u16(&mut os2, 400); // weight: regular
    put_u16(&mut os2, 5);
    put_u16(&mut os2, 0);
    os2.extend_from_slice(&[0u8; 24]); // subscript/superscript/strikeout
    put_i16(&mut os2, 0);
    os2.extend_from_slice(&[0u8; 10]); // panose
    put_u32(&mut os2, 1); // Basic Latin
    os2.extend_from_slice(&[0u8; 12]);
    os2.extend_from_slice(b"NONE");
    put_u16(&mut os2, 0x0040); // REGULAR
    put_u16(&mut os2, first_char);
    put_u16(&mut os2, last_char);
    put_i16(&mut os2, 960);
    put_i16(&mut os2, -250);
    put_i16(&mut os2, 110);
    put_u16(&mut os2, 960);
    put_u16(&mut os2, 250);
    put_u32(&mut os2, 1);
    put_u32(&mut os2, 0);
    put_i16(&mut os2, 500);
    put_i16(&mut os2, 700);
    put_u16(&mut os2, 0);
    put_u16(&mut os2, 32);
    put_u16(&mut os2, 1);

    // Assemble the sfnt.
    let mut tables: Vec<(&str, Vec<u8>)> = vec![
        ("OS/2", os2),
        ("cmap", cmap),
        ("glyf", glyf),
        ("head", head),
        ("hhea", hhea),
        ("hmtx", hmtx),
        ("loca", loca_bytes),
        ("maxp", maxp),
        ("name", name),
        ("post", post),
    ];
    tables.sort_by(|a, b| a.0.cmp(b.0));

    let num_tables = tables.len();
    let entry_selector = usize::BITS - num_tables.leading_zeros() - 1;
    let search_range = 16u16 * (1u16 << entry_selector);
    let mut font: Vec<u8> = Vec::new();
    put_u32(&mut font, 0x00010000);
    put_u16(&mut font, num_tables as u16);
    put_u16(&mut font, search_range);
    put_u16(&mut font, entry_selector as u16);
    put_u16(&mut font, num_tables as u16 * 16 - search_range);

    let directory_size = 12 + num_tables * 16;
    let mut offset = directory_size as u32;
    let mut head_offset = 0u32;
    for (tag, data) in &tables {
        if *tag == "head" {
            head_offset = offset;
        }
        put_u32(
            &mut font,
            u32::from_be_bytes(tag.as_bytes()[0..4].try_into().unwrap()),
        );
        put_u32(&mut font, table_checksum(data));
        put_u32(&mut font, offset);
        put_u32(&mut font, data.len() as u32);
        offset += u32::try_from(data.len()).unwrap();
        offset = offset.div_ceil(4) * 4;
    }
    for (_tag, data) in &tables {
        font.extend_from_slice(data);
        let pad = (4 - data.len() % 4) % 4;
        font.resize(font.len() + pad, 0);
    }

    let whole = table_checksum(&font);
    let adjustment = 0xB1B0AFBA_u32.wrapping_sub(whole);
    font[(head_offset as usize) + 8..(head_offset as usize) + 12]
        .copy_from_slice(&adjustment.to_be_bytes());
    font
}

fn table_checksum(data: &[u8]) -> u32 {
    let mut sum = 0u32;
    let mut i = 0;
    while i + 4 <= data.len() {
        sum = sum.wrapping_add(u32::from_be_bytes(data[i..i + 4].try_into().unwrap()));
        i += 4;
    }
    if i < data.len() {
        let mut last = [0u8; 4];
        last[..data.len() - i].copy_from_slice(&data[i..]);
        sum = sum.wrapping_add(u32::from_be_bytes(last));
    }
    sum
}
