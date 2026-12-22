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
from base64 import b64encode
from unittest.mock import ANY, patch

import cherrypy
from parameterized import parameterized
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import Select, WebDriverWait

import rdiffweb.test
from rdiffweb.core.model import RepoObject, RepoProvider, UserObject


class BackupRedirectTest(rdiffweb.test.WebCase):
    login = True

    def _backup_url(self, username, repo_path):
        # Keep path separators in repository paths while quoting other URL-special characters.
        return f"/backup/{username}/{repo_path}"

    def test_backup_page_redirects_to_safe_url(self):
        # Given a repository whose cloud provider is connected
        userobj = UserObject.get_user(self.USERNAME)
        repo = RepoObject(user=userobj, repopath='cloud-backup')
        repo.provider = RepoProvider(provider='gdrive')
        repo.provider.credentials = {'access_token': 'token', 'client_id': 'id', 'client_secret': 'secret'}
        repo.add().commit()
        self.assertTrue(repo.provider.is_credentials_configured)

        # When trying to schedule a backup with invalid redirect.
        self.getPage(self._backup_url(self.USERNAME, 'cloud-backup') + '?redirect=%2Fhome%2Fadmin', method='POST')

        # Then user is redirected.
        self.assertStatus(303)
        self.assertHeaderItemValue('Location', self.baseurl + '/home/admin')

    def test_backup_page_falls_back_from_external_url(self):
        # Given a repository whose cloud provider is not connected
        userobj = UserObject.get_user(self.USERNAME)
        repo = RepoObject(user=userobj, repopath='cloud-backup')
        repo.provider = RepoProvider(provider='gdrive')
        repo.add().commit()
        self.assertFalse(repo.provider.is_credentials_configured)

        # When trying to schedule a backup with invalid redirect.
        self.getPage(
            self._backup_url(self.USERNAME, 'cloud-backup') + '?redirect=https%3A%2F%2Fevil.example', method='POST'
        )

        # Then an error is raised.
        self.assertStatus(405)
        self.assertInBody('Invalid redirect URL.')


