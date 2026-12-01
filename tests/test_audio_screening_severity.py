import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from classroom_probe import locate
from handout_bundle import digest
from production_workflow import read, save
from revision_ledger import card_groups, coverage, load, register_detected, write_listening_page
from speech_continuity import FRAME, classified, effective_speech_dbfs, join_candidates
from speech_probe import compare_letter_windows, different_readouts, normalize_phones


def observations(first, second):
    return [{'text': first, 'detector': '窄窗'}, {'text': second, 'detector': '宽窗'}]


class PhoneComparison(unittest.TestCase):
    def test_ipa_notation_and_contextual_release_are_equivalent(self):
        for narrow, wide in [('ʔ eː m', 'iɛ5 m'), ('ɛ m u5', 'e m ə')]:
            evidence = observations(narrow, wide)
            self.assertEqual(compare_letter_windows(evidence, 'M'), 'supports_target')
            self.assertEqual([row['core'] for row in evidence], ['e m', 'e m'])
            self.assertEqual([row['text'] for row in evidence], [narrow, wide])
        self.assertEqual(normalize_phones('m u5', 'M'), normalize_phones('m ə', 'M'))
        self.assertFalse(different_readouts(observations('fen4 liang4', 'fen1 liang4')))

    def test_letters_extra_syllables_and_repetitions_remain_visible(self):
        for contrary in ['e n', 'i e m', 'ɛ m e m']:
            with self.subTest(contrary=contrary):
                self.assertEqual(compare_letter_windows(observations('e m', contrary), 'M'),
                                 'disputed_needs_human')
        self.assertEqual(compare_letter_windows(observations('e m', ''), 'M', quiet_ms=120),
                         'disputed_needs_human')

    def test_empty_or_neighbour_audio_falls_into_alignment_review(self):
        for contrary in ['', 'tʂ ɨ', 'ʔ a m s']:
            self.assertEqual(compare_letter_windows(observations('e m', contrary), 'M'),
                             'alignment_pending')
        self.assertEqual(compare_letter_windows(observations('e m', 'e n'), 'M', aligned=False),
                         'alignment_pending')
        empty = dict(id='1.1.0',term='切',expected='qie1',offset=0,page='p',cue='a',start=1,end=1,
                     timing='word',split_in_script=False)
        actual = locate([empty],[[('qie1',1.)],[('qie1',1.)]])[0]
        self.assertEqual(actual['reason'],'uncertain_location')


class SignalSeverity(unittest.TestCase):
    def test_thresholds_distinguish_review_from_blocking(self):
        for kind, field, values in [
            ('tight-join', 'quiet_seconds', (.049, .05)),
            ('join-transient', 'peak_step', (.3501, .35)),
            ('level-jump', 'change_db', (10.001, -10)),
        ]:
            with self.subTest(kind=kind):
                high, low = [classified(kind, **{field: value}) for value in values]
                self.assertEqual((high['severity'], low['severity']), ('blocker', 'advisory'))

    def test_speech_rms_uses_complete_sentences_and_seams_use_strongest_near_impulse(self):
        signal = {'levels': [4000]*80 + [250]*20 + [0]*12 + [4000]*102}
        common = dict(page='p',intentional=False,complete=True,offset=0,end_offset=1,text='说')
        before = dict(common, cue='a',segment_id='p/a',start=0,end=.50)
        after = dict(common, cue='b',segment_id='p/b',start=.55,end=1)
        rows, used = join_candidates([before,after], signal,[(.45,.22),(.48,.46),(.72,.80)])
        by_kind = {row['kind']:row for row in rows}
        self.assertNotIn('level-jump', by_kind)
        self.assertEqual(by_kind['tight-join']['severity'],'advisory')
        self.assertEqual(by_kind['join-transient']['peak_step'], .46)
        self.assertEqual(by_kind['join-transient']['clip_range'], [0,1])
        self.assertEqual(used, {.45,.48})
        source = {'levels': [0]*15 + [1500]*35 + [0]*10}
        self.assertAlmostEqual(effective_speech_dbfs(source, 0, len(source['levels'])*FRAME), -26.79, places=1)


