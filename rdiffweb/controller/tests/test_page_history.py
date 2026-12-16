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
import shutil
from pathlib import Path

import cherrypy
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

import rdiffweb.test
from rdiffweb.core.model import UserObject


class HistoryPageTest(rdiffweb.test.WebCase):
    login = True

    def _history(self, user, path, limit=None):
        url = "/history/" + user + "/" + path + "/"
        if limit:
            url += "?limit=%s" % limit
        self.getPage(url)
        self.assertStatus('200 OK')

    def test_history_through_symlink_to_another_repository(self):
        # Given a symlink in the authenticated user's repository pointing to another repository
        victim_root = Path(self.testcases).parent / 'victim'
        victim_root.mkdir()
        shutil.copytree(Path(self.testcases) / self.REPO, victim_root / 'testcases', symlinks=True)
        self.addCleanup(shutil.rmtree, victim_root, ignore_errors=True)
        os.symlink(victim_root, Path(self.testcases) / self.REPO / 'pivot')

        # When requesting history for a path below the symlink
        self.getPage(f'/history/{self.USERNAME}/{self.REPO}/pivot/testcases/Revisions/Data')
        # Then the request is denied
        self.assertStatus(403)

    def test_history_path_traversal(self):
        # Given a user with single repo
        user = UserObject.get_user(self.USERNAME)
        (Path(self.testcases) / 'broker-repo').rename(Path(self.testcases) / 'testcases-secret')
        user.refresh_repos(delete=True)
        user.commit()
        self.assertEqual(['testcases', 'testcases-secret'], [r.name for r in user.repo_objs])
        # When browsing /history/user/test/../testing
        self.getPage('/history/admin/testcases/%2e%2e/testcases-secret')
        # Then an error should be raised.
        self.assertStatus(403)

    def test_history_with_single_repo(self):
        """
        Verify if browsing '/history/' for a single repository is working.
        """
        # Change the user setting to match single repo.
        user = UserObject.get_user(self.USERNAME)
        user.user_root = os.path.join(self.testcases, 'testcases')
        user.refresh_repos(delete=True)
        user.commit()
        self.assertEqual([''], [r.name for r in user.repo_objs])
        # Check if browsing is working.
        self.getPage('/history/admin')
        self.assertStatus('200 OK')
        self.assertInBody('Files')
        # Check sub directory browsing
        self.getPage('/history/admin/Revisions/')
        self.assertStatus('200 OK')
        self.assertInBody('Files')

    def test_history_with_root(self):
        self._history(self.USERNAME, self.REPO, limit=10)
        # Check revisions
        self.assertInBody("2016-02-02T16:30:40-05:00")
        self.assertInBody("2014-11-02T09:50:53-05:00")
        # Check show more button get displayed
        self.assertInBody("Show more")
        # Check download buttont
        self.assertInBody("Download")
        self.assertInBody("/restore/" + self.USERNAME + "/" + self.REPO + "/?date=1415221507")

    def test_history_with_path(self):
        self._history(self.USERNAME, 'testcases/Subdirectory')
        self.assertInBody("2016-02-02T16:30:40-05:00")
        self.assertInBody("2016-01-20T10:42:21-05:00")
        self.assertNotInBody("Show more")

    def test_history_with_deleted_path(self):
        self._history(self.USERNAME, "testcases/R%C3%A9pertoire%20Supprim%C3%A9/")
        self.assertStatus(200)
        self.assertInBody("Download")
        self.assertInBody("ZIP")
        self.assertInBody("TAR.GZ")
        self.assertInBody("2014-11-01T15:51:15-04:00")
        self.assertInBody(
            "/restore/" + self.USERNAME + "/" + self.REPO + "/R%C3%A9pertoire%20Supprim%C3%A9?date=1414871475"
        )

    def test_history_with_deleted_file(self):
        self._history(self.USERNAME, "testcases/R%C3%A9pertoire%20Supprim%C3%A9/Untitled%20Empty%20Text%20File")
        self.assertStatus(200)
        self.assertInBody("Download")
        self.assertNotInBody("ZIP")
        self.assertNotInBody("TAR.GZ")
        self.assertInBody("2014-11-01T15:51:15-04:00")
        self.assertInBody(
            "/restore/"
            + self.USERNAME
            + "/"
            + self.REPO
            + "/R%C3%A9pertoire%20Supprim%C3%A9/Untitled%20Empty%20Text%20File?date=1414871475"
        )
        self.assertInBody("21 bytes")
        self.assertInBody("0 byte")

    def test_history_with_limit(self):
        self._history(self.USERNAME, self.REPO, 10)
        self.assertInBody("Show more")
        self._history(self.USERNAME, self.REPO, 50)
        self.assertNotInBody("Show more")

    def test_as_another_user(self):
        # Create a nother user with admin right
        user_obj = UserObject.add_user('anotheruser', 'password')
        user_obj.user_root = self.testcases
        user_obj.refresh_repos()
        user_obj.commit()
        self.getPage("/history/anotheruser/testcases")
        self.assertStatus('200 OK')

        # Remove admin right
        admin = UserObject.get_user('admin')
        admin.role = UserObject.USER_ROLE
        admin.commit()

        # Browse admin's repos
        self.getPage("/history/anotheruser/testcases")
        self.assertStatus('403 Forbidden')

    def test_history_does_not_exists(self):
        # Given an invalid repo
        repo = 'invalid'
        # When trying to browse the history
        self.getPage("/history/" + self.USERNAME + "/" + repo)
        # Then a 404 error is return to the user
        self.assertStatus(404)

    def test_history_with_failed_repo(self):
        # Given a failed repo
        admin = UserObject.get_user('admin')
        admin.user_root = 'invalid'
        admin.commit()
        # When querying the logs
        self.getPage("/history/" + self.USERNAME + "/" + self.REPO)
        # Then the page is return with an error message
        self.assertStatus(200)
        self.assertInBody('The repository cannot be found or is badly damaged.')
        self.assertInBody('The displayed data may be inconsistent')

    def test_history_with_interupted_repo(self):
        # Given a failed repo
        # When querying the history
        self.getPage("/history/" + self.USERNAME + "/broker-repo")
        # Then the page is return with an error message
        self.assertStatus(200)
        self.assertInBody('Initial backup in progress.')
        self.assertInBody('The displayed data may be inconsistent')

    def test_history_with_root_within_subdirectory(self):
        # Given a user with repo in subdirectory (mimic Windows layout)
        userobj = UserObject.get_user('admin')
        os.mkdir(os.path.join(userobj.user_root, 'MyComputer'))
        os.rename(os.path.join(userobj.user_root, 'broker-repo'), os.path.join(userobj.user_root, 'MyComputer', 'C'))
        os.rename(os.path.join(userobj.user_root, 'testcases'), os.path.join(userobj.user_root, 'MyComputer', 'D'))
        userobj.refresh_repos(delete=True)
        userobj.commit()
        self.assertEqual(['MyComputer/C', 'MyComputer/D'], [r.name for r in userobj.repo_objs])
        # When querying the history page
        self.getPage("/history/" + self.USERNAME + "/MyComputer/C")
        # Then the confirmation value is the repository display_name
        self.assertStatus(200)
        self.assertInBody('pattern="MyComputer/C"')

    def test_delete_path_selenium(self):
        user_obj = UserObject.get_user('admin')
        self.assertEqual(2, len(user_obj.repo_objs))
        with self.selenium() as driver:
            # When getting the settings pages
            driver.get(self.baseurl + '/history/admin/testcases/Subdirectory')
            # Then page load without error
            self.assertFalse(driver.get_log('browser'))
            # When user click on delete button
            btn = driver.find_element('css selector', '#rdw-btn-delete-history')
            ActionChains(driver).scroll_to_element(btn).perform()
            btn.click()
            # Then a Modal get shown.
            modal = driver.find_element('css selector', '#rdw-delete-history-modal')
            # When user enter the confirm value & confirm
            current_url = driver.current_url
            txt_confirm = modal.find_element('css selector', 'input[name="confirm"]')
            txt_confirm.send_keys('Subdirectory')
            submit_btn = modal.find_element('css selector', 'button[type="submit"]')
            submit_btn.click()
            self.assertFalse(driver.get_log('browser'))
            # Then user get redirected
            WebDriverWait(driver, 10).until(EC.url_changes(current_url))
            user_obj.expire()
        # Then path is deleted.
        cherrypy.scheduler.wait_for_jobs()
        self.getPage('/browse/admin/testcases/Subdirectory')
        self.assertStatus(404)
