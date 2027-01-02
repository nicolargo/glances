#
# This file is part of Glances.
#
# SPDX-FileCopyrightText: 2022 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""Secures functions for Glances"""

import os
import re
from subprocess import DEVNULL, PIPE, STDOUT, Popen, TimeoutExpired

from glances.globals import WINDOWS, nativestr


def secure_popen(cmd, allow_operators=True, timeout=None, render=None, merge_stderr=False):
    """A more or less secure way to execute system commands.

    By default the following shell-like operators are interpreted:
    - '&&' to chain commands
    - '|'  to pipe a command output into the next one
    - '>'  to redirect the output to a file (truncated)
    - '>>' to append the output to a file

    An operator written within single or double quotes is plain text.

    One redirection per command, in the last position. When `render` is
    given, the target is rendered one path segment at a time and the command
    is refused when a rendered segment introduces a '/', a '..' component or
    a NUL that the template did not contain, so a templated value can never
    steer the file written. The target is opened without following a
    symbolic link (security audit 2026-10-17, A4).

    :param cmd: the command line to run (str)
    :param allow_operators: when False, the operators above are NOT
        interpreted but passed verbatim as literal arguments. The command is
        then run as a single process that can neither chain, pipe nor write to
        an arbitrary file. Used for commands coming from the configuration file
        when --disable-config-exec is set (GHSA-3vwc-qwhc-3mj7).
    :param timeout: when set, kill the command after `timeout` seconds and
        return an error string instead of its output. `None` (the default)
        means no timeout at all — the historical behaviour, unchanged. With
        '&&'-chained commands the timeout applies to EACH sub-command, not to
        the chain as a whole.
    :param render: an optional callable applied to each argument *after* the
        command line has been tokenized. Callers that build a command from a
        trusted template plus untrusted data (the on-alert actions and their
        {{mustache}} fields) must pass the expansion here instead of expanding
        the template first: once the argument boundaries are fixed, a rendered
        value can no longer open or close a quote, introduce whitespace or
        forge an operator, so it always lands in exactly one argument
        (GHSA-56xw-p9qm-r437).
    :param merge_stderr: when True, the error output of a command is a part of
        its result. By default, a command which writes to it returns its error
        output only.

    :return: the result of the command(s) (str), or an error string. That
        string never quotes `cmd`: the AMPs publish it through the API, and
        the command line may hold a credential (GHSA-h4jw-v5r2-v63f).
    """
    if not allow_operators:
        # Run the whole command as a single process: '&&', '|' and '>' are
        # passed verbatim as arguments and never interpreted.
        return __run_argv(cmd, timeout=timeout, render=render, merge_stderr=merge_stderr)

    ret = ''

    # Split by multiple commands (only '&&' separator is supported)
    for c in __split_operator(cmd, '&&'):
        ret += __secure_popen(c, timeout=timeout, render=render, merge_stderr=merge_stderr)

    return ret


def __split_operator(cmd, operator):
    """Split a command string on an operator, except within single or double quotes."""
    # The quotes are kept: they are removed later, by __split_args. As there, a
    # quote that is never closed is an ordinary character.
    parts = ['']
    # The capturing group puts the quoted strings at the odd positions
    for i, chunk in enumerate(re.split(r'(".*?"|\'.*?\')', cmd)):
        first, *others = [chunk] if i % 2 else chunk.split(operator)
        parts[-1] += first
        parts.extend(others)
    return parts


def __unquote(text):
    """Remove the quotes around the quoted parts of text, as a shell does."""
    return ''.join(chunk[1:-1] if i % 2 else chunk for i, chunk in enumerate(re.split(r'(".*?"|\'.*?\')', text)))


def __split_args(cmd, render=None):
    """Split a command string into an argument list.

    Spaces are the separators, except within single or double quotes (the
    quotes are then removed). As in a shell, a quoted string is a part of the
    argument it touches: `--title="CPU high"` is one argument.

    When render is given it is applied to every argument once the boundaries
    are already fixed. Rendering after the split, and never before, is what
    keeps a templated value confined to a single argument.
    """
    args = []
    new_arg = True
    # The capturing group puts the spaces and the quoted strings at the odd positions
    for i, chunk in enumerate(re.split(r'(\s+|".*?"|\'.*?\')', cmd)):
        if not chunk or chunk.isspace():
            new_arg = new_arg or bool(chunk)
            continue
        text = chunk[1:-1] if i % 2 else chunk
        if new_arg:
            args.append(text)
        else:
            args[-1] += text
        new_arg = False
    return args if render is None else [render(_) for _ in args]


def __decode(output):
    """Return the output of a command as a string.

    The Windows commands (dir, sc, net...) write in the OEM code page of the system, not in UTF-8.
    """
    if WINDOWS:
        try:
            return output.decode('utf-8')
        except UnicodeDecodeError:
            return output.decode('oem', errors='replace')
    return nativestr(output)


def __communicate(p_list, timeout):
    """Wait for the pipeline to finish, killing it if `timeout` expires.

    Returns the (stdout, stderr) tuple, or None when the timeout fired (the
    caller then reports the error string).
    """
    try:
        return p_list[-1].communicate(timeout=timeout)
    except TimeoutExpired:
        for p in p_list:
            p.kill()
        # Reap the killed processes so no zombie is left behind.
        for p in p_list:
            p.wait()
        return None


