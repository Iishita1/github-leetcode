#!/usr/bin/env python3
"""
LeetCode → GitHub Sync Agent
============================
Polls LeetCode for recent *Accepted* submissions and pushes them to a
configurable GitHub repository.

Targets:
- Only Accepted submissions are recorded (failed attempts are ignored).
- Pushes go to TARGET_REPO, which can be different from the repo hosting
  this agent.
- Rewrites a problem's solution only when a newer accepted submission
  has different code (compared by SHA-256 hash), avoiding redundant commits.
"""

import base64
import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

# ──────────────────────────────────────────────────────────────
# Configuration (via environment variables)
# ──────────────────────────────────────────────────────────────
LEETCODE_USERNAME = os.environ.get("LEETCODE_USERNAME", "")
LEETCODE_SESSION = os.environ.get("LEETCODE_SESSION", "")
LEETCODE_CSRF = os.environ.get("LEETCODE_CSRF_TOKEN", "")

GITHUB_TOKEN = os.environ.get("GH_TOKEN", "")
TARGET_OWNER = os.environ.get("TARGET_REPO_OWNER", "")
TARGET_REPO = os.environ.get("TARGET_REPO_NAME", "")
TARGET_BRANCH = os.environ.get("TARGET_BRANCH", "main")

RECENT_LIMIT = int(os.environ.get("RECENT_LIMIT", "100"))
DRY_RUN = os.environ.get("DRY_RUN", "false").lower() == "true"

LEETCODE_GRAPHQL = "https://leetcode.com/graphql"
GITHUB_API = "https://api.github.com"

STATE_FILE = Path("synced_submissions.json")

# Language → file extension mapping
LANG_EXT = {
    "cpp": "cpp", "c++": "cpp", "java": "java", "python": "py",
    "python3": "py", "c": "c", "c#": "cs", "javascript": "js",
    "typescript": "ts", "ruby": "rb", "swift": "swift", "golang": "go",
    "go": "go", "scala": "scala", "kotlin": "kt", "rust": "rs",
    "php": "php", "racket": "rkt", "erlang": "erl", "elixir": "ex",
    "dart": "dart", "shell": "sh", "sql": "sql", "pandas": "py",
}

# ──────────────────────────────────────────────────────────────
# LeetCode client
# ──────────────────────────────────────────────────────────────
def leetcode_graphql(query: str, variables: Dict[str, Any]) -> Dict[str, Any]:
    """Send a GraphQL request to LeetCode with session authentication."""
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0 (compatible; LeetCodeSyncAgent/1.0)",
        "x-csrftoken": LEETCODE_CSRF,
        "Referer": "https://leetcode.com/",
        "Origin": "https://leetcode.com",
    }
    cookies = {
        "LEETCODE_SESSION": LEETCODE_SESSION,
        "csrftoken": LEETCODE_CSRF,
    }
    resp = requests.post(
        LEETCODE_GRAPHQL,
        json={"query": query, "variables": variables},
        headers=headers,
        cookies=cookies,
        timeout=30,
    )
    resp.raise_for_status()
    payload = resp.json()
    if "errors" in payload:
        raise RuntimeError(f"LeetCode GraphQL error: {payload['errors']}")
    return payload.get("data", {})


def fetch_recent_accepted(limit: int = 100) -> List[Dict[str, Any]]:
    """Fetch recent Accepted submissions for the configured user."""
    query = """
    query recentAcSubmissions($username: String!, $limit: Int!) {
      recentAcSubmissionList(username: $username, limit: $limit) {
        id
        title
        titleSlug
        timestamp
      }
    }
    """
    data = leetcode_graphql(query, {"username": LEETCODE_USERNAME, "limit": limit})
    subs = data.get("recentAcSubmissionList", []) or []
    # Defensive filter: keep only entries that have the fields we need.
    return [s for s in subs if s.get("id") and s.get("titleSlug")]


def fetch_submission_details(submission_id: str) -> Optional[Dict[str, Any]]:
    """Fetch full code + language + problem metadata for one submission."""
    query = """
    query submissionDetails($submissionId: ID!) {
      submissionDetail(submissionId: $submissionId) {
        code
        lang
        question {
          questionId
          title
          titleSlug
        }
      }
    }
    """
    data = leetcode_graphql(query, {"submissionId": submission_id})
    return data.get("submissionDetail")


