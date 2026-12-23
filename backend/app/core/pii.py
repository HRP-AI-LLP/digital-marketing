"""Masking of personal data (DPDP Rules 2025, rule 6(1)(a): "encryption, obfuscation, masking or the use of virtual
tokens").

- redact(): before text leaves the studio for an AI provider (they are data processors, mostly outside India),
  e-mail addresses, phone numbers and identity, card and account numbers are replaced with placeholders. The AI
  doesn't need them to suggest a reply or read the tone.
- mask_email(), mask_ip(), mask_phone(): how such values are shown on screens and in logs.
"""

from __future__ import annotations

import ipaddress
import re

EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
# Indian mobile numbers (+91 optional) and other international numbers written with a +country code
PHONE = re.compile(r"(?<![\w+])(?:(?:\+|00)91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}(?!\d)|(?<![\w])\+\d{1,3}[\s-]?\d[\d\s-]{6,13}\d(?!\d)")
AADHAAR = re.compile(r"(?<!\d)[2-9]\d{3}[\s-]?\d{4}[\s-]?\d{4}(?!\d)")
PAN = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")
CARD = re.compile(r"(?<!\d)(?:\d{4}[\s-]){3}\d{1,7}(?!\d)|(?<!\d)\d{13,19}(?!\d)")
ACCOUNT = re.compile(r"(?i)\b(?:a/?c|acct|account)(?:\s*(?:no|number|#))?[.:\s#-]*\d{9,18}\b")
IFSC = re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b")
UPI = re.compile(r"\b[\w.-]{2,}@(?:ok\w+|upi|ybl|paytm|ibl|axl|apl|icici|sbi|hdfcbank)\b", re.I)


def _luhn(number: str) -> bool:
    digits = [int(c) for c in re.sub(r"\D", "", number)]
    if not 13 <= len(digits) <= 19:
        return False
    total = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def redact(text: str | None) -> str:
    """Personal identifiers replaced with placeholders (for text sent to an AI provider)."""
    if not text:
        return text or ""
    t = UPI.sub("[UPI id]", text)
    t = EMAIL.sub("[email]", t)
    t = ACCOUNT.sub("[account number]", t)
    t = CARD.sub(lambda m: "[card number]" if _luhn(m.group(0)) else m.group(0), t)
    t = AADHAAR.sub("[ID number]", t)
    t = PHONE.sub("[phone]", t)
    t = PAN.sub("[ID number]", t)
    return IFSC.sub("[bank code]", t)


def redact_obj(value):
    """redact() through dicts and lists (prompt payloads)."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, list):
        return [redact_obj(v) for v in value]
    if isinstance(value, dict):
        return {k: redact_obj(v) for k, v in value.items()}
    return value


def mask_email(email: str | None) -> str | None:
    if not email or "@" not in email:
        return email
    name, _, domain = email.partition("@")
    return f"{name[:1]}{'•' * max(2, min(6, len(name) - 1))}@{domain}"


def mask_phone(phone: str | None) -> str | None:
    if not phone:
        return phone
    digits = re.sub(r"\D", "", phone)
    return ("•" * max(0, len(digits) - 4) + digits[-4:]) if len(digits) > 4 else "••••"


def mask_ip(ip: str | None) -> str | None:
    """Network part only: 203.0.113.x, 2001:db8:85a3::x."""
    if not ip:
        return ip
    try:
        addr = ipaddress.ip_address(ip.strip().split("%")[0])
    except ValueError:
        return "•••"
    if addr.version == 4:
        return ".".join(str(addr).split(".")[:3]) + ".x"
    return str(ipaddress.ip_network(f"{addr}/48", strict=False).network_address).rstrip(":") + "::x"
