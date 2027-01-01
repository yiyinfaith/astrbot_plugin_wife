"""抽取、查询、许愿、强娶、锁定、分手和跨天。"""

import asyncio

import pytest
from conftest import BOT, GROUP, ME, Bot, Player, pair

A, B, C, D = "10000002", "10000003", "10000004", "10000005"


async def couple(plugin, one, other):
    """让两个人直接成为一对。"""
    reply = await Player(plugin, Bot([one, other]))("wish", other, user=one)
    assert "许愿成功" in reply, reply


async def test_draw_pairs_both_sides_and_is_idempotent(plugin):
    bot = Bot([ME, A, BOT, "2854196310"])
    play = Player(plugin, bot)
    assert "配对成功" in await play("draw")
    assert pair(plugin, ME) == pair(plugin, A)
    assert pair(plugin, ME).partner(ME).id == A
    calls = len(bot.calls)
    for user in (ME, A):
        assert "今日伴侣" in await play("draw", user=user)
    assert len(bot.calls) == calls  # 已经配对时不再读群成员
    assert plugin.storage.overview(plugin.service.today()[0], 0)["pairs"] == 1


async def test_member_list_is_read_through_native_api(plugin):
    bot = Bot([ME, A])
    await Player(plugin, bot)("draw")
    assert bot.calls == [("get_group_member_list", {"group_id": int(GROUP), "self_id": int(BOT)})]


async def test_never_draws_self_bots_or_system_accounts(plugin):
    bot = Bot([ME, BOT, "2854196310", "2854198713", "3889001741"])
    bot.members.append({"user_id": 10000009, "nickname": "机器人", "is_robot": True})
    assert "没有合适的人选" in await Player(plugin, bot)("draw")
    assert pair(plugin, ME) is None


async def test_draw_reaches_every_candidate(plugin):
    seen = []
    plugin.service.choose = lambda members: seen.extend(members) or members[0]
    await couple(plugin, C, D)
    await Player(plugin, Bot([ME, A, B, C, D, BOT]))("draw")
    assert {m.id for m in seen} == {A, B}


async def test_groups_are_independent(plugin):
    play = Player(plugin, Bot([ME, A]))
    await play("draw")
    assert "还没有伴侣" in await play("query", group="555666777")
    assert "配对成功" in await play("draw", group="555666777")


async def test_concurrent_draws_never_share_a_partner(plugin):
    users = [str(20000000 + i) for i in range(21)]
    play = Player(plugin, Bot(users))
    await asyncio.gather(*(play("draw", user=user) for user in users))
    day = plugin.service.today()[0]
    rows, total = plugin.storage.search_pairs(day, GROUP, "", 1, 100)
    people = [member.id for found, _ in rows for member in (found.a, found.b)]
    assert total == 10 and len(people) == len(set(people)) == 20


async def test_drawn_while_waiting_for_members(plugin):
    """读名单期间自己被别人许愿走了，不能再多出一个伴侣。"""
    bot = Bot([ME, A, B])
    members = bot.members

    def slow(**params):
        pair_maker = plugin.service
        from wife_under_test.storage import Member

        pair_maker._wish(GROUP, Member(B, "乙"), Member(ME, "我"))
        return members

    bot.answers["get_group_member_list"] = slow
    assert "今日伴侣" in await Player(plugin, bot)("draw")
    assert pair(plugin, ME).partner(ME).id == B
    assert pair(plugin, A) is None


@pytest.mark.parametrize("kind,label", [("draw", "普通配对"), ("wish", "许愿"), ("rob", "强娶")])
async def test_query_shows_how_they_met_and_lock(plugin, kind, label):
    play = Player(plugin, Bot([ME, A, B]))
    if kind == "rob":
        await couple(plugin, A, B)
    if kind == "draw":
        plugin.service.choose = lambda members: members[0]
        await play("draw")
    else:
        await play(kind, A)
    assert f"状态：{label}" in await play("query")
    await play("lock")
    for user in (ME, A):
        assert f"状态：{label}，已锁定" in await play("query", user=user)


async def test_couples_lists_only_this_group_today(plugin, clock):
    """谁都能看，不用自己有伴侣；只列本群今天还在一起的。"""
    play = Player(plugin, Bot([ME, A, B, C, D]))
    assert "今天还没有人配对" in await play("couples")
    await couple(plugin, A, B)
    clock.skip(seconds=1)
    await play("wish", D, user=C)
    await play("lock", user=C)
    await play("wish", A, group="555666777")
    lines = (await play("couples")).split("\n")
    assert lines == [
        "今日 CP：共 2 对",
        f"1. 昵称{A} ♥ 昵称{B}（许愿）",
        f"2. 昵称{C} ♥ 昵称{D}（许愿，已锁定）",
    ]
    await play("breakup", user=B)
    assert "共 1 对" in await play("couples")
    clock.skip(days=1)
    assert "今天还没有人配对" in await play("couples")
    assert "请在群里使用" in await play("couples", group="")


