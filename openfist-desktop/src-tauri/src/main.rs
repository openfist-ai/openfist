use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
#[cfg(target_os = "windows")]
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::Command;
#[cfg(target_os = "windows")]
use std::process::Stdio;
use tauri::menu::MenuBuilder;
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Manager};
use tauri_plugin_notification::NotificationExt;
use url::Url;

const WINDOWS_COMPANION_RELEASED_BY_DEFAULT: bool = false;
const WINDOWS_COMPANION_SERVICE_DEFAULT_ADAPTER: &str = "python_host_control_agent";
const WINDOWS_COMPANION_OPT_IN_ADAPTER: &str = "tauri_windows_companion";
const WINDOWS_COMPANION_IMPLEMENTED_FEATURES: &[&str] = &[
    "desktop_companion_status",
    "desktop_companion_capabilities",
    "desktop_companion_launch_app",
    "desktop_companion_list_windows",
    "desktop_companion_focus_window",
    "desktop_companion_window_bounds",
    "desktop_companion_read_clipboard",
    "desktop_companion_write_clipboard",
    "send_native_notification",
];
const WINDOWS_COMPANION_RELEASED_FEATURES: &[&str] = &[];
const WINDOWS_COMPANION_TRUST_PROFILES: &[&str] = &[
    "observe_only",
    "desktop_assist",
    "browser_operator",
    "file_crud",
    "admin_destructive",
];

#[derive(Debug, Serialize, Deserialize)]
struct NativeWindowRecord {
    pid: i64,
    process: String,
    title: String,
    window_handle: i64,
}

#[derive(Debug, Serialize)]
struct CompanionCapabilityDescriptor {
    command: String,
    implemented: bool,
    released_by_default: bool,
    minimum_trust_profile: String,
    description: String,
}

#[derive(Debug, Serialize)]
struct ScriptResult {
    ok: bool,
    action: String,
    command: String,
    working_dir: String,
    exit_code: i32,
    stdout: String,
    stderr: String,
    error: Option<String>,
}

impl ScriptResult {
    fn error(action: &str, message: impl Into<String>) -> Self {
        Self {
            ok: false,
            action: action.to_string(),
            command: String::new(),
            working_dir: String::new(),
            exit_code: -1,
            stdout: String::new(),
            stderr: String::new(),
            error: Some(message.into()),
        }
    }
}

fn current_windows_companion_trust_profile() -> String {
    let raw = std::env::var("OPENFIST_WINDOWS_COMPANION_TRUST_PROFILE")
        .unwrap_or_else(|_| "desktop_assist".to_string());
    let normalized = raw.trim().to_ascii_lowercase();
    match normalized.as_str() {
        "observe_only" | "desktop_assist" | "browser_operator" | "file_crud" | "admin_destructive" => normalized,
        _ => "desktop_assist".to_string(),
    }
}

fn runtime_platform() -> String {
    std::env::consts::OS.to_string()
}

fn companion_release_channel() -> String {
    if WINDOWS_COMPANION_RELEASED_BY_DEFAULT {
        "released".to_string()
    } else {
        "implemented_not_released".to_string()
    }
}

fn windows_companion_package_targets() -> Vec<String> {
    if cfg!(target_os = "windows") {
        vec!["msi".to_string(), "nsis".to_string()]
    } else {
        Vec::new()
    }
}

