from uuid import UUID

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from law_rag_api.contracts import QuestionRequest
from law_rag_api.main import create_app
from law_rag_api.settings import Settings


@pytest.fixture
def client() -> TestClient:
    app = create_app(Settings(_env_file=None))

    @app.post("/test-question")
    def question(body: QuestionRequest) -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/test-internal")
    def internal() -> None:
        raise RuntimeError("private-value")

    @app.get("/test-http")
    def http_error() -> None:
        raise HTTPException(status_code=400, detail="private-value")

    return TestClient(app)


@pytest.mark.parametrize(
    "path,status,code",
    [
        ("/test-internal", 500, "internal_error"),
        ("/test-http", 400, "http_error"),
        ("/unknown", 404, "not_found"),
    ],
)
def test_errors_are_sanitized_and_correlated(client, caplog, path, status, code) -> None:
    response = client.get(path, headers={"Origin": "http://localhost:5173"})
    assert response.status_code == status
    assert response.json()["code"] == code
    assert str(UUID(response.json()["request_id"])) == response.headers["x-request-id"]
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert "private-value" not in response.text + caplog.text


def test_invalid_input_is_not_echoed(client, caplog) -> None:
    response = client.post("/test-question", json={"question": "private-value", "extra": "secret"})
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_request"
    assert "private-value" not in response.text + caplog.text
    assert "secret" not in response.text + caplog.text


def test_request_ids_are_generated_by_server(client) -> None:
    first = client.get("/health", headers={"X-Request-ID": "untrusted"})
    second = client.get("/health")
    assert first.headers["x-request-id"] != second.headers["x-request-id"]
    UUID(first.headers["x-request-id"])
