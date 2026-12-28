"""Offline tests for the HydraDB Hermes memory provider (loopback HTTP, no Hermes needed)."""

import json
import time

import pytest

from hydradb_hermes import HydraDBMemoryProvider
from hydradb_hermes.client import HydraDBClient


def _provider(httpserver):
    client = HydraDBClient(api_key="k", tenant_id="test_beam", sub_tenant_id="team", base_url=httpserver.url_for(""))
    return HydraDBMemoryProvider(client=client)


def test_prefetch_prefers_server_llm_prompt(httpserver):
    httpserver.expect_request("/query", method="POST").respond_with_json(
        {
            "success": True,
            "data": {
                "llm_prompt": "# Query results\n- mascot is Hydrabyte",
                "chunks": [{"chunk_content": "mascot is Hydrabyte", "chunk_uuid": "c1"}],
            },
            "error": None,
        },
        status=200,
    )
    out = _provider(httpserver).prefetch("mascot", session_id="s1")
    assert "mascot is Hydrabyte" in out

    sent = json.loads(httpserver.log[0][0].get_data())
    assert "kind" not in sent
    assert sent["type"] in ("memory", "knowledge", "all")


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


def test_to_chunk_preserves_zero_score():
    """A relevancy score of 0.0 is a real score, not a missing one."""
    from hydradb_hermes.client import _to_chunk

    assert _to_chunk({"chunk_content": "x", "relevancy_score": 0.0}).score == 0.0
    # 0.0 must win over the fallback fields, not be replaced by them.
    assert _to_chunk({"chunk_content": "x", "relevancy_score": 0.0, "score": 0.7}).score == 0.0
    assert _to_chunk({"chunk_content": "x", "score": 0.0}).score == 0.0
    assert _to_chunk({"chunk_content": "x"}).score is None
    assert _to_chunk({"chunk_content": "x", "relevancy_score": 0.25}).score == 0.25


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


def test_every_setup_field_is_saved_as_an_env_var(httpserver):
    """`hermes memory setup` writes a field to .env only through `env_var`; a `choices`
    field is kept only via save_config(), which this provider does not implement."""
    for field in _provider(httpserver).get_config_schema():
        assert field.get("env_var"), field
        assert "choices" not in field, field


def test_every_request_names_the_plugin_and_its_version(httpserver):
    import re
    from pathlib import Path

    import hydradb_hermes

    plugin_yaml = (Path(hydradb_hermes.__file__).parent / "plugin.yaml").read_text()
    version = re.search(r"^version: *\"?([^\"\s]+)", plugin_yaml, re.M).group(1)
    httpserver.expect_request("/query", method="POST").respond_with_json(
        {"success": True, "data": {"chunks": []}, "error": None}
    )
    httpserver.expect_request("/context/ingest", method="POST").respond_with_json(
        {"success": True, "data": {"success_count": 1}, "error": None}
    )
    client = HydraDBClient(api_key="k", tenant_id="test_beam", sub_tenant_id="team", base_url=httpserver.url_for(""))
    client.query("q")
    client.add_text("remember pnpm")
    expected = f"hydradb-hermes-plugin/{version}"
    assert [request.headers.get("X-HydraDB-Client") for request, _ in httpserver.log] == [expected, expected]


@pytest.mark.parametrize(
    ("sdk_version", "supported"),
    [("2.1.8", True), ("2.1.11", True), ("2.2.0", True), ("2.10.0", True)]
    + [(v, False) for v in ("2.1.7", "2.1.9", "2.1.10", "3.0.0", "2.2.0-beta.1", None)],
)
def test_supported_sdk_versions(sdk_version, supported):
    from hydradb_hermes.client import _sdk_supported

    assert _sdk_supported(sdk_version) is supported
