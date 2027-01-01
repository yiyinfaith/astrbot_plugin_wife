"""玩法规则：抽取、查询、分手、许愿、强娶和锁定。

读群成员要等网络，期间别人可能已经配对，所以每次真正写入前都会在同一个事务里重新检查一遍。
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo

from .config import EVERY_GROUP, Settings
from .platforms import KEEP_DAYS, ChatRoster
from .roster import Refused, Roster
from .storage import Member, Pair, Storage

KINDS = {"draw": "普通配对", "wish": "许愿", "rob": "强娶"}
People = Roster | ChatRoster
PAIRED = "你今天已经有伴侣了，先发「我要分手」才能{action}"


@dataclass(frozen=True)
class Outcome:
    title: str
    pair: Pair
    viewer: str  # 谁发的指令，卡片左边放 TA
    note: str = ""


@dataclass(frozen=True)
class Couples:
    """一个群今天的全部配对，按配对的先后排列。"""

    group_id: str
    group_name: str
    day: str
    pairs: list[Pair]


class WifeService:
    def __init__(self, storage: Storage, settings: Settings, zone: tzinfo | None = None) -> None:
        self.storage = storage
        self.settings = settings
        self._zone = zone
        self._cleaned = ""
        self.clock: Callable[[], datetime] = lambda: datetime.now(self._zone).astimezone(self._zone)
        self.choose: Callable[[list[Member]], Member] = random.SystemRandom().choice

    def today(self) -> tuple[str, int]:
        now = self.clock()
        return now.strftime("%Y-%m-%d"), int(now.timestamp())

    def tidy(self) -> None:
        """每天第一次有人用时清理一次过期数据，不需要后台定时任务。"""
        day, now = self.today()
        if day != self._cleaned:
            yesterday, month_ago = (
                (self.clock() - timedelta(days=days)).strftime("%Y-%m-%d") for days in (1, KEEP_DAYS)
            )
            self.storage.clean(now, yesterday, month_ago)
            self._cleaned = day

    def excluded(self, group_id: str) -> set[str]:
        """不参与配对的人：面板和配置页的黑名单合在一起。"""
        fixed = {user for group, user in self.settings.blacklist if group in (EVERY_GROUP, group_id)}
        return fixed | self.storage.blacklisted(group_id)

    # ---------- 指令 ----------

    async def draw(self, group_id: str, me: Member, roster: People) -> Outcome:
        existing = await asyncio.to_thread(self._before_draw, group_id, me)
        if existing:
            return existing
        members = await roster.members()
        return await asyncio.to_thread(self._draw, group_id, me, members, roster.hint)

    async def query(self, group_id: str, me: Member) -> Outcome:
        return await asyncio.to_thread(self._query, group_id, me)

    async def couples(self, group_id: str, group_name: str) -> Couples:
        return await asyncio.to_thread(self._couples, group_id, group_name)

    async def breakup(self, group_id: str, me: Member) -> Outcome:
        return await asyncio.to_thread(self._breakup, group_id, me)

    async def wish(self, group_id: str, me: Member, target_id: str, roster: People) -> Outcome:
        self._check_target(me, target_id, "许愿", roster)
        await asyncio.to_thread(self._check_wish, group_id, me)
        target = await self._find(me, target_id, "许愿", roster)
        return await asyncio.to_thread(self._wish, group_id, me, target)

    async def rob(self, group_id: str, me: Member, target_id: str, roster: People) -> Outcome:
        self._check_target(me, target_id, "强娶", roster)
        await asyncio.to_thread(self._check_rob, group_id, me)
        target = await self._find(me, target_id, "强娶", roster)
        result = await asyncio.to_thread(self._rob, group_id, me, target)
        if isinstance(result, str):  # 失败也算一次，次数已经记下了
            raise Refused(result)
        return result

    async def lock(self, group_id: str, me: Member) -> Outcome:
        return await asyncio.to_thread(self._lock, group_id, me)

    # ---------- 抽取与查询 ----------

    def _before_draw(self, group_id: str, me: Member) -> Outcome | None:
        self.tidy()
        return self._before_draw_again(group_id, me)

    def _draw(self, group_id: str, me: Member, members: list[Member], hint: str) -> Outcome:
        with self.storage.transaction():
            existing = self._before_draw_again(group_id, me)
            if existing:
                return existing
            day, now = self.today()
            unavailable = (
                {me.id}
                | self.storage.paired_users(group_id, day)
                | self.storage.cooling_with(group_id, me.id, now)
                | self.excluded(group_id)
            )
            candidates = [member for member in members if member.id not in unavailable]
            if not candidates:
                raise Refused("群里暂时没有合适的人选，大家都配对了或者还在冷静期" + hint)
            pair = Pair(group_id, day, me, self.choose(candidates), "draw", False, now)
            self.storage.add_pair(pair)
        return Outcome("配对成功", pair, me.id, "今天就是 TA 了，好好对待 TA")

    def _before_draw_again(self, group_id: str, me: Member) -> Outcome | None:
        """等群成员名单时，可能刚好被别人抽走，也可能刚被拉进黑名单。"""
        pair = self.storage.pair_of(group_id, self.today()[0], me.id)
        if pair:
            return Outcome("今日伴侣", pair, me.id, "今天已经配对过了，好好对待 TA")
        self._check_allowed(group_id, me)
        return None

    def _query(self, group_id: str, me: Member) -> Outcome:
        self.tidy()
        pair = self._own_pair(group_id, me)
        return Outcome("今日伴侣", pair, me.id, "已锁定，今天不会被强娶" if pair.locked else "还没锁定，当心被人强娶")

    def _couples(self, group_id: str, group_name: str) -> Couples:
        self.tidy()
        day = self.today()[0]
        pairs = self.storage.pairs_in(group_id, day)
        if not pairs:
            raise Refused("群里今天还没有人配对，发送「今日老婆」抽一位吧")
        return Couples(group_id, group_name, day, pairs)

    # ---------- 分手 ----------

    def _breakup(self, group_id: str, me: Member) -> Outcome:
        self.tidy()
        rules = self.settings
        refusal = ""
        with self.storage.transaction():
            pair = self._own_pair(group_id, me)
            self._check_allowed(group_id, me, blacklist=False)
            day, now = self.today()
            count = self.storage.breakup_count(group_id, me.id, day)
            if rules.max_daily_breakups and count >= rules.max_daily_breakups:
                refusal = f"今天已经分手 {count} 次，不能再分了"
                if rules.breakup_block_hours:
                    self.storage.add_block(group_id, me.id, now + rules.breakup_block_hours * 3600)
                    refusal += f"\n接下来 {rules.breakup_block_hours} 小时内不能使用配对玩法"
            else:
                self.storage.remove_pair(pair.id)
                self.storage.add_breakups(group_id, me.id, day)
                if rules.cooling_hours:
                    partner = pair.partner(me.id).id
                    self.storage.add_cooling(group_id, me.id, partner, now + rules.cooling_hours * 3600)
        if refusal:  # 在事务外面抛出，屏蔽记录才会保存下来
            raise Refused(refusal)
        note = f"{rules.cooling_hours} 小时内不会再配到一起" if rules.cooling_hours else "可以重新寻找伴侣了"
        return Outcome("已经分手", pair, me.id, note)

    # ---------- 许愿 ----------

    def _check_wish(self, group_id: str, me: Member) -> None:
        self.tidy()
        self._check_wish_again(group_id, me)

    def _wish(self, group_id: str, me: Member, target: Member) -> Outcome:
        with self.storage.transaction():
            self._check_wish_again(group_id, me)
            day, now = self.today()
            if problem := self._unreachable(group_id, me, target, now):
                raise Refused(f"许愿失败，{problem}")
            if self.storage.pair_of(group_id, day, target.id):
                raise Refused(f"许愿失败，{self.short(target.name)} 今天已经有伴侣了，可以试试「强娶」")
            pair = Pair(group_id, day, me, target, "wish", False, now)
            self.storage.add_pair(pair)
            self.storage.use(group_id, me.id, day, "wish", now)
            note = self._left(group_id, me, "wish", self.settings.daily_wishes, "许愿")
        return Outcome("许愿成功", pair, me.id, note)

    def _check_wish_again(self, group_id: str, me: Member) -> None:
        self._check_single(group_id, me, "许愿")
        self._check_left(group_id, me, "wish", self.settings.daily_wishes, "许愿")

    # ---------- 强娶 ----------

    def _check_rob(self, group_id: str, me: Member) -> None:
        self.tidy()
        self._check_rob_again(group_id, me)

    def _check_rob_again(self, group_id: str, me: Member) -> None:
        self._check_single(group_id, me, "强娶")
        self._check_left(group_id, me, "rob", self.settings.daily_robs, "强娶")
        wait = self.storage.last_used(group_id, me.id, "rob") + self.settings.rob_cooldown_seconds - self.today()[1]
        if wait > 0:
            raise Refused(f"刚刚才强娶过，{span(wait)}后再试")

    def _rob(self, group_id: str, me: Member, target: Member) -> Outcome | str:
        """返回文字表示失败。走到这里就算出手了，成功与否都扣一次。"""
        with self.storage.transaction():
            self._check_rob_again(group_id, me)
            day, now = self.today()
            self.storage.use(group_id, me.id, day, "rob", now)
            left = self._left(group_id, me, "rob", self.settings.daily_robs, "强娶")
            problem = self._unreachable(group_id, me, target, now)
            old = self.storage.pair_of(group_id, day, target.id)
            if not problem and old is None:
                problem = f"{self.short(target.name)} 今天还没有伴侣，用「许愿」就可以"
            if not problem and old and old.locked:
                problem = f"{self.short(target.name)} 和伴侣已经锁定了"
            if problem or old is None:
                return f"强娶失败，{problem}\n{left}"
            self.storage.remove_pair(old.id)
            pair = Pair(group_id, day, me, target, "rob", False, now)
            self.storage.add_pair(pair)
        return Outcome("强娶成功", pair, me.id, f"从 {self.short(old.partner(target.id).name)} 手里抢来的，{left}")

    # ---------- 锁定 ----------

    def _lock(self, group_id: str, me: Member) -> Outcome:
        self.tidy()
        with self.storage.transaction():
            pair = self._own_pair(group_id, me)
            self._check_allowed(group_id, me, blacklist=False)
            if pair.locked:
                raise Refused("你们已经锁定了，今天不会被强娶")
            self._check_left(group_id, me, "lock", self.settings.daily_locks, "锁定")
            day, now = self.today()
            self.storage.lock_pair(pair.id)
            self.storage.use(group_id, me.id, day, "lock", now)
            locked = self._own_pair(group_id, me)
        return Outcome("锁定成功", locked, me.id, "今天不会被别人强娶了")

    # ---------- 共用的检查 ----------

    def short(self, name: str) -> str:
        limit = self.settings.name_max_length
        return name if len(name) <= limit else name[:limit] + "…"

    def _own_pair(self, group_id: str, me: Member) -> Pair:
        pair = self.storage.pair_of(group_id, self.today()[0], me.id)
        if pair is None:
            raise Refused("你今天还没有伴侣，发送「今日老婆」抽一位吧")
        return pair

    def _check_allowed(self, group_id: str, me: Member, *, blacklist: bool = True) -> None:
        """blacklist=False 用于处理已有的关系：刚被拉黑的人也能分手和锁定。"""
        if blacklist and me.id in self.excluded(group_id):
            raise Refused("你在黑名单里，不参与今日老婆")
        now = self.today()[1]
        if until := self.storage.blocked_until(group_id, me.id, now):
            raise Refused(f"分手次数超限，{span(until - now)}后才能使用配对玩法")

    def _check_single(self, group_id: str, me: Member, action: str) -> None:
        self._check_allowed(group_id, me)
        if self.storage.pair_of(group_id, self.today()[0], me.id):
            raise Refused(PAIRED.format(action=action))

    def _check_left(self, group_id: str, me: Member, action: str, limit: int, label: str) -> None:
        if limit and self.storage.used(group_id, me.id, self.today()[0], action) >= limit:
            raise Refused(f"今天的{label}次数用完了，每天 {limit} 次")

    def _left(self, group_id: str, me: Member, action: str, limit: int, label: str) -> str:
        if not limit:
            return f"{label}不限次数"
        left = limit - self.storage.used(group_id, me.id, self.today()[0], action)
        return f"今天还能{label} {max(0, left)} 次"

    def _unreachable(self, group_id: str, me: Member, target: Member, now: int) -> str:
        if target.id in self.excluded(group_id):
            return f"{self.short(target.name)} 不参与今日老婆"
        if until := self.storage.cooling_until(group_id, me.id, target.id, now):
            return f"你和 {self.short(target.name)} 还在冷静期，还剩 {span(until - now)}"
        return ""

    @staticmethod
    def _check_target(me: Member, target_id: str, action: str, roster: People) -> None:
        if target_id == me.id:
            raise Refused(f"不能{action}自己")
        if roster.is_system(target_id):
            raise Refused(f"不能{action}系统账号")

    @staticmethod
    async def _find(me: Member, target_id: str, action: str, roster: People) -> Member:
        target = await roster.member(target_id)
        if target is None:
            who = f" {target_id}" if target_id.isdigit() else "这位群友"  # 别人写的文字不原样发回群里
            raise Refused(f"群里找不到{who}，或者 TA 是机器人{roster.hint}")
        if target.id == me.id:  # 写的是自己的用户名或昵称
            raise Refused(f"不能{action}自己")
        return target


def span(seconds: int) -> str:
    """剩余时间，往上取整，不会出现「还剩 0 分钟」。"""
    if seconds < 60:
        return f"{max(1, seconds)} 秒"
    minutes = -(-seconds // 60)
    if minutes < 60:
        return f"{minutes} 分钟"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} 小时 {minutes} 分钟" if minutes else f"{hours} 小时"
