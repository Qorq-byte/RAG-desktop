"""Local Tesseract adapter for optional scanned-PDF recognition."""

from pathlib import Path
import subprocess
import tempfile

import pymupdf

from ragdb.domain.errors import DocumentParseError


class TesseractOcr:
    def __init__(self, executable_path: Path, languages: str, dpi: int) -> None:
        self.executable_path, self.languages, self.dpi = executable_path, languages, dpi

    def recognize_page(self, page: pymupdf.Page, uri: str) -> str:
        if not self.executable_path.is_file():
            raise DocumentParseError(uri, f"未找到 Tesseract：{self.executable_path}")
        scale = self.dpi / 72
        # PyMuPDF can replace an existing file, leaving a NamedTemporaryFile
        # handle pointing at the old file on Windows. Clean up the whole directory.
        with tempfile.TemporaryDirectory(prefix="ragdb-ocr-") as directory:
            image = Path(directory) / "page.png"
            page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False).save(str(image))
            try:
                completed = subprocess.run(
                    [str(self.executable_path), str(image), "stdout", "-l", self.languages],
                    capture_output=True, text=True, encoding="utf-8", timeout=120, check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except subprocess.TimeoutExpired:
                raise DocumentParseError(uri, "Tesseract 识别超时，请降低 OCR 分辨率后重试。") from None
            except OSError:
                raise DocumentParseError(uri, "无法运行 Tesseract，请检查可执行文件和访问权限。") from None
        if completed.returncode:
            raise DocumentParseError(uri, f"Tesseract 识别失败（退出码 {completed.returncode}），请检查语言包。")
        return completed.stdout.strip()
