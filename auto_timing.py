"""AutoTiming - 타이밍 게이지 자동 클릭 (화면 인식 방식, 게임 내부 주입 아님)
설치: pip install mss numpy opencv-python-headless
빌드: pyinstaller --onefile --windowed --name auto_timing auto_timing.py
"""
import ctypes
import json
import os
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

import cv2
import mss
import numpy as np

user32 = ctypes.windll.user32
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass

# ---------------- 설정 저장 ----------------
APP_DIR = os.path.join(os.environ.get("APPDATA", "."), "AutoTiming")
CFG_PATH = os.path.join(APP_DIR, "config.json")
DEFAULTS = {
    "monitor": 1,          # 모니터 번호 (1 = 주 모니터)
    "lead_ms": 30,         # 입력 지연 보정(ms)
    "margin_pct": 15,      # 구간 양끝 여유(%)
    "cooldown": 1.2,       # 클릭 후 대기(초)
    "zone_timeout": 8,     # 구간 재탐색 시간(초)
    "toggle_key": "F6",    # 켜기/끄기 단축키
    "topmost": True,       # 창 항상 위
    "total_clicks": 0,     # 누적 클릭 수
}
VK = {f"F{i}": 0x6F + i for i in range(1, 13)}


def load_cfg():
    cfg = dict(DEFAULTS)
    try:
        with open(CFG_PATH, encoding="utf-8") as f:
            cfg.update(json.load(f))
    except Exception:
        pass
    if cfg["toggle_key"] not in VK:
        cfg["toggle_key"] = "F6"
    return cfg


