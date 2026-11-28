#!/usr/bin/env python3
"""产品图册生成器（可维护版）

维护方式：
  1. 把新图片放进 photos/ 目录（命名建议：分类-编号-尺寸cm.jpg，如 DW-00123-30x40cm.jpg）
  2. 双击「更新并发布.bat」，自动生成缩略图、重建 manifest.json、提交并推送
     GitHub Pages 会在 1-2 分钟内自动更新网站。

特性：
  - 增量处理：缩略图/预览图已存在且比原图新时自动跳过，只处理新增图片
  - manifest 以 thumbs/ 为准重建：原始大图删除后，已发布条目不会丢失
  - 自动剔除已不存在的条目；_wm* 测试图自动忽略
  - 网站页面(index.html)与之前完全一致，无需改动

用法:
  python build_gallery.py                 # 增量更新全部
  python build_gallery.py --force         # 强制重新生成所有缩略图/预览图
  python build_gallery.py --src 其他目录   # 额外扫描一个目录（可重复）
  python build_gallery.py --limit 20      # 只处理前20张（测试用）
  python build_gallery.py --workers 8     # 并发线程数
  python build_gallery.py --no-watermark  # 不打水印（默认打）
"""
import os, sys, json, time, argparse, re
from concurrent.futures import ThreadPoolExecutor, as_completed
from PIL import Image, ImageOps, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.abspath(__file__))
PHOTO_DIR = os.path.join(ROOT, "photos")      # 投放新图的目录（不发布原图）
THUMB_DIR = os.path.join(ROOT, "thumbs")
PREVIEW_DIR = os.path.join(ROOT, "preview")
MANIFEST = os.path.join(ROOT, "manifest.json")
CATEGORIES = os.path.join(ROOT, "categories.json")
EXTS = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif")
SIZE_RE = re.compile(r"(\d+)[xX](\d+)cm$")
WM = None  # 水印文本；None 表示不打水印
EXTRA_SRC = []
FORCE = False


CAT_MAP = {}
CAT_DEFAULT = "其他"


def load_categories():
    """读取 categories.json（series码 -> 中文分类）。缺失时全部归为“其他”。"""
    global CAT_MAP, CAT_DEFAULT
    try:
        with open(CATEGORIES, encoding="utf-8") as f:
            data = json.load(f)
        CAT_DEFAULT = data.get("_默认", "其他")
        CAT_MAP = {k.upper(): v for k, v in data.items() if not k.startswith("_")}
    except Exception:
        CAT_MAP, CAT_DEFAULT = {}, "其他"


def cat_zh_of(series):
    return CAT_MAP.get((series or "").upper(), CAT_DEFAULT)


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


def collect_sources():
    """收集需要处理的原图：photos/ + 仓库根目录 + --src 附加目录。返回 [(fn, path)]。"""
    out, seen = [], set()
    dirs = [PHOTO_DIR, ROOT] + EXTRA_SRC
    for d in dirs:
        if not os.path.isdir(d):
            continue
        for f in sorted(os.listdir(d)):
            p = os.path.join(d, f)
            if not os.path.isfile(p) or not f.lower().endswith(EXTS):
                continue
            if f.lower().startswith("_wm"):   # 本地测试图，不发布
                continue
            if f in seen:
                continue
            seen.add(f)
            out.append((f, p))
    return out


def up_to_date(src_path, thumb_path, prev_path):
    if FORCE:
        return False
    if not (os.path.exists(thumb_path) and os.path.exists(prev_path)):
        return False
    try:
        return os.path.getmtime(thumb_path) >= os.path.getmtime(src_path) and \
               os.path.getmtime(prev_path) >= os.path.getmtime(src_path)
    except OSError:
        return False


def process(args):
    fn, path = args
    thumb_path = os.path.join(THUMB_DIR, fn + ".webp")
    prev_path = os.path.join(PREVIEW_DIR, fn + ".webp")
    if up_to_date(path, thumb_path, prev_path):
        return {"__skip__": fn}
    try:
        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im)
            im = to_rgb(im)
            w, h = im.size
            thumb = im.copy()
            thumb.thumbnail((640, 640), Image.LANCZOS)
            if WM:
                thumb = add_watermark(thumb, WM)
            thumb.save(thumb_path, "WEBP", quality=75, method=6)
            prev = im.copy()
            prev.thumbnail((1280, 1280), Image.LANCZOS)
            if WM:
                prev = add_watermark(prev, WM)
            prev.save(prev_path, "WEBP", quality=80, method=6)
        cat, size, series = parse_meta(fn)
        return dict(id=os.path.splitext(fn)[0], file=fn, cat=cat, size=size, series=series,
                    cat_zh=cat_zh_of(series),
                    thumb="thumbs/" + fn + ".webp",
                    preview="preview/" + fn + ".webp", w=w, h=h)
    except Exception as e:
        return {"__error__": f"{fn}: {e}"}


