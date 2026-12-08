"""Normalized, bounded service illustrations in the existing nullable image_url.

Only locally generated JPEG data URLs are recognized. No network or filesystem
lookup is performed, even if an old record contains an external URL.
"""
import base64
import binascii
from hashlib import sha256
from app.bot.ui_media import MAX_STORED, normalize_upload, media_bytes
from app.bot.ui_config import UIConfigError

PREFIX = 'data:image/jpeg;base64,'


def encode_image(raw: bytes) -> str:
    return PREFIX + normalize_upload(raw)['data']


def has_image(value) -> bool:
    return (type(value) is str and value.startswith(PREFIX)
            and len(PREFIX) < len(value) <= len(PREFIX) + 4*((MAX_STORED+2)//3))


def decode_image(value) -> bytes | None:
    if not has_image(value):
        return None
    try:
        encoded = value[len(PREFIX):]
        raw = base64.b64decode(encoded, validate=True)
        return media_bytes({'data': encoded, 'sha256': sha256(raw).hexdigest()})
    except (ValueError, binascii.Error, UIConfigError):
        return None
