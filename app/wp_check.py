"""应用题题库自检：每道题必须通过这里的全部检查，才会进入每日练习。

检查内容（任何一条不过，这道题就不会出现在孩子面前）：
  1. 结构完整：编号唯一，题干、分步问题、答案、分值、解析、答句齐全；
  2. 答案可重算：每一步数值答案都用 calc 算式重新算一遍，和 answer 比对；
     填空类（如大数读法）还要把答案填回 template，和 calc 的结果比对；
  3. 解析里的每个算式（如 36×24=864、100÷6=16……4）都要算得对；
  4. 最后一步的答案要和「答：……」写的一致；
  5. 题目文字和提示里不能直接出现这一步的答案；
  6. 教材范围（2026 秋起人教版四年级上册用新教材）：
     - 出现旧单元的关键词（公顷、平方千米、烙饼、沏茶、田忌赛马、计算器）不通过；
     - calc 里出现除数是两位数（或非整十、整百的多位数）的除法不通过——
       「除数是两位数的除法」已移到四年级下册，孩子还没学。

带 retired 字段（原因）的题是主动下架的，不再检查、也不会进入每日练习。

单独运行：python3 -m app.wp_check [题库路径]   （有错时退出码为 1）
"""
from __future__ import annotations

import ast
import json
import re
import sys
from fractions import Fraction
from pathlib import Path

NUM = r"-?\d+(?:\.\d+)?"
KINDS = ("number", "expr", "text")
LEAK_NOTE = "里出现了这一步的答案，等于把答案告诉了孩子"
# 2026 秋人教版四年级上册新教材已移出本册的内容（公顷→五上，优化→删除，计算器→删除）
OLD_BOOK_KW = ("公顷", "平方千米", "烙饼", "沏茶", "田忌赛马", "计算器")
# 除数是两位数的除法已移到四下；四上只会除以一位数，以及整十、整百数（去末尾的 0）
OK_DIVISORS = set(range(1, 10)) | {10, 100, 1000}


def hard_divisors(expr: str) -> list:
    """calc 里孩子还没学过的除法算式（除数不是一位数或整十、整百数）。"""
    out = []
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError:
        return out
    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Div, ast.FloorDiv, ast.Mod)) \
                and isinstance(node.right, ast.Constant) and type(node.right.value) is int \
                and node.right.value not in OK_DIVISORS:
            out.append(f"÷{node.right.value}")
    return out


