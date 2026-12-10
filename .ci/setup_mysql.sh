#!/bin/bash

MYSQL_TLS_OPTS=""
if mysql --version | grep -q MariaDB; then
    MYSQL_TLS_OPTS="--skip-ssl-verify-server-cert"
fi
MYSQL="mysql -h 127.0.0.1 -u root --password=1234 $MYSQL_TLS_OPTS"

for i in `seq 1 5`; do
    $MYSQL -e 'show databases;' && break
    echo "[*] Waiting for mysql to start..."
    sleep 5
done

echo "[*] Loading MySQL schema..."
$MYSQL < ./db/schema.v0.sql
echo "[*] Loading MySQL dummy data..."
$MYSQL -o oncall < ./db/dummy_data.sql

echo "[*] Tables created for database oncall:"
$MYSQL -o oncall -e 'show tables;'
