"""Zero-dependency post-recognition hotword & Mandarin homophone corrector.

Designed primarily for encoder-decoder ASR engines (such as FireRedASR2-AED)
that do not accept prompt/hotword conditioning during decoding.
"""

from __future__ import annotations

import ctypes
from collections.abc import Iterator
from functools import lru_cache
import re
import sys
import threading

_CF_LOCK = threading.Lock()
_CF_LIB = None
_CF_UTF8 = 0x08000100

_SPLIT_RE = re.compile(r"[\r\n,，;；、\t]+")
_EXPLICIT_RULE_RE = re.compile(r"^(.+?)\s*(?:=>|->|=)\s*(.+)$")
_CJK_ONLY_RE = re.compile(r"^[\u4e00-\u9fff]+$")
_CJK_SPAN_RE = re.compile(r"[\u4e00-\u9fff]+")
_ASCII_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._\-+/#]*$")


def _load_corefoundation():
    global _CF_LIB
    if _CF_LIB is not None:
        return _CF_LIB
    if sys.platform != "darwin":
        return None
    try:
        cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
        cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        cf.CFStringCreateMutableCopy.argtypes = [ctypes.c_void_p, ctypes.c_long, ctypes.c_void_p]
        cf.CFStringCreateMutableCopy.restype = ctypes.c_void_p
        cf.CFStringTransform.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_bool]
        cf.CFStringTransform.restype = ctypes.c_bool
        cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
        cf.CFStringGetCString.restype = ctypes.c_bool
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        _CF_LIB = cf
    except OSError:
        _CF_LIB = None
    return _CF_LIB


@lru_cache(maxsize=8192)
def _char_pinyin(ch: str) -> str:
    """Return tone-stripped lowercase Mandarin pinyin for a single CJK char."""
    cf = _load_corefoundation()
    if cf is not None:
        with _CF_LOCK:
            orig = cf.CFStringCreateWithCString(None, ch.encode("utf-8"), _CF_UTF8)
            if orig:
                mut = cf.CFStringCreateMutableCopy(None, 0, orig)
                tr = cf.CFStringCreateWithCString(None, b"Any-Latin; Latin-ASCII", _CF_UTF8)
                try:
                    if mut and tr:
                        cf.CFStringTransform(mut, None, tr, False)
                        buf = ctypes.create_string_buffer(64)
                        if cf.CFStringGetCString(mut, buf, len(buf), _CF_UTF8):
                            raw = buf.value.decode("utf-8", errors="ignore").strip().lower()
                            cleaned = "".join(c for c in raw if "a" <= c <= "z")
                            if cleaned:
                                return cleaned
                finally:
                    if tr:
                        cf.CFRelease(tr)
                    if mut:
                        cf.CFRelease(mut)
                    cf.CFRelease(orig)
    try:
        from pypinyin import Style, lazy_pinyin  # type: ignore[import-not-found]

        result = lazy_pinyin(ch, style=Style.NORMAL)
        if result:
            return "".join(c for c in result[0].lower() if "a" <= c <= "z")
    except Exception:  # noqa: BLE001
        pass
    return ch


def _fuzzy_pinyin(syllable: str) -> str:
    """Collapse common Mandarin ASR acoustic confusions for >=3-char terms."""
    s = syllable
    if s.startswith(("zh", "ch", "sh")):
        s = s[0] + s[2:]
    if s.startswith("l"):
        s = "n" + s[1:]
    if s.endswith(("ang", "eng", "ing")):
        s = s[:-1]
    return s


def _context_items(context: str) -> Iterator[tuple[str | None, str]]:
    """Yield optional source spelling and target term in the user's order."""
    for raw_item in _SPLIT_RE.split(context):
        token = raw_item.strip()
        if not token:
            continue
        match = _EXPLICIT_RULE_RE.match(token)
        if match:
            src, dst = match.group(1).strip(), match.group(2).strip()
            if src and dst and src != dst:
                yield src, dst
                continue
        yield None, token


def prompt_context(context: str) -> str:
    """Keep misspellings and rule syntax out of the Qwen prompt."""
    return ", ".join(term for _, term in _context_items(context))


