#!/usr/bin/env python3
"""Register local problem/solution sources without pretending to transcribe them."""
import argparse,hashlib,json,shutil
from pathlib import Path

REMINDER='请同时提供题目和参考解答（图片、PDF 或文字均可）；只有题目时也可先独立求解，再补全推导。'

def register(project,problem_files,solution_files=(),self_solve=False):
    project=Path(project).resolve();project.mkdir(parents=True,exist_ok=True)
    target=project/'input-manifest.json'
    if target.exists():raise ValueError('input-manifest.json already exists; edit the existing registration to preserve review notes')
    if not problem_files:raise ValueError('Provide at least one problem source')
    def copy_files(values,role):
        records=[];folder=project/'inputs'/role;folder.mkdir(parents=True,exist_ok=True)
        for index,value in enumerate(values,1):
            source=Path(value).expanduser().resolve()
            if not source.is_file():raise ValueError(f'Missing {role} source: {source}')
            dest=folder/(f'{index:02d}-'+source.name);shutil.copy2(source,dest)
            records.append({'file':str(dest.relative_to(project)),'sha256':hashlib.sha256(dest.read_bytes()).hexdigest()})
        return records
    # Resolve every source before writing a partially populated manifest.
    for value in [*problem_files,*solution_files]:
        if not Path(value).expanduser().is_file():raise ValueError(f'Missing input file: {value}')
    manifest={'version':1,'problem_sources':copy_files(problem_files,'problem'),
              'solution_sources':copy_files(solution_files,'solution'),'solution_origin':'reference' if solution_files else 'self_solved' if self_solve else 'not_supplied',
              'statement_file':None,'solution_file':None,'recognition_reviewed':False,'solution_reviewed':False,
              'formula_format':'latex','formulas_reviewed':False,
              'diagram':{'mode':None,'sources':[]},'reminder':REMINDER}
    target.write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n')
    return {'manifest':str(target),'problem_sources':len(problem_files),'solution_sources':len(solution_files),
            'recognition':'pending agent transcription and review','reminder':REMINDER}

IMAGE_TEMPLATE_WORDS={
    'inclined-plane':('斜面','倾斜轨道','沿坡'),
    'spring-oscillator':('弹簧','劲度系数','弹性振子','简谐振动'),
    'magnetic-arc':('磁场','带电粒子','洛伦兹力','回旋半径'),
    'orbital-sketch':('卫星','天体','行星','绕行','万有引力','椭圆轨道'),
    'collision-sketch':('碰撞','相撞','恢复系数','粘在一起','完全非弹性'),
    'projectile-trajectory':('平抛','斜抛','抛体','水平抛出'),
    'electric-dipole':('电偶极','偶极层'),
    'gaussian-surface':('高斯定理','高斯面','电通量'),
    'circuit-loop':('闭合电路','电路','电源','电阻'),
    'thin-lens':('薄透镜','焦距','凸透镜'),
    'wave-profile':('机械波','波形','驻波','波长'),
}
EXAMPLE_FOR_COMPONENT={'inclined-plane':'incline','gaussian-surface':'gauss','electric-dipole':'electric-field-intro'}


def check_picture(value):
    from PIL import Image

    path=Path(value).expanduser().resolve()
    try:
        with Image.open(path) as img:
            if img.format not in ('PNG','JPEG','WEBP','TIFF','BMP','GIF'):
                raise ValueError
            img.verify()
    except (OSError,ValueError,Image.DecompressionBombError):
        raise ValueError(f'此文件无法作为题目原图，请转成清晰的 PNG 或 JPEG。{path}') from None
    return path


