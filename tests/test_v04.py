import copy,json,math,shutil,subprocess,sys,tempfile,unittest,wave
from array import array
from pathlib import Path
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
from oralize import oralize_latex,render_parts
from speech_plan import apply,externalize
from voice import master
from voice_quality import audit
from voice_clone import apply_voice,inspect_audio
from layout import page_spec,expand_actions,place_action,focus_spec,focus_state,audit_lesson


def approved_trial_fixture(project, cfg, source=None):
    from handout_bundle import digest
    from trial_materials import lesson_stamp, make_case
    from trial_review import confirm_submitted_samples, evidence_token, speech_identity
    from voice import request_profile
    from production_workflow import save
    folder=project/'voice-trial'
    folder.mkdir(exist_ok=True)
    if source is None:
        source=project/'sample.wav'
        pcm=array('h',(round(5000*math.sin(2*math.pi*200*i/24000)) for i in range(24000)))
        with wave.open(str(source),'wb') as stream:
            stream.setparams((1,2,24000,0,'NONE','not compressed'))
            stream.writeframes(pcm.tobytes())
    trial=folder/'sample.wav'
    shutil.copy2(source,trial)
    row=make_case('lesson-sample','先看物体的运动。','lesson')
    row.update(audio=trial.name,audio_sha256=digest(trial),synthesis_signature=request_profile(project,cfg),
               synthesis=None)
    signature=speech_identity(cfg)
    row['review_token']=evidence_token(row,signature)
    save(folder/'trial-results.json',dict(schema=2,speech_fingerprint=signature,items=[row],
                    source_plan=dict(project=str(project),lesson_files=lesson_stamp(project))))
    confirm_submitted_samples(project,'测试夹具已试听')


