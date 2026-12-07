from types import SimpleNamespace
from unittest.mock import patch
from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, tagged
from ..controllers import api_v1


@tagged('post_install', '-at_install')
class TestMaterialConsumption(TransactionCase):
    def setUp(self):
        super().setUp()
        self.worker=self.env['res.users'].with_context(no_reset_password=True).create({'name':'Material worker','login':'material_worker',
            'group_ids':[Command.set([self.env.ref('nolte_stundenbericht.group_stundenbericht_user').id])],
            'company_id':self.env.company.id,'company_ids':[Command.set(self.env.company.ids)]})
        self.env['hr.employee'].create({'name':self.worker.name,'user_id':self.worker.id,'company_id':self.env.company.id})
        self.partner=self.env['res.partner'].create({'name':'Material customer'})
        self.product=self.env['product.product'].create({'name':'Supplied hose','type':'consu','invoice_policy':'order'})
        self.order=self.env['sale.order'].create({'partner_id':self.partner.id})
        self.line=self.env['sale.order.line'].create({'order_id':self.order.id,'product_id':self.product.id,'product_uom_qty':5,'price_unit':12.5,'discount':10,'qty_delivered_method':'manual','qty_delivered':45})
        self.report=self.env['nolte.service.report'].create({'partner_id':self.partner.id,'sale_order_id':self.order.id,'owner_user_id':self.worker.id})

    def payload(self, quantity=12):
        return [{'materialUuid':'supply-test','productId':self.product.id,'name':'Forged label','quantity':quantity,'sourceSaleLineId':self.line.id,'consumptionRecorded':quantity is not None,'suppliedQuantity':99999}]

    def test_consumption_zero_unreviewed_idempotency_and_native_line_reuse(self):
        report=self.report.with_user(self.worker)
        with self.assertRaises(UserError), self.cr.savepoint(): report._sync_report_materials(self.payload(None))
        with self.assertRaises(UserError), self.cr.savepoint(): report._sync_report_materials([])
        report._sync_report_materials(self.payload())
        report._sync_report_materials(self.payload())
        row=self.report.material_ids
        self.assertEqual(len(row),1)
        self.assertEqual(row.supplied_quantity,45)
        self.assertEqual(row.name,self.line.name)
        self.assertEqual(row.remaining_quantity,33)
        self.report._transfer_material()
        self.report._transfer_material()
        self.assertEqual(self.order.order_line,self.line)
        self.assertEqual(row.sale_line_id,self.line)
        self.assertEqual(self.line.product_uom_qty,5)
        self.assertEqual(self.line.qty_delivered,45)
        report._sync_report_materials(self.payload(0))
        self.assertEqual(row.quantity,0)
        self.assertNotIn(row.name,[item['name'] for item in self.report.preview_customer_snapshot()['materials']])

    def test_foreign_source_negative_and_duplicate_rejected(self):
        other=self.order.copy()
        payload=self.payload();payload[0]['sourceSaleLineId']=other.order_line.id
        with self.assertRaises(AccessError), self.cr.savepoint(): self.report._sync_report_materials(payload)
        with self.assertRaises(UserError), self.cr.savepoint(): self.report._sync_report_materials(self.payload(-1))
        with self.assertRaises(UserError), self.cr.savepoint(): self.report._sync_report_materials(self.payload()+self.payload())

    def test_remaining_aggregates_reports_and_invoice_requires_office_review(self):
        self.report._sync_report_materials(self.payload(12))
        other=self.report.copy({'sale_order_id':self.order.id,'material_ids':False})
        payload=self.payload(8);payload[0]['materialUuid']='supply-other-report'
        other._sync_report_materials(payload)
        self.assertEqual(self.report.material_ids.remaining_quantity,25)
        for report in self.report|other: report._transfer_material();report.state='ready_to_bill'
        self.order.action_confirm()
        moves=self.line.move_ids.filtered(lambda move: move.state not in ('done','cancel'))
        moves.write({'quantity':45,'picked':True})
        moves._action_done()
        self.assertEqual(self.line.qty_delivered,45)
        with self.assertRaises(UserError), self.cr.savepoint(): self.order._create_invoices()
        fingerprint=self.order._nolte_material_fingerprint()
        with self.assertRaises(UserError), self.cr.savepoint(): self.order._nolte_approve_material_review(fingerprint)
        self.assertEqual(self.line.product_uom_qty,5)
        wizard=self.env['stock.return.picking'].create({'picking_id':moves.picking_id.id})
        wizard.product_return_moves.quantity=25
        returned=wizard._create_return()
        returned.move_ids.write({'quantity':25,'picked':True})
        returned.move_ids._action_done()
        self.assertEqual(self.line.qty_delivered,20)
        fingerprint=self.order._nolte_material_fingerprint()
        self.order.action_lock()
        self.order._nolte_approve_material_review(fingerprint)
        self.assertEqual(self.line.product_uom_qty,20)
        self.assertEqual(self.line.price_unit,12.5)
        self.assertEqual(self.line.discount,10)
        self.assertEqual(self.line.qty_delivered,20)
        self.assertTrue(self.order.locked)
        self.assertEqual(self.order.nolte_material_review_fingerprint,self.order._nolte_material_fingerprint())
        with self.assertRaises(UserError), self.cr.savepoint(): self.order._nolte_approve_material_review(fingerprint)

    def test_worker_catalogue_no_prices_and_no_service_positions(self):
        self.env['sale.order.line'].create({'order_id':self.order.id,'product_id':self.env['product.product'].create({'name':'Travel service','type':'service'}).id,'product_uom_qty':3})
        with patch.object(api_v1,'request',SimpleNamespace(env=self.env(user=self.worker))):
            data=api_v1.NolteStundenberichtApiV1().supplied_materials(self.report.mobile_uuid)
        self.assertEqual(len(data['lines']),1)
        self.assertEqual(data['lines'][0]['suppliedQuantity'],45)
        self.assertNotIn('price_unit',str(data))
        self.assertNotIn('12.5',str(data))
        with self.assertRaises(AccessError), self.cr.savepoint(): self.report.with_user(self.worker).action_open_material_review()

    def test_office_review_requires_finished_reports_and_delivery_return(self):
        self.report._sync_report_materials(self.payload())
        with self.assertRaises(UserError), self.cr.savepoint(): self.order._nolte_approve_material_review(self.order._nolte_material_fingerprint())
        self.report._transfer_material();self.report.state='ready_to_bill'
        self.product.invoice_policy='delivery'
        with self.assertRaises(UserError), self.cr.savepoint(): self.order._nolte_approve_material_review(self.order._nolte_material_fingerprint())
        self.assertEqual(self.line.product_uom_qty,5)
        self.assertEqual(self.line.qty_delivered,45)
        wizard=self.env['nolte.service.report.billing.wizard'].with_context(active_id=self.report.id,material_only=True).create({})
        self.assertTrue(wizard.material_only)
        self.assertEqual(wizard.material_line_ids.consumed,12)

    def test_catalogue_includes_ordered_zero_and_excludes_undelivered(self):
        zero=self.env['sale.order.line'].create({'order_id':self.order.id,'product_id':self.product.id,'name':'Brought additionally','product_uom_qty':0,'qty_delivered_method':'manual','qty_delivered':35})
        self.env['sale.order.line'].create({'order_id':self.order.id,'product_id':self.product.id,'name':'Not yet delivered','product_uom_qty':25})
        with patch.object(api_v1,'request',SimpleNamespace(env=self.env(user=self.worker))):
            data=api_v1.NolteStundenberichtApiV1().supplied_materials(self.report.mobile_uuid)
        self.assertEqual({line['sourceSaleLineId'] for line in data['lines']},{self.line.id,zero.id})
        stranger=self.env['res.users'].with_context(no_reset_password=True).create({'name':'Other worker','login':'material_stranger','group_ids':[Command.set([self.env.ref('nolte_stundenbericht.group_stundenbericht_user').id])],'company_id':self.env.company.id,'company_ids':[Command.set(self.env.company.ids)]})
        self.env['hr.employee'].create({'name':stranger.name,'user_id':stranger.id,'company_id':self.env.company.id})
        with patch.object(api_v1,'request',SimpleNamespace(env=self.env(user=stranger))):
            with self.assertRaises(AccessError), self.cr.savepoint():api_v1.NolteStundenberichtApiV1().supplied_materials(self.report.mobile_uuid)

    def test_additional_product_transfers_once_and_new_consumption_invalidates_review(self):
        product=self.env['product.product'].create({'name':'Additional fitting','type':'consu','sale_ok':True,'invoice_policy':'order'})
        payload=self.payload(12)+[{'materialUuid':'extra','productId':product.id,'name':'Extra','quantity':2,'unit':'Stk.'}]
        self.report._sync_report_materials(payload)
        extra=self.report.material_ids.filtered(lambda row:row.mobile_uuid=='extra')
        self.assertEqual(extra.product_id,product)
        self.report._transfer_material();self.report._transfer_material()
        self.assertEqual(len(self.order.order_line),2)
        self.report.state='ready_to_bill'
        self.order._nolte_approve_material_review(self.order._nolte_material_fingerprint())
        self.assertEqual(self.line.product_uom_qty,12)
        before=self.order.nolte_material_review_fingerprint
        # A further report consumes part of the same originally supplied stock.
        other=self.env['nolte.service.report'].create({'partner_id':self.partner.id,'sale_order_id':self.order.id,'owner_user_id':self.worker.id})
        payload=self.payload(3);payload[0]['materialUuid']='third-report'
        other._sync_report_materials(payload)
        self.assertNotEqual(before,self.order._nolte_material_fingerprint())
        with self.assertRaises(UserError), self.cr.savepoint():self.order._create_invoices()

    def test_review_is_atomic_and_invoice_positions_are_protected(self):
        self.report._sync_report_materials(self.payload())
        self.report._transfer_material();self.report.state='ready_to_bill'
        extra=self.env['sale.order.line'].create({'order_id':self.order.id,'product_id':self.product.id,'name':'Already invoiced position','product_uom_qty':4})
        invoice=self.env['account.move'].create({'move_type':'out_invoice','partner_id':self.partner.id,'invoice_line_ids':[Command.create({'product_id':self.product.id,'name':extra.name,'quantity':4,'price_unit':10,'sale_line_ids':[Command.link(extra.id)]})]})
        # First row would be reduced before the later invoice check fails.
        # The method itself must roll back, even if its caller catches the error.
        with self.assertRaises(UserError):self.order._nolte_approve_material_review(self.order._nolte_material_fingerprint())
        self.assertEqual(self.line.product_uom_qty,5)
        self.assertEqual(extra.product_uom_qty,4)
        self.assertEqual(invoice.invoice_line_ids.quantity,4)
        self.assertFalse(self.order.nolte_material_review_fingerprint)


    def test_worker_can_remove_only_owned_unfrozen_extra_material(self):
        report=self.report.with_user(self.worker)
        payload=self.payload()+[{'materialUuid':'removable-extra','name':'Free text article','quantity':1,'unit':'Stk.'}]
        report._sync_report_materials(payload)
        self.assertEqual(len(report.material_ids),2)
        report._sync_report_materials(self.payload())
        self.assertEqual(len(report.material_ids),1)
        self.report.state='customer_confirmed'
        with self.assertRaises(UserError), self.cr.savepoint():report._sync_report_materials(self.payload())
