#!/usr/bin/env python3
"""Read-only Proxmark3 MIFARE Classic capture workflow.

Authorized lab use only.
"""

from __future__ import annotations

import argparse
import json
import os
import pty
import re
import select
import shutil
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

EventCallback = Optional[Callable[[dict], None]]
TOOLS_DIR_NAME = "tools"
CARD_COPIES_DIR_NAME = "card copies"


@dataclass
class CaptureResult:
    ok: bool
    message: str
    run_dir: Path
    port: Optional[str] = None
    uid: Optional[str] = None
    dump_file: Optional[Path] = None
    dump_json_file: Optional[Path] = None
    key_file: Optional[Path] = None
    view_log: Optional[Path] = None
    mad_log: Optional[Path] = None
    chameleon_log: Optional[Path] = None
    report_file: Optional[Path] = None


@dataclass
class ToolPaths:
    proxmark_cli: Optional[str]
    pm3_flash_all: Optional[str]
    chameleon_cli: Optional[str]

    def as_dict(self) -> dict[str, Optional[str]]:
        return {
            "proxmark_cli": self.proxmark_cli,
            "pm3_flash_all": self.pm3_flash_all,
            "chameleon_cli": self.chameleon_cli,
        }

    def missing(self) -> list[str]:
        missing: list[str] = []
        if not self.proxmark_cli:
            missing.append("proxmark_cli")
        if not self.pm3_flash_all:
            missing.append("pm3_flash_all")
        if not self.chameleon_cli:
            missing.append("chameleon_cli")
        return missing

    def ready_for_capture(self, include_chameleon: bool = False) -> bool:
        values = self.as_dict()
        required = ["proxmark_cli", "pm3_flash_all"]
        if include_chameleon:
            required.append("chameleon_cli")
        return all(values.get(key) for key in required)


def emit(cb: EventCallback, event_type: str, message: str, **extra: object) -> None:
    if cb:
        payload = {"type": event_type, "message": message}
        payload.update(extra)
        cb(payload)


def _is_executable(path: Path) -> bool:
    return path.exists() and path.is_file() and os.access(path, os.X_OK)


def _first_executable(candidates: list[str]) -> Optional[str]:
    from shutil import which

    for cand in candidates:
        if not cand:
            continue
        p = Path(cand).expanduser()
        if "/" in cand or cand.startswith("."):
            if _is_executable(p):
                return str(p.resolve())
            continue
        found = which(cand)
        if found:
            return found
    return None


def discover_tool_paths(base_dir: Path, overrides: Optional[dict[str, str]] = None) -> ToolPaths:
    overrides = overrides or {}
    env = os.environ
    tools_dir = base_dir / TOOLS_DIR_NAME

    proxmark_cli = _first_executable([
        overrides.get("proxmark_cli", "").strip(),
        env.get("PM3_CLIENT_PATH", "").strip(),
        str((base_dir / "proxmark3-cli").resolve()),
        str((tools_dir / "proxmark3" / "client" / "proxmark3").resolve()),
        "/opt/homebrew/bin/proxmark3",
        "proxmark3",
    ])
    pm3_flash_all = _first_executable([
        overrides.get("pm3_flash_all", "").strip(),
        env.get("PM3_FLASH_ALL_PATH", "").strip(),
        str((tools_dir / "proxmark3" / "pm3-flash-all").resolve()),
        "/opt/homebrew/bin/pm3-flash-all",
        "pm3-flash-all",
    ])
    chameleon_cli = _first_executable([
        overrides.get("chameleon_cli", "").strip(),
        env.get("CHAMELEON_CLI_PATH", "").strip(),
        str((base_dir / "chameleon-cli").resolve()),
        "/opt/homebrew/bin/chameleon-cli",
        "chameleon-cli",
    ])
    return ToolPaths(
        proxmark_cli=proxmark_cli,
        pm3_flash_all=pm3_flash_all,
        chameleon_cli=chameleon_cli,
    )


