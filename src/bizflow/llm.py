"""兼容 OpenAI Chat Completions 接口的大模型客户端。"""

from __future__ import annotations

import base64
import json
import os
import re
import threading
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
    stream: bool = True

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
            stream=os.environ.get("BIZFLOW_STREAM", "1") not in ("0", "false", "no"),
        )

    def effort(self, model: str, light: bool = False) -> str | None:
        """按步骤选择思考强度：主要分析用配置值或 medium，轻量步骤用 low。"""
        base = (self.reasoning_effort or "").strip().lower()
        if base in ("off", "none", "0"):
            return None
        if not base:
            if not _reasons(self.base_url, model):
                return None
            base = "medium"
        if light and base in ("medium", "high", "xhigh", "max"):
            return "low"
        return base


def _reasons(base_url: str, model: str) -> bool:
    m = model.lower()
    return "generativelanguage.googleapis.com" in base_url or bool(re.search(r"gemini|gpt-5|(^|/)o[134](-|$)", m))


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
        self.stream = config.stream
        self.no_effort: set[str] = set()
        self.log: Callable[[str], None] | None = None
        self.progress: Callable[[str | None], None] | None = None
        self._ticking = threading.Lock()

    def _note(self, msg: str) -> None:
        if self.log:
            self.log(msg)

    def _post(self, url: str, body: dict, headers: dict, state: dict) -> tuple[int, str, dict | None]:
        if not body.get("stream"):
            resp = self.http.post(url, json=body, headers=headers)
            return resp.status_code, resp.text, resp.json() if resp.status_code < 400 else None
        with self.http.stream("POST", url, json=body, headers=headers) as resp:
            if resp.status_code >= 400:
                return resp.status_code, resp.read().decode("utf-8", "replace"), None
            if "event-stream" not in resp.headers.get("content-type", ""):
                raw = resp.read().decode("utf-8", "replace")
                return resp.status_code, raw, json.loads(raw)
            parts, finish, seen = [], None, False
            for line in resp.iter_lines():
                if not line.startswith("data:"):
                    continue
                chunk = line[5:].strip()
                if not chunk or chunk == "[DONE]":
                    continue
                try:
                    data = json.loads(chunk)
                except json.JSONDecodeError:
                    continue
                if data.get("error"):
                    raise LLMError(f"大模型接口返回错误：{str(data['error'])[:500]}")
                for choice in data.get("choices") or []:
                    seen = True
                    delta = choice.get("delta") or choice.get("message") or {}
                    text = delta.get("content") or ""
                    if isinstance(text, list):
                        text = "".join(p.get("text", "") for p in text if isinstance(p, dict))
                    parts.append(text)
                    state["chars"] += len(text)
                    finish = choice.get("finish_reason") or finish
            if not seen:
                return resp.status_code, "", {}
            return resp.status_code, "", {"choices": [{"message": {"content": "".join(parts)},
                                                       "finish_reason": finish}]}

    def chat(self, messages: list[dict], *, json_output: bool = False, vision: bool = False,
             fast: bool = False) -> str:
        cfg = self.config
        model = cfg.vision_model if vision else cfg.model
        if cfg.fast_model and (fast or (vision and cfg.vision_model == cfg.model)):
            model = cfg.fast_model
        body: dict = {
            "model": model,
            "messages": messages,
            "temperature": 0.2,
        }
        effort = cfg.effort(model, light=fast or vision)
        if effort and model not in self.no_effort:
            body["reasoning_effort"] = effort
        if cfg.max_tokens:
            body["max_tokens"] = cfg.max_tokens
        if json_output and self.json_mode:
            body["response_format"] = {"type": "json_object"}
        if self.stream:
            body["stream"] = True
        url = f"{cfg.base_url}/chat/completions"
        headers = {"Authorization": f"Bearer {cfg.api_key}"}
        state = {"chars": 0}
        stop = threading.Event()
        ticker = None
        if self.progress and not vision and self._ticking.acquire(blocking=False):
            started = time.monotonic()

            def tick():
                while not stop.wait(1):
                    secs = time.monotonic() - started
                    got = f"，已接收 {state['chars']} 字" if state["chars"] else "，模型思考中"
                    self.progress(f"  已等待 {secs:.0f} 秒{got}")
            ticker = threading.Thread(target=tick, daemon=True)
            ticker.start()
        try:
            return self._call(url, body, headers, state)
        finally:
            stop.set()
            if ticker:
                ticker.join()
                self.progress(None)
                self._ticking.release()

    def _call(self, url: str, body: dict, headers: dict, state: dict) -> str:
        last = ""
        for attempt in range(5):
            state["chars"] = 0
            try:
                code, text, data = self._post(url, body, headers, state)
            except httpx.HTTPError as exc:
                last = str(exc)
                self._note(f"请求失败（{exc}），第 {attempt + 1} 次重试")
                time.sleep(2 ** attempt)
                continue
            if code == 400 and "reasoning_effort" in body and "reasoning" in text:
                self.no_effort.add(body["model"])
                body.pop("reasoning_effort")
                continue
            if code == 400 and "response_format" in body and "response_format" in text:
                self.json_mode = False
                body.pop("response_format")
                continue
            if code == 400 and "stream" in body and "stream" in text:
                self.stream = False
                body.pop("stream")
                continue
            if code == 400 and "temperature" in body and "temperature" in text:
                body.pop("temperature")
                continue
            if code in (408, 429) or code >= 500:
                last = f"HTTP {code}: {text[:300]}"
                self._note(f"接口返回 HTTP {code}，第 {attempt + 1} 次重试")
                time.sleep(2 ** attempt)
                continue
            if code >= 400:
                raise LLMError(f"大模型接口返回 HTTP {code}：{text[:500]}")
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
