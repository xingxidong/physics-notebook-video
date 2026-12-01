"""Speech adapters. Credentials stay in environment or the lesson's own .env.
Protocols reviewed against edulab at 805fdc5dd6bdf942290a7791924bf0ee08f26632.
Paid services are used only when explicitly selected in the lesson or CLI.
"""
import asyncio,base64,hashlib,json,os,re,shutil,subprocess,urllib.request,urllib.error,uuid,wave
from pathlib import Path
from pronunciation import matched_pronunciations, minimax_dictionary

DEFAULTS={'glm':'chuichui','doubao':'zh_male_youyoujunzi_uranus_bigtts','minimax':'Chinese (Mandarin)_Gentleman','edge':'zh-CN-YunxiNeural','qwen':'teacher-reference','user':''}
KEYS={'glm':'GLM_API_KEY','doubao':'DOUBAO_API_KEY','minimax':'MINIMAX_API_KEY'}
def environment(project):
    values={};p=Path(project)/'.env'
    if p.exists():
        for line in p.read_text().splitlines():
            if '=' in line and not line.lstrip().startswith('#'):
                k,v=line.split('=',1);values[k.strip()]=v.strip().strip('\"\'')
    values.update(os.environ);return values

def http(url,payload,headers=None):
    req=urllib.request.Request(url,data=json.dumps(payload).encode(),headers={'Content-Type':'application/json',**(headers or {})})
    try:
        with urllib.request.urlopen(req,timeout=55) as r:return r.read()
    except urllib.error.HTTPError as e:
        # Never print request headers, credentials or arbitrary server echoes.
        raise RuntimeError(f'Speech request failed: HTTP {e.code}; selected provider was retained.') from None

def parse_doubao(raw):
    audio=[];words=[]
    for line in raw.decode().splitlines():
        if line.startswith('data:'):line=line[5:].strip()
        if not line.strip() or line.strip()=='[DONE]':continue
        d=json.loads(line)
        if d.get('code') not in (None,0,20000000):raise RuntimeError(f'Doubao response code {d.get("code")}')
        if d.get('data'):audio.append(base64.b64decode(d['data']))
        for w in (d.get('sentence') or {}).get('words',[]):words.append({'text':w['word'],'start':w['startTime'],'end':w['endTime']})
    if not audio:raise RuntimeError('Doubao returned no audio')
    return b''.join(audio),words

def parse_minimax(d):
    code=(d.get('base_resp') or {}).get('status_code',0)
    if code:raise RuntimeError(f'MiniMax response code {code}')
    body=d.get('data') or {}
    if not body.get('audio'):raise RuntimeError('MiniMax returned no audio')
    return bytes.fromhex(body['audio']),body.get('subtitle_file')

def _minimax_pitch(value):
    if isinstance(value,(int,float)):pitch=float(value)
    elif isinstance(value,str) and re.fullmatch(r'[+-]?\d+(?:\.\d+)?(?:st)?',value.strip()):pitch=float(value.lower().removesuffix('st'))
    else:return 0
    if not -12<=pitch<=12:raise ValueError('MiniMax pitch must be between -12 and 12 semitones')
    return round(pitch)

def master(project,cfg,source,duration):
    """Apply duration-preserving local mastering and reuse it by content hash."""
    project=Path(project);settings=cfg.get('audio_mastering',True)
    if settings is False:return {'enabled':False,'cache_hit':False,'filter':'none'}
    if settings is True:settings={}
    if not isinstance(settings,dict):raise ValueError('speech.audio_mastering must be true, false or an object')
    target=float(settings.get('target_lufs',-16));peak=float(settings.get('true_peak_db',-1.5));lra=float(settings.get('lra',7));highpass=float(settings.get('highpass_hz',65))
    if not -24<=target<=-12 or not -3<=peak<=-.5 or not 3<=lra<=20 or not 20<=highpass<=160:raise ValueError('audio_mastering values are outside the supported range')
    chain=f'highpass=f={highpass:g},acompressor=threshold=-20dB:ratio=2:attack=20:release=220:makeup=1dB,loudnorm=I={target:g}:TP={peak:g}:LRA={lra:g},apad,atrim=0:{duration:.6f}'
    source=Path(source);signature={'sha256':hashlib.sha256(source.read_bytes()).hexdigest(),'filter':chain,'adapter':1}
    key=hashlib.sha256(json.dumps(signature,sort_keys=True).encode()).hexdigest()[:24];folder=project/'cache/master';folder.mkdir(parents=True,exist_ok=True);cached=folder/(key+'.wav')
    hit=cached.exists()
    if not hit:
        part=folder/(key+'.part.wav')
        subprocess.run(['ffmpeg','-loglevel','error','-y','-i',str(source),'-af',chain,'-ac','1','-ar','24000','-c:a','pcm_s16le',str(part)],check=True)
        part.replace(cached)
    shutil.copy2(cached,source)
    return {'enabled':True,'cache_hit':hit,'filter':chain,'target_lufs':target,'true_peak_db':peak,'lra':lra,'highpass_hz':highpass}

