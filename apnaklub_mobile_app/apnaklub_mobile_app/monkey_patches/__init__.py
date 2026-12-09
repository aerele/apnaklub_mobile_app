from erpnext.controllers.status_updater import StatusUpdater

from apnaklub_mobile_app.apnaklub_mobile_app.customizations.purchase_invoice.purchase_invoice import (
	validate_qty,
)

StatusUpdater.validate_qty = validate_qty
