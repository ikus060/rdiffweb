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

import responses

import rdiffweb.test
from rdiffweb.core.model import RepoObject, RepoProvider, UserObject
from rdiffweb.core.model.provider._outlook import OutlookProvider


def create_repo(test, repopath, provider):
    user = UserObject.get_user(test.USERNAME)
    repo = RepoObject(user=user, repopath=repopath)
    repo.provider = RepoProvider(provider=provider)
    repo.add().commit()
    return repo


class OutlookProviderTest(rdiffweb.test.WebCase):
    default_config = {'outlook-client-id': 'outlook-client-id', 'outlook-client-secret': 'outlook-client-secret'}

    def test_auth_payload_uses_outlook_imap_oauth_mode(self):
        provider = OutlookProvider()
        self.assertEqual('imap', provider.rdiffmount_type)
        self.assertEqual(('rdiffmount-imap',), provider.required_binaries)
        auth = provider.rdiffmount_auth_data(
            None,
            None,
            {
                'client_id': 'outlook-client-id',
                'client_secret': 'outlook-client-secret',
                'access_token': 'access-token',
                'refresh_token': 'refresh-token',
                'expires_at': 123456,
                'account': 'Mailbox <user@example.test>',
            },
            {},
        )
        self.assertEqual('outlook', auth['auth'])
        self.assertEqual('user@example.test', auth['username'])
        self.assertEqual('access-token', auth['access_token'])
        self.assertEqual('refresh-token', auth['refresh_token'])
        self.assertEqual(123456, auth['expires_at'])
        self.assertNotIn('server', auth)
        self.assertNotIn('port', auth)

    def test_provider_registration_and_mount_binary(self):
        provider = create_repo(self, 'outlook-provider', 'outlook').provider.get_provider()
        self.assertIsInstance(provider, OutlookProvider)
        self.assertEqual('imap', provider.rdiffmount_type)
        self.assertEqual(('rdiffmount-imap',), provider.required_binaries)

    def test_authorization_url_uses_offline_imap_scope(self):
        params = parse_qs(
            urlsplit(
                OutlookProvider().get_authorize_url(
                    {}, state='outlook-state', redirect_uri='https://example.test/callback'
                )
            ).query
        )
        self.assertEqual('outlook-client-id', params['client_id'][0])
        self.assertIn('offline_access', params['scope'][0])
        self.assertIn('https://outlook.office.com/IMAP.AccessAsUser.All', params['scope'][0])

    def test_identity_uses_preferred_username(self):
        identity = OutlookProvider().fetch_identity(
            {},
            {
                'access_token': 'access-token',
                'id_token': 'header.eyJwcmVmZXJyZWRfdXNlcm5hbWUiOiJ1c2VyQGV4YW1wbGUudGVzdCJ9.signature',
            },
        )
        self.assertEqual('user@example.test', identity)

    def test_auth_file_contains_outlook_auth_mode_and_oauth_tokens(self):
        provider = OutlookProvider()
        with tempfile.TemporaryDirectory() as tempdir:
            source, destination = Path(tempdir) / 'source', Path(tempdir) / 'destination'
            source.mkdir()
            destination.mkdir()
            (destination / 'rdiff-backup-data').mkdir()
            auth = provider.rdiffmount_auth_data(
                source,
                destination,
                {
                    'client_id': 'outlook-client-id',
                    'client_secret': 'outlook-client-secret',
                    'access_token': 'access-token',
                    'refresh_token': 'refresh-token',
                    'expires_at': 123456,
                    'account': 'Mailbox <user@example.test>',
                },
                {},
            )
            self.assertEqual('outlook', auth['auth'])
            self.assertEqual('user@example.test', auth['username'])
            self.assertEqual('access-token', auth['access_token'])
            self.assertEqual('refresh-token', auth['refresh_token'])
            self.assertEqual(123456, auth['expires_at'])
            self.assertNotIn('server', auth)
            self.assertNotIn('port', auth)

    def test_refresh_token_rotation_is_preserved_by_common_oauth_mixin(self):
        provider = OutlookProvider()
        credentials = {
            'client_id': 'outlook-client-id',
            'client_secret': 'outlook-client-secret',
            'access_token': 'old-access',
            'refresh_token': 'old-refresh',
            'expires_at': 0,
        }
        with responses.RequestsMock() as mocked:
            mocked.add(
                responses.POST,
                provider.oauth_token_endpoint,
                json={'access_token': 'new-access', 'refresh_token': 'new-refresh', 'expires_in': 3600},
                status=200,
            )
            mocked.add(
                responses.GET,
                provider.oauth_userinfo_endpoint,
                json={'preferred_username': 'user@example.test'},
                status=200,
            )
            token = provider.get_access_token(credentials)

        self.assertEqual('new-access', token)
        self.assertEqual('new-refresh', credentials['refresh_token'])
