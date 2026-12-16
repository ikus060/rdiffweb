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
from unittest.case import skipIf

import cherrypy
from parameterized import parameterized

import rdiffweb.test
from rdiffweb.core.librdiff import rdiff_backup_version
from rdiffweb.core.model import Message, UserObject


class DeleteRepoTest(rdiffweb.test.WebCase):
    login = True

    def _delete(self, user, repo, confirm):
        body = {}
        if confirm is not None:
            body.update({'confirm': confirm})
        self.getPage("/delete/" + user + "/" + repo + "/", method="POST", body=body)

    @parameterized.expand(
        [
            (
                "with_dir",
                'admin',
                '/testcases/Revisions',
                'Revisions',
                303,
                404,
                'Revisions',
                '/browse/admin/testcases/',
            ),
            ("with_dir_wrong_confirmation", 'admin', '/testcases/Revisions', 'invalid', 400, 200),
            (
                "with_file",
                'admin',
                '/testcases/Revisions/Data',
                'Data',
                303,
                404,
                'Revisions/Data',
                '/browse/admin/testcases/Revisions/',
            ),
            ("with_file_wrong_confirmation", 'admin', '/testcases/Revisions/Data', 'invalid', 400, 200),
            ("with_invalid", 'admin', '/testcases/invalid', 'invalid', 404, 404),
            (
                "with_broken_symlink",
                'admin',
                '/testcases/BrokenSymlink',
                'BrokenSymlink',
                303,
                404,
                'BrokenSymlink',
                '/browse/admin/testcases/',
            ),
            (
                "with_utf8",
                'admin',
                '/testcases/R%C3%A9pertoire%20Existant',
                'Répertoire Existant',
                303,
                404,
                'Répertoire Existant',
                '/browse/admin/testcases/',
            ),
            ("with_rdiff_backup_data", 'admin', '/testcases/rdiff-backup-data', 'rdiff-backup-data', 404, 404),
            (
                "with_quoted_path",
                'admin',
                '/testcases/Char%20%3B090%20to%20quote',
                'Char Z to quote',
                303,
                404,
                'Char Z to quote',
                '/browse/admin/testcases/',
            ),
        ]
    )
    @skipIf(rdiff_backup_version() < (2, 0, 1), "rdiff-backup-delete is available since 2.0.1")
    def test_delete_path(
        self,
        unused,
        username,
        path,
        confirmation,
        expected_status,
        expected_history_status,
        expected_audit_log=False,
        expected_redirect=None,
    ):
        # When trying to delete a file or a folder with a confirmation
        self._delete(username, path, confirmation)
        # Then a status is returned
        self.assertStatus(expected_status)
        if expected_redirect:
            self.assertHeaderItemValue('Location', self.baseurl + expected_redirect)
        # Check filesystem
        cherrypy.scheduler.wait_for_jobs()
        self.getPage("/history/" + username + "/" + path)
        self.assertStatus(expected_history_status)
        # Then an event was raised
        if expected_audit_log:
            # Then an audit log is created
            msg = Message.query.filter(Message.body.ilike("Deletion of file path '%' has been scheduled.")).one()
            self.assertEqual(f"Deletion of file path '{expected_audit_log}' has been scheduled.", msg.body)
            self.assertEqual('admin', msg.author_username)
            # Then an audit log is created
            msg = Message.query.filter(Message.body.ilike("Deletion of file path '%' completed successfully.")).one()
            self.assertEqual(f"Deletion of file path '{expected_audit_log}' completed successfully.", msg.body)
            self.assertEqual('', msg.author_username)

    @skipIf(rdiff_backup_version() < (2, 0, 1), "rdiff-backup-delete is available since 2.0.1")
    def test_delete_other_repository_through_symlink(self):
        # Given a symlink in a maintainer's repository pointing to another repository
        victim_root = Path(self.testcases).parent / 'victim'
        victim_root.mkdir()
        victim_repo = victim_root / 'testcases'
        shutil.copytree(Path(self.testcases) / self.REPO, victim_repo, symlinks=True)
        self.addCleanup(shutil.rmtree, victim_root, ignore_errors=True)
        os.symlink(victim_root, Path(self.testcases) / self.REPO / 'pivot')

        maintainer = UserObject.add_user('maintainer', 'password')
        maintainer.user_root = self.testcases
        maintainer.role = UserObject.MAINTAINER_ROLE
        maintainer.refresh_repos()
        maintainer.commit()
        self._login('maintainer', 'password')

        # When submitting the delete request for the repository below the symlink
        self._delete('maintainer', f'{self.REPO}/pivot/testcases', 'testcases')
        # Then access is denied and the victim repository remains intact
        self.assertStatus(403)
        cherrypy.scheduler.wait_for_jobs()
        self.assertTrue((victim_repo / 'rdiff-backup-data').is_dir())
        self.assertTrue((victim_repo / 'Revisions' / 'Data').is_file())

    def test_delete_repo(self):
        """
        Check to delete a repo.
        """
        # Given a user with 2 repositories
        userobj = UserObject.get_user('admin')
        self.assertEqual(['broker-repo', 'testcases'], [r.name for r in userobj.repo_objs])
        # When trying to delete a repository
        self._delete(self.USERNAME, self.REPO, 'testcases')
        self.assertStatus(303)
        self.assertHeaderItemValue('Location', self.baseurl + '/')
        cherrypy.scheduler.wait_for_jobs()
        userobj.expire()
        # Then the repository is deleted.
        self.assertEqual(['broker-repo'], [r.name for r in userobj.repo_objs])
        self.assertFalse(os.path.isdir(os.path.join(self.testcases, 'testcases')))
        # Then an audit log is created
        last_message = Message.query.filter(Message.type == 'deleted').one()
        self.assertEqual('admin/testcases', last_message.model_summary)

    def test_delete_repo_with_slash(self):
        # Check initial list of repo
        userobj = UserObject.get_user('admin')
        self.assertEqual(['broker-repo', 'testcases'], [r.name for r in userobj.repo_objs])
        # Then delete it.
        self._delete(self.USERNAME, self.REPO, 'testcases')
        self.assertStatus(303)
        self.assertHeaderItemValue('Location', self.baseurl + '/')
        # Check filesystem
        cherrypy.scheduler.wait_for_jobs()
        userobj.expire()
        self.assertEqual(['broker-repo'], [r.name for r in userobj.repo_objs])
        self.assertFalse(os.path.isdir(os.path.join(self.testcases, 'testcases')))

    def test_delete_repo_wrong_confirm(self):
        """
        Check failure to delete a repo with wrong confirmation.
        """
        # Check initial list of repo
        userobj = UserObject.get_user('admin')
        self.assertEqual(['broker-repo', 'testcases'], [r.name for r in userobj.repo_objs])
        # Delete repo with wrong confirmation.
        self._delete(self.USERNAME, self.REPO, 'wrong')
        # TODO Make sure the repository is not delete
        userobj.expire()
        self.assertStatus(400)
        self.assertEqual(['broker-repo', 'testcases'], [r.name for r in userobj.repo_objs])

    def test_delete_repo_without_confirm(self):
        """
        Check failure to delete a repo with wrong confirmation.
        """
        # Check initial list of repo
        userobj = UserObject.get_user('admin')
        self.assertEqual(['broker-repo', 'testcases'], [r.name for r in userobj.repo_objs])
        # Delete repo without confirmation.
        self._delete(self.USERNAME, self.REPO, None)
        # Make sure the repository is not delete
        self.assertStatus(400)
        self.assertInBody('Confirmation: This field is required')
        userobj.expire()
        self.assertEqual(['broker-repo', 'testcases'], [r.name for r in userobj.repo_objs])

    def test_delete_repo_as_admin(self):
        # Create a another user with admin right
        user_obj = UserObject.add_user('anotheruser', 'password')
        user_obj.user_root = self.testcases
        user_obj.refresh_repos()
        user_obj.commit()
        self.assertEqual(['broker-repo', 'testcases'], [r.name for r in user_obj.repo_objs])

        self._delete('anotheruser', 'testcases', 'testcases')
        self.assertStatus(303)
        self.assertHeaderItemValue('Location', self.baseurl + '/')

        # Check filesystem
        cherrypy.scheduler.wait_for_jobs()
        user_obj.expire()
        self.assertEqual(['broker-repo'], [r.name for r in user_obj.repo_objs])
        self.assertFalse(os.path.isdir(os.path.join(self.testcases, 'testcases')))

    def test_delete_repo_as_maintainer(self):
        self.assertTrue(os.path.isdir(self.testcases))

        # Create a another user with maintainer right
        user_obj = UserObject.add_user('maintainer', 'password')
        user_obj.user_root = self.testcases
        user_obj.role = UserObject.MAINTAINER_ROLE
        user_obj.refresh_repos()
        user_obj.commit()
        self.assertEqual(['broker-repo', 'testcases'], [r.name for r in user_obj.repo_objs])

        # Login as maintainer
        self._login('maintainer', 'password')

        # Try to delete your own repo
        self._delete('maintainer', 'testcases', 'testcases')
        self.assertStatus(303)
        self.assertHeaderItemValue('Location', self.baseurl + '/')

        # Check filesystem
        cherrypy.scheduler.wait_for_jobs()
        user_obj.expire()
        self.assertEqual(['broker-repo'], [r.name for r in user_obj.repo_objs])
        self.assertFalse(os.path.isdir(os.path.join(self.testcases, 'testcases')))

    def test_delete_repo_as_user(self):
        # Create a another user with maintainer right
        user_obj = UserObject.add_user('user', 'password')
        user_obj.user_root = self.testcases
        user_obj.role = UserObject.USER_ROLE
        user_obj.refresh_repos()
        user_obj.commit()
        self.assertEqual(['broker-repo', 'testcases'], [r.name for r in user_obj.repo_objs])

        # Login as maintainer
        self._login('user', 'password')

        # Try to delete own own repo
        self._delete('user', 'testcases', 'testcases')
        self.assertStatus(403)
        self.assertInBody("You don&#39;t have the permissions to delete repository.")

        # Check database don't change
        self.assertEqual(['broker-repo', 'testcases'], [r.name for r in user_obj.repo_objs])
        self.assertTrue(os.path.isdir(os.path.join(self.testcases, 'testcases')))

    def test_delete_repo_does_not_exists(self):
        # Given an invalid repo
        repo = 'invalid'
        # When trying to delete this repo
        self._delete(self.USERNAME, repo, repo)
        # Then a 404 is return to the user
        self.assertStatus(404)

    def test_delete_repo_within_subdirectory(self):
        # Given a user with repo in subdirectory (mimic Windows layout)
        userobj = UserObject.get_user('admin')
        os.mkdir(os.path.join(userobj.user_root, 'MyComputer'))
        os.rename(os.path.join(userobj.user_root, 'broker-repo'), os.path.join(userobj.user_root, 'MyComputer', 'C'))
        os.rename(os.path.join(userobj.user_root, 'testcases'), os.path.join(userobj.user_root, 'MyComputer', 'D'))
        userobj.refresh_repos(delete=True)
        userobj.commit()
        self.assertEqual(['MyComputer/C', 'MyComputer/D'], [r.name for r in userobj.repo_objs])
        # Delete repo
        self._delete(self.USERNAME, 'MyComputer/C', 'MyComputer/C')
        self.assertStatus(303)
        self.assertHeaderItemValue('Location', self.baseurl + '/')
        # Check filesystem
        cherrypy.scheduler.wait_for_jobs()
        userobj.expire()
        self.assertEqual(['MyComputer/D'], [r.name for r in userobj.repo_objs])
        self.assertFalse(os.path.isdir(os.path.join(userobj.user_root, 'MyComputer', 'C')))

    def test_delete_method_get(self):
        # Given a user with repo
        self.assertEqual(['broker-repo', 'testcases'], [r.name for r in UserObject.get_user('admin').repo_objs])
        # When trying to deleted repo with GET method
        self.getPage("/delete/" + self.USERNAME + "/" + self.REPO + "/?confirm=" + self.REPO, method="GET")
        # Then An error is returned
        self.assertStatus(405)
        # Then repo still exists
        self.assertEqual(['broker-repo', 'testcases'], [r.name for r in UserObject.get_user('admin').repo_objs])
