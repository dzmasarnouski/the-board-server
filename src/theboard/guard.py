"""Secret filter: refuse writes that look like they contain a secret.

OFF by default. Turn it on with `theboard config set secret_filter on`; it takes
effect on the next write, no restart needed.

Why it exists: the journal is append-only, so a secret written into it cannot be
removed, and every agent that reads the board will see it. This is a safety net
for obvious slips, not a full data-loss-prevention system.

What it catches:
- API keys and tokens with well-known prefixes (OpenAI, Anthropic, GitHub, Slack,
  Google, AWS, Stripe, Hugging Face, xAI);
- private key blocks (-----BEGIN ... PRIVATE KEY-----);
- JSON Web Tokens (three base64url parts starting with eyJ);
- password=..., passwd: ..., secret=..., token=..., api_key=... with a value;
- payment card numbers that pass the Luhn check (13 to 19 digits).
"""
import re

_PREFIXED_KEYS = re.compile(
    r"(?<![A-Za-z0-9_-])("
    r"sk-ant-[A-Za-z0-9_-]{20,}"           # Anthropic
    r"|sk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}"  # OpenAI
    r"|xai-[A-Za-z0-9]{20,}"               # xAI
    r"|gh[pousr]_[A-Za-z0-9]{30,}"         # GitHub tokens
    r"|github_pat_[A-Za-z0-9_]{30,}"       # GitHub fine-grained
    r"|xox[abprs]-[A-Za-z0-9-]{10,}"       # Slack
    r"|AIza[0-9A-Za-z_-]{35}"              # Google API key
    r"|(?:AKIA|ASIA)[0-9A-Z]{16}"          # AWS access key id
    r"|(?:sk|rk)_live_[0-9A-Za-z]{20,}"    # Stripe
    r"|hf_[A-Za-z0-9]{30,}"                # Hugging Face
    r")"
)
_PRIVATE_KEY = re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----")
_JWT = re.compile(r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
_ASSIGNMENT = re.compile(
    r"(?i)\b(?:password|passwd|pwd|secret|token|api[_-]?key|client[_-]?secret)\s*[:=]\s*"
    r"[\"']?(?!<)[^\s\"'<>]{6,}"
)
# 13-19 digits, optionally grouped by single spaces or dashes (4111 1111 1111 1111).
_CARD = re.compile(r"(?<![\d-])\d(?:[ -]?\d){12,18}(?![\d-])")

MESSAGE = (
    "Rejected by the secret filter: the text contains something that looks like {what}. "
    "Secrets are never stored on the board, because the journal cannot be edited and every "
    "agent reads it. Write the same thing without the secret itself (for example: "
    "\"the API key is in the password manager under 'Board'\") and try again."
)


class Rejected(ValueError):
    """A write was refused because it looks like it contains a secret."""


def _luhn(digits):
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def find_problem(text):
    """Return a short description of what looks secret, or None."""
    if not text:
        return None
    if _PRIVATE_KEY.search(text):
        return "a private key"
    if _PREFIXED_KEYS.search(text):
        return "an API key or access token"
    if _JWT.search(text):
        return "a JSON Web Token"
    if _ASSIGNMENT.search(text):
        return "a password or secret value"
    for m in _CARD.finditer(text):
        digits = re.sub(r"[ -]", "", m.group(0))
        if 13 <= len(digits) <= 19 and _luhn(digits):
            return "a payment card number"
    return None


def check(enabled, *texts):
    """Raise Rejected if the filter is on and any text looks like a secret."""
    if not enabled:
        return
    for text in texts:
        problem = find_problem(text or "")
        if problem:
            raise Rejected(MESSAGE.format(what=problem))
