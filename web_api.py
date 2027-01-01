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
        group, user = _number(body, "group", "群号", empty=True), _number(body, "user", "QQ 号")
        now = self._service.today()[1]
        if (group, user) in self._service.settings.blacklist or not await asyncio.to_thread(
            self._storage.add_blacklist, group, user, now
        ):
            raise WebError("这个 QQ 号已经在名单里了")
        return {"added": user}

    async def remove_blacklist(self, body: Mapping[str, Any]) -> dict[str, Any]:
        group, user = _number(body, "group", "群号", empty=True), _number(body, "user", "QQ 号")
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
        if not isinstance(scopes, list) or not scopes or any(scope not in RESETS for scope in scopes):
            raise WebError("请选择要重置的内容")
        everything = body.get("all") is True
        group = None if everything else _number(body, "group", "群号")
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


def _number(body: Mapping[str, Any], key: str, label: str, *, empty: bool = False) -> str:
    value = str(body.get(key) or "").strip()
    if empty and not value:
        return EVERY_GROUP
    if not (value.isascii() and value.isdigit() and 5 <= len(value) <= 12):
        raise WebError(f"{label}要填 5 到 12 位数字")
    return value
