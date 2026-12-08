"""The experiment runner's resets: only worlds it made get deleted; everything else is moved aside."""

import json

import eval.run_experiment as rx


def setup(tmp_path, monkeypatch):
    for name, sub in (("SERVER_DIR", "server"), ("SKILLS_DIR", "skills/library"), ("BOT_STATE", "logs/bot_state")):
        (tmp_path / sub).mkdir(parents=True)
        monkeypatch.setattr(rx, name, tmp_path / sub)
    monkeypatch.setattr(rx, "ROOT", tmp_path)


def test_world_made_by_the_runner_is_deleted(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    world = rx.SERVER_DIR / "world-seed12345"
    world.mkdir()
    rx.mark_world(12345)
    (rx.BOT_STATE / "memory-world-seed12345.json").write_text("{}")
    assert "delete" in rx.reset_world(12345, "exp", dry=False)
    assert not world.exists() and not (rx.BOT_STATE / "memory-world-seed12345.json").exists()


def test_other_worlds_are_moved_not_deleted(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    world = rx.SERVER_DIR / "world-seed12345"
    (world / "region").mkdir(parents=True)
    rx.reset_world(12345, "exp", dry=False)
    assert not world.exists()
    assert (tmp_path / "backups" / "before-exp" / "world-seed12345" / "region").exists()


def test_dry_run_changes_nothing(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    world = rx.SERVER_DIR / "world-seed12345"
    world.mkdir()
    (rx.SKILLS_DIR / "mineOakLog.js").write_text("async function mineOakLog () {}")
    rx.reset_world(12345, "exp", dry=True)
    rx.clear_skills("exp", dry=True)
    assert world.exists() and (rx.SKILLS_DIR / "mineOakLog.js").exists()


def test_skills_are_moved_aside_and_library_emptied(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    (rx.SKILLS_DIR / "mineOakLog.js").write_text("async function mineOakLog () {}")
    (rx.SKILLS_DIR / "index.json").write_text(json.dumps({"mineOakLog": {}}))
    rx.clear_skills("exp", dry=False)
    assert [p.name for p in rx.SKILLS_DIR.iterdir()] == ["index.json"]
    assert json.loads((rx.SKILLS_DIR / "index.json").read_text()) == {}
    assert (tmp_path / "backups" / "before-exp" / "skills" / "mineOakLog.js").exists()
