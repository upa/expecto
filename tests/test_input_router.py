import pytest

from expecto.input_router import InputRouter, State


class TestPassthrough:
    def test_normal_bytes_forwarded(self) -> None:
        forwarded: list[bytes] = []
        router = InputRouter(
            write_to_pty=forwarded.append,
            on_query_submit=lambda q: None,
            on_query_cancel=lambda: None,
        )
        router.handle(b"hello")
        assert b"".join(forwarded) == b"hello"
        assert router.state == State.PASSTHROUGH

    def test_hotkey_enters_query_mode(self) -> None:
        router = InputRouter(
            write_to_pty=lambda d: None,
            on_query_submit=lambda q: None,
            on_query_cancel=lambda: None,
        )
        router.handle(bytes([0x1F]))
        assert router.state == State.QUERY

    def test_hotkey_not_forwarded(self) -> None:
        forwarded: list[bytes] = []
        router = InputRouter(
            write_to_pty=forwarded.append,
            on_query_submit=lambda q: None,
            on_query_cancel=lambda: None,
        )
        router.handle(b"ab" + bytes([0x1F]) + b"cd")
        # "ab" forwarded, hotkey consumed, "cd" goes to query buffer
        assert b"".join(forwarded) == b"ab"
        assert router.query_text == "cd"

    def test_custom_hotkey(self) -> None:
        router = InputRouter(
            write_to_pty=lambda d: None,
            on_query_submit=lambda q: None,
            on_query_cancel=lambda: None,
            hotkey=0x01,
        )
        router.handle(bytes([0x01]))
        assert router.state == State.QUERY


class TestQueryMode:
    def test_typing_accumulates_query(self) -> None:
        router = InputRouter(
            write_to_pty=lambda d: None,
            on_query_submit=lambda q: None,
            on_query_cancel=lambda: None,
        )
        router.handle(bytes([0x1F]))
        router.handle(b"ls -la")
        assert router.query_text == "ls -la"

    def test_backspace_deletes_char(self) -> None:
        router = InputRouter(
            write_to_pty=lambda d: None,
            on_query_submit=lambda q: None,
            on_query_cancel=lambda: None,
        )
        router.handle(bytes([0x1F]))
        router.handle(b"abc")
        router.handle(bytes([0x7F]))
        assert router.query_text == "ab"

    def test_backspace_on_empty_buffer(self) -> None:
        router = InputRouter(
            write_to_pty=lambda d: None,
            on_query_submit=lambda q: None,
            on_query_cancel=lambda: None,
        )
        router.handle(bytes([0x1F]))
        router.handle(bytes([0x7F]))
        assert router.query_text == ""
        assert router.state == State.QUERY

    def test_enter_submits(self) -> None:
        submitted: list[str] = []
        router = InputRouter(
            write_to_pty=lambda d: None,
            on_query_submit=submitted.append,
            on_query_cancel=lambda: None,
        )
        router.handle(bytes([0x1F]))
        router.handle(b"df -h")
        router.handle(bytes([0x0D]))
        assert submitted == ["df -h"]
        # Input routes to the executing handler until the execution task
        # finishes and set_passthrough() is called.
        assert router.state == State.EXECUTING

    def test_esc_cancels(self) -> None:
        cancelled: list[bool] = []
        router = InputRouter(
            write_to_pty=lambda d: None,
            on_query_submit=lambda q: None,
            on_query_cancel=lambda: cancelled.append(True),
        )
        router.handle(bytes([0x1F]))
        router.handle(b"partial")
        router.handle(bytes([0x1B]))
        assert cancelled == [True]
        assert router.state == State.PASSTHROUGH
        assert router.query_text == ""

    def test_ctrl_c_cancels(self) -> None:
        cancelled: list[bool] = []
        router = InputRouter(
            write_to_pty=lambda d: None,
            on_query_submit=lambda q: None,
            on_query_cancel=lambda: cancelled.append(True),
        )
        router.handle(bytes([0x1F]))
        router.handle(b"partial")
        router.handle(bytes([0x03]))
        assert cancelled == [True]
        assert router.state == State.PASSTHROUGH

    def test_control_chars_ignored_in_query(self) -> None:
        router = InputRouter(
            write_to_pty=lambda d: None,
            on_query_submit=lambda q: None,
            on_query_cancel=lambda: None,
        )
        router.handle(bytes([0x1F]))
        router.handle(b"a")
        router.handle(bytes([0x07]))  # Ctrl-G
        router.handle(b"b")
        assert router.query_text == "ab"

    def test_query_not_forwarded_to_pty(self) -> None:
        forwarded: list[bytes] = []
        router = InputRouter(
            write_to_pty=forwarded.append,
            on_query_submit=lambda q: None,
            on_query_cancel=lambda: None,
        )
        router.handle(bytes([0x1F]))
        router.handle(b"query text")
        router.handle(bytes([0x0D]))
        router.set_passthrough()
        assert forwarded == []


    def test_utf8_multibyte_japanese(self) -> None:
        router = InputRouter(
            write_to_pty=lambda d: None,
            on_query_submit=lambda q: None,
            on_query_cancel=lambda: None,
        )
        router.handle(bytes([0x1F]))
        router.handle("あいう".encode("utf-8"))
        assert router.query_text == "あいう"

    def test_utf8_split_across_reads(self) -> None:
        router = InputRouter(
            write_to_pty=lambda d: None,
            on_query_submit=lambda q: None,
            on_query_cancel=lambda: None,
        )
        router.handle(bytes([0x1F]))
        # "あ" is E3 81 82 in UTF-8, split across two reads
        router.handle(bytes([0xE3, 0x81]))
        assert router.query_text == ""
        router.handle(bytes([0x82]))
        assert router.query_text == "あ"

    def test_utf8_mixed_with_ascii(self) -> None:
        submitted: list[str] = []
        router = InputRouter(
            write_to_pty=lambda d: None,
            on_query_submit=submitted.append,
            on_query_cancel=lambda: None,
        )
        router.handle(bytes([0x1F]))
        router.handle(b"ls ")
        router.handle("日本語".encode("utf-8"))
        router.handle(bytes([0x0D]))
        assert submitted == ["ls 日本語"]

    def test_utf8_backspace_deletes_whole_char(self) -> None:
        router = InputRouter(
            write_to_pty=lambda d: None,
            on_query_submit=lambda q: None,
            on_query_cancel=lambda: None,
        )
        router.handle(bytes([0x1F]))
        router.handle("あい".encode("utf-8"))
        router.handle(bytes([0x7F]))
        assert router.query_text == "あ"


