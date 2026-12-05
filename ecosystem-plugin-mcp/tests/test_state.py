"""Tests for atomic state stores, CAS approvals, 3-strike ledger, and process leases."""

from __future__ import annotations

from datetime import timedelta
import json
import os
from pathlib import Path
import stat

import pytest

from ecosystem_plugin_mcp.state import (
    DispatchLedger,
    MutationApprovalStore,
    PluginConfigStore,
    ProcessLeaseManager,
    StateConflictError,
    StateValidationError,
    UiPrefsStore,
    append_audit_jsonl,
    atomic_write_json,
    utc_now,
)


def test_atomic_write_json_sets_0600_and_append_audit(tmp_path: Path) -> None:
    target = tmp_path / "state" / "sample.json"
    atomic_write_json(target, {"ok": True})
    assert json.loads(target.read_text(encoding="utf-8")) == {"ok": True}
    if os.name == "posix":
        assert stat.S_IMODE(target.stat().st_mode) == 0o600

    append_audit_jsonl(tmp_path / "state", {"action": "test"})
    audit_path = tmp_path / "state" / "audit.jsonl"
    assert audit_path.is_file()
    if os.name == "posix":
        assert stat.S_IMODE(audit_path.stat().st_mode) == 0o600


def test_plugin_config_cas_and_helper_secret_guard(tmp_path: Path) -> None:
    store = PluginConfigStore(tmp_path)
    cfg = store.load()
    assert cfg["poll_interval"] == "1m"
    assert cfg["small_helper"]["mode"] == "off"
    assert cfg["state_revision"] == 1

    updated = store.set_poll_interval("5m", expected_revision=1)
    assert updated["state_revision"] == 2
    assert updated["poll_interval"] == "5m"

    with pytest.raises(StateConflictError):
        store.set_poll_interval("15m", expected_revision=1)

    with pytest.raises(StateValidationError):
        store.configure_helper(
            mode="triage_preview",
            provider="openai_compatible",
            endpoint="https://openrouter.ai/api/v1",
            model_id="small-model",
            credential_env="sk-" + "rawsecrettoken123456",
            expected_revision=2,
        )

    with pytest.raises(StateValidationError):
        store.configure_helper(
            mode="triage_preview",
            provider="openai_compatible",
            endpoint="https://user:pass@example.com/v1",
            model_id="small-model",
            credential_env="OPENROUTER_API_KEY",
            expected_revision=2,
        )

    ok_cfg = store.configure_helper(
        mode="triage_preview",
        provider="openai_compatible",
        endpoint="http://127.0.0.1:11434/v1",
        model_id="qwen-local",
        credential_env="LOCAL_HELPER_KEY",
        expected_revision=2,
    )
    assert ok_cfg["state_revision"] == 3
    assert ok_cfg["small_helper"]["credential_env"] == "LOCAL_HELPER_KEY"


def test_dispatch_ledger_3_strike_quarantine_and_reset(tmp_path: Path) -> None:
    ledger = DispatchLedger(tmp_path)
    base = utc_now()
    r1 = ledger.record_failure("google-ecosystem", "abc123", "net error 1", now=base)
    assert r1["strikes"] == 1
    assert r1["status"] == "backoff"
    blocked, reason = ledger.is_blocked("google-ecosystem", "abc123", now=base + timedelta(seconds=10))
    assert blocked and reason and reason.startswith("backoff_until:")
    blocked_later, _ = ledger.is_blocked("google-ecosystem", "abc123", now=base + timedelta(seconds=70))
    assert not blocked_later

    ledger.record_failure("google-ecosystem", "abc123", "net error 2", now=base)
    r3 = ledger.record_failure("google-ecosystem", "abc123", "net error 3", now=base)
    assert r3["strikes"] == 3
    assert r3["status"] == "quarantined"
    blocked_q, reason_q = ledger.is_blocked("google-ecosystem", "abc123", now=base + timedelta(days=2))
    assert blocked_q and reason_q == "quarantined"

    assert len(ledger.list_quarantined()) == 1
    cleared = ledger.reset_quarantine("google-ecosystem", "abc123")
    assert cleared == 1
    assert not ledger.list_quarantined()
    assert ledger.is_blocked("google-ecosystem", "abc123", now=base) == (False, None)


