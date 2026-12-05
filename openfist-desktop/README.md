# Open Fist Desktop (Tauri Shell)

This is a thin, cross-platform desktop shell for Open Fist.

## Design goal

- Keep **one web stack** (`openfist-service`) as the source of truth.
- Keep desktop code minimal and focused on native capabilities only:
  - window + tray
  - deep-link launch (`openfist://launch?ui=...`)
  - desktop notifications
  - optional stack start/stop hooks

Most Open Fist feature updates should only touch the web/service layer.

## What is implemented

- Loads Open Fist UI from `http://localhost:8080` by default.
- Registers deep link scheme `openfist://`.
- Handles single-instance focus + deep-link navigation to supplied `ui` URL.
- System tray menu:
  - Open Open Fist
  - Start Stack
  - Stop Stack
  - Quit
- Native commands exposed to web UI (when running inside Tauri):
  - `start_stack_cmd`
  - `stop_stack_cmd`
  - `send_native_notification`
  - `desktop_companion_status`
  - `desktop_companion_capabilities`
  - `desktop_companion_launch_app`
  - `desktop_companion_list_windows`
  - `desktop_companion_focus_window`
  - `desktop_companion_window_bounds`
  - `desktop_companion_read_clipboard`
  - `desktop_companion_write_clipboard`

## Implemented vs released

The packaged Windows companion layer is now **implemented** in this Tauri shell.

Implemented here:

- native window enumeration/focus/bounds through PowerShell + Win32 interop
- native clipboard read/write helpers
- trust-profile gating through `OPENFIST_WINDOWS_COMPANION_TRUST_PROFILE`
- packaged delivery through existing installer/release pipeline

Not released by default yet:

- this companion is **not** the default service-side host adapter
- Open Fist still defaults to the enhanced Python host-control agent unless operators explicitly adopt the Tauri companion path

This keeps the release boundary explicit while still shipping the Windows companion implementation in original Open Fist code.

## Prerequisites

- Node.js (for Tauri CLI wrapper)
- Rust toolchain (`rustup`, `cargo`)
- Platform build deps required by Tauri:
  - Windows: Visual Studio C++ Build Tools + WebView2 runtime
  - macOS: Xcode command line tools
  - Linux: WebKitGTK + build essentials (distro-specific)

## Local development

From repository root:

```bash
cd openfist/openfist-desktop
npm install
npm run dev
```

> Keep Open Fist stack running (`http://localhost:8080`) while developing desktop shell.

## Build installers

```bash
cd openfist/openfist-desktop
npm run build
```

Artifacts are generated under `src-tauri/target/release/bundle/...`.

## Environment variables used by shell/backend integration

- `OPENFIST_DESKTOP_PROTOCOL` (default `openfist`)
- `OPENFIST_DESKTOP_UI_URL` (default `http://localhost:8080`)
- `OPENFIST_DESKTOP_DOWNLOAD_URL` (optional fixed installer/release URL)
- `OPENFIST_DESKTOP_INSTALL_HELP_URL` (fallback page route/url, default `/desktop-install`)
- `OPENFIST_DESKTOP_RELEASE_REPO` (default `openfist-ai/openfist`)
- `OPENFIST_DESKTOP_RELEASE_TAG` (default `latest`)
- `OPENFIST_DESKTOP_GITHUB_TOKEN` (optional, for private repos/rate limits)
- `OPENFIST_PROJECT_DIR` (optional desktop shell override for start/stop scripts)
- `OPENFIST_WINDOWS_COMPANION_TRUST_PROFILE` (default `desktop_assist`)

## Packaging and delivery flow (production)

Recommended user delivery is release-based (not local source build):

1. CI builds Windows/macOS/Linux installers.
2. On tag pushes, CI publishes artifacts to GitHub Releases.
3. Web UI one-click button uses backend delivery endpoints:
   - `/api/desktop-shell-info`
   - `/desktop-download` (OS-aware redirect)
   - `/desktop-install` (human fallback page)

This gives users: **open app if installed, otherwise get installer automatically**.

For Windows companion rollout, packaged installers are now also the delivery vehicle for the native companion command surface. That means Phase 6 packaging is implemented, but service orchestration can still keep the Python path as the released default until the companion channel is promoted.

## Update strategy (low-maintenance wrapper)

1. Ship web features through existing Open Fist service/UI.
2. Update desktop shell only when native behavior changes (tray, deep links, notifications, installer/runtime).
3. Use installer auto-update feed later (updater plugin is scaffolded; currently disabled by default in config).

Because updater signing is not configured yet, `bundle.createUpdaterArtifacts` stays disabled for normal CI/local builds. Re-enable it only after adding a real updater `pubkey` in Tauri config and the matching signing secrets in CI.