def save_cfg(cfg):
    try:
        os.makedirs(APP_DIR, exist_ok=True)
        with open(CFG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


# ---------------- 화면 인식 ----------------
def click():
    user32.mouse_event(0x0002, 0, 0, 0, 0)
    time.sleep(0.015)
    user32.mouse_event(0x0004, 0, 0, 0, 0)


def find_zone(bgr):
    """(목표 왼쪽 x, 목표 오른쪽 x, 중심 y, 종류) 반환. 종류: green / gold"""
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    yel = cv2.inRange(hsv, (15, 50, 215), (35, 255, 255))
    grn = cv2.inRange(hsv, (45, 110, 205), (70, 200, 255))
    yel = cv2.morphologyEx(yel, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    grn = cv2.morphologyEx(grn, cv2.MORPH_OPEN, np.ones((7, 7), np.uint8))
    zone = cv2.morphologyEx(cv2.bitwise_or(yel, grn), cv2.MORPH_CLOSE,
                            np.ones((9, 9), np.uint8))
    n, _, stats, _ = cv2.connectedComponentsWithStats(zone)
    for x, y, w, h, _a in stats[1:]:
        if w < 40 or h < 15 or not 1.3 < w / h < 8:
            continue
        fill = (yel[y:y + h, x:x + w] > 0).sum() / (w * h)
        if fill < 0.1:
            continue
        cols = np.flatnonzero((grn[y:y + h, x:x + w] > 0).sum(0) > h * 0.3)
        if len(cols) >= w * 0.15:  # 초록 구간
            return x + int(cols[0]), x + int(cols[-1]), y + h // 2, "green"
        if fill > 0.6:  # 금색 구간: 가운데 부분을 목표로
            return int(x + w * 0.275), int(x + w * 0.725), y + h // 2, "gold"
    return None


class Engine(threading.Thread):
    def __init__(self, cfg):
        super().__init__(daemon=True)
        self.cfg = cfg
        self.on = False
        self.running = True
        self.state = "off"      # off / search / track
        self.session = 0
        self.last = "-"
        self.on_since = 0.0
        self.dirty = False

    def toggle(self):
        self.on = not self.on
        self.state = "search" if self.on else "off"
        if self.on:
            self.on_since = time.time()

    def run(self):
        with mss.mss() as sct:
            prev_key = False
            zone = None
            zone_time = last_seen = 0.0
            px = pt = None
            v = 0.0
            while self.running:
                try:
                    c = self.cfg
                    k = bool(user32.GetAsyncKeyState(VK[c["toggle_key"]]) & 0x8000)
                    if k and not prev_key:
                        self.toggle()
                    prev_key = k

                    if not self.on:
                        zone = None
                        self.state = "off"
                        time.sleep(0.02)
                        continue

                    mons = sct.monitors
                    mon = mons[min(max(int(c["monitor"]), 1), len(mons) - 1)]

                    # 1) 구간 탐색
                    if zone is None:
                        self.state = "search"
                        frame = np.ascontiguousarray(np.asarray(sct.grab(mon))[:, :, :3])
                        zone = find_zone(frame)
                        if zone:
                            zone_time = last_seen = time.time()
                            px = pt = None
                            v = 0.0
                        else:
                            time.sleep(0.03)
                        continue

                    # 2) 흰색 바 추적 (구간 높이의 얇은 가로띠만 캡처)
                    self.state = "track"
                    gl, gr, yc, kind = zone
                    band = np.asarray(sct.grab({
                        "left": mon["left"], "top": mon["top"] + yc - 3,
                        "width": mon["width"], "height": 7}))[:, :, :3]
                    xs = np.flatnonzero((band.min(axis=2) > 235).sum(0) >= 5)
                    now = time.perf_counter()

                    if xs.size == 0:
                        if time.time() - last_seen > 2.5:
                            zone = None
                        continue
                    last_seen = time.time()
                    x = float(np.median(xs))

                    if px is not None and now > pt:
                        v = 0.5 * v + 0.5 * (x - px) / (now - pt)
                    px, pt = x, now

                    # 3) 지연 보정 위치가 목표 구간 안이면 클릭
                    pred = x + v * c["lead_ms"] / 1000
                    m = (gr - gl) * c["margin_pct"] / 100
                    if gl + m <= pred <= gr - m:
                        click()
                        self.session += 1
                        c["total_clicks"] += 1
                        self.dirty = True
                        self.last = (f"바 {x:.0f} / 구간 {gl}~{gr} "
                                     f"({'초록' if kind == 'green' else '금색'})")
                        zone = None
                        time.sleep(c["cooldown"])
                        continue

                    if time.time() - zone_time > c["zone_timeout"]:
                        zone = None
                except Exception:
                    time.sleep(0.1)


# ---------------- UI ----------------
BG, CARD, CARD2 = "#14161c", "#1d2029", "#262a36"
TEXT, MUTED = "#e8eaf0", "#8a90a0"
ACCENT, GOLD, RED = "#6be05a", "#ffd54f", "#e5534b"
F = "Malgun Gothic"


class App:
    def __init__(self):
        self.cfg = load_cfg()
        self.engine = Engine(self.cfg)
        self.engine.start()
        self.dirty = False
        self.setters = {}

        r = self.root = tk.Tk()
        r.title("AutoTiming")
        r.configure(bg=BG)
        r.resizable(False, False)
        r.attributes("-topmost", bool(self.cfg["topmost"]))
        r.protocol("WM_DELETE_WINDOW", self.close)

        st = ttk.Style(r)
        st.theme_use("clam")
        st.configure("TScale", background=CARD, troughcolor=CARD2,
                     bordercolor=CARD, lightcolor=CARD, darkcolor=CARD)
        st.configure("TCombobox", fieldbackground=CARD2, background=CARD2,
                     foreground=TEXT, arrowcolor=TEXT, bordercolor=CARD2)
        st.configure("TSpinbox", fieldbackground=CARD2, background=CARD2,
                     foreground=TEXT, arrowcolor=TEXT, bordercolor=CARD2)

        pad = {"padx": 16}

        # 헤더
        head = tk.Frame(r, bg=BG)
        head.pack(fill="x", pady=(14, 8), **pad)
        tk.Label(head, text="AutoTiming", bg=BG, fg=TEXT,
                 font=(F, 16, "bold")).pack(side="left")
        self.pill = tk.Label(head, text="● 꺼짐", bg=BG, fg=MUTED, font=(F, 10, "bold"))
        self.pill.pack(side="right")

        # 시작/정지 버튼
        self.btn = tk.Button(r, text="", font=(F, 13, "bold"), fg="#10131a",
                             relief="flat", bd=0, pady=12, cursor="hand2",
                             command=self.engine.toggle)
        self.btn.pack(fill="x", pady=(0, 10), **pad)

        # 통계 카드
        stats = tk.Frame(r, bg=BG)
        stats.pack(fill="x", pady=(0, 10), **pad)
        stats.columnconfigure((0, 1), weight=1, uniform="a")
        self.lb_total = self.stat_card(stats, "누적 클릭", 0, ACCENT)
        self.lb_session = self.stat_card(stats, "이번 세션", 1, TEXT)

        info = tk.Frame(r, bg=CARD, padx=14, pady=10)
        info.pack(fill="x", pady=(0, 10), **pad)
        self.lb_uptime = tk.Label(info, text="가동 시간  00:00", bg=CARD, fg=MUTED,
                                  font=(F, 9), anchor="w")
        self.lb_uptime.pack(fill="x")
        self.lb_last = tk.Label(info, text="마지막  -", bg=CARD, fg=MUTED,
                                font=(F, 9), anchor="w")
        self.lb_last.pack(fill="x")

        # 설정 카드
        box = tk.Frame(r, bg=CARD, padx=14, pady=10)
        box.pack(fill="x", pady=(0, 10), **pad)
        tk.Label(box, text="설정 (자동 저장)", bg=CARD, fg=TEXT,
                 font=(F, 10, "bold")).pack(anchor="w", pady=(0, 4))
        self.slider(box, "지연 보정", "lead_ms", 0, 150, 1, " ms")
        self.slider(box, "구간 여유", "margin_pct", 0, 40, 1, " %")
        self.slider(box, "클릭 후 대기", "cooldown", 0.5, 3.0, 0.1, " 초", True)

        row = tk.Frame(box, bg=CARD)
        row.pack(fill="x", pady=(8, 0))
        tk.Label(row, text="모니터", bg=CARD, fg=MUTED, font=(F, 9)).pack(side="left")
        self.v_mon = tk.IntVar(value=int(self.cfg["monitor"]))
        ttk.Spinbox(row, from_=1, to=9, width=3, textvariable=self.v_mon,
                    command=self.on_monitor).pack(side="left", padx=(6, 16))
        tk.Label(row, text="단축키", bg=CARD, fg=MUTED, font=(F, 9)).pack(side="left")
        self.cb_key = ttk.Combobox(row, values=list(VK), width=4, state="readonly")
        self.cb_key.set(self.cfg["toggle_key"])
        self.cb_key.bind("<<ComboboxSelected>>", self.on_key)
        self.cb_key.pack(side="left", padx=6)

        self.v_top = tk.BooleanVar(value=bool(self.cfg["topmost"]))
        tk.Checkbutton(box, text="창 항상 위", variable=self.v_top, command=self.on_top,
                       bg=CARD, fg=TEXT, selectcolor=CARD2, activebackground=CARD,
                       activeforeground=TEXT, font=(F, 9)).pack(anchor="w", pady=(8, 0))

        # 하단 버튼
        foot = tk.Frame(r, bg=BG)
        foot.pack(fill="x", pady=(0, 6), **pad)
        for text, cmd in (("기본값으로", self.reset_defaults), ("누적 초기화", self.reset_total)):
            tk.Button(foot, text=text, command=cmd, bg=CARD2, fg=TEXT, relief="flat",
                      bd=0, font=(F, 9), pady=6, cursor="hand2",
                      activebackground=CARD, activeforeground=TEXT
                      ).pack(side="left", expand=True, fill="x", padx=(0, 6))

        tk.Label(r, text="게임 화면에서 단축키로 켜고 끄세요.\n클릭은 현재 마우스 위치에 들어가요.",
                 bg=BG, fg=MUTED, font=(F, 8)).pack(pady=(0, 12))

        self.tick()

    # ---- 위젯 도우미 ----
    def stat_card(self, parent, title, col, color):
        f = tk.Frame(parent, bg=CARD, padx=14, pady=10)
        f.grid(row=0, column=col, sticky="nsew", padx=(0, 8) if col == 0 else 0)
        tk.Label(f, text=title, bg=CARD, fg=MUTED, font=(F, 9)).pack(anchor="w")
        lb = tk.Label(f, text="0", bg=CARD, fg=color, font=(F, 24, "bold"))
        lb.pack(anchor="w")
        return lb

    def slider(self, parent, text, key, lo, hi, step, unit, is_float=False):
        row = tk.Frame(parent, bg=CARD)
        row.pack(fill="x", pady=3)
        top = tk.Frame(row, bg=CARD)
        top.pack(fill="x")
        tk.Label(top, text=text, bg=CARD, fg=MUTED, font=(F, 9)).pack(side="left")
        val = tk.Label(top, text="", bg=CARD, fg=ACCENT, font=(F, 9, "bold"))
        val.pack(side="right")

        def on(v):
            x = round(float(v) / step) * step
            x = round(x, 1) if is_float else int(round(x))
            self.cfg[key] = x
            val.config(text=f"{x}{unit}")
            self.dirty = True

        s = ttk.Scale(row, from_=lo, to=hi, command=on)
        s.set(self.cfg[key])
        s.pack(fill="x")
        on(self.cfg[key])
        self.dirty = False
        self.setters[key] = lambda v: (s.set(v), on(v))

    # ---- 이벤트 ----
    def on_monitor(self):
        try:
            self.cfg["monitor"] = int(self.v_mon.get())
            self.dirty = True
        except Exception:
            pass

    def on_key(self, _e=None):
        self.cfg["toggle_key"] = self.cb_key.get()
        self.dirty = True

    def on_top(self):
        self.cfg["topmost"] = bool(self.v_top.get())
        self.root.attributes("-topmost", self.cfg["topmost"])
        self.dirty = True

    def reset_defaults(self):
        for k in ("lead_ms", "margin_pct", "cooldown"):
            self.setters[k](DEFAULTS[k])
        self.v_mon.set(DEFAULTS["monitor"])
        self.cb_key.set(DEFAULTS["toggle_key"])
        self.v_top.set(DEFAULTS["topmost"])
        for k in ("monitor", "toggle_key", "topmost", "zone_timeout"):
            self.cfg[k] = DEFAULTS[k]
        self.root.attributes("-topmost", self.cfg["topmost"])
        self.dirty = True

    def reset_total(self):
        if messagebox.askyesno("누적 초기화", "누적 클릭 수를 0으로 되돌릴까요?"):
            self.cfg["total_clicks"] = 0
            self.dirty = True

    # ---- 주기 갱신 ----
    def tick(self):
        e = self.engine
        name, color = {"off": ("꺼짐", MUTED), "search": ("구간 탐색 중", GOLD),
                       "track": ("추적 중", ACCENT)}[e.state]
        self.pill.config(text=f"● {name}", fg=color)
        key = self.cfg["toggle_key"]
        if e.on:
            self.btn.config(text=f"정지   [{key}]", bg=RED, activebackground=RED)
        else:
            self.btn.config(text=f"시작   [{key}]", bg=ACCENT, activebackground=ACCENT)
        self.lb_total.config(text=f"{self.cfg['total_clicks']:,}")
        self.lb_session.config(text=f"{e.session:,}")
        up = int(time.time() - e.on_since) if e.on else 0
        self.lb_uptime.config(text=f"가동 시간  {up // 60:02d}:{up % 60:02d}")
        self.lb_last.config(text=f"마지막  {e.last}")
        if self.dirty or e.dirty:
            save_cfg(self.cfg)
            self.dirty = e.dirty = False
        self.root.after(100, self.tick)

    def close(self):
        self.engine.running = False
        save_cfg(self.cfg)
        self.root.destroy()

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    App().run()
