import ctypes
import csv
import io
import re
import subprocess
import time
from ctypes import wintypes
from typing import Any

import uiautomation as auto

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

DESKTOP_SWITCHDESKTOP = 0x0100
SW_MINIMIZE = 6
SW_RESTORE = 9

BALANCE_RE = re.compile(r"(\d{1,3}(?:,\d{3})*\.\d{2}|\d+\.\d{2})")
WORKBUDDY_DESKTOP_IMAGES = frozenset({"workbuddy.exe", "workbuddy-app.exe"})


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


def get_idle_seconds() -> float:
    """Return user input idle duration in seconds via Windows GetLastInputInfo."""
    info = LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(LASTINPUTINFO)
    if not user32.GetLastInputInfo(ctypes.byref(info)):
        return 0.0
    tick64 = int(kernel32.GetTickCount64())
    elapsed_ms = ((tick64 & 0xFFFFFFFF) - int(info.dwTime)) & 0xFFFFFFFF
    return round(elapsed_ms / 1000.0, 2)


def is_desktop_locked() -> bool:
    """Check whether the interactive desktop is currently locked or on a secure screen."""
    hdesk = user32.OpenInputDesktop(0, False, DESKTOP_SWITCHDESKTOP)
    if not hdesk:
        return True
    user32.CloseDesktop(hdesk)
    return False


def _get_workbuddy_pids() -> set[int]:
    """Return PIDs for running WorkBuddy desktop client processes."""
    try:
        res = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq WorkBuddy*", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            encoding="mbcs",
            errors="replace",
            timeout=5,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except Exception:
        return set()
    pids: set[int] = set()
    for row in csv.reader(io.StringIO(res.stdout or "")):
        if len(row) >= 2 and row[0].strip().lower() in WORKBUDDY_DESKTOP_IMAGES:
            try:
                pids.add(int(row[1]))
            except ValueError:
                pass
    return pids


def _extract_balance_from_texts(texts: list[str]) -> float | None:
    """Locate '积分余额' in collected UI texts and parse the nearby credit number."""
    for idx, txt in enumerate(texts):
        if "积分余额" not in txt:
            continue
        candidates = [txt] + texts[idx + 1 : idx + 4] + texts[max(0, idx - 2) : idx]
        for cand in candidates:
            m = BALANCE_RE.search(cand)
            if m:
                try:
                    return round(float(m.group(1).replace(",", "")), 2)
                except ValueError:
                    pass
    return None


def _collect_control_texts(root: Any, max_nodes: int = 1500, max_depth: int = 14) -> list[str]:
    """Breadth-first traversal collecting Name and ValuePattern text from UIA nodes."""
    texts: list[str] = []
    queue: list[tuple[Any, int]] = [(root, 0)]
    visited = 0
    while queue and visited < max_nodes:
        ctrl, depth = queue.pop(0)
        visited += 1
        try:
            name = (ctrl.Name or "").strip()
            if name:
                texts.append(name)
        except Exception:
            pass
        try:
            val_pat = ctrl.GetValuePattern()
            if val_pat:
                val = (val_pat.Value or "").strip()
                if val:
                    texts.append(val)
        except Exception:
            pass
        if depth >= max_depth:
            continue
        try:
            for child in ctrl.GetChildren():
                queue.append((child, depth + 1))
        except Exception:
            pass
    return texts


def _scan_window_balance(win: Any) -> float | None:
    texts = _collect_control_texts(win)
    return _extract_balance_from_texts(texts)


def _find_workbuddy_main_window(pids: set[int]) -> Any | None:
    root = auto.GetRootControl()
    best_visible = None
    best_area = 0
    best_minimized = None
    best_min_score = (-1, -1, -1)
    for ctrl in root.GetChildren():
        try:
            if ctrl.ProcessId not in pids:
                continue
            rect = ctrl.BoundingRectangle
            w = rect.right - rect.left
            h = rect.bottom - rect.top
            if w > 200 and h > 200 and (w * h) > best_area:
                best_area = w * h
                best_visible = ctrl
                continue
            hwnd = int(ctrl.NativeWindowHandle or 0)
            if hwnd and user32.IsIconic(hwnd):
                name = (ctrl.Name or "").strip()
                cls = ctrl.ClassName or ""
                score = (
                    1 if "workbuddy" in name.lower() else 0,
                    1 if cls == "Chrome_WidgetWin_1" else 0,
                    1 if name else 0,
                )
                if score > best_min_score:
                    best_min_score = score
                    best_minimized = ctrl
        except Exception:
            continue
    return best_visible if best_visible is not None else best_minimized


