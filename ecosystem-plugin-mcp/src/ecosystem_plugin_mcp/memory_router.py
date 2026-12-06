"""v2.1 Cross-Project Memory (`gemini-embedding-2`) + Decision Router (`gemini-decision-1`) + Dual Track B Prompts."""

from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
from typing import Any

import httpx

from ecosystem_hub_mcp.linter import (
    FRONTMATTER_RE,
    MARKDOWN_LINK_TARGET_RE,
    MAX_BYTES,
    MODEL_RE,
    SECRET_PATTERNS,
    parse_frontmatter_fields,
)

from .hook_dispatcher import FORBIDDEN_FILE_PATTERNS
from .poller import _project_handoff_dir
from .state import (
    StateValidationError,
    atomic_write_json,
    utc_iso_now,
    validate_slug,
)

DEFAULT_GEMINI_API_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_EMBEDDING_MODEL = "gemini-embedding-2"
DEFAULT_EMBEDDING_DIM = 768
DEFAULT_DECISION_MODEL = "gemini-decision-1"

MAX_INDEXED_DOCS = 200
MAX_DOC_EXCERPT_CHARS = 1500
MAX_NOTEBOOK_PROMPT_CHARS = 900
DUPLICATE_PROB_THRESHOLD = 0.70
RESEARCH_PROB_THRESHOLD = 0.55

_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "into", "your", "have",
        "will", "what", "when", "where", "which", "about", "after", "before", "should",
        "could", "would", "make", "need", "want", "plan", "project", "note", "file",
    }
)
_WORD_RE = re.compile(r"[a-z0-9][a-z0-9_-]{2,}")
SAFE_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9._-]{3,120}$")


class MemoryRouterError(RuntimeError):
    """Raised when an embedding or decision API call fails."""


def _sanitize_for_prompt(text: str) -> str:
    """Replace banned vendor/model words outside markdown links so generated prompts stay clean."""
    raw = str(text or "")
    out: list[str] = []
    pos = 0
    for match in MARKDOWN_LINK_TARGET_RE.finditer(raw):
        out.append(MODEL_RE.sub("the planner", raw[pos : match.start()]))
        out.append(match.group(0))
        pos = match.end()
    out.append(MODEL_RE.sub("the planner", raw[pos:]))
    return "".join(out)


def _contains_secret(text: str) -> bool:
    return any(pat.search(text) for _, pat in SECRET_PATTERNS)


def _is_forbidden_source_path(path: Path) -> bool:
    s = str(path)
    return any(pat.search(s) for pat in FORBIDDEN_FILE_PATTERNS)


def _l2_normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 0.0:
        return vec
    return [round(v / norm, 6) for v in vec]


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    return float(sum(x * y for x, y in zip(a, b)))


def _tokenize(text: str) -> set[str]:
    return {
        tok
        for tok in _WORD_RE.findall(str(text or "").lower())
        if tok not in _STOPWORDS
    }