def read_recognition(path):
    if path is None:
        return None
    source=Path(path)
    if source.stat().st_size>512_000:
        raise ValueError('识别稿超过 512 KB，请分题处理。')
    data=json.loads(source.read_text(encoding='utf-8'))
    optional={'title','statement','known','process','asks','uncertain','solution','component'}
    if not isinstance(data,dict) or not data.keys()<=optional:
        raise ValueError('识别稿需为对象，仅含 title、statement、known、process、asks、uncertain、solution、component。')
    if not isinstance(data.get('statement'),str) or not data['statement'].strip():
        raise ValueError('识别稿必须含完整 statement，含公式的行使用 LaTeX 数学定界符。')
    for name in ('title','statement','solution','component'):
        if name in data and (not isinstance(data[name],str) or len(data[name])>50_000):
            raise ValueError(f'识别稿的 {name} 须为文本。')
    for name in ('known','process','asks','uncertain'):
        parts=data.get(name,[])
        if not isinstance(parts,list) or any(not isinstance(r,str) or not r.strip() or len(r)>5000 for r in parts):
            raise ValueError(f'识别稿的 {name} 须为非空文本的数组。')
    if not (data.get('known') and data.get('process') and data.get('asks')):
        raise ValueError('识别稿需列出已知条件、物理过程和待求量。')
    for value in [data['statement'],data.get('solution',''),
                  *(v for k in ('known','process','asks','uncertain') for v in data.get(k,[]))]:
        image_latex(value)
    if 'component' in data:
        from components import CATALOG
        if data['component'] not in CATALOG:
            raise ValueError('component 须为技能内置组件 ID。')
    return data


def image_latex(text):
    """Keep OCR math inside the formula subset used by problem cards."""
    import re
    from cards import problem_latex

    body,formulas=problem_latex(text)
    allowed=set(('frac dfrac tfrac sqrt text textrm mathrm mathbf mathit mathsf mathcal mathbb boldsymbol '
        'vec overrightarrow overline underline hat dot ddot tilde bar left right middle big Big bigg Bigg '
        'sin cos tan cot arctan arcsin arccos log ln exp lim min max sum prod int iint oint '
        'le leq ge geq ne neq approx simeq propto sim equiv pm mp cdot cdots ldots times div circ degree '
        'infty partial nabla perp parallel angle triangle therefore because in notin subset supset '
        'to rightarrow leftarrow longrightarrow Rightarrow implies mapsto lvert rvert vert Vert '
        'quad qquad units ul lbrack rbrack langle rangle begin end limits nolimits '
        'alpha beta gamma delta epsilon varepsilon zeta eta theta vartheta iota kappa lambda mu nu xi '
        'pi varpi rho varrho sigma varsigma tau upsilon phi varphi chi psi omega '
        'Gamma Delta Theta Lambda Xi Pi Sigma Upsilon Phi Psi Omega '
        'displaystyle scriptstyle operatorname hspace geqslant leqslant boxed cfrac binom mod pmod').split())
    environments={'aligned','gathered','cases','matrix','pmatrix','bmatrix','vmatrix','Vmatrix','split'}
    for formula in formulas:
        if ('^^' in formula or re.search(r'(?<!\\)[%#$]',formula)
                or any(name not in allowed for name in re.findall(r'\\([A-Za-z]+)',formula))
                or any(name not in environments for name in re.findall(r'\\(?:begin|end)\s*\{([^{}]+)\}',formula))):
            raise ValueError(f'题面公式含不支持的 LaTeX 指令，先把这一式改成标准数学排版。{formula[:100]}')
    return body


def match_image_template(recognition):
    from components import CATALOG

    if not recognition:
        return {'component':None,'example':'starter','reason':'待识别完整题意'}
    if component:=recognition.get('component'):
        return {'component':component,'example':EXAMPLE_FOR_COMPONENT.get(component,'components'),
                'reason':'宿主视觉根据题面和图形选择'}
    text=' '.join([recognition['statement'],*recognition['known'],*recognition['process']])
    ranked=[]
    for component,words in IMAGE_TEMPLATE_WORDS.items():
        hits=[word for word in words if word in text]
        if hits:
            ranked.append((sum(len(word) for word in hits),component,hits))
    if not ranked:
        return {'component':None,'example':'starter','reason':'题面无明确匹配，待绘制模型'}
    _,component,hits=max(ranked,key=lambda row:row[0])
    return {'component':component,'example':EXAMPLE_FOR_COMPONENT.get(component,'components'),
            'reason':CATALOG[component]+' · '+'、'.join(hits)}


