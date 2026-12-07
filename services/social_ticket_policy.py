"""Ticket domain helpers. No Discord or DB imports; no side effects."""
from dataclasses import dataclass
from html import escape

ACTIVE = ('creating', 'open', 'closing', 'reopening', 'review')
@dataclass(frozen=True)
class Config:
    guild_id: int
    category_id: int
    log_channel_id: int
    staff_ids: tuple[int, ...]
    def __post_init__(self):
        ids = (self.guild_id, self.category_id, self.log_channel_id, *self.staff_ids)
        if not self.staff_ids or any(type(i) is not int or i <= 0 for i in ids):
            raise ValueError('Ticket configuration incomplete')
        if len(set(ids)) != len(ids):
            raise ValueError('Ticket configuration collision')

def permitted(action, state, *, owner=False, staff=False, claimed=False):
    if action == 'claim': return state == 'open' and staff and not claimed
    if action == 'unclaim': return state == 'open' and staff and claimed
    if action == 'close': return state == 'open' and (owner or staff)
    if action == 'reopen': return state == 'closed' and staff
    return False

def reason(text):
    text = text.strip()
    if not 1 <= len(text) <= 1000: raise ValueError('Укажи причину (1–1000 символов).')
    return text

def transcript(ticket_id, messages):
    # No remote HTML, scripts, images or hyperlinks. Keep attachments metadata only.
    parts = ['<!doctype html><html lang="ru"><meta charset="utf-8">',
             '<title>Тикет '+escape(str(ticket_id))+'</title>',
             '<style>body{background:#202024;color:#eee;font:15px Arial;max-width:850px;margin:24px auto;padding:12px}article{border-bottom:1px solid #555;padding:12px}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit}small{color:#aaa}</style>',
             '<h1>Тикет '+escape(str(ticket_id))+'</h1>',
             '<p>Снимок переписки. Вложения: только имена и размеры, без содержимого.</p>']
    for m in messages:
        parts.append('<article><b>'+escape(str(m['author']))+'</b> <small>'+escape(str(m['timestamp']))+'</small><pre>'+escape(str(m['content']))+'</pre>')
        for a in m.get('attachments', []):
            parts.append('<p>Вложение: '+escape(str(a['name']))+' ('+escape(str(a['size']))+' байт)</p>')
        parts.append('</article>')
    parts.append('</html>')
    return ''.join(parts).encode('utf-8')
