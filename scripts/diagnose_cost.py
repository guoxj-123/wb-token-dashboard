# -*- coding: utf-8 -*-
"""WorkBuddy Token 成本成因诊断

回答"为什么回答问题这么费 token"——而不是"一共花了多少"（后者用 gen_dashboard.py 出看板）。

扫描 ~/.workbuddy/projects/**/*.jsonl 的请求级真实 usage，输出终端可读的诊断报告：
固定底座有多大、请求次数怎么放大、历史怎么累积、哪些调用是白跑的。

跨平台（Windows / macOS / Linux），仅依赖 Python 标准库（3.8+）。
usage 口径与 gen_dashboard.py 完全同源：对每条日志记录尝试 providerData.rawUsage / usage
（rawUsage 多挂在 function_call 记录上，切勿按 type 过滤，否则会漏掉九成数据）。

用法：
    python diagnose_cost.py                          # 全量诊断
    python diagnose_cost.py --workspace wb知识库       # 只看某个工作空间（目录名模糊匹配）
    python diagnose_cost.py --session b96fb6db       # 深挖单个会话（文件名前缀）
    python diagnose_cost.py --json                   # 机器可读
    python diagnose_cost.py --md 成本诊断.md            # 同时写 Markdown 报告
"""
import argparse
import collections
import json
import os
import re
import statistics
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

FAIL_STATUS = ("error", "fail", "reject", "denied", "timeout", "cancel", "abort")
FAIL_TEXT = ("command not found",
             "permission denied",
             "traceback (most recent call last)",
             "is not recognized as an internal",
             "is not recognized as the name of a cmdlet")
EXIT_RE = re.compile(r"exit code: [1-9]")
QUERY_RE = re.compile(r"<user_query>(.*?)</user_query>", re.S)

LINES = []


def out(s=""):
    print(s)
    LINES.append(s)


def num(n):
    return format(int(n), ",")


def median(xs, default=0):
    return int(statistics.median(xs)) if xs else default


def pct(a, b):
    return (a / b * 100.0) if b else 0.0


def grab(o):
    """与 gen_dashboard.py 同口径：只认 providerData.rawUsage / usage"""
    pd = o.get("providerData")
    if not isinstance(pd, dict):
        return None
    ru = pd.get("rawUsage") or {}
    u = pd.get("usage") or {}
    tt = ru.get("total_tokens") or u.get("totalTokens")
    if not tt:
        return None
    it = int(ru.get("prompt_tokens") or u.get("inputTokens") or 0)
    ot = int(ru.get("completion_tokens") or u.get("outputTokens") or 0)
    ptd = ru.get("prompt_tokens_details") or {}
    ch = ru.get("prompt_cache_hit_tokens")
    if ch is None:
        ch = ptd.get("cached_tokens")
    if ch is None:
        ch = ru.get("cache_read_input_tokens")
    if ch is None:
        ch = 0
    # 缓存写同样要查顶层（Anthropic 风格）与嵌套（OpenAI 风格）两套字段，漏一层就是静默归零
    cw = (ptd.get("cached_creation_tokens") or ptd.get("cache_write_tokens")
          or ru.get("prompt_cache_write_tokens") or ru.get("cache_creation_input_tokens") or 0)
    ch = int(ch or 0)
    if it and ch and it < ch:
        it += ch          # 分列式 provider（input 不含 cache）兜底
    return {"it": it, "ot": ot, "ch": ch, "cw": int(cw or 0)}


def pick_title(o):
    """首条用户消息的标题：优先取 <user_query> 标签内容（本客户端把用户输入包在
    system-reminder 里），其次取非内部标签的纯文本，前 40 字"""
    if o.get("role") != "user":
        return None
    c = o.get("content")
    segs = [c] if isinstance(c, str) else (c if isinstance(c, list) else [])
    for seg in segs:
        if isinstance(seg, str):
            t = seg
        elif isinstance(seg, dict):
            t = seg.get("text")
        else:
            t = None
        if not t:
            continue
        m = QUERY_RE.search(t)
        if m and m.group(1).strip():
            return " ".join(m.group(1).split())[:40]
        t = " ".join(t.split())
        if t.startswith("<"):
            continue
        return t[:40]
    return None