# ---------- 许愿 ----------


async def test_wish_by_at_and_by_number(plugin):
    play = Player(plugin, Bot([ME, A, B, C]))
    assert "许愿成功" in await play("wish", "@昵称(1)", at=[BOT, A])
    assert "许愿成功" in await play("wish", C, user=B)


@pytest.mark.parametrize("text", ["", "你好", "12", "１２３４５６", "1234567890123"])
async def test_wish_and_rob_need_a_target(plugin, text):
    play = Player(plugin, Bot([ME, A]))
    assert "请写明要许愿谁：/许愿 @群友" in await play("wish", text)
    assert "请写明要强娶谁" in await play("rob", text, at=[BOT, "all"])


async def test_wish_limits(plugin):
    play = Player(plugin, Bot([ME, A, B]))
    assert "不能许愿自己" in await play("wish", ME)
    assert "系统账号" in await play("wish", "2854196310")
    assert "找不到" in await play("wish", BOT)
    assert "找不到" in await play("wish", "77777777")
    await couple(plugin, A, B)
    assert "已经有伴侣了，可以试试「强娶」" in await play("wish", A)
    day = plugin.service.today()[0]
    assert plugin.storage.used(GROUP, ME, day, "wish") == 0  # 失败的许愿不算次数
    assert pair(plugin, A).partner(A).id == B


async def test_wish_daily_quota(make):
    plugin = await make(pairing={"cooling_hours": 0})
    play = Player(plugin, Bot([ME, A, B]))
    assert "今天还能许愿 0 次" in await play("wish", A)
    assert "先发「我要分手」" in await play("wish", B)
    await play("breakup")
    assert "许愿次数用完了，每天 1 次" in await play("wish", B)


# ---------- 强娶 ----------


async def test_rob_takes_partner_and_frees_the_other(plugin):
    await couple(plugin, A, B)
    play = Player(plugin, Bot([ME, A, B]))
    reply = await play("rob", A)
    assert "强娶成功" in reply and "昵称10000003" in reply and "今天还能强娶 1 次" in reply
    assert pair(plugin, ME).partner(ME).id == A
    assert pair(plugin, B) is None
    assert "还没有伴侣" in await play("query", user=B)


async def test_failed_robs_count(plugin, clock):
    play = Player(plugin, Bot([ME, A, B]))
    reply = await play("rob", A)
    assert "强娶失败" in reply and "用「许愿」就可以" in reply and "今天还能强娶 1 次" in reply
    await couple(plugin, A, B)
    await play("lock", user=B)
    assert "30 秒后再试" in await play("rob", A)  # 冷却期间不扣次数
    clock.skip(seconds=30)
    assert "已经锁定" in await play("rob", A)
    assert pair(plugin, A).partner(A).id == B
    clock.skip(seconds=30)
    assert "强娶次数用完了，每天 2 次" in await play("rob", A)


async def test_rob_mistakes_do_not_count(plugin):
    play = Player(plugin, Bot([ME, A, B]))
    await play("rob", ME)
    await play("rob", "77777777")
    await play("rob", "")
    await play("wish", A)
    assert "先发「我要分手」才能强娶" in await play("rob", B)
    assert plugin.storage.used(GROUP, ME, plugin.service.today()[0], "rob") == 0


async def test_zero_means_unlimited(make):
    plugin = await make(
        interaction={"daily_wishes": 0, "daily_robs": 0, "daily_locks": 0, "rob_cooldown_seconds": 0},
        pairing={"max_daily_breakups": 0, "cooling_hours": 0},
    )
    play = Player(plugin, Bot([ME, A]))
    for _ in range(6):
        assert "许愿不限次数" in await play("wish", A)
        assert "锁定成功" in await play("lock")
        assert "可以重新寻找伴侣了" in await play("breakup")
    for _ in range(4):
        assert "强娶不限次数" in await play("rob", A)


# ---------- 锁定 ----------


async def test_lock_by_either_side(plugin):
    play = Player(plugin, Bot([ME, A, B]))
    assert "还没有伴侣" in await play("lock")
    await couple(plugin, ME, A)
    assert "锁定成功" in await play("lock", user=A)
    assert "已经锁定了" in await play("lock")
    assert plugin.storage.used(GROUP, ME, plugin.service.today()[0], "lock") == 0
    assert "已经分手" in await play("breakup")  # 锁定只防别人，不妨碍自己分手


async def test_lock_daily_quota(make):
    plugin = await make(pairing={"cooling_hours": 0}, interaction={"daily_wishes": 0})
    play = Player(plugin, Bot([ME, A]))
    await play("wish", A)
    await play("lock")
    await play("breakup")
    await play("wish", A)
    assert "锁定次数用完了" in await play("lock")


