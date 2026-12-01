"""Small, repeatable checks based on user-reported classroom failures. No synthesis or paid API."""
import argparse
import copy
import json
from pathlib import Path

from knowledge_board import inspect_sources
from step_review import inspect
from term_flow import identify



def partial_audio_replacement():
    """Build a ten-occurrence lesson and replace only two takes in a real small MP4."""
    import argparse
    from hashlib import sha256
    import math
    import struct
    import subprocess
    import tempfile
    from unittest.mock import patch
    import wave

    from course import digest
    from handout_bundle import digest as file_hash
    from lesson_quality import run as quality_check
    from production_workflow import audition, checkpoint, dispatch, effective, save
    from revision_ledger import bind_export, coverage, load, mux, review
    from term_inventory import draft

    with tempfile.TemporaryDirectory() as folder:
        project = Path(folder)
        cues = [{'id': f'c{i}', 'tts': '质量记作 m。', 'actions': []} for i in range(10)]
        # The same letter is also part of a named subscript. A numerical
        # measurement must not accidentally count the metre unit as m.
        cues[-1]['tts'] = '最短时刻记作 t_m。绳长是 2 m。'
        save(project/'lesson.json', {'title': '读音修订试验', 'pages': [{'id': 'p', 'cues': cues}]})
        lesson = effective(project)
        draft(project, lesson)
        timeline = {'draft': False, 'lesson_sha256': digest(lesson), 'duration': 5.,
                    'pages': [{'id': 'p', 'title': '读音修订', 'start': 0., 'duration': 5., 'strokes': [], 'cues': [
                        {**cue, 'blocks': [], 'start': i/2, 'end': (i+1)/2}
                        for i, cue in enumerate(cues)]}]}
        media = project/'video.mp4'
        video = project/'picture.mp4'
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=s=32x32:d=5',
                        '-an', '-c:v', 'libx264', str(video)], check=True)

        def tone(freq):
            return b''.join(struct.pack('<h', round(6000*math.sin(2*math.pi*freq*t/24000)))
                            for t in range(7200)) + bytes(2*4800)

        original, corrected = tone(240), tone(480)

        def soundtrack(audio):
            with wave.open(str(project/'narration.wav'), 'wb') as wav:
                wav.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
                wav.writeframes(b''.join(audio))
            for cue, clip in zip(timeline['pages'][0]['cues'], audio):
                cue['audio_hash'] = sha256(clip).hexdigest()
            timeline['narration_sha256'] = file_hash(project/'narration.wav')
            save(project/'timeline.json', timeline)
            # This regression uses generated tones to test occurrence coverage,
            # rather than synthesizing approved teacher recordings.
            with patch('trial_review.verify_locked_timeline'):
                mux(project, timeline, ['ffmpeg', '-v', 'error', '-y', '-i', str(video)], media)
            checkpoint(project, lesson, timeline, media)

        soundtrack([original]*10)
        plan = dispatch(argparse.Namespace(command='revise', project=project, cue=['c0'],
                                            convention=[], letter=['m']))
        for cue in timeline['pages'][0]['cues']:
            cue['revision_take'] = plan['takes']['p/'+cue['id']]
        soundtrack([corrected]*2 + [original]*8)
        ledger = load(project)
        audition(project)
        for identity in ledger['classes']['letter:m'][:2]:
            review(project, identity, 'verified', '测试夹具',
                   '预设新音轨为 480 Hz，代替 240 Hz 的旧音轨。')
        with (patch('speech_context.probe_python',return_value=None),
              patch('pronunciation_audit.PYTHON',project/'no-independent-model')):
            report = quality_check(project, stage='final')
        pending = [r for r in report['findings'] if r['code']=='revision-occurrence-pending']
        group = report['coverage']['revision_ledger']['classes']['letter:m']
        ids = ledger['classes']['letter:m']

        def rejected(operation, reason):
            try:
                operation()
            except ValueError as exc:
                return reason in str(exc)
            return False

        from final_review import require_producer
        blocked_submission = rejected(lambda: require_producer(project, lesson, media), ids[-1])
        blocked_unmuxed = rejected(
            lambda: review(project, ids[2], 'verified', '测试夹具', '旧音轨仍为 240 Hz。'),
            '尚无进入')
        blocked_no_reason = rejected(
            lambda: review(project, ids[2], 'waived', '测试夹具', '本测试原音为 240 Hz。'),
            '说明理由')
        for identity in ids[2:]:
            review(project, identity, 'waived', '测试夹具', '本测试原音为 240 Hz。',
                   '预设原音正确，保留。')
        complete, findings = coverage(project, media)
        waiver_pass = (not findings and complete['classes']['letter:m']['waived'] == 8
                       and '待复查' in (project/'revision-review/试听清单.html').read_text())

        captioned = project/'video-captioned.mp4'
        subprocess.run(['ffmpeg', '-v', 'error', '-i', str(media), '-c', 'copy',
                        '-metadata', 'comment=另一次容器导出', str(captioned)], check=True)
        rejected_old_media = rejected(lambda: audition(project, captioned.name), '指纹不一致')
        bind_export(project, timeline, captioned, source=media)
        next_version, _ = coverage(project)
        reset_on_new_mp4 = (next_version['mp4_sha256'] == file_hash(captioned)
                            and next_version['classes']['letter:m']['pending'] == 10
                            and rejected(lambda: audition(project, media.name), '指纹不一致'))
        return {'total': group['total'], 'muxed': group['muxed'], 'pending': group['pending'],
                'blocked': report['status']=='blocked', 'submission_blocked': blocked_submission,
                'correct_ids': [r['occurrence_id'] for r in pending]==ids[2:],
                'correct_times': [r['seconds'] for r in pending]==[i/2 for i in range(2,10)],
                'unmuxed_review_blocked': blocked_unmuxed, 'waiver_reason_required': blocked_no_reason,
                'waivers_close_coverage': waiver_pass, 'foreign_mp4_blocked': rejected_old_media,
                'new_mp4_requires_fresh_review': reset_on_new_mp4}