def test_process_lease_acquire_conflict_and_dead_pid_prune(tmp_path: Path) -> None:
    mgr = ProcessLeaseManager(tmp_path)
    lease = mgr.acquire("alpha", "task-1")
    assert lease["project_slug"] == "alpha"

    with pytest.raises(StateConflictError):
        mgr.acquire("alpha", "task-2")

    assert not mgr.release("alpha", "wrong-task")
    assert mgr.release("alpha", "task-1")

    # Dead PID lease gets pruned cleanly on next acquire
    dead_path = tmp_path / "locks" / "lease-alpha.json"
    atomic_write_json(dead_path, {"project_slug": "alpha", "task_id": "stale", "pid": 99999999})
    lease2 = mgr.acquire("alpha", "task-2")
    assert lease2["task_id"] == "task-2"


def test_mutation_approval_ttl_single_use_and_cas(tmp_path: Path) -> None:
    store = MutationApprovalStore(ttl_seconds=300)
    now = utc_now()
    prev = store.create_preview(
        action="set_poll_interval",
        payload={"interval": "5m"},
        state_revision=4,
        projects_json_sha256="hash1",
        summary="Change poll",
        now=now,
    )

    with pytest.raises(StateConflictError):
        store.consume(
            prev["approval_id"],
            current_revision=5,
            current_projects_sha256="hash1",
            now=now + timedelta(seconds=10),
        )

    prev2 = store.create_preview(
        action="set_poll_interval",
        payload={"interval": "5m"},
        state_revision=4,
        projects_json_sha256="hash1",
        summary="Change poll",
        now=now,
    )
    with pytest.raises(StateConflictError):
        store.consume(
            prev2["approval_id"],
            current_revision=4,
            current_projects_sha256="hash2",
            now=now + timedelta(seconds=10),
        )

    prev3 = store.create_preview(
        action="set_poll_interval",
        payload={"interval": "5m"},
        state_revision=4,
        projects_json_sha256="hash1",
        summary="Change poll",
        now=now,
    )
    ok = store.consume(
        prev3["approval_id"],
        current_revision=4,
        current_projects_sha256="hash1",
        now=now + timedelta(seconds=10),
    )
    assert ok["payload"] == {"interval": "5m"}
    # Single-use token cannot be consumed twice
    with pytest.raises(StateConflictError):
        store.consume(
            prev3["approval_id"],
            current_revision=4,
            current_projects_sha256="hash1",
            now=now + timedelta(seconds=10),
        )

    # Expired TTL fails closed
    prev_exp = store.create_preview(
        action="set_poll_interval",
        payload={"interval": "5m"},
        state_revision=4,
        projects_json_sha256="hash1",
        summary="Expired check",
        now=now,
    )
    with pytest.raises(StateConflictError):
        store.consume(
            prev_exp["approval_id"],
            current_revision=4,
            current_projects_sha256="hash1",
            now=now + timedelta(seconds=301),
        )

    # Bounded capacity evicts oldest tokens beyond MAX_PENDING_APPROVALS
    tokens = [
        store.create_preview(
            action="set_poll_interval",
            payload={"interval": "5m"},
            state_revision=4,
            projects_json_sha256="hash1",
            summary=f"tok-{i}",
            now=now,
        )["approval_id"]
        for i in range(140)
    ]
    with pytest.raises(StateConflictError):
        store.consume(tokens[0], current_revision=4, current_projects_sha256="hash1", now=now)
    assert store.consume(tokens[-1], current_revision=4, current_projects_sha256="hash1", now=now)["action"] == "set_poll_interval"


def test_ui_prefs_store_sanitizes_corrupt_or_invalid(tmp_path: Path) -> None:
    prefs = UiPrefsStore(tmp_path)
    saved = prefs.save(active_tab="inbox", selected_project="google-ecosystem")
    assert saved["active_tab"] == "inbox"
    assert prefs.load()["selected_project"] == "google-ecosystem"

    (tmp_path / "ui-state.json").write_text("{corrupt", encoding="utf-8")
    loaded = prefs.load()
    assert loaded["active_tab"] == "projects"
    assert loaded["selected_project"] == ""
