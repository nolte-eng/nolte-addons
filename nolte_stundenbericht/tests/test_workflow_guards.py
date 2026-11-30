from datetime import date
from types import SimpleNamespace
from unittest.mock import patch
from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, tagged
from ..controllers import api_v1


@tagged("post_install", "-at_install")
class TestWorkflowGuards(TransactionCase):
    def setUp(self):
        super().setUp()
        self.worker = self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'Workflow guard worker', 'login': 'workflow_guard_worker',
            'group_ids': [Command.set([self.env.ref('nolte_stundenbericht.group_stundenbericht_user').id])],
            'company_id': self.env.company.id, 'company_ids': [Command.set(self.env.company.ids)]})
        self.employee = self.env['hr.employee'].create({'name': 'Workflow guard employee', 'user_id': self.worker.id})
        self.env['nolte.bmf.rate'].create({'year': 2035, 'rate_key': 'GUARD_TEST', 'country_name': 'Guard test', 'full_day': 10, 'partial_day': 5, 'overnight': 0})
        self.partner = self.env['res.partner'].create({'name': 'Workflow guard customer'})

    def report(self, start='08:00', end='12:00', day='2035-05-07'):
        return self.env['nolte.service.report'].create({'name': 'WORKFLOW-GUARD', 'owner_user_id': self.worker.id,
            'state': 'customer_confirmed', 'partner_id': self.partner.id, 'service_date': day, 'country_rate_key': 'GUARD_TEST',
            'member_ids': [Command.create({'employee_id': self.employee.id, 'service_date': day,
                'segment_ids': [Command.create({'segment_type': 'work', 'start_time': start, 'end_time': end})]})]})

    def test_foreign_public_methods_check_access_before_elevation(self):
        report = self.report()
        report.owner_user_id = self.env.ref('base.user_admin')
        for name in ('action_sync_attendance', 'action_sync_spesenbericht', 'action_compute_billing_preview', 'action_sync_after_customer_confirmation'):
            with self.assertRaises(AccessError), self.cr.savepoint():
                getattr(report.with_user(self.worker), name)()
        self.assertFalse(report.member_ids.attendance_ids)
        self.assertFalse(report.member_ids.work_report_line_id)
        self.assertFalse(report.member_ids.billing_preview)

    def test_confirmed_data_require_correction_but_delivery_email_remains_editable(self):
        report = self.report()
        own = report.with_user(self.worker)
        for values in ({'work_description': 'changed'}, {'state': 'draft'}, {'country_rate_key': 'DE'}, {'customer_snapshot_hash': 'forged'}):
            with self.assertRaises(UserError), self.cr.savepoint():
                own.write(values)
        with self.assertRaises(UserError), self.cr.savepoint():
            own.member_ids.segment_ids.write({'end_time': '15:00'})
        with self.assertRaises(UserError), self.cr.savepoint():
            own.write({'material_ids': [Command.create({'name': 'new material'})]})
        own.write({'manual_contact_email': 'delivery@example.invalid', 'internal_note': 'Office note'})
        self.assertEqual(own.manual_contact_email, 'delivery@example.invalid')

    def test_owned_manual_expense_retry_needs_no_general_expense_access(self):
        report = self.report()
        with self.assertRaises(AccessError):
            self.env['nolte.expense.report'].with_user(self.worker).check_access('write')
        report.with_user(self.worker).action_sync_spesenbericht()
        self.assertEqual(report.spesen_sync_state, 'synchronized')
        self.assertTrue(report.member_ids.expense_report_line_id)

    def test_partial_day_billing_is_blocked_and_whole_day_has_one_allowance(self):
        reports = self.report('08:00', '11:00') | self.report('11:00', '14:00') | self.report('14:00', '17:00')
        reports.state = 'under_review'
        for partial in (reports[:1], reports[:2]):
            with self.assertRaises(UserError), self.cr.savepoint():
                partial.action_compute_billing_preview()
            with self.assertRaises(UserError), self.cr.savepoint():
                partial.action_approve_billing()
        previews = reports._combined_billing_previews()
        self.assertEqual(sum(item['work']['normal'] for item in previews.values()), 8)
        self.assertEqual(sum(item['work']['ot30'] for item in previews.values()), 1)
        self.assertEqual(sum(item['allowance_days'] for item in previews.values()), 1)
        action = reports[:1].action_open_billing_approval_wizard()
        wizard = self.env[action['res_model']].browse(action['res_id'])
        self.assertEqual(wizard.report_ids, reports)

    def test_internal_return_uses_selected_day_and_resynchronizes(self):
        report = self.report()
        report.member_ids.copy({'report_id': report.id, 'service_date': '2035-05-08'})
        report.action_sync_after_customer_confirmation()
        first, last = report.member_ids.sorted('service_date')
        fake = SimpleNamespace(env=self.env(user=self.worker))
        controller = api_v1.NolteStundenberichtApiV1()
        segment = {'segmentUuid': 'guard-internal-return', 'type': 'return_travel', 'start': '16:00', 'end': '17:00', 'kilometers': 30}
        with patch.object(api_v1, 'request', fake):
            with self.assertRaises(UserError), self.cr.savepoint():
                controller.internal_amendment(report.mobile_uuid, {'segments': [segment]})
            controller.internal_amendment(report.mobile_uuid, {'serviceDate': '2035-05-08', 'segments': [segment]}, report.server_revision)
            segment['end'] = '18:00'
            controller.internal_amendment(report.mobile_uuid, {'serviceDate': '2035-05-08', 'segments': [segment]}, report.server_revision)
        self.assertFalse(first.segment_ids.filtered('internal_only'))
        trips = last.segment_ids.filtered('internal_only')
        self.assertEqual(len(trips), 1)
        self.assertEqual(last.work_report_line_id.end_time, '18:00')
        self.assertEqual(first.work_report_line_id.end_time, '12:00')
        self.assertEqual(report.spesen_sync_state, 'synchronized')
        self.assertEqual(report.attendance_sync_state, 'synchronized')

    def test_direct_combined_approval_defaults_to_one_daily_allowance(self):
        for suffix in ('work', 'work_ot30', 'work_ot50', 'travel', 'travel_ot30', 'travel_ot50', 'km', 'overnight', 'allowance'):
            product = self.env['product.product'].create({'name': 'Direct daily billing ' + suffix, 'type': 'service'})
            self.env['ir.config_parameter'].set_param('nolte_overtime_billing.product_%s_id' % suffix, product.id)
        reports = self.report('08:00', '11:00') | self.report('11:00', '14:00') | self.report('14:00', '17:00')
        reports.state = 'under_review'
        reports.action_approve_billing()
        self.assertEqual(len(reports.sale_order_id), 3)
        self.assertEqual(sum(member.billing_approved['allowance_days'] for member in reports.member_ids), 1)
        self.assertEqual(sum(member.billing_approved['work_normal'] for member in reports.member_ids), 8)
        self.assertEqual(sum(member.billing_approved['work_ot30'] for member in reports.member_ids), 1)
