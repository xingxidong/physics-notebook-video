"""Prepare a teacher review and bind approval to the exact authored lesson."""
import base64
import hashlib
import io
import json
import re
from datetime import datetime, timezone
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]


def opening(lesson):
    if 'opening' in lesson:
        value=lesson['opening']
    elif lesson.get('review_required'):
        profile=ROOT/'author-profile.local.json'
        value=json.loads(profile.read_text()) if profile.is_file() else {}
    else:
        return None
    if value is False and not lesson.get('review_required'):
        return None
    if not isinstance(value,dict):
        raise ValueError('opening 须为作者信息对象。')
    title=value.get('title',lesson['title'])
    if not isinstance(title,str) or not title.strip():
        raise ValueError('片头需要课名。')
    lines=[]
    for field in ('author','school','contact'):
        if field in value:
            line=value[field]
            if not isinstance(line,str) or '\n' in line:
                raise ValueError(f'opening.{field} 须为一行文字。')
            if line.strip():
                lines.append(line.strip())
    return {'title':title.strip(),'lines':lines}


def opening_image(profile,font):
    from PIL import Image,ImageDraw,ImageFont
    # Use the same image path in HTML, Notebook, Manim and Motion Canvas.
    width,height=1120,570
    image=Image.new('RGB',(width,height),'#fffef9')
    draw=ImageDraw.Draw(image)
    title_font=ImageFont.truetype(str(font),55)
    author_font=ImageFont.truetype(str(font),30)
    words=[]
    line=''
    for char in profile['title']:
        if line and draw.textlength(line+char,font=title_font)>width-164:
            prefix, space, tail = line.strip().rpartition(' ')
            if space:
                words.append(prefix)
                line=tail+char
            else:
                words.append(line.strip())
                line=char.lstrip()
        else:
            line+=char
    words.append(line)
    if len(words)>3:
        raise ValueError('片头课名超过三行，请在 opening.title 填写适合屏幕显示的课名。')
    y=176-(len(words)-1)*37
    for line in words:
        draw.text((width/2,y),line,anchor='mt',font=title_font,fill='#243d32')
        y+=74
    y+=28
    for line in profile['lines']:
        if draw.textlength(line,font=author_font)>width-120:
            raise ValueError('单行作者信息过长。')
        draw.text((width/2,y),line,anchor='mt',font=author_font,fill='#40594d')
        y+=43
    buffer=io.BytesIO()
    image.save(buffer,format='PNG')
    return {'x':80,'y':59,'w':width,'h':height,
            'data':'data:image/png;base64,'+base64.b64encode(buffer.getvalue()).decode()}


def local_file(project,name,*,required=True):
    project=Path(project).resolve()
    if not isinstance(name,str) or not name.strip():
        raise ValueError('教案依赖须为项目内的文件路径。')
    path=(project/name).resolve()
    if not path.is_relative_to(project):
        raise ValueError(f'教案依赖应放在项目目录内：{name}')
    if required and not path.is_file():
        raise ValueError(f'缺少教案依赖：{name}')
    return path


def handout(project,lesson):
    path=local_file(project,lesson.get('handout','讲义.md'))
    if path.stat().st_size==0:
        raise ValueError('请准备包含正文的学生讲义。')
    return path


def dependency_hashes(project,lesson):
    assets=lesson.get('review_assets',[])
    if not isinstance(assets,list) or any(not isinstance(name,str) for name in assets):
        raise ValueError('review_assets 须列出项目内的素材路径。')
    from handout_bundle import digest, source_files
    names=set(assets) | {str(p.relative_to(project)) for p in source_files(project,lesson)}
    for key in ('course_outline','duration_plan','handout','input_manifest','article_coverage'):

        if isinstance(lesson.get(key),str):
            names.add(lesson[key])
    if lesson.get('input_manifest'):
        intake=json.loads(local_file(project,lesson['input_manifest']).read_text())
        for key in ('problem_sources','solution_sources'):
            names.update(row['file'] for row in intake.get(key,[]))
    default=project/'讲义.md'
    if default.is_file() and 'handout' not in lesson:
        names.add(default.name)
    for page in lesson['pages']:
        if isinstance(page.get('image'),dict) and page['image'].get('file'):
            names.add(page['image']['file'])
        for scene in page.get('native_scenes',{}).values():
            if scene.get('source'):
                names.add(scene['source'])
            names.update(scene.get('dependencies',[]))
        for cue in page.get('cues',[]):
            if cue.get('audio'):
                names.add(cue['audio'])
            if cue.get('alignment'):
                names.add(cue['alignment'])
    files={name:digest(local_file(project,name))
           for name in sorted(names)}
    return files


