"""配置、存储、元数据和文档的一致性。"""

import inspect
import json
import re
import sqlite3

import pytest
import yaml
from astrbot.core.star.filter.command import CommandFilter
from astrbot.core.star.star_handler import star_handlers_registry
from conftest import GROUP, ME, ROOT, Bot, Player, main
from wife_under_test import card_renderer
from wife_under_test.config import GROUPS, Settings, parse_entry
from wife_under_test.storage import Member, Pair, Storage, StorageClosed

A = "10000002"
SCHEMA = json.loads((ROOT / "_conf_schema.json").read_text(encoding="utf-8"))
COMMANDS = {"今日老婆", "查询老婆", "我要分手", "今日CP", "许愿", "强娶", "锁定", "老婆帮助"}
SOURCES = [*ROOT.glob("*.py"), *ROOT.glob("tests/*.py")]


def registered():
    found = {}
    for handler in star_handlers_registry:
        if handler.handler_module_path == main.__name__:
            for item in handler.event_filters:
                if handler.handler_name == "notice":  # 只看 QQ 以外的平台
                    assert isinstance(item, main.OtherPlatformGroup)
                    continue
                assert isinstance(item, CommandFilter), "只用普通指令，不用正则、指令组和全量监听"
                found[item.command_name] = (item.alias, handler.desc)
    return found


def test_schema_matches_settings():
    assert {group: tuple(section["items"]) for group, section in SCHEMA.items()} == GROUPS
    defaults = Settings()
    types = {bool: "bool", int: "int", frozenset: "list"}
    for section in SCHEMA.values():
        assert section["type"] == "object" and section["description"]
        for name, item in section["items"].items():
            value = getattr(defaults, name)
            assert item["type"] == types[type(value)], name
            assert item["default"] == (list(value) if isinstance(value, frozenset) else value), name
            assert item["description"] and item["hint"], name
    assert set(Settings.__dataclass_fields__) == {name for names in GROUPS.values() for name in names}
    assert (
        Settings.read({key: {n: i["default"] for n, i in s["items"].items()} for key, s in SCHEMA.items()}) == defaults
    )


def test_english_config_covers_schema():
    english = json.loads((ROOT / ".astrbot-plugin/i18n/en-US.json").read_text(encoding="utf-8"))["config"]
    for group, section in SCHEMA.items():
        assert set(section["items"]) == set(english[group]) - {"description", "hint"}


@pytest.mark.parametrize("value", [-1, "abc", None, True, [], float("nan"), float("inf"), 10**9])
def test_bad_numbers_use_defaults(value):
    settings = Settings.read(
        {"pairing": {"cooling_hours": value}, "display": {"name_max_length": value, "use_card": "no"}}
    )
    assert (settings.cooling_hours, settings.name_max_length, settings.use_card) == (48, 10, True)


def test_settings_accept_zero_and_broken_sections():
    assert Settings.read({"pairing": {"cooling_hours": 0}, "display": {"name_max_length": 0}}).cooling_hours == 0
    assert Settings.read({"pairing": None, "privacy": {"blacklist": "123456"}}) == Settings()


def test_parse_entry():
    assert parse_entry(" 123456 ") == ("", "123456") and parse_entry(123456) == ("", "123456")
    assert parse_entry("111：222") == ("111", "222")
    assert parse_entry("telegram:-100123: 456") == ("telegram:-100123", "456") and parse_entry("ou_a") == ("", "ou_a")
    assert all(parse_entry(bad) is None for bad in ("", ":1", "1:", "有 空格", None, ["1"]))


def test_exact_command_set():
    commands = registered()
    assert set(commands) == COMMANDS
    assert {name: alias for name, (alias, _) in commands.items() if alias} == {
        "老婆帮助": {"老婆菜单"},
        "今日CP": {"今日cp"},
    }
    shown = {name.split(" ")[0] for _, tiles in card_renderer.COMMANDS for name, _ in tiles}
    assert shown == COMMANDS - {"老婆帮助"}
    for name in ("许愿", "强娶"):
        assert commands[name][1].startswith(card_renderer.TARGET)


def test_command_filter_parses_targets():
    """用框架真实的解析规则核对：没写目标、写了 QQ 号、@ 了人都能进到处理函数。"""
    for handler in star_handlers_registry:
        if handler.handler_module_path == main.__name__ and handler.handler_name == "wish":
            item = handler.event_filters[0]
            parse = lambda *words: item.validate_and_convert_params(list(words), item.handler_params)
            assert parse() == {"target": ""}
            assert parse("123456") == {"target": "123456"}
            assert parse("@小", "明(123456)")["target"] == "@小 明(123456)"
            return
    raise AssertionError("没有找到许愿指令")


