"""Offline review controls and verified batch import for the current listening reel."""
from copy import deepcopy
from html import escape
import json
import math
from pathlib import Path
import sqlite3

from final_review import invalidate, token

FORMAT = 'physics-notebook-video/review/v1'
WAIVERS = {
    'natural_link': '连读自然',
    'alignment_normal': '对齐偏移但实听正常',
    'pronunciation_normal': '原音读法正确',
    'natural_pause': '换气或停顿自然',
    'other': '其他',
}
ISSUES = {
    'pronunciation': '错音', 'term_split': '术语断开', 'symbol': '字母或上下标有误',
    'repeat': '多读或重复', 'missing': '漏读', 'join': '句间急接或停顿',
    'level': '响度突变', 'click': '点击或爆音', 'other': '其他',
}
MAX_INPUT = 8_000_000


def advisory_entries(data, report, times):
    """Make known advisory locations playable while keeping triage out of the coverage gate."""
    rows = {}
    for row in report.get('items', []):
        key = f"{row.get('page')}/{row.get('segment', row.get('cue'))}"
        anchors = row.get('anchors', [])
        if anchors:
            key = anchors[0]['segment_id']
        if key not in times:
            continue
        start, end, cue = times[key]
        field = anchors[0].get('text_field','tts') if anchors else row.get('text_field','tts')
        source = cue.get(field, cue.get('tts',''))
        offset = anchors[0]['offset'] if anchors else row.get('offset')
        stop = anchors[0]['end_offset'] if anchors else row.get('end_offset')
        if offset is None and row.get('term'):
            # Older tone reports address the spoken form, usually with a unique term.
            phrase = row['term']
            field = 'spoken_tts' if 'spoken_tts' in cue else 'tts'
            source = cue.get(field,'')
            if source.count(phrase) != 1:
                continue
            offset, stop = source.index(phrase), source.index(phrase)+len(phrase)
        if offset is None:
            offset, stop = 0, len(source)
        if stop is None:
            stop = offset+len(row.get('term') or row.get('target') or row.get('text',''))
        if not 0 <= offset < stop <= len(source):
            continue
        ident = 'a-'+token([row['kind'], key, field, offset, stop, row.get('target') or row.get('term'),
                            anchors, row.get('start') if not anchors else None])[:20]
        if ident in data['items']:
            continue
        from revision_ledger import positioned_window, timed_sentence
        source_anchors = []
        for anchor in anchors:
            segment_id = anchor['segment_id']
            if segment_id not in times:
                break
            supporting_field = anchor.get('text_field','tts')
            segment = times[segment_id][2]
            source_anchors.append({**anchor, 'text_field': supporting_field,
                                   'source_text': segment.get(supporting_field,segment.get('tts',''))})
        if len(source_anchors) != len(anchors):
            continue
        sentence, interval, at, _ = timed_sentence(source,offset,stop,cue,(start,end))
        if source_anchors:
            interval = positioned_window(source_anchors,times)
            if row.get('clip_range'):
                interval = row['clip_range']
            sentence = row.get('text') or sentence
        elif row.get('kind') not in {'alignment-pending','tone-advisory','letter-advisory','learned-pronunciation'}:
            interval = [start,end]
        when = row.get('start')
        if not isinstance(when, (float, int)) or not math.isfinite(when) or not interval[0]<=when<=interval[1]:
            when = at
        rows[ident] = dict(occurrence_id=ident, selector='auto:'+row['kind'], automatic=True,
                           advisory=True, kind=row['kind'], segment_id=key,
                           segment_ids=list(dict.fromkeys([key, *(a['segment_id'] for a in source_anchors)])),
                           source_text=source, text_field=field, offset=offset, end_offset=stop,
                           original_sentence=sentence, original_time=when, current_time=when,
                           current_window=interval, severity_score=row.get('severity_score',0),
                           original_mp4_sha256=data['mp4_sha256'], review_anchors=source_anchors,
                           observations=row.get('observations', []), expected=row.get('expected'),
                           target=row.get('term') or row.get('symbol') or source[offset:stop],
                           model_sha256=row.get('model_sha256'), evidence=row.get('evidence', {})
                           if isinstance(row.get('evidence'), dict) else {})
    return rows


