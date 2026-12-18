# language: Python 3.12, file: bot.py, target: Windows 11 / cross-platform
# Discord 解読ボット — auto-detect + multi-decode (強め). Run: python bot.py  (needs DISCORD_TOKEN)

import ast
import base64
import binascii
import codecs
import gzip
import html
import io
import math
import os
import re
import string
import tempfile
import urllib.parse
import zlib
from collections import Counter
from typing import Callable, List, Optional, Tuple

# ---------- scoring ----------

# English letter frequency (approx %) + space bonus heuristic
_EN_FREQ = {
    "e": 12.7, "t": 9.1, "a": 8.2, "o": 7.5, "i": 7.0, "n": 6.7, "s": 6.3,
    "h": 6.1, "r": 6.0, "d": 4.3, "l": 4.0, "c": 2.8, "u": 2.8, "m": 2.4,
    "w": 2.4, "f": 2.2, "g": 2.0, "y": 2.0, "p": 1.9, "b": 1.5, "v": 1.0,
    "k": 0.8, "j": 0.15, "x": 0.15, "q": 0.10, "z": 0.07, " ": 13.0,
}
_COMMON_WORDS = (
    " the ", " and ", " to ", " of ", " is ", " in ", " that ", " it ", " for ",
    " you ", " with ", " on ", " this ", " be ", " as ", " are ", " was ", " http", "://",
)
# Japanese hiragana/katakana/common particles give a small bonus for JP plaintext
_JP_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")


def printable_ratio(s: str) -> float:
    if not s:
        return 0.0
    ok = sum(1 for c in s if c.isprintable() or c in "\n\r\t")
    return ok / len(s)


def score_text(s: str) -> float:
    """Higher = more likely to be human-readable plaintext."""
    if not s:
        return -999.0
    pr = printable_ratio(s)
    if pr < 0.85:
        return -100 + pr * 10  # mostly garbage/binary

    lower = " " + s.lower() + " "
    length = max(len(s), 1)

    # chi-squared-like distance from English freq (letters+space only)
    letters = [c for c in lower if c.isalpha() or c == " "]
    chi = 0.0
    if letters:
        counts = Counter(letters)
        n = len(letters)
        for ch, expected_pct in _EN_FREQ.items():
            observed = counts.get(ch, 0) * 100.0 / n
            chi += (observed - expected_pct) ** 2 / (expected_pct + 1.0)
        chi = chi / len(_EN_FREQ)
    else:
        chi = 500.0

    score = 50.0
    score -= chi * 0.8  # lower chi -> better
    score += pr * 20.0

    # word bonuses
    for w in _COMMON_WORDS:
        if w in lower:
            score += 8.0

    # ASCII letter/space density bonus
    ascii_letters = sum(1 for c in s if c.isalpha() or c == " ")
    score += (ascii_letters / length) * 25.0

    # Japanese bonus
    jp = len(_JP_RE.findall(s))
    if jp:
        score += min(30.0, (jp / length) * 60.0)

    # penalty for control chars
    ctrl = sum(1 for c in s if (ord(c) < 32 and c not in "\n\r\t") or ord(c) == 127)
    score -= (ctrl / length) * 60.0

    # penalty if it's just the same as input-like noise (too many weird symbols)
    weird = sum(1 for c in s if not (c.isalnum() or c.isspace() or c in string.punctuation))
    score -= (weird / length) * 25.0

    # replacement chars / mojibake markers
    repl = s.count("\ufffd") + s.count("?")
    # don't punish normal '?'
    q_expected = 0
    repl_penalty = s.count("\ufffd")
    score -= repl_penalty * 10.0

    # penalty for lots of non-ascii, non-jp symbols (random high bytes decoded badly)
    non_ascii = sum(1 for c in s if ord(c) > 127 and not _JP_RE.match(c))
    score -= (non_ascii / length) * 30.0

    # vowel ratio sanity check for latin-like text (catches gibberish like hT?hO soplS)
    latin_letters = [c.lower() for c in s if 'a' <= c.lower() <= 'z']
    if len(latin_letters) >= 6:
        vowels = sum(1 for c in latin_letters if c in "aeiou")
        vr = vowels / len(latin_letters)
        if vr < 0.15 or vr > 0.75:
            score -= 18.0
        words = [w for w in re.split(r"[^A-Za-z]+", s) if w]
        if words:
            avg_w = sum(len(w) for w in words) / len(words)
            if avg_w > 12:
                score -= 10.0
            # common English / web / code token hits (strong signal)
            common = {"the","be","to","of","and","a","in","that","have","i","it","for","not","on","with","he","as","you","do","at","this","but","his","by","from","they","we","say","her","she","or","an","will","my","one","all","would","there","their","what","so","up","out","if","about","who","get","which","go","me","hello","world","flag","test","password","admin","user","login","key","secret","token","http","https","com","org","net","message","text","data","script","alert","function","var","let","const","return","null","true","false","div","span","class","import","echo","print","id","name","value","type","click"}
            hits = sum(1 for w in words if w.lower() in common)
            if hits:
                score += min(36.0, hits * 12.0)
            else:
                alpha_ratio = len(latin_letters) / max(length, 1)
                if len(latin_letters) >= 12 and alpha_ratio > 0.75:
                    score -= 12.0

    # penalty for symbol-heavy "printable gibberish" (e.g. rot47 on random input)
    sym = sum(1 for c in s if c in "~@#$%^&*_=+[]{}|\\<>;")
    score -= (sym / length) * 35.0
    # mixed digits and letters in same token (e.g. "cgede4e4e7a4a")
    mixed_tokens = 0
    for w in re.split(r"\s+", s):
        has_a = any(c.isalpha() for c in w)
        has_d = any(c.isdigit() for c in w)
        if has_a and has_d and len(w) >= 4:
            mixed_tokens += 1
    score -= mixed_tokens * 6.0

    # if output is mostly numeric tokens, it's rarely the intended plaintext
    tokens = [w for w in re.split(r"\s+", s.strip()) if w]
    if tokens:
        numeric_tokens = sum(1 for w in tokens if re.fullmatch(r"[0-9A-Fa-fx+\-.,]+", w))
        if numeric_tokens == len(tokens) and len(tokens) >= 3:
            score -= 20.0

    # short/fragmentary outputs from substitution ciphers are suspicious
    if len(s) <= 8 and any(c in s for c in "'\"[]{}<>\\|"):
        score -= 10.0

    # bonus: contains common words as substrings (catches 'helloworld')
    lower_compact = s.lower()
    common_sub = ["hello", "world", "flag", "test", "password", "admin", "user", "login", "secret", "token", "http", "https", "script", "alert", "select", "from", "where", "message", "error", "welcome"]
    sub_hits = sum(1 for w in common_sub if w in lower_compact)
    if sub_hits:
        score += min(24.0, sub_hits * 12.0)

    # short strings are uncertain
    if len(s) < 4:
        score -= 10.0
    return round(score, 2)


