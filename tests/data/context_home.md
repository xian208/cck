## Context Usage

**Model:** claude-opus-5-5  
**Tokens:** 17.8k / 400k (4%)

### Estimated usage by category

| Category | Tokens | Percentage |
|----------|--------|------------|
| System prompt | 2.8k | 0.7% |
| System tools | 2.4k | 0.6% |
| MCP tools | 692 | 0.2% |
| MCP server instructions | 1.6k | 0.4% |
| MCP tools (deferred) | 144k | 36.0% |
| System tools (deferred) | 16k | 4.0% |
| Custom agents | 241 | 0.1% |
| Skills | 8.7k | 2.2% |
| Messages | 1.5k | 0.4% |
| Free space | 349.2k | 87.3% |
| Autocompact buffer | 33k | 8.3% |

### MCP Tools

| Tool | Server | Tokens |
|------|--------|--------|
| mcp__claude_ai_Claude_Docs__batch | claude_ai_Claude_Docs | 151 |
| mcp__claude_ai_Claude_Docs__create | claude_ai_Claude_Docs | 234 |
| mcp__claude_ai_Claude_Docs__delete | claude_ai_Claude_Docs | 341 |
| mcp__claude_ai_Claude_Docs__export | claude_ai_Claude_Docs | 461 |
| mcp__claude_ai_Claude_Docs__guide | claude_ai_Claude_Docs | 217 |
| mcp__claude_ai_Claude_Docs__query | claude_ai_Claude_Docs | 166 |
| mcp__claude_ai_Claude_Docs__read | claude_ai_Claude_Docs | 297 |
| mcp__claude_ai_Claude_Docs__update | claude_ai_Claude_Docs | 324 |
| mcp__claude_ai_Google_Drive__copy_file | claude_ai_Google_Drive | 558 |
| mcp__claude_ai_Google_Drive__create_file | claude_ai_Google_Drive | 1.4k |
| mcp__claude_ai_Google_Drive__download_file_content | claude_ai_Google_Drive | 472 |
| mcp__claude_ai_Google_Drive__get_file_metadata | claude_ai_Google_Drive | 670 |
| mcp__claude_ai_Google_Drive__get_file_permissions | claude_ai_Google_Drive | 134 |
| mcp__claude_ai_Google_Drive__get_shared_drive_metadata | claude_ai_Google_Drive | 194 |
| mcp__claude_ai_Google_Drive__list_file_revisions | claude_ai_Google_Drive | 179 |
| mcp__claude_ai_Google_Drive__list_recent_files | claude_ai_Google_Drive | 761 |
| mcp__claude_ai_Google_Drive__list_shared_drives | claude_ai_Google_Drive | 365 |
| mcp__claude_ai_Google_Drive__read_file_content | claude_ai_Google_Drive | 1k |
| mcp__claude_ai_Google_Drive__request_access | claude_ai_Google_Drive | 260 |
| mcp__claude_ai_Google_Drive__search_files | claude_ai_Google_Drive | 2.2k |
| mcp__claude_ai_Google_Drive__share_file | claude_ai_Google_Drive | 925 |
| mcp__claude_ai_Google_Drive__trash_file | claude_ai_Google_Drive | 156 |
| mcp__claude_ai_Google_Drive__update_file | claude_ai_Google_Drive | 1.5k |
| mcp__claude_ai_Notion__notion-calendar-cancel-events | claude_ai_Notion | 553 |
| mcp__claude_ai_Notion__notion-calendar-create-events | claude_ai_Notion | 2.1k |
| mcp__claude_ai_Notion__notion-calendar-list-calendar-resources | claude_ai_Notion | 957 |
| mcp__claude_ai_Notion__notion-calendar-list-calendars | claude_ai_Notion | 376 |
| mcp__claude_ai_Notion__notion-calendar-list-contacts | claude_ai_Notion | 333 |
| mcp__claude_ai_Notion__notion-calendar-list-coworkers-events | claude_ai_Notion | 448 |
| mcp__claude_ai_Notion__notion-calendar-list-events | claude_ai_Notion | 439 |
| mcp__claude_ai_Notion__notion-calendar-update-events | claude_ai_Notion | 2.7k |
| mcp__claude_ai_Notion__notion-complete-mcp-setup | claude_ai_Notion | 305 |
| mcp__claude_ai_Notion__notion-convert-page-to-skill | claude_ai_Notion | 362 |
| mcp__claude_ai_Notion__notion-convert-to-meetings-database | claude_ai_Notion | 482 |
| mcp__claude_ai_Notion__notion-create-attachment | claude_ai_Notion | 1.5k |
| mcp__claude_ai_Notion__notion-create-comment | claude_ai_Notion | 4.1k |
| mcp__claude_ai_Notion__notion-create-database | claude_ai_Notion | 2.1k |
| mcp__claude_ai_Notion__notion-create-file-upload | claude_ai_Notion | 735 |
| mcp__claude_ai_Notion__notion-create-folder | claude_ai_Notion | 572 |
| mcp__claude_ai_Notion__notion-create-meeting-note | claude_ai_Notion | 1.4k |
| mcp__claude_ai_Notion__notion-create-pages | claude_ai_Notion | 5.1k |
| mcp__claude_ai_Notion__notion-create-suggested-edit | claude_ai_Notion | 687 |
| mcp__claude_ai_Notion__notion-create-view | claude_ai_Notion | 2.2k |
| mcp__claude_ai_Notion__notion-delete-comment | claude_ai_Notion | 391 |
| mcp__claude_ai_Notion__notion-delete-databases | claude_ai_Notion | 667 |
| mcp__claude_ai_Notion__notion-delete-pages | claude_ai_Notion | 615 |
| mcp__claude_ai_Notion__notion-download-attachment | claude_ai_Notion | 584 |
| mcp__claude_ai_Notion__notion-download-skill | claude_ai_Notion | 331 |
| mcp__claude_ai_Notion__notion-duplicate-page | claude_ai_Notion | 415 |
| mcp__claude_ai_Notion__notion-fetch | claude_ai_Notion | 1.6k |
| mcp__claude_ai_Notion__notion-get-async-task | claude_ai_Notion | 505 |
| mcp__claude_ai_Notion__notion-get-comments | claude_ai_Notion | 1.2k |
| mcp__claude_ai_Notion__notion-get-enabled-skills | claude_ai_Notion | 316 |
| mcp__claude_ai_Notion__notion-get-file-download-urls | claude_ai_Notion | 559 |
| mcp__claude_ai_Notion__notion-get-groups | claude_ai_Notion | 556 |
| mcp__claude_ai_Notion__notion-get-self | claude_ai_Notion | 285 |
| mcp__claude_ai_Notion__notion-get-session-status | claude_ai_Notion | 402 |
| mcp__claude_ai_Notion__notion-get-setup-guide | claude_ai_Notion | 584 |
| mcp__claude_ai_Notion__notion-get-sidebar-tabs | claude_ai_Notion | 351 |
| mcp__claude_ai_Notion__notion-get-suggested-edit | claude_ai_Notion | 378 |
| mcp__claude_ai_Notion__notion-get-teams | claude_ai_Notion | 415 |
| mcp__claude_ai_Notion__notion-get-tool-access | claude_ai_Notion | 857 |
| mcp__claude_ai_Notion__notion-get-users | claude_ai_Notion | 666 |
| mcp__claude_ai_Notion__notion-get-version-changes | claude_ai_Notion | 1.1k |
| mcp__claude_ai_Notion__notion-link-meeting-note-to-calendar-event | claude_ai_Notion | 660 |
| mcp__claude_ai_Notion__notion-list-page-backlinks | claude_ai_Notion | 607 |
| mcp__claude_ai_Notion__notion-list-pages | claude_ai_Notion | 603 |
| mcp__claude_ai_Notion__notion-list-session-events | claude_ai_Notion | 569 |
| mcp__claude_ai_Notion__notion-memory-search | claude_ai_Notion | 482 |
| mcp__claude_ai_Notion__notion-move-pages | claude_ai_Notion | 1.2k |
| mcp__claude_ai_Notion__notion-query-data-sources | claude_ai_Notion | 11.2k |
| mcp__claude_ai_Notion__notion-query-meeting-notes | claude_ai_Notion | 5.6k |
| mcp__claude_ai_Notion__notion-query-sessions | claude_ai_Notion | 2.1k |
| mcp__claude_ai_Notion__notion-read-session-event | claude_ai_Notion | 455 |
| mcp__claude_ai_Notion__notion-resolve-suggested-edit | claude_ai_Notion | 439 |
| mcp__claude_ai_Notion__notion-restore-pages | claude_ai_Notion | 418 |
| mcp__claude_ai_Notion__notion-restore-version | claude_ai_Notion | 1.1k |
| mcp__claude_ai_Notion__notion-search | claude_ai_Notion | 2.6k |
| mcp__claude_ai_Notion__notion-search-agents | claude_ai_Notion | 626 |
| mcp__claude_ai_Notion__notion-search-sessions | claude_ai_Notion | 419 |
| mcp__claude_ai_Notion__notion-send-message-to-session | claude_ai_Notion | 438 |
| mcp__claude_ai_Notion__notion-set-comment-reaction | claude_ai_Notion | 411 |
| mcp__claude_ai_Notion__notion-set-discussion-resolved | claude_ai_Notion | 458 |
| mcp__claude_ai_Notion__notion-spawn-session | claude_ai_Notion | 402 |
| mcp__claude_ai_Notion__notion-stop-session | claude_ai_Notion | 391 |
| mcp__claude_ai_Notion__notion-update-comment | claude_ai_Notion | 505 |
| mcp__claude_ai_Notion__notion-update-data-source | claude_ai_Notion | 3.8k |
| mcp__claude_ai_Notion__notion-update-folder | claude_ai_Notion | 703 |
| mcp__claude_ai_Notion__notion-update-page | claude_ai_Notion | 5.1k |
| mcp__claude_ai_Notion__notion-update-page-favorites | claude_ai_Notion | 939 |
| mcp__claude_ai_Notion__notion-update-sidebar-tabs | claude_ai_Notion | 3.6k |
| mcp__claude_ai_Notion__notion-update-skill-settings | claude_ai_Notion | 857 |
| mcp__claude_ai_Notion__notion-update-view | claude_ai_Notion | 1.3k |
| mcp__claude_ai_Notion__notion-upload-skill | claude_ai_Notion | 1.1k |
| mcp__claude_ai_Notion__notion-view-version | claude_ai_Notion | 677 |
| mcp__claude_ai_Notion__notion-wait-session | claude_ai_Notion | 442 |
| mcp__claude_ai_Slack__slack_add_list_comment | claude_ai_Slack | 823 |
| mcp__claude_ai_Slack__slack_add_list_record | claude_ai_Slack | 1.1k |
| mcp__claude_ai_Slack__slack_add_reaction | claude_ai_Slack | 256 |
| mcp__claude_ai_Slack__slack_complete_file_upload | claude_ai_Slack | 976 |
| mcp__claude_ai_Slack__slack_create_canvas | claude_ai_Slack | 3.5k |
| mcp__claude_ai_Slack__slack_create_conversation | claude_ai_Slack | 732 |
| mcp__claude_ai_Slack__slack_create_list | claude_ai_Slack | 1.5k |
| mcp__claude_ai_Slack__slack_get_file_upload_url | claude_ai_Slack | 672 |
| mcp__claude_ai_Slack__slack_get_reactions | claude_ai_Slack | 353 |
| mcp__claude_ai_Slack__slack_list_channel_members | claude_ai_Slack | 683 |
| mcp__claude_ai_Slack__slack_list_user_channels | claude_ai_Slack | 1.4k |
| mcp__claude_ai_Slack__slack_read_canvas | claude_ai_Slack | 368 |
| mcp__claude_ai_Slack__slack_read_channel | claude_ai_Slack | 505 |
| mcp__claude_ai_Slack__slack_read_file | claude_ai_Slack | 586 |
| mcp__claude_ai_Slack__slack_read_list | claude_ai_Slack | 1.8k |
| mcp__claude_ai_Slack__slack_read_list_comments | claude_ai_Slack | 955 |
| mcp__claude_ai_Slack__slack_read_thread | claude_ai_Slack | 579 |
| mcp__claude_ai_Slack__slack_read_user_profile | claude_ai_Slack | 308 |
| mcp__claude_ai_Slack__slack_schedule_message | claude_ai_Slack | 795 |
| mcp__claude_ai_Slack__slack_search_channels | claude_ai_Slack | 635 |
| mcp__claude_ai_Slack__slack_search_emojis | claude_ai_Slack | 342 |
| mcp__claude_ai_Slack__slack_search_public | claude_ai_Slack | 1.8k |
| mcp__claude_ai_Slack__slack_search_public_and_private | claude_ai_Slack | 1.9k |
| mcp__claude_ai_Slack__slack_search_users | claude_ai_Slack | 546 |
| mcp__claude_ai_Slack__slack_send_message | claude_ai_Slack | 764 |
| mcp__claude_ai_Slack__slack_send_message_draft | claude_ai_Slack | 1.1k |
| mcp__claude_ai_Slack__slack_update_canvas | claude_ai_Slack | 4.5k |
| mcp__claude_ai_Slack__slack_update_list | claude_ai_Slack | 1.8k |
| mcp__claude_ai_Slack__slack_update_list_comment | claude_ai_Slack | 1k |
| mcp__claude_ai_Slack__slack_update_list_record | claude_ai_Slack | 1.6k |
| mcp__plugin_playwright_playwright__browser_click | plugin_playwright_playwright | 342 |
| mcp__plugin_playwright_playwright__browser_close | plugin_playwright_playwright | 96 |
| mcp__plugin_playwright_playwright__browser_console_messages | plugin_playwright_playwright | 327 |
| mcp__plugin_playwright_playwright__browser_drag | plugin_playwright_playwright | 328 |
| mcp__plugin_playwright_playwright__browser_drop | plugin_playwright_playwright | 384 |
| mcp__plugin_playwright_playwright__browser_emulate_media | plugin_playwright_playwright | 432 |
| mcp__plugin_playwright_playwright__browser_evaluate | plugin_playwright_playwright | 328 |
| mcp__plugin_playwright_playwright__browser_file_upload | plugin_playwright_playwright | 166 |
| mcp__plugin_playwright_playwright__browser_fill_form | plugin_playwright_playwright | 419 |
| mcp__plugin_playwright_playwright__browser_find | plugin_playwright_playwright | 489 |
| mcp__plugin_playwright_playwright__browser_handle_dialog | plugin_playwright_playwright | 165 |
| mcp__plugin_playwright_playwright__browser_hover | plugin_playwright_playwright | 200 |
| mcp__plugin_playwright_playwright__browser_navigate | plugin_playwright_playwright | 120 |
| mcp__plugin_playwright_playwright__browser_navigate_back | plugin_playwright_playwright | 102 |
| mcp__plugin_playwright_playwright__browser_network_request | plugin_playwright_playwright | 351 |
| mcp__plugin_playwright_playwright__browser_network_requests | plugin_playwright_playwright | 390 |
| mcp__plugin_playwright_playwright__browser_press_key | plugin_playwright_playwright | 146 |
| mcp__plugin_playwright_playwright__browser_resize | plugin_playwright_playwright | 157 |
| mcp__plugin_playwright_playwright__browser_run_code_unsafe | plugin_playwright_playwright | 333 |
| mcp__plugin_playwright_playwright__browser_select_option | plugin_playwright_playwright | 270 |
| mcp__plugin_playwright_playwright__browser_snapshot | plugin_playwright_playwright | 338 |
| mcp__plugin_playwright_playwright__browser_tabs | plugin_playwright_playwright | 345 |
| mcp__plugin_playwright_playwright__browser_take_screenshot | plugin_playwright_playwright | 644 |
| mcp__plugin_playwright_playwright__browser_type | plugin_playwright_playwright | 338 |
| mcp__plugin_playwright_playwright__browser_wait_for | plugin_playwright_playwright | 262 |

