import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import UUID

from sqlalchemy import text
from test_anonymous_ownership import ORIGIN, api, auth, issue
from test_conversation_routes import create


def proposal(engine, conversation, *, role="user", value="서울", kind="unconfirmed_information"):
    with engine.begin() as connection:
        message = connection.scalar(
            text("""INSERT INTO chat.messages(conversation_id,ordinal,role,payload)
            SELECT :id,coalesce(max(ordinal),0)+1,:role,:payload FROM chat.messages
            WHERE conversation_id=:id RETURNING message_id"""),
            {"id": UUID(conversation), "role": role, "payload": json.dumps({"question": value})},
        )
    return {
        "fact_key": "region",
        "value": value,
        "kind": kind,
        "source": {
            "message_id": str(message),
            "role": role,
            "path": ["question"],
            "start": 0,
            "end": len(value),
            "quote": value,
        },
    }


def seed(client, engine):
    token = issue(client)
    conversation = create(client, token)
    body = proposal(engine, conversation)
    result = client.post(
        f"/conversations/{conversation}/memories",
        json=body,
        headers=auth(token) | {"Origin": ORIGIN},
    )
    assert result.status_code == 201
    return token, conversation, result.json()


def change(client, token, conversation, memory, version, action, value=None):
    body = {"expected_version": version, "action": action}
    if value is not None:
        body["value"] = value
    return client.post(
        f"/conversations/{conversation}/memories/{memory}/changes",
        json=body,
        headers=auth(token) | {"Origin": ORIGIN},
    )


def history(client, token, conversation, memory, **params):
    return client.get(
        f"/conversations/{conversation}/memories/{memory}/history",
        params=params,
        headers=auth(token),
    )


def test_confirm_correct_and_retract_keep_original_and_all_versions(engine):
    with api() as client:
        token, conversation, first = seed(client, engine)
        memory = first["memory_id"]
        assert first["status"] == "unconfirmed" and first["confirmed_by_message_id"] is None
        confirmed = change(client, token, conversation, memory, 1, "confirm")
        assert confirmed.status_code == 200
        assert confirmed.json()["status"] == "confirmed" and confirmed.json()["version"] == 2
        revised = change(client, token, conversation, memory, 2, "correct", "  충남 서산  ")
        assert revised.status_code == 200 and revised.json()["value"] == "  충남 서산  "
        assert revised.json()["source"]["quote"] == "  충남 서산  "
        assert (
            change(client, token, conversation, memory, 3, "retract").json()["status"]
            == "retracted"
        )
        rows = history(client, token, conversation, memory).json()["versions"]
        assert [row["version"] for row in rows] == [1, 2, 3, 4]
        assert [row["value"] for row in rows] == ["서울", "서울", "  충남 서산  ", "  충남 서산  "]
        with engine.connect() as connection:
            original = connection.scalar(
                text("SELECT payload FROM chat.messages WHERE message_id=:id"),
                {"id": UUID(first["source"]["message_id"])},
            )
            assert original == {"question": "서울"}
        assert change(client, token, conversation, memory, 4, "confirm").status_code == 409


def test_model_inference_is_unconfirmed_until_explicit_user_action(engine):
    with api() as client:
        token = issue(client)
        conversation = create(client, token)
        body = proposal(
            engine, conversation, role="assistant", value="서울일 가능성", kind="model_inference"
        )
        first = client.post(
            f"/conversations/{conversation}/memories",
            json=body,
            headers=auth(token) | {"Origin": ORIGIN},
        )
        assert first.status_code == 201 and first.json()["status"] == "unconfirmed"
        memory = first.json()["memory_id"]
        assert (
            client.post(
                f"/conversations/{conversation}/memories",
                json=body | {"status": "confirmed"},
                headers=auth(token) | {"Origin": ORIGIN},
            ).status_code
            == 422
        )
        confirmed = change(client, token, conversation, memory, 1, "confirm").json()
        assert confirmed["kind"] == "confirmed_fact" and confirmed["source"]["role"] == "assistant"
        with engine.connect() as connection:
            role = connection.scalar(
                text("SELECT role FROM chat.messages WHERE message_id=:id"),
                {"id": UUID(confirmed["confirmed_by_message_id"])},
            )
            assert role == "user"


