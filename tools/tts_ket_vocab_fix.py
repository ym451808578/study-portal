#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""KET 背词【单词发音】修复：重新合成异常的 <id>-w.mp3。

背景：mimo-v2.5-tts 合成单个英文词有两类毛病：
  A. 开头被截：音频从第 0 毫秒就是发声，第一个音没读出来（如 car→ar、brush→rush）；
  B. 结尾拖长：读完后又多读/重复一串（正常单词 ≤1.8s，异常 2~10s）。
本脚本按"起始静音 + 时长"双校验重合成：
  1) 扫描全部单词音频：起始发声 < 0.04s 或 时长 > 上限(词数) 的视为异常；
  2) 逐个重新合成，每合成一次就量一次，合格（起始静音 ≥ 0.05s 且时长在上限内）才覆盖
     （最多 8 次，轮换提示词）；
  3) 原文件先备份到 study-portal-backups/vocab-audio-<日期>/。
用法：python3 tts_ket_vocab_fix.py [--dry-run] [--ids ket-0001,ket-0002]
"""
import json, socket, subprocess, sys, time, urllib.request, urllib.error, base64, shutil, datetime, wave, array, glob, re
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

socket.setdefaulttimeout(90)
D = Path('/Users/ym/apps/study-portal/data')
OUT = D / 'listening' / 'vocab'
BK = Path('/Users/ym/apps/study-portal-backups')
BAK_DIR = BK
TMP = Path('/tmp/ket_audio_tmp')
TMP = Path('/tmp/ket_audio_tmp')
CFG = Path('/Users/ym/apps/deeptutor/data/user/settings/model_catalog.json')
prof = json.loads(CFG.read_text())['services']['llm']['profiles'][0]
BASE, KEY = prof['base_url'].rstrip('/'), prof['api_key']
STYLES = ["Say this English word once, clearly, at a natural pace, like a friendly English teacher. No other words.",
          "Read only the word below aloud exactly once. Do not repeat it, spell it, or add any other words.",
          "Pronounce the English word below one time, slowly and clearly, then stop. Say nothing else.",
          "Say this English word once, clearly. Start with a crisp first sound, like a teacher modelling the word "
          "for pupils to repeat. No other words."]


def speak_of(word: str) -> str:
    """与门户一致的词头清洗：取第一个规范词形（a/an→a，blond(e)→blond）。
    缩略词（CD/DVD/ID）拆成单个字母再合成，否则 TTS 会按罗马数字读成 four hundred。"""
    t = word.split('/')[0].split('(')[0].split(',')[0].strip()
    return re.sub(r'\b([A-Z]{2,})\b', lambda m: ' '.join(m.group(1)), t)


def dur(path: Path) -> float:
    r = subprocess.run(['afinfo', str(path)], capture_output=True, text=True).stdout
    for line in r.splitlines():
        if 'estimated duration' in line:
            return float(line.split(':')[1].strip().split(' ')[0])
    return -1.0


def lead(path: Path) -> float:
    """开头到开始发声（超过峰值 8%）的时间，秒。"""
    TMP.mkdir(parents=True, exist_ok=True)
    wav = TMP / (path.stem + '.chk.wav')
    if not wav.exists() or wav.stat().st_mtime < path.stat().st_mtime:
        subprocess.run(['afconvert', '-f', 'WAVE', '-d', 'LEI16', '-c', '1', str(path), str(wav)], check=True, capture_output=True)
    with wave.open(str(wav)) as w:
        r, a = w.getframerate(), array.array('h', w.readframes(w.getnframes()))
    win = int(r * 0.01)
    env = [max(abs(x) for x in a[i:i + win]) for i in range(0, len(a), win)]
    mx = max(env) or 1
    return next((i for i, e in enumerate(env) if e > mx * 0.08), len(env)) * 0.01


HOMOPHONES = ["sea see c", "bee be b", "you u", "are r", "why y", "eye i", "tea t", "oh owe o", "queue q", "pea p",
              "read red", "way weigh", "week weak", "meet meat", "mail male", "son sun", "wear where", "write right",
              "no know", "by buy bye", "for four", "hour our", "their there", "piece peace", "too two to", "one won",
              "flour flower", "whether weather", "missed mist", "plain plane", "would wood", "whole hole", "new knew",
              "blue blew", "sail sale", "pair pear", "rain rein", "tail tale", "wait weight", "white wight"]


def _norm(s: str) -> str:
    return re.sub(r'[^a-z]', '', (s or '').lower())


def content_ok(path: Path, text: str) -> bool:
    """听音模型复听：只读了一遍这个词且读对（同音词也算对）。"""
    import judge_ket_vocab as J
    out = TMP / (path.stem + '.c.wav')
    subprocess.run(['afconvert', '-f', 'WAVE', '-d', 'LEI16@16000', '-c', '1', str(path), str(out)], check=True, capture_output=True)
    v = J.verdict(out.read_bytes(), text)
    out.unlink(missing_ok=True)
    heard, want = _norm(v['heard']), _norm(text)
    same = heard == want or any(want in g.split() and heard in g.split() for g in HOMOPHONES)
    return v['verdict'] == 'ok' or (same and v['verdict'] in ('repeat', 'extra', 'unclear'))


def limit(text: str) -> float:
    """合格时长上限：单词 1.9s，每多一个词放宽 0.2s。"""
    long = 0.9 if len(re.sub(r'[^A-Za-z]', '', text)) >= 13 else 0.0     # 长单词（如 congratulations）本身就要读 2s 多
    return 2.0 + 0.25 * (len(text.split()) - 1) + long + (0.8 if len(re.findall(r'\b[A-Z]\b', text)) >= 2 else 0)


def tts(text: str, style: str) -> bytes:
    body = {'model': 'mimo-v2.5-tts', 'audio': {'voice': 'Chloe', 'format': 'mp3'},
            'messages': [{'role': 'user', 'content': style}, {'role': 'assistant', 'content': text}]}
    req = urllib.request.Request(BASE + '/chat/completions', json.dumps(body).encode(),
                                 {'Content-Type': 'application/json', 'Authorization': f'Bearer {KEY}'})
    d = json.load(urllib.request.urlopen(req, timeout=60))
    return base64.b64decode(d['choices'][0]['message']['audio']['data'])


def fix(wid: str, word: str, dry: bool, content: bool = False) -> tuple:
    text, path = speak_of(word), OUT / f'{wid}-w.mp3'
    old, head = dur(path), lead(path)
    shape_ok = old <= limit(text) and head >= 0.04
    if shape_ok and not content:
        return wid, 'ok', old
    if dry:
        return wid, 'need', old
    if shape_ok and content and content_ok(path, text):      # 现有音频听感没问题就不动它
        return wid, 'ok', old
    BAK_DIR.mkdir(parents=True, exist_ok=True)
    if not (BAK_DIR / path.name).exists():
        shutil.copy2(path, BAK_DIR / path.name)
    tmp = path.with_suffix('.tmp')
    for a in range(12):
        try:
            data = tts(text, STYLES[a % len(STYLES)])
            if len(data) < 1000:
                raise ValueError('short audio')
            tmp.write_bytes(data)
            d = dur(tmp)
            if 0.4 <= d <= limit(text) and lead(tmp) >= 0.05 and (not content or content_ok(tmp, text)):
                tmp.replace(path)
                return wid, 'fixed', d
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(8 + a * 4)
        except Exception:
            time.sleep(2 + a * 2)
        time.sleep(0.5)
    tmp.unlink(missing_ok=True)
    return wid, 'FAIL', dur(path)


def main():
    dry, only = '--dry-run' in sys.argv, set()
    content_all = '--content' in sys.argv
    if '--ids' in sys.argv:
        only = set(sys.argv[sys.argv.index('--ids') + 1].split(','))
    wl = json.loads((D / 'ket_wordlist.json').read_text())
    words = {w['id']: w['word'] for u in wl['units'] for w in u['words']}
    global BAK_DIR
    BAK_DIR = BK / f"vocab-audio-{datetime.date.today().isoformat()}"
    BAK_DIR.mkdir(parents=True, exist_ok=True)
    targets = [(i, w) for i, w in words.items() if (not only or i in only) and (OUT / f'{i}-w.mp3').exists()]
    print(f'扫描 {len(targets)} 个单词音频', flush=True)
    stat, rows = {}, []
    with ThreadPoolExecutor(4) as pool:
        futs = [pool.submit(fix, i, w, dry, content_all or bool(only)) for i, w in targets]
        for n, f in enumerate(as_completed(futs), 1):
            wid, st, d = f.result()
            stat[st] = stat.get(st, 0) + 1
            if st != 'ok':
                rows.append((wid, words[wid], st, round(d, 2)))
            if n % 200 == 0:
                print(f'  {n}/{len(targets)} {stat}', flush=True)
    (BAK_DIR / '_report.json').write_text(json.dumps(sorted(rows), ensure_ascii=False, indent=0))
    print('完成：', stat)
    for r in sorted(rows):
        if r[2] != 'fixed':
            print(' ', r)


if __name__ == '__main__':
    main()