def __run_argv(cmd, timeout=None, render=None, merge_stderr=False):
    """Execute cmd as a single process, without interpreting any operator."""
    stderr = STDOUT if merge_stderr else PIPE
    p = Popen(__split_args(cmd, render), shell=False, stdin=DEVNULL, stdout=PIPE, stderr=stderr)
    p_ret = __communicate([p], timeout)
    if p_ret is None:
        return f'Glances error: command timeout after {timeout}s'
    if not p_ret[1]:
        return __decode(p_ret[0])
    return __decode(p_ret[1])


def __render_redirect_target(target, render):
    """Render a templated redirection target one path segment at a time.

    Return None when a rendered segment introduces a '/', a '..' component or
    a NUL that the template did not contain: the trusted template picks the
    folder, a rendered value may only pick a file name inside it.
    """
    segments = []
    for segment in target.split('/'):
        rendered = render(segment)
        if rendered != segment and ('/' in rendered or '\x00' in rendered or rendered == '..'):
            return None
        segments.append(rendered)
    return '/'.join(segments)


def __secure_popen(cmd, timeout=None, render=None, merge_stderr=False):
    """A more or less secure way to execute system command

    Manage redirection (> or >>) and pipes (|)
    """
    # Split by redirection '>>' (append) or '>' (truncate)
    cmd_split_redirect = __split_operator(cmd, '>>')
    redirect_append = len(cmd_split_redirect) > 1
    if not redirect_append:
        cmd_split_redirect = __split_operator(cmd, '>')
    if len(cmd_split_redirect) > 2 or (
        redirect_append and any(len(__split_operator(_, '>')) > 1 for _ in cmd_split_redirect)
    ):
        return 'Glances error: Only one file redirection allowed'
    if len(cmd_split_redirect) == 2:
        stdout_redirect = __unquote(cmd_split_redirect[1].strip())
        if render is not None:
            # The redirection target may itself be templated
            stdout_redirect = __render_redirect_target(stdout_redirect, render)
            if stdout_redirect is None:
                return 'Glances error: Rendered value not allowed in the redirection target'
        cmd = cmd_split_redirect[0]
    else:
        stdout_redirect = None

    # Split by pipe '|', then tokenize (and render) every stage before spawning
    # anything: a template error must not leave a half-started pipeline behind.
    # Split by space character, but do no split spaces within quotes (remove surrounding quotes, though)
    sub_cmd_split_list = [__split_args(sub_cmd, render) for sub_cmd in __split_operator(cmd, '|')]

    # The first stage reads nothing: a configured command must not compete
    # with the TUI for the terminal (security audit 2026-10-17, X-11).
    sub_cmd_stdin = DEVNULL
    stderr = STDOUT if merge_stderr else PIPE
    p_list = []
    try:
        for sub_cmd_split in sub_cmd_split_list:
            p = Popen(sub_cmd_split, shell=False, stdin=sub_cmd_stdin, stdout=PIPE, stderr=stderr)
            if p_list:
                # Allow the previous process to receive a SIGPIPE if p exits.
                p_list[-1].stdout.close()
            p_list.append(p)
            sub_cmd_stdin = p.stdout
    except BaseException:
        # A stage that cannot start (missing binary, permission) must not
        # leave the stages already started running, blocked on a pipe nobody
        # reads: one orphan per alert cycle (security audit 2026-10-17, X-1).
        for p in p_list:
            p.kill()
            p.wait()
        raise

    p_ret = __communicate(p_list, timeout)
    if p_ret is None:
        return f'Glances error: command timeout after {timeout}s'
    # Reap the upstream processes of the pipeline (they exited on their own).
    # Bounded by the same `timeout`: `__communicate` only waits on the LAST
    # stage, so when an earlier stage in the pipe is the one that hangs
    # (e.g. `sleep 20 | echo done`), communicate() returns normally and this
    # loop must not block unboundedly on `p.wait()`.
    for p in p_list[:-1]:
        try:
            p.wait(timeout=timeout)
        except TimeoutExpired:
            p.kill()
            p.wait()

    if not p_ret[1]:
        # No error
        ret = __decode(p_ret[0])
        if stdout_redirect is not None:
            # Write result to redirection file, never through a symbolic link
            flags = os.O_WRONLY | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0)
            flags |= os.O_APPEND if redirect_append else os.O_TRUNC
            with os.fdopen(os.open(stdout_redirect, flags, 0o600), "wb") as stdout_redirect_file:
                # The bytes of the command, as a shell does
                stdout_redirect_file.write(p_ret[0])
    else:
        # Error
        ret = __decode(p_ret[1])

    return ret


# Key name patterns redacted in any section
# Note: `\buser\b` only matches a standalone `user` key, so the CPU/load
# `user_careful`, `user_warning`... thresholds stay visible (they are not credentials).
_SECURE_SENSITIVE_KEY_RE = re.compile(
    r"password|token|secret|api_key|apikey|ssl_keyfile|username|\buser\b|login",
    re.IGNORECASE,
)

# Credentials embedded in an URL value (scheme://user:password@host).
# The class admits '@' and the match is greedy, so a password holding an
# unencoded '@' (`u:p@ss@host`) is redacted whole.
_SECURE_URL_CREDENTIALS_RE = re.compile(r"(?<=://)[^/?#\s]+@")


def secure_option(key, value):
    """Return the sanitised value of a configuration option or a command line argument.

    A sensitive key is fully redacted, otherwise only the credentials
    embedded in an URL value are redacted. Non string values (boolean flags,
    ports, refresh rates...) can not carry a credential and are returned as is.
    """
    if not isinstance(value, str):
        return value
    if _SECURE_SENSITIVE_KEY_RE.search(key):
        return "********"
    return _SECURE_URL_CREDENTIALS_RE.sub("********@", value)
