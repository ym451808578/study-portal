# Study Portal 家庭学习工作台

一个面向小学四年级家庭学习的本地化学习门户，整合数学、语文、KET 英语与 Scratch 图形化编程。项目采用“三角洲行动”风格的任务、撤离和奖励机制，把每天的学习计划组织成可完成、可复习、可由家长检查的行动清单。

> 本仓库是去隐私后的可分享版本。真实家长 PIN、孩子身份、学习数据库、奖励记录、上传作业、模型 API Key 和大体积音频均未包含。

## 功能概览

### 数学

- 基于四年级知识图谱自动组卷。
- 每日 10 题诊断与期末五周滚动复习。
- 记录错题、知识点掌握度和 1/3/7 天间隔复习。
- 支持应用题动画讲解和错题专项训练。
- 应用题特训（周三 / 周六 / 周日，每次 3 题）使用 `data/word_problems.json` 题库，每 3 题一组按日轮换，整份题库 6 天轮完一遍。
- 应用题题库带自动校验（`app/wp_check.py`）：每道题的答案必须用 `calc` 算式重算一致，解析里的每个算式都要算得对，最后一步答案要和「答：」一致，题目和提示里不能出现答案。未通过校验的题会在加载时自动下架，不会出现在练习里；`/api/health` 的 `word_problems_bad` 字段会列出被下架的题和原因。新增或修改题目后可运行 `python3 -m app.wp_check` 检查，有错时退出码为 1。
- 使用修正表过滤明显不合理或缺少正确答案的选项。

### 语文

- 按上册单元安排五周期末复习。
- 周一、三、五、日安排 8 题复习；周二、四、六安排 5 题小练。
- 与数学共用练习、错题本、掌握度和间隔复习机制。

### KET 英语

- 百词斩式背词流程：看词、自动发音、选择词义、阅读 A2 难度例句。
- 每日新词数可配置，已学词自动进入复习。
- 听写优先使用当天学习的单词和历史错词。
- 听力支持常速、慢速、选择题和可延后启用的填空题。
- 初始阶段默认只出选择题，词汇量充足后可通过日期开关启用填空。

### Scratch 图形化编程

- 对接电子学会图形化编程四级知识图谱。
- 周二、周四学习知识点并完成随堂小练。
- 周六可安排创作课，支持上传 `.sb3` 文件并由家长验收。
- 课程与选项数据均以 JSON 文件维护。

### 三角洲主题奖励

- 完成行动获得哈夫币，发放过程带幂等键，避免重复领取。
- 当天所有任务完成后进行“安全撤离”，并发放撤离奖励。
- 曼德尔砖是稀有奖励：综合正确率、有效答题数和连续撤离里程碑共同决定掉落，每周设上限。
- 撤离次数推动军衔晋升，从“新兵 · 列兵”逐步升至“三角洲特种干员”。
- 曼德尔砖可兑换家庭奖励，家长可审核和确认兑现。

### 家长区

- 查看学习汇总、正确率、错题和掌握度。
- 管理奖励发放、兑换与兑现。
- 验收线下任务和 Scratch 创作作业。
- 手动创建备份并查看备份列表。
- 敏感接口通过请求头 `X-Parent-Pin` 校验。

## 系统架构

```text
浏览器 / 平板
     │
     ▼
study-portal（FastAPI + 单页前端，宿主机默认 8090）
     ├── SQLite / JSON：任务、错题、进度、奖励
     ├── cn-knowledge-graph:8080：数学、语文、英语知识图谱
     ├── ccl-knowledge-graph:8080：Scratch 四级知识图谱
     ├── ccl-programming/data/data：编程任务、依赖与主题数据（只读挂载）
     └── DeepTutor model_catalog.json：OpenAI 兼容 LLM 配置（只读挂载）

DeepTutor（默认 http://localhost:3782）作为外部学习助手入口使用。
```

## 技术栈

- 后端：Python 3.12、FastAPI 0.115、Uvicorn 0.32、SQLite。
- 前端：原生 HTML、CSS、JavaScript 单页应用。
- 部署：Docker、Docker Compose。
- AI：读取 DeepTutor 的模型配置，调用 OpenAI 兼容的 `/chat/completions` 接口。

## 目录结构