def sketch_tikz(component):
    from components import expand_component

    lines=[r'\begin{tikzpicture}[x=.014cm,y=-.014cm,line cap=round,line join=round]']
    if component is None:
        lines.append(r'\node[anchor=west] at (145,410) {依据题设补绘物理图};')
    else:
        actions,_=expand_component({'type':'component','name':component},'model')
        def point(pair):
            return f'({pair[0]:.3f},{pair[1]:.3f})'
        for action in actions:
            kind=action['type']
            if kind in ('line','arrow','dashed_line'):
                style={'line':'','arrow':'[->]','dashed_line':'[dashed]'}[kind]
                lines.append(r'\draw'+style+' '+point(action['from'])+' -- '+point(action['to'])+';')
            elif kind=='stroke':
                lines.append(r'\draw '+ ' -- '.join(map(point,action['points']))+';')
            elif kind=='rect':
                x,y=action['x'],action['y']
                lines.append(r'\draw '+point((x,y))+' rectangle '+point((x+action['w'],y+action['h']))+';')
            elif kind in ('ellipse','dashed_circle'):
                rx=action.get('rx',action.get('radius'))
                ry=action.get('ry',rx)
                style='[dashed]' if kind=='dashed_circle' else ''
                lines.append(r'\draw'+style+' '+point(action['center'])+f' ellipse [x radius={rx},y radius={ry}];')
            elif kind=='charge':
                label=action.get('label','q')
                sign='+' if action.get('sign',1)>0 else '-'
                lines.append(r'\node[circle,draw,inner sep=2pt] at '+point(action['center'])
                             +' {$'+sign+label+'$};')
            elif kind in ('text','math'):
                label=('$'+action['latex']+'$') if kind=='math' else image_latex(action['text'])
                lines.append(r'\node[anchor=west] at '+point((action['x'],action['y']))+' {'+label+'};')
    return '\n'.join([*lines,r'\end{tikzpicture}',''])


IMAGE_DRAFT_FILES=('lesson.json','speech-plan.json','input-manifest.json','题目.tex','参考解答.tex','学生讲义.tex','model.tikz')


def image_draft(project, lesson, plan, manifest, data):
    from production_workflow import save
    from handout_bundle import digest

    match=match_image_template(data)
    statement=data['statement'] if data else '待对照原图录入完整题面。'
    if data and data.get('title') and (not lesson.get('title') or lesson['title']=='题目备课'):
        lesson['title']=data['title']
    lesson.setdefault('title','题目备课')
    page=dict(id='p01',title='题面',problem_id='image-problem',
              problem={'text':statement,'rect':[145,100,1015,500],'font_size':21},
              cues=[{'id':'read-image-problem','text':'题面'}])
    diagram=dict(id='p02',title='物理模型',problem_id='image-problem',
                 cues=[{'id':'show-image-model','text':'物理模型','actions':[]}])
    if match['component']:
        diagram['layout']={'preset':'lesson-board','zones':{'intake-diagram':[160,110,1000,530]}}
        diagram['cues'][0]['actions'].append({'type':'component','id':'image-model','name':match['component'],
                                             'relative_to':'intake-diagram'})
    lesson.update(kind='problem',pages=[page,diagram],handout='学生讲义.tex',handout_source='学生讲义.tex',
                  review_assets=['题目.tex','model.tikz','recognition.json'],image_intake=match)
    plan['cues']={'read-image-problem':{'role':'read_problem','tts':'请对照题面，编写这一段完整口播。'},
                  'show-image-model':{'role':'model','tts':'补充图中各量、物理过程和建模条件。'}}
    (project/'题目.tex').write_text(image_latex(statement)+'\n',encoding='utf-8')
    (project/'model.tikz').write_text(sketch_tikz(match['component']),encoding='utf-8')
    (project/'学生讲义.tex').write_text(r'''\documentclass[UTF8]{ctexart}
\usepackage{amsmath,amssymb,tikz}
\title{物理习题}
\date{}
\begin{document}
\maketitle
\section*{题目}
\input{题目.tex}
\section*{物理模型}
\begin{center}
\input{model.tikz}
\end{center}
\end{document}
''',encoding='utf-8')
    if data and data.get('solution'):
        (project/'参考解答.tex').write_text(image_latex(data['solution'])+'\n',encoding='utf-8')
        manifest['solution_file']='参考解答.tex'
        lesson['review_assets'].append('参考解答.tex')
    manifest['statement_file']='题目.tex' if data else None
    manifest['image_intake']={'status':'awaiting_review' if data else 'awaiting_transcription',
                              'template':match,'uncertain':(data or {}).get('uncertain',[])}
    save(project/'input-manifest.json',manifest)
    save(project/'lesson.json',lesson)
    save(project/'speech-plan.json',plan)
    save(project/'recognition.json',data or {'status':'awaiting_transcription'})
    save(project/'image-intake-state.json',{'state':manifest['image_intake']['status'],
          'draft_files':{n:digest(project/n) for n in IMAGE_DRAFT_FILES if (project/n).is_file()}})
    return match


