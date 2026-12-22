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

import logging

import cherrypy
from cherrypy.process.plugins import SimplePlugin

from rdiffweb.core import librdiff
from rdiffweb.core.logging import log_context
from rdiffweb.core.model import RepoObject

_logger = logging.getLogger(__name__)


class RemoveOlder(SimplePlugin):
    execution_time = '23:00'

    def start(self):
        self.bus.log('Start RemoveOlder plugin')
        self.bus.publish('scheduler:add_job_daily', self.execution_time, self.remove_older_job)

    def stop(self):
        self.bus.log('Stop RemoveOlder plugin')
        self.bus.publish('scheduler:remove_job', self.remove_older_job)

    stop.priority = 49

    def graceful(self):
        """Reload of subscribers."""
        self.stop()
        self.start()

    def remove_older_job(self):
        # Create a generator to loop on repositories.
        # Loop on each repos.
        for repo in RepoObject.query.filter(RepoObject.keepdays > 0).all():
            with log_context(repo=repo):
                try:
                    # Check history date.
                    if not repo.last_backup_date:
                        _logger.info('no backup dates')
                        continue
                    d = librdiff.RdiffTime() - repo.last_backup_date
                    d = d.days + repo.keepdays
                    repo.remove_older(d)
                except Exception:
                    _logger.exception('failed to remove older')


cherrypy.remove_older = RemoveOlder(cherrypy.engine)
cherrypy.remove_older.subscribe()

cherrypy.config.namespaces['remove_older'] = lambda key, value: setattr(cherrypy.remove_older, key, value)