def fingerprint(project,lesson):
    files=dependency_hashes(project,lesson)
    value={'lesson':lesson,'opening':opening(lesson),'files':files}
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def write_json(path,value):
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n')

def require_unchanged(project,expected):
    """A render/review must describe the source it actually started from."""
    from course import compile_lesson
    latest,_=compile_lesson(project)
    if fingerprint(project,latest)!=expected:
        raise ValueError('制作期间课程源或素材发生变化，请用当前版本重新生成预览或教案。')


def native_preview(project,lesson):
    if not lesson.get('classroom_workflow_version') and not any(p.get('native_scenes') for p in lesson['pages']):
        return None
    manifest=project/'draft-preview-report.json'
    from handout_bundle import digest
    if manifest.is_file():
        record=json.loads(manifest.read_text())
        if lesson.get('classroom_workflow_version')==1:
            from production_workflow import read
            expected_pages=['opening-card'] if opening(lesson) else []
            expected_pages.extend(page.get('id',f'p{i:02d}') for i,page in enumerate(lesson['pages'],1))
            if (record.get('workflow_run')!=read(project/'classroom-start.json').get('run')
                    or record.get('preview_kind')!='full-silent-lesson'
                    or record.get('pages')!=expected_pages or not record.get('video_frames')
                    or record.get('audio_tracks')!=0):
                return ''
        if record.get('review_sha256')==fingerprint(project,lesson) and record.get('video_file'):
            name=Path(record['video_file']).name
            path=project/name
            if path.is_file() and record.get('video_sha256')==digest(path):
                return name
    return ''


