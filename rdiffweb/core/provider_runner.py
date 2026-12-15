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

import cherrypy
from cherrypy.process.plugins import SimplePlugin

from rdiffweb.core.model import RepoObject

logger = logging.getLogger(__name__)


class ProviderRunner(SimplePlugin):
    execution_time = '03:00'

    def start(self):
        self.bus.publish('scheduler:add_job_daily', self.execution_time, self.schedule_backups)

    def stop(self):
        self.bus.publish('scheduler:remove_job', self.schedule_backups)

    def graceful(self):
        self.stop()
        self.start()

    def schedule_backups(self):
        cherrypy.db.clear_sessions()
        try:
            repo_names = (
                RepoObject.query.filter(
                    RepoObject._status != RepoObject.STATUS_DELETING,
                    RepoObject.provider.has(),
                )
                .with_entities(RepoObject.id, RepoObject.repopath)
                .all()
            )
            for repoid, repo_name in repo_names:
                try:
                    RepoObject.query.filter(RepoObject.id == repoid).one().schedule_provider_backup()
                except Exception:
                    cherrypy.db.session.rollback()
                    logger.exception('scheduling cloud backup failed for repository %s', repo_name)
                finally:
                    cherrypy.db.clear_sessions()
        finally:
            cherrypy.db.clear_sessions()


cherrypy.provider_runner = ProviderRunner(cherrypy.engine)
cherrypy.provider_runner.subscribe()

cherrypy.config.namespaces['provider_runner'] = lambda key, value: setattr(cherrypy.provider_runner, key, value)
