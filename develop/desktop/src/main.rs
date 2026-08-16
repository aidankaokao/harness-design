//! harness 的桌面外殼（macOS 優先）。
//!
//! 這個殼**只做四件事**：挑一個沒人用的埠、確保前端是新的、把 Python 後端叫起來、
//! 等它活了才開視窗。沒有任何業務邏輯——那些都在 Python 那邊，之後 Windows / Linux
//! 共用同一份。
//!
//! ## ⚠️ 實跑才發現的坑（每一條都真的踩過）
//!
//! **1. 程式路徑會被 `current_dir` 影響。** `Command::new("../.venv/bin/python")` 加上
//! `.current_dir("..")` 的結果不是「用上一層的 python、在上一層執行」，而是 fork 之後
//! **先 chdir 再 exec**——那個相對路徑是相對於**新的**工作目錄解析的。所以一律先
//! canonicalize 成絕對路徑。
//!
//! **2. `setup` 裡的 `?` 會變成 abort，不是錯誤訊息。** setup 跑在 macOS 的
//! `did_finish_launching` 裡，那是 FFI 邊界——panic 不能 unwind，於是整個行程 abort，
//! 留下一段沒有任何線索的 backtrace。所以這裡**不用 `?`**。
//!
//! **3. `data:` URL 裡不能有生的空白與角括號。** 錯誤頁本來是要「起不來時講人話」，
//! 結果它自己 parse 失敗 → 見上一條 → abort。**失敗路徑失敗是最糟的失敗。**
//!
//! **4. abort 的話 `Drop` 不會跑**，那次留了一個孤兒 Python 佔著埠。所以**反過來讓
//! 後端盯著父行程**（`--exit-with-parent`）——不需要這個殼配合，怎麼死都有效。

use std::collections::BTreeMap;
use std::net::TcpListener;
use std::path::{Path, PathBuf};
use std::process::{Child, Command};
use std::sync::Mutex;
use std::time::{Duration, Instant, SystemTime};

use tauri::menu::{MenuBuilder, MenuItemBuilder, SubmenuBuilder};
use tauri::{Manager, RunEvent, WebviewUrl, WebviewWindowBuilder};

/// 後端最久等多久。超過就開視窗講清楚，而不是無限轉圈——**卡住不說話是最糟的失敗**。
const STARTUP_TIMEOUT: Duration = Duration::from_secs(30);

/// 開發時要帶給後端的環境變數放這裡。桌面版沒有 shell 可以 `VAR=x cargo run`。
const DEV_ENV: &str = "dev.env";

/// 一個被這個殼管著的後端行程。
struct Backend(Mutex<Option<Child>>);

impl Backend {
    fn stop(&self) {
        if let Ok(mut guard) = self.0.lock() {
            if let Some(mut child) = guard.take() {
                let _ = child.kill();
                let _ = child.wait();
            }
        }
    }
}

impl Drop for Backend {
    fn drop(&mut self) {
        self.stop();
    }
}

/// 跟作業系統要一個現在沒人用的埠。
///
/// **不要寫死 8000。** 使用者自己開著開發用的後端時，寫死的埠會讓桌面版永遠起不來，
/// 而錯誤訊息會是「address already in use」——那句話對使用者沒有意義。
fn free_port() -> u16 {
    TcpListener::bind("127.0.0.1:0")
        .and_then(|listener| listener.local_addr())
        .map(|addr| addr.port())
        .unwrap_or(8765)
}

/// 開發用的專案根目錄（`develop/`）。
fn dev_root() -> PathBuf {
    if let Ok(raw) = std::env::var("HARNESS_DEV_ROOT") {
        return std::fs::canonicalize(&raw).unwrap_or_else(|_| PathBuf::from(raw));
    }
    // 從 `desktop/` 跑（`cargo run`）與從 `develop/` 跑（`cargo run --manifest-path`）
    // 都要能找到。**認的是 `harness_core/` 在不在**，不是相對層數——用層數猜的話，
    // 換一種跑法就會安靜地指到錯的地方，然後症狀是「叫不起 python」。
    let here = std::env::current_dir().unwrap_or_else(|_| PathBuf::from("."));
    for candidate in [here.clone(), here.join(".."), here.join("../..")] {
        if candidate.join("harness_core").is_dir() {
            return std::fs::canonicalize(&candidate).unwrap_or(candidate);
        }
    }
    here
}

