"""卡片图片：帮助图和配对结果，版式与同系列的精灵对战、修仙、钓鱼插件一致。"""

from __future__ import annotations

import math
import unicodedata
import zlib
from functools import lru_cache
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .config import Settings
from .service import KINDS, Couples, Outcome
from .storage import Member

ROOT = Path(__file__).resolve().parent
FONTS = ROOT / "assets" / "fonts"
# 按顺序找第一个有这个字的字体：正文、繁体和日文、表情，最后才用系统里的字体
FONT_FILES = (FONTS / "DouyinSansBold.otf", FONTS / "NotoSansTC-Bold.ttf", FONTS / "NotoEmoji.ttf")
SYSTEM_FONTS = (
    Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"),
    Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
    Path("C:/Windows/Fonts/msyh.ttc"),
    Path("C:/Windows/Fonts/malgun.ttf"),
)

BG_TOP, BG_BOTTOM = (232, 244, 254), (255, 255, 255)
PRIMARY = (47, 143, 211)
TITLE = (26, 84, 146)
SUBTITLE = (104, 120, 138)
TEXT = (32, 40, 50)
DESC = (98, 110, 126)
CARD, BORDER, SHADOW = (255, 255, 255), (214, 228, 242), (222, 233, 244)
CHIPS = {  # 底色、文字色
    "draw": ((227, 242, 253), (28, 104, 168)),
    "wish": ((255, 243, 218), (160, 100, 10)),
    "rob": ((238, 234, 254), (100, 76, 184)),
    "locked": ((226, 246, 234), (32, 124, 74)),
    "open": ((240, 242, 245), (100, 110, 122)),
}
AVATAR_COLORS = ((92, 168, 226), (122, 148, 232), (240, 168, 88), (92, 186, 168), (158, 136, 224))

HELP_WIDTH, MARGIN, GAP, COLUMNS = 840, 28, 12, 3
TILE_HEIGHT, LOGO_SIZE = 84, 104
SECTION_TITLE, SECTION_GAP = 38, 22

LIST_LIMIT = 40  # 一张图最多放多少对，再多就太长了
PAIR_HEIGHT, PAIR_AVATAR = 128, 60

LETTERS = {"Lu", "Ll", "Lt", "Lo", "Nd", "Nl", "No", "So"}
TARGET = "<@群友|用户ID>"
# (分组, [(指令, 说明)])，测试会核对这里的指令和注册的指令一致
COMMANDS: list[tuple[str, list[tuple[str, str]]]] = [
    (
        "基础玩法",
        [
            ("今日老婆", "随机抽取一位群友\n作为今天的伴侣"),
            ("查询老婆", "查看今天的伴侣\n和当前状态"),
            ("我要分手", "和当前伴侣分开\n双方进入冷静期"),
            ("今日CP", "查看群里今天所有的配对和状态"),
        ],
    ),
    (
        "互动玩法",
        [
            (f"许愿 {TARGET}", "指定一位还没有\n伴侣的群友"),
            (f"强娶 {TARGET}", "抢走别人的伴侣\n成功与否都扣次数"),
            ("锁定", "锁住当前关系\n今天不会被强娶"),
        ],
    ),
]


def rules(settings: Settings) -> list[tuple[str, str]]:
    """帮助里显示的当前规则，数值都来自配置。"""

    def times(count: int) -> str:
        return f"每天 {count} 次" if count else "不限次数"

    wait = settings.rob_cooldown_seconds
    breakups, block = settings.max_daily_breakups, settings.breakup_block_hours
    over = f"超限屏蔽 {block} 小时" if block else "超限当天不能再分"
    return [
        ("许愿", times(settings.daily_wishes)),
        ("强娶", times(settings.daily_robs) + (f"\n每次间隔 {wait} 秒" if wait else "")),
        ("锁定", times(settings.daily_locks)),
        ("分手", times(breakups) + (f"\n{over}" if breakups else "")),
        (
            "冷静期",
            f"分手后 {settings.cooling_hours} 小时内\n不会再配到一起" if settings.cooling_hours else "没有冷静期",
        ),
        ("每日重置", "零点后重新配对\n次数同时恢复"),
    ]


