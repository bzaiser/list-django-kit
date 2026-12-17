from __future__ import annotations

import hashlib
import logging
import re
import secrets
import time
from dataclasses import dataclass

from django.conf import settings
from django.core import signing
from django.core.cache import cache

logger = logging.getLogger("list_kit.antispam")

TOKEN_SALT = "list_kit.public_submit"
HONEYPOT_FIELD = "_lk_website"
TOKEN_FIELD = "_lk_token"
POW_FIELD = "_lk_pow"
MATH_FIELD = "_lk_math"

_URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>\"']+", re.IGNORECASE)
_BBCODE_RE = re.compile(r"\[(?:url|link)(?:=[^\]]*)?\]", re.IGNORECASE)


@dataclass(frozen=True)
class SpamCheckResult:
    allowed: bool
    silent_drop: bool = False
    reason: str = ""
    user_message: str = ""


def _cfg(name: str, default):
    return getattr(settings, name, default)


def is_protection_enabled() -> bool:
    return bool(_cfg("LIST_KIT_SPAM_PROTECTION_ENABLED", True))


def is_pow_enabled() -> bool:
    return bool(_cfg("LIST_KIT_SPAM_POW_ENABLED", True))


def get_client_ip(request) -> str:
    if _cfg("LIST_KIT_SPAM_TRUST_XFF", True):
        xff = (request.META.get("HTTP_X_FORWARDED_FOR") or "").strip()
        if xff:
            first = xff.split(",")[0].strip()
            if first:
                return first
    return (request.META.get("REMOTE_ADDR") or "unknown").strip() or "unknown"


def has_leading_zero_bits(digest: bytes, bits: int) -> bool:
    if bits <= 0:
        return True
    full_bytes = bits // 8
    rem_bits = bits % 8
    if full_bytes > len(digest):
        return False
    for b in digest[:full_bytes]:
        if b != 0:
            return False
    if rem_bits:
        if (digest[full_bytes] >> (8 - rem_bits)) != 0:
            return False
    return True


def verify_pow(salt: str, nonce: str, difficulty: int) -> bool:
    if not salt or not nonce or len(nonce) > 64:
        return False
    digest = hashlib.sha256(f"{salt}:{nonce}".encode("utf-8")).digest()
    return has_leading_zero_bits(digest, difficulty)


def solve_pow(salt: str, difficulty: int, max_iterations: int = 2_000_000) -> str:
    """Solve a SHA-256 leading-zero-bits PoW challenge (primarily for tests/CLI)."""
    for i in range(max_iterations):
        cand = str(i)
        if verify_pow(salt, cand, difficulty):
            return cand
    raise RuntimeError("PoW challenge could not be solved within max_iterations")


def issue_form_challenge(collection_id) -> dict:
    """Create a signed challenge payload for a public_submit form."""
    difficulty = int(_cfg("LIST_KIT_SPAM_POW_DIFFICULTY", 14))
    a = secrets.randbelow(8) + 2  # 2..9
    b = secrets.randbelow(8) + 2  # 2..9
    salt = secrets.token_hex(8)
    payload = {
        "c": str(collection_id),
        "n": secrets.token_hex(8),
        "s": salt,
        "d": difficulty,
        "t": int(time.time()),
        "m": a + b,
    }
    signer = signing.TimestampSigner(salt=TOKEN_SALT)
    token = signer.sign_object(payload)
    return {
        "token": token,
        "pow_salt": salt,
        "pow_difficulty": difficulty,
        "pow_enabled": is_pow_enabled(),
        "math_a": a,
        "math_b": b,
        "honeypot_field": HONEYPOT_FIELD,
        "token_field": TOKEN_FIELD,
        "pow_field": POW_FIELD,
        "math_field": MATH_FIELD,
    }