def plan_text(project,lesson,pages,timing,layout,teaching,*,duration=None,language=None,quality=None):
    from course_outline import load_outline, markdown
    lines=[f'# {lesson["title"]} · 教案','']
    profile=opening(lesson)
    if profile:
        lines.extend(['## 片头','',profile['title'],'',*profile['lines'],'','[片头预览](review-preview/pages/opening-card.png)',''])
    if lesson.get('kind')=='concept':
        lines.append(markdown(load_outline(project,lesson['course_outline'])).split('\n',1)[1].strip())
    notes=lesson.get('review_notes')
    if isinstance(notes,dict) and notes:
        lines.extend(['','## 本课教什么',''])
        for key,label in (('focus','重点'),('difficulty','难点与讲法'),('outcome','学完能做')):
            if isinstance(notes.get(key),str) and notes[key].strip():
                lines.extend([f'**{label}**：{notes[key]}',''])
    arc=teaching.get('lesson_arc',{}) if isinstance(teaching,dict) else {}
    if arc.get('beats'):
        lines.extend(['## 课堂推进','',f'开场问题：{arc.get("entry_question","")}',''])
        for beat in arc['beats']:
            lines.append(f'- {beat.get("id","教学拍")} · {beat.get("purpose","")}：{beat.get("student_question","")}')
            lines.append(f'  - 画面：{ "、".join(beat.get("visual_ids",[])) }')
            lines.append(f'  - 变化：{beat.get("scene_change","")}')
            lines.append(f'  - 留下：{beat.get("takeaway","")}')
        lines.append('')
    if duration:
        from lesson_duration import markdown as duration_markdown
        lines.extend(['',duration_markdown(duration).rstrip()])
    lines.extend(['','## 逐页板书与完整口播',''])
    for page in pages:
        lines.extend([f'### {page["title"]}','','板书预览 [PNG](review-preview/pages/'+page['id']+'.png)',''])
        if page.get('layout',{}).get('carry'):
            lines.append('延续上一页笔迹　'+ '、'.join(page['layout']['carry']))
        if page.get('demonstration') or page.get('native_scenes') or page.get('scene_events'):
            lines.extend(['动画审核　逐帧对照初末状态、接触位置和运动方向，检查穿模与遮挡。',''])
        for cue in page['cues']:
            lines.append(cue['tts'])
            notes=[]
            for action in cue.get('resolved_actions',[]):
                if action['type']=='text':
                    value=action['text']
                elif action['type']=='math':
                    value='$'+action.get('latex','')+'$'
                else:
                    continue
                notes.append('**'+value+'**' if action.get('emphasis') else value)
            if notes:
                lines.append('- 落笔　'+' / '.join(notes))
            lines.append('')
    closure=lesson.get('closure')
    if isinstance(closure,dict):
        lines.extend(['## 收束总结',''])
        for point in closure.get('points',[]):
            if isinstance(point,dict) and str(point.get('text','')).strip():
                lines.append('- '+point['text'])
        recap=set(closure.get('recap_cues',[]))
        closing=[cue['tts'] for page in pages for cue in page['cues'] if cue['id'] in recap]
        if closing:
            lines.extend(['','总结口播：'+' '.join(closing),''])
        visible=closure.get('visible_action_ids',[])
        if visible:
            lines.extend(['总结时保留板书：'+'、'.join(visible),''])
    if language:
        warnings=language['warnings']
        lines.extend(['## 课堂口播复读','',
                      '在图旁逐段读：学生现在看哪一处、这一句增加了什么、下一句接哪条依据。重点段连起来读，听说理和落笔能否跟上。','',
                      f'文字检查提示 {len(warnings)} 处，见[逐句报告](delivery-report.json)。',''])
        for item in warnings[:8]:
            text=item.get('excerpt','')
            lines.append(f'- {item.get("cue","整课")}：'+(f'「{text}」 ' if text else '')+item['message'])
        lines.append('')
    if quality:
        lines.extend(['## 制作复查','', '[当前制作检查清单](制作检查.md) · [本课历史反馈与逐句试听位置](feedback-check.json)',''])
        for note in quality.get('coverage',{}).get('viewer_feedback',{}).get('replay',[]):
            lines.append('- '+note)
        for item in quality.get('findings',[]):
            lines.append('- '+item['message'])
        lines.append('')
    from step_review import steps,enabled
    linked_steps=[(pid,s) for pid,s in steps(lesson) if enabled(lesson,s)]
    if linked_steps:
        lines.extend(['## 逐步核对口播、板书与讲义',''])
        for pid,s in linked_steps:
            lines.extend([f"**{pid}/{s.get('id')}**　{s.get('question','')}",
                          f"口播「{s.get('spoken_anchor','')}」　板书 `{s.get('action_id')}`　讲义 `{s.get('handout_label')}`",
                          '先呈现：'+'、'.join(s.get('requires_visible',[])) if s.get('requires_visible') else '', ''])
    lines.extend(['## 审阅','',
                  '请先确认本课重难点、推导、口播、片头和学生讲义，再确认可进入正式制作。','',
                  '[横屏尺寸板书检查图](review-preview/contact-sheet.png) · [无配音板书预览](review-preview/preview.html)',''])
    preview=native_preview(project,lesson)
    if preview:
        lines.extend([f'[全课无配音视频 MP4]({preview})',''])
    elif preview=='':
        lines.extend(['运行 preview 生成全课无配音 MP4。看完动画、逐笔板书和图上标记后重新出教案。',''])
    for finding in [*teaching.get('errors',[]),*layout.get('warnings',[]),*timing.get('warnings',[])]:
        lines.append('- '+finding['message'])
    linked=lesson.get('handout','讲义.md')
    if (project/'handout-delivery/receipt.json').is_file():
        from handout_bundle import main_source,verified
        if main_source(project,lesson) and verified(project,lesson):
            linked='handout-delivery/学生讲义.pdf'
    if local_file(project,linked,required=False).is_file():
        lines.extend(['',f'[学生讲义]({linked})',''])
    return '\n'.join(lines)+'\n'


def prepare_review(project,lesson,pages,timing,layout,teaching,*,duration=None,language=None,quality=None,pilot_sha=None):
    from classroom_workflow import enabled, require_active, write_drafts
    from layout import blocking_warnings
    started=require_active(project,lesson) if enabled(lesson) else None
    path=project/'教案.md'
    path.write_text(plan_text(project,lesson,pages,timing,layout,teaching,duration=duration,language=language,quality=quality))
    state={'fingerprint':fingerprint(project,lesson),
           'document_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
           'native_preview':native_preview(project,lesson),
           'warnings':len(blocking_warnings(layout))+len(timing['warnings']),
           'layout_advisories':[row for row in layout['warnings'] if row.get('code')=='problem-spans-pages'],
           'teaching_errors':len(teaching['errors']),
           'quality_errors':sum(row['severity']=='error' for row in quality.get('findings',[])) if quality else 0}
    if started:
        write_drafts(project,pages)
        state.update(workflow_run=started['run'],estimated_seconds=(duration or {}).get('timeline_seconds'),
                     pilot_sha256=pilot_sha)
    write_json(project/'review-plan.json',state)
    return state


