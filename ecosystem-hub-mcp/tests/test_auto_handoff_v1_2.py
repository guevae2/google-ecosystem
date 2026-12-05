"""Phase 1 tests for shared inbox routing, Hub tree linting, ETag caching, and conflict handling."""

from __future__ import annotations

import base64
import json
from pathlib import Path
import urllib.parse

import pytest

from ecosystem_hub_mcp.git_backends import (
    ConcurrentArchiveConflictError,
    GitHubRepoBackend,
    HTTPResponse,
)
from ecosystem_hub_mcp.linter import (
    MAX_BYTES,
    MAX_SNAPSHOT_BYTES,
    LintError,
    classify_inbox_consumer,
    validate_hub_tree,
)


def _write_text(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def test_classify_inbox_consumer_matrix() -> None:
    assert classify_inbox_consumer(None) == "antigravity"
    assert classify_inbox_consumer({}) == "antigravity"
    assert classify_inbox_consumer({"status": "approved"}) == "antigravity"
    assert classify_inbox_consumer({"handler": "antigravity", "target_bot": "bug-hunter"}) == "antigravity"
    assert classify_inbox_consumer({"HANDLER": "BCB"}) == "bcb"
    assert classify_inbox_consumer({"target_bot": "bug-hunter"}) == "bcb"
    assert classify_inbox_consumer({"handler": "manual"}) == "manual"
    for loop_key in ("bot_execution_id", "claim_execution_id", "x_bot_execution_id", "x-bot-execution-id"):
        assert classify_inbox_consumer({"handler": "antigravity", loop_key: "exec-123"}) == "skip_loop"


def test_lint_hub_valid_tree_and_zero_writes(tmp_path: Path) -> None:
    hub_root = tmp_path / "hub"
    plan_file = _write_text(
        hub_root / "projects" / "alpha-app" / "inbox" / "auth-fix-20261204-1836.md",
        "---\n"
        "project: Alpha App\n"
        "project_slug: alpha-app\n"
        "title: Auth Fix\n"
        "status: approved\n"
        "handler: antigravity\n"
        "runner: local\n"
        "task_id: task-001\n"
        "updated: 2026-12-04 18:36 +08:00\n"
        "---\n\n# Plan\n- Ready.\n",
    )
    _write_text(
        hub_root / "projects" / "alpha-app" / "inbox" / "bot-job-20261204-1837.md",
        "---\n"
        "project: Alpha App\n"
        "project_slug: alpha-app\n"
        "status: approved\n"
        "handler: bcb\n"
        "target_bot: bug-hunter\n"
        "---\n\n# Bot Task\n",
    )
    _write_text(
        hub_root / "projects" / "alpha-app" / "inbox" / "old" / "legacy-no-suffix.md",
        "# Ignored archive history\n",
    )
    _write_text(
        hub_root / "projects" / "alpha-app" / "snapshot.md",
        "---\nproject: Alpha App\nproject_slug: alpha-app\ntag: AA\nupdated: 2026-12-04 18:36 +08:00\n---\n\n# Alpha\n",
    )
    _write_text(
        hub_root / "projects" / "alpha-app" / "runs" / "eval-01.json",
        json.dumps({"project": "Alpha App", "project_slug": "alpha-app", "run_id": "eval-01", "metrics": {"acc": 0.91}}),
    )
    _write_text(hub_root / "projects" / "INDEX.md", "# Index\n")

    before_mtime = plan_file.stat().st_mtime_ns
    res = validate_hub_tree(hub_root)
    assert res["ok"] is True, res
    assert res["checked"] == {"inbox": 2, "snapshots": 1, "runs": 1}
    assert res["errors"] == []
    assert plan_file.stat().st_mtime_ns == before_mtime


def test_lint_hub_missing_projects_dir(tmp_path: Path) -> None:
    res = validate_hub_tree(tmp_path / "empty-hub")
    assert res["ok"] is False
    assert any("projects/" in err for err in res["errors"])


@pytest.mark.parametrize(
    ("rel_path", "content", "expected_fragment"),
    [
        (
            "projects/alpha-app/inbox/missing-datetime.md",
            "---\nproject_slug: alpha-app\nstatus: approved\n---\n\n# Plan\n",
            "-YYYYMMDD-HHMM",
        ),
        (
            "projects/alpha-app/inbox/uppercase-ext-20261204-1836.MD",
            "---\nproject_slug: alpha-app\nstatus: approved\n---\n\n# Plan\n",
            "lowercase '.md'",
        ),
        (
            "projects/alpha-app/inbox/wrong-slug-20261204-1836.md",
            "---\nproject_slug: beta-app\nstatus: approved\n---\n\n# Plan\n",
            "!= folder 'alpha-app'",
        ),
        (
            "projects/alpha-app/inbox/oversize-20261204-1836.md",
            "---\nproject_slug: alpha-app\nstatus: approved\n---\n\n" + ("x" * (MAX_BYTES + 1)),
            "exceeds maximum size",
        ),
        (
            "projects/alpha-app/inbox/secret-20261204-1836.md",
            "---\nproject_slug: alpha-app\nstatus: approved\n---\n\nToken: " + "sk-" + "TestSecretToken123456\n",
            "detected possible secret",
        ),
        (
            "projects/alpha-app/inbox/model-word-20261204-1836.md",
            "---\nproject_slug: alpha-app\nstatus: approved\n---\n\nAsk clau" + "de to build this.\n",
            "AI vendor/model name",
        ),
        (
            "projects/alpha-app/inbox/bad-handler-20261204-1836.md",
            "---\nproject_slug: alpha-app\nstatus: approved\nhandler: unknown\n---\n\n# Plan\n",
            "invalid handler",
        ),
        (
            "projects/alpha-app/inbox/bad-bot-20261204-1836.md",
            "---\nproject_slug: alpha-app\nstatus: approved\ntarget_bot: Bad_Bot!\n---\n\n# Plan\n",
            "invalid target_bot",
        ),
        (
            "projects/alpha-app/inbox/bad-runner-20261204-1836.md",
            "---\nproject_slug: alpha-app\nstatus: approved\nrunner: spaceship\n---\n\n# Plan\n",
            "invalid runner",
        ),
        (
            "projects/alpha-app/inbox/unicode-sep-20261204-1836.md",
            "---\nproject_slug: alpha-app\ntask_id: a\u2028b\n---\n\n# Plan\n",
            "Unicode line/paragraph separator",
        ),
        (
            "projects/alpha-app/snapshot.md",
            "---\nproject_slug: alpha-app\n---\n\n" + ("s" * (MAX_SNAPSHOT_BYTES + 1)),
            "Snapshot content exceeds maximum size",
        ),
        (
            "projects/alpha-app/runs/bad.json",
            json.dumps({"project": "Alpha App", "run_id": "bad", "metrics": {"acc": "not-a-number"}}),
            "finite int or float",
        ),
    ],
)
def test_lint_hub_catches_all_violation_classes(
    tmp_path: Path,
    rel_path: str,
    content: str,
    expected_fragment: str,
) -> None:
    hub_root = tmp_path / "hub"
    _write_text(hub_root / rel_path, content)
    res = validate_hub_tree(hub_root)
    assert res["ok"] is False
    assert any(expected_fragment in err for err in res["errors"]), res["errors"]


def test_github_etag_304_short_circuit_and_500_preserves_cache(tmp_path: Path) -> None:
    cache_path = tmp_path / "state" / "etags.json"
    calls: list[tuple[str, dict[str, str]]] = []
    mode = {"status": 200}

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None) -> HTTPResponse:
        calls.append((url, dict(headers)))
        if "/git/trees/" in url:
            if mode["status"] == 200:
                payload = json.dumps(
                    {
                        "tree": [
                            {"path": "projects/alpha-app/inbox/plan-20261204-1836.md", "type": "blob"},
                            {"path": "projects/alpha-app/snapshot.md", "type": "blob"},
                        ]
                    }
                ).encode("utf-8")
                return HTTPResponse(200, payload, headers={"ETag": '"tree-etag-v1"'})
            if mode["status"] == 304:
                return HTTPResponse(304, b"", headers={"ETag": '"tree-etag-v1"'})
            return HTTPResponse(500, b'{"message":"upstream boom"}')
        raise AssertionError(f"Unexpected call {method} {url}")

    gh = GitHubRepoBackend("octo/agy-handoff-hub", token="tok", transport=transport, etag_cache_path=cache_path)

    # First poll: HTTP 200 populates ETag cache on disk.
    assert gh.list_inbox_plans() == ["alpha-app__plan-20261204-1836.md"]
    assert gh.last_tree_not_modified is False
    assert "If-None-Match" not in calls[-1][1]
    assert cache_path.is_file()

    # Second poll: sends If-None-Match, gets 304, serves cached files with 0 extra HTTP GETs.
    mode["status"] = 304
    assert gh.list_inbox_plans() == ["alpha-app__plan-20261204-1836.md"]
    assert gh.last_tree_not_modified is True
    assert calls[-1][1]["If-None-Match"] == '"tree-etag-v1"'
    assert len(calls) == 2

    # Simulated 500 must fail closed WITHOUT deleting cached ETag entry.
    mode["status"] = 500
    with pytest.raises(LintError, match="HTTP 500"):
        gh.list_inbox_plans()
    assert gh.last_tree_not_modified is False

    # Subsequent recovery 304 still finds cached ETag intact.
    mode["status"] = 304
    assert gh.list_inbox_plans() == ["alpha-app__plan-20261204-1836.md"]
    assert gh.last_tree_not_modified is True


