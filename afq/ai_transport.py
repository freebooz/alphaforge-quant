"""Fixed destinations. Only redacted operational counters or a synthetic probe enter this adapter."""

import json
import re
import httpx
from pydantic import BaseModel, ConfigDict, Field

BASE = {
    "OpenAI": "https://api.openai.com/v1",
    "DeepSeek": "https://api.deepseek.com",
    "Claude": "https://api.anthropic.com/v1",
    "Gemini": "https://generativelanguage.googleapis.com/v1beta",
    "Ollama": "http://host.docker.internal:11434/api",
}
MODEL = r"[a-zA-Z0-9][a-zA-Z0-9._:-]{0,119}"
PROMPTS = {
    "ops-v1": "Identify one operational bottleneck and a measurable test.",
    "review-v1": "Challenge the apparent bottleneck. Suggest one falsifiable alternative and comparison.",
}
FORMAT = (
    " Respond in Chinese. Return only a JSON object with nonempty string fields "
    "finding, hypothesis, verification (each <= 250 characters). Use only supplied counters. "
    "Do not advise trading or claim profitability. If evidence is missing, say so."
)


class Advice(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    finding: str = Field(min_length=1, max_length=250)
    hypothesis: str = Field(min_length=1, max_length=250)
    verification: str = Field(min_length=1, max_length=250)


def call(provider, key, path, body=None):
    headers = {}
    if provider == "Claude":
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
    elif provider == "Gemini":
        headers = {"x-goog-api-key": key}
    elif provider != "Ollama":
        headers = {"Authorization": "Bearer " + key}
    with httpx.Client(
        trust_env=False, follow_redirects=False, timeout=httpx.Timeout(60, connect=5)
    ) as c:
        with c.stream(
            "GET" if body is None else "POST",
            BASE[provider] + path,
            headers=headers,
            json=body,
        ) as response:
            response.raise_for_status()
            buf = bytearray()
            for part in response.iter_bytes():
                buf.extend(part)
                if len(buf) > 2_000_000:
                    raise ValueError
            return json.loads(buf)


def models(provider, key):
    r = call(provider, key, "/tags" if provider == "Ollama" else "/models")
    names = set()
    for item in r["models" if provider in ("Gemini", "Ollama") else "data"]:
        name = item.get("id") or item.get("name", "").removeprefix("models/")
        if not re.fullmatch(MODEL, name):
            continue
        if provider == "Gemini" and "generateContent" not in item.get(
            "supportedGenerationMethods", []
        ):
            continue
        if provider == "OpenAI" and not name.startswith(("gpt-", "o1", "o3", "o4")):
            continue
        if provider == "Ollama" and (
            item.get("remote_host")
            or item.get("remote_model")
            or "cloud" in name.lower()
        ):
            continue
        names.add(name)
    return sorted(names)[:500]


def payload(p, cfg, counters):
    text = PROMPTS[cfg.prompt] + FORMAT + "\n" + json.dumps(counters, sort_keys=True)
    msg = [{"role": "user", "content": text}]
    if p == "OpenAI":
        return "/responses", dict(
            model=cfg.model,
            store=False,
            input=text,
            max_output_tokens=cfg.max_output,
            text={
                "format": dict(
                    type="json_schema",
                    name="diagnosis",
                    strict=True,
                    schema=Advice.model_json_schema(),
                )
            },
        )
    if p == "Gemini":
        return "/models/" + cfg.model + ":generateContent", dict(
            contents=[{"parts": [{"text": text}]}],
            generationConfig=dict(
                maxOutputTokens=cfg.max_output, responseMimeType="application/json"
            ),
        )
    if p == "Ollama":
        return "/chat", dict(
            model=cfg.model,
            messages=msg,
            stream=False,
            format=Advice.model_json_schema(),
            options={"num_predict": cfg.max_output},
        )
    body = dict(model=cfg.model, messages=msg, max_tokens=cfg.max_output)
    if p == "Claude":
        return "/messages", body
    return "/chat/completions", dict(body, response_format={"type": "json_object"})


def usage(p, data):
    if p == "Ollama":
        return data["prompt_eval_count"], 0, data["eval_count"]
    if p == "Gemini":
        u = data["usageMetadata"]
        return u["promptTokenCount"], 0, u["totalTokenCount"] - u["promptTokenCount"]
    u = data["usage"]
    if p == "DeepSeek":
        return (
            u["prompt_tokens"],
            u.get("prompt_cache_hit_tokens", 0),
            u["completion_tokens"],
        )
    if p == "Claude":
        return (
            u["input_tokens"] + u.get("cache_read_input_tokens", 0),
            u.get("cache_read_input_tokens", 0),
            u["output_tokens"],
        )
    return (
        u["input_tokens"],
        u.get("input_tokens_details", {}).get("cached_tokens", 0),
        u["output_tokens"],
    )


def extract(p, data):
    if p == "OpenAI":
        if data["status"] != "completed" or data.get("error"):
            raise ValueError
        (text,) = [
            part["text"]
            for msg in data["output"]
            if msg["type"] == "message"
            for part in msg["content"]
            if part["type"] == "output_text"
        ]
    elif p == "Claude":
        (text,) = [v["text"] for v in data["content"] if v["type"] == "text"]
    elif p == "Ollama":
        text = data["message"]["content"]
    elif p == "Gemini":
        text = data["candidates"][0]["content"]["parts"][0]["text"]
    else:
        text = data["choices"][0]["message"]["content"]
    return Advice.model_validate_json(text).model_dump()
