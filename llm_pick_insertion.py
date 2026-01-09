#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import argparse
import asyncio
import json
from pathlib import Path
from typing import Dict, Any, List, Optional
from openai import AsyncOpenAI
from google import genai
from google.genai import types
import httpx
import os
import traceback
from logging import getLogger
logger = getLogger(__name__)

import dotenv
dotenv.load_dotenv()

# 初始化OpenAI客户端
openai_aclient = AsyncOpenAI(
    api_key=os.getenv('OPENAI_API_KEY'),
    timeout=httpx.Timeout(300.0, read=300.0),
    max_retries=2
)
gemini_client = genai.Client(api_key=os.getenv('GEMINI_API_KEY'))

PROMPT_TEMPLATE = """You are helping insert citations into LaTeX without modifying wording.

Task:
Given a Turnitin highlight snippet and a candidate LaTeX excerpt, decide the best place to insert a citation command for the provided bibkey.

Rules:
- Do NOT rewrite or delete any text.
- Prefer inserting right after the borrowed claim or sentence segment that corresponds to the highlight snippet.
- If the borrowed content is a whole sentence, insert before the sentence-ending punctuation.
- If it is a clause within a sentence, insert right after that clause.
- Output MUST be valid JSON matching the schema below, with an anchor substring that appears in the excerpt.
- Use plain text in anchor (do not include LaTeX commands).
- The snippets are detected from Turnitin pdf report, so there might be some misreadings in the snippet, so you need to be careful to find the correct anchor.

Json Schema:
{{
  "anchor": "<substring from the latex excerpt, plain text only. The citation command will be inserted after this substring>",
  "confidence": <0..1>
}}

Inputs:
HIGHLIGHT_SNIPPET: {snippet}
LATEX_EXCERPT:
{excerpt}
"""


def load_jsonl(path: str) -> List[Dict[str, Any]]:
    items = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            items.append(json.loads(line))
    return items


async def call_llm(prompt: str, model: str) -> Optional[Dict[str, Any]]:
    """
    Call LLM and return parsed JSON response.
    Returns None on error.
    """
    request_params = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.1,
        "max_tokens": 8192
    }
    try:
        if model.startswith('gpt'):
            if model == 'gpt-5':
                request_params['max_completion_tokens'] = request_params['max_tokens']
                del request_params['max_tokens']
                del request_params['temperature']
            response = await openai_aclient.beta.chat.completions.parse(**request_params)
            content = response.choices[0].message.content
            content = json.loads(content)
        elif model.startswith('gemini'):
            response = await gemini_client.aio.models.generate_content(
                model=model,
                contents=[prompt],
                config=types.GenerateContentConfig(
                    response_mime_type='application/json',
                )
            )
            content = json.loads(response.text)
        else:
            logger.error(f"Unsupported model: {model}")
            return None

        return content

    except Exception as e:
        logger.error(f"调用AI API失败: {e}")
        return None


async def process_single_row(
    r: Dict[str, Any],
    model: str,
    semaphore: asyncio.Semaphore,
    min_score: float
) -> Optional[Dict[str, Any]]:
    """处理单行数据，使用 semaphore 控制并发"""
    if not r.get("candidates"):
        return None
    
    best = r["candidates"][0]
    if best["score"] < min_score:
        return None

    bibkey = r.get("bibkey")
    if not bibkey:
        return None  # no bibkey -> can't insert

    excerpt = best["preview_raw"]
    snippet = r["snippet"]
    prompt = PROMPT_TEMPLATE.format(snippet=snippet, excerpt=excerpt)

    # 使用 semaphore 控制并发数
    async with semaphore:
        # LLM decision
        decision = await call_llm(prompt, model)
        
        if decision is None:
            logger.warning(f"Failed to get decision for snippet: {snippet[:50]}...")
            return None

        out_rec = {
            "filename": best.get("filename") or r.get("filename"),
            "start_line": best["start_line"],
            "end_line": best["end_line"],
            "bibkey": bibkey,
            "source_idx": r.get("source_idx"),
            "decision": decision,
        }
        return out_rec


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--candidates", required=True, help="candidates.jsonl")
    ap.add_argument("-o", "--out", default="decisions.jsonl", help="decisions.jsonl to write")
    ap.add_argument("--min-score", type=float, default=25.0, help="only process candidates with best score >= this")
    ap.add_argument("--model", type=str, default="gpt-5", help="LLM model to use")
    ap.add_argument("--concurrency", type=int, default=20, help="Maximum number of concurrent LLM calls")
    args = ap.parse_args()

    rows = load_jsonl(args.candidates)
    total_rows = len(rows)
    
    print(f"开始处理 {total_rows} 条记录，并发数: {args.concurrency}，模型: {args.model}")

    # 创建 semaphore 控制并发数
    semaphore = asyncio.Semaphore(args.concurrency)

    # 创建所有任务
    tasks = [
        process_single_row(r, args.model, semaphore, args.min_score)
        for r in rows
    ]

    # 使用 asyncio.as_completed 来实时处理完成的任务并显示进度
    out_lines = []
    error_count = 0
    skipped_count = 0
    completed_count = 0
    
    for coro in asyncio.as_completed(tasks):
        try:
            result = await coro
            completed_count += 1
            
            if result is not None:
                out_lines.append(result)
            else:
                skipped_count += 1
            
            # 实时更新进度
            percent = (completed_count * 100 // total_rows) if total_rows > 0 else 0
            print(f"\r进度: {completed_count}/{total_rows} ({percent}%) - 成功: {len(out_lines)}, 跳过: {skipped_count}, 错误: {error_count}", end="", flush=True)
        except Exception as e:
            logger.error(f"Task failed with exception: {e}")
            traceback.print_exc()
            error_count += 1
            completed_count += 1
            percent = (completed_count * 100 // total_rows) if total_rows > 0 else 0
            print(f"\r进度: {completed_count}/{total_rows} ({percent}%) - 成功: {len(out_lines)}, 跳过: {skipped_count}, 错误: {error_count}", end="", flush=True)

    # 换行，结束进度输出
    print()

    # 写入结果
    with open(args.out, "w", encoding="utf-8") as f:
        for rec in out_lines:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    print(f"完成！成功: {len(out_lines)}, 跳过: {skipped_count}, 错误: {error_count}")
    print(f"已写入 {len(out_lines)} 条决策 -> {args.out}")


if __name__ == "__main__":
    asyncio.run(main())
