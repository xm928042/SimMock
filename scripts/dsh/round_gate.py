#!/usr/bin/env python3
"""机械门控：判断 Claude Code 源会话是否已完成指定轮次。

用途：DSH 接管 Claude 的审计循环时，**不要**让 LLM 去读 45MB 转录猜进度；
由本脚本做零 token 的确定性判断，退出码 0=就绪、10=未就绪、2=输入错误。

判定信号（任一命中即 ready）：
  1. git log 最近 30 条提交的主题包含「第 N 轮」；
  2. 转录尾部存在助手文本同时包含「第 N 轮」与完成词（闭环完成/全清/零发现等）；
  3. 转录尾部存在第 N+1 轮的 CronCreate 提示（说明第 N 轮已收尾并排了下一轮）。

用法：
  python3 scripts/dsh/round_gate.py --round 48
  python3 scripts/dsh/round_gate.py --round 48 --json
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_SESSION = "c119c2cd-457a-4ba4-bc55-8ca62a825fe8"
EMPTY = "-"


def transcript_path(repo: Path, session: str) -> Path:
    slug = repo.as_posix().replace("/", "-")
    return Path.home() / ".claude" / "projects" / slug / f"{session}.jsonl"


def iter_tail(path: Path, tail_bytes: int):
    size = path.stat().st_size
    with path.open("rb") as fh:
        if size > tail_bytes:
            fh.seek(size - tail_bytes)
            fh.readline()  # 丢弃被截断的首行
        yield from fh


def block_text(content) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(
        part.get("text", "")
        for part in content
        if isinstance(part, dict) and part.get("type") == "text"
    )


def scan_transcript(path: Path, round_no: int, tail_bytes: int) -> dict:
    # 只认「以第 N 轮开头的本轮报告」，避免把第 N-1 轮报告里的
    # “第 N 轮定在 09:37 / 若全清”误判成第 N 轮已完成。
    done_heads = [
        re.compile(rf"^\s*第\s*{round_no}\s*轮\s*(审计)?\s*(闭环)?\s*完成"),
        re.compile(
            rf"^\s*第\s*{round_no}\s*轮[：:]?[^\n]{{0,60}}"
            rf"(全清|零发现|无\s*P[0-2]|未发现\s*P[0-2]|零\s*P[0-2])"
        ),
        re.compile(
            rf"^\s*第\s*{round_no}\s*轮[^\n]{{0,60}}计数\s*(归)?\s*1"
        ),
    ]
    next_start = re.compile(rf"开始第\s*{round_no + 1}\s*轮")
    result = {
        "completion_text": None,
        "completion_at": None,
        "next_round_scheduled": False,
        "last_event_at": None,
    }
    if not path.exists():
        return result
    for raw in iter_tail(path, tail_bytes):
        try:
            rec = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        ts = rec.get("timestamp")
        if ts:
            result["last_event_at"] = ts
        if rec.get("type") == "assistant":
            text = block_text(rec.get("message", {}).get("content"))
            if text and any(pat.search(text) for pat in done_heads):
                result["completion_text"] = text[:400]
                result["completion_at"] = ts
            for part in rec.get("message", {}).get("content") or []:
                if (
                    isinstance(part, dict)
                    and part.get("type") == "tool_use"
                    and part.get("name") == "CronCreate"
                    and next_start.search(
                        json.dumps(part.get("input", {}), ensure_ascii=False)
                    )
                ):
                    result["next_round_scheduled"] = True
    return result


def git_info(repo: Path, round_no: int) -> dict:
    def run(*args: str) -> str:
        try:
            return subprocess.run(
                ["git", "-C", str(repo), *args],
                check=True, capture_output=True, text=True, timeout=10,
            ).stdout.strip()
        except (subprocess.SubprocessError, OSError):
            return ""

    head = run("rev-parse", "--short", "HEAD") or EMPTY
    subject = run("log", "-1", "--format=%s") or EMPTY
    history = run("log", "-30", "--format=%s")
    round_commit = next(
        (line for line in history.splitlines() if f"第 {round_no} 轮" in line or f"第{round_no}轮" in line),
        None,
    )
    return {"head": head, "subject": subject, "round_commit": round_commit}


def iso_now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--round", type=int, required=True, help="待确认完成的轮次号")
    ap.add_argument("--repo", default=str(Path(__file__).resolve().parents[2]))
    ap.add_argument("--session", default=DEFAULT_SESSION)
    ap.add_argument("--tail-mb", type=float, default=4.0)
    ap.add_argument("--stall-min", type=float, default=20.0)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    repo = Path(args.repo).resolve()
    if not (repo / ".git").exists():
        print(f"error: not a git repo: {repo}", file=sys.stderr)
        return 2

    tp = transcript_path(repo, args.session)
    git = git_info(repo, args.round)
    tail = scan_transcript(tp, args.round, int(args.tail_mb * 1024 * 1024))

    reasons: list[str] = []
    if git["round_commit"]:
        reasons.append(f"git commit: {git['round_commit']}")
    if tail["completion_text"]:
        reasons.append(f"transcript completion @ {tail['completion_at']}")
    if tail["next_round_scheduled"]:
        reasons.append(f"transcript already scheduled 第 {args.round + 1} 轮")

    last_event = parse_iso(tail["last_event_at"])
    mtime = datetime.fromtimestamp(tp.stat().st_mtime, tz=timezone.utc) if tp.exists() else None
    reference = last_event or mtime
    idle_s = (
        int((datetime.now(timezone.utc) - reference).total_seconds())
        if reference else None
    )
    ready = bool(reasons)

    report = {
        "ready": ready,
        "round": args.round,
        "reasons": reasons,
        "completion_signal": bool(tail["completion_text"]),
        "next_round_scheduled": tail["next_round_scheduled"],
        "head": git["head"],
        "head_subject": git["subject"],
        "round_commit": git["round_commit"],
        "repo": str(repo),
        "transcript": str(tp),
        "transcript_exists": tp.exists(),
        "transcript_mtime": mtime.isoformat(timespec="seconds") if mtime else None,
        "last_event_at": tail["last_event_at"],
        "idle_seconds": idle_s,
        "stalled": bool(idle_s is not None and idle_s > args.stall_min * 60),
        "checked_at": iso_now(),
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        state = "READY" if ready else "NOT_READY"
        detail = "; ".join(reasons) if reasons else "no completion signal"
        print(f"{state} round={args.round} head={git['head']} ({detail})")
    return 0 if ready else 10


if __name__ == "__main__":
    sys.exit(main())
