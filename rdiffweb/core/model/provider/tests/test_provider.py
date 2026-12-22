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

import logging
import os
import tempfile
from io import StringIO
from pathlib import Path
from unittest import mock

import rdiffweb.test
from rdiffweb.core.logging import ContextFormatter, get_log_context
from rdiffweb.core.model import RepoObject, RepoProvider, UserObject
from rdiffweb.core.model._repo import _run_provider_backup_job
from rdiffweb.core.model.provider import CloudProviderBase, ProviderCredentialsForm
from rdiffweb.core.model.provider._imap import IMAPProvider
from rdiffweb.core.model.provider._oauth import OAuth2ProviderForm
from rdiffweb.core.model.provider._rdiffmount import RdiffMountProvider


def create_repo(test, repopath='provider-repo', provider='gdrive', credentials=None, config=None):
    user = UserObject.get_user(test.USERNAME)
    repo = RepoObject(user=user, repopath=repopath)
    repo.provider = RepoProvider(provider=provider, credentials=credentials or {}, config=config or {})
    repo.add().commit()
    return repo


class CloudProviderBaseTest(rdiffweb.test.WebCase):

    def _capture_context_logs(self, logger_name):
        logger = logging.getLogger(logger_name)
        original_level = logger.level
        stream = StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(ContextFormatter(logging.Formatter('%(message)s')))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        self.addCleanup(logger.setLevel, original_level)
        self.addCleanup(logger.removeHandler, handler)
        return stream

    def test_provider_backup_job_logs_missing_repository_with_repoid_context(self):
        # Given a real repository ID that does not exist
        missing_repoid = 123456
        logs = self._capture_context_logs('rdiffweb.core.model._repo')

        # When its backup job tries to load the repository
        with self.assertRaisesRegex(ValueError, 'repository not found'):
            _run_provider_backup_job(missing_repoid)

        # Then the error log identifies the missing repository by ID
        self.assertIn(f'[repoid={missing_repoid}] cloud provider backup failed', logs.getvalue())
        self.assertIsNone(get_log_context())

    def test_provider_backup_job_logs_loaded_repository_context(self):
        # Given a real repository with an incomplete provider configuration
        repo = create_repo(self, repopath='provider-backup-context')
        expected_context = f'[{self.USERNAME}/{repo.name}]'
        logs = self._capture_context_logs('rdiffweb.core.model._repo')

        # When its backup job tries to start
        with self.assertRaisesRegex(ValueError, 'credentials not configured'):
            _run_provider_backup_job(repo.id)

        # Then the start and failure logs use the repository's full name context
        self.assertIn(f'{expected_context} starting cloud provider backup', logs.getvalue())
        self.assertIn(f'{expected_context} cloud provider backup failed', logs.getvalue())
        self.assertIsNone(get_log_context())

    def test_cleanup_callbacks(self):
        # Given cleanup callbacks registered in first-in, last-out order
        provider = CloudProviderBase()
        calls = []

        def cleanup(name, fail=False):
            calls.append(name)
            if fail:
                raise ValueError(name)

        provider.add_cleanup(cleanup, 'first')
        provider.add_cleanup(cleanup, 'failure', fail=True)
        provider.add_cleanup(cleanup, 'last')

        # When cleanup runs despite one callback failing
        with self.assertRaisesRegex(RuntimeError, '1 cleanup'):
            provider.do_cleanups()

        # Then every callback runs in LIFO order
        self.assertEqual(['last', 'failure', 'first'], calls)
        self.assertEqual([], provider._cleanups)

    def test_providers_share_backup_lifecycle(self):
        # Given a real repository with a provider
        with tempfile.TemporaryDirectory(prefix='rdiffweb-provider-test-') as tempdir:
            user = UserObject.get_user(self.USERNAME)
            user.user_root = tempdir
            user.commit()
            repo = create_repo(self)
            self.assertTrue(Path(os.fsdecode(repo.full_path)).parent.is_dir())

        class TestDumpProvider(CloudProviderBase):
            def _prepare_backup(self, source, destination, credentials, config, backup_log, provider_log):
                self.prepared = (source, destination, credentials, config, backup_log, provider_log)

        provider = TestDumpProvider()

        with mock.patch.object(rdiffweb.core.model.provider, 'run_jailed') as run_jailed:
            # When starting a backup through the shared provider lifecycle
            provider.start_backup(repo)

        # Then source preparation and the backup execution use the repository environment
        source, destination, credentials, config, backup_log, provider_log = provider.prepared
        self.assertEqual(destination, Path(os.fsdecode(repo.full_path)))
        self.assertEqual({}, credentials)
        self.assertEqual({}, config)
        self.assertTrue(backup_log.closed)
        self.assertTrue(provider_log.closed)
        run_jailed.assert_called_once()
        run_jailed.assert_called_once_with(
            [
                '/usr/bin/rdiff-backup',
                '-v',
                '5',
                '--terminal-verbosity',
                '1',
                '--api-version',
                '201',
                'backup',
                '--no-compression',
                source,
                destination,
            ],
            readwrite_path=destination,
            readonly_paths=(source,),
            stdout=-3,
            stderr=mock.ANY,
        )

    def test_open_backup_log_creates_data_directory(self):
        # Given a real repository stored under a temporary user root
        with tempfile.TemporaryDirectory(prefix='rdiffweb-provider-test-') as tempdir:
            user = UserObject.get_user(self.USERNAME)
            user.user_root = tempdir
            user.commit()
            repo = create_repo(self, repopath='log-repo')

            # When writing to the provider backup log
            with CloudProviderBase()._open_log(repo, 'provider.log') as log_fd:
                log_fd.write('test')

            # Then the real repository data directory contains the log
            self.assertEqual(
                'test', (Path(os.fsdecode(repo.full_path)) / 'rdiff-backup-data' / 'provider.log').read_text()
            )


