# mypy: disable-error-code="name-defined,attr-defined,no-redef"
# ruff: noqa: E402, F403, F405, I001
from . import test_asl_bridge_projection_shared as _shared

globals().update(
    {name: value for name, value in vars(_shared).items() if not name.startswith("__")}
)
from .test_asl_bridge_projection_shared import *
from .support_base import load_section_tests
from .asl_bridge_projection_section_hello import *

# A star import skips private names; the helpers shared across sections
# are named explicitly.
from .asl_bridge_projection_section_hello import _Corpus, _request
from .asl_bridge_projection_section_runs import *


class _PrimedProjectionWorker(bridge_workers.ProjectionWorker):
    """A worker whose first walk has landed before the loop reads a frame.

    A cold `runs.snapshot` is refused retryably by design, and a client answers
    that by asking again. These tests are about framing and dispatch over a real
    pipe, and a one-shot stream cannot re-ask; walking the corpus once on the
    loop thread before the loop starts is what makes them assert a projection
    instead of a race with the worker.
    """

    def start(self) -> None:
        self.cycle()
        super().start()


class BridgeServeStdioTests(unittest.TestCase):
    def _serve(self, request_frames: bytes, corpus: _Corpus) -> list[dict[str, Any]]:
        read_fd, write_fd = os.pipe()
        os.write(write_fd, request_frames)
        os.close(write_fd)
        writer = io.StringIO()
        with (
            mock.patch.object(
                bridge_server, "ProjectionWorker", _PrimedProjectionWorker
            ),
            os.fdopen(read_fd, "rb") as reader,
        ):
            code = bridge_server.serve_stdio(
                reader=reader,
                writer=writer,
                diagnostics=io.StringIO(),
                state_dir=corpus.state_root,
                plan_roots=(corpus.plans_root,),
                include_default_dirs=False,
                poll_interval=3600.0,
            )
        self.assertEqual(0, code)
        return [
            json.loads(line) for line in writer.getvalue().splitlines() if line.strip()
        ]

    def test_server_speaks_hello_before_reading_and_exits_cleanly_at_eof(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            frames = self._serve(b"", _Corpus(Path(tmp)))

            self.assertEqual(1, len(frames))
            self.assertEqual("hello", frames[0]["type"])

    def test_server_answers_a_snapshot_request_over_the_pipe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            corpus = _Corpus(Path(tmp))
            plan_dir = corpus.paused_plan()

            frames = self._serve(_request("req-1", "runs.snapshot") + b"\n", corpus)

            self.assertEqual("hello", frames[0]["type"])
            response = frames[1]
            self.assertEqual("response", response["type"])
            self.assertEqual("req-1", response["id"])
            self.assertEqual(
                [str(plan_dir)],
                [row["plan_dir"] for row in response["result"]["rows"]],
            )

    def test_server_survives_malformed_and_unknown_frames_in_one_stream(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            corpus = _Corpus(Path(tmp))
            corpus.paused_plan()

            frames = self._serve(
                b"{not json\n"
                + _request("req-1", "runs.nope")
                + b"\n"
                + _request("req-2", "runs.snapshot")
                + b"\n",
                corpus,
            )

            self.assertEqual(
                ["malformed-json", "unknown-method"],
                [frame["error"]["code"] for frame in frames[1:3]],
            )
            self.assertTrue(frames[3]["ok"])

    def test_broken_stdout_stops_the_loop_without_raising(self) -> None:
        class BrokenWriter(io.StringIO):
            def write(self, _text: str) -> int:
                raise BrokenPipeError

        with tempfile.TemporaryDirectory() as tmp:
            state_root = Path(tmp) / "state"
            state_root.mkdir()
            read_fd, write_fd = os.pipe()
            os.close(write_fd)

            with os.fdopen(read_fd, "rb") as reader:
                code = bridge_server.serve_stdio(
                    reader=reader,
                    writer=BrokenWriter(),
                    diagnostics=io.StringIO(),
                    state_dir=state_root,
                )

            self.assertEqual(0, code)


class BridgeCliTests(unittest.TestCase):
    def test_bridge_serve_parses_the_documented_invocation(self) -> None:
        args = cli.build_parser().parse_args(
            ["bridge", "serve", "--stdio", "--protocol", "1"]
        )

        self.assertEqual("bridge", args.command)
        self.assertEqual("serve", args.bridge_command)
        self.assertTrue(args.stdio)
        self.assertEqual(1, args.protocol)
        self.assertEqual("bridge_server:bridge_serve_from_args", args.handler_ref)

    def test_bridge_serve_accepts_state_dir_and_repeated_plan_roots(self) -> None:
        args = cli.build_parser().parse_args(
            [
                "bridge",
                "serve",
                "--stdio",
                "--state-dir",
                "/tmp/state",
                "--plan-root",
                "/tmp/a",
                "--plan-root",
                "/tmp/b",
            ]
        )

        self.assertEqual("/tmp/state", args.state_dir)
        self.assertEqual(["/tmp/a", "/tmp/b"], args.plan_root)

    def test_the_retired_protocol_cannot_be_selected(self) -> None:
        """Protocol 1 fails before a byte of protocol is written."""
        args = cli.build_parser().parse_args(
            ["bridge", "serve", "--stdio", "--protocol", "1"]
        )

        self.assertEqual(2, bridge_server.bridge_serve_from_args(args))


if __name__ == "__main__":
    unittest.main()


def load_tests(
    loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: str | None
) -> unittest.TestSuite:
    """Load only test cases defined in this focused section."""
    return load_section_tests(loader, __name__)