# ---------- 分手与冷静期 ----------


async def test_breakup_starts_cooling_for_both(plugin, clock):
    play = Player(plugin, Bot([ME, A]))
    assert "还没有伴侣" in await play("breakup")
    await couple(plugin, ME, A)
    assert "48 小时内不会再配到一起" in await play("breakup")
    assert pair(plugin, A) is None
    for user, other in ((ME, A), (A, ME)):
        assert "没有合适的人选" in await play("draw", user=user)
        assert "冷静期，还剩 48 小时" in await play("rob", other, user=user)
    assert "冷静期" in await play("wish", ME, user=A)
    clock.skip(hours=48)
    assert "许愿成功" in await play("wish", ME, user=A)


async def test_breakup_over_limit_blocks_temporarily(make, clock):
    plugin = await make(pairing={"max_daily_breakups": 2, "breakup_block_hours": 5, "cooling_hours": 0})
    play = Player(plugin, Bot([ME, A]))
    for _ in range(2):
        await play("draw")
        assert "已经分手" in await play("breakup")
    await play("draw")
    reply = await play("breakup")
    assert "已经分手 2 次" in reply and "5 小时内不能使用" in reply
    assert pair(plugin, ME)  # 没分成
    for command in ("breakup", "lock"):
        assert "分手次数超限，5 小时后" in await play(command)
    assert "今日伴侣" in await play("query")
    plugin.storage.reset(["pairs"], GROUP, plugin.service.today()[0])
    for command in ("draw", "wish", "rob"):
        assert "分手次数超限" in await play(command, A)
    assert "配对成功" in await play("draw", user=A)  # 别人不受影响，还能抽到 TA
    clock.skip(hours=5)
    assert "分手次数超限" not in await play("draw")


async def test_zero_block_hours_only_refuses(make):
    plugin = await make(pairing={"max_daily_breakups": 1, "breakup_block_hours": 0, "cooling_hours": 0})
    play = Player(plugin, Bot([ME, A]))
    await play("draw")
    await play("breakup")
    await play("draw")
    assert await play("breakup") == "今天已经分手 1 次，不能再分了"
    assert "锁定成功" in await play("lock")


# ---------- 跨天 ----------


async def test_everything_restarts_at_midnight(make, clock):
    plugin = await make(pairing={"max_daily_breakups": 1, "cooling_hours": 0, "breakup_block_hours": 0})
    play = Player(plugin, Bot([ME, A]))
    await play("wish", A)
    await play("lock")
    await play("breakup")
    await play("draw")
    clock.skip(hours=11, minutes=59, seconds=59)
    assert "今日伴侣" in await play("query")
    clock.skip(seconds=1)
    assert plugin.service.today()[0] == "2027-01-02"
    assert "还没有伴侣" in await play("query")
    assert "许愿成功" in await play("wish", A)
    assert "锁定成功" in await play("lock")
    assert "已经分手" in await play("breakup")
    assert plugin.storage.days() == ["2027-01-01"]  # 昨天的配对留作记录


async def test_rob_cooldown_spans_midnight(plugin, clock):
    play = Player(plugin, Bot([ME, A]))
    clock.skip(hours=11, minutes=59, seconds=50)
    await play("rob", A)
    clock.skip(seconds=15)
    assert "15 秒后再试" in await play("rob", A)


async def test_expired_rows_are_cleaned_lazily(plugin, clock):
    play = Player(plugin, Bot([ME, A]))
    await play("wish", A)
    await play("breakup")
    clock.skip(days=3)
    await play("query")
    count = lambda table: plugin.storage._value(f"SELECT COUNT(*) FROM {table}")
    assert count("cooling") == count("usage") == 0
    assert count("breakups") == 1


# ---------- 黑名单 ----------


async def test_blacklist_from_config_and_panel(make):
    plugin = await make(privacy={"blacklist": [A, f"{GROUP}:{B}", "写错了", f"1:{C}"]})
    plugin.storage.add_blacklist(GROUP, D, 0)
    everyone = Bot([ME, A, B, C, D])
    play = Player(plugin, everyone)
    for user in (A, B, D):
        assert "不参与今日老婆" in await play("wish", user)
        assert "你在黑名单里" in await play("draw", user=user)
    await play("draw")
    assert pair(plugin, ME).partner(ME).id == C
    assert "许愿成功" in await play("wish", D, user=B, group="555666777")


async def test_blacklisted_person_can_still_leave(plugin):
    await couple(plugin, ME, A)
    plugin.storage.add_blacklist("", ME, 0)
    assert "已经分手" in await Player(plugin, Bot([ME, A]))("breakup")
