"""Track occurrence-level audio repairs from the course inventory to the selected MP4."""
from contextlib import contextmanager
from datetime import datetime, timezone
from difflib import SequenceMatcher
from functools import wraps
from hashlib import sha256
from html import escape
from pathlib import Path
import re
import subprocess
import tempfile
import wave

from handout_bundle import digest as file_hash


LEDGER = 'revision_ledger.json'
MUX = 'revision-mux.json'
DONE = {'verified', 'waived'}
DISPUTED = 'disputed_needs_human'
RERECORD = 'needs_rerecord'
STATES = {'registered', 'rerecorded', 'muxed_in_mp4', DISPUTED, RERECORD} | DONE
RATE = 24000



@contextmanager
def edit_lock(project,name='.revision-ledger.lock'):
    """Serialize changes to the lesson ledger and its matching plan."""
    import os
    with (project/name).open('a+b') as lock:
        if os.name == 'nt':
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def serialized(function):
    @wraps(function)
    def run(project, *args, **kwargs):
        if not (project/LEDGER).is_file():
            return function(project, *args, **kwargs)
        with edit_lock(project):
            return function(project, *args, **kwargs)
    return run


def load(project):
    from production_workflow import read
    path = project / LEDGER
    data = read(path)
    if path.exists() and (not isinstance(data, dict) or data.get('schema') != 1
                          or not isinstance(data.get('classes'), dict)
                          or not isinstance(data.get('items'), dict)
                          or (not data['items'] and not data.get('retired_automatic') and not data.get('screening_only'))
                          or not all(isinstance(data.get(key), str) and data[key]
                                     for key in ('file', 'mp4_sha256', 'timeline_sha256'))
                          or any(not isinstance(keys, list) or not keys
                                 or any(not isinstance(key, str) for key in keys)
                                 for keys in data['classes'].values())
                          or any(not isinstance(item, dict)
                                 or not {'occurrence_id', 'selector', 'status', 'segment_id', 'original_time'} <= item.keys()
                                 for item in data['items'].values())):
        raise ValueError('修订账本缺少有效的全课出现位置。')
    return data


def store(project, data):
    from production_workflow import save
    save(project / LEDGER, data)


def transition(item, state, **facts):
    item.update(status=state, **facts)
    item.setdefault('history', []).append({
        'status': state, 'at': datetime.now(timezone.utc).isoformat(), **facts})


def segment_map(timeline):
    return {f"{page['id']}/{cue['id']}": (page['start'] + cue['start'], page['start'] + cue['end'], cue)
            for page in timeline.get('pages', []) for cue in page['cues']}


def timed_sentence(text, offset, tail, cue, absolute):
    from terminology_review import _clean, _word_windows
    left = max((m.end() for m in re.finditer('[。！？!?]', text[:offset])), default=0)
    stop = re.search('[。！？!?]', text[tail:])
    right = tail + stop.end() if stop else len(text)
    if tail and text[tail-1] in '。！？!?':
        right = tail
    sentence = text[left:right].strip()
    windows = _word_windows(cue, text) if cue and 'end' in cue else []
    lo, hi = len(_clean(text[:offset])), len(_clean(text[:tail]))
    start, end = absolute
    if not windows or lo >= len(windows):
        return sentence, [start, end], start, 'segment'
    sl = len(_clean(text[:left]))
    sr = len(_clean(text[:right])) - 1
    word = windows[lo]
    # Some providers return one interval covering an entire cue.
    exact = word != (0, cue['end'] - cue['start']) and (
        (not lo or windows[lo-1] != word) and (hi == len(windows) or windows[hi] != windows[hi-1]))
    clip_start = max(0, windows[sl][0]-.08)
    clip_end = min(end-start, windows[sr][1]+.14)
    if sl:
        clip_start = max(clip_start, (windows[sl-1][1]+windows[sl][0])/2)
    if sr+1 < len(windows):
        clip_end = min(clip_end, (windows[sr][1]+windows[sr+1][0])/2)
    window = [start+clip_start, start+clip_end] if clip_end > clip_start else [start, end]
    return sentence, window, start+word[0] if exact else start, 'word' if exact else 'segment'


