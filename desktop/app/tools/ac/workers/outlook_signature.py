"""Подписи Outlook из папки %APPDATA%\\Microsoft\\Signatures.

Имя файла задаёт роль, отдельных настроек «для совещания» и «для письма» у Outlook нет:
«совещания» — в приглашение, «общая» — в обычное письмо.
Берётся текст из .txt, оформление из .htm, картинки из папки «имя.files».
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

SIGNATURE_MEETING = "совещания"
SIGNATURE_LETTER = "общая"


@dataclass(frozen=True)
class OutlookSignature:
    name: str
    text: str
    html: str
    files_dir: Path | None

    def inline_html(self) -> tuple[str, list[tuple[str, Path]]]:
        """Фрагмент HTML и картинки: src переписан на cid, чтобы письмо унесло файлы с собой."""
        if not self.html.strip():
            return "", []
        fragment = self.html
        wrapped = re.search(r"(?is)<body[^>]*>(.*)</body>", fragment)
        if wrapped:
            fragment = wrapped.group(1).strip()
        files: dict[str, Path] = {}
        if self.files_dir is not None and self.files_dir.is_dir():
            files = {path.name.casefold(): path for path in self.files_dir.iterdir() if path.is_file()}
        images: list[tuple[str, Path]] = []

        def replace(match: re.Match[str]) -> str:
            quote, src = match.group(1), match.group(2)
            found = files.get(Path(src.replace("\\", "/")).name.casefold())
            if found is None:
                return match.group(0)
            cid = f"sig-{len(images)}-{found.stem}"
            images.append((cid, found))
            return f"src={quote}cid:{cid}{quote}"

        fragment = re.sub(r"(?i)src\s*=\s*(['\"])([^'\"]+)\1", replace, fragment)
        return fragment, images


def signatures_dir() -> Path:
    root = os.environ.get("APPDATA") or ""
    return Path(root) / "Microsoft" / "Signatures"


def load_outlook_signature(name: str, *, root: Path | None = None) -> OutlookSignature | None:
    """Прочитать подпись по имени файла. Нет папки или нет такого имени — None."""
    folder = root if root is not None else signatures_dir()
    if not folder.is_dir():
        return None
    wanted = " ".join(str(name or "").split()).casefold()
    if not wanted:
        return None
    html_path: Path | None = None
    text_path: Path | None = None
    for path in folder.iterdir():
        if not path.is_file() or path.stem.casefold() != wanted:
            continue
        suffix = path.suffix.casefold()
        if suffix in {".htm", ".html"} and html_path is None:
            html_path = path
        elif suffix == ".txt" and text_path is None:
            text_path = path
    html = _read_text(html_path) if html_path is not None else ""
    text = _read_text(text_path) if text_path is not None else ""
    if not text.strip() and html.strip():
        text = _html_to_text(html)
    if not text.strip() and not html.strip():
        return None
    files_dir = folder / f"{(html_path or text_path).stem}.files"  # type: ignore[union-attr]
    return OutlookSignature(
        name=(html_path or text_path).stem,  # type: ignore[union-attr]
        text=text.strip(),
        html=html.strip(),
        files_dir=files_dir if files_dir.is_dir() else None,
    )


def append_outlook_signature(body: str, name: str, *, root: Path | None = None) -> str:
    """Дописать подпись к тексту. Повторный вызов не дублирует тот же блок."""
    signature = load_outlook_signature(name, root=root)
    if signature is None or not signature.text:
        return body
    base = (body or "").rstrip()
    if signature.text in base:
        return base
    if not base:
        return signature.text
    return f"{base}\n\n{signature.text}"


def _read_text(path: Path | None) -> str:
    if path is None or not path.is_file():
        return ""
    raw = path.read_bytes()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw.decode("utf-16")
    elif raw.startswith(b"\xef\xbb\xbf"):
        text = raw.decode("utf-8-sig")
    else:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("cp1251", errors="replace")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _html_to_text(value: str) -> str:
    text = re.sub(r"(?is)<(script|style)\b.*?>.*?</\1>", " ", value or "")
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</p>", "\n", text)
    text = re.sub(r"(?i)</div>", "\n", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = text.replace("\xa0", " ").replace("&nbsp;", " ")
    lines = [" ".join(line.split()) for line in text.splitlines()]
    return "\n".join(line for line in lines if line).strip()
