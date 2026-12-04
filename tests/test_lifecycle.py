"""Turn capture must survive Hermes exiting (OSS-89), and recall must read memory as well
as knowledge without injecting empty-result text (OSS-90). Offline: no Hermes, no network."""

import json
import logging
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

from hydradb_hermes import HydraDBMemoryProvider
from hydradb_hermes.client import HydraDBClient

REPO = Path(__file__).resolve().parents[1]


class _RecordingClient:
    """Stands in for HydraDBClient.add_conversation; each write takes `delay` seconds."""

    def __init__(self, delay=0.0, fail=False, gate=None):
        self.delay, self.fail, self.gate = delay, fail, gate
        self.saved = []

    def add_conversation(self, user, assistant, infer=True):
        if self.gate is not None:
            self.gate.wait()
        time.sleep(self.delay)
        if self.fail:
            raise RuntimeError("boom")
        self.saved.append((user, assistant))
        return {}


def test_shutdown_flushes_pending_turns():
    """Hermes calls shutdown() at session end; queued turns must be written before it returns."""
    client = _RecordingClient(delay=0.2)
    p = HydraDBMemoryProvider(client=client)
    p.sync_turn("u1", "a1")
    p.sync_turn("u2", "a2")
    p.shutdown()
    assert client.saved == [("u1", "a1"), ("u2", "a2")]


def test_sync_turn_stays_non_blocking():
    client = _RecordingClient(delay=0.5)
    p = HydraDBMemoryProvider(client=client)
    t = time.monotonic()
    p.sync_turn("u", "a")
    assert time.monotonic() - t < 0.1
    p.shutdown()


def test_shutdown_wait_is_bounded():
    """A hung API must not hang Hermes' exit: shutdown() gives up after flush_timeout."""
    gate = threading.Event()
    p = HydraDBMemoryProvider(client=_RecordingClient(gate=gate))
    p.flush_timeout = 0.3
    p.sync_turn("u", "a")
    t = time.monotonic()
    p.shutdown()
    assert time.monotonic() - t < 2
    gate.set()


def test_failed_write_is_logged_not_raised(caplog):
    p = HydraDBMemoryProvider(client=_RecordingClient(fail=True))
    with caplog.at_level(logging.WARNING, logger="hydradb_hermes"):
        p.sync_turn("u", "a")
        p.shutdown()
    assert any("could not save a turn" in r.getMessage() for r in caplog.records)


def test_one_shot_process_exit_keeps_last_turn(tmp_path):
    """A one-shot run calls sync_turn and the process exits. Even without shutdown(), the
    turn must be written before the interpreter stops (atexit flush)."""
    marker = tmp_path / "saved.txt"
    script = textwrap.dedent(
        f"""
        import sys, time
        sys.path.insert(0, {str(REPO)!r})
        from hydradb_hermes import HydraDBMemoryProvider

        class SlowClient:
            def add_conversation(self, user, assistant, infer=True):
                time.sleep(0.5)
                open({str(marker)!r}, "w").write(user)

        HydraDBMemoryProvider(client=SlowClient()).sync_turn("last turn", "reply")
        """
    )
    subprocess.run([sys.executable, "-c", script], check=True, timeout=30)
    assert marker.exists() and marker.read_text() == "last turn"


def _query_ok(chunks, prompt="# Query results\n- found"):
    return {"success": True, "data": {"llm_prompt": prompt, "chunks": chunks}, "error": None}


def _provider(httpserver, monkeypatch, mode=None):
    if mode is None:
        monkeypatch.delenv("HYDRADB_SEARCH_MODE", raising=False)
    else:
        monkeypatch.setenv("HYDRADB_SEARCH_MODE", mode)
    client = HydraDBClient(api_key="k", tenant_id="db", base_url=httpserver.url_for(""))
    p = HydraDBMemoryProvider(client=client)
    p.initialize("s1")
    return p


def _sent_type(httpserver, index=-1):
    return json.loads(httpserver.log[index][0].get_data())["type"]


def test_prefetch_searches_memory_and_knowledge_by_default(httpserver, monkeypatch):
    httpserver.expect_request("/query", method="POST").respond_with_json(_query_ok([{"chunk_content": "x"}]))
    assert "found" in _provider(httpserver, monkeypatch).prefetch("codename?")
    assert _sent_type(httpserver, 0) == "all"


def test_search_mode_env_selects_kind(httpserver, monkeypatch):
    httpserver.expect_request("/query", method="POST").respond_with_json(_query_ok([{"chunk_content": "x"}]))
    for mode, wire in (("memory", "memory"), ("knowledge", "knowledge"), ("both", "all"), (" Memory ", "memory")):
        _provider(httpserver, monkeypatch, mode).prefetch("q")
        assert _sent_type(httpserver) == wire, mode


def test_invalid_search_mode_falls_back_to_both(httpserver, monkeypatch, caplog):
    httpserver.expect_request("/query", method="POST").respond_with_json(_query_ok([{"chunk_content": "x"}]))
    with caplog.at_level(logging.WARNING, logger="hydradb_hermes"):
        _provider(httpserver, monkeypatch, "everything").prefetch("q")
    assert _sent_type(httpserver, 0) == "all"
    assert any("HYDRADB_SEARCH_MODE" in r.getMessage() for r in caplog.records)


def test_prefetch_injects_nothing_when_no_results(httpserver, monkeypatch):
    """The server still renders an llm_prompt ("No results found ...") for zero chunks."""
    httpserver.expect_request("/query", method="POST").respond_with_json(
        _query_ok([], "# Instructions\n\nNo results found for this query.\n")
    )
    assert _provider(httpserver, monkeypatch).prefetch("codename?") == ""


def test_one_shot_exit_saves_last_turn_through_the_sdk(httpserver, tmp_path):
    """Same as the exit test above, but the write goes through the real SDK bridge
    (a Node subprocess) while the interpreter is exiting."""
    httpserver.expect_request("/context/ingest", method="POST").respond_with_json(
        {"success": True, "data": {"success_count": 1}, "error": None}
    )
    script = textwrap.dedent(
        f"""
        import sys
        sys.path.insert(0, {str(REPO)!r})
        from hydradb_hermes import HydraDBMemoryProvider
        from hydradb_hermes.client import HydraDBClient

        client = HydraDBClient(api_key="k", tenant_id="db", base_url={httpserver.url_for("")!r})
        HydraDBMemoryProvider(client=client).sync_turn("last turn", "reply")
        """
    )
    subprocess.run([sys.executable, "-c", script], check=True, timeout=60)
    bodies = [req.get_data() for req, _ in httpserver.log]
    assert len(bodies) == 1 and b"last turn" in bodies[0]


def _writer_threads():
    return [t for t in threading.enumerate() if t.name == "hydradb-turn-writer"]


def test_shutdown_stops_the_writer_thread():
    """A gateway builds one provider per agent and evicts it later; an idle writer thread
    left behind after shutdown() would leak one thread per evicted agent."""
    before = len(_writer_threads())
    client = _RecordingClient()
    p = HydraDBMemoryProvider(client=client)
    p.sync_turn("u", "a")
    p.shutdown()
    for _ in range(50):
        if len(_writer_threads()) == before:
            break
        time.sleep(0.02)
    assert len(_writer_threads()) == before
    # The provider still works if Hermes sends another turn after shutdown().
    p.sync_turn("u2", "a2")
    p.shutdown()
    assert client.saved == [("u", "a"), ("u2", "a2")]
