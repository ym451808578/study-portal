#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""KET 默写音频重建：dict/<id>.wav 改为"已校验的单词发音 × 2 遍"。

背景：原默写音频是单独让 TTS "word. word." 读两遍，和单词记忆的发音各自合成、口型不一致，
且同样带开头辅音发虚/结尾多读的毛病。现在统一从 listening/vocab/<id>-w.mp3（已逐个复听校验）
拼出默写音频：静音 0.2s + 单词 + 静音 0.8s + 单词 + 静音 0.6s。
原文件备份到 study-portal-backups/dict-audio-<日期>/。用法：python3 rebuild_ket_dict_audio.py
"""
import io, shutil, subprocess, wave, datetime
from pathlib import Path

D = Path('/Users/ym/apps/study-portal/data/listening')
OUT, SRC = D / 'dict', D / 'vocab'
BK = Path('/Users/ym/apps/study-portal-backups') / f"dict-audio-{datetime.date.today().isoformat()}"


def pcm(src: Path) -> tuple:
    tmp = Path('/tmp/ket_audio_tmp') / (src.stem + '.d.wav')
    tmp.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(['afconvert', '-f', 'WAVE', '-d', 'LEI16', '-c', '1', str(src), str(tmp)], check=True, capture_output=True)
    with wave.open(str(tmp)) as w:
        return w.getframerate(), w.readframes(w.getnframes())


def main():
    BK.mkdir(parents=True, exist_ok=True)
    n = 0
    for old in sorted(OUT.glob('ket-*.wav')):
        src = SRC / f'{old.stem}-w.mp3'
        if not src.exists():
            continue
        if not (BK / old.name).exists():
            shutil.copy2(old, BK / old.name)
        rate, frames = pcm(src)
        sil = lambda sec: b'\x00' * int(rate * sec) * 2
        buf = io.BytesIO()
        with wave.open(buf, 'wb') as o:
            o.setparams((1, 2, rate, 0, 'NONE', 'not compressed'))
            o.writeframes(sil(0.2) + frames + sil(0.8) + frames + sil(0.6))
        old.write_bytes(buf.getvalue())
        n += 1
    print(f'已重建 {n} 个默写音频，备份在 {BK}')


if __name__ == '__main__':
    main()