def current_review(project,lesson):
    manifest=project/'review-plan.json'
    document=project/'教案.md'
    if not manifest.is_file() or not document.is_file():
        raise ValueError('先用 review-plan 生成教案，再请人审阅。')
    planned=json.loads(manifest.read_text())
    if (planned['fingerprint']!=fingerprint(project,lesson)
            or planned['document_sha256']!=hashlib.sha256(document.read_bytes()).hexdigest()):
        raise ValueError('教案、讲稿或素材已更新，请重新生成教案并确认。')
    return planned


def approve(project,lesson,feedback):
    if not feedback.strip():
        raise ValueError('请记录审阅者对当前教案的实际确认。')
    plan=current_review(project,lesson)
    handout(project,lesson)
    if plan.get('native_preview')=='' or plan.get('native_preview')!=native_preview(project,lesson):
        raise ValueError('请先生成当前版本的全课无配音 MP4 并重新提交教案。')
    if plan['teaching_errors'] or plan['warnings'] or plan.get('quality_errors'):
        raise ValueError('先处理教案中的教学与排版检查项，再提交确认。')
    from classroom_workflow import enabled, require_active, require_packet
    if enabled(lesson):
        require_active(project,lesson)
        plan={**plan,'classroom_packet':require_packet(project,lesson,plan)['packet_sha256']}
    when=datetime.now(timezone.utc).isoformat()
    write_json(project/'review-approval.json',{**plan,'feedback':feedback.strip(),'approved_at':when})


def require(project,lesson,renderer=None):
    from classroom_workflow import enabled, require_active, require_packet
    strict=enabled(lesson)
    if strict:
        require_active(project,lesson)
    if not lesson.get('review_required'):
        return
    plan=current_review(project,lesson)
    handout(project,lesson)
    evidence=project/'review-approval.json'
    if not evidence.is_file():
        raise ValueError('请等待人审教案，再用 approve-plan 记录对当前版本的确认。')
    result=json.loads(evidence.read_text())
    if any(result.get(k)!=plan[k] for k in ('fingerprint','document_sha256')):
        raise ValueError('当前教案需要重新确认。')
    if not result.get('feedback'):
        raise ValueError('确认记录需保留审阅者的确认内容。')
    from production_workflow import read
    changes=read(project/'plan-author-feedback.json').get('reviews',[])
    if any(row.get('binding',{}).get('plan_sha256')==plan['document_sha256']
           and row.get('binding',{}).get('source_sha256')==plan['fingerprint']
           and row.get('recorded_at','')>result.get('approved_at','') for row in changes):
        raise ValueError('当前教案收到新的修改意见，处理后请重新提交人工确认。')
    packet=None
    if strict:
        packet=require_packet(project,lesson,plan)
        if result.get('classroom_packet')!=packet['packet_sha256']:
            raise ValueError('当前整套教案、板书、讲义、讲稿、全课无配音视频及试音须重新确认。')
    animation=packet['files']['全课无配音视频']['file'] if packet else native_preview(project,lesson)
    if plan.get('native_preview')!=animation:
        raise ValueError('全课无配音视频已变动，请重新审阅。')
    if renderer and plan.get('native_preview'):
        recorded=json.loads((project/'draft-preview-report.json').read_text())['renderer']
        if renderer!=recorded:
            raise ValueError('正式合成应使用全课无配音视频中已确认的渲染引擎。')
    return packet


