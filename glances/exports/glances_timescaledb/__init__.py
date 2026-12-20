#
# This file is part of Glances.
#
# SPDX-FileCopyrightText: 2025 Nicolas Hennion <nicolas@nicolargo.com>
#
# SPDX-License-Identifier: LGPL-3.0-only
#

"""TimescaleDB interface class."""

import sys
import threading
import time
from datetime import datetime, timezone
from platform import node

import psycopg
from psycopg import sql

from glances.exports.export import GlancesExport
from glances.logger import logger

# Define the type conversions for TimescaleDB
# https://www.postgresql.org/docs/current/datatype.html
convert_types = {
    'bool': 'BOOLEAN',
    'int': 'BIGINT',
    'float': 'DOUBLE PRECISION',
    'str': 'TEXT',
    'tuple': 'TEXT',  # Store tuples as TEXT (comma-separated)
    'list': 'TEXT',  # Store lists as TEXT (comma-separated)
    'NoneType': 'DOUBLE PRECISION',  # Use DOUBLE PRECISION for NoneType to avoid issues with NULL
}


def _identifier(name):
    """Return sql.Identifier(name) with `%` doubled.

    psycopg reads `%` placeholders in the whole statement text, quoted
    identifiers included, whenever parameters are passed. A field name such as
    `load%` would otherwise make every export of its plugin fail. Statements
    built with this helper must be executed WITH a parameter sequence (even an
    empty one) so that psycopg turns `%%` back into `%`.
    """
    return sql.Identifier(name.replace('%', '%%'))


