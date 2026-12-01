"""Bind producer reviews and the delivery decision to the actual exported lesson."""
import hashlib
import json
import os
from pathlib import Path
import tempfile

from handout_bundle import digest, main_source, verified
from lesson_review import fingerprint


def load(path):
    return json.loads(path.read_text()) if path.is_file() else {}


def save(path,data):
    with tempfile.NamedTemporaryFile('w',encoding='utf-8',dir=path.parent,delete=False) as out:
        json.dump(data,out,ensure_ascii=False,indent=2)
    os.replace(out.name,path)


def token(data):
    return hashlib.sha256(json.dumps(data,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def binding(project,lesson,video):
    receipt=project/'handout-delivery/receipt.json'
    from revision_ledger import LEDGER
    ledger=project/LEDGER
    result={'source_sha256':fingerprint(project,lesson),'media_sha256':digest(video),
            'timeline_sha256':digest(project/'timeline.json'),
            'handout_receipt_sha256':digest(receipt) if receipt.is_file() else None}
    if ledger.is_file():
        result['revision_ledger_sha256']=digest(ledger)
    from video_quality import VISUAL_RECEIPT, current_visual
    visual=current_visual(project,result['media_sha256'],result['timeline_sha256'])
    if visual is not None:
        result['visual_keyframes_sha256']=digest(project/VISUAL_RECEIPT)
    return result


def invalidate(project):
    (project/'delivery-files.json').unlink(missing_ok=True)


def attach(project,lesson,result):
    """Unresolved heuristics need explicit observations; hard errors cannot be waived."""
    video=Path(result.get('coverage',{}).get('media',{}).get('file',''))
    if not video.is_absolute():video=project/video
    if not video.is_file() or not result.get('source_sha256'):
        return result
    bound=binding(project,lesson,video)
    tasks=list(dict.fromkeys(result['manual_review']['tasks']))
    tasks.extend('复核检查提示：'+row['message'] for row in result['findings'] if row['severity']!='error')
    for row in result.get('coverage',{}).get('derivation_evidence',[]):
        tasks.append(f"核对 {row['page']}/{row['cue']} 的推导 {row['step']}：实际口播中的运算与落笔顺序逐步对应。")
    stored=load(project/'final-review-records.json').get('records',{})
    items=[]
    for task in dict.fromkeys(tasks):
        identity=token(task)[:16]
        stamp=token([bound,task])
        previous=stored.get(identity,{})
        passed=(previous.get('token')==stamp and previous.get('reviewer') and previous.get('evidence'))
        items.append({'id':identity,'task':task,'token':stamp,'status':'reviewed' if passed else 'pending',
                      **({'reviewer':previous['reviewer'],'evidence':previous['evidence']} if passed else {})})
    result['review_binding']=bound
    result['manual_review']={'status':'complete' if all(i['status']=='reviewed' for i in items) else 'pending',
                             'tasks':tasks,'items':items}
    if not any(f['severity']=='error' for f in result['findings']) and result['manual_review']['status']=='complete':
        result['status']='reviewed'
    return result


def record(project,lesson,task,stamp,reviewer,evidence):
    report=load(project/'quality-report.json')
    if report.get('stage')!='final' or not report.get('review_binding'):
        raise ValueError('先对当前成片运行 quality-check --stage final。')
    video=Path(report['coverage']['media']['file'])
    if not video.is_absolute():video=project/video
    if binding(project,lesson,video)!=report['review_binding']:
        raise ValueError('课程、录音、画面或讲义已改变，请重新生成本版检查清单。')
    row=next((r for r in report['manual_review'].get('items',[]) if r['id']==task),None)
    if not row or row['token']!=stamp:
        raise ValueError('使用本版实际检查项的 id 和 token 登记。')
    if not reviewer.strip() or not evidence.strip() or evidence.strip().lower() in {'pass','ok','通过','已听','完成'}:
        raise ValueError('写明实际复核者和观察结果，包括相应句子、画面或时间位置。')
    path=project/'final-review-records.json'
    data=load(path);data.setdefault('records',{})[task]={'token':stamp,'reviewer':reviewer.strip(),'evidence':evidence.strip()}
    save(path,data)
    updated=attach(project,lesson,report)
    save(project/'quality-report.json',updated)
    return {'recorded':task,'remaining':sum(r['status']!='reviewed' for r in updated['manual_review']['items'])}


def require_producer(project,lesson,video):
    from revision_ledger import coverage
    _,pending=coverage(project,video)
    if pending:
        raise ValueError('声音修订尚未覆盖全部出现位置。'+ '；'.join(row['message'] for row in pending))
    if lesson.get('kind') in ('concept','problem'):
        if not lesson.get('review_required'):
            raise ValueError('正式习题课与新授课须启用教案审阅，再生成本版交付记录。')
        from lesson_review import require as require_plan
        require_plan(project,lesson)
    report=load(project/'quality-report.json')
    if report.get('stage')!='final' or report.get('review_binding')!=binding(project,lesson,video):
        raise ValueError('交付前须检查同一版视频、时间轴、课程源和讲义。')
    if (load(project/'timeline.json').get('visual_review_version')==1
            and not (report.get('review_binding',{}).get('visual_keyframes_sha256')
                     and report.get('coverage',{}).get('visual_keyframes',{}).get('mp4_sha256')==digest(video))):
        raise ValueError('交付前须从当前 MP4 生成《视觉关键帧核对表》。')
    report=attach(project,lesson,report)
    if any(row['severity']=='error' for row in report.get('findings',[])):
        raise ValueError('成片还有未解决的检查错误，保留为待审件。')
    if report.get('manual_review',{}).get('status')!='complete' or report.get('status')!='reviewed':
        raise ValueError('制作端观看与试听尚未逐项完成，保留为待审件。')
    if main_source(project,lesson) and not verified(project,lesson):
        raise ValueError('重新打包本版学生讲义，再提交人工审阅。')
    return report


def author_state(project,bound):
    state=load(project/'final-author-review.json')
    packet=state.get('current',{})
    if any(not issue.get('confirmed_revision') and issue.get('resolution',{}).get('binding')!=bound
           for issue in state.get('feedback',{}).values()):
        return 'changes-requested'
    if packet.get('binding')!=bound or packet.get('status')=='changes-requested':
        return 'ready-to-submit'
    if packet.get('status')=='accepted':
        approval=packet.get('approval',{})
        if not approval.get('reviewer') or approval.get('reply','').strip().rstrip('。！!').strip()!='可以了':
            return 'ready-to-submit'
    return packet['status']


def submit_author(project,lesson,video):
    report=require_producer(project,lesson,video)
    bound=report['review_binding']
    def dashboard(packet):
        if report.get('coverage',{}).get('visual_keyframes'):
            from lesson_review import write_dashboard
            return {**packet,'dashboard':write_dashboard(project,lesson,'final')['file']}
        return packet
    path=project/'final-author-review.json'
    state=load(path)
    feedback=state.get('feedback',{})
    if author_state(project,bound)=='changes-requested':
        raise ValueError('先逐项登记审核意见在当前版本的修订结果及复查依据。')
    previous=state.get('current',{})
    if author_state(project,bound) in ('awaiting-author','accepted'):
        return dashboard(previous)
    number=state.get('revision_number',0)+1
    handout=load(project/'handout-delivery/receipt.json')
    packet={'revision':token([bound,number])[:20],'binding':bound,
            'status':'awaiting-author','video':str(video),'handout':handout,
            'feedback':feedback.copy()}
    if previous:
        state.setdefault('archive',{})[previous['revision']]=previous
    state.update(current=packet,revision_number=number)
    save(path,state)
    invalidate(project)
    return dashboard(packet)


def author_response(project,lesson,video,args):
    path=project/'final-author-review.json'
    state=load(path)
    packet=state.get('current',{})
    if packet.get('revision')!=args.revision:
        raise ValueError('使用最近一次送给人工审核的版本编号。')
    if args.command=='resolve-final':
        issues=state.get('feedback',{})
        issue=issues.get(args.issue)
        if not issue or not args.evidence.strip():
            raise ValueError('提供意见编号和修订后实际复查的结果。')
        current=binding(project,lesson,video)
        if args.action=='revised' and current==issue['binding']:
            raise ValueError('本版材料尚无变化，请先修订并重新生成审阅件。')
        issue['resolution']={'action':args.action,'evidence':args.evidence.strip(),'binding':current}
    elif args.command=='feedback-final':
        reply=args.feedback.strip()
        if not reply or not args.reviewer.strip():
            raise ValueError('保留人工审核者和反馈原话。')
        identity=token([args.revision,args.location.strip(),reply])[:16]
        issues=state.setdefault('feedback',{})
        issues[identity]={'reviewer':args.reviewer.strip(),'reply':reply,'location':args.location.strip(),
                          'revision':args.revision,'binding':packet['binding']}
        packet.pop('approval',None)
        packet['status']='changes-requested'
    else:
        bound=require_producer(project,lesson,video)['review_binding']
        if author_state(project,bound)!='awaiting-author':
            raise ValueError('当前材料需重新送人工审核。')
        if args.reply.strip().rstrip('。！!').strip()!='可以了' or not args.reviewer.strip():
            raise ValueError('收到人工对这版明确回复「可以了」后，照录原话。')
        packet.update(status='accepted',approval={'reviewer':args.reviewer.strip(),'reply':args.reply.strip()})
        for issue in state.get('feedback',{}).values():
            if not issue.get('confirmed_revision'):
                issue['confirmed_revision']=packet['revision']
    save(path,state)
    invalidate(project)
    return {'revision':args.revision,'status':packet['status'],'feedback':state.get('feedback',{})}


def require(project,lesson,video):
    report=require_producer(project,lesson,video)
    if author_state(project,report['review_binding'])!='accepted':
        raise ValueError('提交本版成片和讲义供人工审核，待人工明确回复「可以了」后再交付。')
    return report


def register(subs):
    parser=subs.add_parser('review-final',help='Record one actually reviewed final-video item')
    parser.add_argument('project')
    for name in ('task','token','reviewer','evidence'):parser.add_argument('--'+name,required=True)
    for command,help_text in (
        ('submit-final','Prepare the exact current delivery candidate for human review'),
        ('feedback-final','Record the reviewer’s original feedback on the submitted revision'),
        ('resolve-final','Record the result of handling one reviewer comment'),
        ('approve-final','Record the human reviewer’s explicit acceptance of the current revision'),
        ('finalize','Publish only the human-approved delivery'),
    ):
        parser=subs.add_parser(command,help=help_text)
        parser.add_argument('project')
        parser.add_argument('--video-file')
        if command in ('approve-final','feedback-final','resolve-final'):
            parser.add_argument('--revision',required=True)
        if command in ('approve-final','feedback-final'):
            parser.add_argument('--reviewer',required=True)
        if command=='approve-final':
            parser.add_argument('--reply',required=True)
        elif command=='feedback-final':
            parser.add_argument('--feedback',required=True)
            parser.add_argument('--location',required=True)
        elif command=='resolve-final':
            parser.add_argument('--issue',required=True)
            parser.add_argument('--action',choices=('revised','explained'),required=True)
            parser.add_argument('--evidence',required=True)


def dispatch(args):
    from production_workflow import effective
    from lesson_review import export_delivery
    project=Path(args.project).resolve();lesson=effective(project)
    if args.command=='review-final':
        return record(project,lesson,args.task,args.token,args.reviewer,args.evidence)
    from revision_ledger import load as load_ledger
    ledger=load_ledger(project)
    video_file=args.video_file or ledger.get('file','video.mp4')
    video=project/video_file
    if args.command=='submit-final':
        return submit_author(project,lesson,video)
    if args.command in ('feedback-final','resolve-final','approve-final'):
        return author_response(project,lesson,video,args)
    from classroom_workflow import before_finalize, enabled
    if enabled(lesson):
        before_finalize(project,lesson,video_file)
    export_delivery(project,lesson,video_file=video_file)
    from lesson_quality import run
    run(project,'final',video_file=video_file)
    return export_delivery(project,lesson,publish=True,video_file=video_file)
