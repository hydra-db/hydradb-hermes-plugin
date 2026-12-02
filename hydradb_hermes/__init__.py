"""HydraDB as a Hermes Agent memory provider.

Implements the ``MemoryProvider`` contract: ``prefetch`` recalls relevant context
before each turn (auto-recall), ``sync_turn`` persists completed turns
(non-blocking), and ``shutdown`` waits for the pending writes, over the public
HydraDB API via the shared client.
"""

from __future__ import annotations

import atexit
import contextvars
import logging
import os
import queue
import threading
import time
import weakref
from typing import Any, Callable, Optional

from .client import HydraDBClient

logger = logging.getLogger(__name__)

#: How long ``shutdown()`` (and the exit hook) waits for queued turns to be written.
FLUSH_TIMEOUT_S = 10.0

#: HYDRADB_SEARCH_MODE value -> ``type`` sent to ``POST /query``. ``all`` searches
#: memory and knowledge in one request.
_SEARCH_TYPES = {"both": "all", "all": "all", "memory": "memory", "knowledge": "knowledge"}
_DEFAULT_SEARCH_MODE = "both"

#: Canonical HydraDB env var -> accepted deprecated aliases. The canonical name
#: wins; the alias keeps older setups (and the pre-rename catalog entry) working.
_ENV_ALIASES = {
    "HYDRADB_DATABASE": ("HYDRADB_TENANT_ID",),
    "HYDRADB_COLLECTION": ("HYDRADB_SUB_TENANT_ID",),
}


def _env(canonical: str, default: str = "") -> str:
    """Resolve a HydraDB env var by canonical name, falling back to aliases."""
    val = os.environ.get(canonical)
    if val is not None:
        return val
    for alias in _ENV_ALIASES.get(canonical, ()):  # pragma: no branch
        val = os.environ.get(alias)
        if val is not None:
            return val
    return default


def _search_type(raw: Optional[str]) -> str:
    """Map HYDRADB_SEARCH_MODE (memory | knowledge | both; default both) to the query ``type``."""
    mode = (raw or _DEFAULT_SEARCH_MODE).strip().lower()
    if mode not in _SEARCH_TYPES:
        logger.warning(
            "HydraDB: HYDRADB_SEARCH_MODE=%r is not memory, knowledge or both; using both", raw
        )
        mode = _DEFAULT_SEARCH_MODE
    return _SEARCH_TYPES[mode]


_STOP = object()


class _TurnWriter:
    """Writes turns on one background thread, in order, and can wait for them.

    The thread is a daemon so a hung API can never block interpreter exit; turns are
    not lost on exit because ``flush()`` runs from ``shutdown()`` and from an atexit hook.
    ``stop()`` ends the thread once the queue is empty; a later ``submit()`` starts a new one.
    """

    def __init__(self) -> None:
        self._queue: "queue.Queue[Callable[[], None]]" = queue.Queue()
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        _writers.add(self)

    def submit(self, job: Callable[[], None]) -> None:
        ctx = contextvars.copy_context()  # keep Hermes' per-profile scope for the write
        with self._lock:
            self._queue.put(lambda: ctx.run(job))
            if self._thread is None:
                self._thread = threading.Thread(
                    target=self._run, name="hydradb-turn-writer", daemon=True
                )
                self._thread.start()

    def stop(self) -> None:
        """End the thread after the queued turns (no-op when no thread runs)."""
        with self._lock:
            if self._thread is not None:
                self._queue.put(_STOP)

    def _run(self) -> None:
        while True:
            job = self._queue.get()
            try:
                if job is _STOP:
                    with self._lock:
                        # A turn queued after the stop request keeps this thread alive;
                        # otherwise exit, and the next submit() starts a new thread.
                        if self._queue.empty():
                            self._thread = None
                            return
                    continue
                job()
            except Exception as exc:
                logger.warning("HydraDB: could not save a turn: %s", exc)
            finally:
                self._queue.task_done()

    def flush(self, timeout: float) -> bool:
        """Wait until every queued turn is written; False if ``timeout`` ran out first."""
        deadline = time.monotonic() + timeout
        with self._queue.all_tasks_done:
            while self._queue.unfinished_tasks:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    logger.warning(
                        "HydraDB: %d turn(s) not saved after waiting %.0fs",
                        self._queue.unfinished_tasks,
                        timeout,
                    )
                    return False
                self._queue.all_tasks_done.wait(remaining)
        return True


