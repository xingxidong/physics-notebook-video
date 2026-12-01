"""Local Mandarin tone evidence for each occurrence of a classroom term."""
import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from feedback_bank import save_report
from term_flow import RATE, identify
from tone_review import _digest


VERSION = '1.1.1'
MODEL = 'zipa-small-crctc-500k'
PRECISION = 'int8'
ENV = Path.home() / '.cache' / 'physics-notebook-video' / f'pronunciada-{VERSION}'
PYTHON = ENV / ('Scripts/python.exe' if sys.platform == 'win32' else 'bin/python')
FIELDS = ('id', 'page', 'cue', 'term', 'expected', 'offset', 'end_offset',
          'text', 'cue_start', 'cue_end', 'timing', 'start', 'end', 'split_in_script')


def install():
    """Install and download model weights once, independently of the TTS runtime."""
    dependency = f'pronunciada[zh]=={VERSION}'
    if not PYTHON.is_file():
        uv = shutil.which('uv')
        command = [uv, 'venv', '--python', '3.11', str(ENV)] if uv else [
            sys.executable, '-m', 'venv', str(ENV)]
        subprocess.run(command, check=True)
    uv = shutil.which('uv')
    command = [uv, 'pip', 'install', '--python', str(PYTHON), dependency] if uv else [
        str(PYTHON), '-m', 'pip', 'install', dependency]
    try:
        subprocess.run(command, check=True)
        subprocess.run([str(PYTHON), '-c',
                        'from pronunciada import Scorer; '
                        f'Scorer("zh", model={MODEL!r}, precision={PRECISION!r}, threads=2)'],
                       check=True)
    except subprocess.CalledProcessError as exc:
        raise ValueError('本地声调检测安装失败，请检查上方的安装输出。') from exc
    return dict(status='ready', version=VERSION, model=MODEL, precision=PRECISION, python=str(PYTHON))


def run(project, timeline, media, *, stage, lesson=None, rows=None):
    media = Path(media).resolve()
    path = project / f'{stage}-pronunciation-audit.json'
    rows = identify(timeline, lesson) if rows is None else rows
    rows = [{field: row.get(field) for field in FIELDS} for row in rows]
    request = dict(stage=stage, file=str(media), sha256=_digest(media), rows=rows,
                   runtime=dict(version=VERSION, model=MODEL, precision=PRECISION))
    key = sha256(json.dumps([_digest(Path(__file__)), request], sort_keys=True).encode()).hexdigest()
    if path.is_file():
        try:
            previous = json.loads(path.read_text())
        except (OSError, ValueError):
            previous = {}
        if previous.get('key') == key and previous.get('status') in ('measured', 'no_terms'):
            return previous
    result = dict(status='no_terms', total=len(rows), statuses={}, items=[])
    if rows and not PYTHON.is_file():
        result.update(status='unavailable', reason='运行 platform_install.py pronunciation-audit 安装本地检测模型。')
    elif rows:
        with tempfile.TemporaryDirectory() as tmp:
            source, output = (Path(tmp) / name for name in ('request.json', 'result.json'))
            source.write_text(json.dumps(request, ensure_ascii=False), encoding='utf-8')
            try:
                subprocess.run([str(PYTHON), str(Path(__file__).resolve()), '--worker', str(source), str(output)],
                               check=True, capture_output=True, text=True, timeout=600)
                result = json.loads(output.read_text())
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                message = getattr(exc, 'stderr', None) or str(exc)
                if isinstance(message,bytes):
                    message = message.decode(errors='replace')
                result.update(status='unavailable', reason=message.strip().splitlines()[-1])
    if _digest(media) != request['sha256']:
        raise ValueError('声调检测期间文件已更换，请重新检查。')
    result.update({k: v for k, v in request.items() if k != 'rows'}, key=key)
    save_report(path, result)
    return result


