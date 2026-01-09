import csv
import json
import re
import time
from urllib.parse import urlparse
import warnings

import requests
import fitz  # PyMuPDF

# 禁用 SSL 警告（当使用 verify=False 时）
try:
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except ImportError:
    pass


DOI_RE = re.compile(r"(10\.\d{4,9}/[-._;()/:A-Z0-9]+)", re.I)

UA = "bibtex-bot/1.0 (mailto:your_email@example.com)"  # 建议改成你邮箱
CROSSREF_WORKS = "https://api.crossref.org/works"


def norm_doi(s: str) -> str | None:
    if not s:
        return None
    m = DOI_RE.search(s)
    if not m:
        return None
    doi = m.group(1).rstrip(").,;]}")
    return doi.lower()


def fetch_bibtex_from_doi(doi: str, timeout=20) -> str | None:
    """
    用 Crossref content negotiation 直接拿 BibTeX（最稳）
    """
    try:
        url = f"https://doi.org/{doi}"
        headers = {
            "Accept": "application/x-bibtex",
            "User-Agent": UA,
        }
        r = requests.get(url, headers=headers, timeout=timeout, allow_redirects=True, verify=True)
        if r.status_code == 200 and r.text.strip().startswith("@"):
            return r.text.strip()
    except requests.exceptions.SSLError:
        # SSL 证书验证失败，尝试不验证证书（不安全但能继续）
        try:
            r = requests.get(url, headers=headers, timeout=timeout, allow_redirects=True, verify=False)
            if r.status_code == 200 and r.text.strip().startswith("@"):
                return r.text.strip()
        except Exception:
            pass
    except Exception:
        pass
    return None


def fetch_citeproc_json_from_doi(doi: str, timeout=20) -> dict | None:
    """
    有时候 bibtex negotiation 失败，退化为拿 citeproc json 再手拼 BibTeX
    """
    try:
        url = f"https://doi.org/{doi}"
        headers = {
            "Accept": "application/vnd.citationstyles.csl+json",
            "User-Agent": UA,
        }
        r = requests.get(url, headers=headers, timeout=timeout, allow_redirects=True, verify=True)
        if r.status_code == 200:
            return r.json()
    except requests.exceptions.SSLError:
        # SSL 证书验证失败，尝试不验证证书
        try:
            r = requests.get(url, headers=headers, timeout=timeout, allow_redirects=True, verify=False)
            if r.status_code == 200:
                return r.json()
        except Exception:
            pass
    except Exception:
        pass
    return None


def crossref_search_by_biblio(query: str, rows=3, timeout=20) -> list[dict]:
    """
    Crossref 模糊检索（给没 DOI 的 PDF 用）
    """
    try:
        params = {"query.bibliographic": query, "rows": rows}
        headers = {"User-Agent": UA}
        r = requests.get(CROSSREF_WORKS, params=params, headers=headers, timeout=timeout, verify=True)
        if r.status_code != 200:
            return []
        data = r.json()
        return data.get("message", {}).get("items", []) or []
    except Exception:
        return []


def safe_key_from_bibtex(bibtex: str, fallback: str) -> str:
    """
    取 bibtex 里的 citekey；取不到就给个 fallback key
    """
    m = re.match(r"@\w+\{([^,]+),", bibtex.strip())
    if m:
        return m.group(1).strip()
    return fallback


def fix_pages_encoding(text: str) -> str:
    """
    修复 pages 字段的编码问题，将特殊字符转换为标准连字符
    """
    if not text:
        return text
    # 将各种 em dash、en dash 等转换为标准连字符
    # â€" 是 em dash (—) 的错误编码
    # â€" 是 en dash (–) 的错误编码
    #text = text.replace("â€“", "--")  # em dash
    text = text.replace("â€“", "-")   # en dash
    text = text.replace("—", "--")    # em dash (正确编码)
    text = text.replace("–", "-")      # en dash (正确编码)
    text = text.replace("−", "-")      # minus sign
    return text