class SettingsTest(rdiffweb.test.WebCase):
    login = True
    default_config = {'gdrive-client-id': 'test-client-id', 'gdrive-client-secret': 'test-client-secret'}

    def test_page(self):
        self.getPage("/settings/" + self.USERNAME + "/" + self.REPO)
        self.assertInBody("Inactivity Period")
        self.assertStatus(200)

    def test_cloud_repo_settings_selenium(self):
        # Given a cloud repository with no connection yet
        user = UserObject.get_user(self.USERNAME)
        repo = RepoObject(user=user, repopath='cloud-browser')
        repo.provider = RepoProvider(provider='gdrive')
        repo.add().commit()

        with self.selenium() as driver:
            # When opening settings and the connect modal
            driver.get(f'{self.baseurl}/settings/{self.USERNAME}/cloud-browser')
            self.assertIn('Connect your Google Drive', driver.page_source)
            self.assertIn('Minarca requests read-only access to your files and shared drives.', driver.page_source)
            connect_button = driver.find_element('css selector', '#open-connect-btn')
            ActionChains(driver).scroll_to_element(connect_button).perform()
            connect_button.click()
            modal = driver.find_element('css selector', '#rdw-provider-connect-modal')
            self.assertIn('Continue to Google Drive', modal.text)
            self.assertNotIn('Client ID', modal.text)
            self.assertNotIn('Client Secret', modal.text)
            close_button = driver.find_element('css selector', '#rdw-provider-connect-modal [data-bs-dismiss="modal"]')
            ActionChains(driver).scroll_to_element(close_button).perform()
            close_button.click()

            # Then the browser reports no client-side errors
            self.assertFalse(driver.get_log('browser'))

    def test_cloud_repo_creation_selenium(self):
        # Given Google Drive dependencies are available
        if RepoProvider.PROVIDERS['gdrive'].missing_dependencies():
            self.skipTest('required Google Drive dependencies are missing')

        # Given an authenticated user viewing the repository overview
        with self.selenium() as driver:
            driver.get(f'{self.baseurl}/home/{self.USERNAME}')

            # When creating a Google Drive repository
            add_button = driver.find_element('css selector', '#rdw-btn-add-repo')
            ActionChains(driver).scroll_to_element(add_button).perform()
            add_button.click()
            modal = driver.find_element('css selector', '#rdw-add-repo-modal')
            modal.find_element('css selector', 'input[name="repopath"]').send_keys('new-drive')
            provider_choice = modal.find_element('css selector', 'input[name="provider"][value="gdrive"]')
            provider_choice.click()
            self.assertTrue(provider_choice.is_selected())
            self.assertIn('<svg xmlns="http://www.w3.org/2000/svg"', modal.get_attribute('innerHTML'))
            submit_button = modal.find_element('css selector', 'button[type="submit"]')
            ActionChains(driver).scroll_to_element(submit_button).perform()
            submit_button.click()
            WebDriverWait(driver, 10).until(EC.url_contains('/settings/'))

            # Then the new repository opens its disconnected provider settings
            self.assertIn('/settings/admin/new-drive', driver.current_url)
            self.assertIn('Connect your Google Drive', driver.page_source)
            self.assertFalse(driver.get_log('browser'))

    def test_cloud_repo_schedule_can_be_updated(self):
        # Given a connected cloud-provider repository
        user = UserObject.get_user(self.USERNAME)
        repo = RepoObject(user=user, repopath='cloud-schedule')
        repo.provider = RepoProvider(provider='gdrive')
        repo.provider.credentials = {'access_token': 'token', 'client_id': 'id', 'client_secret': 'secret'}
        repo.add().commit()

        # When submitting a new provider schedule
        self.getPage(f"/settings/{self.USERNAME}/cloud-schedule", method='POST', body={'provider-schedule': '6'})

        # Then the schedule is stored in the provider's dedicated field
        self.assertStatus(303)
        cherrypy.db.clear_sessions()
        repo = RepoObject.query.filter_by(repopath='cloud-schedule').one()
        self.assertEqual(6, repo.provider.schedule)
        # And the schedule is not stored in provider config
        self.assertNotIn('schedule', repo.provider.config or {})

    def test_cloud_repo_schedule_is_hidden_until_connected(self):
        # Given a cloud-provider repository that has not been connected
        user = UserObject.get_user(self.USERNAME)
        repo = RepoObject(user=user, repopath='cloud-schedule-hidden')
        repo.provider = RepoProvider(provider='gdrive')
        repo.add().commit()

        # When opening its settings page
        self.getPage(f"/settings/{self.USERNAME}/cloud-schedule-hidden")

        # Then schedule options are not displayed before connection
        self.assertStatus(200)
        self.assertNotInBody('provider-schedule')

    def test_new_cloud_repo_settings_page(self):
        # Given a newly created cloud repository without provider credentials
        user = UserObject.get_user(self.USERNAME)
        repo = RepoObject(user=user, repopath='cloud-backup')
        repo.provider = RepoProvider(provider='gdrive')
        repo.add().commit()

        # When opening its settings page
        self.getPage(f"/settings/{self.USERNAME}/cloud-backup")

        # Then the page presents the provider configuration
        self.assertStatus(200)
        self.assertInBody('Google Drive')

    def test_cloud_repo_settings_shows_missing_dependencies_banner(self):
        # Given a repository using a provider whose dependencies are checked on this system
        user = UserObject.get_user(self.USERNAME)
        repo = RepoObject(user=user, repopath='cloud-imap')
        repo.provider = RepoProvider(provider='imap')
        repo.add().commit()
        missing = repo.provider.missing_dependencies

        # When opening its settings page
        self.getPage(f"/settings/{self.USERNAME}/cloud-imap")

        # Then the page is displayed, with a banner detailing the missing dependencies only when some are missing
        self.assertStatus(200)
        if missing:
            self.assertInBody('Some dependencies are missing for this integration:')
            self.assertInBody(missing[0].replace('\'', '&#39;'))
        else:
            self.assertNotInBody('Some dependencies are missing for this integration')

    def test_cloud_settings_form_and_team_drive_javascript_selenium(self):
        # Given a connected Drive repository with an available Team Drive
        user = UserObject.get_user(self.USERNAME)
        repo = RepoObject(user=user, repopath='cloud-options')
        repo.provider = RepoProvider(provider='gdrive')
        repo.provider.credentials = {'access_token': 'token', 'client_id': 'id', 'client_secret': 'secret'}
        repo.add().commit()

        # When Google returns an available Team Drive
        with patch(
            'rdiffweb.core.model.provider._gdrive.GoogleDriveProvider.get_team_drive',
            return_value=[('team-id', 'Team')],
        ):
            with self.selenium() as driver:
                # When opening settings, the Team Drive selector is hidden for My Drive
                driver.get(f'{self.baseurl}/settings/{self.USERNAME}/cloud-options')
                drive_type = driver.find_element(By.CSS_SELECTOR, 'input[name="provider-drive_type"][value="my"]')
                team_drive = driver.find_element(By.CSS_SELECTOR, 'select[name="provider-team_drive"]')
                self.assertEqual(
                    'provider-drive_type',
                    driver.execute_script("return document.querySelector('[data-showif-field]').dataset.showifField"),
                )
                # Then both widget choices display their descriptions
                self.assertTrue(drive_type.is_selected())
                self.assertIn('Files stored in your personal Google Drive.', driver.page_source)
                self.assertIn('Files stored in a shared Team Drive.', driver.page_source)
                # When choosing Team Drive, the dependent selector becomes available
                team_option = driver.find_element(By.CSS_SELECTOR, 'input[name="provider-drive_type"][value="team"]')
                ActionChains(driver).scroll_to_element(team_option).perform()
                team_option.click()
                WebDriverWait(driver, 5).until(
                    lambda _driver: team_drive.is_displayed() and not team_drive.get_attribute('disabled')
                )
                # When switching back to My Drive, the dependent selector is disabled again
                drive_type.click()
                WebDriverWait(driver, 5).until(lambda _driver: team_drive.get_attribute('disabled'))
                WebDriverWait(driver, 5).until(lambda _driver: not team_drive.is_displayed())
                # When choosing Team Drive again, its available drive is selectable
                ActionChains(driver).scroll_to_element(team_option).perform()
                team_option.click()
                WebDriverWait(driver, 5).until(
                    lambda _driver: team_drive.is_displayed() and not team_drive.get_attribute('disabled')
                )
                self.assertEqual(['Team'], [option.text for option in Select(team_drive).options])
                # Then no client-side JavaScript errors are reported
                self.assertFalse(driver.get_log('browser'))

    @parameterized.expand(
        [
            ('admin', UserObject.ADMIN_ROLE),
            ('maintainer', UserObject.MAINTAINER_ROLE),
            ('user', UserObject.USER_ROLE),
        ]
    )
    def test_page_as_role(self, role_name, role_value):
        # Given another user created with a specific role
        user_obj = UserObject.add_user('anotheruser', 'password')
        user_obj.role = role_value
        user_obj.user_root = self.testcases
        user_obj.refresh_repos()
        user_obj.commit()
        # Reloging as new user
        self._login('anotheruser', 'password')
        # When getting the settings page
        self.getPage("/settings/anotheruser/testcases")
        # Then the page is displayed without error.
        self.assertStatus(200)

    def test_page_with_encoding_none(self):
        # Given a repo where encoding is not defined.
        RepoObject.query.update({RepoObject._encoding_name: None})
        repo = RepoObject.query.first()
        repo.commit()
        # When browsing settings pages
        self.getPage("/settings/" + self.USERNAME + "/" + self.REPO)
        # Then not error is report.
        self.assertStatus(200)

    def test_as_another_user(self):
        # Create a nother user with admin right
        user_obj = UserObject.add_user('anotheruser', 'password')
        user_obj.user_root = self.testcases
        user_obj.refresh_repos()
        user_obj.commit()
        self.getPage("/settings/anotheruser/testcases")
        self.assertInBody("Inactivity Period")
        self.assertStatus('200 OK')

        # Remove admin right
        admin = UserObject.get_user('admin')
        admin.role = UserObject.USER_ROLE
        admin.commit()

        # Browse admin's repos
        self.getPage("/settings/anotheruser/testcases")
        self.assertStatus('403 Forbidden')

    def test_set_maxage(self):
        repo_obj = RepoObject.query.filter(RepoObject.repopath == self.REPO).first()
        # When updating maxage
        self.getPage("/settings/" + self.USERNAME + "/" + self.REPO + "/", method="POST", body={'maxage': '4'})
        self.assertStatus(303)
        # Then a succes message is displayed to user
        self.getPage("/settings/" + self.USERNAME + "/" + self.REPO + "/")
        self.assertStatus(200)
        self.assertInBody("Settings modified successfully.")
        # Then repo get updated
        repo_obj.expire()
        self.assertEqual(4, repo_obj.maxage)

    def test_set_maxage_method_get(self):
        # When trying to update maxage with GET method
        self.getPage("/settings/" + self.USERNAME + "/" + self.REPO + "/?maxage=4")
        # Then page return without error
        self.assertStatus(200)
        # Then database is not updated
        repo_obj = RepoObject.query.filter(RepoObject.repopath == self.REPO).first()
        self.assertEqual(0, repo_obj.maxage)

    def test_does_not_exists(self):
        # Given an invalid repo
        repo = 'invalid'
        # When trying to get settings from it
        self.getPage("/settings/" + self.USERNAME + "/" + repo)
        # Then a 404 error is return
        self.assertStatus(404)

    def test_browser_with_failed_repo(self):
        # Given a failed repo
        admin = UserObject.get_user('admin')
        admin.user_root = '/invalid/'
        admin.commit()
        # When querying the logs
        self.getPage("/settings/" + self.USERNAME + "/" + self.REPO)
        # Then the page is return with an error message
        self.assertStatus(200)
        self.assertInBody('The repository cannot be found or is badly damaged.')

    @parameterized.expand(
        [
            ('admin', UserObject.ADMIN_ROLE, True),
            ('maintainer', UserObject.MAINTAINER_ROLE, True),
            ('user', UserObject.USER_ROLE, False),
        ]
    )
    def test_page_set_keepdays(self, role_name, role_value, success):
        # Given another user created with a specific role
        user_obj = UserObject.add_user('anotheruser', 'password')
        user_obj.role = role_value
        user_obj.user_root = self.testcases
        user_obj.refresh_repos()
        user_obj.commit()
        # Reloging as new user
        self._login('anotheruser', 'password')
        # When trying to update the keepdays
        self.getPage("/settings/anotheruser/testcases/", method="POST", body={'keepdays': '1'})
        user_obj.expire()
        # Then it's success or not
        if success:
            self.assertStatus(303)
            # Make sure the right value is selected.
            self.getPage("/settings/anotheruser/testcases/")
            self.assertStatus(200)
            self.assertInBody('<option selected value="1">')
            # Also check if the value is updated in database
            repo = RepoObject.get_repo('anotheruser/testcases', as_user=user_obj)
            self.assertEqual(1, repo.keepdays)
        else:
            self.assertStatus(200)
            self.assertInBody('Only maintainers or administrators can update data retention settings.')
            repo = RepoObject.get_repo('anotheruser/testcases', as_user=user_obj)
            self.assertEqual(-1, repo.keepdays)

    def test_set_keepdays_as_another_user(self):
        # Create another user with admin right
        user_obj = UserObject.add_user('anotheruser', 'password')
        user_obj.user_root = self.testcases
        user_obj.refresh_repos()
        user_obj.commit()
        repo = RepoObject.query.filter(RepoObject.user == user_obj, RepoObject.repopath == self.REPO).first()
        self.getPage("/settings/anotheruser/testcases/", method="POST", body={'keepdays': '1'})
        self.assertStatus(303)
        repo.expire()
        self.assertEqual(1, repo.keepdays)

        # Remove admin right
        admin = UserObject.get_user('admin')
        admin.role = UserObject.USER_ROLE
        admin.commit()

        # Browse admin's repos
        self.getPage("/settings/anotheruser/testcases/", method="POST", body={'keepdays': '2'})
        self.assertStatus('403 Forbidden')

    def test_set_keepdays_method_get(self):
        # When trying update keepdays with method GET
        self.getPage("/settings/" + self.USERNAME + "/" + self.REPO + "/?keepdays=4")
        # Then pge return without error
        self.assertStatus(200)
        # Then database is not updated
        user_obj = UserObject.get_user(self.USERNAME)
        repo = RepoObject.query.filter(RepoObject.user == user_obj, RepoObject.repopath == self.REPO).first()
        self.assertEqual(-1, repo.keepdays)

    def test_check_default_encoding(self):
        # Default encoding for broker-repo is the default system encoding.
        self.getPage("/settings/admin/broker-repo")
        self.assertInBody("File Encoding")
        self.assertInBody('selected value="%s"' % RepoObject.DEFAULT_REPO_ENCODING)

    def test_set_encoding(self):
        """
        Check to update the encoding with latin_1 (normalized to iso8859-1).
        """
        repo = RepoObject.query.filter(RepoObject.repopath == self.REPO).first()
        self.getPage("/settings/admin/testcases/", method="POST", body={'encoding': 'latin_1'})
        self.assertStatus(303)
        self.getPage("/settings/admin/testcases")
        self.assertInBody("Settings modified successfully.")
        repo.expire()
        self.assertEqual('iso8859-1', repo.encoding)
        # Get back encoding.
        self.assertInBody('selected value="iso8859-1"')

    def test_set_encoding_capital_case(self):
        """
        Check to update the encoding with US-ASCII.
        """
        repo = RepoObject.query.filter(RepoObject.repopath == self.REPO).first()
        self.getPage("/settings/admin/testcases/", method="POST", body={'encoding': 'US-ASCII'})
        self.assertStatus(303)
        self.getPage("/settings/admin/testcases")
        self.assertInBody("Settings modified successfully.")
        repo.expire()
        self.assertEqual('ascii', repo.encoding)
        # Get back encoding.
        self.assertInBody('selected value="ascii"')

    def test_set_encoding_invalid(self):
        """
        Check to update the encoding with invalid value.
        """
        self.getPage("/settings/admin/testcases/", method="POST", body={'encoding': 'unknown'})
        self.assertStatus(200)
        self.assertInBody("Invalid Choice: could not coerce")

    def test_set_encoding_windows_1252(self):
        """
        Check to update the encoding with windows 1252.
        """
        # When updating to encoding windows_1252
        repo = RepoObject.query.filter(RepoObject.repopath == self.REPO).first()
        self.getPage("/settings/admin/testcases/", method="POST", body={'encoding': 'windows_1252'})
        self.assertStatus(303)
        self.getPage("/settings/admin/testcases")
        self.assertInBody("Settings modified successfully.")
        repo.expire()
        # Then encoding is "normalized" to cp1252
        self.assertInBody('selected value="cp1252"')
        repo = RepoObject.query.filter(RepoObject.repopath == self.REPO).first()
        self.assertEqual('cp1252', repo.encoding)

    def test_set_encoding_as_another_user(self):
        # Create another user with admin right
        user_obj = UserObject.add_user('anotheruser', 'password')
        user_obj.user_root = self.testcases
        user_obj.refresh_repos()
        user_obj.commit()
        repo = RepoObject.query.filter(RepoObject.user == user_obj, RepoObject.repopath == self.REPO).first()
        self.getPage("/settings/anotheruser/testcases/", method="POST", body={'encoding': 'cp1252'})
        self.assertStatus(303)
        repo.expire()
        self.assertEqual('cp1252', repo.encoding)

        # Remove admin right
        admin = UserObject.get_user('admin')
        admin.role = UserObject.USER_ROLE
        admin.commit()

        # Browse admin's repos
        self.getPage("/settings/anotheruser/testcases/", method="POST", body={'encoding': 'utf-8'})
        self.assertStatus('403 Forbidden')

    def test_set_encoding_method_get(self):
        # When trying to update encoding with method GET
        self.getPage("/settings/admin/testcases/?new_encoding=cp1252")
        # Then page return without error
        self.assertStatus(200)
        # Then database is not updated
        user_obj = UserObject.get_user(self.USERNAME)
        repo = RepoObject.query.filter(RepoObject.user == user_obj, RepoObject.repopath == self.REPO).first()
        self.assertEqual('utf-8', repo.encoding)

    def test_delete_selenium(self):
        user_obj = UserObject.get_user('admin')
        self.assertEqual(2, len(user_obj.repo_objs))
        with self.selenium() as driver:
            # When getting the settings pages
            driver.get(self.baseurl + '/settings/admin/testcases')
            # Then page load without error
            self.assertFalse(driver.get_log('browser'))
            # When user click on delete button
            btn = driver.find_element('css selector', '#rdw-btn-delete-repo')
            ActionChains(driver).scroll_to_element(btn).perform()
            btn.click()
            # Then a Modal get shown.
            modal = driver.find_element('css selector', '#rdw-delete-repo-modal')
            # When user enter the confirm value & confirm
            current_url = driver.current_url
            txt_confirm = modal.find_element('css selector', 'input[name="confirm"]')
            txt_confirm.send_keys('testcases')
            submit_btn = modal.find_element('css selector', 'button[type="submit"]')
            submit_btn.click()
            self.assertFalse(driver.get_log('browser'))
            # Then user get redirected to home page.
            WebDriverWait(driver, 10).until(EC.url_changes(current_url))
            user_obj.expire()
            self.assertEqual(1, len(user_obj.repo_objs))


