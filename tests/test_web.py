"""管理页面的接口：真实路由处理函数，只替换请求对象。"""

import json
import types

import pytest
from conftest import GROUP, ME, Bot, Player, main, pair

A, B, C = "10000002", "10000003", "10000004"
OTHER = "555666777"


@pytest.fixture
def call(plugin, monkeypatch):
    return caller(plugin, monkeypatch)


def caller(plugin, monkeypatch):
    routes = {}
    for args in plugin.context.register_web_api.call_args_list:
        path, handler, methods, _ = args.args
        routes[path.removeprefix("/astrbot_plugin_wife/")] = (handler, methods[0])

    async def run(path, data=None):
        handler, method = routes[path]

        async def body(default=None):
            return data

        monkeypatch.setattr(main, "request", types.SimpleNamespace(query=data or {}, json=body))
        response = await handler()
        payload = json.loads(response.body)
        status = getattr(response, "status_code", 200)
        return status, payload.get("data", payload) if status == 200 else payload, method

    run.routes = routes
    return run


async def good(call, path, data=None):
    status, payload, _ = await call(path, data)
    assert status == 200, payload
    return payload


async def bad(call, path, data=None):
    status, payload, _ = await call(path, data)
    assert status == 400
    return json.dumps(payload, ensure_ascii=False)


async def test_routes(call):
    assert {path: method for path, (_, method) in call.routes.items()} == {
        "overview": "GET", "pairs": "GET", "blacklist": "GET",
        "blacklist/add": "POST", "blacklist/remove": "POST", "reset": "POST",
    }  # fmt: skip


async def test_overview_and_pairs(plugin, call, clock):
    play = Player(plugin, Bot([ME, A, B, C]))
    await play("wish", A)
    await play("lock")
    clock.skip(days=1)
    await play("wish", A)
    await play("rob", A, user=B)
    await play("wish", A, user=C, group=OTHER)
    data = await good(call, "overview")
    assert data["today"] == "2027-01-02"
    stats = data["stats"]
    assert (stats["pairs"], stats["groups"], stats["wishes"], stats["robs"], stats["all_pairs"]) == (2, 2, 1, 1, 3)
    assert {group["id"]: (group["name"], group["today"], group["total"]) for group in data["groups"]} == {
        GROUP: ("测试群", 1, 2), OTHER: ("测试群", 1, 1),
    }  # fmt: skip

    data = await good(call, "pairs")
    assert data["total"] == 2 and data["days"] == ["2027-01-02", "2027-01-01"]
    data = await good(call, "pairs", {"group": GROUP, "day": "2027-01-01"})
    [row] = data["items"]
    assert row["a"] == {"id": ME, "name": f"昵称{ME}"} and row["kind"] == "wish" and row["locked"]
    assert (await good(call, "pairs", {"q": C}))["total"] == 1
    assert (await good(call, "pairs", {"q": "%"}))["total"] == 0


async def test_pairs_paging(plugin, call):
    users = [str(20000000 + i) for i in range(50)]
    play = Player(plugin, Bot(users))
    for user in users:
        await play("draw", user=user)
    first, last = await good(call, "pairs", {"page": "1"}), await good(call, "pairs", {"page": "99"})
    assert (len(first["items"]), first["pages"], last["page"], len(last["items"])) == (20, 2, 2, 5)
    assert (await good(call, "pairs", {"page": "abc"}))["page"] == 1


async def test_blacklist_add_and_remove(plugin, call):
    await good(call, "blacklist/add", {"user": A})
    await good(call, "blacklist/add", {"user": B, "group": GROUP})
    assert "已经在名单里" in await bad(call, "blacklist/add", {"user": A, "group": ""})
    for body in ({}, {"user": "a b"}, {"user": "x" * 201}, {"user": A, "group": "x"}, {"user": A, "group": "x:"}, None, [1]):
        await bad(call, "blacklist/add", body)
    items = (await good(call, "blacklist"))["items"]
    assert {(item["group"], item["user"], item["source"]) for item in items} == {("", A, "panel"), (GROUP, B, "panel")}
    assert plugin.service.excluded(OTHER) == {A} and plugin.service.excluded(GROUP) == {A, B}
    await good(call, "blacklist/add", {"user": "ou_x", "group": "lark：oc_1"})
    await good(call, "blacklist/remove", {"user": "ou_x", "group": "lark:oc_1"})
    await good(call, "blacklist/remove", {"user": A})
    assert "可能已经移除" in await bad(call, "blacklist/remove", {"user": A})


async def test_config_blacklist_can_be_removed_from_panel(make, monkeypatch):
    plugin = await make(privacy={"blacklist": [A, f"{GROUP}：{B}", "看不懂 的内容"]})
    call = caller(plugin, monkeypatch)
    assert {item["source"] for item in (await good(call, "blacklist"))["items"]} == {"config"}
    assert "已经在名单里" in await bad(call, "blacklist/add", {"user": A})
    await good(call, "blacklist/remove", {"user": B, "group": GROUP})
    assert plugin.config["privacy"]["blacklist"] == [A, "看不懂 的内容"] and plugin.config.saved == 1
    assert plugin.service.excluded(GROUP) == {A}


async def test_reset_one_group(plugin, call, clock):
    play = Player(plugin, Bot([ME, A]))
    for group in (GROUP, OTHER):
        await play("wish", A, group=group)
        await play("breakup", group=group)
        await play("draw", user=B, group=group)
    await good(call, "reset", {"scopes": ["pairs", "cooling", "breakups", "usage"], "group": GROUP})
    day, now = plugin.service.today()
    assert pair(plugin, B) is None and pair(plugin, B, OTHER)
    assert plugin.storage.cooling_until(GROUP, ME, A, now) is None and plugin.storage.cooling_until(OTHER, ME, A, now)
    assert (plugin.storage.breakup_count(GROUP, ME, day), plugin.storage.breakup_count(OTHER, ME, day)) == (0, 1)
    assert "许愿成功" in await play("wish", A)


async def test_reset_everything_and_history(plugin, call, clock):
    play = Player(plugin, Bot([ME, A]))
    await play("draw")
    clock.skip(days=1)
    await play("draw")
    assert (await good(call, "reset", {"scopes": ["history"], "all": True}))["removed"] == 1
    assert pair(plugin, ME)
    assert (await good(call, "reset", {"scopes": ["pairs"], "all": True}))["removed"] == 1
    assert plugin.storage.days() == []


async def test_reset_needs_explicit_range(plugin, call):
    await Player(plugin, Bot([ME, A]))("draw")
    for body in ({}, {"scopes": []}, {"scopes": ["pairs"]}, {"scopes": ["users"], "all": True}, {"scopes": "pairs", "all": True},
                 {"scopes": [["pairs"]], "all": True}, {"scopes": ["pairs"], "group": "", "all": "true"}):  # fmt: skip
        await bad(call, "reset", body)
    assert pair(plugin, ME)


async def test_errors_do_not_leak(plugin, call, monkeypatch):
    monkeypatch.setattr(plugin.storage, "overview", lambda *args: 1 / 0)
    status, payload, _ = await call("overview")
    assert status == 500 and "division" not in json.dumps(payload)
    await plugin.terminate()
    assert (await call("pairs"))[0] == 503
