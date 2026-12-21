#!/usr/bin/env python3
"""学习门户后端：今日任务 / 诊断练习 / 错题本 / 编程任务卡 / 家长统计。
上游 KG：8095（语数英）、8096（图形化编程）。判分在本层（数字题数值精确比较，
修正 KG 文本相似判分对数字题的误判），根因追溯委托 KG /api/diagnose/{id}。"""
from __future__ import annotations

import functools
import hmac
import json
import os
import random
import re
import shutil
import sqlite3
import threading
import time
import unicodedata
import uuid
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path

import urllib.request
from urllib.parse import urlencode

from fastapi import FastAPI, File, Header, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware

import exam_check
import wp_check
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

DATA_DIR = Path(os.environ.get("PORTAL_DATA", "/data"))
KGDATA_DIR = Path(os.environ.get("KG_DATA", "/kgdata"))
DB_PATH = DATA_DIR / "portal.db"
UPLOAD_DIR = DATA_DIR / "uploads"
PARENT_PIN = os.environ.get("PARENT_PIN", "")
UPSTREAM = {
    "math": ("http://cn-knowledge-graph:8080", "数学", 4),
    "chinese": ("http://cn-knowledge-graph:8080", "语文", 4),
    "english": ("http://cn-knowledge-graph:8080", "英语", 4),
    "programming": ("http://ccl-knowledge-graph:8080", "图形化编程", 4),
}
SUBJECT_LABEL = {"math": "数学", "chinese": "语文", "english": "英语(KET)", "programming": "编程(Scratch四级)"}
DEEP_URL = os.environ.get("DEEPTUTOR_URL", "http://localhost:3782")

app = FastAPI(title="Study Portal")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


