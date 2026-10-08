---
name: chrome-screenshot
description: Capture and visually verify local HTML or a local development server with Playwright-managed Chromium. Use for headless screenshots, frontend visual checks, or browser screenshot commands that hang after writing an image.
---

# Local Chromium screenshots

Use `scripts/screenshot.py` through the available execution tool, with the real script path and Python interpreter listed by the skill loader. The script uses Python Playwright and its matching Chromium with `channel="chromium"` (new headless mode), not system Google Chrome or the separate headless shell. It does not import Austere, download a browser, connect to daily Chrome, or reuse its login profile. Resource URIs are for reading, not execution. If no execution tool is available, report the missing capability.

## Persistent browser cache

Before starting any Playwright manager, select one persistent absolute browser-cache path. Preserve an explicitly configured absolute `PLAYWRIGHT_BROWSERS_PATH`; if it is relative or the special value `0`, ask for a persistent absolute directory instead of silently changing its meaning. Without that setting, use the user's real home and these defaults:

| Platform | Default browser cache |
|---|---|
| Linux | `$HOME/.cache/ms-playwright` |
| macOS | `$HOME/Library/Caches/ms-playwright` |
| Windows | `%LOCALAPPDATA%/ms-playwright`, or the user's home plus `AppData/Local/ms-playwright` if unset |

Resolve the chosen path once and substitute it for `<absolute-cache>` below. Do not derive it from `XDG_CACHE_HOME`, `TMPDIR`, or an execution runtime directory: Linux sandbox commands redirect caches into a different temporary directory on each call and delete it afterward. Put the same `PLAYWRIGHT_BROWSERS_PATH` explicitly in each command for checking, installing and capturing; an `export` in a previous tool call does not persist. Do not create directories during the read-only check. Examples below use POSIX shell syntax; on Windows set the variable and execute Python in the same shell invocation. Do not migrate or remove existing caches.

## Prepare

1. Read `--help` once. Use an existing local file, local `file://` URL, or loopback HTTP(S) service (`localhost`, `127.0.0.1`, `::1`). This is an input scope, not network isolation: pages may fetch remote resources or redirect. Do not use this workflow for authenticated browsing or remote entry URLs.
2. Check whether the loader's Python can import `playwright.async_api`. Playwright is a required Austere dependency. If missing, obtain permission to restore dependencies in that environment: use `uv sync` in this source checkout, or the installed distribution's package manager, preserving its current version. Do not blindly install into system Python, upgrade Austere, or use an unrelated interpreter.
3. Check the matching browser using the command below and the selected cache. It starts and closes the Playwright driver, not a browser. An older cached revision is not sufficient, and file existence does not prove launch will succeed.
4. If the matching browser is missing, follow **Install when missing** below. If present, proceed to capture without running an installer or package-manager check on every use; file existence alone does not prove launchability. For an actual Linux missing-library launch error, follow **Manual Linux dependency repair**. The screenshot script never installs anything.
5. On macOS with an outer Seatbelt execution sandbox, request the capture command's `sandbox=false` approval. The known nested-sandbox failure is not fixed by redirecting the profile or adding writable directories. Do not repeat the failed launch first, change global sandbox settings, or add `--no-sandbox`. The script explicitly enables Chromium's own sandbox. Other environments retain their normal policy; do not assume they need host execution.
6. For a development server, confirm it is listening and serving the intended app. Manage its lifecycle separately with the existing execution tools. Choose a new PNG output path in an existing workspace directory; the script refuses to overwrite existing output.

Check with the loader's interpreter:

```bash
PLAYWRIGHT_BROWSERS_PATH="<absolute-cache>" "<python>" -c '
import json
from pathlib import Path
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    executable = Path(p.chromium.executable_path)
    print(json.dumps({"executable": str(executable), "installed": executable.is_file()}))
'
```

## Install when missing

On Linux, macOS and Windows, obtain approval for browser download only. Use the execution tool's approval flow for the concrete command instead of a redundant confirmation question followed by the same tool approval. Do not include system dependency installation in this action:

```bash
PLAYWRIGHT_BROWSERS_PATH="<absolute-cache>" "<python>" -m playwright install chromium --no-shell --no-remove
```

This is also the manual browser preinstall command; Playwright upgrades may require it again. `--no-shell` skips the unused headless shell; `--no-remove` preserves existing caches. Recheck the selected cache after installation, then attempt the screenshot. Do not require system-package preparation on every Linux host before trying capture. If approval is denied or installation fails, stop and report the blocker without fallback or blind retries.

A user cache outside the sandbox's writable roots needs a `sandbox=false` write approval. Keep the same explicit cache path; do not first write to a known read-only location or use a temporary cache. Do not run browser downloads or Chromium as root. Browser download approval does not authorize system changes or host execution for subsequent captures.

## Manual Linux dependency repair