CMD_TOOLS = ("bash", "shell", "powershell", "cmd", "exec", "terminal", "python")


def verdict(o, name=""):
    """工具调用是否受阻：fail=状态明确失败 / suspect=命令类工具输出含失败指纹 / ok=正常。
    指纹只对命令类工具判定——否则 Read 到含 Traceback 字样的文件会被误报。"""
    st = str(o.get("status") or "").lower()
    if any(k in st for k in FAIL_STATUS):
        return "fail"
    if not any(k in name.lower() for k in CMD_TOOLS):
        return "ok"
    o2 = o.get("output")
    txt = o2 if isinstance(o2, str) else json.dumps(o2, ensure_ascii=False)
    low = txt[:600].lower()
    if any(k in low for k in FAIL_TEXT) or EXIT_RE.search(low):
        return "suspect"
    return "ok"


def scan_file(path):
    reqs, calls, title = [], [], None
    try:
        fh = open(path, "r", encoding="utf-8", errors="ignore")
    except Exception:
        return None
    with fh:
        for line in fh:
            # 记录若没有 type 字段（仅带 providerData）也要计入，否则格式一变就静默报「0 个会话」
            if '"type"' not in line and '"providerData"' not in line:
                continue
            try:
                o = json.loads(line)
            except Exception:
                continue
            if title is None:
                title = pick_title(o)
            g = grab(o)
            if g:
                reqs.append(g)
            if o.get("type") == "function_call_result":
                nm = o.get("name") or "?"
                calls.append((nm, verdict(o, nm)))
    return {"title": title or "(无标题)", "reqs": reqs, "calls": calls}


def collect(a):
    files = []
    subs = os.listdir(a.projects)
    has_subdir = any(os.path.isdir(os.path.join(a.projects, x)) for x in subs)
    if has_subdir:
        for ws in sorted(subs):
            d = os.path.join(a.projects, ws)
            if not os.path.isdir(d):
                continue
            if a.workspace and a.workspace.lower() not in ws.lower():
                continue
            for root, _dirs, fs in os.walk(d):
                for f in sorted(fs):
                    if f.endswith(".jsonl") and (not a.session or f.startswith(a.session)):
                        files.append((ws, os.path.join(root, f), "subagents" in root.replace("\\", "/")))
    else:
        for f in sorted(subs):
            if f.endswith(".jsonl") and (not a.session or f.startswith(a.session)):
                files.append((os.path.basename(a.projects.rstrip("\\/")), os.path.join(a.projects, f), False))

    sessions, ws_first = [], collections.defaultdict(list)
    tot_in = tot_out = tot_ch = n_req = n_sub = 0

    for ws, path, is_sub in files:
        s = scan_file(path)
        if s is None:
            continue
        if is_sub:
            n_sub += 1
        tot_in += sum(r["it"] for r in s["reqs"])
        tot_out += sum(r["ot"] for r in s["reqs"])
        tot_ch += sum(r["ch"] for r in s["reqs"])
        n_req += len(s["reqs"])
        if not is_sub and s["reqs"]:
            row = {"ws": ws, "file": os.path.basename(path), "title": s["title"],
                   "reqs": s["reqs"], "calls": s["calls"],
                   "in_sum": sum(r["it"] for r in s["reqs"])}
            sessions.append(row)
            ws_first[ws].append(s["reqs"][0]["it"])

    return files, sessions, ws_first, tot_in, tot_out, tot_ch, n_req, n_sub


