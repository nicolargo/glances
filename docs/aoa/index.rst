.. _aoa:

Anatomy Of The Application
==========================

This document is meant to give an overview of the Glances interface.

Legend:

=========== ============
``GREEN``   ``OK``
``BLUE``    ``CAREFUL``
``MAGENTA`` ``WARNING``
``RED``     ``CRITICAL``
=========== ============

.. note::
    Only ``WARNING`` and ``CRITICAL`` levels are shown in the alert view
    (see :ref:`events`). Stats with a colored background are the most
    important ones for a given plugin.

.. toctree::
   :maxdepth: 2

   header
   quicklook
   cpu
   memory
   load
   gpu
   npu
   mpp
   network
   connections
   ip
   wifi
   ports
   diskio
   fs
   zfs
   irq
   folders
   cloud
   raid
   smart
   sensors
   ps
   containers
   vms
   amps
   events
   actions
   llm_reporter