def register(project, lesson, baseline, selectors, occurrence_ids, take):
    """Expand explicit defect selectors and retain unrelated registered work."""
    from production_workflow import read
    from term_inventory import revision_occurrences
    data = load(project)
    automatic = {key:item for key,item in data.get('items',{}).items() if item.get('automatic')}
    selected_auto = [automatic[key] for key in occurrence_ids if key in automatic]
    manual_ids = [key for key in occurrence_ids if key not in automatic]
    inventory = revision_occurrences(lesson, require_review=True) if (selectors or manual_ids) else []
    by_id = {row['occurrence_id']: row for row in inventory}
    for identity in manual_ids:
        if identity not in by_id:
            raise ValueError(f'盘点中没有出现编号 {identity}，请重新运行 term-inventory。')
        selectors.add(by_id[identity]['selector'])
    if not selectors:
        return data, {segment for item in selected_auto for segment in item['segment_ids']}
    matched = {name: [r for r in inventory if r['selector'] == name] for name in sorted(selectors)}
    if any(not rows for rows in matched.values()):
        missing = ', '.join(k for k, rows in matched.items() if not rows)
        raise ValueError(f'全课盘点中找不到 {missing}，请先核实讲稿、量纲单位和术语盘点。')

    media = project / (data or baseline).get('file', 'video.mp4')
    timeline_path = project / 'timeline.json'
    timeline_sha = file_hash(timeline_path) if timeline_path.is_file() else None
    if (not media.is_file() or not timeline_sha
            or file_hash(media) != (data.get('mp4_sha256') or baseline.get('media'))
            or timeline_sha != (data.get('timeline_sha256') or baseline.get('timeline'))):
        raise ValueError('登记声音修订需要当前 MP4 与同一次导出的正式时间轴。')
    timeline = read(timeline_path)
    times = segment_map(timeline)
    if timeline.get('draft'):
        raise ValueError('声音修订须以正式成片为底片。')
    if not data:
        data = {'schema': 1, 'file': str(media.relative_to(project)) if media.is_relative_to(project) else str(media),
                'mp4_sha256': baseline['media'], 'timeline_sha256': timeline_sha, 'classes': {}, 'items': {}}
    # A running class cannot silently lose positions when the script is edited.
    for name, ids in data['classes'].items():
        if name.startswith('auto:'):
            continue
        if ids != [r['occurrence_id'] for r in inventory if r['selector'] == name]:
            raise ValueError(f'{name} 的讲稿出现位置已改变。请保留原底片和本轮账本，先完成这轮声音修订。')
    rows = [r for group in matched.values() for r in group]
    needed = {segment for row in rows for segment in row['segment_ids']}
    if needed - times.keys():
        raise ValueError('部分出现位置无法在原成片时间轴定位。请使用对应底片。')
    for row in rows:
        segment = row['segment_id']
        start, end, cue = times[segment]
        source_text = cue.get(row['text_field'], cue.get('tts', ''))
        if source_text != row['source_text']:
            raise ValueError(f'{segment} 的讲稿与原底片不同，请用原成片对应的讲稿登记声音修订。')
    original_pcm = segment_hashes(media, times, needed)
    if file_hash(media) != data['mp4_sha256'] or file_hash(timeline_path) != timeline_sha:
        raise ValueError('登记期间底片或时间轴已更换，请重新登记。')
    for row in rows:
        start, end, cue = times[row['segment_id']]
        sentence, _, at, precision = timed_sentence(
            row['source_text'], row['offset'], row['end_offset'], cue, (start, end))
        identity = row['occurrence_id']
        item = {**row, 'original_sentence': sentence if len(row['segment_ids']) == 1 else row['original_sentence'],
                'original_time': at, 'original_time_precision': precision,
                'original_mp4_sha256': data['mp4_sha256'],
                'original_segments': {key: {'audio_hash': times[key][2].get('audio_hash'),
                                            'mp4_audio_hash': original_pcm[key]} for key in row['segment_ids']},
                'required_take': take}
        if identity in data['items']:
            previous = data['items'][identity]
            item['history'] = previous['history']
            if 'manual_rerecord' in previous:
                item['manual_rerecord'] = previous['manual_rerecord']
        transition(item, 'registered', mp4_sha256=data['mp4_sha256'], original_time=at)
        data['items'][identity] = item
    data['classes'].update({key: [r['occurrence_id'] for r in rows] for key, rows in matched.items()})
    return data, needed | {segment for item in selected_auto for segment in item['segment_ids']}


def positioned_window(anchors, times):
    intervals = []
    for anchor in anchors:
        start, end, cue = times[anchor['segment_id']]
        field = anchor.get('text_field','tts')
        text = cue.get(field, cue.get('tts', ''))
        if anchor.get('source_text', text) != text:
            raise ValueError('自动登记的句子与本版讲稿不一致。')
        _, interval, _, _ = timed_sentence(text,anchor['offset'],anchor['end_offset'],cue,(start,end))
        intervals.append(interval)
    return [min(a for a,_ in intervals),max(b for _,b in intervals)]


