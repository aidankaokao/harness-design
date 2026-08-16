# PyInstaller：把 Python 後端打成**一個執行檔**，給 Tauri 當 sidecar。
#
# ⚠️ 兩個一定要處理的東西，而且它們的失敗方式都很難查：
#
# 1. **資料檔不會自己跟著走。** 內建技能（`harness_core/skills/**/SKILL.md`）是資料
#    不是程式碼，PyInstaller 只會追 import。漏了它們的症狀是「技能一個都沒有」，
#    而不是缺檔案的例外——因為掃描目錄找不到東西是合法狀態。
#
# 2. **動態 import 追不到。** uvicorn 用字串載 protocol / lifespan 實作，
#    SQLAlchemy 的 dialect 也是。所以要 collect_submodules 明講。
#
# 用法（在 develop/ 裡）：
#     .venv/bin/pyinstaller desktop/backend.spec --noconfirm --distpath desktop/bin
import os
import sys

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

# ⚠️ **兩個路徑都要用 SPECPATH 算，不能用相對路徑。**
# `pathex=[".."]` 是相對於「執行 pyinstaller 的目錄」，不是 spec 檔的位置——從
# `develop/` 跑的時候它指到專案根目錄，於是分析階段完全找不到 `harness_core`，
# 而且**日誌裡連一行警告都沒有**（找不到的東西不會被提及）。症狀要到執行打包好的
# 程式時才出現：`ModuleNotFoundError: No module named 'harness_core'`。
ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))  # noqa: F821 —— PyInstaller 注入
# collect_submodules 在 spec 求值時就跑，那時 pathex 還沒生效，所以自己先接上。
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

hidden = [
    # ⚠️ **一定要明講**：進入點是在函式裡才 import 的，而且下面那些插件是靠
    # `ctx.use()` 動態掛的——PyInstaller 追不到「被字串或延遲 import 帶進來的東西」。
    *collect_submodules("harness_core"),
    *collect_submodules("uvicorn"),      # protocol / loop / lifespan 都是字串載入
    *collect_submodules("sqlalchemy.dialects.sqlite"),
    "anyio._backends._asyncio",
]

datas = [
    # 內建技能：資料檔，PyInstaller 不會自己帶。
    # ⚠️ **不能放在 `harness_core/` 底下**——那會在解壓目錄裡造出一個沒有 `__init__.py`
    # 的同名目錄，把真正的套件遮掉，症狀是 `No module named 'harness_core.app'`。
    # 實測就是這樣掛的。
    (os.path.join(ROOT, "harness_core", "skills"), "harness_core_skills"),
    # 前端：後端會從這裡出 UI（`app/api.py` 的 BUILT_UI）
    (os.path.join(ROOT, "frontend", "dist"), "frontend/dist"),
    *collect_data_files("certifi"),      # httpx 走 TLS 要根憑證
]

analysis = Analysis(
    [os.path.join(SPECPATH, "backend_entry.py")],  # noqa: F821
    pathex=[ROOT],
    binaries=[],
    datas=datas,
    hiddenimports=hidden,
    hookspath=[],
    excludes=["tkinter", "matplotlib", "numpy", "pytest"],
    noarchive=False,
)

pyz = PYZ(analysis.pure)

exe = EXE(
    pyz,
    analysis.scripts,
    analysis.binaries,
    analysis.datas,
    [],
    name="harness-backend",
    debug=False,
    strip=False,
    upx=False,
    console=True,
    # ⚠️ 一定要一致：Tauri 的 sidecar 會找 `harness-backend-<target-triple>`。
    # 名字對不上的話，打包出來的 app 會說「找不到 sidecar」。
    target_arch=None,
)
