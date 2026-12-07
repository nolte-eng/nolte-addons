"""Consumption against delivered sales material; stock moves stay native."""
import hashlib
import json
import math
from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools.float_utils import float_compare


class ServiceMaterial(models.Model):
    _inherit = 'nolte.service.report.material'

    source_sale_line_id = fields.Many2one('sale.order.line', string='Mitgelieferte Auftragsposition', copy=False, ondelete='restrict', index=True)
    supplied_quantity = fields.Float(string='Mitgeliefert', readonly=True, copy=False)
    quoted_quantity = fields.Float(string='Ursprünglich angeboten', readonly=True, copy=False)
    consumption_recorded = fields.Boolean(string='Verbrauch eingetragen', default=True)
    remaining_quantity = fields.Float(string='Unverbraucht gesamt', compute='_compute_remaining_quantity')

    def _compute_remaining_quantity(self):
        for item in self:
            if item.source_sale_line_id:
                rows = self.sudo().search([('source_sale_line_id', '=', item.source_sale_line_id.id), ('consumption_recorded', '=', True)])
                item.remaining_quantity = max(0,item.supplied_quantity - sum(rows.mapped('quantity')))
            else:
                item.remaining_quantity = 0

    _unique_supply = models.Constraint("UNIQUE(report_id,source_sale_line_id)", "Eine mitgelieferte Position darf nur einmal je Bericht vorkommen.")

    @api.constrains('source_sale_line_id', 'report_id', 'product_id', 'quantity', 'consumption_recorded')
    def _check_consumption_source(self):
        for item in self:
            if not math.isfinite(item.quantity) or item.quantity < 0:
                raise ValidationError(_('Die Verbrauchsmenge muss eine endliche, nicht negative Zahl sein.'))
            line = item.source_sale_line_id.sudo()
            if line and (line.order_id != item.report_id.sale_order_id or line.company_id != item.report_id.company_id
                         or line.product_id != item.product_id or line.display_type):
                raise ValidationError(_('Die mitgelieferte Position muss zum Artikel, Auftrag und Unternehmen dieses Berichts gehören.'))


