#
# This file is part of Glances.
#
# SPDX-FileCopyrightText: 2022 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

r"""Default AMP.

Monitor a process by executing a command line. This is the default AMP's behavior
if no AMP script is found.

Configuration file example
--------------------------

[amp_foo]
enable=true
regex=\/usr\/bin\/foo
refresh=10
one_line=false
command=foo status
"""

from glances.amps.amp import GlancesAmp
from glances.logger import logger
from glances.secure import secure_popen


class Amp(GlancesAmp):
    """Glances' Default AMP."""

    NAME = ''
    VERSION = '1.1'
    DESCRIPTION = ''
    AUTHOR = 'Nicolargo'
    EMAIL = 'contact@nicolargo.com'

    def __init__(self, name=None, args=None):
        """Init the AMP."""
        self.NAME = name.capitalize()
        super().__init__(name=name, args=args)

    def update(self, process_list):
        """Update the AMP"""
        # Get the systemctl status
        logger.debug('{}: Update AMP stats using command {}'.format(self.NAME, self.get('service_cmd')))
        # Get command to execute
        try:
            res = self.get('command')
        except OSError as e:
            logger.debug(f'{self.NAME}: Error while executing command ({e})')
            return self.result()
        # No command found, use default message
        if res is None:
            # Set the default message if command return None
            # Default sum of CPU and MEM for the matching regex
            # A stat psutil could not read is None (e.g. macOS system processes)
            self.set_result(
                'CPU: {:.1f}% | MEM: {:.1f}%'.format(
                    sum([p['cpu_percent'] or 0 for p in process_list]),
                    sum([p['memory_percent'] or 0 for p in process_list]),
                )
            )
            return self.result()
        # Run command(s)
        # Comma separated commands can be executed
        try:
            output = secure_popen(res, allow_operators=self.allow_operators(), timeout=self.timeout())
            # one_line joins the lines: keep them apart, as the systemd and systemv AMPs do
            self.set_result(output.rstrip(), separator=' ')
        except OSError as e:
            # secure_popen() raises the OSError of a command it cannot start.
            # str(e) would name the file, i.e. a part of the command line, which
            # may hold a credential: the result is public (GHSA-h4jw-v5r2-v63f).
            logger.debug(f'{self.NAME}: Error while executing command ({e})')
            self.set_result(f'[Errno {e.errno}] {e.strerror}')
        except Exception as e:
            self.set_result(str(e))
        return self.result()
