from __future__ import annotations

import re

from expecto.style import code_sgr, sgr

_TOKEN = re.compile(r"\n|`+|\*{2,}|^#+", re.MULTILINE)
_OPENING = re.compile(r"`(?!`)|\*\*(?=\*?[^\s*])|#{1,6}(?= )")
# The whole span, by the first character of its mark. The group is what is
# shown. The spaces next to "**" tell bold from an operator, as in
# "2 ** 3 ** 4".
_SPANS: dict[str, re.Pattern[str]] = {
    "`": re.compile(r"`([^`\n]+)`(?!`)"),
    "*": re.compile(r"\*\*((?:`[^`\n]*`|[^`\n])+?)(?<!\s)\*\*(?!\*)"),
    "#": re.compile(r"(#+ +[^\n]+)"),
}
_BOLD = "\x1b[1m"
_NOT_BOLD = "\x1b[22m"


def _styled(mark: str, text: str) -> str:
    if mark == "`":
        return f"{code_sgr()}{text}{sgr()}"
    if mark == "#":
        renderer = MarkdownRenderer(line_start=False)
        text = (renderer.feed(text) + renderer.flush()).replace(_NOT_BOLD, "")
    else:
        text = _SPANS["`"].sub(lambda code: _styled("`", code.group(1)), text)
    return f"{_BOLD}{text}{_NOT_BOLD}"


class MarkdownRenderer:
    """Turns **text**, `text`, and "# headings" in streamed Markdown into
    bold and colored text for the terminal.

    An opening mark is held back until its counterpart or the end of the
    line arrives, so that one without a counterpart, as in "src/**/*.py",
    is shown as it is. Nothing changes in a fenced code block."""

    def __init__(self, line_start: bool = True) -> None:
        self._pending = ""
        self._line_start = line_start  # whether _pending begins a line
        self._fenced = False

    def feed(self, text: str) -> str:
        """Returns what can be shown so far."""
        self._pending += text
        return self._take(final=False)

    def flush(self) -> str:
        """Returns the rest, when no more text follows."""
        return self._take(final=True)

    def _take(self, final: bool) -> str:
        text = self._pending
        shown: list[str] = []
        pos = 0
        while (token := _TOKEN.search(text, pos)) is not None:
            shown.append(text[pos:token.start()])
            pos = token.start()
            if token.group() != "\n" and token.end() == len(text) and not final:
                break  # the mark may go on
            mark = token.group()[0]
            mid_line = mark == "#" and pos == 0 and not self._line_start
            if token.group().startswith("```"):
                self._fenced = not self._fenced
            elif not self._fenced and not mid_line and _OPENING.match(text, pos):
                span = _SPANS[mark].match(text, pos)
                complete = "\n" in text[pos:] if span is None else span.end() < len(text)
                if not complete and not final:
                    break
                if span is not None:
                    shown.append(_styled(mark, span.group(1)))
                    pos = span.end()
                    continue
            shown.append(token.group())
            pos = token.end()
        else:
            # A "*" at the end may be the first half of a "**".
            end = len(text) - (not final and text.endswith("*", pos))
            shown.append(text[pos:end])
            pos = end
        self._pending = text[pos:]
        if pos > 0:
            self._line_start = text[pos - 1] == "\n"
        return "".join(shown)