def _write_executable_script(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


def run_cmd(
    args: list[str],
    cb: EventCallback = None,
    cwd: Optional[Path] = None,
    timeout: Optional[int] = None,
) -> tuple[int, str]:
    emit(cb, "log", "$ " + " ".join(args))
    proc = subprocess.Popen(
        args,
        cwd=str(cwd) if cwd else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        universal_newlines=True,
    )
    lines: list[str] = []
    start = time.time()

    assert proc.stdout is not None
    while True:
        line = proc.stdout.readline()
        if line:
            lines.append(line)
            emit(cb, "log", line.rstrip("\n"))
        if proc.poll() is not None:
            tail = proc.stdout.read()
            if tail:
                lines.append(tail)
                for part in tail.splitlines():
                    emit(cb, "log", part)
            break
        if timeout and (time.time() - start) > timeout:
            proc.kill()
            emit(cb, "error", f"Command timed out after {timeout}s")
            return 124, "".join(lines)

    return proc.returncode, "".join(lines)


ANSI_ESCAPE_RE = re.compile(r"\x1B\[[0-?]*[ -/]*[@-~]")


def strip_ansi(text: str) -> str:
    return ANSI_ESCAPE_RE.sub("", text)


def run_chameleon_tty_sequence(
    cli_path: str,
    steps: list[tuple[str, int]],
    cb: EventCallback = None,
    timeout_total: int = 420,
) -> tuple[int, str, bool]:
    emit(cb, "log", "$ " + cli_path + "  # tty prompt-aware")
    master_fd, slave_fd = pty.openpty()
    proc = subprocess.Popen(
        [cli_path],
        stdin=slave_fd,
        stdout=slave_fd,
        stderr=slave_fd,
        close_fds=True,
    )
    os.close(slave_fd)
    os.set_blocking(master_fd, False)

    raw_chunks: list[bytes] = []
    clean_text = ""
    start_wall = time.time()
    sequence_ok = True

    def read_some(wait_s: float) -> None:
        nonlocal clean_text
        ready, _, _ = select.select([master_fd], [], [], wait_s)
        if not ready:
            return
        try:
            data = os.read(master_fd, 4096)
        except OSError:
            return
        if not data:
            return
        raw_chunks.append(data)
        decoded = data.decode("utf-8", errors="ignore")
        for line in decoded.splitlines():
            if line.strip():
                emit(cb, "log", line)
        clean_text += strip_ansi(decoded)

    def wait_for_prompt(after_idx: int, timeout_s: int) -> bool:
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            read_some(0.2)
            if proc.poll() is not None:
                return True
            if "chameleon -->" in clean_text[after_idx:]:
                return True
            if timeout_total and (time.time() - start_wall) > timeout_total:
                return False
        return False

    try:
        if not wait_for_prompt(0, 20):
            return 1, b"".join(raw_chunks).decode("utf-8", errors="ignore"), False

        for cmd, step_timeout in steps:
            marker = len(clean_text)
            os.write(master_fd, (cmd + "\n").encode("utf-8"))
            ok = wait_for_prompt(marker, step_timeout)
            if not ok:
                emit(cb, "error", f"Timed out waiting for prompt after: {cmd}")
                sequence_ok = False
                proc.kill()
                break
            if proc.poll() is not None:
                break

        for _ in range(10):
            if proc.poll() is not None:
                break
            read_some(0.1)
            time.sleep(0.05)
    finally:
        try:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=2)
        except Exception:
            pass
        try:
            os.close(master_fd)
        except OSError:
            pass

    output = b"".join(raw_chunks).decode("utf-8", errors="ignore")
    rc = proc.returncode if proc.returncode is not None else 1
    return rc, output, sequence_ok


def parse_port_list(output: str) -> list[str]:
    ports: list[str] = []
    for line in output.splitlines():
        m = re.match(r"\s*\d+:\s*(/dev/\S+)", line)
        if m:
            ports.append(m.group(1))
    return ports


def parse_uid(output: str) -> Optional[str]:
    m = re.search(r"UID:\s*([0-9A-Fa-f ]{8,})", output)
    if not m:
        return None
    return m.group(1).replace(" ", "").upper()