def review_meta(data, clips, advisory, advisory_clips):
    """Export tokens for exactly the evidence the page will play."""
    from revision_ledger import replaced_in_picture, resolved_in_picture
    base = dict(format=FORMAT, mp4_sha256=data['mp4_sha256'], timeline_sha256=data['timeline_sha256'])
    entries = {}
    for ident, item in {**advisory, **data['items']}.items():
        pending = ident in advisory
        saved = data.get('advisory_reviews',{}).get(ident,{}) if pending else item
        status = saved.get('status','registered')
        review = saved.get('review',{}) if saved.get('mp4_sha256')==base['mp4_sha256'] else {}
        clip = (advisory_clips if pending else clips)[ident]
        path = clip.get('card_file',clip['file'])
        stamp = clip.get('card_sha256',clip.get('sha256'))
        replaced = not pending and replaced_in_picture(item,data)
        checked = (status=='waived' and bool(review) if pending else resolved_in_picture(item,data))
        in_review = status=='needs_rerecord' and bool(review)
        entries[ident] = dict(clip_file=path, clip_sha256=stamp,
                              token=token([base, ident, item, review, stamp, path]),
                              replaced=bool(replaced), reviewed=bool(checked or in_review),
                              outcome=status if checked or in_review else '',
                              reason_code=review.get('reason_code',''), evidence=review.get('evidence',''),
                              tags=review.get('tags',[]))
    return {**base, 'entries':entries}


def controls(ident, entry):
    if not entry.get('clip_sha256'):
        return ''
    allowed = 'verified' if entry['replaced'] else 'waived'
    label = '通过' if entry['replaced'] else '豁免'
    reasons = ''.join(f'<option value="{key}">{escape(value)}</option>' for key,value in WAIVERS.items())
    tags = ''.join(f'<label class="review-tag"><input type="checkbox" name="tag" value="{key}"> {escape(value)}</label>'
                   for key,value in ISSUES.items())
    return (f'<fieldset class="review-item" data-id="{escape(ident,quote=True)}">'
            '<legend>试听决定</legend><label>结论 <select name="action"><option value="">未审</option>'
            f'<option value="{allowed}">{label}</option><option value="needs_rerecord">需重录</option></select></label>'
            f'<div data-when="waived" hidden><label>豁免原因 <select name="reason"><option value="">选一个原因</option>{reasons}</select></label></div>'
            f'<div data-when="needs_rerecord" hidden><p>问题标签</p>{tags}</div>'
            '<label data-when="decision" hidden><span class="note-label">实听备注</span>'
            ' <textarea name="note" rows="2" maxlength="1000"></textarea></label></fieldset>')


def static_review_meta(meta):
    # Only machine bindings go into the export. The raw script/notes stay inert.
    safe = json.dumps(meta, ensure_ascii=True,separators=(',',':')).replace('<','\\u003c')
    return '<script type="application/json" id="review-data">'+safe+'</script>'+SCRIPT


REVIEW_TOP = '''<section aria-label="交互审核">
<h2>听审进度</h2>
<label for="reviewer">审听者</label> <input id="reviewer" autocomplete="off" maxlength="80">
<p><progress id="review-progress" value="0" max="1"></progress> <span id="review-count" role="status"></span></p>
<button id="review-export" type="button">一键导出审核结论</button>
<p id="review-message" role="status">标完后导出，把结论发回制课对话。</p>
<div id="review-output" hidden>
<label for="review-json">审核结论 JSON</label><textarea id="review-json" rows="8" readonly></textarea>
<button id="review-download" type="button">下载 JSON</button>
</div></section><noscript>启用浏览器 JavaScript 后可登记并导出审核结论。</noscript>'''