def corroborate(project, report):
    """Prioritize the same alternate tone at the same location in both detectors."""
    path = project/'final-physics-term-probes.json'
    try:
        prior = json.loads(path.read_text())
    except (OSError, ValueError):
        prior = {}
    if report['status'] != 'measured' or prior.get('sha256') != report['sha256']:
        return {'status': 'unavailable'}
    by_id = {row['id']: row for row in prior.get('items', [])}
    priority = {}
    disputes = []
    for row in report['items']:
        earlier = by_id.get(row['id'])
        if earlier and earlier['expected'] == row['expected']:
            readings = earlier.get('observations', [])
            syllables = row['syllables']
            if (len(readings)==2 and syllables and
                    all(s['status'] in ('supports_target','possible_mismatch') for s in syllables)):
                heard = [s['heard'] for s in syllables]
                tones = ' '.join(s['char']+str(tone) for s,tone in zip(syllables,heard))
                supported = all(s['status']=='supports_target' for s in syllables)
                for reading in readings:
                    times = reading.get('times', [])
                    prior_tones = [int(p[-1]) if p[-1:] in ('1','2','3','4','5') else None
                                   for p in reading['text'].split()]
                    tone_differs = (len(prior_tones)==len(heard) and None not in prior_tones
                                    and prior_tones!=heard)
                    if (len(times)==len(syllables) and reading['supports_target'] is not None and
                            all(s['start']-.2 <= t <= s['end']+.2 for s,t in zip(syllables,times)) and
                            (reading['supports_target'] != supported or
                             (not supported and tone_differs))):
                        disputes.append(dict(id=row['id'],page=row['page'],cue=row['cue'],term=row['term'],
                            offset=earlier['offset'],expected=row['expected'],time=row['time'],
                            observations=[reading,dict(detector='声调模型',text=tones,
                                window=[syllables[0]['start'],syllables[-1]['end']],
                                supports_target=supported)]))
                        break
        if (row['status'] != 'possible_mismatch' or not earlier or
                earlier['expected'] != row['expected'] or earlier['status'] != 'possible_mismatch'):
            continue
        for i, sound in enumerate(row['syllables']):
            if sound['status'] != 'possible_mismatch':
                continue
            wanted = row['expected'].split()[i][:-1].casefold().replace('ü', 'v')
            windows = earlier.get('heard_windows', [])
            if len(windows) < 2 or not all(
                    i < len(w['syllables']) and w['syllables'][i] == wanted + str(sound['heard'])
                    and i < len(w['times']) and sound['start'] - .2 <= w['times'][i] <= sound['end'] + .2
                    for w in windows):
                continue
            key = (row['page'], row['cue'], sound['start'], sound['char'])
            priority.setdefault(key, dict(page=row['page'], cue=row['cue'], term=row['term'],
                                         text=row['text'], **sound))
    return {'status': 'compared', 'positions': len(priority),
            'priority': sorted(priority.values(), key=lambda row: row['start']),
            'disputes': [], 'tone_advisories': disputes}


def attach_comparison(project, report):
    comparison = corroborate(project, report)
    if report.get('comparison') != comparison:
        report = {**report, 'comparison': comparison}
        save_report(project/'final-pronunciation-audit.json', report)
    return report


def tone_reference(scorer, text, rows):
    """Map literal character offsets to syllables and use the classroom cards' tones."""
    reference = scorer.g2p(text)
    positions = {}
    for word in reference.words:
        start, end = word.char_span
        indices = range(*word.syllables)
        if 0 <= start < end <= len(text) and text[start:end] == ''.join(
                reference.syllables[i].text for i in indices) and end - start == len(indices):
            positions.update(zip(range(start, end), indices))
    requested = defaultdict(set)
    terms = {}
    for row in rows:
        if row['split_in_script'] or not row['expected']:
            continue
        start, end = row['offset'], row['end_offset']
        if not (isinstance(start, int) and isinstance(end, int) and
                0 <= start < end <= len(text) and text[start:end] == row['term']):
            continue
        tones = re.findall(r'[^\s\d]+([1-5])(?=\s|$)', row['expected'])
        indices = [positions.get(i) for i in range(start, end)]
        if None in indices or len(indices) != len(tones):
            continue
        terms[row['id']] = indices
        for i, tone in zip(indices, tones):
            requested[i].add(int(tone))
    following = {i: positions[offset+1] for offset, i in positions.items() if offset+1 in positions}
    for i, tones in requested.items():
        if len(tones) != 1:
            continue
        tone, = tones
        syllable = reference.syllables[i]
        if syllable.tone_lexical != tone:
            syllable.tone = syllable.tone_lexical = tone
            syllable.tone_alts = []
        next_i = following.get(i)
        if tone == 3 and next_i is not None and requested.get(
                next_i, {reference.syllables[next_i].tone_lexical}) == {3}:
            syllable.tone_alts = sorted({*syllable.tone_alts, 2, 3})
    return reference, {k: v for k, v in terms.items() if all(len(requested[i]) == 1 for i in v)}