def request_profile(project,cfg,cue=None,env=None):
    """Canonical identity of the actual provider request, independent of text."""
    cue = cue or {}
    backend = cfg.get('backend','glm')
    if backend not in DEFAULTS:
        raise ValueError(f'Unknown speech backend {backend}')
    env = environment(project) if env is None else env
    speed = float(cue.get('speed',cfg.get('speed',1)))
    if not .5 <= speed <= 2:
        raise ValueError('Speech speed must be between 0.5 and 2')
    voice = cfg.get('voice') or env.get(backend.upper()+'_VOICE') or DEFAULTS[backend]
    if backend == 'qwen':
        from qwen_voice import config, model_identity, sha
        chosen = config(project,cfg)
        return dict(backend=backend,engine='qwen-mlx',voice=voice,model=chosen['model'],
                    model_files_sha256=model_identity(chosen['model']), speed=speed,
                    reference_sha256=sha(chosen['reference_audio']),
                    reference_text_sha256=hashlib.sha256(chosen['reference_text'].encode()).hexdigest())
    model = (cfg.get('model') or env.get('MINIMAX_MODEL','speech-2.8-hd')) if backend=='minimax' else cfg.get('model','')
    if backend=='glm':
        model='glm-tts'
    ref = cfg.get('reference_audio')
    clone_path = Path(project)/'voice-clone-report.json'
    clone = json.loads(clone_path.read_text()) if backend=='minimax' and clone_path.is_file() else {}
    registered = clone.get('voice_id')==voice
    if registered and not ref:
        ref = clone.get('source')
    reference_sha = None
    if ref:
        from handout_bundle import digest
        reference_sha = digest(Path(project)/Path(ref).expanduser())
        if registered and clone.get('reference_sha256') and clone['reference_sha256']!=reference_sha:
            raise ValueError('音色锁：克隆参考录音与登记的原始指纹不同。')
    elif cfg.get('voice_kind')=='clone' or registered:
        raise ValueError('音色锁：克隆音色缺少参考录音 SHA-256 凭据。')
    profile=dict(backend=backend, engine=backend,model=model,voice=voice,speed=speed,reference_sha256=reference_sha)
    if backend=='doubao':
        profile['resource_id']=cfg.get('resource_id',env.get('DOUBAO_RESOURCE_ID','seed-tts-2.0'))
    if backend=='minimax':
        profile['host']=env.get('MINIMAX_API_HOST','https://api.minimaxi.com').rstrip('/')
    if backend=='user':
        from trial_review import recording_set
        profile['recording_set_sha256']=recording_set(project)
    return profile


