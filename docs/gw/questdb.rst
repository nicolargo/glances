.. _questdb:

QuestDB
=======

You can export statistics to a ``QuestDB`` server (time series database).

The stats are sent with the InfluxDB Line Protocol over HTTP, so the data
model is the one of the InfluxDB export: one table per Glances plugin, the
hostname, the key of the stats (interface name, disk name...) and the
configured tags as symbol columns, the other stats as value columns.

QuestDB creates a table, and adds a column, the first time it receives it:
nothing has to be declared on the server beforehand.

The connection should be defined in the Glances configuration file as
following:

.. code-block:: ini

    [questdb]
    host=localhost
    port=9000
    #protocol=http
    #user=admin
    #password=quest
    #token=PUT_YOUR_QUESTDB_TOKEN_HERE
    #prefix=foo
    #tags=foo:bar,spam:eggs

and run Glances with:

.. code-block:: console

    $ glances --export questdb

If the server asks for credentials, set ``user`` and ``password`` (HTTP
basic authentication) or ``token`` (sent as a bearer token). With the default
``protocol=http`` they are sent in clear text, and Glances logs a warning at
startup: use ``protocol=https`` outside a trusted network.

With ``protocol=https`` the server certificate is checked. ``ssl_verify``
takes ``false`` to disable the check, or the path of a CA bundle.

Table and column names are reduced to letters, digits and ``_``: QuestDB
refuses names holding characters such as ``.``, ``/`` or ``-``. With
``prefix=foo`` the ``cpu`` stats are written to the ``foo_cpu`` table.

No extra Python library is needed.

A QuestDB server for a test can be started with (the port is published on
the local host only: the QuestDB web console and REST API ask for no
credentials by default):

.. code-block:: console

    $ docker run -p 127.0.0.1:9000:9000 questdb/questdb
