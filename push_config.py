#!/usr/bin/env python3
"""
push_config.py

Push the config prepared by switch_rename_prep.py, one device at a time.
For each device it shows the config block and asks before changing anything.

Usage
  python3 push_config.py <output-folder>/apply.txt
  python3 push_config.py <output-folder>/rollback.txt     # to back out

For each device:
  1. Shows the device name, IP, OS, renames and the full config block.
  2. Asks: [y] apply  [n] skip  [q] quit.  Default is skip.
  3. Connects and checks the device's prompt matches the expected name.
  4. Pushes the block, checks the output for CLI errors.
     IOS-XR: errors -> 'abort' (nothing committed); clean -> 'commit'.
  5. If it went in cleanly, asks whether to save (not needed on XR).

Every decision and all device output is written to push_log_<time>.txt
next to the input file. A summary is printed at the end.

Requires: netmiko >= 4  (pip install netmiko)
"""

import argparse
import getpass
import re
import sys
from datetime import datetime
from pathlib import Path

try:
    import readline  # noqa: F401 - gives input() proper backspace/arrow editing
except ImportError:  # not available on Windows
    pass

from netmiko import ConnectHandler
from netmiko.exceptions import (
    NetmikoAuthenticationException,
    NetmikoTimeoutException,
)

READ_TIMEOUT = 120

# "! LEAF1  (192.168.0.11, cisco_nxos)" written by switch_rename_prep.py
HEADER_RE = re.compile(r"^!\s+(\S+)\s+\((\S+),\s*(\S+)\)\s*$")
BANNER_RE = re.compile(r"^banner\s+\S+\s+(\S)\s*$")
# CLI errors: '% Invalid input', '% Incomplete command', '% Failed to commit',
# 'ERROR: ...'. Syslog messages ('%LINK-3-UPDOWN') have no space after the %.
ERROR_RE = re.compile(r"^\s*(% \S|ERROR:|Syntax error)", re.M)


# --------------------------------------------------------------------------- #
# Parse apply.txt / rollback.txt
# --------------------------------------------------------------------------- #
def parse_config_file(path):
    """Return a list of devices: {name, ip, os, renames, block, commands}.
    'block' is the config exactly as in the file (for display); 'commands'
    is what is sent - without 'configure terminal', 'end' and 'commit',
    which netmiko handles."""
    devices, cur = [], None
    in_block, banner_delim = False, None

    for raw in Path(path).read_text().splitlines():
        line = raw.rstrip()

        if in_block:
            cur["block"].append(line)
            if banner_delim:                       # banner text: keep as-is
                if line.strip() == banner_delim:
                    banner_delim = None
                continue
            bm = BANNER_RE.match(line)
            if bm:
                banner_delim = bm.group(1)
                continue
            if line.strip() == "end":
                in_block = False
            continue

        m = HEADER_RE.match(line)
        if m:
            cur = {"name": m.group(1), "ip": m.group(2), "os": m.group(3),
                   "renames": "", "block": []}
            devices.append(cur)
            continue
        if cur is None:
            continue
        if line.startswith("! Renames:"):
            cur["renames"] = line.split(":", 1)[1].strip()
        elif line.strip() == "configure terminal":
            in_block = True
            cur["block"].append(line)

    for d in devices:
        d["commands"] = [l for l in d["block"]
                         if l.strip() not in ("configure terminal", "end",
                                              "commit")]
    return [d for d in devices if d["commands"]]


# --------------------------------------------------------------------------- #
# Device actions
# --------------------------------------------------------------------------- #
def prompt_host(prompt: str) -> str:
    """'LEAF1#' -> 'LEAF1', 'RP/0/RSP0/CPU0:PE1#' -> 'PE1'."""
    return prompt.split(":")[-1].strip().rstrip("#>").strip()


def push(conn, dev):
    """Send the commands. Returns (output, ok)."""
    cmds = dev["commands"]
    # Banner text is not echoed back like a normal command, so netmiko's
    # per-command echo check is turned off when the block has a banner.
    has_banner = any(BANNER_RE.match(c) for c in cmds)

    if dev["os"] == "cisco_xr":
        out = conn.send_config_set(cmds, cmd_verify=not has_banner,
                                   exit_config_mode=False,
                                   read_timeout=READ_TIMEOUT)
        if ERROR_RE.search(out):
            out += "\n" + conn.send_command_timing("abort")
            return out + "\n[errors found - 'abort' sent, nothing committed]", False
        out += "\n" + conn.commit()
        conn.exit_config_mode()
        return out, not ERROR_RE.search(out)

    out = conn.send_config_set(cmds, cmd_verify=not has_banner,
                               read_timeout=READ_TIMEOUT)
    return out, not ERROR_RE.search(out)


