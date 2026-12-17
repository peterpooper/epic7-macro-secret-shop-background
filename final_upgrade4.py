"""
Epic Seven Secret Shop Macro (background mode)

Refreshes the Secret Shop in Epic Seven running on Google Play Games for PC and
buys Mystic Medals and Covenant Bookmarks (Friendship Points optional).

  - Never touches your real mouse: the game window is captured with PrintWindow and
    clicks / wheel scrolls are posted straight to the game window (cursor stays put).
    You can keep using your PC, and the game window may be covered by other windows.
  - Do NOT minimize the game window: Windows doesn't render minimized windows, so
    there is nothing to capture. The macro waits until the window is restored.
  - Works at any window size: captures are scaled to REF_CLIENT_SIZE before matching
    and only click coordinates are mapped back. The scale is auto-calibrated.
"""
import ctypes
import ctypes.wintypes as wt
import os
import time
import threading
import tkinter as tk
from tkinter import messagebox

import cv2
import keyboard
import numpy as np
from PIL import Image, ImageTk

# ──────────────────────────────────────────────
# Settings — tune speed / reliability here
# ──────────────────────────────────────────────
IMAGE_DIR    = os.path.dirname(os.path.abspath(__file__))
PAUSE_HOTKEY = "F9"

# The game window title must start with one of these (Korean / English client)
GAME_WINDOW_PREFIXES = ("에픽세븐", "Epic Seven", "Epic 7", "EPIC SEVEN")
GAME_INPUT_CLASS     = "CROSVM_1"   # child window that renders the game and takes input

# Game view size the template images were captured at. Other sizes are scaled to this.
REF_CLIENT_SIZE = (1808, 1017)
SCALE_ANCHORS   = ["refresh.png", "test.png"]   # always-visible buttons used for scale calibration

# Waiting after refresh / scroll: instead of a fixed delay, wait until the list
# has changed and stopped moving (values below were measured in-game)
#  - refresh: the old list flashes back at ~0.35-0.7 s, the new list settles at ~1.45-1.65 s
#  - drag: the list keeps sliding ~0.6-0.8 s after release (wheel has no inertia)
REFRESH_MIN_WAIT = 1.2      # never continue before this (new list still animating)
REFRESH_MAX_WAIT = 6.0      # give up waiting after this even if loading is slow
WHEEL_NOTCHES    = 8        # wheel notches to scroll the list down (6 reach the bottom)
WHEEL_MIN_WAIT   = 0.25     # wheel scroll stops in ~0.4 s
WHEEL_MAX_WAIT   = 1.0      # if the list doesn't move by then, fall back to dragging
DRAG_MIN_WAIT    = 0.4
DRAG_MAX_WAIT    = 1.5
# CPU usage
POLL_INTERVAL   = 0.08      # check interval while waiting for a button / popup
SETTLE_INTERVAL = 0.05      # check interval while waiting for the list to settle
ITEM_MATCH_SCALE = 0.5      # match item icons at half resolution (icons are large; same accuracy)
NEAR_MARGIN     = 60        # buttons: search only ± this around their last position
FULL_SCAN_EVERY = 5         # while waiting, do a full-screen search once every N checks
ITEM_ROI = (600, 0, 1060, 1017)    # item icon column (reference coords) — only this is searched
LIST_ROI = (600, 95, 1780, 1017)   # shop list area (excludes the animated NPC on the left)
LIST_CHANGED_DIFF  = 10.0   # list differs from the old one by more than this → new list (measured 26-32 vs 0.4-2.5)
LIST_STABLE_DIFF   = 1.6    # consecutive frames differ less than this → not moving (sparkles are 0-1.5)
LIST_STABLE_FRAMES = 2      # how many "not moving" checks in a row are required
PAY_TIMEOUT     = 1.5       # how long to wait for the purchase popup after clicking Buy
POPUP_SETTLE    = 0.15      # short wait for the popup animation before clicking
AFTER_PAY_WAIT  = 0.3       # extra wait after the purchase popup has closed
POPUP_CLOSE_TIMEOUT = 3.0   # max wait for the purchase popup to close
TOAST_WAIT      = 1.2       # wait for the "item acquired" toast at the top to fade (only after a purchase)
MAX_BUY_ATTEMPTS = 2        # retries per item if a purchase fails
CLICK_HOLD      = 0.05      # time between mouse down and up
DRAG_DISTANCE   = 400       # drag distance in px (fallback scrolling)
DRAG_DURATION   = 0.2

