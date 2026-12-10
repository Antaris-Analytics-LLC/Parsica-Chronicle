"""Ctrl+C ends any command with one plain line, `chronicle: stopped by Ctrl+C`, in place of Python's traceback, and the
program then ends as Python ends any program stopped so: by the signal itself on macOS and Linux, with Windows' own
status for it there, so that a script that ran it stops too. A hook keeps its own promise instead: the same line, and
status 1, which no client stops a session for, by either way in (python -m parsica_chronicle hook, and chronicle hook).
chronicle serve was never one of them: uvicorn.run takes a Ctrl+C itself, shuts the service down in order, and the
command ends with 0, as before.

A caller that hands main its own words, a test among them, gets a Ctrl+C as Python raised it, as before. Python's test
runner stops the whole run on a Ctrl+C a test lets out, so each test here turns one into a failure of its own."""

from __future__ import annotations

import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from parsica_chronicle import bridge, quick
from parsica_chronicle.__main__ import main

from helpers import TOKEN, bare_env

LINE = "chronicle: stopped by Ctrl+C\n"
DOCS = Path(__file__).resolve().parent.parent / "docs"


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Base(unittest.TestCase):
    def setUp(self):
        self.store = Path(tempfile.mkdtemp(prefix="chronicle-ctrl-c-"))
        self.addCleanup(shutil.rmtree, self.store, ignore_errors=True)

    def ended(self, call) -> tuple[int, str]:
        """What *call* returned, and what it said on stderr; a Ctrl+C it let out fails the test."""
        said = io.StringIO()
        try:
            with redirect_stderr(said):
                code = call()
        except KeyboardInterrupt:
            self.fail(f"the Ctrl+C came out as Python raised it; said before it: {said.getvalue()!r}")
        return code, said.getvalue()


class HookTests(Base):
    """A hook stopped by Ctrl+C says so and ends with status 1, wherever the Ctrl+C comes."""

    @staticmethod
    def given(body: bytes, *, ctrl_c: bool = False):
        read = mock.Mock(side_effect=KeyboardInterrupt) if ctrl_c else mock.Mock(return_value=body)
        return mock.patch("sys.stdin", mock.Mock(buffer=mock.Mock(read=read)))

    def test_the_quick_way_in(self):
        """python -m parsica_chronicle hook (quick.main): reading the event, keeping and sending a Codex one, and
        handing any other on to the bridge."""
        start = json.dumps({"hook_event_name": "SessionStart", "session_id": "s-1", "source": "startup"}).encode()
        stop = json.dumps({"hook_event_name": "Interrupt", "session_id": "s-1"}).encode()
        cases = {
            "reading the event": (["start"], self.given(b"", ctrl_c=True), mock.patch.object(quick, "handle")),
            "a Codex event kept and sent": (["turn", "--surface", "codex"], self.given(stop),
                                            mock.patch.object(quick, "handle", side_effect=KeyboardInterrupt)),
            "handed on to the bridge": (["start"], self.given(start),
                                        mock.patch.object(bridge, "hook", side_effect=KeyboardInterrupt)),
        }
        for case, (words, stdin, where) in cases.items():
            with self.subTest(case=case), stdin, where:
                code, said = self.ended(lambda: quick.main([*words, "--store", str(self.store)]))
                self.assertEqual(code, 1, said)
                self.assertEqual(said, LINE)

    def test_chronicle_hook(self):
        """chronicle hook, as the program's command line reads it (__main__.main)."""
        with mock.patch.object(bridge, "hook", side_effect=KeyboardInterrupt):
            code, said = self.ended(lambda: main(["hook", "start", "--store", str(self.store)]))
        self.assertEqual(code, 1, said)
        self.assertEqual(said, LINE)


