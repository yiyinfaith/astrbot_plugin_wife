"""下载头像。取不到时返回空，卡片会用昵称第一个字代替。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import aiohttp
from astrbot.api import logger

URL = "https://q.qlogo.cn/headimg_dl?dst_uin={}&spec=640"
TIMEOUT = 10
MAX_BYTES = 5 * 1024 * 1024


class Avatars:
    def __init__(self) -> None:
        self._session: aiohttp.ClientSession | None = None
        self._closed = False

    async def fetch(
        self, *user_ids: str, find: Callable[[str], Awaitable[str | bytes]] | None = None
    ) -> dict[str, bytes]:
        """find 用来查别的平台的头像，返回链接或图片内容；不传就是 QQ 头像。"""
        found = await asyncio.gather(*(self._fetch(user, find) for user in user_ids))
        return {user: content for user, content in zip(user_ids, found, strict=True) if content}

    async def _fetch(self, user_id: str, find: Callable[[str], Awaitable[str | bytes]] | None) -> bytes | None:
        if self._closed:
            return None
        url: str | bytes = URL.format(user_id)
        if find:
            try:
                async with asyncio.timeout(TIMEOUT):
                    url = await find(user_id)
            except Exception as exc:  # noqa: BLE001 平台接口出什么错都只是没有头像
                logger.warning(f"[今日老婆] 读取头像失败：{type(exc).__name__}")
                return None
        if isinstance(url, bytes):
            return url if len(url) <= MAX_BYTES else None
        if not url.startswith(("http://", "https://")):
            return None
        if self._closed:  # 查头像期间插件可能已经停用
            return None
        if self._session is None:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TIMEOUT))
        try:
            async with self._session.get(url) as response:
                if response.status != 200 or not response.content_type.startswith("image/"):
                    raise ValueError(f"HTTP {response.status}，{response.content_type}")
                content = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    content += chunk
                    if len(content) > MAX_BYTES:
                        raise ValueError("图片太大")
                return bytes(content)
        except (aiohttp.ClientError, TimeoutError, ValueError, RuntimeError) as exc:
            logger.warning(f"[今日老婆] 头像下载失败：{exc!r}")
            return None

    async def close(self) -> None:
        self._closed = True
        session, self._session = self._session, None
        if session is not None:
            await session.close()
