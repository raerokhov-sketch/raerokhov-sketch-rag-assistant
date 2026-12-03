"""Модели данных Google Drive."""

from dataclasses import dataclass


@dataclass(frozen=True)
class DriveItem:
    """Элемент папки Google Drive.

    ``is_folder`` равен ``None``, если тип элемента достоверно определить
    не удалось: публичный листинг папки не отдаёт MIME-тип.
    """

    file_id: str
    name: str
    is_folder: bool | None = None
    web_view_link: str = ""


@dataclass(frozen=True)
class DownloadedFile:
    """Скачанное содержимое файла и его хеш."""

    content: bytes
    sha256: str
    content_type: str
