import argparse
from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from course import digest
from handout_bundle import build,digest as file_hash,verified
from lesson_review import fingerprint
from production_workflow import audition,checkpoint,dispatch,effective,save,scope,signature,status
from step_review import source_check
from workflow_eval import run


class ProductionTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.project=Path(folder.name).resolve()
        self.lesson={'title':'力矩','pages':[{'id':'p','cues':[{'id':c,'tts':c,'actions':[]} for c in ('a','b','c')]}]}

    def test_classroom_regressions(self):
        first=run()
        self.assertEqual(first['status'],'pass',first)
        self.assertFalse(run(first)['regressions'])

    def test_physics_revision_reaches_dependent_pages(self):
        lesson=deepcopy(self.lesson)
        lesson.update(conventions={'origin':'O','direction':'右'})
        lesson['pages'][0]['derivation_steps']=[dict(id='s',cue_id='b',action_id='line',uses_conventions=['origin'])]
        lesson['pages'].append(dict(id='next',cues=[dict(id='b',tts='later')],
            derivation_steps=[dict(id='s',cue_id='b',action_id='new',upstream_steps=['p/s'])]))
        before=signature(lesson)
        lesson['conventions']['origin']='P'
        report=scope(lesson,before)
        self.assertEqual(report['changed'],['p/b','next/b'])
        self.assertEqual(len(report['adjacent_seams']),3)
        self.assertEqual(report['physics_steps'],['next/s','p/s'])
        with self.assertRaises(ValueError):
            scope(lesson,{},['b'])
        self.assertTrue(scope(lesson,{},conventions=['direction'])['review_entire_course'])

    @unittest.skipUnless(shutil.which('xelatex') or Path('/Library/TeX/texbin/xelatex').exists(),'requires XeLaTeX')
    def test_source_bundle_rebuild_and_stale_nested_tikz(self):
        p=self.project; (p/'part').mkdir()
        (p/'student.tex').write_text(r'\documentclass{article}\usepackage{tikz}\begin{document}\input{part/derivation}\end{document}')
        (p/'part/derivation.tex').write_text(r'\begin{equation}M=Fd\label{eq:moment}\end{equation}\input{part/arm.tikz}')
        fig=p/'part/arm.tikz';fig.write_text(r'\tikz\draw (0,0)--(1,1);')
        lesson={**self.lesson,'handout':'student.tex','handout_source':'student.tex'}
        receipt=build(p,lesson)
        with zipfile.ZipFile(p/receipt['archive']) as z:
            self.assertEqual(set(z.namelist()),{'student.tex','part/derivation.tex','part/arm.tikz'})
        sha=fingerprint(p,lesson)
        self.assertTrue(verified(p,lesson))
        fig.write_text(r'\tikz\draw (0,0)--(1,2);')
        self.assertFalse(verified(p,lesson))
        self.assertNotEqual(sha,fingerprint(p,lesson))
        lesson['pages'][0]['derivation_steps']=[dict(id='s',cue_id='a',question='取矩点在哪？',spoken_anchor='力矩',handout_label='eq:wrong')]
        self.assertIn('step-handout',[r['code'] for r in source_check(p,lesson)])
        step=lesson['pages'][0]['derivation_steps'][0]
        step.update(handout_label='eq:moment',result='M=-Fd')
        self.assertIn('step-handout-equation',[r['code'] for r in source_check(p,lesson)])
        fig.unlink()
        with self.assertRaisesRegex(ValueError,'编译失败'):
            build(p,lesson)
        self.assertEqual(file_hash(p/receipt['archive']),receipt['archive_sha256'])

    @unittest.skipUnless(shutil.which('ffmpeg'),'requires FFmpeg')
    def test_changed_only_from_final_and_refuse_stale_or_unchanged_media(self):
        p=self.project
        save(p/'lesson.json',self.lesson); lesson=effective(p)
        time={'draft':False,'lesson_sha256':digest(lesson),'pages':[{'id':'p','start':.25,'cues':
              [{'id':c,'start':i,'end':i+.7} for i,c in enumerate('abc')]}]}
        save(p/'timeline.json',time)
        media=p/'video.mp4'
        def encode(freq):
            subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i',f'sine=frequency={freq}:duration=4',
                            '-f','lavfi','-i','color=s=64x64:d=4','-c:v','libx264','-c:a','aac','-shortest',str(media)],check=True)
        encode(440);checkpoint(p,lesson,time,media)
        self.assertEqual(status(p)['stage'],'rendered')
        args=argparse.Namespace(command='revise',project=p,cue=['b'],convention=[])
        self.assertEqual(dispatch(args)['changed'],['p/b'])
        with self.assertRaisesRegex(ValueError,'尚无新的成片'):
            audition(p)
        time['pages'][0]['cues'][2].update(start=2.1,end=2.8)
        save(p/'timeline.json',time)
        encode(550);checkpoint(p,lesson,time,media)
        result=audition(p)
        start,end,keys=result['windows_in_final'][0]
        self.assertAlmostEqual(start,.45)
        self.assertAlmostEqual(end,2.85)
        self.assertEqual(result['shifted_cues'],['p/c'])
        self.assertEqual(keys,['p/b'])
        self.assertTrue((p/result['file']).is_file())
        with media.open('ab') as stream:
            stream.write(b'x')
        self.assertEqual(status(p)['stage'],'timed')
        with self.assertRaisesRegex(ValueError,'已经更换'):
            audition(p)



