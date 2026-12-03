"""Queue a question in the chat that owns an immutable journal patch."""
import json
import os
import shutil
import sqlite3
import subprocess
from uuid import UUID
from pathlib import Path

import annotations
import model_reader
from viewport import diff_rows


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS line_question(
        request TEXT PRIMARY KEY, change_id INTEGER, line_index INTEGER,
        question TEXT, state TEXT NOT NULL)""")
    if "target" not in {r[1] for r in db.execute("PRAGMA table_info(line_question)")}:
        db.execute("ALTER TABLE line_question ADD COLUMN target TEXT NOT NULL DEFAULT ''")


def patch_context(row,index):
    lines=row["patch"].split("\n")
    if type(index) is not int or not 0<=index<len(lines):
        raise ValueError("这条代码行不在原补丁里。")
    # diffs may contain repeated line numbers on different sides of the edit.
    # Resolve the exact display index by replaying only its enclosing hunk.
    header=index
    while header>=0 and not lines[header].startswith("@@ "):
        header-=1
    if header<0 or index==header or lines[index][:1] not in (" ","+","-"):
        raise ValueError("请选择有行号的代码。")
    selected=None
    for selected in diff_rows("\n".join(lines[header:index+1])):
        pass
    if not selected:
        raise ValueError("这段补丁缺少可核对的行号。")
    number,_,code,sign=selected
    side_label={"-":"删除前","+":"新增后"," ":"上下文"}[sign]
    return {"文件":row["path"],"行":f"{side_label}第 {number} 行","选中代码":code[:1800],
            "附近的补丁":"\n".join(s[:400] for s in lines[max(header+1,index-2):index+3])}


def excerpt(code):
    if len(code)<=8000:
        return code
    return code[:5800]+"\n…（此处省略部分代码）…\n"+code[-2000:]


def annotation_context(db, change, row, target):
    start,end=target["start"],target["end"]
    if type(start) is not int or type(end) is not int:
        raise ValueError("找不到注释对应的代码范围。")
    if "model" in target:
        spans=model_reader.cached(db,change,target["model"],target["effort"]) or []
        source="模型解读"
    else:
        spans=annotations.for_patch(db,change,row["patch"],row["path"],authored_only=True)
        source="逐段批注"
    note=next((s for s in spans if s==dict(start=start,end=end,text=target["text"])),None)
    if note is None:
        raise ValueError("这条注释已更新，请刷新叶笺后重新选择。")
    first=patch_context(row,start)["行"]
    last=patch_context(row,end)["行"]
    return {"文件":row["path"],"范围":first if start==end else first+" 至 "+last,
            "注释来源":source,"选中注释":note["text"],
            "对应补丁":excerpt("\n".join(row["patch"].split("\n")[start:end+1]))}


def prepare(db, change, index, question, locator, target=None):
    if change>0:
        row=db.execute("""SELECT c.patch,c.path,e.session,e.feature FROM code_change c
                          JOIN events e ON e.id=c.event WHERE c.id=?""",(change,)).fetchone()
    else:
        row=db.execute("""SELECT session,turn AS feature,tool,code,purpose,source,d.detail
                          FROM operation o LEFT JOIN operation_detail d ON d.operation_id=o.id
                          WHERE o.id=?""",(-change,)).fetchone()
    if not row or not row["session"]:
        raise ValueError("找不到这段改动所属的聊天。")
    session=str(UUID(row["session"]))
    turn=row["feature"].removeprefix("auto-")
    if target is not None and change>0 and target["kind"]=="annotation":
        context=annotation_context(db,change,row,target)
    elif target is not None and change>0 and target["kind"]=="shared":
        members=db.execute("""SELECT c.path,c.patch,s.note FROM shared_annotation s
            JOIN code_change c ON c.id=s.change_id JOIN events e ON e.id=c.event
            WHERE s.anchor=? AND e.session=? AND e.feature=? ORDER BY c.id""",
            (change,session,row["feature"])).fetchall()
        if not members or members[0]["note"]!=target["text"]:
            raise ValueError("共用注释已更新，请刷新后重新选择。")
        context={"选中注释":members[0]["note"],"涉及文件":list(dict.fromkeys(m["path"] for m in members)),
                 "对应补丁":excerpt("\n".join(m["path"]+"\n"+m["patch"] for m in members))}
    elif target is not None and change<0 and target["kind"] in ("purpose","detail"):
        note=row[target["kind"]]
        if row["source"] not in ("执行目的","复核补注") or not note or note!=target["text"]:
            raise ValueError("找不到所选的操作注释，请刷新后再试。")
        context={"操作":row["tool"],"选中注释":note,"对应代码":excerpt(row["code"])}
        context["注释来源"]=row["source"]
        if target["kind"]=="detail":
            context["当时的目的"]=row["purpose"]
    elif target is not None:
        raise ValueError("请选择这段改动对应的中文注释。")
    elif change>0:
        context=patch_context(row,index)
    else:
        lines=row["code"].split("\n")
        if type(index) is not int or not 0<=index<len(lines) or row["code"]=="这次操作包含敏感内容，已隐藏。":
            raise ValueError("这条操作没有可提问的代码行。")
        context={"操作":row["tool"],"行":index+1,"选中代码":lines[index][:1800],
                 "附近代码":"\n".join(s[:400] for s in lines[max(0,index-2):index+3])}
        if row["source"]=="执行目的":
            context["当时的目的"]=row["purpose"]
    try:
        task=locator.request_labels(db,session).get(turn,"")
    except OSError:
        task=""
    context.update(原任务轮次=turn,原任务=task)
    prompt=("我在叶笺里读到这段改动。请结合本聊天里当时的任务回答我的问题。\n"
            "下面是对应版本的引用资料：\n"+json.dumps(context,ensure_ascii=False)+"\n\n我的问题："+question)
    return session,prompt


def submit(db, change, body, locator):
    request=str(UUID(body["request"]))
    target=body.get("target")
    index=body["index"] if target is None else target.get("start",0)
    identity=json.dumps(target,ensure_ascii=False,sort_keys=True) if target is not None else ""
    question=body["question"]
    if not isinstance(question,str) or not 0<len(question.strip())<=1200:
        raise ValueError("问题请写在 1 到 1200 字之间。")
    question=question.strip()
    session,prompt=prepare(db,change,index,question,locator,target)
    exe=shutil.which("codex.exe") or shutil.which("codex")
    if not exe and os.name=="nt" and os.environ.get("LOCALAPPDATA"):
        installed=Path(os.environ["LOCALAPPDATA"])/"Programs/OpenAI/Codex/bin/codex.exe"
        exe=str(installed) if installed.is_file() else None
    if not exe:
        raise ValueError("找不到本机 Codex 命令行。")
    try:
        with db:
            db.execute("INSERT INTO line_question(request,change_id,line_index,question,state,target) VALUES(?,?,?,?,?,?)",
                       (request,change,index,question,"sending",identity))
    except sqlite3.IntegrityError:
        saved=db.execute("SELECT * FROM line_question WHERE request=?",(request,)).fetchone()
        if (saved["change_id"],saved["line_index"],saved["question"],saved["target"])!=(change,index,question,identity):
            raise ValueError("这次提问的内容已变化，请重新打开提问框。")
        return saved["state"]
    try:
        result=subprocess.run([exe,"queue","--thread",session,"--message",prompt],stdin=subprocess.DEVNULL,
                              capture_output=True,timeout=25,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    except subprocess.TimeoutExpired:
        with db:
            db.execute("UPDATE line_question SET state='uncertain' WHERE request=?",(request,))
        return "uncertain"
    except OSError:
        with db:
            db.execute("DELETE FROM line_question WHERE request=?",(request,))
        raise ValueError("本机 Codex 未能启动，请重试。")
    if result.returncode:
        with db:
            db.execute("DELETE FROM line_question WHERE request=?",(request,))
        raise ValueError("Codex 未确认入队，请检查原聊天是否可用后重试。")
    with db:
        db.execute("UPDATE line_question SET state='queued' WHERE request=?",(request,))
    return "queued"
