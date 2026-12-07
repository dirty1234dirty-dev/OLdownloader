"""``AboutDialog`` / ``AboutBody`` — identity and the product introduction.

The wording mirrors https://about.olithm.eu.cc/ (the OLITHM product overview)
and its OLdownloader detail page https://oldl.olithm.eu.cc/ , so the app never
describes itself differently from the site that sells it.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QFrame, QGridLayout, QHBoxLayout,
                               QLabel, QPushButton, QScrollArea, QVBoxLayout,
                               QWidget)

from ... import __version__
from ... import i18n
from ...i18n import tr
from ..components import CaptionLabel, TitleLabel, icon_label

__all__ = ["AboutBody", "AboutDialog", "ABOUT_URL", "STORE_URL", "WEBSITE_URL"]

#: OLdownloader detail page — the source of every claim made below.
WEBSITE_URL = "https://oldl.olithm.eu.cc/"
#: Store front for card keys and the rest of the product line.
STORE_URL = "https://olithm.eu.cc/"
#: The company overview the product blurb is taken from.
ABOUT_URL = "https://about.olithm.eu.cc/"

#: ``(icon name, title key)`` in the order the site lists them.
FEATURES: tuple[tuple[str, str], ...] = (
    ("speed", "about.feature.speed"),
    ("check", "about.feature.final"),
    ("retry", "about.feature.resume"),
    ("settings", "about.feature.balance"),
    ("download", "about.feature.stream"),
    ("play", "about.feature.youtube"),
    ("link", "about.feature.extension"),
    ("info", "about.feature.languages"),
)


class _FeatureRow(QWidget):
    """One icon + label line. Borderless: the page is a list, not a card wall."""

    def __init__(self, icon_name: str, text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.icon_name = icon_name
        self.icon = icon_label(icon_name, 16, self)
        self.label = QLabel(text, self)
        self.label.setWordWrap(True)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(9)
        row.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignTop)
        row.addWidget(self.label, 1)

    def set_text(self, text: str) -> None:
        self.label.setText(text)


class AboutBody(QFrame):
    """Shared content: identity, introduction, features, site links."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._initWidget()
        self._initLayout()
        self._initConnection()

    def _initWidget(self) -> None:
        self.logo = icon_label("app", 52, self)
        self.heading = TitleLabel("OLdownloader", self)
        self.tagline = CaptionLabel(tr("about.tagline"), self)
        self.version = CaptionLabel(tr("about.version", version=__version__), self)
        self.description = QLabel(tr("about.description"), self)
        self.description.setWordWrap(True)
        self.description.setTextFormat(Qt.TextFormat.RichText)
        self.description.setOpenExternalLinks(True)
        self.features_title = CaptionLabel(tr("about.features_title"), self)
        self.features = [_FeatureRow(name, tr(key), self) for name, key in FEATURES]
        self.website = self._link("about.website", WEBSITE_URL)
        self.store = self._link("about.store", STORE_URL)
        self.about_site = self._link("about.about_site", ABOUT_URL)

    def _link(self, key: str, url: str) -> QLabel:
        label = QLabel(tr(key, url=url), self)
        label.setTextFormat(Qt.TextFormat.RichText)
        label.setOpenExternalLinks(True)
        label.setWordWrap(True)
        label.setToolTip(url)
        return label

    def _initLayout(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(14)

        head = QHBoxLayout()
        head.setSpacing(14)
        head.addWidget(self.logo, 0, Qt.AlignmentFlag.AlignTop)
        names = QVBoxLayout()
        names.setContentsMargins(0, 0, 0, 0)
        names.setSpacing(3)
        names.addWidget(self.heading)
        names.addWidget(self.tagline)
        names.addWidget(self.version)
        head.addLayout(names, 1)
        root.addLayout(head)

        root.addWidget(self.description)
        root.addSpacing(2)
        root.addWidget(self.features_title)

        # Two columns on a wide window, one when the page is narrow. A grid
        # keeps the rows aligned without wrapping every row in its own frame.
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(24)
        grid.setVerticalSpacing(9)
        for index, row in enumerate(self.features):
            grid.addWidget(row, index // 2, index % 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        root.addLayout(grid)

        root.addSpacing(4)
        links = QVBoxLayout()
        links.setContentsMargins(0, 0, 0, 0)
        links.setSpacing(5)
        links.addWidget(self.website)
        links.addWidget(self.store)
        links.addWidget(self.about_site)
        root.addLayout(links)
        root.addStretch(1)

    def _initConnection(self) -> None:
        # Transient: ``Signal`` holds the bound method weakly, so a collected
        # body takes its connection with it.
        i18n.changed.connect(self.retranslate)

    # -- language ------------------------------------------------------------- #

    def retranslate(self) -> None:
        """Re-read every string after ``i18n.changed``."""
        self.tagline.setText(tr("about.tagline"))
        self.version.setText(tr("about.version", version=__version__))
        self.description.setText(tr("about.description"))
        self.features_title.setText(tr("about.features_title"))
        for row, (_name, key) in zip(self.features, FEATURES):
            row.set_text(tr(key))
        self.website.setText(tr("about.website", url=WEBSITE_URL))
        self.store.setText(tr("about.store", url=STORE_URL))
        self.about_site.setText(tr("about.about_site", url=ABOUT_URL))


class AboutDialog(QDialog):
    """Modal About box (same body as :class:`ol_downloader.ui.pages.about.AboutPage`)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("about.window_title"))
        self.setModal(True)
        self.setMinimumSize(640, 520)
        self._initWidget()
        self._initLayout()
        self._initConnection()

    def _initWidget(self) -> None:
        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.body = AboutBody()
        self.scroll.setWidget(self.body)
        self.close_button = QPushButton(tr("common.close"), self)
        self.close_button.setObjectName("primary")

    def _initLayout(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 18)
        root.setSpacing(12)
        root.addWidget(self.scroll, 1)
        footer = QHBoxLayout()
        footer.addStretch(1)
        footer.addWidget(self.close_button)
        root.addLayout(footer)

    def _initConnection(self) -> None:
        self.close_button.clicked.connect(self.accept)
        # ``self.body`` listens for its own text; this covers the chrome.
        i18n.changed.connect(self.retranslate)

    def retranslate(self) -> None:
        """Re-read the chrome after ``i18n.changed`` (the body does its own)."""
        self.setWindowTitle(tr("about.window_title"))
        self.close_button.setText(tr("common.close"))
