# Copyright (c) LinkedIn Corporation. All rights reserved. Licensed under the BSD-2 Clause license.
# See LICENSE in the project root for license information.

import subprocess
import os
import socket
import time
import sys
from glob import glob
from oncall.utils import read_config

dbpath = '/home/oncall/db'
initializedfile = '/home/oncall/db_initialized'
mysql_bin = '/usr/bin/mysql'
default_cfg_path = '/home/oncall/config/config.yaml'
env_cfg_path = '/home/oncall/var/config.yaml'

# ONCALL_ROLE selects what this container runs:
#   all      - web UI/API behind nginx, plus scheduler and notifier, logging to
#              files (default, original behaviour)
#   cloudrun - web UI/API, scheduler and notifier, logging to stdout (Cloud Run
#              service limited to one instance)
#   migrate  - create the schema in an existing database, then exit (Cloud Run job)
UWSGI_CONFIGS = {
    'all': '/home/oncall/daemons/uwsgi.yaml:prod',
    'cloudrun': '/home/oncall/daemons/uwsgi-cloudrun.yaml:cloudrun',
}
ROLES = tuple(UWSGI_CONFIGS) + ('migrate',)


def mysql_client_tls_args(use_ssl):
    if use_ssl:
        return []
    version = subprocess.run([mysql_bin, '--version'], capture_output=True, text=True).stdout
    if 'MariaDB' in version:
        return ['--skip-ssl-verify-server-cert']
    return []


def load_sqldump(config, sqlfile, one_db=True, use_ssl=False):
    print('Importing %s...' % sqlfile)
    with open(sqlfile) as h:
        cmd = [mysql_bin, '-u', config['user']]
        if config.get('unix_socket'):
            cmd += ['-S', config['unix_socket']]
        else:
            cmd += ['-h', config['host'], '-P' + str(config['port'])]
            cmd += mysql_client_tls_args(use_ssl)
        if one_db:
            cmd += ['-o', config['database']]
        # Pass the password through the environment so it does not show up in ps.
        env = dict(os.environ, MYSQL_PWD=str(config['password']))
        proc = subprocess.Popen(cmd, stdin=h, env=env)
        proc.communicate()

        if proc.returncode == 0:
            print('DB successfully loaded ' + sqlfile)
            return True
        else:
            print(('Ran into problems during DB bootstrap. '
                   'oncall will likely not function correctly. '
                   'mysql exit code: %s for %s') % (proc.returncode, sqlfile))
            return False


def wait_for_mysql(config):
    if config.get('unix_socket'):
        db_address = config['unix_socket']
        family = socket.AF_UNIX
    else:
        db_address = (config['host'], config['port'])
        family = socket.AF_INET
    print('Checking MySQL liveness on %s...' % (db_address,))
    tries = 0
    while True:
        try:
            sock = socket.socket(family)
            sock.connect(db_address)
            sock.close()
            break
        except socket.error:
            if tries > 20:
                print('Waited too long for DB to come up. Bailing.')
                sys.exit(1)

            print('DB not up yet. Waiting a few seconds..')
            time.sleep(2)
            tries += 1
            continue


def initialize_mysql_schema(config, use_ssl=False):
    print('Initializing oncall database')
    # disable one_db to let schema.v0.sql create the database
    re = load_sqldump(config, os.path.join(dbpath, 'schema.v0.sql'), one_db=False, use_ssl=use_ssl)
    if not re:
        sys.exit('Failed to load schema into DB.')

    for f in glob(os.path.join(dbpath, 'patches', '*.sql')):
        re = load_sqldump(config, f, use_ssl=use_ssl)
        if not re:
            sys.exit('Failed to load DB patche: %s.' % f)

    re = load_sqldump(config, os.path.join(dbpath, 'dummy_data.sql'), use_ssl=use_ssl)
    if not re:
        sys.stderr.write('Failed to load dummy data.')

    with open(initializedfile, 'w'):
        print('Wrote %s so we don\'t bootstrap db again' % initializedfile)


def migrate(config, use_ssl=False):
    # schema.v0.sql is the full current schema and only uses CREATE ... IF NOT
    # EXISTS, so it is safe to run against a database that already has it.
    if not load_sqldump(config, os.path.join(dbpath, 'schema.v0.sql'), one_db=False, use_ssl=use_ssl):
        sys.exit('Failed to load schema into DB.')
    if os.environ.get('ONCALL_LOAD_DUMMY_DATA'):
        if not load_sqldump(config, os.path.join(dbpath, 'dummy_data.sql'), use_ssl=use_ssl):
            sys.exit('Failed to load dummy data.')


def write_healthcheck_file(oncall_config):
    # The healthcheck endpoint reports the first line of this file. Outside of
    # debug mode it must exist, or /healthcheck returns 404.
    path = oncall_config.get('healthcheck_path')
    if path and not os.path.exists(path):
        with open(path, 'w') as f:
            f.write('GOOD\n')


def main():
    role = os.environ.get('ONCALL_ROLE', 'all')
    if role not in ROLES:
        sys.exit('Unknown ONCALL_ROLE %r, expected one of %s' % (role, ', '.join(ROLES)))

    env_config = os.environ.pop('ONCALL_CONFIG', None)
    if env_config:
        # Keep the secret out of the environment of the processes we start.
        fd = os.open(env_cfg_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as f:
            f.write(env_config)
        os.environ['ONCALL_CFG_PATH'] = env_cfg_path
    cfg_path = os.environ.setdefault('ONCALL_CFG_PATH', default_cfg_path)
    oncall_config = read_config(cfg_path)
    mysql_config = oncall_config['db']['conn']['kwargs']
    use_ssl = oncall_config['db']['conn'].get('use_ssl', False)

    # It often takes several seconds for MySQL to start up. oncall dies upon start
    # if it can't immediately connect to MySQL, so we have to wait for it.
    wait_for_mysql(mysql_config)

    if role == 'migrate':
        migrate(mysql_config, use_ssl)
        return

    if 'DOCKER_DB_BOOTSTRAP' in os.environ:
        if not os.path.exists(initializedfile):
            initialize_mysql_schema(mysql_config, use_ssl)

    if role == 'cloudrun':
        write_healthcheck_file(oncall_config)
    os.execv('/usr/bin/uwsgi', ['/usr/bin/uwsgi', '--yaml', UWSGI_CONFIGS[role]])


if __name__ == '__main__':
    main()
