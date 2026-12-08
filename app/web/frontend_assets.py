"""Pinned, local frontend assets. Runtime never downloads packages."""
import hashlib
import json
from pathlib import Path

VENDOR = Path(__file__).resolve().parent / 'static' / 'premium' / 'vendor'
ICONS = ('flame', 'layout-grid', 'circle-help', 'grip-vertical', 'check', 'lock',
         'arrow-up', 'arrow-down', 'x', 'calendar-days', 'clipboard-list', 'settings')
PACKAGES = {
    'bootstrap': ('5.3.8', {'dist/css/bootstrap-grid.min.css': 'bootstrap-grid.min.css', 'LICENSE': 'bootstrap.LICENSE.txt'}),
    'sortablejs': ('1.15.7', {'Sortable.min.js': 'Sortable.min.js', 'LICENSE': 'sortablejs.LICENSE.txt'}),
    'lucide-static': ('0.468.0', {**{f'icons/{name}.svg': f'icons/{name}.svg' for name in ICONS}, 'LICENSE': 'lucide.LICENSE.txt'}),
}
EXPECTED = {dest for _, members in PACKAGES.values() for dest in members.values()}
VERSIONS = {name: version for name, (version, _) in PACKAGES.items()}


def verified_assets(root=VENDOR):
    """Fail closed for missing or changed assets. Manifest is part of trusted source."""
    try:
        if root.is_symlink():
            return False
        manifest = json.loads((root / 'manifest.json').read_text(encoding='utf-8'))
        if manifest['versions'] != VERSIONS or set(manifest['sha256']) != EXPECTED:
            return False
        for name in EXPECTED:
            path = root / name
            if path.is_symlink() or any(p.is_symlink() for p in path.parents if p != root.parent):
                return False
            if not path.is_file() or path.stat().st_size > 1024 * 1024:
                return False
            if hashlib.sha256(path.read_bytes()).hexdigest() != manifest['sha256'][name]:
                return False
        return True
    except (OSError, ValueError, TypeError, KeyError):
        return False