class GeminiEmbeddingClient:
    """Embed text via `gemini-embedding-2` (default, no `taskType`), `gemini-embedding-001`, or OpenAI-compatible."""

    def __init__(
        self,
        *,
        provider: str = "gemini",
        model: str = DEFAULT_EMBEDDING_MODEL,
        output_dimensionality: int = DEFAULT_EMBEDDING_DIM,
        api_key: str = "",
        base_url: str = DEFAULT_GEMINI_API_BASE_URL,
        openai_endpoint: str = "",
        http_client: httpx.Client | None = None,
        timeout_seconds: float = 20.0,
    ) -> None:
        self.provider = provider
        self.model = str(model or DEFAULT_EMBEDDING_MODEL).strip()
        if not SAFE_MODEL_ID_RE.fullmatch(self.model) or ".." in self.model:
            raise StateValidationError(f"Invalid embedding model identifier: '{self.model}'.")
        self.output_dimensionality = max(128, min(3072, int(output_dimensionality or DEFAULT_EMBEDDING_DIM)))
        self.api_key = str(api_key or "").strip()
        self.base_url = base_url.rstrip("/")
        self.openai_endpoint = openai_endpoint.rstrip("/")
        self._http = http_client
        self._timeout = float(timeout_seconds)

    def embed_text(self, text: str, *, is_query: bool = False) -> list[float]:
        clean = str(text or "").strip()
        if not clean:
            raise MemoryRouterError("Cannot embed empty text.")

        if self.provider == "gemini":
            if not self.api_key:
                raise MemoryRouterError("Missing API key for Gemini embedding model.")
            url = f"{self.base_url}/models/{self.model}:embedContent"
            headers = {
                "Content-Type": "application/json",
                "x-goog-api-key": self.api_key,
            }
            body: dict[str, Any] = {
                "model": f"models/{self.model}",
                "content": {"parts": [{"text": clean[:4000]}]},
                "outputDimensionality": self.output_dimensionality,
            }
            # Critical API rule: gemini-embedding-2 does NOT accept taskType; only legacy 001 uses it.
            if self.model == "gemini-embedding-001":
                body["taskType"] = "RETRIEVAL_QUERY" if is_query else "RETRIEVAL_DOCUMENT"
            data = self._post(url, headers=headers, json_body=body)
            emb = data.get("embedding") if isinstance(data, dict) else None
            values = emb.get("values") if isinstance(emb, dict) else None
            if not isinstance(values, list) or not values:
                raise MemoryRouterError("Gemini embedContent returned empty embedding values.")
            return _l2_normalize([float(x) for x in values])

        if self.provider == "openai_compatible":
            if not self.openai_endpoint:
                raise MemoryRouterError("embedding_endpoint must be set for openai_compatible embeddings.")
            url = (
                self.openai_endpoint
                if self.openai_endpoint.endswith("/embeddings")
                else f"{self.openai_endpoint}/embeddings"
            )
            headers = {"Content-Type": "application/json"}
            if self.api_key:
                headers["Authorization"] = f"Bearer {self.api_key}"
            body = {"model": self.model, "input": clean[:4000]}
            data = self._post(url, headers=headers, json_body=body)
            items = data.get("data") if isinstance(data, dict) else None
            first = items[0] if isinstance(items, list) and items else None
            values = first.get("embedding") if isinstance(first, dict) else None
            if not isinstance(values, list) or not values:
                raise MemoryRouterError("OpenAI-compatible embeddings endpoint returned empty vector.")
            return _l2_normalize([float(x) for x in values[: self.output_dimensionality]])

        raise StateValidationError(f"Unsupported embedding provider '{self.provider}'.")

    def _post(self, url: str, *, headers: dict[str, str], json_body: dict[str, Any]) -> dict[str, Any]:
        if self._http is not None:
            resp = self._http.post(url, headers=headers, json=json_body, timeout=self._timeout)
        else:
            with httpx.Client(timeout=self._timeout) as client:
                resp = client.post(url, headers=headers, json=json_body)
        if resp.status_code >= 400:
            raise MemoryRouterError(f"Embedding API HTTP {resp.status_code}: {resp.text[:240]}")
        try:
            parsed = resp.json()
        except ValueError as exc:
            raise MemoryRouterError(f"Embedding API returned non-JSON response: {exc}") from exc
        if not isinstance(parsed, dict):
            raise MemoryRouterError("Embedding API returned unexpected JSON payload.")
        return parsed