def register_detected(project, timeline, media, media_sha, findings, *, reconcile=(), allow_empty=False):
    from course import digest
    from production_workflow import read, save
    from final_review import invalidate

    if not findings and not reconcile and not allow_empty:
        return
    with edit_lock(project):
        path = project/'timeline.json'
        stamp = file_hash(path)
        if timeline.get('draft') or digest(read(path))!=digest(timeline) or file_hash(media)!=media_sha:
            raise ValueError('自动声音检查的 MP4 或正式时间轴已更换。')
        data = inspected(project,media)
        create = not data and allow_empty
        if not data:
            data={'schema':1,'file':str(media.relative_to(project)) if media.is_relative_to(project) else str(media.resolve()),
                  'mp4_sha256':media_sha,'timeline_sha256':stamp,'classes':{},'items':{}}
        if create:
            data['screening_only'] = True
        times = segment_map(timeline)
        # Merge multiple detectors of the same occurrence before writing the ledger.
        staged = {}
        for row in findings:
            selector = 'auto:'+row['kind']
            anchors = []
            for anchor in row['anchors']:
                key = anchor['segment_id']
                cue = times[key][2]
                field = anchor.get('text_field','tts')
                source = cue.get(field,cue.get('tts',''))
                anchors.append({**anchor,'text_field':field,'source_text':source})
            occurrence = digest([selector, anchors, row.get('target','')])[:20]
            if occurrence in staged:
                staged[occurrence]['observations'].extend(row.get('observations',[]))
                continue
            first = anchors[0]
            start,end,cue = times[first['segment_id']]
            sentence, _, _, _ = timed_sentence(first['source_text'],first['offset'],first['end_offset'],cue,(start,end))
            staged[occurrence] = dict(first, occurrence_id=occurrence, selector=selector, automatic=True,
                kind=row['kind'], severity_score=row.get('severity_score',1),
                original_sentence=row.get('text') or sentence,
                original_time=row['start'], current_time=row['start'],
                original_time_precision='signal',current_time_precision='signal',
                current_window=row.get('clip_range') or positioned_window(anchors,times),
                review_anchors=anchors,segment_ids=list(dict.fromkeys(a['segment_id'] for a in anchors)),
                expected=row.get('expected'), observations=list(row.get('observations',[])),
                target=row.get('target'), model_sha256=row.get('model_sha256'),
                evidence=row.get('evidence',{}))

        keys={key for ident,item in staged.items() if ident not in data['items']
              for key in item['segment_ids']}
        old_audio=segment_hashes(media,times,keys) if keys else {}
        changed=create
        for ident, item in list(data['items'].items()):
            if (ident in staged or not item.get('automatic') or item['selector'] not in reconcile
                    or item.get('status') not in {'registered', DISPUTED}
                    or item.get('review') or item.get('required_take') or item.get('recording')):
                continue
            data.setdefault('retired_automatic', {})[ident] = {
                **item, 'retired_on_mp4': media_sha, 'reason': 'screening_reclassified'}
            ids = data['classes'][item['selector']]
            ids.remove(ident)
            if not ids:
                del data['classes'][item['selector']]
            del data['items'][ident]
            changed=True
        for ident,item in staged.items():
            previous=data['items'].get(ident)
            state=DISPUTED if item['kind']=='recognition-dispute' else 'registered'
            if previous is None:
                item.update(original_mp4_sha256=media_sha,required_take=None,
                    original_segments={key:dict(audio_hash=times[key][2].get('audio_hash'),
                                               mp4_audio_hash=old_audio[key]) for key in item['segment_ids']})
                transition(item,state,mp4_sha256=media_sha)
                data['items'][ident]=item
                data['classes'].setdefault(item['selector'],[]).append(ident)
                changed=True
                continue
            if resolved_in_picture(previous,data):
                continue
            if state==DISPUTED and previous['status'] not in {DISPUTED,RERECORD}:
                transition(previous,DISPUTED,mp4_sha256=media_sha)
                changed=True
            for field in ('current_time','current_window','original_sentence','observations','evidence','severity_score',
                          'expected','target','model_sha256'):
                if item[field]!=previous.get(field):
                    previous[field]=item[field]
                    changed=True
        if changed:
            if file_hash(media)!=media_sha or file_hash(path)!=stamp:
                raise ValueError('声音问题登记期间 MP4 或时间轴已更换。')
            plan=read(project/'revision-plan.json')
            plan['occurrences']=sorted(data['items'])
            store(project,data)
            save(project/'revision-plan.json',plan)
            invalidate(project)
        return changed


