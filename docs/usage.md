# Using the GitHub browser CLI

## Create a classic personal access token

```powershell
github-cli pat create --name my-tool --account-file github_acc.txt --concurrency 2 --proxy-source spinneret --operation-timeout 90
```

The command selects every account in the file and runs up to two at a time.
Spinneret assigns a proxy lease per account. Each browser closes when its
operation ends. In a batch, successful accounts return a token in
`data.accounts[].data.token`.

The command selects every scope available on the classic token form and chooses
no expiration. Give `--token-output` a new filename in an existing, writable
directory. The file receives the token and stdout receives only metadata.
For a single account, omit the option to print the token on stdout. Add
`--json` to put the single token in `data.token`.

With a retained browser, recover an undelivered token from the result tab
before closing it. If the result is uncertain, check `pat list` before retrying.
Running `pat create` again requests a second token.

`pat list` returns token names, kinds and numeric IDs. Use
`pat revoke --kind fine-grained --id ID` or `pat revoke --kind classic --id ID`
to revoke one of your tokens. A revoked token can no longer authenticate.

## Create a GitHub Free organization

```powershell
github-cli org create --account alice --name example-team --email owner@example.test
```

`--name` is the namespace in `github.com/example-team`. `--email` is the
organization’s contact email. The command selects the Free plan and confirms
the new organization at its requested URL. If GitHub reports a name conflict,
choose another namespace. If submission is uncertain, check the requested URL
in the signed-in browser before trying again.

## Install

Use Python 3.11 or later with Chrome or Chromium installed. Run these commands
from the public `github_cli` checkout, alongside the public `website_cli`
checkout.

Use a dedicated virtual environment on Windows or Linux. The distributions
are `website-cli-github` and `website-cli-community`. The two editions share
an import path and command names, so keep them in separate environments.
The following PowerShell commands are for Windows.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install ..\website_cli ..\website_cli\plugins\zendriver ".[browser]"
github-cli --help
website-cli github --help
```

Browser workflows inherit the host route by default. Set `--proxy` or
`WEBSITE_CLI_PROXY` to select an HTTP, HTTPS, or SOCKS5 endpoint. To keep using
the previous default, select `--proxy socks5://localhost:2080` explicitly. Close a
saved session before changing its route. If you closed Chrome manually, run
`github-cli browser close --account alice` to clear the binding and release
its file proxy. A failed process check alone cannot authorize release.

For sign-in with Camoufox, install its plugin and fetch the browser.

```powershell
python -m pip install ..\website_cli ..\website_cli\plugins\camoufox ".[camoufox]"
camoufox fetch
$env:WEBSITE_CLI_BROWSER_BACKEND = 'camoufox'
$env:WEBSITE_CLI_BROWSER_KIND = 'camoufox'
github-cli login --account-file github_acc.txt
```

Camoufox closes after login and keeps the account’s profile. Use Chrome for the other site workflows and for retained browser sessions. Clear the two Camoufox environment variables to return to the default backend.

## Run several accounts

Pass `--account-file PATH` to select every account in the file. Add one or
more `--account` options to select a subset. Set `--concurrency` to choose
how many run at the same time. Batch JSON lists results and errors in
selection order. `--stop-on-error` stops scheduling new accounts after a
failure and lets active accounts finish.

```powershell
github-cli login --account-file github_acc.txt --concurrency 2 --proxy-file proxies.txt
github-cli profile edit --account alice --account bob --concurrency 2 --proxy-file proxies.txt --pronouns "they/them"
```

For a single route, pass `--proxy socks5://127.0.0.1:2081`. Chrome accepts
HTTP, HTTPS, and SOCKS5 endpoint URLs with an explicit port and no
embedded credentials. A proxy file uses one such URL per line, with optional
blank lines and comments starting with `#`.

A file-based session keeps its assigned endpoint across commands that use the
same data directory, even if the file is reordered. Supply a file containing
the assigned endpoint when reusing the session. Each open session takes one
endpoint. When the pool is exhausted, the account gets a
`PROXY_POOL_EXHAUSTED` error. Closing the browser makes its endpoint available.

### Use Spinneret

Use a dedicated environment for this checkout. The `spinneret` extra requires
the public Website CLI provider 0.1.1 and the released TikHub Spinneret SDK
0.1.5. From the public GitHub CLI directory, install them together with Chrome
support using the adjacent public Website CLI checkout.

