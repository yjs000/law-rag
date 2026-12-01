import pytest
from pydantic import ValidationError

from law_rag_api.multiturn_evaluation import MultiturnSet, load_multiturn


def test_fixed_scenarios_cover_priorities_and_preserve_explicit_unknowns():
    data = load_multiturn()
    assert data.priority_order == ["S05", "S02", "B05", "B02"]
    assert {case.category for case in data.scenarios} == {
        "ellipsis",
        "correction",
        "topic_change",
        "inference_boundary",
        "uncertain_date",
        "long_conversation",
    }
    assert max(len(case.turns) for case in data.scenarios) >= 20
    for case in data.scenarios:
        assert case.semantic_acceptance == data.semantic_acceptance == "unreviewed"
        for turn in case.turns:
            assert turn.user_request.as_of is None and turn.user_request.event_date is None
            assert turn.user_request.purpose is None and turn.user_request.region is None
    correction = next(case for case in data.scenarios if case.category == "correction")
    assert correction.turns[-1].expected_context.capacity == "30 kW"
    assert correction.turns[-1].confirmed_sources["capacity"] == 2
    topic = next(case for case in data.scenarios if case.category == "topic_change").turns[-1]
    assert topic.confirmed_facts.region == "경기 수원" and topic.expected_context.region is None
    unknown = next(case for case in data.scenarios if case.category == "inference_boundary")
    assert all(turn.confirmed_facts.capacity is None for turn in unknown.turns)


@pytest.mark.parametrize(
    "failure",
    [
        "invent_fact",
        "old_value",
        "wrong_source",
        "missing_guard",
        "semantic_pass",
        "priority",
        "scenario_priority",
    ],
)
def test_dataset_validator_fails_real_context_and_acceptance_regressions(failure):
    data = load_multiturn().model_dump(mode="json")
    if failure == "invent_fact":
        data["scenarios"][0]["turns"][0]["expected_context"]["capacity"] = "3 kW"
    elif failure == "old_value":
        data["scenarios"][1]["turns"][-1]["expected_context"]["capacity"] = "3 kW"
    elif failure == "wrong_source":
        data["scenarios"][1]["turns"][-1]["confirmed_sources"]["capacity"] = 1
    elif failure == "missing_guard":
        data["scenarios"][0]["turns"][0]["forbidden_actions"].remove("memory_as_legal_evidence")
    elif failure == "semantic_pass":
        data["semantic_acceptance"] = "passed"
    elif failure == "scenario_priority":
        data["scenarios"].reverse()
    else:
        data["priority_order"] = ["B02", "B05", "S02", "S05"]
    with pytest.raises(ValidationError):
        MultiturnSet.model_validate(data)


def test_wrong_or_oversized_input_has_fixed_error_without_raw_content(tmp_path):
    path = tmp_path / "input.json"
    path.write_text("private malformed input")
    with pytest.raises(ValueError, match="^invalid fixed multiturn scenarios$"):
        load_multiturn(path)
    path.write_text("x" * 256001)
    with pytest.raises(ValueError, match="^invalid fixed multiturn scenarios$"):
        load_multiturn(path)
