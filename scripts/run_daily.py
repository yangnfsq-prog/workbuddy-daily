#!/usr/bin/env python3
"""WorkBuddy daily automation runner.

Starts a local workbuddy2api proxy from the restored account session, then:
  1. checks today's WorkBuddy daily check-in and claims it when unchecked;
  2. advances the cat-travel state machine (depart / wait / claim);
  3. writes a sanitized docs/status.json for the GitHub Pages dashboard.

Privacy: tokens, account ids, nicknames, balances and local paths never enter
status.json. Account ids and tokens stay inside the runner process only.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
STATUS_PATH = DOCS / "status.json"
PORT = int(os.environ.get("WORKBUDDY_PROXY_PORT", "8787"))
BASE = os.environ.get("WORKBUDDY_PROXY_URL", f"http://127.0.0.1:{PORT}")
# When the long-lived local proxy already owns the WorkBuddy session, reuse it
# instead of starting a second process with the same credentials. Two proxies
# sharing one token family can make the provider revoke both.
USE_EXISTING = os.environ.get("WORKBUDDY_USE_EXISTING", "") == "1"
BEIJING = timezone(timedelta(hours=8))


def api(method: str, path: str, body=None, timeout: float = 60.0):
    """Call the local admin/API server and return (status_code, json_or_error)."""
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Accept", "application/json")
    req.add_header("X-Account-Manager", "1")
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


def start_proxy() -> subprocess.Popen:
    cmd = [
        sys.executable,
        "-m",
        "codebuddy_proxy",
        "--desensitize",
        "--host",
        "127.0.0.1",
        "--port",
        str(PORT),
        "--log-file",
        "/tmp/workbuddy-proxy.jsonl",
    ]
    return subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def wait_until_ready(deadline: float = 90.0):
    end = time.time() + deadline
    last: dict = {}
    while time.time() < end:
        code, body = api("GET", "/health", timeout=5.0)
        if isinstance(body, dict):
            last = body
        if code == 200 and isinstance(body, dict) and body.get("authenticated") is True:
            return True, last
        time.sleep(2.0)
    return False, last


def read_accounts() -> list[dict]:
    code, body = api("GET", "/admin/api/accounts")
    if code != 200 or not isinstance(body, dict):
        return []
    return [a for a in body.get("accounts", []) if isinstance(a, dict) and a.get("id")]


def sanitize_checkin(value) -> dict:
    if not isinstance(value, dict):
        return {"status": "unknown", "checked": None}
    out = {
        "status": value.get("status"),
        "checked": value.get("checked"),
        "date": value.get("date"),
    }
    if value.get("error"):
        out["error"] = str(value["error"])[:120]
    return out


def run_daily() -> int:
    started = datetime.now(BEIJING).isoformat(timespec="seconds")
    result: dict = {
        "service": "workbuddy-daily",
        "updated_at": started,
        "ok": False,
        "accounts": [],
    }
    proc: subprocess.Popen | None = None
    try:
        if not USE_EXISTING:
            proc = start_proxy()
        ready, health = wait_until_ready()
        if not ready:
            raise RuntimeError("proxy not authenticated: " + json.dumps(health, ensure_ascii=False)[:300])

        accounts = read_accounts()
        if not accounts:
            raise RuntimeError("no WorkBuddy account restored from secret")

        any_ok = False
        for index, account in enumerate(accounts, 1):
            aid = account["id"]
            entry: dict = {"label": f"WorkBuddy CN #{index}"}

            # --- daily check-in -------------------------------------------------
            code, state = api("GET", f"/admin/api/accounts/{aid}/checkin-status", timeout=45.0)
            if code != 200 or not isinstance(state, dict):
                entry["checkin"] = {"status": "error", "checked": None, "action": "status_failed"}
            else:
                if state.get("status") == "unchecked":
                    code, claimed = api("POST", f"/admin/api/accounts/{aid}/checkin", timeout=60.0)
                    if code == 200 and isinstance(claimed, dict):
                        entry["checkin"] = sanitize_checkin(claimed)
                        entry["checkin"]["action"] = "claimed"
                    else:
                        entry["checkin"] = sanitize_checkin(state)
                        entry["checkin"]["action"] = "claim_failed"
                else:
                    entry["checkin"] = sanitize_checkin(state)
                    entry["checkin"]["action"] = "already_done" if state.get("status") == "checked" else "status_only"
            if entry["checkin"].get("status") == "checked":
                any_ok = True

            # --- cat travel state machine --------------------------------------
            code, travel = api("POST", f"/admin/api/accounts/{aid}/travel", timeout=60.0)
            if code == 200 and isinstance(travel, dict):
                entry["travel"] = {
                    k: travel.get(k)
                    for k in ("ok", "state", "action", "error", "daily_limit_reached", "reward_credit")
                    if travel.get(k) is not None
                }
            else:
                entry["travel"] = {"ok": False, "error": f"http_{code}"}

            result["accounts"].append(entry)

        result["ok"] = any_ok
        if any(a["travel"].get("error") == "no_buddy" for a in result["accounts"] if isinstance(a.get("travel"), dict)):
            result["note"] = "猫猫旅行暂不可用：该账号尚未领养猫猫（上游返回 no_buddy），请在 WorkBuddy 成长中心领养后再试。"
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

    DOCS.mkdir(parents=True, exist_ok=True)
    STATUS_PATH.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(run_daily())