def test_github_require_private_fails_closed_on_public_repo() -> None:
    repo_checks = {"count": 0}

    def public_transport(method: str, url: str, headers: dict[str, str], body: bytes | None) -> HTTPResponse:
        if url.endswith("/repos/octo/public-hub"):
            repo_checks["count"] += 1
            return HTTPResponse(200, json.dumps({"private": False}).encode("utf-8"))
        raise AssertionError("Tree/content API must not be reached on non-private hub")

    gh_pub = GitHubRepoBackend("octo/public-hub", token="tok", transport=public_transport, require_private=True)
    with pytest.raises(LintError, match="non-private GitHub hub"):
        gh_pub.list_inbox_plans()
    assert repo_checks["count"] == 1

    priv_checks = {"count": 0}

    def private_transport(method: str, url: str, headers: dict[str, str], body: bytes | None) -> HTTPResponse:
        if url.endswith("/repos/octo/private-hub"):
            priv_checks["count"] += 1
            return HTTPResponse(200, json.dumps({"private": True}).encode("utf-8"))
        if "/git/trees/" in url:
            return HTTPResponse(200, json.dumps({"tree": []}).encode("utf-8"))
        raise AssertionError(f"Unexpected URL {url}")

    gh_priv = GitHubRepoBackend("octo/private-hub", token="tok", transport=private_transport, require_private=True)
    assert gh_priv.list_inbox_plans() == []
    assert gh_priv.list_inbox_plans() == []
    # Cached repo privacy verification only triggers once per backend instance.
    assert priv_checks["count"] == 1


