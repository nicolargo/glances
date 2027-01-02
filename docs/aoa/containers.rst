.. _containers:

Containers
==========

If you use ``containers``, Glances can help you to monitor your Docker, Podman,
or LXD containers. Glances uses the containers API through the `docker-py`_,
`podman-py`_, and `pylxd`_ libraries.

You can install this dependency using:

.. code-block:: console

    pip install glances[containers]

.. image:: ../_static/containers.png

Note: Memory usage is compute as following "display memory usage = memory usage - inactive_file"

It is possible to define limits and actions from the configuration file
under the ``[containers]`` section:

.. code-block:: ini

    [containers]
    disable=False
    # Only show specific containers (comma-separated list of container name or regular expression)
    show=thiscontainer,andthisone,andthoseones.*
    # Hide some containers (comma-separated list of container name or regular expression)
    hide=donotshowthisone,andthose.*
    # Do not collect stats for matching Docker containers (disabled by default)
    #no_stats=^skip-this-container$,^ignore-.*
    # Show only specific containers (comma-separated list of container name or regular expression)
    #show=showthisone,andthose.*
    # Define the maximum containers size name (default is 20 chars)
    max_name_size=20
    # Maximum number of containers displayed (TUI and WebUI). 0 or commented = all.
    #max_display=20
    # List of stats to disable (not display)
    # Following stats can be disabled: name,status,uptime,cpu,mem,diskio,networkio,ports,command
    disable_stats=command
    # Global containers' thresholds for CPU and MEM (in %)
    cpu_careful=50
    cpu_warning=70
    cpu_critical=90
    mem_careful=20
    mem_warning=50
    mem_critical=70
    # Per container thresholds
    containername_cpu_careful=10
    containername_cpu_warning=20
    containername_cpu_critical=30
    containername_cpu_percent_critical_action=/etc/glances/actions.d/container-alert.sh {{image}} {{id}} {{cpu_percent}} {{name}}
    # By default, Glances only display running containers
    # Set the following key to True to display all containers
    all=False
    # Comma-separated list of URLs / socket endpoints for each engine
    # Setting a key to empty (e.g. docker_urls=) explicitly disables that engine
    #docker_urls=unix:///var/run/docker.sock,tcp://192.168.1.100:2375
    #podman_urls=unix:///run/user/1000/podman/podman.sock
    #lxd_urls=unix:///var/snap/lxd/common/lxd/unix.socket
    # Define Podman sock (legacy fallback if podman_urls is not set)
    #podman_sock=unix:///run/user/1000/podman/podman.sock

When containers of several endpoints have the same name, they share one alert and one
colour: the most severe level is reported, and ``min_duration_seconds`` applies to all of
them together. The variables of an action (``{{id}}``, ``{{engine_url}}``) are those of
the container which has this level.

Every container is shown unless the right column runs out of height: the
process list (down to 3 rows) and resolved alerts give way first, then the list
is cut and the ``CONTAINER`` header shows ``N/M`` (``N`` displayed out of ``M``).
Set ``max_display`` to limit the list yourself (TUI and WebUI); the REST API,
MCP and exports always carry every container.

To avoid opening stats streams and starting background threads for selected
Docker containers, set ``no_stats`` to a comma-separated list of container names
or regular expressions. Matching is case-insensitive, as with ``hide`` and
``show``. Excluded containers are absent from the collected stats, including
the REST API and exports. Glances still lists and inspects them to obtain their
names. This option applies only to Docker; it does not affect Podman or LXD.
When omitted, all containers continue to be collected, regardless of the
``hide`` and ``show`` display filters.

.. note::

    CPU and MEM alerts are raised **per container** and fire on ``warning``
    and above; ``careful`` is colour-only (no history entry, no action). The
    threshold keys are unchanged from earlier releases:
    ``cpu_careful/cpu_warning/cpu_critical``,
    ``mem_careful/mem_warning/mem_critical``, and the per-container overrides
    ``<name>_cpu_*`` / ``<name>_mem_*``. MEM thresholds are evaluated as a
    percentage of each container's memory **limit**. Action keys accept
    the threshold names (``<name>_cpu_<level>_action``,
    ``<name>_mem_<level>_action``) and the stat names
    (``<name>_cpu_percent_<level>_action``,
    ``<name>_memory_percent_<level>_action``, used first).
    ``disable_stats`` accepts any of the following (case-insensitive):
    ``name,status,uptime,cpu,mem,diskio,networkio,ports,command``.

You can use all the variables ({{foo}}) available in the containers plugin.

.. note::

    Shell operators (``&&``, ``|``, ``>``, ``>>``) can not be used inside a
    Mustache value (and are not interpreted at all with the
    ``--disable-config-exec`` option). If your action requires pipes or
    redirections, write a shell script and call it from the action.
    For example, create ``/etc/glances/actions.d/container-alert.sh``:

    .. code-block:: bash

        #!/bin/bash
        # Usage: container-alert.sh <image> <id> <cpu> <name>
        echo "$1 $2 $3" > "/tmp/container_$4.alert"

    See :ref:`actions` for details.

Filtering (for hide or show) is based on regular expression. Please be sure that your regular
expression works as expected. You can use an online tool like `regex101`_ in
order to test your regular expression.

.. _regex101: https://regex101.com/
.. _docker-py: https://github.com/docker/docker-py
.. _podman-py: https://github.com/containers/podman-py
.. _pylxd: https://github.com/canonical/pylxd
