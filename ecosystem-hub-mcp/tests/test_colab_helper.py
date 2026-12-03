"""Tests for standalone colab-helper/log_run.py."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib.util
import json
import math
from pathlib import Path
import threading

import pytest

from test_handoff import _FakeGCSClient

_HELPER_PATH = Path(__file__).resolve().parents[2] / "colab-helper" / "log_run.py"
_SPEC = importlib.util.spec_from_file_location("colab_log_run", _HELPER_PATH)
assert _SPEC and _SPEC.loader
_MOD = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MOD)

MAX_RUN_CARD_BYTES = _MOD.MAX_RUN_CARD_BYTES
RunCardError = _MOD.RunCardError
log_run = _MOD.log_run
validate_run_card = _MOD.validate_run_card


def test_log_run_direct_gcs_and_dual_drive_backup(tmp_path: Path) -> None:
    fake_client = _FakeGCSClient()
    drive_dir = tmp_path / "ML-Hub" / "colab-runs"

    res = log_run(
        project="Recipe App",
        run_id="LoRA Run #02",
        metrics={"eval_loss": 0.381, "accuracy": 0.934, "tokens_per_sec": 151.2},
        bucket="my-hub-bucket",
        drive_dir=str(drive_dir),
        drive_url="https://drive.google.com/drive/folders/demo-folder",
        notes="2 epochs, batch size 16 on T4 GPU.",
        authenticate_colab=False,
        gcs_client=fake_client,
    )

    assert res["gcs_uri"].startswith("gs://my-hub-bucket/_Runs/recipe-app/")
    assert res["drive_path"] is not None
    drive_file = Path(res["drive_path"])
    assert drive_file.is_file()

    # Check GCS content matches Drive JSON identically.
    blob_key = "_Runs/recipe-app/" + res["filename"]
    gcs_raw = fake_client.bucket("my-hub-bucket").objects[blob_key].decode("utf-8")
    assert gcs_raw == drive_file.read_text(encoding="utf-8")

    parsed = json.loads(gcs_raw)
    assert parsed["project_slug"] == "recipe-app"
    assert parsed["run_id"] == "lora-run-02"
    assert parsed["metrics"]["accuracy"] == 0.934


def test_log_run_drive_only_fallback(tmp_path: Path) -> None:
    drive_dir = tmp_path / "DriveRuns"
    res = log_run(
        project="Vision Lab",
        run_id="drive-only-1",
        metrics={"loss": 0.55},
        drive_dir=str(drive_dir),
        authenticate_colab=False,
    )
    assert res["gcs_uri"] is None
    assert Path(res["drive_path"]).is_file()


def test_log_run_validation_guards(tmp_path: Path) -> None:
    with pytest.raises(RunCardError):
        log_run(project="Vision", run_id="r1", metrics={"loss": 0.1})  # No destination

    with pytest.raises(RunCardError):
        validate_run_card({"project": "Vision", "run_id": "r1", "metrics": {"ok": True}})

    with pytest.raises(RunCardError):
        validate_run_card({"project": "Vision", "run_id": "r1", "metrics": {"loss": math.nan}})

    with pytest.raises(RunCardError):
        validate_run_card({"project": "Vision", "run_id": "r1", "metrics": {"loss": 10**400}})

    with pytest.raises(RunCardError):
        validate_run_card(
            {"project": "Vision", "run_id": "r1", "metrics": {"sk-" + "proj1234567890abcdef": 1.0}}
        )

    with pytest.raises(RunCardError):
        validate_run_card(
            {"project": "Vision", "run_id": "r1", "metrics": {"OPENAI_API_KEY=testvalue123456": 1.0}}
        )

    with pytest.raises(RunCardError):
        validate_run_card(
            {"project": "Vision", "run_id": "r1", "metrics": {"gem" + "ini_loss": 0.5}}
        )

    with pytest.raises(RunCardError):
        validate_run_card(
            {
                "project": "Vision",
                "run_id": "r1",
                "metrics": {"loss": 0.1},
                "drive_url": "http://insecure.example.com/item",
            }
        )

    secret = "secret " + "sk-" + "proj1234567890abcdef"
    with pytest.raises(RunCardError):
        log_run(
            project="Vision",
            run_id="r1",
            metrics={"loss": 0.1},
            drive_dir=str(tmp_path),
            notes=secret,
        )

    for extra_secret in (
        "oauth " + "GOCSPX-" + "AbCdEf1234567890_XyZ12345678",
        "pat " + "github_pat_" + "11ABCDEFG0123456789_abcdefghijklmnop",
    ):
        with pytest.raises(RunCardError):
            log_run(
                project="Vision",
                run_id="r1",
                metrics={"loss": 0.1},
                drive_dir=str(tmp_path),
                notes=extra_secret,
            )

    with pytest.raises(RunCardError):
        log_run(
            project="Vision",
            run_id="r1",
            metrics={"loss": 0.1},
            drive_dir=str(tmp_path),
            notes="Drafted by Gemini.",
        )

    with pytest.raises(RunCardError):
        log_run(
            project="Vision",
            run_id="r1",
            metrics={"loss": 0.1},
            drive_dir=str(tmp_path),
            notes="x" * (MAX_RUN_CARD_BYTES + 100),
        )


def test_log_run_github_and_hf_targets() -> None:
    requests: list[tuple[str, str, bytes | None]] = []

    def fake_http(method: str, url: str, headers: dict[str, str], body: bytes | None) -> tuple[int, bytes]:
        requests.append((method, url, body))
        return 200, b"{}"

    res = log_run(
        project="Recipe App",
        run_id="gh-hf-run",
        metrics={"eval_loss": 0.25, "acc": 0.95},
        github_repo="octo/agy-handoff-hub",
        hf_repo="researcher/agy-handoff-hub",
        github_token="ghp_" + "TestTokenForUnitTestsOnly",
        hf_token="hf_" + "TestTokenForUnitTestsOnly",
        authenticate_colab=False,
        http_opener=fake_http,
    )

    assert res["github_url"].startswith("https://github.com/octo/agy-handoff-hub/blob/main/projects/recipe-app/runs/")
    assert res["hf_url"].startswith("https://huggingface.co/datasets/researcher/agy-handoff-hub/blob/main/projects/recipe-app/runs/")
    assert len(requests) == 2
    assert requests[0][0] == "PUT"
    assert requests[1][0] == "POST"

    with pytest.raises(RunCardError):
        log_run(
            project="Recipe App",
            run_id="bad-repo",
            metrics={"loss": 0.1},
            github_repo="../escape",
            github_token="tok",
            authenticate_colab=False,
        )


def test_colab_http_call_strips_auth_on_cross_origin_redirect_only() -> None:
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
        headers = {"Authorization": "Bearer colab-secret-token"}
        s1, b1 = _MOD._default_http_call(
            "GET", f"http://127.0.0.1:{server_a.server_port}/same-origin", headers, None
        )
        s2, b2 = _MOD._default_http_call(
            "GET", f"http://127.0.0.1:{server_a.server_port}/cross-origin", headers, None
        )
        assert (s1, b1) == (200, b"ok")
        assert (s2, b2) == (200, b"ok")
        assert seen_target_auth == [
            ("/target-same", "Bearer colab-secret-token"),
            ("/target-cross", None),
        ]
    finally:
        server_a.shutdown()
        server_b.shutdown()
        server_a.server_close()
        server_b.server_close()


def test_log_run_github_overwrite_retries_with_sha_on_409_and_422() -> None:
    for conflict_code in (422, 409):
        calls: list[tuple[str, str, dict[str, object] | None]] = []

        def fake_http(
            method: str, url: str, headers: dict[str, str], body: bytes | None
        ) -> tuple[int, bytes]:
            parsed_body = json.loads(body.decode("utf-8")) if body else None
            calls.append((method, url, parsed_body))
            if method == "PUT" and len(calls) == 1:
                assert parsed_body is not None and "sha" not in parsed_body
                return conflict_code, b'{"message":"sha required"}'
            if method == "GET":
                return 200, json.dumps({"sha": "existing-blob-sha"}).encode("utf-8")
            if method == "PUT":
                assert parsed_body is not None and parsed_body.get("sha") == "existing-blob-sha"
                return 200, b'{"content":{"sha":"updated-sha"}}'
            raise AssertionError(f"Unexpected call: {method} {url}")

        res = log_run(
            project="Recipe App",
            run_id="overwrite-run",
            metrics={"acc": 0.99},
            github_repo="octo/agy-handoff-hub",
            github_token="ghp_" + "TestTokenForUnitTestsOnly",
            authenticate_colab=False,
            http_opener=fake_http,
        )
        assert res["github_url"].startswith("https://github.com/octo/agy-handoff-hub/blob/main/projects/recipe-app/runs/")
        assert [c[0] for c in calls] == ["PUT", "GET", "PUT"]
        assert calls[1][1].endswith("?ref=main")

