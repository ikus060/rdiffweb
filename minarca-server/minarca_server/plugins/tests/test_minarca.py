# Copyright (C) 2026 IKUS Software. All rights reserved.
# IKUS Software inc. PROPRIETARY/CONFIDENTIAL.
# Use is subject to license terms.
"""
Created on Jan 23, 2016

@author: Patrik Dufresne <patrik@ikus-soft.com>
"""

import os
import unittest

if os.name == "nt":
    raise unittest.SkipTest("only working on Linux")

import grp
import pwd
import shlex
import stat
import unittest
from base64 import b64encode
from importlib.resources import files
from io import open
from unittest.mock import MagicMock, patch

import cherrypy
import minarca_server
import minarca_server.tests
import responses
from sqlalchemy import text

from rdiffweb.core.authorizedkeys import AuthorizedKey
from rdiffweb.core.model import SshKey, UserObject


class MinarcaApplicationTestPageAdminUsers(minarca_server.tests.AbstractMinarcaTest):
    login = True

    def test_create_new_user(self):
        # Given an administrator authenticated
        # When creating a new user in Minarca
        self.getPage(
            "/admin/users/",
            method="POST",
            body={
                'username': 'patrik',
                'fullname': 'Patrik Dufresne',
                'password': 'this is my long password',
            },
        )
        self.assertStatus(303)
        self.getPage("/admin/users/")
        # Then no error are displayed to the user
        self.assertNotInBody('alert-danger')
        # Then succes message is displayed
        self.assertInBody('User added successfully.')
        # Then user get added in database
        userobj = UserObject.get_user('patrik')
        self.assertEqual(self.base_dir + '/patrik', userobj.user_root)


class MinarcaPluginTest(minarca_server.tests.AbstractMinarcaTest):
    basic_headers = [("Authorization", "Basic " + b64encode(b"admin:admin123").decode('ascii'))]

    login = True

    def setUp(self):
        super().setUp()
        self._quota = {}
        self.listener = MagicMock()
        cherrypy.engine.subscribe('user_deleted', self.listener.user_deleted, priority=999)

    def tearDown(self):
        cherrypy.engine.unsubscribe('user_deleted', self.listener.user_deleted)
        return super().tearDown()

    def test_add_user_without_user_root(self):
        # Given a minarca base dir
        self.assertIsNotNone(self.app.cfg.minarca_user_base_dir)
        # When adding a new user without specific user_root
        user = UserObject.add_user("mtest1", "pr3j5Dwi").add()
        user.commit()
        # Then user root directory is defined within the base dir
        user = UserObject.get_user('mtest1')
        self.assertEqual(os.path.join(self.base_dir, 'mtest1'), user.user_root)

    def test_add_user_with_user_root(self):
        # Given a minarca base dir
        self.assertIsNotNone(self.app.cfg.minarca_user_base_dir)
        # When adding a new user with a specific user_root
        user = UserObject.add_user("mtest2", "pr3j5Dwi").add()
        user.user_root = "/home/mtest2"
        user.commit()
        # Then user root is updated to be within the base dir
        user = UserObject.get_user('mtest2')
        self.assertEqual(os.path.join(self.base_dir, 'mtest2'), user.user_root)

    def test_default_config(self):
        self.assertEqual("default", self.app.cfg.default_theme)
        self.assertIn("minarca.ico", self.app.cfg.favicon)
        self.assertEqual("Minarca", self.app.cfg.footer_name)
        self.assertEqual("Minarca", self.app.cfg.header_name)
        self.assertIn("minarca_logo.png", self.app.cfg.header_logo)
        self.assertIn("minarca_server/bg.jpg", self.app.cfg.login_bg)
        self.assertEqual("/var/log/minarca/access.log", self.app.cfg.log_access_file)
        # log_file get overriden by testcase. So dont validate it.
        self.assertIsNotNone(self.app.cfg.log_file)
        self.assertIn('minarca', self.app.cfg.welcome_msg[''])
        self.assertIn('minarca', self.app.cfg.welcome_msg['fr'])

    def test_get_api_minarca(self):
        self.getPage("/api/minarca", headers=self.basic_headers)
        # Check version
        self.assertInBody('version')
        # Check remoteHost
        self.assertInBody('remotehost')
        self.assertInBody('127.0.0.1')
        # Check identity
        self.assertInBody('identity')

    def test_get_api_minarca_with_reverse_proxy(self):
        # When behind an apache reverse proxy, minarca server should make use
        # of the Header to determine the public hostname provided.
        headers = [
            ('Host', 'sestican.patrikdufresne.com'),
            ('X-Forwarded-For', '10.255.1.106'),
            ('X-Forwarded-Host', 'junk.patrikdufresne.com'),
            ('X-Forwarded-Server', '10.255.1.106'),
        ]

        self.getPage("/api/minarca", headers=self.basic_headers + headers)
        self.assertInBody('remotehost')
        self.assertInBody('sestican.patrikdufresne.com')

    def test_get_home(self):
        """
        Given an empty minarca_quota_api_url
        When location page get request
        Then the disk usage is repported using the default behaviour.
        """
        # Make sure disk usage fall back to default behaviour.
        self.getPage('/home/admin/')
        self.assertStatus(200)
        self.assertInBody('Storage')

    def test_get_disk_usage(self):
        # Given an empty minarca_quota_api_url
        # When disk usage get requested
        userobj = UserObject.add_user('bob')
        userobj.commit()
        # Then the disk usage is repported using the default behaviour.
        self.assertIsNotNone(userobj.disk_quota)
        self.assertIsNotNone(userobj.disk_usage)

    def test_set_disk_quota(self):
        # Given an empty minarca_quota_api_url
        # When trying to set disk quota
        userobj = UserObject.add_user('bob')
        # Then setting disk_quota does nothing
        userobj.disk_quota = 12345
        userobj.commit()

    def test_delete_user_with_delete_data(self):
        # Given a user with data
        admin = UserObject.get_user(self.USERNAME)
        myuser = UserObject.add_user('my-user', user_root=admin.user_root).add()
        myuser.refresh_repos()
        myuser.commit()
        self.assertTrue(myuser.repo_objs)
        self.assertTrue(os.listdir(admin.user_root))
        self.listener.user_deleted.reset_mock()
        # When deleting the user with data
        myuser.schedule_delete(delete_data=True)
        myuser.commit()
        cherrypy.scheduler.wait_for_jobs()
        # Then the user is deleted
        myuser = UserObject.get_user('my-user')
        self.assertIsNone(myuser)
        # Then the data is also deleted
        self.assertFalse(os.listdir(admin.user_root))
        # Then the listener was called - if not called an exception occured.
        self.listener.user_deleted.assert_called_once_with('my-user')


