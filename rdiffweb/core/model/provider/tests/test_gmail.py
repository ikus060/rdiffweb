# rdiffweb, A web interface to rdiff-backup repositories
# Copyright (C) 2026 Patrik Dufresne <patrik@ikus-soft.com>
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import rdiffweb.test
from rdiffweb.core.model import RepoObject, RepoProvider, UserObject
from rdiffweb.core.model.provider._gmail import GmailProvider


def create_repo(test, repopath, provider):
    user = UserObject.get_user(test.USERNAME)
    repo = RepoObject(user=user, repopath=repopath)
    repo.provider = RepoProvider(provider=provider)
    repo.add().commit()
    return repo


class GmailProviderTest(rdiffweb.test.WebCase):
    default_config = {
        'gmail-client-id': 'gmail-client-id',
        'gmail-client-secret': 'gmail-client-secret',
    }

    def test_auth_payload_uses_gmail_imap_oauth_mode(self):
        provider = GmailProvider()
        self.assertEqual('imap', provider.rdiffmount_type)
        self.assertEqual(('rdiffmount-imap',), provider.required_binaries)
        auth = provider.rdiffmount_auth_data(
            None,
            None,
            {
                'client_id': 'gmail-client-id',
                'client_secret': 'gmail-client-secret',
                'access_token': 'access-token',
                'refresh_token': 'refresh-token',
                'expires_at': 123456,
                'account': 'Mailbox <user@example.test>',
            },
            {},
        )
        self.assertEqual('google', auth['auth'])
        self.assertEqual('user@example.test', auth['username'])
        self.assertEqual('access-token', auth['access_token'])
        self.assertEqual('refresh-token', auth['refresh_token'])
        self.assertEqual(123456, auth['expires_at'])
        self.assertNotIn('server', auth)
        self.assertNotIn('port', auth)

    def test_provider_registration_and_mount_binary(self):
        repo = create_repo(self, 'gmail-provider', 'gmail')
        provider = repo.provider.get_provider()
        self.assertIsInstance(provider, GmailProvider)
        self.assertEqual('imap', provider.rdiffmount_type)
        self.assertEqual(('rdiffmount-imap',), provider.required_binaries)

    def test_authorization_url_uses_offline_gmail_imap_scope(self):
        params = parse_qs(
            urlsplit(
                GmailProvider().get_authorize_url({}, state='gmail-state', redirect_uri='https://example.test/callback')
            ).query
        )
        self.assertEqual('gmail-client-id', params['client_id'][0])
        self.assertIn('https://mail.google.com/', params['scope'][0])
        self.assertEqual('offline', params['access_type'][0])
        self.assertEqual('consent', params['prompt'][0])

    def test_auth_file_contains_gmail_auth_mode_and_oauth_tokens(self):
        provider = GmailProvider()
        with tempfile.TemporaryDirectory() as tempdir:
            source = Path(tempdir) / 'source'
            destination = Path(tempdir) / 'destination'
            source.mkdir()
            destination.mkdir()
            (destination / 'rdiff-backup-data').mkdir()
            auth = provider.rdiffmount_auth_data(
                source,
                destination,
                {
                    'client_id': 'gmail-client-id',
                    'client_secret': 'gmail-client-secret',
                    'access_token': 'access-token',
                    'refresh_token': 'refresh-token',
                    'expires_at': 123456,
                    'account': 'Mailbox <user@example.test>',
                },
                {},
            )
            self.assertEqual('google', auth['auth'])
            self.assertEqual('user@example.test', auth['username'])
            self.assertEqual('access-token', auth['access_token'])
            self.assertEqual('refresh-token', auth['refresh_token'])
            self.assertEqual(123456, auth['expires_at'])
            self.assertNotIn('server', auth)
            self.assertNotIn('port', auth)