def is_mostly_printable(s: str) -> bool:
    return printable_ratio(s) >= 0.9


# ---------- helpers ----------

def safe_bytes_to_text(b: bytes) -> str:
    """Decode bytes to text. Prefer strict UTF-8; fall back to latin-1 only for ASCII-ish bytes."""
    try:
        return b.decode("utf-8")
    except Exception:
        pass
    # latin-1 maps every byte 1:1; accept only if result is mostly printable ASCII
    try:
        s = b.decode("latin-1")
    except Exception:
        return b.decode("utf-8", errors="replace")
    # if it contains lots of control/high chars, treat as binary -> give replacement-y text
    if sum(1 for c in s if 32 <= ord(c) <= 126 or c in "\n\r\t") / max(len(s),1) < 0.85:
        return b.decode("utf-8", errors="replace")
    return s


def clean(s: str) -> str:
    return s.strip().strip("`").strip()


def only(s: str, allowed: str) -> bool:
    t = re.sub(r"\s+", "", s)
    return bool(t) and all(c in allowed for c in t)


# ---------- decoders ----------
# Each returns Optional[str] (decoded text) or None if not applicable.

def dec_base64(s: str) -> Optional[str]:
    t = re.sub(r"\s+", "", s)
    if len(t) < 4 or not re.fullmatch(r"[A-Za-z0-9+/=_-]+", t):
        return None
    # try standard then urlsafe
    for decoder in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            pad = (-len(t)) % 4
            b = decoder(t + ("=" * pad))
            if not b:
                return None
            out = safe_bytes_to_text(b)
            if is_mostly_printable(out) and out != s:
                return out
        except Exception:
            continue
    return None


def dec_base32(s: str) -> Optional[str]:
    t = re.sub(r"\s+", "", s).upper()
    if len(t) < 8 or not re.fullmatch(r"[A-Z2-7=]+", t):
        return None
    try:
        pad = (-len(t)) % 8
        b = base64.b32decode(t + ("=" * pad))
        out = safe_bytes_to_text(b)
        return out if is_mostly_printable(out) else None
    except Exception:
        return None


def dec_base16(s: str) -> Optional[str]:
    t = re.sub(r"\s+", "", s)
    if len(t) < 4 or len(t) % 2 != 0 or not re.fullmatch(r"[0-9A-Fa-f]+", t):
        return None
    # avoid trivially decoding plain short hex-looking words unless it prints well
    try:
        b = binascii.unhexlify(t)
        out = safe_bytes_to_text(b)
        return out if is_mostly_printable(out) and out != s else None
    except Exception:
        return None


def dec_hex_prefixed(s: str) -> Optional[str]:
    t = s.strip()
    # 0x41 0x42 or \x41\x42
    if re.fullmatch(r"(?:0x[0-9A-Fa-f]{2}[\s,;]*)+", t):
        parts = re.findall(r"0x([0-9A-Fa-f]{2})", t)
    elif re.fullmatch(r"(?:\\x[0-9A-Fa-f]{2})+", t):
        parts = re.findall(r"\\x([0-9A-Fa-f]{2})", t)
    else:
        return None
    try:
        out = bytes(int(p, 16) for p in parts).decode("utf-8", errors="replace")
        return out if is_mostly_printable(out) else None
    except Exception:
        return None


def dec_url(s: str) -> Optional[str]:
    if "%" not in s and "+" not in s:
        return None
    out = urllib.parse.unquote_plus(s)
    return out if out != s else None


def dec_html(s: str) -> Optional[str]:
    if "&" not in s:
        return None
    out = html.unescape(s)
    return out if out != s else None


def dec_unicode_escape(s: str) -> Optional[str]:
    if "\\u" not in s and "\\U" not in s and "\\x" not in s:
        return None
    try:
        out = codecs.decode(s, "unicode_escape")
        return out if out != s and is_mostly_printable(out) else None
    except Exception:
        return None


def dec_binary(s: str) -> Optional[str]:
    t = s.strip().replace(" ", "")
    if len(t) < 8 or len(t) % 8 != 0 or not re.fullmatch(r"[01]+", t):
        return None
    try:
        b = bytes(int(t[i:i+8], 2) for i in range(0, len(t), 8))
        out = safe_bytes_to_text(b)
        return out if is_mostly_printable(out) else None
    except Exception:
        return None


def dec_octal(s: str) -> Optional[str]:
    # e.g. 110 145 154 154 157
    parts = s.strip().split()
    if len(parts) < 2 or not all(re.fullmatch(r"[0-7]{2,3}", p) for p in parts):
        return None
    try:
        b = bytes(int(p, 8) for p in parts)
        out = safe_bytes_to_text(b)
        return out if is_mostly_printable(out) else None
    except Exception:
        return None


def dec_decimal(s: str) -> Optional[str]:
    parts = re.split(r"[\s,;]+", s.strip())
    if len(parts) < 2 or not all(re.fullmatch(r"\d{1,3}", p) for p in parts):
        return None
    try:
        vals = [int(p) for p in parts]
        if not all(0 <= v <= 255 for v in vals):
            return None
        out = bytes(vals).decode("utf-8", errors="replace")
        return out if is_mostly_printable(out) else None
    except Exception:
        return None

# ---------- ciphers / transforms ----------

def rot_n(s: str, n: int) -> str:
    out = []
    for c in s:
        if "a" <= c <= "z":
            out.append(chr((ord(c) - 97 + n) % 26 + 97))
        elif "A" <= c <= "Z":
            out.append(chr((ord(c) - 65 + n) % 26 + 65))
        else:
            out.append(c)
    return "".join(out)


