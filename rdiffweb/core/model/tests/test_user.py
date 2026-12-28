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
import importlib.resources
import os
from io import open
from unittest.mock import ANY, MagicMock

import cherrypy
from cherrypy_foundation.passwd import check_password
from parameterized import parameterized, parameterized_class
from sqlalchemy.exc import IntegrityError

import rdiffweb.test
from rdiffweb.core import authorizedkeys
from rdiffweb.core.model import Message, RepoObject, SshKey, UserObject


class UserObjectTest(rdiffweb.test.WebCase):
    def _read_ssh_key(self):
        """Readthe pub key from test packages"""
        filename = importlib.resources.files('rdiffweb.core.tests') / 'test_publickey_ssh_rsa.pub'
        with open(filename, 'r', encoding='utf8') as f:
            return f.readline()

    def _read_authorized_keys(self):
        """Read the content of test_authorized_keys"""
        filename = importlib.resources.files('rdiffweb.core.tests') / 'test_authorized_keys'
        with open(filename, 'r', encoding='utf8') as f:
            return f.read()

    def setUp(self):
        super().setUp()
        self.listener = MagicMock()
        cherrypy.engine.subscribe('access_token_added', self.listener.access_token_added, priority=50)
        cherrypy.engine.subscribe('authorizedkey_added', self.listener.authorizedkey_added, priority=50)
        cherrypy.engine.subscribe('queue_mail', self.listener.queue_mail, priority=50)
        cherrypy.engine.subscribe('user_adding', self.listener.user_adding, priority=50)
        cherrypy.engine.subscribe('user_added', self.listener.user_added, priority=50)
        cherrypy.engine.subscribe('user_updating', self.listener.user_updating, priority=50)
        cherrypy.engine.subscribe('user_updated', self.listener.user_updated, priority=50)
        cherrypy.engine.subscribe('user_deleted', self.listener.user_deleted, priority=50)
        cherrypy.engine.subscribe('user_login', self.listener.user_login, priority=50)
        cherrypy.engine.subscribe('user_password_changed', self.listener.user_password_changed, priority=50)
        cherrypy.engine.subscribe('repo_added', self.listener.repo_added, priority=50)
        cherrypy.engine.subscribe('repo_deleted', self.listener.repo_deleted, priority=50)

    def tearDown(self):
        cherrypy.engine.unsubscribe('access_token_added', self.listener.access_token_added)
        cherrypy.engine.unsubscribe('authorizedkey_added', self.listener.authorizedkey_added)
        cherrypy.engine.unsubscribe('queue_mail', self.listener.queue_mail)
        cherrypy.engine.unsubscribe('user_adding', self.listener.user_adding)
        cherrypy.engine.unsubscribe('user_added', self.listener.user_added)
        cherrypy.engine.unsubscribe('user_updating', self.listener.user_updating)
        cherrypy.engine.unsubscribe('user_updated', self.listener.user_updated)
        cherrypy.engine.unsubscribe('user_deleted', self.listener.user_deleted)
        cherrypy.engine.unsubscribe('user_login', self.listener.user_login)
        cherrypy.engine.unsubscribe('user_password_changed', self.listener.user_password_changed)
        cherrypy.engine.unsubscribe('repo_added', self.listener.repo_added)
        cherrypy.engine.unsubscribe('repo_deleted', self.listener.repo_deleted)
        return super().tearDown()

    def test_add_user(self):
        """Add user to database."""
        userobj = UserObject.add_user('joe')
        userobj.commit()
        self.assertIsNotNone(UserObject.get_user('joe'))
        # Check if listener called
        self.listener.user_added.assert_called_once_with(userobj)

    def test_add_user_updated_by_listener(self):
        """Add user to database."""

        # Given a listener with side effet
        def change_user_obj(userobj):
            userobj.user_root = '/new/value'

        self.listener.user_adding.side_effect = change_user_obj
        # When adding user
        userobj = UserObject.add_user('joe')
        userobj.commit()
        self.assertIsNotNone(UserObject.get_user('joe'))
        # Then lister get called
        self.listener.user_adding.assert_called_once_with(userobj)
        self.listener.user_added.assert_called_once_with(userobj)
        # Then object was updated by listener
        self.assertEqual('/new/value', userobj.user_root)

    def test_add_user_with_duplicate(self):
        """Add user to database."""
        user = UserObject.add_user('denise')
        user.commit()
        self.listener.user_added.reset_mock()
        with self.assertRaises(IntegrityError) as ctx:
            UserObject.add_user('denise').commit()
        # Check if listener called
        self.listener.user_added.assert_not_called()
        # Then the right contrains is identified
        self.assertEqual('user_username_index', ctx.exception.constraint.name)

    def test_add_user_with_duplicate_caseinsensitive(self):
        """Add user to database."""
        user = UserObject.add_user('denise')
        user.commit()
        self.listener.user_added.reset_mock()
        with self.assertRaises(IntegrityError) as ctx:
            UserObject.add_user('dEnIse').commit()
        # Check if listener called
        self.listener.user_added.assert_not_called()
        # Then the right contrains is identified
        self.assertEqual('user_username_index', ctx.exception.constraint.name)

    def test_add_user_with_password(self):
        """Add user to database with password."""
        userobj = UserObject.add_user('jo', 'password')
        userobj.commit()
        self.assertIsNotNone(UserObject.get_user('jo'))
        # Check if listener called
        self.listener.user_added.assert_called_once_with(userobj)

    def test_add_user_rejects_password_over_configured_maximum(self):
        # Given a password longer than the configured maximum
        max_length = cherrypy.tree.apps[''].cfg.password_max_length
        password = 'x' * (max_length + 1)

        # When adding a user with that password
        # Then validation rejects it before the password hash is computed
        with self.assertRaisesRegex(ValueError, 'Password must have between'):
            UserObject.add_user('password-too-long', password)

        self.assertIsNone(UserObject.get_user('password-too-long'))

    def test_delete_admin_user(self):
        # Trying to delete admin user should raise an error.
        userobj = UserObject.get_user('admin')
        with self.assertRaises(ValueError):
            userobj.delete()

    def test_users(self):
        # Check admin exists
        self.assertEqual(1, UserObject.query.count())
        # Create user.
        user = UserObject.add_user('annik')
        user.commit()
        users = UserObject.query.all()
        self.assertEqual(2, len(users))
        self.assertEqual('annik', users[1].username)
        # Then 2 user exists
        self.assertEqual(2, UserObject.query.count())

    def test_get_user(self):
        # Create new user
        user = UserObject.add_user('bernie', 'my-password')
        user.user_root = self.testcases
        user.role = UserObject.ADMIN_ROLE
        user.email = 'bernie@gmail.com'
        user.refresh_repos()
        user.commit()
        self.assertEqual(['broker-repo', 'testcases'], sorted([r.name for r in user.repo_objs]))
        user.repo_objs[0].maxage = -1
        user.repo_objs[1].maxage = 3
        user.commit()

        # Get user record.
        obj = UserObject.get_user('bernie')
        self.assertIsNotNone(obj)
        self.assertEqual('bernie', obj.username)
        self.assertEqual('bernie@gmail.com', obj.email)
        self.assertEqual(['broker-repo', 'testcases'], sorted([r.name for r in obj.repo_objs]))
        self.assertEqual(self.testcases, obj.user_root)
        self.assertEqual(True, obj.is_admin)
        self.assertEqual(UserObject.ADMIN_ROLE, obj.role)

        # Get repo object
        self.assertEqual('broker-repo', obj.repo_objs[0].name)
        self.assertEqual(-1, obj.repo_objs[0].maxage)
        self.assertEqual('testcases', obj.repo_objs[1].name)
        self.assertEqual(3, obj.repo_objs[1].maxage)

    def test_get_user_case_insensitive(self):
        userobj1 = UserObject.get_user(self.USERNAME)
        userobj2 = UserObject.get_user(self.USERNAME.lower())
        userobj3 = UserObject.get_user(self.USERNAME.upper())
        self.assertEqual(userobj1, userobj2)
        self.assertEqual(userobj2, userobj3)

    def test_get_user_with_invalid_user(self):
        self.assertIsNone(UserObject.get_user('invalid'))

    def test_get_set(self):
        user = UserObject.add_user('larry', 'password')
        user.add().commit()
        self.listener.repo_added.reset_mock()

        self.assertEqual('', user.email)
        self.assertEqual([], user.repo_objs)
        self.assertEqual('', user.user_root)
        self.assertEqual(False, user.is_admin)
        self.assertEqual(UserObject.USER_ROLE, user.role)

        user.user_root = self.testcases
        user.refresh_repos()
        user.flush()
        self.listener.user_updating.assert_called_with(user, {'user_root': ['', self.testcases]})
        self.listener.user_updated.assert_not_called()
        user.commit()
        self.listener.user_updated.assert_called_with(user, {'user_root': ['', self.testcases]})
        # Then repositories found on disk are published as added once committed.
        self.assertEqual(self.listener.repo_added.call_count, 2)
        self.listener.repo_deleted.assert_not_called()
        self.listener.user_updated.reset_mock()
        user = UserObject.get_user('larry')
        user.role = UserObject.ADMIN_ROLE
        user.commit()
        self.listener.user_updated.assert_called_with(user, {'role': [UserObject.USER_ROLE, UserObject.ADMIN_ROLE]})
        self.listener.user_updated.reset_mock()
        user = UserObject.get_user('larry')
        user.email = 'larry@gmail.com'
        user.commit()
        self.listener.user_updated.assert_called_with(user, {'email': ['', 'larry@gmail.com']})
        self.listener.user_updated.reset_mock()

        self.assertEqual('larry@gmail.com', user.email)
        self.assertEqual(['broker-repo', 'testcases'], sorted([r.name for r in user.repo_objs]))
        self.assertEqual(self.testcases, user.user_root)
        self.assertEqual(True, user.is_admin)
        self.assertEqual(UserObject.ADMIN_ROLE, user.role)

    def test_set_role_null(self):
        # Given a user
        user = UserObject.add_user('annik', 'password')
        user.add().commit()
        # When trying to set the role to null
        user.role = None
        # Then an exception is raised
        with self.assertRaises(Exception):
            user.add().commit()

    @parameterized.expand(
        [
            (-1, True),
            (0, True),
            (5, False),
            (10, False),
            (15, False),
        ]
    )
    def test_is_admin(self, role, expected_is_admin):
        # Given a user
        user = UserObject.add_user('annik', 'password')
        # When setting the role value
        user.role = role
        user.commit()
        # Then the is_admin value get updated too
        self.assertEqual(expected_is_admin, user.is_admin)

    @parameterized.expand(
        [
            (-1, True),
            (0, True),
            (5, True),
            (10, False),
            (15, False),
        ]
    )
    def test_is_maintainer(self, role, expected_is_maintainer):
        # Given a user
        user = UserObject.add_user('annik', 'password')
        # When setting the role value
        user.role = role
        user.commit()
        # Then the is_admin value get updated too
        self.assertEqual(expected_is_maintainer, user.is_maintainer)

    def test_set_password_update(self):
        # Given a user in database with a password
        userobj = UserObject.add_user('annik', 'password')
        userobj.commit()
        self.listener.user_password_changed.reset_mock()
        # When updating the user's password
        userobj.set_password('new_password')
        userobj.commit()
        # Then password is SSHA
        self.assertTrue(check_password('new_password', userobj.hash_password))
        # Check if listener called
        self.listener.user_password_changed.assert_called_once_with(userobj)

    def test_delete_user(self):
        # Given an existing user in database with some data
        userobj = UserObject.add_user('vicky', password='test123', user_root=os.path.join(self.testcases, 'testcases'))
        userobj.add_authorizedkey(self._read_ssh_key())
        userobj.add_access_token('test')
        userobj.refresh_repos()
        userobj.commit()
        self.assertTrue(userobj.authorizedkeys)
        self.assertTrue(userobj.tokens)
        self.assertTrue(userobj.repo_objs)
        userobj.repo_objs[0].add_message(Message(body='foo bar', author=userobj))
        userobj.commit()
        # Wait for login message to be logged
        cherrypy.scheduler.wait_for_jobs()
        # When deleting that user
        userobj.delete()
        userobj.commit()
        # Then user it no longer in database
        self.assertIsNone(UserObject.get_user('vicky'))
        # Then listner was called
        self.listener.user_deleted.assert_called_once_with('vicky')

    @parameterized.expand(
        [
            ('empty', ''),
            ('spaces', '  '),
            ('newline', '\n'),
        ]
    )
    def test_set_password(self, unused, new_password):
        """Expect error when trying to update password of invalid user."""
        userobj = UserObject.add_user('john')
        userobj.commit()
        with self.assertRaises(ValueError):
            self.assertFalse(userobj.set_password(new_password))

    def test_disk_quota(self):
        """
        Just make a call to the function.
        """
        userobj = UserObject.get_user(self.USERNAME)
        userobj.disk_quota

    def test_disk_usage(self):
        """
        Just make a call to the function.
        """
        userobj = UserObject.get_user(self.USERNAME)
        disk_usage = userobj.disk_usage
        self.assertIsInstance(disk_usage, int)

    def test_add_authorizedkey(self):
        """
        Add an ssh key for a user without an authorizedkey file.
        """
        # Read the pub key
        key = self._read_ssh_key()
        # Add the key to the user
        userobj = UserObject.get_user(self.USERNAME)
        userobj.add_authorizedkey(key)
        self.listener.user_updated.reset_mock()
        self.listener.authorizedkey_added.reset_mock()
        userobj.commit()

        # validate
        keys = list(userobj.authorizedkeys)
        self.assertEqual(len(keys), 1)
        self.assertEqual(1, len(keys), "expecting one key")
        self.assertEqual("3c:99:ed:a7:82:a8:71:09:2c:15:3d:78:4a:8c:11:99", keys[0].fingerprint)

        # Then listener should be called.
        self.listener.user_updated.assert_called_with(userobj, {'authorizedkeys': [[], [ANY]]})
        self.listener.authorizedkey_added.assert_called_with(
            userobj, "3c:99:ed:a7:82:a8:71:09:2c:15:3d:78:4a:8c:11:99", "ikus060@ikus060-t530"
        )

    def test_add_authorizedkey_limit(self):
        # Given a user at the configured SSH-key limit
        userobj = UserObject.get_user(self.USERNAME)
        cfg = cherrypy.tree.apps[''].cfg
        original_limit = cfg.max_ssh_keys
        cfg.max_ssh_keys = 1
        try:
            key = self._read_ssh_key()
            userobj.add_authorizedkey(key)
            userobj.commit()

            # When adding another SSH key
            with self.assertRaisesRegex(ValueError, r'Maximum number of SSH keys \(1\) reached'):
                userobj.add_authorizedkey(key)

            # Then no SSH key beyond the configured maximum is created
            self.assertEqual(1, len(list(userobj.authorizedkeys)))
        finally:
            cfg.max_ssh_keys = original_limit

    def _add_duplicate_key(self, username, key, comment=None):
        """
        Attempt to persist an SSH key for the given user from a fresh session.

        The user's `authorizedkeys` collection is not loaded: loading it would bring the
        already persisted SshKey into this session and SQLAlchemy would warn about the
        identity conflict. The key is attached by `userid`, so only the database
        constraint decides whether the duplicate is accepted.
        """
        UserObject.session.remove()
        userobj = UserObject.get_user(username)
        sshkey = SshKey.from_authorizedkey(data=key, comment=comment)
        sshkey.userid = userobj.id
        sshkey.add()

    def test_add_authorizedkey_duplicate(self):
        # Read the pub key
        key = self._read_ssh_key()
        # Given a user with a SSH Key
        userobj = UserObject.get_user(self.USERNAME)
        userobj.add_authorizedkey(key)
        userobj.commit()
        self.listener.user_updated.reset_mock()

        # When adding the same identical key in a fresh session.
        # Then an error is raised
        with self.assertRaises(IntegrityError) as ctx:
            self._add_duplicate_key(self.USERNAME, key)
            UserObject.session.commit()
        self.assertIn(ctx.exception.constraint.name, ['sshkey_fingerprint_index', 'sshkeys_pkey'])

        # Then listener is not called.
        self.listener.user_updated.assert_not_called()

    def test_add_authorizedkey_duplicate_new_comment(self):
        # Read the pub key
        key = self._read_ssh_key()
        # Given a user with a SSH Key
        userobj = UserObject.get_user(self.USERNAME)
        userobj.add_authorizedkey(key)
        userobj.commit()

        # When adding the same key with a different comment in a fresh session.
        # Then an error is raised
        with self.assertRaises(IntegrityError) as ctx:
            self._add_duplicate_key(self.USERNAME, key, comment="new comment")
            UserObject.session.commit()
        self.assertIn(ctx.exception.constraint.name, ['sshkey_fingerprint_index', 'sshkeys_pkey'])

    def test_add_authorizedkey_duplicate_new_user(self):
        # Read the pub key
        key = self._read_ssh_key()
        # Given a user with a SSH Key
        userobj = UserObject.get_user(self.USERNAME)
        userobj.add_authorizedkey(key)
        userobj.commit()

        # When adding the same key to a different user in a fresh session.
        # Then an error is raised
        newuser = UserObject.add_user("newuser")
        newuser.commit()
        with self.assertRaises(IntegrityError) as ctx:
            self._add_duplicate_key("newuser", key, comment="new comment")
            UserObject.session.commit()
        self.assertIn(ctx.exception.constraint.name, ['sshkey_fingerprint_index', 'sshkeys_pkey'])

    def test_delete_authorizedkey(self):
        """
        Remove an ssh key for a user without authorizedkey file.
        """
        # Update user with ssh keys.
        data = self._read_authorized_keys()
        userobj = UserObject.get_user(self.USERNAME)
        for line in data.splitlines():
            key = authorizedkeys.AuthorizedKey(line)
            if not key:
                continue
            try:
                userobj.add_authorizedkey(key.getvalue())
            except ValueError:
                # Some ssh key in the testing file are not valid.
                pass
        userobj.commit()

        # Get the keys
        keys = list(userobj.authorizedkeys)
        self.assertEqual(2, len(keys))

        # Remove a key
        userobj.delete_authorizedkey("9a:f1:69:3c:bc:5a:cd:02:5e:33:bc:cd:c0:01:eb:4c")
        userobj.commit()

        # Validate
        keys = list(userobj.authorizedkeys)
        self.assertEqual(1, len(keys))

    def test_repo_objs(self):
        # Given a user with a list of repositories
        userobj = UserObject.get_user(self.USERNAME)
        repos = sorted(userobj.repo_objs, key=lambda r: r.name)
        self.assertEqual(['broker-repo', 'testcases'], [r.name for r in repos])
        # When deleting a repository empty list
        repos[1].delete()
        repos[1].commit()
        # Then the repository is removed from the list.
        self.assertEqual(['broker-repo'], sorted([r.name for r in userobj.repo_objs]))

    def test_refresh_repos_without_delete(self):
        # Given a user with invalid repositories
        userobj = UserObject.get_user(self.USERNAME)
        RepoObject.query.delete()
        RepoObject(user=userobj, repopath='invalid').add().commit()
        self.assertEqual(['invalid'], sorted([r.name for r in userobj.repo_objs]))
        self.listener.repo_added.reset_mock()
        # When updating the repository list without deletion
        userobj.refresh_repos()
        userobj.commit()
        # Then the list invlaid the invalid repo and new repos
        self.assertEqual(['broker-repo', 'invalid', 'testcases'], sorted([r.name for r in userobj.repo_objs]))
        # Then only the new repositories are published as added.
        self.assertEqual(
            sorted(c.args[1] for c in self.listener.repo_added.call_args_list),
            ['broker-repo', 'testcases'],
        )
        self.listener.repo_deleted.assert_not_called()

    def test_refresh_repos_with_delete(self):
        # Given a user with invalid repositories
        userobj = UserObject.get_user(self.USERNAME)
        RepoObject.query.delete()
        RepoObject(user=userobj, repopath='invalid').add().commit()
        self.assertEqual(['invalid'], sorted([r.name for r in userobj.repo_objs]))
        self.listener.repo_added.reset_mock()
        self.listener.repo_deleted.reset_mock()
        # When updating the repository list without deletion
        userobj.refresh_repos(delete=True)
        userobj.commit()
        # Then the list invlaid the invalid repo and new repos
        userobj.expire()
        self.assertEqual(['broker-repo', 'testcases'], sorted([r.name for r in userobj.repo_objs]))
        # Then new repositories are published as added and the invalid one as deleted.
        self.assertEqual(
            sorted(c.args[1] for c in self.listener.repo_added.call_args_list),
            ['broker-repo', 'testcases'],
        )
        self.listener.repo_deleted.assert_called_once_with(userobj, 'invalid')

    def test_refresh_repos_with_single_repo(self):
        # Given a user with invalid repositories
        userobj = UserObject.get_user(self.USERNAME)
        userobj.user_root = os.path.join(self.testcases, 'testcases')
        # When updating the repository list without deletion
        userobj.refresh_repos(delete=True)
        userobj.commit()
        # Then the list invlaid the invalid repo and new repos
        userobj.expire()
        self.assertEqual([''], sorted([r.name for r in userobj.repo_objs]))

    def test_refresh_repos_with_concurrent_insert(self):
        # Given a user with no repository in database.
        RepoObject.query.delete()
        RepoObject.session.commit()
        userobj = UserObject.get_user(self.USERNAME)
        # Load the repository list (snapshot) before another request inserts repositories.
        self.assertEqual([], [r.name for r in userobj.repo_objs])
        # Given another request inserted the repositories on disk in the meantime.
        for repopath in ['broker-repo', 'testcases']:
            RepoObject.session.execute(
                RepoObject.__table__.insert().values(UserID=userobj.id, RepoPath=repopath, keepdays='-1')
            )
        # When refreshing the repository list with the stale snapshot.
        self.assertFalse(userobj.refresh_repos())
        # Then the collection is refreshed before commit and contains both repositories once.
        self.assertEqual(['broker-repo', 'testcases'], sorted([r.name for r in userobj.repo_objs]))
        userobj.commit()
        # Then nothing is published as added, since the other request already inserted them.
        self.listener.repo_added.assert_not_called()

    def test_refresh_repos_with_empty_userroot(self):
        # Given a user with valid repositories relative to root
        userobj = UserObject.get_user(self.USERNAME)
        for repo in userobj.repo_objs:
            repo.repopath = self.testcases[1:] + '/' + repo.repopath
            repo.add().commit()
        userobj.user_root = '/'
        userobj.add().commit()
        self.assertEqual(['in_progress', 'ok'], sorted([r.status[0] for r in userobj.repo_objs]))
        # When updating it's userroot directory to an empty value
        userobj.user_root = ''
        userobj.add().commit()
        UserObject.session.expire_all()
        # Then close session
        cherrypy.db.clear_sessions()
        # Then repo status is "broken"
        userobj = UserObject.get_user(self.USERNAME)
        self.assertFalse(userobj.valid_user_root())
        self.assertEqual(['broken', 'broken'], [r.status[0] for r in userobj.repo_objs])

    @parameterized.expand(
        [
            ('test1', True),
            ('123456', False),
            ('1foo', False),
            ('foo bar', False),
            ('foo@', False),
            ('foo#', False),
            ('foo!', False),
        ]
    )
    def test_users_username_nan_ck(self, username, success):
        # Given a username
        # When creating the user
        userobj = UserObject.add_user(username)
        # Then it's working or it fail.
        if success:
            userobj.commit()
        else:
            with self.assertRaises(IntegrityError) as ctx:
                userobj.commit()
            UserObject.session.rollback()
            self.assertIn('users_username_nan_ck', str(ctx.exception))


