"""Measured handwriting layout and continuity on a fixed notebook canvas."""
import copy
import math
import re

import ink
from mathparse import parse


def bounds(strokes):
    """Include the thickness of the pen as well as the centreline."""
    if not strokes:
        return None
    outlines = [(x, y, stroke['width']/2)
                for stroke in strokes for x, y in stroke['points']]
    return [min(x-w for x, y, w in outlines), min(y-w for x, y, w in outlines),
            max(x+w for x, y, w in outlines), max(y+w for x, y, w in outlines)]


def text_lines(text, size, width):
    tokens = []
    for token in re.findall(r'[A-Za-z0-9]+(?:[._/-][A-Za-z0-9]+)*|\s+|[^\s]', text):
        if tokens and token in '，。；：！？、）】':
            tokens[-1] = tokens[-1].rstrip()+token
        else:
            tokens.append(token)
    lines = []
    line = ''
    for token in tokens:
        candidate = line + token
        if line.strip() and ink.measure(candidate.strip(), size) > width:
            lines.append(line.strip())
            line = token.lstrip()
        else:
            line = candidate
    if line.strip():
        lines.append(line.strip())
    return lines


def equation_parts(tree):
    parts = tree[1:] if isinstance(tree, list) and tree[0] == 'row' else [tree]
    groups = [[]]
    level = 0
    for token in parts:
        if isinstance(token, str) and token in ('=', '≈', '≤', '≥') and not level and groups[-1]:
            groups.append([])
        groups[-1].append(token)
        if isinstance(token, str):
            level += int(token in ('(', '[')) - int(token in (')', ']'))
    return groups


def equality_offset(actions, default_size=32):
    widths = []
    for action in actions:
        groups = equation_parts(parse(action['latex']))
        size = action.get('size', default_size)
        if len(groups) > 1 and isinstance(size, (int, float)):
            widths.append(ink.measure(['row', *groups[0]], size))
        else:
            widths.append(None)
    maximum = max((width for width in widths if width is not None), default=0)
    return [maximum-width if width is not None else 0 for width in widths]


def math_lines(tree, size, width):
    if ink.measure(tree, size) <= width:
        return [tree]
    grouped = equation_parts(tree)
    if len(grouped) == 1:
        raise ValueError('公式组宽于所在区域，请加宽推导区，或把长式分成有意义的独立等式。')
    lines = []
    line = []
    for group in grouped:
        if line and ink.measure(['row', *line, *group], size) > width:
            lines.append(['row', *line])
            line = []
        line.extend(group)
        if ink.measure(['row', *line], size) > width:
            raise ValueError('等式的一侧宽于区域，请单独安排整行板书。')
    return lines + [['row', *line]]


def draw(group, action, spec, occupied, size, color):
    name = action['zone']
    x, y, w, h = spec['zones'][name]
    padding = float(spec['padding'])
    left = x + padding + action.get('_align_dx', 0)
    top = max(y + padding, occupied.get(name, y))
    width = x + w - padding - left
    if action['type'] == 'text':
        lines = text_lines(action['text'], size, width - 3)
        render = ink.text
    else:
        tree = parse(action['latex']) if 'latex' in action else action['value']
        lines = math_lines(tree, size, width - 3)
        render = ink.formula
    for line in lines:
        offset = len(ink.groups[group])
        render(group, line, left, top, size, color)
        strokes = ink.groups[group][offset:]
        box = bounds(strokes)
        if not box:
            continue
        shift = top - box[1]
        for stroke in strokes:
            stroke['points'] = [[a, b+shift] for a, b in stroke['points']]
        if box[2] > x+w-padding+1 or top+box[3]-box[1] > y+h-padding:
            raise ValueError(f'{name} 区容不下「{action.get("text", action.get("latex","公式"))}」。保留字号并调整区域或续页。')
        top += box[3]-box[1] + float(spec.get('item_gap', 9))
    occupied[name] = top


def underline(group, color):
    points = ink.groups[group]
    box = bounds(points)
    if box:
        x1, _, x2, bottom = box
        ink.line(group, [x1+1,bottom+4], [x2-1,bottom+4], color, 2)