def test_source_mismatch_other_conversation_and_other_owner_are_rejected(engine):
    with api() as client:
        token, conversation, first = seed(client, engine)
        memory = first["memory_id"]
        other = create(client, token)
        stranger = issue(client)
        assert change(client, stranger, conversation, memory, 1, "confirm").status_code == 404
        assert history(client, stranger, conversation, memory).status_code == 404
        assert history(client, token, other, memory).status_code == 404
        body = proposal(engine, conversation)
        assert (
            client.post(
                f"/conversations/{other}/memories",
                json=body,
                headers=auth(token) | {"Origin": ORIGIN},
            ).status_code
            == 422
        )
        body["source"]["quote"] = "부산"
        assert (
            client.post(
                f"/conversations/{conversation}/memories",
                json=body,
                headers=auth(token) | {"Origin": ORIGIN},
            ).status_code
            == 422
        )


def test_stale_versions_and_invalid_transitions_are_fixed_conflicts(engine):
    with api() as client:
        token, conversation, first = seed(client, engine)
        memory = first["memory_id"]
        assert change(client, token, conversation, memory, 1, "confirm").status_code == 200
        stale = change(client, token, conversation, memory, 1, "correct", "부산")
        assert stale.status_code == 409 and stale.json()["code"] == "state_conflict"
        assert stale.json()["retryable"] is False and "부산" not in stale.text
        assert change(client, token, conversation, memory, 2, "confirm").status_code == 409
        assert change(client, token, conversation, memory, 2, "correct").status_code == 422
        assert (
            change(client, token, conversation, memory, 2, "retract", "ignored input").status_code
            == 422
        )
        assert len(history(client, token, conversation, memory).json()["versions"]) == 2


def test_concurrent_corrections_commit_once_without_duplicate_user_confirmations(engine):
    with api() as client:
        token, conversation, first = seed(client, engine)
        memory = first["memory_id"]
        barrier = Barrier(2)

        def edit(value):
            barrier.wait(timeout=3)
            return change(client, token, conversation, memory, 1, "correct", value)

        with ThreadPoolExecutor(max_workers=2) as workers:
            responses = list(workers.map(edit, ["부산", "대전"]))
        assert sorted(response.status_code for response in responses) == [200, 409]
        records = history(client, token, conversation, memory).json()["versions"]
        assert len(records) == 2 and records[-1]["value"] in {"부산", "대전"}
        with engine.connect() as connection:
            assert (
                connection.scalar(
                    text("SELECT count(*) FROM chat.messages WHERE conversation_id=:id"),
                    {"id": UUID(conversation)},
                )
                == 2
            )


def test_failed_version_save_rolls_back_the_confirmation_message(engine):
    with api() as client:
        token, conversation, first = seed(client, engine)
        memory = first["memory_id"]
        with engine.begin() as connection:
            connection.execute(
                text("""CREATE FUNCTION chat.fail_test_version() RETURNS trigger
                LANGUAGE plpgsql AS $$ BEGIN
                    RAISE EXCEPTION 'private detail' USING ERRCODE='58000'; END $$""")
            )
            connection.execute(
                text("""CREATE TRIGGER fail_test_version BEFORE INSERT ON chat.memory_versions
                FOR EACH ROW EXECUTE FUNCTION chat.fail_test_version()""")
            )
        try:
            failed = change(client, token, conversation, memory, 1, "confirm")
            assert failed.status_code == 503 and "private" not in failed.text
            assert len(history(client, token, conversation, memory).json()["versions"]) == 1
            with engine.connect() as connection:
                assert (
                    connection.scalar(
                        text("SELECT count(*) FROM chat.messages WHERE conversation_id=:id"),
                        {"id": UUID(conversation)},
                    )
                    == 1
                )
        finally:
            with engine.begin() as connection:
                connection.execute(text("DROP TRIGGER fail_test_version ON chat.memory_versions"))
                connection.execute(text("DROP FUNCTION chat.fail_test_version()"))


def test_history_pages_freeze_the_version_boundary(engine):
    with api() as client:
        token, conversation, first = seed(client, engine)
        memory = first["memory_id"]
        change(client, token, conversation, memory, 1, "confirm")
        first_page = history(client, token, conversation, memory, limit=1).json()
        change(client, token, conversation, memory, 2, "correct", "부산")
        rest = history(
            client,
            token,
            conversation,
            memory,
            after_version=first_page["next_after_version"],
            through_version=first_page["through_version"],
        ).json()
        assert [row["version"] for row in rest["versions"]] == [2]
        assert rest["next_after_version"] is None
        assert history(client, token, conversation, memory, through_version=9).status_code == 422
