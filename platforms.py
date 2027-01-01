"""QQ（OneBot v11）以外的平台：认人、读成员名单、找头像。

这些平台给的信息差别很大：有的能拿到完整名单，有的只知道谁说过话。
平台专有的字段都集中在这里，读不到时按「没有」处理，不影响玩法。
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import astrbot.api.message_components as Comp
from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent

from .roster import Refused, clean_name
from .storage import Member, Storage

QQ = "aiocqhttp"
KEEP_DAYS = 30  # 说过话的人记多久
LIST_TIMEOUT = 30
LIST_CACHE = 600  # 名单要翻很多页，隔一会儿才重新读
LIST_RETRY = 60  # 名单是空的，或者名单里没有要找的人时，过这么久就可以重读
TELEGRAM_SERVICE = "777000"  # 频道转发到讨论群时用的官方账号


def group_key(event: AstrMessageEvent) -> str:
    """保存数据用的群号。别的平台带上平台 ID，不会和 QQ 群号或另一个平台重复。"""
    group_id, platform = str(event.get_group_id() or ""), event.get_platform_name()
    if not group_id or platform == QQ:
        return group_id
    if platform == "telegram":
        group_id = group_id.split("#")[0]  # 同一个群的各个话题算一个群
    return f"{event.get_platform_id()}:{group_id}"


def group_name(event: AstrMessageEvent) -> str:
    if event.get_platform_name() == "telegram":  # 框架给的群名后面带着话题名
        title = getattr(getattr(event.message_obj.raw_message, "effective_chat", None), "title", "")
        return clean_name(title, "")
    return clean_name(getattr(getattr(event.message_obj, "group", None), "group_name", ""), "")


def target(event: AstrMessageEvent, text: str) -> str:
    """要许愿或强娶谁：先看 @，再看写的文字。@ 机器人自己通常只是为了唤醒，不算目标。"""
    ignored = {"", "all", "qq_official", str(event.get_self_id()).lower()}
    for part in event.get_messages():
        if isinstance(part, Comp.At) and str(part.qq).lower() not in ignored:
            return str(part.qq)
    if event.get_platform_name() == QQ:
        text = (text.split() or [""])[0]
        return text if text.isascii() and text.isdigit() and 5 <= len(text) <= 12 else ""
    message = getattr(event.message_obj.raw_message, "effective_message", None)
    for entity in getattr(message, "entities", None) or ():  # Telegram 上没有用户名的人
        if getattr(entity, "type", "") == "text_mention" and entity.user:
            return str(entity.user.id)
    for user_id in re.findall(r"<@!?([\w-]+)>", text):
        if user_id.lower() not in ignored:
            return user_id
    return clean_name(text, "").removeprefix("@")[:100]


def can_send_image(event: AstrMessageEvent, config: dict[str, Any]) -> bool:
    """LINE 只能发公网 https 图片，没有配置对外地址时图片会被丢掉，得改发文字。"""
    return event.get_platform_name() != "line" or str(config.get("callback_api_base") or "").startswith("https://")


def _speaker(event: AstrMessageEvent) -> Member | None:
    """发消息的人；机器人、匿名身份和平台没给 ID 的返回 None。"""
    platform, raw = event.get_platform_name(), event.message_obj.raw_message
    user_id = str(event.get_sender_id() or "")
    if user_id in ("", "unknown", str(event.get_self_id()), str(event.get_group_id())):
        return None
    name, username, avatar, is_bot = event.get_sender_name(), "", "", False
    if platform == "telegram" and (user := getattr(raw, "effective_user", None)):
        name, username = user.full_name, user.username
        is_bot = user.is_bot or user_id == TELEGRAM_SERVICE
    elif platform == "discord" and (user := getattr(raw, "author", None) or getattr(raw, "user", None)):
        username, is_bot, avatar = user.name, user.bot, user.display_avatar.url
    elif platform == "kook" and isinstance(raw, dict):
        user = (raw.get("extra") or {}).get("author") or {}
        name, username = user.get("nickname") or name, user.get("username")
        is_bot, avatar = user.get("bot"), user.get("avatar")
    elif platform == "satori" and isinstance(raw, dict):
        user = raw.get("user") or {}
        username, is_bot, avatar = user.get("name"), user.get("is_bot"), user.get("avatar")
    elif platform in ("qq_official", "qq_official_webhook"):
        avatar = event.get_extra("sender_avatar")
    elif platform == "line":
        name = ""  # 框架给的是 ID 的前几位
    if is_bot is True:
        return None
    return Member(user_id, clean_name(name, _nameless(user_id)), str(username or ""), str(avatar or ""))


def _nameless(user_id: str) -> str:
    return f"群友 {user_id[-4:]}" if len(user_id) > 12 else user_id


async def _line_profile(event: Any, me: Member) -> Member:
    source = event.message_obj.raw_message["source"]
    async with asyncio.timeout(10):
        profile = await event.line_api.get_chat_member_profile(source["type"], str(event.get_group_id()), me.id)
    profile = profile or {}
    return replace(
        me, name=clean_name(profile.get("displayName"), me.name), avatar=str(profile.get("pictureUrl") or "")
    )


async def _details(event: Any, user_ids: list[str]) -> tuple[set[str], dict[str, str]]:
    """名单里没说谁是机器人，能另外查到的查一下。返回（机器人，{用户 ID: 用户名}）。"""
    platform = event.get_platform_name()
    users: list[dict[str, Any]] = []
    if platform == "discord":
        found = [user for user_id in user_ids if (user := event.client.get_user(int(user_id)))]
        users = [{"id": user.id, "bot": user.bot, "username": user.name} for user in found]
    elif platform == "slack":
        cursor = ""
        for _ in range(10):
            page = await event.web_client.users_list(limit=1000, cursor=cursor)
            users += [
                {"id": user["id"], "bot": user.get("is_bot") or user["id"] == "USLACKBOT", "username": user.get("name")}
                for user in page["members"]
            ]
            cursor = (page.get("response_metadata") or {}).get("next_cursor") or ""
            if not cursor:
                break
    elif platform == "mattermost":
        for start in range(0, len(user_ids), 100):
            page = await event.client.get_users_by_ids(user_ids[start : start + 100])
            users += [{**user, "bot": user.get("is_bot") or bool(user.get("delete_at"))} for user in page]
    elif platform == "kook":
        guild_id = str(event.message_obj.raw_message["extra"]["guild_id"])
        for number in range(1, 101):
            page = await event.client.get_guild_users(
                guild_id, channel_id=str(event.get_group_id()), page=number, page_size=50
            )
            users += page.get("items") or []
            if number >= ((page.get("meta") or {}).get("page_total") or 1):
                break
    bots = {str(user["id"]) for user in users if user.get("bot")}
    return bots, {str(user["id"]): str(user.get("username") or "") for user in users}


class Chats:
    """记住各个群里说过话的人和读到的名单，所有指令共用一份。"""

    def __init__(self, storage: Storage, today: Callable[[], tuple[str, int]]) -> None:
        self._storage = storage
        self._today = today
        self._day = ""
        self._seen: dict[tuple[str, str], Member] = {}  # 今天已经保存过的，没变化就不再写
        self._lists: dict[str, tuple[float, list[Member]]] = {}  # 读到的时间和名单
        self._reading: dict[str, asyncio.Lock] = {}

    async def remember(self, event: AstrMessageEvent) -> Member | None:
        """记下发消息的人并返回 TA。"""
        group_id = group_key(event)
        me = _speaker(event) if group_id else None
        if me is None:
            return None
        day = self._today()[0]
        if day != self._day or len(self._seen) > 50000:
            self._day = day
            self._seen.clear()
        known = self._seen.get((group_id, me.id))
        if event.get_platform_name() == "line":
            if known:
                return known
            try:
                me = await _line_profile(event, me)
            except Exception as exc:  # noqa: BLE001 平台接口出什么错都只是少个昵称
                logger.debug(f"[今日老婆] 读取 LINE 昵称失败：{type(exc).__name__}")
        if me != known:
            await asyncio.to_thread(self._storage.see, group_id, me, day)
            self._seen[group_id, me.id] = me
        return me

    async def spoken(self, group_id: str) -> dict[str, Member]:
        return {member.id: member for member in await asyncio.to_thread(self._storage.seen, group_id)}

    async def listed(self, event: AstrMessageEvent, group_id: str, max_age: int = LIST_CACHE) -> list[Member]:
        """平台给的成员名单，已经去掉机器人；拿不到时是空的。几个人同时要时只读一次。"""
        async with self._reading.setdefault(group_id, asyncio.Lock()):
            read_at, members = self._lists.get(group_id, (float("-inf"), []))
            if time.monotonic() - read_at >= (max_age if members else LIST_RETRY):
                members = await self._read(event, group_id)
                self._lists[group_id] = (time.monotonic(), members)
            return members

    async def _read(self, event: AstrMessageEvent, group_id: str) -> list[Member]:
        members: list[Member] = []
        try:
            async with asyncio.timeout(LIST_TIMEOUT):
                group = await event.get_group()
            members = [
                # 有的平台查不到昵称时给的是 ID，这种当作没有昵称
                Member(str(item.user_id), clean_name(item.nickname if item.nickname != item.user_id else "", ""))
                for item in (group.members if group else None) or ()
                if item.user_id and str(item.user_id) != str(event.get_self_id())
            ]
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[今日老婆] 读取 {group_id} 的成员名单失败：{type(exc).__name__}")
        if members:
            try:
                async with asyncio.timeout(LIST_TIMEOUT):
                    bots, usernames = await _details(event, [member.id for member in members])
                members = [replace(m, username=usernames.get(m.id, "")) for m in members if m.id not in bots]
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[今日老婆] 没能分辨 {group_id} 里的机器人：{type(exc).__name__}")
        return members

    async def avatar(self, event: Any, group_id: str, user_id: str) -> str | bytes:
        """头像的链接或内容，没有时返回空字符串。"""
        platform = event.get_platform_name()
        if platform == "telegram":  # 下载链接里有 Token，直接用适配器的客户端取内容
            photos = (await event.client.get_user_profile_photos(int(user_id), limit=1)).photos
            if not photos:
                return ""
            file = await event.client.get_file(photos[0][-1].file_id)
            return bytes(await file.download_as_bytearray())
        if platform == "discord" and (user := event.client.get_user(int(user_id))):
            return user.display_avatar.url
        if platform == "slack":
            profile = (await event.web_client.users_info(user=user_id))["user"]["profile"]
            return profile.get("image_512") or profile.get("image_192") or ""
        member = (await self.spoken(group_id)).get(user_id)
        return member.avatar if member else ""


class ChatRoster:
    """和 Roster 用法一样的名单：平台给了完整名单就用名单，没给就用最近说过话的人。"""

    def __init__(self, event: AstrMessageEvent, group_id: str, chats: Chats) -> None:
        self._event = event
        self._group_id = group_id
        self._chats = chats
        self.hint = ""  # 找不到人时补充说明原因

    @staticmethod
    def is_system(user_id: str) -> bool:
        return False  # 机器人在读名单时就去掉了

    async def members(self, max_age: int = LIST_CACHE) -> list[Member]:
        spoken = await self._chats.spoken(self._group_id)
        listed = await self._chats.listed(self._event, self._group_id, max_age)
        if not listed:
            self.hint = f"\n拿不到这个群的成员名单，只能选最近 {KEEP_DAYS} 天在群里说过话的人"
            return list(spoken.values())
        members = []
        for member in listed:
            known = spoken.get(member.id)
            name = member.name or (known.name if known else _nameless(member.id))
            username = member.username or (known.username if known else "")
            members.append(Member(member.id, name, username))
        return members

    async def member(self, wanted: str) -> Member | None:
        """按用户 ID、用户名、昵称的顺序找人。"""
        text = wanted.casefold()
        for max_age in (LIST_CACHE, LIST_RETRY):  # 可能刚进群，第二遍用更新的名单
            members = await self.members(max_age)
            for key in ("id", "username", "name"):
                found = [member for member in members if getattr(member, key).casefold() == text]
                if len(found) > 1 and key != "id":
                    raise Refused("群里有好几位同名的人，请 @ TA，或者写 TA 的用户 ID")
                if found:
                    return found[0]
        return None
