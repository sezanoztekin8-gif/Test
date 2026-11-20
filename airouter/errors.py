"""Sağlayıcı hatalarının sınıflandırılması.

Router, hatanın türüne göre ne yapacağına karar verir:
- QuotaExceeded  -> limit/kredi bitti: sağlayıcı uzun süre beklemeye alınır, sıradakine geçilir
- AuthError      -> anahtar geçersiz: sağlayıcı uzun süre devre dışı, sıradakine geçilir
- TransientError -> geçici sunucu/ağ hatası: kısa süre beklemeye alınır, sıradakine geçilir
- BadRequest     -> bu sağlayıcı isteği kabul etmedi: beklemeye alınmaz, sıradakine geçilir
"""

QUOTA_WORDS = (
    "quota", "rate limit", "rate_limit", "ratelimit", "too many requests",
    "insufficient", "credit", "balance", "billing", "exhausted", "limit exceeded",
    "exceeded your", "payment required", "out of", "usage limit",
)


class ProviderError(Exception):
    def __init__(self, message, retry_after=None):
        super().__init__(message)
        self.retry_after = retry_after


class QuotaExceeded(ProviderError):
    pass


class AuthError(ProviderError):
    pass


class TransientError(ProviderError):
    pass


class BadRequest(ProviderError):
    pass


class AllProvidersFailed(Exception):
    def __init__(self, capability, attempts):
        self.capability = capability
        self.attempts = attempts
        lines = "\n".join(f"  - {pid}: {err}" for pid, err in attempts) or "  (uygun sağlayıcı yok)"
        super().__init__(f"'{capability}' için tüm sağlayıcılar başarısız oldu:\n{lines}")


def _looks_like_quota(text):
    t = (text or "").lower()
    return any(w in t for w in QUOTA_WORDS)


def classify(status, body="", retry_after=None):
    """HTTP durum kodu + gövdeden uygun hata nesnesini üretir."""
    snippet = (body or "")[:300].replace("\n", " ")
    msg = f"HTTP {status}: {snippet}"
    if status in (402, 429):
        return QuotaExceeded(msg, retry_after)
    if status == 401:
        return AuthError(msg)
    if status == 403:
        return QuotaExceeded(msg, retry_after) if _looks_like_quota(body) else AuthError(msg)
    if status >= 500 or status in (408, 409, 425):
        return QuotaExceeded(msg, retry_after) if _looks_like_quota(body) else TransientError(msg, retry_after)
    if _looks_like_quota(body):
        return QuotaExceeded(msg, retry_after)
    return BadRequest(msg)