class TestRoundTrip:
    def test_passthrough_query_execute_passthrough(self) -> None:
        forwarded: list[bytes] = []
        submitted: list[str] = []
        router = InputRouter(
            write_to_pty=forwarded.append,
            on_query_submit=submitted.append,
            on_query_cancel=lambda: None,
        )
        router.handle(b"before")
        router.handle(bytes([0x1F]))
        router.handle(b"query")
        router.handle(bytes([0x0D]))
        # While executing: keys go to the executing handler, not the pty.
        router.handle(b"during")
        router.set_passthrough()  # the execution task finished
        router.handle(b"after")

        assert b"".join(forwarded) == b"beforeafter"
        assert submitted == ["query"]
        assert router.state == State.PASSTHROUGH


class TestTerminalResponseForwarding:
    """Terminal replies to child-issued queries (fish 4.x requests CPR /
    DA / OSC 11 at every prompt) must reach the pty even while stdin is
    withheld in QUERY / EXECUTING."""

    def _executing_router(
        self,
        forwarded: list[bytes],
        received: list[bytes],
    ) -> InputRouter:
        router = InputRouter(
            write_to_pty=forwarded.append,
            on_query_submit=lambda q: None,
            on_query_cancel=lambda: None,
        )
        router.set_executing_input_handler(received.append)
        router.handle(bytes([0x1F]))
        router.handle(bytes([0x0D]))
        assert router.state == State.EXECUTING
        return router

    def test_response_forwarded_while_executing(self) -> None:
        forwarded: list[bytes] = []
        received: list[bytes] = []
        router = self._executing_router(forwarded, received)
        router.handle(b"\x1b[24;80R")
        assert forwarded == [b"\x1b[24;80R"]
        assert received == []

    def test_osc_reply_forwarded_while_executing(self) -> None:
        forwarded: list[bytes] = []
        received: list[bytes] = []
        router = self._executing_router(forwarded, received)
        router.handle(b"\x1b]11;rgb:1414/1414/1414\x1b\\")
        assert forwarded == [b"\x1b]11;rgb:1414/1414/1414\x1b\\"]
        assert received == []  # the ESC inside never reaches the handler

    def test_ordinary_keys_still_reach_handler(self) -> None:
        forwarded: list[bytes] = []
        received: list[bytes] = []
        router = self._executing_router(forwarded, received)
        router.handle(b"\x1b[?0u" + b"y")
        assert forwarded == [b"\x1b[?0u"]
        assert received == [b"y"]

    def test_arrow_key_replayed_to_handler(self) -> None:
        forwarded: list[bytes] = []
        received: list[bytes] = []
        router = self._executing_router(forwarded, received)
        router.handle(b"\x1b[A")
        assert forwarded == []
        assert received == [b"\x1b[A"]

    def test_ctrl_c_inside_partial_sequence_replayed(self) -> None:
        forwarded: list[bytes] = []
        received: list[bytes] = []
        router = self._executing_router(forwarded, received)
        router.handle(b"\x1b[1;\x03")
        assert received == [b"\x1b[1;\x03"]

    def test_response_forwarded_during_query(self) -> None:
        forwarded: list[bytes] = []
        router = InputRouter(
            write_to_pty=forwarded.append,
            on_query_submit=lambda q: None,
            on_query_cancel=lambda: None,
        )
        router.handle(bytes([0x1F]))
        router.handle(b"\x1b[?62;22c")
        assert forwarded == [b"\x1b[?62;22c"]
        assert router.state == State.QUERY
        assert router.query_text == ""  # not mixed into the query
        router.handle(b"abc")
        assert router.query_text == "abc"

    def test_lone_esc_still_cancels_query(self) -> None:
        cancelled: list[bool] = []
        router = InputRouter(
            write_to_pty=lambda d: None,
            on_query_submit=lambda q: None,
            on_query_cancel=lambda: cancelled.append(True),
        )
        router.handle(bytes([0x1F]))
        router.handle(b"partial")
        router.handle(bytes([0x1B]))  # its own read chunk, like a real key
        assert cancelled == [True]
        assert router.state == State.PASSTHROUGH

    def test_split_response_across_chunks_forwarded(self) -> None:
        forwarded: list[bytes] = []
        received: list[bytes] = []
        router = self._executing_router(forwarded, received)
        router.handle(b"\x1b]11;rgb:14")
        assert forwarded == []
        router.handle(b"14/1414\x1b\\")
        assert forwarded == [b"\x1b]11;rgb:1414/1414\x1b\\"]
        assert received == []

    def test_pending_flushed_on_set_passthrough(self) -> None:
        forwarded: list[bytes] = []
        received: list[bytes] = []
        router = self._executing_router(forwarded, received)
        router.handle(b"\x1b]11;rg")  # split reply, still pending
        router.set_passthrough()
        assert forwarded == [b"\x1b]11;rg"]


