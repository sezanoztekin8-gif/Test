"""Sağlayıcı adaptörleri.

Her adaptör `fn(cfg, payload) -> dict` imzasına sahiptir ve şunlardan birini döndürür:
  {"text": "..."}                 metin cevabı
  {"url": "https://..."}          üretilen medyanın adresi
  {"bytes": b"...", "ext": "mp3"} doğrudan dosya içeriği
Hata durumunda errors.py içindeki sınıflardan birini fırlatır.
"""

import base64
import json
import os
import time

import requests

from .errors import BadRequest, ProviderError, TransientError, classify

ADAPTERS = {}


def adapter(name):
    def deco(fn):
        ADAPTERS[name] = fn
        return fn
    return deco


# ---------------------------------------------------------------- yardımcılar

def api_key(cfg):
    env = cfg.get("key_env")
    return os.environ.get(env, "").strip() if env else ""


def _retry_after(resp):
    val = resp.headers.get("retry-after") or resp.headers.get("x-ratelimit-reset-requests")
    try:
        return float(val) if val else None
    except ValueError:
        return None


def http(method, url, timeout=120, **kw):
    try:
        resp = requests.request(method, url, timeout=timeout, **kw)
    except (requests.ConnectionError, requests.Timeout) as e:
        raise TransientError(f"ağ hatası: {e}") from e
    if resp.status_code >= 400:
        raise classify(resp.status_code, resp.text, _retry_after(resp))
    return resp


def fill(template, payload):
    """Şablondaki "{prompt}" gibi yer tutucuları payload ile doldurur.
    Değeri verilmemiş tek yer tutuculu alanlar tamamen çıkarılır."""
    if isinstance(template, dict):
        out = {}
        for k, v in template.items():
            filled = fill(v, payload)
            if filled is not _MISSING:
                out[k] = filled
        return out
    if isinstance(template, list):
        return [x for x in (fill(v, payload) for v in template) if x is not _MISSING]
    if isinstance(template, str) and template.startswith("{") and template.endswith("}") \
            and template.count("{") == 1:
        key = template[1:-1]
        return payload[key] if payload.get(key) not in (None, "") else _MISSING
    if isinstance(template, str):
        try:
            return template.format(**payload)
        except (KeyError, IndexError):
            return template
    return template


_MISSING = object()

MEDIA_EXT = (".mp4", ".webm", ".mov", ".gif", ".png", ".jpg", ".jpeg", ".webp",
             ".mp3", ".wav", ".ogg", ".flac", ".m4a")


def find_url(obj):
    """Çıktı JSON'unun içinde ilk medya adresini bulur."""
    urls = []

    def walk(o):
        if isinstance(o, str) and o.startswith(("http://", "https://", "data:")):
            urls.append(o)
        elif isinstance(o, dict):
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(obj)
    for u in urls:
        if u.split("?")[0].lower().endswith(MEDIA_EXT) or u.startswith("data:"):
            return u
    return urls[0] if urls else None


def media_result(output, where):
    url = find_url(output)
    if not url:
        raise BadRequest(f"{where}: çıktıda medya adresi bulunamadı: {json.dumps(output)[:300]}")
    return {"url": url}


# ------------------------------------------------------- OpenAI uyumlu API'ler
# OpenAI, OpenRouter, Groq, Together, DeepSeek, Mistral, Gemini (OpenAI uyumlu uç), xAI ...

def _bearer(cfg):
    return {"Authorization": f"Bearer {api_key(cfg)}", "Content-Type": "application/json"}


@adapter("openai_chat")
def openai_chat(cfg, payload):
    messages = []
    if payload.get("system"):
        messages.append({"role": "system", "content": payload["system"]})
    messages.append({"role": "user", "content": payload["prompt"]})
    body = {"model": cfg["model"], "messages": messages, **cfg.get("extra", {})}
    resp = http("POST", cfg["base_url"].rstrip("/") + "/chat/completions",
                headers=_bearer(cfg), json=body, timeout=cfg.get("timeout", 180))
    data = resp.json()
    if "error" in data:  # bazı sağlayıcılar 200 ile hata döner
        err = data["error"]
        raise classify(int(err.get("code") or 500) if str(err.get("code", "")).isdigit() else 500,
                       json.dumps(err))
    try:
        text = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as e:
        raise BadRequest(f"beklenmeyen cevap: {json.dumps(data)[:300]}") from e
    if not text:
        raise TransientError("boş cevap")
    return {"text": text}