class CommandTests(Base):
    """Every other command."""

    def test_a_caller_that_gives_main_its_own_words_gets_the_ctrl_c_as_python_raised_it(self):
        before = sys.excepthook
        with mock.patch("parsica_chronicle.__main__.cmd_rebuild", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                main(["rebuild", "--store", str(self.store)])
        self.assertIs(sys.excepthook, before)       # nothing of the program's own run is set for a caller

    def test_the_programs_own_run_says_a_ctrl_c_in_one_line_and_leaves_the_rest_to_python(self):
        """main with no words of its own reads the program's command line, as the chronicle command and python -m
        parsica_chronicle run it. A Ctrl+C that ends a command leaves main as Python raised it, for Python to end
        the program with; what Python says of it at the end is the one line. Anything else is said as it was."""
        self.addCleanup(setattr, sys, "excepthook", sys.excepthook)
        before = mock.Mock()
        sys.excepthook = before
        with mock.patch.object(sys, "argv", ["chronicle", "rebuild", "--store", str(self.store)]), \
                mock.patch("parsica_chronicle.__main__.cmd_rebuild", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                main()
        said = io.StringIO()
        with redirect_stderr(said):
            sys.excepthook(KeyboardInterrupt, KeyboardInterrupt(), None)
        self.assertEqual(said.getvalue(), LINE)
        before.assert_not_called()
        other = ValueError("something else")
        with redirect_stderr(said):
            sys.excepthook(ValueError, other, None)
        before.assert_called_once_with(ValueError, other, None)
        self.assertEqual(said.getvalue(), LINE)         # nothing more of its own

    def test_the_docs_say_so(self):
        local_md = " ".join((DOCS / "local-details.md").read_text(encoding="utf-8").split())
        self.assertIn("**Ctrl+C.** A command stopped with Ctrl+C says so in one line, `chronicle: stopped by "
                      "Ctrl+C`, in place of Python's own lines, and ends as Python ends any program stopped so: by "
                      "the signal on macOS and Linux, and with Windows' own status for it there, so that a script "
                      "that ran it stops too. A hook stopped so says the same and ends with status 1. The service run "
                      "by hand, `chronicle serve`, shuts down in order instead and ends with status 0.", local_md)
        connect_md = " ".join((DOCS / "connect-details.md").read_text(encoding="utf-8").split())
        self.assertIn("A hook command that is itself written wrong says so and ends with status 1, and so does one "
                      "stopped by Ctrl+C.", connect_md)
        # The testers' guide lists what went wrong in the first runs, and says where the code was changed since.
        testers_md = " ".join((DOCS / "testers-details.md").read_text(encoding="utf-8").split())
        self.assertIn("- **Ctrl+C at one of its questions** printed a long Python error. Nothing is harmed by it. Run "
                      "the line again. It now says so in one line instead, `chronicle: stopped by Ctrl+C`.", testers_md)


class ProgramTests(unittest.TestCase):
    """The program itself, in a child process for each case, stopped by Ctrl+C as one from outside arrives: the
    child raises SIGINT on itself (os.kill sends no SIGINT to a child on Windows). Python's own way of ending a
    program stopped so is the measure, taken from a child that raises it with nothing of Chronicle's loaded. The
    four run at once."""

    CHILD = """if True:
        import asyncio, signal, sys, types
        case, store, port = sys.argv[1:4]
        if case == "Python's own":
            signal.raise_signal(signal.SIGINT)
        from parsica_chronicle import __main__ as program, bridge

        def ctrl_c(*args, **kwargs):
            signal.raise_signal(signal.SIGINT)

        async def stand_in(scope, receive, send):        # Chronicle's app's place, with its lifespan alone
            while True:
                message = await receive()
                if message["type"] == "lifespan.startup":
                    asyncio.get_running_loop().call_later(0.2, ctrl_c)
                    await send({"type": "lifespan.startup.complete"})
                elif message["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return

        if case == "chronicle serve":
            asgi = types.ModuleType("parsica_chronicle.asgi")
            asgi.app = stand_in
            sys.modules["parsica_chronicle.asgi"] = asgi
            sys.argv = ["chronicle", "serve", "--host", "127.0.0.1", "--port", port, "--store", store]
        elif case == "a command at work":
            program.cmd_rebuild = ctrl_c
            sys.argv = ["chronicle", "rebuild", "--store", store]
        else:
            bridge.hook = ctrl_c
            sys.argv = ["chronicle", "hook", "start", "--store", store]
        sys.exit(program.main())
    """
    CASES = ("Python's own", "chronicle serve", "a command at work", "chronicle hook")

    @classmethod
    def setUpClass(cls):
        cls.folder = Path(tempfile.mkdtemp(prefix="chronicle-ctrl-c-"))
        children = {}
        for number, case in enumerate(cls.CASES):
            env = bare_env(PATH=os.environ.get("PATH", ""), PYTHONPATH=os.environ.get("PYTHONPATH", ""),
                           CHRONICLE_TOKENS=TOKEN)
            children[case] = subprocess.Popen(
                [sys.executable, "-c", cls.CHILD, case, str(cls.folder / str(number)), str(free_port())], env=env,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8",
                errors="replace")
        cls.ended = {}
        for case, child in children.items():
            try:
                out, err = child.communicate(timeout=120)
            except subprocess.TimeoutExpired:
                child.kill()
                out, err = child.communicate()
                err += "\n(still running after 120 seconds, so ended by the test)"
            cls.ended[case] = (child.returncode, out, err)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.folder, ignore_errors=True)

    def test_pythons_own_end_is_a_traceback(self):
        code, _out, err = self.ended["Python's own"]
        self.assertNotIn(code, (0, 1, 2), err)
        self.assertIn("Traceback", err)
        self.assertIn("KeyboardInterrupt", err)

    def test_a_command_stopped_by_ctrl_c_says_so_in_one_line_and_ends_as_python_ends_it(self):
        python_ends = self.ended["Python's own"][0]
        code, out, err = self.ended["a command at work"]
        self.assertEqual(err, LINE)
        self.assertEqual(out, "")
        self.assertEqual(code, python_ends, err)

    def test_the_service_run_by_hand_shuts_down_in_order_and_ends_with_0_as_before(self):
        """chronicle serve: uvicorn.run takes the Ctrl+C itself and shuts the service down in order, so nothing
        reaches the program's end to be said, and it ends with 0, as chronicle cloud run does."""
        code, _out, err = self.ended["chronicle serve"]
        self.assertIn("Application shutdown complete.", err)     # its own shutdown ran, in order
        self.assertNotIn("Traceback", err)
        self.assertNotIn(LINE, err)
        self.assertEqual(code, 0, err)

    def test_a_hook_stopped_by_ctrl_c_says_so_and_ends_with_status_1(self):
        code, _out, err = self.ended["chronicle hook"]
        self.assertEqual(err, LINE)
        self.assertEqual(code, 1, err)


if __name__ == "__main__":
    unittest.main()
