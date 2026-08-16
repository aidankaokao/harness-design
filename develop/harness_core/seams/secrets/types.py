"""[Service Definition] 憑證保管接縫（``ctx.secrets``）。

它會被換掉的原因是**保護等級**：桌面版該用作業系統鑰匙圈（macOS Keychain /
Windows DPAPI），伺服器該用環境變數或外部 secret manager，開發時用本機加密檔就夠。
同一個問題，三種答案——所以是**單一實作**接縫。

⚠️ **關於「加密」能保護什麼，請看 :mod:`.file` 的說明。** 一句話：金鑰檔就在旁邊，所以
它防的是「檔案外流」，不是「整台機器被入侵」。真正最安全的做法是 :class:`CredentialRef`
的 ``env`` 模式——值根本不進這個應用。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Literal

CredentialKind = Literal["none", "env", "vault"]
"""憑證從哪裡來。

* ``none`` —— 不需要憑證（本機 vLLM / Ollama）
* ``env`` —— 只存**環境變數名稱**，值每次請求才解析。**最安全**：值從來不進這個應用
* ``vault`` —— 值存在加密保管庫裡。方便，但保護等級見 :mod:`.file`
"""


@dataclass(frozen=True, slots=True)
class CredentialRef:
    """憑證的**參照**，不是值。

    這個型別會出現在設定檔、API 回應與畫面上——所以它刻意**裝不下**一個真的金鑰。
    想不小心把金鑰寫進設定檔都做不到。
    """

    kind: CredentialKind = "none"
    name: str = ""
    """``env`` 是環境變數名稱；``vault`` 是保管庫裡的項目 id。"""

    def to_json(self) -> dict[str, str]:
        return {"kind": self.kind, "name": self.name}

    @staticmethod
    def from_json(raw: object) -> "CredentialRef":
        if not isinstance(raw, dict):
            return CredentialRef()
        kind = raw.get("kind", "none")
        if kind not in ("none", "env", "vault"):
            kind = "none"
        return CredentialRef(kind=kind, name=str(raw.get("name") or ""))


class SecretError(RuntimeError):
    """保管庫拒絕了一個操作，或憑證解析不出來。"""


class SecretVault(ABC):
    """存放與解析憑證的值。

    **沒有「列出所有值」的方法，只有 :meth:`has`。** 保管庫的介面本身就不該提供一次
    把所有金鑰倒出來的能力——那會讓任何一個拿到 ``ctx`` 的插件變成外洩管道。
    """

    @abstractmethod
    def resolve(self, ref: CredentialRef) -> str | None:
        """把參照換成真正的值。

        :param ref: 憑證參照。
        :returns: 值；``none`` 一律回 ``None``。
        :raises SecretError: 參照指向的東西不存在（**不要**默默回 None——落空的憑證
            參照必須失敗，不能改用環境裡剛好存在的其他 key）。
        """

    @abstractmethod
    async def put(self, id: str, value: str) -> None:
        """寫入或覆寫一個項目。"""

    @abstractmethod
    async def delete(self, id: str) -> bool:
        """刪掉一個項目。:returns: 真的刪到為 ``True``。"""

    @abstractmethod
    def has(self, id: str) -> bool:
        """這個項目在不在。**只回布林，永遠不回值。**"""


__all__ = [
    "CredentialKind",
    "CredentialRef",
    "SecretError",
    "SecretVault",
]
