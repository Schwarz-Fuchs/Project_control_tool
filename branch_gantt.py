"""Render a dated research roadmap as a standalone SVG."""
from collections import defaultdict
from datetime import date, timedelta
from html import escape
from math import ceil
from unicodedata import east_asian_width

TASK_STATES = {"done": "已完成", "doing": "进行中", "dropped": "弃用", "todo": "待做"}
HIGHLIGHT = "#007e83"
MODULE_COLORS = ("#5147a3", "#236852", "#96496c", "#2f638e", "#925413", "#535e76")


def decision_choices(tasks, links):
    """Pick the exact result, or ELSE if no explicit condition matches."""
    choices = {}
    labels = {}
    for key, task in tasks.items():
        if task["kind"] != "decision":
            if task["result"]:
                raise ValueError(f"{key} 只有决策节点可以填写 result")
            continue
        branches = [(i, link["condition"]) for i, link in enumerate(links)
                    if link["from"] == key and link["condition"]]
        conditions = [condition for _, condition in branches]
        if len(set(conditions)) != len(conditions):
            raise ValueError(f"{key} 有重复的分支条件")
        if "ELSE" in conditions and conditions[-1] != "ELSE":
            raise ValueError(f"{key} 的 ELSE 必须是最后一条条件")
        for position, (i, condition) in enumerate(branches):
            prefix = "IF" if position == 0 else "ELSE IF"
            labels[i] = "ELSE" if condition == "ELSE" else f"{prefix} · {condition}"
        result = task["result"]
        if result:
            matching = [i for i, condition in branches if condition == result]
            fallback = [i for i, condition in branches if condition == "ELSE"]
            if not matching and not fallback:
                raise ValueError(f"{key} 的结果未匹配分支，也没有 ELSE")
            choices[key] = (matching or fallback)[0]
    return choices, labels


def selected_route(tasks, links):
    choices, _ = decision_choices(tasks, links)
    incoming = {link["to"] for link in links}
    outgoing = {key: [] for key in tasks}
    for i, link in enumerate(links):
        outgoing[link["from"]].append((i, link))

    pending = [key for key in tasks if key not in incoming]
    nodes, edges = set(), set()
    while pending:
        key = pending.pop()
        if key in nodes or tasks[key].get("status") == "dropped":
            continue
        nodes.add(key)
        for i, link in outgoing[key]:
            target = link["to"]
            if tasks[target].get("status") == "dropped":
                continue
            if tasks[key]["kind"] == "decision" and link["condition"] and choices.get(key) != i:
                continue
            edges.add(i)
            pending.append(target)
    return nodes, edges


def local_lane(start_x, end_x, intervening, clearance):
    """Choose the shortest clear vertical corridor through intervening rows."""
    center = (start_x + end_x) / 2
    boundaries = [(left - clearance, right + clearance) for left, right in intervening]
    candidates = [center, *(edge for interval in boundaries for edge in interval)]
    clear = (x for x in candidates if all(not left < x < right for left, right in boundaries))
    return min(clear, key=lambda x: (abs(x - start_x) + abs(x - end_x), abs(x - center), x))


