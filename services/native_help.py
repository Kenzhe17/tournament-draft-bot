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
        ('/vacs', 'Активные VAC'), ('/help', 'Справка по командам'),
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
        ('/team create', 'Создать состав BR'), ('/team delete', 'Расформировать состав'),
        ('/team admin', 'Управление командами'), ('/voice', 'Управление голосовыми'),
        ('/vac', 'Ограничение участия'), ('/unvac', 'Снять VAC'), ('/vacs', 'Активные VAC')]),
    'quiz_admin': ('Quiz Time ・ управление', [
        ('/quiz import', 'Импорт SIQ'), ('/quiz packs', 'Пакеты'),
        ('/quiz v2_prepare', 'Подготовка V2'), ('/quiz preview', 'Просмотр вопросов'),
        ('/quiz approve', 'Одобрить пакет'), ('/quiz archive', 'Архивировать'),
        ('/quiz question', 'Управление вопросом'), ('/quiz start', 'Запуск'),
        ('/quiz pause', 'Пауза'), ('/quiz resume', 'Продолжить'), ('/quiz skip', 'Пропустить'),
        ('/quiz cancel_round', 'Аннулировать вопрос'), ('/quiz stop', 'Завершить'),
        ('/quiz emergency_unlock', 'Аварийная очистка'), ('/quiz config', 'Конфигурация')]),
    'panels': ('Панели и конфигурация', [
        ('/d8panel', 'Панели сервера'), ('/socialpanel', 'Социальная карточка'),
        ('/info publish', 'Инфо-центр'), ('/info update', 'Обновить инфо-центр'),
        ('/info status', 'Статус инфо-центра'), ('/info validate', 'Проверка ассетов'),
        ('/server role', 'Панель организатора'), ('/server welcome', 'Приветствия'),
        ('/server check2fa', 'Проверка прав'), ('/server off', 'Переключатели функций'),
        ('/banner preview', 'Предпросмотр'), ('/banner update', 'Обновить баннер'),
        ('/banner status', 'Статус баннера'), ('/banner leaderboard', 'Топ активности'),
        ('/banner auto', 'Автообновление'), ('/getemojiid', 'Экспорт ID эмодзи'),
        ('/boosterstrip', 'Проверка бустерских цветов'), ('/voice_emergency', 'Аварийная очистка Voice Control'),
        ('/cardrepair scan', 'Проверка карточек'), ('/cardrepair repair', 'Восстановление карточек'),
        ('/welcometest', 'Тест приветствия'), ('/birthdaytest', 'Тест поздравления'),
        ('/presenceops', 'Диагностика Presence'), ('/presenceopresolve', 'Разбор операции')]),
    'admin': ('Администрирование', [
        ('/tournament deleteall', 'Удаление активных турниров'), ('/tournament test', 'Тест турниров'),
        ('/tournament br test_fill', 'Тест BR'), ('/tournament br test_teams', 'Тест BR-команд'),
        ('/tournament br test_stats', 'Тест BR-статистики'),
        ('/tournament ультиматум test_fill', 'Тестовое заполнение'),
        ('/tournament ультиматум test_sim', 'Тестовый прогон'),
        ('/games stats', 'Статистика игр'), ('/admin edit', 'Изменение статистики'),
        ('/admin fix_userid', 'Исправить ID'), ('/admin fix', 'Сброс тестовых ботов'),
        ('/admin debug_emoji', 'Диагностика эмодзи'), ('/admin reset', 'Сброс игрока'),
        ('/admin resetprogress', 'Сброс прогресса'), ('/admin delete_thread', 'Удалить игровой тред'),
        ('/admin forcedrop', 'Спонтанное событие'), ('/admin isolate', 'Изоляция'),
        ('/admin server_audit', 'Аудит сервера'), ('/admin access_status', 'Ротация доступа'),
        ('/admin access_rotate', 'Ручная ротация'), ('/admin access_exempt', 'Исключение из ротации'),
        ('/admin games_status', 'Состояние игр'), ('/admin game_off', 'Отключить игру'),
        ('/admin game_on', 'Включить игру'), ('/admin game_abort', 'Завершить сессию'),
        ('/admin games_stuck', 'Ручной разбор сессий'), ('/reputation history', 'История REP'),
        ('/reputation adjust', 'Изменение REP'), ('/reputation invites_debug', 'Диагностика приглашений')]),
    'conditional': ('Условные функции', [
        ('/cashcup create', 'Cash Cup'), ('/cashcup panel', 'Панель Cash Cup'),
        ('/alert', 'Уведомление капитанов'), ('/тест', 'Тест Cash Cup')]),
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
        if value in ('organizers', 'admin', 'quiz_admin', 'panels', 'conditional'):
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
