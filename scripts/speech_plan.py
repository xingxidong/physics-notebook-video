"""Load and validate the v0.4 teacher-delivery sidecar."""
import copy,json,re
from pathlib import Path
from oralize import oralize_latex, render_parts
from pronunciation import GREEK, letter_bindings, resolve_readings, spoken_symbols

GROUP_CHARS = 90
GROUP_SECONDS = 20
INLINE_MATH = re.compile(r'\\\((.+?)\\\)|\$\$(.+?)\$\$|(?<![\\$])\$([^$\n]+)\$(?!\$)', re.DOTALL)

ROLE_PRESETS={
    'legacy':{},
    'read_problem':{'speed':1.00,'pause_before':0.05,'pause_after':0.55},
    'observe':{'speed':0.96,'pause_before':0.12,'pause_after':0.65},
    'model':{'speed':0.93,'pause_before':0.18,'pause_after':0.75},
    'derive':{'speed':0.97,'pause_before':0.08,'pause_after':0.65},
    'key_turn':{'speed':0.92,'pause_before':0.28,'pause_after':0.85},
    'conclusion':{'speed':0.91,'pause_before':0.22,'pause_after':1.00},
    'physical_meaning':{'speed':0.95,'pause_before':0.15,'pause_after':0.85},
    'transition':{'speed':1.00,'pause_before':0.08,'pause_after':0.50},
    'explain':{'speed':0.97,'pause_before':0.08,'pause_after':0.70},
}
CLASSROOM_ROLES={
    'read_problem':{'speed':1.02,'pause_before':.04,'pause_after':.25},
    'observe':{'speed':.99,'pause_before':.06,'pause_after':.35},
    'model':{'speed':.97,'pause_before':.08,'pause_after':.35},
    'derive':{'speed':1.00,'pause_before':.04,'pause_after':.22},
    'key_turn':{'speed':.96,'pause_before':.12,'pause_after':.55},
    'conclusion':{'speed':.98,'pause_before':.08,'pause_after':.70},
    'physical_meaning':{'speed':1.00,'pause_before':.06,'pause_after':.35},
    'transition':{'speed':1.04,'pause_before':.04,'pause_after':.15},
    'explain':{'speed':1.00,'pause_before':.04,'pause_after':.25},
}
# In role order: read_problem, observe, model, derive, key_turn, conclusion,
# physical_meaning, transition, explain. Times are seconds, pace is a multiplier.
TEACHING_ROLE_ORDER=tuple(CLASSROOM_ROLES)
TEACHING_PRESETS={
    'competition-deep': {
        'roles':((1,.05,.32),(1,.08,.37),(.96,.12,.48),(1,.06,.23),(.94,.15,.54),
                 (.97,.10,.6),(.97,.09,.38),(1.03,.04,.16),(1,.06,.29)),
        'basis':'把模型依据、临界条件和关键取舍展开，收尾回扣决定结果的那一步。',
        'repeat':'第一次在推导中解释关键条件，最后用同一条件解释结果。',
        'persistent':[4,5], 'budget':(.45,.30), 'minutes':[45,180],
    },
    'highschool-intro': {
        'roles':((.99,.05,.3),(.97,.10,.46),(.97,.09,.40),(1,.06,.27),(.95,.14,.53),
                 (.97,.10,.56),(.98,.09,.43),(1.02,.04,.16),(.99,.06,.32)),
        'basis':'先观察现象，用直观问题引入，再用定义和一个简单情形说明。',
        'repeat':'用起初的观察问题回扣定律，并在近迁移小例中再用一次。',
        'persistent':[3,4], 'budget':(.35,.35),
    },
    'problem-drill': {
        'roles':((1.03,.05,.24),(1,.06,.27),(.99,.07,.34),(1.04,.04,.20),(.97,.10,.46),
                 (1,.08,.44),(1,.07,.31),(1.05,.03,.14),(1.02,.04,.26)),
        'basis':'定位题眼后把完整推导写清，合并重复的代数说明，收束时说清通法。',
        'repeat':'做完变式时重新指出同一个判据。',
        'persistent':[3,3], 'budget':(.50,.25),
    },
    'article-lecture': {
        'roles':((1,.04,.26),(.98,.08,.40),(.97,.10,.43),(1,.05,.25),(.95,.12,.5),
                 (.98,.08,.52),(.96,.09,.46),(1.02,.04,.16),(.99,.06,.30)),
        'basis':'沿图、数据和模型假设展开，把主要结论落回能观察的物理量。',
        'repeat':'在读图和结果归纳时各说一次结论的适用条件。',
        'persistent':[3,4], 'budget':(.40,.32),
    },
}


