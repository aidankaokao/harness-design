"""強制執行的 JSON Schema 子集。

模型產生的參數、subagent 與 MCP 帶進來的 schema，都要在信任它們之前先驗過。

**不支援的關鍵字一律拒絕，不是接受了然後不強制執行**——後者會讓作者以為自己宣告的
約束有生效。這是 fail-loud 的一種：寧可過度拒絕（不方便），也不要靜默地放行一個
沒被檢查的值（災難）。

Python 沒有 TypeScript 那種型別層推導，所以這裡刻意**不做**作者面的 schema DSL——
直接寫 JSON Schema dict 就好。有價值的是驗證，不是包裝。
"""

from __future__ import annotations

from typing import Any, Iterable

from ..json_value import JsonValue

_TYPES = frozenset(
    {"object", "array", "string", "number", "integer", "boolean", "null"}
)
_KEYWORDS = frozenset(
    {
        "type",
        "oneOf",
        "properties",
        "required",
        "additionalProperties",
        "items",
        "enum",
        "const",
        "description",
        "title",
        "default",
        "examples",
    }
)


class JsonSchemaError(ValueError):
    """schema 本身不在支援的子集裡。"""


class ValidationError(ValueError):
    """一個值不符合它的 schema。"""


def assert_supported_schema(node: Any, *, path: str = "$") -> None:
    """檢查一份 schema 是否落在強制執行的子集裡。

    :param node: 候選 schema 節點。
    :param path: 錯誤訊息用的位置。
    :raises JsonSchemaError: 有不支援的關鍵字或無效的組合。
    """
    if not isinstance(node, dict):
        raise JsonSchemaError(f"{path}: schema 節點必須是物件")

    unknown = set(node) - _KEYWORDS
    if unknown:
        raise JsonSchemaError(f"{path}: 不支援的關鍵字 {sorted(unknown)}")

    node_type = node.get("type")
    if node_type is not None and node_type not in _TYPES:
        raise JsonSchemaError(f"{path}: 不支援的 type '{node_type}'")

    if "oneOf" in node:
        branches = node["oneOf"]
        if not isinstance(branches, list) or len(branches) < 2:
            raise JsonSchemaError(f"{path}.oneOf: 至少需要兩個分支")
        for index, branch in enumerate(branches):
            assert_supported_schema(branch, path=f"{path}.oneOf[{index}]")

    properties = node.get("properties")
    if properties is not None:
        if node_type != "object":
            raise JsonSchemaError(f"{path}: properties 只能用在 type 'object'")
        if not isinstance(properties, dict):
            raise JsonSchemaError(f"{path}.properties: 必須是物件")
        for key, child in properties.items():
            assert_supported_schema(child, path=f"{path}.properties.{key}")

    required = node.get("required")
    if required is not None:
        if not isinstance(required, list):
            raise JsonSchemaError(f"{path}.required: 必須是陣列")
        declared = set(properties or ())
        missing = [name for name in required if name not in declared]
        if missing:
            raise JsonSchemaError(
                f"{path}.required: {missing} 沒有出現在 properties 裡"
            )

    items = node.get("items")
    if items is not None:
        if node_type != "array":
            raise JsonSchemaError(f"{path}: items 只能用在 type 'array'")
        assert_supported_schema(items, path=f"{path}.items")

    for keyword in ("enum", "const"):
        if keyword in node:
            values = node[keyword] if keyword == "enum" else [node[keyword]]
            if keyword == "enum" and not isinstance(node["enum"], list):
                raise JsonSchemaError(f"{path}.enum: 必須是陣列")
            for value in values:
                if not isinstance(value, (str, int, float, bool)) and value is not None:
                    raise JsonSchemaError(
                        f"{path}.{keyword}: 只支援純量（字串、數字、布林、null）"
                    )


def assert_object_schema(node: Any, *, path: str = "$") -> dict[str, Any]:
    """檢查一份 schema 且要求它以物件為根。

    工具參數必須是物件根——模型的 function calling 協定就是這樣定的。

    :param node: 候選 schema。
    :param path: 錯誤訊息用的位置。
    :returns: 同一份 schema。
    :raises JsonSchemaError: 不在子集裡，或根不是物件。
    """
    assert_supported_schema(node, path=path)
    if node.get("type") != "object":
        raise JsonSchemaError(f"{path}: 根節點必須是 type 'object'")
    return node


def validate(value: Any, schema: dict[str, Any], *, path: str = "$") -> None:
    """檢查一個值符不符合 schema。

    :param value: 要檢查的值。
    :param schema: 已經通過 :func:`assert_supported_schema` 的 schema。
    :param path: 錯誤訊息用的位置。
    :raises ValidationError: 不符合；訊息會指出出問題的路徑。
    """
    if "oneOf" in schema:
        matched = 0
        for branch in schema["oneOf"]:
            try:
                validate(value, branch, path=path)
            except ValidationError:
                continue
            matched += 1
        if matched != 1:
            raise ValidationError(f"{path}: 必須剛好符合一個 oneOf 分支（符合了 {matched} 個）")
        return

    if "const" in schema and value != schema["const"]:
        raise ValidationError(f"{path}: 必須是 {schema['const']!r}")

    if "enum" in schema and value not in schema["enum"]:
        raise ValidationError(f"{path}: 必須是 {schema['enum']!r} 其中之一")

    node_type = schema.get("type")
    if node_type is None:
        return  # 沒有約束的節點：任何無損 JSON 值都可以

    if not _matches_type(value, node_type):
        raise ValidationError(
            f"{path}: 需要 {node_type}，收到 {type(value).__name__}"
        )

    if node_type == "object":
        properties = schema.get("properties") or {}
        for name in schema.get("required") or ():
            if name not in value:
                raise ValidationError(f"{path}: 缺少必要欄位 '{name}'")
        if schema.get("additionalProperties") is False:
            extra = set(value) - set(properties)
            if extra:
                raise ValidationError(f"{path}: 不允許的額外欄位 {sorted(extra)}")
        for name, child in properties.items():
            if name in value:
                validate(value[name], child, path=f"{path}.{name}")

    elif node_type == "array":
        items = schema.get("items")
        if items is not None:
            for index, item in enumerate(value):
                validate(item, items, path=f"{path}[{index}]")


def _matches_type(value: Any, node_type: str) -> bool:
    if node_type == "null":
        return value is None
    if node_type == "boolean":
        return isinstance(value, bool)
    if node_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if node_type == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if node_type == "string":
        return isinstance(value, str)
    if node_type == "array":
        return isinstance(value, list)
    if node_type == "object":
        return isinstance(value, dict)
    return False


def object_schema(
    properties: dict[str, JsonValue],
    *,
    required: Iterable[str] = (),
    additional: bool = True,
) -> dict[str, Any]:
    """建一個物件根的參數 schema（省得每次手寫樣板）。

    :param properties: 屬性名稱對應到它們的 schema。
    :param required: 必填的屬性名稱。
    :param additional: 是否允許未宣告的欄位。
    :returns: 已驗過的 schema。
    """
    schema: dict[str, Any] = {
        "type": "object",
        "properties": dict(properties),
        "additionalProperties": additional,
    }
    required_list = list(required)
    if required_list:
        schema["required"] = required_list
    assert_object_schema(schema)
    return schema


__all__ = [
    "JsonSchemaError",
    "ValidationError",
    "assert_object_schema",
    "assert_supported_schema",
    "object_schema",
    "validate",
]