def help_text(settings: Settings, prefix: str) -> str:
    """图片画不出来时用的文字版。"""
    lines = ["今日老婆 · 指令帮助"]
    for title, commands in COMMANDS:
        lines += ["", f"【{title}】", *(f"{prefix}{name}：{desc.replace(chr(10), '')}" for name, desc in commands)]
    lines += ["", "【当前规则】", *(f"{name}：{desc.replace(chr(10), '，')}" for name, desc in rules(settings))]
    return "\n".join(lines)


def outcome_text(outcome: Outcome, settings: Settings) -> str:
    """结果的文字版。"""
    pair, partner = outcome.pair, outcome.pair.partner(outcome.viewer)
    lines = [f"{outcome.title}：{_short(partner.name, settings)}（{partner.id}）"]
    if outcome.title != "已经分手":
        lines.append(f"状态：{KINDS.get(pair.kind, pair.kind)}{'，已锁定' if pair.locked else ''}")
    return "\n".join([*lines, outcome.note] if outcome.note else lines)


def couples_text(couples: Couples, settings: Settings) -> str:
    """配对列表的文字版。"""
    lines = [f"今日 CP：共 {len(couples.pairs)} 对"]
    for number, pair in enumerate(couples.pairs[:LIST_LIMIT], 1):
        state = f"{KINDS.get(pair.kind, pair.kind)}{'，已锁定' if pair.locked else ''}"
        lines.append(f"{number}. {_short(pair.a.name, settings)} ♥ {_short(pair.b.name, settings)}（{state}）")
    if more := _more(couples):
        lines.append(more)
    return "\n".join(lines)


def _more(couples: Couples) -> str:
    left = len(couples.pairs) - LIST_LIMIT
    return f"还有 {left} 对没有列出来" if left > 0 else ""


# ---------- 文字 ----------


@lru_cache(maxsize=64)
def _fonts(size: int) -> tuple[ImageFont.FreeTypeFont, ...]:
    """自带的正文字体打不开时直接报错，由调用方改发文字，不发一张全是方块的图。"""
    fonts = [ImageFont.truetype(str(FONT_FILES[0]), size)]
    for path in (*FONT_FILES[1:], *SYSTEM_FONTS):
        try:
            fonts.append(ImageFont.truetype(str(path), size))
        except OSError:
            continue
    return tuple(fonts)


@lru_cache(maxsize=4096)
def _font_index(char: str) -> int | None:
    """哪个字体有这个字；都没有时返回 None。缺字时画出来的和一个肯定不存在的码位一样。"""
    if char == " ":
        return 0
    for index, font in enumerate(_fonts(24)):
        mask, missing = font.getmask(char), font.getmask("\U0010fffe")
        if mask.getbbox() and (mask.size != missing.size or bytes(mask) != bytes(missing)):
            return index
    return None


def _runs(text: str, size: int) -> list[tuple[str, ImageFont.FreeTypeFont]]:
    runs: list[tuple[str, int]] = []
    for char in text:
        if unicodedata.category(char) in ("Mn", "Me", "Cf"):  # 附加符号和变体选择符单独画会变成方块
            continue
        index = _font_index(char)
        if index is None:
            continue
        if runs and runs[-1][1] == index:
            runs[-1] = (runs[-1][0] + char, index)
        else:
            runs.append((char, index))
    fonts = _fonts(size)
    return [(part, fonts[index]) for part, index in runs]


def _width(text: str, size: int) -> float:
    return sum(font.getlength(part) for part, font in _runs(text, size))


def _text(draw: ImageDraw.ImageDraw, x: float, y: float, text: str, size: int, fill, align: str = "left") -> None:
    """y 是文字的垂直中线，不同字体按基线对齐。"""
    runs = _runs(text, size)
    width = sum(font.getlength(part) for part, font in runs)
    x -= {"left": 0, "center": width / 2, "right": width}[align]
    baseline = y + size * 0.36
    for part, font in runs:
        draw.text((x, baseline), part, font=font, fill=fill, anchor="ls")
        x += font.getlength(part)


