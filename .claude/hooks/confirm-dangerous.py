#!/usr/bin/env python3
"""PreToolUse hook: 위험한 Bash 명령이면 실행 전에 사용자 확인(ask)을 요구한다.

permissions.ask 패턴이 놓치는 변형(rm -r -f, git -C . push -f, bash -c '...' 등)을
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


# 지워도 다시 생기는 빌드/테스트 산출물과 임시 경로는 확인 없이 지운다.
DISPOSABLE_DIRS = {
    "build", "dist", "out", "target", "coverage", "node_modules", ".svelte-kit",
    ".gradle", "test-results", "playwright-report", "__pycache__", ".pytest_cache",
}
TEMP_MARKERS = ("/tmp/", "/private/tmp/", "/var/folders/", "$TMPDIR", "${TMPDIR", "scratchpad")


def is_disposable(path):
    if any(m in path for m in TEMP_MARKERS):
        return True
    name = path.rstrip("/").split("/")[-1]
    # Claude가 실험용으로 잠깐 만드는 scratch/probe 폴더
    return name in DISPOSABLE_DIRS or bool(re.search(r"scratch|probe", name, re.I))


def check_rm(args):
    recursive = False
    targets = []
    end_of_opts = False
    for arg in args:
        if not end_of_opts and arg == "--":
            end_of_opts = True
        elif not end_of_opts and arg == "--recursive":
            recursive = True
        elif not end_of_opts and arg.startswith("-") and not arg.startswith("--"):
            recursive |= bool(set(arg[1:]) & set("rR"))
        elif not end_of_opts and arg.startswith("--"):
            continue
        else:
            targets.append(arg)
    # 단일 파일 삭제(rm, rm -f)는 묻지 않고, 재귀 삭제만 확인한다.
    if not recursive:
        return None
    if targets and all(is_disposable(t) for t in targets):
        return None
    return "rm 재귀 삭제"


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


ASSIGNMENT = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.S)
VARIABLE = re.compile(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?")


def expand(arg, env):
    # 같은 명령 안에서 대입한 변수(D=/tmp/x; rm -rf $D/y)만 풀어 쓴다. 모르는 변수는 그대로 둔다.
    return VARIABLE.sub(lambda m: env.get(m.group(1), m.group(0)), arg)


def check_tokens(tokens, depth=0, env=None):
    env = {} if env is None else env
    for idx, tok in enumerate(tokens):
        name = os.path.basename(tok)
        assignment = ASSIGNMENT.match(tok) if idx == 0 or ASSIGNMENT.match(tokens[idx - 1] or "") else None
        if assignment:
            if env.get(assignment.group(1)) != "/tmp/mktemp":
                env[assignment.group(1)] = expand(assignment.group(2), env)
            continue
        if name in WRAPPERS:
            continue
        if name == "rm" and not (idx > 0 and os.path.basename(tokens[idx - 1]) == "git"):
            reason = check_rm([expand(a, env) for a in tokens[idx + 1:]])
        elif name == "git":
            reason = check_git(tokens[idx + 1:])
        else:
            reason = None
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
    # T=$(mktemp -d) 처럼 mktemp로 만든 경로를 담은 변수는 임시 경로로 본다.
    env = {m.group(1): "/tmp/mktemp" for m in re.finditer(r"\b([A-Za-z_][A-Za-z0-9_]*)=[\"']?\$\(mktemp\b", command)}
    for segment in SEPARATORS.split(command):
        reason = check_tokens(tokens_of(segment), depth, env)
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
