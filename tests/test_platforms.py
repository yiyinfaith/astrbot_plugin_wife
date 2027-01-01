"""QQ 以外的平台：用 AstrBot 真实的事件类，只把网络客户端换成假的。"""

import asyncio
import types
from unittest.mock import AsyncMock, MagicMock

import astrbot.api.message_components as Comp
import pytest
from astrbot.core.platform import AstrBotMessage, Group, MessageMember, MessageType
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.platform.sources.kook.kook_event import KookEvent
from astrbot.core.platform.sources.line.line_event import LineMessageEvent
from astrbot.core.platform.sources.mattermost.mattermost_event import MattermostMessageEvent
from astrbot.core.platform.sources.satori.satori_event import SatoriPlatformEvent
from astrbot.core.platform.sources.slack.slack_event import SlackMessageEvent
from astrbot.core.platform.sources.telegram.tg_adapter import TelegramPlatformAdapter
from astrbot.core.star.filter.command import CommandFilter
from astrbot.core.star.star_handler import star_handlers_registry
from conftest import BOT, Bot, Event, Player, main, pair
from telegram import Update
from wife_under_test import platforms
from wife_under_test.storage import SEEN, Storage

NS = types.SimpleNamespace


def make_event(platform, user, text="", *, name="", group="room", at=(), raw=None, kind=AstrMessageEvent, args=()):
    message = AstrBotMessage()
    message.type = MessageType.GROUP_MESSAGE if group else MessageType.FRIEND_MESSAGE
    message.group = Group(group_id=group, group_name="聊天室") if group else None
    message.self_id, message.session_id, message.message_id = BOT, group or user, "1"
    message.sender = MessageMember(user, name or f"名字{user}")
    message.message = [*(Comp.At(qq=qq) for qq in at), Comp.Plain(text)]
    message.message_str, message.raw_message = text, raw
    return kind(text, message, PlatformMetadata(platform, "", f"my_{platform}"), message.session_id, *args)


async def send(plugin, event):
    """像框架一样依次执行匹配的处理函数，返回回复的文字。"""
    event.is_at_or_wake_command = True
    replies = []
    for handler in star_handlers_registry:
        if handler.handler_module_path != main.__name__:
            continue
        if not all(item.filter(event, {}) for item in handler.event_filters):
            continue
        run = getattr(plugin, handler.handler_name)(event, **(event.get_extra("parsed_params") or {}))
        if hasattr(run, "__aiter__"):
            replies += [result.get_plain_text() async for result in run]
        else:
            assert await run is None
        event.set_extra("parsed_params", None)
    return "\n".join(replies)


def partner(plugin, platform, user, group="room"):
    found = pair(plugin, user, f"my_{platform}:{group}")
    return found and found.partner(user)


async def test_platform_without_list_uses_speakers(plugin, clock):
    """钉钉这类平台不给名单，只能从说过话的人里选；30 天没说话就忘掉。"""
    say = lambda user, text, **more: send(plugin, make_event("dingtalk", user, text, **more))
    reply = await say("u1", "今日老婆")
    assert "暂时没有合适的人选" in reply and "最近 30 天在群里说过话的人" in reply
    assert await say("u2", "大家好") == ""
    assert "配对成功：名字u2" in await say("u1", "今日老婆")
    assert partner(plugin, "dingtalk", "u2").id == "u1"
    assert "名字u1" in await say("u2", "查询老婆")
    assert "已经分手" in await say("u2", "我要分手")
    clock.skip(days=31)
    assert "暂时没有合适的人选" in await say("u1", "今日老婆")


async def test_groups_of_different_platforms_do_not_mix(plugin):
    for platform in ("dingtalk", "lark"):
        for user in ("10000002", "10000001"):
            await send(plugin, make_event(platform, user, "今日老婆", group="100200300"))
    await Player(plugin, Bot(["10000001", "10000002"]))("draw")
    groups = {group["id"]: group["name"] for group in plugin.storage.group_stats(*plugin.service.today())}
    assert groups == {
        "100200300": "测试群", "my_dingtalk:100200300": "聊天室", "my_lark:100200300": "聊天室",
    }  # fmt: skip