def report(sessions, ws_first, tot_in, tot_out, tot_ch, n_req, n_sub, top, detail=None):
    base = [s["reqs"][0]["it"] for s in sessions if s["reqs"]]
    multi = [s for s in sessions if len(s["reqs"]) >= 3]
    ratio = [s["reqs"][-1]["it"] / s["reqs"][0]["it"]
             for s in sessions if len(s["reqs"]) >= 2 and s["reqs"][0]["it"] > 0]

    fails = suspect = waste = 0
    fail_sessions = collections.Counter()
    toolc = collections.Counter()
    for s in sessions:
        nf = sum(1 for c in s["calls"] if c[1] == "fail")
        ns = sum(1 for c in s["calls"] if c[1] == "suspect")
        fails += nf
        suspect += ns
        for c in s["calls"]:
            toolc[c[0]] += 1
        if nf or ns:
            fail_sessions[s["title"][:26]] = nf + ns
            waste += (nf + ns) * (s["in_sum"] / max(1, len(s["reqs"])))

    out("=" * 62)
    out(" WorkBuddy Token 成本成因诊断")
    out("=" * 62)
    out("会话文件 %d 个（其中子代理 %d 个，计入总量不计入会话数）" % (len(sessions) + n_sub, n_sub))
    out("工作空间 %d 个 / 会话 %d 个 / usage 记录 %d 条（≈请求轮次）" % (len(ws_first), len(sessions), n_req))
    out()

    out("【1】总账")
    out("  累计输入        %s token" % num(tot_in))
    out("  累计输出        %s token" % num(tot_out))
    out("  输入 : 输出      %.1f%% : %.1f%%   <- 成本在「重发上下文」，不在「生成回答」"
        % (pct(tot_in, tot_in + tot_out), pct(tot_out, tot_in + tot_out)))
    out("  缓存命中占输入   %.1f%%（按缓存价计费，实付低于上面的输入数）" % pct(tot_ch, tot_in))
    out()

    out("【2】单次请求的固定底座（各会话首轮输入）")
    if base:
        sb = sorted(base)
        out("  中位 %s   最小 %s   最大 %s" % (num(median(base)), num(sb[0]), num(sb[-1])))
    out("  -> 与你问了什么无关；问「你好」也要先付这笔钱")
    out()

    out("【3】请求次数放大器（每次工具调用 = 整段上下文重发一次）")
    if multi:
        out("  请求数 >=3 的会话 %d 个：平均 %.1f 次请求 / 会话"
            % (len(multi), statistics.mean([len(s["reqs"]) for s in multi])))
        out("  这些会话平均累计输入 %s token"
            % num(statistics.mean([s["in_sum"] for s in multi])))
    out("  单会话累计输入 TOP%d：" % top)
    for s in sorted(sessions, key=lambda x: -x["in_sum"])[:top]:
        out("    %9s  %3d 次请求  %s" % (num(s["in_sum"]), len(s["reqs"]), s["title"]))
    out()

    out("【4】会话内历史累积")
    if ratio:
        out("  末轮输入 / 首轮输入，中位 %.2f 倍（会话越长，单轮越贵）" % statistics.median(ratio))
    out()

    out("【5】疑似探索性调用（可省的部分）")
    out("  受阻调用 %d 次（状态明确失败 %d 次，其余为命令类工具输出含失败指纹）" % (fails + suspect, fails))
    if fail_sessions:
        out("  集中在这些会话：")
        for t, n in fail_sessions.most_common(5):
            out("    %2d 次  %s" % (n, t))
    if fails + suspect:
        out("  按所在会话单次请求均值估算，约多付 %s token（估算，占累计输入 %.1f%%）"
            % (num(waste), pct(waste, tot_in)))
    out("  工具调用频次 TOP6（仅参考，高频不等于浪费）：")
    for t, n in toolc.most_common(6):
        out("    %5d 次  %s" % (n, t))
    out()

    out("【6】跨空间底座排行（首轮输入中位数）")
    rows = sorted(((median(v), k) for k, v in ws_first.items()), reverse=True)
    for med, ws in rows[:top]:
        out("  %9s  %s" % (num(med), ws))
    if len(rows) > top:
        out("  ...（共 %d 个工作空间）" % len(rows))
    out()

    out("【7】判读结论")
    bmed = median(base)
    if bmed >= 40000:
        out("  - 底座偏高：每次请求固定成本约 %s token，来自客户端全局部分" % num(bmed))
        out("    （系统指令 + 工具描述 + 已装技能清单），与工作空间内容关系不大。")
        out("    杠杆最大：精简/停用不常用的技能与连接器（对所有工作空间生效）。")
    elif bmed:
        out("  - 底座约 %s token，处于较低水位。" % num(bmed))
    if multi:
        avg_req = statistics.mean([len(s["reqs"]) for s in multi])
        if avg_req >= 25:
            out("  - 请求数偏多：平均 %.0f 次/会话，是主要放大器。" % avg_req)
            out("    执行口径：环境须知先读、取数一次取全、脚本一次写对、不做多余确认。")
    if ratio and statistics.median(ratio) >= 2.0:
        out("  - 会话拖得长：末轮成本是首轮的 %.2f 倍，同类任务建议另开新会话。"
            % statistics.median(ratio))
    if fails + suspect:
        out("  - 存在失败/受阻调用 %d 次，每次都多付一整轮全量上下文。" % (fails + suspect))
    if tot_ch:
        out("  - 缓存是折扣项（命中 %.1f%%）；但改动记忆/规则文件会打断前缀缓存，该轮起全价重算。"
            % pct(tot_ch, tot_in))
    out()

    if detail:
        out("【附】会话明细：%s" % detail["title"])
        out("  请求序列（每次请求的输入 token）：")
        for i, r in enumerate(detail["reqs"], 1):
            out("    #%-3d %9s   输出 %6s" % (i, num(r["it"]), num(r["ot"])))
        if detail["calls"]:
            out("  工具调用链：")
            for nm, vd in detail["calls"]:
                out("    %-22s %s" % (nm, {"ok": "", "fail": "<- 失败", "suspect": "<- 疑似受阻"}[vd]))
        out()


