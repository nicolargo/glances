#
# Glances - An eye on your system
#
# SPDX-FileCopyrightText: 2026 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""The commands of the Docker images replace their shell.

A shell which stays between Docker and Glances keeps the SIGTERM of `docker stop`
for itself. dash (the `sh` of Ubuntu) stays; some shells replace themselves by
their last command, so the tests add one more: `:`.
"""

import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
COMMANDS = {
    f"{name}-{number}": json.loads(command)
    for name in ("alpine", "ubuntu")
    for number, command in enumerate(
        re.findall(r"^CMD (.*)$", (ROOT / f"docker-files/{name}.Dockerfile").read_text(), re.MULTILINE)
    )
}
COMMANDS["docker-bin.sh"] = ["/bin/sh", "-c", (ROOT / "docker-bin.sh").read_text(), "glances", "--opt", "a b"]


@pytest.mark.skipif(sys.platform == "win32", reason="a POSIX shell behaviour")
@pytest.mark.parametrize("command", COMMANDS.values(), ids=COMMANDS)
def test_no_shell_stays_in_front_of_glances(command, tmp_path):
    fake_python = tmp_path / "python"
    fake_python.write_text(f"#!{sys.executable}\nimport os, sys\nprint(os.getpid(), sys.argv[1:])\n")
    fake_python.chmod(0o755)
    command = [*command]
    command[2] = re.sub(r"/venv/bin/python\S*", shlex.quote(str(fake_python)), command[2]) + "\n:"
    process = subprocess.Popen(  # nosec B603
        command, stdout=subprocess.PIPE, text=True, env={"GLANCES_OPT": "--opt  a b"}
    )
    stdout, _ = process.communicate(timeout=30)
    options = ["--opt", "a b"] if "glances" in command[3:] else ["--opt", "a", "b"]
    assert stdout == f"{process.pid} {['-m', 'glances', *options]}\n"