def audio_screening():
    """Exercise the final check, ledger, clip extraction and repeated manual ruling on one MP4."""
    from array import array
    import math
    import subprocess
    import tempfile
    from unittest.mock import patch
    import wave

    from course import digest
    from final_review import require_producer
    from handout_bundle import digest as file_hash
    from lesson_quality import run as quality_check
    from production_workflow import checkpoint, effective, read, save
    from revision_ledger import DISPUTED, coverage, load, review
    from speech_probe import measure, RATE

    class ControlledDecoder:
        def __init__(self):
            self.calls = 0

        def decode(self, _samples):
            self.calls += 1
            return [('ɛ', .18), ('m', .26)] if self.calls == 1 else [('e', .45), ('n', .52)]

    with tempfile.TemporaryDirectory() as folder:
        project = Path(folder)
        cues = [dict(id='a',tts='质量记作 m。',actions=[]),
                dict(id='b',tts='第二句接着解释。',actions=[])]
        save(project/'lesson.json',dict(title='声音审查夹具',pages=[dict(id='p',cues=cues)]))
        lesson = effective(project)
        timeline = dict(draft=False,lesson_sha256=digest(lesson),duration=3.,
                        pages=[dict(id='p',title='声音审查',start=0.,duration=3.,strokes=[],cues=[
                            dict(cues[0],start=.15,end=1.35,blocks=[]),
                            dict(cues[1],start=1.35,end=2.75,blocks=[])])])
        media = project/'video.mp4'
        wav_path = project/'narration.wav'
        samples = array('h')
        for sample in range(3*24000):
            t = sample/24000
            gain = 4200 if .2<=t<1.21 or 1.325<=t<1.335 else 15800 if 1.365<=t<2.66 else 0
            samples.append(round(gain*math.sin(2*math.pi*240*t)))
            if sample == 30360:
                samples[-1] = 27000
        with wave.open(str(wav_path),'wb') as wav:
            wav.setparams((1,2,24000,0,'NONE','not compressed'))
            wav.writeframes(samples.tobytes())
        subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','color=s=32x32:d=3',
                        '-i',str(wav_path),'-c:v','libx264','-c:a','alac',
                        '-shortest',str(media)],check=True)
        timeline['narration_sha256'] = file_hash(wav_path)
        save(project/'timeline.json',timeline)
        checkpoint(project,lesson,timeline,media)
        with patch('speech_probe.model',return_value=ControlledDecoder()):
            dispute = measure(media, .88, 1.02, language='en', root=project, expected='M',
                              read_pcm=lambda left,right: bytes(2*round((right-left)*RATE)))
        audio_probe = dict(sha256=file_hash(media),items=[
            dict(page='p',segment='a',offset=cues[0]['tts'].index('m'),text='m',
                 start=.88,end=1.02,**dispute)])

        def check_final():
            def fixture_probe(*args, **kwargs):
                save(project/'final-speech-probes.json',audio_probe)
                save(project/'final-physics-term-probes.json',
                     dict(total=0,statuses={},sha256=file_hash(media)))

            run_child = subprocess.run

            def run_fixture(command, *args, **kwargs):
                if command[0]=='controlled-speech-probe':
                    return fixture_probe()
                return run_child(command,*args,**kwargs)

            with (patch('speech_context.probe_python',return_value='controlled-speech-probe'),
                  patch('pronunciation_audit.PYTHON',project/'no-independent-model'),
                  patch('subprocess.run',side_effect=run_fixture)):
                return quality_check(project,stage='final')

        report = check_final()
        ledger = load(project)
        by_kind = {item['kind']:item for item in ledger.get('items',{}).values()}
        if not {'recognition-dispute','tight-join'} <= by_kind.keys():
            raise AssertionError([list(by_kind), report['findings']])
        dispute_item = by_kind['recognition-dispute']
        tight = by_kind['tight-join']
        index = read(project/'revision-review/index.json')
        html = (project/'revision-review/试听清单.html').read_text()
        pending = {r.get('occurrence_id') for r in report['findings'] if r['code']=='revision-occurrence-pending'}
        blocked_submission = False
        try:
            require_producer(project,lesson,media)
        except ValueError as exc:
            blocked_submission = dispute_item['occurrence_id'] in str(exc)
        identity = dispute_item['occurrence_id']
        key = tight['occurrence_id']
        before = [dispute_item['status']==DISPUTED,identity in pending,blocked_submission,
                  '<mark>ɛ m</mark>' in html and '<mark>e n</mark>' in html]
        review(project,identity,'waived','测试夹具','试听了当前 MP4。','合成信号夹具用于复现检测互异。')
        recorded = load(project)['items'][identity]
        check_final()
        before.append(recorded==load(project)['items'][identity])
        _, outstanding = coverage(project,media)
        before.append(identity not in {row.get('occurrence_id') for row in outstanding})
        clip = index['occurrence_clips'][key]
        with wave.open(str(project/clip['file']), 'rb') as audio:
            duration = audio.getnframes()/audio.getframerate()
        return before, [
            key in pending and tight['evidence']['quiet_seconds'] < .15,
            tight['segment_ids']==['p/a','p/b'],
            tight['current_window']==[.15,2.75] and clip['seconds']==[.15,2.75] and abs(duration-2.6)<.001,
            by_kind['level-jump']['evidence']['change_db']>6,
            by_kind['join-transient']['evidence']['peak_step']>0,
        ]



