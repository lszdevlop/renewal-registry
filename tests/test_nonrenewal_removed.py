#!/usr/bin/env python3
"""The non-renewal loss statistic is fully removed; old ledger data is left alone."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from test_upload_streaming_queue import SOURCE, load_sandbox_server


def request(base: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(base + path, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode()
        try:
            return exc.code, json.loads(body)
        except json.JSONDecodeError:
            return exc.code, {"raw": body}


def static_checks() -> None:
    assert not (SOURCE / "nonrenewal_loss.py").exists()
    for name in ("server.py", "renewal_cli.py", "finance_metrics.py"):
        text = (SOURCE / name).read_text(encoding="utf-8")
        assert "LossStore" not in text and "nonrenewal" not in text.replace('"nonrenewal-change"', ""), name
    html = (SOURCE / "index.html").read_text(encoding="utf-8")
    for token in ("损失", "nonrenewal", "computeNonrenewalLoss", "/api/nonrenewal-loss"):
        assert token not in html, token
    assert html.count('class="kpi-card ') == 3, "three profit cards remain"


def main() -> None:
    static_checks()
    root, server = load_sandbox_server()
    try:
        catalog = {"version": 1, "default": "team.test",
                   # No Team billing day: deleting must no longer depend on it.
                   "domains": [{"id": "team.test", "label": "team.test"}]}
        (root / "data/domain_catalog.json").write_text(json.dumps(catalog), encoding="utf-8")
        old_ledger = json.dumps({"enabled_at": "2026-09-12T00:00:00+00:00", "events": [{"event_id": "old"}]})
        (root / "data/nonrenewal_loss.json").write_text(old_ledger, encoding="utf-8")
        domain = root / "data/domains/team.test"
        domain.mkdir(parents=True)
        old_events = [{"event_id": "old", "amount_cny": "12.34"}]
        members = [
            {"id": "m1", "username": "NoPrice", "email": "m1@example.invalid", "payments": []},
            {"id": "m2", "username": "Second", "email": "m2@example.invalid", "price": 260, "payments": []},
            {"id": "m3", "username": "Third", "email": "m3@example.invalid", "price": 260, "payments": []},
        ]
        (domain / "members.json").write_text(json.dumps(
            {"meta": {"domain": "team.test"}, "members": members, "loss_events": old_events}), encoding="utf-8")

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        try:
            status, _ = request(base, "/api/nonrenewal-loss")
            assert status == 404, status

            status, body = request(base, "/api/delete-member", {"domain": "team.test", "id": "m1"})
            assert status == 200 and body["ok"] is True, (status, body)
            assert "loss_event" not in body, body
            assert body["member_count"] == 2, body
            saved = json.loads((domain / "members.json").read_text(encoding="utf-8"))
            assert [m["id"] for m in saved["members"]] == ["m2", "m3"], saved
            assert saved["loss_events"] == old_events, "old ledger rows stay in the roster file"
            assert (root / "data/nonrenewal_loss.json").read_text(encoding="utf-8") == old_ledger

            # The retired ledger rows hold deleted members' emails: kept on disk, never served.
            status, body = request(base, "/api/bootstrap")
            assert status == 200, (status, body)
            assert "loss_events" not in body["data"]["team.test"], body["data"]["team.test"].keys()
            assert [m["id"] for m in body["data"]["team.test"]["members"]] == ["m2", "m3"], body
            assert "m1@example.invalid" not in json.dumps(body), "deleted member's email is not served"
            status, body = request(base, "/api/data?domain=team.test")
            assert status == 200 and "loss_events" not in body["data"], (status, body.get("data", {}).keys())
            assert saved["loss_events"] == old_events

            status, body = request(base, "/api/finance-summary?force=1")
            assert status == 200, (status, body)
            assert body.get("schema_version") == 3, body
            assert "nonrenewal_loss" not in body["totals"], body
            assert not {"nonrenewal_count", "nonrenewal_enabled_at"} & body.keys(), body
        finally:
            httpd.shutdown()
            httpd.server_close()

        cli = subprocess.run([sys.executable, str(root / "renewal_cli.py"), "--domain", "team.test", "remove", "m2"],
                             cwd=root, capture_output=True, text=True, timeout=30)
        assert cli.returncode == 0, cli.stderr
        assert "loss_events" not in cli.stdout and "已删除 1 人" in cli.stdout, cli.stdout
        saved = json.loads((domain / "members.json").read_text(encoding="utf-8"))
        assert [m["id"] for m in saved["members"]] == ["m3"], saved
        assert saved["loss_events"] == old_events
    finally:
        shutil.rmtree(root, ignore_errors=True)
    print("PASS non-renewal loss removed: no card/column/API, plain deletes, old data untouched and never served")


if __name__ == "__main__":
    main()
