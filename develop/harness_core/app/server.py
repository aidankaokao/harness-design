"""HTTP 伺服器的進入點。

用法::

    export OPENAI_API_KEY=sk-...
    export HARNESS_MODEL=gpt-4o
    .venv/bin/python -m harness_core.app.server ~/scratch

或交給 uvicorn 自己管（開發時的自動重載）::

    HARNESS_WORKSPACE=~/scratch .venv/bin/uvicorn --factory \\
        harness_core.app.server:app --port 8000 --reload
"""

from __future__ import annotations

import argparse
import dataclasses
import os
import signal
import socket
import threading
import time
import subprocess
import sys
from pathlib import Path

from fastapi import FastAPI

from .api import create_app
from .config import AppConfig


def build_config(workspace: str | Path | None = None, **overrides) -> AppConfig:
    """組出 HTTP 部署用的設定。

    核可預設走 ``web``——瀏覽器跳 dialog，不是在伺服器的終端機問 y/n（那沒人看得到）。

    :param workspace: 工作區；省略則用 ``HARNESS_WORKSPACE`` 或當前目錄。
    :param overrides: 蓋掉 :class:`AppConfig` 的欄位。
    :returns: 設定。
    """
    config = AppConfig.from_env(workspace)
    return dataclasses.replace(config, approval="web", **overrides)


def app() -> FastAPI:
    """``uvicorn --factory`` 的進入點。

    :returns: ASGI 應用。
    """
    return create_app(build_config(os.environ.get("HARNESS_WORKSPACE")))


def _port_owner(host: str, port: int) -> str | None:
    """這個埠有沒有人在用；有的話盡量說出是誰。

    :param host: 要綁的位址。
    :param port: 要綁的埠。
    :returns: ``None`` 表示可用；否則是一段補充說明（可能是空字串）。
    """
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        # ⚠️ **一定要跟 uvicorn 用一樣的 socket 選項**（它在 config.py 設了
        # SO_REUSEADDR）。不設的話，剛關掉的伺服器留下的 TIME_WAIT socket 會讓這裡
        # 綁失敗，但 uvicorn 綁得上——於是這個「幫忙」變成擋住一次合法的啟動。
        #
        # 真實踩到：上一個後端剛關掉，`lsof` 已經查不到任何 listener（所以訊息裡
        # 連 PID 都印不出來），但檢查還是說「有人在用」。
        #
        # 探測器要回答的是「**uvicorn 綁不綁得上**」，不是「這個埠乾不乾淨」。
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind((host, port))
    except OSError:
        return _describe_owner(port)
    else:
        return None
    finally:
        probe.close()


