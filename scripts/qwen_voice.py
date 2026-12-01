"""Local Qwen/MLX adapter. Preserve the teacher reference and actual synthesis input."""
import hashlib
import json
import os
from pathlib import Path
from functools import lru_cache
import re
import subprocess
import tempfile
import wave


def sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda:stream.read(1024*1024),b''):h.update(chunk)
    return h.hexdigest()


def config(project,speech):
    from engine_render import local_config
    from qwen_setup import managed_config, public_reference
    chosen={**managed_config(),**local_config().get('qwen',{}),**speech.get('qwen',{})}
    if not chosen.get('reference_audio') and not chosen.get('reference_text'):
        chosen.update(public_reference())
    for name in ('python','model','reference_audio'):
        value=chosen.get(name)
        if not isinstance(value,str) or not value:
            raise ValueError('本地 Qwen 配置缺少 '+name+'。可用 platform_install.py local-voice 安装，或设置 runtime-local.json 的 qwen。')
        path=Path(value).expanduser()
        if not path.is_absolute():path=project/path
        if not path.exists():raise ValueError('本地 Qwen 找不到 '+name+'，请恢复本机文件。')
        chosen[name]=str(path.absolute() if name=='python' else path.resolve())
    if not chosen.get('reference_text','').strip():
        raise ValueError('Qwen 音色参考需要与录音逐字一致的 reference_text。')
    if not Path(chosen['model']).is_dir() or not list(Path(chosen['model']).glob('*.safetensors')):
        raise ValueError('Qwen model 须为已下载的 MLX 模型目录；本地制课不会自动下载或切换模型。')
    return chosen


def model_identity(model):
    root=Path(model)
    paths=sorted(p for p in root.rglob('*') if p.is_file() and p.suffix in ('.json','.safetensors','.model'))
    stamps=[]
    for p in paths:
        stat=p.stat()
        stamps.append((p.relative_to(root).as_posix(),stat.st_ino,stat.st_size,stat.st_mtime_ns,stat.st_ctime_ns))
    return _model_identity(str(root),tuple(stamps))


@lru_cache(maxsize=8)
def _model_identity(model,stamps):
    return hashlib.sha256(json.dumps([(row[0],sha(Path(model)/row[0])) for row in stamps]).encode()).hexdigest()


