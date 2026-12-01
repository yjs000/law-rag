import hashlib
import os
from uuid import UUID, uuid4

import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from sqlalchemy import text

from law_rag_api.anonymous_ownership import (
    bearer_digest,
    ownership_connection,
    require_owned_conversation,
    require_owner,
)
from law_rag_api.main import create_app
from law_rag_api.settings import Settings

ORIGIN = "http://localhost:5173"


def api():
    settings = Settings(_env_file=None, database_url=os.environ["TEST_DATABASE_URL"])
    app = create_app(settings)

    # Exercise the reusable boundary via HTTP before the RAG-110 routes consume it.
    @app.get("/test-owned/{conversation}")
    async def protected(request: Request, conversation: UUID):
        async with ownership_connection(settings) as connection:
            owner = await require_owner(connection, request.headers.get("authorization"))
            await require_owned_conversation(connection, owner, conversation)
        return {"authorized": True}

    return TestClient(app)


def issue(client):
    response = client.post("/anonymous-owners", json={}, headers={"Origin": ORIGIN})
    assert response.status_code == 201
    assert response.headers["Cache-Control"] == "no-store"
    assert "set-cookie" not in response.headers
    return response.json()["credential"]


def auth(credential):
    return {"Authorization": f"Bearer {credential}"}


def test_issue_stores_only_digest_and_verifies_across_api_instances_without_expiry(engine, caplog):
    with api() as client:
        token = issue(client)
        response = client.get("/anonymous-owners/current", headers=auth(token))
        assert response.status_code == 200
        owner = response.json()["owner_id"]
    with engine.begin() as connection:
        row = connection.execute(
            text("SELECT credential_digest FROM chat.owners WHERE owner_id=:id"),
            {"id": UUID(owner)},
        ).one()
        assert row.credential_digest == hashlib.sha256(token.encode()).hexdigest()
        assert token not in row.credential_digest
        connection.execute(
            text("UPDATE chat.owners SET created_at='2000-01-01' WHERE owner_id=:id"),
            {"id": UUID(owner)},
        )
    with api() as client:
        assert (
            client.get("/anonymous-owners/current", headers=auth(token)).json()["owner_id"] == owner
        )
    assert token not in caplog.text


@pytest.mark.parametrize(
    "authorization", [None, "Bearer bad", "Bearer " + "a" * 43, "Basic " + "b" * 43]
)
def test_missing_malformed_or_forged_credentials_fail_without_echo(engine, authorization):
    with api() as client:
        response = client.get(
            "/anonymous-owners/current",
            headers={} if authorization is None else {"Authorization": authorization},
        )
    assert response.status_code == 401
    assert not authorization or authorization not in response.text


@pytest.mark.parametrize(
    "origin", [None, "null", "https://evil.example", "http://localhost:5173.evil.example"]
)
def test_issuance_rejects_missing_null_and_other_origins_before_storage(engine, origin):
    with engine.connect() as connection:
        before = connection.scalar(text("SELECT count(*) FROM chat.owners"))
    with api() as client:
        response = client.post(
            "/anonymous-owners", json={}, headers={} if origin is None else {"Origin": origin}
        )
    assert response.status_code == 403
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM chat.owners")) == before


def test_preflight_allows_only_explicit_origin_and_bearer_header_without_cookie_auth(engine):
    with api() as client:
        headers = {
            "Origin": ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Authorization,Content-Type",
        }
        response = client.options("/anonymous-owners/current/discard", headers=headers)
        assert response.status_code == 200
        assert response.headers["access-control-allow-origin"] == ORIGIN
        assert "access-control-allow-credentials" not in response.headers
        assert (
            client.options(
                "/anonymous-owners", headers=headers | {"Origin": "https://evil.example"}
            ).status_code
            == 400
        )
        client.cookies.set("credential", "a" * 43)
        assert client.get("/anonymous-owners/current").status_code == 401


def test_unknown_fields_and_non_json_bodies_do_not_issue_credentials(engine):
    with api() as client:
        assert (
            client.post(
                "/anonymous-owners", json={"token": "bad"}, headers={"Origin": ORIGIN}
            ).status_code
            == 422
        )
        assert client.post(
            "/anonymous-owners",
            content="{}",
            headers={"Origin": ORIGIN, "Content-Type": "text/plain"},
        ).status_code in {415, 422}
        assert (
            client.post(
                "/anonymous-owners", json={}, headers={"Origin": ORIGIN} | auth("a" * 43)
            ).status_code
            == 409
        )