@adapter("openai_image")
def openai_image(cfg, payload):
    body = {"model": cfg["model"], "prompt": payload["prompt"], "n": 1, **cfg.get("extra", {})}
    resp = http("POST", cfg["base_url"].rstrip("/") + "/images/generations",
                headers=_bearer(cfg), json=body, timeout=cfg.get("timeout", 300))
    item = resp.json()["data"][0]
    if item.get("b64_json"):
        return {"bytes": base64.b64decode(item["b64_json"]), "ext": "png"}
    return {"url": item["url"]}


@adapter("openai_tts")
def openai_tts(cfg, payload):
    body = {"model": cfg["model"], "input": payload["text"],
            "voice": payload.get("voice") or cfg.get("voice", "alloy"), **cfg.get("extra", {})}
    resp = http("POST", cfg["base_url"].rstrip("/") + "/audio/speech",
                headers=_bearer(cfg), json=body, timeout=cfg.get("timeout", 180))
    return {"bytes": resp.content, "ext": "mp3"}


@adapter("openai_stt")
def openai_stt(cfg, payload):
    audio = payload["audio"]
    if audio.startswith(("http://", "https://")):
        content = http("GET", audio).content
        name = audio.split("?")[0].rsplit("/", 1)[-1] or "audio.mp3"
    else:
        with open(audio, "rb") as f:
            content = f.read()
        name = os.path.basename(audio)
    resp = http("POST", cfg["base_url"].rstrip("/") + "/audio/transcriptions",
                headers={"Authorization": f"Bearer {api_key(cfg)}"},
                files={"file": (name, content)}, data={"model": cfg["model"]},
                timeout=cfg.get("timeout", 300))
    return {"text": resp.json().get("text", "")}


# ------------------------------------------------------------------- fal.ai
# Yüzlerce görsel / video / ses / müzik modeli: https://fal.ai/models

@adapter("fal")
def fal(cfg, payload):
    headers = {"Authorization": f"Key {api_key(cfg)}", "Content-Type": "application/json"}
    body = fill(cfg.get("input", {"prompt": "{prompt}"}), payload)
    sub = http("POST", f"https://queue.fal.run/{cfg['model']}", headers=headers, json=body).json()
    status_url, response_url = sub.get("status_url"), sub.get("response_url")
    if not status_url:
        raise BadRequest(f"fal: kuyruk cevabı beklenmedik: {json.dumps(sub)[:300]}")
    deadline = time.time() + cfg.get("max_wait", 900)
    while time.time() < deadline:
        st = http("GET", status_url, headers=headers).json()
        if st.get("status") == "COMPLETED":
            if st.get("error"):
                raise BadRequest(f"fal: {st['error']}")
            out = http("GET", response_url, headers=headers).json()
            return media_result(out, "fal")
        time.sleep(cfg.get("poll_interval", 3))
    raise TransientError("fal: zaman aşımı")


# ---------------------------------------------------------------- Replicate
# Binlerce açık kaynak model: https://replicate.com/explore