def test_github_concurrent_archive_conflicts_raise_typed_error(tmp_path: Path) -> None:
    cache_path = tmp_path / "etags.json"
    plan_text = "---\nproject_slug: alpha-app\nstatus: approved\n---\n\n# Plan\n"
    encoded_plan = base64.b64encode(plan_text.encode("utf-8")).decode("ascii")
    rel_inbox = "projects/alpha-app/inbox/plan-20261204-1836.md"

    # Case A: Previously cached file disappeared concurrently before GET -> ConcurrentArchiveConflictError.
    def disappeared_transport(method: str, url: str, headers: dict[str, str], body: bytes | None) -> HTTPResponse:
        if "/git/trees/" in url:
            return HTTPResponse(200, json.dumps({"tree": [{"path": rel_inbox, "type": "blob"}]}).encode("utf-8"))
        if method == "GET" and "/contents/" in url:
            return HTTPResponse(404, b'{"message":"Not Found"}')
        raise AssertionError(f"Unexpected call {method} {url}")

    gh_gone = GitHubRepoBackend("octo/private-hub", token="tok", transport=disappeared_transport, etag_cache_path=cache_path)
    assert gh_gone.list_inbox_plans() == ["alpha-app__plan-20261204-1836.md"]
    with pytest.raises(ConcurrentArchiveConflictError):
        gh_gone.archive_inbox_plan("alpha-app__plan-20261204-1836.md")

    # Case B: Unlisted nonexistent file still raises FileNotFoundError for backward compatibility.
    with pytest.raises(FileNotFoundError):
        gh_gone.archive_inbox_plan("alpha-app__never-existed-20261204-1836.md")

    # Case C: Copy lands in old/, DELETE races HTTP 409 -> raises ConcurrentArchiveConflictError & invalidates ETag.
    tree_if_none_match: list[str | None] = []
    files = {rel_inbox: plan_text}

    def delete_race_transport(method: str, url: str, headers: dict[str, str], body: bytes | None) -> HTTPResponse:
        parsed = urllib.parse.urlparse(url)
        if "/git/trees/" in parsed.path:
            tree_if_none_match.append(headers.get("If-None-Match"))
            tree = [{"path": p, "type": "blob"} for p in sorted(files)]
            return HTTPResponse(200, json.dumps({"tree": tree}).encode("utf-8"), headers={"ETag": '"etag-live"'})
        rel_path = urllib.parse.unquote(parsed.path.split("/contents/", 1)[1])
        if method == "GET":
            if rel_path not in files:
                return HTTPResponse(404, b'{"message":"Not Found"}')
            return HTTPResponse(
                200,
                json.dumps({"path": rel_path, "sha": "sha-orig", "content": encoded_plan}).encode("utf-8"),
            )
        if method == "PUT":
            data = json.loads(body.decode("utf-8"))
            files[rel_path] = base64.b64decode(data["content"]).decode("utf-8")
            return HTTPResponse(200, b'{"content":{"sha":"sha-old"}}')
        if method == "DELETE":
            return HTTPResponse(409, b'{"message":"concurrent delete race"}')
        raise AssertionError(f"Unhandled {method} {url}")

    gh_race = GitHubRepoBackend("octo/private-hub", token="tok", transport=delete_race_transport, etag_cache_path=cache_path)
    assert gh_race.list_inbox_plans() == ["alpha-app__plan-20261204-1836.md"]
    with pytest.raises(ConcurrentArchiveConflictError, match="HTTP 409"):
        gh_race.archive_inbox_plan("alpha-app__plan-20261204-1836.md")

    # Archive collision lookup bypassed stale ETag cache (use_etag=False) and invalidated cache afterwards.
    assert tree_if_none_match == [None, None]
    assert "projects/alpha-app/inbox/old/plan-20261204-1836.md" in files
    assert json.loads(cache_path.read_text(encoding="utf-8")).get("octo/private-hub@main") is None


def _in_memory_github_backend(
    files: dict[str, str],
    *,
    repo: str = "octo/agy-handoff-hub",
    private: bool = True,
    etag_cache_path: Path | None = None,
    conflict_on_delete: set[str] | None = None,
    tree_calls: list[str] | None = None,
) -> GitHubRepoBackend:
    """In-memory mock GitHubRepoBackend supporting privacy, ETag 304, and 409 races."""
    conflict_set = conflict_on_delete or set()
    state = {"rev": 1}

    def sha_for(text: str) -> str:
        return f"sha-{abs(hash(text)) % 10_000_000}"

    def current_etag() -> str:
        return f'"tree-rev-{state["rev"]}-{len(files)}"'

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None) -> HTTPResponse:
        parsed = urllib.parse.urlparse(url)
        path = parsed.path
        if path.endswith(f"/repos/{repo}") and method == "GET":
            return HTTPResponse(200, json.dumps({"private": private}).encode("utf-8"))
        if "/git/trees/" in path and method == "GET":
            if tree_calls is not None:
                tree_calls.append(url)
            etag = current_etag()
            if headers.get("If-None-Match") == etag:
                return HTTPResponse(304, b"", headers={"ETag": etag})
            tree = [{"path": p, "type": "blob", "sha": sha_for(txt)} for p, txt in sorted(files.items())]
            return HTTPResponse(200, json.dumps({"tree": tree}).encode("utf-8"), headers={"ETag": etag})

        marker = "/contents/"
        rel_path = urllib.parse.unquote(path.split(marker, 1)[1])
        if method == "GET":
            if rel_path not in files:
                return HTTPResponse(404, b'{"message":"Not Found"}')
            txt = files[rel_path]
            return HTTPResponse(
                200,
                json.dumps(
                    {
                        "path": rel_path,
                        "sha": sha_for(txt),
                        "content": base64.b64encode(txt.encode("utf-8")).decode("ascii"),
                    }
                ).encode("utf-8"),
            )
        if method == "PUT":
            data = json.loads(body.decode("utf-8"))
            files[rel_path] = base64.b64decode(data["content"]).decode("utf-8")
            state["rev"] += 1
            return HTTPResponse(200, b'{"content":{"sha":"new"}}')
        if method == "DELETE":
            if rel_path in conflict_set:
                return HTTPResponse(409, b'{"message":"concurrent conflict"}')
            if rel_path not in files:
                return HTTPResponse(404, b'{"message":"Not Found"}')
            del files[rel_path]
            state["rev"] += 1
            return HTTPResponse(200, b"{}")
        raise AssertionError(f"Unhandled {method} {url}")

    return GitHubRepoBackend(
        repo,
        token="tok",
        transport=transport,
        etag_cache_path=etag_cache_path,
        require_private=True,
    )


def _write_registry(reg_path: Path, projects: dict[str, dict]) -> Path:
    reg_path.parent.mkdir(parents=True, exist_ok=True)
    reg_path.write_text(json.dumps({"version": 1, "projects": projects}, indent=2), encoding="utf-8")
    return reg_path