ITEM_CONFIDENCE = 0.85
BUTTON_GRAYSCALE = True     # set to False if buttons get misdetected
SKIP_BOUGHT_AFTER_DRAG = True  # assumes each item appears at most once per refresh

# (image, name, optional) — optional items are toggled with a checkbox in the GUI
ITEMS = [
    ("t1.png", "Mystic Medal",       False),
    ("t2.png", "Covenant Bookmark",  False),
    ("t0.png", "Friendship Points",  True),
]

# Optional items on/off — set by the GUI checkbox, read by the macro thread (can change while running)
optional_enabled = {name: False for name, _, optional in ITEMS if optional}


def should_buy(name):
    return optional_enabled.get(name, True)

# ──────────────────────────────────────────────
# 일시정지 — threading.Event
# ──────────────────────────────────────────────
_pause_event = threading.Event()
_pause_event.set()  # set = 실행 중


def is_paused() -> bool:
    return not _pause_event.is_set()


def set_paused(state: bool):
    _pause_event.clear() if state else _pause_event.set()


def toggle_pause():
    set_paused(not is_paused())


def wait_if_paused() -> float:
    """일시정지 중이면 풀릴 때까지 대기, 멈춰 있던 시간(초) 반환."""
    if not is_paused():
        return 0.0
    t0 = time.time()
    _pause_event.wait()
    return time.time() - t0


def psleep(seconds):
    """일시정지를 존중하는 sleep."""
    end = time.time() + seconds
    while True:
        end += wait_if_paused()
        remain = end - time.time()
        if remain <= 0:
            return
        time.sleep(min(remain, 0.05))


keyboard.add_hotkey(PAUSE_HOTKEY, toggle_pause)



# ──────────────────────────────────────────────
# 템플릿 캐시
# ──────────────────────────────────────────────
def img(file_name):
    return os.path.join(IMAGE_DIR, file_name)


_templates = {}


def tpl(file_name):
    if file_name not in _templates:
        _templates[file_name] = Image.open(img(file_name)).convert("RGB")
    return _templates[file_name]


# ──────────────────────────────────────────────
# 게임 창 — 백그라운드 캡처 / 입력 (Win32)
# ──────────────────────────────────────────────
user32 = ctypes.windll.user32
gdi32  = ctypes.windll.gdi32

# CPU 부담 줄이기: OpenCV 는 1코어만, 프로세스 우선순위는 '낮음'(게임/다른 프로그램이 우선)
cv2.setNumThreads(1)
try:
    ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x4000)  # BELOW_NORMAL
except Exception:
    pass
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    user32.SetProcessDPIAware()

_EnumProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
PW_RENDERFULLCONTENT = 2
WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0200, 0x0201, 0x0202
MK_LBUTTON = 0x0001


class _BIH(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG),
                ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD)]


def _title(h):
    n = user32.GetWindowTextLengthW(h)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(h, buf, n + 1)
    return buf.value


def _class(h):
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(h, buf, 256)
    return buf.value


_hwnd = None  # 입력/캡처 대상 (CROSVM_1)


def update_window():
    """게임 화면 창 핸들을 찾는다. 못 찾거나 최소화면 None."""
    global _hwnd
    _hwnd = None
    tops = []
    user32.EnumWindows(_EnumProc(
        lambda h, l: (_title(h).startswith(GAME_WINDOW_PREFIXES) and tops.append(h)) or True), 0)
    for top in tops:
        if user32.IsIconic(top):
            continue
        kids = []
        user32.EnumChildWindows(top, _EnumProc(lambda h, l: kids.append(h) or True), 0)
        for k in kids:
            if _class(k) == GAME_INPUT_CLASS:
                _hwnd = k
                return _hwnd
    return None


