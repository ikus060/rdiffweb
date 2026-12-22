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
import tempfile
import unittest

import configargparse
from parameterized import parameterized

from rdiffweb.core.config import PUBLIC_CIDRS, ConfigFileParser, parse_args


class TestParseArg(unittest.TestCase):
    def test_parse_args(self):
        args = parse_args(['--serverport', '8081'])
        self.assertEqual(args.server_port, 8081)

    def test_disk_usage_time_default(self):
        self.assertEqual('02:00', parse_args([]).disk_usage_time)

    def test_disk_usage_time_accepts_valid_time(self):
        self.assertEqual('04:30', parse_args(['--disk-usage-time', '04:30']).disk_usage_time)

    def test_disk_usage_time_none_disables_schedule(self):
        self.assertIsNone(parse_args(['--disk-usage-time', 'none']).disk_usage_time)
        self.assertIsNone(parse_args(['--disk-usage-time', 'NONE']).disk_usage_time)

    def test_disk_usage_time_blank_config_disables_schedule(self):
        args = parse_args([], config_file_contents='disk-usage-time=')
        self.assertIsNone(args.disk_usage_time)

    def test_disk_usage_time_rejects_invalid_value(self):
        with self.assertRaises(SystemExit):
            parse_args(['--disk-usage-time', '25:00'])

    def test_encryption_key_is_optional(self):
        self.assertIsNone(parse_args([]).encryption_key)

    def test_imap_allowed_servers_default_is_empty(self):
        self.assertEqual([], parse_args([]).imap_allowed_servers)

    def test_imap_allowed_servers_parses_hosts_and_networks(self):
        args = parse_args(['--imap-allowed-servers', 'imap.example.com, 192.0.2.10 10.0.0.0/8'])
        self.assertEqual(['imap.example.com', '192.0.2.10/32', '10.0.0.0/8'], args.imap_allowed_servers)

    def test_imap_allowed_servers_expands_public_shortcut(self):
        args = parse_args(['--imap-allowed-servers', 'public, 10.0.0.0/8'])
        self.assertEqual([*PUBLIC_CIDRS, '10.0.0.0/8'], args.imap_allowed_servers)

    def test_imap_allowed_servers_accepts_public_shortcut_case_insensitively(self):
        args = parse_args(['--imap-allowed-servers', 'PUBLIC'])
        self.assertEqual(PUBLIC_CIDRS, args.imap_allowed_servers)

    def test_imap_allowed_servers_rejects_invalid_entries(self):
        with self.assertRaises(SystemExit):
            parse_args(['--imap-allowed-servers', 'https://imap.example.com'])

    def test_encryption_key_accepts_hex_and_file(self):
        key = '0123456789abcdef0123456789abcdef'
        self.assertEqual(key, parse_args(['--encryption-key', key]).encryption_key)
        with tempfile.NamedTemporaryFile(mode='w+', encoding='ascii', delete=False) as key_file:
            key_file.write(key)
            key_file.flush()
            args = parse_args(['--encryption-key', key_file.name])
        os.unlink(key_file.name)
        self.assertEqual(key, args.encryption_key)

    def test_encryption_key_rejects_relative_file(self):
        with self.assertRaises(SystemExit):
            parse_args(['--encryption-key', 'relative-key-file'])
        with self.assertRaises(SystemExit):
            parse_args(['--encryption-key', './relative-key-file'])

    def test_encryption_key_rejects_unreadable_file(self):
        with self.assertRaises(SystemExit):
            parse_args(['--encryption-key', '/nonexistent/rdiffweb-encryption-key'])

    def test_welcome_msg(self, *args):
        # Test with old argument without dash (-)
        args = parse_args(['--welcomemsg', 'This is a message'])
        self.assertEqual(args.welcome_msg, {'': 'This is a message'})
        # Test with new argument
        args = parse_args(['--welcome-msg', 'This is a message'])
        self.assertEqual(args.welcome_msg, {'': 'This is a message'})
        # Test with locale value
        args = parse_args(['--welcome-msg', 'default', '--welcome-msg-fr', 'french', '--welcome-msg-ru', 'rusian'])
        self.assertEqual(args.welcome_msg, {'': 'default', 'fr': 'french', 'ru': 'rusian'})
        # Test with config file
        args = parse_args(args=[], config_file_contents='WelcomeMsg=default')
        self.assertEqual(args.welcome_msg, {'': 'default'})
        # Test with config file with locale
        args = parse_args(
            args=[], config_file_contents='WelcomeMsg=default\nWelcomeMsg[fr]=french\nWelcomeMsg[ru]=rusian'
        )
        self.assertEqual(args.welcome_msg, {'': 'default', 'fr': 'french', 'ru': 'rusian'})

    def test_ldap_add_user_default_role_with_default_value(self):
        args = parse_args([])
        self.assertEqual(args.add_user_default_role, 'user')

    def test_ldap_add_user_default_role_with_valu(self):
        for value in ['user', 'admin', 'maintainer']:
            args = parse_args(['--ldap-add-user-default-role', value])
            self.assertEqual(args.add_user_default_role, value)

    def test_ldap_add_user_default_role_with_invalid(self):
        with self.assertRaises(SystemExit):
            parse_args(['--ldap-add-user-default-role', 'invalid'])

    def test_ldap_add_user_default_userroot(self):
        args = parse_args(['--add-user-default-userroot', '/this/is/a/path'])
        self.assertEqual(args.add_user_default_userroot, '/this/is/a/path')

    def test_enable_ssh_keys_default(self):
        args = parse_args([])
        self.assertEqual(args.disable_ssh_keys, False)

    def test_enable_ssh_keys_with_enable(self):
        args = parse_args(['--disable-ssh-keys'])
        self.assertEqual(args.disable_ssh_keys, True)

    def test_max_access_tokens_config(self):
        # Given the default and a configured access-token limit
        default_args = parse_args([])
        configured_args = parse_args(['--max-access-tokens', '12'])

        # When reading the configuration values
        # Then the default is 100 and the option overrides it
        self.assertEqual(100, default_args.max_access_tokens)
        self.assertEqual(12, configured_args.max_access_tokens)

    def test_max_ssh_keys_config(self):
        # Given the default and a configured SSH-key limit
        default_args = parse_args([])
        configured_args = parse_args(['--max-ssh-keys', '12'])

        # When reading the configuration values
        # Then the default is 100 and the option overrides it
        self.assertEqual(100, default_args.max_ssh_keys)
        self.assertEqual(12, configured_args.max_ssh_keys)

    def test_password_score_allows_zero(self):
        # Given a score threshold of zero
        args = parse_args(['--password-score', '0'])

        # When parsing the option
        # Then zero is preserved to disable strength enforcement
        self.assertEqual(0, args.password_score)

    def test_config_file(self):
        args = parse_args([], config_file_contents='disable-ssh-keys=true')
        self.assertEqual(args.disable_ssh_keys, True)
        args = parse_args([], config_file_contents='disable_ssh_keys=true')
        self.assertEqual(args.disable_ssh_keys, True)

    def test_config_file_with_comments(self):
        args = parse_args([], config_file_contents='##########\n# this is a comment\nserver-host=0.0.0.0')
        self.assertEqual(args.server_host, "0.0.0.0")

    def test_config_timeout(self):
        args = parse_args(
            args=[],
            config_file_contents='session-idle-timeout=1\nsession-absolute-timeout=2\nsession-absolute-timeout=2\nsession-persistent-timeout=3',
        )
        self.assertEqual(args.session_idle_timeout, 1)
        self.assertEqual(args.session_absolute_timeout, 2)
        self.assertEqual(args.session_persistent_timeout, 3)

    @parameterized.expand(
        [
            ('oauth-auth-url',),
            ('oauth-token-url',),
            ('oauth-userinfo-url',),
            ('external-url',),
        ]
    )
    def test_config_invalid_url(self, config_key):
        # Given an invalud URL
        invalid_url = 'invalid'
        # When parding config
        # Then an error get raised.
        with self.assertRaises(SystemExit) as ctx:
            parse_args(
                args=[],
                config_file_contents=f'oauth-auth-url={invalid_url}\n',
            )
        self.assertIn('invalid URL value', str(ctx.exception.__context__))

    def test_test_config_valid(self):
        # Given a configuration file
        config_file_contents = """#This=is a comment
welcome-msg=This is a message
"""
        # when calling parser with "-t" for text mode.
        # Then application exit.
        with self.assertRaises(SystemExit) as ctx:
            parse_args(args=["-t"], config_file_contents=config_file_contents)
        # Then application exit 0 - success
        self.assertEqual(0, ctx.exception.code)

    def test_test_config_invalid(self):
        # Given a configuration file
        config_file_contents = """#This=is a comment
foo=bar
"""
        # when calling parser with "-t" for text mode.
        # Then application exit.
        with self.assertRaises(SystemExit) as ctx:
            parse_args(args=["-t"], config_file_contents=config_file_contents)
        # Then application exit 2 - invalid
        self.assertEqual(2, ctx.exception.code)