fn build_windows_companion_status() -> Value {
    let trust_profile = current_windows_companion_trust_profile();
    json!({
        "ok": true,
        "platform": runtime_platform(),
        "implemented": true,
        "released_by_default": WINDOWS_COMPANION_RELEASED_BY_DEFAULT,
        "release_channel": companion_release_channel(),
        "service_default_adapter": WINDOWS_COMPANION_SERVICE_DEFAULT_ADAPTER,
        "opt_in_adapter": WINDOWS_COMPANION_OPT_IN_ADAPTER,
        "packaging": {
            "package_targets": windows_companion_package_targets(),
            "deep_link_scheme": std::env::var("OPENFIST_DESKTOP_PROTOCOL").unwrap_or_else(|_| "openfist".to_string()),
            "ui_url": default_ui_url(),
        },
        "trust_profile": trust_profile,
        "trust_profiles": WINDOWS_COMPANION_TRUST_PROFILES,
        "implemented_features": WINDOWS_COMPANION_IMPLEMENTED_FEATURES,
        "released_features": WINDOWS_COMPANION_RELEASED_FEATURES,
        "notes": [
            "This desktop companion is implemented inside the Tauri shell and packaged with desktop installers.",
            "Open Fist service still defaults to the Python host-control agent unless users explicitly opt into the Tauri companion channel.",
            "Commands below are original Open Fist implementations and are not copied 1:1 from external projects."
        ]
    })
}

fn trust_profile_rank(profile: &str) -> i32 {
    match profile {
        "observe_only" => 0,
        "browser_operator" => 1,
        "file_crud" => 1,
        "desktop_assist" => 2,
        "admin_destructive" => 3,
        _ => 0,
    }
}

fn ensure_windows_companion_capability(capability: &str) -> Result<String, String> {
    let trust_profile = current_windows_companion_trust_profile();
    let minimum_profile = match capability {
        "status" | "capabilities" => "observe_only",
        "list_windows" | "read_clipboard" | "window_bounds" => "observe_only",
        "launch_app" | "focus_window" | "write_clipboard" | "notify" => "desktop_assist",
        _ => "admin_destructive",
    };

    if trust_profile_rank(&trust_profile) < trust_profile_rank(minimum_profile) {
        return Err(format!(
            "Capability '{capability}' requires trust profile '{minimum_profile}', but current profile is '{trust_profile}'."
        ));
    }

    Ok(trust_profile)
}

fn ps_single_quote(value: &str) -> String {
    value.replace('\'', "''")
}

