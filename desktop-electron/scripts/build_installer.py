from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path


ELECTRON_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ELECTRON_ROOT.parent
DESKTOP_ROOT = REPO_ROOT / "desktop"
# Платформа агентов (кнопка «+» на странице «Создать») — общая с Orchestrator.
AGENT_PLATFORM_ROOT = REPO_ROOT / "orchestrator" / "agent-platform"
RUNTIME_ROOT = ELECTRON_ROOT / ".installer-runtime"
CACHE_ROOT = RUNTIME_ROOT / ".cache"

NODE_VERSION = os.environ.get("CONSTRUCTOR_INSTALLER_NODE_VERSION", "22.13.1")


def run(cmd: list[str], *, cwd: Path, env: dict[str, str] | None = None) -> None:
    print("+ " + " ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=str(cwd), env=env, check=True)


def tool(name: str, *, env: dict[str, str] | None = None) -> str:
    search_path = (env or os.environ).get("PATH")
    found = shutil.which(name, path=search_path)
    if found:
        return found
    if os.name == "nt":
        found = shutil.which(f"{name}.cmd", path=search_path)
        if found:
            return found
    return name


def build_env() -> dict[str, str]:
    env = dict(os.environ)
    raw_path = env.get("PATH") or env.get("Path") or ""
    blocked = (
        str(RUNTIME_ROOT / "node").lower(),
        str(ELECTRON_ROOT / "release").lower(),
    )
    parts = []
    for item in raw_path.split(os.pathsep):
        folded = item.lower()
        if any(folded.startswith(prefix) for prefix in blocked):
            continue
        parts.append(item)
    env["PATH"] = os.pathsep.join(parts)
    env["Path"] = env["PATH"]
    return env


def download(url: str, dest: Path) -> None:
    if dest.is_file():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    print(f"download {url}", flush=True)
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    urllib.request.urlretrieve(url, tmp)
    tmp.replace(dest)


def reset_dir(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True, exist_ok=True)


def copy_tree_contents(src: Path, dest: Path) -> None:
    reset_dir(dest)
    for item in src.iterdir():
        target = dest / item.name
        if item.is_dir():
            shutil.copytree(item, target)
        else:
            shutil.copy2(item, target)


def read_env_value(env_path: Path, name: str) -> str:
    if not env_path.is_file():
        return ""
    prefix = f"{name}="
    for raw in env_path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or not line.startswith(prefix):
            continue
        value = line[len(prefix) :].strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        return value.strip()
    return ""


def existing_backend_url(env_path: Path) -> str:
    if not env_path.is_file():
        return ""
    for raw in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key.strip() == "BACKEND_URL":
            return value.strip().strip("\"'").rstrip("/")
    return ""


LAN_BACKEND = "http://192.168.1.157:7812"
LOCAL_DATABASE = re.compile(r"@(127\.0\.0\.1|localhost|\[::1\])(?=[:/?]|$)", re.IGNORECASE)


def detect_backend_url() -> str:
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("8.8.8.8", 80))
        host = sock.getsockname()[0]
        sock.close()
    except OSError:
        host = "127.0.0.1"
    return f"http://{host}:7812"


def set_env_key(env_path: Path, key: str, value: str) -> None:
    lines: list[str] = []
    found = False
    if env_path.is_file():
        lines = env_path.read_text(encoding="utf-8", errors="replace").splitlines()
    next_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("#") or "=" not in line:
            next_lines.append(line)
            continue
        left, _right = line.split("=", 1)
        if left.strip() == key:
            next_lines.append(f"{key}={value}")
            found = True
        else:
            next_lines.append(line)
    if not found:
        next_lines.append(f"{key}={value}")
    env_path.write_text("\n".join(next_lines).rstrip() + "\n", encoding="utf-8")


def prepare_env(backend_url: str) -> str:
    env_path = DESKTOP_ROOT / ".env"
    if not env_path.is_file():
        example = DESKTOP_ROOT / ".env.example"
        if example.is_file():
            shutil.copy2(example, env_path)
        else:
            env_path.write_text("", encoding="utf-8")

    chosen = backend_url.strip().rstrip("/")
    if not chosen:
        current = existing_backend_url(env_path)
        if current and "127.0.0.1" not in current and "localhost" not in current.lower():
            chosen = current
        else:
            chosen = LAN_BACKEND
    set_env_key(env_path, "BACKEND_URL", chosen)
    print(f"backend url: {chosen}", flush=True)
    ensure_cursor_api_key(env_path)
    ensure_gemini_api_key(env_path)
    return chosen


