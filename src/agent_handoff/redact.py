import re

_PATTERNS = [
    re.compile(pattern)
    for pattern in (
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----",
        r"\bsk-[A-Za-z0-9_-]{20,}\b",  # OpenAI, Anthropic
        r"\bsk_live_[A-Za-z0-9]{16,}\b",  # Stripe
        r"\bgh[pousr]_[A-Za-z0-9]{30,}\b",
        r"\bgithub_pat_[A-Za-z0-9_]{30,}\b",
        r"\bglpat-[A-Za-z0-9_-]{20,}\b",
        r"\bAIza[A-Za-z0-9_-]{35}",  # Google
        r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b",  # AWS access key ID
        r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b",  # Slack
        r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}",  # JWT
    )
]


def redact(text: str) -> tuple[str, int]:
    """Removes well-known credential formats, since results go from one vendor's model to another's."""
    total = 0
    for pattern in _PATTERNS:
        text, count = pattern.subn("[redacted secret]", text)
        total += count
    return text, total