def test_resolve_no_obsidian_and_mixed_pull(tmp_path: Path) -> None:
    from ecosystem_hub_mcp.storage import LocalFilesystemBackend
    from ecosystem_hub_mcp.sync import sync_gcs_to_local

    vault = tmp_path / "Obsidian Vault"
    obs_folder = vault / "Obs App"
    obs_handoff = vault / "_Handoff"
    obs_folder.mkdir(parents=True)
    obs_handoff.mkdir(parents=True)

    plain_repo = tmp_path / "plain-app"
    plain_repo.mkdir()
    plain_handoff = plain_repo / ".handoff"

    reg = _write_registry(
        tmp_path / "projects.json",
        {
            "obs-app": {
                "project": "Obs App",
                "tag": "OA",
                "repo": str(tmp_path / "obs-repo"),
                "vault": str(vault),
                "folder": str(obs_folder),
                "handoff_mode": "1A-github",
                "hub_repo": "octo/agy-handoff-hub",
            },
            "plain-app": {
                "project": "Plain App",
                "tag": "PA",
                "repo": str(plain_repo),
                "obsidian_enabled": False,
                "vault": None,
                "folder": None,
                "handoff_dir": str(plain_handoff),
                "handoff_mode": "1A-github",
                "hub_repo": "octo/agy-handoff-hub",
            },
        },
    )

    remote_files = {
        "projects/obs-app/inbox/ui-tweaks-20261204-1900.md": (
            "---\nproject: Obs App\nproject_slug: obs-app\nstatus: approved\n---\n\n# Obs Plan\n"
        ),
        "projects/plain-app/inbox/cli-fix-20261204-1901.md": (
            "---\nproject: Plain App\nproject_slug: plain-app\nstatus: approved\n---\n\n# Plain Plan\n"
        ),
    }
    gh = _in_memory_github_backend(remote_files)
    summary = sync_gcs_to_local(
        gh,
        LocalFilesystemBackend(obs_handoff),
        status_filter="approved",
        include_inbox=True,
        registry_path=str(reg),
    )
    assert len(summary["inbox_auto_tagged"]) == 2
    assert (obs_handoff / "OA plan - ui-tweaks-20261204-1900.md").is_file()
    assert (plain_handoff / "PA plan - cli-fix-20261204-1901.md").is_file()
    assert [str(plain_handoff.resolve())] == summary["touched_plain_dirs"]


def test_coexistence_pull_skips_bcb_manual_loop_and_recovers_409(tmp_path: Path) -> None:
    from ecosystem_hub_mcp.storage import LocalFilesystemBackend
    from ecosystem_hub_mcp.sync import sync_gcs_to_local

    repo_dir = tmp_path / "alpha-app"
    repo_dir.mkdir()
    plain_handoff = repo_dir / ".handoff"
    reg = _write_registry(
        tmp_path / "projects.json",
        {
            "alpha-app": {
                "project": "Alpha App",
                "tag": "AA",
                "repo": str(repo_dir),
                "obsidian_enabled": False,
                "vault": None,
                "folder": None,
                "handoff_dir": str(plain_handoff),
                "handoff_mode": "1A-github",
                "hub_repo": "octo/agy-handoff-hub",
            }
        },
    )

    ge_rel = "projects/alpha-app/inbox/ge-plan-20261204-1900.md"
    bcb_rel = "projects/alpha-app/inbox/bcb-job-20261204-1901.md"
    manual_rel = "projects/alpha-app/inbox/manual-job-20261204-1902.md"
    loop_rel = "projects/alpha-app/inbox/loop-job-20261204-1903.md"
    race_rel = "projects/alpha-app/inbox/race-job-20261204-1904.md"

    remote_files = {
        ge_rel: "---\nproject: Alpha App\nproject_slug: alpha-app\nstatus: approved\n---\n\n# GE\n",
        bcb_rel: (
            "---\nproject: Alpha App\nproject_slug: alpha-app\nstatus: approved\ntarget_bot: bug-hunter\n---\n\n"
            "# BCB bot job untouched\n"
        ),
        manual_rel: "---\nproject: Alpha App\nproject_slug: alpha-app\nstatus: approved\nhandler: manual\n---\n\n# Manual\n",
        loop_rel: (
            "---\nproject: Alpha App\nproject_slug: alpha-app\nstatus: approved\n"
            "handler: antigravity\nbot_execution_id: run-99\n---\n\n# Loop\n"
        ),
        race_rel: "---\nproject: Alpha App\nproject_slug: alpha-app\nstatus: approved\n---\n\n# Race\n",
    }
    gh = _in_memory_github_backend(remote_files, conflict_on_delete={race_rel})
    summary = sync_gcs_to_local(
        gh,
        LocalFilesystemBackend(plain_handoff),
        status_filter="approved",
        include_inbox=True,
        registry_path=str(reg),
    )

    assert (plain_handoff / "AA plan - ge-plan-20261204-1900.md").is_file()
    # Delegated/manual/loop files MUST stay untouched in remote inbox/.
    assert bcb_rel in remote_files
    assert manual_rel in remote_files
    assert loop_rel in remote_files
    assert ge_rel not in remote_files
    assert {item["consumer"] for item in summary["skipped_delegated"]} == {"bcb", "manual", "skip_loop"}
    assert len(summary["skipped_concurrent"]) == 1


def test_list_inbox_read_inbox_and_lint_hub_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from ecosystem_hub_mcp.sync import main as sync_cli_main

    hub_root = tmp_path / "hub"
    _write_text(
        hub_root / "projects" / "alpha-app" / "inbox" / "older-20261204-1800.md",
        "---\nproject: Alpha App\nproject_slug: alpha-app\ntitle: Older\nstatus: approved\n---\n\n# Older\n",
    )
    _write_text(
        hub_root / "projects" / "alpha-app" / "inbox" / "newer-20261204-1900.md",
        "---\nproject: Alpha App\nproject_slug: alpha-app\ntitle: Newer\nstatus: approved\nhandler: bcb\ntarget_bot: reviewer\n---\n\n# Newer\n",
    )

    assert sync_cli_main(["lint-hub", "--hub-root", str(hub_root)]) == 0
    lint_out = json.loads(capsys.readouterr().out)
    assert lint_out["ok"] is True

    # Note: LocalFilesystemBackend stores flat _Inbox, while _in_memory_github_backend stores projects/<slug>/inbox.
    assert sync_cli_main(["list-inbox", "--local-hub", str(hub_root)]) == 0
    capsys.readouterr()

    from ecosystem_hub_mcp.sync import list_remote_inbox, read_remote_inbox

    files = {
        "projects/alpha-app/inbox/older-20261204-1800.md": (
            "---\nproject: Alpha App\nproject_slug: alpha-app\ntitle: Older\nstatus: approved\n---\n\n# Older\n"
        ),
        "projects/alpha-app/inbox/newer-20261204-1900.md": (
            "---\nproject: Alpha App\nproject_slug: alpha-app\ntitle: Newer\nstatus: approved\n"
            "handler: bcb\ntarget_bot: reviewer\n---\n\n# Newer\n"
        ),
    }
    gh = _in_memory_github_backend(files)
    all_items = list_remote_inbox(gh, project_slug="alpha-app")
    assert len(all_items) == 2
    bcb_only = list_remote_inbox(gh, project_slug="alpha-app", consumer_filter="bcb")
    assert len(bcb_only) == 1
    assert bcb_only[0]["target_bot"] == "reviewer"

    latest = read_remote_inbox(gh, project_slug="alpha-app", latest=True)
    assert "newer-20261204-1900" in latest["filename"]
    assert "# Newer" in latest["content"]