#[cfg(target_os = "windows")]
fn run_windows_powershell(script: &str, stdin_payload: Option<&str>) -> Result<(i32, String, String), String> {
    let mut command = Command::new("powershell");
    command
        .args(["-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script])
        .stdin(if stdin_payload.is_some() { Stdio::piped() } else { Stdio::null() })
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());

    let mut child = command.spawn().map_err(|err| err.to_string())?;

    if let Some(payload) = stdin_payload {
        if let Some(stdin) = child.stdin.as_mut() {
            stdin.write_all(payload.as_bytes()).map_err(|err| err.to_string())?;
        }
    }

    let output = child.wait_with_output().map_err(|err| err.to_string())?;
    Ok((
        output.status.code().unwrap_or(-1),
        String::from_utf8_lossy(&output.stdout).to_string(),
        String::from_utf8_lossy(&output.stderr).to_string(),
    ))
}

#[cfg(not(target_os = "windows"))]
fn run_windows_powershell(_script: &str, _stdin_payload: Option<&str>) -> Result<(i32, String, String), String> {
    Err("Windows native companion commands are only available on Windows hosts.".to_string())
}

fn parse_window_records(stdout: &str) -> Result<Vec<NativeWindowRecord>, String> {
    let trimmed = stdout.trim();
    if trimmed.is_empty() {
        return Ok(Vec::new());
    }

    let parsed: Value = serde_json::from_str(trimmed).map_err(|err| err.to_string())?;
    let rows = if let Some(array) = parsed.as_array() {
        array.clone()
    } else {
        vec![parsed]
    };

    let mut records: Vec<NativeWindowRecord> = Vec::new();
    for item in rows {
        let Some(object) = item.as_object() else {
            continue;
        };
        let pid = object
            .get("Id")
            .or_else(|| object.get("pid"))
            .and_then(Value::as_i64)
            .unwrap_or(0);
        let process = object
            .get("ProcessName")
            .or_else(|| object.get("process"))
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_string();
        let title = object
            .get("MainWindowTitle")
            .or_else(|| object.get("title"))
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_string();
        let window_handle = object
            .get("MainWindowHandle")
            .or_else(|| object.get("window_handle"))
            .and_then(Value::as_i64)
            .unwrap_or(0);

        if window_handle != 0 || !title.is_empty() {
            records.push(NativeWindowRecord {
                pid,
                process,
                title,
                window_handle,
            });
        }
    }

    Ok(records)
}

fn resolve_windows_app_launch(app_id: &str) -> Vec<String> {
    let normalized = app_id.trim().to_ascii_lowercase();
    match normalized.as_str() {
        "notepad" => vec!["notepad.exe".to_string()],
        "calculator" | "calc" => vec!["calc.exe".to_string()],
        "powershell" => vec!["powershell.exe".to_string()],
        "cmd" => vec!["cmd.exe".to_string()],
        "explorer" => vec!["explorer.exe".to_string()],
        "paint" => vec!["mspaint.exe".to_string()],
        "wordpad" => vec!["write.exe".to_string()],
        "chrome" => vec!["cmd".to_string(), "/C".to_string(), "start".to_string(), "".to_string(), "chrome".to_string()],
        "edge" => vec!["cmd".to_string(), "/C".to_string(), "start".to_string(), "".to_string(), "msedge".to_string()],
        "firefox" => vec!["cmd".to_string(), "/C".to_string(), "start".to_string(), "".to_string(), "firefox".to_string()],
        _ => vec![app_id.trim().to_string()],
    }
}

#[tauri::command]
fn desktop_companion_status() -> Value {
    build_windows_companion_status()
}

#[tauri::command]
fn desktop_companion_capabilities() -> Value {
    let capabilities = vec![
        CompanionCapabilityDescriptor {
            command: "desktop_companion_status".to_string(),
            implemented: true,
            released_by_default: false,
            minimum_trust_profile: "observe_only".to_string(),
            description: "Report implemented-vs-released companion state, package targets, and trust profile metadata.".to_string(),
        },
        CompanionCapabilityDescriptor {
            command: "desktop_companion_capabilities".to_string(),
            implemented: true,
            released_by_default: false,
            minimum_trust_profile: "observe_only".to_string(),
            description: "List native companion commands and the minimum trust profile required for each.".to_string(),
        },
        CompanionCapabilityDescriptor {
            command: "desktop_companion_launch_app".to_string(),
            implemented: true,
            released_by_default: false,
            minimum_trust_profile: "desktop_assist".to_string(),
            description: "Launch a Windows desktop application through the native companion path.".to_string(),
        },
        CompanionCapabilityDescriptor {
            command: "desktop_companion_list_windows".to_string(),
            implemented: true,
            released_by_default: false,
            minimum_trust_profile: "observe_only".to_string(),
            description: "Enumerate top-level windows using Windows-native process/window APIs.".to_string(),
        },
        CompanionCapabilityDescriptor {
            command: "desktop_companion_focus_window".to_string(),
            implemented: true,
            released_by_default: false,
            minimum_trust_profile: "desktop_assist".to_string(),
            description: "Focus a target window using title, process, or PID selectors instead of coordinates.".to_string(),
        },
        CompanionCapabilityDescriptor {
            command: "desktop_companion_window_bounds".to_string(),
            implemented: true,
            released_by_default: false,
            minimum_trust_profile: "observe_only".to_string(),
            description: "Read top-level window bounds using a native window handle.".to_string(),
        },
        CompanionCapabilityDescriptor {
            command: "desktop_companion_read_clipboard".to_string(),
            implemented: true,
            released_by_default: false,
            minimum_trust_profile: "observe_only".to_string(),
            description: "Read the Windows clipboard through the desktop companion layer.".to_string(),
        },
        CompanionCapabilityDescriptor {
            command: "desktop_companion_write_clipboard".to_string(),
            implemented: true,
            released_by_default: false,
            minimum_trust_profile: "desktop_assist".to_string(),
            description: "Write text to the Windows clipboard through the desktop companion layer.".to_string(),
        },
    ];

    json!({
        "ok": true,
        "release_channel": companion_release_channel(),
        "released_by_default": WINDOWS_COMPANION_RELEASED_BY_DEFAULT,
        "capabilities": capabilities,
    })
}

#[tauri::command]
fn desktop_companion_launch_app(app_id: String) -> Result<Value, String> {
    let trust_profile = ensure_windows_companion_capability("launch_app")?;
    let argv = resolve_windows_app_launch(&app_id);
    if argv.is_empty() {
        return Err("desktop_companion_launch_app requires a non-empty app identifier".to_string());
    }

    let mut command = Command::new(&argv[0]);
    if argv.len() > 1 {
        command.args(&argv[1..]);
    }
    let child = command.spawn().map_err(|err| err.to_string())?;

    Ok(json!({
        "ok": true,
        "action": "desktop_companion_launch_app",
        "trust_profile": trust_profile,
        "released_by_default": WINDOWS_COMPANION_RELEASED_BY_DEFAULT,
        "app_id": app_id,
        "argv": argv,
        "pid": child.id(),
    }))
}

#[tauri::command]
fn desktop_companion_list_windows(process: Option<String>, title: Option<String>) -> Result<Value, String> {
    let trust_profile = ensure_windows_companion_capability("list_windows")?;
    let process_filter = process.unwrap_or_default().trim().to_ascii_lowercase();
    let title_filter = title.unwrap_or_default().trim().to_ascii_lowercase();
    let script = r#"
$rows = Get-Process |
  Where-Object { $_.MainWindowHandle -ne 0 -and -not [string]::IsNullOrWhiteSpace($_.MainWindowTitle) } |
  Select-Object Id, ProcessName, MainWindowTitle, MainWindowHandle
$rows | ConvertTo-Json -Depth 3
"#;
    let (_exit_code, stdout, stderr) = run_windows_powershell(script, None)?;
    if !stderr.trim().is_empty() && stdout.trim().is_empty() {
        return Err(stderr.trim().to_string());
    }

    let mut windows = parse_window_records(&stdout)?;
    windows.retain(|row| {
        let process_matches = process_filter.is_empty() || row.process.to_ascii_lowercase().contains(&process_filter);
        let title_matches = title_filter.is_empty() || row.title.to_ascii_lowercase().contains(&title_filter);
        process_matches && title_matches
    });

    Ok(json!({
        "ok": true,
        "action": "desktop_companion_list_windows",
        "trust_profile": trust_profile,
        "released_by_default": WINDOWS_COMPANION_RELEASED_BY_DEFAULT,
        "count": windows.len(),
        "windows": windows,
    }))
}

#[tauri::command]
fn desktop_companion_focus_window(
    pid: Option<i64>,
    title: Option<String>,
    process_name: Option<String>,
) -> Result<Value, String> {
    let trust_profile = ensure_windows_companion_capability("focus_window")?;
    let pid_expr = pid.map(|value| value.to_string()).unwrap_or_else(|| "$null".to_string());
    let safe_title = ps_single_quote(title.unwrap_or_default().trim());
    let safe_process = ps_single_quote(process_name.unwrap_or_default().trim());
    let script = format!(
        r#"
Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class WindowActivator {{
  [DllImport("user32.dll")] public static extern bool ShowWindowAsync(IntPtr hWnd, int nCmdShow);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
}}
"@

$pid = {pid_expr}
$title = '{safe_title}'
$processName = '{safe_process}'
$target = $null
if ($pid) {{
  $target = Get-Process -Id $pid -ErrorAction SilentlyContinue
}}
if (-not $target -and $title) {{
  $target = Get-Process | Where-Object {{ $_.MainWindowHandle -ne 0 -and $_.MainWindowTitle -like "*$title*" }} | Select-Object -First 1
}}
if (-not $target -and $processName) {{
  $target = Get-Process -Name $processName -ErrorAction SilentlyContinue | Where-Object {{ $_.MainWindowHandle -ne 0 }} | Select-Object -First 1
}}
if (-not $target) {{
  throw 'window not found'
}}
[WindowActivator]::ShowWindowAsync([intptr]$target.MainWindowHandle, 9) | Out-Null
Start-Sleep -Milliseconds 120
$wshell = New-Object -ComObject WScript.Shell
[void]$wshell.AppActivate($target.Id)
[WindowActivator]::SetForegroundWindow([intptr]$target.MainWindowHandle) | Out-Null
[pscustomobject]@{{
  pid = $target.Id
  process = $target.ProcessName
  title = $target.MainWindowTitle
  window_handle = [int64]$target.MainWindowHandle
}} | ConvertTo-Json -Depth 3
"#
    );

    let (exit_code, stdout, stderr) = run_windows_powershell(&script, None)?;
    if exit_code != 0 {
        return Err(stderr.trim().to_string());
    }

    let parsed: Value = serde_json::from_str(stdout.trim()).map_err(|err| err.to_string())?;
    Ok(json!({
        "ok": true,
        "action": "desktop_companion_focus_window",
        "trust_profile": trust_profile,
        "released_by_default": WINDOWS_COMPANION_RELEASED_BY_DEFAULT,
        "window": parsed,
    }))
}

#[tauri::command]
fn desktop_companion_window_bounds(window_handle: i64) -> Result<Value, String> {
    let trust_profile = ensure_windows_companion_capability("window_bounds")?;
    if window_handle == 0 {
        return Err("desktop_companion_window_bounds requires a non-zero window_handle".to_string());
    }

    let script = format!(
        r#"
Add-Type @"
using System;
using System.Runtime.InteropServices;
public struct RECT {{ public int Left; public int Top; public int Right; public int Bottom; }}
public static class WindowRectReader {{
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT rect);
}}
"@
$rect = New-Object RECT
$ok = [WindowRectReader]::GetWindowRect([intptr]{window_handle}, [ref]$rect)
if (-not $ok) {{ throw 'GetWindowRect failed' }}
[pscustomobject]@{{
  left = $rect.Left
  top = $rect.Top
  right = $rect.Right
  bottom = $rect.Bottom
  width = ($rect.Right - $rect.Left)
  height = ($rect.Bottom - $rect.Top)
}} | ConvertTo-Json -Depth 3
"#
    );

    let (exit_code, stdout, stderr) = run_windows_powershell(&script, None)?;
    if exit_code != 0 {
        return Err(stderr.trim().to_string());
    }

    let parsed: Value = serde_json::from_str(stdout.trim()).map_err(|err| err.to_string())?;
    Ok(json!({
        "ok": true,
        "action": "desktop_companion_window_bounds",
        "trust_profile": trust_profile,
        "released_by_default": WINDOWS_COMPANION_RELEASED_BY_DEFAULT,
        "bounds": parsed,
    }))
}