def edge_points(source, target, boxes, bar_height, forward):
    left, right, sy = boxes[source]
    target_left, target_right, ty = boxes[target]
    # Use the same clearance at both ports to preserve shared stems.
    clearance = 12
    intervening = [(x0, x1) for x0, x1, y in boxes.values() if min(sy, ty) < y < max(sy, ty)]

    if source == target:
        middle = sy + bar_height / 2
        gap_y = sy + bar_height + clearance
        points = [(right, middle), (right + clearance, middle), (right + clearance, gap_y),
                  (left - clearance, gap_y), (left - clearance, middle), (left, middle)]
    elif forward:
        start_y, end_y = sy + bar_height / 2, ty + bar_height / 2
        lead_out, lead_in = right + clearance, target_left - clearance
        if lead_out <= lead_in:
            lane = local_lane(lead_out, lead_in, intervening, clearance)
            if lead_out <= lane <= lead_in:
                return [(round(x, 6), round(y, 6)) for x, y in
                        [(right, start_y), (lane, start_y), (lane, end_y), (target_left, end_y)]]
        direction = 1 if ty > sy else -1
        leave_y = sy + (bar_height + clearance if direction > 0 else -clearance)
        enter_y = ty + (-clearance if direction > 0 else bar_height + clearance)
        if not intervening:
            bend = (leave_y + enter_y) / 2
            points = [(right, start_y), (lead_out, start_y), (lead_out, bend),
                      (lead_in, bend), (lead_in, end_y), (target_left, end_y)]
        else:
            lane = local_lane(lead_out, lead_in, intervening, clearance)
            points = [(right, start_y), (lead_out, start_y), (lead_out, leave_y),
                      (lane, leave_y), (lane, enter_y), (lead_in, enter_y),
                      (lead_in, end_y), (target_left, end_y)]
    else:
        sx, tx = (left + right) / 2, (target_left + target_right) / 2
        direction = 1 if sy < ty else -1
        start_y = sy + bar_height if direction > 0 else sy
        end_y = ty if direction > 0 else ty + bar_height
        if not intervening:
            bend = (start_y + end_y) / 2
            points = [(sx, start_y), (sx, bend), (tx, bend), (tx, end_y)]
        else:
            leave_y = start_y + direction * clearance
            enter_y = end_y - direction * clearance
            lane = local_lane(sx, tx, intervening, clearance + 10)
            points = [(sx, start_y), (sx, leave_y), (lane, leave_y),
                      (lane, enter_y), (tx, enter_y), (tx, end_y)]

    rounded = [(round(x, 6), round(y, 6)) for x, y in points]
    return [point for i, point in enumerate(rounded) if i == 0 or point != rounded[i - 1]]


def label_space(label):
    # Approximate the width of 13px system text, with room for the arrowhead.
    return 24 + sum(14 if east_asian_width(char) in {"F", "W", "A"} else 9 for char in label)


def decision_fanout(source, branches, boxes, bar_height, max_label_space):
    """Share a vertical stem and leave a labelled horizontal run into each target."""
    _, right, sy = boxes[source]
    start_y = sy + bar_height / 2
    routed = {}
    for direction in (-1, 1):
        group = sorted(
            ((i, target, label) for i, target, label in branches
             if (boxes[target][2] - sy) * direction > 0),
            key=lambda branch: boxes[branch[1]][2],
        )
        if not group:
            continue
        target_rows = [boxes[target][2] for _, target, _ in group]
        low, high = min(sy, *target_rows), max(sy, *target_rows)
        lane = min(boxes[target][0] - min(label_space(label), max_label_space) for _, target, label in group)
        for left, right_edge in sorted(
            ((x0 - 12, x1 + 12) for x0, x1, y in boxes.values()
             if y != sy and low <= y <= high),
            reverse=True,
        ):
            if left < lane < right_edge:
                lane = left
        if lane >= right + 12:
            stem = [(right, start_y), (lane, start_y)]
        else:
            gap = sy + (bar_height + 14 if direction > 0 else -14)
            stem = [(right, start_y), (right + 12, start_y),
                    (right + 12, gap), (lane, gap)]
        for i, target, _ in group:
            left, _, y = boxes[target]
            end_y = y + bar_height / 2
            routed[i] = [*stem, (lane, end_y), (left, end_y)]
    return routed


def split_routes(routes):
    """Subdivide coincident strokes so paths can share a prefix up to a turn."""
    cuts = defaultdict(set)
    for points in routes:
        for a, b in zip(points, points[1:]):
            axis = 0 if a[1] == b[1] else 1
            cuts[axis, a[1 - axis]].update((a[axis], b[axis]))
    for points in routes:
        pieces = [points[0]]
        for a, b in zip(points, points[1:]):
            axis = 0 if a[1] == b[1] else 1
            start, end = a[axis], b[axis]
            fixed = a[1 - axis]
            internal = sorted(
                (cut for cut in cuts[axis, fixed] if min(start, end) < cut < max(start, end)),
                reverse=end < start,
            )
            pieces.extend((cut, fixed) if axis == 0 else (fixed, cut) for cut in internal)
            pieces.append(b)
        yield pieces


