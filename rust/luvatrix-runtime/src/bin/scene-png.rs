//! `scene-png` — render one scene v0 document through the headless
//! renderer and write a PNG (the parity proofs' pixel evidence; the
//! repo's own gates stay numeric/text, so this bin exists for the PR
//! bodies' side-by-side artifacts).
//!
//! Usage:
//!   cargo run -p luvatrix-runtime --bin scene-png -- \
//!     --document path/to/scene.json --out path/to/frame.png \
//!     [--width 1920] [--height 1080] [--font-dir path/to/fonts] \
//!     [--asset id=640x480@path/to/payload.rgba ...] \
//!     [--image-fallback-rect r,g,b,a]
//!
//! The frame's own display dims win unless --width/--height override.
//! Fonts resolve from the explicit dirs (the FFL boundary — bytes are
//! never vendored or committed by this bin; it only reads what the
//! caller points at). Assets load from explicit raw-RGBA payload files
//! (same boundary); an image node whose id carries no asset paints as
//! the fallback rect when --image-fallback-rect is given (the proof
//! scenes' peripheral icons), and fails the render otherwise.

use std::collections::HashSet;
use std::path::PathBuf;
use std::process::ExitCode;

use luvatrix_runtime::headless::HeadlessRenderer;
use luvatrix_runtime::images::AssetTable;
use luvatrix_scene::{Rgba, SceneDocument, SceneNode};

struct Args {
    document: PathBuf,
    out: PathBuf,
    width: Option<u32>,
    height: Option<u32>,
    font_dirs: Vec<PathBuf>,
    assets: Vec<AssetSpec>,
    fallback: Option<Rgba>,
}

struct AssetSpec {
    id: String,
    width: u32,
    height: u32,
    path: PathBuf,
}

/// `<id>=<width>x<height>@<path>` — the proof render's raw-RGBA asset.
fn parse_asset_spec(spec: &str) -> Result<AssetSpec, String> {
    let malformed = || format!("--asset needs <id>=<width>x<height>@<path>, got {spec:?}");
    let (id, rest) = spec.split_once('=').ok_or_else(malformed)?;
    let (dims, path) = rest.split_once('@').ok_or_else(malformed)?;
    let (width, height) = dims.split_once('x').ok_or_else(malformed)?;
    if id.is_empty() {
        return Err(malformed());
    }
    let width: u32 = width
        .parse()
        .map_err(|_| format!("--asset width must be an integer: {spec:?}"))?;
    let height: u32 = height
        .parse()
        .map_err(|_| format!("--asset height must be an integer: {spec:?}"))?;
    if width == 0 || height == 0 {
        return Err(format!("--asset dims must be non-zero: {spec:?}"));
    }
    if path.is_empty() {
        return Err(malformed());
    }
    Ok(AssetSpec {
        id: id.to_string(),
        width,
        height,
        path: path.into(),
    })
}

/// `r,g,b,a` — the fallback rect's color.
fn parse_rgba_color(text: &str) -> Result<Rgba, String> {
    let mut channels = Vec::new();
    for channel in text.split(',') {
        let channel: u8 = channel
            .trim()
            .parse()
            .map_err(|_| format!("--image-fallback-rect needs r,g,b,a bytes, got {text:?}"))?;
        channels.push(channel);
    }
    if channels.len() != 4 {
        return Err(format!(
            "--image-fallback-rect needs exactly four channels, got {text:?}"
        ));
    }
    Ok(Rgba(channels[0], channels[1], channels[2], channels[3]))
}

/// The proof scenes' peripheral icons (the compiled base's runtime asset
/// ids) have no table entry here: with the fallback color set they paint
/// as flat rects at their own geometry, so the render never fails on
/// chrome the proof is not about. Returns the substituted count.
fn substitute_missing_images(
    document: &mut SceneDocument,
    provided: &HashSet<String>,
    fallback: Rgba,
) -> usize {
    let mut substituted = 0;
    for node in &mut document.frame.nodes {
        let image = match node {
            SceneNode::Image {
                image_id,
                x,
                y,
                width,
                height,
                z_index,
            } if !provided.contains(image_id) => Some((*x, *y, *width, *height, *z_index)),
            _ => None,
        };
        if let Some((x, y, width, height, z_index)) = image {
            *node = SceneNode::Rect {
                x,
                y,
                width,
                height,
                color_rgba: fallback,
                z_index,
            };
            substituted += 1;
        }
    }
    substituted
}

