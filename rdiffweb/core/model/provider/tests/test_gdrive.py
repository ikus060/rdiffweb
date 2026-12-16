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

import json
import os
import shutil
import stat
import tempfile
from datetime import datetime
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import cherrypy
import requests
import responses

import rdiffweb.test
from rdiffweb.core.model import RepoObject, RepoProvider, UserObject
from rdiffweb.core.model.provider._gdrive import DriveForm, GoogleDriveProvider


def create_repo(test, repopath='provider-repo', provider='gdrive', credentials=None, config=None):
    user = UserObject.get_user(test.USERNAME)
    repo = RepoObject(user=user, repopath=repopath)
    repo.provider = RepoProvider(provider=provider, credentials=credentials or {}, config=config or {})
    repo.add().commit()
    return repo


class GoogleDriveProviderTest(rdiffweb.test.WebCase):
    default_config = {'gdrive-client-id': 'client-id', 'gdrive-client-secret': 'client-secret'}

    def test_oauth_client_credentials_accept_missing_stored_credentials(self):
        # Given globally configured OAuth credentials
        resolved_credentials = GoogleDriveProvider.get_client_id_and_secret(None)

        # When resolving credentials without stored values
        # Then global credentials are used
        self.assertEqual(('client-id', 'client-secret'), resolved_credentials)

    def test_authorize_url_contains_google_offline_scope_and_state(self):
        # Given a Google Drive provider with configured client credentials
        provider = GoogleDriveProvider()

        # When creating its authorization URL
        authorize_url = provider.get_authorize_url(
            {}, state='random-state', redirect_uri='https://example.test/callback'
        )
        params = parse_qs(urlsplit(authorize_url).query)

        # Then state, redirect, read-only scope, and offline consent are included
        self.assertEqual('random-state', params['state'][0])
        self.assertEqual('https://example.test/callback', params['redirect_uri'][0])
        self.assertEqual('client-id', params['client_id'][0])
        self.assertEqual('code', params['response_type'][0])
        self.assertIn('https://www.googleapis.com/auth/drive.readonly', params['scope'][0])
        self.assertEqual('offline', params['access_type'][0])
        self.assertEqual('consent', params['prompt'][0])

    def test_token_request_sends_client_credentials_and_identity(self):
        # Given a successful Google token response
        provider = GoogleDriveProvider()
        with responses.RequestsMock() as mock_responses:
            mock_responses.add(
                responses.POST,
                provider.oauth_token_endpoint,
                json={
                    'access_token': 'access-token',
                    'refresh_token': 'refresh-token',
                    'expires_in': 3600,
                },
                status=200,
            )
            mock_responses.add(
                responses.GET,
                provider.oauth_userinfo_endpoint,
                json={'name': 'Test User', 'email': 'user@example.test'},
                status=200,
            )

            # When exchanging the authorization code
            updates = provider._token_request({}, {'grant_type': 'authorization_code', 'code': 'auth-code'})

        # Then token data is normalized and account identity is included
        self.assertEqual('access-token', updates['access_token'])
        self.assertEqual('refresh-token', updates['refresh_token'])
        self.assertEqual('Test User <user@example.test>', updates['account'])

    def test_access_token_refreshes_expiring_credentials_and_preserves_refresh_token(self):
        # Given credentials that are about to expire
        provider = GoogleDriveProvider()
        credentials = {
            'access_token': 'old-token',
            'refresh_token': 'refresh-token',
            'client_id': 'client-id',
            'client_secret': 'client-secret',
            'expires_at': 0,
        }
        with responses.RequestsMock() as mock_responses:
            mock_responses.add(
                responses.POST,
                provider.oauth_token_endpoint,
                json={'access_token': 'new-token', 'expires_in': 3600},
                status=200,
            )
            mock_responses.add(
                responses.GET,
                provider.oauth_userinfo_endpoint,
                json={'email': 'user@example.test'},
                status=200,
            )

            # When requesting an access token
            access_token = provider.get_access_token(credentials)

        # Then the token is refreshed without replacing the refresh token
        self.assertEqual('new-token', access_token)
        self.assertEqual('refresh-token', credentials['refresh_token'])

    def test_access_token_requires_refresh_token_when_expired(self):
        # Given an expired access token without a refresh token
        provider = GoogleDriveProvider()

        # When requesting an access token
        with self.assertRaisesRegex(ValueError, 'cannot be refreshed'):
            provider.get_access_token({'access_token': 'expired-token', 'expires_at': 0})

    def test_get_team_drive(self):
        # Given two pages of Team Drives from the Drive API
        credentials = {'access_token': 'access-token', 'expires_at': datetime.max.isoformat()}
        with responses.RequestsMock() as mock_responses:
            mock_responses.add(
                responses.GET,
                'https://www.googleapis.com/drive/v3/drives',
                json={
                    'drives': [
                        {'id': 'drive-id', 'name': 'Team Drive'},
                        {'id': 'missing-name'},
                        {'name': 'missing-id'},
                    ],
                    'nextPageToken': 'next-page',
                },
                status=200,
            )
            mock_responses.add(
                responses.GET,
                'https://www.googleapis.com/drive/v3/drives',
                json={'drives': [{'id': 'second-id', 'name': 'Second Drive'}]},
                status=200,
            )

            # When retrieving all Team Drive pages
            team_drives = GoogleDriveProvider().get_team_drive(credentials)

        # Then only complete Team Drive records are returned
        self.assertEqual([('drive-id', 'Team Drive'), ('second-id', 'Second Drive')], team_drives)

    def test_get_team_drive_request_failure(self):
        # Given the Team Drive API request times out
        with responses.RequestsMock() as mock_responses:
            mock_responses.add(
                responses.GET,
                'https://www.googleapis.com/drive/v3/drives',
                body=requests.exceptions.Timeout(),
            )

            # When loading Team Drives
            team_drives = GoogleDriveProvider().get_team_drive(
                {'access_token': 'access-token', 'expires_at': datetime.max.isoformat()}
            )

        # Then the provider returns an empty list
        self.assertEqual([], team_drives)

    def test_drive_form_populates_team_drive_choices_after_connection(self):
        # Given a connected provider with accessible Team Drives
        repo = create_repo(
            self,
            repopath='drive-team-drives',
            credentials={'access_token': 'token', 'expires_at': datetime.max.isoformat()},
        )
        with responses.RequestsMock() as mock_responses:
            mock_responses.add(
                responses.GET,
                'https://www.googleapis.com/drive/v3/drives',
                json={'drives': [{'id': 'team-id', 'name': 'Team'}]},
                status=200,
            )

            # When initializing provider settings
            form = DriveForm(formdata=None, obj=repo.provider)

        # Then available Team Drives populate the selector
        self.assertEqual([('team-id', 'Team')], form.team_drive.choices)

    def test_drive_form_rejects_unavailable_team_drive(self):
        # Given a selected Team Drive that is not in the available choices
        repo = create_repo(
            self,
            repopath='drive-invalid-team',
            credentials={'access_token': 'token', 'expires_at': datetime.max.isoformat()},
        )
        with responses.RequestsMock() as mock_responses:
            mock_responses.add(
                responses.GET,
                'https://www.googleapis.com/drive/v3/drives',
                json={'drives': [{'id': 'valid-id', 'name': 'Team Drive'}]},
                status=200,
            )
            form = DriveForm(formdata=None, obj=repo.provider)
            form.drive_type.data = 'team'
            form.team_drive.data = 'invalid-id'

            # When validating the Drive form
            self.assertFalse(form.validate())

        # Then the invalid Team Drive is rejected
        self.assertIn('Select a valid Team Drive.', str(form.errors['drive_type'][0]))

    def test_rdiffmount_args_rejects_team_drive_without_selection(self):
        # Given Team Drive mode without a selected drive
        provider = GoogleDriveProvider()

        # When creating cloudfs configuration
        with tempfile.TemporaryDirectory() as tempdir:
            root = Path(tempdir)
            source = root / 'source'
            destination = root / 'destination'
            source.mkdir()
            destination.mkdir()
            (destination / 'rdiff-backup-data').mkdir()
            with self.assertRaisesRegex(ValueError, 'a Team Drive must be selected'):
                provider.rdiffmount_args(source, destination, {'access_token': 'access-token'}, {'drive_type': 'team'})

    def test_rdiffmount_args_rejects_invalid_drive_type(self):
        # Given an unsupported Drive type
        provider = GoogleDriveProvider()

        # When creating cloudfs configuration
        with tempfile.TemporaryDirectory() as tempdir:
            root = Path(tempdir)
            source = root / 'source'
            destination = root / 'destination'
            source.mkdir()
            destination.mkdir()
            (destination / 'rdiff-backup-data').mkdir()
            with self.assertRaisesRegex(ValueError, 'invalid Google Drive type'):
                provider.rdiffmount_args(
                    source, destination, {'access_token': 'access-token'}, {'drive_type': 'unexpected'}
                )

    def test_rdiffmount_args(self):
        # Given valid credentials and a selected Team Drive
        credentials = {
            'access_token': 'access-token',
            'refresh_token': 'refresh-token',
            'expires_at': 1793968200,
        }
        provider = GoogleDriveProvider()

        # When generating cloudfs command-line arguments
        with tempfile.TemporaryDirectory() as tempdir:
            root = Path(tempdir)
            source = root / 'source'
            destination = root / 'destination'
            source.mkdir()
            destination.mkdir()
            (destination / 'rdiff-backup-data').mkdir()
            args = provider.rdiffmount_args(
                source, destination, credentials, {'drive_type': 'team', 'team_drive': 'team-drive-id'}
            )

            # Then arguments configure the staged cache and logs, and select the Team Drive
            self.assertEqual(source.parent / 'provider.log', args[1])
            self.assertEqual(str(source.parent / 'rdiffmount-cache'), args[5])
            self.assertIn('--team-drive-id', args)
            self.assertEqual('team-drive-id', args[args.index('--team-drive-id') + 1])
            auth_file = Path(args[args.index('--auth-file') + 1])
            self.assertEqual(source.parent, auth_file.parent)
            self.assertEqual(0o600, stat.S_IMODE(auth_file.stat().st_mode))
            self.assertEqual(
                {
                    'client_id': 'client-id',
                    'client_secret': 'client-secret',
                    'access_token': 'access-token',
                    'refresh_token': 'refresh-token',
                    'expires_at': 1793968200,
                    'scopes': list(GoogleDriveProvider.oauth_scopes),
                },
                json.loads(auth_file.read_text()),
            )

    def test_rdiffmount_args_uses_repository_cache_for_subsequent_backup(self):
        # Given a repository that already has a mirror
        provider = GoogleDriveProvider()
        with tempfile.TemporaryDirectory() as tempdir:
            root = Path(tempdir)
            source = root / 'source'
            destination = root / 'destination'
            source.mkdir()
            (destination / 'rdiff-backup-data').mkdir(parents=True)
            (destination / 'rdiff-backup-data' / 'current_mirror.2026-01-01T00:00:00+00:00.data').touch()

            # When generating cloudfs command-line arguments
            args = provider.rdiffmount_args(source, destination, {'access_token': 'access-token'}, {'drive_type': 'my'})

            # Then the cache stays in place inside rdiff-backup-data
            self.assertEqual(str(destination / 'rdiff-backup-data' / 'rdiffmount-cache'), args[5])
            self.assertTrue((destination / 'rdiff-backup-data' / 'rdiffmount-cache').is_dir())
            self.assertFalse((source.parent / 'rdiffmount-cache').exists())

    def test_rdiffmount_args_restores_cache_after_initial_backup(self):
        # Given an initial backup where the cache is staged in the workdir
        provider = GoogleDriveProvider()
        with tempfile.TemporaryDirectory() as tempdir:
            root = Path(tempdir)
            source = root / 'source'
            destination = root / 'destination'
            source.mkdir()
            destination.mkdir()
            (destination / 'rdiff-backup-data').mkdir()
            args = provider.rdiffmount_args(source, destination, {'access_token': 'access-token'}, {'drive_type': 'my'})
            (Path(args[5]) / 'cached-document').write_text('cached')

            # When rdiff-backup wipes rdiff-backup-data and the cleanups run
            shutil.rmtree(destination / 'rdiff-backup-data')
            provider.do_cleanups()

            # Then the cache is moved back into rdiff-backup-data
            repo_cache = destination / 'rdiff-backup-data' / 'rdiffmount-cache'
            self.assertEqual('cached', (repo_cache / 'cached-document').read_text())
            self.assertFalse((source.parent / 'rdiffmount-cache').exists())

    def test_rdiffmount_auth_file_uses_repository_path_during_backup(self):
        # Given a repository with an existing backup mirror
        provider = GoogleDriveProvider()
        with tempfile.TemporaryDirectory() as tempdir:
            root = Path(tempdir)
            source = root / 'source'
            destination = root / 'destination'
            source.mkdir()
            data_dir = destination / 'rdiff-backup-data'
            data_dir.mkdir(parents=True)
            (data_dir / 'current_mirror.2026-01-01T00:00:00+00:00.data').touch()

            # When generating mount arguments for another backup
            args = provider.rdiffmount_args(
                source,
                destination,
                {'access_token': 'access', 'refresh_token': 'refresh', 'expires_at': 1234},
                {'drive_type': 'my'},
            )

            # Then auth state is stored in the repository during an established backup
            auth_file = Path(args[args.index('--auth-file') + 1])
            self.assertEqual(data_dir / 'rdiffmount-auth.json', auth_file)
            self.assertEqual(0o600, stat.S_IMODE(auth_file.stat().st_mode))
            auth = json.loads(auth_file.read_text())
            self.assertEqual(list(GoogleDriveProvider.oauth_scopes), auth['scopes'])
            self.assertEqual(1234, auth['expires_at'])
            self.assertEqual('refresh', auth['refresh_token'])

    def test_rdiffmount_auth_file_is_removed_after_initial_backup(self):
        # Given a new repository whose data directory is cleared during initial backup
        provider = GoogleDriveProvider()
        with tempfile.TemporaryDirectory() as tempdir:
            root = Path(tempdir)
            source = root / 'source'
            destination = root / 'destination'
            source.mkdir()
            destination.mkdir()
            (destination / 'rdiff-backup-data').mkdir()

            # When generating auth-file args and finalizing after rdiff-backup clears its data dir
            args = provider.rdiffmount_args(
                source,
                destination,
                {'access_token': 'access', 'refresh_token': 'refresh', 'expires_at': 1234},
                {'drive_type': 'my'},
            )
            staged_auth = Path(args[args.index('--auth-file') + 1])
            self.assertEqual(source.parent, staged_auth.parent)
            self.assertTrue(staged_auth.exists())
            shutil.rmtree(destination / 'rdiff-backup-data')
            provider.do_cleanups()

            # Then initial-backup auth material is deleted after cleanup
            self.assertFalse(staged_auth.exists())
            self.assertFalse((destination / 'rdiff-backup-data' / 'rdiffmount-auth.json').exists())

    def test_persist_auth_data_merges_rotated_token_transactionally(self):
        # Given a repository and auth file containing a rotated token
        repo = create_repo(
            self,
            repopath='drive-token-sync',
            credentials={'access_token': 'old-access', 'refresh_token': 'old-refresh', 'account': 'Google user'},
        )
        provider = GoogleDriveProvider()
        repo_id = repo.provider.repoid
        with tempfile.TemporaryDirectory() as tempdir:
            auth_file = Path(tempdir) / 'auth.json'
            auth_file.write_text(
                json.dumps(
                    {
                        'provider': 'gdrive',
                        'access_token': 'new-access',
                        'refresh_token': 'new-refresh',
                        'expires_at': 9876,
                        'client_secret': 'not-updated',
                    }
                )
            )

            # When syncing token values to the database
            provider._persist_auth_data(repo_id, auth_file)
            from rdiffweb.core.model import RepoProvider

            cherrypy.db.clear_sessions()
            saved_credentials = RepoProvider.query.filter_by(repoid=repo_id).one().credentials

        # Then only token state is merged and the updated refresh token is persisted
        self.assertEqual('new-access', saved_credentials['access_token'])
        self.assertEqual('new-refresh', saved_credentials['refresh_token'])
        self.assertEqual(9876, saved_credentials['expires_at'])
        self.assertEqual('Google user', saved_credentials['account'])
        self.assertNotIn('client_secret', saved_credentials)

    def test_auth_file_is_synced_when_backup_fails(self):
        # Given a configured provider with an existing mirror
        repo = create_repo(
            self,
            repopath='drive-failed-token-sync',
            credentials={
                'client_id': 'client-id',
                'client_secret': 'client-secret',
                'access_token': 'access',
                'refresh_token': 'old-refresh',
                'expires_at': 0,
            },
        )
        data_dir = Path(os.fsdecode(repo.full_path)) / 'rdiff-backup-data'
        data_dir.mkdir(parents=True, exist_ok=True)
        (data_dir / 'current_mirror.2026-01-01T00:00:00+00:00.data').touch()
        repo_id = repo.provider.repoid
        provider = GoogleDriveProvider()

        def fail_after_rotation(source, destination, credentials, config, backup_log, provider_log):
            args = provider.rdiffmount_args(source, destination, credentials, config)
            auth_path = Path(args[args.index('--auth-file') + 1])
            auth_data = json.loads(auth_path.read_text())
            auth_data['refresh_token'] = 'new-refresh'
            auth_path.write_text(json.dumps(auth_data))
            raise RuntimeError('simulated backup failure')

        # When the backup fails after the mount updates its auth file
        with mock.patch.object(provider, '_prepare_backup', side_effect=fail_after_rotation):
            with self.assertRaisesRegex(RuntimeError, 'simulated backup failure'):
                provider.start_backup(repo)

        # Then the cleanup callback still stores the rotated token
        from rdiffweb.core.model import RepoProvider

        cherrypy.db.clear_sessions()
        saved = RepoProvider.query.filter_by(repoid=repo_id).one().credentials
        self.assertEqual('new-refresh', saved['refresh_token'])

    def test_existing_auth_file_recovers_rotated_token_when_building_mount_args(self):
        # Given a repository whose persistent auth file contains a token rotation
        repo = create_repo(
            self,
            repopath='drive-interrupted-token-sync',
            credentials={'access_token': 'old-access', 'refresh_token': 'old-refresh'},
        )
        repo_id = repo.provider.repoid
        data_dir = Path(os.fsdecode(repo.full_path)) / 'rdiff-backup-data'
        data_dir.mkdir(parents=True, exist_ok=True)
        (data_dir / 'current_mirror.2026-01-01T00:00:00+00:00.data').touch()
        auth_path = data_dir / 'rdiffmount-auth.json'
        auth_path.write_text(json.dumps({'access_token': 'recovered-access', 'refresh_token': 'recovered-refresh'}))
        provider = GoogleDriveProvider()
        provider._repo_provider = repo.provider
        credentials = dict(repo.provider.credentials)

        # When the next backup prepares mount arguments
        with tempfile.TemporaryDirectory() as tempdir:
            source = Path(tempdir) / 'source'
            source.mkdir()
            provider.rdiffmount_args(source, Path(os.fsdecode(repo.full_path)), credentials, {'drive_type': 'my'})

        # Then the previous run's rotated token is reused and persisted
        self.assertEqual('recovered-access', credentials['access_token'])
        self.assertEqual('recovered-refresh', credentials['refresh_token'])
        provider.do_cleanups()
        cherrypy.db.clear_sessions()
        saved = RepoProvider.query.filter_by(repoid=repo_id).one().credentials
        self.assertEqual('recovered-access', saved['access_token'])
        self.assertEqual('recovered-refresh', saved['refresh_token'])