def parse_paths(output: str) -> dict[str, Optional[Path]]:
    key_file = None
    dump_file = None
    dump_json = None

    m = re.search(r"Found keys have been dumped to `([^`]+)`", output)
    if m:
        key_file = Path(m.group(1)).expanduser()

    m = re.search(r"Saved\s+\d+\s+bytes to binary file `([^`]+)`", output)
    if m:
        dump_file = Path(m.group(1)).expanduser()

    m = re.search(r"Saved to json file\s+([^\n]+)", output)
    if m:
        dump_json = Path(m.group(1).strip()).expanduser()

    return {"key_file": key_file, "dump_file": dump_file, "dump_json": dump_json}


def parse_recovered_keys(output: str) -> list[str]:
    keys = re.findall(r"found valid key \[\s*([0-9A-Fa-f]{12})\s*\]", output)
    uniq: list[str] = []
    seen: set[str] = set()
    for k in keys:
        ku = k.upper()
        if ku not in seen:
            seen.add(ku)
            uniq.append(ku)
    return uniq


def copy_if_exists(src: Optional[Path], dst_dir: Path) -> Optional[Path]:
    if not src:
        return None
    if not src.exists():
        return None
    dst = dst_dir / src.name
    if src.resolve() == dst.resolve():
        return dst
    shutil.copy2(src, dst)
    return dst


def _run_ok(
    args: list[str],
    cb: EventCallback = None,
    cwd: Optional[Path] = None,
    timeout: Optional[int] = None,
) -> bool:
    code, _ = run_cmd(args, cb=cb, cwd=cwd, timeout=timeout)
    return code == 0


def _install_proxmark3(base_dir: Path, cb: EventCallback = None) -> bool:
    emit(cb, "log", "Installing/updating Proxmark3 client...")
    if discover_tool_paths(base_dir).ready_for_capture(include_chameleon=False):
        emit(cb, "log", "Proxmark3 tools already available.")
        return True

    tools_dir = base_dir / TOOLS_DIR_NAME
    tools_dir.mkdir(parents=True, exist_ok=True)
    brew = shutil.which("brew")
    if brew:
        _run_ok([brew, "install", "proxmark3"], cb=cb, timeout=2400)
        if discover_tool_paths(base_dir).ready_for_capture(include_chameleon=False):
            emit(cb, "log", "Proxmark3 tools installed via Homebrew.")
            return True

    repo_dir = tools_dir / "proxmark3"
    if repo_dir.exists() and (repo_dir / ".git").exists():
        _run_ok(["git", "-C", str(repo_dir), "fetch", "--tags", "origin"], cb=cb, timeout=300)
        _run_ok(["git", "-C", str(repo_dir), "pull", "--ff-only"], cb=cb, timeout=600)
    elif not repo_dir.exists():
        ok = _run_ok(
            ["git", "clone", "--depth", "1", "https://github.com/RfidResearchGroup/proxmark3.git", str(repo_dir)],
            cb=cb,
            timeout=900,
        )
        if not ok:
            emit(cb, "error", "Failed to clone Proxmark3 repository.")
            return False

    if repo_dir.exists():
        ok = _run_ok(["make", "-j4"], cb=cb, cwd=repo_dir, timeout=3600)
        if not ok:
            emit(cb, "error", "Proxmark3 build failed.")
            return False

        built_client = repo_dir / "client" / "proxmark3"
        if not _is_executable(built_client):
            emit(cb, "error", f"Expected built client not found: {built_client}")
            return False

        wrapper = base_dir / "proxmark3-cli"
        _write_executable_script(
            wrapper,
            "#!/usr/bin/env bash\nset -euo pipefail\nBASE_DIR=\"$(cd \"$(dirname \"${BASH_SOURCE[0]}\")\" && pwd)\"\nLOCAL=\"$BASE_DIR/tools/proxmark3/client/proxmark3\"\nif [[ -x \"$LOCAL\" ]]; then\n  exec \"$LOCAL\" \"$@\"\nfi\nexec /opt/homebrew/bin/proxmark3 \"$@\"\n",
        )

    tools = discover_tool_paths(base_dir)
    return bool(tools.proxmark_cli and tools.pm3_flash_all)


