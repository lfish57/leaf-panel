"""Local feature journal for Codex. Python 3.10+, standard library only."""
import argparse
import json
import mimetypes
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import webbrowser
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen
from uuid import UUID
import follow
import capture
import annotations
import ask
import model_reader
from viewport import Locator

HERE = Path(__file__).resolve().parent
STORE = Path(os.getenv("LEAF_PANEL_DATA") or Path.home() / ".leaf-panel")
PORT = int(os.getenv("LEAF_PANEL_PORT", "47862"))
URL = f"http://127.0.0.1:{PORT}"
READER_OFFSET = 111
READER_CAPABILITY = b"leaf-live-reader-v6"
STATES = ("制作中", "待验证", "需修改", "已验证")
MEDIA = {".mp4", ".webm", ".png", ".jpg", ".jpeg", ".webp", ".gif"}


def connect():
    STORE.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(STORE / "journal.db", timeout=8)
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE IF NOT EXISTS detailed_chat(session TEXT PRIMARY KEY)")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_persona(
        session TEXT PRIMARY KEY, role TEXT NOT NULL, manner TEXT NOT NULL, enabled INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY, project TEXT, feature TEXT, title TEXT, state TEXT,
        note TEXT, actor TEXT, proof TEXT, media TEXT, link TEXT, session TEXT, stamp REAL)""")
    return db


def record(args):
    project = Path(args.project).resolve(strict=True)
    if not project.is_dir() or not all(s.strip() for s in (args.feature,args.title,args.note,args.actor)):
        raise ValueError("请提供项目目录、功能标识、标题、变化说明和负责人。")
    if args.state == "已验证" and not args.proof.strip():
        raise ValueError("请填写实际验证结果。")
    media = ""
    if args.media:
        file = (project / args.media).resolve(strict=True)
        if not file.is_relative_to(project) or not file.is_file() or file.suffix.lower() not in MEDIA:
            raise ValueError("预览须为项目内的图片或视频。")
        media = str(file)
    if args.link:
        link = urlsplit(args.link)
        if link.scheme not in ("http","https") or link.hostname not in ("localhost","127.0.0.1","::1") or link.username or link.password:
            raise ValueError("交互预览须使用本机 HTTP 地址。")
    session = args.session or os.getenv("CODEX_THREAD_ID", "")
    if session:
        session = str(UUID(session))
    with closing(connect()) as db, db:
        db.execute("INSERT INTO events VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?)",
                   (str(project),args.feature,args.title,args.state,args.note,args.actor,args.proof,
                    media,args.link,session,time.time()))


class Activity:
    """Tail the selected chat only. Never expose commands or conversation text."""
    def __init__(self):
        self.files = {}

    def read(self, session):
        if not session:
            return None
        root = Path(os.getenv("CODEX_HOME") or Path.home()/".codex") / "sessions"
        path = self.files.get(session)
        if not path:
            path = next(root.glob(f"*/*/*/rollout-*-{session}.jsonl"), None)
            if not path:
                return None
            self.files[session] = path
        try:
            with path.open("rb") as stream:
                stream.seek(max(0, path.stat().st_size-196608))
                lines = stream.read().splitlines()
        except OSError:
            return None
        for line in reversed(lines):
            try:
                event = json.loads(line)
            except (ValueError, UnicodeError):
                continue
            p = event.get("payload", {})
            kind = p.get("type")
            label = {"task_started":"开始处理任务","task_complete":"本轮工作已结束",
                     "turn_aborted":"本轮工作已中断"}.get(kind)
            if kind in ("custom_tool_call","function_call"):
                name = p.get("name","")
                label = "正在修改文件" if "apply_patch" in name else "正在使用工作工具"
            if kind in ("custom_tool_call_output","function_call_output"):
                label = "收到工具执行结果"
            if kind == "agent_message":
                label = "更新了工作说明"
            if label:
                return {"text":label, "time":event.get("timestamp")}
        return None


activity = Activity()
locator = Locator()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def json_reply(self, data, status=200):
        self.respond(json.dumps(data,ensure_ascii=False).encode(),"application/json; charset=utf-8",status)

    def do_POST(self):
        host=self.headers.get("Host","")
        if (host not in (f"127.0.0.1:{PORT}",f"localhost:{PORT}") or
                self.headers.get("Origin") != "http://"+host or self.headers.get_content_type()!="application/json"):
            return self.send_error(403)
        code=re.fullmatch(r"/api/analysis/(\d+)",self.path)
        if self.path=="/api/persona":
            try:
                length=int(self.headers.get("Content-Length",0))
                if not 0<length<=8192:
                    raise ValueError()
                body=json.loads(self.rfile.read(length))
                session=str(UUID(body["session"]))
                role,manner=body["role"].strip(),body["manner"].strip()
                if max(len(role),len(manner))>300 or type(body["enabled"]) is not bool:
                    raise ValueError()
                with closing(connect()) as db, db:
                    if role or manner:
                        db.execute("""INSERT INTO chat_persona VALUES(?,?,?,?) ON CONFLICT(session)
                            DO UPDATE SET role=excluded.role,manner=excluded.manner,enabled=excluded.enabled""",
                            (session,role,manner,body["enabled"]))
                    else:
                        db.execute("DELETE FROM chat_persona WHERE session=?",(session,))
                return self.json_reply({"saved":True})
            except (ValueError,KeyError,TypeError,AttributeError):
                return self.json_reply({"error":"请确认聊天有效，每项填写 300 字以内。"},400)
        if self.path=="/api/detail-setting":
            try:
                length=int(self.headers.get("Content-Length",0))
                if not 0<length<=256:
                    raise ValueError()
                body=json.loads(self.rfile.read(length))
                session=str(UUID(body["session"]))
                if type(body["enabled"]) is not bool:
                    raise ValueError()
                with closing(connect()) as db, db:
                    if body["enabled"]:
                        db.execute("INSERT OR IGNORE INTO detailed_chat VALUES(?)",(session,))
                    else:
                        db.execute("DELETE FROM detailed_chat WHERE session=?",(session,))
                return self.json_reply({"enabled":body["enabled"]})
            except (ValueError,KeyError,TypeError,AttributeError):
                return self.json_reply({"error":"聊天或开关值无效。"},400)
        question=re.fullmatch(r"/api/ask/(operation/)?([1-9]\d*)",self.path)
        if question:
            try:
                length=int(self.headers.get("Content-Length",0))
                if not 0<length<=12000:
                    raise ValueError("提问内容过长或为空。")
                body=json.loads(self.rfile.read(length))
                with closing(connect()) as db:
                    record=int(question[2])
                    state=ask.submit(db,-record if question[1] else record,body,locator)
                return self.json_reply({"state":state})
            except (ValueError,KeyError,TypeError,AttributeError,sqlite3.Error) as exc:
                return self.json_reply({"error":str(exc) if type(exc) is ValueError else "提问数据无效或暂时无法保存。"},400)
        if not code:
            return self.send_error(404)
        if not model_reader.worker.acquire(blocking=False):
            return self.json_reply({"error":"已有一份解读正在生成，请稍后再试。"},409)
        try:
            length=int(self.headers.get("Content-Length",0))
            if not 0<length<=1024:
                raise ValueError("模型选项无效。")
            options=json.loads(self.rfile.read(length))
            model,effort=options["model"],options["effort"]
            change=int(code[1])
            with closing(connect()) as db:
                row=db.execute("""SELECT c.path,c.patch,e.session,e.feature FROM code_change c
                    JOIN events e ON e.id=c.event WHERE c.id=?""",(change,)).fetchone()
                if not row:
                    return self.send_error(404)
                notes=model_reader.cached(db,change,model,effort)
                if notes is None:
                    try:
                        label=locator.request_labels(db,row["session"]).get(row["feature"].removeprefix("auto-"),"")
                    except OSError:
                        label=""
                    notes=model_reader.read_patch(row["patch"],Path(row["path"]).name,label,model,effort)
                    with db:
                        db.execute("INSERT OR REPLACE INTO model_reading VALUES(?,?,?,?)",
                                   (change,model,effort,json.dumps(notes,ensure_ascii=False)))
            self.json_reply({"notes":notes})
        except subprocess.TimeoutExpired:
            self.json_reply({"error":"模型响应超时，可以重试。"},504)
        except (KeyError,TypeError,ValueError,OSError,sqlite3.Error) as exc:
            message=str(exc) if type(exc) is ValueError else "这次模型解读未完成，可以重试。"
            self.json_reply({"error":message},400)
        finally:
            model_reader.worker.release()

    def do_GET(self):
        if self.headers.get("Host") not in (f"127.0.0.1:{PORT}",f"localhost:{PORT}"):
            return self.send_error(403)
        route = urlsplit(self.path).path
        if route.startswith("/api/chat-name/"):
            try:
                session=str(UUID(route.removeprefix("/api/chat-name/")))
            except ValueError:
                return self.send_error(400)
            return self.json_reply({"name":follow.chat_name(session)})
        if route=="/api/persona":
            try:
                session=str(UUID(parse_qs(urlsplit(self.path).query)["session"][0]))
            except (ValueError,KeyError):
                return self.json_reply({"error":"请选择聊天。"},400)
            with closing(connect()) as db:
                card=db.execute("SELECT role,manner,enabled FROM chat_persona WHERE session=?",(session,)).fetchone()
            return self.json_reply(dict(role=card[0],manner=card[1],enabled=bool(card[2])) if card
                                   else dict(role="",manner="",enabled=True))
        operation=re.fullmatch(r"/api/operations/(\d+)",route)
        if operation:
            with closing(connect()) as db:
                row=db.execute("SELECT code FROM operation WHERE id=?",(operation[1],)).fetchone()
            if not row:
                return self.send_error(404)
            return self.json_reply({"code":row["code"]})
        if route == "/api/models":
            return self.json_reply({"models":model_reader.models(),"default":model_reader.DEFAULT})
        if route == "/api/ping":
            if parse_qs(urlsplit(self.path).query).get("reader") == ["1"]:
                # The original local window may discover a newer read-only service during an update.
                self.send_response(200)
                self.send_header("Access-Control-Allow-Origin", f"http://127.0.0.1:{PORT-READER_OFFSET}")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(READER_CAPABILITY)))
                self.end_headers()
                self.wfile.write(READER_CAPABILITY)
                return
            return self.respond(b"leaf-panel-v3","text/plain")
        if route == "/api/viewport":
            doc=follow.current(STORE)
            session=doc.get("thread","")
            with closing(connect()) as db:
                try:
                    target=locator.locate(db,session,doc.get("cues",[])[:8])
                except OSError:
                    target={}
            return self.respond(json.dumps(dict(session=session,target=target),ensure_ascii=False).encode(),"application/json; charset=utf-8")
        code = re.fullmatch(r"/api/code/(\d+)",route)
        if code:
            with closing(connect()) as db:
                row = db.execute("""SELECT c.patch,c.notice,c.path,e.session,e.feature,e.stamp FROM code_change c
                    JOIN events e ON e.id=c.event WHERE c.id=?""",(code[1],)).fetchone()
                if row is None:
                    return self.send_error(404)
                try:
                    note=locator.work_note(db,row["session"],row["feature"],row["stamp"])
                except OSError:
                    note=""
                spans = annotations.for_patch(db, int(code[1]), row["patch"], row["path"], authored_only=True)
                opts=parse_qs(urlsplit(self.path).query)
                reading=model_reader.cached(db,int(code[1]),opts.get("model",[""])[0],opts.get("effort",[""])[0])
            return self.respond(json.dumps(dict(patch=row["patch"],notice=row["notice"],workNote=note,
                annotations=spans,modelNotes=reading),ensure_ascii=False).encode(),"application/json; charset=utf-8")
        if route == "/api/journal":
            query = parse_qs(urlsplit(self.path).query)
            context = None
            if query.get("follow") == ["1"]:
                context = follow.resolve(follow.current(STORE), query.get("choice",[""])[0])
            with closing(connect()) as db:
                db.execute("BEGIN")
                detailed={row[0] for row in db.execute("SELECT session FROM detailed_chat")}
                if context is None:
                    rows = db.execute("SELECT * FROM events ORDER BY id").fetchall()
                elif context["session"]:
                    rows = db.execute("SELECT * FROM events WHERE session=? ORDER BY id",(context["session"],)).fetchall()
                else:
                    rows = []
                scope_sql = " WHERE e.session=?" if context is not None else ""
                args = (context["session"],) if context is not None else ()
                ops={}
                for op in db.execute("""SELECT id,session,turn,tool,substr(code,1,400) AS preview,
                         length(code)>400 AS more,purpose,source,state,started,d.detail FROM operation e
                         LEFT JOIN operation_detail d ON d.operation_id=e.id"""
                         +scope_sql+" ORDER BY id DESC",args):
                    ops.setdefault((op["session"],op["turn"]),[]).append(dict(op))
                codes = {}
                for c in db.execute("""SELECT c.id,c.event,c.path,c.kind,e.stamp,e.feature,e.session,
                         (SELECT MAX(rowid) FROM code_annotation a WHERE a.change_id=c.id) AS annotationVersion,
                         s.anchor AS sharedAnchor,s.note AS sharedNote
                        FROM code_change c JOIN events e ON e.id=c.event
                        LEFT JOIN shared_annotation s ON s.change_id=c.id"""+scope_sql+" ORDER BY e.stamp,c.id",args):
                    codes.setdefault((c["session"],c["feature"]),[]).append(dict(c))
                turns = {}
                for t in db.execute("SELECT session,turn,started,ended FROM capture_turn e"+scope_sql+" ORDER BY started DESC",args):
                    turns.setdefault(t["session"],[]).append(t)
                labels = {}
                if codes and context and context["session"]:
                    try:
                        labels = locator.request_labels(db,context["session"])
                    except OSError:
                        pass
            items = {}
            for row in rows:
                key = (row["project"],row["feature"],row["session"])
                item = items.setdefault(key, {"events":[], "code":[]})
                item.update(project=key[0], feature=key[1], title=row["title"], state=row["state"],
                            note=row["note"], session=row["session"], id=row["id"])
                file = Path(row["media"])
                item["events"].append(dict(id=row["id"], actor=row["actor"],state=row["state"],
                    note=row["note"],proof=row["proof"],stamp=row["stamp"],link=row["link"],
                    media=f"/media/{row['id']}" if row["media"] and file.is_file() else "",
                    kind="video" if file.suffix.lower() in (".mp4",".webm") else "image"))
                if key[1].startswith("auto-"):
                    item["operations"]=ops.get((key[2],key[1][5:]),[])
                    item["code"] = codes.get((key[2],key[1]),[])
                    if key[1][5:] in labels:
                        item["requestLabel"] = labels[key[1][5:]]
                else:
                    # Rich notes can share a turn. Label its patches explicitly as same-turn evidence.
                    t = next((t for t in turns.get(key[2],[]) if t["started"]<=row["stamp"]),None)
                    if t and (t["ended"] is None or row["stamp"]<=t["ended"]):
                        known = {c["id"] for c in item["code"]}
                        item["code"].extend(c for c in codes.get((key[2],"auto-"+t["turn"]),[]) if c["id"] not in known)
            sessions = {i["session"] for i in items.values() if i["session"]}
            if context and context["session"]:
                sessions.add(context["session"])
            data = {"context":context,"items":list(items.values()),"detailSessions":sorted(sessions & detailed),
                    "activity":{s:activity.read(s) for s in sessions}}
            return self.respond(json.dumps(data,ensure_ascii=False).encode(),"application/json; charset=utf-8")
        match = re.fullmatch(r"/media/(\d+)",route)
        if match:
            with closing(connect()) as db:
                row = db.execute("SELECT media,project FROM events WHERE id=?", (int(match[1]),)).fetchone()
            if row and row["media"]:
                path = Path(row["media"]).resolve()
                if path.is_relative_to(Path(row["project"])) and path.is_file() and path.suffix.lower() in MEDIA:
                    return self.file(path)
            return self.send_error(404)
        name = {"/":"index.html","/panel.css":"panel.css","/panel.js":"panel.js","/leaves.png":"leaves.png"}.get(route)
        if name:
            return self.file(HERE/"web"/name)
        self.send_error(404)

    def respond(self, body, mime, status=200):
        self.send_response(status)
        self.send_header("Content-Type",mime)
        self.send_header("Content-Length",str(len(body)))
        self.send_header("Cache-Control","no-store")
        self.end_headers()
        self.wfile.write(body)

    def file(self, path):
        size = path.stat().st_size
        start, end = 0, size-1
        partial = self.headers.get("Range")
        if partial:
            m = re.fullmatch(r"bytes=(\d*)-(\d*)",partial)
            if not m or not any(m.groups()):
                return self.send_error(416)
            if m[1]:
                start = int(m[1])
                if m[2]:
                    end = min(end,int(m[2]))
            else:
                start = max(0,size-int(m[2]))
            if not 0 <= start <= end:
                return self.send_error(416)
        self.send_response(206 if partial else 200)
        self.send_header("Content-Type",mimetypes.guess_type(path)[0] or "application/octet-stream")
        self.send_header("Accept-Ranges","bytes")
        self.send_header("Content-Length",str(end-start+1))
        if partial:
            self.send_header("Content-Range",f"bytes {start}-{end}/{size}")
        self.end_headers()
        with path.open("rb") as file:
            file.seek(start)
            left = end-start+1
            try:
                while left:
                    block = file.read(min(left,65536))
                    if not block:
                        break
                    self.wfile.write(block)
                    left -= len(block)
            except (BrokenPipeError,ConnectionResetError):
                pass


def available():
    try:
        with urlopen(URL+"/api/ping",timeout=.5) as response:
            return response.read(32) == b"leaf-panel-v3"
    except OSError:
        return False


def reader_ready(url):
    try:
        with urlopen(url+"/api/ping?reader=1", timeout=1) as response:
            return response.read(64) == READER_CAPABILITY
    except OSError:
        return False


def ensure_reader():
    if reader_ready(URL):
        return
    port = PORT + READER_OFFSET
    address = f"http://127.0.0.1:{port}"
    if not reader_ready(address):
        subprocess.Popen([sys.executable,str(Path(__file__).resolve()),"serve-reader"],
            env={**os.environ, "LEAF_PANEL_PORT":str(port)},
            creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0),stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        for _ in range(30):
            if reader_ready(address):
                break
            time.sleep(.1)
        else:
            raise SystemExit("新版阅读服务未能启动，请检查本机阅读端口。")


def start_rail():
    if os.name != "nt":
        return
    subprocess.Popen(["powershell.exe","-NoProfile","-STA","-WindowStyle","Hidden","-ExecutionPolicy","Bypass",
                      "-File",str(HERE/"rail.ps1"),"-Python",sys.executable,"-PanelScript",str(HERE/"panel.py"),
                      "-PanelUrl",URL,"-DataDir",str(STORE)],creationflags=subprocess.CREATE_NO_WINDOW,
                     stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)


def ensure_services():
    if not available():
        subprocess.Popen([sys.executable,str(Path(__file__).resolve()),"serve"],
            creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0),stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        for _ in range(40):
            time.sleep(.1)
            if available():
                break
        else:
            raise SystemExit("面板启动失败，请检查本机端口或运行 panel.py serve。")
    ensure_reader()


def launch(browser=False):
    ensure_services()
    if browser or os.name != "nt":
        webbrowser.open(URL)
        print(URL)
        return
    STORE.mkdir(parents=True, exist_ok=True)
    start_rail()
    subprocess.Popen(["powershell.exe","-NoProfile","-WindowStyle","Hidden","-ExecutionPolicy","Bypass",
                      "-File",str(HERE/"floating.ps1"),"-PanelUrl",URL+"/?follow=1","-DataDir",str(STORE),
                      "-ResolverPython",str(Path(sys.executable).with_name("python.exe"))],
                     creationflags=subprocess.CREATE_NO_WINDOW,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    print("正在打开叶笺悬浮窗")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    subs = parser.add_subparsers(dest="command",required=True)
    update = subs.add_parser("record")
    for key in ("project","feature","title","note"):
        update.add_argument("--"+key,required=True)
    update.add_argument("--state",choices=STATES,required=True)
    update.add_argument("--actor",default="小简")
    for key in ("proof","media","link","session"):
        update.add_argument("--"+key,default="")
    subs.add_parser("serve")
    subs.add_parser("serve-reader")
    pending = subs.add_parser("unannotated", help="列出指定聊天还没有逐段批注的补丁")
    pending.add_argument("--session", default=os.environ.get("CODEX_THREAD_ID"))
    pending.add_argument("--turn", help="仅查看指定轮次")
    annotate = subs.add_parser("annotate")
    annotate.add_argument("--change", type=int, required=True)
    annotate.add_argument("--side", choices=("old","new"), default="new")
    annotate.add_argument("--start", type=int, required=True)
    annotate.add_argument("--end", type=int, required=True)
    annotate.add_argument("--note", required=True)
    shared = subs.add_parser("annotate-group", help="为同一轮服务于同一目的的补丁写一条共用批注")
    shared.add_argument("--changes", type=int, nargs="+", required=True)
    shared.add_argument("--note", required=True)
    subs.add_parser("rail")
    subs.add_parser("open").add_argument("--browser",action="store_true")
    args = parser.parse_args()
    if args.command in ("serve", "serve-reader"):
        with closing(connect()) as db:
            capture.schema(db)
            annotations.schema(db)
            annotations.install_chat_gates(db)
            ask.schema(db)
            model_reader.schema(db)
            db.commit()
        server = ThreadingHTTPServer(("127.0.0.1",PORT),Handler)
        sessions = Path(os.getenv("CODEX_HOME") or Path.home()/".codex")/"sessions"
        threading.Thread(target=capture.watch,args=(connect,sessions,args.command=="serve-reader"),daemon=True).start()
        server.serve_forever()
    elif args.command == "unannotated":
        if not args.session:
            parser.error("请用 --session 指定聊天。")
        with closing(connect()) as db:
            annotations.schema(db)
            rows=db.execute("""SELECT c.id,c.path,e.feature FROM code_change c JOIN events e ON e.id=c.event
                WHERE e.session=? AND (? IS NULL OR e.feature=?)
                  AND c.patch!='' AND NOT EXISTS (SELECT 1 FROM code_annotation a WHERE a.change_id=c.id)
                  AND NOT EXISTS (SELECT 1 FROM shared_annotation s WHERE s.change_id=c.id)
                ORDER BY c.id DESC""",(args.session,args.turn,"auto-"+(args.turn or "")))
            print(json.dumps([dict(row) for row in rows],ensure_ascii=False))
    elif args.command in ("annotate", "annotate-group"):
        try:
            with closing(connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                annotations.schema(db)
                if args.command=="annotate-group":
                    annotations.save_shared(db,args.changes,args.note,os.getenv("CODEX_THREAD_ID"))
                else:
                    annotations.save(db, args.change, args.side, args.start, args.end, args.note)
        except (ValueError,sqlite3.Error) as exc:
            parser.error(str(exc))
    elif args.command == "open":
        launch(args.browser)
    elif args.command == "rail":
        start_rail()
        ensure_services()
    else:
        try:
            record(args)
        except (ValueError,OSError) as exc:
            parser.error(str(exc))
