#!/usr/bin/env python3
"""在 Claude 第 N 轮完整收尾后，停止该 Claude 会话（连带其已排的下一轮定时器）。

背景：Claude 的 CronCreate 任务只存在于其进程内存，外部没有“只删定时器”的接口；
可靠做法是在本轮报告落盘、转录静默后结束该 Claude 进程。会话转录保留，
必要时 `claude --resume <session-id>` 可恢复。

“完整收尾”判定（两个条件同时满足）：
  1. round_gate 给出 completion_signal（助手本轮报告已落盘）或 next_round_scheduled
     （已排下一轮）——只有 git 提交不算，避免在轮次中途误杀；
  2. 转录 idle_seconds >= --idle（默认 60s），确保收尾工具已停。

停止顺序：`claude stop <short-id>` → SIGTERM → SIGKILL，并用 `claude agents --json`
复核会话已消失。只认 sessionId 精确匹配。

用法：
  python3 scripts/dsh/stop_claude_after_round.py --round 48 --dry-run --once
  python3 scripts/dsh/stop_claude_after_round.py --round 48
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

SESSION = "c119c2cd-457a-4ba4-bc55-8ca62a825fe8"
HERE = Path(__file__).resolve().parent


def iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def log(path: Path, message: str) -> None:
    line = f"[{iso()}] {message}"
    print(line, flush=True)
    try:
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError as exc:  # 日志失败不应阻断停止流程
        print(f"warn: cannot write log {path}: {exc}", file=sys.stderr, flush=True)


def run_gate(round_no: int) -> dict:
    try:
        proc = subprocess.run(
            [sys.executable, str(HERE / "round_gate.py"), "--round", str(round_no), "--json"],
            capture_output=True,
            text=True,
            timeout=120,
        )
    except (subprocess.SubprocessError, OSError) as exc:
        return {"ready": False, "error": f"gate failed: {exc}"}
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        return {"ready": False, "error": proc.stdout[-400:] + proc.stderr[-400:]}


def find_session(session_id: str) -> dict | None:
    try:
        proc = subprocess.run(
            ["claude", "agents", "--json"],
            capture_output=True,
            text=True,
            timeout=60,
            stdin=subprocess.DEVNULL,
        )
    except (subprocess.SubprocessError, OSError):
        return None
    if proc.returncode != 0:
        return None
    try:
        sessions = json.loads(proc.stdout or "[]")
    except json.JSONDecodeError:
        return None
    short = session_id[:8]
    for item in sessions:
        if item.get("sessionId") == session_id or item.get("id") == short:
            return item
    return None


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def wait_gone(session_id: str, pid: int | None, timeout: float) -> bool:
    """pid 已知时只认进程消失；pid 未知时才退回列表判断（避免 CLI 抖动误判）。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pid is not None:
            if not pid_alive(pid):
                return True
        elif find_session(session_id) is None:
            return True
        time.sleep(2)
    return not pid_alive(pid) if pid is not None else find_session(session_id) is None


def stop_session(
    session_id: str,
    log_path: Path,
    dry_run: bool,
    cached: dict | None = None,
) -> bool:
    item = find_session(session_id)
    if item is None and cached and cached.get("pid") and pid_alive(cached["pid"]):
        # claude agents 偶发超时/未列出时，用启动时缓存的 pid 兜底，避免误判“已停止”。
        item = dict(cached)
        log(log_path, f"claude agents 未列出会话，使用缓存 pid={item.get('pid')} 继续")
    if item is None:
        log(log_path, f"session {session_id} 已不在 claude agents 列表且无存活 pid，判定已停止")
        return True

    pid = item.get("pid")
    short = item.get("id") or session_id[:8]
    log(log_path, f"发现目标会话 id={short} pid={pid} kind={item.get('kind')} status={item.get('status')}")

    if dry_run:
        log(log_path, f"[dry-run] 将执行 claude stop {short}，失败则 SIGTERM/SIGKILL pid={pid}")
        return True

    try:
        proc = subprocess.run(
            ["claude", "stop", short],
            capture_output=True,
            text=True,
            timeout=25,
            stdin=subprocess.DEVNULL,
        )
        log(log_path, f"claude stop {short}: rc={proc.returncode} out={proc.stdout.strip()[:200]} err={proc.stderr.strip()[:200]}")
    except (subprocess.SubprocessError, OSError) as exc:
        log(log_path, f"claude stop 调用失败（继续用信号）：{exc}")

    if wait_gone(session_id, pid, 25):
        log(log_path, "会话已停止（claude stop 生效）")
        return True

    if pid is not None and pid_alive(pid):
        try:
            os.kill(pid, signal.SIGTERM)
            log(log_path, f"已发送 SIGTERM pid={pid}")
        except OSError as exc:
            log(log_path, f"SIGTERM 失败：{exc}")
        if wait_gone(session_id, pid, 12):
            log(log_path, "会话已停止（SIGTERM 生效）")
            return True

    if pid is not None and pid_alive(pid):
        try:
            os.kill(pid, signal.SIGKILL)
            log(log_path, f"已发送 SIGKILL pid={pid}")
        except OSError as exc:
            log(log_path, f"SIGKILL 失败：{exc}")
        if wait_gone(session_id, pid, 12):
            log(log_path, "会话已停止（SIGKILL 生效）")
            return True

    log(log_path, "停止失败：会话仍在运行，需要人工处理")
    return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--round", type=int, required=True)
    ap.add_argument("--session", default=SESSION)
    ap.add_argument("--poll", type=float, default=30.0, help="轮询间隔秒")
    ap.add_argument("--idle", type=float, default=60.0, help="收尾后需静默秒数")
    ap.add_argument("--max-hours", type=float, default=4.0)
    ap.add_argument("--once", action="store_true", help="只检查一次（调试）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument(
        "--log", default=str(Path(__file__).resolve().parents[2] / "docs" / "handoffs" / "claude-stop.log")
    )
    args = ap.parse_args()
    log_path = Path(args.log)

    log(log_path, f"watcher 启动：round={args.round} session={args.session} idle={args.idle}s dry_run={args.dry_run}")
    initial = find_session(args.session)
    cached = None
    if initial:
        cached = {"pid": initial.get("pid"), "id": initial.get("id")}
        log(log_path, f"启动时已定位会话：id={initial.get('id')} pid={initial.get('pid')} kind={initial.get('kind')}")
    else:
        log(log_path, "启动时 claude agents 未列出目标会话；停止时将重新查找")
    deadline = time.monotonic() + args.max_hours * 3600

    while time.monotonic() < deadline:
        gate = run_gate(args.round)
        completion = bool(gate.get("completion_signal")) or bool(gate.get("next_round_scheduled"))
        idle = gate.get("idle_seconds")
        log(
            log_path,
            f"gate ready={gate.get('ready')} completion={gate.get('completion_signal')} "
            f"next_scheduled={gate.get('next_round_scheduled')} idle={idle} head={gate.get('head')}",
        )

        if completion and (idle is None or idle >= args.idle):
            log(log_path, f"第 {args.round} 轮已完整收尾（idle={idle}s），开始停止 Claude 会话")
            ok = stop_session(args.session, log_path, args.dry_run, cached)
            log(log_path, "watcher 结束：stop_ok=%s" % ok)
            return 0 if ok else 1

        if args.once:
            log(log_path, "watcher --once：条件未满足，退出")
            return 10
        time.sleep(args.poll)

    log(log_path, f"watcher 超时（{args.max_hours}h）：第 {args.round} 轮未检测到完整收尾，未停止会话")
    return 3


if __name__ == "__main__":
    sys.exit(main())
