# Copyright (c) LinkedIn Corporation. All rights reserved. Licensed under the BSD-2 Clause license.
# See LICENSE in the project root for license information.

"""SSO authenticator for Google Cloud Identity-Aware Proxy (IAP).

IAP signs every request it lets through with a JWT in the
X-Goog-IAP-JWT-Assertion header. This module verifies that JWT (signature,
issuer, audience and expiry) and uses the email address in it as the Oncall
username, so users who passed IAP are logged in without a second login form.

Configure it as the SSO module, under the `auth` section:

    auth:
      debug: False
      module: 'oncall.auth.modules.iap'
      sso_module: 'oncall.auth.modules.iap'
      iap:
        # /projects/PROJECT_NUMBER/global/backendServices/BACKEND_SERVICE_ID
        audience: '/projects/123/global/backendServices/456'
        allowed_domains: ['example.com']   # optional extra check on the email
        import_user: True                  # create users on their first visit
        admin_users: ['alice@example.com'] # made Oncall admins (god) on first visit
    require_auth: True

Only use this when the app can be reached exclusively through the IAP-enabled
load balancer. The header check keeps forged headers out, but anything that
does not pass through IAP simply has no identity.
"""

import logging

import jwt

from oncall import db

logger = logging.getLogger(__name__)

IAP_ISSUER = 'https://cloud.google.com/iap'
IAP_JWKS_URL = 'https://www.gstatic.com/iap/verify/public_key-jwk'
IAP_HEADER = 'X-Goog-IAP-JWT-Assertion'
# Must match the `name` column's size in the `user` table.
MAX_USERNAME_LENGTH = 45
SAFE_METHODS = frozenset(('GET', 'HEAD', 'OPTIONS'))


class Authenticator(object):
    def __init__(self, config):
        iap = config.get('iap') or {}
        self.audience = iap.get('audience')
        if not self.audience:
            raise ValueError('auth.iap.audience is required for oncall.auth.modules.iap')
        self.allowed_domains = {d.lower() for d in iap.get('allowed_domains', [])}
        self.import_user = iap.get('import_user', True)
        self.admin_users = {u.lower() for u in iap.get('admin_users', [])}
        # Caches IAP's public keys and refetches them when a token names an
        # unknown key ID, so a request normally needs no network call.
        self.jwks_client = jwt.PyJWKClient(iap.get('jwks_url', IAP_JWKS_URL),
                                           cache_jwk_set=True, lifespan=3600, timeout=10)
        # Users already known to exist in the DB (per worker process).
        self.known_users = set()

    def authenticate(self, req, password=None):
        # Oncall calls the password-login module as authenticate(username,
        # password) and the SSO module as authenticate(req). Password login is
        # never accepted here, so this module is also a safe `module` setting.
        if password is not None:
            return False

        token = req.get_header(IAP_HEADER)
        if not token:
            return None

        # The IAP cookie is sent with cross-site requests too, so for anything
        # that changes state require the X-CSRF-TOKEN header the Oncall UI adds
        # to all of its own requests. Browsers do not let other sites set
        # custom headers on cross-origin requests without a CORS preflight.
        if req.method not in SAFE_METHODS and req.get_header('X-CSRF-TOKEN') is None:
            logger.warning('IAP auth: %s %s without X-CSRF-TOKEN, ignoring IAP identity',
                           req.method, req.path)
            return None

        email = self.verify(token)
        if not email:
            return None
        if self.import_user and not self.ensure_user(email):
            return None
        return email

    def verify(self, token):
        """Return the verified, lower-cased email from an IAP JWT, or None."""
        try:
            signing_key = self.jwks_client.get_signing_key_from_jwt(token)
            claims = jwt.decode(
                token, signing_key.key, algorithms=['ES256'],
                audience=self.audience, issuer=IAP_ISSUER, leeway=30,
                options={'require': ['exp', 'iat', 'aud', 'iss', 'email']})
        except (jwt.PyJWTError, jwt.PyJWKClientError) as e:
            logger.warning('IAP auth: rejected JWT: %s', e)
            return None

        email = str(claims['email']).strip().lower()
        if '@' not in email:
            logger.warning('IAP auth: JWT email %r is not an email address', email)
            return None
        if self.allowed_domains and email.rsplit('@', 1)[1] not in self.allowed_domains:
            logger.warning('IAP auth: %s is not in an allowed domain', email)
            return None
        if len(email) > MAX_USERNAME_LENGTH:
            logger.error('IAP auth: %s is longer than the %d-character username limit',
                         email, MAX_USERNAME_LENGTH)
            return None
        return email

    def ensure_user(self, email):
        """Create the Oncall user for this email if needed. Returns success."""
        if email in self.known_users:
            return True
        connection = db.connect()
        cursor = connection.cursor()
        try:
            cursor.execute('SELECT `id` FROM `user` WHERE `name` = %s', email)
            if cursor.rowcount == 0:
                logger.info('IAP auth: creating user %s', email)
                cursor.execute(
                    'INSERT IGNORE INTO `user` (`name`, `full_name`, `god`) VALUES (%s, %s, %s)',
                    (email, full_name_from_email(email), email in self.admin_users))
                if cursor.rowcount:
                    cursor.execute(
                        '''INSERT IGNORE INTO `user_contact` (`user_id`, `mode_id`, `destination`)
                           SELECT %s, `id`, %s FROM `contact_mode` WHERE `name` = 'email' ''',
                        (cursor.lastrowid, email))
            elif email in self.admin_users:
                cursor.execute('UPDATE `user` SET `god` = TRUE WHERE `name` = %s', email)
            connection.commit()
        except Exception:
            logger.exception('IAP auth: failed to look up or create user %s', email)
            return False
        finally:
            cursor.close()
            connection.close()
        self.known_users.add(email)
        return True


def full_name_from_email(email):
    # jane.doe@example.com -> Jane Doe; users can edit it in their settings.
    local = email.split('@', 1)[0]
    return ' '.join(part.capitalize() for part in local.replace('_', '.').replace('-', '.').split('.') if part)
