"""AI-powered content generation service."""
# ruff: noqa: RUF001

from __future__ import annotations

from typing import Any

import httpx
import structlog

from common.reviews import _normalize_chat_completions_url, review_reply_prompt

LOGGER = structlog.get_logger(__name__)


class AiService:
    """LLM-powered service for generating product content and review replies."""

    def __init__(
        self,
        api_url: str,
        api_key: str,
        model: str = "gpt-4o-mini",
        *,
        allow_empty_key: bool = False,
        timeout: float = 60.0,
    ) -> None:
        self.api_url = _normalize_chat_completions_url(api_url)
        self.api_key = api_key.strip()
        self.model = model
        self.allow_empty_key = allow_empty_key
        self._client = httpx.Client(timeout=timeout)

    def close(self) -> None:
        self._client.close()

    def _available(self) -> bool:
        if not self.api_url:
            return False
        return True if self.allow_empty_key else bool(self.api_key)

    def _call(self, system: str, user: str) -> str | None:
        if not self._available():
            return None
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        try:
            resp = self._client.post(
                self.api_url,
                headers=headers,
                json={
                    "model": self.model,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": user},
                    ],
                    "temperature": 0.7,
                    "max_tokens": 1000,
                },
            )
            resp.raise_for_status()
            data: dict[str, Any] = resp.json()
            content: str | None = data.get("choices", [{}])[0].get("message", {}).get("content")
            return content
        except Exception:
            LOGGER.exception("ai_service_call_failed", model=self.model)
            return None

    def generate_description(self, name: str, brand: str, category: str) -> str | None:
        """Generate an SEO-optimized product description."""
        system = (
            "Ты — эксперт по SEO-оптимизации карточек товаров на "
            "Wildberries, Ozon и Яндекс Маркете."
        )
        user = (
            f"Напиши SEO-оптимизированное описание товара на русском языке.\n"
            f"Название: {name}\nБренд: {brand}\nКатегория: {category}\n\n"
            f"Описание должно быть 3-5 предложений, содержать ключевые слова,"
            f" преимущества товара и призыв к покупке."
        )
        return self._call(system, user)

    def generate_review_reply(self, review_text: str, rating: int) -> str | None:
        """Generate a polite reply to a customer review."""
        system, user = review_reply_prompt(rating=rating, text=review_text)
        return self._call(system, user)
