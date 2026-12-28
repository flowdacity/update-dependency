# Update dependency

[![CI](https://github.com/flowdacity/update-dependency/actions/workflows/ci.yml/badge.svg)](https://github.com/flowdacity/update-dependency/actions/workflows/ci.yml)

A composite GitHub Action that keeps a dependency pinned in a Dockerfile up to
date. It looks up the newest version of an upstream GitHub repository and, if it
is newer than the one in a line such as

```dockerfile
ARG SOFIA_VERSION="v1.13.17"
```

it changes that version and opens a pull request, using
[flowdacity/create-pull-request](https://github.com/flowdacity/create-pull-request).
It keeps **one** pull request per `branch`: when a newer version appears, the open
pull request is updated instead of opening another one, and it is closed once the
Dockerfile is up to date. So the action can run on a schedule.

The pull request looks like one from Dependabot. It is titled
`[Sofia] Bump Sofia from v1.13.17 to v1.13.20` and contains

- **Release notes** of every release since the pinned version (up to 10), rendered
  like on GitHub. For versions without a GitHub release, the messages of annotated
  tags are used instead.
- **Changelog**: the entries for the new versions, if the upstream repository has a
  `CHANGELOG`, `CHANGES`, `HISTORY`, `NEWS` or `RELEASE_NOTES` file.
- **Commits**: the 10 newest commits and a link to the compare view.

Sections the upstream repository does not provide are left out.

## Usage

```yaml
name: Check for new releases of the dependencies

on:
  schedule:
    - cron: "0 0 * * *"
  workflow_dispatch:

permissions: {}

# Two runs must not work on the same branches at the same time
concurrency:
  group: ${{ github.workflow }}

jobs:
  update:
    name: Update ${{ matrix.name }}
    runs-on: ubuntu-latest
    timeout-minutes: 10
    permissions:
      contents: write
      pull-requests: write
    strategy:
      fail-fast: false
      matrix:
        include:
          - name: Sofia
            repository: https://github.com/freeswitch/sofia-sip
            labels: dependencies, sofia
            branch: updater/sofia-sip
          - name: spandsp
            repository: https://github.com/freeswitch/spandsp
            labels: dependencies, spandsp
            branch: updater/spandsp
    steps:
      - name: Checkout
        uses: actions/checkout@v7
        with:
          persist-credentials: false

      - name: Update ${{ matrix.name }}
        uses: flowdacity/update-dependency@v1 # better: pin a commit SHA
        with:
          repository: ${{ matrix.repository }}
          name: ${{ matrix.name }}
          labels: ${{ matrix.labels }}
          branch: ${{ matrix.branch }}
```

The job has to check out the base branch. Update one dependency per job, as in this
matrix.

### Version formats

A version is a tag that consists of `tag-prefix` and a number that matches
`version-pattern`. By default that is `v1.2.3`. All other tags, such as
`v1.2.3-rc1`, are ignored.

```yaml
# 6.1.6, without a prefix
tag-prefix: ""

# 6.0.9, but never 6.1.0: stay on a release line
tag-prefix: ""
version-pattern: '6\.0\.[0-9]+'

# mr26.0.1.33
tag-prefix: mr
version-pattern: '[0-9]+(\.[0-9]+){3}'
```

If the prefix comes from a matrix, set it for every entry: a missing one is the same
as an empty one.

The newest version is the highest one, not the one released last, so a fix for an old
release line does not hide it. A Dockerfile is never changed to an older version. The
version in the Dockerfile has to match the pattern too. It may leave out the prefix
(`ARG SOFIA_VERSION="1.13.17"`), and then stays without it.

### Which token to use

Pull requests opened with the default `GITHUB_TOKEN` do **not** trigger other
workflows, so CI will not run on them. If CI must run, pass a GitHub App token
(preferred) or a fine-grained personal access token limited to the calling repository
as `token`, and set `commit-user-name` to that account.

`token` only pushes the branch and manages the pull request. The upstream repository is
read with `api-token`.

For the default `GITHUB_TOKEN`, enable the repository setting **Settings → Actions →
General → Allow GitHub Actions to create and approve pull requests**.

## Inputs

| Input | Required | Default | Description |
|---|---|---|---|
| `repository` | yes | | Upstream GitHub repository URL, e.g. `https://github.com/freeswitch/sofia-sip`. |
| `name` | yes | | Human readable dependency name, used in the pull request title and commit message. |
| `labels` | yes | | Pull request labels, comma separated. A label that cannot be added only produces a warning. |
| `branch` | yes | | The one branch the pull request is made from, e.g. `updater/sofia`. The same for every version; it is overwritten, so never push your own commits to it. |
| `version-arg` | no | `<NAME>_VERSION` | Dockerfile `ARG` to update. Defaults to the upper-cased name with spaces and dashes replaced by `_`, plus `_VERSION`. |
| `dockerfile` | no | `Dockerfile` | Path of the Dockerfile to update. |
| `source` | no | `auto` | Where to look for upstream versions: `release`, `tags` or `auto` (releases, then tags if no release has a version). |
| `tag-prefix` | no | `v` | What the version tags start with. |
| `version-pattern` | no | `[0-9]+\.[0-9]+\.[0-9]+` | Regular expression (Python) for the rest of the version tags. |
| `api-token` | no | `${{ github.token }}` | Token for GitHub API requests to the upstream repository and to render the release notes. |
| `token` | no | `${{ github.token }}` | Token used to push the branch and open the pull request. |
| `base-branch` | no | `${{ github.ref_name }}` | Branch the pull request targets. |
| `commit-user-name` | no | `github-actions[bot]` | Login the commit is attributed to; should be the account `token` belongs to (`<app-slug>[bot]` for a GitHub App). |
| `commit-user-id` | no | looked up | Numeric ID of that account. |

## Outputs

| Output | Description |
|---|---|
| `updated` | `true` if a newer upstream version was found. |
| `local-version` | Version currently pinned in the Dockerfile. |
| `upstream-version` | Tag of the newest upstream version. |
| `upstream-url` | URL of the newest upstream version. |
| `result` | What happened to the pull request: `created`, `updated`, `unchanged`, `declined`, `closed` or `up-to-date`, see [create-pull-request](https://github.com/flowdacity/create-pull-request#outputs). |
| `pull-request-created` | `true` if this run opened a pull request (`false` if, for example, it updated the open one). |
| `pull-request-url` | URL of the pull request this run opened, updated, closed or left as it is (empty if there is none). |

## Behaviour

- Only the version in the matching `ARG` lines is changed, and only the Dockerfile is
  committed. If the argument is repeated in several build stages, all lines are updated.
  They must have the same version.
- An update that was declined, by closing its pull request, is not offered again. The
  next version is.
- The action fails instead of overwriting commits that somebody else pushed to the
  branch.
- The action fails, and leaves an open pull request as it is, if the version in the
  Dockerfile or upstream cannot be determined.
- Upstream release notes, changelogs and commit messages are treated as untrusted. They
  are truncated to keep the body under GitHub's size limit, `@mentions` and issue
  references are broken up so that the pull request does not notify strangers or link
  unrelated issues, and links to upstream issues go through `redirect.github.com` (as
  Dependabot does) so that they do not show up in the upstream issues.
- Upstream tags are only accepted if they consist of `[A-Za-z0-9._+-]`.

## Development

The scripts and tests need Python 3.10 or newer and no packages:

```bash
python3 -m unittest discover -s tests
```

## License

This project is licensed under the GPL v3 license - see the [LICENSE](LICENSE) file for details.
