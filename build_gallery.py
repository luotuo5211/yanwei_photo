#!/usr/bin/env python3
"""扫描产品图目录，生成缩略图(thumbs)与预览图(preview)，并输出 manifest.json。
用法:
  python build_gallery.py                # 处理全部
  python build_gallery.py --limit 20     # 只处理前20张(测试)
  python build_gallery.py --workers 8    # 并发线程数
"""
import os, sys, json, time, argparse, re, math
from concurrent.futures import ThreadPoolExecutor, as_completed
from PIL import Image, ImageOps, ImageDraw, ImageFont

SRC = r"C:\Users\Administrator\Desktop\github仓库建立"
THUMB_DIR = os.path.join(SRC, "thumbs")
PREVIEW_DIR = os.path.join(SRC, "preview")
EXTS = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif")
SIZE_RE = re.compile(r"(\d+)[xX](\d+)cm$")
WM = None  # 水印文本；None 表示不打水印

def parse_meta(fn):
    base = os.path.splitext(fn)[0]
    parts = base.split("-")
    cat = parts[0] if parts else "other"
    code = parts[1] if len(parts) >= 3 else (parts[-1] if parts else base)
    m = re.match(r"([A-Za-z]+)", code or "")
    series = m.group(1).upper() if m else re.match(r"([A-Za-z]+)", cat).group(1).upper() if re.match(r"([A-Za-z]+)", cat) else "OTHER"
    sm = SIZE_RE.search(base)
    size = f"{sm.group(1)}x{sm.group(2)}cm" if sm else "other"
    return cat, size, series

def to_rgb(im):
    if im.mode in ("RGB", "RGBA", "L"):
        return im
    if im.mode in ("P", "LA") or "transparency" in im.info:
        return im.convert("RGBA")
    return im.convert("RGB")

WM_FONTS = [r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\msyh.ttc",
            r"C:\Windows\Fonts\arialbd.ttf", r"C:\Windows\Fonts\arial.ttf"]

def load_font(sz):
    for p in WM_FONTS:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, sz)
            except Exception:
                continue
    return ImageFont.load_default()

def add_watermark(im, text, opacity=72):
    """平铺斜向半透明文字水印（用小印章平铺，速度快、随尺寸自适应）。"""
    im = im.convert("RGBA")
    w, h = im.size
    fs = max(16, int(min(w, h) * 0.05))
    font = load_font(fs)
    probe = ImageDraw.Draw(Image.new("RGBA", (8, 8)))
    tw = int(probe.textlength(text, font=font))
    pad = fs
    stamp = Image.new("RGBA", (tw + pad * 2, fs + pad * 2), (0, 0, 0, 0))
    ImageDraw.Draw(stamp).text((pad, pad), text, font=font, fill=(255, 255, 255, opacity),
                               stroke_width=max(1, fs // 14), stroke_fill=(0, 0, 0, min(150, opacity + 40)))
    stamp = stamp.rotate(24, resample=Image.BICUBIC, expand=True)
    sw, sh = stamp.size
    stepx = max(1, sw + fs * 2)
    stepy = max(1, sh + fs * 3)
    ov = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    yy, row = 0, 0
    while yy < h:
        xx = -stepx if (row % 2) else 0
        while xx < w:
            ov.paste(stamp, (int(xx), int(yy)), stamp)
            xx += stepx
        yy += stepy
        row += 1
    return Image.alpha_composite(im, ov)

def process(fn):
    path = os.path.join(SRC, fn)
    try:
        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im)
            im = to_rgb(im)
            w, h = im.size
            thumb = im.copy()
            thumb.thumbnail((640, 640), Image.LANCZOS)
            if WM:
                thumb = add_watermark(thumb, WM)
            thumb.save(os.path.join(THUMB_DIR, fn + ".webp"), "WEBP", quality=75, method=6)
            prev = im.copy()
            prev.thumbnail((1280, 1280), Image.LANCZOS)
            if WM:
                prev = add_watermark(prev, WM)
            prev.save(os.path.join(PREVIEW_DIR, fn + ".webp"), "WEBP", quality=80, method=6)
        cat, size, series = parse_meta(fn)
        return dict(id=os.path.splitext(fn)[0], file=fn, cat=cat, size=size, series=series,
                    thumb="thumbs/" + fn + ".webp",
                    preview="preview/" + fn + ".webp", w=w, h=h)
    except Exception as e:
        return {"__error__": f"{fn}: {e}"}

def main():
    global SRC, THUMB_DIR, PREVIEW_DIR, WM
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=SRC)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=min(8, (os.cpu_count() or 4)))
    ap.add_argument("--watermark", default="选款样品 · 请勿盗用")
    ap.add_argument("--no-watermark", action="store_true")
    args = ap.parse_args()

    WM = None if args.no_watermark else args.watermark
    src = args.src
    os.makedirs(os.path.join(src, "thumbs"), exist_ok=True)
    os.makedirs(os.path.join(src, "preview"), exist_ok=True)
    SRC = src
    THUMB_DIR = os.path.join(src, "thumbs")
    PREVIEW_DIR = os.path.join(src, "preview")

    files = sorted(f for f in os.listdir(src)
                   if os.path.isfile(os.path.join(src, f)) and f.lower().endswith(EXTS))
    if args.limit:
        files = files[:args.limit]
    total = len(files)
    print(f"共 {total} 张，开始处理（线程 {args.workers}）...")

    items, errors, done = [], [], 0
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(process, fn): fn for fn in files}
        for fut in as_completed(futs):
            r = fut.result()
            if "__error__" in r:
                errors.append(r["__error__"])
            else:
                items.append(r)
            done += 1
            if done % 100 == 0 or done == total:
                el = time.time() - t0
                rate = done / el if el else 0
                print(f"  {done}/{total}  {rate:.1f} 张/秒  已用 {el:.0f}s  错误 {len(errors)}")

    items.sort(key=lambda x: (x["cat"], x["id"]))
    manifest = dict(count=len(items), generated=time.strftime("%Y-%m-%d %H:%M:%S"),
                    cats=sorted({i["cat"] for i in items}),
                    series=sorted({i["series"] for i in items}),
                    sizes=sorted({i["size"] for i in items}),
                    items=items)
    with open(os.path.join(src, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, separators=(",", ":"))

    print(f"\n完成: {len(items)} 张，错误 {len(errors)}，用时 {time.time()-t0:.0f}s")
    if errors:
        print("错误明细(最多20条):")
        for e in errors[:20]:
            print("  ", e)

if __name__ == "__main__":
    main()
