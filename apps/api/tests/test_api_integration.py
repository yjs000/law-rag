import os
from uuid import uuid4

from alembic import command
from conftest import migration_config
from fastapi.testclient import TestClient
from test_question_service import install_models
from test_retrieval import corpus as corpus
from test_retrieval import prepare_scope

from law_rag_api.main import create_app
from law_rag_api.settings import Settings


def settings():
    return Settings(
        _env_file=None,
        ai_mode="live",
        nvidia_api_key="synthetic",
        database_url=os.environ["TEST_DATABASE_URL"],
    )


def test_http_question_and_source_share_persisted_snapshot_and_exact_quote(
    corpus, collect, monkeypatch
):
    prepare_scope(corpus, collect, include_references=True)
    calls = install_models(monkeypatch)
    with TestClient(create_app(settings())) as api:
        response = api.post(
            "/questions", json={"question": "태양광 정의를 알려 주세요.", "as_of": "2026-11-30"}
        )
        assert response.status_code == 200 and response.json()["event"] == "completed"
        answer = response.json()["answer"]
        evidence = answer["evidence"][0]
        source = api.get(f"/sources/{evidence['evidence_id']}", params={"as_of": answer["as_of"]})
        assert source.status_code == 200
        item = source.json()["item"]
        assert item["evidence"] == evidence
        assert item["snapshot_id"] and item["version_id"] and item["locations"]
        assert "rank" not in item and "cosine_distance" not in item
        assert len(item["evidence"]["quote"]) <= 4000
        assert calls == ["embed", "generate"]  # Source lookup performs no inference.
        assert response.headers["x-request-id"] == response.json()["request_id"]


def test_connected_database_without_app_schema_is_unprepared_not_model_failure(corpus, monkeypatch):
    with corpus.begin() as connection:
        command.downgrade(migration_config(connection), "base")
    calls = install_models(monkeypatch)
    with TestClient(create_app(settings())) as api:
        assert api.get("/ready").status_code == 200  # Connection health only.
        response = api.post("/questions", json={"question": "태양광 정의", "as_of": "2026-11-30"})
        assert response.status_code == 503 and response.json()["code"] == "corpus_not_ready"
        response = api.get(f"/sources/e:{uuid4()}", params={"as_of": "2026-11-30"})
        assert response.status_code == 503 and response.json()["code"] == "corpus_not_ready"
    assert calls == []
