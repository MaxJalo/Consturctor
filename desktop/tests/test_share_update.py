from __future__ import annotations

import importlib.util
import json
from pathlib import Path

MODULE_PATH = (
    Path(__file__).resolve().parents[2] / "desktop-electron" / "scripts" / "share_update.py"
)


def _module():
    spec = importlib.util.spec_from_file_location("share_update", MODULE_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_publish_installer_writes_version_folder_and_catalog(tmp_path: Path) -> None:
    share = _module()
    setup = tmp_path / "build" / "Constructor-Setup.exe"
    setup.parent.mkdir()
    setup.write_bytes(b"constructor-installer")
    root = tmp_path / "UpdateConstructor"

    dest = share.publish_installer(setup, "1.2.3", root, commit="abc1234")

    assert dest == root / "1.2.3" / "Constructor-Setup.exe"
    assert dest.read_bytes() == b"constructor-installer"
    catalog = json.loads((root / "latest.json").read_text(encoding="utf-8"))
    assert catalog["version"] == "1.2.3"
    assert catalog["installer"] == "1.2.3/Constructor-Setup.exe"
    assert catalog["sha256"] == share.file_sha256(dest)
    assert catalog["commit"] == "abc1234"


def test_version_folder_rejects_path_tricks() -> None:
    share = _module()
    for bad in ("", "1.2/../other", "1.2\\evil", "C:1.2"):
        try:
            share.version_folder_name(bad)
        except ValueError:
            continue
        raise AssertionError(bad)
