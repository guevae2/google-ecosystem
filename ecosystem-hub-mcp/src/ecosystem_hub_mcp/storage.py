"""Storage backends strictly scoped to Obsidian _Handoff/ (with old/ archiving)."""

from __future__ import annotations

from datetime import datetime
import json
import os
import tempfile
from typing import Any, Protocol

from .linter import (
    LintError,
    resolve_timezone,
    slugify_segment,
    validate_filename,
    validate_inbox_filename,
    validate_run_filename,
    validate_tag,
)


class StorageBackend(Protocol):
    """Contract for scoped _Handoff/, _Inbox/, _Snapshots/, and _Runs/ storage."""

    backend_name: str

    def list_notes(self, tag: str | None = None) -> list[str]:
        ...

    def read_note(self, filename: str) -> str:
        ...

    def save_note(self, filename: str, content: str) -> str:
        ...

    def archive_note(self, filename: str) -> str:
        ...

    def list_inbox_plans(self, project_slug: str | None = None) -> list[str]:
        ...

    def read_inbox_plan(self, filename: str) -> str:
        ...

    def save_inbox_plan(self, filename: str, content: str) -> str:
        ...

    def archive_inbox_plan(self, filename: str) -> str:
        ...

    def list_snapshots(self) -> list[str]:
        ...

    def read_snapshot(self, project_slug: str) -> str | None:
        ...

    def save_snapshot(self, project_slug: str, content: str) -> dict[str, str | None]:
        ...

    def list_run_projects(self) -> list[str]:
        ...

    def list_runs(self, project_slug: str, limit: int = 10) -> list[dict[str, Any]]:
        ...

    def count_runs(self, project_slug: str) -> int:
        ...

    def save_run_card(self, project_slug: str, filename: str, json_content: str) -> str:
        ...


