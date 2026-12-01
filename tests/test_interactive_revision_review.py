import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from handout_bundle import digest
from learning_bundle import database_samples, merge
from production_workflow import read, save
from revision_ledger import DISPUTED, RERECORD, coverage, load, register_detected
from revision_review import FORMAT, advisory_entries, apply, controls, parse, review_meta, static_review_meta
from review_learning import classify, focus_checks, records


class InteractiveReviewTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.project = self.root/'lesson'
        self.project.mkdir()
        self.db = self.root/'feedback.sqlite3'
        override = patch.dict(os.environ, PHYSICS_NOTEBOOK_FEEDBACK_DB=str(self.db))
        override.start()
        self.addCleanup(override.stop)
        self.media = self.project/'video.mp4'
        self.media.write_bytes(b'controlled mp4 fixture')
        self.text = '画出向心加速度，再求切向分量。'
        self.term = '向心加速度'
        self.expected = 'xiang4 xin1 jia1 su4 du4'
        self.timeline = dict(target_voice=dict(profile_sha256='9'*64),
                             pages=[dict(id='p',start=0,cues=[dict(id='c',start=0,end=3,tts=self.text)])])
        save(self.project/'timeline.json',self.timeline)
        save(self.project/'lesson.json',dict(title='旧课'))
        observations = [
            dict(detector='声音窗口 1',text=self.expected,supports_target=True),
            dict(detector='声音窗口 2',text=self.expected.replace('xiang4','xiang1'),supports_target=False),
        ]
        self.term_hit = dict(kind='recognition-dispute',start=.5,expected=self.expected,target=self.term,
                             model_sha256='8'*64,observations=observations,
                             anchors=[dict(segment_id='p/c',offset=2,end_offset=7,text_field='tts')])
        self.seam_hit = dict(kind='tight-join',start=1.9,
                            anchors=[dict(segment_id='p/c',offset=8,end_offset=14,text_field='tts')])
        with patch('revision_ledger.segment_hashes',return_value={'p/c':'before'}):
            register_detected(self.project,self.timeline,self.media,digest(self.media),
                              [self.term_hit,self.seam_hit])
        self.data = load(self.project)
        self.term_id = self.data['classes']['auto:recognition-dispute'][0]
        self.seam_id = self.data['classes']['auto:tight-join'][0]
        out = self.project/'revision-review'
        out.mkdir()
        self.clip = out/'review.wav'
        self.clip.write_bytes(b'clip from current mp4')
        self.other = out/'occurrence.wav'
        self.other.write_bytes(b'isolated occurrence')
        self.clips = {key:dict(file='revision-review/occurrence.wav',sha256=digest(self.other),
                               card_file='revision-review/review.wav',card_sha256=digest(self.clip))
                      for key in self.data['items']}
        self.index = dict(media_sha256=digest(self.media), timeline_sha256=self.data['timeline_sha256'],
                          occurrence_clips=self.clips,advisory_entries={},advisory_clips={})
        self.save_index()

    def save_index(self):
        save(self.project/'revision-review/index.json',self.index)

    def payload(self, *decisions):
        self.data = load(self.project)
        meta = review_meta(self.data,self.index['occurrence_clips'],self.index['advisory_entries'],
                           self.index['advisory_clips'])
        rows = []
        for key,action in decisions:
            entry = meta['entries'][key]
            rows.append(dict(occurrence_id=key,token=entry['token'],clip_sha256=entry['clip_sha256'],
                             action=action,reason_code='natural_link' if action=='waived' else '',
                             note='力与矩连起来读，完整语段重新录。' if action==RERECORD else '已听清当前全句。',
                             tags=['pronunciation','term_split'] if action==RERECORD else []))
        out = {key:meta[key] for key in ('format','mp4_sha256','timeline_sha256')}
        return dict(out,reviewer='授课人',decisions=rows)

    def test_stale_batch_preflight_is_all_or_nothing(self):
        payload = self.payload((self.term_id,'waived'),(self.seam_id,RERECORD))
        payload['decisions'][1]['token'] = 'stale'
        before = digest(self.project/'revision_ledger.json')
        with self.assertRaisesRegex(ValueError,'已更新'):
            apply(self.project,payload)
        self.assertEqual(digest(self.project/'revision_ledger.json'),before)
        self.assertFalse(self.db.exists())

    def test_validates_audio_that_page_actually_plays(self):
        payload = self.payload((self.term_id,'waived'))
        self.clip.write_bytes(b'changed group clip')
        with self.assertRaisesRegex(ValueError,'试听片段已更换'):
            apply(self.project,payload)
        self.assertEqual(load(self.project)['items'][self.term_id]['status'],DISPUTED)

    def test_legacy_and_new_stale_revisions_are_blocked(self):
        payload = self.payload((self.term_id,'verified'))
        with self.assertRaisesRegex(ValueError,'尚无进入'):
            apply(self.project,payload)
        payload['timeline_sha256'] = '0'*64
        with self.assertRaisesRegex(ValueError,'指纹已过期'):
            apply(self.project,payload)

    def test_verified_requires_current_replacement_and_closes_gate(self):
        item = self.data['items'][self.term_id]
        item.update(status='muxed_in_mp4',replacement_mp4_sha256=self.data['mp4_sha256'],
                    audio_hash='new',recording={'timeline_sha256':self.data['timeline_sha256']},
                    mp4_audio_hashes={'p/c':'new pcm'})
        save(self.project/'revision_ledger.json', self.data)
        payload = self.payload((self.term_id,'verified'),(self.seam_id,'waived'))
        election = apply(self.project,payload)
        self.assertEqual(election['pending'],0)
        self.assertEqual(load(self.project)['items'][self.term_id]['status'],'verified')

    def test_outbox_recovers_without_duplicate_learning_or_reapproval(self):
        payload = self.payload((self.term_id,'waived'))
        with patch('review_learning.persist',side_effect=OSError('write failed')):
            with self.assertRaisesRegex(ValueError,'暂未同步'):
                apply(self.project,payload)
        self.assertEqual(load(self.project)['items'][self.term_id]['status'],'waived')
        result = apply(self.project,payload)
        self.assertTrue(result['repeated'])
        self.assertEqual(result['learning_added'],1)
        self.assertEqual(apply(self.project,payload)['learning_added'],0)
        self.assertEqual(len(records()),1)
        data = load(self.project)
        self.assertNotIn('learning_outbox',data)
        self.assertEqual([r['status'] for r in data['items'][self.term_id]['history']].count('waived'),1)

    def test_whitelist_requires_same_context_timeline_voice_and_acoustic_evidence(self):
        apply(self.project,self.payload((self.term_id,'waived')))
        unlisted, known = classify(self.timeline,'other media','新课',[self.term_hit])
        self.assertEqual(unlisted,[])
        self.assertEqual(known[0]['kind'],'learned-pronunciation')
        same_old, known = classify(self.timeline,digest(self.media),'旧课',[self.term_hit])
        self.assertEqual(same_old,[self.term_hit])
        self.assertEqual(known,[])
        differently_read = {**self.term_hit,'observations':[
            self.term_hit['observations'][0],
            dict(detector='声音窗口 2',text='yi1 '+self.expected,supports_target=False),
        ]}
        conflicting = {**self.term_hit,'observations':[
            {**row,'supports_target':False} for row in self.term_hit['observations']
        ]}
        remaining, known = classify(self.timeline,'other media','新课',[differently_read,conflicting])
        self.assertEqual(remaining,[differently_read,conflicting])
        self.assertEqual(known,[])
        changed_voice = {**self.timeline,'target_voice':{'profile_sha256':'4'*64}}
        self.assertEqual(classify(changed_voice,'other media','新课',[self.term_hit]),([self.term_hit],[]))

    def test_confirmed_error_keeps_gate_and_survives_rescan_and_install_merge(self):
        apply(self.project,self.payload((self.term_id,'waived')))
        self.index = read(self.project/'revision-review/index.json')
        redo = self.payload((self.term_id,RERECORD))
        apply(self.project,redo)
        register_detected(self.project,self.timeline,self.media,digest(self.media),[self.term_hit])
        self.assertEqual(load(self.project)['items'][self.term_id]['status'],RERECORD)
        _, pending = coverage(self.project)
        self.assertIn(self.term_id,{row['occurrence_id'] for row in pending})
        observations = focus_checks([dict(term=self.term,page='p',cue='a',offset=0,expected=self.expected),
                                     dict(term=self.term,page='p',cue='a',offset=7,expected=self.expected)],{})
        self.assertEqual([r['offset'] for r in observations],[0,7])
        self.assertEqual(classify(self.timeline,'other media','新课',[self.term_hit]),([self.term_hit],[]))
        dest = self.root/'installed'/'feedback.sqlite3'
        self.assertEqual(merge(self.db,dest)['audio_reviews_added'],2)
        self.assertEqual(merge(self.db,dest)['audio_reviews_added'],0)
        self.assertEqual(database_samples(dest)[0]['audio_reviews'],2)

    def test_optional_pronunciation_can_be_waived_without_changing_gate(self):
        row = dict(kind='tone-advisory',page='p',cue='c',term=self.term,offset=2,end_offset=7,
                   expected=self.expected,observations=self.term_hit['observations'],model_sha256='8'*64,
                   start=.4)
        times={'p/c':(0,3,self.timeline['pages'][0]['cues'][0])}
        candidates=advisory_entries(self.data,{'items':[row]},times)
        key,=candidates
        self.index['advisory_entries'] = candidates
        self.index['advisory_clips'] = {key:dict(file='revision-review/review.wav',sha256=digest(self.clip))}
        self.save_index()
        pending = coverage(self.project)[1]
        apply(self.project,self.payload((key,'waived')))
        self.assertEqual(coverage(self.project)[1],pending)
        self.assertEqual(load(self.project)['advisory_reviews'][key]['status'],'waived')

    def test_cli_accepts_fenced_json_via_stdin(self):
        payload = self.payload((self.term_id,'waived'))
        body = '审核结论\n```json\n'+json.dumps(payload,ensure_ascii=False)+'\n```'
        self.assertEqual(parse(body)['format'],FORMAT)
        script = Path(__file__).resolve().parents[1]/'scripts/course.py'
        result = subprocess.run([sys.executable,str(script),'apply-review',str(self.project),'--input','-'],
                                input=body,text=True,check=True,capture_output=True)
        self.assertEqual(json.loads(result.stdout)['applied'],1)

    def test_template_keeps_notes_inert_and_contains_offline_export(self):
        mark = '</script><script>window.bad=true</script>'
        doc = static_review_meta({'evidence':mark})
        content = doc.split('</script>',1)[0].split('>',1)[1]
        self.assertEqual(json.loads(content)['evidence'],mark)
        self.assertNotIn(mark,doc)
        self.assertIn('navigator.clipboard.writeText',doc)
        self.assertIn('localStorage',doc)
        self.assertNotIn('script src=',doc)
        card = controls('id',{'clip_sha256':'test','replaced':False})
        self.assertIn('对齐偏移但实听正常',card)
        self.assertIn('needs_rerecord',card)
