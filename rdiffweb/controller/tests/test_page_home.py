# rdiffweb, A web interface to rdiff-backup repositories
# Copyright (C) 2012-2025 rdiffweb contributors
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

import cherrypy

import rdiffweb.test
from rdiffweb.core.model import RepoObject, RepoProvider, UserObject


class TestPagehome(rdiffweb.test.WebCase):
    login = True

    def test_redirection_from_index(self):
        # Given an authenticated user
        # When querying the index
        self.getPage("/")
        # Then user get redirected to it's own home page.
        self.assertStatus(303)
        self.assertHeaderItemValue('Location', f'{self.baseurl}/home/{self.USERNAME}')

    def test_redirection_from_home(self):
        # Given an authenticated user
        # When querying the index
        self.getPage("/home/")
        self.assertStatus(303)
        # Then user get redirected to it's own home page.
        self.assertHeaderItemValue('Location', f'{self.baseurl}/home/{self.USERNAME}')

    def test_get_page(self):
        # Given an authenticated user
        # When querying the home page
        self.getPage(f"/home/{self.USERNAME}")
        # Then home page is return without error.
        self.assertStatus(200)
        self.assertInBody('My Repositories')

    def test_cloud_provider_selection_radio_widget(self):
        # Given an authenticated user viewing the home page
        # When the cloud backup form is rendered
        # TODO Instead we should run a test with selenium. Click "add" button. Select modal. Submit modal.
        self.getPage(f"/home/{self.USERNAME}")

        # Then the provider options use the radio-card widget
        self.assertStatus(200)
        self.assertInBody('name="provider"')
        self.assertInBody('value="gdrive"')
        self.assertInBody('type="radio"')
        self.assertInBody('<svg xmlns="http://www.w3.org/2000/svg"')
        self.assertInBody('class="rdw-icon"')
        self.assertInBody('Provider for Google Drive.')

    def test_cloud_provider_missing_dependencies_are_disabled(self):
        # Given the IMAP provider whose dependencies are checked on this system
        missing = RepoProvider.PROVIDERS['imap'].missing_dependencies()

        # When the cloud backup form is rendered
        self.getPage(f"/home/{self.USERNAME}")

        # Then the provider is always listed
        self.assertStatus(200)
        self.assertInBody('value="imap"')
        self.assertInBody('Mailbox (IMAP)')
        if missing:
            # Then an unavailable provider is disabled and explains what is missing
            self.assertInBody('Some dependencies are missing for this integration:')
            self.assertInBody(missing[0].replace('\'', '&#39;'))
            self.assertInBody('disabled')
        else:
            self.assertNotInBody('Some dependencies are missing for this integration')

    def test_create_cloud_repo_requires_encryption_key(self):
        # Given no encryption key is configured
        encryption_key = self.app.cfg.encryption_key
        self.app.cfg.encryption_key = None
        try:
            # When attempting to create a cloud repository
            self.getPage(
                f"/home/{self.USERNAME}",
                method='POST',
                body={'repopath': 'cloud-backup', 'provider': 'gdrive'},
            )
        finally:
            self.app.cfg.encryption_key = encryption_key

        # Then creation is rejected with the missing dependency
        self.assertStatus(200)
        self.assertInBody('encryption_key')
        self.assertIsNone(RepoObject.query.filter_by(repopath='cloud-backup').first())

    def test_create_cloud_repo(self):
        # Given google drive dependencies are available.
        if RepoProvider.PROVIDERS['gdrive'].missing_dependencies():
            self.skipTest('required Google Drive dependencies are missing')

        # When creating a repository with this provider
        self.getPage(
            f"/home/{self.USERNAME}",
            method='POST',
            body={'repopath': 'cloud-backup', 'provider': 'gdrive'},
        )

        # Then the repository is created.
        self.assertStatus(303)
        self.assertHeaderItemValue('Location', f'{self.baseurl}/settings/{self.USERNAME}/cloud-backup')
        repo = RepoObject.query.filter_by(userid=UserObject.get_user(self.USERNAME).id, repopath='cloud-backup').one()
        self.assertEqual('gdrive', repo.provider.provider)

    def test_create_cloud_repo_with_invalid_name(self):
        self.getPage(
            f"/home/{self.USERNAME}",
            method='POST',
            body={'repopath': 'invalid/name', 'provider': 'gdrive'},
        )

        self.assertStatus(200)
        self.assertInBody('Repository name must contain only letters, numbers, dashes (-), and dots (.)')
        self.assertIsNone(RepoObject.query.filter_by(repopath='invalid/name').first())

    def test_create_cloud_repo_with_duplicate_name(self):
        self.getPage(
            f"/home/{self.USERNAME}",
            method='POST',
            body={'repopath': 'testcases', 'provider': 'gdrive'},
        )

        self.assertStatus(200)
        self.assertInBody('A repository with this name already exists.')
        self.assertIsNone(RepoObject.query.filter_by(repopath='testcases').first().provider)

    def test_incomplete_cloud_repo_is_not_reported_healthy(self):
        # Given a repository whose cloud provider is not connected
        userobj = UserObject.get_user(self.USERNAME)
        repo = RepoObject(user=userobj, repopath='cloud-backup')
        repo.provider = RepoProvider(provider='gdrive')
        repo.add().commit()
        self.assertFalse(repo.provider.is_credentials_configured)

        # When viewing the repository overview
        self.getPage(f"/home/{self.USERNAME}")

        # Then it is shown as incomplete and needing attention
        self.assertStatus(200)
        self.assertInBody('Incomplete')
        self.assertInBody('1 needs attentions')
        self.assertInBody('Connect the cloud service before starting a backup.')
        self.assertInBody('id="rdw-btn-backup"')
        self.assertInBody('disabled')

    def test_with_broken_tree(self):
        # Given a user with invalid repo
        userobj = UserObject.get_user(self.USERNAME)
        RepoObject(user=userobj, repopath='testcases/broker-repo').add().commit()
        RepoObject(user=userobj, repopath='testcases/testcases').add().commit()
        # When querying the home page
        self.getPage(f"/home/{self.USERNAME}")
        # Then home page is return without error.
        self.assertStatus(200)
        self.assertInBody('My Repositories')
        # Then page include the broken repo
        self.assertInBody('testcases/broker-repo')

    def test_with_single_repo(self):
        """
        Verify if browsing '/home/' for a single repository is working.
        """
        # Change the user setting to match single repo.
        user = UserObject.get_user(self.USERNAME)
        user.user_root = os.path.join(self.testcases, 'testcases')
        user.refresh_repos()
        user.commit()
        self.assertEqual(['', 'broker-repo', 'testcases'], [r.name for r in user.repo_objs])
        # Check if listing locations is working
        self.getPage(f"/home/{self.USERNAME}")
        self.assertStatus('200 OK')
        self.assertInBody('testcases')

    def test_with_no_repo(self):
        """
        Verify if browsing '/home/' when user doesn'T have any repo.
        """
        # Given a user without repos
        user = UserObject.get_user(self.USERNAME)
        RepoObject.query.filter(RepoObject.user == user).delete()
        user.commit()
        self.assertEqual([], user.repo_objs)
        # Check if listing locations is working
        self.getPage(f"/home/{self.USERNAME}")
        self.assertStatus('200 OK')
        self.assertInBody('testcases')

    def test_refresh(self):
        # Given a user without repo
        user = UserObject.get_user(self.USERNAME)
        RepoObject.query.filter(RepoObject.user == user).delete()
        user.commit()
        # When refreshing the repos.
        self.getPage(f"/home/{self.USERNAME}/refresh", method='POST')
        # Then user is redirected to home page.
        self.assertStatus(303)
        self.assertHeaderItemValue('Location', f'{self.baseurl}/home/{self.USERNAME}')
        # Then page include refresh info
        self.getPage(f"/home/{self.USERNAME}")
        self.assertStatus(200)
        self.assertInBody('Repositories successfully updated')

    def test_with_diskusage(self):
        # Given a user with repos
        # When querying the home page
        # Then the page does not include disk usages analysis.
        self.assertNotInBody('History: +0 bytes')
        # When the diskusage job ran.
        cherrypy.disk_usage._disk_usage_job()
        # When querying the home page
        self.getPage(f"/home/{self.USERNAME}")
        self.assertStatus(200)
        # Then the page include disk usages analysis.
        self.assertInBody('History: +0 bytes')