def init_images(project, problems, solutions, recognized, lesson):
    import tempfile
    from classroom_workflow import start

    problems=list(map(check_picture,problems))
    solutions=list(map(check_picture,solutions))
    data=read_recognition(recognized)
    if data and data.get('solution') and not solutions:
        raise ValueError('识别稿提供了参考解答，请一起登记其原图。')
    if project.exists() and (not project.is_dir() or any(project.iterdir())):
        raise ValueError('一图起课使用新建或空的课程目录。')
    project.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=project.parent,prefix='.image-lesson-') as folder:
        draft=Path(folder)/'draft'
        register(draft,problems,solutions)
        manifest=json.loads((draft/'input-manifest.json').read_text())
        plan={'version':1,'defaults':{'role':'explain'},'cues':{}}
        match=image_draft(draft,lesson,plan,manifest,data)
        if project.exists():
            project.rmdir()
        draft.rename(project)
    start(project,'problem',lesson.get('source_type'))
    return match


def import_recognition(project, source):
    from handout_bundle import digest
    from revision_ledger import edit_lock

    data=read_recognition(source)
    with edit_lock(project,'.image-intake.lock'):
        state=json.loads((project/'image-intake-state.json').read_text())
        known=state.get('draft_files',{})
        if state.get('state')!='awaiting_transcription' or any(
                (project/n).is_file()!=(n in known) or (n in known and digest(project/n)!=known[n])
                for n in IMAGE_DRAFT_FILES):
            raise ValueError('课程骨架已修改或已有识别稿，请在当前教案中编辑这些材料。')
        lesson=json.loads((project/'lesson.json').read_text())
        plan=json.loads((project/'speech-plan.json').read_text())
        manifest=json.loads((project/'input-manifest.json').read_text())
        if data.get('solution') and not manifest['solution_sources']:
            raise ValueError('识别稿提供了参考解答，请先登记其原图。')
        return image_draft(project,lesson,plan,manifest,data)


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('project');p.add_argument('--problem',action='append',required=True)
    p.add_argument('--solution',action='append',default=[]);p.add_argument('--self-solve',action='store_true');a=p.parse_args()
    from production_workflow import project_command
    return project_command(a.project, getattr(a,'command','intake'), _run_cli, a, p)


def _run_cli(a, p):
    try:print(json.dumps(register(a.project,a.problem,a.solution,a.self_solve),ensure_ascii=False,indent=2))
    except (ValueError,OSError) as e:p.exit(1,f'ERROR: {e}\n')

if __name__=='__main__':main()
