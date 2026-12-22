# rdiffweb, A web interface to rdiff-backup repositories
# Copyright (C) 2026 rdiffweb contributors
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

import logging
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from rdiffweb.core.logging import ContextFormatter, get_log_context, install_context_formatter, log_context


class LogContextTest(unittest.TestCase):
    def setUp(self):
        self.record = logging.LogRecord('test', logging.INFO, __file__, 1, 'message', (), None)

    def test_formatter_omits_context_when_unset(self):
        formatter = ContextFormatter(logging.Formatter('%(levelname)s: %(message)s'))

        self.assertEqual('INFO: message', formatter.format(self.record))

    def test_install_context_formatter_preserves_existing_format_and_is_idempotent(self):
        handler = logging.StreamHandler()
        formatter = logging.Formatter('%(levelname)s: %(message)s')
        handler.setFormatter(formatter)
        root_logger = logging.getLogger()
        cherrypy_logger = logging.getLogger('cherrypy.error')
        with patch.object(root_logger, 'handlers', [handler]), patch.object(cherrypy_logger, 'handlers', []):
            install_context_formatter()
            decorated = handler.formatter
            install_context_formatter()

        self.assertIs(handler.formatter, decorated)
        with log_context(repo=SimpleNamespace(owner='alice', name='repo')):
            self.assertEqual('[alice/repo] INFO: message', handler.format(self.record))
        self.assertEqual('INFO: message', handler.format(self.record))

    def test_formatter_includes_context_when_set(self):
        formatter = ContextFormatter(logging.Formatter('%(levelname)s: %(message)s'))

        with log_context(repo=SimpleNamespace(owner='alice', name='repo')):
            self.assertEqual('[alice/repo] INFO: message', formatter.format(self.record))

        self.assertIsNone(get_log_context())

    def test_context_restores_previous_value(self):
        with log_context(userid='outer'):
            with log_context(userid='inner'):
                self.assertEqual('userid=inner', get_log_context())
            self.assertEqual('userid=outer', get_log_context())

        self.assertIsNone(get_log_context())

    def test_context_accepts_repo_or_repoid(self):
        repo = SimpleNamespace(owner='alice', name='repo')

        with log_context(repo=repo):
            self.assertEqual('alice/repo', get_log_context())
        with log_context(repoid=42):
            self.assertEqual('repoid=42', get_log_context())

    def test_context_accepts_user_or_userid(self):
        user = SimpleNamespace(username='alice')

        with log_context(user=user):
            self.assertEqual('alice', get_log_context())
        with log_context(userid=42):
            self.assertEqual('userid=42', get_log_context())

    def test_context_requires_exactly_one_identity(self):
        for kwargs in ({}, {'repoid': 42, 'userid': 13}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                with log_context(**kwargs):
                    pass

    def test_context_restores_previous_value_after_failure(self):
        with log_context(userid=42):
            with self.assertRaisesRegex(RuntimeError, 'failed'):
                with log_context(user=SimpleNamespace(username='alice')):
                    raise RuntimeError('failed')
            self.assertEqual('userid=42', get_log_context())

        self.assertIsNone(get_log_context())
