"""B1 — inventory single-writer contract: cross-process enforcement.

Player_inventory.json имеет ровно одного писателя — процесса-
владельца файла. OS-lock на ``player_inventory.json.lock``
удерживается processes-lifetime; второй процесс fail closed.
"""

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from storage.shop_store import InventoryStore, inventory_store


@pytest.fixture()
def isolated_data_dir(tmp_path, monkeypatch):
    """Перенаправить DATA_DIR-зависимые константы shop_store."""
    import storage.shop_store as ss

    monkeypatch.setattr(ss, "DATA_DIR", tmp_path)
    monkeypatch.setattr(ss, "INVENTORY_FILE", tmp_path / "player_inventory.json")
    monkeypatch.setattr(ss, "SHOP_FILE", tmp_path / "shop_items.json")
    return tmp_path


def _subprocess_code() -> str:
    return textwrap.dedent(
        """
        import os, sys, time
        data_dir = sys.argv[1]
        os.environ["DATA_DIR"] = data_dir
        sys.path.insert(0, os.getcwd())
        from storage.shop_store import InventoryStore
        try:
            inv = InventoryStore()
        except RuntimeError as e:
            print("LOCK_DENIED", flush=True)
            sys.exit(0)
        print("LOCK_ACQUIRED", flush=True)
        mode = sys.argv[2] if len(sys.argv) > 2 else "hold"
        if mode == "write":
            from models.shop_item import PlayerCosmetic
            inv.add_cosmetic(PlayerCosmetic(
                guild_id=1, user_id=2, item_id="w1", equipped=False))
            print("WROTE", flush=True)
            sys.exit(0)
        if mode == "probe":
            sys.exit(0)
        # hold: ждать до kill/timeout
        time.sleep(120)
        """
    )


def _run_holder(data_dir: Path, mode: str = "hold"):
    return subprocess.Popen(
        [sys.executable, "-c", _subprocess_code(), str(data_dir), mode],
        cwd=os.getcwd(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def test_second_instance_same_process_shares_lock(isolated_data_dir):
    """Несколько InventoryStore в ОДНОМ процессе — один writer."""
    a = InventoryStore()
    b = InventoryStore()
    assert a is not b
    # мутация через один видна другому после refresh
    from models.shop_item import PlayerCosmetic
    a.add_cosmetic(PlayerCosmetic(
        guild_id=9, user_id=9, item_id="i1", equipped=False))
    assert any(
        c.item_id == "i1"
        for c in b.get_player_inventory(9, 9)
    )


def test_global_inventory_store_lazy_and_locked(isolated_data_dir):
    """Глобальный inventory_store создаётся лениво и держит lock."""
    inst = inventory_store
    assert isinstance(inst, InventoryStore)
    # повторный доступ — тот же экземпляр
    import storage.shop_store as ss
    assert ss.inventory_store is inst


def test_second_process_denied(isolated_data_dir):
    """Второй ПРОЦЕСС-писатель fail closed, пока первый жив."""
    holder = _run_holder(isolated_data_dir)
    try:
        assert "LOCK_ACQUIRED" in holder.stdout.readline()
        denied = _run_holder(isolated_data_dir, mode="probe")
        out = denied.communicate(timeout=120)[0]
        assert "LOCK_DENIED" in out
        assert denied.returncode == 0
    finally:
        holder.kill()
        holder.wait(timeout=10)


def test_writer_restart_acquires_after_exit(isolated_data_dir):
    """После завершения writer-процесса lock освобождается —
    restart может стать владельцем и видит durable данные."""
    writer = _run_holder(isolated_data_dir, mode="write")
    out = writer.communicate(timeout=60)[0]
    assert "LOCK_ACQUIRED" in out
    assert "WROTE" in out

    inv_file = isolated_data_dir / "player_inventory.json"
    data = json.loads(inv_file.read_text(encoding="utf-8"))
    assert any(
        c["item_id"] == "w1"
        for cosmetics in data.values() for c in cosmetics
    )

    # Новый процесс — новый writer: lock свободен, данные целы.
    second = _run_holder(isolated_data_dir, mode="write")
    out2 = second.communicate(timeout=60)[0]
    assert "LOCK_ACQUIRED" in out2
    assert "WROTE" in out2


def test_unexpected_termination_releases_lock(isolated_data_dir):
    """Kill -9 writer-процесса → OS освобождает lock, stale
    lock-файл не блокирует следующий запуск."""
    holder = _run_holder(isolated_data_dir)
    try:
        assert "LOCK_ACQUIRED" in holder.stdout.readline()
        holder.kill()  # SIGKILL — без cleanup
        holder.wait(timeout=10)
    finally:
        if holder.poll() is None:
            holder.kill()

    inv = InventoryStore()  # не должен бросать
    from models.shop_item import PlayerCosmetic
    inv.add_cosmetic(PlayerCosmetic(
        guild_id=1, user_id=1, item_id="after_kill",
        equipped=False))
    assert (isolated_data_dir / "player_inventory.json.lock").exists()


def test_corrupt_inventory_not_treated_as_empty(isolated_data_dir):
    """Битый файл → corrupt=True, мутации fail-closed (не «пусто»)."""
    inv_file = isolated_data_dir / "player_inventory.json"
    inv_file.write_text("{not json", encoding="utf-8")
    inv = InventoryStore()
    assert inv.corrupt is True
    from models.shop_item import PlayerCosmetic
    outcome = inv.add_cosmetic(PlayerCosmetic(
        guild_id=1, user_id=1, item_id="x", equipped=False))
    assert not outcome
    # файл не перезаписан пустым состоянием
    assert inv_file.read_text(encoding="utf-8") == "{not json"
