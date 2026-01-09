import re
import csv
from math import hypot
from pypdf import PdfReader
import pdfplumber


def pick_index_above_left(words, link_bbox, x_window=220, y_above=120, y_below=20):
    """
    在链接框的左上方邻域找最近的数字(序号)。
    link_bbox: (x0, top, x1, bottom) in pdfplumber coords (origin top-left)
    """
    x0, top, x1, bottom = link_bbox

    # 搜索窗口：在链接左侧一定范围内 + 链接上方较大范围、下方较小范围
    sx0 = max(0, x0 - x_window)
    sx1 = x0 + 40               # 稍微允许在链接左边界附近
    stop = max(0, top - y_above)
    sbot = bottom + y_below

    candidates = []
    for w in words:
        txt = w["text"].strip()
        if not re.fullmatch(r"\d+", txt):
            continue

        # 词中心点
        cx = (w["x0"] + w["x1"]) / 2
        cy = (w["top"] + w["bottom"]) / 2

        # 落在搜索窗口里
        if not (sx0 <= cx <= sx1 and stop <= cy <= sbot):
            continue

        # 计算“更偏向上方”的距离：在上方更可信
        link_anchor_x = x0
        link_anchor_y = top
        dist = hypot(cx - link_anchor_x, cy - link_anchor_y)

        # 如果数字在链接下方，增加惩罚（通常序号在上面）
        if cy > top:
            dist *= 1.6

        candidates.append((dist, int(txt), w))

    if not candidates:
        return None

    candidates.sort(key=lambda t: t[0])
    return candidates[0][1]


def extract_top_sources_links(pdf_path, out_csv="top_sources_links.csv"):
    reader = PdfReader(pdf_path)
    results = []

    with pdfplumber.open(pdf_path) as plumber_pdf:
        for page_idx, page in enumerate(reader.pages):
            plumber_page = plumber_pdf.pages[page_idx]
            page_height = plumber_page.height

            words = plumber_page.extract_words(use_text_flow=True)

            annots = page.get("/Annots")
            if not annots:
                continue

            for a_ref in annots:
                a = a_ref.get_object()
                if a.get("/Subtype") != "/Link":
                    continue

                action = a.get("/A")
                if not action or "/URI" not in action:
                    continue

                url = str(action["/URI"])
                rect = a.get("/Rect")
                if not rect:
                    continue

                # PDF coords(bottom-left origin) -> pdfplumber coords(top-left origin)
                x0, y0, x1, y1 = map(float, rect)
                top = page_height - y1
                bottom = page_height - y0
                link_bbox = (x0, top, x1, bottom)

                # 抓链接框里的可见文字
                link_words = [
                    w for w in words
                    if w["x0"] >= x0 - 1
                    and w["x1"] <= x1 + 1
                    and w["top"] >= top - 1
                    and w["bottom"] <= bottom + 1
                ]
                visible_text = " ".join(w["text"] for w in link_words).strip()

                # 如果框太紧，扩一丢丢再抓一次
                if not visible_text:
                    pad = 2
                    link_words = [
                        w for w in words
                        if w["x0"] >= x0 - pad
                        and w["x1"] <= x1 + pad
                        and w["top"] >= top - pad
                        and w["bottom"] <= bottom + pad
                    ]
                    visible_text = " ".join(w["text"] for w in link_words).strip()

                # ✅ 新逻辑：去左上方找序号
                index = pick_index_above_left(words, link_bbox)

                results.append({
                    "index": index,
                    "visible_text": visible_text,
                    "url": url,
                    "page": page_idx + 1,
                })

    # 排序：先按 index（None 放后面）
    results.sort(key=lambda x: (x["index"] is None, x["index"] if x["index"] is not None else 10**9))

    with open(out_csv, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["index", "visible_text", "url", "page"])
        writer.writeheader()
        for r in results:
            writer.writerow(r)

    return results


if __name__ == "__main__":
    pdf_path = "turtin.pdf"  # 改成你的文件名
    out = extract_top_sources_links(pdf_path)
    print(f"Extracted {len(out)} links")
    # 打印前几条看看序号有没有了
    for r in out[:30]:
        print(r["index"], r["visible_text"], r["url"])