def feedback_mask(routes):
    """Leave a small gap where a feedback edge crosses a forward edge."""
    forward, reverse = [], []
    for _, points, _, sequential, _, _ in routes:
        segments = forward if sequential else reverse
        segments.extend(zip(points, points[1:]))

    crossings = set()
    for a, b in forward:
        for c, d in reverse:
            if a[1] == b[1] and c[0] == d[0]:
                x, y = c[0], a[1]
                if min(a[0], b[0]) + 4 < x < max(a[0], b[0]) - 4 and min(c[1], d[1]) + 4 < y < max(c[1], d[1]) - 4:
                    crossings.add((x, y))
            elif a[0] == b[0] and c[1] == d[1]:
                x, y = a[0], c[1]
                if min(c[0], d[0]) + 4 < x < max(c[0], d[0]) - 4 and min(a[1], b[1]) + 4 < y < max(a[1], b[1]) - 4:
                    crossings.add((x, y))
    if not crossings:
        return ""
    holes = "".join(f'<circle cx="{x}" cy="{y}" r="5" fill="black"/>' for x, y in sorted(crossings))
    return ('<defs><mask id="feedback-crossings" maskUnits="userSpaceOnUse" '
            'x="0" y="0" width="100%" height="100%">'
            f'<rect width="100%" height="100%" fill="white"/>{holes}</mask></defs>')


def draw_routes(routes, colors, fanout_indices):
    prefixes = defaultdict(list)
    expanded = list(split_routes([route[1] for route in routes]))
    for route, points in zip(routes, expanded):
        source, _, state, forward, _, _ = route
        for end in range(2, len(points)):
            prefixes[source, forward, tuple(points[:end])].append(state)

    mask = feedback_mask(routes)
    strokes, captions = ([mask] if mask else []), []
    feedback = 'mask="url(#feedback-crossings)"' if mask else ""
    drawn = set()
    for index, (route, points) in enumerate(zip(routes, expanded)):
        source, original, state, forward, title, label = route
        branch_start = 0
        for end in range(2, len(points)):
            prefix = source, forward, tuple(points[:end])
            states = prefixes[prefix]
            if len(states) < 2:
                break
            branch_start = end - 1
            if prefix in drawn:
                continue
            drawn.add(prefix)
            a, b = points[end - 2:end]
            trunk_state = next((item for item in ("doing", "confirmed") if item in states), None)
            color = colors.get(trunk_state, "#586675")
            if all(state == "dropped" for state in states):
                color = colors["dropped"]
            dash = "" if forward else f'stroke-dasharray="6 5" {feedback}'
            strokes.append(f'<path d="M{a[0]} {a[1]}L{b[0]} {b[1]}" fill="none" '
                           f'stroke="{color}" stroke-width="2.5" opacity="{1 if trunk_state else 0.5}" {dash}/>')
        branch = points[branch_start:]
        path = "M" + "L".join(f"{x} {y}" for x, y in branch)
        dash = "" if forward else f'stroke-dasharray="6 5" {feedback}'
        color = colors[state]
        opacity = 1 if state in {"confirmed", "doing"} else 0.5
        strokes.append(f'<path d="{path}" fill="none" stroke="{color}" stroke-width="2.5" {dash} '
                       f'opacity="{opacity}" marker-end="url(#edge-{state})"><title>{escape(title)}</title></path>')
        if label:
            text_fit = ""
            horizontal = [(a, b) for a, b in zip(branch, branch[1:]) if a[1] == b[1]]
            if index in fanout_indices:
                a, b = original[-2:]
                available = b[0] - a[0] - 18
                if available < label_space(label) - 24:
                    text_fit = f'textLength="{available}" lengthAdjust="spacingAndGlyphs"'
                px, py = (a[0] + b[0]) / 2, a[1] - 7
                anchor = "middle"
            elif horizontal:
                a, b = max(horizontal, key=lambda pair: abs(pair[0][0] - pair[1][0]))
                px, py = (a[0] + b[0]) / 2, a[1] - 6
                anchor = "middle"
                if forward and abs(a[0] - b[0]) < len(label) * 8:
                    px, py = branch[-1][0] - 8, branch[-1][1] - 7
                    anchor = "end"
            else:
                a, b = max(zip(branch, branch[1:]), key=lambda pair: abs(pair[0][1] - pair[1][1]))
                px, py = a[0] + 7, (a[1] + b[1]) / 2
                anchor = "start"
            captions.append(f'<text x="{px}" y="{py}" text-anchor="{anchor}" fill="{color}" '
                            f'paint-order="stroke" stroke="white" stroke-width="5" '
                            f'stroke-linejoin="round" font-weight="600" {text_fit}>{escape(label)}</text>')
    return strokes, captions