def dec_rot47(s: str) -> Optional[str]:
    # only meaningful if there are rot47-range chars
    if not any(33 <= ord(c) <= 126 for c in s):
        return None
    out = []
    for c in s:
        o = ord(c)
        if 33 <= o <= 126:
            out.append(chr(33 + ((o - 33 + 47) % 94)))
        else:
            out.append(c)
    res = "".join(out)
    return res if res != s and is_mostly_printable(res) else None


def dec_atbash(s: str) -> Optional[str]:
    if not any(c.isalpha() for c in s):
        return None
    out = []
    for c in s:
        if "a" <= c <= "z":
            out.append(chr(122 - (ord(c) - 97)))
        elif "A" <= c <= "Z":
            out.append(chr(90 - (ord(c) - 65)))
        else:
            out.append(c)
    res = "".join(out)
    return res if res != s else None


def dec_reverse(s: str) -> Optional[str]:
    if len(s) < 3:
        return None
    res = s[::-1]
    return res if res != s else None


# Morse
_MORSE = {
    ".-": "A", "-...": "B", "-.-.": "C", "-..": "D", ".": "E", "..-.": "F",
    "--.": "G", "....": "H", "..": "I", ".---": "J", "-.-": "K", ".-..": "L",
    "--": "M", "-.": "N", "---": "O", ".--.": "P", "--.-": "Q", ".-.": "R",
    "...": "S", "-": "T", "..-": "U", "...-": "V", ".--": "W", "-..-": "X",
    "-.--": "Y", "--..": "Z",
    "-----": "0", ".----": "1", "..---": "2", "...--": "3", "....-": "4",
    ".....": "5", "-....": "6", "--...": "7", "---..": "8", "----.": "9",
    ".-.-.-": ".", "--..--": ",", "..--..": "?", ".----.": "'", "-.-.--": "!",
    "-..-.": "/", "-.--.": "(", "-.--.-": ")", ".-...": "&", "---...": ":",
    "-.-.-.": ";", "-...-": "=", ".-.-.": "+", "-....-": "-", "..--.-": "_",
    ".-..-.": '"', "...-..-": "$", ".--.-.": "@", "/": " ",
}


def dec_morse(s: str) -> Optional[str]:
    t = s.strip()
    if not t or not re.fullmatch(r"[\s.\-/]+", t):
        return None
    # support / or space as letter sep, multiple spaces as word sep
    t = t.replace(" / ", " / ").strip()
    # normalize: split by words (3+ spaces or ' / ')
    words = re.split(r"\s{2,}|\s*/\s*", t)
    out_words = []
    hits = 0
    for w in words:
        letters = [p for p in w.split() if p]
        if not letters:
            continue
        out_letters = []
        for p in letters:
            if p in _MORSE:
                out_letters.append(_MORSE[p])
                hits += 1
            else:
                return None
        out_words.append("".join(out_letters))
    if hits < 2:
        return None
    return " ".join(out_words)


def dec_a1z26(s: str) -> Optional[str]:
    parts = re.split(r"[\s,\-]+", s.strip())
    if len(parts) < 2 or not all(re.fullmatch(r"\d{1,2}", p) for p in parts):
        return None
    vals = [int(p) for p in parts]
    if not all(1 <= v <= 26 for v in vals):
        return None
    return "".join(chr(96 + v) for v in vals)


def dec_gzip(s: str) -> Optional[str]:
    # try base64-encoded gzip payload
    t = re.sub(r"\s+", "", s)
    try:
        raw = base64.b64decode(t + "=" * ((-len(t)) % 4))
    except Exception:
        raw = None
    for candidate in [raw, s.encode("latin-1", errors="ignore")]:
        if not candidate:
            continue
        try:
            out = gzip.decompress(candidate)
            txt = safe_bytes_to_text(out)
            return txt if is_mostly_printable(txt) else None
        except Exception:
            pass
        try:
            out = zlib.decompress(candidate, -zlib.MAX_WBITS)
            txt = safe_bytes_to_text(out)
            return txt if is_mostly_printable(txt) else None
        except Exception:
            pass
        try:
            out = zlib.decompress(candidate)
            txt = safe_bytes_to_text(out)
            return txt if is_mostly_printable(txt) else None
        except Exception:
            pass
    return None


# ---------- Roblox/Lua helpers (static, no execution) ----------

def dec_lua_escapes(s: str) -> Optional[str]:
    """Decode Lua string escapes: \\ddd, \\xHH, \\u{XXXX}, \\n \\t etc."""
    if "\\" not in s:
        return None
    if not re.search(r"\\(\d{1,3}|x[0-9A-Fa-f]{2}|u\{[0-9A-Fa-f]+\}|z\s*|[abfnrtv\\\"'])", s):
        return None
    out = []
    i = 0
    changed = False
    while i < len(s):
        if s[i] == "\\" and i + 1 < len(s):
            j = i + 1
            c = s[j]
            if c.isdigit():
                m = re.match(r"\d{1,3}", s[j:])
                if m:
                    val = int(m.group(0))
                    if 0 <= val <= 255:
                        out.append(chr(val))
                        i = j + len(m.group(0))
                        changed = True
                        continue
            if c == "x" and re.match(r"x[0-9A-Fa-f]{2}", s[j:]):
                out.append(chr(int(s[j+1:j+3], 16)))
                i = j + 3
                changed = True
                continue
            if c == "u" and j + 1 < len(s) and s[j+1] == "{":
                m = re.match(r"u\{([0-9A-Fa-f]+)\}", s[j:])
                if m:
                    try:
                        out.append(chr(int(m.group(1), 16)))
                        i = j + len(m.group(0))
                        changed = True
                        continue
                    except Exception:
                        pass
            if c == "z":  # lua 5.2+: skip following whitespace
                m = re.match(r"z\s*", s[j:])
                if m:
                    i = j + len(m.group(0))
                    changed = True
                    continue
            mapping = {"n": "\n", "r": "\r", "t": "\t", "\\": "\\", '"': '"', "'": "'", "a": "\a", "b": "\b", "f": "\f", "v": "\v", "0": "\0"}
            if c in mapping:
                out.append(mapping[c])
                i = j + 1
                changed = True
                continue
        out.append(s[i])
        i += 1
    res = "".join(out)
    return res if changed and res != s else None


