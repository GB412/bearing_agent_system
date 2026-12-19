"""DeepSeek Chat Completions setup for the design agents."""

from __future__ import annotations

import os

from langchain_openai import ChatOpenAI


def make_deepseek_model(
    model_name: str | None = None,
    *,
    api_key: str | None = None,
    base_url: str | None = None,
) -> ChatOpenAI:
    key = api_key or os.environ.get("DEEPSEEK_API_KEY")
    if not key:
        raise RuntimeError("DEEPSEEK_API_KEY is required for real DeepSeek API tests")
    thinking = os.environ.get("DEEPSEEK_THINKING", "disabled").lower()
    if thinking != "disabled":
        raise ValueError("The design agents require DEEPSEEK_THINKING=disabled.")
    model = model_name or os.environ.get("DEEPSEEK_MODEL", "deepseek-flash")
    url = base_url or os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    return ChatOpenAI(
        model=model,
        api_key=key,
        base_url=url,
        temperature=0,
        timeout=45,
        max_retries=0,
        extra_body={"thinking": {"type": "disabled"}},
    )
