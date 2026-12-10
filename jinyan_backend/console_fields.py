"""Shared console form validation."""
from flask import abort, request


def data():
    request.max_content_length = 32768
    body = request.get_json()
    if not isinstance(body, dict):
        abort(400, "请提交有效的配置数据。")
    return body


def field(body, key, limit, *, required=True):
    value = body.get(key, "")
    if not isinstance(value, str) or len(value.strip()) > limit or (required and not value.strip()):
        raise ValueError(f"{key} 格式不正确或超出允许长度。")
    return value.strip()


def flag(body, key):
    value = body.get(key)
    if type(value) is not bool:
        raise ValueError(f"{key} 配置无效。")
    return value