def synth(project,cfg,cue,*,approved=None,trial=False):
    from handout_bundle import digest
    from trial_review import require_target_voice, verify_request
    project=Path(project);env=environment(project);backend=cfg.get('backend','glm')
    if not trial and approved is None:
        approved,_=require_target_voice(project,cfg)
    actual=request_profile(project,cfg,cue,env)
    if not trial:
        verify_request(approved, actual, cue['id'])
    if backend=='qwen':
        from qwen_voice import synth as local_synth
        return local_synth(project,cfg,cue,approved=approved,trial=trial,actual=actual)
    voice=actual['voice']
    speed=actual['speed'];pitch=cue.get('pitch',cfg.get('pitch','+0Hz'));volume=float(cue.get('volume',cfg.get('volume',1.0)))
    if not .1<=volume<=10:raise ValueError('Speech volume must be between 0.1 and 10')
    if backend=='edge' and volume>2:raise ValueError('Edge speech volume must be between 0.1 and 2')
    text=cue.get('tts',cue.get('text',''));audio_path=cue.get('audio')
    provider=cue.get('_card_provider') if backend=='minimax' else None
    if provider:
        text=provider['provider_text']
    model=actual['model']
    signature={**actual,'pitch':pitch,'volume':volume,'tts':text,'adapter':3}
    if cfg.get('_classroom_take'):
        signature['classroom_take']=cfg['_classroom_take']
    signature['emotion']=cue.get('emotion')
    matches = provider['pinyin'] if provider else (matched_pronunciations(text, cfg.get('minimax_pronunciation'), cue.get('minimax_pronunciation'))
               if backend == 'minimax' else {})
    if matches:
        signature['pronunciation_dict'] = minimax_dictionary(matches)
    if backend=='user':
        if not audio_path:raise ValueError(f'Cue {cue["id"]} needs an explicit audio file')
        source=(project/audio_path).resolve();signature['source_sha256']=digest(source)
        if not trial:
            from trial_review import verify_recording
            verify_recording(project,cue,signature['source_sha256'])
    key=hashlib.sha256(json.dumps(signature,sort_keys=True,ensure_ascii=False).encode()).hexdigest()[:24]
    cache=project/'cache/audio';cache.mkdir(parents=True,exist_ok=True);wav=cache/(key+'.wav');meta=cache/(key+'.json')
    if wav.exists() and meta.exists():
        try:
            d=json.loads(meta.read_text())
            if d.get('signature')==signature and d.get('audio_sha256')==digest(wav):
                return {**d,'file':str(wav),'cache_hit':True}
        except (OSError,ValueError):
            pass
    if backend in KEYS and not env.get(KEYS[backend]):
        raise ValueError(f'{KEYS[backend]} is needed for selected backend {backend}. Draft generation remains available.')
    words=[];ext='mp3'
    if backend=='user':
        raw=source.read_bytes();ext=source.suffix.lstrip('.')
        if hashlib.sha256(raw).hexdigest()!=signature['source_sha256']:
            raise ValueError(f"音色锁：{cue['id']} 的录音在导入期间发生变化。")
    elif backend=='edge':
        import edge_tts
        async def run():
            data=[];timings=[]
            edge_pitch=pitch if isinstance(pitch,str) and pitch.endswith('Hz') else '+0Hz'
            talk=edge_tts.Communicate(text,voice,rate=f'{round((speed-1)*100):+d}%',pitch=edge_pitch,volume=f'{round((volume-1)*100):+d}%',boundary='WordBoundary',receive_timeout=40)
            async for m in talk.stream():
                if m['type']=='audio':data.append(m['data'])
                elif m['type']=='WordBoundary':timings.append({'text':m['text'],'start':m['offset']/1e7,'end':(m['offset']+m['duration'])/1e7})
            return b''.join(data),timings
        raw,words=asyncio.run(run())
    elif backend=='glm':
        raw=http('https://open.bigmodel.cn/api/paas/v4/audio/speech',{'model':model,'input':text,'voice':voice,'response_format':'wav','speed':speed},{'Authorization':'Bearer '+env['GLM_API_KEY']});ext='wav'
        if not raw.startswith(b'RIFF'):raise RuntimeError('GLM returned a non-WAV response')
    elif backend=='doubao':
        raw=http('https://openspeech.bytedance.com/api/v3/tts/unidirectional',{'user':{'uid':'physics-notebook-video'},'req_params':{'text':text,'speaker':voice,'audio_params':{'format':'mp3','sample_rate':24000,'speech_rate':round((speed-1)*100),'enable_subtitle':True}}},{'X-Api-Key':env['DOUBAO_API_KEY'],'X-Api-Resource-Id':actual['resource_id'],'X-Api-Request-Id':str(uuid.uuid4())})
        raw,words=parse_doubao(raw)
    elif backend=='minimax':
        host=actual['host']
        if not host.startswith('https://'):raise ValueError('MiniMax endpoint must use HTTPS')
        payload={'model':model,'text':text,'stream':False,'voice_setting':{'voice_id':voice,'speed':speed,'vol':volume,'pitch':_minimax_pitch(pitch)},'audio_setting':{'format':'mp3','sample_rate':32000,'bitrate':128000,'channel':1},'subtitle_enable':True,'subtitle_type':'word','output_format':'hex'}
        if matches:payload['pronunciation_dict']=signature['pronunciation_dict']
        if cue.get('emotion'):payload['voice_setting']['emotion']=cue['emotion']
        raw,url=parse_minimax(json.loads(http(host+'/v1/t2a_v2',payload,{'Authorization':'Bearer '+env['MINIMAX_API_KEY']})))
        if url and url.startswith('https://'):
            try:
                with urllib.request.urlopen(url,timeout=30) as r:subs=json.load(r)
                if isinstance(subs,dict):subs=next((x for x in subs.values() if isinstance(x,list)),[])
                for segment in subs:
                    for w in segment.get('timestamped_words',[segment]):words.append({'text':w.get('word',w.get('text','')),'start':w.get('time_begin',0)/1000,'end':w.get('time_end',0)/1000})
            except (OSError,ValueError):words=[]
        if matches and words:
            def comparable(value):
                return ''.join(c.lower() for c in value if c.isalnum())
            if comparable(''.join(w['text'] for w in words)) != comparable(text):
                # Estimated anchors and captions can use the original wording.
                words=[]
    if not raw:raise RuntimeError('Speech service returned empty audio')
    temp=cache/(key+'.input.'+ext);part=cache/(key+'.part.wav');temp.write_bytes(raw)
    try:
        subprocess.run(['ffmpeg','-loglevel','error','-y','-i',str(temp),'-ac','1','-ar','24000','-c:a','pcm_s16le',str(part)],check=True)
        part.replace(wav)
    finally:temp.unlink(missing_ok=True)
    with wave.open(str(wav)) as w:duration=w.getnframes()/w.getframerate()
    d={'duration':duration,'words':words,'signature':signature,'audio_sha256':digest(wav)}
    from production_workflow import save
    save(meta,d)
    d.update(file=str(wav),cache_hit=False);return d


