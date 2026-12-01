"""Prepare the Doubao distribution in a disposable copy of the skill."""

from functools import lru_cache
import gzip
from hashlib import sha256
from pathlib import Path, PurePosixPath
import re
from zipfile import ZipFile

from speech_packages import CARDS, TARGET, atomic_bytes, compact_json, parse_json, saved_cards, write_cards

PROFILE = Path('assets/doubao-profile.json')
NOTE_INDEX = Path('assets/learning/classroom-note-index.json.gz')
DEMO = Path('assets/starter-kit/incline')
DEMO_OUTPUTS = ('demo.mp4', 'demo-audio.mp3', 'preview.html')
SAMPLE_NAME = re.compile(r'assets/learning/samples/[0-9a-f]{64}\.(?:wav|mp3|m4a|aac|flac|ogg|opus|aiff|mp4)')
HEX = re.compile(r'[0-9a-f]{64}')


def classroom_note(name):
    path = PurePosixPath(name)
    return (len(path.parts) == 2 and path.parent == PurePosixPath('references')
            and path.suffix == '.md' and path.name.startswith(('first-round-', 'ying-xiaolv-')))


def profile(blob):
    result = parse_json(blob)
    if not isinstance(result, dict) or result.get('schema') != 1 or result.get('notes') not in ('index', 'full'):
        raise ValueError('豆包包资产清单格式有误。')
    samples, notes = result.get('external_samples'), result.get('note_stubs')
    if not isinstance(samples, dict) or not isinstance(notes, dict) or (notes and result['notes'] == 'full'):
        raise ValueError('豆包包外置资产登记有误。')
    if notes and not valid_hash(result.get('note_index_sha256')):
        raise ValueError('豆包包缺少课堂笔记检索索引的指纹。')
    for name, digest in samples.items():
        if not SAMPLE_NAME.fullmatch(name) or not valid_hash(digest) or PurePosixPath(name).stem != digest:
            raise ValueError('豆包包历史录音的路径或指纹有误。')
    for name, receipt in notes.items():
        if not classroom_note(name) or not isinstance(receipt, dict) or not all(
                valid_hash(receipt.get(key)) for key in ('sha256', 'stub_sha256')):
            raise ValueError('豆包包课堂笔记索引的路径或指纹有误。')
    return result


def valid_hash(value):
    return isinstance(value, str) and bool(HEX.fullmatch(value))


def verify_notes(archive, prefix, receipt):
    notes = receipt.get('note_stubs', {})
    if not notes:
        return
    blob = archive.read(prefix+'/'+NOTE_INDEX.as_posix())
    if sha256(blob).hexdigest() != receipt['note_index_sha256']:
        raise ValueError('课堂笔记检索索引指纹不符。')
    rows = parse_json(gzip.decompress(blob))
    if not isinstance(rows, dict) or rows.keys()!=notes.keys():
        raise ValueError('课堂笔记检索索引的文件列表不一致。')
    for name, wanted in notes.items():
        entry = rows[name]
        if (not isinstance(entry, dict) or any(entry.get(k)!=v for k,v in wanted.items())
                or not isinstance(entry.get('rows'), list) or not isinstance(entry.get('examples'), list)
                or sha256(archive.read(prefix+'/'+name)).hexdigest()!=wanted['stub_sha256']):
            raise ValueError(f'课堂笔记精简索引指纹不符：{name}')


def local_profile(root):
    path = root / PROFILE
    return profile(path.read_bytes()) if path.is_file() else {}


@lru_cache(maxsize=4)
def _note_entries(path, modified, size):
    return parse_json(gzip.decompress(path.read_bytes()))


def indexed_note(path, archive=None):
    """Use the recorded table rows and examples only while the note is a release stub."""
    name = 'references/' + path.name
    if not classroom_note(name):
        return None
    archive = archive or path.parent.parent / NOTE_INDEX
    if not archive.is_file():
        return None
    stat = archive.stat()
    entry = _note_entries(archive, stat.st_mtime_ns, stat.st_size).get(name)
    if entry and sha256(path.read_bytes()).hexdigest() == entry['stub_sha256']:
        return entry
    return None


