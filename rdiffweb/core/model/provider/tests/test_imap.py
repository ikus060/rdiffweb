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
from concurrent.futures import TimeoutError as FutureTimeoutError
from pathlib import Path
from unittest import mock

import cherrypy

import rdiffweb.test
from rdiffweb.core.model import RepoObject, RepoProvider, UserObject
from rdiffweb.core.model.provider import validate_server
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
    cherrypy.tree.apps[''].cfg.imap_allowed_servers = ['127.0.0.1/32']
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

    def setUp(self):
        super().setUp()
        self._imap_allowed_servers = cherrypy.tree.apps[''].cfg.imap_allowed_servers
        cherrypy.tree.apps[''].cfg.imap_allowed_servers = ['127.0.0.1/32']
        # Mock resolver futures below do not execute completion callbacks; keep
        # these tests isolated from the real shared capacity semaphore.
        from rdiffweb.core.model import provider

        self._resolver_acquire_patcher = mock.patch.object(provider._DNS_RESOLVER_SLOTS, 'acquire', return_value=True)
        self._resolver_release_patcher = mock.patch.object(provider._DNS_RESOLVER_SLOTS, 'release')
        self._resolver_acquire_patcher.start()
        self._resolver_release_patcher.start()

    def tearDown(self):
        self._resolver_release_patcher.stop()
        self._resolver_acquire_patcher.stop()
        cherrypy.tree.apps[''].cfg.imap_allowed_servers = self._imap_allowed_servers
        super().tearDown()

    def test_imap_provider_is_disabled_without_allowed_servers(self):
        # Given the global IMAP allowlist is empty
        cherrypy.tree.apps[''].cfg.imap_allowed_servers = []

        # When checking provider dependencies
        missing = IMAPProvider.missing_dependencies()

        # Then the missing allowlist is reported
        self.assertIn('config imap_allowed_servers', missing)

    def test_ip_server_must_match_allowed_network(self):
        # Given an IP address outside the configured network
        with self.assertRaisesRegex(ValueError, 'not allowed'):
            validate_server('192.0.2.10', ['198.51.100.0/24'])

    def test_ip_server_is_allowed_by_matching_cidr(self):
        # Given a private IP address in an explicitly allowed range
        # When checking it against the IMAP policy
        addresses = validate_server('10.0.0.2', ['10.0.0.0/8'])

        # Then the IP literal is accepted
        self.assertEqual({'10.0.0.2'}, {str(address) for address in addresses})

    def test_hostname_is_allowed_when_all_dns_answers_match_allowed_cidrs(self):
        # Given a hostname resolving only to addresses covered by the configured public ranges
        answers = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('1.1.1.1', 0)),
        ]
        with mock.patch('rdiffweb.core.model.provider._DNS_RESOLVER.submit') as submit:
            submit.return_value.result.return_value = answers

            # When validating without an exact hostname entry
            addresses = validate_server('imap.example.test', ['8.0.0.0/7', '1.0.0.0/8'])

            # Then all addresses are allowed by the CIDR entries
            self.assertEqual({'8.8.8.8', '1.1.1.1'}, {str(address) for address in addresses})

    def test_hostname_rejects_public_ip_outside_cidrs_without_exact_entry(self):
        # Given a hostname resolving to a public address without an exact hostname entry
        answers = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('9.9.9.9', 0))]
        with mock.patch('rdiffweb.core.model.provider._DNS_RESOLVER.submit') as submit:
            submit.return_value.result.return_value = answers

            # When validating the hostname without an exact hostname entry
            with self.assertRaisesRegex(ValueError, 'outside the allowed networks'):
                validate_server('imap.example.test', ['8.0.0.0/8'])

    def test_hostname_rejects_non_public_dns_answers_outside_allowed_cidrs(self):
        # Given a hostname resolving to an address outside the configured networks
        answers = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('10.0.0.2', 0))]
        with mock.patch('rdiffweb.core.model.provider._DNS_RESOLVER.submit') as submit:
            submit.return_value.result.return_value = answers

            # When validating the hostname
            with self.assertRaisesRegex(ValueError, 'outside the allowed networks'):
                validate_server('imap.example.test', ['8.0.0.0/7'])

    def test_hostname_is_allowed_by_exact_hostname_entry(self):
        # Given a hostname entry and a matching hostname resolving to a public address
        answers = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', 0))]
        with mock.patch('rdiffweb.core.model.provider._DNS_RESOLVER.submit') as submit:
            submit.return_value.result.return_value = answers

            # When validating the matching hostname
            addresses = validate_server('imap.example.test', ['imap.example.test'])

            # Then it is accepted
            self.assertEqual({'8.8.8.8'}, {str(address) for address in addresses})

    def test_hostname_resolution_times_out(self):
        # Given a resolver future that does not complete before the deadline
        with mock.patch('rdiffweb.core.model.provider._DNS_RESOLVER.submit') as submit:
            submit.return_value.result.side_effect = FutureTimeoutError

            # When validating the hostname
            with self.assertRaisesRegex(ValueError, 'timed out after 3.0s'):
                validate_server('imap.example.test', ['imap.example.test'])

    def test_resolver_rejects_work_when_all_slots_are_occupied(self):
        from rdiffweb.core.model import provider

        # Given every resolver slot is occupied by a lookup that is still running
        with mock.patch.object(provider._DNS_RESOLVER_SLOTS, 'acquire', return_value=False):
            # When a further hostname resolution is requested
            # Then it fails immediately without adding more work to the executor
            with self.assertRaisesRegex(TimeoutError, 'capacity exhausted'):
                provider._resolve_hostname('imap.example.test')

    def test_resolver_slot_is_released_when_submitting_work_fails(self):
        from rdiffweb.core.model import provider

        # Given a resolver submission that fails before a future is returned
        with mock.patch.object(provider._DNS_RESOLVER_SLOTS, 'acquire', return_value=True) as acquire:
            with mock.patch.object(provider._DNS_RESOLVER_SLOTS, 'release') as release:
                with mock.patch.object(provider._DNS_RESOLVER, 'submit', side_effect=RuntimeError('submit failed')):
                    # When hostname resolution cannot be submitted
                    with self.assertRaisesRegex(RuntimeError, 'submit failed'):
                        provider._resolve_hostname('imap.example.test')

                # Then capacity is returned so other requests are not blocked
                acquire.assert_called_once_with(blocking=False)
                release.assert_called_once_with()

    def test_timed_out_lookup_keeps_slot_until_future_finishes(self):
        from rdiffweb.core.model import provider

        class PendingFuture:
            def add_done_callback(self, callback):
                self.callback = callback

            def result(self, timeout=None):
                raise FutureTimeoutError

        future = PendingFuture()
        with mock.patch.object(provider._DNS_RESOLVER_SLOTS, 'acquire', return_value=True):
            with mock.patch.object(provider._DNS_RESOLVER_SLOTS, 'release') as release:
                with mock.patch.object(provider._DNS_RESOLVER, 'submit', return_value=future):
                    with self.assertRaisesRegex(TimeoutError, 'timed out after 3.0s'):
                        provider._resolve_hostname('imap.example.test')

                # The request timing out must not release capacity while DNS work is live.
                release.assert_not_called()
                # The eventual worker completion returns the slot.
                future.callback(future)
                release.assert_called_once_with()

    def test_hostname_entry_allows_private_dns_answers(self):
        # Given an exact hostname entry resolving to a private address
        answers = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('10.0.0.2', 0))]
        with mock.patch('rdiffweb.core.model.provider._DNS_RESOLVER.submit') as submit:
            submit.return_value.result.return_value = answers

            # When validating the listed hostname
            addresses = validate_server('imap.example.test', ['imap.example.test'])

            # Then the exact hostname entry allows the server
            self.assertEqual({'10.0.0.2'}, {str(address) for address in addresses})

    def test_hostname_all_answers_must_be_allowed(self):
        # Given a hostname with both public and private DNS answers
        answers = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('10.0.0.2', 0)),
        ]
        with mock.patch('rdiffweb.core.model.provider._DNS_RESOLVER.submit') as submit:
            submit.return_value.result.return_value = answers

            # When validating the hostname against both CIDRs
            addresses = validate_server('imap.example.test', ['8.0.0.0/7', '10.0.0.0/8'])

            # Then both answers are accepted
            self.assertEqual({'8.8.8.8', '10.0.0.2'}, {str(address) for address in addresses})

    def test_backup_preflight_rejects_private_saved_server_outside_allowed_cidrs(self):
        # Given a provider whose saved server resolves to an unallowed private address
        cherrypy.tree.apps[''].cfg.imap_allowed_servers = ['8.0.0.0/7']
        provider = IMAPProvider()
        answers = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('10.0.0.2', 0))]
        with mock.patch('rdiffweb.core.model.provider._DNS_RESOLVER.submit') as submit:
            submit.return_value.result.return_value = answers

            # When backup setup performs its preflight
            with self.assertRaisesRegex(ValueError, 'outside the allowed networks'):
                provider._prepare_backup(None, None, {'server': 'imap.example.test'}, {}, None, None)

            # Then rdiffmount preparation is never reached
            submit.assert_called_once()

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
        cherrypy.tree.apps[''].cfg.imap_allowed_servers = ['127.0.0.1/32']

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