SCRIPT = '''<script>
(() => {
  "use strict";
  const meta = JSON.parse(document.getElementById("review-data").textContent);
  const items = Array.from(document.querySelectorAll(".review-item"));
  const reviewer = document.getElementById("reviewer");
  const message = document.getElementById("review-message");
  const output = document.getElementById("review-output");
  const json = document.getElementById("review-json");
  const progress = document.getElementById("review-progress");
  const counter = document.getElementById("review-count");
  const storageKey = meta.format + ":" + meta.mp4_sha256 + ":" + meta.timeline_sha256;
  const fields = item => ({
    action: item.querySelector('[name="action"]'),
    reason: item.querySelector('[name="reason"]'),
    note: item.querySelector('[name="note"]'),
    tags: Array.from(item.querySelectorAll('[name="tag"]'))
  });
  let drafts = {};
  try {
    const saved = JSON.parse(localStorage.getItem(storageKey) || "{}");
    reviewer.value = saved.reviewer || "";
    drafts = saved.drafts || {};
  } catch (_) { /* file: storage is browser-dependent */ }
  for (const item of items) {
    const id = item.dataset.id;
    const saved = drafts[id];
    const f = fields(item);
    if (!saved || saved.token !== meta.entries[id].token) {
      delete drafts[id];
      continue;
    }
    f.action.value = saved.action;
    f.reason.value = saved.reason_code;
    f.note.value = saved.note;
    for (const tag of f.tags) tag.checked = saved.tags.includes(tag.value);
  }
  function current(item) {
    const f = fields(item);
    const bound = meta.entries[item.dataset.id];
    return {occurrence_id: item.dataset.id, token: bound.token, clip_sha256: bound.clip_sha256,
      action: f.action.value, note: f.note.value.trim(),
      reason_code: f.action.value === "waived" ? f.reason.value : "",
      tags: f.action.value === "needs_rerecord" ? f.tags.filter(tag => tag.checked).map(tag => tag.value) : []};
  }
  function refresh() {
    let completed = 0, redo = 0;
    drafts = {};
    for (const item of items) {
      const row = current(item);
      const entry = meta.entries[row.occurrence_id];
      if (row.action) drafts[row.occurrence_id] = row;
      const hasDecision = row.action === "verified" ? Boolean(row.note) :
        row.action === "waived" ? Boolean(row.reason_code && (row.reason_code !== "other" || row.note)) :
        row.action === "needs_rerecord" ? Boolean(row.tags.length && row.note) : false;
      completed += Number(hasDecision || (!row.action && entry.reviewed));
      redo += Number(hasDecision ? row.action === "needs_rerecord" : !row.action && entry.outcome === "needs_rerecord");
      for (const el of item.querySelectorAll("[data-when]"))
        el.hidden = !(el.dataset.when === row.action || (el.dataset.when === "decision" && row.action));
      item.querySelector(".note-label").textContent =
        row.action === "needs_rerecord" ? "重录要求" : "实听备注";
    }
    progress.max = Math.max(1, items.length);
    progress.value = completed;
    counter.textContent = `已审 ${completed} / 未审 ${items.length - completed} · 需重录 ${redo}`;
    try { localStorage.setItem(storageKey, JSON.stringify({reviewer: reviewer.value, drafts})); } catch (_) {}
  }
  document.addEventListener("input", refresh);
  document.addEventListener("change", refresh);
  refresh();
  document.getElementById("review-export").onclick = async () => {
    const rows = items.map(current).filter(row => row.action);
    if (!reviewer.value.trim() || rows.length === 0) {
      message.textContent = "请填写审听者，并至少登记一项结论。";
      return;
    }
    for (const row of rows) {
      if ((row.action === "verified" && !row.note) ||
          (row.action === "waived" && (!row.reason_code || (row.reason_code === "other" && !row.note))) ||
          (row.action === "needs_rerecord" && (!row.note || !row.tags.length))) {
        message.textContent = "请补全审核理由或重录要求，然后再次导出。";
        return;
      }
    }
    json.value = JSON.stringify({format: meta.format, mp4_sha256: meta.mp4_sha256,
      timeline_sha256: meta.timeline_sha256, reviewer: reviewer.value.trim(), decisions: rows}, null, 2);
    output.hidden = false;
    try {
      if (!navigator.clipboard) throw new Error("clipboard unavailable");
      await navigator.clipboard.writeText(json.value);
      message.textContent = "已复制。把结论粘贴回制课对话。";
    } catch (_) {
      json.focus();
      json.select();
      let copied = false;
      try { copied = document.execCommand("copy"); } catch (_) {}
      message.textContent = copied ? "已复制。把结论粘贴回制课对话。" : "可复制已选中的 JSON，或下载文件。";
    }
  };
  document.getElementById("review-download").onclick = () => {
    const href = URL.createObjectURL(new Blob([json.value], {type:"application/json"}));
    const link = document.createElement("a");
    link.href = href;
    link.download = "review-" + meta.mp4_sha256.slice(0,8) + ".json";
    link.click();
    setTimeout(() => URL.revokeObjectURL(href), 1000);
  };
})();
</script>'''