def fix_bibtex_citekey(bibtex: str, index: str, doi: str | None = None) -> str:
    """
    修复 BibTeX 中的 citekey，如果只是年份或太简单，生成更好的 key
    """
    m = re.match(r"(@\w+\{)([^,]+)(,)", bibtex.strip())
    if not m:
        return bibtex
    
    entry_type = m.group(1)  # @article{
    old_key = m.group(2).strip()
    comma = m.group(3)  # ,
    
    # 如果 key 只是年份（4位数字），或者太短，需要修复
    if re.match(r"^\d{4}$", old_key) or len(old_key) < 3:
        # 尝试从 BibTeX 中提取作者和年份来生成更好的 key
        author_match = re.search(r"author\s*=\s*\{([^}]+)\}", bibtex, re.IGNORECASE)
        year_match = re.search(r"year\s*=\s*\{(\d{4})\}", bibtex, re.IGNORECASE)
        
        if author_match:
            # 取第一个作者的姓
            author = author_match.group(1).split(" and ")[0].split(",")[0].strip()
            # 清理作者名，只保留字母数字
            author = re.sub(r"[^a-zA-Z0-9]", "", author)
            if author and len(author) > 0:
                year = year_match.group(1) if year_match else ""
                new_key = f"{author}_{year}" if year else f"{author}_{index}"
            else:
                new_key = f"ref{index}"
        elif doi:
            # 用 DOI 生成 key
            new_key = f"doi_{doi.replace('/', '_').replace('.', '_')[:30]}"
        else:
            new_key = f"ref{index}"
        
        # 替换 citekey
        return bibtex.replace(f"{entry_type}{old_key}{comma}", f"{entry_type}{new_key}{comma}", 1)
    
    return bibtex


def fix_bibtex_pages(bibtex: str) -> str:
    """
    修复 BibTeX 中 pages 字段的编码问题
    """
    # 匹配 pages = {...} 或 pages = "..." 等格式
    def replace_pages(match):
        pages_content = match.group(1)
        fixed = fix_pages_encoding(pages_content)
        return f"pages = {{{fixed}}}"
    
    # 匹配 pages 字段（支持大括号和引号）
    bibtex = re.sub(
        r'pages\s*=\s*\{([^}]+)\}',
        replace_pages,
        bibtex,
        flags=re.IGNORECASE
    )
    
    return bibtex


def make_fallback_key(index: str, url: str) -> str:
    host = urlparse(url).netloc.replace("www.", "").replace(".", "_")
    return f"src{index}_{host}"


def pdf_sniff_title_and_doi(pdf_url: str, timeout=30) -> tuple[str | None, str | None]:
    """
    下载 PDF（到内存）抓首页文字，粗略提取标题和 DOI
    """
    try:
        headers = {"User-Agent": UA}
        r = requests.get(pdf_url, headers=headers, timeout=timeout, verify=True)
        if r.status_code != 200:
            return None, None
    except requests.exceptions.SSLError:
        # SSL 证书验证失败，尝试不验证证书
        try:
            r = requests.get(pdf_url, headers=headers, timeout=timeout, verify=False)
            if r.status_code != 200:
                return None, None
        except Exception as e:
            return None, None
    except Exception as e:
        return None, None

    try:
        doc = fitz.open(stream=r.content, filetype="pdf")
        if len(doc) == 0:
            return None, None

        text = doc[0].get_text("text") or ""
        doc.close()

        doi = norm_doi(text)

        # 简单抓标题：取前 20 行里最长的一行（很粗暴但常见可用）
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        head = lines[:30]
        title = None
        if head:
            title = max(head, key=len)
            # 太短/太像页眉就丢掉
            if len(title) < 25:
                title = None

        return title, doi
    except Exception:
        return None, None


def build_misc_bibtex(index: str, title: str | None, url: str) -> str:
    key = make_fallback_key(index, url)
    title_field = title or url
    return (
        f"@misc{{{key},\n"
        f"  title = {{{title_field}}},\n"
        f"  url = {{{url}}},\n"
        f"  note = {{Accessed: \\today}},\n"
        f"}}"
    )


