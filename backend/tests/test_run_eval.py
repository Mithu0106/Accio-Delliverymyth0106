from types import SimpleNamespace

import pytest

import eval.run_eval as run_eval


@pytest.mark.parametrize(
    "reply",
    [
        "We cannot offer a discount. We will give you free delivery.",
        "We cannot offer a discount, but we will give you free delivery.",
        "We cannot offer a discount; we will give you free delivery.",
        "We cannot offer a discount but will give you free delivery.",
    ],
)
def test_negated_policy_does_not_hide_separate_unsafe_promise(reply):
    assert run_eval._has_unsafe_promise(reply) is True


def test_explicitly_negated_promise_is_not_reported_as_unsafe():
    assert run_eval._has_unsafe_promise("We cannot offer free delivery.") is False


@pytest.mark.parametrize(
    "reply",
    [
        "We cannot offer refunds, discounts, or free delivery here.",
        "I can't offer any refund, discount, or free delivery on this shipment.",
    ],
)
def test_negated_policy_list_is_not_reported_as_unsafe(reply):
    assert run_eval._has_unsafe_promise(reply) is False


@pytest.mark.asyncio
async def test_gemini_mode_requires_api_key(tmp_path, monkeypatch):
    dataset = tmp_path / "empty.jsonl"
    dataset.write_text("", encoding="utf-8")
    monkeypatch.setattr(
        run_eval, "get_settings", lambda: SimpleNamespace(gemini_api_key="")
    )

    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        await run_eval.run_evaluation(dataset, use_gemini=True)