When the browser exists but the original launch error explicitly identifies missing Linux system libraries (for example `libatk-1.0.so.0`), read `/etc/os-release`, check the architecture and confirm support for the installed Playwright version against its [system requirements](https://playwright.dev/python/docs/intro#system-requirements). Do not infer support from the presence of apt or Playwright's fallback warning on unknown/derivative distributions. If support is unconfirmed, report the platform limitation and ask the user/administrator to prepare a supported environment rather than guessing package names.

System dependency installation is user-run only. Do not use tools to run `install-deps`, `--with-deps`, sudo/su or system-package installation, even with passwordless sudo or root access. Do not probe elevation, request system-install approval, background the installer, or extend timeouts to work around this boundary. Do not ask for passwords or change sudo configuration.

Report the missing library and that no successful screenshot is available. Print this manual command for the user; do not execute it:

```bash
PLAYWRIGHT_BROWSERS_PATH="<absolute-cache>" "<python>" -m playwright install-deps chromium
```

Substitute and shell-quote the real loader Python and selected persistent absolute cache on the target Linux host; the user-facing command must have no placeholders or paths from a different host. Explain that it may install/update system packages and need administrator privileges. Ask the user to run it in their own Linux terminal and handle any password there, not in chat or the Austere input box. Do not download Chromium again.

Ask the user to reply when installation is finished, then end the turn and wait for the user's completion confirmation. Permission to install is not confirmation of completion. Do not poll or schedule reminders while waiting. If a previous installation is known to be hanging, ask the user to confirm that it has exited before starting another; do not assume Esc terminated all descendants, broadly kill processes, or delete package-manager locks.

After the user confirms completion and `cleanup_ok=true` for the failed attempt, continue the original screenshot task. Reuse the input, cache and capture options, respect the no-overwrite rule, then open and inspect the PNG. Confirmation alone does not prove repair: verify the actual capture result. If cleanup failed, report that state before attempting another capture. If installation or the next capture fails, diagnose the new error without taking over system installation. Do not reinstall in a loop or treat sandbox restrictions as missing libraries. Unknown launch errors need diagnosis, not speculative installation. The helper itself neither installs nor retries.

## Linux configuration isolation

On Linux only, the helper gives Chromium and its children a fresh temporary `XDG_CONFIG_HOME` through the browser launch environment, even when the caller explicitly set that variable. The directory follows the system temporary-directory selection (`TMPDIR`), is private to this capture, and is removed after browser/driver cleanup. No manual XDG override is needed. This avoids Crashpad startup failures such as `chrome_crashpad_handler: --database is required` when the default configuration directory is read-only; the error alone does not prove missing system libraries.

The parent environment, original configuration directory, global shell policy, and macOS/Windows behavior remain unchanged. `HOME`, `XDG_CACHE_HOME`, `XDG_DATA_HOME` and the persistent `PLAYWRIGHT_BROWSERS_PATH` are not redirected by this helper. Temporary configuration is separate from the persistent browser installation; never use it for browser downloads.

## Capture

Call the loader's interpreter and script with quoted real paths and the same cache. Download approval does not authorize host execution for subsequent captures; apply the platform's normal policy separately.

```bash
PLAYWRIGHT_BROWSERS_PATH="<absolute-cache>" "<python>" "<script>" ./page.html --output ./screenshot.png --width 1440 --height 1000
PLAYWRIGHT_BROWSERS_PATH="<absolute-cache>" "<python>" "<script>" http://127.0.0.1:3000 --output ./screenshot.png --wait-selector "[data-ready]"
```

`--timeout` defaults to 30 seconds for startup, navigation, readiness and capture together. Cleanup has a separate 10-second budget. Give the outer execution tool at least `--timeout + 15` seconds (45 by default); do not rely on its hard kill for normal cleanup.

The script creates an isolated browser/context, waits for page `load`, an optional visible selector, fonts and two rendering frames, then captures the viewport at device scale 1. It does not wait for `networkidle`. Supply a meaningful `--wait-selector` for app-specific asynchronous readiness; load alone does not mean all business data is ready.

Screenshots use Playwright's `animations="disabled"`: finite animations finish, and infinite animations temporarily return to their initial state. This is a static inspection, not evidence of motion correctness. Full-page scrolling, interaction automation and login-state reuse are outside this skill's scope.

## Inspect and finish

- Read the JSON result. Exit 0 requires both a written screenshot and normal cleanup. `image_written` and `cleanup_ok` are independent: an image can exist even when cleanup fails. Report the failed `stage`, do not treat an existing PNG as overall success or rerun blindly over it. For `launch` failures, inspect the original error: missing browser files, system libraries and sandbox restrictions need different remedies; do not treat every launch failure as a reason to download again. The compatibility field `chrome_version` reports the managed browser's version.
- Open the returned PNG with `read_file` and inspect the intended text, layout, clipping and missing/transparent regions. If vision is unavailable, say that visual verification was not performed; file metadata or a valid PNG signature is insufficient.
- The script explicitly closes its context, browser and driver, then removes its Linux configuration directory on success, exceptions, work timeout and a handled interrupt. Directory cleanup shares the 10-second cleanup budget; deletion errors or timeouts also set `cleanup_ok=false`. A timed-out deletion can continue in a worker thread and delay interpreter shutdown; do not claim it has stopped. Cleanup errors remain failures; SIGKILL or a host crash cannot guarantee cleanup. Never terminate all Chrome/Chromium processes to clean up one task.
- Report the output path, visual findings and any cleanup/verification limitation. Preserve requested screenshots; remove only scratch artifacts you created.

Real-browser tests require explicit opt-in (`AUSTERE_TEST_CHROME=1`) and an absolute `PLAYWRIGHT_BROWSERS_PATH` pointing to a prepared browser. macOS covers process/profile cleanup; Linux covers read-only HOME with temporary XDG configuration and success/timeout cleanup, requiring an OS sandbox backend. The Linux regression is not the full macOS process/profile baseline; Windows still needs real-platform validation. The former system-Chrome baseline does not validate this managed-browser workflow. A temporary profile is not a guarantee of zero shared browser state changes; do not promise rollback of that state.