class VoiceV04Tests(unittest.TestCase):
    def test_mechanics_lecture_formula_groups(self):
        self.assertEqual(oralize_latex(r'v_{Bx}=v_{Ax}'),'v下标B x，等于，v下标A x')
        self.assertEqual(oralize_latex(r'\cos\theta'),'θ的余弦')
        self.assertEqual(oralize_latex(r'\sin(2\theta)'),'二倍θ的正弦')
        self.assertEqual(oralize_latex(r'R^2\sin^2\theta'),'R的平方乘θ的正弦值的平方')
        self.assertEqual(oralize_latex(r'\frac{1}{12}'),'十二分之一')
        self.assertEqual(oralize_latex(r'\frac{1}{2}mv_C^2'),'二分之一乘m乘v下标C的平方')
        self.assertEqual(oralize_latex("F-F'"),'F，减，F撇')
        self.assertEqual(oralize_latex(r'I^{\prime}'),'I撇')
        self.assertEqual(oralize_latex(r'\ddot{\theta}'),'θ对时间的二阶导数')
        self.assertEqual(oralize_latex(r'\theta^2'),'θ的平方')

    def test_formula_oralizer_handles_physics_structure(self):
        value=oralize_latex(r'E(r)=\frac{Q}{4\pi\varepsilon_0 r^2}')
        self.assertIn('E关于r的函数',value)
        self.assertIn('分子是Q',value)
        self.assertIn('r的平方',value)
        self.assertNotIn('\\frac',value)
        self.assertEqual(render_parts(['所以，',{'latex':r'\vec F=q\vec E'},'。']).count('所以'),1)

    def test_external_speech_plan_and_role_resolution(self):
        lesson={'title':'test','speech':{'backend':'user'},'pages':[{'id':'p01','cues':[{'id':'turn','tts':'旧口语','pause':1.1,'actions':[]}]}]}
        with tempfile.TemporaryDirectory() as folder:
            legacy,_=apply(folder,lesson);self.assertEqual(legacy['pages'][0]['cues'][0]['role'],'legacy');self.assertNotIn('speed',legacy['pages'][0]['cues'][0])
        clean,plan=externalize(lesson)
        self.assertNotIn('tts',clean['pages'][0]['cues'][0]);self.assertEqual(plan['cues']['turn']['pause_after'],1.1)
        with tempfile.TemporaryDirectory() as folder:
            project=Path(folder);(project/'speech-plan.json').write_text(json.dumps({'version':1,'cues':{'turn':{'role':'key_turn','tts_parts':['由图可得，',{'latex':r'v^2=2gh'},'。'],'emphasis':['由图可得']}}},ensure_ascii=False))
            clean['speech_plan']='speech-plan.json';merged,meta=apply(project,clean);cue=merged['pages'][0]['cues'][0]
            self.assertEqual(cue['role'],'key_turn');self.assertEqual(cue['speed'],.92);self.assertEqual(cue['pause_before'],.28)
            self.assertIn('v的平方',cue['tts']);self.assertEqual(meta['source'],'speech-plan.json')

    @unittest.skipUnless(shutil.which('ffmpeg'),'ffmpeg is required')
    def test_mastering_preserves_duration_and_audit_writes_report(self):
        with tempfile.TemporaryDirectory() as folder:
            project=Path(folder);source=project/'narration.wav';rate=24000;duration=2.0
            samples=array('h',(round(7000*math.sin(2*math.pi*220*i/rate)) for i in range(round(rate*duration))))
            with wave.open(str(source),'wb') as w:w.setnchannels(1);w.setsampwidth(2);w.setframerate(rate);w.writeframes(samples.tobytes())
            info=master(project,{'audio_mastering':True},source,duration);self.assertTrue(info['enabled'])
            with wave.open(str(source)) as w:self.assertAlmostEqual(w.getnframes()/w.getframerate(),duration,places=3)
            data={'pages':[{'cues':[{'id':'c1','tts':'由图可得，速度方向沿斜面向下。','start':0,'end':2,'words':[]}]}]}
            report=audit(project,data);self.assertEqual(report['duration'],2.0);self.assertTrue((project/'voice-report.json').exists())

    @unittest.skipUnless(shutil.which('ffprobe'),'ffprobe is required')
    def test_clone_input_validation_and_local_voice_application(self):
        with tempfile.TemporaryDirectory() as folder:
            project=Path(folder);source=project/'teacher.wav';rate=24000;duration=10.1
            samples=array('h',(round(4000*math.sin(2*math.pi*180*i/rate)) for i in range(round(rate*duration))))
            with wave.open(str(source),'wb') as w:w.setnchannels(1);w.setsampwidth(2);w.setframerate(rate);w.writeframes(samples.tobytes())
            self.assertGreater(inspect_audio(source)['duration'],10)
            (project/'lesson.json').write_text(json.dumps({'title':'x','pages':[]},ensure_ascii=False));apply_voice(project,'PhysicsTeacher01')
            lesson=json.loads((project/'lesson.json').read_text());self.assertEqual(lesson['speech']['voice'],'PhysicsTeacher01')

    def test_semantic_layout_formula_steps_and_focus(self):
        spec=page_spec('one-page-problem');actions=expand_actions([{'type':'formula_steps','id':'energy','steps':[r'E_k=\frac{1}{2}mv^2',r'E_k+E_p=C']}],spec)
        self.assertEqual(sum(a['type']=='math' for a in actions),2);self.assertFalse(any(a['type']=='arrow' for a in actions))
        placed=place_action({'type':'text','text':'方向','zone':'explanation','place':{'line':1}},spec,{})
        self.assertGreater(placed['x'],140);self.assertGreater(placed['y'],500)
        focus=focus_spec('diagram',spec);page={'focus':[{**focus,'start':1,'end':3}]}
        self.assertGreater(focus_state(page,2)['zoom'],1);self.assertEqual(focus_state(page,8)['zoom'],1)
        report=audit_lesson([{'id':'p1','problem_id':'same','cues':[]},{'id':'p2','problem_id':'same','cues':[]}]);self.assertEqual(report['warnings'][0]['code'],'problem-spans-pages')

    @unittest.skipUnless(shutil.which('ffmpeg') and Path('/System/Library/Fonts/Supplemental/Songti.ttc').exists(),'formal build needs ffmpeg and a Chinese font')
    def test_formal_course_build_runs_mastering_and_voice_gate(self):
        with tempfile.TemporaryDirectory() as folder:
            project=Path(folder).resolve();rate=24000;duration=2.2;source=project/'input.wav'
            samples=array('h',(round(5000*math.sin(2*math.pi*200*i/rate)) for i in range(round(rate*duration))))
            with wave.open(str(source),'wb') as w:w.setnchannels(1);w.setsampwidth(2);w.setframerate(rate);w.writeframes(samples.tobytes())
            lesson={'title':'正式构建测试','show_titles':False,'speech':{'backend':'user','audio_mastering':True},'speech_plan':'speech-plan.json','pages':[{'id':'p01','title':'内部页名','layout':'one-page-problem','problem_id':'motion-01','cues':[{'id':'c1','text':'速度方向沿斜面向下。','audio':'input.wav','focus':{'zone':'derivation','zoom':1.05},'actions':[{'type':'formula_steps','id':'velocity','zone':'derivation','steps':['v=v_0+at','v^2=v_0^2+2ax'],'color':'blue'}]}]}]}
            soft=project/'second.wav'
            with wave.open(str(soft),'wb') as w:
                w.setparams((1,2,rate,0,'NONE','not compressed'))
                w.writeframes(array('h',(round(value*.1875) for value in samples)).tobytes())
            lesson['pages'][0]['cues'].append(dict(id='c2',text='重力沿竖直方向。',audio=soft.name,actions=[]))
            plan={'version':1,'cues':{'c1':{'role':'conclusion','tts':'所以，速度方向沿斜面向下。',
                      'emphasis':['速度方向'],'pause_after':0},
                      'c2':{'pause_before':0,'pause_after':0}}}
            (project/'lesson.json').write_text(json.dumps(lesson,ensure_ascii=False));(project/'speech-plan.json').write_text(json.dumps(plan,ensure_ascii=False))
            approved_trial_fixture(project,lesson['speech'],source)
            run=subprocess.run([sys.executable,str(ROOT/'scripts/course.py'),'build',str(project),'--video','--fps','12'],capture_output=True,text=True)
            self.assertEqual(run.returncode,0,run.stderr);self.assertTrue((project/'voice-report.json').exists());self.assertTrue((project/'prosody.json').exists());self.assertTrue((project/'video.mp4').exists())
            report=json.loads((project/'build-report.json').read_text());self.assertTrue(report['audio_mastering']['enabled']);self.assertEqual(report['layout_quality'],'pass')
            from trial_review import verify_locked_timeline
            from production_workflow import read
            timeline=read(project/'timeline.json')
            self.assertEqual(timeline['target_voice']['matched_takes'],2)
            preflight=read(project/'audio-preflight.json')
            self.assertEqual(len(preflight['breath_insertions']),1)
            self.assertGreaterEqual(preflight['breath_insertions'][0]['added_ms'],120)
            self.assertLessEqual(max(abs(row['delta_db']) for row in preflight['boundaries_in_master']),10)
            first,second=timeline['pages'][0]['cues']
            self.assertAlmostEqual((second['start']-first['end']-second.get('frame_grid_padding',0))*1000,
                                   preflight['breath_insertions'][0]['added_ms'],places=2)
            self.assertEqual(verify_locked_timeline(project,timeline)['schema'],1)
            original=source.read_bytes()
            source.write_bytes(original+b'changed')
            with self.assertRaisesRegex(ValueError,'音色锁'):
                verify_locked_timeline(project,timeline)
            source.write_bytes(original)
            timeline['pages'][0]['cues'][0]['start']+=.01
            with self.assertRaisesRegex(ValueError,'实际录音'):
                verify_locked_timeline(project,timeline)

    def test_missing_approval_and_changed_voice_or_rate_stop_before_http(self):
        from voice import synth
        with tempfile.TemporaryDirectory() as folder:
            project=Path(folder).resolve()
            cfg={'backend':'minimax','voice':'已批准音色','speed':.97}
            cue=dict(id='f',tts='先画法向力。')
            with patch('voice.http') as http:
                with self.assertRaisesRegex(ValueError,'音色锁'):
                    synth(project,cfg,cue)
                approved_trial_fixture(project,cfg)
                for change,phrase in [({'voice':'另一个音色'},'音色 ID'),({'backend':'glm'},'后端'),
                                      ({'model':'other-model'},'模型'),({'speed':1},'语速')]:
                    with self.assertRaisesRegex(ValueError,phrase):
                        synth(project,{**cfg,**change},cue)
                with self.assertRaisesRegex(ValueError,'f 的语速'):
                    synth(project,cfg,{**cue,'speed':.93})
                http.assert_not_called()
                self.assertFalse((project/'cache/audio').exists())

    def test_lock_validates_later_group_cues_before_requesting_any_audio(self):
        import argparse
        from course import prepare
        with tempfile.TemporaryDirectory() as folder:
            project=Path(folder).resolve()
            cfg={'backend':'minimax','speed':1.}
            approved_trial_fixture(project,cfg)
            cues=[dict(id='a',tts='第一句。',speech_group='same'),
                  dict(id='b',tts='第二句。',speech_group='same',speed=.94)]
            pages=[dict(id='p',cues=cues)]
            with patch('voice.synth') as mocked:
                with self.assertRaisesRegex(ValueError,'p/b 的语速'):
                    prepare(project,{'speech':cfg},pages,
                            argparse.Namespace(backend=None,voice=None,draft=False,fps=24))
                mocked.assert_not_called()

    def test_qwen_reference_and_model_bytes_are_pinned_before_worker(self):
        from voice import synth
        with tempfile.TemporaryDirectory() as folder:
            project=Path(folder).resolve()
            model=project/'model'
            model.mkdir()
            weights=model/'model.safetensors'
            weights.write_bytes(b'weights A')
            ref=project/'teacher.wav'
            ref.write_bytes(b'ref A')
            cfg={'backend':'qwen','qwen':dict(model=str(model),python=sys.executable,
                reference_audio=str(ref),reference_text='原声试音')}
            approved_trial_fixture(project,cfg)
            cue=dict(id='f',tts='现在写方程。')
            with patch('qwen_voice.subprocess.run') as worker:
                ref.write_bytes(b'ref B')
                with self.assertRaisesRegex(ValueError,'参考录音 SHA-256'):
                    synth(project,cfg,cue)
                ref.write_bytes(b'ref A')
                weights.write_bytes(b'weights B')
                with self.assertRaisesRegex(ValueError,'模型文件指纹'):
                    synth(project,cfg,cue)
                worker.assert_not_called()


if __name__=='__main__':unittest.main()
