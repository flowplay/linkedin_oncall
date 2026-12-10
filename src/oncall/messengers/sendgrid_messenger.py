# Copyright (c) LinkedIn Corporation. All rights reserved. Licensed under the BSD-2 Clause license.
# See LICENSE in the project root for license information.

"""Send email notifications through the SendGrid v3 Mail Send API.

Create a SendGrid API key with the "Mail Send" permission, authenticate the
sender's domain (or verify the single sender address) in SendGrid, and
configure:

    messengers:
      - type: sendgrid_messenger
        api_key: SG....
        from_email: oncall@example.com
        from_name: Oncall          # optional
        reply_to: team@example.com # optional
        # api_url: https://api.eu.sendgrid.com/v3/mail/send  # EU data residency
        # sandbox_mode: True       # SendGrid validates but does not deliver

The recipient is the user's `email` contact, or the username if it is an
email address.
"""

import logging

import requests

from oncall.constants import EMAIL_SUPPORT
from oncall.messengers import OncallMessengerException
from oncall.messengers.contacts import get_email

logger = logging.getLogger(__name__)


class sendgrid_messenger(object):
    supports = frozenset([EMAIL_SUPPORT])

    def __init__(self, config):
        self.api_url = config.get('api_url', 'https://api.sendgrid.com/v3/mail/send')
        self.from_email = config['from_email']
        self.from_name = config.get('from_name', 'Oncall')
        self.reply_to = config.get('reply_to')
        self.sandbox_mode = config.get('sandbox_mode', False)
        self.timeout = config.get('timeout', 10)
        self.session = requests.Session()
        self.session.headers['Authorization'] = 'Bearer %s' % config['api_key']

    def send(self, message):
        to = get_email(message['user'])
        if not to:
            raise OncallMessengerException('No email address for user %s' % message['user'])
        payload = {
            'personalizations': [{'to': [{'email': to}]}],
            'from': {'email': self.from_email, 'name': self.from_name},
            'subject': message['subject'],
            'content': [{'type': 'text/plain', 'value': message['body']}],
            # Keep links to Oncall as they are instead of rewriting them.
            'tracking_settings': {'click_tracking': {'enable': False, 'enable_text': False}},
        }
        if self.reply_to:
            payload['reply_to'] = {'email': self.reply_to}
        if self.sandbox_mode:
            payload['mail_settings'] = {'sandbox_mode': {'enable': True}}
        resp = self.session.post(self.api_url, json=payload, timeout=self.timeout)
        if resp.status_code not in (200, 202):
            raise OncallMessengerException('SendGrid returned %s: %s' % (resp.status_code, resp.text[:500]))
        logger.info('Sent email to %s via SendGrid', to)
