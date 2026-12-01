#!/usr/bin/env python3
"""Install, package, and verify physics-notebook-video across Agent Skills hosts."""
import argparse,json,os,shutil,subprocess,sys,tempfile,zipfile
import re
from doubao_distribution import local_profile, prepare as prepare_doubao, restore as restore_doubao
from learning_bundle import DB_REL, RETIRED_REFERENCE, merge, snapshot, sync_cards, sync_references, write_reference_history, verify_contents
from pathlib import Path,PurePosixPath
from speech_packages import CARDS, CONTEXT, OLD_CARDS, OLD_TARGET, SHARD_NAME, TARGET, available, card_members, merge_practice

ROOT=Path(__file__).resolve().parents[1]
NAME='physics-notebook-video'
SKIP_DIRS={'.git','__pycache__','node_modules','cache','.runtime'}
SKIP_FILES={'.env','runtime-local.json','author-profile.local.json','.DS_Store'}
FULL_LIMITS = (500,50*1024*1024,25*1024*1024)
LIMITS={
    'universal':FULL_LIMITS,
    'codex':FULL_LIMITS,
    'claude':FULL_LIMITS,
    'workbuddy':FULL_LIMITS,
    'doubao':(1024,16*1024*1024,2*1024*1024),
}
WORKBUDDY_FIELDS = {
    'display_name': '物理逐笔板书课',
    'display_name_en': 'Physics Notebook Video',
    'description_zh': '将物理习题和新授课做成逐笔板书视频，并提供配音、讲义与成片检查。',
    'description_en': 'Create narrated physics lessons with animated handwritten boards, handouts, and final video checks.',
    'author': 'xingxidong',
}

def source_files(*, distribution=False, root=None):
    root=ROOT if root is None else root
    cards=root/CARDS
    active=set(card_members(cards)) if cards.is_file() else set()
    for folder,dirs,names in os.walk(root):
        dirs[:]=sorted(d for d in dirs if d not in SKIP_DIRS and
                       not (distribution and Path(folder)==root and d=='tests'))
        for name in dirs+sorted(names):
            path=Path(folder)/name; rel=path.relative_to(root)
            if rel==RETIRED_REFERENCE or rel in (OLD_CARDS, OLD_TARGET):
                continue
            if rel.parent==CARDS.parent and SHARD_NAME.fullmatch(name) and path not in active:
                continue
            if path.is_symlink():raise ValueError(f'Symlinks are not packaged: {rel}')
            if path.name.startswith('.learning-') or path.name in {DB_REL.name+s for s in ('-wal','-shm','-journal')}:
                continue
            if path.is_file() and path.name not in SKIP_FILES and path.suffix!='.pyc':yield path,rel

def version(root=None):return ((ROOT if root is None else root)/'VERSION').read_text().strip()

def inspect_tree(root,target):
    files=list(source_files(distribution=True,root=root));count=len(files);total=sum(p.stat().st_size for p,_ in files);largest=max((p.stat().st_size for p,_ in files),default=0)
    errors=[]
    for name in ('SKILL.md','skill.json','assets/icon.png'):
        if not (root/name).is_file():
            errors.append(f'Missing {name}')
    if target in LIMITS:
        max_count,max_total,max_file=LIMITS[target]
        if count>max_count:errors.append(f'{count} files exceeds {target} limit {max_count}')
        if total>max_total:errors.append(f'{total} bytes exceeds {target} total limit {max_total}')
        if largest>max_file:errors.append(f'Largest file {largest} bytes exceeds {target} per-file limit {max_file}')
    return {'ok':not errors,'target':target,'name':NAME,'version':version(root),'files':count,'bytes':total,'largest_file_bytes':largest,'errors':errors}


def inspect(target='universal', notes='index', slim=False):
    with tempfile.TemporaryDirectory() as folder:
        report, _ = build_package(Path(folder),target,notes,slim)
    return report

