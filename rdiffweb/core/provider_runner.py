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
import math
from datetime import datetime, timedelta, timezone

import cherrypy
from cherrypy.process.plugins import SimplePlugin

from rdiffweb.core.logging import log_context
from rdiffweb.core.model import RepoObject, UserObject

logger = logging.getLogger(__name__)

TICK_INTERVAL = 15 * 60
TICKS_PER_DAY = 24 * 60 * 60 // TICK_INTERVAL
MARGIN = 2.0


def _launch_quota(active_repo_count):
    return max(1, math.ceil(active_repo_count / TICKS_PER_DAY * MARGIN))


def _is_backup_due(last_backup_date, interval_hours, now):
    if last_backup_date is None:
        return True
    if last_backup_date.tzinfo is None:
        last_backup_date = last_backup_date.replace(tzinfo=timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now - last_backup_date >= timedelta(hours=interval_hours)


class ProviderRunner(SimplePlugin):
    def start(self):
        self.bus.publish('scheduler:add_job', self.schedule_backups, TICK_INTERVAL, name='provider_backups')

    def stop(self):
        self.bus.publish('scheduler:remove_job', 'provider_backups')

    def graceful(self):
        self.stop()
        self.start()

    @staticmethod
    def _is_active_repo(repo_obj):
        return (
            repo_obj._status != RepoObject.STATUS_DELETING
            and repo_obj.user.status not in (UserObject.STATUS_DISABLED, UserObject.STATUS_DELETING)
            and repo_obj.provider is not None
        )

    def schedule_backups(self):
        cherrypy.db.clear_sessions()
        try:
            # Base the quota on enabled repositories that have a cloud provider configured.
            repo_objs = (
                RepoObject.query.join(RepoObject.user)
                .join(RepoObject.provider)
                .filter(
                    RepoObject._status != RepoObject.STATUS_DELETING,
                    UserObject.status.notin_((UserObject.STATUS_DISABLED, UserObject.STATUS_DELETING)),
                )
                .all()
            )
            active_repos = [repo for repo in repo_objs if self._is_active_repo(repo)]
            quota = _launch_quota(len(active_repos))
            now = datetime.now(tz=timezone.utc)
            eligible = []
            for repo_obj in active_repos:
                try:
                    last_backup = repo_obj.last_backup_date
                    if not _is_backup_due(last_backup, repo_obj.provider.schedule, now):
                        continue
                    if repo_obj.status[0] == 'in_progress':
                        continue
                    eligible.append((last_backup, repo_obj.id, repo_obj))
                except Exception:
                    logger.exception('unable to check cloud backup eligibility for repository %s', repo_obj.id)

            eligible.sort(key=lambda item: (item[0] is not None, item[0].timestamp() if item[0] else 0, item[1]))
            # TODO: persist failures or deprioritize permanently failing providers to avoid slot monopolization.
            launched = 0
            for _last_backup, repoid, repo_obj in eligible:
                if launched >= quota:
                    break
                with log_context(repoid=repoid):
                    try:
                        with log_context(repo=repo_obj):
                            try:
                                repo_obj.schedule_provider_backup()
                                launched += 1
                            except Exception:
                                cherrypy.db.session.rollback()
                                logger.exception('scheduling cloud backup failed')
                    finally:
                        cherrypy.db.clear_sessions()
        finally:
            cherrypy.db.clear_sessions()


cherrypy.provider_runner = ProviderRunner(cherrypy.engine)
cherrypy.provider_runner.subscribe()

cherrypy.config.namespaces['provider_runner'] = lambda key, value: setattr(cherrypy.provider_runner, key, value)
