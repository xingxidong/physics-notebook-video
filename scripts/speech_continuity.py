"""Locate continuity problems in the audio actually embedded in a delivered video."""
import argparse
from array import array
from bisect import bisect_left, bisect_right
import json
import math
import statistics
import sys
from tempfile import TemporaryFile
from pathlib import Path
import re
import subprocess

from pronunciation import spoken_symbols, term_pattern
from terminology_review import BUILTIN_TERMS, _word_windows
from voice_quality import TEACHING_PAUSES

PUNCTUATION = '，、,。！？!?；;：:'
SENTENCE_END = '。！？!?'
PROTECTED = {'下标', '乘以', '除以', '正弦', '余弦', '的平方', '的平方根', '的绝对值', '之差', '的和', '相减', '分子', '分母', '宽高比'}
SUBTITLE_TIME = re.compile(r'(\d+):(\d+):(\d+)[,.](\d+)')
BLOCKING_KINDS = {'tight-join', 'join-transient', 'level-jump'}
FRAME = .005
QUIET = 32768 * 10**(-43/20)
PHRASE_END = re.compile(r'[^。！？!?]+[。！？!?]*')


def waveform(video):
    """Read one MP4 audio stream into short fixed-width energy and peak windows."""
    from revision_ledger import RATE, pcm_command
    block = round(RATE*FRAME)
    levels, peaks, jumps = [], [], []
    last = 0
    with TemporaryFile() as pcm:
        subprocess.run(pcm_command(video)+['-f','s16le','-'], stdout=pcm, check=True)
        duration = pcm.tell()/(2*RATE)
        if duration <= 0:
            raise ValueError('成片音轨为空。')
        pcm.seek(0)
        while raw := pcm.read(2*block):
            samples = array('h')
            samples.frombytes(raw)
            if sys.byteorder != 'little':
                samples.byteswap()
            levels.append(math.sqrt(sum(x*x for x in samples)/len(samples)))
            peaks.append(max(map(abs, samples)))
            jumps.append(max(abs(samples[0]-last),
                             max((abs(y-x) for x,y in zip(samples, samples[1:])), default=0)))
            last = samples[-1]
    return {'levels':levels, 'peaks':peaks, 'jumps':jumps, 'duration':duration}


def quiet_spans(signal):
    begin = None
    spans = []
    levels = signal['levels']
    for index, level in enumerate([*levels, QUIET]):
        if level < QUIET:
            if begin is None:
                begin = index
        elif begin is not None:
            spans.append((begin*FRAME, min(index*FRAME, signal['duration'])))
            begin = None
    return spans


def sentence_ranges(cue, text, start, end):
    """Map complete sentences to actual word boundaries, or retain the full cue."""
    ranges = [{'offset':m.start(), 'end_offset':m.end(), 'text':m[0].strip()}
              for m in PHRASE_END.finditer(text) if any(c.isalnum() for c in m[0])]
    windows = _word_windows(cue,text)
    if len(ranges) <= 1 or not windows:
        return [{'offset':0,'end_offset':len(text),'text':text,'start':start,'end':end,
                 'complete':bool(ranges) and text.rstrip().endswith(tuple(SENTENCE_END))}]
    output = []
    for spec in ranges:
        first, last = (sum(c.isalnum() for c in text[:spec[key]]) for key in ('offset','end_offset'))
        a, b = start+windows[first][0], start+windows[last-1][1]
        if b <= a or (output and a < output[-1]['end']-.025):
            return [{'offset':0,'end_offset':len(text),'text':text,'start':start,'end':end,
                     'complete':text.rstrip().endswith(tuple(SENTENCE_END))}]
        output.append({**spec, 'start':a, 'end':b, 'complete':spec['text'].endswith(tuple(SENTENCE_END))})
    output[0]['start'], output[-1]['end'] = start, end
    return output


def _ticks(values, lo, hi):
    return range(max(0,round(lo/FRAME)), min(len(values),round(hi/FRAME)))


def _activity(signal, lo, hi):
    levels = signal['levels']
    return [i for i in _ticks(levels,lo,hi) if levels[i] >= QUIET]