def dec_lua_string_char(s: str) -> Optional[str]:
    """Decode string.char(...) calls (static numeric parse only)."""
    pattern = re.compile(r"string\.char\s*\(([^)]{1,8000})\)", re.IGNORECASE)
    if not pattern.search(s):
        return None

    def repl(m):
        inner = m.group(1)
        # allow only numbers, spaces, commas, unary minus, parens for simple math like (60+5)
        if not re.fullmatch(r"[\d\s,\-\+\*/%#\(\)xXa-fA-F\.]+", inner):
            return m.group(0)
        nums = re.findall(r"-?\b\d+\b", inner)
        if not nums:
            return m.group(0)
        chars = []
        for n in nums:
            try:
                v = int(n, 10)
                v = v % 256
                chars.append(chr(v))
            except Exception:
                return m.group(0)
        out = "".join(chars)
        # keep as readable text; if binary-ish, return escaped
        if all(32 <= ord(c) <= 126 or c in "\n\r\t" for c in out):
            return out
        return out

    res = pattern.sub(repl, s)
    if res != s:
        un = dec_lua_escapes(res)
        return un or res
    return None


def dec_lua_hex_bytes(s: str) -> Optional[str]:
    """Decode Lua-style \"\\x48\\x65...\" or long hex blobs in quotes."""
    # whole-string hex escape sequence
    m = re.fullmatch(r'["\']?((?:\\x[0-9A-Fa-f]{2})+)["\']?', s.strip())
    if m:
        b = bytes(int(x[2:], 16) for x in re.findall(r"\\x([0-9A-Fa-f]{2})", m.group(1)))
        out = safe_bytes_to_text(b)
        return out if out != s else None
    return None


def lua_extract_strings(s: str, min_len: int = 4, limit: int = 40) -> List[str]:
    """Extract printable string literals from Lua source (static)."""
    found = []
    # "..." and '...' with escapes
    for m in re.finditer(r'"((?:\\.|[^"\\]){4,})"|\'((?:\\.|[^\'\\]){4,})\'', s):
        val = m.group(1) if m.group(1) is not None else m.group(2)
        decoded = dec_lua_escapes(val) or val
        if sum(c.isprintable() for c in decoded) / max(len(decoded),1) > 0.9:
            found.append(decoded)
    # [[...]] long strings
    for m in re.finditer(r"\[(=*)\[(.*?)\]\1\]", s, re.DOTALL):
        val = m.group(2)
        if len(val) >= min_len and sum(c.isprintable() or c in '\n\r\t' for c in val) / max(len(val),1) > 0.9:
            found.append(val.strip())
    # dedupe preserve order
    out = []
    seen = set()
    for x in found:
        x2 = x.strip()
        if len(x2) < min_len or x2 in seen:
            continue
        seen.add(x2)
        out.append(x2[:500])
        if len(out) >= limit:
            break
    return out


def fold_numeric_expr(expr: str) -> Optional[int]:
    """Safely evaluate a constant numeric expression (no names/calls)."""
    expr = expr.strip()
    if not expr or len(expr) > 200:
        return None
    # Lua-style scientific notation with 'e' is valid Python float syntax too
    if not re.fullmatch(r"[0-9eE+\-*/%.()\s]+", expr):
        return None
    try:
        tree = ast.parse(expr, mode="eval")
    except Exception:
        return None
    allowed = (ast.Expression, ast.BinOp, ast.UnaryOp, ast.Constant,
               ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod,
               ast.Pow, ast.USub, ast.UAdd)
    for node in ast.walk(tree):
        if not isinstance(node, allowed):
            return None
        if isinstance(node, ast.Constant) and not isinstance(node.value, (int, float)):
            return None
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Pow):
            return None  # avoid huge exponent blowups
    try:
        val = eval(compile(tree, "<expr>", "eval"), {"__builtins__": {}}, {})
    except Exception:
        return None
    if isinstance(val, float):
        if not math.isfinite(val) or abs(val) > 10**18:
            return None
        val = int(round(val))
    if isinstance(val, int) and abs(val) <= 10**18:
        return val
    return None


def fold_lua_numeric_obfuscation(s: str) -> Optional[str]:
    """
    Fold math-hidden numeric constants used by Lua obfuscators:
        m[Y[12954865 % 332176]]  ->  m[Y[1]]  (or the resolved constant)
        -711618 - (-711619)      ->  1
        Y[0x....] / 9e5 etc.
    Also resolves `m[ <number> ]` lookups when a Y-table literal is present.
    """
    changed = False

    def repl_y(m):
        nonlocal changed
        inner = m.group(1)
        val = fold_numeric_expr(inner)
        if val is None:
            return m.group(0)
        changed = True
        return f"Y[{val}]"

    out = re.sub(r"Y\s*\[\s*([^\]]{1,160}?)\s*\]", repl_y, s)

    # fold bare arithmetic like -711618 - (-711619) when it stands alone in expressions
    def repl_math(m):
        nonlocal changed
        val = fold_numeric_expr(m.group(1))
        if val is None:
            return m.group(0)
        changed = True
        return str(val)

    out = re.sub(r"(?<![\w\]])(\-?\d+(?:\.\d+)?[eE]?-?\d*\s*[-\+]\s*\(?\-?\d+(?:\.\d+)?[eE]?-?\d*\)?)", repl_math, out)
    return out if changed and out != s else None


def resolve_lua_y_table(s: str) -> Optional[str]:
    """If a Y={...} table literal exists, replace m[Y[n]] with the literal value."""
    m = re.search(r"\bY\s*=\s*\{([^\}]{1,20000})\}", s, re.DOTALL)
    if not m:
        return None
    entries = []
    for item in re.split(r",(?![^\[]*\])", m.group(1)):
        item = item.strip()
        if not item:
            continue
        qm = re.fullmatch(r"[\"']((?:\\.|[^\\\"'])*)[\"']", item)
        if qm:
            entries.append(dec_lua_escapes(qm.group(1)) or qm.group(1))
        else:
            entries.append(item)
    if not entries:
        return None
    out = s
    replaced = 0

    def repl(m):
        nonlocal replaced
        try:
            idx = int(m.group(1))
        except Exception:
            return m.group(0)
        # Lua arrays are 1-based
        if 1 <= idx <= len(entries):
            replaced += 1
            return f"/*Y[{idx}]*/{entries[idx-1]}"
        return m.group(0)

    out = re.sub(r"\bm\s*\[\s*Y\s*\[\s*(-?\d+)\s*\]\s*\]", repl, out)
    return out if replaced else None


