#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""KET 多音词发音修正：词表里有 20 个"同一个拼写、读音不同"的词（如 record 名词 REC-ord / 动词 re-CORD），
合成时不带语境容易读成另一种读音。本脚本按词表给定的词性，带读音提示重新合成 <id>-w.mp3，
再用听音模型核对读音是否符合该词性，通过才覆盖。用法：python3 fix_ket_heteronyms.py [--dry-run]
"""
import json, sys, base64, subprocess, time, urllib.request, urllib.error, shutil, datetime
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import tts_ket_vocab_fix as F
import judge_ket_vocab as J

HET = {  # id: (词, 词性说明, 读音提示, 供听音模型二选一的另一种读音)
    'ket-0016': ('address', 'noun meaning the place where you live', 'uh-DRESS, stress on the second syllable', 'A-dress'),
    'ket-0405': ('desert', 'noun meaning a dry sandy place', 'DEZ-ert, stress on the FIRST syllable', 'dih-ZERT'),
    'ket-0428': ('discount', 'noun', 'DIS-count, stress on the FIRST syllable', 'dis-COUNT'),
    'ket-0492': ('entrance', 'noun meaning a door or way in', 'EN-trance, stress on the FIRST syllable', 'en-TRANCE'),
    'ket-0515': ('excuse', 'verb, as in "excuse me"', 'ex-KYOOZ, stress on the second syllable, ending with a Z sound', 'ex-KYOOS'),
    'ket-0876': ('live', 'verb, as in "I live in Beijing"', 'LIV, with a short i, like "give"', 'LYVE, as in "live music"'),
    'ket-0949': ('minute', 'noun meaning 60 seconds', 'MIN-it, stress on the FIRST syllable', 'my-NOOT'),
    'ket-1115': ('perfect', 'adjective', 'PER-fect, stress on the FIRST syllable', 'per-FECT'),
    'ket-1118': ('perfume', 'noun', 'PER-fume, stress on the FIRST syllable', 'per-FUME'),
    'ket-1181': ('present', 'noun meaning a gift', 'PREZ-ent, stress on the FIRST syllable', 'prih-ZENT'),
    'ket-1191': ('project', 'noun', 'PROJ-ect, stress on the FIRST syllable', 'proh-JEKT'),
    'ket-1218': ('read', 'verb in the present tense, as in "I read books every day"', 'REED, rhyming with "need"', 'RED, the past tense'),
    'ket-1229': ('record', 'verb, as in "record a video"', 're-CORD, stress on the SECOND syllable', 'REC-ord'),
    'ket-1440': ('subject', 'noun meaning a school subject', 'SUB-ject, stress on the FIRST syllable', 'sub-JECT'),
    'ket-1571': ('transport', 'noun', 'TRAN-sport, stress on the FIRST syllable', 'tran-SPORT'),
    'ket-1602': ('upset', 'adjective meaning sad or worried', 'up-SET, stress on the SECOND syllable', 'UP-set'),
    'ket-1605': ('use', 'verb, as in "use a pen"', 'YOOZ, ending with a Z sound', 'YOOS'),
    'ket-1677': ('wind', 'noun meaning moving air, as in "The wind is strong"', 'WIND with a short i, rhyming with "pinned"', 'WYND, as in "wind the clock"'),
    'ket-0310': ('close', 'verb, as in "close the door"', 'with a Z sound at the end, klohz', 'klohs with an S sound'),
}
Q = ('The audio contains one spoken English word. The intended pronunciation is that of "{w}" used as {sense}. '
     'The other possible pronunciation of this spelling is "{other}". Which one is spoken, and is it spoken clearly and '
     'exactly once? Answer JSON only: {{"pronounced": "intended" | "other" | "unclear", "count": <n>, "verdict": "ok" | "wrong"}}')


def check(path: Path, wid: str) -> dict:
    word, sense, hint, other = HET[wid]
    out = F.TMP / (path.stem + '.h.wav')
    subprocess.run(['afconvert', '-f', 'WAVE', '-d', 'LEI16@16000', '-c', '1', str(path), str(out)], check=True, capture_output=True)
    body = {'model': J.MODEL, 'messages': [{'role': 'user', 'content': [
        {'type': 'text', 'text': Q.format(w=word, sense=sense, other=other)},
        {'type': 'input_audio', 'input_audio': {'data': 'data:audio/wav;base64,' + base64.b64encode(out.read_bytes()).decode()}}]}]}
    for a in range(6):
        try:
            req = urllib.request.Request(J.BASE + '/chat/completions', json.dumps(body).encode(),
                                         {'Content-Type': 'application/json', 'Authorization': f'Bearer {J.KEY}'})
            t = json.load(urllib.request.urlopen(req, timeout=120))['choices'][0]['message']['content']
            d = json.loads(t[t.find('{'): t.rfind('}') + 1])
            return {'pronounced': d.get('pronounced'), 'count': d.get('count'), 'verdict': d.get('verdict')}
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(10 + a * 10)
            else:
                return {'pronounced': f'ERR {e.code}', 'verdict': 'error'}
        except Exception:
            time.sleep(2 + a * 2)
    return {'pronounced': 'ERR', 'verdict': 'error'}


def main():
    dry = '--dry-run' in sys.argv
    F.BAK_DIR = F.BK / f"vocab-audio-{datetime.date.today().isoformat()}"
    good = lambda r: r['verdict'] == 'ok' and r['pronounced'] == 'intended' and r['count'] == 1
    for wid, (word, sense, hint, other) in HET.items():
        path = F.OUT / f'{wid}-w.mp3'
        cur = check(path, wid)
        if dry:
            print(wid, word, '现读法:', cur, flush=True)
            continue
        if good(cur):
            print(wid, word, '已正确', cur, flush=True)
            continue
        F.BAK_DIR.mkdir(parents=True, exist_ok=True)
        if not (F.BAK_DIR / path.name).exists():
            shutil.copy2(path, F.BAK_DIR / path.name)
        done = False
        for a in range(8):
            try:
                data = F.tts(word, f'Say this English word once, clearly. Here it is used as {sense}; pronounce it {hint}. No other words.')
                tmp = path.with_suffix('.tmp')
                tmp.write_bytes(data)
                d, head = F.dur(tmp), F.lead(tmp)
                if 0.4 <= d <= F.limit(word) and head >= 0.05:
                    r = check(tmp, wid)
                    if good(r):
                        tmp.replace(path)
                        print(wid, word, f'已修正 (原 {cur.get("pronounced")})', r, flush=True)
                        done = True
                        break
            except Exception as e:
                time.sleep(2 + a * 2)
            time.sleep(0.5)
        if not done:
            print(wid, word, '未通过，保留原音频', flush=True)


if __name__ == '__main__':
    main()
