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
import shutil
import tempfile
import unittest
from io import open

from rdiffweb.core import authorizedkeys


class AuthorizedKeysTest(unittest.TestCase):
    """
    Test AuthorizedKeys class.
    """

    def test_add(self):
        # Create a key
        key = authorizedkeys.AuthorizedKey(options=False, keytype='ssh-rsa', key='AAAAA', comment='bobo@computer')

        # Copy file
        tempfilename = tempfile.mktemp()
        filename = importlib.resources.files(__package__) / 'test_authorized_keys'
        shutil.copyfile(filename, tempfilename)

        try:
            # Remove key from file
            authorizedkeys.add(tempfilename, key)

            # Verify the appended key.
            with open(tempfilename, 'r', encoding='utf-8') as f:
                appended_key = authorizedkeys.AuthorizedKey(f.readlines()[-1])
            self.assertEqual('ssh-rsa', appended_key.keytype)
            self.assertEqual('AAAAA', appended_key.key)
            self.assertEqual('bobo@computer', appended_key.comment)
        finally:
            os.remove(tempfilename)

    def test_check_publickey_with_rsa(self):
        filename = importlib.resources.files(__package__) / 'test_publickey_ssh_rsa.pub'
        f = open(filename, 'r', encoding='utf8')
        line = f.readline()
        f.close()
        # Check line.
        key = authorizedkeys.check_publickey(line)
        self.assertEqual('ssh-rsa', key.keytype)
        self.assertEqual(372, len(key.key))
        self.assertTrue(key.key.startswith('AAAAB3NzaC1yc2EAAAADAQABAAABAQDDY'))
        self.assertEqual('ikus060@ikus060-t530', key.comment)
        self.assertEqual('3c:99:ed:a7:82:a8:71:09:2c:15:3d:78:4a:8c:11:99', key.fingerprint)

    def test_check_publickey_with_dsa(self):
        filename = importlib.resources.files(__package__) / 'test_publickey_ssh_dsa.pub'
        f = open(filename, 'r', encoding='utf8')
        line = f.readline()
        f.close()
        # Check line.
        key = authorizedkeys.check_publickey(line)
        self.assertEqual('ssh-dss', key.keytype)
        self.assertEqual(580, len(key.key))
        self.assertTrue(key.key.startswith('AAAAB3NzaC1kc3MAAACBAM8gRuUD+MFPy'))
        self.assertEqual('ikus060@ikus060-t530', key.comment)
        self.assertEqual('2b:28:92:b5:75:85:42:35:99:5d:bf:a5:f1:fb:a6:71', key.fingerprint)

    def test_check_publickey_with_invalid(self):
        with self.assertRaises(ValueError):
            authorizedkeys.check_publickey('123445342')

    def test_unicode(self):
        options = 'command="bash",no-user-rc'
        key = authorizedkeys.AuthorizedKey(options=options, keytype='ssh-rsa', key='AAAAA', comment='bobo@computer')
        line = key.getvalue()
        self.assertEqual('command="bash",no-user-rc ssh-rsa AAAAA bobo@computer', line)
        self.assertIsInstance(line, str)

    def test_str(self):
        options = 'command="bash",no-user-rc'
        key = authorizedkeys.AuthorizedKey(options=options, keytype='ssh-rsa', key='AAAAA', comment='bobo@computer')
        line = key.getvalue()
        self.assertEqual('command="bash",no-user-rc ssh-rsa AAAAA bobo@computer', line)
        self.assertIsInstance(line, str)

    def test_parse_options(self):
        self.assertEqual({'key': 'value'}, authorizedkeys.parse_options('key="value"'))
        self.assertEqual({'option': False}, authorizedkeys.parse_options('option'))
        self.assertEqual(
            {'option1': False, 'key': 'value', 'option2': False},
            authorizedkeys.parse_options('option1,key="value",option2'),
        )

    def test_parse_options_with_escaped_quotes(self):
        # sshd(8) uses backslash to escape double quotes within quoted values.
        self.assertEqual(
            {'command': 'echo "hi" & echo bye'},
            authorizedkeys.parse_options(r'command="echo \"hi\" & echo bye"'),
        )
        # Any other backslash is kept as is.
        self.assertEqual({'command': 'a\\b'}, authorizedkeys.parse_options(r'command="a\b"'))

    def test_parse_options_with_missing_end_quote(self):
        # Malformed options are ignored.
        self.assertFalse(authorizedkeys.parse_options('command="unterminated'))

    def test_getvalue_escape_quotes(self):
        options = {'command': 'echo "hi" & echo bye'}
        key = authorizedkeys.AuthorizedKey(options=options, keytype='ssh-rsa', key='AAAAA', comment='bobo@computer')
        line = key.getvalue()
        self.assertEqual('command="echo \\"hi\\" & echo bye" ssh-rsa AAAAA bobo@computer', line)
        # The generated line is parsed back to the original value.
        self.assertEqual(options, authorizedkeys.AuthorizedKey(line).options)


if __name__ == "__main__":
    # import sys;sys.argv = ['', 'Test.testName']
    unittest.main()