def parse(raw):
    from re import DOTALL, fullmatch
    value = raw.lstrip('\ufeff').strip()
    if value.startswith('审核结论\n'):
        value = value.split('\n',1)[1].strip()
    fenced = fullmatch(r'```(?:json)?\s*\n(.*)\n```',value,flags=DOTALL)
    if fenced:
        value = fenced[1]
    if len(value) > MAX_INPUT:
        raise ValueError('审核结论超出输入上限。')
    try:
        data = json.loads(value)
    except (ValueError, RecursionError) as exc:
        raise ValueError('请粘贴试听清单导出的完整审核 JSON。') from exc
    required = {'format','mp4_sha256','timeline_sha256','reviewer','decisions'}
    if not isinstance(data,dict) or set(data)!=required or data['format']!=FORMAT:
        raise ValueError('无法识别审核结论格式，请从新版试听清单导出。')
    return data


def note(value, limit):
    if not isinstance(value,str) or len(value)>limit:
        raise ValueError('审核文本格式或长度不符。')
    return value.strip()


def verify_binding(data,index):
    if (not data or index.get('media_sha256')!=data['mp4_sha256']
            or index.get('timeline_sha256')!=data['timeline_sha256']):
        raise ValueError('先运行 repair-reel，从当前 MP4 生成新版试听清单。')


def verify_clip(project,rel,stamp):
    from revision_ledger import file_hash
    path = (project/rel).resolve() if rel else None
    if (not path or not path.is_relative_to((project/'revision-review').resolve())
            or not path.is_file() or file_hash(path)!=stamp):
        raise ValueError('试听片段已更换，重新运行 repair-reel。')


def validate_state(data,item,timeline,action,reason):
    from revision_ledger import DISPUTED, RERECORD, replaced_in_picture, segment_map
    if action=='verified' and not replaced_in_picture(item,data):
        raise ValueError('这处录音尚无进入当前 MP4 的证据。')
    if action!='waived':
        return
    if (not reason or item.get('status','registered') not in {'registered','waived',DISPUTED,RERECORD}
            or replaced_in_picture(item,data)):
        raise ValueError('豁免须试听原音并说明理由。已替换的语段应登记复查。')
    if data['mp4_sha256']==item['original_mp4_sha256']:
        return
    times = segment_map(timeline)
    for key, previous in item['original_segments'].items():
        current = times[key][2].get('audio_hash')
        decoded = item.get('mp4_audio_hashes', {}).get(key)
        if decoded != previous['mp4_audio_hash'] and (not current or current!=previous['audio_hash']):
            raise ValueError('实际成片与已登记的原音不同，不能豁免。')


def _flush(project,data):
    from review_learning import persist
    from revision_ledger import store
    pending = data.get('learning_outbox',[])
    if not pending:
        return 0
    try:
        count = persist(pending)
    except (OSError,sqlite3.Error) as exc:
        raise ValueError('审核已写入账本，自我成长包暂未同步。请重新导入同一批审核结论。') from exc
    data.pop('learning_outbox',None)
    store(project,data)
    return count


