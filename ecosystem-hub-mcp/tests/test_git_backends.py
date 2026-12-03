"""Tests for zero-server GitHub (`1A-github`) and Hugging Face (`1A-hf`) hub backends."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import threading
from typing import Any
import urllib.parse

import pytest

from ecosystem_hub_mcp.git_backends import (
    GitHubRepoBackend,
    HFDatasetBackend,
    HTTPResponse,
    _default_http_transport,
    render_projects_index,
)
from ecosystem_hub_mcp.linter import LintError, append_datetime_suffix
from ecosystem_hub_mcp.storage import LocalFilesystemBackend
from ecosystem_hub_mcp.sync import main as sync_main, sync_gcs_to_local


def _fake_github_transport(files: dict[str, str]):
    """In-memory mock of GitHub Contents + Recursive Tree APIs."""
    commits: list[tuple[str, str]] = []

    def sha_for(text: str) -> str:
        return f"sha-{abs(hash(text)) % 10_000_000}"

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None) -> HTTPResponse:
        parsed = urllib.parse.urlparse(url)
        path = parsed.path
        if "/git/trees/" in path and method == "GET":
            tree = [
                {"path": p, "type": "blob", "sha": sha_for(txt)}
                for p, txt in sorted(files.items())
            ]
            return HTTPResponse(200, json.dumps({"tree": tree}).encode("utf-8"))

        marker = "/contents/"
        assert marker in path, f"Unexpected URL: {url}"
        rel_path = urllib.parse.unquote(path.split(marker, 1)[1])

        if method == "GET":
            if rel_path not in files:
                return HTTPResponse(404, b'{"message":"Not Found"}')
            txt = files[rel_path]
            payload = {
                "path": rel_path,
                "sha": sha_for(txt),
                "content": base64.b64encode(txt.encode("utf-8")).decode("ascii"),
            }
            return HTTPResponse(200, json.dumps(payload).encode("utf-8"))

        if method == "PUT":
            assert body is not None
            data = json.loads(body.decode("utf-8"))
            if rel_path in files:
                assert data.get("sha") == sha_for(files[rel_path])
            txt = base64.b64decode(data["content"]).decode("utf-8")
            files[rel_path] = txt
            commits.append(("PUT", rel_path))
            return HTTPResponse(200, b'{"content":{"sha":"new"}}')

        if method == "DELETE":
            assert body is not None
            data = json.loads(body.decode("utf-8"))
            assert rel_path in files
            assert data.get("sha") == sha_for(files[rel_path])
            del files[rel_path]
            commits.append(("DELETE", rel_path))
            return HTTPResponse(200, b'{}')

        raise AssertionError(f"Unhandled method {method} {url}")

    return transport, commits


def _fake_hf_transport(files: dict[str, str]):
    """In-memory mock of Hugging Face Dataset tree, resolve, and NDJSON commit APIs."""
    ndjson_commits: list[list[dict[str, Any]]] = []

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None) -> HTTPResponse:
        parsed = urllib.parse.urlparse(url)
        path = parsed.path

        if "/tree/" in path and method == "GET":
            # /api/datasets/<owner>/<repo>/tree/<branch>/projects
            entries = [
                {"type": "file", "path": p}
                for p in sorted(files)
                if p.startswith("projects/")
            ]
            return HTTPResponse(200, json.dumps(entries).encode("utf-8"))

        if "/resolve/" in path and method == "GET":
            # /datasets/<owner>/<repo>/resolve/<branch>/<rel_path>
            parts = path.split("/resolve/", 1)[1]
            _branch, rel_path = parts.split("/", 1)
            rel_path = urllib.parse.unquote(rel_path)
            if rel_path not in files:
                return HTTPResponse(404, b"Not Found")
            return HTTPResponse(200, files[rel_path].encode("utf-8"))

        if "/commit/" in path and method == "POST":
            assert body is not None
            ops = [json.loads(line) for line in body.decode("utf-8").splitlines() if line.strip()]
            ndjson_commits.append(ops)
            for op in ops:
                if op["key"] == "file":
                    val = op["value"]
                    files[val["path"]] = base64.b64decode(val["content"]).decode("utf-8")
                elif op["key"] == "deletedFile":
                    files.pop(op["value"]["path"], None)
            return HTTPResponse(200, b'{"commitOid":"abc123"}')

        raise AssertionError(f"Unhandled HF request: {method} {url}")

    return transport, ndjson_commits


def test_append_datetime_suffix() -> None:
    fixed = datetime(2026, 12, 3, 20, 45, tzinfo=timezone.utc)
    assert append_datetime_suffix("Auth Flow", now=fixed, tz_spec="+00:00") == "auth-flow-20261203-2045"
    already = "auth-flow-20261203-2045"
    assert append_datetime_suffix(already, now=fixed, tz_spec="+00:00") == already
    long_res = append_datetime_suffix("x" * 70, now=fixed, tz_spec="+00:00")
    assert len(long_res) <= 64
    assert long_res.endswith("-20261203-2045")


def test_github_backend_pull_archive_snapshot_index_and_runs(tmp_path: Path) -> None:
    vault_root = tmp_path / "Obsidian Vault"
    proj_dir = vault_root / "Alpha App"
    handoff_dir = vault_root / "_Handoff"
    proj_dir.mkdir(parents=True)
    handoff_dir.mkdir(parents=True)

    reg_path = tmp_path / "projects.json"
    reg_path.write_text(
        json.dumps(
            {
                "version": 1,
                "projects": {
                    "alpha-app": {
                        "project": "Alpha App",
                        "tag": "AA",
                        "repo": str(tmp_path / "alpha"),
                        "vault": str(vault_root),
                        "folder": str(proj_dir),
                        "handoff_mode": "1A-github",
                        "hub_repo": "octo/agy-handoff-hub",
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    good_plan = (
        "---\nproject: Alpha App\nproject_slug: alpha-app\ntitle: auth-fix-20261203-2045\n"
        "status: approved\nupdated: 2026-12-03 20:45 +08:00\nsource: web-planner\n---\n\n# Goal\nClean plan.\n"
    )
    bad_plan = "---\nstatus: approved\n---\n\ntoken " + "ghp_" + "1234567890abcdefghij1234\n"
    remote_files: dict[str, str] = {
        "projects/INDEX.md": render_projects_index(
            None,
            project="Beta Lab",
            project_slug="beta-lab",
            tag="BL",
            git_sha="1111111",
            updated="2026-12-02 10:00 +08:00",
        ),
        "projects/alpha-app/inbox/auth-fix-20261203-2045.md": good_plan,
        "projects/alpha-app/inbox/old/auth-fix-20261203-2045.md": "older archived plan\n",
        "projects/alpha-app/inbox/leaked-secret-20261203-2045.md": bad_plan,
    }
    transport, commits = _fake_github_transport(remote_files)
    gh = GitHubRepoBackend("octo/agy-handoff-hub", token="tok", transport=transport)

    local = LocalFilesystemBackend(str(handoff_dir))
    summary = sync_gcs_to_local(
        gh,
        local,
        include_inbox=True,
        registry_path=str(reg_path),
    )

    assert len(summary["inbox_auto_tagged"]) == 1
    assert summary["inbox_auto_tagged"][0]["to"] == "AA plan - auth-fix-20261203-2045.md"
    assert (handoff_dir / "AA plan - auth-fix-20261203-2045.md").read_text(encoding="utf-8") == good_plan
    assert len(summary["rejected"]) == 1
    assert "ghp_" in summary["rejected"][0]["reason"]

    # Copy-before-delete preserved existing archive in inbox/old/ with timestamp suffix.
    assert "projects/alpha-app/inbox/auth-fix-20261203-2045.md" not in remote_files
    old_keys = [k for k in remote_files if k.startswith("projects/alpha-app/inbox/old/")]
    assert len(old_keys) == 2
    assert any(op == "PUT" and "inbox/old/" in path for op, path in commits)

    # save_snapshot updates projects/<slug>/snapshot.md AND preserves existing rows in projects/INDEX.md.
    snap_txt = (
        "---\nproject: Alpha App\nproject_slug: alpha-app\ntag: AA\n"
        "git_sha: 2222222\nstatus: active\nupdated: 2026-12-03 20:46 +08:00\n---\n\n# Alpha\n"
    )
    snap_res = gh.save_snapshot("alpha-app", snap_txt)
    assert snap_res["saved"] == "projects/alpha-app/snapshot.md"
    assert snap_res["index_updated"] == "projects/INDEX.md"
    idx_txt = remote_files["projects/INDEX.md"]
    assert "| Alpha App | [`projects/alpha-app/`](alpha-app/snapshot.md) | `AA` | `2222222` |" in idx_txt
    assert "| Beta Lab | [`projects/beta-lab/`](beta-lab/snapshot.md) | `BL` | `1111111` |" in idx_txt

    # Scoped run cards
    gh.save_run_card(
        "alpha-app",
        "20261203T204500Z-eval-1.json",
        json.dumps({"project": "Alpha App", "project_slug": "alpha-app", "run_id": "eval-1", "metrics": {"acc": 0.9}}),
    )
    assert gh.list_run_projects() == ["alpha-app"]
    assert gh.count_runs("alpha-app") == 1
    assert gh.list_runs("alpha-app")[0]["metrics"]["acc"] == 0.9


def test_hf_backend_atomic_commits_token_and_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    hf_home = tmp_path / "hf_home"
    hf_home.mkdir()
    (hf_home / "token").write_text("hf_" + "TestTokenForUnitTestsOnly", encoding="utf-8")
    monkeypatch.setenv("HF_HOME", str(hf_home))
    monkeypatch.delenv("HF_TOKEN", raising=False)
    monkeypatch.delenv("HUGGING_FACE_HUB_TOKEN", raising=False)

    vault_root = tmp_path / "Vault"
    proj_dir = vault_root / "ML App"
    handoff_dir = vault_root / "_Handoff"
    proj_dir.mkdir(parents=True)
    handoff_dir.mkdir(parents=True)

    reg_path = tmp_path / "projects.json"
    reg_path.write_text(
        json.dumps(
            {
                "version": 1,
                "projects": {
                    "ml-app": {
                        "project": "ML App",
                        "tag": "ML",
                        "repo": str(tmp_path / "ml-repo"),
                        "vault": str(vault_root),
                        "folder": str(proj_dir),
                        "handoff_mode": "1A-hf",
                        "hub_repo": "researcher/agy-handoff-hub",
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    remote_files: dict[str, str] = {
        "projects/ml-app/inbox/sweep-plan-20261203-2045.md": (
            "---\nproject: ML App\ntitle: sweep-plan-20261203-2045\nstatus: approved\n---\n\n# Sweep\n"
        ),
    }
    transport, ndjson_commits = _fake_hf_transport(remote_files)
    hf = HFDatasetBackend("researcher/agy-handoff-hub", transport=transport)

    # Pull directly using HF backend and verify single atomic NDJSON commit archives inbox file.
    local = LocalFilesystemBackend(str(handoff_dir))
    res = sync_gcs_to_local(hf, local, include_inbox=True, registry_path=str(reg_path))
    assert res["inbox_auto_tagged"][0]["to"] == "ML plan - sweep-plan-20261203-2045.md"
    assert "projects/ml-app/inbox/sweep-plan-20261203-2045.md" not in remote_files
    assert "projects/ml-app/inbox/old/sweep-plan-20261203-2045.md" in remote_files
    assert any(
        any(op["key"] == "file" for op in ops) and any(op["key"] == "deletedFile" for op in ops)
        for ops in ndjson_commits
    )

    # save_snapshot commits both snapshot.md and projects/INDEX.md atomically.
    hf.save_snapshot(
        "ml-app",
        "---\nproject: ML App\nproject_slug: ml-app\ntag: ML\ngit_sha: abc9999\nstatus: active\nupdated: 2026-12-03 20:47 +08:00\n---\n\n# ML App\n",
    )
    assert "projects/ml-app/snapshot.md" in remote_files
    assert "| ML App | [`projects/ml-app/`](ml-app/snapshot.md) | `ML` | `abc9999` |" in remote_files["projects/INDEX.md"]

    # CLI wiring via monkeypatched HFDatasetBackend transport
    snap_file = tmp_path / "snap.md"
    snap_file.write_text("# Live Snap\nReady.\n", encoding="utf-8")
    monkeypatch.setattr(
        "ecosystem_hub_mcp.git_backends._default_http_transport",
        transport,
    )
    rc = sync_main(
        [
            "push-snapshot",
            "--hf-repo",
            "researcher/agy-handoff-hub",
            "--project",
            "ML App",
            "--tag",
            "ML",
            "--file",
            str(snap_file),
            "--git-sha",
            "def4567",
        ]
    )
    assert rc == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["pushed"] == "projects/ml-app/snapshot.md"
    assert "`def4567`" in remote_files["projects/INDEX.md"]

    # Reject bad repo / branch names & conflicting backend flags
    with pytest.raises(LintError):
        GitHubRepoBackend("../bad", token="tok")
    with pytest.raises(LintError):
        HFDatasetBackend("owner/repo", branch="../bad", token="tok")
    with pytest.raises(SystemExit) as exc:
        sync_main(["pull", "--github-repo", "a/b", "--hf-repo", "c/d"])
    assert exc.value.code == 2


def test_default_http_transport_strips_auth_on_cross_origin_redirect_only() -> None:
    seen_target_auth: list[tuple[str, str | None]] = []

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            if self.path == "/same-origin":
                self.send_response(302)
                self.send_header("Location", "/target-same")
                self.end_headers()
                return
            if self.path == "/cross-origin":
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{server_b.server_port}/target-cross")
                self.end_headers()
                return
            seen_target_auth.append((self.path, self.headers.get("Authorization")))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

    server_a = HTTPServer(("127.0.0.1", 0), _Handler)
    server_b = HTTPServer(("127.0.0.1", 0), _Handler)
    t_a = threading.Thread(target=server_a.serve_forever, daemon=True)
    t_b = threading.Thread(target=server_b.serve_forever, daemon=True)
    t_a.start()
    t_b.start()
    try:
        headers = {"Authorization": "Bearer test-secret-token"}
        r_same = _default_http_transport(
            "GET", f"http://127.0.0.1:{server_a.server_port}/same-origin", headers
        )
        r_cross = _default_http_transport(
            "GET", f"http://127.0.0.1:{server_a.server_port}/cross-origin", headers
        )
        assert r_same.status == 200 and r_same.body == b"ok"
        assert r_cross.status == 200 and r_cross.body == b"ok"
        assert seen_target_auth == [
            ("/target-same", "Bearer test-secret-token"),
            ("/target-cross", None),
        ]
    finally:
        server_a.shutdown()
        server_b.shutdown()
        server_a.server_close()
        server_b.server_close()


def test_inbox_collision_disambiguation_suffix_preservation_and_cache_eviction() -> None:
    long_a = "very-long-plan-name-exceeding-sixty-four-characters-alpha-beta-gamma-20261203-2045.md"
    long_b = "very_long_plan_name_exceeding_sixty_four_characters_alpha_beta_gamma-20261203-2045.md"
    initial_files = {
        "projects/alpha-app/inbox/My Plan.md": "# Upper Plan\n",
        "projects/alpha-app/inbox/my-plan.md": "# Lower Plan\n",
        f"projects/alpha-app/inbox/{long_a}": "# Long A\n",
        f"projects/alpha-app/inbox/{long_b}": "# Long B\n",
    }

    for backend_cls, transport_factory in (
        (GitHubRepoBackend, _fake_github_transport),
        (HFDatasetBackend, _fake_hf_transport),
    ):
        remote_files = dict(initial_files)
        transport, _commits = transport_factory(remote_files)
        backend = backend_cls("octo/agy-handoff-hub", token="tok", transport=transport)

        plans = backend.list_inbox_plans()
        assert len(plans) == 4
        assert len(set(plans)) == 4
        long_plans = [p for p in plans if "very-long" in p]
        assert len(long_plans) == 2
        for lp in long_plans:
            title_part = lp.split("__", 1)[1][:-3]
            assert len(title_part) <= 64
            assert title_part.endswith("-20261203-2045")

        # save_inbox_plan reuses mapped remote path instead of creating a sibling file.
        saved_path = backend.save_inbox_plan("alpha-app__my-plan.md", "# Updated Upper\n")
        assert saved_path == "projects/alpha-app/inbox/My Plan.md"
        assert "projects/alpha-app/inbox/my-plan.md" in remote_files
        assert sum(1 for k in remote_files if k.startswith("projects/alpha-app/inbox/") and "/old/" not in k) == 4

        # archive_inbox_plan moves each distinct file and evicts it from _inbox_paths.
        for plan in plans:
            backend.archive_inbox_plan(plan)
            assert plan not in backend._inbox_paths
        remaining_inbox = [
            k for k in remote_files if k.startswith("projects/alpha-app/inbox/") and "/old/" not in k
        ]
        assert remaining_inbox == []
        archived_files = [k for k in remote_files if k.startswith("projects/alpha-app/inbox/old/")]
        assert len(archived_files) == 4


def test_render_projects_index_unicode_separators_and_backticks() -> None:
    rendered = render_projects_index(
        None,
        project="Alpha\u2028App|v2`bad",
        project_slug="alpha-app",
        tag="A`A\x85",
        git_sha="abc`123\u2029def",
        updated="2026-12-03\u202810:00",
    )
    assert "\u2028" not in rendered
    assert "\u2029" not in rendered
    assert "\x85" not in rendered
    data_lines = [ln for ln in rendered.splitlines() if ln.startswith("| Alpha")]
    assert len(data_lines) == 1
    assert "| Alpha App v2 bad | [`projects/alpha-app/`](alpha-app/snapshot.md) | `A A` | `abc 123 def` | 2026-12-03 10:00 |" == data_lines[0]

    # Legacy existing_markdown containing \u2028 inside a row must not be dropped.
    legacy = (
        "# Ecosystem Hub Projects Index\n\n"
        "| Project | Subfolder | Tag | Git SHA | Updated |\n"
        "| :--- | :--- | :---: | :--- | :--- |\n"
        "| Beta\u2028Lab | [`projects/beta-lab/`](beta-lab/snapshot.md) | `BL` | `1111111` | 2026-12-02 10:00 +08:00 |\n"
    )
    merged = render_projects_index(
        legacy,
        project="Alpha App",
        project_slug="alpha-app",
        tag="AA",
        git_sha="2222222",
        updated="2026-12-03 10:00 +08:00",
    )
    assert "| Beta Lab | [`projects/beta-lab/`](beta-lab/snapshot.md) | `BL` | `1111111` |" in merged
    assert "| Alpha App | [`projects/alpha-app/`](alpha-app/snapshot.md) | `AA` | `2222222` |" in merged


def test_github_save_snapshot_retries_on_409_index_conflict() -> None:
    remote_files: dict[str, str] = {
        "projects/INDEX.md": render_projects_index(
            None,
            project="Beta Lab",
            project_slug="beta-lab",
            tag="BL",
            git_sha="1111111",
            updated="2026-12-02 10:00 +08:00",
        ),
    }
    base_transport, _commits = _fake_github_transport(remote_files)
    index_put_calls = 0

    def racing_transport(
        method: str, url: str, headers: dict[str, str], body: bytes | None
    ) -> HTTPResponse:
        nonlocal index_put_calls
        if method == "PUT" and url.endswith("/contents/projects/INDEX.md"):
            index_put_calls += 1
            if index_put_calls == 1:
                # Simulate a concurrent commit updating INDEX.md after our initial GET.
                remote_files["projects/INDEX.md"] = render_projects_index(
                    remote_files["projects/INDEX.md"],
                    project="Gamma Lab",
                    project_slug="gamma-lab",
                    tag="GL",
                    git_sha="3333333",
                    updated="2026-12-03 09:00 +08:00",
                )
                return HTTPResponse(409, b'{"message":"sha mismatch"}')
        return base_transport(method, url, headers, body)

    gh = GitHubRepoBackend("octo/agy-handoff-hub", token="tok", transport=racing_transport)
    snap_txt = (
        "---\nproject: Alpha App\nproject_slug: alpha-app\ntag: AA\n"
        "git_sha: 2222222\nstatus: active\nupdated: 2026-12-03 20:46 +08:00\n---\n\n# Alpha\n"
    )
    res = gh.save_snapshot("alpha-app", snap_txt)
    assert res["index_updated"] == "projects/INDEX.md"
    assert index_put_calls == 2
    final_idx = remote_files["projects/INDEX.md"]
    assert "alpha-app" in final_idx
    assert "beta-lab" in final_idx
    assert "gamma-lab" in final_idx

    # Exhausted 409 retries must fail closed with LintError.
    def always_409_transport(
        method: str, url: str, headers: dict[str, str], body: bytes | None
    ) -> HTTPResponse:
        if method == "PUT" and url.endswith("/contents/projects/INDEX.md"):
            return HTTPResponse(409, b'{"message":"conflict"}')
        return base_transport(method, url, headers, body)

    gh_fail = GitHubRepoBackend("octo/agy-handoff-hub", token="tok", transport=always_409_transport)
    with pytest.raises(LintError, match="409"):
        gh_fail.save_snapshot("alpha-app", snap_txt)
