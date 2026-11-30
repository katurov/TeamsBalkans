"""PII masking applied to every string the MCP returns (and to texts before vectorisation)."""
from __future__ import annotations

import logging
import os
import re
from typing import Any

log = logging.getLogger("pb_mcp.redact")

EMAIL_MASK = "[email hidden]"
PHONE_MASK = "[phone hidden]"
THREAD_MASK = "[quoted correspondence removed]"
SECRET_MASK = "[hidden]"

EMAIL_RE = re.compile(r"(?<![\w.+-])[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}(?![\w-])")
# international: +381 64 123 4567, 00381641234567, +1 (555) 123-4567
PHONE_INTL_RE = re.compile(
    r"(?<![\w+/=])(?:\+|00)[1-9]\d{0,2}[\s.\-/]?(?:\(\d{1,4}\)[\s.\-/]?)?\d{1,4}(?:[\s.\-/]?\d{2,4}){1,4}(?![\w/])"
)
# Serbian / regional local numbers: 064 123 4567, 011/123-4567, 0641234567
PHONE_LOCAL_RE = re.compile(r"(?<![\w+/.\-])0\d{1,2}[\s/\-]?\d{3}[\s\-]?\d{3,4}(?![\w/.\-])")
PHONE_LABEL_RE = re.compile(r"(?i)\b(tel|telefon|phone|mob|mobile|моб|тел|телефон|viber|whatsapp)\.?\s*[:.]?\s*\+?[\d\s()./\-]{7,20}\d")
THREAD_RE = re.compile(
    r"(?is)(?:^|\n)[^\n]{0,120}?(?:\bOn\s[^\n]{4,200}?\bwrote:|-{2,}\s*Original Message\s*-{2,}|-{2,}\s*Forwarded message\s*-{2,}"
    r"|Пересылаемое сообщение|Dana\s[^\n]{4,120}?\bje napisao|\bpiše:\s*$).*$"
)
INVITE_RE = re.compile(r"(?i)\b(?:https?://)?(?:t\.me/(?:\+|joinchat/)[\w\-]+|[\w.-]*zoom\.us/[jw]/[\w?=&.\-]+|meet\.google\.com/[a-z]{3}-[a-z]{4}-[a-z]{3})")
URL_SECRET_PARAM_RE = re.compile(r"(?i)([?&](?:tk|token|uuid|pwd|key|sig|auth|access_token)=)[^&#\s]+")
PIN_RE = re.compile(r"(?i)\b(PIN|passcode|код доступа|lozinka)\s*[:#]?\s*\d{4,}")
IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){3,7}(?:\s?[A-Z0-9]{1,3})?\b")
RS_ACCOUNT_RE = re.compile(r"\b\d{3}-\d{6,13}-\d{2}\b")
UUIDISH_RE = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b|\b[0-9a-f]{16,64}\b")
JMBG_RE = re.compile(r"(?<!\d)\d{13}(?!\d)")


def _jmbg_valid(s: str) -> bool:
    d = [int(c) for c in s]
    k = 11 - ((7 * (d[0] + d[6]) + 6 * (d[1] + d[7]) + 5 * (d[2] + d[8]) + 4 * (d[3] + d[9]) + 3 * (d[4] + d[10]) + 2 * (d[5] + d[11])) % 11)
    k = 0 if k > 9 else k
    return k == d[12]


def _allowlist() -> set[str]:
    raw = os.environ.get("PB_EMAIL_ALLOWLIST", "")
    return {x.strip().lower() for x in raw.split(",") if x.strip()}


def _local_phone(s: str) -> bool:
    d = _digits(s)
    return d >= 9 or (d >= 8 and any(c in s for c in " -/"))


def _digits(s: str) -> int:
    return sum(c.isdigit() for c in s)


def redact(text: Any, *, context: str = "") -> Any:
    """Mask emails, phones, thread tails, invites, tokens, IBAN/JMBG. Non-strings pass through."""
    if not isinstance(text, str) or not text:
        return text
    hits: list[str] = []
    out = text

    def sub(rx: re.Pattern, repl, kind: str):
        nonlocal out
        new, n = rx.subn(repl, out)
        if n:
            hits.append(kind)
            out = new

    sub(THREAD_RE, "\n" + THREAD_MASK, "thread")
    allow = _allowlist()
    sub(EMAIL_RE, lambda m: m.group(0) if m.group(0).lower() in allow else EMAIL_MASK, "email")
    sub(INVITE_RE, SECRET_MASK, "invite")
    sub(URL_SECRET_PARAM_RE, lambda m: m.group(1) + SECRET_MASK, "url_token")
    sub(PIN_RE, lambda m: m.group(1) + " " + SECRET_MASK, "pin")
    sub(IBAN_RE, lambda m: SECRET_MASK if _digits(m.group(0)) >= 10 else m.group(0), "iban")
    sub(RS_ACCOUNT_RE, SECRET_MASK, "account")
    sub(JMBG_RE, lambda m: SECRET_MASK if _jmbg_valid(m.group(0)) else m.group(0), "jmbg")
    # protect UUIDs / hex ids from the phone patterns
    protected: list[str] = []

    def _protect(m):
        protected.append(m.group(0))
        return f"\x00{len(protected) - 1}\x00"

    out = UUIDISH_RE.sub(_protect, out)
    sub(PHONE_LABEL_RE, lambda m: m.group(1) + ": " + PHONE_MASK, "phone")
    sub(PHONE_INTL_RE, lambda m: PHONE_MASK if _digits(m.group(0)) >= 8 else m.group(0), "phone")
    sub(PHONE_LOCAL_RE, lambda m: PHONE_MASK if _local_phone(m.group(0)) else m.group(0), "phone")
    if protected:
        out = re.sub(r"\x00(\d+)\x00", lambda m: protected[int(m.group(1))], out)
    if hits and out != text:
        # log type of PII and where, never the value
        log.info("redacted %s in %s", ",".join(sorted(set(hits))), context or "-")
    return out


def redact_obj(obj: Any, context: str = "") -> Any:
    """Recursively redact strings inside dicts/lists/pydantic dumps."""
    if isinstance(obj, str):
        return redact(obj, context=context)
    if isinstance(obj, dict):
        return {k: redact_obj(v, context) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact_obj(v, context) for v in obj]
    return obj


PII_PATTERNS = [EMAIL_RE, re.compile(r"\bwrote:"), re.compile(r"\+381[\s\d]{6,}")]


def contains_pii(text: str) -> bool:
    if not isinstance(text, str):
        return False
    text = UUIDISH_RE.sub(" ", text)
    if EMAIL_RE.search(text) and EMAIL_MASK not in text:
        return any(m.group(0).lower() not in _allowlist() for m in EMAIL_RE.finditer(text))
    if re.search(r"\bOn\s.{4,200}?\bwrote:", text, re.S):
        return True
    for rx in (PHONE_INTL_RE, PHONE_LOCAL_RE):
        for m in rx.finditer(text):
            if _digits(m.group(0)) >= 9 or (rx is PHONE_INTL_RE and _digits(m.group(0)) >= 8):
                return True
    return False