def _install_chameleon_cli(base_dir: Path, cb: EventCallback = None) -> bool:
    emit(cb, "log", "Installing/updating Chameleon Ultra CLI...")
    if discover_tool_paths(base_dir).chameleon_cli:
        emit(cb, "log", "Chameleon CLI already available.")
        return True

    tools_dir = base_dir / TOOLS_DIR_NAME
    tools_dir.mkdir(parents=True, exist_ok=True)
    repo_dir = tools_dir / "ChameleonUltra"
    if repo_dir.exists() and (repo_dir / ".git").exists():
        _run_ok(["git", "-C", str(repo_dir), "fetch", "--tags", "origin"], cb=cb, timeout=300)
        _run_ok(["git", "-C", str(repo_dir), "pull", "--ff-only"], cb=cb, timeout=600)
    elif not repo_dir.exists():
        ok = _run_ok(
            ["git", "clone", "--depth", "1", "https://github.com/RfidResearchGroup/ChameleonUltra.git", str(repo_dir)],
            cb=cb,
            timeout=900,
        )
        if not ok:
            emit(cb, "error", "Failed to clone ChameleonUltra repository.")
            return False

    software_dir = repo_dir / "software"
    if not software_dir.exists():
        emit(cb, "error", f"Missing software dir at {software_dir}")
        return False

    venv_python = software_dir / ".venv" / "bin" / "python"
    if not venv_python.exists():
        ok = _run_ok(["python3", "-m", "venv", ".venv"], cb=cb, cwd=software_dir, timeout=240)
        if not ok:
            emit(cb, "error", "Failed to create Python venv for Chameleon CLI.")
            return False

    ok = _run_ok([str(venv_python), "-m", "pip", "install", "--upgrade", "pip"], cb=cb, cwd=software_dir, timeout=300)
    if not ok:
        emit(cb, "error", "Failed to upgrade pip in Chameleon CLI venv.")
        return False
    ok = _run_ok(
        [str(venv_python), "-m", "pip", "install", "-r", "script/requirements.txt"],
        cb=cb,
        cwd=software_dir,
        timeout=600,
    )
    if not ok:
        emit(cb, "error", "Failed to install Chameleon CLI Python dependencies.")
        return False

    cli_entry = software_dir / "script" / "chameleon_cli_main.py"
    if not cli_entry.exists():
        emit(cb, "error", f"Chameleon CLI entrypoint not found: {cli_entry}")
        return False

    wrapper = base_dir / "chameleon-cli"
    _write_executable_script(
        wrapper,
        "#!/usr/bin/env bash\nset -euo pipefail\nBASE_DIR=\"$(cd \"$(dirname \"${BASH_SOURCE[0]}\")\" && pwd)\"\nexec \"$BASE_DIR/tools/ChameleonUltra/software/.venv/bin/python\" \"$BASE_DIR/tools/ChameleonUltra/software/script/chameleon_cli_main.py\" \"$@\"\n",
    )

    tools = discover_tool_paths(base_dir)
    return bool(tools.chameleon_cli)


def install_missing_tools(
    base_dir: Path,
    include_chameleon: bool = True,
    overrides: Optional[dict[str, str]] = None,
    cb: EventCallback = None,
) -> dict[str, Any]:
    emit(cb, "stage", "Installing missing tools", progress=2)
    current = discover_tool_paths(base_dir, overrides=overrides)
    need_pm3 = not (current.proxmark_cli and current.pm3_flash_all)
    need_chameleon = include_chameleon and not current.chameleon_cli

    ok_pm3 = True
    ok_cham = True
    if need_pm3:
        ok_pm3 = _install_proxmark3(base_dir, cb=cb)
    if need_chameleon:
        ok_cham = _install_chameleon_cli(base_dir, cb=cb)

    final = discover_tool_paths(base_dir, overrides=overrides)
    ok = final.ready_for_capture(include_chameleon=include_chameleon) and ok_pm3 and ok_cham
    if ok:
        emit(cb, "stage", "Tool setup complete", progress=100)
    else:
        emit(cb, "error", "Tool setup incomplete. Provide manual paths for missing tools.")
    return {"ok": ok, "tools": final.as_dict(), "missing": final.missing()}


