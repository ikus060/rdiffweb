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
import os
from collections import Counter
from datetime import timedelta

import cherrypy
from cherrypy_foundation.flash import flash
from cherrypy_foundation.tools.i18n import gettext_lazy as _
from cherrypy_foundation.url import url_for
from wtforms.fields import RadioField, StringField
from wtforms.validators import Length, Regexp, ValidationError

from rdiffweb.controller.formdb import DbForm
from rdiffweb.controller.widgets import SelectMultipleWidget
from rdiffweb.core.librdiff import RDIFF_BACKUP_DATA, RdiffTime
from rdiffweb.core.model import DiskUsage, RepoObject, RepoProvider, UserObject
from rdiffweb.core.model._repo_provider import missing_dependencies_message

# Define the logger
logger = logging.getLogger(__name__)


_REPOSITORY_NAME_PATTERN = "^[a-zA-Z0-9][a-zA-Z0-9\\-\\.]*$"


class NewRepoForm(DbForm):
    """
    Form used to create cloud provider repo.
    """

    def __init__(self, userobj, **kwargs):
        super().__init__(**kwargs)
        self.userobj = userobj
        # Providers with missing dependencies are displayed but disabled.
        providers = RepoProvider.list_providers()
        self.provider.choices = [
            (
                p['name'],
                p['display_name'],
                {
                    'icon': p['icon'],
                    'description': (
                        missing_dependencies_message(p['missing']) if not p['available'] else p['description']
                    ),
                    'disabled': not p['available'],
                    'title': missing_dependencies_message(p['missing']) if not p['available'] else '',
                },
            )
            for p in providers
        ]
        if not self.provider.data:
            available = [p['name'] for p in providers if p['available']]
            self.provider.data = available[0] if available else None

    repopath = StringField(
        _('Backup name'),
        description=_('Choose a unique name. It cannot be changed after creation.'),
        validators=[
            Length(max=256, message=_('Fullname too long.')),
            Regexp(
                _REPOSITORY_NAME_PATTERN,
                message=_('Repository name must contain only letters, numbers, dashes (-), and dots (.)'),
            ),
        ],
    )
    provider = RadioField(
        _('Provider'),
        choices=[],
        widget=SelectMultipleWidget(),
    )

    def validate_provider(self, field):
        if field.data not in RepoProvider.PROVIDERS:
            raise ValidationError(_('Invalid provider.'))
        missing = RepoProvider.PROVIDERS[field.data].missing_dependencies()
        if missing:
            raise ValidationError(missing_dependencies_message(missing))

    def validate_repopath(self, field):
        if RepoObject.query.filter_by(userid=self.userobj.id, repopath=field.data).first():
            raise ValidationError(_('A repository with this name already exists.'))

    def populate_obj(self, repo):
        # Associate a repo provider
        repo.provider = RepoProvider(provider=self.provider.data)

    def save_to_db(self, repo):
        if not super().save_to_db(repo):
            return False
        # Create repo folder.
        try:
            data_dir = os.path.join(repo.full_path, RDIFF_BACKUP_DATA)
            os.makedirs(data_dir, exist_ok=True)
        except OSError:
            logger.warning('fail to create initial filder: %s', data_dir)
        return True


@cherrypy.popargs('username')
class HomePage:

    def _get_user(self, username):
        # Check permissions before returning list of repos.
        currentuser = cherrypy.serving.request.currentuser
        if currentuser.username == username:
            return currentuser
        elif currentuser.is_admin:
            return UserObject.get_user(username)
        else:
            raise cherrypy.HTTPError(403)

    @cherrypy.expose
    @cherrypy.tools.allow(methods=['GET', 'POST'])
    @cherrypy.tools.ratelimit(methods=['POST'])
    @cherrypy.tools.jinja2(template="home.html")
    def default(self, username=None, **kwargs):
        """
        Shows repositories of current user
        """
        # Redirect user to it-self if not defined.
        if username is None:
            currentuser = cherrypy.serving.request.currentuser
            raise cherrypy.HTTPRedirect(currentuser.username)

        userobj = self._get_user(username)

        form = NewRepoForm(userobj=userobj)
        if form.is_submitted() and form.validate():
            repo = RepoObject(user=userobj, repopath=form.repopath.data).add()
            if form.save_to_db(repo):
                flash(_('Cloud backup repository created. Complete the connection settings to enable backups.'))
                raise cherrypy.HTTPRedirect(url_for('settings', repo))
        # Form is invalid -> redirect to the form
        if form.error_message:
            flash(form.error_message, level='error')

        # Refresh user repo
        if userobj.refresh_repos():
            userobj.commit()

        repo_objs = list(userobj.repo_objs)
        status_counts = Counter(r.status[0] for r in repo_objs)

        # Safely get last backup among repos with a valid backup date and ok/in_progress status
        eligible_repos = [r for r in repo_objs if r.last_backup_date and r.status[0] in ['ok', 'in_progress']]
        last_backup = min(eligible_repos, key=lambda r: r.last_backup_date) if eligible_repos else None

        # Add disk usage to repos.
        repo_objs = DiskUsage.attach_disk_usage(repo_objs)
        repo_objs = RepoObject.attach_statistics_info(repo_objs)

        activity_end = RdiffTime()
        activity_start = RdiffTime() - timedelta(days=30)

        return {
            "form": form,
            "userobj": userobj,
            "repo_objs": repo_objs,
            "total_repo": len(repo_objs),
            "total_ok": status_counts["ok"],
            "total_broken": status_counts["broken"],
            "total_degraded": status_counts["degraded"],
            "total_overdue": status_counts["overdue"],
            "total_inactive": status_counts["inactive"],
            "total_incomplete": status_counts["incomplete"],
            "total_interrupted": status_counts["interrupted"],
            "total_in_progress": status_counts["in_progress"],
            # Errors
            "total_error_count": sum(r.last_error_count for r in repo_objs if r.last_error_count),
            # last_backup
            "last_backup_date": last_backup.last_backup_date if last_backup else None,
            "last_backup_repo": last_backup.display_name if last_backup else None,
            # Storage
            "disk_usage": userobj.disk_usage,
            "disk_quota": userobj.disk_quota,
            # Heatmap
            "activity_start": activity_start,
            "activity_end": activity_end,
            "activity_dates": [
                d.date for repo in repo_objs for d in repo.session_statistics[activity_start:activity_end]
            ],
        }

    @cherrypy.expose
    @cherrypy.tools.allow(methods=['POST'])
    def refresh(self, username=None):
        userobj = self._get_user(username)
        if userobj.refresh_repos(delete=True):
            userobj.commit()
        flash(_("Repositories successfully updated"))
        raise cherrypy.HTTPRedirect(url_for('home', username))
