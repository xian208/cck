"""Fake HOME tree and fake claude executable for cck tests.

Shapes mirror a real Claude Code 2.1.337 install (no real data copied).

Layout created by build():

    <root>/
      home/                         -> $HOME
        .claude.json                projects, pluginUsage, skillUsage
        .claude/settings.json       user layer (enabledPlugins, skillOverrides)
        .claude/settings.local.json local layer of the home "project"
        .claude/sessions/4242.json  interactive session (in agents)
        .claude/sessions/5151.json  stale session file (NOT in agents)
        .claude/projects/<enc>/...  transcripts (*.jsonl) and memory/ dirs
        .claude/skills/             user skill (symlink), .trash/, synced/
        .claude/plugins/cache/...   marketplace plugin installPaths
        .claude/plugins/synced/...  synced plugin installPath
        .claude/plugins/installed_plugins.json, known_marketplaces.json
        .claude/plugins/marketplaces/<MKT>/  snapshot copy (.gcs-sha, marketplace.json,
                                    plugins/*/.claude-plugin/plugin.json)
        .claude/plugins/marketplaces/<GIT_MKT>/  git copy (.git HEAD, packed-refs, logs)
        .local/share/claude/versions/2.1.337  fake Claude Code executable (bundled skills)
        .local/share/claude-skills/react-best-practices/SKILL.md (symlink target)
        service/hub-store-server/.claude/settings.json + settings.local.json
        service/hub-store-runner/.claude/   (empty, like the real machine)
      bin/claude                    fake claude (python), logs argv
      fake-claude-data.json         canned outputs
      claude-argv.log               one JSON line per invocation: {"argv", "cwd"}

Fake claude env knobs: FAKE_CLAUDE_MODE = "<mode>" or "<mode>:<argv prefix>"
(e.g. "timeout:agents", "garbage:plugin list", "fail"), mode is one of
timeout (sleeps 60 s), fail (exit 1), garbage (prints non-JSON, exit 0).
FAKE_CLAUDE_DETAILS_DELAY = seconds to sleep before answering "plugin details".
FAKE_CLAUDE_FAIL_CWD = a directory in which every call exits 1.
"-p --no-session-persistence --output-format stream-json --verbose --settings
'{"disableAllHooks": true}' /context" prints CONTEXT_STREAM (stream-json lines) and, like the real one, creates
the empty ~/.claude/projects/<encoded cwd>/memory dir (and its parent).
"purge <path> --yes" removes projects/<encoded path> and those of the
projects under <path> (as the real one does), the file-history of their
sessions and their entries in .claude.json, inside the fake HOME.
"""

import contextlib
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile

MKT = "claude-plugins-official"
SYNC_ID = "9c9c2302-0000-4000-8000-00000000aaaa_a79b2b82-0000-4000-8000-00000000bbbb"
CC_VERSION = "2.1.337"
INDEX_UPDATED = "2026-12-07T17:18:49.253Z"   # known_marketplaces.json lastUpdated
MKT_SHA = "99f40fddc9a3945daac1137a3298822f86c09861"   # .gcs-sha of the MKT copy
OLD_SHA = "a7ba5b93db0c7c8d17f3f1d25853adca79598a1a"   # older marketplace commit
SP_SHA = "22f0b463e7a5e579904dd6211a520321035526f7"    # superpowers source commit
GIT_MKT = "knowledge-work-plugins"                     # git marketplace, no plugin installed
GIT_SHA = "33d3dea41a341b341d4f5da2e8801ae0c89be2b8"
GIT_LOG_TIME = 1792865697                               # 2026-10-24T18:14:57Z
# Expected (latest, status) from the local marketplace copy.
EXPECTED_LATEST = {
    "superpowers@claude-plugins-official": ("7.0.2", "current"),     # url source, sha matches
    "frontend-design@claude-plugins-official": ("1.2.0", "outdated"),  # plugin.json 1.2.0
    "pyright-lsp@claude-plugins-official": ("1.0.0", "current"),     # plugin.json == entry
    "lua-lsp@claude-plugins-official": ("1.0.0", "current"),         # found via renames
    "context7@claude-plugins-official": ("99f40fddc9a3", "current"),  # hash version
}
# Bundled skills in the fake executable: name -> description in skill_listing.
BUNDLED = {"simplify": "Review the changed code for reuse, simplification, efficiency.",
           "loop": "Run a prompt or slash command on a recurring interval."}

SUPERPOWERS = "superpowers@" + MKT
FRONTEND = "frontend-design@" + MKT
PYRIGHT = "pyright-lsp@" + MKT
LUA = "lua-lsp@" + MKT
CONTEXT7 = "context7@" + MKT
GHOST = "ghost-plugin@" + MKT          # enabled in user settings, not installed
LEARNING_KIT = "learning-kit@synced"
EASEL = "cc-plugin-easel@builtin"
AUTHORING = "cc-plugin-plugin-authoring@builtin"
YSK = "cc-plugin-you-should-know@builtin"  # builtin, enabled False
INSTALLED_IDS = [SUPERPOWERS, FRONTEND, PYRIGHT, LUA, CONTEXT7,
                 LEARNING_KIT, EASEL, AUTHORING, YSK]

SID_HOME = "7a1c0de2-0000-4000-8000-000000000001"   # interactive, cwd = HOME, pid 4242
SID_BG = "dd3e603b-0000-4000-8000-000000000002"     # background, cwd = server, blocked
SID_STALE = "5151aaaa-0000-4000-8000-000000000003"  # only in sessions/5151.json
SID_OLD = "0ld0ld00-0000-4000-8000-000000000004"    # old transcript at HOME, no session

# Skill names exactly as they appear in skill_listing.
PLUGIN_SKILLS = {
    SUPERPOWERS: ["superpowers:brainstorming", "superpowers:writing-plans"],
    FRONTEND: ["frontend-design:frontend-design"],
    PYRIGHT: [], LUA: [], CONTEXT7: [],
    LEARNING_KIT: ["learning-kit:hint-ladder", "learning-kit:learn-topic"],
}
USER_SKILLS = ["vercel-react-best-practices"]
SYNCED_SKILLS = ["anthropic-skills:docs", "anthropic-skills:pdf"]
SYNCED_SOURCES = {   # manifest.json source and updatedAt (noon UTC: one date in most zones)
    "docs": ("anthropic-example", "2026-09-14T12:00:20.360987Z"),
    "pdf": ("anthropic", "2026-12-02T12:00:20.360987Z")}

USER_SKILL_OVERRIDES = {"superpowers:writing-plans": "off",
                        "pdf": "name-only"}  # synced: bare name
# Plugin skills ignore skillOverrides (observed with 2.1.337); bundled and
# user skills follow local > project > user by plain name.
SERVER_PROJECT_OVERRIDES = {"frontend-design:frontend-design": "user-invocable-only",
                            "simplify": "off"}
SERVER_LOCAL_OVERRIDES = {"brainstorming": "off"}  # plugin skill: ignored
HOME_LOCAL_OVERRIDES = {"simplify": "user-invocable-only"}

