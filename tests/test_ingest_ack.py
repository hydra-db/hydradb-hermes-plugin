import pytest

from hydradb_hermes.client import HydraDBClient, HydraDBError


def client_for(httpserver):
    return HydraDBClient(
        api_key="synthetic-ack-key",
        tenant_id="database",
        base_url=httpserver.url_for(""),
    )


def queued():
    return {"id": "queued", "status": "queued", "error": None, "error_code": None}


def failed():
    return {"id": "failed", "status": "failed", "error": "Refused", "error_code": "E1007"}


@pytest.mark.parametrize("accepted,rejected,results,aggregate", [
    (0, 1, [failed()], False),
    (0, 1, [failed()], True),
    (1, 1, [queued(), failed()], False),
    (0, 0, [{"id": "failed", "status": "failed"}], True),
    (0, 1, [], True),
])
def test_failed_acknowledgment_raises_once(httpserver, accepted, rejected, results, aggregate):
    httpserver.expect_request("/context/ingest", method="POST").respond_with_json({
        "success": True,
        "data": {"success": aggregate, "success_count": accepted, "failed_count": rejected, "results": results},
    }, status=202)
    with pytest.raises(HydraDBError, match=rf"{accepted} queued"):
        client_for(httpserver).add_knowledge([{"id": "record", "content": {"text": "Evidence"}}])
    assert len(httpserver.log) == 1


def test_turn_writer_warns_when_no_item_was_queued(httpserver, caplog):
    from hydradb_hermes import HydraDBMemoryProvider

    httpserver.expect_request("/context/ingest", method="POST").respond_with_json({
        "success": True,
        "data": {"success": False, "success_count": 0, "failed_count": 1, "results": [failed()]},
    }, status=202)
    provider = HydraDBMemoryProvider(client=client_for(httpserver))
    try:
        provider.sync_turn("Question", "Answer", session_id="offline")
    finally:
        provider.shutdown()
    assert "0 queued" in caplog.text
    assert len(httpserver.log) == 1


@pytest.mark.parametrize("aggregate", [True, False])
def test_queued_acknowledgment_returns_unchanged(httpserver, aggregate):
    data = {"success": aggregate, "success_count": 1, "failed_count": 0, "results": [queued()]}
    httpserver.expect_request("/context/ingest", method="POST").respond_with_json({
        "success": True, "data": data,
    }, status=202)
    assert client_for(httpserver).add_knowledge([{"id": "record", "content": {"text": "Evidence"}}]) == data
    assert len(httpserver.log) == 1


@pytest.mark.parametrize("data", [None, {
    "success": False, "success_count": 0, "failed_count": 1, "results": [failed()],
}])
def test_http_400_stays_an_error_without_retry(httpserver, data):
    httpserver.expect_request("/context/ingest", method="POST").respond_with_json({
        "success": False,
        "data": data,
        "error": {"code": "INVALID_INPUT", "message": "Nothing queued"},
    }, status=400)
    with pytest.raises(HydraDBError, match="Nothing queued"):
        client_for(httpserver).add_knowledge([{"id": "record", "content": {"text": "Evidence"}}])
    assert len(httpserver.log) == 1