@adapter("replicate")
def replicate(cfg, payload):
    headers = {"Authorization": f"Bearer {api_key(cfg)}", "Content-Type": "application/json",
               "Prefer": "wait=60"}
    body = {"input": fill(cfg.get("input", {"prompt": "{prompt}"}), payload)}
    model = cfg["model"]
    if ":" in model:  # belirli sürüm
        url, body["version"] = "https://api.replicate.com/v1/predictions", model.split(":", 1)[1]
    else:
        url = f"https://api.replicate.com/v1/models/{model}/predictions"
    pred = http("POST", url, headers=headers, json=body, timeout=90).json()
    deadline = time.time() + cfg.get("max_wait", 900)
    while pred.get("status") not in ("succeeded", "failed", "canceled"):
        if time.time() > deadline:
            raise TransientError("replicate: zaman aşımı")
        time.sleep(cfg.get("poll_interval", 3))
        pred = http("GET", pred["urls"]["get"], headers=headers).json()
    if pred["status"] != "succeeded":
        err = str(pred.get("error"))
        raise classify(429 if "limit" in err.lower() or "credit" in err.lower() else 400, err)
    out = pred.get("output")
    if isinstance(out, str) and not out.startswith("http"):
        return {"text": out}
    if isinstance(out, list) and out and all(isinstance(x, str) and not x.startswith("http") for x in out):
        return {"text": "".join(out)}
    return media_result(out, "replicate")


# --------------------------------------------------------------- ElevenLabs

@adapter("elevenlabs_tts")
def elevenlabs_tts(cfg, payload):
    voice = payload.get("voice") or cfg.get("voice", "21m00Tcm4TlvDq8EUALr")
    body = {"text": payload["text"], "model_id": cfg.get("model", "eleven_multilingual_v2")}
    resp = http("POST", f"https://api.elevenlabs.io/v1/text-to-speech/{voice}",
                headers={"xi-api-key": api_key(cfg), "Content-Type": "application/json",
                         "Accept": "audio/mpeg"},
                json=body, timeout=cfg.get("timeout", 180))
    return {"bytes": resp.content, "ext": "mp3"}


@adapter("elevenlabs_sfx")
def elevenlabs_sfx(cfg, payload):
    resp = http("POST", "https://api.elevenlabs.io/v1/sound-generation",
                headers={"xi-api-key": api_key(cfg), "Content-Type": "application/json"},
                json={"text": payload["prompt"]}, timeout=cfg.get("timeout", 180))
    return {"bytes": resp.content, "ext": "mp3"}


# ------------------------------------------- OpenRouter kataloğu (300+ model)

CATALOG_CACHE = os.path.expanduser("~/.airouter/openrouter_models.json")


def openrouter_models(max_age=86400):
    """OpenRouter'daki tüm modellerin listesini (anahtar gerektirmez) önbellekli getirir."""
    try:
        if time.time() - os.path.getmtime(CATALOG_CACHE) < max_age:
            with open(CATALOG_CACHE) as f:
                return json.load(f)
    except OSError:
        pass
    try:
        data = http("GET", "https://openrouter.ai/api/v1/models", timeout=30).json()["data"]
    except (ProviderError, KeyError, ValueError):
        try:
            with open(CATALOG_CACHE) as f:  # eski önbellek varsa onu kullan
                return json.load(f)
        except OSError:
            return []
    os.makedirs(os.path.dirname(CATALOG_CACHE), exist_ok=True)
    with open(CATALOG_CACHE, "w") as f:
        json.dump(data, f)
    return data


def expand_openrouter_catalog(cfg):
    """Tek bir yapılandırma girdisini, filtreye uyan her model için ayrı sağlayıcıya açar."""
    include = cfg.get("filter", "")
    exclude = cfg.get("exclude", [])
    out = []
    for i, m in enumerate(openrouter_models()):
        mid = m.get("id", "")
        modality = (m.get("architecture") or {}).get("output_modalities") or ["text"]
        if "text" not in modality or (include and include not in mid):
            continue
        if any(x in mid for x in exclude):
            continue
        out.append({
            **{k: v for k, v in cfg.items() if k not in ("type", "filter", "exclude", "limit")},
            "id": f"{cfg['id']}/{mid}",
            "type": "openai_chat",
            "base_url": "https://openrouter.ai/api/v1",
            "model": mid,
            "priority": cfg.get("priority", 50) + i / 10000,
        })
        if cfg.get("limit") and len(out) >= cfg["limit"]:
            break
    return out


EXPANDERS = {"openrouter_catalog": expand_openrouter_catalog}
