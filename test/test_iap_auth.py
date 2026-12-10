import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from oncall.auth.modules import iap

AUDIENCE = '/projects/123/global/backendServices/456'


@pytest.fixture
def signing_key():
    return ec.generate_private_key(ec.SECP256R1())


@pytest.fixture
def authenticator(mocker, signing_key):
    auth = iap.Authenticator({'iap': {
        'audience': AUDIENCE,
        'allowed_domains': ['example.com'],
        'admin_users': ['boss@example.com'],
    }})
    # Serve our test key instead of fetching Google's.
    jwk = mocker.MagicMock(key=signing_key.public_key())
    mocker.patch.object(auth.jwks_client, 'get_signing_key_from_jwt', return_value=jwk)
    return auth


@pytest.fixture
def db(mocker):
    cursor = mocker.MagicMock(name='cursor', rowcount=1, lastrowid=7)
    connection = mocker.MagicMock(name='connection')
    connection.cursor.return_value = cursor
    fake_db = mocker.MagicMock()
    fake_db.connect.return_value = connection
    mocker.patch('oncall.auth.modules.iap.db', fake_db)
    return cursor


def make_token(key, **overrides):
    now = int(time.time())
    claims = {'iss': iap.IAP_ISSUER, 'aud': AUDIENCE, 'iat': now, 'exp': now + 600,
              'sub': 'accounts.google.com:1', 'email': 'Jane.Doe@example.com'}
    claims.update(overrides)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key, algorithm='ES256')


def request(mocker, token=None, method='GET', csrf=None):
    headers = {}
    if token:
        headers[iap.IAP_HEADER.upper()] = token
    if csrf is not None:
        headers['X-CSRF-TOKEN'] = csrf
    req = mocker.MagicMock(method=method, path='/api/v0/teams')
    req.get_header.side_effect = lambda name: headers.get(name.upper())
    return req


def test_valid_token_logs_in_existing_user(mocker, authenticator, signing_key, db):
    req = request(mocker, make_token(signing_key))
    assert authenticator.authenticate(req) == 'jane.doe@example.com'
    # existing user: looked up, not inserted
    assert not any('INSERT' in c.args[0] for c in db.execute.call_args_list)


def test_new_user_is_created_with_email_contact(mocker, authenticator, signing_key, db):
    db.rowcount = 0

    def execute(sql, args=None):
        db.rowcount = 1 if sql.startswith('INSERT') else 0
    db.execute.side_effect = execute

    req = request(mocker, make_token(signing_key))
    assert authenticator.authenticate(req) == 'jane.doe@example.com'
    sqls = [c.args for c in db.execute.call_args_list]
    assert sqls[1][1] == ('jane.doe@example.com', 'Jane Doe', False)
    assert 'user_contact' in sqls[2][0] and sqls[2][1] == (7, 'jane.doe@example.com')


def test_admin_user_is_created_as_god(mocker, authenticator, signing_key, db):
    db.rowcount = 0
    db.execute.side_effect = lambda sql, args=None: setattr(db, 'rowcount', 1 if sql.startswith('INSERT') else 0)
    req = request(mocker, make_token(signing_key, email='boss@example.com'))
    assert authenticator.authenticate(req) == 'boss@example.com'
    assert db.execute.call_args_list[1].args[1] == ('boss@example.com', 'Boss', True)


def test_user_lookup_is_cached(mocker, authenticator, signing_key, db):
    req = request(mocker, make_token(signing_key))
    authenticator.authenticate(req)
    authenticator.authenticate(req)
    assert db.execute.call_count == 1


@pytest.mark.parametrize('overrides', [
    {'aud': '/projects/123/global/backendServices/999'},
    {'iss': 'https://evil.example'},
    {'exp': int(time.time()) - 3600},
    {'email': None},
    {'email': 'someone@other.com'},
    {'email': 'a' * 40 + '@example.com'},
])
def test_bad_tokens_are_rejected(mocker, authenticator, signing_key, db, overrides):
    req = request(mocker, make_token(signing_key, **overrides))
    assert authenticator.authenticate(req) is None
    db.execute.assert_not_called()


def test_token_signed_by_another_key_is_rejected(mocker, authenticator, db):
    forged = make_token(ec.generate_private_key(ec.SECP256R1()))
    assert authenticator.authenticate(request(mocker, forged)) is None


def test_hs256_token_is_rejected(mocker, authenticator, db):
    now = int(time.time())
    forged = jwt.encode({'iss': iap.IAP_ISSUER, 'aud': AUDIENCE, 'iat': now, 'exp': now + 600,
                         'email': 'jane.doe@example.com'}, 'secret', algorithm='HS256')
    assert authenticator.authenticate(request(mocker, forged)) is None


def test_no_header_means_no_identity(mocker, authenticator, db):
    assert authenticator.authenticate(request(mocker)) is None


def test_unsafe_method_needs_csrf_header(mocker, authenticator, signing_key, db):
    token = make_token(signing_key)
    assert authenticator.authenticate(request(mocker, token, method='POST')) is None
    assert authenticator.authenticate(request(mocker, token, method='POST', csrf='null')) == 'jane.doe@example.com'


def test_password_login_is_always_refused(authenticator):
    assert authenticator.authenticate('jane.doe@example.com', 'hunter2') is False


def test_audience_is_required():
    with pytest.raises(ValueError):
        iap.Authenticator({'iap': {}})