def _click_avatar_area(win: Any) -> None:
    """Click WorkBuddy's bottom-left avatar area to reveal the account credit popover."""
    win_rect = win.BoundingRectangle
    queue: list[tuple[Any, int]] = [(win, 0)]
    visited = 0
    target_pt: tuple[int, int] | None = None

    while queue and visited < 600:
        ctrl, depth = queue.pop(0)
        visited += 1
        try:
            rect = ctrl.BoundingRectangle
            w = rect.right - rect.left
            h = rect.bottom - rect.top
            if (
                20 < w < 260
                and 20 < h < 70
                and rect.left < win_rect.left + 260
                and rect.bottom > win_rect.bottom - 85
            ):
                target_pt = (int((rect.left + rect.right) / 2), int((rect.top + rect.bottom) / 2))
        except Exception:
            pass
        if depth < 10:
            try:
                for child in ctrl.GetChildren():
                    queue.append((child, depth + 1))
            except Exception:
                pass

    if target_pt is None:
        target_pt = (int(win_rect.left + 90), int(win_rect.bottom - 30))

    auto.Click(target_pt[0], target_pt[1])


def read_workbuddy_balance_from_ui(timeout: float = 8.0) -> dict[str, Any]:
    """Read '积分余额' from the WorkBuddy desktop client using Windows UIAutomation."""
    pids = _get_workbuddy_pids()
    if not pids:
        return {"ok": False, "reason": "WorkBuddy 未运行"}
    if is_desktop_locked():
        return {"ok": False, "reason": "桌面已锁屏，跳过桌面识别"}

    prev_hwnd = user32.GetForegroundWindow()
    win = None
    hwnd = 0
    was_minimized = False

    with auto.UIAutomationInitializerInThread():
        win = _find_workbuddy_main_window(pids)
        if not win:
            return {"ok": False, "reason": "未找到 WorkBuddy 主窗口（可能最小化到托盘）"}

        hwnd = int(win.NativeWindowHandle or 0)
        was_minimized = bool(hwnd and user32.IsIconic(hwnd))
        try:
            if was_minimized and hwnd:
                user32.ShowWindow(hwnd, SW_RESTORE)
                restore_deadline = time.time() + 1.5
                while time.time() < restore_deadline:
                    time.sleep(0.1)
                    try:
                        r = win.BoundingRectangle
                        if (r.right - r.left) > 200 and (r.bottom - r.top) > 200:
                            break
                    except Exception:
                        pass
            try:
                win.SetActive()
            except Exception:
                pass
            if hwnd:
                user32.SetForegroundWindow(hwnd)
            time.sleep(0.25)

            bal = _scan_window_balance(win)
            if bal is not None:
                return {"ok": True, "balance": bal, "source": "ui"}

            _click_avatar_area(win)
            deadline = time.time() + max(1.0, timeout)
            checks = 0
            while time.time() < deadline and checks < 6:
                time.sleep(0.35)
                checks += 1
                bal = _scan_window_balance(win)
                if bal is not None:
                    return {"ok": True, "balance": bal, "source": "ui"}

            return {
                "ok": False,
                "reason": "未从 WorkBuddy 界面识别到积分余额（可能未登录或界面已隐藏）",
            }
        finally:
            try:
                auto.SendKeys("{Esc}")
                time.sleep(0.1)
            except Exception:
                pass
            if was_minimized and hwnd:
                try:
                    user32.ShowWindow(hwnd, SW_MINIMIZE)
                except Exception:
                    pass
            if prev_hwnd and prev_hwnd != hwnd:
                try:
                    user32.SetForegroundWindow(prev_hwnd)
                except Exception:
                    pass
