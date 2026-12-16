"""The cover (artwork) panel of the selected record."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QMimeData, Qt, Signal
from PySide6.QtGui import (
    QDragEnterEvent,
    QDropEvent,
    QPixmap,
)
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QLabel,
    QMessageBox,
)

from services.artwork_service import ArtworkError, ArtworkService
from ui.base import WindowBase


class ArtworkLabel(QLabel):
    """
    The picture area of the Cover panel. Besides showing the image it
    accepts an image file dragged onto it from the file explorer and
    reports its path through imageDropped; what to do with the file
    is up to the window.
    """

    imageDropped = Signal(str)

    SIDE = 200

    def __init__(self) -> None:
        super().__init__("No cover")
        self.setFixedSize(self.SIDE, self.SIDE)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setAcceptDrops(True)

    @staticmethod
    def _dropped_file(mime: QMimeData) -> str | None:
        if not mime.hasUrls():
            return None

        for url in mime.urls():
            if url.isLocalFile():
                return url.toLocalFile()

        return None

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self._dropped_file(event.mimeData()) is not None:
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        path = self._dropped_file(event.mimeData())

        if path is None:
            event.ignore()
            return

        event.acceptProposedAction()
        self.imageDropped.emit(path)


class CoverMixin(WindowBase):
    """The cover (artwork) panel of the selected record."""

    def _current_record_id(self) -> int | None:
        """The selected record's ID, only when a Records row is selected."""

        if self.current_table != "Records" or self.current_row is None:
            return None

        primary_key = self.db.primary_key("Records")
        value = self.current_row.get(primary_key) if primary_key else None

        return value if isinstance(value, int) else None

    def _update_cover_panel(self) -> None:
        record_id = self._current_record_id()
        self.cover_group.setVisible(record_id is not None)

        if record_id is None:
            return

        self.cover_label.clear()
        path = ArtworkService().get(record_id)
        pixmap = QPixmap()

        if path is not None:
            try:
                # Read the bytes rather than QPixmap(path), so a cover
                # that was just replaced is never served from a cache.
                loaded = pixmap.loadFromData(path.read_bytes())
            except OSError:
                loaded = False
        else:
            loaded = False

        if loaded:
            self.cover_label.setPixmap(
                pixmap.scaled(
                    self.cover_label.size(),
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        elif path is not None:
            self.cover_label.setText("The cover file\ncannot be read")
        else:
            self.cover_label.setText("No cover\n(drop an image here)")

        self.cover_remove_button.setEnabled(path is not None)

    def _choose_cover(self) -> None:
        if self._current_record_id() is None:
            return

        filename, _ = QFileDialog.getOpenFileName(
            self,
            "Choose a cover image",
            str(Path.home()),
            "Images (*.png *.jpg *.jpeg *.gif *.bmp *.webp *.tif *.tiff);;"
            "All Files (*)",
        )
        if filename:
            self._set_cover(Path(filename))

    def _on_cover_dropped(self, filename: str) -> None:
        self._set_cover(Path(filename))

    def _set_cover(self, source: Path) -> None:
        record_id = self._current_record_id()
        if record_id is None:
            return

        try:
            ArtworkService().set_image(record_id, source)
        except ArtworkError as exc:
            self.message_label.setText(f"Cover not changed: {exc}")
            return

        self._update_cover_panel()
        self.message_label.setText("Cover updated.")

    def _remove_cover(self) -> None:
        record_id = self._current_record_id()
        if record_id is None or self.current_row is None:
            return

        primary_key = self.db.primary_key("Records") or "RecordID"
        answer = QMessageBox.question(
            self,
            "Remove cover",
            f"Remove the cover of "
            f"{self._record_description('Records', primary_key, self.current_row)}?"
            "\n\nThe image file is deleted and cannot be brought back.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        try:
            ArtworkService().remove(record_id)
        except OSError as exc:
            self.message_label.setText(f"Cover not removed: {exc}")
            return

        self._update_cover_panel()
        self.message_label.setText("Cover removed.")
