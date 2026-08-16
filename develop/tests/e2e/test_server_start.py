"""起服務時的錯誤要在**動作之前**講清楚。

uvicorn 會先印 "Application startup complete" 才去綁埠。綁不上時畫面上的順序是
「啟動完成 → 錯誤 → 關閉」——看起來像起來了然後掛掉，而真正的原因夾在中間一行英文裡。
實測時使用者連續兩次以為後端起來了。
"""

import socket

from harness_core.app.server import _port_owner, main


def test_埠空著時回_None():
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    free = probe.getsockname()[1]
    probe.close()

    assert _port_owner("127.0.0.1", free) is None


def test_埠被佔時回一段說明():
    holder = socket.socket()
    holder.bind(("127.0.0.1", 0))
    holder.listen(1)
    port = holder.getsockname()[1]
    try:
        assert _port_owner("127.0.0.1", port) is not None
    finally:
        holder.close()


def test_埠被佔時直接離開不啟動(tmp_path, capsys):
    """離開碼 2，而且**不會印出啟動橫幅**——橫幅印了就等於說「我起來了」。"""
    holder = socket.socket()
    holder.bind(("127.0.0.1", 0))
    holder.listen(1)
    port = holder.getsockname()[1]
    workspace = tmp_path / "ws"
    workspace.mkdir()
    try:
        code = main(
            [str(workspace), "--port", str(port), "--state-dir", str(tmp_path / "state")]
        )
    finally:
        holder.close()

    assert code == 2
    printed = capsys.readouterr()
    assert "已經有人在用" in printed.err
    assert "工作區" not in printed.out


def test_剛關掉的埠不算被佔用():
    """**這是誤判過的。**

    上一個後端剛關掉，留下 TIME_WAIT 的 socket。uvicorn 設了 SO_REUSEADDR 所以綁得上，
    但探測器沒設就綁不上——於是這個「幫忙」擋住了一次合法的啟動，而且因為 `lsof` 查不到
    任何 listener，訊息裡連 PID 都印不出來。

    探測器要回答的是「**uvicorn 綁不綁得上**」，不是「這個埠乾不乾淨」。
    """
    server = socket.socket()
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]

    client = socket.create_connection(("127.0.0.1", port))
    accepted, _ = server.accept()
    server.close()
    client.close()
    accepted.close()  # 兩端都關 → 留下 TIME_WAIT

    assert _port_owner("127.0.0.1", port) is None


def test_真的有人在聽才算被佔用():
    holder = socket.socket()
    holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    holder.bind(("127.0.0.1", 0))
    holder.listen(1)
    port = holder.getsockname()[1]
    try:
        # 對方也設了 SO_REUSEADDR，但**還在 listen**——這個一定要擋下來
        assert _port_owner("127.0.0.1", port) is not None
    finally:
        holder.close()


# ── 桌面外殼：父行程死了要跟著死 ────────────────────────────────────────


def test_被孤兒化就自我了斷(monkeypatch):
    """⚠️ **實測踩到的**：桌面外殼在 FFI 邊界 abort 之後，Python 後端還活著、還佔著埠。

    外殼正常關閉時會自己收拾，但 abort / SIGKILL 不會有任何清理程式碼跑到。所以反過來
    由子行程盯著父行程——這一招不需要父行程配合。
    """
    import os
    import signal as signal_module

    from harness_core.app import server

    import threading

    killed: list[int] = []
    stop = threading.Event()

    monkeypatch.setattr(server, "_alive", lambda pid: False)
    monkeypatch.setattr(server.os, "kill", lambda pid, sig: killed.append(sig))

    thread = server._die_with_parent(pid=100, check_seconds=0.01, stop=stop)
    thread.join(timeout=2)
    stop.set()

    assert killed == [signal_module.SIGTERM]  # 不是 os._exit：讓 uvicorn 有機會收尾
    assert os.getpid()  # 這個測試沒有真的殺掉自己


def test_打包版要盯指定的行程不是父行程(monkeypatch):
    """⚠️ **只有打包版才有的 bug，實測抓到。**

    PyInstaller 的 one-file 是兩個行程：bootloader 解壓完再開一個 Python 當子行程。
    外殼死掉時被孤兒化的是 bootloader，而 Python 這一端的父行程**仍然是活著的
    bootloader**——`getppid()` 什麼都看不到，後端就永遠不會結束。
    """
    from harness_core.app import server

    import threading

    watched: list[int] = []
    stop = threading.Event()
    monkeypatch.setattr(server, "_alive", lambda pid: watched.append(pid) or True)

    thread = server._die_with_parent(pid=4242, check_seconds=0.01, stop=stop)
    thread.join(timeout=0.1)
    # ⚠️ **一定要停掉。** 這條執行緒會 SIGTERM 自己的行程；monkeypatch 一還原，
    # 下一輪就會拿真的 `_alive` 去看一個不存在的 pid，然後把 pytest 殺掉——
    # 實測就是這樣，離開碼 143 而且沒有任何失敗訊息。
    stop.set()
    thread.join(timeout=1)

    assert watched and set(watched) == {4242}  # 不是 os.getppid()
