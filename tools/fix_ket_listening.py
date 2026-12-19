#!/usr/bin/env python3
"""KET 听力音频修复：把听音核对没通过的句子重新合成，再核对，直到全部通过（最多 4 轮）。

用法：python3 fix_ket_listening.py            （先合成缺失的音频，再逐轮修复）
     python3 fix_ket_listening.py --rounds 2
"""
import hashlib, json, subprocess, sys
from pathlib import Path

TOOLS = Path(__file__).parent
LINE_DIR = Path('/Users/ym/apps/study-portal-cache/listen_lines')
AUDIO = Path('/Users/ym/apps/study-portal/data/listening/audio')
ITEMS = Path('/Users/ym/apps/study-portal/data/listening/items.json')
VOICE = {"N": "Milo", "M": "Dean", "F": "Chloe"}
OUT = Path('/tmp/ket_listen_lines.json')


def keys_of(items):
    """每段材料的每一句对应的缓存文件名。"""
    m = {}
    for it in items:
        for spk, text in it['script']:
            for speed in ('normal', 'slow'):
                k = hashlib.md5(f"{VOICE[spk]}|{speed}|{text}".encode()).hexdigest()
                m.setdefault(k, set()).add((it['id'], speed))
    return m


def main():
    rounds = int(sys.argv[sys.argv.index('--rounds') + 1]) if '--rounds' in sys.argv else 4
    subprocess.run([sys.executable, str(TOOLS / 'tts_ket_listening.py')], check=True)
    items = json.loads(ITEMS.read_text())
    kmap = keys_of(items)
    for rnd in range(1, rounds + 1):
        subprocess.run([sys.executable, str(TOOLS / 'judge_ket_listening.py'), str(OUT)], check=True)
        res = json.loads(OUT.read_text())
        bad = [r for r in res.values() if not r['ok']]
        print(f'第 {rnd} 轮：共 {len(res)} 句，未通过 {len(bad)} 句', flush=True)
        if not bad:
            return
        for r in bad:
            print(f"  [{r['speed']}] {r['text']!r} => {r['heard']!r}", flush=True)
        todo = set()
        for r in bad:
            (LINE_DIR / (r['file'] + '.wav')).unlink(missing_ok=True)
            todo |= kmap.get(r['file'], set())
        by_item = {}
        for wid, speed in todo:
            by_item.setdefault(wid, set()).add(speed)
        for wid in by_item:      # --force：直接覆盖整段音频（两个语速），不删除文件
            subprocess.run([sys.executable, str(TOOLS / 'tts_ket_listening.py'), wid, '--force'], check=True)
    print('仍有句子未通过，请人工复听：', OUT)


if __name__ == '__main__':
    main()
