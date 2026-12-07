import base64
import json
import logging
import math
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timedelta
from email.utils import formataddr
from zoneinfo import ZoneInfo
from uuid import uuid4

from psycopg2 import IntegrityError
from markupsafe import Markup, escape

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import email_normalize


_logger = logging.getLogger(__name__)


class NolteServiceReport(models.Model):
    _name = "nolte.service.report"
    _description = "Nolte Einsatzbericht"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _order = "service_date desc, id desc"

    name = fields.Char(default=lambda self: _("Neu"), required=True, copy=False, readonly=True, tracking=True)
    company_id = fields.Many2one("res.company", required=True, default=lambda self: self.env.company, index=True)
    owner_user_id = fields.Many2one("res.users", string="Verantwortlicher Benutzer", required=True, default=lambda self: self.env.user, index=True, readonly=True)
    mobile_draft_payload = fields.Json(string="Automatische Entwurfsicherung", copy=False, readonly=True)
    mobile_draft_revision = fields.Integer(default=0, copy=False, readonly=True)

    task_id = fields.Many2one("project.task", string="Aufgabe / Einsatzauftrag", index=True, domain="[('project_id', '!=', False)]")
    project_id = fields.Many2one(related="task_id.project_id", store=True, index=True)
    sale_order_id = fields.Many2one("sale.order", string="Auftrag", index=True)
    partner_id = fields.Many2one("res.partner", string="Kunde", index=True)
    manual_customer_name = fields.Char(string="Firma (manuell)")
    manual_customer_street = fields.Char(string="Straße / Hausnummer (manuell)")
    manual_customer_zip = fields.Char(string="PLZ (manuell)")
    manual_customer_city = fields.Char(string="Ort (manuell)")
    manual_contact_name = fields.Char(string="Ansprechpartner (manuell)")
    manual_contact_phone = fields.Char(string="Telefon (manuell)")
    manual_contact_email = fields.Char(string="Kunden-E-Mail für diesen Bericht")
    service_date = fields.Date(string="Einsatzdatum", required=True, default=fields.Date.context_today, index=True, tracking=True)
    planning_draft = fields.Boolean(string="Vorbereiteter Planungsentwurf", default=False, readonly=True, copy=False)
    correction_pending = fields.Boolean(string="Erneute Kundenbestätigung erforderlich", default=False, readonly=True, copy=False)
    display_service_date = fields.Date(string="Einsatzdatum", compute="_compute_display_service_date", store=True)
    display_service_period = fields.Char(string="Einsatzzeitraum", compute="_compute_display_service_period")
    planned_service_start = fields.Date(
        string="Einsatzzeitraum", compute="_compute_planned_service_period", inverse="_inverse_planned_service_period")
    planned_service_end = fields.Date(
        string="Einsatzende", compute="_compute_planned_service_period", inverse="_inverse_planned_service_period")
    country_rate_key = fields.Char(string="Einsatzland", default="DE", required=True)
    bmf_rate_year = fields.Integer(compute="_compute_bmf_rate_selection")
    bmf_rate_id = fields.Many2one(
        "nolte.bmf.rate", string="Einsatzland", compute="_compute_bmf_rate_selection",
        inverse="_inverse_bmf_rate_selection",
        domain="[('active', '=', True), ('year', '=', bmf_rate_year)]",
    )
    service_location = fields.Char(string="Einsatzort")
    service_location_name = fields.Char(string="Firma am Einsatzort")
    service_location_contact_name = fields.Char(string="Ansprechpartner am Einsatzort")
    service_location_contact_phone = fields.Char(string="Telefon am Einsatzort")
    machine_number = fields.Char(string="Maschinennummer")
    machine_type = fields.Char(string="Maschinentyp")
    overnight_count = fields.Integer(string="Anzahl Übernachtungen", default=0)
    state = fields.Selection([
        ("draft", "Entwurf"),
        ("customer_confirmed", "Kunde bestätigt"),
        ("internally_amended", "Intern ergänzt"),
        ("under_review", "In Prüfung"),
        ("ready_to_bill", "Abrechnungsbereit"),
        ("billed", "Abgerechnet"),
        ("returned", "Zur Korrektur"),
    ], default="draft", required=True, tracking=True, index=True)
    is_closed = fields.Boolean(string="Abgeschlossen", compute="_compute_is_closed", store=True, index=True)
    archived_manually = fields.Boolean(string="Manuell archiviert", default=False, copy=False, tracking=True)
    mobile_uuid = fields.Char(default=lambda self: str(uuid4()), required=True, copy=False, readonly=True, index=True)
    mobile_revision = fields.Integer(default=0, required=True, copy=False)
    server_revision = fields.Integer(default=0, required=True, copy=False)
    customer_snapshot_hash = fields.Char(copy=False, readonly=True)
    customer_snapshot_payload = fields.Text(copy=False, readonly=True)
    customer_signature = fields.Binary(string="Kundenunterschrift", attachment=True, copy=False, readonly=True)
    customer_pdf_attachment_id = fields.Many2one("ir.attachment", string="Bestätigter Kundenbericht", readonly=True, copy=False)
    customer_signed_at = fields.Datetime(copy=False, readonly=True)
    customer_signer_name = fields.Char(copy=False, readonly=True)
    public_note = fields.Text(string="Bemerkung für den Kunden")
    work_description = fields.Text(string="Ausgeführte Arbeiten")
    work_result = fields.Text(string="Fazit / Handlungsbedarf")
    internal_note = fields.Text(string="Interne Bemerkung")
    member_ids = fields.One2many("nolte.service.report.member", "report_id", string="Mitarbeiter")
    employee_assignment_ids = fields.One2many("nolte.service.report.employee", "report_id", string="Einsatzmitarbeiter")
    technician_ids = fields.Many2many("hr.employee", string="Monteure", compute="_compute_technician_ids")
    material_ids = fields.One2many("nolte.service.report.material", "report_id", string="Material")
    checklist_ids = fields.One2many("nolte.service.report.checklist", "report_id", string="Checkliste")
    customer_checklist_ids = fields.One2many("nolte.service.report.checklist", "report_id", string="Kundencheckliste", domain=[("visibility", "=", "customer")])
    internal_checklist_ids = fields.One2many("nolte.service.report.checklist", "report_id", string="Interne Checkliste", domain=[("visibility", "=", "internal")])
    photo_ids = fields.Many2many("ir.attachment", string="Einsatzfotos", copy=False)
    conflict_ids = fields.One2many("nolte.service.report.conflict", "report_id", string="Konflikte", readonly=True)
    work_report_id = fields.Many2one("nolte.work.report", string="Interner Stundenbericht", readonly=True, copy=False)
    spesen_sync_state = fields.Selection([
        ("pending", "Noch nicht übertragen"),
        ("synchronized", "An Spesenbericht übergeben"),
        ("conflict", "Prüfkonflikt"),
    ], default="pending", required=True, copy=False)
    spesen_sync_message = fields.Char(readonly=True, copy=False)
    attendance_sync_state = fields.Selection([
        ("pending", "Noch nicht übertragen"),
        ("synchronized", "An Anwesenheit übergeben"),
        ("conflict", "Anwesenheit prüfen"),
    ], default="pending", required=True, copy=False)
    attendance_sync_message = fields.Char(readonly=True, copy=False)

    _mobile_uuid_unique = models.Constraint(
        "UNIQUE(mobile_uuid)",
        "Die mobile Berichtskennung muss eindeutig sein.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("name", _("Neu")) == _("Neu"):
                sequence_date = fields.Date.to_date(vals.get("service_date")) or fields.Date.context_today(self)
                sequence = self.env["ir.sequence"].search([
                    ("code", "=", "nolte.service.report"),
                    ("company_id", "in", [self.env.company.id, False]),
                ], order="company_id", limit=1)
                if sequence and sequence.use_date_range:
                    month_start = sequence_date.replace(day=1)
                    if month_start.month == 12:
                        month_end = month_start.replace(year=month_start.year + 1, month=1, day=1) - timedelta(days=1)
                    else:
                        month_end = month_start.replace(month=month_start.month + 1, day=1) - timedelta(days=1)
                    ranges = self.env["ir.sequence.date_range"].sudo()
                    domain = [
                        ("sequence_id", "=", sequence.id),
                        ("date_from", "=", month_start),
                        ("date_to", "=", month_end),
                    ]
                    if not ranges.search(domain, limit=1):
                        try:
                            with self.env.cr.savepoint():
                                ranges.create({
                                    "sequence_id": sequence.id,
                                    "date_from": month_start,
                                    "date_to": month_end,
                                })
                        except IntegrityError:
                            # Another report may have initialized this month
                            # concurrently; the unique range constraint handles it.
                            pass
                vals["name"] = self.env["ir.sequence"].next_by_code(
                    "nolte.service.report", sequence_date=sequence_date
                ) or _("Neu")
        return super().create(vals_list)

    @api.depends("employee_assignment_ids.employee_id", "member_ids.employee_id")
    def _compute_technician_ids(self):
        for report in self:
            report.technician_ids = report.employee_assignment_ids.employee_id | report.member_ids.employee_id

    @api.depends("service_date", "planning_draft", "task_id.date_deadline", "task_id.nolte_service_date_start", "state", "member_ids.segment_ids")
    def _compute_display_service_date(self):
        for report in self:
            pristine = report.planning_draft and report.state == "draft" and not report.member_ids.segment_ids
            report.display_service_date = report.task_id._nolte_period_start() if pristine else report.service_date

    def write(self, values):
        period_fields = {"planned_service_start": "nolte_service_date_start", "planned_service_end": "nolte_service_date_end"}
        if not period_fields.keys() & values.keys():
            return super().write(values)
        self.check_access("write")
        with self.env.cr.savepoint():
            remaining = {key: value for key, value in values.items() if key not in period_fields}
            if remaining:
                super().write(remaining)
            for report in self:
                if not report.task_id:
                    raise UserError(_("Bitte zuerst einen Einsatzauftrag zuordnen."))
                report.task_id.write({target: values[source] for source, target in period_fields.items() if source in values})
        return True

    @api.depends("task_id.nolte_service_date_start", "task_id.nolte_service_date_end")
    def _compute_planned_service_period(self):
        for report in self:
            report.planned_service_start = report.task_id._nolte_period_start() if report.task_id else False
            report.planned_service_end = report.task_id.nolte_service_date_end

    def _inverse_planned_service_period(self):
        for report in self:
            if not report.task_id:
                raise UserError(_("Bitte zuerst einen Einsatzauftrag zuordnen."))
            # Write both dates together so moving a whole period never
            # validates the new start against the previous end.
            start, end = report.planned_service_start, report.planned_service_end
            report.task_id.write({"nolte_service_date_start": start, "nolte_service_date_end": end})

    @api.depends("service_date", "planning_draft", "state", "task_id.nolte_service_date_start",
                 "task_id.nolte_service_date_end", "member_ids.service_date", "member_ids.segment_ids")
    def _compute_display_service_period(self):
        for report in self:
            pristine = report.planning_draft and report.state == "draft" and not report.member_ids.segment_ids
            if pristine:
                start = report.task_id._nolte_period_start() if report.task_id else False
                end = report.task_id.nolte_service_date_end or start
            else:
                dates = sorted(day for day in report.member_ids.mapped("service_date") if day)
                start = dates[0] if dates else report.service_date
                end = dates[-1] if dates else start
            text = start.strftime("%d.%m.%Y") if start else _("Termin offen")
            if start and end and end != start:
                text += "–%s" % end.strftime("%d.%m.%Y")
            report.display_service_period = text

    @api.depends("state", "task_id.state", "task_id.stage_id.name", "task_id.active", "archived_manually")
    def _compute_is_closed(self):
        for report in self:
            task = report.task_id
            stage_name = (task.stage_id.with_context(lang=None).name or "").strip().casefold()
            report.is_closed = bool(
                report.archived_manually or report.state == "billed"
                or (task and not task.active)
                or task.state == "1_done"
                or stage_name in ("abgeschlossen", "abgerechnet")
            )

    def action_archive_completed(self):
        self.check_access("write")
        for report in self:
            report._lock_customer_confirmation()
        for report in self:
            if report.state in ("draft", "returned", "awaiting_signature"):
                raise UserError(_("Ein offener Entwurf oder eine ausstehende Kundenunterschrift kann noch nicht archiviert werden."))
        self.write({"archived_manually": True})
        return {"type": "ir.actions.client", "tag": "reload"}

    def action_unarchive_manual(self):
        self.check_access("write")
        for report in self:
            report._lock_customer_confirmation()
        self.write({"archived_manually": False})
        # Automatic closure (billed or completed task) remains authoritative.
        return {"type": "ir.actions.client", "tag": "reload"}

    @api.model
    def action_open_service_project(self):
        if not self.env.user.has_group("nolte_stundenbericht.group_stundenbericht_user"):
            raise UserError(_("Sie sind nicht für den Stundenbericht freigeschaltet."))
        projects = self.env["project.project"]
        project = projects.search([("name", "=", "Aussendienst"), ("company_id", "=", self.env.company.id)],
                                  order="sequence, id", limit=1) or projects.search([
            ("name", "=", "Aussendienst"), ("company_id", "=", False)], order="sequence, id", limit=1)
        if not project:
            raise UserError(_("Das Projekt Aussendienst ist für Sie in diesem Unternehmen nicht verfügbar."))
        return {"type": "ir.actions.act_url", "url": "/odoo/project/%s/tasks" % project.id, "target": "self"}

    def action_open_mobile_report(self):
        self.ensure_one()
        self.check_access("read")
        if self.owner_user_id != self.env.user or self.state not in ("draft", "returned"):
            raise UserError(_("Nur eigene, bearbeitbare Berichte können in der App geöffnet werden."))
        if self.env.user not in (self.member_ids.employee_id | self.employee_assignment_ids.employee_id).mapped("user_id"):
            raise UserError(_("Bitte zuerst einen verantwortlichen Monteur in der Planung zuweisen."))
        return {"type": "ir.actions.act_url", "url": "/my/stundenbericht?task_id=%s&report_id=%s" % (self.task_id.id, self.id), "target": "self"}

    def action_open_service_task(self):
        self.ensure_one()
        self.check_access("read")
        if not self.task_id:
            raise UserError(_("Dieser Bericht ist keinem Einsatzauftrag zugeordnet."))
        self.task_id.check_access("read")
        return {"type": "ir.actions.act_window", "res_model": "project.task",
                "views": [(False, "form")], "res_id": self.task_id.id, "target": "current"}

    def action_submit_review(self):
        if any(self.mapped("correction_pending")):
            raise UserError(_("Die korrigierte Fassung muss zuerst erneut vom Kunden bestätigt werden."))
        self.filtered(lambda report: report.state in ("customer_confirmed", "internally_amended", "returned")).write({"state": "under_review"})

    def _customer_mail_identity(self, service_email=None):
        """Build the sender and reply address for customer-facing report mail."""
        self.ensure_one()
        self.check_access("read")
        service_email = service_email or self.company_id.email or self.company_id.partner_id.email
        company_address = email_normalize(service_email)
        if not company_address:
            raise UserError(_("Für Ihr Unternehmen ist keine gültige Service-E-Mail-Adresse hinterlegt."))
        # Read only the responsible user's work identity on this authorized
        # report; technicians need no additional HR or user-management rights.
        owner = self.owner_user_id.sudo()
        employee = self.member_ids.sudo().employee_id.filtered(
            lambda item: item.user_id == owner and item.company_id == self.company_id
        )[:1]
        name = employee.name or owner.name or self.company_id.name
        reply_address = email_normalize(employee.work_email) or email_normalize(owner.email) or company_address
        sender_address = company_address
        sender_domain = self.env["ir.config_parameter"].sudo().get_param(
            "nolte_stundenbericht.employee_sender_domain", ""
        ).strip().lower()
        if sender_domain and company_address.rsplit("@", 1)[-1] == sender_domain:
            # Work and contact emails can be self-edited. Require the company
            # address to match the report owner's administratively set login.
            login_address = email_normalize(owner.login)
            if reply_address.rsplit("@", 1)[-1] == sender_domain and reply_address == login_address:
                sender_address = reply_address
            else:
                sender_address = f"info@{sender_domain}"
        from_name = f"{name} | {self.company_id.name}" if name != self.company_id.name else name
        return {
            "email_from": formataddr((from_name, sender_address)),
            "reply_to": formataddr((name, reply_address)),
        }

    def _customer_email(self):
        self.ensure_one()
        contact = self.task_id.nolte_service_contact_id if self.task_id else self.env["res.partner"]
        return self.manual_contact_email or contact.email or self.partner_id.email or False

    def _action_complete_customer_email(self, purpose):
        self.ensure_one()
        self.check_access("write")
        return {
            "type": "ir.actions.act_window", "name": _("Kunden-E-Mail ergänzen"),
            "res_model": "nolte.service.report.email.wizard", "view_mode": "form", "target": "new",
            "context": {"default_report_id": self.id, "default_purpose": purpose,
                        "default_customer_email": self._customer_email()},
        }

    def action_send_customer_pdf(self):
        self.ensure_one()
        self.check_access("read")
        company_email = self.company_id.email or self.company_id.partner_id.email
        if not company_email:
            raise UserError(_("Für Ihr Unternehmen ist keine Service-E-Mail-Adresse hinterlegt."))
        if not self.customer_pdf_attachment_id and not self.env.user.has_group("nolte_stundenbericht.group_stundenbericht_approver"):
            raise UserError(_("Der Kundenbericht kann erst nach der Kundenbestätigung versendet werden."))
        recipient = self._customer_email()
        if not recipient:
            return self._action_complete_customer_email("pdf")
        # The standard Odoo composer uses contact tags for editable recipients.
        # Resolve only these authorized report addresses; sending must not
        # require granting technicians general contact-creation privileges.
        recipients = self.env["res.partner"].sudo()
        for address in (recipient, company_email):
            recipients |= recipients.find_or_create(address, assert_valid_email=True)

        identity = self._customer_mail_identity(company_email)
        attachment = self.customer_pdf_attachment_id
        if not attachment:
            pdf, _report_format = self.env["ir.actions.report"].sudo()._render_qweb_pdf(
                "nolte_stundenbericht.action_report_customer_service_report", self.ids
            )
            attachment = self.env["ir.attachment"].create({
                "name": "Kunden-Stundenbericht_%s.pdf" % self.name.replace("/", "-"),
                "datas": base64.b64encode(pdf),
                "mimetype": "application/pdf",
                "res_model": self._name,
                "res_id": self.id,
            })

        return {
            "type": "ir.actions.act_window",
            "name": _("Stundenbericht per E-Mail senden"),
            "res_model": "mail.compose.message",
            "view_mode": "form",
            "target": "new",
            "context": {
                "default_model": self._name,
                "default_res_ids": [self.id],
                "default_composition_mode": "comment",
                "default_subtype_xmlid": "mail.mt_comment",
                "default_partner_ids": [(6, 0, recipients.ids)],
                "default_email_from": identity["email_from"],
                "default_reply_to": identity["reply_to"],
                "default_notify_author": True,
                "default_notify_skip_followers": True,
                "default_subject": _("Stundenbericht %s") % self.name,
                "default_body": Markup(_("Guten Tag,<br/><br/>anbei erhalten Sie den Stundenbericht %(report)s.<br/><br/>Freundliche Grüße<br/>%(company)s")) % {"report": self.name, "company": self.company_id.name},
                "default_attachment_ids": [(6, 0, [attachment.id])],
            },
        }

    def customer_snapshot_for_pdf(self):
        self.ensure_one()
        if not self.customer_snapshot_payload:
            raise UserError(_("Für diesen Einsatzbericht existiert noch keine bestätigte Kundenfassung."))
        return json.loads(self.customer_snapshot_payload)

    def pdf_text(self, value):
        """Return safe HTML text that wkhtmltopdf renders with German characters."""
        encoded = str(escape(value or "")).translate(str.maketrans({
            "ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae",
            "Ö": "Oe", "Ü": "Ue", "ß": "ss",
        }))
        return Markup(encoded)

    def pdf_date(self, value):
        """Format ISO snapshot dates in German day-month-year notation."""
        if not value:
            return ""
        try:
            return fields.Date.to_date(value).strftime("%d.%m.%Y")
        except (TypeError, ValueError):
            return str(value)

    def preview_customer_snapshot(self):
        """Live snapshot used for the customer-PDF preview before signing."""
        self.ensure_one()
        partner = self.partner_id
        address = ", ".join(part for part in [
            partner.street,
            partner.street2,
            " ".join(part for part in [partner.zip, partner.city] if part),
            partner.country_id.name,
        ] if part) if partner else ", ".join(part for part in [
            self.manual_customer_street,
            " ".join(part for part in [self.manual_customer_zip, self.manual_customer_city] if part),
        ] if part)
        def time_text(segments):
            return ", ".join("%s-%s" % (item.start_time, item.end_time) for item in segments)

        def minutes(segments):
            total = 0
            for item in segments:
                try:
                    start_hour, start_minute = map(int, item.start_time.split(":"))
                    end_hour, end_minute = map(int, item.end_time.split(":"))
                except (AttributeError, ValueError):
                    continue
                value = (end_hour * 60 + end_minute) - (start_hour * 60 + start_minute)
                total += value if value >= 0 else value + 24 * 60
            return total

        def duration_text(value):
            return "%d:%02d h" % divmod(value, 60)

        time_rows = []
        total_work = total_outbound_travel = total_return_travel = total_breaks = 0
        total_outbound_km = total_return_km = total_overnights = 0.0
        for member in self.member_ids.sorted(lambda item: (item.service_date, item.employee_id.name)):
            segments = member.segment_ids.filtered(lambda item: not item.internal_only)
            outbound = segments.filtered(lambda item: item.segment_type == "outbound_travel")
            work = segments.filtered(lambda item: item.segment_type == "work")
            breaks = segments.filtered(lambda item: item.segment_type == "break")
            returned = segments.filtered(lambda item: item.segment_type == "return_travel")
            total_work += minutes(work)
            total_outbound_travel += minutes(outbound)
            total_return_travel += minutes(returned)
            total_breaks += minutes(breaks)
            outbound_km = sum(item.kilometers or 0.0 for item in outbound)
            return_km = sum(item.kilometers or 0.0 for item in returned)
            total_outbound_km += outbound_km
            total_return_km += return_km
            employee_assignment = self.employee_assignment_ids.filtered(lambda item: item.employee_id == member.employee_id)[:1]
            legacy_overnights = sum(self.member_ids.filtered(lambda item: item.employee_id == member.employee_id).mapped("overnight_count"))
            employee_overnights = employee_assignment.overnight_count if employee_assignment else legacy_overnights
            # Show the Einsatz-wide count only once per employee in the table.
            first_employee_day = not any(row["employeeId"] == member.employee_id.id for row in time_rows)
            shown_overnights = employee_overnights if first_employee_day else 0
            total_overnights += shown_overnights
            time_rows.append({
                "serviceDate": fields.Date.to_string(member.service_date),
                "employeeId": member.employee_id.id,
                "employeeName": member.employee_id.name,
                "outbound": time_text(outbound),
                "outboundDuration": duration_text(minutes(outbound)),
                "work": time_text(work),
                "workDuration": duration_text(minutes(work)),
                "breaks": time_text(breaks),
                "breakDuration": duration_text(minutes(breaks)),
                "return": time_text(returned),
                "returnDuration": duration_text(minutes(returned)),
                "outboundKilometers": outbound_km,
                "returnKilometers": return_km,
                "kilometers": outbound_km + return_km,
                "overnightCount": shown_overnights,
            })
        return {
            "version": 1,
            "report": {
                "number": self.name,
                "serviceDate": fields.Date.to_string(self.service_date),
                "customerId": partner.id or False,
                "customerName": partner.display_name or self.manual_customer_name or "",
                "customerAddress": address,
                "contactName": self.manual_contact_name or "",
                "contactPhone": self.manual_contact_phone or "",
                "contactEmail": self.manual_contact_email or "",
                "taskId": self.task_id.id or False,
                "taskName": self.task_id.display_name or "",
                "locationName": self.service_location_name or "",
                "location": self.service_location or "",
                "locationContactName": self.service_location_contact_name or "",
                "locationContactPhone": self.service_location_contact_phone or "",
                "machineNumber": self.machine_number or "",
                "machineType": self.machine_type or "",
                "overnightCount": sum(self.employee_assignment_ids.mapped("overnight_count")) or sum(self.member_ids.mapped("overnight_count")) or self.overnight_count,
                "note": self.public_note or "",
                "workDescription": self.work_description or "",
                "workResult": self.work_result or "",
            },
            "members": [{
                "employeeId": member.employee_id.id,
                "employeeName": member.employee_id.name,
                "overnightCount": member.overnight_count,
                "segments": [{
                    "type": segment.segment_type,
                    "start": segment.start_time,
                    "end": segment.end_time,
                    "kilometers": segment.kilometers,
                } for segment in member.segment_ids.filtered(lambda item: not item.internal_only)],
            } for member in self.member_ids],
            "employeeAssignments": [{
                "employeeId": assignment.employee_id.id,
                "employeeName": assignment.employee_id.name,
                "overnightCount": assignment.overnight_count,
            } for assignment in self.employee_assignment_ids],
            "memberNames": list(dict.fromkeys((self.employee_assignment_ids.employee_id | self.member_ids.employee_id).mapped("name"))),
            "timeRows": time_rows,
            "timeTotals": {
                "work": duration_text(total_work),
                "outboundTravel": duration_text(total_outbound_travel),
                "returnTravel": duration_text(total_return_travel),
                "breaks": duration_text(total_breaks),
                "outboundKilometers": total_outbound_km,
                "returnKilometers": total_return_km,
                "kilometers": total_outbound_km + total_return_km,
                "overnightCount": total_overnights,
            },
            "materials": [{"name": item.name, "quantity": item.quantity, "unit": item.unit or "", "note": item.note or ""} for item in self.material_ids if not item.source_sale_line_id or item.quantity > 0],
            "checklist": [{"name": item.name, "checked": item.checked, "note": item.note or ""} for item in self.checklist_ids.filtered(lambda item: item.visibility == "customer")],
        }

    def _create_sync_conflict(self, employee, conflict_type, description, conflict_date=None):
        self.ensure_one()
        conflict_date = conflict_date or self.service_date
        existing = self.conflict_ids.filtered(lambda item: item.employee_id == employee and item.conflict_date == conflict_date and item.conflict_type == conflict_type and item.state == "open")
        if not existing:
            self.env["nolte.service.report.conflict"].create({
                "report_id": self.id,
                "employee_id": employee.id,
                "conflict_date": conflict_date,
                "conflict_type": conflict_type,
                "description": description,
            })

    def _member_day_summary(self, member):
        active_segments = member.segment_ids.filtered(lambda item: item.segment_type != "break")
        if not active_segments:
            raise UserError(_("Für %s fehlen Arbeits- oder Fahrtzeitsegmente.") % member.employee_id.name)

        def to_minutes(value):
            hour, minute = map(int, value.split(":"))
            return hour * 60 + minute

        starts = [to_minutes(item.start_time) for item in active_segments]
        ends = [to_minutes(item.end_time) for item in active_segments]
        # A segment after midnight is treated as belonging to the same work day.
        if max(ends) < min(starts):
            ends = [value + 24 * 60 for value in ends]
        break_minutes = 0
        for segment in member.segment_ids.filtered(lambda item: item.segment_type == "break"):
            start, end = to_minutes(segment.start_time), to_minutes(segment.end_time)
            if end < start:
                end += 24 * 60
            break_minutes += max(0, end - start)

        def as_time(value):
            value %= 24 * 60
            return "%02d:%02d" % (value // 60, value % 60)

        return {"start_time": as_time(min(starts)), "end_time": as_time(max(ends)), "break_minutes": break_minutes}

    def _employee_day_members(self, employee, service_date=None):
        """Confirmed app report rows of one employee on the requested service day."""
        self.ensure_one()
        self._check_pending_day_corrections(employee, service_date or self.service_date)
        return self.env["nolte.service.report.member"].search([
            ("employee_id", "=", employee.id),
            ("service_date", "=", service_date or self.service_date),
            ("report_id.state", "in", ("customer_confirmed", "internally_amended", "under_review", "ready_to_bill", "billed")),
        ])

    def _check_pending_day_corrections(self, employee, service_date):
        pending = self.env["nolte.service.report.member"].sudo().search([
            ("employee_id", "=", employee.id), ("service_date", "=", service_date),
            ("segment_ids", "!=", False), ("report_id.correction_pending", "=", True),
        ], limit=1)
        if pending:
            raise UserError(_("Für %(employee)s am %(date)s ist %(report)s zur Korrektur offen. Bitte diese Fassung zuerst erneut bestätigen; gemeinsame Tageswerte werden bis dahin nicht neu übertragen oder abgerechnet.") % {
                "employee": employee.name, "date": fields.Date.to_string(service_date), "report": pending.report_id.name,
            })

    def _members_day_summary(self, members):
        """Produce one daily source line without counting gaps between jobs as work.

        The legacy expense module has one line per employee/day.  We preserve
        that contract and store explicit pauses plus gaps between assignments as
        break minutes, so its existing work-hour calculation remains correct.
        """
        intervals = []
        for member in members:
            for segment in member.segment_ids.filtered(lambda item: item.segment_type != "break"):
                start_h, start_m = map(int, segment.start_time.split(":"))
                end_h, end_m = map(int, segment.end_time.split(":"))
                start, end = start_h * 60 + start_m, end_h * 60 + end_m
                if end <= start:
                    end += 24 * 60
                intervals.append((start, end))
        if not intervals:
            raise UserError(_("Für %s fehlen Arbeits- oder Fahrtzeitsegmente.") % members[:1].employee_id.name)
        intervals.sort()
        merged = []
        for start, end in intervals:
            if not merged or start > merged[-1][1]:
                merged.append([start, end])
            else:
                merged[-1][1] = max(merged[-1][1], end)
        first, last = merged[0][0], merged[-1][1]
        # Subtract the union of explicit pauses from active time. Pauses in
        # existing gaps or outside the day's span must not be counted twice.
        pauses = []
        for segment in members.mapped("segment_ids").filtered(lambda item: item.segment_type == "break"):
            start_h, start_m = map(int, segment.start_time.split(":"))
            end_h, end_m = map(int, segment.end_time.split(":"))
            start, end = start_h * 60 + start_m, end_h * 60 + end_m
            if end < start:
                end += 24 * 60
            for offset in (-1440, 0, 1440):
                clipped_start, clipped_end = max(first, start + offset), min(last, end + offset)
                if clipped_start < clipped_end:
                    pauses.append((clipped_start, clipped_end))
        merged_pauses = []
        for start, end in sorted(pauses):
            if not merged_pauses or start > merged_pauses[-1][1]:
                merged_pauses.append([start, end])
            else:
                merged_pauses[-1][1] = max(merged_pauses[-1][1], end)
        paused_active_minutes = sum(
            max(0, min(end, pause_end) - max(start, pause_start))
            for start, end in merged
            for pause_start, pause_end in merged_pauses
        )
        active_minutes = sum(end - start for start, end in merged) - paused_active_minutes
        return {
            "start_time": "%02d:%02d" % ((first // 60) % 24, first % 60),
            "end_time": "%02d:%02d" % ((last // 60) % 24, last % 60),
            "break_minutes": max(0, last - first - active_minutes),
        }

    def _members_attendance_intervals(self, members):
        """Return merged active intervals for one employee/day in local minutes."""
        intervals = []
        for member in members:
            for segment in member.segment_ids.filtered(lambda item: item.segment_type != "break"):
                start_h, start_m = map(int, segment.start_time.split(":"))
                end_h, end_m = map(int, segment.end_time.split(":"))
                start, end = start_h * 60 + start_m, end_h * 60 + end_m
                if end <= start:
                    end += 24 * 60
                intervals.append((start, end))
        intervals.sort()
        merged = []
        for start, end in intervals:
            if not merged or start > merged[-1][1]:
                merged.append([start, end])
            else:
                merged[-1][1] = max(merged[-1][1], end)
        return merged

    def action_sync_attendance(self):
        """Create technical attendance entries while protecting manual/kiosk data."""
        self.check_access("write")
        Attendance = self.env["hr.attendance"].sudo()
        valid_states = ("customer_confirmed", "internally_amended", "under_review", "ready_to_bill", "billed")
        for original_report in self:
            report = original_report.sudo()
            if report.state not in valid_states:
                raise UserError(_("Nur bestätigte Einsatzberichte können an die Anwesenheit übergeben werden."))
            for member in report.member_ids:
                day_members = report._employee_day_members(member.employee_id, member.service_date)
                intervals = report._members_attendance_intervals(day_members)
                if not intervals:
                    raise UserError(_("Für %s fehlen Arbeits- oder Fahrtzeitsegmente.") % member.employee_id.name)
                controlled = day_members.mapped("attendance_ids")
                timezone = ZoneInfo(member.employee_id._get_tz() or "UTC")
                values = []
                for start, end in intervals:
                    start_local = datetime.combine(member.service_date, datetime.min.time()) + timedelta(minutes=start)
                    end_local = datetime.combine(member.service_date, datetime.min.time()) + timedelta(minutes=end)
                    check_in = start_local.replace(tzinfo=timezone).astimezone(ZoneInfo("UTC")).replace(tzinfo=None)
                    check_out = end_local.replace(tzinfo=timezone).astimezone(ZoneInfo("UTC")).replace(tzinfo=None)
                    overlap = Attendance.search([
                        ("employee_id", "=", member.employee_id.id),
                        ("check_in", "<", check_out),
                        "|", ("check_out", "=", False), ("check_out", ">", check_in),
                    ]) - controlled
                    if overlap:
                        raise UserError(_(
                            "Für %s existiert im Zeitraum %s–%s bereits eine manuell oder per Kiosk erfasste Anwesenheit. Diese wird nicht überschrieben."
                        ) % (member.employee_id.name, start_local.strftime("%H:%M"), end_local.strftime("%H:%M")))
                    values.append({"employee_id": member.employee_id.id, "check_in": check_in, "check_out": check_out, "in_mode": "technical", "out_mode": "technical"})
                controlled.unlink()
                created = Attendance.create(values)
                day_members.write({"attendance_ids": [(6, 0, created.ids)]})
                day_members.mapped("report_id").write({
                    "attendance_sync_state": "synchronized",
                    "attendance_sync_message": _("Anwesenheitszeiten aus dem Stundenbericht synchronisiert."),
                })
            report.message_post(body=_("Zeiten an die Odoo-Anwesenheit übergeben."))
        return True

    @api.depends("country_rate_key", "service_date")
    def _compute_bmf_rate_selection(self):
        rates = self.env["nolte.bmf.rate"]
        for report in self:
            day = report.service_date or fields.Date.context_today(report)
            report.bmf_rate_year = day.year
            try:
                key = report._expense_bmf_key(day)
            except UserError:
                # Keep unknown legacy keys intact; never silently choose DE
                # or a rate from a different year when a catalogue is missing.
                report.bmf_rate_id = False
                continue
            report.bmf_rate_id = rates.search([
                ("year", "=", day.year), ("rate_key", "=", key), ("active", "=", True),
            ], limit=1)

    def _inverse_bmf_rate_selection(self):
        for report in self:
            rate = report.bmf_rate_id
            day = report.service_date or fields.Date.context_today(report)
            if not rate or not rate.active or rate.year != day.year:
                raise UserError(_("Bitte einen aktiven BMF-Tarif für das Einsatzjahr %s auswählen.") % day.year)
            report.country_rate_key = rate.rate_key

    def _expense_bmf_key(self, service_date):
        """Resolve the selected central BMF key for the actual service year.

        Older mobile drafts contain ISO country codes rather than BMF keys.
        Resolve those only when the country has an unambiguous general rate.
        Never guess a city rate or fall back to Germany.
        """
        self.ensure_one()
        key = (self.country_rate_key or "").strip()
        rates = self.env["nolte.bmf.rate"].search([
            ("year", "=", service_date.year), ("active", "=", True),
        ])
        exact = rates.filtered(lambda rate: rate.rate_key == key)
        if len(exact) == 1:
            return exact.rate_key
        def normalized(value):
            return "".join(char for char in unicodedata.normalize("NFKD", value or "").casefold() if char.isalnum())
        country = self.env["res.country"].with_context(lang="de_DE").search([("code", "=", key.upper())], limit=1) if len(key) == 2 else self.env["res.country"]
        if country:
            names = {normalized(country.name), normalized(country.with_context(lang="en_US").name)}
            general = rates.filtered(lambda rate: normalized(rate.country_name) in names
                and normalized(rate.location_name) in ("", "imubrigen"))
            if len(general) == 1:
                return general.rate_key
        raise UserError(_("Für das Einsatzland %(key)s fehlt ein eindeutiger aktiver Tarif für %(year)s. Bitte den passenden Eintrag aus der Länderauswahl wählen.") % {"key": key or "-", "year": service_date.year})

    def action_sync_spesenbericht(self):
        """Create/update the existing work report and distribute it safely.

        The method runs only after a customer confirmation. It deliberately
        checks the target monthly line before using the established
        ``action_distribute`` flow, so that neither manual data nor CSV data
        can be silently replaced.
        """
        self.check_access("write")
        for original_report in self:
            report = original_report.sudo()
            if report.state not in ("customer_confirmed", "internally_amended", "under_review"):
                raise UserError(_("Nur bestätigte Einsatzberichte können an den Spesenbericht übergeben werden."))
            report.conflict_ids.filtered(lambda item: item.state == "open").write({"state": "resolved"})
            report.write({"spesen_sync_state": "pending", "spesen_sync_message": False})
            conflicts = False
            day_groups = {}
            for member in report.member_ids:
                employee = member.employee_id
                service_date = member.service_date
                key = (employee.id, service_date)
                if key in day_groups:
                    continue
                day_members = report._employee_day_members(employee, service_date)
                group = day_groups[key] = {
                    "employee": employee,
                    "service_date": service_date,
                    "members": day_members,
                }
                try:
                    group["summary"] = report._members_day_summary(day_members)
                    country_keys = {item._expense_bmf_key(service_date) for item in day_members.mapped("report_id")}
                    if len(country_keys) != 1:
                        raise UserError(_("Für diesen Mitarbeiter sind am selben Tag unterschiedliche BMF-Länder/Tarife erfasst. Bitte den Tag im Spesenbericht prüfen."))
                    group["country"] = next(iter(country_keys))
                except UserError as error:
                    report._create_sync_conflict(employee, "manual_entry", str(error), service_date)
                    conflicts = True
                    continue
                target_month = service_date.replace(day=1)
                monthly_report = report.env["nolte.expense.report"].search([
                    ("employee_id", "=", employee.id), ("month", "=", target_month),
                ], limit=1)
                if monthly_report and monthly_report.state not in ("draft", "rejected"):
                    report._create_sync_conflict(employee, "locked_month", _("Der Monatsbericht %s ist bereits gesperrt.") % monthly_report.display_name, service_date)
                    conflicts = True
                    continue
                if monthly_report:
                    daily_line = monthly_report.line_ids.filtered(lambda item: item.date == service_date)[:1]
                    if daily_line and daily_line.country and not daily_line.travel_type_automatic and daily_line.country != group["country"]:
                        report._create_sync_conflict(employee, "manual_entry", _("Das manuell eingetragene BMF-Land im Spesenbericht weicht vom Stundenbericht ab und wurde nicht überschrieben."), service_date)
                        conflicts = True
                    if daily_line and daily_line.absence_hours:
                        report._create_sync_conflict(employee, "absence", _("Für diesen Tag ist eine Abwesenheit eingetragen."), service_date)
                        conflicts = True
                    elif daily_line and daily_line.work_report_line_id and daily_line.work_report_line_id not in day_members.mapped("work_report_line_id"):
                        report._create_sync_conflict(employee, "csv_duplicate", _("Für diesen Tag existiert bereits eine andere importierte Stundenquelle."), service_date)
                        conflicts = True
                    elif daily_line and not daily_line.work_report_line_id and (daily_line.travel_sequence_key or daily_line.customer or daily_line.start_time or daily_line.end_time or daily_line.break_minutes):
                        report._create_sync_conflict(employee, "manual_entry", _("Für diesen Tag existieren bereits CSV- oder manuell gepflegte Spesendaten. Bitte den Tag im Spesenbericht prüfen."), service_date)
                        conflicts = True
            if conflicts:
                report.write({"spesen_sync_state": "conflict", "spesen_sync_message": _("Die Übergabe wurde wegen Prüfkonflikten nicht ausgeführt.")})
                continue

            customer = report.partner_id.display_name or report.task_id.display_name or report.name
            daily_work_reports = {}
            work_reports = report.env["nolte.work.report"]
            for group in day_groups.values():
                employee = group["employee"]
                service_date = group["service_date"]
                day_members = group["members"]
                work_line = day_members.mapped("work_report_line_id")[:1]
                if work_line and work_line.work_report_id.report_date != service_date:
                    # Older multiday syncs may have linked every day to the
                    # report's first date. Rebuild those links on the correct
                    # per-day source report rather than moving that old line.
                    work_line = self.env["nolte.work.report.line"]
                work_report = work_line.work_report_id if work_line else self.env["nolte.work.report"]
                if not work_report and report.work_report_id and report.work_report_id.report_date == service_date:
                    work_report = report.work_report_id
                if not work_report:
                    work_report = daily_work_reports.get(service_date)
                if not work_report:
                    work_report = report.env["nolte.work.report"].create({
                        "report_date": service_date,
                        "customer": customer,
                        "company_id": report.company_id.id,
                    })
                daily_work_reports.setdefault(service_date, work_report)
                work_reports |= work_report
                day_customers = ", ".join(dict.fromkeys(
                    (item.report_id.partner_id.display_name or item.report_id.task_id.display_name or item.report_id.name)
                    for item in day_members
                ))
                values = {
                    "employee_id": employee.id,
                    "description": day_customers,
                    **group["summary"],
                }
                if work_line:
                    work_line.write(values)
                else:
                    work_line = report.env["nolte.work.report.line"].create({"work_report_id": work_report.id, **values})
                day_members.write({"work_report_line_id": work_line.id})
                if service_date == report.service_date:
                    report.work_report_id = work_report
            work_reports.action_distribute()
            for group in day_groups.values():
                employee = group["employee"]
                service_date = group["service_date"]
                day_members = group["members"]
                monthly_report = report.env["nolte.expense.report"].search([
                    ("employee_id", "=", employee.id), ("month", "=", service_date.replace(day=1)),
                ], limit=1)
                work_line = day_members.mapped("work_report_line_id")[:1]
                expense_line = monthly_report.line_ids.filtered(lambda item: item.work_report_line_id == work_line)[:1]
                if expense_line:
                    expense_line.write({"country": group["country"]})
                day_members.write({"expense_report_line_id": expense_line.id})
            report.write({"spesen_sync_state": "synchronized", "spesen_sync_message": _("An den Spesenbericht übergeben."), "server_revision": report.server_revision + 1})
            report.message_post(body=_("Zeiten an den bestehenden Spesenbericht übergeben."))
        return True

    def _discardable_empty_time_members(self):
        """Only unsigned, unlinked draft placeholders are safe to discard."""
        def _has_protected_data(member):
            # Workers need not read sales/expense records to preserve their links.
            member = member.sudo()
            return bool(member.segment_ids or member.overnight_count or member.work_report_line_id
                or member.expense_report_line_id or member.attendance_ids or member.billing_sale_line_ids
                or member.billing_preview or member.billing_state != "pending")

        result = self.env["nolte.service.report.member"]
        for report in self:
            if (report.state != "draft" or report.is_closed or report.customer_snapshot_payload
                    or report.customer_pdf_attachment_id or report.customer_signature):
                continue
            result |= report.member_ids.filtered(lambda item: not _has_protected_data(item))
        return result

    def _discard_empty_planning_days(self):
        self.check_access("write")
        empty = self._discardable_empty_time_members()
        if empty:
            # Legacy reports may store the technician only on a placeholder day.
            # Preserve that assignment before removing the unused time row.
            for report in empty.report_id:
                for employee in empty.filtered(lambda item: item.report_id == report).employee_id - report.employee_assignment_ids.employee_id:
                    self.env["nolte.service.report.employee"].create({
                        "report_id": report.id, "employee_id": employee.id,
                    })
            _logger.info("Removing empty unsigned/unlinked service day placeholders: %s", empty.ids)
            count = len(empty)
            empty.sudo().unlink()
            return count
        return 0

    def _billing_time_members(self):
        """Ignore empty extra days only when this employee has times in the same report."""
        members = self.env["nolte.service.report.member"]
        for report in self:
            recorded = report.member_ids.filtered("segment_ids")
            for member in recorded:
                report._check_pending_day_corrections(member.employee_id, member.service_date)
            employees = recorded.employee_id
            members |= recorded | report.member_ids.filtered(lambda item: item.employee_id not in employees)
        return members

    def _check_billing_day_scope(self):
        """Serialize employee-day billing and require a complete day selection."""
        members = self.sudo()._billing_time_members()
        employee_ids = sorted(set(members.employee_id.ids))
        if employee_ids:
            self.env.cr.execute("SELECT id FROM hr_employee WHERE id IN %s ORDER BY id FOR UPDATE", [tuple(employee_ids)])
        for member in members:
            others = self.env["nolte.service.report.member"].sudo().search([
                ("employee_id", "=", member.employee_id.id), ("service_date", "=", member.service_date),
                ("report_id.company_id", "=", member.report_id.company_id.id),
                ("report_id", "not in", self.ids), ("segment_ids", "!=", False),
            ])
            if others:
                raise UserError(_("Für %(employee)s gibt es am %(day)s weitere Berichte. Bitte alle Berichte dieses Tages gemeinsam prüfen und über ‚Maschinenberichte gemeinsam abrechnen‘ freigeben. Bereits übertragene Berichte oder verschiedene Kunden müssen zuerst im Büro abgeglichen werden.") % {
                    "employee": member.employee_id.name, "day": member.service_date.strftime("%d.%m.%Y"),
                })

    def action_compute_billing_preview(self):
        """Calculate billable quantities without creating sales-order lines."""
        self.check_access("write")
        from odoo.addons.nolte_overtime_billing.services.time_allocation import allocate_with_pauses

        self._check_billing_day_scope()
        if len(self) > 1:
            previews = self._combined_billing_previews()
            for member in self.sudo().member_ids:
                member.write({"billing_preview": previews[str(member.id)], "billing_state": "preview"})
            return True
        for original_report in self:
            report = original_report.sudo()
            if report.state not in ("customer_confirmed", "internally_amended", "under_review", "ready_to_bill"):
                raise UserError(_("Eine Abrechnungsvorschau setzt eine Kundenbestätigung voraus."))
            time_members = report._billing_time_members()
            (report.member_ids - time_members).write({
                "billing_preview": {}, "billing_state": "preview",
            })
            for member in time_members:
                intervals, pauses = [], []
                total_kilometers = 0.0
                for segment in member.segment_ids:
                    start = datetime.combine(member.service_date, datetime.strptime(segment.start_time, "%H:%M").time())
                    end = datetime.combine(member.service_date, datetime.strptime(segment.end_time, "%H:%M").time())
                    if end < start:
                        end += timedelta(days=1)
                    if segment.segment_type == "break":
                        pauses.append((start, end))
                    else:
                        kind = "work" if segment.segment_type == "work" else "travel"
                        intervals.append((start, end, kind))
                        if segment.segment_type in ("outbound_travel", "return_travel"):
                            total_kilometers += segment.kilometers
                if not intervals:
                    raise UserError(_("Für %s fehlen abrechenbare Zeitsegmente.") % member.employee_id.name)
                allocation = allocate_with_pauses(intervals, pauses)
                employee_members = time_members.filtered(lambda item: item.employee_id == member.employee_id).sorted(lambda item: (item.service_date, item.id))
                assignment = report.employee_assignment_ids.filtered(lambda item: item.employee_id == member.employee_id)[:1]
                overnight_total = assignment.overnight_count if assignment else sum(report.member_ids.filtered(lambda item: item.employee_id == member.employee_id).mapped("overnight_count"))
                overnight_quantity = float(overnight_total or 0) if member == employee_members[:1] else 0.0
                member.write({
                    "billing_preview": {**allocation, "kilometers": total_kilometers, "overnights": overnight_quantity, "allowance_days": 1.0},
                    "billing_state": "preview",
                })
            report.write({"server_revision": report.server_revision + 1})
            report.message_post(body=_("Abrechnungsvorschau aus Arbeits- und Fahrtsegmenten berechnet."))
        return True

    def _sale_order_service_note(self):
        """Compact customer-facing service details, without internal work text."""
        self.ensure_one()
        technicians = list(dict.fromkeys((self.employee_assignment_ids.employee_id | self.member_ids.employee_id).mapped("name")))
        dates = sorted(date for date in self._billing_time_members().mapped("service_date") if date)
        if not dates and self.service_date:
            dates = [self.service_date]
        date_text = dates[0].strftime("%d.%m.%Y") if dates else "-"
        if dates and dates[-1] != dates[0]:
            date_text += "–%s" % dates[-1].strftime("%d.%m.%Y")
        location_name = self.service_location_name or self.task_id.nolte_service_location_name or ""
        location_address = self.service_location or self.task_id.nolte_service_location or ""
        location_text = ", ".join(filter(None, [location_name.strip(), location_address.strip()]))
        return "\n".join([
            "Service Techniker: %s" % (", ".join(technicians) or "-"),
            "Maschinen Nr.: %s" % (self.machine_number or "-"),
            "Maschinen Typ: %s" % (self.machine_type or "-"),
            "Zeitraum: %s" % date_text,
        ] + (["Einsatzort: %s" % location_text] if location_text else []))

    def _ensure_sale_order(self, partner=None):
        """Return the report's quotation, creating it at most once per report."""
        self.ensure_one()
        self.flush_recordset(["sale_order_id"])
        self.env.cr.execute(
            "SELECT id FROM nolte_service_report WHERE id = %s FOR UPDATE",
            [self.id],
        )
        self.invalidate_recordset(["sale_order_id"])
        if self.sale_order_id:
            return self.sale_order_id

        partner = (partner or self.partner_id).commercial_partner_id
        if not partner or not partner.active:
            raise UserError(_("Für die Verkaufsübergabe muss ein aktiver Odoo-Kunde hinterlegt sein."))
        if partner.company_id and partner.company_id != self.company_id:
            raise UserError(_("Der gewählte Kunde gehört zu einem anderen Unternehmen."))
        order = self.env["sale.order"].create({
            "partner_id": partner.id,
            "company_id": self.company_id.id,
            "origin": self.name,
            "client_order_ref": self.name,
        })
        self.env["sale.order.line"].create({
            "order_id": order.id,
            "display_type": "line_note",
            "name": self._sale_order_service_note(),
            "sequence": 1,
        })
        self.write({"sale_order_id": order.id})
        self.message_post(body=_("Angebotsentwurf %(order)s für %(customer)s erstellt und verknüpft.") % {
            "order": order.name,
            "customer": partner.display_name,
        })
        return order

    def _check_sale_order_transfer_target(self, lock=False, allow_locked=False):
        """Allow quotations and confirmed orders, preserving explicit locks."""
        self.ensure_one()
        order = self.sale_order_id
        if not order:
            return
        if lock:
            order.flush_recordset(["state", "locked", "company_id", "partner_id"])
            self.env.cr.execute("SELECT id FROM sale_order WHERE id = %s FOR UPDATE", [order.id])
            order.invalidate_recordset(["state", "locked", "company_id", "partner_id"])
        if order.company_id != self.company_id:
            raise UserError(_("Der Verkaufsauftrag gehört zu einem anderen Unternehmen."))
        if self.partner_id and order.partner_id.commercial_partner_id != self.partner_id.commercial_partner_id:
            raise UserError(_("Der Verkaufsauftrag gehört zu einem anderen Kunden als der Stundenbericht."))
        if order.state not in ("draft", "sent", "sale"):
            raise UserError(_("Bitte ein Angebot oder einen bestätigten Verkaufsauftrag zuordnen. Stornierte Aufträge können nicht ergänzt werden."))
        if order.locked and not allow_locked:
            raise UserError(_("Der Verkaufsauftrag ist gesperrt. Bitte zuerst im Verkauf über „Entsperren“ freigeben und anschließend die Übertragung erneut starten."))

    @contextmanager
    def _temporarily_unlocked_sale_order(self):
        """Unlock only for approved transfer and restore the original lock."""
        self.ensure_one()
        with self.env.cr.savepoint():
            self.flush_recordset(["state", "sale_order_id"])
            self.env.cr.execute("SELECT id FROM nolte_service_report WHERE id = %s FOR UPDATE", [self.id])
            self.invalidate_recordset(["state", "sale_order_id"])
            # A retry must not unlock or change an already transferred order.
            if self.state == "ready_to_bill" or (self.member_ids and all(member.billing_state == "transferred" for member in self.member_ids)):
                yield
                return
            self._check_sale_order_transfer_target(lock=True, allow_locked=True)
            order = self.sale_order_id
            was_locked = bool(order and order.locked)
            if was_locked:
                # The following transfer uses controlled elevation, but native
                # unlocking must remain subject to the actual user's rights.
                order.check_access("write")
                order.action_unlock()
            try:
                yield
            finally:
                if was_locked:
                    order.action_lock()

    def _transfer_material(self, recovery=False):
        self.ensure_one()
        order = self.sale_order_id
        self._check_sale_order_transfer_target(lock=True)
        if recovery and (order.state not in ("draft", "sent") or order.invoice_ids):
            raise UserError(_("Material kann nur in einem unverrechneten Angebotsentwurf nachgetragen werden."))
        pending = self.material_ids.filtered(lambda item: not item.sale_line_id)
        if recovery and pending.filtered(lambda item: not item.source_sale_line_id).product_id & order.order_line.product_id:
            raise UserError(_("Ein nachzutragender Artikel steht bereits im Angebot. Bitte die Positionen vor einer Übernahme prüfen."))
        lines = self.env["sale.order.line"].with_company(self.company_id)
        self._check_material_consumption_complete()
        for item in pending:
            if item.source_sale_line_id:
                if item.source_sale_line_id.order_id != order:
                    raise UserError(_("Die Materialzuordnung gehört zu einem anderen Auftrag."))
                item.sale_line_id = item.source_sale_line_id
                continue
            product = item.product_id
            if not product or not product.active or not product.sale_ok or (product.company_id and product.company_id != self.company_id):
                raise UserError(_("Bitte für „%s“ im Material des Stundenberichts einen gültigen Verkaufsartikel hinterlegen.") % item.name)
            if item.quantity <= 0:
                raise UserError(_("Die Materialmenge für „%s“ muss größer als null sein.") % item.name)
            line = lines.create({
                "order_id": order.id, "product_id": product.id,
                "product_uom_qty": item.quantity, "sequence": 95,
            })
            if item.note:
                line.name = f"{line.name}\n{item.note}"
            item.sale_line_id = line
        return len(pending)

    def action_transfer_missing_material(self):
        self.ensure_one()
        self.check_access("write")
        if not self.env.su and not self.env.user.has_group("nolte_stundenbericht.group_stundenbericht_approver"):
            raise AccessError(_("Nur Stundenbericht-Prüfer dürfen Material an Verkauf übergeben."))
        with self._temporarily_unlocked_sale_order():
            if self.state != "ready_to_bill" or not self.sale_order_id:
                raise UserError(_("Material kann erst nach der Verkaufsübergabe nachgetragen werden."))
            self.sale_order_id.check_access("write")
            report = self.sudo()
            count = report._transfer_material(recovery=True)
            if count:
                report.message_post(body=_("%s Materialposition(en) an das Angebot übergeben.") % count)
        return True

    def action_approve_billing(self, approved_quantities=None):
        """Create sale lines only after an explicit office approval.

        ``approved_quantities`` is keyed by member id (with legacy employee-id
        fallback). Missing values retain
        the calculated preview; a zero explicitly suppresses that billable
        quantity while keeping the raw internal time intact.
        """
        self.check_access("write")
        if not self.env.su and not self.env.user.has_group("nolte_stundenbericht.group_stundenbericht_approver"):
            raise AccessError(_("Nur Stundenbericht-Prüfer dürfen die Abrechnung an Verkauf übergeben."))
        pending = self.filtered(lambda report: report.state != "ready_to_bill")
        if pending:
            pending._check_billing_day_scope()
            pending.flush_recordset()
            self.env.cr.execute("SELECT id FROM nolte_service_report WHERE id IN %s ORDER BY id FOR UPDATE", [tuple(sorted(pending.ids))])
            pending.invalidate_recordset()
            if len(pending) == 1:
                pending.action_compute_billing_preview()
            if len(pending) > 1:
                pending._check_combined_billing_reports()
                previews = pending._combined_billing_previews()
                for member in pending.sudo().member_ids:
                    member.write({"billing_preview": previews[str(member.id)], "billing_state": "preview"})
        approved_quantities = approved_quantities or {}
        allowances = {}
        for member in pending.sudo()._billing_time_members():
            overrides = approved_quantities.get(str(member.id), approved_quantities.get(member.id))
            if overrides is None:
                overrides = approved_quantities.get(str(member.employee_id.id), approved_quantities.get(member.employee_id.id, {}))
            quantity = float(overrides.get("allowance_days", (member.billing_preview or {}).get("allowance_days", 0)))
            key = (member.employee_id.id, member.service_date)
            allowances[key] = allowances.get(key, 0) + quantity
            if not math.isfinite(quantity) or quantity not in (0, 1) or allowances[key] > 1:
                raise UserError(_("Pro Mitarbeiter und Tag darf die Auslöse höchstens einmal freigegeben werden."))
        product_keys = {
            "work_normal": "nolte_overtime_billing.product_work_id",
            "work_ot30": "nolte_overtime_billing.product_work_ot30_id",
            "work_ot50": "nolte_overtime_billing.product_work_ot50_id",
            "travel_normal": "nolte_overtime_billing.product_travel_id",
            "travel_ot30": "nolte_overtime_billing.product_travel_ot30_id",
            "travel_ot50": "nolte_overtime_billing.product_travel_ot50_id",
            "kilometers": "nolte_overtime_billing.product_km_id",
            "overnights": "nolte_overtime_billing.product_overnight_id",
            "allowance_days": "nolte_overtime_billing.product_allowance_id",
        }
        labels = {
            "work_normal": _("Arbeitszeit"), "work_ot30": _("Arbeitszeit Überstunden 30 %"),
            "work_ot50": _("Arbeitszeit Überstunden 50 %"), "travel_normal": _("Fahrtzeit"),
            "travel_ot30": _("Fahrtzeit Überstunden 30 %"), "travel_ot50": _("Fahrtzeit Überstunden 50 %"),
            "kilometers": _("Kilometer"), "overnights": _("Übernachtung"),
            "allowance_days": _("Auslöse pro Tag"),
        }
        for original_report in self:
            with original_report._temporarily_unlocked_sale_order():
                report = original_report.sudo()
                report.flush_recordset(["state", "sale_order_id"])
                report.env.cr.execute(
                    "SELECT id FROM nolte_service_report WHERE id = %s FOR UPDATE",
                    [report.id],
                )
                report.invalidate_recordset(["state", "sale_order_id"])
                if report.state == "ready_to_bill" or (report.member_ids and all(member.billing_state == "transferred" for member in report.member_ids)):
                    continue
                if report.state != "under_review":
                    raise UserError(_("Die Abrechnung kann erst nach der Büroprüfung freigegeben werden."))
                report._check_sale_order_transfer_target(lock=True)
                report._ensure_sale_order()
                existing_note_lines = report.sale_order_id.order_line.filtered(
                    lambda line: line.display_type == "line_note"
                )
                service_note = report._sale_order_service_note()
                legacy_note = existing_note_lines.filtered(
                    lambda line: (line.name or "").split("\n", 1)[0] == "Stundenbericht: %s" % report.name
                )[:1]
                if legacy_note:
                    legacy_note.write({"name": service_note})
                if not any(line.name == service_note for line in existing_note_lines):
                    report.env["sale.order.line"].create({
                        "order_id": report.sale_order_id.id,
                        "display_type": "line_note",
                        "name": service_note,
                        "sequence": 2,
                    })
                if any(member.billing_state != "preview" for member in report.member_ids):
                    raise UserError(_("Für alle Mitarbeiter muss zuerst eine Abrechnungsvorschau vorliegen."))
                parameters = report.env["ir.config_parameter"].sudo()
                products = {}
                for key, parameter in product_keys.items():
                    value = parameters.get_param(parameter) or ""
                    product = report.env["product.product"].browse(int(value)) if value.isdigit() else report.env["product.product"]
                    if key not in ("kilometers", "overnights") and not product:
                        raise UserError(_("Für %s ist im Überstundenmodul kein Abrechnungsprodukt konfiguriert.") % labels[key])
                    products[key] = product
                approved_by_employee = {}
                members_by_employee = {}
                for member in report._billing_time_members():
                    preview = member.billing_preview or {}
                    source = {
                        "work_normal": (preview.get("work") or {}).get("normal", 0.0),
                        "work_ot30": (preview.get("work") or {}).get("ot30", 0.0),
                        "work_ot50": (preview.get("work") or {}).get("ot50", 0.0),
                        "travel_normal": (preview.get("travel") or {}).get("normal", 0.0),
                        "travel_ot30": (preview.get("travel") or {}).get("ot30", 0.0),
                        "travel_ot50": (preview.get("travel") or {}).get("ot50", 0.0),
                        "kilometers": preview.get("kilometers", 0.0),
                        "overnights": preview.get("overnights", 0.0),
                        "allowance_days": preview.get("allowance_days", 1.0),
                    }
                    overrides = approved_quantities.get(str(member.id), approved_quantities.get(member.id))
                    if overrides is None:
                        overrides = approved_quantities.get(str(member.employee_id.id), approved_quantities.get(member.employee_id.id, {}))
                    approved = {}
                    for key, calculated in source.items():
                        quantity = float(overrides[key]) if key in overrides else float(calculated)
                        limit = 1.0 if key == "allowance_days" and len(pending) > 1 else float(calculated)
                        if not math.isfinite(quantity) or quantity < 0 or quantity > limit + 1e-6:
                            raise UserError(_("Die freigegebene Menge für %s ist ungültig.") % labels[key])
                        approved[key] = quantity
                    employee_id = member.employee_id.id
                    if employee_id not in approved_by_employee:
                        approved_by_employee[employee_id] = {key: 0.0 for key in product_keys}
                        members_by_employee[employee_id] = report.env["nolte.service.report.member"]
                    members_by_employee[employee_id] |= member
                    for key, quantity in approved.items():
                        approved_by_employee[employee_id][key] += quantity
                    member.billing_approved = approved

                for employee_id, approved in approved_by_employee.items():
                    employee_members = members_by_employee[employee_id].sorted("service_date")
                    employee = employee_members[0].employee_id
                    created_lines = report.env["sale.order.line"]
                    for sequence, key in enumerate(product_keys, start=10):
                        product = products[key]
                        quantity = approved[key]
                        if not product or quantity <= 1e-6:
                            continue
                        line = report.env["sale.order.line"].new({
                            "order_id": report.sale_order_id.id,
                            "product_id": product.id,
                            "product_uom_qty": quantity,
                        })
                        if hasattr(line, "_onchange_product_id"):
                            line._onchange_product_id()
                        if hasattr(line, "_onchange_product_uom_qty"):
                            line._onchange_product_uom_qty()
                        line.product_uom_qty = quantity
                        detail = employee.name
                        if key == "allowance_days":
                            service_dates = sorted(set(employee_members.filtered(
                                lambda item: (item.billing_approved or {}).get("allowance_days", 0) > 0
                            ).mapped("service_date")))
                            date_text = ", ".join(day.strftime("%d.%m.%Y") for day in service_dates)
                            if date_text:
                                detail += "\nAuslöse: %s" % date_text
                        product_description = line.name or product.display_name
                        line.name = "%s\n%s" % (product_description, detail)
                        line.sequence = sequence
                        created_lines |= report.env["sale.order.line"].create(line._convert_to_write(line._cache))
                    employee_members.write({
                        "billing_sale_line_ids": [(6, 0, created_lines.ids)],
                        "billing_state": "transferred",
                    })
                report._transfer_flat_rates()
                report._transfer_material()
                report.write({"state": "ready_to_bill", "server_revision": report.server_revision + 1})
                report.message_post(body=_("Abrechnung freigegeben und Auftragspositionen erstellt."))
        return True

    def action_open_combined_billing(self):
        self._check_combined_billing_reports()
        previews = self._combined_billing_previews()
        wizard = self.env["nolte.service.report.billing.wizard"].with_context(active_id=False).create({
            "report_ids": [(6, 0, self.ids)],
            "combined_preview": previews,
            "line_ids": self.env["nolte.service.report.billing.wizard"]._preview_lines(
                self.member_ids, previews
            ),
        })
        return {
            "type": "ir.actions.act_window",
            "name": _("Gemeinsam abrechnen"),
            "res_model": wizard._name,
            "res_id": wizard.id,
            "view_mode": "form",
            "target": "new",
        }

    def _check_combined_billing_reports(self):
        self.check_access("write")
        if not self.env.su and not self.env.user.has_group("nolte_stundenbericht.group_stundenbericht_approver"):
            raise AccessError(_("Nur Stundenbericht-Prüfer dürfen Berichte gemeinsam abrechnen."))
        if len(self) < 2 or len(self.company_id) != 1 or len(self.partner_id.commercial_partner_id) != 1 or any(not report.partner_id for report in self):
            raise UserError(_("Bitte mindestens zwei Berichte desselben Kunden und Unternehmens auswählen."))
        if any(report.state != "under_review" or report.is_closed or not report.member_ids for report in self) or any(
            member.billing_state == "transferred" for member in self.member_ids
        ):
            raise UserError(_("Alle ausgewählten Berichte müssen in Prüfung sein, Zeiten enthalten und dürfen noch nicht übertragen sein."))
        orders = self.mapped("sale_order_id")
        if len(orders) != sum(bool(report.sale_order_id) for report in self):
            raise UserError(_("Für getrennte Rechnungen muss jeder Bericht einen eigenen Verkaufsauftrag haben."))
        for report in self:
            report._check_sale_order_transfer_target(allow_locked=True)

    def _combined_billing_previews(self):
        from odoo.addons.nolte_overtime_billing.services.time_allocation import _subtract_pauses, allocate_timeline

        self._check_billing_day_scope()
        previews = {}
        members = self._billing_time_members().sorted(lambda member: (member.service_date, member.report_id.id, member.id))
        for member in self.member_ids:
            previews[str(member.id)] = {
                "work": dict.fromkeys(("normal", "ot30", "ot50"), 0.0),
                "travel": dict.fromkeys(("normal", "ot30", "ot50"), 0.0),
                "kilometers": sum(member.segment_ids.filtered(
                    lambda segment: segment.segment_type in ("outbound_travel", "return_travel")
                ).mapped("kilometers")),
                "overnights": 0.0,
                "allowance_days": 0.0,
            }
        for report in self:
            for employee, employee_members in report._billing_time_members().grouped("employee_id").items():
                assignment = report.employee_assignment_ids.filtered(lambda item: item.employee_id == employee)[:1]
                first = employee_members.sorted("service_date")[0]
                previews[str(first.id)]["overnights"] = float(
                    assignment.overnight_count if assignment else sum(report.member_ids.filtered(lambda item: item.employee_id == employee).mapped("overnight_count"))
                )

        shared_day = False
        for (employee_id, day), day_members in members.grouped(lambda member: (member.employee_id.id, member.service_date)).items():
            shared_day |= len(day_members) > 1
            transferred = self.env["nolte.service.report.member"].sudo().search_count([
                ("employee_id", "=", employee_id), ("service_date", "=", day),
                ("report_id.company_id", "=", self.company_id.id),
                ("report_id.partner_id.commercial_partner_id", "=", self.partner_id.commercial_partner_id.id),
                ("billing_state", "=", "transferred"),
            ], limit=1)
            if transferred:
                raise UserError(_("Für %(employee)s wurde am %(day)s bereits ein Bericht dieses Kunden übertragen. Bitte die Abrechnung zuerst im Büro prüfen.") % {
                    "employee": day_members[0].employee_id.name, "day": day.strftime("%d.%m.%Y"),
                })
            intervals, pauses = [], []
            for member in day_members:
                for segment in member.segment_ids:
                    start = datetime.combine(day, datetime.strptime(segment.start_time, "%H:%M").time())
                    end = datetime.combine(day, datetime.strptime(segment.end_time, "%H:%M").time())
                    if end < start:
                        end += timedelta(days=1)
                    if segment.segment_type == "break":
                        pauses.extend((start + timedelta(days=offset), end + timedelta(days=offset)) for offset in (-1, 0, 1))
                    elif end > start:
                        kind = "work" if segment.segment_type == "work" else "travel"
                        intervals.append((start, end, kind, member.id))
            intervals.sort()
            if not intervals:
                raise UserError(_("Für %s fehlen abrechenbare Zeitsegmente.") % day_members[0].employee_id.name)
            effective = sorted(
                (part_start, part_end, kind, member_id)
                for start, end, kind, member_id in intervals
                for part_start, part_end in _subtract_pauses(start, end, pauses)
            )
            if not effective:
                raise UserError(_("Nach Pausenabzug bleiben für %s keine abrechenbaren Zeiten.") % day_members[0].employee_id.name)
            if any(current[0] < previous[1] for previous, current in zip(effective, effective[1:])):
                raise UserError(_("Die Zeiten von %(employee)s überschneiden sich am %(day)s. Bitte Arbeits- und Fahrtzeiten prüfen.") % {
                    "employee": day_members[0].employee_id.name, "day": day.strftime("%d.%m.%Y"),
                })
            previews[str(effective[0][3])]["allowance_days"] = 1.0
            remaining = allocate_timeline([(start, end, kind) for start, end, kind, _member in effective])
            # Each time category consumes its daily tariff totals in chronological order.
            for start, end, kind, member_id in effective:
                hours = (end - start).total_seconds() / 3600.0
                for bucket in ("normal", "ot30", "ot50"):
                    amount = min(hours, remaining[kind][bucket])
                    previews[str(member_id)][kind][bucket] += amount
                    remaining[kind][bucket] -= amount
                    hours -= amount
        if not shared_day:
            raise UserError(_("Die Auswahl muss mindestens zwei Berichte mit demselben Mitarbeiter am selben Tag enthalten."))
        return previews

    def action_open_billing_approval_wizard(self):
        self.ensure_one()
        self.check_access("write")
        reports = self
        for member in self._billing_time_members():
            reports |= self.env["nolte.service.report.member"].sudo().search([
                ("employee_id", "=", member.employee_id.id), ("service_date", "=", member.service_date),
                ("report_id.company_id", "=", self.company_id.id),
                ("report_id.partner_id.commercial_partner_id", "=", self.partner_id.commercial_partner_id.id),
                ("segment_ids", "!=", False),
            ]).report_id.with_env(self.env)
        if len(reports) > 1:
            return reports.action_open_combined_billing()
        if self.state != "under_review":
            raise UserError(_("Die Verkaufsübergabe ist nur nach der Büroprüfung möglich."))
        self._check_sale_order_transfer_target(allow_locked=True)
        if any(member.billing_state == "transferred" for member in self.member_ids):
            raise UserError(_("Die Abrechnung wurde für diesen Bericht bereits an Verkauf übergeben."))
        if any(member.billing_state != "preview" for member in self.member_ids):
            self.action_compute_billing_preview()
        return {
            "type": "ir.actions.act_window",
            "name": _("Abrechnung freigeben"),
            "res_model": "nolte.service.report.billing.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {"active_id": self.id},
        }

    def action_sync_after_customer_confirmation(self):
        """Transfer signed report hours to expenses and attendance automatically.

        Each integration is isolated so an existing manual attendance or an
        expense-month conflict does not roll back the customer's signature.
        Conflicts remain visible and can be retried from the report backend.
        """
        self.check_access("write")
        for report in self.sudo():
            try:
                with self.env.cr.savepoint():
                    report.action_sync_spesenbericht()
            except UserError as error:
                report.write({"spesen_sync_state": "conflict", "spesen_sync_message": str(error)})
            try:
                with self.env.cr.savepoint():
                    report.action_sync_attendance()
            except UserError as error:
                report.write({"attendance_sync_state": "conflict", "attendance_sync_message": str(error)})
        return True

    def action_open_sale_order_wizard(self):
        self.ensure_one()
        if self.sale_order_id:
            raise UserError(_("Für diesen Stundenbericht ist bereits ein Auftrag hinterlegt."))
        if self.state not in ("customer_confirmed", "internally_amended", "under_review", "ready_to_bill"):
            raise UserError(_("Ein Angebotsentwurf kann erst nach der Kundenbestätigung erstellt werden."))
        return {
            "type": "ir.actions.act_window",
            "name": _("Auftrag aus Bericht erstellen"),
            "res_model": "nolte.service.report.sale.order.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {"active_id": self.id},
        }


class NolteServiceReportMember(models.Model):
    _name = "nolte.service.report.member"
    _description = "Mitarbeiter im Nolte Einsatzbericht"
    _order = "id"

    report_id = fields.Many2one("nolte.service.report", required=True, ondelete="cascade", index=True)
    employee_id = fields.Many2one("hr.employee", required=True, index=True)
    service_date = fields.Date(string="Einsatztag", required=True, default=fields.Date.context_today, index=True)
    overnight_count = fields.Integer(string="Übernachtungen", default=0)
    segment_ids = fields.One2many("nolte.service.report.segment", "member_id", string="Zeitsegmente")
    work_report_line_id = fields.Many2one("nolte.work.report.line", string="Quelle Stundenbericht", readonly=True, copy=False)
    expense_report_line_id = fields.Many2one("nolte.expense.report.line", string="Monatszeile", readonly=True, copy=False)
    attendance_ids = fields.Many2many("hr.attendance", string="Erzeugte Anwesenheiten", readonly=True, copy=False)
    billing_state = fields.Selection([
        ("pending", "Noch nicht übertragen"),
        ("preview", "Abrechnungsvorschau"),
        ("transferred", "Übertragen"),
        ("conflict", "Konflikt"),
    ], default="pending", required=True, copy=False)
    billing_preview = fields.Json(string="Abrechnungsvorschau", readonly=True, copy=False)
    billing_approved = fields.Json(string="Freigegebene Abrechnung", readonly=True, copy=False)
    billing_sale_line_ids = fields.Many2many("sale.order.line", string="Erzeugte Auftragspositionen", readonly=True, copy=False)

    _report_employee_day_unique = models.Constraint(
        "UNIQUE(report_id, employee_id, service_date)",
        "Ein Mitarbeiter darf je Einsatztag nur einmal vorkommen.",
    )

    def init(self):
        self._cr.execute("ALTER TABLE nolte_service_report_member DROP CONSTRAINT IF EXISTS nolte_service_report_member_report_employee_unique")


class NolteServiceReportEmployee(models.Model):
    _name = "nolte.service.report.employee"
    _description = "Mitarbeiter im Einsatz"
    _order = "id"

    report_id = fields.Many2one("nolte.service.report", required=True, ondelete="cascade", index=True)
    employee_id = fields.Many2one("hr.employee", required=True, index=True)
    overnight_count = fields.Integer(string="Übernachtungen im gesamten Einsatz", default=0)

    _report_employee_unique = models.Constraint(
        "UNIQUE(report_id, employee_id)",
        "Ein Mitarbeiter darf je Einsatz nur einmal eingetragen werden.",
    )

class NolteServiceReportMaterial(models.Model):
    _name = "nolte.service.report.material"
    _description = "Material im Nolte Einsatzbericht"
    _order = "sequence, id"

    report_id = fields.Many2one("nolte.service.report", required=True, ondelete="cascade", index=True)
    mobile_uuid = fields.Char(default=lambda self: str(uuid4()), required=True, copy=False, readonly=True, index=True)
    sequence = fields.Integer(default=10)
    name = fields.Char(string="Artikel / Material", required=True)
    product_id = fields.Many2one("product.product", string="Odoo-Artikel")
    quantity = fields.Float(string="Menge", default=1.0)
    unit = fields.Char(string="Einheit", default="Stk.")
    note = fields.Char(string="Bemerkung")

    sale_line_id = fields.Many2one("sale.order.line", string="Verkaufsposition", readonly=True, copy=False, ondelete="set null", groups="nolte_stundenbericht.group_stundenbericht_approver")

    _material_uuid_unique = models.Constraint("UNIQUE(mobile_uuid)", "Die Materialkennung muss eindeutig sein.")


class NolteServiceReportChecklist(models.Model):
    _name = "nolte.service.report.checklist"
    _description = "Checklistenpunkt im Nolte Einsatzbericht"
    _order = "sequence, id"

    report_id = fields.Many2one("nolte.service.report", required=True, ondelete="cascade", index=True)
    mobile_uuid = fields.Char(default=lambda self: str(uuid4()), required=True, copy=False, readonly=True, index=True)
    sequence = fields.Integer(default=10)
    name = fields.Char(string="Prüfpunkt", required=True)
    checked = fields.Boolean(string="Erledigt")
    note = fields.Char(string="Bemerkung")
    visibility = fields.Selection([
        ("internal", "Intern – nur Monteure und Prüfer"),
        ("customer", "Kundencheckliste – erscheint im PDF"),
    ], string="Sichtbarkeit", required=True, default="customer", index=True)

    _checklist_uuid_unique = models.Constraint("UNIQUE(report_id, mobile_uuid)", "Die Checklistenkennung muss innerhalb des Berichts eindeutig sein.")


class NolteServiceReportSegment(models.Model):
    _name = "nolte.service.report.segment"
    _description = "Zeitsegment eines Nolte Einsatzberichts"
    _order = "start_time, id"

    member_id = fields.Many2one("nolte.service.report.member", required=True, ondelete="cascade", index=True)
    report_id = fields.Many2one(related="member_id.report_id", store=True, index=True)
    segment_uuid = fields.Char(default=lambda self: str(uuid4()), required=True, copy=False, readonly=True, index=True)
    segment_type = fields.Selection([
        ("outbound_travel", "Hinfahrt"),
        ("work", "Arbeit"),
        ("return_travel", "Rückfahrt"),
        ("break", "Pause"),
    ], required=True)
    start_time = fields.Char(string="Beginn", required=True)
    end_time = fields.Char(string="Ende", required=True)
    kilometers = fields.Float(string="Kilometer")
    internal_only = fields.Boolean(string="Nur intern", default=False, copy=False)

    _segment_uuid_unique = models.Constraint(
        "UNIQUE(segment_uuid)",
        "Die mobile Segmentkennung muss eindeutig sein.",
    )

    @api.constrains("start_time", "end_time")
    def _check_quarter_hours(self):
        for segment in self:
            for value in (segment.start_time, segment.end_time):
                try:
                    hour, minute = map(int, value.split(":"))
                except (AttributeError, ValueError) as exc:
                    raise ValidationError(_("Zeitangaben müssen das Format HH:MM haben.")) from exc
                if hour not in range(24) or minute not in (0, 15, 30, 45):
                    raise ValidationError(_("Zeiten dürfen nur in 15-Minuten-Schritten erfasst werden."))


class NolteServiceReportConflict(models.Model):
    _name = "nolte.service.report.conflict"
    _description = "Konflikt im Nolte Einsatzbericht"
    _order = "create_date desc, id desc"

    report_id = fields.Many2one("nolte.service.report", required=True, ondelete="cascade", index=True)
    employee_id = fields.Many2one("hr.employee", required=True, index=True)
    conflict_date = fields.Date(required=True, index=True)
    conflict_type = fields.Selection([
        ("csv_duplicate", "CSV-Doppelquelle"),
        ("manual_entry", "Manueller Eintrag"),
        ("absence", "Abwesenheit"),
        ("locked_month", "Gesperrter Monatsbericht"),
        ("revision", "Versionskonflikt"),
    ], required=True)
    state = fields.Selection([("open", "Offen"), ("resolved", "Gelöst")], default="open", required=True)
    description = fields.Text(required=True)
    resolution_note = fields.Text()
    resolved_by_id = fields.Many2one("res.users", readonly=True)
    resolved_at = fields.Datetime(readonly=True)


class NolteProjectTask(models.Model):
    _inherit = "project.task"

    def action_open_nolte_stundenbericht(self):
        self.ensure_one()
        self.check_access("read")
        if not self.env.user.has_group("nolte_stundenbericht.group_stundenbericht_user"):
            raise UserError(_("Sie sind nicht für den Stundenbericht freigeschaltet."))
        reports = self.env["nolte.service.report"].search([("task_id", "=", self.id)], order="service_date desc, id desc")
        if (len(reports) == 1 and reports.state in ("draft", "returned") and reports.owner_user_id == self.env.user
                and self.env.user in (reports.member_ids.employee_id | reports.employee_assignment_ids.employee_id).mapped("user_id")):
            return reports.action_open_mobile_report()
        if reports:
            action = self.env["ir.actions.actions"]._for_xml_id("nolte_stundenbericht.action_nolte_service_report")
            action.update({"domain": [("id", "in", reports.ids)], "context": {"default_task_id": self.id}})
            if len(reports) == 1:
                action.update({"views": [(False, "form")], "res_id": reports.id})
            return action
        return {"type": "ir.actions.act_url", "url": "/my/stundenbericht?task_id=%s" % self.id, "target": "self"}

    nolte_service_contact_id = fields.Many2one("res.partner", string="Ansprechpartner Einsatz")
    nolte_service_location = fields.Char(string="Standard-Einsatzort")
    nolte_service_location_name = fields.Char(string="Firma am Einsatzort")
    nolte_service_location_contact_name = fields.Char(string="Ansprechpartner am Einsatzort")
    nolte_service_location_contact_phone = fields.Char(string="Telefon am Einsatzort")
    nolte_machine_number = fields.Char(string="Standard-Maschinennummer")
    nolte_machine_type = fields.Char(string="Standard-Maschinentyp")
    nolte_overnight_count = fields.Integer(string="Standard-Übernachtungen", default=0)


class NolteExpenseReportLine(models.Model):
    _inherit = "nolte.expense.report.line"

    country = fields.Char(string="Einsatzland")
