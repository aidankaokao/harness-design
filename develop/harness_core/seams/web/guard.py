"""網址檢查：**不要讓「抓網頁」變成「掃內網」**。

模型手上有一個「給我一個網址我就去抓」的工具，而它在一台**位於使用者內網裡**的機器上
執行。所以下面這些都是它抓得到的：

* ``http://127.0.0.1:8000/api/sessions`` —— harness 自己的後端
* ``http://192.168.1.50:8000/v1/models`` —— 內網的 vLLM
* ``http://169.254.169.254/latest/meta-data/iam/...`` —— 雲端的中繼資料服務，
  上面通常掛著**整台機器的憑證**
* ``file:///etc/passwd`` —— 連網路都不用出去

這不需要模型有惡意：它讀到一份 README 裡寫著「服務跑在 localhost:8000」，就會自己
去抓來看。攻擊者也不需要碰這台機器——在網頁上寫一句話就好（見 `types.py`）。

## 檢查的是 IP，不是名字

黑名單 ``localhost`` 沒有用：``127.0.0.1``、``0.0.0.0``、``[::1]``、
``2130706433``（十進位的 127.0.0.1）、還有任何一個 A 記錄指向 127.0.0.1 的網域，
全部繞得過去。所以**先解析成 IP 再判斷**。

## ⚠️ 已知缺口：DNS rebinding

解析完之後 httpx 會自己再解析一次去連線，中間那一瞬間 DNS 可以換答案。真正的堵法是
**連到已經驗過的那個 IP**，再用 Host header 與 SNI 補回名字。要動 httpx 的 transport，
所以先記在這裡：擋得住模型自己亂逛與網頁上的一句話，擋不住為此準備的攻擊者。
"""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlsplit

from .types import WebError

ALLOWED_SCHEMES = frozenset({"http", "https"})
"""``file:`` / ``ftp:`` / ``gopher:`` 都不行。白名單而不是黑名單——新的 scheme 出現時，
黑名單是默默放行，白名單是大聲拒絕。"""

DEFAULT_PORTS = {"http": 80, "https": 443}


def check_url(raw: str, *, resolve=None) -> tuple[str, str, int]:
    """確認這個網址可以抓，並把它解析成 IP 檢查。

    :param raw: 模型給的網址。
    :param resolve: 名稱解析函式（``host -> [ip]``）；測試用的注入點。
    :returns: ``(正規化的網址, 主機名, 埠)``。
    :raises WebError: scheme 不對、沒有主機、解析不到、或指向內部位址。
    """
    parts = urlsplit(raw.strip())
    if parts.scheme.lower() not in ALLOWED_SCHEMES:
        raise WebError(f"只能抓 http / https，不能抓 '{parts.scheme or raw}'")
    host = parts.hostname
    if not host:
        raise WebError(f"網址裡沒有主機名：{raw}")
    port = parts.port or DEFAULT_PORTS[parts.scheme.lower()]

    for address in (resolve or _resolve)(host, port):
        _reject_internal(address, host)
    return parts.geturl(), host, port


def _resolve(host: str, port: int) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise WebError(f"找不到主機 {host}：{exc}") from None
    return [str(info[4][0]) for info in infos]


def _reject_internal(address: str, host: str) -> None:
    """**一個位址就否決。**

    一個名字可以同時解析出公開位址與 ``127.0.0.1``。只要「其中一個是公開的」就放行，
    等於讓攻擊者自己選要走哪一條。
    """
    try:
        ip = ipaddress.ip_address(address.split("%")[0])  # IPv6 可能帶 zone id
    except ValueError:
        raise WebError(f"看不懂 {host} 解析出來的位址：{address}") from None

    if ip.is_loopback:
        why = "本機"
    elif ip.is_private:
        why = "內網"
    elif ip.is_link_local:
        # 169.254.169.254 —— 雲端的中繼資料服務，上面掛著整台機器的憑證。
        why = "link-local（雲端中繼資料）"
    elif ip.is_reserved or ip.is_multicast or ip.is_unspecified:
        why = "保留位址"
    else:
        return
    raise WebError(f"{host} 指向{why}位址 {ip}，不允許抓取")


__all__ = ["ALLOWED_SCHEMES", "check_url"]
