#!/usr/bin/env python3
"""注入计量:只算不注入。

给 hook 用的纯函数模块——把「这一轮到底往上下文里塞了多少东西」变成可记录的数字:
  chars     注入正文字符数(Unicode 码位,按 len() 计)
  cjk_chars 其中 CJK 类字符数
  est_tokens token 估算值(估算,不是精确 tokenize)
  items     注入的记忆条目数

token 估算口径(写清楚,免得被当成精确值):
  口径名 cjk1+other4 —— CJK 类字符按 1 字 ≈ 1 token;其余字符按 4 字符 ≈ 1 token;
  最终向上取整。没有调用任何精确 tokenizer(本机不保证有 tiktoken),
  所以所有 est_tokens 一律是量级估算,只用于「同一口径下的前后对比」。

硬约束:本模块的产物只写进运行时日志/文件,绝不进入注入给模型看的文本。
"""
import math
import re

TOKEN_ESTIMATE_METHOD = "cjk1+other4"

# CJK 统一表意文字、扩展区、假名、中文标点、全角形式:按 1 字 ≈ 1 token 记。
_CJK_RANGES = (
    (0x3040, 0x30FF),   # 平假名 / 片假名
    (0x3400, 0x4DBF),   # 扩展 A
    (0x4E00, 0x9FFF),   # 基本区
    (0xF900, 0xFAFF),   # 兼容表意文字
    (0x3000, 0x303F),   # 中文标点
    (0xFF00, 0xFF65),   # 全角形式
)


def _is_cjk(ch):
    code = ord(ch)
    for low, high in _CJK_RANGES:
        if low <= code <= high:
            return True
    return False


def estimate_tokens(text):
    """按 cjk1+other4 口径估算 token 数(估算,非精确 tokenize)。"""
    if not text:
        return 0
    cjk = 0
    other = 0
    for ch in text:
        if _is_cjk(ch):
            cjk += 1
        else:
            other += 1
    return int(math.ceil(cjk + other / 4.0))


def measure(text, item_count=0, kind=""):
    """把一段注入正文折成可记录的小计量包。

    item_count 注入的记忆条目数;kind 注入类型(resident / related)。
    返回的字典直接进事件日志,字段名固定,便于离线汇总脚本聚合。
    """
    text = text or ""
    return {
        "chars": len(text),
        "cjk_chars": sum(1 for ch in text if _is_cjk(ch)),
        "est_tokens": estimate_tokens(text),
        "token_estimate_method": TOKEN_ESTIMATE_METHOD,
        "items": item_count,
        "kind": kind,
    }


def merge(metrics):
    """把若干计量包合并成一个总量包(字段同名相加,口径字段保留)。"""
    out = {"chars": 0, "cjk_chars": 0, "est_tokens": 0, "items": 0,
           "token_estimate_method": TOKEN_ESTIMATE_METHOD, "kind": ""}
    for m in metrics or []:
        for key in ("chars", "cjk_chars", "est_tokens", "items"):
            out[key] += int(m.get(key, 0) or 0)
        if m.get("kind"):
            out["kind"] = m["kind"]
    return out


_WHITESPACE = re.compile(r"\s+")


def compact(text):
    """给日志用的压缩版正文(单行、截断),只进日志,不进注入。"""
    return _WHITESPACE.sub(" ", text or "")[:200]
