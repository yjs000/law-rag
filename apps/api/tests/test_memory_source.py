from uuid import uuid4

from sqlalchemy import text
from test_anonymous_ownership import api, auth, issue
from test_conversation_routes import create
from test_memory_routes import change, seed


def test_source_is_owned_version_pinned_and_retains_corrected_and_original_text(engine):
    with api() as client:
        token, conversation, memory = seed(client, engine)
        location = f"/conversations/{conversation}/memories/{memory['memory_id']}/source"
        result = client.get(location, params={"version": 1}, headers=auth(token))
        assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
        assert result.json()["original_text"] == "서울"
        assert result.json()["source"] == memory["source"]
        corrected = change(client, token, conversation, memory["memory_id"], 1, "correct", "부산🌞")
        assert corrected.status_code == 200
        second = client.get(location, params={"version": 2}, headers=auth(token)).json()
        assert second["original_text"] == "부산🌞" and second["source"]["end"] == 3
        assert (
            client.get(location, params={"version": 1}, headers=auth(token)).json() == result.json()
        )
        before = client.get(f"/conversations/{conversation}", headers=auth(token)).json()
        for _ in range(2):
            assert (
                client.get(location, params={"version": 2}, headers=auth(token)).status_code == 200
            )
        assert client.get(f"/conversations/{conversation}", headers=auth(token)).json() == before
        assert (
            client.get(location, params={"version": 1}, headers=auth(issue(client))).status_code
            == 404
        )
        assert client.get(location, params={"version": 1}).status_code == 401
        assert client.get(location, params={"version": 3}, headers=auth(token)).status_code == 404
        assert client.get(location, params={"version": 0}, headers=auth(token)).status_code == 422
        other = create(client, token)
        assert (
            client.get(
                location.replace(conversation, other), params={"version": 1}, headers=auth(token)
            ).status_code
            == 404
        )
        assert (
            client.get(
                location.replace(memory["memory_id"], str(uuid4())),
                params={"version": 1},
                headers=auth(token),
            ).status_code
            == 404
        )
        with engine.connect() as connection:
            assert connection.scalar(text("SELECT count(*) FROM chat.runs")) == 0