def synth(project,speech,cue,*,approved=None,trial=False,actual=None):
    from trial_review import require_target_voice,verify_request,voice_profile
    from voice import request_profile
    speech={**speech,'backend':'qwen'}
    if not trial and approved is None:
        approved,_=require_target_voice(project,speech)
    actual=actual or request_profile(project,speech,cue)
    if not trial:
        verify_request(approved,actual,cue['id'])
    if actual['speed']!=1:
        raise ValueError('本地 Qwen 使用原速。请把 speed 设为 1，用讲稿和句群安排节奏。')
    chosen=config(project,speech)
    worker=Path(__file__).with_name('qwen_worker.py')
    env={**os.environ,'HF_HUB_OFFLINE':'1','TRANSFORMERS_OFFLINE':'1'}
    description=subprocess.run([chosen['python'],str(worker),'--describe'],capture_output=True,text=True,env=env,timeout=30)
    if description.returncode:
        raise ValueError('所选本地 Python 缺少可用的 mlx-audio；请检查 Qwen 运行环境。')
    runtime=json.loads(description.stdout)
    model=Path(chosen['model'])
    model_files={p.name:{'size':p.stat().st_size,'mtime_ns':p.stat().st_mtime_ns,
                        **({'sha256':sha(p)} if p.suffix=='.json' else {})}
                 for p in model.iterdir() if p.suffix in ('.json','.safetensors')}
    text=cue.get('_qwen_input',cue.get('tts',cue.get('text','')))
    literal_by_text=chosen.get('literal_letters_by_text',{})
    if not isinstance(literal_by_text,dict):
        raise ValueError('原样字母提示需按完整语段填写。')
    literal=literal_by_text.get(cue.get('tts',''),[])
    if not isinstance(literal,list):
        raise ValueError('每个语段的原样字母提示需填字母列表。')
    if literal:
        from pronunciation import ENGLISH_NAMES
        for letter in literal:
            if not isinstance(letter,str) or letter not in ENGLISH_NAMES:
                raise ValueError('原样字母提示需使用大写英文字母。')
            name=re.escape(ENGLISH_NAMES[letter])
            text,count=re.subn(r'(?<![A-Za-z])'+name+r'(?![A-Za-z])',letter,text,flags=re.IGNORECASE)
            if not count:
                raise ValueError('当前语段找不到需要原样送入的字母：'+letter)
        chosen['letter_style']='literal'
    take=speech.get('_classroom_take')
    if take:
        previous_seed=chosen.get('seed',281762)
        material=f'{previous_seed}:{take}'.encode()
        chosen['seed']=int.from_bytes(hashlib.sha256(material).digest()[:4],'big')
    signature={**actual,'adapter':2,'runtime':runtime,'python':chosen['python'],
               'worker_sha256':sha(worker),'model':chosen['model'],'model_files':model_files,
               'reference_sha256':sha(chosen['reference_audio']),'reference_text':chosen['reference_text'],
               'tts':text,'source_text':cue.get('tts',''),'rate_multiplier':1,
               'seed':chosen.get('seed',281762),'temperature':chosen.get('temperature',.53),
               'letter_style':chosen.get('letter_style','names')}
    if take:
        signature['classroom_take']=take
    verify_request(actual,voice_profile(signature),cue['id'])
    key=hashlib.sha256(json.dumps(signature,sort_keys=True,ensure_ascii=False).encode()).hexdigest()[:24]
    cache=project/'cache/audio';cache.mkdir(parents=True,exist_ok=True)
    wav=cache/(key+'.wav');meta=cache/(key+'.json')
    if wav.is_file() and meta.is_file():
        try:
            old=json.loads(meta.read_text())
            if old.get('signature')==signature and old.get('audio_sha256')==sha(wav):
                return {**old,'file':str(wav),'cache_hit':True}
        except (ValueError,OSError):
            pass
    with tempfile.TemporaryDirectory(dir=cache) as folder:
        folder=Path(folder)
        request={**chosen,'text':text,'source_text':cue.get('tts',''),'output':str(folder/'audio.wav'),
                 'metadata':str(folder/'audio.json')}
        path=folder/'request.json';path.write_text(json.dumps(request,ensure_ascii=False))
        completed=subprocess.run([chosen['python'],str(worker),'--request',str(path)],env=env,
                                  capture_output=True,text=True,timeout=chosen.get('timeout',600))
        if completed.returncode:
            raise ValueError('Qwen 本地合成未完成；未切换音色或调用云端接口。'+completed.stderr[-1200:])
        observed=request_profile(project,speech,cue)
        verify_request(actual,observed,cue['id'])
        source=folder/'audio.wav'
        with wave.open(str(source),'rb') as audio:
            if (audio.getnchannels(),audio.getsampwidth(),audio.getframerate())!=(1,2,24000):
                raise ValueError('Qwen 输出应为原速 24 kHz 单声道 PCM16。')
            duration=audio.getnframes()/24000
        if duration<=.15:raise ValueError('Qwen 输出缺少有效课堂语音。')
        measured=json.loads((folder/'audio.json').read_text())
        data={'duration':duration,'words':[],'alignment_status':'needs_alignment_or_sentence_review',
              'signature':signature,'synthesis':measured,'audio_sha256':sha(source)}
        source.replace(wav)
        temp=folder/'meta.json';temp.write_text(json.dumps(data,ensure_ascii=False));temp.replace(meta)
    return {**data,'file':str(wav),'cache_hit':False}