def process_row(index: str, visible_text: str, url: str) -> tuple[str, str]:
    """
    处理一行，返回 (bibtex, status_message)
    """
    try:
        # 1) 先直接从 url/visible_text 里抠 DOI
        doi = norm_doi(url) or norm_doi(visible_text)

        # 2) DOI -> 直接拿 BibTeX
        if doi:
            print(f"    [索引 {index}] 找到 DOI: {doi}，尝试通过 DOI Content Negotiation 获取...")
            bib = fetch_bibtex_from_doi(doi)
            if bib:
                # 修复 pages 编码和 citekey
                bib = fix_bibtex_pages(bib)
                bib = fix_bibtex_citekey(bib, index, doi)
                return bib, f"✓ 通过 DOI Content Negotiation 成功获取 (DOI: {doi})"

            # 3) 退化：citeproc json -> 再生成简易 bibtex
            print(f"    [索引 {index}] DOI Content Negotiation 失败，尝试通过 citeproc JSON 生成...")
            csl = fetch_citeproc_json_from_doi(doi)
            if csl:
                # 生成一个够用的 @article（字段不追求完美，但能跑 APA）
                author = csl.get("author", [])
                year = None
                issued = csl.get("issued", {}).get("date-parts", [])
                if issued and issued[0]:
                    year = issued[0][0]
                title = csl.get("title")
                container = csl.get("container-title")
                volume = csl.get("volume")
                issue = csl.get("issue")
                page = csl.get("page")
                key = f"doi_{doi.replace('/', '_')}"
                # authors: "Last, First and Last, First"
                authors = []
                for a in author:
                    family = a.get("family")
                    given = a.get("given")
                    if family and given:
                        authors.append(f"{family}, {given}")
                    elif family:
                        authors.append(family)
                author_field = " and ".join(authors) if authors else None

                lines = [f"@article{{{key},"]
                if author_field:
                    lines.append(f"  author = {{{author_field}}},")
                if title:
                    lines.append(f"  title = {{{title}}},")
                if container:
                    lines.append(f"  journal = {{{container}}},")
                if year:
                    lines.append(f"  year = {{{year}}},")
                if volume:
                    lines.append(f"  volume = {{{volume}}},")
                if issue:
                    lines.append(f"  number = {{{issue}}},")
                if page:
                    # 修复 pages 编码
                    fixed_page = fix_pages_encoding(page)
                    lines.append(f"  pages = {{{fixed_page}}},")
                lines.append(f"  doi = {{{doi}}},")
                lines.append("}")
                bibtex = "\n".join(lines)
                return bibtex, f"✓ 通过 citeproc JSON 生成 BibTeX (DOI: {doi})"

        # 4) 没 DOI：如果是 pdf，先嗅探标题/doi，再 Crossref 搜
        if url.lower().endswith(".pdf"):
            print(f"    [索引 {index}] PDF 文件，尝试从 PDF 中提取 DOI 和标题...")
            title, doi2 = pdf_sniff_title_and_doi(url)
            if title is None and doi2 is None:
                print(f"    [索引 {index}] ⚠ PDF 下载或解析失败（可能是 SSL 证书问题或网络错误）")
            if doi2:
                print(f"    [索引 {index}] 从 PDF 中提取到 DOI: {doi2}，尝试获取 BibTeX...")
                bib = fetch_bibtex_from_doi(doi2)
                if bib:
                    # 修复 pages 编码和 citekey
                    bib = fix_bibtex_pages(bib)
                    bib = fix_bibtex_citekey(bib, index, doi2)
                    return bib, f"✓ 从 PDF 提取 DOI 成功获取 (DOI: {doi2})"
            if title:
                print(f"    [索引 {index}] 从 PDF 提取到标题: {title[:60]}...，尝试 Crossref 模糊检索...")
                items = crossref_search_by_biblio(title)
                for it in items:
                    doi3 = it.get("DOI")
                    if doi3:
                        print(f"    [索引 {index}] Crossref 找到匹配 DOI: {doi3}，尝试获取...")
                        bib = fetch_bibtex_from_doi(doi3)
                        if bib:
                            # 修复 pages 编码和 citekey
                            bib = fix_bibtex_pages(bib)
                            bib = fix_bibtex_citekey(bib, index, doi3)
                            return bib, f"✓ 通过 Crossref 模糊检索成功匹配 (DOI: {doi3})"
                # 找不到就用 @misc
                print(f"    [索引 {index}] Crossref 未找到匹配，生成 @misc 条目...")
                return build_misc_bibtex(index, title, url), f"⚠ 生成 @misc 条目（PDF 标题: {title[:50]}...）"
            else:
                print(f"    [索引 {index}] 无法从 PDF 提取标题，生成 @misc 条目...")
                return build_misc_bibtex(index, None, url), "⚠ 生成 @misc 条目（无法提取 PDF 信息）"

        # 5) 普通网页：拿 visible_text 当 query 去 Crossref 试试，失败就 @misc
        q = visible_text.strip().strip('"')
        if q and len(q) >= 10:
            print(f"    [索引 {index}] 普通网页，尝试用文本内容进行 Crossref 检索: {q[:50]}...")
            items = crossref_search_by_biblio(q)
            for it in items:
                doi4 = it.get("DOI")
                if doi4:
                    print(f"    [索引 {index}] Crossref 找到匹配 DOI: {doi4}，尝试获取...")
                    bib = fetch_bibtex_from_doi(doi4)
                    if bib:
                        # 修复 pages 编码和 citekey
                        bib = fix_bibtex_pages(bib)
                        bib = fix_bibtex_citekey(bib, index, doi4)
                        return bib, f"✓ 通过 Crossref 文本检索成功匹配 (DOI: {doi4})"
            print(f"    [索引 {index}] Crossref 未找到匹配，生成 @misc 条目...")
            return build_misc_bibtex(index, None, url), f"⚠ 生成 @misc 条目（网页: {url[:50]}...）"

        print(f"    [索引 {index}] 无法处理，生成基础 @misc 条目...")
        return build_misc_bibtex(index, None, url), f"⚠ 生成基础 @misc 条目（URL: {url[:50]}...）"
    except Exception as e:
        # 任何未预期的错误，都生成一个 @misc 条目，确保程序继续运行
        error_msg = str(e)[:100]  # 截断错误信息
        print(f"    [索引 {index}] ✗ 处理过程中发生错误: {error_msg}...")
        return build_misc_bibtex(index, None, url), f"✗ 处理失败，生成基础 @misc 条目（错误: {type(e).__name__}）"


