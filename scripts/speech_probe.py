"""Local acoustic evidence for a timed occurrence. Both decoding windows preserve natural rate."""
import argparse
from functools import lru_cache
import itertools
import json
import math
from pathlib import Path
import re
import os
import subprocess
from tempfile import TemporaryFile

from feedback_bank import save_report
from term_flow import RATE, acoustic_gap
from tone_review import _digest


# Entire aligned letter name, including a single vowel nucleus for Q.
LETTER_PATTERNS={key:re.compile(pattern) for key,pattern in {
    'Q':r'(?:k|kh) (?:j (?:uː?|u5|ʉː?|ʊ)|ju)',
    'U':r'(?:j (?:uː?|ʉː?)|ju)', 'V':r'v iː?', 'Z':r'z iː?',
    'W':r'd (?:ʌ|ə|a) b (?:ə l|əl|l) (?:j uː?|ju)',
    'X':r'(?:ɛ|e) k s', 'A':r'eɪ', 'M':r'(?:ɛ|e) m', 'F':r'(?:ɛ|e) f',
    'B':r'b iː?', 'C':r's iː?', 'D':r'd iː?', 'E':r'iː?',
    'G':r'(?:dʒ|d ʒ) iː?', 'H':r'eɪ (?:tʃ|t ʃ)', 'I':r'aɪ', 'J':r'(?:dʒ|d ʒ) eɪ',
    'K':r'(?:k|kh) eɪ', 'L':r'(?:ɛ|e) l', 'N':r'(?:ɛ|e) n', 'O':r'oʊ',
    'P':r'(?:p|ph) iː?', 'R':r'(?:ɑːɹ|ɑː? (?:r|ɹ)|ɑː)', 'S':r'(?:ɛ|e) s',
    'T':r'(?:t|th) iː?', 'Y':r'w aɪ',
}.items()}


class Mandarin:
    def __init__(self, folder):
        import numpy as np
        import onnxruntime as ort
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        self.net = ort.InferenceSession(str(folder/'sv.onnx'), options, providers=['CPUExecutionProvider'])
        self.output = next(out.name for out in self.net.get_outputs() if 'pinyin' in out.name)
        self.tokens = {i:k for k,i in json.loads((folder/'vocab.json').read_text()).items()}
        self.norm = [np.fromstring(m,sep=' ',dtype='float32') for m in
                     re.findall(r'\[\s*([-\d.\s]+?)\s*\]',(folder/'am.mvn').read_text()) if len(m)>80]
        if len(self.norm)!=2 or any(len(v)!=560 for v in self.norm):
            raise ValueError('拼音模型的归一化参数应各有 560 项。')

    def decode(self, samples):
        import numpy as np
        import torch
        from torchaudio.compliance.kaldi import fbank
        samples = np.pad(samples,1920)
        samples *= 26000 / max(.001,abs(samples).max())
        frames = fbank(torch.from_numpy(samples[None]),num_mel_bins=80,dither=0,window_type='hamming').numpy()
        ix = np.clip(np.arange(0,len(frames),6)[:,None]+np.arange(-3,4),0,len(frames)-1)
        feats = (frames[ix].reshape(-1,560)+self.norm[0])*self.norm[1]
        logits = self.net.run([self.output],{'feats':feats[None],'feats_lens':np.array([len(feats)],'int32')})[0]
        ids = logits.reshape(-1,len(self.tokens)).argmax(-1)
        return [(self.tokens[int(k)],i*.06-.12) for i,k in enumerate(ids) if k and (not i or k!=ids[i-1])]


class English:
    def __init__(self,folder):
        import torch
        torch.set_num_threads(min(2,torch.get_num_threads()))
        from transformers import Wav2Vec2ForCTC
        self.model=Wav2Vec2ForCTC.from_pretrained(str(folder),local_files_only=True).eval()
        self.tokens={i:k for k,i in json.loads((folder/'vocab.json').read_text()).items()}

    def decode(self,samples):
        import numpy as np
        import torch
        samples=np.pad(samples,1600)
        samples=(samples-samples.mean())/(samples.std()+1e-7)
        with torch.inference_mode():
            ids=self.model(torch.from_numpy(samples[None])).logits[0].argmax(-1).tolist()
        hop=self.model.config.inputs_to_logits_ratio/RATE
        tokens=[]
        frame=0
        for k, repeats in itertools.groupby(ids):
            count=sum(1 for _ in repeats)
            if k!=self.model.config.pad_token_id:
                tokens.append((self.tokens[k],(frame+count/2)*hop-.10))
            frame+=count
        return tokens