fn parse_args() -> Result<Args, String> {
    let mut args = Args {
        document: PathBuf::new(),
        out: PathBuf::new(),
        width: None,
        height: None,
        font_dirs: Vec::new(),
        assets: Vec::new(),
        fallback: None,
    };
    let mut raw = std::env::args().skip(1);
    while let Some(flag) = raw.next() {
        match flag.as_str() {
            "--document" => {
                args.document = raw.next().ok_or("--document needs a path")?.into();
            }
            "--out" => {
                args.out = raw.next().ok_or("--out needs a path")?.into();
            }
            "--width" => {
                args.width = Some(
                    raw.next()
                        .ok_or("--width needs a value")?
                        .parse()
                        .map_err(|_| "--width must be an integer".to_string())?,
                );
            }
            "--height" => {
                args.height = Some(
                    raw.next()
                        .ok_or("--height needs a value")?
                        .parse()
                        .map_err(|_| "--height must be an integer".to_string())?,
                );
            }
            "--font-dir" => {
                args.font_dirs
                    .push(raw.next().ok_or("--font-dir needs a path")?.into());
            }
            "--asset" => {
                args.assets.push(parse_asset_spec(
                    &raw.next().ok_or("--asset needs a spec")?,
                )?);
            }
            "--image-fallback-rect" => {
                args.fallback = Some(parse_rgba_color(
                    &raw.next().ok_or("--image-fallback-rect needs r,g,b,a")?,
                )?);
            }
            other => return Err(format!("unknown argument {other:?}")),
        }
    }
    if args.document.as_os_str().is_empty() || args.out.as_os_str().is_empty() {
        return Err("--document and --out are required".to_string());
    }
    Ok(args)
}

fn write_png(path: &std::path::Path, rgba: &[u8], width: u32, height: u32) -> Result<(), String> {
    fn chunk(tag: &[u8], data: &[u8]) -> Vec<u8> {
        let mut out = Vec::with_capacity(data.len() + 12);
        out.extend_from_slice(&(data.len() as u32).to_be_bytes());
        out.extend_from_slice(tag);
        out.extend_from_slice(data);
        let crc = crc32(tag, data);
        out.extend_from_slice(&crc.to_be_bytes());
        out
    }

    let mut raw = Vec::with_capacity(rgba.len() + height as usize);
    for row in 0..height as usize {
        raw.push(0u8);
        let start = row * width as usize * 4;
        raw.extend_from_slice(&rgba[start..start + width as usize * 4]);
    }
    let mut png = Vec::with_capacity(raw.len() + 1024);
    png.extend_from_slice(b"\x89PNG\r\n\x1a\n");
    png.extend_from_slice(&chunk(
        b"IHDR",
        &(width.to_be_bytes())
            .into_iter()
            .chain(height.to_be_bytes())
            .chain([8u8, 6, 0, 0, 0])
            .collect::<Vec<u8>>(),
    ));
    png.extend_from_slice(&chunk(b"IDAT", &deflate_stored(&raw)));
    png.extend_from_slice(&chunk(b"IEND", &[]));
    std::fs::write(path, png).map_err(|err| format!("png write failed: {err}"))
}

fn crc32(tag: &[u8], data: &[u8]) -> u32 {
    let mut table = [0u32; 256];
    for (i, entry) in table.iter_mut().enumerate() {
        let mut c = i as u32;
        for _ in 0..8 {
            c = if c & 1 != 0 {
                0xEDB8_8320 ^ (c >> 1)
            } else {
                c >> 1
            };
        }
        *entry = c;
    }
    let mut crc = 0xFFFF_FFFFu32;
    for byte in tag.iter().chain(data.iter()) {
        crc = table[((crc ^ *byte as u32) & 0xFF) as usize] ^ (crc >> 8);
    }
    crc ^ 0xFFFF_FFFF
}

