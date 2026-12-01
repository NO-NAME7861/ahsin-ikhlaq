"""llm_fallback.py - extra LLM providers when OpenRouter free quota is exhausted.

Providers:
  * Gemini (GEMINI_API_KEY, free tier ~1500 req/day) - long-form JSON/text.
  * Pollinations (no key) - short JSON and chunked long-form narration.
    Anonymous tier: 1 reply / 45s per IP, ~850 words per 1600-token chunk.

Both helpers return a parsed dict when expect_json=True, otherwise plain text.
"""
import json
import os
import re
import time
import urllib.error
import urllib.request

GEMINI_KEYS = [k.strip() for k in os.environ.get("GEMINI_API_KEY", "").replace(";", ",").split(",") if k.strip()]
GEMINI_MODELS = [m.strip() for m in os.environ.get(
    "GEMINI_MODELS", "gemini-2.5-flash,gemini-2.5-flash-lite").split(",") if m.strip()]
POLLINATIONS_URL = "https://text.pollinations.ai/openai"
POLLINATIONS_MODEL = os.environ.get("POLLINATIONS_MODEL", "openai-fast").strip()
POLLINATIONS_INTERVAL = int(os.environ.get("POLLINATIONS_INTERVAL", "46"))

_SAFETY = [
    {"category": "HARM_CATEGORY_HARASSMENT", "threshold": "BLOCK_NONE"},
    {"category": "HARM_CATEGORY_HATE_SPEECH", "threshold": "BLOCK_NONE"},
    {"category": "HARM_CATEGORY_SEXUALLY_EXPLICIT", "threshold": "BLOCK_NONE"},
    {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "threshold": "BLOCK_NONE"},
]

_last_pollinations_ts = 0.0
_gemini_rr = 0


def gemini_available():
    return bool(GEMINI_KEYS)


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
    """Google AI Studio Gemini REST call with key/model rotation."""
    global _gemini_rr
    if not GEMINI_KEYS:
        raise RuntimeError("GEMINI_API_KEY not set")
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
    payload = json.dumps(body).encode()
    last_err = None
    for model in GEMINI_MODELS:
        for offset in range(len(GEMINI_KEYS)):
            key = GEMINI_KEYS[(_gemini_rr + offset) % len(GEMINI_KEYS)]
            url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
                   f"{model}:generateContent?key={key}")
            req = urllib.request.Request(
                url, data=payload, method="POST",
                headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=300) as r:
                    resp = json.loads(r.read())
                cands = resp.get("candidates") or []
                parts = (cands[0].get("content") or {}).get("parts") if cands else None
                text = "".join(p.get("text", "") for p in (parts or [])).strip()
                if not text:
                    last_err = f"{model}: empty content"
                    continue
                _gemini_rr = (_gemini_rr + 1) % len(GEMINI_KEYS)
                return _extract_json(text) if expect_json else text
            except urllib.error.HTTPError as e:
                raw = e.read().decode("utf-8", "replace")
                last_err = f"{model}: HTTP {e.code} {raw[:160]}"
                if e.code in (403, 404, 429):
                    continue
                raise RuntimeError(last_err)
            except Exception as e:
                last_err = f"{model}: {e}"
                continue
    raise RuntimeError("Gemini failed: " + str(last_err))


def _pollinations_wait():
    global _last_pollinations_ts
    wait = POLLINATIONS_INTERVAL - (time.time() - _last_pollinations_ts)
    if wait > 0:
        time.sleep(wait)


def call_pollinations(system_prompt, user_prompt, temperature=0.7, max_tokens=400, expect_json=True):
    """No-key emergency provider with built-in 45s rate limiting."""
    global _last_pollinations_ts
    messages = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": user_prompt})
    payload = json.dumps({
        "model": POLLINATIONS_MODEL,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": int(max_tokens),
    }).encode()
    last_err = None
    max_attempts = int(os.environ.get("POLLINATIONS_ATTEMPTS", "6"))
    for attempt in range(max_attempts):
        _pollinations_wait()
        req = urllib.request.Request(
            POLLINATIONS_URL, data=payload, method="POST",
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                resp = json.loads(r.read())
            _last_pollinations_ts = time.time()
            text = (resp["choices"][0]["message"]["content"] or "").strip()
            if not text:
                raise RuntimeError("Pollinations empty content")
            return _extract_json(text) if expect_json else text
        except urllib.error.HTTPError as e:
            _last_pollinations_ts = time.time()
            body = e.read().decode("utf-8", "replace")
            match = re.search(r"Retry after (\d+)s", body)
            if e.code == 402 and "FREE_LIMIT" in body:
                wait = (int(match.group(1)) + 3) if match else POLLINATIONS_INTERVAL
                print(f"  pollinations rate-limited; waiting {wait}s", flush=True)
            elif e.code == 429 or e.code >= 500:
                wait = (int(match.group(1)) + 5) if match else 20
                print(f"  pollinations HTTP {e.code}; retrying in {wait}s", flush=True)
            else:
                raise RuntimeError(f"Pollinations HTTP {e.code}: {body[:300]}")
            time.sleep(wait)
            last_err = RuntimeError(f"Pollinations HTTP {e.code}")
            continue
        except Exception as e:
            _last_pollinations_ts = time.time()
            last_err = e
            time.sleep(5)
    raise RuntimeError(f"Pollinations failed after {max_attempts} attempts: {last_err}")


def pollinations_long(base_prompt, target_words=5000, chunk_words=850,
                      max_tokens=1600, log=print, prefix_text=""):
    """Generate long narration in ~850-word chunks with continuity.

    Pollinations caps anonymous replies at ~1600 tokens, so a 5000-word
    narration needs 6-7 calls. Each call is spaced by >=45s automatically.
    When prefix_text is given, the first call continues that text instead of
    starting over (used to extend a short draft).
    """
    total = max(1, (int(target_words) + chunk_words - 1) // chunk_words)
    chunks = []
    for i in range(total):
        if i == 0 and prefix_text:
            tail = prefix_text[-1800:]
            prompt = (
                f"{base_prompt}\n\n"
                f"The narration so far ends with:\n...{tail}\n\n"
                f"CONTINUE from that exact point and write the next ~{chunk_words} words. "
                "Do NOT restart, repeat, or summarise. "
                "IGNORE any earlier JSON-format instructions. Return ONLY plain narration text."
            )
        elif i == 0:
            prompt = (
                f"{base_prompt}\n\n"
                f"Write PART 1 of {total} of the narration (~{chunk_words} words). "
                "Start from the beginning. IGNORE any earlier JSON-format instructions. "
                "Return ONLY plain narration text."
            )
        else:
            tail = chunks[-1][-1200:]
            prompt = (
                f"{base_prompt}\n\n"
                f"CONTINUE the same narration. The previous part ended with:\n...{tail}\n\n"
                f"Write PART {i + 1} of {total} (~{chunk_words} words). "
                "Continue seamlessly; do not repeat or summarise. "
                "IGNORE any earlier JSON-format instructions. Return ONLY plain narration text."
            )
        text = call_pollinations(
            "You are a professional long-form YouTube storyteller. Return plain text only.",
            prompt, temperature=0.85, max_tokens=max_tokens, expect_json=False)
        chunks.append(text.strip())
        log(f"  pollinations chunk {i + 1}/{total}: {len(text.split())} words")
    return "\n\n".join(chunks)