def _transients(signal):
    levels, peaks, jumps = (signal[key] for key in ('levels','peaks','jumps'))
    # A sharp edge inside a short burst, compared to the neighbouring waveform.
    candidates = []
    for i, jump in enumerate(jumps):
        if jump < 4900 or peaks[i] < 5100:
            continue
        before = levels[max(0,i-10):max(0,i-3)]
        after = levels[i+4:i+11]
        if not before or not after:
            continue
        surrounding = max(QUIET, statistics.median(before), statistics.median(after))
        if peaks[i] < 5*surrounding or jump < 3*max(900, surrounding):
            continue
        if sum(level > 2.5*surrounding for level in levels[i-2:i+4]) > 4:
            continue
        if candidates and i-candidates[-1][0] <= 5:
            if jump > jumps[candidates[-1][0]]:
                candidates[-1] = (i, jump/32768)
        else:
            candidates.append((i, jump/32768))
    return [(i*FRAME, amplitude) for i, amplitude in candidates]


def effective_speech_dbfs(signal, start, end):
    frames = signal['levels'][max(0, round(start/FRAME)):round(end/FRAME)]
    active = [level for level in frames if level >= QUIET]
    if len(active) < 16:
        return None
    peak_reference = sorted(active)[int(.9 * (len(active)-1))]
    threshold = max(QUIET, peak_reference * 10**(-18/20))
    # A single pulse should not be counted as speech.
    voiced = [level for i, level in enumerate(frames[1:-1], 1)
              if level >= threshold and max(frames[i-1],frames[i+1]) >= threshold]
    if len(voiced) < 16:
        return None
    return 10*math.log10(sum(level**2 for level in voiced)/(len(voiced)*32768**2))


def classified(kind, **facts):
    blocker, score = False, 0
    if kind == 'tight-join':
        blocker = facts['quiet_seconds'] < .05
        score = 1 + (.05 - facts['quiet_seconds'])/.05
    elif kind == 'join-transient':
        blocker = facts['peak_step'] > .35
        score = facts['peak_step']/.35
    elif kind == 'level-jump':
        blocker = abs(facts['change_db']) > 10
        score = abs(facts['change_db'])/10
    return dict(severity='blocker' if blocker else 'advisory', severity_score=round(score,4),
                automatic_revision=blocker)


def join_candidates(sentences, signal, transients):
    transients_used = set()
    candidates = []
    transient_times = [time for time,_ in transients]
    speech = [effective_speech_dbfs(signal, row['start'], row['end']) for row in sentences]
    for i, (left, right) in enumerate(zip(sentences, sentences[1:])):
        b,c = left['end'], right['start']
        if c-b > 2 or b-c > .08:
            continue
        before = _activity(signal,max(left['start'],b-.45),b)
        after = _activity(signal,c,min(right['end'],c+.45))
        a,z = ((before[-1]+1)*FRAME, after[0]*FRAME) if before and after else (b,c)
        quiet = round(max(0,z-a),3)
        evidence = {}
        deliberate = left['intentional'] or right['intentional']
        if before and after and left['complete'] and not deliberate and quiet <= .15:
            evidence['tight-join'] = {'quiet_seconds':quiet}
        if before and after and not (left['complete'] or deliberate) and quiet >= .74:
            evidence['long-join'] = {'quiet_seconds':quiet}
        near = slice(bisect_left(transient_times,min(b,c)-.100000001),
                     bisect_right(transient_times,max(b,c)+.100000001))
        at_seam = [(time, amplitude) for time, amplitude in transients[near]
                   if min(abs(time-b),abs(time-c)) <= .100000001]
        if at_seam:
            time, amplitude = max(at_seam,key=lambda pair:pair[1])
            evidence['join-transient'] = {'peak_step':amplitude, 'time':round(time,3)}
            transients_used.update(time for time,_ in at_seam)
        l,r = speech[i:i+2]
        if l is not None and r is not None and abs(r-l) >= 6:
            evidence['level-jump'] = {'change_db':r-l, 'left_dbfs':round(l,2), 'right_dbfs':round(r,2),
                                      'method':'speech-gated-rms'}
        anchors = [dict(segment_id=side['segment_id'],offset=side['offset'],end_offset=side['end_offset'])
                   for side in (left,right)]
        for kind, measured in evidence.items():
            display = {k:round(v,3 if k!='change_db' else 2) if isinstance(v,float) else v
                       for k,v in measured.items()}
            candidates.append(dict(kind=kind,page=right['page'],cue=right['cue'],previous=left['cue'],
                start=display.get('time',round((a+z)/2,3)),end=round(max(a,z),3),
                text=left['text']+'｜'+right['text'],anchors=anchors,
                clip_range=[left['start'],right['end']],evidence=display,
                **classified(kind,**measured),**{k:v for k,v in display.items() if k!='time'}))
    return candidates, transients_used


