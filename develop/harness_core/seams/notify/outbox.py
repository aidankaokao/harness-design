"""[Service Provider] 把通知寫成檔案，不真的送出去。

開發與測試用。它存在的理由跟 ``seams/llm/replay.py`` 一樣：**要驗的是「agent 有沒有
在對的時候、用對的內容通知」，不是 SMTP 會不會通。** 每次測試都要有網路、有帳號、有
一個真的收件匣，那條路很快就沒有人跑了。

⚠️ 收件匣**不能放在工作區裡**——agent 讀得到工作區的任何檔案，那它就能回頭讀自己寄
出去的東西（也能改）。跟 session 資料庫、金鑰保管庫同一條規則。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from ...core.context import Context, plugin
from .types import NotifyChannel, NotifyError, Notification


DEFAULT_DESCRIPTION = "寫進本機收件匣（不會真的寄出去）"


@dataclass(frozen=True, slots=True)
class OutboxConfig:
    """一條寫檔管道的設定。"""

    name: str
    directory: Path
    description: str = DEFAULT_DESCRIPTION
    clock: Callable[[], datetime] | None = None
    """現在幾點。**留一個注入點**是因為「昨天」是什麼取決於現在幾點，寫死
    ``datetime.now()`` 的測試只能等到明天才驗得了。"""


class FileOutbox(NotifyChannel):
    """把每一則通知寫成一個檔案。"""

    def __init__(self, settings: OutboxConfig) -> None:
        self._settings = settings
        self._directory = settings.directory
        self._clock = settings.clock or datetime.now
        self._seq = 0

    @property
    def description(self) -> str:
        return self._settings.description

    async def send(self, message: Notification, attachments: tuple[str, ...] = ()) -> str:
        stamp = self._clock().strftime("%Y%m%d-%H%M%S")
        # 同一秒送兩則會撞名——序號讓它們都留得下來。掉一則通知比檔名醜難察覺得多。
        self._seq += 1
        path = self._directory / f"{stamp}-{self._seq:03d}.txt"

        lines = [f"主旨：{message.subject}", ""]
        if attachments:
            # 只記路徑不複製檔案：檔案就在工作區裡，複製一份只會讓兩份不同步。
            lines.append("附件：")
            lines.extend(f"  - {one}" for one in attachments)
            lines.append("")
        lines.append(message.body)

        try:
            self._directory.mkdir(parents=True, exist_ok=True)
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        except OSError as exc:
            raise NotifyError(f"寫不進收件匣 {self._directory}：{exc}") from exc

        return f"已寫進本機收件匣 {path.name}"


@plugin("notify", "world")
def outbox_plugin(ctx: Context, config: Any = None) -> None:
    """註冊一條寫檔管道。

    :param ctx: 這個插件的 context。
    :param config: :class:`OutboxConfig`，或 ``{'name': ..., 'directory': ...}``。
    """
    settings = _coerce(config)
    ctx.world.assert_outside(settings.directory, "通知收件匣")
    ctx.notify.register(settings.name, FileOutbox(settings))


def _coerce(config: Any) -> OutboxConfig:
    if isinstance(config, OutboxConfig):
        return config
    settings = config or {}
    directory = settings.get("directory")
    if not directory:
        raise NotifyError("寫檔管道要指定 directory")
    return OutboxConfig(
        name=settings.get("name", "outbox"),
        directory=Path(os.fspath(directory)),
        description=settings.get("description", DEFAULT_DESCRIPTION),
        clock=settings.get("clock"),
    )


__all__ = ["DEFAULT_DESCRIPTION", "FileOutbox", "OutboxConfig", "outbox_plugin"]
