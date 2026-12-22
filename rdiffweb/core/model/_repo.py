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
import codecs
import encodings
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import cherrypy
from cherrypy_foundation.tools.i18n import ugettext as _
from sqlalchemy import Column, ForeignKey, Index, Integer, SmallInteger, String
from sqlalchemy import __version__ as sqlalchemy_version
from sqlalchemy import and_, case, event, orm
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Session, relationship, validates

from rdiffweb.core.librdiff import AccessDeniedError, DoesNotExistError, RdiffRepo
from rdiffweb.core.logging import log_context

from ._callbacks import add_post_commit_tasks
from ._message import AUDIT_IGNORE, Message, MessageMixin
from ._update import column_add, column_exists, index_exists

Base = cherrypy.db.base


logger = logging.getLogger(__name__)


def case_wrapper(*whens, else_=None):
    """
    Wrapper to support SQLAlchemy v1.2 to v2.0
    """
    if sqlalchemy_version.startswith('1.'):
        return case(list(whens), else_=else_)
    return case(*whens, else_=else_)


def delete_repo_path(repoid, path):
    """Job used to delete a repository path."""
    with log_context(repoid=repoid):
        # Make sure to start from a clean session.
        cherrypy.db.clear_sessions()
        repoobj = None
        display_name = 'none'
        try:
            repoobj = RepoObject.query.filter(RepoObject.id == repoid).one()
            with log_context(repo=repoobj):
                display_name = repoobj.get_logical_path(path)
                # Delete data on disk.
                repoobj.delete_path(path)
                # Log success
                repoobj.add_message(
                    Message(
                        body=_("Deletion of file path '%s' completed successfully.") % display_name,
                        type=Message.TYPE_EVENT,
                    )
                )
                repoobj.commit()
        except Exception as e:
            cherrypy.db.clear_sessions()
            # Log failure
            if repoobj is not None:
                repoobj.add_message(
                    Message(
                        body=_("Deletion of file path '%s' failed: %s") % (display_name, e),
                        type=Message.TYPE_EVENT,
                    )
                )
                repoobj.commit()
            raise
        finally:
            cherrypy.db.clear_sessions()


def delete_repo(repoid):
    """Job used to delete a repository."""
    with log_context(repoid=repoid):
        # Make sure to start from a clean session.
        cherrypy.db.clear_sessions()
        repoobj = None
        try:
            repoobj = RepoObject.query.filter(RepoObject.id == repoid).one()
            with log_context(repo=repoobj):
                # Delete data on disk.
                repoobj.delete_repo()
                repoobj.commit()
        except Exception as e:
            cherrypy.db.clear_sessions()
            if repoobj is not None:
                repoobj.add_message(
                    Message(body=_("Deletion of repository failed: %s") % (e,), type=Message.TYPE_EVENT)
                )
                repoobj.commit()
            raise
        finally:
            cherrypy.db.clear_sessions()


def _run_provider_backup_job(repoid):
    with log_context(repoid=repoid):
        cherrypy.db.clear_sessions()
        try:
            try:
                repo_obj = (
                    RepoObject.query.join(RepoObject.provider)
                    .filter(
                        RepoObject.id == repoid,
                        RepoObject._status != RepoObject.STATUS_DELETING,
                    )
                    .first()
                )
            except Exception:
                cherrypy.db.session.rollback()
                logger.exception('cloud provider backup failed')
                raise
            if repo_obj is None:
                error = ValueError('repository not found or is being deleted')
                logger.error('cloud provider backup failed: %s', error)
                raise error

            with log_context(repo=repo_obj):
                try:
                    logger.info('starting cloud provider backup')

                    if not repo_obj.provider.is_credentials_configured:
                        raise ValueError('provider credentials not configured')

                    impl = repo_obj.provider.get_provider()
                    if impl is None:
                        raise ValueError('cloud backup provider is not supported')

                    impl.start_backup(repo_obj)

                    # Token sync inside start_backup runs in an independent
                    # transaction and clears the scoped session, which detaches
                    # repo_obj. Reload before committing.
                    cherrypy.db.clear_sessions()
                    repo_obj = RepoObject.query.filter(RepoObject.id == repoid).one()
                    repo_obj.commit()
                    logger.info('cloud provider backup completed')
                except Exception:
                    cherrypy.db.session.rollback()
                    logger.exception('cloud provider backup failed')
                    raise
        finally:
            cherrypy.db.clear_sessions()


