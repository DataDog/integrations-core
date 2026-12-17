# (C) Datadog, Inc. 2019-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import os

from datadog_checks.dev import get_docker_hostname, get_here

HERE = get_here()
COMPOSE_FILE = os.path.join(HERE, 'docker', 'docker-compose.yaml')

HOST = get_docker_hostname()
PORT = os.getenv('DB2_PORT', '50000')
DB = 'datadog'
USERNAME = 'db2inst1'
PASSWORD = 'db2inst1-pwd'
DB2_VERSION = os.getenv('DB2_VERSION')
DB2_CONTAINER_NAME = os.getenv('DB2_CONTAINER_NAME') or 'ibm_db2'

CONFIG = {
    'db': DB,
    'username': USERNAME,
    'password': PASSWORD,
    'host': HOST,
    'port': PORT,
    'tags': ['foo:bar'],
}

E2E_METADATA = {
    'env_vars': {
        'IBM_DB_INSTALLER_URL': 'https://agent-integrations-ci-fixtures.s3.us-east-1.amazonaws.com/fixtures/ibm-db2/',
    },
    'docker_volumes': ['{}/requirements.txt:/dev/requirements.txt'.format(os.path.join(HERE, 'docker'))],
    'start_commands': [
        'apt-get update',
        'apt-get install -y build-essential libxslt-dev',
        'pip install ibm_db==3.2.6',
    ],
}
