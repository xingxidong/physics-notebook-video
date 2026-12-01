"""Inspect the delivered MP4 and extract notebook details at their native resolution."""
import json
import math
import subprocess
import tempfile
from fractions import Fraction
from pathlib import Path


def positive(value):
    try:
        number = float(Fraction(str(value)))
    except (ValueError, ZeroDivisionError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def probe(video):
    raw = subprocess.check_output(
        ['ffprobe', '-v', 'error', '-show_format', '-show_streams', '-of', 'json', str(video)], text=True)
    data = json.loads(raw)
    streams = data.get('streams', [])
    video_track = next((s for s in streams if s['codec_type'] == 'video'
                        and not s.get('disposition', {}).get('attached_pic')), {})
    audio = next((s for s in streams if s['codec_type'] == 'audio'), {})
    duration = positive(data.get('format', {}).get('duration'))
    if duration is None:
        raise ValueError('无法读取交付文件的有效时长。')
    size = Path(video).stat().st_size
    return {
        'file': str(Path(video).resolve()), 'duration_seconds': duration, 'size_bytes': size,
        'total_average_bps': round(size * 8 / duration),
        'video_codec': video_track.get('codec_name'), 'video_stream_index': video_track.get('index'),
        'video_average_bps': positive(video_track.get('bit_rate')),
        'width': video_track.get('width'), 'height': video_track.get('height'),
        'fps': positive(video_track.get('avg_frame_rate')) or positive(video_track.get('r_frame_rate')),
        'audio_codec': audio.get('codec_name'), 'audio_average_bps': positive(audio.get('bit_rate')),
    }


def review_points(pages, compiled):
    """Prefer actual formula completion and pen motion over evenly spaced samples."""
    by_id = {page['id']: page for page in compiled}
    formulas, writing, motion = [], [], []
    for page in pages:
        if page['id'] == 'opening-card':
            continue
        start = page.get('start', 0)
        strokes = [s for s in page.get('strokes', []) if s.get('end', 0) > max(0, s.get('start', 0))]
        by_action = {}
        for stroke in strokes:
            key = (stroke.get('cue'), stroke.get('source_action',stroke.get('action')))
            by_action.setdefault(key, []).append(stroke)
        for cue in by_id.get(page['id'], {}).get('cues', []):
            blocks = [block for block in cue.get('blocks', []) if not block.get('prewritten')]
            for index, block in enumerate(blocks):
                ink = by_action.get((cue['id'], block.get('action',index)), [])
                if block.get('kind') == 'math' and ink:
                    end = max(s['end'] for s in ink)
                    formulas.append((block.get('size', 32), -len(ink), start + end, page['id']))
        if strokes:
            group = max(by_action.values(), key=len)
            middle = sorted(group, key=lambda s: s['start'])[len(group) // 2]
            writing.append((len(group), start + (middle['start'] + middle['end']) / 2, page['id']))
        for track in (page.get('scene_tracks') or {}).get('events', []):
            if track['end'] > track['start'] and track.get('from') != track.get('to'):
                motion.append((1, track['end'] - track['start'], start + (track['start'] + track['end']) / 2, page['id']))
        if page.get('native_scenes') or page.get('demonstration'):
            motion.append((0, page['duration'], start + page['duration'] / 2, page['id']))
    points = []
    if formulas:
        _, _, time, page_id = min(formulas)
        points.append(('formula', '公式写完后，查看上下标、负号和分式横线', time, page_id))
    if writing:
        _, time, page_id = max(writing)
        points.append(('writing', '落笔过程中，查看笔尖周围和新笔画的边缘', time, page_id))
    if motion:
        _, _, time, page_id = max(motion)
        points.append(('motion', '动画候选画面，播放前后两秒观察运动轮廓和细线', time, page_id))
    if not points:
        content = next((p for p in pages if p['id'] != 'opening-card'), None)
        if content:
            points.append(('board', '查看板书字迹和图中标注', content.get('start', 0) + content['duration'] / 2, content['id']))
    return points


def extract_samples(video, metadata, points, folder):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    samples = []
    for key, purpose, time, page in points:
        # Leave a full frame before EOF even when a final stroke ends at the cut.
        time = max(0, min(time, metadata['duration_seconds'] - 2 / (metadata['fps'] or 24)))
        target = folder / (key + '.png')
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            frame = Path(tmp) / 'frame.png'
            subprocess.run(['ffmpeg', '-v', 'error', '-ss', f'{time:.6f}', '-i', str(video),
                            '-map', f'0:{metadata["video_stream_index"]}', '-frames:v', '1', '-update', '1', str(frame)], check=True)
            if not frame.is_file() or not frame.stat().st_size:
                raise ValueError(f'无法在 {time:.2f} 秒处提取成片画面。')
            frame.replace(target)
        samples.append({'kind': key, 'page': page, 'seconds': round(time, 3),
                        'image': str(target.resolve()), 'look_for': purpose})
    return samples


VISUAL_RECEIPT = 'review-video/visual-keyframes.json'
VISUAL_SCHEMA = 1


def visual_points(lesson, pages, compiled):
    """Locate written results and changes in physical state on the measured clock."""
    from collections import defaultdict
    from board_review import ink_actions
    from course import anchor
    from step_review import steps

    source={page['id']:page for page in compiled}
    core=defaultdict(set)
    declared=defaultdict(list)
    for pid, step in steps(lesson):
        if step.get('action_id'):
            core[pid].add(step['action_id'])
        if step.get('cue_id') and step.get('requires_visible'):
            declared[pid].append((step['cue_id'],step))
    for point in lesson.get('knowledge_points',[]):
        core[point['page_id']].update(point.get('formula_action_ids',[]))
        core[point['page_id']].update(point.get('statement_action_ids',[]))
    for entry in (lesson.get('review_notes') or {}).get('focus_actions',[]):
        if isinstance(entry,dict) and entry.get('page') and entry.get('action_id'):
            core[entry['page']].add(entry['action_id'])
    labels=defaultdict(list)
    for unit in lesson.get('concept_units',[]):
        for label in unit.get('scene_labels',[]):
            labels[label['first_use_cue']].append(label)
    outputs=[]
    for page in pages:
        pid=page['id']
        if pid not in source:
            continue
        board=source[pid]
        core[pid].update((board.get('persistent_lock') or {}).get('action_ids',[]))
        layout=board.get('layout',{})
        cues={cue['id']:cue for cue in page['cues']}
        groups=ink_actions(page)
        by_ref=defaultdict(list)
        by_action={}
        text_by_ref={}
        for group in groups:
            s=group[0]
            by_action[s.get('cue'),s.get('source_action',s['action'])]=group
            for key in {s.get('board_id'),s.get('board_group'),s.get('component_id')}:
                if key:
                    by_ref[key].extend(group)
        for cue in board['cues']:
            for block in cue['blocks']:
                if block.get('id') and 'display' in block:
                    text_by_ref[block['id']]=block['display']
        for block in board.get('carry_blocks',[]):
            if block.get('id') and 'display' in block:
                text_by_ref[block['id']]=block['display']

        def event(kind, title, when, cue_id=None, targets=(), precision='timeline'):
            spoken=cues.get(cue_id) or next((v for v in cues.values() if v['start']<=when<=v['end']),{})
            outputs.append(dict(kind=kind,title=title,page=pid,cue=spoken.get('id',cue_id),
                                local_time=when,time=page['start']+when,precision=precision,
                                text=spoken.get('tts',spoken.get('text','')),targets=list(targets)))

        def target(key):
            return dict(id=key,display=text_by_ref.get(key,key),strokes=by_ref[key])

        def timing(cue, at):
            if at in ('start','end'):
                return cue[at], 'cue-'+at
            seconds=cue['end']-cue['start']
            offset,quality=anchor(at,cue,{'duration':seconds,'words':cue.get('words',[])})
            if not 0<=offset<=seconds:
                raise ValueError(f'{pid}/{cue["id"]}: 视觉锚点超出口播。')
            return cue['start']+offset,quality

        selected=[(c,b) for c in board['cues'] for b in c['blocks']
                  if b['kind'] in ('math','text') and
                  (b.get('id') in core[pid] or b.get('emphasis') and b['kind']=='math')]
        if not selected:
            selected=[(c,b) for c in board['cues'] for b in c['blocks']
                      if b['kind']=='math' and not b.get('prewritten')]
        for cue, block in selected:
            key=block.get('id') or f'{cue["id"]}:{block["action"] + 1}'
            ink=by_action.get((cue['id'],block['action']),[])
            when=max((s['end'] for s in ink),default=cues[cue['id']]['end'])
            event('formula','核心板书写完',when,cue['id'],
                  [dict(id=key,display=block.get('display',key),strokes=ink)])
        for cue_id, cue in cues.items():
            for label in labels[cue_id]:
                when,precision=timing(cue,label.get('first_use_at','end'))
                event('spoken-reference','口播首次引用图中标记',when,cue_id,
                      [target(label['action_id'])],precision)
        for cue_id, step in declared[pid]:
            if cue_id in cues:
                phrase=step.get('spoken_anchor')
                at={'word':phrase} if phrase else 'start'
                when,precision=timing(cues[cue_id],at)
                event('spoken-reference','口播引用推导依据',when,cue_id,
                      [target(key) for key in step['requires_visible']],precision)

        for row in [*layout.get('checkpoints',[]),*layout.get('visual_checkpoints',[])]:
            cue=cues.get(row.get('cue')) if isinstance(row,dict) else None
            if cue is None or not isinstance(row.get('visible',[]),list) or any(
                    not isinstance(key,str) or not key for key in row.get('visible',[])):
                raise ValueError(f'{pid}: 视觉核对点须提供本页 cue 和有效的 visible 动作 ID 列表。')
            state=row.get('state')
            if state is not None and (not isinstance(state,str) or not state.strip()):
                raise ValueError(f'{pid}: 视觉核对点的 state 须写成简短文字。')
            if not state and not row.get('visible'):
                raise ValueError(f'{pid}: 视觉核对点须指定物理状态或要看到的动作。')
            when,precision=timing(cue,row.get('at','end'))
            event('state' if state else 'spoken-reference',state or '教案规定的同屏板书',
                  when,cue['id'],[target(key) for key in row.get('visible',[])],precision)

        for row in (page.get('scene_tracks') or {}).get('events',[]):
            if row['from']==row['to']:
                continue
            for phase,name in (('start','开始'),('end','完成')):
                at=row[phase]
                cue_id=row.get('cue_id') if phase=='start' else (row.get('until') or {}).get('cue_id')
                event('state',f'{row["id"]} · {name}',at,cue_id)
        if model:=page.get('demonstration'):
            for i, segment in enumerate(model.get('segments') or [model],1):
                for key,name in (('start','开始'),('stop','结束')):
                    event('state',f'物理演示第 {i} 段 · {name}',segment[key])
            for key,name in (('vector_start','辅助矢量出现'),):
                if key in model:
                    event('state',name,model[key])
        for sample in layout.get('motion_boxes',[]):
            cue=cues[sample['cue']]
            when=cue['start']+float(sample.get('fraction',0))*(cue['end']-cue['start'])
            event('state','观察 '+ '、'.join(sample.get('objects',{})),when,cue['id'])
        if board.get('native_scenes') and not any(row['kind']=='state' and row['page']==pid for row in outputs):
            for when,description in ((0,'首帧'),(page['duration']/2,'中段'),(page['duration'],'尾帧')):
                event('native-review','原生动画 '+description,when)
    return sorted(outputs,key=lambda row:(row['time'],row['page']))


def ink_pixels(image, page, strokes, time):
    """Compare centreline samples with contrast in the decoded MP4 frame."""
    from board_flow import stroke_at
    from course import portion
    from layout import focus_state

    focus=focus_state(page,time)
    zoom=focus['zoom']
    cx,cy=focus['center']
    sx,sy=image.width/1280,image.height/720
    pixels=image.load()
    stroke_scores=[]
    for source in strokes:
        stroke=stroke_at(page,source,time)
        rgb=[int(stroke['color'][i:i+2],16) for i in (1,3,5)]
        if all(channel>180 for channel in rgb):
            continue
        radius=min(5,max(1,math.ceil(stroke['width']*zoom*sx/2)))
        reach=radius+max(2,round(4*sx))
        offsets=range(-radius,radius+1)
        points=set()
        for fraction in (.10,.30,.50,.70,.90):
            x,y=portion(stroke['points'],fraction)[-1]
            points.add((round((cx+(x-cx)*zoom)*sx),round((cy+(y-cy)*zoom)*sy)))
        hits=tests=0
        for x,y in points:
            if not reach<=x<image.width-reach or not reach<=y<image.height-reach:
                continue
            outer=[pixels[x+dx,y+dy] for dx,dy in ((reach,0),(0,reach),(-reach,0),(0,-reach))]
            def distance(pixel):
                return sum(abs(a-b) for a,b in zip(pixel,rgb))
            if max(map(distance,outer))<170:
                continue  # a dark background cannot establish which mark is present
            tests+=1
            hits+=any(distance(pixels[x+dx,y+dy])<=155 for dx in offsets for dy in offsets)
        if tests:
            stroke_scores.append((hits,tests))
    hits=sum(h for h,_ in stroke_scores)
    count=sum(n for _,n in stroke_scores)
    score=hits/count if count else 0
    absent=sum(h==0 for h,_ in stroke_scores)
    enough=count>=4
    if enough and hits==0:
        status='absent'
    elif enough and score>=.75 and not absent:
        status='present'
    else:
        status='review'
    return dict(status=status,matched=hits,observed=count,missing_strokes=absent)


def extract_visual(video, metadata, timeline, points, folder, media_sha, timeline_sha):
    """Decode the frame at or immediately after each visual node exactly once."""
    from PIL import Image
    from board_flow import complete
    from handout_bundle import digest

    fps=metadata['fps']
    pages={p['id']:p for p in timeline['pages']}
    frames={}
    rows=[]
    folder=Path(folder)
    (folder/'frames').mkdir(parents=True,exist_ok=True)
    cursor=0
    bounds={}
    for page in timeline['pages']:
        count=page.get('frames',round(page['duration']*fps))
        bounds[page['id']]=(cursor,cursor+count-1)
        cursor+=count
    renderers={page['id']:page.get('native_scenes',{}) for page in timeline['pages']}
    for point in points:
        page=pages[point['page']]
        first,last=bounds[point['page']]
        frame=math.ceil((page['start']+point['local_time'])*fps-1e-7)
        in_range=first<=frame<=last
        frame=max(first,min(frame,last))
        time=frame/fps
        local=time-page['start']
        raw=folder/'frames'/f'{frame:07d}.png'
        if frame not in frames:
            with tempfile.TemporaryDirectory(dir=folder) as tmp:
                candidate=Path(tmp)/'sample.png'
                seek=max(0,(frame-.2)/fps)
                subprocess.run(['ffmpeg','-nostdin','-v','error','-ss',f'{seek:.9f}','-i',str(video),
                                '-map',f'0:{metadata["video_stream_index"]}','-frames:v','1',
                                '-update','1',str(candidate)],check=True)
                if not candidate.is_file():
                    raise ValueError(f'无法从指定成片抽取第 {frame} 帧。')
                candidate.replace(raw)
            frames[frame]=digest(raw)
        targets=[]
        native=renderers[point['page']].get('manim')
        with Image.open(raw) as image:
            image=image.convert('RGB')
            for target in point['targets']:
                ink=target['strokes']
                if not complete(ink,point['local_time']):
                    status='timeline-review' if ink and point['precision']=='estimated-word' else 'timeline-missing'
                    evidence=dict(status=status)
                elif not in_range:
                    evidence=dict(status='frame-outside-page')
                elif not complete(ink,local):
                    status='frame-outside-page'
                    evidence=dict(status=status)
                elif native and not native.get('geometry_only'):
                    evidence=dict(status='native-review')
                else:
                    evidence=ink_pixels(image,{**page,'camera':'static'} if native else page,ink,local)
                targets.append({k:v for k,v in target.items() if k!='strokes'}|evidence)
        rows.append({k:v for k,v in point.items() if k not in ('targets','local_time')}|
                    dict(frame=frame,frame_seconds=round(time,4),targets=targets,
                         image=raw.relative_to(folder).as_posix(),image_sha256=frames[frame],
                         requested_frame_available=in_range))
    return dict(schema=VISUAL_SCHEMA,mp4_sha256=media_sha,timeline_sha256=timeline_sha,
                frames=len(frames),rows=rows)


def visual_html(report):
    from html import escape
    import json

    def display(value):
        return str(value) if isinstance(value,str) else json.dumps(value,ensure_ascii=False)
    statuses={'present':'检测到笔迹','absent':'画面未检测到笔迹','review':'笔迹证据不足，复看',
              'timeline-missing':'时间轴缺笔迹','timeline-review':'词锚为估算，复听复看',
              'frame-outside-page':'落笔完成后无同页视频帧','native-review':'原生场景，复看'}
    page=['<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>视觉关键帧核对表</title>',
          '<style>body{font:16px/1.55 system-ui;margin:2rem auto;max-width:1140px;padding:0 1rem;color:#23342c}'
          'table{border-collapse:collapse;width:100%}th,td{text-align:left;border-bottom:1px solid #cad6cc;padding:.7rem;vertical-align:top}'
          'img{width:min(22rem,30vw);height:auto}.absent,.timeline-missing,.frame-outside-page{color:#9c2823}small{color:#435b4e}</style>',
          '<h1>视觉关键帧核对表</h1>',
          f'<p>成片 SHA-256 <code>{report["mp4_sha256"]}</code><br>时间轴 SHA-256 <code>{report["timeline_sha256"]}</code></p>',
          '<table><thead><tr><th>成片时间</th><th>当前口播</th><th>画面应有的内容</th><th>关键帧</th></tr></thead><tbody>']
    for row in report['rows']:
        targets='<br>'.join(f'<span class="{t["status"]}">{escape(display(t["display"]))} · {statuses[t["status"]]}</span>'
                            for t in row['targets'])
        minutes,seconds=divmod(row['frame_seconds'],60)
        image=row['image']
        description=escape(row['title'])
        page.append(f'<tr><td>{int(minutes):02d}:{seconds:06.3f}<br><small>{escape(row["page"])}</small></td>'
                    f'<td>{escape(row["text"])}</td><td>{description}<br>{targets}</td>'
                    f'<td><a href="{image}"><img src="{image}" loading="lazy" alt="{description}"></a></td></tr>')
    return '\n'.join([*page,'</tbody></table></html>'])


def visual_review(project, video, metadata, lesson, compiled, timeline, *, preview=False):
    from handout_bundle import digest
    from production_workflow import save

    project=Path(project).resolve()
    video=Path(video).resolve()
    media_sha=digest(video)
    timeline_path=project/('draft-preview-timeline.json' if preview else 'timeline.json')
    timeline_sha=digest(timeline_path)
    relative=Path('review-video')/'visual-keyframes'/f'{media_sha[:16]}-{timeline_sha[:16]}'
    folder=project/relative
    report=extract_visual(video,metadata,timeline,visual_points(lesson,timeline['pages'],compiled),
                          folder,media_sha,timeline_sha)
    if digest(video)!=media_sha or digest(timeline_path)!=timeline_sha:
        raise ValueError('成片或时间轴在关键帧抽取期间改变，请重新复查。')
    report['html']=(relative/'视觉关键帧核对表.html').as_posix()
    report['counts']={}
    for row in report['rows']:
        for t in row['targets']:
            count=report['counts']
            count[t['status']]=count.get(t['status'],0)+1
    from tempfile import NamedTemporaryFile
    import os
    with NamedTemporaryFile(mode='w',encoding='utf-8',dir=folder,delete=False) as out:
        out.write(visual_html(report))
    os.replace(out.name,project/report['html'])
    report['html_sha256']=digest(project/report['html'])
    save(project/('review-video/preview-keyframes.json' if preview else VISUAL_RECEIPT),report)
    return report


def current_visual(project, media_sha, timeline_sha, *, preview=False):
    from production_workflow import read
    from handout_bundle import digest

    directory=Path(project)
    report=read(directory/('review-video/preview-keyframes.json' if preview else VISUAL_RECEIPT))
    if (report.get('schema')!=VISUAL_SCHEMA or report.get('mp4_sha256')!=media_sha
            or report.get('timeline_sha256')!=timeline_sha):
        return None
    html=directory/report.get('html','')
    if not html.is_file() or digest(html)!=report.get('html_sha256'):
        return None
    images={html.parent/row['image']:row.get('image_sha256') for row in report['rows']}
    if any(not path.is_file() or digest(path)!=sha for path,sha in images.items()):
        return None
    return report


def collect_visual(project, video, lesson, compiled, timeline, *, preview=False):
    """Run automatically at export, and on the exact MP4 selected for step 7."""
    from handout_bundle import digest

    media_sha=digest(Path(video))
    timeline_sha=digest(Path(project)/('draft-preview-timeline.json' if preview else 'timeline.json'))
    if cached:=current_visual(project,media_sha,timeline_sha,preview=preview):
        return cached
    return visual_review(project,video,probe(video),lesson,compiled,timeline,preview=preview)


def visual_summary(report):
    return {'html':report['html'],'receipt':VISUAL_RECEIPT,'frames':report['frames'],
            'nodes':len(report['rows']),'counts':report['counts'],
            'mp4_sha256':report['mp4_sha256'],'timeline_sha256':report['timeline_sha256']}
