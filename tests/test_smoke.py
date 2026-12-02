"""Offline tests for the HydraDB Hermes memory provider (no Hermes/network)."""

import json
import time

import responses

from hydradb_hermes import HydraDBMemoryProvider
from hydradb_hermes.client import HydraDBClient

BASE = "https://api.hydradb.com"


def _provider():
    client = HydraDBClient(api_key="k", tenant_id="test_beam", sub_tenant_id="")
    return HydraDBMemoryProvider(client=client)


@responses.activate
def test_prefetch_prefers_server_llm_prompt():
    responses.add(
        responses.POST,
        f"{BASE}/query",
        json={
            "success": True,
            "data": {
                "llm_prompt": "# Query results\n- mascot is Hydrabyte",
                "chunks": [{"chunk_content": "mascot is Hydrabyte", "chunk_uuid": "c1"}],
            },
            "error": None,
        },
        status=200,
    )
    out = _provider().prefetch("mascot", session_id="s1")
    assert "mascot is Hydrabyte" in out

    sent = json.loads(responses.calls[0].request.body)
    assert "kind" not in sent
    assert sent["type"] in ("memory", "knowledge", "all")


@responses.activate
def test_prefetch_falls_back_to_chunks():
    responses.add(
        responses.POST,
        f"{BASE}/query",
        json={
            "success": True,
            "data": {"chunks": [{"chunk_content": "deploy on Fridays", "chunk_uuid": "c1"}]},
            "error": None,
        },
        status=200,
    )
    out = _provider().prefetch("deploy", session_id="s1")
    assert "deploy on Fridays" in out


@responses.activate
def test_sync_turn_ingests_non_blocking():
    responses.add(
        responses.POST,
        f"{BASE}/context/ingest",
        json={"success": True, "data": {"success_count": 1}, "error": None},
        status=200,
    )
    _provider().sync_turn("what is X?", "X is Y", session_id="s1")
    for _ in range(50):
        if responses.calls:
            break
        time.sleep(0.02)
    assert responses.calls
    body = responses.calls[0].request.body
    assert b"app_knowledge" in body


def test_is_available_requires_key_and_tenant(monkeypatch):
    monkeypatch.delenv("HYDRADB_API_KEY", raising=False)
    monkeypatch.delenv("HYDRADB_DATABASE", raising=False)
    assert _provider().is_available() is False
    monkeypatch.setenv("HYDRADB_API_KEY", "x")
    assert _provider().is_available() is False
    monkeypatch.setenv("HYDRADB_DATABASE", "t")
    assert _provider().is_available() is True


def test_name_and_schema():
    p = _provider()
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


def test_plugin_yaml_version_matches_pyproject():
    """Hermes shows plugin.yaml's version; PyPI uses pyproject's. Keep them the same."""
    import re
    from pathlib import Path

    import hydradb_hermes

    pyproject = (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text()
    plugin_yaml = (Path(hydradb_hermes.__file__).parent / "plugin.yaml").read_text()
    py_version = re.search(r'^version = "([^"]+)"', pyproject, re.M).group(1)
    yaml_version = re.search(r"^version: *\"?([^\"\s]+)", plugin_yaml, re.M).group(1)
    assert yaml_version == py_version


def test_every_setup_field_is_saved_as_an_env_var():
    """`hermes memory setup` writes a field to .env only through `env_var`; a `choices`
    field is kept only via save_config(), which this provider does not implement."""
    for field in _provider().get_config_schema():
        assert field.get("env_var"), field
        assert "choices" not in field, field