def run_capture(
    out_base_dir: Path,
    suffix: str,
    card_size: str = "4k",
    known_keys: Optional[list[str]] = None,
    flash_if_needed: bool = True,
    program_chameleon: bool = False,
    chameleon_slot: int = 8,
    chameleon_nick: str = "testcard",
    tool_overrides: Optional[dict[str, str]] = None,
    cb: EventCallback = None,
) -> CaptureResult:
    here = Path(__file__).resolve().parent
    tool_paths = discover_tool_paths(here, overrides=tool_overrides)
    proxmark_cli = tool_paths.proxmark_cli
    pm3_flash_all = tool_paths.pm3_flash_all
    chameleon_cli = tool_paths.chameleon_cli

    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir = out_base_dir / f"capture-{timestamp}"
    run_dir.mkdir(parents=True, exist_ok=True)
    key_cache_file = out_base_dir / "known_keys_cache.txt"

    if not proxmark_cli or not pm3_flash_all:
        return CaptureResult(False, "Proxmark3 tools not found. Configure paths or install tools first.", run_dir)
    if program_chameleon and not chameleon_cli:
        return CaptureResult(False, "Chameleon CLI not found. Configure path or install tools first.", run_dir)

    emit(cb, "stage", "Checking Proxmark connection", progress=5)
    code, out = run_cmd([pm3_flash_all, "--list"], cb=cb)
    ports = parse_port_list(out)
    if code != 0 or not ports:
        return CaptureResult(False, "No Proxmark3 detected.", run_dir)
    port = ports[0]
    emit(cb, "log", f"Using port: {port}")

    emit(cb, "stage", "Validating firmware/client compatibility", progress=10)
    code, hw_out = run_cmd([proxmark_cli, port, "-c", "hw version"], cb=cb, timeout=90)
    mismatch = (
        "Capabilities structure version" in hw_out
        or "cannot communicate" in hw_out
        or code != 0
    )

    if mismatch and flash_if_needed:
        emit(cb, "stage", "Flashing Proxmark firmware", progress=15)
        code, _ = run_cmd([pm3_flash_all], cb=cb, timeout=300)
        if code != 0:
            return CaptureResult(False, "Firmware flash failed.", run_dir, port=port)

        code, out = run_cmd([pm3_flash_all, "--list"], cb=cb)
        ports = parse_port_list(out)
        if not ports:
            return CaptureResult(False, "Proxmark did not reappear after flash.", run_dir)
        port = ports[0]

    emit(cb, "stage", "Detecting card", progress=20)
    uid = None
    atqa = "0200"
    sak = "98"
    for attempt in range(1, 8):
        emit(cb, "log", f"Card detect attempt {attempt}/7")
        code, search_out = run_cmd([proxmark_cli, port, "-c", "hf search"], cb=cb, timeout=90)
        found = "Valid ISO 14443-A tag found" in search_out or "MIFARE" in search_out
        if code == 0 and found:
            uid = parse_uid(search_out)
            atqa_m = re.search(r"ATQA:\s*([0-9A-Fa-f]{2})\s+([0-9A-Fa-f]{2})", search_out)
            if atqa_m:
                atqa = (atqa_m.group(2) + atqa_m.group(1)).upper()
            sak_m = re.search(r"SAK:\s*([0-9A-Fa-f]{2})", search_out)
            if sak_m:
                # Chameleon command path that worked in this lab expects 0x98 for this card family.
                _ = sak_m.group(1)  # intentionally not used for now
            break
        time.sleep(1)

    if not uid:
        return CaptureResult(False, "Card not detected. Re-seat card on PM3 antenna and retry.", run_dir, port=port)

    emit(cb, "log", f"Detected UID: {uid}")
    emit(cb, "stage", "Running key recovery + full read (autopwn)", progress=30)

    ks = card_size.lower().replace(" ", "")
    if ks not in {"mini", "1k", "2k", "4k"}:
        ks = "4k"

    cmd = [f"--{ks}", "--suffix", suffix, "-v"]
    merged_keys: list[str] = []
    merged_set: set[str] = set()
    if key_cache_file.exists():
        for line in key_cache_file.read_text(encoding="utf-8").splitlines():
            key = line.strip().upper()
            if re.fullmatch(r"[0-9A-F]{12}", key) and key not in merged_set:
                merged_set.add(key)
                merged_keys.append(key)
    if known_keys:
        for k in known_keys:
            key = k.strip().upper()
            if re.fullmatch(r"[0-9A-F]{12}", key) and key not in merged_set:
                merged_set.add(key)
                merged_keys.append(key)
    if merged_keys:
        emit(cb, "log", f"Using {len(merged_keys)} cached/user known keys to speed recovery")
        for k in merged_keys:
            cmd.extend(["-k", k.upper()])

    autopwn_cmd = "hf mf autopwn " + " ".join(cmd)
    code, auto_out = run_cmd([proxmark_cli, port, "-c", autopwn_cmd], cb=cb, timeout=1800)
    if code != 0:
        return CaptureResult(False, "Autopwn failed or timed out.", run_dir, port=port, uid=uid)

    paths = parse_paths(auto_out)
    recovered_keys = parse_recovered_keys(auto_out)
    key_file = copy_if_exists(paths["key_file"], run_dir)
    dump_file = copy_if_exists(paths["dump_file"], run_dir)
    dump_json = copy_if_exists(paths["dump_json"], run_dir)

    if not dump_file:
        return CaptureResult(False, "Autopwn finished but dump file was not found.", run_dir, port=port, uid=uid)

    if recovered_keys:
        # Cache recovered keys for faster future reads on cards from same deployment.
        final_keys = sorted(set(merged_keys + recovered_keys))
        key_cache_file.write_text("\n".join(final_keys) + "\n", encoding="utf-8")
        emit(cb, "log", f"Updated key cache: {key_cache_file}")

    emit(cb, "stage", "Decoding dump details", progress=92)
    view_log = run_dir / "decoded_view.txt"
    mad_log = run_dir / "decoded_mad.txt"

    code, view_out = run_cmd(
        [proxmark_cli, "-c", f"hf mf view -f {dump_file}"], cb=cb, timeout=180
    )
    view_log.write_text(view_out, encoding="utf-8")

    code, mad_out = run_cmd(
        [proxmark_cli, "-c", f"hf mf mad -f {dump_file} --force"], cb=cb, timeout=180
    )
    mad_log.write_text(mad_out, encoding="utf-8")

    chameleon_log: Optional[Path] = None
    chameleon_ok = False
    if program_chameleon:
        emit(cb, "stage", "Programming Chameleon Ultra", progress=96)
        anti_coll_payload = f"04{uid.lower()}{atqa.lower()}{sak.lower()}00"
        chameleon_steps = [
            ("hw connect", 20),
            ("hw mode -e", 20),
            (f"hw slot type -s {chameleon_slot} -t MIFARE_4096", 20),
            (f"hw slot init -s {chameleon_slot} -t MIFARE_4096", 20),
            (f"hw slot enable -s {chameleon_slot} --hf", 20),
            (f"hw slot change -s {chameleon_slot}", 20),
            (f"hf mf eload -f {dump_file}", 180),
            (f"hw raw -c HF14A_SET_ANTI_COLL_DATA -d {anti_coll_payload}", 20),
            ("hw raw -c MF1_SET_BLOCK_ANTI_COLL_MODE -d 01", 20),
            ("hw raw -c MF1_GET_EMULATOR_CONFIG", 20),
            ("hw raw -c HF14A_GET_ANTI_COLL_DATA", 20),
            ("hw raw -c MF1_READ_EMU_BLOCK_DATA -d 0001", 20),
            ("hw raw -c MF1_READ_EMU_BLOCK_DATA -d 0301", 20),
            ("hw raw -c MF1_READ_EMU_BLOCK_DATA -d 4001", 20),
            ("hw raw -c MF1_READ_EMU_BLOCK_DATA -d ff01", 20),
            (f"hw slot nick -s {chameleon_slot} --hf -n {chameleon_nick}", 20),
            ("hw slot store", 20),
            ("hw slot list --short", 20),
            ("exit", 20),
        ]
        code, c_out, tty_ok = run_chameleon_tty_sequence(
            chameleon_cli,
            steps=chameleon_steps,
            cb=cb,
            timeout_total=420,
        )
        chameleon_log = run_dir / "chameleon_programming.log"
        chameleon_log.write_text(c_out, encoding="utf-8")
        # script(1)/pty wrappers can return non-zero even on successful interactive runs.
        chameleon_ok = (
            tty_ok
            and
            "Load success" in c_out
            and ("Chameleon Ultra connected" in c_out or "connected" in c_out.lower())
            and "HF14A_GET_ANTI_COLL_DATA" in c_out
        )
        if not chameleon_ok:
            emit(cb, "error", "Chameleon programming sequence did not confirm success. See chameleon_programming.log")

    report = {
        "ok": True,
        "timestamp": datetime.now().isoformat(),
        "port": port,
        "uid": uid,
        "card_size": ks,
        "suffix": suffix,
        "files": {
            "dump_file": str(dump_file) if dump_file else None,
            "dump_json": str(dump_json) if dump_json else None,
            "key_file": str(key_file) if key_file else None,
            "decoded_view": str(view_log),
            "decoded_mad": str(mad_log),
            "chameleon_log": str(chameleon_log) if chameleon_log else None,
        },
        "recovered_keys_count": len(recovered_keys),
        "key_cache_file": str(key_cache_file),
        "chameleon": {
            "requested": program_chameleon,
            "slot": chameleon_slot if program_chameleon else None,
            "nick": chameleon_nick if program_chameleon else None,
            "anti_coll_payload": anti_coll_payload if program_chameleon else None,
            "ok": chameleon_ok if program_chameleon else None,
        },
    }
    report_file = run_dir / "capture_report.json"
    report_file.write_text(json.dumps(report, indent=2), encoding="utf-8")

    emit(cb, "stage", "Complete", progress=100)
    return CaptureResult(
        (True if (not program_chameleon or chameleon_ok) else False),
        ("Capture complete." if (not program_chameleon or chameleon_ok) else "Capture complete; Chameleon step failed verification."),
        run_dir,
        port=port,
        uid=uid,
        dump_file=dump_file,
        dump_json_file=dump_json,
        key_file=key_file,
        view_log=view_log,
        mad_log=mad_log,
        chameleon_log=chameleon_log,
        report_file=report_file,
    )


