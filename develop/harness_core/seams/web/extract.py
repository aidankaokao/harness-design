"""HTML → 純文字。

**為什麼不用 beautifulsoup / readability**：標準函式庫的 ``html.parser`` 已經夠用，
而這件事的難處不在剖析，在**丟掉什麼**。一個 200 KB 的網頁裡，模型要的通常是那 3 KB
的正文；剩下的導覽列、腳本、樣式進了 context 就是純粹的成本，而且會把真正的內容
推到注意力的邊緣。

所以這裡不追求還原版面，只做三件事：丟掉不是給人讀的東西、在區塊之間換行、把空白
收乾淨。之後真的需要「照著版面讀」的時候，那是另一個 provider（無頭瀏覽器），不是
把這裡改複雜。
"""

from __future__ import annotations

import re
from html.parser import HTMLParser

SKIP_TAGS = frozenset(
    {"script", "style", "noscript", "template", "svg", "canvas", "iframe", "form"}
)
"""裡面的文字整段丟掉。不是「不重要」，是**根本不是給人讀的**。"""

BLOCK_TAGS = frozenset(
    {
        "p", "div", "br", "hr", "li", "tr", "td", "th", "section", "article",
        "header", "footer", "nav", "aside", "main", "figure", "figcaption",
        "blockquote", "pre", "table", "ul", "ol", "dl", "dt", "dd", "form",
        "h1", "h2", "h3", "h4", "h5", "h6",
    }
)
"""結束（或開始）時要換行的標籤。沒有這些，整頁會變成一條沒有段落的長字串。"""

_SPACES = re.compile(r"[ \t\r\f\v]+")
_BLANKS = re.compile(r"\n{3,}")


class _Extractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self._chunks: list[str] = []
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in SKIP_TAGS:
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag in BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in SKIP_TAGS:
            # ⚠️ 不能歸零：巢狀的 <script> 是合法的 HTML（也是常見的規避手法）。
            self._skip = max(0, self._skip - 1)
        elif tag == "title":
            self._in_title = False
        elif tag in BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        if self._in_title:
            self.title += data.strip()
            return
        self._chunks.append(data)

    def text(self) -> str:
        return _tidy("".join(self._chunks))


def _tidy(text: str) -> str:
    lines = (_SPACES.sub(" ", line).strip() for line in text.split("\n"))
    return _BLANKS.sub("\n\n", "\n".join(lines)).strip()


def html_to_text(html: str) -> tuple[str, str]:
    """把一頁 HTML 抽成標題與正文。

    :param html: 原始 HTML。
    :returns: ``(標題, 正文)``；剖析不了就回原文（**不要丟掉內容**——壞掉的 HTML
        還是可能有模型要的字）。
    """
    parser = _Extractor()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # noqa: BLE001 —— 網頁本來就會壞
        return parser.title, _tidy(html)
    return parser.title, parser.text()


__all__ = ["BLOCK_TAGS", "SKIP_TAGS", "html_to_text"]
