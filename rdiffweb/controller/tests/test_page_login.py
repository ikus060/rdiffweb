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
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import cherrypy
from cherrypy_foundation.tools.sessions_timeout import SESSION_PERSISTENT, SESSION_START_TIME
from parameterized import parameterized, parameterized_class

import rdiffweb.test
from rdiffweb.core.model import SessionObject, UserObject


class LoginPageTest(rdiffweb.test.WebCase):
    default_config = {'password-max-length': 16}

    def setUp(self):
        super().setUp()
        self.listener = MagicMock()
        cherrypy.engine.subscribe('user_added', self.listener.user_added, priority=50)
        cherrypy.engine.subscribe('user_updated', self.listener.user_updated, priority=50)
        cherrypy.engine.subscribe('user_deleted', self.listener.user_deleted, priority=50)
        cherrypy.engine.subscribe('user_login', self.listener.user_login, priority=50)
        cherrypy.engine.subscribe('user_password_changed', self.listener.user_password_changed, priority=50)

    def tearDown(self):
        cherrypy.engine.unsubscribe('user_added', self.listener.user_added)
        cherrypy.engine.unsubscribe('user_updated', self.listener.user_updated)
        cherrypy.engine.unsubscribe('user_deleted', self.listener.user_deleted)
        cherrypy.engine.unsubscribe('user_login', self.listener.user_login)
        cherrypy.engine.unsubscribe('user_password_changed', self.listener.user_password_changed)
        return super().tearDown()

    def test_getpage(self):
        # When making a query to a page while unauthenticated
        self.getPage('/')
        # Then user is redirected to login page
        self.assertStatus('303 See Other')
        self.assertHeaderItemValue('Location', self.baseurl + '/login/')
        # Then a session object is created without a username
        self.assertEqual(1, SessionObject.query.filter(SessionObject.session_id == self.session_id).count())
        session = SessionObject.query.filter(SessionObject.session_id == self.session_id).first()
        self.assertIsNone(session.data.get(SessionObject.SESSION_USER_KEY))

    def test_getpage_selenium(self):
        # Given a user browsing the login page without authentication.
        with self.selenium() as driver:
            # When getting web page.
            driver.get(self.baseurl + '/login/')
            # Then the web page contain a login form
            driver.find_element('css selector', 'input[name=login]')
            # Then the web page is loaded without error.
            self.assertFalse(driver.get_log('browser'))

    def test_login_success(self):
        # Given an anonymous user
        self.getPage('/')
        prev_session_id = self.session_id
        # Then user is redirected to /login page
        self.assertStatus('303 See Other')
        self.assertHeaderItemValue('Location', self.baseurl + '/login/')
        # When authenticating with valid credentials.
        self.getPage('/login/', method='POST', body={'login': self.USERNAME, 'password': self.PASSWORD})
        # Then a new session_id is generated
        self.assertNotEqual(prev_session_id, self.session_id)
        # Then user is redirected
        self.assertStatus('303 See Other')
        self.assertHeaderItemValue('Location', self.baseurl + '/')
        # Then a session object is created with a username
        self.assertEqual(1, SessionObject.query.filter(SessionObject.session_id == self.session_id).count())
        SessionObject.query.filter(SessionObject.session_id == self.session_id).first()
        session = SessionObject.query.filter(SessionObject.session_id == self.session_id).one()
        self.assertEqual('admin', session.data[SessionObject.SESSION_USER_KEY])
        self.assertIsNotNone(session.data[SESSION_START_TIME])
        # Check if listener called
        userobj = UserObject.get_user(self.USERNAME)
        self.listener.user_login.assert_called_once_with(userobj)
        # Then a message get logged.
        cherrypy.scheduler.wait_for_jobs()
        user = UserObject.get_user(self.USERNAME)
        self.assertEqual("User login to web application", user.messages[-1].body)
        self.assertEqual(userobj.id, user.messages[-1].author_id)

    def test_login_case_insensitive(self):
        # When authenticating with valid credentials with all uppercase username
        self.getPage('/login/', method='POST', body={'login': self.USERNAME.upper(), 'password': self.PASSWORD})
        # Then login is successful
        self.assertStatus('303 See Other')
        self.assertHeaderItemValue('Location', self.baseurl + '/')
        self.getPage(f'/home/{self.USERNAME}')
        self.assertStatus(200)

    def test_cookie_http_only(self):
        # Given a request made to rdiffweb
        # When receiving the response
        self.getPage('/')
        # Then the header contains Set-Cookie with HttpOnly
        cookie = self.assertHeader('Set-Cookie')
        self.assertIn('HttpOnly', cookie)

    def test_login_with_plaintext(self):
        """
        Requesting plain text without being authenticated should show the login form.
        """
        # When querying root page without authentication
        self.getPage('/', headers=[("Accept", "text/plain")])
        # Then user is redirected to /login page
        self.assertStatus('303 See Other')
        self.assertHeaderItemValue('Location', self.baseurl + '/login/')

    @parameterized.expand(
        [
            ('with_root', '/home/admin'),
            ('with_browse_url', '/browse/admin/testcases/Revisions/'),
            ('with_encoded_url', '/browse/admin/testcases/DIR%EF%BF%BD/'),
            (
                'with_broken_encoding',
                '/restore/admin/testcases/Fichier%20avec%20non%20asci%20char%20%C9velyne%20M%E8re.txt/?date=1415221507',
            ),
            ('with_query_string', '/restore/admin/testcases/Revisions?date=1477434528'),
            ('with_multiple_query_string', '/restore/admin/testcases/Revisions?date=1477434528&kind=tar.gz'),
            ('with_admin', '/admin/users/'),
        ]
    )
    def test_login(self, unused, original_url):
        # Given an unauthenticated user
        # Query the page without login-in
        self.getPage(original_url)
        # Then user is redirected to the login page
        self.assertStatus('303 See Other')
        self.assertHeaderItemValue('Location', self.baseurl + '/login/')
        # When authentication is successful
        self.getPage('/login/', method='POST', body={'login': self.USERNAME, 'password': self.PASSWORD})
        # Then user is redirected to original URL
        self.assertStatus('303 See Other')
        self.assertHeaderItemValue('Location', self.baseurl + original_url)
        # Then cookie is not persistent
        self.assertNotIn('expires', self.cookies[0][1])
        self.assertNotIn('Max-Age', self.cookies[0][1])
        # When requesting the original page
        self.getPage(original_url)
        # Then page return without error
        self.assertStatus(200)

    def test_getpage_with_redirect_fill_login_default(self):
        # Given an unauthenticated user
        # Query the page without login-in
        self.getPage('/browse/admin/testcases/')
        # Then user is redirected to login page.
        self.assertStatus(303)
        self.assertHeaderItemValue('Location', self.baseurl + '/login/')
        # Then login page default username is "admin"
        self.getPage('/login/')
        self.assertInBody('value="admin"')

    def test_getpage_with_qs_fill_login_default(self):
        # Given an unauthenticated user
        # Query the login page with /?login=foo
        self.getPage('/login/?login=foo')
        # Then the loging get displayed and the login field is pre-fill with "foo"
        self.assertStatus(200)
        self.assertInBody('value="foo"')

    def test_getpage_without_username(self):
        """
        Check if error is raised when requesting /login without a username.
        """
        self.getPage('/login/', method='GET')
        self.assertStatus('200 OK')

    def test_getpage_with_username_too_long(self):
        b = {'login': 'admin' * 52, 'password': 'admin123'}
        self.getPage('/login/', method='POST', body=b)
        self.assertStatus('200 OK')
        self.assertInBody('Login too long.')

    def test_getpage_with_empty_password(self):
        """
        Check if authentication is failing without a password.
        """
        b = {'login': 'admin', 'password': ''}
        self.getPage('/login/', method='POST', body=b)
        self.assertStatus('200 OK')
        self.assertInBody('This field is required.')
        # Then listener is not called
        self.listener.user_login.assert_not_called()

    def test_getpage_with_password_too_long(self):
        # Given the configured 16-character limit and a 17-character password
        self.assertEqual(16, cherrypy.tree.apps[''].cfg.password_max_length)
        body = {'login': self.USERNAME, 'password': 'x' * 17}

        # When submitting the login form
        self.getPage('/login/', method='POST', body=body)

        # Then validation rejects it before authentication
        self.assertStatus('200 OK')
        self.assertInBody('Password too long.')
        self.listener.user_login.assert_not_called()

    def test_getpage_with_invalid_url(self):
        self.getPage('/login/kefuxian.mvc', method='GET')
        self.assertStatus('303 See Other')

    def test_post_with_invalid_url(self):
        self.getPage('/login/kefuxian.mvc', method='POST')
        self.assertStatus(405)

    def test_login_twice(self):
        # Given an authenticated user
        self.getPage('/login/', method='POST', body={'login': self.USERNAME, 'password': self.PASSWORD})
        self.assertStatus(303)
        self.assertHeaderItemValue('Location', self.baseurl + "/")
        self.getPage(f'/home/{self.USERNAME}')
        self.assertStatus(200)
        self.assertInBody(self.USERNAME)
        # Given another user
        userobj = UserObject.add_user('otheruser', password='password')
        userobj.commit()
        # When trying to re-authenticated with login page
        self.getPage('/login/', method='POST', body={'login': 'otheruser', 'password': 'password'})
        # Then user is still authenticated with previous user
        self.assertStatus(303)
        self.assertHeaderItemValue('Location', self.baseurl + "/")
        self.getPage(f'/home/{self.USERNAME}')
        self.assertStatus(200)
        self.assertInBody(self.USERNAME)

    def test_login_persistent(self):
        # Given a user authenticated with persistent
        self.getPage('/logout', method="POST")
        self.assertStatus(303)
        self.getPage(
            '/login/', method='POST', body={'login': self.USERNAME, 'password': self.PASSWORD, 'persistent': '1'}
        )
        self.assertStatus(303)
        # Then a persistent cookie is return
        self.assertIn('expires', self.cookies[0][1])
        self.assertIn('Max-Age', self.cookies[0][1])
        # Then a session is created with persistent flag
        session = SessionObject.query.filter(SessionObject.session_id == self.session_id).one()
        self.assertTrue(session.data[SESSION_PERSISTENT])
        # Then session timeout is 30 days in future
        now = datetime.now(tz=timezone.utc)
        self.assertAlmostEqual(session.expiration_time - now, timedelta(days=7), delta=timedelta(seconds=5))

    def test_disabled_user(self):
        # Given a disabled user
        userobj = UserObject.add_user('myuser', password='password')
        userobj.status = UserObject.STATUS_DISABLED
        userobj.commit()
        # When trying to login
        self.getPage('/login/', method='POST', body={'login': 'myuser', 'password': 'password'})
        self.assertStatus(200)
        # Then authentication is refused
        self.assertInBody("Invalid username or password.")