async def test_finding_people(plugin):
    """@、用户 ID、带空格的昵称都能找到人；重名、自己和不认识的人都要说清楚。"""
    wish = lambda text="", at=(): send(plugin, make_event("lark", "ou_me", f"许愿 {text}", name="我自己", at=at))
    for user, name in (("ou_a", "张 三"), ("ou_b", "同名"), ("ou_c", "同名")):
        await send(plugin, make_event("lark", user, "早", name=name))
    assert "请写明要许愿谁" in await wish() and "用户ID" in await wish(at=[BOT])
    assert "同名的人" in await wish("同名")
    assert "不能许愿自己" == await wish("我自己") == await wish("ou_me")
    unknown = await wish("x<!channel>@everyone")
    assert "群里找不到这位群友" in unknown and "everyone" not in unknown
    assert "许愿成功：张 三" in await wish("@张 三")
    assert "已经有伴侣" in await wish(at=["ou_b"])
    assert "抢走" not in await send(plugin, make_event("lark", "ou_b", "强娶 <@ou_a>", name="同名"))
    assert partner(plugin, "lark", "ou_a").id == "ou_b"


async def test_private_chat_and_anonymous(plugin):
    assert "请在群里使用" in await send(plugin, make_event("webchat", "u1", "今日老婆", group=""))
    for user in ("", "unknown", BOT, "room"):
        assert "认不出你是谁" in await send(plugin, make_event("line", user, "今日老婆"))
    assert plugin.storage._value("SELECT COUNT(*) FROM seen") == 0


async def test_qq_messages_are_not_recorded(plugin):
    event = Event(Bot(), group="100200300")
    assert not main.OtherPlatformGroup().filter(event, {})
    handlers = [h for h in star_handlers_registry if h.handler_module_path == main.__name__]
    listeners = [h for h in handlers if not isinstance(h.event_filters[0], CommandFilter)]
    assert [h.handler_name for h in listeners] == ["notice"]


# ---------- 各平台的名单 ----------


async def draw_all(plugin, build, platform, users, outsiders):
    """谁都没说过话，名单里的人也能抽到；机器人抽不到。"""
    found = {member.id: member for member in await roster(plugin, build(users[0]))}
    assert set(found) == set(users) and not set(outsiders) & set(found)
    assert "配对成功" in await send(plugin, build(users[0], "今日老婆"))
    assert partner(plugin, platform, users[0]).id in users[1:]
    return found


async def roster(plugin, event):
    return await platforms.ChatRoster(event, platforms.group_key(event), plugin.chats).members()


async def test_slack(plugin):
    people = {"U1": "甲", "U2": "乙", "UBOT": "别的机器人", BOT: "我", "USLACKBOT": "Slackbot"}
    web = MagicMock()
    web.conversations_info = AsyncMock(return_value={"channel": {"name": "general", "num_members": 5}})
    web.conversations_members = AsyncMock(return_value={"members": list(people)})
    profile = {"image_192": "https://x/1.png"}
    web.users_info = AsyncMock(side_effect=lambda user: {"user": {"real_name": people[user], "profile": profile}})
    members = [{"id": user, "name": f"login{user}", "is_bot": user == "UBOT"} for user in people]
    web.users_list = AsyncMock(return_value={"members": members})
    build = lambda user, text="": make_event("slack", user, text, kind=SlackMessageEvent, args=(web,))
    found = await draw_all(plugin, build, "slack", ["U1", "U2"], ["UBOT", BOT, "USLACKBOT"])
    assert (found["U2"].name, found["U2"].username) == ("乙", "loginU2")
    assert web.conversations_members.await_count == 1  # 十分钟内不重复读
    assert await plugin.chats.avatar(build("U1"), "", "U2") == "https://x/1.png"