for _fn, _args, _res in [
        (user32.GetDC, [wt.HWND], wt.HDC),
        (user32.ReleaseDC, [wt.HWND, wt.HDC], ctypes.c_int),
        (user32.PrintWindow, [wt.HWND, wt.HDC, wt.UINT], wt.BOOL),
        (gdi32.CreateCompatibleDC, [wt.HDC], wt.HDC),
        (gdi32.CreateCompatibleBitmap, [wt.HDC, ctypes.c_int, ctypes.c_int], wt.HBITMAP),
        (gdi32.SelectObject, [wt.HDC, wt.HGDIOBJ], wt.HGDIOBJ),
        (gdi32.DeleteObject, [wt.HGDIOBJ], wt.BOOL),
        (gdi32.DeleteDC, [wt.HDC], wt.BOOL),
        (gdi32.GetDIBits, [wt.HDC, wt.HBITMAP, wt.UINT, wt.UINT, ctypes.c_void_p,
                           ctypes.c_void_p, wt.UINT], ctypes.c_int)]:
    _fn.argtypes, _fn.restype = _args, _res

# 캡처용 메모리 DC/비트맵/버퍼는 창 크기가 같으면 재사용 (매번 만들고 지우지 않음)
_cap = {"key": None, "mdc": None, "bmp": None, "old": None, "buf": None, "bi": None}


def _cap_setup(h, w, hg):
    if _cap["key"] == (h, w, hg):
        return
    if _cap["mdc"]:
        gdi32.SelectObject(_cap["mdc"], _cap["old"])
        gdi32.DeleteObject(_cap["bmp"])
        gdi32.DeleteDC(_cap["mdc"])
    hdc = user32.GetDC(h)
    mdc = gdi32.CreateCompatibleDC(hdc)
    bmp = gdi32.CreateCompatibleBitmap(hdc, w, hg)
    user32.ReleaseDC(h, hdc)
    old = gdi32.SelectObject(mdc, bmp)
    bi = _BIH()
    bi.biSize, bi.biWidth, bi.biHeight = ctypes.sizeof(_BIH), w, -hg
    bi.biPlanes, bi.biBitCount = 1, 32
    _cap.update(key=(h, w, hg), mdc=mdc, bmp=bmp, old=old, bi=bi,
                buf=np.empty((hg, w, 4), np.uint8))


def _capture_raw():
    """게임 화면을 실제 창 크기 그대로 캡처 (가려져 있어도 됨). RGB 배열, 실패 시 None."""
    h = _hwnd
    if not h or not user32.IsWindow(h):
        return None
    r = wt.RECT()
    user32.GetClientRect(h, ctypes.byref(r))
    w, hg = r.right, r.bottom
    if w <= 0 or hg <= 0:
        return None
    _cap_setup(h, w, hg)
    if not user32.PrintWindow(h, _cap["mdc"], PW_RENDERFULLCONTENT):
        return None
    buf = _cap["buf"]
    gdi32.GetDIBits(_cap["mdc"], _cap["bmp"], 0, hg, ctypes.c_void_p(buf.ctypes.data),
                    ctypes.byref(_cap["bi"]), 0)
    return cv2.cvtColor(buf, cv2.COLOR_BGRA2RGB)


# ──────────────────────────────────────────────
# 창 크기 대응 — 캡처를 "기준 크기"로 맞춰서 템플릿과 비교하고,
# 클릭할 때만 실제 창 좌표로 되돌린다. (_k = 기준 / 실제)
# ──────────────────────────────────────────────
_k = 1.0
_k_size = None        # _k 를 계산한 창 크기
_k_ok = False         # 기준 버튼으로 검증됐는지
_k_last_try = 0.0


def _resize(arr, k):
    if abs(k - 1.0) < 1e-3:
        return arr
    size = (max(1, round(arr.shape[1] * k)), max(1, round(arr.shape[0] * k)))
    return cv2.resize(arr, size, interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_LINEAR)


_gray_templates = {}


def _gray_tpl(name):
    if name not in _gray_templates:
        _gray_templates[name] = cv2.cvtColor(np.array(tpl(name)), cv2.COLOR_RGB2GRAY)
    return _gray_templates[name]