```text
study-portal/
├── app/
│   ├── Dockerfile
│   ├── main.py                 # 后端 API、排课、练习、奖励与备份逻辑
│   └── static/
│       ├── index.html          # 主界面
│       └── exfil-demo.html     # 撤离结算演示页
├── data/
│   ├── README.md
│   ├── animations/             # 数学动画讲题配置
│   ├── ccl_lessons/            # Scratch 四级课程
│   ├── listening/items.json    # 听力题库：30 段仿 A2 Key 题型的材料（Part 1–5），由 tools/build_ket_listening.py 生成
│   ├── ket_wordlist.json
│   ├── ket_examples_v2.json
│   ├── ket_p0_manifest.json
│   ├── listening_choice_options.json
│   ├── quiz_option_fixes.json
│   └── ccl_quiz_options.json
├── docker-compose.yml
├── .env.example
├── .gitignore
└── README.md
```

## 依赖服务

运行完整功能需要以下服务：

| 服务 | 默认访问方式 | 用途 |
|---|---|---|
| `cn-knowledge-graph` | Docker 网络内 `http://cn-knowledge-graph:8080` | 数学、语文、英语知识点与题目 |
| `ccl-knowledge-graph` | Docker 网络内 `http://ccl-knowledge-graph:8080` | Scratch 四级知识图谱 |
| `ccl-programming` 数据 | `CCL_DATA_DIR` 挂载到 `/kgdata` | 编程任务、依赖关系和主题数据 |
| DeepTutor | `DEEPTUTOR_URL` | 外部 AI 学习助手入口 |
| DeepTutor 模型目录 | `MODEL_CATALOG_FILE` 挂载到容器内 | AI 讲题与生成功能 |

`CCL_DATA_DIR` 目录至少需要包含：

- `programming_tasks.json`
- `dependencies.json`
- `topics.json`

两个知识图谱服务需要先启动，并且其外部 Docker 网络名称要与 `.env` 中的 `KG_NETWORK`、`CCL_NETWORK` 一致。可用下面的命令查看网络：

```bash
docker network ls
```

## 快速部署

### 1. 准备配置

```bash
git clone <your-repository-url> study-portal
cd study-portal
cp .env.example .env
```

编辑 `.env`，至少填写以下三项：

```dotenv
PARENT_PIN=请设置一个不易猜测的 PIN
CCL_DATA_DIR=../ccl-programming/data/data
MODEL_CATALOG_FILE=../deeptutor/data/user/settings/model_catalog.json
```

### 2. 启动

```bash
docker compose up -d --build
```

### 3. 检查健康状态

```bash
docker compose ps
curl http://localhost:8090/api/health
```

浏览器访问 `http://localhost:8090`。同一局域网内的平板可访问 `http://<宿主机局域网 IP>:8090`。

### 4. 查看日志

```bash
docker compose logs -f study-portal
```

## 环境变量

| 变量 | 必填 | 默认值 | 说明 |
|---|---:|---|---|
| `PARENT_PIN` | 是 | 无 | 家长区和管理接口的 PIN |
| `CCL_DATA_DIR` | 是 | 无 | 宿主机上的 ccl-programming 数据目录 |
| `MODEL_CATALOG_FILE` | 是 | 无 | 宿主机上的 DeepTutor `model_catalog.json` |
| `PORTAL_PORT` | 否 | `8090` | 宿主机端口 |
| `TZ` | 否 | `Asia/Shanghai` | 容器时区，影响每日任务日期 |
| `BACKUP_HOST_DIR` | 否 | `./backups` | 宿主机备份目录 |
| `BACKUP_KEEP_DAYS` | 否 | `14` | 备份保留天数 |
| `DEEPTUTOR_URL` | 否 | `http://localhost:3782` | DeepTutor 地址 |
| `KET_DAILY_NEW` | 否 | `10` | 每日 KET 新词数 |
| `LISTEN_FILL_FROM` | 否 | 空 | 听力填空题启用日期，格式 `YYYY-MM-DD`；留空时只出选择题 |
| `KG_NETWORK` | 否 | `cn-math-taxonomy_default` | 通用知识图谱的外部 Docker 网络 |
| `CCL_NETWORK` | 否 | `ccl-programming_default` | 编程知识图谱的外部 Docker 网络 |

