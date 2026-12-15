//! `scene-png` — render one scene v0 document through the headless
//! renderer and write a PNG (the parity proofs' pixel evidence; the
//! repo's own gates stay numeric/text, so this bin exists for the PR
//! bodies' side-by-side artifacts).
//!
//! Usage:
//!   cargo run -p luvatrix-runtime --bin scene-png -- \
//!     --document path/to/scene.json --out path/to/frame.png \
//!     [--width 1920] [--height 1080] [--font-dir path/to/fonts]
//!
//! The frame's own display dims win unless --width/--height override.
//! Fonts resolve from the explicit dirs (the FFL boundary — bytes are
//! never vendored or committed by this bin; it only reads what the
//! caller points at).

use std::path::PathBuf;
use std::process::ExitCode;

use luvatrix_runtime::headless::HeadlessRenderer;
use luvatrix_scene::SceneDocument;

struct Args {
    document: PathBuf,
    out: PathBuf,
    width: Option<u32>,
    height: Option<u32>,
    font_dirs: Vec<PathBuf>,
}

fn parse_args() -> Result<Args, String> {
    let mut args = Args {
        document: PathBuf::new(),
        out: PathBuf::new(),
        width: None,
        height: None,
        font_dirs: Vec::new(),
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
                args.font_dirs.push(
                    raw.next()
                        .ok_or("--font-dir needs a path")?
                        .into(),
                );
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
            c = if c & 1 != 0 { 0xEDB8_8320 ^ (c >> 1) } else { c >> 1 };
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
    let document = match SceneDocument::from_json_str(&source) {
        Ok(document) => document,
        Err(error) => {
            eprintln!("document parse failed: {error}");
            return ExitCode::FAILURE;
        }
    };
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
