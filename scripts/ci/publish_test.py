"""Фиксирует успешную выкладку на TEST. PROD здесь не затрагивается."""

import os
import sys
from pathlib import Path


def _utf8_stdio():
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            continue


_utf8_stdio()

sys.path.insert(0, str(Path(__file__).resolve().parent))

from github_api import GitHubError, request


def summarize(text):
    print(text)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(text + "\n")


def main():
    token = os.environ["GITHUB_TOKEN"]
    repo = os.environ["GITHUB_REPOSITORY"]
    api = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
    target = os.environ["TARGET_SHA"]
    log_url = os.environ.get("WORKFLOW_RUN_URL") or None

    _, commit, _ = request("GET", f"{api}/repos/{repo}/commits/main", token)
    if commit["sha"] != target:
        summarize(
            f"TEST не изменён. Вершина main — `{commit['sha']}`, этот прогон собран из `{target}`."
        )
        return

    _, deployment, _ = request(
        "POST",
        f"{api}/repos/{repo}/deployments",
        token,
        body={
            "ref": "main",
            "sha": target,
            "environment": "TEST",
            "auto_merge": False,
            "required_contexts": [],
            "production_environment": False,
            "description": "Автоматическое обновление TEST после слияния в main",
        },
    )
    deployment_id = deployment["id"]
    try:
        _, commit, _ = request("GET", f"{api}/repos/{repo}/commits/main", token)
        if commit["sha"] != target:
            request(
                "POST",
                f"{api}/repos/{repo}/deployments/{deployment_id}/statuses",
                token,
                body={
                    "state": "inactive",
                    "environment": "TEST",
                    "description": "main уже ушёл вперёд, выкладка не активирована",
                },
            )
            summarize("TEST не изменён: пока шла фиксация, в main пришёл более новый коммит.")
            return
        body = {
            "state": "success",
            "environment": "TEST",
            "description": "TEST обновлён",
        }
        if log_url:
            body["log_url"] = log_url
        request(
            "POST",
            f"{api}/repos/{repo}/deployments/{deployment_id}/statuses",
            token,
            body=body,
        )
    except Exception:
        request(
            "POST",
            f"{api}/repos/{repo}/deployments/{deployment_id}/statuses",
            token,
            body={
                "state": "failure",
                "environment": "TEST",
                "description": "Не удалось обновить TEST",
            },
        )
        raise
    summarize(f"TEST обновлён до `{target}`. PROD не изменялся.")


if __name__ == "__main__":
    try:
        main()
    except GitHubError as error:
        summarize(str(error))
        raise SystemExit(1) from None
