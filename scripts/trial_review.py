"""Record actual listening results in the skill's portable learning database."""
from contextlib import closing
from functools import lru_cache
import copy
import hashlib
import json
from pathlib import Path
import re
import sqlite3

from feedback_bank import database, record, save_report
from learning_bundle import keep_sample, TRIAL_REVIEWS
from trial_materials import fingerprint, refresh


def speech_identity(speech):
    def clean(value):
        if isinstance(value, dict):
            return {k: clean(v) for k, v in value.items()
                    if not re.search(r'api.?key|secret|password|^(?:access_|auth_|bearer_)?token$|authorization|headers|\.env', k, re.I)}
        if isinstance(value, list):
            return [clean(v) for v in value]
        return value
    config = clean(speech)
    ref = speech.get('qwen', {}).get('reference_audio')
    if ref and Path(ref).is_file():
        config['reference_audio_sha256'] = hashlib.sha256(Path(ref).read_bytes()).hexdigest()
    return fingerprint(config)


def evidence_token(row, identity):
    evidence=[row['material_fingerprint'],identity,row['audio_sha256'],row.get('synthesis_signature'),
              row.get('synthesis'),row.get('planned_input')]
    if 'preset_pace' in row or 'teaching_preset' in row:
        evidence.append([row.get('teaching_preset'),row.get('preset_pace')])
    return fingerprint(evidence)


def judgment_template(run):
    return {'reviewer': '', 'basis': 'producer_listening', 'evidence': '',
            'items': [{'id': r['id'], 'token': r['review_token'],
                       'checks': {c['id']: {'status': 'pending', 'note': ''} for c in r['checks']}}
                      for r in run['items']]}


def review_status(row):
    checks = row.get('listening', {}).get('checks', {})
    statuses = [checks.get(c['id'], {}).get('status', 'pending') for c in row['checks']]
    if 'wrong' in statuses:
        return 'needs_revision'
    return 'passed' if statuses and all(x == 'ok' for x in statuses) else 'pending'


def voice_profile(signature):
    fields = ('backend','engine','voice','model','speed','reference_sha256')
    if any(field not in signature for field in fields):
        raise ValueError('音色锁：试音缺少完整的引擎、音色、参考指纹或语速；请重新试音并确认。')
    optional = ('model_files_sha256','reference_text_sha256','recording_set_sha256','resource_id','host')
    return {field:signature[field] for field in (*fields,*optional) if field in signature}


def verify_request(approved, actual, cue_id):
    if approved == actual:
        return
    labels = dict(backend='后端',engine='引擎',voice='音色 ID',model='模型',speed='语速',
                  reference_sha256='参考录音 SHA-256', reference_text_sha256='参考录音文字',
                  model_files_sha256='模型文件指纹',recording_set_sha256='导入录音清单',
                  resource_id='服务资源',host='服务地址')
    differences = [labels.get(key,key) for key in sorted(approved.keys() | actual.keys())
                   if approved.get(key)!=actual.get(key) or (key in approved)!=(key in actual)]
    speed = f'（已批准 {approved["speed"]:g}，当前 {actual["speed"]:g}）' if (
            '语速' in differences and 'speed' in approved and 'speed' in actual) else ''
    raise ValueError(f'音色锁：{cue_id} 的{"、".join(differences)}与已批准试音不符{speed}。'
                     '请恢复已批准配置，或重新试音并确认。')


def recordings(project):
    """Bind external or teacher-recorded audio to the actual set sent for approval."""
    source=Path(project)/'lesson.json'
    if not source.is_file():
        return {}
    found={}
    for pi,page in enumerate(json.loads(source.read_text()).get('pages',[]),1):
        pid=page.get('id',f'p{pi:02d}')
        for ci,cue in enumerate(page.get('cues',[]),1):
            if cue.get('audio'):
                key=f"{pid}/{cue.get('id',f'{pid}-c{ci:02d}')}"
                path=Path(project)/Path(cue['audio']).expanduser()
                stat=path.stat()
                found[key]=_recording_hash(path.resolve(),stat.st_size,stat.st_mtime_ns,stat.st_ctime_ns)
    return found


@lru_cache(maxsize=512)
def _recording_hash(path,size,modified,changed):
    from handout_bundle import digest
    return digest(path)


def recording_set(project):
    return fingerprint(recordings(project))


