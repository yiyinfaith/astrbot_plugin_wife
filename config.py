"""插件配置：把配置页保存的内容整理成类型可靠的只读对象。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

EVERY_GROUP = ""  # 黑名单对所有群生效时的群号


@dataclass(frozen=True)
class Settings:
    # 配对与分手规则
    max_daily_breakups: int = 3
    breakup_block_hours: int = 24
    cooling_hours: int = 48
    # 互动次数
    daily_wishes: int = 1
    daily_robs: int = 2
    daily_locks: int = 1
    rob_cooldown_seconds: int = 30
    # 卡片与显示
    use_card: bool = True
    show_avatar: bool = True
    name_max_length: int = 10
    # 隐私屏蔽：{(群号, 用户 ID)}，群号为空表示所有群
    blacklist: frozenset[tuple[str, str]] = frozenset()

    @classmethod
    def read(cls, config: Mapping[str, Any]) -> Settings:
        """没填、填错类型或填负数时用默认值，不让一处手误弄坏整个插件。"""
        values: dict[str, Any] = {}
        for group, names in GROUPS.items():
            section = config.get(group)
            if not isinstance(section, Mapping):
                continue
            for name in names:
                if name == "blacklist":
                    entries = section.get(name)
                    parsed = map(parse_entry, entries if isinstance(entries, list) else [])
                    values[name] = frozenset(entry for entry in parsed if entry)
                    continue
                default = getattr(cls, name)
                value = section.get(name, default)
                if isinstance(default, bool):
                    values[name] = value if isinstance(value, bool) else default
                else:
                    values[name] = _count(value, default)
        values["name_max_length"] = max(1, values.get("name_max_length", cls.name_max_length))
        return cls(**values)


# 配置页的分组和其中的配置项，要和 _conf_schema.json 一致（有测试核对）
GROUPS: dict[str, tuple[str, ...]] = {
    "pairing": ("max_daily_breakups", "breakup_block_hours", "cooling_hours"),
    "interaction": ("daily_wishes", "daily_robs", "daily_locks", "rob_cooldown_seconds"),
    "display": ("use_card", "show_avatar", "name_max_length"),
    "privacy": ("blacklist",),
}


def parse_entry(entry: Any) -> tuple[str, str] | None:
    """「用户ID」对所有群生效，「群号:用户ID」只对一个群生效；写错的忽略。

    QQ 以外的群号是「平台ID:群号」，所以按最后一个冒号分开。
    """
    if not isinstance(entry, str | int):
        return None
    group, colon, user = (part.strip() for part in str(entry).replace("：", ":").rpartition(":"))
    if not user or (colon and not group) or any(char.isspace() for char in group + user):
        return None
    return (group, user) if colon else (EVERY_GROUP, user)


def _count(value: Any, default: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return default
    try:
        number = int(value)
    except (ValueError, OverflowError):
        return default
    return number if 0 <= number <= 10**6 else default