def teaching_preset(lesson):
    name=lesson.get('teaching_preset')
    if name is None:
        return None
    if not isinstance(name,str) or name not in TEACHING_PRESETS:
        raise ValueError(f'未知教学预设 {name!r}。')
    return TEACHING_PRESETS[name]


def lesson_paces(lesson):
    """The audition must contain actual samples for the rates the lesson uses."""
    if not teaching_preset(lesson):
        return set()
    return {c.get('_delivery_pace',1.0) for p in lesson['pages'] for c in p['cues']} - {1.0}


DELIVERY_FIELDS=('join_with_previous','tts','tts_parts','role','speed','pitch','volume','emotion','pause_before','pause_after','pause','pause_reason','emphasis','minimax_pronunciation','plain_pronunciation','speech_group','symbol_readings')

def _safe_sidecar(project,value):
    path=(project/value).resolve()
    try:path.relative_to(project)
    except ValueError:raise ValueError('speech_plan must stay inside the lesson project') from None
    return path

def _clean(value):return ''.join(c for c in str(value) if c.isalnum())

def spoken_length(cue, lexicon=None):
    """Count pronunciation after structured or inline formulas have been read out."""
    text = cue.get('spoken_tts', cue.get('tts', cue.get('text', '')))
    if 'tts_parts' in cue:
        text = render_parts(cue['tts_parts'], lexicon)

    def expand(match):
        formula = next(part for part in match.groups() if part is not None)
        return oralize_latex(formula, lexicon)

    expanded = INLINE_MATH.sub(expand, text)
    size = len(_clean(expanded))
    for token in spoken_symbols(expanded):
        symbol = token.group().lower()
        size += 2 if symbol == 'w' else len(GREEK.get(symbol, symbol))-1
    return size