_writers: "weakref.WeakSet[_TurnWriter]" = weakref.WeakSet()


@atexit.register
def _flush_at_exit() -> None:
    """One-shot runs can exit without calling ``shutdown()``: save their last turns."""
    deadline = time.monotonic() + FLUSH_TIMEOUT_S
    for writer in list(_writers):
        writer.flush(max(0.0, deadline - time.monotonic()))


try:
    from agent.memory_provider import MemoryProvider as _BaseMemoryProvider
except Exception:  # pragma: no cover

    class _BaseMemoryProvider:
        pass


class HydraDBMemoryProvider(_BaseMemoryProvider):
    """Recall/retain backed by HydraDB (public API only)."""

    #: Upper bound, in seconds, on how long ``shutdown()`` waits for pending writes.
    flush_timeout = FLUSH_TIMEOUT_S

    def __init__(self, client: Optional[HydraDBClient] = None) -> None:
        self._client = client
        self._search_type = _search_type(None)
        self._writer = _TurnWriter()

    @property
    def name(self) -> str:
        return "hydradb"

    def is_available(self) -> bool:
        return bool(os.environ.get("HYDRADB_API_KEY") and _env("HYDRADB_DATABASE"))

    def initialize(self, session_id: str, **kwargs: Any) -> None:
        self._search_type = _search_type(os.environ.get("HYDRADB_SEARCH_MODE"))
        if self._client is None:
            self._client = HydraDBClient(
                api_key=os.environ.get("HYDRADB_API_KEY", ""),
                tenant_id=_env("HYDRADB_DATABASE"),
                sub_tenant_id=_env("HYDRADB_COLLECTION"),
                base_url=os.environ.get("HYDRADB_BASE_URL", "https://api.hydradb.com"),
            )

    def get_config_schema(self):
        # Hermes reads the `env_var` key to persist each value into .env during
        # `hermes memory setup`; the provider then resolves them from the
        # environment on start (see is_available/initialize). Older
        # HYDRADB_TENANT_ID / HYDRADB_SUB_TENANT_ID remain accepted as aliases.
        # No `choices` fields: setup stores a choice only through save_config(),
        # which this provider does not implement, so the value would be lost.
        return [
            {"key": "api_key", "env_var": "HYDRADB_API_KEY", "secret": True, "required": True},
            {"key": "database", "env_var": "HYDRADB_DATABASE", "required": True},
            {"key": "collection", "env_var": "HYDRADB_COLLECTION", "required": False},
            {
                "key": "search_mode",
                "description": "Recall searches: both, memory, or knowledge",
                "env_var": "HYDRADB_SEARCH_MODE",
                "required": False,
                "default": _DEFAULT_SEARCH_MODE,
            },
        ]

    def get_tool_schemas(self):
        return []

    def system_prompt_block(self) -> str:
        return "HydraDB provides persistent long-term memory. Relevant memories are recalled automatically before each turn."

    def prefetch(self, query: str, *, session_id: str = "") -> str:
        if not query or self._client is None:
            return ""
        try:
            return self._client.recall_prompt(query, kind=self._search_type)
        except Exception as exc:
            logger.warning("HydraDB: recall failed: %s", exc)
            return ""

    def sync_turn(self, user: str, assistant: str, *, session_id: str = "", messages: Any = None) -> None:
        """Queue a completed turn for writing. Non-blocking; ``shutdown()`` waits for it."""
        if self._client is None:
            return
        client = self._client
        self._writer.submit(lambda: client.add_conversation(user, assistant, infer=False))

    def shutdown(self) -> None:
        """Hermes calls this at session end: wait (bounded) until queued turns are written,
        then stop the writer thread so evicted providers do not leak threads."""
        self._writer.flush(self.flush_timeout)
        self._writer.stop()


def register(ctx) -> None:
    ctx.register_memory_provider(HydraDBMemoryProvider())
