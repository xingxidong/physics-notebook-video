import json
from hashlib import sha256
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))

import platform_install as installer
from classroom_terms import collect
from doubao_distribution import replace_notes
from learning_bundle import sync_cards
from speech_packages import CARDS, CONTEXT, TARGET, card_members, compact_json, fingerprints, saved_cards, write_cards


class DistributionTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name).resolve()

    def test_doubao_full_compaction_preserves_every_value(self):
        from speech_packages import compact_json,parse_json
        source=Path(__file__).resolve().parents[1]/'assets/classroom-card-editing.json'
        raw=source.read_bytes()
        original=parse_json(raw)
        compact=compact_json(original)
        self.assertEqual(parse_json(compact),original)
        self.assertGreater(len(raw)-len(compact),200_000)

    @unittest.skipUnless(shutil.which('ffmpeg'),'bundled recordings require FFmpeg')
    def test_sample_replay_reads_only_manifest_recordings_without_formal_approval(self):
        import course
        import sample_kit
        from revision_ledger import MUX

        output=self.root/'sample'
        manifest=sample_kit.verify()
        args=SimpleNamespace(backend=None,voice=None,draft=False,fps=15)

        with patch('voice.http',side_effect=AssertionError('sample used a speech API')):
            receipt=sample_kit.render(output,width=320)
            self.assertEqual(receipt['backend'],'bundled_recordings')
            self.assertEqual(receipt['speech_api_calls'],0)
            self.assertTrue((output/'narration.wav').is_file())
            self.assertTrue((output/'video.mp4').is_file())
            self.assertFalse((output/MUX).exists())
            lesson,pages=course.compile_lesson(output)
            self.assertNotIn('target_voice',json.loads((output/'timeline.json').read_text()))
            with self.assertRaisesRegex(ValueError,'音色锁'):
                course.prepare(output,lesson,pages,args)
            (output/pages[0]['cues'][0]['audio']).write_bytes(b'different recording')
            with self.assertRaisesRegex(ValueError,'与随包清单不符'):
                course.prepare(output,lesson,pages,args,bundled_recordings=manifest['files'])

    def test_doctor_distinguishes_package_identity_from_local_capability(self):
        from unittest.mock import patch
        from platform_install import environment_doctor, host_identity
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            (root/'VERSION').write_text('0.28.4')
            (root/'skill.json').write_text(json.dumps({'distribution_target':'workbuddy'}))
            self.assertEqual(host_identity(root,None,environ={})['host'],'workbuddy')
            child=root/'.claude'/'skills'
            self.assertEqual(host_identity(child,None,environ={})['host'],'claude')
            with patch('platform_install.shutil.which',return_value=None):
                result=environment_doctor(None,'doubao',root=root,probe=lambda *a,**kw:None)
            self.assertEqual(result['host'],'doubao')
            self.assertEqual(result['mode'],'remote_handoff')
            self.assertFalse(result['ok'])
            self.assertIn('远程 TTS 音频包',result['handoff']['label'])
            self.assertIn('fix',result['checks']['ffmpeg'])


    def test_reads_and_merges_both_archive_layouts_and_rejects_integrity_errors(self):
        original=self.root/'full'/CARDS
        slim=self.root/'slim'/CARDS
        changes=self.root/'update'/'classroom-cards.json'
        cards={'分量':{'readings':['fen1 liang4'],'example':'沿这个方向求分量。'},
               '压强':{'readings':['ya1 qiang2'],'sense':'单位面积上的压力。'}}
        write_cards(original,cards)
        write_cards(slim,cards,sharded=True)
        for install in ('full','slim'):
            for rel in (CONTEXT,TARGET):
                dest=self.root/install/rel
                dest.parent.mkdir(parents=True,exist_ok=True)
                text='{"field":["原句"]}' if rel==TARGET and install=='slim' else '{ "field": ["原句"] }\n'
                dest.write_text(text,encoding='utf-8')
        self.assertEqual(fingerprints(self.root/'full'),fingerprints(self.root/'slim'))
        self.assertEqual(saved_cards(original),saved_cards(slim))
        write_cards(changes,{'分量':{'readings':['fen1 liang4'],'flow':'两字连读。'}})
        sync_cards(changes,original)
        sync_cards(changes,slim)
        self.assertEqual(saved_cards(original),saved_cards(slim))
        reverse=self.root/'recovered'/'classroom-cards.json'
        sync_cards(slim,reverse)
        self.assertEqual(saved_cards(reverse),saved_cards(original))
        shard,=card_members(slim)
        shard.write_bytes(shard.read_bytes()+b' ')
        with self.assertRaisesRegex(ValueError,'分片指纹不符'):
            saved_cards(slim)
        shard.unlink()
        with self.assertRaisesRegex(ValueError,'缺少读音卡分片'):
            saved_cards(slim)

    def test_duplicate_term_in_different_shards_is_rejected(self):
        index=self.root/'classroom-cards.json'
        blob=compact_json({'schema':1,'cards':{'分量':{'readings':['fen1 liang4']}}})
        digest=sha256(blob).hexdigest()
        members=[f'classroom-cards-part-{i:03d}-{digest[:16]}.json' for i in (1,2)]
        for member in members:
            (self.root/member).write_bytes(blob)
        index.write_bytes(compact_json(dict(schema=2,count=2,parts=[
            dict(file=member,sha256=digest) for member in members])))
        with self.assertRaisesRegex(ValueError,'重复词条'):
            saved_cards(index)

    def test_indexed_notes_keep_term_tables_and_fallback_examples(self):
        notes=self.root/'references'
        notes.mkdir()
        note=notes/'first-round-test.md'
        note.write_text('# 波动\n\n## 判断相位\n\n| 术语 | 拼音 | 词义与语境 |\n'
                        '| --- | --- | --- |\n| 相位 | xiang4 wei4 | 振动进行到哪一步。 |\n'
                        '\n“在这个时刻比较相位。”\n',encoding='utf-8')
        cards=self.root/'classroom-cards.json'
        before=collect(notes,cards)
        self.assertEqual(before['相位']['example'],'在这个时刻比较相位。')
        receipt=replace_notes(self.root,{})
        self.assertEqual(list(receipt),['references/first-round-test.md'])
        self.assertNotIn('在这个时刻比较相位',note.read_text(encoding='utf-8'))
        self.assertEqual(collect(notes,cards),before)

    def test_zip_four_limits_and_workbuddy_metadata(self):
        archive=self.root/'skill.zip'
        content=b'A'*1000
        with ZipFile(archive,'w',compression=ZIP_DEFLATED) as z:
            z.writestr(installer.NAME+'/SKILL.md',content)
            z.writestr(installer.NAME+'/second.txt',content)
        compressed=archive.stat().st_size
        tests=[((3,compressed-1,3000),'ZIP size'),
               ((3,1900,3000),'total limit'),
               ((1,3000,3000),'ZIP entries'),
               ((3,3000,999),'per-file limit')]
        for limits, message in tests:
            with self.subTest(message=message),patch.dict(installer.LIMITS,{'doubao':limits}):
                report=installer.verify_zip(archive,'doubao',quiet=True,strict=False)
                self.assertFalse(report['ok'])
                self.assertTrue(any(message in error for error in report['errors']))
        root=self.root/'source'
        root.mkdir()
        (root/'SKILL.md').write_text('---\nname: physics-notebook-video\ndescription: Physics lesson\n---\n\n# 内容\n')
        (root/'VERSION').write_text('0.27.17\n')
        installer.workbuddy_metadata(root)
        installer.workbuddy_metadata(root)
        front=(root/'SKILL.md').read_text()
        self.assertEqual(front.count('\nversion:'),1)
        self.assertEqual(front.count('\ndisplay_name_en:'),1)
        self.assertIn('# 内容',front)
        self.assertEqual(installer.destination('workbuddy','project',str(self.root),None),
                         self.root/'.codebuddy'/'skills'/installer.NAME)
