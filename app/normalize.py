#!/usr/bin/env python3
# NormaLabel - Copyright (C) 2026 Richamillion (https://github.com/Richamillion)
# Licensed under the GNU General Public License v3.0. Keep this notice when you share or change this file.
"""Label normalizer: any shipping-label PDF page -> 4x6 @ 203 dpi, 1-bit, + TSPL2.

Per page, cheapest strategy first:
  1. Page already ~4x6        -> render page directly.
  2. Embedded image ~4x6 (2:3) -> render just that image at its own resolution
                                  (e.g. Vinted / EasyPost labels). A 2:3 label
                                  image that was scaled down or rotated on the
                                  page counts too.
  3. Otherwise                 -> find the label region (raster blob detection
                                  scored against 4x6), then re-render only that
                                  region from the vector PDF at the exact DPI
                                  needed, so nothing gets resampled.
Pages with no ink, or with nothing label-shaped, are skipped.
Orientation: PDF text matrix (text inside the label only), else Tesseract OSD,
else "long side vertical".
"""
import io, os, sys, json, subprocess, tempfile
import numpy as np, cv2, pdfplumber
from PIL import Image

DPI = 203
LABEL_IN = (4.0, 6.0)
TARGET = (round(LABEL_IN[0] * DPI), round(LABEL_IN[1] * DPI))  # 812 x 1218 dots
MARGIN_IN = 0.06       # safety margin so nothing is clipped at the edges
MAX_FIT_SCORE = 0.45   # region-detect: above this, the page has no 4x6-ish label

# Defaults from the vendor PPD (Westinghouse-WHTP203e.ppd): TSPL2, 203 dpi,
# 4x6, gap 0.118" (3 mm), darkness 8/15, tear-off. Speed 4 (PPD default 6) was
# verified on the printer: both test labels scanned in the USPS app.
PRINTER = {"gap_mm": 3, "density": 8, "speed": 4, "direction": 1, "tear": True}


def _near(a, b, tol=0.12):
    return abs(a - b) <= tol * b


def is_4x6(w_pt, h_pt):
    w, h = sorted((w_pt / 72, h_pt / 72))
    return _near(w, 4) and _near(h, 6)


def is_label_image(w_pt, h_pt, srcsize):
    """A 2:3 label bitmap big enough to be a whole label, at any scale or
    rotation (e.g. a 4x6 label shrunk onto a Letter page). The bitmap itself
    must be 2:3, so a cropped piece of a larger picture doesn't count. It may
    be drawn a little stretched on the page (Amazon/UPS returns draw a 6x4
    bitmap at about 7.3x5.5"); normalize() undoes the stretch."""
    short, long_ = sorted((w_pt / 72, h_pt / 72))
    s_px, l_px = sorted(srcsize)
    return (short >= 2.5 and 1.2 <= long_ / short <= 1.8
            and _near(l_px / max(s_px, 1), 1.5, 0.04))


def is_stretched(w_pt, h_pt, srcsize):
    """True when an image is drawn with a different aspect than its bitmap."""
    return not _near((w_pt / h_pt) / (srcsize[0] / srcsize[1]), 1, 0.03)


def page_count(pdf):
    with pdfplumber.open(pdf) as doc:
        return len(doc.pages)


def render(pdf, pageno, dpi, box=None):
    """Render 1-based page (optionally only box=(x0,top,x1,bottom) pt) to grayscale."""
    args = ["pdftoppm", "-gray", "-r", f"{dpi:.3f}", "-f", str(pageno), "-l", str(pageno)]
    if box:
        s = dpi / 72
        x0, t, x1, b = box
        args += ["-x", str(int(x0 * s)), "-y", str(int(t * s)),
                 "-W", str(int((x1 - x0) * s)), "-H", str(int((b - t) * s))]
    out = subprocess.run(args + [pdf], capture_output=True, check=True).stdout
    return Image.open(io.BytesIO(out)).convert("L")


def text_rotation(page, box=None):
    """Degrees to rotate CCW so text reads upright, voted from char matrices.
    Only chars inside box (pt, top-left origin) count, so an upright packing
    slip next to a rotated label doesn't win the vote."""
    votes = {}
    for c in page.chars:
        if box and not (box[0] <= c["x0"] <= box[2] and box[1] <= c["top"] <= box[3]):
            continue
        a, b = c["matrix"][0], c["matrix"][1]   # text direction in PDF space (y up)
        if abs(a) >= abs(b):
            rot = 0 if a > 0 else 180
        else:
            rot = 90 if b < 0 else 270
        votes[rot] = votes.get(rot, 0) + 1
    return max(votes, key=votes.get) if votes else None