def verify_recording(project,cue,sha):
    address=cue.get('_voice_address')
    if address:
        approved = recordings(project).get(address)
    else:
        matches=[value for key,value in recordings(project).items() if key.rsplit('/',1)[1]==cue['id']]
        approved=matches[0] if len(matches)==1 else None
    if not approved or approved!=sha:
        raise ValueError(f"音色锁：{cue['id']} 的导入录音不在本课获批的读音文件清单中。")

def author_confirmation(folder, run):
    # Bind the author reply to the audio and source actually submitted.
    path = folder / 'author-confirmation.json'
    if not path.is_file():
        return ''
    decision = json.loads(path.read_text())
    tokens = [row['review_token'] for row in run['items']]
    if decision.get('tokens') == tokens and decision.get('source') == run.get('source_plan'):
        return decision.get('feedback', '').strip()
    return ''


def confirm_submitted_samples(project, feedback):
    folder = Path(project) / 'voice-trial'
    run = json.loads((folder / 'trial-results.json').read_text())
    if not feedback.strip() or not run.get('items'):
        raise ValueError('请提供作者对已送审试音的实际确认原话。')
    validate_run(folder, run)
    save_report(folder / 'author-confirmation.json', {
        'feedback': feedback.strip(),
        'tokens': [row['review_token'] for row in run['items']],
        'source': run['source_plan'],
    })


def require_target_voice(project, speech, *, allow_pending=False):
    """Use the actual accepted trial as the speaking voice for a new course."""
    folder = Path(project) / 'voice-trial'
    path = folder / 'trial-results.json'
    if not path.is_file():
        raise ValueError('音色锁：正式配音前请在 voice-trial 生成目标音色试音，并登记实际审听。')
    run = json.loads(path.read_text())
    rows = run.get('items', [])
    if run.get('schema') != 2 or not rows:
        raise ValueError('目标音色需要当前项目的实际试音文件。')
    source_project = run.get('source_plan',{}).get('project')
    if not source_project or Path(source_project).resolve()!=Path(project).resolve():
        raise ValueError('请用当前项目的试音计划录制并登记目标音色。')
    if not any(row.get('origin')=='lesson' for row in rows):
        raise ValueError('试音需包含本课的一段真实口播。')
    statuses = [review_status(row) for row in rows]
    accepted_by_author = author_confirmation(folder, run)
    if 'needs_revision' in statuses or ('pending' in statuses and not accepted_by_author and not allow_pending):
        raise ValueError('目标音色试音仍有未确认或待修项目，请检查试音与作者确认记录。')
    validate_run(folder, run)
    target = voice_profile(rows[0].get('synthesis_signature', {}))
    if any(voice_profile(row.get('synthesis_signature', {})) != target for row in rows):
        raise ValueError('音色锁：当前试音包含不同引擎、音色或语速，请保留同一套实际试听。')
    from voice import request_profile
    expected=request_profile(project,speech)
    verify_request(target,expected,'课程配音配置')
    evidence = {'schema':1,'profile_sha256':fingerprint(target),
                'trial_sha256': fingerprint([row['review_token'] for row in rows]),
                'reviewed_samples': statuses.count('passed')}
    from speech_plan import apply,lesson_paces
    source=Path(project)/'lesson.json'
    if source.is_file():
        raw=json.loads(source.read_text())
        preset=raw.get('teaching_preset')
        if preset:
            resolved,_=apply(project,raw)
            required=lesson_paces(resolved)
            present={row.get('preset_pace') for row in rows
                     if row.get('origin')=='lesson' and row.get('teaching_preset')==preset}
            if required-present:
                raise ValueError('音色锁：缺少该教学预设的实际节奏试音，倍率 '+', '.join(
                    f'{n:g}' for n in sorted(required-present))+'。')
            assignment={p.get('id',f'p{i:02d}')+'/'+c['id']:float(c.get('_delivery_pace',1))
                        for i,p in enumerate(resolved['pages'],1) for c in p['cues']}
            evidence['teaching_preset_sha256']=fingerprint([preset,assignment])
    if accepted_by_author:
        evidence['author_confirmation_sha256'] = fingerprint(accepted_by_author)
    return target, evidence


def take_binding(evidence,cue, audio_sha, pcm_sha):
    values=[evidence['profile_sha256'],evidence['trial_sha256'],cue,audio_sha,pcm_sha]
    if 'teaching_preset_sha256' in evidence:
        values.append(evidence['teaching_preset_sha256'])
    return fingerprint(values)