def reserve(occupied, block, spec):
    zone = block.get('zone')
    if zone and zone in spec['zones']:
        box = bounds(block['strokes'])
        if box:
            occupied[zone] = max(occupied.get(zone, 0), box[3]+float(spec.get('item_gap',9)))


def references(block):
    return {key for key in (block.get('id'), block.get('board_group'), block.get('component_id')) if key}


def carry(previous, keys, page_id):
    if not keys:
        return []
    available = previous.get('carry_blocks', []) + [
        block for cue in previous['cues'] for block in cue['blocks']] if previous else []
    missing = set(keys) - set().union(*(references(block) for block in available))
    if missing:
        raise ValueError(f'{page_id}: 前一页找不到续写笔迹 {", ".join(sorted(missing))}')
    return [copy.deepcopy(block) for block in available if references(block).intersection(keys)]


def initial_strokes(page, fps):
    carried = [dict(stroke, start=-1/fps, end=0, cue='', action=block['action'],
                 board_id=block.get('id'), board_group=block.get('board_group'),
                 component_id=block.get('component_id'), carried=True,
                 zone=block.get('zone'), kind=block.get('kind'), source_action=block['action'],
                 allow_overlap=block.get('allow_overlap',False), origin_cue=block.get('origin_cue'))
            for block in page.get('carry_blocks', []) for stroke in block['strokes']]
    prewritten = [
        dict(stroke, start=-1/fps, end=0, cue=cue['id'], action=block['action'],
             board_id=block.get('id'), board_group=block.get('board_group'),
             component_id=block.get('component_id'), prewritten=True,
             zone=block.get('zone'), kind=block.get('kind'), source_action=block['action'],
             allow_overlap=block.get('allow_overlap',False))
        for cue in page['cues'] for block in cue['blocks'] if block.get('prewritten')
        for stroke in block['strokes']
    ]
    return carried + prewritten


def persistent_pages(lesson):
    """Expand each protected derivation into its inclusive page span."""
    from layout import zone_rect

    pages = lesson['pages']
    page_ids = {page.get('id', f'p{i+1:02d}'): i for i, page in enumerate(pages)}
    cues = {cue.get('id', f'{pid}-c{j+1:02d}'): i
            for pid, i in page_ids.items() for j, cue in enumerate(pages[i].get('cues',[]))}
    locks = lesson.get('persistent_zones', [])
    if not isinstance(locks, list):
        raise ValueError('persistent_zones 须为列表。')
    result, names = {}, set()
    for lock in locks:
        if not isinstance(lock, dict):
            raise ValueError('persistent_zones 每项须为对象。')
        name, first, through = (lock.get(k) for k in ('id', 'start_page', 'through_cue'))
        ids = lock.get('action_ids')
        if (not all(isinstance(k, str) and k for k in (name, first, through))
                or name in names or first not in page_ids or through not in cues or page_ids[first] > cues[through]):
            raise ValueError('常驻锁区须有唯一 id、有效 start_page 和有效 through_cue。')
        if (not isinstance(ids, list) or not 3 <= len(ids) <= 5
                or any(not isinstance(k, str) or not k for k in ids) or len(set(ids)) != len(ids)):
            raise ValueError(f'{name}: 常驻锁区须指定 3–5 个不同的动作 ID。')
        names.add(name)
        first_index, last_index = page_ids[first], cues[through]
        info = dict(lock, rect=zone_rect('persistent', lock.get('rect')))
        for index in range(first_index, last_index + 1):
            if index in result:
                raise ValueError(f'{name}: 两个常驻锁区的页范围重叠，请在下一页开启另一个锁区。')
            result[index] = info
    return result


def preset_board_notes(lesson):
    from speech_plan import teaching_preset

    preset=teaching_preset(lesson)
    if not preset:
        return []
    low,high=preset['persistent']
    for lock in lesson.get('persistent_zones',[]):
        if not low<=len(lock.get('action_ids',[]))<=high:
            return [{'code':'preset-persistent-budget',
                     'message':f'当前教学预设建议每个常驻区保留 {low}–{high} 条核心关系。'}]
    return []


