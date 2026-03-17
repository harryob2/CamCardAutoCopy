#!/usr/bin/env python3

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib import request, error

import pm3_capture_backend as backend
import pm3_capture_gui as webgui


def start_server(state: webgui.AppState):
    class BoundHandler(webgui.Handler):
        pass

    BoundHandler.state = state
    server = webgui.ThreadingHTTPServer(("127.0.0.1", 0), BoundHandler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server


def http_get(url: str):
    with request.urlopen(url, timeout=5) as resp:
        return resp.status, resp.read().decode("utf-8")


def http_post(url: str, payload: dict):
    body = json.dumps(payload).encode("utf-8")
    req = request.Request(url, data=body, method="POST", headers={"Content-Type": "application/json"})
    with request.urlopen(req, timeout=5) as resp:
        return resp.status, resp.read().decode("utf-8")


class WebGuiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.state = webgui.AppState(self.base)
        self._orig_run_capture = webgui.backend.run_capture
        self._orig_popen = webgui.subprocess.Popen
        self.state.check_connection = lambda *_args, **_kwargs: "Proxmark detected on /dev/tty.mock"
        self.state._discover_tools = lambda: backend.ToolPaths("pm3", "flash", "cham")
        self.server = start_server(self.state)
        host, port = self.server.server_address
        self.base_url = f"http://{host}:{port}"

    def tearDown(self):
        webgui.backend.run_capture = self._orig_run_capture
        webgui.subprocess.Popen = self._orig_popen
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def test_status_endpoint(self):
        code, body = http_get(self.base_url + "/api/status")
        self.assertEqual(code, 200)
        payload = json.loads(body)
        self.assertIn("running", payload)
        self.assertIn("status", payload)
        self.assertIn("connection", payload)

    def test_homepage_contains_mode_controls(self):
        code, body = http_get(self.base_url + "/")
        self.assertEqual(code, 200)
        self.assertIn("Capture Only", body)
        self.assertIn("Capture + Chameleon", body)
        self.assertIn("Open Output in Finder", body)
        self.assertIn("install latest", body)

    def test_start_capture_only_success_and_complete_state(self):
        captured = {}

        def fake_run_capture(**kwargs):
            captured.update(kwargs)
            cb = kwargs["cb"]
            cb({"type": "stage", "message": "Running", "progress": 45})
            cb({"type": "log", "message": "hello"})
            run_dir = self.base / "captures" / "capture-1"
            run_dir.mkdir(parents=True, exist_ok=True)
            report = run_dir / "capture_report.json"
            report.write_text("{}", encoding="utf-8")
            return backend.CaptureResult(ok=True, message="done", run_dir=run_dir, report_file=report, uid="FB")

        webgui.backend.run_capture = fake_run_capture

        code, body = http_post(
            self.base_url + "/api/start",
            {"suffix": "webtest", "keys": "A0A1A2A3A4A5", "mode": "capture_only"},
        )
        self.assertEqual(code, 200)

        for _ in range(20):
            _, st_body = http_get(self.base_url + "/api/status")
            st = json.loads(st_body)
            if not st["running"]:
                break
            time.sleep(0.05)

        self.assertEqual(st["status"], "Complete")
        self.assertEqual(st["progress"], 100)
        self.assertTrue(st["last_run_dir"])
        self.assertIn("done", "\n".join(st["logs"]))
        self.assertEqual(captured["program_chameleon"], False)

    def test_start_capture_and_chameleon_mode(self):
        captured = {}

        def fake_run_capture(**kwargs):
            captured.update(kwargs)
            run_dir = self.base / "captures" / "capture-2"
            run_dir.mkdir(parents=True, exist_ok=True)
            report = run_dir / "capture_report.json"
            report.write_text("{}", encoding="utf-8")
            return backend.CaptureResult(ok=True, message="done", run_dir=run_dir, report_file=report, uid="FB")

        webgui.backend.run_capture = fake_run_capture
        code, _ = http_post(
            self.base_url + "/api/start",
            {"suffix": "webtest2", "keys": "", "mode": "capture_and_chameleon"},
        )
        self.assertEqual(code, 200)
        for _ in range(20):
            _, st_body = http_get(self.base_url + "/api/status")
            st = json.loads(st_body)
            if not st["running"]:
                break
            time.sleep(0.05)
        self.assertEqual(st["status"], "Complete")
        self.assertEqual(captured["program_chameleon"], True)

    def test_open_last_endpoint(self):
        self.state.last_run_dir = str(self.base / "captures")
        called = {}

        def fake_popen(args):
            called["args"] = args
            class P:
                pass
            return P()

        webgui.subprocess.Popen = fake_popen
        code, body = http_post(self.base_url + "/api/open-last", {})
        self.assertEqual(code, 200)
        self.assertEqual(called["args"][0], "open")

    def test_start_rejects_when_running(self):
        self.state.running = True
        req = request.Request(
            self.base_url + "/api/start",
            data=json.dumps({"suffix": "x", "keys": ""}).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with self.assertRaises(error.HTTPError) as ctx:
            request.urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 409)

    def test_tools_config_endpoint(self):
        fake = self.base / "fake-cli"
        fake.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        fake.chmod(0o755)
        code, body = http_post(
            self.base_url + "/api/tools/config",
            {
                "proxmark_cli": str(fake),
                "pm3_flash_all": str(fake),
                "chameleon_cli": str(fake),
            },
        )
        self.assertEqual(code, 200)
        payload = json.loads(body)
        self.assertTrue(payload["ok"])

    def test_tools_config_partial_update_does_not_clear_existing_paths(self):
        fake_a = self.base / "fake-a"
        fake_b = self.base / "fake-b"
        fake_c = self.base / "fake-c"
        for p in (fake_a, fake_b, fake_c):
            p.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            p.chmod(0o755)

        self.state.tool_overrides = {
            "proxmark_cli": str(fake_a),
            "pm3_flash_all": str(fake_b),
            "chameleon_cli": str(fake_c),
        }
        self.state._save_tool_overrides()

        code, _ = http_post(
            self.base_url + "/api/tools/config",
            {"proxmark_cli": str(fake_a), "pm3_flash_all": "", "chameleon_cli": ""},
        )
        self.assertEqual(code, 200)
        self.assertEqual(self.state.tool_overrides["pm3_flash_all"], str(fake_b))
        self.assertEqual(self.state.tool_overrides["chameleon_cli"], str(fake_c))

    def test_tools_install_endpoint_starts_background_setup(self):
        called = {}

        def fake_install_tools(include_chameleon=True):
            called["include_chameleon"] = include_chameleon
            return True, "Tool setup started"

        self.state.install_tools = fake_install_tools
        code, body = http_post(self.base_url + "/api/tools/install", {"include_chameleon": False})
        self.assertEqual(code, 200)
        payload = json.loads(body)
        self.assertTrue(payload["ok"])
        self.assertEqual(called["include_chameleon"], False)


if __name__ == "__main__":
    unittest.main(verbosity=2)
