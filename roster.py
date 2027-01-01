"""QQ 群成员读取：直接走 AstrBot 已经连好的 OneBot v11 接口，不需要另外配置地址。"""

from __future__ import annotations

import asyncio
import unicodedata
from typing import Any

from astrbot.api import logger

from .storage import Member

TIMEOUT = 15
# QQ 群管家和官方机器人使用的号段，永远不参与配对
SYSTEM_RANGES = (
    (2854196301, 2854216399),  # 含 QQ 群管家 2854196310
    (3889000000, 3889999999),
    (4010000000, 4019999999),
    (66600000, 66600000),
    (3328144510, 3328144510),
)


class RosterError(Exception):
    """协议端没能给出群成员。"""


class Refused(Exception):
    """按规则不能这么做，文字直接回复给用户。"""


def is_system_account(user_id: str) -> bool:
    if not (user_id.isascii() and user_id.isdigit()):
        return True
    number = int(user_id)
    return number == 0 or any(low <= number <= high for low, high in SYSTEM_RANGES)


def clean_name(name: Any, fallback: str) -> str:
    """去掉换行、控制符和会打乱排版的不可见字符。"""
    text = "".join(" " if c.isspace() else c for c in str(name or ""))
    text = "".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Co", "Cn"))
    return " ".join(text.split()) or fallback


class Roster:
    """一个 QQ 群的成员名单，每条指令临时建一个。"""

    hint = ""  # 找不到人时的补充说明，QQ 能拿到完整名单，不需要
    is_system = staticmethod(is_system_account)

    def __init__(self, bot: Any, group_id: str, self_id: str) -> None:
        self._bot = bot
        self._group_id = group_id
        self._self_id = self_id

    async def _call(self, action: str, **params: Any) -> Any:
        if self._self_id.isdigit():
            params["self_id"] = int(self._self_id)  # 多个账号共用一个连接端口时指明用哪个
        async with asyncio.timeout(TIMEOUT):
            return await self._bot.api.call_action(action, group_id=int(self._group_id), **params)

    async def members(self) -> list[Member]:
        """能参与配对的成员：已经去掉机器人自己、系统账号和官方机器人。"""
        try:
            answer = await self._call("get_group_member_list")
        except Exception as exc:
            raise RosterError(f"get_group_member_list 失败：{exc!r}") from exc
        if isinstance(answer, dict):  # 个别协议端会多包一层
            answer = answer.get("data")
        if not isinstance(answer, list):
            raise RosterError(f"get_group_member_list 返回了意外的内容：{type(answer).__name__}")
        found = {member.id: member for item in answer if (member := self._member(item))}
        return list(found.values())

    async def member(self, user_id: str) -> Member | None:
        """查一位群友，不在群里时返回 None。以完整名单为准，名单读不到才单独查。"""
        try:
            return next((member for member in await self.members() if member.id == user_id), None)
        except RosterError as exc:
            logger.debug(f"[今日老婆] {exc}，改为单独查询")
            try:
                answer = await self._call("get_group_member_info", user_id=int(user_id), no_cache=False)
            except Exception:
                raise exc from None
        if isinstance(answer, dict) and isinstance(answer.get("data"), dict):
            answer = answer["data"]
        # 有的协议端对群外的人也返回成功，只是昵称和名片都是空的，这种不能当作在群里
        if not isinstance(answer, dict) or not (answer.get("card") or answer.get("nickname")):
            return None
        return self._member(answer) if str(answer.get("user_id")) == user_id else None

    def _member(self, item: Any) -> Member | None:
        if not isinstance(item, dict) or not item.get("user_id"):
            return None
        user_id = str(item["user_id"])
        if user_id == self._self_id or is_system_account(user_id) or item.get("is_robot") is True:
            return None
        return Member(user_id, clean_name(item.get("card") or item.get("nickname"), user_id))
