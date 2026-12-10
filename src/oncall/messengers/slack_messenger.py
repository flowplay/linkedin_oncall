# Copyright (c) LinkedIn Corporation. All rights reserved. Licensed under the BSD-2 Clause license.
# See LICENSE in the project root for license information.

"""Send notifications as Slack direct messages from a bot.

Create a Slack app with the bot token scopes chat:write, users:read and
users:read.email, install it in the workspace, and configure:

    messengers:
      - type: slack_messenger
        bot_token: xoxb-...

The recipient is found by, in order: the user's `slack` contact if it is a
Slack user ID (U.../W...) or an email address, then the user's `email`
contact, then the username if it is an email address.
"""

import logging
import re

import requests
from gevent import sleep

from oncall.constants import SLACK_SUPPORT
from oncall.messengers import OncallMessengerException
from oncall.messengers.contacts import get_contact, get_email

logger = logging.getLogger(__name__)

SLACK_USER_ID = re.compile(r'^[UW][A-Z0-9]{6,}$')


class slack_messenger(object):
    supports = frozenset([SLACK_SUPPORT])

    def __init__(self, config):
        self.api_url = config.get('api_url', 'https://slack.com/api').rstrip('/')
        self.timeout = config.get('timeout', 10)
        self.session = requests.Session()
        self.session.headers['Authorization'] = 'Bearer %s' % config['bot_token']
        # username -> Slack user ID, for the life of the notifier process
        self.user_ids = {}

    def send(self, message):
        user_id = self.slack_user_id(message['user'])
        text = '*%s*\n%s' % (message['subject'], message['body'])
        self.call('chat.postMessage', json={'channel': user_id, 'text': text,
                                            'unfurl_links': False, 'unfurl_media': False})

    def slack_user_id(self, username):
        if username in self.user_ids:
            return self.user_ids[username]
        contact = get_contact(username, 'slack')
        if contact and SLACK_USER_ID.match(contact):
            user_id = contact
        else:
            email = contact if contact and '@' in contact else get_email(username)
            if not email:
                raise OncallMessengerException('No Slack ID or email address for user %s' % username)
            user_id = self.call('users.lookupByEmail', params={'email': email})['user']['id']
        self.user_ids[username] = user_id
        return user_id

    def call(self, method, params=None, json=None):
        url = '%s/%s' % (self.api_url, method)
        for attempt in range(2):
            if json is not None:
                resp = self.session.post(url, json=json, timeout=self.timeout)
            else:
                resp = self.session.get(url, params=params, timeout=self.timeout)
            if resp.status_code == 429 and attempt == 0:
                # Rate limited: wait as told (capped), then try once more.
                sleep(min(int(resp.headers.get('Retry-After', 1)), 30))
                continue
            break
        resp.raise_for_status()
        data = resp.json()
        if not data.get('ok'):
            raise OncallMessengerException('Slack %s failed: %s' % (method, data.get('error')))
        return data
