// Luvatrix iOS scene shell (RUST-10 / M2) — thin Xcode wrapper glue.
//
// The whole app is Rust: winit's UIKit backend owns UIApplication and the
// window; this glue only jumps into the staticlib's exported entry (the
// cargo-mobile2 pattern, resolved decision D5). The scene app carries no
// embedded Python — scene.json + prototype.json + payloads + app-embedded
// fonts are all it reads from the app bundle's scenes/ resources.
//
// No secrets, no network, no code beyond this call.

@_silgen_name("luvatrix_scene_shell_main")
func luvatrixSceneShellMain() -> Void

luvatrixSceneShellMain()
