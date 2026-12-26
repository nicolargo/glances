#!/bin/bash
# Pre-requisites:
# - docker
# - curl
# - jq

# Exit on error
set -e

echo "Starting QuestDB container..."
docker run -d --name questdb-for-glances \
    -p 9000:9000 \
    questdb/questdb

# Wait for QuestDB to be ready (10 seconds)
echo "Waiting for QuestDB to start..."
sleep 10

# Run glances with export to QuestDB, stopping after 10 writes
# This will run synchronously now since we're using --stop-after
echo "Glances to export system stats to QuestDB (duration: ~ 20 seconds)"
.venv/bin/python -m glances.main --config ./conf/glances.conf --export questdb --stop-after 10 --quiet

# The rows are visible once QuestDB has applied its write-ahead log
sleep 5

echo "Checking if Glances data was successfully exported to QuestDB..."
SERIE_COUNT=$(curl -s -G http://localhost:9000/exec --data-urlencode "query=SELECT count() FROM cpu" | jq '.dataset[0][0]')
# 10 cycles give 10 rows: v5 exports the first cycle too, without the
# fields that have no value yet (rates), where v4 skipped it.
if [ "$SERIE_COUNT" == "10" ]; then
    echo "Success! Found $SERIE_COUNT rows in the QuestDB database (CPU plugin)."
else
    echo "Error: Found $SERIE_COUNT rows instead of 10"
    docker stop questdb-for-glances
    docker rm questdb-for-glances
    exit 1
fi

TABLES_COUNT=$(curl -s -G http://localhost:9000/exec --data-urlencode "query=SHOW TABLES" | jq '.count')
echo "Found $TABLES_COUNT tables in the QuestDB database."

# Stop and remove the QuestDB container
echo "Stopping and removing QuestDB container..."
docker stop questdb-for-glances
docker rm questdb-for-glances

echo "Script completed successfully!"
