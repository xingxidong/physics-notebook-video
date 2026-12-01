"""Portable learning from human rulings on actual decoded course audio."""
from collections import defaultdict
from contextlib import closing
import json
import re
import sqlite3
import unicodedata

from final_review import token
from learning_bundle import AUDIO_REVIEWS, clean_note

HEX = re.compile(r'[0-9a-f]{64}\Z')
SOUND_TAGS = {'pronunciation', 'term_split', 'symbol', 'repeat', 'missing'}
UNSAFE_KINDS = {'repeat', 'missing', 'extra-syllable', 'other-letter'}
SENTENCE_END = re.compile(r'[。！？!?]')


def normalized(text):
    return ''.join(unicodedata.normalize('NFKC', text).split())


def context(text, offset, stop):
    left = SENTENCE_END.split(text[:offset])[-1]
    right = SENTENCE_END.split(text[stop:])[0]
    return [normalized(left)[-12:], normalized(right)[:12]]


def features(item, timeline):
    """Keep structural and tone evidence distinct, even when sharing IPA normalization."""
    from speech_probe import normalize_phones
    text = item.get('source_text', '')
    start, end = item['offset'], item['end_offset']
    target = normalized(item.get('target') or text[start:end])
    expected = ' '.join((item.get('expected') or '').casefold().split())
    letter = (target.upper() if target.isascii() else target) if re.fullmatch('[A-Za-zΑ-Ωα-ωϕϑ]', target) and (
        item.get('selector', '').startswith('letter:') or not expected or expected.startswith('英')
        or not any(ch.isdigit() for ch in expected)) else None
    observations = []
    for row in item.get('observations', []):
        raw = row['text']
        phones = normalize_phones(raw, letter)
        observations.append(dict(detector=row['detector'], phones=phones,
                                 tones=[] if letter else re.findall(r'[1-5](?=\s|$)', raw),
                                 supports=row.get('supports_target'),
                                 count=row.get('letter_count'), kind=row.get('reading_kind')))
    profile = timeline.get('target_voice', {}).get('profile_sha256') or ''
    detector = item.get('model_sha256') or ''
    return dict(target=target, expected=expected, context=context(text, start, end),
                letter=letter, observations=observations, detector=detector, voice=profile)


def learning_event(item, timeline, action, facts, lesson, media_sha, event_uid):
    is_sound = (item['kind'] if 'kind' in item else '') in {
        'recognition-dispute', 'tone-advisory', 'letter-advisory', 'alignment-pending', 'learned-pronunciation'}
    if action == 'waived' and not is_sound:
        return None
    fs = features(item, timeline)
    if action == 'needs_rerecord' and not (is_sound or item['selector'].startswith(
            ('term:', 'letter:')) or SOUND_TAGS.intersection(facts['tags'])):
        return None
    if action not in {'waived', 'needs_rerecord'} or not fs['target']:
        return None
    # Waveform joins are not vocabulary. An author-marked term has a
    # lexical anchor, even when there was no automatic pronunciation probe.
    if not is_sound and not item['selector'].startswith(('term:', 'letter:')):
        if item.get('kind')!='author-pronunciation' or not re.fullmatch(
                r'[㐀-鿿]{1,24}|[A-Za-zΑ-Ωα-ωϕϑ]',fs['target']):
            return None
    return dict(event_uid=event_uid, state=action, features=fs, lesson=lesson,
                sentence=item['original_sentence'], occurrence_id=item['occurrence_id'],
                media_sha256=media_sha, clip_sha256=facts['clip_sha256'],
                evidence=clean_note(facts['evidence']), tags=facts['tags'])


def persist(events):
    if not events:
        return 0
    from feedback_bank import database
    path = database()
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=15)) as db, db:
        db.execute(AUDIO_REVIEWS)
        return sum(db.execute('INSERT OR IGNORE INTO audio_reviews(event_uid,payload) VALUES (?,?)',
                              (row['event_uid'], json.dumps(row, ensure_ascii=False, sort_keys=True))).rowcount
                   for row in events)


