"""真题卷自检：每份试卷都要通过这里的检查，才会出现在「真题实战」里。

检查内容：
  1. 结构完整：试卷 id、标题、题目列表齐全，题号不重复，总分等于各题分值之和；
     选择题必须有选项，答案必须在选项里；每题有题干、答案、题型、分值；
  2. 解析里的算式要算得对（如 308×42=12936、250÷7=35……5）；
  3. 数学计算题的答案要算得对：题干里出现「a×b =（　　）」「a+b =（　　）」「a-b =（　　）」
     这类算式时，用程序重算一遍，结果必须是答案里的第一个数；
  4. 数学卷的教材范围（2026 秋起人教版四年级上册用新教材）：
     出现旧单元的关键词（公顷、平方千米、烙饼、沏茶、田忌赛马、计算器）不通过；
     出现除数是两位数的除法（如 912÷24、1600÷300）不通过——这一单元已移到四年级下册。

单独运行：python3 -m app.exam_check [试卷目录]   （有错时退出码为 1）
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

try:
    from . import wp_check
except ImportError:                      # 直接运行 python3 -m app.exam_check 时
    import wp_check

QTYPES = ("input", "choice", "judge")
BLANK = r"\s*[=＝]\s*[（(]\s*）?\s*[）)]?"          # =（　　）
_OPS = {"×": lambda a, b: a * b, "x": lambda a, b: a * b, "*": lambda a, b: a * b,
        "+": lambda a, b: a + b, "-": lambda a, b: a - b}
_CALCS = re.compile(rf"(?<![\d.])(\d+)\s*([{re.escape(''.join(_OPS))}])\s*(\d+){BLANK}")
_HARD_DIV = re.compile(r"[÷/]\s*(\d+)")


def _numbers(text: str) -> list:
    return re.findall(r"\d+(?:\.\d+)?", text or "")


def validate(paper: dict, path: str = "") -> list:
    """返回这份试卷的问题列表，空列表表示通过。"""
    if not isinstance(paper, dict):
        return ["不是一份试卷的格式"]
    e = []

    def need(ok, msg):
        if not ok:
            e.append(msg)

    pid = paper.get("id", path or "?")
    need(re.fullmatch(r"[a-z0-9_]+", str(pid)) is not None, "试卷 id 只能由小写字母、数字、下划线组成")
    need(isinstance(paper.get("title"), str) and paper["title"].strip(), "缺少标题 title")
    need(paper.get("subject") in ("math", "chinese"), f"subject 应为 math 或 chinese，现在是 {paper.get('subject')!r}")
    items = paper.get("items")
    if not isinstance(items, list) or not items:
        return e + ["没有题目"]

    # 1. 结构与分值
    seen, total, by_mod = set(), 0, {}
    for it in items:
        if not isinstance(it, dict):
            e.append("有一道题不是题目格式")
            continue
        iid = str(it.get("id", "?"))
        need(iid not in seen, f"题号重复：{iid}")
        seen.add(iid)
        need(isinstance(it.get("question"), str) and it["question"].strip(), f"{iid} 缺少题干")
        need(isinstance(it.get("answer"), str) and (it["answer"].strip() or it.get("essay")),
             f"{iid} 缺少答案" if not it.get("essay") else f"{iid} 习作题应标记 essay 并由家长纸笔评分")
        need(it.get("qtype") in QTYPES, f"{iid} qtype 只能是 input/choice/judge")
        need(type(it.get("score")) is int and it["score"] > 0, f"{iid} score 应是正整数分")
        need(isinstance(it.get("module"), str) and it["module"].strip(), f"{iid} 缺少所属模块 module")
        if it.get("qtype") == "choice":
            opts = it.get("options")
            need(isinstance(opts, list) and len(opts) >= 2, f"{iid} 选择题至少要有 2 个选项")
            need(isinstance(opts, list) and it.get("answer") in opts, f"{iid} 选择题的答案必须是选项之一")
        if isinstance(it.get("score"), int):
            total += it["score"]
            by_mod[it.get("module", "")] = by_mod.get(it.get("module", ""), 0) + it["score"]
    need(total == paper.get("total_score"), f"各题分值合计 {total} 分，和 total_score（{paper.get('total_score')}）不一致")
    for m in paper.get("modules") or []:
        brief = re.search(r"共\s*(\d+)\s*分", str(m.get("brief", "")))
        if brief:
            need(int(brief.group(1)) == by_mod.get(m.get("label"), 0),
                 f"模块「{m.get('label')}」标注 {brief.group(1)} 分，实际题目合计 {by_mod.get(m.get('label'), 0)} 分")
        need(m.get("label") in by_mod, f"模块「{m.get('label')}」下面没有题目")

    if paper.get("subject") != "math":
        return e
    raw = json.dumps(items, ensure_ascii=False)

    # 4. 教材范围
    old = [kw for kw in wp_check.OLD_BOOK_KW if kw in raw]
    need(not old, f"出现旧教材内容 {'、'.join(old)}：2026 秋起四上换新教材，已移出本册，请替换这些题")
    for it in items:
        if not isinstance(it, dict):
            continue
        hard = [d for d in _HARD_DIV.findall(str(it.get("question", "")) + str(it.get("explanation", "")))
                if int(d) not in wp_check.OK_DIVISORS]
        need(not hard, f"{it.get('id')} 用了除数是两位数的除法（{'、'.join('÷' + d for d in hard)}）：已移到四年级下册")

    # 2. 解析里的算式
    for it in items:
        if isinstance(it, dict):
            e += _solution_errors(str(it.get("explanation", "")), f"题目 {it.get('id')} 的解析")

    # 3. 计算题答案重算
    for it in items:
        if not isinstance(it, dict) or it.get("qtype") != "input":
            continue
        calcs = [(int(a), int(b), _OPS[op], f"{a}{op}{b}") for a, op, b in
                 _CALCS.findall(str(it.get("question", "")))]
        got = [int(float(x)) for x in _numbers(str(it.get("answer", "")))]
        want = [f(a, b) for a, b, f, _ in calcs]
        if len(calcs) == 1:                     # 只有一个算式：答案里的第一个数就是得数
            need(got and got[0] == want[0],
                 f"{it.get('id')} 答案不对：{calcs[0][3]} 应等于 {want[0]}，答案里写的是 {got[0] if got else '空'}")
        elif calcs:                             # 多个算式：按顺序和答案里靠前的几个数一一对应（估算等得数排在后面）
            need(got[:len(want)] == want, f"{it.get('id')} 答案不对：各算式得数依次应是 {want}，答案里写的是 {got}")
    return e


def _solution_errors(text: str, where: str) -> list:
    return [f"{where}{msg}" for msg in wp_check._solution_errors(text)]


def check_dir(folder: Path) -> dict:
    """检查一个目录下所有试卷：{试卷 id: 问题列表}。"""
    out = {}
    for path in sorted(Path(folder).glob("*.json")):
        try:
            out[path.stem] = validate(json.loads(path.read_text(encoding="utf-8")), path.name)
        except Exception as x:                     # 读不出来、格式坏了，也不能让它上线
            out[path.stem] = [f"读取或检查时出错：{x}"]
    return out


if __name__ == "__main__":
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "data" / "exam_papers"
    res = check_dir(folder)
    bad = 0
    for pid, errs in res.items():
        if errs:
            bad += 1
            print(f"✗ {pid}")
            for x in errs:
                print(f"    - {x}")
    print(f"试卷自检：共 {len(res)} 份，{len(res) - bad} 份通过，{bad} 份不通过")
    sys.exit(1 if bad or not res else 0)