def destination(target,scope,project,explicit):
    if explicit:return Path(explicit).expanduser().resolve()
    if scope=='project':
        if not project:raise ValueError('--project is required for project scope')
        base=Path(project).expanduser().resolve()
        roots={'codex':base/'.codex/skills','claude':base/'.claude/skills','agents':base/'.agents/skills',
               'workbuddy':base/'.codebuddy/skills'}
    else:
        codex_root=Path(os.environ.get('CODEX_HOME',Path.home()/'.codex')).expanduser()
        roots={'codex':codex_root/'skills','claude':Path.home()/'.claude/skills','agents':Path.home()/'.agents/skills',
               'workbuddy':Path.home()/'.codebuddy/skills'}
    return (roots[target]/NAME).resolve()

def copy_install(dest,update):
    if dest==ROOT.resolve():raise ValueError('Source and destination are the same directory')
    if dest.exists() and not update:raise ValueError(f'{dest} already exists; use --update to merge an update')
    preserved=[name for name in ('.env','runtime-local.json','author-profile.local.json') if (dest/name).exists()]
    dest.mkdir(parents=True,exist_ok=True)
    sync_references(ROOT,dest)
    deferred=local_profile(ROOT).get('external_samples')
    copied=0
    if (dest/OLD_CARDS).is_file():
        sync_cards(dest/OLD_CARDS,dest/CARDS,prefer_incoming=False)
    if (dest/OLD_TARGET).is_file() and not (dest/TARGET).is_file():
        from speech_packages import migrate_practice
        migrate_practice(dest)
    for src,rel in source_files():
        out=dest/rel
        if (rel.parts[0]=='references' and rel.suffix=='.md') or rel.as_posix() in (
                'assets/learning/reference-versions.json','assets/learning/reference-conflicts.json'):
            continue
        if rel==DB_REL:
            merge(src,out,deferred_samples=deferred)
        elif rel==CARDS:
            sync_cards(src,out,sharded=bool(card_members(src)) if not out.is_file() else None)
        elif rel.parent==CARDS.parent and SHARD_NAME.fullmatch(rel.name):
            continue  # sync_cards writes the active archive in the destination's format.
        elif rel in (CONTEXT,TARGET):
            merge_practice(src,out)
        else:
            out.parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(src,out)
        copied+=1
    if update:
        from sample_kit import prune_legacy_sample
        prune_legacy_sample(dest)
    return copied,preserved

def install(args):
    dest=destination(args.target,args.scope,args.project,args.dest);copied,preserved=copy_install(dest,args.update)
    animation={'ok':True,'status':'skipped'}
    if not args.skip_animation_engines:
        from renderer_setup import configure
        print(f'技能已复制至 {dest}。正在配置 Manim 和 Motion Canvas。',file=sys.stderr,flush=True)
        animation=configure(dest)
    from qwen_setup import install as install_voice, supported
    voice={'status':'skipped' if args.skip_local_voice else 'unsupported'}
    if not args.skip_local_voice and supported():
        print(f'技能已复制至 {dest}。正在安装本地千问配音。',file=sys.stderr,flush=True)
        voice=install_voice()
    pronunciation = {'status': 'skipped'}
    if getattr(args, 'with_pronunciation_audit', False):
        from pronunciation_audit import install as install_audit
        print('正在安装 Pronunciada 普通话声调检测。', file=sys.stderr, flush=True)
        pronunciation = install_audit()
    report={'ok':animation['ok'],'target':args.target,'scope':args.scope,'destination':str(dest),
            'files_copied':copied,'version':version(),'preserved':preserved,
            'animation_engines':animation,'local_voice':voice,'pronunciation_audit':pronunciation}
    print(json.dumps(report,ensure_ascii=False,indent=2))
    return report['ok']

def workbuddy_metadata(root):
    path = root/'SKILL.md'
    text = path.read_text(encoding='utf-8')
    header, footer = text.removeprefix('---\n').split('\n---\n',1)
    fields = dict(WORKBUDDY_FIELDS,version=version(root))
    lines = [f'{key}: {json.dumps(value,ensure_ascii=False)}'
             for key,value in fields.items() if not re.search(r'^'+key+r':',header,re.M)]
    if lines:
        path.write_text('---\n'+header+'\n'+'\n'.join(lines)+'\n---\n'+footer,encoding='utf-8')