def osd_rotation(img):
    """Tesseract orientation detection; degrees to rotate CCW, or None."""
    fd, path = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    try:
        img.save(path)
        r = subprocess.run(["tesseract", path, "-", "--psm", "0"],
                           capture_output=True, text=True, timeout=60)
        for line in r.stdout.splitlines():
            if line.startswith("Rotate:"):
                return (360 - int(line.split(":")[1])) % 360  # tesseract reports CW
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    finally:
        os.unlink(path)
    return None


def _fit_score(box):
    """How far a box (pt) is from 4x6, either orientation (0 = exact)."""
    sw, sh = sorted(((box[2] - box[0]) / 72, (box[3] - box[1]) / 72))
    return abs(sw - 4) / 4 + abs(sh - 6) / 6


def _union(a, b):
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _overlaps(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _close_over(box, blocks):
    """Grow box until it fully contains every block it touches, so a candidate
    never slices through a barcode or a line of text."""
    while True:
        grown = box
        for blk in blocks:
            if _overlaps(grown, blk):
                grown = _union(grown, blk)
        if grown == box:
            return box
        box = grown


def find_label_box(pdf, pageno):
    """Best label-shaped ink region on the page (pt coords), and its fit score
    (0 = exactly 4x6). Returns (None, None) for a blank page.

    Ink is merged into blocks; a label often falls apart into several blocks
    (sections separated by white space wider than the merge distance), and a
    platform may print extra text above or beside it (e.g. Vinted's "Ship with
    FedEx ONLY" banner). So candidates are every block on its own AND the
    span of every pair of blocks with everything in between, and the candidate
    closest to 4x6 wins: the whole label beats a piece of it, and beats the
    label plus the banner."""
    g = np.array(render(pdf, pageno, 72))
    ink = (g < 200).astype(np.uint8)
    if ink.sum() < 50:
        return None, None
    merged = cv2.dilate(ink, cv2.getStructuringElement(cv2.MORPH_RECT, (15, 15)))
    n, _, stats, _ = cv2.connectedComponentsWithStats(merged)
    blocks = []
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        if area < 400:                       # specks / stray dots
            continue
        x, y, w, h = x + 7, y + 7, max(w - 14, 1), max(h - 14, 1)  # undo dilation
        blocks.append((x, y, x + w, y + h))
    if not blocks:
        return None, None

    best, best_score = None, None
    for i, a in enumerate(blocks):
        for b in blocks[i:]:
            cand = _close_over(_union(a, b), blocks)
            if min(cand[2] - cand[0], cand[3] - cand[1]) < 100:   # < ~1.4 in
                continue
            score = _fit_score(cand)
            if best_score is None or score < best_score:
                best, best_score = cand, score
    return best, best_score


def fit_and_threshold(img):
    """Scale (if needed) into the printable area, center on 812x1218, 1-bit."""
    tw = TARGET[0] - 2 * round(MARGIN_IN * DPI)
    th = TARGET[1] - 2 * round(MARGIN_IN * DPI)
    s = min(tw / img.width, th / img.height)
    if abs(s - 1) > 0.005:
        img = img.resize((round(img.width * s), round(img.height * s)), Image.LANCZOS)
    canvas = Image.new("L", TARGET, 255)
    canvas.paste(img, ((TARGET[0] - img.width) // 2, (TARGET[1] - img.height) // 2))
    return canvas.point(lambda p: 0 if p < 140 else 255, "1")


def normalize(pdf, pageno=1):
    """Return (image or None, info) for one 1-based page."""
    info = {"page": pageno}
    with pdfplumber.open(pdf) as doc:
        page = doc.pages[pageno - 1]
        pw, ph = float(page.width), float(page.height)
        info["page_in"] = [round(pw / 72, 2), round(ph / 72, 2)]
        img, box = None, None

        if is_4x6(pw, ph):                                   # 1. already 4x6
            info["strategy"] = "page-is-4x6"
            img = render(pdf, pageno, DPI)
        else:
            def size(im):
                return im["x1"] - im["x0"], im["bottom"] - im["top"]
            # 2. embedded label image: exact 4x6 first, else the largest 2:3 one
            exact = [im for im in page.images if is_4x6(*size(im))]
            shaped = sorted((im for im in page.images
                             if is_label_image(*size(im), im["srcsize"])),
                            key=lambda im: size(im)[0] * size(im)[1], reverse=True)
            for im in (exact or shaped)[:1]:
                w_pt, h_pt = size(im)
                box = (im["x0"], im["top"], im["x1"], im["bottom"])
                if exact:
                    src_dpi = im["srcsize"][0] / (w_pt / 72)
                else:
                    # shrunk label: render it straight at label size (no resampling)
                    src_dpi = DPI * LABEL_IN[1] / (max(w_pt, h_pt) / 72)
                if src_dpi < 150:            # low-res image: render at target instead
                    src_dpi = DPI
                info.update(strategy="embedded-4x6-image", source_dpi=round(src_dpi))
                img = render(pdf, pageno, src_dpi, box)
                if not exact and is_stretched(w_pt, h_pt, im["srcsize"]):
                    # put the bitmap's own proportions back (keep the long side)
                    sw, sh = im["srcsize"]
                    scale = max(img.width, img.height) / max(sw, sh)
                    img = img.resize((round(sw * scale), round(sh * scale)),
                                     Image.LANCZOS)
                    info["unstretched"] = True
            if img is None:                                  # 3. find the region
                box, score = find_label_box(pdf, pageno)
                if box is None:
                    info["skipped"] = "blank page"
                    return None, info
                info["fit_score"] = round(score, 3)
                if score > MAX_FIT_SCORE:
                    info["skipped"] = "no 4x6 label found on page"
                    return None, info
                pad = 4
                box = (max(0, box[0] - pad), max(0, box[1] - pad),
                       min(pw, box[2] + pad), min(ph, box[3] + pad))
                info.update(strategy="region-detect",
                            region_in=[round(v / 72, 2) for v in box])

        rot = text_rotation(page, box)
        info["orientation_source"] = "pdf-text" if rot is not None else None

        if info["strategy"] == "region-detect":
            # render the region at exactly the DPI that fills the label (no resampling)
            bw, bh = (box[2] - box[0]) / 72, (box[3] - box[1]) / 72
            if rot in (90, 270) or (rot is None and bw > bh):
                bw, bh = bh, bw
            dpi = DPI * min((LABEL_IN[0] - 2 * MARGIN_IN) / bw,
                            (LABEL_IN[1] - 2 * MARGIN_IN) / bh)
            info["render_dpi"] = round(dpi, 1)
            img = render(pdf, pageno, dpi, box)

    if rot is None:
        rot = osd_rotation(img)
        info["orientation_source"] = "tesseract-osd" if rot is not None else "aspect"
    if rot is None:
        rot = 90 if img.width > img.height else 0
    info["rotate_ccw"] = rot
    if rot:
        img = img.rotate(rot, expand=True)
    # OSD can return a quarter turn that leaves a landscape result; force portrait
    if img.width > img.height:
        img = img.rotate(90, expand=True)
        info["rotate_ccw"] = (rot + 90) % 360
    return fit_and_threshold(img), info


def tspl_header(p=PRINTER):
    return (f"SIZE {LABEL_IN[0]},{LABEL_IN[1]}\r\n"
            f"GAP {p['gap_mm']} mm,0 mm\r\n"
            f"DIRECTION {p['direction']},0\r\n"
            "REFERENCE 0,0\r\n"
            f"DENSITY {p['density']}\r\n"
            f"SPEED {p['speed']}\r\n"
            f"SET TEAR {'ON' if p['tear'] else 'OFF'}\r\n"
            "CLS\r\n")


def to_tspl(img, copies=1, p=PRINTER):
    """1-bit 812x1218 image -> TSPL2 job bytes (bit 1 = white, 0 = black)."""
    w, h = img.size
    head = (tspl_header(p) + f"BITMAP 0,0,{(w + 7) // 8},{h},0,").encode()
    return head + img.tobytes() + f"\r\nPRINT 1,{copies}\r\n".encode()


def alignment_test(p=PRINTER):
    """Pure-TSPL test label: border, edge ticks, TOP/BOTTOM and current settings."""
    W, H = TARGET
    i = 20
    return "".join([
        tspl_header(p),
        f"BOX {i},{i},{W - i},{H - i},4\r\n",
        f"BAR {W // 2 - 2},0,4,60\r\n",
        f"BAR {W // 2 - 2},{H - 60},4,60\r\n",
        f'TEXT {W // 2},200,"4",0,2,2,2,"TOP"\r\n',
        f'TEXT {W // 2},{H // 2},"3",0,1,1,2,"WHTP203e 4x6 TEST"\r\n',
        f'TEXT {W // 2},{H // 2 + 50},"2",0,1,1,2,"DENSITY {p["density"]}  '
        f'SPEED {p["speed"]}  GAP {p["gap_mm"]}mm"\r\n',
        f'TEXT {W // 2},{H - 260},"4",0,2,2,2,"BOTTOM"\r\n',
        "PRINT 1,1\r\n"]).encode()


if __name__ == "__main__":
    # CLI for testing: normalize.py file.pdf [...]  -> <stem>_p<N>.png + .tspl
    if sys.argv[1:] == ["--alignment-test"]:
        open("00_alignment_test.tspl", "wb").write(alignment_test())
        sys.exit()
    for pdf in sys.argv[1:]:
        stem = os.path.splitext(pdf)[0]
        for n in range(1, page_count(pdf) + 1):
            img, info = normalize(pdf, n)
            info["file"] = os.path.basename(pdf)
            if img is not None:
                img.save(f"{stem}_p{n}.png", dpi=(DPI, DPI))
                open(f"{stem}_p{n}.tspl", "wb").write(to_tspl(img))
            print(json.dumps(info))
