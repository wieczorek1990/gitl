#!/usr/bin/env python


import functools
import glob
import importlib
import os
import platform
import shlex
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from types import FrameType
from typing import Any, BinaryIO, TypeVar, cast

system_linux = "Linux"
system_darwin = "Darwin"
supported_systems = {system_linux, system_darwin}


def print_unsupported() -> None:
    print("Your system is unsupported.")
    print(f"Supported systems are: {', '.join(supported_systems)}.")


system = platform.system()
readline: Any
if system == system_linux:
    readline = importlib.import_module("readline")
elif system == system_darwin:
    readline = importlib.import_module("gnureadline")
else:
    print_unsupported()
    sys.exit(1)

VERSION = "3.0.0.18"

CACHE: dict[str, tuple[float, Any]] = {}
CACHE_TTL = 0.1

TWO_DOTS = ".."
TWO_DOTS_LENGTH = len(TWO_DOTS)


def run(
    args: Sequence[str],
    stdout: int | BinaryIO | None = subprocess.PIPE,
    env: Mapping[str, str] | None = None,
) -> str | None:
    output = cast(
        bytes | None,
        subprocess.run(args, stdout=stdout, env=env, check=False).stdout,
    )
    if output is not None:
        return output.decode("utf-8")
    return None


CacheResult = TypeVar("CacheResult")


def cache(function: Callable[..., CacheResult]) -> Callable[..., CacheResult]:
    @functools.wraps(function)
    def inner(text: str, *args: Any, **kwargs: Any) -> CacheResult:
        now = time.time()

        function_name = function.__name__
        key = f"{function_name}:{text}"

        if key in CACHE:
            last_time, last_result = CACHE[key]
            if now - last_time < CACHE_TTL:
                return last_result

        result = function(text, *args, **kwargs)
        CACHE[key] = (now, result)
        return result

    return inner


def valid_completions(iterable: Iterable[str], text: str) -> list[str]:
    return [entry for entry in iterable if entry.startswith(text)]


@cache
def complete_branches(text: str) -> list[str]:
    output = run(["git", "branch"])
    if not output:
        return []
    branches = (line[2:] for line in output.splitlines())
    return valid_completions(branches, text)


@cache
def complete_tags(text: str) -> list[str]:
    output = run(["git", "tag"])
    if not output:
        return []
    tags = (line for line in output.splitlines())
    return valid_completions(tags, text)


@cache
def complete_paths(text: str) -> list[str]:
    paths = glob.glob(f"{text}*")
    return paths


def split(text: str) -> tuple[str, str] | None:
    try:
        index_of_two_dots = text.index(TWO_DOTS)
    except ValueError:
        return None
    else:
        text_before = text[:index_of_two_dots]
        index_after_two_dots = index_of_two_dots + TWO_DOTS_LENGTH
        text_after = text[index_after_two_dots:]
        return text_before, text_after


def prefix_completions(prefix: str, completions: Sequence[str]) -> list[str]:
    return [f"{prefix}{completion}" for completion in completions]


def complete(text: str, state: int) -> str:
    text_parts = split(text)
    if text_parts is None:
        branches = complete_branches(text)
        tags = complete_tags(text)
    else:
        text_before, text_after = text_parts
        prefix = f"{text_before}{TWO_DOTS}"

        branches_without_prefix = complete_branches(text_after)
        tags_without_prefix = complete_tags(text_after)

        branches = prefix_completions(prefix, branches_without_prefix)
        tags = prefix_completions(prefix, tags_without_prefix)
    paths = complete_paths(text)

    completions = branches + tags + paths
    return completions[state]


class Anchor:
    def __init__(self) -> None:
        root = os.getcwd().split("/")[-1]
        self.root = f"{root}: "

    def __str__(self) -> str:
        return self.root


SINGLE_QUOTE = "'"
DOUBLE_QUOTE = '"'
SEMICOLON = ";"


class GitLoop:
    def __init__(self) -> None:
        self.interrupt_counter: int = 0
        self.anchor: Anchor = Anchor()
        self.history: str = self.init_history()
        self.init_readline()
        self.init_signal()

    @staticmethod
    def init_history() -> str:
        return os.path.expanduser("~/.gitl_history")

    def init_history_file(self) -> None:
        if not os.path.exists(self.history):
            with open(self.history, "a"):
                pass

    def init_readline(self) -> None:
        readline.parse_and_bind("tab: complete")
        readline.set_completer(complete)
        readline.set_completer_delims(" \t")
        self.init_history_file()
        readline.read_history_file(self.history)

    def init_signal(self) -> None:
        signal.signal(signal.SIGINT, self.interrupt)

    def exit(self) -> None:
        readline.write_history_file(self.history)

    def interrupt(self, _signum: int, _frame: FrameType | None) -> None:
        self.interrupt_counter += 1
        if self.interrupt_counter == 1:
            raise KeyboardInterrupt()
        elif self.interrupt_counter == 2:
            self.exit()
            sys.exit(0)

    @staticmethod
    def get_commands(input_data: str) -> list[str]:
        commands = []
        current_command: list[str] = []
        in_single_quoted_string = False
        in_double_quoted_string = False
        escaped = False

        def append() -> None:
            original_command = "".join(current_command)
            command = original_command.strip()
            commands.append(command)

        for character in input_data:
            # Keep escapes for shlex.split, but don't split on escaped delimiters.
            if escaped:
                escaped = False
            elif character == "\\" and not in_single_quoted_string:
                escaped = True
            elif character == SINGLE_QUOTE and not in_double_quoted_string:
                in_single_quoted_string = not in_single_quoted_string
            elif character == DOUBLE_QUOTE and not in_single_quoted_string:
                in_double_quoted_string = not in_double_quoted_string
            elif character == SEMICOLON and not (
                in_single_quoted_string or in_double_quoted_string
            ):
                append()
                current_command = []
                continue
            current_command.append(character)
        append()
        return commands

    @classmethod
    def execute_command(cls, command: str) -> None:
        arguments = shlex.split(command)
        run(["git"] + arguments, stdout=1)

    @classmethod
    def execute(cls, input_data: str) -> None:
        commands = cls.get_commands(input_data)
        for command in commands:
            if not command:
                continue
            try:
                cls.execute_command(command)
            except ValueError:
                print(f"Error: malformed command: {command}")

    def run(self) -> None:
        while True:
            try:
                input_data = input(self.anchor)
                self.interrupt_counter = 0
                self.execute(input_data)
            except KeyboardInterrupt:
                print("^C")
            except EOFError:
                break
        self.exit()


def print_version() -> None:
    print(f"gitl version {VERSION}")


def print_help() -> None:
    print(
        "SYNOPSIS\n"
        "\tgitl\n\n"
        "OPTIONS\n"
        "\t--help     Print help.\n"
        "\t--version  Print version.\n"
    )


def main() -> None:
    if len(sys.argv) == 2 and sys.argv[1] == "--version":
        print_version()
    elif len(sys.argv) == 2 and sys.argv[1] == "--help":
        print_help()
    else:
        GitLoop().run()


if __name__ == "__main__":
    main()
