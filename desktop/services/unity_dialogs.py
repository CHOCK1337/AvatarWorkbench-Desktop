"""Defer one known, optional update reminder, only in the bound Unity process."""
import ctypes
import os
from pathlib import Path
import re


def _known_update(title, fields):
    body = fields.get(("Edit", 1019), "")
    return (title == "Update Available"
            and fields.get(("Button", 1)) == "&Open download page"
            and fields.get(("Button", 2)) == "&Later"
            and set(fields) == {("Edit",1019), ("Button",1), ("Button",2)}
            and re.fullmatch(r"A new version of MochiFitter is available\. Current version: \d+[a-z]? "
                             r"Latest version: \d+[a-z]? Please download the latest version from the page below\. "
                             r"https://yamirin\.booth\.pm/", " ".join(body.split())) is not None)


def defer_update(project, link):
    if os.name != "nt" or not link or Path(link["project"]).resolve() != Path(project).resolve():
        return False
    from ctypes import wintypes as w
    from .mochi_bridge import request
    u = ctypes.WinDLL("user32", use_last_error=True)
    callback = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    def owner(hwnd):
        pid = w.DWORD()
        u.GetWindowThreadProcessId(w.HWND(hwnd),ctypes.byref(pid))
        return pid.value
    def classname(hwnd):
        text = ctypes.create_unicode_buffer(96)
        u.GetClassNameW(w.HWND(hwnd),text,len(text))
        return text.value
    def label(hwnd):
        text = ctypes.create_unicode_buffer(1024)
        if not u.SendMessageTimeoutW(w.HWND(hwnd),13,len(text),text,2,300,None):
            return ""
        return text.value
    matches = []
    @callback
    def inspect(hwnd, _):
        if (owner(hwnd) != link["pid"] or classname(hwnd) != "#32770" or
                not u.IsWindowVisible(w.HWND(hwnd)) or label(hwnd) != "Update Available"):
            return True
        fields, later = {}, []
        @callback
        def read(child, _):
            kind = classname(child)
            if kind == "Static" and not label(child):
                return True
            key = (kind, u.GetDlgCtrlID(w.HWND(child)))
            if key in fields:
                fields.clear()
                return False
            fields[key] = label(child)
            if key == ("Button",2):
                later.append(child)
            return True
        u.EnumChildWindows(w.HWND(hwnd),read,0)
        if len(later)==1 and _known_update(label(hwnd),fields):
            matches.append((hwnd,later[0]))
        return True
    u.EnumWindows(inspect,0)
    if len(matches)!=1:
        return False
    hwnd, button = matches[0]
    active=request(link["port"])
    if (active.get("server")!="UnityMCP" or active.get("pid")!=link["pid"]
            or active.get("instanceId")!=link["instance"] or Path(active["projectPath"]).resolve()!=Path(project).resolve()
            or owner(hwnd)!=link["pid"] or owner(button)!=link["pid"]
            or not u.IsChild(w.HWND(hwnd),w.HWND(button)) or label(button)!="&Later"):
        return False
    # BM_CLICK only on the exact Later control. Never default, Enter, OK or a permission prompt.
    return bool(u.SendMessageTimeoutW(w.HWND(button),0x00F5,0,0,2,1200,None))
