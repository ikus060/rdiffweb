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
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import rdiffweb.test
from rdiffweb.core.model import RepoObject, RepoProvider, UserObject
from rdiffweb.core.model.provider._onedrive import OneDriveForm, OneDriveProvider


def create_repo(test, repopath='onedrive-provider', credentials=None, config=None):
    user = UserObject.get_user(test.USERNAME)
    repo = RepoObject(user=user, repopath=repopath)
    repo.provider = RepoProvider(provider='onedrive', credentials=credentials or {}, config=config or {})
    repo.add().commit()
    return repo


class OneDriveProviderTest(rdiffweb.test.WebCase):
    default_config = {'onedrive-client-id': 'client-id', 'onedrive-client-secret': 'client-secret'}

    def test_authorize_url_includes_read_only_graph_scopes(self):
        # Given a OneDrive provider with configured OAuth client credentials
        provider = OneDriveProvider()

        # When creating the authorization URL
        url = provider.get_authorize_url({}, state='state', redirect_uri='https://example.test/callback')
        params = parse_qs(urlsplit(url).query)

        # Then it requests OneDrive read access by default
        self.assertIn('Files.Read', params['scope'][0])
        self.assertNotIn('Sites.Read.All', params['scope'][0])
        self.assertIn('offline_access', params['scope'][0])
        self.assertEqual('common', urlsplit(url).path.split('/')[1])

        # When a work or school account connects
        work_url = provider.get_authorize_url(
            {'account_type': 'work'}, state='state', redirect_uri='https://example.test/callback'
        )
        # Then consent includes the SharePoint read permission
        self.assertIn('Sites.Read.All', parse_qs(urlsplit(work_url).query)['scope'][0])

    def test_config_form_validates_sharepoint_site_and_library(self):
        # Given the SharePoint text fields
        repo = create_repo(self, repopath='onedrive-site-form')
        form = OneDriveForm(formdata=None, obj=repo.provider)

        # When the site format is invalid
        form.site.data = 'contoso.sharepoint.com:sites/team'
        self.assertFalse(form.validate())

        # Then hostname:/path is required
        self.assertIn('Enter a SharePoint site as hostname:/path.', str(form.errors['site'][0]))

        # When a library is provided without a site
        form = OneDriveForm(formdata=None, obj=repo.provider)
        form.library.data = 'Documents'
        self.assertFalse(form.validate())

        # Then the site is required
        self.assertIn('A SharePoint site is required', str(form.errors['library'][0]))

    def test_rdiffmount_args_supports_personal_onedrive_defaults(self):
        # Given a personal OneDrive provider and an existing backup mirror
        provider = OneDriveProvider()
        with tempfile.TemporaryDirectory() as tempdir:
            root = Path(tempdir)
            source = root / 'source'
            destination = root / 'destination'
            source.mkdir()
            data_dir = destination / 'rdiff-backup-data'
            data_dir.mkdir(parents=True)
            (data_dir / 'current_mirror.test').touch()

            # When generating mount arguments
            args = provider.rdiffmount_args(source, destination, {'access_token': 'token'}, {})

            # Then standard OneDrive auth is used
            self.assertNotIn('--site', args)
            self.assertNotIn('--library', args)
            auth_file = Path(args[args.index('--auth-file') + 1])
            auth_data = json.loads(auth_file.read_text())
            self.assertEqual('outlook', auth_data['auth'])
            self.assertEqual('client-id', auth_data['client_id'])
            self.assertEqual('client-secret', auth_data['client_secret'])

    def test_rdiffmount_args_selects_sharepoint_site_and_library(self):
        # Given a work account config selecting a SharePoint site and library
        provider = OneDriveProvider()
        config = {
            'site': 'contoso.sharepoint.com:/sites/team',
            'library': 'Archives',
        }
        credentials = {
            'access_token': 'token',
            'account': 'Test User <user@example.test>',
            'account_type': 'work',
        }
        with tempfile.TemporaryDirectory() as tempdir:
            root = Path(tempdir)
            source = root / 'source'
            destination = root / 'destination'
            source.mkdir()
            data_dir = destination / 'rdiff-backup-data'
            data_dir.mkdir(parents=True)
            (data_dir / 'current_mirror.test').touch()

            # When generating mount arguments
            args = provider.rdiffmount_args(source, destination, credentials, config)

            # Then the mount selects the specified site and library
            self.assertEqual(config['site'], args[args.index('--site') + 1])
            self.assertEqual(config['library'], args[args.index('--library') + 1])
            auth_file = Path(args[args.index('--auth-file') + 1])
            auth_data = json.loads(auth_file.read_text())
            self.assertEqual('microsoft365', auth_data['auth'])
            self.assertEqual('user@example.test', auth_data['username'])
