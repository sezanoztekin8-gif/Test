"""Otomatik yedeğe geçen (failover) yapay zeka yönlendiricisi."""

import json
import os
import sys
import time
import tomllib
from dataclasses import dataclass

from . import adapters
from .errors import AllProvidersFailed, AuthError, BadRequest, ProviderError, QuotaExceeded

STATE_FILE = os.path.expanduser("~/.airouter/state.json")

DEFAULT_SETTINGS = {
    "quota_cooldown": 3600,      # limit bitince sağlayıcı kaç saniye atlanacak
    "error_cooldown": 60,        # geçici hatada kaç saniye atlanacak
    "auth_cooldown": 86400,      # anahtar geçersizse kaç saniye atlanacak
    "max_attempts": 0,           # 0 = sınırsız; bir istekte en fazla kaç sağlayıcı denenecek
}


@dataclass
class Result:
    provider: str
    model: str
    output: dict
    attempts: list


class State:
    """Hangi sağlayıcının ne zamana kadar beklemede olduğunu diskte tutar."""

    def __init__(self, path=STATE_FILE):
        self.path = path
        try:
            with open(path) as f:
                self.data = json.load(f)
        except (OSError, ValueError):
            self.data = {}

    def blocked_until(self, pid):
        return self.data.get(pid, {}).get("until", 0)

    def is_blocked(self, pid, now=None):
        return self.blocked_until(pid) > (now or time.time())

    def block(self, pid, seconds, reason):
        self.data[pid] = {"until": time.time() + seconds, "reason": reason[:200]}
        self.save()

    def clear(self, pid=None):
        if pid:
            self.data.pop(pid, None)
        else:
            self.data = {}
        self.save()

    def save(self):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.data, f, indent=1)
        os.replace(tmp, self.path)


def load_config(path):
    with open(path, "rb") as f:
        cfg = tomllib.load(f)
    settings = {**DEFAULT_SETTINGS, **cfg.get("settings", {})}
    providers = []
    for p in cfg.get("provider", []):
        if p.get("enabled", True) is False:
            continue
        expander = adapters.EXPANDERS.get(p.get("type"))
        providers.extend(expander(p) if expander else [p])
    return settings, providers


class Router:
    def __init__(self, providers, settings=None, state=None, log=None):
        self.providers = providers
        self.settings = {**DEFAULT_SETTINGS, **(settings or {})}
        self.state = state or State()
        self.log = log or (lambda msg: print(msg, file=sys.stderr))

    @classmethod
    def from_file(cls, path, **kw):
        settings, providers = load_config(path)
        return cls(providers, settings, **kw)

    def chain(self, capability):
        """Bu yetenek için sıralı sağlayıcı listesi (anahtarı olanlar)."""
        items = [p for p in self.providers if p.get("capability") == capability]
        return sorted(items, key=lambda p: p.get("priority", 50))

    def available(self, p):
        if p.get("key_env") and not adapters.api_key(p):
            return False, f"{p['key_env']} tanımlı değil"
        if self.state.is_blocked(p["id"]):
            left = int(self.state.blocked_until(p["id"]) - time.time())
            return False, f"beklemede ({left} sn kaldı)"
        return True, ""

    def run(self, capability, payload):
        attempts = []
        tried = 0
        s = self.settings
        for p in self.chain(capability):
            ok, why = self.available(p)
            if not ok:
                continue
            # requires: bu girdiler yoksa atla (ör. görselden video); rejects: bu girdiler varsa atla
            if any(payload.get(k) in (None, "") for k in p.get("requires", [])):
                continue
            if any(payload.get(k) not in (None, "") for k in p.get("rejects", [])):
                continue
            if s["max_attempts"] and tried >= s["max_attempts"]:
                break
            tried += 1
            fn = adapters.ADAPTERS.get(p["type"])
            if fn is None:
                attempts.append((p["id"], f"bilinmeyen tür: {p['type']}"))
                continue
            self.log(f"→ {p['id']} deneniyor...")
            try:
                output = fn(p, payload)
            except QuotaExceeded as e:
                wait = e.retry_after if e.retry_after and e.retry_after < 7 * 86400 else s["quota_cooldown"]
                self.state.block(p["id"], wait, f"limit: {e}")
                self.log(f"  ✗ limit doldu, {int(wait)} sn beklemeye alındı → sıradakine geçiliyor")
                attempts.append((p["id"], f"limit: {e}"))
            except AuthError as e:
                self.state.block(p["id"], s["auth_cooldown"], f"yetki: {e}")
                self.log("  ✗ anahtar geçersiz → sıradakine geçiliyor")
                attempts.append((p["id"], f"yetki: {e}"))
            except BadRequest as e:
                self.log(f"  ✗ istek reddedildi ({e}) → sıradakine geçiliyor")
                attempts.append((p["id"], f"istek: {e}"))
            except ProviderError as e:
                self.state.block(p["id"], e.retry_after or s["error_cooldown"], f"hata: {e}")
                self.log(f"  ✗ geçici hata ({e}) → sıradakine geçiliyor")
                attempts.append((p["id"], f"hata: {e}"))
            except Exception as e:  # adaptör hatası: zinciri kırma
                self.state.block(p["id"], s["error_cooldown"], f"beklenmeyen: {e}")
                self.log(f"  ✗ beklenmeyen hata ({type(e).__name__}: {e}) → sıradakine geçiliyor")
                attempts.append((p["id"], f"beklenmeyen: {e}"))
            else:
                self.log(f"  ✓ {p['id']} başarılı")
                return Result(p["id"], p.get("model", ""), output, attempts)
        raise AllProvidersFailed(capability, attempts)
