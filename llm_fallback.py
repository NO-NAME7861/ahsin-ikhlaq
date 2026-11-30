"""llm_fallback.py - extra LLM providers when OpenRouter free quota is exhausted.

Providers:
  * Gemini (GEMINI_API_KEY, free tier ~1500 req/day) - long-form JSON/text.
  * Pollinations (no key) - short JSON only (trend picking); long prompts return 402.

Both helpers return a parsed dict when expect_json=True, otherwise plain text.
"""
import json
import os
import re
import urllib.request

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip()
POLLINATIONS_URL = "https://text.pollinations.ai/openai"

_SAFETY = [
    {"category": "HARM_CATEGORY_HARASSMENT", "threshold": "BLOCK_NONE"},
    {"category": "HARM_CATEGORY_HATE_SPEECH", "threshold": "BLOCK_NONE"},
    {"category": "HARM_CATEGORY_SEXUALLY_EXPLICIT", "threshold": "BLOCK_NONE"},
    {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "threshold": "BLOCK_NONE"},
]


def gemini_available():
    return bool(GEMINI_API_KEY)


def _extract_json(text):
    start = text.find("{")
    if start == -1:
        raise RuntimeError("no JSON in reply: " + text[:1200])
    payload = text[start:]
    decoder = json.JSONDecoder(strict=False)
    try:
        obj, _ = decoder.raw_decode(payload)
        return obj
    except Exception:
        fixed = re.sub(r'\\(?!["\\/bfnrtu])', r'\\\\', payload)
        end = fixed.rfind("}")
        if end <= 0:
            raise RuntimeError("no JSON in reply: " + text[:1200])
        return json.loads(fixed[:end + 1], strict=False)


def call_gemini(system_prompt, user_prompt, temperature=0.9, max_tokens=12000, expect_json=True):
    """Google AI Studio Gemini REST call. Raises on any failure."""
    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY not set")
    url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
           f"{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}")
    gen_cfg = {"temperature": temperature, "maxOutputTokens": int(max_tokens)}
    if expect_json:
        gen_cfg["responseMimeType"] = "application/json"
    body = {
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": gen_cfg,
        "safetySettings": _SAFETY,
    }
    if system_prompt:
        body["systemInstruction"] = {"parts": [{"text": system_prompt}]}
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        resp = json.loads(r.read())
    cands = resp.get("candidates") or []
    if not cands:
        raise RuntimeError("Gemini no candidates: " + json.dumps(resp)[:800])
    parts = (cands[0].get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts).strip()
    if not text:
        raise RuntimeError("Gemini empty content: " + json.dumps(resp)[:800])
    return _extract_json(text) if expect_json else text


def call_pollinations(system_prompt, user_prompt, temperature=0.7, max_tokens=400, expect_json=True):
    """No-key emergency provider. Keep max_tokens small (long prompts -> HTTP 402)."""
    messages = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": user_prompt})
    payload = json.dumps({
        "model": os.environ.get("POLLINATIONS_MODEL", "openai"),
        "messages": messages,
        "temperature": temperature,
        "max_tokens": int(max_tokens),
    }).encode()
    req = urllib.request.Request(
        POLLINATIONS_URL, data=payload, method="POST",
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        resp = json.loads(r.read())
    text = (resp["choices"][0]["message"]["content"] or "").strip()
    if not text:
        raise RuntimeError("Pollinations empty content")
    return _extract_json(text) if expect_json else text