/// 讀 `dev.env`：一行一個 `KEY=VALUE`，`#` 開頭是註解。
///
/// 刻意做得很笨（不處理引號、不展開變數）——它要取代的是「打在指令列前面的那兩個字」，
/// 不是一套設定系統。⚠️ **金鑰不該放這裡**，那是設定頁與加密保管庫的事。
fn dev_env(root: &Path) -> BTreeMap<String, String> {
    let mut out = BTreeMap::new();
    let Ok(text) = std::fs::read_to_string(root.join("desktop").join(DEV_ENV)) else {
        return out;
    };
    for line in text.lines() {
        let line = line.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        if let Some((key, value)) = line.split_once('=') {
            out.insert(key.trim().to_string(), value.trim().to_string());
        }
    }
    out
}

/// 前端 build 過的東西是不是舊的。
///
/// **桌面版沒有 vite dev server**，視窗看到的是 `frontend/dist`。改完前端忘記 build
/// 的話，畫面會是舊的而且**沒有任何跡象**——那種「明明改了卻沒反應」最浪費時間。
/// 所以自己比 mtime：`src/` 或 `index.html` 比 `dist/index.html` 新就重 build。
fn ui_is_stale(root: &Path) -> bool {
    let Ok(built) = modified(&root.join("frontend/dist/index.html")) else {
        return true; // 還沒 build 過
    };
    let newest_source = newest(&root.join("frontend/src"))
        .max(modified(&root.join("frontend/index.html")).ok());
    newest_source.map(|source| source > built).unwrap_or(false)
}

fn modified(path: &Path) -> std::io::Result<SystemTime> {
    path.metadata()?.modified()
}

fn newest(dir: &Path) -> Option<SystemTime> {
    let mut latest = None;
    for entry in std::fs::read_dir(dir).ok()?.flatten() {
        let path = entry.path();
        let stamp = if path.is_dir() {
            newest(&path)
        } else {
            modified(&path).ok()
        };
        latest = latest.max(stamp);
    }
    latest
}

/// 需要的話重新 build 前端。**同步等它做完**——半舊的畫面比多等三秒糟。
fn build_ui(root: &Path) {
    if !ui_is_stale(root) {
        return;
    }
    eprintln!("前端有改動，重新 build…");
    match Command::new("npm")
        .args(["--prefix", "frontend", "run", "build"])
        .current_dir(root)
        .status()
    {
        Ok(status) if status.success() => eprintln!("前端 build 完成"),
        Ok(status) => eprintln!("⚠️ 前端 build 失敗（離開碼 {status}），畫面會是舊的"),
        Err(error) => eprintln!("⚠️ 叫不起 npm：{error}，畫面會是舊的"),
    }
}

/// 打包版的後端執行檔（Tauri 會把 sidecar 放在主程式旁邊）。
///
/// ⚠️ **不能只看「這個檔案在不在」。** `tauri-build` 會把 sidecar 也複製到
/// `target/debug/`，所以開發時它同樣存在——那會讓 `cargo run` 安靜地跑**上一次打包
/// 出來的舊後端**：改了 Python、重開、什麼都沒變。實測就這樣浪費了一輪，而且症狀
/// 完全不像「跑錯執行檔」。
///
/// 所以判斷順序反過來（見 [`backend_command`]）：**有 venv 就是開發模式**。打包出來的
/// .app 裡不會有 venv，判斷不會錯，而且不依賴任何 build flag。
fn sidecar(exe_dir: &Path) -> Option<PathBuf> {
    let path = exe_dir.join("harness-backend");
    path.is_file().then_some(path)
}

/// 打包版的工作區與狀態目錄。
///
/// ⚠️ **不能放在 .app 裡面**：`/Applications` 不可寫，而且 .app 是可以整個刪掉重裝的
/// ——對話與憑證不該跟著消失。兩個目錄是**平行的**（`state` 不能在 `workspace` 裡，
/// 否則 agent 用 `read` 就把 session 資料庫整個讀走，啟動時會被拒絕）。
fn user_dirs() -> (PathBuf, PathBuf) {
    let home = std::env::var("HOME").map(PathBuf::from).unwrap_or_default();
    let base = home.join(".harness");
    let workspace = base.join("workspace");
    let _ = std::fs::create_dir_all(&workspace);
    (workspace, base.join("state"))
}