class GeminiDecisionClient:
    """Thin client for `POST /v1beta/decisions` (`gemini-decision-1`, 0 output tokens)."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str = DEFAULT_DECISION_MODEL,
        base_url: str = DEFAULT_GEMINI_API_BASE_URL,
        http_client: httpx.Client | None = None,
        timeout_seconds: float = 15.0,
    ) -> None:
        clean_key = str(api_key or "").strip()
        if not clean_key:
            raise MemoryRouterError("Missing API key for gemini-decision-1.")
        self.api_key = clean_key
        self.model = str(model or DEFAULT_DECISION_MODEL).strip()
        if not SAFE_MODEL_ID_RE.fullmatch(self.model) or ".." in self.model:
            raise StateValidationError(f"Invalid decision model identifier: '{self.model}'.")
        self.base_url = base_url.rstrip("/")
        self._http = http_client
        self._timeout = float(timeout_seconds)

    def evaluate(self, *, shared_input: str, questions: dict[str, dict[str, Any]]) -> dict[str, Any]:
        """Call `/v1beta/decisions` once with typed `choice`, `noul`, and `score` questions."""
        if not questions:
            return {"answers": {}, "usage": {"total_output_tokens": 0}}
        url = f"{self.base_url}/decisions"
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": self.api_key,
        }
        body = {
            "model": self.model,
            "input": str(shared_input or "")[:16000],
            "questions": questions,
        }
        if self._http is not None:
            resp = self._http.post(url, headers=headers, json=body, timeout=self._timeout)
        else:
            with httpx.Client(timeout=self._timeout) as client:
                resp = client.post(url, headers=headers, json=body)
        if resp.status_code >= 400:
            raise MemoryRouterError(f"Decisions API HTTP {resp.status_code}: {resp.text[:240]}")
        try:
            data = resp.json()
        except ValueError as exc:
            raise MemoryRouterError(f"Decisions API returned non-JSON payload: {exc}") from exc
        if not isinstance(data, dict) or not isinstance(data.get("answers"), dict):
            raise MemoryRouterError("Decisions API returned unexpected structure (missing 'answers').")
        return data


def _collect_project_corpus(canonical_projects: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Collect safe, secret-free Markdown documents across all registered projects (no symlinks)."""
    docs: list[dict[str, Any]] = []
    seen_paths: set[str] = set()

    def _ingest_file(path: Path, project_slug: str, kind: str) -> None:
        if len(docs) >= MAX_INDEXED_DOCS:
            return
        try:
            if path.is_symlink() or not path.is_file() or path.suffix.lower() != ".md":
                return
            resolved = path.resolve()
            key = str(resolved)
            if key in seen_paths or _is_forbidden_source_path(resolved):
                return
            stat = resolved.stat()
            if stat.st_size == 0 or stat.st_size > MAX_BYTES:
                return
            text = resolved.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return
        if _contains_secret(text):
            return
        seen_paths.add(key)

        fm = parse_frontmatter_fields(text) if FRONTMATTER_RE.match(text) else {}
        body = FRONTMATTER_RE.sub("", text, count=1).strip()
        title = str(fm.get("title") or "").strip()
        if not title:
            for ln in body.splitlines():
                stripped = ln.strip()
                if stripped.startswith("#"):
                    title = stripped.lstrip("# ").strip()
                    break
        title = title or path.stem
        excerpt = " ".join(body.split())[:MAX_DOC_EXCERPT_CHARS]
        sha = hashlib.sha256(f"{title}\n{excerpt}".encode("utf-8")).hexdigest()[:24]
        docs.append(
            {
                "doc_id": f"{project_slug}:{kind}:{path.name}",
                "project_slug": project_slug,
                "kind": kind,
                "title": title[:140],
                "filename": path.name,
                "path": key,
                "mtime": int(stat.st_mtime),
                "sha256": sha,
                "excerpt": excerpt,
            }
        )

    for slug, entry in canonical_projects.items():
        if len(docs) >= MAX_INDEXED_DOCS:
            break
        tag = str(entry.get("tag") or "").upper()
        # 1. Local handoff dir + old/ archive (matching project tag/slug when shared _Handoff/)
        hdir = _project_handoff_dir(entry)
        if hdir is not None and hdir.is_dir():
            for sub_kind, folder in (("plan", hdir), ("archived_plan", hdir / "old")):
                if not folder.is_dir():
                    continue
                try:
                    entries = sorted(
                        folder.iterdir(),
                        key=lambda p: p.stat().st_mtime if p.is_file() and not p.is_symlink() else 0.0,
                        reverse=True,
                    )
                except OSError:
                    continue
                for p in entries[:30]:
                    if p.is_symlink() or not p.is_file() or p.suffix.lower() != ".md":
                        continue
                    prefix = p.name.split(" ", 1)[0].upper() if " " in p.name else ""
                    if entry.get("obsidian_enabled") and tag and prefix and prefix != tag:
                        continue
                    _ingest_file(p, slug, sub_kind)

        # 2. Obsidian project folder notes (Record, lessons, guides) — strictly contained within vault root
        vault_raw = str(entry.get("vault") or "").strip()
        folder_raw = str(entry.get("folder") or "").strip()
        if entry.get("obsidian_enabled") and vault_raw and folder_raw:
            resolved_vault = Path(vault_raw).expanduser().resolve()
            proj_folder = Path(vault_raw).expanduser() / folder_raw
            if proj_folder.is_dir() and not proj_folder.is_symlink():
                resolved_proj = proj_folder.resolve()
                if resolved_proj.is_relative_to(resolved_vault):
                    try:
                        for p in sorted(resolved_proj.iterdir(), key=lambda x: x.name):
                            if p.is_file() and p.suffix.lower() == ".md":
                                _ingest_file(p, slug, "vault_note")
                    except OSError:
                        pass

        # 3. Repo AGENTS.md and README.md
        repo_raw = str(entry.get("repo") or "").strip()
        if repo_raw:
            repo_dir = Path(repo_raw).expanduser()
            for name in ("AGENTS.md", "README.md"):
                _ingest_file(repo_dir / name, slug, "repo_doc")

    return docs