def test_auto_pull_lock_contention_and_hub_dedup_etag_304(tmp_path: Path) -> None:
    from ecosystem_hub_mcp.auto_handoff import NonBlockingFileLock, run_auto_pull

    state_dir = tmp_path / "state"
    lock_file = state_dir / "auto-handoff.lock"
    with NonBlockingFileLock(lock_file) as held:
        assert held.acquired is True
        res_locked = run_auto_pull(wake="none", state_dir=state_dir)
        assert res_locked["ok"] is True
        assert res_locked["status"] == "locked_skipped"

    # Multi-project hub deduplication + ETag 304 short-circuit.
    repos = {}
    for slug in ("alpha-app", "beta-app", "gamma-app"):
        r = tmp_path / slug
        r.mkdir()
        repos[slug] = {
            "project": slug.replace("-", " ").title(),
            "tag": slug[:2].upper(),
            "repo": str(r),
            "obsidian_enabled": False,
            "vault": None,
            "folder": None,
            "handoff_dir": str(r / ".handoff"),
            "handoff_mode": "1A-github",
            "hub_repo": "octo/shared-hub",
        }
    repos["alpha-alias"] = {**repos["alpha-app"], "alias_of": "alpha-app"}
    reg = _write_registry(tmp_path / "projects.json", repos)

    tree_calls: list[str] = []
    remote_files = {"projects/INDEX.md": "# Index\n"}

    def factory(_mode: str, _target: str) -> GitHubRepoBackend:
        return _in_memory_github_backend(
            remote_files,
            repo="octo/shared-hub",
            etag_cache_path=state_dir / "etags.json",
            tree_calls=tree_calls,
        )

    res1 = run_auto_pull(wake="none", registry_path=str(reg), state_dir=state_dir, backend_factory=factory)
    assert res1["ok"] is True
    assert len(res1["hubs"]) == 1
    assert len(tree_calls) == 1

    # Second tick hits HTTP 304 short-circuit immediately.
    res2 = run_auto_pull(wake="none", registry_path=str(reg), state_dir=state_dir, backend_factory=factory)
    assert res2["hubs"][0]["status"] == "not_modified_304"
    assert len(tree_calls) == 2

    # Dry-run creates zero files in a fresh state_dir.
    dry_state = tmp_path / "fresh-dry-state"
    res_dry = run_auto_pull(wake="none", registry_path=str(reg), state_dir=dry_state, dry_run=True, backend_factory=factory)
    assert res_dry["ok"] is True
    assert not dry_state.exists()


def test_auto_pull_mode1_vs_mode2_wake_consolidation_dedup_and_sanitization(tmp_path: Path) -> None:
    import subprocess
    from ecosystem_hub_mcp.auto_handoff import run_auto_pull

    repo_a = tmp_path / "alpha-app"
    repo_b = tmp_path / "beta-app"
    repo_a.mkdir()
    repo_b.mkdir()
    reg = _write_registry(
        tmp_path / "projects.json",
        {
            "alpha-app": {
                "project": "Alpha App",
                "tag": "AA",
                "repo": str(repo_a),
                "obsidian_enabled": False,
                "vault": None,
                "folder": None,
                "handoff_dir": str(repo_a / ".handoff"),
                "handoff_mode": "1A-github",
                "hub_repo": "octo/shared-hub",
            },
            "beta-app": {
                "project": "Beta App",
                "tag": "BA",
                "repo": str(repo_b),
                "obsidian_enabled": False,
                "vault": None,
                "folder": None,
                "handoff_dir": str(repo_b / ".handoff"),
                "handoff_mode": "1A-github",
                "hub_repo": "octo/shared-hub",
            },
        },
    )

    state_m1 = tmp_path / "state-m1"
    files_m1 = {
        "projects/alpha-app/inbox/plan-1-20261204-1900.md": (
            "---\nproject: Alpha App\nproject_slug: alpha-app\nstatus: approved\n---\n\n# P1\n"
        )
    }
    wakes_m1: list[tuple[list[str], str]] = []

    def wake_rec(cmd: list[str], *, cwd: str) -> subprocess.CompletedProcess[str]:
        wakes_m1.append((cmd, cwd))
        return subprocess.CompletedProcess(cmd, 0, stdout="conv-1", stderr="")

    res_m1 = run_auto_pull(
        wake="none",
        registry_path=str(reg),
        state_dir=state_m1,
        backend_factory=lambda _m, _t: _in_memory_github_backend(files_m1, repo="octo/shared-hub"),
        doc_checker=lambda _d, **_kw: (0, "OK"),
        wake_runner=wake_rec,
    )
    assert res_m1["ok"] is True
    assert wakes_m1 == []

    # Mode 2: empty hub -> 0 wakes.
    state_m2 = tmp_path / "state-m2"
    files_m2: dict[str, str] = {}
    wakes_m2: list[tuple[list[str], str]] = []

    def wake_rec2(cmd: list[str], *, cwd: str) -> subprocess.CompletedProcess[str]:
        wakes_m2.append((cmd, cwd))
        return subprocess.CompletedProcess(cmd, 0, stdout="conv-2", stderr="")

    run_auto_pull(
        wake="review",
        registry_path=str(reg),
        state_dir=state_m2,
        backend_factory=lambda _m, _t: _in_memory_github_backend(files_m2, repo="octo/shared-hub"),
        doc_checker=lambda _d, **_kw: (0, "OK"),
        wake_runner=wake_rec2,
    )
    assert wakes_m2 == []

    # Mode 2: 2 approved plans in one tick for alpha-app + 1 failing doc check on beta-app.
    files_m2.update(
        {
            "projects/alpha-app/inbox/one-20261204-1901.md": (
                "---\nproject: Alpha App\nproject_slug: alpha-app\ntitle: One; $(rm -rf)\nstatus: approved\n---\n\n# One\n"
            ),
            "projects/alpha-app/inbox/two-20261204-1902.md": (
                "---\nproject: Alpha App\nproject_slug: alpha-app\ntitle: Two\nstatus: approved\n---\n\n# Two\n"
            ),
            "projects/beta-app/inbox/broken-20261204-1903.md": (
                "---\nproject: Beta App\nproject_slug: beta-app\ntitle: Broken\nstatus: approved\n---\n\n# Broken\n"
            ),
        }
    )

    def doc_check_selective(dest_dir: str, **_kw) -> tuple[int, str]:
        if str(repo_b) in dest_dir:
            return (1, "NEEDS A LOOK")
        return (0, "OK")

    res_m2 = run_auto_pull(
        wake="review",
        registry_path=str(reg),
        state_dir=state_m2,
        backend_factory=lambda _m, _t: _in_memory_github_backend(
            files_m2, repo="octo/shared-hub", etag_cache_path=state_m2 / "etags.json"
        ),
        doc_checker=doc_check_selective,
        wake_runner=wake_rec2,
    )
    assert res_m2["ok"] is False  # beta-app doc check failed
    # Consolidated 1 call for alpha-app (2 plans), 0 calls for beta-app.
    assert len(wakes_m2) == 1
    cmd, cwd = wakes_m2[0]
    assert cwd == str(repo_a)
    assert cmd[1:4] == ["new-conversation", "--title", "Review handoff plans for alpha-app"]
    assert "\n" not in cmd[-1] and "\r" not in cmd[-1]
    assert str(repo_a.resolve()) in cmd[-1]
    assert str((repo_a.resolve() / "AGENTS.md")) in cmd[-1]
    assert "do not run shell commands" in cmd[-1]
    assert "wait for human approval" in cmd[-1]

    # Duplicate hash guard: re-putting the exact same content must NOT wake a second time.
    files_m2["projects/alpha-app/inbox/one-repeat-20261204-1905.md"] = (
        "---\nproject: Alpha App\nproject_slug: alpha-app\ntitle: One; $(rm -rf)\nstatus: approved\n---\n\n# One\n"
    )
    wakes_m2.clear()
    run_auto_pull(
        wake="review",
        registry_path=str(reg),
        state_dir=state_m2,
        backend_factory=lambda _m, _t: _in_memory_github_backend(
            files_m2, repo="octo/shared-hub", etag_cache_path=state_m2 / "etags.json"
        ),
        doc_checker=doc_check_selective,
        wake_runner=wake_rec2,
    )
    assert wakes_m2 == []


