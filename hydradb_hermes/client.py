"""Python adapter for query, knowledge ingestion and deletion via the HydraDB TypeScript SDK."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

DEFAULT_BASE_URL = "https://api.hydradb.com"
_SDK_VERSION = "2.1.11"  # the version the install command names

# Every request names this plugin, so the API counts it as plugin traffic and not as the SDK's.
# The version comes from plugin.yaml, because Hermes installs this folder by copying it, without
# package metadata.
_PLUGIN_VERSION = re.search(
    r'^version: *"?([^"\s]+)', Path(__file__).with_name("plugin.yaml").read_text(encoding="utf-8"), re.M
).group(1)
_CLIENT_HEADERS = {"X-HydraDB-Client": f"hydradb-hermes-plugin/{_PLUGIN_VERSION}"}


def _sdk_supported(sdk_version: Any) -> bool:
    """True for 2.1.8, and for 2.1.11 or a later 2.x.

    2.1.9 is refused: it drops the app_knowledge field of an ingest without an error.
    """
    match = re.fullmatch(r"2\.(\d+)\.(\d+)", str(sdk_version))
    return sdk_version == "2.1.8" or (match is not None and (int(match[1]), int(match[2])) >= (1, 11))


class HydraDBError(RuntimeError):
    """Raised when the HydraDB SDK cannot complete a request."""


@dataclass
class HydraChunk:
    """A single recalled chunk, normalised across memory/knowledge results."""

    text: str
    score: float | None = None
    source_title: str = ""
    id: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


class HydraDBClient:
    """Synchronous Python client backed by the HydraDB TypeScript SDK."""

    def __init__(
        self,
        api_key: str,
        tenant_id: str,
        sub_tenant_id: str = "",
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 15.0,
    ) -> None:
        if not api_key:
            raise ValueError("api_key is required")
        if not tenant_id:
            raise ValueError("tenant_id is required")
        self.api_key = api_key
        self.tenant_id = tenant_id
        self.sub_tenant_id = sub_tenant_id
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._node = shutil.which("node")
        if not self._node:
            raise HydraDBError("Node.js 22 or later is required to run the HydraDB TypeScript SDK")
        self._sdk = Path.home() / ".hydradb" / "python-plugins" / "node_modules" / "@hydradb" / "sdk"
        try:
            version = json.loads((self._sdk / "package.json").read_text(encoding="utf-8"))["version"]
        except (OSError, ValueError, KeyError, TypeError):
            version = None
        if not _sdk_supported(version):
            raise HydraDBError(
                'Install the HydraDB TypeScript SDK with '
                f'npm install --prefix "$HOME/.hydradb/python-plugins" --save-exact @hydradb/sdk@{_SDK_VERSION}'
            )

    def _call(self, operation: str, **request: Any) -> dict[str, Any]:
        payload = {
            "operation": operation,
            "token": self.api_key,
            "baseUrl": self.base_url,
            "timeoutInSeconds": self.timeout,
            "headers": _CLIENT_HEADERS,
            "request": request,
        }
        try:
            result = subprocess.run(
                [self._node, str(Path(__file__).with_name("_sdk.cjs")), str(self._sdk)],
                input=json.dumps(payload),
                text=True,
                encoding="utf-8",
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=self.timeout + 1,
                check=True,
            )
            response = json.loads(result.stdout)
        except subprocess.TimeoutExpired:
            raise HydraDBError("HydraDB SDK request timed out") from None
        except (OSError, subprocess.CalledProcessError, ValueError):
            raise HydraDBError("HydraDB SDK bridge failed") from None
        if "error" in response:
            raise HydraDBError(response["error"].replace(self.api_key, "[redacted]"))
        return response["data"]

    def query(
        self,
        query: str,
        kind: str = "memory",
        mode: str = "fast",
        max_results: int = 6,
        alpha: float = 0.8,
        recency_bias: float = 0.0,
        graph_context: bool = True,
    ) -> list[HydraChunk]:
        """Hybrid recall. ``kind`` is ``"memory"`` or ``"knowledge"``."""
        data = self._call(
            "query",
            tenantId=self.tenant_id,
            subTenantId=self.sub_tenant_id,
            query=query,
            type=kind,
            mode=mode,
            maxResults=max_results,
            alpha=alpha,
            recencyBias=recency_bias,
            graphContext=graph_context,
        )
        return [_to_chunk(c) for c in (data.get("chunks") or [])]

    def recall_prompt(
        self,
        query: str,
        kind: str = "knowledge",
        mode: str = "fast",
        max_results: int = 6,
    ) -> str:
        """Hybrid recall as a ready-to-inject string.

        ``kind`` is ``"memory"``, ``"knowledge"`` or ``"all"`` (both). Prefers the
        server-rendered ``llm_prompt`` when present; otherwise builds a compact
        block from the recalled chunks. Returns ``""`` when nothing is recalled:
        the server still renders an ``llm_prompt`` ("No results found ...") for
        zero chunks, and that text must not be injected.
        """
        data = self._call(
            "query",
            tenantId=self.tenant_id,
            subTenantId=self.sub_tenant_id,
            query=query,
            type=kind,
            mode=mode,
            maxResults=max_results,
        )
        chunks = [_to_chunk(c) for c in (data.get("chunks") or [])]
        if not chunks:
            return ""
        prompt = data.get("llm_prompt")
        if isinstance(prompt, str) and prompt.strip():
            return prompt
        lines = [f"- {c.text}" for c in chunks if c.text]
        return "Relevant HydraDB memory:\n" + "\n".join(lines) if lines else ""

    def add_knowledge(self, items: Iterable[dict[str, Any]]) -> dict[str, Any]:
        """Ingest ``app_knowledge`` items via the public ``/context/ingest``.

        Each item is ``{"id", "title", "content": {"text": ...}, "metadata",
        "infer"}``. Ingestion is asynchronous: a success here means the sources
        were accepted/queued, not yet indexed.
        """
        return self._call(
            "ingest",
            database=self.tenant_id,
            collection=self.sub_tenant_id or None,
            type="knowledge",
            appKnowledge=json.dumps(list(items)),
        )

    def add_text(
        self,
        text: str,
        infer: bool = True,
        title: str | None = None,
        metadata: dict[str, Any] | None = None,
        source_id: str | None = None,
    ) -> dict[str, Any]:
        """Store a single note as knowledge. Returns the ingest ack."""
        item = {
            "id": source_id or f"note-{uuid.uuid4().hex}",
            "title": title or "note",
            "content": {"text": text},
            "metadata": metadata or {},
            "infer": infer,
        }
        return self.add_knowledge([item])

    def add_conversation(
        self, user: str, assistant: str, infer: bool = True
    ) -> dict[str, Any]:
        """Store a user/assistant turn as knowledge."""
        return self.add_text(
            f"User: {user}\nAssistant: {assistant}", infer=infer, title="conversation"
        )

    def delete(self, ids: list[str], kind: str = "knowledge") -> dict[str, Any]:
        ids = [i for i in (ids or []) if i]
        if not ids:
            return {"deleted_count": 0, "results": []}
        return self._call(
            "delete",
            tenantId=self.tenant_id,
            subTenantId=self.sub_tenant_id,
            ids=ids,
            type=kind,
        )


def _first_present(raw: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if raw.get(key) is not None:
            return raw[key]
    return None


def _to_chunk(raw: dict[str, Any]) -> HydraChunk:
    """Normalise a wire chunk into :class:`HydraChunk`.

    ``chunk_content`` is often a stored envelope whose prose lives at
    ``content.text``; recall must yield the prose, not the JSON scaffolding
    (mirrors the plugin's normalizeRetrievalResponse). Content that merely looks
    JSON-ish but does not parse is passed through untouched.
    """
    raw_text = raw.get("chunk_content")
    if raw_text is None:
        raw_text = raw.get("text") or raw.get("content") or ""
    return HydraChunk(
        text=_extract_text(raw_text),
        score=_first_present(raw, "relevancy_score", "score", "relevance_score"),
        source_title=raw.get("source_title") or raw.get("title") or "",
        id=raw.get("chunk_uuid") or raw.get("id") or "",
        metadata=raw.get("metadata") or {},
    )


def _extract_text(value: Any) -> str:
    """Unwrap a HydraDB content envelope to its prose, else return as-is.

    Recall may return the stored envelope JSON followed by trailing graph
    enrichment (``"\\n\\nExtra context: ..."``). The envelope is decoded from the
    front with ``raw_decode`` so the trailing text no longer defeats the unwrap;
    the prose is returned with any enrichment appended and the JSON dropped.
    """
    if isinstance(value, dict):
        return _prose_from_envelope(value) or json.dumps(value)
    if not isinstance(value, str):
        return str(value)
    stripped = value.strip()
    if stripped.startswith("{"):
        try:
            obj, end = json.JSONDecoder().raw_decode(stripped)
        except ValueError:
            return value
        prose = _prose_from_envelope(obj)
        if prose is not None:
            trailing = stripped[end:].strip()
            return f"{prose}\n\n{trailing}" if trailing else prose
    return value


def _prose_from_envelope(obj: Any) -> str | None:
    if not isinstance(obj, dict):
        return None
    content = obj.get("content")
    if isinstance(content, dict):
        for key in ("text", "markdown"):
            val = content.get(key)
            if isinstance(val, str) and val.strip():
                return val
    if isinstance(content, str) and content.strip():
        return content
    top = obj.get("text")
    if isinstance(top, str) and top.strip():
        return top
    return None