def verify_locked_timeline(project,timeline):
    """Require the approved voice, aligned timeline and inspected master before mux."""
    from handout_bundle import digest
    if timeline.get('draft') or timeline.get('target_voice',{}).get('schema')!=1:
        raise ValueError('音色锁：正式合成需要本课获批试音和逐段配音凭据，请重新运行 build。')
    _,approved=require_target_voice(project,timeline['speech'])
    receipt=timeline['target_voice']
    if any(receipt.get(key)!=value for key,value in approved.items()):
        raise ValueError('音色锁：母带与本课已批准的试音不是同一版本。')
    if 'teaching_preset_sha256' in approved:
        assignment={p['id']+'/'+c['id']:float(c.get('delivery_pace',1))
                    for p in timeline['pages'] for c in p['cues']}
        if fingerprint([timeline.get('teaching_preset'),assignment])!=approved['teaching_preset_sha256']:
            raise ValueError('音色锁：正式时间轴的教学预设倍率与实际获批试音不一致。')
    wav=Path(project)/'narration.wav'
    if not wav.is_file() or digest(wav)!=timeline.get('narration_sha256'):
        raise ValueError('音色锁：当前母带与正式时间轴的 SHA-256 不符。')
    from production_workflow import read
    report=read(Path(project)/'audio-preflight.json')
    if (report.get('status')!='pass' or report.get('narration_sha256')!=timeline['narration_sha256']
            or fingerprint(report)!=timeline.get('audio_preflight_sha256')):
        raise ValueError('音色锁：当前母带缺少匹配的前置音频检查。')
    taken=set()
    import wave
    with wave.open(str(wav),'rb') as master:
        if (master.getnchannels(),master.getsampwidth(),master.getframerate())!=(1,2,24000):
            raise ValueError('音色锁：母带须为 24 kHz 单声道 PCM16。')
        if master.getnframes()!=round(timeline['duration']*24000):
            raise ValueError('音色锁：正式母带的样本数与时间轴不同。')
        for page in timeline['pages']:
            for cue in page['cues']:
                address=page['id']+'/'+cue['id']
                audio=cue.get('take_audio_sha256','')
                stamp=cue.get('audio_hash','')
                begin,end=(round((page['start']+cue[key])*24000) for key in ('start','end'))
                if (not 0<=begin<end<=master.getnframes()
                        or not all(isinstance(value,str) and re.fullmatch('[a-f0-9]{64}',value) for value in (audio,stamp))
                        or cue.get('voice_lock_sha256')!=take_binding(approved,address,audio,stamp)):
                    raise ValueError(f'音色锁：{address} 缺少与已批准音色相符的录音凭据。')
                master.setpos(begin)
                if hashlib.sha256(master.readframes(end-begin)).hexdigest()!=stamp:
                    raise ValueError(f'音色锁：正式母带里 {address} 的实际录音与凭据不符。')
                taken.add(cue['audio_take'])
    if not taken or len(taken)!=receipt.get('matched_takes'):
        raise ValueError('音色锁：母带语段覆盖数与已批准配音记录不符。')
    return approved


def validate_run(folder, run, ids=None):
    from trial_materials import lesson_stamp
    source = run.get('source_plan', {})
    if source.get('project') and lesson_stamp(source['project']) != source['lesson_files']:
        raise ValueError('课程源已改变，当前试音记录须重新生成。')
    for row in run['items']:
        if ids is not None and row['id'] not in ids:
            continue
        if refresh(row)['material_fingerprint'] != row['material_fingerprint']:
            raise ValueError('本句读音卡或反馈已改变，需要重新试音：' + row['id'])
        audio = folder / row['audio']
        if not audio.is_file() or hashlib.sha256(audio.read_bytes()).hexdigest() != row['audio_sha256']:
            raise ValueError('实际录音已改变或丢失：' + row['id'])
        if evidence_token(row, run['speech_fingerprint']) != row['review_token']:
            raise ValueError('模型、输入或录音记录已改变：' + row['id'])


def run_status(folder, run=None):
    folder = Path(folder).resolve()
    run = run or json.loads((folder / 'trial-results.json').read_text())
    rows = []
    for row in run['items']:
        try:
            validate_run(folder, run, {row['id']})
            rows.append({'id': row['id'], 'status': review_status(row)})
        except ValueError as exc:
            rows.append({'id': row['id'], 'status': 'stale', 'reason': str(exc)})
    return {'status': 'passed_for_recorded_sentences' if rows and all(r['status'] == 'passed' for r in rows) else 'needs_review',
            'items': rows, 'not_recorded': run.get('not_requested', []),
            'coverage': run.get('source_plan', {}).get('coverage', {}),
            'final_video_review_required': True}


