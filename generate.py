"""Run this file from PyCharm to rebuild the project dashboard."""

import csv
import sys
import webbrowser
from datetime import date
from decimal import Decimal
from pathlib import Path

from branch_gantt import decision_choices, render_branch_gantt

ROOT = Path(__file__).resolve().parent


def read_csv(name):
    with (ROOT / name).open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source, strict=True)
        rows = []
        for row in reader:
            if None in row:
                raise ValueError(f"{name} 第 {reader.line_num} 行列数过多，请检查逗号或引号")
            cleaned = {key.strip(): (value or "").strip() for key, value in row.items()}
            if any(cleaned.values()):
                rows.append(cleaned)
        return rows


def load_project():
    project = ROOT / "projects" / "Project_control" / "project.csv"
    if not project.is_file():
        project = ROOT / "project.csv"
    if not project.is_file():
        return read_csv("modules.csv"), read_csv("tasks.csv"), read_csv("links.csv")

    rows = read_csv(project)
    if not rows or "type" not in rows[0]:
        return project_from_tasks(rows)
    return load_typed_project(rows)


def load_typed_project(rows):
    groups = {"module": [], "task": [], "link": []}
    required = {
        "module": ("id", "name", "start", "end", "deadline", "status"),
        "task": ("id", "module_id", "name"),
        "link": ("from", "to"),
    }
    optional = {
        "module": {"budget_hours": ""},
        "task": {"kind": "task", "spent_hours": "", "result": "", "status": "todo",
                 "start": "", "end": "", "confirmed": ""},
        "link": {"condition": ""},
    }
    for row in rows:
        kind = row.get("type", "").lower()
        if kind not in groups:
            raise ValueError(f"project.csv 的 type 必须是 module、task 或 link，收到 {kind!r}")
        missing = [field for field in required[kind] if not row.get(field)]
        if missing:
            record = row.get("id") or f'{row.get("from", "")} → {row.get("to", "")}'
            raise ValueError(f"project.csv 的 {kind} {record!r} 缺少 {', '.join(missing)}")
        for field, default in optional[kind].items():
            row[field] = row.get(field) or default
        groups[kind].append(row)
    return groups["module"], groups["task"], groups["link"]


def project_from_tasks(rows):
    grouped = {}
    links = []
    defaults = {"kind": "task", "spent_hours": "", "result": "",
                "status": "todo", "confirmed": ""}
    metadata = {
        "module_name": "name", "module_start": "start", "module_end": "end",
        "module_deadline": "deadline", "module_budget_hours": "budget_hours",
    }
    for row in rows:
        for field in ("id", "name", "module_id", "start", "end"):
            if not row.get(field):
                raise ValueError(f"任务 {row.get('id', '')!r} 缺少 {field}")
        for field, default in defaults.items():
            row[field] = row.get(field) or default
        grouped.setdefault(row["module_id"], []).append(row)
        for entry in (row.get("next") or "").split("|"):
            if not entry.strip():
                continue
            target, _, condition = entry.partition("=")
            if not target.strip():
                raise ValueError(f"任务 {row['id']} 的 next 缺少目标任务 ID")
            links.append({"from": row["id"], "to": target.strip(), "condition": condition.strip()})

    modules = []
    for key, tasks in grouped.items():
        start = min(date.fromisoformat(task["start"]) for task in tasks)
        end = max(date.fromisoformat(task["end"]) for task in tasks)
        statuses = {task["status"] for task in tasks} - {"dropped"}
        status = "done" if statuses == {"done"} else "todo"
        if "doing" in statuses or ("done" in statuses and "todo" in statuses):
            status = "doing"
        module = {"id": key, "name": key, "start": start.isoformat(),
                  "end": end.isoformat(), "status": status, "budget_hours": ""}
        for column, field in metadata.items():
            values = {task[column] for task in tasks if task.get(column)}
            if len(values) > 1:
                raise ValueError(f"大模块 {key} 的 {column} 有多个不同值，请统一或只填一次")
            if values:
                module[field] = values.pop()
        module.setdefault("deadline", module["end"])
        modules.append(module)
    return modules, rows, links


def index(rows):
    records = {}
    for row in rows:
        key = row["id"]
        if not key or key in records:
            raise ValueError(f"空白或重复的 ID：{key!r}")
        records[key] = row
    return records


def hours(value):
    amount = Decimal(value or "0")
    if not amount.is_finite() or amount < 0:
        raise ValueError(f"工时必须是非负数：{value}")
    return amount


def gantt_label(text):
    return text.translate(str.maketrans({":": "：", ",": "，", ";": "；", "#": "＃", "%": "％"}))


def flow_label(text):
    return "".join(
        f"#{ord(char)};" if char in '#"<>|&`' else char
        for char in text
    )


