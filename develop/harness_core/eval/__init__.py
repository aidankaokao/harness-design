"""重跑：拿舊 log 的輸入，換一組條件再跑一次。

**這一層不是 harness 的一部分，是用 harness 做出來的工具**——它依賴 core、接縫與
``app/compose``，跟 ``app/`` 同層。core 不知道它存在。

為什麼要它：`Model-visible ⟺ logged` 那條不變式從第一行程式就守著，所以每一場真實
對話**本身就是一筆評測資料**。改了 system prompt、換了模型、動了工具管線，把同一批
輸入重跑一次就知道有沒有退步——不必另外建評測集，也不必問使用者「你當時怎麼操作的」。

設計背景見 ``docs/product-architecture.md`` §6、``docs/rerun-design.md``。
"""

from .transcript import RecordedCall, RecordedTurn, Transcript
from .rerun import RerunOptions, RerunResult, rerun

__all__ = [
    "RecordedCall",
    "RecordedTurn",
    "RerunOptions",
    "RerunResult",
    "Transcript",
    "rerun",
]