容器内部还会使用 `PORTAL_DATA=/data`、`KG_DATA=/kgdata`、`BACKUP_DIR=/backups` 和 `MODEL_CATALOG=/secrets/model_catalog.json`，这些已在 `docker-compose.yml` 中设置。

## 模型配置

`MODEL_CATALOG_FILE` 指向的 JSON 需包含 `services.llm` 配置，后端会读取：

- `active_profile_id`
- `active_model_id`
- `profiles[].base_url`
- `profiles[].api_key`
- `profiles[].models[].id`
- `profiles[].models[].model`

该文件包含 API Key，只能放在本地并以只读方式挂载，禁止提交到 Git。

## 每周学习安排

| 日期 | 自动生成的任务 |
|---|---|
| 每天 | KET 背单词、数学复习 10 题 |
| 周一、周三、周五 | KET 听写、语文复习 8 题 |
| 周二、周四 | 语文小练 5 题、KET 听力 15 分钟、编程闯关 |
| 周六 | 语文小练 5 题、KET 听力 15 分钟、Scratch 创作课；待复习错词不少于 3 个时追加错词重拼 |
| 周日 | 语文复习 8 题 |
| 任意一天 | 当天到期错题不少于 3 道时追加错题回访 |

### 更换学期或复习计划

复习计划写在 `app/main.py` 中：

```python
REVIEW_START = date(2026, 12, 14)  # 复习第一周的周一
REVIEW_WEEKS = {
    "math": [...],
    "chinese": [...],
}
```

更换学期时建议按以下步骤调整：

1. 将 `REVIEW_START` 改为新复习周期第一周的周一。
2. 按周修改 `REVIEW_WEEKS["math"]` 和 `REVIEW_WEEKS["chinese"]`。
3. `kw` 填写知识图谱中能够匹配的知识点或单元关键词；`label` 是界面显示名称。
4. 当前代码按 5 周处理。如果需要调整周数，还需修改 `review_week_of()` 中的上限 `5`。
5. 重新构建并启动：`docker compose up -d --build`。

## 数据与音频

可提交的题库和配置数据说明见 [data/README.md](data/README.md)。

运行时会自动生成 `portal.db`、奖励钱包、学习进度和上传目录。这些文件属于家庭隐私数据，已被 `.gitignore` 排除。

### 音频文件

仓库不包含音频。请使用你有权使用的 TTS 服务生成以下文件：

| 用途 | 路径格式 |
|---|---|
| 听力常速 | `data/listening/audio/{item_id}_normal.wav` |
| 听力慢速 | `data/listening/audio/{item_id}_slow.wav` |
| 背词单词 | `data/listening/vocab/{word_id}-w.mp3` |
| 背词例句 | `data/listening/vocab/{word_id}-e.mp3` |
| 听写单词 | `data/listening/dict/{word_id}.wav` |

`vocab/` 和 `dict/` 下可以放置 `_missing.json`，用于记录生成失败或缺失的音频。缺少背词音频时，接口不会返回对应播放地址；听写会优先查找 `dict/{word_id}.wav`，找不到时再尝试使用 `vocab/{word_id}-w.mp3`。

**单词发音质量**：大模型 TTS 直接读单个英文词时，有约 15% 概率出问题（第一个音被吃掉，如 car 读成 ar；读完后又多读一串；CD/DVD/ID 被按罗马数字读成 four hundred；多音词读成另一种词性）。`tools/` 下提供生成与校验脚本，按顺序执行：

1. `tts_ket_vocab.py` 合成单词与例句音频；
2. `tts_ket_vocab_fix.py --content` 逐个检查（起始静音、时长、听音模型复听），不合格的重合成；
3. `fix_ket_heteronyms.py` 按词性校正多音词；
4. `rebuild_ket_dict_audio.py` 用校验过的单词音频重建听写音频（单词读两遍）。

脚本中的数据目录、模型配置路径按本机情况修改；重新合成后把 `app/main.py` 里的 `AUDIO_VER` 和前端听写地址后的 `?v=` 版本号加一，以清除浏览器缓存。

## 备份与恢复

备份覆盖以下数据：

- `portal.db`
- `af_wallet.json`
- `ket_progress.json`
- `ket_dict_progress.json`
- `listening_progress.json`

备份保存在 `BACKUP_HOST_DIR` 指定的目录，默认是 `./backups`，并按 `BACKUP_KEEP_DAYS` 清理。也可以通过家长区或管理接口手动创建备份。

