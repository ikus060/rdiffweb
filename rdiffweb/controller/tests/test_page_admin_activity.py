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

from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

import rdiffweb.test


class AdminActivityTest(rdiffweb.test.WebCase):
    login = True

    def test_get_activity(self):
        # Given an application with log file
        # When getting the system log page
        self.getPage("/admin/activity/")
        # Then the page return without error
        self.assertStatus(200)
        # Then an ajax table is displayed
        self.assertInBody('data-ajax="http://127.0.0.1:%s/admin/activity/data.json"' % self.PORT)

    def test_get_activity_selenium(self):
        # Given a user browsing the system logs.
        with self.selenium() as driver:
            # When getting web page.
            driver.get(self.baseurl + '/admin/activity/')
            # When the page loads
            # Then the activity table is rendered
            driver.find_element('css selector', 'table[data-ajax]')
            # Then the web page is loaded without error.
            self.assertFalse(driver.get_log('browser'))
            # Then page contains system activity
            # Then system activity is loaded into the table
            WebDriverWait(driver, timeout=10).until(
                EC.text_to_be_present_in_element((By.CSS_SELECTOR, 'table[data-ajax] tbody'), 'New repository')
            )

    def test_data_json(self):
        # Given a database with system activity
        # When getting data.json
        data = self.getJson("/admin/activity/data.json")
        # Then it contains activity data.
        self.assertTrue(len(data['data']) > 1)