def export_delivery(project,lesson,*,publish=False,video_file='video.mp4'):
    import zipfile
    from final_review import invalidate
    from classroom_workflow import before_finalize, enabled
    workflow=before_finalize(project,lesson,video_file) if publish and enabled(lesson) else None
    invalidate(project)

    document=handout(project,lesson)
    files={document}
    if document.suffix.lower() in ('.md','.markdown'):
        for target in re.findall(r'\[[^\]]*\]\(([^)]+)\)',document.read_text()):
            name=target.strip().strip('<>').split('#',1)[0]
            if not name or re.match(r'[A-Za-z][A-Za-z+.-]*:',name):
                continue
            dep=(document.parent/name).resolve()
            if not dep.is_relative_to(project) or not dep.is_file():
                raise ValueError(f'学生讲义的本地链接无法打包：{target}')
            files.add(dep)
    media=local_file(project,video_file)
    record={'video':str(media.relative_to(project)),'handout':str(document.relative_to(project)),
            'boards':'boards.pdf','tikz':'tikz/boards.tex'}
    from term_flow import inspect as check_term_flow, manifest_entry
    from feedback_bank import save_report
    timeline = json.loads((project/'timeline.json').read_text())
    report = check_term_flow(project, timeline, media, lesson=lesson)
    save_report(project/'final-term-flow.json', report)
    record['term_review'] = manifest_entry(report)
    from speech_context import review_course
    context = review_course(project,timeline,media,lesson)
    record['speech_context'] = manifest_entry(context)
    from handout_bundle import main_source, build as build_handout, verified
    if main_source(project,lesson):
        receipt=json.loads((project/'handout-delivery/receipt.json').read_text()) if verified(project,lesson) else build_handout(project,lesson)
        record.update(handout=receipt['pdf'], handout_bundle=receipt['archive'],
                      handout_receipt='handout-delivery/receipt.json')
    elif len(files)>1:
        bundle=project/'学生讲义.zip'
        part=bundle.with_suffix('.part.zip')
        with zipfile.ZipFile(part,'w',compression=zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(files):
                archive.write(path,path.relative_to(project))
        part.replace(bundle)
        record['handout_bundle']=bundle.name
    subtitles=project/'subtitles.srt'
    if subtitles.is_file():
        record['subtitles']=subtitles.name
    record['status']='awaiting_review'
    write_json(project/'delivery-candidate.json',record)
    if publish:
        if report.get('inventory_pending') or report['remaining'] or context['remaining']:
            raise ValueError('术语、字母或整句仍有待审项，不能标记为可交付。')
        from final_review import require
        reviewed=require(project,lesson,media)
        approval=json.loads((project/'final-author-review.json').read_text())['current']
        for name in ('video','handout','boards','tikz'):
            local_file(project,record[name])
        record.update(status='reviewed',review_binding=reviewed['review_binding'],
                      author_revision=approval['revision'])
        if workflow:
            record['classroom_workflow']=workflow
        write_json(project/'delivery-files.json',record)
    return record


DASHBOARD_SCHEMA='physics-notebook-video/course-review/v1'


def dashboard_context(project, lesson, stage):
    from handout_bundle import digest
    from production_workflow import read
    from final_review import require_producer, token
    from video_quality import current_visual

    if stage=='plan':
        plan=current_review(project,lesson)
        clock=project/'draft-preview-timeline.json'
        report=read(project/'draft-preview-report.json')
        name=native_preview(project,lesson)
        if (not name or report.get('audio_tracks')!=0 or not clock.is_file()
                or report.get('timeline_sha256')!=digest(clock)):
            raise ValueError('请用新版 preview 生成当前整课无配音 MP4，再运行 review-plan。')
        media=local_file(project,name)
        from classroom_workflow import enabled, require_packet
        packet=require_packet(project,lesson,plan,allow_pending=True) if enabled(lesson) else {}
        files=packet.get('files',{})
        pdf=files.get('学生讲义',{}).get('file') or read(project/'handout-delivery/receipt.json').get('pdf') or lesson.get('handout')
        materials={name:entry['file'] for name,entry in files.items()
                   if name not in ('全课无配音视频','学生讲义')}
        materials.setdefault('教案','教案.md')
        content={'source_sha256':plan['fingerprint'],'plan_sha256':plan['document_sha256'],
                 'packet_sha256':packet.get('packet_sha256')}
        revision=content['packet_sha256'] or token(content)
    else:
        packet=read(project/'final-author-review.json').get('current',{})
        if not packet.get('video') or not packet.get('revision'):
            raise ValueError('先完成第 7 步，再用 submit-final 登记当前成片送审。')
        media=local_file(project,packet['video'])
        report=require_producer(project,lesson,media)
        if report['review_binding']!=packet.get('binding'):
            raise ValueError('成片或学生讲义已换版，先重新送审。')
        clock=project/'timeline.json'
        pdf=packet.get('handout',{}).get('pdf') or lesson.get('handout')
        materials={}
        content={'review_binding':packet['binding']}
        revision=packet['revision']
    timeline=read(clock)
    if bool(timeline.get('draft'))!=(stage=='plan') or not timeline.get('pages'):
        raise ValueError('当前视频缺少对应的完整讲稿时间轴。')
    handout_pdf=local_file(project,pdf) if pdf else None
    if not handout_pdf or handout_pdf.suffix.lower()!='.pdf':
        raise ValueError('请为当前审阅台准备学生讲义 PDF。')
    media_sha,time_sha=digest(media),digest(clock)
    if stage=='final' and (packet['binding'].get('media_sha256')!=media_sha
                          or packet['binding'].get('timeline_sha256')!=time_sha):
        raise ValueError('当前成片或时间轴与送审版本不一致。')
    binding={**content,'revision':revision,'mp4_sha256':media_sha,'timeline_sha256':time_sha,
             'handout_pdf_sha256':digest(handout_pdf)}
    return {'binding':binding,'video':media,'pdf':handout_pdf,'timeline':timeline,'clock':clock,
            'materials':materials,'visual':current_visual(project,media_sha,time_sha,preview=stage=='plan')}


def write_dashboard(project, lesson, stage):
    from html import escape
    from urllib.parse import quote
    from tempfile import NamedTemporaryFile
    import os
    from PIL import Image
    from term_inventory import script_text

    context=dashboard_context(project,lesson,stage)
    visual=context['visual']
    if stage=='plan' and not visual:
        from course import compile_lesson
        from video_quality import collect_visual
        cooked,compiled=compile_lesson(project)
        visual=collect_visual(project,context['video'],cooked,compiled,context['timeline'],preview=True)
    if not visual:
        raise ValueError('请先从本版 MP4 执行视觉关键帧复查。')
    def href(path):
        return quote(Path(path).resolve().relative_to(project.resolve()).as_posix(),safe='/')
    def thumb(path):
        with Image.open(path) as original:
            pic=original.convert('RGB')
        pic.thumbnail((260,146))
        image=io.BytesIO()
        pic.save(image,format='JPEG',quality=72)
        return 'data:image/jpeg;base64,'+base64.b64encode(image.getvalue()).decode('ascii')
    assets=project/visual['html']
    thumbs={}
    marks=[]
    status_names={'present':'检测到笔迹','absent':'缺少笔迹','review':'待复看',
                  'timeline-missing':'时间轴缺笔迹','timeline-review':'词锚为估算',
                  'frame-outside-page':'本页无完成帧','native-review':'原生场景待复看'}
    for row in visual['rows']:
        key=row['image']
        if key not in thumbs:
            thumbs[key]=thumb(assets.parent/key)
        expected='；'.join(str(t['display'])+' · '+status_names.get(t['status'],t['status']) for t in row['targets'])
        if not expected:
            expected='连看状态切换前后'
        seconds=float(row['frame_seconds'])
        marks.append(f'<button class="frame jump" data-time="{seconds}"><img alt="" loading="lazy" src="{thumbs[key]}">'
                     f'<span>{seconds:.2f} 秒 · {escape(row["title"])}</span><small>{escape(expected)}</small></button>')
    spoken=[]
    for page in context['timeline']['pages']:
        for cue in page['cues']:
            start,end=(float(page['start']+cue[k]) for k in ('start','end'))
            spoken.append(f'<button type="button" class="cue jump" data-time="{start}" data-end="{end}">'
                          f'<small>{start:.2f} 秒</small><span>{escape(script_text(cue))}</span></button>')
    links=[]
    trial=[]
    for name,value in context['materials'].items():
        path=local_file(project,value)
        link=f'<a href="{href(path)}" target="_blank" rel="noopener">{escape(name)}</a>'
        if name.startswith('试音'):
            trial.append(f'<div>{link}<audio controls preload="none" src="{href(path)}"></audio></div>')
        else:
            links.append(link)
    title=escape(lesson['title'])
    label='第 4 步 · 全课无配音预览' if stage=='plan' else '第 8 步 · 当前送审成片'
    guidance='讲稿按预览时间轴同步。试音可单独播放。' if stage=='plan' else '讲稿按实录时间轴同步。'
    payload=json.dumps(dict(schema=DASHBOARD_SCHEMA,stage=stage,binding=context['binding']),
                       ensure_ascii=False).replace('<',r'\u003c')
    html=f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · 对照审阅台</title>
<style>
body{{margin:0;background:#f4f6f2;color:#25352b;font:16px/1.55 system-ui,sans-serif}}
main{{max-width:1370px;margin:auto;padding:1.25rem}}h1{{margin:.35rem 0}}h2{{font-size:1.08rem}}
header p,small{{color:#506259}}a{{color:#135642}}nav{{display:flex;gap:1.1rem;flex-wrap:wrap}}
video,iframe{{width:100%;border-radius:.6rem;border:0}}video{{background:#152821}}iframe{{height:64vh}}
.columns{{display:grid;grid-template-columns:minmax(0,1.35fr) minmax(0,1fr);gap:1rem}}
section{{background:white;padding:1rem;margin:1rem 0;border:1px solid #dfe7df;border-radius:.75rem}}
button,input,textarea,select{{font:inherit}}button{{cursor:pointer}}input,textarea{{max-width:100%}}
#spoken{{height:min(58vh,33rem);overflow:auto}}.cue,.frame{{text-align:left;border:1px solid #dce6dd;
  background:#fff;color:inherit;border-radius:.45rem;padding:.65rem}}
.cue{{display:block;width:100%;margin:.4rem 0}}.cue small,.frame span,.frame small{{display:block}}
.cue[aria-current="true"]{{background:#e1f1e5;border-color:#419165}}
.frames{{display:grid;grid-template-columns:repeat(auto-fill,minmax(165px,1fr));gap:.6rem}}
.frame img{{width:100%;display:block;margin:0 0 .4rem}}textarea{{width:96%;margin:.4rem 0;min-height:4.5rem}}
#exported{{font:13px monospace}}#time{{font-variant-numeric:tabular-nums}}
@media(max-width:750px){{.columns{{grid-template-columns:1fr}}}}
</style>
<main><header><h1>{title}</h1><p>{label}。{guidance}</p>
<small>MP4 SHA-256 {escape(context['binding']['mp4_sha256'])}</small></header>
<div class="columns"><section><video id="video" controls playsinline preload="metadata" src="{href(context['video'])}"></video>
<nav><a href="{href(context['video'])}" target="_blank" rel="noopener">打开视频</a>
<a href="{href(context['pdf'])}" target="_blank" rel="noopener">打开学生讲义 PDF</a>{''.join(links)}</nav>
{''.join(trial)}</section><section><h2>完整讲稿</h2><div id="spoken">{''.join(spoken)}</div></section></div>
<section><h2>关键帧</h2><div class="frames">{''.join(marks) or '本课没有登记核心公式或物理状态。'}</div></section>
<section><h2>学生讲义</h2><details><summary>展开 PDF 预览</summary>
<iframe title="学生讲义" src="{href(context['pdf'])}" loading="lazy"></iframe></details></section>
<section><h2>审核结论</h2><label>姓名 <input id="reviewer" autocomplete="off"></label>
<label>结论 <select id="decision"><option value="changes">需要修改</option><option value="approved">确认通过</option></select></label>
<p>当前视频位置 <span id="time">0.00</span> 秒</p>
<label for="note">意见或确认原话</label><textarea id="note"></textarea>
<button type="button" id="add">把这条意见定位到当前时间</button>
<ol id="issues"></ol><button type="button" id="copy">复制审核结论</button>
<p id="message" role="status"></p><textarea id="exported" readonly hidden aria-label="待复制的审核结论"></textarea></section></main>
<script type="application/json" id="review-binding">{payload}</script>
<script>
""" + DASHBOARD_JS + '\n</script>'
    target=project/'review_dashboard.html'
    with NamedTemporaryFile(dir=project,mode='w',encoding='utf-8',delete=False) as out:
        out.write(html)
    os.replace(out.name,target)
    return {'file':str(target),'stage':stage,'binding':context['binding'],'cues':len(spoken),'frames':len(marks)}


DASHBOARD_JS=r"""
const base=JSON.parse(document.querySelector('#review-binding').textContent);
const byId=id=>document.getElementById(id);
const video=byId('video'), spoken=byId('spoken'), time=byId('time');
const cues=[...spoken.querySelectorAll('.cue')], issues=[];
let current=-1;
function sync() {
  const t=video.currentTime;
  time.textContent=t.toFixed(2);
  let low=0, high=cues.length;
  while(low<high) {
    const middle=(low+high)>>1;
    if(Number(cues[middle].dataset.time)<=t) low=middle+1; else high=middle;
  }
  const next=low && t<=Number(cues[low-1].dataset.end) ? low-1 : -1;
  if(next===current) return;
  if(current>=0) cues[current].removeAttribute('aria-current');
  current=next;
  if(current>=0) {
    const cue=cues[current];
    cue.setAttribute('aria-current','true');
    spoken.scrollTop+=cue.getBoundingClientRect().top-spoken.getBoundingClientRect().top-spoken.clientHeight/3;
  }
}
for(const el of document.querySelectorAll('.jump')) el.addEventListener('click',()=> {
  video.currentTime=Number(el.dataset.time); sync();
});
video.addEventListener('timeupdate',sync);
video.addEventListener('seeked',sync);
byId('add').addEventListener('click',()=> {
  const note=byId('note'), text=note.value.trim();
  if(!text) { byId('message').textContent='先填写这条意见。'; return; }
  const item={seconds:Number(video.currentTime.toFixed(3)),text};
  issues.push(item);
  const li=document.createElement('li');
  li.textContent=item.seconds.toFixed(2)+' 秒 · '+text+' ';
  const remove=document.createElement('button');
  remove.type='button'; remove.textContent='删除';
  remove.onclick=()=> { issues.splice(issues.indexOf(item),1); li.remove(); };
  li.appendChild(remove); byId('issues').appendChild(li); note.value='';
});
byId('copy').addEventListener('click',async()=> {
  const reviewer=byId('reviewer').value.trim(), decision=byId('decision').value, note=byId('note').value.trim();
  const msg=byId('message');
  if(!reviewer || (decision==='approved' && (!note || issues.length))
      || (decision==='changes' && !issues.length && !note)) {
    msg.textContent='填写姓名和意见或确认原话。确认通过前先处理已列出的意见。'; return;
  }
  if(decision==='approved' && base.stage==='final' && !/^可以了[。！!]?$/.test(note)) {
    msg.textContent='成片认可请填写「可以了」。'; return;
  }
  const rows=decision==='changes' ? [...issues,...(note?[{seconds:Number(video.currentTime.toFixed(3)),text:note}]:[])] : [];
  const out=byId('exported');
  out.hidden=false;
  out.value=JSON.stringify({...base,reviewer,decision,reply:decision==='approved'?note:'',issues:rows},null,2);
  out.focus(); out.select();
  try {
    await navigator.clipboard.writeText(out.value);
    msg.textContent='已复制。把审核结论贴回制作对话。';
  } catch {
    let copied=false;
    try { copied=document.execCommand('copy'); } catch {}
    msg.textContent=copied?'已复制。把审核结论贴回制作对话。':'已选中审核结论。按 Ctrl+C 或 Command+C 复制。';
  }
});
"""


def import_dashboard(project, lesson, raw):
    from argparse import Namespace
    from math import isfinite
    from production_workflow import read, save

    if len(raw)>256_000:
        raise ValueError('审核结论文件过大。')
    payload=json.loads(raw)
    if (not isinstance(payload,dict) or payload.get('schema')!=DASHBOARD_SCHEMA
            or payload.get('stage') not in ('plan','final')):
        raise ValueError('请粘贴由对照审阅台导出的审核结论 JSON。')
    stage=payload['stage']
    context=dashboard_context(project,lesson,stage)
    if payload.get('binding')!=context['binding']:
        raise ValueError('审核结论来自旧版视频、时间轴或讲义，请打开当前审阅台。')
    reviewer,reply=payload.get('reviewer'),payload.get('reply','')
    rows,decision=payload.get('issues'),payload.get('decision')
    if (not isinstance(reviewer,str) or not reviewer.strip() or len(reviewer)>100
            or not isinstance(reply,str) or len(reply)>5000
            or not isinstance(rows,list) or len(rows)>100 or decision not in ('changes','approved')):
        raise ValueError('审核结论缺少有效姓名、反馈或决定。')
    reviewer,reply=reviewer.strip(),reply.strip()
    for row in rows:
        if not isinstance(row,dict):
            raise ValueError('每条审核意见须有文字和时间。')
        t,text=row.get('seconds'),row.get('text')
        if (isinstance(t,bool) or not isinstance(t,(int,float)) or not isfinite(t)
                or not 0<=t<=context['timeline']['duration']+.05
                or not isinstance(text,str) or not text.strip() or len(text)>5000):
            raise ValueError('每条审核意见须有本版视频范围内的时间和有效文字。')
    if decision=='changes' and not rows or decision=='approved' and (rows or not reply):
        raise ValueError('修改要写具体意见，通过要给出实际确认原话。')
    if stage=='plan':
        if decision=='approved':
            plan=current_review(project,lesson)
            if plan['teaching_errors'] or plan['warnings'] or plan.get('quality_errors'):
                raise ValueError('先处理教案的教学、排版和质检问题。')
            from classroom_workflow import enabled, packet
            if enabled(lesson):
                from trial_review import confirm_submitted_samples
                confirm_submitted_samples(project,reply)
                packet(project,lesson)
            approve(project,lesson,reply)
        else:
            old=read(project/'plan-author-feedback.json').get('reviews',[])
            save(project/'plan-author-feedback.json',{'reviews':[*old,
                 {**payload,'reviewer':reviewer,'recorded_at':datetime.now(timezone.utc).isoformat()}]})
    else:
        from final_review import author_response
        revision=context['binding']['revision']
        if decision=='approved':
            author_response(project,lesson,context['video'],Namespace(
                command='approve-final',revision=revision,reviewer=reviewer,reply=reply))
        else:
            for row in rows:
                author_response(project,lesson,context['video'],Namespace(command='feedback-final',
                    revision=revision,reviewer=reviewer,feedback=row['text'],location=f"{row['seconds']:.3f} 秒"))
    return {'stage':stage,'decision':decision,'revision':context['binding']['revision'],'issues':len(rows)}