#[tauri::command]
fn desktop_companion_read_clipboard() -> Result<Value, String> {
    let trust_profile = ensure_windows_companion_capability("read_clipboard")?;
    let script = "$value = Get-Clipboard -Raw; if ($null -eq $value) { '' } else { $value }";
    let (exit_code, stdout, stderr) = run_windows_powershell(script, None)?;
    if exit_code != 0 {
        return Err(stderr.trim().to_string());
    }

    Ok(json!({
        "ok": true,
        "action": "desktop_companion_read_clipboard",
        "trust_profile": trust_profile,
        "released_by_default": WINDOWS_COMPANION_RELEASED_BY_DEFAULT,
        "text": stdout,
        "bytes": stdout.as_bytes().len(),
    }))
}

#[tauri::command]
fn desktop_companion_write_clipboard(text: String) -> Result<Value, String> {
    let trust_profile = ensure_windows_companion_capability("write_clipboard")?;
    let script = "$content = [Console]::In.ReadToEnd(); Set-Clipboard -Value $content";
    let (exit_code, _stdout, stderr) = run_windows_powershell(script, Some(&text))?;
    if exit_code != 0 {
        return Err(stderr.trim().to_string());
    }

    Ok(json!({
        "ok": true,
        "action": "desktop_companion_write_clipboard",
        "trust_profile": trust_profile,
        "released_by_default": WINDOWS_COMPANION_RELEASED_BY_DEFAULT,
        "bytes": text.as_bytes().len(),
    }))
}

