Glances
=======

.. image:: _static/glances-summary.png

**Glances** is an open-source, cross-platform system monitoring tool.
It shows in real time CPU, memory, load, disks, file systems, network, sensors
(temperatures, voltages, fans, battery), GPUs, NPUs and processes.
It also monitors containers (Docker, Podman, LXD) and virtual machines
(Multipass, libvirt). Everything is presented in an easy-to-read dashboard,
in the terminal or in a Web browser, and you choose what to display.

In client/server mode, remote monitoring could be done via terminal,
Web interface or :ref:`RESTful API<api_restful>`.
Stats can also be exported to :ref:`files or external databases<gw>`, CSV or direct
output to STDOUT.

AI assistants (Claude, Cursor, …) can query Glances directly through the
:ref:`MCP (Model Context Protocol) server<api_mcp>`.

Table of Contents
=================

.. toctree::
   :maxdepth: 2

   install
   quickstart
   cmds
   config
   fetch
   aoa/index
   gw/index
   api/python
   api/restful
   api/mcp
   docker
   faq
   support

.. _psutil: https://github.com/giampaolo/psutil
