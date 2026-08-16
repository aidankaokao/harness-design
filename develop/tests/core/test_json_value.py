import math

import pytest

from harness_core.core.json_value import NotJsonError, is_json_value, snapshot_json


def test_接受無損的_json():
    value = {"a": [1, 2.5, "x", True, None], "b": {"c": {}}}

    assert snapshot_json(value) == value


def test_快照是深拷貝():
    original = {"items": [{"n": 1}]}
    snapshot = snapshot_json(original)

    original["items"][0]["n"] = 999

    # 呼叫端事後改自己那份，不該動到已經進 log 的資料
    assert snapshot["items"][0]["n"] == 1


def test_拒絕_nan_與_infinity():
    for bad in (float("nan"), math.inf, -math.inf):
        with pytest.raises(NotJsonError):
            snapshot_json({"v": bad})


def test_拒絕_tuple():
    with pytest.raises(NotJsonError) as exc:
        snapshot_json({"v": (1, 2)})

    # 讀回來會變 list，不是無損
    assert "tuple" in str(exc.value)


def test_拒絕非字串的_dict_key():
    with pytest.raises(NotJsonError):
        snapshot_json({1: "x"})


def test_拒絕自訂物件():
    class Thing:
        pass

    with pytest.raises(NotJsonError):
        snapshot_json({"v": Thing()})


def test_拒絕循環參照():
    a: dict = {}
    a["self"] = a

    with pytest.raises(NotJsonError) as exc:
        snapshot_json(a)

    assert "循環" in str(exc.value)


def test_錯誤訊息指出路徑():
    with pytest.raises(NotJsonError) as exc:
        snapshot_json({"outer": {"inner": [0, set()]}})

    assert "$.outer.inner[1]" in str(exc.value)


def test_bool_不會被當成_int():
    assert snapshot_json(True) is True
    assert snapshot_json(1) == 1


def test_is_json_value():
    assert is_json_value({"a": 1})
    assert not is_json_value({"a": {1, 2}})