def test_auto_pull_wake_error_preserves_local_plan(tmp_path: Path) -> None:
    import subprocess
    from ecosystem_hub_mcp.auto_handoff import run_auto_pull

    repo_a = tmp_path / "alpha-app"
    repo_a.mkdir()
    reg = _write_registry(
        tmp_path / "projects.json",
        {
            "alpha-app": {
                "project": "Alpha App",
                "tag": "AA",
                "repo": str(repo_a),
                "obsidian_enabled": False,
                "vault": None,
                "folder": None,
                "handoff_dir": str(repo_a / ".handoff"),
                "handoff_mode": "1A-github",
                "hub_repo": "octo/shared-hub",
            }
        },
    )
    state_dir = tmp_path / "state"
    files = {
        "projects/alpha-app/inbox/plan-err-20261204-1900.md": (
            "---\nproject: Alpha App\nproject_slug: alpha-app\nstatus: approved\n---\n\n# Plan Err\n"
        )
    }

    def failing_wake(cmd: list[str], *, cwd: str) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="projectId missing")

    res = run_auto_pull(
        wake="review",
        registry_path=str(reg),
        state_dir=state_dir,
        backend_factory=lambda _m, _t: _in_memory_github_backend(files, repo="octo/shared-hub"),
        doc_checker=lambda _d, **_kw: (0, "OK"),
        wake_runner=failing_wake,
    )
    assert res["ok"] is True
    assert (repo_a / ".handoff" / "AA plan - plan-err-20261204-1900.md").is_file()
    assert res["woken"][0]["woken"] is False
    assert "projectId missing" in res["woken"][0]["error"]


def test_render_schedule_all_four_targets_and_install_dry_run(tmp_path: Path) -> None:
    from ecosystem_hub_mcp.auto_handoff import render_auto_handoff_schedule

    cfg_dir = tmp_path / "agy-cfg"
    r1 = render_auto_handoff_schedule(
        target="antigravity-sidecar",
        wake="none",
        interval_minutes=5,
        tz_name="Asia/Manila",
        install=True,
        config_dir=cfg_dir,
    )
    assert r1["installed"] is True
    sidecar_file = cfg_dir / "sidecars" / "hub-watcher" / "sidecar.json"
    assert sidecar_file.is_file()
    assert not (cfg_dir / "config.json").exists()
    sc1 = json.loads(sidecar_file.read_text(encoding="utf-8"))
    assert sc1["display_name"] == "Ecosystem Hub Auto-Sync"
    assert sc1["builtin"] == "schedule"
    assert sc1["args"][0] == "CRON_TZ=Asia/Manila */5 * * * *"
    assert "agent_permissions" not in sc1

    r2 = render_auto_handoff_schedule(
        target="antigravity-sidecar",
        wake="review",
        tz_name="UTC",
        dry_run=True,
        install=True,
        config_dir=cfg_dir,
    )
    assert r2["installed"] is False
    sc2 = json.loads(next(iter(r2["files"].values())))
    assert sc2["display_name"] == "Ecosystem Hub Auto-Handoff"
    assert sc2["args"][-2:] == ["--wake", "review"]

    sys_res = render_auto_handoff_schedule(target="systemd", wake="none")
    assert any(k.endswith(".timer") and "OnUnitActiveSec=5m" in v for k, v in sys_res["files"].items())

    mac_res = render_auto_handoff_schedule(target="launchd", wake="none", interval_minutes=10)
    assert any("<integer>600</integer>" in v for v in mac_res["files"].values())

    win_res = render_auto_handoff_schedule(target="windows-task", wake="none")
    assert any("Register-ScheduledTask" in v and ".bat" not in v for v in win_res["files"].values())

    with pytest.raises(ValueError, match="Mode 2"):
        render_auto_handoff_schedule(target="systemd", wake="review")