def interactive_audition():
    """Round-trip two decisions on a generated MP4, then verify the coverage gate."""
    import subprocess
    import tempfile
    from lesson_quality import register_audio_review
    from production_workflow import audition, read, save
    from revision_ledger import RERECORD, coverage, file_hash, load
    from revision_review import apply, review_meta

    with tempfile.TemporaryDirectory() as temp:
        project=Path(temp)
        media=project/'video.mp4'
        subprocess.run(['ffmpeg','-nostdin','-v','error','-f','lavfi','-i','color=s=32x32:d=2',
                        '-f','lavfi','-i','sine=frequency=320:duration=2','-c:v','libx264',
                        '-c:a','aac','-shortest',str(media)],check=True)
        cues=[dict(id='a',start=0,end=1,tts='看切向分量。'),
              dict(id='b',start=1,end=2,tts='再看分量的符号。')]
        t=dict(pages=[dict(id='p',start=0,cues=cues)])
        save(project/'lesson.json',dict(title='审核回灌回归'))
        save(project/'timeline.json',t)
        sha=file_hash(media)
        def probe(cue,offset,status):
            return dict(page='p',segment=cue,offset=offset,end_offset=offset+2,text='分量',
                        status=status,start=.5 if cue=='a' else 1.5,expected='fen1 liang4',
                        observations=[dict(detector='A',text='fen1 liang4',supports_target=True),
                                      dict(detector='B',text='fen4 liang4',supports_target=False)])
        probes=dict(sha256=sha,screening_schema=3,items=[
            probe('a',3,'disputed_needs_human'),probe('b',2,'tone_needs_listening')])
        index=register_audio_review(project,t,media,{},probes,{}, {})
        previous=load(project)
        a,=previous['items']
        b,=index['advisory_entries']
        meta=review_meta(previous,index['occurrence_clips'],index['advisory_entries'],index['advisory_clips'])
        rows=[]
        for ident,action,tags,reason,note in [
            (a,'waived',[],'pronunciation_normal',''),
            (b,'needs_rerecord',['pronunciation'],'','把分量二字读成第一声接第四声。')]:
            entry=meta['entries'][ident]
            rows.append(dict(occurrence_id=ident,action=action,tags=tags,reason_code=reason,note=note,
                             token=entry['token'],clip_sha256=entry['clip_sha256']))
        doc={k:v for k,v in meta.items() if k!='entries'}
        doc.update(reviewer='回归测试',decisions=rows)
        result=apply(project,doc)
        replay=apply(project,doc)
        after=load(project)
        current=audition(project)
        _,pending=coverage(project)
        latest=read(project/'revision-review/index.json')
        return [result['applied']==2, result['learning_added']==2,
                replay['repeated'] and replay['learning_added']==0,
                after['items'][a]['status']=='waived',
                after['items'][b]['status']==RERECORD,
                [r['occurrence_id'] for r in pending]==[b],
                current['media_sha256']==latest['media_sha256']==sha,
                b in latest['occurrence_clips']]