def load_old_manifest():
    try:
        with open(MANIFEST, encoding="utf-8") as f:
            data = json.load(f)
        return {it["id"]: it for it in data.get("items", [])}
    except Exception:
        return {}


def scan_published():
    """以 thumbs/ 为准，列出已发布的条目 [(fn)]，要求 preview 同时存在。"""
    out = []
    if not os.path.isdir(THUMB_DIR):
        return out
    for name in sorted(os.listdir(THUMB_DIR)):
        if not name.lower().endswith(".webp"):
            continue
        fn = name[:-5]  # 去掉 .webp，得到原始文件名（含扩展名）
        if fn.lower().startswith("_wm"):
            continue
        if not os.path.exists(os.path.join(PREVIEW_DIR, name)):
            continue
        out.append(fn)
    return out


def main():
    global WM, EXTRA_SRC, FORCE
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", action="append", default=[], help="额外扫描的目录（可重复）")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=min(8, (os.cpu_count() or 4)))
    ap.add_argument("--watermark", default="选款样品 · 请勿盗用")
    ap.add_argument("--no-watermark", action="store_true")
    ap.add_argument("--force", action="store_true", help="强制重新生成所有缩略图/预览图")
    args = ap.parse_args()

    WM = None if args.no_watermark else args.watermark
    EXTRA_SRC = [os.path.abspath(s) for s in args.src]
    FORCE = args.force
    load_categories()

    os.makedirs(PHOTO_DIR, exist_ok=True)
    os.makedirs(THUMB_DIR, exist_ok=True)
    os.makedirs(PREVIEW_DIR, exist_ok=True)

    sources = collect_sources()
    if args.limit:
        sources = sources[:args.limit]
    print(f"待检查原图 {len(sources)} 张（photos/ 目录 + 根目录）...")

    fresh, errors, done, skipped = {}, [], 0, 0
    t0 = time.time()
    if sources:
        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            futs = [ex.submit(process, s) for s in sources]
            for fut in as_completed(futs):
                r = fut.result()
                done += 1
                if "__skip__" in r:
                    skipped += 1
                elif "__error__" in r:
                    errors.append(r["__error__"])
                else:
                    fresh[r["id"]] = r
                if done % 100 == 0 or done == len(sources):
                    el = time.time() - t0
                    rate = done / el if el else 0
                    print(f"  {done}/{len(sources)}  {rate:.1f} 张/秒  已用 {el:.0f}s  新增/更新 {len(fresh)}  错误 {len(errors)}")

    # 重建 manifest：已发布的(thumbs 为准) + 本次新生成的
    old = load_old_manifest()
    items, seen_ids = [], set()
    for fn in scan_published():
        iid = os.path.splitext(fn)[0]
        if iid in fresh or iid in seen_ids:
            continue
        seen_ids.add(iid)
        base = old.get(iid)
        if base and base.get("file") == fn:
            it = dict(base)
            it["thumb"] = "thumbs/" + fn + ".webp"
            it["preview"] = "preview/" + fn + ".webp"
        else:
            cat, size, series = parse_meta(fn)
            it = dict(id=iid, file=fn, cat=cat, size=size, series=series,
                      thumb="thumbs/" + fn + ".webp",
                      preview="preview/" + fn + ".webp", w=0, h=0)
        it["cat_zh"] = cat_zh_of(it.get("series"))
        items.append(it)
    for iid, it in fresh.items():
        if iid in seen_ids:
            continue
        seen_ids.add(iid)
        it["cat_zh"] = cat_zh_of(it.get("series"))
        items.append(it)

    items.sort(key=lambda x: (x["cat"], x["id"]))
    new_ids = set(fresh) - set(old)
    removed = [i for i in old if i not in seen_ids]
    manifest = dict(count=len(items), generated=time.strftime("%Y-%m-%d %H:%M:%S"),
                    cats=sorted({i["cat"] for i in items}),
                    series=sorted({i["series"] for i in items}),
                    sizes=sorted({i["size"] for i in items}),
                    cats_zh=sorted({i["cat_zh"] for i in items}),
                    items=items)
    with open(MANIFEST, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, separators=(",", ":"))

    print(f"\n完成：共 {len(items)} 张（新增 {len(new_ids)}，更新 {len(fresh) - len(new_ids)}，"
          f"移除 {len(removed)}，跳过未变 {skipped}），用时 {time.time() - t0:.0f}s")
    if removed:
        print("已移除(缩略图不存在的条目)：", ", ".join(removed[:10]) + (" ..." if len(removed) > 10 else ""))
    if errors:
        print("错误明细(最多20条)：")
        for e in errors[:20]:
            print("  ", e)
        sys.exit(1)


if __name__ == "__main__":
    main()