```powershell
python -m pip install ..\website_cli ..\website_cli\plugins\zendriver ..\website_cli\plugins\spinneret "spinneret @ git+https://github.com/TikHub/Spinneret@v0.1.5#subdirectory=sdk/python" ".[browser,spinneret]"
github-cli login --help
```

Set `SPINNERET_URL` and `SPINNERET_TOKEN` for your server. Configure a
`github` site and matching client. The default client is `website-cli`, and
`[providers.spinneret]` can set `client`, `node`, or `endpoint_group`.
Proxy-only leases use placeholder scheduling identities on the server. Supply
actual GitHub credentials with `--account-file`.

Set each proxy's `max_concurrency` to `1` and provide at least as many
available proxies and identities as concurrent accounts. The public
provider needs a lease that outlasts the operation timeout by at least 15
seconds. Set `--operation-timeout` to suit the pool's lease duration. Allow
additional time in both the lease and the command for interactive verification.

```powershell
github-cli login --account-file github_acc.txt --concurrency 2 --proxy-source spinneret --operation-timeout 90
```

Each managed proxy is leased for one operation. Chrome closes before the
provider returns the lease, and the account's profile stays available for the
next operation. Close an existing local browser for the account before using
Spinneret.

## Sign in

Create a private UTF-8 account file with one existing GitHub account per line.
Each line has the form `username:email:password:TOTP-secret`. A password can
contain colons and whitespace. If the account has no authenticator secret, leave
the last field empty and keep the trailing colon. Keep this file and any token
output outside version control.

```powershell
github-cli login --account-file github_acc.txt --account alice
```

Authenticated commands look for `github_acc.txt` in the current directory
by default. They automatically select a single record. If the automatically
found file has multiple records, specify `--account` to select usernames or
pass `--account-file github_acc.txt` to select the whole file. Each command
checks the signed-in identity and signs in as needed.

Chrome opens a visible window by default. Use it to complete passkey, SSO or CAPTCHA prompts. For email verification, the CLI requests an email when GitHub offers that option, then waits while you enter the code or follow the link from your inbox. If the link opens another tab, refresh the original prompt after verification. `--email-timeout SECONDS` sets the wait, which defaults to five minutes. Python callers can supply a custom verifier. Use `--headless` when the workflow can finish unattended.

## Manage a personal profile

Use `profile avatar`, `profile edit`, `profile pins`, or `profile visibility`
without change flags to inspect the signed-in account. Each command accepts
the same account-file options as `login`. The JSON result includes `data.changed`
and the settings GitHub reported in `data.values`.

```powershell
github-cli profile avatar --account alice --file C:/pictures/earth.jpg
github-cli profile avatar --account alice --reset
github-cli profile edit --account alice --pronouns "they/them" --timezone Tokyo --show-local-time
github-cli profile visibility --account alice --hide-achievements
```

The avatar command accepts a local JPEG, PNG, or GIF. Resetting the picture
removes the uploaded avatar. For time zones, use the name in GitHub’s selector.
Hiding local time resets the selector to its default. Include `--show-local-time`
to set a zone while it is hidden. Visibility flags also include
`--private`/`--public` and `--show-private-contributions`/`--hide-private-contributions`.
GitHub can disable individual settings when the profile is private.

Read the pin picker to find eligible item identifiers, including a gist’s
numeric picker ID. Repeat `--item` in display order to replace the entire list
with up to six public repositories or gists. Use `--clear` to remove all pins.

```powershell
github-cli profile pins --account alice
github-cli profile pins --account alice --item alice/demo --item gist:12345678
github-cli profile pins --account alice --clear
```

If a command reports an uncertain outcome after saving, read the same settings
before issuing another change.

## Account preferences

Omit the change flag to read the current setting. Appearance, accessibility and notification
commands list the choices available to the signed-in account. Supply one of those choices with
`--value`. For multi-select notifications, pass a comma-separated list of channel values or
an empty string to clear them.

```powershell
github-cli account appearance tab-size
github-cli account appearance tab-size --value 4
github-cli account accessibility hovercards --value true
github-cli account notifications watching
github-cli account routing list
github-cli account default-branch --name main
github-cli account commit-comments --enable
github-cli account vigilant-mode
github-cli account backup-email
```

`default-branch` applies to newly created personal repositories. `primary-email` and
`backup-email` accept the exact address or policy label shown in the corresponding read
result. These settings affect account and recovery mail. `account routing` controls where
notifications for a particular organization are delivered.

Use `account notifications filters` for saved inbox filters and `saved-search` for
queries in the global search box. Each has its own list and edit commands.

