import asyncio
import os
from uuid import UUID, uuid4

from sqlalchemy import text
from test_anonymous_ownership import ORIGIN, api, auth, issue
from test_conversation_routes import create
from test_memory_routes import change, proposal, seed

from law_rag_api.anonymous_ownership import ownership_connection
from law_rag_api.current_memory import current_confirmed_facts
from law_rag_api.settings import Settings


def facts(conversation):
    async def run():
        settings = Settings(_env_file=None, database_url=os.environ["TEST_DATABASE_URL"])
        async with ownership_connection(settings) as connection:
            return await current_confirmed_facts(connection, UUID(conversation))

    return asyncio.run(run())


def test_latest_version_is_selected_before_confirmation_filter_and_no_old_value_returns(engine):
    with api() as client:
        token, conversation, first = seed(client, engine)
        memory = first["memory_id"]
        assert facts(conversation).facts == []
        change(client, token, conversation, memory, 1, "confirm")
        assert [item.value for item in facts(conversation).facts] == ["서울"]
        change(client, token, conversation, memory, 2, "correct", "부산")
        result = facts(conversation)
        assert [(item.value, item.version) for item in result.facts] == [("부산", 3)]
        change(client, token, conversation, memory, 3, "retract")
        assert facts(conversation).facts == []
        assert (
            client.get(f"/conversations/{conversation}/memories", headers=auth(token)).json()[
                "items"
            ]
            == []
        )


def test_conflicting_confirmed_memories_are_explicitly_ambiguous(engine):
    with api() as client:
        token, conversation, first = seed(client, engine)
        change(client, token, conversation, first["memory_id"], 1, "confirm")
        body = proposal(engine, conversation, value="부산")
        second = client.post(
            f"/conversations/{conversation}/memories",
            json=body,
            headers=auth(token) | {"Origin": ORIGIN},
        ).json()
        change(client, token, conversation, second["memory_id"], 1, "confirm")
        result = facts(conversation)
        assert (
            result.status == "ready"
            and result.facts == []
            and result.ambiguous_fact_keys == ["region"]
        )
        change(client, token, conversation, first["memory_id"], 2, "retract")
        assert [item.value for item in facts(conversation).facts] == ["부산"]


def test_active_memory_pages_preserve_pending_and_inference_labels_without_promoting_them(engine):
    with api() as client:
        token = issue(client)
        conversation = create(client, token)
        ids = []
        for kind, role, value in [
            ("model_inference", "assistant", "모델 추정"),
            ("unconfirmed_information", "user", "사용자 미확인"),
            ("unconfirmed_information", "user", "추가 발언"),
        ]:
            body = proposal(engine, conversation, role=role, value=value, kind=kind)
            item = client.post(
                f"/conversations/{conversation}/memories",
                json=body,
                headers=auth(token) | {"Origin": ORIGIN},
            ).json()
            ids.append(item["memory_id"])
        seen = []
        after = None
        while True:
            params = {"limit": 1}
            if after:
                params["after_memory_id"] = after
            response = client.get(
                f"/conversations/{conversation}/memories", params=params, headers=auth(token)
            )
            assert response.status_code == 200
            page = response.json()
            seen.extend(item["memory_id"] for item in page["items"])
            assert all(item["status"] == "unconfirmed" for item in page["items"])
            after = page["next_after_memory_id"]
            if after is None:
                break
        assert seen == sorted(ids) and facts(conversation).facts == []
        stranger = issue(client)
        assert (
            client.get(
                f"/conversations/{conversation}/memories", headers=auth(stranger)
            ).status_code
            == 404
        )
        assert (
            client.get(
                f"/conversations/{conversation}/memories",
                params={"after_memory_id": str(uuid4())},
                headers=auth(token),
            ).status_code
            == 422
        )


def test_excess_confirmed_sources_return_incomplete_state_without_silent_partial_facts(engine):
    with api() as client:
        token, conversation, first = seed(client, engine)
        memory = first["memory_id"]
        change(client, token, conversation, memory, 1, "confirm")
        with engine.begin() as connection:
            connection.execute(
                text("""INSERT INTO chat.memory_versions(
                memory_id,version,conversation_id,fact_key,kind,status,value,
                source_message_id,source_role,source_path,span_start,span_end,quote,confirmed_by_message_id)
                SELECT gen_random_uuid(),1,conversation_id,fact_key,kind,status,value,
                    source_message_id,source_role,source_path,span_start,span_end,quote,confirmed_by_message_id
                FROM chat.memory_versions CROSS JOIN generate_series(1,100)
                WHERE memory_id=:id AND version=2
            """),
                {"id": UUID(memory)},
            )
        result = facts(conversation)
        assert result.status == "limit_exceeded" and result.facts == []