# password: test
@parameterized_class(
    [
        {
            'default_config': {
                'admin-password': '{SSHA}wbSK4hlEX7mtGJplFi2oN6ABm6Y3Bo1e',
            },
        },
        {
            'default_config': {
                'admin-password': '$argon2id$v=19$m=65536,t=3,p=4$N2FmDyCNjY/MTreAOWluLw$BbKVcHt99Jf5yeTbFcJhwJpcEtSSNCB1ru4D+Vvm+JM'
            },
        },
        {
            'default_config': {
                'admin-password': 'test',
            }
        },
    ]
)
class UserObjectWithAdminPassword(rdiffweb.test.WebCase):
    def setUp(self):
        # Do nothing - We need to skip the default setup to avoid deleting the records.
        pass

    def test_create_admin_user(self):
        # Given admin-password is configure
        # When database get created
        # Then admin user get created with 'test' password
        userobj = UserObject.get_user(self.USERNAME)
        self.assertIsNotNone(userobj)
        self.assertTrue(check_password('test', userobj.hash_password))

        # Given admin-password is configure
        # When trying to update admin password
        # Then an exception is raised
        userobj = UserObject.get_user(self.USERNAME)
        with self.assertRaises(ValueError):
            userobj.set_password('newpassword')


class UserObjectWithoutAdminPassword(rdiffweb.test.WebCase):
    def setUp(self):
        # Do nothing - We need to skip the default setup to avoid deleting the records.
        pass

    def tearDown(self):
        # Do nothing - We need to makre sure the database is not drop.
        pass

    def test_create_admin_user_without_password(self):
        # Given an existing admin user with a password
        userobj = UserObject.get_user(self.USERNAME)
        userobj.hash_password = '{SSHA}wbSK4hlEX7mtGJplFi2oN6ABm6Y3Bo1e'  # test
        # When application restart, create_admin_user is called again
        user = UserObject.create_admin_user(self.USERNAME, None)
        user.commit()
        # Then user password must not be replaced
        self.assertTrue(check_password('test', user.hash_password))

    @parameterized.expand(
        [
            'puy3qjRWjpCn',
            '$argon2id$v=19$m=65536,t=3,p=4$L91u8sX4ecyrbUSqvmb/FA$GOGR5uPmQmla6H62e5yKKNCRa7sY6d2Hxmly/eAXe6Q',
            '{SSHA}3RkZu26wF8xSHInMcK8P/9wqqU1aCzie',
        ]
    )
    def test_create_admin_user_with_password(self, new_password):
        # Given an existing admin user with a password
        userobj = UserObject.get_user(self.USERNAME)
        userobj.hash_password = '{SSHA}wbSK4hlEX7mtGJplFi2oN6ABm6Y3Bo1e'  # test
        # When application restart, create_admin_user is called again with a password
        user = UserObject.create_admin_user(self.USERNAME, new_password)
        user.commit()
        # Then user password get replaced
        self.assertTrue(check_password('puy3qjRWjpCn', user.hash_password))
