# Test plan (issue #3)

Goal: every labeling rule has a small synthetic fixture and a test with exact expected
labels/numbers; the reports are proven free of conversation text; CI runs it all on every PR
with coverage >= 85%.

## How it is laid out

| Path | What |
|---|---|
| `tests/fixtures/make_fixtures.py` | Generates the fixture office. Synthetic only; every free text contains `CANARY`. |
| `tests/fixtures/office/` | Generated, committed: `provider-homes/p1/claude/projects/-home-fixture/*.jsonl` (transcripts) and `logs/agent-*/` (Isomux log folders). |
| `tests/conftest.py` | The only file that knows where the code lives (the `tokensplit` package). Also fakes the office API. |
| `.coveragerc` | Coverage of `tokensplit/` and the 85% gate. |
| `tests/test_tokensplit.py`, `tests/make_fixture.py`, `tests/fixtures/home/` | From #2: package vs prototype golden output (`expected_report.json`), CLI and wrapper scripts. |
| `tests/test_findings.py`, `tests/test_quality.py` | From #4 / #5: findings engine and data-quality box. |
| `.github/workflows/tests.yml` | pytest + coverage on Python 3.10 / 3.12 / 3.13, on every PR and on main. |

Run locally: `python3 -m pytest -q --cov` (needs `pytest`, `pytest-cov`).
After changing the generator: `python3 -I tests/fixtures/make_fixtures.py` (a test fails if the committed files drift).

## Rule → fixture → test

