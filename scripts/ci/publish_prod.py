"""Отдельное действие: выпустить на PROD коммит, который уже прошёл TEST."""

import hashlib
import os
import subprocess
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

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))

from github_api import GitHubError, paginate, request
from prod_gate import (
    ProdGateError,
    current_prod_sha,
    main_contains_sha,
    normalize_sha,
    promotion_decision,
    verified_test_shas,
)


def summarize(text):
    print(text)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(text + "\n")


def main():
    if os.environ.get("CONFIRM") != "PROD":
        raise ProdGateError("Чтобы выпустить PROD, введите PROD. PROD не изменён.")
    if os.environ.get("SOURCE_REF") != "refs/heads/main":
        raise ProdGateError("Запустите действие из ветки main. PROD не изменён.")

    token = os.environ["GITHUB_TOKEN"]
    repo = os.environ["GITHUB_REPOSITORY"]
    api = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
    requested = normalize_sha(os.environ.get("REQUESTED_SHA", ""))

    _, main_commit, _ = request("GET", f"{api}/repos/{repo}/commits/main", token)
    main_tip = main_commit["sha"]
    target = requested or main_tip
    _, comparison, _ = request("GET", f"{api}/repos/{repo}/compare/{target}...main", token)
    on_main = main_contains_sha(comparison["status"])

    test_deployments = paginate(
        f"{api}/repos/{repo}/deployments?environment=TEST&per_page=100",
        token,
    )
    test_statuses = _statuses(api, repo, token, test_deployments)
    prod_deployments = paginate(
        f"{api}/repos/{repo}/deployments?environment=PROD&per_page=100",
        token,
    )
    prod_statuses = _statuses(api, repo, token, prod_deployments)
    decision = promotion_decision(
        requested,
        main_tip,
        on_main,
        verified_test_shas(test_deployments, test_statuses),
        current_prod_sha(prod_deployments, prod_statuses),
    )
    if decision is None:
        summarize(f"PROD уже содержит `{target}`. Новый выпуск не создан. TEST не изменялся.")
        return

    subprocess.check_call(["git", "checkout", "--detach", decision], cwd=ROOT)
    # Сборку импортируем после checkout: выпуск собирается скриптом из проверенного коммита.
    from desktop_build import build_desktop

    archive = build_desktop()
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    short = decision[:7]
    tag = f"prod-{version}-{short}"
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()

    _, deployment, _ = request(
        "POST",
        f"{api}/repos/{repo}/deployments",
        token,
        body={
            "ref": "main",
            "sha": decision,
            "environment": "PROD",
            "auto_merge": False,
            "required_contexts": [],
            "production_environment": True,
            "description": f"Выпуск PROD {version} из проверенного TEST",
        },
    )
    deployment_id = deployment["id"]
    release = None
    created = False
    try:
        release, created = _ensure_release(api, repo, token, tag, decision, version, short, digest, archive.name)
        _ensure_asset(token, release, archive)
        _status(api, repo, token, deployment_id, "success", f"PROD {version} выпущен")
    except Exception:
        try:
            _status(api, repo, token, deployment_id, "failure", "Выпуск PROD не завершён")
        except GitHubError:
            pass
        if created and release is not None:
            try:
                _delete_release(api, repo, token, release)
            except GitHubError:
                pass
        raise
    summarize(
        f"PROD выпущен: `{tag}`, коммит `{decision}`. TEST не изменялся. Предыдущие выпуски на месте."
    )


def _statuses(api, repo, token, deployments):
    found = {}
    for deployment in deployments:
        found[deployment["id"]] = paginate(
            f"{api}/repos/{repo}/deployments/{deployment['id']}/statuses?per_page=100",
            token,
        )
    return found


def _ensure_release(api, repo, token, tag, sha, version, short, digest, archive_name):
    status, existing, _ = request(
        "GET",
        f"{api}/repos/{repo}/releases/tags/{tag}",
        token,
        accept_status=(404,),
    )
    if status != 404 and existing:
        _require_same_commit(api, repo, token, tag, sha)
        return existing, False
    _, release, _ = request(
        "POST",
        f"{api}/repos/{repo}/releases",
        token,
        body={
            "tag_name": tag,
            "target_commitish": sha,
            "name": f"PROD {version} ({short})",
            "body": (
                "PROD собран из коммита, который уже был успешно выложен на TEST.\n\n"
                f"SHA: {sha}\n"
                f"sha256 {archive_name}: {digest}\n\n"
                "Стенд TEST этим действием не изменяется. Предыдущие выпуски PROD остаются доступны."
            ),
            "draft": False,
            "prerelease": False,
            "make_latest": "true",
            "generate_release_notes": False,
        },
    )
    return release, True


def _require_same_commit(api, repo, token, tag, sha):
    _, ref, _ = request("GET", f"{api}/repos/{repo}/git/ref/tags/{tag}", token)
    if ref["object"]["sha"] != sha:
        raise ProdGateError(f"Метка {tag} уже указывает на другой коммит. PROD не изменён.")


def _ensure_asset(token, release, archive):
    assets = release.get("assets") or []
    if any(asset.get("name") == archive.name for asset in assets):
        return
    upload_url = release["upload_url"].split("{", 1)[0]
    request(
        "POST",
        f"{upload_url}?name={archive.name}",
        token,
        data=archive.read_bytes(),
        content_type="application/zip",
    )


def _delete_release(api, repo, token, release):
    request(
        "DELETE",
        f"{api}/repos/{repo}/releases/{release['id']}",
        token,
        accept_status=(404,),
    )
    request(
        "DELETE",
        f"{api}/repos/{repo}/git/refs/tags/{release['tag_name']}",
        token,
        accept_status=(404, 422),
    )


def _status(api, repo, token, deployment_id, state, description):
    request(
        "POST",
        f"{api}/repos/{repo}/deployments/{deployment_id}/statuses",
        token,
        body={"state": state, "environment": "PROD", "description": description},
    )


if __name__ == "__main__":
    try:
        main()
    except (GitHubError, ProdGateError, subprocess.CalledProcessError) as error:
        summarize(str(error))
        raise SystemExit(1) from None