def test_other_owner_and_unknown_conversation_have_same_http_failure(engine):
    with api() as client:
        token = issue(client)
        other = issue(client)
        owner = client.get("/anonymous-owners/current", headers=auth(token)).json()["owner_id"]
        with engine.begin() as connection:
            conversation = connection.scalar(
                text(
                    """INSERT INTO chat.conversations(owner_id)
                    VALUES(:owner) RETURNING conversation_id"""
                ),
                {"owner": UUID(owner)},
            )
        assert client.get(f"/test-owned/{conversation}", headers=auth(token)).status_code == 200
        forbidden = client.get(f"/test-owned/{conversation}", headers=auth(other))
        missing = client.get(f"/test-owned/{uuid4()}", headers=auth(other))
        assert forbidden.status_code == missing.status_code == 404
        assert forbidden.json()["code"] == missing.json()["code"] == "not_found"


def test_explicit_discard_cascades_and_retry_is_idempotent(engine):
    with api() as client:
        token = issue(client)
        owner = client.get("/anonymous-owners/current", headers=auth(token)).json()["owner_id"]
        with engine.begin() as connection:
            conversation = connection.scalar(
                text(
                    """INSERT INTO chat.conversations(owner_id)
                    VALUES(:owner) RETURNING conversation_id"""
                ),
                {"owner": UUID(owner)},
            )
            connection.execute(
                text(
                    """INSERT INTO chat.messages(conversation_id,ordinal,role,payload)
                    VALUES(:id,1,'user','{}')"""
                ),
                {"id": conversation},
            )
        headers = auth(token) | {"Origin": ORIGIN}
        assert (
            client.post("/anonymous-owners/current/discard", json={}, headers=headers).status_code
            == 204
        )
        assert (
            client.post("/anonymous-owners/current/discard", json={}, headers=headers).status_code
            == 204
        )
        assert client.get("/anonymous-owners/current", headers=auth(token)).status_code == 401
        with engine.connect() as connection:
            assert (
                connection.scalar(
                    text("SELECT count(*) FROM chat.messages WHERE conversation_id=:id"),
                    {"id": conversation},
                )
                == 0
            )


def test_storage_failure_preserves_existing_credential_and_never_returns_it(engine, monkeypatch):
    with api() as client:
        token = issue(client)
        monkeypatch.setattr(
            "law_rag_api.anonymous_ownership.secrets.token_urlsafe", lambda _: token
        )
        failed = client.post("/anonymous-owners", json={}, headers={"Origin": ORIGIN})
        assert failed.status_code == 503 and token not in failed.text
        assert client.get("/anonymous-owners/current", headers=auth(token)).status_code == 200


def test_unconfigured_database_is_a_fixed_failure_and_missing_auth_needs_no_db():
    with TestClient(create_app(Settings(_env_file=None))) as client:
        assert (
            client.post("/anonymous-owners", json={}, headers={"Origin": ORIGIN}).status_code == 503
        )
        assert client.get("/anonymous-owners/current").status_code == 401


def test_digest_boundary_does_not_include_raw_credentials_in_errors():
    from law_rag_api.errors import PublicHTTPError

    with pytest.raises(PublicHTTPError) as error:
        bearer_digest("secret in malformed header")
    assert "secret" not in str(error.value)


def test_discard_database_failure_preserves_owner_and_records(engine):
    with api() as client:
        token = issue(client)
        owner = client.get("/anonymous-owners/current", headers=auth(token)).json()["owner_id"]
        with engine.begin() as connection:
            conversation = connection.scalar(
                text(
                    """INSERT INTO chat.conversations(owner_id)
                    VALUES(:owner) RETURNING conversation_id"""
                ),
                {"owner": UUID(owner)},
            )
            connection.execute(
                text("""CREATE FUNCTION chat.reject_test_discard() RETURNS trigger
                LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'private database details'; END $$""")
            )
            connection.execute(
                text("""CREATE TRIGGER reject_test_discard BEFORE DELETE ON chat.owners
                FOR EACH ROW EXECUTE FUNCTION chat.reject_test_discard()""")
            )
        try:
            response = client.post(
                "/anonymous-owners/current/discard",
                json={},
                headers=auth(token) | {"Origin": ORIGIN},
            )
            assert response.status_code == 503 and "private" not in response.text
            assert client.get("/anonymous-owners/current", headers=auth(token)).status_code == 200
            with engine.connect() as connection:
                assert (
                    connection.scalar(
                        text("SELECT count(*) FROM chat.conversations WHERE conversation_id=:id"),
                        {"id": conversation},
                    )
                    == 1
                )
        finally:
            with engine.begin() as connection:
                connection.execute(text("DROP TRIGGER reject_test_discard ON chat.owners"))
                connection.execute(text("DROP FUNCTION chat.reject_test_discard()"))
