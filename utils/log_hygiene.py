"""Bound visible diagnostic text without suppressing durable audit logs."""
from __future__ import annotations
import re

# Best-effort only: do not claim to detect all secrets.
_SECRET = re.compile(r'(?i)\b(?:postgres(?:ql)?|redis|rediss)://[^\s<>`]+|\b(?:authorization\s*[:=]\s*(?:bearer|bot)\s+|(?:token|password|secret|api[_-]?key)\s*[:=]\s*)[^\s,;<>`]+')


def diagnostic_text(value, limit=3000):
    text = _SECRET.sub('[скрыто]', str(value))
    # Bound Discord's embed description and neutralize mentions in the
    # content itself as defense in depth; send uses AllowedMentions.none.
    text = text.replace('@', '@\u200b')
    return text if len(text) <= limit else text[:limit - 1] + '…'
