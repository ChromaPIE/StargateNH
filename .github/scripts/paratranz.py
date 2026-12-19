from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import httpx

from gtnh_translation_compare import settings
from gtnh_translation_compare.cmd.action import (
    _guidenh_page_to_txloader_path,
    _markdown_tooltip_to_txloader_path,
    _resources_to_txloader_path,
)
from gtnh_translation_compare.filetypes import (
    Filetype,
    FiletypeGTLang,
    FiletypeGuideNhPage,
    FiletypeLang,
    FiletypeMarkdownTooltip,
)
from gtnh_translation_compare.paratranz.types import File
from gtnh_translation_compare.utils.line_break_subst import line_break_subst


def sources(history: Path) -> dict[str, tuple[Filetype, Path]]:
    formats: list[tuple[str, type[Filetype], Callable[[str], Path]]] = [
        ('resources/*/lang/en_US.lang', FiletypeLang, _resources_to_txloader_path),
        ('resources/*/lang/en_US/tooltip/**/*.md', FiletypeMarkdownTooltip, _markdown_tooltip_to_txloader_path),
        ('resources/*/guidenh/_en_us/**/*.md', FiletypeGuideNhPage, _guidenh_page_to_txloader_path),
        ('config/txloader/*/*/lang/en_US.lang', FiletypeLang, Path),
        ('GregTech.lang', FiletypeGTLang, lambda _: Path(f'GregTech_{settings.TARGET_LANG.value}.lang')),
    ]
    files = {}
    paths = set()
    for pattern, cls, output_path in formats:
        for source in sorted(history.glob(pattern)):
            file = cls(source.relative_to(history).as_posix(), source.read_text(encoding='utf-8-sig'))
            if not file.properties:
                continue
            target = file.get_target_language_relpath(settings.TARGET_LANG)
            path = output_path(target)
            folded = path.as_posix().casefold()
            if folded in paths:
                raise ValueError(f'Multiple sources map to {path}')
            paths.add(folded)
            files[target + '.json'] = (file, path)
    if 'GregTech.lang.json' not in files or settings.DEFAULT_QUESTS_LANG_TARGET_REL_PATH + '.json' not in files:
        raise ValueError(f'Missing GregTech or quest book source in {history}')
    return files


class Project:
    def __init__(self, client: httpx.AsyncClient):
        self.client = client
        self.requests = asyncio.Semaphore(6)

    async def request(self, method, path, **kwargs):
        for attempt in range(7):
            try:
                async with self.requests:
                    response = await self.client.request(method, path, **kwargs)
                if response.status_code in (423, 429, 500, 502, 503, 504) and attempt < 6:
                    wait = response.headers.get('Retry-After', '')
                    await asyncio.sleep(int(wait) if wait.isdigit() else min(30, 2 ** attempt))
                    continue
                response.raise_for_status()
                return response
            except httpx.TransportError:
                if attempt == 6:
                    raise
                await asyncio.sleep(2 ** attempt)

    async def strings(self, id_: int):
        response = await self.request('GET', f'files/{id_}/translation')
        return {row['key']: row for row in response.json()}


def render(name, entry, file, rows):
    parts = []
    start = 0
    file_info = File(id=entry['id'], name=name)
    for prop in sorted(file.properties.values(), key=lambda p: p.start):
        row = rows[prop.key]
        text = row.get('translation')
        if not text or row['stage'] == -1:
            continue
        parts.append(file.content[start:prop.start])
        parts.append(line_break_subst(file_info, row.get('context'), text))
        start = prop.end
    parts.append(file.content[start:])
    content = ''.join(parts)
    if isinstance(file, FiletypeGTLang):
        content = content.replace('B:UseThisFileAsLanguageFile=false', 'B:UseThisFileAsLanguageFile=true')
    return content


