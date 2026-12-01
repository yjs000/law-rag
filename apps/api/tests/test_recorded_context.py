import asyncio
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_anonymous_ownership import ORIGIN, auth, issue
from test_conversation_routes import create
from test_memory_routes import change, proposal
from test_question_service import install_models, settings
from test_question_stream import parse_frames
from test_retrieval import corpus as corpus
from test_retrieval import prepare_scope

from law_rag_api.main import create_app


def confirm(client, engine, conversation, key, value, token):
    body = proposal(engine, conversation, value=value)
    body["fact_key"] = key
    first = client.post(
        f"/conversations/{conversation}/memories",
        json=body,
        headers=auth(token) | {"Origin": ORIGIN},
    )
    assert first.status_code == 201
    confirmed = change(client, token, conversation, first.json()["memory_id"], 1, "confirm")
    assert confirmed.status_code == 200
    return confirmed.json()


def submit(client, path, conversation, token, question="그럼 적용 조항은요?"):
    return client.post(
        path,
        params={"conversation_id": conversation},
        json={"question": question},
        headers=auth(token) | {"Origin": ORIGIN, "Idempotency-Key": str(uuid4())},
    )


def terminal(response, path):
    return response.json() if path == "/questions" else parse_frames(response.text)[-1]["data"]


@pytest.mark.parametrize("path", ["/questions", "/questions/stream"])
def test_recorded_context_reuses_real_search_and_gate_without_other_conversation_evidence(
    corpus, collect, monkeypatch, path
):
    prepare_scope(corpus, collect, include_references=True)
    calls = install_models(monkeypatch)
    import law_rag_api.question_service as service

    original_retrieve = service.retrieve_published
    base_generator = service.BoundedNVIDIAGeneration
    queries, models = [], []

    async def retrieve(conditions, **kwargs):
        queries.append(conditions)
        return await original_retrieve(conditions, **kwargs)

    class Generator(base_generator):
        async def generate(self, question, pack, **kwargs):
            models.append((question, kwargs["context"], pack))
            return await super().generate(question, pack, **kwargs)

    monkeypatch.setattr(service, "retrieve_published", retrieve)
    monkeypatch.setattr(service, "BoundedNVIDIAGeneration", Generator)
    with TestClient(create_app(settings())) as client:
        token = issue(client)
        conversation = create(client, token)
        confirmations = [
            confirm(client, corpus, conversation, key, value, token)
            for key, value in [
                ("purpose", "self_consumption"),
                ("region", "충남 서산"),
                ("capacity", "3 kW"),
                ("event_date", "2026-11-30"),
            ]
        ]
        other_token = issue(client)
        other = create(client, other_token)
        foreign = confirm(client, corpus, other, "capacity", "30 kW", other_token)
        result = submit(client, path, conversation, token)
        assert result.status_code == 200
        answer = terminal(result, path)["answer"]
        assert answer["status"] == "answered" and answer["as_of"] == "2026-11-30"
        assert calls == ["embed", "generate"] and len(models) == 1
        effective, context, pack = models[0]
        assert effective.question == "그럼 적용 조항은요?"
        assert effective.region == "충남 서산" and effective.purpose == "self_consumption"
        assert effective.event_date.isoformat() == "2026-11-30"
        assert {f.fact_key: f.value for f in context.facts}["capacity"] == "3 kW"
        assert {str(f.memory_id) for f in context.facts} == {m["memory_id"] for m in confirmations}
        assert foreign["memory_id"] not in context.model_dump_json()
        assert "30 kW" not in context.model_dump_json() and "capacity: 3 kW" in queries[0].query
        assert queries[0].as_of.isoformat() == "2026-11-30"
        assert {item.evidence.evidence_id for item in pack.items}.isdisjoint(
            m["memory_id"] for m in confirmations
        )
        assert all(
            item.evidence.source_url.startswith("https://www.law.go.kr/") for item in pack.items
        )
        stored = client.get(f"/conversations/{conversation}", headers=auth(token)).json()[
            "messages"
        ]
        assert stored[-2]["payload"]["question"] == "그럼 적용 조항은요?"
        assert stored[-2]["payload"]["purpose"] is None
        assert stored[-1]["payload"] == terminal(result, path)


