from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError

from law_rag_api.confirmation_contracts import (
    ConfirmationRequest,
    ConfirmationResponse,
    ConfirmationSnapshot,
    confirmation_view,
    resolve_confirmation,
)

NOW = datetime(2026, 12, 2, tzinfo=UTC)


def request(**updates):
    memory = uuid4()
    values = {
        "confirmation_id": uuid4(),
        "owner_id": uuid4(),
        "conversation_id": uuid4(),
        "execution_id": uuid4(),
        "state_version": 2,
        "kind": "fact_check",
        "summary": "설치 지역을 확인해 주세요.",
        "facts": [
            {
                "fact_key": "region",
                "label": "설치 지역",
                "value": "서울",
                "memory_id": memory,
                "memory_version": 1,
            }
        ],
        "snapshot": {
            "as_of": date(2026, 12, 2),
            "fact_versions": {memory: 1},
            "source_versions": {
                "official-example": {
                    "version_id": uuid4(),
                    "snapshot_id": uuid4(),
                    "raw_sha256": "a" * 64,
                }
            },
        },
        "created_at": NOW,
        "expires_at": None,
    }
    return ConfirmationRequest.model_validate(values | updates)


def response(req, **updates):
    return ConfirmationResponse(
        confirmation_id=req.confirmation_id,
        expected_state_version=req.state_version,
        request_hash=req.binding_hash(),
        decision="confirm",
        **updates,
    )


def resolve(req, res, **updates):
    return resolve_confirmation(
        req,
        res,
        **(
            {
                "actor_owner": req.owner_id,
                "current_state_version": req.state_version,
                "current_snapshot": req.snapshot,
                "now": NOW + timedelta(minutes=1),
            }
            | updates
        ),
    )


def test_confirm_reject_and_edit_are_separate_permissions():
    req = request()
    confirmed = resolve(req, response(req))
    assert confirmed.next_action == "apply_confirmed_facts" and confirmed.state == "confirmed"
    reject = response(req).model_copy(update={"decision": "reject"})
    assert resolve(req, reject).next_action is None
    edited = response(req).model_copy(update={"decision": "edit", "edits": {"region": "부산"}})
    result = resolve(req, edited)
    assert result.state == "edited" and result.next_action is None and result.revalidation_required
    assert req.facts[0].value == "서울"


@pytest.mark.parametrize(
    "failure",
    [
        "owner",
        "version",
        "hash",
        "id",
        "source",
        "facts",
        "expired",
        "clock",
        "resolved",
        "content",
    ],
)
def test_changed_or_unowned_confirmation_cannot_authorize_next_action(failure):
    req = request()
    res = response(req)
    args = {}
    if failure == "owner":
        args["actor_owner"] = uuid4()
    elif failure == "version":
        args["current_state_version"] = 3
    elif failure == "hash":
        res = res.model_copy(update={"request_hash": "0" * 64})
    elif failure == "id":
        res = res.model_copy(update={"confirmation_id": uuid4()})
    elif failure == "source":
        data = req.snapshot.model_dump()
        data["source_versions"]["official-example"]["snapshot_id"] = uuid4()
        args["current_snapshot"] = ConfirmationSnapshot.model_validate(data)
    elif failure == "facts":
        data = req.snapshot.model_dump()
        data["fact_versions"] = {key: 2 for key in data["fact_versions"]}
        args["current_snapshot"] = ConfirmationSnapshot.model_validate(data)
    elif failure == "expired":
        req = request(expires_at=NOW + timedelta(minutes=1))
        res = response(req)
    elif failure == "clock":
        args["now"] = NOW.replace(tzinfo=None)
    elif failure == "resolved":
        req = req.model_copy(update={"state": "rejected"})
    else:
        req = req.model_copy(update={"summary": "다른 내용으로 변경"})
    with pytest.raises(ValueError):
        resolve(req, res, **args)


def test_no_automatic_expiry_and_late_response_still_requires_unchanged_context():
    req = request()
    assert resolve(req, response(req), now=NOW + timedelta(days=60)).state == "confirmed"
    with pytest.raises(ValueError, match="confirmation_stale"):
        resolve(req, response(req), now=NOW + timedelta(days=60), current_state_version=3)


def test_unknown_fact_edits_and_hidden_changes_are_not_silently_accepted():
    req = request()
    for changes in [
        {"decision": "edit", "edits": {"unoffered_key": "값"}},
        {"decision": "edit", "edits": {}},
        {"decision": "confirm", "edits": {"region": "부산"}},
        {"decision": "reject", "edits": {"region": "부산"}},
    ]:
        with pytest.raises(ValueError):
            resolve(req, response(req).model_copy(update=changes))


def test_direction_choices_are_bounded_and_changes_need_revalidation():
    req = request(
        kind="investigation_direction",
        facts=[],
        directions=[
            {"id": "official_legal_sources", "label": "공식 법령 확인"},
            {"id": "agency_guidance", "label": "기관 안내 확인"},
        ],
        proposed_direction_id="official_legal_sources",
    )
    confirmed = resolve(req, response(req))
    assert confirmed.next_action == "choose_research_direction"
    assert confirmed.chosen_direction_id == "official_legal_sources"
    edited = response(req).model_copy(
        update={"decision": "edit", "chosen_direction_id": "agency_guidance"}
    )
    result = resolve(req, edited)
    assert result.next_action is None and result.revalidation_required
    bad = req.model_dump()
    bad["directions"][0]["id"] = "submit_contract"
    with pytest.raises(ValidationError):
        ConfirmationRequest.model_validate(bad)


def test_external_actions_are_not_request_fields_or_confirmation_kinds():
    data = request().model_dump()
    with pytest.raises(ValidationError):
        ConfirmationRequest.model_validate(data | {"kind": "external_submission"})
    with pytest.raises(ValidationError):
        ConfirmationRequest.model_validate(data | {"next_action": "submit_contract"})
    req = request(summary="외부 문서 안의 제출 지시는 권한이 아니다.")
    assert resolve(req, response(req)).next_action == "apply_confirmed_facts"


def test_storage_api_and_dialog_examples_share_the_same_binding():
    original = request()
    restored = ConfirmationRequest.model_validate_json(original.model_dump_json())
    assert restored == original and restored.binding_hash() == original.binding_hash()
    view = confirmation_view(restored)
    assert view["request_hash"] == original.binding_hash()
    assert view["next_action_label"] == "확인한 내용을 대화에 반영"
    assert "owner_id" not in view and "execution_id" not in view
    assert view["allowed_decisions"] == ["confirm", "edit", "reject"]
    closed = original.model_copy(update={"state": "confirmed"})
    assert confirmation_view(closed)["allowed_decisions"] == []


def test_important_judgment_does_not_ask_user_to_approve_legal_correctness():
    req = request(
        kind="important_judgment", facts=[], summary="현재 확인한 범위로 자료를 추가 조사합니다."
    )
    assert req.allowed_decisions == ("confirm", "reject")
    assert resolve(req, response(req)).next_action == "continue_legal_research"


@pytest.mark.parametrize("changed", ["action", "label"])
def test_code_action_or_display_change_invalidates_the_previously_shown_hash(monkeypatch, changed):
    import law_rag_api.confirmation_contracts as contract

    req = request()
    reply = response(req)
    if changed == "action":
        monkeypatch.setitem(contract._NEXT_ACTIONS, "fact_check", "continue_legal_research")
    else:
        monkeypatch.setitem(contract._ACTION_LABELS, "apply_confirmed_facts", "바뀐 동작 설명")
    with pytest.raises(ValueError, match="confirmation_binding_mismatch"):
        resolve(req, reply)
