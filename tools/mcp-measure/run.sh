#!/bin/bash
# usage: run.sh <mcp-config> <settings> -> prints MCP lines of /context
cd "$(dirname "$0")/wd" || exit 1
timeout 90 claude -p --no-session-persistence --strict-mcp-config --mcp-config "$1" --settings "$2" "/context" 2>&1 \
 | grep -E "^\| (MCP|System tools|Skills|Memory)|stub" | grep -v "^| mcp__claude" 
