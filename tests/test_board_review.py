import argparse
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))

from board_review import check
from course import compile_lesson, prepare
from course_outline import check_lesson, timing_report
from layout import audit_lesson
from lesson_review import approve, prepare_review, require
from teaching import audit


class BoardReviewTests(unittest.TestCase):
    def fixture(self,root):
        source=json.loads((ROOT/'assets/dimension-board.json').read_text())
        source['opening']={'author':'示例作者','school':'示例学校'}
        (root/'讲义.md').write_text('样例讲义正文。\n')
        return source

    def draft(self,root,source):
        lesson,pages=compile_lesson(root,source)
        data,_,_=prepare(root,lesson,pages,argparse.Namespace(draft=True,fps=24,backend=None,voice=None))
        return lesson,pages,data

    def test_measured_board_carries_geometry_and_timings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            lesson,pages,data=self.draft(root,self.fixture(root))
            self.assertEqual(data['pages'][0]['duration'],3)
            self.assertEqual(data['pages'][0]['id'],'opening-card')
            self.assertEqual(audit_lesson(pages)['warnings'],[])
            self.assertEqual(check(lesson,pages,data)['warnings'],[])
            self.assertEqual(check_lesson(root,lesson,pages)[1],[])
            inherited=[s for s in data['pages'][2]['strokes'] if s.get('carried')]
            self.assertTrue(any(s['board_id']=='candidate' and s['end']==0 for s in inherited))
            self.assertTrue(any(s['board_group']=='cart' for s in inherited))
            result=timing_report(root,lesson,data)
            self.assertEqual(result['units'][0]['stages'][1]['planned_minutes'],.6)

    def test_motion_penetration_reports_time_and_blocks_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            source=self.fixture(root)
            source['pages'][0]['layout']['motion_boxes']=[
                {'cue':'compare','fraction':.5,'objects':{'block':[215,372,270,412],'track':[150,403,390,418]},
                 'disjoint':[['block','track']]}]
            lesson,pages,data=self.draft(root,source)
            report=check(lesson,pages,data)
            finding=next(x for x in report['warnings'] if x['code']=='motion-penetration')
            self.assertEqual(finding['page'],'p01')
            self.assertGreater(finding['time'],3)
            prepare_review(root,lesson,pages,report,audit_lesson(pages),audit(root,lesson,pages))
            with self.assertRaisesRegex(ValueError,'排版检查项'):
                approve(root,lesson,'测试用确认')

    def test_model_is_complete_before_first_spoken_reference(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            source={
                'title':'模型', 'opening':{'author':'示例作者'},
                'pages':[
                    {'id':'p01','layout':{'prewritten':['circuit'],'checkpoints':[
                        {'cue':'introduce','at':'start','visible':['circuit']}]},
                     'cues':[{'id':'introduce','tts':'看 A 点。','actions':[
                         {'type':'line','from':[190,220],'to':[330,220],'board_group':'circuit'},
                         {'type':'math','latex':'A','x':170,'y':195,'board_group':'circuit'},
                         {'type':'math','latex':'V_A=V_0','x':540,'y':190,'id':'voltage'}]}]},
                    {'id':'p02','layout':{'carry':['circuit']},
                     'cues':[{'id':'reuse','tts':'还是这张图。'}]},
                ],
            }
            lesson,pages,data=self.draft(root,source)
            first,second=data['pages'][-2:]
            diagram=[s for s in first['strokes'] if s.get('board_group')=='circuit']
            self.assertTrue(diagram and all(s['end']==0 for s in diagram))
            self.assertTrue(all(s['start']>=first['cues'][0]['start']
                                for s in first['strokes'] if s.get('board_id')=='voltage'))
            self.assertEqual(len(diagram),sum(s.get('carried',False) for s in second['strokes']))
            self.assertEqual(check(lesson,pages,data)['warnings'],[])

            del source['pages'][0]['layout']['prewritten']
            lesson,pages,data=self.draft(root,source)
            self.assertEqual(check(lesson,pages,data)['warnings'][0]['missing'],['circuit'])

    def test_approval_invalidated_when_script_or_cover_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            source=self.fixture(root)
            lesson,pages,data=self.draft(root,source)
            prepare_review(root,lesson,pages,check(lesson,pages,data),audit_lesson(pages),audit(root,lesson,pages))
            with self.assertRaisesRegex(ValueError,'等待人审'):
                require(root,lesson)
            approve(root,lesson,'测试用确认')
            require(root,lesson)
            source['pages'][0]['cues'][0]['tts']+=' 我们接着用图来判断。'
            edited,_=compile_lesson(root,source)
            with self.assertRaisesRegex(ValueError,'已更新'):
                require(root,edited)
            lesson['opening']['author']='改过的作者'
            with self.assertRaisesRegex(ValueError,'已更新'):
                require(root,lesson)


    def locked_source(self):
        def equation(key, latex, zone=None):
            return dict(type='math',id=key,latex=latex,size=26,**({'zone':zone} if zone else {}))
        spec={'preset':'lesson-board','zones':{'scratch':[150,400,375,200]},
              'scratch_zones':['scratch']}
        return dict(title='锁区验证',show_titles=False,persistent_zones=[
            dict(id='law',start_page='p',through_cue='summary',rect=[730,115,360,220],
                 action_ids=['force','energy','result'])],pages=[
            dict(id='p',layout={**spec,'clear_scratch':[{'cue':'reduce','zones':['scratch']}]},cues=[
                dict(id='model',tts='从这条关系开始，左边先写一步计算。',actions=[
                    equation('force','F=ma'),equation('old','v=0','scratch'),
                    dict(type='line',id='track',zone='diagram',**{'from':[220,230],'to':[440,230]})]),
                dict(id='reduce',tts='接着写出能量和下一步。',actions=[
                    equation('energy','E=mv^2/2'),equation('new','v=at','scratch')])]),
            dict(id='q',layout=spec,cues=[dict(id='summary',tts='现在把结果写出来，并对照前两条关系。',actions=[
                equation('result','x=vt')])])])

    def test_persistent_zone_survives_clear_and_turn_with_original_positions(self):
        with tempfile.TemporaryDirectory() as tmp:
            lesson,pages,data=self.draft(Path(tmp),self.locked_source())
            first,second=data['pages']
            self.assertEqual(check(lesson,pages,data)['errors'],[])
            by_id=lambda p,key:[s for s in p['strokes'] if s.get('board_id')==key]
            self.assertTrue(all('visible_until' in s for s in by_id(first,'old')))
            self.assertTrue(all('visible_until' not in s for s in by_id(first,'force')))
            self.assertEqual([s['points'] for s in by_id(first,'force')],
                             [s['points'] for s in by_id(second,'force')])
            self.assertTrue(by_id(second,'track'))
            self.assertFalse(by_id(second,'old') or by_id(second,'new'))
            self.assertEqual(audit_lesson(pages)['warnings'],[])

    def test_persistent_erase_overlap_and_parallel_writing_are_hard_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            source=self.locked_source()
            source['pages'][0]['layout']['clear_scratch'][0]['zones'].append('persistent')
            source['pages'][0]['cues'][1]['actions'].append(
                dict(type='text',id='bad',text='F',x=745,y=127,size=26,allow_overlap=True))
            lesson,pages,data=self.draft(Path(tmp),source)
            first,second=data['pages']
            first['strokes'].append(dict(first['strokes'][0],board_id='extra'))
            second['strokes']=[s for s in second['strokes'] if s.get('board_id')!='force']
            report=check(lesson,pages,data)
            errors={row['code']:row for row in report['errors']}
            self.assertTrue({'persistent-clear','persistent-intrusion','persistent-carry',
                             'ink-overlap','parallel-formulas'} <= errors.keys(),errors)
            self.assertEqual(errors['parallel-formulas']['cue'],'model')
            self.assertIn('这条关系',errors['parallel-formulas']['text'])

    def test_declared_geometry_cannot_block_persistent_zone(self):
        with tempfile.TemporaryDirectory() as tmp:
            source=self.locked_source()
            source['pages'][1]['layout']={**source['pages'][1]['layout'],'motion_boxes':[
                dict(cue='summary',fraction=.5,objects={'ball':[725,140,785,190]})]}
            lesson,pages,data=self.draft(Path(tmp),source)
            report=check(lesson,pages,data)
            self.assertIn('persistent-motion',{row['code'] for row in report['errors']})

    def test_following_label_uses_scene_state_and_catches_intrusion(self):
        from board_flow import stroke_at
        with tempfile.TemporaryDirectory() as tmp:
            source=self.locked_source()
            first=source['pages'][0]
            first['scene_initial']={'object_x':0}
            first['scene_events']=[dict(id='move',track='object_x',cue_id='reduce',at='start',duration=.75,to=550)]
            first['cues'][0]['actions'].append(dict(id='label',type='math',latex='P',x=245,y=140,size=26,
                 follow={'x':{'track':'object_x'}}))
            lesson,pages,data=self.draft(Path(tmp),source)
            page=data['pages'][0]
            mark=next(s for s in page['strokes'] if s.get('board_id')=='label')
            before=stroke_at(page,mark,mark['start'])['points'][0][0]
            after=stroke_at(page,mark,page['duration'])['points'][0][0]
            self.assertAlmostEqual(after-before,550)
            self.assertNotIn('scene-consumer',{r['code'] for r in audit(tmp,lesson,pages)['errors']})
            self.assertIn('persistent-intrusion',{row['code'] for row in check(lesson,pages,data)['errors']})

    def test_runtime_stops_all_renderers_before_creating_cache(self):
        from engine_render import render
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            _,_,data=self.draft(root,self.locked_source())
            events=data['pages'][0]['strokes']
            events.append(dict(events[0],board_id='competing',points=[[610,370],[630,370]]))
            for engine in ('notebook','manim','motion-canvas'):
                with self.subTest(engine=engine), self.assertRaisesRegex(ValueError,'同时书写'):
                    render(root,data,Path('unused.ttf'),1280,engine,preview=True)
            self.assertFalse((root/'cache/segment_cache_manifest.json').exists())


if __name__=='__main__':
    unittest.main()
