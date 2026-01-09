流程：
- `pdf_to_csv.py`: 读取涉及重复的文献列表，并保存为CSV文件 `top_sources_links.csv`
- `csv_to_bibtex.py`: 读取CSV文件，并生成BibTeX文件 `refs.bib` 和BibTeX索引到citekey的映射文件 `refs_mapping.json`
- `extract_highlight_snippets.py`: 读取PDF文件，并提取高亮片段，产生 `highlights.jsonl` 文件
- `match_snippets_to_tex.py`: 读取高亮片段和TeX文件，并匹配高亮片段到TeX文件，生成 `candidates.jsonl` 文件
- `llm_pick_insertion.py`: 使用LLM选择最佳插入位置，生成 `decisions.jsonl` 文件
- `insert_text_citation.py`: 读取 `decisions.jsonl` 文件，并插入文本到TeX文件，生成 `insertions.log` 文件。这一步不同论文不同引用格式差别较大，建议定制化。其它的基本可以通用。

用法：

```bash
python .\pdf_to_csv.py
python .\csv_to_bibtex.py
python .\extract_highlight_snippets.py
python .\match_snippets_to_tex.py --tex ../elsarticle/elsarticle/ieee.tex
python .\llm_pick_insertion.py
python .\insert_text_citation.py --tex-root ../elsarticle/elsarticle/
```

最终生成更改报告（html）：

```bash
git diff HEAD~ --color-words | ansi2html > diff.html
```