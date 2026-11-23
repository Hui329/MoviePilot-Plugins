"""Validate metadata and package only this plugin's source and documentation."""
from __future__ import annotations

import ast
import hashlib
import json
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / 'plugins.v3/completed115transfer'


def main() -> None:
    """Build a portable source ZIP, without dependencies, state or reference caches."""
    metadata = json.loads((ROOT / 'package.v3.json').read_text(encoding='utf-8'))['Completed115Transfer']
    tree = ast.parse((PLUGIN / '__init__.py').read_text(encoding='utf-8'))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'Completed115Transfer')
    fields = {n.targets[0].id: ast.literal_eval(n.value) for n in cls.body if isinstance(n, ast.Assign)
              and isinstance(n.targets[0], ast.Name) and isinstance(n.value, ast.Constant)}
    if fields['plugin_version'] != metadata['version']:
        raise ValueError('Plugin and index versions differ')
    if PLUGIN.name != cls.name.lower():
        raise ValueError('Plugin class and directory identity differ')
    if next(iter(metadata['history'])) != 'v' + metadata['version']:
        raise ValueError('Latest history does not match version')
    files = [ROOT / 'package.v3.json', ROOT / 'README.md', ROOT / '.gitignore',
             *sorted(PLUGIN.glob('*.py')), PLUGIN / 'README.md',
             *sorted((ROOT / 'tests/v3/completed115transfer').glob('*.py')),
             ROOT / 'scripts/build_release.py']
    target = ROOT / 'dist' / f'Completed115Transfer-v{metadata["version"]}.zip'
    target.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(target, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for file in files:
            archive.write(file, file.relative_to(ROOT).as_posix())
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    target.with_suffix('.zip.sha256').write_text(digest + '  ' + target.name + '\n', encoding='utf-8')
    print(target)
    print('SHA256:', digest)


if __name__ == '__main__':
    main()
