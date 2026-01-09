#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Extract Turnitin-style highlight snippets from a PDF.

What it extracts:
- page number
- highlight bbox
- fill color (rgb)
- snippet text (words overlapped by highlight rect)
- source_idx (best-effort): nearest numeric badge word in a "badge region" near highlight

Outputs:
- JSONL: one record per merged highlight group
- JSON: grouped by source_idx if you want

Usage:
  python extract_highlight_snippets.py turtin.pdf -o highlights.jsonl

Notes:
- This script does NOT do OCR. If badge numbers are not real text (drawn as shapes/images),
  source_idx will often be None; snippets still extracted.
"""

import argparse
import json
import math
import re
from dataclasses import dataclass
from typing import List, Tuple, Optional, Dict, Any

import fitz  # PyMuPDF

NUM_RE = re.compile(r"^\d+$")


@dataclass
class HighlightPiece:
    page: int
    bbox: Tuple[float, float, float, float]  # x0,y0,x1,y1 in PyMuPDF coords (origin top-left)
    fill: Tuple[float, float, float]         # rgb 0..1
    snippet: str
    y_center: float
    source_idx: Optional[int]


def is_near_white(rgb: Tuple[float, float, float], thr: float = 0.97) -> bool:
    r, g, b = rgb
    return (r >= thr and g >= thr and b >= thr)


def is_highlight_fill(rgb: Optional[Tuple[float, float, float]]) -> bool:
    # Turnitin highlights are colored fills; ignore None or near-white fills
    if not rgb:
        return False
    return not is_near_white(rgb)


def rect_intersects(a: Tuple[float, float, float, float], b: Tuple[float, float, float, float]) -> bool:
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    return (max(ax0, bx0) < min(ax1, bx1)) and (max(ay0, by0) < min(ay1, by1))


def word_center(w) -> Tuple[float, float]:
    x0, y0, x1, y1 = w[:4]
    return (x0 + x1) / 2.0, (y0 + y1) / 2.0


def extract_badge_numbers(drawings, words, x_max: float = 140.0) -> List[Tuple[int, Tuple[float,float,float,float], float, float, Tuple[float,float,float]]]:
    """
    先识别左侧有底色的小块/圆圈（徽标），然后在它的 bbox 里找数字文本。
    Return list of (num, bbox, cx, cy, fill_rgb) for badge numbers.
    """
    badge_drawings = []
    
    # 第一步：找出左侧有底色的小块/圆圈（徽标）
    for d in drawings:
        fill = d.get("fill")
        rect = d.get("rect")
        if not rect or not fill:
            continue
        
        # 检查是否在左侧区域
        if rect.x1 > x_max:
            continue
        
        # 检查是否有底色（不是白色/接近白色）
        fill_tuple = tuple(fill) if fill else None
        if not fill_tuple or is_near_white(fill_tuple, thr=0.95):
            continue
        
        # 检查大小：徽标通常是小块，不能太大也不能太小
        width = rect.x1 - rect.x0
        height = rect.y1 - rect.y0
        area = width * height
        
        # 徽标通常是比较小的圆形或方形，面积在合理范围内
        if area < 50 or area > 5000:  # 太小可能是噪点，太大可能不是徽标
            continue
        
        # 宽高比：圆形或接近方形的才是徽标
        aspect_ratio = max(width, height) / (min(width, height) + 1e-6)
        if aspect_ratio > 2.0:  # 太扁或太长的不是圆形徽标
            continue
        
        badge_drawings.append((rect, fill_tuple))
    
    # 第二步：在每个徽标的 bbox 里找数字文本
    nums = []
    for badge_rect, badge_fill in badge_drawings:
        badge_bbox = (badge_rect.x0, badge_rect.y0, badge_rect.x1, badge_rect.y1)
        
        # 在徽标的 bbox 里查找数字
        for w in words:
            txt = str(w[4]).strip()
            if not NUM_RE.match(txt):
                continue
            
            # 检查这个数字是否在徽标的 bbox 内（允许一些容差）
            w_bbox = (w[0], w[1], w[2], w[3])
            w_cx, w_cy = word_center(w)
            
            # 检查数字的中心点是否在徽标 bbox 内（或很接近）
            if (badge_rect.x0 - 5 <= w_cx <= badge_rect.x1 + 5 and 
                badge_rect.y0 - 5 <= w_cy <= badge_rect.y1 + 5):
                nums.append((int(txt), badge_bbox, w_cx, w_cy, tuple(badge_fill)))
                break  # 一个徽标通常只有一个数字
    
    return nums


def pick_source_idx_for_highlight(
    highlight_bbox: Tuple[float,float,float,float],
    highlight_fill: Tuple[float,float,float],
    badge_nums: List[Tuple[int, Tuple[float,float,float,float], float, float, Tuple[float,float,float]]],
) -> Optional[int]:
    """
    按"同色优先 + 同行(y接近)"来选择 source_idx。
    
    Args:
        highlight_bbox: 高亮的 bbox
        highlight_fill: 高亮的填充颜色 (r, g, b)
        badge_nums: 徽标列表，每个元素是 (num, bbox, cx, cy, fill_rgb)
    
    Returns:
        选中的 source_idx，如果没有合适的则返回 None
    """
    if not badge_nums:
        return None

    hx0, hy0, hx1, hy1 = highlight_bbox
    h_y_center = (hy0 + hy1) / 2.0
    
    def color_distance(rgb1: Tuple[float,float,float], rgb2: Tuple[float,float,float]) -> float:
        """计算两个 RGB 颜色的欧氏距离（归一化到 0-1 范围）"""
        return math.sqrt(sum((a - b) ** 2 for a, b in zip(rgb1, rgb2)))
    
    def is_same_color(rgb1: Tuple[float,float,float], rgb2: Tuple[float,float,float], threshold: float = 0.15) -> bool:
        """判断两个颜色是否相同（考虑容差）"""
        return color_distance(rgb1, rgb2) < threshold
    
    # 按优先级排序候选徽标
    candidates = []
    for num, bb, cx, cy, badge_fill in badge_nums:
        # 检查是否在左侧（徽标应该在左侧）
        if cx > hx0 + 50:  # 徽标不应该在高亮右侧太远
            continue
        
        # 计算 y 距离（同行优先）
        y_dist = abs(cy - h_y_center)
        
        # 判断颜色是否相同
        same_color = is_same_color(highlight_fill, badge_fill)
        
        # 计算综合得分：同色优先，同行优先（y 接近）
        # 如果同色，给很大的优先级提升
        score = y_dist
        if not same_color:
            score += 100.0  # 非同色严重惩罚
        
        # 稍微惩罚距离太远的（x 方向）
        x_dist = abs(cx - hx0)
        if x_dist > 100:
            score += 20.0
        
        candidates.append((num, score, same_color, y_dist))
    
    if not candidates:
        return None
    
    # 选择得分最低的（同色且 y 最接近的）
    candidates.sort(key=lambda x: (x[1], x[3]))  # 先按 score，再按 y_dist
    return candidates[0][0]


def normalize_snippet(text: str) -> str:
    # Collapse whitespace, keep punctuation as-is (you may want to strip later)
    return re.sub(r"\s+", " ", text).strip()


def merge_pieces(
    pieces: List[HighlightPiece],
    y_tol: float = 6.0,
    gap_x: float = 18.0,
    same_source_only: bool = True,
) -> List[HighlightPiece]:
    """
    Merge highlight pieces that are likely on the same line / same continuous highlight.
    Heuristic: same page, similar y_center, overlapping or close in x, and same source_idx if available.
    """
    if not pieces:
        return []

    # sort by page, y, x
    pieces = sorted(pieces, key=lambda p: (p.page, p.y_center, p.bbox[0]))

    merged: List[HighlightPiece] = []
    cur = pieces[0]

    def can_merge(a: HighlightPiece, b: HighlightPiece) -> bool:
        if a.page != b.page:
            return False
        if abs(a.y_center - b.y_center) > y_tol:
            return False
        if same_source_only and (a.source_idx is not None and b.source_idx is not None) and (a.source_idx != b.source_idx):
            return False
        # x proximity / overlap
        ax0, ay0, ax1, ay1 = a.bbox
        bx0, by0, bx1, by1 = b.bbox
        overlap = not (bx0 > ax1 + gap_x or ax0 > bx1 + gap_x)
        return overlap

    for p in pieces[1:]:
        if can_merge(cur, p):
            # merge bbox
            x0 = min(cur.bbox[0], p.bbox[0])
            y0 = min(cur.bbox[1], p.bbox[1])
            x1 = max(cur.bbox[2], p.bbox[2])
            y1 = max(cur.bbox[3], p.bbox[3])
            # merge text
            text = (cur.snippet + " " + p.snippet).strip()
            cur = HighlightPiece(
                page=cur.page,
                bbox=(x0, y0, x1, y1),
                fill=cur.fill,
                snippet=normalize_snippet(text),
                y_center=(y0 + y1) / 2.0,
                source_idx=cur.source_idx if cur.source_idx is not None else p.source_idx,
            )
        else:
            merged.append(cur)
            cur = p

    merged.append(cur)
    return merged


def extract_highlight_snippets(
    pdf_path: str,
    badge_x_max: float = 140.0,
    min_snippet_len: int = 6,
    merge: bool = True,
) -> List[HighlightPiece]:
    doc = fitz.open(pdf_path)
    all_pieces: List[HighlightPiece] = []

    for pno in range(len(doc)):
        page = doc[pno]

        # Words: (x0,y0,x1,y1,"word", block, line, word_no)
        words = page.get_text("words")
        drawings = page.get_drawings()
        
        # Badge numbers: 先找有底色的徽标，再在徽标里找数字
        badge_nums = extract_badge_numbers(drawings, words, x_max=badge_x_max)

        for d in drawings:
            fill = d.get("fill")
            rect = d.get("rect")
            if not rect or not is_highlight_fill(fill):
                continue

            bbox = (rect.x0, rect.y0, rect.x1, rect.y1)

            # 过滤掉太小的块（避免彩色小圆点/图标）
            area = (bbox[2] - bbox[0]) * (bbox[3] - bbox[1])
            if area < 200:
                continue

            # 提取所有 badge 的 bbox，用于过滤 badge 内的数字
            badge_bboxes = [bb for _, bb, _, _, _ in badge_nums]
            
            # collect overlapped words，但排除 badge 内的数字
            overlapped = []
            for w in words:
                wb = (w[0], w[1], w[2], w[3])
                if not rect_intersects(bbox, wb):
                    continue
                
                # 检查这个 word 是否是数字，且位于某个 badge 的 bbox 内
                txt = str(w[4]).strip()
                is_number = NUM_RE.match(txt)
                
                if is_number:
                    # 检查这个数字是否在某个 badge 的 bbox 内
                    w_cx, w_cy = word_center(w)
                    is_in_badge = False
                    for badge_bb in badge_bboxes:
                        bx0, by0, bx1, by1 = badge_bb
                        # 检查数字的中心点是否在 badge bbox 内（允许一些容差）
                        if (bx0 - 5 <= w_cx <= bx1 + 5 and by0 - 5 <= w_cy <= by1 + 5):
                            is_in_badge = True
                            break
                    
                    # 如果是 badge 内的数字，跳过
                    if is_in_badge:
                        continue
                
                overlapped.append(w)

            if not overlapped:
                continue

            overlapped.sort(key=lambda w: (round(w[1], 1), w[0]))
            snippet = normalize_snippet(" ".join(str(w[4]) for w in overlapped))
            if len(snippet) < min_snippet_len:
                continue

            y_center = (bbox[1] + bbox[3]) / 2.0
            source_idx = pick_source_idx_for_highlight(bbox, tuple(fill), badge_nums)

            all_pieces.append(
                HighlightPiece(
                    page=pno + 1,
                    bbox=bbox,
                    fill=tuple(fill),
                    snippet=snippet,
                    y_center=y_center,
                    source_idx=source_idx,
                )
            )

    doc.close()

    if merge:
        all_pieces = merge_pieces(all_pieces)

    return all_pieces


def merge_consecutive_same_source(pieces: List[HighlightPiece]) -> List[HighlightPiece]:
    """
    合并连续相同 source_idx 的项，snippet 用空格连接。
    例如：source_idx 为 [13, 13, 15, 15, 15, 17] 时，前两个合并，3-5个合并。
    """
    if not pieces:
        return []
    
    # 确保按 page、y_center、x 排序，保持原有顺序
    sorted_pieces = sorted(pieces, key=lambda p: (p.page, p.y_center, p.bbox[0]))
    
    merged: List[HighlightPiece] = []
    cur = sorted_pieces[0]
    
    for p in sorted_pieces[1:]:
        # 如果 source_idx 相同（包括都为 None 的情况）
        if cur.source_idx == p.source_idx:
            # 合并 snippet，中间加空格
            merged_snippet = normalize_snippet(cur.snippet + " " + p.snippet)
            cur = HighlightPiece(
                page=cur.page,  # 保留第一个的 page
                bbox=cur.bbox,   # 保留第一个的 bbox（不再使用，但需要保持结构）
                fill=cur.fill,   # 保留第一个的 fill（不再使用，但需要保持结构）
                snippet=merged_snippet,
                y_center=cur.y_center,  # 保留第一个的 y_center
                source_idx=cur.source_idx,
            )
        else:
            merged.append(cur)
            cur = p
    
    merged.append(cur)
    return merged


def to_jsonl(pieces: List[HighlightPiece], out_path: str):
    with open(out_path, "w", encoding="utf-8") as f:
        for p in pieces:
            rec = {
                "page": p.page,
                "source_idx": p.source_idx,
                "snippet": p.snippet,
            }
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def filter_pieces(pieces: List[HighlightPiece]) -> List[HighlightPiece]:
    """
    过滤掉页码 <= 2 的记录，以及 snippet 单词个数 <= 2 的记录。
    """
    filtered = []
    for p in pieces:
        # 过滤页码 <= 2
        if p.page <= 2:
            continue
        # 过滤单词数 <= 2
        word_count = len(p.snippet.split())
        if word_count <= 2:
            continue
        filtered.append(p)
    return filtered


def to_grouped_json(pieces: List[HighlightPiece], out_path: str):
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for p in pieces:
        key = str(p.source_idx) if p.source_idx is not None else "None"
        grouped.setdefault(key, []).append(
            {
                "page": p.page,
                "snippet": p.snippet,
            }
        )

    # stable ordering
    for k in grouped:
        grouped[k] = sorted(grouped[k], key=lambda r: r["page"])

    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(grouped, f, ensure_ascii=False, indent=2)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pdf", default='turtin.pdf', help="Turnitin PDF report")
    ap.add_argument("-o", "--out", default="highlights.jsonl", help="Output JSONL file")
    ap.add_argument("--grouped-json", default=None, help="Optional grouped JSON output path")
    ap.add_argument("--badge-x-max", type=float, default=140.0, help="Left-band max x for badge numbers")
    ap.add_argument("--min-snippet-len", type=int, default=6, help="Min snippet length to keep")
    ap.add_argument("--no-merge", action="store_true", help="Disable merging neighbor highlight pieces")
    args = ap.parse_args()

    pieces = extract_highlight_snippets(
        args.pdf,
        badge_x_max=args.badge_x_max,
        min_snippet_len=args.min_snippet_len,
        merge=(not args.no_merge),
    )

    # 合并连续相同 source_idx 的项
    original_count = len(pieces)
    pieces = merge_consecutive_same_source(pieces)
    merged_count = original_count - len(pieces)
    if merged_count > 0:
        print(f"Merged {merged_count} consecutive records with same source_idx")

    # 过滤掉页码 <= 2 的记录，以及 snippet 单词个数 <= 2 的记录
    before_filter_count = len(pieces)
    pieces = filter_pieces(pieces)
    filtered_count = before_filter_count - len(pieces)
    if filtered_count > 0:
        print(f"Filtered out {filtered_count} records (page <= 2 or word count <= 2)")

    to_jsonl(pieces, args.out)
    print(f"Wrote {len(pieces)} highlight records -> {args.out}")

    if args.grouped_json:
        to_grouped_json(pieces, args.grouped_json)
        print(f"Wrote grouped json -> {args.grouped_json}")


if __name__ == "__main__":
    main()
