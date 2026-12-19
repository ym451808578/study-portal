#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""KET 背词【单词发音】内容审核：用多模态模型听每个 <id>-w.mp3，判断是否"只把这个词读了一遍且读对了"。
输出 JSON：{id: {"heard": 听到的内容, "count": 朗读次数, "verdict": ok|repeat|extra|wrong|unclear}}
用法：python3 judge_ket_vocab.py [out.json] [--ids a,b]   （幂等，已审过的跳过）
"""
import json, sys, base64, subprocess, time, urllib.request, urllib.error
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

CFG = json.loads(Path('/Users/ym/apps/deeptutor/data/user/settings/model_catalog.json').read_text())['services']['llm']['profiles'][0]
BASE, KEY, MODEL = CFG['base_url'].rstrip('/'), CFG['api_key'], 'mimo-v2.6-flash'
V = Path('/Users/ym/apps/study-portal/data/listening/vocab')
TMP = Path('/tmp/ket_audio_tmp')
Q = ('You are an English pronunciation inspector. The audio clip should contain ONLY the English word or phrase '
     '"{w}" spoken exactly once, clearly and correctly. Listen carefully and answer with JSON only:\n'
     '{{"heard": "exactly what is spoken, in English spelling; include every extra word if any; '
     'if letters are spelled out write them like C-D", "count": <number of times the target is spoken>, '
     '"verdict": "ok" | "repeat" | "extra" | "wrong" | "unclear"}}\n'
     'verdict: ok = only the target, spoken once, pronounced correctly; repeat = spoken more than once; '
     'extra = extra unrelated words or sounds before/after; wrong = the main word is mispronounced or is a '
     'different word; unclear = truncated, noisy or not understandable.')


def wav(src: Path) -> bytes:
    TMP.mkdir(parents=True, exist_ok=True)
    out = TMP / (src.stem + '.j.wav')
    if not out.exists() or out.stat().st_mtime < src.stat().st_mtime:
        subprocess.run(['afconvert', '-f', 'WAVE', '-d', 'LEI16@16000', '-c', '1', str(src), str(out)], check=True, capture_output=True)
    return out.read_bytes()


def verdict(wav_bytes: bytes, word: str) -> dict:
    body = {'model': MODEL, 'messages': [{'role': 'user', 'content': [
        {'type': 'text', 'text': Q.format(w=word)},
        {'type': 'input_audio', 'input_audio': {'data': 'data:audio/wav;base64,' + base64.b64encode(wav_bytes).decode()}}]}]}
    for a in range(7):
        try:
            req = urllib.request.Request(BASE + '/chat/completions', json.dumps(body).encode(),
                                         {'Content-Type': 'application/json', 'Authorization': f'Bearer {KEY}'})
            t = json.load(urllib.request.urlopen(req, timeout=120))['choices'][0]['message']['content']
            m = t[t.find('{'): t.rfind('}') + 1]
            d = json.loads(m)
            return {'heard': str(d.get('heard', ''))[:120], 'count': d.get('count'), 'verdict': d.get('verdict', 'unclear')}
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(10 + a * 10)
            else:
                return {'heard': f'ERR {e.code}', 'count': 0, 'verdict': 'error'}
        except Exception:
            time.sleep(2 + a * 2)
    return {'heard': 'ERR', 'count': 0, 'verdict': 'error'}


def judge(wid: str, word: str) -> dict:
    return verdict(wav(V / f'{wid}-w.mp3'), word)


def main():
    outp = Path(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith('--') else Path('/tmp/ket_vocab_judge.json')
    only = set(sys.argv[sys.argv.index('--ids') + 1].split(',')) if '--ids' in sys.argv else None
    wl = json.loads(Path('/Users/ym/apps/study-portal/data/ket_wordlist.json').read_text())
    words = {w['id']: w['word'].split('/')[0].split('(')[0].split(',')[0].strip() for u in wl['units'] for w in u['words']}
    res = json.loads(outp.read_text()) if outp.exists() else {}
    todo = [(i, w) for i, w in words.items() if (V / f'{i}-w.mp3').exists() and (not only or i in only)
            and (i not in res or res[i].get('verdict') == 'error')]
    print(f'待审 {len(todo)}', flush=True)
    with ThreadPoolExecutor(3) as pool:
        futs = {pool.submit(judge, i, w): i for i, w in todo}
        for n, f in enumerate(as_completed(futs), 1):
            res[futs[f]] = f.result()
            if n % 50 == 0:
                outp.write_text(json.dumps(res, ensure_ascii=False, indent=0))
                print(f'  {n}/{len(todo)}', flush=True)
    outp.write_text(json.dumps(res, ensure_ascii=False, indent=0))
    import collections
    print('done', collections.Counter(v['verdict'] for v in res.values()), '->', outp)


if __name__ == '__main__':
    main()
