#!/usr/bin/env python3
"""KET 听力音频合成器
读 items.json → 每句按说话人声部调 MiMo TTS → PCM 拼接成整卷 wav（标准/慢速两版）。
带 (voice,text,style) 缓存：script 中重复两遍的台词只合成一次。
产物: /Users/ym/apps/study-portal/data/listening/audio/{id}_{speed}.wav
每一句的音频另存在 LINE_DIR（key=md5(声部|语速|台词)），index.jsonl 记录 key 对应的台词，
供 judge_ket_listening.py 逐句听音核对。合成完必须跑一遍核对。
"""
import io, json, os, sys, time, urllib.request, base64, wave
from concurrent.futures import ThreadPoolExecutor

CAT = "/Users/ym/apps/deeptutor/data/user/settings/model_catalog.json"
ITEMS = "/Users/ym/apps/study-portal/data/listening/items.json"
AUDIO = "/Users/ym/apps/study-portal/data/listening/audio"
VOICE_MAP = {"N": "Milo", "M": "Dean", "F": "Chloe"}   # 旁白/男/女
STYLE = {
    "normal": "Clear British English, moderate natural pace, calm studio voice, audio exam recording style.",
    "slow":   "Clear British English, slow and very distinct pace, small pauses between phrases, for young learners.",
}
GAP = 0.45          # 句间静音（秒）
LINE_DIR = "/Users/ym/apps/study-portal-cache/listen_lines"
import hashlib
RATE = 24000

cfg = json.load(open(CAT))
p = cfg["services"]["llm"]["profiles"][0]
BASE, KEY = p["base_url"].rstrip("/"), p["api_key"]
os.makedirs(AUDIO, exist_ok=True)

_cache: dict = {}
os.makedirs(LINE_DIR, exist_ok=True)

def tts(text: str, voice: str, speed: str) -> bytes:
    key = (voice, speed, text)
    if key in _cache:
        return _cache[key]
    fname = hashlib.md5(f"{voice}|{speed}|{text}".encode()).hexdigest() + ".wav"
    path = os.path.join(LINE_DIR, fname)
    if os.path.exists(path):
        with wave.open(path, "rb") as w:
            _cache[key] = w.readframes(w.getnframes())
        return _cache[key]
    body = {"model": "mimo-v2.5-tts",
            "messages": [{"role": "user", "content": STYLE[speed]},
                         {"role": "assistant", "content": text}],
            "audio": {"voice": voice, "format": "wav"}}
    for attempt in range(3):
        try:
            req = urllib.request.Request(BASE + "/chat/completions",
                json.dumps(body).encode(),
                {"Content-Type": "application/json", "Authorization": f"Bearer {KEY}"})
            d = json.load(urllib.request.urlopen(req, timeout=120))
            raw = base64.b64decode(d["choices"][0]["message"]["audio"]["data"])
            w = wave.open(io.BytesIO(raw))
            assert w.getframerate() == RATE and w.getnchannels() == 1
            _cache[key] = w.readframes(w.getnframes())
            with wave.open(path, "wb") as o:
                o.setparams(w.getparams())
                o.writeframes(_cache[key])
            with open(os.path.join(LINE_DIR, "index.jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps({"key": fname[:-4], "voice": voice, "speed": speed, "text": text},
                                   ensure_ascii=False) + "\n")
            return _cache[key]
        except Exception as e:
            print(f"  retry {attempt+1} [{voice}] {text[:30]}: {e}", file=sys.stderr)
            time.sleep(2 + attempt * 3)
    raise RuntimeError(f"TTS failed: {text[:50]}")


FORCE = "--force" in sys.argv          # 强制重新合成（修复读得不好的句子时用）


def build(item, speed):
    out = os.path.join(AUDIO, f"{item['id']}_{speed}.wav")
    if os.path.exists(out) and not FORCE:
        print(f"  skip {os.path.basename(out)}")
        return out
    # 收集唯一句 → 并行合成
    tasks, seen = [], set()
    for spk, line in item["script"]:
        k = (VOICE_MAP[spk], speed, line)
        if k not in seen:
            seen.add(k)
            tasks.append(k)
    with ThreadPoolExecutor(max_workers=4) as ex:
        list(ex.map(lambda k: tts(k[2], k[0], k[1]), tasks))
    # 顺序拼接
    gap = b"\x00\x00" * int(RATE * GAP)
    buf = bytearray()
    for spk, line in item["script"]:
        buf += tts(line, VOICE_MAP[spk], speed) + gap
    with wave.open(out, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE)
        w.writeframes(bytes(buf))
    print(f"  built {os.path.basename(out)}  {len(buf)/2/RATE:.0f}s")
    return out


if __name__ == "__main__":
    only = next((a for a in sys.argv[1:] if not a.startswith("--")), None)
    items = json.load(open(ITEMS))
    t0 = time.time()
    for it in items:
        if only and it["id"] != only:
            continue
        print(f"[{it['id']}] {it['title']}")
        for speed in ("normal", "slow"):
            build(it, speed)
    print(f"DONE in {time.time()-t0:.0f}s, cache size {len(_cache)}")
