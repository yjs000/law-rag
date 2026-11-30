from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from test_nvidia_generation import context as context

from law_rag_api.contracts import Answered, Claim
from law_rag_api.events import Completed, Failed
from law_rag_api.execution import ExecutionReport
from law_rag_api.main import create_app
from law_rag_api.settings import Settings


def config():
    return Settings(
        _env_file=None,
        ai_mode="disabled",
        database_url=None,
        nvidia_api_key=None,
        law_api_oc=None,
        supabase_secret_key=None,
    )


def test_question_http_uses_server_id_and_publishes_only_terminal(context, monkeypatch):
    async def run(request_id, question, settings):
        assert question.question == "  원래 질문  "
        answer = Answered(
            request_id=request_id,
            as_of=context[1].as_of,
            status="answered",
            claims=(Claim(text="공식 근거 설명", evidence_ids=("e:test",)),),
            evidence=(context[1].items[0].evidence,),
        )
        return ExecutionReport(
            terminal=Completed(request_id=request_id, sequence=5, event="completed", answer=answer),
            model_calls=2,
            reserved_calls=2,
            phases=("accepted", "retrieving", "generating", "validating"),
            elapsed_ms=1,
            terminal_delivered=True,
        )

    monkeypatch.setattr("law_rag_api.question_routes.run_question", run)
    with TestClient(create_app(config())) as api:
        response = api.post(
            "/questions",
            json={"question": "  원래 질문  "},
            headers={"X-Request-ID": "untrusted-user-id"},
        )
    assert response.status_code == 200 and response.json()["event"] == "completed"
    assert response.json()["request_id"] == response.headers["x-request-id"]
    assert str(UUID(response.json()["request_id"])) != "untrusted-user-id"
    assert response.headers["cache-control"] == "no-store"
    assert set(response.json()) == {"request_id", "sequence", "event", "answer"}


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"question": " "},
        {"question": "질문", "as_of": 12345},
        {"question": "x" * 4001},
        {"question": "질문", "api_key": "private-secret"},
    ],
)
def test_bad_input_is_sanitized_before_execution(monkeypatch, payload):
    async def unexpected(*args, **kwargs):
        pytest.fail("invalid requests must not execute")

    monkeypatch.setattr("law_rag_api.question_routes.run_question", unexpected)
    with TestClient(create_app(config())) as api:
        response = api.post("/questions", json=payload)
    assert response.status_code == 422 and response.json()["code"] == "invalid_request"
    assert "private-secret" not in response.text and "x" * 4001 not in response.text


@pytest.mark.parametrize(
    "code,status",
    [
        ("corpus_not_ready", 503),
        ("upstream_unavailable", 503),
        ("rate_limited", 429),
        ("timeout", 504),
        ("invalid_response", 502),
    ],
)
def test_runtime_failures_keep_distinct_codes_and_statuses(monkeypatch, code, status):
    async def run(request_id, *args):
        return ExecutionReport(
            terminal=Failed(request_id=request_id, sequence=3, event="failed", code=code),
            model_calls=1,
            reserved_calls=1,
            phases=("accepted", "retrieving"),
            elapsed_ms=1,
            terminal_delivered=True,
        )

    monkeypatch.setattr("law_rag_api.question_routes.run_question", run)
    with TestClient(create_app(config())) as api:
        response = api.post("/questions", json={"question": "태양광 질문"})
    assert response.status_code == status and response.json()["code"] == code
    assert "answer" not in response.json()


def test_disabled_ai_is_not_reported_as_no_legal_evidence():
    with TestClient(create_app(config())) as api:
        response = api.post("/questions", json={"question": "태양광 질문"})
    assert response.status_code == 503 and response.json()["code"] == "ai_disabled"


def test_source_lookup_handles_missing_database_and_invalid_date_safely():
    with TestClient(create_app(config())) as api:
        response = api.get(f"/sources/e:{uuid4()}", params={"as_of": "2026-11-30"})
        assert response.status_code == 503 and response.json()["code"] == "corpus_not_ready"
        response = api.get(f"/sources/e:{uuid4()}", params={"as_of": "12345"})
        assert response.status_code == 422 and response.json()["code"] == "invalid_request"


def test_post_cors_and_request_id_visibility_are_explicit():
    with TestClient(create_app(config())) as api:
        response = api.options(
            "/questions",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Content-Type",
            },
        )
        assert response.status_code == 200
        response = api.post(
            "/questions",
            json={"question": "태양광 질문"},
            headers={"Origin": "http://localhost:5173"},
        )
        assert response.headers["access-control-allow-origin"] == "http://localhost:5173"
        assert "x-request-id" in response.headers["access-control-expose-headers"].lower()
        assert "access-control-allow-credentials" not in response.headers


def test_openapi_declares_real_error_contracts_without_settings_or_provider_keys():
    document = create_app(config()).openapi()
    question = document["paths"]["/questions"]["post"]
    source = document["paths"]["/sources/{evidence_id}"]["get"]
    assert {"200", "422", "429", "502", "503", "504"} <= question["responses"].keys()
    assert source["responses"]["404"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "/ErrorResponse"
    )
    schemas = str(document["components"]["schemas"])
    assert "nvidia_api_key" not in schemas and "database_url" not in schemas
    assert "rank" not in document["components"]["schemas"]["SourceEvidence"]["properties"]