def pcm_command(media):
    return ['ffmpeg', '-nostdin', '-v', 'error', '-i', str(media), '-map', '0:a:0',
            '-af', 'aresample=async=1:first_pts=0', '-ac', '1', '-ar', str(RATE), '-c:a', 'pcm_s16le']


def segment_hashes(media, times, keys):
    """Hash exact decoded audio at the measured timeline's sample offsets."""
    with tempfile.TemporaryFile() as raw:
        subprocess.run(pcm_command(media) + ['-f', 's16le', '-'], stdout=raw, check=True)
        hashes = {}
        for key in sorted(keys):
            start, end, _ = times[key]
            count = (round(end*RATE) - round(start*RATE))*2
            raw.seek(round(start*RATE)*2)
            samples = raw.read(count)
            if count <= 0 or len(samples) != count:
                raise ValueError(f'成片音轨未覆盖完整语段 {key}。')
            hashes[key] = sha256(samples).hexdigest()
    return hashes


def master_stream_hash(media, duration):
    output = subprocess.check_output(pcm_command(media) + [
        '-t', str(duration), '-f', 'hash', '-hash', 'sha256', '-'], text=True).strip()
    prefix = 'SHA256='
    if not output.startswith(prefix) or len(output) != len(prefix)+64:
        raise ValueError('无法确认成片音轨指纹。')
    return output[len(prefix):]


def mux(project, timeline, concat, media, *, verify_video=None):
    """Mux approved course audio and issue the revision evidence."""
    from production_workflow import save
    from trial_review import verify_locked_timeline
    verify_locked_timeline(project,timeline)
    receipt=encode_audio_track(project,timeline,concat,media,verify_video=verify_video)
    save(project / MUX, receipt)


def encode_audio_track(project, timeline, concat, media, *, verify_video=None):
    """Encode the pinned WAV once and verify that muxing preserves the decoded audio."""
    from course import digest
    from production_workflow import read
    narration = project / 'narration.wav'
    time_path = project / 'timeline.json'
    timeline_sha = file_hash(time_path)
    expected = timeline.get('narration_sha256')
    if digest(timeline) != digest(read(time_path)) or not expected or file_hash(narration) != expected:
        raise ValueError('重录母带与当前正式时间轴不一致。请先构建本轮配音。')
    with tempfile.TemporaryDirectory(dir=project) as tmp:
        audio, candidate = Path(tmp)/'voice.m4a', Path(tmp)/'candidate.mp4'
        subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-i', str(narration),
                        '-map', '0:a:0', '-c:a', 'aac', '-b:a', '128k', '-movie_timescale', '24000', str(audio)], check=True)
        stream = master_stream_hash(audio, timeline['duration'])
        subprocess.run(concat + ['-i', str(audio), '-map', '0:v:0', '-map', '1:a:0',
                                '-c', 'copy', '-movie_timescale', '24000','-movflags', '+faststart', str(candidate)], check=True)
        if verify_video:
            verify_video(candidate)
        if (master_stream_hash(candidate, timeline['duration']) != stream or
                file_hash(narration) != expected or file_hash(time_path) != timeline_sha):
            raise ValueError('合成 MP4 的实际解码音轨与本轮母带不一致。')
        candidate.replace(media)
    return {'timeline_sha256': timeline_sha, 'narration_sha256': expected,
            'mp4_sha256': file_hash(media), 'audio_stream_sha256': stream}


@serialized
def accept_takes(project, timeline):
    """Register only takes actually read into the timeline, with new audio bytes."""
    data = load(project)
    if data:
        _apply_takes(data, project, timeline)
        store(project, data)


