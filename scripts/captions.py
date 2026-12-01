"""Make cue/word-timed subtitles; optionally burn them into a course video."""
import argparse,json,math,re,subprocess,tempfile
from pathlib import Path

def handwritten_caption(text,width,height,cache):
    """Draw one readable line with the same centerline glyphs as the board."""
    from PIL import Image,ImageDraw
    from course import paint
    from ink import text_strokes
    size=round(width/60)
    _,strokes=text_strokes(text,0,0,size,'#fffef9',cache=cache)
    scale=2
    im=Image.new('RGBA',(width*scale,height*scale))
    if not strokes:return im.resize((width,height))
    points=[point for stroke in strokes for point in stroke['points']]
    left,top=map(min,zip(*points));right,bottom=map(max,zip(*points))
    fit=min(1,(width*.92)/(right-left+6),(height*.65)/(bottom-top+6))
    line_w=(right-left)*fit;line_h=(bottom-top)*fit
    x=(width-line_w)/2;y=height-round(width/107)-line_h
    pad=round(size*.30);vertical_pad=round(size*.16)
    box=[(x-pad)*scale,(y-vertical_pad)*scale,(x+line_w+pad)*scale,(y+line_h+vertical_pad)*scale]
    ImageDraw.Draw(im).rounded_rectangle(box,radius=pad*scale/2,fill=(20,26,22,220))
    for stroke in strokes:
        placed={**stroke,'points':[(x+(u-left)*fit,y+(v-top)*fit) for u,v in stroke['points']]}
        paint(im,placed,scale=scale)
    return im.resize((width,height),Image.Resampling.LANCZOS)

def burn_pillow(source,target,root,events,W,H,duration,*,handwriting=False):
    """Overlay caption images on the finished board video."""
    from PIL import Image,ImageDraw,ImageFont
    folder=root/'cache'/'captions';folder.mkdir(parents=True,exist_ok=True)
    strip_h=round(H/12)
    if handwriting:
        cache=root/'cache'/'hanzi';cache.mkdir(parents=True,exist_ok=True)
    else:
        font=ImageFont.truetype('/System/Library/Fonts/Supplemental/Songti.ttc',round(W/60))
    blank=folder/'blank.png';Image.new('RGBA',(W,strip_h)).save(blank)
    frames=[(0.,blank)]
    for i,(s,e,text) in enumerate(events):
        if handwriting:
            im=handwritten_caption(text,W,strip_h,cache)
        else:
            im=Image.new('RGBA',(W,strip_h));draw=ImageDraw.Draw(im)
            box=draw.textbbox((0,0),text,font=font);tw,th=box[2]-box[0],box[3]-box[1]
            x=(W-tw)/2;y=strip_h-round(H/60)-th
            draw.rounded_rectangle((x-10,y-5,x+tw+10,y+th+5),radius=5,fill=(20,26,22,220))
            draw.text((x-box[0],y-box[1]),text,font=font,fill='white')
        file=folder/f'{i:04d}.png';im.save(file);frames.extend([(s,file),(e,blank)])
    frames.append((duration,blank));frames.sort(key=lambda a:a[0]);listing=[]
    for i,(s,file) in enumerate(frames[:-1]):
        span=frames[i+1][0]-s
        if span>0:listing.extend([f"file '{file.name}'",f'duration {span:.6f}'])
    listing.append("file 'blank.png'");manifest=folder/'frames.txt';manifest.write_text('\n'.join(listing)+'\n')
    subprocess.run(['ffmpeg','-loglevel','error','-y','-i',str(source),'-f','concat','-safe','0','-i',str(manifest),'-filter_complex','[1:v]fps=24,format=rgba[sub];[0:v][sub]overlay=0:H-h:eof_action=pass[out]','-map','[out]','-map','0:a:0','-c:v','libx264','-preset','fast','-crf','19','-pix_fmt','yuv420p','-c:a','copy','-t',str(duration),'-movflags','+faststart',str(target)],check=True)

