"""Quản lý & tải model AI ngoại tuyến an toàn cho SENSE v5.1 (100% Python stdlib).

Tính năng bảo mật & toàn vẹn:
- URL cố định theo phiên bản (không dùng ``/latest/`` trôi nổi) + hỗ trợ xác minh SHA-256 streaming.
- ``timeout=30`` rõ ràng cho mọi kết nối mạng, tôn trọng ``cancel_event`` tức thì.
- Từ chối tuyệt đối chuyển hướng hạ cấp HTTPS -> HTTP (HTTP downgrade redirect).
- Chống Zip-Slip, symlink độc hại và Zip Bomb (giới hạn tổng dung lượng giải nén thực & số tệp tối đa).
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
import inspect
from pathlib import Path
import shutil
import stat
import threading
from typing import Any, Callable, Dict, List, Optional
import urllib.parse
import urllib.request
import zipfile

from .config import _dir_is_writable, user_profiles_dir

_CHUNK_BYTES = 64 * 1024
DEFAULT_DOWNLOAD_TIMEOUT_SEC = 30.0
DEFAULT_MAX_UNCOMPRESSED_BYTES = 256 * 1024 * 1024  # 256 MB
DEFAULT_MAX_ZIP_FILES = 2000


@dataclass(frozen=True)
class ModelSpec:
    """Thông tin một model AI ngoại tuyến được SENSE hỗ trợ."""

    model_id: str
    display_name: str
    filename: str
    url: str
    approx_mb: float
    version: str = ""
    sha256: str = ""
    is_zip: bool = False
    extracted_dir_name: str = ""
    description: str = ""
    max_uncompressed_bytes: int = DEFAULT_MAX_UNCOMPRESSED_BYTES
    max_zip_files: int = DEFAULT_MAX_ZIP_FILES
    max_download_bytes: int = 150 * 1024 * 1024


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
        url="https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task",
        approx_mb=3.8,
        version="1",
        is_zip=False,
        description="Model theo dõi 478 mốc khuôn mặt & tròng mắt (Tasks API v1, ít CPU).",
        max_download_bytes=50 * 1024 * 1024,
    ),
    "vosk_vn_small": ModelSpec(
        model_id="vosk_vn_small",
        display_name="Vosk Tiếng Việt (Nhỏ)",
        filename="vosk-model-small-vn-0.4.zip",
        url="https://alphacephei.com/vosk/models/vosk-model-small-vn-0.4.zip",
        approx_mb=32.0,
        version="0.4",
        is_zip=True,
        extracted_dir_name="vosk-model-small-vn-0.4",
        description="Model nhận lệnh & đọc chính tả tiếng Việt 100% offline (v0.4).",
        max_uncompressed_bytes=200 * 1024 * 1024,
        max_zip_files=1000,
        max_download_bytes=120 * 1024 * 1024,
    ),
}


def _validate_https_url(url: str) -> None:
    parsed = urllib.parse.urlparse(str(url or "").strip())
    if parsed.scheme.lower() != "https" or not parsed.netloc:
        raise ValueError(f"Từ chối URL không dùng HTTPS an toàn: '{url}'")


class _HttpsOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Chặn tuyệt đối chuyển hướng hạ cấp HTTPS -> HTTP hoặc giao thức không an toàn."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        _validate_https_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open_https_url(url: str, *, timeout: float = DEFAULT_DOWNLOAD_TIMEOUT_SEC) -> Any:
    _validate_https_url(url)
    opener = urllib.request.build_opener(_HttpsOnlyRedirectHandler())
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "SENSE/5.1.0 (Accessibility Model Manager)"},
    )
    resp = opener.open(req, timeout=max(1.0, float(timeout)))
    final_url = getattr(resp, "geturl", lambda: url)()
    if final_url:
        _validate_https_url(str(final_url))
    return resp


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


def _is_zip_symlink(info: zipfile.ZipInfo) -> bool:
    mode = (info.external_attr >> 16) & 0xFFFF
    return bool(mode and stat.S_ISLNK(mode))


def _safe_extract_zip(
    zip_path: Path,
    target_dir: Path,
    *,
    max_uncompressed_bytes: int = DEFAULT_MAX_UNCOMPRESSED_BYTES,
    max_files: int = DEFAULT_MAX_ZIP_FILES,
    cancel_event: Optional[threading.Event] = None,
) -> None:
    """Giải nén zip an toàn: chặn Zip-Slip, symlink độc hại & Zip Bomb (kiểm soát byte giải nén thực)."""
    target_resolved = target_dir.resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    max_bytes_limit = max(1024, int(max_uncompressed_bytes))
    max_files_limit = max(1, int(max_files))
    created_paths: List[Path] = []

    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            members = zf.infolist()
            if len(members) > max_files_limit:
                raise ValueError(
                    f"Từ chối giải nén (Zip Bomb): số lượng tệp ({len(members)}) vượt giới hạn ({max_files_limit})."
                )

            declared_total = 0
            for info in members:
                if _is_zip_symlink(info):
                    raise ValueError(f"Từ chối giải nén liên kết tượng trưng (symlink): {info.filename}")
                member_path = (target_dir / info.filename).resolve()
                try:
                    member_path.relative_to(target_resolved)
                except ValueError as exc:
                    raise ValueError(f"Từ chối giải nén đường dẫn không an toàn (Zip-Slip): {info.filename}") from exc
                declared_total += max(0, int(info.file_size))
                if declared_total > max_bytes_limit:
                    raise ValueError(
                        f"Từ chối giải nén (Zip Bomb): dung lượng khai báo ({declared_total} B) vượt giới hạn ({max_bytes_limit} B)."
                    )

            actual_total = 0
            for info in members:
                if cancel_event is not None and cancel_event.is_set():
                    raise RuntimeError("Đã hủy giải nén model theo yêu cầu người dùng.")
                dest_path = (target_dir / info.filename).resolve()
                if info.is_dir():
                    dest_path.mkdir(parents=True, exist_ok=True)
                    continue
                dest_path.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src_fh, dest_path.open("wb") as dst_fh:
                    created_paths.append(dest_path)
                    while True:
                        if cancel_event is not None and cancel_event.is_set():
                            raise RuntimeError("Đã hủy giải nén model theo yêu cầu người dùng.")
                        chunk = src_fh.read(_CHUNK_BYTES)
                        if not chunk:
                            break
                        actual_total += len(chunk)
                        if actual_total > max_bytes_limit:
                            raise ValueError(
                                f"Từ chối giải nén (Zip Bomb): dung lượng giải nén thực ({actual_total} B) vượt giới hạn ({max_bytes_limit} B)."
                            )
                        dst_fh.write(chunk)
    except Exception:
        for fp in reversed(created_paths):
            try:
                fp.unlink(missing_ok=True)
            except OSError:
                pass
        raise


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


def _invoke_opener(opener: Optional[Callable[..., Any]], url: str, timeout_sec: float) -> Any:
    _validate_https_url(url)
    if opener is None:
        return _open_https_url(url, timeout=timeout_sec)

    # Hỗ trợ cả opener nhận (url, timeout=...) lẫn lambda 1 tham số trong unit test
    try:
        sig = inspect.signature(opener)
        params = sig.parameters
        accepts_timeout = (
            "timeout" in params
            or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        )
    except (TypeError, ValueError):
        accepts_timeout = False

    resp = opener(url, timeout=timeout_sec) if accepts_timeout else opener(url)
    final_url = None
    geturl = getattr(resp, "geturl", None)
    if callable(geturl):
        final_url = geturl()
    elif hasattr(resp, "url"):
        final_url = getattr(resp, "url")
    if final_url:
        _validate_https_url(str(final_url))
    return resp


def download_model(
    model_id: str,
    *,
    dest_dir: Optional[Path] = None,
    progress_cb: Optional[Callable[[int, int], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    opener: Optional[Callable[..., Any]] = None,
    timeout_sec: float = DEFAULT_DOWNLOAD_TIMEOUT_SEC,
    expected_sha256: Optional[str] = None,
    max_uncompressed_bytes: Optional[int] = None,
    max_zip_files: Optional[int] = None,
) -> Path:
    """Tải model an toàn vào ``dest_dir`` (HTTPS-only, timeout 30s, SHA-256, chống Zip-Slip & Zip Bomb)."""
    key = str(model_id or "").strip().lower()
    if key not in MODEL_CATALOG:
        raise ValueError(f"Mã model không hợp lệ '{model_id}'. Hỗ trợ: {', '.join(MODEL_CATALOG.keys())}")
    spec = MODEL_CATALOG[key]
    if cancel_event is not None and cancel_event.is_set():
        raise RuntimeError("Đã hủy tải model theo yêu cầu người dùng.")

    target_root = models_dir(dest_dir)
    target_root.mkdir(parents=True, exist_ok=True)

    final_archive_or_file = target_root / spec.filename
    part_path = target_root / f"{spec.filename}.part"
    want_sha = (expected_sha256 if expected_sha256 is not None else spec.sha256).strip().lower()
    if want_sha and (len(want_sha) != 64 or any(ch not in "0123456789abcdef" for ch in want_sha)):
        raise ValueError(f"Chuỗi SHA-256 kỳ vọng không hợp lệ: '{want_sha}'")

    try:
        with _invoke_opener(opener, spec.url, max(1.0, float(timeout_sec))) as resp:
            total = 0
            headers = getattr(resp, "headers", None)
            if headers is not None:
                raw_len = headers.get("Content-Length")
                if raw_len is not None:
                    try:
                        total = max(0, int(raw_len))
                    except (TypeError, ValueError):
                        total = 0

            max_dl = max(1024 * 1024, int(spec.max_download_bytes))
            if total > max_dl:
                raise ValueError(
                    f"Kích thước tệp tải về ({total} byte) vượt giới hạn an toàn ({max_dl} byte)."
                )

            downloaded = 0
            hasher = hashlib.sha256()
            with part_path.open("wb") as out_fh:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise RuntimeError("Đã hủy tải model theo yêu cầu người dùng.")
                    chunk = resp.read(_CHUNK_BYTES)
                    if not chunk:
                        break
                    downloaded += len(chunk)
                    if downloaded > max_dl:
                        raise ValueError(
                            f"Dung lượng tải về vượt giới hạn an toàn ({max_dl} byte) cho '{spec.model_id}'."
                        )
                    out_fh.write(chunk)
                    hasher.update(chunk)
                    if progress_cb is not None:
                        progress_cb(downloaded, total)

        if want_sha:
            actual_sha = hasher.hexdigest().lower()
            if not hmac.compare_digest(actual_sha, want_sha):
                raise ValueError(
                    f"Kiểm tra toàn vẹn SHA-256 thất bại cho '{spec.model_id}': "
                    f"nhận {actual_sha[:16]}…, kỳ vọng {want_sha[:16]}…."
                )

        if spec.is_zip:
            staging_dir = target_root / f".{spec.model_id}.staging"
            if staging_dir.exists():
                shutil.rmtree(staging_dir, ignore_errors=True)
            lim_bytes = spec.max_uncompressed_bytes if max_uncompressed_bytes is None else int(max_uncompressed_bytes)
            lim_files = spec.max_zip_files if max_zip_files is None else int(max_zip_files)
            try:
                _safe_extract_zip(
                    part_path,
                    staging_dir,
                    max_uncompressed_bytes=lim_bytes,
                    max_files=lim_files,
                    cancel_event=cancel_event,
                )
                staged_inner = staging_dir / spec.extracted_dir_name
                if not staged_inner.is_dir():
                    for child in sorted(staging_dir.iterdir()):
                        if child.is_dir() and spec.extracted_dir_name.lower() in child.name.lower():
                            staged_inner = child
                            break
                expected_dir = target_root / (staged_inner.name if staged_inner.is_dir() else spec.extracted_dir_name)
                if staged_inner.is_dir():
                    backup_dir = target_root / f".{spec.model_id}.old"
                    if backup_dir.exists():
                        shutil.rmtree(backup_dir, ignore_errors=True)
                    if expected_dir.exists():
                        expected_dir.replace(backup_dir)
                    try:
                        staged_inner.replace(expected_dir)
                    except Exception:
                        if backup_dir.exists() and not expected_dir.exists():
                            backup_dir.replace(expected_dir)
                        raise
                    if backup_dir.exists():
                        shutil.rmtree(backup_dir, ignore_errors=True)
                    return expected_dir
                # Archive chứa trực tiếp các tệp không có thư mục bọc ngoài
                for child in list(staging_dir.iterdir()):
                    dst = target_root / child.name
                    if dst.exists():
                        if dst.is_dir():
                            shutil.rmtree(dst, ignore_errors=True)
                        else:
                            dst.unlink(missing_ok=True)
                    child.replace(dst)
                return target_root
            finally:
                try:
                    part_path.unlink(missing_ok=True)
                except OSError:
                    pass
                if staging_dir.exists():
                    shutil.rmtree(staging_dir, ignore_errors=True)

        part_path.replace(final_archive_or_file)
        return final_archive_or_file
    except Exception:
        try:
            part_path.unlink(missing_ok=True)
        except OSError:
            pass
        if spec.is_zip:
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
