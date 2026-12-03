# -*- coding: utf-8 -*-
"""自检：用内置 fixture 跑一遍关键路径，几秒内给出「能跑 / 坏了」的结论。

    python scripts/selftest.py

覆盖：正常出数、空目录、无 usage、providerData 缺字段、日期格式错、
价格表无效、目标文件不覆盖、--force 覆盖。全部通过时退出码 0。
不依赖本机会话日志，可在任何机器上跑。
"""
import json, os, subprocess, sys, tempfile, shutil

HERE = os.path.dirname(os.path.abspath(__file__))
GEN = os.path.join(HERE, 'gen_dashboard.py')
PY = sys.executable
TS = '2026-12-01T10:%02d:00.000Z'


def _w(path, lines):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as fh:
        for o in lines:
            fh.write(json.dumps(o, ensure_ascii=False) + '\n')


def make_fixtures(root):
    ws = os.path.join(root, 'proj', 'ws-a')
    recs = [{"role": "user", "content": [{"type": "input_text",
             "text": "<user_query>自检用例会话</user_query>"}],
             "cwd": "E:/demo/自检空间", "timestamp": TS % 10}]
    for i in range(3):
        recs.append({"cwd": "E:/demo/自检空间", "sessionId": "aaaa1111",
                     "timestamp": TS % (11 + i),
                     "providerData": {"model": "deepseek-v4.1-flash",
                                      "rawUsage": {"total_tokens": 10000,
                                                   "prompt_tokens": 9000,
                                                   "completion_tokens": 1000,
                                                   "prompt_cache_hit_tokens": 8000}}})
    _w(os.path.join(ws, 's1.jsonl'), recs)

    os.makedirs(os.path.join(root, 'empty'), exist_ok=True)

    _w(os.path.join(root, 'nousage', 'ws-b', 's2.jsonl'),
       [{"role": "user", "content": "只有对话，没有 usage",
         "cwd": "E:/demo/x", "timestamp": TS % 10}])

    _w(os.path.join(root, 'nofield', 'ws-c', 's3.jsonl'),
       [{"cwd": "E:/demo/y", "timestamp": TS % 10,
         "providerData": {"model": "m", "note": "有 providerData 但缺 rawUsage/usage"}}])


def run(args):
    p = subprocess.run([PY, GEN] + args, capture_output=True, text=True, encoding='utf-8',
                       errors='replace')
    return p.returncode, (p.stdout or '') + (p.stderr or '')


def main():
    root = tempfile.mkdtemp(prefix='wbtok-selftest-')
    cases = []
    try:
        make_fixtures(root)
        out = os.path.join(root, 'out')

        code, txt = run(['--projects', os.path.join(root, 'proj'), '--out', os.path.join(out, 'ok.html')])
        ok = code == 0 and os.path.isfile(os.path.join(out, 'ok.html'))
        detail = 'exit=%d' % code
        if ok:
            with open(os.path.join(out, 'ok.html'), encoding='utf-8') as fh:
                body = fh.read()
            if '自检用例会话' not in body:
                ok, detail = False, '产物里没有会话标题'
            elif '"sess":[{"w"' not in body:
                ok, detail = False, '产物里没有 sess 数据'
        cases.append(('正常数据出看板', ok, detail))

        code, _ = run(['--projects', os.path.join(root, 'empty'), '--out', os.path.join(out, 'e.html')])
        cases.append(('空目录报错退出 2', code == 2, 'exit=%d' % code))

        code, _ = run(['--projects', os.path.join(root, 'nousage'), '--out', os.path.join(out, 'n.html')])
        cases.append(('无 usage 报错退出 3', code == 3, 'exit=%d' % code))

        code, _ = run(['--projects', os.path.join(root, 'nofield'), '--out', os.path.join(out, 'f.html')])
        cases.append(('providerData 缺字段退出 3', code == 3, 'exit=%d' % code))

        code, _ = run(['--projects', os.path.join(root, 'proj'), '--from', '2026/12/01',
                       '--out', os.path.join(out, 'd.html')])
        cases.append(('日期格式错退出 2', code == 2, 'exit=%d' % code))

        bad = os.path.join(root, 'price.json')
        with open(bad, 'w', encoding='utf-8') as fh:
            json.dump({'x': 1}, fh)
        code, _ = run(['--projects', os.path.join(root, 'proj'), '--price', bad,
                       '--out', os.path.join(out, 'p.html')])
        cases.append(('价格表无效退出 2', code == 2, 'exit=%d' % code))

        tgt = os.path.join(out, 'same.html')
        run(['--projects', os.path.join(root, 'proj'), '--out', tgt])
        code, txt = run(['--projects', os.path.join(root, 'proj'), '--out', tgt])
        kept = os.path.isfile(os.path.join(out, 'same-2.html'))
        cases.append(('默认不覆盖(另存 -2)', code == 0 and kept, 'exit=%d 生成 -2=%s' % (code, kept)))

        code, _ = run(['--projects', os.path.join(root, 'proj'), '--out', tgt, '--force'])
        again = os.path.isfile(os.path.join(out, 'same-3.html'))
        cases.append(('--force 覆盖不另存', code == 0 and not again, 'exit=%d 未产生 -3=%s' % (code, not again)))

        code, txt = run(['--projects', os.path.join(root, 'proj'), '--dump-topics',
                         os.path.join(out, 'list.json')])
        ok = code == 0 and os.path.isfile(os.path.join(out, 'list.json'))
        if ok:
            with open(os.path.join(out, 'list.json'), encoding='utf-8') as fh:
                data = json.load(fh)
            ok = data['sessions'][0]['id'] == 'aaaa1111'
        cases.append(('导出主题清单', ok, 'exit=%d' % code))

        code, _ = run(['--projects', os.path.join(root, 'proj'), '--redact',
                       '--out', os.path.join(out, 'r.html')])
        red = os.path.join(out, 'r.html')
        ok = code == 0 and os.path.isfile(red)
        if ok:
            with open(red, encoding='utf-8') as fh:
                ok = '自检空间' not in fh.read()
        cases.append(('脱敏不含真实空间名', ok, 'exit=%d' % code))
    finally:
        shutil.rmtree(root, ignore_errors=True)

    bad = [c for c in cases if not c[1]]
    for name, ok, detail in cases:
        print(('PASS  ' if ok else 'FAIL  ') + name + ('' if ok else '  ← ' + detail))
    print('-' * 46)
    print('%d/%d 通过' % (len(cases) - len(bad), len(cases)))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
