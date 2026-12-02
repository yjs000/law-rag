import asyncio
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from pydantic import SecretStr
from sqlalchemy import text
from test_anonymous_ownership import ORIGIN, api, auth, issue
from test_memory_routes import change, proposal
from test_owned_checkpoints import Channels, config, seed
from test_retrieval import corpus as corpus
from test_retrieval import prepare_scope

from law_rag_api.confirmation_contracts import (
    ConfirmationRequest,
    ConfirmationResponse,
    confirmation_view,
)
from law_rag_api.errors import PublicHTTPError
from law_rag_api.owned_checkpoints import AgentCheckpointState, OwnedCheckpointSaver
from law_rag_api.resume_validation import prepare_resume

NOW = datetime(2026, 11, 30, 14, tzinfo=UTC)


def wait(client, engine, *, request_updates=None, displayed=None, state_status="waiting"):
    token, conversation, execution = seed(client, engine)
    owner = UUID(client.get("/anonymous-owners/current", headers=auth(token)).json()["owner_id"])
    if callable(request_updates):
        request_updates = request_updates(client, engine, token, conversation)
    req = ConfirmationRequest.model_validate(
        {
            "confirmation_id": uuid4(),
            "owner_id": owner,
            "conversation_id": conversation,
            "execution_id": execution,
            "state_version": 1,
            "kind": "fact_check",
            "summary": "합성 설치 조건을 확인해 주세요.",
            "facts": [{"fact_key": "region", "label": "설치 지역", "value": "서울"}],
            "snapshot": {"as_of": date(2026, 11, 30), "fact_versions": {}, "source_versions": {}},
            "created_at": NOW - timedelta(minutes=1),
            **(request_updates or {}),
        }
    )
    saver = OwnedCheckpointSaver(config(), SecretStr("Bearer " + token), conversation, execution)
    entered = []

    def ask(value):
        entered.append("node")
        result = interrupt(displayed if displayed is not None else confirmation_view(req))
        pytest.fail("validation must never resume this node")
        return {"state": result}

    builder = StateGraph(Channels)
    builder.add_node("ask", ask)
    builder.add_edge(START, "ask")
    builder.add_edge("ask", END)
    graph = builder.compile(checkpointer=saver)
    state = AgentCheckpointState(
        conversation_id=conversation,
        execution_id=execution,
        state_version=1,
        status=state_status,
        data={"confirmation": req.model_dump(mode="json")},
    )
    asyncio.run(
        graph.ainvoke({"state": state.model_dump(mode="json")}, saver.config, durability="sync")
    )
    return token, conversation, execution, req, entered


def response(req, **changes):
    return ConfirmationResponse.model_validate(
        {
            "confirmation_id": req.confirmation_id,
            "expected_state_version": req.state_version,
            "request_hash": req.binding_hash(),
            "decision": "confirm",
            **changes,
        }
    )


def prepare(token, conversation, execution, body, **kwargs):
    return asyncio.run(
        prepare_resume(
            config(), SecretStr("Bearer " + token), conversation, execution, body, now=NOW, **kwargs
        )
    )


@pytest.mark.parametrize(
    "decision,edits", [("confirm", {}), ("reject", {}), ("edit", {"region": "부산"})]
)
def test_read_only_candidate_distinguishes_confirm_reject_and_edit_without_execution(
    engine, decision, edits
):
    with api() as client:
        token, conversation, execution, req, entered = wait(client, engine)
        with engine.connect() as connection:
            before = connection.scalar(text("SELECT count(*) FROM chat_checkpoint.checkpoints"))
        for _ in range(2):
            candidate = prepare(
                token, conversation, execution, response(req, decision=decision, edits=edits)
            )
            assert candidate.may_continue_research == (decision == "confirm")
            assert candidate.resolution.revalidation_required == (decision == "edit")
            assert (candidate.resolution.next_action is None) == (decision != "confirm")
            assert candidate.state_version == 1 and candidate.interrupt_id
        assert entered == ["node"]
        with engine.connect() as connection:
            assert (
                connection.scalar(text("SELECT count(*) FROM chat_checkpoint.checkpoints"))
                == before
            )
            assert connection.scalar(text("SELECT count(*) FROM retrieval.provider_budget")) == 0


@pytest.mark.parametrize(
    "change", ["foreign", "execution", "confirmation", "version", "hash", "terminal", "display"]
)
def test_foreign_stale_forged_and_mismatched_decisions_are_not_candidates(engine, change):
    with api() as client:
        kwargs = {"displayed": {"summary": "변조된 표시"}} if change == "display" else {}
        token, conversation, execution, req, entered = wait(client, engine, **kwargs)
        actor = issue(client) if change == "foreign" else token
        run = uuid4() if change == "execution" else execution
        body = response(
            req,
            **(
                {"confirmation_id": uuid4()}
                if change == "confirmation"
                else {"expected_state_version": 2}
                if change == "version"
                else {"request_hash": "f" * 64}
                if change == "hash"
                else {}
            ),
        )
        if change == "terminal":
            with engine.begin() as connection:
                connection.execute(
                    text("""UPDATE chat.runs SET state='cancelled',finished_at=clock_timestamp(),
                    terminal_event=jsonb_build_object('request_id',request_id::text,'event','cancelled')
                    WHERE request_id=:id"""),
                    {"id": execution},
                )
        with pytest.raises(PublicHTTPError) as failure:
            prepare(actor, conversation, run, body)
        assert failure.value.status_code == (404 if change in {"foreign", "execution"} else 409)
        assert entered == ["node"]