def _anchor_score(raw, k):
    g = cv2.cvtColor(_resize(raw, k), cv2.COLOR_RGB2GRAY)
    best = 0.0
    for name in SCALE_ANCHORS:
        t = _gray_tpl(name)
        if t.shape[0] > g.shape[0] or t.shape[1] > g.shape[1]:
            continue
        best = max(best, float(cv2.matchTemplate(g, t, cv2.TM_CCOEFF_NORMED).max()))
    return best


def _calibrate(raw):
    """창 크기에 맞는 배율 계산. 기준 버튼(즉시 갱신/구입)이 보이면 미세 보정까지."""
    h, w = raw.shape[:2]
    kw, kh = REF_CLIENT_SIZE[0] / w, REF_CLIENT_SIZE[1] / h
    base = min(kw, kh)
    for cand in dict.fromkeys([base, max(kw, kh)]):     # 레터박스(검은 여백) 대비 가로/세로 기준 둘 다
        if _anchor_score(raw, cand) >= 0.9:
            return cand, True
    best_score, best_k = 0.0, base
    for f in np.arange(0.80, 1.201, 0.02):
        s = _anchor_score(raw, base * f)
        if s > best_score:
            best_score, best_k = s, base * f
    if best_score >= 0.8:
        return best_k, True
    return base, False


def capture():
    """게임 화면 캡처 → 기준 크기로 맞춘 RGB 배열. 이후 좌표는 모두 기준 크기 기준."""
    global _k, _k_size, _k_ok, _k_last_try
    raw = _capture_raw()
    if raw is None:
        return None
    size = raw.shape[:2]
    if size != _k_size or (not _k_ok and time.time() - _k_last_try > 3.0):
        _k_last_try = time.time()
        _k, _k_ok = _calibrate(raw)
        _k_size = size
    return _resize(raw, _k)


def _lparam(x, y):
    """기준 좌표 → 실제 창 좌표로 바꿔서 lParam 생성."""
    x, y = x / _k, y / _k
    return ((int(round(y)) & 0xFFFF) << 16) | (int(round(x)) & 0xFFFF)


def ref_client_height():
    r = wt.RECT()
    user32.GetClientRect(_hwnd, ctypes.byref(r))
    return r.bottom * _k


def click(x, y):
    """게임 창 기준 좌표 (x, y) 클릭 — 실제 커서는 안 움직임."""
    h = _hwnd
    if not h:
        return
    lp = _lparam(x, y)
    user32.PostMessageW(h, WM_MOUSEMOVE, 0, lp)
    user32.PostMessageW(h, WM_LBUTTONDOWN, MK_LBUTTON, lp)
    time.sleep(CLICK_HOLD)
    user32.PostMessageW(h, WM_LBUTTONUP, 0, lp)


def drag(x, y, dy, duration=DRAG_DURATION, steps=12):
    h = _hwnd
    if not h:
        return
    user32.PostMessageW(h, WM_MOUSEMOVE, 0, _lparam(x, y))
    user32.PostMessageW(h, WM_LBUTTONDOWN, MK_LBUTTON, _lparam(x, y))
    for i in range(1, steps + 1):
        time.sleep(duration / steps)
        user32.PostMessageW(h, WM_MOUSEMOVE, MK_LBUTTON, _lparam(x, y + dy * i / steps))
    time.sleep(0.05)
    user32.PostMessageW(h, WM_LBUTTONUP, 0, _lparam(x, y + dy))


# ──────────────────────────────────────────────
# 탐색 / 클릭 (좌표는 모두 게임 창 기준)
# ──────────────────────────────────────────────
_tpl_arrays = {}


