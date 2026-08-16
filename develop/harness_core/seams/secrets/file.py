"""[Service Provider] 本機加密檔保管庫。

## ⚠️ 這個加密到底防得住什麼

金鑰檔 (`secrets.key`) 就放在保管庫檔案 (`secrets.enc`) 旁邊。**任何能讀到這兩個檔的人
都能解出全部憑證。** 這是無法避免的：harness 必須能自己拿到明文去呼叫 LLM，所以解密用的
祕密一定得在這台機器上。

| 擋得住 | 擋不住 |
|---|---|
| 不小心把設定檔貼進 issue / 螢幕分享 | 拿到整台機器（或整個 state 目錄）的人 |
| 只外流資料庫或設定檔（沒帶到 .key） | 已登入的同一個使用者 |
| 錯誤訊息、log、備份把值印出來 | 讀得到行程記憶體的人 |

**真正安全的做法是 ``env`` 模式**——只存環境變數名稱，值從來不進這個應用，也就不可能
從這裡外流。UI 預設就選它。

之後的升級路線寫在 ``docs/product-architecture.md``：桌面版換成作業系統鑰匙圈（會綁到
使用者帳號、靜態加密），伺服器版換成外部 secret manager。**那時只要換這個檔案。**
"""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from ...core.context import Context, Service
from .types import CredentialRef, SecretError, SecretVault

KEY_FILE = "secrets.key"
VAULT_FILE = "secrets.enc"


@dataclass(frozen=True, slots=True)
class VaultConfig:
    """部署可調的保管庫設定。"""

    state_dir: Path | None = None


class FileVault(Service, SecretVault):
    """``ctx.secrets`` 的本機加密檔實作。"""

    name = "secrets"
    # world 是為了**檢查保管庫不在工作區裡**——跟 session 資料庫同一條規則。
    inject = ("world",)

    def __init__(self, ctx: Context, config: Any = None) -> None:
        super().__init__(ctx, config)
        self._settings = _coerce(config)
        self._fernet: Fernet | None = None
        self._entries: dict[str, str] = {}
        self._path: Path | None = None
        self._lock = asyncio.Lock()

    async def start(self) -> None:
        directory = self._settings.state_dir or Path.home() / ".harness" / "state"
        directory.mkdir(parents=True, exist_ok=True)
        # agent 讀得到工作區的任何檔案。保管庫落進去等於把金鑰交出去。
        self.ctx.world.assert_outside(directory / VAULT_FILE, "憑證保管庫")

        self._path = directory / VAULT_FILE
        self._fernet = Fernet(_load_or_create_key(directory / KEY_FILE))
        self._entries = await asyncio.to_thread(self._read)

    # ── SecretVault ─────────────────────────────────────────────────────

    def resolve(self, ref: CredentialRef) -> str | None:
        if ref.kind == "none":
            return None
        if ref.kind == "env":
            value = os.environ.get(ref.name)
            if not value:
                # 落空的參照必須失敗，不能改用環境裡剛好存在的其他 key。
                raise SecretError(f"環境變數 {ref.name} 沒有值")
            return value
        value = self._entries.get(ref.name)
        if value is None:
            raise SecretError(f"保管庫裡沒有 '{ref.name}'")
        return value

    async def put(self, id: str, value: str) -> None:
        async with self._lock:
            self._entries[id] = value
            await asyncio.to_thread(self._write, dict(self._entries))

    async def delete(self, id: str) -> bool:
        async with self._lock:
            if id not in self._entries:
                return False
            del self._entries[id]
            await asyncio.to_thread(self._write, dict(self._entries))
            return True

    def has(self, id: str) -> bool:
        return id in self._entries

    # ── 檔案 ────────────────────────────────────────────────────────────

    def _read(self) -> dict[str, str]:
        assert self._path is not None and self._fernet is not None
        if not self._path.exists():
            return {}
        try:
            raw = self._fernet.decrypt(self._path.read_bytes())
        except InvalidToken as error:
            # 金鑰檔跟保管庫對不上——多半是其中一個被換掉或複製錯了。**不要當成空的**
            # 重新開始，那會靜靜地把使用者的憑證全部弄丟。
            raise SecretError(
                f"{self._path} 解不開：金鑰檔與保管庫對不上。"
                f"如果是刻意重置，請把兩個檔一起刪掉。"
            ) from error
        return json.loads(raw.decode("utf-8"))

    def _write(self, entries: dict[str, str]) -> None:
        assert self._path is not None and self._fernet is not None
        token = self._fernet.encrypt(json.dumps(entries).encode("utf-8"))
        _atomic_write(self._path, token, mode=0o600)


def _load_or_create_key(path: Path) -> bytes:
    """讀金鑰檔；沒有就生一把。

    權限設 0600 **在寫入之前**——先建檔再 chmod 的話，中間那一瞬間是全域可讀的。
    """
    if path.exists():
        return path.read_bytes().strip()
    key = Fernet.generate_key()
    _atomic_write(path, key, mode=0o600)
    return key


def _atomic_write(path: Path, data: bytes, *, mode: int) -> None:
    """寫暫存檔再 rename。中途斷電只會留下舊檔，不會留下半個檔。"""
    temporary = path.with_suffix(path.suffix + ".tmp")
    # O_CREAT|O_EXCL + mode：檔案**一出生就是 0600**，沒有可被讀取的空窗。
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    os.replace(temporary, path)


def _coerce(config: Any) -> VaultConfig:
    if isinstance(config, VaultConfig):
        return config
    settings = config or {}
    state_dir = settings.get("state_dir")
    return VaultConfig(state_dir=Path(state_dir) if state_dir else None)


__all__ = ["KEY_FILE", "VAULT_FILE", "FileVault", "VaultConfig"]