fn default_ui_url() -> String {
    std::env::var("OPENFIST_DESKTOP_UI_URL")
        .ok()
        .filter(|value| !value.trim().is_empty())
        .unwrap_or_else(|| "http://localhost:8080".to_string())
}

fn extract_ui_url_from_deep_link(raw: &str) -> Option<String> {
    let trimmed = raw.trim_matches('"').trim();
    if !trimmed.to_ascii_lowercase().starts_with("openfist://") {
        return None;
    }

    let parsed = Url::parse(trimmed).ok()?;
    if parsed.scheme() != "openfist" {
        return None;
    }

    let host = parsed.host_str().unwrap_or_default().to_ascii_lowercase();
    let path = parsed.path().trim_matches('/').to_ascii_lowercase();
    if host != "launch" && path != "launch" {
        return Some(default_ui_url());
    }

    let mut ui_target: Option<String> = None;
    for (key, value) in parsed.query_pairs() {
        if key == "ui" {
            ui_target = Some(value.into_owned());
            break;
        }
    }

    ui_target.or_else(|| Some(default_ui_url()))
}

fn extract_ui_url_from_args(args: &[String]) -> Option<String> {
    for arg in args {
        if let Some(url) = extract_ui_url_from_deep_link(arg) {
            return Some(url);
        }
    }
    None
}