class ProviderAvailabilityTest(rdiffweb.test.WebCase):

    def test_missing_encryption_key_is_reported(self):
        # Given the encryption key is not configured
        encryption_key = self.app.cfg.encryption_key
        self.app.cfg.encryption_key = None
        try:
            # When checking a provider's dependencies
            missing = RepoProvider.PROVIDERS['gdrive'].missing_dependencies()
        finally:
            self.app.cfg.encryption_key = encryption_key

        # Then the required key is reported
        self.assertIn('config encryption_key', missing)

    def test_list_providers_reports_availability(self):
        # Given the registered cloud providers
        # When listing them with their availability
        providers = {p['name']: p for p in RepoProvider.list_providers()}

        # Then every provider is described with its name, label and missing dependencies
        self.assertEqual({'gdrive', 'imap', 'gmail', 'outlook', 'onedrive'}, set(providers))
        for provider in providers.values():
            self.assertTrue(provider['display_name'])
            self.assertTrue(provider['description'])
            self.assertTrue(provider['icon'].startswith('<path'))
            self.assertTrue(provider['icon'].endswith('>'))
            self.assertEqual(provider['available'], not provider['missing'])

    def test_repo_provider_returns_inline_svg_icon(self):
        # Given a repository provider using Google Drive
        provider = RepoProvider(provider='gdrive')

        # When reading its provider icon
        icon = provider.provider_icon

        # Then the provider class inline SVG is returned
        self.assertEqual(RepoProvider.PROVIDERS['gdrive'].icon, icon)
        self.assertTrue(icon.startswith('<'))
        self.assertTrue(icon.endswith('>'))

    def test_gmail_and_outlook_reuse_oauth_credentials_form(self):
        # Given the registered Gmail and Outlook providers
        from rdiffweb.core.model.provider._gmail import GmailProvider
        from rdiffweb.core.model.provider._outlook import OutlookProvider

        # Then both use OAuth forms and rdiffmount without inheriting generic IMAP behavior
        for provider in (GmailProvider, OutlookProvider):
            self.assertIs(provider.credentials_form_class, OAuth2ProviderForm)
            self.assertTrue(issubclass(provider, RdiffMountProvider))
            self.assertFalse(issubclass(provider, IMAPProvider))
            self.assertEqual('imap', provider.rdiffmount_type)

    def test_missing_binary_is_reported(self):
        # Given a provider requiring an executable that is not installed
        class MissingBinaryProvider(CloudProviderBase):
            required_binaries = ('rdiffweb-binary-that-does-not-exist',)

        # When checking its dependencies
        missing = MissingBinaryProvider.missing_dependencies()

        # Then the executable is reported
        self.assertEqual(["executable 'rdiffweb-binary-that-does-not-exist'"], missing)

    def test_missing_module_is_reported(self):
        # Given a provider requiring a python module that is not installed
        class MissingModuleProvider(CloudProviderBase):
            required_modules = ('rdiffweb_module_that_does_not_exist',)

        # When checking its dependencies
        missing = MissingModuleProvider.missing_dependencies()

        # Then the python module is reported
        self.assertEqual(["python module 'rdiffweb_module_that_does_not_exist'"], missing)

    def test_available_provider_has_no_missing_dependencies(self):
        # Given a provider whose requirements are all installed
        class AvailableProvider(CloudProviderBase):
            required_modules = ('os', 'json')
            required_binaries = ('sh',)

        # When checking its dependencies
        # Then nothing is missing
        self.assertEqual([], AvailableProvider.missing_dependencies())

    def test_repo_provider_message_lists_missing_dependencies(self):
        # Given a repository using a provider with its dependencies checked on this system
        repo = create_repo(self, repopath='provider-availability', provider='imap')

        # When reading the message for the repository provider
        missing = repo.provider.missing_dependencies
        message = repo.provider.missing_dependencies_message

        # Then the message lists exactly the missing dependencies, or is empty when nothing is missing
        if missing:
            self.assertEqual(f'Some dependencies are missing for this integration: {", ".join(missing)}', message)
        else:
            self.assertIsNone(message)


