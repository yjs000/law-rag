from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from test_anonymous_ownership import ORIGIN, api, auth, issue


def create(client, token):
    response = client.post("/conversations", json={}, headers=auth(token) | {"Origin": ORIGIN})
    assert response.status_code == 201
    return response.json()["conversation_id"]


def test_empty_create_list_and_detail_keep_original_conversation_scope(engine):
    with api() as client:
        token = issue(client)
        assert client.get("/conversations", headers=auth(token)).json() == {
            "items": [],
            "next_cursor": None,
        }
        conversation = create(client, token)
        listing = client.get("/conversations", headers=auth(token))
        assert listing.status_code == 200 and listing.headers["Cache-Control"] == "no-store"
        assert listing.json()["items"][0]["conversation_id"] == conversation
        detail = client.get(f"/conversations/{conversation}", headers=auth(token)).json()
        assert detail["messages"] == [] and detail["next_cursor"] is None


def test_listing_cursor_is_stable_at_equal_timestamps_and_during_new_insert(engine):
    with api() as client:
        token = issue(client)
        ids = [create(client, token) for _ in range(5)]
        with engine.begin() as connection:
            for id in ids:
                connection.execute(
                    text(
                        """UPDATE chat.conversations SET created_at='2026-01-01'
                        WHERE conversation_id=:id"""
                    ),
                    {"id": UUID(id)},
                )
        first = client.get("/conversations?limit=2", headers=auth(token)).json()
        new = create(client, token)
        seen = [item["conversation_id"] for item in first["items"]]
        cursor = first["next_cursor"]
        while cursor:
            page = client.get(
                "/conversations", params={"limit": 2, "cursor": cursor}, headers=auth(token)
            )
            assert page.status_code == 200
            data = page.json()
            seen.extend(item["conversation_id"] for item in data["items"])
            cursor = data["next_cursor"]
        assert seen == sorted(ids, reverse=True) and new not in seen


def test_owner_list_isolation_foreign_and_missing_detail_match(engine):
    with api() as client:
        token = issue(client)
        other = issue(client)
        conversation = create(client, token)
        assert client.get("/conversations", headers=auth(other)).json()["items"] == []
        for id in [conversation, str(uuid4())]:
            response = client.get(f"/conversations/{id}", headers=auth(other))
            assert response.status_code == 404 and response.json()["code"] == "not_found"
        assert client.get("/conversations").status_code == 401
        assert client.post("/conversations", json={}, headers=auth(token)).status_code == 403


@pytest.mark.parametrize("cursor", ["", "not-base64", "e30=", "A" * 513])
def test_invalid_cursor_is_fixed_error_not_empty_results(engine, cursor):
    with api() as client:
        token = issue(client)
        response = client.get("/conversations", params={"cursor": cursor}, headers=auth(token))
        assert response.status_code == 422 and response.json()["code"] == "invalid_request"


def test_cursor_from_other_owner_is_rejected(engine):
    with api() as client:
        token = issue(client)
        other = issue(client)
        create(client, token)
        create(client, token)
        cursor = client.get("/conversations?limit=1", headers=auth(token)).json()["next_cursor"]
        assert (
            client.get("/conversations", params={"cursor": cursor}, headers=auth(other)).status_code
            == 422
        )


def test_message_pages_preserve_originals_freeze_end_and_never_mix_conversations(engine):
    with api() as client:
        token = issue(client)
        conversation = create(client, token)
        other = create(client, token)
        with engine.begin() as connection:
            for ordinal in range(1, 6):
                connection.execute(
                    text("""INSERT INTO chat.messages(conversation_id,ordinal,role,payload)
                    VALUES(:id,:ordinal,'user',
                        jsonb_build_object('question',cast(:question as text)))"""),
                    {
                        "id": UUID(conversation),
                        "ordinal": ordinal,
                        "question": f"  원문 {ordinal}  ",
                    },
                )
            connection.execute(
                text("""INSERT INTO chat.messages(conversation_id,ordinal,role,payload)
                VALUES(:id,1,'user','{"question":"타 대화"}')"""),
                {"id": UUID(other)},
            )
        first = client.get(f"/conversations/{conversation}?limit=2", headers=auth(token)).json()
        assert first["messages"][0]["payload"]["question"] == "  원문 1  "
        with engine.begin() as connection:
            connection.execute(
                text("""INSERT INTO chat.messages(conversation_id,ordinal,role,payload)
                VALUES(:id,6,'user','{}')"""),
                {"id": UUID(conversation)},
            )
        seen = [m["ordinal"] for m in first["messages"]]
        cursor = first["next_cursor"]
        assert (
            client.get(
                f"/conversations/{other}", params={"cursor": cursor}, headers=auth(token)
            ).status_code
            == 422
        )
        while cursor:
            page = client.get(
                f"/conversations/{conversation}",
                params={"limit": 2, "cursor": cursor},
                headers=auth(token),
            ).json()
            seen.extend(m["ordinal"] for m in page["messages"])
            cursor = page["next_cursor"]
        assert seen == [1, 2, 3, 4, 5]
        refreshed = client.get(f"/conversations/{conversation}", headers=auth(token)).json()
        assert [m["ordinal"] for m in refreshed["messages"]] == [1, 2, 3, 4, 5, 6]


@pytest.mark.parametrize("limit", [0, 51, -1])
def test_page_size_is_bounded(engine, limit):
    with api() as client:
        token = issue(client)
        assert (
            client.get("/conversations", params={"limit": limit}, headers=auth(token)).status_code
            == 422
        )


def test_unknown_and_out_of_range_cursor_positions_are_input_errors(engine):
    from datetime import UTC, datetime

    from law_rag_api.conversation_routes import ListCursor, MessageCursor, encode_cursor

    with api() as client:
        token = issue(client)
        owner = UUID(
            client.get("/anonymous-owners/current", headers=auth(token)).json()["owner_id"]
        )
        conversation = create(client, token)
        cursor = encode_cursor(
            ListCursor(owner_id=owner, before_time=datetime.now(UTC), before_id=uuid4())
        )
        assert (
            client.get("/conversations", params={"cursor": cursor}, headers=auth(token)).status_code
            == 422
        )
        cursor = encode_cursor(
            MessageCursor(owner_id=owner, conversation_id=UUID(conversation), after=1, through=2)
        )
        assert (
            client.get(
                f"/conversations/{conversation}", params={"cursor": cursor}, headers=auth(token)
            ).status_code
            == 422
        )
        import base64
        import json

        cursor = base64.urlsafe_b64encode(
            json.dumps(
                {
                    "owner_id": str(owner),
                    "conversation_id": conversation,
                    "after": 1,
                    "through": 2**80,
                }
            ).encode()
        ).decode()
        assert (
            client.get(
                f"/conversations/{conversation}", params={"cursor": cursor}, headers=auth(token)
            ).status_code
            == 422
        )