# Progress bar line: '[#####       ] 37%'. Matched on the '] NN%' part so
# anything after it on the line does not matter.
PROGRESS_RE = re.compile(r"\]\s*(\d{1,3})%")
# Terminal control codes (colour, reverse video, cursor moves) and other
# non-printing characters some devices put in the save output.
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[@-_]|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def trim_progress(output: str) -> str:
    """Cut 'copy run start' progress output down to the 1% and 100% lines.
    NX-OS redraws a progress bar ('[####   ] 37%') many times, often with
    carriage returns and terminal control codes. Other lines are kept. If
    there is no 1% line, the first progress line is kept instead, so the
    start is still shown."""
    clean = re.sub(r"\x08+", "\n", output.replace("\r", "\n"))  # backspaces
    clean = ANSI_RE.sub("", clean)
    clean = re.sub(r"(\]\s*\d{1,3}%)", r"\1\n", clean)  # one bar per line
    lines = [l.rstrip() for l in clean.split("\n") if l.strip()]
    progress = [i for i, l in enumerate(lines) if PROGRESS_RE.search(l)]
    if not progress:
        return output
    keep = {i for i in progress
            if PROGRESS_RE.search(lines[i]).group(1) in ("1", "100")}
    if not any(PROGRESS_RE.search(lines[i]).group(1) == "1" for i in keep):
        keep.add(progress[0])
    out, last = [], None
    for i, l in enumerate(lines):
        if i in progress and i not in keep:
            continue
        if l != last:                     # drop repeated identical lines
            out.append(l)
        last = l
    return "\n".join(out)


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def ask(prompt, choices, default):
    while True:
        val = input(prompt).strip().lower() or default
        if val in choices:
            return val
        print(f"  Please answer one of: {', '.join(choices)}")


def main():
    ap = argparse.ArgumentParser(
        description="Push apply.txt (or rollback.txt) from "
                    "switch_rename_prep.py, asking before each device.")
    ap.add_argument("file", nargs="?", help="apply.txt or rollback.txt")
    args = ap.parse_args()

    path = args.file or input("Config file to push (apply.txt / "
                              "rollback.txt): ").strip()
    if not path or not Path(path).is_file():
        sys.exit(f"File not found: {path}")

    devices = parse_config_file(path)
    if not devices:
        sys.exit(f"No device blocks found in {path}")

    print(f"\n{len(devices)} device(s) in {path}:")
    for d in devices:
        print(f"  {d['name']:<30} {d['ip']:<16} {d['os']:<11} "
              f"{len(d['commands'])} line(s)")

    username = input("\nUsername : ").strip()
    password = getpass.getpass("Password : ")

    log_path = Path(path).parent / \
        f"push_log_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
    log = log_path.open("w")

    def logw(text=""):
        log.write(text + "\n")
        log.flush()

    logw(f"push_config.py  {datetime.now():%Y-%m-%d %H:%M:%S}  file={path}  "
         f"user={username}")
    results = []

    for i, dev in enumerate(devices, 1):
        bar = "=" * 70
        print(f"\n{bar}\n[{i}/{len(devices)}] {dev['name']}  "
              f"({dev['ip']}, {dev['os']})")
        if dev["renames"]:
            print(f"Renames: {dev['renames']}")
        print(bar)
        print("\n".join(dev["block"]))
        print(bar)

        logw(f"\n{bar}\n{dev['name']} ({dev['ip']}, {dev['os']})\n{bar}")
        logw("\n".join(dev["block"]))

        choice = ask(f"Apply to {dev['name']}? [y]es / [n]o skip / [q]uit "
                     f"(default n): ", ("y", "n", "q"), "n")
        if choice == "q":
            logw("QUIT by user")
            results.append((dev["name"], "not done (quit)"))
            for rest in devices[i:]:
                results.append((rest["name"], "not done (quit)"))
            break
        if choice == "n":
            logw("SKIPPED by user")
            results.append((dev["name"], "skipped"))
            continue

        try:
            conn = ConnectHandler(device_type=dev["os"], host=dev["ip"],
                                  username=username, password=password,
                                  conn_timeout=20)
        except (NetmikoAuthenticationException, NetmikoTimeoutException,
                Exception) as e:  # noqa: BLE001 - report and carry on
            err = str(e).splitlines()[0] if str(e) else type(e).__name__
            print(f"  ERROR connecting: {err}")
            logw(f"CONNECT FAILED: {err}")
            results.append((dev["name"], "unreachable"))
            continue

        try:
            host = prompt_host(conn.find_prompt())
            if host.lower() != dev["name"].lower():
                print(f"  WARNING: device prompt is '{host}', "
                      f"expected '{dev['name']}'")
                logw(f"PROMPT MISMATCH: '{host}'")
                if ask("  Continue on this device anyway? [y/N]: ",
                       ("y", "n"), "n") != "y":
                    logw("SKIPPED after prompt mismatch")
                    results.append((dev["name"], "skipped (wrong device?)"))
                    continue

            print("  Pushing ...")
            out, ok = push(conn, dev)
            print(out)
            logw("--- device output ---")
            logw(out)

            if not ok:
                print("\n  ERRORS in the output above. Check the device. "
                      "Use rollback.txt to back out if needed.")
                logw("RESULT: ERRORS")
                results.append((dev["name"], "ERRORS - check"))
                continue

            status = "applied"
            if dev["os"] != "cisco_xr":
                if ask("  Applied cleanly. Save config (write memory)? "
                       "[Y/n]: ", ("y", "n"), "y") == "y":
                    save_out = trim_progress(conn.save_config())
                    print(save_out)
                    logw("--- save ---")
                    logw(save_out)
                    status = "applied + saved"
                else:
                    status = "applied, NOT saved"
            else:
                status = "applied (committed)"
            print(f"  {status}")
            logw(f"RESULT: {status}")
            results.append((dev["name"], status))
        except Exception as e:  # noqa: BLE001 - report and carry on
            err = str(e).splitlines()[0] if str(e) else type(e).__name__
            print(f"  ERROR: {err}")
            logw(f"ERROR: {err}")
            results.append((dev["name"], f"ERROR - {err}"))
        finally:
            conn.disconnect()

    print("\nSummary")
    logw("\nSummary")
    for name, status in results:
        line = f"  {name:<30} {status}"
        print(line)
        logw(line)
    log.close()
    print(f"\nLog: {log_path}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("\nAborted.")