@lru_cache(maxsize=2)
def model(root,language):
    factory, subdir = (Mandarin,'mandarin-syllables') if language=='zh' else (English,'english-phonemes')
    return factory(root/subdir)


def normalize_phones(text, letter=None):
    """Canonical English phone notation, without dropping independent syllables."""
    tokens = re.sub(r'[ʔːˑ1-5]', '', text.casefold()).split()
    joined = ' '.join(tokens).replace('t ʃ', 'tʃ').replace('d ʒ', 'dʒ')
    if letter == 'M':
        tokens = ['e' if phone in {'e', 'ɛ', 'iɛ'} else phone for phone in joined.split()]
        # A final release vowel can be part of the spoken letter name. Preserve a
        # separate vowel before the name or between complete repetitions.
        tokens = [phone for i, phone in enumerate(tokens)
                  if not (i == len(tokens) - 1 and i > 0 and tokens[i-1] == 'm'
                          and phone in {'u', 'ə'})]
        joined = ' '.join(tokens)
    return joined


def letter_pattern(letter):
    pattern = LETTER_PATTERNS[letter].pattern
    pattern = re.sub(r'ː\??', '', pattern)
    return re.compile(pattern)


def letter_name_count(phones, pattern):
    letter = next((key for key, value in LETTER_PATTERNS.items() if value == pattern), None)
    if letter:
        pattern = letter_pattern(letter)
    bounded = r'(?<!\S)(?:' + pattern.pattern + r')(?!\S)'
    # Normalize each instance of the common monophthong variants, without hiding repeats.
    return len(list(re.finditer(bounded, normalize_phones(' '.join(phones), letter))))


def letter_readout(text, letter):
    core = normalize_phones(text, letter)
    if letter_pattern(letter).fullmatch(core):
        return core, 'target'
    if not core:
        return core, 'unlocated'
    if any(letter_pattern(other).fullmatch(normalize_phones(text, other))
           for other in LETTER_PATTERNS if other != letter):
        return core, 'other-letter'
    count = letter_name_count(core.split(), LETTER_PATTERNS[letter])
    if count > 1:
        return core, 'repeat'
    # Extra, separate vowel in a fully formed name is the only intelligible
    # non-letter sequence used as evidence here. Unrelated syllables can be spill.
    vowels = set('aeiouyɑɐɒæɛəɚɜɝɞɪɔœøʌʊʉɨɯɤ')
    if count == 1:
        match = re.search(r'(?<!\S)(?:' + letter_pattern(letter).pattern + r')(?!\S)', core)
        leftovers = (core[:match.start()]+' '+core[match.end():]).split()
        if leftovers and all(set(token) <= vowels for token in leftovers):
            return core, 'extra-syllable'
    return core, 'unlocated'


def compare_letter_windows(observations, letter, *, quiet_ms=0, aligned=True):
    """Only comparable readings can create a blocking pronunciation dispute."""
    if not aligned or len(observations) != 2:
        return 'alignment_pending'
    readings = [letter_readout(row['text'], letter) for row in observations]
    kinds = []
    for row, (core, kind) in zip(observations, readings, strict=True):
        if (row.get('letter_count') or 0) > 1:
            kind = 'repeat'
        if not core and quiet_ms >= 110:
            kind = 'missing'
        row.update(core=core, reading_kind=kind,
                   supports_target=True if kind == 'target' else None if kind == 'unlocated' else False)
        kinds.append(kind)
    if 'unlocated' in kinds:
        return 'alignment_pending'
    if kinds[0] != kinds[1] or (kinds[0] in {'other-letter','extra-syllable','repeat'} and
                                readings[0][0] != readings[1][0]):
        return 'disputed_needs_human'
    if kinds[0] == 'target':
        return 'supports_target'
    return 'possible_repeat' if kinds[0] == 'repeat' else 'possible_mismatch'