def _describe_owner(port: int) -> str:
    """問 ``lsof`` 是哪個行程佔著。查不到就回空字串——**這只是補充**，
    不能因為查不到就不報錯。"""
    try:
        found = subprocess.run(
            ["lsof", "-tiTCP:%d" % port, "-sTCP:LISTEN"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        pid = found.stdout.split()[0]
        detail = subprocess.run(
            ["ps", "-o", "command=", "-p", pid], capture_output=True, text=True, timeout=3
        )
        return f"（PID {pid}：{detail.stdout.strip()[:80]}）"
    except Exception:  # noqa: BLE001 —— 沒有 lsof、逾時、格式不同都不該蓋掉主要訊息
        return ""


def main(argv: list[str] | None = None) -> int:
    """起一個 uvicorn。

    :param argv: 命令列參數；省略則用 ``sys.argv``。
    :returns: 行程的離開碼。
    """
    parser = argparse.ArgumentParser(prog="harness-server")
    parser.add_argument("workspace", nargs="?", help="工作區路徑（預設當前目錄）")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--model", help="覆寫模型")
    parser.add_argument("--permission", help="ask / allow / read-only")
    parser.add_argument(
        "--state-dir",
        help="session 資料庫的位置（預設 ~/.harness/state）。⚠️ 不能在工作區裡面",
    )
    parser.add_argument(
        "--no-persistence", action="store_true", help="跑完即忘，不寫任何東西"
    )
    parser.add_argument(
        "--exit-with-parent",
        action="store_true",
        help="父行程死掉就跟著結束（桌面外殼用）",
    )
    parser.add_argument(
        "--parent-pid",
        type=int,
        help="要盯的行程 id；省略就盯直接的父行程。**被打包時一定要指定**——見 _die_with_parent",
    )
    args = parser.parse_args(argv)

    overrides = {}
    if args.model:
        overrides["model"] = args.model
    if args.permission:
        overrides["permission_mode"] = args.permission
    if args.state_dir:
        overrides["state_dir"] = Path(args.state_dir)
    if args.no_persistence:
        overrides["persistence"] = False
    config = build_config(args.workspace, **overrides)

    import uvicorn

    # ⚠️ **先自己試綁一次。** uvicorn 會先印 "Application startup complete" 才去綁埠，
    # 綁不上時畫面上的順序是「啟動完成 → 錯誤 → 關閉」——看起來像起來了然後掛掉，
    # 而真正的原因（埠被佔）夾在中間一行英文裡。這一類錯誤要在**動作之前**擋下來。
    busy = _port_owner(args.host, args.port)
    if busy is not None:
        print(f"✗ {args.host}:{args.port} 已經有人在用{busy}", file=sys.stderr)
        print(
            "  先把它關掉（macOS/Linux：`kill $(lsof -tiTCP:%d -sTCP:LISTEN)`），"
            "或用 --port 換一個埠。" % args.port,
            file=sys.stderr,
        )
        return 2

    print(f"工作區 {config.workspace}")
    print(f"模型 {config.provider}/{config.model}｜權限 {config.permission_mode}")
    print(
        f"狀態 {config.state_dir or '~/.harness/state'}"
        if config.persistence
        else "狀態 不保存（--no-persistence）"
    )
    print(f"API   http://{args.host}:{args.port}/api/info")
    if args.exit_with_parent:
        _die_with_parent(pid=args.parent_pid)
    uvicorn.run(create_app(config), host=args.host, port=args.port, log_level="info")
    return 0


ORPHAN_CHECK_SECONDS = 2.0


def _alive(pid: int) -> bool:
    """那個行程還在嗎。"""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # 存在但不是我的——對「還在不在」這個問題來說就是還在。
        return True
    return True


def _die_with_parent(
    pid: int | None = None,
    check_seconds: float = ORPHAN_CHECK_SECONDS,
    stop: threading.Event | None = None,
) -> threading.Thread:
    """指定的行程不見了就自己結束。

    ⚠️ **桌面外殼不能只靠自己收拾。** 它正常關閉時會 kill 這個行程，但它自己被
    SIGKILL、或在 FFI 邊界上 abort 的時候，不會有任何清理程式碼跑到——實測就在系統裡
    留下一個孤兒後端，還佔著埠、還在跑排程。所以**反過來由這一端盯著它**。

    ⚠️ **打包之後一定要指定 `pid`，不能靠 `getppid()`。** PyInstaller 的 one-file 模式
    是兩個行程：bootloader 解壓完再開一個真正的 Python 當子行程。外殼死掉時被孤兒化的
    是 **bootloader**，而這一端的父行程仍然是活著的 bootloader——所以 `getppid()` 什麼
    都看不到。這個 bug 在開發模式完全不會出現，只有打包版才有，實測抓到。

    :param pid: 要盯的行程；省略就盯直接的父行程（開發模式夠用）。
    :param check_seconds: 多久看一次。
    :param stop: 設下去就停止盯梢。**測試一定要用**——這條執行緒會 SIGTERM 自己的
        行程，測完沒有辦法停掉它的話，它會在下一輪把測試程序殺掉（實測就是這樣：
        pytest 跑到一半整個結束，離開碼 143，而畫面上完全沒有失敗訊息）。
    :returns: 已啟動的守門執行緒（daemon，不會擋住正常結束）。
    """
    target = pid or os.getppid()
    stop = stop or threading.Event()

    def watch() -> None:
        # wait 回 True 表示被喊停；回 False 是等滿了，該看一次。
        while not stop.wait(check_seconds):
            if not _alive(target):
                # SIGTERM 而不是 os._exit：讓 uvicorn 有機會關掉連線與刷資料。
                os.kill(os.getpid(), signal.SIGTERM)
                return

    thread = threading.Thread(target=watch, name="die-with-parent", daemon=True)
    thread.start()
    return thread


if __name__ == "__main__":
    sys.exit(main())