class CourseCompanionTests(unittest.TestCase):
    def test_failed_independent_cli_updates_the_course_cockpit(self):
        import subprocess
        with tempfile.TemporaryDirectory() as folder:
            project=Path(folder)
            (project/'lesson.json').write_text(json.dumps({'title':'样例','pages':[{'id':'p','cues':[{'id':'c','tts':'看图。'}]}]}))
            process=subprocess.run([sys.executable,str(Path(__file__).resolve().parents[1]/'scripts/voice_quality.py'),str(project)],
                                   text=True,capture_output=True)
            self.assertNotEqual(process.returncode,0)
            status=(project/'PROJECT_STATUS.md').read_text()
            self.assertIn('voice_quality · 执行失败',status)
            self.assertIn('绑定 MP4 · 尚未登记',status)
            self.assertIn('音色锁 · 待核对',status)

    def test_dashboard_is_offline_and_rejects_a_different_binding(self):
        from unittest.mock import patch
        from lesson_review import DASHBOARD_SCHEMA, import_dashboard, write_dashboard
        from PIL import Image
        with tempfile.TemporaryDirectory() as folder:
            project=Path(folder)
            video=project/'学生版.mp4'
            pdf=project/'学生版.pdf'
            image=project/'frame.png'
            Image.new('RGB',(160,90),'white').save(image)
            context={'binding':{'revision':'r2','mp4_sha256':'b'*64},'video':video,'pdf':pdf,
                     'visual':{'html':'frames.html','rows':[dict(image='frame.png',frame_seconds=.2,title='接触前',targets=[])]},
                     'timeline':{'duration':2,'pages':[{'start':0,'cues':[{'start':0,'end':1.6,'tts':'看小球<tag>运动。'}]}]},
                     'materials':{}}
            payload={'schema':DASHBOARD_SCHEMA,'stage':'final','binding':{'revision':'r1'},
                     'decision':'approved','reviewer':'作者','reply':'可以了','issues':[]}
            with patch('lesson_review.dashboard_context',return_value=context):
                report=write_dashboard(project,{'title':'课堂'},'final')
                with self.assertRaisesRegex(ValueError,'旧版'):
                    import_dashboard(project,{},json.dumps(payload))
                payload['binding']=context['binding']
                with patch('final_review.author_response') as response:
                    imported=import_dashboard(project,{},json.dumps(payload))
                    self.assertEqual(imported['revision'],'r2')
                    self.assertEqual(response.call_args.args[3].reply,'可以了')
            text=Path(report['file']).read_text()
            self.assertIn('data:image/jpeg;base64,',text)
            self.assertIn('看小球&lt;tag&gt;运动。',text)
            self.assertIn('%E5%AD%A6%E7%94%9F%E7%89%88.mp4',text)
            self.assertIn('clipboard.writeText',text)
            self.assertNotIn('https://',text)

    def test_cockpit_counts_bound_video_and_ignores_stale_visual(self):
        from unittest.mock import patch
        from production_workflow import refresh_status, save
        from handout_bundle import digest
        with tempfile.TemporaryDirectory() as folder:
            project=Path(folder)
            save(project/'lesson.json',{'title':'夹具'})
            time=project/'timeline.json';save(time,{'pages':[]})
            video=project/'video.mp4';video.write_bytes(b'known')
            save(project/'production-baseline.json',dict(file=video.name,media=digest(video),
                                                         timeline=digest(time),source='effective'))
            with patch('production_workflow.status',return_value=dict(stage='rendered',source='effective',
                     next='quality-check --stage final')), patch('video_quality.current_visual',return_value={
                         'rows':[{'targets':[{'status':'absent'}]}]}) as visual:
                status=refresh_status(project).read_text()
                self.assertIn('第 7 步',status)
                self.assertIn('1 个阻断点',status)
                video.write_bytes(b'other')
                self.assertIn('当前版待检查',refresh_status(project).read_text())
                self.assertEqual(visual.call_count,1)