class LedgerScreening(unittest.TestCase):
    def test_rescan_retires_old_automated_noise_and_keeps_decisions(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            media = project/'video.mp4'
            media.write_bytes(b'media')
            text = '前一句。后一句。'
            timeline = dict(pages=[dict(id='p',start=0,cues=[dict(id='a',start=0,end=3,tts=text)])])
            save(project/'timeline.json', timeline)
            def row(kind, offset, end, score=1):
                return dict(kind=kind,start=1.0,severity_score=score,
                            anchors=[dict(segment_id='p/a',offset=offset,end_offset=end)])
            old = [row('level-jump',0,4), row('tight-join',4,8,1.8), row('join-transient',4,8,2)]
            with patch('revision_ledger.segment_hashes', return_value={'p/a':'pcm'}):
                register_detected(project,timeline,media,digest(media),old)
                data = load(project)
                by_kind = {item['kind']:key for key,item in data['items'].items()}
                decision = data['items'][by_kind['tight-join']]
                decision.pop('current_time')
                decision.update(status='waived',review=dict(mp4_sha256=digest(media),reviewer='教师',
                                evidence='整句实听',reason='自然接续',clip_sha256='receipt'))
                save(project/'revision_ledger.json',data)
                register_detected(project,timeline,media,digest(media),[old[-1]],
                                  reconcile={f'auto:{kind}' for kind in by_kind})
            data = load(project)
            retired = by_kind['level-jump']
            self.assertIn(retired, data['retired_automatic'])
            self.assertNotIn(retired, read(project/'revision-plan.json')['occurrences'])
            self.assertEqual(data['items'][by_kind['tight-join']],decision)
            groups = card_groups(data)
            self.assertEqual(groups,[[by_kind['join-transient'],by_kind['tight-join']]])
            out = project/'revision-review'
            out.mkdir()
            save(project/'revision-advisories.json',dict(sha256=digest(media),counts={'level-jump':1},
                items=[dict(kind='level-jump',start=1.0,text='前一句。后一句。')]))
            write_listening_page(out,data,coverage(project,media)[0],
                {key:{'file':'revision-review/clip.wav'} for key in data['items']})
            html = (out/'试听清单.html').read_text()
            self.assertEqual(html.count('<audio '), 1)
            self.assertIn('<details><summary>提示级', html)
            self.assertLess(html.index(by_kind['join-transient']),html.index(by_kind['tight-join']))


class AudioPreflightTests(unittest.TestCase):
    @staticmethod
    def tone(level, duration=.85):
        from array import array
        from math import pi,sin
        return array('h',(round(level*sin(2*pi*225*i/24000))
                          for i in range(round(24000*duration)))).tobytes()

    def test_adjacent_takes_with_14_db_gap_are_normalized_to_minus_16_lufs(self):
        from speech_continuity import normalize_take
        before, after = [], []
        for source in (self.tone(1900),self.tone(10136)):
            peak_safe, stats=normalize_take(source)
            self.assertEqual(len(peak_safe),len(source))
            _, measured=normalize_take(peak_safe)
            before.append(stats['input_lufs'])
            after.append(measured['input_lufs'])
            self.assertLessEqual(measured['true_peak_db'],-1.5)
        self.assertAlmostEqual(before[1]-before[0],14.54,delta=.12)
        self.assertTrue(all(abs(value+16)<.25 for value in after))

    def test_natural_breath_respects_explicit_link_and_existing_silence(self):
        from speech_continuity import breath_samples
        a,b=self.tone(4500),self.tone(5000)
        inserted,report=breath_samples(a,b,240)
        self.assertGreaterEqual(inserted,2880)
        self.assertLessEqual(inserted,3840)
        self.assertEqual(report['before_ms'],10.)
        self.assertGreaterEqual(report['after_ms'],130.)
        self.assertEqual(breath_samples(a,b,0,linked=True),(0,None))
        self.assertEqual(breath_samples(a,b,1920),(0,None))
        self.assertEqual(breath_samples(a+bytes(2400),bytes(1440)+b,0),(0,None))

    def test_after_healing_unacceptable_boundary_blocks_master(self):
        from speech_continuity import check_take_levels
        cues=[dict(id='a',tts='响的句子。',start=0,end=1,audio_take='p/a'),
              dict(id='b',tts='很轻的句子。',start=1,end=2,audio_take='p/b')]
        t=dict(pages=[dict(id='p',start=0,cues=cues)])
        pcm=self.tone(17000,1)+self.tone(350,1)
        with self.assertRaisesRegex(ValueError,'p/a → p/b'):
            check_take_levels(pcm,t,[])
        pcm=bytearray(self.tone(10000,1)+self.tone(2000,1))
        measure=[dict(id=ident,peak_limit_db=-1.5,true_peak_db=-15) for ident in ('p/a','p/b')]
        self.assertLessEqual(abs(check_take_levels(pcm,t,measure,adjust=True)[0]['delta_db']),10)


if __name__=='__main__':
    unittest.main()
