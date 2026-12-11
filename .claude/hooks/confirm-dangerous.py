#!/usr/bin/env python3
"""PreToolUse hook: 위험한 Bash 명령이면 실행 전에 사용자 확인(ask)을 요구한다.

permissions.ask 패턴이 놓치는 변형(git -C . push -f, bash -c '...' 등)을
셸 토큰 단위로 검사한다. 해당 없으면 아무것도 출력하지 않고 종료해 기본 동작을 따른다.
"""
import json
import os
import re
import shlex
import sys

SEPARATORS = re.compile(r"\|\||&&|[;|&\n()]")
WRAPPERS = {"sudo", "env", "command", "nice", "nohup", "time", "xargs", "exec", "doas"}
GIT_OPTS_WITH_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}


def tokens_of(segment):
    try:
        return shlex.split(segment, posix=True)
    except ValueError:
        return segment.split()


def check_git(args):
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in GIT_OPTS_WITH_VALUE else 1
    if i >= len(args):
        return None
    sub, rest = args[i], args[i + 1:]
    if sub == "push":
        for arg in rest:
            # --force-with-lease와 브랜치 삭제(--delete)는 확인하지 않는다.
            if arg in ("--force", "--mirror") \
                    or (re.fullmatch(r"-[a-zA-Z]+", arg) and "f" in arg) \
                    or (arg.startswith("+") and len(arg) > 1):
                return "git push --force"
    if sub == "reset" and "--hard" in rest:
        return "git reset --hard"
    if sub == "clean" and not any(a in ("-n", "--dry-run") for a in rest):
        return "git clean"
    if sub in ("checkout", "restore") and "." in rest:
        return f"git {sub} . (작업 내용 폐기)"
    return None


def check_tokens(tokens, depth=0):
    for idx, tok in enumerate(tokens):
        name = os.path.basename(tok)
        if name in WRAPPERS:
            continue
        reason = check_git(tokens[idx + 1:]) if name == "git" else None
        if reason:
            return reason
        # bash -c '...', sh -c, eval "..." 처럼 문자열로 감싼 명령도 검사
        if depth < 3 and re.search(r"\s", tok):
            reason = check_command(tok, depth + 1)
            if reason:
                return reason
    return None


DB_CLIENTS = re.compile(r"(^|[\s/;&|(])(psql|mysql|mariadb|sqlite3?|sqlcmd|duckdb|clickhouse(-client)?|mongosh)(\s|$)")


def check_sql(command):
    # DB 클라이언트를 실행하는 명령만 본다. 코드 수정 중 SQL 문자열은 무시한다.
    if not DB_CLIENTS.search(command):
        return None
    text = command.upper()
    if re.search(r"\bDROP\s+(TABLE|DATABASE|SCHEMA|INDEX|VIEW|USER|ROLE)\b", text):
        return "SQL DROP"
    if re.search(r"\bTRUNCATE\b", text):
        return "SQL TRUNCATE"
    for stmt in re.split(r";", text):
        if re.search(r"\bDELETE\s+FROM\b", stmt) and not re.search(r"\bWHERE\b", stmt):
            return "WHERE 없는 DELETE"
        if re.search(r"\bUPDATE\s+\S+\s+SET\b", stmt) and not re.search(r"\bWHERE\b", stmt):
            return "WHERE 없는 UPDATE"
    return None


def check_command(command, depth=0):
    for segment in SEPARATORS.split(command):
        reason = check_tokens(tokens_of(segment), depth)
        if reason:
            return reason
    return check_sql(command) if depth == 0 else None


def main():
    try:
        data = json.load(sys.stdin)
    except Exception:
        return
    if data.get("tool_name") != "Bash":
        return
    command = (data.get("tool_input") or {}).get("command") or ""
    reason = check_command(command)
    if not reason:
        return
    json.dump({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "ask",
            "permissionDecisionReason": f"위험 작업 확인: {reason}",
        }
    }, sys.stdout, ensure_ascii=False)


if __name__ == "__main__":
    main()