def test_render_schedule_mode2_agent_permissions_readonly_and_registry_path(tmp_path: Path) -> None:
    from ecosystem_hub_mcp.auto_handoff import render_auto_handoff_schedule

    vault = tmp_path / "Obsidian Vault With Spaces"
    obs_repo = tmp_path / "obs-repo"
    plain_repo = tmp_path / "plain-repo"
    vault.mkdir()
    obs_repo.mkdir()
    plain_repo.mkdir()

    reg = _write_registry(
        tmp_path / "projects.json",
        {
            "obs-app": {
                "project": "Obs App",
                "tag": "OA",
                "repo": str(obs_repo),
                "vault": str(vault),
                "folder": str(vault / "Obs App"),
            },
            "plain-app": {
                "project": "Plain App",
                "tag": "PA",
                "repo": str(plain_repo),
                "obsidian_enabled": False,
                "handoff_dir": ".handoff",
            },
            "obs-alias": {
                "alias_of": "obs-app",
                "repo": str(tmp_path / "alias-ignored"),
                "vault": str(tmp_path / "alias-vault-ignored"),
            },
            "unsafe-root": {
                "project": "Unsafe Root",
                "tag": "UR",
                "repo": "/",
                "obsidian_enabled": False,
                "handoff_dir": "~",
            },
            "unsafe-chars": {
                "project": "Unsafe Chars",
                "tag": "UC",
                "repo": str(tmp_path / "bad*dir"),
                "obsidian_enabled": False,
                "handoff_dir": str(tmp_path / "bad)dir"),
            },
            "unsafe-linesep": {
                "project": "Unsafe LineSep",
                "tag": "UL",
                "repo": str(tmp_path / "bad\ndir"),
            },
        },
    )

    m2 = render_auto_handoff_schedule(
        target="antigravity-sidecar",
        wake="review",
        tz_name="UTC",
        registry_path=str(reg),
        config_dir=tmp_path / "cfg",
        dry_run=True,
    )
    sc2 = json.loads(next(iter(m2["files"].values())))
    assert "--frozen" in sc2["args"]
    perms = sc2["agent_permissions"]
    assert "workspace_uris" not in perms
    grants = perms["access_grants"]
    expected = sorted(
        [
            f"read_file({(vault / '_Handoff').resolve()})",
            f"read_file({obs_repo.resolve()})",
            f"read_file({(plain_repo / '.handoff').resolve()})",
            f"read_file({plain_repo.resolve()})",
        ]
    )
    assert grants == expected
    assert all(g.startswith("read_file(") and g.endswith(")") for g in grants)
    assert not any("write_file(" in g or "command(" in g or "*" in g for g in grants)

    m1 = render_auto_handoff_schedule(
        target="antigravity-sidecar",
        wake="none",
        tz_name="UTC",
        registry_path=str(reg),
        config_dir=tmp_path / "cfg",
        dry_run=True,
    )
    sc1 = json.loads(next(iter(m1["files"].values())))
    assert "--frozen" in sc1["args"]
    assert "agent_permissions" not in sc1

    # Missing registry produces explicit empty deny-all access_grants list.
    missing = render_auto_handoff_schedule(
        target="antigravity-sidecar",
        wake="review",
        tz_name="UTC",
        registry_path=str(tmp_path / "does-not-exist.json"),
        config_dir=tmp_path / "cfg",
        dry_run=True,
    )
    sc_missing = json.loads(next(iter(missing["files"].values())))
    assert sc_missing["agent_permissions"] == {"access_grants": []}