def _tpl_arr(file_name, grayscale, scale=1.0):
    key = (file_name, grayscale, scale)
    if key not in _tpl_arrays:
        a = np.asarray(tpl(file_name))
        a = cv2.cvtColor(a, cv2.COLOR_RGB2GRAY) if grayscale else np.ascontiguousarray(a)
        if scale != 1.0:
            a = cv2.resize(a, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        _tpl_arrays[key] = a
    return _tpl_arrays[key]


def _find(file_name, shot, confidence, grayscale=False, region=None, scale=1.0):
    """shot(RGB 배열)에서 템플릿 검색. region=(l, t, r, b) 이면 그 안에서만.
    scale<1 이면 줄여서 비교(빠름). 가장 잘 맞는 위치의 (x, y, w, h), 없으면 None."""
    if shot is None:
        return None
    arr = shot if isinstance(shot, np.ndarray) else np.asarray(shot)
    ox = oy = 0
    if region:
        l, t = max(0, int(region[0])), max(0, int(region[1]))
        r, b = min(arr.shape[1], int(region[2])), min(arr.shape[0], int(region[3]))
        arr, ox, oy = arr[t:b, l:r], l, t
    tp = _tpl_arr(file_name, grayscale, scale)
    arr = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY) if grayscale else np.ascontiguousarray(arr)
    if scale != 1.0:
        arr = cv2.resize(arr, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    if arr.shape[0] < tp.shape[0] or arr.shape[1] < tp.shape[1]:
        return None
    _, score, _, loc = cv2.minMaxLoc(cv2.matchTemplate(arr, tp, cv2.TM_CCOEFF_NORMED))
    if score < confidence:
        return None
    full = _tpl_arr(file_name, grayscale)
    return (round(loc[0] / scale) + ox, round(loc[1] / scale) + oy, full.shape[1], full.shape[0])


# 버튼은 위치가 거의 고정 → 마지막으로 찾은 위치 주변만 검색하고, 가끔만 전체 검색
_last_pos = {}


def _find_near(file_name, arr, confidence, grayscale, full):
    last = _last_pos.get(file_name)
    box = None
    if last:
        x, y, w, h = last
        m = NEAR_MARGIN
        box = _find(file_name, arr, confidence, grayscale, (x - m, y - m, x + w + m, y + h + m))
    if box is None and (full or not last):
        box = _find(file_name, arr, confidence, grayscale)
    if box:
        _last_pos[file_name] = box
    return box


def _locate(file_name, confidence, timeout, grayscale=False):
    """게임 창 안에서 이미지 탐색. 일시정지 시간은 timeout 에서 제외."""
    deadline = time.time() + timeout
    n = 0
    while True:
        deadline += wait_if_paused()
        shot = capture()
        box = None
        if shot is not None:
            full = n == 0 or n % FULL_SCAN_EVERY == 0      # 첫 시도와 가끔만 전체 검색
            box = _find_near(file_name, np.asarray(shot), confidence, grayscale, full)
        if box:
            return box
        if time.time() >= deadline:
            return None
        n += 1
        time.sleep(POLL_INTERVAL)


def click_button(file_name, confidence=0.85, timeout=5):
    box = _locate(file_name, confidence, timeout, grayscale=BUTTON_GRAYSCALE)
    if box is None:
        return False
    x, y, w, h = box
    click(x + w // 2, y + h // 2)
    return True


def find_items(file_names):
    """캡처 한 장에서 여러 아이템을 한꺼번에 찾는다. {파일명: (x, y, w, h)}"""
    wait_if_paused()
    shot = capture()
    if shot is None:
        return {}
    arr = np.asarray(shot)
    found = {}
    for name in file_names:
        box = _find(name, arr, ITEM_CONFIDENCE, region=ITEM_ROI,   # 아이콘 세로 줄만,
                    scale=ITEM_MATCH_SCALE)                         # 절반 해상도로
        if box:
            found[name] = box
    return found


def buy(item_box):
    """아이템 줄의 구입 버튼 → 결제창 구입 버튼. 결제까지 눌렀으면 True."""
    x, y, w, h = item_box
    click(x + w // 2 + 6 * w, y + h // 2 + h / 4)          # v2 와 같은 오프셋

    pay = _locate("target0_cancel.png", 0.8, PAY_TIMEOUT, grayscale=BUTTON_GRAYSCALE)
    if pay is None:
        return False
    psleep(POPUP_SETTLE)
    px, py, pw, ph = pay
    click(px + pw // 2 + 1.4 * pw, py + ph // 2)            # 취소 버튼 오른쪽 = 구입
    wait_popup_closed()
    psleep(AFTER_PAY_WAIT)
    return True


def wait_popup_closed(timeout=POPUP_CLOSE_TIMEOUT):
    """결제창(취소 버튼)이 화면에서 사라질 때까지 대기."""
    deadline = time.time() + timeout
    while True:
        deadline += wait_if_paused()
        shot = capture()
        if shot is not None and not _find_near("target0_cancel.png", np.asarray(shot), 0.8,
                                               BUTTON_GRAYSCALE, full=False):
            return True
        if time.time() >= deadline:
            return False
        time.sleep(POLL_INTERVAL)


def list_snapshot():
    """상점 목록 영역만 작게 흑백으로 (화면 변화 비교용). 실패 시 None."""
    shot = capture()
    if shot is None:
        return None
    l, t, r, b = LIST_ROI
    g = cv2.cvtColor(shot[t:b, l:r], cv2.COLOR_RGB2GRAY)
    return cv2.resize(g, None, fx=0.25, fy=0.25, interpolation=cv2.INTER_AREA).astype(np.float32)


def _diff(a, b):
    if a is None or b is None or a.shape != b.shape:
        return 999.0
    return float(np.abs(a - b).mean())


def wait_list_settled(before, min_wait, max_wait):
    """목록이 '이전과 달라지고' + '연속 프레임이 거의 같아질' 때까지 대기.
    갱신 직후 잠깐 보이는 이전 목록이나 로딩 중에는 넘어가지 않음."""
    t0 = time.time()
    psleep(max(0.0, min_wait - 0.15))      # 최소 대기 동안은 캡처 안 함 (CPU 절약)
    prev, stable = None, 0
    while True:
        t0 += wait_if_paused()
        cur = list_snapshot()
        elapsed = time.time() - t0
        if cur is not None:
            changed = before is None or _diff(cur, before) > LIST_CHANGED_DIFF
            stable = stable + 1 if _diff(cur, prev) < LIST_STABLE_DIFF else 0
            if elapsed >= min_wait and changed and stable >= LIST_STABLE_FRAMES:
                return True
            prev = cur
        if elapsed >= max_wait:
            return False
        time.sleep(SETTLE_INTERVAL)


WM_MOUSEWHEEL = 0x020A


def wheel_shop(notches=WHEEL_NOTCHES):
    """목록 위에서 마우스 휠 아래로 (관성 없이 바로 멈춤). 휠 메시지는 화면 좌표를 씀."""
    h = _hwnd
    box = _locate("test.png", 0.8, 2, grayscale=BUTTON_GRAYSCALE)
    if not h or box is None:
        return False
    x, y, w, hh = box
    r = wt.RECT()
    user32.GetWindowRect(h, ctypes.byref(r))
    sx, sy = int(r.left + (x + w // 2 - w) / _k), int(r.top + ref_client_height() / 2 / _k)
    lp = ((sy & 0xFFFF) << 16) | (sx & 0xFFFF)
    for _ in range(notches):
        user32.PostMessageW(h, WM_MOUSEWHEEL, ((-120) & 0xFFFF) << 16, lp)
        time.sleep(0.03)
    return True


def scroll_shop():
    """목록을 아래로 내리고 멈출 때까지 대기. 휠이 안 먹으면 드래그로 대체."""
    before = list_snapshot()
    if wheel_shop() and wait_list_settled(before, WHEEL_MIN_WAIT, WHEEL_MAX_WAIT):
        return True
    before = list_snapshot()
    return drag_shop() and wait_list_settled(before, DRAG_MIN_WAIT, DRAG_MAX_WAIT)


def drag_shop():
    """구입 버튼 왼쪽 열, 화면 세로 중앙에서 위로 드래그."""
    box = _locate("test.png", 0.8, 5, grayscale=BUTTON_GRAYSCALE)
    if box is None:
        return False
    x, y, w, h = box
    mid = ref_client_height() / 2
    drag(x + w // 2 - w, mid + DRAG_DISTANCE // 2, -DRAG_DISTANCE)
    return True


# ──────────────────────────────────────────────
# 매크로 로직
# ──────────────────────────────────────────────
def run_macro(max_iterations, on_progress, on_count, on_done):
    counts = {name: 0 for name, _, _ in ITEMS}

    def scan_and_buy(bought):
        """하나 살 때마다 화면을 다시 찍어서 남은 타겟을 다시 찾는다."""
        attempts = {}
        toast_checked = False
        while True:
            targets = [n for n, _, _ in ITEMS
                       if n not in bought and should_buy(n) and attempts.get(n, 0) < MAX_BUY_ATTEMPTS]
            if not targets:
                return
            found = find_items(targets)
            if not found:
                # 방금 샀으면 위쪽 획득 알림이 맨 윗줄을 가리고 있을 수 있음 → 사라진 뒤 한 번 더
                if bought and not toast_checked:
                    toast_checked = True
                    psleep(TOAST_WAIT)
                    continue
                return
            name, box = next(iter(found.items()))
            attempts[name] = attempts.get(name, 0) + 1
            if buy(box):
                counts[name] += 1
                bought.add(name)
                on_count(dict(counts))

    for i in range(max_iterations):
        wait_if_paused()
        while update_window() is None:          # 게임 창 없음/최소화 → 나타날 때까지 대기
            on_progress(i + 1, max_iterations, None)
            psleep(1.0)
        on_progress(i + 1, max_iterations, _hwnd)

        before = list_snapshot()
        if not click_button("refresh.png"):
            continue
        if not click_button("confirm.png"):
            continue

        wait_list_settled(before, REFRESH_MIN_WAIT, REFRESH_MAX_WAIT)

        bought = set()
        scan_and_buy(bought)
        scroll_shop()
        scan_and_buy(bought if SKIP_BOUGHT_AFTER_DRAG else set())

    on_done(dict(counts))


# ──────────────────────────────────────────────
# 완료 알림 — 작업표시줄 깜빡임
# ──────────────────────────────────────────────
class _FLASHWINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("hwnd", wt.HWND), ("dwFlags", wt.DWORD),
                ("uCount", wt.UINT), ("dwTimeout", wt.DWORD)]


def flash_window(root):
    """매크로 창이 다른 창에 가려져 있으면 작업표시줄에서 클릭할 때까지 깜빡임."""
    try:
        hwnd = user32.GetParent(root.winfo_id()) or root.winfo_id()
        fi = _FLASHWINFO(ctypes.sizeof(_FLASHWINFO), hwnd, 0x3 | 0xC, 0, 0)  # ALL | TIMERNOFG
        user32.FlashWindowEx(ctypes.byref(fi))
    except Exception:
        pass


# ──────────────────────────────────────────────
# GUI
# ──────────────────────────────────────────────
def build_gui():
    root = tk.Tk()
    root.title("Epic Seven Secret Shop Macro")
    root.geometry("800x800")
    root.resizable(False, False)

    btn_frame = tk.Frame(root)
    btn_frame.pack(pady=10)

    start_btn = tk.Button(btn_frame, text="Start", width=20, height=2,
                          bg="#4CAF50", fg="white", font=("Segoe UI", 12))
    start_btn.grid(row=0, column=0, padx=10)

    pause_btn = tk.Button(btn_frame, text="⏸ Pause", width=20, height=2,
                          bg="#FF9800", fg="white", font=("Segoe UI", 12),
                          state=tk.DISABLED)
    pause_btn.grid(row=0, column=1, padx=10)

    tk.Label(root, text=f"⌨️  Press {PAUSE_HOTKEY} to pause / resume",
             font=("Segoe UI", 10), fg="#888888").pack()

    progress_label = tk.Label(root, text="Refresh 0 / 0",
                              font=("Segoe UI", 14, "bold"), fg="#333333")
    progress_label.pack(pady=4)

    status_label = tk.Label(root, text="Idle", font=("Segoe UI", 11), fg="gray")
    status_label.pack()

    region_label = tk.Label(root, text="", font=("Segoe UI", 9), fg="#888888")
    region_label.pack()

    card_frame = tk.Frame(root, pady=10)
    card_frame.pack()

    def make_card(parent, label_text, image_file, col, optional=False):
        frame = tk.Frame(parent, bd=2, relief="groove", padx=15, pady=10, bg="white")
        frame.grid(row=0, column=col, padx=20)
        try:
            pil_img = Image.open(img(image_file)).resize((80, 80))
            tk_img = ImageTk.PhotoImage(pil_img)
            lbl = tk.Label(frame, image=tk_img, bg="white")
            lbl.image = tk_img
            lbl.pack()
        except Exception:
            tk.Label(frame, text="[no image]", bg="white", fg="gray").pack()
        tk.Label(frame, text=label_text, font=("Segoe UI", 10, "bold"), bg="white").pack()
        count_lbl = tk.Label(frame, text="0", font=("Segoe UI", 18, "bold"),
                             fg="#2196F3", bg="white")
        count_lbl.pack()

        if optional:
            var = tk.BooleanVar(value=optional_enabled[image_file])

            def on_toggle():
                optional_enabled[image_file] = var.get()

            cb = tk.Checkbutton(frame, text="Buy", variable=var, command=on_toggle,
                                font=("Segoe UI", 10), bg="white", activebackground="white")
            cb.var = var
            cb.pack()
        else:
            tk.Label(frame, text="Always buy", font=("Segoe UI", 9),
                     fg="#888888", bg="white").pack()
        return count_lbl

    count_labels = {name: make_card(card_frame, label, name, col, optional)
                    for col, (name, label, optional) in enumerate(ITEMS)}

    iter_frame = tk.Frame(root)
    iter_frame.pack(pady=8)
    tk.Label(iter_frame, text="Refreshes:", font=("Segoe UI", 11)).grid(row=0, column=0)
    iter_var = tk.StringVar(value="99")
    tk.Entry(iter_frame, textvariable=iter_var, width=6,
             font=("Segoe UI", 11)).grid(row=0, column=1, padx=5)

    # ── 매크로 스레드 → 메인 스레드로 넘겨서 UI 갱신 ──
    def on_progress(current, total, hwnd):
        def _do():
            progress_label.config(text=f"Refresh {current} / {total}")
            if is_paused():
                pass
            elif hwnd:
                status_label.config(text="Running… (feel free to use your mouse)", fg="green")
            else:
                status_label.config(text="Looking for the game window… (restore it if minimized)",
                                    fg="red")
            region_label.config(text="Game window connected · covering it is OK, minimizing is not" if hwnd
                                else "Game window not found")
        root.after(0, _do)

    def on_count(counts):
        def _do():
            for name, n in counts.items():
                count_labels[name].config(text=f"{n}")
        root.after(0, _do)

    def on_done(counts):
        def _do():
            for name, n in counts.items():
                count_labels[name].config(text=f"{n}")
            status_label.config(text="Done!", fg="blue")
            pause_btn.config(state=tk.DISABLED, text="⏸ Pause", bg="#FF9800")
            start_btn.config(state=tk.NORMAL)
            result = "\n".join(f"{label}: {counts[name]}" for name, label, _ in ITEMS)
            flash_window(root)
            messagebox.showinfo("Result", result)
        root.after(0, _do)

    def sync_pause_ui():
        if is_paused():
            pause_btn.config(text="▶ Resume", bg="#9C27B0")
            status_label.config(text=f"Paused (press {PAUSE_HOTKEY} to resume)", fg="orange")
        elif pause_btn["state"] != tk.DISABLED:
            pause_btn.config(text="⏸ Pause", bg="#FF9800")
        root.after(200, sync_pause_ui)

    root.after(200, sync_pause_ui)

    def on_start():
        set_paused(False)
        try:
            iterations = int(iter_var.get())
        except ValueError:
            messagebox.showerror("Error", "Please enter the number of refreshes as a number.")
            return
        start_btn.config(state=tk.DISABLED)
        pause_btn.config(state=tk.NORMAL)
        status_label.config(text="Starting…", fg="green")
        threading.Thread(
            target=run_macro,
            args=(iterations, on_progress, on_count, on_done),
            daemon=True,
        ).start()

    start_btn.config(command=on_start)
    pause_btn.config(command=toggle_pause)

    root.mainloop()


if __name__ == "__main__":
    build_gui()
