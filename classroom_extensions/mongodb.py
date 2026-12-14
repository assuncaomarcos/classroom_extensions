#!/usr/bin/env python
# -*- coding: utf-8 -*-
""" Used to run commands on the MongoDB shell """

from argparse import Namespace
from os import environ, path
import json
import re
import shutil
import subprocess
import sys
import uuid
from typing import List, Optional
from IPython.core.magic import magics_class, cell_magic, line_magic
from IPython.core.magics.display import DisplayMagics
from IPython.core import magic_arguments
from IPython.utils.process import arg_split

__all__ = [
    "load_ipython_extension",
    "unload_ipython_extension",
    "MongoDBConfig",
    "MongoDBMagics",
    "split_entries",
    "run_mongosh",
]

_DEFAULT_TIMEOUT = 600  # seconds allowed for one cell
_CONTINUATION_PROMPT = "... "
# Continuation prompts printed by the REPL, depending on the Node.js version
# bundled with mongosh: "... " in older versions, "| " in newer ones
_CONTINUATION_PROMPTS = ("... ", "| ")
_OPENERS = "([{"
_CLOSERS = ")]}"


def mongosh_args(func):
    """Single decorator for adding mongosh args"""
    args = [
        magic_arguments.argument(
            "--host", help="The hostname or IP address of the MongoDB server"
        ),
        magic_arguments.argument(
            "--port",
            type=int,
            help="The port number on which the MongoDB server is listening",
        ),
        magic_arguments.argument("--username", help="The username for authentication"),
        magic_arguments.argument("--password", help="The password for authentication"),
        magic_arguments.argument(
            "--authenticationDatabase", help="The database used for authentication"
        ),
        magic_arguments.argument(
            "--tls", action="store_true", help="Enable TLS/SSL for the connection"
        ),
        magic_arguments.argument(
            "--tlsCAFile", type=str, help="The path to the CA certificate file"
        ),
        magic_arguments.argument(
            "--tlsCertificateKeyFile",
            type=str,
            help="The path to the client certificate and private key file",
        ),
    ]
    for arg in args:
        func = arg(func)
    return func


class MongoDBConfig:
    """To keep the configuration on how to connect to MongoDB"""

    def __init__(self, config_file: str = "mongodb_extension.json"):
        self._config_file = config_file
        self._config = {
            "host": "localhost",
            "port": 27017,
            "username": None,
            "password": None,
            "authenticationDatabase": None,
            "tls": False,
            "tlsCAFile": None,
            "tlsCertificateKeyFile": None,
        }
        self._load_config()

    def update_config(self, config: dict = None) -> None:
        """
        Updates the configuration with the
        values in the provided dictionary

        Args:
            config: a dictionary with configuration parameters

        Returns:
            None
        """
        self._config.update(config)

    def _load_config(self) -> None:
        config_path = self._config_path()
        if path.exists(config_path):
            with open(config_path, "r", encoding="utf-8") as config_file:
                try:
                    self._config.update(json.loads(config_file.read()))
                except json.JSONDecodeError as json_error:
                    print(f"Error reading MongoDB config: {json_error}")

    def _config_path(self) -> str:
        """Gets the path to the configuration file"""
        default_dir = path.join(path.expanduser("~"), ".jupyter")
        custom_dir = environ.get("JUPYTER_CONFIG_DIR")
        if custom_dir:
            default_dir = custom_dir
        return path.join(default_dir, self._config_file)

    def save(self) -> None:
        """Saves the configuration into the config file"""
        config_path = self._config_path()
        with open(config_path, "w", encoding="utf-8") as config_file:
            config_file.write(json.dumps(self._config))

    def get_shell_args(self, args: dict = None) -> str:
        """
        Returns a list of arguments a mongosh command line

        Args:
            args: a dictionary with the mongosh command line arguments

        Returns:
            The command line for mongosh
        """
        return "".join(f" {item}" for item in self.get_shell_argv(args))

    def get_shell_argv(self, args: dict = None) -> List[str]:
        """
        Returns the mongosh command line arguments as a list,
        ready to be passed to subprocess without a shell.

        Args:
            args: a dictionary with the mongosh command line arguments

        Returns:
            The list of arguments
        """
        argv: List[str] = []
        arg_list = args if args else self._config
        for arg, value in arg_list.items():
            if value is not None:
                if isinstance(value, bool):
                    if value:
                        argv.append(f"--{arg}")
                else:
                    argv.extend([f"--{arg}", str(value)])
        return argv

    def copy(self):
        """
        Creates a shallow copy of the configuration object

        Returns:
            A shallow copy of the object
        """
        clone = MongoDBConfig(self._config_file)
        clone.update_config(self._config)
        return clone


