#!/usr/bin/env python3
"""KET 听力音频校验：逐句听音核对。

tts_ket_listening.py 合成时把每一句的音频存在 LINE_DIR（index.jsonl 记录台词）。
本脚本用听音模型把每一句转写成文字，和原台词比对：
  · 每个实词都读到了（专名、拼写字母放宽）
  · 没有多读别的内容（转写结果明显长于原句）
没通过的句子可重新合成：删掉 LINE_DIR 里对应的 <key>.wav，再跑 tts_ket_listening.py <item_id>。

用法：python3 judge_ket_listening.py out.json [--speed normal,slow] [--workers 6]
输出：{key: {"text", "heard", "ok"}}；过程中打印未通过的句子。
"""
import base64, difflib, json, re, subprocess, sys, time, urllib.error, urllib.request, wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

CFG = json.loads(Path('/Users/ym/apps/deeptutor/data/user/settings/model_catalog.json').read_text())['services']['llm']['profiles'][0]
BASE, KEY, MODEL = CFG['base_url'].rstrip('/'), CFG['api_key'], 'mimo-v2.6-flash'
LINE_DIR = Path('/Users/ym/apps/study-portal-cache/listen_lines')
TMP = Path('/tmp/ket_audio_tmp')
Q = ('Transcribe exactly what is spoken in this short English audio. Write the words as spoken. '
     'If letters are spelled out, write them separated by commas, like D, A, V, I, D. Nothing else.')
STOP = set('''a an the and or but so of to in on at for from with by is are am was were be been do does did have has had
i you he she it we they me him her us them my your his our their this that these those
it's i'm i'll i'd you're he's she's we're that's there's what's let's don't didn't can't won't not no oh ok yes please
hmm er um ah o'clock'''.split())
_ONES = 'zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen ' \
        'seventeen eighteen nineteen'.split()
_TENS = {2: 'twenty', 3: 'thirty', 4: 'forty', 5: 'fifty', 6: 'sixty', 7: 'seventy', 8: 'eighty', 9: 'ninety'}
ORD = {'1st': 'first', '2nd': 'second', '3rd': 'third'}


