"""REGISTRY_ADD_PERSON_001: the Add person modal in a real browser (Microsoft Edge through Playwright).

Opt-in: RFONE_TEST_BROWSER=1. The Registry page and its real JavaScript are served on a loopback port from the same
disposable fixture as test_registry_add_person_once.py (SQLite, local JSON Clover). No network, no real merchant.
"""
import os
import sqlite3
from contextlib import closing
import threading
import time
import unittest
from unittest.mock import patch

from jinja2 import ChoiceLoader, DictLoader
from werkzeug.serving import make_server

import test_registry_add_person_once as once
from rfone_data_store.technical.connectors.clover import employee_writer as writer_module

# The real base.html needs the whole application; this stub keeps what the modal needs: the shared modal
# script, the flashed messages and the page content.
BASE = '''<!doctype html><html lang="{{ lang }}"><head>
<script defer src="{{ url_for('static', filename='js/rf-one-modal.js') }}"></script>{% block head_extra %}{% endblock %}</head>
<body>{% with messages = get_flashed_messages(with_categories=true) %}{% for category, message in messages %}
<p class="flash flash-{{ category }}">{{ message }}</p>{% endfor %}{% endwith %}{% block content %}{% endblock %}</body></html>'''


@unittest.skipUnless(os.getenv('RFONE_TEST_BROWSER'), 'Opt-in real-browser test (RFONE_TEST_BROWSER=1)')
class AddPersonBrowserTest(unittest.TestCase):
    # Fixture helpers only (not the SQLite test cases themselves).
    tearDown = once.AddPersonOnceTest.tearDown
    prepare, cards, employees = once.AddPersonOnceTest.prepare, once.AddPersonOnceTest.cards, once.AddPersonOnceTest.employees
    links, data, inject = once.AddPersonOnceTest.links, once.AddPersonOnceTest.data, once.AddPersonOnceTest.inject

    def setUp(self):
        once.AddPersonOnceTest.setUp(self)
        # The redirected GET reads while the simulated Clover worker commits.
        with closing(sqlite3.connect(self.engine.url.database)) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
        self.prepare()
        self.app.static_folder = str(once.immediate.base.ROOT / 'RF-One Web/static')
        self.app.jinja_loader = ChoiceLoader([DictLoader({'base.html': BASE}), self.app.jinja_loader])
        self.app.jinja_env.globals['lang'] = 'en'
        self.server = make_server('127.0.0.1', 0, self.app, threaded=True)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.url = f'http://127.0.0.1:{self.server.server_port}/admin/roles?tab=people'
        from playwright.sync_api import sync_playwright
        self.playwright = sync_playwright().start()
        self.addCleanup(self.playwright.stop)
        self.browser = self.playwright.chromium.launch(**({"executable_path":os.environ["RFONE_CHROMIUM"]} if os.getenv("RFONE_CHROMIUM") else {"channel":"msedge"}), headless=True)
        self.addCleanup(self.browser.close)
        self.page = self.browser.new_page()
        self.posts = []
        self.page.on('request', lambda r: self.posts.append(r.url) if r.method == 'POST' else None)

    def fill_new_person(self, name, site='MD', role='Server'):
        page = self.page
        page.goto(self.url)
        page.click('[data-new-person]')
        page.wait_for_selector('#person-dialog:not([hidden])')
        page.fill('#person-editor [name=name]', name)
        company = self.sites[site]['company_id']
        page.check(f'#person-editor [name=company_ids][value="{company}"]')
        page.click(f'#person-role-rows [data-company-id="{company}"] button.link-button')
        page.select_option(f'#person-role-rows [data-company-id="{company}"] [data-role]', str(self.roles[role]))

    def dialog_open(self):
        return self.page.is_visible('#person-dialog')

    def test_save_closes_the_modal_reloads_the_list_and_shows_clover(self):
        self.fill_new_person('Browser Person')
        self.page.click('#person-save-button')
        self.page.wait_for_load_state('load')
        self.page.wait_for_selector('.flash')
        self.assertFalse(self.dialog_open())
        self.assertIn('Clover up to date', self.page.inner_text('body'))
        self.assertIn('Browser Person', self.page.inner_text('#people-table'))
        self.assertEqual(len(self.cards('Browser Person')), 1)
        self.assertEqual(len(self.employees('MD')), 1)

    def test_double_click_and_enter_send_one_request_while_saving(self):
        original = writer_module.SimulatedCloverEmployeeWriter.create_employee

        def slow_create(writer, **kw):
            time.sleep(1.5)
            return original(writer, **kw)

        with patch.object(writer_module.SimulatedCloverEmployeeWriter, 'create_employee', slow_create):
            self.fill_new_person('Double Click')
            button = self.page.locator('#person-save-button')
            # Watch the Save button from the moment of the first click: its state is recorded before the page
            # leaves, and the second click and Enter arrive while the first request is still running.
            self.page.evaluate('''() => { const b = document.getElementById('person-save-button');
                b.addEventListener('click', () => setTimeout(() => {
                    sessionStorage.setItem('saveState', (b.disabled ? 'disabled' : 'enabled') + '|' + b.textContent); }, 0)); }''')
            button.dblclick(no_wait_after=True)
            self.page.keyboard.press('Enter')
            self.page.wait_for_selector('.flash', timeout=15000)
        self.assertEqual(len([u for u in self.posts if '/admin/roles' in u]), 1)
        self.assertEqual(self.page.evaluate("sessionStorage.getItem('saveState')"), 'disabled|Saving...')
        self.assertFalse(self.dialog_open())
        self.assertEqual(len(self.cards('Double Click')), 1)
        self.assertEqual(len(self.employees('MD')), 1)

    def test_registry_error_keeps_the_modal_with_the_data_and_save_enabled(self):
        self.fill_new_person('   ')
        self.page.click('#person-save-button')
        self.page.wait_for_selector('#person-dialog:not([hidden]) .profile-form-error')
        self.assertTrue(self.dialog_open())
        self.assertFalse(self.page.locator('#person-save-button').is_disabled())
        self.assertEqual(self.page.input_value('#person-editor [name=create_token]') != '', True)
        company = self.sites['MD']['company_id']
        self.assertTrue(self.page.is_checked(f'#person-editor [name=company_ids][value="{company}"]'))
        self.assertEqual(self.employees('MD'), {})

    def test_clover_error_closes_the_modal_and_reports_it(self):
        self.inject('MD', 'create', 'refuse')
        self.fill_new_person('Refused Person')
        self.page.click('#person-save-button')
        self.page.wait_for_selector('.flash-error')
        self.assertFalse(self.dialog_open())
        self.assertIn('Clover not synchronized', self.page.inner_text('.flash-error'))
        self.assertEqual(len(self.cards('Refused Person')), 1)

    def test_duplicate_question_cancel_open_and_create_anyway(self):
        self.fill_new_person('Alexus Beyer', site='WP')
        self.page.click('#person-save-button'); self.page.wait_for_selector('.flash')
        # Same name in the other site: the list of possible duplicates and three choices.
        self.fill_new_person('alexus beyer', site='MD')
        self.page.click('#person-save-button')
        self.page.wait_for_selector('[data-duplicate-question]')
        row = self.page.inner_text('[data-duplicate-question] tr[data-duplicate]')
        self.assertIn('Alexus Beyer', row); self.assertIn('WP · Server', row)
        self.page.click('[data-duplicate-cancel]')
        self.assertFalse(self.dialog_open())
        self.assertEqual(len(self.cards('Alexus Beyer')), 1)
        # Open existing person opens the existing card in the editor.
        self.fill_new_person('Alexus Beyer', site='MD')
        self.page.click('#person-save-button')
        self.page.wait_for_selector('[data-open-existing]')
        self.page.click('[data-open-existing]')
        self.page.wait_for_selector('#person-dialog:not([hidden])')
        self.assertEqual(self.page.input_value('#person-editor [name=person]'), f'employee:{self.cards("Alexus Beyer")[0]}')
        self.assertEqual(self.page.input_value('#person-editor [name=action]'), 'person_save')
        # Create anyway – Different person: a second card, created on Clover at MD.
        self.fill_new_person('Alexus Beyer', site='MD')
        self.page.click('#person-save-button')
        self.page.wait_for_selector('[data-create-anyway]')
        self.page.click('[data-create-anyway]')
        self.page.wait_for_selector('.flash')
        self.assertFalse(self.dialog_open())
        self.assertEqual(len(self.cards('Alexus Beyer')), 2)
        self.assertEqual(len(self.employees('MD')), 1)


    def test_existing_contact_only_offers_existing_card(self):
        for n in range(2):
            self.fill_new_person('Example Person', site='MD')
            self.page.fill('#person-editor [name=email]', 'example@example.invalid')
            self.page.click('#person-save-button')
            self.page.wait_for_selector('[data-open-existing]' if n else '.flash', timeout=10000)
        self.assertEqual(self.page.locator('[data-create-anyway]').count(), 0)
        self.assertEqual(len(self.cards('Example Person')), 1)
        self.assertEqual(len(self.employees('MD')), 1)

    def test_enter_from_person_link_saves_without_dismissing(self):
        self.test_save_closes_the_modal_reloads_the_list_and_shows_clover()
        page = self.page
        key = page.locator('[data-person-row]').filter(has_text='Browser Person').get_attribute('data-person-row')
        page.goto(self.url + '&person=' + key + '#dismissed-people')
        page.fill('#person-dismissal-date', '2025-01-01')
        page.fill('#person-editor [name=name]', 'Still Active')
        page.press('#person-editor [name=name]', 'Enter')
        page.wait_for_url(self.url + '#people-table', timeout=6000)
        self.assertFalse(self.dialog_open())
        self.assertIn('Still Active', page.inner_text('#people-table'))

    def test_explicit_dismissal_closes_editor(self):
        self.test_save_closes_the_modal_reloads_the_list_and_shows_clover()
        page = self.page
        page.locator('[data-person-row]').filter(has_text='Browser Person').locator('[data-edit-person]').click()
        page.fill('#person-dismissal-date', '2025-01-01')
        page.click('#person-dismiss-button')
        page.wait_for_url(self.url + '#dismissed-people', timeout=6000)
        self.assertFalse(self.dialog_open())
        self.assertIn('Browser Person', page.text_content('#dismissed-people'))

    def test_edit_returns_before_clover(self):
        self.test_save_closes_the_modal_reloads_the_list_and_shows_clover()
        page = self.page
        page.evaluate("document.querySelector('#people-table').open=true")
        key = page.locator('[data-person-row]').filter(has_text='Browser Person').get_attribute('data-person-row')
        page.select_option('#filter-name', key)
        company = str(self.sites['MD']['company_id'])
        role = str(self.roles['Server'])
        page.select_option('#filter-company', company)
        page.select_option('#filter-role', role)

        def assert_list_start():
            self.assertEqual(page.url, self.url + '#people-table')
            self.assertFalse(self.dialog_open())
            self.assertEqual(page.locator('[data-person-filter]').evaluate_all('els => els.map(el => el.value)'), ['', '', ''])
            self.assertTrue(page.locator('#people-table[open]').is_visible())
            self.assertLess(page.locator('[data-person-row]').first.bounding_box()['y'], page.viewport_size['height'])
            self.assertGreaterEqual(page.locator('#people-table').bounding_box()['y'], -1)

        def assert_filters():
            self.assertEqual(page.input_value('#filter-name'), key)
            self.assertEqual(page.input_value('#filter-company'), company)
            self.assertEqual(page.input_value('#filter-role'), role)
            self.assertEqual(page.locator('[data-person-row]:visible').count(), 1)

        page.click('[data-edit-person="'+key+'"]')
        page.keyboard.press('Escape')
        self.assertFalse(self.dialog_open())
        assert_filters()
        page.click('[data-edit-person="'+key+'"]')
        page.fill('#person-editor [name=name]', 'Edited Person')
        gate = threading.Event()
        cls = writer_module.SimulatedCloverEmployeeWriter
        original = cls.set_roles
        def slow(instance, *args, **kwargs):
            gate.wait(15)
            return original(instance, *args, **kwargs)
        with patch.object(cls, 'set_roles', slow):
            try:
                page.click('#person-save-button', timeout=5000)
                page.wait_for_selector('[data-sync-status]:has-text("Syncing")',timeout=5000)
                self.assertFalse(self.dialog_open())
                assert_list_start()
                self.assertIn('Edited Person',page.inner_text('#people-table'))
            finally:
                gate.set()
            page.wait_for_selector('[data-sync-status]:has-text("Synced")',timeout=6000)
            assert_list_start()
            self.assertEqual(len(self.employees('MD')),1)

if __name__ == '__main__':
    unittest.main()