def _fit(text: str, size: int, width: float) -> str:
    if _width(text, size) <= width:
        return text
    while text and _width(text + "…", size) > width:
        text = text[:-1]
    return text + "…"


def _short(name: str, settings: Settings) -> str:
    limit = settings.name_max_length
    return name if len(name) <= limit else name[:limit] + "…"


def _display(member: Member, settings: Settings) -> str:
    """昵称里没有能画出来的文字或表情时显示用户 ID。"""
    return _short(member.name, settings) if _initial(member.name) else member.id


def _initial(name: str) -> str:
    """第一个能画出来的文字、数字或表情，跳过标点。"""
    drawable = (char for part, _ in _runs(name, 24) for char in part)
    return next((char for char in drawable if unicodedata.category(char) in LETTERS), "")


# ---------- 图形 ----------


def _gradient(width: int, height: int) -> Image.Image:
    column = Image.new("RGB", (1, height))
    for y in range(height):
        t = y / max(1, height - 1)
        column.putpixel((0, y), tuple(round(a + (b - a) * t) for a, b in zip(BG_TOP, BG_BOTTOM, strict=True)))
    return column.resize((width, height), Image.Resampling.NEAREST)


def _tile(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], radius: int = 14) -> None:
    x0, y0, x1, y1 = box
    draw.rounded_rectangle((x0 + 2, y0 + 3, x1 + 2, y1 + 3), radius, fill=SHADOW)
    draw.rounded_rectangle(box, radius, fill=CARD, outline=BORDER, width=1)


def _logo(size: int) -> Image.Image:
    with Image.open(ROOT / "logo.png") as source:
        return source.convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)