class LoginPageWithCustomConfig(rdiffweb.test.WebCase):
    default_config = {
        'welcomemsg': 'default message',
        'welcomemsg[fr]': 'french message',
        'header-name': 'MY-HEADER-NAME',
    }

    def test_getpage_default(self):
        """
        Make sure the login page can be rendered without error.
        """
        self.getPage('/login/', headers=[("Accept-Language", "it")])
        self.assertStatus('200 OK')
        self.assertInBody('default message')
        self.assertInBody('MY-HEADER-NAME')

    def test_getpage_french(self):
        """
        Make sure the login page can be rendered without error.
        """
        self.getPage('/login/', headers=[("Accept-Language", "fr")])
        self.assertStatus('200 OK')
        self.assertInBody('french message')


@parameterized_class(
    [
        {"default_config": {'rate-limit': 5}},
        {"default_config": {'rate-limit': 5, 'rate-limit-dir': '/tmp'}},
    ]
)
class LoginPageRateLimitTest(rdiffweb.test.WebCase):
    def setUp(self):
        cherrypy.tools.ratelimit.reset()
        return super().setUp()

    def tearDown(self):
        cherrypy.tools.ratelimit.reset()
        return super().tearDown()

    def test_login_ratelimit(self):
        # Given an unauthenticate
        # When requesting multiple time the login page
        for i in range(0, 5):
            self.getPage('/login/', method='POST', body={'login': 'invalid', 'password': 'invalid'})
            self.assertStatus(200)
        # Then a 429 error (too many request) is return
        self.getPage('/login/', method='POST', body={'login': 'invalid', 'password': 'invalid'})
        self.assertStatus(429)

    def test_login_ratelimit_forwarded_for(self):
        # Given an unauthenticate
        # When requesting multiple time the login page with different `X-Forwarded-For`
        for i in range(0, 5):
            self.getPage(
                '/login/',
                headers=[('X-Forwarded-For', '127.0.0.%s' % i)],
                method='POST',
                body={'login': 'invalid', 'password': 'invalid'},
            )
            self.assertStatus(200)
        # Then original IP get blocked
        self.getPage(
            '/login/',
            headers=[('X-Forwarded-For', '127.0.0.%s' % i)],
            method='POST',
            body={'login': 'invalid', 'password': 'invalid'},
        )
        self.assertHeaderItemValue('X-Ratelimit-Limit', '5')
        self.assertHeaderItemValue('X-Ratelimit-Remaining', '0')
        self.assertHeader('X-Ratelimit-Reset')
        self.assertStatus(429)

    def test_login_ratelimit_real_ip(self):
        # Given an unauthenticate
        # When requesting multiple time the login page with different `X-Real-IP`
        for i in range(0, 5):
            self.getPage(
                '/login/',
                headers=[('X-Real-IP', '127.0.0.128')],
                method='POST',
                body={'login': 'invalid', 'password': 'invalid'},
            )
            self.assertStatus(200)
        # Then the X-Real-IP get blocked
        self.getPage(
            '/login/',
            headers=[('X-Real-IP', '127.0.0.128')],
            method='POST',
            body={'login': 'invalid', 'password': 'invalid'},
        )
        self.assertStatus(429)