def incremental_video_export():
    """Replace one recorded take and verify independent video and caption reuse."""
    from array import array
    import math
    import shutil
    import subprocess
    import sys
    import tempfile
    import wave

    from handout_bundle import digest
    from production_workflow import read,save
    from revision_ledger import load,master_stream_hash
    from trial_materials import lesson_stamp,make_case
    from trial_review import confirm_submitted_samples,evidence_token,speech_identity
    from voice import request_profile

    with tempfile.TemporaryDirectory() as folder:
        project=Path(folder).resolve()
        course=Path(__file__).with_name('course.py')
        captions=course.with_name('captions.py')
        cfg={'backend':'user','speed':1}
        rows=[('a','Start here.'),('b','Mass is m.'),('c','Draw the track.'),('d','Find the speed.')]
        def cue(index):
            key,text=rows[index]
            return dict(id=key,text=text,tts=text,pause=.2,pause_before=0,audio=key+'.wav',
                        # Use built-in pen paths so this render regression runs offline.
                        actions=[dict(type='text',text='ABCD'[index],x=150,y=110+index*85,size=26)])
        middle=cue(1)
        middle['actions']=[dict(type='math',latex='m=2',id='mass',x=150,y=225,size=34)]
        lesson=dict(title='分段重导回归',show_titles=False,speech=cfg,pages=[
            dict(id='p',title='同页三个语段',cues=[cue(0),middle,cue(2)],
                 layout=dict(visual_checkpoints=[dict(cue='c',at='start',state='下一状态',visible=['mass'])])),
            dict(id='q',title='后一页',cues=[cue(3)])])
        save(project/'lesson.json',lesson)
        def record(key,seconds,freq=240):
            with wave.open(str(project/(key+'.wav')),'wb') as wav:
                wav.setparams((1,2,24000,0,'NONE','not compressed'))
                wave_data=array('h',(round(5200*math.sin(2*math.pi*freq*i/24000))
                                     for i in range(round(seconds*24000))))
                wav.writeframes(wave_data.tobytes())
        for key,_ in rows:
            record(key,.8)
        def approve():
            directory=project/'voice-trial'
            directory.mkdir(exist_ok=True)
            trial=directory/'sample.wav'
            shutil.copy2(project/'a.wav',trial)
            row=make_case('regression-trial',rows[0][1],'lesson')
            row.update(audio=trial.name,audio_sha256=digest(trial),
                       synthesis_signature=request_profile(project,cfg),synthesis=None)
            signature=speech_identity(cfg)
            row['review_token']=evidence_token(row,signature)
            save(directory/'trial-results.json',dict(schema=2,speech_fingerprint=signature,
                source_plan=dict(project=str(project),lesson_files=lesson_stamp(project)),items=[row]))
            confirm_submitted_samples(project,'合成信号回归夹具')
        def command(script,*args):
            run=subprocess.run([sys.executable,str(script),*map(str,args)],
                               text=True,capture_output=True)
            if run.returncode:
                raise AssertionError(run.stderr or run.stdout)
            return run.stdout
        def build():
            command(course,'build',project,'--video','--fps','12','--renderer','notebook')
            return read(project/'build-report.json')
        def burn():
            return json.loads(command(captions,project,'--burn'))
        approve()
        old=build()
        from video_quality import VISUAL_RECEIPT,collect_visual,current_visual
        from course import compile_lesson
        old_visual=read(project/VISUAL_RECEIPT)
        old_sub=(project/'subtitles.srt').read_text()
        old_cap=burn()
        command(course,'revise',project,'--letter','m')
        record('b',1.21)
        approve()
        new=build()
        new_sub=(project/'subtitles.srt').read_text()
        media=project/'video.mp4'
        actual=digest(media)
        ledger=load(project)
        item=next(iter(ledger['items'].values()))
        t=read(project/'timeline.json')
        hashes=[(row['id'],row['unit_hash']) for row in old['units']]
        unchanged=[old_hash==row['unit_hash'] for (_,old_hash),row in zip(hashes,new['units'],strict=True)]
        shifted=(new['units'][-1]['start_frame']>old['units'][-1]['start_frame']
                 and new_sub!=old_sub and t['pages'][-1]['start']==new['units'][-1]['start_frame']/12)
        receipt=read(project/'revision-mux.json')
        new_cap=burn()
        current=read(project/VISUAL_RECEIPT)
        cockpit=(project/'PROJECT_STATUS.md').read_text()
        full,compiled=compile_lesson(project)
        blank=project/'without-ink.mp4'
        subprocess.run(['ffmpeg','-nostdin','-v','error','-f','lavfi',
                        '-i','color=c=white:s=1280x720:r=12','-frames:v',str(new['frames']),
                        '-c:v','libx264',str(blank)],check=True)
        missing=collect_visual(project,blank,full,compiled,t)
        stale=current_visual(project,actual,digest(project/'timeline.json'))
        return [old['video_new']==4 and old['video_reused']==0,
                new['video_new']==1 and new['video_reused']==3,
                unchanged==[True,False,True,True],
                shifted and new['frames']==sum(page['frames'] for page in t['pages']),
                actual==new['mp4_sha256']==ledger['mp4_sha256']==receipt['mp4_sha256'],
                item['status']=='muxed_in_mp4' and item['replacement_mp4_sha256']==actual,
                receipt['audio_stream_sha256']==master_stream_hash(media,t['duration']),
                old_cap['video_new']==4 and new_cap['video_new']==1 and new_cap['video_reused']==3,
                load(project)['mp4_sha256']==new_cap['mp4_sha256'],
                old_visual['counts']==current['counts']=={'present':2} and current['mp4_sha256']==actual,
                missing['counts']=={'absent':2} and stale is None,
                old_visual['rows'][1]['frame']<current['rows'][1]['frame'] and
                (project/current['html']).exists(),
                new_cap['mp4_sha256'] in cockpit and 'captions' in cockpit]

