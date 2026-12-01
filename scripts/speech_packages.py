"""The two portable sources of classroom pronunciation requirements."""
import json
from functools import lru_cache
from hashlib import sha256
from math import ceil
import re
from pathlib import Path
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parents[1]
CARDS = Path('assets/pronunciation-cards/classroom-cards.json')
CONTEXT = CARDS.with_name('context.json')
TARGET = Path('assets/target-voice/reading-practice.json')
OLD_CARDS = Path('assets/classroom-cards.json')
OLD_TARGET = Path('assets/reading-practice.json')
SHARD_BUDGET = 7 * 1024 * 1024 // 4
SHARD_NAME = re.compile(r'classroom-cards-part-[0-9]{3,4}-[0-9a-f]{16}\.json')


def compact_json(data):
    return json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode('utf-8')


def parse_json(blob):
    def unique(pairs):
        data = dict(pairs)
        if len(data) != len(pairs):
            raise ValueError('JSON 包包含重复键。')
        return data
    return json.loads(blob, object_pairs_hook=unique)


def card_parts(document):
    if isinstance(document, dict) and document.get('schema') == 1 and isinstance(document.get('cards'), dict):
        return ()
    if not isinstance(document, dict) or document.get('schema') != 2:
        raise ValueError('课堂读音卡格式不正确。')
    count, parts = document.get('count'), document.get('parts')
    if type(count) is not int or count < 0 or not isinstance(parts, list) or not parts:
        raise ValueError('读音卡分片索引缺少数量或文件。')
    entries = []
    for part in parts:
        if not isinstance(part, dict):
            raise ValueError('读音卡分片索引格式有误。')
        name, digest = part.get('file'), part.get('sha256')
        if (not isinstance(name, str) or not SHARD_NAME.fullmatch(name)
                or not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest)
                or not name.endswith('-'+digest[:16]+'.json')):
            raise ValueError('读音卡分片的文件名或指纹有误。')
        entries.append((name, digest))
    if len({name for name, _ in entries}) != len(entries):
        raise ValueError('读音卡分片索引包含重复文件。')
    return tuple(entries)


def decode_cards(document, read_part):
    """Load the same card dictionary from its monolith or from verified shards."""
    parts = card_parts(document)
    if not parts:
        return document['cards']
    cards = {}
    for name, expected in parts:
        try:
            blob = read_part(name)
        except (FileNotFoundError, KeyError) as exc:
            raise ValueError(f'缺少读音卡分片 {name}。') from exc
        if sha256(blob).hexdigest() != expected:
            raise ValueError(f'读音卡分片指纹不符：{name}。')
        part = parse_json(blob)
        if not isinstance(part, dict) or part.get('schema') != 1 or card_parts(part):
            raise ValueError(f'读音卡分片格式不正确：{name}。')
        if cards.keys() & part['cards'].keys():
            raise ValueError('读音卡分片含有重复词条。')
        cards.update(part['cards'])
    if len(cards) != document['count']:
        raise ValueError('读音卡分片的总词条数与索引不符。')
    return cards


@lru_cache(maxsize=8)
def _card_document(path, modified, size):
    return parse_json(path.read_bytes())


def _current_document(path):
    info = path.stat()
    return _card_document(path, info.st_mtime_ns, info.st_size)


def card_members(path):
    return tuple(path.with_name(name) for name, _ in card_parts(_current_document(path)))


@lru_cache(maxsize=8)
def _load_cards(path, modified, size, members):
    return decode_cards(_card_document(path, modified, size), lambda name: path.with_name(name).read_bytes())


def saved_cards(path):
    path = Path(path)
    try:
        info = path.stat()
    except FileNotFoundError:
        return {}
    members = []
    for member in card_members(path):
        try:
            stamp = member.stat()
        except FileNotFoundError as exc:
            raise ValueError(f'缺少读音卡分片 {member.name}。') from exc
        members.append((member.name, stamp.st_mtime_ns, stamp.st_size))
    return _load_cards(path, info.st_mtime_ns, info.st_size, tuple(members))


def atomic_bytes(path, blob):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as out:
        temporary = Path(out.name)
    try:
        temporary.write_bytes(blob)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def monolith_bytes(cards):
    fields = (json.dumps(term, ensure_ascii=False) + ': ' + json.dumps(card, ensure_ascii=False)
              for term, card in sorted(cards.items()))
    return ('{"schema":1,"cards":{\n' + ',\n'.join(fields) + '\n}}\n').encode('utf-8')


