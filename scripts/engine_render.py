"""Shared independently rendered video units and stream-copy assembly."""
from copy import deepcopy
from fractions import Fraction
import hashlib,importlib.metadata,json,math,os,shutil,subprocess,sys,tempfile,wave
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
ENGINES=('notebook','motion-canvas','manim')

def local_config(skill_root=ROOT):
    path=Path(skill_root)/'runtime-local.json'
    return json.loads(path.read_text()) if path.exists() else {}

def save_local_config(changes,skill_root=ROOT):
    skill_root=Path(skill_root)
    config={**local_config(skill_root),**changes}
    with tempfile.NamedTemporaryFile('w',dir=skill_root,encoding='utf-8',delete=False) as stream:
        json.dump(config,stream,ensure_ascii=False,indent=2)
        stream.write('\n')
    Path(stream.name).replace(skill_root/'runtime-local.json')

def manim_python():
    return os.environ.get('PHYSICS_MANIM_PYTHON') or local_config().get('manim_python') or sys.executable

def runtime_path(value=None):
    raw=value or os.environ.get('PHYSICS_ANIMATION_RUNTIME') or local_config().get('motion_canvas_runtime')
    return Path(raw).expanduser().resolve() if raw else None

def versions(engine,runtime=None):
    if engine=='manim':
        python=manim_python()
        if os.path.abspath(python)!=os.path.abspath(sys.executable):
            r=subprocess.run([python,'-c','import manim;print(manim.__version__)'],capture_output=True,text=True)
            if r.returncode:raise RuntimeError('Configured Manim Python is unavailable; rerun platform_install.py animation-engines')
            return {'manim':r.stdout.strip()}
        try:return {'manim':importlib.metadata.version('manim')}
        except importlib.metadata.PackageNotFoundError:raise RuntimeError('Install Manim into this Python environment: python -m pip install manim==0.22.1') from None
    root=runtime_path(runtime)
    if root is None:raise ValueError('Motion Canvas needs --runtime PATH or PHYSICS_ANIMATION_RUNTIME; see references/renderers.md')
    out={}
    for name in ('@motion-canvas/core','@motion-canvas/2d','@motion-canvas/vite-plugin','vite','playwright-core'):
        p=root/'node_modules'/name/'package.json'
        if not p.exists():raise RuntimeError(f'Missing {name} in {root}; run platform_install.py animation-engines')
        out[name]=json.loads(p.read_text())['version']
    return out

def native_scene(page,project,engine):
    spec=(page.get('native_scenes') or {}).get(engine)
    if not spec:return None
    source=(project/spec['source']).resolve()
    if not source.is_relative_to(project) or not source.is_file():raise ValueError('Native scene source must be a file inside the course project')
    dependencies={}
    for name in spec.get('dependencies',[]):
        p=(project/name).resolve()
        if not p.is_relative_to(project) or not p.is_file():raise ValueError('Native scene dependencies must be files inside the course project')
        dependencies[name]=hashlib.sha256(p.read_bytes()).hexdigest()
    return {**spec,'source':str(source),'source_sha256':hashlib.sha256(source.read_bytes()).hexdigest(),'dependency_sha256':dependencies}

CACHE = 'segment_cache_manifest.json'
SCHEMA = 1
TRACK_SCALE = 24000


def clock(x):
    return round(float(x),9) or 0.0


def local_point(x,origin):
    return clock(x-origin)


def local_span(row,origin,fields=('start','end')):
    return {**row,**{k:local_point(row[k],origin) for k in fields}}


def frame_grid_padding(page,cue,audio,previous,samples,fps):
    """Align an independent next take in silence, preserving its frame phase."""
    if (page.get('native_scenes') or cue.get('join_with_previous') or not previous
            or previous.get('page')!=page['id'] or previous['take']==audio['audio_take']):
        return 0
    frame_samples=TRACK_SCALE//fps
    return (-samples)%frame_samples


def cut_intervals(page):
    """Keep any motion or writing that crosses a candidate cut in one unit."""
    spans=[(e['start'],e['end']) for e in page['strokes']]
    if page.get('camera')!='static':
        spans.extend((e['start']-e['transition'],e['end']+e['transition']) for e in page.get('focus',()))
    spans.extend((e['start'],e['end']) for e in page.get('scene_tracks',{}).get('events',()))
    model=page.get('demonstration')
    if model:
        spans.extend((e['start'],e['stop']) for e in (model.get('segments') or [model]))
    return spans