def _parse_hotwords(context: str) -> tuple[list[tuple[str, str]], list[str], list[str]]:
    explicit_rules: list[tuple[str, str]] = []
    cjk_terms: list[str] = []
    ascii_terms: list[str] = []
    seen_cjk: set[str] = set()
    seen_ascii: set[str] = set()

    for src, token in _context_items(context):
        if src is not None:
            explicit_rules.append((src, token))
            continue
        if _CJK_ONLY_RE.match(token):
            if 2 <= len(token) <= 16 and token not in seen_cjk:
                seen_cjk.add(token)
                cjk_terms.append(token)
            continue
        if _ASCII_TOKEN_RE.match(token) and len(token) >= 2:
            key = token.lower()
            if key not in seen_ascii:
                seen_ascii.add(key)
                ascii_terms.append(token)

    explicit_rules.sort(key=lambda pair: len(pair[0]), reverse=True)
    cjk_terms.sort(key=len, reverse=True)
    ascii_terms.sort(key=len, reverse=True)
    return explicit_rules, cjk_terms, ascii_terms


def _replace_cjk_homophones(text: str, cjk_terms: list[str]) -> str:
    if not cjk_terms:
        return text

    term_specs: list[tuple[str, tuple[str, ...], tuple[str, ...]]] = []
    for term in cjk_terms:
        exact = tuple(_char_pinyin(ch) for ch in term)
        fuzzy = tuple(_fuzzy_pinyin(py) for py in exact)
        term_specs.append((term, exact, fuzzy))

    def _fix_span(match: re.Match[str]) -> str:
        span = match.group(0)
        n = len(span)
        if n < 2:
            return span
        chars = list(span)
        exact_py = [_char_pinyin(ch) for ch in chars]
        fuzzy_py = [_fuzzy_pinyin(py) for py in exact_py]
        locked = [False] * n

        for term, t_exact, t_fuzzy in term_specs:
            m = len(term)
            if m > n:
                continue
            allow_fuzzy = m >= 3
            i = 0
            while i <= n - m:
                if any(locked[i : i + m]):
                    i += 1
                    continue
                window = "".join(chars[i : i + m])
                if window == term:
                    for k in range(i, i + m):
                        locked[k] = True
                    i += m
                    continue
                is_match = tuple(exact_py[i : i + m]) == t_exact
                if not is_match and allow_fuzzy:
                    is_match = tuple(fuzzy_py[i : i + m]) == t_fuzzy
                if is_match:
                    chars[i : i + m] = list(term)
                    exact_py[i : i + m] = list(t_exact)
                    fuzzy_py[i : i + m] = list(t_fuzzy)
                    for k in range(i, i + m):
                        locked[k] = True
                    i += m
                else:
                    i += 1
        return "".join(chars)

    return _CJK_SPAN_RE.sub(_fix_span, text)


def _replace_ascii_terms(text: str, ascii_terms: list[str]) -> str:
    result = text
    for term in ascii_terms:
        parts = re.findall(
            r"[A-Z]+(?=[A-Z][a-z]|[^A-Za-z]|$)|[A-Z]?[a-z]+|[0-9]+|[^A-Za-z0-9\s]+",
            term,
        )
        if not parts:
            continue
        pattern_body = r"\s*".join(re.escape(part) for part in parts)
        pattern = re.compile(rf"(?<![A-Za-z0-9]){pattern_body}(?![A-Za-z0-9])", re.IGNORECASE)
        result = pattern.sub(term, result)
    return result


def apply_hotword_correction(text: str, context: str | None, *, explicit_only: bool = False) -> str:
    """Apply explicit rules, Mandarin homophone correction, and ASCII term casing."""
    if not text or not context or not context.strip():
        return text
    explicit_rules, cjk_terms, ascii_terms = _parse_hotwords(context)
    updated = text
    for src, dst in explicit_rules:
        if src in updated:
            updated = updated.replace(src, dst)
    if explicit_only:
        return updated
    if cjk_terms:
        updated = _replace_cjk_homophones(updated, cjk_terms)
    if ascii_terms:
        updated = _replace_ascii_terms(updated, ascii_terms)
    return updated
