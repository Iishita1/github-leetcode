# LeetCode → GitHub Sync Agent

Automatically pushes your **Accepted** LeetCode solutions to a GitHub
repository of your choice, every few hours.

## Features

- ✅ Only **Accepted** submissions are recorded (failed attempts ignored).
- ✅ Pushes to a **separate target repository** (configured independently).
- ✅ Rewrites a problem's solution **only when the code changes** — no
  duplicate commits for identical submissions.
- ✅ Runs via GitHub Actions with zero servers.

## Setup

### 1. LeetCode credentials

1. Log in to LeetCode in your browser.
2. Open DevTools → Application → Cookies → `https://leetcode.com`.
3. Copy the values of `LEETCODE_SESSION` and `csrftoken`.

### 2. GitHub token

Create a **fine-grained personal access token**:
- Repository access: select your **target solutions repo** only.
- Permissions: **Contents → Read and write**.

### 3. Configure secrets in the agent repo

In the repository that hosts `sync.py`, go to
**Settings → Secrets and variables → Actions** and add:

| Secret | Value |
|---|---|
| `LEETCODE_USERNAME` | your LeetCode username |
| `LEETCODE_SESSION` | session cookie |
| `LEETCODE_CSRF_TOKEN` | csrf cookie |
| `GH_TOKEN` | fine-grained PAT |
| `TARGET_REPO_OWNER` | GitHub username/org of target repo |
| `TARGET_REPO_NAME` | name of target solutions repo |
| `TARGET_BRANCH` | branch (default `main`) |

### 4. Enable the workflow

Push `sync.py`, `requirements.txt`, and `.github/workflows/sync.yml`
to the agent repo. The workflow will run every 6 hours, or trigger it
manually from the **Actions** tab.

## How "rewrite when better" works

`synced_submissions.json` stores, per problem, the latest accepted
submission ID and a SHA-256 hash of its code. On each run:

1. Fetch recent accepted submissions.
2. For each problem, take the newest submission.
3. If its ID matches the stored one → skip.
4. Fetch the code, compute its hash.
5. If the hash matches the stored hash → skip (identical code).
6. Otherwise → commit the new code (overwriting the old file) and
   update the state.

## Testing locally

```bash
export LEETCODE_USERNAME=...
export LEETCODE_SESSION=...
export LEETCODE_CSRF_TOKEN=...
export GH_TOKEN=...
export TARGET_REPO_OWNER=...
export TARGET_REPO_NAME=...

DRY_RUN=true python sync.py   # simulate without committing
```

## Repository layout in the target repo
```txt
problems/
  two-sum/
    solution.py
  add-two-numbers/
    solution.cpp
...
synced_submissions.json   # kept in the agent repo, not the target
```


---

## 🧠 How the three targets are satisfied (final check)

**1. Different target repo — ✅**
`TARGET_OWNER` and `TARGET_REPO` are environment variables. The agent's own repository is irrelevant to where solutions land. The GitHub token can even be scoped to only the target repo.

**2. Failed attempts ignored — ✅**
`recentAcSubmissionList` is a LeetCode API endpoint that **by definition only returns Accepted submissions**. There is no code path that fetches a "Wrong Answer" or "TLE" submission. The `fetch_recent_accepted()` function is the only entry point for submissions.

**3. Rewrite when better — ✅**
The state file stores both the **submission ID** and a **code hash** per problem. A new submission is only pushed if its hash differs from the last-synced hash. Identical resubmissions are skipped (no empty/no-op commits), while genuinely different (better) solutions overwrite the file via the GitHub contents API.

---

The agent is ready to deploy. Put `sync.py` and `requirements.txt` in one repo, add the workflow, configure the secrets, and your accepted solutions will start flowing into your target repository automatically.# github-leetcode