def _cli() -> int:
    parser = argparse.ArgumentParser(description="Read-only Proxmark3 card capture automation")
    parser.add_argument("--out-dir", default=str(Path(__file__).resolve().parent / CARD_COPIES_DIR_NAME))
    parser.add_argument("--suffix", default="auto")
    parser.add_argument("--size", default="4k", choices=["mini", "1k", "2k", "4k"])
    parser.add_argument("--no-flash", action="store_true")
    parser.add_argument("--key", action="append", default=[], help="Known 6-byte key hex (12 chars)")
    parser.add_argument("--chameleon", action="store_true", help="Also program Chameleon Ultra after capture")
    parser.add_argument("--chameleon-slot", type=int, default=8)
    parser.add_argument("--chameleon-nick", default="testcard")
    parser.add_argument("--pm3-client", default="", help="Optional path override for proxmark3 client")
    parser.add_argument("--pm3-flash-all", default="", help="Optional path override for pm3-flash-all")
    parser.add_argument("--chameleon-cli", default="", help="Optional path override for chameleon-cli")
    parser.add_argument("--install-missing-tools", action="store_true", help="Attempt tool installation before capture")
    args = parser.parse_args()

    def cb(evt: dict) -> None:
        msg = evt.get("message", "")
        print(msg)

    tool_overrides = {
        "proxmark_cli": args.pm3_client.strip(),
        "pm3_flash_all": args.pm3_flash_all.strip(),
        "chameleon_cli": args.chameleon_cli.strip(),
    }
    if args.install_missing_tools:
        install_missing_tools(
            base_dir=Path(__file__).resolve().parent,
            include_chameleon=args.chameleon,
            overrides=tool_overrides,
            cb=cb,
        )

    result = run_capture(
        out_base_dir=Path(args.out_dir),
        suffix=args.suffix,
        card_size=args.size,
        known_keys=args.key or None,
        flash_if_needed=not args.no_flash,
        program_chameleon=args.chameleon,
        chameleon_slot=args.chameleon_slot,
        chameleon_nick=args.chameleon_nick,
        tool_overrides=tool_overrides,
        cb=cb,
    )

    print(json.dumps({
        "ok": result.ok,
        "message": result.message,
        "run_dir": str(result.run_dir),
        "uid": result.uid,
        "report_file": str(result.report_file) if result.report_file else None,
    }, indent=2))
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(_cli())