def test_render_schedule_cli_registry_flag(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from ecosystem_hub_mcp.sync import main as sync_main

    repo_cli = tmp_path / "cli-repo"
    repo_cli.mkdir()
    reg = _write_registry(
        tmp_path / "projects.json",
        {
            "cli-app": {
                "project": "CLI App",
                "tag": "CA",
                "repo": str(repo_cli),
                "obsidian_enabled": False,
                "handoff_dir": str(repo_cli / ".handoff"),
            }
        },
    )
    rc = sync_main(
        [
            "render-schedule",
            "--target",
            "antigravity-sidecar",
            "--wake",
            "review",
            "--registry",
            str(reg),
            "--config-dir",
            str(tmp_path / "cfg"),
            "--tz",
            "UTC",
            "--dry-run",
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    payload = json.loads(next(iter(out["files"].values())))
    assert "--frozen" in payload["args"]
    assert payload["agent_permissions"]["access_grants"] == sorted(
        [
            f"read_file({repo_cli.resolve()})",
            f"read_file({(repo_cli / '.handoff').resolve()})",
        ]
    )


def test_resolve_github_token_fallback_paths_and_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess
    from ecosystem_hub_mcp import git_backends

    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(git_backends.shutil, "which", lambda _cmd: None)
    monkeypatch.setattr(git_backends.os.path, "isfile", lambda p: p == "/usr/bin/gh")
    monkeypatch.setattr(git_backends.os, "access", lambda p, _m: p == "/usr/bin/gh")

    seen_calls: list[tuple[list[str], int | None]] = []

    def fake_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
        seen_calls.append((cmd, kwargs.get("timeout")))
        return subprocess.CompletedProcess(cmd, 0, stdout="tok-from-fallback\n", stderr="")

    monkeypatch.setattr(git_backends.subprocess, "run", fake_run)
    assert git_backends._resolve_github_token(None) == "tok-from-fallback"
    assert seen_calls == [(["/usr/bin/gh", "auth", "token"], 15)]

    def timeout_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout", 15))

    monkeypatch.setattr(git_backends.subprocess, "run", timeout_run)
    with pytest.raises(LintError, match="GitHub authentication required"):
        git_backends._resolve_github_token(None)


def test_find_agentapi_bin_fallback_home_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ecosystem_hub_mcp import auto_handoff

    monkeypatch.setattr(auto_handoff.shutil, "which", lambda _cmd: None)
    monkeypatch.setattr(auto_handoff.Path, "home", lambda: tmp_path)
    bin_dir = tmp_path / ".gemini" / "antigravity" / "bin"
    bin_dir.mkdir(parents=True)
    exe_name = "agentapi.exe" if auto_handoff.os.name == "nt" else "agentapi"
    fake_bin = bin_dir / exe_name
    fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_bin.chmod(0o755)

    assert auto_handoff._find_agentapi_bin() == str(fake_bin)


def test_run_vault_doc_check_timeout_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess
    from ecosystem_hub_mcp import sync

    dest = tmp_path / "Vault" / "_Handoff"
    dest.mkdir(parents=True)
    monkeypatch.setattr(sync, "_find_ecosystem_check_bin", lambda: "/usr/bin/ecosystem-check")

    def fake_timeout(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
        assert kwargs.get("timeout") == 30
        raise subprocess.TimeoutExpired(cmd, 30)

    monkeypatch.setattr(sync.subprocess, "run", fake_timeout)
    code_plain, msg_plain = sync.run_vault_doc_check(str(dest), script_path="", plain_folder=True)
    assert code_plain == 1 and "timed out after 30s" in msg_plain

    code_obs, msg_obs = sync.run_vault_doc_check(str(dest), script_path="", plain_folder=False)
    assert code_obs == 1 and "timed out after 30s" in msg_obs


def test_github_private_repo_etag_304_and_public_flip_fails_closed(tmp_path: Path) -> None:
    cache_path = tmp_path / "state" / "etags.json"
    repo_headers_seen: list[str | None] = []
    state = {"mode": "private_200"}

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None) -> HTTPResponse:
        if url.endswith("/repos/octo/private-hub"):
            repo_headers_seen.append(headers.get("If-None-Match"))
            if state["mode"] == "private_200":
                return HTTPResponse(
                    200,
                    json.dumps({"private": True}).encode("utf-8"),
                    headers={"ETag": '"repo-etag-1"'},
                )
            if state["mode"] == "private_304":
                return HTTPResponse(304, b"", headers={"ETag": '"repo-etag-1"'})
            return HTTPResponse(
                200,
                json.dumps({"private": False}).encode("utf-8"),
                headers={"ETag": '"repo-etag-2"'},
            )
        if "/git/trees/" in url:
            return HTTPResponse(200, json.dumps({"tree": []}).encode("utf-8"), headers={"ETag": '"tree-1"'})
        raise AssertionError(f"Unexpected call {method} {url}")

    gh1 = GitHubRepoBackend("octo/private-hub", token="tok", transport=transport, etag_cache_path=cache_path, require_private=True)
    assert gh1.list_inbox_plans() == []
    assert repo_headers_seen == [None]
    cached = json.loads(cache_path.read_text(encoding="utf-8"))
    assert cached["repo:octo/private-hub"] == {"etag": '"repo-etag-1"', "private": True}

    state["mode"] = "private_304"
    gh2 = GitHubRepoBackend("octo/private-hub", token="tok", transport=transport, etag_cache_path=cache_path, require_private=True)
    assert gh2.list_inbox_plans() == []
    assert repo_headers_seen[-1] == '"repo-etag-1"'

    state["mode"] = "public_flip"
    gh3 = GitHubRepoBackend("octo/private-hub", token="tok", transport=transport, etag_cache_path=cache_path, require_private=True)
    with pytest.raises(LintError, match="non-private GitHub hub"):
        gh3.list_inbox_plans()
    cached_after = json.loads(cache_path.read_text(encoding="utf-8"))
    assert "repo:octo/private-hub" not in cached_after


def test_github_corrupted_base64_or_non_utf8_raises_lint_error() -> None:
    def make_backend(payload_obj: dict) -> GitHubRepoBackend:
        def transport(method: str, url: str, headers: dict[str, str], body: bytes | None) -> HTTPResponse:
            return HTTPResponse(200, json.dumps(payload_obj).encode("utf-8"))

        return GitHubRepoBackend("octo/private-hub", token="tok", transport=transport)

    gh_bad_b64 = make_backend({"sha": "s1", "encoding": "base64", "content": "!!!not-base64!!!"})
    with pytest.raises(LintError, match="Invalid base64 or non-UTF-8"):
        gh_bad_b64._get_file_and_sha("projects/alpha-app/inbox/bad.md")

    gh_bad_utf8 = make_backend(
        {"sha": "s2", "encoding": "base64", "content": base64.b64encode(b"\xff\xfe\xfd").decode("ascii")}
    )
    with pytest.raises(LintError, match="Invalid base64 or non-UTF-8"):
        gh_bad_utf8._get_file_and_sha("projects/alpha-app/inbox/bad.md")

    gh_none_enc = make_backend({"sha": "s3", "encoding": "none", "content": ""})
    with pytest.raises(LintError, match="Unsupported GitHub encoding"):
        gh_none_enc._get_file_and_sha("projects/alpha-app/inbox/big.md")


def test_read_remote_inbox_ignores_stray_malformed_filename() -> None:
    from ecosystem_hub_mcp.sync import read_remote_inbox

    class StubBackend:
        backend_name = "local"

        def list_inbox_plans(self, project_slug: str | None = None) -> list[str]:
            return [
                "stray-no-double-underscore.md",
                "alpha-app__valid-plan-20261205-0900.md",
            ]

        def read_inbox_plan(self, filename: str) -> str:
            assert filename == "alpha-app__valid-plan-20261205-0900.md"
            return "---\nproject_slug: alpha-app\nstatus: approved\n---\n\n# Valid\n"

    res = read_remote_inbox(StubBackend(), project_slug="alpha-app", latest=True)  # type: ignore[arg-type]
    assert res["filename"] == "alpha-app__valid-plan-20261205-0900.md"


def test_etag_cache_and_audit_jsonl_owner_only_permissions(tmp_path: Path) -> None:
    import os
    import stat
    from ecosystem_hub_mcp.auto_handoff import _append_audit_record

    if os.name != "posix":
        pytest.skip("POSIX permission mode bits check only")

    cache_path = tmp_path / "state" / "etags.json"
    gh = _in_memory_github_backend({}, etag_cache_path=cache_path)
    assert gh.list_inbox_plans() == []
    cache_mode = stat.S_IMODE(cache_path.stat().st_mode)
    assert cache_mode == 0o600
    assert not any(p.name.endswith(".tmp") for p in cache_path.parent.iterdir())

    audit_path = tmp_path / "state" / "auto-handoff.jsonl"
    _append_audit_record(audit_path, {"ts": "2026-12-05T00:00:00+00:00", "woken": False})
    audit_mode = stat.S_IMODE(audit_path.stat().st_mode)
    assert audit_mode == 0o600
