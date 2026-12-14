# GitHub.com command coverage

This inventory covers an existing personal account, repositories it administers and standalone GitHub Free organizations. Run `github-cli GROUP --help` for syntax. The same commands are available under `website-cli github`. The examples in the [usage guide](usage.md) include account selection and result handling.

An explicit `--account-file` selects every account in the file. Use repeated
`--account` options to select specific accounts. `--proxy-file` assigns
distinct endpoints to saved sessions. Spinneret leases cover one browser
operation per account. [Concurrency and proxy setup](usage.md#run-several-accounts)

## Personal accounts

| Commands | Website action |
| --- | --- |
| `profile avatar`, `edit`, `pins`, `visibility`, `activity-overview` | Upload or reset a picture, set pronouns and local time, order pinned repositories and gists, change profile and achievement visibility, and show or hide the contribution activity overview. |
| `profile achievement list`, `hide`, `show` | List the badge identifiers offered by the profile and change one earned badge's visibility. |
| `account default-branch`, `commit-comments` | Choose the initial branch for future personal repositories and the default for commit comments in owned repositories. |
| `account primary-email`, `backup-email` | Select an existing address or backup policy from the account email settings. |
| `account block-email-pushes` | Protect a private email from being exposed in command-line pushes. A read reports whether the control is available. |
| `account vigilant-mode` | Toggle how GitHub displays verification badges for the account's unsigned commits. |
| `account rename`, `delete` | Rename or permanently close the signed-in personal account. The final submissions were tested using fixtures. |
| `account routing list`, `set`, `remove` | Manage organization-specific delivery of notifications to the account's verified addresses. |
| `account notifications filters list`, `create`, `edit`, `delete` | Manage the private named queries in the notifications inbox. |
| `account inbox-view query`, `sort`, `group` | Choose which notifications appear by default, their sort order and whether to group them by date or repository. |
| `account inbox list`, `save`, `unsave`, `mark-unread` | Find the website's notification IDs in an inbox view and change a single notification by ID. |
| `saved-search list`, `create`, `update`, `delete` | Manage reusable queries in GitHub's global search box. |
| `account successor show`, `invite`, `remove` | Manage the GitHub account successor designation. Invitation and removal use synthetic tests. |
| `reply list`, `show`, `create`, `edit`, `delete` | Manage personal saved Markdown replies by numeric ID. |
| `pat create`, `list`, `revoke` | Create a classic token, list owned classic or fine-grained token metadata, and revoke one token by kind and numeric ID. |

Each name below is a command. For example, `github-cli account appearance tab-size` reads the selected width and its choices.

| Command prefix | Named settings |
| --- | --- |
| `account appearance` | `theme-mode`, `theme`, `light-theme`, `dark-theme`, `contrast`, `light-contrast`, `dark-contrast`, `emoji-skin-tone`, `tab-size`, `monospace-markdown` |
| `account accessibility` | `character-keys`, `search-shortcut`, `command-shortcut`, `animated-images`, `link-underlines`, `hovercards`, `paste-formatted-link`, `screen-reader-hint` |
| `account notifications` | `default-email`, `watching`, `participating`, `email-updates`, `actions`, `dependabot-alerts`, `dependabot-digest`, `security-campaign-emails`, `agent-sessions`, `deploy-key-emails`, `in-product-messages` |

GitHub displays some preferences conditionally. For example, theme mode determines which theme pickers are active. Use a read on the target account to obtain the accepted values. [GitHub account settings](https://docs.github.com/en/account-and-profile/how-tos/account-settings) · [Notification settings](https://docs.github.com/en/subscriptions-and-notifications/get-started/configuring-notifications)

## Repositories and organizations

| Commands | Website action |
| --- | --- |
| `repo social-preview` | Inspect, upload or clear the social-preview image on a repository that exposes the control. |
| `repo auto-close-issues` | Set whether merging a pull request automatically closes linked issues. |
| `repo archive-lfs` | Include or omit Git LFS content in source archives. |
| `repo push-limit` | Set or disable the maximum number of branches and tags that can be updated in one push. |
| `repo review-limits` | Restrict who can leave pull request reviews. |
| `repo deleted-list`, `restore` | Identify recoverable repositories by numeric ID and restore the selected repository. GitHub can take up to an hour to list a recently deleted repository. |
| `repo wiki-edit-restriction` | Control whether only collaborators may edit a public repository's wiki. |
| `repo discussion-categories`, `discussion-sections` | List, create, update and delete the categories and sections in a repository with Discussions enabled. |
| `repo reports permissions`, `list`, `show`, `resolve`, `unresolve` | Manage contributor reporting and reported content in a public organization repository. Use the full content URL, including any comment anchor, to identify a report. |
| `org create`, `rename`, `avatar` | Create a standalone Free organization, change its namespace or profile picture, or set its private Gravatar address. |
| `org team-creation`, `default-branch`, `default-labels` | Set member team-creation permissions, choose the default branch for new repositories, and manage the default issue labels applied to new repositories. |
| `org commit-comments`, `archive`, `unarchive` | Set the default for commit comments, or archive and unarchive the organization. GitHub leaves previously archived repositories archived after the organization is unarchived. |
| `org issue-deletion`, `repository-visibility-changes`, `repository-deletion-transfer`, `project-visibility-changes` | Choose who may delete issues, change repository or project visibility, or transfer and delete repositories. |
| `org repository-app-installation`, `ruleset-branch-rename` | Allow repository administrators to install GitHub Apps or rename branches covered by organization rules. |
| `org discussions`, `discussions-source` | Enable organization Discussions and select the organization-owned repository that hosts them. |
| `org oauth-restrictions` | Require owner approval before member-authorized OAuth apps can access the organization's resources, or remove that restriction. |
| `org token-policy fine-grained-access`, `classic-access`, `fine-grained-lifetime`, `classic-lifetime`, `fine-grained-approval` | Set which personal tokens can access organization resources, their maximum lifetime and whether a fine-grained token needs approval. |
| `team avatar`, `parent-request` | Upload a team picture or request a new parent team. GitHub can apply the parent change directly when the actor has permission over both teams. |
| `org pins` | Read, replace, reorder or clear an organization's profile pins for the public or member audience. |

GitHub documents the required roles for repository settings and distinguishes requests to change team hierarchy from direct administrator changes. Restricting OAuth apps makes organization-owner approval part of the access process. [Repository settings](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/managing-repository-settings) · [Parent team requests](https://docs.github.com/en/organizations/organizing-members-into-teams/requesting-to-add-or-change-a-parent-team) · [OAuth access restrictions](https://docs.github.com/en/organizations/managing-oauth-access-to-your-organizations-data/enabling-oauth-app-access-restrictions-for-your-organization)

## Projects

| Commands | Website action |
| --- | --- |
| `project chart list`, `show`, `create`, `duplicate`, `rename`, `configure`, `delete` | Manage Insights charts, filters, chart layout, axes and grouping. The options depend on the chart type and the project's fields. |
| `project workflow list`, `show`, `enable`, `disable`, `rename`, `configure` | Inspect and change a project's built-in workflows, including their triggers and resulting status. |
| `project chart set-layout`, `set-x-axis`, `set-y-axis`, `set-group-by`, `set-number-field`, `set-query` | Change one chart setting. |
| `project workflow set-status`, `set-trigger-status`, `set-content-types`, `set-query`, `set-repository` | Change one condition or resulting status on a supported built-in workflow. |

Identify a personal project by the number in its URL. Pass the organization option for an organization-owned project. The public GraphQL API supports deleting project workflows. [Project Insights](https://docs.github.com/en/issues/planning-and-tracking-with-projects/viewing-insights-from-your-project/creating-charts) · [GraphQL mutations](https://docs.github.com/en/graphql/reference/mutations#deleteprojectv2workflow)

## Actions with a public API

The comparison used the GitHub.com REST description, the public GraphQL schema and GitHub Docs on December 3, 2026. For example, GraphQL can read saved replies and a repository's social-preview image. Their maintenance workflows still use the website. [REST description](https://github.com/github/rest-api-description/blob/main/descriptions/api.github.com/api.github.com.json) · [Public GraphQL schema](https://docs.github.com/en/graphql/overview/public-schema)

| Action | Public interface |
| --- | --- |
| Invite a person to an organization | `POST /orgs/{org}/invitations` accepts an email or GitHub user ID and a role. An organization owner can call it with `gh api`. [Organization invitations](https://docs.github.com/en/rest/orgs/members#create-an-organization-invitation) |
| Update a user's display name, bio, location, company or website | `PATCH /user`. [Authenticated user](https://docs.github.com/en/rest/users/users#update-the-authenticated-user) |
| Change the default branch of an existing repository | `PATCH /repos/{owner}/{repo}`. The account and organization commands here set the default for future repositories. [Update a repository](https://docs.github.com/en/rest/repos/repos#update-a-repository) |
| Add users to a team or invite a repository collaborator | The REST API supports team membership and repository invitations. [Team membership](https://docs.github.com/en/rest/teams/members#add-or-update-team-membership-for-a-user) · [Repository collaborators](https://docs.github.com/en/rest/collaborators/collaborators#add-a-repository-collaborator) |
| Edit team name, privacy, notifications, parent or automatic review assignment | Team administrators can edit a team through REST. The public GraphQL API supports automatic review assignment. [Update a team](https://docs.github.com/en/rest/teams/teams#update-a-team) · [Review assignments](https://docs.github.com/en/graphql/reference/mutations#updateteamreviewassignment) |
| Create, update or delete Project views, including changing a view's layout | The public GraphQL schema includes `createProjectV2View`, `updateProjectV2View` and `deleteProjectV2View`. [GraphQL mutations](https://docs.github.com/en/graphql/reference/mutations#updateprojectv2view) |
| Export personal repository and profile data | GitHub documents the User Migration API as an alternative to the website's account export. [Request an account archive](https://docs.github.com/en/get-started/archiving-your-github-personal-account-and-public-repositories/requesting-an-archive-of-your-personal-accounts-data) |

## Coverage boundaries

GitHub varies the controls it offers by role, plan, repository visibility and organization policy. The command tables describe the implemented surface. Enterprise administration, paid billing and separate products such as Marketplace are deferred.

Further website workflows include pinning or transferring individual discussions, converting an issue to a discussion, reviewing a specific organization's OAuth app request, creating fine-grained personal tokens, and verifying organization domains. Domain verification requires control of the relevant DNS records. Personal passkeys, 2FA and recovery methods can require a device or proof of account control. Converting a personal account to an organization permanently changes that account and requires a successor owner. [Discussions](https://docs.github.com/en/discussions) · [Organization security](https://docs.github.com/en/organizations/keeping-your-organization-secure) · [Account authentication](https://docs.github.com/en/authentication)

## Verification

The public source archive includes the test suite and opt-in headless Chrome
checks that use local pages. The suite exercises the GitHub workflow adapters,
browser ownership, proxy files, and Spinneret lease cleanup. [Developer checks](usage.md#developer-checks)