def measure(media, start, end, *, language, root, expected=None, accepted_surface=None,
            repeat_window=None, read_pcm=None):
    """Report agreement of independent context windows. An uncertain result stays in review."""
    import numpy as np
    if not 0 <= start < end:
        raise ValueError('目标音节或字母的起止秒数无效。')
    net=model(root,language)
    findings=[]
    ranges=[]
    repetitions=[]
    letter=(expected or '').split(' ',1)[0].upper()
    pattern=LETTER_PATTERNS.get(letter) if language=='en' else None
    extra_start, extra_end = repeat_window or (start, end)
    for padding in (.16,.42):
        left=round(max(0, min(start, extra_start)-padding)*RATE)/RATE
        right=max(end, extra_end)+padding
        ranges.append([left,right])
        if read_pcm is None:
            raw=subprocess.check_output(['ffmpeg','-nostdin','-v','error','-ss',str(left),'-i',str(media),
                '-t',str(right-left),'-map','0:a:0','-ac','1','-ar',str(RATE),'-f','s16le','pipe:1'])
        else:
            raw=read_pcm(left,right)
        if len(raw)/2 < round((end-left)*RATE):
            raise ValueError('所选位置超出音轨。')
        decoded=net.decode(np.frombuffer(raw,dtype='<i2').astype('float32')/32768)
        phones=[token for token,t in decoded if start-.035 <= left+t <= end+.035]
        findings.append(phones)
        if pattern:
            if repeat_window:
                candidates=[token for token,t in decoded if extra_start <= left+t < extra_end]
            else:
                candidates=phones
            repetitions.append(letter_name_count(candidates, pattern))
    status='inspect_phones'
    readings=findings
    matches=[None,None]
    if language=='zh' and expected:
        forms=[phonetic_form(p) for p in expected.split()]
        from pronunciation import classroom_syllables
        observed=[]
        for group in findings:
            seq=[phonetic_form(p) for p in group]
            spans=[seq[i:i+len(forms)] for i in range(len(seq)-len(forms)+1)
                   if [v.rstrip('12345') for v in seq[i:i+len(forms)]]==[v.rstrip('12345') for v in forms]]
            observed.append(spans[0] if len(spans)==1 else [])
        readings=observed if any(observed) else findings
        matches=[(all(classroom_syllables('字'*len(forms),' '.join(forms),' '.join(group))) or
                  (accepted_surface is not None and group==[accepted_surface])) if group else None for group in observed]
        status=('supports_target' if all(matches) else 'possible_mismatch'
                if all(observed) and observed[0]==observed[1] else 'uncertain')
    observations = [
        dict(detector=f'声音窗口 {i+1}', text=' '.join(tokens), window=bounds,
             supports_target=matches[i],
             **({'letter_count':repetitions[i]} if repetitions else {}))
        for i,(tokens,bounds) in enumerate(zip(readings,ranges,strict=True))]
    target_raw = raw[2*round((start-left)*RATE):2*round((end-left)*RATE)]
    gap = acoustic_gap(target_raw)
    if pattern:
        # An empty readout alone indicates poor localization. A long interior
        # silence with audible material on both sides is evidence for a gap.
        status = compare_letter_windows(observations, letter, quiet_ms=gap or 0)
    elif language == 'zh' and expected:
        if not all(observed):
            status = 'alignment_pending'
        elif different_readouts(observations):
            status = 'disputed_needs_human'
        elif not all(matches) and any(matches):
            status = 'tone_needs_listening'
    return dict(windows=findings,observations=observations,expected=expected,interior_quiet_ms=gap,
                status=status, letter_name_counts=repetitions)


def different_readouts(observations):
    """Compare syllable identity, independently of written tones and confidence."""
    if len(observations) != 2:
        return False
    views = [tuple(normalize_phones(row['text']).split()) for row in observations]
    return all(views) and views[0] != views[1]


def phonetic_form(token):
    return token.casefold().replace('ü','v').replace('u:','v').replace('0','5')


@lru_cache(maxsize=2)
def model_signature(root,language):
    folder=root/('english-phonemes' if language=='en' else 'mandarin-syllables')
    files=('config.json','vocab.json') if language=='en' else ('am.mvn','vocab.json','sv.onnx')
    if language=='en':
        files+=tuple(p.name for p in sorted(folder.iterdir()) if p.suffix in ('.bin','.safetensors') or p.name.endswith('.index.json'))
    from speech_context import digest
    from inspect import getsource
    from pronunciation import classroom_syllables
    # Vocabulary additions in other lessons do not change this acoustic model.
    return digest([_digest(Path(__file__)),getsource(classroom_syllables),*[(name,_digest(folder/name)) for name in files]])


def probe_targets(project,report,model_root, *, select=None):
    media=Path(report['file'])
    if report['sha256']!=_digest(media):
        raise ValueError('交付件已更换，先刷新整句清单。')
    with TemporaryFile() as pcm:
        decoded=False

        def read_pcm(left,right):
            nonlocal decoded
            if not decoded:
                subprocess.run(['ffmpeg','-nostdin','-v','error','-xerror','-i',str(media),'-map','0:a:0',
                                '-ac','1','-ar',str(RATE),'-f','s16le','pipe:1'],stdout=pcm,check=True)
                decoded=True
            first,last=round(left*RATE),round(right*RATE)
            pcm.seek(2*first)
            return pcm.read(2*(last-first))

        return _probe_targets(project,report,model_root,media,read_pcm,select)


