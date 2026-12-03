"""Capture public tool inputs and outcomes from the local Codex rollout."""
import json
import re
from pathlib import Path

from capture import PRIVATE_FILE, SECRET


def schema(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS operation(
            id INTEGER PRIMARY KEY, session TEXT, turn TEXT, call TEXT, tool TEXT,
            code TEXT, purpose TEXT, source TEXT, state TEXT, started REAL, process TEXT,
            UNIQUE(session,call));
        CREATE INDEX IF NOT EXISTS operation_turn ON operation(session,turn,id);
        CREATE TABLE IF NOT EXISTS operation_wait(session TEXT,call TEXT,process TEXT,PRIMARY KEY(session,call));
        CREATE TABLE IF NOT EXISTS operation_detail(operation_id INTEGER PRIMARY KEY, detail TEXT NOT NULL);
    """)


PURPOSE = re.compile(r"^\s*(?://|#)\s*(?:目的|用途)[：:]\s*(.+?)\s*$")
DETAIL = re.compile(r"^\s*(?://|#)\s*详解[：:]\s*(.+?)\s*$")
COMMAND = re.compile(r"""^\s*(?:text\(\s*)?await tools\.exec_command\(\s*\{\s*cmd\s*:\s*(?P<q>[`"'])(?P<body>(?:\\.|(?!(?P=q)).)*)(?P=q)\s*[,}].*?\)\s*\)?\s*;?\s*$""",re.S)
PATCH = re.compile(r"\*\*\* Begin Patch\r?\n.+?\*\*\* End Patch",re.S)
PRIVATE_ARG = re.compile(r"""(?:--?(?:password|token|api[-_]?key|secret)\s+[\S]+|\bBearer\s+[\w./+=-]{8,}|(?:api[_-]?key|password|access[_-]?token|client_secret)\s*[:=]\s*[^\s,;}]{5,})""",re.I)


def describe(name, raw):
    if not isinstance(raw,str):
        return None
    name=name.rsplit(".",1)[-1]
    purpose=""
    if name in ("exec_command","shell_command","shell"):
        args=json.loads(raw)
        code=args.get("cmd") or args.get("command")
        if isinstance(code,list):
            code=" ".join(code)
        tool="命令"
    elif name in ("apply_patch","exec"):
        code=raw
        tool="补丁" if name=="apply_patch" else "工具脚本"
    else:
        return None
    if not isinstance(code,str) or not code.strip():
        return None
    lines=code.splitlines()
    if lines and lines[0].startswith("// @exec:"):
        lines.pop(0)
    # Only an explicit, public purpose attached to this call is attributed to its author.
    detail=""
    if lines and (m:=PURPOSE.fullmatch(lines[0])):
        purpose=m[1][:500]
        lines.pop(0)
        if lines and (m:=DETAIL.fullmatch(lines[0])):
            detail=m[1][:750]
            lines.pop(0)
            if detail.rstrip("。！ ")==purpose.rstrip("。！ ") or SECRET.search(detail) or PRIVATE_ARG.search(detail):
                detail=""
    code="\n".join(lines).strip()
    match=COMMAND.match(code) if name=="exec" and code.count("tools.")==1 else None
    if match and "${" not in match["body"] and "\\" not in match["body"]:
        tool,code="命令",match["body"]
    elif name=="exec" and code.count("tools.")==1 and "tools.apply_patch(" in code:
        patch=PATCH.search(code)
        if patch and "${" not in patch[0]:
            tool,code="补丁",patch[0]
    first=code.strip().split(" ",1)[0].lower()
    fallback="执行左侧命令。" if tool=="命令" else "执行左侧脚本中的工具调用。"
    if tool=="补丁":
        files=re.findall(r"^\*\*\* (?:Update|Add|Delete) File: (.+)$",code,re.M)
        fallback="修改"+("、".join(Path(f).name for f in files[:3]) or "补丁中列出的文件")+"。"
    elif first in ("rg","select-string"):
        fallback="搜索匹配的代码，定位相关实现。"
    elif first in ("get-content","cat","type"):
        fallback="读取文件，查看当前实现。"
    source="执行目的" if purpose else "按操作推断"
    paths=re.findall(r"^\*\*\* (?:Update File|Add File|Delete File|Move to): (.+)$",code,re.M)
    if any(PRIVATE_FILE.search(p.strip()) for p in paths) or SECRET.search(code) or PRIVATE_ARG.search(code):
        code="这次操作包含敏感内容，已隐藏。"
    if SECRET.search(purpose) or PRIVATE_ARG.search(purpose):
        purpose="说明含敏感内容，已隐藏。"
    return tool,code[:48000]+("\n…（已截断）" if len(code)>48000 else ""),purpose or fallback,source,detail


def outcome(output):
    blocks=output if isinstance(output,list) else [output]
    status="已返回"
    for block in blocks:
        value=block.get("text","") if isinstance(block,dict) else block
        if not isinstance(value,str):
            continue
        if value.startswith(("Script failed","Error:","Failed to apply patch")):
            return "失败",None
        cell=re.match(r"Script running with cell ID (\S+)",value)
        if cell:
            return "执行中","cell:"+cell[1]
        if value.startswith("Script completed"):
            status="完成"
        try:
            obj=json.loads(value)
        except ValueError:
            match=re.search(r"^Process exited with code (\d+)",value,re.M)
            if match:
                return ("完成" if match[1]=="0" else "失败"),None
            continue
        if isinstance(obj,dict):
            if isinstance(obj.get("exit_code"),int):
                return ("完成" if obj["exit_code"]==0 else "失败"),None
            if obj.get("session_id"):
                return "执行中",str(obj["session_id"])
            if obj.get("isError"):
                return "失败",None
    return status,None


def consume(db,session,turn,data,stamp):
    kind=data.get("type")
    call=data.get("call_id")
    if kind in ("custom_tool_call","function_call") and call and turn:
        if data.get("name","").rsplit(".",1)[-1]=="wait":
            args=json.loads(data.get("arguments","{}"))
            db.execute("INSERT OR REPLACE INTO operation_wait VALUES(?,?,?)",(session,call,"cell:"+str(args.get("cell_id",""))))
            return False
        row=describe(data.get("name",""),data.get("input",data.get("arguments","")))
        if row:
            db.execute("""INSERT OR IGNORE INTO operation(session,turn,call,tool,code,purpose,source,state,started)
                          VALUES(?,?,?,?,?,?,?,'执行中',?)""",(session,turn,call,*row[:4],stamp))
            if row[4]:
                db.execute("""INSERT OR IGNORE INTO operation_detail SELECT id,? FROM operation
                              WHERE session=? AND call=?""",(row[4],session,call))
            return True
    elif kind in ("custom_tool_call_output","function_call_output") and call:
        state,process=outcome(data.get("output"))
        wait=db.execute("SELECT process FROM operation_wait WHERE session=? AND call=?",(session,call)).fetchone()
        if wait:
            db.execute("UPDATE operation SET state=?,process=? WHERE session=? AND process=? AND state='执行中'",
                       (state,process,session,wait[0]))
            db.execute("DELETE FROM operation_wait WHERE session=? AND call=?",(session,call))
        db.execute("UPDATE operation SET state=?,process=? WHERE session=? AND call=? AND state='执行中'",
                   (state,process,session,call))
    elif kind=="item_completed":
        item=data.get("item",{})
        if item.get("type")=="CommandExecution" and item.get("process_id") and item.get("exit_code") is not None:
            db.execute("UPDATE operation SET state=? WHERE session=? AND process=? AND state='执行中'",
                       ("完成" if item["exit_code"]==0 else "失败",session,str(item["process_id"])))
    elif kind in ("turn_aborted","task_complete") and turn:
        db.execute("UPDATE operation SET state=? WHERE session=? AND turn=? AND state='执行中' AND process IS NULL",
                   ("已中断" if kind=="turn_aborted" else "未记录结果",session,turn))
    return False