def _refresh(project,data,index):
    from production_workflow import save
    from revision_ledger import coverage, write_listening_page
    clips = index['occurrence_clips']
    advisory = index.get('advisory_entries',{})
    advisory_clips = index.get('advisory_clips',{})
    for key in set(advisory) & data['items'].keys():
        clips[key] = advisory_clips.pop(key)
        advisory.pop(key)
    for key,item in data['items'].items():
        clips[key]['status'] = item['status']
    index['coverage'], pending = coverage(project)
    write_listening_page(project/'revision-review',data,index['coverage'],clips,advisory,advisory_clips)
    save(project/'revision-review/index.json',index)
    return pending


def _apply_locked(project,data,index,reviewer,decisions,*, legacy=False):
    from production_workflow import read
    from revision_ledger import (DONE, RERECORD, file_hash, segment_hashes,
                                 segment_map, store, transition)
    from review_learning import learning_event
    timeline_path = project/'timeline.json'
    timeline = read(timeline_path)
    media = project/data['file']
    advisory = index.get('advisory_entries',{})
    meta = review_meta(data,index['occurrence_clips'],advisory,index.get('advisory_clips',{}))
    allowed = DONE | {RERECORD}
    staged, promoted, checked = [], {}, set()
    identities = set()
    for row in decisions:
        if not isinstance(row,dict) or set(row) != {'occurrence_id','token','clip_sha256','action','note','reason_code','tags'}:
            raise ValueError('审核条目字段不完整。')
        ident = row['occurrence_id']
        if not isinstance(ident,str) or ident in identities or ident not in meta['entries']:
            raise ValueError(f'审核出现编号未知或重复：{ident}')
        identities.add(ident)
        binding = meta['entries'][ident]
        if row['token']!=binding['token'] or row['clip_sha256']!=binding['clip_sha256']:
            raise ValueError(f'审核条目已更新或片段不同：{ident}。请使用当前清单。')
        pair = (binding['clip_file'],binding['clip_sha256'])
        if pair not in checked:
            verify_clip(project,*pair)
            checked.add(pair)
        item = data['items'].get(ident) or advisory[ident]
        action = row['action']
        if not isinstance(action,str) or action not in allowed:
            raise ValueError(f'审核结论不符：{ident}')
        evidence, label = note(row['note'],1000), note(row['reason_code'],1000 if legacy else 40)
        tags = row['tags']
        if (not isinstance(tags,list) or any(not isinstance(tag,str) or tag not in ISSUES for tag in tags)
                or len(set(tags))!=len(tags) or (tags and action!=RERECORD) or (label and action!='waived')):
            raise ValueError(f'问题标签或豁免原因不符：{ident}')
        if action=='waived':
            if legacy:
                reason=label
            else:
                reason=WAIVERS.get(label)
                if not reason or (label=='other' and not evidence):
                    raise ValueError(f'豁免须选择实听理由，其他原因须填写备注：{ident}')
                evidence = f'{reason}。{evidence}' if evidence else reason
        else:
            reason=None
        if not evidence or evidence.casefold() in {'ok','pass','通过','已听','正常'}:
            raise ValueError('请写清实际听到的字母、术语、相邻句的衔接或重录要求。')
        if action==RERECORD and not tags:
            raise ValueError(f'请勾选问题标签并写明整段重录要求：{ident}')
        validate_state(data,item,timeline,action,reason)
        facts = dict(mp4_sha256=data['mp4_sha256'], reviewer=reviewer, evidence=evidence,
                     clip_sha256=binding['clip_sha256'], tags=tags)
        if reason:
            facts.update(reason=reason,reason_code=label if not legacy else '')
        if ident in advisory and action==RERECORD:
            promoted[ident]=item
        staged.append((ident,item,action,facts))

    if promoted:
        times = segment_map(timeline)
        keys = {key for item in promoted.values() for key in item['segment_ids']}
        original = segment_hashes(media,times,keys)
    if file_hash(media)!=data['mp4_sha256'] or file_hash(timeline_path)!=data['timeline_sha256']:
        raise ValueError('回灌期间 MP4 或时间轴已更换。')
    batch = token([reviewer,decisions])
    learning = []
    title = read(project/'lesson.json').get('title','')
    for ident,item,action,facts in staged:
        if ident in promoted:
            item = deepcopy(item)
            item.update(required_take=None, original_segments={key:dict(audio_hash=times[key][2].get('audio_hash'),
                        mp4_audio_hash=original[key]) for key in item['segment_ids']})
            data['items'][ident]=item
            data['classes'].setdefault(item['selector'],[]).append(ident)
            data.setdefault('interactive_occurrences',[]).append(ident)
            data.get('advisory_reviews',{}).pop(ident,None)
        if ident in advisory and ident not in promoted:
            entry = data.setdefault('advisory_reviews',{}).setdefault(ident,{})
        else:
            entry = item
        if action==RERECORD:
            entry['manual_rerecord']=facts
        else:
            entry.pop('manual_rerecord',None)
        transition(entry,action,mp4_sha256=data['mp4_sha256'],review=facts)
        event=learning_event(item,timeline,action,facts,title,data['mp4_sha256'],token([batch,ident]))
        if event:
            learning.append(event)
    data.setdefault('review_batches',{})[batch] = len(staged)
    if learning:
        data.setdefault('learning_outbox',[]).extend(learning)
    store(project,data)
    invalidate(project)
    pending = _refresh(project,data,index)
    return dict(applied=len(staged), repeated=False, learning_added=_flush(project,data),
                mp4_sha256=data['mp4_sha256'], pending=len(pending),
                needs_rerecord=[ident for ident,item in data['items'].items() if item['status']==RERECORD])


