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

import json
import shlex
import socket
import socketserver
import stat
import tempfile
import threading
import unittest
from pathlib import Path

import rdiffweb.test
from rdiffweb.core.model import RepoObject, RepoProvider, UserObject
from rdiffweb.core.model.provider._imap import IMAPCredentialsForm, IMAPProvider

try:
    import imapclient
except ImportError:  # pragma: no cover - imapclient is an optional dependency.
    imapclient = None

IMAP_USERNAME = 'user@example.test'
IMAP_PASSWORD = 'secret-pass'


def create_repo(test, repopath='provider-repo', provider='imap', credentials=None, config=None):
    user = UserObject.get_user(test.USERNAME)
    repo = RepoObject(user=user, repopath=repopath)
    repo.provider = RepoProvider(provider=provider, credentials=credentials or {}, config=config or {})
    repo.add().commit()
    return repo


def unused_port():
    """Return a local TCP port that nothing is listening on."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def make_credentials_form(repo, port, username, password):
    form = IMAPCredentialsForm(formdata=None, obj=repo.provider)
    form.server.data = '127.0.0.1'
    form.port.data = port
    form.no_ssl.data = True
    form.username.data = username
    form.password.data = password
    return form


class _IMAPRequestHandler(socketserver.StreamRequestHandler):
    """Minimal IMAP4rev1 protocol handler: CAPABILITY, LOGIN and LOGOUT."""

    def send(self, line):
        self.wfile.write(line.encode('ascii') + b'\r\n')
        self.wfile.flush()

    def handle(self):
        owner = self.server.owner
        self.send('* OK fake IMAP server ready')
        for raw in self.rfile:
            parts = shlex.split(raw.decode('ascii').strip())
            if len(parts) < 2:
                continue
            tag, command, args = parts[0], parts[1].upper(), parts[2:]
            owner.commands.append(command)
            if command == 'CAPABILITY':
                self.send('* CAPABILITY IMAP4rev1')
                self.send(f'{tag} OK CAPABILITY completed')
            elif command == 'LOGIN' and len(args) == 2:
                username, password = args
                owner.logins.append((username, password))
                if (username, password) == (owner.username, owner.password):
                    self.send(f'{tag} OK LOGIN completed')
                else:
                    self.send(f'{tag} NO LOGIN failed: invalid credentials')
            elif command == 'LOGOUT':
                self.send('* BYE fake IMAP server logging out')
                self.send(f'{tag} OK LOGOUT completed')
                return
            else:
                self.send(f'{tag} BAD command not supported')


class FakeIMAPServer:
    """
    Real IMAP server listening on 127.0.0.1 on a random port. It speaks the
    IMAP wire protocol, so the real imaplib/imapclient stack is exercised
    (no Mock involved).
    """

    def __init__(self, username, password):
        self.username = username
        self.password = password
        self.logins = []
        self.commands = []
        self._server = socketserver.ThreadingTCPServer(('127.0.0.1', 0), _IMAPRequestHandler)
        self._server.daemon_threads = True
        self._server.owner = self
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()


@unittest.skipIf(imapclient is None, 'imapclient is not installed')
class IMAPProviderTest(rdiffweb.test.WebCase):

    def test_provider_is_registered_for_imap(self):
        # Given a repository configured with the IMAP provider
        repo = create_repo(self, repopath='imap-registered')

        # When resolving its provider implementation
        provider = repo.provider.get_provider()

        # Then the IMAP provider is used and no credentials are configured yet
        self.assertIsInstance(provider, IMAPProvider)
        self.assertFalse(repo.provider.is_credentials_configured)

    def test_credentials_accepted_by_imap_server(self):
        # Given an IMAP server that accepts the account
        repo = create_repo(self, repopath='imap-valid')
        with FakeIMAPServer(IMAP_USERNAME, IMAP_PASSWORD) as server:
            form = make_credentials_form(repo, server.port, IMAP_USERNAME, IMAP_PASSWORD)

            # When validating the credentials form against the server
            valid = form.validate()

        # Then validation succeeds and the server received the login
        self.assertTrue(valid)
        self.assertEqual([], form.server.errors)
        self.assertEqual([(IMAP_USERNAME, IMAP_PASSWORD)], server.logins)

    def test_credentials_rejected_by_imap_server(self):
        # Given an IMAP server that rejects the password
        repo = create_repo(self, repopath='imap-wrong-password')
        with FakeIMAPServer(IMAP_USERNAME, IMAP_PASSWORD) as server:
            form = make_credentials_form(repo, server.port, IMAP_USERNAME, 'wrong-pass')

            # When validating the credentials form against the server
            valid = form.validate()

        # Then validation fails with a connection error on the server field
        self.assertFalse(valid)
        self.assertTrue(any('Connection failed' in str(e) for e in form.server.errors))
        self.assertEqual([(IMAP_USERNAME, 'wrong-pass')], server.logins)

    def test_credentials_unreachable_server(self):
        # Given a server port where nothing is listening
        repo = create_repo(self, repopath='imap-unreachable')
        form = make_credentials_form(repo, unused_port(), IMAP_USERNAME, IMAP_PASSWORD)

        # When validating the credentials form
        valid = form.validate()

        # Then validation fails with a connection error on the server field
        self.assertFalse(valid)
        self.assertTrue(any('Connection failed' in str(e) for e in form.server.errors))

    def test_rdiffmount_auth_file_logs_in_to_imap_server(self):
        # Given a repository whose saved IMAP credentials point to a running server
        repo = create_repo(
            self,
            repopath='imap-auth-file',
            credentials={
                'server': '127.0.0.1',
                'no_ssl': True,
                'username': IMAP_USERNAME,
                'password': IMAP_PASSWORD,
            },
        )
        provider = repo.provider.get_provider()

        with FakeIMAPServer(IMAP_USERNAME, IMAP_PASSWORD) as server:
            with tempfile.TemporaryDirectory() as tempdir:
                root = Path(tempdir)
                source = root / 'source'
                destination = root / 'destination'
                source.mkdir()
                destination.mkdir()
                (destination / 'rdiff-backup-data').mkdir()
                credentials = dict(repo.provider.credentials)
                credentials['port'] = server.port

                # When generating the rdiffmount arguments
                args = provider.rdiffmount_args(source, destination, credentials, {})

                # Then the auth file is private and contains the connection settings
                auth_file = Path(args[args.index('--auth-file') + 1])
                self.assertEqual(0o600, stat.S_IMODE(auth_file.stat().st_mode))
                auth = json.loads(auth_file.read_text())
                self.assertEqual(
                    {
                        'auth': 'basic',
                        'server': '127.0.0.1',
                        'port': server.port,
                        'username': IMAP_USERNAME,
                        'password': IMAP_PASSWORD,
                        'no_ssl': True,
                    },
                    auth,
                )

                # When connecting with the same settings rdiffmount uses
                conn = imapclient.IMAPClient(auth['server'], port=auth['port'], ssl=not auth['no_ssl'], use_uid=True)
                try:
                    conn.login(auth['username'], auth['password'])
                finally:
                    conn.logout()

        # Then the IMAP server authenticated the account
        self.assertEqual([(IMAP_USERNAME, IMAP_PASSWORD)], server.logins)