def _heart(size: int, fill: tuple[int, int, int], broken: bool) -> Image.Image:
    big = size * 4
    points = []
    for step in range(200):
        t = math.tau * step / 200
        x = 16 * math.sin(t) ** 3
        y = 13 * math.cos(t) - 5 * math.cos(2 * t) - 2 * math.cos(3 * t) - math.cos(4 * t)
        points.append((big / 2 + x * big / 36, big * 0.46 - y * big / 36))
    image = Image.new("RGBA", (big, big), (*fill, 0))
    draw = ImageDraw.Draw(image)
    draw.polygon(points, fill=(*fill, 255))
    if broken:
        crack = [(0.5, 0.1), (0.43, 0.34), (0.57, 0.5), (0.45, 0.66), (0.5, 0.95)]
        draw.line([(x * big, y * big) for x, y in crack], fill=(*fill, 0), width=big // 16, joint="curve")
    return image.resize((size, size), Image.Resampling.LANCZOS)


def _avatar(content: bytes | None, member: Member, size: int) -> Image.Image:
    """圆形头像；没有头像或图片坏了时，用昵称第一个字代替。"""
    picture = None
    if content:
        try:
            with Image.open(BytesIO(content)) as source:
                if max(source.size) <= 4096:
                    picture = source.convert("RGB").resize((size, size), Image.Resampling.LANCZOS)
        except Exception:  # noqa: BLE001 头像来自网络，坏成什么样都不该影响出卡片
            picture = None
    if picture is None:
        picture = Image.new("RGB", (size, size), AVATAR_COLORS[zlib.crc32(member.id.encode()) % len(AVATAR_COLORS)])
        initial = _initial(member.name) or member.id[:1]
        _text(ImageDraw.Draw(picture), size / 2, size / 2, initial.upper(), size // 2, (255, 255, 255), "center")
    mask = Image.new("L", (size * 4, size * 4), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size * 4 - 1, size * 4 - 1), fill=255)
    picture.putalpha(mask.resize((size, size), Image.Resampling.LANCZOS))
    return picture


def _png(image: Image.Image) -> bytes:
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


# ---------- 三种卡片 ----------


@lru_cache(maxsize=4)
def help_card(settings: Settings, prefix: str) -> bytes:
    sections = [*COMMANDS, ("当前规则", rules(settings))]
    top = MARGIN + LOGO_SIZE + 34
    heights = [SECTION_TITLE + math.ceil(len(x) / COLUMNS) * (TILE_HEIGHT + GAP) + SECTION_GAP for _, x in sections]
    height = top + sum(heights) + 42
    image = _gradient(HELP_WIDTH, height)
    draw = ImageDraw.Draw(image)
    logo = _logo(LOGO_SIZE)
    image.paste(logo, (MARGIN, MARGIN - 2), logo)
    _text(draw, MARGIN + LOGO_SIZE + 22, MARGIN + 36, "今日老婆 · 指令帮助", 34, TITLE)
    subtitle = "每天抽一位群友做伴侣，也可以许愿、强娶和锁定"
    _text(draw, MARGIN + LOGO_SIZE + 22, MARGIN + 76, subtitle, 16, SUBTITLE)
    line = MARGIN + LOGO_SIZE + 14
    draw.line((MARGIN, line, HELP_WIDTH - MARGIN, line), fill=BORDER)

    width = (HELP_WIDTH - MARGIN * 2 - GAP * (COLUMNS - 1)) // COLUMNS
    y = top
    for (title, tiles), section_height in zip(sections, heights, strict=True):
        draw.rounded_rectangle((MARGIN, y + 3, MARGIN + 6, y + 25), 3, fill=PRIMARY)
        _text(draw, MARGIN + 16, y + 14, title, 22, TITLE)
        for index, (name, desc) in enumerate(tiles):
            x0 = MARGIN + index % COLUMNS * (width + GAP)
            y0 = y + SECTION_TITLE + index // COLUMNS * (TILE_HEIGHT + GAP)
            x1 = HELP_WIDTH - MARGIN if index == len(tiles) - 1 else x0 + width  # 最后一个占满剩下的位置
            _tile(draw, (x0, y0, x1, y0 + TILE_HEIGHT))
            lines = desc.split("\n")
            center = (x0 + x1) / 2
            _text(draw, center, y0 + 24, name, 18, TEXT, "center")
            for row, text in enumerate(lines):
                _text(draw, center, y0 + (51 if len(lines) > 1 else 56) + row * 18, text, 14, DESC, "center")
        y += section_height
    footer = (
        f"使用时加上指令前缀，例如 {prefix}今日老婆｜老婆帮助 / 老婆菜单 查看本图"
        if prefix
        else "老婆帮助 / 老婆菜单 查看本图"
    )
    _text(draw, HELP_WIDTH / 2, height - 30, footer, 14, SUBTITLE, "center")
    return _png(image)


def outcome_card(outcome: Outcome, settings: Settings, avatars: dict[str, bytes]) -> bytes:
    width, height, size = 760, 452, 168
    pair = outcome.pair
    parted = outcome.title == "已经分手"
    image = _gradient(width, height)
    draw = ImageDraw.Draw(image)
    logo = _logo(56)
    image.paste(logo, (MARGIN, 22), logo)
    _text(draw, MARGIN + 70, 50, f"今日老婆 · {outcome.title}", 30, TITLE)
    _text(draw, width - MARGIN, 52, pair.day, 17, SUBTITLE, "right")

    box = (MARGIN, 96, width - MARGIN, height - 30)
    _tile(draw, box, 20)
    for member, center in ((pair.own(outcome.viewer), 196), (pair.partner(outcome.viewer), width - 196)):
        top = 122
        ring = Image.new("L", (size * 4, size * 4), 0)
        ImageDraw.Draw(ring).ellipse((0, 0, size * 4 - 1, size * 4 - 1), fill=255)
        ring = ring.resize((size + 12, size + 12), Image.Resampling.LANCZOS)
        color = Image.new("RGB", ring.size, BORDER if parted else (176, 217, 246))
        image.paste(color, (center - ring.width // 2, top - 6), ring)
        avatar = _avatar(avatars.get(member.id), member, size)
        image.paste(avatar, (center - size // 2, top), avatar)
        _text(draw, center, top + size + 32, _fit(_display(member, settings), 24, 270), 24, TEXT, "center")
        _text(draw, center, top + size + 60, _fit(member.id, 15, 270), 15, SUBTITLE, "center")

    heart = _heart(76, (172, 184, 198) if parted else PRIMARY, parted)
    if not parted:
        glow = Image.new("RGBA", (140, 140), (255, 255, 255, 0))
        glow.paste(heart, (32, 32), heart)
        glow = glow.filter(ImageFilter.GaussianBlur(12))
        glow.putalpha(glow.getchannel("A").point(lambda value: value // 3))
        image.paste(glow, (width // 2 - 70, 136), glow)
    image.paste(heart, (width // 2 - 38, 168), heart)

    if not parted:
        chips = [
            (KINDS.get(pair.kind, pair.kind), pair.kind),
            ("已锁定", "locked") if pair.locked else ("未锁定", "open"),
        ]
        widths = [_width(text, 15) + 24 for text, _ in chips]
        x = width / 2 - (sum(widths) + 8) / 2
        for (text, kind), chip in zip(chips, widths, strict=True):
            fill, color = CHIPS.get(kind, CHIPS["open"])
            draw.rounded_rectangle((x, 262, x + chip, 288), 13, fill=fill)
            _text(draw, x + chip / 2, 275, text, 15, color, "center")
            x += chip + 8
    if outcome.note:
        draw.line((box[0] + 24, 370, box[2] - 24, 370), fill=BORDER)
        _text(draw, width / 2, 396, _fit(outcome.note, 18, 640), 18, DESC, "center")
    return _png(image)


def couples_card(couples: Couples, settings: Settings, avatars: dict[str, bytes]) -> bytes:
    """群里今天的配对，两人一格，左右只是先后，不分谁是老婆。"""
    shown, more = couples.pairs[:LIST_LIMIT], _more(couples)
    columns = min(2, len(shown))
    rows = math.ceil(len(shown) / columns)
    top = 104
    height = top + rows * (PAIR_HEIGHT + GAP) - GAP + (54 if more else 28)
    image = _gradient(HELP_WIDTH, height)
    draw = ImageDraw.Draw(image)
    logo = _logo(56)
    image.paste(logo, (MARGIN, 22), logo)
    _text(draw, MARGIN + 70, 40, "今日老婆 · 今日 CP", 28, TITLE)
    count = f"共 {len(couples.pairs)} 对"
    subtitle = f"{_fit(couples.group_name, 16, 480)}，{count}" if couples.group_name else count
    _text(draw, MARGIN + 70, 70, subtitle, 16, SUBTITLE)
    _text(draw, HELP_WIDTH - MARGIN, 42, couples.day, 17, SUBTITLE, "right")

    width = (HELP_WIDTH - MARGIN * 2 - GAP * (columns - 1)) // columns
    heart = _heart(32, PRIMARY, False)
    for index, pair in enumerate(shown):
        x0 = MARGIN + index % columns * (width + GAP)
        y0 = top + index // columns * (PAIR_HEIGHT + GAP)
        last = index == len(shown) - 1
        x1 = HELP_WIDTH - MARGIN if last else x0 + width
        _tile(draw, (x0, y0, x1, y0 + PAIR_HEIGHT))
        middle, side = (x0 + x1) // 2, 116
        for member, center in ((pair.a, middle - side), (pair.b, middle + side)):
            avatar = _avatar(avatars.get(member.id), member, PAIR_AVATAR)
            image.paste(avatar, (center - PAIR_AVATAR // 2, y0 + 16), avatar)
            _text(draw, center, y0 + 98, _fit(_display(member, settings), 16, 138), 16, TEXT, "center")
        image.paste(heart, (middle - 16, y0 + 18), heart)
        chips = [(KINDS.get(pair.kind, pair.kind), pair.kind)] + ([("已锁定", "locked")] if pair.locked else [])
        for row, (text, kind) in enumerate(chips):
            fill, color = CHIPS.get(kind, CHIPS["open"])
            half, y = _width(text, 13) / 2 + 9, y0 + 56 + row * 25
            draw.rounded_rectangle((middle - half, y, middle + half, y + 21), 10, fill=fill)
            _text(draw, middle, y + 10.5, text, 13, color, "center")
    if more:
        _text(draw, HELP_WIDTH / 2, height - 27, more, 14, SUBTITLE, "center")
    return _png(image)