def _apply_takes(data, project, timeline):
    from course import digest
    from production_workflow import read
    if digest(read(project/'timeline.json')) != digest(timeline):
        raise ValueError('登记重录时正式时间轴已更换。')
    times = segment_map(timeline)
    stamp = file_hash(project / 'timeline.json')
    if stamp == data.get('timeline_sha256'):
        return
    for item in data['items'].values():
        sources = {}
        for key, original in item['original_segments'].items():
            cue = times.get(key, (None, None, {}))[2]
            audio_hash = cue.get('audio_hash')
            take = cue.get('revision_take')
            take_id = take.get('id') if isinstance(take, dict) else take
            if item['required_take'] and take_id == item['required_take'] and audio_hash and audio_hash != original['audio_hash']:
                sources[key] = audio_hash
        existing = item.get('recording', {})
        if len(sources) == len(item['original_segments']):
            record = {'timeline_sha256': stamp, 'segments': sources}
            if item['status'] != 'rerecorded' or record != existing:
                # Include the full recording hashes even when a term straddles two cues.
                audio_hash = next(iter(sources.values())) if len(sources) == 1 else sha256(
                    ''.join(sources.values()).encode()).hexdigest()
                transition(item, 'rerecorded', recording=record, audio_hash=audio_hash)
        elif item['status'] not in {'registered', RERECORD}:
            transition(item, 'registered', recording={}, audio_hash=None)


@serialized
def bind_export(project, timeline, media, *, source=None):
    """Advance the selected video only through the proven mux or caption path."""
    from production_workflow import read
    data = load(project)
    if not data:
        return
    stamp = file_hash(project / 'timeline.json')
    digest = file_hash(media)
    receipt = read(project / MUX)
    if (receipt.get('timeline_sha256') != stamp or not receipt.get('audio_stream_sha256')
            or receipt.get('narration_sha256') != timeline.get('narration_sha256')):
        raise ValueError('缺少当前时间轴与重录母带的实际合成凭据。')
    if source is None:
        if receipt['mp4_sha256'] != digest:
            raise ValueError('当前 MP4 与实际合成凭据不符。')
    elif (receipt['mp4_sha256'] != file_hash(source)
          or master_stream_hash(media, timeline['duration']) != receipt['audio_stream_sha256']):
        raise ValueError('带字幕 MP4 与已核对的原合成音轨不符。')
    if digest == data['mp4_sha256'] and stamp == data['timeline_sha256']:
        return
    if source is None:
        _apply_takes(data, project, timeline)
    times = segment_map(timeline)
    keys = {key for item in data['items'].values() for key in item['segment_ids']}
    if keys - times.keys():
        raise ValueError('本轮登记的出现位置缺失于导出时间轴。')
    decoded = segment_hashes(media, times, keys)
    for item in data['items'].values():
        start, end, cue = times[item['segment_id']]
        text = cue.get(item['text_field'], cue.get('tts', ''))
        if text != item['source_text']:
            raise ValueError('本轮登记的出现位置与导出时的实际讲稿不符。')
        _, interval, at, precision = timed_sentence(text, item['offset'], item['end_offset'], cue, (start, end))
        if item.get('review_anchors'):
            interval = positioned_window(item['review_anchors'],times)
        elif len(item['segment_ids']) > 1:
            interval = [start, times[item['segment_ids'][-1]][1]]
        state = (RERECORD if item.get('manual_rerecord') else
                 DISPUTED if item.get('kind')=='recognition-dispute' else 'registered')
        # A legacy baseline may have only decoded hashes. Exact old PCM also
        # vetoes a claimed replacement after re-packaging the same audio.
        if (item.get('recording', {}).get('timeline_sha256') == stamp and all(
                decoded[key] != previous['mp4_audio_hash']
                for key, previous in item['original_segments'].items())):
            state = 'muxed_in_mp4'
        transition(item, state, mp4_sha256=digest, current_time=at,
                   replacement_mp4_sha256=digest if state=='muxed_in_mp4' else None,
                   current_time_precision=precision, current_window=interval,
                   mp4_audio_hashes={key: decoded[key] for key in item['segment_ids']})
    if file_hash(media) != digest or file_hash(project / 'timeline.json') != stamp:
        raise ValueError('登记合成结果时 MP4 或时间轴已更换。')
    data.update(mp4_sha256=digest, timeline_sha256=stamp, file=str(media.resolve()),
                audio_stream_sha256=receipt['audio_stream_sha256'])
    store(project, data)