class OAuth2ProviderFormTest(rdiffweb.test.WebCase):

    def test_client_secret_can_be_left_blank_when_existing_secret_is_present(self):
        # Given a repository provider with a saved client secret
        repo = create_repo(self, credentials={'client_id': 'id', 'client_secret': 'secret'})

        # When initializing its OAuth reconnect form
        form = OAuth2ProviderForm(obj=repo.provider, formdata=None)

        # Then the existing secret is optional in the reconnect form
        self.assertFalse(
            any(validator.__class__.__name__ == 'DataRequired' for validator in form.client_secret.validators)
        )

    def test_save_failure_does_not_start_oauth(self):
        # Given a real provider form and repository provider
        repo = create_repo(self)
        form = OAuth2ProviderForm(obj=repo.provider, formdata=None)
        with mock.patch.object(form, 'do_connect') as do_connect:
            with mock.patch.object(ProviderCredentialsForm, 'save_to_db', return_value=False):
                # When credential persistence fails
                result = form.save_to_db(repo.provider)

        # Then the form reports failure without starting OAuth
        self.assertFalse(result)
        do_connect.assert_not_called()

    def test_successful_save_starts_oauth(self):
        # Given a real provider form and repository provider
        repo = create_repo(self)
        form = OAuth2ProviderForm(obj=repo.provider, formdata=None)
        with mock.patch.object(form, 'do_connect') as do_connect:
            with mock.patch.object(ProviderCredentialsForm, 'save_to_db', return_value=True):
                # When credential persistence succeeds
                result = form.save_to_db(repo.provider)

        # Then OAuth connection starts
        self.assertIsNone(result)
        do_connect.assert_called_once_with(repo.provider)