def _probe_targets(project,report,model_root,media,read_pcm,select):
    results=[]
    review_folder=project/'review-audio'
    for row in report['items']:
        if row['status']=='reviewed' and not select:
            continue
        for target in row['targets']:
            if select and (row['id'],target['id'])!=select:
                continue
            item=dict(cue=row['id'],target=target['id'],text=target['text'],token=row['token'])
            results.append(item)
            if target['kind'] in ('formula','complete'):
                item['status']=('needs_formula_listening' if target['kind']=='formula'
                                else 'needs_full_sentence_listening')
                continue
            window=target.get('window')
            if not window or not all(math.isfinite(t) for t in window) or not 0 <= window[0] < window[1]:
                item.update(status='alignment_pending', reason='empty_alignment', page=row['page'],
                            segment=row['cue'], offset=target['offset'],
                            start=window[0] if window and math.isfinite(window[0]) else row.get('start'))
                continue
            language='en' if target['kind']=='symbol' else 'zh'
            if language=='en' and not target['text'][0].isascii():
                item['status']='listen_in_context'
                continue
            signature=model_signature(model_root,language)
            path=review_folder/f"probe-{row['token']}-{target['id']}.json"
            result=json.loads(path.read_text()) if path.is_file() else {}
            if result.get('model_sha256')!=signature or result.get('evidence_schema')!=3:
                expected=target.get('reading') if target['kind']=='flow' else target['expected']
                result=measure(media,*window,language=language,expected=expected,root=model_root,
                               accepted_surface=target.get('accepted_surface'),repeat_window=target.get('repeat_window'),
                               read_pcm=read_pcm)
                result.update(token=row['token'],target=target['id'],window=target['window'],
                              model_sha256=signature,evidence_schema=3)
                save_report(path,result)
            item.update(status=result['status'],evidence=str(path),observations=result['observations'],
                        model_sha256=signature,
                        expected=result['expected'],page=row['page'],segment=row['cue'],
                        offset=target['offset'],end_offset=target['offset']+len(target['text']),
                        start=window[0],end=window[1])
    if select and not results:
        raise ValueError('请从本版清单选择一个实际出现的位置。')
    results.sort(key=lambda r:r['status'] not in ('disputed_needs_human','possible_repeat','possible_mismatch'))
    return results


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project',type=Path)
    opts=parser.add_mutually_exclusive_group(required=True)
    opts.add_argument('--id',help='final-speech-context.json 中的句号，如 2.3')
    opts.add_argument('--terms',action='store_true',help='检查成片术语清单中的每一次出现')
    opts.add_argument('--pending',action='store_true',help='逐处复测待审整句，有字词定位时核对音节或音素')
    parser.add_argument('--target',help='句内编号，如 symbol@8')
    parser.add_argument('--model-root',type=Path,default=Path(os.environ.get('PHYSICS_NOTEBOOK_PHONEME_MODELS',Path.home()/'.cache/physics-notebook-video')))
    args=parser.parse_args()
    from production_workflow import project_command
    return project_command(args.project, getattr(args,'command','speech_probe'), _run_cli, args, parser)


def _run_cli(args, parser):
    if bool(args.id)!=bool(args.target):
        parser.error('--id 与 --target 配合使用')
    if args.terms or args.pending:
        from classroom_probe import probe_terms
        term_path=args.project/'final-term-flow.json'
        if args.terms or term_path.is_file():
            terms=json.loads(term_path.read_text())
            if not terms.get('file'):
                parser.error('需先生成完整的 final-term-flow.json')
            media=Path(terms['file'])
            if args.pending:
                context=json.loads((args.project/'final-speech-context.json').read_text())
                media=Path(context['file'])
            result=probe_terms(args.project,terms,media,args.model_root)
            save_report(args.project/'final-physics-term-probes.json',result)
            if args.terms:
                print(f"已检查 {result['terms']} 种物理术语、{result['total']} 个位置。")
                return
    report=json.loads((args.project/'final-speech-context.json').read_text())
    output=probe_targets(args.project,report,args.model_root,select=(args.id,args.target) if args.id else None)
    if args.pending:
        path=args.project/'final-speech-probes.json'
        save_report(path,dict(sha256=report['sha256'],screening_schema=3,items=output))
        print(path)
    else:
        print(json.dumps(output,ensure_ascii=False))


if __name__=='__main__':
    main()
