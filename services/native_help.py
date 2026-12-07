"""Curated help for live command paths; no registration changes."""
from __future__ import annotations

SECTIONS = {
    'tournaments': ('Турниры', [
        ('/tournament hub', 'Активные турниры и история'),
        ('/top', 'Таблица лидеров'), ('/booyah', 'Зал славы'),
        ('/tournament ультиматум сетка', 'Турнирная сетка'),
        ('/tournament ультиматум статус', 'Статус турнира'),
        ('/tournament ультиматум история', 'История турниров'),
        ('/player ulti', 'Рейтинг Ультиматума'),
        ('/player ulti_history', 'История рейтинга'),
        ('/team create', 'Создать состав BR'), ('/team status', 'Моя команда'),
        ('/team delete', 'Расформировать состав'),
        ('/ff info', 'Профиль Free Fire'), ('/ff stats', 'Статистика Free Fire')]),
    'profile': ('Профиль', [
        ('/player profile', 'Профиль игрока'), ('/player history', 'История матчей'),
        ('/player rank', 'Ранг и прогресс'), ('/player set bio', 'Описание профиля'),
        ('/player set birthday', 'День рождения'), ('/whoami', 'Кто ты? ・ раз в 3 часа')]),
    'social': ('Социальное', [
        ('/status', 'Оформление активности'), ('/rep', '+1 REP участнику'),
        ('/reputation profile', 'Моя репутация'), ('/reputation stats', 'Статистика репутации'),
        ('/tag claim', 'Награда за тег'), ('/invites', 'Приглашения'),
        ('/marry', 'Предложение'), ('/player divorce', 'Расторгнуть брак'),
        ('/браки', 'Отношения'), ('/birthdays', 'Дни рождения')]),
    'economy': ('Экономика', [
        ('/economy balance', 'Кошелёк и сейф'), ('/daily', 'Бонус и серия'),
        ('/economy pay', 'Перевести монеты'), ('/economy bank status', 'Состояние банка'),
        ('/economy bank deposit', 'Пополнение'), ('/economy bank withdraw', 'Снятие'),
        ('/economy sell', 'Продажа значка или тега за 50%'),
        ('/economy bet', 'Статистика ставок'), ('/crime rob', 'Ограбление'),
        ('/crime robgroup', 'Групповое ограбление')]),
    'shop': ('Магазин', [
        ('/shop', 'Значки, теги, роли, кейсы и услуги'), ('/inventory', 'Коллекция и экипировка'),
        ('/economy sell', 'Продажа значка или тега')]),
    'games': ('Мини-игры', [
        ('/games list', 'Меню игр'), ('/games blackjack', 'Blackjack'),
        ('/games coin_flip', 'Орёл или решка'), ('/games high_low', 'Выше или ниже'),
        ('/games guess_number', 'Угадай число')]),
    'quiz': ('Quiz Time', [
        ('/quiz top', 'Топ Quiz Time'), ('/quiz stats', 'Моя статистика'),
        ('/quiz history', 'Последние вопросы')]),
    'ranks': ('Рейтинги', [
        ('/top', 'Таблица лидеров'), ('/player rank', 'Ранг и прогресс'),
        ('/player ulti', 'Ультиматум')]),
    'organizers': ('Организаторам', [
        ('/tournament create', '8, 16 или 32 ・ draft / balanced-sr / random'),
        ('/tournament delete', 'Удалить активный турнир'),
        ('/tournament log', 'Журнал действий'), ('/tournament br create', 'Создать BR'),
        ('/tournament br delete', 'Отменить BR'),
        ('/tournament ультиматум создать', 'Создать Ультиматум'),
        ('/tournament ультиматум удалить', 'Удалить Ультиматум'),
        ('/tournament ультиматум исправить', 'Исправить результат'),
        ('/vac', 'Ограничение участия'), ('/unvac', 'Снять VAC'), ('/vacs', 'Активные VAC')]),
    'admin': ('Служебные команды', [
        ('/d8panel', 'Панели сервера'), ('/socialpanel', 'Социальная карточка'),
        ('/voice', 'Управление голосовыми'), ('/voice_emergency', 'Аварийная очистка Voice Control'),
        ('/admin forcedrop', 'Спонтанное событие'), ('/admin games_status', 'Статус игр'),
        ('/admin game_off', 'Отключить игру'), ('/admin game_on', 'Включить игру'),
        ('/admin game_abort', 'Завершить зависшую сессию'), ('/admin games_stuck', 'Ручной разбор'),
        ('/quiz import', 'Импорт пакета'), ('/quiz packs', 'Пакеты'),
        ('/quiz v2_prepare', 'Подготовка пакета'), ('/quiz preview', 'Вопросы пакета'),
        ('/quiz approve', 'Одобрить пакет'), ('/quiz archive', 'Архивировать пакет'),
        ('/quiz question', 'Управление вопросом'), ('/quiz start', 'Запустить Quiz Time'),
        ('/quiz pause', 'Пауза'), ('/quiz resume', 'Продолжить'), ('/quiz skip', 'Пропустить'),
        ('/quiz cancel_round', 'Аннулировать вопрос'), ('/quiz stop', 'Завершить'),
        ('/quiz emergency_unlock', 'Аварийная очистка'), ('/quiz config', 'Конфигурация'),
        ('/presenceops', 'Диагностика Presence'), ('/presenceopresolve', 'Разбор операции'),
        ('/boosterstrip', 'Проверка бустерских цветов'), ('/games stats', 'Статистика игр')]),
    'rules': ('Правила сервера', []),
}


def options():
    import discord
    return [discord.SelectOption(label=title, value=key)
            for key, (title, _) in SECTIONS.items()]


def live_commands():
    from models.tournament import get_bot_instance
    try:
        bot = get_bot_instance()
        if bot is not None:
            return {'/' + c.qualified_name for c in bot.tree.walk_commands()
                    if hasattr(c, 'callback')}
    except Exception:
        pass
    return None


def category_embed(value):
    import discord
    if value not in SECTIONS:
        return None
    title, entries = SECTIONS[value]
    if value == 'rules':
        desc = ('Актуальные правила находятся в канале правил сервера.\n'
                'Срок ограничения за нарушение определяет администрация.\n'
                'При вопросах используй тикет.')
    else:
        live = live_commands()
        rows = [f'`{cmd}` — {description}' for cmd, description in entries
                if live is None or cmd in live]
        desc = '\n'.join(rows) or 'Нет доступных команд в этом разделе.'
        if value in ('organizers', 'admin'):
            desc = '-# Только при наличии соответствующих прав.\n' + desc
        if value == 'shop':
            desc += '\n\n-# Оплата монетами и REP. Подарки предметов отключены.'
        if value == 'social':
            desc += '\n\n-# Первая установка активности бесплатна; смена — 3 REP.'
    return discord.Embed(title=f'◜ {title.lower()}', description=desc, color=0x454545)


def main_embed():
    import discord
    return discord.Embed(title='◜ команды', description=(
        'Выбери раздел, чтобы посмотреть команды.\n\n'
        'Профиль ・ Социальное ・ Магазин ・ Экономика\n'
        'Мини-игры ・ Quiz Time ・ Турниры ・ Рейтинги\n'
        '-# Действия организаторов и владельца требуют прав.'), color=0x454545)
