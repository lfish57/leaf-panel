"""Map short, hashed accessibility cues to the current chat's recorded patches."""
import hashlib
import json
import re
import threading
from html import unescape
from collections import OrderedDict
from datetime import datetime
from pathlib import Path

from capture import SECRET, first_offset


def compact(text):
    return "".join(c.lower() for c in text if c.isalnum())


def token(text):
    return hashlib.sha256(text[:16].encode()).hexdigest() if len(text)>=16 else ""


def request_label(text):
    """Keep a short reader-facing title for a turn that actually changed code."""
    text = unescape(text).strip()
    if text.startswith(("<", "# Files mentioned", "```")) or SECRET.search(text):
        return ""
    for line in text.splitlines():
        label = re.sub(r"!?\[([^\]]*)\]\([^)]*\)|https?://\S+", r"\1", line).strip(" \t#>*`")
        if label:
            return label if len(label) <= 68 else label[:67] + "…"
    return ""


class Transcript:
    def __init__(self, path, since):
        self.path, self.since, self.offset = Path(path), since, None
        self.messages = []
        self.labels = {}

    def update(self):
        size = self.path.stat().st_size
        if size == self.offset:
            return
        with self.path.open("rb") as stream:
            if self.offset is None or size < self.offset:
                self.offset = first_offset(stream,size,self.since-120)
                self.messages.clear()
                self.labels.clear()
            stream.seek(self.offset)
            while stream.tell()<size:
                line=stream.readline()
                if not line.endswith(b"\n"):
                    break
                self.offset=stream.tell()
                if not any(t in line[:640] for t in (b'"AgentMessage"',b'"UserMessage"')):
                    continue
                try:
                    event=json.loads(line)
                    data=event["payload"]
                    item=data["item"]
                    turn=data["turn_id"]
                    if item["type"] not in ("UserMessage","AgentMessage"):
                        continue
                    text="\n".join(c["text"] for c in item["content"] if isinstance(c.get("text"),str))
                    text=text.rsplit("## My request:",1)[-1].strip()
                    phase=item.get("phase") or "user"
                    if item["type"] == "UserMessage" and turn not in self.labels:
                        label = request_label(text)
                        if label:
                            self.labels[turn] = label
                    if text and phase in ("user","commentary","final_answer"):
                        stamp=datetime.fromisoformat(event["timestamp"].replace("Z","+00:00")).timestamp()
                        # Paragraph starts and bold/link boundaries survive Chromium's text-node splitting.
                        snippets=re.split(r"\n|\*\*|`|\[|\]\([^)]*\)",text[:12000])
                        marks={m for s in snippets for m in [token(compact(s))] if m}
                        marks.add(token(compact(text)))
                        marks.discard("")
                        note=""
                        if phase!="user" and not SECRET.search(text) and "```" not in text[:240]:
                            note=re.sub(r"\[([^\]]+)\]\([^)]*\)",r"\1",text.split("\n")[0]).strip("#* `")[:220]
                        self.messages.append((turn,stamp,phase,marks,note))
                except (ValueError,KeyError,TypeError):
                    continue


def diff_rows(patch):
    old=new=None
    for row in patch.splitlines():
        h=re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@",row)
        if h:
            old,new=map(int,h.groups())
        elif old is not None and row[:1] in (" ","+","-"):
            yield (old if row[0]=="-" else new),"old" if row[0]=="-" else "new",row[1:],row[0]
            old += row[0]!="+"
            new += row[0]!="-"


class Locator:
    def __init__(self):
        self.lock=threading.Lock()
        self.transcripts=OrderedDict()
        self.last={}

    def transcript(self,db,session):
        rows=db.execute("SELECT turn,started FROM capture_turn WHERE session=?",(session,)).fetchall()
        if not rows:
            return None
        src=self.transcripts.get(session)
        if src is None:
            path=db.execute("SELECT path FROM capture_cursor WHERE path LIKE ? LIMIT 1",("%"+session+".jsonl",)).fetchone()
            if not path:
                return None
            src=Transcript(path[0],min(r[1] for r in rows))
            self.transcripts[session]=src
            if len(self.transcripts)>5:
                self.transcripts.popitem(last=False)
        self.transcripts.move_to_end(session)
        src.update()
        return src

    def locate(self,db,session,cues):
        if not session or not cues:
            return {}
        with self.lock:
            src=self.transcript(db,session)
            max_id=db.execute("SELECT MAX(id) FROM events WHERE session=?",(session,)).fetchone()[0]
            signature=(session,json.dumps(cues,sort_keys=True),max_id,len(src.messages) if src else 0)
            if signature in self.last:
                return self.last[signature]
            rows=list(db.execute("""SELECT c.id,c.path,e.feature,e.stamp,c.patch FROM code_change c
                JOIN events e ON e.id=c.event WHERE e.session=? ORDER BY e.stamp,c.id""",(session,)))
            result=self.match(rows,src.messages if src else [],cues)
            self.last={signature:result}
            return result

    def work_note(self,db,session,feature,stamp):
        with self.lock:
            src=self.transcript(db,session)
            if src is None:
                return ""
            for turn,when,phase,_,note in reversed(src.messages):
                if feature=="auto-"+turn and when<=stamp and phase=="commentary" and note:
                    return note
        return ""

    def request_labels(self, db, session):
        with self.lock:
            src = self.transcript(db, session)
            return dict(src.labels) if src else {}

    @staticmethod
    def match(rows,messages,cues):
        # Cues are ordered by distance from the centre of the visible transcript.
        spoken={}
        for i,c in enumerate(cues):
            hits=[m for m in messages if c.get("mark") in m[3]]
            if hits and len({m[0] for m in hits})==1:
                spoken[i]=hits[-1]
        for i,c in enumerate(cues):
            msg=spoken.get(i)
            nearby=msg or (spoken[min(spoken,key=lambda k:abs(i-k))] if spoken else None)
            ref=str(c.get("file","")).replace("\\","/").lower()
            pool=rows
            if ref:
                pool=[r for r in rows if ("/"+r[1].replace("\\","/").lower()).endswith("/"+ref.lstrip("/"))]
                if not pool:
                    continue
            if nearby and (msg or len(pool)>1):
                same=[r for r in pool if r[2]=="auto-"+nearby[0]]
                if same or msg:
                    pool=same
            if not pool:
                continue
            exact=[]
            mark=c.get("mark")
            line=c.get("line")
            for r in pool:
                for num,side,body,sign in diff_rows(r[4]):
                    if (ref and line and side=="new" and num==line) or (mark and not msg and token(compact(body))==mark):
                        exact.append((r,num,side))
            if len(exact)==1:
                r,num,side=exact[0]
                return dict(feature=r[2],code=r[0],line=num,side=side,mode="line",note=nearby[4] if nearby and r[2]=="auto-"+nearby[0] else "")
            if ref and len(pool)==1:
                r=pool[0]
                return dict(feature=r[2],code=r[0],mode="file",note="")
            if msg:
                # Give the wording its real temporal relationship to the edit.
                future=[r for r in pool if r[3]>=msg[1]]
                r=future[0] if future and msg[2]!="final_answer" else pool[-1]
                batch=[x for x in pool if x[3]==r[3]]
                result=dict(feature=r[2],mode="turn",note=msg[4])
                if len(batch)==1:
                    result.update(code=r[0],mode="change")
                    first=next(((n,s) for n,s,_,sign in diff_rows(r[4]) if sign in ("+","-")),None)
                    if first:
                        result.update(line=first[0],side=first[1])
                return result
        return {}