def inspected(project, media=None):
    """Validate the exact selected MP4, the timeline, and the registered scope."""
    from production_workflow import read
    data = load(project)
    plan = read(project / 'revision-plan.json')
    if not data:
        if plan.get('occurrences'):
            raise ValueError('本轮全课修订账本缺失。')
        return {}
    ids = [key for keys in data['classes'].values() for key in keys]
    planned = plan.get('occurrences')
    promoted = data.get('interactive_occurrences',[])
    if (not isinstance(planned,list) or not isinstance(promoted,list)
            or len(ids) != len(set(ids)) or set(ids) != set(data['items'])
            or len(planned)!=len(set(planned)) or len(promoted)!=len(set(promoted))
            or set(ids) != (set(planned) | set(promoted))):
        raise ValueError('本轮修订账本有漏项或重复，须保留登记的全部出现编号。')
    for selector, keys in data['classes'].items():
        for key in keys:
            item = data['items'][key]
            if (item['selector'] != selector or item['occurrence_id'] != key
                    or item['status'] not in STATES):
                raise ValueError(f'账本出现编号或状态不符：{key}')
    selected = project / data['file']
    media = selected if media is None else project / media
    if (not media.is_file() or file_hash(media) != data['mp4_sha256']
            or file_hash(project / 'timeline.json') != data['timeline_sha256']):
        raise ValueError('所选 MP4 或时间轴与修订账本指纹不一致。请使用本轮实际合成的版本。')
    return data


def replaced_in_picture(item,data):
    return (item.get('replacement_mp4_sha256')==data['mp4_sha256'] or
            (item.get('status') in {'muxed_in_mp4','verified'} and
             item.get('mp4_sha256')==data['mp4_sha256'])) and (
        item.get('recording',{}).get('timeline_sha256')==data['timeline_sha256']
        and item.get('mp4_audio_hashes') and item.get('audio_hash'))


def resolved_in_picture(item,data):
    review = item.get('review', {})
    return (item['status'] in DONE and item.get('mp4_sha256') == data['mp4_sha256']
            and review.get('mp4_sha256') == data['mp4_sha256']
            and review.get('reviewer') and review.get('evidence') and review.get('clip_sha256')
            and (replaced_in_picture(item,data) if item['status'] == 'verified' else review.get('reason')))


def coverage(project, media=None):
    findings = []
    try:
        data = inspected(project, media)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        findings.append({'code': 'revision-media-mismatch', 'message': str(exc)})
        try:
            data = load(project)
        except (OSError, ValueError):
            data = {}
    if not data:
        return {}, findings
    resolved = {key for key,item in data['items'].items() if not findings and resolved_in_picture(item,data)}
    groups = {}
    for label, ids in data['classes'].items():
        items = [data['items'][key] for key in ids if key in data['items']]
        groups[label] = {'total': len(ids),
                         'muxed': sum(bool(replaced_in_picture(r,data)) for r in items),
                         'waived': sum(r['status'] == 'waived' and r['occurrence_id'] in resolved for r in items),
                         'pending': len(ids) - len(resolved.intersection(ids))}
    for key, item in data['items'].items():
        if key not in resolved:
            at = item.get('current_time', item['original_time'])
            findings.append({'code': 'revision-occurrence-pending', 'occurrence_id': key,
                             'segment_id': item['segment_id'], 'seconds': at,
                             'original_seconds': item['original_time'], 'status': item['status'],
                             'message': f"{key} · {item['segment_id']} · {at:.3f} 秒 · {item['status']}"})
    return {'mp4_sha256': data['mp4_sha256'], 'file': data['file'], 'classes': groups}, findings


def review(project, identity, state, reviewer, evidence, reason=None):
    from revision_review import review_single
    return review_single(project,identity,state,reviewer,evidence,reason)


def advisory_report(project, media_sha):
    from production_workflow import read
    data = read(project/'revision-advisories.json')
    return data if data.get('sha256')==media_sha else {}


def card_groups(data):
    groups = {}
    for key, item in data['items'].items():
        segment = item['segment_ids'][-1] if item.get('kind') in {'tight-join','join-transient','level-jump'} else item['segment_id']
        groups.setdefault(segment, []).append(key)

    def priority(key):
        item = data['items'][key]
        return (bool(resolved_in_picture(item,data)), -item.get('severity_score',1),
                item.get('current_time',item['original_time']))

    return sorted((sorted(keys,key=priority) for keys in groups.values()),key=lambda keys:priority(keys[0]))


