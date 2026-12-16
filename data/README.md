# data 目录说明

本目录只提交运行所需的题库、词表、课程配置和少量动画数据。个人学习记录、数据库、上传文件和大体积音频均由 `.gitignore` 排除。

## 已随仓库提交

- `ket_wordlist.json`：KET 分单元词表。
- `ket_examples_v2.json`：KET 难度例句。
- `ket_p0_manifest.json`：P0 词表清单。
- `listening/items.json`：听力题元数据。
- `listening_choice_options.json`：听力选择题选项。
- `quiz_option_fixes.json`：数学、语文选项修正。
- `ccl_quiz_options.json`：编程随堂练习选项。
- `ccl_lessons/`：Scratch 四级课程内容。
- `animations/`：动画讲题配置。

## 首次运行时自动生成

- `portal.db`：任务、练习会话、错题本、掌握度和编程进度等 SQLite 数据。
- `af_wallet.json`：哈夫币、曼德尔砖、军衔与兑换记录。
- `ket_progress.json`：KET 背词进度。
- `ket_dict_progress.json`：听写与错词队列。
- `listening_progress.json`：听力练习进度。
- `uploads/`：Scratch 作业上传目录。

这些文件包含孩子的学习行为或家庭奖励信息，不应提交到 GitHub。

## 本地音频目录

```text
data/listening/
├── audio/              # 听力题音频
│   ├── {item_id}_normal.wav
│   └── {item_id}_slow.wav
├── vocab/              # 背词音频
│   ├── {word_id}-w.mp3 # 单词发音
│   ├── {word_id}-e.mp3 # 例句发音
│   └── _missing.json
└── dict/               # 听写音频
    ├── {word_id}.wav
    └── _missing.json
```

上述目录被 `.gitignore` 排除。请使用你有权使用的 TTS 服务自行生成音频。缺少背词音频时，界面不会返回对应播放地址；听写会先读取 `dict/{word_id}.wav`，再尝试回退到 `vocab/{word_id}-w.mp3`。
