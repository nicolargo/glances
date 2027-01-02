#
# This file is part of Glances.
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""The output of a command, as secure_popen returns it and as a redirection writes it."""

import sys

import pytest

from glances.secure import secure_popen


def _command(tmp_path, output):
    """Return the command line of a program which writes these bytes."""
    script = tmp_path / 'output.py'
    script.write_text(f'import sys\nsys.stdout.buffer.write({output!r})\n')
    return f'"{sys.executable}" "{script}"'


@pytest.mark.parametrize(
    'output',
    [b'one\ntwo\n', b'one\r\ntwo\r\n', 'é 한 \U0001f600\n'.encode(), b'not UTF-8: \xff\n'],
    ids=['lf', 'crlf', 'unicode', 'not-utf8'],
)
def test_a_redirection_writes_the_output_as_it_is(tmp_path, output):
    target = tmp_path / 'target.txt'
    secure_popen(f'{_command(tmp_path, output)} > "{target}"')
    assert target.read_bytes() == output
    secure_popen(f'{_command(tmp_path, output)} >> "{target}"')
    assert target.read_bytes() == 2 * output


def test_the_output_is_read_as_utf8(tmp_path):
    text = 'é 한 \U0001f600'
    for allow_operators in (True, False):
        assert secure_popen(_command(tmp_path, text.encode()), allow_operators=allow_operators) == text


@pytest.mark.skipif(sys.platform != 'win32', reason='The OEM code page only exists on Windows')
def test_the_output_of_a_windows_command_is_read_in_the_oem_code_page(tmp_path):
    # Not in every code page: take the first one the code page of this system has
    text = next((c * 2 for c in 'éя한あ中' if c.encode('oem', 'ignore').decode('oem') == c), None)
    if text is None or text.encode('oem') == text.encode():
        pytest.skip('No suitable character in the OEM code page')
    for allow_operators in (True, False):
        assert secure_popen(_command(tmp_path, text.encode('oem')), allow_operators=allow_operators) == text
