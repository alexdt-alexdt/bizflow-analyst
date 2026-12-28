"""兼容 OpenAI Chat Completions 接口的大模型客户端。"""

from __future__ import annotations

import base64
import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import httpx


class LLMError(RuntimeError):
    pass


def load_dotenv(path: Path = Path(".env")) -> None:
    """读取当前目录下的 .env，已存在的环境变量优先。"""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip("'\""))


@dataclass
class LLMConfig:
    api_key: str
    base_url: str
    model: str
    vision_model: str
    vision: bool = True
    timeout: float = 300.0
    max_tokens: int | None = None
    reasoning_effort: str | None = None
    fast_model: str | None = None
    concurrency: int = 4

    @classmethod
    def from_env(cls) -> "LLMConfig":
        load_dotenv()
        key = os.environ.get("BIZFLOW_API_KEY") or os.environ.get("OPENAI_API_KEY")
        if not key:
            raise LLMError("未配置大模型密钥。请设置环境变量 BIZFLOW_API_KEY（或 OPENAI_API_KEY）。")
        base = os.environ.get("BIZFLOW_BASE_URL") or os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1"
        model = os.environ.get("BIZFLOW_MODEL") or os.environ.get("OPENAI_MODEL")
        if not model:
            raise LLMError("未配置模型名称。请设置环境变量 BIZFLOW_MODEL。")
        mt = os.environ.get("BIZFLOW_MAX_TOKENS")
        return cls(
            api_key=key,
            base_url=base.rstrip("/"),
            model=model,
            vision_model=os.environ.get("BIZFLOW_VISION_MODEL") or model,
            vision=os.environ.get("BIZFLOW_VISION", "1") not in ("0", "false", "no"),
            timeout=float(os.environ.get("BIZFLOW_TIMEOUT", "300")),
            max_tokens=int(mt) if mt else None,
            reasoning_effort=os.environ.get("BIZFLOW_REASONING_EFFORT") or None,
            fast_model=os.environ.get("BIZFLOW_FAST_MODEL") or None,
            concurrency=max(1, int(os.environ.get("BIZFLOW_CONCURRENCY") or 4)),
        )


def image_part(png: bytes) -> dict:
    return {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png).decode()}}


def parse_json(text: str) -> dict:
    text = text.strip()
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except json.JSONDecodeError as exc:
                raise LLMError(f"模型返回的内容不是有效 JSON：{exc}") from exc
        raise LLMError("模型没有返回 JSON 内容")


class LLMClient:
    def __init__(self, config: LLMConfig, transport: httpx.BaseTransport | None = None):
        self.config = config
        self.http = httpx.Client(timeout=config.timeout, transport=transport)
        self.json_mode = True
        self.log: Callable[[str], None] | None = None

    def _note(self, msg: str) -> None:
        if self.log:
            self.log(msg)

    def chat(self, messages: list[dict], *, json_output: bool = False, vision: bool = False,
             fast: bool = False) -> str:
        model = self.config.vision_model if vision else self.config.model
        if fast and self.config.fast_model:
            model = self.config.fast_model
        body: dict = {
            "model": model,
            "messages": messages,
            "temperature": 0.2,
        }
        if self.config.reasoning_effort:
            body["reasoning_effort"] = self.config.reasoning_effort
        if self.config.max_tokens:
            body["max_tokens"] = self.config.max_tokens
        if json_output and self.json_mode:
            body["response_format"] = {"type": "json_object"}
        url = f"{self.config.base_url}/chat/completions"
        headers = {"Authorization": f"Bearer {self.config.api_key}"}
        last = ""
        for attempt in range(4):
            try:
                resp = self.http.post(url, json=body, headers=headers)
            except httpx.HTTPError as exc:
                last = str(exc)
                self._note(f"请求失败（{exc}），第 {attempt + 1} 次重试")
                time.sleep(2 ** attempt)
                continue
            if resp.status_code == 400 and "reasoning_effort" in body and "reasoning" in resp.text:
                body.pop("reasoning_effort")
                continue
            if resp.status_code == 400 and "response_format" in body and "response_format" in resp.text:
                self.json_mode = False
                body.pop("response_format")
                continue
            if resp.status_code == 400 and "temperature" in body and "temperature" in resp.text:
                body.pop("temperature")
                continue
            if resp.status_code in (408, 429) or resp.status_code >= 500:
                last = f"HTTP {resp.status_code}: {resp.text[:300]}"
                self._note(f"接口返回 HTTP {resp.status_code}，第 {attempt + 1} 次重试")
                time.sleep(2 ** attempt)
                continue
            if resp.status_code >= 400:
                raise LLMError(f"大模型接口返回 HTTP {resp.status_code}：{resp.text[:500]}")
            data = resp.json()
            try:
                choice = data["choices"][0]
                content = choice["message"]["content"]
            except (KeyError, IndexError, TypeError) as exc:
                raise LLMError(f"无法解析大模型响应：{str(data)[:300]}") from exc
            if choice.get("finish_reason") == "length":
                raise LLMError("模型输出被截断。请调大 BIZFLOW_MAX_TOKENS 或换用输出上限更高的模型。")
            if isinstance(content, list):
                content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
            return content or ""
        raise LLMError(f"调用大模型失败：{last}")

    def chat_json(self, messages: list[dict], *, fast: bool = False) -> dict:
        started = time.monotonic()
        text = self.chat(messages, json_output=True, fast=fast)
        try:
            res = parse_json(text)
        except LLMError:
            self._note("模型返回的 JSON 无效，正在重试")
            retry = messages + [{"role": "assistant", "content": text},
                                {"role": "user", "content": "上面的输出不是合法 JSON。请只输出一个合法的 JSON 对象。"}]
            res = parse_json(self.chat(retry, json_output=True, fast=fast))
        self._note(f"  模型响应用时 {time.monotonic() - started:.0f} 秒")
        return res