@pytest.mark.parametrize("kind", ["expired", "rejected", "cancelled", "completed"])
def test_explicit_expiry_or_resolved_state_blocks_approval_without_default_ttl(engine, kind):
    with api() as client:
        updates = (
            {"expires_at": NOW - timedelta(seconds=1)}
            if kind == "expired"
            else {"state": "rejected"}
            if kind == "rejected"
            else {}
        )
        token, conversation, execution, req, _ = wait(
            client,
            engine,
            request_updates=updates,
            state_status=kind if kind in {"cancelled", "completed"} else "waiting",
        )
        with pytest.raises(PublicHTTPError) as failure:
            prepare(token, conversation, execution, response(req))
        assert failure.value.status_code == 409


def test_missing_or_changed_memory_snapshot_is_not_self_verified(engine):
    with api() as client:
        token, conversation, execution, req, _ = wait(
            client,
            engine,
            request_updates={
                "snapshot": {
                    "as_of": date(2026, 11, 30),
                    "fact_versions": {uuid4(): 1},
                    "source_versions": {},
                }
            },
        )
        with pytest.raises(PublicHTTPError) as failure:
            prepare(token, conversation, execution, response(req))
        assert failure.value.status_code == 409


def test_actual_published_source_boundary_is_checked_and_changed_manifest_blocks_resume(
    corpus, collect
):
    prepare_scope(corpus, collect, include_references=False)
    with corpus.connect() as connection:
        row = connection.execute(
            text("""SELECT p.version_id,p.snapshot_id,encode(s.raw_sha256,'hex') AS hash
            FROM retrieval.published_snapshots p
            JOIN legal.law_snapshots s USING(snapshot_id) LIMIT 1""")
        ).one()
    with api() as client:
        token, conversation, execution, req, _ = wait(
            client,
            corpus,
            request_updates={
                "snapshot": {
                    "as_of": date(2026, 11, 30),
                    "fact_versions": {},
                    "source_versions": {
                        "synthetic-official": {
                            "version_id": row.version_id,
                            "snapshot_id": row.snapshot_id,
                            "raw_sha256": row.hash,
                        }
                    },
                }
            },
        )
        assert prepare(token, conversation, execution, response(req)).may_continue_research
        with corpus.begin() as connection:
            connection.execute(
                text("DELETE FROM retrieval.published_snapshots WHERE version_id=:id"),
                {"id": row.version_id},
            )
        with pytest.raises(PublicHTTPError) as failure:
            prepare(token, conversation, execution, response(req))
        assert failure.value.status_code == 409


def memory_request(client, engine, token, conversation):
    body = proposal(engine, str(conversation))
    item = client.post(
        f"/conversations/{conversation}/memories",
        json=body,
        headers=auth(token) | {"Origin": ORIGIN},
    ).json()
    memory = UUID(item["memory_id"])
    return {
        "facts": [
            {
                "fact_key": "region",
                "label": "지역",
                "value": "서울",
                "memory_id": memory,
                "memory_version": 1,
            }
        ],
        "snapshot": {
            "as_of": date(2026, 11, 30),
            "fact_versions": {memory: 1},
            "source_versions": {},
        },
    }


@pytest.mark.parametrize("action", ["correct", "retract"])
def test_actual_memory_change_invalidates_pending_confirmation(engine, action):
    with api() as client:
        token, conversation, execution, req, _ = wait(
            client, engine, request_updates=memory_request
        )
        assert prepare(token, conversation, execution, response(req)).may_continue_research
        result = change(
            client,
            token,
            conversation,
            str(req.facts[0].memory_id),
            1,
            action,
            "부산" if action == "correct" else None,
        )
        assert result.status_code == 200
        with pytest.raises(PublicHTTPError) as failure:
            prepare(token, conversation, execution, response(req))
        assert failure.value.status_code == 409


def test_memory_from_another_owned_conversation_is_not_a_confirmation_snapshot(engine):
    with api() as client:

        def foreign(client, engine, _token, _conversation):
            other_token, other, _ = seed(client, engine)
            return memory_request(client, engine, other_token, other)

        token, conversation, execution, req, _ = wait(client, engine, request_updates=foreign)
        with pytest.raises(PublicHTTPError) as failure:
            prepare(token, conversation, execution, response(req))
        assert failure.value.status_code == 409
