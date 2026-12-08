"""Bounded Telegram media references belonging to a single confirmed request.

No tokens, file URLs or client-supplied filenames are stored. Download access
must be checked by the web route before resolving a reference with Telegram.
"""
from io import BytesIO
import re

MAX_FILES = 5
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_TOTAL_BYTES = 50 * 1024 * 1024


class MaterialError(ValueError):
    pass


def validate_materials(items):
    if type(items) is not list or len(items) > MAX_FILES:
        raise MaterialError('Можно прикрепить не более пяти файлов.')
    result, seen, total = [], set(), 0
    for item in items:
        if type(item) is not dict or set(item) != {'kind', 'file_id', 'unique_id', 'size'}:
            raise MaterialError('Некорректное вложение.')
        kind, file_id, unique_id, size = (item[k] for k in ('kind', 'file_id', 'unique_id', 'size'))
        if kind not in ('photo', 'video') or any(type(v) is not str or not re.fullmatch(r'[A-Za-z0-9_-]{1,512}', v) for v in (file_id, unique_id)):
            raise MaterialError('Некорректное вложение.')
        if type(size) is not int or not 0 < size <= MAX_FILE_BYTES:
            raise MaterialError('Размер каждого файла должен быть не более 20 МиБ.')
        if unique_id in seen:
            raise MaterialError('Этот файл уже прикреплён.')
        seen.add(unique_id)
        total += size
        if total > MAX_TOTAL_BYTES:
            raise MaterialError('Общий размер вложений не должен превышать 50 МиБ.')
        result.append(dict(item))
    return result


def from_message(message):
    if message.photo:
        media = message.photo[-1]
        kind = 'photo'
    elif message.video:
        media = message.video
        kind = 'video'
        if media.mime_type not in (None, 'video/mp4'):
            raise MaterialError('Отправьте видео в формате MP4 обычным видео, не документом.')
    else:
        raise MaterialError('Отправьте фотографию или видео MP4, не документ.')
    return validate_materials([dict(kind=kind, file_id=media.file_id,
        unique_id=media.file_unique_id, size=media.file_size)])[0]


def public_items(items):
    """Never include opaque Telegram identifiers in HTML."""
    return [dict(index=i, kind=item['kind'], size=item['size'])
            for i, item in enumerate(validate_materials(items), 1)]


class BoundedBuffer(BytesIO):
    def write(self, data):
        if self.tell() + len(data) > MAX_FILE_BYTES:
            raise MaterialError('Файл превышает ограничение загрузки.')
        return super().write(data)


def verify_content(kind, data):
    if not data or len(data) > MAX_FILE_BYTES:
        raise MaterialError('Материал недоступен.')
    if kind == 'photo' and data.startswith(b'\xff\xd8\xff') and data.endswith(b'\xff\xd9'):
        return 'image/jpeg', 'photo.jpg'
    if kind == 'video' and len(data) >= 16 and data[4:8] == b'ftyp' and 8 <= int.from_bytes(data[:4], 'big') <= len(data):
        return 'video/mp4', 'video.mp4'
    raise MaterialError('Неподдерживаемый формат материала.')


async def download(item):
    """Use the configured bot only, never redirect the browser to Telegram."""
    from aiogram import Bot
    from app.config import get_settings
    item = validate_materials([item])[0]
    token = get_settings().bot_token.get_secret_value().strip()
    if not token:
        raise MaterialError('Материал временно недоступен.')
    async with Bot(token=token) as bot:
        remote = await bot.get_file(item['file_id'])
        if (not remote.file_path or remote.file_size is None or
                not 0 < remote.file_size <= MAX_FILE_BYTES):
            raise MaterialError('Материал временно недоступен.')
        with BoundedBuffer() as buf:
            await bot.download_file(remote.file_path, destination=buf, timeout=30, seek=False)
            data = buf.getvalue()
    mime, name = verify_content(item['kind'], data)
    return data, mime, name


def photo_thumbnail(data):
    """Produce a bounded, metadata-free JPEG preview, never store the original."""
    from PIL import Image, ImageOps
    verify_content('photo', data)
    try:
        with Image.open(BytesIO(data), formats=['JPEG']) as image:
            if image.width * image.height > 24_000_000:
                raise MaterialError('Слишком большое разрешение фотографии.')
            image.draft('RGB', (480, 480))
            preview = ImageOps.exif_transpose(image)
            preview.thumbnail((480, 480), Image.Resampling.LANCZOS)
            with BytesIO() as output:
                preview.convert('RGB').save(output, format='JPEG', quality=82, optimize=True)
                return output.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise MaterialError('Миниатюра недоступна.') from exc