| Rule | Fixture session | Test |
|---|---|---|
| Triggers: member, agent (+ sender id), self reminder, handoff, system (`[Isomux]`, task notification, cut-off, interrupt), other | `s-triggers`, `s-skill` | `test_classify_prompt`, `test_triggers_and_text_only_turns` |
| Reply-only turn started by an agent = coordination | `s-reply-only-agent` | `test_reply_only_turn_started_by_agent_is_coordination` |
| Office API + git in one command = mixed, split half/half; coordination + work tools in one call = mixed | `s-mixed-command` | `test_mixed_command_is_split_half_half` |
| `curl office | python3 -c` / `| jq` stays coordination | `s-mixed-command` | `test_classify_tool` |
| Heredoc bodies (message text, file text) are not commands: a message mentioning git/pytest stays coordination; a heredoc fed to an interpreter (bash, sh, python3 -, ssh, ...) is a script and its commands count; here-strings and shifts are not heredocs (#31); wrappers (timeout, nohup, nice, sudo …), versioned interpreters, `cat <<EOF | bash`, nested text heredocs and echo/printf text (#42) | synthetic | `test_bash_labels`, `test_heredoc_feeding_an_interpreter_counts`, `test_remaining_heredoc_cases`, `test_does_work_ignores_heredoc_and_api_formatting`, `test_session_labels` |
| A usage/context check inside a command that does project work is work; alone or only pretty-printed (`| python3 -m json.tool`) it is monitoring (#30) | synthetic | `test_bash_labels`, `test_session_labels` |
| Member-facing routes (`preview-url`, `read-file`, `edit-file`, `browser`, `secret-requests`) = work; `messages` = coordination | `s-member-routes` | `test_member_facing_routes_are_work_and_messages_are_coordination` |
| `subscription`, `context`, `/api/usage` = monitoring | `s-monitoring-routes` | `test_subscription_context_usage_are_monitoring` |
| Polling stall (`sleep`/`until` loops, `Monitor`) with the same answer; a new answer ends the stall | `s-polling-stall` | `test_polling_stall` |
| Waste: identical repeat with identical result; retry of a failed call; changed result or partly new call is not waste | `s-waste` | `test_waste_identical_result_and_failed_retry` |
| Re-running after a change (Edit/Write, a command that is not read-only) is work, not waste (#25) | `s-retry-after-fix`, `s-reread` | `test_retry_after_fix_is_work`, `test_reread_and_what_counts_as_a_change`, `test_read_only_commands` |
| Near-identical retry failing the same way = waste; one that succeeds or fails differently is work (#7) | `s-waste-near`, `s-waste-exempt` | `test_near_duplicate_retry_after_error`, `test_repeats_that_are_not_waste` |
| Re-reading a file (part of it, or `cat`), the same page part with WebFetch, the same web search = waste; context reset ends it (#7) | `s-reread`, `s-web` | `test_reread_and_what_counts_as_a_change`, `test_refetch_and_repeated_search`, `test_refetch_needs_the_same_page_part_and_a_good_first_fetch` |
| Retries after usage limits, rate limits, outages (also HTTP 5xx in a WebFetch result) are never waste; logs may grow | `s-waste-exempt` | `test_repeats_that_are_not_waste` |
| Repeated assistant entries with the same message id counted once (latest usage) | `s-dup-message-id` | `test_same_message_id_counted_once` |
| Base overhead = first call input minus first prompt/4, clipped per call | `s-carry-base` | `test_base_overhead_and_carry_exact` |
| Carry share = coordination chars / all context chars, applied to the non-base input of working calls | `s-carry-base` | `test_base_overhead_and_carry_exact` |
| Skill body is not a new turn | `s-skill` | `test_skill_body_is_not_a_new_turn_and_interrupt_is_system` |
| Spawning a sub-agent = coordination; sub-agent file turns = work, charged to the parent session's agent | `s-parent`, `s-parent/subagents/agent-a1` | `test_spawning_a_subagent_is_coordination`, `test_subagent_file_turns_are_subagent_work`, `test_groups_and_session_mapping` |
| Pricing: exact and dated model ids, unknown model, 5m/1h cache writes | `s-pricing` | `test_pricing`, `test_unpriced_model_keeps_tokens_but_no_cost` |
| Buckets of every call sum to its tokens and its priced cost; nothing negative | all sessions | `test_buckets_add_up_to_the_call` |
| Session → agent mapping (log file names, `sessions.json`, name from log line for agents the API does not know), live and killed agents, API paging and API down | `logs/` | `test_session_map_*`, `test_load_agents_*` |
| Isomux housekeeping sessions = all monitoring; unmapped sessions grouped | `s-housekeeping`, `s-unmapped` | `test_housekeeping_session_is_all_monitoring`, `test_data_quality` |
| Group totals add up (office = sum of agents = sum of rooms) | all | `test_groups_and_session_mapping` |
| Who causes whom | `s-triggers`, `s-reply-only-agent`, `s-carry-base` | `test_who_causes_whom` |
| `--days` window and file mtime filter | all | `test_since_window_excludes_old_calls`, `test_old_files_skipped_by_mtime` |
| HTML report renders | all | `test_html_report_renders` |
| Findings come from rules over the report, no agent names in code (#4); top findings in the HTML | all | `tests/test_findings.py`, `test_html_report_renders_for_any_office`, `test_html_report_with_no_findings` |
| Data-quality box at the top of the report: score, gaps with fix tips, estimates (#5) | all | `tests/test_quality.py`, `test_html_report_renders` |
| report.json and report.html never contain conversation text (CANARY marker and every fixture string) | all | `test_reports_never_contain_conversation_text` |
| report.json shape is allowlisted: top-level and quality keys, group/pair keys made only of agent and room names, numbers only, no `desc`/`text`/`command` keys (privacy review, #12) | all | `tests/test_privacy.py` |

## Plain Claude Code source (#7)

| Rule | Data | Tests |
|---|---|---|
| Rooms = project dir name (cwd basename), agents = `main` / sub-agent `agentType` (name-like only, else `sub-agent`); no model-written description in reports | synthetic `~/.claude` in tmp | `test_groups_names_and_rooms`, `test_report_has_no_model_written_text` |
| Who causes whom: sub-agent spend charged to its spawner (main, or a parent sub-agent via `toolUseId`; unknown parent -> main) | synthetic | `test_who_causes_whom_follows_spawning`, `test_meta_missing_or_broken_and_unknown_parent` |
| Plain prompts are the human; Claude Code's injected prompts are system | strings | `test_classify_plain_prompt` |
| `--claude-code [DIR]` (default ~/.claude) excludes `--otel` / `--openai-agents`, exits 2 without a `projects` folder; side costs collected per session | CLI | `test_claude_code_excludes_other_sources`, `test_claude_code_missing_dir_exits_2`, `test_claude_code_flag_without_dir_uses_home`, `test_side_costs_collected` |
| Agent teams: teammate = meta `name`; turns started by `<teammate-message teammate_id=…>` (lead: after "Another Claude session sent a message:") are charged to that sender (`team-lead` -> `main`); batches count for the first sender; message turns are coordination; no message text in reports | synthetic, shaped on a real 2.1.319 team run | `test_team_names_and_per_turn_pairs`, `test_team_message_turns_are_coordination`, `test_team_report_has_no_message_text`, `test_classify_teammate_prompts` |

## Scale (#23)

| Check | Data | Tests |
|---|---|---|
| Reading files in worker processes gives the same report as reading them one by one: office, plain Claude Code (with agent teams), OTel; `--prices` reach the workers | fixture office, synthetic | `tests/test_parallel.py`: `test_isomux_office_same_with_workers`, `test_claude_code_same_with_workers`, `test_claude_code_teams_same_with_workers`, `test_otel_same_with_workers`, `test_prices_reach_the_workers` |
| Traces cut over several files (OTel spans; SDK spans, trace records and hand-offs) give the same report as one file, with and without workers | `make_scale.py` output dealt over 3 files | `test_traces_split_over_files_same_as_whole` |
| `sources.read_entries(path, types)` skips other line types without parsing them | synthetic | `test_read_entries_skips_other_line_types_unparsed` |
| 50k calls per source: under 30 s, under 400 MB per process, small HTML and JSON (opt-in, `TOKENSPLIT_SCALE=1`; CI job `scale-smoke`) | `tests/scale/make_scale.py` | `tests/test_scale.py::test_smoke_50k_calls_within_budget` |

## Known bugs pinned as strict xfail

A strict xfail turns into a failure when the bug is fixed, so the fixer removes the marker in the same PR.

| Issue | Test |
|---|---|
| (none open) | |

## CLI

| Check | Test |
|---|---|
| `tokensplit report --json` on the fixture office (all report tests go through `cli.main`) | `run_profile` in conftest |
| No partial HTML is left when the HTML step fails | `test_failed_render_leaves_no_file` |
| `tokensplit report --json x.json --out x.html` writes both files on any office (#4) | `test_cli_report_writes_json_and_html` |
| `python3 -m tokensplit render` | `test_python_m_tokensplit_render` |
| Package output equals the prototype's on a fixture, to the byte | `test_report_matches_prototype_output` (#2) |

## Review checklist for every PR

- Tests for the change (or a written reason why not); new rules come with a fixture session.
- CI green; coverage not below 85%.
- Before merging: if main moved after the QA approval, rebase, re-run the tests and post the new sha for re-approval. Two PRs can each pass against main and still fail together (#34 + #38 turned main red; fixed in #44).
- No real transcripts, names, tokens or `report*.json/html` committed.
- README / report wording still matches what the code does.
