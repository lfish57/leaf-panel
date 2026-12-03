"""Attach short explanations to the immutable lines of a recorded unified diff."""
import re


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS shared_annotation(
        change_id INTEGER PRIMARY KEY, anchor INTEGER NOT NULL, note TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS code_annotation(
        change_id INTEGER, side TEXT, first INTEGER, last INTEGER, note TEXT,
        PRIMARY KEY(change_id,side,first,last))""")


def install_chat_gates(db):
    # An older collector can still be running against the same journal.
    db.executescript("""
        CREATE TRIGGER IF NOT EXISTS leaf_quiet_operation AFTER INSERT ON operation
        WHEN NOT EXISTS(SELECT 1 FROM detailed_chat WHERE session=NEW.session)
        BEGIN
            UPDATE operation SET purpose='', source='' WHERE id=NEW.id;
        END;
        CREATE TRIGGER IF NOT EXISTS leaf_quiet_detail BEFORE INSERT ON operation_detail
        WHEN NOT EXISTS(SELECT 1 FROM operation o JOIN detailed_chat d ON o.session=d.session
                        WHERE o.id=NEW.operation_id)
        BEGIN SELECT RAISE(IGNORE); END;
        CREATE TRIGGER IF NOT EXISTS leaf_quiet_annotation BEFORE INSERT ON code_annotation
        WHEN NOT EXISTS(SELECT 1 FROM code_change c JOIN events e ON e.id=c.event
                        JOIN detailed_chat d ON d.session=e.session WHERE c.id=NEW.change_id)
        BEGIN SELECT RAISE(ABORT,'当前聊天已关闭叶笺讲解'); END;
    """)


def lines(patch):
    old = new = None
    for index, raw in enumerate(patch.split("\n")):
        header = re.match(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@", raw)
        if header:
            old, new = map(int, header.groups())
        elif old is not None and raw.startswith((" ", "+", "-")):
            sign = raw[0]
            if sign != " ":
                yield index, "old" if sign == "-" else "new", old if sign == "-" else new, raw[1:]
            old += sign != "+"
            new += sign != "-"


def save(db, change_id, side, first, last, note):
    from capture import SECRET
    note = note.strip()
    if first < 1 or last < first or not note or len(note) > 180 or SECRET.search(note):
        raise ValueError("请提供有效行号，以及 180 字以内且不含凭据的中文说明。")
    patch = db.execute("SELECT patch FROM code_change WHERE id=?", (change_id,)).fetchone()
    if not patch:
        raise ValueError("这条补丁不存在。")
    ids = [i for i, s, n, _ in lines(patch[0]) if s == side and first <= n <= last]
    if len(ids) != last-first+1 or ids[-1]-ids[0]+1 != len(ids):
        raise ValueError("行号须落在同一段连续的新增或删除代码中。")
    overlap = db.execute("""SELECT 1 FROM code_annotation WHERE change_id=? AND side=?
        AND first<=? AND last>=? AND (first!=? OR last!=?)""",
        (change_id, side, last, first, first, last)).fetchone()
    if overlap:
        raise ValueError("这段行号和已有说明重叠。")
    db.execute("INSERT OR REPLACE INTO code_annotation(change_id,side,first,last,note) VALUES(?,?,?,?,?)",
               (change_id, side, first, last, note))


def save_shared(db, changes, note, session):
    from capture import SECRET
    ids = sorted(set(changes))
    note = note.strip()
    if len(ids)<2 or not note or len(note)>180 or SECRET.search(note):
        raise ValueError("请选择至少两份补丁，并写一条 180 字以内且不含凭据的说明。")
    params = ",".join("?" for _ in ids)
    rows = db.execute(f"""SELECT c.id,e.feature FROM code_change c JOIN events e ON e.id=c.event
        JOIN detailed_chat d ON d.session=e.session WHERE e.session=? AND c.id IN ({params})""",
        (session,*ids)).fetchall()
    if len(rows)!=len(ids) or len({r[1] for r in rows})!=1:
        raise ValueError("请选择本聊天同一轮的补丁，并开启讲解。")
    existing = db.execute(f"""SELECT change_id FROM shared_annotation WHERE anchor IN
        (SELECT anchor FROM shared_annotation WHERE change_id IN ({params}))""",ids).fetchall()
    if existing and {r[0] for r in existing}!=set(ids):
        raise ValueError("部分补丁已有共用注释，请按原范围更新。")
    db.executemany("INSERT OR REPLACE INTO shared_annotation VALUES(?,?,?)",
                   [(i,ids[0],note) for i in ids])


def describe(body, path):
    """Describe operations with visible evidence. Leave ambiguous changes uncoloured."""
    s = body.strip()
    # Only standalone comments can supply a description for the statement below.
    if s.startswith(("//", "# ", "/*", "<!--")):
        return ""
    if s.startswith(("import ", "from ", "using ")):
        return ""
    match = re.search(r"""\bfetch\(\s*['"](/[^'"]*)['"]""", s)
    if match:
        route = match[1]
        if path.replace("\\", "/").endswith("/leaf-panel/web/panel.js"):
            topic = {"/api/code/":"这次改动的代码和旁边的中文说明", "/api/viewport":"你在聊天里正看到的位置"}.get(route)
            if topic:
                return f"面板在这里读取{topic}。"
        return f"这一步会联系「{route}」。"
    match = re.search(r"""\b(?:localStorage|sessionStorage)\.(getItem|setItem|removeItem)\(\s*['"]([^'"]+)['"]""", s)
    if match:
        key = {"leaf-follow-scroll":"是否跟随聊天滚动", "leaf-chart":"流程图的显示方式", "leaf-reader:":"这次聊天读到的位置"}.get(match[2], f"「{match[2]}」")
        return {"getItem": f"看看浏览器之前为{key}记下了什么。", "setItem": f"让浏览器记住{key}，下次可以接着用。", "removeItem": f"清掉浏览器为{key}保存的记录。"}[match[1]]
    match = re.search(r"""\baddEventListener\(\s*['"]([\w-]+)['"]""", s)
    if match:
        event = {"click":"点击", "resize":"窗口大小变化", "wheel":"滚轮滚动",
                 "keydown":"按键按下", "pointermove":"指针移动", "change":"选项变化"}.get(match[1], match[1])
        return f"等到{event}时，再执行这里安排的步骤。"
    match = re.search(r"""\b(?:db|conn|cursor)\.execute\(\s*['"]+(SELECT|INSERT(?: OR \w+)? INTO|UPDATE|DELETE FROM)\s+(.*)""", s, re.I)
    if match:
        op, rest = match[1].upper(), match[2]
        table = re.search(r"\bFROM\s+(\w+)", rest, re.I) if op == "SELECT" else re.match(r"(\w+)", rest)
        if table:
            name = {"code_annotation":"代码旁的说明", "code_change":"文件的改动记录", "events":"工作记录"}.get(table[1], f"「{table[1]}」里的记录")
            if op == "SELECT":
                return f"这里会查阅已经保存的{name}。"
            if op.startswith("INSERT"):
                return f"把这次的内容记进{name}。"
            return f"{'更新' if op == 'UPDATE' else '删去'}{name}中符合条件的内容。"
    if path.lower().endswith(".css"):
        if "grid-template-columns:" in s:
            return "页面并排显示几列、每列能放多少内容，由这里决定。"
        if "backdrop-filter:" in s:
            return "透过面板看背景时，会看到这里设置的滤镜效果。"
    if re.match(r"^[\w.]+\.scrollTop\s*[+=]", s):
        return "页面会滚到这里指定的高度。"
    if re.search(r"\bhashlib\.sha256\(", s):
        return "根据内容算出一个标记，以后可以用它核对两份内容是否相同。"
    if re.match(r"^if\s+not\s+.*\.endswith\(b?[\"']\\n[\"']\)", s):
        return "检查这一行是否已写到换行符。"
    if re.search(r"\bjson\.loads\(", s):
        return "把这段 JSON 文字展开，程序接下来就能逐项读取里面的内容。"
    return ""


def for_patch(db, change_id, patch, path, *, authored_only=False):
    exact = {}
    for side, first, last, text in db.execute(
        "SELECT side,first,last,note FROM code_annotation WHERE change_id=?", (change_id,)
    ):
        for n in range(first, last+1):
            exact[side, n] = (first, last, text)
    spans = []
    previous = None
    comment = None
    for i, side, n, body in lines(patch):
        authored = exact.get((side, n))
        hint = re.fullmatch(r"\s*(?://|#\s|/\*|<!--)\s*(.{2,140}?)(?:\s*\*/|\s*-->)?\s*", body)
        if authored:
            text = authored[2]
            identity = (side, authored)
        elif authored_only:
            continue
        elif hint and re.search(r"[\u4e00-\u9fff]", hint[1]):
            comment = (i, side, hint[1])
            continue
        else:
            text = comment[2] if comment and comment[:2] == (i-1, side) and body.strip() else describe(body, path)
            if text and side == "old":
                text = "旧版的做法是：" + text
            identity = (side, text)
        comment = None
        if not text:
            continue
        if spans and previous == identity and spans[-1]["end"] == i-1:
            spans[-1]["end"] = i
        else:
            spans.append(dict(start=i, end=i, text=text))
        previous = identity
    return spans