def records():
    from feedback_bank import database
    path = database().resolve()
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True, timeout=15)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='audio_reviews'").fetchone():
            return []
        return [json.loads(payload) for payload, in db.execute('SELECT payload FROM audio_reviews')]


def eligible(fs):
    rows = fs['observations']
    expected = fs['expected']
    if fs['letter'] is None and re.fullmatch(r'[a-züv:]+[1-5](?: [a-züv:]+[1-5])*',expected):
        stems = re.sub(r'[1-5]', '', expected).replace('ü','v').replace('u:','v')
        if any(row['phones'].replace('ü','v').replace('u:','v')!=stems for row in rows):
            return False
    return (len(rows) == 2 and bool(expected) and any(fs['context'])
            and HEX.fullmatch(fs['voice']) and HEX.fullmatch(fs['detector'])
            and all(row['phones'] and row['kind'] not in UNSAFE_KINDS
                    and row['count'] in (None, 1) and row['supports'] in (True, False) for row in rows)
            and any(row['supports'] is True for row in rows)
            and any(row['supports'] is False for row in rows))


def classify(timeline, media_sha, lesson, findings):
    """Only an exact, comparable observation may move to advisory on a later lesson."""
    same_scope = defaultdict(list)
    for row in records():
        fs = row['features']
        key = (fs['letter'] or fs['target'], fs['expected'])
        same_scope[key].append(row)
    if not same_scope:
        return findings, []
    by_segment = {f"{p['id']}/{q['id']}": q for p in timeline['pages'] for q in p['cues']}
    blockers, advisory = [], []
    for row in findings:
        if row['kind'] not in {'recognition-dispute','tone-advisory','letter-advisory'} or not row.get('anchors'):
            blockers.append(row)
            continue
        first = row['anchors'][0]
        text = by_segment[first['segment_id']].get(first['text_field'], '')
        fs = features({**row, **first, 'source_text':text}, timeline)
        related = same_scope.get((fs['letter'] or fs['target'], fs['expected']), [])
        exclusion = any(rule['state']=='needs_rerecord' and rule['features']['context']==fs['context']
                        for rule in related)
        match = None
        if lesson and not exclusion and eligible(fs):
            match = next((rule for rule in related if rule['state']=='waived' and rule['lesson']
                          and rule['lesson']!=lesson and rule['media_sha256']!=media_sha
                          and token(rule['features'])==token(fs)), None)
        if match:
            advisory.append({**row, 'kind':'learned-pronunciation', 'severity':'advisory',
                             'source_lesson':match['lesson'], 'learning_event_uid':match['event_uid'],
                             'automatic_revision':False, 'text':fs['target']})
        else:
            blockers.append(row)
    return blockers, advisory


def focus_checks(occurrences, plans):
    """Attach confirmed pronunciation errors to each use of that word or symbol."""
    known_terms, known_letters = defaultdict(list), defaultdict(list)
    for rule in records():
        if rule['state'] != 'needs_rerecord':
            continue
        fs = rule['features']
        if fs['letter']:
            known_letters[fs['letter']].append(rule)
        else:
            known_terms[fs['target']].append(rule)

    def match(rows, *, kind, page, cue, offset, expected, text):
        for row in rows:
            if row['features']['expected'] and expected and ' '.join(expected.casefold().split())!=row['features']['expected']:
                # The same written word can have a different meaning in this lesson.
                continue
            yield dict(kind=kind, page=page, cue=cue, offset=offset, expected=expected,
                       text=text, event_uid=row['event_uid'], requirement=row['evidence'])

    hits=[]
    for occurrence in occurrences:
        word=occurrence['term']
        hits.extend(match(known_terms.get(normalized(word), ()), kind='term', page=occurrence['page'],
                          cue=occurrence['cue'], offset=occurrence['offset'], text=word,
                          expected=occurrence.get('expected')))
    for (page, cue), plan in plans.items():
        for item in plan['symbols']:
            word=item['symbol']
            hits.extend(match(known_letters.get(word.upper() if word.isascii() else word, ()), kind='letter', page=page, cue=cue,
                              offset=item['offset'], text=word, expected=item['expected']))
    return hits
