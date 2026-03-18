# PM3 Capture GUI

Read-only automation for authorized test cards.
The GUI is a lightweight local web app.

## Launch

- Double-click: `run_pm3_capture_gui.command`
- Or terminal:
  - `cd <repo-root>`
  - `/usr/bin/python3 ./pm3_capture_gui.py`
  - Open: `http://127.0.0.1:8765/`

## Tool Setup (portable clones)

On startup, the GUI auto-detects tools from:

- saved `tool_paths.json` overrides
- environment vars: `PM3_CLIENT_PATH`, `PM3_FLASH_ALL_PATH`, `CHAMELEON_CLI_PATH`
- local wrappers in this repo (`proxmark3-cli`, `chameleon-cli`)
- common PATH locations

If tools are missing, the GUI shows a setup panel with two choices:

1. Paste existing installed tool paths and click `Use These Paths`.
2. Click `I don't have them, install latest` to auto-install missing tools.

The installer will attempt to:

- install/update Proxmark3 (Homebrew and/or latest source build)
- clone/update ChameleonUltra under `tools/`, create `.venv`, install Python deps, and wire `chameleon-cli`

## Modes

1. `Capture Only`: Read card, recover keys, dump files, decode details.
2. `Capture + Chameleon`: Do all of the above and then program Chameleon Ultra slot 8 from the new dump.

## What it does

1. Checks Proxmark connection.
2. Validates PM3 client/firmware compatibility (and flashes if needed).
3. Detects card on HF reader.
4. Runs `hf mf autopwn --4k` to recover keys and dump card.
5. Optionally runs Chameleon CLI in a TTY and applies the slot/programming steps.
6. Saves artifacts and decoded logs.
7. Writes a run report JSON.

## Outputs

Each run is saved under:

- `<repo-root>/card copies/capture-YYYYMMDD-HHMMSS/`

Typical files:

- `hf-mf-<UID>-dump-<suffix>.bin`
- `hf-mf-<UID>-dump-<suffix>.json`
- `hf-mf-<UID>-key-<suffix>.bin`
- `decoded_view.txt`
- `decoded_mad.txt`
- `chameleon_programming.log` (when using Capture + Chameleon)
- `capture_report.json`

## Speed-up behavior

Recovered keys are cached to:

- `<repo-root>/card copies/known_keys_cache.txt`

Future runs automatically reuse these keys first.