def evaluate(scorer, samples, start, rows):
    reference, terms = tone_reference(scorer, rows[0]['text'], rows)
    syllables = []
    if terms:
        result = scorer.score(samples, reference)
        if len(result.words) == len(reference.words) and all(
                len(word.syllables) == ref_word.syllables[1] - ref_word.syllables[0]
                for word, ref_word in zip(result.words, reference.words)):
            syllables = [(s, word.sounds_prob) for word in result.words for s in word.syllables]
    items = []
    for row in rows:
        item = {k: row[k] for k in ('id', 'page', 'cue', 'term', 'expected', 'text')}
        evidence = []
        indices = terms.get(row['id'], []) if syllables else []
        for i in indices:
            actual, sounds = syllables[i]
            expected = reference.syllables[i]
            allowed = {expected.tone, *expected.tone_alts}
            aligned = (actual.text == expected.text and actual.end > actual.start and
                       (row['timing'] != 'word' or
                        (start + actual.end >= row['start'] - .3 and start + actual.start <= row['end'] + .3)))
            reliable = aligned and sounds is not None and sounds >= .75 and actual.tone_heard is not None
            status = 'uncertain'
            if reliable and actual.tone_heard in allowed:
                status = 'supports_target'
            elif reliable and actual.tone_prob is not None and actual.tone_prob <= .25:
                status = 'possible_mismatch'
            evidence.append(dict(char=actual.text, start=round(start + actual.start, 3),
                                 end=round(start + actual.end, 3), expected=sorted(allowed),
                                 heard=actual.tone_heard, target_probability=actual.tone_prob,
                                 sounds_probability=sounds, status=status))
        statuses = {x['status'] for x in evidence}
        status = ('possible_mismatch' if 'possible_mismatch' in statuses else
                  'supports_target' if statuses == {'supports_target'} else 'uncertain')
        item.update(status=status, time=evidence[0]['start'] if evidence else row['start'], syllables=evidence)
        items.append(item)
    return items


def worker(source, output):
    import numpy as np
    from pronunciada import Scorer
    from pronunciada.acoustic import model_cached

    if not model_cached(MODEL, PRECISION):
        raise ValueError('本地检测模型尚未下载，请运行 platform_install.py pronunciation-audit。')
    request = json.loads(Path(source).read_text())
    groups = defaultdict(list)
    for row in request['rows']:
        groups[(row['page'], row['cue'], row['text'], row['cue_start'], row['cue_end'])].append(row)
    scorer = Scorer('zh', model=MODEL, precision=PRECISION, threads=2)
    checked = []
    with tempfile.TemporaryFile() as pcm:
        subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-xerror', '-i', request['file'], '-map', '0:a:0',
                        '-ac', '1', '-ar', str(RATE), '-f', 's16le', 'pipe:1'], stdout=pcm, check=True)
        length = pcm.tell() // 2
        for (_, _, _, start, end), rows in groups.items():
            first, last = max(0, round(start*RATE)), min(length, round(end*RATE))
            if not 0 <= first < last or end > length/RATE + .08:
                raise ValueError('术语所在语段超出音轨，请核对当前时间轴。')
            pcm.seek(2*first)
            samples = np.frombuffer(pcm.read(2*(last-first)), dtype='<i2').astype('float32') / 32768
            checked.extend(evaluate(scorer, samples, first/RATE, rows))
    save_report(Path(output), dict(status='measured', items=checked, total=len(checked),
                                  statuses=dict(Counter(row['status'] for row in checked))))


def main():
    if len(sys.argv) == 4 and sys.argv[1] == '--worker':
        worker(*sys.argv[2:])
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project', type=Path)
    parser.add_argument('--video-file', help='Check this exact MP4 instead of narration.wav')
    args = parser.parse_args()
    from production_workflow import project_command
    return project_command(args.project, getattr(args,'command','pronunciation_audit'), _run_cli, args, parser)


def _run_cli(args, parser):
    from course import compile_lesson, digest
    project = args.project.resolve()
    timeline = json.loads((project / 'timeline.json').read_text())
    lesson, _ = compile_lesson(project)
    if timeline.get('draft') or timeline.get('lesson_sha256') != digest(lesson):
        parser.error('请先生成与当前课程源一致的正式配音时间轴。')
    path = project / (args.video_file or 'narration.wav')
    result = run(project, timeline, path, stage='final' if args.video_file else 'narration', lesson=lesson)
    output = {k: v for k, v in result.items() if k not in ('items', 'comparison')}
    if args.video_file:
        comparison = attach_comparison(project, result)['comparison']
        output['comparison'] = {k: v for k, v in comparison.items() if k != 'priority'}
    print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
