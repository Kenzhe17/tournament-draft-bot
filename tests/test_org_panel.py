"""OrgPanelView: две динамические кнопки Взять/Сдать ORG-N.

Проверяет серверную логику _handle_role_button: назначение,
сдача владельцем, админская сдача за другого, отказ постороннему,
защита от двойного назначения и обновление карточки.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import discord  # noqa: E402

ORG1, ORG2 = 101, 102
ACCESS = 900


class _Role:
    def __init__(self, rid):
        self.id = rid


class _Member:
    def __init__(self, uid, role_ids=(), *, admin=False,
                 fail_remove=False):
        self.id = uid
        self.roles = [_Role(r) for r in role_ids]
        self.guild_permissions = SimpleNamespace(administrator=admin)
        self.display_name = f"user{uid}"
        self.name = f"user{uid}"
        self.added: list[int] = []
        self.removed: list[int] = []
        self._fail_remove = fail_remove

    async def add_roles(self, role):
        self.added.append(role.id)
        self.roles.append(_Role(role.id))

    async def remove_roles(self, role):
        self.removed.append(role.id)
        if self._fail_remove:
            raise discord.Forbidden(
                SimpleNamespace(status=403), "Missing Permissions")
        self.roles = [r for r in self.roles if r.id != role.id]


class _Guild:
    def __init__(self, members):
        self.id = 1
        self.members = members
        self.roles = []
        self._by_id = {m.id: m for m in members}

    def get_role(self, rid):
        return _Role(rid) if rid in (ORG1, ORG2) else None

    def get_member(self, uid):
        return self._by_id.get(uid)

    async def fetch_member(self, uid):
        m = self._by_id.get(uid)
        if m is None:
            raise discord.NotFound(SimpleNamespace(status=404), "nf")
        return m


class _Resp:
    def __init__(self, ix):
        self._ix = ix
        self.messages = []
        self.edited = []

    async def send_message(self, content=None, **kw):
        self._ix.ephemeral.append((str(content), kw))

    async def edit_message(self, **kw):
        self.edited.append(kw)

    def is_done(self):
        return bool(self.edited)


class _Follow:
    def __init__(self, ix):
        self._ix = ix

    async def send(self, content=None, **kw):
        self._ix.followups.append(str(content))


class _Ix:
    def __init__(self, user, guild, channel_id=2):
        self.user = user
        self.guild = guild
        self.channel_id = channel_id
        self.message = SimpleNamespace(id=42)
        self.response = _Resp(self)
        self.followup = _Follow(self)
        self.ephemeral = []
        self.followups = []


@pytest.fixture()
def org_env(monkeypatch, tmp_path):
    import config
    import views.org_role_view as orv
    import services.social_access_style as sas

    monkeypatch.setattr(config, "ORG_1_ROLE_ID", ORG1)
    monkeypatch.setattr(config, "ORG_2_ROLE_ID", ORG2)
    monkeypatch.setattr(orv, "_ORG_ROLES", None)
    monkeypatch.setattr(orv, "ORG_SLOT_FILE", tmp_path / "org_slot.json")
    # «Доступ» у всех участников в тестах
    monkeypatch.setattr(sas, "has_access_role", lambda m: True)
    return orv


def _walk_items(view):
    """LayoutView → все items (Container → ActionRow → Button)."""
    out = []

    def rec(items):
        for it in items or []:
            out.append(it)
            rec(getattr(it, "children", None))

    rec(getattr(view, "children", None))
    return out


def _slot_button(view, slot: int):
    from views.org_role_view import _RoleSlotButton
    for c in _walk_items(view):
        if isinstance(c, _RoleSlotButton) and c.slot == slot:
            return c
    raise AssertionError(f"slot {slot} button not found")


def _panel_texts(view) -> str:
    out = []

    def walk(node):
        if isinstance(node, list):
            for v in node:
                walk(v)
        elif isinstance(node, dict):
            if node.get("type") == 10:
                out.append(str(node.get("content", "")))
            for k in ("components", "items"):
                if k in node:
                    walk(node[k])

    walk(view.to_components())
    return "\n".join(out)


async def _press(orv, user: _Member, guild: _Guild, slot: int) -> _Ix:
    ix = _Ix(user, guild)
    await orv._handle_role_button(ix, slot)
    return ix


class TestTakeRole:
    @pytest.mark.asyncio
    async def test_take_org1(self, org_env):
        orv = org_env
        u = _Member(1, role_ids=[ACCESS])
        guild = _Guild([u])
        ix = await _press(orv, u, guild, 0)
        state = orv.load_state()
        assert state.get_holders(ORG1) == [1]
        assert u.added == [ORG1]
        # Карточка обновлена для всех: edit_message с новой панелью
        assert ix.response.edited
        new_view = ix.response.edited[0]["view"]
        assert _slot_button(new_view, 0).label == "Сдать ORG-1"

    @pytest.mark.asyncio
    async def test_take_org2(self, org_env):
        orv = org_env
        u = _Member(2, role_ids=[ACCESS])
        guild = _Guild([u])
        ix = await _press(orv, u, guild, 1)
        state = orv.load_state()
        assert state.get_holders(ORG2) == [2]
        assert u.added == [ORG2]
        new_view = ix.response.edited[0]["view"]
        assert _slot_button(new_view, 1).label == "Сдать ORG-2"
        assert _slot_button(new_view, 0).label == "Взять ORG-1"

    @pytest.mark.asyncio
    async def test_second_user_denied(self, org_env):
        """Двойное назначение: второй участник получает отказ."""
        orv = org_env
        a = _Member(1, role_ids=[ACCESS])
        b = _Member(2, role_ids=[ACCESS])
        guild = _Guild([a, b])
        await _press(orv, a, guild, 0)
        ix = await _press(orv, b, guild, 0)
        assert orv.load_state().get_holders(ORG1) == [1]
        assert b.added == []
        assert ix.ephemeral and "администратор" in ix.ephemeral[0][0]


class TestReleaseRole:
    @pytest.mark.asyncio
    async def test_owner_releases(self, org_env):
        orv = org_env
        u = _Member(1, role_ids=[ACCESS, ORG1])
        guild = _Guild([u])
        state = orv.OrgSlotState()
        state.role_holders[ORG1] = [1]
        orv.save_state(state)
        ix = await _press(orv, u, guild, 0)
        assert orv.load_state().get_holders(ORG1) == []
        assert u.removed == [ORG1]
        new_view = ix.response.edited[0]["view"]
        assert _slot_button(new_view, 0).label == "Взять ORG-1"

    @pytest.mark.asyncio
    async def test_admin_releases_for_owner(self, org_env):
        orv = org_env
        owner = _Member(1, role_ids=[ORG1])
        admin = _Member(9, admin=True)  # без роли «Доступ»
        guild = _Guild([owner, admin])
        state = orv.OrgSlotState()
        state.role_holders[ORG1] = [1]
        orv.save_state(state)
        ix = await _press(orv, admin, guild, 0)
        assert orv.load_state().get_holders(ORG1) == []
        assert owner.removed == [ORG1]
        new_view = ix.response.edited[0]["view"]
        assert _slot_button(new_view, 0).label == "Взять ORG-1"

    @pytest.mark.asyncio
    async def test_stranger_cannot_release(self, org_env):
        orv = org_env
        owner = _Member(1, role_ids=[ORG1])
        stranger = _Member(2, role_ids=[ACCESS])
        guild = _Guild([owner, stranger])
        state = orv.OrgSlotState()
        state.role_holders[ORG1] = [1]
        orv.save_state(state)
        ix = await _press(orv, stranger, guild, 0)
        assert orv.load_state().get_holders(ORG1) == [1]
        assert owner.removed == []
        assert ix.ephemeral and not ix.response.edited

    @pytest.mark.asyncio
    async def test_admin_release_forbidden_keeps_state(self, org_env):
        """Discord Forbidden при снятии — state НЕ очищается,
        иначе роль в Discord осталась бы «невидимой» для системы."""
        orv = org_env
        owner = _Member(1, role_ids=[ORG1], fail_remove=True)
        admin = _Member(9, admin=True)
        guild = _Guild([owner, admin])
        state = orv.OrgSlotState()
        state.role_holders[ORG1] = [1]
        orv.save_state(state)
        ix = await _press(orv, admin, guild, 0)
        # state сохранил держателя — рассинхрона нет
        assert orv.load_state().get_holders(ORG1) == [1]
        assert owner.removed == [ORG1]  # попытка снятия была
        # владельцу показано предупреждение, карточка не «освобождена»
        assert ix.followups and "не удалось" in ix.followups[0]
        new_view = ix.response.edited[0]["view"]
        assert _slot_button(new_view, 0).label == "Сдать ORG-1"

    @pytest.mark.asyncio
    async def test_retake_after_release(self, org_env):
        orv = org_env
        u = _Member(1, role_ids=[ACCESS])
        guild = _Guild([u])
        await _press(orv, u, guild, 0)
        await _press(orv, u, guild, 0)  # сдать свою
        assert orv.load_state().get_holders(ORG1) == []
        await _press(orv, u, guild, 0)  # снова взять
        assert orv.load_state().get_holders(ORG1) == [1]


class TestPanelLayout:
    def test_exactly_two_role_buttons(self, org_env):
        orv = org_env
        state = orv.OrgSlotState()
        view = orv.OrgPanelView(guild=None, state=state)
        from views.org_role_view import _RoleSlotButton
        role_btns = [
            c for c in _walk_items(view)
            if isinstance(c, _RoleSlotButton)
        ]
        assert len(role_btns) == 2
        # ActionRow лежит внутри Container — проверяем через components
        texts = _panel_texts(view)
        assert "Сбросить роли" not in texts
        assert "Сдать роль участника" not in texts
        labels = [b.label for b in role_btns]
        assert labels == ["Взять ORG-1", "Взять ORG-2"]

    def test_labels_flip_with_state(self, org_env):
        orv = org_env
        state = orv.OrgSlotState()
        state.role_holders[ORG1] = [555]
        view = orv.OrgPanelView(guild=None, state=state)
        from views.org_role_view import _RoleSlotButton
        btns = {
            c.slot: c for c in _walk_items(view)
            if isinstance(c, _RoleSlotButton)
        }
        assert btns[0].label == "Сдать ORG-1"
        assert btns[1].label == "Взять ORG-2"


class TestIdleMarksCleanup:
    """Регрессия: ручное взять/сдать ORG-роли сбрасывает
    накопленный таймер авто-освобождения — повторное назначение
    начинает отсчёт 10 минут заново."""

    def _seed_marks(self, orv, role_id=ORG1, uid=1,
                    observed=550.0):
        state = orv.load_state()
        state.idle_since[f"{role_id}:{uid}"] = 1000.0
        state.idle_observed[f"{role_id}:{uid}"] = observed
        orv.save_state(state)

    @pytest.mark.asyncio
    async def test_owner_release_clears_idle_marks(self, org_env):
        orv = org_env
        u = _Member(1, role_ids=[ACCESS, ORG1])
        guild = _Guild([u])
        state = orv.load_state()
        state.role_holders[ORG1] = [1]
        orv.save_state(state)
        self._seed_marks(orv)

        await _press(orv, u, guild, 0)  # «Сдать ORG-1»

        s = orv.load_state()
        assert s.get_holders(ORG1) == []
        assert "101:1" not in s.idle_since
        assert "101:1" not in s.idle_observed

    @pytest.mark.asyncio
    async def test_retake_starts_timer_fresh(self, org_env):
        """Сдать → снова взять: старый observed=550 не должен
        дожимать новый срок до 10 минут."""
        orv = org_env
        u = _Member(1, role_ids=[ACCESS])
        guild = _Guild([u])
        self._seed_marks(orv, observed=599.0)

        await _press(orv, u, guild, 0)  # «Взять ORG-1»

        s = orv.load_state()
        assert s.get_holders(ORG1) == [1]
        assert "101:1" not in s.idle_since
        assert "101:1" not in s.idle_observed

    @pytest.mark.asyncio
    async def test_admin_release_clears_idle_marks(self, org_env):
        orv = org_env
        owner = _Member(7, role_ids=[ACCESS, ORG1])
        admin = _Member(9, role_ids=[ACCESS], admin=True)
        guild = _Guild([owner, admin])
        state = orv.load_state()
        state.role_holders[ORG1] = [7]
        orv.save_state(state)
        self._seed_marks(orv, uid=7)

        await _press(orv, admin, guild, 0)  # админ жмёт «Сдать ORG-1»

        s = orv.load_state()
        assert s.get_holders(ORG1) == []
        assert "101:7" not in s.idle_observed