@pytest.mark.parametrize("path", ["/questions", "/questions/stream"])
@pytest.mark.parametrize("stage", ["during_generation", "after_guard"])
def test_fact_correction_during_generation_stops_old_answer_before_publication(
    corpus, collect, monkeypatch, path, stage
):
    prepare_scope(corpus, collect, include_references=True)
    calls = install_models(monkeypatch)
    import law_rag_api.question_service as service

    base_generator = service.BoundedNVIDIAGeneration
    with TestClient(create_app(settings())) as client:
        token = issue(client)
        conversation = create(client, token)
        fact = confirm(client, corpus, conversation, "capacity", "3 kW", token)
        confirm(client, corpus, conversation, "event_date", "2026-11-30", token)

        async def correct():
            changed = await asyncio.to_thread(
                change, client, token, conversation, fact["memory_id"], 2, "correct", "30 kW"
            )
            assert changed.status_code == 200

        class Generator(base_generator):
            async def generate(self, question, pack, **kwargs):
                generated = await super().generate(question, pack, **kwargs)
                if stage == "during_generation":
                    await correct()
                return generated

        if stage == "after_guard":
            import law_rag_api.question_recording as recording

            original_check = recording.recorded_context_current

            async def check_then_correct(*args):
                current = await original_check(*args)
                assert current
                await correct()
                return current

            monkeypatch.setattr(recording, "recorded_context_current", check_then_correct)

        monkeypatch.setattr(service, "BoundedNVIDIAGeneration", Generator)
        result = submit(client, path, conversation, token)
        answer = terminal(result, path)["answer"]
        assert answer["status"] == "needs_clarification" and "바뀌었" in answer["questions"][0]
        assert "검사 주장" not in result.text and calls == ["embed", "generate"]
        stored = client.get(f"/conversations/{conversation}", headers=auth(token)).json()[
            "messages"
        ]
        assert stored[-1]["payload"] == terminal(result, path)
        assert len(stored) == 7
        if path.endswith("stream"):
            assert sum(frame["event"] == "completed" for frame in parse_frames(result.text)) == 1


@pytest.mark.parametrize("path", ["/questions", "/questions/stream"])
def test_context_revalidation_failure_is_not_reported_as_success(
    corpus, collect, monkeypatch, path
):
    prepare_scope(corpus, collect, include_references=True)
    calls = install_models(monkeypatch)

    async def unavailable(*args):
        raise TimeoutError

    monkeypatch.setattr("law_rag_api.question_recording.recorded_context_current", unavailable)
    with TestClient(create_app(settings())) as client:
        token = issue(client)
        conversation = create(client, token)
        confirm(client, corpus, conversation, "event_date", "2026-11-30", token)
        result = submit(client, path, conversation, token, question="태양광 정의를 알려주세요.")
        event = terminal(result, path)
        assert event["event"] == "failed" and event["code"] == "timeout"
        assert "검사 주장" not in result.text and calls == ["embed", "generate"]


def test_missing_antecedent_returns_fixed_question_with_no_model_calls(engine, monkeypatch):
    async def unexpected(*args, **kwargs):
        pytest.fail("context clarification must precede any runner/model call")

    monkeypatch.setattr("law_rag_api.question_routes.run_question", unexpected)
    monkeypatch.setattr("law_rag_api.question_stream.run_question", unexpected)
    with TestClient(create_app(settings())) as client:
        token = issue(client)
        conversation = create(client, token)
        result = submit(client, "/questions", conversation, token, question="처음 말한 조건이면요?")
        assert result.status_code == 200
        assert result.json()["answer"]["status"] == "needs_clarification"
        assert "한 질문" in result.json()["answer"]["questions"][0]