def apply(project,lesson):
    """Merge speech-plan.json into a copied lesson and return metadata."""
    project=Path(project).resolve();lesson=copy.deepcopy(lesson);setting=lesson.get('speech_plan')
    path=None
    if setting is not False:
        candidate=_safe_sidecar(project,setting if isinstance(setting,str) else 'speech-plan.json')
        if candidate.exists():path=candidate
        elif isinstance(setting,str):raise ValueError(f'Missing speech plan: {candidate.name}')
    plan={'version':1,'cues':{}}
    if path:
        plan=json.loads(path.read_text())
        if plan.get('version')!=1 or not isinstance(plan.get('cues'),dict):raise ValueError('speech-plan.json needs version 1 and a cues object')
    if isinstance(plan.get('speech'),dict):lesson['speech']={**lesson.get('speech',{}),**plan['speech']}
    custom=plan.get('roles',{})
    if not isinstance(custom,dict):raise ValueError('speech-plan roles must be an object')
    profile=plan.get('delivery_profile',lesson.get('speech',{}).get('delivery_profile','classic'))
    if profile not in ('classic','classroom'):raise ValueError('delivery_profile must be classic or classroom')
    roles=copy.deepcopy(ROLE_PRESETS)
    if profile=='classroom':
        for name,settings in CLASSROOM_ROLES.items():roles[name].update(settings)
        lesson.setdefault('speech',{}).setdefault('trim_edges',True)
    if lesson.get('speech',{}).get('backend')=='qwen':
        for settings in roles.values():settings['speed']=1.0
    preset=teaching_preset(lesson)
    paces={}
    if preset:
        for name,(pace,before,after) in zip(TEACHING_ROLE_ORDER,preset['roles'],strict=True):
            roles[name].update(pause_before=before,pause_after=after)
            paces[name]=pace
    for name,value in custom.items():
        if not isinstance(value,dict):raise ValueError(f'Custom speech role {name} must be an object')
        roles[name]={**roles.get(name,{}),**value}
    defaults=plan.get('defaults',{})
    if not isinstance(defaults,dict):raise ValueError('speech-plan defaults must be an object')
    entries=plan.get('cues',{});used=set();resolved=[];lexicon={**lesson.get('pronunciation',{}),**plan.get('pronunciation',{})}
    for pi,page in enumerate(lesson.get('pages',[])):
        for ci,original in enumerate(page.get('cues',[])):
            cid=original.setdefault('id',f'{page.get("id",f"p{pi+1:02d}")}-c{ci+1:02d}')
            entry=entries.get(cid,{})
            if not isinstance(entry,dict):raise ValueError(f'Speech plan cue {cid} must be an object')
            used.add(cid);role=entry.get('role',original.get('role',defaults.get('role','explain' if path or preset else 'legacy')))
            if role not in roles:raise ValueError(f'Unknown speech role {role!r} in cue {cid}')
            delivery={**roles[role],**defaults}
            delivery.update({k:original[k] for k in DELIVERY_FIELDS if k in original})
            explicit_speed=any('speed' in item for item in (custom.get(role,{}),defaults,original,entry))
            delivery.update(entry);delivery['role']=role
            if 'speed' in delivery and not explicit_speed:
                original['_preset_speed']=True
            if preset:
                original['_delivery_pace']=paces.get(role,1.0)
            if 'join_with_previous' in delivery and not isinstance(delivery['join_with_previous'],bool):
                raise ValueError(f'{cid}: join_with_previous must be true or false')
            if 'tts_parts' in delivery:delivery['tts']=render_parts(delivery['tts_parts'],lexicon)
            delivery.pop('tts_parts',None)
            delivery.setdefault('tts',original.get('text',''))
            if 'pause' in delivery and 'pause_after' not in entry and 'pause_after' not in original:delivery['pause_after']=delivery['pause']
            delivery.pop('pause',None)
            for key in DELIVERY_FIELDS:
                if key in delivery and key!='tts':original[key]=delivery[key]
            original['tts']=delivery['tts'];original['pause']=delivery.get('pause_after',.7);original['pause_before']=delivery.get('pause_before',0)
            names = letter_bindings(original['tts'], delivery.get('symbol_readings'))
            original.pop('symbol_readings', None)
            original.pop('spoken_tts', None)
            if names:
                original['symbol_readings'] = names
                original['spoken_tts'] = resolve_readings(original['tts'], names)
            emphasis=delivery.get('emphasis',[])
            if not isinstance(emphasis,list) or any(not isinstance(x,str) for x in emphasis):raise ValueError(f'{cid}: emphasis must be a list of words')
            missing=[x for x in emphasis if _clean(x) not in _clean(original['tts'])]
            if missing:raise ValueError(f'{cid}: emphasis words are absent from narration: {missing}')
            resolved.append({'id':cid,**{k:original[k] for k in ('role','tts','spoken_tts','speed','pitch','volume','emotion','pause_before','pause') if k in original},'emphasis':emphasis})
    unknown=sorted(set(entries)-used)
    if unknown:raise ValueError(f'Speech plan refers to unknown cue ids: {unknown}')
    # A speech_group is one continuous teacher thought.  Only adjacent cues may
    # share it, so the recorded take never has to be cut and resumed later.
    for page in lesson.get('pages',[]):
        closed=set();active=None;chars=0;group_pace=1.0
        for cue in page.get('cues',[]):
            group=cue.get('speech_group')
            if group is not None and (not isinstance(group,str) or not group.strip()):
                raise ValueError(f'{cue["id"]}: speech_group must be a non-empty name')
            if group != active:
                if active is not None:closed.add(active)
                active=group;chars=0;group_pace=cue.get('_delivery_pace',1.0)
            if group is not None:
                if preset:cue['_delivery_pace']=group_pace
                if group in closed:raise ValueError(f'{cue["id"]}: speech_group must stay in one continuous run')
                chars+=len(_clean(cue['tts']))
                if chars>220:raise ValueError(f'{cue["id"]}: one speech_group keeps to about 220 spoken characters')
    if preset:
        for cue,summary in zip((c for p in lesson['pages'] for c in p['cues']),resolved,strict=True):
            summary['delivery_pace']=cue['_delivery_pace']
    return lesson,{'source':path.name if path else 'lesson.json','resolved':resolved,'roles':roles,'delivery_profile':profile}

def externalize(lesson):
    """Move legacy cue narration and delivery fields into a sidecar document."""
    lesson=copy.deepcopy(lesson);cues={}
    for pi,page in enumerate(lesson.get('pages',[])):
        for ci,cue in enumerate(page.get('cues',[])):
            cid=cue.setdefault('id',f'{page.get("id",f"p{pi+1:02d}")}-c{ci+1:02d}')
            entry={}
            for key in DELIVERY_FIELDS:
                if key in cue:entry[key]=cue.pop(key)
            if 'tts' in entry:cue.setdefault('text',entry['tts'])
            if 'pause' in entry:entry['pause_after']=entry.pop('pause')
            entry.setdefault('role','explain');cues[cid]=entry
    lesson['speech_plan']='speech-plan.json'
    return lesson,{'version':1,'defaults':{'role':'explain'},'cues':cues}
