"""Pure UI contracts. The service remains authoritative for OAuth/session state."""
from urllib.parse import urlsplit
import re

MAX_TEMPLATES = 25
ID = re.compile(r'[a-z0-9_]{1,60}\Z')

# REP-стоимость смены оформления (I8). Предпросмотр и первая успешная
# установка бесплатны; повторная установка последнего — тоже.
INSTALL_COST_REP = 3


def validate_catalog(data):
    if not isinstance(data, dict) or type(data.get('kill_switch')) is not bool:
        raise ValueError('invalid catalog')
    templates = data.get('templates')
    if not isinstance(templates, list) or not 1 <= len(templates) <= MAX_TEMPLATES:
        raise ValueError('invalid catalog size')
    seen = set()
    for t in templates:
        if not isinstance(t, dict) or not isinstance(t.get('id'), str) or not ID.fullmatch(t['id']) or t['id'] in seen:
            raise ValueError('invalid template id')
        seen.add(t['id'])
        if not isinstance(t.get('display_name'), str) or not 1 <= len(t['display_name']) <= 100:
            raise ValueError('invalid template title')
        if not isinstance(t.get('details'), str) or len(t['details']) > 128:
            raise ValueError('invalid details')
        if not isinstance(t.get('image'), str):
            raise ValueError('invalid image')
        u = urlsplit(t['image'])
        if u.scheme != 'https' or not u.hostname or u.username or u.password or u.fragment:
            raise ValueError('invalid image URL')
        if t.get('activity_type') not in (0, 1, 2, 3, 5) or t.get('timer') not in ('elapsed','progress','none'):
            raise ValueError('invalid activity')
        if t.get('emoji_name') is not None and not isinstance(t['emoji_name'], str):
            raise ValueError('invalid emoji')
    return data


def template_by_id(catalog, value):
    return next((t for t in catalog['templates'] if t['id'] == value), None)


def validate_state(data):
    if not isinstance(data, dict) or type(data.get('linked')) is not bool or type(data.get('connected')) is not bool:
        raise ValueError('status unknown')
    if data['linked']:
        if type(data.get('enabled')) is not bool:
            raise ValueError('status unknown')
    elif data['connected']:
        raise ValueError('contradictory status')
    return data


def state_text(user, catalog):
    if user is None:
        return 'Не удалось проверить состояние активности.'
    if not user['linked']:
        return 'Discord не подключён · можно смотреть оформления'
    tpl = template_by_id(catalog, user.get('template_id'))
    name = tpl['display_name'] if tpl else 'Оформление не выбрано'
    if user.get('enabled') and user.get('connected'):
        return f'**{name}** · сессия активна'
    if user.get('enabled') and user.get('status') == 'offline':
        return f'**{name}** · не в сети · опубликуется при входе'
    if user.get('enabled'):
        return f'**{name}** · публикация не подтверждена'
    return 'Активность выключена'


def activity_heading(t):
    return {0:'Играет в',1:'Стримит',2:'Слушает',3:'Смотрит',5:'Соревнуется в'}[t['activity_type']] + ' ' + str(t.get('activity_name') or t['display_name'])


def oauth_url(url):
    if not isinstance(url,str): return False
    u=urlsplit(url)
    return u.scheme=='https' and u.netloc=='discord.com' and u.path in ('/oauth2/authorize','/api/v10/oauth2/authorize') and not u.fragment


def install_cost(user, template_id):
    """Стоимость установки template_id для пользователя.

    0 — первая успешная установка ещё не использована, либо повторная
    установка последнего реально установленного оформления.
    INSTALL_COST_REP — любая другая смена, включая возврат к старому.
    """
    if not isinstance(user, dict) or not user.get('linked'):
        return 0
    if not user.get('first_install_used'):
        return 0
    if user.get('last_installed_template_id') == template_id:
        return 0
    return INSTALL_COST_REP


def is_current_install(user, template_id):
    """template_id — текущее установленное оформление (для disabled-кнопки)."""
    return bool(
        isinstance(user, dict)
        and user.get('linked')
        and user.get('enabled')
        and user.get('connected')
        and user.get('last_installed_template_id') == template_id
    )


def state_fingerprint(user):
    return tuple(user.get(k) for k in ('linked','connected','enabled','status','template_id',
                                     'first_install_used','last_installed_template_id')) if user is not None else None