/// 後端要怎麼叫起來。
///
/// 打包版用一起出貨的 sidecar；開發版用專案自己的 venv。**兩條路的參數一樣**，
/// 差別只在執行檔與工作目錄——所以「打包之後行為不一樣」的空間很小。
fn backend_command(root: &Path, port: u16) -> Command {
    let exe_dir = std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(Path::to_path_buf))
        .unwrap_or_else(|| root.to_path_buf());

    // ⚠️ **venv 優先**，不是 sidecar 優先。理由見 [`sidecar`]。
    let venv = root.join(".venv/bin/python");
    let (mut command, workspace, state) = if venv.is_file() {
        eprintln!("開發模式：用 {}", venv.display());
        let mut command = Command::new(venv);
        command.args(["-m", "harness_core.app.server"]);
        (command, root.join("workspace"), root.join("state"))
    } else {
        match sidecar(&exe_dir) {
            Some(binary) => {
                eprintln!("打包模式：用 {}", binary.display());
                let (workspace, state) = user_dirs();
                (Command::new(binary), workspace, state)
            }
            // 兩個都沒有的話還是要往下走，讓 spawn 失敗然後顯示那個講人話的錯誤頁。
            None => (Command::new(root.join(".venv/bin/python")), root.join("workspace"), root.join("state")),
        }
    };

    command
        .arg(workspace)
        .arg("--state-dir")
        .arg(state)
        // 這個殼被 SIGKILL 或在 FFI 邊界 abort 時，Drop 與 RunEvent 都不會跑。
        // 讓後端自己盯著父行程，就不必依賴這個殼死得漂不漂亮。
        .arg("--exit-with-parent")
        // ⚠️ **一定要明講盯誰。** 打包版的後端是 PyInstaller bootloader 的子行程，
        // 它的 getppid() 永遠是那個 bootloader——外殼死掉它完全看不到。實測抓到。
        .arg("--parent-pid")
        .arg(std::process::id().to_string())
        .arg("--port")
        .arg(port.to_string())
        .envs(dev_env(root))
        .current_dir(root);
    command
}

/// 等後端真的接得起連線。
///
/// **等的是埠通了，不是「行程還活著」**——uvicorn 起來到接受連線之間有一段空窗，
/// 那段時間開視窗只會看到連線被拒絕。
fn wait_until_ready(port: u16) -> bool {
    let deadline = Instant::now() + STARTUP_TIMEOUT;
    while Instant::now() < deadline {
        if std::net::TcpStream::connect(("127.0.0.1", port)).is_ok() {
            return true;
        }
        std::thread::sleep(Duration::from_millis(150));
    }
    false
}

/// 後端起不來時要顯示的頁面。
///
/// ⚠️ **只能用百分號編碼過的字元。** `data:` URL 裡出現生的空白或 `<`，parse 就會失敗，
/// 然後這條「講人話」的路自己先掛掉。
fn failure_page(reason: &str) -> String {
    let body = format!("%3Ch2%3E後端沒有起來%3C/h2%3E%3Cp%3E{reason}%3C/p%3E").replace(' ', "%20");
    format!("data:text/html;charset=utf-8,{body}")
}

