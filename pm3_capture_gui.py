#!/usr/bin/env python3
"""Tiny web GUI frontend for read-only Proxmark3 card capture."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import threading
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pm3_capture_backend as backend

CONNECTION_REFRESH_SECONDS = 2.0
CARD_COPIES_DIR_NAME = "card copies"


HTML = """<!doctype html>
<html>
<head>
  <meta charset=\"utf-8\" />
  <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\" />
  <title>PM3 Card Capture</title>
  <style>
    :root { --bg:#0f172a; --card:#111827; --fg:#e5e7eb; --muted:#94a3b8; --warn:#f59e0b; }
    * { box-sizing:border-box; font-family: ui-sans-serif, -apple-system, Segoe UI, Roboto, Helvetica, Arial, sans-serif; }
    body { margin:0; background:linear-gradient(140deg,#0b1220,#111827); color:var(--fg); }
    .wrap { max-width:1000px; margin:20px auto; padding:0 14px; }
    .card { background:rgba(17,24,39,0.92); border:1px solid #334155; border-radius:12px; padding:14px; }
    .row { display:flex; gap:12px; flex-wrap:wrap; align-items:center; }
    input { background:#0b1020; color:var(--fg); border:1px solid #334155; border-radius:8px; padding:8px 10px; min-width:220px; }
    button { background:#1d4ed8; color:white; border:0; border-radius:8px; padding:9px 12px; cursor:pointer; }
    button.alt { background:#334155; }
    a.altlink { color:#93c5fd; text-decoration:underline; cursor:pointer; }
    button:disabled { opacity:0.6; cursor:not-allowed; }
    .small { color:var(--muted); font-size:13px; }
    .status { font-weight:600; }
    .setup { border:1px solid #7c2d12; background:rgba(124,45,18,0.25); border-radius:10px; padding:12px; }
    .warn { color:var(--warn); }
    progress { width:100%; height:16px; }
    textarea { width:100%; height:360px; border-radius:10px; border:1px solid #334155; background:#020617; color:#d1d5db; padding:10px; resize:vertical; }
    .mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
  </style>
</head>
<body>
<div class=\"wrap\">
  <div class=\"card\">
    <div class=\"row\" style=\"justify-content:space-between\">
      <div class=\"status\">Connection: <span id=\"conn\">checking...</span></div>
      <div class=\"status\">Status: <span id=\"status\">Idle</span></div>
    </div>
    <div style=\"height:10px\"></div>

    <div id=\"setupCard\" class=\"setup\" style=\"display:none;\">
      <div class=\"status warn\">Tool setup required</div>
      <div class=\"small\" id=\"setupMsg\">The app couldn't find all required tools.</div>
      <div style=\"height:8px\"></div>
      <div class=\"row\">
        <input id=\"pathPm3\" placeholder=\"Path to proxmark3 client (optional)\" />
        <input id=\"pathFlash\" placeholder=\"Path to pm3-flash-all (optional)\" />
        <input id=\"pathCham\" placeholder=\"Path to chameleon-cli (optional)\" />
      </div>
      <div style=\"height:8px\"></div>
      <div class=\"row\">
        <button id=\"savePaths\" class=\"alt\">Use These Paths</button>
        <button id=\"installMissing\">I don't have them, install latest</button>
      </div>
      <div class=\"small\">If tools are already installed, paste paths above. Otherwise click install and the app will fetch and set up missing tools.</div>
    </div>

    <div style=\"height:10px\"></div>
    <div class=\"row\">
      <label>Suffix <input id=\"suffix\" value=\"auto\" /></label>
      <label style=\"flex:1\">Known keys (comma-separated)
        <input id=\"keys\" style=\"width:100%\" placeholder=\"A0A1A2A3A4A5,FFFFFFFFFFFF\" />
      </label>
      <button id=\"startCopy\">Capture Only</button>
      <button id=\"startBoth\">Capture + Chameleon</button>
      <a id=\"openLink\" class=\"altlink small\" href=\"#\">Open Output in Finder</a>
    </div>
    <div style=\"height:10px\"></div>
    <progress id=\"prog\" max=\"100\" value=\"0\"></progress>
    <div class=\"small mono\" id=\"runDir\">Run dir: -</div>
    <div class=\"small\">Flow: connect PM3 -> detect card -> autopwn -> save dump/key/json -> optional Chameleon slot 8 -> decode logs</div>
    <div style=\"height:10px\"></div>
    <textarea id=\"log\" readonly></textarea>
  </div>
</div>
<script>
  const conn = document.getElementById('conn');
  const statusEl = document.getElementById('status');
  const prog = document.getElementById('prog');
  const logEl = document.getElementById('log');
  const runDir = document.getElementById('runDir');
  const startCopyBtn = document.getElementById('startCopy');
  const startBothBtn = document.getElementById('startBoth');
  const openLink = document.getElementById('openLink');
  const setupCard = document.getElementById('setupCard');
  const setupMsg = document.getElementById('setupMsg');
  const pathPm3 = document.getElementById('pathPm3');
  const pathFlash = document.getElementById('pathFlash');
  const pathCham = document.getElementById('pathCham');
  const savePathsBtn = document.getElementById('savePaths');
  const installMissingBtn = document.getElementById('installMissing');
  let lastLogLen = 0;

  async function postJson(url, body) {
    const r = await fetch(url, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body || {})});
    const payload = await r.json();
    return {ok: r.ok, payload};
  }

  async function status() {
    const r = await fetch('/api/status');
    const s = await r.json();
    conn.textContent = s.connection;
    statusEl.textContent = s.status;
    prog.value = s.progress;
    runDir.textContent = 'Run dir: ' + (s.last_run_dir || '-');

    const tools = s.tools || {};
    const missing = tools.missing || [];
    const setupRunning = !!s.setup_running;
    const readyCopy = !!tools.ready_for_capture_only;
    const readyBoth = !!tools.ready_for_chameleon;
    startCopyBtn.disabled = s.running || setupRunning || !readyCopy;
    startBothBtn.disabled = s.running || setupRunning || !readyBoth;
    savePathsBtn.disabled = s.running || setupRunning;
    installMissingBtn.disabled = s.running || setupRunning;

    if (missing.length > 0 || setupRunning) {
      setupCard.style.display = 'block';
      setupMsg.textContent = (tools.setup_status || 'Missing tools: ' + missing.join(', '));
      const ov = tools.overrides || {};
      if (!pathPm3.value) pathPm3.value = ov.proxmark_cli || '';
      if (!pathFlash.value) pathFlash.value = ov.pm3_flash_all || '';
      if (!pathCham.value) pathCham.value = ov.chameleon_cli || '';
    } else {
      setupCard.style.display = 'none';
    }

    const text = (s.logs || []).join('\\n');
    if (text.length !== lastLogLen) {
      logEl.value = text;
      logEl.scrollTop = logEl.scrollHeight;
      lastLogLen = text.length;
    }
  }

  async function start(mode) {
    const body = {
      suffix: document.getElementById('suffix').value || 'auto',
      keys: document.getElementById('keys').value || '',
      mode: mode
    };
    const res = await postJson('/api/start', body);
    if (!res.ok) alert(res.payload.message || 'Unable to start capture');
    await status();
  }

  async function savePaths() {
    const res = await postJson('/api/tools/config', {
      proxmark_cli: pathPm3.value || '',
      pm3_flash_all: pathFlash.value || '',
      chameleon_cli: pathCham.value || ''
    });
    if (!res.ok) alert(res.payload.message || 'Invalid tool path');
    await status();
  }

  async function installMissing() {
    const res = await postJson('/api/tools/install', {include_chameleon: true});
    if (!res.ok) alert(res.payload.message || 'Install request failed');
    await status();
  }

  async function openOut() {
    await fetch('/api/open-last', {method:'POST'});
  }

  startCopyBtn.addEventListener('click', () => start('capture_only'));
  startBothBtn.addEventListener('click', () => start('capture_and_chameleon'));
  openLink.addEventListener('click', (ev) => { ev.preventDefault(); openOut(); });
  savePathsBtn.addEventListener('click', savePaths);
  installMissingBtn.addEventListener('click', installMissing);
  setInterval(status, 1000);
  status();
</script>
</body>
</html>
"""


class AppState:
    def __init__(self, base_dir: Path) -> None:
        self.base_dir = base_dir
        self.out_dir = base_dir / CARD_COPIES_DIR_NAME
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.tool_config_file = base_dir / "tool_paths.json"
        self.tool_overrides = self._load_tool_overrides()

        self.lock = threading.Lock()
        self.running = False
        self.setup_running = False
        self.setup_status = "Idle"
        self.status = "Idle"
        self.progress = 0
        self.connection = "checking..."
        self.last_connection_check = 0.0
        self.logs: List[str] = []
        self.last_run_dir: Optional[str] = None
        self.last_report_file: Optional[str] = None

    def _load_tool_overrides(self) -> Dict[str, str]:
        if not self.tool_config_file.exists():
            return {"proxmark_cli": "", "pm3_flash_all": "", "chameleon_cli": ""}
        try:
            raw = json.loads(self.tool_config_file.read_text(encoding="utf-8"))
        except Exception:
            return {"proxmark_cli": "", "pm3_flash_all": "", "chameleon_cli": ""}
        return {
            "proxmark_cli": str(raw.get("proxmark_cli", "")).strip(),
            "pm3_flash_all": str(raw.get("pm3_flash_all", "")).strip(),
            "chameleon_cli": str(raw.get("chameleon_cli", "")).strip(),
        }

    def _save_tool_overrides(self) -> None:
        self.tool_config_file.write_text(json.dumps(self.tool_overrides, indent=2), encoding="utf-8")

    def _discover_tools(self) -> backend.ToolPaths:
        return backend.discover_tool_paths(self.base_dir, overrides=self.tool_overrides)

    def _log(self, line: str) -> None:
        if not line:
            return
        with self.lock:
            self.logs.append(line)
            if len(self.logs) > 3000:
                self.logs = self.logs[-3000:]

    def check_connection(self, tools: Optional[backend.ToolPaths] = None) -> str:
        tools = tools or self._discover_tools()
        pm3_flash_all = tools.pm3_flash_all
        if not pm3_flash_all:
            return "Setup required: pm3-flash-all not configured"
        try:
            cp = subprocess.run(
                [pm3_flash_all, "--list"], capture_output=True, text=True, timeout=10, check=False
            )
            ports = backend.parse_port_list((cp.stdout or "") + "\n" + (cp.stderr or ""))
            if ports:
                return "Proxmark detected on " + ports[0]
            return "No Proxmark detected"
        except Exception as exc:
            return "Connection error: " + str(exc)

    def snapshot(self) -> Dict[str, Any]:
        now = time.monotonic()
        with self.lock:
            running = self.running
            setup_running = self.setup_running
            status = self.status
            progress = self.progress
            connection = self.connection
            last_check = self.last_connection_check
            last_run_dir = self.last_run_dir
            last_report_file = self.last_report_file
            logs = self.logs[-800:]
            setup_status = self.setup_status
            overrides = dict(self.tool_overrides)

        tools = self._discover_tools()
        if (not running) and (now - last_check >= CONNECTION_REFRESH_SECONDS):
            connection = self.check_connection(tools)
            with self.lock:
                self.connection = connection
                self.last_connection_check = time.monotonic()

        return {
            "running": running,
            "setup_running": setup_running,
            "status": status,
            "progress": progress,
            "connection": connection,
            "last_run_dir": last_run_dir,
            "last_report_file": last_report_file,
            "logs": logs,
            "tools": {
                "paths": tools.as_dict(),
                "missing": tools.missing(),
                "ready_for_capture_only": tools.ready_for_capture(include_chameleon=False),
                "ready_for_chameleon": tools.ready_for_capture(include_chameleon=True),
                "overrides": overrides,
                "setup_status": setup_status,
            },
        }

    def set_tool_paths(self, proxmark_cli: str, pm3_flash_all: str, chameleon_cli: str) -> Tuple[bool, str]:
        with self.lock:
            if self.running:
                return False, "Capture is currently running"
            if self.setup_running:
                return False, "Tool setup is currently running"

        updates = {
            "proxmark_cli": proxmark_cli.strip(),
            "pm3_flash_all": pm3_flash_all.strip(),
            "chameleon_cli": chameleon_cli.strip(),
        }
        new_overrides = dict(self.tool_overrides)
        changed = False
        for key, value in updates.items():
            if value:
                p = Path(value).expanduser()
                if not (p.exists() and p.is_file() and os.access(p, os.X_OK)):
                    return False, f"Path is not an executable file: {value}"
                resolved = str(p.resolve())
                if new_overrides.get(key) != resolved:
                    new_overrides[key] = resolved
                    changed = True

        if not changed:
            return True, "No path changes applied."

        self.tool_overrides = new_overrides
        self._save_tool_overrides()
        with self.lock:
            self.last_connection_check = 0.0
        tools = self._discover_tools()
        missing = tools.missing()
        if missing:
            self.setup_status = "Missing tools: " + ", ".join(missing)
            return True, self.setup_status
        self.setup_status = "Tool paths configured."
        return True, "Tool paths configured."

    def install_tools(self, include_chameleon: bool = True) -> Tuple[bool, str]:
        with self.lock:
            if self.running:
                return False, "Capture is currently running"
            if self.setup_running:
                return False, "Tool setup already running"
            self.setup_running = True
            self.setup_status = "Installing tools..."

        def worker() -> None:
            def cb(evt: Dict[str, Any]) -> None:
                et = evt.get("type")
                msg = str(evt.get("message", ""))
                if et == "stage":
                    with self.lock:
                        self.setup_status = msg
                    self._log("[setup] " + msg)
                elif et == "error":
                    self._log("[setup:error] " + msg)
                else:
                    self._log("[setup] " + msg)

            try:
                outcome = backend.install_missing_tools(
                    base_dir=self.base_dir,
                    include_chameleon=include_chameleon,
                    overrides=self.tool_overrides,
                    cb=cb,
                )
                with self.lock:
                    self.setup_running = False
                    self.setup_status = (
                        "Tool setup complete."
                        if outcome.get("ok")
                        else "Tool setup incomplete. Provide missing paths."
                    )
                    self.last_connection_check = 0.0
            except Exception as exc:
                with self.lock:
                    self.setup_running = False
                    self.setup_status = "Tool setup failed."
                self._log("[setup:error] " + str(exc))

        threading.Thread(target=worker, daemon=True).start()
        return True, "Tool setup started"

    def start_capture(self, suffix: str, keys_csv: str, mode: str) -> Tuple[bool, str]:
        with self.lock:
            if self.running:
                return False, "Capture already running"
            if self.setup_running:
                return False, "Tool setup in progress"
            self.running = True
            self.status = "Starting"
            self.progress = 0
            self.logs = []

        use_chameleon = mode == "capture_and_chameleon"
        tools = self._discover_tools()
        if not tools.ready_for_capture(include_chameleon=use_chameleon):
            with self.lock:
                self.running = False
                self.status = "Setup required"
            missing = tools.missing()
            return False, "Missing tools: " + ", ".join(missing)

        self._log("Mode: " + ("Capture + Chameleon" if use_chameleon else "Capture only"))

        keys: List[str] = []
        if keys_csv.strip():
            for raw in keys_csv.split(","):
                key = raw.strip().upper()
                if not key:
                    continue
                if re.fullmatch(r"[0-9A-F]{12}", key):
                    keys.append(key)
                else:
                    self._log("[warn] Invalid key skipped: " + key)

        def worker() -> None:
            def cb(evt: Dict[str, Any]) -> None:
                et = evt.get("type")
                msg = str(evt.get("message", ""))
                if et == "stage":
                    with self.lock:
                        self.status = msg
                        progress = evt.get("progress")
                        if isinstance(progress, (int, float)):
                            self.progress = int(max(0, min(100, progress)))
                    self._log("[stage] " + msg)
                elif et == "error":
                    self._log("[error] " + msg)
                else:
                    self._log(msg)

            try:
                result = backend.run_capture(
                    out_base_dir=self.out_dir,
                    suffix=suffix or "auto",
                    card_size="4k",
                    known_keys=keys or None,
                    flash_if_needed=True,
                    program_chameleon=use_chameleon,
                    chameleon_slot=8,
                    chameleon_nick="testcard",
                    tool_overrides=self.tool_overrides,
                    cb=cb,
                )
                with self.lock:
                    self.running = False
                    self.status = "Complete" if result.ok else "Failed"
                    self.progress = 100 if result.ok else self.progress
                    self.last_run_dir = str(result.run_dir)
                    self.last_report_file = str(result.report_file) if result.report_file else None
                self._log(result.message)
            except Exception as exc:
                with self.lock:
                    self.running = False
                    self.status = "Failed"
                self._log("[error] Unhandled error: " + str(exc))

        threading.Thread(target=worker, daemon=True).start()
        return True, "Capture started"

    def open_last(self) -> Tuple[bool, str]:
        with self.lock:
            target = self.last_run_dir or str(self.out_dir)
        try:
            subprocess.Popen(["open", target])
            return True, target
        except Exception as exc:
            return False, str(exc)


class Handler(BaseHTTPRequestHandler):
    state: AppState

    def _send_json(self, payload: Dict[str, Any], status: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html: str) -> None:
        body = html.encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == "/":
            self._send_html(HTML)
            return
        if self.path == "/api/status":
            self._send_json(self.state.snapshot())
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        if self.path == "/api/start":
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            data = json.loads(raw.decode("utf-8") or "{}")
            ok, msg = self.state.start_capture(
                str(data.get("suffix", "auto")),
                str(data.get("keys", "")),
                str(data.get("mode", "capture_only")),
            )
            self._send_json({"ok": ok, "message": msg}, status=(200 if ok else 409))
            return

        if self.path == "/api/tools/config":
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            data = json.loads(raw.decode("utf-8") or "{}")
            ok, msg = self.state.set_tool_paths(
                str(data.get("proxmark_cli", "")),
                str(data.get("pm3_flash_all", "")),
                str(data.get("chameleon_cli", "")),
            )
            self._send_json({"ok": ok, "message": msg}, status=(200 if ok else 400))
            return

        if self.path == "/api/tools/install":
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            data = json.loads(raw.decode("utf-8") or "{}")
            ok, msg = self.state.install_tools(bool(data.get("include_chameleon", True)))
            self._send_json({"ok": ok, "message": msg}, status=(200 if ok else 409))
            return

        if self.path == "/api/open-last":
            ok, msg = self.state.open_last()
            self._send_json({"ok": ok, "message": msg}, status=(200 if ok else 500))
            return

        self.send_error(HTTPStatus.NOT_FOUND)

    def log_message(self, _format: str, *_args: Any) -> None:
        return


def serve(host: str, port: int, no_browser: bool = False) -> None:
    state = AppState(Path(__file__).resolve().parent)

    class BoundHandler(Handler):
        pass

    BoundHandler.state = state

    server = ThreadingHTTPServer((host, port), BoundHandler)
    url = f"http://{host}:{port}/"
    print("PM3 Capture GUI running at " + url)
    if not no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


def main() -> None:
    parser = argparse.ArgumentParser(description="Web GUI for PM3 read-only capture")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    serve(args.host, args.port, no_browser=args.no_browser)


if __name__ == "__main__":
    main()
