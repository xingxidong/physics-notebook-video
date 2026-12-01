"""Check what students can actually see at the moments it is used."""
from collections import defaultdict
import math

from board_flow import bounds, complete, references, stroke_at, visible
from concept_units import stage_anchors


def overlap(a,b):
    return min(a[2],b[2])-max(a[0],b[0])>0 and min(a[3],b[3])-max(a[1],b[1])>0


def hits_segment(a,b,box):
    start,end=0.,1.
    for x,y,lower,upper in zip(a,b,box[:2],box[2:]):
        shift=y-x
        if not shift:
            if not lower<=x<=upper:
                return False
            continue
        enter,leave=sorted(((lower-x)/shift,(upper-x)/shift))
        start,end=max(start,enter),min(end,leave)
        if start>end:
            return False
    return True



def ink_actions(page):
    groups=defaultdict(list)
    for stroke in page.get('strokes', []):
        key=(stroke.get('cue'),stroke.get('source_action',stroke.get('action')),
             stroke.get('board_id'),stroke.get('origin_cue'))
        groups[key].append(stroke)
    return list(groups.values())


def rect_box(rect):
    x,y,w,h=rect
    return [x,y,x+w,y+h]


def contains(outer, inner):
    return all(a <= b for a,b in zip(outer[:2],inner[:2])) and all(
        a >= b for a,b in zip(outer[2:],inner[2:]))