def subtitle_timeline(video):
    output = subprocess.check_output(['ffmpeg','-nostdin','-v','error','-i',str(video),
        '-map','0:s:0','-f','srt','pipe:1'], text=True)
    def seconds(match):
        h, m, s, fraction = match.groups()
        return int(h)*3600 + int(m)*60 + int(s) + float('0.' + fraction)
    cues = []
    for block in re.split(r'\r?\n\s*\r?\n', output.strip()):
        lines = block.splitlines()
        if len(lines) < 3:
            continue
        times = list(SUBTITLE_TIME.finditer(lines[1]))
        if len(times) != 2:
            continue
        cues.append(dict(id=lines[0], start=seconds(times[0]), end=seconds(times[1]), tts=''.join(lines[2:])))
    return {'pages':[{'id':'captions','start':0,'cues':cues}]}


def inspect(video, timeline=None):
    video = Path(video).resolve()
    if timeline is None:
        timeline = subtitle_timeline(video)
    from handout_bundle import digest
    media_sha = digest(video)
    signal = waveform(video)
    spans = [(a,b) for a,b in quiet_spans(signal) if b-a >= .075]
    offsets = [a for a,_ in spans]
    terms = term_pattern(BUILTIN_TERMS | PROTECTED)
    candidates = []
    cues = []
    sentences = []
    aligned_cues = 0
    for page in timeline['pages']:
        origin = page.get('start', 0)
        for cue in page.get('cues', []):
            line = cue.get('tts') or cue.get('text') or cue.get('say')
            if not line or cue['end'] <= cue['start']:
                continue
            a, b = origin+cue['start'], origin+cue['end']
            pid = page.get('id','page')
            cues.append((a, b, line, pid, cue))
            sentences.extend(dict(row,page=pid,cue=cue['id'],segment_id=f"{pid}/{cue['id']}",
                                  intentional=cue.get('pause_reason') in TEACHING_PAUSES)
                             for row in sentence_ranges(cue,line,a,b))
            windows = _word_windows(cue, line)
            if not windows:
                if not any(p in line.rstrip('。！？!?') for p in PUNCTUATION):
                    for x,y in spans[max(0,bisect_right(offsets,a)-1):bisect_right(offsets,b)]:
                        if y-x > .6 and a+.10 < x < y < b-.10:
                            candidates.append(dict(kind='in-sentence-pause',page=pid,cue=cue['id'],
                                start=x,end=y,quiet_seconds=round(y-x,3),text=line,precision='segment'))
                continue
            masks = [*terms.finditer(line), *spoken_symbols(line)]
            chars = [(i,c) for i,c in enumerate(line) if c.isalnum()]
            aligned_cues += 1
            for i, ((li,lc),(ri,rc)) in enumerate(zip(chars,chars[1:])):
                if any(p in line[li+1:ri] for p in PUNCTUATION):
                    continue
                left = origin+cue['start']+windows[i][1]
                right = origin+cue['start']+windows[i+1][0]
                if right-left < .13:
                    continue
                protected = next((m.group() for m in masks if m.start()<=li<ri<m.end()),None)
                if protected is None and (lc in '的乘除减加负正是等为' or rc in '和差积商'):
                    protected = lc + rc
                for x,y in spans[max(0,bisect_right(offsets,left)-1):bisect_right(offsets,right)]:
                    if y-x < (.24 if protected else .52) or min(y,right+.04)-max(x,left-.04) < (y-x)*.65:
                        continue
                    kind = 'in-sentence-pause' if y-x > .6 else 'split-phrase'
                    candidates.append(dict(kind=kind,page=pid,cue=cue['id'],
                        start=x,end=y,quiet_seconds=round(y-x,3),phrase=protected or lc+rc,
                        text=line,cut_offset=ri))
    sentences.sort(key=lambda row:row['start'])
    transients = _transients(signal)
    joins, used = join_candidates(sentences,signal,transients)
    candidates.extend(joins)
    starts = [row['start'] for row in sentences]
    for time, amplitude in transients:
        index = bisect_right(starts,time)-1
        if time in used or index < 0 or time > sentences[index]['end']:
            continue
        row = sentences[index]
        candidates.append(dict(kind='click',page=row['page'],cue=row['cue'],start=round(time,3),
                               end=round(time,3),peak_step=round(amplitude,3),text=row['text']))
    if digest(video) != media_sha:
        raise ValueError('声音初筛期间 MP4 已更换。')
    for row in candidates:
        if 'severity' not in row:
            row.update(classified(row['kind']))
    candidates.sort(key=lambda row:row['start'])
    return dict(file=str(video),sha256=media_sha,screening_schema=2,spoken_cues=len(cues),
                aligned_cues=aligned_cues, quiet_spans=len(spans), candidates=candidates)