def carry_persistent(previous, lock):
    if not previous or previous.get('persistent_lock') != lock:
        return []
    blocks = previous.get('carry_blocks', []) + [b for c in previous['cues'] for b in c['blocks']]
    draft=set(previous.get('layout',{}).get('scratch_zones',[]))
    return [copy.deepcopy(b) for b in blocks if b.get('id') in lock['action_ids']
            or b.get('zone') and b['zone'] not in draft and not b.get('follow')]


def bind_clears(page, cues, events):
    """Mark an ink lifetime without baking a background into the strokes."""
    from course import anchor
    from layout import zone_rect

    lookup = {cue['id']: cue for cue in cues}
    regions = page.get('layout', {}).get('zones', {})
    clears = []
    for row in page.get('layout', {}).get('clear_scratch', []):
        cue = lookup.get(row['cue'])
        if cue is None:
            raise ValueError(f'{page["id"]}: clear_scratch 引用了本页不存在的口播 {row["cue"]}。')
        at = row.get('at', 'start')
        if at in ('start', 'end'):
            time = cue[at]
        else:
            duration = cue['end'] - cue['start']
            offset, _ = anchor(at, cue, {'duration': duration, 'words': cue.get('words', [])})
            if not 0 <= offset <= duration:
                raise ValueError(f'{page["id"]}/{cue["id"]}: 清屏时间超出口播。')
            time = cue['start'] + offset
        protected=set(row['zones'])-set(page['layout']['scratch_zones'])
        clears.append({**row, 'time': time, 'protected':sorted(protected)})
    groups = {}
    for stroke in events:
        groups.setdefault((stroke.get('cue'), stroke.get('source_action', stroke['action']),
                           stroke.get('board_id'), stroke.get('origin_cue')), []).append(stroke)
    for clear in sorted(clears, key=lambda row: row['time']):
        time = clear['time']
        for strokes in groups.values():
            first = strokes[0]
            if (first.get('zone') in clear['protected'] or first.get('zone') not in clear['zones']
                    or 'visible_until' in first):
                continue
            if min(s['start'] for s in strokes) >= time - 1e-8:
                continue
            if max(s['end'] for s in strokes) > time + 1e-8:
                clear.setdefault('interrupted', []).append(first.get('board_id') or first['action'])
                continue
            x,y,w,h = zone_rect(first['zone'], regions[first['zone']])
            a,b,c,d = bounds(strokes)
            if a < x or b < y or c > x+w or d > y+h:
                clear.setdefault('outside', []).append(first.get('board_id') or first['action'])
                continue
            for stroke in strokes:
                stroke['visible_until'] = time
    return clears


def visible(stroke, time):
    return time < stroke.get('visible_until', math.inf)


def complete(strokes, time, tolerance=.001):
    return bool(strokes) and all(s['end'] <= time + tolerance and visible(s,time) for s in strokes)


def follow_spec(value, tracks):
    """Map relative motion on two authored scene-state tracks to notebook pixels."""
    if not isinstance(value, dict) or not value.keys() <= {'x', 'y'} or not value:
        raise ValueError('follow 需要 x 或 y 轴与场景状态 track 的映射。')
    result = {}
    for axis, spec in value.items():
        if not isinstance(spec, dict) or spec.get('track') not in tracks:
            raise ValueError(f'follow.{axis} 须引用现有场景状态 track。')
        scale = spec.get('scale', 1)
        if isinstance(scale, bool) or not isinstance(scale, (int, float)) or not math.isfinite(scale):
            raise ValueError(f'follow.{axis}.scale 须为有限数。')
        result[axis] = {'track':spec['track'], 'scale':scale, 'origin':tracks[spec['track']]}
    return result


def stroke_at(page, stroke, time):
    follow = stroke.get('follow')
    if not follow:
        return stroke
    from scene_events import value

    time = max(stroke['follow_from'], time)
    offsets = [part['scale']*(value(page,part['track'],time)-part['origin']) if part else 0
               for part in (follow.get('x'),follow.get('y'))]
    return {**stroke, 'points':[[x+offsets[0],y+offsets[1]] for x,y in stroke['points']]}
