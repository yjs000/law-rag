"""Real DB/HTTP/context/search/gate; model responses are fixed synthetic fixtures."""

import time

import pytest
from fastapi.testclient import TestClient
from test_anonymous_ownership import ORIGIN, auth, issue
from test_conversation_routes import create
from test_memory_routes import change, proposal
from test_question_service import install_models, settings
from test_recorded_context import confirm, submit, terminal
from test_retrieval import corpus as corpus
from test_retrieval import prepare_scope

from law_rag_api.main import create_app

BASE = {
    "region": "충남 서산",
    "purpose": "self_consumption",
    "capacity": "3 kW",
    "event_date": "2026-11-30",
}
CORRECTIONS = {
    "region": "부산",
    "purpose": "generation_business",
    "capacity": "30 kW",
    "event_date": "2026-11-29",
}


def observe(monkeypatch):
    import law_rag_api.question_service as service

    original = service.run_question
    plans = []

    async def run(*args, **kwargs):
        plans.append(kwargs["context"])
        return await original(*args, **kwargs)

    monkeypatch.setattr("law_rag_api.question_routes.run_question", run)
    monkeypatch.setattr("law_rag_api.question_stream.run_question", run)
    return plans


@pytest.mark.parametrize("path", ["/questions", "/questions/stream"])
@pytest.mark.parametrize("key", list(BASE))
def test_correction_reaches_next_real_search_and_answer_without_resurrecting_old_fact(
    corpus, collect, monkeypatch, path, key
):
    prepare_scope(corpus, collect, include_references=True)
    install_models(monkeypatch)
    plans = observe(monkeypatch)
    with TestClient(create_app(settings())) as client:
        token = issue(client)
        conversation = create(client, token)
        memories = {
            name: confirm(client, corpus, conversation, name, value, token)
            for name, value in BASE.items()
        }
        before = submit(client, path, conversation, token)
        assert before.status_code == 200 and terminal(before, path)["event"] == "completed"
        first = {fact.fact_key: fact for fact in plans[-1].packet.facts}
        assert {name: fact.value for name, fact in first.items()} == BASE
        original = client.get(
            f"/conversations/{conversation}/memories/{memories[key]['memory_id']}/source",
            params={"version": 2},
            headers=auth(token),
        ).json()
        changed = change(
            client, token, conversation, memories[key]["memory_id"], 2, "correct", CORRECTIONS[key]
        )
        assert changed.status_code == 200
        # Respect the existing three-second admission boundary even with synthetic models.
        time.sleep(3.1)
        after = submit(client, path, conversation, token)
        assert after.status_code == 200 and terminal(after, path)["event"] == "completed"
        assert len(plans) == 2
        latest = {fact.fact_key: fact for fact in plans[-1].packet.facts}
        assert {name: fact.value for name, fact in latest.items()} == BASE | {key: CORRECTIONS[key]}
        assert latest[key].version == 3 and str(latest[key].memory_id) == memories[key]["memory_id"]
        assert str(latest[key].source.message_id) == changed.json()["confirmed_by_message_id"]
        assert latest[key].source.quote == CORRECTIONS[key]
        if key in {"region", "purpose"}:
            assert getattr(plans[-1].effective_question, key) == CORRECTIONS[key]
        if key == "event_date":
            assert plans[-1].effective_question.event_date.isoformat() == CORRECTIONS[key]
        assert (
            client.get(
                f"/conversations/{conversation}/memories/{memories[key]['memory_id']}/source",
                params={"version": 2},
                headers=auth(token),
            ).json()
            == original
        )
        # A correction is a new immutable proof, not a rewrite of the original question.
        assert plans[-1].original_question.question == "그럼 적용 조항은요?"


def test_retraction_and_foreign_or_unconfirmed_information_never_become_current_facts(
    corpus, collect, monkeypatch
):
    prepare_scope(corpus, collect, include_references=True)
    install_models(monkeypatch)
    plans = observe(monkeypatch)
    with TestClient(create_app(settings())) as client:
        token = issue(client)
        conversation = create(client, token)
        confirm(client, corpus, conversation, "event_date", BASE["event_date"], token)
        fact = confirm(client, corpus, conversation, "capacity", "3 kW", token)
        corrected = change(client, token, conversation, fact["memory_id"], 2, "correct", "30 kW")
        assert corrected.status_code == 200
        assert (
            change(client, token, conversation, fact["memory_id"], 3, "retract").status_code == 200
        )
        for kind, role, value in [
            ("unconfirmed_information", "user", "300 kW"),
            ("model_inference", "assistant", "3000 kW"),
        ]:
            body = proposal(corpus, conversation, role=role, value=value, kind=kind)
            body["fact_key"] = "capacity"
            result = client.post(
                f"/conversations/{conversation}/memories",
                json=body,
                headers=auth(token) | {"Origin": ORIGIN},
            )
            assert result.status_code == 201
        other_token = issue(client)
        other = create(client, other_token)
        foreign = confirm(client, corpus, other, "capacity", "9000 kW", other_token)
        result = submit(client, "/questions", conversation, token, "태양광 정의를 알려주세요.")
        assert result.status_code == 200 and len(plans) == 1
        selected = {fact.fact_key: fact.value for fact in plans[0].packet.facts}
        assert selected == {"event_date": BASE["event_date"]}
        assert "capacity" not in plans[0].confirmed_fact_keys
        assert foreign["memory_id"] not in plans[0].packet.model_dump_json()
        assert all(
            fact.value not in {"3 kW", "30 kW", "300 kW", "3000 kW", "9000 kW"}
            for fact in plans[0].packet.facts
        )