fn notify(app: &AppHandle, title: &str, body: &str) {
    let _ = app
        .notification()
        .builder()
        .title(title)
        .body(body)
        .show();
}

fn focus_main_window(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
        let _ = window.unminimize();
        let _ = window.set_focus();
    }
}

fn navigate_main_window(app: &AppHandle, ui_url: &str) {
    if let Some(window) = app.get_webview_window("main") {
        if let Ok(json_url) = serde_json::to_string(ui_url) {
            let js = format!("window.location.replace({json_url});");
            let _ = window.eval(&js);
        }
    }
}

fn is_openfist_root(path: &Path) -> bool {
    path.join("docker-compose.yml").is_file() && path.join("scripts").is_dir()
}

fn find_openfist_root() -> Option<PathBuf> {
    if let Ok(override_dir) = std::env::var("OPENFIST_PROJECT_DIR") {
        let path = PathBuf::from(override_dir);
        if is_openfist_root(&path) {
            return Some(path);
        }
    }

    if let Ok(current_dir) = std::env::current_dir() {
        for candidate in current_dir.ancestors() {
            if is_openfist_root(candidate) {
                return Some(candidate.to_path_buf());
            }
        }
    }

    if let Ok(exe_path) = std::env::current_exe() {
        for candidate in exe_path.ancestors() {
            if is_openfist_root(candidate) {
                return Some(candidate.to_path_buf());
            }
        }
    }

    None
}

fn run_stack_script(start: bool) -> ScriptResult {
    let action = if start { "start_stack" } else { "stop_stack" };
    let Some(root_dir) = find_openfist_root() else {
        return ScriptResult::error(
            action,
            "Could not locate Open Fist project root (docker-compose.yml + scripts). Set OPENFIST_PROJECT_DIR.",
        );
    };

    #[cfg(target_os = "windows")]
    let (command_name, args): (&str, Vec<String>) = {
        let script = if start {
            "scripts\\start-stack.ps1"
        } else {
            "scripts\\stop-stack.ps1"
        };
        (
            "powershell",
            vec![
                "-NoProfile".into(),
                "-ExecutionPolicy".into(),
                "Bypass".into(),
                "-File".into(),
                script.into(),
            ],
        )
    };

    #[cfg(not(target_os = "windows"))]
    let (command_name, args): (&str, Vec<String>) = {
        let script = if start {
            "./scripts/start-stack.sh"
        } else {
            "./scripts/stop-stack.sh"
        };
        ("bash", vec![script.into()])
    };

    let output = Command::new(command_name)
        .args(args.clone())
        .current_dir(&root_dir)
        .output();

    match output {
        Ok(output) => ScriptResult {
            ok: output.status.success(),
            action: action.to_string(),
            command: format!("{} {}", command_name, args.join(" ")),
            working_dir: root_dir.display().to_string(),
            exit_code: output.status.code().unwrap_or(-1),
            stdout: String::from_utf8_lossy(&output.stdout).to_string(),
            stderr: String::from_utf8_lossy(&output.stderr).to_string(),
            error: None,
        },
        Err(err) => ScriptResult {
            ok: false,
            action: action.to_string(),
            command: format!("{} {}", command_name, args.join(" ")),
            working_dir: root_dir.display().to_string(),
            exit_code: -1,
            stdout: String::new(),
            stderr: String::new(),
            error: Some(err.to_string()),
        },
    }
}