class TestExecuting:
    def test_bytes_forwarded_to_executing_handler(self) -> None:
        received: list[bytes] = []
        router = InputRouter(
            write_to_pty=lambda d: None,
            on_query_submit=lambda q: None,
            on_query_cancel=lambda: None,
        )
        router.set_executing_input_handler(received.append)
        router.handle(bytes([0x1F]))
        router.handle(bytes([0x0D]))
        assert router.state == State.EXECUTING
        router.handle(b"y\x03")
        assert received == [b"y\x03"]

    def test_bytes_discarded_without_handler(self) -> None:
        router = InputRouter(
            write_to_pty=lambda d: None,
            on_query_submit=lambda q: None,
            on_query_cancel=lambda: None,
        )
        router.handle(bytes([0x1F]))
        router.handle(bytes([0x0D]))
        router.handle(b"ignored")
        assert router.state == State.EXECUTING


class TestModifiedKeyEncodings:
    """A program that turns on modifyOtherKeys (vim) or the kitty
    keyboard protocol makes the terminal report Ctrl-/ as an escape
    sequence instead of 0x1F, which is why the hotkey used to be
    invisible while vim was running."""

    def _router(
        self, forwarded: list[bytes], hotkey: int = 0x1F,
    ) -> InputRouter:
        return InputRouter(
            write_to_pty=forwarded.append,
            on_query_submit=lambda q: None,
            on_query_cancel=lambda: None,
            hotkey=hotkey,
        )

    def test_xterm_form_enters_query_mode(self) -> None:
        # CSI 27 ; 5 ; 47 ~ — modifyOtherKeys, Ctrl (5) + "/" (47).
        forwarded: list[bytes] = []
        router = self._router(forwarded)
        router.handle(b"\x1b[27;5;47~")
        assert router.state == State.QUERY
        assert forwarded == []

    def test_csi_u_form_enters_query_mode(self) -> None:
        forwarded: list[bytes] = []
        router = self._router(forwarded)
        router.handle(b"\x1b[47;5u")
        assert router.state == State.QUERY
        assert forwarded == []

    def test_underscore_spelling_of_the_same_control_byte(self) -> None:
        # Ctrl-_ and Ctrl-/ both produce 0x1F; the terminal names whichever
        # key was pressed.
        forwarded: list[bytes] = []
        router = self._router(forwarded)
        router.handle(b"\x1b[95;5u")
        assert router.state == State.QUERY

    def test_kitty_event_subparameter_is_tolerated(self) -> None:
        forwarded: list[bytes] = []
        router = self._router(forwarded)
        router.handle(b"\x1b[47;5:1u")
        assert router.state == State.QUERY

    def test_shift_is_allowed_alt_is_not(self) -> None:
        # 6 = Ctrl+Shift (layouts differ on whether "/" needs Shift);
        # 7 = Ctrl+Alt, a different key the legacy encoding never made.
        forwarded: list[bytes] = []
        router = self._router(forwarded)
        router.handle(b"\x1b[47;6u")
        assert router.state == State.QUERY

        forwarded.clear()
        router = self._router(forwarded)
        router.handle(b"\x1b[47;7u")
        assert router.state == State.PASSTHROUGH
        assert b"".join(forwarded) == b"\x1b[47;7u"

    def test_custom_letter_hotkey(self) -> None:
        forwarded: list[bytes] = []
        router = self._router(forwarded, hotkey=0x14)  # Ctrl-T
        router.handle(b"\x1b[116;5u")
        assert router.state == State.QUERY

    def test_text_around_the_sequence_is_preserved(self) -> None:
        forwarded: list[bytes] = []
        router = self._router(forwarded)
        router.handle(b"ab\x1b[27;5;47~cd")
        assert b"".join(forwarded) == b"ab"
        assert router.query_text == "cd"

    def test_other_encoded_keys_reach_the_child_untouched(self) -> None:
        # Ctrl-C encoded the same way: the child asked the terminal for
        # this form, so passthrough must not hand it the legacy byte.
        forwarded: list[bytes] = []
        router = self._router(forwarded)
        router.handle(b"\x1b[27;5;99~")
        assert router.state == State.PASSTHROUGH
        assert b"".join(forwarded) == b"\x1b[27;5;99~"

    def test_ordinary_sequences_are_byte_identical(self) -> None:
        forwarded: list[bytes] = []
        router = self._router(forwarded)
        # Arrow, CPR request, Delete, and a bare Esc.
        data = b"\x1b[A\x1b[6n\x1b[3~\x1b"
        router.handle(data)
        assert b"".join(forwarded) == data

    def test_encoded_ctrl_c_interrupts_an_execution(self) -> None:
        received: list[bytes] = []
        router = self._router([])
        router.set_executing_input_handler(received.append)
        router.handle(bytes([0x1F]))
        router.handle(bytes([0x0D]))
        assert router.state == State.EXECUTING
        router.handle(b"\x1b[27;5;99~")
        assert received == [b"\x03"]

    def test_encoded_ctrl_c_cancels_query_mode(self) -> None:
        cancelled: list[bool] = []
        router = InputRouter(
            write_to_pty=lambda d: None,
            on_query_submit=lambda q: None,
            on_query_cancel=lambda: cancelled.append(True),
        )
        router.handle(bytes([0x1F]))
        router.handle(b"abc")
        router.handle(b"\x1b[99;5u")  # Ctrl-C: "c" (99) with Ctrl (5)
        assert router.state == State.PASSTHROUGH
        assert cancelled == [True]

    # Esc as the kitty protocol encodes it (fish 4.x turns that on):
    # plain, with an explicit "no modifier", and with Num Lock (129) on.
    @pytest.mark.parametrize("esc", [b"\x1b[27u", b"\x1b[27;1u", b"\x1b[27;129u"])
    def test_encoded_esc_cancels_query_mode(self, esc: bytes) -> None:
        forwarded: list[bytes] = []
        router = self._router(forwarded)
        router.handle(bytes([0x1F]))
        router.handle(b"abc")
        router.handle(esc)
        assert router.state == State.PASSTHROUGH
        assert forwarded == []

    def test_encoded_esc_reaches_the_child_in_passthrough(self) -> None:
        forwarded: list[bytes] = []
        router = self._router(forwarded)
        router.handle(b"\x1b[27u")
        assert b"".join(forwarded) == b"\x1b[27u"

    def test_hotkey_is_recognized_with_num_lock_on(self) -> None:
        router = self._router([])
        router.handle(b"\x1b[47;133u")
        assert router.state == State.QUERY