def build_package(folder,target,notes,slim=False):
    root = folder/'distribution'
    root.mkdir()
    slim = slim or target == 'doubao'
    for src,rel in source_files(distribution=True):
        out = root/rel
        out.parent.mkdir(parents=True,exist_ok=True)
        if rel==DB_REL:
            snapshot(src,out)
        else:
            shutil.copy2(src,out)
    # Pick up local learning in a checkout without editing either installation.
    installed=destination('codex','user',None,None)
    if (ROOT/'.git').is_dir() and installed.resolve()!=ROOT.resolve():
        merge(installed/DB_REL,root/DB_REL)
        cards=available(installed,CARDS,OLD_CARDS)
        if cards.is_file():
            sync_cards(cards,root/CARDS,prefer_incoming=False)
        for rel in (CONTEXT,TARGET):
            merge_practice(installed/rel,root/rel,prefer_incoming=False)
        sync_references(installed,root,prefer_incoming=False)
    write_reference_history(root)
    manifest=root/'skill.json'
    if manifest.is_file():
        metadata=json.loads(manifest.read_text(encoding='utf-8'))
        metadata['distribution_target']=target
        manifest.write_text(json.dumps(metadata,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    if target=='workbuddy':
        workbuddy_metadata(root)
    if slim:
        prepare_doubao(root,notes)
    elif local_profile(root):
        from doubao_distribution import DEMO, DEMO_OUTPUTS
        if any(not (root/DEMO/name).is_file() for name in DEMO_OUTPUTS):
            raise ValueError('完整包需从完整技能目录构建，以保留随包演示文件。')
    report=inspect_tree(root,target)
    stage=folder/'skill.zip'
    if report['ok']:
        with zipfile.ZipFile(stage,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=9) as z:
            for src,rel in source_files(distribution=True,root=root):
                z.write(src,PurePosixPath(NAME)/PurePosixPath(rel.as_posix()))
        report.update(verify_zip(stage,target,quiet=True,slim=slim,strict=False))
        report.pop('zip')
    return report,stage


def package(args):
    output=Path(args.output).expanduser().resolve()
    if output==ROOT.resolve() or ROOT.resolve() in output.parents:
        raise ValueError('Write package output outside the skill source directory')
    output.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        report,stage=build_package(Path(temp),args.target,args.doubao_notes,args.slim)
        if not report['ok']:
            raise ValueError('; '.join(report['errors']))
        os.replace(stage,output)
    report['zip']=str(output)
    print(json.dumps({**report,'output':str(output)},ensure_ascii=False,indent=2))


def verify_zip(path,target,quiet=False,*,slim=False,strict=True):
    path=Path(path).expanduser().resolve();errors=[]
    if not path.exists():raise ValueError(f'Missing ZIP: {path}')
    learning=None
    zip_bytes=path.stat().st_size
    with zipfile.ZipFile(path) as z:
        entries=z.infolist()
        members=[x for x in entries if not x.is_dir()]
        names=[PurePosixPath(x.filename) for x in entries]
        if len(set(names))!=len(names):
            errors.append('ZIP contains duplicate paths')
        skill=NAME+'/SKILL.md'
        if skill not in z.namelist():errors.append(f'ZIP must contain {skill}')
        for name in names:
            if name.is_absolute() or '..' in name.parts or not name.parts or name.parts[0]!=NAME or '\\' in str(name):
                errors.append(f'Unsafe ZIP path: {name}')
            if any(part in SKIP_DIRS for part in name.parts) or name.name in SKIP_FILES or name.suffix=='.pyc':
                errors.append(f'Excluded file is present: {name}')
        if target=='workbuddy' and skill in z.namelist():
            front=z.read(skill).decode('utf-8').split('\n---\n',1)[0]
            missing=[key for key in ('name','description','version',*WORKBUDDY_FIELDS)
                     if not re.search(r'^'+key+r':\s*\S',front,re.M)]
            if missing:
                errors.append('WorkBuddy SKILL.md missing: '+', '.join(missing))
        total=sum(x.file_size for x in members)
        largest=max((p.file_size for p in members),default=0)
        if target in LIMITS:
            max_count,max_total,max_file=LIMITS[target]
            if len(entries)>max_count:errors.append(f'{len(entries)} ZIP entries exceeds {target} limit {max_count}')
            if zip_bytes>max_total:errors.append(f'ZIP size {zip_bytes} bytes exceeds {target} limit {max_total}')
            if total>max_total:errors.append(f'{total} bytes exceeds {target} total limit {max_total}')
            if largest>max_file:errors.append(f'Largest file {largest} bytes exceeds {target} per-file limit {max_file}')
        release=NAME+'/VERSION'
        if not errors and release in z.namelist() and tuple(map(int,z.read(release).decode().strip().split('.'))) >= (0,26,0):
            try:
                learning=verify_contents(z,NAME,doubao=(slim or target=='doubao'))
            except (KeyError,ValueError,OSError) as exc:
                errors.append(str(exc))
    report={'ok':not errors,'target':target,'zip':str(path),'zip_bytes':zip_bytes,'files':len(members),
            'entries':len(entries),'uncompressed_bytes':total,'largest_file_bytes':largest,'errors':errors}
    if learning is not None:report['learning']=learning
    if not quiet:print(json.dumps(report,ensure_ascii=False,indent=2))
    if errors and strict:raise ValueError('; '.join(errors))
    return report

def info():
    print(json.dumps({'format':'Agent Skills','skill':NAME,'version':version(),'hosts':{
        'codex':'native SKILL.md; user or project directory',
        'claude':'native SKILL.md in Claude Code; ZIP upload in claude.ai',
        'workbuddy':'full ZIP upload; project installation uses .codebuddy/skills',
        'doubao':'Skill ZIP upload and review in Doubao Work; execution tools may require a connector/MCP',
        'deepseek':'use as the model inside an Agent Skills host; no native official-chat Skill directory',
        'agents':'explicit destination for other agentskills.io-compatible hosts',
    }},ensure_ascii=False,indent=2))

HOSTS = ('auto','codex','claude','workbuddy','doubao','universal')


def host_identity(root, project, selected='auto', environ=None):
    env=os.environ if environ is None else environ
    override=selected if selected!='auto' else env.get('PHYSICS_NOTEBOOK_HOST','auto').lower().strip()
    if override not in HOSTS:
        raise ValueError('PHYSICS_NOTEBOOK_HOST 须为 codex、claude、workbuddy、doubao 或 universal。')
    if override!='auto':
        return {'host':override,'evidence':'explicit'}
    pieces={chunk.lower() for p in (root,project) if p for chunk in Path(p).parts}
    paths={'.codex':'codex','.claude':'claude','.codebuddy':'workbuddy','.workbuddy':'workbuddy'}
    matched={host for name,host in paths.items() if name in pieces}
    signals={'codex':('CODEX_THREAD_ID','CODEX_CI','CODEX_MANAGED_BY_NPM'),
             'claude':('CLAUDECODE','CLAUDE_CODE_ENTRYPOINT'),
             'workbuddy':('WORKBUDDY_SESSION_ID','CODEBUDDY_SESSION_ID'),
             'doubao':('DOUBAO_SANDBOX','DOUBAO_WORKSPACE_ID')}
    active=[host for host,keys in signals.items()
            if any(str(env.get(key,'')).strip().lower() not in ('','0','false','no') for key in keys)]
    if len(active)==1:
        return {'host':active[0],'evidence':'session'}
    if len(matched)==1:
        return {'host':next(iter(matched)),'evidence':'install-path'}
    try:
        profile=json.loads((Path(root)/'skill.json').read_text())
        marker=profile.get('distribution_target')
    except (OSError,ValueError,AttributeError):
        marker=None
    if marker in HOSTS[1:]:
        return {'host':marker,'evidence':'bundle-target'}
    if (Path(root)/'assets/doubao-profile.json').is_file():
        return {'host':'doubao','evidence':'slim-bundle'}
    return {'host':'universal','evidence':'undetermined'}


def doctor_arguments(parser):
    parser.add_argument('--project',type=Path,help='Check the speech and font of a specific lesson')
    parser.add_argument('--host',choices=HOSTS,default='auto')
    parser.add_argument('--json',action='store_true',help='Emit JSON')
    parser.add_argument('--strict',action='store_true',help='Exit nonzero when this lesson cannot be produced locally')
    return parser


def _probe(command, *, timeout=15, cwd=None, environment=None):
    try:
        result=subprocess.run(command,cwd=cwd,env=environment,text=True,capture_output=True,timeout=timeout)
        return result.stdout.strip() if result.returncode==0 else None
    except (OSError,subprocess.SubprocessError):
        return None


def environment_doctor(project=None, selected='auto', *, root=None, probe=None):
    """Check installed tools without installing packages, using networks or spending TTS credits."""
    import importlib.util
    import shlex
    from collections import Counter

    root=Path(root or ROOT).resolve()
    project=Path(project).resolve() if project else None
    probe=probe or _probe
    identity=host_identity(root,project,selected)
    lesson={}
    errors=[]
    if project:
        try:
            lesson=json.loads((project/'lesson.json').read_text())
            if not isinstance(lesson,dict):
                raise ValueError
            from speech_plan import apply
            lesson,_=apply(project,lesson)
        except (OSError,ValueError,TypeError,KeyError):
            errors.append('检查课程目录中的 lesson.json 和 speech-plan.json。')
    scope=project or Path.cwd()
    installer=shlex.join([sys.executable,str(root/'scripts/platform_install.py')])
    app=shlex.join([sys.executable,str(root/'scripts/course.py')])
    pip=shlex.join([sys.executable,'-m','pip','install'])
    from engine_render import local_config
    try:
        cfg=local_config(root)
    except (ValueError,OSError):
        cfg={}
        errors.append('检查技能目录的 runtime-local.json。')
    checks={}
    def add(key, label, status, detail, fix=None):
        checks[key]={'label':label,'status':status,'detail':detail,**({'fix':fix} if fix else {})}
    def module(key, label, import_name, package):
        try:
            ready=importlib.util.find_spec(import_name) is not None
        except (ValueError,ImportError):
            ready=False
        add(key,label,'ready' if ready else 'missing','模块可导入' if ready else '当前 Python 缺少模块',f'{pip} {package}')
    add('python','Python','ready' if sys.version_info>=(3,11) else 'missing',
        f'{sys.version.split()[0]} · {sys.executable}',
        'brew install python' if sys.platform=='darwin' else '安装 Python 3.11+，并用该 Python 重跑 doctor')
    module('pillow','Pillow','PIL','Pillow')
    module('pymupdf','PyMuPDF','fitz','PyMuPDF')
    module('edge','Edge TTS','edge_tts','edge-tts')
    ffmpeg_fix=('brew install ffmpeg' if sys.platform=='darwin' else
                'winget install Gyan.FFmpeg' if sys.platform=='win32' else 'sudo apt install ffmpeg')
    for name in ('ffmpeg','ffprobe'):
        tool=shutil.which(name)
        output=probe([tool,'-version']) if tool else None
        add(name,name,'ready' if output else 'missing',
            output.splitlines()[0] if output else '当前 PATH 找不到可用程序',ffmpeg_fix)
    candidates=[cfg.get('tex_bin'),'/Library/TeX/texbin' if sys.platform=='darwin' else None]
    def tex_tool(name):
        path=shutil.which(name)
        if path:
            return path
        return next((str(Path(p)/name) for p in candidates if p and (Path(p)/name).is_file()),None)
    xelatex,kpse=tex_tool('xelatex'),tex_tool('kpsewhich')
    tex_version=probe([xelatex,'--version']) if xelatex else None
    xecjk=probe([kpse,'xeCJK.sty']) if kpse else None
    tex_fix=('brew install --cask mactex' if sys.platform=='darwin' else
             'winget install MiKTeX.MiKTeX' if sys.platform=='win32' else 'sudo apt install texlive-xetex texlive-lang-chinese')
    add('xelatex','XeLaTeX / xeCJK','ready' if tex_version and xecjk else 'missing',
        tex_version.splitlines()[0] if tex_version and xecjk else '需要可执行的 XeLaTeX 和 xeCJK.sty',tex_fix)
    try:
        from PIL import ImageFont
        from course import font_path
        font=font_path(lesson,scope)
        face=ImageFont.truetype(str(font),24)
        if bytes(face.getmask('物'))==bytes(face.getmask('理')):
            raise ValueError
        add('font','中文课程字体','ready',str(font))
    except (OSError,ValueError,ImportError):
        add('font','中文课程字体','missing','缺少可绘制中文的 TTF / TTC 字体',
            '安装思源黑体或 Noto CJK，并设置 PHYSICS_NOTEBOOK_FONT 或 lesson.font')
    from renderer_setup import MANIM_CHECK, BROWSER_CHECK, system_browser
    engine_fix=installer+' animation-engines'
    manim=os.environ.get('PHYSICS_MANIM_PYTHON') or cfg.get('manim_python') or sys.executable
    manim_ver=probe([manim,'-c',MANIM_CHECK],timeout=25)
    add('manim','Manim','ready' if manim_ver else 'missing',
        manim_ver.splitlines()[-1] if manim_ver else '独立 Python 环境未能完成绘图探测',engine_fix)
    node=shutil.which('node')
    node_major=probe([node,'-p','process.versions.node.split(".")[0]']) if node else None
    motion=os.environ.get('PHYSICS_ANIMATION_RUNTIME') or cfg.get('motion_canvas_runtime')
    browser=os.environ.get('CHROME_PATH') or cfg.get('chrome_path') or system_browser()
    browser=probe([node,'-e',BROWSER_CHECK,'--',browser or ''],cwd=motion,timeout=30) if (
        node_major and node_major.isdigit() and int(node_major)>=20 and motion and Path(motion).is_dir()
        and all((Path(motion)/'node_modules'/name/'package.json').is_file()
                for name in ('@motion-canvas/core','@motion-canvas/2d','vite','playwright-core'))) else None
    add('motion_canvas','Motion Canvas','ready' if browser else 'missing',
        'Node / Motion Canvas / Chromium 已通过启动探测' if browser else '需要 Node.js 20+、引擎依赖和可启动的 Chromium',engine_fix)
    from pronunciation_audit import PYTHON, MODEL, PRECISION, VERSION
    pron=probe([str(PYTHON),'-c',
                f'from pronunciada import Scorer; Scorer("zh", model={MODEL!r}, precision={PRECISION!r}, threads=1); print("ready")'],
               timeout=25,environment={**os.environ,'HF_HUB_OFFLINE':'1','TRANSFORMERS_OFFLINE':'1'}) if PYTHON.is_file() else None
    add('pronunciada','Pronunciada','ready' if pron else 'missing',
        f'{VERSION} · 本地模型可载入' if pron else '本地 Python 或声调模型不可用',installer+' pronunciation-audit')
    from voice import environment, KEYS, DEFAULTS
    from qwen_setup import supported
    from qwen_voice import config as qwen_config
    speech=lesson.get('speech',{})
    if not isinstance(speech,dict):
        speech={}
        errors.append('课程 speech 配置须为对象。')
    weights=0
    complete_weights=False
    try:
        from qwen_setup import managed_config
        base_qwen={**managed_config(),**cfg.get('qwen',{}),**speech.get('qwen',{})}
        model=Path(base_qwen['model']).expanduser() if base_qwen.get('model') else None
        if model is not None and not model.is_absolute():
            model=scope/model
        weights=sum(p.is_file() and p.stat().st_size>0 for p in model.glob('*.safetensors')) if model else 0
        complete_weights=bool(model and weights and (model/'config.json').is_file())
        if complete_weights:
            for index in model.glob('*.safetensors.index.json'):
                mapped=json.loads(index.read_text()).get('weight_map',{}).values()
                complete_weights=complete_weights and all((model/n).is_file() and (model/n).stat().st_size>0 for n in mapped)
        chosen=qwen_config(scope,speech)
        qwen_ready=complete_weights and bool(probe([chosen['python'],'-c','import mlx_audio; print("ready")']))
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        qwen_ready=False
    qwen_fix=installer+' local-voice' if supported() else (
        '按参考文档在 Windows 合成后导入逐句录音，或选择可用的远程 TTS')
    add('qwen_weights','本地 Qwen 权重','ready' if complete_weights else 'missing',
        f'检测到 {weights} 个有效权重文件' if complete_weights else '模型目录、配置或权重文件不完整',qwen_fix)
    add('qwen','本地 Qwen 配音','ready' if qwen_ready else 'missing',
        '权重、运行时和参考音色已就绪' if qwen_ready else '核对模型、MLX 运行时及参考录音',qwen_fix)
    try:
        env=environment(scope) if project else dict(os.environ)
    except OSError:
        env=dict(os.environ)
        errors.append('课程 .env 当前无法读取。')
    active=speech.get('backend') if project and lesson else None
    for backend,key in KEYS.items():
        present=bool(env.get(key,'').strip())
        add('tts_'+backend,backend,'configured' if present else 'missing',
            '凭据已配置，实际合成待试音' if present else f'缺少 {key}',
            f'在环境或项目 .env 设置 {key}，随后运行本课试音')
    if active=='user':
        from production_workflow import cue_rows
        rows=[cue for _,cue in cue_rows(lesson)]
        def available(cue):
            audio=cue.get('audio')
            return isinstance(audio,str) and (scope/Path(audio).expanduser()).is_file()
        ready=bool(rows) and all(map(available,rows))
        add('tts_user','已有分段录音','ready' if ready else 'missing',
            f'{sum(map(available,rows))}/{len(rows)} 段存在','把分段录音放进项目，并把路径写入各句的 audio 字段')
    chosen_key=active if active in ('edge','qwen') else 'tts_'+active if isinstance(active,str) else None
    if active and active not in DEFAULTS:
        errors.append('课程 TTS 引擎配置无法识别。')
    board_ready=all(checks[k]['status']=='ready' for k in ('python','pillow','font','ffmpeg','ffprobe'))
    engines=[key for key in ('manim','motion_canvas') if checks[key]['status']=='ready']
    chosen=(lesson.get('renderer') or '').replace('-','_')
    supports_scene=(chosen in engines if chosen in ('manim','motion_canvas') else bool(engines))
    if lesson and lesson.get('kind')!='problem' and chosen=='notebook':
        supports_scene=True
    local_render=board_ready and supports_scene
    missing_sandbox=not board_ready or not engines
    mode='local' if local_render else 'remote_handoff'
    tts_ready=not active or checks.get(chosen_key,{}).get('status') in ('ready','configured')
    report={'version':version(root),**identity,'mode':mode,'renderers':engines,'tts_backend':active,'checks':checks,
            'configuration_issues':errors,'status_counts':dict(Counter(c['status'] for c in checks.values())),
            'ok':bool(local_render and tts_ready and not errors),
            'sandbox_limited':bool(missing_sandbox and (identity['host']=='doubao' or not board_ready))}
    if mode=='remote_handoff':
        report['handoff']={
            'label':'完整讲稿 + 教案 + LaTeX/TikZ 讲义 + 远程 TTS 音频包',
            'next':['保留完整逐句讲稿、教案及 LaTeX/TikZ 讲义源稿。',
                    '按已批准的音色与语速出分段音频，附 cue、原句、文件和指纹；等待试音或远程服务时先交分段清单。',
                    '把项目交给具备渲染能力的环境，先生成第 4 步无配音预览，得到人工确认后继续正式配音与合成。']}
    if project:
        report['next_check']=app+' status '+shlex.quote(str(project))
    return report


def print_doctor(args):
    report=environment_doctor(args.project,args.host)
    if args.json:
        print(json.dumps(report,ensure_ascii=False,indent=2))
    else:
        print(f'物理板书课体检 {report["version"]} · {report["host"]} ({report["evidence"]})')
        for item in report['checks'].values():
            label={'ready':'就绪','configured':'已配置，待试音','missing':'待处理'}[item['status']]
            print(f'{label}  {item["label"]}  {item["detail"]}')
            if item.get('fix') and item['status']=='missing':
                print('  '+item['fix'])
        for issue in report['configuration_issues']:
            print('待处理  '+issue)
        if 'handoff' in report:
            print(report['handoff']['label'])
            for item in report['handoff']['next']:
                print('  '+item)
    return 1 if args.strict and not report['ok'] else 0


def main():
    parser=argparse.ArgumentParser(description=__doc__);sub=parser.add_subparsers(dest='command',required=True)
    sub.add_parser('info')
    doctor_arguments(sub.add_parser('doctor'))
    check=sub.add_parser('check')
    p=sub.add_parser('install');p.add_argument('--target',choices=['codex','claude','workbuddy','agents'],required=True);p.add_argument('--scope',choices=['user','project'],default='user');p.add_argument('--project');p.add_argument('--dest');p.add_argument('--update',action='store_true')
    p.add_argument('--skip-local-voice',action='store_true',help='Skip local Qwen setup')
    p.add_argument('--skip-animation-engines',action='store_true',help='Skip Manim and Motion Canvas setup')
    p.add_argument('--with-pronunciation-audit',action='store_true',help='Install local Mandarin tone detection')
    p=sub.add_parser('animation-engines',help='Configure or verify the installed animation engines')
    p.add_argument('--runtime-dir',help='Use a specific directory for managed animation environments')
    sub.add_parser('local-voice',help='Install or resume the local Qwen runtime and model')
    sub.add_parser('pronunciation-audit',help='Install or verify the local Mandarin tone detector')
    pack=sub.add_parser('package');pack.add_argument('--output',required=True)
    verify=sub.add_parser('verify');verify.add_argument('zip')
    for command in (check,pack,verify):
        command.add_argument('--target',choices=LIMITS,default='universal')
        command.add_argument('--slim',action='store_true',help='Explicitly use the slim asset profile')
    for command in (check,pack):
        command.add_argument('--doubao-notes',choices=('index','full'),default='index',
                             help='Keep classroom note indexes or complete notes in the slim distribution')
    p=sub.add_parser('restore-doubao',help='Restore original recordings or notes from the matching full ZIP')
    p.add_argument('zip',type=Path)
    p.add_argument('--only',choices=('all','samples','notes'),default='all')
    args=parser.parse_args()
    if args.command=='doctor':sys.exit(print_doctor(args))
    if args.command=='info':info()
    elif args.command=='check':
        report=inspect(args.target,args.doubao_notes,args.slim);print(json.dumps(report,ensure_ascii=False,indent=2));sys.exit(0 if report['ok'] else 1)
    elif args.command=='install':
        sys.exit(0 if install(args) else 1)
    elif args.command=='animation-engines':
        from renderer_setup import configure
        report=configure(ROOT,args.runtime_dir)
        print(json.dumps(report,ensure_ascii=False,indent=2))
        sys.exit(0 if report['ok'] else 1)
    elif args.command=='local-voice':
        from qwen_setup import install as install_voice
        print(json.dumps(install_voice(),ensure_ascii=False,indent=2))
    elif args.command=='pronunciation-audit':
        from pronunciation_audit import install as install_audit
        print(json.dumps(install_audit(), ensure_ascii=False, indent=2))
    elif args.command=='package':package(args)
    elif args.command=='restore-doubao':
        verify_zip(args.zip,'universal',quiet=True)
        print(json.dumps(restore_doubao(ROOT,args.zip.expanduser(),NAME,args.only),ensure_ascii=False,indent=2))
    else:verify_zip(args.zip,args.target,slim=args.slim)

if __name__=='__main__':
    try:main()
    except (ValueError,OSError,zipfile.BadZipFile) as e:print(f'ERROR: {e}',file=sys.stderr);sys.exit(1)
