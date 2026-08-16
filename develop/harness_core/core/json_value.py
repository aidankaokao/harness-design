"""無損 JSON 的驗證與快照。

session log 是持久的真相來源，所以壞資料必須**在寫入點就爆**，而不是拖到 backend
flush 才爆——那時候已經沒有 stack trace 可以指認是誰寫的了。

「無損」的定義是 ``load(save(x)) == x``。所以 ``tuple`` 被拒絕（回來會變 ``list``）、
``NaN``/``Infinity`` 被拒絕（不是合法 JSON）、非字串的 dict key 被拒絕（回來會變字串）。
"""

from __future__ import annotations

import math
from typing import Any, Union

JsonValue = Union[None, bool, int, float, str, list["JsonValue"], dict[str, "JsonValue"]]
"""一個無損的 JSON 值。"""


class NotJsonError(TypeError):
    """某個值無法無損地轉成 JSON。"""


def snapshot_json(value: Any, *, _path: str = "$") -> JsonValue:
    """一次遞迴同時驗證並深拷貝。

    驗證與拷貝走同一趟，所以一個有狀態的 getter 無法「給驗證看一個值、給儲存另一個
    值」。回傳的是全新的結構，呼叫端事後改自己那份不會動到 log。

    :param value: 候選值。
    :returns: 已驗證的深拷貝。
    :raises NotJsonError: 這個值無法無損地轉成 JSON；訊息會指出出問題的路徑。
    """
    return _snapshot(value, _path, set())


def is_json_value(value: Any) -> bool:
    """這個值能不能無損地轉成 JSON。

    :param value: 候選值。
    :returns: 可以為 ``True``。
    """
    try:
        snapshot_json(value)
    except NotJsonError:
        return False
    return True


def _snapshot(value: Any, path: str, seen: set[int]) -> JsonValue:
    # bool 是 int 的子類，必須先判
    if value is None or isinstance(value, (bool, str)):
        return value

    if isinstance(value, int):
        return value

    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            raise NotJsonError(f"{path}: {value!r} 不是合法的 JSON 數值")
        return value

    if isinstance(value, list):
        if id(value) in seen:
            raise NotJsonError(f"{path}: 循環參照")
        seen.add(id(value))
        try:
            return [_snapshot(v, f"{path}[{i}]", seen) for i, v in enumerate(value)]
        finally:
            seen.discard(id(value))

    if isinstance(value, dict):
        if id(value) in seen:
            raise NotJsonError(f"{path}: 循環參照")
        seen.add(id(value))
        try:
            out: dict[str, JsonValue] = {}
            for key, item in value.items():
                if not isinstance(key, str):
                    raise NotJsonError(
                        f"{path}: dict 的 key 必須是 str，收到 {type(key).__name__}"
                    )
                out[key] = _snapshot(item, f"{path}.{key}", seen)
            return out
        finally:
            seen.discard(id(value))

    if isinstance(value, tuple):
        raise NotJsonError(f"{path}: tuple 讀回來會變成 list，請直接用 list")

    raise NotJsonError(f"{path}: {type(value).__name__} 無法無損地轉成 JSON")


__all__ = ["JsonValue", "NotJsonError", "is_json_value", "snapshot_json"]
