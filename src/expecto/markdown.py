from __future__ import annotations

import re

from expecto.style import code_sgr, sgr

_TOKEN = re.compile(r"\n|`+|\*{2,}")
_OPENING = re.compile(r"`(?!`)|\*\*(?=\*?[^\s*])")
# The whole span, by its opening mark. The spaces next to "**" tell bold
# from an operator, as in "2 ** 3 ** 4".
_SPANS: dict[str, re.Pattern[str]] = {
    "`": re.compile(r"`([^`\n]+)`(?!`)"),
    "**": re.compile(r"\*\*((?:`[^`\n]*`|[^`\n])+?)(?<!\s)\*\*(?!\*)"),
}


def _styled(mark: str, text: str) -> str:
    if mark == "`":
        return f"{code_sgr()}{text}{sgr()}"
    text = _SPANS["`"].sub(lambda code: _styled("`", code.group(1)), text)
    return f"\x1b[1m{text}\x1b[22m"


class MarkdownRenderer:
    """Turns **text** and `text` in streamed Markdown into bold and colored
    text for the terminal.

    An opening mark is held back until its counterpart or the end of the
    line arrives, so that one without a counterpart, as in "src/**/*.py",
    is shown as it is. Nothing changes in a fenced code block."""

    def __init__(self) -> None:
        self._pending = ""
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
            if token.group().startswith("```"):
                self._fenced = not self._fenced
            elif not self._fenced and (opening := _OPENING.match(text, pos)):
                mark = opening.group()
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
        return "".join(shown)
