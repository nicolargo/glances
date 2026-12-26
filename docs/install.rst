.. _install:

Install
=======

Glances is available on ``PyPI``. By using PyPI, you are sure to have the
latest stable version.

To install, simply use ``pip``:

.. code-block:: console

    pip install glances

*Note*: while Glances v5 is in beta (``5.0.0b1``), ``pip`` only installs it
with the ``--pre`` option (``pip install --pre glances``).

*Note*: Python headers are required to install `psutil`_. For instance,
on Debian/Ubuntu, you must first install the *python-dev* package.
On Fedora/CentOS/RHEL, first, install the *python-devel* package. For Windows,
psutil can be installed from the binary installation file.

Glances requires Python 3.11 or higher.

The optional features are installed through extras. For example, the
server mode (``-s``, REST API and Web UI) needs the ``web`` extra:

.. code-block:: console

    pip install 'glances[web]'

Available extras: ``action``, ``browser`` (Zeroconf auto-discovery),
``cloud``, ``containers``, ``export``, ``gpu``, ``graph``, ``mcp``,
``raid``, ``sensors``, ``smart``, ``web`` and ``wifi``. To install all of
them:

.. code-block:: console

    pip install 'glances[all]'

To upgrade Glances and all its dependencies to the latest versions:

.. code-block:: console

    pip install --upgrade glances
    pip install --upgrade psutil
    pip install --upgrade 'glances[all]'

For additional installation methods, read the official `README`_ file.

Standalone binaries
===================

An archive for Linux (AMD64 and ARM64), Windows (AMD64) and macOS (Apple silicon)
is attached to each `release`_. It includes Python and all the optional features:
nothing else has to be installed. Extract it and run ``glances`` (``glances.exe``
on Windows) from the extracted folder, which must be kept whole.

The Linux binaries need the glibc 2.28 or higher (Debian 10, Ubuntu 18.10, RHEL 8
or newer). They do not run on Alpine Linux.

The binaries are not signed: Windows and macOS warn about it at the first start.

Shell tab completion
====================

Glances 4.3.2 and higher includes shell tab autocompletion thanks to the --print-completion option.

For example, on a Linux operating system with Bash shell:

.. code-block:: console

    $ glances --print-completion bash | sudo tee -a /etc/bash_completion.d/glances
    $ source /etc/bash_completion.d/glances

Following shells are supported: bash, zsh, tcsh, fish and powershell (not available on Windows).

.. _psutil: https://github.com/giampaolo/psutil
.. _README: https://github.com/nicolargo/glances/blob/master/README.rst
.. _release: https://github.com/nicolargo/glances/releases