def project_due_date(tasks):
    values = {task["project_deadline"] for task in tasks if task.get("project_deadline")}
    if len(values) > 1:
        raise ValueError("项目截止日只能设置一个")
    if not values:
        return None
    try:
        return date.fromisoformat(values.pop())
    except ValueError as error:
        raise ValueError("项目截止日需要使用 YYYY-MM-DD 格式") from error


def build(project=None, *, canvas_width=None, fit_width=None, show_deadlines=True):
    module_rows, task_rows, links = load_project() if project is None else project
    modules, tasks = index(module_rows), index(task_rows)
    for key, task in tasks.items():
        if task["module_id"] not in modules:
            raise ValueError(f"任务 {key} 引用了不存在的模块 {task['module_id']!r}")
    for link in links:
        for field in ("from", "to"):
            if link[field] not in tasks:
                raise ValueError(f"连线 {link['from']} → {link['to']} 引用了不存在的任务 {link[field]!r}")
    totals = dict.fromkeys(modules, Decimal(0))
    states = {"todo": "", "doing": "active, ", "done": "done, ", "blocked": "crit, "}
    node_ids = {key: f"t{i}" for i, key in enumerate(tasks)}
    flow = ["flowchart LR"]
    for key, task in tasks.items():
        amount = hours(task["spent_hours"])
        totals[task["module_id"]] += amount
        label = flow_label(f'{task["name"]} · 已用 {amount:f} h')
        node = node_ids[key]
        if task["kind"] == "decision":
            if task["result"]:
                label += " · 结论 " + flow_label(task["result"])
            flow.append(f'    {node}{{"{label}"}}')
        elif task["kind"] == "task":
            flow.append(f'    {node}["{label}"]')
        else:
            raise ValueError(f"{key} 的 kind 必须是 task 或 decision")

    choices, branch_labels = decision_choices(tasks, links)
    for i, link in enumerate(links):
        source, target = link["from"], link["to"]
        label = link["condition"]
        task = tasks[source]
        arrow = f'-->|"{flow_label(branch_labels.get(i, label))}"|' if label else "-->"
        flow.append(f"    {node_ids[source]} {arrow} {node_ids[target]}")
        if label and task["result"]:
            style = (
                "stroke:#147d64,stroke-width:3px"
                if choices.get(source) == i
                else "stroke:#aaa,stroke-dasharray:5 4"
            )
            flow.append(f"    linkStyle {i} {style}")

    gantt = ["gantt", "    title 模块排期与累计工时", "    dateFormat YYYY-MM-DD"]
    for i, (key, module) in enumerate(modules.items()):
        start, end = (date.fromisoformat(module[field]) for field in ("start", "end"))
        deadline = date.fromisoformat(module["deadline"])
        if end < start:
            raise ValueError(f"{key} 的 end 不得早于 start")
        name = gantt_label(module["name"])
        budget = hours(module["budget_hours"])
        gantt.extend([
            f"    section {name}",
            f"    已用 {totals[key]:f} h / 预算 {budget:f} h :{states[module['status']]}m{i}, {start}, {end}",
            f"    截止日 :milestone, ddl{i}, {deadline}, 0d",
        ])
    deadline = project_due_date(task_rows)
    if deadline is not None:
        gantt.extend(["    section 项目", f"    项目截止日 :milestone, project_deadline, {deadline}, 0d"])
    roadmap = render_branch_gantt(modules, tasks, links, canvas_width=canvas_width,
                                  fit_width=fit_width, show_deadlines=show_deadlines, project_deadline=deadline)
    return "\n".join(gantt), "\n".join(flow), roadmap


def write_outputs(gantt, flow, roadmap):
    output = ROOT / "output"
    output.mkdir(exist_ok=True)
    for name, diagram in (("gantt.mmd", gantt), ("flowchart.mmd", flow)):
        (output / name).write_text(diagram + "\n", encoding="utf-8")

    (output / "branch_gantt.svg").write_text(roadmap, encoding="utf-8")

    page = output / "dashboard.html"
    page.write_text(f"""<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>研究项目进度</title>
<style>
body {{ font: 16px system-ui, sans-serif; margin: 2rem auto; width: min(95%, 1200px); }}
section {{ overflow: auto; padding: 1rem; border: 1px solid #d9dfdf; margin-bottom: 1rem; }}
</style>
<h1>研究项目进度</h1>
<section aria-label="项目时间轴">{roadmap}</section>
</html>
""", encoding="utf-8")
    return page


def main():
    try:
        page = write_outputs(*build())
    except (csv.Error, ValueError, KeyError, ArithmeticError, OSError, AttributeError) as error:
        raise SystemExit(f"请检查 CSV：{error}") from error
    print(f"已生成：{page}")
    if "--no-browser" not in sys.argv[1:]:
        webbrowser.open(page.as_uri())


if __name__ == "__main__":
    main()
