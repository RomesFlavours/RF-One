import json
import os
import sys
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bootstrap  # noqa: F401
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from rfone_data_store import models as m
# Main's models point at the kitchen recipe tables; register them so the test database can be built.
from rfone_data_store import kitchen as _kitchen_tables  # noqa: F401
from app import create_app
from store import Board, Ticket, now, release, save_ticket
from sync import run_cycle
import sync

VIEW, RELEASE, SECRET = 'v'*40, 'r'*40, 's'*40


class Clover:
    merchant_id = 'merchant'
    fail_lines = False
    frozen = False
    lines = None
    def __init__(self):
        stamp = int((now()-timedelta(minutes=2)).timestamp()*1000)
        self.orders = [{'id':'order-1','title':'#3 - OUTSIDE','createdTime':stamp,
                        'modifiedTime':stamp,'state':'open'}]
        self.lines = [{'id':'line-1','name':'Pasta <script>alert(1)</script>',
                       'binName':'GUEST 1','unitQty':2000,'note':'No salt','printed':True,
                       'modifications':{'elements':[{'id':'mod-1','name':'No cheese'}]}}]
        self.paths = []
        self.deleted = set()
        self.catalog = list(self.orders)  # what a single-order GET can still find

    def get(self, path, params=None):
        self.paths.append(path)
        data = {'id':'merchant'}
        if '/orders/' in path and path.rsplit('/', 1)[1] in self.deleted:
            return SimpleNamespace(ok=False, status_code=404, error='not found', data=None)
        if '/orders/' in path and not path.endswith('/line_items'):
            order = next((o for o in self.catalog if o['id'] == path.rsplit('/', 1)[1]), None)
            if order is None:
                return SimpleNamespace(ok=False, status_code=404, error='not found', data=None)
            data = {**order, 'lineItems': {'elements': [{'printed':True, **line} for line in self.lines]}}
            return SimpleNamespace(ok=True, status_code=200, error=None, data=data)
        if path.endswith('/orders'):
            # Real Clover moves modifiedTime whenever a dish changes; each read here is "changed"
            # unless a test freezes it to check the skip.
            if not self.frozen:
                for order in self.orders:
                    order['modifiedTime'] = order.get('modifiedTime', 0) + 1
            data = {'elements':self.orders}
        elif path.endswith('/line_items'):
            if self.fail_lines:
                return SimpleNamespace(ok=False, status_code=503, error='unavailable', data=None)
            # Dishes are sent to the kitchen unless a test says otherwise.
            data = {'elements':[{'printed':True, **line} for line in self.lines]}
        return SimpleNamespace(ok=True, status_code=200, error=None, data=data)


class BoardTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread':False})
        m.Base.metadata.create_all(self.engine)
        self.factory = sessionmaker(self.engine, expire_on_commit=False)
        with self.factory() as db:
            db.add(m.SourceSystem(id=1,code='CLOVER',name='Clover'))
            db.add(m.Merchant(id=1,name='Restaurant'))
            db.flush()
            db.add(m.Location(id=1,merchant_id=1,source_system_id=1,source_location_id='merchant',
                              name='Restaurant',timezone='America/New_York'))
            db.add(m.Location(id=2,merchant_id=1,source_system_id=1,source_location_id='other',
                              name='Other',timezone='America/New_York'))
            db.flush()
            db.add(Board(location_id=1,since=now()-timedelta(hours=5),visible_count=6))
            db.add(Board(location_id=2,since=now()-timedelta(hours=5),visible_count=6))
            db.commit()
        self.app = create_app(self.factory,secret=SECRET,view_token=VIEW,release_token=RELEASE,local=True)
        self.client = self.app.test_client()
        self.api = {'Authorization':'Bearer '+RELEASE}
        self.clover = Clover()

    def tearDown(self):
        self.engine.dispose()

    def sync(self):
        with self.factory() as db:
            return run_cycle(db,1,self.clover)

    def _server(self, clover_id, *, link=True):
        """A person known to RF-One only through the Registry's Clover link (no old per-person ID)."""
        with self.factory() as db:
            person = m.Employee(display_name='Linked server')
            db.add(person); db.flush()
            if link:
                db.add(m.EmployeeCloverLink(employee_id=person.id, location_id=1, merchant_id='merchant',
                                            external_employee_id=clover_id, state='PRESENT'))
            db.commit()
            return person.id

    def _order_server(self):
        with self.factory() as db:
            return db.scalars(select(m.Order.employee_id).where(m.Order.source_order_id == 'order-1')).one()

    def test_server_found_through_the_registry_clover_link(self):
        # KITCHEN_BOARD_KEEPS_SERVER_001 (Pino, 14 Dec 2026: $352.56 of Mount Dora tips without a person).
        person = self._server('CLOVER-EMP-1')
        self.clover.orders[0]['employee'] = {'id': 'CLOVER-EMP-1', 'name': 'Linked server'}
        self.sync()
        self.assertEqual(self._order_server(), person)

    def test_board_never_erases_the_server_set_by_the_main_import(self):
        person = self._server('CLOVER-EMP-2', link=False)
        self.clover.orders[0]['employee'] = {'id': 'CLOVER-EMP-2', 'name': 'Linked server'}
        self.sync()
        with self.factory() as db:  # the main Clover import attributed the order meanwhile
            order = db.scalars(select(m.Order).where(m.Order.source_order_id == 'order-1')).one()
            order.employee_id = person; db.commit()
        self.sync()
        self.assertEqual(self._order_server(), person)

    def test_a_different_clover_server_is_not_kept_from_before(self):
        person = self._server('CLOVER-EMP-3', link=False)
        self.clover.orders[0]['employee'] = {'id': 'CLOVER-EMP-3', 'name': 'First server'}
        self.sync()
        with self.factory() as db:
            order = db.scalars(select(m.Order).where(m.Order.source_order_id == 'order-1')).one()
            order.employee_id = person; db.commit()
        self.clover.orders[0]['employee'] = {'id': 'CLOVER-EMP-4', 'name': 'Someone else'}
        self.sync()
        self.assertIsNone(self._order_server())

    def test_order_only_sync_and_guest_details(self):
        self.sync()
        data = self.client.get('/api/locations/1/orders',headers=self.api).json
        self.assertEqual(data['total'],1)
        line = data['orders'][0]['lines'][0]
        self.assertEqual((line['guest'],line['quantity'],line['modifiers']),('GUEST 1',2,['No cheese']))
        self.assertFalse(any('/payments' in p or '/shifts' in p or '/employees' in p for p in self.clover.paths))
        with self.factory() as db:
            self.assertEqual(len(list(db.scalars(select(m.SourceRecord)))),2)
            self.assertIsNone(db.scalars(select(m.IngestionRun).where(m.IngestionRun.lock_key.is_not(None))).first())

    def test_release_is_persistent_idempotent_and_freezes_archive(self):
        self.sync()
        path = '/api/locations/1/orders/order-1/release'
        self.assertFalse(self.client.post(path,headers=self.api,json={'released_by':'tablet'}).json['already_released'])
        self.assertTrue(self.client.post(path,headers=self.api,json={'released_by':'retry'}).json['already_released'])
        self.clover.lines[0]['name'] = 'Changed after release'
        self.sync()
        # The change after release reaches the kitchen as an addition ticket; the archive stays frozen.
        open_orders = self.client.get('/api/locations/1/orders',headers=self.api).json['orders']
        self.assertEqual([o['order_id'] for o in open_orders],['order-1-add1'])
        self.assertEqual(open_orders[0]['changes']['changed'],['line-1'])
        with self.factory() as db:
            ticket = db.get(Ticket,(1,'order-1'))
            self.assertEqual(ticket.released_by,'tablet')
            self.assertNotEqual(ticket.payload['lines'][0]['name'],'Changed after release')

    def test_failed_read_does_not_advance_or_erase(self):
        self.sync()
        with self.factory() as db:
            last = db.get(Board,1).last_sync
        self.clover.fail_lines = True
        self.assertFalse(self.sync())  # that order is retried; nothing else is blocked
        with self.factory() as db:
            self.assertEqual(db.get(Board,1).last_sync,last)
            self.assertIsNotNone(db.get(Board,1).sync_error)
            self.assertEqual(db.get(Ticket,(1,'order-1')).payload['lines'][0]['name'],self.clover.lines[0]['name'])
        self.clover.fail_lines = False
        self.assertTrue(self.sync())

    def test_removed_lines_disappear_from_live_snapshot(self):
        # 24 Nov: a dish already sent to the kitchen and then removed stays visible,
        # struck out under REMOVED FROM ORDER, until the kitchen clears the ticket.
        self.sync()
        self.clover.lines = []
        self.sync()
        orders = self.client.get('/api/locations/1/orders',headers=self.api).json['orders']
        self.assertEqual([o['lines'] for o in orders],[[]])
        self.assertEqual([r['id'] for r in orders[0]['changes']['removed']],['line-1'])
        self.client.post('/api/locations/1/orders/order-1/release',headers=self.api,json={'released_by':'pass'})
        self.assertEqual(self.client.get('/api/locations/1/orders',headers=self.api).json['orders'],[])

    def test_beverage_categories_and_exit(self):
        from kitchen_filter import kitchen_payload
        lines = [{'id':'a','name':'Chicken in wine sauce'}, {'id':'b','name':'Wine'},
                 {'id':'c','name':'Beer'}, {'id':'d','name':'Still Water'}]
        payload = kitchen_payload({'lines':lines},{'a':['Meat & Fish'],
            'b':['Wine Red - Bottle'],'c':['Beer'],'d':['Beverages']})
        self.assertEqual(payload['lines'],[{**lines[0],'service_timing':[],'allergy':False}])
        self.sync()
        with self.factory() as db:
            db.add(m.Item(id=1,location_id=1,name='Drink'))
            db.add(m.Category(id=1,location_id=1,name='Beverages'))
            db.flush()
            db.add(m.ItemCategory(item_id=1,category_id=1))
            db.scalars(select(m.OrderItem)).first().item_id=1
            db.commit()
        self.assertEqual(self.client.get('/api/locations/1/orders',headers=self.api).json['total'],0)
        with self.factory() as db:
            self.assertIsNotNone(db.scalars(select(m.OrderItem)).first())
        self.assertEqual(self.client.get('/exit',headers=self.api).status_code,200)
        self.assertIn('href="/exit"',self.client.get('/board/1',headers=self.api).get_data(as_text=True))

    def test_bbc_wines_go_to_the_bar(self):
        from kitchen_filter import is_beverage
        self.assertTrue(is_beverage(['BBC Wines']))
        self.assertTrue(is_beverage(['Wine Red - Bottle']))
        self.assertFalse(is_beverage(['Meat & Fish']))

    def test_various_category_is_not_for_the_kitchen(self):
        from kitchen_filter import kitchen_payload
        lines = [{'id':'a','name':'Lamb Herb'}, {'id':'b','name':'Cork Fee'}, {'id':'c','name':'Gift Certificate'}]
        payload = kitchen_payload({'lines':lines},{'a':['Meat & Fish'],'b':['Various'],'c':['Various']})
        self.assertEqual([line['name'] for line in payload['lines']],['Lamb Herb'])

    def test_clear_at_close_archives_open_tickets_only_before_the_boundary(self):
        from store import clear_open, pending
        self.sync()
        with self.factory() as db:
            old = db.scalars(select(Ticket)).first()
            self.assertIsNone(old.released_at)
            self.assertEqual(clear_open(db,1,old.created_at),0)  # nothing older than the oldest ticket
            self.assertEqual(clear_open(db,1,now()),1)
            self.assertEqual(pending(db,1),[])
            ticket = db.get(Ticket,(1,old.order_id))
            self.assertEqual(ticket.released_by,'cleared at close')
            self.assertIsNotNone(ticket.payload)  # kept in the archive, not deleted
            self.assertEqual(clear_open(db,1,now()),0)  # running it again changes nothing

    def test_nightly_clear_runs_once_per_day_after_the_hour(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from sync import nightly_clear_due
        et = ZoneInfo('America/New_York')
        early = datetime(2026,11,28,3,59,tzinfo=et)
        late = datetime(2026,11,28,4,5,tzinfo=et)
        self.assertIsNone(nightly_clear_due(early,4,None))
        self.assertEqual(nightly_clear_due(late,4,None),datetime(2026,11,28,4,0,tzinfo=et))
        self.assertIsNone(nightly_clear_due(late,4,late.date()))
        self.assertIsNone(nightly_clear_due(late,None,None))

    def test_wrong_merchant_does_not_import(self):
        self.clover.merchant_id = 'wrong'
        with self.assertRaises(ValueError): self.sync()
        with self.factory() as db:
            self.assertIsNone(db.get(Board,1).last_sync)

    def test_only_when_serve_modifiers_define_timing(self):
        self.sync()
        with self.factory() as db:
            group=m.ModifierGroup(id=1,location_id=1,name='When Serve')
            db.add(group); db.flush()
            db.add(m.Modifier(id=1,location_id=1,modifier_group_id=1,name='First'))
            db.flush()
            mod=db.scalars(select(m.OrderItemModifier)).first()
            mod.modifier_id=1; mod.name_raw='First'; db.commit()
        data=self.client.get('/api/locations/1/orders',headers=self.api).json
        self.assertEqual(data['orders'][0]['lines'][0]['service_timing'],['First'])
        with self.factory() as db:
            db.get(m.ModifierGroup,1).name='Temperature'; db.commit()
        data=self.client.get('/api/locations/1/orders',headers=self.api).json
        self.assertEqual(data['orders'][0]['lines'][0]['service_timing'],[])

    def test_views_cannot_release_and_wrong_location_is_404(self):
        self.sync()
        path = '/api/locations/1/orders/order-1/release'
        self.assertEqual(self.client.post(path,headers={'Authorization':'Bearer '+VIEW},json={'released_by':'x'}).status_code,401)
        self.assertEqual(self.client.post('/api/locations/2/orders/order-1/release',headers=self.api,json={'released_by':'x'}).status_code,404)
        self.assertEqual(self.client.post(path,headers=self.api,json=[]).status_code,400)
        self.assertEqual(self.client.get('/api/locations/1/orders').status_code,401)

    def test_oldest_first_no_loss_beyond_visible_count(self):
        first = self.clover.orders[0]
        self.clover.orders = [{**first,'id':f'order-{i:02}','createdTime':first['createdTime']+i*1000} for i in reversed(range(10))]
        # Each line must have a distinct source identity, just as Clover supplies.
        original_get = self.clover.get
        def get(path,params=None):
            result = original_get(path,params)
            if path.endswith('/line_items'):
                result.data = {'elements':[{**self.clover.lines[0], 'id':path.split('/')[-2]+'-line'}]}
            return result
        self.clover.get = get
        self.sync()
        data = self.client.get('/api/locations/1/orders',headers=self.api).json
        self.assertEqual(data['total'],10)
        self.assertEqual(data['visible_count'],6)
        self.assertEqual(data['orders'][0]['order_id'],'order-00')
        self.client.post('/api/locations/1/orders/order-00/release',headers=self.api,json={'released_by':'tablet'})
        self.assertEqual(self.client.get('/api/locations/1/orders',headers=self.api).json['orders'][0]['order_id'],'order-01')
        self.assertEqual(self.client.post('/api/locations/1/settings',headers=self.api,json={'visible_count':6}).json['visible_count'],6)
        self.assertEqual(self.client.post('/api/locations/1/settings',headers=self.api,json={'visible_count':True}).status_code,400)

    def test_html_auth_localization_archive_escape_and_help(self):
        self.sync()
        self.assertEqual(self.client.get('/board/1').status_code,302)
        self.client.post('/login',data={'token':VIEW})
        page = self.client.get('/board/1').get_data(as_text=True)
        self.assertIn('Come funziona questa pagina',page)
        self.assertIn('rf-help-dialog',page)
        self.client.post('/api/locations/1/orders/order-1/release',headers=self.api,json={'released_by':'tablet'})
        archive = self.client.get('/archive/1').get_data(as_text=True)
        self.assertIn('&lt;script&gt;',archive)
        self.assertNotIn('<script>alert(1)</script>',archive)
        shared = create_app(self.factory,secret=SECRET,view_token=VIEW,release_token=RELEASE)
        page = shared.test_client().get('/board/1',headers=self.api).get_data(as_text=True)
        self.assertIn('How this page works',page)
        self.assertIn("'sha256-", shared.test_client().get('/board/1',headers=self.api).headers['Content-Security-Policy'])

    def test_canonical_lock_skips_without_touching_cursors(self):
        from rfone_data_store.technical.connectors.clover import acquisition as a
        with self.factory() as db:
            lock = a._acquire_import_lock(db,location_id=1,source_system_id=1,period_start=now(),period_end=now(),mode='CORRECTION')
        self.assertFalse(self.sync())
        self.assertEqual(self.clover.paths,[])

    def settings_login(self):
        self.client.post('/login',data={'token':RELEASE})
        page=self.client.get('/settings/1')
        self.assertEqual(page.status_code,200)
        with self.client.session_transaction() as session:
            csrf=session['settings_csrf']
        return {'csrf_token':csrf,'revision':'0','font_family':'verdana','font_size':'18',
                'visible_count':'4','row_count':'2','layout':'cards'}

    def test_settings_save_persist_and_reach_display_feed(self):
        form=self.settings_login()
        response=self.client.post('/settings/1',data=form)
        self.assertEqual(response.status_code,302)
        self.assertIn('saved=1',response.location)
        # A separate application/session reads the persisted settings.
        other=create_app(self.factory,secret=SECRET,view_token=VIEW,release_token=RELEASE,local=True).test_client()
        saved=other.get('/api/locations/1/orders',headers=self.api).json['display_settings']
        self.assertEqual((saved['font_family'],saved['font_size'],saved['visible_count'],saved['row_count'],saved['layout']),
                         ('verdana',18,4,2,'cards'))
        self.assertEqual(saved['revision'],1)
        # Existing column-only integration updates retain the other preferences.
        response=other.post('/api/locations/1/settings',headers=self.api,json={'visible_count':5})
        self.assertEqual(response.json['row_count'],2)
        self.assertEqual(response.json['font_size'],18)

    def test_settings_read_is_non_mutating_and_requires_management(self):
        from display_settings import DisplaySettings
        self.client.post('/login',data={'token':VIEW})
        self.assertEqual(self.client.get('/settings/1').status_code,302)
        self.assertEqual(self.client.post('/settings/1',data={}).status_code,302)
        self.settings_login()
        with self.factory() as db:
            self.assertIsNone(db.get(DisplaySettings,1))
        # A manager browser session can configure but cannot release via API.
        self.assertEqual(self.client.post('/api/locations/1/orders/order-1/release',json={'released_by':'x'}).status_code,401)

    def test_settings_csrf_invalid_values_and_conflicting_drafts(self):
        form=self.settings_login()
        self.assertEqual(self.client.post('/settings/1',data={**form,'csrf_token':'wrong'}).status_code,403)
        self.assertEqual(self.client.post('/settings/1',data={**form,'row_count':'0'}).status_code,400)
        self.assertEqual(self.client.post('/settings/1',data=form).status_code,302)
        conflict=self.client.post('/settings/1',data={**form,'font_size':'30'})
        self.assertEqual(conflict.status_code,409)
        self.assertIn('value="30"',conflict.get_data(as_text=True))
        saved=self.client.get('/api/locations/1/orders',headers=self.api).json['display_settings']
        self.assertEqual(saved['font_size'],18)
        for values in ({'row_count':4},{'font_size':0},{'font_family':'injected-css'},{'layout':'scroll'}):
            self.assertEqual(self.client.post('/api/locations/1/settings',headers=self.api,json=values).status_code,400)

    def test_shared_settings_page_defaults_to_english(self):
        shared=create_app(self.factory,secret=SECRET,view_token=VIEW,release_token=RELEASE)
        page=shared.test_client().get('/settings/1',headers=self.api)
        self.assertEqual(page.status_code,200)
        text=page.get_data(as_text=True)
        self.assertIn('Save settings',text)
        self.assertIn('How this page works',text)
        self.assertNotIn('Salva impostazioni',text)

    def test_all_pages_can_use_english_in_local_mode(self):
        import re
        english=create_app(self.factory,secret=SECRET,view_token=VIEW,release_token=RELEASE,
                           local=True,language='en').test_client()
        for path,label in [('/','Open kitchen display'),('/board/1','Exit kitchen display'),
                           ('/archive/1','Released orders'),('/settings/1','Save settings')]:
            response=english.get(path,headers=self.api)
            self.assertEqual(response.status_code,200,path)
            text=re.sub(r'<(?:script|style)\b[^>]*>.*?</(?:script|style)>','',response.get_data(as_text=True),flags=re.S)
            self.assertIn('lang="en"',text,path)
            self.assertIn(label,text,path)
            for italian in ('Come funziona questa pagina','Impostazioni schermo','Ordini rilasciati','Apri schermo cucina'):
                self.assertNotIn(italian,text,path)

    # Shelbi's improvements (branch shelbi/kitchen-board-improvements).
    def orders_now(self):
        return self.client.get('/api/locations/1/orders',headers=self.api).json['orders']

    def release_now(self, order_id='order-1'):
        return self.client.post(f'/api/locations/1/orders/{order_id}/release',headers=self.api,json={'released_by':'pass'})

    def test_lines_added_after_release_become_an_addition_ticket(self):
        self.sync(); self.release_now()
        self.clover.lines.append({'id':'line-2','name':'Tiramisu','unitQty':1000,'modifications':{'elements':[]}})
        self.sync()
        orders=self.orders_now()
        self.assertEqual([o['order_id'] for o in orders],['order-1-add1'])
        self.assertEqual([l['name'] for l in orders[0]['lines']],['Tiramisu'])
        self.assertEqual((orders[0]['addition'],orders[0]['addition_to'],orders[0]['title']),(1,'order-1','#3 - OUTSIDE'))
        self.sync()  # a repeat read never duplicates the addition
        self.assertEqual(len(self.orders_now()),1)
        self.release_now('order-1-add1')
        self.clover.lines.append({'id':'line-3','name':'Espresso cake','unitQty':1000})
        self.sync()
        orders=self.orders_now()
        self.assertEqual([(o['order_id'],[l['name'] for l in o['lines']]) for o in orders],[('order-1-add2',['Espresso cake'])])
        with self.factory() as db:  # the released snapshot stays frozen
            self.assertEqual(len(db.get(Ticket,(1,'order-1')).payload['lines']),1)

    def test_changes_on_an_open_ticket_are_flagged(self):
        self.sync()
        self.assertNotIn('changes',self.orders_now()[0])
        self.clover.lines.append({'id':'line-2','name':'Gnocchi','unitQty':1000})
        self.clover.lines[0]['note']='No salt, extra sauce'
        self.sync()
        changes=self.orders_now()[0]['changes']
        self.assertEqual((changes['new'],changes['changed'],changes['removed']),(['line-2'],['line-1'],[]))
        # 25 Nov: the original stays on the ticket, so the kitchen sees what was first asked.
        self.assertEqual(changes['was']['line-1']['note'],'No salt')
        self.assertNotIn('line-2',changes['was'])
        self.clover.lines[0]['note']='Changed again'
        self.sync()
        self.assertEqual(self.orders_now()[0]['changes']['was']['line-1']['note'],'No salt')
        del self.clover.lines[1]
        self.sync()
        changes=self.orders_now()[0]['changes']
        self.assertEqual((changes['new'],[r['name'] for r in changes['removed']]),([],['Gnocchi']))
        self.assertEqual(changes['changed'],['line-1'])

    def test_undo_release_within_the_window(self):
        self.sync(); self.release_now()
        path='/api/locations/1/orders/order-1/undo-release'
        self.assertEqual(self.client.post(path,headers={'Authorization':'Bearer '+VIEW},json={'undone_by':'x'}).status_code,401)
        self.assertEqual(self.client.post(path,headers=self.api,json={}).status_code,400)
        result=self.client.post(path,headers=self.api,json={'undone_by':'pass'}).json
        self.assertEqual(result,{'order_id':'order-1','released':False,'already_open':False})
        self.assertEqual([o['order_id'] for o in self.orders_now()],['order-1'])
        self.assertTrue(self.client.post(path,headers=self.api,json={'undone_by':'pass'}).json['already_open'])
        self.clover.lines[0]['name']='Pasta changed'
        self.sync()  # back on the board, it follows Clover again and keeps its history
        with self.factory() as db:
            ticket=db.get(Ticket,(1,'order-1'))
            self.assertEqual(ticket.payload['lines'][0]['name'],'Pasta changed')
            self.assertEqual(ticket.payload['release_history'][0]['released_by'],'pass')
        self.release_now()
        with self.factory() as db:
            db.get(Ticket,(1,'order-1')).released_at=now()-timedelta(minutes=16); db.commit()
        self.assertEqual(self.client.post(path,headers=self.api,json={'undone_by':'pass'}).status_code,409)
        self.assertEqual(self.client.post('/api/locations/1/orders/nope/undo-release',headers=self.api,json={'undone_by':'p'}).status_code,404)

    def test_undo_refused_once_an_addition_exists(self):
        self.sync(); self.release_now()
        self.clover.lines.append({'id':'line-2','name':'Tiramisu','unitQty':1000})
        self.sync()
        r=self.client.post('/api/locations/1/orders/order-1/undo-release',headers=self.api,json={'undone_by':'p'})
        self.assertEqual(r.status_code,409)

    def test_server_name_and_allergy_flags(self):
        self.clover.orders[0]['employee']={'id':'e1','name':'Anthony'}
        self.clover.lines[0]['note']='Guest has a nut allergy'
        self.clover.lines.append({'id':'line-2','name':'Salad','unitQty':1000,'modifications':{'elements':[{'name':'Gluten free'}]}})
        self.clover.lines.append({'id':'line-3','name':'Bread','unitQty':1000,'note':'Warm, nutmeg butter'})
        self.sync()
        order=self.orders_now()[0]
        self.assertEqual(order['server'],'Anthony')
        self.assertEqual([l['allergy'] for l in order['lines']],[True,True,False])
        self.assertTrue(order['allergy'])


    # Partial release: the kitchen releases any dishes; the rest stays on the board.
    def three_dishes(self):
        self.clover.lines = [{'id': 'p1', 'name': 'Carbonara', 'unitQty': 1000},
                             {'id': 'p2', 'name': 'Lasagna', 'unitQty': 1000},
                             {'id': 'p3', 'name': 'Ribeye', 'unitQty': 1000}]
        self.sync()

    def part(self, ids, order_id='order-1'):
        return self.client.post(f'/api/locations/1/orders/{order_id}/release', headers=self.api,
                                json={'released_by': 'pass', 'line_ids': ids})

    def test_partial_release_keeps_the_rest_open(self):
        self.three_dishes()
        r = self.part(['p1', 'p2']).json
        self.assertEqual((r['partial'], r['part_id'], r['remaining_line_ids']), (True, 'order-1-part1', ['p3']))
        order = self.orders_now()[0]
        self.assertEqual(([l['name'] for l in order['lines']], order['released_line_ids']), (['Ribeye'], ['p1', 'p2']))
        self.sync()  # Clover still lists all three: released dishes never come back
        self.assertEqual([l['name'] for l in self.orders_now()[0]['lines']], ['Ribeye'])
        self.assertTrue(self.part(['p1', 'p2']).json['already_released'])  # a retried request
        with self.factory() as db:
            part = db.get(Ticket, (1, 'order-1-part1'))
            self.assertEqual(([l['name'] for l in part.payload['lines']], part.released_by), (['Carbonara', 'Lasagna'], 'pass'))
        archive = self.client.get('/archive/1', headers=self.api).get_data(as_text=True)
        self.assertIn('Rilascio parziale 1', archive)  # local test app is Italian

    def test_releasing_the_last_dishes_releases_the_order(self):
        self.three_dishes()
        self.part(['p1'])
        r = self.part(['p2', 'p3']).json
        self.assertEqual((r['partial'], r['already_released']), (False, False))
        self.assertEqual(self.orders_now(), [])
        self.clover.lines.append({'id': 'p4', 'name': 'Tiramisu', 'unitQty': 1000})
        self.sync()  # an addition still comes back, and only the new dish
        self.assertEqual([(o['order_id'], [l['name'] for l in o['lines']]) for o in self.orders_now()],
                         [('order-1-add1', ['Tiramisu'])])

    def test_partial_release_rejects_dishes_not_on_the_ticket(self):
        self.three_dishes()
        self.assertEqual(self.part(['nope']).status_code, 409)
        self.assertEqual(self.part([]).status_code, 400)
        self.assertEqual(self.part('p1').status_code, 400)
        self.assertEqual(len(self.orders_now()[0]['lines']), 3)

    def test_undo_a_partial_release(self):
        self.three_dishes()
        self.part(['p1'])
        r = self.client.post('/api/locations/1/orders/order-1-part1/undo-release', headers=self.api,
                             json={'undone_by': 'pass'}).json
        self.assertEqual(r['returned_to'], 'order-1')
        order = self.orders_now()[0]
        self.assertEqual((sorted(l['name'] for l in order['lines']), order['released_line_ids']),
                         (['Carbonara', 'Lasagna', 'Ribeye'], []))
        self.sync()
        self.assertEqual(len(self.orders_now()[0]['lines']), 3)
        with self.factory() as db:
            self.assertIsNone(db.get(Ticket, (1, 'order-1-part1')))
        self.assertEqual(self.part(['p1']).json['part_id'], 'order-1-part2')  # numbering never reuses a part

    def test_part_undo_refused_after_the_rest_was_released(self):
        self.three_dishes()
        self.part(['p1']); self.release_now()
        r = self.client.post('/api/locations/1/orders/order-1-part1/undo-release', headers=self.api, json={'undone_by': 'p'})
        self.assertEqual(r.status_code, 409)

    def test_partial_release_of_an_addition(self):
        self.sync(); self.release_now()
        self.clover.lines += [{'id': 'd1', 'name': 'Tiramisu', 'unitQty': 1000}, {'id': 'd2', 'name': 'Cannoli', 'unitQty': 1000}]
        self.sync()
        self.part(['d1'], 'order-1-add1')
        self.sync()
        self.assertEqual([(o['order_id'], [l['name'] for l in o['lines']]) for o in self.orders_now()],
                         [('order-1-add1', ['Cannoli'])])


    # --- 24 Nov 2026: sent-only dishes, changes after release, deleted orders ---
    def open_ids(self):
        return [o['order_id'] for o in self.client.get('/api/locations/1/orders',headers=self.api).json['orders']]

    def test_dish_not_sent_to_kitchen_is_not_shown(self):
        self.clover.lines.append({'id':'line-2','name':'Tiramisu','binName':'GUEST 1','unitQty':1000,'printed':False})
        self.sync()
        lines = self.client.get('/api/locations/1/orders',headers=self.api).json['orders'][0]['lines']
        self.assertEqual([l['id'] for l in lines],['line-1'])
        self.clover.lines[1]['printed'] = True
        self.sync()
        lines = self.client.get('/api/locations/1/orders',headers=self.api).json['orders'][0]['lines']
        self.assertEqual([l['id'] for l in lines],['line-1','line-2'])

    def test_order_with_nothing_sent_does_not_appear(self):
        self.clover.lines[0]['printed'] = False
        self.sync()
        self.assertEqual(self.open_ids(),[])
        self.clover.lines[0]['printed'] = True
        self.sync()
        self.assertEqual(self.open_ids(),['order-1'])

    def test_removed_after_release_tells_the_kitchen_once(self):
        self.sync()
        self.client.post('/api/locations/1/orders/order-1/release',headers=self.api,json={'released_by':'pass'})
        self.clover.lines = []
        self.sync()
        orders = self.client.get('/api/locations/1/orders',headers=self.api).json['orders']
        self.assertEqual([o['order_id'] for o in orders],['order-1-add1'])
        self.assertEqual([r['id'] for r in orders[0]['changes']['removed']],['line-1'])
        self.assertIn('service_timing',orders[0]['changes']['removed'][0])
        self.client.post('/api/locations/1/orders/order-1-add1/release',headers=self.api,json={'released_by':'pass'})
        self.sync()
        self.assertEqual(self.open_ids(),[])

    def test_change_after_release_keeps_what_went_out(self):
        self.sync()
        self.client.post('/api/locations/1/orders/order-1/release',headers=self.api,json={'released_by':'pass'})
        self.clover.lines[0]['unitQty'] = 3000
        self.sync()
        orders = self.client.get('/api/locations/1/orders',headers=self.api).json['orders']
        changes = orders[0]['changes']
        self.assertEqual(changes['changed'],['line-1'])
        self.assertNotEqual(changes['was']['line-1']['quantity'],orders[0]['lines'][0]['quantity'])

    def test_change_after_release_is_not_repeated(self):
        self.sync()
        self.client.post('/api/locations/1/orders/order-1/release',headers=self.api,json={'released_by':'pass'})
        self.clover.lines[0]['unitQty'] = 3000
        self.sync(); self.sync()
        self.assertEqual(self.open_ids(),['order-1-add1'])
        self.client.post('/api/locations/1/orders/order-1-add1/release',headers=self.api,json={'released_by':'pass'})
        self.sync()
        self.assertEqual(self.open_ids(),[])

    def test_order_deleted_in_clover_is_flagged_until_cleared(self):
        self.sync()
        self.clover.orders = []
        self.clover.deleted.add('order-1')
        self.sync()
        orders = self.client.get('/api/locations/1/orders',headers=self.api).json['orders']
        self.assertEqual([o['order_id'] for o in orders],['order-1'])
        self.assertTrue(orders[0]['deleted_in_clover'])
        self.client.post('/api/locations/1/orders/order-1/release',headers=self.api,json={'released_by':'pass'})
        self.assertEqual(self.open_ids(),[])

    def test_open_order_that_still_exists_is_not_flagged(self):
        self.sync()
        self.clover.orders = []
        self.sync()
        orders = self.client.get('/api/locations/1/orders',headers=self.api).json['orders']
        self.assertFalse(orders[0].get('deleted_in_clover'))


    # --- 26 Nov 2026: review before the restaurant uses it ---
    def add_beer_category(self):
        with self.factory() as db:
            db.add(m.Item(id=1, location_id=1, source_system_id=1, source_item_id='beer', name='Beer'))
            db.add(m.Category(id=1, location_id=1, name='Beer')); db.flush()
            db.add(m.ItemCategory(item_id=1, category_id=1)); db.commit()

    def test_edit_to_a_dish_that_already_went_out_reaches_the_kitchen(self):
        self.clover.lines.append({'id':'line-2','name':'Steak','unitQty':1000,'modifications':{'elements':[]}})
        self.sync()
        self.client.post('/api/locations/1/orders/order-1/release',headers=self.api,
                         json={'released_by':'pass','line_ids':['line-1']})
        self.clover.lines[0]['unitQty'] = 3000
        self.clover.lines[0]['note'] = 'EXTRA PORTION'
        self.sync()
        orders = {o['order_id']: o for o in self.orders_now()}
        self.assertEqual([l['name'] for l in orders['order-1']['lines']], ['Steak'])
        extra = orders['order-1-add1']
        self.assertEqual((extra['lines'][0]['quantity'], extra['lines'][0]['note']), (3, 'EXTRA PORTION'))
        self.assertEqual(extra['changes']['changed'], ['line-1'])
        self.assertEqual(extra['changes']['was']['line-1']['quantity'], 2)
        self.sync()  # reported once, not again on every read
        self.assertEqual(sorted(o['order_id'] for o in self.orders_now()), ['order-1', 'order-1-add1'])

    def test_changes_on_an_open_addition_are_flagged(self):
        self.sync(); self.release_now()
        self.clover.lines.append({'id':'line-2','name':'Tiramisu','unitQty':1000,'modifications':{'elements':[]}})
        self.sync()
        self.clover.lines[1]['unitQty'] = 2000
        self.sync()
        extra = self.orders_now()[0]
        self.assertEqual((extra['order_id'], extra['lines'][0]['quantity']), ('order-1-add1', 2))
        self.assertEqual(extra['changes']['changed'], ['line-2'])
        del self.clover.lines[1]
        self.sync()
        extra = self.orders_now()[0]  # still on the board, telling the kitchen to stop
        self.assertEqual(extra['order_id'], 'order-1-add1')
        self.assertEqual([r['name'] for r in extra['changes']['removed']], ['Tiramisu'])

    def test_addition_is_never_older_than_the_release_it_follows(self):
        self.sync(); self.release_now()
        self.clover.lines.append({'id':'line-2','name':'Tiramisu','unitQty':1000})
        with self.factory() as db:  # a sync cycle that started before the release
            order = db.scalars(select(m.Order)).first()
            from sync import ticket_payload
            save_ticket(db, location_id=1, order=order, synced_at=now()-timedelta(seconds=30),
                        payload=ticket_payload(self.clover.orders[0], [{'printed':True, **l} for l in self.clover.lines]))
            db.commit()
        r = self.client.post('/api/locations/1/orders/order-1/undo-release',headers=self.api,json={'undone_by':'p'})
        self.assertEqual(r.status_code, 409)

    def test_drinks_never_reach_the_ticket_and_drink_orders_do_not_pile_up(self):
        self.add_beer_category()
        self.clover.lines = [{'id':'beer-1','name':'Peroni','unitQty':1000,'item':{'id':'beer'}}]
        self.sync()
        self.assertEqual(self.orders_now(), [])
        with self.factory() as db:
            self.assertIsNone(db.get(Ticket,(1,'order-1')))  # nothing for the kitchen, nothing stored

    def test_food_after_drinks_is_not_flagged_as_a_change(self):
        self.add_beer_category()
        self.clover.lines = [{'id':'beer-1','name':'Peroni','unitQty':1000,'item':{'id':'beer'}},
                             {'id':'line-1','name':'Pasta','unitQty':1000,'printed':False}]
        self.sync()
        self.assertEqual(self.orders_now(), [])
        self.clover.lines[1]['printed'] = True  # the server sends the food
        self.sync()
        order = self.orders_now()[0]
        self.assertEqual([l['name'] for l in order['lines']], ['Pasta'])
        self.assertNotIn('changes', order)

    def test_dish_sent_without_clover_marking_the_order_modified(self):
        self.clover.lines.append({'id':'line-2','name':'Tiramisu','unitQty':1000,'printed':False})
        self.sync()
        self.assertEqual(len(self.orders_now()[0]['lines']), 1)
        self.clover.orders = []  # Clover does not list the order as modified...
        self.clover.lines[1]['printed'] = True  # ...although the dish was sent
        self.sync()  # the once-a-minute check reads it
        self.assertEqual(len(self.orders_now()[0]['lines']), 2)

    def test_paid_order_with_nothing_for_the_kitchen_is_dropped(self):
        self.clover.lines[0]['printed'] = False
        self.sync()
        with self.factory() as db:
            self.assertIsNotNone(db.get(Ticket,(1,'order-1')))  # waiting to be sent: watched
        self.assertEqual(self.orders_now(), [])
        self.clover.orders = []
        self.clover.catalog[0]['paymentState'] = 'PAID'
        self.sync()
        with self.factory() as db:
            self.assertIsNone(db.get(Ticket,(1,'order-1')))

    def test_one_unreadable_order_does_not_block_the_others(self):
        stamp = self.clover.orders[0]['createdTime']
        self.clover.orders.append({'id':'order-2','title':'#4','createdTime':None,'modifiedTime':stamp})
        self.assertFalse(self.sync())
        self.assertEqual([o['order_id'] for o in self.orders_now()], ['order-1'])
        with self.factory() as db:
            board = db.get(Board, 1)
            self.assertIn('could not be read', board.sync_error)
            self.assertIsNone(board.last_sync)  # the window is retried

    def test_unchanged_order_is_not_read_again(self):
        self.sync()
        self.clover.frozen = True
        self.clover.paths.clear()
        self.sync()
        self.assertFalse([p for p in self.clover.paths if p.endswith('/line_items')])

    def test_lock_left_by_a_crashed_kitchen_worker_is_cleared(self):
        from rfone_data_store.technical.connectors.clover import acquisition as a
        with self.factory() as db:
            run = a._acquire_import_lock(db, location_id=1, source_system_id=1, period_start=now(), period_end=now(),
                                         mode='CORRECTION')
            run.notes = 'KITCHEN_BOARD kitchen orders; RUNNING'
            run.started_at = now() - timedelta(minutes=10)
            db.commit()
        self.assertTrue(self.sync())

    def test_another_download_is_never_cleared_and_is_shown(self):
        from rfone_data_store.technical.connectors.clover import acquisition as a
        with self.factory() as db:
            run = a._acquire_import_lock(db, location_id=1, source_system_id=1, period_start=now(), period_end=now(),
                                         mode='BACKFILL')
            run.started_at = now() - timedelta(minutes=10)
            run.heartbeat_at = now()
            db.commit()
        self.assertFalse(self.sync())
        with self.factory() as db:
            self.assertIn('Another Clover download', db.get(Board, 1).sync_error)

    def test_each_restaurant_uses_its_own_clover_connection(self):
        from unittest.mock import patch
        from rfone_data_store.technical.connectors.clover import acquisition as a
        from sync import run_cycle as cycle
        with patch.object(a, 'get_location_client', return_value=self.clover) as chosen, self.factory() as db:
            self.assertTrue(cycle(db, 1))
        chosen.assert_called_once_with('merchant')

    def test_login_never_redirects_off_site(self):
        for target in ('//evil.example', '/\\evil.example', '/%5Cevil'):
            r = self.client.post('/login?next=' + target, data={'token': VIEW})
            self.assertTrue(r.headers['Location'].endswith('/') and 'evil' not in r.headers['Location'], target)
        r = self.client.post('/login?next=/board/1', data={'token': VIEW})
        self.assertTrue(r.headers['Location'].endswith('/board/1'))

    # --- 30 Nov 2026: short codes people can remember, signed in once ---
    def test_short_screen_and_pass_codes_are_accepted(self):
        app = create_app(self.factory, secret=SECRET, view_token='tv2026', release_token='pass26', local=True)
        client = app.test_client()
        self.assertEqual(client.post('/login', data={'token': 'tv2026'}).status_code, 302)
        self.assertEqual(client.get('/').status_code, 200)

    def test_codes_shorter_than_six_or_a_short_secret_are_refused(self):
        with self.assertRaises(ValueError):
            create_app(self.factory, secret=SECRET, view_token='tv1', release_token=RELEASE)
        with self.assertRaises(ValueError):
            create_app(self.factory, secret='short-secret', view_token=VIEW, release_token=RELEASE)

    def test_sign_in_survives_a_browser_restart(self):
        r = self.app.test_client().post('/login', data={'token': VIEW})
        cookie = r.headers['Set-Cookie']
        self.assertIn('Expires=', cookie)  # a lasting cookie, not one that ends with the browser

    def test_five_wrong_codes_lock_the_device_out_for_fifteen_minutes(self):
        from unittest.mock import patch
        import app as board_app
        client = self.app.test_client()
        for _ in range(5):
            self.assertEqual(client.post('/login', data={'token': 'wrong!'}).status_code, 401 if _ < 4 else 429)
        locked = client.post('/login', data={'token': VIEW})
        self.assertEqual(locked.status_code, 429)  # even the right code waits out the lock
        self.assertEqual(client.get('/api/locations/1/orders', headers={'Authorization': 'Bearer guess'}).status_code, 429)
        other = self.app.test_client()
        self.assertEqual(other.post('/login', data={'token': VIEW}, environ_base={'REMOTE_ADDR': '10.0.0.9'}).status_code, 302)
        later = board_app.now() + board_app.LOCKOUT + timedelta(seconds=1)
        with patch.object(board_app, 'now', return_value=later):
            self.assertEqual(client.post('/login', data={'token': VIEW}).status_code, 302)

    def test_wrong_bearer_codes_count_toward_the_lockout(self):
        for _ in range(5):
            self.client.get('/api/locations/1/orders', headers={'Authorization': 'Bearer guess'})
        self.assertEqual(self.client.post('/login', data={'token': VIEW}).status_code, 429)


    # --- 26 Nov 2026: the pass tablet ---
    def pass_login(self, token=RELEASE):
        client = self.app.test_client()
        client.post('/login', data={'token': token})
        return client

    def test_pass_page_needs_the_pass_code(self):
        self.sync()
        viewer = self.pass_login(VIEW)
        self.assertEqual(viewer.get('/pass/1').status_code, 302)  # the kitchen screen code is not enough
        manager = self.pass_login()
        page = manager.get('/pass/1')
        self.assertEqual(page.status_code, 200)
        self.assertIn('data-csrf=', page.get_data(as_text=True))
        self.assertIn('href="/pass/1"', manager.get('/').get_data(as_text=True))

    def test_pass_releases_with_its_csrf_code_only(self):
        self.sync()
        manager = self.pass_login()
        html = manager.get('/pass/1').get_data(as_text=True)
        csrf = html.split('data-csrf="', 1)[1].split('"', 1)[0]
        url = '/api/locations/1/orders/order-1/release'
        self.assertEqual(manager.post(url, json={'released_by': 'Pass'}).status_code, 401)  # no code: refused
        self.assertEqual(manager.post(url, json={'released_by': 'Pass'}, headers={'X-CSRF-Token': 'wrong'}).status_code, 401)
        viewer = self.pass_login(VIEW)
        viewer.get('/board/1')
        self.assertEqual(viewer.post(url, json={'released_by': 'x'}, headers={'X-CSRF-Token': csrf}).status_code, 401)
        r = manager.post(url, json={'released_by': 'Pass', 'line_ids': ['line-1']}, headers={'X-CSRF-Token': csrf})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.orders_now(), [])
        recent = manager.get('/api/locations/1/released').json['released']
        self.assertEqual([t['order_id'] for t in recent], ['order-1'])
        self.assertEqual(recent[0]['released_by'], 'Pass')
        undo = manager.post('/api/locations/1/orders/order-1/undo-release', json={'undone_by': 'Pass'},
                            headers={'X-CSRF-Token': csrf})
        self.assertEqual(undo.status_code, 200)
        self.assertEqual([o['order_id'] for o in self.orders_now()], ['order-1'])

    def test_recently_released_is_for_the_pass_only(self):
        self.sync(); self.release_now()
        self.assertEqual(self.pass_login(VIEW).get('/api/locations/1/released').status_code, 401)
        old = self.client.get('/api/locations/1/released', headers=self.api).json['released']
        self.assertEqual(len(old), 1)
        with self.factory() as db:
            db.get(Ticket, (1, 'order-1')).released_at = now() - timedelta(minutes=20); db.commit()
        self.assertEqual(self.client.get('/api/locations/1/released', headers=self.api).json['released'], [])