class ServiceReport(models.Model):
    _inherit = 'nolte.service.report'

    def _check_material_consumption_complete(self):
        if any(set(report._supplied_material_lines().ids) - set(report.material_ids.source_sale_line_id.ids) for report in self):
            raise UserError(_('Bitte die mitgelieferten Artikel im Materialbereich laden und den Verbrauch prüfen.'))
        if self.material_ids.filtered(lambda row: row.source_sale_line_id and not row.consumption_recorded):
            raise UserError(_('Bitte bei jedem mitgelieferten Artikel den Verbrauch eintragen. 0 bedeutet ausdrücklich nicht verwendet.'))

    def _supplied_material_lines(self):
        self.ensure_one()
        order = self.sale_order_id.sudo()
        if not order:
            return self.env['sale.order.line'].sudo()
        return order.order_line.filtered(lambda row: row.product_id and row.product_id.type != 'service'
            and not row.display_type and (row.qty_delivered > 0 or row in self.material_ids.sudo().source_sale_line_id))

    def _sync_report_materials(self, materials):
        self.ensure_one()
        self.check_access('write')
        self._check_mobile_draft_pending()
        self._check_customer_data_editable()
        if not isinstance(materials, list):
            raise UserError(_('Die Materialliste ist ungültig.'))
        existing = {row.mobile_uuid: row for row in self.material_ids}
        seen, sources = set(), set()
        for sequence, item in enumerate(materials, 1):
            if not isinstance(item, dict) or not str(item.get('name') or '').strip() or not item.get('materialUuid'):
                raise UserError(_('Jede Materialzeile benötigt Bezeichnung und Kennung.'))
            key = str(item['materialUuid'])
            if key in seen:
                raise UserError(_('Die Materialliste enthält doppelte Kennungen.'))
            seen.add(key)
            row = existing.get(key)
            source = self.env['sale.order.line'].sudo().browse(int(item.get('sourceSaleLineId') or 0)).exists()
            if item.get('sourceSaleLineId') and not source:
                raise AccessError(_('Diese mitgelieferte Position existiert nicht mehr.'))
            product = self.env['product.product'].browse(int(item.get('productId') or 0)).exists()
            if source and (source.order_id != self.sale_order_id.sudo() or source.company_id != self.company_id
                           or source.product_id != product or source.display_type or product.type == 'service'):
                raise AccessError(_('Diese Materialposition gehört nicht zu diesem Einsatzauftrag.'))
            # Older/manual additions of a product already quoted must reuse its
            # precise sales line rather than silently create a second position.
            if not source and product and self.sale_order_id:
                matches = self.sale_order_id.sudo().order_line.filtered(lambda line: not line.display_type and line.product_id == product)
                if len(matches) > 1:
                    raise UserError(_('Der Artikel „%s“ steht mehrfach im Auftrag. Bitte die passende mitgelieferte Position verwenden oder die Zuordnung im Büro prüfen.') % product.display_name)
                if matches and product.type != 'service':
                    source = matches
            if source and source.id in sources:
                raise UserError(_('Ein mitgelieferter Artikel darf nur einmal je Bericht vorkommen. Bitte seine Verbrauchsmenge ändern.'))
            if source:
                sources.add(source.id)
            recorded = bool(item.get('consumptionRecorded', item.get('quantity') is not None))
            if source and not recorded:
                raise UserError(_('Für „%s“ fehlt die Verbrauchsmenge. Bitte auch nicht verwendete Artikel ausdrücklich mit 0 bestätigen.') % source.name)
            try:
                quantity = float(item.get('quantity') or 0)
            except (TypeError, ValueError) as error:
                raise UserError(_('Die Materialmenge ist ungültig.')) from error
            if not math.isfinite(quantity) or quantity < 0 or (not source and quantity <= 0):
                raise UserError(_('Die Materialmenge ist ungültig. Zusätzliche Artikel benötigen eine Menge größer als 0.'))
            same = row and row.source_sale_line_id.sudo() == source
            values = {'name': source.name if source else str(item['name']).strip(),
                'product_id': product.id or False, 'quantity': quantity,
                'unit': source.product_uom_id.name if source else str(item.get('unit') or 'Stk.'),
                'note': str(item.get('note') or '').strip() or False, 'sequence': sequence,
                'source_sale_line_id': source.id or False, 'consumption_recorded': recorded,
                'supplied_quantity': max(row.supplied_quantity,source.qty_delivered) if same else source.qty_delivered if source else 0,
                'quoted_quantity': row.quoted_quantity if same else source.product_uom_qty if source else 0}
            if row:
                row.write(values)
            else:
                self.env['nolte.service.report.material'].create({'report_id': self.id, 'mobile_uuid': key, **values})
        required = self._supplied_material_lines()
        if set(required.ids) - sources:
            raise UserError(_('Die mitgelieferte Materialliste ist unvollständig. Bitte Material neu laden und alle Verbrauchsmengen prüfen.'))
        # The report is authorized and locked above. Technicians may remove
        # their own draft extras without gaining general child unlink rights.
        self.material_ids.filtered(lambda row: row.mobile_uuid not in seen).sudo().unlink()

    def action_open_material_review(self):
        self.ensure_one()
        self.check_access('write')
        if not self.env.su and not self.env.user.has_group('nolte_stundenbericht.group_stundenbericht_approver'):
            raise AccessError(_('Nur Prüfer dürfen den Materialabgleich freigeben.'))
        return {'type':'ir.actions.act_window','res_model':'nolte.service.report.billing.wizard','view_mode':'form','target':'new',
                'name':_('Materialabgleich des Auftrags'), 'context':{'active_id':self.id,'material_only':True}}


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    nolte_material_review_fingerprint = fields.Char(copy=False, readonly=True)

    def write(self, values):
        if 'nolte_material_review_fingerprint' in values and not self.env.su and not self.env.user.has_group('nolte_stundenbericht.group_stundenbericht_approver'):
            raise AccessError(_('Nur Prüfer dürfen den Materialabgleich freigeben.'))
        return super().write(values)

    def _nolte_consumption_rows(self):
        self.ensure_one()
        return self.env['nolte.service.report.material'].sudo().search([
            ('report_id.sale_order_id', '=', self.id), '|', ('source_sale_line_id', '!=', False), ('sale_line_id', '!=', False)])

    def _nolte_material_review_data(self):
        self.ensure_one()
        rows = self._nolte_consumption_rows()
        lines = rows.source_sale_line_id | rows.sale_line_id
        lines |= self.sudo().order_line.filtered(lambda line: not line.display_type and line.product_id.type != 'service')
        data = []
        for line in lines.sorted('id'):
            used_rows = rows.filtered(lambda row: (row.source_sale_line_id or row.sale_line_id) == line)
            used = sum(used_rows.filtered('consumption_recorded').mapped('quantity'))
            supplied = max([line.qty_delivered] + used_rows.mapped('supplied_quantity'))
            data.append({'line':line,'used':used,'supplied':supplied,'remaining':max(0,supplied-used),
                'rows':used_rows,'quoted':used_rows[:1].quoted_quantity if used_rows.source_sale_line_id else line.product_uom_qty})
        return data

    def _nolte_material_fingerprint(self):
        self.ensure_one()
        data=[]
        for entry in self._nolte_material_review_data():
            line=entry['line']
            data.append((line.id,line.product_id.id,line.product_uom_id.id,line.product_uom_qty,
                line.qty_delivered if line.product_id.invoice_policy=='delivery' else None,
                [(row.id,row.quantity,row.consumption_recorded,row.source_sale_line_id.id,row.sale_line_id.id) for row in entry['rows'].sorted('id')]))
        return hashlib.sha256(json.dumps(data,sort_keys=True).encode()).hexdigest()

    def _nolte_check_material_ready(self):
        self.ensure_one()
        reports=self.env['nolte.service.report'].sudo().with_context(active_test=False).search([('sale_order_id','=',self.id)])
        if reports.filtered(lambda report: report.mobile_draft_payload or report.correction_pending
                            or report.state not in ('ready_to_bill','billed')):
            raise UserError(_('Zum Auftrag gehören noch offene oder ungeprüfte Berichte. Bitte diese vor dem abschließenden Materialabgleich fertigstellen.'))
        reports._check_material_consumption_complete()

    def _nolte_approve_material_review(self, expected):
        self.ensure_one()
        self.check_access('write')
        if not self.env.su and not self.env.user.has_group('nolte_stundenbericht.group_stundenbericht_approver'):
            raise AccessError(_('Nur Prüfer dürfen den Materialabgleich freigeben.'))
        self.env.cr.execute('SELECT id FROM sale_order WHERE id=%s FOR UPDATE',[self.id])
        self.invalidate_recordset()
        self._nolte_check_material_ready()
        if self._nolte_material_fingerprint()!=expected:
            raise UserError(_('Die Materialdaten wurden geändert. Bitte den Abgleich erneut öffnen.'))
        with self.env.cr.savepoint():
            was_locked=self.locked
            if was_locked:
                self.action_unlock()
            try:
                for entry in self._nolte_material_review_data():
                    line=entry['line']
                    if line.invoice_lines or line.qty_invoiced:
                        raise UserError(_('Die Position „%s“ wurde bereits fakturiert oder ist in einer Rechnung enthalten. Bitte die Rechnung im Verkauf prüfen.') % line.name)
                    if self.state == 'sale' and line.product_id.type == 'consu' and float_compare(line.qty_delivered, entry['used'], precision_rounding=line.product_uom_id.rounding or 0.01) > 0:
                        raise UserError(_('Für „%s“ ist noch mehr Material geliefert als verbraucht. Bitte die unverbrauchte Menge zuerst über eine normale Odoo-Rückgabe klären.') % line.name)
                    if line.product_id.invoice_policy=='delivery':
                        if float_compare(line.qty_delivered,entry['used'],precision_rounding=line.product_uom_id.rounding):
                            raise UserError(_('Für „%s“ weicht die gelieferte Menge vom Verbrauch ab. Bitte Rückgabe bzw. zusätzliche Lieferung zuerst über die normalen Odoo-Lagerbelege prüfen.') % line.name)
                    else:
                        # Explicit office approval changes billable order quantity;
                        # negotiated price, discount, tax and stock moves stay native.
                        line.with_env(self.env).write({'product_uom_qty':entry['used'],'price_unit':line.price_unit,'discount':line.discount})
                self.write({'nolte_material_review_fingerprint':self._nolte_material_fingerprint()})
            finally:
                if was_locked:
                    self.action_lock()
        return True

    def _create_invoices(self, *args, **kwargs):
        self.check_access('read')
        for order in self:
            rows=order._nolte_consumption_rows()
            reports=self.env['nolte.service.report'].sudo().with_context(active_test=False).search([('sale_order_id','=',order.id)])
            pending_sources=any(any(item.get('sourceSaleLineId') for item in (report.mobile_draft_payload or {}).get('materials',[]) if isinstance(item,dict)) for report in reports)
            if not rows.source_sale_line_id and not pending_sources:
                continue
            order._nolte_check_material_ready()
            if order.nolte_material_review_fingerprint!=order._nolte_material_fingerprint():
                raise UserError(_('Bitte den Materialabgleich für %s im Einsatzbericht prüfen und freigeben, bevor die Rechnung erstellt wird.') % order.name)
        return super()._create_invoices(*args, **kwargs)
