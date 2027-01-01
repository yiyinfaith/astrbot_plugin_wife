"""卡片图片、文字降级和头像下载。"""

import asyncio
from io import BytesIO

import astrbot.api.message_components as Comp
import pytest
from aiohttp import web
from conftest import ME, Bot, Event, Player, pair
from PIL import Image
from wife_under_test import avatars as avatar_module
from wife_under_test import card_renderer
from wife_under_test.config import Settings
from wife_under_test.service import Couples, Outcome
from wife_under_test.storage import Member, Pair

A = "10000002"


def outcome(name="小红", title="配对成功", **changes):
    values = {"kind": "draw", "locked": False, **changes}
    return Outcome(
        title, Pair("1", "2027-01-01", Member(ME, "小明"), Member(A, name), created_at=0, **values), ME, "备注"
    )


def picture(color="red", size=(50, 80), kind="PNG"):
    buffer = BytesIO()
    Image.new("RGB", size, color).save(buffer, kind)
    return buffer.getvalue()


def opened(content):
    image = Image.open(BytesIO(content))
    image.load()
    return image


NAMES = ["小红", "🐷👊🐲🐳", "₍˄·͈༝·͈˄*₎", "春日野ドーム撓眾", "👨‍👩‍👧", "a" * 60, "\u0300", "𠮷", "<b>&", "…"]


@pytest.mark.parametrize("name", NAMES)
def test_any_name_renders(name):
    image = opened(card_renderer.outcome_card(outcome(name), Settings(name_max_length=30), {}))
    assert image.size == (760, 452)


def test_unprintable_name_shows_number():
    settings = Settings()
    assert card_renderer._display(Member(A, "·͈˄*"), settings) == A
    assert card_renderer._display(Member(A, "🐷"), settings) == "🐷"
    assert card_renderer._initial("（小明）") == "小"


@pytest.mark.parametrize("bad", [b"", b"not an image", picture()[:60]])
def test_broken_avatar_uses_initial(bad):
    assert opened(card_renderer.outcome_card(outcome(), Settings(), {A: bad})).size == (760, 452)


def test_avatar_is_drawn():
    image = opened(card_renderer.outcome_card(outcome(), Settings(), {ME: picture("red"), A: picture("blue")}))
    assert image.getpixel((196, 206)) == (255, 0, 0) and image.getpixel((564, 206)) == (0, 0, 255)


def test_states_look_different():
    settings = Settings()
    cards = {
        card_renderer.outcome_card(x, settings, {})
        for x in (outcome(), outcome(locked=True), outcome(kind="wish"), outcome(kind="rob"), outcome(title="已经分手"))
    }
    assert len(cards) == 5


def test_help_card_and_text_follow_settings():
    default, custom = Settings(), Settings(daily_robs=7, cooling_hours=0, max_daily_breakups=0, daily_wishes=0)
    assert opened(card_renderer.help_card(default, "/")).width == 840
    assert card_renderer.help_card(default, "/") != card_renderer.help_card(custom, "/")
    text = card_renderer.help_text(custom, "#")
    for part in ("#今日老婆：", "强娶：每天 7 次，每次间隔 30 秒", "没有冷静期", "许愿：不限次数", "分手：不限次数"):
        assert part in text


async def test_commands_reply_with_images(make):
    plugin = await make(display={"use_card": True, "show_avatar": False})
    play = Player(plugin, Bot([ME, A]))
    for command in ("draw", "query", "couples", "lock", "breakup", "help"):
        [result] = await play.raw(command)
        [image] = result.chain
        assert isinstance(image, Comp.Image), command


async def test_render_failure_falls_back_to_text(make, monkeypatch):
    plugin = await make(display={"use_card": True, "show_avatar": True})

    async def fetch(*users, find=None, size=640):
        return {user: picture() for user in users}

    def broken(*args):
        raise OSError("字体坏了")

    monkeypatch.setattr(plugin.avatars, "fetch", fetch)
    monkeypatch.setattr(card_renderer, "outcome_card", broken)
    monkeypatch.setattr(card_renderer, "help_card", broken)
    monkeypatch.setattr(card_renderer, "couples_card", broken)
    play = Player(plugin, Bot([ME, A]))
    [result] = await play.raw("draw")
    assert "配对成功：昵称10000002（10000002）\n状态：普通配对" in result.get_plain_text()
    assert isinstance(result.chain[1], Comp.Image)
    assert pair(plugin, ME)
    assert "指令帮助" in await play("help")
    assert await play("couples") == "今日 CP：共 1 对\n1. 昵称10000001 ♥ 昵称10000002（普通配对）"


async def test_help_works_everywhere(plugin):
    [result] = [r async for r in plugin.help(Event(None, group="", platform="telegram"))]
    assert isinstance(result.chain[0], Comp.Image)


async def test_avatar_download(monkeypatch):
    async def handler(request):
        user = request.match_info["user"]
        if user == "1":
            return web.Response(body=picture(), content_type="image/png")
        if user == "2":
            return web.Response(text="<html>")
        if user == "3":
            return web.Response(body=b"x" * 5000, content_type="image/png")
        if user == "4":
            await asyncio.sleep(3)
        return web.Response(status=404)

    app = web.Application()
    app.router.add_get("/{user}", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    monkeypatch.setattr(avatar_module, "URL", f"http://127.0.0.1:{port}/{{}}")
    monkeypatch.setattr(avatar_module, "MAX_BYTES", 4000)
    monkeypatch.setattr(avatar_module, "TIMEOUT", 0.5)
    avatars = avatar_module.Avatars()
    monkeypatch.setattr(avatar_module, "PARALLEL", 2)
    found = await avatars.fetch("1", "2", "3", "4", "5")
    assert list(found) == ["1"] and found["1"] == picture()
    session = avatars._session
    await avatars.close()
    assert session.closed
    assert await avatars.fetch("1") == {}  # 关闭后不会再建新连接
    await runner.cleanup()


@pytest.mark.parametrize("count", [1, 2, 3, 40, 41])
def test_couples_card_sizes(count):
    """各种对数都排得下，超过上限时说明还有多少。"""
    pairs = [
        Pair("1", "2027-01-01", Member(f"a{i}", "👨‍👩‍👧" * 9), Member(f"b{i}", "W" * 60), "rob", i % 2 == 0, 0)
        for i in range(count)
    ]
    couples = Couples("1", "群名" * 40, "2027-01-01", pairs)
    image = opened(card_renderer.couples_card(couples, Settings(), {"a0": picture(), "b0": b"bad"}))
    assert image.width == 840 and image.height < 3200
    text = card_renderer.couples_text(couples, Settings())
    assert f"共 {count} 对" in text and ("还有 1 对没有列出来" in text) == (count == 41)


async def test_avatar_deadline_keeps_what_arrived(monkeypatch):
    async def find(user):
        await asyncio.sleep(0 if user == "快" else 5)
        return b"data"

    monkeypatch.setattr(avatar_module, "DEADLINE", 0.1)
    assert await avatar_module.Avatars().fetch("快", "慢", find=find) == {"快": b"data"}