def ensure_cursor_api_key(env_path: Path) -> None:
    """Платформа агентов берёт ключ из desktop/.env поставки. Без него Cursor отвечает Invalid User API Key."""
    if read_env_value(env_path, "CURSOR_API_KEY"):
        print("cursor api key: present in desktop/.env", flush=True)
        return
    for source in (
        REPO_ROOT / "backend" / ".env",
        AGENT_PLATFORM_ROOT / "backend" / ".env",
    ):
        key = read_env_value(source, "CURSOR_API_KEY")
        if not key:
            continue
        set_env_key(env_path, "CURSOR_API_KEY", key)
        base = read_env_value(source, "CURSOR_API_BASE_URL")
        if base and not read_env_value(env_path, "CURSOR_API_BASE_URL"):
            set_env_key(env_path, "CURSOR_API_BASE_URL", base)
        print(f"cursor api key: copied into desktop/.env from {source}", flush=True)
        return
    raise RuntimeError(
        "CURSOR_API_KEY is missing. Add it to desktop/.env or backend/.env before building the installer."
    )


def ensure_gemini_api_key(env_path: Path) -> None:
    """Голос на вкладке «1С Чат-бот» читает GEMINI_API_KEY из desktop/.env поставки."""
    if read_env_value(env_path, "GEMINI_API_KEY"):
        print("gemini api key: present in desktop/.env", flush=True)
        return
    for source in (
        REPO_ROOT / "backend" / ".env",
        AGENT_PLATFORM_ROOT / "backend" / ".env",
    ):
        key = read_env_value(source, "GEMINI_API_KEY")
        if not key:
            continue
        set_env_key(env_path, "GEMINI_API_KEY", key)
        print(f"gemini api key: copied into desktop/.env from {source}", flush=True)
        return
    raise RuntimeError(
        "GEMINI_API_KEY is missing. Add it to desktop/.env before building the installer."
    )


def prepare_sdk_agent(skip_install: bool) -> None:
    sdk_root = DESKTOP_ROOT / "sdk-agent"
    if not (sdk_root / "package.json").is_file():
        raise RuntimeError(f"sdk-agent package.json not found: {sdk_root}")
    if not skip_install:
        run([tool("npm"), "install"], cwd=sdk_root)
    if not (sdk_root / "node_modules").is_dir():
        raise RuntimeError("desktop/sdk-agent/node_modules is missing")


def prepare_agent_platform(skip_install: bool) -> None:
    """node_modules (@cursor/sdk) для каждой конфигурации платформы агентов."""
    platform_root = AGENT_PLATFORM_ROOT / "platform"
    folders = [
        folder
        for group in ("configs", "internal")
        for folder in sorted((platform_root / group).glob("*"))
        if (folder / "package.json").is_file()
    ]
    if not folders:
        raise RuntimeError(f"agent platform configs not found: {platform_root}")
    for folder in folders:
        if not skip_install:
            command = "ci" if (folder / "package-lock.json").is_file() else "install"
            run([tool("npm"), command, "--no-audit", "--no-fund"], cwd=folder)
        if not (folder / "node_modules").is_dir():
            raise RuntimeError(f"{folder}/node_modules is missing")