class Export(GlancesExport):
    """This class manages the TimescaleDB export module."""

    def __init__(self, config=None, args=None):
        """Init the TimescaleDB export IF."""
        super().__init__(config=config, args=args)

        # Mandatory configuration keys (additional to host and port)
        self.db = None

        # Optional configuration keys
        self.user = None
        self.password = None
        self.hostname = None

        # Load the configuration file
        self.export_enable = self.load_conf(
            'timescaledb', mandatories=['host', 'port', 'db'], options=['user', 'password', 'hostname']
        )
        if not self.export_enable:
            exit('Missing TimescaleDB config')

        # The hostname is always add as an identifier in the TimescaleDB table
        # so we can filter the stats by hostname
        self.hostname = self.hostname or node().split(".")[0]

        # Init the TimescaleDB client
        self.client = self.init()
        # A psycopg connection has a single transaction state. Glances may start
        # another export thread before the previous one has completed, so keep
        # transactions on this persistent connection strictly serialized.
        self._client_lock = threading.Lock()

    def init(self):
        """Init the connection to the TimescaleDB server."""
        if not self.export_enable:
            return None

        try:
            # See https://www.postgresql.org/docs/current/libpq-connect.html#LIBPQ-CONNSTRING
            conn_str = f"host={self.host} port={self.port} dbname={self.db} user={self.user} password={self.password}"
            db = psycopg.connect(conn_str)
        except Exception as e:
            logger.critical(f"Cannot connect to TimescaleDB server {self.host}:{self.port} ({e})")
            sys.exit(2)
        else:
            logger.info(f"Stats will be exported to TimescaleDB server: {self.host}:{self.port}")

        return db

    def normalize(self, value):
        """Normalize the value for use in a parameterized psycopg query (returns raw Python value)."""
        if isinstance(value, (list, tuple)):
            # Special case for list of one boolean
            if len(value) == 1 and isinstance(value[0], bool):
                return value[0]
            return ', '.join(str(v) for v in value)
        return value  # None → NULL, bool/str/int/float handled natively by psycopg

    def update(self, stats):
        """Update the TimescaleDB export module."""
        if not self.export_enable:
            return False

        # Get all the stats & limits
        # @TODO: Current limitation with sensors, fs and diskio plugins because fields list is not the same
        self._last_exported_list = [p for p in self.plugins_to_export(stats) if p not in ['sensors', 'fs', 'diskio']]
        all_stats = stats.getAllExportsAsDict(plugin_list=self.last_exported_list())
        all_limits = stats.getAllLimitsAsDict(plugin_list=self.last_exported_list())

        # Loop over plugins to export
        for plugin in self.last_exported_list():
            plugin_stats = self._prepare_export_stats(plugin, all_stats[plugin], all_limits[plugin])
            if isinstance(plugin_stats, dict):
                # user is a special field that should not be exported
                # rename it to user_<plugin>
                if 'user' in plugin_stats:
                    plugin_stats[f'user_{plugin}'] = plugin_stats.pop('user')
            elif isinstance(plugin_stats, list):
                for i in plugin_stats:
                    # user is a special field that should not be exported
                    # rename it to user_<plugin>
                    if 'user' in i:
                        i[f'user_{plugin}'] = i.pop('user')
            else:
                continue

            creation_list = []  # List of (column name, column type) used to create the TimescaleDB table
            segmented_by = []  # List of columns used to segment the data
            values_list = []  # List of values to insert (list of lists, one list per row)
            if isinstance(plugin_stats, dict):
                # Stats is a dict
                # Create the list used to create the TimescaleDB table
                creation_list.append(('time', 'TIMESTAMPTZ NOT NULL'))
                creation_list.append(('hostname_id', 'TEXT NOT NULL'))
                segmented_by.extend(['hostname_id'])  # Segment by hostname
                for key, value in plugin_stats.items():
                    creation_list.append((key, f"{convert_types[type(value).__name__]} NULL"))
                values_list.append(datetime.now(timezone.utc))  # Add the current time (insertion time)
                values_list.append(self.hostname)  # Add the hostname
                values_list.extend([self.normalize(value) for value in plugin_stats.values()])
                values_list = [values_list]
            elif isinstance(plugin_stats, list) and len(plugin_stats) > 0 and 'key' in plugin_stats[0]:
                # Stats is a list
                # Create the list used to create the TimescaleDB table
                creation_list.append(('time', 'TIMESTAMPTZ NOT NULL'))
                creation_list.append(('hostname_id', 'TEXT NOT NULL'))
                creation_list.append(('key_id', 'TEXT NOT NULL'))
                segmented_by.extend(['hostname_id', 'key_id'])  # Segment by hostname and key
                for key, value in plugin_stats[0].items():
                    # The 'key' field is already exported as key_id, do not duplicate it
                    if key == 'key':
                        continue
                    creation_list.append((key, f"{convert_types[type(value).__name__]} NULL"))
                # Create the values list (it is a list of list to have a single datamodel for all the plugins)
                for plugin_item in plugin_stats:
                    item_list = []
                    item_list.append(datetime.now(timezone.utc))  # Add the current time (insertion time)
                    item_list.append(self.hostname)  # Add the hostname
                    item_list.append(plugin_item.get('key'))
                    item_list.extend([self.normalize(value) for key, value in plugin_item.items() if key != 'key'])
                    values_list.append(item_list)
            else:
                continue

            # Export stats to TimescaleDB
            # logger.info(plugin)
            # logger.info(f"Segmented by: {segmented_by}")
            # logger.info(list(zip(creation_list, values_list[0])))
            self.export(plugin, creation_list, segmented_by, values_list)

        return True

    def export(self, plugin, creation_list, segmented_by, values_list):
        """Export the stats to the TimescaleDB server."""
        logger.debug(f"Export {plugin} stats to TimescaleDB")

        operation = 'check table'
        with self._client_lock:
            try:
                # The transaction context commits on success and, critically,
                # rolls back before propagating an error. Catch outside the
                # context so a suppressed error cannot leave the connection in
                # PostgreSQL's failed-transaction state.
                with self.client.transaction():
                    with self.client.cursor() as cur:
                        cur.execute(
                            "SELECT EXISTS(SELECT * FROM information_schema.tables WHERE table_name=%s)",
                            [plugin],
                        )
                        if not cur.fetchone()[0]:
                            operation = 'create table'
                            # Create the table if it does not exist
                            # https://github.com/timescale/timescaledb/blob/main/README.md#create-a-hypertable
                            # Build CREATE TABLE using sql.Identifier for column names (prevents injection)
                            # Each item in creation_list is a (colname, "TYPE [NULL|NOT NULL]") pair: the
                            # name comes from the stats (untrusted in client mode) and is always quoted,
                            # the type comes from convert_types and is the only raw SQL fragment.
                            fields = sql.SQL(', ').join(
                                sql.SQL("{} {}").format(_identifier(name), sql.SQL(kind))
                                for name, kind in creation_list
                            )
                            create_query = sql.SQL(
                                "CREATE TABLE {table} ({fields}) WITH ("
                                "timescaledb.hypertable, "
                                "timescaledb.partition_column='time', "
                                "timescaledb.segmentby = {segmentby});"
                            ).format(
                                table=_identifier(plugin),
                                fields=fields,
                                segmentby=sql.Literal(', '.join(segmented_by)),
                            )
                            logger.debug(f"Create table: {create_query}")
                            # Empty parameters, not None: psycopg then undoubles `%%`
                            cur.execute(create_query, ())

                        operation = 'insert data into table'
                        # Insert the data using parameterized queries (prevents injection)
                        # https://github.com/timescale/timescaledb/blob/main/README.md#insert-and-query-data
                        col_names = [name for name, _ in creation_list]
                        cols = sql.SQL(', ').join(_identifier(c) for c in col_names)
                        placeholders = sql.SQL(', ').join(sql.Placeholder() for _ in col_names)
                        insert_query = sql.SQL("INSERT INTO {table} ({cols}) VALUES ({vals})").format(
                            table=_identifier(plugin),
                            cols=cols,
                            vals=placeholders,
                        )
                        logger.debug(f"Insert data into table: {insert_query}")
                        cur.executemany(insert_query, values_list)
            except Exception as e:
                logger.error(f"Cannot {operation} {plugin}: {e}")
                return False

        return True

    def exit(self):
        """Close the TimescaleDB export module."""
        with self._client_lock:
            # Force last write
            self.client.commit()

            # Close the TimescaleDB client
            time.sleep(3)  # Wait a bit to ensure all data is written
            self.client.close()

        # Call the father method
        super().exit()