### Custom Agents

| Agent Type | Source | Tokens |
|------------|--------|--------|
| feature-dev:code-architect | Plugin | 82 |
| feature-dev:code-explorer | Plugin | 76 |
| feature-dev:code-reviewer | Plugin | 83 |

### Skills

| Skill | Source | Tokens |
|-------|--------|--------|
| vercel-react-best-practices | User | ~120 |
| code-review:code-review | Plugin (code-review) | < 20 |
| feature-dev:feature-dev | Plugin (feature-dev) | ~40 |
| superpowers:brainstorming | Plugin (superpowers) | ~80 |
| superpowers:diagnosing-superpowers | Plugin (superpowers) | ~140 |
| superpowers:dispatching-parallel-agents | Plugin (superpowers) | ~50 |
| superpowers:executing-plans | Plugin (superpowers) | ~70 |
| superpowers:finishing-a-development-branch | Plugin (superpowers) | ~50 |
| superpowers:receiving-code-review | Plugin (superpowers) | ~90 |
| superpowers:requesting-code-review | Plugin (superpowers) | ~50 |
| superpowers:subagent-driven-development | Plugin (superpowers) | ~40 |
| superpowers:systematic-debugging | Plugin (superpowers) | ~40 |
| superpowers:test-driven-development | Plugin (superpowers) | ~40 |
| superpowers:using-git-worktrees | Plugin (superpowers) | ~80 |
| superpowers:using-superpowers | Plugin (superpowers) | ~60 |
| superpowers:verification-before-completion | Plugin (superpowers) | ~90 |
| superpowers:writing-plans | Plugin (superpowers) | ~40 |
| superpowers:writing-skills | Plugin (superpowers) | ~40 |
| frontend-design:frontend-design | Plugin (frontend-design) | ~80 |
| ui-design-system:ui-design-system | Plugin (ui-design-system) | ~70 |
| teaching-materials-style:teaching-materials-style | Plugin (teaching-materials-style) | ~100 |
| learning-kit:hint-ladder | Plugin (learning-kit) | ~150 |
| learning-kit:learn-topic | Plugin (learning-kit) | ~160 |
| learning-kit:learning-setup | Plugin (learning-kit) | ~140 |
| learning-kit:paper-guide | Plugin (learning-kit) | ~180 |
| learning-kit:quiz-review | Plugin (learning-kit) | ~160 |
| learning-kit:repo-explainer | Plugin (learning-kit) | ~150 |
| learning-kit:weekly-review | Plugin (learning-kit) | ~150 |
| bash-terminal-progress-ui:bash-terminal-progress-ui | Plugin (bash-terminal-progress-ui) | ~70 |
| dataviz | Built-in | ~480 |
| update-config | Built-in | ~240 |
| keybindings-help | Built-in | ~80 |
| code-review | Built-in | ~410 |
| simplify | Built-in | ~60 |
| fewer-permission-prompts | Built-in | ~60 |
| claude-approvals | Built-in | ~150 |
| loop | Built-in | ~120 |
| schedule | Built-in | ~150 |
| claude-api | Built-in | ~400 |
| workflow-authoring | Built-in | ~80 |
| run | Built-in | ~120 |
| plugin-authoring | Built-in | ~90 |
| init | Built-in | ~20 |
| security-review | Built-in | ~30 |
| academic-slidev-talks | claude.ai sync | ~70 |
| agent-handoff | claude.ai sync | ~70 |
| built-in-browser | claude.ai sync | ~290 |
| chrome-browser | claude.ai sync | ~260 |
| computer-use | claude.ai sync | ~320 |
| anthropic-skills:deep-research | claude.ai sync | ~200 |
| docs | claude.ai sync | ~340 |
| docx | claude.ai sync | ~320 |
| google-workspace | claude.ai sync | ~330 |
| import-memory | claude.ai sync | ~60 |
| morning | claude.ai sync | ~120 |
| notion-doc-placement | claude.ai sync | ~70 |
| paper-claim-audit | claude.ai sync | ~70 |
| pdf | claude.ai sync | ~150 |
| pptx | claude.ai sync | ~330 |
| project-docs-workflow | claude.ai sync | ~80 |
| safe-ops-runbook | claude.ai sync | ~80 |
| skill-creator | claude.ai sync | ~120 |
| xlsx | claude.ai sync | ~320 |

