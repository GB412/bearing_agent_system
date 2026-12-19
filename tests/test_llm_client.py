import pytest

from bearing_agent_system.llm_client import make_deepseek_model


def test_deepseek_requires_key(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="DEEPSEEK_API_KEY"):
        make_deepseek_model()


def test_deepseek_non_thinking_configuration():
    model = make_deepseek_model(api_key="unit-test-only", model_name="deepseek-flash")
    assert model.model_name == "deepseek-flash"
    assert model.extra_body == {"thinking": {"type": "disabled"}}