class MinarcaAdminLogView(minarca_server.tests.AbstractMinarcaTest):
    default_config = {
        'minarca-quota-api-url': 'http://localhost:8081',
    }

    login = True

    @classmethod
    def setup_class(cls):
        super().setup_class()
        with open(os.path.join(cls.base_dir, 'server.log'), 'w') as f:
            f.write(
                '[2022-11-15 04:58:41,056][INFO   ][112.4.177.132][admin][CP Server Thread-4][activity] adding new user [oro]\n'
            )
        with open(os.path.join(cls.base_dir, 'shell.log'), 'w') as f:
            f.write(
                '[2023-02-15 13:36:34,494][INFO   ][192.222.177.77][mike][MainThread][minarca_server.shell] running command [/usr/bin/rdiff-backup-2.2 --server] in jail [/backups/mike]\n'
            )

    def test_admin_logs(self):
        # Given server, shell and quota logs file
        # When querying the system logs
        self.getPage('/admin/logs/')
        # Then page return without error
        self.assertStatus(200)
        # When browsing to minarca shell logs file
        self.getPage('/admin/logs/?name=minarca_shell')
        # Then page return without error
        self.assertStatus(200)
        # Then page contains our log data
        self.assertInBody('running command [/usr/bin/rdiff-backup-2.2 --server] in jail [/backups/mike]')
        # Then downloading the glof file
        self.getPage('/admin/logs/raw?name=minarca_shell')
        # Then page return without error
        self.assertStatus(200)
        # Then file get downloaded.
        self.assertInBody('running command [/usr/bin/rdiff-backup-2.2 --server] in jail [/backups/mike]')