def detect_lua_obfuscator(s: str) -> List[str]:
    sigs = []
    low = s.lower()
    checks = [
        ("MoonSec", ["moonsec", "lurahub"]),
        ("Luraph", ["luraph", "lph_", "lph!"]),
        ("PSU (Obfuscator.io/PSU)", ["psu obfuscator", "psu_"]),
        ("IronBrew-like VM", ["ironbrew", "unpack", "bit and", "bit bxor"]),
        ("AztupBrew/VM-like", ["aztupbrew"]),
        ("Bytecode/VM loader", ["loadstring", "getfenv", "setfenv"]),
        ("Math-hidden constants (m[Y[...]] / Y[...])", ["m[y[", "y[ 12954865", "y[ -711618"]),
        ("string.char dump", ["string.char"]),
        ("Escaped decimal payload", ["\\104\\116\\116\\112", "\\108\\111\\97\\100"]),
    ]
    for name, needles in checks:
        if any(n in low for n in needles):
            sigs.append(name)
    # heuristic: many \ddd escapes
    if len(re.findall(r"\\\d{2,3}", s)) > 30:
        sigs.append("High-density decimal escapes")
    if len(re.findall(r"string\.char", s, re.IGNORECASE)) > 5:
        sigs.append("Many string.char calls")
    return sigs


def decode_lua_source(s: str) -> str:
    """Best-effort static decode/extract for Roblox Lua scripts (no execution)."""
    s = clean(s)
    notes = []
    sigs = detect_lua_obfuscator(s)
    if sigs:
        notes.append("**検出**: " + ", ".join(sigs))

    outputs = []

    # 0) fold math-hidden numeric indexes / constants (obfuscator.io style)
    folded = fold_lua_numeric_obfuscation(s)
    if folded and folded != s:
        outputs.append(("numeric constant fold", folded[:12000]))
        resolved = resolve_lua_y_table(folded)
        if resolved and resolved != folded:
            outputs.append(("Y-table constant resolve", resolved[:12000]))

    # 1) direct string.char replacement
    sc = dec_lua_string_char(s)
    if sc and sc != s:
        outputs.append(("string.char decode", sc))

    # 2) lua escapes
    esc = dec_lua_escapes(s)
    if esc and esc != s:
        outputs.append(("lua escapes decode", esc))

    # 3) if the source contains a big quoted escaped blob, try decoding that blob
    for m in re.finditer(r'"((?:\\.|[^"\\]){20,})"|\'((?:\\.|[^\'\\]){20,})\'', s, re.DOTALL):
        val = m.group(1) if m.group(1) is not None else m.group(2)
        d = dec_lua_escapes(val)
        if d and d != val and is_mostly_printable(d):
            outputs.append(("quoted string unescape", d[:4000]))

    # 4) base64 chunks inside code
    for m in re.finditer(r'["\']([A-Za-z0-9+/=_\-]{16,})["\']', s):
        chunk = m.group(1)
        b64 = dec_base64(chunk)
        if b64 and len(b64) >= 4:
            nested = dec_lua_string_char(b64) or dec_lua_escapes(b64) or b64
            outputs.append(("embedded base64", nested[:4000]))

    # 5) extract readable strings (useful for VM-obfuscated scripts)
    strings = lua_extract_strings(s)
    if strings:
        # prefer interesting ones
        interesting = [x for x in strings if len(x) >= 6]
        if interesting:
            preview = "\n".join(f"- {x}" for x in interesting[:30])
            outputs.append(("extracted strings", preview))

    # 6) run normal decode engine only for short/non-code-looking payloads
    # (skip when it's clearly Lua source; railfence/caesar nonsense on code is noise)
    if not re.search(r"\b(local|function|end|then|return|game:|loadstring)\b", s.lower()):
        normal = decode_all(s)
        if normal:
            best = normal[0]
            if best[2] >= 25 and best[1] != s:
                outputs.append((f"auto-decode: {best[0]} (score {best[2]})", best[1][:4000]))

    if not outputs and not notes:
        return "Luaとして読めたけど、静的に解読できるペイロードは見つからんかった。VM難読化(Luraph/MoonSec/PSU等)の場合は実行なしの完全復元は難しい。文字列抽出/バイトコード解析が必要。"

    # dedupe
    seen = set()
    uniq = []
    for name, val in outputs:
        k = (name, val)
        if k in seen:
            continue
        seen.add(k)
        uniq.append((name, val))

    parts = []
    if notes:
        parts.extend(notes)
    for name, val in uniq[:8]:
        block = val if len(val) <= 1800 else val[:1800] + "\n...(truncated)"
        parts.append(f"**{name}**\n`\n{block}\n`")
    if not uniq and notes:
        parts.append("ヒント: string.char(...) / \\ddd エスケープ / base64 文字列を貼ると静的に復元できる。VM系はソース実行なしでの完全復元は無理。")
    return "\n".join(parts)

# ---------- vigenere (with key guess via common words) ----------

def _vig_decrypt(cipher: str, key: str) -> str:
    out = []
    ki = 0
    key = key.lower()
    for c in cipher:
        if c.isalpha():
            k = ord(key[ki % len(key)]) - 97
            if c.islower():
                out.append(chr((ord(c) - 97 - k) % 26 + 97))
            else:
                out.append(chr((ord(c) - 65 - k) % 26 + 65))
            ki += 1
        else:
            out.append(c)
    return "".join(out)


def dec_vigenere(s: str) -> List[Tuple[str, str]]:
    # only try if mostly letters
    letters = sum(1 for c in s if c.isalpha())
    if letters < 10 or letters / max(len(s), 1) < 0.6:
        return []
    # try common keys + short brute over common English words
    keys = [
        "key", "pass", "password", "secret", "flag", "hello", "test", "admin",
        "discord", "crypto", "ctf", "hack", "the", "a", "abc",
    ]
    results = []
    seen = set()
    for k in keys:
        out = _vig_decrypt(s, k)
        sc = score_text(out)
        if sc > 25 and out not in seen:
            seen.add(out)
            results.append((f"vigenere(key={k})", out))
    # also try to detect key by index of coincidence for key lengths 1-8 (simple)
    # (lightweight; not a full kasiski, but catches easy CTFs)
    return results