def node_version(node_exe: Path) -> tuple[int, int, int]:
    try:
        result = subprocess.run(
            [str(node_exe), "--version"],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
    except Exception:
        return (0, 0, 0)
    if result.returncode != 0:
        return (0, 0, 0)
    raw = (result.stdout or "").strip().lstrip("v")
    parts = []
    for item in raw.split(".")[:3]:
        try:
            parts.append(int(item))
        except ValueError:
            parts.append(0)
    while len(parts) < 3:
        parts.append(0)
    return (parts[0], parts[1], parts[2])


def node_is_supported(node_exe: Path) -> bool:
    major, minor, _patch = node_version(node_exe)
    return major > 22 or (major == 22 and minor >= 13)


def local_node_root() -> Path | None:
    override = os.environ.get("CONSTRUCTOR_INSTALLER_NODE_SOURCE", "").strip()
    if override:
        root = Path(override)
        candidate = root / "node.exe"
        return root if candidate.is_file() and node_is_supported(candidate) else None
    found = shutil.which("node", path=build_env().get("PATH"))
    if not found:
        return None
    root = Path(found).resolve().parent
    candidate = root / "node.exe"
    return root if candidate.is_file() and node_is_supported(candidate) else None


def prepare_node(skip: bool, *, download_node: bool = False) -> None:
    node_dir = RUNTIME_ROOT / "node"
    if skip and (node_dir / "node.exe").is_file():
        return
    if not download_node:
        source = local_node_root()
        if source is not None:
            copy_tree_contents(source, node_dir)
            if not (node_dir / "node.exe").is_file():
                raise RuntimeError("local node copy did not produce node.exe")
            print(f"bundled local node: {source}", flush=True)
            return
    archive = CACHE_ROOT / f"node-v{NODE_VERSION}-win-x64.zip"
    download(
        f"https://nodejs.org/dist/v{NODE_VERSION}/node-v{NODE_VERSION}-win-x64.zip",
        archive,
    )
    with tempfile.TemporaryDirectory() as tmp_name:
        tmp = Path(tmp_name)
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(tmp)
        extracted = tmp / f"node-v{NODE_VERSION}-win-x64"
        copy_tree_contents(extracted, node_dir)
    if not (node_dir / "node.exe").is_file():
        raise RuntimeError("bundled node.exe was not prepared")


def filtered_requirements() -> Path:
    src = DESKTOP_ROOT / "requirements.txt"
    if not src.is_file():
        raise RuntimeError(f"requirements.txt not found: {src}")
    skip_prefixes = ("PySide6", "pyinstaller", "winotify")
    lines: list[str] = []
    for source in (src, AGENT_PLATFORM_ROOT / "backend" / "requirements.txt"):
        if not source.is_file():
            raise RuntimeError(f"requirements not found: {source}")
        for raw in source.read_text(encoding="utf-8").splitlines():
            stripped = raw.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if any(stripped.lower().startswith(prefix.lower()) for prefix in skip_prefixes):
                continue
            lines.append(stripped)
    target = RUNTIME_ROOT / "requirements-electron-sidecar.txt"
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target


def enable_embedded_python_site(python_dir: Path) -> None:
    desktop_entry = "../desktop"
    for pth in python_dir.glob("python*._pth"):
        text = pth.read_text(encoding="utf-8", errors="replace")
        text = text.replace("#import site", "import site")
        lines = [line.rstrip("\r") for line in text.splitlines()]
        normalized = [line.strip().replace("\\", "/") for line in lines]
        if desktop_entry not in normalized:
            if "import site" in lines:
                lines.insert(lines.index("import site"), desktop_entry)
            else:
                lines.append(desktop_entry)
        pth.write_text("\n".join(lines) + "\n", encoding="utf-8")


def embed_env(python_exe: Path | None = None) -> dict[str, str]:
    """Не смотреть пакеты разработчика в %APPDATA%\\Python: иначе pip пропускает psutil, а на чужом ПК его нет."""
    env = dict(os.environ)
    env["PYTHONNOUSERSITE"] = "1"
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    # Встроенный pip не умеет SOCKS-прокси из реестра Windows и падает,
    # если пакета ещё нет в поставке. Прямое соединение индекс открывает.
    if python_exe is not None and _embed_pip_needs_direct(python_exe):
        env["NO_PROXY"] = "*"
        env["no_proxy"] = "*"
    return env


def _embed_pip_needs_direct(python_exe: Path) -> bool:
    probe = subprocess.run(
        [
            str(python_exe),
            "-c",
            "import importlib.util, urllib.request; "
            "blob=' '.join(urllib.request.getproxies().values()).lower(); "
            "print('direct' if 'socks' in blob and importlib.util.find_spec('socks') is None else 'proxy')",
        ],
        capture_output=True,
        text=True,
        env=embed_env(),
        check=False,
    )
    return "direct" in (probe.stdout or "")


def verify_embedded_python(python_exe: Path) -> None:
    run(
        [
            str(python_exe),
            "-c",
            "import inspect, psutil, fastapi, uvicorn, httpx, pydantic, pydantic_settings, python_socks, websockets; "
            "from websockets.asyncio.client import connect_socks_proxy; "
            "src = inspect.getsource(connect_socks_proxy); "
            "assert 'python-socks is required' not in src, 'websockets has no SOCKS support'",
        ],
        cwd=python_exe.parent,
        env=embed_env(python_exe),
    )
    print(f"embedded python ok: {python_exe}", flush=True)


def prepare_python(skip: bool) -> None:
    python_dir = RUNTIME_ROOT / "python"
    python_exe = python_dir / "python.exe"
    if skip and python_exe.is_file():
        enable_embedded_python_site(python_dir)
        # Готовый Python мог собираться до платформы агентов: доставляем недостающие пакеты.
        run(
            [str(python_exe), "-m", "pip", "install", "-r", str(filtered_requirements())],
            cwd=python_dir,
            env=embed_env(python_exe),
        )
        verify_embedded_python(python_exe)
        return
    version = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    archive = CACHE_ROOT / f"python-{version}-embed-amd64.zip"
    download(
        f"https://www.python.org/ftp/python/{version}/python-{version}-embed-amd64.zip",
        archive,
    )
    reset_dir(python_dir)
    with zipfile.ZipFile(archive) as zf:
        zf.extractall(python_dir)
    enable_embedded_python_site(python_dir)
    get_pip = CACHE_ROOT / "get-pip.py"
    download("https://bootstrap.pypa.io/get-pip.py", get_pip)
    run(
        [str(python_exe), str(get_pip), "--no-warn-script-location"],
        cwd=python_dir,
        env=embed_env(python_exe),
    )
    req = filtered_requirements()
    run(
        [str(python_exe), "-m", "pip", "install", "-r", str(req)],
        cwd=python_dir,
        env=embed_env(python_exe),
    )
    postinstall = python_dir / "Scripts" / "pywin32_postinstall.py"
    if postinstall.is_file():
        try:
            run([str(python_exe), str(postinstall), "-install"], cwd=python_dir, env=embed_env(python_exe))
        except subprocess.CalledProcessError:
            print("pywin32 postinstall failed; continuing", flush=True)
    verify_embedded_python(python_exe)


def prepare_playwright(skip: bool) -> None:
    target = RUNTIME_ROOT / "ms-playwright"
    if skip:
        target.mkdir(parents=True, exist_ok=True)
        return
    source = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "")) if os.environ.get("PLAYWRIGHT_BROWSERS_PATH") else None
    if source is None:
        local = os.environ.get("LOCALAPPDATA", "")
        if local:
            source = Path(local) / "ms-playwright"
    if source and source.is_dir():
        copy_tree_contents(source, target)
        return
    target.mkdir(parents=True, exist_ok=True)
    print("playwright browser cache not found; packaged browser tools may need system browsers", flush=True)


