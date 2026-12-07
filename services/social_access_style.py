"""D8 rev7: unified organizer card and fail-closed ORG authorization policy.
Local candidate; no DB writes, role changes, scheduler or Discord publication.
"""
from utils.design.social_style import heading, style_action_row
ACCESS_ROLE_ID = 1566949895078940672
ACCESS_MAX_HOLDERS = 10
ACCESS_IDS = ('access:join', 'access:leave', 'access:guide')
ORG_IDS = ('org_panel_role_0','org_panel_role_1','org_panel_role_2','org_panel_admin_release','org_panel_reset')
DENIED = 'Для получения роли организатора нужна роль «Доступ». Подай заявку в этой панели.'
UNVERIFIED = 'Не удалось проверить роль «Доступ». Попробуй позже.'

def has_access_role(member):
    # Exact configured ID only — admin status, role names, string IDs
    # and missing/zero configuration never grant access (fail-closed).
    try:
        from config import ACCESS_ROLE_ID as rid
        rid = int(rid or 0)
    except Exception:
        rid = ACCESS_ROLE_ID
    if rid <= 0:
        return False
    return any(getattr(r, 'id', None) == rid for r in (getattr(member, 'roles', None) or ()))

async def verify_org_press(guild, user_id):
    """Call inside the existing ORG mutation lock, before any role/state write.
    Return (fresh member or None, error or None). No cached member fallback.
    Administrative release/reset uses its separate existing policy.
    """
    if guild is None or not user_id:
        return None, UNVERIFIED
    try:
        member = await guild.fetch_member(user_id)
    except Exception:
        return None, UNVERIFIED
    if getattr(member, 'id', None) != user_id:
        return None, UNVERIFIED
    return (member, None) if has_access_role(member) else (None, DENIED)

def binding_matches(guild_id, channel_id, message_id, canonical):
    """The unified panel must be bound to a confirmed canonical triple."""
    return bool(guild_id and channel_id and message_id and canonical and tuple(canonical)==(guild_id,channel_id,message_id))

def panel_model(*, holders, limit, queue_count, next_rotation, last, slots):
    if limit != ACCESS_MAX_HOLDERS or queue_count < 0 or [s[0] for s in slots] != ['ORG-1','ORG-2','ORG-3']:
        raise ValueError('invalid context')
    access = (f'**◜ ротация доступа** ・ {len(holders)}/{limit}\n' + ('\n'.join(f'{name} ・ {score} очк.' for name,score in holders[:limit]) or 'пока никого') + f'\n\nочередь : {queue_count}\nротация : {next_rotation or "—"}\n-# последняя замена : {last or "—"}\n-# активность : голос и подтверждённые матчи за 7 дней')
    if len(holders) > limit:
        access += f"\n-# превышен лимит : {len(holders)-limit} — требуется сверка"
    org = '**◜ роли организаторов**\n' + '\n'.join(f'**{name}** ・ '+(', '.join(names) if names else 'свободна') for name,names in slots) + '\n-# чтобы взять ORG, нужна роль «Доступ».'
    return dict(title=heading('организаторы'), description='Получите доступ и займите свободную роль.', blocks=[access,org], labels=['Подать заявку','Отозвать','Как стать организатором']+[('Сдать ' if names else 'Взять ')+name for name,names in slots]+['Сдать роль участника','Сбросить роли'])

def native_view(model, rows, *, banner_media=None):
    """Three fresh native ActionRows with real callbacks: access, slots, admin.
    Caller preserves canonical binding, persistent registrations and attachments.
    """
    import discord
    rows=tuple(rows)
    if len(rows)!=3: raise ValueError('expected access, slots, admin rows')
    c=discord.ui.Container()
    if banner_media:
        c.add_item(discord.ui.MediaGallery(discord.MediaGalleryItem(media=banner_media)))
        c.add_item(discord.ui.Separator())
    c.add_item(discord.ui.TextDisplay(content='**'+model['title']+'**\n'+model['description']))
    for block,row in zip(model['blocks'],rows[:2]):
        if len(block)>2000: raise ValueError('block too large')
        c.add_item(discord.ui.Separator())
        c.add_item(discord.ui.TextDisplay(content=block))
        c.add_item(style_action_row(row))
    c.add_item(style_action_row(rows[2]))
    v=discord.ui.LayoutView(timeout=None);v.add_item(c);return v
