#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import argparse
import json
import re
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple

from rapidfuzz import fuzz
import bibtexparser


# ===============================
# Utils: anchor matching
# ===============================

def normalize_for_anchor(s: str) -> str:
    s = s.lower()
    s = re.sub(r"\s+", "", s)
    s = s.replace("-", "")
    s = s.replace("\u00ad", "")  # soft hyphen
    return s

def build_norm_and_map(raw: str) -> Tuple[str, List[int]]:
    norm = []
    idx_map = []
    for i, ch in enumerate(raw):
        if ch.isspace() or ch in "-\u00ad":
            continue
        norm.append(ch.lower())
        idx_map.append(i)
    return "".join(norm), idx_map

def find_anchor_span(region: str, anchor: str, min_score=80) -> Optional[Tuple[int, int]]:
    norm_region, idx_map = build_norm_and_map(region)
    norm_anchor = normalize_for_anchor(anchor)

    if not norm_anchor:
        return None

    pos = norm_region.find(norm_anchor)
    if pos != -1:
        return idx_map[pos], idx_map[pos + len(norm_anchor) - 1] + 1

    # fuzzy fallback
    best = (-1, None)
    L = len(norm_anchor)
    for i in range(0, max(1, len(norm_region) - L + 1)):
        chunk = norm_region[i:i + int(L * 1.4)]
        sc = fuzz.partial_ratio(norm_anchor, chunk)
        if sc > best[0]:
            best = (sc, i)
            if sc > 97:
                break

    if best[0] < min_score:
        return None

    start = best[1]
    end = min(len(idx_map) - 1, start + L - 1)
    return idx_map[start], idx_map[end] + 1


# ===============================
# BibTeX parsing
# ===============================

def load_bib_database(bib_path: Path) -> Dict[str, Dict[str, Any]]:
    """
    Load BibTeX database from file.
    Compatible with both old and new bibtexparser API.
    """
    # Try new API (bibtexparser 1.x+): bibtexparser.load()
    if hasattr(bibtexparser, 'load'):
        with open(bib_path, 'r', encoding='utf-8') as f:
            db = bibtexparser.load(f)
        # New API: entries is a list of dicts with 'ID' as citekey
        # All field names are lowercase except 'ID' and 'ENTRYTYPE'
        result = {}
        for entry in db.entries:
            citekey = entry.get('ID') or entry.get('id') or entry.get('key')
            if citekey:
                result[citekey] = entry
        return result
    else:
        # Old API (bibtexparser 0.x): bibtexparser.parse_file()
        db = bibtexparser.parse_file(str(bib_path))
        # Old API: entries is a list of objects with .key and .fields
        return {entry.key: entry.fields for entry in db.entries}

def format_author_list(authors_raw: str) -> List[str]:
    """
    "Zang, Y. and Jiang, T. and Lu, Y." -> ["Zang", "Jiang", "Lu"]
    """
    authors = []
    for a in re.split(r"\s+and\s+", authors_raw):
        a = a.strip()
        if a:
            if "," in a:
                surname = a.split(",")[0].strip()
            else:
                surname = a.split()[-1].strip()
            authors.append(surname)
    return authors

def make_apa_in_text(fields: Dict[str, Any]) -> str:
    authors_raw = fields.get("author", "")
    year = fields.get("year", "n.d.")

    surnames = format_author_list(authors_raw)
    if len(surnames) >= 3:
        return f"({surnames[0]} et al., {year})"
    if len(surnames) == 2:
        return f"({surnames[0]} & {surnames[1]}, {year})"
    if len(surnames) == 1:
        return f"({surnames[0]}, {year})"
    return f"(Unknown, {year})"


def make_bibitem(bibkey: str, fields: Dict[str, Any]) -> str:
    """
    Very standard APA-like formatting for thebibliography.
    You can tweak this if journal wants something special.
    """
    authors = fields.get("author", "")
    title = fields.get("title", "").rstrip(".")
    journal = fields.get("journal", "")
    year = fields.get("year", "")
    volume = fields.get("volume", "")
    number = fields.get("number", "")
    pages = fields.get("pages", "")
    doi = fields.get("doi") or fields.get("DOI") or ""

    parts = [authors, f"({year}).", f"{title}."]
    if journal:
        parts.append(journal)
    if volume:
        v = volume
        if number:
            v += f"({number})"
        parts.append(v)
    if pages:
        parts.append(pages)
    if doi:
        parts.append(f"https://doi.org/{doi}")

    body = " ".join(p for p in parts if p)
    return f"\\bibitem{{{bibkey}}}\t{body}"


# ===============================
# File edits
# ===============================