class ApiReposTest(rdiffweb.test.WebCase):
    auth = [("Authorization", "Basic " + b64encode(b"admin:admin123").decode('ascii'))]

    def test_list_repos(self):
        # Given a user with repos
        user = UserObject.get_user('admin')
        self.assertEqual(2, len(user.repo_objs))
        # When querying the list of repos
        data = self.getJson('/api/currentuser/repos', headers=self.auth)

        # Then the list is returned
        self.assertEqual(2, len(data))
        self.assertEqual(
            data,
            [
                {
                    'id': user.repo_objs[0].id,
                    'name': 'broker-repo',
                    'maxage': 0,
                    'inactivity': 0,
                    'keepdays': -1,
                    'ignore_weekday': [],
                    'display_name': 'broker-repo',
                    'last_backup_date': None,
                    'status': 'in_progress',
                    'encoding': 'utf-8',
                },
                {
                    'id': user.repo_objs[1].id,
                    'name': 'testcases',
                    'maxage': 0,
                    'inactivity': 0,
                    'keepdays': -1,
                    'ignore_weekday': [],
                    'display_name': 'testcases',
                    'last_backup_date': '2016-02-02T16:30:40-05:00',
                    'status': 'ok',
                    'encoding': 'utf-8',
                },
            ],
        )

    @parameterized.expand(
        [
            ('all', True),
            ('write_user', True),
            ('read_user', True),
            (None, False),
        ]
    )
    def test_list_repos_with_access_token(self, scope, success):
        # Given a user with repos & access token
        user = UserObject.get_user('admin')
        self.assertEqual(2, len(user.repo_objs))
        token = user.add_access_token(name='test', scope=scope)
        user.commit()
        auth = [("Authorization", "Basic " + b64encode(f"admin:{token}".encode('ascii')).decode('ascii'))]

        # When querying the list of repos
        self.getPage('/api/currentuser/repos', headers=auth)

        # Then the list is returned
        if success:
            self.assertStatus(200)
        else:
            self.assertStatus(403)

    def test_get_repo_with_id(self):
        # Given a user with repos
        user = UserObject.get_user('admin')
        self.assertEqual(2, len(user.repo_objs))
        # When querying repos settings with repoid
        repo = user.repo_objs[0]
        data = self.getJson('/api/currentuser/repos/%s' % repo.id, headers=self.auth)

        # Then the list is returned
        self.assertEqual(
            data,
            {
                'id': repo.id,
                'name': repo.name,
                'maxage': repo.maxage,
                'inactivity': 0,
                'keepdays': repo.keepdays,
                'ignore_weekday': [],
                'display_name': repo.display_name,
                'last_backup_date': repo.last_backup_date,
                'status': repo.status[0],
                'encoding': 'utf-8',
            },
        )

    def test_get_repo_with_name(self):
        # Given a user with repos
        user = UserObject.get_user('admin')
        self.assertEqual(2, len(user.repo_objs))
        # When querying repos settings with repoid
        data = self.getJson('/api/currentuser/repos/testcases', headers=self.auth)
        repo = RepoObject.get_repo('admin/testcases', as_user=user)

        # Then the list is returned
        self.assertEqual(
            data,
            {
                'id': repo.id,
                'name': 'testcases',
                'maxage': 0,
                'inactivity': 0,
                'keepdays': -1,
                'ignore_weekday': [],
                'display_name': 'testcases',
                'last_backup_date': '2016-02-02T16:30:40-05:00',
                'status': 'ok',
                'encoding': 'utf-8',
            },
        )

    @parameterized.expand(
        [
            ('all', True),
            ('write_user', True),
            ('read_user', True),
            (None, False),
        ]
    )
    def test_get_repo_with_access_token(self, scope, success):
        # Given a user with repos
        user = UserObject.get_user('admin')
        self.assertEqual(2, len(user.repo_objs))
        token = user.add_access_token(name='test', scope=scope)
        user.commit()
        auth = [("Authorization", "Basic " + b64encode(f"admin:{token}".encode('ascii')).decode('ascii'))]
        # When querying repos settings with repoid
        self.getPage('/api/currentuser/repos/%s' % user.repo_objs[0].id, headers=auth)

        # Then the list is returned
        if success:
            self.assertStatus(200)
        else:
            self.assertStatus(403)

    @parameterized.expand(
        [
            # Not working
            ('id', '4', False),
            ('name', 'newrepo', False),
            ('display_name', 'newrepo', False),
            ('last_backup_date', '2024-02-02T16:30:40-05:00', False),
            ('status', '2024-02-02T16:30:40-05:00', False),
            # Working
            ('maxage', '7', True),
            ('inactivity', '6', True),
            ('keepdays', '30', True),
            ('ignore_weekday', '6', True, '[6]'),
            ('encoding', 'latin_1', True, 'iso8859-1'),
        ]
    )
    def test_post_repo(self, field, new_value, success, expected_value=None):
        # Given a user with repos
        user = UserObject.get_user('admin')
        repo = RepoObject.get_repo('admin/testcases', as_user=user)
        self.assertEqual(repo.name, 'testcases')

        # When updating repo settings
        self.getPage(
            '/api/currentuser/repos/testcases',
            headers=self.auth,
            method='POST',
            body={
                field: new_value,
            },
        )

        # Then it's working or not
        repo.expire()
        if success:
            self.assertStatus(200, 'BODY: %s' % self.body)
            self.assertEqual(str(getattr(repo, field)), new_value if expected_value is None else expected_value)
        else:
            self.assertStatus(400)
            self.assertNotEqual(str(getattr(repo, field)), new_value if expected_value is None else expected_value)

    @parameterized.expand(
        [
            # Not working
            ('id', '4', False),
            ('name', 'newrepo', False),
            ('display_name', 'newrepo', False),
            ('last_backup_date', '2024-02-02T16:30:40-05:00', False),
            ('status', '2024-02-02T16:30:40-05:00', False),
            # Working
            ('maxage', 7, True),
            ('inactivity', 6, True),
            ('keepdays', 30, True),
            ('ignore_weekday', [6], True),
            ('ignore_weekday', [5, 6], True),
            ('encoding', 'latin_1', True, 'iso8859-1'),
        ]
    )
    def test_post_repo_json(self, field, new_value, success, expected_value=None):
        # Given a user with repos
        user = UserObject.get_user('admin')
        repo = RepoObject.get_repo('admin/testcases', as_user=user)
        self.assertEqual(repo.name, 'testcases')

        # When updating repo settings
        self.getPage(
            '/api/currentuser/repos/testcases',
            headers=self.auth + [('Content-Type', 'application/json')],
            method='POST',
            body={
                field: new_value,
            },
        )

        # Then it's working or not
        repo.expire()
        if success:
            self.assertStatus(200, 'BODY: %s' % self.body)
            self.assertEqual(getattr(repo, field), new_value if expected_value is None else expected_value)
        else:
            self.assertStatus(400)
            self.assertNotEqual(getattr(repo, field), new_value if expected_value is None else expected_value)

    def test_post_repo_with_encoding_empty(self):
        # Given a user repo where the encoding is define as NULL in database
        user = UserObject.get_user('admin')
        repo = RepoObject.get_repo('admin/testcases', as_user=user)
        RepoObject.query.update({RepoObject._encoding_name: ''})
        user.commit()
        self.assertEqual(repo.name, 'testcases')

        # When updating repo settings
        self.getPage(
            '/api/currentuser/repos/testcases',
            headers=self.auth + [('Content-Type', 'application/json')],
            method='POST',
            body={
                'maxage': '7',
            },
        )

        # Then it's working
        repo.expire()
        self.assertStatus(200)
        self.assertEqual(repo.maxage, 7)

    @parameterized.expand(
        [
            ('admin', UserObject.ADMIN_ROLE, True),
            ('maintainer', UserObject.MAINTAINER_ROLE, True),
            ('user', UserObject.USER_ROLE, False),
        ]
    )
    def test_post_repo_keepdays_json(self, role_name, role_value, success):
        # Given another user created with a specific role
        user_obj = UserObject.add_user('anotheruser', 'password')
        user_obj.role = role_value
        user_obj.user_root = self.testcases
        user_obj.refresh_repos()
        user_obj.commit()
        repo = RepoObject.get_repo('anotheruser/testcases', as_user=user_obj)

        # Reloging as new user
        self._login('anotheruser', 'password')

        # When updating repo settings
        auth = [("Authorization", "Basic " + b64encode(b"anotheruser:password").decode('ascii'))]
        self.getPage(
            '/api/currentuser/repos/testcases',
            headers=auth + [('Content-Type', 'application/json')],
            method='POST',
            body={
                'keepdays': '7',
            },
        )
        repo.expire()
        if success:
            # Then it's working or not
            self.assertStatus(200)
            self.assertEqual(repo.keepdays, 7)
        else:
            self.assertStatus(400)
            self.assertEqual(repo.keepdays, -1)

    def test_get_repo_with_slash(self):
        # Given a user with repository name that contains slash (/) in name
        user = UserObject.get_user('admin')
        user.user_root = os.path.dirname(user.user_root)
        user.refresh_repos(True)
        user.commit()
        self.assertEqual(2, len(user.repo_objs))
        # When getting access to repository list
        data = self.getJson('/api/currentuser/repos', headers=self.auth)
        # Then the list contains name with slash
        self.assertEqual(
            data,
            [
                {
                    'id': ANY,
                    'name': 'admin/broker-repo',
                    'maxage': 0,
                    'inactivity': 0,
                    'keepdays': -1,
                    'ignore_weekday': [],
                    'display_name': 'admin/broker-repo',
                    'last_backup_date': None,
                    'status': 'in_progress',
                    'encoding': 'utf-8',
                },
                {
                    'id': ANY,
                    'name': 'admin/testcases',
                    'maxage': 0,
                    'inactivity': 0,
                    'keepdays': -1,
                    'ignore_weekday': [],
                    'display_name': 'admin/testcases',
                    'last_backup_date': '2016-02-02T16:30:40-05:00',
                    'status': 'ok',
                    'encoding': 'utf-8',
                },
            ],
        )
        # When queryting path that contains slash(/)
        data = self.getJson('/api/currentuser/repos/admin/testcases', headers=self.auth)
        # Then the request is successful.
        self.assertEqual(
            data,
            {
                'id': ANY,
                'name': 'admin/testcases',
                'maxage': 0,
                'inactivity': 0,
                'keepdays': -1,
                'ignore_weekday': [],
                'display_name': 'admin/testcases',
                'last_backup_date': '2016-02-02T16:30:40-05:00',
                'status': 'ok',
                'encoding': 'utf-8',
            },
        )
        # Also try with encoded url
        data = self.getJson('/api/currentuser/repos/admin%2Ftestcases', headers=self.auth)
