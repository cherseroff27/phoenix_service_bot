from io import BytesIO
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from app.services import dispatch, request_materials as media
from test_dispatch_web import web, sign_in  # noqa: F401


def jpeg(width=1600, height=800):
    with BytesIO() as output:
        Image.new('RGB', (width,height), '#b94a16').save(output, 'JPEG')
        return output.getvalue()


def test_thumbnail_dimensions_and_original():
    data=jpeg()
    result=media.photo_thumbnail(data)
    with Image.open(BytesIO(result)) as img:
        assert img.format=='JPEG' and img.size==(480,240) and not img.getexif()
    with Image.open(BytesIO(data)) as img:
        assert img.size==(1600,800)


def test_thumbnail_rejects_invalid_jpeg():
    with pytest.raises(media.MaterialError):
        media.photo_thumbnail(b'\xff\xd8\xffnot-an-image\xff\xd9')


def test_thumbnail_bounded_resolution():
    # Header only: no allocation of the claimed pixel array.
    data=bytearray(jpeg(10,10)); pos=data.index(b'\xff\xc0')
    data[pos+5:pos+9]=b'\x13\x89\x13\x89' # 5001 x 5001
    with pytest.raises(media.MaterialError):
        media.photo_thumbnail(bytes(data))


@pytest.fixture
def with_materials(web,monkeypatch):
    client,employee,_=web
    original=dispatch.request_detail
    items=[dict(kind='photo',file_id='opaque_photo',unique_id='unique_photo',size=1000),dict(kind='video',file_id='opaque_video',unique_id='unique_video',size=2000)]
    async def detail(session,request_id):
        row,history=await original(session,request_id)
        if row: row[0].materials=items
        return row,history
    monkeypatch.setattr(dispatch,'request_detail',detail)
    data=jpeg()
    download=AsyncMock(return_value=(data,'image/jpeg','photo.jpg'))
    monkeypatch.setattr(media,'download',download)
    return client,employee,download,data,items


def test_gallery_markup_and_asset_loading(with_materials):
    client,*_=with_materials
    sign_in(client)
    page=client.get('/requests/42'); html=page.text
    assert 'data-material-gallery' in html and 'data-material-kind="video"' in html
    assert 'src="/requests/42/materials/1?thumbnail=1"' in html
    assert 'href="/requests/42/materials/2"' in html
    assert '/materials/2?thumbnail=1' not in html
    assert 'opaque_photo' not in html and 'opaque_video' not in html
    for path in ['/requests','/requests/42']:
        response=client.get(path)
        assert 'premium/material-gallery.js' in response.text and 'premium/material-gallery.css' in response.text
        assert "default-src 'self'" in response.headers['content-security-policy']


def test_thumbnail_access_and_original(with_materials):
    client,employee,download,data,items=with_materials
    path='/requests/42/materials/1'
    assert client.get(path+'?thumbnail=1').status_code==403
    download.assert_not_awaited()
    sign_in(client)
    thumb=client.get(path+'?thumbnail=1')
    assert thumb.status_code==200 and thumb.headers['content-type']=='image/jpeg'
    assert thumb.headers['cache-control']=='no-store' and 'preview.jpg' in thumb.headers['content-disposition']
    assert thumb.headers['x-content-type-options']=='nosniff'
    with Image.open(BytesIO(thumb.content)) as img: assert img.size==(480,240)
    assert client.get(path).content==data
    assert client.get('/requests/42/materials/2?thumbnail=1').status_code==404
    assert client.get('/requests/43/materials/1?thumbnail=1').status_code==404
    assert download.await_count==2
    employee.is_active=False
    assert client.get(path+'?thumbnail=1').status_code==403


def test_thumbnail_failure_no_secret(with_materials):
    client,_,download,*_=with_materials
    sign_in(client)
    download.side_effect=RuntimeError('token-secret')
    result=client.get('/requests/42/materials/1?thumbnail=1')
    assert result.status_code==502 and 'token-secret' not in result.text
