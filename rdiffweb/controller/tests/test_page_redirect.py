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

import os
import time
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import responses

import rdiffweb.test
from rdiffweb.core.model import RepoObject, RepoProvider, SessionObject, UserObject
from rdiffweb.core.model.provider._oauth import PROVIDER_STATE, PROVIDER_STATE_EXPIRES


class RedirectPageTest(rdiffweb.test.WebCase):
    login = True

    def _create_repo(self, username='admin', repopath='cloud'):
        user = UserObject.get_user(username)
        repo = RepoObject(user=user, repopath=repopath)
        repo.provider = RepoProvider(provider='gdrive')
        repo.provider.credentials = {'client_id': 'client-id', 'client_secret': 'client-secret'}
        repo.add().commit()
        return repo

    def _connect_repo(self, repo):
        self.getPage(
            f'/settings/{repo.user.username}/{repo.repopath}?action=connect',
            method='POST',
            body={'client_id': 'client-id', 'client_secret': 'client-secret'},
        )
        self.assertStatus(303)
        self.assertIn('state=', self.assertHeader('Location'))
        return parse_qs(urlsplit(self.assertHeader('Location')).query)['state'][0]

    def _session(self):
        return SessionObject.query.filter(SessionObject.session_id == self.session_id).one()

    def test_callback_logs_escaped_bounded_oauth_error_details(self):
        # Given provider diagnostics containing forged log lines and excess length
        description = 'provider failed\nERROR forged entry ' + ('x' * 600)
        query = urlencode({'error': 'access_denied\nFORGED', 'error_description': description})

        # When the OAuth callback rejects the provider error
        with self.assertLogs('rdiffweb.controller.page_redirect', level='WARNING') as captured:
            self.getPage(f'/redirect?{query}')

        # Then useful diagnostic text is retained, but control characters are quoted
        self.assertStatus(400)
        self.assertEqual(1, len(captured.records))
        message = captured.records[0].getMessage()
        self.assertIn('access_denied\\nFORGED', message)
        self.assertIn('provider failed\\nERROR forged entry', message)
        self.assertNotIn('\nERROR forged entry', message)
        self.assertLessEqual(len(message), 128 + 512 + 100)

    def test_callback_consumes_state_on_invalid_state(self):
        # Given a repository connected through the settings page
        repo = self._create_repo()
        self._connect_repo(repo)

        # When the callback receives an unrecognized state
        self.getPage('/redirect?code=auth-code&state=wrong-state')

        # Then the request is rejected and the saved state is consumed
        self.assertStatus(400)
        session = self._session()
        self.assertNotIn(PROVIDER_STATE, session.data)
        self.assertNotIn(PROVIDER_STATE_EXPIRES, session.data)

    def test_callback_exchanges_and_saves_credentials(self):
        # Given a repository connected through the settings page
        repo = self._create_repo()
        state = self._connect_repo(repo)
        # Given a state auth-file from previous run.
        stale_auth_file = Path(os.fsdecode(repo.full_path)) / 'rdiff-backup-data' / 'rdiffmount-auth.json'
        stale_auth_file.parent.mkdir(parents=True, exist_ok=True)
        stale_auth_file.write_text('{"refresh_token": "revoked-old-token"}')

        # When Google exchanges the authorization code and returns the account identity
        with responses.RequestsMock() as mock_responses:
            mock_responses.add(
                responses.POST,
                'https://oauth2.googleapis.com/token',
                json={
                    'access_token': 'access-token',
                    'token_type': 'Bearer',
                    'expires_in': 3600,
                    'refresh_token': 'refresh-token',
                },
                status=200,
            )
            mock_responses.add(
                responses.GET,
                'https://openidconnect.googleapis.com/v1/userinfo',
                json={'name': 'User', 'email': 'user@example.test'},
                status=200,
            )
            self.getPage(f'/redirect?code=auth-code&state={state}')

        # Then credentials are saved and the user is redirected to repository settings
        self.assertStatus(303)
        self.assertHeaderItemValue('Location', f'{self.baseurl}/settings/admin/cloud')
        repo.expire()
        self.assertEqual('access-token', repo.provider.credentials['access_token'])
        self.assertEqual('refresh-token', repo.provider.credentials['refresh_token'])
        self.assertEqual('User <user@example.test>', repo.provider.credentials['account'])
        self.assertNotIn(PROVIDER_STATE, self._session().data)
        # Then auth-file get deleted.
        self.assertFalse(stale_auth_file.exists())

        # When opening the settings page
        self.getPage('/settings/admin/cloud')

        # Then the successful connection is reported
        self.assertInBody('Cloud service connected successfully.')

    def test_callback_allows_admin_for_other_user_repository(self):
        # Given another user's repository connected by an administrator
        user = UserObject.add_user('anotheruser', 'password')
        user.user_root = self.testcases
        user.refresh_repos()
        user.commit()
        repo = self._create_repo(username='anotheruser', repopath='cloud')
        state = self._connect_repo(repo)

        # When Google exchanges the authorization code for credentials
        with responses.RequestsMock() as mock_responses:
            mock_responses.add(
                responses.POST,
                'https://oauth2.googleapis.com/token',
                json={'access_token': 'access-token'},
                status=200,
            )
            mock_responses.add(
                responses.GET,
                'https://openidconnect.googleapis.com/v1/userinfo',
                json={'email': 'user@example.test'},
                status=200,
            )
            self.getPage(f'/redirect?code=auth-code&state={state}')

        # Then the callback redirects to that user's repository and saves credentials
        self.assertStatus(303)
        self.assertHeaderItemValue('Location', f'{self.baseurl}/settings/anotheruser/cloud')
        repo.expire()
        self.assertEqual('access-token', repo.provider.credentials['access_token'])

    def test_callback_rejects_expired_state(self):
        # Given a repository connected through the settings page with expired state
        repo = self._create_repo()
        state = self._connect_repo(repo)
        session = self._session()
        session.data = {**session.data, PROVIDER_STATE_EXPIRES: time.time() - 1}
        session.commit()

        # When the callback receives the expired state
        self.getPage(f'/redirect?code=auth-code&state={state}')

        # Then the request is rejected and the saved state is consumed
        self.assertStatus(400)
        self.assertNotIn(PROVIDER_STATE, self._session().data)
        self.assertNotIn(PROVIDER_STATE_EXPIRES, self._session().data)