# Final loaded skill lists (last isInitial record + later deltas).
LOADED = {
    SID_HOME: ["vercel-react-best-practices", "superpowers:brainstorming",
               "superpowers:writing-plans", "frontend-design:frontend-design",
               "anthropic-skills:docs", "plugin-authoring", "simplify",
               "learning-kit:hint-ladder"],
    SID_BG: ["vercel-react-best-practices", "superpowers:brainstorming",
             "superpowers:writing-plans", "frontend-design:frontend-design",
             "anthropic-skills:docs", "anthropic-skills:pdf",
             "learning-kit:hint-ladder", "learning-kit:learn-topic", "simplify"],
}
# Agents (subagent types). Plugin agents are "<plugin>:<frontmatter name>";
# user and project agents use the bare frontmatter name; a file without
# frontmatter is not an agent (live test, 2.1.339). No base transcript has
# an agent_listing_delta record: tests append them (agent_delta).
PLUGIN_AGENTS = {SUPERPOWERS: {"reviewer.md": "code-reviewer"},
                 FRONTEND: {"fd.md": "fd-reviewer"}}
USER_AGENTS = {"helper.md": "my-helper"}
BUILTIN_AGENTS = ["Explore", "general-purpose", "Plan"]
# invoked_skills attachments (skills the session actually ran).
INVOKED = {SID_HOME: ["superpowers:brainstorming", "vercel-react-best-practices"]}
# Hooks. User settings: Stop and Notification run NTFY_CMD. superpowers
# (on everywhere) hooks SessionStart; frontend-design (off in the server
# project) hooks PostToolUse. SID_HOME's transcript has HOOK_RUNS
# hook_success records of the superpowers hook (durationMs) whose output
# holds HOOK_SECRET, plus one of an account-synced hook cck does not list.
NTFY_CMD = "node /x/claude-ntfy.js --k=v"
SP_HOOK_CMD = '"${CLAUDE_PLUGIN_ROOT}/hooks/run-hook.cmd" session-start'
SP_HOOK_MATCHER = "startup|clear|compact"
FD_HOOK_CMD = 'bash "${CLAUDE_PLUGIN_ROOT}/hooks/fd-check.sh"'
HOOK_RUNS = [30, 40, 56]
HOOK_SECRET = "SECRET-hook-output-7f3a"
USER_HOOKS = {
    "Stop": [{"hooks": [{"type": "command", "command": NTFY_CMD, "timeout": 10}]}],
    "Notification": [{"hooks": [{"type": "command", "command": NTFY_CMD, "timeout": 10}]}],
}
# Last deferred_tools_delta per transcript.
MCP = {SID_HOME: {"pending": [], "failed": []},
       SID_BG: {"pending": ["playwright"], "failed": ["context7"]}}
# MCP overview. ~/.claude/mcp-needs-auth-cache.json: server key -> ms
# (design is not installed: its key must not make a row). The server
# project has a local server (~/.claude.json) and a .mcp.json with one
# approved, one rejected and one unanswered server; a user-scope server
# sits at the top of ~/.claude.json. SID_HOME's mcp_instructions_delta
# names a claude.ai connector and easel (its instruction text holds
# MCP_SECRET); SID_BG lists a tool of the local server. .credentials.json
# exists and must never be opened.
MCP_AUTH = {"plugin:context7:context7": 1796000000000, "plugin:design:figma": 1795000000000}
MCP_AUTH_DATE = "2026-11-30"   # date of 1796000000000 ms (UTC)
MCP_LOCAL = "local-db"
MCP_JSON = {"pg": {"command": "pg-mcp"}, "redis": {"command": "redis-mcp"},
            "newdb": {"command": "newdb-mcp"}}
MCP_JSON_ENABLED, MCP_JSON_DISABLED = ["pg"], ["redis"]
MCP_USER = "notes"
MCP_INSTRUCTIONS = ["claude.ai Notion", "easel"]
MCP_SECRET = "SECRET-mcp-instructions-5b1c"
CRED_SECRET = "SECRET-credentials-9e0d"

# Hand-computed plugin marks from the three settings layers: (mark, src).
# GHOST is omitted on purpose (not installed; resolver decides).
_RO_BUILTIN = ("=", "builtin")
_RO_ACCT = ("=", "account")
_RO_BUILTIN_OFF = ("-", "builtin")   # read-only and off (plugin list enabled: false)
EXPECTED_MARKS = {
    "home": {SUPERPOWERS: ("G", "user"), FRONTEND: ("G", "user"),
             CONTEXT7: (" ", "local"), PYRIGHT: (" ", "user"), LUA: (" ", "user"),
             LEARNING_KIT: _RO_ACCT, EASEL: _RO_BUILTIN, AUTHORING: _RO_BUILTIN,
             YSK: _RO_BUILTIN_OFF},
    "server": {SUPERPOWERS: ("G", "user"), FRONTEND: ("x", "local"),
               CONTEXT7: ("G", "user"), PYRIGHT: ("P", "project"), LUA: (" ", "user"),
               LEARNING_KIT: _RO_ACCT, EASEL: _RO_BUILTIN, AUTHORING: _RO_BUILTIN,
               YSK: _RO_BUILTIN_OFF},
    "runner": {SUPERPOWERS: ("G", "user"), FRONTEND: ("G", "user"),
               CONTEXT7: ("G", "user"), PYRIGHT: (" ", "user"), LUA: (" ", "user"),
               LEARNING_KIT: _RO_ACCT, EASEL: _RO_BUILTIN, AUTHORING: _RO_BUILTIN,
               YSK: _RO_BUILTIN_OFF},
}

DESCRIPTIONS = {
    "brainstorming": "You MUST use this before any creative work.",
    "writing-plans": "Use when you have a spec or requirements for a multi-step task.",
    "frontend-design": "Guidance for distinctive, intentional visual design.",
    "hint-ladder": "Coach the learner through a homework problem with graded hints.",
    "learn-topic": "Teach or explain any concept so it sticks.",
    "vercel-react-best-practices": "React and Next.js performance optimization guidelines.",
    "docs": "Editable docs people share and comment on.",
    "pdf": "Use this skill whenever the user wants to do anything with PDF files.",
    "old-skill": "A trashed skill that must be ignored.",
}
DESCRIPTIONS.update(BUNDLED)


# Claude Code's /context (2.1.339 stream-json shape) for the fake claude:
# the server project's context at the start. One MCP tool (notion-search)
# loads at the start; the others are deferred (a unique split: 301 is
# only notion-search). Miro is listed by init but has no tools.
CTX_TOOLS = [("mcp__plugin_context7_context7__resolve-library-id", "plugin_context7_context7", 512),
             ("mcp__plugin_context7_context7__query-docs", "plugin_context7_context7", 733),
             ("mcp__claude_ai_Notion__notion-search", "claude_ai_Notion", 301),
             ("mcp__claude_ai_Notion__notion-fetch", "claude_ai_Notion", 207)]
