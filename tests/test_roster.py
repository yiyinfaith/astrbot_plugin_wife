"""协议端返回千奇百怪的内容时，都要给出看得懂的回复。"""

import asyncio

import pytest
from conftest import BOT, GROUP, ME, Bot, Player, pair
from wife_under_test import roster
from wife_under_test.roster import clean_name, is_system_account

A = "10000002"


@pytest.mark.parametrize("answer", [RuntimeError("断开了"), "坏数据", {"retcode": 100}, 5])
async def test_member_list_failure(plugin, answer):
    play = Player(plugin, Bot(get_group_member_list=answer))
    assert await play("draw") == "暂时读取不到群成员，请稍后再试"
    assert await play("wish", A) == "暂时读取不到群成员，请稍后再试"
    assert pair(plugin, ME) is None


async def test_member_list_timeout(plugin, monkeypatch):
    monkeypatch.setattr(roster, "TIMEOUT", 0.01)
    bot = Bot()

    async def hang(*args, **kwargs):
        await asyncio.sleep(5)

    bot.call_action = hang
    assert "暂时读取不到群成员" in await Player(plugin, bot)("draw")


async def test_broken_entries_are_skipped(plugin):
    members = [None, {}, {"user_id": 0}, {"user_id": None}, "x", {"user_id": A, "card": None, "nickname": "\n"}]
    assert "10000002" in await Player(plugin, Bot(get_group_member_list=members))("draw")
    assert pair(plugin, ME).partner(ME).name == A


async def test_wrapped_list_is_accepted(plugin):
    bot = Bot(get_group_member_list={"status": "ok", "data": [{"user_id": int(A), "nickname": "甲"}]})
    assert "配对成功：甲" in await Player(plugin, bot)("draw")


async def test_member_info_falls_back_to_full_list(plugin):
    """有的协议端单查会报错，名单里有这个人就照样算在群里。"""
    for broken in (RuntimeError("不支持"), None.__class__, {"data": None}, {"user_id": 1}):
        bot = Bot([ME, A], get_group_member_info=broken)
        assert "许愿成功" in await Player(plugin, bot)("wish", A)
        plugin.storage.reset(["pairs", "usage"], None, plugin.service.today()[0])


async def test_member_info_uses_card_first(plugin):
    bot = Bot(get_group_member_info={"data": {"user_id": int(A), "card": "群名片", "nickname": "昵称"}})
    assert "群名片" in await Player(plugin, bot)("wish", A)
    assert bot.calls[0] == (
        "get_group_member_info",
        {"group_id": int(GROUP), "user_id": int(A), "no_cache": False, "self_id": int(BOT)},
    )


async def test_only_qq_groups(plugin):
    play = Player(plugin, Bot([ME, A]))
    assert "只支持通过 OneBot v11" in await play("draw", platform="telegram")
    assert "请在 QQ 群里使用" in await play("draw", group="")


async def test_unexpected_error_is_reported_kindly(plugin, monkeypatch):
    monkeypatch.setattr(plugin.service, "query", lambda *args: 1 / 0)
    assert await Player(plugin, Bot())("query") == "出了点问题，请稍后再试"


def test_system_accounts():
    assert all(map(is_system_account, ["2854196310", "2854198713", "3889001741", "0", "all", ""]))
    assert not any(map(is_system_account, ["10001", "2980555633", "2854196300", "4020000000"]))


def test_clean_name():
    assert clean_name("\u202d坏\n名 字\u200b\x00", "1") == "坏 名 字"
    assert clean_name("\u202d", "10001") == clean_name(None, "10001") == "10001"