class _ScanState:
    """Lexical state carried from one line to the next while splitting a cell"""

    def __init__(self):
        self.depth = 0
        self.in_block_comment = False
        self.quote = ""
        # Stack of open template literals. Each item is the bracket depth
        # at which a `${` expression of that template started, or None when
        # we are in the literal text of the template.
        self.templates: List[Optional[int]] = []

    def is_open(self) -> bool:
        """Whether the entry being read is still incomplete"""
        return self.depth > 0 or self.in_block_comment or bool(self.templates)

    def _in_template_text(self) -> bool:
        return bool(self.templates) and self.templates[-1] is None

    def _step_block_comment(self, char: str, nxt: str) -> int:
        if char == "*" and nxt == "/":
            self.in_block_comment = False
            return 2
        return 1

    def _step_template_text(self, char: str, nxt: str) -> int:
        if char == "\\":
            return 2
        if char == "`":
            self.templates.pop()
        elif char == "$" and nxt == "{":
            self.templates[-1] = self.depth
            self.depth += 1
            return 2
        return 1

    def _step_quote(self, char: str) -> int:
        if char == "\\":
            return 2
        if char == self.quote:
            self.quote = ""
        return 1

    def _step_code(self, char: str, nxt: str) -> int:
        if char in "'\"":
            self.quote = char
        elif char == "`":
            self.templates.append(None)
        elif char == "/" and nxt == "*":
            self.in_block_comment = True
            return 2
        elif char in _OPENERS:
            self.depth += 1
        elif char in _CLOSERS:
            self.depth -= 1
            if self.templates and self.templates[-1] == self.depth and char == "}":
                # End of a `${...}` expression: back to the template text
                self.templates[-1] = None
        return 1

    def scan_line(self, line: str) -> Optional[int]:
        """
        Updates the state with one line of JavaScript.

        Returns:
            The column where a `//` comment starts on this line, if any.
        """
        i = 0
        while i < len(line):
            char, nxt = line[i], line[i + 1 : i + 2]
            if self.in_block_comment:
                i += self._step_block_comment(char, nxt)
            elif self._in_template_text():
                i += self._step_template_text(char, nxt)
            elif self.quote:
                i += self._step_quote(char)
            elif char == "/" and nxt == "/":
                return i
            else:
                i += self._step_code(char, nxt)
        # A quote left open at the end of a line does not continue (JS rule)
        self.quote = ""
        return None


def _continues_previous(line: str) -> bool:
    """Whether a line continues a chained call started on the previous line"""
    stripped = line.lstrip()
    return stripped.startswith("?.") or (
        stripped.startswith(".") and not stripped.startswith("...")
    )


class _Entry:  # pylint: disable=too-few-public-methods
    """What a user would type at one mongosh prompt"""

    def __init__(self):
        self.display: List[str] = []  # lines echoed in the output
        self.send: List[str] = []  # lines written to mongosh
        self.comment_cols: List[Optional[int]] = []


