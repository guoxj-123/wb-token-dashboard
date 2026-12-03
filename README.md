# wb-token-dashboard

把 WorkBuddy 的真实 token 消耗变成**一张单文件离线看板**，外加**一份成本成因诊断**。作为一个 WorkBuddy Skill 分发：加载后说一句「看看我的 token 用量」（或「为什么这么费 token」），Agent 就会扫描本机会话日志，出看板或出诊断。

## 三步上手

```bash
python scripts/gen_dashboard.py --out 看板.html   # 1. 生成（单文件 HTML，离线可看）
open 看板.html                                    # 2. 打开；Windows 用 start，Linux 用 xdg-open
```
3. 看 KPI 了解总量，再按「看板怎么读」逐张看；要追原因跑 `diagnose_cost.py`。

不想装 Skill 也能用：Python 3.8+，仅标准库。

## 功能

### 一、消耗看板（`gen_dashboard.py`）

- **KPI**：合计 Token / 日均 / 会话 / 轮次 / 输入输出比 / 缓存命中率 / 预估金额（按牌价）
- **日活热力图**：20 分钟粒度，色阶对数插值，悬停看明细
- **Token 构成**：按日堆叠缓存读 / 全价输入 / 缓存写 / 输出，标题栏给出四层各自占比
- **每日模型用量与缓存**：模型堆叠柱 + 缓存命中率折线（右轴）；点模型卡片高亮该模型，折线同时切成**该模型自己的**命中率并给出窗口内汇总
- **单次请求大小分布**：每模型 50% / 90% 分位与分布形状，超出 4 个模型内部滚动
- **按主题**：与「按工作空间」切换，主题来自生成时的 AI 归类（`--topics`）；每行给占比条形图与 token，占比/会话数/轮次/每轮均值在悬浮里，点主题展开其下会话
- **三级下钻**：工作空间 → 会话 → 单次请求。空间-会话是树形手风琴（就地展开，返回时保持展开态），单次请求给散点图 + 逐条明细表
- **真实空间名**：从日志的 `cwd` 还原目录名并保留大小写；自动生成的临时区标注为「自动工作区 · MM-DD HH:MM」
- **日期范围**：`--days N` 或 `--from/--to` 设定打开时的默认窗口，数据保留全量以保证切换即时联动；加 `--trim` 才真正裁剪
- 深浅色主题、1 / 3 / 7 / 30 天窗口 + 自定义日期区间
- 数据为**请求级真实 usage**（非估算），输出单文件 HTML，离线可看、无外部依赖

### 二、成本成因诊断（`diagnose_cost.py`）

看板回答「一共花了多少」，诊断回答「**为什么这么贵**」：

- **总账**：累计输入 / 输出、输入输出比、缓存命中率
- **固定底座**：各会话首轮输入的中位 / 最小 / 最大，并给出跨工作空间底座排行
- **请求次数放大器**：平均请求数 / 会话、单会话累计输入 TOP N
- **会话内历史累积**：末轮 ÷ 首轮倍数
- **疑似探索性调用**：受阻调用次数、集中在哪些会话、按均值估算的浪费量及占比
- **工具调用频次 TOP N**
- **自动判读结论**与优化杠杆（按影响排序）
- `--session <id前缀>` 深挖单会话：逐次请求的输入 token + 完整工具调用链
- `--redact` 脱敏输出，便于分享报告

## 看板怎么读

| 图 | 回答的问题 | 怎么看 |
|---|---|---|
| KPI 行 | 一共花了多少 | 先看合计与日均，再看输入输出比；金额是牌价估算，不是账单 |
| 日活热力图 | 什么时候花的 | 20 分钟一格，颜色越深越贵；找连续的深色带，那是长时间挂着的任务 |
| 每日模型用量与缓存 | 花在哪个模型、缓存吃上没有 | 柱高=当日总量，红线=缓存命中率（右轴）；红线掉一个点，比换一个小模型贵得多 |
| 单次请求大小分布 | 单次请求有多大 | 竖线是典型值（50%），灰点是长尾门槛（90%）；两者差距大说明长尾重 |
| Token 构成 | 钱花在哪种 token 上 | 缓存读最便宜、全价输入最贵；全价输入占比高 = 前缀缓存没吃上 |
| 工作空间 / 主题 | 花在哪类任务 | 每行是 token 与占比，点开下钻到会话；主题视图需先生成归类 |

## 安装（作为 Skill）

把本目录放到 WorkBuddy 用户级技能目录，重启会话即可加载：

```
~/.workbuddy/skills/wb-token-dashboard/
├── SKILL.md
├── README.md
├── LICENSE
├── CHANGELOG.md
└── scripts/
    ├── gen_dashboard.py      # 看板生成（单文件 HTML）
    ├── diagnose_cost.py      # 成本成因诊断（终端报告）
    └── selftest.py           # 自检（内置 fixture，不读本机日志）
```

