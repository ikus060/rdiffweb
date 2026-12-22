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

import unittest
from types import SimpleNamespace

import cherrypy

from rdiffweb.core.model._json import EncryptedJSON, EncryptionKeyNotConfigured


class EncryptedJSONTest(unittest.TestCase):
    def setUp(self):
        self.original_apps = cherrypy.tree.apps.copy()

    def tearDown(self):
        cherrypy.tree.apps.clear()
        cherrypy.tree.apps.update(self.original_apps)

    def test_encryption_without_key_fails_clearly(self):
        # Given encryption key is not defined.
        cherrypy.tree.apps[''] = SimpleNamespace(cfg=SimpleNamespace(encryption_key=None))
        # When serializing EncryptedJSON
        # Then an exception is raise
        with self.assertRaisesRegex(EncryptionKeyNotConfigured, 'Encryption key is not configured.'):
            EncryptedJSON().process_bind_param({'access_token': 'secret'}, None)

    def test_encryption_and_decryption_with_key(self):
        # Given an encryption key
        key = '0123456789abcdef0123456789abcdef'
        cherrypy.tree.apps[''] = SimpleNamespace(cfg=SimpleNamespace(encryption_key=key))
        # When serializing EncryptedJSON.
        encrypted = EncryptedJSON().process_bind_param({'access_token': 'secret'}, None)
        # Then value could be deserialized.
        self.assertEqual({'access_token': 'secret'}, EncryptedJSON().process_result_value(encrypted, None))