def main():
    ap = argparse.ArgumentParser(description="WorkBuddy Token 成本成因诊断")
    ap.add_argument("--projects", default=os.path.join(os.path.expanduser("~"), ".workbuddy", "projects"),
                    help="会话日志目录（默认 ~/.workbuddy/projects）")
    ap.add_argument("--workspace", default=None, help="只诊断目录名含该串的工作空间")
    ap.add_argument("--session", default=None, help="只诊断文件名以该串开头的会话")
    ap.add_argument("--top", type=int, default=8)
    ap.add_argument("--json", action="store_true", help="输出 JSON 而非文本报告")
    ap.add_argument("--md", default=None, help="额外把文本报告写到该 Markdown 文件")
    ap.add_argument("--redact", action="store_true",
                    help="脱敏输出：工作空间名与会话标题替换为编号，便于分享报告")
    a = ap.parse_args()

    if not os.path.isdir(a.projects):
        print("找不到会话日志目录：%s（本机可能未使用过 WorkBuddy）" % a.projects)
        return 2

    _files, sessions, ws_first, tot_in, tot_out, tot_ch, n_req, n_sub = collect(a)

    if a.redact:
        _wmap = {}
        for _k in ws_first:
            _wmap[_k] = "工作空间 %02d" % (len(_wmap) + 1)
        _nf = {_wmap[_k]: _v for _k, _v in ws_first.items()}
        ws_first.clear()
        ws_first.update(_nf)
        for _i, _s in enumerate(sessions, 1):
            _s["title"] = "会话 %02d · %d 轮" % (_i, len(_s["reqs"]))
            _s["ws"] = _wmap.get(_s["ws"], _s["ws"])

    if a.json:
        print(json.dumps({
            "sessions": len(sessions), "requests": n_req,
            "input_tokens": tot_in, "output_tokens": tot_out, "cache_hit_tokens": tot_ch,
            "input_share_pct": round(pct(tot_in, tot_in + tot_out), 2),
            "cache_hit_pct": round(pct(tot_ch, tot_in), 2),
            "baseline_median": median([s["reqs"][0]["it"] for s in sessions if s["reqs"]]),
            "workspace_baseline": {k: median(v) for k, v in sorted(ws_first.items())},
            "top_sessions": [{"title": s["title"], "requests": len(s["reqs"]), "input_tokens": s["in_sum"]}
                             for s in sorted(sessions, key=lambda x: -x["in_sum"])[:a.top]],
        }, ensure_ascii=False, indent=2))
        return 0

    detail = None
    if a.session and sessions:
        s = max(sessions, key=lambda x: x["in_sum"])
        detail = {"title": s["title"], "reqs": s["reqs"], "calls": s["calls"]}

    report(sessions, ws_first, tot_in, tot_out, tot_ch, n_req, n_sub, a.top, detail)

    if a.md:
        try:
            with open(a.md, "w", encoding="utf-8") as f:
                f.write("```\n" + "\n".join(LINES) + "\n```\n")
            print("Markdown 报告已写入：%s" % a.md)
        except Exception as e:
            print("写 Markdown 失败：%s" % e)
    return 0


if __name__ == "__main__":
    sys.exit(main())
