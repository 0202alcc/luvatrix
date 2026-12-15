//! The Projects second-pass proof composer: builds the surfaces' composed
//! scene-v0 documents (the mapped desktop base + the shell's state) for the
//! wasm lane's proof renders. Run from the repo root:
//! `RUSTUP_TOOLCHAIN=1.95.0 cargo run -p luvatrix-web --example render_projects_surfaces -- <out-dir>`
//! (the `1.95.0` toolchain exactly — the differently-named `1.95`
//! toolchain's rustfmt/build behavior differs from CI's).
//!
//! Native-only: the composer drives the native test surface's methods
//! (`*_native`, which the wasm target does not export), so the wasm32
//! build compiles the example as an empty binary (the same rule the
//! native test file carries).

#[cfg(target_arch = "wasm32")]
fn main() {}

#[cfg(not(target_arch = "wasm32"))]
mod native {
    use luvatrix_web::app_interactions::AppInteractions;

    fn mapped_desktop_base() -> String {
        r#"{
      "version": 0,
      "frame": {
        "revision": 1,
        "logical_width": 1920,
        "logical_height": 1080,
        "display_width": 1920,
        "display_height": 1080,
        "ts_ns": 0,
        "nodes": [
          {"type": "clear", "color_rgba": [241, 241, 236, 255]},
          {"type": "rounded_rect", "x": 0, "y": 0, "width": 256, "height": 1080, "radius": 0, "color_rgba": [245, 245, 240, 255], "z_index": 1},
          {"type": "text", "text": "Pinned", "x": 18, "y": 156, "font_family": "Switzer", "font_size_px": 12, "color_rgba": [46, 52, 48, 153], "z_index": 2, "font_weight": 500, "line_height_px": 18},
          {"type": "text", "text": "Past sessions", "x": 18, "y": 343, "font_family": "Switzer", "font_size_px": 12, "color_rgba": [46, 52, 48, 153], "z_index": 13, "font_weight": 500, "line_height_px": 18},
          {"type": "text", "text": "Habitat House Residential Drawing", "x": 18, "y": 372, "font_family": "Switzer", "font_size_px": 13, "color_rgba": [38, 43, 39, 255], "z_index": 14, "font_weight": 400, "line_height_px": 20},
          {"type": "text", "text": "Write a thesis statement for your agreement", "x": 18, "y": 401, "font_family": "Switzer", "font_size_px": 13, "color_rgba": [38, 43, 39, 255], "z_index": 16, "font_weight": 400, "line_height_px": 20},
          {"type": "text", "text": "1m", "x": 219, "y": 430, "font_family": "Switzer", "font_size_px": 13, "color_rgba": [46, 52, 48, 153], "z_index": 19, "font_weight": 400, "line_height_px": 20, "box_width_px": 19, "box_height_px": 16, "align_vertical": "CENTER"},
          {"type": "rect", "x": 256, "y": 0, "width": 1664, "height": 1080, "color_rgba": [255, 255, 255, 255], "z_index": 84},
          {"type": "rect", "x": 256, "y": 0, "width": 1664, "height": 52, "color_rgba": [255, 255, 255, 255], "z_index": 85},
          {"type": "rounded_rect", "x": 276, "y": 10, "width": 111, "height": 32, "radius": 8, "color_rgba": [238, 238, 233, 255], "z_index": 86},
          {"type": "text", "text": "Home", "x": 312, "y": 16, "font_family": "Switzer", "font_size_px": 14, "color_rgba": [38, 43, 39, 255], "z_index": 88, "font_weight": 500, "line_height_px": 20, "align_vertical": "CENTER", "box_width_px": 28, "box_height_px": 20},
          {"type": "text", "text": "Welcome fellow, nice to see you. What’s new?", "x": 844, "y": 424, "font_family": "Switzer", "font_size_px": 24, "color_rgba": [38, 43, 39, 255], "z_index": 90, "font_weight": 600, "line_height_px": 32},
          {"type": "shadow", "x": 790, "y": 488, "width": 596, "height": 92, "radius": 16, "color_rgba": [38, 43, 39, 40], "blur_radius": 18, "z_index": 91},
          {"type": "rounded_rect", "x": 790, "y": 488, "width": 596, "height": 92, "radius": 16, "color_rgba": [255, 255, 255, 255], "z_index": 93},
          {"type": "text", "text": "Ask Nomic anything...", "x": 802, "y": 500, "font_family": "Switzer", "font_size_px": 14, "color_rgba": [46, 52, 48, 153], "z_index": 94, "font_weight": 400, "line_height_px": 20, "box_width_px": 135, "box_height_px": 20, "align_vertical": "CENTER"},
          {"type": "text", "text": "Sonnet 4.5", "x": 1230, "y": 542, "font_family": "Switzer", "font_size_px": 14, "color_rgba": [38, 43, 39, 255], "z_index": 98, "font_weight": 500, "line_height_px": 20},
          {"type": "rounded_rect", "x": 1342, "y": 536, "width": 32, "height": 32, "radius": 8, "color_rgba": [230, 239, 230, 255], "z_index": 100}
        ]
      }
    }"#
        .to_string()
    }

    fn projects_page_data() -> String {
        r#"[
        {"id": "p-1", "name": "Reservoir retrofit",
         "description": "Dam retrofit scope documents",
         "projectNumber": "1042",
         "createdAt": "2026-11-02T10:00:00.000Z",
         "updatedAt": "2026-12-14T03:14:00.000Z",
         "imageUrl": null,
         "integration": null,
         "members": [
            {"id": "u-1", "name": "Alec", "email": "alec@nomic.ai", "image": null,
             "permission": "ADMIN"}
         ]},
        {"id": "p-2", "name": "Seismic survey 2026",
         "description": null,
         "projectNumber": null,
         "createdAt": "2026-12-10T09:00:00.000Z",
         "updatedAt": "2026-12-13T21:00:00.000Z",
         "imageUrl": null,
         "integration": "autodesk",
         "members": []}
    ]"#
        .to_string()
    }

    const NOW_MS: f64 = 1_797_218_400_000.0;

    fn project_detail_data() -> String {
        r#"{
        "allSessions": [
            {"id": "s-1", "title": "Dam instrument readings",
             "createdAt": "2026-12-12T10:00:00.000Z",
             "updatedAt": "2026-12-14T03:10:00.000Z",
             "user": {"id": "u-1", "name": "Alec", "email": "alec@nomic.ai", "image": null}},
            {"id": "s-2", "title": null,
             "createdAt": "2026-12-13T10:00:00.000Z",
             "updatedAt": "2026-12-14T02:00:00.000Z",
             "user": {"id": "u-2", "name": "Andriy", "email": "andriy@nomic.ai", "image": null}}
        ],
        "sessions": [
            {"id": "s-1", "title": "Dam instrument readings",
             "createdAt": "2026-12-12T10:00:00.000Z",
             "updatedAt": "2026-12-14T03:10:00.000Z",
             "user": {"id": "u-1", "name": "Alec", "email": "alec@nomic.ai", "image": null}}
        ]
    }"#
        .to_string()
    }

    fn menu_tap(ix: &mut AppInteractions, control: &str, label: &str) {
        ix.tap(331.5, 26.0);
        let state: serde_json::Value =
            serde_json::from_str(&ix.ui_state_json()).expect("ui state parses");
        let options = state["menuOptions"]
            .as_array()
            .expect("menu options")
            .clone();
        let option = options
            .iter()
            .find(|o| o["label"] == label)
            .unwrap_or_else(|| panic!("the {label} option exists in the {control} menu"))
            .clone();
        let x = option["x"].as_f64().unwrap() + option["width"].as_f64().unwrap() / 2.0;
        let y = option["y"].as_f64().unwrap() + option["height"].as_f64().unwrap() / 2.0;
        ix.tap(x, y);
    }

    fn register_font(ix: &mut AppInteractions) {
        let bytes = std::fs::read(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../../../assets/fonts/Phosphor.ttf"
        ))
        .expect("repo test font readable");
        ix.set_font_bytes("Switzer-Regular.ttf".to_string(), bytes)
            .expect("font registers");
    }

    pub fn run() {
        let out_dir = std::env::args()
            .nth(1)
            .unwrap_or_else(|| "/tmp/projects-proof".to_string());
        std::fs::create_dir_all(&out_dir).expect("out dir");
        let base = mapped_desktop_base();

        // 1. The projects LIST with the search input + the filters trigger.
        let mut d = AppInteractions::new_native("desktop").expect("desktop frame builds");
        register_font(&mut d);
        d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
            .expect("adopt");
        menu_tap(&mut d, "home-pill", "Projects");
        let composed = d.compose_native(&base).expect("compose");
        std::fs::write(format!("{out_dir}/projects-list.json"), composed).expect("write");

        // 2. The filters drawer open (React's ProjectsFilterDrawer).
        let mut d = AppInteractions::new_native("desktop").expect("desktop frame builds");
        register_font(&mut d);
        d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
            .expect("adopt");
        menu_tap(&mut d, "home-pill", "Projects");
        d.tap(672.0 + 52.0, 64.0 + 18.0);
        d.tap(432.0 + 164.0, 198.0 + 18.0);
        let composed = d.compose_native(&base).expect("compose");
        std::fs::write(format!("{out_dir}/projects-filters.json"), composed).expect("write");

        // 3. The project detail (the Overview's activity feed through the rows).
        let mut d = AppInteractions::new_native("desktop").expect("desktop frame builds");
        register_font(&mut d);
        d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
            .expect("adopt");
        menu_tap(&mut d, "home-pill", "Projects");
        let rect = d.control_rect("past-rows".to_string()).expect("rows rect");
        d.tap(rect[0] + 40.0, rect[1] + 10.0);
        d.apply_project_detail_native(&project_detail_data(), NOW_MS)
            .expect("adopt");
        let composed = d.compose_native(&base).expect("compose");
        std::fs::write(format!("{out_dir}/project-detail.json"), composed).expect("write");

        // 4. The hero (the empty state).
        let mut d = AppInteractions::new_native("desktop").expect("desktop frame builds");
        register_font(&mut d);
        d.apply_projects_page_data_native("[]", NOW_MS)
            .expect("empty scan");
        menu_tap(&mut d, "home-pill", "Projects");
        let composed = d.compose_native(&base).expect("compose");
        std::fs::write(format!("{out_dir}/projects-hero.json"), composed).expect("write");

        println!("composed scenes written to {out_dir}");
    }
}

#[cfg(not(target_arch = "wasm32"))]
fn main() {
    native::run();
}
