"""Purchase Order behaviour apnaklub keeps from v14, added through extend_doctype_class."""


class ApnaklubPurchaseOrder:
	def is_negative_grand_total_allowed(self) -> bool:
		"""v14 refused a Purchase Order with a negative grand total.

		v16 core allows one whenever Buying Settings allows negative rates, and apnaklub keeps that setting in step
		with Selling Settings for negative line rates only, so the total keeps the v14 rule.
		"""
		return False
