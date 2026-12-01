import asyncio
import json
import os
from uuid import UUID

import pytest
from sqlalchemy import text
from test_anonymous_ownership import api
from test_memory_routes import change, seed

from law_rag_api.anonymous_ownership import (
    ownership_connection,
    require_owned_conversation,
    require_owner,
)
from law_rag_api.context_loading import load_context
from law_rag_api.settings import Settings


def question(engine, conversation, value="그 조건에서는요?", **fields):
    with engine.begin() as connection:
        return connection.scalar(
            text("""INSERT INTO chat.messages(
            conversation_id,ordinal,role,payload)
            SELECT :id,coalesce(max(ordinal),0)+1,'user',:payload FROM chat.messages
            WHERE conversation_id=:id RETURNING message_id"""),
            {"id": UUID(conversation), "payload": json.dumps({"question": value, **fields})},
        )


def context(token, conversation, message):
    async def run():
        settings = Settings(_env_file=None, database_url=os.environ["TEST_DATABASE_URL"])
        async with ownership_connection(settings) as connection:
            owner = await require_owner(connection, "Bearer " + token)
            await require_owned_conversation(connection, owner, UUID(conversation))
            return await load_context(connection, UUID(conversation), message)

    return asyncio.run(run())


def test_database_context_uses_latest_confirmation_and_preserves_original_provenance(engine):
    with api() as client:
        token, conversation, first = seed(client, engine)
        before = question(engine, conversation, "그 지역에서는요?")
        assert context(token, conversation, before).facts == []
        confirmed = change(client, token, conversation, first["memory_id"], 1, "confirm").json()
        current = question(engine, conversation, "그 지역에서는요?")
        selected = context(token, conversation, current)
        assert [(f.value, f.version) for f in selected.facts] == [("서울", 2)]
        assert selected.facts[0].source.message_id == UUID(first["source"]["message_id"])
        assert selected.facts[0].confirmed_by_message_id == UUID(
            confirmed["confirmed_by_message_id"]
        )
        changed = change(
            client, token, conversation, first["memory_id"], 2, "correct", "부산"
        ).json()
        revised = context(token, conversation, question(engine, conversation, "그럼 신청은요?"))
        assert [(f.value, f.version) for f in revised.facts] == [("부산", 3)]
        assert revised.facts[0].source.message_id == UUID(changed["source"]["message_id"])
        # The fixed input snapshot cannot silently accept a later confirmation from the future.
        with pytest.raises(ValueError, match="context_confirmation_scope"):
            context(token, conversation, current)
        change(client, token, conversation, first["memory_id"], 3, "retract")
        assert context(token, conversation, question(engine, conversation)).facts == []


def test_old_topic_boundary_is_found_even_after_recent_history_window(engine):
    with api() as client:
        token, conversation, first = seed(client, engine)
        change(client, token, conversation, first["memory_id"], 1, "confirm")
        boundary = question(engine, conversation, "다른 건인데, 별도 땅에 설치하려면요?")
        for number in range(12):
            question(engine, conversation, f"새 설비의 {number}번째 추가 질문")
        current = question(engine, conversation, "그럼 어떻게 하죠?")
        selected = context(token, conversation, current)
        assert selected.facts == [] and selected.excluded_fact_keys == ["region"]
        assert selected.history_has_more and len(selected.utterances) == 4
        with engine.connect() as connection:
            ordinal = connection.scalar(
                text("SELECT ordinal FROM chat.messages WHERE message_id=:id"), {"id": boundary}
            )
        assert selected.topic_start_ordinal == ordinal
        assert all(u.ordinal > ordinal for u in selected.utterances)


def test_structured_purpose_transition_resets_old_facts_outside_recent_window(engine):
    with api() as client:
        token, conversation, first = seed(client, engine)
        change(client, token, conversation, first["memory_id"], 1, "confirm")
        question(engine, conversation, "기존 목적", purpose="self_consumption")
        reset = question(engine, conversation, "판매 사업", purpose="generation_business")
        for number in range(8):
            question(engine, conversation, f"후속 질문{number}")
        selected = context(token, conversation, question(engine, conversation))
        with engine.connect() as connection:
            ordinal = connection.scalar(
                text("SELECT ordinal FROM chat.messages WHERE message_id=:id"), {"id": reset}
            )
        assert selected.topic_start_ordinal == ordinal
        assert selected.facts == [] and selected.excluded_fact_keys == ["region"]


def test_context_read_requires_existing_owned_current_message(engine):
    with api() as client:
        token, conversation, _ = seed(client, engine)
        other_token, other, _ = seed(client, engine)
        other_message = question(engine, other)
        with pytest.raises(ValueError, match="context_current_not_found"):
            context(token, conversation, other_message)
        from law_rag_api.errors import PublicHTTPError

        with pytest.raises(PublicHTTPError) as failure:
            context(other_token, conversation, other_message)
        assert failure.value.status_code == 404


def test_source_byte_limit_returns_unknown_inventory_without_erasing_records(engine, monkeypatch):
    with api() as client:
        token, conversation, first = seed(client, engine)
        change(client, token, conversation, first["memory_id"], 1, "confirm")
        current = question(engine, conversation, "긴 입력🌞" * 300)
        monkeypatch.setattr("law_rag_api.context_loading.MAX_SOURCE_BYTES", 128)
        selected = context(token, conversation, current)
        assert selected.status == "source_limit" and selected.facts == []
        from law_rag_api.context_budget import budget_context
        from law_rag_api.contracts import QuestionRequest

        result = budget_context(QuestionRequest(question="긴 입력🌞" * 300), selected)
        assert not result.inventory_complete and result.not_confirmed_fact_keys == []
        with engine.connect() as connection:
            original = connection.scalar(
                text("SELECT payload FROM chat.messages WHERE message_id=:id"), {"id": current}
            )
        assert original["question"] == "긴 입력🌞" * 300


@pytest.mark.parametrize("history_count", [7, 15])
def test_one_additional_history_page_is_bounded_and_requires_confirmation_if_still_missing(
    engine, history_count
):
    from test_anonymous_ownership import issue
    from test_conversation_routes import create

    from law_rag_api.context_budget import budget_context
    from law_rag_api.context_loading import load_older_questions
    from law_rag_api.contracts import QuestionRequest

    with api() as client:
        token = issue(client)
        conversation = create(client, token)
        for number in range(history_count):
            question(engine, conversation, f"설비에 관한 질문 {number}")
        current = question(engine, conversation, "처음 질문과 같은 조건이면요?")
        selected = context(token, conversation, current)
        current_question = QuestionRequest(question="처음 질문과 같은 조건이면요?")
        pending = budget_context(current_question, selected)
        assert pending.status == "additional_history_required"

        async def read():
            settings = Settings(_env_file=None, database_url=os.environ["TEST_DATABASE_URL"])
            async with ownership_connection(settings) as connection:
                owner = await require_owner(connection, "Bearer " + token)
                await require_owned_conversation(connection, owner, UUID(conversation))
                return await load_older_questions(
                    connection,
                    UUID(conversation),
                    before=pending.next_before_ordinal,
                    through=selected.through_ordinal,
                    boundary=selected.topic_start_ordinal,
                )

        page = asyncio.run(read())
        assert len(page.items) <= 4
        result = budget_context(current_question, selected, older=page)
        if history_count == 7:
            assert page.next_before_ordinal is None and result.status == "ready"
            assert len(result.packet.utterances) == 7
        else:
            assert page.next_before_ordinal is not None
            assert result.status == "requires_confirmation" and result.packet is None
