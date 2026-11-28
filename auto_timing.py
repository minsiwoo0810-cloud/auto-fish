"""타이밍 게이지 자동 클릭 (화면 인식 방식, 게임 내부 주입 아님)
F6: 켜기/끄기   F7: 종료
설치: pip install mss numpy opencv-python-headless
"""
import ctypes
import time

import cv2
import mss
import numpy as np

user32 = ctypes.windll.user32
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    user32.SetProcessDPIAware()

# ---------------- 설정 ----------------
MONITOR = 1        # 모니터 번호 (1 = 주 모니터)
LEAD = 0.03        # 입력 지연 보정(초): 늦게 눌리면 올리고, 빨리 눌리면 내리기
MARGIN = 0.15      # 초록 구간 양끝 여유 비율 (클수록 정중앙만 노림)
COOLDOWN = 1.2     # 클릭 후 대기(초)
ZONE_TIMEOUT = 8   # 구간을 잡은 뒤 이 시간 지나면 다시 탐색(초)
# --------------------------------------


def pressed(vk):
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


def click():
    user32.mouse_event(0x0002, 0, 0, 0, 0)
    time.sleep(0.015)
    user32.mouse_event(0x0004, 0, 0, 0, 0)


def find_zone(bgr):
    """노란 테두리 + 초록 중앙 구간을 찾아 (초록 왼쪽 x, 초록 오른쪽 x, 중심 y) 반환"""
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
            return x + int(cols[0]), x + int(cols[-1]), y + h // 2
        if fill > 0.6:  # 금색 구간: 가운데 부분을 목표로
            return int(x + w * 0.275), int(x + w * 0.725), y + h // 2
    return None


def main():
    with mss.mss() as sct:
        mon = sct.monitors[MONITOR]
        width = mon["width"]
        on = False
        f6_prev = False
        zone = None
        zone_time = last_seen = 0.0
        px = pt = None
        v = 0.0
        print("F6: 시작/정지, F7: 종료")

        while not pressed(0x76):
            f6 = pressed(0x75)
            if f6 and not f6_prev:
                on = not on
                zone = None
                print("ON" if on else "OFF")
            f6_prev = f6
            if not on:
                time.sleep(0.02)
                continue

            # 1) 구간 탐색
            if zone is None:
                frame = np.ascontiguousarray(np.asarray(sct.grab(mon))[:, :, :3])
                zone = find_zone(frame)
                if zone:
                    zone_time = last_seen = time.time()
                    px = pt = None
                    v = 0.0
                    print(f"구간 발견: {zone[0]}~{zone[1]} (y={zone[2]})")
                else:
                    time.sleep(0.03)
                continue

            # 2) 흰색 바 추적 (구간 높이의 얇은 가로띠만 캡처 → 매우 빠름)
            gl, gr, yc = zone
            band = np.asarray(sct.grab({
                "left": mon["left"], "top": mon["top"] + yc - 3,
                "width": width, "height": 7}))[:, :, :3]
            xs = np.flatnonzero((band.min(axis=2) > 235).sum(0) >= 5)
            now = time.perf_counter()

            if xs.size == 0:
                if time.time() - last_seen > 2.5 or time.time() - zone_time > ZONE_TIMEOUT:
                    zone = None
                continue
            last_seen = time.time()
            x = float(np.median(xs))

            if px is not None and now > pt:
                v_inst = (x - px) / (now - pt)
                v = 0.5 * v + 0.5 * v_inst
            px, pt = x, now

            # 3) 지연 보정 위치가 초록 구간 안이면 클릭
            pred = x + v * LEAD
            m = (gr - gl) * MARGIN
            if gl + m <= pred <= gr - m:
                click()
                print(f"클릭! bar={x:.0f}, 구간={gl}~{gr}")
                zone = None
                time.sleep(COOLDOWN)

            if time.time() - zone_time > ZONE_TIMEOUT:
                zone = None


if __name__ == "__main__":
    main()