```powershell
github-cli account notifications filters create --name "Review requests" --query "reason:review-requested"
github-cli saved-search create "My open issues" --query "is:issue is:open author:@me"
```

## Saved replies

Saved replies are private Markdown templates. Creating one stores it under Settings → Saved replies.
The list and create commands return numeric IDs. Use the ID to address a particular template.

```powershell
github-cli reply create --title "Needs reproduction" --body "Which version reproduces the issue?"
github-cli reply list
github-cli reply show 12345
github-cli reply edit 12345 --body "Which version and operating system reproduce the issue?"
github-cli reply delete 12345
```

## Repository and organization settings

Repository commands take an `OWNER/REPOSITORY` argument. Organization commands take `--org NAME`.
Settings changes require the corresponding administrative permissions.

```powershell
github-cli repo social-preview alice/demo --image C:/pictures/preview.png
github-cli repo social-preview alice/demo --clear
github-cli repo auto-close-issues alice/demo --disable
github-cli repo archive-lfs alice/demo --enable
github-cli repo push-limit alice/demo --maximum 20
github-cli repo review-limits alice/demo
github-cli org avatar --org example-team --file C:/pictures/team.png
github-cli org rename --org example-team --new-name example-team-dev
github-cli org default-labels list --org example-team
github-cli org default-labels create --org example-team --name triage --color 1d76db
github-cli repo deleted-list --owner alice
github-cli repo wiki-edit-restriction alice/demo
github-cli repo discussion-categories list alice/demo
github-cli org issue-deletion --org example-team
github-cli org pins --org example-team --audience public --repo example-team/demo
github-cli team avatar --org example-team --team maintainers
```

The organization rename command follows the original organization's numeric ID across
the namespace change. The repository social-preview command reads back the uploaded
image or confirms that GitHub restored the default. GitHub controls which settings are
available for a repository's visibility and the selected account.

Organization pins have separate public and member lists. Repeat `--repo` in the
desired order, or pass `--clear` for the selected audience. On a new organization,
GitHub's onboarding notice can hide the saved pins. Dismissing it on the overview
makes the current selection visible for verification.

### Personal account lifecycle

`account rename --new-name NEW` changes the signed-in user's login. After a successful
rename, update the username in the private account file and select the new login on
future commands. `account delete` permanently closes the personal account and requires
both `--confirm-username` and the `--confirmation-text` from GitHub's dialog. GitHub
may disable closure when the account owns an organization. Live tests inspected both
controls and used fixtures for the final account mutations.

See the [command inventory](website-coverage.md) for individual preferences, API alternatives and test coverage.

## Project Insights and built-in workflows

Use the project number from its URL. An organization-owned project also requires
`--organization ORG`. List charts or workflows first and use the identifier from that result.

```powershell
github-cli project chart list --project 1
github-cli project chart create --project 1 --name "Open work"
github-cli project chart set-query --project 1 --chart 123 --query "is:open"
github-cli project workflow list --project 1 --organization example-team
```

## Inspect or close the browser

```powershell
github-cli browser status --account alice
github-cli browser close --account alice
```

The session is saved per account. These commands take a username and skip the
default account file. To attach through the Chrome DevTools Protocol, pass
`--cdp URL` for the saved Chrome process with the matching profile and route.
Use `--log-dir PATH` for named action diagnostics. [Action logs](action-logging.md)

## Use the Python client

```python
import asyncio
from pathlib import Path

from github_cli import GitHubClient, load_accounts, select_account

account = select_account(load_accounts(Path("github_acc.txt")), "alice")
client = GitHubClient(account=account)
asyncio.run(client.login())
```

The client also exposes `create_pat`, `create_org`, `browser_status`, and
`browser_close` as async methods. The corresponding profile methods are
`profile_avatar(image=..., reset=...)`, `profile_edit(pronouns=..., timezone=...,
show_local_time=...)`, `profile_pins(items=...)`, and `profile_visibility(private=...,
private_contributions=..., achievements=...)`. Calling them without arguments
reads the settings. Passing `items=[]` clears the pins.

## Developer checks

The public source archive includes the test suite and its loopback fixture.
From the public checkout, install the development extra alongside the
adjacent public framework and its Zendriver backend.

```powershell
python -m pip install ..\website_cli ..\website_cli\plugins\zendriver ".[browser,dev]"
python -m pytest
```

Install the [public Spinneret provider](#use-spinneret) to exercise the
Spinneret workflow against its test fixture. To include the opt-in Chrome
tests against local pages, set `WEBSITE_CLI_TEST_BROWSERS=1`.
