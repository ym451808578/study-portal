#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""KET 背词发音：每词 2 段 mp3 —— <id>-w.mp3 单词读一遍；<id>-e.mp3 例句（需 ket_examples_v2.json）。
按学习顺序（P0 优先）合成，幂等可续跑。用法：python3 tts_ket_vocab.py [--words-only] [--limit N]

注意：TTS 合成单个英文词有概率「开头第一个音被吃掉 / 读完又多读一串」，合成完必须接着跑
  python3 tts_ket_vocab_fix.py --content   （逐个复听把关，不合格的重合成）
  python3 rebuild_ket_dict_audio.py         （默写音频跟着重建）
"""
import base64, json, socket, sys, time, urllib.request
socket.setdefaulttimeout(60)
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

D = Path('/Users/ym/apps/study-portal/data')
OUT = D / 'listening' / 'vocab'
cfg = json.loads(Path('/Users/ym/apps/deeptutor/data/user/settings/model_catalog.json').read_text())['services']['llm']
prof = cfg['profiles'][0]
BASE, KEY = prof['base_url'].rstrip('/'), prof['api_key']
W_STYLE = "Say this English word once, clearly, at a natural pace, like a friendly English teacher. No other words."
E_STYLE = "Read this sentence clearly at a natural, slightly slow pace for a 10-year-old English learner. No other words."


def tts(text, style):
    body = {'model': 'mimo-v2.5-tts', 'messages': [{'role': 'user', 'content': style},
                                                    {'role': 'assistant', 'content': text}],
            'audio': {'voice': 'Chloe', 'format': 'mp3'}}
    req = urllib.request.Request(BASE + '/chat/completions', json.dumps(body).encode(),
                                 {'Content-Type': 'application/json', 'Authorization': f'Bearer {KEY}'})
    d = json.load(urllib.request.urlopen(req, timeout=45))
    return base64.b64decode(d['choices'][0]['message']['audio']['data'])


def job(path, text, style):
    if path.exists() and path.stat().st_size > 1500:
        return 'skip'
    for a in range(3):
        try:
            data = tts(text, style)
            if len(data) < 1500:
                raise ValueError('short audio')
            tmp = path.with_suffix('.tmp'); tmp.write_bytes(data); tmp.replace(path)
            return 'ok'
        except Exception as e:
            if a == 2:
                return f'FAIL {str(e)[:60]}'
            time.sleep(2 + a * 4)


def main():
    words_only = '--words-only' in sys.argv
    limit = int(sys.argv[sys.argv.index('--limit') + 1]) if '--limit' in sys.argv else 0
    OUT.mkdir(parents=True, exist_ok=True)
    wl = json.loads((D / 'ket_wordlist.json').read_text())
    words = {w['id']: w for u in wl['units'] for w in u['words']}
    order = [it['id'] for it in json.loads((D / 'ket_p0_manifest.json').read_text())['items']]
    order += [i for i in words if i not in set(order)]
    if limit:
        order = order[:limit]
    exs = json.loads((D / 'ket_examples_v2.json').read_text()) if (D / 'ket_examples_v2.json').exists() else {}
    jobs = []
    for i in order:
        speak = words[i]['word'].split('/')[0].split('(')[0].split(',')[0].strip()
        jobs.append((OUT / f'{i}-w.mp3', speak, W_STYLE))
        ex = (exs.get(i) or {}).get('example') or words[i].get('example')
        if not words_only and ex:
            jobs.append((OUT / f'{i}-e.mp3', ex, E_STYLE))
    print(f'音频任务 {len(jobs)}', flush=True)
    stat, fails = {'ok': 0, 'skip': 0}, []
    with ThreadPoolExecutor(4) as pool:
        futs = {pool.submit(job, *j): j[0].name for j in jobs}
        for n, f in enumerate(as_completed(futs), 1):
            r = f.result()
            if r in stat: stat[r] += 1
            else: fails.append((futs[f], r))
            if n % 100 == 0 or n == len(jobs):
                print(f'  {n}/{len(jobs)} {stat} fail={len(fails)}', flush=True)
    (OUT / '_missing.json').write_text(json.dumps(fails, ensure_ascii=False))


if __name__ == '__main__':
    main()
