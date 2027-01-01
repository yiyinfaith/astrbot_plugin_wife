"""今日老婆：每天抽一位群友做伴侣，可以许愿、强娶和锁定。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import astrbot.api.message_components as Comp
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageEventResult, filter
from astrbot.api.star import Context, Star, StarTools
from astrbot.api.web import error_response, json_response, request

from . import card_renderer
from .avatars import Avatars
from .config import Settings, parse_entry
from .roster import Roster, RosterError, clean_name
from .service import Outcome, Refused, WifeService
from .storage import Member, Storage, StorageClosed
from .web_api import ROUTES, WebApi, WebError

PLUGIN_NAME = "astrbot_plugin_wife"


class WifePlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig) -> None:
        super().__init__(context)
        self.config = config
        self.settings = Settings.read(config)
        self.storage = Storage(Path(StarTools.get_data_dir(PLUGIN_NAME)) / "wife.db")
        self.service = WifeService(self.storage, self.settings, _zone(context))
        self.avatars = Avatars()
        self.web = WebApi(self.service, self._forget_blacklist)
        for path, method, name in ROUTES:
            context.register_web_api(
                f"/{PLUGIN_NAME}/{path}", self._web_handler(method, name), [method], f"今日老婆 {path}"
            )

    async def initialize(self) -> None:
        await asyncio.to_thread(self.storage.open)

    async def terminate(self) -> None:
        """停用或重载时关掉头像连接和数据库；没有后台任务要停。"""
        await self.avatars.close()
        await asyncio.to_thread(self.storage.close)

    # ---------- 指令 ----------

    @filter.command("今日老婆")
    async def draw(self, event: AstrMessageEvent):
        """随机抽取一位群友作为今天的伴侣，已经配对时显示当前伴侣"""
        yield await self._play(event, lambda group, me, roster: self.service.draw(group, me, roster))

    @filter.command("查询老婆")
    async def query(self, event: AstrMessageEvent):
        """查看今天的伴侣和当前状态"""
        yield await self._play(event, lambda group, me, roster: self.service.query(group, me))

    @filter.command("我要分手")
    async def breakup(self, event: AstrMessageEvent):
        """和当前伴侣分开，双方进入冷静期"""
        yield await self._play(event, lambda group, me, roster: self.service.breakup(group, me))

    @filter.command("许愿")
    async def wish(self, event: AstrMessageEvent, target: str = ""):
        """<@群友|QQ号>，指定一位还没有伴侣的群友"""
        yield await self._aim(event, target, "许愿", self.service.wish)

    @filter.command("强娶")
    async def rob(self, event: AstrMessageEvent, target: str = ""):
        """<@群友|QQ号>，抢走别人的伴侣，成功与否都扣次数"""
        yield await self._aim(event, target, "强娶", self.service.rob)

    @filter.command("锁定")
    async def lock(self, event: AstrMessageEvent):
        """锁住当前关系，今天不会被强娶"""
        yield await self._play(event, lambda group, me, roster: self.service.lock(group, me))

    @filter.command("老婆帮助", alias={"老婆菜单"})
    async def help(self, event: AstrMessageEvent):
        """查看玩法、指令和当前规则"""
        prefix = self._prefix(event)
        try:
            image = await asyncio.to_thread(card_renderer.help_card, self.settings, prefix)
            result = event.chain_result([Comp.Image.fromBytes(image)])
        except Exception:
            logger.exception("[今日老婆] 帮助图片生成失败，改发文字")
            result = event.plain_result(card_renderer.help_text(self.settings, prefix))
        yield result

    # ---------- 执行与回复 ----------

    async def _aim(
        self,
        event: AstrMessageEvent,
        text: str,
        action: str,
        act: Callable[[str, Member, str, Roster], Awaitable[Outcome]],
    ) -> MessageEventResult:
        target = _target(event, text)
        if not target:
            return event.plain_result(f"请写明要{action}谁：{self._prefix(event)}{action} @群友，或者 {action} QQ号")
        return await self._play(event, lambda group, me, roster: act(group, me, target, roster))

    async def _play(
        self, event: AstrMessageEvent, act: Callable[[str, Member, Roster], Awaitable[Outcome]]
    ) -> MessageEventResult:
        """执行一条玩法指令，把结果做成卡片；所有出错都变成一句看得懂的话。"""
        group_id, user_id = str(event.get_group_id() or ""), str(event.get_sender_id())
        bot = getattr(event, "bot", None)
        if event.get_platform_name() != "aiocqhttp" or bot is None:
            return event.plain_result("今日老婆只支持通过 OneBot v11 接入的 QQ 群")
        if not group_id:
            return event.plain_result("请在 QQ 群里使用")
        try:
            me = Member(user_id, clean_name(event.get_sender_name(), user_id))
            await self._remember_group(event, group_id)
            outcome = await act(group_id, me, Roster(bot, group_id, str(event.get_self_id())))
            return await self._reply(event, outcome)
        except (Refused, StorageClosed) as exc:
            return event.plain_result(str(exc))
        except RosterError as exc:
            logger.warning(f"[今日老婆] 群 {group_id} 读取群成员失败：{exc}")
            return event.plain_result("暂时读取不到群成员，请稍后再试")
        except Exception:
            logger.exception("[今日老婆] 指令执行出错")
            return event.plain_result("出了点问题，请稍后再试")

    async def _reply(self, event: AstrMessageEvent, outcome: Outcome) -> MessageEventResult:
        """结果已经保存，头像和图片出问题都不能影响回复。"""
        partner = outcome.pair.partner(outcome.viewer).id
        wanted = (outcome.viewer, partner) if self.settings.use_card else (partner,)
        avatars = await self.avatars.fetch(*wanted) if self.settings.show_avatar else {}
        if self.settings.use_card:
            try:
                image = await asyncio.to_thread(card_renderer.outcome_card, outcome, self.settings, avatars)
                return event.chain_result([Comp.Image.fromBytes(image)])
            except Exception:
                logger.exception("[今日老婆] 卡片生成失败，改发文字")
        chain: list[Any] = [Comp.Plain(card_renderer.outcome_text(outcome, self.settings))]
        if partner in avatars:
            chain.append(Comp.Image.fromBytes(avatars[partner]))
        return event.chain_result(chain)

    async def _remember_group(self, event: AstrMessageEvent, group_id: str) -> None:
        """记下群名，管理页面上好认。"""
        name = clean_name(getattr(getattr(event.message_obj, "group", None), "group_name", ""), "")
        if name:
            await asyncio.to_thread(self.storage.name_group, group_id, name)

    def _prefix(self, event: AstrMessageEvent) -> str:
        prefixes = self.context.get_config(event.unified_msg_origin).get("wake_prefix") or []
        return str(prefixes[0]) if prefixes else ""

    # ---------- 管理页面 ----------

    def _web_handler(self, method: str, name: str) -> Callable[[], Awaitable[Any]]:
        async def handle() -> Any:
            try:
                data = request.query if method == "GET" else await request.json(default={})
                return json_response(await getattr(self.web, name)(data if hasattr(data, "get") else {}))
            except WebError as exc:
                return error_response(str(exc), status_code=400)
            except StorageClosed as exc:
                return error_response(str(exc), status_code=503)
            except Exception:
                logger.exception("[今日老婆] 管理页面接口出错")
                return error_response("处理失败，请查看 AstrBot 日志", status_code=500)

        return handle

    def _forget_blacklist(self, group_id: str, user_id: str) -> None:
        """在页面上移除写在插件配置里的黑名单，配置页同步更新。"""
        entry = (group_id, user_id)
        privacy = self.config["privacy"]
        privacy["blacklist"] = [item for item in privacy["blacklist"] if parse_entry(item) != entry]
        self.config.save_config()
        self.settings = self.service.settings = Settings.read(self.config)


def _target(event: AstrMessageEvent, text: str) -> str:
    """先看 @ 了谁，没有 @ 才看写的 QQ 号。@ 机器人自己通常只是为了唤醒，不算目标。"""
    self_id = str(event.get_self_id())
    for part in event.get_messages():
        if isinstance(part, Comp.At) and str(part.qq) not in (self_id, "all", ""):
            return str(part.qq)
    text = text.strip()
    return text if text.isascii() and text.isdigit() and 5 <= len(text) <= 12 else ""


def _zone(context: Context) -> ZoneInfo | None:
    """按 AstrBot 设置的时区算自然日，没设置或写错时用服务器时区。"""
    name = context.get_config().get("timezone")
    try:
        return ZoneInfo(name) if name else None
    except (KeyError, ValueError, OSError):
        logger.warning(f"[今日老婆] 时区 {name!r} 无效，改用服务器时区")
        return None
