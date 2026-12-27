import pytest

from expecto.screen_buffer import ScreenBuffer
from expecto.settle import ShellState


class TestScreenBuffer:
    def test_feed_and_get_text(self) -> None:
        buf = ScreenBuffer(rows=24, cols=80)
        buf.feed(b"hello world")
        text = buf.get_text()
        assert "hello world" in text

    def test_multiline_output(self) -> None:
        buf = ScreenBuffer(rows=24, cols=80)
        buf.feed(b"line1\r\nline2\r\nline3")
        text = buf.get_text()
        assert "line1" in text
        assert "line2" in text
        assert "line3" in text

    def test_ansi_escape_stripped(self) -> None:
        buf = ScreenBuffer(rows=24, cols=80)
        buf.feed(b"\x1b[31mred text\x1b[0m")
        text = buf.get_text()
        assert "red text" in text
        assert "\x1b" not in text

    def test_trailing_blank_lines_stripped(self) -> None:
        buf = ScreenBuffer(rows=10, cols=80)
        buf.feed(b"only line")
        text = buf.get_text()
        lines = text.split("\n")
        assert lines[-1] != ""

    def test_multibyte_text(self) -> None:
        buf = ScreenBuffer(rows=24, cols=80)
        buf.feed("こんにちは world".encode())
        assert "こんにちは world" in buf.get_text()

    def test_multibyte_split_across_feeds(self) -> None:
        # pty output arrives in os.read() chunks, so a character can be cut
        # in half at a chunk boundary; decoding spans feeds so it survives.
        buf = ScreenBuffer(rows=24, cols=80)
        data = "あいうえお".encode()
        buf.feed(data[:4])  # cuts the second character in the middle
        buf.feed(data[4:])
        assert "あいうえお" in buf.get_text()
        assert "�" not in buf.get_text()

    def test_invalid_bytes_become_replacement_chars(self) -> None:
        buf = ScreenBuffer(rows=24, cols=80)
        buf.feed(b"a\xffb")
        assert "a�b" in buf.get_text()

    def test_resize(self) -> None:
        buf = ScreenBuffer(rows=24, cols=80)
        buf.resize(40, 120)
        buf.feed(b"after resize")
        text = buf.get_text()
        assert "after resize" in text

    def test_scrollback_preserved(self) -> None:
        buf = ScreenBuffer(rows=3, cols=40, scrollback_lines=100)
        for i in range(10):
            buf.feed(f"line {i}\r\n".encode())
        text = buf.get_text()
        assert "line 0" in text
        assert "line 9" in text

    def test_empty_buffer(self) -> None:
        buf = ScreenBuffer(rows=24, cols=80)
        text = buf.get_text()
        assert text == ""

    def test_get_cursor_col(self) -> None:
        buf = ScreenBuffer(rows=24, cols=80)
        buf.feed(b"user@host:~$ ")
        assert buf.get_cursor_col() == 13

    def test_get_cursor_col_after_newline(self) -> None:
        buf = ScreenBuffer(rows=24, cols=80)
        buf.feed(b"line1\r\nuser@host:~$ ")
        assert buf.get_cursor_col() == 13


class TestGetTextSince:
    def test_only_new_output(self) -> None:
        """Output fed before mark() is excluded; the echo and output after are included."""
        buf = ScreenBuffer(rows=24, cols=80)
        buf.feed(b"old command output\r\nuser@host:~$ ")
        mark = buf.mark()
        buf.feed(b"ls\r\nfile1  file2\r\nuser@host:~$ ")
        text = buf.get_text_since(mark)
        assert "old command output" not in text
        assert "user@host:~$ ls" in text
        assert "file1  file2" in text

    def test_no_change_returns_empty(self) -> None:
        buf = ScreenBuffer(rows=24, cols=80)
        buf.feed(b"some output\r\nuser@host:~$ ")
        mark = buf.mark()
        assert buf.get_text_since(mark) == ""

    def test_scrolling_output_excludes_old_screen(self) -> None:
        """When new output scrolls the screen, pre-mark rows pushed into
        history are not included, while all new output is."""
        buf = ScreenBuffer(rows=5, cols=40, scrollback_lines=100)
        for i in range(4):
            buf.feed(f"old {i}\r\n".encode())
        buf.feed(b"$ ")
        mark = buf.mark()
        buf.feed(b"seq 20\r\n")
        for i in range(20):
            buf.feed(f"new {i}\r\n".encode())
        buf.feed(b"$ ")
        text = buf.get_text_since(mark)
        assert "old 0" not in text
        assert "old 3" not in text
        assert "$ seq 20" in text
        for i in range(20):
            assert f"new {i}" in text

    def test_history_overflow_adds_truncation_note(self) -> None:
        """Output larger than the scrollback capacity carries a truncation note."""
        buf = ScreenBuffer(rows=3, cols=40, scrollback_lines=5)
        buf.feed(b"$ ")
        mark = buf.mark()
        for i in range(30):
            buf.feed(f"flood {i}\r\n".encode())
        text = buf.get_text_since(mark)
        assert "truncated" in text
        assert "flood 29" in text

    def test_carriage_return_rewrite(self) -> None:
        """A line rewritten in place (progress bar) appears once, final state only."""
        buf = ScreenBuffer(rows=24, cols=80)
        buf.feed(b"$ ")
        mark = buf.mark()
        buf.feed(b"download\r\n")
        buf.feed(b"progress 10%\rprogress 50%\rprogress 100%")
        text = buf.get_text_since(mark)
        assert "progress 100%" in text
        assert "progress 10%" not in text
        assert "progress 50%" not in text

    def test_clear_screen_includes_redrawn_content(self) -> None:
        """After a clear-screen redraw, the new content is included."""
        buf = ScreenBuffer(rows=10, cols=40)
        buf.feed(b"old stuff\r\n$ ")
        mark = buf.mark()
        buf.feed(b"\x1b[2J\x1b[Hfresh content")
        text = buf.get_text_since(mark)
        assert "fresh content" in text
        assert "old stuff" not in text

    def test_two_sequential_marks(self) -> None:
        """Each mark captures only its own command's output."""
        buf = ScreenBuffer(rows=24, cols=80)
        buf.feed(b"$ ")
        mark1 = buf.mark()
        buf.feed(b"cmd1\r\nresult1\r\n$ ")
        text1 = buf.get_text_since(mark1)
        mark2 = buf.mark()
        buf.feed(b"cmd2\r\nresult2\r\n$ ")
        text2 = buf.get_text_since(mark2)
        assert "result1" in text1
        assert "result2" not in text1
        assert "result2" in text2
        assert "result1" not in text2

    def test_keyboard_mode_query_keeps_the_screen(self) -> None:
        # vim sends this at startup.
        buf = ScreenBuffer(rows=24, cols=80)
        buf.feed(b"$ vim\x1b[?4m after")
        assert buf.get_visible_text() == "$ vim after"