def _split_path(path):
    """
    Split the given path into <username as str> / <path as bytes>
    """
    # First part is the username
    assert path
    if isinstance(path, str):
        path = os.fsencode(path)
    path = path.strip(b'/')
    if b'/' in path:
        username, path = path.split(b'/', 1)
        return username.decode('utf-8'), path
    else:
        return path.decode('utf-8'), b''


class RepoObject(MessageMixin, Base, RdiffRepo):
    DEFAULT_REPO_ENCODING = codecs.lookup((sys.getfilesystemencoding() or 'utf-8').lower()).name

    STATUS_DELETING = 'deleting'  # Mark for deletion.
    STATUS_INCOMPLETE = 'incomplete'  # Provider not configured

    __tablename__ = 'repos'
    __table_args__ = {'sqlite_autoincrement': True}

    id = Column('RepoID', Integer, primary_key=True, autoincrement=True)
    userid = Column('UserID', Integer, ForeignKey("users.UserID"), nullable=False)
    user = relationship('UserObject', back_populates="repo_objs", lazy="joined")
    repopath = Column('RepoPath', String, nullable=False, default='')
    maxage = Column('MaxAge', SmallInteger, nullable=False, server_default="0")  # threshold for overdue
    inactivity = Column('Inactivity', SmallInteger, nullable=False, server_default="0")  # threshold for inactive
    _encoding_name = Column('Encoding', String, default='')
    _keepdays = Column('keepdays', String, nullable=False, default="-1", info={'foo': 'bar'})
    _ignore_weekday = Column('IgnoreWeekday', Integer, nullable=False, server_default="0")
    notes = Column('notes', String, nullable=False, default='', server_default='')
    _status = Column('status', String, nullable=False, default='', server_default='', info={AUDIT_IGNORE: True})
    provider = relationship(
        'RepoProvider',
        back_populates='repo',
        uselist=False,
        cascade='all, delete-orphan',
        passive_deletes=True,
    )

    __table_args__ = {'sqlite_autoincrement': True}

    @classmethod
    def get_repo(cls, name, as_user=None, refresh=False):
        """
        Return the repository identified as `name`.
        `name` should be <username>/<repopath>
        """
        from ._user import UserObject

        username, repopath = _split_path(name)
        repopath = os.fsdecode(repopath).strip('/')

        # Check permissions
        as_user = getattr(cherrypy.serving.request, 'currentuser', as_user)
        if not as_user:
            raise AccessDeniedError("as_user or current user must be defined")
        if username != as_user.username and not as_user.is_admin:
            raise AccessDeniedError(name)

        # Search the repo in database
        query = RepoObject.query.join(UserObject, UserObject.id == RepoObject.userid).filter(
            and_(UserObject.username == username, RepoObject.repopath == repopath)
        )
        record = query.first()
        # If the repo is not found but refresh is requested
        if refresh and not record:
            if as_user.refresh_repos():
                as_user.commit()
            record = query.first()
        # If repo is not found, raise an error
        if not record:
            raise DoesNotExistError(username, repopath)
        return record

    @classmethod
    def get_repo_path(cls, path, as_user=None, refresh=False):
        """
        Return a the repository identified by the given `path`.
        `path` should be <username>/<repopath>/<subdir>
        """
        assert isinstance(path, bytes) or isinstance(path, str)
        sep = b'/' if isinstance(path, bytes) else '/'
        path = path.strip(sep) + sep

        # Since we don't know which part of the "path" is the repopath,
        # we need to do multiple search.
        try:
            startpos = 0
            while True:
                pos = path.index(sep, startpos)
                try:
                    # Run refresh only on first run.
                    repo_obj = cls.get_repo(path[:pos], as_user, refresh=refresh and startpos == 0)
                    break
                except DoesNotExistError:
                    # Raised when repo doesn't exists
                    startpos = pos + 1
            return repo_obj, path[pos + 1 : -1]
        except ValueError:
            raise DoesNotExistError(path)

    @classmethod
    def attach_statistics_info(cls, repo_objs):
        for repo in repo_objs:
            try:
                stats = repo.session_statistics
            except Exception:
                cherrypy.log('unexpected error trying to get session_statistics', traceback=True)
                stats = None

            if stats:
                repo.last_error_count = stats[-1].errors
                repo.last_error_date = stats[-1].date
                repo.last_filesize = stats[-1].sourcefilesize
                repo.first_backup_date = stats[0].date
                repo.backup_count = len(stats)
            else:
                repo.last_error_count = None
                repo.last_error_date = None
                repo.last_filesize = None
                repo.first_backup_date = None
                repo.backup_count = 0
        return repo_objs

    def __init__(self, *args, **kwargs):
        Base.__init__(self, *args, **kwargs)
        self.__init_on_load__()

    @orm.reconstructor
    def __init_on_load__(self):
        # RdiffRepo required an absolute full path, When the user_root is invalid, let generate an invalid full path.
        if not self.user.user_root:
            full_path = os.path.join('/user_has_an_empty_user_root/', self.repopath.strip('/'))
        elif not os.path.isabs(self.user.user_root):
            full_path = os.path.join('/user_has_a_relative_user_root/', self.repopath.strip('/'))
        else:
            full_path = os.path.join(self.user.user_root, self.repopath.strip('/'))
        RdiffRepo.__init__(self, full_path, encoding=self.encoding or RepoObject.DEFAULT_REPO_ENCODING)

    @property
    def name(self):
        # Repository name is the "repopath"
        return self.repopath

    @property
    def display_name(self):
        # String representation of repopath
        return self.repopath.strip('/')

    @property
    def owner(self):
        return self.user.username

    @hybrid_property
    def keepdays(self):
        try:
            return int(self._keepdays) if self._keepdays else -1
        except ValueError:
            return -1

    @keepdays.expression
    def keepdays(cls):
        return case_wrapper(
            (and_(cls._keepdays != None, cls._keepdays != ''), cls._keepdays.cast(Integer)),  # noqa
            else_=-1,
        )

    @keepdays.setter
    def keepdays(self, value):
        if value is None:
            self._keepdays = None
        else:
            self._keepdays = str(value)

    @hybrid_property
    def encoding(self):
        return (
            self._encoding_name
            if self._encoding_name is not None and self._encoding_name != ''
            else RepoObject.DEFAULT_REPO_ENCODING
        )

    @encoding.expression
    def encoding(cls):
        return case_wrapper(
            (and_(cls._encoding_name != None, cls._encoding_name != ''), cls._encoding_name),  # noqa
            else_=RepoObject.DEFAULT_REPO_ENCODING,
        )

    @encoding.setter
    def encoding(self, value):
        if value is None:
            raise ValueError(_('invalid encoding %s') % value)
        codec = encodings.search_function(value.lower())
        if not codec:
            raise ValueError(_('invalid encoding %s') % value)
        self._encoding_name = codec.name

    def schedule_delete_path(self, path):
        """Schedule deletion of the repository"""
        # Log event in database before scheduling.
        display_name = self.get_logical_path(path)
        self.add_message(
            Message(body=_("Deletion of file path '%s' has been scheduled.") % display_name, type=Message.TYPE_EVENT)
        )
        # Then schedule delete in background.
        add_post_commit_tasks(self.session, 'scheduler:add_job_now', delete_repo_path, self.id, path)

    def schedule_delete_repo(self):
        """
        Mark this repo for deletion.
        """
        # Log event in database before scheduling.
        self.add_message(Message(body=_("Deletion of repository has been scheduled."), type=Message.TYPE_EVENT))
        self._status = RepoObject.STATUS_DELETING
        add_post_commit_tasks(self.session, 'scheduler:add_job_now', delete_repo, self.id)

    def schedule_provider_backup(self):
        """
        Start backup in background.
        """
        # Check if the provider is configured.
        if not self.provider or not self.provider.is_credentials_configured:
            raise ValueError(_('Provider connection is incomplete.'))
        with log_context(repo=self):
            logger.info('scheduling cloud provider backup')
        cherrypy.engine.publish('scheduler:add_job_now', _run_provider_backup_job, self.id)

    def upsert(self):
        """
        Atomically insert this repository unless the user already has one with the same path.

        Use INSERT ... ON CONFLICT DO NOTHING on the unique (UserID, RepoPath) index, so a concurrent
        insert by another request can't raise an IntegrityError. Return True if a row was inserted.
        """
        session = cherrypy.db.session
        # Keep references before detaching: removing from the collection clears the `user` backref.
        userobj = self.user
        # The constructor attached this instance to the user's collection. Detach it: the row is
        # written by the statement below, and the ORM must not insert it again.
        if self in userobj.repo_objs:
            userobj.repo_objs.remove(self)
        if self in session:
            session.expunge(self)

        dialect = session.get_bind().dialect.name
        if dialect == 'postgresql':
            from sqlalchemy.dialects.postgresql import insert
        elif dialect == 'sqlite':
            from sqlalchemy.dialects.sqlite import insert
        else:
            raise NotImplementedError(f'repository upsert is not supported with dialect [{dialect}]')

        # ORM-enabled insert: the returned object is tracked by the session. Use mapped attribute
        # names (`_keepdays`, `_status`) since the hybrid/property names are not supported by bulk insert.
        stmt = (
            insert(RepoObject)
            .values(
                userid=userobj.id,
                repopath=self.repopath,
                maxage=self.maxage if self.maxage is not None else 0,
                inactivity=self.inactivity if self.inactivity is not None else 0,
                _encoding_name=self._encoding_name or '',
                _keepdays=self._keepdays if self._keepdays is not None else '-1',
                _ignore_weekday=self._ignore_weekday if self._ignore_weekday is not None else 0,
                notes=self.notes or '',
                _status=self._status or '',
            )
            .on_conflict_do_nothing(index_elements=[RepoObject.__table__.c.UserID, RepoObject.__table__.c.RepoPath])
            .returning(RepoObject)
        )
        inserted = session.execute(stmt).scalars().first()
        if inserted is None:
            # Another request inserted this repository first; reload the stale collection.
            session.expire(userobj, ['repo_objs'])
            return False
        # Audit the creation, as the ORM flush hook would have done, and reload the user's collection.
        inserted.add_message(
            Message(
                changes={'userid': ['', userobj.id], 'repopath': ['', self.repopath]},
                type=Message.TYPE_NEW,
            )
        )
        # Notify once committed.
        add_post_commit_tasks(session, 'repo_added', userobj, self.repopath)
        session.expire(userobj, ['repo_objs'])
        return True

    def delete_repo(self):
        # Delete repo on disk
        RdiffRepo.delete_repo(self)
        # Delete repo from database
        return super().delete()

    def restore(self, path, *args, **kwargs):
        # Log activity
        display_name = self.get_logical_path(path)
        self.add_message(Message(body=_("Restore file path %s") % display_name, type=Message.TYPE_EVENT))
        self.commit()
        #
        return super().restore(path, *args, **kwargs)

    @validates('maxage')
    def validate_maxage(self, key, value):
        int(value)
        return value

    @validates('_keepdays')
    def validate_keepdays(self, key, value):
        int(value)
        return value

    def __str__(self):
        if self.user:
            return f"{self.user.username}/{self.repopath}"
        return f"None/{self.repopath}"

    def __repr__(self):
        return f"RepoObject({self.id}, {self.repopath})"

    def __url_for__(self):
        value = quote(self.repopath, safe='/').strip('/')
        return f"{self.owner}/{value}"

    @property
    def ignore_weekday(self):
        """
        Return list of days to ignore. Index 0 is monday.
        """
        value = self._ignore_weekday
        return [idx for idx in range(0, 7) if value & (1 << idx)]

    @ignore_weekday.setter
    def ignore_weekday(self, value):
        """
        Set list of days to ignore. Index 0 is monday.
        """
        if not value:
            self._ignore_weekday = 0
        else:
            self._ignore_weekday = sum([1 << idx for idx in range(0, 7) if idx in value])

    def _count_active_days_backward(self, now: datetime, count: int) -> int:
        """
        Return the number of calendar days to go back from `now` such that
        exactly `maxage` non-ignored (active) days are included, skipping
        ignored weekdays.
        """
        active_weekdays = 7 - len(self.ignore_weekday)
        if active_weekdays <= 0:
            return 0  # no possible active days, avoid infinite/invalid computation

        # Full weeks contribute a fixed number of active days each
        full_weeks, remaining_active = divmod(count, active_weekdays)
        calendar_days = full_weeks * 7

        if remaining_active == 0:
            return calendar_days

        # Walk backward day by day only for the remainder (< 7 iterations)
        current_weekday = now.weekday()
        day_offset = 0
        while remaining_active > 0:
            day_offset += 1
            weekday = (current_weekday - day_offset) % 7
            if weekday not in self.ignore_weekday:
                remaining_active -= 1

        return calendar_days + day_offset

    def is_overdue(self):
        """
        Return True if no backup session found within `maxage` active days,
        skipping ignored weekdays.
        Return None if maxage is not configured.
        """
        if self.maxage <= 0:
            return None

        last_backup_date = self.last_backup_date
        if last_backup_date is None:
            return True

        now = datetime.now(tz=timezone.utc)
        elapsed_days = (now - last_backup_date).days

        # Quick check: if raw elapsed days < maxage, cannot be overdue
        if elapsed_days < self.maxage:
            return False

        # Determine how many calendar days back we need to accumulate `maxage` active days
        required_calendar_days = self._count_active_days_backward(now, self.maxage)

        # If last backup is older than that many calendar days, it's overdue
        return elapsed_days >= required_calendar_days

    def is_inactive(self):
        """
        Return True if lastest backup session doesn't contains any activity.
        """
        if self.inactivity <= 0 or self.inactivity < self.maxage:
            return None

        now = datetime.now(tz=timezone.utc)
        required_calendar_days = self._count_active_days_backward(now, self.inactivity)
        cutoff = now - timedelta(days=required_calendar_days)

        if not self.session_statistics:
            return None

        # Use slice to get sessions within the inactivity window
        recent_sessions = self.session_statistics[cutoff:now]

        # Check if any session has file activity
        for stats in recent_sessions:
            if stats.newfiles > 0 or stats.deletedfiles > 0 or stats.changedfiles > 0:
                return False  # Found activity

        return True

    @property
    def status(self):
        """
        This implementation merge the database status with the on-disk status.
        """
        # Deleting takes priority
        if self._status == RepoObject.STATUS_DELETING:
            return (RepoObject.STATUS_DELETING, _("Deletion in progress..."), _('Deleting'))

        # Check for incomplete configuration.
        if self.provider and not self.provider.is_credentials_configured:
            return (self.STATUS_INCOMPLETE, _('Cloud service settings incomplete.'), _('Incomplete'))

        try:
            # Get base filesystem status
            repo_status = RdiffRepo.status.__get__(self, self)
            if repo_status[0] != 'ok':
                return repo_status
        except Exception:
            cherrypy.log('unexpected error trying to get repo status', traceback=True)
            return ('broken', _("Unable to retrieve the backup status. Please try again later."), _("Broken"))

        # Check overdue
        if self.is_overdue():
            return ('overdue', _('Last backup is older than %s days.') % self.maxage, _('Overdue'))

        # Check inactive
        if self.is_inactive():
            return ('inactive', _('No file activity detected in the last %s days.') % self.inactivity, _('Inactive'))

        return repo_status

    def listdir(self, path):
        """
        Override this implementation to include disk usage data.
        """
        # Get on disk values
        entries = super().listdir(path)
        if not entries:
            return []

        # Query disk usage for the given path
        from ._diskusage import DiskUsage

        # Normalize path for database lookup.
        path = os.path.normpath(path).strip(b'/')
        if path == b'.':
            path = b''
        du_by_path = {
            du.logical_path: du
            for du in DiskUsage.query.filter(
                DiskUsage.repoid == self.id,
                DiskUsage.parent_path == path,
            ).all()
        }

        for entry in entries:
            du = du_by_path.get(entry.path)
            if du:
                entry.mirror_size = du.mirror_size
                entry.increments_size = du.increments_size
            else:
                entry.mirror_size = None
                entry.increments_size = None

        return entries


