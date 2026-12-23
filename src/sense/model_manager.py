"""Quản lý & tải model AI ngoại tuyến an toàn cho SENSE v5.1 (100% Python stdlib, chống Zip-Slip).

Hỗ trợ kiểm tra trạng thái và tải trực tiếp:
- ``face_landmarker``: MediaPipe FaceLandmarker Tasks model (~3.8 MB).
- ``vosk_vn_small``: Model nhận diện giọng nói tiếng Việt offline Vosk (~32 MB, zip).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import shutil
import threading
from typing import Any, Callable, Dict, List, Optional
import urllib.request
import zipfile

from .config import _dir_is_writable, user_profiles_dir

_CHUNK_BYTES = 64 * 1024


@dataclass(frozen=True)
class ModelSpec:
    """Thông tin một model AI ngoại tuyến được SENSE hỗ trợ."""

    model_id: str
    display_name: str
    filename: str
    url: str
    approx_mb: float
    is_zip: bool = False
    extracted_dir_name: str = ""
    description: str = ""


@dataclass(frozen=True)
class ModelStatus:
    """Trạng thái cài đặt hiện tại của một model trên máy người dùng."""

    spec: ModelSpec
    installed: bool
    path: Optional[Path]
    size_bytes: int = 0


MODEL_CATALOG: Dict[str, ModelSpec] = {
    "face_landmarker": ModelSpec(
        model_id="face_landmarker",
        display_name="MediaPipe FaceLandmarker",
        filename="face_landmarker.task",
        url="https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/latest/face_landmarker.task",
        approx_mb=3.8,
        is_zip=False,
        description="Model theo dõi 478 mốc khuôn mặt & tròng mắt (Tasks API, ít CPU).",
    ),
    "vosk_vn_small": ModelSpec(
        model_id="vosk_vn_small",
        display_name="Vosk Tiếng Việt (Nhỏ)",
        filename="vosk-model-small-vn-0.4.zip",
        url="https://alphacephei.com/vosk/models/vosk-model-small-vn-0.4.zip",
        approx_mb=32.0,
        is_zip=True,
        extracted_dir_name="vosk-model-small-vn-0.4",
        description="Model nhận lệnh & đọc chính tả tiếng Việt 100% offline.",
    ),
}


def models_dir(base_dir: Optional[Path] = None) -> Path:
    """Thư mục lưu model AI (ưu tiên ``%APPDATA%\\SENSE\\models`` ghi được, fallback ``./models``)."""
    if base_dir is not None:
        return Path(base_dir)
    preferred = user_profiles_dir().parent / "models"
    if _dir_is_writable(preferred):
        return preferred
    return Path.cwd() / "models"


def _dir_size_bytes(path: Path) -> int:
    if path.is_file():
        try:
            return int(path.stat().st_size)
        except OSError:
            return 0
    if not path.is_dir():
        return 0
    total = 0
    for item in path.rglob("*"):
        if item.is_file():
            try:
                total += int(item.stat().st_size)
            except OSError:
                pass
    return total


def _safe_extract_zip(zip_path: Path, target_dir: Path) -> None:
    """Giải nén zip an toàn, chặn tuyệt đối Zip-Slip / path traversal ra ngoài ``target_dir``."""
    target_resolved = target_dir.resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        members = zf.infolist()
        for info in members:
            member_path = (target_dir / info.filename).resolve()
            try:
                member_path.relative_to(target_resolved)
            except ValueError as exc:
                raise ValueError(f"Từ chối giải nén đường dẫn không an toàn (Zip-Slip): {info.filename}") from exc
        zf.extractall(target_dir)


def _locate_installed_model(spec: ModelSpec, search_dirs: List[Path]) -> Optional[Path]:
    for root in search_dirs:
        if not root.is_dir():
            continue
        if spec.is_zip:
            expected = root / spec.extracted_dir_name
            if expected.is_dir():
                return expected
            for child in sorted(root.iterdir()):
                if child.is_dir() and spec.extracted_dir_name.lower() in child.name.lower():
                    return child
        else:
            candidate = root / spec.filename
            if candidate.is_file():
                return candidate
    return None


def get_model_statuses(base_dir: Optional[Path] = None) -> List[ModelStatus]:
    """Liệt kê trạng thái cài đặt của mọi model trong ``MODEL_CATALOG``."""
    search_dirs: List[Path] = [models_dir(base_dir)]
    cwd_models = Path.cwd() / "models"
    if base_dir is None and cwd_models.resolve() != search_dirs[0].resolve():
        search_dirs.append(cwd_models)
    repo_models = Path(__file__).resolve().parents[2] / "models"
    if base_dir is None and repo_models.resolve() not in {d.resolve() for d in search_dirs}:
        search_dirs.append(repo_models)

    statuses: List[ModelStatus] = []
    for spec in MODEL_CATALOG.values():
        found = _locate_installed_model(spec, search_dirs)
        if found is not None:
            statuses.append(
                ModelStatus(
                    spec=spec,
                    installed=True,
                    path=found,
                    size_bytes=_dir_size_bytes(found),
                )
            )
        else:
            statuses.append(ModelStatus(spec=spec, installed=False, path=None, size_bytes=0))
    return statuses


def download_model(
    model_id: str,
    *,
    dest_dir: Optional[Path] = None,
    progress_cb: Optional[Callable[[int, int], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    opener: Optional[Callable[[str], Any]] = None,
) -> Path:
    """Tải model an toàn vào ``dest_dir`` (tệp ``.part`` -> đổi tên nguyên tử -> giải nén an toàn nếu là zip)."""
    key = str(model_id or "").strip().lower()
    if key not in MODEL_CATALOG:
        raise ValueError(f"Mã model không hợp lệ '{model_id}'. Hỗ trợ: {', '.join(MODEL_CATALOG.keys())}")
    spec = MODEL_CATALOG[key]
    target_root = models_dir(dest_dir)
    target_root.mkdir(parents=True, exist_ok=True)

    final_archive_or_file = target_root / spec.filename
    part_path = target_root / f"{spec.filename}.part"
    open_fn = opener if opener is not None else urllib.request.urlopen

    try:
        with open_fn(spec.url) as resp:
            total = 0
            headers = getattr(resp, "headers", None)
            if headers is not None:
                raw_len = headers.get("Content-Length")
                if raw_len is not None:
                    try:
                        total = max(0, int(raw_len))
                    except (TypeError, ValueError):
                        total = 0

            downloaded = 0
            with part_path.open("wb") as out_fh:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise RuntimeError("Đã hủy tải model theo yêu cầu người dùng.")
                    chunk = resp.read(_CHUNK_BYTES)
                    if not chunk:
                        break
                    out_fh.write(chunk)
                    downloaded += len(chunk)
                    if progress_cb is not None:
                        progress_cb(downloaded, total)

        part_path.replace(final_archive_or_file)

        if spec.is_zip:
            extract_target = target_root
            try:
                _safe_extract_zip(final_archive_or_file, extract_target)
            finally:
                try:
                    final_archive_or_file.unlink(missing_ok=True)
                except OSError:
                    pass
            expected_dir = extract_target / spec.extracted_dir_name
            if expected_dir.is_dir():
                return expected_dir
            for child in sorted(extract_target.iterdir()):
                if child.is_dir() and spec.extracted_dir_name.lower() in child.name.lower():
                    return child
            return extract_target

        return final_archive_or_file
    except Exception:
        try:
            part_path.unlink(missing_ok=True)
        except OSError:
            pass
        if spec.is_zip:
            # Không giữ tệp zip hỏng nếu giải nén lỗi (VD: Zip-Slip)
            try:
                final_archive_or_file.unlink(missing_ok=True)
            except OSError:
                pass
        raise


def remove_model(model_id: str, *, base_dir: Optional[Path] = None) -> bool:
    """Xóa model đã tải trong ``models_dir(base_dir)`` (trả True nếu có xóa)."""
    key = str(model_id or "").strip().lower()
    if key not in MODEL_CATALOG:
        return False
    spec = MODEL_CATALOG[key]
    root = models_dir(base_dir)
    target = (root / spec.extracted_dir_name) if spec.is_zip else (root / spec.filename)
    if target.is_dir():
        shutil.rmtree(target, ignore_errors=False)
        return True
    if target.is_file():
        target.unlink()
        return True
    return False