def read_package_version() -> str:
    package_path = ELECTRON_ROOT / "package.json"
    if not package_path.is_file():
        raise RuntimeError(f"package.json not found: {package_path}")
    data = json.loads(package_path.read_text(encoding="utf-8"))
    version = str(data.get("version") or "").strip()
    if not version:
        raise RuntimeError("package.json does not contain a version")
    return version


def github_repo_slug() -> str:
    override = os.environ.get("UPDATE_GITHUB_REPO", "").strip()
    if "/" in override:
        return override
    owner = os.environ.get("UPDATE_GITHUB_OWNER", "").strip()
    repo = override or os.environ.get("GITHUB_REPOSITORY", "").strip()
    if owner and repo and "/" not in repo:
        return f"{owner}/{repo}"
    if repo.count("/") == 1:
        return repo
    try:
        result = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        result = None
    remote = (result.stdout if result else "").strip()
    marker = "github.com"
    if marker in remote.lower():
        tail = remote.split(marker, 1)[1]
        tail = tail.lstrip(":/")
        if tail.endswith(".git"):
            tail = tail[:-4]
        parts = [item for item in tail.replace("\\", "/").split("/") if item]
        if len(parts) >= 2:
            return f"{parts[0]}/{parts[1]}"
    return "Turbulentnost/Consturctor"


