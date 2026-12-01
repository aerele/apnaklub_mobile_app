# Copyright (c) 2024, Nirali Satapara and contributors
# For license information, please see license.txt

import frappe
from frappe import _

def execute(filters):
    data =[]
    if filters.get("from_date") and filters.get("to_date"):
        data = get_data(filters)
    columns = get_columns()
    return columns, data

def get_columns():
    columns = [
        {
            "label": _("Warehouse"),
            "fieldname": "warehouse",
            "fieldtype": "Link",
            "options": "Warehouse",
            "width": 110,
        },
        {
            "label": _("Item Code"),
            "fieldname": "item_code",
            "fieldtype": "Link",
            "options": "Item",
            "width": 200,
        },
        {
            "label": _("Item Name"),
            "fieldname": "item_name",
            "fieldtype": "Link",
            "options": "Item",
            "width": 250,
        },
        {
            "label": _("Opening"),
            "fieldname": "opening",
            "fieldtype": "Data",
            "width": 110,
        },
        {
            "label": _("Opening Value"),
            "fieldname": "opening_value",
            "fieldtype": "Currency",
            "width": 110,
        },
        {
            "label": _("Purchase"),
            "fieldname": "purchase",
            "fieldtype": "Data",
            "width": 110,
        },
        {
            "label": _("Purchase Value"),
            "fieldname": "purchase_value",
            "fieldtype": "Currency",
            "width": 110,
        },
        {
            "label": _("Sales"),
            "fieldname": "sales",
            "fieldtype": "Data",
            "width": 110,
        },
        {
            "label": _("Sales Value"),
            "fieldname": "sales_value",
            "fieldtype": "Currency",
            "width": 110,
        },
        {
            "label": _("ST IN"),
            "fieldname": "stin",
            "fieldtype": "Data",
            "width": 110,
        },
        {
            "label": _("ST IN Value"),
            "fieldname": "stin_value",
            "fieldtype": "Currency",
            "width": 110,
        },
        {
            "label": _("ST OUT"),
            "fieldname": "stout",
            "fieldtype": "Data",
            "width": 110,
        },
        {
            "label": _("ST OUT Value"),
            "fieldname": "stout_value",
            "fieldtype": "Currency",
            "width": 110,
        },
        {
            "label": _("Stock Entry"),
            "fieldname": "stock_entry",
            "fieldtype": "Data",
            "width": 110,
        },
        {
            "label": _("Stock Entry Value"),
            "fieldname": "stock_entry_value",
            "fieldtype": "Currency",
            "width": 110,
        },
        {
            "label": _("Adjustment"),
            "fieldname": "adjustment",
            "fieldtype": "Data",
            "width": 110,
        },
        {
            "label": _("Adjustment Value"),
            "fieldname": "adjustment_value",
            "fieldtype": "Currency",
            "width": 110,
        },
        {
            "label": _("Closing"),
            "fieldname": "closing",
            "fieldtype": "Data",
            "width": 110,
        },
        {
            "label": _("Closing Value"),
            "fieldname": "closing_value",
            "fieldtype": "Currency",
            "width": 110,
        },
    ]
    return columns