repo_user_repopath_index = Index('repo_user_repopath_index', RepoObject.userid, RepoObject.repopath, unique=True)


@event.listens_for(Base.metadata, 'after_create')
def update_repo_schema(target, conn, **kw):
    # Add repo's Encoding
    if not column_exists(conn, RepoObject._encoding_name):
        column_add(conn, RepoObject._encoding_name)
    if not column_exists(conn, RepoObject._keepdays):
        column_add(conn, RepoObject._keepdays)
    # Add ignore_weekday column to repo table
    if not column_exists(conn, RepoObject._ignore_weekday):
        column_add(conn, RepoObject._ignore_weekday)
    # Add notes column
    if not column_exists(conn, RepoObject.notes):
        column_add(conn, RepoObject.notes)
    # Add status column
    if not column_exists(conn, RepoObject._status):
        column_add(conn, RepoObject._status)
    # Add inactivity column
    if not column_exists(conn, RepoObject.inactivity):
        column_add(conn, RepoObject.inactivity)
    # Normalize repository names and remove duplicate or nested paths before adding the unique index.
    result = RepoObject.query.with_entities(RepoObject.id, RepoObject.userid, RepoObject.repopath).all()
    normalized_repos = sorted(
        (row.userid, row.repopath.strip('/') if row.repopath != '.' else '', row.id) for row in result
    )
    retained_paths = {}
    for userid, repopath, repoid in normalized_repos:
        parent_paths = retained_paths.setdefault(userid, [])
        if any(parent == '' or repopath == parent or repopath.startswith(parent + '/') for parent in parent_paths):
            RepoObject.query.filter(RepoObject.id == repoid).delete()
        else:
            parent_paths.append(repopath)
            RepoObject.query.filter(RepoObject.id == repoid).update({RepoObject.repopath: repopath})

    # Create uniq index.
    if not index_exists(conn, 'repo_user_repopath_index'):
        repo_user_repopath_index.create(bind=conn)


@event.listens_for(RepoObject._encoding_name, "set")
def encoding_set(target, value, oldvalue, initiator):
    """When updating encoding, also update the codec in backend."""
    if value is None:
        # Do nothing
        return
    codec = encodings.search_function(value)
    if codec:
        target._encoding = codec


@event.listens_for(Session, 'before_flush')
def user_before_flush(session, flush_context, instances):
    """
    Publish event when repo is added
    """
    from ._user import UserObject

    for repoobj in session.new:
        if isinstance(repoobj, RepoObject):
            userobj = repoobj.user or UserObject.query.filter(UserObject.id == repoobj.userid).first()
            cherrypy.engine.publish('repo_added', userobj, repoobj.repopath)


@event.listens_for(Session, 'after_flush')
def repo_after_flush(session, flush_context):
    """
    Publish event when repo is deleted.
    """
    from ._user import UserObject

    for repoobj in session.deleted:
        if isinstance(repoobj, RepoObject):
            userobj = repoobj.user or UserObject.query.filter(UserObject.id == repoobj.userid).first()
            add_post_commit_tasks(session, 'repo_deleted', userobj, repoobj.repopath)