class ScreenColours(unittest.TestCase):
    """Shelbi, 30 Nov: red strikethrough means only something deleted in Clover."""
    static = Path(__file__).resolve().parents[1] / 'static'

    def test_deleted_order_stays_crossed_out_in_every_column(self):
        rail = (self.static / 'rail.js').read_text(encoding='utf-8')
        self.assertIn("card.className = original.className", rail)
        self.assertNotIn("card.className = 'ticket'; card.dataset.orderId", rail)

    def test_changed_dish_is_not_red_and_old_version_is_grey(self):
        css = (self.static / 'board.css').read_text(encoding='utf-8')
        board = (self.static / 'board.js').read_text(encoding='utf-8')
        self.assertNotIn('.rail-probe .line.changed{color:#b3261e}', css)
        self.assertIn('.rail .line.void.was', css)
        self.assertIn("el('div', null, 'line void was')", board)


class FakePhones:
    """Kitchen Call stand-in: which names have a phone, who is a manager, who tapped Coming."""
    connected = True

    def __init__(self, phones=('Marco', 'Sara'), managers=('Gio',)):
        self.phones, self.managers = list(phones), list(managers)
        self.calls, self.cancelled, self.answers = [], [], {}

    def call(self, location_id, ref, label, names=(), everyone=False, managers=False):
        self.calls.append({'ref': ref, 'label': label, 'names': list(names), 'everyone': everyone, 'managers': managers})
        if everyone:
            return {'reached': self.phones + self.managers, 'missing': []}
        if managers:
            return {'reached': list(self.managers), 'missing': []}
        return {'reached': [n for n in names if n in self.phones], 'missing': [n for n in names if n not in self.phones]}

    def status(self, refs):
        return {r: a for r, a in self.answers.items() if r in refs}

    def cancel(self, refs):
        self.cancelled.extend(refs)


