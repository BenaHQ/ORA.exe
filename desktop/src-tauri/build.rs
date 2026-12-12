const COMMANDS: &[&str] = &[
    "browser_view_show", "browser_view_park", "browser_view_navigate", "browser_view_close", "browser_view_focus",
    "browser_view_eval", "browser_view_state", "browser_view_go", "browser_view_capture", "browser_proxy_stats", "browser_view_privacy", "browser_view_stash", "browser_view_download",
    "shell_info", "setup_state", "setup_retry", "setup_open_log",
];

fn main() {
    tauri_build::try_build(tauri_build::Attributes::new().app_manifest(tauri_build::AppManifest::new().commands(COMMANDS)))
        .expect("tauri build");
}