def runtime_issues(timeline, engine=None):
    """Hard checks shared by review, full render and cache hits."""
    from step_review import pen_conflicts

    errors=pen_conflicts(timeline)
    seen=set()
    written={}
    for page in timeline['pages']:
        page_id=page['id']
        start=page.get('start',0)
        cues={cue['id']:cue for cue in page.get('cues',[])}
        lock=page.get('persistent_lock') or {}
        ids=set(lock.get('action_ids',[]))
        rect=rect_box(lock['rect']) if lock else None
        limit=cues.get(lock.get('through_cue'),{}).get('end',page.get('duration',0))
        previous=written.setdefault(lock.get('id'),{}) if lock else {}
        def issue(code, cue, time, elements, message):
            identity=(code,page_id,tuple(elements))
            if identity in seen:
                return
            seen.add(identity)
            spoken=cues.get(cue,{})
            errors.append(dict(code=code,severity='error',page=page_id,cue=cue,
                               text=spoken.get('tts',spoken.get('text','')),
                               time=round(start+max(0,time),3),elements=elements,message=message))
        def name(stroke):
            return stroke.get('board_id') or f"{stroke.get('cue') or 'carry'}:{stroke['action']}"
        for row in page.get('board_clears',[]):
            if lock and 'persistent' in row['zones']:
                issue('persistent-clear',row['cue'],row['time'],[lock['id']],
                      f'{page_id}/{row["cue"]} 清屏涉及常驻锁区 {lock["id"]}。')
            protected=[key for key in row.get('protected',[]) if key!='persistent']
            if protected:
                issue('scratch-protected',row['cue'],row['time'],protected,
                      f'{page_id}/{row["cue"]} 清屏只可作用于已声明的草稿区。')
            for key in ('interrupted','outside'):
                for action in row.get(key,[]):
                    issue('scratch-'+key,row['cue'],row['time'],[action],
                          f'{page_id}/{row["cue"]} 清屏切到仍在书写或跨出草稿区的笔迹 {action}。')
        spec=(page.get('native_scenes') or {}).get(engine or 'manim',{})
        if lock and spec and not spec.get('geometry_only'):
            issue('persistent-native-layer',next(iter(cues),''),0,[lock['id']],
                  f'{page_id} 的原生场景须设置 geometry_only，由共用板书层绘制常驻式和图中标记。')
        actions=ink_actions(page)
        by_board=defaultdict(list)
        for strokes in actions:
            if strokes[0].get('board_id'):
                by_board[strokes[0]['board_id']].append(strokes)
        for key in ids:
            matches=by_board[key]
            if key in previous:
                carried=next((g for g in matches if g[0].get('carried')),[])
                if (not carried or previous[key] != [(s['points'],s['width'],s['color']) for s in carried]
                        or not complete(carried,0)):
                    issue('persistent-carry',next(iter(cues),''),0,[key],
                          f'{page_id} 翻页后未原位保留已写好的 {key}。')
            if len(matches)>1:
                issue('persistent-duplicate',next(iter(cues),''),0,[key],
                      f'{page_id} 的常驻动作 {key} 重复登记。')
            for strokes in matches:
                first=strokes[0]
                end=max(s['end'] for s in strokes)
                if (first.get('prewritten') or first.get('kind') not in ('math','text')
                        or first.get('zone')!='persistent' or first.get('follow')
                        or not contains(rect,bounds(strokes))):
                    issue('persistent-placement',first['cue'],end,[key],
                          f'{page_id} 的 {key} 须用逐笔书写固定在常驻锁区内。')
                if end>limit+.001 or not complete(strokes,limit):
                    issue('persistent-lifetime',first['cue'],min(end,limit),[key],
                          f'{page_id} 的 {key} 须在推导结束前写完并保留。')
                elif not first.get('carried'):
                    previous[key]=[(s['points'],s['width'],s['color']) for s in strokes]
        if lock.get('through_cue') in cues:
            for key in sorted(ids-previous.keys()):
                issue('persistent-missing',lock['through_cue'],limit,[key],
                      f'{page_id} 推导结束时仍缺少常驻内容 {key}。')
        entries=[]
        for strokes in actions:
            first=strokes[0]
            if not first.get('points'):
                continue
            box=bounds(strokes)
            begin=min(s['start'] for s in strokes)
            end=max(s['end'] for s in strokes)
            expires=min(s.get('visible_until',math.inf) for s in strokes)
            entries.append((begin,end,expires,box,strokes))
        entries.sort(key=lambda row:(row[0],row[1]))
        for index, (begin,end,expires,box,strokes) in enumerate(entries):
            first=strokes[0]
            key=name(first)
            if rect and key not in ids and overlap(box,rect) and begin<=limit:
                hit=first.get('kind') in ('math','text','charge') or any(
                    hits_segment(a,b,rect) for stroke in strokes for a,b in zip(stroke['points'],stroke['points'][1:]))
                if hit:
                    issue('persistent-intrusion',first['cue'],begin,[key,lock['id']],
                          f'{page_id}/{first["cue"]} 的 {key} 进入常驻锁区 {lock["id"]}。')
            if first.get('carried') or first.get('prewritten'):
                continue
            for prev_begin,_,prev_expires,prev_box,prior in entries[:index]:
                other=prior[0]
                if (other.get('kind')!='math' or prev_expires<=begin+1e-8 or expires<=prev_begin
                        or not overlap(box,prev_box) or name(other)==key and first.get('cue')==other.get('cue')):
                    continue
                text=first.get('kind') in ('text','math','charge')
                if not text and not any(hits_segment(a,b,prev_box)
                        for stroke in strokes for a,b in zip(stroke['points'],stroke['points'][1:])):
                    continue
                if not text and first.get('allow_overlap') and name(other) not in ids:
                    continue
                issue('ink-overlap',first['cue'],begin,[key,name(other)],
                      f'{page_id}/{first["cue"]} 落笔 {key} 与仍可见的公式 {name(other)} 重叠。')
        for begin,end,expires,_,strokes in entries:
            first=strokes[0]
            if not first.get('follow'):
                continue
            motion=page.get('scene_tracks',{}).get('events',[])
            tracks={row['track'] for row in first['follow'].values()}
            span=[event for event in motion if event['track'] in tracks and event['from']!=event['to']]
            if any(event['start'] < first['follow_from']-1e-8 and event['end']>begin+1e-8 for event in span):
                issue('label-moving-while-writing',first['cue'],begin,[name(first)],
                      f'{page_id}/{first["cue"]} 请先写完标记 {name(first)}，再让所标物体移动。')
            stop=min(expires,page.get('duration',end))
            fps=timeline.get('fps',24)
            candidates={first['follow_from']}
            for event in span:
                a,b=max(first['follow_from'],event['start']),min(stop,event['end'])
                if a<=b:
                    candidates.update((a,b))
                    candidates.update(i/fps for i in range(math.ceil(a*fps),math.floor(b*fps)+1))
            for time in sorted(candidates):
                if time>=stop:
                    continue
                moved=bounds([stroke_at(page,s,time) for s in strokes])
                if not contains([120,95,1200,655],moved):
                    issue('moving-label-outside',first['cue'],time,[name(first)],
                          f'{page_id} 的随动标记 {name(first)} 越出版面。')
                if rect and time<=limit and overlap(rect,moved):
                    issue('persistent-intrusion',first['cue'],time,[name(first),lock['id']],
                          f'{page_id} 的随动标记 {name(first)} 进入常驻锁区 {lock["id"]}。')
                for other_begin,_,other_expires,other_box,other in entries:
                    if other is strokes or other[0].get('kind')!='math' or not other_begin<=time<other_expires:
                        continue
                    if other[0].get('follow'):
                        other_box=bounds([stroke_at(page,s,time) for s in other])
                    if overlap(moved,other_box):
                        issue('moving-label-overlap',first['cue'],time,[name(first),name(other[0])],
                              f'{page_id} 的随动标记 {name(first)} 与公式 {name(other[0])} 重叠。')
        if rect:
            for event in page.get('focus',[]):
                if event['start']-event['transition']>limit:
                    continue
                x,y,w,h=event['rect'];cx,cy=x+w/2,y+h/2
                zoom=event['zoom']
                outer=[cx+(rect[0]-cx)*zoom,cy+(rect[1]-cy)*zoom,
                       cx+(rect[2]-cx)*zoom,cy+(rect[3]-cy)*zoom]
                if not contains([0,0,1280,720],outer):
                    issue('persistent-camera',next((k for k,c in cues.items() if c['start']<=event['start']<=c['end']), ''),
                          event['start'],[lock['id']],f'{page_id} 镜头聚焦会切掉常驻锁区。')
            for sample in page.get('layout',{}).get('motion_boxes',[]):
                cue=cues.get(sample.get('cue'))
                if not cue:
                    continue
                time=cue['start']+float(sample.get('fraction',0))*(cue['end']-cue['start'])
                if time<=limit:
                    for key,box in sample.get('objects',{}).items():
                        if (isinstance(box,list) and len(box)==4
                                and all(isinstance(v,(int,float)) and math.isfinite(v) for v in box)
                                and overlap(box,rect)):
                            issue('persistent-motion',cue['id'],time,[key,lock['id']],
                                  f'{page_id} 动画对象 {key} 进入常驻锁区 {lock["id"]}。')
            if model:=page.get('demonstration'):
                from models import strokes as model_strokes
                a,b=max(0,model['start']),min(limit,model['stop'])
                times={0.0,limit, min(limit,max(0,model.get('vector_start',0)))}
                if a<=b:
                    fps=timeline.get('fps',24)
                    times.update(i/fps for i in range(math.ceil(a*fps),math.floor(b*fps)+1))
                for time in sorted(times):
                    if any(overlap(bounds([s]),rect) and any(hits_segment(a,b,rect)
                           for a,b in zip(s['points'],s['points'][1:])) for s in model_strokes(model,time)):
                        cue=next((c['id'] for c in cues.values() if c['start']<=time<=c['end']),'')
                        issue('persistent-motion',cue,time,['demonstration',lock['id']],
                              f'{page_id} 动画进入常驻锁区 {lock["id"]}。')
                        break
    return sorted(errors,key=lambda r:(r['time'],r['page'],r['code']))

