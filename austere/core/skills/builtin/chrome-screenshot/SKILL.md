---
name: chrome-screenshot
description: Capture and visually verify local HTML or a local development server with installed Google Chrome. Use for headless screenshots, frontend visual checks, or Chrome screenshot commands that hang after writing an image.
---

# Local Chrome screenshots

Use `scripts/screenshot.py` through the available execution tool, with the real script path and Python interpreter listed by the skill loader. The script uses Python Playwright and installed Google Chrome; it does not import Austere, download a browser, connect to daily Chrome, or reuse its login profile. Resource URIs are for reading, not execution. If no execution tool is available, report the missing capability.

## Prepare

1. Read `--help` once. Use an existing local file, local `file://` URL, or loopback HTTP(S) service (`localhost`, `127.0.0.1`, `::1`). This is an input scope, not network isolation: pages may fetch remote resources or redirect. Do not use this workflow for authenticated browsing or remote entry URLs.
2. Check whether the loader's Python can import `playwright.async_api`. If missing, obtain permission to install the optional `browser` extra into that environment. In this source checkout use `uv sync --extra browser`; for an installed distribution use its package manager's extra/injection mechanism for `austere[browser]`, preserving its current version. Do not blindly install into system Python, upgrade Austere, or use an unrelated interpreter. Do not run `playwright install` or install/replace Chrome automatically. If Chrome is absent, report that prerequisite.
3. On macOS with an outer Seatbelt execution sandbox, request the single command's `sandbox=false` approval. The known nested-sandbox failure is not fixed by redirecting the profile or adding writable directories. Do not repeat the failed launch first, change global sandbox settings, or add `--no-sandbox`. The script explicitly enables Chrome's own sandbox. Other environments retain their normal policy; do not assume they need host execution.
4. For a development server, confirm it is listening and serving the intended app. Manage its lifecycle separately with the existing execution tools. Choose a new PNG output path in an existing workspace directory; the script refuses to overwrite existing output.

## Capture

Call the loader's interpreter and script with quoted real paths, for example:

```text
<python> <script> ./page.html --output ./screenshot.png --width 1440 --height 1000
<python> <script> http://127.0.0.1:3000 --output ./screenshot.png --wait-selector "[data-ready]"
```

`--timeout` defaults to 30 seconds for startup, navigation, readiness and capture together. Cleanup has a separate 10-second budget. Give the outer execution tool at least `--timeout + 15` seconds (45 by default); do not rely on its hard kill for normal cleanup.

The script creates an isolated browser/context, waits for page `load`, an optional visible selector, fonts and two rendering frames, then captures the viewport at device scale 1. It does not wait for `networkidle`. Supply a meaningful `--wait-selector` for app-specific asynchronous readiness; load alone does not mean all business data is ready.

Screenshots use Playwright's `animations="disabled"`: finite animations finish, and infinite animations temporarily return to their initial state. This is a static inspection, not evidence of motion correctness. Full-page scrolling, interaction automation and login-state reuse are outside this skill's scope.

## Inspect and finish

- Read the JSON result. Exit 0 requires both a written screenshot and normal cleanup. `image_written` and `cleanup_ok` are independent: an image can exist even when cleanup fails. Report the failed `stage`, do not treat an existing PNG as overall success or rerun blindly over it.
- Open the returned PNG with `read_file` and inspect the intended text, layout, clipping and missing/transparent regions. If vision is unavailable, say that visual verification was not performed; file metadata or a valid PNG signature is insufficient.
- The script explicitly closes its context, browser and driver on success, exceptions, work timeout and a handled interrupt. Cleanup errors remain failures; SIGKILL or a host crash cannot guarantee cleanup. Never terminate all Chrome processes to clean up one task.
- Report the output path, visual findings and any cleanup/verification limitation. Preserve requested screenshots; remove only scratch artifacts you created.

The real-browser baseline is macOS arm64, Google Chrome 154.0.8037.95 and Playwright 1.63.0, with daily Chrome running. Other platform/version combinations need validation. A temporary profile does not prevent Chrome from accessing shared Crashpad/updater state; do not promise rollback of that state.
