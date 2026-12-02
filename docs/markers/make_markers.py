"""미션맵 ArUco 마커 A4 인쇄 PDF. DICT_4X4_50, ID 1~16 (server/map_config.py MARKERS).
크기 = 검은 테두리 바깥 한 변(mm). 칸 = 마커 + 사방 흰 여백. 칸을 빈틈없이 붙여 점선으로만 자르면 된다.
usage: uv run --no-project --with opencv-python --with reportlab --with pymupdf python make_markers.py [크기mm ...]
       (기본 30 → aruco_30mm_a4.pdf. 만든 뒤 화면으로 렌더링해 ID 1~16이 다 읽히는지 확인)
"""
import sys
from pathlib import Path

import cv2
import numpy as np
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

IDS = range(1, 17)
PW, PH = A4
EDGE = 8 * mm                            # 프린터가 못 찍는 가장자리
TOP = 22 * mm                            # 제목 영역
DICT = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
FONT = "HYGothic-Medium"                 # reportlab 내장 한글 글꼴 (OS 글꼴 파일 필요 없음)
pdfmetrics.registerFont(UnicodeCIDFont(FONT))


def margin(s):
    # 흰 여백: 검정 테이프와 마커 테두리가 붙지 않게 크기의 1/4, 최소 4mm. 바깥쪽 절반에 번호 글씨
    return max(4, round(s / 4))


def marker(c, x, y, s, i):
    """(x, y) = 마커 왼쪽 아래, s = 한 변(pt)."""
    b, m = cv2.aruco.generateImageMarker(DICT, i, 6), s / 6  # 6x6 칸, 0 = 검정
    c.setFillGray(0)
    path = c.beginPath()  # 한 경로로 채워야 칸 사이 이음선이 안 생김
    for r in range(6):
        for k in range(6):
            if b[r, k] == 0:
                path.rect(x + k * m, y + (5 - r) * m, m, m)
    c.drawPath(path, stroke=0, fill=1)


def cell(c, x, y, s_mm, i):
    """(x, y) = 칸 왼쪽 아래."""
    g = margin(s_mm) * mm
    s = s_mm * mm
    marker(c, x + g, y + g, s, i)
    fs = min(7, max(4.5, g / mm * 1.6))
    c.setFillGray(0.35)
    c.setFont(FONT, fs)
    # 아래 여백에 번호. 글씨가 바로 읽히는 쪽이 마커 윗변(지도 북쪽)
    c.drawCentredString(x + g + s / 2, y + g * 0.45 - fs * 0.35, f"{i}  ({s_mm}mm)")


def cut_grid(c, x0, y0, cols, rows, w):
    c.setStrokeGray(0.6)
    c.setLineWidth(0.25)
    c.setDash(2, 1.5)
    ext = 4 * mm
    for k in range(cols + 1):
        c.line(x0 + k * w, y0 - ext, x0 + k * w, y0 + rows * w + ext)
    for r in range(rows + 1):
        c.line(x0 - ext, y0 + r * w, x0 + cols * w + ext, y0 + r * w)
    c.setDash()


def ruler(c, x, y):
    c.setStrokeGray(0)
    c.setLineWidth(0.4)
    c.line(x, y, x + 50 * mm, y)
    for k in range(51):
        h = 2.5 if k % 10 == 0 else (1.6 if k % 5 == 0 else 0.9)
        c.line(x + k * mm, y, x + k * mm, y + h * mm)
    c.setFont(FONT, 6)
    c.setFillGray(0)
    c.drawString(x + 52 * mm, y, "50mm 자로 재서 맞으면 실제 크기")


def set_pages(c, s):
    g = margin(s)
    w = (s + 2 * g) * mm
    cols = int((PW - 2 * EDGE - 8 * mm) // w)
    rows = int((PH - EDGE - TOP - EDGE - 8 * mm) // w)
    ids = list(IDS)
    pages = [ids[k:k + cols * rows] for k in range(0, len(ids), cols * rows)]
    for p, chunk in enumerate(pages, 1):
        c.setFillGray(0)
        c.setFont(FONT, 12)
        c.drawString(EDGE, PH - EDGE - 10, f"ArUco {s}mm 세트 · DICT_4X4_50 · ID 1~16 ({p}/{len(pages)})")
        c.setFont(FONT, 7.5)
        c.drawString(EDGE, PH - EDGE - 22, f"인쇄: 실제 크기 100%, 페이지 맞춤 끔. 마커 {s}mm(검은 테두리 바깥) + 흰 여백 {g}mm = 칸 {s + 2 * g}mm.")
        c.drawString(EDGE, PH - EDGE - 32, "점선만 따라 자릅니다. 글씨가 바로 읽히는 쪽(윗변)을 지도 북쪽으로 붙입니다.")
        ruler(c, EDGE, EDGE)
        used_rows = -(-len(chunk) // cols)
        x0 = (PW - cols * w) / 2
        y0 = PH - TOP - 6 * mm - used_rows * w
        cut_grid(c, x0, y0, cols, used_rows, w)
        for n, i in enumerate(chunk):
            r, k = divmod(n, cols)
            cell(c, x0 + k * w, y0 + (used_rows - 1 - r) * w, s, i)
        c.showPage()


def check(path):
    """렌더링해서 ID 1~16이 모두 맞게 읽히는지 확인."""
    import pymupdf
    det = cv2.aruco.ArucoDetector(DICT, cv2.aruco.DetectorParameters())
    got = []
    for p in pymupdf.open(path):
        pix = p.get_pixmap(dpi=200, colorspace=pymupdf.csGRAY)
        img = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width)
        _, ids, _ = det.detectMarkers(img)
        got += [int(v) for v in ids.flatten()] if ids is not None else []
    assert sorted(got) == list(IDS), got
    print(f"check OK: {path.name} ID {len(got)}개 인식")


if __name__ == "__main__":
    for s in [int(a) for a in sys.argv[1:]] or [30]:
        out = Path(__file__).with_name(f"aruco_{s}mm_a4.pdf")
        c = canvas.Canvas(str(out), pagesize=A4, invariant=1)  # invariant: 다시 만들어도 같은 파일
        c.setTitle(f"ArUco {s}mm (DICT_4X4_50, ID 1~16)")
        set_pages(c, s)
        c.save()
        check(out)
