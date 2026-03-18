# RFID Capture App (Proxmark3 + Chameleon Ultra)

Read-only card capture automation with a lightweight local web GUI.

This repository is designed for authorized lab testing and validation workflows where you need to:
- capture/inspect a MIFARE Classic card via Proxmark3,
- optionally program a Chameleon Ultra emulation slot from the captured dump,
- save reproducible artifacts and logs for review/audit.

## Safety And Scope

Use this project only for systems/cards you are explicitly authorized to test.

This codebase is intended for defensive security validation, device interoperability testing, and internal lab workflows.

## What This App Does

Two user-facing modes are available in the GUI:

1. `Capture Only`
- Detect card on Proxmark3.
- Run `hf mf autopwn` key recovery + full read.
- Save dump/key/json outputs.
- Save decoded logs (`hf mf view`, `hf mf mad`).

2. `Capture + Chameleon`
- Does everything above.
- Then runs an interactive Chameleon CLI sequence in a real TTY to load and configure emulator data.

## Repository Layout

- `pm3_capture_gui.py`: Local web UI + API server + orchestration state machine.
- `pm3_capture_backend.py`: Device/tool discovery, install helpers, capture logic, optional Chameleon programming.
- `test_pm3_capture_web_gui.py`: Unit tests for web API/state behavior.
- `run_pm3_capture_gui.command`: macOS launcher script.
- `proxmark3-cli`: Wrapper entrypoint for Proxmark client.
- `chameleon-cli`: Wrapper entrypoint for Chameleon CLI Python entrypoint.
- `card copies/`: Generated run artifacts.
- `tools/`: Local Proxmark3 and ChameleonUltra checkouts used by the installer.
- `tool_paths.json`: Persisted local tool path overrides (generated).
- `PM3_CAPTURE_README.md`: Legacy short guide (superseded by this README).
- `docs/screenshots/`: README screenshot assets.
- `.github/`: Public collaboration templates (issues + pull requests).

## Architecture Overview

```mermaid
flowchart TD
  A[Browser UI] -->|poll/status + actions| B[pm3_capture_gui.py HTTP server]
  B --> C[AppState]
  C --> D[pm3_capture_backend.run_capture]
  C --> E[pm3_capture_backend.install_missing_tools]
  D --> F[Proxmark3 CLI]
  D --> G[Chameleon CLI in TTY]
  D --> H["card copies/capture-*/ artifacts"]
  C --> I[tool_paths.json]
```

## Screenshots

### Main Dashboard

![Main dashboard](docs/screenshots/dashboard.png)

### Tool Setup Prompt

![Tool setup prompt](docs/screenshots/setup-required.png)

## Quick Start

### 1) Launch GUI

From terminal:

```bash
cd <repo-root>
/usr/bin/python3 ./pm3_capture_gui.py
```

Or double-click:

```bash
run_pm3_capture_gui.command
```

Open:

- [http://127.0.0.1:8765/](http://127.0.0.1:8765/)

### 2) If Tools Are Missing

The GUI automatically shows a setup card with two choices:

- `Use These Paths`: provide existing executable paths.
- `I don't have them, install latest`: run built-in installer.

### 3) Start Capture

- `Capture Only` for dump + analysis only.
- `Capture + Chameleon` for dump + Chameleon programming sequence.

## Tool Discovery Behavior

Tool discovery is centralized in `discover_tool_paths()` and checks in this order:

1. `tool_paths.json` overrides (set by GUI).
2. Environment variables:
- `PM3_CLIENT_PATH`
- `PM3_FLASH_ALL_PATH`
- `CHAMELEON_CLI_PATH`
3. Local wrapper paths in repo:
- `./proxmark3-cli`
- `./tools/proxmark3/pm3-flash-all`
- `./chameleon-cli`
4. Common/system locations and PATH (`/opt/homebrew/bin/...`, `proxmark3`, etc).

Required tools by mode:

- `Capture Only`: `proxmark_cli` and `pm3_flash_all`.
- `Capture + Chameleon`: above + `chameleon_cli`.

## Built-In Installer Behavior

Installer entrypoint: `install_missing_tools()`.

### Proxmark path

Attempts:

1. Homebrew install (`brew install proxmark3`) if `brew` exists.
2. Repo clone/update (`RfidResearchGroup/proxmark3`) into `tools/proxmark3`.
3. Build via `make -j4`.
4. Writes/updates local `proxmark3-cli` wrapper.

### Chameleon path

Attempts:

1. Repo clone/update (`RfidResearchGroup/ChameleonUltra`) into `tools/ChameleonUltra`.
2. Create Python venv at `tools/ChameleonUltra/software/.venv`.
3. Install dependencies from `script/requirements.txt`.
4. Writes/updates local `chameleon-cli` wrapper.

## End-To-End Capture Flow

`run_capture()` stages:

1. `Checking Proxmark connection`.
2. `Validating firmware/client compatibility`.
3. Optional firmware flash if mismatch detected.
4. `Detecting card` (`hf search`, retries).
5. `Running key recovery + full read (autopwn)`.
6. Parse and copy generated dump/key/json outputs.
7. Update known-key cache for faster future runs.
8. `Decoding dump details` (`hf mf view`, `hf mf mad`).
9. Optional `Programming Chameleon Ultra` TTY sequence.
10. Write `capture_report.json` and finish.

## Output Artifacts

Each run creates:

- `card copies/capture-YYYYMMDD-HHMMSS/`

Typical files:

- `hf-mf-<UID>-dump-<suffix>.bin`
- `hf-mf-<UID>-dump-<suffix>.json`
- `hf-mf-<UID>-key-<suffix>.bin`
- `decoded_view.txt`
- `decoded_mad.txt`
- `chameleon_programming.log` (if Chameleon mode)
- `capture_report.json`

Shared cache:

- `card copies/known_keys_cache.txt`

### `capture_report.json` contents

The report includes:

- status and timestamp,
- serial port and UID,
- card size/suffix,
- output file paths,
- recovered key count + key cache path,
- Chameleon request metadata (requested slot/nick, anti-collision payload, success flag).

## GUI API (for maintainers)

Base server is implemented in `pm3_capture_gui.py`.

### `GET /api/status`

Returns:

- run state (`running`, `status`, `progress`),
- connection summary,
- last run/report paths,
- recent logs,
- tool discovery and setup state.

### `POST /api/start`

Body:

```json
{
  "suffix": "auto",
  "keys": "A0A1A2A3A4A5,FFFFFFFFFFFF",
  "mode": "capture_only"
}
```

`mode` values:

- `capture_only`
- `capture_and_chameleon`

### `POST /api/tools/config`

Body:

```json
{
  "proxmark_cli": "/abs/path/to/proxmark3",
  "pm3_flash_all": "/abs/path/to/pm3-flash-all",
  "chameleon_cli": "/abs/path/to/chameleon-cli"
}
```

Notes:

- only non-empty values are applied,
- values must point to executable files,
- paths are persisted in `tool_paths.json`.

### `POST /api/tools/install`

Body:

```json
{
  "include_chameleon": true
}
```

Runs installer in a background thread and streams progress into logs.

### `POST /api/open-last`

Opens last run directory in Finder (`open <dir>` on macOS).

## Backend CLI Usage

You can run backend capture without the web UI:

```bash
cd <repo-root>
/usr/bin/python3 ./pm3_capture_backend.py --suffix manual
```

Useful flags:

- `--chameleon`
- `--chameleon-slot 8`
- `--chameleon-nick testcard`
- `--key <12-hex>` (repeatable)
- `--pm3-client <path>`
- `--pm3-flash-all <path>`
- `--chameleon-cli <path>`
- `--install-missing-tools`

## Testing

Run unit tests:

```bash
cd <repo-root>
/usr/bin/python3 -m unittest -v test_pm3_capture_web_gui.py
```

Current test coverage focuses on:

- status and homepage rendering,
- mode routing,
- running-state guard rails,
- output open endpoint,
- tool config/install endpoints,
- partial path update behavior.

## Troubleshooting

### GUI says tools are missing

- Use setup panel to provide executable paths.
- Or run installer from setup panel.
- Confirm wrappers are executable:

```bash
ls -l proxmark3-cli chameleon-cli
```

### Proxmark not detected

- Check USB cable and device power.
- Verify `pm3-flash-all --list` output.
- Re-run with only one PM3 connected if multiple serial adapters exist.

### Capture fails at autopwn

- Ensure card is seated on antenna.
- Add known keys in GUI field to speed and stabilize recovery.
- Check `decoded_*` and `capture_report.json` for context.

### Chameleon step fails verification

- Inspect `chameleon_programming.log` in run folder.
- Check CLI/firmware compatibility and reconnect device.

## Maintainability Notes For Future Engineers/Agents

1. Keep orchestration split:
- GUI (`pm3_capture_gui.py`) manages user state and API.
- Backend (`pm3_capture_backend.py`) owns hardware/tool logic.

2. Prefer extending backend events rather than adding GUI-side shell commands.

3. When adding new run steps:
- emit explicit stage/log/error events,
- include results in `capture_report.json`,
- add/extend tests for API state transitions.

4. Keep non-interactive paths deterministic:
- avoid hidden mutable globals,
- persist explicit config in `tool_paths.json`.

5. If changing Chameleon automation, preserve TTY prompt-aware behavior (`run_chameleon_tty_sequence`) to avoid interactive CLI race conditions.

## Known Limitations

- GUI currently hardcodes Chameleon slot `8` when `Capture + Chameleon` is selected.
- SAK handling in current flow intentionally uses lab-specific behavior for this card family.
- UI is intentionally minimal and embedded as inline HTML for portability.

## License / Upstream Dependencies

This project wraps external tools and repos (Proxmark3 and ChameleonUltra). Respect their upstream licenses and operational guidance when distributing or modifying this integration.