def installer_artifacts(*, include_orchestrator: bool = True) -> list[Path]:
    release_dir = ELECTRON_ROOT / "release"
    names = (
        "Constructor-Setup.exe",
        "latest.yml",
        "Constructor-Setup.exe.blockmap",
    )
    found = [release_dir / name for name in names if (release_dir / name).is_file()]
    setup = release_dir / "Constructor-Setup.exe"
    if not setup.is_file():
        raise RuntimeError(f"installer not found: {setup}")
    if include_orchestrator:
        for extra in (
            ELECTRON_ROOT / "build" / "companion" / "Orchestrator-Setup.exe",
            REPO_ROOT / "orchestrator" / "desktop-electron" / "release" / "Orchestrator-Setup.exe",
        ):
            if extra.is_file() and extra not in found:
                found.append(extra)
                break
    return found


def publish_github_release(*, constructor_only: bool = False) -> None:
    gh = tool("gh")
    if not shutil.which(gh) and not shutil.which("gh.exe"):
        raise RuntimeError("GitHub CLI (gh) is not on PATH")
    version = read_package_version()
    tag = f"v{version}"
    repo = github_repo_slug()
    files = installer_artifacts(include_orchestrator=not constructor_only)
    print(f"publishing {tag} to {repo} constructor_only={constructor_only}", flush=True)
    env = build_env()
    view = subprocess.run(
        [gh, "release", "view", tag, "--repo", repo],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    paths = [str(path) for path in files]
    if constructor_only:
        title = f"Constructor {version}"
        notes = (
            f"Constructor {version} only. Orchestrator is not included and is not updated. "
            "Constructor-Setup.exe installs Constructor."
        )
    else:
        title = f"Constructor {version} + Orchestrator {version}"
        notes = (
            f"Constructor {version} and Orchestrator {version} are separate installers. "
            "Updating Constructor installs only Constructor-Setup.exe. "
            "Updating Orchestrator installs only Orchestrator-Setup.exe. "
            "Clients use backend http://192.168.1.157:7812."
        )
    if view.returncode == 0:
        run([gh, "release", "upload", tag, *paths, "--repo", repo, "--clobber"], cwd=REPO_ROOT, env=env)
        run(
            [
                gh,
                "release",
                "edit",
                tag,
                "--repo",
                repo,
                "--title",
                title,
                "--notes",
                notes,
                "--draft=false",
            ],
            cwd=REPO_ROOT,
            env=env,
        )
        if constructor_only:
            subprocess.run(
                [gh, "release", "delete-asset", tag, "Orchestrator-Setup.exe", "--repo", repo, "--yes"],
                cwd=str(REPO_ROOT),
                env=env,
                check=False,
            )
        print(f"updated existing GitHub release {tag}", flush=True)
        return
    run(
        [
            gh,
            "release",
            "create",
            tag,
            *paths,
            "--repo",
            repo,
            "--title",
            title,
            "--notes",
            notes,
        ],
        cwd=REPO_ROOT,
        env=env,
    )
    print(f"created GitHub release {tag}", flush=True)


def build_orchestrator(args: argparse.Namespace, backend_url: str) -> Path:
    script = REPO_ROOT / "orchestrator" / "desktop-electron" / "scripts" / "build_installer.py"
    if not script.is_file():
        raise RuntimeError(f"orchestrator installer script not found: {script}")
    cmd = [sys.executable, str(script)]
    chosen = (backend_url or args.backend_url or LAN_BACKEND).strip()
    if chosen:
        cmd.extend(["--backend-url", chosen])
    if args.skip_python:
        cmd.append("--skip-python")
    if args.skip_node:
        cmd.append("--skip-node")
    if args.download_node:
        cmd.append("--download-node")
    if args.skip_sdk_install:
        cmd.append("--skip-sdk-install")
    if args.skip_browsers:
        cmd.append("--skip-browsers")
    run(cmd, cwd=script.parent, env=build_env())
    setup = REPO_ROOT / "orchestrator" / "desktop-electron" / "release" / "Orchestrator-Setup.exe"
    if not setup.is_file():
        raise RuntimeError(f"orchestrator installer not found: {setup}")
    dest_dir = ELECTRON_ROOT / "build" / "companion"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / "Orchestrator-Setup.exe"
    shutil.copy2(setup, dest)
    print(f"orchestrator companion: {dest}", flush=True)
    return dest


# Старый деинсталлятор при обновлении падает с кодом 2, если файл в папке программы ещё занят
# (антивирус, недобитый python/node). Стандартный шаблон тогда прерывает установку окном
# «uninstall failed: 2», а в тихом режиме просто выходит. Новые файлы всё равно ложатся поверх.
UNINSTALL_CHECK_NSH = (
    "!macro customUnInstallCheck\n"
    "  ${if} $R0 != 0\n"
    '    DetailPrint "Old version uninstaller exit code $R0: installing over it"\n'
    "  ${endif}\n"
    "  ClearErrors\n"
    "!macroend\n"
    "!macro customUnInstallCheckCurrentUser\n"
    "  !insertmacro customUnInstallCheck\n"
    "!macroend\n"
)


def write_installer_nsh(has_companion: bool) -> None:
    path = ELECTRON_ROOT / "build" / "installer.nsh"
    path.parent.mkdir(parents=True, exist_ok=True)
    if has_companion:
        text = (
            "!macro customInstall\n"
            "  InitPluginsDir\n"
            '  File "/oname=$PLUGINSDIR\\Orchestrator-Setup.exe" '
            '"${BUILD_RESOURCES_DIR}\\companion\\Orchestrator-Setup.exe"\n'
            "  ClearErrors\n"
            '  ExecWait \'"$PLUGINSDIR\\Orchestrator-Setup.exe" /S --updated --force-run\'\n'
            "!macroend\n"
        )
    else:
        text = "!macro customInstall\n!macroend\n"
    path.write_text(text + UNINSTALL_CHECK_NSH, encoding="ascii")
    print(f"nsis include companion={has_companion}", flush=True)


def build_electron(dir_only: bool, *, constructor_only: bool = False, backend_url: str = "") -> None:
    # Constructor-Setup.exe installs only Constructor. Orchestrator is a separate exe.
    del constructor_only
    write_installer_nsh(False)
    env = build_env()
    chosen = backend_url.strip().rstrip("/")
    if chosen:
        env["BACKEND_URL"] = chosen
        env["VITE_BACKEND_URL"] = chosen
    run([tool("npm", env=env), "run", "build"], cwd=ELECTRON_ROOT, env=env)
    local_builder = ELECTRON_ROOT / "node_modules" / ".bin" / (
        "electron-builder.cmd" if os.name == "nt" else "electron-builder"
    )
    if local_builder.is_file():
        cmd = [str(local_builder), "--publish", "never"]
    else:
        cmd = [tool("npx", env=env), "--no-install", "electron-builder", "--publish", "never"]
    electron_dist = ELECTRON_ROOT / "node_modules" / "electron" / "dist"
    electron_version = electron_dist / "version"
    if electron_dist.is_dir() and (electron_dist / "electron.exe").is_file():
        cmd.extend(["--config.electronDist", str(electron_dist)])
        if electron_version.is_file():
            cmd.extend(["--config.electronVersion", electron_version.read_text(encoding="utf-8").strip()])
    if dir_only:
        cmd.append("--dir")
    run(cmd, cwd=ELECTRON_ROOT, env=env)
    verify_packaged_resources()


def verify_packaged_resources() -> None:
    release = ELECTRON_ROOT / "release"
    found = sorted(
        release.glob("**/resources/python/python.exe"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    if not found:
        raise RuntimeError(f"packaged python.exe not found under {release}")
    resources = found[0].parents[1]
    verify_embedded_python(found[0])
    env_path = resources / "desktop" / ".env"
    key = read_env_value(env_path, "CURSOR_API_KEY")
    if len(key) < 20:
        raise RuntimeError(f"packaged desktop/.env is missing CURSOR_API_KEY: {env_path}")
    gemini = read_env_value(env_path, "GEMINI_API_KEY")
    if len(gemini) < 20:
        raise RuntimeError(f"packaged desktop/.env is missing GEMINI_API_KEY: {env_path}")
    backend_env = resources / "backend" / ".env"
    database = read_env_value(backend_env, "DATABASE_URL")
    if not database:
        raise RuntimeError(f"packaged backend/.env is missing DATABASE_URL: {backend_env}")
    extra_backend = [item.name for item in backend_env.parent.iterdir() if item.name != ".env"]
    if extra_backend:
        raise RuntimeError(f"packaged Constructor backend is not env-only: {extra_backend}")
    platform_env = resources / "agent-platform" / "backend" / ".env"
    platform_database = read_env_value(platform_env, "CONSTRUCTOR_DATABASE_URL")
    if not platform_database:
        raise RuntimeError(f"packaged agent platform .env is missing CONSTRUCTOR_DATABASE_URL: {platform_env}")
    for name, url in (("backend/.env DATABASE_URL", database), ("agent platform CONSTRUCTOR_DATABASE_URL", platform_database)):
        if LOCAL_DATABASE.search(url):
            raise RuntimeError(f"packaged {name} points at the user's own computer, not the server database")
    runner = resources / "agent-platform" / "backend" / "run_platform.py"
    if not runner.is_file():
        raise RuntimeError(f"packaged agent platform runner is missing: {runner}")
    sdk = resources / "agent-platform" / "platform" / "internal" / "onec-chat" / "node_modules" / "@cursor" / "sdk"
    if not sdk.is_dir():
        raise RuntimeError(f"packaged 1C chat runner is missing @cursor/sdk: {sdk}")
    sidecar = resources / "desktop" / "sdk-agent" / "src" / "runner.ts"
    if not sidecar.is_file():
        raise RuntimeError(f"packaged sdk-agent runner is missing: {sidecar}")
    print(
        "packaged runtime ok: env files, python, agent platform, sdk-agent, onec-chat sdk in "
        f"{resources}",
        flush=True,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build Constructor Electron installer")
    parser.add_argument("--backend-url", default="", help="Backend URL to write into desktop/.env")
    parser.add_argument("--dir", action="store_true", help="Build unpacked directory instead of NSIS setup")
    parser.add_argument("--skip-python", action="store_true", help="Reuse prepared embedded Python")
    parser.add_argument("--skip-node", action="store_true", help="Reuse prepared portable Node.js")
    parser.add_argument("--download-node", action="store_true", help="Use nodejs.org zip instead of local Node")
    parser.add_argument("--skip-sdk-install", action="store_true", help="Do not run npm install in desktop/sdk-agent")
    parser.add_argument("--skip-browsers", action="store_true", help="Do not copy Playwright browser cache")
    parser.add_argument(
        "--with-orchestrator",
        action="store_true",
        help="Build Orchestrator first and bundle it into the Constructor installer",
    )
    parser.add_argument(
        "--constructor-only",
        action="store_true",
        help="Do not bundle or publish Orchestrator",
    )
    parser.add_argument("--publish", action="store_true", help="Upload the built installer to GitHub Releases")
    parser.add_argument(
        "--publish-share",
        action="store_true",
        help="Скопировать установщик Конструктора в сетевую папку UpdateConstructor",
    )
    parser.add_argument(
        "--publish-only",
        action="store_true",
        help="Publish an already built Constructor-Setup.exe without rebuilding",
    )
    args = parser.parse_args(argv)

    if args.with_orchestrator and args.constructor_only:
        raise RuntimeError("choose either --with-orchestrator or --constructor-only")

    if args.publish_only:
        publish_github_release(constructor_only=args.constructor_only)
        return 0

    backend_url = prepare_env(args.backend_url)
    if args.with_orchestrator:
        build_orchestrator(args, backend_url)
    prepare_sdk_agent(args.skip_sdk_install)
    prepare_agent_platform(args.skip_sdk_install)
    prepare_node(args.skip_node, download_node=args.download_node)
    prepare_python(args.skip_python)
    prepare_playwright(args.skip_browsers)
    build_electron(args.dir, constructor_only=args.constructor_only, backend_url=backend_url)
    if args.publish:
        if args.dir:
            raise RuntimeError("refusing to publish a directory build; omit --dir")
        publish_github_release(constructor_only=args.constructor_only)
    if args.publish_share:
        if args.dir:
            raise RuntimeError("refusing to publish a directory build; omit --dir")
        from share_update import git_head, publish_installer, read_package_version

        setup = ELECTRON_ROOT / "release" / "Constructor-Setup.exe"
        dest = publish_installer(setup, read_package_version(), commit=git_head())
        print(f"update published: {dest}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
