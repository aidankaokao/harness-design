"""跨界識別碼。

架構不變式：**跨界 ID 要 branded**，不用裸 ``str``。``NewType`` 是 Python 的對應
物——執行期就是字串（比較、log、JSON 都照常），但靜態檢查會擋下把 ``CallId``
傳到要 ``SessionId`` 的地方。
"""

from __future__ import annotations

from typing import NewType

SessionId = NewType("SessionId", str)
"""活的 agent 與持久 session 共用的識別碼。"""

CallId = NewType("CallId", str)
"""把一次工具呼叫與它的結果配對起來。"""

MessageId = NewType("MessageId", str)
"""一則訊息的身分。inbox 的插入、認領、丟棄都靠它追蹤同一則訊息。"""

__all__ = ["CallId", "MessageId", "SessionId"]
