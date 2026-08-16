# 桌面外殼（Tauri v2，**macOS 先做**）

**這個殼只做四件事**：挑一個沒人用的埠、確保前端是新的、把後端叫起來、等它活了才開
視窗。沒有任何業務邏輯——那些都在 Python 那邊，之後 Windows / Linux 共用同一份。

```
harness.app（31 MB）
├─ harness-desktop     Tauri 外殼（Rust，~10 MB）
└─ harness-backend     PyInstaller 打包的後端（26 MB，含 Python、6 個內建技能、前端 dist）
```

---

## 每天怎麼用

```sh
cd develop/desktop
cargo run
```

會自動：**前端有改就重新 build** → 挑一個空埠 → 用 `../.venv` 起後端 → 開視窗。
不必自己開後端、不必自己 `npm run build`、不必記埠號。

- **Cmd+R** 重新載入（配上另一個終端機跑 `npm --prefix frontend run build -- --watch`
  就是快速迴圈）
- **devtools 預設開著**（只有 debug build）
- **`desktop/dev.env`** 放本來要打在指令列前面的環境變數（`HARNESS_PERMISSION`、
  `HARNESS_SANDBOX`…）。⚠️ **金鑰不要放這裡**，那是設定頁與加密保管庫的事；
  **資料來源也不用**——它在設定頁（設定 → 資料）。

---

## 打包

```sh
cd develop
.venv/bin/pyinstaller desktop/backend.spec --noconfirm --distpath desktop/bin
cp desktop/bin/harness-backend desktop/bin/harness-backend-$(rustc -vV | sed -n 's/host: //p')
cd desktop && npx tauri build
```

產出 `target/release/bundle/` 底下的 `harness.app` 與 `harness_0.1.0_aarch64.dmg`。

打包版的資料放**家目錄**（`~/.harness/workspace` 與 `~/.harness/state`）——不能放在
`.app` 裡：`/Applications` 不可寫，而且 .app 是可以整個刪掉重裝的，對話與憑證不該跟著
消失。兩個目錄平行，`state` 不在 `workspace` 裡（否則 agent 用 `read` 就把 session
資料庫整個讀走）。

⚠️ **還沒簽章與公證**，所以現在只能自己用；發給別人會被 Gatekeeper 擋。

---

## 實測驗過的

| | 開發版 | 打包版 |
|---|---|---|
| 動態埠不撞到你自己的後端 | ✅ | ✅ |
| `/` 出得了 UI | ✅ | ✅ |
| 內建技能在（6 個） | ✅ | ✅ |
| 沙箱在（seatbelt） | ✅ | ✅ |
| 完全不靠 venv | — | ✅（`open harness.app`） |
| **殼被 SIGKILL 後端也會死** | ✅ | ✅ |

---

## ⚠️ 六個實跑才發現的坑

1. **程式路徑會被 `current_dir` 影響。** `Command::new("../x").current_dir("..")` 是
   fork 後**先 chdir 再 exec**，那個相對路徑相對於**新的** cwd 解析。→ 一律絕對路徑。
2. **`setup` 裡的 `?` 會變成 abort。** 它跑在 macOS 的 `did_finish_launching`（FFI
   邊界），panic 不能 unwind → 整個行程 abort + 一段沒有線索的 backtrace。
3. **`data:` URL 不能有生的空白與 `<`。** 「後端起不來時講人話」那條路自己 parse 失敗
   → 見上一條 → abort。**失敗路徑失敗是最糟的失敗。**
4. **PyInstaller 的資料檔不能放在跟套件同名的路徑下。** `harness_core/skills` 當資料
   檔會在解壓目錄造出一個沒有 `__init__.py` 的 `harness_core/`，把真正的套件遮掉，
   症狀是 `No module named 'harness_core.app'`。
5. **`cargo run` 會偷偷跑上一次打包的舊後端。** `tauri-build` 把 sidecar 也複製到
   `target/debug/`，所以「旁邊有沒有 harness-backend」在開發時永遠是真——改了 Python、
   重開、什麼都沒變，而症狀完全不像「跑錯執行檔」。**判斷改成「有 venv 就是開發模式」**
   （打包出來的 .app 裡沒有 venv，不會判斷錯），而且啟動時把選了哪一個印出來。
6. **打包版的後端是 bootloader 的子行程。** PyInstaller one-file 是兩個行程；外殼死掉
   時被孤兒化的是 bootloader，Python 這端的 `getppid()` 什麼都看不到。→ 外殼要明講
   `--parent-pid`。**這個 bug 開發模式完全不會出現。**

---

## 三個平台的狀況（Windows / Linux 之後在各自平台上做）

| | webview | 使用者要先裝什麼 | 狀態 |
|---|---|---|---|
| **macOS** | WKWebView（內建） | 無 | ✅ 這一版 |
| Windows | WebView2（Chromium） | Win11 內建、Win10 多半有 | ⬜ 要在 Windows 上做 |
| Linux | WebKitGTK | **要裝 `libwebkit2gtk`** | ⬜ 要在 Linux 上做 |

**不能一台機器編三個平台**（各平台的系統函式庫與簽章工具都不一樣），標準做法是 CI 三台
runner，官方網站三個下載連結。

⚠️ 我們的 glass-wave 重度用 `backdrop-filter`，**WebKitGTK 對它的支援歷來較弱**——
Linux 那一版很可能要準備降級樣式。那是「用系統 webview」的必然代價（換 Electron 就沒有，
代價是每個安裝檔多 150 MB）。

---

## 還沒做的

- **簽章與公證**（macOS）：沒有的話別人下載打不開
- **Windows / Linux 版**：各自平台上做，各自平台上測
- **自動更新**：Tauri 有 updater plugin，需要一個放 manifest 的地方
