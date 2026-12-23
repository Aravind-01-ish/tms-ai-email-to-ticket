"""Review signals only. An email reference does not authorize a ticket update."""
import re
import unicodedata

FOLLOWUP_METHOD = "FOLLOWUP_REVIEW"
FOLLOWUP_REASON = "Potential service follow-up requires verification"

# Local ticket_service creates TMS- followed by eight alphanumeric characters.
_REFERENCE = re.compile(r"\btms\s*[-‐‑‒–—−]\s*([a-z0-9]{8})\b")
# Review common mail quote boundaries when a reply carries a ticket reference.
_QUOTE = re.compile(
    r"^(?:[ \t]*>|[ \t]*-+\s*(?:original message|forwarded message)|"
    r"[ \t]*on [^\n]{1,500} wrote:|[ \t]*from:)", re.IGNORECASE | re.MULTILINE
)
_PLACEHOLDER = re.compile(r"\bticket_id\b")
_CONTEXT = re.compile(
    r"\b(?:ticket|service request|support case|support request|"
    r"repair|technician|complaint)\b"
)
_INTENT = re.compile(
    r"\b(?:follow(?:ing)?[ -]?up|re[ -]?open|any updates?|update on|"
    r"status of|still (?:waiting|unresolved)|previously reported|"
    r"existing (?:service request|support case|ticket|complaint))\b"
)


def _normalize(subject, body):
    value = unicodedata.normalize("NFKC", f"{subject or ''}\n{body or ''}")
    return " ".join(value.casefold().split())


def references(subject, body):
    """Return distinct normalized ID hints, including any quoted references."""
    return {f"TMS-{m[1].upper()}" for m in _REFERENCE.finditer(_normalize(subject, body))}


def needs_followup_review(subject: str | None, body: str | None) -> bool:
    text = _normalize(subject, body)
    return bool(_REFERENCE.search(text) or _PLACEHOLDER.search(text)
                or (_INTENT.search(text) and _CONTEXT.search(text)))


def needs_manual_resolution(subject, body, duplicate):
    """Protect ambiguous technical follow-ups from unrelated similarity matches."""
    ids = references(subject, body)
    if _PLACEHOLDER.search(_normalize(subject, body)):
        return True
    if ids:
        quote = _QUOTE.search(body or "")
        if quote and references("", body[quote.start():]):
            return True
        return not (
            len(ids) == 1 and duplicate.get("status") == "DUPLICATE"
            and duplicate.get("reason") == "Explicit ticket ID reference"
            and duplicate.get("ticket_id") in ids
        )
    if duplicate.get("status") == "DUPLICATE":
        return True  # Never auto-update without a canonical reference in the raw email.
    # A service follow-up with no existing match should not open another ticket.
    return duplicate.get("status") == "NEW" and needs_followup_review(subject, body)
