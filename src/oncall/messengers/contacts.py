# Copyright (c) LinkedIn Corporation. All rights reserved. Licensed under the BSD-2 Clause license.
# See LICENSE in the project root for license information.

"""Contact lookups shared by messengers that deliver to individual users."""

from oncall import db


def get_contact(username, mode):
    """Return the user's contact destination for a contact mode, or None."""
    connection = db.connect()
    cursor = connection.cursor()
    try:
        cursor.execute('''SELECT `user_contact`.`destination`
                          FROM `user_contact`
                          JOIN `user` ON `user`.`id` = `user_contact`.`user_id`
                          JOIN `contact_mode` ON `contact_mode`.`id` = `user_contact`.`mode_id`
                          WHERE `user`.`name` = %s AND `contact_mode`.`name` = %s''',
                       (username, mode))
        row = cursor.fetchone()
        return row[0] if row and row[0] else None
    finally:
        cursor.close()
        connection.close()


def get_email(username):
    """The user's email contact, or the username itself if it is an email
    address (as with oncall.auth.modules.iap)."""
    email = get_contact(username, 'email')
    if email:
        return email
    if '@' in username:
        return username
    return None