def listening_reel(project, data, media):
    from production_workflow import read
    out = project / 'revision-review'
    out.mkdir(exist_ok=True)
    name = data['mp4_sha256']
    current = out / name
    current.mkdir(exist_ok=True)
    timeline = read(project / 'timeline.json')
    times = segment_map(timeline)
    clips, intervals = {}, {}
    selected = {}
    from revision_review import advisory_entries
    advisory = advisory_entries(data,advisory_report(project,name),times)
    for item in data['items'].values():
        key = item['occurrence_id']
        start, end, cue = times[item['segment_id']]
        _, fallback, _, _ = timed_sentence(item['source_text'], item['offset'], item['end_offset'], cue, (start, end))
        interval = item.get('current_window', fallback)
        if not item.get('review_anchors') and len(item['segment_ids']) > 1:
            interval = [start, times[item['segment_ids'][-1]][1]]
        selected[key] = tuple(interval)
    selected.update({key:tuple(item['current_window']) for key,item in advisory.items()})
    groups = card_groups(data)
    grouped_intervals = {keys[0]: (min(selected[key][0] for key in keys),
                                   max(selected[key][1] for key in keys)) for keys in groups}
    selected.update({f'card:{key}': window for key,window in grouped_intervals.items()
                     if window != selected[key]})
    with tempfile.TemporaryFile() as pcm:
        subprocess.run(pcm_command(media)+['-f','s16le','-'],stdout=pcm,check=True)
        sample_count=pcm.tell()//2
        for key,window in selected.items():
            if window not in intervals:
                target = current / (sha256(repr(window).encode()).hexdigest()[:20] + '.wav')
                a,b=max(0,round(window[0]*RATE)),min(sample_count,round(window[1]*RATE))
                if b<=a:
                    raise ValueError(f'{key} 的试听范围超出 MP4 音轨。')
                pcm.seek(2*a)
                raw=pcm.read(2*(b-a))
                with tempfile.TemporaryDirectory(dir=current) as tmp:
                    part=Path(tmp)/'clip.wav'
                    with wave.open(str(part),'wb') as wav:
                        wav.setparams((1,2,RATE,0,'NONE','not compressed'))
                        wav.writeframes(raw)
                    part.replace(target)
                intervals[window]={'file':target.relative_to(project).as_posix(),'sha256':file_hash(target)}
            clips[key]={**intervals[window],'seconds':list(window)}
    for keys in groups:
        primary = clips.pop('card:'+keys[0], clips[keys[0]])
        for key in keys:
            clips[key].update(status=data['items'][key]['status'],card_file=primary['file'],
                              card_sha256=primary['sha256'])
    advisory_clips = {key:clips.pop(key) for key in advisory}
    with edit_lock(project):
        return finish_listening_reel(project,data,media,out,clips,advisory,advisory_clips)


def finish_listening_reel(project, data, media, out, clips, advisory=None, advisory_clips=None):
    from production_workflow import save
    if inspected(project, media) != data:
        raise ValueError('截取期间已换版。请重新生成当前版本的试听清单。')
    report, _ = coverage(project, media)
    write_listening_page(out,data,report,clips,advisory,advisory_clips)
    result = {'media_sha256':data['mp4_sha256'],'timeline_sha256':data['timeline_sha256'],
              'coverage':report,'occurrence_clips':clips,
              'advisory_entries':advisory or {},'advisory_clips':advisory_clips or {},
              'file': 'revision-review/试听清单.html'}
    save(out/'index.json', result)
    return result