def image_preset_initialization():
    from pathlib import Path
    from tempfile import TemporaryDirectory
    import subprocess
    import sys
    from PIL import Image
    from handout_bundle import digest
    from production_workflow import effective,read,save
    from speech_plan import lesson_paces

    with TemporaryDirectory(prefix='physics-image-preset-eval-') as folder:
        root=Path(folder).resolve()
        project=root/'course'
        source=root/'problem.png'
        Image.new('RGB',(160,90),'white').save(source)
        recognized=root/'recognized.json'
        save(recognized,dict(title='斜面小题',statement=r'滑块沿斜面运动，质量为 $m$。求加速度 $a$。',
                            known=['质量 $m$'],process=['滑块沿斜面运动'],asks=['加速度 $a$']))
        entry=Path(__file__).with_name('course.py')
        subprocess.run([sys.executable,str(entry),'init',str(project),'--problem-image',str(source),
                        '--backend','user','--preset','competition-deep'],check=True,capture_output=True)
        waiting=(project/'PROJECT_STATUS.md').read_text()
        subprocess.run([sys.executable,str(entry),'import-recognition',str(project),
                        '--recognition',str(recognized)],check=True,capture_output=True)
        import shutil
        compiler=shutil.which('xelatex') or Path('/Library/TeX/texbin/xelatex').is_file()
        if compiler:
            outcome=subprocess.run([sys.executable,str(entry),'check',str(project)],capture_output=True,text=True)
            if outcome.returncode:
                raise AssertionError(outcome.stderr or outcome.stdout)
        manifest=read(project/'input-manifest.json')
        lesson=effective(project)
        file=manifest['problem_sources'][0]
        return [
            'import-recognition' in waiting,
            file['sha256']==digest(source)==digest(project/file['file']),
            manifest['image_intake']['template']['component']=='inclined-plane',
            '$a$' in (project/'题目.tex').read_text() and not manifest['formulas_reviewed'],
            lesson['teaching_preset']=='competition-deep' and lesson_paces(lesson)=={.96},
            '\\begin{tikzpicture}' in (project/'model.tikz').read_text(),
        ]


