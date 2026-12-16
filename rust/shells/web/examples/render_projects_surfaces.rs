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
          {"type": "image", "image_id": "pin-icon-1", "x": 19.5, "y": 188.0, "width": 13.0, "height": 14.0, "z_index": 3},
          {"type": "text", "text": "Chestnut Hill Reservoir", "x": 40, "y": 185, "font_family": "Switzer", "font_size_px": 13, "color_rgba": [38, 43, 39, 255], "z_index": 4, "font_weight": 400, "line_height_px": 20},
          {"type": "image", "image_id": "pin-icon-2", "x": 19.5, "y": 217.0, "width": 13.0, "height": 14.0, "z_index": 5},
          {"type": "text", "text": "test project", "x": 40, "y": 214, "font_family": "Switzer", "font_size_px": 13, "color_rgba": [38, 43, 39, 255], "z_index": 6, "font_weight": 400, "line_height_px": 20},
          {"type": "text", "text": "Past sessions", "x": 18, "y": 343, "font_family": "Switzer", "font_size_px": 12, "color_rgba": [46, 52, 48, 153], "z_index": 13, "font_weight": 500, "line_height_px": 18},
          {"type": "text", "text": "Habitat House Residential Drawing", "x": 18, "y": 372, "font_family": "Switzer", "font_size_px": 13, "color_rgba": [38, 43, 39, 255], "z_index": 14, "font_weight": 400, "line_height_px": 20},
          {"type": "image", "image_id": "dot-yellow", "x": 226.67, "y": 378.67, "width": 6.67, "height": 6.67, "z_index": 15},
          {"type": "text", "text": "Write a thesis statement for your agreement", "x": 18, "y": 401, "font_family": "Switzer", "font_size_px": 13, "color_rgba": [38, 43, 39, 255], "z_index": 16, "font_weight": 400, "line_height_px": 20},
          {"type": "image", "image_id": "dot-green", "x": 226.67, "y": 407.67, "width": 6.67, "height": 6.67, "z_index": 17},
          {"type": "text", "text": "Analyze the competitive landscape", "x": 18, "y": 430, "font_family": "Switzer", "font_size_px": 13, "color_rgba": [38, 43, 39, 255], "z_index": 18, "font_weight": 400, "line_height_px": 20},
          {"type": "text", "text": "1m", "x": 219, "y": 430, "font_family": "Switzer", "font_size_px": 13, "color_rgba": [46, 52, 48, 153], "z_index": 19, "font_weight": 400, "line_height_px": 20, "box_width_px": 19, "box_height_px": 16, "align_vertical": "CENTER"},
          {"type": "text", "text": "Designing Sustainable Cities", "x": 18, "y": 459, "font_family": "Switzer", "font_size_px": 13, "color_rgba": [38, 43, 39, 255], "z_index": 20, "font_weight": 400, "line_height_px": 20},
          {"type": "image", "image_id": "dot-red", "x": 222.0, "y": 461.0, "width": 16.0, "height": 16.0, "z_index": 21},
          {"type": "text", "text": "Innovations in Green Building", "x": 18, "y": 488, "font_family": "Switzer", "font_size_px": 13, "color_rgba": [38, 43, 39, 255], "z_index": 22, "font_weight": 400, "line_height_px": 20},
          {"type": "image", "image_id": "dot-yellow-2", "x": 226.67, "y": 494.67, "width": 6.67, "height": 6.67, "z_index": 23},
          {"type": "shadow", "x": 0, "y": 1028, "width": 256, "height": 52, "radius": 0, "color_rgba": [0, 0, 0, 20], "blur_radius": 0, "z_index": 77},
          {"type": "rect", "x": 0, "y": 1028, "width": 256, "height": 52, "color_rgba": [238, 238, 233, 255], "z_index": 78},
          {"type": "image", "image_id": "avatar", "x": 16, "y": 1044, "width": 20, "height": 20, "z_index": 79},
          {"type": "text", "text": "Andriy Mulyar", "x": 44, "y": 1044, "font_family": "Switzer", "font_size_px": 13, "color_rgba": [38, 43, 39, 255], "z_index": 80, "font_weight": 400, "line_height_px": 20},
          {"type": "image", "image_id": "profile-chevron", "x": 136.5, "y": 1051.5, "width": 11.0, "height": 6.0, "z_index": 81},
          {"type": "image", "image_id": "bell", "x": 224.0, "y": 1047.5, "width": 12.0, "height": 13.0, "z_index": 82},
          {"type": "circle", "cx": 235.0, "cy": 1049.0, "radius": 3.0, "fill_rgba": [72, 129, 109, 255], "stroke_rgba": [0, 0, 0, 0], "stroke_width": 0.0, "stroke_align": "INSIDE", "z_index": 83},
          {"type": "rect", "x": 256, "y": 0, "width": 1664, "height": 1080, "color_rgba": [255, 255, 255, 255], "z_index": 84},
          {"type": "rect", "x": 256, "y": 0, "width": 1664, "height": 52, "color_rgba": [255, 255, 255, 255], "z_index": 85},
          {"type": "rounded_rect", "x": 276, "y": 10, "width": 111, "height": 32, "radius": 8, "color_rgba": [238, 238, 233, 255], "z_index": 86},
          {"type": "image", "image_id": "home-icon", "x": 290, "y": 19.5, "width": 12.0, "height": 12.5, "z_index": 87},
          {"type": "text", "text": "Home", "x": 312, "y": 16, "font_family": "Switzer", "font_size_px": 14, "color_rgba": [38, 43, 39, 255], "z_index": 88, "font_weight": 500, "line_height_px": 20, "align_vertical": "CENTER", "box_width_px": 28, "box_height_px": 20},
          {"type": "text", "text": "Welcome fellow, nice to see you. What’s new?", "x": 844, "y": 424, "font_family": "Switzer", "font_size_px": 24, "color_rgba": [38, 43, 39, 255], "z_index": 90, "font_weight": 600, "line_height_px": 32},
          {"type": "shadow", "x": 790, "y": 488, "width": 596, "height": 92, "radius": 16, "color_rgba": [38, 43, 39, 40], "blur_radius": 18, "z_index": 91},
          {"type": "rounded_rect", "x": 790, "y": 488, "width": 596, "height": 92, "radius": 16, "color_rgba": [255, 255, 255, 255], "z_index": 93},
          {"type": "text", "text": "Ask Nomic anything...", "x": 802, "y": 500, "font_family": "Switzer", "font_size_px": 14, "color_rgba": [46, 52, 48, 153], "z_index": 94, "font_weight": 400, "line_height_px": 20, "box_width_px": 135, "box_height_px": 20, "align_vertical": "CENTER"},
          {"type": "image", "image_id": "plus-icon", "x": 812, "y": 546, "width": 12, "height": 12, "z_index": 95},
          {"type": "text", "text": "Integrations/MCPs", "x": 858, "y": 542, "font_family": "Switzer", "font_size_px": 14, "color_rgba": [38, 43, 39, 255], "z_index": 96, "font_weight": 500, "line_height_px": 20},
          {"type": "text", "text": "Sonnet 4.5", "x": 1230, "y": 542, "font_family": "Switzer", "font_size_px": 14, "color_rgba": [38, 43, 39, 255], "z_index": 98, "font_weight": 500, "line_height_px": 20},
          {"type": "rounded_rect", "x": 1342, "y": 536, "width": 32, "height": 32, "radius": 8, "color_rgba": [230, 239, 230, 255], "z_index": 100},
          {"type": "image", "image_id": "send-icon", "x": 1352.5, "y": 545.0, "width": 12.5, "height": 14.0, "z_index": 101}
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

    fn create_project_drive_page() -> String {
        r#"{
        "target": {
            "id": "drive-root", "name": "Drive", "kind": "directory",
            "mimeType": "application/vnd.nomic-drive.integration-folder",
            "path": "/", "parentId": null,
            "capabilities": {"write": true, "admin": true}
        },
        "entries": [
            {"id": "up-root", "name": "My Uploads", "kind": "directory",
             "mimeType": "application/x-directory",
             "contentUpdatedAt": "2026-12-10T10:00:00.000Z",
             "path": "/My Uploads", "parentId": null,
             "capabilities": {"write": true, "admin": true},
             "integration": {"id": "int-up", "service": "upload"}},
            {"id": "u-1", "name": "Spec.pdf", "kind": "file",
             "mimeType": "application/pdf", "size": 48213,
             "contentUpdatedAt": "2026-12-13T09:30:00.000Z",
             "path": "/My Uploads/Spec.pdf", "parentId": "up-root",
             "capabilities": {"write": true, "admin": true},
             "integration": {"id": "int-up", "service": "upload"},
             "source": {"url": null, "ownerId": "viewer-1",
                        "uploader": {"id": "viewer-1", "name": "Alec",
                                     "email": "alec@nomic.ai", "image": null}}},
            {"id": "u-2", "name": "Notes.docx", "kind": "file",
             "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
             "size": 1024,
             "contentUpdatedAt": "2026-12-12T08:00:00.000Z",
             "path": "/My Uploads/Notes.docx", "parentId": "up-root",
             "capabilities": {"write": true, "admin": true},
             "integration": {"id": "int-up", "service": "upload"},
             "source": {"url": null, "ownerId": "viewer-1",
                        "uploader": {"id": "viewer-1", "name": "Alec",
                                     "email": "alec@nomic.ai", "image": null}}},
            {"id": "u-3", "name": "Theirs.pdf", "kind": "file",
             "mimeType": "application/pdf", "size": 482,
             "contentUpdatedAt": "2026-12-11T09:30:00.000Z",
             "path": "/My Uploads/Theirs.pdf", "parentId": "up-root",
             "capabilities": {"write": true, "admin": true},
             "integration": {"id": "int-up", "service": "upload"},
             "source": {"url": null, "ownerId": "someone-else",
                        "uploader": {"id": "someone-else", "name": "Ben",
                                     "email": "ben@nomic.ai", "image": null}}},
            {"id": "u-4", "name": "Integrated.docx", "kind": "file",
             "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
             "size": 2048,
             "contentUpdatedAt": "2026-12-11T08:00:00.000Z",
             "path": "/Integrated.docx", "parentId": null,
             "capabilities": {"write": true, "admin": true},
             "integration": {"id": "int-sp", "service": "sharepoint"}},
            {"id": "u-5", "name": "Risky.pdf", "kind": "file",
             "mimeType": "application/pdf", "size": 99,
             "contentUpdatedAt": "2026-12-11T07:00:00.000Z",
             "path": "/My Uploads/Risky.pdf", "parentId": "up-root",
             "capabilities": {"write": true, "admin": false},
             "integration": {"id": "int-up", "service": "upload"},
             "source": {"url": null, "ownerId": "viewer-1",
                        "uploader": {"id": "viewer-1", "name": "Alec",
                                     "email": "alec@nomic.ai", "image": null}}},
            {"id": "u-6", "name": "Session.docx", "kind": "file",
             "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
             "size": 4096,
             "contentUpdatedAt": "2026-12-11T06:00:00.000Z",
             "path": "/My Uploads/Session.docx", "parentId": "up-root",
             "capabilities": {"write": true, "admin": true},
             "integration": {"id": "int-up", "service": "upload"},
             "sessionId": "sess-9",
             "source": {"url": null, "ownerId": "viewer-1",
                        "uploader": {"id": "viewer-1", "name": "Alec",
                                     "email": "alec@nomic.ai", "image": null}}}
        ],
        "nextCursor": null,
        "ancestors": [],
        "driveSync": null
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

        // 5. React's selection bar with the create action (the drive
        //    surface): two owned uploads select, the bar menu opens with
        //    "Create project from files" painting in full.
        let mut d = AppInteractions::new_native("desktop").expect("desktop frame builds");
        register_font(&mut d);
        d.set_viewer_id_native("viewer-1");
        d.set_personal_uploads_folder_id_native("up-root");
        d.apply_drive_directory_native(&create_project_drive_page(), NOW_MS)
            .expect("the directory page adopts");
        let drive = d.control_rect("drive".to_string()).expect("drive control");
        d.tap(drive[0] + drive[2] / 2.0, drive[1] + drive[3] / 2.0);
        let _ = d
            .tap_with_modifiers_native(120.0, 333.0 + 29.0 + 14.0, false, false)
            .last_action();
        let _ = d
            .tap_with_modifiers_native(120.0, 333.0 + 29.0 * 2.0 + 14.0, true, false)
            .last_action();
        d.tap(18.0, 324.0); // the bar menu opens
        let composed = d.compose_native(&base).expect("compose");
        std::fs::write(
            format!("{out_dir}/drive-create-from-files-bar.json"),
            composed,
        )
        .expect("write");

        // 6. The activation routes to the create capture with the files
        //    carried (React's /projects/create?fileIds= pre-select).
        let state: serde_json::Value =
            serde_json::from_str(&d.ui_state_json()).expect("ui state parses");
        let options = state["driveBar"].as_array().expect("bar options").clone();
        let create = options
            .iter()
            .find(|o| o["label"] == "Create project from files")
            .expect("the create option")
            .clone();
        d.tap(
            create["x"].as_f64().unwrap() + create["width"].as_f64().unwrap() / 2.0,
            create["y"].as_f64().unwrap() + create["height"].as_f64().unwrap() / 2.0,
        );
        let composed = d.compose_native(&base).expect("compose");
        std::fs::write(
            format!("{out_dir}/projects-create-from-files.json"),
            composed,
        )
        .expect("write");

        // 7. The project row's context menu (React's PinnableProjectRow
        //    menu: the pin toggle alone), long-pressed on the painted
        //    second project row (first title y 372, pitch 29).
        let mut d = AppInteractions::new_native("desktop").expect("desktop frame builds");
        register_font(&mut d);
        d.apply_projects_page_data_native(&projects_page_data(), NOW_MS)
            .expect("adopt");
        menu_tap(&mut d, "home-pill", "Projects");
        let _ = d.compose_native(&base).expect("compose");
        d.row_menu(120.0, 372.0 + 29.0 + 14.0);
        let composed = d.compose_native(&base).expect("compose");
        std::fs::write(format!("{out_dir}/projects-row-menu.json"), composed).expect("write");

        // 8. The drive list after a tap on the painted second row
        //    (Spec.pdf): the selection marker paints on the row that
        //    painted under the pointer.
        let mut d = AppInteractions::new_native("desktop").expect("desktop frame builds");
        register_font(&mut d);
        d.apply_drive_directory_native(&create_project_drive_page(), NOW_MS)
            .expect("the directory page adopts");
        let drive = d.control_rect("drive".to_string()).expect("drive control");
        d.tap(drive[0] + drive[2] / 2.0, drive[1] + drive[3] / 2.0);
        let _ = d.compose_native(&base).expect("compose");
        d.tap(120.0, 372.0 + 29.0 + 14.0);
        let composed = d.compose_native(&base).expect("compose");
        std::fs::write(format!("{out_dir}/drive-painted-row-tap.json"), composed).expect("write");

        println!("composed scenes written to {out_dir}");
    }
}

#[cfg(not(target_arch = "wasm32"))]
fn main() {
    native::run();
}
