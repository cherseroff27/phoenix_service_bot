import json
from unittest.mock import AsyncMock

from app.bot import ui_config as ui, wizard_screens as wizard
from app.bot.ui_registry import REGISTRY, defaults
from app.bot.ui_layout import default_composition
from app.bot.ui_runtime import apply_screen
from app.bot.ui_simulator import build_simulation
from app.services import bot_ui
from test_dispatch_web import web, sign_in, csrf  # noqa: F401


def test_studio_editor_routes_and_native_form(web, monkeypatch):
    client, employee, _ = web
    cfg = ui.default_config()
    monkeypatch.setattr(bot_ui, 'get_draft', AsyncMock(return_value=bot_ui.Draft(0, cfg)))
    assert client.get('/bot-ui').status_code == 303
    sign_in(client)
    assert client.get('/bot-ui').status_code == 403
    employee.role = 'admin'
    for key in ['home', *REGISTRY]:
        page = client.get('/bot-ui' if key == 'home' else '/bot-ui/screens/'+key)
        assert page.status_code == 200
        for token in ('data-studio-pane="registry"', 'data-studio-pane="canvas"', 'data-studio-pane="properties"', 'form="studio-editor"', 'data-undo', 'data-redo', 'data-screen-search', 'data-ui-editor'):
            assert token in page.text
        assert 'name="revision" value="0"' in page.text
        assert csrf(page)
        assert 'data-spec=' in page.text
    assert client.get('/static/premium/studio.css').status_code == 200
    assert client.get('/static/bot-ui.js').status_code == 200


def test_materials_screen_preserves_actions_and_dynamic_limits():
    entry = REGISTRY['order.materials']
    values = defaults(entry)
    values.update(heading='Материалы объекта', remove='Убрать последний', clear='Удалить всё')
    cfg = ui.update_screen(ui.default_config(), entry.key, values, [[['clear', 'remove']]])
    for items in ([], [{'kind':'photo'}], [{'kind':'photo'}, {'kind':'video'}]):
        original = wizard.materials_screen('f'*32, items)
        styled = apply_screen(original, cfg)
        assert styled.text == original.text.replace('📎 Сопроводительные материалы', 'Материалы объекта', 1)
        assert sorted(b.action.value for row in styled.rows for b in row) == sorted(b.action.value for row in original.rows for b in row)
        assert len(styled.rows) == (3 if items else 2)
        if items:
            assert [b.text for b in styled.rows[1]] == ['Удалить всё','Убрать последний']
        assert 'До 5 файлов, до 20 МиБ каждый и 50 МиБ суммарно.' in styled.text
    assert ui.validate_config(ui.default_config()) == ui.default_config()


def test_materials_screen_is_configurable_in_both_simulator_variants():
    entry = REGISTRY['order.materials']
    values = {**defaults(entry), 'heading':'Фото объекта'}
    cfg = ui.update_screen(ui.default_config(), entry.key, values, default_composition(entry))
    for paid in (True, False):
        graph = build_simulation(cfg, paid_enabled=paid)
        for suffix in ('', '.sample'):
            node = graph['nodes']['order.new.materials.normal'+suffix]
            assert node['screen'] == entry.key
            assert node['text'].startswith('Фото объекта\n')
            assert 'Прикреплено: '+('1/5' if suffix else '0/5') in node['text']
