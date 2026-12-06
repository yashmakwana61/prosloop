"""Create private SQLite snapshots and restore them into a fresh directory."""
import argparse
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path


def database_file(name):
    return name in {'accounts.db', 'connectors.db', 'sales.sqlite3'} or bool(re.fullmatch(r'[a-f0-9]{64}\.sqlite3', name))


def digest(path):
    with path.open('rb') as file:
        return hashlib.file_digest(file, 'sha256').hexdigest()


def copy_database(source, destination):
    if source.is_symlink() or not source.is_file():
        raise ValueError('Expected a regular SQLite database.')
    destination.touch(mode=0o600, exist_ok=False)
    with closing(sqlite3.connect(source.resolve().as_uri() + '?mode=ro', uri=True)) as original, closing(
            sqlite3.connect(destination)) as copy:
        original.backup(copy)
        if copy.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
            raise ValueError('A copied database failed its integrity check.')


def backup(source, destination):
    names = sorted(file.name for file in source.iterdir() if database_file(file.name))
    if not names:
        raise ValueError('No ProsLoop databases were found.')
    destination.mkdir(mode=0o700)
    for name in names:
        copy_database(source / name, destination / name)
    manifest = {name: digest(destination / name) for name in names}
    (destination / 'manifest.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    return len(names)


def restore(source, destination):
    manifest = json.loads((source / 'manifest.json').read_text(encoding='utf-8'))
    if not isinstance(manifest, dict) or not manifest:
        raise ValueError('Invalid backup manifest.')
    for name, expected in manifest.items():
        if not database_file(name) or not (source / name).is_file() or (source / name).is_symlink() or digest(source / name) != expected:
            raise ValueError('The backup failed validation.')
    destination.mkdir(mode=0o700)
    for name in manifest:
        copy_database(source / name, destination / name)
    return len(manifest)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['backup', 'restore'])
    parser.add_argument('source', type=Path)
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    try:
        count = (backup if args.action == 'backup' else restore)(args.source, args.destination)
    except (ValueError, OSError, sqlite3.Error) as error:
        parser.exit(1, f'{error}\n')
    print(f'{args.action.capitalize()} verified for {count} database(s).')