fn run_stack_script_with_notification(app: AppHandle, start: bool) {
    std::thread::spawn(move || {
        let result = run_stack_script(start);
        let verb = if start { "start" } else { "stop" };
        if result.ok {
            notify(
                &app,
                "Open Fist Desktop",
                &format!("Stack {verb} command finished successfully."),
            );
        } else {
            let err = result
                .error
                .as_deref()
                .unwrap_or("See logs for details.");
            notify(
                &app,
                "Open Fist Desktop",
                &format!("Stack {verb} command failed: {err}"),
            );
        }
    });
}

#[tauri::command]
fn start_stack_cmd() -> ScriptResult {
    run_stack_script(true)
}

#[tauri::command]
fn stop_stack_cmd() -> ScriptResult {
    run_stack_script(false)
}

#[tauri::command]
fn send_native_notification(app: AppHandle, title: String, body: String) -> Result<(), String> {
    let _trust_profile = ensure_windows_companion_capability("notify")?;
    app.notification()
        .builder()
        .title(title)
        .body(body)
        .show()
        .map_err(|err| err.to_string())
}

fn setup_tray(app: &AppHandle) -> tauri::Result<()> {
    let menu = MenuBuilder::new(app)
        .text("open", "Open Open Fist")
        .separator()
        .text("start_stack", "Start Stack")
        .text("stop_stack", "Stop Stack")
        .separator()
        .text("quit", "Quit")
        .build()?;

    TrayIconBuilder::new()
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_menu_event(|app, event| match event.id().as_ref() {
            "open" => {
                focus_main_window(app);
            }
            "start_stack" => {
                run_stack_script_with_notification(app.clone(), true);
            }
            "stop_stack" => {
                run_stack_script_with_notification(app.clone(), false);
            }
            "quit" => {
                app.exit(0);
            }
            _ => {}
        })
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                focus_main_window(tray.app_handle());
            }
        })
        .build(app)?;

    Ok(())
}

fn main() {
    let initial_args: Vec<String> = std::env::args().collect();

    tauri::Builder::default()
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .plugin(tauri_plugin_deep_link::init())
        .plugin(tauri_plugin_single_instance::init(|app, args, _cwd| {
            if let Some(ui_url) = extract_ui_url_from_args(&args) {
                navigate_main_window(app, &ui_url);
            }
            focus_main_window(app);
        }))
        .invoke_handler(tauri::generate_handler![
            start_stack_cmd,
            stop_stack_cmd,
            send_native_notification,
            desktop_companion_status,
            desktop_companion_capabilities,
            desktop_companion_launch_app,
            desktop_companion_list_windows,
            desktop_companion_focus_window,
            desktop_companion_window_bounds,
            desktop_companion_read_clipboard,
            desktop_companion_write_clipboard
        ])
        .setup(move |app| {
            setup_tray(&app.handle())?;

            if let Some(ui_url) = extract_ui_url_from_args(&initial_args) {
                navigate_main_window(&app.handle(), &ui_url);
            }

            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("error while running Open Fist Desktop");
}