- Windows：`C:\Users\<你>\.workbuddy\skills\wb-token-dashboard\`
- macOS / Linux：`~/.workbuddy/skills/wb-token-dashboard/`

之后直接说「看看我的 token 用量」「为什么这么费 token」即可触发。

## 手动运行（不装 Skill 也行）

Python 3.8+，仅标准库，无需装任何包。Windows（Git Bash / CMD / PowerShell）、macOS、Linux 通用。

```bash
# 消耗看板
python scripts/gen_dashboard.py                  # 输出 ./token-dashboard.html
python scripts/gen_dashboard.py --out 看板.html   # 自定义输出路径
python scripts/gen_dashboard.py --days 7 --out 近7天.html                        # 打开时默认近 7 天
python scripts/gen_dashboard.py --from 2026-11-01 --to 2026-11-30 --out 11月.html  # 默认指定区间（含起止日）
python scripts/gen_dashboard.py --days 7 --trim --out 存档.html                     # 只保留 7 天数据（小文件）
python scripts/gen_dashboard.py --redact --out 可分享.html                          # 脱敏后再外发

# 自检（不读本机日志，用内置 fixture）
python scripts/selftest.py

# 成本成因诊断
python scripts/diagnose_cost.py                          # 全量诊断
python scripts/diagnose_cost.py --workspace wb知识库       # 只看某个工作空间
python scripts/diagnose_cost.py --session <会话id前缀>     # 深挖单个会话
python scripts/diagnose_cost.py --json                   # 机器可读
python scripts/diagnose_cost.py --md 成本诊断.md --redact  # 另存脱敏 Markdown 报告
```

## 参数

| 参数 | 脚本 | 说明 |
|---|---|---|
| `--projects` | 两者 | 会话日志目录，默认 `~/.workbuddy/projects` |
| `--out` | 看板 | 输出路径，默认当前目录 `token-dashboard.html` |
| `--force` | 看板 | 目标已存在时允许覆盖；默认自动另存为 `名字-2.html` |
| `--days N` | 看板 | 打开时默认显示近 N×24 小时 |
| `--from` / `--to` | 看板 | 打开时默认显示的自然日闭区间（含起止日） |
| `--trim` | 看板 | 真正把数据裁剪到该区间；不加则保留全量 |
| `--redact` | 两者 | 工作空间名与会话标题替换为「工作空间 01」「会话 01 · N 轮」 |
| `--price` | 看板 | 自定义价格表 JSON，覆盖内置牌价 |
| `--dump-topics` | 看板 | 只导出待归类会话清单，供 AI 归类，不出看板 |
| `--topics` | 看板 | 套用归类 JSON，启用「按主题」视图 |
| `--workspace` / `--session` / `--top` | 诊断 | 限定工作空间、限定会话、TOP 条数 |
| `--json` / `--md` | 诊断 | 机器可读输出 / 另存 Markdown |

## 按主题归类

主题不是脚本内置的词表，而是生成时由 AI 归类的一次快照——页面打开后不重算，新增会话也不会自动进分类。

```bash
python scripts/gen_dashboard.py --dump-topics 清单.json          # 1. 导出待归类会话
# 2. 按标题归类，写成 {"categories": [...], "map": {"<会话id>": "<类目>"}}
python scripts/gen_dashboard.py --topics 归类.json --out 看板.html  # 3. 渲染，出现「按主题」
```

归类 JSON 可留在工作区复用：下次读它、只补新增会话。分类是会话级属性，与日期窗口无关。

## 数据说明

- 数据源：`~/.workbuddy/projects/**/*.jsonl` 中每条记录的 `providerData.rawUsage / usage` 字段（请求级真实 usage）；子代理日志（`<会话id>/subagents/agent-*.jsonl`）按路径归属到该会话。
- `rawUsage` 主要挂在 `function_call` 记录上，**不要按记录 type 过滤**，否则会漏掉约九成样本。两个脚本均对每条记录尝试取 usage，口径同源。
- 预估金额基于 `gen_dashboard.py` 头部的 `PRICE` 表（元/百万 token，`[输入, 输出, 缓存命中]`），按每条请求的**实际缓存命中**计价：读命中走缓存价、缓存写入（Claude 系）按 1.25× 输入价、其余输入走输入价。**只覆盖表内模型，未命中的走兜底价，不等于真实扣费**——真实账单以控制台为准。用 `--price` 传入自己的价格表更准：

  ```json
  {"deepseek-v4.1-flash": [1, 4, 0.2]}
  ```

## 隐私

- 看板与诊断报告含**真实工作空间目录名和会话标题**。发给别人或存档前，用 `--redact` 生成。
- 脚本只读本机日志，不联网、不上传；产物是本地文件。
- `--dump-topics` 的清单含真实会话标题与其中的路径，只作本地归类用，不要外发；`--redact` 不作用于清单。

## 兼容性

日志结构由客户端写盘，随版本可能变化。脚本在两种异常下报错退出，不会静默画空图：

| 退出码 | 条件 |
|---|---|
| 2 | 目录不存在、目录内无 `.jsonl`、日期格式错误、价格表无效 |
| 3 | 有日志文件但读不到任何 usage 字段——通常是客户端版本变化，需更新脚本 |

输出文件已存在时不会覆盖，会自动写成 `名字-2.html` 并打印实际路径；要覆盖加 `--force`。

## 许可

MIT，见 LICENSE。