class TeachingPresetTests(unittest.TestCase):
    def test_four_presets_switch_roles_layout_and_budget(self):
        from speech_plan import CLASSROOM_ROLES, TEACHING_PRESETS, apply
        from lesson_duration import role_budget
        from board_flow import preset_board_notes
        with tempfile.TemporaryDirectory() as folder:
            lesson={'title':'Lesson','pages':[{'id':'p','cues':[
                {'id':name,'role':name,'tts':'Explanation.'} for name in CLASSROOM_ROLES]}]}
            signatures=set()
            for name,preset in TEACHING_PRESETS.items():
                styled,meta=apply(folder,{**lesson,'teaching_preset':name})
                pace=tuple(x['delivery_pace'] for x in meta['resolved'])
                self.assertEqual(len(pace),9)
                signatures.add(pace)
                report=role_budget(styled,styled['pages'])
                self.assertEqual(report['thresholds']['algebra'],preset['budget'][0])
                self.assertEqual(report['recap'],preset['repeat'])
                low,high=preset['persistent']
                self.assertEqual(preset_board_notes({**styled,'persistent_zones':[{'action_ids':['a']*low}]}),[])
            self.assertEqual(len(signatures),4)

    def test_preset_pace_needs_real_trial_and_checks_timeline(self):
        from array import array
        import wave
        import math
        from voice_trials import run as run_trials
        from trial_review import confirm_submitted_samples,require_target_voice,verify_locked_timeline
        from trial_materials import build_plan
        from trial_materials import fingerprint as stamp
        from course import compile_lesson,prepare,digest
        from handout_bundle import digest as file_hash
        with tempfile.TemporaryDirectory() as folder:
            project=Path(folder).resolve()
            project_voice={'backend':'user','speed':1}
            lesson=dict(title='A',teaching_preset='problem-drill',speech=project_voice,
                        pages=[dict(id='p',cues=[
                        dict(id='a',role='key_turn',tts='Consider this.',audio='a.wav',actions=[]),
                        dict(id='b',role='transition',tts='Continue now.',audio='b.wav',actions=[])])])
            save(project/'lesson.json',lesson)
            source=project/'a.wav'
            with wave.open(str(source),'wb') as wav:
                wav.setparams((1,2,24000,0,'NONE','not compressed'))
                wav.writeframes(array('h',(round(4500*math.sin(2*math.pi*230*i/24000))
                                          for i in range(48000))).tobytes())
            shutil.copy2(source,project/'b.wav')
            plan=build_plan(project,max_extra=0)
            rows=[r for r in plan['items'] if r.get('preset_pace')]
            self.assertEqual({r['preset_pace'] for r in rows},{.97,1.05})
            for row in rows:
                shutil.copy2(source,project/(row['id']+'.wav'))
            save(project/'plan.json',plan)
            save(project/'voice.json',{**project_voice,'recordings_dir':'.'})
            trial=project/'voice-trial'
            def audition(selection):
                run_trials(project/'voice.json',trial,selection,project/'plan.json',project)
                confirm_submitted_samples(project,'本课节奏测试夹具')
            audition([rows[0]['id']])
            with self.assertRaisesRegex(ValueError,'节奏试音'):
                require_target_voice(project,project_voice)
            audition([r['id'] for r in rows])
            cooked,pages=compile_lesson(project)
            timed,pcm,stats=prepare(project,cooked,pages,argparse.Namespace(draft=False,fps=24,backend=None,voice=None))
            records=timed['pages'][0]['cues']
            self.assertGreater(records[0]['end']-records[0]['start'],records[1]['end']-records[1]['start'])
            self.assertTrue(all(x['speed']==1 for x in records))
            with wave.open(str(project/'narration.wav'),'wb') as wav:
                wav.setparams((1,2,24000,0,'NONE','not compressed'));wav.writeframes(bytes(pcm))
            report={**stats['audio_preflight'],'narration_sha256':file_hash(project/'narration.wav')}
            save(project/'audio-preflight.json',report)
            timed.update(narration_sha256=report['narration_sha256'],audio_preflight_sha256=stamp(report))
            verify_locked_timeline(project,timed)
            records[0]['delivery_pace']=1.05
            with self.assertRaisesRegex(ValueError,'预设倍率'):
                verify_locked_timeline(project,timed)

    def test_invalid_image_or_tex_does_not_overwrite_draft(self):
        from intake import init_images
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder).resolve()
            target=root/'course'
            picture=root/'bad.png';picture.write_bytes(b'invalid')
            with self.assertRaisesRegex(ValueError,'PNG'):
                init_images(target,[picture],[],None,{})
            self.assertFalse(target.exists())
            from intake import image_latex
            with self.assertRaisesRegex(ValueError,'LaTeX'):
                image_latex(r'公式 $m=\\special{x}$。')