class MemoryIndexStore:
    """Atomic `0600` local cross-project memory index (`memory-index.json`)."""

    def __init__(self, state_dir: Path) -> None:
        self.path = Path(state_dir) / "memory-index.json"

    def load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {"version": 1, "model": "", "dim": 0, "indexed_at": None, "docs": []}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"version": 1, "model": "", "dim": 0, "indexed_at": None, "docs": []}
        if not isinstance(raw, dict) or not isinstance(raw.get("docs"), list):
            return {"version": 1, "model": "", "dim": 0, "indexed_at": None, "docs": []}
        return raw

    def stats(self) -> dict[str, Any]:
        data = self.load()
        docs = data.get("docs") or []
        with_vecs = sum(1 for d in docs if isinstance(d, dict) and isinstance(d.get("vector"), list) and d["vector"])
        return {
            "indexed_docs": len(docs),
            "embedded_docs": with_vecs,
            "model": str(data.get("model") or ""),
            "dim": int(data.get("dim") or 0),
            "indexed_at": data.get("indexed_at"),
        }

    def reindex(
        self,
        canonical_projects: dict[str, dict[str, Any]],
        memory_cfg: dict[str, Any],
        *,
        embedding_client: GeminiEmbeddingClient | None = None,
    ) -> dict[str, Any]:
        """Incrementally index safe Markdown notes across all projects (reusing unchanged vectors)."""
        existing = self.load()
        existing_model = str(existing.get("model") or "")
        existing_dim = int(existing.get("dim") or 0)
        target_model = str(memory_cfg.get("embedding_model") or DEFAULT_EMBEDDING_MODEL)
        target_dim = int(memory_cfg.get("embedding_dim") or DEFAULT_EMBEDDING_DIM)

        # Reuse cached vectors only when model + dim + sha256 match
        cache_by_path: dict[str, dict[str, Any]] = {}
        if existing_model == target_model and existing_dim == target_dim:
            for item in existing.get("docs", []):
                if isinstance(item, dict) and item.get("path") and item.get("sha256"):
                    cache_by_path[str(item["path"])] = item

        client = embedding_client
        if client is None and memory_cfg.get("mode") in {"embedding_only", "decision_and_embedding"}:
            cred_env = str(memory_cfg.get("credential_env") or "").strip()
            api_key = os.environ.get(cred_env, "").strip() if cred_env else ""
            provider = str(memory_cfg.get("embedding_provider") or "gemini")
            if (provider == "gemini" and api_key) or (
                provider == "openai_compatible" and str(memory_cfg.get("embedding_endpoint") or "").strip()
            ):
                client = GeminiEmbeddingClient(
                    provider=provider,
                    model=target_model,
                    output_dimensionality=target_dim,
                    api_key=api_key,
                    openai_endpoint=str(memory_cfg.get("embedding_endpoint") or ""),
                )

        corpus = _collect_project_corpus(canonical_projects)
        embedded_new = 0
        reused = 0
        embed_errors = 0
        out_docs: list[dict[str, Any]] = []

        for doc in corpus:
            cached = cache_by_path.get(doc["path"])
            if cached and cached.get("sha256") == doc["sha256"] and isinstance(cached.get("vector"), list):
                doc["vector"] = cached["vector"]
                reused += 1
            elif client is not None:
                try:
                    vec = client.embed_text(f"{doc['project_slug']} | {doc['title']}\n{doc['excerpt']}", is_query=False)
                    doc["vector"] = vec
                    embedded_new += 1
                except MemoryRouterError:
                    doc["vector"] = []
                    embed_errors += 1
            else:
                doc["vector"] = []
            out_docs.append(doc)

        payload = {
            "version": 1,
            "model": target_model if client is not None else existing_model,
            "dim": target_dim if client is not None else existing_dim,
            "indexed_at": utc_iso_now(),
            "docs": out_docs,
        }
        atomic_write_json(self.path, payload)
        return {
            "indexed_docs": len(out_docs),
            "embedded_new": embedded_new,
            "reused_vectors": reused,
            "embed_errors": embed_errors,
            "used_embedding_model": client is not None,
            "model": payload["model"],
            "dim": payload["dim"],
            "indexed_at": payload["indexed_at"],
        }

    def search(
        self,
        query: str,
        canonical_projects: dict[str, dict[str, Any]],
        memory_cfg: dict[str, Any],
        *,
        top_k: int = 3,
        embedding_client: GeminiEmbeddingClient | None = None,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Return top-K relevant cross-project notes via cosine similarity (or 0-token lexical fallback)."""
        clean_q = " ".join(str(query or "").split())
        if not clean_q:
            return [], False

        stored = self.load()
        docs = stored.get("docs") or []
        if not docs:
            docs = _collect_project_corpus(canonical_projects)
        if not docs:
            return [], False

        used_embeddings = False
        query_vec: list[float] | None = None
        has_vectors = any(isinstance(d, dict) and isinstance(d.get("vector"), list) and d["vector"] for d in docs)

        if has_vectors and memory_cfg.get("mode") in {"embedding_only", "decision_and_embedding"}:
            client = embedding_client
            if client is None:
                cred_env = str(memory_cfg.get("credential_env") or "").strip()
                api_key = os.environ.get(cred_env, "").strip() if cred_env else ""
                provider = str(memory_cfg.get("embedding_provider") or "gemini")
                if (provider == "gemini" and api_key) or (
                    provider == "openai_compatible" and str(memory_cfg.get("embedding_endpoint") or "").strip()
                ):
                    client = GeminiEmbeddingClient(
                        provider=provider,
                        model=str(memory_cfg.get("embedding_model") or DEFAULT_EMBEDDING_MODEL),
                        output_dimensionality=int(memory_cfg.get("embedding_dim") or DEFAULT_EMBEDDING_DIM),
                        api_key=api_key,
                        openai_endpoint=str(memory_cfg.get("embedding_endpoint") or ""),
                    )
            if client is not None:
                try:
                    query_vec = client.embed_text(clean_q, is_query=True)
                    used_embeddings = True
                except MemoryRouterError:
                    query_vec = None

        q_tokens = _tokenize(clean_q)
        scored: list[tuple[float, dict[str, Any]]] = []
        for doc in docs:
            if not isinstance(doc, dict):
                continue
            score = 0.0
            vec = doc.get("vector")
            if query_vec is not None and isinstance(vec, list) and len(vec) == len(query_vec):
                score = _cosine_similarity(query_vec, vec)
            else:
                d_tokens = _tokenize(f"{doc.get('project_slug', '')} {doc.get('title', '')} {doc.get('excerpt', '')}")
                if q_tokens and d_tokens:
                    overlap = len(q_tokens & d_tokens)
                    if overlap > 0:
                        score = overlap / math.sqrt(len(q_tokens) * max(len(d_tokens), 1))
            min_thresh = 0.25 if used_embeddings else 0.08
            if score >= min_thresh:
                scored.append((score, doc))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        hits: list[dict[str, Any]] = []
        for sc, doc in scored[: max(1, int(top_k))]:
            hits.append(
                {
                    "project_slug": str(doc.get("project_slug") or ""),
                    "kind": str(doc.get("kind") or "note"),
                    "title": _sanitize_for_prompt(str(doc.get("title") or doc.get("filename") or "")),
                    "filename": str(doc.get("filename") or ""),
                    "path": str(doc.get("path") or ""),
                    "score": round(float(sc), 3),
                    "snippet": _sanitize_for_prompt(str(doc.get("excerpt") or "")[:200]),
                }
            )
        return hits, used_embeddings


def _deterministic_pick_slug(
    goal: str,
    canonical_projects: dict[str, dict[str, Any]],
    memory_hits: list[dict[str, Any]],
) -> str:
    lowered = goal.lower()
    for slug, entry in canonical_projects.items():
        if slug.lower() in lowered:
            return slug
        proj = str(entry.get("project") or "").lower()
        if proj and proj in lowered:
            return slug
        tag = str(entry.get("tag") or "").lower()
        if tag and re.search(rf"\b{re.escape(tag)}\b", lowered):
            return slug
    if memory_hits and memory_hits[0].get("project_slug") in canonical_projects:
        return str(memory_hits[0]["project_slug"])
    return next(iter(canonical_projects), "")


def _run_decision_router(
    *,
    goal: str,
    explicit_slug: str,
    canonical_projects: dict[str, dict[str, Any]],
    memory_hits: list[dict[str, Any]],
    memory_cfg: dict[str, Any],
    decision_client: GeminiDecisionClient | None = None,
) -> dict[str, Any]:
    """Evaluate routing, duplicate, research-need, and risk in one `gemini-decision-1` forward pass."""
    fallback_slug = explicit_slug if explicit_slug in canonical_projects else _deterministic_pick_slug(
        goal, canonical_projects, memory_hits
    )
    fallback = {
        "used_decision_model": False,
        "suggested_slug": fallback_slug,
        "project_confidence": 1.0 if explicit_slug else 0.0,
        "is_duplicate": False,
        "duplicate_prob": 0.0,
        "needs_research": True,
        "research_prob": 0.0,
        "risk_score": 2,
        "recommended_route": "track_b_research",
    }

    if memory_cfg.get("mode") != "decision_and_embedding":
        return fallback

    client = decision_client
    if client is None:
        cred_env = str(memory_cfg.get("credential_env") or "GEMINI_API_KEY").strip()
        api_key = os.environ.get(cred_env, "").strip() if cred_env else ""
        if not api_key:
            return fallback
        client = GeminiDecisionClient(
            api_key=api_key,
            model=str(memory_cfg.get("decision_model") or DEFAULT_DECISION_MODEL),
        )

    hits_block = "\n".join(
        f"- [{h['project_slug']}] {h['title']} ({h['kind']}): {h['snippet']}"
        for h in memory_hits[:3]
    )
    shared_input = (
        f"Developer Goal:\n{goal}\n\n"
        f"Top Retrieved Past Notes & Plans Across Projects:\n{hits_block or '(none)'}"
    )

    questions: dict[str, dict[str, Any]] = {
        "needs_research": {
            "type": "noul",
            "instructions": (
                "Does this goal involve architectural trade-offs, external APIs, or design uncertainty "
                "that benefits from deep research before coding?"
            ),
        },
        "risk_score": {
            "type": "score",
            "instructions": "Rate the engineering and security risk of this goal.",
            "criteria": [
                "0: Trivial text, copy, or minor CSS polish.",
                "1: Localized UI or helper change with clear tests.",
                "2: Standard multi-file feature with moderate test surface.",
                "3: Cross-module architecture, state migration, or external API integration.",
                "4: High-risk auth, credentials, billing, permissions, or destructive workflow.",
            ],
        },
    }
    if memory_hits:
        questions["is_duplicate"] = {
            "type": "noul",
            "instructions": "Is this goal already substantially covered or solved by one of the retrieved past notes/plans?",
        }
    # Decisions API `choice` requires 2..255 options
    if not explicit_slug and len(canonical_projects) >= 2:
        criteria_map = {
            slug: f"{entry.get('project', slug)} (tag={entry.get('tag', '')}, mode={entry.get('handoff_mode', '')})"
            for slug, entry in list(canonical_projects.items())[:250]
        }
        questions["project"] = {
            "type": "choice",
            "instructions": "Which registered project best matches this developer goal?",
            "criteria": criteria_map,
        }

    try:
        resp = client.evaluate(shared_input=shared_input, questions=questions)
    except MemoryRouterError as exc:
        return {**fallback, "decision_error": str(exc)[:220]}

    answers = resp.get("answers") if isinstance(resp.get("answers"), dict) else {}
    chosen_slug = fallback_slug
    proj_conf = 1.0 if explicit_slug else 0.0
    proj_ans = answers.get("project")
    if not explicit_slug and isinstance(proj_ans, dict):
        cand = str(proj_ans.get("choice") or "").strip()
        if cand in canonical_projects:
            chosen_slug = cand
            proj_conf = round(float(proj_ans.get("confidence") or 0.0), 3)

    dup_ans = answers.get("is_duplicate")
    dup_prob = round(float(dup_ans.get("noul") or 0.0), 3) if isinstance(dup_ans, dict) else 0.0
    is_dup = dup_prob >= DUPLICATE_PROB_THRESHOLD

    res_ans = answers.get("needs_research")
    res_prob = round(float(res_ans.get("noul") or 0.0), 3) if isinstance(res_ans, dict) else 0.6
    needs_res = res_prob >= RESEARCH_PROB_THRESHOLD

    risk_ans = answers.get("risk_score")
    raw_risk = float(risk_ans.get("score") or 2.0) if isinstance(risk_ans, dict) else 2.0
    risk_level = max(1, min(5, int(round(raw_risk)) + 1))

    if is_dup:
        route = "review_existing_plan"
    elif needs_res or risk_level >= 4:
        route = "track_b_research"
    else:
        route = "direct_build"

    return {
        "used_decision_model": True,
        "suggested_slug": chosen_slug,
        "project_confidence": proj_conf,
        "is_duplicate": is_dup,
        "duplicate_prob": dup_prob,
        "needs_research": needs_res,
        "research_prob": res_prob,
        "risk_score": risk_level,
        "recommended_route": route,
    }


def _build_notebook_search_prompt(
    *,
    project_name: str,
    goal: str,
    memory_hits: list[dict[str, Any]],
    risk_score: int,
) -> str:
    """Build a crisp <= 900-char search prompt sized strictly for the NotebookLM / Gemini Notebook search box."""
    clean_goal = _sanitize_for_prompt(" ".join(goal.split()))
    clean_proj = _sanitize_for_prompt(project_name)
    lessons = "; ".join(f"{h['project_slug']}: {h['title']}" for h in memory_hits[:2])
    risk_hint = (
        " Prioritize security, auth, failure modes, and rollback gates."
        if risk_score >= 4
        else " Include architecture trade-offs, edge cases, and a concise verification gate."
    )
    prefix = f"Deep research for {clean_proj}: {clean_goal}."
    suffix = f"{risk_hint} Cite concrete API/schema facts and common pitfalls to avoid."
    middle = f" Relevant prior notes to account for: {lessons}." if lessons else ""
    combined = f"{prefix}{middle}{suffix}"
    if len(combined) > MAX_NOTEBOOK_PROMPT_CHARS:
        # Trim middle/goal cleanly to guarantee <= 900 chars
        avail = MAX_NOTEBOOK_PROMPT_CHARS - len(suffix) - 24
        head = f"Deep research for {clean_proj}: {clean_goal}"[: max(80, avail)].rstrip(" .,;")
        combined = f"{head}.{suffix}"
    return combined[:MAX_NOTEBOOK_PROMPT_CHARS]


def build_smart_track_b_prompts(
    *,
    state_dir: Path,
    canonical_projects: dict[str, dict[str, Any]],
    memory_cfg: dict[str, Any],
    project_slug: str = "",
    goal: str = "",
    embedding_client: GeminiEmbeddingClient | None = None,
    decision_client: GeminiDecisionClient | None = None,
) -> dict[str, Any]:
    """Generate BOTH Track B prompts (Notebook Search <=900 chars + Web App Plan) with cross-project memory & routing."""
    clean_goal = " ".join(str(goal or "").split())
    if not clean_goal:
        raise StateValidationError("Goal description must not be empty.")
    if _contains_secret(clean_goal):
        raise StateValidationError(
            "Refusing secret-like token in goal description before sending to memory/decision models."
        )
    if len(clean_goal) > 2000:
        clean_goal = clean_goal[:2000]
    if not canonical_projects:
        raise StateValidationError("No projects are registered in projects.json.")

    explicit_slug = validate_slug(project_slug) if str(project_slug or "").strip() else ""
    if explicit_slug and explicit_slug not in canonical_projects:
        raise StateValidationError(f"Project '{explicit_slug}' is not registered in projects.json.")

    index_store = MemoryIndexStore(state_dir)
    memory_hits, used_embeddings = index_store.search(
        clean_goal,
        canonical_projects,
        memory_cfg,
        top_k=3,
        embedding_client=embedding_client,
    )

    decision = _run_decision_router(
        goal=clean_goal,
        explicit_slug=explicit_slug,
        canonical_projects=canonical_projects,
        memory_hits=memory_hits,
        memory_cfg=memory_cfg,
        decision_client=decision_client,
    )

    final_slug = explicit_slug or str(decision.get("suggested_slug") or "") or next(iter(canonical_projects))
    entry = canonical_projects[final_slug]
    project_name = str(entry.get("project") or final_slug)
    mode = str(entry.get("handoff_mode") or "1A-github")
    hub_repo = str(entry.get("hub_repo") or "<owner>/agy-handoff-hub")
    notebook_id = str(entry.get("notebook_id") or "").strip()

    notebook_search_prompt = _build_notebook_search_prompt(
        project_name=project_name,
        goal=clean_goal,
        memory_hits=memory_hits,
        risk_score=int(decision.get("risk_score") or 2),
    )

    notebook_note = (
        f"Ground claims in attached notebook `{notebook_id}` sources first."
        if notebook_id
        else "Attach the project's research notebook if additional sources are needed."
    )
    memory_section = ""
    if memory_hits:
        bullet_lines = "\n".join(
            f"   - [{h['project_slug']}] {h['title']} ({h['kind']}): {h['snippet'][:120]}"
            for h in memory_hits[:3]
        )
        memory_section = f"\n2b. Account for these related cross-project notes & past lessons:\n{bullet_lines}\n"

    risk_val = int(decision.get("risk_score") or 2)
    risk_note = (
        " (High-risk goal: include explicit security invariants, rollback steps, and failure-path tests.)"
        if risk_val >= 4
        else ""
    )

    web_prompt = (
        f"Using ecosystem-planner for {project_name} (`{final_slug}`):\n\n"
        f"1. Read `projects/INDEX.md` and `projects/{final_slug}/snapshot.md` from private hub `{hub_repo}` ({mode}). "
        f"{notebook_note}\n"
        f"2. Plan this goal cleanly with Goal, Constraints/Risks, Ordered Steps, and Verification Gate{risk_note}:\n"
        f"   {clean_goal}{memory_section}\n"
        f"3. Save ONLY after I approve marking `status: approved` as "
        f"`projects/{final_slug}/inbox/<title-slug>-YYYYMMDD-HHMM.md` "
        "(zero secrets, zero banned model/vendor names in prose, <= 200 KiB)."
    )

    return {
        "project_slug": final_slug,
        "project": project_name,
        "handoff_mode": mode,
        "hub_repo": hub_repo,
        "notebook_id": notebook_id or None,
        "notebook_search_prompt": notebook_search_prompt,
        "prompt": web_prompt,
        "memory_hits": memory_hits,
        "used_embeddings": used_embeddings,
        "decision": decision,
    }
