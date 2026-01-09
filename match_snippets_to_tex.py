#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import argparse
import json
import re
from pathlib import Path
from typing import List, Dict, Any, Tuple

from rapidfuzz import fuzz


COMMENT_RE = re.compile(r"(?<!\\)%.*$")  # unescaped % comments
INPUT_RE = re.compile(r"\\(?:input|include)\s*\{([^}]+)\}")  # \input{...} or \include{...}


def extract_input_files(main_tex_path: Path) -> List[Path]:
    """
    从主 tex 文件中提取所有的 \input{...} 和 \include{...} 命令。
    返回子文件的 Path 列表。
    """
    main_dir = main_tex_path.parent
    content = main_tex_path.read_text(encoding="utf-8")
    
    # 移除注释，避免匹配到注释中的命令
    content_no_comments = COMMENT_RE.sub("", content)
    
    input_files = []
    for match in INPUT_RE.finditer(content_no_comments):
        file_name = match.group(1).strip()
        # 如果文件名没有扩展名，默认添加 .tex
        if not file_name.endswith((".tex", ".TEX")):
            file_name += ".tex"
        
        input_path = main_dir / file_name
        if input_path.exists():
            input_files.append(input_path)
        else:
            print(f"Warning: input file not found: {input_path}")
    
    return input_files


def load_jsonl(path: str) -> List[Dict[str, Any]]:
    items = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            items.append(json.loads(line))
    return items


def tex_clean_line(line: str) -> str:
    # remove comments
    line = COMMENT_RE.sub("", line)

    # drop citations and refs (keep surrounding text)
    line = re.sub(r"\\cite[t|p]?\s*\{[^}]*\}", "", line)
    line = re.sub(r"\\parencite\s*\{[^}]*\}", "", line)
    line = re.sub(r"\\textcite\s*\{[^}]*\}", "", line)
    line = re.sub(r"\\ref\s*\{[^}]*\}", "", line)
    line = re.sub(r"\\label\s*\{[^}]*\}", "", line)

    # keep titles for structure commands
    line = re.sub(r"\\(section|subsection|subsubsection|paragraph|subparagraph)\*?\{([^}]*)\}", r"\2", line)

    # remove most TeX commands but keep their argument content if present
    # e.g. \textbf{hello} -> hello
    line = re.sub(r"\\[a-zA-Z]+\*?\{([^}]*)\}", r"\1", line)
    # remove remaining commands like \emph, \alpha etc
    line = re.sub(r"\\[a-zA-Z]+\*?", "", line)

    # normalize whitespace
    line = re.sub(r"\s+", " ", line).strip()
    return line


def build_windows(clean_lines: List[str], raw_lines: List[str], filename: str, win_lines: int = 12, stride: int = 3):
    """
    Build sliding windows of multiple lines for matching.
    Returns list of dicts with:
      - start_line (1-based)
      - end_line
      - text (clean)
      - preview_raw (raw snippet)
      - filename (source file name)
    """
    windows = []
    n = len(clean_lines)

    for start in range(0, n, stride):
        end = min(n, start + win_lines)
        chunk = " ".join([clean_lines[i] for i in range(start, end) if clean_lines[i]])
        chunk = re.sub(r"\s+", " ", chunk).strip()
        if len(chunk) < 30:
            continue

        preview_raw = "".join(raw_lines[start:end]).rstrip("\n")
        windows.append({
            "start_line": start + 1,
            "end_line": end,
            "text": chunk,
            "preview_raw": preview_raw,
            "filename": filename,
        })

        if end == n:
            break

    return windows


def score_snippet(snippet: str, window_text: str) -> float:
    """
    Combine multiple fuzzy scores for stability.
    """
    s = snippet.strip()
    if not s:
        return 0.0

    # token_set handles word order differences; partial_ratio handles containment
    a = fuzz.token_set_ratio(s, window_text)
    b = fuzz.partial_ratio(s, window_text)
    # weighted
    return 0.65 * a + 0.35 * b


def split_sentences(text: str) -> List[Tuple[str, int, int]]:
    """
    将文本分割成句子，返回 [(sentence, start_pos, end_pos), ...]
    句子边界：. ! ? 后跟空格、换行或文本结尾
    注意：简单实现，不处理复杂的缩写情况
    """
    sentences = []
    if not text.strip():
        return sentences
    
    # 匹配句子结尾：. ! ? 后跟空格、换行或文本结尾
    # 使用 lookahead 来包含分隔符
    pattern = r'([.!?]+)(?:\s+|$)'
    
    last_end = 0
    for match in re.finditer(pattern, text):
        end_pos = match.end()
        sentence = text[last_end:end_pos].strip()
        if sentence:
            sentences.append((sentence, last_end, end_pos))
        last_end = end_pos
    
    # 添加最后一句（如果有，且没有被上面的模式匹配）
    if last_end < len(text):
        remaining = text[last_end:].strip()
        if remaining:
            sentences.append((remaining, last_end, len(text)))
    
    # 如果没有找到句子分隔符，整个文本作为一个句子
    if not sentences:
        sentences.append((text.strip(), 0, len(text)))
    
    return sentences