def import_review(folder, judgments):
    folder = Path(folder).resolve()
    run = json.loads((folder / 'trial-results.json').read_text())
    if run.get('schema') != 2:
        raise ValueError('旧试音输出没有逐处检查指纹，请用新程序重新生成。')
    reviewer, evidence = judgments.get('reviewer', '').strip(), judgments.get('evidence', '').strip()
    basis = judgments.get('basis')
    if not reviewer or not evidence or basis not in ('producer_listening', 'author_listening'):
        raise ValueError('请填写实际审听者、听过的内容及依据；自动识别不能记成实听。')
    lookup = {r['id']: r for r in run['items']}
    entries = judgments.get('items', [])
    if not entries or len({x['id'] for x in entries}) != len(entries):
        raise ValueError('请提供不重复的实际审听句子。')
    validate_run(folder, run, {x['id'] for x in entries})
    # Validate all answers before changing the learning database.
    for entry in entries:
        row = lookup.get(entry['id'])
        if row is None or entry.get('token') != row['review_token']:
            raise ValueError('审听答卷与当前录音不符：' + entry['id'])
        known = {c['id'] for c in row['checks']}
        if not entry.get('checks') or set(entry['checks']) - known:
            raise ValueError('答卷包含未知检查位置或没有检查项。')
        for result in entry['checks'].values():
            if not isinstance(result, dict) or result.get('status') not in ('ok', 'wrong', 'unsure', 'pending'):
                raise ValueError('逐处检查使用 ok、wrong、unsure 或 pending。')
            if result['status'] == 'wrong' and not result.get('note', '').strip():
                raise ValueError('错音须记下实际听到的现象。')
    path = database().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    events = []
    for entry in entries:
        row = lookup[entry['id']]
        checks = copy.deepcopy(row.get('listening', {}).get('checks', {}))
        checks.update({k: v for k, v in entry['checks'].items() if v['status'] != 'pending'})
        row['listening'] = dict(reviewer=reviewer, basis=basis, evidence=evidence, checks=checks)
        row['review_status'] = review_status(row)
        sample = keep_sample(path, folder / row['audio'], row['audio_sha256'])
        data = {'case_id': row['id'], 'text': row['text'], 'origin': row['origin'],
                'targets': row['targets'], 'material_fingerprint': row['material_fingerprint'],
                'speech_fingerprint': run['speech_fingerprint'], 'review_token': row['review_token'],
                'sample': sample, 'sample_sha256': row['audio_sha256'],
                'listening': row['listening'], 'status': row['review_status']}
        events.append((fingerprint(data), row['id'], json.dumps(data, ensure_ascii=False, sort_keys=True)))
    with closing(sqlite3.connect(path, timeout=30)) as db, db:
        db.execute(TRIAL_REVIEWS)
        db.executemany('INSERT OR IGNORE INTO voice_trial_reviews(event_uid,case_id,payload) VALUES(?,?,?)', events)
    for entry in entries:
        row = lookup[entry['id']]
        targets = {t['id']: t for t in row['targets']}
        checks = {c['id']: c for c in row['checks']}
        for ident, result in entry['checks'].items():
            if result['status'] != 'wrong':
                continue
            check = checks[ident]
            target = targets.get(check.get('target'))
            note = result['note'].strip()
            if target and target['kind'] == 'letter':
                record('letters', target['term'], note, lesson='固定及扩展试音', at=row['id'], example=row['text'])
            elif target and check['axis'] == 'pronunciation' and len(target['term']) > 1:
                record('polyphones', target['term'], note, lesson='固定及扩展试音', at=row['id'], example=row['text'])
            elif target and len(target['term']) > 1:
                record('issues', 'term-flow-' + target['term'], note, match=target['term'],
                       example=row['text'], lesson='固定及扩展试音', at=row['id'])
            else:
                next_check = {'continuity':'接句与连贯性。','delivery':'语速和讲课口吻。',
                              'voice':'所选教师声音和上下句音色一致性。'}.get(check['axis'],'当前词的读音和连读。')
                record('issues', 'speech-trial-' + check['axis'] + '-' + fingerprint(row['text'])[:12],
                       note, match=row['text'], example=row['text'],
                       lesson='固定及扩展试音', at=row['id'],
                       takeaway='在新课整句中检查' + next_check)
    current = run_status(folder, run)
    run['status'] = current['status']
    save_report(folder / 'trial-results.json', run)
    return {'status': run['status'], 'reviewed_sentences': len(entries),
            'passed_sentences': sum(r['status'] == 'passed' for r in current['items']),
            'database': str(path), 'final_video_review_required': True}