# ──────────────────────────────────────────────────────────────
# GitHub client
# ──────────────────────────────────────────────────────────────
def github_headers() -> Dict[str, str]:
    return {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def github_get_file(path: str) -> Optional[Dict[str, Any]]:
    """Return the file metadata (including sha) if it exists, else None."""
    url = f"{GITHUB_API}/repos/{TARGET_OWNER}/{TARGET_REPO}/contents/{path}"
    resp = requests.get(url, headers=github_headers(), params={"ref": TARGET_BRANCH})
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    return resp.json()


def github_upsert_file(path: str, content: str, message: str) -> bool:
    """
    Create or update a file in the target repository.
    Returns True if a commit was made, False if content was unchanged.
    """
    existing = github_get_file(path)
    encoded = base64.b64encode(content.encode("utf-8")).decode("ascii")

    if existing:
        # If the content is identical (same sha), skip.
        existing_sha = existing.get("sha")
        # Compare by decoding existing content
        existing_b64 = existing.get("content", "").replace("\n", "")
        if existing_b64 == encoded:
            return False

        payload = {
            "message": message,
            "content": encoded,
            "sha": existing_sha,
            "branch": TARGET_BRANCH,
        }
        url = f"{GITHUB_API}/repos/{TARGET_OWNER}/{TARGET_REPO}/contents/{path}"
        resp = requests.put(url, headers=github_headers(), json=payload)
        resp.raise_for_status()
        return True
    else:
        payload = {
            "message": message,
            "content": encoded,
            "branch": TARGET_BRANCH,
        }
        url = f"{GITHUB_API}/repos/{TARGET_OWNER}/{TARGET_REPO}/contents/{path}"
        resp = requests.put(url, headers=github_headers(), json=payload)
        resp.raise_for_status()
        return True


# ──────────────────────────────────────────────────────────────
# State management
# ──────────────────────────────────────────────────────────────
def load_state() -> Dict[str, Dict[str, str]]:
    """Load synced_submissions.json: {titleSlug: {submissionId, codeHash}}."""
    if not STATE_FILE.exists():
        return {}

    raw = STATE_FILE.read_text(encoding="utf-8").strip()
    if not raw:
        return {}

    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        print("  [warn] synced_submissions.json was invalid/empty; starting fresh")
        return {}


def save_state(state: Dict[str, Dict[str, str]]) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=2, sort_keys=True))


# ──────────────────────────────────────────────────────────────
# Core sync logic
# ──────────────────────────────────────────────────────────────
def code_hash(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def latest_per_problem(subs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Keep only the most recent Accepted submission per problem."""
    latest: Dict[str, Dict[str, Any]] = {}
    for s in subs:
        slug = s["titleSlug"]
        if slug not in latest or int(s["timestamp"]) > int(latest[slug]["timestamp"]):
            latest[slug] = s
    return list(latest.values())


def sync_problem(sub: Dict[str, Any], state: Dict[str, Dict[str, str]]) -> None:
    """Process one accepted submission and push if it's new/different."""
    slug = sub["titleSlug"]
    sub_id = str(sub["id"])

    # If we already processed this exact submission ID, skip.
    prev = state.get(slug)
    if prev and prev.get("submissionId") == sub_id:
        print(f"  [skip] {slug}: submission {sub_id} already synced")
        return

    details = fetch_submission_details(sub_id)
    if not details or not details.get("code"):
        print(f"  [warn] {slug}: could not fetch code for {sub_id}")
        return

    code = details["code"]
    lang = details.get("lang", "unknown")
    ext = LANG_EXT.get(lang.lower(), lang.lower() or "txt")
    path = f"problems/{slug}/solution.{ext}"

    new_hash = code_hash(code)
    old_hash = prev.get("codeHash") if prev else None

    if old_hash == new_hash:
        print(f"  [skip] {slug}: code unchanged (same hash)")
        state[slug] = {"submissionId": sub_id, "codeHash": new_hash}
        return

    title = details.get("question", {}).get("title", slug)
    action = "Update" if old_hash else "Add"
    message = f"{action} LeetCode solution: {title} ({lang})"

    if DRY_RUN:
        print(f"  [dry-run] would {action.lower()} {path}")
    else:
        committed = github_upsert_file(path, code, message)
        if committed:
            print(f"  [{action}] {slug} → {path}")
        else:
            print(f"  [skip] {slug}: GitHub content already identical")

    state[slug] = {"submissionId": sub_id, "codeHash": new_hash}


def main() -> int:
    # Validate configuration
    missing = []
    for name, val in [
        ("LEETCODE_USERNAME", LEETCODE_USERNAME),
        ("LEETCODE_SESSION", LEETCODE_SESSION),
        ("LEETCODE_CSRF_TOKEN", LEETCODE_CSRF),
        ("GH_TOKEN", GITHUB_TOKEN),
        ("TARGET_REPO_OWNER", TARGET_OWNER),
        ("TARGET_REPO_NAME", TARGET_REPO),
    ]:
        if not val:
            missing.append(name)
    if missing:
        print(f"ERROR: missing environment variables: {', '.join(missing)}", file=sys.stderr)
        return 1

    print(f"🔍 Fetching recent Accepted submissions for {LEETCODE_USERNAME} …")
    recent = fetch_recent_accepted(limit=RECENT_LIMIT)
    print(f"   Found {len(recent)} accepted submission(s) in the recent window.")

    if not recent:
        print("   Nothing to do.")
        return 0

    latest = latest_per_problem(recent)
    print(f"   {len(latest)} unique problem(s) to consider.\n")

    state = load_state()
    for sub in latest:
        sync_problem(sub, state)

    save_state(state)
    print(f"\n✅ Sync complete. State saved to {STATE_FILE}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