def local_demonstration(model,start,end):
    out={k:v for k,v in model.items() if k not in ('start','stop','vector_start','segments')}
    duration=clock(end-start)
    if model.get('segments'):
        from pursuit import progress
        state=clock(progress(model,start))
        out['segments']=[dict(start=-2.,stop=-1.,**{'from':state,'to':state})]
        out['segments'].extend(local_span(e,start,('start','stop')) for e in model['segments']
                               if e['start']<end and e['stop']>start)
        out.update(start=out['segments'][0]['start'],stop=out['segments'][-1]['stop'])
    elif model['stop']<=start:
        out.update(start=-2.,stop=-1.)
    elif model['start']>=end:
        out.update(start=duration+1.,stop=duration+2.)
    else:
        out.update(start=local_point(model['start'],start),stop=local_point(model['stop'],start))
    vector=model.get('vector_start',0)
    out['vector_start']=0. if vector<=start else duration+1. if vector>=end else local_point(vector,start)
    return out


def local_page(page,first,last,fps,*,opaque=False):
    start,end=first/fps,last/fps
    duration=(last-first)/fps
    out={k:v for k,v in page.items() if k not in
         ('start','end','duration','frames','cues','strokes','audio_sha256','focus','scene_tracks','demonstration','board_clears')}
    out.update(start=0.,end=duration,duration=duration,frames=last-first)
    out['cues']=[]
    for cue in page['cues']:
        if cue['start']>=end-1e-8 or cue['end']<=start+1e-8:
            continue
        locally=local_span({k:v for k,v in cue.items() if k not in
                            ('revision_take','voice_lock_sha256','frame_grid_padding')},start)
        locally['pause_before']=clock(min(cue.get('pause_before',0),max(0,locally['start'])))
        locally['pause']=clock(min(cue.get('pause',0),max(0,duration-locally['end'])))
        out['cues'].append(locally)
    if opaque:
        # Native scenes read the entire page payload. Keep its local schedule
        # and scene initial state exactly as authored.
        out.update({k:page[k] for k in ('strokes','focus','scene_tracks','demonstration','board_clears') if k in page})
        return out
    strokes=[]
    for stroke in page['strokes']:
        if stroke.get('visible_until',float('inf'))<=start+1e-8:
            continue
        local=dict(stroke)
        for field in ('visible_until','follow_from'):
            if field in local:
                local[field]=local_point(local[field],start)
        if stroke['end']<=start+1e-8:
            strokes.append({**local,'start':-1/fps,'end':0.})
        elif stroke['start']<end-1e-8:
            strokes.append(local_span(local,start))
    out['strokes']=strokes
    if page.get('focus'):
        out['focus']=[local_span(row,start) for row in page['focus']
                      if row['end']+row['transition']>start and row['start']-row['transition']<end]
    if page.get('demonstration'):
        out['demonstration']=local_demonstration(page['demonstration'],start,end)
    if page.get('scene_tracks'):
        from scene_events import value
        tracks=page['scene_tracks']
        out['scene_tracks']={'initial':{key:value(tracks,key,start) for key in tracks['initial']},
                             'events':[local_span(row,start) for row in tracks['events']
                                       if row['start']<end and row['end']>start]}
    return out


def segment_plan(data,*,preview=False):
    fps=data['fps']
    if not isinstance(fps,int) or not fps or TRACK_SCALE%fps:
        raise ValueError('视频帧率必须与 24 kHz 母带样本时钟对齐。')
    root=0
    for page in data['pages']:
        opaque=bool(preview or page.get('native_scenes'))
        if abs(page['start']-root/fps)>1/TRACK_SCALE or page['frames']<1:
            raise ValueError(f"{page['id']} 的全局时间与视频帧时钟不一致。")
        cuts=[0]
        if not opaque:
            spans=cut_intervals(page)
            for left,right in zip(page['cues'],page['cues'][1:]):
                earlier=left.get('audio_take') or left.get('speech_group') or left['id']
                later=right.get('audio_take') or right.get('speech_group') or right['id']
                if earlier==later or right.get('join_with_previous'):
                    continue
                cut=math.floor(right['start']*fps+1e-7)
                t=cut/fps
                if (cuts[-1]<cut<page['frames'] and left['end']<=t+1e-8
                        and not any(a+1e-8<t<b-1e-8 for a,b in spans)):
                    cuts.append(cut)
        cuts.append(page['frames'])
        for index,(first,last) in enumerate(zip(cuts,cuts[1:]),1):
            local=local_page(page,first,last,fps,opaque=opaque)
            yield dict(id=f"{page['id']}:{index}",page_id=page['id'],start_frame=root+first,
                       frames=last-first,visual=local)
        root+=page['frames']
    if abs(root/fps-data['duration'])>1/TRACK_SCALE:
        raise ValueError('渲染单元未覆盖完整课程时间轴。')