恢复步骤：

```bash
docker compose stop study-portal
# 确认要恢复的备份后，将对应文件复制回 data/ 目录
docker compose start study-portal
```

恢复前建议先复制一份当前的 `data/`，以免覆盖最近的学习记录。

## API 一览

除特别标注外，接口默认面向本地门户使用。标注“家长”的接口需要请求头 `X-Parent-Pin`。

| 分类 | 接口 |
|---|---|
| 健康与首页 | `GET /api/health`、`GET /` |
| 今日任务 | `GET /api/today`、`POST /api/tasks/{id}/done`（线下任务需家长 PIN） |
| 备份（家长） | `POST /api/admin/backup`、`GET /api/admin/backups` |
| 奖励 | `/api/af/state`、`/api/af/report`、`/api/af/redeem` |
| 奖励管理（家长） | `/api/af/reward`、`/api/af/redeems`、`/api/af/redeems/{rid}/fulfill` |
| 练习与错题 | `/api/quiz/start`、`/api/quiz/{id}/submit`、`/api/wrongbook`、`/api/mastery` |
| 编程 | `/api/programming/lessons`、`/lesson/{id}`、`/lesson/{id}/learned`、`/lesson/{id}/submit`、`/tasks`、`/{id}/upload` |
| 编程验收（家长） | `/api/programming/{id}/verify` |
| 听力 | `/api/listening/items`、`/api/listening/today`（当日推荐的一段）、`/api/listening/{id}/audio`、`/api/listening/{id}/submit` |
| KET 背词与听写 | `/api/ket/today`、`/audio/{wid}/{kind}`、`/learn/answer`、`/done`、`/dict/queue`、`/dict/audio/{wid}`、`/dict/submit`、`/dict/stats` |
| 统计与讲题 | `/api/dashboard`、`/api/animate/{topic_id}`、`/api/animate/ask` |
| 学习汇总（家长） | `/api/stats/summary` |

具体请求方法和字段以 `app/main.py` 中的 FastAPI 路由定义为准。

## 安全与隐私

- 不要提交 `.env`、`model_catalog.json`、`data/portal.db`、学习进度、奖励钱包、上传作业和备份。
- `PARENT_PIN` 请使用不易猜测的值，并定期更换。
- `model_catalog.json` 含模型 API Key，只能放在本地，并以只读方式挂载。
- 当前 CORS 设置为允许所有来源，项目只适合在家庭局域网中使用。
- 不建议直接暴露到公网。如确需远程访问，请在前面加 HTTPS 反向代理、访问控制，并收紧 CORS。
- 公开仓库前，请再次检查提交内容中是否包含孩子姓名、账号、学校、照片、录音或其他身份信息。

## 内容与版权

本项目中的 KET 词表、例句、知识图谱内容和 Scratch 课程资料可能涉及第三方版权或授权限制。听力题（`data/listening/items.json`）是仿照 A2 Key 听力题型自行编写的，不取自官方真题。公开发布前，请确认你拥有受版权保护内容的再分发权利；如无法确认，建议：

- 将仓库设为私有；或
- 仅公开代码，用示例数据替换受版权保护的内容。

## License

尚未指定。公开仓库前请根据代码和数据的授权情况选择合适的许可证，例如 MIT、Apache-2.0，或另行声明数据部分的使用条款。

## 听力题库与音频维护

- **题库**：`data/listening/items.json` 共 30 段，五种题型轮流出现（Part 1、3 对话选择；Part 2、4 独白笔记填空；Part 5 对话信息填空）。每段材料读两遍，旁白读题，三位合成音色。
- **每日推荐**：`/api/listening/today` 按日期在 30 段里轮换，14 天内做过的不再推荐；选择题的选项每次打开都重新打乱。正确率 ≥ 60% 即完成当天听力任务，其他材料可自由加练。
- **修改题目**：改 `tools/build_ket_listening.py` 后运行它，自检通过才会写入题库（答案必须在录音原话里出现、选项为 3 个、材料完整读两遍）。
- **重新合成音频**：`python3 tools/tts_ket_listening.py [item_id] [--force]`，然后必须运行 `python3 tools/fix_ket_listening.py`，它用听音模型逐句核对录音与原文是否一致，读错或多读的句子会自动重合成。
