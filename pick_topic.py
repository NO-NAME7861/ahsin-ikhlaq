#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Trend-based content picker: asks OpenRouter LLM to pick the NEXT trending topic
for the channel (current cosmic/universe/mind-exploration buzz) and prints
JSON {"topic": "...", "moral": "..."}.
Used by the self-dev workflow so every episode is trend-driven instead of CSV-order.

Resilience: OPENROUTER_MODEL may be a comma-separated list. Every model is tried
before giving up, so one rate-limited (429) model does not kill the run.
"""
import os, re, sys, json, time, urllib.request
from pathlib import Path

from llm_fallback import call_gemini, call_pollinations, gemini_available

ROOT = Path(__file__).resolve().parent
HISTORY = ROOT / "state" / "topic_history.json"


def recent_topics(limit=12):
    try:
        data = json.loads(HISTORY.read_text(encoding="utf-8"))
        items = data.get("topics") or []
        return [str(x.get("topic") or "").strip() for x in items[-limit:] if x.get("topic")]
    except Exception:
        return []

_STOP = {"the", "a", "an", "of", "in", "on", "and", "to", "how", "what",
         "why", "is", "it", "for", "with", "that", "this", "your", "you", "s",
         "explained", "really", "actually", "works", "does", "did"}


def _tokens(text):
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _STOP}


def too_similar(new_topic, used):
    """True when >= half of the shorter topic's content words appear in a recent
    topic - catches close paraphrases the LLM sometimes still returns."""
    t = _tokens(new_topic)
    if not t:
        return False
    for u in used:
        o = _tokens(u)
        if not o:
            continue
        if len(t & o) / max(1, min(len(t), len(o))) >= 0.4:
            return True
    return False


OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "").strip()
DEFAULT_MODELS = (
    "nvidia/nemotron-3-ultra-550b-a55b:free,"
    "google/gemma-4-31b-it:free,"
    "google/gemma-4-26b-a4b-it:free,"
    "nvidia/nemotron-3.5-lightning:free,"
    "z-ai/glm-5.3:free,"
    "openrouter/free"
)
MODELS = [m.strip() for m in os.environ.get("OPENROUTER_MODEL", DEFAULT_MODELS).split(",") if m.strip()]
NICHET = os.environ.get("NICHET", "Cosmic universe / mind / brain exploration").strip()

def call_llm(model, sys_prompt, user_prompt):
    payload = json.dumps({
        "model": model,
        "messages": [{"role": "system", "content": sys_prompt},
                     {"role": "user", "content": user_prompt}],
        "temperature": 0.8,
        "max_tokens": 1500,
        "reasoning": {"enabled": False},
    }).encode()
    req = urllib.request.Request(
        "https://openrouter.ai/api/v1/chat/completions",
        data=payload, method="POST",
        headers={
            "Authorization": f"Bearer {OPENROUTER_API_KEY}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://github.com/NO-NAME7861/ahinikhlaq",
            "X-Title": "Universe Explorer Automation",
        })
    with urllib.request.urlopen(req, timeout=90) as r:
        resp = json.loads(r.read())
    content = resp["choices"][0]["message"]["content"].strip()
    start, end = content.find("{"), content.rfind("}")
    if start == -1 or end == -1:
        raise RuntimeError("no JSON in trend reply: " + content[:800])
    return json.loads(content[start:end + 1])

def pick(used=None):
    sys_prompt = (
        f"You are a trend researcher and scriptwriter for the '{NICHET}' niche. "
        "Look at the CURRENT trending topics, viral space news, cosmic discoveries, viral psychology "
        "moments and fan discussions in this niche RIGHT NOW (2026). Pick ONE fresh, trending story angle."
    )
    user_prompt = (
        "Suggest ONE trending episode topic for the next video (in English). "
        "Return ONLY valid JSON with keys: topic (short catchy phrase, max 80 chars), moral (one sentence lesson). "
        "No markdown fences, no extra text."
    )
    # Optional editorial theme for the day (repo variable TOPIC_BIAS, e.g. "biology").
    # Keeps the normal trend-driven flow but constrains the suggestion to one field.
    bias = os.environ.get("TOPIC_BIAS", "").strip()
    if bias:
        user_prompt += (
            f"\n\nTODAY'S EDITORIAL THEME: {bias}. Pick ONE topic squarely inside this theme "
            f"that has HIGH viewer demand RIGHT NOW (examples of hot high-search topics: "
            f"AI video generators, AI music generators, AI companions/chatbots, AI assistants "
            f"like Claude and ChatGPT, AI safety and jailbreaks, answer engine optimization, "
            f"AI agents and fast GPT tools, WiFi 7, open-source intelligence, how recommendation "
            f"algorithms work; also: chemistry -> atoms and molecules, chemical reactions, "
            f"the periodic table, everyday chemistry (cooking, cleaning, batteries, medicines), "
            f"materials science; also: algorithms, machine learning, the internet, hardware, "
            f"software, cybersecurity, the history of computing). Prefer a topic people are "
            f"actively searching for over an obscure one. It must still be a factual explainer "
            f"that fits this channel - no fabrication."
        )
    if used is None:
        used = recent_topics()
    if used:
        user_prompt += (
            "\n\nThe channel already published these recent topics. DO NOT repeat them, "
            "do not make a close paraphrase, and do not pick the same story from a different angle:\n"
            + "\n".join(f"- {t}" for t in used)
        )
    errors = []
    for model in MODELS:
        try:
            ep = call_llm(model, sys_prompt, user_prompt)
            topic = (ep.get("topic") or "").strip()
            moral = (ep.get("moral") or "").strip()
            if not topic:
                raise RuntimeError("empty topic: " + json.dumps(ep)[:300])
            print(f"trend picked via {model}", file=sys.stderr, flush=True)
            return topic, moral
        except Exception as e:
            errors.append(f"{model}: {str(e)[:120]}")
            print(f"  model {model} failed: {str(e)[:120]}", file=sys.stderr, flush=True)
    # Gemini fallback (long quota, free tier)
    if gemini_available():
        try:
            ep = call_gemini(sys_prompt, user_prompt, temperature=0.8, max_tokens=500)
            topic = (ep.get("topic") or "").strip()
            moral = (ep.get("moral") or "").strip()
            if not topic:
                raise RuntimeError("empty topic: " + json.dumps(ep)[:300])
            print("trend picked via Gemini", file=sys.stderr, flush=True)
            return topic, moral
        except Exception as e:
            errors.append(f"gemini: {str(e)[:120]}")
            print(f"  gemini failed: {str(e)[:120]}", file=sys.stderr, flush=True)
    # Pollinations: no key needed, short JSON only
    try:
        ep = call_pollinations(sys_prompt, user_prompt, temperature=0.7, max_tokens=300)
        topic = (ep.get("topic") or "").strip()
        moral = (ep.get("moral") or "").strip()
        if not topic:
            raise RuntimeError("empty topic: " + json.dumps(ep)[:300])
        print("trend picked via Pollinations", file=sys.stderr, flush=True)
        return topic, moral
    except Exception as e:
        errors.append(f"pollinations: {str(e)[:120]}")
        print(f"  pollinations failed: {str(e)[:120]}", file=sys.stderr, flush=True)
    raise RuntimeError("all providers failed -> " + " | ".join(errors))

if __name__ == "__main__":
    if not OPENROUTER_API_KEY and not gemini_available():
        print("OpenRouter key missing - trying Gemini/Pollinations fallback", file=sys.stderr, flush=True)
    # Up to 4 rounds: reject close paraphrases of recent topics, and a fresh
    # model rotation after a short pause usually clears a 429 burst.
    rejected = []
    for attempt in range(4):
        try:
            known = recent_topics() + rejected
            topic, moral = pick(known)
            if too_similar(topic, known):
                rejected.append(topic)
                print(f"topic too close to a recent upload, re-picking: {topic}",
                      file=sys.stderr, flush=True)
                continue
            print(json.dumps({"topic": topic, "moral": moral}))
            sys.exit(0)
        except SystemExit:
            raise
        except Exception as e:
            print(f"trend pick failed (round {attempt + 1}): {e}", file=sys.stderr, flush=True)
            if attempt < 3:
                time.sleep(30)
    sys.exit(1)