async def sync_file(project, name, file, entry, rows, revision, listing):
    local = file.properties
    path = f'files/{entry["id"]}' if entry else 'files'
    obsolete = [row for key, row in rows.items() if key not in local or row['original'] != local[key].value]
    if obsolete:
        archive = f'_旧版待复核/{revision}/{name.removesuffix(".json")}.legacy.json'
        archived = await project.strings(listing[archive]['id']) if archive in listing else {}
        for row in obsolete:
            if row['key'] in archived and any(
                (row.get(field) or '') != (archived[row['key']].get(field) or '')
                for field in ('original', 'translation')
            ):
                raise ValueError(f'Archived translation differs for {name}, {row["key"]}')
        items = [{f: row[f] for f in ('key', 'original', 'context', 'translation', 'stage') if f in row}
                 for row in obsolete if row['key'] not in archived]
        if items:
            if archive in listing:
                raise ValueError(f'Archive incomplete for {name}')
            response = await project.request('POST', 'files', json={'filename': archive, 'items': items, 'format': 'json'})
            if response.json()['file']['total'] != len(items):
                raise ValueError(f'Archive incomplete for {name}')
    changed = []
    for key, prop in local.items():
        if key in rows and rows[key]['original'] != prop.value:
            tags = [line for line in (rows[key].get('context') or '').splitlines()
                    if line.startswith('@gtnh-line-break-form=')]
            changed.append(dict(id=rows[key]['id'], original=prop.value, context='\n'.join([prop.full, *tags]),
                                translation='', stage=0))
    for start in range(0, len(changed), 1000):
        chunk = changed[start:start + 1000]
        response = await project.request('PUT', 'strings', json={'op': 'edit', 'items': chunk})
        if set(response.json()) != {row['id'] for row in chunk}:
            raise ValueError(f'Partial source update for {name}')
    added = [dict(key=k, original=p.value, context=p.full) for k, p in local.items() if k not in rows]
    if added:
        data = {'filename': name, 'items': added, 'format': 'json'}
        if entry:
            data.update(filename=name.rsplit('/', 1)[-1], incremental=True)
        await project.request('POST', path, json=data)
    removed = [row['id'] for key, row in rows.items() if key not in local]
    for start in range(0, len(removed), 1000):
        await project.request('PUT', 'strings', json={'op': 'delete', 'id': removed[start:start + 1000]})
    if added or changed or removed:
        print(f'{name}\t+{len(added)} ~{len(changed)} -{len(removed)}', flush=True)


async def run(history: Path, output: Path | None, sync: bool):
    approved = sources(history)
    project_id = json.loads(Path('paratranz-projects.json').read_text(encoding='utf-8'))['zh_CN']
    if project_id != settings.PARATRANZ_PROJECT_ID:
        raise ValueError('ParaTranz project ID does not match paratranz-projects.json')
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD:daily-history'], text=True).strip() if sync else None
    async with httpx.AsyncClient(base_url=f'https://paratranz.cn/api/projects/{project_id}/',
                                 headers={'Authorization': settings.PARATRANZ_TOKEN}, timeout=60) as client:
        project = Project(client)
        listing = {f['name']: f for f in (await project.request('GET', 'files')).json()}

        async def process(name, file, path):
            entry = listing.get(name)
            rows = await project.strings(entry['id']) if entry else {}
            if sync:
                await sync_file(project, name, file, entry, rows, revision, listing)
                return None
            if not entry or rows.keys() != file.properties.keys() or any(
                prop.value != rows[key]['original'] for key, prop in file.properties.items()
            ):
                raise ValueError(f'ParaTranz source differs from approved snapshot: {name}')
            return path, render(name, entry, file, rows)

        results = await asyncio.gather(*(process(name, file, path) for name, (file, path) in approved.items()))
        if output is not None:
            managed = {path for path, _ in results}
            txloader = output / 'config/txloader'
            if txloader.exists():
                for old in txloader.rglob('*'):
                    if old.is_file() and old.relative_to(output) not in managed and (
                        old.name == f'{settings.TARGET_LANG.value}.lang' or old.suffix == '.md'
                    ):
                        old.unlink()
            for path, text in results:
                target = output / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding='utf-8', newline='\n')
        print(f'{len(approved)} files processed', flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['export', 'sync'])
    parser.add_argument('--history', type=Path, default=Path('daily-history'))
    parser.add_argument('--output', type=Path, default=Path('zh_CN'))
    args = parser.parse_args()
    try:
        asyncio.run(run(args.history, args.output if args.mode == 'export' else None, args.mode == 'sync'))
    except (ValueError, httpx.HTTPError) as error:
        sys.exit(str(error))


if __name__ == '__main__':
    main()