/// Adler-32 (the zlib trailer's checksum).
fn adler32(data: &[u8]) -> u32 {
    let mut a: u32 = 1;
    let mut b: u32 = 0;
    for byte in data {
        a = (a + *byte as u32) % 65521;
        b = (b + a) % 65521;
    }
    (b << 16) | a
}

/// The stored (uncompressed) deflate blocks — valid zlib, no compressor
/// dependency. The proofs' sizes stay modest (one frame each).
fn deflate_stored(raw: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(raw.len() + raw.len() / 65535 * 5 + 16);
    out.push(0x78);
    out.push(0x01);
    let mut offset = 0usize;
    while offset < raw.len() {
        let take = (raw.len() - offset).min(65535);
        let last = offset + take >= raw.len();
        out.push(if last { 1u8 } else { 0u8 });
        let len = take as u16;
        out.extend_from_slice(&len.to_le_bytes());
        out.extend_from_slice(&(!len).to_le_bytes());
        out.extend_from_slice(&raw[offset..offset + take]);
        offset += take;
    }
    let checksum = adler32(raw);
    out.extend_from_slice(&checksum.to_be_bytes());
    out
}

fn main() -> ExitCode {
    let args = match parse_args() {
        Ok(args) => args,
        Err(error) => {
            eprintln!("{error}");
            return ExitCode::FAILURE;
        }
    };
    let source = match std::fs::read_to_string(&args.document) {
        Ok(source) => source,
        Err(error) => {
            eprintln!("document read failed: {error}");
            return ExitCode::FAILURE;
        }
    };
    let mut document = match SceneDocument::from_json_str(&source) {
        Ok(document) => document,
        Err(error) => {
            eprintln!("document parse failed: {error}");
            return ExitCode::FAILURE;
        }
    };
    let mut assets = AssetTable::new();
    let mut provided: HashSet<String> = HashSet::new();
    for spec in &args.assets {
        let bytes = match std::fs::read(&spec.path) {
            Ok(bytes) => bytes,
            Err(error) => {
                eprintln!(
                    "asset read failed for {} ({}): {error}",
                    spec.id,
                    spec.path.display()
                );
                return ExitCode::FAILURE;
            }
        };
        let expected = spec.width as usize * spec.height as usize * 4;
        if bytes.len() != expected {
            eprintln!(
                "asset {} ({}): expected {expected} raw RGBA bytes ({}x{}x4), got {}",
                spec.id,
                spec.path.display(),
                spec.width,
                spec.height,
                bytes.len()
            );
            return ExitCode::FAILURE;
        }
        if let Err(error) = assets.insert(&spec.id, spec.width, spec.height, bytes) {
            eprintln!("asset insert failed for {}: {error}", spec.id);
            return ExitCode::FAILURE;
        }
        provided.insert(spec.id.clone());
    }
    if let Some(fallback) = args.fallback {
        let substituted = substitute_missing_images(&mut document, &provided, fallback);
        eprintln!("{substituted} image node(s) painted as the fallback rect");
    }
    let width = args
        .width
        .unwrap_or(document.frame.display_width.max(1) as u32);
    let height = args
        .height
        .unwrap_or(document.frame.display_height.max(1) as u32);
    let mut renderer = match HeadlessRenderer::new(width, height) {
        Ok(renderer) => renderer,
        Err(error) => {
            eprintln!("headless renderer failed: {error}");
            return ExitCode::FAILURE;
        }
    };
    if !provided.is_empty() {
        renderer.set_asset_table(assets);
    }
    if !args.font_dirs.is_empty() {
        renderer.set_font_library(luvatrix_runtime::text::FontLibrary::from_dirs(
            &args.font_dirs,
        ));
    }
    if let Err(error) = renderer.present(&document) {
        eprintln!("present failed: {error}");
        return ExitCode::FAILURE;
    }
    let rgba = match renderer.frame_rgba() {
        Ok(rgba) => rgba,
        Err(error) => {
            eprintln!("readback failed: {error}");
            return ExitCode::FAILURE;
        }
    };
    if let Err(error) = write_png(&args.out, &rgba, width, height) {
        eprintln!("{error}");
        return ExitCode::FAILURE;
    }
    println!("{} ({}x{})", args.out.display(), width, height);
    ExitCode::SUCCESS
}