def check(lesson,pages,timeline):
    from course import anchor
    from models import strokes as motion_strokes

    prepared={page['id']:page for page in timeline['pages']}
    source={page['id']:page for page in pages}
    managed=set(source)
    cues={cue['id']:(p,cue) for p in timeline['pages'] for cue in p['cues']}
    hard=runtime_issues(timeline)
    warnings, checkpoints = list(hard), []
    pending=defaultdict(list)

    for unit in lesson.get('concept_units',[]):
        for question in unit.get('questions',[]):
            pending[question['answer_cue']].append(('question-before-answer','start',question['action_ids']))
        for label in unit.get('scene_labels',[]):
            pending[label['first_use_cue']].append(('label-at-use',label.get('first_use_at','end'),[label['action_id']]))
    units_by_point={key:unit for unit in lesson.get('concept_units',[]) for key in unit.get('knowledge_point_ids',[])}
    for point in lesson.get('knowledge_points',[]):
        unit=units_by_point.get(point['id'])
        if not unit or point['page_id'] not in managed:
            continue
        page=prepared[point['page_id']]
        ids=point['statement_action_ids']+point.get('formula_action_ids',[])
        if point.get('name_action_id'):
            ids=ids+[point['name_action_id']]
        # An application on a later page may legitimately use a different diagram.
        cue_id=next((cue for purpose, cue in stage_anchors(unit)
                     if purpose == 'apply' and isinstance(cue, str)), None)
        if cue_id not in cues or cues[cue_id][0]['id']!=page['id']:
            cue_id=page['cues'][-1]['id']
            pending[cue_id].append(('complete-conclusion','end',ids))
        else:
            pending[cue_id].append(('complete-conclusion','start',ids))

    closure=lesson.get('closure')
    if isinstance(closure,dict):
        recap=closure.get('recap_cues')
        visible=closure.get('visible_action_ids')
        if isinstance(recap,list) and recap and isinstance(visible,list) and visible:
            # A closing narration is useful only when it refers to work students
            # can still see.  Check the first recap sentence, before it begins.
            pending[recap[0]].append(('lesson-closure','start',visible))

    for page_id in managed:
        page=prepared[page_id]
        board=source[page_id]
        layout=board.get('layout',{})
        record_cues={c['id']:c for c in page['cues']}
        for item in layout.get('checkpoints',[]):
            if not isinstance(item,dict) or item.get('cue') not in record_cues or not isinstance(item.get('visible'),list):
                raise ValueError(f'{page_id}: layout.checkpoints 需要本页 cue 和 visible ID 列表。')
            pending[item['cue']].append(('planned-board',item.get('at','end'),item['visible']))

        strokes_by_id=defaultdict(list)
        for stroke in page['strokes']:
            for key in (stroke.get('board_id'),stroke.get('board_group'),stroke.get('component_id')):
                if key:
                    strokes_by_id[key].append(stroke)
        for cue_id,cue in record_cues.items():
            for code,at,ids in pending.get(cue_id,[]):
                if at in ('start','end'):
                    when=cue[at]
                else:
                    duration=cue['end']-cue['start']
                    offset,_=anchor(at,cue,{'duration':duration,'words':cue.get('words',[])})
                    when=cue['start']+offset
                missing=[key for key in ids if not complete(strokes_by_id.get(key,[]),when)]
                item={'code':code,'page':page_id,'cue':cue_id,'time':round(page['start']+when,3),
                      'local_time':round(when,3),'missing':missing,'visible':ids}
                checkpoints.append(item)
                if missing:
                    warnings.append({**item,'message':f'{page_id} / {cue_id} 此时须呈现：{", ".join(missing)}。'})

        groups=defaultdict(list)
        for event in page['strokes']:
            groups[(event['cue'],event['action'])].append(event)
        label_blocks=[]
        for cue in board['cues']:
            for block in cue['blocks']:
                if block['kind'] in ('text','math') and not block.get('allow_overlap'):
                    drawn=groups[(cue['id'],block['action'])]
                    if drawn:
                        label_blocks.append((block,drawn,bounds(drawn)))
        label_blocks.extend((block,[{'end':0}],bounds(block['strokes']))
                            for block in board.get('carry_blocks',[])
                            if block['kind'] in ('text','math') and not block.get('allow_overlap'))
        motion=page.get('demonstration')
        witnessed=set()
        if motion:
            times={motion['start'],motion['stop'],motion['vector_start']}
            for segment in motion.get('segments',[]):
                times.update((segment['start'],segment['stop']))
            count=max(1,int((motion['stop']-motion['start'])*4))
            times.update(motion['start']+(motion['stop']-motion['start'])*i/count for i in range(count+1))
            for time in sorted(times):
                pieces=motion_strokes(motion,time)
                for block,drawn,box in label_blocks:
                    key=(block.get('id') or id(block),'motion-label')
                    if key in witnessed or min(s['end'] for s in drawn)>time:
                        continue
                    if any(overlap(bounds([piece]),box) and any(hits_segment(a,b,box)
                           for a,b in zip(piece['points'],piece['points'][1:])) for piece in pieces):
                        witnessed.add(key)
                        warnings.append({'code':'motion-label','page':page_id,'time':round(page['start']+time,3),
                                         'message':f'{page_id} 运动图经过板书 {block.get("id") or block["action"]}。'})

        # Custom scenes can export time-stamped object bounds from their preview.
        # Each sample carries the objects' measured [x1,y1,x2,y2] boxes.
        for sample in layout.get('motion_boxes',[]):
            if not isinstance(sample,dict) or sample.get('cue') not in record_cues or not isinstance(sample.get('objects'),dict):
                raise ValueError(f'{page_id}: motion_boxes 须列出本页 cue 和 objects。')
            cue=record_cues[sample['cue']]
            fraction=float(sample.get('fraction',0))
            boxes=sample['objects']
            if not 0<=fraction<=1 or any(not isinstance(b,list) or len(b)!=4 or
                       any(isinstance(v,bool) or not isinstance(v,(int,float)) or not math.isfinite(v) for v in b)
                       or not (b[0]<b[2] and b[1]<b[3])
                       for b in boxes.values()):
                raise ValueError(f'{page_id}: motion_boxes 需要 0..1 的 fraction 和有效边界。')
            time=cue['start']+fraction*(cue['end']-cue['start'])
            def finding(code,message):
                warnings.append({'code':code,'page':page_id,'cue':cue['id'],'time':round(page['start']+time,3),
                                 'message':f'{page_id} {message}'})
            for pair in sample.get('disjoint',[]):
                if not isinstance(pair,list) or len(pair)!=2 or any(name not in boxes for name in pair):
                    raise ValueError(f'{page_id}: disjoint 中须引用两个对象。')
                if overlap(boxes[pair[0]],boxes[pair[1]]):
                    finding('motion-penetration',f'「{pair[0]}」与「{pair[1]}」的边界重叠，请核对真实接触。')
            for name,box in boxes.items():
                for block,drawn,label_box in label_blocks:
                    if references(block).intersection(sample.get('label_allow',[])):
                        continue
                    if min(s['end'] for s in drawn)<=time and overlap(box,label_box):
                        finding('motion-label',f'「{name}」挡住板书 {block.get("id") or block["action"]}。')

    from step_review import inspect as inspect_steps
    issues, evidence = inspect_steps(lesson,timeline)
    warnings.extend(i for i in issues if i['code']!='parallel-formulas')
    order=lambda item:(item['time'],item['page'],item['code'])
    coverage=[{'page':p['id'],
               'visibility_checkpoints':sum(c['page']==p['id'] for c in checkpoints),
               'motion_geometry':('sampled-model' if prepared[p['id']].get('demonstration')
                                  else 'sampled-boxes' if p.get('layout',{}).get('motion_boxes')
                                  else 'needs-viewing' if p.get('native_scenes') else 'none')}
              for p in pages]
    return {'status':'attention' if warnings else 'pass' if managed else 'not_applicable',
            'timing':'estimated' if timeline.get('draft') else 'measured',
            'errors':hard,'derivation_evidence':evidence,'managed_pages':len(managed),'checkpoints':sorted(checkpoints,key=order),
            'coverage':coverage,
            'warnings':sorted(warnings,key=order)}
