"""[Service Definition] ``ctx.notify``——通知管道註冊表。

跟 ``ctx.llm`` 同一個形狀：多個 provider 並存，呼叫時帶名稱選管道。
"""

from __future__ import annotations

from typing import Any

from ...core.context import Service
from ...core.disposable import Disposer, once
from .types import NotifyChannel, NotifyError, Notification


class NotifyRegistry(Service):
    """按名稱註冊的通知管道（``ctx.notify``）。"""

    name = "notify"

    def __init__(self, ctx: Any, config: Any = None) -> None:
        super().__init__(ctx, config)
        self._channels: dict[str, NotifyChannel] = {}

    def register(self, name: str, channel: NotifyChannel) -> Disposer:
        """在一個名稱下註冊管道。

        :param name: 呼叫時用來選它的名稱，例如 ``'email-manager'``。
        :param channel: 實作。
        :returns: 取消註冊用的冪等 Disposer。
        :raises NotifyError: 這個名稱已經被佔用。
        """
        if name in self._channels:
            raise NotifyError(f"通知管道 '{name}' 已經註冊過了")
        self._channels[name] = channel
        self.ctx.emit("notify/channels-changed")

        def unregister() -> None:
            if self._channels.get(name) is channel:
                del self._channels[name]
                self.ctx.emit("notify/channels-changed")

        return self.ctx.effect(once(unregister))

    def channels(self) -> list[str]:
        """目前註冊的管道名稱，依註冊順序。"""
        return list(self._channels)

    def describe(self) -> dict[str, str]:
        """每條管道會送到哪。

        :returns: ``{名稱: 一句話說明}``——工具描述直接用這份，模型才知道有哪些選擇。
        """
        return {name: channel.description for name, channel in self._channels.items()}

    async def send(
        self, name: str, message: Notification, attachments: tuple[str, ...] = ()
    ) -> str:
        """透過指定的管道送出。

        :param name: 管道名稱。
        :param message: 要送的內容。
        :param attachments: 已解析好的絕對路徑。
        :returns: 收據。
        :raises NotifyError: 沒有這條管道，或送不出去。
        """
        channel = self._channels.get(name)
        if channel is None:
            # 列出有哪些——模型拼錯名字時，這句話就是它自我修正的全部依據。
            raise NotifyError(
                f"沒有通知管道 '{name}'。可用的：{sorted(self._channels) or '（一條都沒有）'}"
            )
        return await channel.send(message, attachments)


__all__ = ["NotifyRegistry"]