def replace_notes(root, previous):
    from classroom_terms import _examples, _table_rows

    indexed = {}
    receipts = {}
    for path in sorted((root / 'references').glob('*.md')):
        name = path.relative_to(root).as_posix()
        if not classroom_note(name):
            continue
        raw = path.read_bytes()
        if (old := previous.get(name)) and sha256(raw).hexdigest() == old['stub_sha256']:
            entry = indexed_note(path)
            if not entry:
                raise ValueError(f'缺少该课堂笔记的检索索引：{name}')
            indexed[name], receipts[name] = entry, old
            continue
        headings = [line.strip() for line in raw.decode('utf-8').splitlines()
                    if line.strip().startswith(('# ', '## ', '### '))][:9]
        stub = ('\n\n'.join(headings or ['# ' + path.stem]) + '\n\n'
                '完整版在同版本通用包的本路径。安装说明列出了校验与恢复命令。\n').encode('utf-8')
        entry = dict(sha256=sha256(raw).hexdigest(), stub_sha256=sha256(stub).hexdigest())
        receipts[name] = entry
        stat = path.stat()
        indexed[name] = dict(**entry, rows=_table_rows(path, stat.st_mtime_ns, stat.st_size),
                             examples=_examples(path, stat.st_mtime_ns, stat.st_size))
        path.write_bytes(stub)
    if indexed:
        atomic_bytes(root / NOTE_INDEX, gzip.compress(compact_json(indexed), mtime=0))
    return receipts


def prepare(root, note_mode):
    """Transform the supplied scratch directory. All inputs in the source stay intact."""
    from learning_bundle import DB_REL, database_samples

    previous = local_profile(root)
    if note_mode == 'full' and any(
            sha256((root/name).read_bytes()).hexdigest() == row['stub_sha256']
            for name, row in previous.get('note_stubs', {}).items()):
        raise ValueError('全文版需要完整课堂笔记。请使用原始技能目录，或先恢复完整笔记。')
    if note_mode == 'index':
        notes = replace_notes(root, previous.get('note_stubs', {}))
    else:
        notes = {}
        (root / NOTE_INDEX).unlink(missing_ok=True)

    for name in DEMO_OUTPUTS:
        (root / DEMO / name).unlink(missing_ok=True)
    external = {}
    _, samples = database_samples(root / DB_REL)
    prior = previous.get('external_samples', {})
    for rel, expected in samples.items():
        name = (DB_REL.parent/rel).as_posix()
        clip = root / name
        if not SAMPLE_NAME.fullmatch(name) or not valid_hash(expected) or clip.stem != expected:
            raise ValueError(f'无法分发历史试听音频：{name}')
        if clip.is_file():
            if sha256(clip.read_bytes()).hexdigest() != expected:
                raise ValueError(f'历史试听音频指纹不符：{name}')
            clip.unlink()
        elif prior.get(name) != expected:
            raise ValueError(f'缺少历史试听音频：{name}')
        external[name] = expected

    archive = root / CARDS
    write_cards(archive, saved_cards(archive), sharded=True)
    practice = root / TARGET
    practice.write_bytes(compact_json(parse_json(practice.read_bytes())))
    editing = root/'assets/classroom-card-editing.json'
    if note_mode=='full' and editing.is_file():
        data=parse_json(editing.read_bytes())
        packed=compact_json(data)
        if parse_json(packed)!=data:
            raise ValueError('课堂词卡编辑数据的压缩校验失败。')
        atomic_bytes(editing,packed)
    receipt = dict(schema=1, notes=note_mode, external_samples=external, note_stubs=notes)
    if notes:
        receipt['note_index_sha256'] = sha256((root / NOTE_INDEX).read_bytes()).hexdigest()
    (root / PROFILE).write_bytes(compact_json(receipt))


def restore(root, universal_zip, skill_name, kind):
    """Restore the original recordings or notes from a matched full distribution."""
    receipt = local_profile(root)
    if not receipt:
        raise ValueError('此目录没有豆包包资产清单。')
    expected = {}
    if kind in ('all', 'samples'):
        expected.update(receipt['external_samples'])
    if kind in ('all', 'notes'):
        expected.update({name: row['sha256'] for name, row in receipt['note_stubs'].items()})
    with ZipFile(universal_zip) as archive:
        if archive.read(skill_name+'/VERSION') != (root/'VERSION').read_bytes():
            raise ValueError('请使用同版本的通用包恢复原件。')
        replacements = {}
        for name, digest in expected.items():
            try:
                raw = archive.read(skill_name+'/'+name)
            except KeyError as exc:
                raise ValueError(f'通用包缺少原件：{name}') from exc
            if sha256(raw).hexdigest() != digest:
                raise ValueError(f'原件指纹不符：{name}')
            dest = root/name
            if not dest.resolve().is_relative_to(root.resolve()):
                raise ValueError(f'恢复路径在技能目录之外：{name}')
            if dest.is_file():
                current = sha256(dest.read_bytes()).hexdigest()
                if current == digest:
                    continue
                if current != receipt['note_stubs'].get(name, {}).get('stub_sha256'):
                    raise ValueError(f'本地文件有自己的修改，请另存后恢复：{name}')
            replacements[dest] = raw
        for dest, raw in replacements.items():
            atomic_bytes(dest, raw)
    return {'restored': len(replacements), 'available': len(expected)}