class LoginPageWithTimeout(rdiffweb.test.WebCase):

    def test_login(self):
        # Given a valid user in database with a password
        userobj = UserObject.add_user('tom', 'password')
        userobj.commit()
        # When trying to login
        self.getPage(
            '/login/',
            method='POST',
            body={'login': 'tom', 'password': 'password'},
        )
        # Then login is successful
        self.assertStatus(303)
        self.assertHeaderItemValue('Location', self.baseurl + '/')


class LogoutPageTest(rdiffweb.test.WebCase):
    def test_getpage_without_login(self):
        # Given an unauthenticated user
        # When Accessing logout page directly
        self.getPage('/logout', method="POST")
        # Then user is redirect to root '/'
        self.assertStatus('303 See Other')
        self.assertHeaderItemValue('Location', self.baseurl + '/')

    def test_getpage_with_login(self):
        # Given an anonymous user
        self.getPage('/')
        prev_session_id = self.session_id
        # Login
        b = {'login': 'admin', 'password': 'admin123'}
        self.getPage('/login/', method='POST', body=b)
        self.assertStatus('303 See Other')
        # Then a new session id is generated
        self.assertNotEqual(prev_session_id, self.session_id)
        prev_session_id = self.session_id
        # Get content of a page.
        self.getPage("/prefs/general")
        self.assertStatus('200 OK')
        # When logout
        self.getPage('/logout', method="POST")
        # Then a new session id is generated
        self.assertNotEqual(prev_session_id, self.session_id)
        # Then user is redirected to root page
        self.assertStatus('303 See Other')
        self.assertHeaderItemValue('Location', self.baseurl + '/')
        # Get content of a page.
        self.getPage("/prefs/general")
        self.assertStatus('303 See Other')
        self.assertHeaderItemValue('Location', self.baseurl + '/login/')
