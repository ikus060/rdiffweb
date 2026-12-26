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
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from io import StringIO
from unittest.mock import patch

import cherrypy

import rdiffweb.test
from rdiffweb.core.logging import ContextFormatter, get_log_context
from rdiffweb.core.model import RepoObject, RepoProvider, UserObject
from rdiffweb.core.provider_runner import TICK_INTERVAL, ProviderRunner, _is_backup_due, _launch_quota


@contextmanager
def capture_context_logs(logger_name):
    logger = logging.getLogger(logger_name)
    original_level = logger.level
    stream = StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(ContextFormatter(logging.Formatter('%(message)s')))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        yield stream
    finally:
        logger.removeHandler(handler)
        logger.setLevel(original_level)


class ProviderRunnerTest(rdiffweb.test.WebCase):

    def test_tick_interval_and_launch_quota(self):
        # Given the provider runner's tick interval and quota calculation
        # When checking the interval and representative repository counts
        self.assertEqual(900, TICK_INTERVAL)
        self.assertEqual(1, _launch_quota(0))
        self.assertEqual(1, _launch_quota(48))
        self.assertEqual(2, _launch_quota(49))
        self.assertEqual(3, _launch_quota(97))
        # Then the quota grows as needed while retaining at least one launch
        self.assertEqual(4, _launch_quota(145))

    def test_backup_due_uses_configured_interval(self):
        # Given a current time and a daily schedule
        now = datetime.now(tz=timezone.utc)

        # When checking backups with no history and with a full interval elapsed
        self.assertTrue(_is_backup_due(None, 24, now))
        self.assertTrue(_is_backup_due(now - timedelta(hours=24), 24, now))

        # Then a backup newer than the configured interval is not due
        self.assertFalse(_is_backup_due(now - timedelta(hours=23, minutes=59), 24, now))

    def test_start_registers_recurring_job(self):
        # Given a provider runner
        runner = ProviderRunner(cherrypy.engine)
        # When starting the runner
        with patch.object(runner.bus, 'publish') as publish:
            runner.start()

        # Then a recurring backup job is registered
        publish.assert_called_once_with('scheduler:add_job', runner.schedule_backups, 900, name='provider_backups')

    def test_schedule_backups_prioritizes_repositories_waiting_longest(self):
        # Given more eligible repositories than the launch quota allows
        class ProviderStub:
            schedule = 24

        class UserStub:
            status = ''

        provider = ProviderStub()
        scheduled = []

        class RepoStub:
            def __init__(self, repoid, last_backup_date):
                self.id = repoid
                self.name = str(repoid)
                self.owner = 'test'
                self._status = ''
                self.user = UserStub()
                self.provider = provider
                self.last_backup_date = last_backup_date
                self.status = ('ok', '', '')

            def schedule_provider_backup(self):
                scheduled.append(self.id)

        now = datetime.now(tz=timezone.utc)
        repos = [RepoStub(1, None)] + [RepoStub(repoid, now - timedelta(hours=repoid)) for repoid in range(2, 50)]
        runner = ProviderRunner(cherrypy.engine)

        class RepoIdQuery:
            def with_entities(self, _entity):
                return self

            def all(self):
                return [(repo.id,) for repo in repos]

        class RepoByIdQuery:
            def __init__(self, repoid):
                self.repoid = repoid

            def one(self):
                return next(repo for repo in repos if repo.id == self.repoid)

        class RepoQuery:
            def join(self, _relationship):
                return self

            def filter(self, *filters):
                if len(filters) == 1:
                    return RepoByIdQuery(filters[0].right.value)
                return RepoIdQuery()

        # When scheduling backups with repositories having different last backup times
        with patch('rdiffweb.core.provider_runner.RepoObject.query', RepoQuery()):
            runner.schedule_backups()

            # Later ticks prioritize repositories skipped due to the launch quota.
            runner.schedule_backups()

            # Once a repository is no longer due, its in-memory priority is cleared.
            repos[0].last_backup_date = now
            runner.schedule_backups()

        # Then each tick respects the quota and favors the repositories waiting longest.
        self.assertEqual([1, 49, 48, 47, 46, 45], scheduled)
        self.assertNotIn(1, runner._waiting_priorities)
        self.assertEqual(2, runner._waiting_priorities[49])

    def test_schedule_backups_logs_repository_context_on_configuration_failure(self):
        # Given a real repository with an incomplete provider configuration
        user = UserObject.get_user(self.USERNAME)
        repo = RepoObject(user=user, repopath='provider-runner-repo')
        repo.provider = RepoProvider(provider='gdrive')
        repo.add().commit()

        def schedule_with_error(repo_obj):
            raise ValueError('Provider connection is incomplete.')

        # When the provider runner tries to schedule its backup
        with patch.object(RepoObject, 'schedule_provider_backup', schedule_with_error):
            with capture_context_logs('rdiffweb.core.provider_runner') as logs:
                cherrypy.provider_runner.schedule_backups()

        # Then the failure is logged with the repository's full name context
        self.assertIn('[admin/provider-runner-repo] scheduling cloud backup failed', logs.getvalue())
        self.assertIsNone(get_log_context())