class RenderUnitTests(unittest.TestCase):
    @staticmethod
    def timeline(retake=.0):
        a_end=.6+retake
        boundary=1.+retake
        pens=[dict(start=.2,end=.55,points=[[1,2],[2,3]],width=3,color='#222222'),
              dict(start=boundary+.1,end=boundary+.3,points=[[2,3],[3,4]],width=3,color='#222222')]
        cues=[dict(id='a',tts='第一段。',start=.1,end=a_end,pause_before=.1),
              dict(id='b',tts='第二段。',start=boundary,end=boundary+.7,pause_before=.01+retake)]
        page=dict(id='p',title='同页',index=0,start=0.,end=2.+retake,duration=2.+retake,
                  frames=round((2.+retake)*24),camera='static',strokes=pens,cues=cues)
        return dict(fps=24,duration=page['duration'],pages=[page])

    def test_shifted_unchanged_segment_keeps_the_same_visual_fingerprint(self):
        from course import digest
        from engine_render import segment_plan
        old,new=(list(segment_plan(self.timeline(n))) for n in (0.,.25))
        self.assertEqual(len(old),2)
        self.assertEqual(new[1]['start_frame']-old[1]['start_frame'],6)
        self.assertEqual(digest(new[1]['visual']),digest(old[1]['visual']))
        first=old[1]['visual']['strokes'][0]
        self.assertEqual(first['end'],0)
        self.assertEqual(first['points'],self.timeline()['pages'][0]['strokes'][0]['points'])

    def test_continuous_stroke_linked_take_or_native_scene_keeps_one_unit(self):
        from engine_render import segment_plan
        for kind in ('stroke','native','link','animation'):
            data=self.timeline()
            page=data['pages'][0]
            if kind=='stroke':
                page['strokes'][0]['end']=1.1
            elif kind=='native':
                page['native_scenes']={'manim':{'source':'scene.py'}}
            elif kind=='link':
                page['cues'][1]['join_with_previous']=True
            else:
                page['scene_tracks']={'initial':{'x':0},'events':[
                    dict(track='x',start=.7,end=1.2,**{'from':0,'to':1})]}
            self.assertEqual(len(list(segment_plan(data))),1,kind)

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'),'requires FFmpeg')
    def test_cache_rechecks_bytes_and_force_bypasses_a_valid_hit(self):
        from engine_render import cached_unit,video_args
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            db={'schema':1,'entries':{}}
            runs=[]
            def render(part,work):
                runs.append(part)
                subprocess.run(['ffmpeg','-nostdin','-loglevel','error','-f','lavfi','-i',
                                'color=s=64x64:r=12:d=0.5',
                                *video_args(12),str(part)],check=True)
            def call(force=False):
                return cached_unit(root,db,'0'*64,6,64,64,12,render,force=force)
            entry,hit=call()
            self.assertFalse(hit)
            self.assertTrue(call()[1])
            (root/entry['file']).write_bytes(b'damaged clip')
            self.assertFalse(call()[1])
            self.assertFalse(call(force=True)[1])
            self.assertEqual(len(runs),3)

    def test_global_style_change_invalidates_the_render_profile(self):
        from engine_render import renderer_setup
        with tempfile.TemporaryDirectory() as folder:
            font=Path(folder)/'font'
            font.write_bytes(b'controlled font identity')
            data=self.timeline()
            data['video_style']={'paper':'grid'}
            _,old=renderer_setup('notebook',None,font,data,1280,False)
            data['video_style']['paper']='plain'
            _,new=renderer_setup('notebook',None,font,data,1280,False)
            self.assertNotEqual(old,new)
