"""Bounded raster uploads stored inside the draft, never external URLs or raw files."""
import base64
import binascii
from hashlib import sha256
from io import BytesIO

from PIL import Image, ImageOps, UnidentifiedImageError

MEDIA_SLOTS = {'home': 'Главное меню', 'catalog.root': 'Направления каталога', 'contact': 'Связь с сервисом'}
MAX_UPLOAD = 2 * 1024 * 1024
MAX_STORED = 400 * 1024
MAX_PIXELS = 4_000_000
MAX_SIDE = 1280


def normalize_upload(raw):
    from app.bot.ui_config import UIConfigError
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_UPLOAD:
        raise UIConfigError('Размер файла должен быть не более 2 МиБ.')
    try:
        with Image.open(BytesIO(raw), formats=['JPEG', 'PNG', 'WEBP']) as source:
            if source.width * source.height > MAX_PIXELS or getattr(source, 'n_frames', 1) != 1:
                raise UIConfigError('Нужно статическое изображение размером до 4 мегапикселей.')
            source.load()
            image = ImageOps.exif_transpose(source).convert('RGBA')
            image.thumbnail((MAX_SIDE, MAX_SIDE))
            clean = Image.new('RGB', image.size, 'white')
            clean.paste(image, mask=image.getchannel('A'))
            for quality in (85, 72, 58, 44):
                out = BytesIO()
                clean.save(out, format='JPEG', quality=quality, optimize=True)
                data = out.getvalue()
                if len(data) <= MAX_STORED:
                    return {'data': base64.b64encode(data).decode('ascii'), 'sha256': sha256(data).hexdigest()}
            raise UIConfigError('Изображение слишком сложное. Уменьшите его размер.')
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError, UnidentifiedImageError) as exc:
        if isinstance(exc, UIConfigError):
            raise
        raise UIConfigError('Не удалось прочитать изображение JPEG, PNG или WebP.') from exc


def media_bytes(item):
    from app.bot.ui_config import UIConfigError, _keys
    _keys(item, ('data', 'sha256'))
    encoded = item['data']
    if type(encoded) is not str or len(encoded) > 4 * ((MAX_STORED + 2) // 3):
        raise UIConfigError('Недопустимый размер медиаматериала.')
    try:
        raw = base64.b64decode(encoded, validate=True)
        if not 0 < len(raw) <= MAX_STORED or sha256(raw).hexdigest() != item['sha256']:
            raise ValueError('Invalid length or digest')
        with Image.open(BytesIO(raw), formats=['JPEG']) as image:
            if image.mode != 'RGB' or max(image.size) > MAX_SIDE or getattr(image, 'n_frames', 1) != 1:
                raise ValueError('Invalid dimensions or mode')
            image.load()
        return raw
    except (ValueError, OSError, binascii.Error, Image.DecompressionBombError) as exc:
        raise UIConfigError('Недопустимый медиаматериал.') from exc


def validate_media(data):
    from app.bot.ui_config import UIConfigError
    if type(data) is not dict or not set(data) <= set(MEDIA_SLOTS):
        raise UIConfigError('Неизвестное место размещения изображения.')
    for item in data.values():
        media_bytes(item)


def update_media(config, key, raw=None):
    from app.bot.ui_config import validate_config, UIConfigError
    if key not in MEDIA_SLOTS:
        raise UIConfigError('Неизвестное место размещения изображения.')
    result = validate_config(config)
    images = result.setdefault('media', {})
    if raw is None:
        images.pop(key, None)
    else:
        images[key] = normalize_upload(raw)
    if not images:
        result.pop('media', None)
    return validate_config(result)
