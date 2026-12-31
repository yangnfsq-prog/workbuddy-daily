#!/usr/bin/env python3
"""WorkBuddy daily automation on the maintained WorkBuddy2API Panel (Go).

The workflow restores the account auth file and downloads the panel binary
into ./panel, then runs this script. The script:

  1. writes a loopback-only panel config (API key from the secret);
  2. starts the panel and waits until the restored account is healthy;
  3. runs today's check-in for each account through the panel API;
  4. triggers one cat-travel sweep and reads its outcome from the panel log;
  5. writes a sanitized docs/status.json for the GitHub Pages dashboard;
  6. stops the panel before exiting.

Secrets (API key, account auth files, UIDs, nicknames, balances) never enter
status.json.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
STATUS_PATH = DOCS / "status.json"
PANEL_DIR = Path(os.environ.get("WORKBUDDY_PANEL_DIR", str(ROOT / "panel"))).resolve()
PORT = int(os.environ.get("WORKBUDDY_PANEL_PORT", "8787"))
BASE = f"http://127.0.0.1:{PORT}"
API_KEY = os.environ.get("WORKBUDDY_API_KEY", "").strip()
PANEL_LOG = PANEL_DIR / "panel-run.log"
BEIJING = timezone(timedelta(hours=8))


def api(method: str, path: str, body=None, timeout: float = 60.0):
    """Call the local panel API and return (status_code, json_or_error)."""
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Accept", "application/json")
    if API_KEY:
        req.add_header("Authorization", "Bearer " + API_KEY)
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            try:
                return resp.status, json.loads(raw)
            except ValueError:
                return resp.status, {"raw": raw[:300]}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace") if exc.fp else ""
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, {"detail": raw[:300]}
    except Exception as exc:  # noqa: BLE001 - report, never crash silently
        return 0, {"error": f"{type(exc).__name__}: {exc}"[:300]}


def write_config() -> None:
    """Build config.json from the shipped example, keeping defaults intact."""
    example = json.loads((PANEL_DIR / "config.example.json").read_text(encoding="utf-8"))
    example["listen"] = f"127.0.0.1:{PORT}"
    example["api_key"] = API_KEY
    example["state_file"] = "./data/state.json"
    example["auth_dir"] = "./auths"
    # This runner drives check-in and travel explicitly through the panel API.
    # Turn the panel's own timers off so nothing runs twice in one session.
    sched = example.setdefault("schedule", {})
    for key in (
        "checkin_enabled",
        "travel_enabled",
        "activity_enabled",
        "web_activity_enabled",
        "growth_enabled",
        "task_sweep_enabled",
        "keepalive_enabled",
        "balance_refresh_enabled",
    ):
        sched[key] = False
    example.setdefault("update", {})["auto_enabled"] = False
    (PANEL_DIR / "config.json").write_text(
        json.dumps(example, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def start_panel():
    env = dict(os.environ)
    env["WB2A_NO_BROWSER"] = "1"
    log_file = open(PANEL_LOG, "wb")
    exe = PANEL_DIR / ("wb2api.exe" if os.name == "nt" else "wb2api")
    proc = subprocess.Popen(
        [str(exe)],
        cwd=str(PANEL_DIR),
        stdout=log_file,
        stderr=subprocess.STDOUT,
        env=env,
    )
    return proc, log_file


def wait_healthy(proc, deadline_seconds: float = 150.0) -> tuple[bool, dict]:
    end = time.time() + deadline_seconds
    last: dict = {}
    while time.time() < end:
        if proc.poll() is not None:
            return False, {"error": f"panel exited early with code {proc.returncode}"}
        code, body = api("GET", "/healthz", timeout=5.0)
        if isinstance(body, dict):
            last = body
        if code == 200 and isinstance(body, dict) and body.get("healthy", 0) >= 1:
            return True, last
        time.sleep(2.0)
    return False, last


def map_checkin(result) -> dict:
    if not isinstance(result, dict):
        return {"status": "error", "checked": None, "action": "failed"}
    state = result.get("checkin_state") or ("checked" if result.get("checkin_done") else "failed")
    message = result.get("checkin_message") or ""
    if state == "checked":
        out = {"status": "checked", "checked": True, "action": "claimed"}
    elif state == "already":
        out = {"status": "checked", "checked": True, "action": "already_done"}
    elif state == "pending":
        out = {"status": "checking", "checked": None, "action": "pending"}
    elif state == "skipped":
        out = {"status": "unchecked", "checked": False, "action": "skipped"}
    else:
        out = {"status": "error", "checked": None, "action": "failed"}
    if message and state not in ("checked", "already"):
        out["error"] = str(message)[:160]
    return out


def parse_travel_line(line: str, uid: str):
    """Return a travel status from one panel log line, or None when unrelated."""
    if "travel " not in line or uid[:8] not in line:
        return None
    match = re.search(r"travel\s+.+?:\s+(.*)$", line)
    if not match:
        return None
    msg = match.group(1).strip()
    if msg.startswith("adopt skipped"):
        return {"ok": True, "action": "adopt_skipped", "state": "idle"}
    if msg.startswith("adopt ok"):
        return {"ok": True, "action": "adopted", "state": "idle"}
    if msg.startswith("depart ok"):
        return {"ok": True, "action": "departed", "state": "traveling"}
    if msg.startswith("claim ok"):
        out = {"ok": True, "action": "claimed", "state": "idle"}
        reward = re.search(r"reward=(-?\d+(?:\.\d+)?)", msg)
        if reward:
            value = float(reward.group(1))
            out["reward_credit"] = int(value) if value.is_integer() else value
        return out
    if "skip (traveling" in msg:
        return {"ok": True, "action": "traveling", "state": "traveling"}
    if "skip (daily limit" in msg:
        return {"ok": True, "action": "daily_limit", "state": "idle"}
    if "skip (unknown state" in msg:
        return {"ok": True, "action": "idle", "state": "unknown"}
    return {"ok": False, "error": "unknown"}


def read_travel_states(uids: list[str]) -> dict[str, dict]:
    try:
        text = PANEL_LOG.read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    lines = text.splitlines()
    states: dict[str, dict] = {}
    for uid in uids:
        found = None
        for line in lines:
            parsed = parse_travel_line(line, uid)
            if parsed is not None:
                found = parsed
        states[uid] = found or {"ok": None, "state": "unknown"}
    return states


def _points_of(account: dict) -> dict:
    """Project the panel overview's credit fields into the public points shape."""
    def number(value):
        return isinstance(value, (int, float)) and not isinstance(value, bool)

    available = account.get("credits") if isinstance(account, dict) else None
    total = account.get("credits_total") if isinstance(account, dict) else None
    out: dict = {"available": None}
    if number(available):
        out["available"] = int(available) if float(available).is_integer() else round(float(available), 2)
    if number(total) and total > 0:
        out["total"] = int(total) if float(total).is_integer() else round(float(total), 2)
    return out