# ---------------------------------------------------------------- db
def db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    with closing(db()) as c:
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS tasks(
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              day TEXT NOT NULL, subject TEXT NOT NULL, type TEXT NOT NULL,
              title TEXT NOT NULL, reason TEXT DEFAULT '', minutes INTEGER DEFAULT 10,
              payload TEXT DEFAULT '{}', done INTEGER DEFAULT 0,
              done_at TEXT DEFAULT '', UNIQUE(day, subject, type, title)
            );
            CREATE TABLE IF NOT EXISTS sessions(
              id TEXT PRIMARY KEY, subject TEXT, items TEXT, created_at TEXT
            );
            CREATE TABLE IF NOT EXISTS exam_sessions(
              id TEXT PRIMARY KEY, subject TEXT, paper_id TEXT, items TEXT, created_at TEXT
            );
            CREATE TABLE IF NOT EXISTS exam_results(
              id INTEGER PRIMARY KEY AUTOINCREMENT, paper_id TEXT, subject TEXT,
              score INTEGER, total INTEGER, created_at TEXT
            );
            CREATE TABLE IF NOT EXISTS wp_results(
              id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT, wid TEXT, topic TEXT,
              score REAL, full REAL, steps TEXT, created_at TEXT
            );
            CREATE TABLE IF NOT EXISTS reading_results(
              id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT, aid TEXT, title TEXT,
              score REAL, full REAL, results TEXT, created_at TEXT
            );
            CREATE TABLE IF NOT EXISTS ccl_plan_state(
              n INTEGER PRIMARY KEY, done_at TEXT, note TEXT
            );
            CREATE TABLE IF NOT EXISTS events(
              id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT, kind TEXT,
              subject TEXT, topic_id TEXT, detail TEXT, created_at TEXT
            );
            CREATE TABLE IF NOT EXISTS wrongbook(
              topic_id TEXT PRIMARY KEY, subject TEXT, name TEXT DEFAULT '',
              question TEXT, answer TEXT,
              last_wrong TEXT, right_streak INTEGER DEFAULT 0, retries INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS mastery(
              topic_id TEXT PRIMARY KEY, subject TEXT, name TEXT DEFAULT '',
              score REAL, updated_at TEXT
            );
            CREATE TABLE IF NOT EXISTS prog_state(
              task_id TEXT PRIMARY KEY, status TEXT DEFAULT 'todo',
              upload TEXT DEFAULT '', verified INTEGER DEFAULT 0,
              checklist TEXT DEFAULT '[]', updated_at TEXT
            );
            CREATE TABLE IF NOT EXISTS ccl_lesson(
              topic_id TEXT PRIMARY KEY, status TEXT DEFAULT 'todo',
              best REAL DEFAULT 0, attempts INTEGER DEFAULT 0, updated_at TEXT
            );
            """
        )
        c.commit()
        cols = {r["name"] for r in c.execute("PRAGMA table_info(wrongbook)")}
        if "stage" not in cols:            # 间隔复习迁移：已连对 2 次的视为清剿，其余今天到期
            c.execute("ALTER TABLE wrongbook ADD COLUMN stage INTEGER DEFAULT 0")
            c.execute("ALTER TABLE wrongbook ADD COLUMN next_review TEXT DEFAULT ''")
            c.execute("UPDATE wrongbook SET stage=? WHERE right_streak>=2", (SRS_DONE,))
            c.execute("UPDATE wrongbook SET next_review=? WHERE right_streak<2",
                      (date.today().isoformat(),))
            c.commit()


# 错题间隔复习：stage 0 = 错后第 1 天，1 = 第 3 天，2 = 第 7 天，3 = 已清剿
SRS_GAPS = [1, 2, 4]          # 每过一关，距下次复习的天数（累计即第 1/3/7 天）
SRS_DONE = len(SRS_GAPS)
SRS_OPEN = f"stage<{SRS_DONE}"
SRS_DUE = f"stage<{SRS_DONE} AND next_review<=?"


def srs_after_right(stage: int, today: date) -> tuple[int, str]:
    """到期复习答对：进入下一阶段，返回 (新阶段, 下次复习日；清剿则为空)。"""
    stage += 1
    if stage >= SRS_DONE:
        return SRS_DONE, ""
    return stage, (today + timedelta(days=SRS_GAPS[stage])).isoformat()


init_db()


# ---------------------------------------------------------------- 安全写入 / 并发锁
_FILE_LOCK = threading.RLock()


def _write_json(path, obj, indent=None) -> None:
    """原子写：同目录临时文件 + fsync + os.replace，断电也不会留下半截 JSON。"""
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{threading.get_ident()}.tmp")
    data = json.dumps(obj, ensure_ascii=False, indent=indent)
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _locked(fn):
    """钱包等读-改-写状态串行化，防止两个请求同时写互相覆盖。"""
    @functools.wraps(fn)
    def inner(*a, **k):
        with _FILE_LOCK:
            return fn(*a, **k)
    return inner


def log_event(kind: str, subject: str, topic_id: str, detail: dict | str = "") -> None:
    with closing(db()) as c:
        c.execute(
            "INSERT INTO events(day,kind,subject,topic_id,detail,created_at) VALUES(?,?,?,?,?,?)",
            (date.today().isoformat(), kind, subject, topic_id,
             detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False),
             datetime.now().isoformat(timespec="seconds")),
        )
        c.commit()


# ---------------------------------------------------------------- upstream
def kg_get(base: str, path: str, params: dict | None = None):
    url = base + path + ("?" + urlencode(params) if params else "")
    with urllib.request.urlopen(url, timeout=15) as r:
        return json.loads(r.read().decode())


def route(subject: str):
    if subject not in UPSTREAM:
        raise HTTPException(400, f"unknown subject {subject}")
    return UPSTREAM[subject]


# ---------------------------------------------------------------- grading
_EQUIV = {
    "对": {"对", "对呀", "正确", "是的", "是", "true", "能", "可以", "可行", "会", "yes"},
    "不对": {"不对", "错", "错误", "不是", "否", "false", "不能", "不可以", "不会", "no"},
}


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", str(s or "")).lower().strip()
    return re.sub(r"[\s,，。.;；:：!！?？\"'“”‘’()（）\[\]【】]", "", s)


_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")


def grade_answer(user: str, correct: str) -> float:
    u, c = norm(user), norm(correct)
    if not u:
        return 0.0
    if u == c:
        return 1.0
    nu, nc = _NUM_RE.findall(u), _NUM_RE.findall(c)
    if nc:  # 数字题：数值精确比较，不做文本相似
        return 1.0 if nu and nu[0] == nc[0] else 0.0
    if c in _EQUIV and u in _EQUIV[c]:
        return 1.0
    for key, words in _EQUIV.items():
        if (c == key or c in words) and (u == key or u in words):
            return 1.0
    if u in c or c in u:
        return 0.9
    return 0.0


# ---------------------------------------------------------------- daily tasks
# ---------------------------------------------------------------- 期末复习计划（四上·五周滚动：数学+语文双科）
REVIEW_START = date(2026, 12, 14)          # 第 1 周周一
# 数学按 2026 秋起使用的人教版新教材（四年级上册）安排：
#   一 万以上数的认识（含综合与实践「1亿有多大」）  二 角的度量  三 多位数乘两位数
#   四 加法模型和乘法模型  五 平行四边形和梯形  六 条形统计图  七 复习与关联
#   （含综合与实践「寻找宝藏」、数学广角「鸡兔同笼」）
# 旧教材里的「公顷和平方千米」「除数是两位数的除法」「数学广角——优化」已不在本册。
# 知识图谱里仍把个别旧单元标成四上，所以组卷时按下面的单元名做白名单，不在名单里的一律不出。
MATH4_UNITS = ("万以上数的认识", "角的度量", "多位数乘两位数", "加法模型和乘法模型",
               "平行四边形和梯形", "条形统计图", "寻找宝藏", "鸡兔同笼")


def _math4_in_scope(t: dict) -> bool:
    """这个知识点是否属于新教材四年级上册（chapter 含新教材单元名，且是上册）。"""
    ch = t.get("chapter") or ""
    return (t.get("semester") == "上") and any(k in ch for k in MATH4_UNITS)


REVIEW_WEEKS = {
    "math": [
        {"kw": ["万以上数的认识", "多位数乘两位数"],       "label": "①大数 + ③乘法"},
        {"kw": ["角的度量", "平行四边形和梯形"],           "label": "②角 + ⑤四边形"},
        {"kw": ["加法模型和乘法模型"],                    "label": "④加法模型和乘法模型"},
        {"kw": ["条形统计图", "鸡兔同笼", "寻找宝藏"],     "label": "⑥统计 + 鸡兔同笼 + 寻找宝藏"},
        {"kw": list(MATH4_UNITS),                         "label": "⑦复习与关联 · 综合冲刺"},
    ],
    "chinese": [
        {"kw": ["上册 第1单元", "上册 第2单元"],           "label": "①自然奇观 + ②提问策略"},
        {"kw": ["上册 第3单元"],                          "label": "③连续观察 + 古诗默写"},
        {"kw": ["上册 第4单元", "上册 第5单元"],           "label": "④神话 + ⑤写一件事"},
        {"kw": ["上册 第6单元", "上册 第7单元"],           "label": "⑥写景物 + ⑦成长故事"},
        {"kw": ["上册 第8单元"],                          "label": "⑧立志报国 + 综合冲刺"},
    ],
}


def review_week_of(day: date) -> int:
    """日期落在复习第几周（1..5，提前/超期都夹紧到边界）。"""
    return max(1, min(5, (day - REVIEW_START).days // 7 + 1))


# ---------------------------------------------------------------- 周计划数据（KET 19 周 / 图形化四级 36 课）
KET_PLAN_PATH = DATA_DIR / "ket_plan.json"
CCL_PLAN_PATH = DATA_DIR / "ccl_plan.json"
# 实际开课日：资料第 3 周（计划里的第一周）内容忽略，今天起从第 4 周第 1 天逐日推进。
# 想换开课日/起始周，只改下面两个常量即可。
KET_START = date(2026, 12, 18)
KET_START_WEEK = 4
_plan_cache: dict = {}


def _plan_json(path: Path) -> dict:
    if not path.exists():
        return {}
    mt = path.stat().st_mtime
    key = path.name
    if _plan_cache.get(key, {}).get("mt") != mt:
        _plan_cache[key] = {"mt": mt, "data": json.loads(path.read_text(encoding="utf-8"))}
    return _plan_cache[key]["data"]


def _ket_plan_data() -> dict:
    return _plan_json(KET_PLAN_PATH)


# 特殊日分三类：
#   weekend —— 需要整块时间（模考/整卷/计时…），落在工作日就挪到最近的周末
#   pinned  —— 硬日期（缴费截止、赴考、准考证…），固定不动
#   其余为普通日
KET_WEEKEND_KW = ("模考", "整卷", "计时", "单项测", "合练", "全流程", "纸笔流程")
KET_PINNED_KW = ("排工作日", "报名截止", "赴考", "减量周", "准考证", "考场地址")
KET_FOLLOW_KW = ("归因", "复盘", "讲评", "订正")      # 模考挪动后，紧跟的复盘日跟着挪到次日
KET_SWAP_WINDOW = 21                                  # 最多往后找 3 周的周末
KET_LIGHT_WEEK = 20                                   # 考前减量周（含考试周）：周末只留给模考


def _ket_special_kind(dd: dict) -> str:
    """'' 普通日；'weekend' 需要整块时间（应放周末）；'pinned' 硬日期（固定不动）。"""
    if not dd.get("special"):
        return ""
    t = dd.get("title", "")
    if any(k in t for k in KET_PINNED_KW):
        return "pinned"
    return "weekend" if any(k in t for k in KET_WEEKEND_KW) else ""


def _ket_weight(dd: dict) -> int:
    """抢周末的优先级：模考 5 > 读写合卷 3 > 整卷/单项测 2 > 其他 1。"""
    t = dd.get("title", "")
    if "模考" in t:
        return 5
    if "合练" in t or "计时训练" in t or ("整卷" in t and ("读" in t or "写" in t)):
        return 3
    if "整卷" in t or "单项测" in t:
        return 2
    return 1


_ket_sched: dict = {}


def _ket_schedule() -> tuple:
    """(seq, assign)：seq = 从起始周起的计划日序列；assign[i] = 开课日第 i 天放的计划日序号。

    规则：默认逐日推进；需要整块时间的特殊日若落在工作日，就与最近一个
    「周末且那天内容优先级更低」的日子对调；硬日期类固定不动；考前减量周的周末只留给模考；
    总天数与起止日期不变（不整体顺延）。"""
    weeks = _ket_plan_data().get("weeks") or []
    key = (KET_PLAN_PATH.stat().st_mtime if KET_PLAN_PATH.exists() else 0, KET_START, KET_START_WEEK)
    if _ket_sched.get("key") == key:
        return _ket_sched["val"]
    seq = [(w, d) for w in weeks if w["week"] >= KET_START_WEEK for d in w["days"]]
    n = len(seq)
    days = [KET_START + timedelta(days=i) for i in range(n)]
    light_from = next((days[i] for i in range(n) if seq[i][0]["week"] == KET_LIGHT_WEEK), None)
    assign = list(range(n))
    pos = {i: i for i in range(n)}

    def place(idx: int) -> bool:
        p = pos[idx]
        if days[p].weekday() in (5, 6):
            return False
        wcur = _ket_weight(seq[idx][1])
        for off in range(1, KET_SWAP_WINDOW + 1):
            q = p + off
            if q >= n:
                break
            if days[q].weekday() not in (5, 6):
                continue
            if light_from and days[q] >= light_from and wcur < 5:
                continue                       # 减量/考试周的周末只留给模考
            j = assign[q]
            kj = _ket_special_kind(seq[j][1])
            if kj == "pinned":
                continue
            if kj == "weekend" and _ket_weight(seq[j][1]) >= wcur:
                continue
            assign[p], assign[q] = j, idx
            pos[j], pos[idx] = p, q
            return True
        return False

    order = sorted([i for i in range(n) if _ket_special_kind(seq[i][1]) == "weekend"],
                   key=lambda i: (-_ket_weight(seq[i][1]), i))
    for _ in range(4):                         # 抢占后可能把别的整卷挤到工作日，迭代到稳定
        if not sum(1 for i in order if place(i)):
            break
    for i in order:                            # 复盘日跟随：模考挪到周末后，复盘内容跟到次日
        if _ket_weight(seq[i][1]) < 5:
            continue
        p, nxt = pos[i], i + 1
        q = p + 1
        if q >= n or nxt >= n or pos[nxt] == q:
            continue
        if _ket_special_kind(seq[nxt][1]) != "" or not any(k in seq[nxt][1].get("title", "") for k in KET_FOLLOW_KW):
            continue
        j, pn = assign[q], pos[nxt]
        kj = _ket_special_kind(seq[j][1])
        if kj == "pinned" or (kj == "weekend" and _ket_weight(seq[j][1]) >= 5):
            continue
        assign[q], assign[pn] = nxt, j
        pos[nxt], pos[j] = q, pn
    _ket_sched.update(key=key, val=(seq, assign))
    return seq, assign


def _ket_day_ctx(day: date) -> dict:
    """当天 KET 计划：{week, day, week_info, day_info, moved, plan_date}；计划用完返回 {}。"""
    seq, assign = _ket_schedule()
    if not seq:
        return {}
    if day < KET_START:                        # 开课日之前不提前排
        w, dd = seq[0]
        return {"week": w["week"], "day": dd["day"], "week_info": w, "day_info": dd,
                "moved": False, "plan_date": KET_START.isoformat()}
    i = (day - KET_START).days
    if i >= len(seq):
        return {}
    idx = assign[i]
    w, dd = seq[idx]
    return {"week": w["week"], "day": dd["day"], "week_info": w, "day_info": dd,
            "moved": idx != i, "plan_date": (KET_START + timedelta(days=idx)).isoformat()}


def _ket_day_word_ids(day: date, learned: dict | None = None) -> list:
    """当天要在【单词记忆】里认的词：认读周 = 作业纸当天那批；拼写周 = 当天要拼的那批（先记后默，默写只考记过的词）。"""
    ctx = _ket_day_ctx(day)
    dd = ctx.get("day_info") or {}
    ids = [w[2] for w in dd.get("words", []) if w[2]]
    if (ctx.get("week_info") or {}).get("word_mode") == "spell":
        ids += [i for i in _ket_spell_ids(day) if i not in ids]
    if learned is not None:
        ids = [i for i in ids if i not in learned]
    return ids


def _ket_spell_ids(day: date) -> list:
    """当天要拼的词：整周拼写词表按 7 天均分。"""
    ctx = _ket_day_ctx(day)
    spell = [x[2] for x in (ctx.get("week_info") or {}).get("spell", []) if x[2]]
    if not spell:
        return []
    d = ctx["day"]
    per = -(-len(spell) // 7)
    return spell[(d - 1) * per: d * per]


def _ket_review_cap(day: date) -> int:
    ctx = _ket_day_ctx(day)
    w = ctx.get("week_info") or {}
    if w.get("word_mode") == "quick":        # 词表快过周：多刷一些
        return 40
    if w.get("week") in (20, 21):            # 考前减量周 / 考试周
        return 10
    return KET_REVIEW_CAP


def _plan_min(s, default: int) -> int:
    m = re.search(r"(\d+)", str(s or ""))
    return int(m.group(1)) if m else default


def _ccl_plan() -> dict:
    return _plan_json(CCL_PLAN_PATH)


def _ccl_lessons() -> list:
    return _ccl_plan().get("lessons") or []


def _ccl_done_map() -> dict:
    with closing(db()) as c:
        return {r["n"]: r["done_at"] for r in c.execute("SELECT n, done_at FROM ccl_plan_state")}


def _ccl_next_lesson() -> dict | None:
    """最早一节没上的课（漏课自动排队，后面的课跟着顺延）。"""
    done = _ccl_done_map()
    return next((l for l in _ccl_lessons() if l["n"] not in done), None)


def _ccl_done_in_week(day: date) -> int:
    y, wk, _ = day.isocalendar()
    n = 0
    with closing(db()) as c:
        rows = c.execute("SELECT done_at FROM ccl_plan_state").fetchall()
    for r in rows:
        try:
            dd = date.fromisoformat((r["done_at"] or "")[:10])
        except Exception:
            continue
        if dd.isocalendar()[:2] == (y, wk):
            n += 1
    return n


# 法定节假日不上课（教案已把第 06 课调出元旦、第 21 课调出春节；这两天按教案放行）
CCL_HOLIDAYS = {"2027-01-01", "2027-01-02", "2027-02-05", "2027-02-06"}


def _ccl_lesson_for(day: date) -> dict | None:
    """当天该上哪一课：
    - 上课日 = 二/四/六，或日历上排了课的那天（含调期到周日的课）；
    - 取最早没上的课（漏课自动顺延排队，后面的课跟着后移）；
    - 还没到这一课的日子不提前上；本周已上满 3 次不加课（教案：不补成一周 4 次）。"""
    iso = day.isoformat()
    lessons = _ccl_lessons()
    on_cal = next((l for l in lessons if l.get("iso") == iso), None)
    if day.weekday() not in (1, 3, 5) and not on_cal:
        return None
    if iso in CCL_HOLIDAYS and not on_cal:      # 节假日不补课（顺延到下一个上课日）
        return None
    if _ccl_done_in_week(day) >= 3:
        return None
    nxt = _ccl_next_lesson()
    if not nxt or nxt.get("iso", "") > iso:
        return None
    return nxt


def generate_daily(day: str) -> int:
    wd = datetime.strptime(day, "%Y-%m-%d").weekday()  # 0=周一
    tasks = []
    wk = review_week_of(datetime.strptime(day, "%Y-%m-%d").date())
    m_label = REVIEW_WEEKS["math"][wk - 1]["label"]
    c_label = REVIEW_WEEKS["chinese"][wk - 1]["label"]
    d_day = datetime.strptime(day, "%Y-%m-%d").date()
    kctx = _ket_day_ctx(d_day)
    if kctx:                                # 按《KET 19 周计划》排：认词/拼写 + 当天主项 + 听英语
        kw, kd = kctx["week_info"], kctx["day_info"]
        head = f"KET 第{kctx['week']}周第{kctx['day']}天"
        mode = kw.get("word_mode")
        if kd.get("special"):               # ★ 整卷/模考/口语课/考务日：认词与听英语清零
            note = f"{kw.get('stage', '')} · 按当天时间表走，做完就停"
            if kctx.get("moved"):
                note += f"（原定 {kctx.get('plan_date', '')}，已挪到周末）"
            tasks.append(("english", "ketmain", f"{head} ★ {kd.get('title', '')}",
                          note, kd.get("minutes", kw.get("cap", 40))))
        else:
            kid = kd.get("kid", [])
            n_new = len(_ket_day_word_ids(d_day))
            n_spell = len(_ket_spell_ids(d_day))
            topic = (kd.get("topic") or "").split("（")[0]
            if mode == "read" and n_new:
                tasks.append(("english", "vocab", f"{head} 认词：{topic}（{n_new} 词）",
                              "看图选义 · 自动发音 · 不要求默写", _plan_min(kid[0]["min"] if kid else "", 10)))
            elif mode == "spell" and n_spell:
                tasks.append(("english", "vocab", f"{head} 先记拼写词（{n_spell} 词）",
                              "先在单词记忆里把今天的拼写词认一遍 · 再去默写", 8))
                tasks.append(("english", "dict", f"{head} 拼写听写（{n_spell} 词）",
                              "听音/看中文拼写 · 写错抄 3 遍进错词本", _plan_min(kid[0]["min"] if kid else "", 10)))
            elif mode == "quick":
                tasks.append(("english", "vocab", f"{head} 词表快过（到期复习 {_ket_review_cap(d_day)} 词）",
                              "官方单词表快过 · 只标完全陌生的，不抄不背", _plan_min(kid[0]["min"] if kid else "", 12)))
            else:
                tasks.append(("english", "vocab", f"{head} 保温：无新词，只过到期复习词",
                              "翻错词本 · 复习队列自动优先", _plan_min(kid[0]["min"] if kid else "", 8)))
            if len(kid) > 1:
                tasks.append(("english", "ketmain", f"{head} 主项：{kid[1].get('what', '')[:30]}",
                              "线下完成（作业纸 / 教材）· 做完点打卡", _plan_min(kid[1].get("min"), 15)))
            if len(kid) > 2:
                tasks.append(("english", "listening", f"{head} 听英语（{kid[2].get('min', '')}）",
                              "精听一段 + 跟读 · 不必听懂每一句", _plan_min(kid[2].get("min"), 10)))
            # 错词重拼：错词攒到 5 个以上、且不是减负周/模考日才加（计划里第 6、7 天常要补错词本）
            try:
                n_rev = sum(1 for w in _dict_state()["wrong"].values() if w["streak"] < 2)
            except Exception:
                n_rev = 0
            if n_rev >= 5 and kw.get("cap", 40) >= 35 and mode != "spell":
                tasks.append(("english", "dict", f"错词重拼（待消灭 {n_rev} 词）", "复习队列自动优先", 8))
    else:                                   # 没有计划数据时退回固定节奏
        tasks.append(("english", "vocab", f"KET 背单词（新词 {_ket_unit_size()} + 复习）", "看图选义 · 自动发音 · A2 例句", 10))
        if wd in (0, 2, 4):
            tasks.append(("english", "dict", "KET 听写（今日词 + 错词）", "背完单词再来，拼写零容错", 6))
    tasks.append(("math", "diagnose", f"数学复习：{m_label}（10 题）",
                  f"期末计划第 {wk} 周 · 上册单元自动组卷", 10))
    if wd % 2 == 0:
        tasks.append(("chinese", "diagnose", f"语文复习：{c_label}（8 题）",
                      f"期末计划第 {wk} 周 · 上册单元自动组卷", 8))
    else:                                  # 听力日：保留听力，另加 5 道语文小练，语文每天不断档
        tasks.append(("chinese", "diagnose", f"语文小练：{c_label}（5 题）",
                      f"期末计划第 {wk} 周 · 上册单元自动组卷", 5))
    if _ccl_lessons():                     # 图形化四级 36 课教案：二/四/六各一次，35 分钟（模考 90 分钟）
        lesson = _ccl_lesson_for(d_day)     # 漏课自动顺延排队；本周上满 3 次就不再加课
        if lesson:
            over = lesson.get("iso", "") < day
            tasks.append(("programming", "ccl",
                          f"编程课：第{lesson['n']:02d}课《{lesson['title']}》" + ("（顺延）" if over else ""),
                          (f"原定 {lesson.get('date', '')} 没上，按教案顺延到今天" if over
                           else f"{lesson.get('stage', '')} · 目标：{lesson.get('goal', '')[:26]}"),
                          lesson.get("minutes", 35)))
    elif wd in (1, 3):                     # 没有教案数据时退回知识点闯关
        tasks.append(("programming", "ccl", "编程闯关：学一个新知识点", "看懂→动手做→点学会了", 15))
    elif wd == 5:
        with closing(db()) as c:
            done_ids = {r["task_id"] for r in c.execute(
                "SELECT task_id FROM prog_state WHERE status IN ('done','verified')")}
        prog = load_prog_tasks()
        nxt = next((t for t in prog if t["id"] not in done_ids), None)
        if nxt:
            tasks.append(("programming", "code", f"创作课：{nxt['title']}",
                          "想做就做，做完导出 .sb3 上传", nxt["minutes"]))
    with closing(db()) as c:
        n_wrong = c.execute(f"SELECT COUNT(*) n FROM wrongbook WHERE {SRS_DUE}", (day,)).fetchone()["n"]
    if n_wrong >= 3:
        tasks.append(("review", "review", f"错题回访（今日到期 {n_wrong} 题）",
                      "错后第 1 / 3 / 7 天各回访一次，三关全过即清剿", min(15, 4 + n_wrong)))
    if wd in (2, 5, 6):                   # 应用题特训：周三/周六/周日
        tasks.append(("math", "wordproblem", "数学应用题特训（3 题 · 分步作答）",
                      "广州期末风格 · 算式过程分 + 答案分", 10))
    if wd in (5, 6):                      # 阅读特训：周六/周日
        tasks.append(("chinese", "reading", "语文阅读特训（一篇 · 分层作答）",
                      "广州期末风格 · 信息提取 + 词句理解 + 主旨开放", 15))
    inserted = 0
    with closing(db()) as c:
        for subj, ttype, title, reason, minutes in tasks:
            if c.execute("SELECT 1 FROM tasks WHERE day=? AND subject=? AND type=?",
                         (day, subj, ttype)).fetchone():
                continue      # 同日同类任务只排一条（改文案后不会重复生成）
            try:
                c.execute(
                    "INSERT INTO tasks(day,subject,type,title,reason,minutes) VALUES(?,?,?,?,?,?)",
                    (day, subj, ttype, title, reason, minutes))
                inserted += 1
            except sqlite3.IntegrityError:
                pass
        c.commit()
    return inserted


def load_prog_tasks():
    p = KGDATA_DIR / "programming_tasks.json"
    if not p.exists():
        return []
    return json.loads(p.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- 每日备份
BACKUP_DIR = Path(os.environ.get("BACKUP_DIR", "/backups"))
BACKUP_KEEP_DAYS = int(os.environ.get("BACKUP_KEEP_DAYS", "14"))
BACKUP_JSON = ["af_wallet.json", "ket_progress.json", "ket_dict_progress.json",
               "listening_progress.json"]


def run_backup(tag: str = "") -> dict:
    """快照到 /backups/YYYY-MM-DD[-tag]/：portal.db 用 SQLite 在线备份（写入中也一致），
    状态 JSON 与作品 uploads 直接复制；听力音频可重建，不备份。"""
    day = date.today().isoformat()
    dest = BACKUP_DIR / (day + (f"-{tag}" if tag else ""))
    tmp = BACKUP_DIR / f".{dest.name}.partial"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    with closing(db()) as src, closing(sqlite3.connect(tmp / "portal.db")) as dst:
        src.backup(dst)
    files = ["portal.db"]
    with _FILE_LOCK:
        for name in BACKUP_JSON:
            f = DATA_DIR / name
            if f.exists():
                shutil.copy2(f, tmp / name)
                files.append(name)
    if UPLOAD_DIR.exists() and any(UPLOAD_DIR.iterdir()):
        shutil.copytree(UPLOAD_DIR, tmp / "uploads")
        files.append("uploads/")
    shutil.rmtree(dest, ignore_errors=True)
    tmp.rename(dest)
    # 清理过期快照（按目录名日期判断，手动 tag 快照同样计入）
    cutoff = (date.today() - timedelta(days=BACKUP_KEEP_DAYS)).isoformat()
    removed = []
    for d in BACKUP_DIR.iterdir():
        if d.is_dir() and not d.name.startswith(".") and d.name[:10] < cutoff \
                and re.match(r"\d{4}-\d{2}-\d{2}", d.name):
            shutil.rmtree(d, ignore_errors=True)
            removed.append(d.name)
    return {"ok": True, "path": str(dest), "files": files, "removed": removed}


def _restore_from_backup(name: str):
    """从最近一份可读快照里取回某个 JSON（钱包损坏时用），没有则返回 None。"""
    if not BACKUP_DIR.exists():
        return None
    cands = [x / name for x in BACKUP_DIR.iterdir()
             if x.is_dir() and re.match(r"\d{4}-\d{2}-\d{2}", x.name) and (x / name).exists()]
    for f in sorted(cands, key=lambda f: f.stat().st_mtime, reverse=True):   # 最新快照优先
        try:
            return json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
    return None


def _backup_loop() -> None:
    """启动时检查一次，之后每 6 小时检查：当天还没有快照就补一份（白天开着就能备上）。"""
    while True:
        try:
            if BACKUP_DIR.exists() and not (BACKUP_DIR / date.today().isoformat()).exists():
                r = run_backup()
                print(f"[backup] {r['path']} files={r['files']} removed={r['removed']}", flush=True)
        except Exception as e:                       # 备份失败不影响学习功能
            print(f"[backup] failed: {e}", flush=True)
        time.sleep(6 * 3600)


@app.on_event("startup")
def _start_backup_thread() -> None:
    threading.Thread(target=_backup_loop, name="daily-backup", daemon=True).start()


@app.post("/api/admin/backup")
def backup_now(x_parent_pin: str | None = Header(default=None)):
    """家长手动立即备份（例如期末前、改动前）。"""
    _require_parent(x_parent_pin)
    return run_backup(tag=datetime.now().strftime("manual-%H%M%S"))


@app.get("/api/admin/backups")
def backup_list(x_parent_pin: str | None = Header(default=None)):
    _require_parent(x_parent_pin)
    if not BACKUP_DIR.exists():
        return {"items": []}
    items = []
    for d in sorted((x for x in BACKUP_DIR.iterdir() if x.is_dir() and not x.name.startswith(".")),
                    reverse=True):
        size = sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
        items.append({"name": d.name, "kb": round(size / 1024, 1)})
    return {"items": items, "keep_days": BACKUP_KEEP_DAYS}


@app.get("/api/health")
def health():
    out = {"portal": "ok", "day": date.today().isoformat()}
    for name, (base, _, _) in [("kg_main", UPSTREAM["math"]), ("kg_ccl", UPSTREAM["programming"])]:
        try:
            kg_get(base, "/api/stats")
            out[name] = "ok"
        except Exception as e:
            out[name] = f"down: {e}"
    bad = wp_bad()
    if bad:
        out["word_problems_bad"] = bad       # 未通过自检、已被下架的应用题
        out["word_problems_retired"] = list(_WP.get("retired") or [])   # 主动下架（旧教材单元）的应用题
    bad_exam = _exam_bad()
    if bad_exam:
        out["exam_papers_bad"] = bad_exam     # 未通过自检、已被下架的真题卷
    return out


def _listen_check_day(day: str) -> None:
    """当天听力正确率≥60% 视为完成 listening 任务。在 vocab 打卡处复用思路。"""
    log = _listen_log()
    today = date.today().isoformat()
    if day != today:
        return
    if any(r.get("best", 0) >= 60 and r.get("last") == today for r in log.values()):
        with closing(db()) as c:
            row = c.execute("SELECT id FROM tasks WHERE day=? AND subject='english' "
                            "AND type='listening' AND done=0 ORDER BY id LIMIT 1", (day,)).fetchone()
            if row:
                c.execute("UPDATE tasks SET done=1, done_at=? WHERE id=?",
                          (datetime.now().isoformat(timespec="seconds"), row["id"]))
                c.commit()
                # 三角洲行动：情报任务自动完成也拾取战利品（key 幂等）
                af_award(15, "情报接收战利品", key=f"task-{row['id']}")
                _af_check_exit(day)


@app.get("/api/today")
def today():
    day = date.today().isoformat()
    generate_daily(day)
    _listen_check_day(day)
    with closing(db()) as c:
        rows = [dict(r) for r in c.execute(
            "SELECT * FROM tasks WHERE day=? ORDER BY done, id", (day,))]
    streak = current_streak()
    wk = review_week_of(date.today())
    return {"day": day, "tasks": rows, "streak": streak,
            "subjects": SUBJECT_LABEL, "deeptutor_url": DEEP_URL,
            "review_week": wk, "review_label": REVIEW_WEEKS["math"][wk - 1]["label"]}


def current_streak() -> int:
    s = 0
    d = date.today()
    with closing(db()) as c:
        for i in range(60):
            day = (d - timedelta(days=i)).isoformat()
            row = c.execute(
                "SELECT COUNT(*) total, SUM(done) done FROM tasks WHERE day=?", (day,)).fetchone()
            if row["total"] and row["done"]:
                s += 1
            elif i == 0:
                continue  # 今天还没做完不影响连击
            else:
                break
    return s


class DoneBody(BaseModel):
    minutes: int = 0


# ---------------------------------------------------------------- 交卷即结算
LOOT_BASE = {"math": 15, "chinese": 15, "english": 15, "programming": 20, "review": 15}
GATED_TYPES = {"diagnose", "review", "vocab", "dict", "listening", "ccl", "code", "wordproblem", "reading"}
GATE_HINT = {
    "diagnose": "先去靶场交卷，交卷后自动结算战利品",
    "review": "先完成错题清剿，交卷后自动结算",
    "vocab": "先把今天的单词卡刷完，点「补给入库」后自动结算",
    "dict": "先完成听写，正确率 80% 以上自动结算",
    "listening": "先完成一段听力，正确率 60% 以上自动结算",
    "ccl": "先做随堂练，再点「学会了」自动结算",
    "code": "上传作品 .sb3 后自动结算",
    "wordproblem": "先去应用题特训完成今日一题，交卷后自动结算",
    "reading": "先完成今日一篇阅读，交卷后自动结算",
}


def _loot_by_acc(base: int, acc) -> int:
    """正确率 >=80 全额；60~80 半额；<60 给 3 币辛苦费（认真做完也值得鼓励）。"""
    if acc is None or acc >= 80:
        return base
    if acc >= 60:
        return max(1, base // 2)
    return 3


def _complete_task(types, subject=None, acc=None, note="任务战利品", base=None):
    """把今天第一条匹配的未完成任务标记完成并发币（key=task id 幂等），返回结算事件。"""
    day = date.today().isoformat()
    now = datetime.now().isoformat(timespec="seconds")
    q = ("SELECT id, subject FROM tasks WHERE day=? AND done=0 AND type IN (%s)"
         % ",".join("?" * len(types)))
    args = [day, *types]
    if subject:
        q += " AND subject=?"
        args.append(subject)
    with closing(db()) as c:
        row = c.execute(q + " ORDER BY id LIMIT 1", args).fetchone()
        if not row:
            return None
        cur = c.execute("UPDATE tasks SET done=1, done_at=? WHERE id=? AND done=0", (now, row["id"]))
        c.commit()
        if not cur.rowcount:
            return None
    coins = _loot_by_acc(base or LOOT_BASE.get(row["subject"], 10), acc)
    label = f"{note}（正确率 {acc:.0f}%）" if acc is not None else note
    got = af_award(coins, label, key=f"task-{row['id']}")
    return {"task_id": row["id"], "loot": got, "extraction": _af_check_exit(day)}


@app.post("/api/tasks/{task_id}/done")
def done_task(task_id: int, body: DoneBody, x_parent_pin: str | None = Header(default=None)):
    """手动打卡：仅限线下任务；线上任务交卷后自动完成（纸面完成等可由家长凭 PIN 代确认）。"""
    with closing(db()) as c:
        row = c.execute("SELECT subject, type FROM tasks WHERE id=?", (task_id,)).fetchone()
    if row and row["type"] in GATED_TYPES:
        if not x_parent_pin:
            raise HTTPException(409, GATE_HINT.get(row["type"], "这个任务交卷后会自动完成"))
        _require_parent(x_parent_pin)
    with closing(db()) as c:
        cur = c.execute(
            "UPDATE tasks SET done=1, done_at=?, minutes=CASE WHEN ?>0 THEN ? ELSE minutes END "
            "WHERE id=? AND done=0",
            (datetime.now().isoformat(timespec="seconds"), body.minutes, body.minutes, task_id))
        c.commit()
        if not cur.rowcount:
            raise HTTPException(404, "task not found or already done")
    log_event("task_done", "", "", {"task_id": task_id})
    # 三角洲行动：完成搜刮 = 拾取战利品（按学科给哈夫币）
    subj = row["subject"] if row and "subject" in row.keys() else ""
    coins = {"math": 15, "chinese": 15, "english": 15, "programming": 20}.get(subj, 10)
    got = af_award(coins, "任务战利品", key=f"task-{task_id}")
    exit_ev = _af_check_exit(date.today().isoformat())
    return {"ok": True, "loot": got, "extraction": exit_ev}


# ---------------------------------------------------------------- 三角洲行动 · 奖励经济
# 哈夫币：完成任务/行动的普通战利品；曼德尔砖：里程碑稀有掉落，可破译兑换。
AF_PATH = DATA_DIR / "af_wallet.json"

# 干员军衔（按累计撤离次数晋升）
AF_RANKS = [(0, "新兵 · 列兵"), (2, "下士"), (5, "中士"), (9, "上士"),
            (14, "少尉"), (20, "上尉"), (28, "三角洲特种干员")]


AF_OLD_DEFAULT_TEXTS = {"挑一本新漫画 / 课外书", "周末全家电影夜，学习干员选片", "多 30 分钟自由游戏时间"}
# 分级：小确幸(1) / 选择权(2) / 亲子体验(3-4) / 心愿(6)；屏幕时间每周限兑 1 次
AF_DEFAULT_REWARDS = [
    {"cost": 1, "text": "点一道晚饭菜，爸妈来做"},
    {"cost": 1, "text": "睡前多 15 分钟亲子共读 / 聊天"},
    {"cost": 2, "text": "挑一本新漫画 / 课外书"},
    {"cost": 2, "text": "周末全家电影夜，学习干员选片"},
    {"cost": 2, "text": "周末多 30 分钟自由时间", "week_limit": 1},
    {"cost": 3, "text": "周末半日游：公园 / 图书馆 / 博物馆，学习干员定路线"},
    {"cost": 4, "text": "邀请好朋友来家里玩一个下午"},
    {"cost": 6, "text": "心愿小礼物（预算 100 元内，和爸妈一起挑）"},
]


@_locked
def _af_load() -> dict:
    restored = False
    if AF_PATH.exists():
        try:
            w = json.loads(AF_PATH.read_text(encoding="utf-8"))
        except Exception:
            bad = AF_PATH.with_name(f"af_wallet.corrupt-{int(time.time())}.json")
            shutil.move(str(AF_PATH), str(bad))
            w = _restore_from_backup("af_wallet.json") or {}
            restored = True
            print(f"[wallet] corrupt -> moved to {bad.name}, restored coins={w.get('coins')}", flush=True)
    else:
        w = _restore_from_backup("af_wallet.json") or {}   # 文件丢失也先尝试从备份找回
        restored = bool(w)
    base = {"coins": 0, "bricks": 0, "extractions": 0, "streak": 0,
            "log": [], "done_keys": [], "rewards": [], "redeems": []}
    for k, v in base.items():
        w.setdefault(k, v)
    if not w["rewards"] or {r["text"] for r in w["rewards"]} == AF_OLD_DEFAULT_TEXTS:
        w["rewards"] = [dict(r) for r in AF_DEFAULT_REWARDS]   # 首次预置 / 旧默认清单升级
        restored = True
    if restored:
        _af_save(w)
    return w


def _af_save(w: dict) -> None:
    _write_json(AF_PATH, w)


def _af_rank(extractions: int) -> str:
    name = AF_RANKS[0][1]
    for need, n in AF_RANKS:
        if extractions >= need:
            name = n
    return name


def _af_rank_icon(extractions: int) -> str:
    # 按晋升档位给不同军徽图标
    icons = ["⭐", "⭐", "⭐⭐", "⭐⭐", "🎖", "🎖", "🏅"]
    idx = 0
    for i, (need, _) in enumerate(AF_RANKS):
        if extractions >= need:
            idx = i
    return icons[min(idx, len(icons) - 1)]


def _af_next_rank(extractions: int):
    for need, n in AF_RANKS:
        if extractions < need:
            return {"need": need, "name": n}
    return None


@_locked
def af_award(coins: int, note: str, key: str = "", bricks: int = 0) -> dict:
    """发放战利品。key 非空时幂等（同一 key 只发一次），返回本次实际所得。"""
    if key:
        w = _af_load()
        if key in w["done_keys"]:
            return {"coins": 0, "bricks": 0, "dup": True}
    w = _af_load()
    w["coins"] += coins
    w["bricks"] += bricks
    if key:
        w["done_keys"].append(key)
        w["done_keys"] = w["done_keys"][-800:]
    w["log"].append({"at": datetime.now().isoformat(timespec="seconds"),
                     "coins": coins, "bricks": bricks, "note": note})
    w["log"] = w["log"][-400:]
    _af_save(w)
    return {"coins": coins, "bricks": bricks}


BRICK_ACC = 85           # 当日综合正确率门槛（按题数加权）
BRICK_MIN_ITEMS = 10     # 至少作答题数，防止只做一两题拿高分
BRICK_STREAK = 3         # 连续撤离满 3 / 6 / 9… 天掉一块
BRICK_WEEK_CAP = 3       # 每周最多 3 块，保持稀缺


def _day_accuracy(day: str) -> tuple[float | None, int]:
    """当日所有交卷（测验/听力/听写/随堂练）按题数加权的综合正确率与总题数。
    重做也计入分母，所以靠反复刷简单题拉不高。"""
    right = total = 0.0
    with closing(db()) as c:
        for e in c.execute("SELECT kind, detail FROM events WHERE day=? AND detail<>'' AND kind IN "
                           "('quiz','listening','ccl_quiz','dict')", (day,)).fetchall():
            try:
                d = json.loads(e["detail"])
            except Exception:
                continue
            t = d.get("total") or 0
            if not t:
                continue
            r = d["right"] if "right" in d else (d.get("acc") or 0) * t / 100
            right += r
            total += t
    return (round(100 * right / total, 1) if total else None), int(total)


def _week_bricks(w: dict, day: str) -> int:
    d = datetime.strptime(day, "%Y-%m-%d").date()
    monday = (d - timedelta(days=d.weekday())).isoformat()
    return sum(e.get("bricks", 0) for e in w["log"]
               if e.get("bricks", 0) > 0 and monday <= e.get("at", "")[:10] <= day)


def _brick_progress(day: str) -> dict:
    """给前端展示「离掉砖还差什么」。"""
    w = _af_load()
    acc, n = _day_accuracy(day)
    return {"week": _week_bricks(w, day), "cap": BRICK_WEEK_CAP, "acc": acc, "items": n,
            "need_acc": BRICK_ACC, "need_items": BRICK_MIN_ITEMS,
            "streak": w["streak"], "need_streak": BRICK_STREAK}


@_locked
def _af_check_exit(day: str) -> dict | None:
    """当日任务全部完成 = 安全撤离：+40 哈夫币，满足条件掉落曼德尔砖。"""
    with closing(db()) as c:
        t = c.execute("SELECT COUNT(*) total, COALESCE(SUM(done),0) done "
                      "FROM tasks WHERE day=?", (day,)).fetchone()
    if not t["total"] or t["done"] < t["total"]:
        return None
    w = _af_load()
    if f"exit-{day}" in w["done_keys"]:
        return None
    # 先算今天撤离后的连续天数，再判掉砖
    y = (datetime.strptime(day, "%Y-%m-%d").date() - timedelta(days=1)).isoformat()
    new_streak = (w["streak"] + 1) if f"exit-{y}" in w["done_keys"] else 1
    acc, n_items = _day_accuracy(day)
    week_got = _week_bricks(w, day)
    reasons = []
    if acc is not None and acc >= BRICK_ACC and n_items >= BRICK_MIN_ITEMS:
        reasons.append(f"精英战果：综合正确率 {acc:.0f}%")
    if new_streak % BRICK_STREAK == 0:
        reasons.append(f"连续撤离 {new_streak} 天")
    brick = 1 if reasons and week_got < BRICK_WEEK_CAP else 0      # 每天最多 1 块
    capped = bool(reasons) and not brick
    note = "安全撤离：今日任务全部完成" + (f"｜🧱 {'、'.join(reasons)}" if brick else "")
    got = af_award(40, note, f"exit-{day}", bricks=brick)
    # 撤离次数与连续撤离
    w = _af_load()
    w["extractions"] = sum(1 for k in w["done_keys"] if str(k).startswith("exit-"))
    w["streak"] = new_streak
    _af_save(w)
    return {"day": day, "coins": got["coins"], "bricks": brick,
            "extractions": w["extractions"], "streak": w["streak"],
            "brick_reason": "、".join(reasons) if brick else "", "brick_capped": capped,
            "day_acc": acc, "day_items": n_items,
            "week_bricks": week_got + brick, "week_cap": BRICK_WEEK_CAP,
            "streak_to_brick": BRICK_STREAK - new_streak % BRICK_STREAK}


def af_state() -> dict:
    w = _af_load()
    ex = w["extractions"]
    return {"coins": w["coins"], "bricks": w["bricks"], "extractions": ex,
            "exit_streak": w["streak"], "rank": _af_rank(ex),
            "next_rank": _af_next_rank(ex), "recent": w["log"][-8:][::-1],
            "rewards": w["rewards"], "redeems": w["redeems"][-6:][::-1],
            "brick": _brick_progress(date.today().isoformat()),
            "week_redeemed": _week_redeemed(w)}


def _week_redeemed(w: dict) -> dict:
    d = date.today()
    monday = (d - timedelta(days=d.weekday())).isoformat()
    out: dict = {}
    for x in w["redeems"]:
        if x["at"][:10] >= monday:
            out[x["text"]] = out.get(x["text"], 0) + 1
    return out


@app.get("/api/af/state")
def af_get():
    return af_state()


@app.get("/api/af/report")
def af_report():
    """撤离结算报告：今日战果明细 + 钱包/军衔进度（也用于「预览」）。"""
    day = date.today().isoformat()
    w = _af_load()
    # 今日拾取（log 按日期聚合）
    coins_today = bricks_today = 0
    for e in w["log"]:
        if e.get("at", "").startswith(day):
            coins_today += e.get("coins", 0)
            bricks_today += e.get("bricks", 0)
    tasks_today: list[dict] = []
    minutes_today = 0
    with closing(db()) as c:
        rows = c.execute(
            "SELECT subject, title, minutes, done FROM tasks WHERE day=? ORDER BY done DESC, id",
            (day,)).fetchall()
        for r in rows:
            minutes_today += r["minutes"] if r["done"] else 0
            tasks_today.append({"subject": r["subject"], "title": r["title"], "done": bool(r["done"])})
        done_n = sum(1 for r in rows if r["done"])
        # 今日最高正确率（作为「战斗评价」星级依据）
        accs = [json.loads(e["detail"]).get("acc") or 0 for e in c.execute(
            "SELECT detail FROM events WHERE day=? AND kind IN ('quiz','listening','ccl_quiz') "
            "AND detail<>''", (day,)).fetchall()]
    ex = w["extractions"]
    day_acc, day_items = _day_accuracy(day)
    all_done = bool(rows) and done_n == len(rows)
    stars = 3 if (all_done and day_acc is not None and day_acc >= BRICK_ACC
                  and day_items >= BRICK_MIN_ITEMS) else (2 if all_done else (1 if done_n else 0))
    return {
        "day": day,
        "extracted": f"exit-{day}" in w["done_keys"],
        "tasks": tasks_today, "done": done_n, "total": len(rows),
        "minutes": minutes_today,
        "coins_today": coins_today, "bricks_today": bricks_today,
        "best_acc": max(accs) if accs else None,
        "day_acc": day_acc, "day_items": day_items,
        "stars": stars, "brick": _brick_progress(day),
        "wallet": {"coins": w["coins"], "bricks": w["bricks"]},
        "rank": _af_rank(ex), "rank_icon": _af_rank_icon(ex),
        "extractions": ex, "exit_streak": w["streak"],
        "next_rank": _af_next_rank(ex),
    }


class AfReward(BaseModel):
    cost: int = 1
    text: str
    remove: bool = False
    week_limit: int = 0       # 0 = 不限；屏幕时间类建议 1


@app.post("/api/af/reward")
@_locked
def af_reward(body: AfReward, x_parent_pin: str | None = Header(default=None)):
    """家长维护兑换清单（1 砖起）。"""
    _require_parent(x_parent_pin)
    w = _af_load()
    if body.remove:
        w["rewards"] = [r for r in w["rewards"] if r["text"] != body.text]
    else:
        text = body.text.strip()
        if not text:
            raise HTTPException(400, "奖励内容不能为空")
        w["rewards"] = [r for r in w["rewards"] if r["text"] != text]
        item = {"cost": max(1, min(20, body.cost)), "text": text[:40]}
        if body.week_limit > 0:
            item["week_limit"] = body.week_limit
        w["rewards"].append(item)
        w["rewards"].sort(key=lambda r: r["cost"])
    _af_save(w)
    return {"ok": True, "rewards": w["rewards"]}


@app.post("/api/af/redeem")
@_locked
def af_redeem(body: dict):
    """学习干员破译曼德尔砖兑换奖励。"""
    text = str((body or {}).get("text", "")).strip()
    w = _af_load()
    r = next((x for x in w["rewards"] if x["text"] == text), None)
    if not r:
        raise HTTPException(404, "这个奖励不存在，请家长先添加")
    if w["bricks"] < r["cost"]:
        raise HTTPException(400, f"曼德尔砖不够，还差 {r['cost'] - w['bricks']} 块")
    if r.get("week_limit"):
        d = date.today()
        monday = (d - timedelta(days=d.weekday())).isoformat()
        used = sum(1 for x in w["redeems"] if x["text"] == text and x["at"][:10] >= monday)
        if used >= r["week_limit"]:
            raise HTTPException(400, f"这个奖励每周限兑 {r['week_limit']} 次，下周一再来")
    w["bricks"] -= r["cost"]
    w["redeems"].append({"id": uuid.uuid4().hex[:8], "at": datetime.now().isoformat(timespec="seconds"),
                         "text": text, "cost": r["cost"], "fulfilled": False})
    w["redeems"] = w["redeems"][-100:]
    _af_save(w)
    return {"ok": True, "bricks": w["bricks"], "got": text}


@app.get("/api/af/redeems")
def af_redeems(x_parent_pin: str | None = Header(default=None)):
    _require_parent(x_parent_pin)
    w = _af_load()
    return {"pending": [r for r in w["redeems"] if not r.get("fulfilled", True)][::-1],
            "done": [r for r in w["redeems"] if r.get("fulfilled", True)][-10:][::-1]}


@app.post("/api/af/redeems/{rid}/fulfill")
@_locked
def af_fulfill(rid: str, x_parent_pin: str | None = Header(default=None)):
    _require_parent(x_parent_pin)
    w = _af_load()
    r = next((x for x in w["redeems"] if x.get("id") == rid), None)
    if not r:
        raise HTTPException(404, "记录不存在")
    r["fulfilled"] = True
    r["fulfilled_at"] = datetime.now().isoformat(timespec="seconds")
    _af_save(w)
    return {"ok": True}


# ---------------------------------------------------------------- quiz
def _is_bool_answer(a: str) -> bool:
    a = norm(a)
    bools = {"对", "不对", "能", "不能", "是", "不是", "可以", "不可以", "可行",
             "正确", "错误", "对呀", "yes", "no", "会", "不会"}
    return a in bools


def _numeric(a: str):
    a = norm(a).replace(",", "")
    m = re.fullmatch(r"-?\d+(?:\.\d+)?", a)
    return float(m.group()) if m else None


def _num_distractors(v: float, seed: str = "") -> list[str]:
    """给数值答案造 3 个"像真的"干扰项，模拟四年级常见错误：
    小数(≤12)：±1、±2；两三位数：差一 / 进位错(±10) / 数位错(×10、÷10) / 个十位颠倒；
    整十整百（估算、改写）：按同一量级上下浮动，不出 999、1001 这种一眼排除的数。"""
    rnd = random.Random(f"{seed}|{v}")
    if abs(v - round(v)) > 1e-9:                     # 小数
        cands = [v * 10, v / 10, v + 1, v - 1, v + 0.1, v - 0.1]
        out = []
        for c in cands:
            c = round(c, 2)
            if c > 0 and abs(c - v) > 1e-9 and c not in out:
                out.append(c)
        rnd.shuffle(out)
        return [f"{c:g}" for c in out[:3]]
    v = int(round(v))
    cands: list[int] = []
    if v <= 12:
        cands = [v + 1, v - 1, v + 2, v - 2, v + 3]
    else:
        zeros = len(str(v)) - len(str(v).rstrip("0"))
        if zeros >= 1:                               # 整十/整百/整千：同量级浮动 + 数位错
            unit = 10 ** zeros
            cands = [v + unit, v - unit, v + 2 * unit, v * 10, v // 10]
        else:
            s_ = str(v)
            swapped = int(s_[:-2] + s_[-1] + s_[-2]) if len(s_) >= 2 and s_[-1] != s_[-2] else None
            cands = [v + 10, v - 10, v + 1, v - 1, swapped, v * 10 if v < 1000 else None]
    out = []
    for c in cands:
        if c is not None and c > 0 and c != v and c not in out:
            out.append(c)
    head, rest = out[:2], out[2:]
    rnd.shuffle(rest)
    picks = head + rest
    # 保留第一个"最像"的错误 + 随机两个其他类型，避免每题干扰项模式一样
    first, others = picks[0], picks[1:]
    rnd.shuffle(others)
    return [str(x) for x in ([first] + others)[:3]]


def _kg_questions(base: str, topic_id: str) -> list:
    """知识图谱里某知识点的原生题目（带出题人配好的选项）。"""
    try:
        return kg_get(base, f"/api/topics/{topic_id}").get("questions", []) or []
    except Exception:
        return []


_OPT_FIX = {"mtime": 0.0, "data": {}}


def _option_fixes() -> dict:
    """教研审核后的干扰项替换表 data/quiz_option_fixes.json：{qid: {"replace": {旧: 新}}}，改文件即生效。"""
    f = DATA_DIR / "quiz_option_fixes.json"
    try:
        m = f.stat().st_mtime
        if m != _OPT_FIX["mtime"]:
            _OPT_FIX.update(mtime=m, data=json.loads(f.read_text("utf-8")))
    except Exception:
        pass
    return _OPT_FIX["data"]


def _native_item(q: dict, seed: str = "") -> dict | None:
    """图谱原生题 → 门户题：choice 题用原生选项、字母答案换成选项文字；numeric 题造干扰项。"""
    prompt, ans = q.get("prompt") or q.get("question") or "", str(q.get("answer") or "").strip()
    if q.get("type") == "choice" and q.get("choices"):
        texts = {str(c.get("key", "")).strip().upper(): str(c.get("text", "")).strip()
                 for c in q["choices"]}
        ans_text = texts.get(ans.upper(), ans)
        rep = (_option_fixes().get(q.get("id", "")) or {}).get("replace", {})
        opts = [t if t == ans_text else rep.get(t, t) for t in texts.values() if t]
        opts = list(dict.fromkeys(opts))
        if ans_text not in opts:          # 数据异常：答案不在选项里，就不出这道选择题
            return None
        random.Random(seed or prompt).shuffle(opts)
        return {"question": prompt, "answer": ans_text, "qtype": "choice", "options": opts,
                "explanation": q.get("explanation", "")}
    if _is_bool_answer(ans):
        return {"question": prompt, "answer": ans, "qtype": "judge", "options": ["对", "不对"],
                "explanation": q.get("explanation", "")}
    v = _numeric(ans)
    if v is not None:
        opts = _num_distractors(v, seed or prompt)
        if len(opts) >= 3:
            opts = opts + [ans]
            random.Random((seed or prompt) + "o").shuffle(opts)
            return {"question": prompt, "answer": ans, "qtype": "choice", "options": opts,
                    "explanation": q.get("explanation", "")}
    return {"question": prompt, "answer": ans, "qtype": "input", "options": [],
            "explanation": q.get("explanation", "")}


def _native_for(base: str, topic_id: str, question: str, answer: str) -> dict | None:
    """按题干在图谱题库里找到同一道题，取原生选项；找不到返回 None。"""
    for q in _kg_questions(base, topic_id):
        if norm(q.get("prompt", "")) == norm(question):
            it = _native_item(q, seed=topic_id + question)
            if it and (it["qtype"] != "choice" or norm(it["answer"]) == norm(answer)
                       or norm(answer) in ("a", "b", "c", "d")):
                return it
    return None


def shape_item(question: str, answer: str, pool: list, domain: str = "") -> dict:
    """把填空/简答自动包装成 判断 / 数字选择 / 文字选择 题型，尽量不剩裸输入。
    pool 元素可为纯答案字符串，也可为 (answer, domain) 元组——同域干扰项质量更高。"""
    if _is_bool_answer(answer):
        return {"qtype": "judge", "options": ["对", "不对"]}
    a1 = answer.strip()
    if len(a1) == 1 and a1.isascii() and a1.isalpha():      # 字母答案（如凯撒密码）：相邻字母作干扰项
        o = ord(a1.upper())
        opts = [chr(x) for x in (o - 1, o + 1, o + 2, o - 2, o + 3) if 65 <= x <= 90][:3] + [a1]
        random.shuffle(opts)
        return {"qtype": "choice", "options": opts}
    v = _numeric(answer)
    if v is not None:
        opts = _num_distractors(v, question)
        if len(opts) >= 3:
            opts.append(answer.strip())
            random.shuffle(opts)
            return {"qtype": "choice", "options": opts}
    # 文字答案：优先同 domain 的干扰项，其次同长度量级；排除数字/判断类答案
    an = norm(answer)
    pairs = [(x, "") if isinstance(x, str) else x for x in pool]
    cands = []
    for x, xdom in pairs:
        xn = norm(x)
        if not xn or xn == an or not (0.4 * len(an) <= len(xn) <= 2.5 * len(an)):
            continue
        if _numeric(x) is not None or _is_bool_answer(x):
            continue
        cands.append((x, xdom))
    same_dom = [x for x, xdom in cands if domain and xdom == domain]
    fallback = [x for x, _ in cands]
    chosen = same_dom if len(same_dom) >= 3 else fallback
    chosen = list(dict.fromkeys(chosen))
    if chosen:
        random.shuffle(chosen)
        opts = chosen[:3] + [answer.strip()]
        random.shuffle(opts)
        return {"qtype": "choice", "options": opts}
    return {"qtype": "input", "options": []}


_CCL_OPT = {"mtime": 0.0, "data": {}}


def _ccl_options() -> dict:
    """编程随堂小练人工审核选项表 data/ccl_quiz_options.json：{题id 或 知识点id:diag: [选项…]}，改文件即生效。"""
    f = DATA_DIR / "ccl_quiz_options.json"
    try:
        m = f.stat().st_mtime
        if m != _CCL_OPT["mtime"]:
            _CCL_OPT.update(mtime=m, data=json.loads(f.read_text("utf-8")))
    except Exception:
        pass
    return _CCL_OPT["data"]


_CCL_PAIRS = [("不可以", "可以"), ("不可行", "可行"), ("不能", "能"), ("不会", "会"),
              ("不是", "是"), ("不对", "对"), ("错误", "正确")]
_CCL_EITHER = re.compile(r"「([^「」]+)」[^「」]{0,4}还是「([^「」]+)」")


def ccl_shape(key: str, question: str, answer: str, local_pool: list | None = None) -> dict:
    """编程随堂小练出选项：只用本题语境内的选项，不再从其他知识点抽无关答案。
    顺序：人工选项表 → 题干「A」还是「B」→ 真/假 → 同词正反判断 → 字母 → 数字 → 本关答案 → 输入框。"""
    ans = (answer or "").strip()
    an = norm(ans)
    rnd = random.Random(key)

    def pack(opts, qtype="choice"):
        opts = list(dict.fromkeys(o.strip() for o in opts if o and o.strip()))
        if qtype == "choice":
            rnd.shuffle(opts)
        return {"qtype": qtype, "options": opts}

    table = _ccl_options().get(key)
    if isinstance(table, list) and an in {norm(o) for o in table}:
        return pack(table)
    m = _CCL_EITHER.search(question or "")
    if m and an in (norm(m.group(1)), norm(m.group(2))):
        return pack([m.group(1), m.group(2)], "judge")        # 二选一，保留题干顺序
    if an in ("真", "假"):
        return pack(["真", "假"], "judge")
    for neg, pos in _CCL_PAIRS:
        if an in (neg, pos):
            return pack([pos, neg], "judge")
    if len(ans) == 1 and ans.isascii() and ans.isalpha():   # 凯撒密码：相邻字母
        o = ord(ans.upper())
        return pack([chr(x) for x in (o - 1, o + 1, o + 2, o - 2, o + 3) if 65 <= x <= 90][:3] + [ans])
    v = _numeric(ans)
    if v is not None:
        d = _num_distractors(v, key)
        if len(d) >= 3:
            return pack(d + [ans])
    same = [x for x in (local_pool or []) if norm(x) != an and _numeric(x) is None
            and not _is_bool_answer(x) and norm(x) not in ("真", "假")]
    same = list(dict.fromkeys(same))
    if len(same) >= 2:
        return pack(same[:3] + [ans])
    return {"qtype": "input", "options": []}


def ccl_judge(item: dict, user: str, correct: str) -> bool:
    """选择/判断题：必须点中正确选项（避免「不对」包含「对」、「4到0」与「4到1」首数字相同被误判）。"""
    if item.get("qtype") in ("choice", "judge") and item.get("options"):
        return norm(user) == norm(correct)
    return grade_answer(user, correct) >= 0.8


class QuizStart(BaseModel):
    subject: str
    mode: str = "diagnose"          # diagnose | practice | wrongbook | exam
    topic_id: str = ""
    limit: int = 10
    week: int = 0                   # 四上复习计划第几周（1..5），仅 math/diagnose 生效
    paper_id: str = ""              # 真题卷 ID，mode=exam 时必填


# ---------------------------------------------------------------- 真题实战（广州各区期末卷）
EXAM_DIR = DATA_DIR / "exam_papers"
EXAM_DIR.mkdir(parents=True, exist_ok=True)


_EXAM: dict = {}        # 试卷自检缓存：{文件名: (修改时间+大小, 问题列表)}


def _exam_errors(path: Path, paper: dict) -> list:
    """试卷自检（exam_check）：结构、分值、解析算式、计算题答案、数学卷教材范围。空列表表示通过。"""
    st = path.stat()
    key = (st.st_mtime_ns, st.st_size)
    if _EXAM.get(path.name, (None,))[0] != key:
        try:
            errs = exam_check.validate(paper, path.name)
        except Exception as x:
            errs = [f"检查时出错：{x}"]
        _EXAM[path.name] = (key, errs)
        if errs:
            print(f"[真题卷] {path.name} 未通过自检，已下架：{json.dumps(errs, ensure_ascii=False)}")
    return _EXAM[path.name][1]


def _exam_bad() -> dict:
    """扫一遍试卷目录：{试卷 id: 问题列表}。读不出来的文件按文件名记。"""
    bad = {}
    for path in sorted(EXAM_DIR.glob("*.json")):
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
            errs = _exam_errors(path, d)
        except Exception as x:
            d, errs = None, [f"读取时出错：{x}"]
        if errs:
            bad[str(d.get("id") if isinstance(d, dict) else path.name)] = errs
    return bad


def _exam_load(paper_id: str, strict: bool = True) -> dict:
    """读一份真题卷 JSON；id 只允许 [a-z0-9_] 防路径注入。
    strict=True 时，未通过自检的卷子不能开始作答（提交结果时传 strict=False，保证做过的卷子能交）。"""
    if not re.fullmatch(r"[a-z0-9_]+", paper_id or ""):
        raise HTTPException(400, "bad paper id")
    path = EXAM_DIR / f"{paper_id}.json"
    if not path.exists():
        raise HTTPException(404, "paper not found")
    paper = json.loads(path.read_text(encoding="utf-8"))
    errs = _exam_errors(path, paper)
    if strict and errs:
        raise HTTPException(404, "这份试卷没有通过自动校验，暂时不能作答，请家长检查 data/exam_papers/"
                                 f"{path.name}")
    return paper


@app.get("/api/exam/papers")
def exam_papers():
    """列出可用的真题卷（含模块分值概览与做题记录）。"""
    out, bad = [], {}
    for path in sorted(EXAM_DIR.glob("*.json")):
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
            errs = _exam_errors(path, d)
        except Exception as x:
            errs = [f"读取时出错：{x}"]
        if errs:                       # 未通过自检的卷子不列出（家长在 /api/health 里能看到原因）
            bad[str(d.get("id") if isinstance(d, dict) else path.name)] = errs
            continue
        attempts = []
        with closing(db()) as c:
            attempts = [dict(r) for r in c.execute(
                "SELECT * FROM exam_results WHERE paper_id=? ORDER BY created_at DESC LIMIT 5",
                (d["id"],))]
        best = max((a["score"] for a in attempts), default=None)
        out.append({"id": d["id"], "subject": d["subject"], "title": d["title"],
                    "source": d.get("source", ""), "minutes": d.get("minutes", 60),
                    "total_score": d.get("total_score", 100),
                    "modules": d.get("modules", []),
                    "count": len(d.get("items", [])),
                    "attempts": len(attempts), "best": best})
    return {"papers": out, "excluded": len(bad)}


@app.post("/api/quiz/start")
def quiz_start(body: QuizStart):
    base, kg_subject, grade = route(body.subject)
    items = []
    if body.mode == "exam" and body.paper_id:
        paper = _exam_load(body.paper_id)
        if paper.get("subject") != body.subject:
            raise HTTPException(400, "subject mismatch")
        for it in paper["items"]:
            if it.get("essay"):        # 习作题：在线只记提纲思路，交给家长纸笔评分
                continue
            row = {"id": it["id"], "topic_id": f"exam:{paper['id']}:{it['id']}",
                   "name": it["module"], "item_subject": body.subject,
                   "question": it["question"], "answer": it["answer"],
                   "qtype": it["qtype"], "score": it.get("score", 0), "domain": ""}
            if it["qtype"] == "choice":
                row["options"] = it["options"]
            row["explanation"] = it.get("explanation", "")
            row["module"] = it["module"]
            items.append(row)
        qid = uuid.uuid4().hex[:12]
        with closing(db()) as c:
            c.execute("INSERT INTO exam_sessions(id,subject,paper_id,items,created_at) "
                      "VALUES(?,?,?,?,?)",
                      (qid, body.subject, paper["id"], json.dumps(items, ensure_ascii=False),
                       datetime.now().isoformat(timespec="seconds")))
            c.commit()
        return {"quiz_id": qid, "subject": body.subject, "mode": "exam",
                "paper": {"id": paper["id"], "title": paper["title"],
                          "modules": paper.get("modules", []), "minutes": paper.get("minutes", 60),
                          "total_score": paper.get("total_score", 100)},
                "items": [{k: v for k, v in it.items() if k != "answer"} for it in items]}
    if body.mode == "diagnose":
        # 数学/语文 + 周主题：按四上复习计划的单元过滤组卷（chapter 含关键词、且属于上册）
        wk = REVIEW_WEEKS[body.subject][body.week - 1] \
            if body.subject in REVIEW_WEEKS and 1 <= body.week <= 5 else None
        try:
            if wk:
                data = kg_get(base, "/api/topics",
                              {"subject": kg_subject, "grade": grade,
                               "semester": "上", "with_diag": True, "limit": 60})
            else:
                data = kg_get(base, f"/api/diagnose/grade/{grade}",
                              {"subject": kg_subject, "limit": max(body.limit * 4, 40)})
        except Exception as e:
            raise HTTPException(502, f"知识图谱暂时连不上，请稍后再试（{e}）")
        if wk:
            hit, rest = [], []
            for t in data["items"]:
                if body.subject == "math" and not _math4_in_scope(t):
                    continue            # 旧教材单元（除数是两位数的除法、正推逆推等）不出
                row = {"id": t["id"], "name": t["name"], "domain": t.get("domain"),
                       "question": t["diagnostic_question"].get("question"),
                       "answer": t["diagnostic_question"].get("answer")}
                (hit if any(k in (t.get("chapter") or "") for k in wk["kw"]) else rest).append(row)
            random.shuffle(hit)
            random.shuffle(rest)
            pool = hit + rest          # 周主题优先，不足 limit 时用上册其他单元保温补位
        else:
            pool = data["items"]
            if body.subject == "math":      # 数学只复习新教材四上：旧教材单元、下册单元都不出
                pool = [it for it in pool if _math4_in_scope(it)]
        if not wk:
            random.shuffle(pool)
        sel = pool[: body.limit]
        random.shuffle(sel)            # 主题题与保温题混排，不露结构
        distractor_pool = [(it["answer"], it.get("domain", "")) for it in pool]
        for it in sel:
            nat = _native_for(base, it["id"], it["question"], it["answer"])
            shaped = nat or {"question": it["question"], "answer": it["answer"],
                             **shape_item(it["question"], it["answer"], distractor_pool,
                                          it.get("domain", ""))}
            items.append({"id": it["id"], "name": it["name"], "domain": it.get("domain"),
                          **shaped})
    elif body.mode == "practice" and body.topic_id:
        try:
            data = kg_get(base, f"/api/topics/{body.topic_id}")
        except urllib.error.HTTPError:
            raise HTTPException(404, "知识点不存在")
        except Exception as e:
            raise HTTPException(502, f"知识图谱暂时连不上：{e}")
        tdom = data["topic"].get("domain", "")
        distractor_pool = [(qz["answer"], tdom) for qz in data.get("questions", [])]
        # 跨题干扰项：同域其他知识点答案
        try:
            more = kg_get(base, "/api/topics",
                          {"subject": kg_subject, "grade": grade, "limit": 40, "with_diag": True})
            distractor_pool += [(t["diagnostic_question"]["answer"], t.get("domain", ""))
                                for t in more["items"] if t.get("diagnostic_question")]
        except Exception:
            pass
        for qz in data.get("questions", [])[: body.limit]:
            nat = _native_item(qz, seed=qz["id"])
            if not nat:
                continue
            items.append({"id": qz["id"], "topic_id": data["topic"]["id"],
                          "name": data["topic"]["name"],
                          "domain": data["topic"].get("domain"), **nat})
    elif body.mode == "wrongbook":
        with closing(db()) as c:
            rows = c.execute(
                "SELECT w.*, m.name topic_name FROM wrongbook w "
                "LEFT JOIN mastery m ON m.topic_id=w.topic_id "
                f"WHERE w.{SRS_DUE.replace(' AND ', ' AND w.')} ORDER BY w.next_review, w.last_wrong LIMIT ?",
                (date.today().isoformat(), body.limit)).fetchall()
        rows = [r for r in (dict(r) for r in rows) if _math_scope_ok(r)]
        distractor_pool = [(r["answer"], "") for r in rows]
        items = []
        for r in rows:
            rbase = route(r["subject"])[0] if r["subject"] in UPSTREAM else base
            nat = _native_for(rbase, r["topic_id"], r["question"], r["answer"])
            shaped = nat or {"question": r["question"], "answer": r["answer"],
                             **shape_item(r["question"], r["answer"], distractor_pool)}
            items.append({"id": r["topic_id"] + "|w", "topic_id": r["topic_id"],
                          "name": r["topic_name"] or r["topic_id"], "item_subject": r["subject"],
                          "domain": "", **shaped})
    if not items:
        raise HTTPException(404, "no questions available")
    qid = uuid.uuid4().hex[:12]
    with closing(db()) as c:
        c.execute("INSERT INTO sessions(id,subject,items,created_at) VALUES(?,?,?,?)",
                  (qid, body.subject, json.dumps(items, ensure_ascii=False),
                   datetime.now().isoformat(timespec="seconds")))
        c.commit()
    return {"quiz_id": qid, "subject": body.subject,
            "items": [{k: v for k, v in it.items() if k not in ("answer",)} for it in items]}


class QuizSubmit(BaseModel):
    answers: dict


@app.post("/api/quiz/{quiz_id}/submit")
def quiz_submit(quiz_id: str, body: QuizSubmit):
    with closing(db()) as c:
        row = c.execute("SELECT * FROM sessions WHERE id=?", (quiz_id,)).fetchone()
        is_exam = False
        paper_id = ""
        if not row:
            row = c.execute("SELECT * FROM exam_sessions WHERE id=?", (quiz_id,)).fetchone()
            if row:
                is_exam = True
                paper_id = row["paper_id"]
        if not row:
            raise HTTPException(404, "quiz not found or already submitted")
        items = json.loads(row["items"])
        subject = row["subject"]
        if is_exam:
            c.execute("DELETE FROM exam_sessions WHERE id=?", (quiz_id,))
        else:
            c.execute("DELETE FROM sessions WHERE id=?", (quiz_id,))
        c.commit()
    if is_exam:
        return _exam_submit(quiz_id, paper_id, subject, items, body)
    base, kg_subject, _ = route(subject)
    results, mastered_ids, failed_ids = [], [], []
    now = datetime.now().isoformat(timespec="seconds")
    for it in items:
        tid = it.get("topic_id", it["id"])
        it_subject = it.get("item_subject") or subject
        user_ans = str(body.answers.get(it["id"], ""))
        opts = it.get("options") or []
        if it.get("qtype") in ("choice", "judge") and opts:
            # 选择题：点对选项满分，点了干扰项 0 分（不做模糊匹配）
            # 判断题选项归一：答案“能/是/可行”等也按“对”组判
            ua = norm(user_ans)
            ca = norm(it["answer"])
            if it["qtype"] == "judge":
                ua = "对" if ua in _EQUIV["对"] else ("不对" if ua in _EQUIV["不对"] else ua)
                ca = "对" if ca in _EQUIV["对"] else ("不对" if ca in _EQUIV["不对"] else ca)
            ok = ua == ca
            score = 1.0 if ok else 0.0
        else:
            score = grade_answer(user_ans, it["answer"])
            ok = score >= 0.8
        results.append({"id": it["id"], "topic_id": tid, "subject": it_subject,
                        "name": it["name"],
                        "question": it["question"], "user_answer": user_ans,
                        "correct_answer": it["answer"], "score": round(score, 2),
                        "mastered": ok, "explanation": it.get("explanation", "")})
        (mastered_ids if ok else failed_ids).append((it_subject, tid))
        with closing(db()) as c:
            c.execute(
                "INSERT INTO mastery(topic_id,subject,name,score,updated_at) VALUES(?,?,?,?,?) "
                "ON CONFLICT(topic_id) DO UPDATE SET name=excluded.name, score=excluded.score, "
                "updated_at=excluded.updated_at",
                (tid, it_subject, it["name"], score, now))
            today_d = date.today()
            if ok:
                wb = c.execute("SELECT stage, next_review FROM wrongbook WHERE topic_id=?",
                               (tid,)).fetchone()
                # 只有到期的复习才推进阶段；没到期提前答对不算（防一天内连刷清空）
                if wb and wb["stage"] < SRS_DONE and (wb["next_review"] or "") <= today_d.isoformat():
                    st, nxt = srs_after_right(wb["stage"], today_d)
                    c.execute("UPDATE wrongbook SET stage=?, next_review=?, "
                              "right_streak=right_streak+1 WHERE topic_id=?", (st, nxt, tid))
            else:
                c.execute(
                    "INSERT INTO wrongbook(topic_id,subject,name,question,answer,last_wrong,"
                    "right_streak,retries,stage,next_review) VALUES(?,?,?,?,?,?,0,1,0,?) "
                    "ON CONFLICT(topic_id) DO UPDATE SET name=excluded.name, "
                    "question=excluded.question, answer=excluded.answer, "
                    "last_wrong=excluded.last_wrong, right_streak=0, stage=0, "
                    "next_review=excluded.next_review, retries=wrongbook.retries+1",
                    (tid, it_subject, it["name"], it["question"], it["answer"],
                     today_d.isoformat(), (today_d + timedelta(days=SRS_GAPS[0])).isoformat()))
            c.commit()
    root_gaps = []
    for it_subj, tid in failed_ids[:5]:
        try:
            gbase = route(it_subj)[0]
            chain = kg_get(gbase, f"/api/diagnose/{tid}")["prerequisite_chain"]
            weak = [p for p in chain if p["depth"] <= 3]
            if weak:
                root_gaps.append({"from": tid, "chain": weak[:4]})
        except Exception:
            pass
    total = len(results)
    acc = round(100 * len(mastered_ids) / total, 1) if total else 0
    log_event("quiz", subject, "", {"quiz_id": quiz_id, "total": total, "acc": acc,
                                    "failed": [t for _, t in failed_ids[:20]]})
    answered = sum(1 for r in results if str(r["user_answer"]).strip())
    task_ev = None
    if total and answered >= max(1, round(total * 0.6)):
        if all(str(it["id"]).endswith("|w") for it in items):
            task_ev = _complete_task(["review"], acc=acc, note="错题清剿战利品")
        else:
            task_ev = _complete_task(["diagnose"], subject=subject, acc=acc, note="靶场战利品")
    return {"total": total, "mastered": len(mastered_ids), "accuracy": acc,
            "results": results, "root_gaps": root_gaps, "answered": answered, "task": task_ev}


def _exam_submit(quiz_id: str, paper_id: str, subject: str,
                 items: list, body: "QuizSubmit") -> dict:
    """真题卷判分：按题分计分、按模块汇总；错题入错题本走 1/3/7 天间隔复习。"""
    results, mod_stat = [], {}
    mastered_ids, failed_ids = [], []
    now = datetime.now().isoformat(timespec="seconds")
    got_score = 0
    for it in items:
        tid = it["topic_id"]
        user_ans = str(body.answers.get(it["id"], ""))
        opts = it.get("options") or []
        if it.get("qtype") in ("choice", "judge") and opts:
            ua = norm(user_ans)
            ca = norm(it["answer"])
            if it["qtype"] == "judge":
                ua = "对" if ua in _EQUIV["对"] else ("不对" if ua in _EQUIV["不对"] else ua)
                ca = "对" if ca in _EQUIV["对"] else ("不对" if ca in _EQUIV["不对"] else ca)
            ok = ua == ca
        else:
            score = grade_answer(user_ans, it["answer"])
            ok = score >= 0.8
        sc = it.get("score", 0)
        got = sc if ok else 0
        got_score += got
        mod = it.get("module", "")
        m = mod_stat.setdefault(mod, {"got": 0, "full": 0, "wrong": 0})
        m["got"] += got
        m["full"] += sc
        m["wrong"] += 0 if ok else 1
        results.append({"id": it["id"], "topic_id": tid, "subject": subject,
                        "name": it["name"], "module": mod,
                        "question": it["question"], "user_answer": user_ans,
                        "correct_answer": it["answer"], "score": got, "full": sc,
                        "mastered": ok, "explanation": it.get("explanation", "")})
        (mastered_ids if ok else failed_ids).append((subject, tid))
        with closing(db()) as c:
            today_d = date.today()
            if ok:
                wb = c.execute("SELECT stage, next_review FROM wrongbook WHERE topic_id=?",
                               (tid,)).fetchone()
                if wb and wb["stage"] < SRS_DONE and (wb["next_review"] or "") <= today_d.isoformat():
                    st, nxt = srs_after_right(wb["stage"], today_d)
                    c.execute("UPDATE wrongbook SET stage=?, next_review=?, "
                              "right_streak=right_streak+1 WHERE topic_id=?", (st, nxt, tid))
            else:
                c.execute(
                    "INSERT INTO wrongbook(topic_id,subject,name,question,answer,last_wrong,"
                    "right_streak,retries,stage,next_review) VALUES(?,?,?,?,?,?,0,1,0,?) "
                    "ON CONFLICT(topic_id) DO UPDATE SET name=excluded.name, "
                    "question=excluded.question, answer=excluded.answer, "
                    "last_wrong=excluded.last_wrong, right_streak=0, stage=0, "
                    "next_review=excluded.next_review, retries=wrongbook.retries+1",
                    (tid, subject, it["name"], it["question"], it["answer"],
                     today_d.isoformat(), (today_d + timedelta(days=SRS_GAPS[0])).isoformat()))
            c.commit()
    paper = _exam_load(paper_id, strict=False)
    paper_total = paper.get("total_score", 100)
    # 习作分（家长纸笔评分）不计入在线得分，界面另行提示
    acc = round(100 * got_score / max(1, paper_total - _essay_score(paper)), 1) \
        if paper_total > _essay_score(paper) else round(100 * len(mastered_ids) / max(1, len(items)), 1)
    with closing(db()) as c:
        c.execute("INSERT INTO exam_results(paper_id,subject,score,total,created_at) "
                  "VALUES(?,?,?,?,?)",
                  (paper_id, subject, got_score, paper_total, now))
        c.commit()
    log_event("exam", subject, paper_id, {"quiz_id": quiz_id, "score": got_score,
                                          "total": paper_total, "acc": acc})
    answered = sum(1 for r in results if str(r["user_answer"]).strip())
    task_ev = None
    if results and answered >= max(1, round(len(results) * 0.6)):
        task_ev = _complete_task(["diagnose"], subject=subject, acc=acc,
                                 note=f"真题实战战利品（{paper['title']}）")
    return {"mode": "exam", "paper": {"id": paper_id, "title": paper["title"]},
            "total": len(results), "mastered": len(mastered_ids),
            "score": got_score, "paper_total": paper_total,
            "essay_score": _essay_score(paper), "accuracy": acc,
            "modules": [{"label": k, "got": v["got"], "full": v["full"], "wrong": v["wrong"]}
                        for k, v in mod_stat.items()],
            "results": results, "answered": answered, "task": task_ev}


def _essay_score(paper: dict) -> int:
    """卷面习作题分值（家长纸笔部分，不在线计分）。"""
    return sum(i.get("score", 0) for i in paper.get("items", []) if i.get("essay"))


# ---------------------------------------------------------------- 应用题特训（广州期末风格 · 分步作答）
WP_PATH = DATA_DIR / "word_problems.json"
WP_EPOCH = date(2026, 12, 14)        # 应用题轮换起点（与期末复习计划同一天）


_WP = {"key": None, "bank": [], "bad": {}, "retired": []}     # 题库缓存 + 未通过自检的题 + 主动下架的题


def _wp_bank() -> list:
    """应用题题库：只返回通过自检的题（wp_check 逐题重算答案、核对解析）。
    没通过的题自动下架，绝不会出现在每日练习里；原因记录在 _WP["bad"]（/api/health 可查）。"""
    if not WP_PATH.exists():
        return []
    st = WP_PATH.stat()
    key = (st.st_mtime_ns, st.st_size)
    if _WP["key"] == key:
        return _WP["bank"]
    raw = json.loads(WP_PATH.read_text(encoding="utf-8")).get("bank", [])
    good, bad, retired = [], {}, []
    for w, errs in zip(raw, wp_check.validate(raw)):
        if isinstance(w, dict) and w.get("retired"):        # 主动下架（如旧教材单元），不算错题
            retired.append(str(w.get("id")))
            continue
        errs = list(errs)
        if isinstance(w, dict) and isinstance(w.get("steps"), list):
            for s in w["steps"]:               # 评分器也要认得标准答案和所有认可的写法
                for a in [s.get("answer")] + list(s.get("accept") or []):
                    if isinstance(a, str) and not _wp_grade_step(s, a)["ok"]:
                        errs.append(f"评分器不认这种写法：{a}")
        if errs:
            bad[str(w.get("id") if isinstance(w, dict) else w)] = errs
        else:
            good.append(w)
    _WP.update(key=key, bank=good, bad=bad, retired=retired)
    if bad:
        print("[应用题题库] 有 %d 道题未通过自检，已下架：%s" % (len(bad), json.dumps(bad, ensure_ascii=False)))
    return good


def wp_bad() -> dict:
    _wp_bank()
    return _WP["bad"]


def _wp_grade_step(step: dict, user: str) -> dict:
    """评一步：accept 列表严格匹配（归一化后），没匹配上再走 grade_answer 模糊分。
    返回 {ok, score, kind}——算式步允许文字算式，数值步取数字精确比。"""
    u = norm(str(user or ""))
    if not u.strip():
        return {"ok": False, "score": 0, "kind": "blank"}
    accepts = [norm(a) for a in ([step["answer"]] + step.get("accept", []))]
    if u in accepts:
        return {"ok": True, "score": step["score"], "kind": "exact"}
    # 数值题：提取数字比（允许“48瓶”“约3600米”这类写法）
    if step.get("kind") == "number":
        nu, nc = _NUM_RE.findall(u), _NUM_RE.findall(norm(step["answer"]))
        if nc and nu and nc[0] in (nu[0], nu[-1]):   # 只填得数，或写了算式（864÷18=48）：取结果的那个数比
            return {"ok": True, "score": step["score"], "kind": "num"}
        # 数字对了但带单位写错——给一半过程分
        if nc and nu and nu[0] != nc[0] and grade_answer(u, step["answer"]) >= 0.9:
            return {"ok": False, "score": round(step["score"] * 0.5, 1), "kind": "near"}
        return {"ok": False, "score": 0, "kind": "wrong"}
    # 文本题：模糊匹配给 0.5~0.9 分
    g = grade_answer(u, step["answer"])
    if g >= 0.9:
        return {"ok": True, "score": step["score"], "kind": "fuzzy"}
    if g >= 0.5:
        return {"ok": False, "score": round(step["score"] * 0.5, 1), "kind": "near"}
    return {"ok": False, "score": 0, "kind": "wrong"}


def _wp_today_ids(day: str, bank: list) -> list:
    """今日 3 题：按固定顺序每 3 题一组轮换，18 题正好 6 天把整份题库轮完一遍，中间不重复。
    有题被下架（题库变小）时自动重新分组，同样不重复。"""
    import hashlib
    n = len(bank)
    if not n:
        return []
    k = min(3, n)
    order = sorted(bank, key=lambda w: hashlib.md5(("wp-order:" + w["id"]).encode()).hexdigest())
    groups = -(-n // k)                     # 能分几组
    start = ((date.fromisoformat(day) - WP_EPOCH).days % groups) * k
    return [w["id"] for w in order[start:start + k]]


@app.get("/api/wordproblems/today")
def wp_today():
    """今日三题：每 3 题一组按日轮换（整份题库 6 天轮完一遍）；返回题干与分步问题（不含答案），含已做记录。"""
    bank = _wp_bank()
    if not bank:
        raise HTTPException(404, "应用题题库暂时没有通过校验的题，请家长检查 data/word_problems.json")
    day = date.today().isoformat()
    ids = _wp_today_ids(day, bank)
    wmap = {w["id"]: w for w in bank}
    problems, done_total, full_total = [], 0, 0
    with closing(db()) as c:
        for wid in ids:
            w = wmap[wid]
            row = c.execute("SELECT * FROM wp_results WHERE day=? AND wid=? ORDER BY id DESC",
                            (day, wid)).fetchone()
            done = None
            if row:
                done_total += row["score"]
                done = {"score": row["score"], "full": row["full"],
                        "steps": json.loads(row["steps"])}
            full_total += sum(s["score"] for s in w["steps"])
            problems.append({"id": w["id"], "topic": w["topic"], "source": w.get("source", ""),
                             "stem": w["stem"], "solution": "", "steps": [
                                 {"idx": i, "q": s["q"], "kind": s.get("kind", "text"),
                                  "score": s["score"], "hint": s.get("hint", "")}
                                 for i, s in enumerate(w["steps"])],
                             "full": sum(s["score"] for s in w["steps"]), "done": done})
    return {"day": day, "problems": problems,
            "full": full_total,
            "excluded": len(_WP["bad"]),
            "done_all": all(p["done"] for p in problems),
            "done_score": round(done_total, 1) if done_total else 0}


class WPSubmit(BaseModel):
    answers: list


@app.post("/api/wordproblems/submit")
def wp_submit(body: WPSubmit):
    """评卷：一次交 3 题，逐题逐步评分（过程分 + 答案分）。
    answers: [{wid: "wp001", steps: [{idx: 0, answer: "864"}]}]"""
    bank = _wp_bank()
    day = date.today().isoformat()
    ids = _wp_today_ids(day, bank)
    wmap = {w["id"]: w for w in bank}
    body_map = {a.get("wid"): a.get("steps", []) for a in body.answers if isinstance(a, dict)}
    now = datetime.now().isoformat(timespec="seconds")
    results, got_total, full_total, n_answered, n_steps = [], 0, 0, 0, 0
    for wid in ids:
        w = wmap[wid]
        step_results, got = [], 0
        idx_map = {s["idx"]: str(s.get("answer", "")).strip()
                   for s in body_map.get(wid, []) if isinstance(s, dict)}
        for i, s in enumerate(w["steps"]):
            u = idx_map.get(i, "")
            g = _wp_grade_step(s, u)
            got += g["score"]
            n_steps += 1
            if str(u).strip():
                n_answered += 1
            step_results.append({"idx": i, "q": s["q"], "user_answer": u,
                                 "answer": s["answer"], "ok": g["ok"],
                                 "got": g["score"], "full": s["score"],
                                 "hint": s.get("hint", "")})
        full = sum(s["score"] for s in w["steps"])
        got_total += got
        full_total += full
        results.append({"id": w["id"], "topic": w["topic"], "source": w.get("source", ""),
                        "stem": w["stem"], "steps": step_results,
                        "solution": w["solution"], "check": w.get("check", ""),
                        "score": got, "full": full,
                        "all_ok": all(r["ok"] for r in step_results)})
        with closing(db()) as c:
            c.execute("INSERT INTO wp_results(day,wid,topic,score,full,steps,created_at) "
                      "VALUES(?,?,?,?,?,?,?)",
                      (day, w["id"], w["topic"], got, full,
                       json.dumps(step_results, ensure_ascii=False), now))
            c.commit()
    acc = round(100 * got_total / max(1, full_total), 1)
    log_event("wordproblem", "math", ",".join(ids),
              {"score": got_total, "full": full_total, "acc": acc})
    task_ev = None
    if n_steps and n_answered >= max(1, round(n_steps * 0.6)):
        task_ev = _complete_task(["wordproblem"], subject="math", acc=acc,
                                 note="应用题特训战利品")
    return {"day": day, "results": results,
            "score": got_total, "full": full_total, "accuracy": acc,
            "task": task_ev}


# ---------------------------------------------------------------- 阅读特训（周六/周日 · 一篇分层作答）
READING_PATH = DATA_DIR / "reading_bank.json"


def _reading_bank() -> list:
    if not READING_PATH.exists():
        return []
    return json.loads(READING_PATH.read_text(encoding="utf-8")).get("bank", [])


def _reading_today(day: str, bank: list) -> dict:
    import hashlib
    seed = int(hashlib.md5(day.encode()).hexdigest()[:8], 16)
    return bank[seed % len(bank)]


def _grade_reading_q(q: dict, user: str) -> dict:
    """评一道阅读题：
    - choice/judge：归一化精确判（同 quiz）
    - fill：accept 列表 + 模糊匹配（grade_answer 0.9 判对）
    - subjective：关键词组覆盖判——命中 ≥2 组给满分，1 组给 60%，0 组但字数够给 40%（鼓励认真作答）"""
    u = norm(str(user or ""))
    if not u:
        return {"ok": False, "score": 0, "kind": "blank"}
    if q["qtype"] in ("choice", "judge"):
        ua, ca = u, norm(q["answer"])
        if q["qtype"] == "judge":
            ua = "对" if ua in _EQUIV["对"] else ("不对" if ua in _EQUIV["不对"] else ua)
            ca = "对" if ca in _EQUIV["对"] else ("不对" if ca in _EQUIV["不对"] else ca)
        ok = ua == ca
        return {"ok": ok, "score": q["score"] if ok else 0, "kind": "exact" if ok else "wrong"}
    if q["qtype"] == "fill":
        accepts = [norm(a) for a in ([q["answer"]] + q.get("accept", []))]
        if u in accepts:
            return {"ok": True, "score": q["score"], "kind": "exact"}
        g = grade_answer(u, q["answer"])
        if g >= 0.9:
            return {"ok": True, "score": q["score"], "kind": "fuzzy"}
        if g >= 0.5:
            return {"ok": False, "score": round(q["score"] * 0.5, 1), "kind": "near"}
        return {"ok": False, "score": 0, "kind": "wrong"}
    # subjective：关键词组
    groups = q.get("keywords") or []
    hits = sum(1 for g in groups if any(k in u for k in g))
    n_chars = len(u.replace(" ", ""))
    if hits >= 2:
        return {"ok": True, "score": q["score"], "kind": "kw2"}
    if hits == 1:
        return {"ok": n_chars >= 30, "score": round(q["score"] * (0.6 if n_chars >= 30 else 0.4), 1),
                "kind": "kw1"}
    return {"ok": False, "score": round(q["score"] * 0.4, 1) if n_chars >= 30 else 0, "kind": "effort"}


@app.get("/api/reading/today")
def reading_today():
    """今日一篇：周六/周日排课使用；返回短文与题目（不含答案），含已做记录。"""
    bank = _reading_bank()
    if not bank:
        raise HTTPException(404, "no reading bank")
    day = date.today().isoformat()
    a = _reading_today(day, bank)
    done = None
    with closing(db()) as c:
        row = c.execute("SELECT * FROM reading_results WHERE day=? AND aid=? ORDER BY id DESC",
                        (day, a["id"])).fetchone()
        if row:
            done = {"score": row["score"], "full": row["full"]}
    return {"id": a["id"], "title": a["title"], "genre": a["genre"],
            "source": a.get("source", ""), "words": a.get("words", 0),
            "passage": a["passage"],
            "questions": [{"id": q["id"], "level": q["level"], "qtype": q["qtype"],
                           "q": q["q"], "options": q.get("options", []),
                           "score": q["score"]}
                          for q in a["questions"]],
            "full": sum(q["score"] for q in a["questions"]), "done": done}


class ReadingSubmit(BaseModel):
    answers: dict          # {qid: "用户作答"}


@app.post("/api/reading/submit")
def reading_submit(body: ReadingSubmit):
    """评卷：选择/填空精确判，主观题关键词组覆盖判；60% 答题率完成当日 reading 任务。"""
    bank = _reading_bank()
    day = date.today().isoformat()
    a = _reading_today(day, bank)
    qmap = {q["id"]: q for q in a["questions"]}
    got, results, n_ans, n_q = 0, [], 0, len(a["questions"])
    for q in a["questions"]:
        u = str(body.answers.get(q["id"], "")).strip()
        if u:
            n_ans += 1
        g = _grade_reading_q(q, u)
        got += g["score"]
        results.append({"id": q["id"], "level": q["level"], "q": q["q"],
                        "qtype": q["qtype"], "user_answer": u,
                        "answer": q["answer"], "answer_ref": q.get("answer_ref", ""),
                        "ok": g["ok"], "got": g["score"], "full": q["score"],
                        "explain": q.get("explain", "")})
    full = sum(q["score"] for q in a["questions"])
    acc = round(100 * got / max(1, full), 1)
    now = datetime.now().isoformat(timespec="seconds")
    with closing(db()) as c:
        c.execute("INSERT INTO reading_results(day,aid,title,score,full,results,created_at) "
                  "VALUES(?,?,?,?,?,?,?)",
                  (day, a["id"], a["title"], got, full,
                   json.dumps(results, ensure_ascii=False), now))
        c.commit()
    log_event("reading", "chinese", a["id"], {"score": got, "full": full, "acc": acc})
    task_ev = None
    if n_q and n_ans >= max(1, round(n_q * 0.6)):
        task_ev = _complete_task(["reading"], subject="chinese", acc=acc,
                                 note="阅读特训战利品")
    return {"id": a["id"], "title": a["title"], "genre": a["genre"],
            "method": a.get("method", ""),
            "results": results, "score": got, "full": full,
            "accuracy": acc, "task": task_ev}


# ---------------------------------------------------------------- wrongbook / mastery
_MATH4_SCOPE: dict = {"at": 0.0, "out": set()}


def _math4_out_ids() -> set:
    """四年级数学里不属于新教材四上的知识点 id（旧教材单元、下册单元），缓存 10 分钟。
    这些知识点以前出过的错题，不再安排复习。"""
    if time.time() - _MATH4_SCOPE["at"] < 600:
        return _MATH4_SCOPE["out"]
    try:
        data = kg_get(UPSTREAM["math"][0], "/api/topics", {"subject": "数学", "grade": 4, "limit": 200})
        _MATH4_SCOPE.update(at=time.time(), out={t["id"] for t in data["items"] if not _math4_in_scope(t)})
    except Exception:
        pass                              # 图谱连不上时不做过滤，不影响错题本使用
    return _MATH4_SCOPE["out"]


def _math_scope_ok(r: dict) -> bool:
    return r.get("subject") != "math" or r.get("topic_id") not in _math4_out_ids()


@app.get("/api/wrongbook")
def wrongbook():
    with closing(db()) as c:
        rows = [dict(r) for r in c.execute(
            "SELECT w.*, m.name topic_name FROM wrongbook w "
            "LEFT JOIN mastery m ON m.topic_id=w.topic_id "
            "ORDER BY w.stage>=3, w.next_review, w.last_wrong DESC")]
    rows = [r for r in rows if _math_scope_ok(r)]       # 旧教材单元的错题不再出现
    today = date.today().isoformat()
    for r in rows:
        r["done"] = r["stage"] >= SRS_DONE
        r["due"] = not r["done"] and (r["next_review"] or "") <= today
    return {"items": rows, "open": sum(1 for r in rows if not r["done"]),
            "due": sum(1 for r in rows if r["due"]), "gaps": SRS_GAPS}


@app.get("/api/mastery")
def mastery(subject: str = ""):
    with closing(db()) as c:
        if subject:
            rows = [dict(r) for r in c.execute(
                "SELECT * FROM mastery WHERE subject=? ORDER BY updated_at DESC", (subject,))]
        else:
            rows = [dict(r) for r in c.execute("SELECT * FROM mastery ORDER BY updated_at DESC")]
    return {"items": rows}


# ---------------------------------------------------------------- programming tasks
# ---------------------------------------------------------------- Scratch 学习模式（知识点讲解+练习，考试模块封存）
CCL_LESSON_DIR = DATA_DIR / "ccl_lessons"
CCL_LESSON_DIR.mkdir(parents=True, exist_ok=True)


def _ccl_topics_sorted():
    """ccl 全部知识点按依赖链拓扑排序（前置在前），同层按 id。"""
    base = UPSTREAM["programming"][0]
    try:
        data = kg_get(base, "/api/topics", {"subject": "图形化编程", "limit": 100})
        topics = {t["id"]: t for t in data["items"]}
        dep_file = KGDATA_DIR / "dependencies.json"
        deps = json.loads(dep_file.read_text(encoding="utf-8")) if dep_file.exists() else []
    except Exception:
        return []
    indeg = {tid: 0 for tid in topics}
    children = {tid: [] for tid in topics}
    for d in deps if isinstance(deps, list) else deps.get("items", []):
        a, b = d.get("prerequisiteId"), d.get("topicId")
        if a in topics and b in topics:
            indeg[b] += 1
            children[a].append(b)
    order, queue = [], sorted(t for t in indeg if indeg[t] == 0)
    while queue:
        cur = queue.pop(0)
        order.append(cur)
        for nxt in children[cur]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                queue.append(nxt)
                queue.sort()
    for tid in sorted(topics):          # 环/孤立兜底
        if tid not in order:
            order.append(tid)
    return [topics[t] for t in order]


LESSON_PROMPT_HEADER = (
    "你是少儿 Scratch 图形化编程老师，学生是四年级的孩子（9-10 岁），刚开始学习这个知识点，"
    "还没到备考阶段。请用生活化比喻把概念讲懂，再给一个在 TurboWarp（和 Scratch 一样）里"
    "十分钟能做出的小练习。输出严格 JSON（不要 markdown、不要解释）：\n"
    "{\n"
    ' "analogy": "一句话生活比喻（≤30字，孩子秒懂的那种）",\n'
    ' "explain": "讲解正文，3-5句，每句≤28字，提到积木名用「」包住，如「移到 x」",\n'
    ' "steps": ["动手步骤1（对应具体积木）","步骤2","步骤3"],\n'
    ' "why": "学完这个能做出什么酷炫效果（一句，让孩子想动手）",\n'
    ' "watch_out": "最容易踩的一个坑（一句，口语化）"\n'
    "}\n"
    "规则：steps 恰好 3 条、每步只做一个动作；全篇不用英文术语堆砌（列表/积木等中文为主）；"
    "语言像孩子喜欢的那位信息课老师。JSON 必须能被 json.loads 解析。\n\n"
    "知识点：{name}\n说明：{desc}\n掌握标准：{crit}\n所属：{domain}\n")


def _render_prompt2(tpl: str, **kw) -> str:
    for k, v in kw.items():
        tpl = tpl.replace("{" + k + "}", str(v))
    return tpl


@app.get("/api/programming/lessons")
def ccl_lessons():
    """学习地图：按依赖链排序的知识点 + 学习状态。"""
    topics = _ccl_topics_sorted()
    with closing(db()) as c:
        st = {r["topic_id"]: dict(r) for r in c.execute("SELECT * FROM ccl_lesson")}
    items = [{"id": t["id"], "name": t["name"], "domain": t.get("domain", ""),
              "desc": t.get("description", ""),
              "status": st.get(t["id"], {}).get("status", "todo"),
              "best": st.get(t["id"], {}).get("best", 0)} for t in topics]
    learned = sum(1 for i in items if i["status"] == "learned")
    return {"items": items, "learned": learned, "total": len(items)}


@app.get("/api/programming/lesson/{topic_id}")
def ccl_lesson_detail(topic_id: str):
    """讲解卡（LLM 生成+缓存）+ 诊断例题 + 图谱练习题。"""
    base = UPSTREAM["programming"][0]
    try:
        data = kg_get(base, f"/api/topics/{topic_id}")
    except urllib.error.HTTPError:
        raise HTTPException(404, "知识点不存在")
    t = data["topic"]
    cache = CCL_LESSON_DIR / f"{topic_id}.json"
    if cache.exists():
        card = json.loads(cache.read_text(encoding="utf-8"))
    else:
        prompt = _render_prompt2(
            LESSON_PROMPT_HEADER, name=t["name"], desc=t.get("description", ""),
            crit="；".join(t.get("mastery_criteria", [])[:2]), domain=t.get("domain", ""))
        try:
            card = _extract_json(_llm_chat(prompt, max_tokens=800))
            _write_json(cache, card)
        except Exception as e:
            card = {"analogy": "", "explain": t.get("description", ""),
                    "steps": [], "why": "", "watch_out": f"讲解生成失败（{str(e)[:40]}），可重试"}
    dq = t.get("diagnostic_question") or {}
    qs = data.get("questions", [])[:5]
    domain = t.get("domain", "")
    # 干扰项只来自本关（人工选项表 / 题干二选一 / 同关答案），不再跨知识点抽取
    local_pool = [str(qz["answer"]) for qz in qs if qz.get("answer")] + \
        ([str(dq["answer"])] if dq.get("answer") else [])

    def shaped(qid, key, qtext, qans, qexpl):
        row = {"id": qid, "question": qtext, "explanation": qexpl}
        row.update(ccl_shape(key, qtext, str(qans or ""), local_pool))   # 点选优先，答案不外泄
        return row
    quiz = [shaped(qz["id"], qz["id"], qz["prompt"], qz["answer"], qz.get("explanation", "")) for qz in qs]
    diag = shaped("diag", f"{topic_id}:diag", dq.get("question", ""), dq.get("answer", ""), "") \
        if dq.get("question") else None
    prereq = [{"id": p["id"], "name": p["name"], "status": "todo"} for p in data.get("prerequisites", [])]
    with closing(db()) as c:
        rows = {r["topic_id"]: r["status"] for r in c.execute(
            "SELECT topic_id,status FROM ccl_lesson")}
    for p in prereq:
        p["status"] = rows.get(p["id"], "todo")
    return {"topic": {"id": t["id"], "name": t["name"], "domain": domain},
            "card": card, "diagnostic": diag, "quiz": quiz, "prerequisites": prereq,
            "status": rows.get(topic_id, "todo")}


class LessonLearned(BaseModel):
    topic_id: str = ""


@app.post("/api/programming/lesson/{topic_id}/learned")
def ccl_lesson_learned(topic_id: str):
    """动手做完小练习后点「学会了」——只做正向记录，不验收不打分。"""
    now = datetime.now().isoformat(timespec="seconds")
    with closing(db()) as c:
        c.execute("INSERT INTO ccl_lesson(topic_id,status,best,attempts,updated_at) "
                  "VALUES(?, 'learned', 0, 0, ?) "
                  "ON CONFLICT(topic_id) DO UPDATE SET status='learned', updated_at=excluded.updated_at",
                  (topic_id, now))
        c.commit()
    log_event("ccl_lesson", "programming", topic_id, "learned")
    with closing(db()) as c:
        r = c.execute("SELECT best, attempts FROM ccl_lesson WHERE topic_id=?", (topic_id,)).fetchone()
    if not r or not r["attempts"]:
        return {"ok": True, "task": None, "need_practice": True}
    task_ev = _complete_task(["ccl"], acc=100 * (r["best"] or 0), note="工程特训战利品")
    return {"ok": True, "task": task_ev, "need_practice": False}


class LessonSubmit(BaseModel):
    answers: dict                     # {question_id: answer}


@app.post("/api/programming/lesson/{topic_id}/submit")
def ccl_lesson_submit(topic_id: str, body: LessonSubmit):
    """随堂练判分（复用零容错+归一化口径），结果记 best/attempts，不进错题本（学习期不设红区压力）。"""
    base = UPSTREAM["programming"][0]
    try:
        data = kg_get(base, f"/api/topics/{topic_id}")
    except urllib.error.HTTPError:
        raise HTTPException(404, "知识点不存在")
    qmap = {qz["id"]: qz for qz in data.get("questions", [])}
    dq = (data.get("topic") or {}).get("diagnostic_question") or {}
    if dq.get("question") and dq.get("answer"):   # 诊断例题也计分
        qmap["diag"] = {"id": "diag", "key": f"{topic_id}:diag", "prompt": dq["question"],
                        "answer": dq["answer"], "explanation": dq.get("explanation", "")}
    local_pool = [str(q["answer"]) for q in data.get("questions", [])[:5] if q.get("answer")] + \
        ([str(dq["answer"])] if dq.get("answer") else [])
    results, right = [], 0
    for qid, ans in body.answers.items():
        qz = qmap.get(qid)
        if not qz:
            continue
        shape = ccl_shape(qz.get("key", qid), qz["prompt"], str(qz["answer"]), local_pool)
        ok = ccl_judge(shape, str(ans), str(qz["answer"]))
        right += ok
        results.append({"id": qid, "question": qz["prompt"], "user": str(ans),
                        "answer": qz["answer"], "mastered": ok,
                        "explanation": qz.get("explanation", "")})
    total = len(results)
    if not total:
        raise HTTPException(400, "empty answers")
    acc = round(right / total, 2)
    now = datetime.now().isoformat(timespec="seconds")
    with closing(db()) as c:
        c.execute("INSERT INTO ccl_lesson(topic_id,status,best,attempts,updated_at) "
                  "VALUES(?, 'practiced', ?, 1, ?) "
                  "ON CONFLICT(topic_id) DO UPDATE SET best=MAX(ccl_lesson.best,excluded.best), "
                  "attempts=ccl_lesson.attempts+1, updated_at=excluded.updated_at",
                  (topic_id, acc, now))
        c.commit()
    log_event("ccl_quiz", "programming", topic_id, {"right": right, "total": total})
    return {"right": right, "total": total, "results": results}


@app.get("/api/programming/tasks")
def programming_tasks():
    prog = load_prog_tasks()
    with closing(db()) as c:
        state = {r["task_id"]: dict(r) for r in c.execute("SELECT * FROM prog_state")}
    out = []
    for t in prog:
        st = state.get(t["id"], {})
        out.append({**t, "status": st.get("status", "todo"),
                    "upload": st.get("upload", ""), "verified": st.get("verified", 0),
                    "checklist": json.loads(st.get("checklist", "[]"))})
    return {"items": out}


@app.post("/api/programming/{task_id}/upload")
async def prog_upload(task_id: str, file: UploadFile = File(...)):
    prog = {t["id"]: t for t in load_prog_tasks()}
    if task_id not in prog:
        raise HTTPException(404, "unknown task")
    if not file.filename.lower().endswith(".sb3"):
        raise HTTPException(400, "仅接受 Scratch 项目文件（.sb3）")
    dest = UPLOAD_DIR / f"{task_id}_{int(datetime.now().timestamp())}.sb3"
    dest.write_bytes(await file.read())
    with closing(db()) as c:
        c.execute(
            "INSERT INTO prog_state(task_id,status,upload,updated_at) VALUES(?,?,?,?) "
            "ON CONFLICT(task_id) DO UPDATE SET status='submitted', upload=excluded.upload, "
            "updated_at=excluded.updated_at",
            (task_id, "submitted", dest.name, datetime.now().isoformat(timespec="seconds")))
        c.commit()
    log_event("prog_upload", "programming", task_id, dest.name)
    task_ev = _complete_task(["code"], note="创作课战利品")
    return {"ok": True, "saved": dest.name, "task": task_ev}


class VerifyBody(BaseModel):
    checklist: list[bool]
    passed: bool


def _require_parent(x_parent_pin: str | None):
    if PARENT_PIN and not hmac.compare_digest((x_parent_pin or "").encode(), PARENT_PIN.encode()):
        raise HTTPException(403, "家长 PIN 不正确")


@app.post("/api/programming/{task_id}/verify")
def prog_verify(task_id: str, body: VerifyBody, x_parent_pin: str | None = Header(default=None)):
    _require_parent(x_parent_pin)
    prog = {t["id"]: t for t in load_prog_tasks()}
    if task_id not in prog:
        raise HTTPException(404, "unknown task")
    status = "verified" if body.passed else "redo"
    with closing(db()) as c:
        c.execute(
            "INSERT INTO prog_state(task_id,status,verified,checklist,updated_at) "
            "VALUES(?,?,?,?,?) ON CONFLICT(task_id) DO UPDATE SET status=excluded.status, "
            "verified=excluded.verified, checklist=excluded.checklist, updated_at=excluded.updated_at",
            (task_id, status, 1 if body.passed else 0, json.dumps(body.checklist),
             datetime.now().isoformat(timespec="seconds")))
        c.commit()
    log_event("prog_verify", "programming", task_id, {"passed": body.passed})
    return {"ok": True, "status": status}


# ---------------------------------------------------------------- KET 周计划 / 图形化四级 36 课
@app.get("/api/ket/plan")
def ket_plan_api():
    """当天 KET 计划（认词/主项/听英语三件套或 ★ 时间表）+ 19 周总览。"""
    data = _ket_plan_data()
    today = date.today()
    ctx = _ket_day_ctx(today)
    kw, kd = ctx.get("week_info") or {}, ctx.get("day_info") or {}
    words = _ket_words()
    day_words = [{"word": w[0], "zh": w[1], "id": w[2]} for w in kd.get("words", [])]
    spell_ids = _ket_spell_ids(today)
    seq, assign = _ket_schedule()
    slot = {(w["week"], d["day"]): (KET_START + timedelta(days=i)).isoformat()
            for i, (w, d) in ((i, seq[assign[i]]) for i in range(len(seq)))}
    weeks = []
    for x in data.get("weeks", []):
        weeks.append({
            "week": x["week"], "skipped": x["week"] < KET_START_WEEK,
            "stage": x.get("stage", ""), "context": x.get("context", ""),
            "cap": x.get("cap", 0), "focus": x.get("focus", ""), "parent": x.get("parent", ""),
            "materials": x.get("materials", ""), "word_mode": x.get("word_mode", ""),
            "n_words": x.get("n_words", 0), "n_spell": len(x.get("spell", [])),
            "n_syn": len(x.get("synonyms", [])),
            "synonyms": x.get("synonyms", [])[:30],
            "days": [{"day": d["day"], "title": d.get("title", ""), "minutes": d.get("minutes", 0),
                      "special": bool(d.get("special")), "topic": d.get("topic", ""),
                      "n_words": len(d.get("words", [])),
                      "date": slot.get((x["week"], d["day"]), ""),
                      "kind": _ket_special_kind(d)} for d in x["days"]],
        })
    return {
        "today": {
            "week": ctx.get("week"), "day": ctx.get("day"),
            "stage": kw.get("stage", ""), "context": kw.get("context", ""),
            "cap": kw.get("cap", 0), "focus": kw.get("focus", ""),
            "parent": kw.get("parent", ""), "materials": kw.get("materials", ""),
            "word_mode": kw.get("word_mode", ""),
            "title": kd.get("title", ""), "minutes": kd.get("minutes", 0),
            "minutes_note": kd.get("minutes_note", ""), "special": bool(kd.get("special")),
            "kid": kd.get("kid", []), "schedule": kd.get("schedule", []),
            "prep": kd.get("prep", []), "leave": kd.get("leave", []),
            "topic": kd.get("topic", ""), "words": day_words,
            "moved": bool(ctx.get("moved")), "plan_date": ctx.get("plan_date", ""),
            "kind": _ket_special_kind(kd),
            "spell": [{"word": words[i]["word"], "zh": words[i].get("zh", ""), "id": i}
                      for i in spell_ids if i in words],
        },
        "weeks": weeks,
        "start_week": KET_START_WEEK,
        "start_date": KET_START.isoformat(),
    }


@app.get("/api/programming/plan")
def ccl_plan_api():
    """图形化四级 36 课教案：课表 + 今日课 / 漏课 / 下一课。"""
    data = _ccl_plan()
    done = _ccl_done_map()
    today = date.today()
    iso = today.isoformat()
    lessons = []
    for l in _ccl_lessons():
        item = dict(l)
        item["done"] = l["n"] in done
        item["done_at"] = done.get(l["n"], "")
        lessons.append(item)
    sched = _ccl_lesson_for(today)
    today_lesson = None
    if sched:
        today_lesson = dict(sched)
        today_lesson["done"] = sched["n"] in done
        today_lesson["done_at"] = done.get(sched["n"], "")
        today_lesson["overdue"] = sched.get("iso", "") < iso
    return {
        "meta": data.get("meta", {}), "stages": data.get("stages", {}),
        "lessons": lessons, "total": len(lessons), "done_count": len(done),
        "today": today_lesson,
        "missed": [l for l in lessons if l.get("iso", "") < iso and not l["done"]][:3],
        "next": next((l for l in lessons if not l["done"]), None),
        "week_done": _ccl_done_in_week(today),
        "is_class_day": today.weekday() in (1, 3, 5) or any(
            l.get("iso") == iso for l in lessons),
    }


@app.post("/api/programming/plan/{n}/done")
def ccl_plan_done(n: int):
    """上完第 n 课打卡（教案课，不是知识点闯关）：记状态并结算当天编程任务。"""
    lesson = next((l for l in _ccl_lessons() if l["n"] == n), None)
    if not lesson:
        raise HTTPException(404, "没有这一课")
    now = datetime.now().isoformat(timespec="seconds")
    with closing(db()) as c:
        c.execute("INSERT INTO ccl_plan_state(n, done_at, note) VALUES(?,?,?) "
                  "ON CONFLICT(n) DO UPDATE SET done_at=excluded.done_at",
                  (n, now, lesson["title"]))
        c.commit()
    log_event("ccl_plan", "programming", str(n), {"title": lesson["title"]})
    task_ev = _complete_task(["ccl"], subject="programming", acc=100,
                             note=f"图形化四级第{n:02d}课")
    return {"ok": True, "n": n, "task": task_ev}


# ---------------------------------------------------------------- KET listening
LISTEN_DIR = DATA_DIR / "listening"
LISTEN_LOG = DATA_DIR / "listening_progress.json"


_LISTEN = {"key": None, "items": [], "bad": {}}
LISTEN_PART_NAME = {1: "短对话 · 选择", 2: "独白 · 笔记填空", 3: "对话 · 选择",
                    4: "独白 · 笔记填空", 5: "对话 · 信息填空"}
LISTEN_EPOCH = date(2026, 12, 20)      # 每日推荐轮换的起点
LISTEN_RECENT_DAYS = 14               # 做过的材料多少天内不再推荐


def _listen_valid(it) -> bool:
    """材料结构完整才能上架：题型、台词、每题 3 个选项且含答案。"""
    if not isinstance(it, dict) or not isinstance(it.get("id"), str):
        return False
    if it.get("part") not in LISTEN_PART_NAME or not isinstance(it.get("title"), str):
        return False
    if not isinstance(it.get("script"), list) or not it["script"]:
        return False
    qs = it.get("questions")
    if not isinstance(qs, list) or len(qs) < 3:
        return False
    for q in qs:
        opts = [str(x) for x in (q.get("options") or [])]
        if len(opts) != 3 or len(set(norm(x) for x in opts)) != 3:
            return False
        if norm(str(q.get("answer", ""))) not in [norm(x) for x in opts]:
            return False
        if not isinstance(q.get("q"), str) or "answer" not in q:
            return False
    return True


def _listen_items():
    p = LISTEN_DIR / "items.json"
    if not p.exists():
        return []
    st = p.stat()
    key = (st.st_mtime_ns, st.st_size)
    if _LISTEN["key"] == key:
        return _LISTEN["items"]
    try:
        raw = json.load(open(p, encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raw = []
    good = [it for it in raw if _listen_valid(it)]
    bad = {str(it.get("id") if isinstance(it, dict) else it) for it in raw} - {it["id"] for it in good}
    _LISTEN.update(key=key, items=good, bad=bad)
    if bad:
        print(f"[听力题库] 有 {len(bad)} 段材料格式不完整，已下架：{sorted(bad)}")
    return good


def _listen_order(items: list) -> list:
    """每日推荐的顺序：五种题型轮流出现，同一题型内按编号。"""
    by_part = {}
    for it in sorted(items, key=lambda x: x["id"]):
        by_part.setdefault(it["part"], []).append(it["id"])
    order = []
    while any(by_part.values()):
        for part in sorted(by_part):
            if by_part[part]:
                order.append(by_part[part].pop(0))
    return order


def _listen_today_id(day: str, items: list) -> str | None:
    """今天推荐哪一段：从当天在轮换表里的位置往后找，跳过 14 天内做过的和还没音频的。
    30 段正好 30 天轮完一圈；做过的材料两周内不会再被推荐。"""
    order = [i for i in _listen_order(items)
             if (LISTEN_DIR / "audio" / f"{i}_normal.wav").exists()] or _listen_order(items)
    if not order:
        return None
    d = date.fromisoformat(day)
    cutoff = (d - timedelta(days=LISTEN_RECENT_DAYS)).isoformat()
    log = _listen_log()
    base = (d - LISTEN_EPOCH).days
    for k in range(len(order)):
        wid = order[(base + k) % len(order)]
        if (log.get(wid) or {}).get("last", "") < cutoff:
            return wid
    return order[base % len(order)]


def _listen_log() -> dict:
    if LISTEN_LOG.exists():
        return json.loads(LISTEN_LOG.read_text(encoding="utf-8"))
    return {}


LISTEN_CHOICE_PATH = DATA_DIR / "listening_choice_options.json"
LISTEN_CHOICE_BRIEF = {
    1: "听对话，选出正确答案。",
    2: "听一段独白，选出正确的词补全笔记。",
    3: "听对话，选出正确答案。",
    4: "听一段独白，选出正确的词补全笔记。",
    5: "听对话，选出正确的信息。",
}


def _listen_fill_enabled() -> bool:
    """起步阶段默认全部选择题；在 .env 设 LISTEN_FILL_FROM=YYYY-MM-DD 后，从该日起恢复填空。"""
    raw = os.environ.get("LISTEN_FILL_FROM", "").strip()
    if not raw:
        return False
    try:
        return date.today() >= date.fromisoformat(raw)
    except ValueError:
        return False


def _listen_choice_map() -> dict:
    if not LISTEN_CHOICE_PATH.exists():
        return {}
    try:
        return json.loads(LISTEN_CHOICE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _listen_question(item_id: str, idx: int, qz: dict, choice_map: dict | None = None,
                     fill_enabled: bool | None = None) -> dict:
    """出题与判分共用：返回本阶段实际展示的题型、选项和标准答案。"""
    answer = str(qz.get("answer", ""))
    opts = [str(x) for x in (qz.get("options") or [])]
    if not opts and not (_listen_fill_enabled() if fill_enabled is None else fill_enabled):
        # 旧材料的填空题：选择题阶段的选项取自 listening_choice_options.json
        cmap = _listen_choice_map() if choice_map is None else choice_map
        opts = [str(x) for x in cmap.get(item_id, {}).get(str(idx), [])]
        if opts and norm(answer) not in [norm(x) for x in opts]:
            opts = [answer] + opts[:2]
    opts = list(dict.fromkeys(opts))
    # 填空题在选择题阶段以选择题出现；选项每次都重新打乱，答案位置不固定
    is_choice = bool(opts) and not (_listen_fill_enabled() if fill_enabled is None else fill_enabled)
    if is_choice:
        random.shuffle(opts)
    return {"q": qz["q"], "options": opts if is_choice else [], "answer": answer,
            "kind": "choice" if is_choice else "fill"}


def _listen_shape(it: dict, log: dict, cmap: dict, fill_on: bool) -> dict:
    """给前端的材料：题干、选项（不含答案）、做过的记录。"""
    shaped = [_listen_question(it["id"], i, q, cmap, fill_on) for i, q in enumerate(it["questions"])]
    rec = log.get(it["id"]) or {}
    all_choice = all(q["kind"] == "choice" for q in shaped)
    return {
        "id": it["id"], "part": it["part"], "part_name": LISTEN_PART_NAME[it["part"]],
        "title": it["title"],
        "brief": LISTEN_CHOICE_BRIEF[it["part"]] if all_choice else it["brief"],
        "audio_ready": (LISTEN_DIR / "audio" / f"{it['id']}_normal.wav").exists(),
        "questions": [{"q": q["q"], "options": q["options"], "kind": q["kind"]} for q in shaped],
        "n_questions": len(shaped),
        "best": rec.get("best"), "attempts": rec.get("attempts", 0), "last": rec.get("last"),
    }


@app.get("/api/listening/items")
def listening_items():
    log, cmap, fill_on = _listen_log(), _listen_choice_map(), _listen_fill_enabled()
    items = _listen_items()
    today_id = _listen_today_id(date.today().isoformat(), items)
    out = [_listen_shape(it, log, cmap, fill_on) for it in items]
    for x in out:
        x["is_today"] = x["id"] == today_id
    return {"items": out, "total": len(items), "bad": sorted(_LISTEN["bad"])}


@app.get("/api/listening/today")
def listening_today():
    """今天推荐的一段听力。"""
    day = date.today().isoformat()
    items = _listen_items()
    wid = _listen_today_id(day, items)
    it = next((x for x in items if x["id"] == wid), None)
    if not it:
        raise HTTPException(404, "听力题库暂时没有可用的材料")
    rec = _listen_log().get(wid) or {}
    return {"day": day, "today": _listen_shape(it, _listen_log(), _listen_choice_map(), _listen_fill_enabled()),
            "last_done": rec.get("last")}


@app.get("/api/listening/{item_id}/audio")
def listening_audio(item_id: str, speed: str = "normal"):
    if speed not in ("normal", "slow"):
        raise HTTPException(400, "speed must be normal|slow")
    wav = LISTEN_DIR / "audio" / f"{item_id}_{speed}.wav"
    if not wav.exists():
        raise HTTPException(404, "audio not ready yet")
    return FileResponse(wav, media_type="audio/wav")


class ListenSubmit(BaseModel):
    answers: dict


@app.post("/api/listening/{item_id}/submit")
def listening_submit(item_id: str, body: ListenSubmit):
    it = next((x for x in _listen_items() if x["id"] == item_id), None)
    if not it:
        raise HTTPException(404, "item not found")
    results, right = [], 0
    cmap, fill_on = _listen_choice_map(), _listen_fill_enabled()
    for i, raw_q in enumerate(it["questions"]):
        qz = _listen_question(item_id, i, raw_q, cmap, fill_on)
        user = norm(str(body.answers.get(str(i), "")))
        correct = norm(qz["answer"])
        if qz["kind"] == "choice":
            ok = bool(user) and user == correct
        else:
            ok = bool(user) and (user == correct or (len(user) >= 3 and user in correct)
                                 or (len(correct) >= 3 and correct in user))
        if ok:
            right += 1
        results.append({"q": qz["q"], "user_answer": body.answers.get(str(i), ""),
                        "correct_answer": qz["answer"], "mastered": bool(ok), "kind": qz["kind"]})
    total = len(results)
    pct = round(100 * right / total, 1) if total else 0
    log = _listen_log()
    rec = log.get(item_id, {"attempts": 0, "best": 0})
    rec["attempts"] += 1
    rec["best"] = max(rec.get("best", 0), pct)
    rec["last"] = date.today().isoformat()
    log[item_id] = rec
    _write_json(LISTEN_LOG, log)
    # 正确率 >=60% 视为完成今日听力任务
    task_ev = (_complete_task(["listening"], subject="english", acc=pct, note="情报接收战利品")
               if pct >= 60 else None)
    log_event("listening", "english", item_id, {"pct": pct, "right": right, "total": total})
    transcript = [{"speaker": s, "line": t} for s, t in it["script"]]
    return {"right": right, "total": total, "accuracy": pct,
            "results": results, "transcript": transcript, "task": task_ev,
            "task_done_before": bool(pct >= 60 and task_ev is None)}


# ---------------------------------------------------------------- KET 背词（百词斩式）+ 听写
KET_PATH = DATA_DIR / "ket_wordlist.json"
KET_STATE = DATA_DIR / "ket_progress.json"
KET_EX_PATH = DATA_DIR / "ket_examples_v2.json"
KET_P0_PATH = DATA_DIR / "ket_p0_manifest.json"
KET_DICT_STATE = DATA_DIR / "ket_dict_progress.json"
DICT_DIR = LISTEN_DIR / "dict"
VOCAB_AUDIO_DIR = LISTEN_DIR / "vocab"
KET_DAILY_NEW = int(os.environ.get("KET_DAILY_NEW", "10"))   # 每天新词数
KET_REVIEW_CAP = 20                                           # 每天最多复习词数
KET_INTERVALS = [1, 2, 4, 7, 15, 30]                         # 背词遗忘曲线：第 n 阶到期间隔（天）
AUDIO_CACHE = {"Cache-Control": "public, max-age=2592000, immutable"}
AUDIO_VER = "3"          # 音频重新合成后递增，让浏览器丢弃旧缓存（3：单词发音改用有道词典英音）

_ket_cache: dict = {}


def _ket_load():
    if not KET_PATH.exists():
        raise HTTPException(404, "KET 词表未入库（data/ket_wordlist.json 缺失）")
    mt = KET_PATH.stat().st_mtime, KET_EX_PATH.stat().st_mtime if KET_EX_PATH.exists() else 0
    if _ket_cache.get("mt") != mt:
        meta = json.loads(KET_PATH.read_text(encoding="utf-8"))
        ex = json.loads(KET_EX_PATH.read_text(encoding="utf-8")) if KET_EX_PATH.exists() else {}
        words = {}
        for u in meta["units"]:
            for w in u["words"]:
                e = ex.get(w["id"]) or {}
                if e.get("a2_ok"):        # 新例句通过 A2 校验才替换旧例句
                    w = w | {"example": e["example"], "example_zh": e["example_zh"]}
                words[w["id"]] = w | {"emoji": e.get("emoji", "")}
        p0 = [it["id"] for it in json.loads(KET_P0_PATH.read_text(encoding="utf-8"))["items"]] \
            if KET_P0_PATH.exists() else []
        order = [i for i in p0 if i in words] + [i for i in words if i not in set(p0)]
        _ket_cache.update(mt=mt, meta=meta, words=words, order=order)
    return _ket_cache["meta"]


def _ket_words() -> dict:
    _ket_load()
    return _ket_cache["words"]


def _ket_order() -> list:
    _ket_load()
    return _ket_cache["order"]


def _ket_unit_size() -> int:
    return KET_DAILY_NEW


def _ket_state() -> dict:
    st = json.loads(KET_STATE.read_text(encoding="utf-8")) if KET_STATE.exists() else {}
    if st.get("v") != 2:            # 旧版按单元记录 → 迁移为逐词记录
        words, today = {}, date.today().isoformat()
        try:
            units = _ket_load()["units"][: st.get("learned_units", 0)]
            for u in units:
                for w in u["words"]:
                    words[w["id"]] = {"stage": 1, "next": today, "first": today, "wrong": 0}
        except HTTPException:
            pass
        st = {"v": 2, "words": words, "log": {}}
    return st


def _ket_save(st: dict) -> None:
    _write_json(KET_STATE, st)


def _ket_clean_zh(zh: str) -> str:
    return re.sub(r"^\S{1,6}\.\s*", "", zh or "").strip()


def _ket_audio_url(wid: str, kind: str) -> str | None:
    return f"/api/ket/audio/{wid}/{kind}?v={AUDIO_VER}" if (VOCAB_AUDIO_DIR / f"{wid}-{kind}.mp3").exists() else None


def _ket_card(wid: str, rnd: random.Random) -> dict:
    words = _ket_words()
    w = words[wid]
    right = _ket_clean_zh(w["zh"])
    pos0 = (w.get("pos") or "").split(",")[0].strip()
    pool = [x for x in words.values() if x["id"] != wid and (x.get("pos") or "").split(",")[0].strip() == pos0]
    if len(pool) < 3:
        pool = [x for x in words.values() if x["id"] != wid]
    opts = {right}
    for x in rnd.sample(pool, min(len(pool), 12)):
        z = _ket_clean_zh(x["zh"])
        if z and z not in opts and len(opts) < 4:
            opts.add(z)
    opts = sorted(opts, key=lambda _: rnd.random())
    return {"id": wid, "word": w["word"], "pos": w.get("pos", ""), "ipa": w.get("ipa", ""),
            "zh": w["zh"], "meaning": right, "options": opts, "emoji": w.get("emoji", ""),
            "example": w.get("example", ""), "example_zh": w.get("example_zh", ""),
            "audio_word": _ket_audio_url(wid, "w"), "audio_example": _ket_audio_url(wid, "e")}


def _ket_plan(st: dict, day: str) -> dict:
    """当天计划：首次打开时锁定 新词 + 到期复习词，之后当天不再变化。"""
    log = st["log"].setdefault(day, {})
    if "new" not in log:
        learned = st["words"]
        if _ket_plan_data().get("weeks"):
            # 按周计划取词：认读周 = 作业纸当天那批；拼写/保温/快过周没有新认读词
            log["new"] = _ket_day_word_ids(date.fromisoformat(day), learned)
        else:
            log["new"] = [i for i in _ket_order() if i not in learned][:KET_DAILY_NEW]
        due = sorted((i for i, s in learned.items() if s["next"] <= day),
                     key=lambda i: (learned[i]["next"], -learned[i].get("wrong", 0)))
        log["review"] = due[:_ket_review_cap(date.fromisoformat(day))]
        log.setdefault("answered", {})          # id -> 首答是否认对
        log.setdefault("missed", [])            # 今天认错/不认识过的词（听写优先）
        log.setdefault("done", False)
        _ket_save(st)
    return log


@app.get("/api/ket/today")
def ket_today():
    meta = _ket_load()
    with _FILE_LOCK:
        st = _ket_state()
        day = date.today().isoformat()
        plan = _ket_plan(st, day)
    rnd = random.Random(day)
    ans = plan["answered"]
    cards = [_ket_card(i, rnd) | {"kind": "new"} for i in plan["new"]] + \
            [_ket_card(i, rnd) | {"kind": "review"} for i in plan["review"]]
    for c in cards:
        c["answered"] = c["id"] in ans
    ctx = _ket_day_ctx(date.today())
    kw, kd = ctx.get("week_info") or {}, ctx.get("day_info") or {}
    return {"day": day, "done": plan["done"], "total_words": meta["total_words"],
            "learned": len(st["words"]), "daily_new": len(plan["new"]),
            "plan": {"week": ctx.get("week"), "day": ctx.get("day"),
                     "mode": kw.get("word_mode", ""), "stage": kw.get("stage", ""),
                     "context": kw.get("context", ""), "cap": kw.get("cap", 0),
                     "focus": kw.get("focus", ""), "special": bool(kd.get("special")),
                     "title": kd.get("title", ""), "topic": kd.get("topic", ""),
                     "n_spell": len(_ket_spell_ids(date.today()))},
            "cards": cards, "missed": plan["missed"],
            "deeptutor_hint": "KET 口语考官 persona 可以用这些词聊天"}


@app.get("/api/ket/audio/{word_id}/{kind}")
def ket_audio(word_id: str, kind: str):
    if not re.fullmatch(r"ket-\d{4}", word_id) or kind not in ("w", "e"):
        raise HTTPException(400, "bad id")
    f = VOCAB_AUDIO_DIR / f"{word_id}-{kind}.mp3"
    if not f.exists():
        raise HTTPException(404, "audio not ready")
    return FileResponse(f, media_type="audio/mpeg", headers=AUDIO_CACHE)


class KetAnswer(BaseModel):
    id: str
    ok: bool                 # 选对释义（选错或点"不认识"=False）


@app.post("/api/ket/learn/answer")
def ket_answer(body: KetAnswer):
    """只按当天【首次】作答记分：首答对→升阶；首答错→回到第 0 阶、明天再见，并进入今日听写优先池。"""
    day = date.today().isoformat()
    with _FILE_LOCK:
        st = _ket_state()
        plan = _ket_plan(st, day)
        if body.id not in plan["new"] and body.id not in plan["review"]:
            raise HTTPException(400, "不是今天的词")
        if body.id in plan["answered"]:
            return {"ok": True, "first": False}
        plan["answered"][body.id] = body.ok
        s = st["words"].get(body.id)
        if s is None:                                  # 新词第一次见
            s = st["words"][body.id] = {"stage": 0, "first": day, "wrong": 0}
            s["stage"] = 1 if body.ok else 0
        elif body.ok:
            s["stage"] = min(s["stage"] + 1, len(KET_INTERVALS) - 1)
        else:
            s["stage"] = 0
        if not body.ok:
            s["wrong"] = s.get("wrong", 0) + 1
            if body.id not in plan["missed"]:
                plan["missed"].append(body.id)
        s["last"] = day
        s["next"] = (date.today() + timedelta(days=KET_INTERVALS[s["stage"]])).isoformat()
        _ket_save(st)
    return {"ok": True, "first": True, "stage": s["stage"], "next": s["next"]}


@app.post("/api/ket/done")
def ket_done():
    """今日新词 + 复习词全部过一遍后入库；按首答认对率结算。"""
    day = date.today().isoformat()
    with _FILE_LOCK:
        st = _ket_state()
        plan = _ket_plan(st, day)
        if plan["done"]:
            raise HTTPException(400, "今日补给已入库，明天再领新词")
        todo = [i for i in plan["new"] + plan["review"] if i not in plan["answered"]]
        if todo:
            raise HTTPException(400, f"还有 {len(todo)} 个词没过完，先把卡片刷完")
        n = len(plan["answered"]) or 1
        acc = round(100 * sum(1 for v in plan["answered"].values() if v) / n)
        plan["done"], plan["acc"] = True, acc
        _ket_save(st)
    log_event("ket_words", "english", day, {"new": len(plan["new"]), "review": len(plan["review"]),
                                            "acc": acc, "total": len(plan["answered"]),
                                            "right": sum(1 for v in plan["answered"].values() if v)})
    task_ev = _complete_task(["vocab"], subject="english", note="补给战利品", base=10)
    return {"ok": True, "acc": acc, "learned": len(st["words"]), "missed": len(plan["missed"]),
            "task": task_ev}


# ---------------------------------------------------------------- KET 听写（今日词 + 错词）
def _dict_manifest() -> list[dict]:
    if not KET_P0_PATH.exists():
        raise HTTPException(404, "P0 词单未生成（ket_p0_manifest.json 缺失）")
    return json.loads(KET_P0_PATH.read_text(encoding="utf-8"))["items"]


def _dict_answer(word: str) -> str:
    """与音频合成口径一致：取第一个规范词形（a/an→a，blond(e)→blond）。"""
    return word.split("/")[0].split("(")[0].split(",")[0].strip().lower()


def _norm_spelling(s: str) -> str:
    return re.sub(r"[\s\-'’.·]", "", (s or "").strip().lower())


def _dict_state() -> dict:
    if KET_DICT_STATE.exists():
        return json.loads(KET_DICT_STATE.read_text(encoding="utf-8"))
    return {"done": {}, "wrong": {}, "log": {}}   # done{id:date} wrong{id:{streak,last}} log{date:{score}}


def _dict_save(st: dict):
    _write_json(KET_DICT_STATE, st)


def _dict_audio_file(wid: str) -> Path | None:
    for f in (DICT_DIR / f"{wid}.wav", VOCAB_AUDIO_DIR / f"{wid}-w.mp3"):
        if f.exists():
            return f
    return None


def _dict_queue(n: int = 10) -> tuple[list[dict], str | None]:
    """默写只考【单词记忆】里背过的词（没在单词记忆里出现过的词一律不考）。今天的卡片没背完 → 返回提示。
    优先级：
    1) 今天背词时认错 / 不认识的词      2) 今天新背的词      3) 今天复习到的词
    4) 今天要拼、且以前记过的词         5) 以前拼错、还没消灭的词（最多占 3 个）
    6) 以前背过、还没默写对过的词（最早背的先考）
    """
    day = date.today().isoformat()
    ds = _dict_state()
    with _FILE_LOCK:
        ks = _ket_state()
        plan = _ket_plan(ks, day)
        learned = ks["words"]
    left = [i for i in plan["new"] + plan["review"] if i not in plan["answered"]]
    if left:
        return [], f"先去「单词记忆」背完今天的词（还剩 {len(left)} 张卡），再来默写"
    words = _ket_words()
    today_ok = set((ds["log"].get(day) or {}).get("ids", []))   # 今天已经默写对过的不重复考
    ans = plan.get("answered", {})
    prev_wrong = sorted((i for i, w in ds["wrong"].items()
                         if w["streak"] < 2 and w["last"] < day and i in learned),
                        key=lambda i: ds["wrong"][i]["last"])
    groups = [("missed", [i for i in plan.get("missed", [])]),
              ("new", [i for i in plan.get("new", []) if i in ans]),
              ("review", [i for i in plan.get("review", []) if i in ans]),
              ("spell", [i for i in _ket_spell_ids(date.fromisoformat(day)) if i in learned])]
    old_ids = [i for i, s in sorted(learned.items(), key=lambda kv: kv[1].get("first", ""))
               if s.get("first", day) < day and i not in ds["done"]]
    seen = set((ds["log"].get(day) or {}).get("ids", []))   # 今天已经默写对过的不重复考

    def take(why: str, ids: list, k: int) -> list:
        out = []
        for i in ids:
            if len(out) >= k or i in seen or i not in words or i not in learned:
                continue
            if not _dict_audio_file(i):
                continue
            seen.add(i)
            out.append({"id": i, "word": words[i]["word"], "why": why})
        return out

    # 旧的错词最多占 3 个位置，其余位置优先给今天在单词记忆里背过的词
    out = []
    for why, ids in groups:
        out += take(why, ids, n - min(len(prev_wrong), 3) - len(out))
    out += take("wrong", prev_wrong, n - len(out))
    out += take("old", old_ids, n - len(out))
    return out, None


@app.get("/api/ket/dict/queue")
def dict_queue(n: int = 10):
    q, hint = _dict_queue(min(max(n, 1), 20))
    day = date.today().isoformat()
    with _FILE_LOCK:
        plan = _ket_state()["log"].get(day) or {}
    if not q and not hint:
        hint = ("今天的词都默写过了，没有待消灭的错词 👍" if plan.get("answered")
                else "先去「单词记忆」背今天的单词，背完再来默写")
    return {"items": [{"id": it["id"], "why": it["why"], "cat": "",
                       "audio_ready": True} for it in q],
            "hint": hint, "vocab_done": bool(plan.get("done"))}


@app.get("/api/ket/dict/audio/{word_id}")
def dict_audio(word_id: str):
    if not re.fullmatch(r"ket-\d{4}", word_id):
        raise HTTPException(400, "bad id")
    f = _dict_audio_file(word_id)
    if not f:
        log_event("dict_audio_missing", "english", word_id, "")
        raise HTTPException(404, "audio not ready")
    return FileResponse(f, media_type="audio/wav" if f.suffix == ".wav" else "audio/mpeg",
                        headers=AUDIO_CACHE)


class DictSubmit(BaseModel):
    answers: dict                       # {word_id: 拼写}


@app.post("/api/ket/dict/submit")
def dict_submit(body: DictSubmit):
    words = _ket_words()
    day = date.today().isoformat()
    results, right = [], 0
    with _FILE_LOCK:
        st = _dict_state()
        for wid, ans in body.answers.items():
            src = words.get(wid)
            if not src:
                continue
            correct = _dict_answer(src["word"])
            ok = _norm_spelling(ans) == _norm_spelling(correct)
            right += ok
            if ok:
                st["done"][wid] = day
                if wid in st["wrong"]:
                    st["wrong"][wid]["streak"] += 1
                    if st["wrong"][wid]["streak"] >= 2:      # 隔天连对 2 次消灭
                        del st["wrong"][wid]
            else:
                w = st["wrong"].setdefault(wid, {"streak": 0, "last": day})
                w["streak"], w["last"] = 0, day
            results.append({"id": wid, "correct": correct, "user": (ans or "").strip(),
                            "mastered": ok, "ipa": src.get("ipa", ""), "zh": src.get("zh", ""),
                            "example": src.get("example", ""), "cat": ""})
        total = len(results)
        if not total:
            raise HTTPException(400, "empty answers")
        lg = st["log"].setdefault(day, {"score": 0, "total": 0, "ids": []})
        lg["score"], lg["total"] = lg.get("score", 0) + right, lg.get("total", 0) + total
        lg["ids"] = sorted(set(lg.get("ids", [])) | {r["id"] for r in results if r["mastered"]})
        _dict_save(st)
    acc = 100 * right / total
    done_task, dict_loot, dict_ext = False, None, None
    if acc >= 80 and total >= min(5, len(body.answers)):
        ev = _complete_task(["dict", "redict"], subject="english", acc=acc, note="听写特训战利品", base=15)
        if ev:
            done_task, dict_loot, dict_ext = True, ev.get("loot"), ev.get("extraction")
    log_event("dict", "english", "", {"right": right, "total": total})
    return {"right": right, "total": total, "results": results, "task_done": done_task,
            "loot": dict_loot, "extraction": dict_ext,
            "to_review": sum(1 for w in st["wrong"].values() if w["streak"] < 2)}


@app.get("/api/ket/dict/stats")
def dict_stats():
    st = _dict_state()
    day = date.today().isoformat()
    streak_d, d = 0, date.today()
    for i in range(365):
        k = (d - timedelta(days=i)).isoformat()
        if k in st["log"]:
            streak_d += 1
        elif i == 0:
            continue
        else:
            break
    return {"total_p0": len(_ket_words()), "mastered": len(st["done"]),
            "to_review": sum(1 for w in st["wrong"].values() if w["streak"] < 2),
            "streak_days": streak_d, "today": st["log"].get(day)}


# ---------------------------------------------------------------- dashboard
@app.get("/api/dashboard")
def dashboard():
    day = date.today().isoformat()
    generate_daily(day)
    _listen_check_day(day)
    _af_check_exit(day)
    out: dict = {"day": day, "subjects": SUBJECT_LABEL, "af": af_state()}
    with closing(db()) as c:
        t = c.execute("SELECT COUNT(*) total, COALESCE(SUM(done),0) done, "
                      "COALESCE(SUM(CASE WHEN done=1 THEN minutes ELSE 0 END),0) mins "
                      "FROM tasks WHERE day=?", (day,)).fetchone()
        out["today"] = {"total": t["total"], "done": t["done"], "minutes": t["mins"],
                        "pct": round(100 * t["done"] / t["total"]) if t["total"] else 0}
        week = c.execute(
            "SELECT COALESCE(SUM(minutes),0) m FROM tasks WHERE done=1 AND day>=?",
            ((date.today() - timedelta(days=6)).isoformat(),)).fetchone()
        out["week_minutes"] = week["m"]
        out["wrong_open"] = c.execute(
            f"SELECT COUNT(*) n FROM wrongbook WHERE {SRS_OPEN}").fetchone()["n"]
        out["wrong_due"] = c.execute(
            f"SELECT COUNT(*) n FROM wrongbook WHERE {SRS_DUE}",
            (date.today().isoformat(),)).fetchone()["n"]
        out["prog_verified"] = c.execute(
            "SELECT COUNT(*) n FROM prog_state WHERE verified=1").fetchone()["n"]
        out["ccl_learned"] = c.execute(
            "SELECT COUNT(*) n FROM ccl_lesson WHERE status='learned'").fetchone()["n"]
        try:  # 图谱总关数（/kgdata 挂了 ccl 数据目录）
            tp = json.loads((KGDATA_DIR / "topics.json").read_text(encoding="utf-8"))
            out["ccl_total"] = sum(1 for t in tp if t.get("id", "").startswith("ccl"))
        except Exception:
            out["ccl_total"] = 0
        rows = c.execute(
            "SELECT subject, AVG(score) avg_s, COUNT(*) n FROM mastery GROUP BY subject").fetchall()
        out["mastery"] = {r["subject"]: {"avg": round(r["avg_s"] * 100), "n": r["n"]} for r in rows}
        # 最近一次各学科正确率（趋势小箭头）
        evs = c.execute("SELECT subject, detail, day FROM events WHERE kind='quiz' "
                        "ORDER BY id DESC LIMIT 12").fetchall()
        last: dict = {}
        for e in evs:
            if e["subject"] not in last and e["detail"]:
                last[e["subject"]] = json.loads(e["detail"]).get("acc")
        out["last_acc"] = last
    out["streak"] = current_streak()
    wk = review_week_of(date.today())
    out["review_week"] = wk
    out["review_math"] = REVIEW_WEEKS["math"][wk - 1]["label"]
    out["review_chinese"] = REVIEW_WEEKS["chinese"][wk - 1]["label"]
    try:  # 今日 KET 新词数（按周计划；菜单动态显示）
        out["ket_unit_size"] = len(_ket_day_word_ids(date.today())) or _ket_unit_size()
        kc = _ket_day_ctx(date.today())
        out["ket_week"] = kc.get("week")
        out["ket_context"] = (kc.get("week_info") or {}).get("context", "")
    except Exception:
        out["ket_unit_size"] = 15
    try:
        meta = _ket_load()
        st = _ket_state()
        out["ket"] = {"learned_units": 0, "total_units": 0,
                      "words_learned": len(st["words"]),
                      "total_words": meta["total_words"]}
    except HTTPException:
        out["ket"] = None
    try:
        ls = _listen_log()
        done_ls = sum(1 for r in ls.values() if r.get("best", 0) >= 60)
        out["listening"] = {"done": done_ls, "total": len(_listen_items())}
    except Exception:
        out["listening"] = None
    out["deeptutor_url"] = DEEP_URL
    return out


# ---------------------------------------------------------------- animate（动画讲题）
CATALOG_PATH = Path(os.environ.get("MODEL_CATALOG", "/secrets/model_catalog.json"))
ANIM_DIR = DATA_DIR / "animations"
ANIM_DIR.mkdir(parents=True, exist_ok=True)


def _llm_config():
    try:
        cat = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
        svc = cat["services"]["llm"]
        prof = next(p for p in svc["profiles"]
                    if p["id"] == svc.get("active_profile_id") or p is svc["profiles"][0])
        model_id = svc.get("active_model_id") or (prof["models"][0]["id"] if prof.get("models") else "")
        model = next((m["model"] for m in prof.get("models", []) if m["id"] == model_id),
                     prof["models"][0]["model"] if prof.get("models") else "")
        return prof["base_url"].rstrip("/"), prof["api_key"], model
    except Exception as e:
        raise HTTPException(500, f"LLM 配置不可用: {e}")


ANIM_PROMPT = """你是小学数学动画课件的分镜编剧。给四年级孩子讲解下面这道题，输出严格 JSON（不要 markdown 代码块、不要解释文字）。