def chunks(cue,base,limit=28):
    words=cue.get('words',[]);source=cue['tts'];clean=lambda s:''.join(c.lower() for c in s if c.isalnum())
    indices=[i for i,c in enumerate(source) if c.isalnum()];joined=''.join(clean(w['text']) for w in words)
    if not words:
        boundaries=[match.end() for match in re.finditer(r'[，。！？；：]+',source)]
        duration=cue['end']-cue['start']
        events=[]
        start=0
        while start<len(source):
            cap=min(start+limit,len(source))
            choices=[end for end in boundaries if start+limit//2<=end<=cap]
            end=choices[-1] if cap<len(source) and choices else cap
            events.append((base+duration*start/len(source),base+duration*end/len(source),source[start:end].strip()))
            start=end
        return events
    exact=joined==clean(source)
    if exact and indices:
        # Prefer spoken clause boundaries so a caption does not start halfway through a phrase.
        natural={len(clean(source[:a.end()])) for a in re.finditer(r'[，。！？；：]',source)}
        starts=[];ends=[]
        for word in words:
            count=len(clean(word['text']))
            for j in range(count):
                starts.append(word['start']+(word['end']-word['start'])*j/count)
                ends.append(word['start']+(word['end']-word['start'])*(j+1)/count)
        cuts=[0]
        while cuts[-1]<len(indices):
            lo=cuts[-1];cap=min(lo+limit,len(indices))
            choices=[v for v in natural if lo+8<=v<=cap]
            cuts.append(len(indices) if cap==len(indices) else max(choices) if choices else cap)
        out=[]
        for lo,hi in zip(cuts,cuts[1:]):
            end=indices[hi-1]+1
            while end<len(source) and not source[end].isalnum():end+=1
            out.append((base+starts[lo],base+ends[hi-1],source[indices[lo]:end].strip()))
        return out
    groups=[];current=[];length=0;used=0;start_index=0
    for w in words:
        count=len(clean(w['text']))
        if current and length+count>limit:
            groups.append((current,start_index,used));current=[];length=0;start_index=used
        current.append(w);length+=count;used+=count
    if current:groups.append((current,start_index,used))
    out=[]
    for group,lo,hi in groups:
        if exact and hi>lo:
            end=indices[hi-1]+1
            while end<len(source) and not source[end].isalnum():end+=1
            text=source[indices[lo]:end].strip()
        else:text=''.join(w['text'] for w in group)
        out.append((base+group[0]['start'],base+group[-1]['end'],text))
    return out

def stamp(t,ass=False):
    q=round(t*(100 if ass else 1000));unit=100 if ass else 1000;sec,rem=divmod(q,unit);h,sec=divmod(sec,3600);m,s=divmod(sec,60)
    return f'{h}:{m:02d}:{s:02d}.{rem:02d}' if ass else f'{h:02d}:{m:02d}:{s:02d},{rem:03d}'

def subtitle_events(data):
    events=[]
    for p in data['pages']:
        for c in p['cues']:events.extend(chunks(c,p['start']+c['start']))
    events.sort()
    normalized=[]
    for i,(s,e,text) in enumerate(events):
        end=min(e+.13,events[i+1][0]-.01) if i+1<len(events) else e+.13
        normalized.append((s,max(s+.05,end),text))
    return normalized


def ass_text(events,W,H):
    header=f'''[Script Info]\nScriptType: v4.00+\nPlayResX: {W}\nPlayResY: {H}\nWrapStyle: 2\n[V4+ Styles]\nFormat: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding\nStyle: Default,Songti SC,{round(W/60)},&H00FFFFFF,&H00FFFFFF,&H00181D18,&H95000000,0,0,0,0,100,100,0,0,3,1,0,2,60,60,{round(H/60)},1\n[Events]\nFormat: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text\n'''
    for s,e,text in events:
        header+=f'Dialogue: 0,{stamp(s,True)},{stamp(e,True)},Default,,0,0,0,,{text.replace(chr(10)," ")}\n'
    return header


def write_subtitles(root,data,width,height):
    events=subtitle_events(data)
    srt='\n\n'.join(f'{i+1}\n{stamp(s)} --> {stamp(e)}\n{text}' for i,(s,e,text) in enumerate(events))
    (root/'subtitles.srt').write_text(srt+'\n')
    (root/'subtitles.ass').write_text(ass_text(events,width,height))
    return events


def burn_segment(source,target,root,events,frames,width,height,fps,style,work):
    from PIL import Image,ImageDraw,ImageFont
    from engine_render import video_args
    encoder=video_args(fps)
    base=['ffmpeg','-nostdin','-v','error','-y','-i',str(source)]
    if style=='typeset':
        features=subprocess.check_output(['ffmpeg','-hide_banner','-filters'],text=True,stderr=subprocess.DEVNULL)
        if re.search(r'\s+ass\s+V->V',features):
            (work/'captions.ass').write_text(ass_text(events,width,height))
            encoder[encoder.index('setsar=1')]='ass=captions.ass,setsar=1'
            subprocess.run(base+[*encoder,str(target)],cwd=work,check=True)
            return
    strip_h=round(height/12)
    Image.new('RGBA',(width,strip_h)).save(work/'blank.png')
    changes={0:'blank.png',frames:'blank.png'}
    cache=root/'cache/hanzi'
    if style=='handwriting':
        cache.mkdir(parents=True,exist_ok=True)
    else:
        font=ImageFont.truetype('/System/Library/Fonts/Supplemental/Songti.ttc',round(width/60))
    for i,(start,end,text) in enumerate(events):
        a,b=math.ceil(start*fps-1e-7),min(frames,math.ceil(end*fps-1e-7))
        if a>=b:
            continue
        name=f'{i:04d}.png'
        if style=='handwriting':
            im=handwritten_caption(text,width,strip_h,cache)
        else:
            im=Image.new('RGBA',(width,strip_h));draw=ImageDraw.Draw(im)
            box=draw.textbbox((0,0),text,font=font);tw,th=box[2]-box[0],box[3]-box[1]
            x,y=(width-tw)/2,strip_h-round(height/60)-th
            draw.rounded_rectangle((x-10,y-5,x+tw+10,y+th+5),radius=5,fill=(20,26,22,220))
            draw.text((x-box[0],y-box[1]),text,font=font,fill='white')
        im.save(work/name)
        changes.update({a:name,b:'blank.png'})
    ordering=sorted(changes)
    rows=['ffconcat version 1.0']
    for a,b in zip(ordering,ordering[1:]):
        start_us,end_us=(round(n/fps*1000000) for n in (a,b))
        rows.extend([f"file '{changes[a]}'",f'option framerate {fps}',f'duration {(end_us-start_us)/1000000:.6f}'])
    rows.extend(["file 'blank.png'",f'option framerate {fps}'])
    listing=work/'captions.txt'
    listing.write_text('\n'.join(rows)+'\n')
    at=encoder.index('-vf')
    del encoder[at:at+2]
    filters=f'[1:v]fps={fps},format=rgba[sub];[0:v][sub]overlay=0:H-h:eof_action=pass,setsar=1[out]'
    subprocess.run(base+['-f','concat','-safe','0','-i',str(listing),'-filter_complex_threads','1',
                        '-filter_complex',filters,'-map','[out]','-frames:v',str(frames),
                        *encoder,str(target)],check=True)


def burn_incremental(root,source,target,data,style,*,force=False):
    from course import digest as json_digest
    from engine_render import CACHE, TRACK_SCALE, cached_unit, concat_units, expected_stream, manifest, probe_video
    from handout_bundle import digest
    from production_workflow import read,save
    from revision_ledger import MUX,bind_export,edit_lock,master_stream_hash
    from trial_review import verify_locked_timeline
    with edit_lock(root,'.segment-render.lock'):
        db=manifest(root)
        export=db.get('last_export')
        if not export:
            return None
        timeline_sha=digest(root/'timeline.json')
        src_sha=digest(source)
        receipt=read(root/MUX)
        if (export['mp4_sha256']!=src_sha or export['timeline_sha256']!=timeline_sha
                or receipt.get('mp4_sha256')!=src_sha or receipt.get('timeline_sha256')!=timeline_sha):
            raise ValueError('板书视频和分段时间轴已不同步，请先重导视频。')
        verify_locked_timeline(root,data)
        fps,width,height,total=(export[k] for k in ('fps','width','height','frames'))
        events=write_subtitles(root,data,width,height)
        profile=json_digest([export['profile_sha256'],style,digest(Path(__file__)),
                             digest(Path(__file__).with_name('ink.py'))])
        entries=[]
        for board in export['units']:
            fragment=root/board['file']
            count=board['frames']
            if not expected_stream(fragment,board,count,width,height,fps):
                raise ValueError('板书缓存已改变，请先重导视频，再烧录字幕。')
            start=board['start_frame']/fps
            end=start+count/fps
            captions=[[round(max(a,start)-start,9),round(min(b,end)-start,9),text]
                      for a,b,text in events if a<end and b>start]
            key=json_digest([profile,board['unit_hash'],board['file_sha256'],captions])
            def make(part,work):
                if captions:
                    burn_segment(fragment,part,root,captions,count,width,height,fps,style,work)
                else:
                    import shutil
                    shutil.copy2(fragment,part)
            entry,hit=cached_unit(root,db,key,count,width,height,fps,make,force=force)
            entries.append({**entry,'unit_hash':key,'id':board['id'],'start_frame':board['start_frame'],
                            'cache_hit':hit})
        with tempfile.TemporaryDirectory(prefix='caption-mux-',dir=root/'cache') as name:
            work=Path(name)
            output=work/'captioned.mp4'
            command=concat_units(root,entries,work,fps)
            subprocess.run(command+['-i',str(source),'-map','0:v:0','-map','1:a:0',
                          '-c','copy','-movie_timescale',str(TRACK_SCALE),'-movflags','+faststart',str(output)],
                          check=True)
            probe_video(output,total,width,height,fps,audio=True)
            if (current_audio:=master_stream_hash(output,data['duration']))!=receipt['audio_stream_sha256']:
                raise ValueError('字幕合成后音轨与已确认的课件不同。')
            if digest(source)!=src_sha or digest(root/'timeline.json')!=timeline_sha:
                raise ValueError('字幕导出期间板书视频或时间轴已更换。')
            # Stage on the output volume even when the user selected another directory.
            with tempfile.TemporaryDirectory(dir=target.parent) as target_dir:
                import shutil
                staged=Path(target_dir)/'captioned.mp4'
                shutil.copy2(output,staged)
                staged.replace(target)
        bind_export(root,data,target,source=source)
        reused=sum(row['cache_hit'] for row in entries)
        result=dict(style=style,video_new=len(entries)-reused,video_reused=reused,
                    units=entries,mp4_sha256=digest(target),base_mp4_sha256=src_sha,
                    audio_stream_sha256=current_audio)
        db['last_caption_export']=result
        save(root/'cache'/CACHE,db)
        return result


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('project')
    ap.add_argument('--burn',action='store_true')
    ap.add_argument('--output')
    ap.add_argument('--style',choices=['handwriting','typeset'])
    ap.add_argument('--force-full-render',action='store_true')
    a=ap.parse_args()
    from production_workflow import project_command
    return project_command(a.project, getattr(a,'command','captions'), _run_cli, a, ap)


def _run_cli(a, ap):
    root=Path(a.project).resolve()
    data=json.loads((root/'timeline.json').read_text())
    source=root/'video.mp4'
    size=json.loads(subprocess.check_output(['ffprobe','-v','error','-select_streams','v:0','-show_entries',
                    'stream=width,height','-of','json',str(source)],text=True))['streams'][0]
    W,H=size['width'],size['height']
    normalized=write_subtitles(root,data,W,H)
    ass=root/'subtitles.ass'
    if a.burn:
        target=Path(a.output).resolve() if a.output else root/'video-captioned.mp4'
        if target==source:raise ValueError('Choose a different output filename from video.mp4')
        lesson_path=root/'lesson.json'
        lesson=json.loads(lesson_path.read_text()) if lesson_path.exists() else {}
        style=a.style or lesson.get('caption_style','handwriting')
        if style not in ('handwriting','typeset'):raise ValueError('caption_style must be handwriting or typeset')
        try:
            report=burn_incremental(root,source,target,data,style,force=a.force_full_render)
        except (ValueError,OSError,subprocess.SubprocessError) as exc:
            ap.exit(1,f'ERROR: {exc}\n')
        if report is not None:
            print(json.dumps(dict(caption_events=len(normalized),srt=str(root/'subtitles.srt'),
                                  **report),ensure_ascii=False))
            return
        if style=='handwriting':
            burn_pillow(source,target,root,normalized,W,H,data['duration'],handwriting=True)
        else:
            filters=subprocess.check_output(['ffmpeg','-hide_banner','-filters'],text=True,stderr=subprocess.DEVNULL)
            if re.search(r'\s+ass\s+V->V',filters):
                # Use a relative subtitle filename so filter escaping is independent of project paths.
                subprocess.run(['ffmpeg','-loglevel','error','-y','-i',str(source),'-vf','ass=subtitles.ass','-c:v','libx264','-preset','fast','-crf','19','-c:a','copy','-movflags','+faststart',str(target)],cwd=root,check=True)
            else:burn_pillow(source,target,root,normalized,W,H,data['duration'])
        from revision_ledger import bind_export
        bind_export(root,data,target,source=source)
        print(target)
    print(json.dumps({'caption_events':len(normalized),'srt':str(root/'subtitles.srt')},ensure_ascii=False))
if __name__=='__main__':main()
