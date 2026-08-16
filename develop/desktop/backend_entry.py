"""打包版後端的進入點。

跟 `python -m harness_core.app.server` 差在兩件事，兩件都是「被打包之後世界不一樣了」：

1. **要先把自己解壓出來的位置加進 `sys.path`**——PyInstaller 的 one-file 模式會把東西
   解到一個暫存目錄（`sys._MEIPASS`），而內建技能與前端是**資料檔**，程式要自己去那裡找。
2. **狀態要寫在使用者的家目錄**，不是執行檔旁邊。打包之後執行檔住在 `/Applications`
   裡，那裡不可寫；而且 `.app` 是可以被整個刪掉重裝的，對話不該跟著消失。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def bundled_root() -> Path:
    """被打包時是解壓目錄，直接跑時是專案目錄。"""
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))


def main() -> int:
    root = bundled_root()
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

    # 前端與內建技能是資料檔，位置跟開發時不一樣——用環境變數告訴後端去哪裡找，
    # 而不是在 harness_core 裡到處寫 `if getattr(sys, "_MEIPASS")`。
    # **打包的細節不該滲進核心程式碼。**
    os.environ.setdefault("HARNESS_UI_DIR", str(root / "frontend" / "dist"))
    os.environ.setdefault("HARNESS_BUILTIN_SKILLS", str(root / "harness_core_skills"))

    from harness_core.app.server import main as server_main

    return server_main()


if __name__ == "__main__":
    sys.exit(main())
