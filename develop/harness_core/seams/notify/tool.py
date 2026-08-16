"""[Consumer] 模型看得到的 ``notify`` 工具。

⚠️ **預設不進全域工具集。** notify 是少數會把東西**送出系統之外**的工具，而工具只要
在手邊模型就會用——實測時它為了回報一個自己搞出來的路徑錯誤，主動發了兩封通知。
本機收件匣無害，接上真的 SMTP 就是自作主張的信寄出去了。

所以它改成**要被明確授權才註冊**：排程 job 在 ``allow`` 裡寫了 ``notify``，
``plugins/unattended.py`` 才把它註冊進那個 agent 的 scope。互動對話要用的話，
是部署層的一個明確選擇（``AppConfig.notify_tool``）。

> 這跟預先授權是同一條線：**無人值守的 turn 需要輸出裝置，互動的 turn 有使用者**。
"""

from __future__ import annotations

from typing import Any

from ...core.context import Context, plugin
from ...core.tools import define_tool, text_content
from ...core.tools.schema import object_schema
from ..world import WorldError
from .registry import NotifyRegistry
from .types import NotifyError, Notification

MAX_BODY_CHARS = 20000
"""內文上限。

不是為了省空間，是**為了讓失敗發生在這裡**：模型把整份 CSV 貼進內文，SMTP 那端才拒絕
的話，錯誤訊息會是一句看不懂的協定錯誤，而且是在無人值守的清晨五點。
"""


def _channel_schema(notify: NotifyRegistry) -> Any:
    """把管道名稱做成 ``enum``。

    比只寫在描述裡強：模型拼錯名字時，enum 讓它在**產生參數的當下**就被約束，而不是
    等到工具回一句「沒有這條管道」才重試一輪。
    """
    return {
        "type": "string",
        "description": "要用哪一條管道",
        "enum": list(notify.channels()),
    }


def notify_tool(notify: NotifyRegistry, world: Any):
    """建一個 ``notify`` 工具定義。

    公開它是因為**授權它的人不是註冊它的人**：排程的預先授權政策
    （``plugins/unattended.py``）要把它註冊進 job agent 自己的 scope。

    :param notify: 管道註冊表。
    :param world: 執行世界，用來把附件路徑框在工作區內。
    :returns: 工具定義。
    """
    async def run(args: Any, _ctx: Any) -> Any:
        body = str(args.get("body") or "")
        if len(body) > MAX_BODY_CHARS:
            raise NotifyError(
                f"內文 {len(body)} 字，超過上限 {MAX_BODY_CHARS}。"
                "長內容請先寫成檔案再用 attachments 附上。"
            )

        raw = args.get("attachments") or []
        try:
            # 附件路徑一律過工作區——不然模型附一個 /etc/passwd 就把它寄出去了。
            resolved = tuple(str(world.resolve(one)) for one in raw)
        except WorldError as exc:
            raise NotifyError(str(exc)) from exc

        receipt = await notify.send(
            str(args["channel"]),
            Notification(
                subject=str(args.get("subject") or ""),
                body=body,
                attachments=tuple(str(one) for one in raw),
            ),
            resolved,
        )
        return {"channel": str(args["channel"]), "receipt": receipt}

    return define_tool(
        name="notify",
        description=(
            "透過一條已設定好的管道送出通知。收件人是管道的設定，不由你指定。\n"
            "可用的管道：\n"
            + "\n".join(f"- {name}：{what}" for name, what in notify.describe().items())
        ),
        parameters=object_schema(
            {
                "channel": _channel_schema(notify),
                "subject": {"type": "string", "description": "主旨，一行"},
                "body": {"type": "string", "description": "內文"},
                "attachments": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "要附上的檔案，工作區內的相對路徑",
                },
            },
            required=["channel", "subject", "body"],
        ),
        output_schema=object_schema(
            {"channel": {"type": "string"}, "receipt": {"type": "string"}},
            required=["channel", "receipt"],
        ),
        execute=run,
        render=lambda _args, value: text_content(value["receipt"]),
        # 刻意**不**宣告可並行：送通知有外部副作用，兩則一起送的順序不可控。
    )


@plugin("tools", "notify", "world")
def notify_tool_plugin(ctx: Context, config: Any = None) -> None:
    """把 ``notify`` 掛成**全域**工具——互動對話也能用。

    ⚠️ 這不是預設行為，見模組開頭。掛上去就等於「模型隨時可以往外送東西」。

    ⚠️ **管道清單在註冊當下就固定進 schema 了**（`enum` 與描述）。執行期加管道要跟著
    重掛這個工具——跟 ``plugins/llm_routes.py`` 同一個問題。

    :param ctx: 這個插件的 context。
    :param config: 沒有用到。
    """
    if not ctx.notify.channels():
        # 一條管道都沒有還註冊工具，模型會拿到一個 enum 是空陣列的參數，然後每次
        # 呼叫都失敗。缺設定就大聲一點——但不是致命的，harness 照常跑。
        return
    ctx.tools.register(notify_tool(ctx.notify, ctx.world))


__all__ = ["MAX_BODY_CHARS", "notify_tool", "notify_tool_plugin"]
