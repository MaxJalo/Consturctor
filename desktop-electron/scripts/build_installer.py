from __future__ import annotations

import argparse
import os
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

# Те же границы, что у afterSign.cjs: desktop только из этого репозитория.
DESKTOP_ROOT = REPO_ROOT / "desktop"
AGENT_PLATFORM_ROOT = REPO_ROOT / "agent-platform"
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


LAN_BACKEND = "http://192.168.1.157:7812"


def prepare_env(backend_url: str, update_owner: str = "") -> str:
    env_path = DESKTOP_ROOT / ".env"
    if not env_path.is_file():
        example = DESKTOP_ROOT / ".env.example"
        if example.is_file():
            shutil.copy2(example, env_path)
        else:
            env_path.write_text("", encoding="utf-8")

    # Установщик всегда смотрит на сервер gateway, не на localhost машины сборки.
    chosen = backend_url.strip().rstrip("/") or LAN_BACKEND
    set_env_key(env_path, "BACKEND_URL", chosen)
    print(f"backend url: {chosen}", flush=True)
    owner = update_owner.strip()
    if owner:
        set_env_key(env_path, "UPDATE_GITHUB_OWNER", owner)
        print(f"update owner: {owner}", flush=True)
    ensure_cursor_api_key(env_path)
    ensure_gemini_api_key(env_path)
    return chosen


def ensure_cursor_api_key(env_path: Path) -> None:
    """Платформа агентов берёт ключ из desktop/.env поставки. Без него Cursor отвечает Invalid User API Key."""
    if read_env_value(env_path, "CURSOR_API_KEY"):
        print("cursor api key: present in desktop/.env", flush=True)
        return
    for source in (
        REPO_ROOT.parent / "backend" / ".env",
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
        REPO_ROOT.parent / "backend" / ".env",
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
    sources = [src, AGENT_PLATFORM_ROOT / "backend" / "requirements.txt"]
    lines: list[str] = []
    for source in sources:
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
    for pth in python_dir.glob("python*._pth"):
        text = pth.read_text(encoding="utf-8", errors="replace")
        text = text.replace("#import site", "import site")
        lines = [line.rstrip("\r") for line in text.splitlines()]
        for entry in ("../desktop", "../pybridge"):
            normalized = [line.strip().replace("\\", "/") for line in lines]
            if entry in normalized:
                continue
            if "import site" in lines:
                lines.insert(lines.index("import site"), entry)
            else:
                lines.append(entry)
        pth.write_text("\n".join(lines) + "\n", encoding="utf-8")


BACKEND_RUNTIME_PACKAGES = [
    "fastapi>=0.115.0",
    "uvicorn>=0.32.0",
    "pydantic>=2.10.0",
    "pydantic-settings>=2.6.0",
    "pyjwt>=2.10.0",
    "pyodbc>=5.2.0",
    "python-dotenv>=1.0.0",
    "httpx>=0.28.0",
    "sqlalchemy>=2.0.0",
    "psycopg[binary]>=3.2.0",
    "python-multipart>=0.0.9",
    "python-docx>=1.1.2",
    "openpyxl>=3.1.5",
    "pdfplumber>=0.11.5",
    "pymupdf>=1.24.14",
    "imapclient>=3.0.1",
    "exchangelib>=5.4",
    "pika>=1.3.2",
    "pywin32>=308",
]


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
            "import dotenv, sqlalchemy, psycopg, structlog, exchangelib, openpyxl, docx, fitz, requests; "
            "from websockets.asyncio.client import connect_socks_proxy; "
            "src = inspect.getsource(connect_socks_proxy); "
            "assert 'python-socks is required' not in src, 'websockets has no SOCKS support'",
        ],
        cwd=python_exe.parent,
        env=embed_env(python_exe),
    )
    print(f"embedded python ok: {python_exe}", flush=True)


def install_backend_runtime() -> None:
    python_exe = RUNTIME_ROOT / "python" / "python.exe"
    if not python_exe.is_file():
        raise RuntimeError(f"embedded python missing: {python_exe}")
    print("installing backend runtime into embedded python", flush=True)
    run(
        [str(python_exe), "-m", "pip", "install", *BACKEND_RUNTIME_PACKAGES],
        cwd=python_exe.parent,
        env=embed_env(python_exe),
    )
    verify_embedded_python(python_exe)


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
    run([str(python_exe), str(get_pip), "--no-warn-script-location"], cwd=python_dir, env=embed_env(python_exe))
    req = filtered_requirements()
    run([str(python_exe), "-m", "pip", "install", "-r", str(req)], cwd=python_dir, env=embed_env(python_exe))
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


def build_electron(dir_only: bool, *, backend_url: str = "") -> None:
    env = build_env()
    chosen = backend_url.strip().rstrip("/")
    if chosen:
        env["BACKEND_URL"] = chosen
        env["VITE_BACKEND_URL"] = chosen
        env["ORCH_PREFER_LOCAL"] = "0"
        env["VITE_ORCH_PREFER_LOCAL"] = "0"
    run([tool("npm", env=env), "run", "build"], cwd=ELECTRON_ROOT, env=env)
    # Prefer local binary — npx may hit the network and fail offline.
    local_builder = ELECTRON_ROOT / "node_modules" / ".bin" / ("electron-builder.cmd" if os.name == "nt" else "electron-builder")
    if local_builder.is_file():
        cmd = [str(local_builder), "--publish", "never"]
    else:
        cmd = [tool("npm", env=env), "exec", "--", "electron-builder", "--publish", "never"]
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
    platform = resources / "agent-platform" / "platform"
    runners = [
        folder
        for group in ("configs", "internal")
        for folder in sorted((platform / group).glob("*"))
        if (folder / "package.json").is_file()
    ]
    if not runners:
        raise RuntimeError(f"packaged agent platform has no configs: {platform}")
    for folder in [*runners, resources / "desktop" / "sdk-agent"]:
        entry = folder / "node_modules" / "@cursor" / "sdk" / "dist" / "esm" / "index.js"
        if not entry.is_file():
            raise RuntimeError(f"packaged runner is missing @cursor/sdk: {entry}")
    print(
        f"packaged runtime ok: CURSOR_API_KEY, GEMINI_API_KEY, @cursor/sdk in {len(runners) + 1} runners, {resources}",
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
    parser.add_argument("--update-owner", default="", help="GitHub owner whose releases the app updates from")
    args = parser.parse_args(argv)

    backend_url = prepare_env(args.backend_url, args.update_owner)
    prepare_sdk_agent(args.skip_sdk_install)
    prepare_agent_platform(args.skip_sdk_install)
    prepare_node(args.skip_node, download_node=args.download_node)
    prepare_python(args.skip_python)
    install_backend_runtime()
    prepare_playwright(args.skip_browsers)
    build_electron(args.dir, backend_url=backend_url)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