class TestQueryLineEditing:
    """Cursor keys move within the query instead of cancelling it (their
    leading ESC used to be read as the Esc key, and the rest leaked to
    the child as "[D")."""

    def _query_router(
        self,
        forwarded: list[bytes] | None = None,
        cancelled: list[bool] | None = None,
        hotkey: int = 0x1F,
    ) -> InputRouter:
        sink = forwarded if forwarded is not None else []
        cancels = cancelled if cancelled is not None else []
        router = InputRouter(
            write_to_pty=sink.append,
            on_query_submit=lambda q: None,
            on_query_cancel=lambda: cancels.append(True),
            hotkey=hotkey,
        )
        router.handle(bytes([hotkey]))
        return router

    def test_left_arrow_moves_cursor_without_cancelling(self) -> None:
        forwarded: list[bytes] = []
        cancelled: list[bool] = []
        router = self._query_router(forwarded, cancelled)
        router.handle(b"abc")
        router.handle(b"\x1b[D")
        assert router.state == State.QUERY
        assert router.query_text == "abc"
        assert router.query_cursor == 2
        assert forwarded == []
        assert cancelled == []

    def test_typing_inserts_at_cursor(self) -> None:
        router = self._query_router()
        router.handle(b"ac")
        router.handle(b"\x1b[D")
        router.handle(b"b")
        assert router.query_text == "abc"
        assert router.query_cursor == 2

    def test_utf8_inserts_at_cursor(self) -> None:
        router = self._query_router()
        router.handle("あう".encode())
        router.handle(b"\x1b[D")
        router.handle("い".encode())
        assert router.query_text == "あいう"
        assert router.query_cursor == 2

    def test_backspace_deletes_before_cursor(self) -> None:
        router = self._query_router()
        router.handle(b"abc")
        router.handle(b"\x1b[D")
        router.handle(bytes([0x7F]))
        assert router.query_text == "ac"
        assert router.query_cursor == 1

    def test_backspace_at_start_does_nothing(self) -> None:
        router = self._query_router()
        router.handle(b"abc")
        router.handle(b"\x1b[H")
        router.handle(bytes([0x7F]))
        assert router.query_text == "abc"
        assert router.query_cursor == 0

    def test_delete_removes_char_at_cursor(self) -> None:
        router = self._query_router()
        router.handle(b"abc")
        router.handle(b"\x1b[H")
        router.handle(b"\x1b[3~")
        assert router.query_text == "bc"
        assert router.query_cursor == 0

    def test_delete_at_end_does_nothing(self) -> None:
        router = self._query_router()
        router.handle(b"abc")
        router.handle(b"\x1b[3~")
        assert router.query_text == "abc"

    def test_cursor_stays_within_the_text(self) -> None:
        router = self._query_router()
        router.handle(b"ab")
        router.handle(b"\x1b[C")
        assert router.query_cursor == 2
        for _ in range(3):
            router.handle(b"\x1b[D")
        assert router.query_cursor == 0

    def test_home_and_end_spellings(self) -> None:
        router = self._query_router()
        router.handle(b"abc")
        for home, end in (
            (b"\x1b[H", b"\x1b[F"),
            (b"\x1bOH", b"\x1bOF"),
            (b"\x1b[1~", b"\x1b[4~"),
            (b"\x1b[7~", b"\x1b[8~"),
        ):
            router.handle(home)
            assert router.query_cursor == 0, home
            router.handle(end)
            assert router.query_cursor == 3, end

    def test_application_mode_arrows(self) -> None:
        """zsh's line editor and vim switch the terminal to application
        cursor keys, which arrive as SS3 (ESC O D) instead of CSI."""
        router = self._query_router()
        router.handle(b"abc")
        router.handle(b"\x1bOD")
        assert router.query_cursor == 2
        router.handle(b"\x1bOC")
        assert router.query_cursor == 3
        assert router.state == State.QUERY

    def test_modified_arrow_moves_like_plain_one(self) -> None:
        router = self._query_router()
        router.handle(b"abc")
        router.handle(b"\x1b[1;5D")  # Ctrl-Left
        assert router.query_cursor == 2

    def test_emacs_keys(self) -> None:
        router = self._query_router()
        router.handle(b"abc")
        router.handle(bytes([0x01]))  # Ctrl-A
        assert router.query_cursor == 0
        router.handle(bytes([0x06]))  # Ctrl-F
        assert router.query_cursor == 1
        router.handle(bytes([0x05]))  # Ctrl-E
        assert router.query_cursor == 3
        router.handle(bytes([0x02]))  # Ctrl-B
        assert router.query_cursor == 2
        assert router.query_text == "abc"

    def test_encoded_emacs_key_edits_the_query(self) -> None:
        """Under vim's modifyOtherKeys, Ctrl-A arrives encoded."""
        router = self._query_router()
        router.handle(b"abc")
        router.handle(b"\x1b[27;5;97~")
        assert router.query_cursor == 0
        assert router.query_text == "abc"

    def test_encoded_ctrl_a_still_reaches_the_child_in_passthrough(self) -> None:
        forwarded: list[bytes] = []
        router = InputRouter(
            write_to_pty=forwarded.append,
            on_query_submit=lambda q: None,
            on_query_cancel=lambda: None,
        )
        router.handle(b"\x1b[27;5;97~")
        assert b"".join(forwarded) == b"\x1b[27;5;97~"

    def test_hotkey_takes_precedence_over_emacs_key(self) -> None:
        router = self._query_router(hotkey=0x01)  # hotkey Ctrl-A
        router.handle(b"abc")
        router.handle(bytes([0x01]))
        assert router.query_cursor == 3

    def test_up_down_and_function_keys_are_dropped(self) -> None:
        forwarded: list[bytes] = []
        cancelled: list[bool] = []
        router = self._query_router(forwarded, cancelled)
        router.handle(b"abc")
        for key in (b"\x1b[A", b"\x1b[B", b"\x1bOP", b"\x1b[15~", b"\x1b[5~"):
            router.handle(key)
        assert router.state == State.QUERY
        assert router.query_text == "abc"
        assert router.query_cursor == 3
        assert forwarded == []
        assert cancelled == []

    def test_lone_esc_still_cancels(self) -> None:
        cancelled: list[bool] = []
        router = self._query_router(cancelled=cancelled)
        router.handle(b"abc")
        router.handle(b"\x1b")
        assert cancelled == [True]
        assert router.state == State.PASSTHROUGH

    def test_cursor_reset_on_next_query(self) -> None:
        router = self._query_router()
        router.handle(b"abc")
        router.handle(b"\x1b[D")
        router.handle(b"\x1b")  # cancel
        router.handle(bytes([0x1F]))
        assert router.query_cursor == 0
        router.handle(b"x")
        assert router.query_text == "x"

    def test_submit_sends_whole_text_regardless_of_cursor(self) -> None:
        submitted: list[str] = []
        router = InputRouter(
            write_to_pty=lambda d: None,
            on_query_submit=submitted.append,
            on_query_cancel=lambda: None,
        )
        router.handle(bytes([0x1F]))
        router.handle(b"df -h")
        router.handle(b"\x1b[H")
        router.handle(bytes([0x0D]))
        assert submitted == ["df -h"]

    def test_arrow_while_executing_still_reaches_handler(self) -> None:
        received: list[bytes] = []
        router = self._query_router()
        router.set_executing_input_handler(received.append)
        router.handle(bytes([0x0D]))
        router.handle(b"\x1b[D")
        assert received == [b"\x1b[D"]
