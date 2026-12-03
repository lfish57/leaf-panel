"""Resolve the visible Codex document using local chat metadata only."""
import json
import hashlib
import os
import re
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path
from uuid import UUID


def current(store):
    try:
        path = store / "visible.json"
        if time.time() - path.stat().st_mtime > 12:
            return {}
        data = json.loads(path.read_text("utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def matching_messages(path, wanted):
    """Look only for recent user-message records. Keep no message text on disk."""
    found = set()
    try:
        with Path(path).open("rb") as stream:
            size = stream.seek(0,2)
            stream.seek(max(0,size-8*1024*1024))
            if stream.tell():
                stream.readline()
            for line in stream:
                head = line[:640]
                if b'"UserMessage"' not in head and b'"user_message"' not in head and b'"role":"user"' not in head:
                    continue
                try:
                    p = json.loads(line)["payload"]
                except (ValueError,KeyError):
                    continue
                item = p.get("item") or p
                if item.get("type") not in ("UserMessage","user_message") and item.get("role")!="user":
                    continue
                texts = [c["text"] for c in item.get("content",[]) if isinstance(c,dict) and isinstance(c.get("text"),str)]
                if isinstance(item.get("message"),str):
                    texts.append(item["message"])
                for raw in texts:
                    clean = re.split(r"(?m)^## My request:\s*$",raw)[-1]
                    digest = hashlib.sha256("".join(clean.split()).encode()).hexdigest()
                    if digest in wanted:
                        found.add(digest)
    except OSError:
        pass
    return found


def chat_name(session):
    home = Path(os.getenv("CODEX_HOME") or Path.home()/".codex")
    for path in sorted(home.glob("state_*.sqlite"), reverse=True):
        try:
            with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=.3)) as db:
                cols = {r[1] for r in db.execute("pragma table_info(threads)")}
                expr = "COALESCE(NULLIF(name,''),title)" if "name" in cols else "title"
                row = db.execute(f"select {expr} from threads where id=?", (session,)).fetchone()
                if row and row[0]:
                    return row[0]
        except sqlite3.Error:
            continue
    return ""


def resolve(document, choice=""):
    title = str(document.get("title") or "").strip()
    result = dict(title=title, session="", candidates=[])
    home = Path(os.getenv("CODEX_HOME") or Path.home()/".codex")
    route = str(document.get("thread") or "")
    if route:
        try:
            result["session"] = str(UUID(route))
            return result
        except ValueError:
            pass
    if not title or title in {"ChatGPT", "Codex", "新聊天", "New chat", "New thread"}:
        return result
    matches = {}
    logs = {}
    for path in sorted(home.glob("state_*.sqlite"), reverse=True):
        try:
            with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=.3)) as db:
                cols = {r[1] for r in db.execute("pragma table_info(threads)")}
                expr = "COALESCE(NULLIF(name,''),title)" if "name" in cols else "title"
                archived = "archived" if "archived" in cols else "0"
                rollout = "rollout_path" if "rollout_path" in cols else "''"
                rows = list(db.execute(f"select id,cwd,{archived},{rollout} from threads where {expr}=?", (title,)))
                active = [r for r in rows if not r[2]]
                # A selected sidebar chat is a live chat. Explicit routes above also support archives.
                if document.get("inSidebar") and active:
                    rows = active
                matches = {r[0]:r[1] for r in rows}
                logs = {r[0]:r[3] for r in rows if r[3]}
            break
        except sqlite3.Error:
            continue
    if not matches:
        try:
            with (home/"session_index.jsonl").open(encoding="utf-8") as stream:
                indexed = {}
                for line in stream:
                    try:
                        record = json.loads(line)
                        indexed[record["id"]] = record["thread_name"]
                    except (KeyError, ValueError):
                        continue
                matches = {k:"" for k,v in indexed.items() if v == title}
        except OSError:
            pass
    result["candidates"] = [{"id":s,"project":Path(p).name} for s,p in matches.items()]
    if len(matches) == 1:
        result["session"] = next(iter(matches))
    elif len(matches)>1 and logs:
        marks = [s for s in document.get("marks",[]) if isinstance(s,str) and re.fullmatch("[0-9a-f]{64}",s)][:3]
        if marks:
            hits = {k:matching_messages(v,set(marks)) for k,v in logs.items()}
            pool = set(matches)
            for mark in marks:  # newest visible message first; older ones break ties
                ids = {k for k in pool if mark in hits.get(k,set())}
                if ids:
                    pool = ids
            if len(pool)==1:
                result["session"] = pool.pop()
    if not result["session"] and choice in matches:
        result["session"] = choice
    return result


if __name__=="__main__":
    doc = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
    print(resolve(doc)["session"])