async def test_mattermost(plugin):
    client = MagicMock()
    client.get_channel = AsyncMock(return_value={"display_name": "城镇"})
    client.get_channel_stats = AsyncMock(return_value={"member_count": 4})
    client.get_channel_members = AsyncMock(return_value=[{"user_id": user} for user in ("a", "b", "c", "bot")])
    users = [{"id": user, "username": f"login_{user}", "is_bot": user == "bot"} for user in ("a", "b", "bot")]
    users.append({"id": "c", "username": "gone", "delete_at": 99})
    client.get_users_by_ids = AsyncMock(return_value=users)
    build = lambda user, text="": make_event("mattermost", user, text, kind=MattermostMessageEvent, args=(client,))
    await draw_all(plugin, build, "mattermost", ["a", "b"], ["bot", "c"])


async def test_kook(plugin):
    items = [{"id": str(i), "nickname": f"K{i}", "username": f"k{i}", "bot": i == 3} for i in (1, 2, 3)]
    client = MagicMock()
    client.get_channel = AsyncMock(return_value={"name": "文字频道", "guild_id": "9"})
    client.get_guild = AsyncMock(return_value={"roles": []})
    client.get_guild_roles = AsyncMock(return_value={"items": []})
    client.get_guild_users = AsyncMock(return_value={"items": items, "meta": {"page_total": 1}})

    def build(user, text=""):
        raw = {"extra": {"guild_id": "9", "author": {"nickname": f"K{user}", "username": "k", "avatar": "https://k/a"}}}
        return make_event("kook", user, text, raw=raw, kind=KookEvent, args=(client,))

    await draw_all(plugin, build, "kook", ["1", "2"], ["3"])
    assert await plugin.chats.avatar(build("1"), "my_kook:room", "1") == "https://k/a"


async def test_satori(plugin):
    data = [{"user": {"id": user, "name": f"S{user}"}} for user in ("1", "2", BOT)]
    adapter = NS(logins=[{"platform": "qq", "user": {"id": BOT}}], send_http_request=AsyncMock())
    adapter.send_http_request.side_effect = lambda method, path, *rest: {"data": data} if "member" in path else {}
    raw = {"login": {"platform": "qq", "user": {"id": BOT}}, "user": {"name": "S", "avatar": None}}
    build = lambda user, text="": make_event("satori", user, text, raw=raw, kind=SatoriPlatformEvent, args=(adapter,))
    await draw_all(plugin, build, "satori", ["1", "2"], [BOT])


async def test_line_without_member_permission(plugin):
    """未认证的 LINE 账号拿不到名单，但能查到说话的人叫什么；没有公网地址时不发图片。"""
    api = AsyncMock()
    api.get_group_summary.return_value = api.get_chat_member_ids.return_value = None
    api.get_chat_member_count.return_value = None
    api.get_chat_member_profile.side_effect = lambda kind, group, user: {
        "displayName": f"线{user}",
        "pictureUrl": "https://l/1",
    }
    raw = {"source": {"type": "group", "groupId": "room"}}
    build = lambda user, text="": make_event("line", user, text, raw=raw, kind=LineMessageEvent, args=(api,))
    await send(plugin, build("U2", "嗨"))
    await send(plugin, build("U2", "嗨"))
    assert api.get_chat_member_profile.await_count == 1
    object.__setattr__(plugin.settings, "use_card", True)
    assert "配对成功：线U2" in await send(plugin, build("U1", "今日老婆"))
    assert "指令帮助" in await send(plugin, build("U1", "老婆帮助"))
    plugin.context.get_config.return_value = {"callback_api_base": "https://bot.example.com"}
    assert await send(plugin, build("U1", "查询老婆")) == ""  # 只有图片


