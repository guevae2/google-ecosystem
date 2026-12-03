"""Tests for weekly _Handoff/ hygiene archiving, stale draft detection, and vault check integration."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

from ecosystem_init.hygiene import main as hygiene_main, run_handoff_hygiene
from ecosystem_init.scaffolder import init_project


def _tz_now() -> datetime:
    return datetime(2026, 12, 2, 16, 30, tzinfo=timezone(timedelta(hours=8)))


def _fmt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M +08:00")


def test_hygiene_archives_implemented_over_14d_and_flags_stale_drafts(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    vault = tmp_path / "Obsidian Vault"
    vault.mkdir()
    now = _tz_now()

    init_res = init_project(
        repo_dir=repo,
        project_name="Hygiene App",
        tag="HA",
        vault_root=vault,
        now=now,
    )
    handoff = vault / "_Handoff"
    old_done = handoff / "HA plan - old done.md"
    recent_done = handoff / "HA plan - recent done.md"
    stale_draft = handoff / "HA plan - stale draft.md"
    fresh_approved = handoff / "HA plan - approved.md"

    old_done.write_text(
        f"---\nstatus: implemented\nupdated: {_fmt(now - timedelta(days=16))}\nsource: web-planner\n---\n\n# Old Done\n",
        encoding="utf-8",
    )
    recent_done.write_text(
        f"---\nstatus: implemented\nupdated: {_fmt(now - timedelta(days=3))}\nsource: web-planner\n---\n\n# Recent Done\n",
        encoding="utf-8",
    )
    stale_draft.write_text(
        f"---\nstatus: draft\nupdated: {_fmt(now - timedelta(days=20))}\nsource: gdocs-bridge\n---\n\n# Stale Draft\n",
        encoding="utf-8",
    )
    fresh_approved.write_text(
        f"---\nstatus: approved\nupdated: {_fmt(now - timedelta(days=1))}\nsource: web-planner\n---\n\n# Ready\n",
        encoding="utf-8",
    )

    # Dry run does not move any files.
    dry = run_handoff_hygiene(
        handoff_dir=handoff,
        dry_run=True,
        vault_root=vault,
        project_folder=init_res.vault_project_dir,
        master="Record - Hygiene App.md",
        now=now,
    )
    assert dry.ok is True
    assert len(dry.archived) == 1
    assert old_done.exists()
    assert not (handoff / "old" / "HA plan - old done.md").exists()

    # Real run archives only > 14d implemented note and keeps recent/draft/approved untouched.
    report = run_handoff_hygiene(
        handoff_dir=handoff,
        dry_run=False,
        vault_root=vault,
        project_folder=init_res.vault_project_dir,
        master="Record - Hygiene App.md",
        now=now,
    )
    assert report.ok is True
    assert report.scanned == 4
    assert [a["filename"] for a in report.archived] == ["HA plan - old done.md"]
    assert not old_done.exists()
    assert (handoff / "old" / "HA plan - old done.md").is_file()
    assert recent_done.is_file()
    assert stale_draft.is_file()
    assert fresh_approved.is_file()
    assert [s["filename"] for s in report.stale_drafts] == ["HA plan - stale draft.md"]

    # Second archive of same name must preserve both copies inside old/.
    old_done.write_text(
        f"---\nstatus: implemented\nupdated: {_fmt(now - timedelta(days=18))}\nsource: web-planner\n---\n\n# Old Done v2\n",
        encoding="utf-8",
    )
    report2 = run_handoff_hygiene(handoff_dir=handoff, dry_run=False, now=now)
    assert len(report2.archived) == 1
    assert len(list((handoff / "old").glob("HA plan - old done*.md"))) == 2


def test_hygiene_cli_json(tmp_path: Path, capsys) -> None:
    handoff = tmp_path / "_Handoff"
    handoff.mkdir()
    note = handoff / "EX plan - ready.md"
    note.write_text(
        "---\nstatus: implemented\nupdated: 2020-01-01 09:00 +00:00\nsource: antigravity\n---\n\n# Done\n",
        encoding="utf-8",
    )

    rc = hygiene_main(["--handoff-dir", str(handoff), "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert len(payload["archived"]) == 1
    assert (handoff / "old" / "EX plan - ready.md").is_file()


def test_hygiene_skips_symlinks_in_handoff_dir(tmp_path: Path) -> None:
    handoff = tmp_path / "_Handoff"
    handoff.mkdir()
    outside = tmp_path / "outside-secret.md"
    outside.write_text(
        "---\nstatus: implemented\nupdated: 2020-01-01 09:00 +00:00\n---\n\n# Outside\n",
        encoding="utf-8",
    )
    link_path = handoff / "EX plan - symlinked.md"
    link_path.symlink_to(outside)

    report = run_handoff_hygiene(handoff_dir=handoff, dry_run=False)
    assert report.scanned == 0
    assert report.archived == ()
    assert link_path.is_symlink()
    assert outside.is_file()
    assert not (handoff / "old" / "EX plan - symlinked.md").exists()


def test_hygiene_ignores_unicode_line_separator_frontmatter_injection(tmp_path: Path) -> None:
    handoff = tmp_path / "_Handoff"
    handoff.mkdir()
    note = handoff / "EX plan - draft.md"
    note.write_text(
        "---\n"
        "status: draft\n"
        "updated: 2020-01-01 09:00 +00:00\n"
        "source: web\u2028status: implemented\n"
        "---\n\n# Still a draft\n",
        encoding="utf-8",
    )
    report = run_handoff_hygiene(handoff_dir=handoff, dry_run=False)
    assert report.scanned == 1
    assert report.archived == ()
    assert note.is_file()
    assert len(report.stale_drafts) == 1