def insert_after_anchor(
    tex_path: Path,
    start_line: int,
    end_line: int,
    anchor: str,
    insert_text: str,
    min_anchor_score=80
) -> bool:
    lines = tex_path.read_text(encoding="utf-8").splitlines(True)
    region = "".join(lines[start_line - 1:end_line])

    span = find_anchor_span(region, anchor, min_anchor_score)
    if not span:
        raise RuntimeError(f"Anchor not found in {tex_path}:{start_line}-{end_line}")

    _, end = span
    if insert_text in region[max(0, end - 60): end + 60]:
        return False

    region_new = region[:end] + " " + insert_text + region[end:]
    lines[start_line - 1:end_line] = [region_new]
    tex_path.write_text("".join(lines), encoding="utf-8")
    return True


def ensure_bibitem(
    bib_tex: Path,
    bibkey: str,
    bibitem: str
) -> bool:
    text = bib_tex.read_text(encoding="utf-8")
    if f"\\bibitem{{{bibkey}}}" in text:
        return False

    idx = text.rfind("\\end{thebibliography}")
    if idx == -1:
        raise RuntimeError("No \\end{thebibliography}")

    new = text[:idx].rstrip() + "\n" + bibitem + "\n\n" + text[idx:]
    bib_tex.write_text(new, encoding="utf-8")
    return True


# ===============================
# Main
# ===============================

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=".") # 这个没用，保留点点
    ap.add_argument("--tex-root", default=".")
    ap.add_argument("--decisions", default="decisions.jsonl")
    ap.add_argument("--bib", default="refs.bib")
    ap.add_argument("--bibliography", default="bibliography.tex")
    ap.add_argument("--min-anchor-score", type=int, default=0.0)
    ap.add_argument("--min-confidence", type=float, default=0.0)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--log", default="insertions.log", help="Log file for successful insertions")
    args = ap.parse_args()

    root = Path(args.root)
    tex_root = Path(args.tex_root)
    decisions = [json.loads(l) for l in (root / args.decisions).read_text(encoding="utf-8").splitlines()]
    bib_db = load_bib_database(root / args.bib)
    bib_tex = tex_root / args.bibliography
    
    # 打开日志文件
    log_path = root / args.log
    log_file = open(log_path, "w", encoding="utf-8")
    log_file.write(f"# Insertion log\n")
    log_file.write(f"# Total decisions: {len(decisions)}\n\n")

    success_count = 0
    for d in decisions:
        conf = d["decision"].get("confidence", 0.0)
        if conf < args.min_confidence:
            continue

        bibkey = d["bibkey"]
        if bibkey not in bib_db:
            print(f"[SKIP] bibkey not in refs.bib: {bibkey}")
            continue

        fields = bib_db[bibkey]
        citation = make_apa_in_text(fields)
        bibitem = make_bibitem(bibkey, fields)

        tex_path = tex_root / d["filename"]
        try:
            if args.dry_run:
                print(f"[DRY] {tex_path} + {citation}")
                log_file.write(f"[DRY] {tex_path} (line {d['start_line']}-{d['end_line']}) + {citation} (bibkey: {bibkey})\n")
            else:
                ok = insert_after_anchor(
                    tex_path,
                    d["start_line"],
                    d["end_line"],
                    d["decision"]["anchor"],
                    citation,
                    args.min_anchor_score
                )
                print(f"[{'OK' if ok else 'SKIP'}] {tex_path} ← {citation}")
                if ok:
                    success_count += 1
                    log_file.write(f"[OK] {tex_path} (line {d['start_line']}-{d['end_line']}) + {citation} (bibkey: {bibkey}, confidence: {conf:.2f})\n")
                    log_file.write(f"  Anchor: \"{d['decision']['anchor'][:100]}...\"\n")
                    log_file.write(f"  Source idx: {d.get('source_idx', 'N/A')}\n\n")
        except Exception as e:
            print(f"[FAIL] {tex_path}: {e}")
            log_file.write(f"[FAIL] {tex_path}: {e}\n\n")
            continue

        try:
            if args.dry_run:
                print(f"[DRY] bibliography add {bibkey}")
            else:
                added = ensure_bibitem(bib_tex, bibkey, bibitem)
                if added:
                    print(f"[ADD] bibliography ← {bibkey}")
                    log_file.write(f"[BIB] Added {bibkey} to bibliography\n")
        except Exception as e:
            print(f"[WARN] bibliography: {e}")
            log_file.write(f"[WARN] bibliography: {e}\n")

    # 写入统计信息并关闭日志文件
    log_file.write(f"\n# Summary: {success_count} successful insertions\n")
    log_file.close()
    
    if args.dry_run:
        print("DRY RUN only, no files written.")
    else:
        print(f"\nLog written to: {log_path}")
        print(f"Total successful insertions: {success_count}")


if __name__ == "__main__":
    main()