def write_listening_page(out, data, report, clips, advisory=None, advisory_clips=None):
    from revision_review import REVIEW_TOP, controls, review_meta, static_review_meta
    advisory, advisory_clips = advisory or {}, advisory_clips or {}
    meta = review_meta(data,clips,advisory,advisory_clips)
    html = ['<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>修订试听清单</title>',
            '<meta name="viewport" content="width=device-width,initial-scale=1">',
            '<style>body{font:16px/1.6 system-ui,sans-serif;margin:2rem auto;max-width:56rem;padding:0 1rem}'
            'th,td{padding:.4rem .65rem;text-align:left;border-bottom:1px solid #ddd}'
            'article{padding:.7rem 0;border-bottom:1px solid #ddd}audio{width:min(100%,32rem)}'
            'textarea{width:100%;box-sizing:border-box;font:inherit}fieldset{margin:.5rem 0}'
            'button,select,input{font:inherit}.review-tag{display:inline-block;margin-right:.8rem}'
            'section,details{margin:1rem 0}[hidden]{display:none!important}</style>',
            '<h1>本轮覆盖率看板</h1>', '<p>当前 MP4 SHA-256 · '+escape(data['mp4_sha256'][:8])+'</p>',
            REVIEW_TOP,
            '<table><thead><tr><th>问题</th><th>总数 N</th><th>已替换入片</th><th>豁免</th><th>待复查</th></tr></thead><tbody>']
    for label, counts in report['classes'].items():
        html.append(f"<tr><td>{escape(label)}</td>" + ''.join(f"<td>{counts[k]}</td>"
                    for k in ('total', 'muxed', 'waived', 'pending'))+'</tr>')
    html.append('</tbody></table><h2>阻断项及修订待办</h2>')

    def player(path):
        target = Path(path).relative_to('revision-review').as_posix()
        return f'<audio controls preload="none" src="{escape(target,quote=True)}"></audio>'

    for keys in card_groups(data):
        html.append('<article>')
        source_groups = {}
        for key in keys:
            source_groups.setdefault(meta['entries'][key]['clip_file'],[]).append(key)
        for path, group in source_groups.items():
            html.append(player(path))
            for key in group:
                item = data['items'][key]
                html.append('<p>'+escape(
                    f"{key} · {item['status']} · 原片 {item['original_time']:.3f} 秒 · "
                    f"当前 {item.get('current_time', item['original_time']):.3f} 秒 · {item['original_sentence']}")
                    +'</p>'+dispute_html(item)+controls(key,meta['entries'][key]))
        html.append('</article>')
    advisories = advisory_report(out.parent,data['mp4_sha256'])
    if advisories.get('items'):
        labels = {'level-jump':'响度波动','tight-join':'句间急接','join-transient':'接缝点击候选',
                  'click':'句内点击候选','long-join':'句间长停顿','in-sentence-pause':'句内异常断停',
                  'split-phrase':'词内停顿','alignment-pending':'对齐待复听','tone-advisory':'声调待复听',
                  'letter-advisory':'字母待复听','learned-pronunciation':'已知识音偏差'}
        html.append(f"<details><summary>提示级 · {len(advisories['items'])} 项</summary><ul>")
        for kind,count in sorted(advisories['counts'].items()):
            html.append('<li>'+escape(f'{labels.get(kind,kind)} · {count} 项')+'</li>')
        html.append('</ul><p>完整提示及识音详见 <a href="../revision-advisories.json">提示级报告</a>。</p>')
        for key, item in advisory.items():
            entry = meta['entries'][key]
            label = labels.get(item['kind'],item['kind'])
            label += f" · {item['current_time']:.3f} 秒"
            if entry['outcome']:
                label += ' · '+entry['outcome']
            html.append('<article><p>'+escape(label+' · '+item['original_sentence'])+'</p>'
                        +dispute_html(item)+player(entry['clip_file'])+controls(key,entry)+'</article>')
        html.append('</details>')
    html.extend([static_review_meta(meta),'</html>'])
    (out/'试听清单.html').write_text('\n'.join(html), encoding='utf-8')


def dispute_html(item):
    observations = item.get('observations',[])
    if len(observations)<2:
        labels={'quiet_seconds':('实际静音',' 秒'),'peak_step':('瞬时振幅阶跃',' FS'),
                'change_db':('后句相对前句的响度变化',' dB')}
        return ''.join('<p>'+escape(f"{label}　{item['evidence'][key]}{unit}")+'</p>'
                       for key,(label,unit) in labels.items() if key in item.get('evidence',{}))
    header = '识音参考' if item.get('advisory') else '识音分歧'
    content = [f'<div><p><strong>{header}</strong>　目标 '+escape(item.get('expected') or '按原句复听')+'</p>']
    for index in range(0,len(observations)-1,2):
        pair = observations[index:index+2]
        tokens = [row['text'].split() for row in pair]
        matches = list(SequenceMatcher(a=tokens[0],b=tokens[1],autojunk=False).get_opcodes())
        for i,row in enumerate(pair):
            parts = []
            for tag,a,b,c,d in matches:
                start,end = (a,b) if i==0 else (c,d)
                words = escape(' '.join(tokens[i][start:end]))
                if words:
                    parts.append(words if tag=='equal' else '<mark>'+words+'</mark>')
            verdict = {True:'支持目标',False:'未支持目标',None:'定位不足'}[row.get('supports_target')]
            count = '' if row.get('letter_count') is None else f" · 字母名 {row['letter_count']} 次"
            bounds = row.get('window') or row.get('times', [])
            timing = f" · {bounds[0]:.2f}–{bounds[-1]:.2f} 秒" if bounds else ''
            decision = escape(verdict+count)
            peer = pair[1-i]
            if (row.get('supports_target'),row.get('letter_count')) != (peer.get('supports_target'),peer.get('letter_count')):
                decision = '<mark>'+decision+'</mark>'
            content.append('<p>'+escape(row['detector'])+'　'+(' '.join(parts) or '<mark>未定位</mark>')
                           +'　'+decision+escape(timing)+'</p>')
    return ''.join(content)+'</div>'
