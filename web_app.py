"""Run from PyCharm to edit your local roadmap in a browser."""
import argparse
import csv
import errno
import hashlib
import json
import os
import subprocess
import tempfile
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from uuid import uuid4

from generate import ROOT, build, project_due_date, project_from_tasks, read_csv

FIELDS = (
    "id", "name", "module_id", "start", "end", "status", "spent_hours", "next",
    "kind", "result", "confirmed", "module_name", "module_deadline",
    "module_budget_hours", "module_start", "module_end", "project_deadline", "task_details",
)
DEFAULT_FILE = ROOT / "projects" / "Project_control" / "project.csv"
SESSION_FILE = ROOT / ".last_project.json"
OPEN_FILES = {}


def revision(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def last_project():
    try:
        data = json.loads(SESSION_FILE.read_text(encoding="utf-8"))
        file = Path(data["file"])
        if file.is_file():
            return file, ""
        return DEFAULT_FILE, "上次的项目文件已移动或删除。"
    except FileNotFoundError:
        return DEFAULT_FILE, ""
    except (OSError, ValueError, KeyError, TypeError):
        return DEFAULT_FILE, "无法读取上次打开的项目。"


def atomic_write(file, write, *, encoding):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding=encoding, newline="", dir=file.parent, delete=False
        ) as output:
            temporary = Path(output.name)
            write(output)
        if file.is_file():
            temporary.chmod(file.stat().st_mode & 0o777)
        temporary.replace(file)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def remember(file):
    atomic_write(SESSION_FILE, lambda handle: json.dump({"file": str(file)}, handle, ensure_ascii=False),
                 encoding="utf-8")