async def test_discord(plugin):
    user = lambda number, bot=False: NS(
        id=number, name=f"login{number}", bot=bot, display_avatar=NS(url=f"https://d/{number}.png")
    )
    users = {number: user(number, number == 3) for number in (1, 2, 3)}
    client = NS(get_user=users.get)

    class DiscordEvent(AstrMessageEvent):
        async def get_group(self, group_id=None, **kwargs):
            return Group("room", members=[MessageMember(str(number), f"D{number}") for number in users])

    build = lambda number, text="": make_event(
        "discord", number, text, raw=NS(author=users[int(number)]), kind=DiscordEvent
    )
    for event in (first := build("1"), rob := build("2", "许愿 <@!1>")):
        event.client = client
    assert {member.id for member in await roster(plugin, first)} == {"1", "2"}
    assert "许愿成功：D1" in await send(plugin, rob)
    assert await plugin.chats.avatar(first, "", "2") == "https://d/2.png"
    assert platforms._speaker(build("3")) is None


async def test_broken_list_falls_back_to_speakers(plugin):
    class Broken(AstrMessageEvent):
        async def get_group(self, group_id=None, **kwargs):
            raise RuntimeError("没有权限")

    await send(plugin, make_event("misskey", "a", "嗨", kind=Broken))
    assert "配对成功：名字a" in await send(plugin, make_event("misskey", "b", "今日老婆", kind=Broken))


# ---------- Telegram：从真实的消息结构开始 ----------


async def telegram_event(user, text, entities=(), *, topic=None, username=None, name="张三", is_bot=False):
    chat = {"id": -100123, "type": "supergroup", "title": "电报群"}
    sender = {"id": user, "is_bot": is_bot, "first_name": name, **({"username": username} if username else {})}
    message = {"message_id": 1, "date": 0, "chat": chat, "from": sender, "text": text, "entities": list(entities)}
    if topic:
        message |= {"message_thread_id": topic, "is_topic_message": True}
    client = MagicMock(username="wife_bot")
    client.get_chat = client.get_chat_member_count = client.get_chat_administrators = AsyncMock(return_value=NS())
    photo = NS(download_as_bytearray=AsyncMock(return_value=bytearray(b"jpg")))
    client.get_user_profile_photos = AsyncMock(return_value=NS(photos=[[NS(file_id="小"), NS(file_id="大")]]))
    client.get_file = AsyncMock(return_value=photo)
    adapter = object.__new__(TelegramPlatformAdapter)
    adapter.client, adapter._forum_topic_names = client, {}
    update = Update.de_json({"update_id": 1, "message": message}, None)
    converted = await adapter.convert_message(update, NS(bot=NS(username="wife_bot", id=999)))
    event = make_event("telegram", str(user), converted.message_str.removeprefix("/"))
    event.message_obj, event.client = converted, client
    return event


async def test_telegram(plugin):
    mention = lambda kind, start, length, **more: {"type": kind, "offset": start, "length": length, **more}
    await send(plugin, await telegram_event(1, "早", username="Alice", name="爱丽丝"))
    await send(plugin, await telegram_event(2, "早", topic=7, name="没有用户名"))
    await send(plugin, await telegram_event(3, "早", username="other_bot", is_bot=True))
    await send(plugin, await telegram_event(777000, "频道消息"))
    key = "my_telegram:-100123"
    assert {member.id: member.name for member in plugin.storage.seen(key)} == {"1": "爱丽丝", "2": "没有用户名"}

    event = await telegram_event(4, "/许愿 @alice", [mention("mention", 4, 6)], name="王五", topic=9)
    assert "许愿成功：爱丽丝" in await send(plugin, event)
    assert pair(plugin, "1", key).partner("1").name == "王五"
    someone = {"id": 2, "is_bot": False, "first_name": "没有用户名"}
    event = await telegram_event(5, "/许愿 没有用户名", [mention("text_mention", 4, 5, user=someone)])
    assert "许愿成功：没有用户名" in await send(plugin, event)
    assert "找不到这位群友" in await send(plugin, await telegram_event(6, "/许愿 @nobody", [mention("mention", 4, 7)]))
    assert plugin.storage.group_stats(*plugin.service.today())[0]["name"] == "电报群"
    assert await plugin.chats.avatar(event, key, "1") == b"jpg"


