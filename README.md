# GitHub browser CLI

`github-cli` automates tasks that require the GitHub website because GitHub’s
public APIs and official CLI (`gh`) lack an equivalent operation. It supports
two-factor authentication (2FA), runs commands across multiple accounts
concurrently, and assigns separate proxies through a proxy file or
[Spinneret](https://github.com/TikHub/Spinneret). Uses [website-cli](https://github.com/TheKevinWang/website_cli) web automation framework. 

## Examples

**Create classic personal access tokens for every account in `github_acc.txt`.**
Run up to two accounts at a time with one Spinneret lease per account. The
JSON contains each created token. The command requests every scope on the
form and selects no expiration.

```powershell
github-cli pat create --name my-tool --account-file github_acc.txt --concurrency 2 --proxy-source spinneret --operation-timeout 90
```

**Create a GitHub Free organization.** Replace `example-team` with an available
organization name and supply your contact email.

```powershell
github-cli org create --account alice --name example-team --email owner@example.test
```

**Save a reply for bug reports.** Store a question you often ask when an issue
is missing details. You can insert it later when commenting on an issue.

```powershell
github-cli reply create --account alice --title "Reproduction steps" --body "Which version are you using, and what steps reproduce the problem?"
```

**Set the preview image for a repository.** With admin access to `alice/demo`,
upload the image people will see when someone shares a link to the repository.

```powershell
github-cli repo social-preview alice/demo --account alice --image .\preview.png
```

**List profile pins.** See which items are pinned and which repositories and
gists are eligible to pin.

```powershell
github-cli profile pins --account alice
```

## Setup

Use Python 3.11+ with Chrome or Chromium installed. From the public
`github_cli` checkout, install this package along with the framework and
Zendriver plugin from the adjacent public `website_cli` directory.

Use a dedicated virtual environment on Windows or Linux. The distributions
are `website-cli-github` and `website-cli-community`. The two editions share
an import path and command names, so keep them in separate environments.
The following PowerShell commands are for Windows.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install ..\website_cli ..\website_cli\plugins\zendriver ".[browser]"
```

GitHub CLI inherits the host route by default. Select an HTTP, HTTPS, or SOCKS5
endpoint with `--proxy` or assign endpoints to saved sessions with
`--proxy-file`. For the PAT example, install the `spinneret` extra with the
public Website CLI plugin and TikHub Spinneret SDK 0.1.5. Configure a pool
with one simultaneous lease per proxy. Each Spinneret browser
closes when its command ends. [Spinneret setup](docs/usage.md#use-spinneret)

By default the CLI reads `github_acc.txt` in the current directory.
Add one account per line in the form
`username:email:password:TOTP-secret`. Keep the account file and generated tokens
outside version control.

**Two-factor authentication (2FA).** For authenticator-app 2FA, put the Base32
setup key in the last field. The CLI generates the current six-digit code and
enters it when GitHub prompts. To enter the code yourself, leave that field
empty and keep the trailing colon. Complete passkey and security-key prompts
in the browser.

## How it works

GitHub CLI is built on the Website CLI framework. The framework runs operations,
schedules concurrent account jobs, manages Chrome sessions through Zendriver,
and handles Spinneret leases through its provider. GitHub CLI defines the
GitHub-specific steps, including checking the signed-in account, filling
forms, and verifying the result.

Both `github-cli` and `website-cli github` use the same Python client,
`GitHubClient`, to run these workflows.

Pass `--account-file` to select the entire file, or repeat `--account` to
select specific accounts. Use `--concurrency` to set how many run at once.
[Concurrency and proxy examples](docs/usage.md#run-several-accounts)

[Command reference](docs/website-coverage.md) · [Action logs](docs/action-logging.md) · [Developer checks](docs/usage.md#developer-checks)