fn main() {
    let root = dev_root();
    let port = free_port();
    // ⚠️ 打包版**不要**碰前端 build：那時候前端已經在 sidecar 裡面了，而 `dev_root()`
    // 在 .app 裡會退回一個沒有意義的目錄（Finder 開啟時 CWD 是 `/`）。不擋的話，
    // 使用者打開 app 會看到「叫不起 npm」——一句對他毫無意義的話。
    if !root.join(".venv/bin/python").is_file() {
        // 打包版：前端已經在 sidecar 裡了，而且 `dev_root()` 在 .app 裡會退回一個
        // 沒有意義的目錄——去那裡跑 npm 只會得到一句對使用者毫無意義的錯誤。
    } else {
        build_ui(&root);
    }

    let app = tauri::Builder::default()
        .setup(move |app| {
            let (started, reason) = match backend_command(&root, port).spawn() {
                Ok(child) => {
                    app.manage(Backend(Mutex::new(Some(child))));
                    if wait_until_ready(port) {
                        (true, String::new())
                    } else {
                        (
                            false,
                            format!("後端在 {} 秒內沒有回應。", STARTUP_TIMEOUT.as_secs()),
                        )
                    }
                }
                Err(error) => (
                    false,
                    format!(
                        "叫不起後端：{error}。開發模式需要 develop/.venv。"
                    ),
                ),
            };

            let url = if started {
                format!("http://127.0.0.1:{port}")
            } else {
                eprintln!("{reason}");
                failure_page(&reason)
            };

            // ⚠️ 這一段不用 `?`：setup 在 FFI 邊界上，回 Err 會變成不能 unwind 的 panic。
            if let Err(error) = install_menu(app) {
                eprintln!("選單掛不上去：{error}");
            }
            match url.parse() {
                Ok(parsed) => {
                    let built = WebviewWindowBuilder::new(app, "main", WebviewUrl::External(parsed))
                        .title("harness")
                        .inner_size(1280.0, 860.0)
                        .min_inner_size(760.0, 520.0)
                        .build();
                    match built {
                        Ok(window) => {
                            // 開發版直接打開 inspector。UI 出問題時沒有它等於盲修。
                            #[cfg(debug_assertions)]
                            window.open_devtools();
                            let _ = window;
                        }
                        Err(error) => eprintln!("視窗開不起來：{error}"),
                    }
                }
                Err(error) => eprintln!("網址不合法（{url}）：{error}"),
            }
            Ok(())
        })
        .build(tauri::generate_context!());

    match app {
        Ok(app) => app.run(|handle, event| {
            if matches!(event, RunEvent::Exit) {
                if let Some(backend) = handle.try_state::<Backend>() {
                    backend.stop();
                }
            }
        }),
        Err(error) => eprintln!("桌面外殼起不來：{error}"),
    }
}

/// 掛上選單。
///
/// ⚠️ **不掛的話 Cmd+C / Cmd+V 不會動。** macOS 的複製貼上是選單項目的快捷鍵，不是
/// webview 內建的——沒有 Edit 選單，輸入框就貼不上東西，而那是每天都會用到的操作。
///
/// 順便加一個「重新載入」：前端改完 `cargo run` 會自動 build，但如果你在另一個終端機
/// 跑 `npm --prefix frontend run build -- --watch`，Cmd+R 就夠了，不必重開整個 app。
fn install_menu(app: &tauri::App) -> tauri::Result<()> {
    // ⚠️ macOS 的頂層選單**只能放子選單**，不能直接放項目——放了不會報錯，只是
    // 那些項目不會出現，然後你會以為「選單掛好了但快捷鍵壞掉」。
    let app_menu = SubmenuBuilder::new(app, "harness")
        .about(None)
        .separator()
        .hide()
        .hide_others()
        .separator()
        .quit()
        .build()?;
    let edit_menu = SubmenuBuilder::new(app, "編輯")
        .undo()
        .redo()
        .separator()
        .cut()
        .copy()
        .paste()
        .select_all()
        .build()?;
    let reload = MenuItemBuilder::new("重新載入")
        .id("reload")
        .accelerator("CmdOrCtrl+R")
        .build(app)?;
    let view_menu = SubmenuBuilder::new(app, "檢視")
        .item(&reload)
        .separator()
        .fullscreen()
        .build()?;
    let window_menu = SubmenuBuilder::new(app, "視窗")
        .minimize()
        .close_window()
        .build()?;
    let menu = MenuBuilder::new(app)
        .items(&[&app_menu, &edit_menu, &view_menu, &window_menu])
        .build()?;
    app.set_menu(menu)?;
    app.on_menu_event(|handle, event| {
        if event.id() == "reload" {
            if let Some(window) = handle.get_webview_window("main") {
                let _ = window.eval("location.reload()");
            }
        }
    });
    Ok(())
}