def video_args(fps):
    return ['-an','-c:v','libx264','-preset','fast','-crf','18','-pix_fmt','yuv420p',
            '-profile:v','high','-level:v','4.1','-g',str(fps*2),'-bf','0','-sc_threshold','0',
            '-vf','setsar=1','-colorspace','bt709','-color_trc','bt709','-color_primaries','bt709',
            '-color_range','tv','-video_track_timescale',str(TRACK_SCALE)]


def probe_video(path,frames,width,height,fps,*,audio=False):
    """Validate exact stream topology, timing and a compatible codec header."""
    from revision_ledger import RATE
    raw=subprocess.check_output(['ffprobe','-v','error','-show_streams','-show_data_hash','sha256',
                                 '-of','json',str(path)])
    streams=json.loads(raw)['streams']
    kinds=['video','audio'] if audio else ['video']
    if [s['codec_type'] for s in streams]!=kinds:
        raise ValueError('视频片段的音画轨道数不符。')
    video=streams[0]
    expected=dict(width=width,height=height,codec_name='h264',pix_fmt='yuv420p')
    if (any(video.get(k)!=value for k,value in expected.items()) or
            int(video.get('nb_frames',0))!=frames or Fraction(video.get('avg_frame_rate','0'))!=fps
            or Fraction(video.get('r_frame_rate','0'))!=fps
            or Fraction(video.get('time_base','0'))!=Fraction(1,TRACK_SCALE)
            or int(video.get('start_pts',-1))!=0
            or int(video.get('duration_ts',0))!=frames*(TRACK_SCALE//fps)
            or not video.get('extradata_hash')):
        raise ValueError(f'视频帧数、尺寸、编码或帧时钟不一致：{Path(path).name}')
    if audio:
        stream=streams[1]
        if (stream.get('codec_name')!='aac' or int(stream.get('sample_rate',0))!=RATE
                or stream.get('channels')!=1 or int(stream.get('start_pts',-1))!=0
                or Fraction(stream.get('time_base','0'))!=Fraction(1,RATE)
                or int(stream.get('duration_ts',0))!=frames*(RATE//fps)):
            raise ValueError('最终 MP4 的音轨采样率、起点或样本时长不符。')
    traits=('codec_name','codec_tag_string','profile','level','pix_fmt','width','height','sample_aspect_ratio',
            'time_base','r_frame_rate','color_space','color_range','color_transfer','color_primaries','extradata_hash')
    return {key:video.get(key) for key in traits}


def manifest(project):
    from production_workflow import read
    try:
        db=read(project/'cache'/CACHE)
    except ValueError:
        db={}
    if not isinstance(db,dict) or db.get('schema')!=SCHEMA or not isinstance(db.get('entries'),dict):
        return {'schema':SCHEMA,'entries':{}}
    return db


def expected_stream(path,entry,frames,width,height,fps):
    from handout_bundle import digest
    if not path.is_file() or digest(path)!=entry.get('file_sha256'):
        return None
    try:
        stream=probe_video(path,frames,width,height,fps)
    except (OSError,subprocess.SubprocessError,ValueError,KeyError):
        return None
    return stream if stream==entry.get('stream') else None


def cached_unit(project,db,key,frames,width,height,fps,render_one,*,force=False,standard=None):
    """The identity and media digest must both match before a cache hit."""
    from handout_bundle import digest
    from production_workflow import save
    folder=project/'cache/video/segments'
    folder.mkdir(parents=True,exist_ok=True)
    target=folder/(key+'.mp4')
    entry=db['entries'].get(key,{})
    if not force and entry.get('file')==target.relative_to(project).as_posix():
        inspected=expected_stream(target,entry,frames,width,height,fps)
        if inspected and (standard is None or standard==inspected):
            return entry,True
    with tempfile.TemporaryDirectory(prefix='unit-',dir=folder) as name:
        work=Path(name)
        part=work/'ready.mp4'
        render_one(part,work)
        stream=probe_video(part,frames,width,height,fps)
        if standard is not None and stream!=standard:
            raise ValueError('重导片段的编解码参数与当前渲染规格仍不一致。')
        entry=dict(file=target.relative_to(project).as_posix(),file_sha256=digest(part),stream=stream,
                   frames=frames,duration={'frames':frames,'fps':fps},audio_tracks=0)
        part.replace(target)
    db['entries'][key]=entry
    save(project/'cache'/CACHE,db)
    return entry,False


def concat_units(project,entries,work,fps):
    from handout_bundle import digest
    if not entries or any(e['stream']!=entries[0]['stream'] for e in entries):
        raise ValueError('渲染单元的编码参数不一致，无法无损拼接。可用 --force-full-render 重新导出。')
    listing=work/'segments.txt'
    rows=['ffconcat version 1.0']
    total=0
    for entry in entries:
        media=project/entry['file']
        if digest(media)!=entry['file_sha256']:
            raise ValueError('拼接前视频片段已变化，请重新构建。')
        # Round cumulative boundaries, not individual unit durations.
        begin=round(total/fps*1000000)
        total+=entry['frames']
        end=round(total/fps*1000000)
        rows.extend([f"file '../video/segments/{media.name}'",f'duration {(end-begin)/1000000:.6f}'])
    listing.write_text('\n'.join(rows)+'\n')
    return ['ffmpeg','-nostdin','-loglevel','error','-y','-f','concat','-safe','0','-i',str(listing)]


def renderer_setup(engine,runtime,font,data,width,preview):
    from course import digest
    from handout_bundle import digest as file_hash
    info=versions(engine,runtime) if engine!='notebook' else {}
    names=('engine_render','models','pursuit','cards','course','layout','board_flow','lesson_review',
           'components','scene_events','incline_motion','ink','board_review','step_review')
    sources=[ROOT/'scripts'/f'{name}.py' for name in names]
    if engine=='motion-canvas':
        sources.extend(p for p in (ROOT/'scripts/motion_canvas').iterdir() if p.is_file())
    elif engine=='manim':
        sources.append(ROOT/'scripts/manim_renderer.py')
    return info,digest(dict(engine=engine,versions=info,font=file_hash(font),
           code={p.relative_to(ROOT).as_posix():file_hash(p) for p in sources},
           styles=data.get('video_style',{}),
           width=width,fps=data['fps'],encoding=video_args(data['fps']),preview=preview,
           ffmpeg=subprocess.check_output(['ffmpeg','-version'],text=True).splitlines()[0]))


def render_native(page,project,font,width,height,fps,engine,runtime,info,native,part,work):
    from course import paper,write_json
    paper(page,font).save(work/'paper.png')
    payload={'page':page,'fps':fps,'width':width,'height':height,'background':str(work/'paper.png'),
             'engine_versions':info,'native_scene':native,'segment_encoding':video_args(fps)}
    if page.get('demonstration'):
        import models
        payload['dynamic_frames']=[models.strokes(page['demonstration'],i/fps) for i in range(page['frames'])]
    path=work/'payload.json'
    write_json(path,payload)
    rendered=part if engine=='motion-canvas' else work/'native.mp4'
    if engine=='manim':
        cmd=[manim_python(),str(ROOT/'scripts/manim_renderer.py'),'--input',str(path),'--output',str(rendered)]
    else:
        cmd=['node',str(ROOT/'scripts/motion_canvas/render.mjs'),'--input',str(path),
             '--output',str(rendered),'--runtime',str(runtime)]
    env=dict(os.environ)
    if engine=='motion-canvas' and local_config().get('chrome_path'):
        env.setdefault('CHROME_PATH',local_config()['chrome_path'])
    if engine=='manim' and Path('/Library/TeX/texbin').exists():
        env['PATH']='/Library/TeX/texbin:'+env.get('PATH','')
    tex_bin=os.environ.get('PHYSICS_TEX_BIN') or local_config().get('tex_bin')
    if engine=='manim' and tex_bin:
        env['PATH']=str(tex_bin)+os.pathsep+env.get('PATH','')
        if shutil.which('kpsewhich',path=env['PATH']):
            tex_root=subprocess.check_output(['kpsewhich','-var-value=TEXMFROOT'],env=env,text=True).strip()
            env['TEXMFROOT']=tex_root
            env['TEXMFCNF']=tex_root+os.pathsep+str(Path(tex_root)/'texmf-dist/web2c')
    result=subprocess.run(cmd,capture_output=True,text=True,env=env)
    if result.returncode:
        (project/'cache'/f'{engine}-render-error.log').write_text(result.stdout+'\n'+result.stderr)
        raise RuntimeError(f'{engine}: {page["id"]} failed. '+(result.stderr or result.stdout)[-1800:])
    if engine=='manim' and native and native.get('geometry_only'):
        overlay_native_ink(rendered,part,page,width,height,fps)
    elif engine=='manim':
        subprocess.run(['ffmpeg','-nostdin','-v','error','-y','-i',str(rendered),'-map','0:v:0',
                        *video_args(fps),str(part)],check=True)


def overlay_native_ink(source,target,page,width,height,fps):
    from PIL import Image
    from course import paint_ink

    decode=['ffmpeg','-nostdin','-v','error','-i',str(source),'-map','0:v:0',
            '-pix_fmt','rgb24','-f','rawvideo','-']
    encode=['ffmpeg','-v','error','-y','-f','rawvideo','-pix_fmt','rgb24','-s',f'{width}x{height}',
            '-r',str(fps),'-i','-',*video_args(fps),str(target)]
    with subprocess.Popen(decode,stdout=subprocess.PIPE) as reader, subprocess.Popen(
            encode,stdin=subprocess.PIPE) as writer:
        try:
            for i in range(page['frames']):
                raw=reader.stdout.read(width*height*3)
                if len(raw)!=width*height*3:
                    raise ValueError(f'{page["id"]}: 原生动画在第 {i} 帧提前结束。')
                image=Image.frombytes('RGB',(width,height),raw)
                writer.stdin.write(paint_ink(image,page,i/fps,width/1280).tobytes())
            if reader.stdout.read(1) or reader.wait():
                raise ValueError(f'{page["id"]}: 原生动画帧数与时间轴不符。')
            writer.stdin.close()
            if writer.wait():
                raise RuntimeError(f'{page["id"]}: 原生场景板书合成失败。')
        finally:
            for proc in (reader,writer):
                if proc.poll() is None:
                    proc.kill()


def render(project,data,font,width,engine,runtime=None,preview=False,*,force=False,bundled_sample=False):
    from course import digest, render_notebook_unit
    from handout_bundle import digest as file_hash
    from production_workflow import save
    from revision_ledger import edit_lock,mux,encode_audio_track
    from trial_review import verify_locked_timeline
    if bool(data['draft'])!=bool(preview) or (bundled_sample and preview):
        raise ValueError('正式视频使用实测时间轴，无配音预览使用草稿时间轴。')
    project=Path(project).resolve()
    from board_review import runtime_issues
    hard=runtime_issues(data,engine=engine)
    if hard:
        report=project/'board-review-report.json'
        previous=json.loads(report.read_text()) if report.is_file() else {}
        warnings=[row for row in previous.get('warnings',[]) if row.get('severity')!='error']
        save(report,{**previous,'status':'attention','timing':'estimated' if preview else 'measured',
                     'errors':hard,'warnings':hard+warnings})
        raise ValueError('渲染前的板书检查失败。'+hard[0]['message']+' 详见 '+str(report))
    runtime=runtime_path(runtime)
    fps=data['fps']
    height=round(width*720/1280)
    info,profile=renderer_setup(engine,runtime,font,data,width,preview)
    units=list(segment_plan(data,preview=preview))
    total=sum(row['frames'] for row in units)
    cache=project/'cache'
    cache.mkdir(exist_ok=True)
    with edit_lock(project,'.segment-render.lock'):
        db=manifest(project)
        if not preview:
            if bundled_sample:
                from sample_kit import verify_replay
                verify_replay(project,data)
            else:
                verify_locked_timeline(project,data)
            timeline_sha=file_hash(project/'timeline.json')
        standards=db.setdefault('profiles',{})
        expected=None if force else standards.get(profile)
        entries=[]
        with wave.open(str(project/'narration.wav'),'rb') if not preview else tempfile.TemporaryFile() as master:
            for unit in units:
                page=unit.pop('visual')
                native=native_scene(page,project,engine)
                if not preview:
                    master.setpos(unit['start_frame']*(TRACK_SCALE//fps))
                    audio_sha=digest(master.readframes(unit['frames']*(TRACK_SCALE//fps)))
                else:
                    audio_sha=None
                native_hash={k:v for k,v in (native or {}).items() if k!='source'}
                key=digest([profile,page,native_hash,audio_sha])
                def make(part,work):
                    if engine=='notebook':
                        render_notebook_unit(page,font,width,fps,part)
                    else:
                        render_native(page,project,font,width,height,fps,engine,runtime,info,native,part,work)
                entry,hit=cached_unit(project,db,key,unit['frames'],width,height,fps,make,force=force,standard=expected)
                if expected is None:
                    expected=standards[profile]=entry['stream']
                entries.append({**entry,**unit,'unit_hash':key,'audio_sha256':audio_sha,'cache_hit':hit})
                if not hit:
                    print(f'{engine}: rendered {unit["id"]}',file=sys.stderr if bundled_sample else sys.stdout,flush=True)
        reused=sum(row['cache_hit'] for row in entries)
        final=project/(f'draft-preview-{engine}.mp4' if preview else 'video.mp4')
        with tempfile.TemporaryDirectory(prefix='assemble-',dir=cache) as name:
            work=Path(name)
            concat=concat_units(project,entries,work,fps)
            if preview:
                draft=work/'silent-review.mp4'
                subprocess.run(concat+['-map','0:v:0','-c:v','copy','-an','-movflags','+faststart',str(draft)],check=True)
                probe_video(draft,total,width,height,fps)
                draft.replace(final)
            else:
                combine=encode_audio_track if bundled_sample else mux
                combine(project,data,concat,final,
                        verify_video=lambda path:probe_video(path,total,width,height,fps,audio=True))
        route=dict(renderer=engine,profile_sha256=profile,video_new=len(entries)-reused,video_reused=reused,
                   width=width,height=height,fps=fps,frames=total,units=entries,forced=bool(force),
                   video_file=str(final),renderer_versions=info,mp4_sha256=file_hash(final),
                   audio_sample_rate=TRACK_SCALE if not preview else None)
        if preview:
            route.update(preview_kind='full-silent-lesson',video_frames=total,audio_tracks=0,
                         pages=[p['id'] for p in data['pages']])
        else:
            route['timeline_sha256']=timeline_sha
            db['last_export']=route
            from captions import write_subtitles
            write_subtitles(project,data,width,height)
            if engine!='notebook':
                with tempfile.TemporaryDirectory(dir=project) as folder:
                    alias=Path(folder)/'alias.mp4'
                    shutil.copy2(final,alias)
                    alias.replace(project/f'video-{engine}.mp4')
        save(cache/CACHE,db)
        return route


def install_motion_canvas(runtime,skill_root=ROOT):
    runtime=Path(runtime)
    runtime.mkdir(parents=True,exist_ok=True)
    for name in ('package.json','package-lock.json'):
        shutil.copy2(Path(skill_root)/'scripts'/'motion_canvas'/name,runtime/name)
    npm=shutil.which('npm')
    if not npm:
        raise ValueError('安装 Motion Canvas 依赖需要 npm。')
    subprocess.run([npm,'ci','--no-audit','--no-fund','--registry=https://registry.npmjs.org'],
                   cwd=runtime,check=True,stdout=sys.stderr,timeout=600)
    return versions('motion-canvas',runtime)

def setup(runtime):
    root=runtime_path(runtime)
    if root is None:
        raise ValueError('Choose a workspace directory with --runtime PATH')
    details=install_motion_canvas(root)
    config={'motion_canvas_runtime':str(root)}
    if not local_config().get('manim_python'):
        config['manim_python']=os.path.abspath(sys.executable)
    if (root.parent/'tex-tools/dvisvgm').exists():
        config['tex_bin']=str(root.parent/'tex-tools')
    save_local_config(config)
    print(json.dumps({'motion_canvas_runtime':str(root),'versions':details},ensure_ascii=False))

def doctor(runtime=None):
    result={'node':shutil.which('node'),'chrome':os.environ.get('CHROME_PATH') or local_config().get('chrome_path') or ('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' if Path('/Applications/Google Chrome.app').exists() else shutil.which('chromium'))}
    for engine in ('manim','motion-canvas'):
        try:result[engine]=versions(engine,runtime)
        except (RuntimeError,ValueError) as e:result[engine]={'available':False,'reason':str(e)}
    return result
