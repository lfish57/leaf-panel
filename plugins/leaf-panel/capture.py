"""Index completed Codex work locally, keeping patch evidence tied to its turn."""
import json
import logging
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID


def schema(db):
    import operations
    operations.schema(db)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS capture_config(since REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS capture_cursor(path TEXT PRIMARY KEY, offset INTEGER, cwd TEXT);
        CREATE TABLE IF NOT EXISTS capture_turn(session TEXT, turn TEXT, project TEXT, started REAL,
            ended REAL, command_event INTEGER, PRIMARY KEY(session,turn));
        CREATE TABLE IF NOT EXISTS capture_call(session TEXT, call TEXT, event INTEGER,
            PRIMARY KEY(session,call));
        CREATE TABLE IF NOT EXISTS code_change(id INTEGER PRIMARY KEY, event INTEGER, path TEXT,
            kind TEXT, patch TEXT, notice TEXT);
        CREATE INDEX IF NOT EXISTS code_event ON code_change(event);
    """)
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='operation_cursor'").fetchone():
        db.execute("CREATE TABLE operation_cursor(path TEXT PRIMARY KEY, offset INTEGER, cwd TEXT, turn TEXT)")
        db.execute("INSERT INTO operation_cursor(path,offset,cwd) SELECT path,offset,cwd FROM capture_cursor")
    db.execute("CREATE TABLE IF NOT EXISTS primary_cursor_turn(path TEXT PRIMARY KEY, turn TEXT)")
    db.execute("INSERT INTO capture_config SELECT ? WHERE NOT EXISTS(SELECT 1 FROM capture_config)",
               (time.time()-3600,))
    db.commit()


def first_offset(f, size, since):
    # Rollout timestamps are chronological. Seek near activation even in large old chats.
    target = datetime.fromtimestamp(since, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00","Z")
    lo, hi = 0, size
    while hi-lo > 262144:
        mid = (lo+hi)//2
        f.seek(mid)
        f.readline()
        pos = f.tell()
        line = f.readline(160)
        match = re.search(rb'"timestamp"\s*:\s*"([^"]+)"', line)
        if match and match[1].decode("ascii") < target:
            lo = pos
        else:
            hi = mid
    return lo


PRIVATE_FILE = re.compile(r"(?:^|[/\\])(?:\.env(?:\..*)?|auth\.json|credentials[^/\\]*|id_(?:rsa|ed25519)|[^/\\]+\.(?:pem|pfx|key))$", re.I)
SECRET = re.compile(r"(?:\b(?:sk-[\w-]{16,}|AIza[\w-]{30,}|gh[pousr]_[\w]{20,})|-----BEGIN .*PRIVATE KEY-----|(?:password|api[_-]?key|access[_-]?token|secret)\s*[:=]\s*[\"'][^\s\"']{6,})", re.I)


def snapshot(db, eid, path, change):
    kind = change.get("type","update")
    diff = change.get("unified_diff") or change.get("diff") or ""
    content = change.get("content")
    notice = ""
    if PRIVATE_FILE.search(path) or PRIVATE_FILE.search(str(change.get("move_path") or "")):
        diff,notice = "", "敏感文件仅记录路径。"
    elif kind in ("add","delete") and isinstance(content,str):
        lines = content[:250000].splitlines()
        prefix = "+" if kind=="add" else "-"
        header = "@@ -0,0 +1,%d @@" if kind=="add" else "@@ -1,%d +0,0 @@"
        diff = "\n".join([header % len(lines), *(prefix+l for l in lines)])
        if len(content)>250000:
            notice = "仅保存前段代码。"
    if len(diff)>250000:
        diff,notice = diff[:250000], "仅保存前段代码。"
    if SECRET.search(diff):
        diff,notice = "", "改动含疑似凭据，已隐藏代码。"
    if not diff and not notice:
        notice = "此事件没有可显示的文本差异。"
    if change.get("move_path"):
        path += " → "+str(change["move_path"])
    db.execute("INSERT INTO code_change VALUES(NULL,?,?,?,?,?)",(eid,path,kind,diff,notice))


def add_event(db, session, turn, project, stamp, title, state, note):
    return db.execute("INSERT INTO events VALUES(NULL,?,?,?,?,?,'Codex','','','',?,?)",
        (project,"auto-"+turn,title,state,note,session,stamp)).lastrowid


def consume(db, session, cwd, event, since):
    data = event.get("payload") or {}
    if event.get("type") in ("session_meta","turn_context"):
        return data.get("cwd") or cwd
    kind = data.get("type")
    if kind not in ("task_started","task_complete","turn_aborted","item_completed","patch_apply_end"):
        return cwd
    item = data.get("item") or {}
    turn = data.get("turn_id")
    if not turn or (kind=="item_completed" and item.get("type") not in ("CommandExecution","FileChange")):
        return cwd
    stamp = datetime.fromisoformat(event["timestamp"].replace("Z","+00:00")).timestamp()
    if stamp < since:
        return cwd
    project = cwd or item.get("cwd") or "工作区"
    db.execute("INSERT OR IGNORE INTO capture_turn VALUES(?,?,?,?,NULL,NULL)",(session,turn,project,stamp))
    if kind in ("task_complete","turn_aborted"):
        db.execute("UPDATE capture_turn SET ended=? WHERE session=? AND turn=?",(stamp,session,turn))
    elif item.get("type")=="CommandExecution":
        previous = db.execute("SELECT command_event FROM capture_turn WHERE session=? AND turn=?",(session,turn)).fetchone()[0]
        if previous is None and not db.execute("SELECT 1 FROM capture_call c JOIN events e ON e.id=c.event WHERE e.session=? AND e.feature=? LIMIT 1",(session,"auto-"+turn)).fetchone():
            eid = add_event(db,session,turn,project,stamp,"工作区操作","已记录","Codex 执行了本地命令。")
            db.execute("UPDATE capture_turn SET command_event=? WHERE session=? AND turn=?",(eid,session,turn))
    elif kind=="patch_apply_end" or item.get("type")=="FileChange":
        src = item if item else data
        call = src.get("call_id") or src.get("id")
        changes = src.get("changes")
        if (not call or not isinstance(changes,dict) or not changes or src.get("success") is False
            or src.get("status") not in ("completed","success",None)):
            return cwd
        if db.execute("SELECT 1 FROM capture_call WHERE session=? AND call=?",(session,call)).fetchone():
            return cwd
        labels = {"add":"新增","update":"修改","delete":"删除"}
        desc = [labels.get(c.get("type"),"变更")+" "+Path(p).name for p,c in changes.items()]
        eid = add_event(db,session,turn,project,stamp,desc[0]+(f" 等 {len(desc)} 个文件" if len(desc)>1 else ""),
                        "待验证","、".join(desc))
        db.execute("INSERT INTO capture_call VALUES(?,?,?)",(session,call,eid))
        for path, change in changes.items():
            snapshot(db,eid,path,change)
    return cwd


def scan(db, root, live_only=False):
    import operations
    since = db.execute("SELECT since FROM capture_config").fetchone()[0]
    for path in root.glob("*/*/*/rollout-*.jsonl"):
        try:
            stat = path.stat()
            if stat.st_mtime<since:
                continue
            session = str(UUID(path.stem[-36:]))
            cursor_sql=("SELECT offset,cwd,turn FROM operation_cursor WHERE path=?" if live_only else
                        """SELECT c.offset,c.cwd,t.turn FROM capture_cursor c
                           LEFT JOIN primary_cursor_turn t USING(path) WHERE c.path=?""")
            prev=db.execute(cursor_sql,(str(path),)).fetchone()
            if prev and prev[0]==stat.st_size:
                continue
            with path.open("rb") as f, db:
                if prev and prev[0]<=stat.st_size:
                    pos,cwd,turn = prev
                    if turn is None:
                        last=db.execute("SELECT turn FROM capture_turn WHERE session=? AND ended IS NULL ORDER BY started DESC LIMIT 1",(session,)).fetchone()
                        turn=last[0] if last else ""
                else:
                    first = f.readline()
                    cwd = json.loads(first).get("payload",{}).get("cwd","") if first.endswith(b"\n") else ""
                    pos = first_offset(f,stat.st_size,since)
                    turn=""
                f.seek(pos)
                for _ in range(4000):
                    line = f.readline()
                    if not line.endswith(b"\n"):
                        break
                    pos = f.tell()
                    if b'"item_completed"' not in line and not any(token in line for token in (
                        b'"session_meta"', b'"turn_context"', b'"task_started"', b'"task_complete"',
                        b'"turn_aborted"', b'"patch_apply_end"', b'"function_call"', b'"custom_tool_call"',
                        b'"function_call_output"', b'"custom_tool_call_output"')):
                        continue
                    try:
                        event=json.loads(line)
                        data=event.get("payload",{})
                        kind=data.get("type")
                        if kind=="task_started" or event.get("type")=="turn_context":
                            turn=data.get("turn_id") or turn
                        if not live_only or kind=="task_started" or event.get("type") in ("session_meta","turn_context"):
                            cwd = consume(db,session,cwd,event,since)
                        stamp=datetime.fromisoformat(event["timestamp"].replace("Z","+00:00")).timestamp()
                        if stamp>=since and operations.consume(db,session,turn,data,stamp):
                            exists=db.execute("SELECT 1 FROM events WHERE session=? AND feature=? LIMIT 1",(session,"auto-"+turn)).fetchone()
                            if not exists:
                                eid=add_event(db,session,turn,cwd or "工作区",stamp,"工作区操作","已记录","")
                                db.execute("UPDATE capture_turn SET command_event=? WHERE session=? AND turn=?",(eid,session,turn))
                        if kind in ("task_complete","turn_aborted") and data.get("turn_id")==turn:
                            turn=""
                    except (ValueError,KeyError,TypeError):
                        continue
                if live_only:
                    db.execute("INSERT OR REPLACE INTO operation_cursor VALUES(?,?,?,?)",(str(path),pos,cwd,turn))
                else:
                    db.execute("INSERT OR REPLACE INTO capture_cursor(path,offset,cwd) VALUES(?,?,?)",(str(path),pos,cwd))
                    db.execute("INSERT OR REPLACE INTO primary_cursor_turn VALUES(?,?)",(str(path),turn))
        except (OSError,ValueError):
            continue


def watch(connect, root, live_only=False):
    while True:
        try:
            with closing(connect()) as db:
                scan(db,root,live_only)
        except (OSError,sqlite3.Error):
            logging.exception("Leaf journal indexing failed")
        time.sleep(0.6)