CTX_AGENTS = [("superpowers:code-reviewer", "plugin", 82),
              ("frontend-design:fd-reviewer", "plugin", 76)]
CTX_SKILLS = [("vercel-react-best-practices", "userSettings", None, 120),
              ("superpowers:brainstorming", "plugin", "superpowers", 80),
              ("frontend-design:frontend-design", "plugin", "frontend-design", 80),
              ("learning-kit:hint-ladder", "syncedSkills", "learning-kit", 110)]
CTX_CATEGORIES = [("System prompt", 2739, "used"), ("System tools", 2356, "used"),
                  ("MCP tools", 301, "used"), ("MCP server instructions", 120, "used"),
                  ("MCP tools (deferred)", 1452, "deferred"),
                  ("System tools (deferred)", 16023, "deferred"),
                  ("Custom agents", 158, "used"), ("Skills", 390, "used"),
                  ("Messages", 1498, "used"), ("Autocompact buffer", 33000, "buffer"),
                  ("Free space", 359438, "free")]
CTX_TOTAL, CTX_MAX = 7562, 400000
CTX_WINDOWS = {"claude-sonnet-5-5": 300000}   # the fake's window with --model


def context_stream():
    """The stdout lines of the fake /context run (stream-json)."""
    usage = {
        "model": "claude-opus-5-5", "total_tokens": CTX_TOTAL, "raw_max_tokens": CTX_MAX,
        "percentage": 2,
        "categories": [{"name": n, "tokens": t, "kind": k} for n, t, k in CTX_CATEGORIES],
        "mcp_tools": [{"name": n, "server_name": s, "tokens": t} for n, s, t in CTX_TOOLS],
        "memory_files": [],
        "agents": [{"agent_type": n, "source": s, "tokens": t} for n, s, t in CTX_AGENTS],
        "skills": [dict({"name": n, "source": s, "tokens": t},
                        **({"plugin_name": p} if p else {})) for n, s, p, t in CTX_SKILLS],
    }
    lines = [
        {"type": "system", "subtype": "hook_response", "hook_name": "SessionStart:startup",
         "output": HOOK_SECRET, "stdout": HOOK_SECRET, "exit_code": 0},
        {"type": "system", "subtype": "init", "cwd": "/x", "mcp_servers": [
            {"name": "plugin:context7:context7", "status": "connected", "source": "plugin"},
            {"name": "claude.ai Notion", "status": "connected", "source": "claudeai"},
            {"name": "claude.ai Miro", "status": "pending", "source": "claudeai"}]},
        {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "text", "text": "## Context Usage"}]}, "context_usage": usage},
        {"type": "result", "subtype": "success", "is_error": False,
         "result": "## Context Usage", "total_cost_usd": 0},
    ]
    return [json.dumps(x) for x in lines]


def encode_path(path):
    return re.sub(r"[^A-Za-z0-9]", "-", path)


# ------------------------------------------------------------------ helpers

def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def _write_json(path, data):
    _write(path, json.dumps(data, indent=2) + "\n")


def _skill_md(path, name, description, quoted=False):
    desc = '"%s"' % description if quoted else description
    _write(os.path.join(path, "SKILL.md"),
           "---\nname: %s\ndescription: %s\nlicense: MIT\n---\n\n# %s\n\nBody text.\n"
           % (name, desc, name))


def _skill_listing(names, initial, cwd, sid, n):
    content = "\n".join("- %s: %s" % (x, DESCRIPTIONS.get(x.split(":")[-1], "desc"))
                        for x in names)
    return {
        "parentUuid": "p-%d" % n, "isSidechain": False, "type": "attachment",
        "attachment": {"type": "skill_listing", "content": content,
                       "skillCount": len(names), "isInitial": initial,
                       "names": list(names), "digests": ["%016x" % i for i in range(len(names))]},
        "rendered": [{"content": "<system-reminder>\n" + content + "\n</system-reminder>"}],
        "renderedRole": "user", "uuid": "u-%d" % n,
        "timestamp": "2026-12-01T10:00:%02d.000Z" % (n % 60),
        "cwd": cwd, "sessionId": sid, "version": CC_VERSION, "userType": "external",
        "entrypoint": "cli", "gitBranch": "",
    }


def _hook_success(event, name, command, ms, cwd, sid, n):
    secret = "%s %s" % (HOOK_SECRET, name)
    return {"parentUuid": "p-%d" % n, "isSidechain": False, "type": "attachment",
            "attachment": {"type": "hook_success", "hookName": name, "toolUseID": "t-%d" % n,
                           "hookEvent": event, "content": secret, "stdout": secret,
                           "stderr": secret, "exitCode": 0, "command": command,
                           "durationMs": ms},
            "uuid": "u-%d" % n, "timestamp": "2026-12-01T10:04:%02d.000Z" % (n % 60),
            "cwd": cwd, "sessionId": sid, "version": CC_VERSION}


def _mcp_delta(pending, failed, cwd, sid, n):
    return {
        "parentUuid": "p-%d" % n, "isSidechain": False, "type": "attachment",
        "attachment": {"type": "deferred_tools_delta", "addedNames": ["Monitor"],
                       "addedLines": ["Monitor"], "removedNames": [], "wireHiddenNames": [],
                       "readdedNames": [], "pendingMcpServers": list(pending),
                       "failedMcpServers": list(failed), "surfacedNames": []},
        "uuid": "u-%d" % n, "timestamp": "2026-12-01T10:01:%02d.000Z" % (n % 60),
        "cwd": cwd, "sessionId": sid, "version": CC_VERSION,
    }


def _mcp_instructions(names, cwd, sid, n):
    return {
        "parentUuid": "p-%d" % n, "isSidechain": False, "type": "attachment",
        "attachment": {"type": "mcp_instructions_delta", "addedNames": list(names),
                       "addedBlocks": ["## %s\n%s" % (x, MCP_SECRET) for x in names],
                       "removedNames": []},
        "uuid": "u-%d" % n, "timestamp": "2026-12-01T10:01:%02d.000Z" % (n % 60),
        "cwd": cwd, "sessionId": sid, "version": CC_VERSION,
    }


def _tools_delta(names, cwd, sid, n):
    """A deferred_tools_delta without the pending / failed keys."""
    return {
        "parentUuid": "p-%d" % n, "isSidechain": False, "type": "attachment",
        "attachment": {"type": "deferred_tools_delta", "addedNames": list(names),
                       "addedLines": list(names), "removedNames": [], "readdedNames": []},
        "uuid": "u-%d" % n, "timestamp": "2026-12-01T10:01:%02d.000Z" % (n % 60),
        "cwd": cwd, "sessionId": sid, "version": CC_VERSION,
    }


