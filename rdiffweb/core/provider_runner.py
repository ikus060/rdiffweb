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
    def __init__(self, bus):
        super().__init__(bus)
        self._waiting_priorities = {}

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
        """
        Schedule due cloud backups within the per-tick launch quota.

        Repositories are inspected one at a time to avoid retaining a large
        collection of ORM objects while checking backup state on disk.
        """
        cherrypy.db.clear_sessions()
        try:
            # Only IDs are needed to compute the quota and iterate candidates. Loading
            # whole RepoObjects here would retain every repository in memory at once.
            repo_ids = [
                row[0]
                for row in (
                    RepoObject.query.join(RepoObject.user)
                    .join(RepoObject.provider)
                    .filter(
                        RepoObject._status != RepoObject.STATUS_DELETING,
                        UserObject.status.notin_((UserObject.STATUS_DISABLED, UserObject.STATUS_DELETING)),
                    )
                    .with_entities(RepoObject.id)
                    .all()
                )
            ]
            self._waiting_priorities = {
                repoid: priority for repoid, priority in self._waiting_priorities.items() if repoid in repo_ids
            }
            quota = _launch_quota(len(repo_ids))
            now = datetime.now(tz=timezone.utc)
            # Keep only sort keys and IDs: RepoObjects contain filesystem state and
            # should not accumulate in memory across the full candidate list.
            eligible = []
            for repoid in repo_ids:
                try:
                    repo_obj = RepoObject.query.filter(RepoObject.id == repoid).one()
                    if not self._is_active_repo(repo_obj):
                        self._waiting_priorities.pop(repoid, None)
                        continue
                    last_backup = repo_obj.last_backup_date
                    if not _is_backup_due(last_backup, repo_obj.provider.schedule, now):
                        self._waiting_priorities.pop(repoid, None)
                        continue
                    if repo_obj.status[0] == 'in_progress':
                        continue
                    eligible.append((self._waiting_priorities.get(repoid, 0), last_backup, repoid))
                except Exception:
                    logger.exception('unable to check cloud backup eligibility for repository %s', repoid)
                finally:
                    # Detach this repository before checking the next one so SQLAlchemy's
                    # session identity map does not grow with the number of repositories.
                    cherrypy.db.clear_sessions()

            # Give repositories deferred on earlier ticks priority, then use backup age
            # to break ties and retain an oldest-backup-first order.
            eligible.sort(
                key=lambda item: (-item[0], item[1] is not None, item[1].timestamp() if item[1] else 0, item[2])
            )
            launched = 0
            for _waiting_priority, _last_backup, repoid in eligible:
                if launched >= quota:
                    # Increase priority while a due repo waits for a launch slot.
                    self._waiting_priorities[repoid] = self._waiting_priorities.get(repoid, 0) + 1
                    continue
                self._waiting_priorities[repoid] = 0
                with log_context(repoid=repoid):
                    try:
                        repo_obj = RepoObject.query.filter(RepoObject.id == repoid).one()
                        with log_context(repo=repo_obj):
                            try:
                                repo_obj.schedule_provider_backup()
                                launched += 1
                            except Exception:
                                cherrypy.db.session.rollback()
                                logger.exception('scheduling cloud backup failed')
                    except Exception:
                        logger.exception('unable to load repository for cloud backup scheduling')
                    finally:
                        cherrypy.db.clear_sessions()
        finally:
            cherrypy.db.clear_sessions()


cherrypy.provider_runner = ProviderRunner(cherrypy.engine)
cherrypy.provider_runner.subscribe()

cherrypy.config.namespaces['provider_runner'] = lambda key, value: setattr(cherrypy.provider_runner, key, value)