class PickupTest(unittest.TestCase):
    """Shelbi, 30 Nov: Send out calls the server, Coming acknowledges, the pass taps Picked up; nothing stacks up."""
    LINK = 'k' * 40

    def setUp(self):
        BoardTest.setUp(self)
        self.phones = FakePhones()
        self.app = create_app(self.factory, secret=SECRET, view_token=VIEW, release_token=RELEASE, local=True,
                              call_link=self.phones, link_token=self.LINK)
        self.client = self.app.test_client()
        self.clover.orders[0]['employee'] = {'name': 'Marco'}
        self.clock = now()

    def tearDown(self):
        BoardTest.tearDown(self)

    def at(self, minutes):
        from unittest.mock import patch
        import pickup
        return patch.object(pickup, 'now', return_value=self.clock + timedelta(minutes=minutes))

    def send_out(self, **body):
        BoardTest.sync(self)
        with self.at(0):
            return self.client.post('/api/locations/1/orders/order-1/release', headers=self.api,
                                    json={'released_by': 'Pass', **body})

    def waiting(self, minutes):
        with self.at(minutes):
            return self.client.get('/api/locations/1/pickups', headers=self.api).json

    def test_send_out_calls_the_server_then_coming_then_picked_up(self):
        self.send_out()
        self.assertEqual(self.phones.calls[0]['names'], ['Marco'])
        self.assertEqual(self.phones.calls[0]['label'], '#3 - OUTSIDE')
        item = self.waiting(0.5)['pickups'][0]
        self.assertEqual((item['ticket_id'], item['server'], item['coming_by']), ('order-1', 'Marco', None))
        self.assertTrue(item['server_has_phone'])
        self.phones.answers[self.phones.calls[0]['ref']] = {'by': 'Marco', 'at': (self.clock + timedelta(minutes=1)).isoformat()}
        self.assertEqual(self.waiting(1)['pickups'][0]['coming_by'], 'Marco')
        # Coming in time: nobody else is called at 2 minutes.
        self.waiting(3)
        self.assertEqual([c['everyone'] for c in self.phones.calls], [False])
        with self.at(4):
            self.assertEqual(self.client.post('/api/locations/1/pickups/order-1/picked-up', headers=self.api).status_code, 200)
        self.assertEqual(self.waiting(4)['pickups'], [])
        with self.factory() as db:
            done = db.get(Ticket, (1, 'order-1')).payload['pickup']
        self.assertEqual((done['closed'], done['closed_by'], done['coming_by']), ('picked up', 'Pass', 'Marco'))
        self.assertIn(self.phones.calls[0]['ref'], self.phones.cancelled)

    def test_order_without_a_table_shows_bar_and_who_rang_it(self):
        """Shelbi, 11 Dec: bar orders have no table in Clover; show BAR \u00b7 Lonnie, not the order number."""
        self.clover.orders[0]['title'] = None
        self.clover.orders[0]['employee'] = {'name': 'Marco Rossi'}
        BoardTest.sync(self)
        self.assertEqual(self.client.get('/api/locations/1/orders', headers=self.api).json['orders'][0]['title'], 'BAR \u00b7 Marco')
        self.assertEqual(self.send_out().status_code, 200)
        self.assertEqual(self.phones.calls[0]['label'], 'BAR \u00b7 Marco')

    def test_table_names_are_unchanged(self):
        BoardTest.sync(self)
        self.assertEqual(self.client.get('/api/locations/1/orders', headers=self.api).json['orders'][0]['title'], '#3 - OUTSIDE')

    def test_server_without_phone_calls_everyone_at_once(self):
        self.phones.phones = ['Sara']
        self.send_out()
        self.assertEqual([(c['names'], c['everyone']) for c in self.phones.calls], [(['Marco'], False), ([], True)])
        item = self.waiting(0)['pickups'][0]
        self.assertFalse(item['server_has_phone'])
        self.assertTrue(item['called_all'])

    def test_nothing_stacks_up(self):
        self.send_out()
        self.waiting(1.9)
        self.assertEqual(len(self.phones.calls), 1)
        self.assertTrue(self.waiting(2)['pickups'][0]['called_all'])
        self.assertFalse(self.waiting(4.9)['pickups'][0]['called_manager'])
        late = self.waiting(5)['pickups'][0]
        self.assertTrue(late['called_manager'])
        self.assertEqual(sum(1 for c in self.phones.calls if c['managers']), 1)
        self.waiting(6)  # timers never repeat a call
        self.assertEqual(len(self.phones.calls), 3)
        self.assertEqual(self.waiting(15)['pickups'], [])
        with self.factory() as db:
            closed = db.get(Ticket, (1, 'order-1')).payload['pickup']
        self.assertEqual((closed['closed'], closed['closed_by']), ('not confirmed', 'timer'))
        self.assertEqual(sorted(set(self.phones.cancelled)), sorted(c['ref'] for c in self.phones.calls))

    def test_first_coming_takes_it_and_stops_the_other_phones(self):
        self.send_out()
        self.waiting(2)  # everyone is called
        everyone = self.phones.calls[1]['ref']
        self.phones.answers[everyone] = {'by': 'Sara', 'at': (self.clock + timedelta(minutes=2.5)).isoformat()}
        self.assertEqual(self.waiting(2.5)['pickups'][0]['coming_by'], 'Sara')
        self.assertIn(self.phones.calls[0]['ref'], self.phones.cancelled)

    def test_part_sent_out_is_its_own_pickup_and_undo_stops_the_call(self):
        self.clover.lines.append({'id': 'line-2', 'name': 'Salad', 'printed': True})
        self.send_out(line_ids=['line-1'])
        item = self.waiting(0)['pickups'][0]
        self.assertEqual((item['ticket_id'], item['part'], item['dishes']), ('order-1-part1', 1, 1))
        with self.at(1):
            undo = self.client.post('/api/locations/1/orders/order-1-part1/undo-release', headers=self.api,
                                    json={'undone_by': 'Pass'})
        self.assertEqual(undo.status_code, 200)
        self.assertIn(self.phones.calls[0]['ref'], self.phones.cancelled)
        self.assertEqual(self.waiting(1)['pickups'], [])

    def test_retried_release_does_not_call_twice(self):
        self.send_out()
        with self.at(0):
            self.client.post('/api/locations/1/orders/order-1/release', headers=self.api, json={'released_by': 'Pass'})
        self.assertEqual(len(self.phones.calls), 1)

    def test_staff_list_needs_the_link_key(self):
        BoardTest.sync(self)
        self.assertEqual(self.client.get('/api/locations/1/staff').status_code, 401)
        self.assertEqual(self.client.get('/api/locations/1/staff', headers={'X-Board-Token': 'x' * 40}).status_code, 401)
        self.assertEqual(self.client.get('/api/locations/1/staff', headers=self.api).status_code, 401)
        ok = self.client.get('/api/locations/1/staff', headers={'X-Board-Token': self.LINK})
        self.assertEqual(ok.json['names'], ['Marco'])

    def test_without_phones_the_pass_still_sees_and_closes_pickups(self):
        self.app = create_app(self.factory, secret=SECRET, view_token=VIEW, release_token=RELEASE, local=True)
        self.client = self.app.test_client()
        self.send_out()
        data = self.waiting(0)
        self.assertFalse(data['phones'])
        self.assertEqual(data['pickups'][0]['ticket_id'], 'order-1')
        with self.at(1):
            self.client.post('/api/locations/1/pickups/order-1/picked-up', headers=self.api)
        self.assertEqual(self.waiting(1)['pickups'], [])

    def test_kitchen_screen_presses_picked_up_with_its_own_code(self):
        # Shelbi, 11 Dec: the kitchen TV (screen code, mouse or remote) can close a pickup; recorded as Kitchen.
        self.send_out()
        tv = self.app.test_client()
        tv.post('/login', data={'token': VIEW})
        self.assertEqual(tv.get('/api/locations/1/pickups').status_code, 401)  # no page code yet
        html = tv.get('/board/1').get_data(as_text=True)
        self.assertIn('id="board-pickups"', html)
        csrf = html.split('data-csrf="', 1)[1].split('"', 1)[0]
        code = {'X-CSRF-Token': csrf}
        with self.at(1):
            listed = tv.get('/api/locations/1/pickups', headers=code)
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(listed.json['pickups'][0]['ticket_id'], 'order-1')
        url = '/api/locations/1/pickups/order-1/picked-up'
        self.assertEqual(tv.post(url).status_code, 401)  # no code: refused
        self.assertEqual(tv.post(url, headers={'X-CSRF-Token': 'wrong'}).status_code, 401)
        self.assertEqual(self.client.post(url, headers={'Authorization': 'Bearer ' + VIEW}).status_code, 401)
        # The screen code still cannot open the pass or change settings.
        self.assertEqual(tv.get('/pass/1').status_code, 302)
        self.assertEqual(tv.post('/api/locations/1/settings', json={'layout': 'stack'}, headers=code).status_code, 401)
        with self.at(2):
            done = tv.post(url, headers=code)
        self.assertEqual(done.status_code, 200)
        self.assertEqual(done.json['pickup']['closed'], 'picked up')
        self.assertEqual(done.json['pickup']['closed_by'], 'Kitchen')
        self.assertEqual(self.waiting(2)['pickups'], [])
        self.assertTrue(self.phones.cancelled)  # the phones stop ringing

    def test_kitchen_screen_sends_out_and_undoes_as_kitchen(self):
        # Shelbi, 11 Dec: nobody uses the pass; the kitchen sends out from the TV with the mouse.
        BoardTest.sync(self)
        tv = self.app.test_client()
        tv.post('/login', data={'token': VIEW})
        csrf = tv.get('/board/1').get_data(as_text=True).split('data-csrf="', 1)[1].split('"', 1)[0]
        url = '/api/locations/1/orders/order-1/release'
        self.assertEqual(tv.post(url, json={'released_by': 'Pass'}).status_code, 401)  # no page code
        self.assertEqual(tv.post(url, json={'released_by': 'Pass'}, headers={'X-CSRF-Token': 'wrong'}).status_code, 401)
        self.assertEqual(self.client.post(url, json={'released_by': 'x'}, headers={'Authorization': 'Bearer ' + VIEW}).status_code, 401)
        with self.at(0):
            sent = tv.post(url, json={'released_by': 'Pass'}, headers={'X-CSRF-Token': csrf})
        self.assertEqual(sent.status_code, 200)
        self.assertEqual(BoardTest.orders_now(self), [])
        with self.factory() as db:
            from store import Ticket
            self.assertEqual(db.get(Ticket, (1, 'order-1')).released_by, 'Kitchen')  # never what the body says
        self.assertEqual(self.phones.calls[0]['names'], ['Marco'])  # the server is called, as from the pass
        with self.at(0.5):
            waiting = tv.get('/api/locations/1/pickups', headers={'X-CSRF-Token': csrf}).json['pickups']
        self.assertEqual([p['ticket_id'] for p in waiting], ['order-1'])
        with self.at(1):
            undone = tv.post('/api/locations/1/orders/order-1/undo-release', json={'undone_by': 'x'}, headers={'X-CSRF-Token': csrf})
        self.assertEqual(undone.status_code, 200)
        self.assertEqual([o['order_id'] for o in BoardTest.orders_now(self)], ['order-1'])
        self.assertEqual(self.waiting(1)['pickups'], [])

    def test_pass_picked_up_is_still_recorded_as_pass(self):
        self.send_out()
        manager = self.app.test_client()
        manager.post('/login', data={'token': RELEASE})
        manager.get('/board/1')  # a manager who also opened the TV view
        html = manager.get('/pass/1').get_data(as_text=True)
        csrf = html.split('data-csrf="', 1)[1].split('"', 1)[0]
        with self.at(1):
            done = manager.post('/api/locations/1/pickups/order-1/picked-up', headers={'X-CSRF-Token': csrf})
        self.assertEqual(done.json['pickup']['closed_by'], 'Pass')

    def test_stacked_list_is_a_saved_layout_and_the_screen_loads_it(self):
        # Shelbi, 11 Dec: one order per row, as tall as it needs, READY orders on top with Picked up.
        from display_settings import validated, LAYOUTS
        self.assertIn('stack', LAYOUTS)
        self.assertEqual(validated({'layout': 'stack'}), {'layout': 'stack'})
        tv = self.app.test_client()
        tv.post('/login', data={'token': VIEW})
        html = tv.get('/board/1').get_data(as_text=True)
        self.assertIn('id="stack"', html)
        self.assertIn('/static/stack.js', html)
        manager = self.app.test_client()
        manager.post('/login', data={'token': RELEASE})
        self.assertIn('value="stack"', manager.get('/settings/1').get_data(as_text=True))
        from pathlib import Path
        js = (Path(__file__).resolve().parent.parent / 'static' / 'stack.js').read_text(encoding='utf-8')
        for words in ('ALLERGY: check before cooking', 'ORDER CHANGE', 'ADDITION', 'Picked up', 'more orders below', '--table-color'):
            self.assertIn(words, js)

    def test_kitchen_screen_script_has_the_remote_and_skips_the_settings_preview(self):
        from pathlib import Path
        js = (Path(__file__).resolve().parent.parent / 'static' / 'board.js').read_text(encoding='utf-8')
        self.assertIn("'ArrowRight'", js)
        self.assertIn('pickedUp(item, button)', js)
        self.assertIn('window.parent === window', js)
        self.assertNotIn('CSS.escape', js)  # older TV browsers lack it

    def test_link_key_must_be_long_and_its_own(self):
        with self.assertRaises(ValueError):
            create_app(self.factory, secret=SECRET, view_token=VIEW, release_token=RELEASE, local=True, link_token='short')
        with self.assertRaises(ValueError):
            create_app(self.factory, secret=SECRET, view_token=VIEW, release_token=RELEASE, local=True, link_token=RELEASE)

    def test_screens_say_first_name_and_initial_but_the_call_uses_the_full_name(self):
        self.clover.orders[0]['employee'] = {'name': 'Anna Friend'}
        BoardTest.sync(self)
        self.assertEqual(self.client.get('/api/locations/1/orders', headers=self.api).json['orders'][0]['server'], 'Anna F.')
        with self.at(0):
            self.client.post('/api/locations/1/orders/order-1/release', headers=self.api, json={'released_by': 'Kitchen'})
        self.assertEqual(self.phones.calls[0]['names'], ['Anna Friend'])
        self.assertEqual(self.client.get('/api/locations/1/pickups', headers=self.api).json['pickups'][0]['server'], 'Anna F.')

    def test_the_tablet_reference_is_not_shown_but_a_real_note_is(self):
        tablet = 'RF1-POS-459E9393FC \u00b7 Alyssa L. \u00b7 Table In 01'
        for note, shown in ((tablet, None), (tablet + '\nBirthday', 'Birthday'), ('Window table', 'Window table'), (None, None)):
            self.clover.orders[0]['note'] = note
            BoardTest.sync(self)
            self.assertEqual(self.client.get('/api/locations/1/orders', headers=self.api).json['orders'][0].get('note'), shown)