def _invoked(names, cwd, sid, n):
    return {"parentUuid": "p-%d" % n, "isSidechain": False, "type": "attachment",
            "attachment": {"type": "invoked_skills", "skills": [
                {"name": x, "path": ("bundled:%s" % x) if ":" not in x else "plugin:" + x,
                 "content": "private skill body"} for x in names]},
            "uuid": "u-%d" % n, "timestamp": "2026-12-01T10:03:%02d.000Z" % (n % 60),
            "cwd": cwd, "sessionId": sid, "version": CC_VERSION}


def agent_delta(added, removed, initial, cwd, sid, n, builtin=BUILTIN_AGENTS):
    """An agent_listing_delta record (shape of 2.1.339)."""
    return {"parentUuid": "p-%d" % n, "isSidechain": False, "type": "attachment",
            "attachment": {"type": "agent_listing_delta", "addedTypes": list(added),
                           "addedLines": ["- %s: An agent. (Tools: All tools)" % x
                                          for x in added],
                           "builtInTypes": list(builtin) if initial else [],
                           "builtInPluginTypes": [], "removedTypes": list(removed),
                           "isInitial": initial, "showConcurrencyNote": True},
            "uuid": "u-%d" % n, "timestamp": "2026-12-01T10:05:%02d.000Z" % (n % 60),
            "cwd": cwd, "sessionId": sid, "version": CC_VERSION}


def append_records(path, records):
    """Append records to a transcript (keeps a truncated last line intact
    by starting on a new line)."""
    with open(path, "a", encoding="utf-8") as f:
        f.write("\n" + "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in records))


def _agent_md(path, name, description="An agent."):
    _write(path, "---\nname: %s\ndescription: %s\n---\nYou are an agent.\n"
           % (name, description))


def _message(role, text, cwd, sid, n):
    return {"parentUuid": "p-%d" % n, "isSidechain": False, "type": role,
            "message": {"role": role, "content": [{"type": "text", "text": text}]},
            "uuid": "u-%d" % n, "timestamp": "2026-12-01T10:02:%02d.000Z" % (n % 60),
            "cwd": cwd, "sessionId": sid, "version": CC_VERSION}


def _write_jsonl(path, records, tail=""):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.writelines(json.dumps(r, separators=(",", ":")) + "\n" for r in records)
        f.write(tail)


def write_big_transcript(path, size_mb, cwd, session_id):
    """Write a transcript of about size_mb MB: initial listing, filler, delta.

    Returns the expected loaded-skill list.
    """
    initial = ["superpowers:brainstorming", "vercel-react-best-practices"]
    delta = ["learning-kit:hint-ladder"]
    filler = json.dumps(_message("assistant", "x" * 8000, cwd, session_id, 7),
                        separators=(",", ":")) + "\n"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(json.dumps(_skill_listing(initial, True, cwd, session_id, 1)) + "\n")
        f.writelines(filler for _ in range(int(size_mb * 1024 * 1024 / len(filler)) + 1))
        f.write(json.dumps(_skill_listing(delta, False, cwd, session_id, 2)) + "\n")
    return initial + delta


# ------------------------------------------------------------------ details text

def _details_text(name, version, source, skills, always_on, hooks=0, mcp=0, lsp=0):
    lines = ["%s %s" % (name, version),
             "  Description: Fake %s plugin." % name,
             "  Source: %s" % source, "", "Component inventory",
             "  Skills (%d)  %s" % (len(skills), ", ".join(skills)) if skills
             else "  Skills (0)",
             "  Agents (0)",
             "  Hooks (%d)%s" % (hooks, "  SessionStart  (harness-only — no model context cost)"
                                if hooks else ""),
             "  MCP servers (%d)" % mcp,
             "  LSP servers (%d)%s" % (lsp, "  %s  (no model context cost)" % name if lsp else ""),
             "", "Projected token cost",
             "  Always-on:   ~%s tok   added to every session" % always_on]
    if skills:
        lines += ["", "Per-component (rounded)",
                  "  component                       always-on  on-invoke"]
        lines += ["  %-30s %10s %10s" % (s, "~40", "~2.1k") for s in skills]
        lines += ["", "  On-invoke cost is paid each time a skill or agent fires.",
                  "  Token counts are estimates and may differ from actual usage."]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ fake claude

FAKE_CLAUDE = r'''#!%(python)s
import json, os, sys, time
DATA = %(data)r
with open(DATA, encoding="utf-8") as f:
    d = json.load(f)
CTX_ARGV = ["-p", "--no-session-persistence", "--output-format", "stream-json",
            "--verbose", "--settings", '{"disableAllHooks": true}', "/context"]
argv = sys.argv[1:]
with open(d["log"], "a", encoding="utf-8") as f:
    f.write(json.dumps({"argv": argv, "cwd": os.getcwd(), "pid": os.getpid()}) + "\n")
delay = os.environ.get("FAKE_CLAUDE_DETAILS_DELAY")
if delay and argv[:2] == ["plugin", "details"]:
    time.sleep(float(delay))
fail_cwd = os.environ.get("FAKE_CLAUDE_FAIL_CWD")
if fail_cwd and os.path.realpath(os.getcwd()) == os.path.realpath(fail_cwd):
    sys.stderr.write("simulated failure in this directory\n")
    sys.exit(1)
mode = os.environ.get("FAKE_CLAUDE_MODE", "")
if mode:
    m, _, prefix = mode.partition(":")
    if not prefix or " ".join(argv).startswith(prefix):
        if m == "timeout":
            time.sleep(60)
        elif m == "fail":
            sys.stderr.write("simulated failure\n")
            sys.exit(1)
        elif m == "garbage":
            sys.stdout.write("this is not json {\n")
            sys.exit(0)
if argv == ["plugin", "list", "--json"]:
    out = []
    for p in d["plugin_list"]:
        p = dict(p)
        if "projectEnabled" in p:
            p["projectEnabled"] = os.path.realpath(os.getcwd()) == os.path.realpath(d["home"])
        out.append(p)
    print(json.dumps(out, indent=2))
elif len(argv) == 3 and argv[:2] == ["plugin", "details"]:
    name = argv[2].split("@")[0]
    if name in d["details"]:
        sys.stdout.write(d["details"][name])
    else:
        sys.stderr.write('Plugin "%%s" not found.\n' %% argv[2])
        sys.exit(1)
elif argv == ["agents", "--json"]:
    print(json.dumps(d["agents"], indent=1))
elif len(argv) == 6 and argv[:2] in (["plugin", "enable"], ["plugin", "disable"]) \
        and argv[3] == "--scope" and argv[5] == "--json":
    scope = argv[4]
    claude = os.path.join(d["home"], ".claude")
    path = {"user": os.path.join(claude, "settings.json"),
            "project": os.path.join(os.getcwd(), ".claude", "settings.json"),
            "local": os.path.join(os.getcwd(), ".claude", "settings.local.json")}.get(scope)
    if path is None:
        sys.stderr.write("bad scope\n")
        sys.exit(1)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    data.setdefault("enabledPlugins", {})[argv[2]] = argv[1] == "enable"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    print(json.dumps({"ok": True, "message": "%%sd %%s (%%s)" %% (argv[1], argv[2], scope)}))
elif len(argv) == 3 and argv[0] == "purge" and argv[2] == "--yes":
    # Like claude purge <path> --yes (checked with --dry-run): the
    # transcripts dir of <path> and of every project under it, the file
    # history of their sessions and their entries in ~/.claude.json.
    import re, shutil
    claude = os.path.join(d["home"], ".claude")
    target = argv[1].rstrip("/") or "/"
    def under(p):
        return isinstance(p, str) and (p == target or p.startswith(target.rstrip("/") + "/"))
    cj = os.path.join(d["home"], ".claude.json")
    try:
        with open(cj, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = None
    known = list(data.get("projects", {})) if isinstance(data, dict) else []
    pdirs = []
    proot = os.path.join(claude, "projects")
    for enc in sorted(os.listdir(proot)) if os.path.isdir(proot) else []:
        full = os.path.join(proot, enc)
        paths = [p for p in known if re.sub(r"[^A-Za-z0-9]", "-", p) == enc]
        for n in os.listdir(full):
            if n.endswith(".jsonl"):
                with open(os.path.join(full, n), encoding="utf-8") as f:
                    for line in f:
                        try:
                            cwd = json.loads(line).get("cwd")
                        except ValueError:
                            continue
                        if isinstance(cwd, str):
                            paths.append(cwd)
                            break
        if any(under(p) for p in paths):
            pdirs.append(full)
    if not pdirs:
        sys.stderr.write("No Claude Code data found for %%s\n" %% argv[1])
        sys.exit(1)
    for pdir in pdirs:
        for n in os.listdir(pdir):
            sid = n[:-6] if n.endswith(".jsonl") else n
            fh = os.path.join(claude, "file-history", sid)
            if os.path.isdir(fh):
                shutil.rmtree(fh)
        shutil.rmtree(pdir)
    gone = [p for p in known if under(p)]
    if gone:
        for p in gone:
            del data["projects"][p]
        with open(cj, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    print("Deleted Claude Code data for %%s" %% argv[1])
elif argv == CTX_ARGV or (len(argv) == 10 and argv[5] == "--model"
                          and argv[:5] + argv[7:] == CTX_ARGV):
    import re
    enc = re.sub(r"[^A-Za-z0-9]", "-", os.getcwd())
    os.makedirs(os.path.join(d["home"], ".claude", "projects", enc, "memory"), exist_ok=True)
    delay = os.environ.get("FAKE_CLAUDE_CONTEXT_DELAY")
    if delay:
        time.sleep(float(delay))
    lines = d["context_stream"]
    if len(argv) == 10:   # --model: that model, and its window (FAKE_WINDOWS)
        m = argv[6]
        lines = [x.replace('"claude-opus-5-5"', json.dumps(m)).replace(
            '"raw_max_tokens": %%d' %% d["ctx_max"], '"raw_max_tokens": %%d'
            %% d["windows"].get(m, d["ctx_max"])) for x in lines]
    print("\n".join(lines))
else:
    sys.stderr.write("fake claude: command not allowed: %%r\n" %% (argv,))
    sys.exit(2)
'''


# ------------------------------------------------------------------ builder

class FakeEnv:
    def __init__(self, root):
        self.root = root
        self.home = os.path.join(root, "home")
        self.claude_bin = os.path.join(root, "bin", "claude")
        self.data_path = os.path.join(root, "fake-claude-data.json")
        self.argv_log = os.path.join(root, "claude-argv.log")
        self.projects = {
            "home": self.home,
            "server": os.path.join(self.home, "service", "hub-store-server"),
            "runner": os.path.join(self.home, "service", "hub-store-runner"),
        }
        self.missing_project = os.path.join(self.home, "gone-project")

    def path(self, *parts):
        return os.path.join(self.home, *parts)

    def transcript(self, cwd, sid):
        return self.path(".claude", "projects", encode_path(cwd), sid + ".jsonl")

    def env(self):
        return {"HOME": self.home, "CCK_CLAUDE_BIN": self.claude_bin}

    @contextlib.contextmanager
    def patched(self, **extra):
        """Temporarily set HOME / CCK_CLAUDE_BIN (and extra vars) in os.environ."""
        keys = dict(self.env(), **extra)
        keys.setdefault("FAKE_CLAUDE_MODE", None)
        keys.setdefault("FAKE_CLAUDE_DETAILS_DELAY", None)
        keys.setdefault("FAKE_CLAUDE_FAIL_CWD", None)
        keys.setdefault("FAKE_CLAUDE_CONTEXT_DELAY", None)
        saved = {k: os.environ.get(k) for k in keys}
        try:
            for k, v in keys.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            yield self
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def argv_calls(self):
        if not os.path.exists(self.argv_log):
            return []
        with open(self.argv_log, encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]

    def snapshot(self):
        return snapshot(self.home)

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)


