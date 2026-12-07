from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4
from odoo import Command, fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, tagged
from ..controllers import api_v1


@tagged('post_install', '-at_install')
class TestDraftBackup(TransactionCase):
    def setUp(self):
        super().setUp()
        self.worker=self.env['res.users'].with_context(no_reset_password=True).create({
            'name':'Draft backup worker','login':'draft_backup_worker',
            'group_ids':[Command.set([self.env.ref('nolte_stundenbericht.group_stundenbericht_user').id])],
            'company_id':self.env.company.id,'company_ids':[Command.set(self.env.company.ids)]})
        self.employee=self.env['hr.employee'].create({'name':self.worker.name,'user_id':self.worker.id,'company_id':self.env.company.id})
        self.api=api_v1.NolteStundenberichtApiV1()
        self.payload={'mobileUuid':str(uuid4()),'mobileRevision':1,'employeeId':self.employee.id,'employeeIds':[self.employee.id],
            'serviceDate':'2035-05-07','manualCustomerName':'Draft backup customer','workDescription':'Incomplete work text',
            'employeeSchedules':{str(self.employee.id):{'2035-05-07':[{'segmentUuid':str(uuid4()),'type':'work','start':'08:00','end':''}]}},
            'employeeDays':[],'materials':[],'checklist':[]}

    def call(self, method, *args, **kwargs):
        with patch.object(api_v1,'request',SimpleNamespace(env=self.env(user=self.worker))):
            return getattr(self.api,method)(*args,**kwargs)

    def test_incomplete_report_survives_reload_without_creating_times_or_expenses(self):
        saved=self.call('save_draft',self.payload)
        report=self.env['nolte.service.report'].browse(saved['id'])
        self.assertEqual(report.state,'draft')
        self.assertEqual(report.mobile_draft_payload['_savedServerRevision'],saved['serverRevision'])
        self.assertFalse(report.member_ids)
        self.assertFalse(report.work_report_id)
        self.assertFalse(report.sale_order_id)
        self.assertFalse(report.planning_draft)
        self.assertEqual(report.employee_assignment_ids.employee_id,self.employee)
        self.assertEqual(report.mobile_draft_payload['employeeSchedules'],self.payload['employeeSchedules'])
        loaded=self.call('load_report',report.id)
        self.assertEqual(loaded['draftPayload']['workDescription'],'Incomplete work text')
        self.assertEqual(loaded['mobileRevision'],1)
        self.assertEqual(loaded['serverRevision'],saved['serverRevision'])
        self.assertIn(report.id,[item['id'] for item in self.call('recent_reports')])
        # Removing the optional assignment must not make an owned draft disappear.
        report.employee_assignment_ids.unlink()
        self.assertIn(report.id,[item['id'] for item in self.call('recent_reports')])
        self.assertEqual(self.call('load_report',report.id)['id'],report.id)

    def test_retry_is_idempotent_and_stale_device_cannot_overwrite(self):
        first=self.call('save_draft',self.payload)
        self.assertEqual(self.call('save_draft',self.payload),first)
        new={**self.payload,'mobileRevision':2,'serverRevision':first['serverRevision'],'workDescription':'Day two'}
        second=self.call('save_draft',new)
        report=self.env['nolte.service.report'].browse(first['id'])
        self.assertEqual(report.mobile_draft_payload['workDescription'],'Day two')
        with self.assertRaises(UserError), self.cr.savepoint():
            self.call('save_draft',{**new,'mobileRevision':3,'workDescription':'Stale second device'})
        self.assertEqual(report.mobile_draft_payload['workDescription'],'Day two')
        self.assertGreater(second['serverRevision'],first['serverRevision'])
        self.assertEqual(self.env['nolte.service.report'].search_count([('mobile_uuid','=',self.payload['mobileUuid'])]),1)

    def test_foreign_confirmed_and_archived_reports_are_protected(self):
        saved=self.call('save_draft',self.payload)
        report=self.env['nolte.service.report'].browse(saved['id'])
        report.owner_user_id=self.env.ref('base.user_admin')
        with self.assertRaises(AccessError), self.cr.savepoint():
            self.call('save_draft',{**self.payload,'mobileRevision':2,'serverRevision':report.server_revision})
        report.owner_user_id=self.worker
        for state in ('customer_confirmed','billed'):
            report.state=state
            with self.assertRaises(UserError), self.cr.savepoint():
                self.call('save_draft',{**self.payload,'mobileRevision':2,'serverRevision':report.server_revision})
        report.state='draft'
        report.archived_manually=True
        with self.assertRaises(UserError), self.cr.savepoint():
            self.call('save_draft',{**self.payload,'mobileRevision':2,'serverRevision':report.server_revision})

    def test_signature_requires_transfer_and_full_upsert_clears_backup(self):
        saved=self.call('save_draft',self.payload)
        report=self.env['nolte.service.report'].browse(saved['id'])
        report.manual_contact_email='backup@example.invalid'
        with self.assertRaises(UserError), self.cr.savepoint():
            report.with_user(self.worker).action_request_online_signature()
        with self.assertRaises(UserError), self.cr.savepoint():
            report.with_user(self.worker)._finalize_customer_confirmation('Customer',False)
        with patch.object(api_v1,'request',SimpleNamespace(env=self.env(user=self.worker))):
            result=self.api.upsert_report({**self.payload,'mobileRevision':2,'serverRevision':report.server_revision,
                'employeeDays':[{'employeeId':self.employee.id,'date':'2035-05-07','segments':[{'segmentUuid':str(uuid4()),'type':'work','start':'08:00','end':'10:00'}]}]})
        self.assertEqual(result['id'],report.id)
        self.assertFalse(report.mobile_draft_payload)
        self.assertEqual(report.member_ids.segment_ids.end_time,'10:00')

    def test_resume_started_report_and_explicit_new_report_choice(self):
        project=self.env['project.project'].search([('name','=','Aussendienst')],limit=1)
        task=self.env['project.task'].with_context(nolte_skip_report_preparation=True).create({
            'name':'Resume after overnight','project_id':project.id,'user_ids':[Command.set(self.worker.ids)]})
        saved=self.call('save_draft',{**self.payload,'taskId':task.id})
        self.assertEqual(self.call('claim_task',task.id)['reportId'],saved['id'])
        self.assertFalse(self.call('claim_task',task.id,resume=False)['reportId'])
        self.assertIn(saved['id'],[item['id'] for item in self.call('recent_reports')])

    def test_all_open_drafts_remain_visible_beyond_recent_report_limit(self):
        for number in range(101):
            self.env['nolte.service.report'].create({'name':'Old draft %s'%number,'owner_user_id':self.worker.id,'service_date':'2035-05-07'})
        items=self.call('recent_reports')
        self.assertEqual(len([item for item in items if item['isOpen']]),101)

    def test_pending_photo_can_be_saved_with_an_incomplete_draft(self):
        saved=self.call('save_draft',self.payload)
        report=self.env['nolte.service.report'].browse(saved['id'])
        image='data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a0c0AAAAASUVORK5CYII='
        result=self.call('photo_upload',report.mobile_uuid,'Draft photo.png',image)
        self.assertEqual(len(result['photos']),1)
        self.assertEqual(len(report.photo_ids),1)
        self.assertTrue(report.mobile_draft_payload)
        self.assertFalse(report.member_ids)

    def test_untrusted_server_metadata_is_not_stored(self):
        saved=self.call('save_draft',{**self.payload,'state':'customer_confirmed','composeEmailUrl':'https://example.invalid','company_id':999})
        payload=self.env['nolte.service.report'].browse(saved['id']).mobile_draft_payload
        self.assertNotIn('state',payload)
        self.assertNotIn('composeEmailUrl',payload)
        with self.assertRaises(AccessError), self.cr.savepoint():
            self.call('save_draft',{**self.payload,'employeeId':self.employee.id+999})

    def test_pending_app_inputs_are_not_silently_overwritten_in_backend(self):
        saved=self.call('save_draft',self.payload)
        report=self.env['nolte.service.report'].browse(saved['id'])
        with self.assertRaises(UserError), self.cr.savepoint():
            report.with_user(self.worker).write({'work_description':'Backend overwrites app text'})
        with self.assertRaises(UserError), self.cr.savepoint():
            self.env['nolte.service.report.member'].with_user(self.worker).create({
                'report_id':report.id,'employee_id':self.employee.id,'service_date':'2035-05-07'})
        self.assertEqual(report.mobile_draft_payload['workDescription'],'Incomplete work text')
