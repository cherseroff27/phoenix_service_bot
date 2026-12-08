"""Preview revision guards, without Docker or a database connection."""
import pytest

from scripts import run_bot_ui_preview as preview
from scripts import rehearse_migration as rehearsal


@pytest.mark.parametrize(('source', 'expected'), [
    ('20261207_04', ['20261208_01', '20261208_02']),
    ('20261208_01', ['20261208_02']),
    ('20261208_02', []),
])
def test_preview_migration_path(source, expected):
    assert preview.validate_preview_path(rehearsal.ROOT / 'alembic.ini', source) == expected


def test_preview_rejects_unsupported_source():
    with pytest.raises(RuntimeError, match='Expected local source revision'):
        preview.validate_preview_path(rehearsal.ROOT / 'alembic.ini', '20261207_03')


def test_preview_rejects_stale_target_even_when_source_matches(monkeypatch):
    monkeypatch.setattr(preview, 'TARGET', '20261208_01')
    with pytest.raises(RuntimeError, match='single candidate head'):
        preview.validate_preview_path(rehearsal.ROOT / 'alembic.ini', '20261208_01')
