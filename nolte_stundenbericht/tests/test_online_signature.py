import base64
import hashlib
import io
import re
from datetime import timedelta
from unittest.mock import patch
from lxml import html

from PIL import Image, ImageDraw
from odoo import Command, fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestOnlineSignature(TransactionCase):
    def test_report_mail_returns_to_report_without_changing_other_composers(self):
        report = self.env['nolte.service.report'].create({'name': 'COMPOSER-RETURN', 'owner_user_id': self.technician.id})
        composer = self.env['mail.compose.message'].create({
            'model': report._name, 'res_ids': str(report.ids), 'composition_mode': 'comment',
            'subject': 'Return test', 'body': 'Test body',
        })
        # Exercise the real public send action, suppressing only dispatch.
        # No outgoing mail is created or sent by this regression test.
        with patch.object(type(composer), '_action_send_mail', return_value=(self.env['mail.mail'], self.env['mail.message'])) as dispatch:
            action = composer.action_send_mail()
            dispatch.assert_called_once_with(auto_commit=False)
        self.assertEqual(action['type'], 'ir.actions.act_url')
        self.assertEqual(action['target'], 'self')
        self.assertEqual(action['url'], '/odoo/action-%s/%s' % (self.env.ref('nolte_stundenbericht.action_nolte_service_report').id, report.id))
        composer.write({'model': 'res.partner', 'res_ids': str(self.env.company.partner_id.ids)})
        with patch.object(type(composer), '_action_send_mail', return_value=(self.env['mail.mail'], self.env['mail.message'])):
            self.assertEqual(composer.action_send_mail()['tag'], 'action_send_mail_callback')
        composer.write({'model': report._name, 'res_ids': str(report.ids)})
        with patch.object(type(composer), '_action_send_mail', side_effect=UserError('Dispatch failed')):
            with self.assertRaises(UserError):
                composer.action_send_mail()

    def test_pdf_special_characters_are_safe_and_preserved(self):
        model = self.env["nolte.service.report"]
        source = '100552 · Siemens 3RV20 → 3RV24 – 20 °C € <script>alert("x")</script> &'
        encoded = str(model.pdf_text(source))
        fragment = html.fragment_fromstring('<div>' + encoded + '</div>')
        self.assertFalse(fragment.xpath('.//script'))
        self.assertEqual(fragment.text_content(), source)
        self.assertEqual(str(model.pdf_text('Übernachtung')), 'Uebernachtung')
        renderer = self.env['ir.actions.report']
        paperformat = self.env.ref('nolte_stundenbericht.paperformat_customer_service_report')
        args = renderer._build_wkhtmltopdf_args(paperformat, False)
        self.assertEqual(args[args.index('--encoding') + 1], 'utf-8')
        other_format = paperformat.copy({'name': 'Unrelated report format'})
        self.assertNotIn('--encoding', renderer._build_wkhtmltopdf_args(other_format, False))

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.technician = cls.env["res.users"].with_context(no_reset_password=True).create({
            "name": "Test signature technician", "login": "test_nolte_signature",
            "group_ids": [Command.set([cls.env.ref("base.group_user").id, cls.env.ref("nolte_stundenbericht.group_stundenbericht_user").id])],
            "company_id": cls.env.company.id, "company_ids": [Command.set(cls.env.company.ids)],
        })
        cls.env["ir.config_parameter"].set_param("nolte_stundenbericht.signature_base_url", "https://example.invalid")

    def _prepare(self):
        report = self.env["nolte.service.report"].with_context(force_report_rendering=True).create({
            "name": "TEST-ONLINE-SIGNATURE", "owner_user_id": self.technician.id,
            "manual_customer_name": "Test customer", "manual_contact_email": "customer@example.invalid",
            "work_description": "Customer-visible work", "internal_note": "PRIVATE_INTERNAL_NOTE",
        })
        self.env["nolte.service.report.checklist"].create([
            {"report_id": report.id, "name": "PRIVATE_INTERNAL_CHECK", "visibility": "internal"},
            {"report_id": report.id, "name": "Visible customer check", "visibility": "customer", "checked": True},
        ])
        if not report.company_id.email:
            report.company_id.email = "service@example.invalid"
        action = report.with_user(self.technician).action_request_online_signature()
        token = re.search(r"/sign/([A-Za-z0-9_-]{43})", str(action["context"]["default_body"])).group(1)
        record = self.env["nolte.service.signature.request"].with_context(force_report_rendering=True).search([("report_id", "=", report.id)])
        return report, record, token

    def test_frozen_snapshot_and_revocation(self):
        report, record, token = self._prepare()
        self.assertEqual(record.token_hash, hashlib.sha256(token.encode()).hexdigest())
        self.assertNotIn("PRIVATE_INTERNAL", record.html_snapshot)
        self.assertIn("Visible customer check", record.html_snapshot)
        with self.assertRaises(UserError):
            report.write({"work_description": "Changed"})
        with self.assertRaises(UserError):
            self.env["nolte.service.report.checklist"].with_context(default_report_id=report.id).create({"name": "Bypass"})
        with self.assertRaises(AccessError):
            record.with_user(self.technician).read(["token_hash"])
        report.with_user(self.technician).action_revoke_online_signature()
        self.assertEqual(record.state, "revoked")
        self.assertEqual(report.state, "returned")
        self.assertFalse(report.customer_snapshot_payload)

    def test_sign_once_and_expiry(self):
        report, record, _token = self._prepare()
        image = Image.new("RGBA", (300, 100), "white")
        ImageDraw.Draw(image).line([(10, 50), (70, 10), (150, 80)], fill="black", width=3)
        output = io.BytesIO()
        image.save(output, format="PNG")
        signature = base64.b64encode(output.getvalue()).decode()
        record.expires_at = fields.Datetime.now() - timedelta(days=1)
        with self.assertRaises(UserError):
            record.with_user(self.env.ref("base.public_user")).sudo()._accept("Test customer", signature)
        record.expires_at = fields.Datetime.now() + timedelta(days=1)
        frozen = report.customer_snapshot_payload
        with patch.object(type(report), "action_sync_after_customer_confirmation", return_value=True):
            record.with_user(self.env.ref("base.public_user")).sudo()._accept("Test customer", signature)
        self.assertEqual(report.customer_snapshot_payload, frozen)
        self.assertEqual(report.state, "customer_confirmed")
        self.assertTrue(report.customer_pdf_attachment_id.raw.startswith(b"%PDF-"))
        domain = [("model", "=", report._name), ("res_id", "=", report.id), ("email_to", "=", "customer@example.invalid")]
        mails = self.env["mail.mail"].search(domain)
        self.assertEqual(len(mails), 1)
        with self.assertRaises(UserError):
            record._accept("Test customer", signature)
        self.assertEqual(self.env["mail.mail"].search_count(domain), 1)

    def test_settings_are_scoped_and_admin_only(self):
        settings_model = self.env["res.config.settings"]
        with self.assertRaises(AccessError):
            settings_model.with_user(self.technician).create({})
        admin = self.env.ref("base.user_admin")
        with self.assertRaises(UserError), self.cr.savepoint():
            settings_model.with_user(admin).create({"stundenbericht_signature_base_url": "http://example.invalid"})
        settings = settings_model.with_user(admin).create({})
        parameters = self.env["ir.config_parameter"]
        parameters.set_param("nolte_signature_test_unrelated", "unchanged")
        settings.stundenbericht_signature_base_url = "https://example.invalid"
        settings.set_values()
        self.assertEqual(parameters.get_param("nolte_stundenbericht.signature_base_url"), "https://example.invalid")
        self.assertEqual(parameters.get_param("nolte_signature_test_unrelated"), "unchanged")

    def test_employee_sender_and_service_copy_for_all_three_mail_paths(self):
        from email.utils import parseaddr
        self.env.company.email = 'service@sender.example.invalid'
        self.env['ir.config_parameter'].set_param('nolte_stundenbericht.employee_sender_domain', 'sender.example.invalid')
        self.technician.login = 'technician@sender.example.invalid'
        self.technician.email = 'user@sender.example.invalid'
        employee = self.env['hr.employee'].create({
            'name': 'Report Technician', 'user_id': self.technician.id,
            'company_id': self.env.company.id, 'work_email': 'technician@sender.example.invalid'})
        report = self.env['nolte.service.report'].create({
            'name': 'EMPLOYEE-SENDER', 'owner_user_id': self.technician.id,
            'manual_contact_email': 'customer@sender.example.invalid',
            'member_ids': [Command.create({'employee_id': employee.id, 'service_date': fields.Date.today()})]})
        identity = report.with_user(self.technician)._customer_mail_identity()
        sender = ('Report Technician | ' + self.env.company.name, 'technician@sender.example.invalid')
        self.assertEqual(parseaddr(identity['email_from']), sender)
        self.assertEqual(parseaddr(identity['reply_to']), ('Report Technician', 'technician@sender.example.invalid'))
        renderer = self.env['ir.actions.report']
        with patch.object(type(renderer), '_render_qweb_pdf', return_value=(b'%PDF-1.4 test', 'pdf')), \
             patch.object(type(renderer), '_render_qweb_html', return_value=(b'<html></html>', 'html')):
            action = report.with_user(self.technician).action_request_online_signature()
        context = action['context']
        self.assertEqual(context['default_subject'], 'Bitte um Bestätigung: Stundenbericht %s' % report.name)
        self.assertEqual(parseaddr(context['default_email_from']), sender)
        self.assertEqual(context['default_reply_to'], identity['reply_to'])
        composer = self.env['mail.compose.message'].with_user(self.technician).with_context(context).create({})
        values = composer._prepare_mail_values(report.ids)[report.id]
        self.assertEqual(parseaddr(values['email_from']), sender)
        self.assertEqual(parseaddr(values['reply_to'])[1], 'technician@sender.example.invalid')
        recipients = self.env['res.partner'].browse(context['default_partner_ids'][0][2])
        self.assertIn('service@sender.example.invalid', recipients.mapped('email'))
        self.assertIn('customer@sender.example.invalid', recipients.mapped('email'))
        report.with_user(self.technician).action_revoke_online_signature()
        report.customer_pdf_attachment_id = self.env['ir.attachment'].create({
            'name': 'Test PDF', 'raw': b'%PDF-1.4 test', 'res_model': report._name, 'res_id': report.id})
        action = report.with_user(self.technician).action_send_customer_pdf()
        self.assertEqual(action['context']['default_email_from'], identity['email_from'])
        self.assertEqual(action['context']['default_reply_to'], identity['reply_to'])
        # Queue only; TransactionCase rolls this back without any SMTP dispatch.
        report._queue_signed_customer_copy('customer@sender.example.invalid', 'service@sender.example.invalid')
        mail = self.env['mail.mail'].search([('model', '=', report._name), ('res_id', '=', report.id)], order='id desc', limit=1)
        self.assertEqual(mail.email_from, identity['email_from'])
        self.assertEqual(mail.reply_to, identity['reply_to'])
        self.assertEqual(mail.email_cc, 'service@sender.example.invalid')

    def test_missing_email_can_be_completed_and_dispatched_with_technician_rights(self):
        self.env.company.email = 'service@recipient.example.invalid'
        customer = self.env['res.partner'].create({'name': 'Customer without email'})
        report = self.env['nolte.service.report'].create({
            'owner_user_id': self.technician.id, 'partner_id': customer.id,
            'state': 'customer_confirmed', 'customer_snapshot_payload': '{"frozen": true}',
        })
        attachment = self.env['ir.attachment'].create({
            'name': 'Confirmed.pdf', 'raw': b'%PDF-1.4 frozen',
            'res_model': report._name, 'res_id': report.id})
        report.customer_pdf_attachment_id = attachment
        original = report.customer_snapshot_payload
        tech_report = report.with_user(self.technician)
        action = tech_report.action_send_customer_pdf()
        self.assertEqual(action['res_model'], 'nolte.service.report.email.wizard')
        wizard = self.env[action['res_model']].with_user(self.technician).with_context(action['context']).create({
            'customer_email': 'not-an-email'})
        with self.assertRaises(UserError):
            wizard.action_continue()
        wizard.customer_email = 'delivery@recipient.example.invalid'
        action = wizard.action_continue()
        self.assertEqual(action['res_model'], 'mail.compose.message')
        self.assertFalse(customer.email)
        self.assertEqual(report.customer_snapshot_payload, original)
        self.assertEqual(report.customer_pdf_attachment_id.raw, b'%PDF-1.4 frozen')
        composer = self.env['mail.compose.message'].with_user(self.technician).with_context(action['context']).create({})
        composer.write({'subject': 'Edited subject', 'body': '<p>Edited text</p>'})
        # Exercise the complete composer / message_post / notification flow.
        # Only delivery to SMTP is suppressed; no real e-mail leaves the test.
        with patch.object(type(self.env['mail.mail']), 'send', return_value=True):
            composer.action_send_mail()
        messages = self.env['mail.message'].search([('model', '=', report._name), ('res_id', '=', report.id), ('subject', '=', 'Edited subject')])
        self.assertEqual(len(messages), 1)
        self.assertIn('Edited text', messages.body)
        self.assertIn(attachment, messages.attachment_ids)
        self.assertEqual(set(messages.partner_ids.mapped('email')), {
            'delivery@recipient.example.invalid', 'service@recipient.example.invalid'})
        notifications = self.env['mail.notification'].search([('mail_message_id', '=', messages.id)])
        self.assertEqual(set(notifications.res_partner_id.mapped('email')), {
            'delivery@recipient.example.invalid', 'service@recipient.example.invalid'})
        self.assertTrue(all(n.notification_type == 'email' for n in notifications))
        other = self.env['nolte.service.report'].create({'owner_user_id': self.env.ref('base.user_admin').id})
        forbidden = self.env['nolte.service.report.email.wizard'].with_user(self.technician).create({
            'report_id': other.id, 'purpose': 'pdf', 'customer_email': 'outside@example.invalid'})
        with self.assertRaises(AccessError):
            forbidden.action_continue()
        self.assertFalse(other.manual_contact_email)
        self.assertFalse(self.env['mail.mail'].with_user(self.technician).has_access('create'))

    def test_missing_email_signature_is_not_frozen_until_address_is_provided(self):
        self.env.company.email = 'service@recipient.example.invalid'
        report = self.env['nolte.service.report'].create({'owner_user_id': self.technician.id})
        action = report.with_user(self.technician).action_request_online_signature()
        self.assertEqual(action['res_model'], 'nolte.service.report.email.wizard')
        self.assertEqual(report.state, 'draft')
        self.assertFalse(report.customer_snapshot_payload)
        wizard = self.env[action['res_model']].with_user(self.technician).with_context(action['context']).create({
            'customer_email': 'signature@recipient.example.invalid'})
        renderer = self.env['ir.actions.report']
        with patch.object(type(renderer), '_render_qweb_pdf', return_value=(b'%PDF-1.4 test', 'pdf')), \
             patch.object(type(renderer), '_render_qweb_html', return_value=(b'<html></html>', 'html')):
            action = wizard.action_continue()
        self.assertEqual(action['res_model'], 'mail.compose.message')
        composer = self.env['mail.compose.message'].with_user(self.technician).with_context(action['context']).create({})
        with patch.object(type(self.env['mail.mail']), 'send', return_value=True):
            composer.action_send_mail()
        signature = self.env['nolte.service.signature.request'].search([('report_id', '=', report.id)])
        self.assertTrue(signature.sent_at)
        self.assertEqual(signature.customer_email, 'signature@recipient.example.invalid')

    def test_employee_reply_fallback_never_changes_company_sender(self):
        from email.utils import parseaddr
        self.env.company.email = 'service@fallback.example.invalid'
        self.technician.email = 'user@fallback.example.invalid'
        report = self.env['nolte.service.report'].create({'owner_user_id': self.technician.id})
        identity = report.with_user(self.technician)._customer_mail_identity()
        self.assertEqual(parseaddr(identity['email_from'])[1], 'service@fallback.example.invalid')
        self.assertEqual(parseaddr(identity['reply_to'])[1], 'user@fallback.example.invalid')
        self.technician.email = False
        identity = report.with_user(self.technician)._customer_mail_identity()
        self.assertEqual(parseaddr(identity['reply_to'])[1], 'service@fallback.example.invalid')
        self.assertEqual(parseaddr(identity['email_from'])[1], 'service@fallback.example.invalid')

    def test_company_sender_fallback_for_missing_or_unverified_employee_email(self):
        from email.utils import parseaddr
        self.env.company.email = "service@sender.example.invalid"
        self.env["ir.config_parameter"].set_param("nolte_stundenbericht.employee_sender_domain", "sender.example.invalid")
        self.technician.write({"login": "technician@sender.example.invalid", "email": False})
        report = self.env["nolte.service.report"].create({"owner_user_id": self.technician.id})
        for email in (False, "someone-else@sender.example.invalid", "personal@other.example.invalid"):
            self.technician.email = email
            identity = report.with_user(self.technician)._customer_mail_identity()
            self.assertEqual(parseaddr(identity["email_from"])[1], "info@sender.example.invalid")

    def test_customer_confirmation_advances_task_without_technician_task_write_access(self):
        project = self.env["project.project"].create({"name": "Signature ACL test project"})
        task = self.env["project.task"].with_context(nolte_skip_report_preparation=True).create({
            "name": "Signature ACL test task", "project_id": project.id,
            "user_ids": [Command.set(self.technician.ids)],
        })
        stage = self.env["project.task.type"].create({
            "name": "Servicebericht prüfen", "project_ids": [Command.set(project.ids)],
        })
        self.env["ir.rule"].create({
            "name": "Signature regression task write restriction",
            "model_id": self.env["ir.model"]._get_id("project.task"),
            "domain_force": "[('id', '=', 0)]",
            "perm_read": False, "perm_write": True, "perm_create": False, "perm_unlink": False,
        })
        with self.assertRaises(AccessError), self.cr.savepoint():
            task.with_user(self.technician).write({"stage_id": stage.id})
        report = self.env["nolte.service.report"].create({
            "owner_user_id": self.technician.id, "task_id": task.id,
            "manual_customer_name": "Signature ACL customer", "work_description": "Signature ACL work",
        })
        renderer = self.env["ir.actions.report"]
        with patch.object(type(renderer), "_render_qweb_pdf", return_value=(b"%PDF-1.4 test", "pdf")),              patch.object(type(report), "action_sync_after_customer_confirmation", return_value=True):
            report.with_user(self.technician)._finalize_customer_confirmation("Customer", False)
        self.assertEqual(report.state, "customer_confirmed")
        self.assertTrue(report.customer_pdf_attachment_id)
        self.assertEqual(task.stage_id, stage)
        with self.assertRaises(AccessError), self.cr.savepoint():
            task.with_user(self.technician).write({"name": "Still forbidden"})

    def _prepare_unsent_email_for_worker(self):
        self.env.company.email = 'service@additional.example.invalid'
        report = self.env['nolte.service.report'].create({
            'owner_user_id': self.technician.id,
            'manual_contact_email': 'customer@additional.example.invalid',
        })
        renderer = self.env['ir.actions.report']
        with patch.object(type(renderer), '_render_qweb_pdf', return_value=(b'%PDF-1.4 frozen-email', 'pdf')), \
             patch.object(type(renderer), '_render_qweb_html', return_value=(b'<html>Frozen email</html>', 'html')):
            action = report.with_user(self.technician).action_request_online_signature()
        request = self.env['nolte.service.signature.request'].search([('report_id', '=', report.id)])
        composer = self.env['mail.compose.message'].with_user(self.technician).with_context(action['context']).create({})
        return report, request, composer

    def test_new_email_recipients_work_without_contact_creation_rights(self):
        report, request, composer = self._prepare_unsent_email_for_worker()
        self.env['ir.rule'].create({
            'name': 'Regression: no contact creation for workers',
            'model_id': self.env['ir.model']._get_id('res.partner'),
            'domain_force': "[('id', '=', 0)]",
            'perm_create': True, 'perm_read': False, 'perm_write': False, 'perm_unlink': False,
        })
        with self.assertRaises(AccessError), self.cr.savepoint():
            self.env['res.partner'].with_user(self.technician).create({'name': 'Forbidden contact'})
        snapshot, attachment = report.customer_snapshot_payload, request.pdf_attachment_id
        composer.nolte_extra_recipient_emails = 'new.one@additional.example.invalid; New Two <new.two@additional.example.invalid>, new.one@additional.example.invalid'
        with patch.object(type(self.env['mail.mail']), 'send', return_value=True):
            composer.action_send_mail()
        expected = {'customer@additional.example.invalid', 'service@additional.example.invalid',
                    'new.one@additional.example.invalid', 'new.two@additional.example.invalid'}
        self.assertEqual(set(composer.partner_ids.mapped('email')), expected)
        self.assertEqual(set(request.customer_email.split(',')), expected - {'service@additional.example.invalid'})
        self.assertTrue(request.sent_at)
        self.assertEqual(report.customer_snapshot_payload, snapshot)
        self.assertEqual(request.pdf_attachment_id, attachment)
        self.assertEqual(attachment.raw, b'%PDF-1.4 frozen-email')
        report.invalidate_recordset(['can_resume_signature_email'])
        self.assertFalse(report.with_user(self.technician).can_resume_signature_email)
        with self.assertRaises(UserError):
            report.with_user(self.technician).action_resume_signature_email()

    def test_abandoned_email_can_resume_without_unlocking_or_rebuilding_report(self):
        report, request, composer = self._prepare_unsent_email_for_worker()
        snapshot, attachment, old_hash = report.customer_snapshot_payload, request.pdf_attachment_id, request.token_hash
        composer.write({'subject': 'Keep my subject', 'nolte_extra_recipient_emails': 'saved@additional.example.invalid'})
        reopened = report.with_user(self.technician).action_resume_signature_email()
        self.assertEqual(reopened['res_id'], composer.id)
        self.assertEqual(composer.subject, 'Keep my subject')
        self.assertEqual(composer.nolte_extra_recipient_emails, 'saved@additional.example.invalid')
        self.assertEqual(request.token_hash, old_hash)
        composer.sudo().unlink()  # Odoo's transient cleanup runs with elevated rights.
        self.assertTrue(report.with_user(self.technician).can_resume_signature_email)
        action = report.with_user(self.technician).action_resume_signature_email()
        self.assertEqual(report.state, 'awaiting_signature')
        self.assertEqual(report.customer_snapshot_payload, snapshot)
        self.assertEqual(request.pdf_attachment_id, attachment)
        self.assertNotEqual(request.token_hash, old_hash)
        self.assertEqual(self.env['nolte.service.signature.request'].search_count([('report_id', '=', report.id)]), 1)
        resumed = self.env['mail.compose.message'].with_user(self.technician).with_context(action['context']).create({})
        resumed.nolte_extra_recipient_emails = 'later@additional.example.invalid'
        with self.assertRaises(UserError), self.cr.savepoint():
            report.with_user(self.technician).write({'work_description': 'Alter frozen work'})
        with patch.object(type(self.env['mail.mail']), 'send', return_value=True):
            resumed.action_send_mail()
        self.assertTrue(request.sent_at)
        self.assertIn('later@additional.example.invalid', request.customer_email)

    def test_extra_recipient_validation_and_report_access_are_enforced(self):
        report, request, composer = self._prepare_unsent_email_for_worker()
        composer.nolte_extra_recipient_emails = 'valid@additional.example.invalid; not-an-email'
        with self.assertRaises(UserError), self.cr.savepoint():
            composer._prepare_extra_report_recipients()
        self.assertFalse(request.sent_at)
        self.assertFalse(self.env['res.partner'].search_count([('email', '=', 'valid@additional.example.invalid')]))
        other = self.env['nolte.service.report'].create({'owner_user_id': self.env.ref('base.user_admin').id})
        composer.write({'res_ids': str(other.ids), 'nolte_extra_recipient_emails': 'forged@additional.example.invalid'})
        with self.assertRaises(AccessError), self.cr.savepoint():
            composer._prepare_extra_report_recipients()
        with self.assertRaises(AccessError), self.cr.savepoint():
            other.with_user(self.technician).action_resume_signature_email()
        self.assertFalse(self.env['res.partner'].search_count([('email', '=', 'forged@additional.example.invalid')]))

    def _correction_reviewer(self):
        return self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'Correction reviewer', 'login': 'test_correction_reviewer',
            'group_ids': [Command.set([self.env.ref('nolte_stundenbericht.group_stundenbericht_approver').id])],
            'company_id': self.env.company.id, 'company_ids': [Command.set(self.env.company.ids)],
        })

    def _review_report(self):
        import json
        report = self.env['nolte.service.report'].create({
            'name': 'REVIEW-CORRECTION', 'owner_user_id': self.technician.id, 'state': 'under_review',
            'manual_contact_email': 'correction@example.invalid', 'work_description': 'Original work',
            'customer_snapshot_payload': json.dumps({'report': {'note': 'Original evidence'}}),
            'customer_snapshot_hash': 'original-digest', 'customer_signed_at': fields.Datetime.now(),
            'customer_signer_name': 'Original customer',
        })
        pdf = self.env['ir.attachment'].create({'name': 'Original-signed.pdf', 'raw': b'%PDF-1.4 ORIGINAL',
            'res_model': report._name, 'res_id': report.id})
        report.customer_pdf_attachment_id = pdf
        token = 'A' * 43
        request = self.env['nolte.service.signature.request'].create({
            'report_id': report.id, 'token_hash': hashlib.sha256(token.encode()).hexdigest(),
            'state': 'signed', 'expires_at': fields.Datetime.now() + timedelta(days=14),
            'requested_by_id': self.technician.id, 'customer_email': 'correction@example.invalid',
            'company_email': 'service@example.invalid', 'snapshot_hash': report.customer_snapshot_hash,
            'signer_name': 'Original customer', 'signed_at': report.customer_signed_at,
        })
        return report, pdf, request, token

    def test_review_can_return_to_correction_with_old_evidence_and_new_confirmation(self):
        import json
        from types import SimpleNamespace
        from werkzeug.wrappers import Response
        from ..controllers import online_signature as public_controller
        reviewer = self._correction_reviewer()
        report, original_pdf, request, token = self._review_report()
        payload = report.customer_snapshot_payload
        report.with_user(reviewer).action_return_for_correction()
        self.assertEqual(report.state, 'returned')
        self.assertTrue(report.correction_pending)
        self.assertFalse(report.customer_pdf_attachment_id)
        self.assertFalse(report.customer_snapshot_payload)
        self.assertFalse(report.customer_signed_at)
        self.assertEqual(original_pdf.raw, b'%PDF-1.4 ORIGINAL')
        self.assertEqual(request.state, 'signed')
        self.assertEqual(request.confirmed_pdf_attachment_id, original_pdf)
        history = self.env['ir.attachment'].search([('res_model', '=', report._name), ('res_id', '=', report.id), ('mimetype', '=', 'application/json')])
        self.assertEqual(json.loads(history.raw)['snapshot_payload'], payload)
        self.assertFalse(history.public)
        report.with_user(self.technician).write({'work_description': 'Corrected work'})
        with self.assertRaises(UserError), self.cr.savepoint():
            report.with_user(reviewer).action_submit_review()
        with self.assertRaises(UserError), self.cr.savepoint():
            report.with_user(reviewer).write({'state': 'under_review'})
        with self.assertRaises(UserError), self.cr.savepoint():
            report.with_user(self.technician).write({'correction_pending': False})
        renderer = self.env['ir.actions.report']
        with patch.object(type(renderer), '_render_qweb_pdf', return_value=(b'%PDF-1.4 CORRECTED', 'pdf')), \
             patch.object(type(report), 'action_sync_after_customer_confirmation', return_value=True):
            report.with_user(self.technician)._finalize_customer_confirmation('Customer again', False)
        self.assertFalse(report.correction_pending)
        self.assertEqual(report.state, 'customer_confirmed')
        self.assertNotEqual(report.customer_pdf_attachment_id, original_pdf)
        self.assertEqual(report.customer_pdf_attachment_id.raw, b'%PDF-1.4 CORRECTED')
        report.with_user(reviewer).action_submit_review()
        self.assertEqual(report.state, 'under_review')
        # The old signed link must still serve its own PDF, never the new one.
        fake = SimpleNamespace(env=self.env, make_response=lambda body, headers=None: Response(body, headers=headers))
        with patch.object(public_controller, 'request', fake):
            response = public_controller.CustomerOnlineSignature().signature_document(token, 'pdf')
        self.assertEqual(response.data, b'%PDF-1.4 ORIGINAL')

    def test_review_reset_requires_reviewer_and_rejects_transferred_or_closed_reports(self):
        reviewer = self._correction_reviewer()
        report, pdf, request, token = self._review_report()
        with self.assertRaises(AccessError), self.cr.savepoint():
            report.with_user(self.technician).action_return_for_correction()
        with self.assertRaises(UserError), self.cr.savepoint():
            report.with_user(reviewer).write({'state': 'returned'})
        employee = self.env['hr.employee'].create({'name': 'Transferred correction employee'})
        member = self.env['nolte.service.report.member'].create({'report_id': report.id,
            'employee_id': employee.id, 'billing_state': 'transferred'})
        with self.assertRaises(UserError), self.cr.savepoint():
            report.with_user(reviewer).action_return_for_correction()
        self.assertEqual(report.state, 'under_review')
        self.assertEqual(report.customer_pdf_attachment_id, pdf)
        self.assertFalse(report.correction_pending)
        member.billing_state = 'pending'
        report.state = 'billed'
        with self.assertRaises(UserError), self.cr.savepoint():
            report.with_user(reviewer).action_return_for_correction()

    def test_unsigned_review_can_be_returned_and_stale_preview_is_cleared(self):
        reviewer = self._correction_reviewer()
        employee = self.env['hr.employee'].create({'name': 'Unsigned review employee'})
        report = self.env['nolte.service.report'].create({'state': 'under_review',
            'owner_user_id': self.technician.id, 'member_ids': [Command.create({
                'employee_id': employee.id, 'billing_state': 'preview', 'billing_preview': {'work_normal': 10},
                'billing_approved': {'work_normal': 10}})]})
        report.with_user(reviewer).action_return_for_correction()
        self.assertEqual(report.state, 'returned')
        self.assertTrue(report.correction_pending)
        self.assertEqual(report.member_ids.billing_state, 'pending')
        self.assertFalse(report.member_ids.billing_preview)
        self.assertFalse(report.member_ids.billing_approved)