def num_words(m) -> str:
    """把阿拉伯数字写成英文单词，fourteen 与 14 视为相同。"""
    t = m.group(0)
    if t in ORD:
        return ORD[t]
    if t[-2:] in ('th', 'st', 'nd', 'rd') and t[:-2].isdigit():   # 15th → fifteen th
        return num_words(re.match(r'\d+', t[:-2])) + 'th'
    if not t.isdigit():
        return t
    n = int(t)
    if n < 20:
        return _ONES[n]
    if n < 100 and n % 10 == 0:
        return _TENS[n // 10]
    if n < 100:
        return f'{_TENS[n // 10]} {_ONES[n % 10]}'
    if n < 1000000:                  # 60000 → sixty thousand；5000 → five thousand
        high, low = divmod(n, 1000)
        return (num_words(re.match(r'\d+', str(high))) + ' thousand' +
                (' ' + num_words(re.match(r'\d+', str(low))) if low else '')).strip()
    return t


SPELL = {'okay': 'ok', 'mom': 'mum', 'colour': 'color', 'favourite': 'favorite', 'centre': 'center',
          'metre': 'meter', 'travelled': 'traveled', 'travelling': 'traveling'}


def norm(s: str) -> str:
    s = (s or '').lower().replace('—', ' ').replace('’', "'").replace('é', 'e')
    s = re.sub(r'\d{1,3}(,\d{3})+', lambda m: m.group(0).replace(',', ''), s)   # 60,000 → 60000
    s = re.sub(r'\b\d+(st|nd|rd|th)?\b', num_words, s)
    # 缩写与展开写法视为相同（What's = What is）
    s = re.sub(r"\b(what|who|where|when|why|how|that|there)'?s\b", r'\1 is', s)
    s = re.sub(r"\b(what|who|where|when|why|how|that|there)re\b", r'\1 are', s)
    # 英式/美式拼写、OK 的两种写法视为相同（转写模型常写成美式）
    s = re.sub(r'[a-z]+', lambda m: SPELL.get(m.group(0), m.group(0)), s)
    return re.sub(r'\s+', ' ', re.sub(r"[^a-z' ]", ' ', s)).strip()


def content_words(line: str) -> list:
    return [w for w in norm(line).replace("'", '').split() if w not in STOP]


def transcribe(path: Path) -> str:
    out = TMP / (path.stem + '.j.wav')
    if not out.exists() or out.stat().st_mtime < path.stat().st_mtime:
        subprocess.run(['afconvert', '-f', 'WAVE', '-d', 'LEI16@16000', '-c', '1', str(path), str(out)],
                      check=True, capture_output=True)
    body = {'model': MODEL, 'messages': [{'role': 'user', 'content': [
        {'type': 'text', 'text': Q},
        {'type': 'input_audio', 'input_audio': {'data': 'data:audio/wav;base64,' + base64.b64encode(out.read_bytes()).decode()}}]}]}
    for a in range(7):
        try:
            req = urllib.request.Request(BASE + '/chat/completions', json.dumps(body).encode(),
                                         {'Content-Type': 'application/json', 'Authorization': f'Bearer {KEY}'})
            return json.load(urllib.request.urlopen(req, timeout=120))['choices'][0]['message']['content']
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(10 + a * 10)
            else:
                return f'ERR {e.code}'
        except Exception:
            time.sleep(2 + a * 2)
    return 'ERR'


def compare(line: str, heard: str) -> dict:
    a, b = norm(line).replace("'", ''), norm(heard).replace("'", '')
    tight = lambda x: re.sub(r' ', '', x)
    missing = [w for w in content_words(line) if w not in b.split() and tight(w) not in tight(b)]
    extra = [w for w in content_words(heard) if w not in a.split() and tight(w) not in tight(a)]
    ratio = difflib.SequenceMatcher(None, tight(a), tight(b)).ratio()
    ok = not missing and not extra          # 实词不能少读，也不能多读
    return {'missing': missing, 'extra': extra, 'ratio': round(ratio, 2), 'ok': ok}


def judge(rec: dict) -> dict:
    path = LINE_DIR / (rec['key'] + '.wav')
    if not path.exists():            # 缓存句已被删除：按未通过处理，交给修复脚本重新合成
        return {'ok': False, 'text': rec['text'], 'voice': rec['voice'], 'speed': rec['speed'],
                'heard': 'MISSING', 'missing': [], 'extra': [], 'ratio': 0, 'secs': 0, 'file': rec['key']}
    with wave.open(str(path)) as w:
        secs = round(w.getnframes() / w.getframerate(), 2)
    heard = transcribe(path)
    r = compare(rec['text'], heard)
    if secs < 0.25:
        r['ok'] = False
    r.update(text=rec['text'], voice=rec['voice'], speed=rec['speed'], heard=heard[:200], secs=secs,
             file=rec['key'])
    return r


def main():
    args = sys.argv[1:]
    outp = Path(args[0]) if args and not args[0].startswith('--') else Path('/tmp/ket_listen_lines.json')
    speeds = set((args[args.index('--speed') + 1] if '--speed' in args else 'normal,slow').split(','))
    workers = int(args[args.index('--workers') + 1]) if '--workers' in args else 6
    recs = {}
    for l in open(LINE_DIR / 'index.jsonl', encoding='utf-8'):
        d = json.loads(l)
        if d['speed'] in speeds:
            recs[d['key']] = d
    res = json.loads(outp.read_text()) if outp.exists() else {}
    todo = [d for k, d in recs.items() if not (res.get(k) or {}).get('ok')]
    print(f'共 {len(recs)} 句，待审 {len(todo)} 句', flush=True)
    with ThreadPoolExecutor(workers) as ex:
        for i, r in enumerate(ex.map(judge, todo), 1):
            res[r['file']] = r
            if not r['ok']:
                print(f"BAD [{r['speed']}] {r['text']!r} => {r['heard']!r} 缺:{r['missing']} 多:{r['extra']} "
                      f"r={r['ratio']}", flush=True)
            if i % 25 == 0:
                outp.write_text(json.dumps(res, ensure_ascii=False, indent=1))
                print(f'  …{i}/{len(todo)}', flush=True)
    outp.write_text(json.dumps(res, ensure_ascii=False, indent=1))
    bad = [r for r in res.values() if r['speed'] in speeds and not r['ok']]
    print(f'DONE {len(res)} 句，未通过 {len(bad)} 句')


if __name__ == '__main__':
    main()