# ---------------------------------------------------------------- 题目用到的工具函数（calc 里可以调用）
def read_num(n) -> str:
    """整数读成中文（人教版规则：每级中间的 0 读一个零，每级末尾的 0 不读）。支持到千亿。"""
    n = int(n)
    if n < 0 or n >= 10 ** 13:
        raise ValueError("read_num 只支持 0 ~ 9999999999999")
    if n == 0:
        return "零"
    digits, units = "零一二三四五六七八九", ["", "十", "百", "千"]

    def group(g: int, lead_zero: bool) -> str:
        """读一级（不足四位）。lead_zero：这一级前面已经读了一个「零」。"""
        s, zero = "", lead_zero
        for i, ch in enumerate(f"{g:04d}"):
            d = int(ch)
            if d == 0:
                if s:
                    zero = True            # 这一级开头的 0 不读；读到一半遇到的 0 才要补「零」
                continue
            if zero and s:
                s += "零"
            if not s and d == 1 and i == 2 and not zero:          # 这一级开头的十读「十」（十万），不读「一十万」
                s += "十"
                zero = False
                continue
            zero = False
            s += digits[d] + units[3 - i]
        return s

    levels = [(n // 10 ** 8) % 10000, (n // 10 ** 4) % 10000, n % 10000]
    out = ""
    for i, (g, unit) in enumerate(zip(levels, ("亿", "万", ""))):
        if g == 0:
            continue
        lead = bool(out) and g < 1000   # 前一级末尾是 0，这一级开头要读一个零
        out += "零" if lead else ""
        out += group(g, lead) + unit
    return out


def approx_yi(n) -> int:
    """省略亿位后面的尾数（四舍五入），返回多少亿。"""
    n = int(n)
    return (n + 5 * 10 ** 7) // 10 ** 8 if n >= 0 else -((-n + 5 * 10 ** 7) // 10 ** 8)


def cakes(n: int, cap: int, minutes: int) -> int:
    """烙饼：n 张饼，每锅 cap 张，每面 minutes 分钟，两面都烙，最少多少分钟。"""
    return (2 * n + cap - 1) // cap * minutes


def cheapest(total: int, boats) -> tuple:
    """租船最省钱：boats=[(限坐, 租金), ...]，返回各船条数（价钱相同取空位少的）。"""
    (c0, p0), (c1, p1) = boats
    best = None
    for n0 in range(total // c0 + 2):
        rest = total - n0 * c0
        if rest < 0:
            continue
        n1 = -(-rest // c1) if rest > 0 else 0
        key = (n0 * p0 + n1 * p1, n0 * c0 + n1 * c1 - total, -n0)
        if best is None or key < best[0]:
            best = (key, (n0, n1))
    return best[1]


FUNCS = {f.__name__: f for f in (read_num, approx_yi, cakes, cheapest)}


# ---------------------------------------------------------------- calc 算式求值（只认数字、四则运算和上面的函数）
def calc_value(expr: str):
    """把 calc 算式算出来：整数和小数都按分数精确计算。"""
    def ev(node):
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return Fraction(str(node.value))
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            return -ev(node.operand)
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod)):
            a, b = ev(node.left), ev(node.right)
            if isinstance(node.op, ast.Add):
                return a + b
            if isinstance(node.op, ast.Sub):
                return a - b
            if isinstance(node.op, ast.Mult):
                return a * b
            if isinstance(node.op, ast.FloorDiv):
                return a // b
            if isinstance(node.op, ast.Mod):
                return a % b
            return a / b
        if isinstance(node, ast.Tuple):
            return tuple(ev(x) for x in node.elts)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in FUNCS \
                and not node.keywords:
            return FUNCS[node.func.id](*[ev(a) for a in node.args])
        if isinstance(node, ast.Subscript):
            return ev(node.value)[int(ev(node.slice))]
        raise ValueError("算式里只能用数字、四则运算和题库工具函数")

    return ev(ast.parse(expr, mode="eval"))


def _same(value, answer: str) -> bool:
    """calc 的结果和 answer 是否一致（文本答案比文字，数值答案比大小）。"""
    if isinstance(value, (str, tuple)):
        return str(value) == answer.strip()
    try:
        return Fraction(answer.strip()) == Fraction(value)
    except (ValueError, ZeroDivisionError):
        return False


# ---------------------------------------------------------------- 解析文字里的算式
_EQ = re.compile(rf"(?<![\d.])({NUM}(?:\s*[×÷*/+\-]\s*{NUM})+)\s*=\s*({NUM})(?:\s*…+\s*(\d+))?")


def _solution_errors(text: str) -> list:
    errs = []
    body = re.sub(r"[（(][^（）()]*[）)]", "", text or "")          # 去掉（瓶）（元）这类单位
    for m in _EQ.finditer(body):
        lhs, rhs, rem = m.group(1), Fraction(m.group(2)), m.group(3)
        ops = re.findall(r"[×÷*/+\-]", lhs)
        try:
            if len(ops) == 1 and ops[0] in "÷/":
                a, b = Fraction(re.findall(NUM, lhs)[0]), Fraction(re.findall(NUM, lhs)[1])
                if rem is not None:                                 # 有余数：a ÷ b = 商……余数
                    r = Fraction(rem)
                    ok = a == rhs * b + r and 0 <= r < b
                else:
                    ok = a == rhs * b
            else:
                ok = calc_value(lhs.replace("×", "*").replace("÷", "/")) == rhs
        except Exception:
            ok = False
        if not ok:
            errs.append(f"解析里的算式不对：{m.group(0).strip()}")
    return errs


def _leaks(text: str, answer: str) -> bool:
    """这段文字里是否直接写着答案。"""
    if not text:
        return False
    if re.fullmatch(r"-?\d+(?:\.\d+)?", answer.strip()):           # 数值答案：按完整数字比对
        return any(x == answer.strip() for x in re.findall(NUM, text))
    parts = [p.strip() for p in re.split(r"[、，, ]+", answer.strip()) if len(p.strip()) >= 2]
    return any(p in text for p in parts)                            # 文字答案：两个字以上的片段


# ---------------------------------------------------------------- 单题检查
def _check(w, seen: set) -> list:
    if not isinstance(w, dict):
        return ["不是一道题的格式"]
    e = []
    pid = str(w.get("id", "?"))
    if isinstance(w.get("retired"), str) and w["retired"].strip():
        return []                                    # 主动下架的题：保留在文件里，不参与检查和练习

    def need(ok, msg):
        if not ok:
            e.append(msg)

    old = [kw for kw in OLD_BOOK_KW
           if kw in json.dumps({k: w.get(k) for k in ("topic", "stem", "solution", "check", "steps")},
                               ensure_ascii=False)]
    need(not old, f"旧教材内容 {'、'.join(old)}：2026 秋起四上换新教材，这一单元已移出本册，"
                  f"请改成新教材单元的题，或加上 retired 字段下架")

    need(re.fullmatch(r"wp\d{3}", pid) is not None, "编号应形如 wp001")
    need(pid not in seen, "编号重复")
    seen.add(pid)
    for k in ("topic", "source", "stem", "solution", "check"):
        need(isinstance(w.get(k), str) and w[k].strip(), f"缺少 {k}")
    steps = w.get("steps")
    if not isinstance(steps, list) or not steps:
        return e + ["没有分步问题"]
    for i, s in enumerate(steps):
        tag = f"第 {i + 1} 步"
        if not isinstance(s, dict):
            e.append(f"{tag} 格式不对")
            continue
        need(isinstance(s.get("q"), str) and s["q"].strip(), f"{tag} 缺少问题")
        kind = s.get("kind")
        need(kind in KINDS, f"{tag} kind 只能是 {'/'.join(KINDS)}")
        ans = s.get("answer")
        need(isinstance(ans, str) and ans.strip(), f"{tag} 缺少 answer")
        need(type(s.get("score")) is int and s["score"] > 0, f"{tag} score 应是正整数分")
        for k in ("hint", "template", "calc"):
            need(s.get(k) is None or isinstance(s[k], str), f"{tag} {k} 应是文字")
        acc = s.get("accept", [])
        need(isinstance(acc, list) and all(isinstance(a, str) for a in acc), f"{tag} accept 应是文字列表")
        if not isinstance(ans, str):
            continue
        if kind == "number":
            need(re.fullmatch(NUM, ans.strip()) is not None, f"{tag} 数值题的 answer 只能写数字（如 48），不要带单位")
            for a in (acc if isinstance(acc, list) else []):       # 认可的写法不能是另一个数，否则答错也会判对
                nums = re.findall(NUM, str(a))
                need(nums and nums[0] == ans.strip() and nums[-1] == ans.strip(),
                     f"{tag} accept 里的「{a}」和答案 {ans} 不是同一个数")

        # 2. 答案重算
        calc = s.get("calc")
        cn_num = bool(re.fullmatch(r"[零一二三四五六七八九十百千万亿、，,\s]+", ans.strip()))   # 中文数字作答（如大数读法）
        need(isinstance(calc, str) if kind in ("number", "expr") or cn_num else s.get("calc") is None or isinstance(calc, str),
             f"{tag} 是数值题，必须写 calc（重算答案的算式）" if not cn_num or kind in ("number", "expr")
             else f"{tag} 答案是中文数字，必须写 calc（如 read_num(...)）让程序重算一遍")
        value = err = None
        if isinstance(calc, str):
            hard = hard_divisors(calc)
            need(not hard, f"{tag} 用了除数是两位数的除法（{' '.join(hard)}）："
                           f"这一单元已移到四年级下册，请换成除数是一位数的数")
            try:
                value = calc_value(calc)
            except Exception as x:
                err = f"{tag} calc 算不出来：{x}"
            if err is None and not s.get("template") and not _same(value, ans):
                err = f"{tag} 答案不对：calc 算出来是 {value}，answer 写的是 {ans}"
            if err is None and s.get("template"):
                parts = [p.strip() for p in re.split(r"[、，,]", ans)]
                try:
                    filled = s["template"].format(*parts)
                    if filled != str(value):
                        err = f"{tag} 答案填进空里是「{filled}」，正确的是「{value}」"
                except (IndexError, KeyError):
                    err = f"{tag} template 的空位和答案对不上"
        if err:
            e.append(err)

        # 5. 不许提前泄露答案
        if _leaks(str(s.get("q", "")), ans):
            e.append(f"{tag} 题目文字{LEAK_NOTE}")
        if _leaks(str(s.get("hint") or ""), ans):
            e.append(f"{tag} 提示{LEAK_NOTE}")

    e += _solution_errors(w.get("solution", "") if isinstance(w.get("solution"), str) else "")
    # 4. 最后一步的答案要和答句一致
    last = steps[-1]
    if isinstance(last, dict) and isinstance(last.get("answer"), str) and isinstance(w.get("check"), str):
        ans = last["answer"].strip()
        parts = [ans] if re.fullmatch(NUM, ans) else [p.strip() for p in re.split(r"[、，, ]+", ans) if p.strip()]
        bad = [p for p in parts if (p not in [x.strip(".") for x in re.findall(NUM, w["check"])]
                                    if re.fullmatch(NUM, p) else p not in w["check"])]
        if bad:
            e.append(f"最后一步的答案「{'、'.join(bad)}」没有写进答句里")
    return e


def validate(bank) -> list:
    """返回和题库等长的检查结果：每道题一个列表，空列表表示通过。"""
    seen, out = set(), []
    for w in (bank if isinstance(bank, list) else []):
        try:
            out.append(_check(w, seen))
        except Exception as x:                      # 单题检查出意外也不能放过它
            out.append([f"检查时出错：{x}"])
    return out


def report(path) -> tuple:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    bank = data.get("bank", [])
    errs = validate(bank)
    return bank, errs


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "data" / "word_problems.json"
    bank, errs = report(target)
    bad = 0
    for w, es in zip(bank, errs):
        if es:
            bad += 1
            print(f"✗ {w.get('id') if isinstance(w, dict) else w}")
            for x in es:
                print(f"    - {x}")
    retired = [w.get("id") for w in bank if isinstance(w, dict) and w.get("retired")]
    print(f"应用题题库自检：共 {len(bank)} 题，{len(bank) - bad - len(retired)} 题通过，"
          f"{bad} 题不通过，{len(retired)} 题已主动下架{'（' + '、'.join(retired) + '）' if retired else ''}")
    sys.exit(1 if bad or not bank else 0)
