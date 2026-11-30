from fastapi.testclient import TestClient

from law_rag_api.main import create_app
from law_rag_api.settings import Settings


def client() -> TestClient:
    return TestClient(create_app(Settings(_env_file=None, web_origin="http://localhost:5173")))


def test_health_needs_no_database_or_model() -> None:
    with client() as api:
        response = api.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_unknown_route_is_not_a_fake_success() -> None:
    with client() as api:
        assert api.get("/missing-route").status_code == 404


def test_readiness_success() -> None:
    settings = Settings(_env_file=None)
    with TestClient(create_app(settings, database_probe=lambda: True)) as api:
        response = api.get("/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "database": "ok"}


def test_readiness_failure_is_not_liveness_failure() -> None:
    settings = Settings(_env_file=None)
    with TestClient(create_app(settings, database_probe=lambda: False)) as api:
        assert api.get("/health").status_code == 200
        response = api.get("/ready")
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable", "database": "unavailable"}


def test_allows_configured_web_origin() -> None:
    with client() as api:
        response = api.options(
            "/health",
            headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"},
        )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert "access-control-allow-credentials" not in response.headers


def test_rejects_unconfigured_origin() -> None:
    with client() as api:
        response = api.options(
            "/health",
            headers={"Origin": "https://other.example.com", "Access-Control-Request-Method": "GET"},
        )
    assert response.status_code == 400
    assert "access-control-allow-origin" not in response.headers