def test_metadata_and_locales():
    meta = yaml.safe_load((ROOT / "metadata.yaml").read_text(encoding="utf-8"))
    assert (meta["name"], meta["display_name"], meta["author"], meta["version"], meta["category"]) == (
        "astrbot_plugin_wife", "今日老婆", "一吟Faith", "v1.0.1", "game",
    )  # fmt: skip
    for language in ("zh-CN", "en-US"):
        text = json.loads((ROOT / f".astrbot-plugin/i18n/{language}.json").read_text(encoding="utf-8"))
        assert text["views"]["dashboard"]["title"] and text["metadata"]["display_name"]
    version = meta["version"].removeprefix("v")
    for name in ("index.html", "app.js"):
        assert set(re.findall(r"\?v=([\d.]+)", (ROOT / "views/dashboard" / name).read_text(encoding="utf-8"))) == {
            version
        }
    assert f"## {version}" in (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")


def test_no_outdated_wording_or_forbidden_code():
    texts = [
        *ROOT.glob("*.md"),
        *ROOT.glob("*.json"),
        *ROOT.glob("*.yaml"),
        *ROOT.glob("*.py"),
        *ROOT.glob("views/**/*.*"),
    ]
    for path in texts:
        assert "napcat" not in path.read_text(encoding="utf-8").lower(), path.name
    banned = re.compile(r"^\s*(import|from) (logging|loguru)\b|@regis" r"ter\b|filter\.reg" r"ex|getLog" r"ger", re.M)
    for path in SOURCES:
        assert not banned.search(path.read_text(encoding="utf-8")), path.name
    for path in ROOT.glob("*.py"):
        assert "asyncio.sleep" not in path.read_text(encoding="utf-8"), path.name


def test_readme_lists_everything():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for command in COMMANDS | {"老婆菜单"}:
        assert f"/{command}" in readme, command
    for name in Settings.__dataclass_fields__:
        assert f"`{name}`" in readme, name
    assert readme.index("## 交流与反馈") < readme.index("## 参考与许可")
    for link in re.findall(r'(?:!\[[^\]]*\]\(|src=")([^)"]+)', readme):
        assert link.startswith("https://raw.githubusercontent.com/yiyinfaith/astrbot_plugin_wife/"), link


# ---------- 存储 ----------


def test_storage_persists_and_uses_wal(tmp_path):
    path = tmp_path / "data" / "wife.db"
    storage = Storage(path)
    with pytest.raises(StorageClosed):
        storage.days()
    storage.open()
    storage.open()
    storage.add_pair(Pair("1", "2027-01-01", Member("1", "a"), Member("2", "b"), "draw", False, 0))
    assert storage._value("PRAGMA journal_mode") == "wal"
    storage.close()
    storage.close()
    assert not path.with_name("wife.db-wal").exists()
    again = Storage(path)
    again.open()
    assert again.pair_of("1", "2027-01-01", "2").partner("2").name == "a"
    again.close()


def test_storage_rolls_back(tmp_path):
    storage = Storage(tmp_path / "wife.db")
    storage.open()
    with pytest.raises(ZeroDivisionError), storage.transaction():
        storage.add_block("1", "2", 99)
        1 / 0
    assert storage.blocked_until("1", "2", 0) is None
    with storage.transaction():
        storage.add_block("1", "2", 99)
    assert storage.blocked_until("1", "2", 0) == 99
    storage.close()


def test_storage_refuses_newer_database(tmp_path):
    with sqlite3.connect(tmp_path / "wife.db") as db:
        db.execute("PRAGMA user_version = 99")
    db.close()
    with pytest.raises(RuntimeError, match="请升级插件"):
        Storage(tmp_path / "wife.db").open()


def test_old_records_apply_to_every_group(tmp_path):
    """从旧插件搬来的冷静期、屏蔽和分手次数没有群号，对所有群有效。"""
    storage = Storage(tmp_path / "wife.db")
    storage.open()
    storage.add_cooling("", "20", "3", 100)
    storage.add_block("", "20", 100)
    storage.add_breakups("", "20", "2027-01-01", 2)
    assert storage.cooling_until("9", "3", "20", 0) == 100 and storage.cooling_with("9", "3", 0) == {"20"}
    assert storage.blocked_until("9", "20", 0) == 100 and storage.breakup_count("9", "20", "2027-01-01") == 2
    storage.close()


# ---------- 生命周期 ----------


async def test_data_stays_out_of_source_and_survives_reload(make, tmp_path):
    before = {path for path in ROOT.iterdir()}
    first = await make()
    await Player(first, Bot([ME, A]))("draw")
    await first.terminate()
    assert "插件正在重载" in await Player(first, Bot([ME, A]))("query")
    second = await make()
    assert "今日伴侣" in await Player(second, Bot([ME, A]))("query")
    assert (tmp_path / "astrbot_plugin_wife" / "wife.db").exists()
    assert {path for path in ROOT.iterdir()} - before <= {ROOT / "__pycache__"}


async def test_terminate_leaves_nothing_running(make):
    import asyncio

    before = asyncio.all_tasks()
    plugin = await make(display={"show_avatar": True})
    await Player(plugin, Bot([ME, A]))("draw")
    await plugin.terminate()
    await plugin.terminate()
    assert asyncio.all_tasks() <= before
    assert plugin.avatars._session is None and plugin.storage._db is None


async def test_bad_timezone_falls_back(make):
    plugin = await make()
    plugin.context.get_config.return_value = {"timezone": "火星/基地"}
    assert main._zone(plugin.context) is None
    assert inspect.iscoroutinefunction(plugin.terminate)
    assert GROUP
