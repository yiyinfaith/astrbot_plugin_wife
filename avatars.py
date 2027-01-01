"""下载 QQ 头像。取不到时返回空，卡片会用昵称第一个字代替。"""

from __future__ import annotations

import asyncio

import aiohttp
from astrbot.api import logger

URL = "https://q.qlogo.cn/headimg_dl?dst_uin={}&spec=640"
TIMEOUT = 10
MAX_BYTES = 5 * 1024 * 1024


class Avatars:
    def __init__(self) -> None:
        self._session: aiohttp.ClientSession | None = None
        self._closed = False

    async def fetch(self, *user_ids: str) -> dict[str, bytes]:
        found = await asyncio.gather(*map(self._fetch, user_ids))
        return {user: content for user, content in zip(user_ids, found, strict=True) if content}

    async def _fetch(self, user_id: str) -> bytes | None:
        if self._closed:
            return None
        if self._session is None:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TIMEOUT))
        try:
            async with self._session.get(URL.format(user_id)) as response:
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