def run(baseline=None):
    from learning_bundle import isolated_feedback
    with isolated_feedback():
        return _run(baseline)


def _run(baseline=None):
    cue={'id':'derive','tts':'力矩等于力乘力臂','start':1,'end':3,
         'words':[{'text':'力矩','start':0,'end':.5},{'text':'等于力乘力臂','start':.5,'end':2}]}
    step={'id':'moment','cue_id':'derive','action_id':'eq','spoken_anchor':'等于力乘力臂','requires_visible':['arm']}
    lesson={'pages':[{'id':'p','derivation_steps':[step]}]}
    def pen(key,begin,end):
        return {'cue':'derive','board_id':key,'start':begin,'end':end}
    data={'pages':[{'id':'p','start':0,'cues':[cue],'strokes':[pen('arm',0,.9),pen('eq',1.6,2.8)]}]}
    rows=[]
    def case(key,expected,actual):
        rows.append({'case':key,'expected':expected,'observed':actual,'pass':actual==expected,
                     'evidence':'controlled-fixture'})
    def codes(l,t):
        return sorted({i['code'] for i in inspect(l,t)[0]})
    case('先标力臂再推力矩',[],codes(lesson,data))
    late=copy.deepcopy(data);late['pages'][0]['strokes'][0]['end']=1.55
    case('还没标好就指图',['step-diagram'],codes(lesson,late))
    wrong=copy.deepcopy(lesson);wrong['pages'][0]['derivation_steps'][0]['spoken_anchor']='动量守恒'
    case('口播未提到所写关系',['step-speech'],codes(wrong,data))
    early=copy.deepcopy(data);early['pages'][0]['strokes'][1].update(start=1,end=1.2)
    case('写完才念相应公式',['step-ink'],codes(lesson,early))
    both=copy.deepcopy(lesson);both['pages'][0]['derivation_steps'].append(dict(step,id='second',action_id='next'))
    together=copy.deepcopy(data);together['pages'][0]['strokes'].append(pen('next',1.8,2.1))
    case('两行公式同时书写',['parallel-formulas'],codes(both,together))
    _,errors=inspect_sources({'kind':'concept','knowledge_points':[]},[])
    case('定律缺少结论板书',['knowledge-points-required'],[e['code'] for e in errors])
    targets=identify({'pages':[{'id':'p','cues':[dict(cue,tts='观察电压差，再测一次电压差。')]}]})
    case('同一术语重复两次逐处列出',2,sum(r['term']=='电压差' for r in targets))
    case('case_partial_audio_replacement',
         {'total': 10, 'muxed': 2, 'pending': 8, 'blocked': True,
          'submission_blocked': True, 'correct_ids': True, 'correct_times': True,
          'unmuxed_review_blocked': True, 'waiver_reason_required': True,
          'waivers_close_coverage': True, 'foreign_mp4_blocked': True,
          'new_mp4_requires_fresh_review': True},
         partial_audio_replacement())
    dispute, join = audio_screening()
    case('case_disputed_sentence_blocks_review', [True]*6, dispute)
    case('case_tight_join_uses_both_sentences', [True]*5, join)
    from speech_plan import spoken_length
    formula = r'\(\frac{v_0^2}{2a}\)'
    case('按公式念法估算合并语段字数',True,
         spoken_length({'tts':formula})==spoken_length({'tts_parts':[{'latex':formula[2:-2]}]})
         and spoken_length({'tts':formula})>len('fracv022a'))
    case('case_interactive_review_round_trip', [True]*8, interactive_audition())
    case('case_incremental_video_export', [True]*13, incremental_video_export())
    case('case_image_preset_initialization',[True]*6,image_preset_initialization())
    prior={r['case']:r for r in (baseline or {}).get('cases',[])}
    return {'status':'pass' if all(r['pass'] for r in rows) else 'failed','cases':rows,
            'regressions':[r['case'] for r in rows if not r['pass'] and prior.get(r['case'],{}).get('pass')],
            'manual_reference':{'source':'作者对第43届第二题原版的反馈','scope':'课堂节奏',
                                'new_recording_audition':'pending'}}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline',type=Path)
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    report=run(json.loads(args.baseline.read_text()) if args.baseline else None)
    message=json.dumps(report,indent=2,ensure_ascii=False)+'\n'
    if args.output:
        args.output.write_text(message)
    print(message,end='')
    raise SystemExit(report['status']!='pass')
