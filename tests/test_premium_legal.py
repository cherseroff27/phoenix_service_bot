"""Hybrid Premium legal views preserve the existing server contracts."""
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

from app.services import legal, legal_consents, urgent_call
from test_dispatch_web import web, sign_in  # noqa: F401


def setup(web, monkeypatch):
    client, actor, _ = web
    actor.role = 'admin'
    sign_in(client)
    values = dict(legal.DEFAULT_COMPANY)
    version = NS(number=3, kind='privacy', body='Опубликованный текст', published_at=datetime.now(timezone.utc), published_by_id=1, content_hash='a'*64)
    monkeypatch.setattr(legal, 'company_data', AsyncMock(return_value=(values, 7)))
    monkeypatch.setattr(legal, 'current_version', AsyncMock(side_effect=lambda s,k: version if k=='privacy' else None))
    monkeypatch.setattr(legal, 'version_by_number', AsyncMock(return_value=version))
    monkeypatch.setattr(legal, 'activation_preview', AsyncMock(return_value=dict(record=None,ready=False,versions={},token='activation')))
    monkeypatch.setattr(legal, 'draft_data', AsyncMock(side_effect=lambda s,k: dict(kind=k, template='Черновик {{inn}}', body='Текст черновика', token='draft-token', draft_revision=2)))
    monkeypatch.setattr(legal, 'history', AsyncMock(return_value=[version]))
    monkeypatch.setattr(legal_consents, 'registry', AsyncMock(return_value=[]))
    monkeypatch.setattr(urgent_call, 'get_settings', AsyncMock(return_value=NS(fee=Decimal('1500'),revision=7)))
    return client


def test_legal_premium_navigation(web, monkeypatch):
    client=setup(web,monkeypatch)
    for path in ['/documents','/documents/company','/documents/terms','/documents/privacy','/documents/consent','/documents/events','/documents/privacy/preview']:
        page=client.get(path)
        assert page.status_code==200
        assert 'premium/legal.css' in page.text and 'class="legal-nav"' in page.text
        assert all(f'href="/documents/{k}"' in page.text for k in ('terms','privacy','consent','company','events'))
    assert '1 / 3' in client.get('/documents').text


def test_company_fields_and_guard(web, monkeypatch):
    page=setup(web,monkeypatch).get('/documents/company').text
    assert all(page.count(f'name="{key}"')==1 for key in legal.FIELDS)
    assert 'name="revision" value="7"' in page and 'data-legal-guard' in page


def test_materials_note_not_part_of_saved_document(web, monkeypatch):
    client=setup(web,monkeypatch)
    page=client.get('/documents/privacy').text
    assert 'Фото и видео заявок' in page and 'Черновик {{inn}}</textarea>' in page
    assert 'Фото и видео заявок' not in client.get('/documents/consent').text
    public=client.get('/legal/privacy/3').text
    assert 'Опубликованный текст' in public and 'Фото и видео заявок' not in public and 'Черновик' not in public


def test_preview_retains_confirm_and_token(web, monkeypatch):
    page=setup(web,monkeypatch).get('/documents/privacy/preview').text
    assert 'action="/documents/privacy/publish"' in page
    assert 'name="expected_token" value="draft-token"' in page
    assert 'name="confirmed" value="yes" required' in page
    assert 'Текст черновика' in page and 'учитывает фотографии и видео' in page


def test_fee_summary_and_existing_form_contract(web, monkeypatch):
    client=setup(web,monkeypatch)
    page=client.get('/urgent-call').text
    assert 'Опция доступна' in page and '1500 ₽' in page and 'name="revision" value="7"' in page
    assert 'name="fee"' in page and 'data-legal-guard' in page
    monkeypatch.setattr(urgent_call,'get_settings',AsyncMock(return_value=None))
    page=client.get('/urgent-call').text
    assert 'Опция отключена' in page and 'name="revision" value="0"' in page
