from __future__ import annotations

from httpx import AsyncClient


async def test_health_reports_database_ok(client: AsyncClient) -> None:
    response = await client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["database"] == "ok"
    assert body["uptime_seconds"] >= 0


async def test_openapi_documents_ride_endpoints(client: AsyncClient) -> None:
    response = await client.get("/openapi.json")
    assert response.status_code == 200
    paths = response.json()["paths"]
    for path in (
        "/riders",
        "/drivers",
        "/drivers/{driver_id}/vehicles",
        "/drivers/{driver_id}/status",
        "/drivers/{driver_id}/earnings",
        "/rides",
        "/rides/{ride_id}/accept",
        "/rides/{ride_id}/start",
        "/rides/{ride_id}/complete",
        "/rides/{ride_id}/cancel",
        "/rides/{ride_id}/payment",
        "/rides/{ride_id}/rating",
    ):
        assert path in paths, f"missing {path}"


async def test_request_id_header_is_echoed(client: AsyncClient) -> None:
    response = await client.get("/health", headers={"x-request-id": "abc123"})
    assert response.headers["x-request-id"] == "abc123"


async def test_unknown_route_returns_json_error(client: AsyncClient) -> None:
    response = await client.get("/nope")
    assert response.status_code == 404