def _rate_limit_check(ip: str, collection_id) -> bool:
    """Return True if IP is within allowed limits, False if exceeded."""
    short_limit = int(_cfg("LIST_KIT_SPAM_RATE_LIMIT_SHORT", 5))
    short_window = int(_cfg("LIST_KIT_SPAM_RATE_LIMIT_SHORT_WINDOW", 900))
    daily_limit = int(_cfg("LIST_KIT_SPAM_RATE_LIMIT_DAILY", 15))
    daily_window = int(_cfg("LIST_KIT_SPAM_RATE_LIMIT_DAILY_WINDOW", 86400))

    ip_hash = hashlib.sha256(f"{ip}:{collection_id}".encode("utf-8")).hexdigest()[:24]
    short_key = f"lk_spam_rl_s:{ip_hash}"
    daily_key = f"lk_spam_rl_d:{ip_hash}"

    short_cnt = int(cache.get(short_key) or 0)
    daily_cnt = int(cache.get(daily_key) or 0)
    if (short_limit > 0 and short_cnt >= short_limit) or (daily_limit > 0 and daily_cnt >= daily_limit):
        return False
    return True


def _rate_limit_increment(ip: str, collection_id) -> None:
    short_window = int(_cfg("LIST_KIT_SPAM_RATE_LIMIT_SHORT_WINDOW", 900))
    daily_window = int(_cfg("LIST_KIT_SPAM_RATE_LIMIT_DAILY_WINDOW", 86400))
    ip_hash = hashlib.sha256(f"{ip}:{collection_id}".encode("utf-8")).hexdigest()[:24]
    for key, timeout in (
        (f"lk_spam_rl_s:{ip_hash}", short_window),
        (f"lk_spam_rl_d:{ip_hash}", daily_window),
    ):
        if cache.get(key) is None:
            cache.set(key, 1, timeout=timeout)
        else:
            try:
                cache.incr(key)
            except ValueError:
                cache.set(key, int(cache.get(key) or 0) + 1, timeout=timeout)


def _check_content_heuristics(request, collection) -> str:
    """Return spam reason string if content looks like spam, else empty string."""
    texts = [
        (request.POST.get("title") or "").strip(),
        (request.POST.get("notes") or "").strip(),
    ]
    for cf in (collection.template.custom_fields_json or []):
        key = cf.get("key")
        ftype = cf.get("type", "text")
        if key and ftype in ("text", "textarea", "wysiwyg", "url"):
            val = (request.POST.get(f"custom_{key}") or "").strip()
            if val:
                texts.append(val)

    combined = "\n".join(t for t in texts if t)
    if not combined:
        return ""

    if _BBCODE_RE.search(combined):
        return "bbcode_spam"

    max_urls = int(_cfg("LIST_KIT_SPAM_MAX_URLS", 2))
    if max_urls >= 0:
        urls = _URL_RE.findall(combined)
        if len(urls) > max_urls:
            return "too_many_urls"

    blocked_kw = _cfg("LIST_KIT_SPAM_BLOCKED_KEYWORDS", ()) or ()
    low = combined.lower()
    for kw in blocked_kw:
        k = (kw or "").strip().lower()
        if k and k in low:
            return "blocked_keyword"

    return ""


