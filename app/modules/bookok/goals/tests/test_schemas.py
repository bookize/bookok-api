"""연간 목표 요청 검증: 정수 1~1000만 받는다."""

import pytest
from pydantic import ValidationError

from app.modules.bookok.goals.schemas import GoalItem, GoalListResponse, SetGoalRequest


@pytest.mark.parametrize("value", [1, 12, 365, 1000])
def test_target_count_ok(value) -> None:
    assert SetGoalRequest.model_validate({"targetCount": value}).target_count == value


@pytest.mark.parametrize("value", [0, -1, 1001, 12.5, 12.0, "12", True, False, None, [12]])
def test_target_count_rejected(value) -> None:
    with pytest.raises(ValidationError) as exc:
        SetGoalRequest.model_validate({"targetCount": value})
    assert {str(e["loc"][-1]) for e in exc.value.errors()} == {"targetCount"}


def test_target_count_is_required() -> None:
    with pytest.raises(ValidationError):
        SetGoalRequest.model_validate({})


def test_response_fields_are_camel_case() -> None:
    body = GoalListResponse(items=[GoalItem(year=2026, target_count=12, read_count=3)])
    assert body.model_dump(by_alias=True) == {
        "items": [{"year": 2026, "targetCount": 12, "readCount": 3}]
    }
