"""Conservative static checks of verification command arguments."""

from __future__ import annotations

import re
import shlex
from collections.abc import Sequence
from pathlib import PurePath

PYTHON_BASENAME_PATTERN = re.compile(r"python(\d+(\.\d+)?)?\Z")


def python_inline_command_error(argv: Sequence[str]) -> str | None:
    """Find a missing or accidentally duplicated Python ``-c`` operand."""
    if not argv or not PYTHON_BASENAME_PATTERN.fullmatch(PurePath(argv[0]).name):
        return None
    args = iter(argv[1:])
    for arg in args:
        if arg in {"-W", "-X", "--check-hash-based-pycs"}:
            next(args, None)
        elif arg.startswith(("-W", "-X")) or re.fullmatch(r"-[bBdEiIOPqRsSuvx]+", arg):
            continue
        elif re.fullmatch(r"-[bBdEiIOPqRsSuvx]*c", arg):
            source = next(args, None)
            if source is None or source == "-c":
                return (
                    "Python -c must be followed by one argument containing the program"
                )
            return None
        else:
            # A script, module, '--', attached program or unknown option ends
            # the scan. Arguments to the program can themselves include -c.
            return None
    return None


def durable_suite_command(argv: Sequence[str]) -> bool:
    """Recognize conventional suite entry points; arbitrary commands stay opt-in."""
    if not argv:
        return False
    executable = PurePath(argv[0]).name
    if (
        executable == "corepack"
        and len(argv) > 1
        and argv[1] in {"yarn", "pnpm", "npm"}
    ):
        return durable_suite_command(argv[1:])
    if executable in {"gradle", "gradlew"}:
        return any(
            task.rsplit(":", 1)[-1] in {"test", "build", "check"} for task in argv[1:]
        )
    if executable in ("pytest", "mypy", "pyright", "eslint", "tsc", "shellcheck"):
        return True
    if executable in ("python", "python3"):
        return (
            len(argv) > 2
            and argv[1] == "-m"
            and argv[2]
            in (
                "pytest",
                "unittest",
                "mypy",
                "ruff",
            )
        )
    if executable == "ruff":
        return len(argv) > 1 and argv[1] in ("check", "format")
    if executable in ("go", "cargo", "swift"):
        return len(argv) > 1 and argv[1] in ("test", "check", "build", "clippy")
    if executable in ("just", "make", "npm", "pnpm", "yarn", "bun", "operator"):
        if executable in {"npm", "pnpm", "yarn", "bun"} and any(
            arg == "verify" or arg.endswith(":test") for arg in argv[1:]
        ):
            return True
        return any(
            re.fullmatch(r"(?:test|lint|check|build|ci)(?:[-_:].+|[A-Z].*)?", arg)
            for arg in argv[1:]
        )
    return False


def clean_tree_gate(argv: Sequence[str]) -> bool:
    """Recognize assertions about an empty Git worktree, without running code."""
    if not argv:
        return False
    if PurePath(argv[0]).name == "git" and "diff" in argv:
        # Path-limited diffs can deliberately guard files a session never edits.
        return set(argv[1:]) <= {
            "diff",
            "--quiet",
            "--exit-code",
            "--cached",
            "--staged",
        } and any(arg in ("--quiet", "--exit-code") for arg in argv)
    script = " ".join(argv)
    # A path-limited diff alone can protect unrelated files.
    if "uncommitted changes" in script and re.search(
        r"""['"]git['"]\s*,\s*['"]diff['"]\s*,\s*['"]--quiet['"]\s*,\s*['"]HEAD['"]""",
        script,
    ):
        return True
    return re.search(
        r"git.{0,100}status.{0,100}--porcelain", script, re.DOTALL
    ) is not None and any(
        token in script
        for token in (
            "assert",
            "test -z",
            "[ -z",
            "exit(",
            "exit ",
            "==",
            "!=",
        )
    )


def pipefail_quiet_grep_gate(argv: Sequence[str]) -> bool:
    """Recognize a shell check where a quiet grep can SIGPIPE an upstream tee."""
    if len(argv) < 3 or PurePath(argv[0]).name not in {"bash", "sh", "zsh", "ksh"}:
        return False
    if not re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", argv[1]):
        return False
    # Keep quotes in the token stream so a quoted pipe or semicolon in a
    # command argument cannot become a pipeline or command boundary.
    lexer = shlex.shlex(argv[2].replace("\\\n", ""), punctuation_chars=";&|()\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        return False

    pipefail = False
    previous_stage: list[str] = []
    stage: list[str] = []
    for token in [*tokens, ";"]:
        if not token or any(char not in ";&|()\n" for char in token):
            stage.append(token)
            continue
        if len(stage) == 3 and stage[0] == "set" and stage[2] == "pipefail":
            if re.fullmatch(r"-[a-zA-Z]*o", stage[1]):
                pipefail = True
            elif stage[1] == "+o":
                pipefail = False
        if (
            pipefail
            and previous_stage
            and stage
            and PurePath(previous_stage[0]).name == "tee"
            and PurePath(stage[0]).name == "grep"
        ):
            for option in stage[1:]:
                if option == "--":
                    break
                if option in {"--quiet", "--silent"} or re.fullmatch(
                    r"-[EFiavx]*q[EFiavx]*", option
                ):
                    return True
        previous_stage = stage if token == "|" else []
        stage = []
    return False
