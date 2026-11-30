from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged
from ..controllers import api_v1


@tagged("post_install", "-at_install")
class TestExpenseCountry(TransactionCase):
    """Synthetic rates test integration, not statutory rate amounts."""
    def setUp(self):
        super().setUp()
        self.day = date(2035, 5, 7)
        self.employee = self.env["hr.employee"].create({"name": "BMF country test employee",
            "stundenbericht_source": "app", "company_id": self.env.company.id})
        self.rates = self.env["nolte.bmf.rate"].create([
            {"year": 2035, "rate_key": "DE", "country_name": "Deutschland", "full_day": 10, "partial_day": 5, "overnight": 0},
            {"year": 2035, "rate_key": "TEST_FOREIGN", "country_name": "Testland", "full_day": 31, "partial_day": 17, "overnight": 40},
            {"year": 2035, "rate_key": "DANEMARK", "country_name": "Dänemark", "full_day": 33, "partial_day": 18, "overnight": 41},
            {"year": 2035, "rate_key": "TEST_FOREIGN:CITY", "country_name": "Testland", "location_name": "Teststadt", "full_day": 35, "partial_day": 19, "overnight": 42},
        ])

    def report(self, key="TEST_FOREIGN", employees=None):
        employees = employees if employees is not None else self.employee
        return self.env["nolte.service.report"].create({"name": "TEST-BMF-COUNTRY", "service_date": self.day,
            "country_rate_key": key, "state": "customer_confirmed",
            "member_ids": [Command.create({"employee_id": employee.id, "service_date": self.day,
                "segment_ids": [Command.create({"segment_type": "work", "start_time": "08:00", "end_time": "18:00"})]}) for employee in employees]})

    def test_backend_bmf_selection_tracks_country_key_and_service_year(self):
        from odoo.exceptions import UserError
        report = self.report()
        self.assertEqual(report.bmf_rate_id, self.rates.filtered(lambda rate: rate.rate_key == 'TEST_FOREIGN'))
        self.assertEqual(report.bmf_rate_year, 2035)
        city = self.rates.filtered(lambda rate: rate.rate_key == 'TEST_FOREIGN:CITY')
        report.bmf_rate_id = city
        self.assertEqual(report.country_rate_key, city.rate_key)
        next_year = city.copy({'year': 2036})
        with self.assertRaises(UserError), self.cr.savepoint():
            report.bmf_rate_id = next_year
        report.service_date = date(2036, 5, 7)
        self.assertEqual(report.bmf_rate_id, next_year)
        self.assertEqual(report.bmf_rate_year, 2036)
        report.country_rate_key = 'UNKNOWN_LEGACY_KEY'
        self.assertFalse(report.bmf_rate_id)
        self.assertEqual(report.country_rate_key, 'UNKNOWN_LEGACY_KEY')
        report.write({'service_date': self.day, 'country_rate_key': 'DK'})
        self.assertEqual(report.bmf_rate_id.rate_key, 'DANEMARK')
        self.assertEqual(report.country_rate_key, 'DK', 'Reading the selector must not rewrite legacy data')

    def test_hours_user_can_select_bmf_rates_without_expense_edit_access(self):
        from odoo.exceptions import AccessError
        tech = self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'BMF dropdown technician', 'login': 'test_bmf_dropdown_technician',
            'group_ids': [Command.set([self.env.ref('nolte_stundenbericht.group_stundenbericht_user').id])],
            'company_id': self.env.company.id, 'company_ids': [Command.set(self.env.company.ids)]})
        report = self.report()
        report.owner_user_id = tech
        own = report.with_user(tech)
        self.assertIn('Testland', own.bmf_rate_id.display_name)
        report.state = 'draft'
        own.bmf_rate_id = self.rates.filtered(lambda rate: rate.rate_key == 'TEST_FOREIGN:CITY')
        self.assertEqual(own.country_rate_key, 'TEST_FOREIGN:CITY')
        with self.assertRaises(AccessError):
            own.bmf_rate_id.write({'full_day': 999})
        with self.assertRaises(AccessError):
            self.env['nolte.expense.report'].with_user(tech).check_access('write')

    def monthly(self):
        monthly = self.env["nolte.expense.report"].search([
            ("employee_id", "=", self.employee.id), ("month", "=", self.day.replace(day=1)),
        ], limit=1) or self.env["nolte.expense.report"].create({
            "employee_id": self.employee.id, "month": self.day.replace(day=1),
        })
        if not monthly.line_ids.filtered(lambda item: item.date == self.day):
            self.env["nolte.expense.report.line"].create({"report_id": monthly.id, "date": self.day})
        return monthly

    def test_country_rate_reaches_each_employee_and_repeat_is_idempotent(self):
        other = self.employee.copy({"name": "Second BMF employee"})
        report = self.report(employees=self.employee | other)
        report.action_sync_spesenbericht()
        self.assertEqual(report.spesen_sync_state, "synchronized")
        lines = report.member_ids.mapped("expense_report_line_id")
        self.assertEqual(len(lines), 2)
        for line in lines:
            self.assertEqual(line.country, "TEST_FOREIGN")
            self.assertEqual(line.travel_type, "single")
            self.assertEqual(line.allowance, 17)
            self.assertFalse(line.rate_missing)
        source_lines = report.member_ids.mapped("work_report_line_id")
        report.action_sync_spesenbericht()
        self.assertEqual(report.member_ids.mapped("expense_report_line_id"), lines)
        self.assertEqual(report.member_ids.mapped("work_report_line_id"), source_lines)

    def csv_import(self, reference="TEST-CSV", start="08:00", end="18:00"):
        wizard = self.env["nolte.overtime.import.wizard"].create({
            "csv_file": "dGVzdA==", "csv_filename": reference + ".csv",
            "partner_id": self.env.company.partner_id.id,
        })
        wizard._import_expense_report_times({"berichtNr": reference}, {
            "1": {"datum": self.day.isoformat(), "arbeitszeitBeginn": start, "arbeitszeitEnde": end},
        }, self.employee)

    def test_legacy_employee_rollout_settings_do_not_block_any_member(self):
        self.employee.write({"stundenbericht_source": "csv", "stundenbericht_app_active_from": date(2036, 1, 1)})
        other = self.employee.copy({"name": "Second legacy CSV employee"})
        report = self.report(employees=self.employee | other)
        report.action_sync_spesenbericht()
        self.assertEqual(report.spesen_sync_state, "synchronized")
        self.assertEqual(len(report.member_ids.expense_report_line_id), 2)
        self.assertEqual(set(report.member_ids.expense_report_line_id.mapped("work_hours")), {10})

    def test_csv_cannot_replace_app_day(self):
        report = self.report()
        report.action_sync_spesenbericht()
        line = report.member_ids.expense_report_line_id
        before = line.read(["start_time", "end_time", "break_minutes", "country", "work_report_line_id"])
        with self.assertRaises(UserError), self.cr.savepoint():
            self.csv_import()
        self.assertEqual(line.read(["start_time", "end_time", "break_minutes", "country", "work_report_line_id"]), before)

    def test_app_cannot_replace_csv_day(self):
        self.csv_import()
        report = self.report("DE")
        report.action_sync_spesenbericht()
        self.assertEqual(report.spesen_sync_state, "conflict")
        self.assertFalse(report.member_ids.work_report_line_id)
        self.assertIn("CSV", report.conflict_ids.description)

    def test_csv_repeat_is_idempotent_and_other_or_edited_data_are_protected(self):
        self.csv_import()
        line = self.monthly().line_ids.filtered(lambda item: item.date == self.day)
        self.assertTrue(line.travel_sequence_key.startswith("csv:"))
        line.write({"lunch": True, "expense_amount": 12})
        self.csv_import()
        self.assertEqual(self.monthly().line_ids.filtered(lambda item: item.date == self.day), line)
        self.assertTrue(line.lunch)
        self.assertEqual(line.expense_amount, 12)
        with self.assertRaises(UserError), self.cr.savepoint():
            self.csv_import(reference="OTHER-CSV")
        line.end_time = "17:00"
        with self.assertRaises(UserError), self.cr.savepoint():
            self.csv_import()
        self.assertEqual(line.end_time, "17:00")

    def test_csv_preserves_manual_day_and_locked_month(self):
        monthly = self.monthly()
        line = monthly.line_ids.filtered(lambda item: item.date == self.day)
        line.write({"start_time": "09:00", "end_time": "15:00"})
        with self.assertRaises(UserError), self.cr.savepoint():
            self.csv_import()
        self.assertEqual(line.start_time, "09:00")
        monthly.state = "submitted"
        with self.assertRaises(UserError), self.cr.savepoint():
            self.csv_import()

    def test_legacy_country_code_uses_central_general_rate(self):
        report = self.report("DK")
        report.action_sync_spesenbericht()
        self.assertEqual(report.spesen_sync_state, "synchronized")
        self.assertEqual(report.member_ids.expense_report_line_id.country, "DANEMARK")
        self.assertEqual(report.member_ids.expense_report_line_id.allowance, 18)
        city = self.report("TEST_FOREIGN:CITY", employees=self.employee.copy({"name": "City rate employee"}))
        city.action_sync_spesenbericht()
        self.assertEqual(city.member_ids.expense_report_line_id.allowance, 19)

    def test_missing_year_rate_and_different_same_day_countries_are_conflicts(self):
        report = self.report("MISSING_TEST_RATE")
        report.action_sync_spesenbericht()
        self.assertEqual(report.spesen_sync_state, "conflict")
        self.assertFalse(report.member_ids.work_report_line_id)
        self.assertIn("MISSING_TEST_RATE", report.conflict_ids.description)
        report.unlink()
        first = self.report("DE")
        self.report("TEST_FOREIGN")
        first.action_sync_spesenbericht()
        self.assertEqual(first.spesen_sync_state, "conflict")
        self.assertFalse(first.member_ids.work_report_line_id)

    def test_manual_country_and_locked_month_are_not_overwritten(self):
        monthly = self.monthly()
        line = monthly.line_ids.filtered(lambda item: item.date == self.day)
        line.write({"country": "DE", "travel_type": "full", "breakfast": True})
        report = self.report()
        report.action_sync_spesenbericht()
        self.assertEqual(report.spesen_sync_state, "conflict")
        self.assertEqual(line.country, "DE")
        self.assertTrue(line.breakfast)
        self.assertFalse(line.work_report_line_id)
        line.country = False
        monthly.state = "submitted"
        report.action_sync_spesenbericht()
        self.assertEqual(report.spesen_sync_state, "conflict")
        self.assertFalse(line.country)

    def test_automatic_country_updates_but_manual_meals_and_hotel_are_preserved(self):
        monthly = self.monthly()
        line = monthly.line_ids.filtered(lambda item: item.date == self.day)
        line.write({"country": "DE", "travel_type": "single", "travel_type_automatic": True,
            "breakfast": True, "hotel_mode": "receipt", "hotel_input": 123})
        report = self.report()
        report.action_sync_spesenbericht()
        self.assertEqual(report.spesen_sync_state, "synchronized")
        self.assertEqual(line.country, "TEST_FOREIGN")
        self.assertAlmostEqual(line.allowance, 17 - 31 * .2)
        self.assertTrue(line.breakfast)
        self.assertEqual(line.hotel_mode, "receipt")
        self.assertEqual(line.hotel_amount, 123)

    def test_mobile_selection_reads_the_same_central_bmf_keys(self):
        tech = self.env["res.users"].with_context(no_reset_password=True).create({
            "name": "BMF selection test", "login": "test_bmf_selection",
            "group_ids": [Command.set([self.env.ref("base.group_user").id,
                self.env.ref("nolte_stundenbericht.group_stundenbericht_user").id])],
            "company_id": self.env.company.id, "company_ids": [Command.set(self.env.company.ids)]})
        self.employee.user_id = tech
        with patch.object(api_v1, "request", SimpleNamespace(env=self.env["nolte.service.report"].with_user(tech).env)):
            options = api_v1.NolteStundenberichtApiV1().bootstrap()["countries"]
        self.assertIn({"code": "TEST_FOREIGN:CITY", "name": "Testland (Teststadt)"}, options)

    def test_expense_sync_subtracts_explicit_pause_and_is_idempotent(self):
        report = self.report()
        member = report.member_ids
        member.segment_ids.end_time = "17:00"
        member.write({"segment_ids": [Command.create({"segment_type": "break", "start_time": "12:00", "end_time": "12:30"})]})
        report.action_sync_spesenbericht()
        self.assertEqual(report.spesen_sync_state, "synchronized")
        source, expense = member.work_report_line_id, member.expense_report_line_id
        self.assertEqual(source.break_minutes, 30)
        self.assertEqual(expense.break_minutes, 30)
        self.assertEqual(expense.work_hours, 8.5)
        report.action_sync_spesenbericht()
        self.assertEqual(member.work_report_line_id, source)
        self.assertEqual(member.expense_report_line_id, expense)
        self.assertEqual(expense.break_minutes, 30)
        self.assertEqual(expense.work_hours, 8.5)

    def test_daily_pause_union_clips_gaps_duplicates_and_other_reports(self):
        first = self.report()
        second = self.report()
        first.member_ids.segment_ids.unlink()
        second.member_ids.segment_ids.unlink()
        def add(member, kind, start, end):
            member.write({"segment_ids": [Command.create({"segment_type": kind, "start_time": start, "end_time": end})]})
        add(first.member_ids, "outbound_travel", "08:00", "09:00")
        add(first.member_ids, "work", "09:00", "12:00")
        add(second.member_ids, "work", "13:00", "17:00")
        add(second.member_ids, "return_travel", "17:00", "18:00")
        # This pause already lies in the gap between assignments.
        add(first.member_ids, "break", "12:00", "13:00")
        # Duplicate/overlapping pauses count only once, clipped to active time.
        add(first.member_ids, "break", "11:30", "12:30")
        add(second.member_ids, "break", "11:45", "12:30")
        add(second.member_ids, "break", "06:00", "07:00")
        summary = first._members_day_summary(first.member_ids | second.member_ids)
        self.assertEqual(summary, {"start_time": "08:00", "end_time": "18:00", "break_minutes": 90})
        first.action_sync_spesenbericht()
        self.assertEqual(first.spesen_sync_state, "synchronized")
        expense = first.member_ids.expense_report_line_id
        self.assertEqual(expense.break_minutes, 90)
        self.assertEqual(expense.work_hours, 8.5)
        self.assertEqual(second.member_ids.expense_report_line_id, expense)

    def test_pause_after_midnight_in_overnight_work(self):
        report = self.report()
        member = report.member_ids
        member.segment_ids.write({"start_time": "22:00", "end_time": "06:00"})
        member.write({"segment_ids": [Command.create({"segment_type": "break", "start_time": "01:00", "end_time": "01:30"}),
            Command.create({"segment_type": "break", "start_time": "23:45", "end_time": "00:15"})]})
        summary = report._members_day_summary(member)
        self.assertEqual(summary, {"start_time": "22:00", "end_time": "06:00", "break_minutes": 60})
        report.action_sync_spesenbericht()
        self.assertEqual(report.spesen_sync_state, "synchronized")
        self.assertEqual(member.expense_report_line_id.work_hours, 7.0)

    def test_combined_machine_billing_keeps_single_expense_day(self):
        partner = self.env["res.partner"].create({"name": "Combined billing customer"})
        first, second, third = (self.report() for _ in range(3))
        reports = first | second | third
        reports.write({"partner_id": partner.id, "state": "under_review"})
        for report, (start, end) in zip(reports, [("07:45", "08:30"), ("08:30", "13:30"), ("13:30", "17:30")]):
            report.member_ids.segment_ids.write({"start_time": start, "end_time": end})
        first.member_ids.write({"segment_ids": [Command.create({
            "segment_type": "outbound_travel", "start_time": "06:00", "end_time": "07:45", "kilometers": 145,
        })]})
        second.member_ids.write({"segment_ids": [Command.create({
            "segment_type": "break", "start_time": "12:00", "end_time": "12:30",
        })]})
        first.action_sync_spesenbericht()
        expense = reports.member_ids.expense_report_line_id
        self.assertEqual(len(expense), 1)
        self.assertEqual(expense.work_hours, 11)
        self.assertEqual(expense.allowance, 17)

        products = {}
        for key in ("work", "work_ot30", "work_ot50", "travel", "travel_ot30", "travel_ot50", "km", "overnight", "allowance"):
            products[key] = self.env["product.product"].create({"name": "Combined " + key, "type": "service"})
            self.env["ir.config_parameter"].set_param("nolte_overtime_billing.product_%s_id" % key, products[key].id)

        action = reports.action_open_combined_billing()
        wizard = self.env[action["res_model"]].browse(action["res_id"])
        first_line = wizard.line_ids.filtered(lambda line: line.report_id == first)
        third_line = wizard.line_ids.filtered(lambda line: line.report_id == third)
        self.assertEqual(first_line.allowance_days, 1)
        self.assertAlmostEqual(third_line.work_normal, 1)
        self.assertAlmostEqual(third_line.work_ot30, 2)
        self.assertAlmostEqual(third_line.work_ot50, 1)
        third_line.allowance_days = 1
        with self.assertRaises(UserError), self.cr.savepoint():
            wizard.action_approve()
        self.assertFalse(reports.sale_order_id)
        first_line.allowance_days = 0
        wizard.action_approve()
        self.assertEqual(len(reports.sale_order_id), 3)
        allowance = reports.sale_order_id.order_line.filtered(lambda line: line.product_id == products["allowance"])
        self.assertEqual(allowance.order_id, third.sale_order_id)
        self.assertEqual(allowance.product_uom_qty, 1)
        self.assertEqual(reports.member_ids.expense_report_line_id, expense)
        self.assertEqual(expense.work_hours, 11)
        self.assertEqual(expense.allowance, 17)
        with self.assertRaises(UserError), self.cr.savepoint():
            wizard.action_approve()

    def test_empty_extra_day_does_not_block_or_add_allowance_to_billing(self):
        report = self.report()
        report.state = "under_review"
        empty = self.env["nolte.service.report.member"].create({
            "report_id": report.id, "employee_id": self.employee.id, "service_date": "2035-05-06",
        })
        assignment = report.employee_assignment_ids.filtered(lambda item: item.employee_id == self.employee)
        if not assignment:
            assignment = self.env["nolte.service.report.employee"].create({"report_id": report.id,"employee_id": self.employee.id})
        assignment.overnight_count = 2
        report.action_compute_billing_preview()
        active = report.member_ids - empty
        self.assertEqual(empty.billing_state, "preview")
        self.assertFalse(empty.billing_preview)
        self.assertEqual(active.billing_preview["overnights"], 2)
        second = self.report()
        second.state = "under_review"
        second.member_ids.segment_ids.write({"start_time": "18:00", "end_time": "19:00"})
        previews = (report | second)._combined_billing_previews()
        self.assertEqual(previews[str(empty.id)]["allowance_days"], 0)
        self.assertEqual(previews[str(empty.id)]["overnights"], 0)
        self.assertEqual(previews[str(active.id)]["allowance_days"], 1)
        lines = self.env["nolte.service.report.billing.wizard"]._preview_lines(report.member_ids, previews)
        self.assertEqual([line[2]["member_id"] for line in lines], active.ids)
        self.assertIn("07.05.2035", report._sale_order_service_note())
        self.assertNotIn("06.05.2035", report._sale_order_service_note())
        self.assertTrue(empty.exists())
        assignment.unlink()
        empty.overnight_count = 3
        with self.assertRaises(UserError), self.cr.savepoint():
            report.action_compute_billing_preview()
        (report | second).action_compute_billing_preview()
        self.assertEqual(active.billing_preview["overnights"], 3)
        previews = (report | second)._combined_billing_previews()
        self.assertEqual(previews[str(active.id)]["overnights"], 3)
        self.assertEqual(previews[str(empty.id)]["overnights"], 0)

    def test_employee_with_no_times_still_requires_review(self):
        other = self.employee.copy({"name": "Missing times employee"})
        report = self.report()
        report.state = "under_review"
        self.env["nolte.service.report.member"].create({
            "report_id": report.id, "employee_id": other.id, "service_date": self.day,
        })
        with self.assertRaisesRegex(UserError, "Missing times employee"), self.cr.savepoint():
            report.action_compute_billing_preview()
        with self.assertRaisesRegex(UserError, "Missing times employee"), self.cr.savepoint():
            report._combined_billing_previews()

    def _return_reviewer(self):
        return self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'Expense correction reviewer', 'login': 'expense_correction_reviewer',
            'group_ids': [Command.set([self.env.ref('nolte_stundenbericht.group_stundenbericht_approver').id])],
            'company_id': self.env.company.id, 'company_ids': [Command.set(self.env.company.ids)],
        })

    def test_review_correction_preserves_integrations_and_resyncs_after_confirmation(self):
        from unittest.mock import patch
        from odoo.exceptions import UserError
        reviewer = self._return_reviewer()
        report = self.report()
        report.action_sync_spesenbericht()
        report.action_sync_attendance()
        member = report.member_ids
        source, expense, attendances = member.work_report_line_id, member.expense_report_line_id, member.attendance_ids
        report.state = 'under_review'
        report.with_user(reviewer).action_return_for_correction()
        self.assertEqual(member.work_report_line_id, source)
        self.assertEqual(member.expense_report_line_id, expense)
        self.assertEqual(member.attendance_ids, attendances)
        self.assertEqual(source.end_time, '18:00')
        with self.assertRaises(UserError), self.cr.savepoint():
            member.write({'service_date': self.day.replace(day=8)})
        with self.assertRaises(UserError), self.cr.savepoint():
            member.unlink()
        member.segment_ids.end_time = '19:00'
        self.assertEqual(source.end_time, '18:00')
        second = self.report()
        with self.assertRaises(UserError), self.cr.savepoint():
            second.action_compute_billing_preview()
        with self.assertRaises(UserError), self.cr.savepoint():
            second.action_sync_spesenbericht()
        self.assertEqual(source.end_time, '18:00')
        renderer = self.env['ir.actions.report']
        with patch.object(type(renderer), '_render_qweb_pdf', return_value=(b'%PDF-1.4 corrected', 'pdf')):
            report.with_user(reviewer)._finalize_customer_confirmation('Customer again', False)
        self.assertFalse(report.correction_pending)
        self.assertEqual(report.spesen_sync_state, 'synchronized')
        self.assertEqual(member.work_report_line_id, source)
        self.assertEqual(source.end_time, '19:00')
        self.assertEqual(member.expense_report_line_id, expense)
        self.assertEqual(len(expense.report_id.line_ids.filtered(lambda line: line.date == self.day)), 1)
        self.assertEqual(len(member.attendance_ids), 1)
        with self.assertRaises(UserError), self.cr.savepoint():
            second.action_compute_billing_preview()
        # The correction barrier has cleared; remaining shared-day review is
        # required independently of the corrected report.
        self.assertFalse(any((report | second).mapped('correction_pending')))

    def test_review_correction_protects_locked_expense_month(self):
        from odoo.exceptions import UserError
        reviewer = self._return_reviewer()
        report = self.report()
        report.action_sync_spesenbericht()
        month = report.member_ids.expense_report_line_id.report_id
        month.state = 'submitted'
        report.state = 'under_review'
        with self.assertRaises(UserError), self.cr.savepoint():
            report.with_user(reviewer).action_return_for_correction()
        self.assertEqual(report.state, 'under_review')
        self.assertFalse(report.correction_pending)
        self.assertEqual(month.state, 'submitted')