def write_cards(path, cards, *, sharded=None):
    if sharded is None:
        sharded = path.is_file() and bool(card_members(path))
    if not sharded:
        atomic_bytes(path, monolith_bytes(cards))
        return
    items = sorted(cards.items())
    envelope = len(compact_json({'schema': 1, 'cards': {}}))
    records = [len(compact_json({term: card})) - 1 for term, card in items]
    if any(size+envelope > SHARD_BUDGET for size in records):
        raise ValueError('单条读音卡超过分片大小。')
    groups = []
    first = 0
    remaining = sum(records)
    slots = max(1, ceil(remaining / (SHARD_BUDGET - envelope - 1)))
    while first < len(items):
        limit = min(SHARD_BUDGET - envelope, ceil(remaining / slots))
        last, size = first, 0
        while last < len(items) and (last == first or size + records[last] <= limit):
            size += records[last]
            last += 1
        groups.append(dict(items[first:last]))
        remaining -= size
        slots = max(1, slots - 1)
        first = last
    parts = []
    for i, group in enumerate(groups or [{}], 1):
        blob = compact_json({'schema': 1, 'cards': group})
        digest = sha256(blob).hexdigest()
        name = f'classroom-cards-part-{i:03d}-{digest[:16]}.json'
        member = path.with_name(name)
        if not member.is_file() or sha256(member.read_bytes()).hexdigest() != digest:
            atomic_bytes(member, blob)
        parts.append({'file': name, 'sha256': digest})
    atomic_bytes(path, compact_json({'schema': 2, 'count': len(cards), 'parts': parts}))


def available(root, path, old):
    return root / (path if (root / path).is_file() else old)


def reference_record(row):
    """Keep the classroom reading and omit the old playback position."""
    reading = {key: value for key, value in row.items() if key != 'at'}
    for key in ('evidence', 'flow'):
        if key in reading:
            reading[key] = re.sub(r'(?<![0-9])(?:[0-9]{1,2}:)?[0-9]{1,2}:[0-9]{2}(?:[.,][0-9]{1,3})?(?![0-9])',
                                  '', reading[key]).strip()
    if not reading.get('evidence'):
        reading['evidence'] = '课堂内容整理'
    return reading


def practice_data(root=ROOT):
    target = json.loads(available(root, TARGET, OLD_TARGET).read_text(encoding='utf-8'))
    context = root / CONTEXT
    if context.is_file():
        target.update(json.loads(context.read_text(encoding='utf-8')))
    if 'reference_examples' in target:
        target['reference_examples'] = {
            kind: [reference_record(row) for row in rows]
            for kind, rows in target['reference_examples'].items()
        }
    return target


def migrate_practice(root):
    """Split legacy vocabulary context from recorded letter and formula guidance."""
    legacy = json.loads((root / OLD_TARGET).read_text(encoding='utf-8'))
    context = {key: legacy.pop(key) for key in ('pairs', 'senses')}
    for path, data in ((CONTEXT, context), (TARGET, legacy)):
        destination = root / path
        if not destination.is_file():
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def fingerprints(root=None):
    from handout_bundle import digest
    root = ROOT if root is None else root
    words, context, symbols = (root/path for path in (CARDS,CONTEXT,TARGET))
    if not all(path.is_file() and path.stat().st_size for path in (words,context,symbols)):
        raise ValueError('正式配音需要随技能安装的读音卡包和目标音色包。')
    cards = decode_cards(parse_json(words.read_bytes()), lambda name: words.with_name(name).read_bytes())
    practice = json.dumps(parse_json(symbols.read_bytes()),ensure_ascii=False,indent=2)+'\n'
    return {'pronunciation_cards': {words.name: sha256(monolith_bytes(cards)).hexdigest(),
                                    context.name: digest(context)},
            'target_voice': {symbols.name: sha256(practice.encode('utf-8')).hexdigest()}}


def merge_practice(incoming, destination, *, prefer_incoming=True):
    """Retain classroom examples learned on either installation."""
    if not incoming.is_file():
        return
    remote = json.loads(incoming.read_text(encoding='utf-8'))
    local = json.loads(destination.read_text(encoding='utf-8')) if destination.is_file() else {}
    low, high = (local, remote) if prefer_incoming else (remote, local)
    result = {**low, **high}
    for key in ('letters', 'letter_listening', 'senses'):
        if key in result:
            result[key] = {**low.get(key, {}), **high.get(key, {})}
    def unique(rows):
        return list({json.dumps(row, ensure_ascii=False, sort_keys=True): row for row in rows}.values())
    if 'pairs' in result:
        result['pairs'] = unique(high.get('pairs', []) + low.get('pairs', []))
    if 'reference_examples' in result:
        first, second = high.get('reference_examples', {}), low.get('reference_examples', {})
        result['reference_examples'] = {}
        for kind in dict.fromkeys([*first, *second]):
            examples = {}
            for row in first.get(kind, []) + second.get(kind, []):
                example = reference_record(row)
                key = (example['source'], example['formula'], example['text'])
                examples.setdefault(key, example)
            result['reference_examples'][kind] = list(examples.values())
    if local != result:
        import os
        import tempfile
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=destination.parent, delete=False) as out:
            json.dump(result, out, ensure_ascii=False, indent=2)
        os.replace(out.name, destination)
