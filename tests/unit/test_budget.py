from app import budget
from app.main import ChatRequest


def test_utf8_estimate_and_most_expensive_provider(monkeypatch):
    monkeypatch.setitem(budget.MODELS, "default", {
        "primary": {"input_usd_per_million": "0.1", "output_usd_per_million": "0.2"},
        "backup": {"input_usd_per_million": "0.3", "output_usd_per_million": "0.4"},
    })
    body = ChatRequest(messages=[{"role": "user", "content": "é"}], max_tokens=1)
    assert budget.estimate(body) == 4
    assert budget.cost("default", "primary", 1, 1) == 1


def test_unusable_usage_retains_reservation():
    body = ChatRequest(messages=[{"role": "user", "content": "Hi"}])
    for result in [{}, {"usage": None}, {"usage": {"prompt_tokens": -1}},
                   {"usage": {"prompt_tokens": True, "completion_tokens": 2}}]:
        assert budget.actual_cost(body, result) is None