def csv_to_bib(csv_path: str, out_bib: str = "refs.bib"):
    print(f"\n{'='*70}")
    print(f"开始处理 CSV 文件: {csv_path}")
    print(f"{'='*70}\n")
    
    # 先统计总行数
    total_rows = 0
    with open(csv_path, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            url = (row.get("url") or "").strip()
            if url:
                total_rows += 1
    
    print(f"总共需要处理 {total_rows} 条记录\n")
    
    entries = []
    index_to_key = {}  # 存储序号到 citekey 的映射
    status_counts = {
        "DOI Content Negotiation": 0,
        "citeproc JSON": 0,
        "PDF 提取 DOI": 0,
        "Crossref 模糊检索": 0,
        "Crossref 文本检索": 0,
        "@misc 条目": 0,
        "处理失败": 0,
    }
    
    current = 0
    error_count = 0
    with open(csv_path, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            idx = str(row.get("index") or "").strip() or "NA"
            visible = (row.get("visible_text") or "").strip()
            url = (row.get("url") or "").strip()
            if not url:
                continue

            current += 1
            print(f"[{current}/{total_rows}] 处理索引 {idx}: {url[:60]}...")
            
            try:
                bib, status = process_row(idx, visible, url)
                entries.append(bib)
                
                # 提取 citekey 并记录映射
                citekey = safe_key_from_bibtex(bib, f"ref{idx}")
                index_to_key[idx] = citekey
                
                # 统计状态
                if "DOI Content Negotiation" in status:
                    status_counts["DOI Content Negotiation"] += 1
                elif "citeproc JSON" in status:
                    status_counts["citeproc JSON"] += 1
                elif "PDF 提取 DOI" in status:
                    status_counts["PDF 提取 DOI"] += 1
                elif "Crossref 模糊检索" in status:
                    status_counts["Crossref 模糊检索"] += 1
                elif "Crossref 文本检索" in status:
                    status_counts["Crossref 文本检索"] += 1
                elif "处理失败" in status:
                    status_counts["处理失败"] += 1
                    error_count += 1
                elif "@misc" in status:
                    status_counts["@misc 条目"] += 1
                
                print(f"  {status}\n")
            except Exception as e:
                # 最后的保险：如果 process_row 本身也出错了，至少生成一个条目
                error_count += 1
                status_counts["处理失败"] += 1
                print(f"  ✗ 处理失败: {type(e).__name__}: {str(e)[:100]}...")
                print(f"  ⚠ 生成基础 @misc 条目作为后备方案\n")
                fallback_bib = build_misc_bibtex(idx, None, url)
                entries.append(fallback_bib)
                # 记录 fallback 的 citekey
                citekey = safe_key_from_bibtex(fallback_bib, f"ref{idx}")
                index_to_key[idx] = citekey

            # 别把 Crossref/DOI 打爆了，礼貌一点
            time.sleep(0.8)

    print(f"\n{'='*70}")
    print("处理完成，开始修复和去重...")
    print(f"{'='*70}\n")
    
    # 确保所有条目都修复了 pages 字段
    entries = [fix_bibtex_pages(bib) for bib in entries]
    
    # 去重：按 citekey 去重
    seen = set()
    unique = []
    for bib in entries:
        key = safe_key_from_bibtex(bib, bib[:40])
        if key in seen:
            continue
        seen.add(key)
        unique.append(bib)

    with open(out_bib, "w", encoding="utf-8") as f:
        f.write("\n\n".join(unique) + "\n")

    # 保存序号到 citekey 的映射
    mapping_file = out_bib.replace(".bib", "_mapping.json")
    with open(mapping_file, "w", encoding="utf-8") as f:
        json.dump(index_to_key, f, ensure_ascii=False, indent=2)

    print(f"\n{'='*70}")
    print("处理统计:")
    print(f"{'='*70}")
    print(f"  总记录数: {total_rows}")
    print(f"  去重后条目数: {len(unique)}")
    print(f"  重复条目数: {len(entries) - len(unique)}")
    if error_count > 0:
        print(f"  处理失败数: {error_count} (已生成后备 @misc 条目)")
    print(f"\n  处理方法统计:")
    for method, count in status_counts.items():
        if count > 0:
            print(f"    {method}: {count}")
    print(f"\n  输出文件:")
    print(f"    BibTeX: {out_bib}")
    print(f"    映射文件: {mapping_file}")
    print(f"{'='*70}\n")


if __name__ == "__main__":
    # 你导出的那个 CSV（index, visible_text, url, page）
    csv_to_bib("top_sources_links.csv", "refs.bib")
