# GitHub CLI action logs

Use `--log-dir` to record a command with the Website CLI action logger.
Both CLI entry points write the same kind of log.

```powershell
github-cli login --account alice --log-dir .work/action-logs
website-cli --log-dir .work/action-logs github login --account alice
```

List the recorded runs and use a run ID to inspect the summary, failure, or
individual events.

```powershell
website-cli --log-dir .work/action-logs runs list
website-cli --log-dir .work/action-logs runs show RUN_ID
website-cli --log-dir .work/action-logs runs failure RUN_ID
website-cli --log-dir .work/action-logs runs events RUN_ID --limit 30 --after 0
```

Pass the returned `next_cursor` to `--after` for the next page of events.
Each run records action names, durations, and outcomes. Failed actions can
also include the attempted target and a page snapshot. Keep the log directory
private when it contains account or repository information.

Set `--step-timeout` or `WEBSITE_CLI_STEP_TIMEOUT` to change the time allowed
for a named browser action. Use `--operation-timeout` to change the overall
deadline for each account.

```powershell
github-cli login --account alice --log-dir .work/action-logs --step-timeout 15 --operation-timeout 120
```

Python callers can pass `run_logger=RunLogger(path)` to `GitHubClient`, using
`RunLogger` from `website_cli`. If a caller supplies an existing runtime,
configure the logger on that runtime.