def run_daily() -> int:
    started = datetime.now(BEIJING).isoformat(timespec="seconds")
    result: dict = {"service": "workbuddy-daily", "updated_at": started, "ok": False, "accounts": []}
    proc = None
    log_file = None
    try:
        if not API_KEY:
            raise RuntimeError("missing WORKBUDDY_API_KEY")

        write_config()
        proc, log_file = start_panel()

        ready, health = wait_healthy(proc)
        if not ready:
            raise RuntimeError("panel not healthy: " + json.dumps(health, ensure_ascii=False)[:300])

        code, overview = api("GET", "/panel/api/overview", timeout=30.0)
        accounts = overview.get("accounts", []) if isinstance(overview, dict) else []
        accounts = [a for a in accounts if isinstance(a, dict) and a.get("uid")]
        if not accounts:
            raise RuntimeError("no WorkBuddy account restored from secret")

        any_ok = False
        uids: list[str] = []
        for index, account in enumerate(accounts, 1):
            uid = str(account["uid"])
            uids.append(uid)
            # Points balance from the panel overview (public dashboard value).
            entry: dict = {"label": f"WorkBuddy CN #{index}", "points": _points_of(account)}

            code, checkin = api(
                "POST", "/panel/api/accounts/" + urllib.parse.quote(uid, safe="") + "/checkin", timeout=60.0
            )
            entry["checkin"] = map_checkin(checkin if code == 200 else None)
            if code != 200:
                entry["checkin"]["error"] = f"http_{code}"
            if entry["checkin"].get("status") == "checked":
                any_ok = True
            result["accounts"].append(entry)

        # One sweep walks every account: adopt -> depart -> claim depending on state.
        code, sweep = api("POST", "/panel/api/travel_all", timeout=30.0)
        if code != 200:
            for entry in result["accounts"]:
                entry["travel"] = {"ok": False, "error": f"trigger_http_{code}"}
        else:
            deadline = time.time() + 50.0
            states: dict[str, dict] = {}
            while time.time() < deadline:
                states = read_travel_states(uids)
                if all(state.get("ok") is not None for state in states.values()):
                    break
                time.sleep(2.0)
            for entry, uid in zip(result["accounts"], uids):
                entry["travel"] = states.get(uid, {"ok": None, "state": "unknown"})

        # Refresh balances once after check-in/travel so the dashboard shows the latest points.
        code, fresh = api("GET", "/panel/api/overview", timeout=30.0)
        fresh_by_uid = {}
        if code == 200 and isinstance(fresh, dict):
            for acc in fresh.get("accounts", []):
                if isinstance(acc, dict) and acc.get("uid"):
                    fresh_by_uid[str(acc["uid"])] = _points_of(acc)
        for entry, uid in zip(result["accounts"], uids):
            if uid in fresh_by_uid:
                entry["points"] = fresh_by_uid[uid]

        result["ok"] = any_ok
        actions = [a.get("travel", {}).get("action") for a in result["accounts"]]
        if "adopt_skipped" in actions:
            result["note"] = "新账号尚未达到猫猫领养条件，活跃度达标后会自动领养并开始旅行。"
    except Exception as exc:  # noqa: BLE001
        result["ok"] = False
        result["error"] = f"{type(exc).__name__}: {exc}"[:300]
    finally:
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=10)
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
        if log_file is not None:
            try:
                log_file.close()
            except Exception:  # noqa: BLE001
                pass

    DOCS.mkdir(parents=True, exist_ok=True)
    STATUS_PATH.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(run_daily())
