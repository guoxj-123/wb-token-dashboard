# -*- coding: utf-8 -*-
"""WorkBuddy Token 消耗看板构建脚本

扫描 ~/.workbuddy/projects/<工作空间>/*.jsonl，抽取请求级 usage 数据，
生成单文件自包含看板 token-dashboard.html（离线可看）。

跨平台：Windows / macOS / Linux 通用，仅依赖 Python 标准库（3.8+）。

用法：
    python gen_dashboard.py                    # 输出到当前目录 token-dashboard.html
    python gen_dashboard.py --out 看板.html     # 自定义输出路径
    python gen_dashboard.py --projects <目录>   # 自定义会话日志目录
    python gen_dashboard.py --redact            # 脱敏：工作空间名 / 会话标题替换为编号
    python gen_dashboard.py --price 价格.json   # 用自定义价格表覆盖内置牌价
    python gen_dashboard.py --dump-topics 清单.json  # 只导出会话清单供 AI 归类
    python gen_dashboard.py --topics 归类.json      # 套用归类，看板出现「按主题」
    python gen_dashboard.py --force --out 看板.html  # 目标已存在时允许覆盖（默认自动另存为 看板-2.html）视图
"""
import argparse, json, glob, os, re, sys, datetime

# Windows 控制台 GBK 环境下防止中文 print 报错
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

_ap = argparse.ArgumentParser(description="WorkBuddy Token 消耗看板生成器")
_ap.add_argument("--projects", default=os.path.join(os.path.expanduser("~"), ".workbuddy", "projects"),
                 help="WorkBuddy 会话日志目录（默认 ~/.workbuddy/projects）")
_ap.add_argument("--out", default="token-dashboard.html", help="输出 HTML 路径（默认当前目录 token-dashboard.html）")
_ap.add_argument("--days", type=int, default=0,
                 help="只看最近 N 天（滚动窗口，以生成时刻为终点），如 --days 7")
_ap.add_argument("--from", dest="date_from", default="",
                 help="起始日期 YYYY-MM-DD（自然日，含当日），需与 --to 搭配或单独使用")
_ap.add_argument("--to", dest="date_to", default="",
                 help="结束日期 YYYY-MM-DD（自然日，含当日）")
_ap.add_argument("--force", action="store_true",
                 help="目标文件已存在时直接覆盖（默认不覆盖，自动改写成 名字-2.html）")
_ap.add_argument("--trim", action="store_true",
                 help="按日期范围裁剪数据（文件更小，但前端无法切到范围外）")
_ap.add_argument("--redact", action="store_true",
                 help="脱敏输出：工作空间名替换为「工作空间 01」，会话标题替换为「会话 01」")
_ap.add_argument("--dump-topics", dest="dump_topics", default="",
                 help="只导出待归类的会话清单（JSON）供 AI 归类，不生成看板")
_ap.add_argument("--topics", default="",
                 help='主题归类 JSON：{"categories": [...], "map": {"<会话id>": "<类目>"}}')
_ap.add_argument("--price", default="",
                 help='自定义价格表 JSON：{"模型名前缀": [输入, 输出, 缓存命中]}，单位元/百万 token；'
                      '覆盖内置牌价表，未命中的模型仍走内置兜底价')
_args = _ap.parse_args()

# 价格表覆盖（可选）
PRICE_OVERRIDE = {}
if _args.price:
    try:
        with open(_args.price, encoding='utf-8') as _fh:
            PRICE_OVERRIDE = json.load(_fh)
        if not isinstance(PRICE_OVERRIDE, dict):
            raise ValueError('顶层必须是对象')
        for _k, _v in PRICE_OVERRIDE.items():
            if not (isinstance(_v, list) and len(_v) == 3):
                raise ValueError(f'{_k} 的值必须是 [输入, 输出, 缓存命中] 三个数')
    except Exception as _e:
        print(f'价格表读取失败：{_e}', file=sys.stderr)
        sys.exit(2)

PROJECTS = _args.projects
OUT = _args.out

TOPICS = None
if _args.topics:
    try:
        with open(_args.topics, encoding='utf-8') as _fh:
            _t = json.load(_fh)
        if not isinstance(_t, dict):
            raise ValueError('顶层必须是对象')
        _map = _t.get('map') or {}
        if not isinstance(_map, dict):
            raise ValueError('map 必须是 {"会话id": "类目"} 的对象')
        _cats = list(_t.get('categories') or [])
        for _v in _map.values():                      # 归到未声明类目的，补进类目表
            if isinstance(_v, str) and _v and _v not in _cats:
                _cats.append(_v)
        TOPICS = {'cats': _cats, 'map': _map}
    except Exception as _e:
        print(f'归类文件读取失败：{_e}', file=sys.stderr)
        sys.exit(2)
def parse_ts(v):
    if isinstance(v, (int, float)):
        if v > 1e12: return v / 1000.0
        if v > 1e9: return float(v)
    if isinstance(v, str):
        s = v.strip()
        for fmt_ in ('%Y-%m-%dT%H:%M:%S.%fZ', '%Y-%m-%dT%H:%M:%SZ',
                     '%Y-%m-%d %H:%M:%S', '%Y-%m-%dT%H:%M:%S.%f'):
            try:
                import calendar
                return calendar.timegm(datetime.datetime.strptime(s, fmt_).timetuple())
            except Exception:
                pass
        try: return float(s) / 1000.0
        except Exception: return None
    return None

def grab(o):
    pd = o.get('providerData')
    if not isinstance(pd, dict): return None
    ru = pd.get('rawUsage') or {}; u = pd.get('usage') or {}
    tt = ru.get('total_tokens') or u.get('totalTokens')
    if not tt: return None
    model = pd.get('model') or pd.get('requestModelId') or pd.get('requestModelName') or 'unknown'
    ptd = ru.get('prompt_tokens_details') or {}
    ch = ru.get('prompt_cache_hit_tokens')
    if ch is None: ch = ptd.get('cached_tokens')
    if ch is None: ch = ru.get('cache_read_input_tokens')
    if ch is None: ch = 0  # 兜底：DeepSeek 风格顶层字段 → OpenAI 风格嵌套字段（claude/qwen/glm）
    cw = (ptd.get('cached_creation_tokens') or ptd.get('cache_write_tokens')
          or ru.get('prompt_cache_write_tokens') or ru.get('cache_creation_input_tokens') or 0)  # 缓存写入（Claude 按 1.25× 输入价计）
    return dict(tt=int(tt), it=int(ru.get('prompt_tokens') or u.get('inputTokens') or 0),
                ot=int(ru.get('completion_tokens') or u.get('outputTokens') or 0),
                ch=int(ch or 0), cw=int(cw or 0), model=model)

_UQ = re.compile(r'<user_query>(.*?)</user_query>', re.S)
_IMGREF = re.compile(r'@image#[^\s，。、；)]*')
_SKILLREF = re.compile(r'@skill:"[^"]*"')
_FILEREF = re.compile(r'@"[^"]*"')

def session_title(o, fallback):
    """取会话标题：优先抽 <user_query> 正文（客户端会把上下文塞进同一段 system-reminder），
    剥掉 @image# 引用标记；过短（如单个数字、"OK"）返回 None，让调用方继续找下一条消息。"""
    if o.get('role') != 'user': return None
    c = o.get('content')
    if isinstance(c, str):
        segs = [c]
    elif isinstance(c, list):
        segs = [x.get('text') or '' for x in c
                if isinstance(x, dict) and x.get('type') in ('input_text', 'text')]
    else:
        return None
    for seg in segs:
        t = (seg or '').strip()
        if not t: continue
        m = _UQ.search(t)
        if m:
            t = m.group(1)
        elif t.startswith('<') or len(t) > 600:
            continue          # 纯内部标签段 / 无 query 的长上下文注入，跳过看下一段
        t = ' '.join(_FILEREF.sub(' ', _SKILLREF.sub(' ', _IMGREF.sub(' ', t))).split())
        if t[:1] in ('.', '-', '*') or t[:1] == '#':
            continue          # 系统规则残片 / Markdown 片段
        if len(t) >= 4:
            return t[:42]
    return None

MODEL_MERGE={'glm-5.2-x':'glm-5.2'}

_AUTO_WS = re.compile(r'^\d{4}-\d{2}-\d{2}-\d{2}-\d{2}-\d{2}$')

def scan_cwd_map(projects_dir):
    """预扫每个工作空间的首个会话日志，取 cwd 字段还原真实目录路径（保留大小写）。
    返回 slug → cwd（归一为正斜杠）；日志里没有 cwd 的为 None。"""
    out = {}
    try:
        folders = [d for d in os.listdir(projects_dir) if os.path.isdir(os.path.join(projects_dir, d))]
    except OSError:
        return out
    for folder in folders:
        cwd = None
        for fp in sorted(glob.glob(os.path.join(projects_dir, folder, '*.jsonl')))[:3]:
            try:
                with open(fp, encoding='utf-8', errors='ignore') as fh:
                    for line in fh:
                        try: o = json.loads(line)
                        except Exception: continue
                        c = o.get('cwd') if isinstance(o, dict) else None
                        if isinstance(c, str) and c.strip():
                            cwd = c.strip().replace('\\', '/').rstrip('/'); break
            except OSError:
                pass
            if cwd: break
        out[folder] = cwd
    return out

def short_ws(name, cwd=None):
    """工作空间显示名。优先取日志 cwd 的末段（保留真实大小写，如 制作Skill），
    WorkBuddy 自动生成的临时区改写成「自动工作区 · MM-DD HH:MM」，
    都没命中再回退到目录 slug 去前缀。"""
    if cwd:
        base = os.path.basename(cwd)
        if base:
            if _AUTO_WS.match(base):
                return '自动工作区 · ' + base[5:10] + ' ' + base[11:13] + ':' + base[14:16]
            return base
    i = name.rfind('-WorkBuddy-')
    if i >= 0 and name[i + 11:]:
        return name[i + 11:]
    j = name.lower().rfind('-workbuddy-')
    if j >= 0 and name[j + 11:]:
        s = name[j + 11:]
        return s[:1].upper() + s[1:]
    return name

now = datetime.datetime.now()
gen_ms = int(now.timestamp() * 1000)

# ---------- 日期范围（生成时裁剪数据，产物只含该区间） ----------
def _day_ts(s, is_end=False):
    """YYYY-MM-DD → 本地时区时间戳（秒）；is_end 时返回次日零点，实现"含当日"闭区间"""
    d = datetime.datetime.strptime(s, "%Y-%m-%d")
    return int(d.timestamp()) + (86400 if is_end else 0)

RANGE = {'mode': 'all', 'days': 0, 'lo': 0, 'hi': 0, 'trim': bool(_args.trim)}
LO_TS, HI_TS = None, None
try:
    if _args.days and _args.days > 0:
        LO_TS = gen_ms / 1000.0 - _args.days * 86400
        HI_TS = gen_ms / 1000.0
        RANGE = {'mode': 'days', 'days': _args.days, 'lo': int(LO_TS * 1000), 'hi': gen_ms}
    elif _args.date_from or _args.date_to:
        if _args.date_from: LO_TS = _day_ts(_args.date_from)
        if _args.date_to:   HI_TS = _day_ts(_args.date_to, True)
        RANGE = {'mode': 'range', 'days': 0,
                 'lo': int(LO_TS * 1000) if LO_TS else 0,
                 'hi': int(HI_TS * 1000) if HI_TS else 0}
