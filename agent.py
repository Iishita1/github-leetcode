import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
import requests

GRAPHQL_URL = "https://leetcode.com"
STATE_FILE = Path("state.json")
SOLUTIONS_DIR = Path("solutions")

LANG_EXTENSIONS = {
    "java": "java",
    "python3": "py",
    "python": "py",
    "cpp": "cpp",
    "c": "c",
    "javascript": "js",
    "typescript": "ts",
    "golang": "go",
    "rust": "rs",
    "mysql": "sql",
}

RECENT_AC_QUERY = """
query recentAcSubmissions($username: String!, $limit: Int!) {
  recentAcSubmissionList(username: $username, limit: $limit) {
    id
    title
    titleSlug
    timestamp
  }
}
"""

SUBMISSION_DETAIL_QUERY = """
query submissionDetails($submissionId: Int!) {
  submissionDetails(submissionId: $submissionId) {
    code
    runtimeDisplay
    memoryDisplay
    lang {
      name
    }
    question {
      questionFrontendId
      title
      titleSlug
      difficulty
    }
  }
}
"""


def make_session() -> requests.Session:
    session_cookie = os.environ["LEETCODE_SESSION"].strip()
    csrf_token = os.environ["LEETCODE_CSRF"].strip()

    s = requests.Session()
    s.cookies.set("LEETCODE_SESSION", session_cookie, domain=".leetcode.com")
    s.cookies.set("csrftoken", csrf_token, domain=".leetcode.com")
    s.headers.update(
        {
            "Content-Type": "application/json",
            "Referer": "https://leetcode.com",
            "Origin": "https://leetcode.com",
            "x-csrftoken": csrf_token,
            "User-Agent": "Mozilla/5.0",
        }
    )
    return s


def graphql_post(session: requests.Session, query: str, variables: dict) -> dict:
    resp = session.post(
        GRAPHQL_URL,
        json={"query": query, "variables": variables},
        timeout=20,
    )
    resp.raise_for_status()
    payload = resp.json()
    if "errors" in payload:
        raise RuntimeError(f"GraphQL error: {payload['errors']}")
    return payload["data"]


def load_state() -> set[str]:
    if not STATE_FILE.exists():
        return set()
    data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return set(data.get("synced_ids", []))


def save_state(synced_ids: set[str]) -> None:
    ordered = sorted(synced_ids, key=lambda x: int(x))
    STATE_FILE.write_text(
        json.dumps({"synced_ids": ordered}, indent=2) + "\n",
        encoding="utf-8",
    )


def safe_slug(text: str) -> str:
    return re.sub(r"[^a-z0-9-]+", "-", text.lower()).strip("-")


def git(*args: str) -> None:
    subprocess.run(["git", *args], check=True)


def write_solution_file(detail: dict) -> Path:
    q = detail["question"]
    qid = str(q["questionFrontendId"]).zfill(4)
    slug = safe_slug(q["titleSlug"])
    difficulty = (q.get("difficulty") or "Unknown").lower()
    lang_name = (detail.get("lang") or {}).get("name", "java").lower()
    ext = LANG_EXTENSIONS.get(lang_name, "txt")

    folder = SOLUTIONS_DIR / difficulty / f"{qid}-{slug}"
    folder.mkdir(parents=True, exist_ok=True)

    comment_prefix = "//" if ext in {"java", "cpp", "c", "js", "ts", "go", "rs"} else "#"
    header = (
        f"{comment_prefix} {q['questionFrontendId']}. {q['title']} ({q['difficulty']})\n"
        f"{comment_prefix} https://leetcode.com{q['titleSlug']}/\n"
        f"{comment_prefix} Runtime: {detail.get('runtimeDisplay', 'N/A')} | "
        f"Memory: {detail.get('memoryDisplay', 'N/A')}\n\n"
    )

    code_path = folder / f"Solution.{ext}"
    code_path.write_text(header + detail["code"].rstrip() + "\n", encoding="utf-8")
    return code_path


def main() -> None:
    username = os.environ["LEETCODE_USERNAME"].strip()
    limit = int(os.environ.get("FETCH_LIMIT", "20"))
    commit_per_problem = os.environ.get("COMMIT_PER_PROBLEM", "true").lower() == "true"

    session = make_session()
    synced_ids = load_state()

    data = graphql_post(
        session,
        RECENT_AC_QUERY,
        {"username": username, "limit": limit},
    )
    recent = data.get("recentAcSubmissionList") or []

    # Process oldest first so commits land in solve order
    new_items = [item for item in reversed(recent) if str(item["id"]) not in synced_ids]
    if not new_items:
        print("No new accepted submissions found.")
        return

    for item in new_items:
        sub_id = int(item["id"])
        time.sleep(1.5)  # Polite delay to avoid rate limits

        detail_data = graphql_post(
            session,
            SUBMISSION_DETAIL_QUERY,
            {"submissionId": sub_id},
        )
        detail = detail_data.get("submissionDetails")
        if not detail or not detail.get("code"):
            print(f"Skipping submission {sub_id} (code unavailable).")
            continue

        file_path = write_solution_file(detail)
        synced_ids.add(str(sub_id))
        save_state(synced_ids)

        if commit_per_problem:
            q = detail["question"]
            solved_at = datetime.fromtimestamp(int(item["timestamp"]), tz=timezone.utc)
            msg = (
                f"Solve {q['questionFrontendId']}. {q['title']} "
                f"[{q['difficulty']}] ({solved_at.strftime('%Y-%m-%d')})"
            )
            git("add", str(file_path), str(STATE_FILE))
            git("commit", "-m", msg)
            print(f"Committed: {msg}")

    if not commit_per_problem:
        git("add", str(SOLUTIONS_DIR), str(STATE_FILE))
        git("commit", "-m", f"Sync {len(new_items)} LeetCode submissions")


if __name__ == "__main__":
    main()