def extract_sentence_context(
    snippet: str, 
    window_text: str, 
    raw_text: str
) -> Tuple[str, str]:
    """
    在窗口文本中找到最匹配的句子，并提取该句子 + 前后各一句。
    返回 (extracted_text, raw_extracted)
    """
    # 分割窗口文本为句子
    sentences = split_sentences(window_text)
    
    if not sentences or len(sentences) == 0:
        # 如果没有句子，返回整个窗口（但限制长度）
        max_len = 5000
        if len(window_text) > max_len:
            return window_text[:max_len] + "...", raw_text[:max_len * 2] + "..."
        return window_text, raw_text
    
    # 找到最匹配的句子
    best_sent_idx = 0
    best_score = 0.0
    
    for idx, (sent, _, _) in enumerate(sentences):
        score = score_snippet(snippet, sent)
        if score > best_score:
            best_score = score
            best_sent_idx = idx
    
    # 提取目标句子及其前后各一句
    start_idx = max(0, best_sent_idx - 1)
    end_idx = min(len(sentences), best_sent_idx + 2)  # +2 因为 range 是左闭右开
    
    # 提取 clean text
    extracted_sentences = [sentences[i][0] for i in range(start_idx, end_idx)]
    extracted_text = " ".join(extracted_sentences)
    
    # 提取 raw text：基于字符比例估算（因为 clean_text 和 raw_text 结构不同）
    if sentences and len(raw_text) > 0 and len(window_text) > 0:
        # 计算在 clean text 中的字符位置范围
        char_start = sentences[start_idx][1]
        char_end = sentences[end_idx - 1][2]
        
        # 使用字符比例来估算在 raw_text 中的位置
        ratio_start = max(0, char_start / len(window_text))
        ratio_end = min(1, char_end / len(window_text))
        
        raw_start = int(ratio_start * len(raw_text))
        raw_end = int(ratio_end * len(raw_text))
        
        # 尝试在句子边界处截断，使提取更自然
        raw_extracted = raw_text[raw_start:raw_end]
        
        # 如果提取的文本太长，限制长度
        max_raw_len = 10000
        if len(raw_extracted) > max_raw_len:
            # 保留开头，截断结尾
            raw_extracted = raw_extracted[:max_raw_len].rsplit('\n', 1)[0] + "\n..."
        else:
            raw_extracted = raw_extracted.strip()
    else:
        # 如果无法精确提取，限制整个 raw_text 的长度
        max_raw_len = 10000
        if len(raw_text) > max_raw_len:
            raw_extracted = raw_text[:max_raw_len].rsplit('\n', 1)[0] + "\n..."
        else:
            raw_extracted = raw_text
    
    return extracted_text, raw_extracted


def find_topk_windows(snippet: str, windows: List[Dict[str, Any]], k: int = 3) -> List[Dict[str, Any]]:
    scored = []
    for w in windows:
        sc = score_snippet(snippet, w["text"])
        if sc < 40:  # quick prune; tune if needed
            continue
        scored.append((sc, w))

    scored.sort(key=lambda t: t[0], reverse=True)
    top = []
    for sc, w in scored[:k]:
        # 提取句子级别的上下文（匹配的句子 + 前后各一句）
        extracted_text, raw_extracted = extract_sentence_context(
            snippet, w["text"], w["preview_raw"]
        )
        
        top.append({
            "score": round(sc, 2),
            "start_line": w["start_line"],  # 保留原始行号作为参考
            "end_line": w["end_line"],
            "preview_raw": raw_extracted,  # 只包含提取的句子上下文
            "filename": w.get("filename", ""),
        })
    return top


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tex", required=True, help="Your LaTeX manuscript .tex (main file with \\input commands)")
    ap.add_argument("--highlights", default="highlights.jsonl", help="highlights.jsonl produced earlier")
    ap.add_argument("--map", default="refs_mapping.json", help="Optional JSON mapping source_idx -> bibkey")
    ap.add_argument("-o", "--out", default="candidates.jsonl", help="Output JSONL with matching candidates")
    ap.add_argument("--win-lines", type=int, default=12, help="Window size in lines")
    ap.add_argument("--stride", type=int, default=3, help="Sliding stride in lines")
    ap.add_argument("--topk", type=int, default=3, help="Top K windows to keep per snippet")
    args = ap.parse_args()

    main_tex_path = Path(args.tex)
    
    # 从主文件提取所有子文件
    input_files = extract_input_files(main_tex_path)
    
    if not input_files:
        print("Warning: No input files found. Processing main file only.")
        input_files = [main_tex_path]
    else:
        print(f"Found {len(input_files)} input files: {[f.name for f in input_files]}")
    
    # 从所有子文件中构建 windows
    all_windows = []
    for input_file in input_files:
        try:
            raw_lines = input_file.read_text(encoding="utf-8").splitlines(True)
            clean_lines = [tex_clean_line(ln) for ln in raw_lines]
            
            # 使用文件名（相对路径或仅文件名）作为标识
            filename = input_file.name
            windows = build_windows(clean_lines, raw_lines, filename, win_lines=args.win_lines, stride=args.stride)
            all_windows.extend(windows)
            print(f"Processed {input_file.name}: {len(windows)} windows")
        except Exception as e:
            print(f"Error processing {input_file}: {e}")
            continue

    print(f"Total windows: {len(all_windows)}")

    highlights = load_jsonl(args.highlights)

    idx_to_bib = {}
    if args.map:
        idx_to_bib = json.loads(Path(args.map).read_text(encoding="utf-8"))

    with open(args.out, "w", encoding="utf-8") as f:
        for h in highlights:
            snippet = h.get("snippet", "").strip()
            source_idx = h.get("source_idx", None)
            page = h.get("page", None)

            bibkey = None
            if source_idx is not None:
                bibkey = idx_to_bib.get(str(source_idx)) or idx_to_bib.get(int(source_idx), None)

            top = find_topk_windows(snippet, all_windows, k=args.topk)

            rec = {
                "page": page,
                "source_idx": source_idx,
                "bibkey": bibkey,
                "snippet": snippet,
                "candidates": top,
            }
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    print(f"Wrote candidates -> {args.out}")


if __name__ == "__main__":
    main()