class TestConfigFileParser(unittest.TestCase):
    """
    Unit tests for the get_config() function
    """

    good_config_text = """ #This=is a comment
SpacesValue=is a setting with spaces
spaces setting=withspaces
CommentInValue=Value#this is a comment
NoValue=#This is a setting with no value
"""
    bad_config_texts = ['This#doesnt have an equals', 'This=more=than one equals']

    config_file_path = "/tmp/rdw_config.conf"

    def write_good_file(self):
        f = open(self.config_file_path, "w")
        f.write(self.good_config_text)
        f.close()
        with open(self.config_file_path) as stream:
            self.config = ConfigFileParser().parse(stream)

    def write_bad_file(self, bad_setting_num):
        self.write_good_file()
        f = open(self.config_file_path, "w")
        f.write(self.bad_config_texts[bad_setting_num])
        f.close()
        with open(self.config_file_path) as stream:
            self.config = ConfigFileParser().parse(stream)

    def tearDown(self):
        if os.access(self.config_file_path, os.F_OK):
            os.remove(self.config_file_path)

    def test_get_config_spaces_in_value(self):
        self.write_good_file()
        self.assertEqual("is a setting with spaces", self.config.get("spacesvalue"))

    def test_get_config_spaces_in_setting(self):
        self.write_good_file()
        self.assertEqual("withspaces", self.config.get("spaces setting"))

    def test_get_config_comment_in_value(self):
        self.write_good_file()
        self.assertEqual("Value", self.config.get("commentinvalue"))

    def test_get_config_emptyvalue(self):
        self.write_good_file()
        self.assertEqual("", self.config.get("novalue"))

    def test_get_config_case_insensitivity(self):
        self.write_good_file()
        self.assertEqual("Value", self.config.get("commentinvalue"))

    def test_get_config_missingsetting(self):
        self.write_good_file()
        self.assertEqual(None, self.config.get("settingthatdoesntexist"))

    def test_get_config_badfile(self):
        with self.assertRaises(configargparse.ConfigFileParserException):
            self.write_bad_file(0)
        self.config.get("spacesvalue")
        self.write_bad_file(1)
        value = self.config.get("this")
        self.assertEqual("more=than one equals", value)