def snapshot(home, exclude=(".cache/cck",)):
    """Map relpath -> (kind, sha256-or-link-target, mtime_ns, size) for all
    files, dirs and symlinks under home (symlinks not followed), excluding
    the given relative prefixes."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(home):
        rel_dir = os.path.relpath(dirpath, home)
        if any(rel_dir == e or rel_dir.startswith(e + os.sep) for e in exclude):
            dirnames[:] = []
            continue
        st = os.lstat(dirpath)
        # Parents of an excluded dir (e.g. ".cache") may change mtime when
        # cck creates its cache dir; record them without mtime.
        parent_of_excluded = any(e.startswith(rel_dir + os.sep) for e in exclude)
        out[rel_dir] = ("dir", None, None if parent_of_excluded else st.st_mtime_ns, None)
        for name in dirnames + filenames:
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, home)
            st = os.lstat(full)
            if os.path.islink(full):
                out[rel] = ("link", os.readlink(full), st.st_mtime_ns, None)
            elif name in filenames:
                with open(full, "rb") as f:
                    digest = hashlib.sha256(f.read()).hexdigest()
                out[rel] = ("file", digest, st.st_mtime_ns, st.st_size)
    return out


def build(root=None):
    """Create the fake tree and return a FakeEnv. Caller must cleanup()."""
    root = root or tempfile.mkdtemp(prefix="cckfx")
    fx = FakeEnv(root)
    home, P = fx.home, fx.path
    server, runner = fx.projects["server"], fx.projects["runner"]

    # --- plugins on disk
    cache = P(".claude", "plugins", "cache", MKT)
    ip = {
        SUPERPOWERS: os.path.join(cache, "superpowers", "7.0.2"),
        FRONTEND: os.path.join(cache, "frontend-design", "1.1.1"),
        PYRIGHT: os.path.join(cache, "pyright-lsp", "1.0.0"),
        LUA: os.path.join(cache, "lua-lsp", "1.0.0"),
        CONTEXT7: os.path.join(cache, "context7", "99f40fddc9a3"),
        LEARNING_KIT: P(".claude", "plugins", "synced", SYNC_ID, "learning-kit"),
    }
    for pid, path in ip.items():
        os.makedirs(path, exist_ok=True)
        _write(os.path.join(path, "README.md"), "# %s\n" % pid)
        for full in PLUGIN_SKILLS[pid]:
            short = full.split(":")[1]
            _skill_md(os.path.join(path, "skills", short), short, DESCRIPTIONS[short],
                      quoted=(short == "brainstorming"))
    for pid, agents in PLUGIN_AGENTS.items():
        for fname, name in agents.items():
            _agent_md(os.path.join(ip[pid], "agents", fname), name)
    _write(os.path.join(ip[SUPERPOWERS], "agents", "notes.md"), "not an agent\n")
    for fname, name in USER_AGENTS.items():
        _agent_md(P(".claude", "agents", fname), name)
    _write(P(".claude", "agents", "README.md"), "no frontmatter: not an agent\n")
    _write_json(os.path.join(ip[SUPERPOWERS], "hooks", "hooks.json"), {"hooks": {
        "SessionStart": [{"matcher": SP_HOOK_MATCHER, "hooks": [
            {"type": "command", "command": SP_HOOK_CMD, "async": False}]}]}})
    _write_json(os.path.join(ip[FRONTEND], "hooks", "hooks.json"), {
        "description": "fake", "hooks": {"PostToolUse": [{"matcher": "Write", "hooks": [
            {"type": "command", "command": FD_HOOK_CMD, "timeout": 60}]}]}})
    _write_json(P(".claude", "plugins", "synced", SYNC_ID, "learning-kit.meta.json"),
                {"name": "learning-kit", "version": "0.2.2"})

    mkt_dir = P(".claude", "plugins", "marketplaces", MKT)
    git_dir = P(".claude", "plugins", "marketplaces", GIT_MKT)
    _write_json(P(".claude", "plugins", "known_marketplaces.json"), {
        MKT: {"source": {"source": "github", "repo": "anthropics/" + MKT},
              "installLocation": mkt_dir, "lastUpdated": INDEX_UPDATED},
        GIT_MKT: {"source": {"source": "github", "repo": "anthropics/" + GIT_MKT},
                  "installLocation": git_dir}})   # no lastUpdated: use .git/logs/HEAD
    _write(os.path.join(mkt_dir, ".gcs-sha"), MKT_SHA)
    _write_json(os.path.join(mkt_dir, ".claude-plugin", "marketplace.json"), {
        "name": MKT, "renames": {"lua-lsp": "lua-language", "gone": None},
        "plugins": [
            {"name": "superpowers", "source": {"source": "url", "sha": SP_SHA,
                                               "url": "https://example.invalid/sp.git"}},
            {"name": "frontend-design", "source": "./plugins/frontend-design"},
            {"name": "pyright-lsp", "version": "1.0.0", "source": "./plugins/pyright-lsp"},
            {"name": "lua-language", "version": "1.0.0", "source": "./plugins/lua-language"},
            {"name": "context7", "source": "./external_plugins/context7"},
        ]})
    _write_json(os.path.join(mkt_dir, "plugins", "frontend-design", ".claude-plugin",
                             "plugin.json"), {"name": "frontend-design", "version": "1.2.0"})
    _write_json(os.path.join(mkt_dir, "plugins", "pyright-lsp", ".claude-plugin",
                             "plugin.json"), {"name": "pyright-lsp", "version": "1.0.0"})
    _write_json(os.path.join(mkt_dir, "external_plugins", "context7", ".claude-plugin",
                             "plugin.json"), {"name": "context7"})
    _write(os.path.join(git_dir, ".git", "HEAD"), "ref: refs/heads/main\n")
    os.makedirs(os.path.join(git_dir, ".git", "refs", "heads"), exist_ok=True)
    _write(os.path.join(git_dir, ".git", "packed-refs"),
           "# pack-refs with: peeled fully-peeled sorted\n%s refs/heads/main\n" % GIT_SHA)
    _write(os.path.join(git_dir, ".git", "logs", "HEAD"),
           "%s %s Fake <f@example.invalid> %d +0800\tclone: from x\n"
           % ("0" * 40, GIT_SHA, GIT_LOG_TIME))
    _write_json(os.path.join(git_dir, ".claude-plugin", "marketplace.json"),
                {"name": GIT_MKT, "plugins": [{"name": "design", "source": "./design"}]})

    def rec(pid, version, sha):
        return [{"scope": "user", "installPath": ip[pid], "version": version,
                 "installedAt": "2026-10-24T18:14:53.185Z",
                 "lastUpdated": "2026-11-23T17:31:45.315Z", "gitCommitSha": sha}]
    _write_json(P(".claude", "plugins", "installed_plugins.json"), {"version": 2, "plugins": {
        SUPERPOWERS: rec(SUPERPOWERS, "7.0.2", SP_SHA),
        FRONTEND: rec(FRONTEND, "1.1.1", OLD_SHA),
        PYRIGHT: rec(PYRIGHT, "1.0.0", OLD_SHA),   # marketplace moved, version same
        LUA: rec(LUA, "1.0.0", OLD_SHA),
        CONTEXT7: rec(CONTEXT7, MKT_SHA[:12], MKT_SHA),
    }})

    # --- fake Claude Code executable with bundled skills (minified-JS shape)
    exe = b"\x7fELF\x02\x01" + b"\x00" * 64 + b"var a=1;"
    for name, desc in BUNDLED.items():
        exe += b'Xu({name:"%s",description:"%s"});' % (name.encode(), desc.encode())
    exe += b'{type:"prompt",name:"init",get description(){return`Init ${x}`}};' + b"\x00" * 64
    _write(P(".local", "share", "claude", "versions", CC_VERSION), "")
    with open(P(".local", "share", "claude", "versions", CC_VERSION), "wb") as f:
        f.write(exe)

    # --- user skills (symlink), trash, synced skills
    target = P(".local", "share", "claude-skills", "react-best-practices")
    _skill_md(target, "vercel-react-best-practices", DESCRIPTIONS["vercel-react-best-practices"])
    os.makedirs(P(".claude", "skills"), exist_ok=True)
    os.symlink(target, P(".claude", "skills", "vercel-react-best-practices"))
    _skill_md(P(".claude", "skills", ".trash", "old-skill"), "old-skill", DESCRIPTIONS["old-skill"])
    synced_dir = P(".claude", "skills", "synced", SYNC_ID)
    manifest = []
    for full in SYNCED_SKILLS:
        short = full.split(":")[1]
        _skill_md(os.path.join(synced_dir, short), short, DESCRIPTIONS[short], quoted=True)
        manifest.append({"skillId": short, "name": short, "description": DESCRIPTIONS[short],
                         "source": SYNCED_SOURCES[short][0], "isOwn": False,
                         "updatedAt": SYNCED_SOURCES[short][1]})
    _write_json(os.path.join(synced_dir, "manifest.json"),
                {"lastUpdated": 1796431592596, "skills": manifest})

    # --- settings layers
    _write_json(P(".claude", "settings.json"), {
        "model": "opus",
        "enabledPlugins": {SUPERPOWERS: True, FRONTEND: True, CONTEXT7: True,
                           PYRIGHT: False, LUA: False, GHOST: True},
        "skillOverrides": USER_SKILL_OVERRIDES,
        "hooks": USER_HOOKS,
        "extraKnownMarketplaces": {MKT: {"source": {"source": "github",
                                                    "repo": "anthropics/" + MKT}}},
        "theme": "dark",
    })
    _write_json(P(".claude", "settings.local.json"), {"enabledPlugins": {CONTEXT7: False},
                                                     "skillOverrides": HOME_LOCAL_OVERRIDES})
    _write_json(os.path.join(server, ".claude", "settings.json"),
                {"enabledPlugins": {PYRIGHT: True}, "skillOverrides": SERVER_PROJECT_OVERRIDES})
    _write_json(os.path.join(server, ".claude", "settings.local.json"),
                {"enabledPlugins": {FRONTEND: False}, "skillOverrides": SERVER_LOCAL_OVERRIDES})
    os.makedirs(os.path.join(runner, ".claude"), exist_ok=True)

    # --- ~/.claude.json
    def proj(sid):
        return {"allowedTools": [], "mcpContextUris": [], "mcpServers": {},
                "enabledMcpjsonServers": [], "disabledMcpjsonServers": [],
                "hasTrustDialogAccepted": True, "lastSessionId": sid}
    server_proj = dict(proj(SID_BG), mcpServers={MCP_LOCAL: {"command": "db-mcp"}},
                       enabledMcpjsonServers=list(MCP_JSON_ENABLED),
                       disabledMcpjsonServers=list(MCP_JSON_DISABLED))
    _write_json(os.path.join(home, ".claude.json"), {
        "numStartups": 24, "installMethod": "native", "userID": "fake-user-id",
        "mcpServers": {MCP_USER: {"type": "stdio", "command": "notes-mcp"}},
        "projects": {server: server_proj, runner: proj(None), home: proj(SID_HOME),
                     fx.missing_project: proj(None)},
        "pluginUsage": {
            SUPERPOWERS: {"usageCount": 48, "lastUsedAt": 1796664008969, "lastUsedNumStartups": 24},
            FRONTEND: {"usageCount": 1, "lastUsedAt": 1792993781763, "lastUsedNumStartups": 5},
            PYRIGHT: {"usageCount": 1, "lastUsedAt": 1792866203546, "lastUsedNumStartups": 1},
            LUA: {"usageCount": 0, "lastUsedAt": 1792866203546, "lastUsedNumStartups": 1},
            CONTEXT7: {"usageCount": 0, "lastUsedAt": 1792866203546, "lastUsedNumStartups": 1},
            LEARNING_KIT: {"usageCount": 1, "lastUsedAt": 1796213231169, "lastUsedNumStartups": 20},
            "cc-plugin-tips@builtin": {"usageCount": 3, "lastUsedAt": 1796213231169,
                                       "lastUsedNumStartups": 20},
        },
        "skillUsage": {
            "superpowers:brainstorming": {"usageCount": 1, "lastUsedAt": 1796664008969},
            "frontend-design:frontend-design": {"usageCount": 1, "lastUsedAt": 1792993781763},
            "simplify": {"usageCount": 1, "lastUsedAt": 1794943962901},
            "anthropic-skills:docs": {"usageCount": 1, "lastUsedAt": 1796213231169},
        },
    })

    # --- MCP: auth cache, project .mcp.json, credentials (never opened)
    _write_json(P(".claude", "mcp-needs-auth-cache.json"),
                {k: {"timestamp": v} for k, v in MCP_AUTH.items()})
    _write_json(os.path.join(server, ".mcp.json"), {"mcpServers": MCP_JSON})
    _write_json(P(".claude", ".credentials.json"),
                {"claudeAiOauth": {"accessToken": CRED_SECRET}})

    # --- transcripts
    n = iter(range(1, 10000))
    _write_jsonl(fx.transcript(home, SID_HOME), [
        _message("user", "hello", home, SID_HOME, next(n)),
        _skill_listing(LOADED[SID_HOME][:-1], True, home, SID_HOME, next(n)),
        _mcp_delta([], [], home, SID_HOME, next(n)),
        _mcp_instructions(MCP_INSTRUCTIONS, home, SID_HOME, next(n)),
    ] + [
        _hook_success("SessionStart", "SessionStart:startup", SP_HOOK_CMD, ms, home,
                      SID_HOME, next(n)) for ms in HOOK_RUNS
    ] + [
        _hook_success("SessionStart", "SessionStart:startup", "command hook 3", 8, home,
                      SID_HOME, next(n)),
        _message("user", 'decoy: "skill_listing" "isInitial": true names', home, SID_HOME, next(n)),
        _skill_listing(LOADED[SID_HOME][-1:], False, home, SID_HOME, next(n)),
        _invoked(INVOKED[SID_HOME][:1], home, SID_HOME, next(n)),
        _invoked(INVOKED[SID_HOME], home, SID_HOME, next(n)),
        _message("assistant", "done", home, SID_HOME, next(n)),
    ])
    _write_jsonl(fx.transcript(home, SID_OLD), [
        _skill_listing(["superpowers:brainstorming"], True, home, SID_OLD, next(n)),
    ])
    # SID_OLD is the older transcript of ~ (written within the same clock
    # tick, the newest-transcript readers could pick either one).
    _st = os.stat(fx.transcript(home, SID_HOME))
    os.utime(fx.transcript(home, SID_OLD),
             ns=(_st.st_atime_ns, _st.st_mtime_ns - 60 * 10 ** 9))
    bg_init = LOADED[SID_BG][:-1]
    _write_jsonl(fx.transcript(server, SID_BG), [
        _skill_listing(["superpowers:brainstorming", "old-removed-skill"], True, server, SID_BG, next(n)),
        _skill_listing(["stale-delta-skill"], False, server, SID_BG, next(n)),
        _mcp_delta(["context7"], [], server, SID_BG, next(n)),
        _message("user", "resume", server, SID_BG, next(n)),
        _skill_listing(bg_init, True, server, SID_BG, next(n)),
        _message("assistant", "working", server, SID_BG, next(n)),
        _skill_listing(LOADED[SID_BG][-1:], False, server, SID_BG, next(n)),
        _tools_delta(["mcp__%s__query" % MCP_LOCAL], server, SID_BG, next(n)),
        _mcp_delta(MCP[SID_BG]["pending"], MCP[SID_BG]["failed"], server, SID_BG, next(n)),
    ], tail='{"type":"attachment","attachment":{"type":"skill_listing","isIni')  # truncated
    os.makedirs(os.path.join(os.path.dirname(fx.transcript(server, SID_BG)), "memory"),
                exist_ok=True)
    os.makedirs(P(".claude", "projects", encode_path(runner), "memory"), exist_ok=True)
    os.makedirs(P(".claude", "projects", "-tmp-deleted-project", "memory"), exist_ok=True)
    # Like the real machine (auto memory): /context in ~ creates nothing.
    os.makedirs(P(".claude", "projects", encode_path(home), "memory"), exist_ok=True)

    # --- session files
    sock_dir = os.path.join(root, "run")
    _write_json(P(".claude", "sessions", "4242.json"), {
        "pid": 4242, "sessionId": SID_HOME, "cwd": home, "startedAt": 1796119080000,
        "procStart": "279901795", "version": CC_VERSION, "peerProtocol": 1,
        "kind": "interactive", "entrypoint": "cli", "tmux": "0:@0.%0",
        "messagingSocketPath": os.path.join(sock_dir, "4242.sock"),
        "name": "ubuntu-77", "nameSource": "derived", "status": "busy",
        "updatedAt": 1796666152406, "statusUpdatedAt": 1796666152406,
    })
    _write_json(P(".claude", "sessions", "5151.json"), {
        "pid": 5151, "sessionId": SID_STALE, "cwd": runner, "startedAt": 1790000000000,
        "procStart": "1111", "version": "2.1.300", "kind": "interactive",
        "entrypoint": "cli", "name": "stale-runner", "status": "idle",
        "updatedAt": 1790000001000,
    })
    _write(P(".claude", "sessions", "4242.fakekey.key"), "not-a-secret\n")
    os.makedirs(P(".cache"), exist_ok=True)

    # --- fake claude data + script
    def mp(pid, version, path, scope="user", **extra):
        d = {"id": pid, "version": version, "scope": scope, "enabled": True,
             "installPath": path, "installedAt": "2026-10-24T18:14:53.185Z",
             "lastUpdated": "2026-11-23T17:31:45.315Z", "projectEnabled": False}
        d.update(extra)
        return d

    def bi(pid, name, enabled=True):
        return {"id": pid, "version": "unknown", "scope": "user", "enabled": enabled,
                "displayName": name, "summary": "Builtin " + name,
                "category": "interface", "defaultEnabled": enabled}

    plugin_list = [
        mp(CONTEXT7, "99f40fddc9a3", ip[CONTEXT7],
           mcpServers={"context7": {"type": "http", "url": "https://example.invalid/mcp"}},
           mcpServerNamespace="context7"),
        mp(FRONTEND, "1.1.1", ip[FRONTEND]),
        mp(LUA, "1.0.0", ip[LUA], enabled=False),
        mp(PYRIGHT, "1.0.0", ip[PYRIGHT], enabled=False),
        mp(SUPERPOWERS, "7.0.2", ip[SUPERPOWERS]),
        {"id": LEARNING_KIT, "version": "0.2.2", "scope": "synced", "enabled": True,
         "installPath": ip[LEARNING_KIT]},
        bi(EASEL, "Easel"), bi(AUTHORING, "Plugin authoring"),
        bi(YSK, "You should know", enabled=False),
    ]
    details = {
        "superpowers": _details_text("superpowers", "7.0.2", SUPERPOWERS,
                                     ["brainstorming", "writing-plans"], "848", hooks=1),
        "frontend-design": _details_text("frontend-design", "1.1.1", FRONTEND,
                                         ["frontend-design"], "400"),
        "pyright-lsp": _details_text("pyright-lsp", "1.0.0", PYRIGHT, [], "0", lsp=1),
        "lua-lsp": _details_text("lua-lsp", "1.0.0", LUA, [], "0", lsp=1),
        "context7": _details_text("context7", "99f40fddc9a3", CONTEXT7, [], "0", mcp=1),
        "learning-kit": _details_text("learning-kit", "0.2.2", LEARNING_KIT,
                                      ["hint-ladder", "learn-topic"], "1,122", hooks=1),
    }
    agents = [
        {"id": SID_BG[:8], "cwd": server, "kind": "background", "startedAt": 1793677256623,
         "sessionId": SID_BG, "name": "hubstore-deploy-systemtest-prep", "state": "blocked"},
        {"pid": 4242, "cwd": home, "kind": "interactive", "startedAt": 1796119080000,
         "sessionId": SID_HOME, "name": "ubuntu-77", "status": "busy"},
    ]
    _write_json(fx.data_path, {"home": home, "log": fx.argv_log, "plugin_list": plugin_list,
                               "details": details, "agents": agents,
                               "context_stream": context_stream(),
                               "ctx_max": CTX_MAX, "windows": CTX_WINDOWS})
    _write(fx.claude_bin, FAKE_CLAUDE % {"python": sys.executable, "data": fx.data_path})
    os.chmod(fx.claude_bin, 0o755)
    return fx


@contextlib.contextmanager
def fake_env(**extra):
    """Build a fixture, patch os.environ, yield FakeEnv, then clean up."""
    fx = build()
    try:
        with fx.patched(**extra):
            yield fx
    finally:
        fx.cleanup()


# ------------------------------------------------------------------ disk usage

OLD_VERSIONS = {"2.1.318": 3000, "2.1.330": 2000}   # extra executables: version -> bytes
SP_OLD = "7.0.1"          # an old superpowers cache dir (not installed)
FD_OLD = "1.0.0"          # an old frontend-design cache dir (gets an .in_use/ in tests)
FH_BYTES = 500            # file-history of SID_BG (counted in the server project)
ORPHAN_SID = "f00df00d-0000-4000-8000-000000000009"   # file-history with no transcript
GONE_SID = "9a9a9a9a-0000-4000-8000-000000000005"     # transcript of a gone folder


def add_disk(fx):
    """Data for the disk usage view: old Claude Code versions with
    ~/.local/bin/claude pointing at CC_VERSION, old plugin cache dirs,
    file-history, shell-snapshots and the transcripts of a project whose
    folder is gone (fx.gone_project, never created)."""
    vdir = fx.path(".local", "share", "claude", "versions")
    for ver, size in OLD_VERSIONS.items():
        with open(os.path.join(vdir, ver), "wb") as f:
            f.write(b"\x7fELF" + b"\x00" * (size - 4))
    os.makedirs(fx.path(".local", "bin"), exist_ok=True)
    os.symlink(os.path.join(vdir, CC_VERSION), fx.path(".local", "bin", "claude"))
    cache = fx.path(".claude", "plugins", "cache", MKT)
    _write(os.path.join(cache, "superpowers", SP_OLD, "README.md"), "x" * 1000)
    _write(os.path.join(cache, "frontend-design", FD_OLD, "README.md"), "x" * 700)
    _write(fx.path(".claude", "file-history", SID_BG, "a1b2@v1"), "h" * FH_BYTES)
    _write(fx.path(".claude", "file-history", ORPHAN_SID, "c3d4@v1"), "h" * 300)
    _write(fx.path(".claude", "shell-snapshots", "snapshot-bash-1.sh"), "s" * 200)
    fx.gone_project = os.path.join(fx.root, "cck-exp-gone")
    _write_jsonl(fx.transcript(fx.gone_project, GONE_SID), [
        _message("user", "hello", fx.gone_project, GONE_SID, 1)])
    return fx
