"""Offline tests for the HydraDB Hermes memory provider (loopback HTTP, no Hermes needed)."""

import json
import time

from hydradb_hermes import HydraDBMemoryProvider
from hydradb_hermes.client import HydraDBClient


def _provider(httpserver):
    client = HydraDBClient(api_key="k", tenant_id="test_beam", sub_tenant_id="team", base_url=httpserver.url_for(""))
    return HydraDBMemoryProvider(client=client)


def test_prefetch_prefers_server_llm_prompt(httpserver):
    httpserver.expect_request("/query", method="POST").respond_with_json(
        {
            "success": True,
            "data": {"llm_prompt": "# Query results\n- mascot is Hydrabyte", "chunks": []},
            "error": None,
        },
        status=200,
    )
    out = _provider(httpserver).prefetch("mascot", session_id="s1")
    assert "mascot is Hydrabyte" in out

    sent = json.loads(httpserver.log[0][0].get_data())
    assert "kind" not in sent
    assert sent["type"] in ("memory", "knowledge")


def test_prefetch_falls_back_to_chunks(httpserver):
    httpserver.expect_request("/query", method="POST").respond_with_json(
        {
            "success": True,
            "data": {"chunks": [{"chunk_content": "deploy on Fridays", "chunk_uuid": "c1"}]},
            "error": None,
        },
        status=200,
    )
    out = _provider(httpserver).prefetch("deploy", session_id="s1")
    assert "deploy on Fridays" in out


def test_sync_turn_ingests_non_blocking(httpserver):
    httpserver.expect_request("/context/ingest", method="POST").respond_with_json(
        {"success": True, "data": {"success_count": 1}, "error": None},
        status=200,
    )
    _provider(httpserver).sync_turn("what is X?", "X is Y", session_id="s1")
    for _ in range(150):
        if httpserver.log:
            break
        time.sleep(0.02)
    assert httpserver.log
    body = httpserver.log[0][0].get_data()
    assert b"app_knowledge" in body


def test_is_available_requires_key_and_tenant(monkeypatch, httpserver):
    monkeypatch.delenv("HYDRADB_API_KEY", raising=False)
    monkeypatch.delenv("HYDRADB_DATABASE", raising=False)
    assert _provider(httpserver).is_available() is False
    monkeypatch.setenv("HYDRADB_API_KEY", "x")
    assert _provider(httpserver).is_available() is False
    monkeypatch.setenv("HYDRADB_DATABASE", "t")
    assert _provider(httpserver).is_available() is True


def test_name_and_schema(httpserver):
    p = _provider(httpserver)
    assert p.name == "hydradb"
    assert any(f["key"] == "api_key" for f in p.get_config_schema())


def test_extract_text_unwraps_envelope_with_trailing_context():
    """Recall text may be an envelope JSON plus trailing 'Extra context'."""
    from hydradb_hermes.client import _extract_text

    raw = (
        '{"content": {"text": "Ship Friday."}, "document_metadata": {"a": "b"}}'
        "\n\nExtra context: The beta ships Friday."
    )
    out = _extract_text(raw)
    assert out.startswith("Ship Friday.")
    assert "Extra context:" in out
    assert "document_metadata" not in out