# ---------- rail fence (small brute) ----------

def _rail_decrypt(cipher: str, rails: int) -> str:
    if rails < 2:
        return cipher
    n = len(cipher)
    # build pattern
    pattern = list(range(rails)) + list(range(rails - 2, 0, -1))
    rail_lens = [0] * rails
    for i in range(n):
        rail_lens[pattern[i % len(pattern)]] += 1
    rails_str = []
    idx = 0
    for r in range(rails):
        rails_str.append(list(cipher[idx:idx + rail_lens[r]]))
        idx += rail_lens[r]
    out = []
    pos = [0] * rails
    for i in range(n):
        r = pattern[i % len(pattern)]
        out.append(rails_str[r][pos[r]])
        pos[r] += 1
    return "".join(out)


def dec_railfence(s: str) -> List[Tuple[str, str]]:
    if len(s) < 6 or not any(c.isalpha() for c in s):
        return []
    results = []
    for rails in range(2, min(8, len(s))):
        out = _rail_decrypt(s, rails)
        if out != s:
            results.append((f"railfence(rails={rails})", out))
    return results


# ---------- engine ----------

Decoder = Callable[[str], Optional[str]]

# (name, fn, confidence_bonus) - structural formats get a bonus because they matched a real pattern
SINGLE_DECODERS: List[Tuple[str, Decoder, float]] = [
    ("base64", dec_base64, 8.0),
    ("base32", dec_base32, 8.0),
    ("hex", dec_base16, 14.0),
    ("hex-prefixed", dec_hex_prefixed, 12.0),
    ("url", dec_url, 12.0),
    ("html-entities", dec_html, 30.0),
    ("unicode-escape", dec_unicode_escape, 25.0),
    ("binary(8bit)", dec_binary, 14.0),
    ("octal", dec_octal, 8.0),
    ("decimal-ascii", dec_decimal, 10.0),
    ("morse", dec_morse, 16.0),
    ("a1z26", dec_a1z26, 28.0),
    ("gzip/base64+zlib", dec_gzip, 12.0),
    ("rot47", dec_rot47, -18.0),
    ("atbash", dec_atbash, -2.0),
    ("reverse", dec_reverse, -4.0),
]

MAX_DEPTH = 4  # allow layered encodings like base64(url(base64(x)))


def _run_caesar(s: str) -> List[Tuple[str, str]]:
    if not any(c.isalpha() for c in s):
        return []
    out = []
    for n in range(1, 26):
        r = rot_n(s, n)
        out.append((f"caesar(rot{n})", r))
    return out


def decode_all(s: str) -> List[Tuple[str, str, float]]:
    """Return list of (method, decoded_text, score) sorted by score desc."""
    s = clean(s)
    if not s:
        return []

    results: List[Tuple[str, str, float]] = []
    seen = set()

    def add(method: str, text: str, bonus: float = 0.0):
        if text is None:
            return
        if not isinstance(text, str):
            return
        key = (method, text)
        if key in seen or text == s:
            return
        seen.add(key)
        sc = score_text(text) + bonus
        # small penalty per decode step to prefer simpler explanations
        depth = method.count("->")
        sc -= depth * 1.5
        results.append((method, text, round(sc, 2)))

    # direct single decoders
    for name, fn, bonus in SINGLE_DECODERS:
        try:
            out = fn(s)
        except Exception:
            out = None
        if out:
            add(name, out, bonus)

    # caesar all rotations
    for name, out in _run_caesar(s):
        add(name, out, 0.0)

    # vigenere guesses
    for name, out in dec_vigenere(s):
        add(name, out, -2.0)  # guessy

    # railfence
    for name, out in dec_railfence(s):
        add(name, out, -2.0)  # guessy

    # layered: try decoding the top plausible outputs further (depth 2..MAX_DEPTH)
    queue: List[Tuple[str, str, int]] = []
    for name, out, sc in list(results):
        if sc > -50:
            queue.append((name, out, 1))

    expanded = 0
    while queue and expanded < 60:
        method, text, depth = queue.pop(0)
        if depth >= MAX_DEPTH:
            continue
        for name, fn, bonus in SINGLE_DECODERS:
            try:
                out = fn(text)
            except Exception:
                out = None
            if out and out != text:
                new_method = f"{method} -> {name}"
                add(new_method, out, bonus)
                sc = score_text(out) + bonus - new_method.count("->") * 1.5
                if sc > -20:
                    queue.append((new_method, out, depth + 1))
        expanded += 1

    # sort by score desc, prefer shorter method names on tie
    results.sort(key=lambda x: (x[2], -len(x[0])), reverse=True)
    return results


def is_lua_source(s: str) -> bool:
    t = s.strip()
    low = t.lower()
    score = 0
    for kw in ("local ", "function", "end", "then", "do", "return", "game:", "workspace", "string.char", "loadstring", "getfenv", "setfenv", "bit32", "unpack", "pcall", "httpget"):
        if kw in low:
            score += 1
    if "\\x" in t or re.search(r"\\\d{2,3}", t):
        score += 2
    if "string.char" in low:
        score += 3
    if re.search(r"\b(function\s*\(|local\s+\w+\s*=|end\b)", low):
        score += 2
    # Roblox-specific
    if "game:" in low or "httpget" in low or "syn." in low or "getgenv" in low:
        score += 2
    # math-hidden constant table obfuscation
    if re.search(r"\bm\s*\[\s*y\s*\[", low) or re.search(r"\by\s*\[\s*[0-9eE+\-*/%().\s]{3,}\s*\]", low):
        score += 5
    return score >= 3


def format_result(s: str, limit: int = 6) -> str:
    s_clean = clean(s)
    if is_lua_source(s_clean):
        return decode_lua_source(s_clean)

    results = decode_all(s_clean)
    if not results:
        if re.search(r"\\\d{2,3}|\\x[0-9A-Fa-f]{2}|string\.char", s_clean):
            return decode_lua_source(s_clean)
        return "解読できんかった。形式が分からん or ただの文字列。"

    plausible = [r for r in results if r[2] >= 10]
    if not plausible:
        plausible = results[:3]

    lines = []
    top = plausible[:limit]
    best = top[0]
    lines.append(f"**最有力** [{best[0]}] (score {best[2]})")
    lines.append("```\n" + best[1] + "\n```")

    rest = top[1:]
    if rest:
        lines.append("**他の候補**")
        for method, text, sc in rest:
            preview = text if len(text) <= 300 else text[:300] + "..."
            lines.append(f"- [{method}] (score {sc})\n```\n{preview}\n```")
    return "\n".join(lines)