if __name__ == '__main__':
    unittest.main()

class BarBoardTest(PickupTest):
    """Shelbi, 11 Dec: the bar board shows the drinks of each order; the kitchen keeps the food."""

    def setUp(self):
        PickupTest.setUp(self)
        os.environ['KITCHEN_BOARD_BAR'] = '1'
        BoardTest.add_beer_category(self)
        self.clover.lines.append({'id': 'beer-1', 'name': 'Peroni', 'unitQty': 1000, 'item': {'id': 'beer'}})

    def tearDown(self):
        os.environ.pop('KITCHEN_BOARD_BAR', None)
        PickupTest.tearDown(self)

    def board(self, station=''):
        return self.client.get('/api/locations/1/orders' + station, headers=self.api).json['orders']

    def pickups_at(self, station=''):
        return self.client.get('/api/locations/1/pickups' + station, headers=self.api).json['pickups']

    def test_food_to_the_kitchen_drinks_to_the_bar(self):
        BoardTest.sync(self)
        kitchen, bar = self.board(), self.board('?station=bar')
        self.assertEqual([l['id'] for l in kitchen[0]['lines']], ['line-1'])
        self.assertEqual((bar[0]['order_id'], [l['id'] for l in bar[0]['lines']]), ('bar:order-1', ['beer-1']))
        self.assertEqual((bar[0]['title'], bar[0]['station'], bar[0]['bar_seat']), ('#3 - OUTSIDE', 'bar', False))

    def test_bar_is_off_unless_switched_on(self):
        os.environ.pop('KITCHEN_BOARD_BAR')
        BoardTest.sync(self)
        self.assertEqual(self.board('?station=bar'), [])
        self.assertEqual(len(self.board()), 1)

    def test_drinks_for_a_table_call_the_server_and_say_drinks(self):
        BoardTest.sync(self)
        with self.at(0):
            r = self.client.post('/api/locations/1/orders/bar:order-1/release', headers=self.api, json={'released_by': 'Bar'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.phones.calls[0]['label'], 'DRINKS \u00b7 #3 - OUTSIDE')
        self.assertEqual([p['ticket_id'] for p in self.pickups_at('?station=bar')], ['bar:order-1'])
        self.assertEqual(self.pickups_at(), [])  # the kitchen does not see the drinks pickup
        self.assertEqual(len(self.board()), 1)  # the food is still in the kitchen

    def test_guest_at_the_bar_done_calls_nobody_and_their_food_shows_on_the_bar(self):
        self.clover.orders[0]['title'] = None
        BoardTest.sync(self)
        bar = self.board('?station=bar')
        self.assertEqual((bar[0]['title'], bar[0]['bar_seat']), ('BAR \u00b7 Marco', True))
        with self.at(0):
            self.client.post('/api/locations/1/orders/bar:order-1/release', headers=self.api, json={'released_by': 'Bar'})
        self.assertEqual(self.phones.calls, [])
        self.assertEqual(self.pickups_at('?station=bar'), [])
        with self.at(0):
            self.client.post('/api/locations/1/orders/order-1/release', headers=self.api, json={'released_by': 'Kitchen'})
        food = self.pickups_at('?station=bar')
        self.assertEqual((food[0]['ticket_id'], food[0]['station']), ('order-1', 'kitchen'))
        self.assertEqual([p['ticket_id'] for p in self.pickups_at()], ['order-1'])

    def test_deleted_in_clover_flags_both_boards(self):
        BoardTest.sync(self)
        self.clover.orders = []
        self.clover.deleted.add('order-1')
        BoardTest.sync(self)
        self.assertTrue(self.board()[0].get('deleted_in_clover'))
        self.assertTrue(self.board('?station=bar')[0].get('deleted_in_clover'))

    def test_a_drink_added_after_done_becomes_a_bar_addition(self):
        BoardTest.sync(self)
        self.client.post('/api/locations/1/orders/bar:order-1/release', headers=self.api, json={'released_by': 'Bar'})
        self.clover.lines.append({'id': 'beer-2', 'name': 'Peroni', 'unitQty': 1000, 'item': {'id': 'beer'}})
        BoardTest.sync(self)
        bar = self.board('?station=bar')
        self.assertEqual((bar[0]['order_id'], [l['id'] for l in bar[0]['lines']]), ('bar:order-1-add1', ['beer-2']))
        self.assertEqual([o['order_id'] for o in self.board()], ['order-1'])

    def _tablet_round(self, line_ids, state='CREATED'):
        """The server tablet's own record of a second send (pos_orders), as the website stores it."""
        with self.factory() as db:
            db.execute(text('CREATE TABLE IF NOT EXISTS pos_orders (clover_order_id VARCHAR(64), payload JSON)'))
            db.execute(text('DELETE FROM pos_orders'))
            db.execute(text('INSERT INTO pos_orders (clover_order_id, payload) VALUES (:o, :p)'),
                       {'o': 'order-1', 'p': json.dumps({'lines': [], 'rounds': [{'n': 2, 'state': state, 'line_ids': line_ids}]})})
            db.commit()

    def test_second_send_from_the_tablet_shows_without_the_clover_printed_mark(self):
        # Mount Dora practice, 16 Dec 2026: a juice sent second stayed printed=False and the bar never saw it.
        self.clover.lines = self.clover.lines[:1]
        BoardTest.sync(self)
        self.client.post('/api/locations/1/orders/order-1/release', headers=self.api, json={'released_by': 'Kitchen'})
        self.clover.lines += [{'id': 'juice', 'name': 'Juices', 'printed': False, 'item': {'id': 'beer'}},
                              {'id': 'dessert', 'name': 'Tiramisu', 'printed': False},
                              {'id': 'rung', 'name': 'Salad', 'printed': False}]
        self._tablet_round(['juice', 'dessert'])
        for _ in range(3):
            BoardTest.sync(self)
        bar, kitchen = self.board('?station=bar'), self.board()
        self.assertEqual([(o['order_id'], [l['id'] for l in o['lines']]) for o in bar], [('bar:order-1', ['juice'])])
        # Only what the tablet sent: a dish rung on the station and not sent yet still waits.
        self.assertEqual([(o['order_id'], [l['id'] for l in o['lines']]) for o in kitchen], [('order-1-add1', ['dessert'])])
        for line in self.clover.lines:  # Clover marks them later: nothing doubles
            line['printed'] = line['id'] != 'rung'
        BoardTest.sync(self)
        self.assertEqual([len(o['lines']) for o in self.board('?station=bar') + self.board()], [1, 1])

    def test_second_send_read_before_the_tablet_confirms_it_is_picked_up_after(self):
        self.clover.frozen = True
        self.clover.lines = self.clover.lines[:1] + [{'id': 'juice', 'name': 'Juices', 'printed': False, 'item': {'id': 'beer'}}]
        for order in self.clover.orders:
            order['lineItems'] = {'elements': self.clover.lines}
        self._tablet_round(['juice'], state='SUBMITTING')
        BoardTest.sync(self)
        self.assertEqual(self.board('?station=bar'), [])
        self._tablet_round(['juice'])  # same Clover modifiedTime
        BoardTest.sync(self)
        self.assertEqual([l['id'] for l in self.board('?station=bar')[0]['lines']], ['juice'])

    def _tablet_rounds(self, rounds):
        with self.factory() as db:
            db.execute(text('CREATE TABLE IF NOT EXISTS pos_orders (clover_order_id VARCHAR(64), payload JSON)'))
            db.execute(text('DELETE FROM pos_orders'))
            db.execute(text('INSERT INTO pos_orders (clover_order_id, payload) VALUES (:o, :p)'),
                       {'o': 'order-1', 'p': json.dumps({'lines': [], 'rounds': rounds})})
            db.commit()

    def test_items_waiting_on_the_bill_stay_off_both_screens_until_sent(self):
        # Shelbi, 18 Dec 2026: a dessert set to wait goes on the Clover bill at the first send, marked
        # 'printed' so Clover keeps it off the ticket; the screens must not show it either.
        self.clover.lines = self.clover.lines[:1] + [
            {'id': 'dessert', 'name': 'Tiramisu', 'printed': True},
            {'id': 'limoncello', 'name': 'Limoncello', 'printed': True, 'item': {'id': 'beer'}}]
        waiting = {'n': 2, 'state': 'CREATED', 'held': True, 'fired': False, 'line_ids': ['dessert', 'limoncello']}
        self._tablet_rounds([waiting])
        BoardTest.sync(self)
        self.assertEqual([[l['id'] for l in o['lines']] for o in self.board()], [['line-1']])
        self.assertEqual(self.board('?station=bar'), [])
        self.client.post('/api/locations/1/orders/order-1/release', headers=self.api, json={'released_by': 'Kitchen'})
        BoardTest.sync(self)
        self.assertEqual(self.board(), [])
        # Send now: the tablet clears Clover's mark and the round counts as sent.
        for line in self.clover.lines[1:]:
            line['printed'] = False
        self._tablet_rounds([dict(waiting, fired=True)])
        self.clover.orders[0]['modifiedTime'] += 1000
        BoardTest.sync(self)
        self.assertEqual([(o['order_id'], [l['id'] for l in o['lines']]) for o in self.board()], [('order-1-add1', ['dessert'])])
        self.assertEqual([[l['id'] for l in o['lines']] for o in self.board('?station=bar')], [['limoncello']])

    def test_a_waiting_item_does_not_count_as_already_on_the_board(self):
        self.clover.lines = self.clover.lines[:1] + [{'id': 'dessert', 'name': 'Tiramisu', 'printed': True}]
        self._tablet_rounds([{'n': 2, 'state': 'CREATED', 'held': True, 'line_ids': ['dessert']}])
        BoardTest.sync(self)
        with self.factory() as db:
            self.assertEqual(sync.tablet_held(db, 'order-1'), {'dessert'})
            self.assertEqual(sync.tablet_sent(db, 'order-1'), set())
        self.assertEqual([[l['id'] for l in o['lines']] for o in self.board()], [['line-1']])  # the dessert is not shown

    def test_bar_page_opens(self):
        with self.client.session_transaction() as s:
            s['board_view'] = True
        html = self.client.get('/bar/1').get_data(as_text=True)
        self.assertIn('data-station="bar"', html)


class BarNowTest(PickupTest):
    """Shelbi and Pino, 17 Dec 2026 (Mount Dora): drinks rung in on Clover show on the bar at once,
    without Clover's 'printed' mark, and the bartender clears a table's drinks with one tap."""

    def setUp(self):
        BarBoardTest.setUp(self)
        with self.factory() as db:
            db.add(m.Item(id=2, location_id=1, source_system_id=1, source_item_id='coffee', name='Coffee'))
            db.add(m.Category(id=2, location_id=1, name='Coffee - Milk - Tea')); db.flush()
            db.add(m.ItemCategory(item_id=2, category_id=2)); db.commit()
        self.clover.lines = [dict(self.clover.lines[0], printed=False),
                             {'id': 'beer-1', 'name': 'Peroni', 'unitQty': 1000, 'item': {'id': 'beer'}, 'printed': False},
                             {'id': 'coffee-1', 'name': 'Lavazza-Americano', 'unitQty': 1000, 'item': {'id': 'coffee'}, 'printed': False},
                             {'id': 'guests', 'name': '# Guest', 'unitQty': 4000, 'item': {'id': 'beer'}, 'printed': False}]
        os.environ['KITCHEN_BOARD_BAR_NOW_SINCE'] = (now() - timedelta(hours=1)).isoformat()

    def tearDown(self):
        os.environ.pop('KITCHEN_BOARD_BAR_NOW_SINCE', None)
        os.environ.pop('KITCHEN_BOARD_BAR_NO_CALL', None)
        BarBoardTest.tearDown(self)

    board = BarBoardTest.board
    pickups_at = BarBoardTest.pickups_at

    def bar_lines(self):
        return [[l['id'] for l in o['lines']] for o in self.board('?station=bar')]

    def test_a_drink_shows_at_once_but_food_coffee_and_guest_count_wait(self):
        BoardTest.sync(self)
        self.assertEqual(self.bar_lines(), [['beer-1']])
        self.assertEqual(self.board(), [])  # the kitchen still waits for the send

    def test_off_without_the_switch_or_with_a_bad_time(self):
        for value in (None, 'not a time'):
            if value is None:
                os.environ.pop('KITCHEN_BOARD_BAR_NOW_SINCE')
            else:
                os.environ['KITCHEN_BOARD_BAR_NOW_SINCE'] = value
            BoardTest.sync(self)
            self.assertEqual(self.bar_lines(), [])

    def test_orders_from_before_the_switch_keep_waiting(self):
        os.environ['KITCHEN_BOARD_BAR_NOW_SINCE'] = (now() + timedelta(minutes=1)).isoformat()
        BoardTest.sync(self)
        self.assertEqual(self.bar_lines(), [])

    def test_a_guest_at_the_bar_keeps_waiting(self):
        self.clover.orders[0]['title'] = None
        BoardTest.sync(self)
        self.assertEqual(self.bar_lines(), [])

    def test_clover_marking_it_later_does_not_double_it(self):
        BoardTest.sync(self)
        for line in self.clover.lines:
            line['printed'] = True
        self.clover.orders[0]['modifiedTime'] += 1000
        BoardTest.sync(self)
        self.assertEqual(self.bar_lines(), [['beer-1', 'coffee-1', 'guests']])
        self.assertEqual(len(self.board()), 1)

    def test_picked_up_clears_table_drinks_and_calls_nobody(self):
        os.environ['KITCHEN_BOARD_BAR_NO_CALL'] = '1'
        BoardTest.sync(self)
        self.assertTrue(self.board('?station=bar')[0]['no_call'])
        with self.at(0):
            r = self.client.post('/api/locations/1/orders/bar:order-1/release', headers=self.api, json={'released_by': 'Bar'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.phones.calls, [])
        self.assertEqual(self.pickups_at('?station=bar'), [])
        self.assertEqual(self.board('?station=bar'), [])

    def test_a_waiting_drink_on_the_bill_does_not_show_at_once(self):
        self.clover.lines[1]['printed'] = True    # added to wait: Clover's mark is set
        BarBoardTest._tablet_rounds(self, [{'n': 2, 'state': 'CREATED', 'held': True, 'line_ids': ['beer-1']}])
        BoardTest.sync(self)
        self.assertEqual(self.bar_lines(), [])

    def test_other_locations_still_call(self):
        os.environ['KITCHEN_BOARD_BAR_NO_CALL'] = '2'
        BoardTest.sync(self)
        self.assertFalse(self.board('?station=bar')[0]['no_call'])
        with self.at(0):
            self.client.post('/api/locations/1/orders/bar:order-1/release', headers=self.api, json={'released_by': 'Bar'})
        self.assertEqual(self.phones.calls[0]['label'], 'DRINKS · #3 - OUTSIDE')


# BarNowTest borrows the pickup set-up only; the pickup tests themselves run once, in their own class.
for _name in [n for n in dir(PickupTest) if n.startswith('test_') and n not in BarNowTest.__dict__]:
    setattr(BarNowTest, _name, None)
