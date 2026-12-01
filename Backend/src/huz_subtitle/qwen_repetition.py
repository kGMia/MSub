"""Bounded repetition suspicion for retrying Qwen audio, never text deduplication."""


def has_phrase_loop(text: str) -> bool:
    # Ignore formatting and detect runaway single-char, short-phrase (2-3 chars,
    # common in Chinese AED loops), or longer phrase loops in linear time per
    # candidate period without regex backtracking.
    chars = [c.lower() for c in text[-8192:] if c.isalnum()][-4096:]
    n = len(chars)
    if n < 8:
        return False
    # Single-character runaway loop (e.g. 8+ identical characters in a row).
    run = 0
    for index in range(1, n):
        run = run + 1 if chars[index] == chars[index - 1] else 0
        if run >= 7:
            return True
    for width in range(2, min(80, n // 4) + 1):
        run = 0
        if width == 2:
            needed = 8  # >=5 consecutive copies (10 chars)
        elif width == 3:
            needed = 9  # >=4 consecutive copies (12 chars)
        else:
            needed = max(3 * width, 24 - width)
        for index in range(width, n):
            run = run + 1 if chars[index] == chars[index - width] else 0
            if run >= needed:
                return True
    return False


def accept_retry(text: str) -> bool:
    return bool(text.strip()) and not has_phrase_loop(text)
