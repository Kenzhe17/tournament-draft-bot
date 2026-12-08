"""Opt-in monochrome style. No IO, dispatch, persistence or publication.
Existing design helpers remain untouched until each surface is migrated.
"""
from __future__ import annotations

from types import MappingProxyType
from typing import Any, Callable, Iterable
import re

HEADING_PREFIX = '◜'
DOT = '・'
SELECT_PLACEHOLDER = ': : : : :'
PREVIOUS = '◁'
NEXT = '▷'
# Existing runtime registry keys; asset IDs must be configured separately.
# New art names do not imply new runtime keys or new uploads.
ICONS = MappingProxyType({
    'coin': ('coin', ''), 'rep': ('rep', ''),
    'heart': ('heart', '♡'), 'relationship': ('heart', '♡'),
    'sparkle': ('sparkle', '✧'), 'flower': ('flower', '✿'),
    'wing': (None, ''), 'tag': (None, ''),
    'boost': ('boost', ''), 'invite': ('invite', '✉'),
})
_TAG = re.compile(r'<a?:[a-zA-Z0-9_]{2,32}:[1-9][0-9]{14,19}>\Z')

def icon(key: str, *, guild: Any = None, resolver: Callable[..., Any] | None = None) -> str:
    """Only configured, validated custom emoji; use quiet fallback otherwise.
    For unbound new asset keys do not invent a runtime ID or alias.
    Without a guild, don't assume an emoji is usable on this surface.
    """
    if key not in ICONS:
        raise KeyError(key)
    runtime, fallback = ICONS[key]
    if runtime is None or guild is None:
        return fallback
    if resolver is None:
        from utils.design.emojis import resolve_rz_emoji
        resolver = resolve_rz_emoji
    result = resolver(runtime, guild=guild)
    value = getattr(result, 'text', '')
    if getattr(result, 'custom', False) and isinstance(value, str) and _TAG.fullmatch(value):
        return value
    return fallback

def decorative_icon(key: str, *, guild: Any = None, resolver=None) -> str:
    """No Unicode substitutes for decorative custom emoji."""
    value = icon(key, guild=guild, resolver=resolver)
    return value if _TAG.fullmatch(value) else ''


def heading(label: str) -> str:
    label = label.strip()
    if not label or '\n' in label or '\r' in label:
        raise ValueError('heading must be a nonempty single line')
    return f'{HEADING_PREFIX} {label}'

def line(text: str, marker: str = '') -> str:
    return f'{marker} {DOT} {text}' if marker else f'{DOT} {text}'

def amount(value: int, *, guild: Any = None, resolver=None) -> str:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError('amount must be an integer from the business result')
    symbol = icon('coin', guild=guild, resolver=resolver)
    return ' '.join(part for part in (symbol, f'{value:,}'.replace(',', ' ')) if part)

def welcome_rules_line(rules_reference: str, *, guild: Any = None, resolver=None) -> str:
    """Same flower icon as birthdays; never a checkmark."""
    return line(f'прочитай {rules_reference}', icon('flower', guild=guild, resolver=resolver))

def compact_text(title: str, body: str, *, footer: str | None = None) -> str:
    """Trusted presentation strings; escape untrusted fields at their call sites."""
    if not body.strip():
        raise ValueError('body is required')
    text = f'{heading(title)}\n{body}'
    if footer and footer.strip():
        text += f'\n-# {footer.strip()}'
    if len(text) > 2000:
        raise ValueError('compact card exceeds text limit; use a paginated surface')
    return text

def compact_view(title: str, body: str, *, footer: str | None = None,
                 thumbnail: str | None = None, rows: Iterable[Any] = (),
                 terminal: bool = False, timeout: float | None = 180.0):
    """Build native CV2 components, without sending them or changing callbacks.
    Rows must be NEW ActionRows carrying original authorized callbacks/custom IDs.
    Terminal state accepts no controls. Caller owns privacy and mention policy.
    """
    rows = tuple(rows)
    if terminal and rows:
        raise ValueError('terminal cards cannot retain action rows')
    if len(rows) > 5:
        raise ValueError('use at most five action rows')
    text = compact_text(title, body, footer=footer)
    import discord
    for row in rows:
        if not isinstance(row, discord.ui.ActionRow):
            raise TypeError('expected discord.ui.ActionRow')
        if getattr(row, 'parent', None) is not None or getattr(row, 'view', None) is not None:
            raise ValueError('action row already belongs to another view')
    count = 1 + (3 if thumbnail else 1) + (1 if rows else 0) + sum(1+len(r.children) for r in rows)
    if count > 40:
        raise ValueError('component limit exceeded')
    content = discord.ui.TextDisplay(content=text)
    if thumbnail:
        content = discord.ui.Section(content, accessory=discord.ui.Thumbnail(media=thumbnail))
    container = discord.ui.Container(content)
    if rows:
        container.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))
        for row in rows:
            container.add_item(style_action_row(row))
    view = discord.ui.LayoutView(timeout=timeout)
    view.add_item(container)
    return view

def no_mentions():
    """Safe explicit default for non-pinging surfaces. Do not auto-apply globally."""
    import discord
    return discord.AllowedMentions.none()


def select_copy(value: str) -> str:
    """Display copy only. Preserve time, URLs, Discord markup and technical IDs."""
    if not isinstance(value,str): raise TypeError('select display text must be str')
    if re.fullmatch(r'(?::\s*){2,}',value): return ' '.join(':' for _ in range(value.count(':')))
    # Split only a prose separator between words; don't touch URLs, mention/emoji tags, or times.
    tokens=re.split(r'(<[^>]+>|https?://\S+|`[^`]*`|\b\d{1,2}:\d{2}(?::\d{2})?\b)',value)
    for index in range(0,len(tokens),2):
        tokens[index]=re.sub(r'(?<=\w)\s*:\s*(?=\w|\(|$)', ' : ',tokens[index])
    return ''.join(tokens)


def style_select(item):
    """Apply the shared placeholder and visible option text; preserve dispatch values."""
    item.placeholder=SELECT_PLACEHOLDER
    for option in getattr(item,'options',()):
        for field in ('label','description'):
            text=getattr(option,field,None)
            if text is not None:
                formatted=select_copy(text)
                if len(formatted)>100: raise ValueError('formatted select copy exceeds Discord limit')
                setattr(option,field,formatted)
    return item


def style_action_row(row):
    """Works on fresh rows; does not alter callbacks, IDs or disabled state."""
    for item in getattr(row,'children',()):
        if hasattr(item,'placeholder') and hasattr(item,'options'): style_select(item)
    return row