# ---------- 头像与升级 ----------


async def test_avatar_sources(plugin):
    async def find(user):
        if user == "坏":
            raise RuntimeError("没有权限")
        return {"图": b"data", "空": "", "怪": "file:///etc/passwd"}[user]

    assert await plugin.avatars.fetch("图", "空", "怪", "坏", find=find) == {"图": b"data"}


def test_upgrade_from_first_version(tmp_path):
    """1.0.0 的数据库没有 seen 表，打开时补上，原有数据不动。"""
    storage = Storage(tmp_path / "wife.db")
    storage.open()
    storage.add_block("1", "2", 99)
    storage._db.executescript("DROP TABLE seen; PRAGMA user_version = 1;")
    storage.close()
    storage.open()
    assert storage.seen("1") == [] and storage.blocked_until("1", "2", 0) == 99
    assert storage._value("PRAGMA user_version") == 2 and "seen" in SEEN
    storage.close()


@pytest.mark.parametrize("group", ["1", "my_telegram:-100"])
def test_blacklist_covers_other_platforms(plugin, group):
    plugin.storage.add_blacklist(group, "ou_x", 0)
    assert plugin.service.excluded(group) == {"ou_x"} and plugin.service.excluded("2") == set()


# ---------- 读名单的时机 ----------


class Listing(AstrMessageEvent):
    people: list = []
    reads = 0

    async def get_group(self, group_id=None, **kwargs):
        Listing.reads += 1
        await asyncio.sleep(0.01)
        return Group("room", members=[MessageMember(user, name) for user, name in Listing.people])


@pytest.fixture
def listing(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(platforms, "time", NS(monotonic=lambda: now[0]))  # 不能动事件循环用的时钟
    Listing.reads, Listing.people = 0, [("a", "甲"), ("b", "b"), ("c", "丙"), ("d", "丁")]
    return now


async def test_concurrent_draws_read_the_list_once(plugin, listing):
    draw = lambda user: send(plugin, make_event("misskey", user, "今日老婆", kind=Listing))
    await asyncio.gather(*(draw(user) for user in "abcd"))
    assert Listing.reads == 1
    assert all(partner(plugin, "misskey", user) for user in "abcd")


async def test_list_is_reread_for_newcomers_and_after_empty(plugin, listing):
    wish = lambda text, user="a": send(plugin, make_event("misskey", user, f"许愿 {text}", kind=Listing))
    Listing.people = []
    assert "找不到这位群友" in await wish("新人")
    Listing.people = [("a", "甲"), ("new", "新人"), ("b", "b")]
    assert "找不到这位群友" in await wish("新人") and Listing.reads == 1  # 一分钟内不反复读
    listing[0] += 60
    assert "找不到这位群友" in await wish("更新的人") and Listing.reads == 2
    Listing.people.append(("newer", "更新的人"))
    listing[0] += 60
    assert "许愿成功：更新的人" in await wish("更新的人") and Listing.reads == 3
    found = await roster(plugin, make_event("misskey", "b", kind=Listing))
    assert {member.id: member.name for member in found}["b"] == "b"


async def test_renamed_command_keeps_spaces_in_names(plugin):
    """在 AstrBot 里把指令改成带空格的名字，也能找到昵称里有空格的人。"""
    await send(plugin, make_event("lark", "ou_a", "早", name="张 三"))
    [handler] = [h for h in star_handlers_registry if h.handler_full_name == f"{main.__name__}_wish"]
    command = handler.event_filters[0]
    command.command_name, command._cmpl_cmd_names = "老婆 许愿", None
    try:
        assert "许愿成功：张 三" in await send(plugin, make_event("lark", "ou_me", "老婆 许愿 张 三"))
    finally:
        command.command_name, command._cmpl_cmd_names = "许愿", None