class MinarcaPluginTestWithQuotaAPI(minarca_server.tests.AbstractMinarcaTest):
    default_config = {
        'minarca-quota-api-url': 'http://minarca:secret@localhost:8081/',
    }

    @responses.activate
    def test_set_disk_quota(self):
        # Given a valid use from database
        userobj = UserObject.add_user('bob')
        userobj.commit()
        # Given a mock quota-api
        responses.add(
            responses.POST,
            "http://minarca:secret@localhost:8081/quota/" + str(userobj.id),
            json={"avail": 2147483648, "used": 0, "size": 2147483648},
        )
        # When setting a new user quota
        quota = cherrypy.engine.publish('set_disk_quota', userobj, quota=1234567)
        self.assertEqual([1234567], quota)
        # Then webservice was called
        self.assertEqual(1, len(responses.calls))

    @responses.activate
    def test_update_userquota_401(self):
        userobj = UserObject.add_user('bob')
        userobj.commit()
        # Checks if exception is raised when authentication is failing.
        responses.add(responses.POST, "http://minarca:secret@localhost:8081/quota/" + str(userobj.id), status=401)
        # Make sure an exception is raised.
        quota = cherrypy.engine.publish('set_disk_quota', userobj, quota=1234567)
        self.assertEqual([0], quota)

    @responses.activate
    def test_get_disk_quota(self):
        """
        Check if value is available.
        """
        # Make sure an exception is raised.
        userobj = UserObject.add_user('bob')
        userobj.commit()
        # Checks if exception is raised when authentication is failing.
        responses.add(
            responses.GET,
            "http://minarca:secret@localhost:8081/quota/" + str(userobj.id),
            body='{"used": 1234, "size": 2147483648}',
        )
        # When querying the disk quota
        quota = cherrypy.engine.publish('get_disk_quota', userobj)
        # Then the quota is returned
        self.assertEqual([2147483648], quota)

    @responses.activate
    def test_get_disk_usage(self):
        """
        Check if value is available.
        """
        # Make sure an exception is raised.
        userobj = UserObject.add_user('bob')
        userobj.commit()
        # Checks if exception is raised when authentication is failing.
        responses.add(
            responses.GET,
            "http://minarca:secret@localhost:8081/quota/" + str(userobj.id),
            body='{"used": 1234, "size": 2147483648}',
        )
        # When querying the disk quota
        quota = cherrypy.engine.publish('get_disk_usage', userobj)
        # Then the quota is returned
        self.assertEqual([1234], quota)