def _atomic_write_text(dest_path: str, content: str, prefix: str = ".handoff-") -> None:
    """Atomically write UTF-8 text via a temporary sibling file and os.replace()."""
    dest_dir = os.path.dirname(dest_path)
    os.makedirs(dest_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=dest_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp_path, dest_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise


def _contained_path(root_dir: str, basename: str, label: str) -> str:
    """Resolve `basename` inside `root_dir` and reject any symlink or directory escape."""
    real_root = os.path.realpath(root_dir)
    candidate = os.path.realpath(os.path.join(real_root, basename))
    if os.path.dirname(candidate) != real_root:
        raise LintError(f"Path escapes the {label} directory.")
    return candidate


def _clean_prefix(value: str, label: str) -> str:
    cleaned = value.strip("/")
    if not cleaned or ".." in cleaned or "/" in cleaned:
        raise ValueError(f"{label} must be a single non-empty relative folder name.")
    return cleaned


def _archive_name(filename: str, exists_fn) -> str:
    """Choose a non-colliding filename inside old/ so archived notes are never overwritten."""
    if not exists_fn(filename):
        return filename
    stem, ext = os.path.splitext(filename)
    stamp = datetime.now(resolve_timezone()).strftime("%Y%m%d-%H%M%S")
    candidate = f"{stem} ({stamp}){ext}"
    counter = 1
    while exists_fn(candidate):
        candidate = f"{stem} ({stamp}-{counter}){ext}"
        counter += 1
    return candidate


class LocalFilesystemBackend:
    """Stores notes directly in a local `_Handoff/` folder with realpath containment."""

    backend_name = "local"

    def __init__(self, root_dir: str, *, create_dirs: bool = True) -> None:
        self.root_dir = os.path.realpath(root_dir)
        self.old_dir = os.path.join(self.root_dir, "old")
        self.inbox_dir = os.path.join(self.root_dir, "_Inbox")
        self.inbox_old_dir = os.path.join(self.inbox_dir, "old")
        self.snapshots_dir = os.path.join(self.root_dir, "_Snapshots")
        self.snapshots_old_dir = os.path.join(self.snapshots_dir, "old")
        self.runs_dir = os.path.join(self.root_dir, "_Runs")
        if create_dirs:
            os.makedirs(self.old_dir, exist_ok=True)

    def _safe_path(self, filename: str) -> str:
        valid_name = validate_filename(filename)
        return _contained_path(self.root_dir, valid_name, "_Handoff/")

    def list_notes(self, tag: str | None = None) -> list[str]:
        valid_tag = validate_tag(tag)
        if not os.path.isdir(self.root_dir):
            return []
        notes: list[str] = []
        for entry in sorted(os.listdir(self.root_dir)):
            full = os.path.join(self.root_dir, entry)
            if not os.path.isfile(full) or not entry.endswith(".md"):
                continue
            if valid_tag and not entry.startswith(f"{valid_tag} "):
                continue
            notes.append(entry)
        return notes

    def read_note(self, filename: str) -> str:
        path = self._safe_path(filename)
        if not os.path.isfile(path):
            raise FileNotFoundError(f"Handoff note not found: {filename}")
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    def save_note(self, filename: str, content: str) -> str:
        path = self._safe_path(filename)
        _atomic_write_text(path, content, prefix=".handoff-")
        return os.path.basename(path)

    def archive_note(self, filename: str) -> str:
        src = self._safe_path(filename)
        if not os.path.isfile(src):
            raise FileNotFoundError(f"Handoff note not found: {filename}")
        os.makedirs(self.old_dir, exist_ok=True)
        dest_name = _archive_name(
            os.path.basename(src),
            lambda name: os.path.exists(os.path.join(self.old_dir, name)),
        )
        dest = _contained_path(self.old_dir, dest_name, "_Handoff/old/")
        os.replace(src, dest)
        return f"old/{dest_name}"

    # --- v2 _Inbox/ methods ---

    def _safe_inbox_path(self, filename: str) -> str:
        validate_inbox_filename(filename)
        return _contained_path(self.inbox_dir, filename, "_Inbox/")

    def list_inbox_plans(self, project_slug: str | None = None) -> list[str]:
        clean_slug = slugify_segment(project_slug, "project") if project_slug is not None else None
        if not os.path.isdir(self.inbox_dir):
            return []
        plans: list[str] = []
        for entry in sorted(os.listdir(self.inbox_dir)):
            full = os.path.join(self.inbox_dir, entry)
            if not os.path.isfile(full) or not entry.endswith(".md"):
                continue
            if clean_slug and not entry.startswith(f"{clean_slug}__"):
                continue
            plans.append(entry)
        return plans

    def read_inbox_plan(self, filename: str) -> str:
        path = self._safe_inbox_path(filename)
        if not os.path.isfile(path):
            raise FileNotFoundError(f"Inbox plan not found: {filename}")
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    def save_inbox_plan(self, filename: str, content: str) -> str:
        path = self._safe_inbox_path(filename)
        _atomic_write_text(path, content, prefix=".inbox-")
        return os.path.basename(path)

    def archive_inbox_plan(self, filename: str) -> str:
        src = self._safe_inbox_path(filename)
        if not os.path.isfile(src):
            raise FileNotFoundError(f"Inbox plan not found: {filename}")
        os.makedirs(self.inbox_old_dir, exist_ok=True)
        dest_name = _archive_name(
            os.path.basename(src),
            lambda name: os.path.exists(os.path.join(self.inbox_old_dir, name)),
        )
        dest = _contained_path(self.inbox_old_dir, dest_name, "_Inbox/old/")
        os.replace(src, dest)
        return f"old/{dest_name}"

    # --- v2 _Snapshots/ methods ---

    def list_snapshots(self) -> list[str]:
        if not os.path.isdir(self.snapshots_dir):
            return []
        slugs: list[str] = []
        for entry in sorted(os.listdir(self.snapshots_dir)):
            full = os.path.join(self.snapshots_dir, entry)
            if not os.path.isfile(full) or not entry.endswith(".md"):
                continue
            slugs.append(entry[:-3])
        return slugs

    def read_snapshot(self, project_slug: str) -> str | None:
        clean_slug = slugify_segment(project_slug, "project")
        path = _contained_path(self.snapshots_dir, f"{clean_slug}.md", "_Snapshots/")
        if not os.path.isfile(path):
            return None
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    def save_snapshot(self, project_slug: str, content: str) -> dict[str, str | None]:
        clean_slug = slugify_segment(project_slug, "project")
        filename = f"{clean_slug}.md"
        path = _contained_path(self.snapshots_dir, filename, "_Snapshots/")
        archived_previous: str | None = None
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as fh:
                old_text = fh.read()
            os.makedirs(self.snapshots_old_dir, exist_ok=True)
            dest_name = _archive_name(
                filename,
                lambda name: os.path.exists(os.path.join(self.snapshots_old_dir, name)),
            )
            dest = _contained_path(self.snapshots_old_dir, dest_name, "_Snapshots/old/")
            _atomic_write_text(dest, old_text, prefix=".snapshot-old-")
            archived_previous = f"old/{dest_name}"
        _atomic_write_text(path, content, prefix=".snapshot-")
        return {"saved": filename, "archived_previous": archived_previous}

    # --- v2 _Runs/ methods ---

    def _safe_run_dir(self, project_slug: str) -> str:
        clean_slug = slugify_segment(project_slug, "project")
        return _contained_path(self.runs_dir, clean_slug, "_Runs/")

    def list_run_projects(self) -> list[str]:
        if not os.path.isdir(self.runs_dir):
            return []
        projects: list[str] = []
        for entry in sorted(os.listdir(self.runs_dir)):
            sub = os.path.join(self.runs_dir, entry)
            if not os.path.isdir(sub):
                continue
            if any(f.endswith(".json") and os.path.isfile(os.path.join(sub, f)) for f in os.listdir(sub)):
                projects.append(entry)
        return projects

    def count_runs(self, project_slug: str) -> int:
        run_dir = self._safe_run_dir(project_slug)
        if not os.path.isdir(run_dir):
            return 0
        return sum(
            1
            for entry in os.listdir(run_dir)
            if entry.endswith(".json") and os.path.isfile(os.path.join(run_dir, entry))
        )

    def list_runs(self, project_slug: str, limit: int = 10) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        run_dir = self._safe_run_dir(project_slug)
        if not os.path.isdir(run_dir):
            return []
        names = sorted(
            (e for e in os.listdir(run_dir) if e.endswith(".json") and os.path.isfile(os.path.join(run_dir, e))),
            reverse=True,
        )
        cards: list[dict[str, Any]] = []
        for name in names:
            if len(cards) >= limit:
                break
            path = _contained_path(run_dir, name, "_Runs/<project>/")
            try:
                with open(path, encoding="utf-8") as fh:
                    parsed = json.load(fh)
                if isinstance(parsed, dict):
                    cards.append(parsed)
            except (OSError, json.JSONDecodeError):
                continue
        return cards

    def save_run_card(self, project_slug: str, filename: str, json_content: str) -> str:
        run_dir = self._safe_run_dir(project_slug)
        valid_name = validate_run_filename(filename)
        path = _contained_path(run_dir, valid_name, "_Runs/<project>/")
        _atomic_write_text(path, json_content, prefix=".run-")
        return f"{slugify_segment(project_slug, 'project')}/{valid_name}"


class GCSBackend:
    """Stores notes in GCS under `<prefix>/`, `_Inbox/`, `_Snapshots/`, and `_Runs/`."""

    backend_name = "gcs"

    def __init__(
        self,
        bucket_name: str,
        prefix: str = "_Handoff",
        client=None,
        *,
        inbox_prefix: str = "_Inbox",
        snapshots_prefix: str = "_Snapshots",
        runs_prefix: str = "_Runs",
    ) -> None:
        from google.cloud import storage

        self.prefix = _clean_prefix(prefix, "GCS prefix")
        self.inbox_prefix = _clean_prefix(inbox_prefix, "GCS inbox prefix")
        self.snapshots_prefix = _clean_prefix(snapshots_prefix, "GCS snapshots prefix")
        self.runs_prefix = _clean_prefix(runs_prefix, "GCS runs prefix")
        self._client = client or storage.Client()
        self._bucket = self._client.bucket(bucket_name)

    def _blob_name(self, filename: str) -> str:
        valid_name = validate_filename(filename)
        return f"{self.prefix}/{valid_name}"

    def _old_blob_name(self, filename: str) -> str:
        return f"{self.prefix}/old/{filename}"

    def _archive_gcs_blob(self, prefix: str, valid_name: str) -> str:
        src_blob = self._bucket.blob(f"{prefix}/{valid_name}")
        if not src_blob.exists():
            raise FileNotFoundError(f"Note not found in {prefix}/: {valid_name}")
        dest_name = _archive_name(
            valid_name,
            lambda name: self._bucket.blob(f"{prefix}/old/{name}").exists(),
        )
        dest_blob_path = f"{prefix}/old/{dest_name}"
        self._bucket.copy_blob(src_blob, self._bucket, dest_blob_path)
        src_blob.delete()
        return f"old/{dest_name}"

    def list_notes(self, tag: str | None = None) -> list[str]:
        valid_tag = validate_tag(tag)
        base_prefix = f"{self.prefix}/"
        notes: list[str] = []
        for blob in self._client.list_blobs(self._bucket, prefix=base_prefix, delimiter="/"):
            name = blob.name[len(base_prefix) :]
            if not name or "/" in name or not name.endswith(".md"):
                continue
            if valid_tag and not name.startswith(f"{valid_tag} "):
                continue
            notes.append(name)
        return sorted(notes)

    def read_note(self, filename: str) -> str:
        blob = self._bucket.blob(self._blob_name(filename))
        if not blob.exists():
            raise FileNotFoundError(f"Handoff note not found: {filename}")
        return blob.download_as_text(encoding="utf-8")

    def save_note(self, filename: str, content: str) -> str:
        valid_name = validate_filename(filename)
        blob = self._bucket.blob(f"{self.prefix}/{valid_name}")
        blob.upload_from_string(content, content_type="text/markdown; charset=utf-8")
        return valid_name

    def archive_note(self, filename: str) -> str:
        valid_name = validate_filename(filename)
        try:
            return self._archive_gcs_blob(self.prefix, valid_name)
        except FileNotFoundError as exc:
            raise FileNotFoundError(f"Handoff note not found: {filename}") from exc

    # --- v2 _Inbox/ methods ---

    def list_inbox_plans(self, project_slug: str | None = None) -> list[str]:
        clean_slug = slugify_segment(project_slug, "project") if project_slug is not None else None
        base_prefix = f"{self.inbox_prefix}/"
        plans: list[str] = []
        for blob in self._client.list_blobs(self._bucket, prefix=base_prefix, delimiter="/"):
            name = blob.name[len(base_prefix) :]
            if not name or "/" in name or not name.endswith(".md"):
                continue
            if clean_slug and not name.startswith(f"{clean_slug}__"):
                continue
            plans.append(name)
        return sorted(plans)

    def read_inbox_plan(self, filename: str) -> str:
        validate_inbox_filename(filename)
        blob = self._bucket.blob(f"{self.inbox_prefix}/{filename}")
        if not blob.exists():
            raise FileNotFoundError(f"Inbox plan not found: {filename}")
        return blob.download_as_text(encoding="utf-8")

    def save_inbox_plan(self, filename: str, content: str) -> str:
        validate_inbox_filename(filename)
        blob = self._bucket.blob(f"{self.inbox_prefix}/{filename}")
        blob.upload_from_string(content, content_type="text/markdown; charset=utf-8")
        return filename

    def archive_inbox_plan(self, filename: str) -> str:
        validate_inbox_filename(filename)
        try:
            return self._archive_gcs_blob(self.inbox_prefix, filename)
        except FileNotFoundError as exc:
            raise FileNotFoundError(f"Inbox plan not found: {filename}") from exc

    # --- v2 _Snapshots/ methods ---

    def list_snapshots(self) -> list[str]:
        base_prefix = f"{self.snapshots_prefix}/"
        slugs: list[str] = []
        for blob in self._client.list_blobs(self._bucket, prefix=base_prefix, delimiter="/"):
            name = blob.name[len(base_prefix) :]
            if not name or "/" in name or not name.endswith(".md"):
                continue
            slugs.append(name[:-3])
        return sorted(slugs)

    def read_snapshot(self, project_slug: str) -> str | None:
        clean_slug = slugify_segment(project_slug, "project")
        blob = self._bucket.blob(f"{self.snapshots_prefix}/{clean_slug}.md")
        if not blob.exists():
            return None
        return blob.download_as_text(encoding="utf-8")

    def save_snapshot(self, project_slug: str, content: str) -> dict[str, str | None]:
        clean_slug = slugify_segment(project_slug, "project")
        filename = f"{clean_slug}.md"
        blob = self._bucket.blob(f"{self.snapshots_prefix}/{filename}")
        archived_previous: str | None = None
        if blob.exists():
            dest_name = _archive_name(
                filename,
                lambda name: self._bucket.blob(f"{self.snapshots_prefix}/old/{name}").exists(),
            )
            dest_blob_path = f"{self.snapshots_prefix}/old/{dest_name}"
            self._bucket.copy_blob(blob, self._bucket, dest_blob_path)
            archived_previous = f"old/{dest_name}"
        blob.upload_from_string(content, content_type="text/markdown; charset=utf-8")
        return {"saved": filename, "archived_previous": archived_previous}

    # --- v2 _Runs/ methods ---

    def list_run_projects(self) -> list[str]:
        base_prefix = f"{self.runs_prefix}/"
        projects: set[str] = set()
        for blob in self._client.list_blobs(self._bucket, prefix=base_prefix):
            rest = blob.name[len(base_prefix) :]
            if "/" not in rest or not rest.endswith(".json"):
                continue
            proj_slug, rel_file = rest.split("/", 1)
            if proj_slug and proj_slug != "old" and "/" not in rel_file:
                projects.add(proj_slug)
        return sorted(projects)

    def _list_run_blob_names(self, project_slug: str) -> list[str]:
        clean_slug = slugify_segment(project_slug, "project")
        base_prefix = f"{self.runs_prefix}/{clean_slug}/"
        names: list[str] = []
        for blob in self._client.list_blobs(self._bucket, prefix=base_prefix, delimiter="/"):
            name = blob.name[len(base_prefix) :]
            if name and "/" not in name and name.endswith(".json"):
                names.append(blob.name)
        return sorted(names, reverse=True)

    def count_runs(self, project_slug: str) -> int:
        return len(self._list_run_blob_names(project_slug))

    def list_runs(self, project_slug: str, limit: int = 10) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        cards: list[dict[str, Any]] = []
        for blob_name in self._list_run_blob_names(project_slug):
            if len(cards) >= limit:
                break
            try:
                raw = self._bucket.blob(blob_name).download_as_text(encoding="utf-8")
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    cards.append(parsed)
            except (Exception, json.JSONDecodeError):
                continue
        return cards

    def save_run_card(self, project_slug: str, filename: str, json_content: str) -> str:
        clean_slug = slugify_segment(project_slug, "project")
        valid_name = validate_run_filename(filename)
        blob = self._bucket.blob(f"{self.runs_prefix}/{clean_slug}/{valid_name}")
        blob.upload_from_string(json_content, content_type="application/json; charset=utf-8")
        return f"{clean_slug}/{valid_name}"