def bar_text(text, x, y, available, *, bold=False):
    if not text:
        return ""
    # label_space estimates text width at 13px, including separate arrow padding.
    text_width = label_space(text) - 24
    minimum, maximum = (12, 18) if bold else (11, 15)
    font_size = min(maximum, int(available * 13 / text_width))
    if font_size < minimum:
        return ""
    weight = ' font-weight="700"' if bold else ""
    return f'<text x="{x}" y="{y}" fill="white" font-size="{font_size}"{weight}>{escape(text)}</text>'


def render_branch_gantt(modules, tasks, links, *, canvas_width=None, fit_width=None, show_deadlines=True,
                        project_deadline=None):
    active_nodes, active_edges = selected_route(tasks, links)
    _, labels = decision_choices(tasks, links)
    dates = {}
    confirmed = {}
    for key, task in tasks.items():
        module = modules[task["module_id"]]
        start = date.fromisoformat(task.get("start") or module["start"])
        end = date.fromisoformat(task.get("end") or module["end"])
        state = task.get("status") or "todo"
        if end < start or state not in TASK_STATES:
            raise ValueError(f"{key} 的任务日期或状态无效")
        dates[key] = (start, end, state)
        choice = (task.get("confirmed") or "").lower()
        if choice not in {"", "yes", "no"}:
            raise ValueError(f"{key} 的 confirmed 必须是 yes、no 或留空")
        confirmed[key] = choice == "yes" if choice else key in active_nodes
    module_dates = {
        key: tuple(date.fromisoformat(module[field]) for field in ("start", "end", "deadline"))
        for key, module in modules.items()
    }
    starts = [start for start, _, _ in dates.values()]
    ends = [end for _, end, _ in dates.values()]
    for start, end, deadline in module_dates.values():
        starts.append(start)
        ends.append(end)
        if show_deadlines and project_deadline is None:
            starts.append(deadline)
            ends.append(deadline)
    if show_deadlines and project_deadline is not None:
        starts.append(project_deadline)
        ends.append(project_deadline)
    if not starts:
        return '<svg xmlns="http://www.w3.org/2000/svg" width="320" height="60"><text x="16" y="32">暂无任务和模块</text></svg>'
    first, last = min(starts), max(ends)
    days = (last - first).days + 1
    decision_edges = defaultdict(list)
    for i, label in labels.items():
        source, target = links[i]["from"], links[i]["to"]
        if source != target and dates[source][0] <= dates[target][0]:
            decision_edges[source].append((i, target, label))
    layout_width = None if canvas_width is None else max(320, canvas_width)
    base_width = (fit_width or layout_width) if layout_width is not None else None
    max_label_space = float("inf") if layout_width is None else layout_width * 0.44
    constraints = [
        ((dates[target][0] - first).days, label_space(label))
        for branches in decision_edges.values() for _, target, label in branches
    ]
    if base_width is None:
        day_width = max(44, min(172, 3100 / days), 960 / days)
    else:
        day_width = (base_width - 72) / days
        for offset, space in constraints:
            needed = min(space, base_width * 0.44) + 24
            day_width = min(day_width, (base_width - 36 - needed) / (days - offset))
        if fit_width is not None:
            day_width *= (canvas_width - 72) / (base_width - 72)
        else:
            day_width = min(day_width, (canvas_width - 72) / days)
    left = max([36, *(min(space, max_label_space) + 24 - offset * day_width
                      for offset, space in constraints)])
    row_height = 110
    module_top = 72
    module_row = 78
    module_bottom = module_top + module_row * len(modules)
    bar_height = 66
    timeline_end = left + days * day_width
    width = max(layout_width or 0, round(timeline_end + 36, 6))
    legend_columns = min(5, max(2, int((width - 48) // 135)))
    legend_height = (ceil(5 / legend_columns) - 1) * 22
    top = module_bottom + 105 + legend_height
    height = top + row_height * len(tasks) + 30

    def x(day):
        return left + (day - first).days * day_width

    ordered = sorted(dates, key=lambda key: dates[key][0])
    boxes = {
        key: (x(dates[key][0]), x(dates[key][1]) + day_width, top + i * row_height)
        for i, key in enumerate(ordered)
    }
    edge_colors = {
        "dropped": "#747474", "doing": "#2463ae",
        "confirmed": HIGHLIGHT, "pending": "#a96a16",
    }
    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" role="img" aria-label="时间轴流程图" '
        f'width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
        'style="font:13px system-ui,sans-serif;background:#fff">',
        '<defs>',
    ]
    for state, color in edge_colors.items():
        svg.append(f'<marker id="edge-{state}" orient="auto" markerWidth="8" markerHeight="8" '
                   f'refX="8" refY="4"><path d="M0 0L8 4L0 8Z" fill="{color}"/></marker>')
    svg.append('</defs>')

    svg.append(f'<desc>时间轴 {first} 至 {last}</desc>')
    tick_step = max(1, ceil(96 / day_width), ceil(days / 500))
    ticks = list(range(0, days, tick_step))
    if ticks[-1] != days - 1:
        if len(ticks) > 1 and (days - 1 - ticks[-1]) * day_width < 96:
            ticks.pop()
        if (days - 1 - ticks[-1]) * day_width >= 78:
            ticks.append(days - 1)
    for offset in ticks:
        tick = first + timedelta(days=offset)
        pos = x(tick)
        svg.append(f'<path d="M{pos} 59V{height - 24}" stroke="#e4e8ed"/>')
        label_x = min(pos + 6, width - 81)
        svg.append(f'<text x="{label_x}" y="53" fill="#47515c">{tick:%Y-%m-%d}</text>')

    if project_deadline is not None and first <= project_deadline <= last:
        marker_x = x(project_deadline) + day_width / 2
        deadline_label = f"项目截止日 {project_deadline}"
        badge_x = width - 20
        svg.extend([
            f'<path data-project-deadline="{project_deadline}" d="M{marker_x} 59V{height - 24}" '
            'stroke="#a54233" stroke-width="2" stroke-dasharray="4 4">'
            f'<title>{deadline_label}</title></path>',
            f'<text x="{badge_x}" y="27" text-anchor="end" fill="#a54233" font-weight="700">{deadline_label}</text>',
        ])

    svg.append('<text x="36" y="27" font-size="18" font-weight="700" fill="#202832">模块甘特图</text>')
    module_colors = {
        key: MODULE_COLORS[i % len(MODULE_COLORS)] for i, key in enumerate(sorted(modules))
    }
    for i, (key, module) in enumerate(modules.items()):
        start, end, deadline = module_dates[key]
        x0, x1 = x(start), x(end) + day_width
        y = module_top + i * module_row
        color = module_colors[key]
        name = module["name"]
        label = escape(name)
        summary = f'预算 {module["budget_hours"]} h' if module["budget_hours"] else ""
        info = escape(" · ".join(filter(None, (name, summary, f"{start} 至 {end}", f"模块截止日 {deadline}"))))
        available = x1 - x0 - 20
        marker_x = x(deadline) + day_width / 2
        marker_y = y + 59
        svg.extend([
            f'<g data-module-id="{escape(key, quote=True)}"><title>{info}</title>',
            f'<rect x="{x0}" y="{y}" width="{x1 - x0}" height="46" rx="6" fill="{color}"/>',
            bar_text(name, x0 + 10, y + 20, available, bold=True),
            bar_text(summary, x0 + 10, y + 36, available),
            '</g>',
        ])
        if first <= deadline <= last:
            anchor = "end" if marker_x >= 90 else "start"
            text_x = marker_x - 9 if anchor == "end" else marker_x + 9
            svg.extend([
                f'<path d="M{marker_x} {marker_y - 5}l5 5 -5 5 -5 -5Z" fill="{color}">'
                f'<title>{label}截止日 · {deadline}</title></path>',
                f'<text x="{text_x}" y="{marker_y + 4}" text-anchor="{anchor}" '
                f'fill="{color}">截止 {deadline:%m-%d}</text>',
            ])
    svg.extend([
        f'<path d="M36 {module_bottom + 4}H{timeline_end}" stroke="#cbd4dc"/>',
        f'<text x="36" y="{module_bottom + 32}" font-size="18" font-weight="700" '
        'fill="#202832">分支与任务</text>',
    ])
    legend_y = module_bottom + 53
    svg.append(f'<text x="36" y="{module_bottom + 77 + legend_height}" fill="#47515c">'
               '任务色块按所属模块着色 · 已确定 100% · 其他 50%</text>')

    fanout = {}
    for source, branches in decision_edges.items():
        fanout.update(decision_fanout(source, branches, boxes, bar_height, max_label_space))

    routes = []
    for i, link in enumerate(links):
        source, target = link["from"], link["to"]
        forward = dates[source][0] <= dates[target][0]
        if any(dates[key][2] == "dropped" for key in (source, target)):
            state = "dropped"
        elif i in active_edges:
            state = "doing" if dates[target][2] == "doing" else "confirmed"
        else:
            state = "pending"
        points = fanout.get(i)
        if points is None:
            points = edge_points(source, target, boxes, bar_height, forward)
        points = [(round(x, 6), round(y, 6)) for x, y in points]
        label = labels.get(i, link["condition"])
        title = f'{tasks[source]["name"]} → {tasks[target]["name"]}'
        if label:
            title += f' · {label}'
        routes.append((source, points, state, forward, title, label))
    strokes, captions = draw_routes(routes, edge_colors, fanout)
    svg.extend(strokes)

    for key in ordered:
        task = tasks[key]
        x0, x1, y = boxes[key]
        _, _, state = dates[key]
        prefix = "◇ " if task["kind"] == "decision" else ""
        name = prefix + task["name"]
        detail = TASK_STATES[state]
        available = x1 - x0 - 20
        color = module_colors[task["module_id"]]
        opacity = "1" if confirmed[key] else "0.5"
        visibility = "已确定" if confirmed[key] else "未确定"
        context = f'结论 {task["result"]}' if task["result"] else ""
        stroke = f'stroke="{HIGHLIGHT}" stroke-width="3"' if key in active_nodes else ""
        tooltip = escape(" · ".join(filter(None, (name, detail, context, visibility, f"{dates[key][0]} 至 {dates[key][1]}"))))
        svg.extend([
            f'<g data-task-id="{escape(key, quote=True)}"><title>{tooltip}</title><rect x="{x0}" y="{y}" width="{x1 - x0}" '
            f'height="{bar_height}" rx="6" fill="{color}" fill-opacity="{opacity}" {stroke}/>',
            bar_text(name, x0 + 10, y + 21, available, bold=True),
            bar_text(detail, x0 + 10, y + 38, available),
            bar_text(context, x0 + 10, y + 55, available),
            '</g>',
        ])

    svg.extend(captions)

    legend = [("弃用分支", "dropped"), ("正在开发分支", "doing"),
              ("确认分支", "confirmed"), ("候选分支", "pending"), ("逆序连接", "reverse")]
    for i, (label, state) in enumerate(legend):
        px = 36 + 135 * (i % legend_columns)
        py = legend_y + 22 * (i // legend_columns)
        color = edge_colors.get(state, "#47515c")
        dash = 'stroke-dasharray="6 5"' if state == "reverse" else ""
        svg.append(f'<path d="M{px} {py}h24" stroke="{color}" stroke-width="3" {dash}/>')
        svg.append(f'<text x="{px + 30}" y="{py + 4}" fill="#202832">{label}</text>')
    return "\n".join([*svg, "</svg>"])
