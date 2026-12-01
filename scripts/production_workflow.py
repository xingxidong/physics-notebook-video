"""Resume from current evidence, scope revisions and audition changed sentences in the shipped media."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import tempfile

from course import digest
from handout_bundle import digest as file_hash
from lesson_review import fingerprint
from step_review import steps


def read(path):
    return json.loads(path.read_text()) if path.is_file() else {}


def save(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent,mode='w',encoding='utf-8',delete=False) as stream:
        json.dump(value,stream,indent=2,ensure_ascii=False)
    os.replace(stream.name,path)


def effective(project):
    from speech_plan import apply
    from term_inventory import apply as terms
    lesson,meta=apply(project,read(project/'lesson.json'))
    lesson['_speech_plan_meta']=meta
    return terms(project,lesson)


def cue_rows(lesson):
    return [(p.get('id',f'p{i:02d}'),{'id':p.get('id',f'p{i:02d}')+f'-c{j:02d}',**c})
            for i,p in enumerate(lesson['pages'],1) for j,c in enumerate(p['cues'],1)]


def signature(lesson,project=None):
    from lesson_review import dependency_hashes
    return {'cues':{p+'/'+c['id']:digest(c) for p,c in cue_rows(lesson)},
            'conventions':deepcopy(lesson.get('conventions',{})), 'voice':digest(lesson.get('speech',{})),
            'steps':{pid+'/'+s['id']:digest(s) for pid,s in steps(lesson)},
            'globals':digest({k:v for k,v in lesson.items() if k not in
                             ('pages','speech','conventions','_speech_plan_meta','_term_inventory')}),
            'page_settings':{p.get('id',f'p{i:02d}'):digest({k:v for k,v in p.items() if k not in ('cues','derivation_steps')})
                             for i,p in enumerate(lesson['pages'],1)},
            'dependencies':dependency_hashes(project,lesson) if project is not None else {}}


def windows(timeline):
    return {p['id']+'/'+c['id']:(p['start']+c['start'],p['start']+c['end'])
            for p in timeline.get('pages',[]) for c in p['cues']}


def checkpoint(project, lesson, timeline, media, *, render_result=None):
    current=effective(project)
    if timeline.get('draft') or timeline.get('lesson_sha256')!=digest(current):
        raise ValueError('成片与课程源的时间轴不一致。')
    evidence={**signature(current,project),'source':fingerprint(project,current),
              'timeline':file_hash(project/'timeline.json'), 'windows':windows(timeline),
              'media':file_hash(media), 'file':media.name}
    if render_result is not None:
        if (render_result['mp4_sha256']!=evidence['media']
                or render_result['timeline_sha256']!=evidence['timeline']):
            raise ValueError('分段导出报告与当前 MP4 或时间轴不符。')
        evidence['segment_export']={k:render_result[k] for k in (
            'video_new','video_reused','profile_sha256','frames','audio_sample_rate')}
    from revision_ledger import bind_export
    bind_export(project,timeline,media)
    save(project/'production-baseline.json',evidence)


def status(project):
    from lesson_review import current_review,require
    lesson=effective(project)
    from classroom_workflow import duration_difference, enabled, require_active, require_packet
    packet=None
    if enabled(lesson):
        try:
            require_active(project,lesson)
        except ValueError as exc:
            return {'stage':'start-workflow','next':'start-workflow','kind':lesson.get('kind'),
                    'wait_for_user':False,'reason':str(exc)}
    source=fingerprint(project,lesson)
    image=read(project/'input-manifest.json')
    if image.get('image_intake',{}).get('status')=='awaiting_transcription' and not image.get('recognition_reviewed'):
        return {'stage':'image-recognition','next':'import-recognition','source':source,
                'kind':lesson.get('kind'),'wait_for_user':False,
                'reason':'先按原图录入整道题的 LaTeX、条件、物理过程和待求量。'}
    out={'kind':lesson.get('kind'),'source':source,'next':'review-plan','stage':'prepare','wait_for_user':False}
    if lesson.get('review_required'):
        try:
            plan=current_review(project,lesson)
        except ValueError as exc:
            return {**out,'reason':str(exc)}
        try:
            packet=require(project,lesson)
        except ValueError as exc:
            if enabled(lesson):
                try:
                    require_packet(project,lesson,plan,allow_pending=True)
                except (ValueError, OSError, KeyError) as packet_error:
                    return {**out,'stage':'prepare-review-packet','next':'review-packet','reason':str(packet_error)}
                if any(plan.get(key) for key in ('teaching_errors','warnings','quality_errors')):
                    return {**out,'reason':'完成教案的教学与排版检查，再提交确认。'}
            return {**out,'stage':'awaiting-review','next':'approve-plan','wait_for_user':True,'reason':str(exc)}
    base=read(project/'production-baseline.json')
    timeline=project/'timeline.json'
    timed=read(timeline)
    measured=(not timed.get('draft') and timed.get('lesson_sha256')==digest(lesson)
              and (not lesson.get('review_required') or timed.get('review_sha256')==source))
    if not measured:
        from trial_review import require_target_voice
        try:
            require_target_voice(project,lesson.get('speech',{}))
        except (ValueError, OSError, KeyError) as exc:
            return {**out,'stage':'voice-trial-needed','next':'voice_trials.py run / review','reason':str(exc)}
        return {**out,'stage':'approved' if lesson.get('review_required') else 'legacy-source','next':'build --video'}
    video=project/base.get('file','video.mp4')
    if not (video.is_file() and base.get('source')==source and base.get('timeline')==file_hash(timeline)
            and base.get('media')==file_hash(video)):
        return {**out,'stage':'timed','next':'render','reason':'成片与当前时间轴尚缺相符的导出记录。'}
    from revision_ledger import coverage as revision_coverage
    repair, pending=revision_coverage(project)
    if pending:
        return {**out,'stage':'revision-incomplete','next':('revise --occurrence' if any(row.get('status')=='needs_rerecord' for row in pending)
                        else 'repair-reel / apply-review'),
                'revision_coverage':repair,'pending_occurrences':pending}
    qa=read(project/'quality-report.json')
    checked=Path(qa.get('coverage',{}).get('media',{}).get('file','video.mp4'))
    if not checked.is_absolute():checked=project/checked
    if (qa.get('stage')!='final' or qa.get('source_sha256')!=source
            or not checked.is_file() or qa.get('media_sha256')!=repair.get('mp4_sha256',base['media'])
            or qa.get('media_sha256')!=file_hash(checked)):
        return {**out,'stage':'rendered','next':'quality-check --stage final'}
    from handout_bundle import main_source,verified
    if main_source(project,lesson) and not verified(project,lesson):
        return {**out,'stage':'handout-stale','next':'handout-pack'}
    from final_review import author_state, require as require_final
    delivery=read(project/'delivery-files.json')
    if delivery.get('status')=='reviewed':
        try:
            require_final(project,lesson,checked)
            return {**out,'stage':'delivered','next':None,'baseline':base['media']}
        except ValueError:
            pass
    measured=qa.get('coverage',{}).get('media',{}).get('duration_seconds')
    if packet and measured and duration_difference(packet['estimated_seconds'],measured):
        return {**out,'stage':'duration-replan',
                'reason':'先按实录时长调整教学内容或编排，再准备整套材料送审。',
                'estimated_seconds':packet['estimated_seconds'],'measured_seconds':measured}
    finalize='finalize' if checked==project/'video.mp4' else 'finalize --video-file '+str(checked)
    listening_checks={'final-terms-unchecked','final-tones-unchecked','speech-context-pending'}
    needs_revision=any(f['severity']=='error' and f.get('code') not in listening_checks for f in qa['findings'])
    if qa['status']=='reviewed' and qa.get('review_binding'):
        state=author_state(project,qa['review_binding'])
        action={'accepted':finalize,'changes-requested':'revise','ready-to-submit':'submit-final',
                'awaiting-author':'approve-final'}[state]
        return {**out,'stage':state,'next':action,'wait_for_user':state=='awaiting-author','baseline':base['media']}
    return {**out,'stage':qa['status'],'next':'revise' if needs_revision else 'review-final',
            'manual_review':qa.get('manual_review',{}),'baseline':base['media']}


STEP_NAMES=('自我强化','备课','降低 AI 味','审教案','正式配音','合成','审成片','人工审核与交付')
NEXT_LANGUAGE={
    'import-recognition':'识别原图里的完整题面、条件和待求量，再导入 LaTeX 识别稿。',
    'start-workflow':'开始备课，先扫描自我成长包。','review-plan':'检查并生成当前教案。',
    'review-packet':'整理整套教案材料并导出审阅台。','approve-plan':'把当前教案审阅台交给作者确认。',
    'voice_trials.py run / review':'为当前课程生成或复核试音。',
    'build --video':'按已批准的试音开始正式配音并合成。','render':'按实录时间轴合成当前视频。',
    'quality-check --stage final':'复查当前成片。','repair-reel / apply-review':'打开改动处试听清单，逐条处理并回填实际结论。',
    'revise --occurrence':'整段复录剩余的错音，再从新版成片核对。',
    'handout-pack':'用当前 LaTeX/TikZ 重新生成学生讲义。',
    'review-final':'从同一版成片完成制作端逐项复查。','revise':'处理当前报告中的阻断项，再重新导出并复查。',
    'submit-final':'导出成片审阅台并提交给作者。',
    'approve-final':'等作者对这版明确回复「可以了」。','finalize':'交付作者确认的成片、讲义与源码。',
}
STEPS={
    'start-workflow':1,'image-recognition':2,'duration-replan':2,'awaiting-review':4,'prepare-review-packet':4,
    'approved':5,'legacy-source':5,'timed':6,'rendered':7,'revision-incomplete':7,'blocked':7,
    'needs_revision':7,'ready_for_review':7,'reviewed':7,'handout-stale':7,'ready-to-submit':8,
    'awaiting-author':8,'accepted':8,'delivered':8,'changes-requested':8,
}


def refresh_status(project, *, operation='', failure=None):
    """Publish the current checkpoints and gate evidence without changing them."""
    from datetime import datetime, timedelta, timezone
    from revision_ledger import coverage as revision_coverage
    from video_quality import current_visual

    root=Path(project).expanduser().resolve()
    if not root.is_dir() or not any((root/name).is_file() for name in (
            'lesson.json','input-manifest.json','classroom-start.json','team-plan.json')):
        return None
    issues=[]
    def load(name):
        try:
            data=read(root/name)
            if not isinstance(data,dict):
                raise ValueError
            return data
        except (OSError,ValueError):
            issues.append(f'{name} 无法读取')
            return {}
    lesson=load('lesson.json')
    baseline=load('production-baseline.json')
    ledger=load('revision_ledger.json')
    timeline=load('timeline.json')
    review=load('review-plan.json')
    approval=load('review-approval.json')
    language=load('classroom-language-review.json')
    qa=load('quality-report.json')
    try:
        state=status(root) if lesson else {'stage':'prepare','next':'review-plan'}
    except (ValueError,OSError,KeyError,TypeError,AttributeError) as exc:
        state={'stage':'unverified','reason':str(exc),'next':'status'}
    media_fn=ledger.get('file') or baseline.get('file')
    expected=ledger.get('mp4_sha256') or baseline.get('media')
    file=root/media_fn if media_fn else None
    actual=file_hash(file) if expected and file and file.is_file() else None
    media_valid=bool(actual and actual==expected)
    time_file=root/'timeline.json'
    timed_sha=file_hash(time_file) if time_file.is_file() else None
    source=state.get('source')
    qa_valid=bool(media_valid and source and qa.get('stage')=='final' and qa.get('source_sha256')==source
                  and qa.get('media_sha256')==actual
                  and qa.get('review_binding',{}).get('timeline_sha256')==timed_sha)
    current_timing=bool(source and timed_sha and baseline.get('source')==source and baseline.get('timeline')==timed_sha)
    visual=current_visual(root,actual,timed_sha) if media_valid and current_timing else None
    _,pending=revision_coverage(root) if ledger else ({},[])
    audio_pending=sum(row.get('code')=='revision-occurrence-pending' for row in pending)
    ledger_binding=max(sum(row.get('code')!='revision-occurrence-pending' for row in pending),int(bool(media_fn and not media_valid)))
    qa_errors=[row for row in qa.get('findings',[]) if row.get('severity')=='error'] if qa_valid else []
    visual_bad=sum(any(t['status'] in ('absent','timeline-missing','frame-outside-page') for t in row.get('targets',[]))
                   for row in visual['rows']) if visual else None
    voice_status='待核对'
    voice_error=any(row.get('code')=='target-voice-unverified' for row in qa_errors)
    coverage=qa.get('coverage',{}) if qa_valid else {}
    if coverage.get('audio_preflight')=='master-bound':
        voice_status='通过'
        try:
            from trial_review import require_target_voice
            from trial_materials import fingerprint as audio_fingerprint
            _,receipt=require_target_voice(root,timeline['speech'])
            signed=timeline['target_voice']
            wav=root/'narration.wav'
            voice_error=(not all(signed.get(k)==v for k,v in receipt.items()) or not wav.is_file()
                         or file_hash(wav)!=timeline.get('narration_sha256')
                         or audio_fingerprint(load('audio-preflight.json'))!=timeline.get('audio_preflight_sha256'))
        except (ValueError,OSError,KeyError,TypeError):
            voice_error=True
    elif state.get('stage') in ('approved','legacy-source'):
        voice_status='试音已批准，待正式音轨复查'
    if voice_error:
        voice_status='阻断'
    audio_codes={'final-terms-unchecked','final-tones-unchecked','speech-context-pending',
                 'final-terms-incomplete','speech-context-incomplete','audio-duration'}
    audio_checks=[row for row in qa_errors if row.get('code') in audio_codes]
    count=audio_pending+ledger_binding+(visual_bad or 0)+int(voice_error)
    stage=state['stage']
    step=STEPS.get(stage)
    if step is None:
        if stage=='voice-trial-needed':
            step=5 if approval else 2
        else:
            step=3 if operation=='review-language' or language else 2 if lesson else 1
    passed=[]
    if (lesson.get('review_required') and source and review.get('fingerprint')==approval.get('fingerprint')==source
            and review.get('document_sha256')==approval.get('document_sha256')
            and stage not in ('start-workflow','prepare','prepare-review-packet','awaiting-review','unverified')):
        passed.append('第 4 步教案已获人工确认')
    if media_valid and timed_sha and baseline.get('timeline')==timed_sha and baseline.get('source')==source:
        passed.append('成片与当前时间轴已绑定')
    if ledger and media_valid and not audio_pending and not ledger_binding:
        passed.append('音轨修订账本覆盖率门禁通过')
    if visual_bad==0:
        passed.append('当前 MP4 的自动视觉检查通过')
    if voice_status=='通过':
        passed.append('目标音色和正式母带已核对')
    if coverage.get('handout')=='clean-xelatex-verified':
        passed.append('学生讲义 LaTeX/TikZ 编译通过')
    if stage in ('accepted','delivered'):
        passed.append('当前交付版本已获作者确认')
    def line(value):
        return ' '.join(str(value).split())[:450]
    next_action=state.get('next') or ''
    next_text=NEXT_LANGUAGE.get(next_action.split(' --video-file')[0],
             '查看当前课程状态，处理尚未完成的检查。' if next_action else '当前版本已经交付。')
    if voice_error and not state.get('wait_for_user'):
        next_text='复核当前批准试音、目标音色和母带，再重跑成片检查。'
    rows=['# 项目驾驶舱','',f'**第 {step} 步 · {STEP_NAMES[step-1]}**',
          f'当前状态 {line(stage)} · 更新于 {datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")}',
          '',f'- 绑定 MP4 {line(expected)} · {line(media_fn)} · '+('指纹一致' if media_valid else '待核对')
             if expected else '- 绑定 MP4 · 尚未登记',
          f'- 修订账本 · {audio_pending} 处待结项，{ledger_binding} 个版本绑定问题',
          f'- 视觉关键帧 · {visual_bad} 个阻断点' if visual_bad is not None else '- 视觉关键帧 · 当前版待检查',
          f'- 音色锁 · {voice_status}',f'- 上述已知阻断点 · {count} 个']
    if audio_checks:
        rows.append(f'- 当前成片另有 {len(audio_checks)} 类音轨复查待办，详见质量报告')
    if qa_valid and qa.get('manual_review',{}).get('items'):
        items=qa['manual_review']['items']
        rows.append(f'- 制作端实际复查 · {sum(i["status"]!="reviewed" for i in items)}/{len(items)} 项待完成')
    if operation:
        rows.append(f'- 最近命令 · {line(operation)} · '+('执行失败' if failure else '已结束'))
    if failure:
        rows.append(f'- 命令反馈 · {line(failure)}')
    if state.get('reason'):
        rows.append(f'- 当前原因 · {line(state["reason"])}')
    rows.extend('- '+item for item in issues)
    rows.extend(['','## 已通过门禁','',*(['- '+item for item in passed] or ['- 当前版本尚无已核验门禁。']),
                 '','## 下一步','',next_text,''])
    if next_action:
        rows.append(f'制作用命令 {line(next_action)}')
    rows.extend(['','相关报告'])
    for name in ('review_dashboard.html','quality-report.json','revision_ledger.json','review-video/visual-keyframes.json'):
        if (root/name).is_file():
            rows.append(f'- [{name}]({name})')
    target=root/'PROJECT_STATUS.md'
    with tempfile.NamedTemporaryFile(dir=root,mode='w',encoding='utf-8',delete=False) as out:
        out.write('\n'.join(rows)+'\n')
    os.replace(out.name,target)
    return target


def project_command(project, operation, callback, *args):
    """Refresh after direct CLI use, including unsuccessful commands."""
    import sys

    failure=None
    try:
        result=callback(*args)
        if isinstance(result,int) and not isinstance(result,bool) and result:
            failure=f'退出状态 {result}'
        return result
    except SystemExit as exc:
        if exc.code:
            failure=f'退出状态 {exc.code}'
        raise
    except (Exception,KeyboardInterrupt) as exc:
        failure=str(exc) or type(exc).__name__
        raise
    finally:
        if project is not None:
            try:
                refresh_status(project,operation=operation,failure=failure)
            except (OSError,ValueError,RuntimeError,ImportError,TypeError,KeyError,AttributeError) as exc:
                print(f'PROJECT_STATUS.md 未刷新：{type(exc).__name__}',file=sys.stderr)


def scope(lesson, baseline, cues=(), conventions=(),project=None):
    current=signature(lesson,project)
    all_cues=current['cues']
    order=list(all_cues)
    selected=set()
    signs=set(conventions)
    reasons=[]
    full=False
    for name in cues:
        matches=[key for key in order if key==name or key.split('/',1)[1]==name]
        if len(matches)!=1:
            raise ValueError('句子编号缺失或不唯一：'+name)
        selected.update(matches)
    if baseline:
        selected.update(key for key,value in all_cues.items() if baseline['cues'].get(key)!=value)
        if baseline.get('voice')!=digest(lesson.get('speech',{})):
            selected.update(order)
        before=baseline.get('conventions',{})
        signs.update(k for k in before.keys()|lesson.get('conventions',{}).keys()
                     if before.get(k)!=lesson.get('conventions',{}).get(k))
        if baseline.get('globals')!=current['globals']:
            full=True;reasons.append('课程参数或整体设置改变；旧基线缺少此项时重新检查。')
        if project is not None and baseline.get('dependencies')!=current['dependencies']:
            full=True;reasons.append('图源、讲义、外部录音或其他依赖文件改变。')
        changed_pages={p for p in current['page_settings'] if current['page_settings'][p]!=baseline.get('page_settings',{}).get(p)}
        selected.update(k for k in order if k.split('/',1)[0] in changed_pages)
        # Deleting a sentence creates a new join even when the remaining text is unchanged.
        previous_order=list(baseline['cues'])
        for i,key in enumerate(previous_order):
            if key not in all_cues:
                for candidates in (reversed(previous_order[:i]), iter(previous_order[i+1:])):
                    neighbor=next((k for k in candidates if k in all_cues),None)
                    if neighbor: selected.add(neighbor)
    elif not (selected or signs):
        raise ValueError('旧课没有导出基线，请指定 --cue 或 --convention。')
    if set(conventions)-lesson.get('conventions',{}).keys():
        raise ValueError('指定的物理约定不存在。')
    links={pid+'/'+s['id']:(pid,s) for pid,s in steps(lesson)}
    if full:selected.update(order)
    affected={key for key,(p,s) in links.items() if signs.intersection(s.get('uses_conventions',[]))
              or p+'/'+s['cue_id'] in selected}
    if 'steps' in baseline:
        affected.update(key for key,(_,s) in links.items() if baseline['steps'].get(key)!=digest(s))
    while True:
        children={key for key,(p,s) in links.items() if any((d if '/' in d else p+'/'+d) in affected
                  for d in s.get('depends_on',[])+s.get('upstream_steps',[]))}
        if children<=affected:
            break
        affected|=children
    annotated={k for _,s in links.values() for k in s.get('uses_conventions',[])}
    full=full or bool(signs-annotated)
    if full:
        selected.update(order)
        affected.update(links)
    selected.update(p+'/'+s['cue_id'] for k,(p,s) in links.items() if k in affected)
    paragraphs={p+'/'+c['id']:(p,c.get('speech_group')) for p,c in cue_rows(lesson) if c.get('speech_group')}
    groups={paragraphs[key] for key in selected if key in paragraphs}
    selected.update(key for key,group in paragraphs.items() if group in groups)
    changed=[key for key in order if key in selected]
    return {'changed':changed,'conventions':sorted(signs),'physics_steps':sorted(affected),
            'reasons':reasons,
            'review_entire_course':full,'removed_cues':sorted(set(baseline.get('cues',{}))-set(order)),
            'adjacent_seams':[[a,b] for a,b in zip(order,order[1:]) if a in selected or b in selected],
            'board_and_handout':[{'step':k,'diagrams':s.get('requires_visible',[]),
            'action':s['action_id'],'label':s.get('handout_label')} for k,(p,s) in links.items()
            if k in affected or p+'/'+s['cue_id'] in selected]}


def audition(project, video_file=None):
    from revision_ledger import inspected, listening_reel
    media = project/video_file if video_file else None
    ledger = inspected(project, media)
    if ledger:
        return listening_reel(project, ledger, media or project/ledger['file'])
    revision=read(project/'revision-plan.json')
    base=read(project/'production-baseline.json')
    if not revision.get('changed') or not base:
        raise ValueError('先登记改动的句子，并导出含这些修订的正式成片。')
    current=fingerprint(project,effective(project))
    if revision.get('target')!=current or base.get('source')!=current:
        raise ValueError('改动清单或成片与当前课程版本不同。')
    media=media or project/'video.mp4'
    if revision.get('previous_media')==base.get('media'):
        raise ValueError('本次修订尚无新的成片，当前文件仍是登记改动时的版本。')
    if base.get('media')!=file_hash(media) or base['timeline']!=file_hash(project/'timeline.json'):
        raise ValueError('时间轴或成片已经更换，请从同一次正式导出取样。')
    times=base['windows']
    order=list(times)
    intervals=[]
    for key in sorted(revision['changed'], key=order.index):
        i=order.index(key)
        start,end=times[key]
        if i:
            start=max(times[order[i-1]][0],times[order[i-1]][1]-.5)
        if i+1<len(order):
            end=min(times[order[i+1]][1],times[order[i+1]][0]+.5)
        if intervals and start<=intervals[-1][1]:
            intervals[-1][1]=max(end,intervals[-1][1]);intervals[-1][2].append(key)
        else:
            intervals.append([start,end,[key]])
    out=project/'revision-review'
    out.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as temp:
        temp=Path(temp)
        for i,(start,end,_) in enumerate(intervals):
            subprocess.run(['ffmpeg','-v','error','-ss',str(start),'-i',str(media),'-t',str(end-start),
                            '-vn','-ac','1','-ar','24000',str(temp/f'{i}.wav')],check=True)
        (temp/'list').write_text(''.join(f"file '{i}.wav'\n" for i in range(len(intervals))))
        subprocess.run(['ffmpeg','-v','error','-f','concat','-safe','1','-i','list','-c','copy','changes.wav'],cwd=temp,check=True)
        os.replace(temp/'changes.wav',out/'改动处试听.wav')
    old=revision.get('previous_windows',{})
    result={'media_sha256':base['media'],'source':current,'windows_in_final':intervals,
            'shifted_cues':[k for k in order if k in old and abs(times[k][0]-old[k][0])>.001],
            'file':'revision-review/改动处试听.wav'}
    save(out/'index.json',result)
    return result


def register(subs):
    for name in ('status','revise','repair-reel','handout-pack','review-revision','apply-review'):
        parser=subs.add_parser(name)
        parser.add_argument('project')
        if name=='revise':
            parser.add_argument('--cue',action='append',default=[])
            parser.add_argument('--convention',action='append',default=[])
            parser.add_argument('--letter', action='append', default=[], help='Expand this letter to every use in the lesson')
            parser.add_argument('--term', action='append', default=[], help='Expand this term to every use in the lesson')
            parser.add_argument('--occurrence', action='append', default=[], help='Expand this inventory occurrence to its full issue class')
        elif name=='repair-reel':
            parser.add_argument('--video-file', help='Select the same MP4 recorded in the revision ledger')
        elif name=='apply-review':
            parser.add_argument('--input', default='-', metavar='FILE', help='Review JSON file or - for standard input')
        elif name=='review-revision':
            parser.add_argument('--occurrence', required=True)
            parser.add_argument('--status', choices=('verified','waived'), required=True)
            parser.add_argument('--reviewer', required=True)
            parser.add_argument('--evidence', required=True)
            parser.add_argument('--reason', help='Required to waive an unchanged, actually auditioned occurrence')


def dispatch(args):
    project=Path(args.project).resolve()
    if args.command=='status':
        return status(project)
    if args.command=='repair-reel':
        return audition(project, getattr(args,'video_file',None))
    if args.command=='apply-review':
        import sys
        from revision_review import MAX_INPUT,apply,parse
        if args.input=='-':
            body=sys.stdin.read(MAX_INPUT+1)
        else:
            with Path(args.input).open(encoding='utf-8') as source:
                body=source.read(MAX_INPUT+1)
        return apply(project,parse(body))
    if args.command=='review-revision':
        from revision_ledger import review
        return review(project,args.occurrence,args.status,args.reviewer,args.evidence,args.reason)
    lesson=effective(project)
    if args.command=='handout-pack':
        from handout_bundle import build
        return build(project,lesson)
    from revision_ledger import edit_lock
    with edit_lock(project):
        return plan_revision(project, lesson, args)


def plan_revision(project, lesson, args):
    from uuid import uuid4
    from revision_ledger import load as load_ledger, register as register_issues, store, transition
    baseline=read(project/'production-baseline.json')
    selectors = {f'{kind}:{value.strip().casefold()}' for kind in ('letter','term')
                 for value in getattr(args,kind,[])}
    take = uuid4().hex
    occurrence_ids = getattr(args,'occurrence',[])
    if selectors or occurrence_ids:
        ledger, affected = register_issues(project,lesson,baseline,selectors,occurrence_ids,take)
    else:
        ledger, affected = load_ledger(project), set()
    from classroom_workflow import require_active
    classroom=lesson.get('classroom_workflow_version')==1
    run=require_active(project,lesson)['run'] if classroom else None
    while True:
        result=scope(lesson,baseline,[*args.cue,*sorted(affected)],args.convention,project)
        changed=set(result['changed'])
        related={key for item in ledger.get('items',{}).values()
                 if changed.intersection(item['segment_ids']) for key in item['segment_ids']}
        if related <= changed:
            break
        affected.update(related)
    result.update(target=fingerprint(project,lesson),previous_media=baseline.get('media'),
                  previous_windows=baseline.get('windows',{}))
    if classroom or ledger:
        old=read(project/'revision-plan.json')
        takes=old.get('takes',{}) if old.get('workflow_run')==run else {}
        takes.update({key:take for key in result['changed']})
        result.update(workflow_run=run,takes=takes)
    if ledger:
        for item in ledger['items'].values():
            if set(item['segment_ids']).intersection(result['changed']) and item['required_take']!=take:
                item['required_take']=take
                transition(item,'registered',recording={},audio_hash=None,review={})
        result['occurrences']=sorted(ledger['items'])
        store(project,ledger)
        from final_review import invalidate
        invalidate(project)
    save(project/'revision-plan.json',result)
    return result