def _duplicate_fingerprint(request, collection) -> str:
    title = (request.POST.get("title") or "").strip().lower()
    notes = (request.POST.get("notes") or "").strip().lower()
    email = ""
    for k in request.POST:
        if k.startswith("custom_") and "mail" in k.lower():
            email = (request.POST.get(k) or "").strip().lower()
            if email:
                break
    raw = f"{collection.id}|{title}|{notes}|{email}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def verify_public_submit(request, collection) -> SpamCheckResult:
    """Run multi-layered anti-spam checks on a public_submit POST request."""
    if not is_protection_enabled():
        return SpamCheckResult(allowed=True)

    ip = get_client_ip(request)

    # 1. Honeypot
    if (request.POST.get(HONEYPOT_FIELD) or "").strip():
        logger.warning("Spam blocked [honeypot] collection=%s ip=%s", collection.id, ip)
        return SpamCheckResult(allowed=False, silent_drop=True, reason="honeypot")

    # 2. IP Rate-Limit
    if not _rate_limit_check(ip, collection.id):
        logger.warning("Spam blocked [rate_limit] collection=%s ip=%s", collection.id, ip)
        return SpamCheckResult(
            allowed=False,
            silent_drop=False,
            reason="rate_limit",
            user_message="Zu viele Anfragen in kurzer Zeit. Bitte versuchen Sie es in einigen Minuten erneut.",
        )

    # 3. Signed Token, Collection-Binding & Time-Trap
    raw_token = (request.POST.get(TOKEN_FIELD) or "").strip()
    max_age = int(_cfg("LIST_KIT_SPAM_MAX_AGE", 7200))
    min_seconds = float(_cfg("LIST_KIT_SPAM_MIN_SECONDS", 3))
    signer = signing.TimestampSigner(salt=TOKEN_SALT)
    try:
        payload = signer.unsign_object(raw_token, max_age=max_age)
    except (signing.BadSignature, signing.SignatureExpired, TypeError, ValueError):
        logger.warning("Spam blocked [invalid_token] collection=%s ip=%s", collection.id, ip)
        return SpamCheckResult(
            allowed=False,
            silent_drop=False,
            reason="invalid_token",
            user_message="Das Formular ist abgelaufen oder ungültig. Bitte laden Sie die Seite neu und versuchen Sie es erneut.",
        )

    if not isinstance(payload, dict) or str(payload.get("c")) != str(collection.id):
        logger.warning("Spam blocked [collection_mismatch] collection=%s ip=%s", collection.id, ip)
        return SpamCheckResult(
            allowed=False,
            silent_drop=False,
            reason="collection_mismatch",
            user_message="Das Formular ist ungültig. Bitte laden Sie die Seite neu.",
        )

    issued_at = payload.get("t")
    if not isinstance(issued_at, (int, float)) or (time.time() - float(issued_at)) < min_seconds:
        logger.warning("Spam blocked [too_fast] collection=%s ip=%s", collection.id, ip)
        return SpamCheckResult(
            allowed=False,
            silent_drop=False,
            reason="too_fast",
            user_message="Das Formular wurde zu schnell abgesendet. Bitte warten Sie einen kurzen Moment und versuchen Sie es erneut.",
        )

    # 4. Single-Use Nonce (Replay-Schutz)
    nonce = str(payload.get("n") or "")
    nonce_key = f"lk_spam_nonce:{nonce}"
    if not nonce or cache.get(nonce_key):
        logger.warning("Spam blocked [replay] collection=%s ip=%s", collection.id, ip)
        return SpamCheckResult(
            allowed=False,
            silent_drop=False,
            reason="replay",
            user_message="Diese Anfrage wurde bereits übermittelt. Bitte laden Sie die Seite neu.",
        )

    # 5. Proof-of-Work OR <noscript> Math Fallback
    if is_pow_enabled():
        pow_nonce = (request.POST.get(POW_FIELD) or "").strip()
        math_ans = (request.POST.get(MATH_FIELD) or "").strip()
        pow_salt = str(payload.get("s") or "")
        pow_diff = int(payload.get("d") or 0)
        expected_math = str(payload.get("m"))

        pow_ok = bool(pow_nonce) and verify_pow(pow_salt, pow_nonce, pow_diff)
        math_ok = bool(math_ans) and math_ans == expected_math
        if not (pow_ok or math_ok):
            logger.warning("Spam blocked [pow_failed] collection=%s ip=%s", collection.id, ip)
            return SpamCheckResult(
                allowed=False,
                silent_drop=False,
                reason="pow_failed",
                user_message="Sicherheitsprüfung fehlgeschlagen. Bitte laden Sie das Formular neu oder lösen Sie die Rechenaufgabe.",
            )

    # 6. Duplicate Guard
    dup_window = int(_cfg("LIST_KIT_SPAM_DUPLICATE_WINDOW", 600))
    dup_key = f"lk_spam_dup:{_duplicate_fingerprint(request, collection)}"
    if dup_window > 0 and cache.get(dup_key):
        logger.warning("Spam blocked [duplicate] collection=%s ip=%s", collection.id, ip)
        return SpamCheckResult(allowed=False, silent_drop=True, reason="duplicate")

    # 7. Content / Link Heuristics (Silent Drop)
    content_reason = _check_content_heuristics(request, collection)
    if content_reason:
        logger.warning("Spam blocked [%s] collection=%s ip=%s", content_reason, collection.id, ip)
        return SpamCheckResult(allowed=False, silent_drop=True, reason=content_reason)

    # Passed all checks: record nonce, rate-limit counter, duplicate fingerprint
    cache.set(nonce_key, 1, timeout=max_age)
    _rate_limit_increment(ip, collection.id)
    if dup_window > 0:
        cache.set(dup_key, 1, timeout=dup_window)

    return SpamCheckResult(allowed=True)
