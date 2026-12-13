#!/usr/bin/env python3
"""让 Agent Window 里的标签页不被浏览器冻结（页面保活）。

Agent Window 开在后台，被其他窗口完全遮住时，里面的页面处于不可见状态，浏览器会冻结不可见的
页面；冻结后 bsk 的所有页面操作都报 “A page frame is not responding”，等待和重试都无效。
浏览器不冻结持有 Web Lock 的页面，所以在页面里一直持有一把锁即可。

页面每次重新加载（open、navigate、reload）后锁都会释放，必须重新执行一次本脚本。
会话里有几个标签页就各执行一次：锁是全站点的标签页共享的，同名锁只有一个标签页拿得到，
所以每个标签页用自己的一把锁。

  python3 bsk_keepalive.py --session <会话ID> [--tab <标签页ID>]

省略 --tab 时作用于会话当前的任务标签页。刚打开或刚导航的页面头几秒还在加载，本脚本会等到
能拿锁为止。页面已经冻结时本脚本会失败：先 bsk reload 或 bsk navigate 让页面恢复几秒钟，
紧接着执行本脚本。
"""
import argparse
import json
import subprocess
import sys
import time

JS = """(async () => {
  // 加载中的文档随时会被新文档替换，锁跟着一起丢：等 load 之后再拿。
  if (document.readyState !== 'complete') await new Promise((r) => window.addEventListener('load', r, { once: true }));
  if (!window.__bskKeepaliveName) window.__bskKeepaliveName = 'bsk-keepalive-' + Math.random().toString(36).slice(2);
  const name = window.__bskKeepaliveName;
  // 只查本标签页自己的锁：locks.query() 列出的是全站点的锁，别的标签页持有同名锁时不能算数。
  let q = await navigator.locks.query();
  if (!q.held.some((l) => l.name === name)) navigator.locks.request(name, () => new Promise(() => {})).catch(() => {});
  for (let i = 0; i < 50; i++) {
    q = await navigator.locks.query();
    if (q.held.some((l) => l.name === name)) return { held: true, name, href: location.href, visibility: document.visibilityState };
    await new Promise((r) => setTimeout(r, 20));
  }
  return { held: false, name, href: location.href, visibility: document.visibilityState };
})()"""

BUDGET, WAIT = 25, 1.5  # 秒：页面还在加载时反复重试的总时长、两次之间的间隔


def bsk(args):
    p = subprocess.run(["bsk"] + args, capture_output=True, text=True)
    try:
        payload = json.loads(p.stdout)
    except ValueError:
        payload = {"message": (p.stdout + p.stderr).strip()[:400]}
    return p.returncode, payload


def error_text(payload):
    err = payload.get("error")
    return str(err.get("text") if isinstance(err, dict) else err or payload.get("message") or "")[:200]


def keepalive(session, tab, context=None):
    """给标签页上锁。成功返回 (0, 说明)，失败返回 (1, 原因)。"""
    tab_args = ["--tab-id", str(tab)] if tab else []
    start, last = time.monotonic(), ""
    while True:
        ctx = context
        if not ctx:
            rc, payload = bsk(["cooperate", "sync", "--session", session] + tab_args + ["--json", "--max-tokens", "200"])
            ctx = payload.get("context_id")
            if rc != 0 or not ctx:
                last = error_text(payload) or f"页面快照没有返回 context_id（退出码 {rc}）"
        if ctx:
            rc, payload = bsk(["evaluate", JS, "--session", session] + tab_args + ["--context", ctx,
                               "--expect", '[{"target":"body","field":"exists","equals":true}]', "--json"])
            value = payload.get("value") or {}
            if rc == 0 and value.get("held"):
                return 0, (f"已保持页面活跃（本标签页持有 Web Lock {value.get('name')}）；页面可见性：{value.get('visibility')}\n"
                           f"  {value.get('href')}")
            last = error_text(payload) or "页面脚本没有取得锁"
            context = None  # 文档变过，这个 context 不可再用，下一轮重新 sync
        if time.monotonic() - start >= BUDGET:
            return 1, (f"{last}\n"
                       "  页面还在加载：稍后重跑本脚本。页面不响应（多半已被冻结）：先 bsk reload / bsk navigate "
                       "让它恢复几秒，然后立刻重跑本脚本。")
        time.sleep(WAIT)


def main(argv=None):
    parser = argparse.ArgumentParser(description="让 Agent Window 里的标签页不被浏览器冻结")
    parser.add_argument("--session", required=True, help="bsk 会话 ID")
    parser.add_argument("--tab", help="标签页 ID，默认为会话当前的任务标签页")
    parser.add_argument("--context", help="已有的 control context；省略时先 sync 一次")
    args = parser.parse_args(argv)
    code, text = keepalive(args.session, args.tab, args.context)
    print(text, file=sys.stdout if code == 0 else sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