class MinarcaPluginTestWithOwnerAndGroup(minarca_server.tests.AbstractMinarcaTest):
    default_config = {
        'MinarcaUserDirOwner': pwd.getpwuid(os.getuid()).pw_name,
        'MinarcaUserDirGroup': grp.getgrgid(os.getgid()).gr_name,
    }

    def _read_ssh_key(self, filename):
        filename = files(__package__) / filename
        with open(filename, 'r', encoding='utf8') as f:
            return f.readline()

    def assertAuthorizedKeys(self, expected):
        filename = os.path.join(self.base_dir, '.ssh', 'authorized_keys')
        with open(filename, 'r', encoding='utf-8') as f:
            data = f.read()
        self.assertEqual(data, expected)

    def test_get_authorized_key_options_with_hostile_username(self):
        """
        The username and user_root are interpolated within the `command=`
        option of the authorized_keys file. A hostile value must not be able
        to escape the `export` statement nor to define a different SSH forced
        command.
        """
        username = 'x",command="/bin/sh -c id>/tmp/pwned'
        user_root = "/backups/te'st"
        options = cherrypy.minarca._get_authorized_key_options(username, user_root)

        # Serialize the options and parse them back like sshd does.
        authorizedkey = AuthorizedKey(options=options, keytype='ssh-rsa', key='AAAAA', comment='comment')
        line = authorizedkey.getvalue()
        parsed = AuthorizedKey(line)

        # Then a single line is generated with a single `command` option
        # forcing minarca-shell; the export statement restore the exact
        # username and user_root.
        self.assertEqual(1, len(line.splitlines()))
        self.assertEqual(options, parsed.options)
        export_stmt, _, shell = parsed.options['command'].partition(';')
        self.assertEqual('/opt/minarca-server/minarca-shell', shell)
        self.assertEqual(
            ['export', 'MINARCA_USERNAME=' + username, 'MINARCA_USER_ROOT=' + user_root],
            shlex.split(export_stmt),
        )

    def test_add_key_with_hostile_username(self):
        """
        A username provisioned by an external directory (LDAP/OAuth) may
        contain newlines or SSH option characters. Simulate a database
        created before username validation existed. Such a user must be
        skipped to keep the authorized_keys file valid.
        """
        if UserObject.session.bind.dialect.name != 'sqlite':
            self.skipTest('requires sqlite to simulate a legacy database')
        key = self._read_ssh_key('test_publickey_ssh_rsa.pub')

        # Given a user with an SSH key.
        userobj = UserObject.add_user('testuser')
        userobj.commit()
        userobj.add_authorizedkey(key)
        userobj.commit()

        # When the username is replaced in database by a hostile one.
        conn = UserObject.session.connection()
        conn.execute(text('PRAGMA ignore_check_constraints = ON'))
        conn.execute(
            text('UPDATE users SET Username = :username WHERE UserID = :userid'),
            {'username': 'evil\nssh-rsa AAAAB3NzaC1yc2EAAAA evilmachine', 'userid': userobj.id},
        )

        # Then updating the authorized_keys file skips that key instead of
        # generating a line with injected options or an extra unrestricted
        # SSH key.
        cherrypy.minarca._update_authorized_keys()
        self.assertAuthorizedKeys('')
        # Discard the uncommitted change made to the database.
        UserObject.session.rollback()

    def test_update_authorized_keys(self):
        with patch('minarca_server.plugins.minarca.os.replace', wraps=os.replace) as replace:
            cherrypy.minarca._update_authorized_keys()

        target = os.path.join(self.base_dir, '.ssh', 'authorized_keys')
        replace.assert_called_once()
        temp_filename, target_filename = replace.call_args.args
        self.assertEqual(target, target_filename)
        self.assertEqual(os.path.dirname(target), os.path.dirname(temp_filename))
        self.assertEqual(stat.S_IRUSR | stat.S_IWUSR, os.stat(target).st_mode & 0o777)

    def test_update_authorized_keys_failure_preserves_existing_file(self):
        target = os.path.join(self.base_dir, '.ssh', 'authorized_keys')
        with open(target, 'w', encoding='utf-8') as f:
            f.write('existing authorized key data\n')

        with patch('minarca_server.plugins.minarca.os.replace', side_effect=OSError('rename failed')):
            with self.assertRaisesRegex(OSError, 'rename failed'):
                cherrypy.minarca._update_authorized_keys()

        with open(target, 'r', encoding='utf-8') as f:
            self.assertEqual('existing authorized key data\n', f.read())
        self.assertEqual(['authorized_keys'], os.listdir(os.path.dirname(target)))

    def test_add_key(self):
        # Given all the keys are drop
        SshKey.query.delete()
        SshKey.session.commit()

        # Read the key from a file
        key = self._read_ssh_key('test_publickey_ssh_rsa.pub')

        # Add the key to the user.
        userobj = UserObject.add_user('testuser')
        userobj.commit()
        userobj.add_authorizedkey(key)
        userobj.commit()

        # Validate
        self.assertAuthorizedKeys(
            f'''no-port-forwarding,no-X11-forwarding,no-agent-forwarding,no-pty,command="export MINARCA_USERNAME=testuser MINARCA_USER_ROOT={userobj.user_root};/opt/minarca-server/minarca-shell" ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABAQDDYeMPTCnRLFaLeSzsn++RD5jwuuez65GXrt9g7RYUqJka66cn7zHUhjDWx15fyEM3ikHGbmmWEP2csq11YCtvaTaz2GAnwcFNdt2NF0KGHMbE56Xq0eCkj1FCait/UyRBqkaFItYAoBdj4War9Xt+S5sV8qc5/TqTeku4Kg6ZBJRFCDHy6nR8Xf+tXiBrlfCnXvxamDI5kFP0B+npuBv+M4TjKFvwn5W8zYPPTEznilWnGvJFS71XwsOD/yHBGQb/Jz87aazNAeCznZRAJxfecJhgeChGZcGnXRAAdEeMbRyilYWaNquIpwrbNFElFlVf41EoDBk6woB8TeG0XFfz ikus060@ikus060-t530\n'''
        )

        # Update user's home
        user_root = os.path.join(self.base_dir, 'testing')
        userobj.user_root = user_root
        userobj.commit()

        # Validate
        self.assertAuthorizedKeys(
            f'''no-port-forwarding,no-X11-forwarding,no-agent-forwarding,no-pty,command="export MINARCA_USERNAME=testuser MINARCA_USER_ROOT={user_root};/opt/minarca-server/minarca-shell" ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABAQDDYeMPTCnRLFaLeSzsn++RD5jwuuez65GXrt9g7RYUqJka66cn7zHUhjDWx15fyEM3ikHGbmmWEP2csq11YCtvaTaz2GAnwcFNdt2NF0KGHMbE56Xq0eCkj1FCait/UyRBqkaFItYAoBdj4War9Xt+S5sV8qc5/TqTeku4Kg6ZBJRFCDHy6nR8Xf+tXiBrlfCnXvxamDI5kFP0B+npuBv+M4TjKFvwn5W8zYPPTEznilWnGvJFS71XwsOD/yHBGQb/Jz87aazNAeCznZRAJxfecJhgeChGZcGnXRAAdEeMbRyilYWaNquIpwrbNFElFlVf41EoDBk6woB8TeG0XFfz ikus060@ikus060-t530\n'''
        )

        # Deleting the user should delete it's keys
        userobj.delete()
        userobj.commit()

        # Validate
        self.assertAuthorizedKeys('')

    def test_add_key_with_rogue_name(self):
        # Given an SSH Key
        key = self._read_ssh_key('test_publickey_ssh_rsa.pub')

        # When adding an SSH Key with a newline
        userobj = UserObject.add_user('testuser')
        userobj.commit()
        userobj.add_authorizedkey(key, comment='comment\nrogue data')
        userobj.commit()

        # Then the new line get replace by space
        self.assertAuthorizedKeys(
            '''no-port-forwarding,no-X11-forwarding,no-agent-forwarding,no-pty,command="export MINARCA_USERNAME=testuser MINARCA_USER_ROOT=%s;/opt/minarca-server/minarca-shell" ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABAQDDYeMPTCnRLFaLeSzsn++RD5jwuuez65GXrt9g7RYUqJka66cn7zHUhjDWx15fyEM3ikHGbmmWEP2csq11YCtvaTaz2GAnwcFNdt2NF0KGHMbE56Xq0eCkj1FCait/UyRBqkaFItYAoBdj4War9Xt+S5sV8qc5/TqTeku4Kg6ZBJRFCDHy6nR8Xf+tXiBrlfCnXvxamDI5kFP0B+npuBv+M4TjKFvwn5W8zYPPTEznilWnGvJFS71XwsOD/yHBGQb/Jz87aazNAeCznZRAJxfecJhgeChGZcGnXRAAdEeMbRyilYWaNquIpwrbNFElFlVf41EoDBk6woB8TeG0XFfz comment rogue data\n'''
            % userobj.user_root
        )

    def test_add_key_disabled_user(self):
        # Given a user with an SSH Key
        userobj = UserObject.add_user('testuser')
        userobj.add_authorizedkey(self._read_ssh_key('test_publickey_ssh_rsa.pub'))
        userobj.commit()
        self.assertAuthorizedKeys(
            f'''no-port-forwarding,no-X11-forwarding,no-agent-forwarding,no-pty,command="export MINARCA_USERNAME=testuser MINARCA_USER_ROOT={userobj.user_root};/opt/minarca-server/minarca-shell" ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABAQDDYeMPTCnRLFaLeSzsn++RD5jwuuez65GXrt9g7RYUqJka66cn7zHUhjDWx15fyEM3ikHGbmmWEP2csq11YCtvaTaz2GAnwcFNdt2NF0KGHMbE56Xq0eCkj1FCait/UyRBqkaFItYAoBdj4War9Xt+S5sV8qc5/TqTeku4Kg6ZBJRFCDHy6nR8Xf+tXiBrlfCnXvxamDI5kFP0B+npuBv+M4TjKFvwn5W8zYPPTEznilWnGvJFS71XwsOD/yHBGQb/Jz87aazNAeCznZRAJxfecJhgeChGZcGnXRAAdEeMbRyilYWaNquIpwrbNFElFlVf41EoDBk6woB8TeG0XFfz ikus060@ikus060-t530\n'''
        )
        # When the user get disabled
        userobj.status = UserObject.STATUS_DISABLED
        userobj.commit()

        # Then the key is removed
        self.assertAuthorizedKeys('')
