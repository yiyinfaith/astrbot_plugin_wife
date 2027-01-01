"""「今日老婆管理」页面用的接口，挂在 /api/plug/astrbot_plugin_wife/ 下面。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from typing import Any

from .config import EVERY_GROUP
from .service import KINDS, WifeService
from .storage import RESETS, Pair

PAGE_SIZE = 20
# 路径、方法、对应的处理函数
ROUTES = (
    ("overview", "GET", "overview"),
    ("pairs", "GET", "pairs"),
    ("blacklist", "GET", "blacklist"),
    ("blacklist/add", "POST", "add_blacklist"),
    ("blacklist/remove", "POST", "remove_blacklist"),
    ("reset", "POST", "reset"),
)


class WebError(Exception):
    """提交的内容有问题，文字直接显示在页面上。"""


class WebApi:
    def __init__(self, service: WifeService, forget: Callable[[str, str], None]) -> None:
        self._service = service
        self._storage = service.storage
        self._forget = forget  # 从插件配置里去掉一条黑名单

    async def overview(self, query: Mapping[str, Any]) -> dict[str, Any]:
        return await asyncio.to_thread(self._overview)

    async def pairs(self, query: Mapping[str, Any]) -> dict[str, Any]:
        return await asyncio.to_thread(self._pairs, query)

    async def blacklist(self, query: Mapping[str, Any]) -> dict[str, Any]:
        return await asyncio.to_thread(self._blacklist)

    async def add_blacklist(self, body: Mapping[str, Any]) -> dict[str, Any]:
        group, user = _group(body, empty=True), _user(body)
        now = self._service.today()[1]
        if (group, user) in self._service.settings.blacklist or not await asyncio.to_thread(
            self._storage.add_blacklist, group, user, now
        ):
            raise WebError("这个人已经在名单里了")
        return {"added": user}

    async def remove_blacklist(self, body: Mapping[str, Any]) -> dict[str, Any]:
        group, user = _group(body, empty=True), _user(body)
        removed = await asyncio.to_thread(self._storage.remove_blacklist, group, user)
        if (group, user) in self._service.settings.blacklist:
            self._forget(group, user)
            removed = True
        if not removed:
            raise WebError("名单里没有这一条，可能已经移除了")
        return {"removed": user}

    async def reset(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """必须写明范围：all 为 true 才处理所有群，免得漏传群号时误清全部。"""
        scopes = body.get("scopes")
        if not isinstance(scopes, list) or not scopes or any(scope not in tuple(RESETS) for scope in scopes):
            raise WebError("请选择要重置的内容")
        everything = body.get("all") is True
        group = None if everything else _group(body)
        day = self._service.today()[0]
        return {"removed": await asyncio.to_thread(self._storage.reset, list(dict.fromkeys(scopes)), group, day)}

    def _overview(self) -> dict[str, Any]:
        day, now = self._service.today()
        self._service.tidy()
        config = self._service.settings.blacklist
        stored = {(group, user) for group, user, _ in self._storage.blacklist()}
        return {
            "today": day,
            "stats": {**self._storage.overview(day, now), "blacklist": len(config | stored)},
            "groups": self._storage.group_stats(day, now),
        }

    def _pairs(self, query: Mapping[str, Any]) -> dict[str, Any]:
        today = self._service.today()[0]
        days = self._storage.days()
        day = str(query.get("day") or today)
        group, text = str(query.get("group") or ""), str(query.get("q") or "").strip()[:50]
        try:
            page = max(1, min(int(query.get("page") or 1), 10**6))
        except ValueError:
            page = 1
        rows, total = self._storage.search_pairs(day, group, text, page, PAGE_SIZE)
        pages = max(1, -(-total // PAGE_SIZE))
        if page > pages:
            page = pages
            rows, total = self._storage.search_pairs(day, group, text, page, PAGE_SIZE)
        return {
            "today": today,
            "days": days if today in days else [today, *days],
            "items": [_row(pair, name) for pair, name in rows],
            "total": total,
            "page": page,
            "pages": pages,
        }

    def _blacklist(self) -> dict[str, Any]:
        stored = self._storage.blacklist()
        items = [{"group": group, "user": user, "at": at, "source": "panel"} for group, user, at in stored]
        known = {(group, user) for group, user, _ in stored}
        items += [
            {"group": group, "user": user, "at": 0, "source": "config"}
            for group, user in sorted(self._service.settings.blacklist - known)
        ]
        return {"items": items}


def _row(pair: Pair, group_name: str) -> dict[str, Any]:
    return {
        "id": pair.id,
        "group": {"id": pair.group_id, "name": group_name},
        "a": {"id": pair.a.id, "name": pair.a.name},
        "b": {"id": pair.b.id, "name": pair.b.name},
        "kind": pair.kind,
        "kind_name": KINDS.get(pair.kind, pair.kind),
        "locked": pair.locked,
        "at": pair.created_at,
    }


def _user(body: Mapping[str, Any]) -> str:
    value = str(body.get("user") or "").strip()
    if not value:
        raise WebError("请填写 QQ 号或用户 ID")
    return _checked(value, "用户 ID")


def _group(body: Mapping[str, Any], *, empty: bool = False) -> str:
    """QQ 群是纯数字，其他平台是「平台ID:群号」。"""
    value = str(body.get("group") or "").strip().replace("：", ":")
    if not value:
        if empty:
            return EVERY_GROUP
        raise WebError("请填写群号")
    platform, colon, group = value.partition(":")
    if not (value.isascii() and value.isdigit()) and not (colon and platform and group):
        raise WebError("QQ 群填数字群号，其他平台填「平台ID:群号」")
    return _checked(value, "群号")


def _checked(value: str, label: str) -> str:
    if len(value) > 200 or not value.isprintable() or any(char.isspace() for char in value):
        raise WebError(f"{label}不能有空格，也不能太长")
    return value
