#!/bin/bash
# usage: run2.sh <settings-json-string> [extra env]  -> MCP summary of /context, real config (no strict)
cd "$(dirname "$0")/wd" || exit 1
env $2 timeout 120 claude -p --no-session-persistence --settings "$1" "/context" > last.md 2>&1
grep -E "^\| (MCP tools|MCP server|\*\*Tokens)" last.md; grep -E "^\*\*Tokens" last.md
awk -F'|' '/^\| mcp__/{gsub(/ /,"",$3); c[$3]++} END{for(k in c) printf "  %s:%d", k, c[k]; print ""}' last.md
