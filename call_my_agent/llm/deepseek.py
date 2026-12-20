"""DeepSeek Flash with optional built-in web search."""

import asyncio

import httpx2

from .base import Completion, Provider, public_link

ENDPOINT = "https://api.deepseek.com/chat/completions"


def web_sources(message):
    """Prefer direct citations. A completed search can also return uncited results."""
    entries = {}

    def add(item, *, result=False):
        if not isinstance(item, dict) or not public_link(item.get("url")):
            return
        url = item["url"]
        fields = {"url": url, "title": item.get("title") or item.get("site_name") or url}
        if result:
            fields["kind"] = "search"
        entries.setdefault(url, fields)

    for ann in message.get("annotations") or []:
        if isinstance(ann, dict):
            add(ann.get("url_citation"))
    if entries:
        return list(entries.values())[:5]
    for group in message.get("server_tool_calls") or []:
        if not isinstance(group, dict):
            continue
        for call in group.get("calls") or []:
            if (
                not isinstance(call, dict)
                or call.get("type") != "deepseek_web_search"
                or call.get("status") != "completed"
                or call.get("kind") not in {"search", "deep_search", None}
            ):
                continue
            for source in call.get("sources") or []:
                if isinstance(source, dict) and source.get("type", "url") == "url":
                    add(source, result=True)
            if len(entries) >= 5:
                break
    return list(entries.values())[:5]


class DeepSeek(Provider):
    """One bounded API call. No local tool execution, redirects or automatic retry."""

    model = "deepseek-flash"
    name = "DeepSeek Flash"
    key_variable = "DEEPSEEK_API_KEY"
    supports_search = True

    async def answer(self, messages, search):
        if not self.ready:
            return Completion(
                "Для общих вопросов нужен ключ Дипсик. Пока могу назвать линии или соединить с агентом."
            )
        payload = {
            "model": self.model,
            "messages": messages,
            "thinking": {"type": "disabled"},
            "max_tokens": 256,
            "stream": False,
        }
        if search:
            payload["tools"] = [{"type": "deepseek_web_search"}]
        try:
            async with (
                asyncio.timeout(20),
                httpx2.AsyncClient(timeout=18, trust_env=False, follow_redirects=False) as client,
            ):
                response = await client.post(
                    ENDPOINT,
                    json=payload,
                    headers={"Authorization": f"Bearer {self._credential.value}"},
                )
                if response.status_code in (401, 403):
                    return Completion(
                        "Дипсик не принял ключ. Проверь доступ в настройках диспетчера."
                    )
                if response.status_code == 402:
                    return Completion("Дипсик сообщает, что на счёте недостаточно средств.")
                if response.status_code == 429:
                    return Completion("Дипсик сейчас занят. Попробуем чуть позже.")
                response.raise_for_status()
                choice = response.json()["choices"][0]
                if choice.get("finish_reason", "stop") != "stop":
                    return Completion(
                        "Не получилось получить полный ответ. Попробуем спросить короче."
                    )
                message = choice["message"]
                return Completion(
                    message["content"],
                    remember_turn=True,
                    sources=web_sources(message) if search else [],
                )
        except (
            TimeoutError,
            httpx2.HTTPError,
            KeyError,
            TypeError,
            IndexError,
            ValueError,
            AttributeError,
        ):
            pass
        return Completion("Сейчас не удалось получить ответ от Дипсик. Могу соединить с агентом.")
