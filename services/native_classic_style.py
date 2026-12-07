"""Classic 4×4 rendering only. Existing View/compose owns buttons and IDs."""
from __future__ import annotations

MODE = {'draft': 'Драфт', 'balanced-sr': 'Баланс по SR', 'random': 'Случайно',
        'elo': 'ELO', 'skill': 'SR', 'random-auto': 'Автораспределение'}
REG = {'open': 'Набор открыт', 'closed': 'Набор закрыт', 'isolated': 'Изолирован'}


def header(tournament, phase=''):
    size = int(tournament.size.value)
    title = '◜ битва отрядов' + (' ・ ' + phase if phase else '')
    return title, f'-# 4×4 ・ {size} игроков ・ {size // 4} команд'


def registration_text(tournament, sections, count):
    _, sub = header(tournament)
    status = REG.get(tournament.registration.value, tournament.registration.value)
    mode = MODE.get(tournament.formation_mode.value, tournament.formation_mode.value)
    org = f'<@{tournament.organizer_id}>' if tournament.organizer_id else 'Не указан'
    return (f'{sub}\n**{status}** ・ **{count}/{tournament.size.value}**\n'
            f'Режим : {mode}\nОрганизатор : {org}\n\n'
            + '\n\n'.join(sections)
            + '\n\n-# Участники с тегом r!z3 могут войти в закрытый турнир при наличии места.')


def draft_text(tournament, sections, current):
    _, sub = header(tournament)
    completed = sum(1 for choices in tournament.picks.values() for p in choices.values() if p)
    return (f'{sub}\n**Круг {tournament.current_circle} из 4** ・ '
            f'{completed}/{tournament.captain_count * 3} выборов\n{current}\n\n'
            + '\n\n'.join(sections))
