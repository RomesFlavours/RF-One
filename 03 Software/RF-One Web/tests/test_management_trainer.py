import unittest
from datetime import datetime,timezone,timedelta
from sqlalchemy import create_engine,select
from sqlalchemy.orm import sessionmaker
from rfone_data_store import kitchen  # Register kitchen_recipes before the disposable schema is built.
from rfone_data_store import models as m,access_profiles as p,rfone_account_service as a
from rfone_data_store.web_access import ensure_management_identity,training_account_for_rf1
from rfone_data_store.training.workspace import TrainingStudentProfile
import training_integration as ti

class AutoTrainer(unittest.TestCase):
    def setUp(self):
        engine=create_engine('sqlite://')
        self.addCleanup(engine.dispose)
        m.Base.metadata.create_all(engine)
        self.db=sessionmaker(engine)()
        self.addCleanup(self.db.close)
        self.u=m.RFOneAccount(username='actor',display_name='Actor',password_hash='unused')
        self.db.add(self.u)
        self.db.flush()

    def grant(self,domain,role):
        a.set_domain_access(self.db,account_id=self.u.id,domain_code=domain,enabled=True,role_code=role)
        self.db.flush()

    def check(self,expected):
        db,u=self.db,self.u
        ensure_management_identity(db,u)
        for t in (training_account_for_rf1(db,u),ti.check_training_authorization(db,u).training_account):
            self.assertEqual(getattr(t,'role',None),expected)

    def test_registry_two_sites(self):
        db = self.db
        area = p.save_area(db, name='Operations')
        sites = {}
        for name, level in [('MD', 'viewer'), ('WP', 'admin')]:
            site = p.CompanyContext(name=name)
            employee = m.Employee(display_name=name)
            db.add_all([site, employee])
            db.flush()
            role = p.save_role(db, name=name, area_ids=[area.id])
            member = p.membership(db, f'account:{self.u.id}', site.id)
            p.membership(db, f'employee:{employee.id}', site.id)
            p.assign_role(db, membership_id=member.id, role_id=role.id, area_id=area.id)
            permission = p.RolePermission(role_id=role.id, domain_code='EMPLOYEES', role_code=level)
            db.add(permission)
            sites[name] = site, employee, permission
        db.flush()
        md, first, read = sites['MD']
        wp, second, write = sites['WP']
        self.assertEqual(p.employee_scope_ids(db,self.u), {first.id, second.id})
        self.assertEqual(p.employee_scope_ids(db,self.u,write=True), {second.id})
        self.assertEqual(p.registry_companies(db,self.u,write=True), {wp.id})
        self.assertNotEqual(p.module_permissions(db,self.u.id)['EMPLOYEES']['role_code'], 'admin')
        db.add(p.RolePermission(role_id=write.role_id, domain_code='COMPENSATION'))
        db.flush()
        self.assertNotIn('COMPENSATION', p.module_permissions(db,self.u.id))
        db.add(p.RolePermission(role_id=read.role_id, domain_code='COMPENSATION'))
        db.flush()
        self.assertIn('COMPENSATION', p.module_permissions(db,self.u.id))
        db.delete(write)
        db.flush()
        self.assertEqual(p.employee_scope_ids(db,self.u), {first.id})
        self.assertFalse(p.employee_scope_ids(db,self.u,write=True))
        read.role_code = 'admin'
        db.flush()
        self.assertEqual(p.registry_companies(db,self.u,write=True), {md.id})
        md.active = False
        db.flush()
        self.assertFalse(p.employee_scope_ids(db,self.u))

    def test_owner(self):
        self.u.is_owner=self.u.is_admin=True
        self.check('trainer')
        self.check('trainer')
        self.assertEqual(self.db.query(m.TrainingAccount).count(),1)
        self.u.is_owner=False
        self.check(None)

    def test_admin_and_viewer(self):
        self.u.is_admin=True
        self.grant('MANAGEMENT',None)
        self.check(None)
        self.grant('MANAGEMENT','admin')
        self.check('trainer')
        self.u.status='INACTIVE'
        self.check(None)

    def test_scoped_management(self):
        db=self.db
        c=p.CompanyContext(name='One')
        r=m.RestaurantRole(name='Manager')
        area=m.OperationalArea(name='Management')
        db.add_all([c,r,area])
        db.flush()
        db.add(m.OperationalAreaRole(operational_area_id=area.id,restaurant_role_id=r.id))
        mem=p.CompanyMembership(company_id=c.id,account_id=self.u.id)
        db.add(mem)
        db.flush()
        row=p.RoleProfileAssignment(membership_id=mem.id,role_id=r.id,area_id=area.id)
        db.add(row)
        db.flush()
        self.check('trainer')
        self.assertNotIn('TRAINING', p.effective_permissions(db,self.u.id,company_id=c.id+1))
        row.valid_to=datetime.now(timezone.utc)-timedelta(seconds=1)
        self.check(None)

    def test_preserve_student_and_archive(self):
        self.grant('TRAINING','student')
        link=ti.create_and_link_training_identity(self.db,rfone_account_id=self.u.id,role_code='student')
        self.check('student')
        self.u.is_admin=self.u.is_owner=True
        self.check('trainer')
        self.assertEqual(self.db.get(m.TrainingAccount,link.training_account_id).role,'student')
        self.u.is_owner=False
        self.check('student')
        self.u.is_owner=True
        self.db.add(TrainingStudentProfile(training_account_id=link.training_account_id,archived_at=datetime.now(timezone.utc)))
        self.db.flush()
        self.check(None)

    def test_no_takeover(self):
        self.u.is_owner=self.u.is_admin=True
        ti.training_service.create_account(self.db,username=self.u.username,display_name='Other',password='test',role='student')
        self.check(None)
        self.assertEqual(self.db.query(m.RFOneTrainingIdentityLink).count(),0)