def apply(project,payload):
    from production_workflow import read
    from revision_ledger import RERECORD, edit_lock, inspected
    reviewer = note(payload['reviewer'],80)
    decisions = payload['decisions']
    if not reviewer or not isinstance(decisions,list) or not decisions:
        raise ValueError('请填写审听者与至少一条审核结论。')
    with edit_lock(project):
        data = inspected(project)
        if not data or any(payload[key]!=data[key] for key in ('mp4_sha256','timeline_sha256')):
            raise ValueError('审核结论的 MP4 或时间轴指纹已过期，请打开当前试听清单。')
        index = read(project/'revision-review/index.json')
        verify_binding(data,index)
        batch = token([reviewer,decisions])
        if batch in data.get('review_batches',{}):
            pending = _refresh(project,data,index)
            return dict(applied=0,repeated=True,learning_added=_flush(project,data),
                        pending=len(pending),mp4_sha256=data['mp4_sha256'],
                        needs_rerecord=[key for key,item in data['items'].items() if item['status']==RERECORD])
        return _apply_locked(project,data,index,reviewer,decisions)


def review_single(project,identity,state,reviewer,evidence,reason=None):
    from production_workflow import read
    from revision_ledger import DONE,edit_lock,inspected
    if state not in DONE or not note(reviewer,80):
        raise ValueError('逐处登记有效的出现编号、审听者和实际听到的结果。')
    with edit_lock(project):
        data = inspected(project)
        index = read(project/'revision-review/index.json')
        verify_binding(data,index)
        meta = review_meta(data,index['occurrence_clips'],index.get('advisory_entries',{}),
                           index.get('advisory_clips',{}))
        entry = meta['entries'].get(identity)
        if not entry:
            raise ValueError('逐处登记有效的出现编号、审听者和实际听到的结果。')
        _apply_locked(project,data,index,reviewer.strip(),[
            dict(occurrence_id=identity,token=entry['token'],clip_sha256=entry['clip_sha256'],
                 action=state,note=evidence,reason_code=reason or '',tags=[])],legacy=True)
        return dict(occurrence_id=identity,status=state,mp4_sha256=data['mp4_sha256'])