def split_entries(cell: str) -> List[_Entry]:
    """
    Splits the contents of a cell into entries, each entry being what a
    user would type at one mongosh prompt: a single line, or several lines
    when brackets, a template string or a block comment are still open, or
    when the next line starts with a chained call (`.sort(...)`).

    Lines that start with a chained call are joined to the previous line
    in what is sent to mongosh, because the mongosh REPL reads a line that
    starts with `.` as a REPL keyword.

    Args:
        cell: the cell contents

    Returns:
        A list of entries
    """
    lines = cell.strip("\n").split("\n")
    entries: List[_Entry] = []
    state = _ScanState()
    current: Optional[_Entry] = None

    for index, line in enumerate(lines):
        open_before = state.is_open()
        if current is None:
            if not line.strip():
                continue
            current = _Entry()
        if _continues_previous(line) and current.send and not open_before:
            previous = current.send[-1]
            col = current.comment_cols[-1]
            if col is not None:
                previous = previous[:col].rstrip()
            current.send[-1] = f"{previous} {line.strip()}"
            current.comment_cols[-1] = None
            col = state.scan_line(line)
            if col is not None:
                current.comment_cols[-1] = len(current.send[-1]) - len(line.strip()) + (
                    col - (len(line) - len(line.lstrip()))
                )
        else:
            current.send.append(line)
            current.comment_cols.append(state.scan_line(line))
        current.display.append(line)

        still_open = state.is_open()
        next_line = next((ln for ln in lines[index + 1 :] if ln.strip()), None)
        if still_open or (next_line is not None and _continues_previous(next_line)):
            continue
        # Drop trailing blank lines kept while an entry was open
        while current.display and not current.display[-1].strip():
            current.display.pop()
        entries.append(current)
        current = None
        state.depth = max(state.depth, 0)

    if current is not None and current.display:
        entries.append(current)
    return entries


def _clean_output(text: str) -> str:
    """Removes carriage-return overwrites and trailing blank lines"""
    cleaned = []
    for line in text.split("\n"):
        if "\r" in line:
            # A terminal shows what follows the last carriage return
            line = line.rsplit("\r", 1)[1]
        cleaned.append(line.rstrip())
    while cleaned and not cleaned[-1]:
        cleaned.pop()
    while cleaned and not cleaned[0]:
        cleaned.pop(0)
    return "\n".join(cleaned)


def _strip_continuation_prompts(segment: str, count: int) -> str:
    """
    Removes the continuation prompts printed while mongosh read the lines
    of a multi-line entry. The echo always uses "... ", whichever prompt
    the REPL printed, so that all cells look the same.
    """
    for _ in range(count):
        for prompt in _CONTINUATION_PROMPTS:
            if segment.startswith(prompt):
                segment = segment[len(prompt) :]
                break
            if segment.startswith(prompt.rstrip()):
                segment = segment[len(prompt.rstrip()) :]
                break
    return segment


def _execute(mongosh: str, argv: List[str], script: str, timeout: Optional[float]) -> str:
    """Feeds the script to the mongosh REPL and returns everything it printed"""
    try:
        # Bytes, not text mode: text mode would turn the carriage returns
        # that mongosh uses to redraw a line into line breaks
        completed = subprocess.run(
            [mongosh, "--quiet", *argv],
            input=script.encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout,
            check=False,
        )
        return completed.stdout.decode("utf-8", "replace")
    except subprocess.TimeoutExpired as expired:
        partial = expired.stdout or b""
        if isinstance(partial, bytes):
            partial = partial.decode("utf-8", "replace")
        return partial + f"\nStopped: the cell took more than {timeout} seconds."


def _render_entry(entry: _Entry, db_name: str, segment: str, echo: bool) -> str:
    """The prompt and the entry (when echoed), followed by its output"""
    result = _clean_output(_strip_continuation_prompts(segment, len(entry.send) - 1))
    if not echo:
        return result
    prompt = f"{db_name}> " if db_name else "> "
    shown = [prompt + entry.display[0]]
    shown += [_CONTINUATION_PROMPT + line for line in entry.display[1:]]
    if result:
        shown.append(result)
    return "\n".join(shown)


