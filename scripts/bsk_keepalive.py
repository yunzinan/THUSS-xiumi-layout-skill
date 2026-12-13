#!/usr/bin/env python3
"""让 Agent Window 里的标签页不被浏览器冻结（页面保活）。

Agent Window 开在后台，被其他窗口完全遮住时，里面的页面处于不可见状态，浏览器会冻结不可见的
页面；冻结后 bsk 的所有页面操作都报 “A page frame is not responding”，等待和重试都无效。
浏览器不冻结持有 Web Lock 的页面，所以在页面里一直持有一把锁即可。

页面每次重新加载（open、navigate、reload）后锁都会释放，必须重新执行一次本脚本：

  python3 bsk_keepalive.py --session <会话ID> [--tab <标签页ID>]

省略 --tab 时作用于会话当前的任务标签页。页面已经冻结时本脚本会失败：先 bsk reload 或
bsk navigate 让页面恢复几秒钟，紧接着执行本脚本。
"""
import argparse
import json
import subprocess
import sys

JS = """(async () => {
  if (!window.__bskKeepalive) {
    window.__bskKeepalive = true;
    navigator.locks.request('bsk-keepalive', () => new Promise(() => {})).catch(() => {});
  }
  for (let i = 0; i < 50; i++) {
    const q = await navigator.locks.query();
    if (q.held.some((l) => l.name === 'bsk-keepalive')) return { held: true, visibility: document.visibilityState };
    await new Promise((r) => setTimeout(r, 20));
  }
  return { held: false, visibility: document.visibilityState };
})()"""


def bsk(args):
    p = subprocess.run(["bsk"] + args, capture_output=True, text=True)
    try:
        payload = json.loads(p.stdout)
    except ValueError:
        payload = {"message": (p.stdout + p.stderr).strip()[:400]}
    return p.returncode, payload


def main(argv=None):
    parser = argparse.ArgumentParser(description="让 Agent Window 里的标签页不被浏览器冻结")
    parser.add_argument("--session", required=True, help="bsk 会话 ID")
    parser.add_argument("--tab", help="标签页 ID，默认为会话当前的任务标签页")
    parser.add_argument("--context", help="已有的 control context；省略时先 sync 一次")
    args = parser.parse_args(argv)
    tab = ["--tab-id", args.tab] if args.tab else []
    ctx = args.context
    if not ctx:
        rc, payload = bsk(["cooperate", "sync", "--session", args.session] + tab + ["--json", "--max-tokens", "200"])
        ctx = payload.get("context_id")
        if rc != 0 or not ctx:
            err = (payload.get("error") or {})
            print(f"失败：页面不响应或没有控制权：{str(err.get('text') or payload.get('message'))[:200]}\n"
                  "      先 bsk reload / bsk navigate 让页面恢复，然后立刻重跑本脚本。", file=sys.stderr)
            return 1
    rc, payload = bsk(["evaluate", JS, "--session", args.session] + tab + ["--context", ctx,
                       "--expect", '[{"target":"body","field":"exists","equals":true}]', "--json"])
    value = payload.get("value") or {}
    if rc != 0 or not value.get("held"):
        err = payload.get("error") or {}
        print(f"失败：没能取得锁：{str(err.get('text') or payload.get('message'))[:200]}", file=sys.stderr)
        return 1
    print(f"已保持页面活跃（持有 Web Lock）；页面可见性：{value.get('visibility')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