class TestProgramState:
    def test_shell_state(self) -> None:
        buf = ScreenBuffer()
        assert buf.shell_state is ShellState.INIT
        buf.feed(b"\x1b[?2004h$ ")
        assert buf.shell_state is ShellState.READY
        buf.feed(b"ls\r\n\x1b[?2004l")
        assert buf.shell_state is ShellState.RUNNING

    def test_split_across_feeds(self) -> None:
        buf = ScreenBuffer()
        buf.feed(b"\x1b[?20")
        buf.feed(b"04h")
        assert buf.shell_state is ShellState.READY

    def test_full_screen(self) -> None:
        buf = ScreenBuffer()
        buf.feed(b"\x1b[?1049h")
        assert buf.full_screen
        buf.feed(b"\x1b[?1049l")
        assert not buf.full_screen

    @pytest.mark.parametrize(("data", "pending"), [
        (b"ls", True), (b"ls\r", False), (b"ls\n", False), (b"ls\x03", False),
        (b"\x1b[A", True), (b"a\rb", True), (b"\x1b\r", False),
        (b"\x1b[3;1R\x1b[?62;4c", False), (b"ls\x1b[3;1R", True),
    ])
    def test_input_pending(self, data: bytes, pending: bool) -> None:
        buf = ScreenBuffer()
        assert not buf.input_pending
        buf.record_input(data)
        assert buf.input_pending is pending


class TestControlSequences:
    @pytest.mark.parametrize("sequence", [
        b"\x1b[=5u", b"\x1b[<1u", b"\x1b[>4;2m", b"\x1b[!p", b"\x1b[4:3m",
        b"\x1b[38:2::1:2:3m", b"\x1b[2 q", b"\x1b[1 @", b'\x1b[1"q', b"\x1b[?2026$p",
        b"\x1bP+q696e646e\x1b\\", b"\x1b_Gf=1;AAAA\x1b\\", b"\x1b^x\x1b\\",
        b"\x1bPcut off\x1b[m", b"\x1b F", b"\x1b*B", b"\x1b(B", b"\x1b[31m",
        b"\x1b]0;title\x07", b"\x1b]7;file://h/\x1b\\",
        b"\x1b[9J", b"\x1b[9K", b"\x1b[1;2;3;4H", b"\x1b\x1b[=5u", b"\x01", b"\x18",
    ])
    @pytest.mark.parametrize("split", [False, True])
    def test_leaves_no_text(self, sequence: bytes, split: bool) -> None:
        """Also when it arrives byte by byte. The text after it is kept."""
        data = b"one\r\nA" + sequence + b"B"
        buf = ScreenBuffer(rows=3, cols=20)
        for chunk in [data[i:i + 1] for i in range(len(data))] if split else [data]:
            buf.feed(chunk)
        assert buf.get_text() == "one\nAB"

    @pytest.mark.parametrize(("text", "recorded"), [
        ("⚠\ufe0f Warning: full", "⚠ Warning: full"),
        ("\ufeffname,value", "name,value"),
        ("zero\u200bwidth", "zerowidth"),
        ("e\u0301te\u0301 日本", "été 日本"),
    ])
    def test_text_after_a_character_without_a_width_is_kept(
        self, text: str, recorded: str,
    ) -> None:
        buf = ScreenBuffer(rows=3, cols=40)
        buf.feed(text.encode())
        assert buf.get_text() == recorded

    def test_line_of_a_shell_that_sets_a_keyboard_mode(self) -> None:
        buf = ScreenBuffer(rows=3, cols=20)
        buf.feed(b"\x1b[?2004h\x1b[=5uhost> \r\x1b[6Cecho hi")
        assert buf.get_cursor_line() == "host> echo hi"
        assert buf.shell_state is ShellState.READY

    def test_sequences_that_move_the_cursor_still_do(self) -> None:
        buf = ScreenBuffer(rows=3, cols=20)
        buf.feed(b"abc\x1b[2;3Hd\x1b[1;1H\x1b[K")
        assert buf.get_text() == "\n  d"