def run_mongosh(
    mongosh: str,
    argv: List[str],
    cell: str,
    echo: bool = True,
    timeout: Optional[float] = _DEFAULT_TIMEOUT,
) -> str:
    """
    Runs the cell in the mongosh REPL and returns what a user would see
    in an interactive session: each entry after its prompt, followed by
    its output.

    The REPL is fed through its standard input, where it prints its prompt
    but not the commands it reads. A prompt function that prints a marker
    with the current database name lets us cut the output into one piece
    per entry, and show the prompt again with the entry that was typed.

    Args:
        mongosh: path to the mongosh executable
        argv: mongosh command line arguments (connection, TLS, ...)
        cell: the cell contents
        echo: whether to echo the prompt and the entry before its output
        timeout: seconds before the mongosh process is stopped

    Returns:
        The text to display
    """
    entries = split_entries(cell)
    if not entries:
        return ""

    token = uuid.uuid4().hex[:12]
    prompt_setup = (
        f'var prompt = () => {{ let n = ""; '
        f"try {{ n = db.getName(); }} catch (e) {{}} "
        f'return "\\x07{token}:" + n + "\\x07"; }}'
    )
    script = "\n".join([prompt_setup] + ["\n".join(e.send) for e in entries]) + "\n"
    try:
        output = _execute(mongosh, argv, script, timeout)
    except OSError as os_error:
        return f"Error while executing mongosh: {os_error}"

    # pieces = [startup, db_1, out_1, db_2, out_2, ..., db_n+1, trailing]
    pieces = re.split(f"\x07{token}:([^\x07]*)\x07", output)
    if len(pieces) == 1:
        # No prompt was shown: mongosh could not start (connection error...)
        return _clean_output(output)

    blocks = [
        _render_entry(entry, pieces[1 + 2 * i], pieces[2 + 2 * i], echo)
        for i, entry in enumerate(entries)
        if 2 + 2 * i < len(pieces)
    ]
    # Output beyond the expected prompts: mongosh read the cell differently
    # from the split above (e.g. after a syntax error in a multi-line entry)
    blocks += [_clean_output(piece) for piece in pieces[2 + 2 * len(entries) :: 2]]
    return "\n".join(block for block in blocks if block)


@magics_class
class MongoDBMagics(DisplayMagics):
    """Defines the mongo shell magics"""

    _config: MongoDBConfig = MongoDBConfig()

    def __init__(self, shell=None):
        super().__init__(shell=shell)
        self.log = shell.log
        self._mongosh = self._shell_path()

    def _shell_path(self) -> str:
        shell_path = shutil.which("mongosh")
        if shell_path:
            return shell_path

        self.log.error("Command mongosh not found.")
        raise FileNotFoundError("Error: mongosh not found. Please install mongosh")

    @magic_arguments.magic_arguments()
    @mongosh_args
    @magic_arguments.argument(
        "--no-echo",
        action="store_true",
        help="Show only the output, without the prompts and the commands",
    )
    @magic_arguments.argument(
        "--timeout",
        type=float,
        default=_DEFAULT_TIMEOUT,
        help="Seconds before the cell is stopped",
    )
    @cell_magic("mongo")
    def mongo(self, line: str = "", cell: str = None) -> None:
        """
        Implements the %%mongo cell magic. The output looks like an
        interactive mongosh session: each command after its prompt,
        followed by its result.

        Args:
            line: the line after the magic, containing command line arguments to mongosh
            cell: the cell contents with MongoDB Shell commands

        Returns:
            None
        """
        argv = arg_split(line, posix=not sys.platform.startswith("win"))
        args = vars(self.mongo.parser.parse_args(argv))
        echo = not args.pop("no_echo")
        timeout = args.pop("timeout")
        config = self._config.copy()
        # Only the options given on the magic line override the saved configuration
        config.update_config({k: v for k, v in args.items() if v not in (None, False)})

        text = run_mongosh(
            self._mongosh,
            config.get_shell_argv(),
            cell or "",
            echo=echo,
            timeout=timeout,
        )
        if text:
            print(text)

    def _set_config(self, args: Namespace):
        new_config = {}
        for arg, value in vars(args).items():
            if value:
                new_config[arg] = value

        self._config.update_config(new_config)

    @magic_arguments.magic_arguments()
    @mongosh_args
    @line_magic
    def mongo_config(self, line: str = None) -> None:
        """
        Implements the %mongo_config magic

        Args:
            line: the containing the command line arguments to Mongo Shell

        Returns:
            None
        """
        argv = arg_split(line, posix=not sys.platform.startswith("win"))
        args = self.mongo_config.parser.parse_args(argv)
        self._set_config(args)
        self._config.save()


def load_ipython_extension(ipython):
    """
    Loads the ipython extension

    Args:
        ipython: (InteractiveShell) The currently active `InteractiveShell` instance.

    Returns:
        None
    """
    try:
        mongo_magics = MongoDBMagics(ipython)
        ipython.register_magics(mongo_magics)
        ipython.mongo_magics = mongo_magics
    except (NameError, AttributeError):
        print("IPython shell not available.")


def unload_ipython_extension(ipython):
    """Does some clean up"""

    try:
        del ipython.mongo_magics
    except (NameError, AttributeError):
        print("IPython shell not available.")