题目：{question}
正确答案：{answer}
{context}
JSON 结构：
{
 "title": "≤12字的课题名",
 "steps": [
   {"kind":"read","text":"读题：用一句话复述题目在问什么"},
   {"kind":"model","text":"建模：把题目里的数量关系说出来","bars":[{"label":"小明","value":12,"unit":"颗","color":"blue"},{"label":"小红","value":8,"unit":"颗","color":"coral"}]},
   {"kind":"solve","text":"列式计算：先算什么再算什么","formula":"12 - 4 = 8"},
   {"kind":"answer","text":"答：…（完整一句话回答）","formula":"12 + 8 = 20（颗）"}
 ]
}
规则：steps 共 3-5 步，第一步必须是 read；只有涉及可比较的数量时才给 bars（最多 4 个 bar，value 为纯数字，unit 是量词，color 从 blue/coral/green/amber/purple 选）；solve 步必须给 formula；语言口语化、每步 text ≤40 字；输出的 JSON 必须能被 json.loads 解析。"""


def _render_prompt(question: str, answer: str, context: str) -> str:
    return (ANIM_PROMPT.replace("{question}", question)
            .replace("{answer}", answer or "（未提供，请自行推算）")
            .replace("{context}", context))


def _llm_chat(prompt: str, max_tokens: int = 1200) -> str:
    base, key, model = _llm_config()
    body = {"model": model, "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.4, "max_tokens": max_tokens}
    req = urllib.request.Request(base + "/chat/completions", json.dumps(body).encode(),
        {"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    d = json.load(urllib.request.urlopen(req, timeout=120))
    return d["choices"][0]["message"]["content"]


def _extract_json(text: str) -> dict:
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    i, j = text.find("{"), text.rfind("}")
    return json.loads(text[i:j + 1])


@app.get("/api/animate/{topic_id}")
def animate(topic_id: str, subject: str = "math", question: str = "", answer: str = ""):
    """按知识点生成动画讲解分镜，缓存 data/animations/。"""
    if subject not in ("math", "chinese", "programming"):
        raise HTTPException(400, "动画讲题目前支持 数学/语文/编程")
    cache = ANIM_DIR / f"{subject}_{topic_id}.json"
    if cache.exists() and not question:
        return json.loads(cache.read_text(encoding="utf-8"))
    base, kg_subject, grade = route(subject)
    ctx = ""
    try:
        t = kg_get(base, f"/api/topics/{topic_id}")["topic"]
        question = question or t.get("diagnostic_question", {}).get("question", "")
        answer = answer or t.get("diagnostic_question", {}).get("answer", "")
        ctx = (f"知识点：{t['name']}\n知识点说明：{t.get('description','')}\n"
               f"掌握标准：{'；'.join(t.get('mastery_criteria', [])[:3])}")
    except HTTPException:
        raise
    except Exception:
        pass
    if not question:
        raise HTTPException(404, "这道题没有题干，无法生成讲解")
    prompt = _render_prompt(question, answer, ctx)
    try:
        plan = _extract_json(_llm_chat(prompt))
    except Exception as e:
        raise HTTPException(502, f"生成失败：{e}")
    steps = plan.get("steps") or []
    if not steps or steps[0].get("kind") != "read":
        raise HTTPException(502, "生成结果格式不对，请重试")
    plan.update({"topic_id": topic_id, "subject": subject, "question": question,
                 "answer": answer, "generated_at": datetime.now().isoformat(timespec="seconds")})
    _write_json(cache, plan, indent=1)
    log_event("animate", subject, topic_id, {"steps": len(steps)})
    return plan


@app.post("/api/animate/ask")
def animate_ask(body: dict):
    """家长/孩子直接贴一道题生成讲解（不依赖图谱）。"""
    question = str(body.get("question", "")).strip()
    if len(question) < 5:
        raise HTTPException(400, "请把题目完整输入")
    subject = body.get("subject", "math")
    prompt = _render_prompt(question, str(body.get("answer", "")),
                            "（这是家长/孩子手输的题目）")
    try:
        plan = _extract_json(_llm_chat(prompt))
    except Exception as e:
        raise HTTPException(502, f"生成失败：{e}")
    plan.update({"topic_id": "custom", "subject": subject, "question": question,
                 "generated_at": datetime.now().isoformat(timespec="seconds")})
    return plan


# ---------------------------------------------------------------- parent stats
@app.get("/api/stats/summary")
def stats_summary(days: int = 7, x_parent_pin: str | None = Header(default=None)):
    _require_parent(x_parent_pin)
    day0 = (date.today() - timedelta(days=days - 1)).isoformat()
    out = {"days": [], "week_minutes": 0}
    with closing(db()) as c:
        for i in range(days):
            d = (date.today() - timedelta(days=days - 1 - i)).isoformat()
            t = c.execute("SELECT COUNT(*) total, COALESCE(SUM(done),0) done, "
                          "COALESCE(SUM(CASE WHEN done=1 THEN minutes ELSE 0 END),0) mins "
                          "FROM tasks WHERE day=?", (d,)).fetchone()
            evs = c.execute(
                "SELECT detail FROM events WHERE day=? AND kind='quiz'", (d,)).fetchall()
            acc = [json.loads(e["detail"]).get("acc") for e in evs if e["detail"]]
            out["days"].append({"day": d, "total": t["total"], "done": t["done"],
                                "minutes": t["mins"], "avg_accuracy":
                                round(sum(acc) / len(acc), 1) if acc else None})
            out["week_minutes"] += t["mins"]
        out["wrong_open"] = c.execute(
            f"SELECT COUNT(*) n FROM wrongbook WHERE {SRS_OPEN}").fetchone()["n"]
        out["wrong_due"] = c.execute(
            f"SELECT COUNT(*) n FROM wrongbook WHERE {SRS_DUE}",
            (date.today().isoformat(),)).fetchone()["n"]
        # ---- 学习口径统计（编程处于知识学习期，非考试验收期） ----
        out["prog_verified"] = c.execute(
            "SELECT COUNT(*) n FROM prog_state WHERE verified=1").fetchone()["n"]
        out["ccl_learned"] = c.execute(
            "SELECT COUNT(*) n FROM ccl_lesson WHERE status='learned'").fetchone()["n"]
        out["ccl_practiced"] = c.execute(
            "SELECT COUNT(*) n FROM ccl_lesson WHERE status='practiced'").fetchone()["n"]
        try:  # 图谱总关数（/kgdata 挂了 ccl 数据目录）
            tp = json.loads((KGDATA_DIR / "topics.json").read_text(encoding="utf-8"))
            out["ccl_total"] = sum(1 for t in tp if t.get("id", "").startswith("ccl"))
        except Exception:
            out["ccl_total"] = 0
        # KET：每日词卡 / P0 听写 / 听力舱（进度文件独立，缺文件按 0 计）
        try:
            km, ks = _ket_load(), _ket_state()
            out["ket"] = {"words": len(ks["words"]),
                          "total_words": km["total_words"]}
        except Exception:
            pass
        try:
            ds = _dict_state()
            out["dict"] = {"done": len(ds["done"]),
                           "to_review": sum(1 for w in ds["wrong"].values() if w["streak"] < 2),
                           "total": len(_ket_words())}
        except Exception:
            pass
        try:
            items = _listen_items()
            log = _listen_log()
            out["listen"] = {"done": sum(1 for it in items
                                         if log.get(it["id"], {}).get("attempts")),
                             "total": len(items)}
        except Exception:
            pass
        # 本周按学科学习分钟（tasks 按 subject 聚合）
        subj = c.execute(
            "SELECT subject, COALESCE(SUM(minutes),0) m FROM tasks "
            "WHERE done=1 AND day>=? AND subject<>'' GROUP BY subject",
            (day0,)).fetchall()
        out["subject_minutes"] = {r["subject"]: r["m"] for r in subj}
        # 近 7 天学习足迹：闯关/听写/词卡/听力/作品上传
        def _kinds(kinds):
            rows = c.execute(
                "SELECT day FROM events WHERE day>=? AND kind IN ({}) "
                .format(",".join("?" * len(kinds))), (day0, *kinds)).fetchall()
            return len(rows)
        out["ccl_lessons_week"] = _kinds(("ccl_lesson",))
        out["dict_sessions_week"] = _kinds(("dict",))
        out["ket_words_week"] = _kinds(("ket_words",))
        out["listen_sessions_week"] = _kinds(("listening",))
        out["prog_uploads_week"] = _kinds(("prog_upload", "prog_verify"))
        out["streak"] = current_streak()
        weak = c.execute(
            "SELECT topic_id, name, score, updated_at FROM mastery WHERE score<0.8 "
            "ORDER BY updated_at DESC LIMIT 10").fetchall()
        out["weak_topics"] = [dict(r) for r in weak]
    wk = review_week_of(date.today())
    out["review_week"] = wk
    out["review_math"] = REVIEW_WEEKS["math"][wk - 1]["label"]
    out["review_chinese"] = REVIEW_WEEKS["chinese"][wk - 1]["label"]
    return out


# ---------------------------------------------------------------- static frontend
STATIC = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")
