import pytest

from oncall.messengers import OncallMessengerException, init_messengers, send_message, _active_messengers
from oncall.messengers import contacts, sendgrid_messenger, slack_messenger

MESSAGE = {'user': 'jane.doe@example.com', 'mode': 'slack',
           'subject': 'Oncall shift reminder', 'body': 'You are primary for Team A tomorrow.'}


def response(mocker, status=200, json=None, headers=None, text=''):
    return mocker.MagicMock(status_code=status, headers=headers or {}, text=text,
                            json=mocker.MagicMock(return_value=json or {}),
                            raise_for_status=mocker.MagicMock())


@pytest.fixture
def contact_db(mocker):
    """Fake contact table: {(username, mode): destination}."""
    table = {}
    mocker.patch('oncall.messengers.contacts.get_contact',
                 side_effect=lambda user, mode: table.get((user, mode)))
    mocker.patch('oncall.messengers.slack_messenger.get_contact',
                 side_effect=lambda user, mode: table.get((user, mode)))
    return table


# contacts.get_email ---------------------------------------------------------

def test_get_email_prefers_email_contact(contact_db):
    contact_db[('jdoe', 'email')] = 'jdoe@corp.example.com'
    assert contacts.get_email('jdoe') == 'jdoe@corp.example.com'


def test_get_email_falls_back_to_email_username(contact_db):
    assert contacts.get_email('jane.doe@example.com') == 'jane.doe@example.com'
    assert contacts.get_email('jdoe') is None


# Slack --------------------------------------------------------------------

@pytest.fixture
def slack(mocker, contact_db):
    m = slack_messenger.slack_messenger({'bot_token': 'xoxb-test'})
    m.session = mocker.MagicMock()
    return m


def test_slack_looks_up_user_by_email_and_sends_dm(mocker, slack):
    slack.session.get.return_value = response(mocker, json={'ok': True, 'user': {'id': 'U0123ABCD'}})
    slack.session.post.return_value = response(mocker, json={'ok': True})

    slack.send(MESSAGE)

    assert slack.session.get.call_args.kwargs['params'] == {'email': 'jane.doe@example.com'}
    assert slack.session.get.call_args.args[0] == 'https://slack.com/api/users.lookupByEmail'
    url, = slack.session.post.call_args.args
    body = slack.session.post.call_args.kwargs['json']
    assert url == 'https://slack.com/api/chat.postMessage'
    assert body['channel'] == 'U0123ABCD'
    assert body['text'] == '*Oncall shift reminder*\nYou are primary for Team A tomorrow.'


def test_slack_caches_user_ids(mocker, slack):
    slack.session.get.return_value = response(mocker, json={'ok': True, 'user': {'id': 'U0123ABCD'}})
    slack.session.post.return_value = response(mocker, json={'ok': True})
    slack.send(MESSAGE)
    slack.send(MESSAGE)
    assert slack.session.get.call_count == 1
    assert slack.session.post.call_count == 2


def test_slack_uses_slack_id_contact_without_lookup(mocker, slack, contact_db):
    contact_db[('jane.doe@example.com', 'slack')] = 'W9876ZYXW'
    slack.session.post.return_value = response(mocker, json={'ok': True})
    slack.send(MESSAGE)
    slack.session.get.assert_not_called()
    assert slack.session.post.call_args.kwargs['json']['channel'] == 'W9876ZYXW'


def test_slack_handle_contact_falls_back_to_email(mocker, slack, contact_db):
    contact_db[('jane.doe@example.com', 'slack')] = 'jdoe'
    slack.session.get.return_value = response(mocker, json={'ok': True, 'user': {'id': 'U0123ABCD'}})
    slack.session.post.return_value = response(mocker, json={'ok': True})
    slack.send(MESSAGE)
    assert slack.session.get.call_args.kwargs['params'] == {'email': 'jane.doe@example.com'}