# ---------- discord bot ----------

def load_token() -> str:
    """Load token from env var or token.txt next to this file."""
    token = os.environ.get("DISCORD_TOKEN", "").strip()
    if token:
        return token
    token_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "token.txt")
    if os.path.exists(token_file):
        with open(token_file, "r", encoding="utf-8-sig") as f:
            token = f.read().strip().strip('"').strip("'")
        if token and token != "PASTE_YOUR_DISCORD_BOT_TOKEN_HERE":
            return token
    return ""


def run_bot():
    try:
        import discord
        from discord import app_commands
    except Exception as e:
        print("discord.py が入ってない。: pip install -U discord.py")
        raise

    token = load_token()
    if not token:
        print("DISCORD_TOKEN が未設定。次のどちらかで設定して。")
        print("  1) 環境変数: $env:DISCORD_TOKEN='YOUR_TOKEN'; python bot.py")
        print("  2) bot.py と同じフォルダの token.txt にトークンを1行で保存")
        return

    intents = discord.Intents.default()
    # message_content is needed for !decode and auto-detect; also enable in Dev Portal.
    intents.message_content = True

    client = discord.Client(intents=intents)
    tree = app_commands.CommandTree(client)

    @client.event
    async def on_ready():
        print(f"Logged in as {client.user} (id={client.user.id})", flush=True)
        print(f"Guild count: {len(client.guilds)}", flush=True)
        for g in client.guilds:
            print(f"  guild: {g.name} (id={g.id})", flush=True)
        gid = os.environ.get("TEST_GUILD_ID", "").strip()
        if gid.isdigit():
            targets = [discord.Object(id=int(gid))]
        else:
            targets = list(client.guilds)
        for target in targets:
            try:
                await tree.sync(guild=target)
                label = getattr(target, "name", None) or getattr(target, "id", "?")
                print(f"slash commands synced to guild {label}", flush=True)
            except Exception as e:
                print("guild sync failed:", e, flush=True)
        if not targets:
            try:
                await tree.sync()
                print("no guilds found; slash commands synced globally (may take up to 1 hour)", flush=True)
            except Exception as e:
                print("global sync failed:", e, flush=True)
        print("Ready. commands: /decode /encode /dump /ping and !decode / !encode / .dump / !ping", flush=True)

    @tree.command(name="ping", description="ボットが動いてるか確認")
    async def slash_ping(interaction: discord.Interaction):
        await interaction.response.send_message("PONG - 動いてる", ephemeral=True)

    def decode_bytes_to_text(raw: bytes) -> str:
        for enc in ("utf-8", "cp932", "latin-1"):
            try:
                return raw.decode(enc)
            except Exception:
                continue
        return raw.decode("utf-8", errors="replace")

    async def decode_attachment_text(att) -> str:
        raw = await att.read()
        ctype = (getattr(att, "content_type", "") or "").lower()
        name = (getattr(att, "filename", "") or "").lower()
        if ctype.startswith("image/") or name.endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp")):
            try:
                import subprocess
                with tempfile.TemporaryDirectory() as td:
                    img = os.path.join(td, "shot.png")
                    with open(img, "wb") as fh:
                        fh.write(raw)
                    script = os.path.join(td, "ocr.py")
                    with open(script, "w", encoding="utf-8") as fh:
                        fh.write(
                            "import sys\n"
                            "from winrt.windows.storage import StorageFile, FileAccessMode\n"
                            "from winrt.windows.graphics.imaging import BitmapDecoder\n"
                            "from winrt.windows.media.ocr import OcrEngine\n"
                            "f=StorageFile.get_file_from_path_async(sys.argv[1]).get()\n"
                            "s=f.open_async(FileAccessMode.READ).get()\n"
                            "d=BitmapDecoder.create_async(s).get()\n"
                            "b=d.get_software_bitmap_async().get()\n"
                            "e=OcrEngine.try_create_from_user_profile_languages()\n"
                            "r=e.recognize_async(b).get()\n"
                            "print('\\\\n'.join(x.text for x in r.lines))\n"
                        )
                    p = subprocess.run(
                        [sys.executable, script, img],
                        capture_output=True, text=True, encoding="utf-8", errors="replace",
                        timeout=60,
                    )
                    if p.stdout.strip():
                        return p.stdout.strip()
            except Exception:
                pass
            return "[画像でした。OCR結果が取れなかったのでテキスト/コードを貼って]"
        return decode_bytes_to_text(raw)

    def make_result_file(out: str, hint: str, idx: int) -> discord.File:
        safe = re.sub(r"[^A-Za-z0-9_\-.]", "_", hint)[:60] or f"dump{idx + 1}"
        return discord.File(
            io.BytesIO(out.encode("utf-8")),
            filename=f"decoded_{idx + 1}_{safe}.txt",
        )

    @tree.command(name="dump", description="解読結果をファイルで返す（ファイル添付も可）")
    @app_commands.describe(text="解読したい文字列", file="解読したいテキストファイル")
    async def slash_dump(interaction: discord.Interaction, text: str = "", file: discord.Attachment = None):
        await interaction.response.defer(thinking=True)
        items = []
        if file is not None:
            try:
                items.append((await decode_attachment_text(file), file.filename))
            except Exception as e:
                items.append((f"ファイル読み込みエラー: {e}", file.filename))
        elif text.strip():
            items.append((text.strip(), "text"))
        else:
            await interaction.followup.send("`/dump <文字列>` かファイルを添付して。", ephemeral=True)
            return
        files = []
        for i, (payload, namehint) in enumerate(items):
            files.append(make_result_file(format_result(payload, limit=20), namehint, i))
        await interaction.followup.send("解読結果をファイルで返す。", files=files[:10])

    def looks_encoded(s: str) -> bool:
        """Heuristic: should we auto-try decode on a normal message?"""
        t = s.strip()
        if len(t) < 8:
            return False
        # obvious markers
        if re.search(r"(?:%[0-9A-Fa-f]{2}){3,}", t): return True
        if re.search(r"&#x?[0-9A-Fa-f]+;", t): return True
        if re.fullmatch(r"[A-Za-z0-9+/=_\-\s]{16,}", t) and len(t.replace(" ","")) % 4 == 0:
            return True
        if re.fullmatch(r"[0-9A-Fa-f\s]{16,}", t) and len(t.replace(" ","")) % 2 == 0:
            return True
        if re.fullmatch(r"[\s.\-/]+", t) and ("." in t or "-" in t):
            return True
        if re.fullmatch(r"[01\s]{16,}", t): return True
        if re.fullmatch(r"(?:\\x[0-9A-Fa-f]{2})+", t): return True
        if re.fullmatch(r"(?:0x[0-9A-Fa-f]{2}[\s,;]*)+", t): return True
        if " " not in t and len(t) > 20 and re.fullmatch(r"[A-Za-z0-9+/=_\-]+", t):
            return True
        return False

    @tree.command(name="decode", description="暗号/エンコードされた文字列を自動判定して解読する")
    @app_commands.describe(text="解読したい文字列")
    async def slash_decode(interaction: discord.Interaction, text: str):
        await interaction.response.defer(thinking=True)
        try:
            out = format_result(text, limit=6)
        except Exception as e:
            out = f"エラー: {e}"
        if len(out) > 1900:
            out = out[:1900] + "\n...(truncated)"
        await interaction.followup.send(out)

    @tree.command(name="encode", description="文字列を指定形式でエンコードする")
    @app_commands.describe(text="元の文字列", mode="base64/base32/hex/url/html/binary/morse/rot13/atbash")
    async def slash_encode(interaction: discord.Interaction, text: str, mode: str = "base64"):
        mode = mode.lower().strip()
        try:
            if mode == "base64":
                out = base64.b64encode(text.encode("utf-8")).decode()
            elif mode == "base32":
                out = base64.b32encode(text.encode("utf-8")).decode()
            elif mode == "hex":
                out = text.encode("utf-8").hex()
            elif mode == "url":
                out = urllib.parse.quote(text)
            elif mode == "html":
                out = html.escape(text)
            elif mode == "binary":
                out = " ".join(format(b, "08b") for b in text.encode("utf-8"))
            elif mode == "morse":
                rev = {v: k for k, v in _MORSE.items() if len(v) == 1}
                out = " ".join(rev.get(c.upper(), "?") for c in text)
            elif mode in ("rot13", "caesar13"):
                out = rot_n(text, 13)
            elif mode == "atbash":
                out = dec_atbash(text) or text
            else:
                out = "mode は base64/base32/hex/url/html/binary/morse/rot13/atbash から選んで。"
        except Exception as e:
            out = f"エラー: {e}"
        if len(out) > 1900:
            out = out[:1900] + "\n...(truncated)"
        await interaction.response.send_message(f"[{mode}]\n```\n{out}\n```")

    @client.event
    async def on_message(message: discord.Message):
        if message.author.bot:
            return
        content = (message.content or "").strip()
        if not content:
            return

        low = content.lower()

        # .dump: return decode result as a file (attached file or inline text)
        is_dump = low == ".dump" or low.startswith(".dump ")
        if is_dump or message.attachments:
            items = []
            for i, att in enumerate(message.attachments):
                try:
                    items.append((await decode_attachment_text(att), att.filename))
                except Exception as e:
                    items.append((f"ファイル読み込みエラー: {e}", att.filename))
            if not items:
                payload = content[6:].strip() if low.startswith(".dump ") else ""
                if payload:
                    items.append((payload, "text"))
            if items:
                files = []
                for i, (payload, namehint) in enumerate(items):
                    files.append(make_result_file(format_result(payload, limit=20), namehint, i))
                await message.reply(
                    "解読結果をファイルで返す。",
                    files=files[:10],
                    mention_author=False,
                )
                return
            if is_dump:
                await message.reply(
                    "`.dump <文字列>` か、ファイルを添付して `.dump` を送って。",
                    mention_author=False,
                )
                return

        if low in ("!ping", "!pong"):
            await message.reply("PONG - 動いてる", mention_author=False)
            return

        if low.startswith("!decode "):
            payload = content[8:].strip()
            if payload:
                out = format_result(payload, limit=5)
                if len(out) > 1900:
                    out = out[:1900] + "\n...(truncated)"
                await message.reply(out, mention_author=False)
            return

        if low.startswith("!encode "):
            rest = content[8:].strip()
            parts = rest.split(None, 1)
            if len(parts) == 2:
                mode, text = parts[0].lower(), parts[1]
            else:
                mode, text = "base64", rest
            try:
                if mode == "base64":
                    out = base64.b64encode(text.encode("utf-8")).decode()
                elif mode == "base32":
                    out = base64.b32encode(text.encode("utf-8")).decode()
                elif mode == "hex":
                    out = text.encode("utf-8").hex()
                elif mode == "url":
                    out = urllib.parse.quote(text)
                elif mode == "binary":
                    out = " ".join(format(b, "08b") for b in text.encode("utf-8"))
                elif mode == "morse":
                    rev = {v: k for k, v in _MORSE.items() if len(v) == 1}
                    out = " ".join(rev.get(c.upper(), "?") for c in text)
                elif mode in ("rot13", "caesar13"):
                    out = rot_n(text, 13)
                else:
                    out = base64.b64encode(text.encode("utf-8")).decode()
                    mode = "base64"
            except Exception as e:
                out = f"エラー: {e}"
            msg = f"[{mode}]\n```\n{out}\n```"
            if len(msg) > 1900:
                msg = msg[:1900] + "\n...(truncated)"
            await message.reply(msg, mention_author=False)
            return

        # auto-detect: only reply when confident
        if looks_encoded(content):
            results = decode_all(content)
            if results:
                best = results[0]
                if best[2] >= 25:
                    msg = f"自動解読 [{best[0]}] (score {best[2]})\n```\n{best[1]}\n```"
                    if len(msg) > 1900:
                        msg = msg[:1900] + "\n...(truncated)"
                    await message.reply(msg, mention_author=False)

    client.run(token)


if __name__ == "__main__":
    run_bot()
