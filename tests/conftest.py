"""用真实的 AstrBot 组件测试插件，只替换平台事件、协议端和数据目录。"""

import importlib
import sys
import types
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "wife_under_test"

if PACKAGE not in sys.modules:
    package = types.ModuleType(PACKAGE)
    package.__path__ = [str(ROOT)]
    sys.modules[PACKAGE] = package

main = importlib.import_module(f"{PACKAGE}.main")

import astrbot.api.message_components as Comp
from astrbot.api.star import StarTools
from astrbot.core.message.message_event_result import MessageEventResult

GROUP = "100200300"
BOT = "999000999"
ME = "10000001"
SHANGHAI = ZoneInfo("Asia/Shanghai")


class Bot:
    """假协议端：answers 里可以放返回值或异常。"""

    def __init__(self, members=(), **answers):
        self.members = [{"user_id": int(m), "nickname": f"昵称{m}", "card": ""} for m in members]
        self.answers = answers
        self.calls = []
        self.api = self

    async def call_action(self, action, **params):
        self.calls.append((action, params))
        answer = self.answers.get(action)
        if isinstance(answer, Exception):
            raise answer
        if callable(answer):
            return answer(**params)
        if answer is not None:
            return answer
        if action == "get_group_member_list":
            return self.members
        for member in self.members:
            if member["user_id"] == params["user_id"]:
                return member
        raise RuntimeError("群成员不存在")


class Event:
    def __init__(self, bot, *, user=ME, group=GROUP, at=(), platform="aiocqhttp", name=None):
        self.bot = bot
        self.user, self.group, self.platform = user, group, platform
        self.name = name or f"昵称{user}"
        self.chain = [Comp.At(qq=qq) for qq in at]
        self.message_obj = types.SimpleNamespace(group=types.SimpleNamespace(group_name="测试群"))
        self.unified_msg_origin = f"{platform}:GroupMessage:{group}"

    def get_group_id(self):
        return self.group

    def get_sender_id(self):
        return self.user

    def get_sender_name(self):
        return self.name

    def get_self_id(self):
        return BOT

    def get_platform_name(self):
        return self.platform

    def get_messages(self):
        return self.chain

    def plain_result(self, text):
        return MessageEventResult().message(text)

    def chain_result(self, chain):
        return MessageEventResult(chain=chain)


class Config(dict):
    saved = 0

    def save_config(self):
        self.saved += 1


class Clock:
    def __init__(self):
        self.now = datetime(2027, 1, 1, 12, 0, tzinfo=SHANGHAI)

    def __call__(self):
        return self.now

    def skip(self, **delta):
        self.now += timedelta(**delta)


class Player:
    """以某位群友的身份发指令，返回机器人的文字回复。"""

    def __init__(self, plugin, bot):
        self.plugin, self.bot = plugin, bot

    async def raw(self, command, text="", **event):
        handler = getattr(self.plugin, command)
        args = (text,) if command in ("wish", "rob") else ()
        return [result async for result in handler(Event(self.bot, **event), *args)]

    async def __call__(self, command, text="", **event):
        results = await self.raw(command, text, **event)
        return "\n".join(result.get_plain_text() for result in results)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
async def make(tmp_path, monkeypatch, clock):
    monkeypatch.setattr(StarTools, "get_data_dir", classmethod(lambda cls, name=None: tmp_path / name))
    made = []

    async def build(**config):
        """默认关掉卡片和头像，方便直接检查文字。"""
        context = MagicMock()
        context.get_config.return_value = {"wake_prefix": ["/"], "timezone": "Asia/Shanghai"}
        display = {"use_card": False, "show_avatar": False, **config.pop("display", {})}
        plugin = main.WifePlugin(context, Config({"display": display, "privacy": {"blacklist": []}, **config}))
        plugin.service.clock = clock
        await plugin.initialize()
        made.append(plugin)
        return plugin

    yield build
    for plugin in made:
        await plugin.terminate()


@pytest.fixture
async def plugin(make):
    return await make()


def pair(plugin, user, group=GROUP):
    return plugin.storage.pair_of(group, plugin.service.today()[0], user)