def split_group(audio, texts):
    """Split one naturally spoken take at cue boundaries.

    Continuous groups are optional.  When the provider returns word timings that
    exactly cover the grouped text, split only at a word boundary.  A provider
    without reliable timings keeps the same take but uses character-weighted
    timing for the board; it never invents word anchors.
    """
    clean=lambda value:''.join(char.lower() for char in value if char.isalnum())
    normalized=[clean(text) for text in texts]
    joined=''.join(normalized)
    words=audio.get('words',[])
    joined_words=''.join(clean(word.get('text','')) for word in words)
    boundaries=[]
    if words and joined and joined_words==joined:
        targets=[];used=0
        for value in normalized[:-1]:
            used+=len(value);targets.append(used)
        consumed=0;word_boundaries=[];valid=True
        for target in targets:
            while consumed < target and len(word_boundaries) < len(words):
                word=words[len(word_boundaries)]
                consumed+=len(clean(word.get('text','')))
                word_boundaries.append(word)
            if consumed != target or not word_boundaries:
                valid=False;break
            boundary=word_boundaries[-1].get('end')
            if not isinstance(boundary,(int,float)):
                valid=False;break
            boundaries.append(float(boundary))
        if not valid:boundaries=[]
    if not boundaries and len(normalized)>1:
        total=max(1,sum(len(value) for value in normalized));used=0
        for value in normalized[:-1]:
            used+=len(value);boundaries.append(audio['duration']*used/total)
        words=[]
    spans=list(zip([0.,*boundaries],[*boundaries,audio['duration']]))
    result=[]
    for start,end,text in zip((a for a,_ in spans),(b for _,b in spans),normalized):
        selected=[]
        if words:
            selected=[{**word,'start':max(0.,word['start']-start),'end':min(end-start,word['end']-start)}
                      for word in words if word['start']>=start-.0001 and word['end']<=end+.0001]
            if ''.join(clean(word['text']) for word in selected)!=text:
                selected=[]
        result.append({'start':start,'end':end,'duration':end-start,'words':selected,
                       'timing':'provider-word' if selected else 'estimated-group'})
    return result
