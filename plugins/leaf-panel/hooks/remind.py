"""Return one short authoring reminder for an opted-in chat."""
import json
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path


def main():
    event = json.load(sys.stdin)
    if event.get("hook_event_name") != "UserPromptSubmit" or not event.get("session_id"):
        return
    store = Path(os.getenv("LEAF_PANEL_DATA") or Path.home() / ".leaf-panel")
    uri = (store / "journal.db").resolve().as_uri() + "?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=0.2)) as db:
            enabled = db.execute("SELECT 1 FROM detailed_chat WHERE session=?",
                                 (event["session_id"],)).fetchone()
            card = None
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_persona'").fetchone():
                card = db.execute("SELECT role,manner FROM chat_persona WHERE session=? AND enabled=1",
                                  (event["session_id"],)).fetchone()
    except sqlite3.Error:
        return
    reminders = []
    if card:
        preferences = {k:v for k,v in zip(("角色","相处"),card) if v}
        if preferences:
            reminders.append("用户为当前聊天填写的角色与表达偏好：" + json.dumps(preferences,ensure_ascii=False))
    if enabled:
        reminders.append("叶笺讲解已为本聊天开启。工作时用当前角色的语气写操作目的，给有独立用意的改动留下行旁批注，交付前查漏并回读。闲聊照常。")
    if reminders:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": "\n".join(reminders)
        }}))


if __name__ == "__main__":
    main()