def get_data(filters):
    conditions = ""
    if filters.get("from_date"):
        conditions += " AND sle.posting_date < %(from_date)s"
    if filters.get("to_date"):
        conditions += " AND sle.posting_date <= %(to_date)s"
    if filters.get("warehouse"):
        selected_warehouse = filters.get("warehouse")
        parent_prefix = selected_warehouse[:3]

        child_warehouses = frappe.db.get_all("Warehouse", filters={"name": ["like", parent_prefix + "%"]}, fields=["name"])
        child_warehouse_list = [wh["name"] for wh in child_warehouses]
        if child_warehouse_list:
            conditions += " AND sle.warehouse IN %(child_warehouses)s"
            filters["child_warehouses"] = child_warehouse_list

    if filters.get("item_code"):
        conditions += " AND sle.item_code = %(item_code)s"

    opening_query = """
        SELECT
            CASE 
                WHEN wh.warehouse_type = 'In-Transit' THEN 'In-Transit'
                ELSE LEFT(wh.parent_warehouse, 3)
            END AS warehouse_1,
            sle.item_code AS item_code,
            item.item_name AS item_name,
            SUM(
                CASE 
                    WHEN sle.actual_qty = 0 AND sle.stock_queue LIKE '%%[[%%' THEN sle.qty_after_transaction 
                    ELSE sle.actual_qty 
                END
            ) AS opening,
            SUM(sle.stock_value_difference) AS opening_value
        FROM `tabStock Ledger Entry` sle
        LEFT JOIN `tabWarehouse` wh ON sle.warehouse = wh.name
        LEFT JOIN `tabItem` item ON sle.item_code = item.item_code
        WHERE sle.docstatus = 1 AND sle.is_cancelled = 0 AND sle.posting_date < %(from_date)s {conditions}
        GROUP BY warehouse_1, sle.item_code, item.item_name
    """.format(conditions=conditions)

    opening_data = frappe.db.sql(opening_query, filters, as_dict=1)

    conditions = ""
    if filters.get("from_date"):
        conditions += " AND sle.posting_date >= %(from_date)s"
    if filters.get("to_date"):
        conditions += " AND sle.posting_date <= %(to_date)s"
    if filters.get("warehouse"):
        conditions += " AND sle.warehouse IN %(child_warehouses)s"
    if filters.get("item_code"):
        conditions += " AND sle.item_code = %(item_code)s"

    movements_query = """
        SELECT
            CASE 
                WHEN wh.warehouse_type = 'In-Transit' THEN 'In-Transit'
                ELSE LEFT(wh.parent_warehouse, 3)
            END AS warehouse_1,
            sle.item_code AS item_code,
            item.item_name AS item_name,

            SUM(CASE WHEN sle.voucher_type = 'Purchase Receipt' AND sup.is_internal_supplier = 0 THEN sle.actual_qty ELSE 0 END) AS purchase,
            SUM(CASE WHEN sle.voucher_type = 'Purchase Receipt' AND sup.is_internal_supplier = 0 THEN sle.stock_value_difference ELSE 0 END) AS purchase_value,

            SUM(CASE WHEN sle.voucher_type = 'Delivery Note' AND cus.is_internal_customer = 0 THEN sle.actual_qty ELSE 0 END) AS sales,
            SUM(CASE WHEN sle.voucher_type = 'Delivery Note' AND cus.is_internal_customer = 0 THEN sle.stock_value_difference ELSE 0 END) AS sales_value,
            
            SUM(CASE WHEN sle.voucher_type = 'Purchase Receipt' AND sup.is_internal_supplier = 1 THEN sle.actual_qty ELSE 0 END) AS stin,
            SUM(CASE WHEN sle.voucher_type = 'Purchase Receipt' AND sup.is_internal_supplier = 1 THEN sle.stock_value_difference ELSE 0 END) AS stin_value,

            SUM(CASE WHEN sle.voucher_type = 'Delivery Note' AND cus.is_internal_customer = 1 THEN sle.actual_qty ELSE 0 END) AS stout,
            SUM(CASE WHEN sle.voucher_type = 'Delivery Note' AND cus.is_internal_customer = 1 THEN sle.stock_value_difference ELSE 0 END) AS stout_value,

            SUM(CASE WHEN sle.voucher_type = 'Stock Entry' THEN sle.actual_qty ELSE 0 END) AS stock_entry,
            SUM(CASE WHEN sle.voucher_type = 'Stock Entry' THEN sle.stock_value_difference ELSE 0 END) AS stock_entry_value,

            SUM(CASE WHEN sle.voucher_type = 'Stock Reconciliation' THEN sle.actual_qty ELSE 0 END) AS adjustment,
            SUM(CASE WHEN sle.voucher_type = 'Stock Reconciliation' THEN sle.stock_value_difference ELSE 0 END) AS adjustment_value,

            SUM(sle.actual_qty) AS closing,
            SUM(sle.stock_value_difference) AS closing_value
            
        FROM `tabStock Ledger Entry` sle
        LEFT JOIN `tabWarehouse` wh ON sle.warehouse = wh.name
        LEFT JOIN `tabPurchase Receipt` pr ON sle.voucher_no = pr.name
        LEFT JOIN `tabSupplier` sup ON pr.supplier = sup.name
        LEFT JOIN `tabDelivery Note` dn ON sle.voucher_no = dn.name
        LEFT JOIN `tabCustomer` cus ON dn.customer = cus.name
        LEFT JOIN `tabItem` item ON sle.item_code = item.item_code
        WHERE sle.is_cancelled= 0 and sle.docstatus = 1 {conditions}
        GROUP BY warehouse_1, sle.item_code, item.item_name
    """.format(conditions=conditions)

    movements_data = frappe.db.sql(movements_query, filters, as_dict=1)

    combined_data = {}
    for row in opening_data:
        combined_data[(row["warehouse_1"], row["item_code"])] = {
            "warehouse": row["warehouse_1"],
            "item_code": row["item_code"],
            "item_name": row["item_name"],
            "opening": row["opening"],
            "opening_value": row["opening_value"],
            "purchase": 0,
            "purchase_value": 0,
            "sales": 0,
            "sales_value": 0,
            "stin": 0,
            "stin_value": 0,
            "stout": 0,
            "stout_value": 0,
            "stock_entry": 0,
            "stock_entry_value": 0,
            "adjustment": 0,
            "adjustment_value": 0,
            "closing": row["opening"],
            "closing_value": row["opening_value"]
        }

    for row in movements_data:
        key = (row["warehouse_1"], row["item_code"])
        if key not in combined_data:
            combined_data[key] = {
                "warehouse": row["warehouse_1"],
                "item_code": row["item_code"],
                "item_name": row["item_name"],
                "opening": 0,
                "opening_value": 0,
                "purchase": 0,
                "purchase_value": 0,
                "sales": 0,
                "sales_value": 0,
                "stin": 0,
                "stin_value": 0,
                "stout": 0,
                "stout_value": 0,
                "stock_entry": 0,
                "stock_entry_value": 0,
                "adjustment": 0,
                "adjustment_value": 0,
                "closing": 0,
                "closing_value": 0
            }

        combined_data[key]["purchase"] += row["purchase"]
        combined_data[key]["purchase_value"] += row["purchase_value"]
        combined_data[key]["sales"] += row["sales"]
        combined_data[key]["sales_value"] += row["sales_value"]
        combined_data[key]["stin"] += row["stin"]
        combined_data[key]["stin_value"] += row["stin_value"]
        combined_data[key]["stout"] += row["stout"]
        combined_data[key]["stout_value"] += row["stout_value"]
        combined_data[key]["stock_entry"] += row["stock_entry"]
        combined_data[key]["stock_entry_value"] += row["stock_entry_value"]
        combined_data[key]["adjustment"] += row["adjustment"]
        combined_data[key]["adjustment_value"] += row["adjustment_value"]
        combined_data[key]["closing"] += row["purchase"] + row["sales"] + row["stin"] + row["stout"] + row["stock_entry"] + row["adjustment"]
        combined_data[key]["closing_value"] += row["purchase_value"] + row["sales_value"] + row["stin_value"] + row["stout_value"] + row["stock_entry_value"] + row["adjustment_value"]

    # Interchange stin and stout for 'In-Transit' warehouse type
    for key in combined_data:
        if combined_data[key]["warehouse"] == 'In-Transit':
            combined_data[key]["stin"], combined_data[key]["stout"] = combined_data[key]["stout"], combined_data[key]["stin"]
            combined_data[key]["stin_value"], combined_data[key]["stout_value"] = combined_data[key]["stout_value"], combined_data[key]["stin_value"]

    return list(combined_data.values())