except ValueError as e:
    print(f'日期格式错误：{e}（应为 YYYY-MM-DD）', file=sys.stderr)
    sys.exit(2)

ws_names = {}      # folder -> short
ws_idx = {}        # folder -> index
models = [] ; model_idx = {}
sessions = {}      # sid -> dict
CWD_MAP = scan_cwd_map(PROJECTS)   # 预扫：恢复工作空间真实名称
if not os.path.isdir(PROJECTS):
    print(f'数据目录不存在：{PROJECTS}\n'
          f'请确认本机使用过 WorkBuddy，或用 --projects 指定会话日志目录。', file=sys.stderr)
    sys.exit(2)
files = glob.glob(os.path.join(PROJECTS, '**', '*.jsonl'), recursive=True)
if not files:
    print(f'目录内没有 .jsonl 会话日志：{PROJECTS}', file=sys.stderr)
    sys.exit(2)
for fp in files:
    rel = os.path.relpath(fp, PROJECTS)
    parts = rel.split(os.sep)
    folder = parts[0]
    # 二级文件 = 会话文件；三级及更深（subagents/agent-*.jsonl）归属父会话
    sid = os.path.splitext(parts[1])[0] if len(parts) == 2 else parts[1]
    if folder not in ws_idx:
        ws_names[folder] = ('工作空间 %02d' % (len(ws_idx) + 1)) if _args.redact \
            else short_ws(folder, CWD_MAP.get(folder))
        ws_idx[folder] = len(ws_idx)
    recs = []
    title = None
    with open(fp, encoding='utf-8', errors='ignore') as fh:
        for line in fh:
            try: o = json.loads(line)
            except Exception: continue
            if not isinstance(o, dict): continue
            sid_r = o.get('sessionId')
            if sid_r and len(parts) == 2: sid = sid_r  # 子代理文件保持归属父会话
            if title is None:
                t = session_title(o, sid)
                if t: title = t
            r = grab(o)
            if not r: continue
            r['model'] = MODEL_MERGE.get(r['model'], r['model'])
            ts = parse_ts(o.get('timestamp'))
            if not ts: continue
            if _args.trim and LO_TS is not None and ts < LO_TS: continue
            if _args.trim and HI_TS is not None and ts >= HI_TS: continue
            if r['model'] not in model_idx:
                model_idx[r['model']] = len(models); models.append(r['model'])
            recs.append((int(ts // 60), model_idx[r['model']], r['tt'], r['it'], r['ot'], r['ch'], r['cw']))
    if not recs: continue
    recs.sort(key=lambda x: x[0])
    d = sessions.setdefault(sid, {'w': ws_idx[folder], 'id': sid, 't': None, 'r': []})
    if title and (len(parts) == 2 or not d['t']):
        d['t'] = title      # 父会话文件的标题优先，子代理文件只做补充
    d['r'].extend(recs)

sess_list = []
for sid, d in sessions.items():
    if not d['r']: continue
    d['r'].sort(key=lambda x: x[0])    # 父会话与子代理文件是分文件读入的，合并后必须重排
    sess_list.append({'w': d['w'], 'id': sid[:8], 't': d['t'] or '(无标题会话)', 'st': d['r'][0][0], 'r': d['r']})
sess_list.sort(key=lambda s: s['st'])
if _args.redact:
    for _i, _s in enumerate(sess_list, 1):
        _s['t'] = '会话 %02d · %d 轮' % (_i, len(_s['r']))
if not sess_list:
    print(f'扫描到 {len(files)} 个会话文件，但没有一条记录含 providerData.rawUsage / usage。\n'
          f'可能是客户端日志格式已变化，或该目录不属于 WorkBuddy。'
          f'请核对客户端版本，或改用 --projects 指定正确的目录。', file=sys.stderr)
    sys.exit(3)

_WS_LIST = list(ws_names.values())

if _args.dump_topics:
    _items = [{'id': _s['id'], 'title': _s['t'], 'workspace': _WS_LIST[_s['w']],
               'tokens': sum(_r[2] for _r in _s['r']), 'requests': len(_s['r'])}
              for _s in sess_list]
    _items.sort(key=lambda x: -x['tokens'])
    with open(_args.dump_topics, 'w', encoding='utf-8') as _fh:
        json.dump({'generated': now.strftime('%Y-%m-%d %H:%M'), 'sessions': _items},
                  _fh, ensure_ascii=False, indent=1)
    print(f'已导出 {len(_items)} 条会话清单：{_args.dump_topics}')
    print('按 title 归类后写成 {"categories": ["类目A", ...], "map": {"<id>": "类目A"}}，再用 --topics 渲染。')
    sys.exit(0)

DATA = {'genMs': gen_ms, 'gen': now.strftime('%Y-%m-%d %H:%M'), 'ws': _WS_LIST, 'models': models, 'sess': sess_list, 'rng': RANGE, 'topics': TOPICS}
js = json.dumps(DATA, ensure_ascii=False, separators=(',', ':')).replace('</', '<\\/')

TEMPLATE = r'''<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Token 消耗看板</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
:root{--bg:#F6F2EA;--card:#FBF8F1;--border:#E2DBCE;--border2:#DDD5C6;--border3:#EAE3D4;--t1:#1B2A4C;--t2:#5F5B52;--t3:#8C877C;--t4:#A8A296;--t5:#9C968A;--t6:#3F4A63;--wcnm:#33405C;--tdc:#33312C;--row:#EDE6D8;--empty:#EFE9DC;--hover:#F3EDE1;--focus:#C9BFA9;--sep:#D9D1C0;--selbg:#F8E7D0;--selfg:#A85A0E;--selbd:#E3BE8D;--red:#C0503F;--blue:#2D6BE4;--accent:#E8871E;--accentd:#B4600F;--rule:#D9D2C3;--tipbg:#1B2A4C;--tiptc:#F6F2EA}
body.dark{--bg:#1A1C22;--card:#232730;--border:#343A46;--border2:#3A414F;--border3:#2E343F;--t1:#F2EEE4;--t2:#B8B2A5;--t3:#8E897D;--t4:#726E64;--t5:#8E897D;--t6:#DDD6C7;--wcnm:#C6C0B2;--tdc:#CBC5B7;--row:#2C313A;--empty:#2A2E36;--hover:#2E333C;--focus:#4E5460;--sep:#454A55;--selbg:#3D3324;--selfg:#F0A85A;--selbd:#6A5433;--red:#E08070;--blue:#6D9BF0;--accent:#F0A04B;--accentd:#F5BC77;--rule:#3E434E;--tipbg:#F2EEE4;--tiptc:#1A1C22;color-scheme:dark}
body{font-family:-apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;background:var(--bg);color:var(--t1);padding:26px 26px 64px 62px;max-width:1640px;margin:0 auto;position:relative}
body::before{content:"";position:fixed;left:0;top:0;bottom:0;width:34px;background:var(--t1);z-index:6}
body.dark::before{background:#3A414F}
@media (max-width:900px){body{padding-left:26px}body::before{width:10px}}
.wrap{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);grid-auto-rows:auto;gap:14px;align-items:stretch}
.wrap>.card{min-width:0;margin-bottom:0;display:flex;flex-direction:column}
.wrap>.card:nth-child(1){grid-area:1/1}
.wrap>.card:nth-child(2){grid-area:1/2}
.wrap>.card:nth-child(3){grid-area:2/1}
.wrap>.card:nth-child(4){grid-area:2/2}
.wrap>.card.wide{grid-area:3/1/4/3}
.wrap>.card.row2{align-self:stretch;height:auto}
h1{font-family:"Songti SC","STSong","SimSun","Noto Serif CJK SC",serif;font-size:34px;font-weight:700;letter-spacing:.5px;line-height:1.12;color:var(--t1)}
.sub{font-size:11.5px;color:var(--t3);margin-top:9px;display:flex;align-items:center;gap:10px;letter-spacing:.2px;flex-wrap:wrap}
.rng{color:var(--accentd);font-weight:600}
.tbtn{border:1px solid var(--border2);background:transparent;color:var(--t2);font-size:11px;padding:2px 10px;border-radius:0;cursor:pointer}
.tbtn:hover{border-color:var(--t1);color:var(--t1)}
header{display:flex;justify-content:space-between;align-items:flex-end;margin-bottom:18px;padding-bottom:14px;border-bottom:2px solid var(--t1);gap:16px;flex-wrap:wrap}
.pill{border:1px solid var(--border2);background:transparent;color:var(--t2);font-size:12px;padding:5px 13px;border-radius:0;cursor:pointer;margin-left:6px;transition:background .15s,color .15s,border-color .15s}
.pill:hover{border-color:var(--t1);color:var(--t1)}
.pill.on{background:var(--t1);color:var(--bg);border-color:var(--t1);font-weight:600}
.datepick{border:1px solid var(--border2);background:transparent;color:var(--t2);font-size:12px;padding:4px 8px;border-radius:0;outline:none;vertical-align:middle}
.datepick:focus{border-color:var(--t1)}
.card{background:var(--card);border:1px solid var(--border);border-radius:2px;padding:16px 18px;margin-bottom:16px}
.card svg{flex:none}
.svgbox{flex:1 1 auto;min-height:120px;position:relative}
.svgbox>svg{position:absolute;left:0;top:0;width:100%;height:100%;display:block}
.scrollbox{flex:none;height:214px;overflow-y:auto;overflow-x:hidden;position:relative}
.scrollbox>svg{display:block;width:100%}
.sec-h{display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;flex-wrap:wrap;gap:6px}
.sec-h h2{font-size:13px;font-weight:700;letter-spacing:.4px;display:flex;align-items:center}
.sec-h h2::before{content:"";display:inline-block;width:16px;height:3px;background:var(--accent);margin-right:8px}
.kpis{display:grid;grid-template-columns:repeat(7,1fr);gap:0;margin-bottom:18px;border-top:1px solid var(--rule);border-bottom:1px solid var(--rule)}
.kpi{background:transparent;border:none;border-right:1px solid var(--rule);border-radius:0;padding:14px 14px 16px;min-width:0}
.kpi:first-child{padding-left:0}
.kpi:last-child{border-right:none}
.kpi .k{font-size:10.5px;color:var(--t3);letter-spacing:.4px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.kpi .v{font-size:26px;font-weight:800;color:var(--accent);margin-top:7px;white-space:nowrap;letter-spacing:-.5px;font-variant-numeric:tabular-nums}
.kpi .v small{font-size:12px;color:var(--t3);font-weight:600;margin-left:3px}
.t5{display:flex;align-items:center;justify-content:space-between;gap:6px;background:transparent;border:1px solid var(--border);border-radius:0;padding:5px 9px;min-width:0;cursor:pointer;transition:background .15s,border-color .15s}
.t5:hover{border-color:var(--t1)}
.t5.on{background:var(--selbg);border-color:var(--selbd)}
.t5.on .k,.t5.on .v{color:var(--selfg)}
.t5 .k{font-size:9px;color:var(--t5);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.t5 .k i{width:6px;height:6px;margin-right:3px;vertical-align:0}
.t5 .v{font-size:11px;font-weight:600;color:var(--t6);white-space:nowrap;flex:none}
.heat-wrap{flex:1 1 auto;min-height:0;max-height:520px;overflow-y:auto;border:1px solid var(--border3);border-radius:2px;padding:6px 8px}
.hrow{display:flex;align-items:center;gap:2px;margin-bottom:-1px}
.hlab{width:42px;flex:none;font-size:10px;color:var(--t3)}
.hcell{flex:1;height:7.3px;border-radius:0;background:var(--empty);cursor:default}
.hhead{display:flex;gap:2px;margin:0 1px 4px;padding-left:8px;padding-right:8px}
.hhead span{flex:1;min-width:0;text-align:center;font-size:9px;color:var(--t4)}
.legend{display:flex;align-items:center;gap:4px;font-size:10px;color:var(--t3)}
.legend i{width:14px;height:10px;border-radius:2px;display:inline-block}
.caption{font-size:11px;color:var(--t3);margin-bottom:6px}
.bandbar{display:flex;height:14px;border-radius:5px;overflow:hidden;margin:8px 0 10px}
.bandbar div{height:100%}
.bandrow{display:flex;justify-content:space-between;font-size:11px;color:var(--t2);margin-bottom:3px}
.tools{display:flex;gap:6px;align-items:center}
.tools input{border:1px solid var(--border2);border-radius:0;padding:5px 10px;font-size:12px;width:110px;background:transparent;color:var(--t1);outline:none}
.tools input:focus{border-color:var(--focus)}
.chip{border:1px solid var(--border2);background:transparent;color:var(--t2);font-size:11px;padding:4px 10px;border-radius:0;cursor:pointer}
.chip.on{background:var(--selbg);color:var(--selfg);border-color:var(--selbd)}
.crumb{font-size:12px;color:var(--t3);margin-bottom:10px;display:none;align-items:center;gap:10px}
.crumb a{color:var(--t2);text-decoration:none;cursor:pointer}
.crumb a:hover{color:var(--selfg)}
.crumb .cur{color:var(--selfg)}
.crumb .sep{margin:0 6px;color:var(--sep)}
.lrow{display:flex;align-items:center;gap:10px;padding:8px 4px;border-bottom:1px solid var(--row);cursor:pointer}
.lrow:hover{background:var(--hover)}
.lrow .nm{flex:1.4;min-width:0;font-size:12.5px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.lrow .meta{flex:.8;font-size:11px;color:var(--t3);white-space:nowrap}
.lrow .bar{flex:1.2;height:7px;background:var(--empty);border-radius:4px;overflow:hidden}
.lrow .bar i{display:block;height:100%;border-radius:0;background:var(--accent)}
.lrow .num{flex:.9;text-align:right;font-size:12px;font-weight:700;white-space:nowrap}
.lrow .num em{font-style:normal;color:var(--t4);font-weight:600;font-size:10px;margin-left:4px}
.empty{font-size:12px;color:var(--t3);padding:20px 0;text-align:center}
.subgrid{display:grid;grid-template-columns:minmax(0,1fr);gap:0}
.wnode{border-bottom:1px solid var(--row)}
.wcard{display:flex;align-items:center;gap:9px;padding:4px 2px 4px 0;border-bottom:none;cursor:pointer;background:transparent;min-width:0;transition:background .15s,box-shadow .15s}
.wcard:hover{background:var(--hover)}
.wnode.open>.wcard{background:var(--selbg);box-shadow:inset 3px 0 0 var(--accent)}
.wnode.open>.wcard .wc-nm{color:var(--selfg);font-weight:600}
.wcaret{flex:none;width:13px;text-align:center;font-size:11px;color:var(--t4);transition:transform .18s ease,color .18s;display:inline-block;line-height:1}
.wnode.open .wcaret{transform:rotate(90deg);color:var(--accentd)}
.wsub{display:grid;grid-template-rows:0fr;transition:grid-template-rows .2s ease}
.wnode.open .wsub{grid-template-rows:1fr}
.wsub-in{min-height:0;overflow:hidden}
.wses{display:flex;align-items:center;gap:9px;padding:5px 4px 5px 24px;font-size:11.5px;cursor:pointer;border-left:3px solid transparent;transition:background .12s,border-color .12s}
.wses:hover{background:var(--hover);border-left-color:var(--accent)}
.wses .sn{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--t2)}
.wses .st{flex:none;font-weight:700;color:var(--accentd);font-variant-numeric:tabular-nums}
.wses .sm{flex:none;width:92px;text-align:right;font-size:10.5px;color:var(--t3)}
.wcard:focus-visible,.wses:focus-visible{outline:2px solid var(--accent);outline-offset:-2px}
.wc-nm{flex:none;width:16%;min-width:0;font-size:12px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--wcnm)}
.wc-tt{flex:none;width:72px;text-align:right;font-size:13px;font-weight:700;color:var(--accent);white-space:nowrap;font-variant-numeric:tabular-nums}
.wc-meta{flex:none;width:88px;text-align:right;font-size:10px;color:var(--t3);white-space:nowrap}
.wcard.tp .wc-nm{flex:0 1 132px;width:auto}
.wcard.tp .wc-bar{flex:1 1 auto;min-width:120px;height:8px;background:var(--row);overflow:hidden;align-self:center}
.wcard.tp .wc-bar i{display:block;height:100%;background:var(--accent);opacity:.75}
.wviz{flex:1.5;display:flex;gap:1px;min-width:0;overflow:hidden}
.wcell{flex:1 1 0;min-width:0;height:10.4px;border-radius:0;background:var(--empty)}
.panel-scroll{flex:1 1 auto;min-height:0;max-height:520px;overflow-y:auto;border:1px solid var(--border3);border-radius:2px;padding:2px 10px}
.wsn{flex:none;font-size:10px;border:1px solid var(--border2);border-radius:0;padding:1px 3px;background:transparent;color:var(--t2);outline:none}
.band4{display:flex;gap:6px;margin-bottom:12px}
.b4{flex:1;display:flex;justify-content:space-between;align-items:baseline;gap:6px;border:1px solid var(--border3);border-radius:0;padding:5px 9px;background:transparent;min-width:0}
.b4k{font-size:10px;color:var(--t3);white-space:nowrap}
.b4v{font-size:12.5px;font-weight:700;color:var(--accentd);white-space:nowrap}
.kpi .s{font-size:10px;color:var(--t4);margin-top:2px;white-space:nowrap}
.view-h{display:flex;justify-content:space-between;align-items:center;margin-bottom:8px}
.view-t{font-size:14px;font-weight:700;color:var(--t1)}
.view-m{font-size:11px;color:var(--t3)}
svg text{font-family:inherit}
table.rt{width:100%;border-collapse:collapse;font-size:11px}
table.rt th{position:sticky;top:0;background:var(--card);text-align:right;color:var(--t3);font-weight:600;padding:5px 6px;border-bottom:1px solid var(--border)}
table.rt th:first-child,table.rt td:first-child{text-align:left}
table.rt td{text-align:right;padding:4px 6px;border-bottom:1px solid var(--row);color:var(--tdc);white-space:nowrap}
.rt-wrap{max-height:320px;overflow:auto;border:1px solid var(--border3);border-radius:2px}
#tip{position:fixed;background:var(--tipbg);color:var(--tiptc);padding:7px 10px;border-radius:7px;font-size:11px;pointer-events:none;opacity:0;transition:opacity .08s;white-space:pre;z-index:99;line-height:1.55}
</style></head><body>

<header>
  <div>
    <h1>Token 消耗看板</h1>
    <div class="sub"><span class="rng" id="rngAt"></span><span id="genAt"></span><button class="tbtn" id="themeBtn" type="button">深色</button></div>
  </div>
  <div style="flex:none;white-space:nowrap">
    <button class="pill" data-w="1">1 天</button><button class="pill" data-w="3">3 天</button><button class="pill" data-w="7">近 7 天</button><button class="pill on" data-w="30">近 30 天</button><input type="date" id="dStart" class="datepick" title="起始日期"><span style="color:var(--t4);font-size:11px;margin:0 2px">至</span><input type="date" id="dEnd" class="datepick" title="结束日期">
  </div>
</header>

<section class="kpis" id="kpis"></section>

<div class="wrap">

<section class="card">
  <div class="sec-h"><h2>工作空间活跃分布</h2>
    <div class="tools" id="wsTools"><button class="chip on" data-m="ws">按工作空间</button><input id="wsSearch" placeholder="搜索…"><span id="wsSorts" style="display:none"><button class="chip on" data-s="tt">按 Token</button><button class="chip" data-s="n">按会话数</button><button class="chip" id="wsDir" title="当前降序，点击切为升序">↓</button></span><select id="wsMult" class="wsn" title="可视化倍率：方块总数=窗口天数×倍率"><option value="1">1X</option><option value="2">2X</option><option value="3" selected>3X</option><option value="4">4X</option><option value="5">5X</option></select></div>
  </div>
  <div class="crumb" id="crumb"></div>
  <div class="panel-scroll"><div id="panel"></div></div>
</section>

<section class="card" id="heatCard">
  <div class="sec-h"><h2>日活分布</h2><div class="legend" id="heatLegend"></div></div>
  <div class="band4" id="band4"></div>
  <div class="hhead" id="hhead"></div>
  <div class="heat-wrap" id="heatWrap"></div>
</section>

<section class="card row2">
  <div class="sec-h"><h2>单次请求大小分布</h2><span class="caption" style="margin:0" id="mdCap"></span></div>
  <div class="scrollbox"><svg id="mdSvg" width="100%"></svg></div>
  <div style="font-size:10px;color:var(--t3);margin-top:6px">每模型一条分布形状（各自归一）· 竖线=该模型 50% · 灰点=90% · 虚线=全局 50% · 数值下条形=两列共享刻度的大小对比（深=50% 浅=90%）</div>
</section>

<section class="card row2">
  <div class="sec-h"><h2>每日模型用量比例</h2></div>
  <div class="svgbox"><svg id="dmSvg" width="100%"></svg></div>
  <div id="dmNote" style="font-size:10px;color:var(--t3);margin-top:4px">x=日期（最新在右）· 柱=当日 Token（颜色=模型）· 红线=缓存命中率（右轴）· 点击下方模型卡片高亮单模型</div>
  <section class="kpis" id="top5" style="margin:12px 0 0;gap:6px;grid-template-columns:repeat(5,1fr)"></section>
</section>

<section class="card wide">
  <div class="sec-h"><h2>Token 构成</h2><span class="caption" style="margin:0" id="compCap"></span></div>
  <svg id="compSvg" width="100%" height="184"></svg>
  <div style="font-size:10px;color:var(--t3);margin-top:6px">按日堆叠 · 缓存读=命中前缀缓存（0.1–0.2× 输入价）· 缓存写=建立缓存（1.25× 输入价）· 全价输入=未命中部分 · 输出单列</div>
</section>

</div>

<div id="tip"></div>

<script>const D=__DATA__;</script>
<script>
const $=s=>document.querySelector(s);
const MCL=['#1B2A4C','#E8871E','#2D6BE4','#8C6E4A','#3F7A6B','#8B7BA8','#B4553F','#7A8798'];
const MCD=['#8FA6CC','#F0A04B','#6D9BF0','#B08B60','#6FA796','#A996C4','#D08A72','#93A0B0'];
const RMPL=['#EFE9DC','#FBEAD1','#F8D6A6','#F3BC72','#EB9C3E','#D97F1B','#B96410','#8E4A06'];
const RMPD=['#2A2E36','#3E2F1E','#5A3F1F','#7A5423','#9C6B22','#C08420','#DE9C2C','#F2B44A'];
const CJL={accent:'#E8871E',grid:'#E6DFD1',axis:'#A39C8E',axis2:'#B8B0A0',blue:'#2D6BE4',dash:'#C7BFAE',base:'#D9D2C3',dim:'#C7BFAE',dimBar:'#E6DFD1',other:'#8C877C',red:'#C0503F',muted:'#8C877C',t1:'#1B2A4C'};
const CJD={accent:'#F0A04B',grid:'#343A46',axis:'#726E64',axis2:'#8E897D',blue:'#6D9BF0',dash:'#4E5460',base:'#3E434E',dim:'#4E5460',dimBar:'#343A46',other:'#7D8B96',red:'#E08070',muted:'#8E897D',t1:'#F2EEE4'};
let DARK=false,CJ=CJL,MC=MCL,RAMP=RMPL;
try{if(localStorage.getItem('td-dark')==='1'){DARK=true;CJ=CJD;MC=MCD;RAMP=RMPD;}}catch(e){}
const modelColor=i=>MC[i%MC.length];
// 预估单价（元 / 百万 token）：[输入, 输出, 缓存命中]（官方价）；成本按每条请求的实际缓存计：读命中走缓存价、缓存写入（Claude）按 1.25× 输入价、其余输入走输入价
const PRICE={'deepseek-v4-flash':[1,4,0.2],'deepseek-v4-pro':[2,8,0.5],'deepseek':[2,8,0.5],'glm-5.3':[2,8,0.4],'glm-5.2-x':[1.2,6,0.24],'glm-5.2':[0.8,3.2,0.16],'glm':[1,4,0.2],'kimi':[1.5,6,0.3],'claude-opus-5':[150,750,15],'claude-opus-4-8':[110,550,11],'claude':[110,550,11],'qwen':[2.4,9.6,0.48],'hy3':[4,16,0.8],'hy':[4,16,0.8],'minimax':[1,5,0.2],'m3':[1,5,0.2]};
const priceOf=name=>{const n=(name||'').toLowerCase();for(const k in PRICE)if(n.startsWith(k))return PRICE[k];return [2,8,0.4];};
const MP=D.models.map(m=>priceOf(m));
const RNG=D.rng||{mode:'all',days:0,lo:0,hi:0};
let win=30, customStart=0, customEnd=0, wsSort='tt', q='', state={ws:null,ses:null};
// 生成时指定的日期范围 → 决定前端默认窗口
if(RNG.mode==='days'&&RNG.days>0){win=RNG.days;}
else if(RNG.mode==='range'){win=0;customStart=RNG.lo?RNG.lo/60000:0;customEnd=RNG.hi?RNG.hi/60000:0;}
const DEFAULT_WIN=win;          // 清空日期框时回到这个窗口
let wsMult=3,PCTX=null,wsMode='ws',wsDir=-1,SHD=new Map();
function buildViz(w){
  const pc=PCTX||{whd:{},days:[],avgD:1};
  const m=pc.whd[w]||{};
  let h='';
  for(const dk of pc.days){
    const arr=m[dk]||new Array(24).fill(0);
    for(let k=0;k<wsMult;k++){
      const a=Math.floor(24*k/wsMult),b=Math.floor(24*(k+1)/wsMult);
      let v=0;for(let hh=a;hh<b;hh++)v+=arr[hh]||0;
      const lv=v==0?0:Math.min(7,Math.max(1,1+Math.floor(Math.log(v/pc.avgD/0.001)/Math.log(350)*7)));
      h+='<div class="wcell" style="background:'+RAMP[lv]+'" title="'+dk+' '+a+':00–'+b+':00 · '+fmt(v)+' token"></div>';
    }
  }
  return h||'<div class="wcell"></div>';
}
const dstamp=t=>{const x=new Date(t),p=n=>String(n).padStart(2,'0');return (x.getMonth()+1)+'-'+p(x.getDate())+' '+p(x.getHours())+':'+p(x.getMinutes());};
const dval=t=>{const x=new Date(t),p=n=>String(n).padStart(2,'0');return x.getFullYear()+'-'+p(x.getMonth()+1)+'-'+p(x.getDate());};
$('#genAt').textContent='请求级真实 usage · 单文件离线可看 · 生成于 '+D.gen;
const genMs=D.genMs;
const cut=()=>win?genMs-win*86400e3:(customStart?customStart*60000:0);
const cutHi=()=>(!win&&customEnd)?customEnd*60000:Infinity;
// 页头区间文案随当前窗口实时计算，切换 1/3/7/30 天或自定义日期时同步刷新
function rangeLabel(){
  if(win>0)return '近 '+win+' 天 · '+dstamp(genMs-win*86400e3)+' → '+dstamp(genMs);
  if(customStart)return dstamp(customStart*60000)+' → '+(customEnd?dstamp(customEnd*60000-86400e3):dstamp(genMs));
  return '全部历史';
}
function fmt(n){if(n>=1e8)return (n/1e8).toFixed(2)+' 亿';if(n>=1e4)return (n/1e4).toFixed(1)+' 万';return String(Math.round(n));}
const nf=n=>n.toLocaleString('en-US');
const esc=s=>String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
function hm(n){return new Date(n*60000);}
function fdate(d){const p=x=>String(x).padStart(2,'0');return (d.getMonth()+1)+'-'+p(d.getDate());}
// 聚合键带年份：只用 MM-DD 会让 2025-12 与 2026-12 互相覆盖，跨年时 x 轴还会把 1 月排到 12 月前面
function fkey(d){const p=x=>String(x).padStart(2,'0');return d.getFullYear()+'-'+p(d.getMonth()+1)+'-'+p(d.getDate());}
function ftime(d){const p=x=>String(x).padStart(2,'0');return p(d.getHours())+':'+p(d.getMinutes());}

function aggregate(){
  const c=cut(),hiC=cutHi();
  const daily={},ws={},band=[0,0,0,0];
  const hr=new Array(24).fill(0);
  const mTot=new Array(D.models.length).fill(0);
  const dm={};
  let tot=0,inp=0,out=0,ch=0,turns=0,nsess=0,cost=0;
  const sessAgg=[];
  for(const s of D.sess){
    let tt=0,tn=0,first=0,last=0;
    for(const r of s.r){const ts=r[0]*60000;if(ts<c||ts>=hiC)continue;
      const d=hm(r[0]);const dk=fkey(d);const h=d.getHours();
      (daily[dk]=daily[dk]||{h:new Array(24).fill(0),hh:new Array(72).fill(0),tt:0,ch:0,it:0,ot:0,cw:0,mch:{},mit:{}});
      daily[dk].h[h]+=r[2];daily[dk].tt+=r[2];daily[dk].ch+=r[5];daily[dk].it+=r[3];daily[dk].ot+=r[4];daily[dk].cw+=r[6]||0;
      daily[dk].mch[r[1]]=(daily[dk].mch[r[1]]||0)+r[5];daily[dk].mit[r[1]]=(daily[dk].mit[r[1]]||0)+r[3];
      daily[dk].hh[h*3+Math.floor(d.getMinutes()/20)]+=r[2];
      hr[h]+=r[2];mTot[r[1]]+=r[2];
      (dm[dk]=dm[dk]||{});dm[dk][r[1]]=(dm[dk][r[1]]||0)+r[2];
      const wn=s.w;ws[wn]=ws[wn]||{tt:0,n:0};ws[wn].tt+=r[2];
      const bi=Math.floor(h/6);band[bi]+=r[2];
      tot+=r[2];inp+=r[3];out+=r[4];ch+=r[5];turns++;tn++;tt+=r[2];
      const pp=MP[r[1]];const cht=Math.max(0,Math.min(r[5],r[3]));const cwt=Math.max(0,Math.min(r[6]||0,r[3]-cht));cost+=(cht*pp[2]+cwt*1.25*pp[0]+(r[3]-cht-cwt)*pp[0]+r[4]*pp[1])/1e6;
      if(!first)first=r[0];last=r[0];}
    if(tn){nsess++;(ws[s.w]=ws[s.w]||{tt:0,n:0}).n+=1;sessAgg.push({s,tt,tn,first,last});}
    else s._=0;
  }
  const wsArr=D.ws.map((nm,i)=>({i,n:nm,tt:(ws[i]||{tt:0}).tt,cnt:(ws[i]||{n:0}).n})).filter(x=>x.tt>0);
  return {daily,wsArr,band,tot,inp,out,ch,turns,nsess,sessAgg,hr,mTot,dm,cost};
}

function renderKpis(A){
  const days=Object.keys(A.daily).length||1;
  const ce=A.inp?A.ch/A.inp*100:0;
  const money=A.cost>=1e4?'¥'+(A.cost/1e4).toFixed(1)+' 万':'¥'+A.cost.toFixed(1);
  $('#kpis').innerHTML=[
    ['合计 Token',fmt(A.tot)],
    ['日均（有数据天）',fmt(A.tot/days)],
    ['会话',nf(A.nsess)],
    ['轮次',nf(A.turns)],
    ['输入 / 输出比',(A.out?Math.round(A.inp/A.out):0)+':1'],
    ['缓存命中率',ce.toFixed(1)+'%'],
    ['预估金额（牌价）',money]
  ].map(x=>'<div class="kpi"><div class="k">'+x[0]+'</div><div class="v">'+x[1]+'</div></div>').join('');
}

function renderHeat(A){
  const dates=Object.keys(A.daily).sort().reverse();
  const head=$('#hhead');
  head.innerHTML='<span style="width:42px;flex:none"></span>'+Array.from({length:72},(_,i)=>'<span style="text-align:left">'+(i%3==0?(i/3):'')+'</span>').join('');
  // 每小时 3 格（20 分钟粒度）；色阶：最深 = 窗口日均×0.35，最浅 = 窗口日均×0.001（对数插值）
  const avg=A.tot/(dates.length||1);
  const wrap=$('#heatWrap');let html='';
  for(const d of dates){
    html+='<div class="hrow"><div class="hlab">'+d.slice(5)+'</div>';
    for(let i=0;i<72;i++){
      const v=A.daily[d].hh?A.daily[d].hh[i]:0;
      const lv=v==0?0:Math.min(7,Math.max(1,1+Math.floor(Math.log(v/avg/0.001)/Math.log(350)*7)));
      const h0=Math.floor(i/3),m0=(i%3)*20,m1=m0+20,pm=x=>String(x).padStart(2,'0');
      const tip=d.slice(5)+' '+h0+':'+pm(m0)+'–'+(m1==60?h0+1:h0)+':'+(m1==60?'00':pm(m1))+'\n'+nf(v)+' token（占当日 '+(A.daily[d].tt?(v/A.daily[d].tt*100).toFixed(1):0)+'%）';
      html+='<div class="hcell" style="background:'+RAMP[lv]+'" data-tip="'+tip.replace(/\n/g,'&#10;')+'"></div>';
    }
    html+='</div>';
  }
  wrap.innerHTML=html||'<div class="empty">该时间范围内无数据</div>';
  let lg='<span>低</span>';for(let i=1;i<8;i++)lg+='<i style="background:'+RAMP[i]+'"></i>';lg+='<span>高</span>';
  $('#heatLegend').innerHTML=lg;
}
document.addEventListener('mousemove',e=>{
  const tip=$('#tip');
  const el=e.target.closest?e.target.closest('[data-tip]'):null;
  if(el&&el.dataset.tip){
    tip.textContent=el.dataset.tip;tip.style.opacity=1;tip.style.left=(e.clientX+12)+'px';tip.style.top=(e.clientY+12)+'px';
  }else{tip.style.opacity=0;}
});

function smoothLine(pts){
  // 单调三次插值（Fritsch-Carlson）：平滑且不过冲
  const n=pts.length;
  if(n<3)return 'M'+pts.map(p=>p[0].toFixed(1)+' '+p[1].toFixed(1)).join(' L');
  const dx=[],m=[],t=new Array(n);
  for(let i=0;i<n-1;i++)dx.push(pts[i+1][0]-pts[i][0]);
  for(let i=0;i<n-1;i++)m.push((pts[i+1][1]-pts[i][1])/dx[i]);
  t[0]=m[0];t[n-1]=m[n-2];
  for(let i=1;i<n-1;i++)t[i]=(m[i-1]*m[i]<=0)?0:(m[i-1]+m[i])/2;
  for(let i=0;i<n-1;i++){
    if(m[i]===0){t[i]=0;t[i+1]=0;continue;}
    const a=t[i]/m[i],b=t[i+1]/m[i],s=a*a+b*b;
    if(s>9){const f=3/Math.sqrt(s);t[i]=f*a*m[i];t[i+1]=f*b*m[i];}
  }
  let d='M'+pts[0][0].toFixed(1)+' '+pts[0][1].toFixed(1);
  for(let i=0;i<n-1;i++){
    const h=dx[i];
    d+=' C'+(pts[i][0]+h/3).toFixed(1)+' '+(pts[i][1]+t[i]*h/3).toFixed(1)+' '+(pts[i+1][0]-h/3).toFixed(1)+' '+(pts[i+1][1]-t[i+1]*h/3).toFixed(1)+' '+pts[i+1][0].toFixed(1)+' '+pts[i+1][1].toFixed(1);
  }
  return d;
}
function renderBand4(A){
  const names=['凌晨 0-6','上午 6-12','下午 12-18','晚间 18-24'];
  const tot=A.band.reduce((a,b)=>a+b,0)||1;
  $('#band4').innerHTML=A.band.map((v,i)=>'<div class="b4"><div class="b4k">'+names[i]+'</div><div class="b4v">'+(v/tot*100).toFixed(1)+'%</div></div>').join('');
}

let selModel=null,LASTA=null;
function topModels(A){
  const idx=D.models.map((m,i)=>i).filter(i=>A.mTot[i]>0).sort((a,b)=>A.mTot[b]-A.mTot[a]);
  return {top:idx.slice(0,8)};
}
// 按当前窗口用量排名取色：用量越大越靠前，使用 MC 中的蓝色系
function rankColor(A){
  const order=D.models.map((m,i)=>i).sort((a,b)=>(A.mTot[b]||0)-(A.mTot[a]||0));
  const map={};order.forEach((mi,r)=>map[mi]=MC[r%MC.length]);return map;
}
function renderTop5(A){
  const order=D.models.map((m,i)=>i).filter(i=>A.mTot[i]>0).sort((a,b)=>A.mTot[b]-A.mTot[a]).slice(0,10);
  const RC=rankColor(A);
  const card=mi=>'<div class="t5'+(selModel===mi?' on':'')+'" data-dm="'+mi+'"><div class="k"><i style="display:inline-block;border-radius:2px;background:'+RC[mi]+'"></i>'+esc(D.models[mi])+'</div><div class="v">'+fmt(A.mTot[mi])+'</div></div>';
  $('#top5').innerHTML=order.map(card).join('');
}
function renderDailyModel(A){
  LASTA=A;
  const svg=$('#dmSvg');const {top}=topModels(A);
  const dates=Object.keys(A.dm).sort();
  const mx=Math.max(...dates.map(d=>Object.values(A.dm[d]).reduce((a,b)=>a+b,0)),1);
  const W=svg.clientWidth||800,H=svg.clientHeight||134,pL=44,pR=42,pT=8,pB=20;
  const n=dates.length||1;const pitch=(W-pL-pR)/n;const bw=Math.max(2,pitch*0.6);
  // TOP8 之外的模型合并成「其他」(-1)：否则柱高只反映部分模型的量，而 y 轴按全量取最大值，柱永远画不满。
  // 高亮单模型时同样要保留「其他」，否则被排除的模型会把柱高一起吃掉。
  let segs=top.concat(selModel!==null&&selModel!==-1&&!top.includes(selModel)?[selModel]:[]);
  if(dates.some(d=>Object.keys(A.dm[d]).some(k=>!segs.includes(+k))))segs=segs.concat([-1]);
  const RC=rankColor(A);
  const colorOf=mi=>mi===-1?CJ.other:RC[mi];
  const plotH=H-pT-pB;
  let g='',bars='',xlabels='';
  for(let i=1;i<8;i++){const y=pT+plotH*i/8;g+='<line x1="'+pL+'" y1="'+y+'" x2="'+(W-pR)+'" y2="'+y+'" stroke="'+CJ.grid+'" stroke-width="0.5"/>';}
  const rpts=[];
  dates.forEach((d,i)=>{
    const dtt=Object.values(A.dm[d]).reduce((a,b)=>a+b,0);
    const dd=A.daily[d]||{};
    // 选中具体模型时，折线改用该模型自己的命中率；整体视图或"其他"分组沿用全量
    const useM=selModel!=null&&selModel>=0&&dd.mit&&dd.mit[selModel]!=null;
    const rate=useM?(dd.mit[selModel]?(dd.mch[selModel]||0)/dd.mit[selModel]*100:null)
                   :(dd.it?dd.ch/dd.it*100:null);
    const rateTip=rate!=null?'\n缓存命中 '+rate.toFixed(1)+'%（输入 '+nf(dd.ch)+' / '+nf(dd.it)+'）':'';
    if(rate!=null)rpts.push({i,x:pL+pitch*i+pitch/2,y:pT+plotH*(1-rate/100),r:rate});
    const valOf=mi=>mi===-1
      ? Math.max(0,dtt-segs.reduce((a,x)=>a+(x===-1?0:(A.dm[d][x]||0)),0))
      : (A.dm[d][mi]||0);
    let cum=0;
    segs.forEach(mi=>{
      const v=valOf(mi);if(!v)return;
      const bh=v/mx*plotH;
      const x=pL+pitch*i+(pitch-bw)/2,y=H-pB-cum-bh;
      const dimmed=selModel!==null&&selModel!==mi;
      bars+='<rect x="'+x.toFixed(1)+'" y="'+y.toFixed(1)+'" width="'+bw.toFixed(1)+'" height="'+Math.max(0.5,bh).toFixed(1)+'" fill="'+(dimmed?CJ.dimBar:colorOf(mi))+'" fill-opacity="'+(dimmed?'0.5':'0.82')+'"/>';
      cum+=bh;
    });
    const dayList=segs.map(mi=>({mi:mi,v:valOf(mi)})).filter(o=>o.v>0).sort((a,b)=>b.v-a.v);
    const dayTip=d.slice(5)+' · 合计 '+nf(dtt)+'\n'+dayList.map(o=>'· '+(o.mi===-1?'其他':D.models[o.mi])+'  '+nf(o.v)+'（'+(dtt?(o.v/dtt*100).toFixed(1):0)+'%）').join('\n')+rateTip;
    bars+='<rect x="'+(pL+pitch*i).toFixed(1)+'" y="'+pT+'" width="'+pitch.toFixed(1)+'" height="'+plotH+'" fill="#fff" fill-opacity="0" pointer-events="all" data-tip="'+dayTip+'"/>';
    const step=Math.ceil(n/7);
    if(i%step===0||i===n-1)xlabels+='<text x="'+(pL+pitch*i+pitch/2)+'" y="'+(H-5)+'" font-size="9" fill="'+CJ.axis+'" text-anchor="middle">'+d.slice(5)+'</text>';
  });
  let rline='',rdots='';
  if(rpts.length>1)rline='<path d="M'+rpts.map(p=>p.x.toFixed(1)+' '+p.y.toFixed(1)).join(' L')+'" fill="none" stroke="'+CJ.red+'" stroke-width="1.6" stroke-opacity="0.85"/>';
  rdots=rpts.map(p=>'<circle cx="'+p.x.toFixed(1)+'" cy="'+p.y.toFixed(1)+'" r="2.2" fill="'+CJ.red+'" data-tip="'+dates[p.i].slice(5)+' 缓存命中 '+p.r.toFixed(1)+'%"/>').join('');
  let raxis='';
  [100,50,0].forEach(v=>{const y=pT+plotH*(1-v/100);
    raxis+='<text x="'+(W-4)+'" y="'+(y+3)+'" font-size="8.5" fill="'+CJ.red+'" text-anchor="end" opacity="0.7">'+v+'%</text>';});
  svg.setAttribute('viewBox','0 0 '+W+' '+H);
  svg.innerHTML=g+bars+rline+rdots+xlabels+raxis+
    '<text x="'+(pL-5)+'" y="'+(pT+7)+'" font-size="9" fill="'+CJ.axis+'" text-anchor="end">'+fmt(mx)+'</text>'+
    '<text x="'+(pL-5)+'" y="'+(H-pB)+'" font-size="9" fill="'+CJ.axis+'" text-anchor="end">0</text>';
  const note=$('#dmNote');
  if(note){
    if(selModel!=null&&selModel>=0){
      let mc=0,mi=0;
      dates.forEach(d=>{const dd=A.daily[d]||{};if(dd.mit){mc+=dd.mch[selModel]||0;mi+=dd.mit[selModel]||0;}});
      note.innerHTML='当前高亮：<b style="color:var(--accentd)">'+esc(D.models[selModel])+'</b> · 该模型缓存命中率 <b>'+(mi?(mc/mi*100).toFixed(1):'—')+'%</b> · 红线已按该模型计算';
    }else{
      note.textContent='x=日期（最新在右）· 柱=当日 Token（颜色=模型）· 红线=缓存命中率（右轴）· 点击下方模型卡片高亮单模型';
    }
  }
}
// 工作空间列表：可视高度固定为 8 条的高度，第 9 条起滚动。
// 会话明细视图没有 .subgrid，沿用列表测得的限高，避免卡片高度在切视图时跳变。
let wsListMax=0;
function fitWsList(){
  const box=document.querySelector('.panel-scroll');
  if(!box)return;
  const rows=[...box.querySelectorAll('.subgrid > *')];
  if(rows.length>8){
    let h=0;
    for(let i=0;i<8;i++){
      const r=rows[i];
      const card=r.classList.contains('wcard')?r:r.querySelector('.wcard');
      h+=(card||r).getBoundingClientRect().height;
    }
    wsListMax=Math.round(h)+4;   // +4 = 容器上下 padding（border-box）
  }
  box.style.maxHeight=rows.length
    ? (rows.length>8?wsListMax+'px':'')      // 列表视图：不足 8 条不限高
    : (wsListMax?wsListMax+'px':'');         // 会话明细/空态：沿用列表限高
}
// 顶部两卡：左卡已限 8 条，右卡跟随同高，热力图超出部分内部滚动
function fitTopRow(){
  const L=document.querySelector('.wrap>.card');
  const R=document.getElementById('heatCard');
  if(!L||!R)return;
  L.style.alignSelf='start';R.style.alignSelf='start';
  L.style.height='';R.style.height='';
  const hl=L.getBoundingClientRect().height;
  const h=Math.max(320,Math.round(hl));   // 左卡即 8 条上限；保底 320 避免工作空间少时压成一条
  if(h>0){
    if(Math.abs(hl-h)>1)L.style.height=h+'px';
    if(Math.abs(R.getBoundingClientRect().height-h)>1)R.style.height=h+'px';
  }
}
document.addEventListener('click',e=>{
  const lg=e.target.closest('[data-dm]');
  if(lg){const v=+lg.dataset.dm;selModel=(selModel===v?null:v);if(LASTA){renderDailyModel(LASTA);renderTop5(LASTA);}}
});

// ── Token 构成：按日堆叠（缓存读 / 全价输入 / 缓存写 / 输出）──
// ch、cw 是 prompt_tokens 的子集，必须夹紧，否则"全价输入"会算出负数。
function renderTokenComp(A){
  const svg=$('#compSvg'),caps=$('#compCap');
  const dates=Object.keys(A.daily).sort();
  const W=svg.clientWidth||1000,H=184,pL=54,pR=12,pT=14,pB=22;
  const plotW=W-pL-pR,plotH=H-pT-pB;
  svg.setAttribute('viewBox','0 0 '+W+' '+H);svg.setAttribute('height',H);
  if(!dates.length){svg.innerHTML='<text x="'+pL+'" y="60" font-size="12" fill="'+CJ.muted+'">该时间范围内无数据</text>';caps.textContent='';return;}
  const rows=dates.map(d=>{
    const o=A.daily[d]||{};
    const it=o.it||0,ch=Math.min(o.ch||0,it),cw=Math.min(o.cw||0,Math.max(0,it-ch));
    return {d:d,read:ch,full:Math.max(0,it-ch-cw),write:cw,out:o.ot||0};
  });
  const tot=r=>r.read+r.full+r.write+r.out;
  const mx=Math.max(...rows.map(tot),1)*1.06;
  const n=rows.length;
  const X=i=>n===1?pL+plotW/2:pL+plotW*i/(n-1);
  const Y=v=>pT+plotH*(1-v/mx);
  const SEG=[
    {k:'read', c:DARK?'#5A7099':'#8FA6CC', name:'缓存读'},
    {k:'full', c:DARK?'#8FA6CC':'#1B2A4C', name:'全价输入'},
    {k:'write',c:DARK?'#F0A04B':'#E8871E', name:'缓存写'},
    {k:'out',  c:DARK?'#D08A72':'#C0503F', name:'输出'}
  ];
  const cum=rows.map(()=>0);
  let paths='';
  for(const sg of SEG){
    const lower=rows.map((r,i)=>[X(i),Y(cum[i])]);
    rows.forEach((r,i)=>{cum[i]+=r[sg.k];});
    if(n>1){
      const upper=rows.map((r,i)=>[X(i),Y(cum[i])]);
      paths+='<path d="M'+upper.map(p=>p[0].toFixed(1)+' '+p[1].toFixed(1)).join(' L')+' L'+
        lower.slice().reverse().map(p=>p[0].toFixed(1)+' '+p[1].toFixed(1)).join(' L')+' Z" fill="'+sg.c+'" fill-opacity="0.85"/>';
    }
  }
  if(n===1){
    let base=pT+plotH;
    for(const sg of SEG){
      const h=rows[0][sg.k]/mx*plotH;
      if(h>0.5)paths+='<rect x="'+(X(0)-14)+'" y="'+(base-h).toFixed(1)+'" width="28" height="'+h.toFixed(1)+'" fill="'+sg.c+'" fill-opacity="0.85"/>';
      base-=h;
    }
  }
  let g='';
  for(let i=0;i<=4;i++){
    const v=mx*i/4,y=Y(v).toFixed(1);
    g+='<line x1="'+pL+'" y1="'+y+'" x2="'+(W-pR)+'" y2="'+y+'" stroke="'+CJ.grid+'" stroke-width="0.5"/>'+
       '<text x="'+(pL-6)+'" y="'+(+y+3).toFixed(1)+'" font-size="8.5" fill="'+CJ.axis2+'" text-anchor="end">'+fmt(v)+'</text>';
  }
  let xt='';
  const step=Math.ceil(n/8);
  rows.forEach((r,i)=>{if(i%step===0||i===n-1)xt+='<text x="'+X(i).toFixed(1)+'" y="'+(H-6)+'" font-size="9" fill="'+CJ.axis+'" text-anchor="middle">'+r.d.slice(5)+'</text>';});
  const bw=Math.max(4,plotW/Math.max(1,n));
  let hits='';
  rows.forEach((r,i)=>{
    const x=pL+((n===1)?plotW/2-bw/2:plotW*i/(n-1)-bw/2);
    const T=tot(r)||1;
    const tip=r.d.slice(5)+' · 合计 '+nf(T)+'\n缓存读 '+nf(r.read)+'（'+(r.read/T*100).toFixed(1)+'%）\n全价输入 '+nf(r.full)+'（'+(r.full/T*100).toFixed(1)+'%）\n缓存写 '+nf(r.write)+'（'+(r.write/T*100).toFixed(1)+'%）\n输出 '+nf(r.out)+'（'+(r.out/T*100).toFixed(1)+'%）';
    hits+='<rect x="'+Math.max(pL,x).toFixed(1)+'" y="'+pT+'" width="'+Math.min(bw,W-pR-Math.max(pL,x)).toFixed(1)+'" height="'+plotH+'" fill="transparent" data-tip="'+tip+'"/>';
  });
  svg.innerHTML=g+paths+hits+xt+'<line x1="'+pL+'" y1="'+(pT+plotH)+'" x2="'+(W-pR)+'" y2="'+(pT+plotH)+'" stroke="'+CJ.base+'"/>';
  const sum={read:0,full:0,write:0,out:0};
  rows.forEach(r=>{for(const k in sum)sum[k]+=r[k];});
  const T=sum.read+sum.full+sum.write+sum.out||1;
  caps.innerHTML=SEG.map(sg=>'<span style="margin-left:10px;white-space:nowrap"><i style="display:inline-block;width:8px;height:8px;background:'+sg.c+';margin-right:4px;vertical-align:0"></i>'+sg.name+' '+(sum[sg.k]/T*100).toFixed(1)+'%</span>').join('');
}

function renderModelDist(){
  const svg=$('#mdSvg');const W=svg.clientWidth||300;
  const c=cut(),hiC=cutHi();
  const bym={};
  for(const s of D.sess)for(const r of s.r){const ts=r[0]*60000;if(ts<c||ts>=hiC)continue;(bym[r[1]]=bym[r[1]]||[]).push(r[2]);}
  const rows=Object.keys(bym).map(Number).sort((a,b)=>bym[b].length-bym[a].length).slice(0,8);
  if(!rows.length){svg.setAttribute('viewBox','0 0 '+W+' 120');svg.setAttribute('height',120);svg.innerHTML='<text x="16" y="30" font-size="11" fill="'+CJ.muted+'">该时间范围内无数据</text>';$('#mdCap').textContent='';return;}
  const st=rows.map(m=>{const a=bym[m].slice().sort((x,y)=>x-y);const n=a.length;
    const p=q=>a[Math.min(n-1,Math.ceil(q*n)-1)];return{m,n,p50:p(.5),p90:p(.9)};});
  const all=[];rows.forEach(m=>all.push(...bym[m]));
  const sorted=all.slice().sort((a,b)=>a-b);
  const gpct=q=>sorted[Math.min(sorted.length-1,Math.ceil(q*sorted.length)-1)];
  const gp50=gpct(.5);
  const cap=Math.max(1e5,Math.ceil(gpct(.995)*1.06/5e4)*5e4);
  const nameW=Math.min(118,Math.max(...rows.map(m=>D.models[m].length))*6.1+6);
  const cntX=nameW+8;
  const x50=cntX+48,x90=x50+56,lw=x90+76;
  const barW=52;
  const X=v=>lw+(W-lw-6)*Math.min(1,v/cap);
  const pScale=Math.max(st.reduce((a,s)=>Math.max(a,s.p90),0),1);
  const pT=14,PADB=18,RHMAX=60;
  const box=svg.parentElement;
  const visH=(box&&box.clientHeight)||214;     // 可视区固定为 4 行模型的高度
  const rh=Math.max(26,Math.min(RHMAX,(visH-pT-PADB)/Math.max(1,Math.min(st.length,4))));
  const bh=Math.min(24,rh*0.5);
  const y0=pT+rh*0.85;                 // 首行基线：与表头拉开约 0.85 行高，避免贴着表头
  const axY=y0+(st.length-1)*rh+2;
  const contentH=axY+16;
  const K=36,cntM=st.map(()=>new Array(K).fill(0));
  for(let ri=0;ri<st.length;ri++)for(const v of bym[st[ri].m]){const i=Math.min(K-1,Math.floor(v/cap*K));cntM[ri][i]++;}
  const RC=LASTA?rankColor(LASTA):null;
  let out='<line x1="'+X(gp50).toFixed(1)+'" y1="'+(pT-6)+'" x2="'+X(gp50).toFixed(1)+'" y2="'+axY+'" stroke="'+CJ.dash+'" stroke-width="0.8" stroke-dasharray="3 2"/>'+
    '<text x="'+(X(gp50)+3).toFixed(1)+'" y="'+(pT-1)+'" font-size="9" fill="'+CJ.axis+'">全局 50% '+fmt(gp50)+'</text>'+
    '<text x="0" y="'+(pT-1)+'" font-size="13" fill="'+CJ.axis+'">模型</text>'+
    '<text x="'+cntX+'" y="'+(pT-1)+'" font-size="13" fill="'+CJ.axis+'">次数</text>'+
    '<text x="'+x50+'" y="'+(pT-1)+'" font-size="13" fill="'+CJ.axis+'">50%</text>'+
    '<text x="'+x90+'" y="'+(pT-1)+'" font-size="13" fill="'+CJ.axis+'">90%</text>';
  st.forEach((s,ri)=>{
    const col=RC?RC[s.m]:modelColor(s.m);
    const baseY=y0+ri*rh;
    const raw=cntM[ri],sm=raw.map((v,i)=>((raw[i-1]||0)+2*v+(raw[i+1]||0))/4);
    const mx=Math.max(...sm,1e-9);
    let d='M'+lw.toFixed(1)+' '+baseY;
    for(let i=0;i<K;i++){const x=lw+(W-lw-6)*(i+0.5)/K;d+=' L'+x.toFixed(1)+' '+(baseY-sm[i]/mx*bh).toFixed(1);}
    d+=' L'+(W-6).toFixed(1)+' '+baseY+' Z';
    const tip=esc(D.models[s.m])+'&#10;'+nf(s.n)+' 次 · 50% '+fmt(s.p50)+' · 90% '+fmt(s.p90);
    out+='<path d="'+d+'" fill="'+col+'" fill-opacity="0.3" stroke="'+col+'" stroke-width="0.8" data-tip="'+tip+'"/>'+
      '<line x1="'+X(s.p50).toFixed(1)+'" y1="'+(baseY-bh-1)+'" x2="'+X(s.p50).toFixed(1)+'" y2="'+baseY+'" stroke="'+col+'" stroke-width="1.6" data-tip="'+tip+'"/>'+
      '<circle cx="'+X(s.p90).toFixed(1)+'" cy="'+(baseY-4)+'" r="2" fill="'+CJ.axis+'" data-tip="'+tip+'"/>'+
      '<text x="0" y="'+(baseY-5.5)+'" font-size="11" fill="'+CJ.t1+'">'+esc(D.models[s.m])+'</text>'+
      '<text x="'+cntX+'" y="'+(baseY-5.5)+'" font-size="11" fill="'+CJ.t1+'">'+nf(s.n)+'</text>'+
      '<text x="'+x50+'" y="'+(baseY-9)+'" font-size="12" fill="'+CJ.t1+'">'+fmt(s.p50)+'</text>'+
      '<rect x="'+x50+'" y="'+(baseY-5)+'" width="'+barW+'" height="5" fill="'+CJ.dimBar+'" fill-opacity="0.7" data-tip="'+tip+'"/>'+
      '<rect x="'+x50+'" y="'+(baseY-5)+'" width="'+Math.max(1.2,s.p50/pScale*barW).toFixed(1)+'" height="5" fill="'+col+'" fill-opacity="0.9" data-tip="'+tip+'"/>'+
      '<text x="'+x90+'" y="'+(baseY-9)+'" font-size="12" fill="'+CJ.t1+'">'+fmt(s.p90)+'</text>'+
      '<rect x="'+x90+'" y="'+(baseY-5)+'" width="'+barW+'" height="5" fill="'+CJ.dimBar+'" fill-opacity="0.7" data-tip="'+tip+'"/>'+
      '<rect x="'+x90+'" y="'+(baseY-5)+'" width="'+Math.max(1.2,s.p90/pScale*barW).toFixed(1)+'" height="5" fill="'+col+'" fill-opacity="0.45" data-tip="'+tip+'"/>';
  });
  let tks='<line x1="'+lw+'" y1="'+axY+'" x2="'+(W-6)+'" y2="'+axY+'" stroke="'+CJ.base+'"/>';
  const stepT=1e5;
  for(let v=0;v<=cap;v+=stepT){const x=X(v);
    tks+='<line x1="'+x.toFixed(1)+'" y1="'+axY+'" x2="'+x.toFixed(1)+'" y2="'+(axY+2)+'" stroke="'+CJ.axis+'"/>'+
      '<text x="'+x.toFixed(1)+'" y="'+(axY+12)+'" font-size="8" fill="'+CJ.axis+'" text-anchor="middle">'+(v===0?'0':(v/1e4)+'万')+'</text>';}
  const H=contentH;
  svg.setAttribute('viewBox','0 0 '+W+' '+H);
  svg.setAttribute('height',H);
  svg.innerHTML=out+tks;
  $('#mdCap').textContent='TOP '+st.length+' 模型 · 共 '+nf(all.length)+' 次';
}
function renderCrumb(){
  const c=$('#crumb');
  if(!state.ses){c.style.display='none';return;}
  const ses=state.ses;
  c.innerHTML='<button class="chip on" data-a="up">← 返回</button><span class="path">'+
    '<a data-a="root">'+esc(D.ws[ses.w]||'')+'</a><span class="sep">›</span><span class="cur">'+esc(ses.t)+'</span></span>';
  c.style.display='flex';
}
document.addEventListener('click',e=>{
  const a=e.target.closest('[data-a]');
  if(!a)return;
  if(a.dataset.a==='root'||a.dataset.a==='up'){state={ws:null,ses:null};render();}
});

// 工作空间手风琴：展开态记在 openWs，窗口切换后仍保持
let openWs=new Set();
// ── 按主题：归类结果来自生成时的 --topics 快照，页面打开后不再重算 ──
let TOPICROWS=[];
function topicAgg(A){
  const T=D.topics||{cats:[],map:{}};
  const g={};
  for(const x of A.sessAgg){
    const k=T.map[x.s.id]||'未归类';
    (g[k]=g[k]||{name:k,tt:0,tn:0,sess:[]});
    g[k].tt+=x.tt;g[k].tn+=x.tn;g[k].sess.push(x);
  }
  const order=T.cats||[];
  return Object.values(g).sort((a,b)=>b.tt-a.tt||(order.indexOf(a.name)-order.indexOf(b.name)));
}
function topicSub(x){
  const tot=x.tt||1;
  return x.sess.slice().sort((a,b)=>b.tt-a.tt).map(y=>{
    const i=D.sess.indexOf(y.s),t=esc(y.s.t||'');
    return '<div class="wses" role="button" tabindex="0" data-ses="'+i+'"><span class="sn" title="'+t+'">'+t+'</span><span class="st">'+fmt(y.tt)+'</span><span class="sm">'+(y.tt/tot*100).toFixed(1)+'% · '+y.tn+' 轮</span></div>';
  }).join('');
}
function topicRow(x,A){
  const key='t:'+x.name,open=openWs.has(key);
  const pct=A.tot?x.tt/A.tot*100:0;
  const tipText=pct.toFixed(1)+'%\n'+x.sess.length+' 个会话 · '+x.tn+' 轮\n每轮均 '+(x.tn?fmt(x.tt/x.tn):'—');
  return '<div class="wnode'+(open?' open':'')+'">'+
    '<div class="wcard tp" role="button" tabindex="0" aria-expanded="'+(open?'true':'false')+'" data-tp="'+esc(x.name)+'" data-tip="'+tipText+'">'+
      '<span class="wcaret">›</span>'+
      '<div class="wc-nm" title="'+esc(x.name)+'">'+esc(x.name)+'</div>'+
      '<div class="wc-bar"><i style="width:'+Math.max(0.8,pct).toFixed(1)+'%"></i></div>'+
      '<div class="wc-tt">'+fmt(x.tt)+'</div>'+
    '</div>'+
    '<div class="wsub"><div class="wsub-in">'+(open?topicSub(x):'')+'</div></div>'+
  '</div>';
}
function wsSub(wi,A){
  const arr=A.sessAgg.filter(s=>s.s.w===wi).sort((a,b)=>b.tt-a.tt);
  if(!arr.length)return '<div class="empty" style="padding:12px 0 12px 26px">该窗口内无会话</div>';
  const tot=arr.reduce((a,x)=>a+x.tt,0)||1;
  return arr.map(x=>{
    const i=D.sess.indexOf(x.s),t=esc(x.s.t||'');
    return '<div class="wses" role="button" tabindex="0" data-ses="'+i+'"><span class="sn" title="'+t+'">'+t+'</span><span class="st">'+fmt(x.tt)+'</span><span class="sm">'+(x.tt/tot*100).toFixed(1)+'% · '+x.tn+' 轮</span></div>';
  }).join('');
}
function wsRow(x,A){
  const open=openWs.has(x.i);
  return '<div class="wnode'+(open?' open':'')+'">'+
    '<div class="wcard" role="button" tabindex="0" aria-expanded="'+(open?'true':'false')+'" data-ws="'+x.i+'">'+
      '<span class="wcaret">›</span>'+
      '<div class="wc-nm" title="'+esc(x.n)+'">'+esc(x.n)+'</div>'+
      '<div class="wc-tt">'+fmt(x.tt)+'</div>'+
      '<div class="wc-meta">'+(A.tot?(x.tt/A.tot*100).toFixed(1):'0.0')+'% · '+x.cnt+' 会话</div>'+
      '<div class="wviz">'+buildViz(x.i)+'</div>'+
    '</div>'+
    '<div class="wsub"><div class="wsub-in">'+(open?wsSub(x.i,A):'')+'</div></div>'+
  '</div>';
}

function renderPanel(A){
  const p=$('#panel');
  const tools=$('#wsTools');
  const c=cut(),hiC=cutHi();
  const WHD={},dset={};SHD=new Map();
  for(const s of D.sess){
    let sm=null;
    for(const r of s.r){const ts=r[0]*60000;if(ts<c||ts>=hiC)continue;const d=hm(r[0]);const dk=fkey(d);
      dset[dk]=1;
      const w=s.w;(WHD[w]=WHD[w]||{});(WHD[w][dk]=WHD[w][dk]||new Array(24).fill(0));WHD[w][dk][d.getHours()]+=r[2];
      if(!sm){sm={};SHD.set(s,sm);}
      (sm[dk]=sm[dk]||new Array(24).fill(0));sm[dk][d.getHours()]+=r[2];}
  }
  PCTX={whd:WHD,days:Object.keys(dset).sort(),avgD:A.tot/(Object.keys(A.daily).length||1)};
  if(state.ses){
    const s=state.ses;
    const reqs=s.r.filter(r=>{const ts=r[0]*60000;return ts>=c&&ts<hiC;});
    if(!reqs.length){                 // 切换窗口后该会话可能已不在范围内：退回列表，不留死视图
      state={ws:null,ses:null};
      renderCrumb();                  // 面包屑在 renderPanel 之前已画过，这里要一并收掉
      return renderPanel(A);
    }
    tools.style.display='none';
    const tt=reqs.reduce((a,r)=>a+r[2],0);
    const t0=reqs[0][0],t1=reqs[reqs.length-1][0];
    p.innerHTML='<div class="view-h"><div><div class="view-t">'+esc(s.t)+'</div><div class="view-m">'+fdate(hm(t0))+' '+ftime(hm(t0))+' → '+fdate(hm(t1))+' '+ftime(hm(t1))+' · '+reqs.length+' 次请求 · 合计 '+fmt(tt)+'</div></div><div><button class="chip" data-v="sc">散点</button> <button class="chip" data-v="tb">明细表</button></div></div><div id="reqView"></div>';
    drawReqView(reqs);
    p.querySelector('[data-v="sc"]').onclick=()=>{reqMode='sc';drawReqView(reqs);};
    p.querySelector('[data-v="tb"]').onclick=()=>{reqMode='tb';drawReqView(reqs);};
    return;
  }
  tools.style.display='flex';
  if(wsMode==='topic'&&D.topics){
    $('#wsSorts').style.display='none';
    const _all=topicAgg(A);
    TOPICROWS=q?_all.filter(t=>t.name.toLowerCase().includes(q)||t.sess.some(y=>(y.s.t||'').toLowerCase().includes(q))):_all;
    if(!TOPICROWS.length){p.innerHTML='<div class="empty">无匹配的主题或会话</div>';return;}
    p.innerHTML='<div class="subgrid">'+TOPICROWS.map(x=>topicRow(x,A)).join('')+'</div>';
    return;
  }
  $('#wsSorts').style.display='flex';
  let arr=A.wsArr.filter(x=>!q||x.n.toLowerCase().includes(q));
  if(wsSort==='n')arr.sort((a,b)=>-wsDir*(b.cnt-a.cnt)||b.tt-a.tt);
  else arr.sort((a,b)=>-wsDir*(b.tt-a.tt));
  if(!arr.length){p.innerHTML='<div class="empty">无匹配的工作空间</div>';return;}
  p.innerHTML='<div class="subgrid">'+arr.map(x=>wsRow(x,A)).join('')+'</div>';
}
let reqMode='sc';
function drawReqView(reqs){
  const p=$('#panel');
  if(reqMode==='tb')drawTable(reqs);else drawScatter(reqs);
  if(p)p.querySelectorAll('[data-v]').forEach(b=>b.classList.toggle('on',b.dataset.v===reqMode));
}
function drawScatter(reqs){
  const el=$('#reqView');const RC=LASTA?rankColor(LASTA):null;const mcol=i=>RC?RC[i]:modelColor(i);
  const W=el.clientWidth||560,H=240,pL=42,pR=12,pT=12,pB=26;
  const t0=reqs[0][0],t1=reqs[reqs.length-1][0],span=Math.max(1,t1-t0);
  const mx=Math.max(...reqs.map(r=>r[2]),1);
  const x=v=>pL+(W-pL-pR)*(v-t0)/span;
  const y=v=>pT+(H-pT-pB)*(1-Math.log(v+1)/Math.log(mx+1));
  let g='';for(let i=0;i<4;i++){const yy=pT+(H-pT-pB)*i/3;g+='<line x1="'+pL+'" y1="'+yy+'" x2="'+(W-pR)+'" y2="'+yy+'" stroke="'+CJ.grid+'"/>';}
  const d0=hm(t0);
  let pts='';
  for(const r of reqs){
    const cx=x(r[0]),cy=y(r[2]);
    const d=hm(r[0]);
    const tip=fdate(d)+' '+ftime(d)+'\n'+D.models[r[1]]+'\n输入 '+nf(r[3])+' · 输出 '+nf(r[4])+'\n缓存 '+nf(r[5])+' · 合计 '+nf(r[2]);
    pts+='<circle cx="'+cx.toFixed(1)+'" cy="'+cy.toFixed(1)+'" r="3.2" fill="'+mcol(r[1])+'" fill-opacity=".82" data-tip="'+tip.replace(/\n/g,'&#10;')+'"/>';
  }
  const lbl='<text x="'+pL+'" y="'+(pT+8)+'" font-size="9" fill="'+CJ.axis+'">'+fmt(mx)+'</text><text x="'+pL+'" y="'+(H-pB)+'" font-size="9" fill="'+CJ.axis+'">1</text>';
  el.innerHTML='<svg viewBox="0 0 '+W+' '+H+'" width="100%"><g>'+g+pts+lbl+
    '<text x="'+pL+'" y="'+(H-6)+'" font-size="9" fill="'+CJ.axis+'">'+fdate(d0)+' '+ftime(d0)+'</text>'+
    '<text x="'+(W-pR)+'" y="'+(H-6)+'" font-size="9" fill="'+CJ.axis+'" text-anchor="end">'+fdate(hm(t1))+' '+ftime(hm(t1))+'</text>'+
    '<text x="'+(pL-8)+'" y="'+(H/2)+'" font-size="9" fill="'+CJ.axis+'" text-anchor="end" transform="rotate(-90 '+(pL-8)+' '+(H/2)+')">token（对数轴）</text></g></svg>'+
    '<div style="margin-top:6px;font-size:10px;color:var(--t3)">x=时间 · y=单次请求 token（对数） · 颜色=模型：<span style="color:var(--t3)">'+modelLegend(reqs)+'</span></div>';
}
function modelLegend(reqs){
  const set={};reqs.forEach(r=>set[r[1]]=1);
  const RC=LASTA?rankColor(LASTA):null;return Object.keys(set).map(i=>'<span style="color:'+(RC?RC[i]:modelColor(i))+'">●</span>'+D.models[i]).join('　');
}
function drawTable(reqs){
  const el=$('#reqView');
  let rows='';
  for(const r of reqs.slice().reverse()){
    const d=hm(r[0]);
    const tip='输入 '+nf(r[3])+' · 输出 '+nf(r[4])+' · 缓存 '+nf(r[5])+' · 合计 '+nf(r[2]);
    rows+='<tr data-tip="'+tip+'"><td>'+fdate(d)+' '+ftime(d)+'</td><td style="text-align:left">'+D.models[r[1]]+'</td><td>'+nf(r[3])+'</td><td>'+nf(r[4])+'</td><td>'+nf(r[5])+'</td><td>'+nf(r[2])+'</td></tr>';
  }
  el.innerHTML='<div class="rt-wrap"><table class="rt"><thead><tr><th>时间</th><th style="text-align:left">模型</th><th>输入</th><th>输出</th><th>缓存命中</th><th>合计</th></tr></thead><tbody>'+rows+'</tbody></table></div>';
}

document.addEventListener('click',e=>{
  const r=e.target.closest('[data-ws]');
  if(r){
    const i=+r.dataset.ws,node=r.closest('.wnode'),box=node?node.querySelector('.wsub-in'):null;
    const was=openWs.has(i);
    if(was){openWs.delete(i);if(node)node.classList.remove('open');}
    else{
      if(box&&!box.dataset.filled){box.innerHTML=wsSub(i,LASTA);box.dataset.filled='1';box.offsetHeight;}
      openWs.add(i);if(node)node.classList.add('open');
    }
    r.setAttribute('aria-expanded',was?'false':'true');
    return;
  }
  const tp=e.target.closest('[data-tp]');
  if(tp){
    const key='t:'+tp.dataset.tp,node=tp.closest('.wnode'),box=node?node.querySelector('.wsub-in'):null;
    const was=openWs.has(key);
    if(was){openWs.delete(key);if(node)node.classList.remove('open');}
    else{
      const row=TOPICROWS.find(o=>o.name===tp.dataset.tp);
      if(box&&!box.dataset.filled&&row){box.innerHTML=topicSub(row);box.dataset.filled='1';box.offsetHeight;}
      openWs.add(key);if(node)node.classList.add('open');
    }
    tp.setAttribute('aria-expanded',was?'false':'true');
    return;
  }
  const s2=e.target.closest('[data-ses]');
  if(s2){state.ses=D.sess[+s2.dataset.ses];render();return;}
  const p2=e.target.closest('.pill');
  if(p2){win=+p2.dataset.w;customStart=0;customEnd=0;$('#dStart').value='';$('#dEnd').value='';selModel=null;document.querySelectorAll('.pill').forEach(b=>b.classList.toggle('on',b===p2));render();return;}
  const mch=e.target.closest('[data-m]');
  if(mch){wsMode=mch.dataset.m;document.querySelectorAll('#wsTools [data-m]').forEach(b=>b.classList.toggle('on',b===mch));renderPanel(aggregate());return;}
  const dbtn=e.target.closest('#wsDir');
  if(dbtn){wsDir=-wsDir;dbtn.textContent=wsDir<0?'↓':'↑';dbtn.title=wsDir<0?'当前降序，点击切为升序':'当前升序，点击切为降序';renderPanel(aggregate());return;}
  const ch2=e.target.closest('#wsSorts .chip');
  if(ch2){wsSort=ch2.dataset.s;document.querySelectorAll('#wsSorts .chip').forEach(b=>b.classList.toggle('on',b===ch2));renderPanel(aggregate());}
});
document.addEventListener('keydown',e=>{
  if(e.key!=='Enter'&&e.key!==' ')return;
  const r=e.target.closest('[data-ws],[data-ses],[data-tp]');
  if(!r)return;
  e.preventDefault();r.click();
});
$('#wsSearch').addEventListener('input',e=>{q=e.target.value.trim().toLowerCase();renderPanel(aggregate());});
$('#wsMult').addEventListener('change',e=>{wsMult=+e.target.value;renderPanel(aggregate());});
function applyCustom(){
  const sv=$('#dStart').value,ev=$('#dEnd').value;
  if(!sv&&!ev){                 // 都清空 = 取消自定义，回到默认窗口（原来这里直接 return，界面空了但数据没变）
    win=DEFAULT_WIN;customStart=0;customEnd=0;selModel=null;
    document.querySelectorAll('.pill').forEach(b=>b.classList.toggle('on',+b.dataset.w===win));
    render();return;
  }
  customStart=sv?new Date(sv+'T00:00:00').getTime()/60000:0;
  customEnd=ev?(new Date(ev+'T00:00:00').getTime()+86400e3)/60000:0;
  win=0;selModel=null;
  document.querySelectorAll('.pill').forEach(b=>b.classList.remove('on'));
  render();
}
$('#dStart').addEventListener('change',applyCustom);
$('#dEnd').addEventListener('change',applyCustom);

function render(){
  $('#rngAt').textContent=rangeLabel();
  const A=aggregate();LASTA=A;
  renderKpis(A);renderHeat(A);renderBand4(A);renderCrumb();renderPanel(A);
  fitWsList();
  renderTop5(A);renderDailyModel(A);renderTokenComp(A);
  renderModelDist();
  fitTopRow();
}
// 按生成时指定的范围初始化筛选控件：pill 高亮 / 日期框回填
document.querySelectorAll('.pill').forEach(b=>b.classList.toggle('on',RNG.mode!=='range'&&+b.dataset.w===win));
if(RNG.mode==='range'){
  if(RNG.lo)$('#dStart').value=dval(RNG.lo);
  if(RNG.hi)$('#dEnd').value=dval(RNG.hi-86400e3);
}
if(D.topics&&D.topics.map){
  const _m={};for(const _k in D.topics.map)_m[String(_k).slice(0,8)]=D.topics.map[_k];D.topics.map=_m;
  const _b=document.createElement('button');_b.className='chip';_b.dataset.m='topic';_b.textContent='按主题';
  const _w=document.querySelector('#wsTools [data-m="ws"]');if(_w)_w.after(_b);
}
render();
new ResizeObserver(()=>{clearTimeout(window._rzT);window._rzT=setTimeout(render,120)}).observe(document.querySelector('.wrap'));
const themeBtn=$('#themeBtn');themeBtn.textContent=DARK?'浅色':'深色';if(DARK)document.body.classList.add('dark');
themeBtn.onclick=()=>{DARK=!DARK;CJ=DARK?CJD:CJL;MC=DARK?MCD:MCL;RAMP=DARK?RMPD:RMPL;try{localStorage.setItem('td-dark',DARK?'1':'0');}catch(e){}document.body.classList.toggle('dark',DARK);themeBtn.textContent=DARK?'浅色':'深色';render();};
</script>
</body></html>'''

if PRICE_OVERRIDE:
    _m = re.search(r"const PRICE=\{.*?\};", TEMPLATE)
    if _m:
        _base = _m.group(0)[len("const PRICE="):-1]      # 去掉 "const PRICE=" 与结尾 ";"
        _ov = json.dumps(PRICE_OVERRIDE, ensure_ascii=False, separators=(',', ':'))
        TEMPLATE = TEMPLATE.replace(_m.group(0), "const PRICE=Object.assign(" + _base + "," + _ov + ");", 1)

html = TEMPLATE.replace('__DATA__', js)

# 目标已存在时默认改写编号而不是覆盖：看板常被反复生成，覆盖会无声吞掉用户上一版
def _resolve_out(path, force):
    if force or not os.path.exists(path):
        return path, False
    stem, ext = os.path.splitext(path)
    i = 2
    while os.path.exists('%s-%d%s' % (stem, i, ext)):
        i += 1
    return '%s-%d%s' % (stem, i, ext), True

_parent = os.path.dirname(os.path.abspath(OUT))
if _parent and not os.path.isdir(_parent):
    os.makedirs(_parent, exist_ok=True)
OUT, _bumped = _resolve_out(OUT, _args.force)
if _bumped:
    print(f'原路径已存在，未覆盖；本次写入 {OUT}（要覆盖原文件加 --force）')
open(OUT, 'w', encoding='utf-8').write(html)
print('written:', OUT, f'({os.path.getsize(OUT)/1e6:.1f} MB)')
if RANGE['mode'] != 'all':
    _lo = datetime.datetime.fromtimestamp((RANGE['lo'] or 0) / 1000)
    _hi = datetime.datetime.fromtimestamp((RANGE['hi'] or gen_ms) / 1000)
    _lbl = f"近 {RANGE['days']} 天" if RANGE['mode'] == 'days' else '指定区间（含起止日）'
    print(f"range:  {_lbl}  {_lo:%Y-%m-%d %H:%M} → {_hi:%Y-%m-%d %H:%M}")
print('sessions:', len(sess_list), '| models:', len(models), '| workspaces:', len(ws_names))