def save_rows(file, rows):
    def write(output):
        writer = csv.DictWriter(output, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    atomic_write(file, write, encoding="utf-8-sig")


def file_picker(*, save=False, current=None):
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        raise ValueError("文件选择器需要 Linux 图形桌面，请从桌面会话启动应用。")
    last, _ = last_project()
    base = current or last
    initial = base.with_name(f"{base.stem}_副本.csv") if save and current else base
    if save and current is None:
        parent = initial.parent if initial.parent.is_dir() else ROOT
        initial = parent / "新项目.csv"
    command = ["zenity", "--file-selection", "--file-filter=CSV 文件 | *.csv *.CSV",
               f"--filename={initial}", f"--title={'保存项目 CSV' if save else '打开项目 CSV'}"]
    if save:
        command.append("--save")
    try:
        result = subprocess.run(command, capture_output=True, text=True, check=False)
    except FileNotFoundError as error:
        raise ValueError("系统缺少 Zenity 文件选择器。") from error
    if result.returncode == 1:
        return None
    if result.returncode != 0:
        raise ValueError("系统文件选择器未能打开。")
    file = Path(result.stdout.removesuffix("\n")).expanduser().resolve()
    if save and not file.suffix:
        file = file.with_suffix(".csv")
    if file.suffix.lower() != ".csv":
        raise ValueError("请选择 .csv 文件。")
    if save and file.exists():
        result = subprocess.run(
            ["zenity", "--question", "--title=确认覆盖", "--no-markup",
             f"--text=覆盖 \n{file}？"],
            capture_output=True, check=False,
        )
        if result.returncode != 0:
            return None
    return file


def project_payload(file):
    hash_before = revision(file)
    with file.open(encoding="utf-8-sig", newline="") as source:
        fields = next(csv.reader(source, strict=True), [])
    if not {"id", "name", "module_id", "start", "end"} <= {field.strip() for field in fields} or "type" in fields:
        raise ValueError("请选择 Project Control 的任务 CSV，表头需要 id、name、module_id、start、end。")
    rows = read_csv(file)
    if hash_before != revision(file):
        raise ValueError("CSV 正在被修改，请重新打开。")
    deadline = project_due_date(rows)
    token = uuid4().hex
    OPEN_FILES[token] = file
    return {"name": file.stem, "filename": file.name, "rows": rows, "revision": hash_before,
            "token": token, "project_deadline": deadline.isoformat() if deadline else ""}


class RoadmapHandler(BaseHTTPRequestHandler):
    def send_content(self, body, kind, status=200):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, data, status=200):
        self.send_content(json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8", status)

    def local_request(self):
        host = f"127.0.0.1:{self.server.server_port}"
        return self.headers.get("Host") == host and self.headers.get("Origin") in (None, f"http://{host}")

    def do_GET(self):
        if not self.local_request():
            self.send_json({"error": "请通过本机地址访问。"}, 403)
            return
        try:
            if self.path == "/":
                self.send_content((ROOT / "editor.html").read_bytes(), "text/html; charset=utf-8")
            elif self.path == "/api/project":
                file, warning = last_project()
                data = project_payload(file) if file.is_file() else {"rows": [], "name": "未命名项目"}
                self.send_json({**data, "warning": warning})
            else:
                self.send_json({"error": "页面不存在"}, 404)
        except (OSError, ValueError, csv.Error) as error:
            self.send_json({"error": str(error)}, 422)

    def do_POST(self):
        if not self.local_request() or self.headers.get_content_type() != "application/json":
            self.send_json({"error": "请求来源或格式无效。"}, 403)
            return
        if self.path not in ("/api/preview", "/api/save", "/api/save-as", "/api/open"):
            self.send_json({"error": "页面不存在"}, 404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 2_000_000:
                raise ValueError("请求大小无效")
            data = json.loads(self.rfile.read(length))
            if self.path == "/api/open":
                file = file_picker()
                if file is None:
                    self.send_json({"cancelled": True})
                    return
                payload = project_payload(file)
                remember(file)
                self.send_json(payload)
                return
            rows = data["rows"]
            if not isinstance(rows, list) or any(
                not isinstance(row, dict) or any(not isinstance(value, str) for value in row.values())
                for row in rows
            ):
                raise ValueError("任务数据格式无效")
            clean = [{field: row.get(field, "").strip() for field in FIELDS} for row in rows]
            if "project_deadline" in data:
                deadline = data["project_deadline"]
                if not isinstance(deadline, str):
                    raise ValueError("项目截止日格式无效")
                for row in clean:
                    row["project_deadline"] = ""
                if deadline and not clean:
                    raise ValueError("请先新增任务，再设置项目截止日")
                if clean:
                    clean[0]["project_deadline"] = deadline
            canvas_width = data.get("canvas_width")
            fit_width = data.get("fit_width")
            if fit_width is not None and (type(fit_width) is not int or not 320 <= fit_width <= 1_000_000):
                raise ValueError("预览区域宽度无效")
            show_deadlines = data.get("show_deadlines", True)
            if canvas_width is not None and (type(canvas_width) is not int or not 73 <= canvas_width <= 1_000_000):
                raise ValueError("时间轴宽度必须在 73 到 1000000 像素之间")
            if not isinstance(show_deadlines, bool):
                raise ValueError("截止日期预览设置无效")
            _, _, svg = build(project_from_tasks([row.copy() for row in clean]),
                              canvas_width=canvas_width, fit_width=fit_width, show_deadlines=show_deadlines)
            response = {"svg": svg}
            if self.path in ("/api/save", "/api/save-as"):
                token = data.get("token")
                current = OPEN_FILES.get(token)
                if token and current is None:
                    raise ValueError("服务已重启，请重新打开 CSV 后再保存。")
                file = current
                if self.path == "/api/save-as" or current is None:
                    file = file_picker(save=True, current=current)
                    if file is None:
                        self.send_json({"cancelled": True})
                        return
                if file == current and data.get("revision") != revision(file):
                    self.send_json({"error": "CSV 已被其他程序修改，请重新打开后合并修改。"}, 409)
                    return
                save_rows(file, clean)
                remember(file)
                if file != current:
                    token = uuid4().hex
                    OPEN_FILES[token] = file
                response.update(name=file.stem, filename=file.name, revision=revision(file), token=token)
            self.send_json(response)
        except (csv.Error, ValueError, KeyError, TypeError, ArithmeticError, OSError) as error:
            self.send_json({"error": str(error)}, 422)


def open_server(port):
    try:
        return HTTPServer(("127.0.0.1", 8765 if port is None else port), RoadmapHandler)
    except OSError as error:
        if error.errno != errno.EADDRINUSE:
            raise
        if port is not None:
            raise SystemExit(f"端口 {port} 已被占用，请改用其他 --port 值。") from None
        return HTTPServer(("127.0.0.1", 0), RoadmapHandler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, help="指定本地端口，默认优先使用 8765")
    parser.add_argument("--no-browser", action="store_true")
    options = parser.parse_args()
    with open_server(options.port) as server:
        url = f"http://127.0.0.1:{server.server_port}"
        print(f"项目编辑器：{url}", flush=True)
        if not options.no_browser:
            threading.Timer(0.2, webbrowser.open, args=(url,)).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
