import fitz
import re

def is_colored_fill(fill, thr=0.97):
    if not fill:
        return False
    r, g, b = fill
    # 非白色才算“可能是底色”
    return not (r >= thr and g >= thr and b >= thr)

def rect_intersects(a, b):
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    return (max(ax0, bx0) < min(ax1, bx1)) and (max(ay0, by0) < min(ay1, by1))

def main(pdf_path="turtin.pdf", page_no=0, max_print=60):
    doc = fitz.open(pdf_path)
    page = doc[page_no]

    words = page.get_text("words")  # (x0,y0,x1,y1,word,...)
    drawings = page.get_drawings()

    print(f"[DEBUG] page={page_no+1} drawings={len(drawings)} words={len(words)}")

    hit = 0
    for i, d in enumerate(drawings):
        fill = d.get("fill")
        rect = d.get("rect")  # 外接矩形 fitz.Rect
        if not rect or not fill:
            continue

        # 只看有 fill 的绘图（底色候选）
        if not is_colored_fill(fill):
            continue

        bbox = (rect.x0, rect.y0, rect.x1, rect.y1)
        area = (bbox[2] - bbox[0]) * (bbox[3] - bbox[1])

        # 面积太小的一般是小图标/点，过滤一下（阈值你可调）
        if area < 200:
            continue

        # 抓 bbox 内的词
        overlapped = []
        for w in words:
            wb = (w[0], w[1], w[2], w[3])
            if rect_intersects(bbox, wb):
                overlapped.append(w)

        overlapped.sort(key=lambda w: (round(w[1], 1), w[0]))
        snippet = " ".join(w[4] for w in overlapped).strip()
        snippet = re.sub(r"\s+", " ", snippet)

        hit += 1
        print(f"\n[FILL #{hit}] drawing_idx={i}")
        print(f"  fill_rgb={tuple(round(x,4) for x in fill)}")
        print(f"  bbox={tuple(round(x,2) for x in bbox)} area={round(area,1)}")
        print(f"  text='{snippet[:220]}'")

        if hit >= max_print:
            break

    print(f"\n[DEBUG] colored fill candidates printed={hit}")
    doc.close()

if __name__ == "__main__":
    main("turtin.pdf", page_no=0)  # 先看第1页；如果正文高亮在别页，把 page_no 改成对应页-1