#[cfg(test)]
mod proof_input_tests {
    use super::*;

    const SUBSTITUTABLE: &str = r#"{"version":0,"frame":{"revision":1,"logical_width":100,"logical_height":80,"display_width":100,"display_height":80,"ts_ns":0,"nodes":[
        {"type":"image","image_id":"asset-1","x":1,"y":2,"width":3,"height":4,"z_index":5},
        {"type":"image","image_id":"ghost","x":5,"y":6,"width":7,"height":8,"z_index":9}
    ]}}"#;

    #[test]
    fn parse_asset_spec_reads_id_dims_and_path() {
        let spec =
            parse_asset_spec("asset-1=640x480@/tmp/preview.rgba").expect("the asset spec parses");
        assert_eq!(spec.id, "asset-1");
        assert_eq!(spec.width, 640);
        assert_eq!(spec.height, 480);
        assert_eq!(spec.path, PathBuf::from("/tmp/preview.rgba"));
    }

    #[test]
    fn parse_asset_spec_rejects_malformed_specs() {
        for bad in [
            "asset-1=640x480",        // no @path
            "asset-1640x480@/p.rgba", // no =
            "asset-1=640@/p.rgba",    // missing height
            "asset-1=axb@/p.rgba",    // non-numeric dims
            "asset-1=0x480@/p.rgba",  // zero width
            "asset-1=640x0@/p.rgba",  // zero height
            "=640x480@/p.rgba",       // blank id
        ] {
            assert!(parse_asset_spec(bad).is_err(), "{bad} must be rejected");
        }
    }

    #[test]
    fn parse_fallback_color_reads_rgba_csv() {
        let color = parse_rgba_color("226,226,221,255").expect("the color parses");
        assert_eq!(color, Rgba(226, 226, 221, 255));
        assert!(
            parse_rgba_color("226,226,221").is_err(),
            "needs four channels"
        );
        assert!(parse_rgba_color("a,b,c,d").is_err(), "channels are u8");
    }

    #[test]
    fn substitute_missing_images_paints_the_fallback_rect() {
        let mut document =
            SceneDocument::from_json_str(SUBSTITUTABLE).expect("test document parses");
        let provided: std::collections::HashSet<String> =
            ["asset-1".to_string()].into_iter().collect();
        let substituted =
            substitute_missing_images(&mut document, &provided, Rgba(226, 226, 221, 255));
        assert_eq!(substituted, 1, "only the unprovided image substitutes");
        let nodes = &document.frame.nodes;
        assert!(
            matches!(&nodes[0], SceneNode::Image { image_id, .. } if image_id == "asset-1"),
            "the provided asset's image node stays an image"
        );
        match &nodes[1] {
            SceneNode::Rect {
                x,
                y,
                width,
                height,
                color_rgba,
                z_index,
            } => {
                assert_eq!((*x, *y, *width, *height), (5.0, 6.0, 7.0, 8.0));
                assert_eq!(*color_rgba, Rgba(226, 226, 221, 255));
                assert_eq!(*z_index, 9);
            }
            other => panic!("the missing asset paints the fallback rect, got {other:?}"),
        }
    }

    #[test]
    fn substitute_missing_images_with_no_provided_assets_substitutes_every_image() {
        let mut document =
            SceneDocument::from_json_str(SUBSTITUTABLE).expect("test document parses");
        let provided: std::collections::HashSet<String> = std::collections::HashSet::new();
        let substituted =
            substitute_missing_images(&mut document, &provided, Rgba(226, 226, 221, 255));
        assert_eq!(substituted, 2, "every image node substitutes");
        assert!(
            document
                .frame
                .nodes
                .iter()
                .all(|node| matches!(node, SceneNode::Rect { .. })),
            "an asset-less proof run paints every image as the fallback rect"
        );
    }
}