def test_slack_api_error_raises(mocker, slack):
    slack.session.get.return_value = response(mocker, json={'ok': False, 'error': 'users_not_found'})
    with pytest.raises(OncallMessengerException, match='users_not_found'):
        slack.send(MESSAGE)


def test_slack_retries_once_when_rate_limited(mocker, slack, contact_db):
    contact_db[('jane.doe@example.com', 'slack')] = 'U0123ABCD'
    sleep = mocker.patch('oncall.messengers.slack_messenger.sleep')
    slack.session.post.side_effect = [response(mocker, status=429, headers={'Retry-After': '3'}),
                                      response(mocker, json={'ok': True})]
    slack.send(MESSAGE)
    sleep.assert_called_once_with(3)
    assert slack.session.post.call_count == 2


def test_slack_without_any_address_raises(mocker, slack):
    with pytest.raises(OncallMessengerException):
        slack.send(dict(MESSAGE, user='jdoe'))


# SendGrid -----------------------------------------------------------------

@pytest.fixture
def sendgrid(mocker, contact_db):
    m = sendgrid_messenger.sendgrid_messenger({
        'api_key': 'SG.test', 'from_email': 'oncall@example.com', 'reply_to': 'team@example.com'})
    m.session = mocker.MagicMock()
    return m


def test_sendgrid_sends_plain_text_mail(mocker, sendgrid):
    sendgrid.session.post.return_value = response(mocker, status=202)
    sendgrid.send(dict(MESSAGE, mode='email'))
    url, = sendgrid.session.post.call_args.args
    body = sendgrid.session.post.call_args.kwargs['json']
    assert url == 'https://api.sendgrid.com/v3/mail/send'
    assert body['personalizations'] == [{'to': [{'email': 'jane.doe@example.com'}]}]
    assert body['from'] == {'email': 'oncall@example.com', 'name': 'Oncall'}
    assert body['reply_to'] == {'email': 'team@example.com'}
    assert body['subject'] == MESSAGE['subject']
    assert body['content'] == [{'type': 'text/plain', 'value': MESSAGE['body']}]
    assert body['tracking_settings']['click_tracking']['enable'] is False
    assert 'mail_settings' not in body


def test_sendgrid_sets_auth_header():
    m = sendgrid_messenger.sendgrid_messenger({'api_key': 'SG.secret', 'from_email': 'a@example.com'})
    assert m.session.headers['Authorization'] == 'Bearer SG.secret'


def test_sendgrid_error_raises(mocker, sendgrid):
    sendgrid.session.post.return_value = response(mocker, status=403, text='{"errors":[{"message":"forbidden"}]}')
    with pytest.raises(OncallMessengerException, match='403'):
        sendgrid.send(dict(MESSAGE, mode='email'))


def test_sendgrid_sandbox_mode(mocker, contact_db):
    m = sendgrid_messenger.sendgrid_messenger({'api_key': 'k', 'from_email': 'a@example.com', 'sandbox_mode': True})
    m.session = mocker.MagicMock()
    m.session.post.return_value = response(mocker, status=200)
    m.send(dict(MESSAGE, mode='email'))
    assert m.session.post.call_args.kwargs['json']['mail_settings'] == {'sandbox_mode': {'enable': True}}


# Registry -----------------------------------------------------------------

def test_messengers_register_for_their_modes(mocker, contact_db):
    _active_messengers.clear()
    try:
        init_messengers([{'type': 'slack_messenger', 'bot_token': 'x'},
                         {'type': 'sendgrid_messenger', 'api_key': 'k', 'from_email': 'a@example.com'}])
        assert [type(m).__name__ for m in _active_messengers['slack']] == ['slack_messenger']
        assert [type(m).__name__ for m in _active_messengers['email']] == ['sendgrid_messenger']
        sender = _active_messengers['email'][0]
        sender.session = mocker.MagicMock()
        sender.session.post.return_value = response(mocker, status=202)
        send_message(dict(MESSAGE, mode='email'))
        sender.session.post.assert_called_once()
    finally:
        _active_messengers.clear()