def _gain(clip,db,*,fade=False):
    if not db and not fade:
        return bytes(clip)
    import sys
    pcm=array('h',clip)
    if sys.byteorder!='little':
        pcm.byteswap()
    multiplier=10**(db/20)
    edge=min(72,len(pcm)//2) if fade else 0
    for i,value in enumerate(pcm):
        ramp=min(1,i/edge,(len(pcm)-1-i)/edge) if edge and (i<edge or len(pcm)-1-i<edge) else 1
        pcm[i]=round(value*multiplier*ramp)
    if sys.byteorder!='little':
        pcm.byteswap()
    return pcm.tobytes()


def pace_pcm(clip, factor, rate=24000):
    """Adjust delivery after TTS at the pinned provider speed, preserving pitch."""
    if factor==1:
        return clip
    if isinstance(factor,bool) or not isinstance(factor,(int,float)) or not .90<=factor<=1.10:
        raise ValueError('教学预设的局部语速须为 0.90–1.10。')
    result=subprocess.run(['ffmpeg','-nostdin','-v','error','-f','s16le','-ar',str(rate),'-ac','1',
                           '-i','pipe:0','-af',f'atempo={factor:.4f}','-f','s16le','pipe:1'],
                          input=clip,capture_output=True,check=True,timeout=30).stdout
    if not result or len(result)%2:
        raise ValueError('局部节奏处理没有生成有效 PCM。请重新试听这段完整语音。')
    return result


def normalize_take(clip,settings=None):
    """Apply one true-peak-limited gain to a complete take, at the original rate."""
    settings=settings if isinstance(settings,dict) else {}
    target=float(settings.get('target_lufs',-16))
    peak=float(settings.get('true_peak_db',-1.5))
    if not -24<=target<=-12 or not -3<=peak<=-.5:
        raise ValueError('语段响度目标或真峰值上限超出可用范围。')
    # R128 requires 400 ms. Repeat a short take for metering only.
    if not clip:
        raise ValueError('语段没有可测量的录音。')
    probe=clip*max(1,math.ceil(24000/len(clip)))
    return _normalize_measured(clip,target,peak,probe)


def _normalize_measured(clip,target,peak,probe):
    cmd=['ffmpeg','-nostdin','-hide_banner','-f','s16le','-ar','24000','-ac','1','-i','pipe:0',
         '-af',f'loudnorm=I={target:g}:TP={peak:g}:print_format=json','-f','null','-']
    run=subprocess.run(cmd,input=probe,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,check=True)
    output=run.stderr.decode(errors='replace')
    details=json.loads(output[output.rindex('{'):output.rindex('}')+1])
    loudness,true_peak=map(float,(details['input_i'],details['input_tp']))
    if not math.isfinite(loudness) or not math.isfinite(true_peak) or loudness<=-69:
        raise ValueError('语段没有足够的有效讲话，需复录。')
    # Keep a little headroom for decoded AAC; preserve all within-take dynamics.
    gain=min(target-loudness,peak-true_peak-.12,30.)
    improved=_gain(clip,gain,fade=True)
    return improved, dict(input_lufs=loudness,target_lufs=target,gain_db=round(gain,3),
                          projected_lufs=round(loudness+gain,3),true_peak_db=round(true_peak+gain,3))


def breath_samples(previous,current,already,*,linked=False,rate=24000):
    """Return added silent samples and measured context, without touching words."""
    from audio_edges import speech_edges
    if linked:
        return 0, None
    # Longer pauses already meet the threshold, regardless of audio padding.
    if already>=round(.08*rate):
        return 0, None
    a,b=speech_edges(previous,rate),speech_edges(current,rate)
    if not a or not b:
        return 0, None
    quiet=a[1]+already/rate+b[0]
    if quiet>=.08-1e-9:
        return 0, None
    duration=max(.12,min(.16,.15-quiet))
    added=round(rate*duration)
    return added, dict(before_ms=round(1000*quiet,2),added_ms=round(1000*added/rate,2),
                       after_ms=round(1000*(quiet+added/rate),2))


def take_ranges(timeline):
    """Collect adjacent spans by actual take, even across page boundaries."""
    ranges=[]
    for page in timeline['pages']:
        for cue in page['cues']:
            start=page['start']+cue['start']
            end=page['start']+cue['end']
            key=cue['audio_take']
            line=cue.get('spoken_tts',cue['tts'])
            pieces=sentence_ranges(cue,line,start,end)
            if ranges and ranges[-1]['id']==key:
                item=ranges[-1]
                item['end']=end
                item['last']=pieces[-1]
            else:
                ranges.append(dict(id=key,start=start,end=end,first=pieces[0],last=pieces[-1]))
    return ranges


def take_boundary_levels(pcm,takes):
    from audio_edges import speech_levels
    rates={}
    view=memoryview(pcm)
    for item in takes:
        by_edge=[]
        for edge in ('first','last'):
            row=item[edge]
            left,right=(round(row[k]*24000)*2 for k in ('start','end'))
            levels=speech_levels(view[left:right])
            by_edge.append(effective_speech_dbfs({'levels':levels},0,len(levels)*FRAME))
        rates[item['id']]=by_edge
    return rates


def check_take_levels(pcm,timeline,measurements,*,adjust=False):
    """Compare actual tail/head sentences; leave the middle of a take intact."""
    takes=take_ranges(timeline)
    levels=take_boundary_levels(pcm,takes)
    by_take={row['id']:row for row in measurements}
    gains={row['id']:0. for row in takes}
    seams=[]
    for prior,current in zip(takes,takes[1:]):
        left,right=prior['id'],current['id']
        a,b=levels[left][1],levels[right][0]
        if a is not None and b is not None:
            seams.append((left,right,'speech_rms_delta_db',b-a))
        initial=[by_take.get(key,{}) for key in (left,right)]
        if all('projected_lufs' in row for row in initial):
            a,b=(row['projected_lufs']+row.get('boundary_gain_db',0) for row in initial)
            seams.append((left,right,'take_lufs_delta',b-a))
    if adjust:
        # Damp the louder take, with bounded gain to the quieter take only if
        # its measured true peak has room. Give the final check 1 dB headroom.
        for _ in range(80):
            changed=False
            for left,right,metric,delta in seams:
                residual=delta+gains[right]-gains[left]
                if abs(residual)<=9.0:
                    continue
                quiet,loud=(left,right) if residual>0 else (right,left)
                need=abs(residual)-9
                room=min(3.,by_take[quiet]['peak_limit_db']-by_take[quiet]['true_peak_db'])
                increase=min(need*.45,max(0,room-gains[quiet]))
                decrease=min(need-increase,max(0.,8.+gains[loud]))
                if increase or decrease:
                    changed=True
                    gains[quiet]+=increase
                    gains[loud]-=decrease
            if not changed:
                break
        for item in takes:
            key=item['id']
            db=round(gains[key],4)
            if db:
                left,right=(round(item[k]*24000)*2 for k in ('start','end'))
                pcm[left:right]=_gain(pcm[left:right],db)
            by_take[key]['boundary_gain_db']=db
        return check_take_levels(pcm,timeline,measurements)
    for left,right,metric,delta in seams:
        if abs(delta)>10:
            raise ValueError(f'前置音频检查：{left} → {right} 的有效讲话响度仍相差 {abs(delta):.2f} dB，请整段复录。')
    return [dict(left=left,right=right,metric=metric,delta_db=round(delta,3))
            for left,right,metric,delta in seams]


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('video',type=Path)
    parser.add_argument('--timeline',type=Path)
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    from production_workflow import project_command
    return project_command((args.timeline or args.video).resolve().parent, getattr(args,'command','speech_continuity'), _run_cli, args)


def _run_cli(args):
    timeline=json.loads(args.timeline.read_text()) if args.timeline else None
    report=json.dumps(inspect(args.video,timeline),ensure_ascii=False,indent=2)
    if args.output:
        args.output.write_text(report+'\n',encoding='utf-8')
    else:
        print(report)


if __name__=='__main__':
    main()
